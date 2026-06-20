"""Zápis dat do lokálního XLSX souboru."""

from __future__ import annotations

from pathlib import Path
from copy import copy
from typing import Any
import os
import time
from typing import Any, Dict, Optional
from datetime import date, datetime

from openpyxl import load_workbook
from openpyxl.worksheet.worksheet import Worksheet

from libs.config_utils import BASE_DIR, load_config, get_excel_settings
from libs.models import RequestData

from libs.excel_schema import FIELD_TO_HEADER


class ExcelFileLockedError(RuntimeError):
    """Soubor je nejspíš otevřený/zamčený a nejde do něj zapsat."""


def _get_excel_target() -> tuple[Path, str]:
    cfg = load_config()
    excel_cfg = get_excel_settings(cfg)

    excel_path_raw = (excel_cfg.get("path") or "").strip()
    sheet_name = (excel_cfg.get("sheet") or "").strip()

    if not excel_path_raw:
        raise ValueError("V config.yml chybí excel.path (cesta k XLSX souboru).")
    if not sheet_name:
        raise ValueError("V config.yml chybí excel.sheet (název listu v XLSX).")

    # Umožníme relativní cesty vůči složce projektu
    excel_path = Path(excel_path_raw)
    if not excel_path.is_absolute():
        excel_path = BASE_DIR / excel_path  # relativní cesty k projektu

    return excel_path, sheet_name

def get_excel_target() -> tuple[Path, str]:
    return _get_excel_target()


def _atomic_save_workbook(wb, target_path: Path) -> None:
    """Uloží workbook do temp souboru a pak atomicky nahradí originál (lokální FS)."""
    tmp_path = target_path.with_name(
        f"{target_path.name}.tmp.{os.getpid()}.{int(time.time() * 1000)}"
    )
    try:
        wb.save(tmp_path)
        os.replace(tmp_path, target_path)
    except PermissionError as e:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except Exception:
            pass
        raise ExcelFileLockedError(
            f"Excel soubor nelze zapsat (pravděpodobně je otevřený nebo zamčený): {target_path}"
        ) from e
    except OSError as e:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except Exception:
            pass
        raise ExcelFileLockedError(
            f"Excel soubor nelze zapsat (OS chyba): {target_path} ({e})"
        ) from e




def _is_empty_cell_value(v) -> bool:
    return v is None or (isinstance(v, str) and v.strip() == "")


def _find_last_data_row(ws: Worksheet, key_col: int, start_row: int = 2) -> int:
    """Najde poslední reálně vyplněný řádek podle klíčového sloupce.

    ws.max_row bývá nafouknutý formátováním / 'used range', proto jdeme odspodu.
    """
    for r in range(ws.max_row, start_row - 1, -1):
        if not _is_empty_cell_value(ws.cell(row=r, column=key_col).value):
            return r
    return start_row - 1  # žádná data => poslední je "před" start_row

def _with_excel_lock(target_path: Path, timeout_s: float = 30.0):
    lock_path = target_path.with_suffix(target_path.suffix + ".lock")
    start = time.time()
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            return lock_path
        except FileExistsError:
            if time.time() - start > timeout_s:
                raise ExcelFileLockedError(f"Excel je zamčený (lock): {target_path}")
            time.sleep(0.2)


