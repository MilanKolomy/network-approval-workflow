from __future__ import annotations

from dataclasses import dataclass
import base64
import json
import re
import os
import urllib.request
import urllib.error

from contextlib import contextmanager
from libs.config_utils import load_config
from pathlib import Path
from typing import Any
import time

try:
    import yaml  # PyYAML
except ImportError:
    yaml = None

    
ARES_BASE_URL = "https://ares.gov.cz/ekonomicke-subjekty-v-be/rest"


def _normalize_ico(ico: str) -> str:
    s = re.sub(r"\D+", "", (ico or ""))
    return s.zfill(8) if s else ""


def _first_nonempty(*vals: Any) -> str | None:
    for v in vals:
        if v is None:
            continue
        if isinstance(v, str) and v.strip():
            return v.strip()
        if not isinstance(v, str):
            vv = str(v).strip()
            if vv:
                return vv
    return None

def invoice_number_to_vs(invoice_number: str) -> int:
    """
    Převod čísla faktury na variabilní symbol (čisté číslo).
    Např.:
      26VZF00066 -> 2600066
    """
    if not invoice_number:
        return 0

    digits = re.sub(r"\D+", "", str(invoice_number))
    return int(digits) if digits else 0


def _deep_find_dic(obj: Any) -> str | None:
    """
    Heuristicky najde DIČ v JSON odpovědi ARESu, protože struktura se může lišit
    dle zdroje/registrace. Hledáme typické klíče a fallbacky.
    """
    if isinstance(obj, dict):
        for key in ("dic", "dicId", "danoveIdentifikacniCislo", "taxId", "vatId"):
            if key in obj:
                val = obj.get(key)
                found = _first_nonempty(val)
                if found:
                    return found

        # některé struktury mají DIČ vnořené v registracích DPH apod.
        for k, v in obj.items():
            found = _deep_find_dic(v)
            if found:
                return found

    elif isinstance(obj, list):
        for item in obj:
            found = _deep_find_dic(item)
            if found:
                return found

    return None


def get_dic_from_ares(ico: str, *, timeout_sec: float = 8.0) -> str | None:
    """
    Vrátí DIČ z ARESu podle IČO, pokud existuje, jinak None.

    Pozn.: ARES API je veřejné; základní REST rozhraní je:
    https://ares.gov.cz/ekonomicke-subjekty-v-be/rest/  (viz dokumentace / swagger)
    """
    ico_n = _normalize_ico(ico)
    if not ico_n:
        return None

    url = f"{ARES_BASE_URL}/ekonomicke-subjekty/{ico_n}"

    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "Accept": "application/json",
            "User-Agent": "empecom-pohoda-bot/1.0",
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=float(timeout_sec)) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        # 404 = nenalezeno, ostatní jen ignorujeme (nechceme to blokovat fakturaci)
        return None
    except Exception:
        return None

    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except Exception:
        return None

    dic = _deep_find_dic(data)
    if not dic:
        return None

    # Normalizace – v ČR často "CZxxxxxxxx"
    dic = dic.replace(" ", "").strip()
    return dic or None


@dataclass(frozen=True)
class XMLWorkerConfig:
    url: str
    user: str
    password: str
    ico: str
    application: str = "Python"
    version: str = "2.0"
    timeout_sec: int = 120


def load_cfg(config_path: str) -> dict:
     return load_config()


def load_xmlworker_config(config_path: str) -> XMLWorkerConfig:
    """Vytáhne sekci XMLWorker a vrátí XMLWorkerConfig."""
    cfg = load_cfg(config_path)
    sec = cfg.get("XMLWorker") or {}
    missing = [k for k in ("url", "user", "pass", "ico") if not sec.get(k)]
    if missing:
        raise RuntimeError(f"V config.yml chybí XMLWorker klíče: {', '.join(missing)}")

    return XMLWorkerConfig(
        url=str(sec["url"]).strip(),
        user=str(sec["user"]).strip(),
        password=str(sec["pass"]),
        ico=str(sec["ico"]).strip(),
        application=str(sec.get("application", "Python")).strip(),
        version=str(sec.get("version", "2.0")).strip(),
        timeout_sec=int(sec.get("timeout_sec", 120)),
    )

