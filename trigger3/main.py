from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from fnmatch import fnmatch
from pathlib import Path
from typing import Callable, List
from tempfile import TemporaryDirectory
import traceback

from libs.config_utils import BASE_DIR, load_config
from libs.main_utils import str_replace_zadost_o
from libs.prepare import run_preflight
from libs.mail_sender import send_email, load_smtp_config
from libs.excel_export import update_request_field_by_cislo

from trigger3.excel_lookup import iter_rows_matching_trigger3
from trigger3.pdf_from_html import generate_pdf_to_storage_folder
from trigger3.stamp import StampPlacement, stamp_pdf_first_page, stamp_image_inplace


def _s(v) -> str:
    return str(v or "").strip()


@dataclass(frozen=True)
class Trigger3Config:
    allowed_states: List[str]
    allowed_kolize: List[str]
    attachment_exts: List[str]
    exclude_patterns: List[str]
    stamp_png: Path
    placement: StampPlacement
    email_subject: str
    email_body: str



def _load_trigger3_cfg(cfg: dict) -> Trigger3Config:
    t3 = cfg.get("trigger3") or {}

    allowed_states = t3.get("allowed_states") or ["Ověřeno"]
    allowed_kolize = t3.get("allowed_kolize") or ["Kolizní", "Kolizní poslat bez Mapy"]

    exclude_patterns = list(t3.get("exclude_patterns") or ["Y4513*.pdf", "FA_Z*.pdf", "FA_2*.pdf"])
    attachment_exts = [str(e).lower().lstrip(".") for e in (t3.get("attachment_exts") or ["jpg", "jpeg", "png", "pdf"])]

    stamp_cfg = t3.get("stamp") or {}

    stamp_png = Path(BASE_DIR) / _s(
        stamp_cfg.get("png") or "trigger3/assets/images/razitko.png"
    )

    place = stamp_cfg.get("placement") or {}

    placement = StampPlacement(
        top_cm=float(place.get("top_cm", 3.0)),
        right_cm=float(place.get("right_cm", 2.0)),
        width_mm=float(place.get("width_mm", 35.0)),
        text_gap_mm=float(place.get("text_gap_mm", 2.0)),
        font_size_pt=float(place.get("font_size_pt", 10.0)),
        image_virtual_dpi=int(place.get("image_virtual_dpi", 300)),
    )

    email_cfg = t3.get("email") or {}

    email_subject = _s(email_cfg.get("subject") or "Vyjádření {cislo_vyjadreni}")
    email_body = (email_cfg.get("body") or "").rstrip()

    if not email_body:
        email_body = (
            "Vážení,\n\n"
            "v příloze Vám zasíláme vyjádření a oražené přílohy.\n\n"
            "S pozdravem,\n"
            "Firma Europe, SE"
        )

    return Trigger3Config(
        allowed_states=list(allowed_states),
        allowed_kolize=list(allowed_kolize),
        attachment_exts=attachment_exts,
        exclude_patterns=exclude_patterns,
        stamp_png=stamp_png,
        placement=placement,
        email_subject=email_subject,
        email_body=email_body,
    )


def _list_attachments(folder: Path, *, exts: list[str], exclude_patterns: list[str]) -> list[Path]:
    """
    Vrátí seznam příloh k orazítkování ve složce vyjádření.
    - bere jen přípony v exts
    - vyřadí podle exclude_patterns (fnmatch)
    - vyřadí už oražené soubory "*-stamp.*" (abychom je nerazítkovali znovu)
    - vyřadí Vyjádření_*.pdf (kdyby se v exts potkalo)
    """
    if not folder.exists():
        return []

    out: list[Path] = []
    for p in sorted(folder.iterdir()):
        if not p.is_file():
            continue

        name = p.name

        # už oražené nebrat
        if "-stamp." in name.lower():
            continue

        # vyjádření nebrat jako přílohu
        if name.lower().startswith("vyjadreni_") and p.suffix.lower() == ".pdf":
            continue

        suf = p.suffix.lower().lstrip(".")
        if suf not in exts:
            continue

        if any(fnmatch(name, pat) for pat in exclude_patterns):
            continue

        out.append(p)

    return out

