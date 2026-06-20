from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List

from openpyxl import load_workbook
from datetime import date, datetime

from libs.config_utils import get_excel_settings
from libs.excel_schema import FIELD_TO_HEADER
from libs.excel_export import normalize_header

from libs.config_utils import load_config, get_excel_settings, BASE_DIR
from pathlib import Path


@dataclass(frozen=True)
class ExcelRow:
    row_index: int
    values: Dict[str, Any]  # internal field_name -> value


def _norm(v: Any) -> str:
    return str(v or "").strip()


def iter_rows_matching_trigger3(
    *,
    allowed_states: Iterable[str],
    allowed_kolize_values: Iterable[str],
) -> List[ExcelRow]:
    """
    Načte XLSX a vrátí řádky, které mají:
      - stav ∈ allowed_states
      - kolize ∈ allowed_kolize_values
    """
    cfg = load_config()
    excel_cfg = get_excel_settings(cfg)

    xlsx_path = (excel_cfg.get("path") or "").strip()
    sheet_name = (excel_cfg.get("sheet") or "").strip()

    p = Path(xlsx_path)
    if not p.is_absolute():
        p = BASE_DIR / p

    wb = load_workbook(p, data_only=True)

    if not xlsx_path:
        raise ValueError("V config.yml chybí excel.path (cesta k XLSX souboru).")
    if not sheet_name:
        raise ValueError("V config.yml chybí excel.sheet (název listu v XLSX).")

    ws = wb[sheet_name]

    headers: Dict[str, int] = {}
    for idx, cell in enumerate(ws[1], start=1):
        if cell.value is None:
            continue
        h = normalize_header(cell.value)
        if h:
            headers[h] = idx

    header_to_field = {hdr: field for field, hdr in FIELD_TO_HEADER.items()}

    def get_cell(row_idx: int, header: str) -> Any:
        col = headers.get(header)
        return ws.cell(row=row_idx, column=col).value if col else None

    h_stav = normalize_header(FIELD_TO_HEADER["stav"])
    h_kolize = normalize_header(FIELD_TO_HEADER["kolize"])
    h_odeslat = normalize_header(FIELD_TO_HEADER["odeslat_dne"])

    allowed_states_n = {s.strip().lower() for s in allowed_states}
    allowed_kolize_n = {s.strip().lower() for s in allowed_kolize_values}

    today = date.today()

    out: List[ExcelRow] = []
    for r in range(2, ws.max_row + 1):
        stav = _norm(get_cell(r, h_stav))
        kolize = _norm(get_cell(r, h_kolize))
        odeslat_raw = get_cell(r, h_odeslat)

        # 1) stav
        if stav.lower() not in allowed_states_n:
            continue

        # 2) kolize
        if kolize.lower() not in allowed_kolize_n:
            continue

          # 3) odeslat_dne <= dnes (pokud není vyplněno → bereme jako dnes)
        if not odeslat_raw:
           odeslat_date = today
        else:
          if isinstance(odeslat_raw, datetime):
               odeslat_date = odeslat_raw.date()
          elif isinstance(odeslat_raw, date):
               odeslat_date = odeslat_raw
          else:
               try:
                    odeslat_date = datetime.strptime(str(odeslat_raw), "%d.%m.%Y").date()
               except Exception:
                    continue

        if odeslat_date > today:
          continue

        vals: Dict[str, Any] = {}
        for hdr, c in headers.items():
            field = header_to_field.get(hdr)
            if not field:
                continue
            vals[field] = ws.cell(row=r, column=c).value

        out.append(ExcelRow(row_index=r, values=vals))

    return out