def export_request_data(data: RequestData) -> int:
    """Zapíše nový řádek do lokálního XLSX souboru."""

    excel_path, sheet_name = _get_excel_target()
    if not excel_path.exists():
        raise FileNotFoundError(f"XLSX soubor neexistuje: {excel_path}")

    lock_path = _with_excel_lock(excel_path)
    try:
        wb = load_workbook(excel_path)
        if sheet_name not in wb.sheetnames:
            raise RuntimeError(
                f"V XLSX '{excel_path.name}' neexistuje list '{sheet_name}'. Dostupné: {wb.sheetnames}"
            )

        ws = wb[sheet_name]

        header_row = [c.value for c in ws[1]]
        if not header_row or all(_is_empty_cell_value(v) for v in header_row):
            raise RuntimeError(
                f"List '{sheet_name}' je prázdný – musí obsahovat záhlaví v prvním řádku."
            )

        header_to_col = {}
        for idx, h in enumerate(header_row, start=1):
            nh = normalize_header(h)
            if nh:
                header_to_col[nh] = idx

        key_header = normalize_header(FIELD_TO_HEADER["cislo_vyjadreni"])
        key_col = header_to_col.get(key_header)

        if key_col:
            last_row = _find_last_data_row(ws, key_col=key_col, start_row=2)
            new_row = last_row + 1
        else:
            new_row = ws.max_row + 1

        template_row = new_row - 1
        if template_row >= 2:
            for c in range(1, ws.max_column + 1):
                src = ws.cell(row=template_row, column=c)
                dst = ws.cell(row=new_row, column=c)

                if src.has_style:
                    dst._style = copy(src._style)
                dst.number_format = src.number_format
                dst.font = copy(src.font)
                dst.fill = copy(src.fill)
                dst.border = copy(src.border)
                dst.alignment = copy(src.alignment)
                dst.protection = copy(src.protection)
                dst.comment = None

        for field, header_text in FIELD_TO_HEADER.items():
            col = header_to_col.get(normalize_header(header_text))
            if not col:
                continue

            raw_value = data.get(field)
            if raw_value is None or raw_value == "":
                continue

            if field in ("pozaduje_dgn", "lhuta_vyrizeni"):
                if not raw_value:
                    continue
                value_to_write = "Ano"
            else:
                value_to_write = raw_value

            cell = ws.cell(row=new_row, column=col)

            if field in ("cislo_vyjadreni", "zadatel_ico", "cena"):
                try:
                    cell.value = int(str(value_to_write).strip())
                    cell.number_format = "General"  # přebije případný "Text" (@)
                except Exception:
                    cell.value = str(value_to_write)
            else:
                cell.value = str(value_to_write)

        _atomic_save_workbook(wb, excel_path)
        try:
            wb.close()
        except Exception:
            pass

        print(f"Zapsán nový řádek do XLSX: {excel_path} (list: {sheet_name}, row: {new_row})")
        return int(data["cislo_vyjadreni"])

    finally:
        try:
            lock_path.unlink()
        except Exception:
            pass



def normalize_header(s: str) -> str:
    return " ".join(str(s or "").replace("\u00a0", " ").replace("\n", " ").split()).strip()


