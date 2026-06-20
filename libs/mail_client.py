"""IMAP e-mailový klient (bez aplikační orchestrace).

Tento modul obsahuje jen logiku pro práci s e-maily (připojení na IMAP, listování UID,
stažení zprávy, dekódování hlaviček a těla).
Řídící logika zpracování (parsování, export do Excelu, ukládání stavu) je v main.py.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional
from datetime import date

import zipfile
import imaplib
import email
import email.message
from email.header import decode_header
from email.utils import parsedate_to_datetime
from libs.config_utils import load_config


# ====== PERSISTENCE (UID) ======

def load_last_uid(state_file: Path) -> int:
    if state_file.exists():
        try:
            return int(state_file.read_text().strip())
        except ValueError:
            return 0
    return 0


def save_last_uid(uid: int, state_file: Path) -> None:
    state_file.write_text(str(uid))


# ====== MIME HELPERS ======

def decode_mime_header(value: str) -> str:
    if not value:
        return ""
    parts = decode_header(value)
    decoded = ""
    for part, enc in parts:
        if isinstance(part, bytes):
            decoded += part.decode(enc or "utf-8", errors="ignore")
        else:
            decoded += part
    return decoded

def parse_email_date(msg: email.message.Message) -> date:
    """
    Vrátí datum z hlavičky 'Date' e-mailu jako datetime.date.
    Pokud hlavička chybí nebo ji nelze parseovat,
    vrátí aktuální datum (fallback).
    """
    raw_date: Optional[str] = msg.get("Date")

    if not raw_date:
        return date.today()

    try:
        dt = parsedate_to_datetime(raw_date)

        # Pokud je timezone-aware, převedeme na lokální čas
        if dt.tzinfo is not None:
            dt = dt.astimezone()

        return dt.date()

    except Exception:
        # nechceme, aby špatná hlavička shodila zpracování
        return date.today()


def get_text_body(msg: email.message.Message) -> str:
    """Vrátí text/plain body z e-mailu (bez příloh)."""
    if msg.is_multipart():
        for part in msg.walk():
            content_type = part.get_content_type()
            content_disposition = str(part.get("Content-Disposition") or "")
            if content_type == "text/plain" and "attachment" not in content_disposition.lower():
                payload = part.get_payload(decode=True)
                if payload is None:
                    continue
                charset = part.get_content_charset() or "utf-8"
                return payload.decode(charset, errors="ignore")
        return ""
    payload = msg.get_payload(decode=True)
    if payload is None:
        return ""
    charset = msg.get_content_charset() or "utf-8"
    return payload.decode(charset, errors="ignore")


def find_matching_rule(rules: list, from_header: str, subject: str, active_triggers: set[int] | None = None):
    """
    Match pravidla:
      - triggers: [1,2,...] (pokud je active_triggers zadané, musí se překrývat)
      - subject_contains: str | list[str]  (POVINNÉ: prázdné = nematchuje)
      - from_equals: str (volitelné; pokud je vyplněné, musí být obsaženo ve From)
    """
    from_lower = (from_header or "").lower()
    subj_lower = (subject or "").lower()

    def _needles(val) -> list[str]:
        if val is None:
            return []
        if isinstance(val, (list, tuple)):
            out = []
            for s in val:
                s2 = str(s).strip()
                if s2:
                    out.append(s2.lower())
            return out
        s = str(val).strip()
        return [s.lower()] if s else []

    for rule in rules:
        if active_triggers is not None:
            rule_triggers = rule.get("triggers")
            if rule_triggers:  # když je v pravidle uvedeno, filtruj
                try:
                    rule_triggers_set = {int(t) for t in rule_triggers}
                except Exception:
                    rule_triggers_set = set()
                if rule_triggers_set and rule_triggers_set.isdisjoint(active_triggers):
                    continue

        flt = rule.get("filter", {}) or {}
        f_from = str(flt.get("from_equals") or "").strip().lower()
        subj_needles = _needles(flt.get("subject_contains"))

        if not subj_needles:
            continue

        if not any(n in subj_lower for n in subj_needles):
            continue

        if f_from and f_from not in from_lower:
            continue

        return rule

    return None




# ====== ATTACHMENTS ======

def iter_attachments(msg: email.message.Message):
    """
    Iteruje přílohy jako (filename, bytes).
    """
    if not msg.is_multipart():
        return

    for part in msg.walk():
        content_disposition = str(part.get("Content-Disposition") or "")
        filename = part.get_filename()

        # typicky attachment; někdy filename existuje i bez 'attachment'
        if not filename and "attachment" not in content_disposition.lower():
            continue

        if filename:
            filename = decode_mime_header(filename).strip()

        payload = part.get_payload(decode=True)
        if not filename or payload is None:
            continue

        yield filename, payload


def _get_unique_path(path: Path) -> Path:
    if not path.exists():
        return path

    stem, suf = path.stem, path.suffix
    i = 2
    while True:
        candidate = path.parent / f"{stem}_{i}{suf}"
        if not candidate.exists():
            return candidate
        i += 1


def _safe_extract_zip_bytes(zip_bytes: bytes, target_dir: Path) -> List[Path]:
    """
    Bezpečně rozbalí ZIP z paměti (bez uložení .zip souboru).
    Vrátí seznam extrahovaných souborů.
    """
    extracted_files: List[Path] = []

    from io import BytesIO

    with zipfile.ZipFile(BytesIO(zip_bytes)) as z:
        for member in z.infolist():
            if member.is_dir():
                continue

            member_path = Path(member.filename)

            # ochrana proti Zip Slip
            resolved = (target_dir / member_path).resolve()
            if not str(resolved).startswith(str(target_dir.resolve())):
                continue

            resolved = _get_unique_path(resolved)
            resolved.parent.mkdir(parents=True, exist_ok=True)

            with z.open(member) as source, open(resolved, "wb") as target:
                target.write(source.read())

            extracted_files.append(resolved)

    return extracted_files


def save_attachments(msg: email.message.Message, target_dir: Path) -> List[Path]:
    """
    Uloží všechny přílohy do target_dir.
    Pokud je příloha ZIP, rozbalí ji přímo z paměti
    a uloží pouze jeho obsah (ZIP samotný se neukládá).

    Pokud název přílohy odpovídá trigger3.name_of_doc (např. Vyjadreni.pdf),
    uloží ji jako Puvodni_<název>, aby nepřepisovala generované PDF.
    """
    target_dir.mkdir(parents=True, exist_ok=True)
    saved: List[Path] = []

    cfg = load_config()
    t3 = cfg.get("trigger3") or {}
    name_of_doc = (t3.get("name_of_doc") or "").strip()
    name_of_doc_l = name_of_doc.lower() if name_of_doc else ""

    for filename, payload in iter_attachments(msg):

        if filename.lower().endswith(".zip"):
            try:
                extracted = _safe_extract_zip_bytes(payload, target_dir)
                saved.extend(extracted)
            except Exception as e:
                print(f"[ZIP] Chyba při rozbalování {filename}: {e}")

        else:
            if name_of_doc_l and filename.strip().lower() == name_of_doc_l:
                if not filename.startswith("Puvodni_"):
                    filename = f"Puvodni_{filename}"

            out = _get_unique_path(target_dir / filename)
            out.write_bytes(payload)
            saved.append(out)

    return saved


# ====== CLIENT ======

@dataclass
class ImapSettings:
    host: str
    user: str
    password: str
    folder: str = "INBOX"


class MailClient:
    def __init__(self, settings: ImapSettings):
        self.settings = settings
        self._imap: Optional[imaplib.IMAP4_SSL] = None

    def connect(self) -> None:
        self._imap = imaplib.IMAP4_SSL(self.settings.host)
        self._imap.login(self.settings.user, self.settings.password)
        self._imap.select(self.settings.folder)

    def logout(self) -> None:
        if self._imap is not None:
            try:
                self._imap.logout()
            finally:
                self._imap = None

    def list_all_uids(self) -> List[int]:
        if self._imap is None:
            raise RuntimeError("MailClient není připojený. Zavolej connect().")

        status, data = self._imap.uid("SEARCH", None, "ALL")
        if status != "OK":
            raise RuntimeError(f"Chyba při SEARCH: {status} {data}")

        return [int(x) for x in data[0].split()] if data and data[0] else []

    def fetch_message(self, uid: int) -> email.message.Message:
        if self._imap is None:
            raise RuntimeError("MailClient není připojený. Zavolej connect().")

        status, msg_data = self._imap.uid("FETCH", str(uid), "(RFC822)")
        if status != "OK":
            raise RuntimeError(f"Chyba při FETCH UID {uid}: {status}")

        raw_email = msg_data[0][1]
        return email.message_from_bytes(raw_email)
