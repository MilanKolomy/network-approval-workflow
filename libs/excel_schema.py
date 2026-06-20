"""definice sloupců pro XLSX (jediný zdroj pravdy).

Obsahuje mapování interních fieldů (RequestData) na texty v hlavičce Excelu.
Používá se jak v exportu, tak v preflight kontrolách (prepare.py).
"""

from __future__ import annotations

from typing import Dict, Set, List


FIELD_TO_HEADER: Dict[str, str] = {
    "cislo_vyjadreni": "Číslo vyjádření",
    "zadatel_nazev": "Žadatel",
    "zadatel_jmeno": "Žadatel Jméno",
    "zadatel_adresa": "Žadatel adresa",
    "zadatel_ico": "IČO",
    "zadatel_email": "E-mail",
    "stavebnik_jmeno": "Stavebník",
    "nazev_akce": "Název akce (stavby)",
    "duvod": "Typ žádosti - vyjádření",
    "cena": "Cena",
    "datum_prijeti": "Datum přijetí",
    "datum_trigger2": "Datum trigger2",
    "datum_trigger3": "Datum trigger3",
    "odeslat_dne": "Odeslat dne",
    "pozaduje_dgn": "Požaduje DGN",
    "lhuta_vyrizeni": "Express",
    "katastralni_uzemi": "Město",
    "handler_typ": "Způsob",
    "stav": "Stav",
    "kolize": "DOJDE/NEDOJDE ke styku",
    "vs": "VS",
    "fa": "FA",
    "cj": "č.j.",
}


def required_headers() -> Set[str]:
    """Minimální sada sloupců pro validaci Excelu."""
    return set(FIELD_TO_HEADER.values())


def header_for_field(field: str) -> str:
    return FIELD_TO_HEADER[field]


def all_fields() -> List[str]:
    return list(FIELD_TO_HEADER.keys())
