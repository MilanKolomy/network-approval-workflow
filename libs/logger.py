from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Callable


class MultiLogger:
    """Zapisuje log současně:
    - do souboru
    - do GUI callbacku (SSE push)
    """

    def __init__(self, file_path: str | Path, push_func: Callable[[str, str], None]):
        self.file_path = Path(file_path)
        self.push_func = push_func

        self.file_path.parent.mkdir(parents=True, exist_ok=True)

    def _write(self, level: str, message: str) -> None:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"{ts} [{level.upper()}] {message}"

        with self.file_path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

        self.push_func(level, message)

    def info(self, message: str) -> None:
        self._write("info", message)

    def item(self, message: str) -> None:
        self._write("item", message)

    def ok(self, message: str) -> None:
        self._write("ok", message)

    def error(self, message: str) -> None:
        self._write("error", message)


def cleanup_old_logs(log_dir: str | Path, keep: int = 100) -> None:
    """Ponechá jen posledních `keep` .log souborů podle mtime."""
    path = Path(log_dir)
    if not path.exists():
        return

    files = [p for p in path.glob("*.log") if p.is_file()]
    if len(files) <= keep:
        return

    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)

    for old_file in files[keep:]:
        try:
            old_file.unlink()
        except OSError:
            pass