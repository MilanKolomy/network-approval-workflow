from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from libs.pohoda_utils import resolve_default_config_path, load_cfg, load_xmlworker_config
from libs.pohoda_create_invoice import create_advance_invoice
from libs.pohoda_export_pdf_invoice import export_invoice_pdf
from libs.invoice_storage import store_invoice_pdf

import time

def _wait_for_pdf(
    export_dir: Path,
    expected_filename: str,
    *,
    timeout_sec: float = 20.0,
    poll_sec: float = 0.3,
) -> Path:
    """
    Čeká, až se v export_dir objeví expected_filename.
    Hodí se pro SMB/CIFS, kde vznik souboru může být se zpožděním.
    """
    deadline = time.time() + float(timeout_sec)
    target = export_dir / expected_filename

    last_seen = None
    while time.time() < deadline:
        if target.exists() and target.is_file():
            # někdy se soubor objeví, ale ještě se dopisuje → krátká stabilizace
            try:
                size1 = target.stat().st_size
                time.sleep(0.15)
                size2 = target.stat().st_size
                if size2 == size1 and size2 > 0:
                    return target
            except FileNotFoundError:
                pass

        # diagnostika: co je v adresáři
        try:
            last_seen = [p.name for p in export_dir.iterdir() if p.is_file()]
        except FileNotFoundError:
            last_seen = None

        time.sleep(float(poll_sec))

    raise FileNotFoundError(
        f"PDF se neobjevilo včas: {target} (timeout={timeout_sec}s). "
        f"V export_dir posledně viděno: {last_seen}"
    )



@dataclass
class WorkflowResult:
    ok: bool
    invoice_number: str | None = None
    pdf_src_path: str | None = None
    pdf_stored_path: str | None = None
    email_sent: bool = False
    error: str | None = None


def _pick_exported_pdf(export_dir: Path) -> Path:
    """
    Po cleanupu export diru očekáváme 1 PDF.
    Když jich je víc, vezmeme nejnovější.
    """
    if not export_dir.exists():
        raise FileNotFoundError(f"Exportní složka neexistuje: {export_dir}")

    pdfs = [p for p in export_dir.iterdir() if p.is_file() and p.suffix.lower() == ".pdf"]
    if not pdfs:
        raise FileNotFoundError(f"V exportní složce není žádné PDF: {export_dir}")

    pdfs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return pdfs[0]


def cleanup_export_dir(
    export_dir: Path,
    *,
    patterns: tuple[str, ...] = ("*.pdf",),
) -> dict:
    """
    Bezpečně promaže exportní složku (typicky /mnt/pohoda_export).
    - nesmí spadnout, pokud soubor nejde smazat (zamčeno/otevřeno)
    - vrací základní statistiku pro log
    """
    stats = {"deleted": 0, "failed": 0, "missing": 0, "errors": []}

    try:
        if not export_dir.exists():
            stats["missing"] = 1
            return stats

        for pat in patterns:
            for p in export_dir.glob(pat):
                if not p.is_file():
                    continue
                try:
                    p.unlink()
                    stats["deleted"] += 1
                except PermissionError as e:
                    # typicky otevřený soubor nebo práva
                    stats["failed"] += 1
                    stats["errors"].append(f"{p.name}: PermissionError: {e}")
                except OSError as e:
                    # např. "Device or resource busy"
                    stats["failed"] += 1
                    stats["errors"].append(f"{p.name}: OSError: {e}")

        return stats

    except Exception as e:
        # fail-safe: nikdy nespadnout
        stats["failed"] += 1
        stats["errors"].append(f"cleanup_export_dir failed: {e}")
        return stats



def run_invoice_flow(
    *,
    data: dict[str, Any],
    cislo_vyjadreni: str | int,
    generate_invoices: bool,
    send_emails: bool,
    config_path: str | None = None,
) -> WorkflowResult:
    """
    Orchestrace dle checkboxů:
    - generate_invoices: vytvoří FA + export PDF + uloží do složky vyjádření
    - send_emails: odesílá fakturu žadateli
    """
    try:
        config_path = config_path or resolve_default_config_path()
        cfg_all = load_cfg(config_path)

        export_cfg = cfg_all.get("PohodaExport") or {}
        export_dir = Path(export_cfg.get("export_dir", "/mnt/pohoda_export"))

        invoice_number: str | None = None
        pdf_src: Path | None = None
        pdf_stored: Path | None = None

        if generate_invoices:
            st = cleanup_export_dir(export_dir, patterns=("FA_*.pdf", "*.pdf", "*.isdoc"))
            if st["missing"]:
               print(f"[INVOICE] Export dir neexistuje: {export_dir}")

            xw_cfg = load_xmlworker_config(config_path)
            invoice_number = create_advance_invoice(xw_cfg, data)

            exp = export_invoice_pdf(
                config_path=config_path,
                invoice_number=invoice_number,
            )
            if not exp.get("ok"):
               raise RuntimeError(
                    "Export PDF v Pohodě selhal.\n"
                    f"HTTP: {exp.get('http_code')}\n"
                    f"pack_state: {exp.get('pack_state')}  print_state: {exp.get('print_state')}\n"
                    f"errno: {exp.get('errno')}\n"
                    f"note: {exp.get('note')}\n"
                    f"value_requested: {exp.get('value_requested')}\n"
                    f"xpath: {exp.get('xpath')}\n"
               )

            expected_name = f"FA_{invoice_number}.pdf"
            pdf_src = _wait_for_pdf(export_dir, expected_name, timeout_sec=30.0, poll_sec=0.3)

            pdf_stored = store_invoice_pdf(
                src_pdf=pdf_src,
                cislo_vyjadreni=cislo_vyjadreni,
            )

        email_sent = False
        if send_emails:
            email_sent = False

        return WorkflowResult(
            ok=True,
            invoice_number=invoice_number,
            pdf_src_path=str(pdf_src) if pdf_src else None,
            pdf_stored_path=str(pdf_stored) if pdf_stored else None,
            email_sent=email_sent,
        )

    except Exception as e:
        return WorkflowResult(ok=False, error=str(e))
