#!/usr/bin/env python3
"""Standalone tisk (export) zálohové faktury z POHODY do PDF přes XML mServer.

Skript slouží k manuálnímu ověření tisku. V produkci se tisk řídí přes
libs/pohoda_export_pdf_invoice.py s parametry z config.yml.
"""

import base64
import sys
import textwrap
import requests


URL = "http://pohoda-server:4444/xml"
USER = "XMLWorker"
PASS = ""
ICO = "12345678"

INVOICE_NUMBER = "26VZF00001"
REPORT_ID = 240

# Windows cesta pro Pohodu (musí být absolutní, jako by ji viděl Pohoda server)
PDF_PATH_WIN = rf"C:\ProgramData\STORMWARE\POHODA SQL\Export\FA_{INVOICE_NUMBER}.pdf"

# UNC cesta přes síťový share (pro přístup z Linuxu)
PDF_PATH_NET = rf"\\pohoda-server\POHODA_SQL_DATA\Export\FA_{INVOICE_NUMBER}.pdf"


def build_xml(invoice_number: str, report_id: int, pdf_path_win: str) -> str:
    # VZF filtrujeme jen přes Cislo (ne FA.Cislo, které platí jen pro vydané FA)
    return textwrap.dedent(f"""\
    <?xml version="1.0" encoding="Windows-1250"?>
    <dat:dataPack
      xmlns:dat="http://www.stormware.cz/schema/version_2/data.xsd"
      xmlns:prn="http://www.stormware.cz/schema/version_2/print.xsd"
      xmlns:ftr="http://www.stormware.cz/schema/version_2/filter.xsd"
      id="PRINT01"
      ico="{ICO}"
      application="Python"
      version="2.0"
      note="Tisk FA {invoice_number} do PDF">

      <dat:dataPackItem id="PRINT01" version="2.0">
        <prn:print version="1.0">

          <prn:record agenda="vydane_zalohove_faktury">
            <ftr:queryFilter>
              <ftr:filter>(Cislo = '{invoice_number}')</ftr:filter>
            </ftr:queryFilter>
          </prn:record>

          <prn:printerSettings>
            <prn:report>
              <prn:id>{report_id}</prn:id>
            </prn:report>

            <prn:pdf>
              <prn:fileName>{pdf_path_win}</prn:fileName>
            </prn:pdf>
          </prn:printerSettings>

        </prn:print>
      </dat:dataPackItem>
    </dat:dataPack>
    """)


def main() -> int:
    xml = build_xml(INVOICE_NUMBER, REPORT_ID, PDF_PATH_WIN)

    stw_auth = "Basic " + base64.b64encode(f"{USER}:{PASS}".encode("utf-8")).decode("ascii")

    headers = {
        "STW-Authorization": stw_auth,
        "Content-Type": "text/xml; charset=Windows-1250",
        "Accept": "text/xml",
    }

    try:
        # Pohoda XMLWorker přijímá tělo v cp1250
        resp = requests.post(URL, data=xml.encode("cp1250"), headers=headers, timeout=120)
    except requests.RequestException as e:
        print(f"HTTP error: {e}", file=sys.stderr)
        return 2

    print(f"HTTP: {resp.status_code}")
    print(f"PDF (POHODA local): {PDF_PATH_WIN}")
    print(f"PDF (UNC):          {PDF_PATH_NET}\n")

    # Pohoda vrací cp1250, requests to nedetekuje správně
    resp.encoding = "cp1250"
    print(resp.text)

    return 0 if resp.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