def load_xmlworker_config_from_dict(cfg: dict) -> XMLWorkerConfig:
    sec = cfg.get("XMLWorker") or {}
    missing = [k for k in ("url", "user", "pass", "ico") if not sec.get(k)]
    if missing:
        raise RuntimeError(f"V config.yml chybí XMLWorker klíče: {', '.join(missing)}")

    return XMLWorkerConfig(
        url=str(sec["url"]).strip(),
        user=str(sec["user"]).strip(),
        password=str(sec["pass"]),
        ico=str(sec["ico"]).strip(),
        application=str(sec.get("application", "Python")).strip(),
        version=str(sec.get("version", "2.0")).strip(),
        timeout_sec=int(sec.get("timeout_sec", 120)),
    )


def resolve_default_config_path() -> str:
    """Zkusí najít config.yml ve typických umístěních."""
    candidates = [
        os.path.join(os.getcwd(), "config.yml"),
        os.path.join(os.path.dirname(__file__), "config.yml"),
        os.path.join(os.path.dirname(__file__), "..", "config.yml"),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return candidates[0]


def utf8_to_win1250_bytes(xml_utf8: str) -> bytes:
    # xmlcharrefreplace: znaky mimo cp1250 se stanou XML entitami (&#x...;) místo pádu
    return xml_utf8.encode("cp1250", errors="xmlcharrefreplace")


def win1250_bytes_to_utf8_str(b: bytes) -> str:
    return b.decode("cp1250", errors="replace")


def pohoda_xml_request(cfg: XMLWorkerConfig, xml_utf8: str) -> tuple[int, bytes]:
    """Pošle XML do XMLWorkeru (Windows-1250) a vrátí (http_status, response_bytes)."""
    stw_auth = "Basic " + base64.b64encode(f"{cfg.user}:{cfg.password}".encode("utf-8")).decode("ascii")
    data = utf8_to_win1250_bytes(xml_utf8)

    req = urllib.request.Request(
        cfg.url,
        data=data,
        method="POST",
        headers={
            "STW-Authorization": stw_auth,
            "Content-Type": "text/xml; charset=Windows-1250",
            "Accept": "text/xml",
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=cfg.timeout_sec) as resp:
            status = int(getattr(resp, "status", 200))
            body = resp.read()
            return status, body
    except urllib.error.HTTPError as e:
        body = e.read() if hasattr(e, "read") else b""
        return int(e.code), body
    except Exception as e:
        raise RuntimeError(f"Chyba při volání XMLWorker: {e}") from e
    

@contextmanager
def export_dir_lock(
    export_dir: str,
    *,
    lock_name: str = ".export.lock",
    max_age_sec: int = 600,
):
    """
    Lock pro exportní adresář.

    - chrání celý workflow nad /mnt/pohoda_export
    - automaticky se odemkne při chybě (finally)
    - stale lock (např. po kill -9) se přepíše po max_age_sec
    """
    d = Path(export_dir)
    d.mkdir(parents=True, exist_ok=True)
    lock = d / lock_name

    if lock.exists():
        age = time.time() - lock.stat().st_mtime
        if age <= max_age_sec:
            raise RuntimeError(
                f"Export již běží (lock existuje, age={int(age)}s): {lock}"
            )
        # stale lock → odstraníme
        try:
            lock.unlink()
        except FileNotFoundError:
            pass

    # zapíšeme timestamp (jen diagnostika)
    lock.write_text(str(time.time()), encoding="utf-8")

    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def _extract_pohoda_error_any(xml: str) -> str | None:
    """
    Heuristicky vytáhne text chyby z různých míst v responsePack.
    Namespace prefixy ignorujeme.
    """
    if not xml:
        return None
    
    m = re.search(r'\bnote\s*=\s*"([^"]+)"', xml, flags=re.I)
    if m and m.group(1).strip():
       return m.group(1).strip()

    # časté tagy v odpovědích Pohody / XMLWorkeru
    candidates = [
        "message", "text", "description", "note", "error", "errors", "value", "reason"
    ]

    for tag in candidates:
        m = re.search(
            rf"<[^>]*{tag}[^>]*>(.*?)</[^>]*{tag}>",
            xml,
            flags=re.I | re.S,
        )
        if m:
            msg = re.sub(r"\s+", " ", m.group(1)).strip()
            if msg and msg.lower() not in ("error", "chyba"):
                return msg

    # někdy bývá chyba jako atribut, např. error="..."
    m = re.search(r'error\s*=\s*"([^"]+)"', xml, flags=re.I)
    if m:
        msg = m.group(1).strip()
        if msg:
            return msg

    return None


def _preview(xml: str, n: int = 600) -> str:
    s = (xml or "").replace("\r", "").replace("\n", " ")
    s = re.sub(r"\s+", " ", s).strip()
    return (s[:n] + "…") if len(s) > n else s

def _extract_item_error_note(xml: str) -> str | None:
    """
    Najde první <...responsePackItem ... state="error" ...> a vytáhne jeho note="...".
    To je nejspolehlivější detail chyby pro konkrétní položku.
    """
    if not xml:
        return None

    m = re.search(
        r'<[^>]*responsePackItem\b[^>]*\bstate\s*=\s*"error"[^>]*>',
        xml,
        flags=re.I,
    )
    if not m:
        return None

    tag = m.group(0)
    m2 = re.search(r'\bnote\s*=\s*"([^"]*)"', tag, flags=re.I)
    if not m2:
        return None

    note = m2.group(1).strip()
    return note or None


def test_xmlworker(cfg: XMLWorkerConfig) -> tuple[bool, str]:
    test_xml = f"""<?xml version="1.0" encoding="Windows-1250"?>
<dat:dataPack
    xmlns:dat="http://www.stormware.cz/schema/version_2/data.xsd"
    xmlns:lst="http://www.stormware.cz/schema/version_2/list.xsd"
    id="preflight-status"
    ico="{cfg.ico}"
    application="{cfg.application}"
    version="2.0"
    note="preflight">

    <dat:dataPackItem id="status-test" version="2.0" note="preflight">
        <lst:listRequest />
    </dat:dataPackItem>

</dat:dataPack>
"""

    # 1) request
    try:
        status, body = pohoda_xml_request(cfg, test_xml)
    except Exception as e:
        msg = str(e).lower()
        # typické timeouty
        if "timed out" in msg or isinstance(getattr(e, "__cause__", None), TimeoutError):
             return False, "Pohoda (mServer) není dostupná"
        # typické network chyby
        if "connection refused" in msg or "name or service not known" in msg or "nodename nor servname provided" in msg:
             return False, "Pohoda (mServer) není dostupná"
        return False, f"Pohoda (mServer) není dostupná ({e})"

    if status >= 400:
        return False, f"HTTP chyba {status}"

    # 2) dekódování
    body_str = win1250_bytes_to_utf8_str(body)

    # 3) základní sanity check
    if "responsepack" not in body_str.lower():
        return False, f"Neplatná odpověď (neobsahuje responsePack). preview='{_preview(body_str)}'"

    # 4) chyba OBÁLKY
    if re.search(
        r"<[^>]*responsePack\b[^>]*\bstate\s*=\s*\"error\"",
        body_str,
        flags=re.I,
    ):
        return False, f"Pohoda ERROR: {_extract_pohoda_error_any(body_str) or 'bez detailu'}"

    # 5) chyba ITEMU – pro preflight NEFATAL (jen info)
    if re.search(
          r"<[^>]*responsePackItem\b[^>]*\bstate\s*=\s*\"error\"",
          body_str,
          flags=re.I,
          ):
          item_note = _extract_item_error_note(body_str) or "bez detailu"
          # TADY NEVRACEJ False!
          return True, "XML Worker dostupný (responsePack OK)"

    return True, "XML Worker dostupný (preflight OK)"



