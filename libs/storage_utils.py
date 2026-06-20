from pathlib import Path
import shutil
from libs.config_utils import load_config

def _get_base_path() -> Path:
    cfg = load_config()
    base = (cfg.get("storage", {}) or {}).get("base_path")
    if not base:
        raise ValueError("V config.yml chybí storage.base_path")
    return Path(base)

def ensure_request_folder(cislo_vyjadreni: int | str) -> Path:
    base = _get_base_path()
    target = base / str(cislo_vyjadreni)
    target.mkdir(parents=True, exist_ok=True)
    return target

EXCLUDE_EXTS = {".zip"}
EXCLUDE_NAMES = {".DS_Store"}

def copy_files_from_dir(source_dir: Path, target_dir: Path) -> int:
    if not source_dir or not source_dir.exists():
        return 0

    count = 0
    for item in source_dir.iterdir():
        if not item.is_file():
            continue

        if item.name in EXCLUDE_NAMES:
            continue

        if item.suffix.lower() in EXCLUDE_EXTS:
            continue

        shutil.copy2(item, target_dir / item.name)
        count += 1

    return count
