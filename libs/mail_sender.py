from __future__ import annotations

import mimetypes
import smtplib
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path
import unicodedata
from urllib.parse import quote


@dataclass(frozen=True)
class SmtpConfig:
    host: str
    port: int
    user: str | None
    password: str | None
    tls: bool = True       # STARTTLS
    ssl: bool = False      # SMTPS
    mail_from: str = ""
    mail_from_name: str = ""
    

def load_smtp_config(settings: dict) -> SmtpConfig:
    return SmtpConfig(
        host=str(settings.get("smtp_host", "")).strip(),
        port=int(settings.get("smtp_port", 587)),
        user=(str(settings.get("smtp_user")).strip() if settings.get("smtp_user") else None),
        password=(settings.get("smtp_pass") if settings.get("smtp_pass") is not None else None),
        tls=bool(settings.get("smtp_tls", True)),
        ssl=bool(settings.get("smtp_ssl", False)),
        mail_from=str(settings.get("mail_from", "")).strip(),
        mail_from_name=str(settings.get("mail_from_name", "")).strip(),
    )


def _ascii_fallback_filename(name: str) -> str:
    stem = Path(name).stem
    suffix = Path(name).suffix

    stem_ascii = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode("ascii")
    stem_ascii = "".join(ch if ch.isalnum() or ch in (" ", "_", "-", ".") else "_" for ch in stem_ascii)
    stem_ascii = " ".join(stem_ascii.split()).strip()

    if not stem_ascii:
        stem_ascii = "priloha"

    return f"{stem_ascii}{suffix}"


def _build_message(
    *,
    mail_from: str,
    mail_from_name: str,
    to: str,
    subject: str,
    body_text: str,
    cc: str | None = None,
    attachments: list[Path] | None = None,
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = f"{mail_from_name} <{mail_from}>" if mail_from_name else mail_from
    msg["To"] = to
    if cc:
        msg["Cc"] = cc
    msg["Subject"] = subject
    msg.set_content(body_text or "")

    for p in (attachments or []):
        p = Path(p)
        if not p.exists() or not p.is_file():
            raise FileNotFoundError(f"Příloha neexistuje: {p}")

        ctype, encoding = mimetypes.guess_type(str(p))
        if ctype is None or encoding is not None:
            ctype = "application/octet-stream"
        maintype, subtype = ctype.split("/", 1)

        msg.add_attachment(
            p.read_bytes(),
            maintype=maintype,
            subtype=subtype,
            filename=_ascii_fallback_filename(p.name),   # fallback pro starší klienty
        )

        # poslední přidaná část = právě přidaná příloha
        part = msg.get_payload()[-1]

        # přidáme i skutečný UTF-8 název
        utf8_name = quote(p.name.encode("utf-8"))
        cd = part.get("Content-Disposition", "")
        if cd:
            part.replace_header(
                "Content-Disposition",
                f'{cd}; filename*=utf-8\'\'{utf8_name}'
            )

    return msg


def send_email(
    *,
    cfg: SmtpConfig,
    to: str,
    subject: str,
    body_text: str,
    attachments: list[str | Path] | None = None,
    cc: str | None = None,
) -> None:
    if not cfg.host or not cfg.port:
        raise ValueError("SMTP není nakonfigurováno (host/port).")
    if not cfg.mail_from:
        raise ValueError("Chybí mail_from v SMTP konfiguraci.")
    if not to or "@" not in to:
        raise ValueError(f"Neplatný příjemce: {to}")

    att_paths = [Path(a) for a in (attachments or [])]

    msg = _build_message(
        mail_from=cfg.mail_from,
        mail_from_name=cfg.mail_from_name,
        to=to,
        cc=cc,
        subject=subject,
        body_text=body_text,
        attachments=att_paths,
     )

    if cfg.ssl:
        server = smtplib.SMTP_SSL(cfg.host, int(cfg.port), timeout=60)
    else:
        server = smtplib.SMTP(cfg.host, int(cfg.port), timeout=60)

    try:
        server.ehlo()
        if cfg.tls and not cfg.ssl:
            server.starttls()
            server.ehlo()

        if cfg.user:
            server.login(cfg.user, cfg.password or "")

        server.send_message(msg)

    finally:
        try:
            server.quit()
        except Exception:
            pass