def main(
    *,
    send_emails: bool = True,
    log_info: Callable[[str], None] = print,
    log_item: Callable[[str], None] = print,
    log_ok: Callable[[str], None] = print,
    log_error: Callable[[str], None] = print,
) -> None:

    cfg = load_config()
    settings = (cfg.get("settings") or {})
    t3 = _load_trigger3_cfg(cfg)

    storage_base = Path(BASE_DIR) / _s(((cfg.get("storage") or {}).get("base_path") or "data/storage"))

    # Preflight kontroly (v produkci defaultně zapnuto)
    if settings.get("preflight_checks", True):
        report = run_preflight(
            cfg,
            strict=settings.get("preflight_strict", True),
            log_info=log_info,
            log_error=log_error,
        )

    if not report.ok:
        for p in report.problems:
            log_error(f"[PREFLIGHT] ❌ {p}")

        raise RuntimeError("Preflight selhal – aplikace bude ukončena.")

    log_info("[T3] Start batch nad Excelem (stav = Ověřit + DOJDE/NEDOJDE ke styku + Odeslat dne <= dnes).")

    rows = iter_rows_matching_trigger3(
        allowed_states=t3.allowed_states,
        allowed_kolize_values=t3.allowed_kolize,
    )
    if not rows:
        log_info("[T3] Nic ke zpracování.")
        return

    smtp_cfg = load_smtp_config(cfg.get("settings") or {})

    processed = 0
    ok = 0
    fail = 0

    when = date.today()

    for r in rows:
        processed += 1
        row = r.values

        cislo = _s(row.get("cislo_vyjadreni"))
        duvod = str_replace_zadost_o(_s(row.get("duvod")))
        kolize = _s(row.get("kolize"))
        to_addr = _s(row.get("zadatel_email"))
        nazev_akce = _s(row.get("nazev_akce"))

        log_item(f"[T3] Vyjádření č.: {cislo} | '{kolize}' | email='{to_addr}'")

        if not cislo:
            fail += 1
            log_error("[T3] Chybí cislo_vyjadreni – přeskočeno.")
            continue

        if not to_addr:
            fail += 1
            log_error(f"[T3] Chybí zadatel_email (Vyj.: {cislo}) – přeskočeno.")
            continue

        try:
            folder = storage_base / cislo
            folder.mkdir(parents=True, exist_ok=True)

            # 1) PDF vyjádření -> vygenerovat + uložit TRVALE do storage
            res = generate_pdf_to_storage_folder(cislo)
            vyj_path = Path(res.output_path)
            log_ok(f"[T3] Vyjádření uloženo: {vyj_path}")

            # 2) Přílohy k razítkování
            attachments = _list_attachments(
                folder,
                exts=t3.attachment_exts,
                exclude_patterns=t3.exclude_patterns,
            )

            # 3) Razítkování do TEMP (neukládat do storage)
            stamped_paths: list[Path] = []
            with TemporaryDirectory(prefix=f"trigger3_{cislo}_") as tmpdir:
                tmp = Path(tmpdir)

                for p in attachments:
                    outp = tmp / p.name  # oražená kopie jen do temp

                    suf = p.suffix.lower()
                    if suf == ".pdf":
                        try:
                            stamp_pdf_first_page(
                                p,
                                outp,
                                stamp_png=t3.stamp_png,
                                when=when,
                                placement=t3.placement,
                            )
                        except Exception as e:
                            log_error(f"[T3] stamp_pdf_first_page FAIL ({p.name}): {e}")
                            log_error(traceback.format_exc())
                            raise
                    else:
                        try:
                            stamp_image_inplace(
                                p,
                                outp,
                                stamp_png=t3.stamp_png,
                                when=when,
                                placement=t3.placement,
                            )
                        except Exception as e:
                            log_error(f"[T3] stamp_image_inplace FAIL ({p.name}): {e}")
                            log_error(traceback.format_exc())
                            raise

                    stamped_paths.append(outp)
                    log_ok(f"[T3] Oraženo: {p.name}")

                # 4) E-mail (Vyjádření PDF + oražené kopie)
                subject = t3.email_subject.format(duvod=duvod, nazev_akce=nazev_akce).strip()
                subject = subject.capitalize()
                body = t3.email_body.format(duvod=duvod.lower(), nazev_akce=nazev_akce).strip() + "\n"

                if send_emails:
                    send_email(
                        cfg=smtp_cfg,
                        to=to_addr,
                        cc=_s((cfg.get("settings") or {}).get("mail_to_copy") or ""),
                        subject=subject,
                        body_text=body,
                        attachments=[vyj_path, *stamped_paths],
                    )
                    log_ok(f"[T3] E-mail odeslán: {to_addr} (Vyj.: {cislo})")
                else:
                    log_info(f"[T3] (TEST) send_emails=False – e-mail neodeslán (Vyj.: {cislo}).")

                # 5) Excel update – pouze po úspěchu výše (e-mail + razítka)
                update_request_field_by_cislo(cislo, "datum_trigger3", when.strftime("%d.%m.%Y"))
                update_request_field_by_cislo(cislo, "stav", "Vyjádření odesláno")
                update_request_field_by_cislo(cislo, "cj", res.cj)

            ok += 1
            log_info(f"[T3] Hotovo pro Vyj.: {cislo} (oraženo příloh: {len(stamped_paths)})")

        except Exception as e:
            fail += 1
            log_error(f"[T3] Chyba pro Vyj.: {cislo}: {e}")
            # stav necháváme beze změny

    log_info(f"[T3] Hotovo. Zpracováno: {processed}, OK: {ok}, CHYBA: {fail}")

