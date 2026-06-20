from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Optional, Union

import pdfplumber


@dataclass(frozen=True)
class ProdlouzeniPdfInfo:
    cislo_vyjadreni: str
    cislo_jednaci: Optional[str] = None


_CISLO_VYJ_RE = re.compile(r"Číslo\s+vyjádření\s*:\s*(\d+)", re.IGNORECASE)
_CJ_RE = re.compile(r"Číslo\s+jednací\s*:\s*([^\s]+)", re.IGNORECASE)

def extract_prodlouzeni_info_from_pdf(pdf_path: Union[str, Path]) -> ProdlouzeniPdfInfo:
    """
    Vytáhne z PDF:
      - 'Číslo vyjádření' (povinné)
      - 'Číslo jednací' (povinné)

    U starších dokumentů může být hodnota 'Číslo vyjádření' mimo stejný řádek,
    proto se použije fallback z 'Čísla jednacího' -> část před '/'.
    """
    pdf_path = Path(pdf_path)

    text_parts: list[str] = []
    with pdfplumber.open(str(pdf_path)) as pdf:
        for page in pdf.pages:
            t = page.extract_text() or ""
            if t.strip():
                text_parts.append(t)

    text = "\n".join(text_parts)

    if not text.strip():
        raise RuntimeError(
            f"PDF '{pdf_path.name}' neobsahuje čitelný text (extract_text prázdný)."
        )

    text = re.sub(r"\s+", " ", text)

    m_vyj = _CISLO_VYJ_RE.search(text)
    m_cj = _CJ_RE.search(text)

    if not m_cj:
        raise RuntimeError(
            f"PDF '{pdf_path.name}' neobsahuje očekávané 'Číslo jednací'."
        )

    cislo_jednaci = m_cj.group(1).strip()

    if m_vyj:
        cislo_vyjadreni = m_vyj.group(1).strip()
    else:
        if "/" not in cislo_jednaci:
            raise RuntimeError(
                f"PDF '{pdf_path.name}' neobsahuje očekávané 'Číslo vyjádření'."
            )
        cislo_vyjadreni = cislo_jednaci.split("/", 1)[0].strip()

    return ProdlouzeniPdfInfo(
        cislo_vyjadreni=cislo_vyjadreni,
        cislo_jednaci=cislo_jednaci,
    )