from __future__ import annotations

import html as _html
import re
from typing import Optional
from datetime import datetime

_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")


def _to_text(s: str) -> str:
    s = _COMMENT_RE.sub(" ", s)
    s = _TAG_RE.sub(" ", s)
    s = _html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def extract_variabilni_symbol(body: str) -> Optional[str]:
    if not body:
        return None

    m = re.search(r"variabiln[ií]\s*symbol", body, flags=re.IGNORECASE)
    if not m:
        return None

    snippet = body[m.start(): m.start() + 2000]
    text = _to_text(snippet)

    m2 = re.search(r"variabiln[ií]\s*symbol\s*([0-9]{6,})", text, flags=re.IGNORECASE)
    if m2:
        return m2.group(1)

    m3 = re.search(r"\b([0-9]{6,})\b", text)
    return m3.group(1) if m3 else None

def extract_payment_date(body: str) -> Optional[str]:
    """
    Vytáhne datum platby z bankovního e-mailu.
    U vás je to typicky label 'Datum a čas' a hodnota např. '30. 01. 2026 12:51'.
    Vrací ISO 'YYYY-MM-DD'.
    """
    if not body:
        return None

    text = _to_text(body)

    m = re.search(
        r"datum\s+a\s+čas\s*([0-9]{1,2}\s*\.\s*[0-9]{1,2}\s*\.\s*[0-9]{4})",
        text,
        flags=re.IGNORECASE,
    )
    if m:
        raw_date = m.group(1)
        norm = re.sub(r"\s*", "", raw_date)
        try:
            d = datetime.strptime(norm, "%d.%m.%Y").date()
            return d.strftime("%Y-%m-%d")
        except ValueError:
            pass

    m2 = re.search(r"\b([0-9]{1,2}\s*\.\s*[0-9]{1,2}\s*\.\s*[0-9]{4})\b", text)
    if m2:
        raw_date = m2.group(1)
        norm = re.sub(r"\s*", "", raw_date)
        try:
            d = datetime.strptime(norm, "%d.%m.%Y").date()
            return d.strftime("%Y-%m-%d")
        except ValueError:
            return None

    return None