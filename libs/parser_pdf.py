from pathlib import Path
import pdfplumber
import re


def _clean_lines(text: str) -> list[str]:
    """Trim + vyhoď prázdné řádky."""
    return [l.strip() for l in (text or "").splitlines() if l.strip()]

def strip_quotes(value: str) -> str:
    """
    Odstraní běžné varianty uvozovek na začátku a konci řetězce.
    """
    if not value:
        return value

    # běžné ASCII + typografické CZ/EN uvozovky
    quotes = '"\'„“‚‘’'

    return value.strip().strip(quotes).strip()


def _parse_zadatel_block(zadatel_block: list[str], data: dict) -> None:
    """
    Zadatel block je seznam řádků mezi 'Žadatel:' a 'Firma'.
    Cíl: zadatel_nazev, zadatel_jmeno, zadatel_adresa dle pravidel:

    - firma+osoba: nazev=firma, jmeno=osoba, adresa=ulice, psc mesto
    - fyzická osoba: nazev=jmeno, jmeno=jmeno, adresa=ulice, psc mesto

    Prázdné řádky jsou už venku.
    Pokud je v bloku 'IČO:' tak ho uložíme do zadatel_ico a adresu bereme jen nad IČO.
    """
    if not zadatel_block:
        return
    
     # Odstraň případnou přilepenou část z pravého sloupce
    cleaned = []
    for l in zadatel_block:
        if "Evid." in l:
            l = l.split("Evid.", 1)[0].strip()
        if l:
            cleaned.append(l)
    zadatel_block = cleaned

    # Najdi případné IČO a ořízni blok pro účely identifikace/adresy
    ico_index = None
    for i, l in enumerate(zadatel_block):
        if l.startswith("IČO:"):
            ico_index = i
            data["zadatel_ico"] = l.split("IČO:", 1)[1].strip()
            break

    core = zadatel_block[:ico_index] if ico_index is not None else zadatel_block
    if not core:
        return

    # Adresa: vždy poslední 2 řádky (ulice + PSC město)
    if len(core) >= 2:
        ulice = core[-2]
        psc_mesto = core[-1]
        data["zadatel_adresa"] = f"{ulice}, {psc_mesto}"
    else:
        data["zadatel_adresa"] = None

    # Rozlišení firma+osoba vs fyzická osoba:
    # - firma+osoba typicky má aspoň 4 řádky v core: firma, osoba, ulice, psc
    # - fyzická osoba typicky má 3 řádky: osoba, ulice, psc
    if len(core) >= 4:
        firma = core[0]
        osoba = core[1]
        data["zadatel_nazev"] = firma
        data["zadatel_jmeno"] = osoba
    else:
        osoba = core[0]
        data["zadatel_nazev"] = osoba
        data["zadatel_jmeno"] = osoba


def parse_page1(text: str) -> dict:
    data = {}
    lines = _clean_lines(text)

    m = re.search(r"Evid\. číslo žádosti:\s*([0-9]+)", text)
    if m:
        data["evid_cislo_zadosti"] = m.group(1)

    m = re.search(r"Evid\. číslo subjektu:\s*([0-9]+)", text)
    if m:
        data["evid_cislo_subjektu"] = m.group(1)

    try:
        idx_zadatel = next(i for i, l in enumerate(lines) if l.startswith("Žadatel:"))
    except StopIteration:
        idx_zadatel = None

    idx_t = None
    for i, l in enumerate(lines):
        if "Firma" in l:
            idx_t = i
            break

    if idx_zadatel is not None and idx_t is not None and idx_t > idx_zadatel:
        zadatel_block = lines[idx_zadatel + 1 : idx_t]
        _parse_zadatel_block(zadatel_block, data)

    data["duvod"] = "Vyjádření k existenci sítí"

    for i, line in enumerate(lines):
        if line.startswith("Název akce"):
            if i + 1 < len(lines):
                data["nazev_akce"] = strip_quotes(lines[i + 1])
            break

    try:
        idx_stav = next(i for i, l in enumerate(lines) if l.startswith("Údaje o stavebníkovi"))
    except StopIteration:
        idx_stav = None

    idx_prilohy = None
    for i, l in enumerate(lines):
        if l.startswith("Přílohy"):
            idx_prilohy = i
            break

    if idx_stav is not None and idx_prilohy is not None and idx_prilohy > idx_stav:
        stavebnik_block = lines[idx_stav + 1 : idx_prilohy]
        if stavebnik_block:
            data["stavebnik_jmeno"] = stavebnik_block[0]
            if len(stavebnik_block) > 1:
                addr_lines = stavebnik_block[1:]
                data["stavebnik_adresa"] = ", ".join(addr_lines)

    m = re.search(r"E-?mail:\s*([A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,})", text, re.IGNORECASE)
    if m:
        data["zadatel_email"] = m.group(1).strip()

    return data


def normalize_katastralni_uzemi(value: str) -> str:
    """
    Lehké dočištění formátu katastrálního území:
    - sjednotí vícenásobné mezery
    - doplní mezeru před '(' a za ')', pokud chybí
    - vloží mezeru mezi písmena a čísla na hraně
    """
    v = value.strip()

    # sloučí víc mezer dohromady
    v = re.sub(r"\s+", " ", v)

    # mezera před '(' pokud chybí
    v = re.sub(r"(?<=\S)\(", " (", v)

    # mezera za ')' pokud chybí
    v = re.sub(r"\)(?=\S)", ") ", v)

    # mezera mezi písmenem a číslem (Hodolany 710873 apod.)
    v = re.sub(r"([A-Za-zÁ-ž])(\d)", r"\1 \2", v)

    return v.strip()


def parse_page3(text: str, data: dict) -> None:
    if not text:
        return

    m = re.search(r"Katastrální\s+území:\s*(.+)", text)
    if m:
        raw_val = m.group(1).strip()
        data["katastralni_uzemi"] = normalize_katastralni_uzemi(raw_val)
        return

    lines = [l.strip() for l in text.splitlines() if l.strip()]
    for line in lines:
        if "Katastrální" in line and "území" in line and ":" in line:
            parts = line.split(":", 1)
            raw_val = parts[1].strip()
            data["katastralni_uzemi"] = normalize_katastralni_uzemi(raw_val)
            break


def parse_pdf(pdf_path: Path) -> dict:
    """
    Načte 1. stranu PDF (žadatel, stavebník, atd.)
    a 3. stranu (Katastrální území), vrátí dict.
    """
    data: dict = {}

    with pdfplumber.open(pdf_path) as pdf:
        first_page = pdf.pages[0]
        text1 = first_page.extract_text(x_tolerance=1, y_tolerance=1) or ""
        data.update(parse_page1(text1))

        # 3. stránka – katastrální území (index 2)
        if len(pdf.pages) >= 3:
            page3 = pdf.pages[2]
            text3 = page3.extract_text() or ""
            parse_page3(text3, data)

    return data
