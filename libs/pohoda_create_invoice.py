from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import sys
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

try:
    import yaml  # PyYAML
except ImportError:
    yaml = None

from libs.pohoda_utils import (
    XMLWorkerConfig,
    load_xmlworker_config,
    resolve_default_config_path,
    pohoda_xml_request,
    win1250_bytes_to_utf8_str,
)


TEST_INPUT = {
    "text": "Zálohová faktura – záloha na práce",
    "partner": {
        "company": "Test s.r.o.",
        "street": "Ulice 1",
        "city": "Olomouc",
        "zip": "77900",
        "ico": "12345678",
        "dic": "CZ12345678",
    },
    "days_due": 14,
    "advance_amount": 10000.00,
    "vat_rate": "high",          # low / high / third ... dle Pohody
    "issue_date": "2026-01-26",   # YYYY-MM-DD
    "payment_type_ids": "PREVODEM",
}


@dataclass(frozen=True)
class XMLWorkerConfig:
    url: str
    user: str
    password: str
    ico: str
    application: str = "Python"
    version: str = "2.0"
    timeout_sec: int = 120

def parse_create_response_number(resp_win1250: bytes) -> tuple[str | None, str | None]:
    """
    Vrátí (id, number) z:
      //rdc:producedDetails/rdc:id
      //rdc:producedDetails/rdc:number
    """
    resp_utf8 = win1250_bytes_to_utf8_str(resp_win1250)

    try:
        root = ET.fromstring(resp_utf8)
    except Exception:
        return None, None

    ns = {
        "rdc": "http://www.stormware.cz/schema/version_2/documentresponse.xsd",
    }

    id_el = root.find(".//rdc:producedDetails/rdc:id", ns)
    no_el = root.find(".//rdc:producedDetails/rdc:number", ns)

    doc_id = id_el.text.strip() if (id_el is not None and id_el.text) else None
    doc_no = no_el.text.strip() if (no_el is not None and no_el.text) else None
    return doc_id, doc_no

def _render_invoice_items_xml(items: list[dict]) -> str:
    out: list[str] = []
    for it in items:
        text = xml_escape(str(it.get("text", "")))
        qty = str(it.get("quantity", 1))
        unit = xml_escape(str(it.get("unit", "ks")))
        pay_vat = "true" if bool(it.get("payVAT", False)) else "false"
        rate_vat = xml_escape(str(it.get("rateVAT", "high")))
        price = float(it.get("unitPrice", 0.0))

        out.append(f"""
        <inv:invoiceItem>
          <inv:text>{text}</inv:text>
          <inv:quantity>{qty}</inv:quantity>
          <inv:unit>{unit}</inv:unit>
          <inv:payVAT>{pay_vat}</inv:payVAT>
          <inv:rateVAT>{rate_vat}</inv:rateVAT>
          <inv:homeCurrency>
            <typ:unitPrice>{price:.2f}</typ:unitPrice>
          </inv:homeCurrency>
        </inv:invoiceItem>
        """.rstrip())
    return "\n".join(out)


