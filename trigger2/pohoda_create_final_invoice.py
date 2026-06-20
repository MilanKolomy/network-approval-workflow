from __future__ import annotations

from dataclasses import dataclass
from xml.sax.saxutils import escape as xml_escape
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP

from libs.pohoda_utils import pohoda_xml_request, win1250_bytes_to_utf8_str
from libs.pohoda_create_invoice import parse_create_response_number  # reuse parser odpovědi


@dataclass(frozen=True)
class FinalInvoiceResult:
    ok: bool
    invoice_number: str | None = None
    invoice_id: str | None = None
    http_code: int | None = None
    response_utf8: str | None = None
    error: str | None = None


def _render_items_xml(items: list[dict]) -> tuple[str, float]:
    """
    Vygeneruje XML pro invoiceItem a vrátí (items_xml, total_sum),
    kde total_sum = suma quantity*unitPrice.
    """
    out: list[str] = []
    total = 0.0

    for it in items:
        text = xml_escape(str(it.get("text", "")))
        qty = float(it.get("quantity", 1) or 1)
        unit = xml_escape(str(it.get("unit", "ks")))
        pay_vat = "true" if bool(it.get("payVAT", False)) else "false"
        rate_vat = xml_escape(str(it.get("rateVAT", "high")))
        unit_price = float(it.get("unitPrice", 0.0) or 0.0)

        total += qty * unit_price

        out.append(f"""
        <inv:invoiceItem>
          <inv:text>{text}</inv:text>
          <inv:quantity>{qty:g}</inv:quantity>
          <inv:unit>{unit}</inv:unit>
          <inv:payVAT>{pay_vat}</inv:payVAT>
          <inv:rateVAT>{rate_vat}</inv:rateVAT>
          <inv:homeCurrency>
            <typ:unitPrice>{unit_price:.2f}</typ:unitPrice>
          </inv:homeCurrency>
        </inv:invoiceItem>
        """.rstrip())

    return "\n".join(out), total



