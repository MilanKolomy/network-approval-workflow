from __future__ import annotations
from pathlib import Path
from datetime import date
import re

from libs.config_utils import load_config
from libs.storage_utils import ensure_request_folder, copy_files_from_dir
from libs.pohoda_utils import get_dic_from_ares

_RE_ZIP_CITY_END = re.compile(r"(?P<zip>\d{3}\s?\d{2})\s+(?P<city>.+)$")


def s(v) -> str:
    """Bezpečně převede hodnotu (i int/float z Excelu) na otrimovaný string."""
    if v is None:
        return ""
    return str(v).strip()

def str_replace_zadost_o(text):
    if not text:
        return ""

    prefix = "žádost o "
    text = text.strip()

    if text.casefold().startswith(prefix):
        return text[len(prefix):].strip()

    return text


def clean_city(name: str) -> str:
    name = (name or "").strip()
    name = re.sub(r"\s+", " ", name)
    return name.strip(" ,")


def split_address(addr: str) -> tuple[str, str, str]:
    """
    Robustní split CZ adresy:
    vstup:  "Ulice 12, 250 01 Město"
    výstup: ("Ulice 12", "25001", "Město")

    Funguje i na: "Masarykovo náměstí 5/5,Moravská Ostrava 70200 Ostrava"
    (v praxi to často bývá s čárkami/bez čárek).
    """
    a = (addr or "").strip()
    if not a:
        return "", "", ""

    a = re.sub(r"\s+", " ", a)
    parts = [p.strip() for p in a.split(",") if p.strip()]

    street = ""
    zip_ = ""
    city = ""

    candidates = []
    if parts:
        candidates.append((",".join(parts[:-1]).strip(), parts[-1]))
        candidates.append(("", parts[-1]))
    else:
        candidates.append(("", a))

    for street_guess, tail in candidates:
        m = _RE_ZIP_CITY_END.search(tail)
        if not m:
            m = _RE_ZIP_CITY_END.search(a)
            if not m:
                continue
            street = a[:m.start()].strip(" ,")
        else:
            street = street_guess or a[:m.start()].strip(" ,")

        zip_ = m.group("zip").replace(" ", "")
        city = clean_city(m.group("city"))

        # odstranění opakovaného PSČ / přívěsků
        m2 = re.search(r"^(?P<city1>.+?)[, ]+\d{3}\s?\d{2}\b", city)
        if m2:
            city = clean_city(m2.group("city1"))

        break

    if not zip_ and not city:
        return a[:64], "", ""

    # Pohoda limit pro město
    if len(city) > 45:
        city = city[:45].rstrip()

    return street, zip_, city


def build_invoice_items_from_row(cfg: dict, row: dict) -> list[dict]:
    """
    Složí položky stejně jako Trigger1:
    - základ: "Náklady spojené s vydáním " + duvod, cena = prices[duvod]
    - příplatek za přednostní vyjádření: cena = prices["prednostni_vyjadreni"]
    """
    prices = cfg.get("prices") or {}
    if not isinstance(prices, dict):
        prices = {}

    duvod = s(row.get("duvod") or row.get("nazev_ukonu") or row.get("typ_vyjadreni") or "").strip()
    lhuta_raw = row.get("lhuta_vyrizeni")

    if not duvod:
        duvod = "Vyjádření k existenci sítí"

    base_price = prices.get(duvod)
    if base_price is None:
        base_price = prices.get("Vyjádření k existenci sítí", 0)

    items: list[dict] = []

    items.append({
        "text": "Náklady spojené s vydáním " + str_replace_zadost_o(duvod.lower()),
        "quantity": 1,
        "unit": "ks",
        "payVAT": False,
        "rateVAT": "high",
        "unitPrice": float(base_price),
    })

    is_prednostni = is_truthy_excel(lhuta_raw)

    if is_prednostni:
       pred_price = prices.get("prednostni_vyjadreni", 0)
       items.append({
          "text": "Příplatek za přednostní vyjádření",
          "quantity": 1,
          "unit": "ks",
          "payVAT": False,
          "rateVAT": "high",
          "unitPrice": float(pred_price),
       })

    return items


def is_truthy_excel(v) -> bool:
    """
    Rozpozná 'ano' / 1 / True / x / yes apod. z Excelu.
    """
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return float(v) != 0.0

    s1 = str(v).strip().lower()
    if not s1:
        return False

    return s1 in {"1", "y", "yes", "true", "t", "ano", "a", "x", "✓", "ok"}



