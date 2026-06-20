from __future__ import annotations

from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from email.message import Message
from email.header import decode_header
import re

from libs.mail_sender import send_email, load_smtp_config


def _extract_plain_text_from_message(msg: Message) -> str:
    """
    Vrátí textové tělo e-mailu.
    Preferuje text/plain, fallback je text/html zbavený tagů.
    """
    import re
    import html

    if msg.is_multipart():
        plain_parts: list[str] = []
        html_parts: list[str] = []

        for part in msg.walk():
            content_disposition = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in content_disposition:
                continue

            content_type = part.get_content_type()
            charset = part.get_content_charset() or "utf-8"

            try:
                payload = part.get_payload(decode=True)
                if payload is None:
                    continue
                text = payload.decode(charset, errors="replace")
            except Exception:
                continue

            if content_type == "text/plain":
                plain_parts.append(text)
            elif content_type == "text/html":
                html_parts.append(text)

        if plain_parts:
            return "\n\n".join(p.strip() for p in plain_parts if p.strip()).strip()

        if html_parts:
            html_text = "\n\n".join(p.strip() for p in html_parts if p.strip())
            html_text = re.sub(r"(?i)<br\s*/?>", "\n", html_text)
            html_text = re.sub(r"</p\s*>", "\n\n", html_text, flags=re.IGNORECASE)
            html_text = re.sub(r"<[^>]+>", "", html_text)
            html_text = html.unescape(html_text)
            return html_text.strip()

        return ""

    # single-part
    content_type = msg.get_content_type()
    charset = msg.get_content_charset() or "utf-8"

    try:
        payload = msg.get_payload(decode=True)
        if payload is None:
            return ""
        text = payload.decode(charset, errors="replace")
    except Exception:
        return ""

    if content_type == "text/html":
        import re
        import html

        text = re.sub(r"(?i)<br\s*/?>", "\n", text)
        text = re.sub(r"</p\s*>", "\n\n", text, flags=re.IGNORECASE)
        text = re.sub(r"<[^>]+>", "", text)
        text = html.unescape(text)

    return text.strip()


from email.header import decode_header
from pathlib import Path
import re


def _decode_mime_filename(filename: str) -> str:
    """
    Dekóduje MIME/RFC2047 název souboru, např.
    =?UTF-8?Q?vyjad=C5=99en=C3=AD.pdf?= -> vyjádření.pdf
    """
    if not filename:
        return ""

    parts = decode_header(filename)
    decoded: list[str] = []

    for value, charset in parts:
        if isinstance(value, bytes):
            decoded.append(value.decode(charset or "utf-8", errors="replace"))
        else:
            decoded.append(value)

    return "".join(decoded).strip()


def _safe_filename(filename: str) -> str:
    """
    Základní sanitace názvu souboru pro uložení na disk.
    """
    name = Path(filename).name.strip()
    name = re.sub(r"[\\/*?:\"<>|]", "_", name)
    return name or "priloha"


def _save_original_attachments(msg: Message, target_dir: Path) -> list[Path]:
    """
    Uloží původní přílohy z e-mailu do target_dir a vrátí jejich cesty.
    """
    saved: list[Path] = []
    target_dir.mkdir(parents=True, exist_ok=True)

    for part in msg.walk():
        filename = part.get_filename()
        if not filename:
            continue

        filename = _safe_filename(_decode_mime_filename(filename))

        payload = part.get_payload(decode=True)
        if payload is None:
            continue

        out = target_dir / filename

        # zabránit přepsání
        if out.exists():
            stem = out.stem
            suf = out.suffix
            i = 2
            while True:
                candidate = target_dir / f"{stem}_{i}{suf}"
                if not candidate.exists():
                    out = candidate
                    break
                i += 1

        out.write_bytes(payload)
        saved.append(out)

    return saved


def send_trigger1_report_prodlouzeni_not_found(
    *,
    config: dict,
    msg: Message,
    cislo_vyjadreni: str,
    cislo_jednaci: str | None,
    original_subject: str,
    original_from: str,
    email_date: datetime,
) -> None:
    settings = config.get("trigger1_report", {}) or {}
    smtp_cfg = load_smtp_config(settings)

    to_addr = str(settings.get("mail_to", "")).strip()
    if not to_addr:
        raise ValueError("V configu chybí trigger1_report.mail_to.")

    subject = f"Prodloužení vyjádření - Nenalezeno v Excelu č.v.: {cislo_vyjadreni}"

    original_body = _extract_plain_text_from_message(msg)

    body = (
        "Byla přijata žádost o prodloužení vyjádření. "
        "Z přiloženého PDF bylo rozpoznáno číslo vyjádření, "
        "ale odpovídající původní záznam nebyl nalezen v Excelu.\n\n"
        f"Původní subject: {original_subject}\n"
        f"Odesílatel: {original_from}\n"
        f"Datum e-mailu: {email_date.strftime('%d.%m.%Y %H:%M:%S')}\n"
        f"Číslo vyjádření: {cislo_vyjadreni}\n"
        f"Číslo jednací: {cislo_jednaci or ''}\n\n"
        "Požadavek nebyl automaticky zpracován.\n"
        "Nebyl založen nový řádek v Excelu ani ZFA.\n\n"
        "---------- Přeposlaná zpráva ----------\n"
        f"Od: {original_from}\n"
        f"Datum: {email_date.strftime('%d.%m.%Y %H:%M:%S')}\n"
        f"Předmět: {original_subject}\n\n"
        f"{original_body or '[Původní zpráva neobsahuje čitelné textové tělo]'}"
    )

    with TemporaryDirectory(prefix="trigger1_forward_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        attachments = _save_original_attachments(msg, tmp_path)

        send_email(
            cfg=smtp_cfg,
            to=to_addr,
            subject=subject,
            body_text=body,
            attachments=attachments,
        )