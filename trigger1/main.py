# main.py
"""main.py – entrypoint / řídící logika zpracování schránky.

- načte config
- stáhne nové e-maily přes MailClient
- zpracuje dle pravidel (pdf-parser / text-parser)
- zapíše do Excelu
- založí složku a zkopíruje soubory
- uloží last_uid
"""

from __future__ import annotations

from libs.config_utils import load_config, BASE_DIR
from libs.prepare import run_preflight
from libs.excel_export import export_request_data, ExcelFileLockedError, update_request_field_by_cislo
from libs.invoice_workflow import run_invoice_flow
from libs.mail_sender import send_email, load_smtp_config
from libs.pohoda_utils import invoice_number_to_vs
from libs.main_utils import (
    str_replace_zadost_o, 
    _apply_price_from_config, 
    _after_excel_create_folder_and_copy, 
    _build_invoice_data_from_request,
)
from libs.mail_client import (
    MailClient,
    ImapSettings,
    parse_email_date,
    decode_mime_header,
    get_text_body,
    find_matching_rule,
    load_last_uid,
    save_last_uid,
)

from trigger1.pdf_handler import handle_pdf_email, PdfDownloadError
from trigger1.handler_context import set_handler_context
from trigger1.trigger1_report import send_trigger1_report_prodlouzeni_not_found
from trigger1.text_handler import (
    handle_text_email,
    EmailNotEligibleError,
    ProdlouzeniNotFoundInExcelError,
)


