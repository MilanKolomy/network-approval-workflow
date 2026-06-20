from __future__ import annotations

from pathlib import Path

import yaml


BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "config.yml"
CONFIG_LOCAL_PATH = BASE_DIR / "config.local.yml"


def load_config() -> dict:
    """Načte config.yml a případně přemerguje config.local.yml."""
    if not CONFIG_PATH.exists():
        raise FileNotFoundError(f"Config soubor {CONFIG_PATH} neexistuje.")

    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}

    if CONFIG_LOCAL_PATH.exists():
        with CONFIG_LOCAL_PATH.open("r", encoding="utf-8") as f:
            local_config = yaml.safe_load(f) or {}
        config = deep_merge(config, local_config)

    return config


def get_excel_settings(config: dict) -> dict:
    """Vrátí sekci excel z configu (nebo prázdný dict)."""
    return (config or {}).get("excel", {}) or {}


def deep_merge(base: dict, override: dict) -> dict:
    for key, value in override.items():
        if (
            key in base
            and isinstance(base[key], dict)
            and isinstance(value, dict)
        ):
            deep_merge(base[key], value)
        else:
            base[key] = value
    return base

