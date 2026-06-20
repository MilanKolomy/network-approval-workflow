"""numbering.py – zjištění dalšího čísla vyjádření z lokálního XLSX.

Číslo se bere z listu definovaného v config.yml (excel.sheet), ze sloupce A
od řádku 2 (A1 je hlavička "Číslo vyjádření").
"""

from __future__ import annotations

from openpyxl import load_workbook

from libs.excel_export import _get_excel_target


def get_next_cislo_vyjadreni() -> int:
    """Vrátí další číslo vyjádření (poslední neprázdné + 1).

    Pokud v tabulce není žádné číslo, vrací 1.
    """

    excel_path, sheet_name = _get_excel_target()

    if not excel_path.exists():
        # Když soubor neexistuje, radši failneme explicitně (uživatel očekává
        # konkrétní šablonu se správnými sloupci).
        raise FileNotFoundError(f"XLSX soubor neexistuje: {excel_path}")

    wb = load_workbook(excel_path, read_only=True, data_only=True)
    if sheet_name not in wb.sheetnames:
        raise RuntimeError(
            f"V XLSX '{excel_path.name}' neexistuje list '{sheet_name}'. Dostupné: {wb.sheetnames}"
        )

    ws = wb[sheet_name]

    last_value = None
    # sloupec A, od řádku 2
    for row in ws.iter_rows(min_row=2, min_col=1, max_col=1, values_only=True):
        v = row[0]
        if v is None:
            continue
        s = str(v).strip()
        if s != "":
            last_value = s

    if last_value is None:
        return 1

    try:
        n = int(last_value)
    except ValueError:
        digits = "".join(ch for ch in last_value if ch.isdigit())
        n = int(digits) if digits else 0

    return n + 1
