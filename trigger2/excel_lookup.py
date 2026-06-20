from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List

from openpyxl import load_workbook

from libs.config_utils import load_config, get_excel_settings
from libs.excel_schema import FIELD_TO_HEADER


@dataclass(frozen=True)
class ExcelMatch:
    vs: str
    cislo_vyjadreni: str
    row: Dict[str, Any]  # budoucí rozšíření: email, jméno, atd.


def _get_excel_target() -> tuple[str, str]:
    cfg = load_config()
    excel_cfg = get_excel_settings(cfg)

    xlsx_path = (excel_cfg.get("path") or "").strip()
    sheet_name = (excel_cfg.get("sheet") or "").strip()

    if not xlsx_path:
        raise ValueError("V config.yml chybí excel.path (cesta k XLSX souboru).")
    if not sheet_name:
        raise ValueError("V config.yml chybí excel.sheet (název listu v XLSX).")

    return xlsx_path, sheet_name


def _norm(v: Any) -> str:
    if v is None:
        return ""
    return str(v).strip()


def find_rows_by_vs_and_state(
    found_vs: List[str],
    *,
    required_state: str = "Zálohová faktura odeslána",
) -> List[ExcelMatch]:
    """
    Najde v Excelu řádky, kde:
      - stav == required_state
      - vs je v seznamu found_vs

    Vrací list ExcelMatch (obsahuje vs, cislo_vyjadreni a row dict pro budoucí použití).
    """

    if not found_vs:
        return []

    xlsx_path, sheet_name = _get_excel_target()

    wb = load_workbook(xlsx_path, data_only=True)
    if sheet_name not in wb.sheetnames:
        raise RuntimeError(
            f"V XLSX '{xlsx_path}' neexistuje list '{sheet_name}'. Dostupné: {wb.sheetnames}"
        )

    ws = wb[sheet_name]

    headers: Dict[str, int] = {}
    for idx, cell in enumerate(ws[1], start=1):
        h = _norm(cell.value)
        if h:
            headers[h] = idx

    header_vs = FIELD_TO_HEADER["vs"]
    header_stav = FIELD_TO_HEADER["stav"]
    header_cislo = FIELD_TO_HEADER["cislo_vyjadreni"]

    col_vs = headers.get(header_vs)
    col_stav = headers.get(header_stav)
    col_cislo = headers.get(header_cislo)

    missing = [h for h, c in [(header_vs, col_vs), (header_stav, col_stav), (header_cislo, col_cislo)] if not c]
    if missing:
        raise ValueError(f"V Excelu chybí sloupce: {', '.join(missing)}")

    vs_set = {str(v).strip() for v in found_vs if str(v).strip()}

    matches: List[ExcelMatch] = []

    for r in range(2, ws.max_row + 1):
        vs_val = _norm(ws.cell(row=r, column=col_vs).value)
        if not vs_val or vs_val not in vs_set:
            continue

        stav_val = _norm(ws.cell(row=r, column=col_stav).value)
        if stav_val != required_state:
            continue

        cislo_val = _norm(ws.cell(row=r, column=col_cislo).value)
        if not cislo_val:
            continue

        row_data: Dict[str, Any] = {}
        for field, header_text in FIELD_TO_HEADER.items():
            c = headers.get(header_text)
            if not c:
                continue
            row_data[field] = ws.cell(row=r, column=c).value

        matches.append(ExcelMatch(vs=vs_val, cislo_vyjadreni=cislo_val, row=row_data))

    return matches


def find_rows_by_vs(found_vs: List[str]) -> List[ExcelMatch]:
    """
    Najde v Excelu řádky, kde:
      - vs je v seznamu found_vs
    (bez filtru stav)

    Vrací list ExcelMatch (vs, cislo_vyjadreni, row dict).
    """
    if not found_vs:
        return []

    xlsx_path, sheet_name = _get_excel_target()

    wb = load_workbook(xlsx_path, data_only=True)
    if sheet_name not in wb.sheetnames:
        raise RuntimeError(
            f"V XLSX '{xlsx_path}' neexistuje list '{sheet_name}'. Dostupné: {wb.sheetnames}"
        )

    ws = wb[sheet_name]

    headers: Dict[str, int] = {}
    for idx, cell in enumerate(ws[1], start=1):
        h = _norm(cell.value)
        if h:
            headers[h] = idx

    header_vs = FIELD_TO_HEADER["vs"]
    header_cislo = FIELD_TO_HEADER["cislo_vyjadreni"]

    col_vs = headers.get(header_vs)
    col_cislo = headers.get(header_cislo)

    missing = [h for h, c in [(header_vs, col_vs), (header_cislo, col_cislo)] if not c]
    if missing:
        raise ValueError(f"V Excelu chybí sloupce: {', '.join(missing)}")

    vs_set = {str(v).strip() for v in found_vs if str(v).strip()}
    matches: List[ExcelMatch] = []

    for r in range(2, ws.max_row + 1):
        vs_val = _norm(ws.cell(row=r, column=col_vs).value)
        if not vs_val or vs_val not in vs_set:
            continue

        cislo_val = _norm(ws.cell(row=r, column=col_cislo).value)

        row_data: Dict[str, Any] = {}
        for field, header_text in FIELD_TO_HEADER.items():
            c = headers.get(header_text)
            if not c:
                continue
            row_data[field] = ws.cell(row=r, column=c).value

        matches.append(ExcelMatch(vs=vs_val, cislo_vyjadreni=cislo_val, row=row_data))

    return matches