def build_final_invoice_xml_zero_total(
    *,
    cfg,  # XMLWorkerConfig z vašich pohoda_utils
    pack_id: str,
    zfa_number: str,
    vs: str,
    issue_date: str,  # YYYY-MM-DD
    date_tax: str,  # YYYY-MM-DD
    payment_type_ids: str,
    partner: dict,
    text: str,
    items: list[dict],
) -> str:
    """
    Vytvoří issuedInvoice + odpočet zálohy tak, aby:
      - Rekapitulace DPH obsahovala DPH z položek (items),
      - odpočet zálohy se NEpromítl do DPH (rateVAT=none, priceVAT=0),
      - celkem k úhradě vyšlo 0 i při zaokrouhlení nahoru na Kč,
        kdy Pohoda uvádí zaokrouhlení samostatně (mimo DPH).

    Postup:
      1) Vystaví položky (items) standardně se sazbou DPH
      2) Přidá vazbený odpočet zálohy ve výši -gross (částka vč. DPH), ale bez DPH
      3) Pokud Pohoda zaokrouhluje nahoru (gross -> gross_rounded), přidá dorovnání -delta (bez DPH)
    """
    items_xml, total = _render_items_xml(items)

    # total je základ bez DPH (net)
    net = Decimal(str(total)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    vat = (net * Decimal("0.21")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    gross = (net + vat).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    # Pohoda zaokrouhluje celkovou částku nahoru na celé koruny
    gross_rounded = gross.quantize(Decimal("1"), rounding=ROUND_CEILING)
    delta = (gross_rounded - gross).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    # Odpočet zálohy jako FINANČNÍ odpočet (bez DPH) v částce vč. DPH:
    gross_neg = (-gross).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    manual_rounding_deduction_xml = ""
    if delta > Decimal("0.00"):
        # Dorovnání vlivu zaokrouhlení – také bez DPH
        delta_neg = (-delta).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        manual_rounding_deduction_xml = f"""
        <inv:invoiceAdvancePaymentItem>
          <inv:quantity>1</inv:quantity>
          <inv:payVAT>false</inv:payVAT>
          <inv:rateVAT>none</inv:rateVAT>
          <inv:homeCurrency>
               <typ:unitPrice>{float(delta_neg):.2f}</typ:unitPrice>
               <typ:price>{float(delta_neg):.2f}</typ:price>
               <typ:priceVAT>0</typ:priceVAT>
               <typ:priceSum>{float(delta_neg):.2f}</typ:priceSum>
          </inv:homeCurrency>
        </inv:invoiceAdvancePaymentItem>
        """.rstrip()

    company_e = xml_escape(str(partner.get("company", "") or ""))
    street_e = xml_escape(str(partner.get("street", "") or ""))
    city_e = xml_escape(str(partner.get("city", "") or ""))
    zip_e = xml_escape(str(partner.get("zip", "") or ""))
    ico_e = xml_escape(str(partner.get("ico", "") or ""))
    dic_e = xml_escape(str(partner.get("dic", "") or ""))

    vs_e = xml_escape(str(vs or ""))
    zfa_e = xml_escape(str(zfa_number or ""))
    text_e = xml_escape(str(text or ""))
    pay_ids_e = xml_escape(str(payment_type_ids or "PREVODEM"))

    xml = f"""<?xml version="1.0" encoding="Windows-1250"?>
<dat:dataPack
  xmlns:dat="http://www.stormware.cz/schema/version_2/data.xsd"
  xmlns:inv="http://www.stormware.cz/schema/version_2/invoice.xsd"
  xmlns:typ="http://www.stormware.cz/schema/version_2/type.xsd"
  id="{xml_escape(pack_id)}"
  ico="{cfg.ico}"
  application="{xml_escape(cfg.application)}"
  version="{xml_escape(cfg.version)}"
  note="Vystaveni radne faktury s odpoctem zalohy (0 celkem)">

  <dat:dataPackItem id="{xml_escape(pack_id)}" version="{xml_escape(cfg.version)}">
    <inv:invoice version="{xml_escape(cfg.version)}">
      <inv:invoiceHeader>

        <inv:invoiceType>issuedInvoice</inv:invoiceType>
        <inv:symVar>{vs_e}</inv:symVar>
        <inv:text>{text_e}</inv:text>
        <inv:date>{xml_escape(issue_date)}</inv:date>
        <inv:dateTax>{xml_escape(date_tax)}</inv:dateTax>

        <inv:partnerIdentity>
          <typ:address>
            <typ:company>{company_e}</typ:company>
            <typ:street>{street_e}</typ:street>
            <typ:city>{city_e}</typ:city>
            <typ:zip>{zip_e}</typ:zip>
            <typ:ico>{ico_e}</typ:ico>
            <typ:dic>{dic_e}</typ:dic>
          </typ:address>
        </inv:partnerIdentity>

        <inv:paymentType>
          <typ:ids>{pay_ids_e}</typ:ids>
        </inv:paymentType>

      </inv:invoiceHeader>

      <inv:invoiceDetail>

        {items_xml}

        <!-- Vazbený odpočet zálohy: odečte UHRAZENOU částku vč. DPH, ale BEZ DPH vlivu -->
        <inv:invoiceAdvancePaymentItem>
          <inv:sourceDocument>
            <typ:number>{zfa_e}</typ:number>
          </inv:sourceDocument>
          <inv:quantity>1</inv:quantity>
          <inv:payVAT>false</inv:payVAT>
          <inv:rateVAT>none</inv:rateVAT>
          <inv:homeCurrency>
               <typ:unitPrice>{float(gross_neg):.2f}</typ:unitPrice>
               <typ:price>{float(gross_neg):.2f}</typ:price>
               <typ:priceVAT>0</typ:priceVAT>
               <typ:priceSum>{float(gross_neg):.2f}</typ:priceSum>
          </inv:homeCurrency>
        </inv:invoiceAdvancePaymentItem>

        <!-- Dorovnání zaokrouhlení (mimo DPH) -->
        {manual_rounding_deduction_xml}

      </inv:invoiceDetail>

    </inv:invoice>
  </dat:dataPackItem>
</dat:dataPack>
"""
    return xml



def create_final_invoice_zero_total(
    *,
    cfg,
    xml: str,
) -> FinalInvoiceResult:
    """
    Odešle XML do Pohody, vrátí číslo dokladu FA (rdc:number) přes existující parser.
    """
    http_code, resp_win1250 = pohoda_xml_request(cfg, xml)

    doc_id, doc_no = parse_create_response_number(resp_win1250)

    resp_utf8 = win1250_bytes_to_utf8_str(resp_win1250)

    if ('inv:invoiceResponse' in resp_utf8 and 'state="error"' in resp_utf8) or "<rdc:id>0</rdc:id>" in resp_utf8:
      return FinalInvoiceResult(
          ok=False,
          http_code=http_code,
          response_utf8=resp_utf8,
          error="Pohoda vrátila invoiceResponse state=error – doklad nebyl vytvořen.",
      )

    if not doc_no:        
        return FinalInvoiceResult(
            ok=False,
            http_code=http_code,
            response_utf8=resp_utf8,
            error="Nepodařilo se získat číslo řádné FA (rdc:number).",
        )

    return FinalInvoiceResult(ok=True, invoice_number=doc_no, invoice_id=doc_id, http_code=http_code)
