"""prepare.py – preflight kontroly prostředí.

Spouští se typicky na začátku běhu (v produkci vždy). V dev režimu lze vypnout
přes config: settings.preflight_checks: false

Aktuálně kontroluje hlavně:
- existenci a zapisovatelnost Excel souboru
- existenci požadovaných hlaviček v prvním řádku daného sheetu

Postupně sem lze přidávat další kontroly (storage cesty, state file, apod.).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import smtplib
from typing import Any, Dict, List, Optional, Tuple
from openpyxl import load_workbook

from libs.mail_sender import SmtpConfig, load_smtp_config
from libs.excel_export import get_excel_target
from libs.excel_schema import required_headers
from libs.pohoda_utils import load_xmlworker_config_from_dict, test_xmlworker


@dataclass
class PreflightReport:
    ok: bool = True
    problems: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    info: Dict[str, Any] = field(default_factory=dict)

    def add_problem(self, msg: str) -> None:
        self.ok = False
        self.problems.append(msg)

    def add_warning(self, msg: str) -> None:
        self.warnings.append(msg)


def _check_writable_path(path: Path) -> Tuple[bool, Optional[str]]:
    """Non-destructive writability check.

    Tries to create and delete a tiny temp file in the same directory.
    Also tries to open the Excel file with rb+ (can fail on Windows when locked).
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        return False, f"Nelze vytvořit složku '{path.parent}': {e}"

    test_file = path.parent / (path.name + ".write_test")
    try:
        with open(test_file, "wb") as f:
            f.write(b"ok")
        test_file.unlink(missing_ok=True)  # py3.8+ on win may not have missing_ok; handled below
    except TypeError:
        try:
            if test_file.exists():
                test_file.unlink()
        except Exception:
            pass
    except Exception as e:
        return False, f"Složka pro Excel není zapisovatelná: {path.parent} ({e})"

    # file lock / write access hint (best-effort)
    if path.exists():
        try:
            with open(path, "rb+") as _:
                pass
        except PermissionError as e:
            return False, f"Excel soubor není zapisovatelný (možná je otevřený/zamčený): {path} ({e})"
        except OSError as e:
            # Some OS return OSError for locks / sharing violations
            return False, f"Excel soubor nelze otevřít pro zápis: {path} ({e})"

    return True, None


def _read_header_row_values(ws) -> List[str]:
    values: List[str] = []
    for cell in ws[1]:
        v = cell.value
        if v is None:
            continue
        s = str(v).strip()
        if s:
            values.append(s)
    return values


def _check_excel_dir_for_locks_and_other_xlsx(excel_path: Path) -> Tuple[bool, Optional[str]]:
    """
    SMB/Excel lock detekce:
      - pokud existuje jakýkoliv "~$*.xlsx" ve stejné složce => FATÁLNÍ (Excel je otevřený)
    Striktní režim dle zadání:
      - ve stejné složce nesmí být žádný jiný .xlsx než excel_path (lock soubory se berou také jako chyba)
    """
    d = excel_path.parent
    if not d.exists():
        return False, f"Složka Excelu neexistuje: {d}"

    # 1) Excel/Office lock soubory přes SMB
    lock_files = sorted(d.glob("~$*.xlsx"))
    if lock_files:
        # stačí první, ale vypíšeme všechny pro diagnostiku
        names = ", ".join(p.name for p in lock_files[:10])
        more = "" if len(lock_files) <= 10 else f" (+{len(lock_files)-10} dalších)"
        return False, f"Excel je pravděpodobně otevřený/zamčený (nalezen lock soubor): {names}{more}"

    # 2) Žádné jiné XLSX ve složce
    all_xlsx = [p for p in d.glob("*.xlsx") if p.is_file()]
    # povolíme pouze přesně náš excel soubor (podle názvu)
    others = [p for p in all_xlsx if p.resolve() != excel_path.resolve()]
    if others:
        names = ", ".join(p.name for p in others[:10])
        more = "" if len(others) <= 10 else f" (+{len(others)-10} dalších)"
        return False, f"Ve složce Excelu jsou další XLSX soubory (nepovoleno): {names}{more}"

    return True, None

def _test_smtp_connection(cfg: SmtpConfig) -> Tuple[bool, Optional[str]]:
    """
    Otestuje dostupnost SMTP serveru bez odeslání e-mailu.
    Provádí stejné kroky jako send_email(), ale bez send_message().
    """
    try:
        if cfg.ssl:
            server = smtplib.SMTP_SSL(cfg.host, int(cfg.port), timeout=30)
        else:
            server = smtplib.SMTP(cfg.host, int(cfg.port), timeout=30)

        server.ehlo()

        if cfg.tls and not cfg.ssl:
            server.starttls()
            server.ehlo()

        if cfg.user:
            server.login(cfg.user, cfg.password or "")

        server.quit()
        return True, None

    except Exception as e:
        return False, str(e)
    

