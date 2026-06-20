#trigger2/main.py

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any
from datetime import datetime, timedelta

from libs.config_utils import BASE_DIR, load_config
from libs.pohoda_utils import resolve_default_config_path, load_xmlworker_config
from libs.prepare import run_preflight
from libs.main_utils import s as _s, split_address, build_invoice_items_from_row
from libs.excel_export import update_request_field_by_cislo, load_excel_row_by_cislo
from libs.pohoda_utils import get_dic_from_ares
from libs.mail_sender import SmtpConfig, send_email
from libs.mail_client import (
    MailClient,
    ImapSettings,
    decode_mime_header,
    find_matching_rule,
    get_text_body
)

from trigger2.excel_lookup import find_rows_by_vs_and_state, find_rows_by_vs
from trigger2.zfa_number import zfa_number_from_vs
from trigger2.pohoda_export_pdf_final_invoice import export_and_store_final_invoice_pdf
from trigger2.mail_parser import extract_variabilni_symbol, extract_payment_date
from trigger2.pohoda_create_final_invoice import (
    build_final_invoice_xml_zero_total,
    create_final_invoice_zero_total,
)

TRIGGER2_DIR = BASE_DIR / "trigger2"
STATE_FILE = TRIGGER2_DIR / "last_uid.txt"


def _get_html_body(msg):
    """Vrátí text/html část e-mailu, nebo prázdný string."""
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition") or "")
            if ctype == "text/html" and "attachment" not in disp.lower():
                payload = part.get_payload(decode=True)
                if payload is None:
                    continue
                charset = part.get_content_charset() or "utf-8"
                return payload.decode(charset, errors="ignore")
        return ""

    if msg.get_content_type() == "text/html":
        payload = msg.get_payload(decode=True)
        if payload is None:
            return ""
        charset = msg.get_content_charset() or "utf-8"
        return payload.decode(charset, errors="ignore")

    return ""

# ====== PERSISTENCE (UID) ======

def load_last_uid(state_file: Path) -> int:
    if state_file.exists():
        try:
            return int(state_file.read_text().strip())
        except ValueError:
            return 0
    return 0



def save_last_uid(uid: int, state_file: Path) -> None:
    tmp = state_file.with_suffix(state_file.suffix + ".tmp")
    tmp.write_text(str(uid))
    tmp.replace(state_file)



def _load_smtp_config(settings: dict) -> SmtpConfig:
     return SmtpConfig(
          host=str(settings.get("smtp_host", "")).strip(),
          port=int(settings.get("smtp_port", 587)),
          user=(str(settings.get("smtp_user")).strip() if settings.get("smtp_user") else None),
          password=(settings.get("smtp_pass") if settings.get("smtp_pass") is not None else None),
          tls=bool(settings.get("smtp_tls", True)),
          ssl=bool(settings.get("smtp_ssl", False)),
          mail_from=str(settings.get("mail_from", "")).strip(),
          mail_from_name=str(settings.get("mail_from_name", "")).strip(),
     )



def _s(v) -> str:
    """Bezpečně převede hodnotu z Excelu na otrimovaný string."""
    if v is None:
        return ""
    return str(v).strip()


def _partner_from_row(row: dict) -> dict:
    """
    Partner v Excelu má jen zadatel_adresa -> rozsekáme na street/zip/city stejně jako Trigger1.
    """
    company = _s(row.get("zadatel_nazev") or row.get("company"))
    addr = _s(row.get("zadatel_adresa") or row.get("address"))
    street, zip_, city = split_address(addr)

    ico = _s(row.get("zadatel_ico") or row.get("ico"))
    dic = _s(row.get("zadatel_dic") or row.get("dic"))

    if ico and not dic:
        dic = get_dic_from_ares(ico) or ""

    return {
        "company": company,
        "street": street,
        "city": city,
        "zip": zip_,
        "ico": ico,
        "dic": dic,
    }



def _items_for_invoice(cfg: dict, row: dict) -> list[dict]:
    return build_invoice_items_from_row(cfg, row)

def _is_ano(value: Any) -> bool:
    if value is None:
        return False
    return str(value).strip().lower() in {"ano", "a", "yes", "y", "true", "1"}

