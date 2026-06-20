from __future__ import annotations

import re
import html
from typing import List
from datetime import datetime
from pathlib import Path

from libs.models import RequestData
from libs.numbering import get_next_cislo_vyjadreni
from libs.mail_client import save_attachments
from libs.excel_export import load_excel_row_by_cislo, ExcelRowNotFoundError

from trigger1.handler_context import get_handler_context
from trigger1.pdf_handler import clear_download_dir  # sdílíme stejnou utilitu
from trigger1.parser_pdf_duvod_prodlouzeni import extract_prodlouzeni_info_from_pdf

PRODLOUZENI_LABEL = "Žádost o prodloužení vyjádření/souhlasu"


def _html_like_to_lines(body: str) -> List[str]:
    if not body:
        return []

    text = body.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)

    lines = [l.strip() for l in text.split("\n")]
    return [l for l in lines if l]


def _normalize_space(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


EMAIL_RE = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.IGNORECASE)


def extract_email_near_label(body: str) -> str | None:
    m = re.search(r"e-?mail\s*:", body, flags=re.IGNORECASE)
    if not m:
        return None

    snippet = body[m.start(): m.start() + 300]
    m2 = EMAIL_RE.search(snippet)
    return m2.group(0) if m2 else None


def parse_text_email_body(body: str) -> RequestData:
    lines = _html_like_to_lines(body)
    data: RequestData = {}

    def find_value(prefix: str) -> str | None:
        for line in lines:
            if line.startswith(prefix):
                return _normalize_space(line.split(":", 1)[1])
        return None

    typ_zadosti = find_value("Typ žádosti")
    if typ_zadosti:
        data["duvod"] = typ_zadosti

    zadatel_firma = find_value("Firma")
    if zadatel_firma:
        data["zadatel_nazev"] = zadatel_firma

    zadatel_adresa = find_value("Adresa")
    if zadatel_adresa:
        data["zadatel_adresa"] = zadatel_adresa

    zadatel_ico = find_value("IČO")
    if zadatel_ico:
        data["zadatel_ico"] = zadatel_ico

    jmeno_kontaktni_osoby = find_value("Jméno kontaktní osoby")
    if jmeno_kontaktni_osoby:
        data["zadatel_jmeno"] = jmeno_kontaktni_osoby

    zadatel_email = extract_email_near_label(body)
    if zadatel_email:
        data["zadatel_email"] = zadatel_email

    idx_stavebnik = None
    for i, line in enumerate(lines):
        if line.startswith("Stavebník"):
            idx_stavebnik = i
            break

    if idx_stavebnik is not None:
        for line in lines[idx_stavebnik + 1:]:
            if line.startswith("Firma"):
                val = _normalize_space(line.split(":", 1)[1])
                data["stavebnik_jmeno"] = val
            elif line.startswith("Adresa"):
                val = _normalize_space(line.split(":", 1)[1])
                data["stavebnik_adresa"] = val
            elif line.startswith("Akce") or line.startswith("Zájmová oblast"):
                break

    akce = find_value("Akce")
    if akce:
        data["nazev_akce"] = akce

    for line in lines:
        if "Zájmová oblast" in line:
            parts = line.split(":", 1)
            if len(parts) == 2:
                kat = _normalize_space(parts[1])
                data["katastralni_uzemi"] = kat
            break

    pozaduje_dgn = find_value("Požaduje DGN")
    if pozaduje_dgn and "ano" in pozaduje_dgn.lower():
        data["pozaduje_dgn"] = "Ano"

    lhuta = find_value("Lhůta vyjádření")
    if lhuta and "Požaduji přednostní vyřízení" in lhuta:
        data["lhuta_vyrizeni"] = "Požaduji přednostní vyřízení"

    return data


def _is_prodlouzeni(duvod: str | None) -> bool:
    return (duvod or "").strip().lower() == PRODLOUZENI_LABEL.lower()


def _pick_pdf_for_prodlouzeni(saved_paths: List[Path], duvod, zadatel_email, datum_prijeti) -> Path:
    """
    Najde PDF, které obsahuje 'Číslo vyjádření:' (tj. naše vyjádření).
    Nespoléhá na název souboru.
    """
    pdfs = [p for p in saved_paths if p.suffix.lower() == ".pdf"]
    if not pdfs:
        raise RuntimeError("Pro prodloužení nebyla nalezena žádná PDF příloha.")

    last_err: Exception | None = None
    for p in pdfs:
        try:
            extract_prodlouzeni_info_from_pdf(p)  # ověření, že je to správné PDF
            return p
        except Exception as e:
            last_err = e

    raise RuntimeError(
        f"Nepodařilo se identifikovat správné PDF pro prodloužení ({duvod}, zadatel: {zadatel_email}, datum: {datum_prijeti}). Poslední chyba: {last_err}"
    )

def _s(v):
    return str(v or "").strip()

class ProdlouzeniNotFoundInExcelError(Exception):
    def __init__(
        self,
        *,
        cislo_vyjadreni: str,
        cislo_jednaci: str | None,
        email_date: datetime,
    ) -> None:
        self.cislo_vyjadreni = cislo_vyjadreni
        self.cislo_jednaci = cislo_jednaci
        self.email_date = email_date

        super().__init__(
            f"Prodloužení: v Excelu nebyl nalezen původní řádek pro č.v. '{cislo_vyjadreni}'."
        )

def handle_text_email(body: str):
    ctx = get_handler_context()
    download_dir = ctx.downloads_dir

    clear_download_dir(download_dir)
    saved_paths = save_attachments(ctx.msg, download_dir)

    data = parse_text_email_body(body)

    data["datum_prijeti"] = ctx.email_date.strftime("%d.%m.%Y")
    data["handler_typ"] = "web-form"

    # --- speciální naplnění dat pro prodloužení ---
    if _is_prodlouzeni(data.get("duvod")):
        # vezmeme jen duvod + zadatel_email z mailu, zbytek přepíšeme z Excelu
        duvod = data.get("duvod")
        zadatel_email = data.get("zadatel_email")

        pdf_path = _pick_pdf_for_prodlouzeni(saved_paths, duvod, zadatel_email, data["datum_prijeti"])
        info = extract_prodlouzeni_info_from_pdf(pdf_path)

        try:
            row = load_excel_row_by_cislo(info.cislo_vyjadreni)
        except ExcelRowNotFoundError:
            raise ProdlouzeniNotFoundInExcelError(
                cislo_vyjadreni=info.cislo_vyjadreni,
                cislo_jednaci=info.cislo_jednaci,
                email_date=ctx.email_date,
            )
     

        # přepíšeme data z původního řádku (kopie)
        for k in [
            "zadatel_nazev",
            "zadatel_adresa",
            "zadatel_ico",
            "zadatel_jmeno",
            "stavebnik_jmeno",
            "nazev_akce",
            "katastralni_uzemi",
        ]:
            data[k] = _s(row.get(k))

        # vrátíme zpět hodnoty z mailu (mají přednost)
        if duvod:
            data["duvod"] = duvod
        if zadatel_email:
            data["zadatel_email"] = zadatel_email

    data["cislo_vyjadreni"] = int(get_next_cislo_vyjadreni())

    extracted_dir = download_dir
    return data, extracted_dir

class EmailNotEligibleError(Exception):
    """E-mail nemá očekávaná data pro tento handler – není to chyba programu."""
    pass