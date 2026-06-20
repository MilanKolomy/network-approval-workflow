from __future__ import annotations

from pathlib import Path
import shutil

from libs.storage_utils import ensure_request_folder


def store_invoice_pdf(
    *,
    src_pdf: str | Path,
    cislo_vyjadreni: str | int,
    target_filename: str | None = None,
) -> Path:
    """
    Uloží PDF faktury do složky vyjádření:
      <storage.base_path>/<cislo_vyjadreni>/<soubor>.pdf

    - src_pdf: cesta k PDF (typicky /mnt/pohoda_export/FA_....pdf)
    - target_filename: pokud None, použije se basename ze src_pdf
    - pokud cílový soubor existuje, přepíše se
    """
    src = Path(src_pdf)
    if not src.exists():
        raise FileNotFoundError(f"Zdrojové PDF neexistuje: {src}")
    if not src.is_file():
        raise ValueError(f"Zdroj není soubor: {src}")

    target_dir = ensure_request_folder(cislo_vyjadreni)

    name = (target_filename or src.name).strip()
    if not name:
        raise ValueError("Cílový název souboru je prázdný")

    dst = target_dir / name

    try:
        if dst.exists():
            dst.unlink()
    except Exception as e:
        raise RuntimeError(f"Nelze přepsat existující soubor: {dst} ({e})") from e

    shutil.copy2(src, dst)
    return dst