def _parse_date(date_str: str):
    """
    Podporuje:
    - dd.mm.YYYY
    - YYYY-MM-DD
    """
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(date_str, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Neznámý formát data: {date_str}")


def compute_odeslat_dne(*, cislo_vyjadreni: int, pay_date: str) -> str:
    row = load_excel_row_by_cislo(cislo_vyjadreni)

    if not row:
        raise RuntimeError(f"Řádek pro cislo_vyjadreni={cislo_vyjadreni} nenalezen.")

    lhuta = row.get("lhuta_vyrizeni")

    base = _parse_date(pay_date)

    add_days = 5 if _is_ano(lhuta) else 25
    result = base + timedelta(days=add_days)

    # výstup vždy ve tvém excel formátu
    return result.strftime("%d.%m.%Y")


def main(
    *,
    generate_invoices: bool = True,
    send_emails: bool = True,
    log_info=print,
    log_item=print,
    log_ok=print,
    log_error=print,
) -> None:
    cfg = load_config()
    settings = (cfg.get("settings") or {})
    email = cfg.get("email_trigger2", {}) or {}

    host = str(settings.get("imap_host") or "").strip()
    user = str(settings.get("imap_user") or "").strip()
    password = str(settings.get("imap_pass") or "")
    folder = str(settings.get("imap_folder") or "INBOX").strip() or "INBOX"

    # Preflight kontroly (v produkci defaultně zapnuto)
    report = None
    if settings.get("preflight_checks", True):
        report = run_preflight(
            cfg,
            strict=settings.get("preflight_strict", True),
            log_info=log_info,
            log_error=log_error,
        )

    if report is not None and not report.ok:
        for p in report.problems:
            log_error(f"[PREFLIGHT] ❌ {p}")
        raise RuntimeError("Preflight selhal – aplikace bude ukončena.")

    log_info(f"[T2] generate_invoices={generate_invoices}, send_emails={send_emails}")

    if not host or not user:
        raise ValueError("V config.yml chybí settings.imap_host nebo settings.imap_user")

    rules = cfg.get("email_rules") or []
    if not isinstance(rules, list):
        raise ValueError("V config.yml očekávám email_rules jako seznam (list)")

    trigger2_rules = [r for r in rules if str(r.get("name") or "").strip().lower() == "trigger2"]
    if not trigger2_rules:
        raise ValueError("V config.yml chybí pravidlo email_rules: - name: trigger2")

    TRIGGER2_DIR.mkdir(parents=True, exist_ok=True)
    last_uid = load_last_uid(STATE_FILE)
    processed_max_uid = last_uid  # ✅ checkpoint průběžně

    log_info(f"[T2] Trigger 2 start. last_uid={last_uid}")

    client = MailClient(ImapSettings(host=host, user=user, password=password, folder=folder))
    try:
        log_info(f"[T2] Připojuji se na IMAP {host} / {folder}…")
        client.connect()

        uids = client.list_all_uids()
        if not uids:
            log_info("[T2] Schránka je prázdná.")
            return

        new_uids = [u for u in uids if u > last_uid]
        if not new_uids:
            log_info("[T2] Žádné nové e-maily.")
            return

        log_info(f"[T2] Nových UID: {len(new_uids)} (od {min(new_uids)} do {max(new_uids)})")

        matched = 0
        events: list[tuple[str, str]] = []  # (vs, payment_date_iso)

        for uid in new_uids:
            try:
                msg = client.fetch_message(uid)

                from_header = decode_mime_header(str(msg.get("From") or ""))
                subject = decode_mime_header(str(msg.get("Subject") or ""))

                rule = find_matching_rule(trigger2_rules, from_header, subject)
                if not rule:
                    # UID bereme jako "zpracované" (checkpoint se uloží až po úspěšném dokončení celé dávky)
                    processed_max_uid = max(processed_max_uid, uid)
                    continue

                matched += 1
                log_info(f"[T2] e-mail UID: {uid} | From: {from_header}")

                body = _get_html_body(msg) or get_text_body(msg)
                vs = extract_variabilni_symbol(body)
                pay_date = extract_payment_date(body) or ""

                if vs:
                    events.append((vs, pay_date))
                    log_ok(f"[T2]   VS: {vs} | Datum: {pay_date or '—'}")
                else:
                    log_info("[T2]   VS: nenalezeno")

                # checkpoint po úspěšném zpracování UID (uloží se až po úspěšném dokončení celé dávky)
                processed_max_uid = max(processed_max_uid, uid)

            except Exception as e:
                # FATÁLNÍ: jakákoliv chyba během čtení/parsu e-mailů musí ukončit běh a NEPOSUNOUT last_uid
                log_error(f"[T2] ❌ UID {uid}: chyba při zpracování e-mailu: {e}")
                raise

        # --- Excel lookup + report (Nenalezeno / Duplicita) ---
        if events:
            all_vs = [vs for (vs, _) in events if str(vs).strip()]
            if not all_vs:
                log_info("[T2] Excel lookup přeskočen – žádné validní VS.")
            else:
                # 1) stavy z Excelu
                ok_matches = find_rows_by_vs_and_state(all_vs, required_state="Zálohová faktura odeslána")
                dup_matches = find_rows_by_vs_and_state(all_vs, required_state="Ověřit")
                any_matches = find_rows_by_vs(all_vs)

                ok_by_vs = {m.vs: m for m in ok_matches}
                dup_vs_set = {m.vs for m in dup_matches}
                any_vs_set = {m.vs for m in any_matches}

                # NOVÉ: mapa VS -> datum platby z e-mailu
                # bere první datum pro daný VS v rámci dávky
                vs_to_pay_date: dict[str, str] = {}
                for vs, pay_date in events:
                    vs_s = str(vs).strip()
                    if not vs_s:
                        continue
                    if vs_s not in vs_to_pay_date:
                        vs_to_pay_date[vs_s] = pay_date

                # 2) report collections
                seen_vs: set[str] = set()
                report_not_found: list[tuple[str, str]] = []   # (pay_date, vs)
                report_duplicates: list[tuple[str, str]] = []  # (pay_date, vs)

                # 3) vyhodnocení podle událostí (VS+datum platby)
                for vs, pay_date in events:
                    vs_s = str(vs).strip()
                    if not vs_s:
                        continue

                    # duplicita v rámci dávky
                    if vs_s in seen_vs:
                        report_duplicates.append((pay_date, vs_s))
                        continue
                    seen_vs.add(vs_s)

                    # nenalezeno v Excelu
                    if vs_s not in any_vs_set:
                        report_not_found.append((pay_date, vs_s))
                        continue

                    # duplicita dle Excel stavu
                    if vs_s in dup_vs_set:
                        report_duplicates.append((pay_date, vs_s))
                        continue

                    # OK = zpracovat (zpracujeme jen ty, co mají required_state)
                    # pokud VS existuje, ale není ani OK ani Ověřit, tak nic (zatím neřešíš)

                # 4) samotné zpracování Stav1 (OK)
                if ok_matches:
                    xw_cfg = load_xmlworker_config(resolve_default_config_path())
                    issue_date = date.today().strftime("%Y-%m-%d")

                    for m in ok_matches:
                        current_pay_date = vs_to_pay_date.get(
                            str(m.vs).strip(),
                            date.today().strftime("%Y-%m-%d"),
                        )

                        zfa_num = zfa_number_from_vs(m.vs)
                        if not zfa_num:
                            log_item(f"[T2] VS {m.vs} -> nelze odvodit číslo ZFA")
                            continue

                        log_ok(
                            f"[T2] VS {m.vs} -> ZFA (odvozeno): {zfa_num} -> Číslo vyjádření: {m.cislo_vyjadreni}"
                        )
                        log_info(f"[T2] VS {m.vs} -> použité datum platby: {current_pay_date}")

                        partner = _partner_from_row(m.row)
                        items = _items_for_invoice(cfg, m.row)

                        pack_id = f"CREATE_FA_T2_{m.vs}"
                        text = f"Řádná faktura – odpočet zálohy {zfa_num} (Vyj.: {m.cislo_vyjadreni})"

                        xml = build_final_invoice_xml_zero_total(
                            cfg=xw_cfg,
                            pack_id=pack_id,
                            zfa_number=zfa_num,
                            vs=str(m.vs),
                            issue_date=issue_date,
                            date_tax=current_pay_date,
                            payment_type_ids="PREVODEM",
                            partner=partner,
                            text=text,
                            items=items,
                        )

                        res = create_final_invoice_zero_total(cfg=xw_cfg, xml=xml)
                        if res.ok:
                            log_ok(f"[T2] Vystavena řádná FA: {res.invoice_number} (odpočet {zfa_num})")

                            # 1) zapsat číslo FA do Excelu
                            try:
                                update_request_field_by_cislo(
                                    cislo_vyjadreni=m.cislo_vyjadreni,
                                    field_name="fa",
                                    value=res.invoice_number,
                                )
                                log_ok(f"[T2] Excel: zapsáno FA={res.invoice_number} pro vyjádření {m.cislo_vyjadreni}")
                            except Exception as e:
                                log_error(f"[T2] ❌ Excel: zápis FA selhal: {e}")
                                raise

                            # 2) PDF export jen když checkbox "Generovat PDF faktury"
                            pdf_ok = False
                            pdf_path = None

                            if generate_invoices:
                                pdf_res = export_and_store_final_invoice_pdf(
                                    invoice_number=res.invoice_number,
                                    invoice_id=res.invoice_id,
                                    cislo_vyjadreni=str(m.cislo_vyjadreni),
                                )
                                if pdf_res.ok:
                                    pdf_ok = True
                                    pdf_path = Path(str(pdf_res.pdf_stored))
                                else:
                                    log_error(f"[T2] ❌ Export/uložení PDF selhalo: {pdf_res.error}")
                                    raise RuntimeError(str(pdf_res.error) or "Export/uložení PDF selhalo")

                            else:
                                log_info("[T2] PDF export přeskočen (generate_invoices=False).")

                            # 3) E-mail žadateli jen když checkbox + máme PDF
                            email_ok = (not send_emails)  # když se e-mail neposílá, bereme jako OK
                            if send_emails:
                                if not pdf_ok or not pdf_path:
                                    log_error("[T2] ❌ E-mail nelze odeslat – není k dispozici PDF.")
                                    raise RuntimeError("E-mail nelze odeslat – není k dispozici PDF")
                                else:
                                    try:
                                        smtp_cfg = _load_smtp_config(settings)
                                        mail_to_copy_addr = (settings.get("mail_to_copy") or "").strip()
                                        to_addr = None

                                        if not to_addr:
                                            to_addr = _s(m.row.get("zadatel_email"))

                                        if not to_addr:
                                            log_error(f"[T2] ❌ Chybí zadatel_email (Vyj.: {m.cislo_vyjadreni}) – e-mail neodeslán.")
                                            raise RuntimeError("Chybí zadatel_email – e-mail neodeslán")
                                        else:
                                            nazev_akce = (_s(m.row.get("nazev_akce")) or "").strip()
                                            subject = decode_mime_header(f"Řádná faktura {res.invoice_number} {nazev_akce}".strip())

                                            body_default = (
                                                "Dobrý den,\n\n"
                                                "zasíláme řádnou fakturu v příloze.\n"
                                                "Faktura je plně uhrazena, k úhradě je 0 Kč.\n\n"
                                                "S pozdravem\n"
                                                f"{smtp_cfg.mail_from_name or ''}".strip() + "\n"
                                            )

                                            body_txt = email.get("body") or body_default

                                            send_email(
                                                cfg=smtp_cfg,
                                                to=to_addr,
                                                cc=mail_to_copy_addr,
                                                subject=subject,
                                                body_text=body_txt,
                                                attachments=[pdf_path],
                                            )
                                            email_ok = True
                                            log_ok(f"[T2] E-mail odeslán: {to_addr}")

                                    except Exception as e:
                                        log_error(f"[T2] ❌ E-mail se nepodařilo odeslat: {e}")
                                        raise

                            # 4) Stav -> Ověřit až když je hotovo (FA ok + pdf ok + email ok pokud se posílá)
                            if pdf_ok and email_ok:
                                try:
                                    update_request_field_by_cislo(
                                        cislo_vyjadreni=m.cislo_vyjadreni,
                                        field_name="stav",
                                        value="Ověřit",
                                    )

                                    update_request_field_by_cislo(
                                        cislo_vyjadreni=m.cislo_vyjadreni,
                                        field_name="datum_trigger2",
                                        value=current_pay_date,
                                    )

                                    odeslat_dne = compute_odeslat_dne(
                                        cislo_vyjadreni=m.cislo_vyjadreni,
                                        pay_date=current_pay_date,
                                    )

                                    update_request_field_by_cislo(
                                        cislo_vyjadreni=m.cislo_vyjadreni,
                                        field_name="odeslat_dne",
                                        value=odeslat_dne,
                                    )
                                except Exception as e:
                                    log_error(f"[T2] ❌ Excel: změna stavu na 'Ověřit' selhala: {e}")
                                    raise
                            else:
                                log_info("[T2] Stav v Excelu nezměněn (čeká se na PDF/e-mail).")
                        else:
                            log_error(f"[T2] ❌ Řádná FA se nepodařila (odpočet {zfa_num}): {res.error}")
                            if res.response_utf8:
                                log_error(res.response_utf8)
                            raise RuntimeError(str(res.error) or "Řádná FA se nepodařila")

                # 5) REPORT do logu na konci
                def _sort_key(item: tuple[str, str]):
                    d, v = item
                    return (d or "9999-99-99", v)

                report_not_found.sort(key=_sort_key)
                report_duplicates.sort(key=_sort_key)

                log_info(f"[T2] Report Nenalezeno: {len(report_not_found)}")
                for d, v in report_not_found:
                    log_info(f"[T2]   {d or '—'} | {v}")

                log_info(f"[T2] Report Duplicita: {len(report_duplicates)}")
                for d, v in report_duplicates:
                    log_info(f"[T2]   {d or '—'} | {v}")

                if not ok_matches:
                    log_info("[T2] Excel: žádná shoda pro stav='Zálohová faktura odeslána'.")

                # 6) REPORT e-mailem (jen když je co poslat)
                try:
                    rep = (cfg.get("trigger2_report") or {})
                    mail_to = str(rep.get("mail_to") or "").strip()

                    if mail_to and (report_not_found or report_duplicates):
                        def _fmt(items: list[tuple[str, str]]) -> str:
                            return "\n".join([f"{d or '—'} | VS={v}" for d, v in items]) if items else "—"

                        body_text = (
                            "Nutno dohledat ručně.\n"
                            "Datum příchozí platby | VS\n\n"
                            f"Report Nenalezeno: {len(report_not_found)}\n"
                            f"{_fmt(report_not_found)}\n\n"
                            f"Report Duplicita: {len(report_duplicates)}\n"
                            f"{_fmt(report_duplicates)}\n"
                        )

                        smtp_cfg = SmtpConfig(
                            host=str(rep.get("smtp_host") or "").strip(),
                            port=int(rep.get("smtp_port") or 587),
                            user=str(rep.get("smtp_user") or "").strip() or None,
                            password=str(rep.get("smtp_pass") or "") or None,
                            tls=bool(rep.get("smtp_tls", True)),
                            ssl=bool(rep.get("smtp_ssl", False)),
                            mail_from=str(rep.get("mail_from") or rep.get("smtp_user") or "").strip(),
                            mail_from_name=str(rep.get("mail_from_name") or "").strip(),
                        )

                        send_email(
                            cfg=smtp_cfg,
                            to=mail_to,
                            subject="Nespárované, duplicitní platby!!! - Nutně spárovat ručně",
                            body_text=body_text,
                        )
                        log_ok(f"[T2] Report e-mail odeslán na {mail_to}")

                except Exception as e:
                    log_error(f"[T2] ❌ Report e-mail se nepodařilo odeslat: {e}")
                    raise

        else:
            log_info("[T2] Excel lookup přeskočen – žádné nalezené VS.")





        # ✅ Úspěšně dokončeno: checkpoint uložíme až nyní (jinak se last_uid nesmí posunout)
        save_last_uid(processed_max_uid, STATE_FILE)
        log_ok(f"[T2] Checkpoint uložen: last_uid={processed_max_uid}")

    except Exception as e:
        log_error(f"[T2] Chyba: {e}")
        raise
    finally:
        client.logout()
