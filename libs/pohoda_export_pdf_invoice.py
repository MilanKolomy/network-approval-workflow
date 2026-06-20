from __future__ import annotations

import errno
import time
import sys
import os
import argparse
import textwrap
from xml.sax.saxutils import escape as xml_escape
from pathlib import Path

import xml.etree.ElementTree as ET

from libs.pohoda_utils import (
    load_cfg,
    load_xmlworker_config,
    resolve_default_config_path,
    pohoda_xml_request,
    win1250_bytes_to_utf8_str,
    export_dir_lock,
)

def parse_print_response(resp_xml_utf8: str) -> dict:
    """
    Vytáhne stav tisku z prn:printResponse + případnou chybu z rdc:detail.
    Vrací dict: {pack_state, print_state, errno, note, xpath, value_requested}
    """
    out = {
        "pack_state": None,
        "print_state": None,
        "errno": None,
        "note": None,
        "xpath": None,
        "value_requested": None,
    }

    try:
        root = ET.fromstring(resp_xml_utf8)
    except Exception:
        return out

    ns = {
        "rsp": "http://www.stormware.cz/schema/version_2/response.xsd",
        "prn": "http://www.stormware.cz/schema/version_2/print.xsd",
        "rdc": "http://www.stormware.cz/schema/version_2/documentresponse.xsd",
    }

    out["pack_state"] = root.get("state")

    pr = root.find(".//prn:printResponse", ns)
    if pr is not None:
        out["print_state"] = pr.get("state")

        detail = pr.find(".//rdc:detail", ns)
        if detail is not None:
            def _t(tag: str) -> str | None:
                el = detail.find(f"rdc:{tag}", ns)
                return el.text.strip() if el is not None and el.text else None

            out["errno"] = _t("errno")
            out["note"] = _t("note")
            out["xpath"] = _t("XPath")
            out["value_requested"] = _t("valueRequested")

    return out


def cleanup_export_dir(export_dir: Path, *, retries: int = 20, sleep_sec: float = 0.3) -> None:
    """
    Smaže všechny soubory v exportní složce.
    Na CIFS/SMB se může stát, že soubor je chvíli "busy" -> retry.
    """
    if not export_dir.exists():
        return

    for p in export_dir.iterdir():
        if not p.is_file():
            continue

        last_err = None
        for i in range(retries):
            try:
                p.unlink()
                last_err = None
                break
            except FileNotFoundError:
                last_err = None
                break
            except OSError as e:
                last_err = e
                # EBUSY (16) nebo EPERM se na SMB objevují při zamčení/otevření
                if e.errno in (errno.EBUSY, errno.EPERM, errno.EACCES):
                    time.sleep(sleep_sec)
                    continue
                raise  # jiné chyby neignorujeme

        if last_err is not None:
            # poslední pokus: zkusíme rename (často projde i když unlink ne)
            try:
                tmp = p.with_name(f".deleting_{int(time.time())}_{p.name}")
                p.rename(tmp)
                # a zkusíme smazat přejmenované
                try:
                    tmp.unlink()
                except OSError:
                    # když stále busy, nevadí – smaže se při dalším běhu cleanupu
                    pass
            except OSError:
                # když ani rename nejde, necháme soubor být, ať export může pokračovat
                print(f"[WARN] Nelze smazat ani přejmenovat (busy): {p}", file=sys.stderr)


def _format_template(tpl: str, *, invoice_number: str) -> str:
    return (tpl or "").replace("{invoice_number}", invoice_number)


def build_print_pdf_xml(
    *,
    ico: str,
    application: str,
    version: str,
    invoice_number: str,
    agenda: str,
    report_id: int,
    pdf_path_win: str,
) -> str:
    # Pozn.: u filtru většinou stačí Cislo = '...'
    invoice_e = xml_escape(invoice_number)
    agenda_e  = xml_escape(agenda)
    pdf_path_e = xml_escape(pdf_path_win)

    xml = textwrap.dedent(
        f"""\
        <?xml version="1.0" encoding="Windows-1250"?>
        <dat:dataPack
          xmlns:dat="http://www.stormware.cz/schema/version_2/data.xsd"
          xmlns:prn="http://www.stormware.cz/schema/version_2/print.xsd"
          xmlns:ftr="http://www.stormware.cz/schema/version_2/filter.xsd"
          id="PRINT_PDF_01"
          ico="{xml_escape(ico)}"
          application="{xml_escape(application)}"
          version="{xml_escape(version)}"
          note="Tisk do PDF: {invoice_e}">

          <dat:dataPackItem id="PRINT_PDF_01" version="{xml_escape(version)}">
            <prn:print version="1.0">

              <prn:record agenda="{agenda_e}">
                <ftr:queryFilter>
                  <ftr:filter>(Cislo = '{invoice_e}')</ftr:filter>
                </ftr:queryFilter>
              </prn:record>

              <prn:printerSettings>
                <prn:report>
                  <prn:id>{int(report_id)}</prn:id>
                </prn:report>

                <prn:pdf>
                  <prn:fileName>{pdf_path_e}</prn:fileName>
                </prn:pdf>
                <prn:parameters>
                    <prn:copy>1</prn:copy>
                    <prn:checkbox1>
                         <prn:value>true</prn:value>
                         <prn:name>Včetně uvedení DPH</prn:name>
                    </prn:checkbox1>
                    <prn:checkbox2>
                         <prn:value>true</prn:value>
                         <prn:name>Včetně IBAN</prn:name>
                    </prn:checkbox2>
                    <prn:checkbox6>
                         <prn:value>false</prn:value>
                         <prn:name>Platební údaje</prn:name>
                    </prn:checkbox6>
                    <prn:checkbox8>
                         <prn:value>false</prn:value>
                         <prn:name>Včetně položek slož. zásob</prn:name>
                    </prn:checkbox8>
                    <prn:text3>
                         <prn:value></prn:value>
                         <prn:name></prn:name>
                    </prn:text3>
               </prn:parameters>
              </prn:printerSettings>

            </prn:print>
          </dat:dataPackItem>
        </dat:dataPack>
        """
    )

    return xml


