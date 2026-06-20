"""Ruční odeslání ZFA e-mailem.

Použití:
  python3 trigger1/send_zfa.py <cislo_vyjadreni> <email> <nazev_pdf>
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent))

from libs.config_utils import load_config
from libs.mail_sender import send_email, load_smtp_config
from libs.main_utils import str_replace_zadost_o
from libs.excel_export import load_excel_row_by_cislo, ExcelRowNotFoundError


cc_addr = "vyjadreni@firma.cz"


def main():
    if len(sys.argv) != 4:
        print("Použití: send_zfa.py <cislo_vyjadreni> <email> <nazev_pdf>")
        sys.exit(1)

    cislo_vyjadreni = str(sys.argv[1]).strip()
    to_email = str(sys.argv[2]).strip()
    pdf_name = str(sys.argv[3]).strip()

    if not cislo_vyjadreni:
        raise ValueError("cislo_vyjadreni je prázdné")

    if not to_email or "@" not in to_email:
        raise ValueError(f"Neplatný e-mail: {to_email}")

    if not pdf_name.lower().endswith(".pdf"):
        raise ValueError(f"Neplatný název PDF: {pdf_name}")

    config = load_config()
    settings = config.get("settings", {}) or {}
    email_cfg = config.get("email", {}) or {}
    storage_cfg = config.get("storage", {}) or {}

    base_path = storage_cfg.get("base_path")
    if not base_path:
        raise ValueError("V config.yml chybí storage.base_path")

    try:
        row = load_excel_row_by_cislo(cislo_vyjadreni)
    except ExcelRowNotFoundError as e:
        raise RuntimeError(f"Řádek pro č.v. {cislo_vyjadreni} nebyl nalezen") from e

    nazev_akce = (row.get("nazev_akce") or "").strip()
    duvod = (row.get("duvod") or "vyjádření").strip()

    pdf_path = Path(base_path) / str(cislo_vyjadreni) / pdf_name

    if not pdf_path.exists() or not pdf_path.is_file():
        raise FileNotFoundError(f"PDF neexistuje: {pdf_path}")

    invoice_number = Path(pdf_name).stem

    subject = f"Zálohová faktura {invoice_number} {nazev_akce}".strip()

    duvod_clean = str_replace_zadost_o(duvod.lower())
    body_template = email_cfg.get("body") or ""
    body = body_template.format(typ_zadosti=duvod_clean)

    smtp_cfg = load_smtp_config(settings)

    send_email(
        cfg=smtp_cfg,
        to=to_email,
        cc=cc_addr,
        subject=subject,
        body_text=body,
        attachments=[pdf_path],
    )

    print(f"[OK] E-mail odeslán na: {to_email}")
    print(f"[OK] Příloha: {pdf_path}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"[ERROR] {e}")
        sys.exit(1)