def build_create_advance_invoice_xml(
    cfg: XMLWorkerConfig,
    text: str,
    partner: dict,
    issue_date: str,
    days_due: int,
    vat_rate: str,
    items: list[dict], 
    express_lhuta: str,   
    payment_type_ids: str = "PREVODEM",
) -> str:
    
    items_xml = _render_invoice_items_xml(items)
    try:
        d_issue = datetime.strptime(issue_date, "%Y-%m-%d").date()
    except ValueError as e:
        raise ValueError("issue_date musí být ve formátu YYYY-MM-DD") from e

    d_due = d_issue + timedelta(days=int(days_due))
    due_date = d_due.strftime("%Y-%m-%d")

    text_e = xml_escape(text or "")
    company_e = xml_escape(str(partner.get("company", "") or ""))
    street_e = xml_escape(str(partner.get("street", "") or ""))
    city_e = xml_escape(str(partner.get("city", "") or ""))

    zip_ = xml_escape(str(partner.get("zip", "") or ""))
    ico_ = xml_escape(str(partner.get("ico", "") or ""))
    dic_ = xml_escape(str(partner.get("dic", "") or ""))

    note_text = (
     "Po uhrazení zálohové faktury vám bude obratem zaslána řádná faktura - daňový doklad. "
     "Ve lhůtě do 30 dnů po uhrazení této zálohové faktury Vám bude vydáno vyjádření. "
     "Pokud jste si objednali expresní vyřízení bude zasláno do 5 dnů na Vámi uvedenou e-mailovou adresu."
     )
    
    if not express_lhuta:
       note_text += " Expresní vyřízení si objednejte e-mailem na vyjadreni@firma.cz."

    # Pohoda XMLWorker vyžaduje Windows-1250; znaky mimo cp1250 jsou nahrazeny XML entitami.
    xml = f"""<?xml version="1.0" encoding="Windows-1250"?>
<dat:dataPack
  xmlns:dat="http://www.stormware.cz/schema/version_2/data.xsd"
  xmlns:inv="http://www.stormware.cz/schema/version_2/invoice.xsd"
  xmlns:typ="http://www.stormware.cz/schema/version_2/type.xsd"
  id="CREATE_ZFA_01"
  ico="{cfg.ico}"
  application="{xml_escape(cfg.application)}"
  version="{xml_escape(cfg.version)}"
  note="Vystaveni zalohove faktury">

  <dat:dataPackItem id="CREATE_ZFA_01" version="{xml_escape(cfg.version)}">
    <inv:invoice version="{xml_escape(cfg.version)}">
      <inv:invoiceHeader>

        <inv:invoiceType>issuedAdvanceInvoice</inv:invoiceType>
        <inv:text>{text_e}</inv:text>

        <inv:date>{d_issue.strftime("%Y-%m-%d")}</inv:date>
        <inv:dateDue>{due_date}</inv:dateDue>

        <inv:partnerIdentity>
          <typ:address>
            <typ:company>{company_e}</typ:company>
            <typ:street>{street_e}</typ:street>
            <typ:city>{city_e}</typ:city>
            <typ:zip>{zip_}</typ:zip>
            <typ:ico>{ico_}</typ:ico>
            <typ:dic>{dic_}</typ:dic>
          </typ:address>
        </inv:partnerIdentity>

        <inv:paymentType>
          <typ:ids>{xml_escape(payment_type_ids)}</typ:ids>
        </inv:paymentType>

        <inv:note>{xml_escape(note_text)}</inv:note>

      </inv:invoiceHeader>

      <inv:invoiceDetail>
      
        {items_xml}

      </inv:invoiceDetail>

    </inv:invoice>
  </dat:dataPackItem>
</dat:dataPack>
"""

    return xml


def create_advance_invoice(
    cfg: XMLWorkerConfig,
    invoice_params: dict,
) -> str:
    """
    Vytvoří zálohovou fakturu a vrátí číslo dokladu (rdc:number).
    Pokud odpověď číslo neobsahuje, vyhodí výjimku s diagnostikou.
    """
    
    xml = build_create_advance_invoice_xml(
          cfg,
          text=invoice_params["text"],
          partner=invoice_params["partner"],
          issue_date=invoice_params["issue_date"],
          days_due=int(invoice_params.get("days_due", 14)),
          vat_rate=str(invoice_params.get("vat_rate", "high")),
          items=invoice_params["items"],
          express_lhuta=invoice_params["express_lhuta"],
          payment_type_ids=str(invoice_params.get("payment_type_ids", "PREVODEM")),
          )

    http_code, resp_win1250 = pohoda_xml_request(cfg, xml)
    doc_id, doc_no = parse_create_response_number(resp_win1250)

    if not doc_no:
        resp_utf8 = win1250_bytes_to_utf8_str(resp_win1250)
        raise RuntimeError(
            "Nepodařilo se získat číslo dokladu (rdc:number).\n"
            f"HTTP: {http_code}\n"
            f"doc_id: {doc_id}\n"
            f"response_utf8:\n{resp_utf8}"
        )

    return doc_no


def main() -> int:
    try:
        config_path = resolve_default_config_path()
        cfg = load_xmlworker_config(config_path)

        print(f"[INFO] Použitý config: {config_path}")

        doc_no = create_advance_invoice(cfg, TEST_INPUT)

        print(f"[OK] Vytvořena zálohová faktura: {doc_no}")
        # čisté číslo FA pro bash / pipe
        print(doc_no)

        return 0

    except Exception as e:
        print("[ERROR] Chyba při vytváření faktury:", file=sys.stderr)
        print(str(e), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
