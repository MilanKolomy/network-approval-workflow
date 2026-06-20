from __future__ import annotations

"""Jednoduché webové GUI (LAN) pro spuštění procesu a zobrazení průběhu.

Používá SSE (Server-Sent Events): prohlížeč se připojí na /events/<job_id>
a dostává průběžně logy ve formě JSON payloadů:
  {"type":"log","level":"info|item|error","message":"..."}
  {"type":"done","error":null|"..."}

Rozšíření:
- jen 1 instance aplikace v systému
- jen 1 aktivní GUI klient
- jen 1 job současně
"""

import json
import queue
import threading
import traceback
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from flask import Flask, Response, jsonify, render_template, request, stream_with_context

from libs.app_state import acquire_instance_lock, app_state
from libs.logger import MultiLogger, cleanup_old_logs


acquire_instance_lock()


app = Flask(
    __name__,
    template_folder="web_gui",
    static_folder="web_gui/static",
)


LOGS_DIR = Path("logs")
MAX_LOG_FILES = 100


@app.get("/")
def index():
    return render_template("index.html")


@dataclass
class Job:
    q: "queue.Queue[dict]"
    done: bool = False
    error: Optional[str] = None


JOBS: Dict[str, Job] = {}


def _get_client_ip() -> str:
    forwarded_for = request.headers.get("X-Forwarded-For", "").strip()
    if forwarded_for:
        return forwarded_for.split(",")[0].strip()
    return request.remote_addr or "unknown"


def _get_client_user_agent() -> str:
    return request.headers.get("User-Agent", "").strip()


def _cleanup_finished_jobs(max_jobs: int = 20) -> None:
    if len(JOBS) <= max_jobs:
        return

    removable = [job_id for job_id, job in JOBS.items() if job.done]
    for job_id in removable[: max(0, len(JOBS) - max_jobs)]:
        JOBS.pop(job_id, None)


def _build_log_file_path(job_id: str, trigger: str) -> Path:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    return LOGS_DIR / f"{ts}_{trigger}_{job_id}.log"


def _run_job(job_id: str, trigger: str, generate_invoices: bool, send_emails: bool):
    job = JOBS[job_id]

    def push(level: str, message: str):
        job.q.put({"type": "log", "level": level, "message": message})

    log_file = _build_log_file_path(job_id, trigger)
    cleanup_old_logs(LOGS_DIR, keep=MAX_LOG_FILES)

    logger = MultiLogger(file_path=log_file, push_func=push)

    log_info = logger.info
    log_item = logger.item
    log_ok = logger.ok
    log_error = logger.error

    app_state.start_job(job_id=job_id, trigger=trigger)

    try:
        log_info(f"[JOB] Start trigger={trigger} job_id={job_id}")
        log_info(f"[JOB] Log soubor: {log_file}")

        if trigger == "trigger2":
            from trigger2.main import main as trigger2_main

            trigger2_main(
                generate_invoices=generate_invoices,
                send_emails=send_emails,
                log_info=log_info,
                log_item=log_item,
                log_ok=log_ok,
                log_error=log_error,
            )

        elif trigger == "trigger3":
            from trigger3.main import main as trigger3_main

            trigger3_main(
                send_emails=send_emails,
                log_info=log_info,
                log_item=log_item,
                log_ok=log_ok,
                log_error=log_error,
            )

        else:
            from trigger1.main import main

            main(
                generate_invoices=generate_invoices,
                send_emails=send_emails,
                log_info=log_info,
                log_item=log_item,
                log_ok=log_ok,
                log_error=log_error,
            )

        job.done = True
        job.error = None
        log_info("[JOB] Dokončeno bez chyby.")
        app_state.finish_job(error=None)

    except Exception as e:
        err_text = str(e)
        job.done = True
        job.error = err_text
        log_error(f"[ERROR] {err_text}")
        log_error(traceback.format_exc())
        traceback.print_exc()
        app_state.finish_job(error=err_text)


@app.get("/status")
def status():
    client_id = request.args.get("client_id", "").strip() or None
    return jsonify(app_state.get_status(client_id=client_id))


@app.post("/acquire")
def acquire():
    body = request.get_json(silent=True) or {}
    client_id = str(body.get("client_id") or "").strip()

    if not client_id:
        return jsonify({"ok": False, "error": "Chybí client_id."}), 400

    ok, operator = app_state.acquire_operator(
        client_id=client_id,
        ip=_get_client_ip(),
        user_agent=_get_client_user_agent(),
    )

    return jsonify(
        {
            "ok": ok,
            "status": app_state.get_status(client_id=client_id),
            "operator": {
                "ip": operator.ip if operator else None,
                "user_agent": operator.user_agent_short if operator else None,
                "acquired_at": operator.acquired_at.isoformat() if operator else None,
                "last_seen": operator.last_seen.isoformat() if operator else None,
            },
        }
    )


@app.post("/heartbeat")
def heartbeat():
    body = request.get_json(silent=True) or {}
    client_id = str(body.get("client_id") or "").strip()

    if not client_id:
        return jsonify({"ok": False, "error": "Chybí client_id."}), 400

    ok = app_state.heartbeat(client_id)
    return jsonify({"ok": ok, "status": app_state.get_status(client_id=client_id)})


@app.post("/release")
def release():
    body = request.get_json(silent=True) or {}
    client_id = str(body.get("client_id") or "").strip()

    if not client_id:
        return jsonify({"ok": False, "error": "Chybí client_id."}), 400

    ok = app_state.release_operator(client_id)
    return jsonify({"ok": ok, "status": app_state.get_status(client_id=client_id)})


@app.post("/run")
def run():
    body = request.get_json(silent=True) or {}

    client_id = str(body.get("client_id") or "").strip()
    if not client_id:
        return jsonify({"error": "Chybí client_id."}), 400

    can_start, reason = app_state.can_start_job(client_id)
    if not can_start:
        return jsonify({"error": reason or "Job nelze spustit."}), 409

    trigger = str(body.get("trigger") or "trigger1").strip().lower()
    if trigger not in {"trigger1", "trigger2", "trigger3"}:
        trigger = "trigger1"

    generate_invoices = bool(body.get("generate_invoices", True))
    send_emails = bool(body.get("send_emails", True))

    if trigger == "trigger2" and not generate_invoices:
        send_emails = False

    job_id = uuid.uuid4().hex
    JOBS[job_id] = Job(q=queue.Queue(), done=False, error=None)
    _cleanup_finished_jobs()

    t = threading.Thread(
        target=_run_job,
        args=(job_id, trigger, generate_invoices, send_emails),
        daemon=True,
    )
    t.start()

    return jsonify({"job_id": job_id})


@app.get("/events/<job_id>")
def events(job_id: str) -> Response:
    if job_id not in JOBS:
        return Response("not found", status=404)

    job = JOBS[job_id]

    @stream_with_context
    def gen():
        yield f"data: {json.dumps({'type': 'log', 'level': 'info', 'message': '[SSE] Připojeno.'}, ensure_ascii=False)}\n\n"

        while True:
            try:
                payload: Any = job.q.get(timeout=0.5)
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
            except queue.Empty:
                if job.done:
                    payload = {"type": "done", "error": job.error}
                    yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    break

    headers = {
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache",
        "Connection": "keep-alive",
        "X-Accel-Buffering": "no",
    }
    return Response(gen(), headers=headers)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)