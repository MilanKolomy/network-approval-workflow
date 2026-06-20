from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from datetime import date
import email

from libs.config_utils import BASE_DIR


@dataclass
class HandlerContext:
    msg: email.message.Message
    uid: int
    downloads_dir: Path
    email_date: date


_CTX: Optional[HandlerContext] = None


def set_handler_context(*, msg: email.message.Message, uid: int, config: dict, email_date: date) -> None:
    settings = (config.get("settings") or {}) if isinstance(config, dict) else {}
    rel = settings.get("downloads_dir", "downloads")
    downloads_dir = (Path(rel) if Path(rel).is_absolute() else (BASE_DIR / rel))
    downloads_dir.mkdir(parents=True, exist_ok=True)

    global _CTX
    _CTX = HandlerContext(msg=msg, uid=uid, downloads_dir=downloads_dir, email_date=email_date)


def get_handler_context() -> HandlerContext:
    if _CTX is None:
        raise RuntimeError("HandlerContext není nastaven. Zavolej set_handler_context() před handle_*().")
    return _CTX