def update_request_field_by_cislo(
    cislo_vyjadreni: int | str,
    field_name: str,
    value: Any,
) -> None:
    """
    Najde řádek podle cislo_vyjadreni a zapíše `value` do sloupce odpovídajícího `field_name`.

    - field_name je interní název pole (např. "stav", "zadatel_email", "cena", ...)
    - hlavička v Excelu se bere z excel_schema.FIELD_TO_HEADER
    """

    if field_name not in FIELD_TO_HEADER:
        raise ValueError(f"Neznámé pole '{field_name}' – není v excel_schema.FIELD_TO_HEADER.")

    cislo_str = str(cislo_vyjadreni).strip()
    if not cislo_str:
        raise ValueError("Chybí cislo_vyjadreni – nelze aktualizovat řádek v Excelu.")

    excel_path, sheet_name = _get_excel_target()

    lock_path = _with_excel_lock(excel_path)
    try:
        wb = load_workbook(excel_path)
        if sheet_name not in wb.sheetnames:
            raise RuntimeError(
                f"V XLSX '{excel_path.name}' neexistuje list '{sheet_name}'. Dostupné: {wb.sheetnames}"
            )

        ws = wb[sheet_name]

        headers = {}
        for idx, cell in enumerate(ws[1], start=1):
            if cell.value is None:
                continue
            h = normalize_header(cell.value)
            if h:
                headers[h] = idx

        header_cislo = FIELD_TO_HEADER.get("cislo_vyjadreni")
        if not header_cislo:
            raise ValueError("V excel_schema.FIELD_TO_HEADER chybí mapování pro 'cislo_vyjadreni'.")

        col_cislo = headers.get(normalize_header(header_cislo))
        if not col_cislo:
            raise ValueError(f"V Excelu chybí sloupec '{header_cislo}' (pro cislo_vyjadreni).")

        target_header = FIELD_TO_HEADER[field_name]
        col_target = headers.get(normalize_header(target_header))
        if not col_target:
            raise ValueError(f"V Excelu chybí sloupec '{target_header}' (pro pole '{field_name}').")

        target_row = None
        for r in range(2, ws.max_row + 1):
            v = ws.cell(row=r, column=col_cislo).value
            if v is None:
                continue
            if str(v).strip() == cislo_str:
                target_row = r
                break

        if target_row is None:
            raise ValueError(f"Řádek s cislo_vyjadreni={cislo_str} nebyl v Excelu nalezen.")

        cell = ws.cell(row=target_row, column=col_target)

        if field_name in {"fa"}:  # hodnota musí zůstat textová, ne číslo
            s = str(value).replace('"', '""')
            cell.value = f'="{s}"'
        else:
            cell.value = value

        _atomic_save_workbook(wb, excel_path)

    finally:
        try:
            lock_path.unlink()
        except Exception:
            pass
        
def _s(v: Any) -> str:
    return str(v or "").strip()

class ExcelRowNotFoundError(RuntimeError):
    """V XLSX nebyl nalezen řádek pro zadané cislo_vyjadreni."""
    pass
        
     
def load_excel_row_by_cislo(cislo_vyjadreni: str) -> Dict[str, Any]:
    """
    Vrátí dict {field_name -> value} pro řádek s daným cislo_vyjadreni.
    Field názvy jsou interní (dle excel_schema.FIELD_TO_HEADER).
    """
    cislo_vyjadreni = _s(cislo_vyjadreni)
    if not cislo_vyjadreni:
        raise ValueError("cislo_vyjadreni je prázdné")


    xlsx_path, sheet_name = _get_excel_target()
    wb = load_workbook(xlsx_path, data_only=True)

    ws = wb[sheet_name]

    headers: Dict[str, int] = {}
    for idx, cell in enumerate(ws[1], start=1):
        if cell.value is None:
            continue
        h = normalize_header(cell.value)
        if h:
            headers[h] = idx

    h_cislo = normalize_header(FIELD_TO_HEADER["cislo_vyjadreni"])
    if h_cislo not in headers:
        raise RuntimeError(f"V XLSX chybí hlavička '{h_cislo}' (cislo_vyjadreni).")

    cislo_col = headers[h_cislo]

    target_row: Optional[int] = None
    for r in range(2, ws.max_row + 1):
        v = _s(ws.cell(row=r, column=cislo_col).value)
        if v == cislo_vyjadreni:
            target_row = r
            break

    if target_row is None:
        raise ExcelRowNotFoundError(
            f"V XLSX jsem nenašel cislo_vyjadreni='{cislo_vyjadreni}'."
        )

    # build header->field reverse map
    header_to_field = {hdr: field for field, hdr in FIELD_TO_HEADER.items()}

    out: Dict[str, Any] = {}

    for hdr, col in headers.items():
        field = header_to_field.get(hdr)
        if not field:
            continue
        val = ws.cell(row=target_row, column=col).value

        if field == "datum_trigger2" and val:
          # pokud je to datetime nebo date
          if isinstance(val, (datetime, date)):
               dt = val
          else:
               # pokud je to string (např. "2026-02-18")
               dt = datetime.fromisoformat(str(val))

          val = dt.strftime("%-d.%-m.%Y") 

        out[field] = val

    return out