def _normalize_reason(text: str) -> str:
    return " ".join(str(text).replace("\u00a0", " ").split()).strip()


def _apply_price_from_config(request_data, config, log_info=print):
    """Doplní request_data['cena'] podle request_data['duvod'] a mapování v config.yml.

    Očekává v configu sekci:
      prices:
        "Vyjádření k existenci sítí": 223
        ...
    """
    prices = (config.get("prices") or {}) if isinstance(config, dict) else {}
    if not prices:
        return

    reason_raw = request_data.get("duvod")
    if not reason_raw:
        return

    reason = _normalize_reason(reason_raw)

    # 1) zkusíme exact match
    for k, v in prices.items():
        if _normalize_reason(k) == reason:
            request_data["cena"] = v
            return

    # 2) fallback: contains / startswith (kvůli variacím / mezerám)
    for k, v in prices.items():
        kk = _normalize_reason(k)
        if not kk:
            continue
        if reason.startswith(kk) or kk in reason:
            request_data["cena"] = v
            return

    log_info(f"[PRICE] Neznámý typ žádosti pro cenu: '{reason_raw}' (cena nebude vyplněna).")


def _after_excel_create_folder_and_copy(
    request_data,
    extracted_dir: Path | None,
    log_info=print,
    log_error=print,
):
    """Vždy vytvoří složku <base>/<cislo_vyjadreni>/ po úspěšném zápisu do Excelu.
    Pokud extracted_dir existuje, zkopíruje do ní rozbalené soubory (např. z pdf-parseru).
    """
    cislo = request_data.get("cislo_vyjadreni")
    if cislo is None or str(cislo).strip() == "":
        log_error("[STORAGE] Chybí cislo_vyjadreni – složku nelze založit.")
        return

    try:
        cislo_int = int(str(cislo).strip())
    except Exception:
        cislo_int = str(cislo).strip()

    target_dir = ensure_request_folder(cislo_int)

    if extracted_dir:
        try:
            copy_files_from_dir(extracted_dir, target_dir)
        except Exception as e:
            log_error(f"[STORAGE] Chyba při kopírování souborů: {e}")



def _build_invoice_data_from_request(request_data: dict) -> dict:
    cena = request_data.get("cena")
    if cena is None or str(cena).strip() == "":
        raise ValueError("Chybí cena (request_data['cena']) – nelze vytvořit fakturu.")

    text = "AKCE: " + (request_data.get("nazev_akce") or "").strip() or ""

    duvod = (request_data.get("duvod") or "Náklady spojené s vydáním").strip()
    duvod = str_replace_zadost_o(duvod.lower())

    company = (request_data.get("zadatel_nazev") or request_data.get("zadatel_jmeno") or "").strip() or "Neznámý žadatel"
    addr = (request_data.get("zadatel_adresa") or "").strip()
    street, zip_, city = split_address(addr)

    config = load_config()
    add_prices = config.get("prices", {}) or {}

    ico_partner = (request_data.get("zadatel_ico") or "").strip()
    dic_partner = (request_data.get("zadatel_dic") or "").strip()

    if ico_partner and not dic_partner:
       dic_partner = get_dic_from_ares(ico_partner) or ""

    partner = {
        "company": company,
        "street": street,
        "city": city,
        "zip": zip_,
        "ico": ico_partner,
        "dic": dic_partner,
    }

    vat_rate = "high"

    items = [{
        "text": "Náklady spojené s vydáním " + duvod,
        "quantity": 1,
        "unit": "ks",
        "payVAT": False,
        "rateVAT": vat_rate,
        "unitPrice": float(cena),
    }]

    lhuta = (request_data.get("lhuta_vyrizeni") or "").strip()

    if lhuta:
        items.append({
            "text": "Příplatek za přednostní vyjádření (do 5 pracovních dnů)",
            "quantity": 1,
            "unit": "ks",
            "payVAT": False,
            "rateVAT": vat_rate,
            "unitPrice": float(add_prices.get("prednostni_vyjadreni")),
        })

    return {
        "text": text,
        "partner": partner,
        "days_due": 14,
        "vat_rate": vat_rate,
        "issue_date": date.today().isoformat(),
        "payment_type_ids": "PREVODEM",
        "express_lhuta": lhuta,
        "items": items,
    }
