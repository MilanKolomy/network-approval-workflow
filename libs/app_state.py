from __future__ import annotations

import atexit
import fcntl
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional


LOCK_FILE_PATH = Path("/tmp/web_gui_app.lock")
OPERATOR_TIMEOUT_SECONDS = 40


def utcnow() -> datetime:
    return datetime.utcnow()


def format_user_agent(user_agent: str | None) -> str:
    if not user_agent:
        return "Neznámý klient"

    ua = user_agent.lower()

    browser = "Neznámý prohlížeč"
    os_name = "Neznámý systém"

    if "edg/" in ua:
        browser = "Edge"
    elif "chrome/" in ua and "edg/" not in ua:
        browser = "Chrome"
    elif "firefox/" in ua:
        browser = "Firefox"
    elif "safari/" in ua and "chrome/" not in ua:
        browser = "Safari"

    if "windows" in ua:
        os_name = "Windows"
    elif "linux" in ua:
        os_name = "Linux"
    elif "mac os" in ua or "macintosh" in ua:
        os_name = "macOS"
    elif "android" in ua:
        os_name = "Android"
    elif "iphone" in ua or "ipad" in ua or "ios" in ua:
        os_name = "iOS"

    return f"{browser} / {os_name}"


@dataclass
class OperatorInfo:
    client_id: str
    ip: str
    user_agent_raw: str
    user_agent_short: str
    acquired_at: datetime
    last_seen: datetime


@dataclass
class JobInfo:
    running: bool = False
    job_id: Optional[str] = None
    trigger: Optional[str] = None
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    error: Optional[str] = None


class SingleInstanceLock:
    def __init__(self, lock_file_path: Path):
        self.lock_file_path = lock_file_path
        self._fd: Optional[object] = None

    def acquire(self) -> None:
        self.lock_file_path.parent.mkdir(parents=True, exist_ok=True)
        fd = open(self.lock_file_path, "w")
        try:
            fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fd.close()
            raise RuntimeError(
                f"Aplikace už běží. Nelze získat lock: {self.lock_file_path}"
            )

        fd.seek(0)
        fd.truncate()
        fd.write(str(os.getpid()))
        fd.flush()

        self._fd = fd
        atexit.register(self.release)

    def release(self) -> None:
        if self._fd is None:
            return

        try:
            self._fd.seek(0)
            self._fd.truncate()
            self._fd.flush()
            fcntl.flock(self._fd.fileno(), fcntl.LOCK_UN)
        finally:
            self._fd.close()
            self._fd = None


class AppState:
    def __init__(self, operator_timeout_seconds: int = OPERATOR_TIMEOUT_SECONDS):
        self._lock = threading.RLock()
        self.operator_timeout = timedelta(seconds=operator_timeout_seconds)
        self.operator: Optional[OperatorInfo] = None
        self.job = JobInfo()

    def cleanup_expired_operator(self) -> None:
        with self._lock:
            if self.operator is None:
                return

            if self.job.running:
                return

            if utcnow() - self.operator.last_seen > self.operator_timeout:
                self.operator = None

    def acquire_operator(
        self,
        *,
        client_id: str,
        ip: str,
        user_agent: str,
    ) -> tuple[bool, Optional[OperatorInfo]]:
        with self._lock:
            self.cleanup_expired_operator()

            if self.operator is None:
                now = utcnow()
                self.operator = OperatorInfo(
                    client_id=client_id,
                    ip=ip,
                    user_agent_raw=user_agent or "",
                    user_agent_short=format_user_agent(user_agent),
                    acquired_at=now,
                    last_seen=now,
                )
                return True, self.operator

            if self.operator.client_id == client_id:
                self.operator.last_seen = utcnow()
                if ip:
                    self.operator.ip = ip
                if user_agent:
                    self.operator.user_agent_raw = user_agent
                    self.operator.user_agent_short = format_user_agent(user_agent)
                return True, self.operator

            return False, self.operator

    def heartbeat(self, client_id: str) -> bool:
        with self._lock:
            self.cleanup_expired_operator()

            if self.operator is None:
                return False

            if self.operator.client_id != client_id:
                return False

            self.operator.last_seen = utcnow()
            return True

    def release_operator(self, client_id: str) -> bool:
        with self._lock:
            if self.operator is None:
                return False

            if self.operator.client_id != client_id:
                return False

            if self.job.running:
                return False

            self.operator = None
            return True

    def is_operator(self, client_id: str) -> bool:
        with self._lock:
            self.cleanup_expired_operator()
            return self.operator is not None and self.operator.client_id == client_id

    def can_start_job(self, client_id: str) -> tuple[bool, str | None]:
        with self._lock:
            self.cleanup_expired_operator()

            if self.job.running:
                return False, "Jiný proces již běží."

            if self.operator is None:
                return False, "GUI není převzato žádným klientem."

            if self.operator.client_id != client_id:
                return False, "Tento klient nemá řízení aplikace."

            return True, None

    def start_job(self, *, job_id: str, trigger: str) -> None:
        with self._lock:
            self.job.running = True
            self.job.job_id = job_id
            self.job.trigger = trigger
            self.job.started_at = utcnow()
            self.job.finished_at = None
            self.job.error = None

    def finish_job(self, error: str | None = None) -> None:
        with self._lock:
            self.job.running = False
            self.job.finished_at = utcnow()
            self.job.error = error

    def get_status(self, client_id: str | None = None) -> dict:
        with self._lock:
            self.cleanup_expired_operator()

            operator = self.operator
            job = self.job

            return {
                "operator": {
                    "active": operator is not None,
                    "is_me": bool(
                        operator is not None
                        and client_id is not None
                        and operator.client_id == client_id
                    ),
                    "ip": operator.ip if operator else None,
                    "user_agent": operator.user_agent_short if operator else None,
                    "acquired_at": operator.acquired_at.isoformat() if operator else None,
                    "last_seen": operator.last_seen.isoformat() if operator else None,
                },
                "job": {
                    "running": job.running,
                    "job_id": job.job_id,
                    "trigger": job.trigger,
                    "started_at": job.started_at.isoformat() if job.started_at else None,
                    "finished_at": job.finished_at.isoformat() if job.finished_at else None,
                    "error": job.error,
                },
            }


instance_lock = SingleInstanceLock(LOCK_FILE_PATH)
app_state = AppState()

def acquire_instance_lock() -> None:
    instance_lock.acquire()