def _validate_smtp_config(
    cfg: SmtpConfig,
    *,
    label: str,
    mail_to: str | None = None,
    require_mail_to: bool = False,
) -> Tuple[bool, Optional[str]]:
    if not cfg.host:
        return False, f"{label}: smtp_host není nastaven."
    if not cfg.port:
        return False, f"{label}: smtp_port není nastaven."
    if not cfg.mail_from:
        return False, f"{label}: mail_from není nastaven."

    if require_mail_to:
        to_value = str(mail_to or "").strip()
        if not to_value or "@" not in to_value:
            return False, f"{label}: mail_to není platný e-mail."

    return True, None


def _check_smtp_channel(
    settings: Dict[str, Any],
    *,
    label: str,
    require_mail_to: bool = False,
) -> Tuple[bool, Optional[str]]:
    smtp_cfg = load_smtp_config(settings)
    mail_to = str(settings.get("mail_to", "")).strip()

    ok, err = _validate_smtp_config(
        smtp_cfg,
        label=label,
        mail_to=mail_to,
        require_mail_to=require_mail_to,
    )
    if not ok:
        return False, err

    ok, err = _test_smtp_connection(smtp_cfg)
    if not ok:
        return False, f"{label}: SMTP připojení selhalo: {err}"

    return True, None


def run_preflight(
    config: Dict[str, Any],
    *,
    strict: bool = True,
    log_info=print,
    log_error=print,
) -> PreflightReport:
    """Provede preflight kontroly a vrátí report.

    Pokud strict=True a něco je špatně, vyhodí RuntimeError (aby se běh zastavil).
    """
    report = PreflightReport()

    excel_path, sheet_name = get_excel_target()

    report.info["excel_path"] = str(excel_path)
    report.info["excel_sheet"] = sheet_name

    if not excel_path.exists():
        report.add_problem(f"XLSX soubor neexistuje: {excel_path}")
    else:
       ok, err = _check_excel_dir_for_locks_and_other_xlsx(excel_path)
       if not ok and err:
          report.add_problem(err)
       else:
          ok, err = _check_writable_path(excel_path)
          if not ok and err:
               report.add_problem(err)

     

    # Pokud soubor chybí nebo je nezapisovatelný, hlavičky nemá smysl kontrolovat
    if report.ok:
        try:
            wb = load_workbook(excel_path, read_only=True, data_only=True)
        except Exception as e:
            report.add_problem(f"Nelze otevřít XLSX: {excel_path} ({e})")
        else:
            if sheet_name not in wb.sheetnames:
                report.add_problem(
                    f"V XLSX '{excel_path.name}' neexistuje list '{sheet_name}'. Dostupné: {wb.sheetnames}"
                )
            else:
                ws = wb[sheet_name]
                headers_present = set(_read_header_row_values(ws))
                req = required_headers()

                missing = [h for h in sorted(req) if h not in headers_present]
                if missing:
                    report.add_problem(
                        "V Excelu chybí povinné hlavičky: " + ", ".join(missing)
                    )

                if not headers_present:
                    report.add_problem(
                        f"List '{sheet_name}' je prázdný – musí obsahovat záhlaví v prvním řádku."
                    )

    try:
        xml_cfg = load_xmlworker_config_from_dict(config)
    except Exception as e:
        report.add_problem(f"Nelze načíst XMLWorker konfiguraci: {e}")
    else:
        ok, msg = test_xmlworker(xml_cfg)
        if not ok:
            report.add_problem(f"Pohoda XML Worker: {msg}")
        else:
            report.info["xmlworker"] = msg


    ok, err = _check_smtp_channel(
        config.get("settings", {}),
        label="Hlavní SMTP",
        require_mail_to=False,
    )
    if not ok:
        report.add_problem(err)
    else:
        report.info["main_smtp"] = "OK"

    trigger1_settings = config.get("trigger1_report", {}) or {}
    ok, err = _check_smtp_channel(
        trigger1_settings,
        label="Trigger1 report SMTP",
        require_mail_to=True,
    )
    if not ok:
        report.add_problem(err)
    else:
        report.info["trigger1_report_smtp"] = "OK"


    if report.ok:
        log_info("[Pohoda mServer] OK")
    else:
        for p in report.problems:
            log_error(p)
        for w in report.warnings:
            log_info("[PREFLIGHT][WARN] " + w)
    
    if strict and not report.ok:
        raise RuntimeError("Preflight selhal: " + "; ".join(report.problems))
    

    return report