def export_invoice_pdf(
    *,
    config_path: str,
    invoice_number: str,
    agenda: str | None = None,
    report_id: int | None = None,
    pdf_path_win: str | None = None,
) -> dict:
    """
    Exportuje (tiskne) doklad z POHODY do PDF přes XMLWorker.
    Vrací dict s info: http_code, pdf_path_win, pdf_path_unc, response_text
    """
    cfg_all = load_cfg(config_path)
    xw = load_xmlworker_config(config_path)

    sec = cfg_all.get("PohodaPrintPDF") or {}

    agenda_final = agenda or str(sec.get("agenda", "vydane_zalohove_faktury"))
    report_final = int(report_id if report_id is not None else sec.get("report_id", 240))

    # Cesty z configu (šablony)
    tpl_win = str(sec.get("pdf_path_win_template", r"C:\ProgramData\STORMWARE\POHODA SQL\Export\FA_{invoice_number}.pdf"))
    tpl_unc = str(sec.get("pdf_path_unc_template", r"\\10.0.0.1\POHODA_SQL_DATA\Export\FA_{invoice_number}.pdf"))

    pdf_win_final = pdf_path_win or _format_template(tpl_win, invoice_number=invoice_number)
    pdf_unc_final = _format_template(tpl_unc, invoice_number=invoice_number)

    xml = build_print_pdf_xml(
        ico=xw.ico,
        application=xw.application,
        version=xw.version,
        invoice_number=invoice_number,
        agenda=agenda_final,
        report_id=report_final,
        pdf_path_win=pdf_win_final,
    )

    http_code, resp_win1250 = pohoda_xml_request(xw, xml)
    resp_text = win1250_bytes_to_utf8_str(resp_win1250)

    parsed = parse_print_response(resp_text)
    ok = (200 <= int(http_code) < 300) and (parsed.get("print_state") == "ok")

    return {
        "http_code": http_code,
        "agenda": agenda_final,
        "report_id": report_final,
        "pdf_path_win": pdf_win_final,
        "pdf_path_unc": pdf_unc_final,
        "response_text": resp_text,
        "ok": ok,
        "pack_state": parsed.get("pack_state"),
        "print_state": parsed.get("print_state"),
        "errno": parsed.get("errno"),
        "note": parsed.get("note"),
        "xpath": parsed.get("xpath"),
        "value_requested": parsed.get("value_requested"),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Pohoda: export/tisk dokladu do PDF přes XMLWorker")
    ap.add_argument("invoice_number", help="Číslo dokladu (např. 26VZF00008)")
    ap.add_argument("--config", default=None, help="Cesta ke config.yml (default: auto)")
    ap.add_argument("--agenda", default=None, help="Agenda (default z configu)")
    ap.add_argument("--report-id", default=None, type=int, help="Report ID (default z configu)")
    ap.add_argument("--pdf-win", default=None, help="Přímá Windows cesta pro uložení PDF (přebije config šablonu)")

    args = ap.parse_args()

    config_path = args.config or resolve_default_config_path()
    if not os.path.isfile(config_path):
        print(f"[ERROR] config.yml nenalezen: {config_path}", file=sys.stderr)
        return 2

    cfg_all = load_cfg(config_path)
    export_cfg = cfg_all.get("PohodaExport") or {}
    export_dir = Path(export_cfg.get("export_dir", "/mnt/pohoda_export"))
    lock_ttl = int(export_cfg.get("lock_ttl_sec", 600))

    try:
        # LOCK + cleanup musí být uvnitř try
        with export_dir_lock(str(export_dir), max_age_sec=lock_ttl):
            cleanup_export_dir(export_dir)

            result = export_invoice_pdf(
                config_path=config_path,
                invoice_number=args.invoice_number,
                agenda=args.agenda,
                report_id=args.report_id,
                pdf_path_win=args.pdf_win,
            )

        print(f"[INFO] Použitý config: {config_path}")
        print(f"[INFO] agenda: {result['agenda']}, report_id: {result['report_id']}")
        print(f"[INFO] PDF (POHODA local): {result['pdf_path_win']}")
        print(f"[INFO] PDF (UNC):          {result['pdf_path_unc']}")
        print(f"[INFO] HTTP: {result['http_code']}")
        print(f"[INFO] pack_state: {result.get('pack_state')}, print_state: {result.get('print_state')}")
        if not result["ok"]:
           print(f"[ERROR] errno={result.get('errno')} note={result.get('note')}", file=sys.stderr)
           print(result["response_text"])        

        if result["ok"]:
            print(result["pdf_path_win"])
            return 0
        return 1

    except Exception as e:
        print("[ERROR] Chyba při exportu PDF:", file=sys.stderr)
        print(str(e), file=sys.stderr)
        return 1




if __name__ == "__main__":
    raise SystemExit(main())
