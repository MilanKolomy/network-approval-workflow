from __future__ import annotations
from typing import Any


def normalize_vs(v: Any) -> str:
    """
    VS z Excelu může být:
    - str
    - int
    - float (typicky když Excel drží číslo)
    Vrátí čisté číslice jako string.
    """
    if v is None:
        return ""

    s = str(v).strip()

    # když Excel vrátí float typu "920260302.0"
    if s.endswith(".0"):
        s = s[:-2]

    # odstranit mezery apod., ale nechat jen číslice
    digits = "".join(ch for ch in s if ch.isdigit())
    return digits


def zfa_number_from_vs(vs: Any, *, prefix: str = "Z") -> str:
    vs_n = normalize_vs(vs)
    return f"{prefix}{vs_n}" if vs_n else ""
