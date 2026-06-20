from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import time
from xml.sax.saxutils import escape as xml_escape

from libs.pohoda_utils import (
    load_cfg,
    load_xmlworker_config,
    resolve_default_config_path,
    pohoda_xml_request,
    win1250_bytes_to_utf8_str,
)
from libs.invoice_storage import store_invoice_pdf
from libs.invoice_workflow import cleanup_export_dir


def _wait_for_pdf(export_dir: Path, filename: str, timeout_sec: float = 30.0) -> Path:
    target = export_dir / filename
    deadline = time.time() + timeout_sec
    last_size = -1

    while time.time() < deadline:
        if target.exists():
            sz = target.stat().st_size
            if sz > 0 and sz == last_size:
                return target
            last_size = sz
        time.sleep(0.3)

    raise FileNotFoundError(f"PDF se neobjevilo včas: {target}")


@dataclass(frozen=True)
class FinalPdfResult:
    ok: bool
    pdf_src: str | None = None
    pdf_stored: str | None = None
    error: str | None = None
    response_utf8: str | None = None


def _build_print_xml_by_id(
    *,
    cfg,  # XMLWorkerConfig
    pack_id: str,
    agenda: str,
    record_id: int,
    report_id: int,
    pdf_path_win: str,
) -> str:
    agenda_e = xml_escape(agenda)
    pdf_path_e = xml_escape(pdf_path_win)

    return f"""<?xml version="1.0" encoding="Windows-1250"?>
<dat:dataPack
  xmlns:dat="http://www.stormware.cz/schema/version_2/data.xsd"
  xmlns:prn="http://www.stormware.cz/schema/version_2/print.xsd"
  xmlns:ftr="http://www.stormware.cz/schema/version_2/filter.xsd"
  id="{xml_escape(pack_id)}"
  ico="{cfg.ico}"
  application="{xml_escape(cfg.application)}"
  version="{xml_escape(cfg.version)}"
  note="Print final invoice PDF">

  <dat:dataPackItem id="{xml_escape(pack_id)}" version="{xml_escape(cfg.version)}">
    <prn:print version="1.0">

      <prn:record agenda="{agenda_e}">
        <ftr:filter>
          <ftr:id>{int(record_id)}</ftr:id>
        </ftr:filter>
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
                    <prn:value>false</prn:value>
                    <prn:name>Včetně zaúčtování</prn:name>
               </prn:checkbox1>
               <prn:checkbox2>
                    <prn:value>true</prn:value>
                    <prn:name>Včetně IBAN</prn:name>
               </prn:checkbox2>
               <prn:checkbox5>
                    <prn:value>true</prn:value>
                    <prn:name>Včetně vazeb</prn:name>
               </prn:checkbox5>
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


def export_and_store_final_invoice_pdf(
    *,
    invoice_number: str,
    invoice_id: int | str,
    cislo_vyjadreni: str,
    config_path: str | None = None,
) -> FinalPdfResult:
    try:
        config_path = config_path or resolve_default_config_path()
        cfg_all = load_cfg(config_path)

        print_cfg = cfg_all.get("PohodaPrintPDFFinal") or {}
        agenda = str(print_cfg.get("agenda") or "vydane_faktury")
        report_id = int(print_cfg.get("report_id") or 0)
        if report_id <= 0:
            raise ValueError("V config.yml chybí PohodaPrintPDFFinal.report_id nebo je neplatné.")

        export_cfg = cfg_all.get("PohodaExport") or {}
        export_dir = Path(export_cfg.get("export_dir", "/mnt/pohoda_export"))
        cleanup_export_dir(export_dir, patterns=("FA_*.pdf", "*.pdf", "*.isdoc"))

        xw_cfg = load_xmlworker_config(config_path)

        pdf_path_tpl = str(print_cfg.get("pdf_path_win_template") or "")
        if not pdf_path_tpl:
            raise ValueError("V config.yml chybí PohodaPrintPDFFinal.pdf_path_win_template")

        pdf_path_win = pdf_path_tpl.format(invoice_number=invoice_number)

        xml = _build_print_xml_by_id(
            cfg=xw_cfg,
            pack_id=f"PRINT_FA_{invoice_number}",
            agenda=agenda,
            record_id=int(invoice_id),
            report_id=report_id,
            pdf_path_win=pdf_path_win,
        )

        http_code, resp_win1250 = pohoda_xml_request(xw_cfg, xml)
        resp_utf8 = win1250_bytes_to_utf8_str(resp_win1250)

        expected_name = f"FA_{invoice_number}.pdf"
        pdf_src = _wait_for_pdf(export_dir, expected_name, timeout_sec=30.0)

        pdf_stored = store_invoice_pdf(src_pdf=pdf_src, cislo_vyjadreni=cislo_vyjadreni)

        return FinalPdfResult(ok=True, pdf_src=str(pdf_src), pdf_stored=str(pdf_stored))

    except Exception as e:
        return FinalPdfResult(ok=False, error=str(e))