def main(
    generate_invoices: bool = True,
    send_emails: bool = True,
    log_info=print,
    log_item=print,
    log_ok=print,
    log_error=print,
):
    config = load_config()
    settings = config.get("settings", {}) or {}
    email = config.get("email", {}) or {}
    rules = config.get("email_rules", []) or []

    # --- PREFLIGHT ---
    if settings.get("preflight_checks", True):
        report = run_preflight(
            config,
            strict=settings.get("preflight_strict", True),
            log_info=log_info,
            log_error=log_error,
        )

        if not report.ok:
            for p in report.problems:
                log_error(f"[PREFLIGHT] ❌ {p}")
            raise RuntimeError("Preflight selhal – aplikace bude ukončena.")

    imap_host = settings.get("imap_host")
    imap_user = settings.get("imap_user")
    imap_pass = settings.get("imap_pass")
    imap_folder = settings.get("imap_folder", "INBOX")
    max_messages = settings.get("max_messages", 50)

    state_file_name = settings.get("state_file")
    state_file = BASE_DIR / state_file_name

    if not imap_host or not imap_user or not imap_pass:
        raise ValueError("V configu musí být settings.imap_host, imap_user a imap_pass.")

    last_uid = load_last_uid(state_file)
    log_info(f"Načteno last_uid: {last_uid}")

    log_info(f"Připojuji se na {imap_host} jako {imap_user}...")
    client = MailClient(
        ImapSettings(
            host=imap_host,
            user=imap_user,
            password=imap_pass,
            folder=imap_folder,
        )
    )
    client.connect()

    try:
        all_uids = client.list_all_uids()
        new_uids = sorted(uid for uid in all_uids if uid > last_uid)

        log_info(f"Nové UIDs (> last_uid): {new_uids}")

        if not new_uids:
            log_info(f"Žádné nové zprávy (vyšší UID než {last_uid}).")
            return

        processed_max_uid = last_uid

        for uid in new_uids[:max_messages]:
            try:
                msg = client.fetch_message(uid)
                email_dt = parse_email_date(msg)
                set_handler_context(msg=msg, uid=uid, config=config, email_date=email_dt)
            except Exception as e:
                log_error(f"Chyba při FETCH UID {uid}: {e}")
                processed_max_uid = max(processed_max_uid, uid)
                continue

            subject = decode_mime_header(msg.get("Subject"))
            from_ = decode_mime_header(msg.get("From"))
            body = get_text_body(msg)
            
            matched_rule = find_matching_rule(rules, from_, subject, active_triggers={1})

            handler_name = matched_rule.get("handler") if matched_rule else None

            if matched_rule is None:
                log_info(f"UID {uid}: žádné pravidlo e-mailu neodpovídá – přeskočeno.")
                processed_max_uid = max(processed_max_uid, uid)
                continue

            request_data = None
            extracted_dir = None

            # =========================
            # HANDLERY
            # =========================

            if handler_name == "pdf-parser":
                try:
                    request_data, extracted_dir = handle_pdf_email(body)
                except PdfDownloadError as e:
                    log_error(f"UID {uid}: PDF parser: {e}")
                    processed_max_uid = max(processed_max_uid, uid)
                    continue

            elif handler_name == "text-parser":
                try:
                    request_data, extracted_dir = handle_text_email(body)

                except ProdlouzeniNotFoundInExcelError as e:
                    try:
                        send_trigger1_report_prodlouzeni_not_found(
                            config=config,
                            msg=msg,
                            cislo_vyjadreni=e.cislo_vyjadreni,
                            cislo_jednaci=e.cislo_jednaci,
                            original_subject=subject,
                            original_from=from_,
                            email_date=e.email_date,
                        )
                    except Exception as report_err:
                        log_error(
                            f"UID {uid}: Prodloužení č.v. {e.cislo_vyjadreni} "
                            f"nenalezeno v Excelu, ale report se nepodařilo odeslat: {report_err}"
                        )
                        raise

                    log_info(
                        f"UID {uid}: Prodloužení č.v. {e.cislo_vyjadreni} "
                        f"nenalezeno v Excelu – přeposláno na trigger1_report.mail_to."
                    )
                    processed_max_uid = max(processed_max_uid, uid)
                    continue

                except EmailNotEligibleError as e:
                    log_info(f"UID {uid}: Text parser – e-mail nevyhovuje: {e} – přeskočeno.")
                    processed_max_uid = max(processed_max_uid, uid)
                    continue

                except Exception as e:
                    log_error(f"UID {uid}: Text parser – neočekávaná chyba: {e}")
                    processed_max_uid = max(processed_max_uid, uid)
                    continue

            else:
                log_info(
                    f"UID {uid}: handler '{handler_name}' není podporovaný – přeskočeno."
                )
                processed_max_uid = max(processed_max_uid, uid)
                continue

            # =========================
            # ZPRACOVÁNÍ (jen pokud máme request_data)
            # =========================

            if request_data:
                
                _apply_price_from_config(request_data, config, log_info=log_info)

                try:
                    export_request_data(request_data)

                    _after_excel_create_folder_and_copy(
                        request_data,
                        extracted_dir,
                        log_info=log_info,
                        log_error=log_error,
                    )

                    # =========================
                    # FAKTURACE
                    # =========================

                    if generate_invoices:
                        try:
                            cislo = request_data.get("cislo_vyjadreni")
                            if not cislo:
                                raise ValueError(
                                    "Chybí cislo_vyjadreni – nelze generovat fakturu/PDF."
                                )

                            invoice_data = _build_invoice_data_from_request(
                                request_data
                            )

                            res = run_invoice_flow(
                                data=invoice_data,
                                cislo_vyjadreni=str(cislo).strip(),
                                generate_invoices=True,
                                send_emails=False,
                            )

                            if not res.ok:
                                log_error(f"[INVOICE] Chyba: {res.error}")
                            else:
                                log_ok(f"[INVOICE] OK FA={res.invoice_number}")
                                log_ok(
                                    f"[INVOICE] PDF uložené: {res.pdf_stored_path}"
                                )

                                update_request_field_by_cislo(
                                    cislo,
                                    "vs",
                                    invoice_number_to_vs(res.invoice_number),
                                )

                            # =========================
                            # EMAIL
                            # =========================

                            if send_emails and res.ok:
                                try:
                                    smtp_cfg = load_smtp_config(settings)
                                    to_addr = (request_data.get("zadatel_email") or "").strip()
                                    mail_to_copy_addr = (settings.get("mail_to_copy") or "").strip()
                                    nazev_akce = (request_data.get("nazev_akce") or "").strip()
                                    subject = (f"Zálohová faktura {res.invoice_number} {nazev_akce}")

                                    duvod = (request_data.get("duvod") or "vyjádření").strip()
                                    duvod = str_replace_zadost_o(duvod.lower())

                                    body_template = email.get("body") or ""
                                    body = body_template.format(
                                        typ_zadosti=duvod
                                    )

                                    send_email(
                                        cfg=smtp_cfg,
                                        to=to_addr,
                                        cc=mail_to_copy_addr,
                                        subject=subject,
                                        body_text=body,
                                        attachments=[res.pdf_stored_path],
                                    )

                                    log_ok(f"[EMAIL] Odesláno na: {to_addr}")

                                    update_request_field_by_cislo(
                                        cislo,
                                        "stav",
                                        "Zálohová faktura odeslána",
                                    )

                                except Exception as e:
                                    log_error(
                                        f"[EMAIL] Chyba při odeslání: {e}"
                                    )
                                    raise

                        except Exception as e:
                            log_error(
                                f"[INVOICE] Neočekávaná chyba: {e}"
                            )
                            raise

                    zn = (request_data.get("zadatel_nazev") or "").strip()
                    zi = (request_data.get("zadatel_ico") or "").strip()
                    ze = (request_data.get("zadatel_email") or "").strip()
                    cv = request_data.get("cislo_vyjadreni") or 0

                    if not zn and not zi and not ze:
                        log_item(
                            f"UID {uid}: zapsáno do Excelu (bez údajů o žadateli)"
                        )
                    else:
                        log_item(
                            f"EXCEL Č.V.: {cv} | {zn} | IČO: {zi} | {ze} | e-mail UID: {uid}"
                        )

                except ExcelFileLockedError as e:
                    log_error(f"[EXCEL] {e}")
                    raise

                except Exception as e:
                    log_error(
                        f"[EXCEL] Neočekávaná chyba při zápisu do XLSX: {e}"
                    )
                    raise
            
            new_processed = max(processed_max_uid, uid)
            if new_processed != processed_max_uid:
               processed_max_uid = new_processed
               save_last_uid(processed_max_uid, state_file)

        if processed_max_uid > last_uid:
            save_last_uid(processed_max_uid, state_file)

    finally:
        client.logout()



if __name__ == "__main__":
    main()
