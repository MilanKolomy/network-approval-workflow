from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict
from datetime import date

from jinja2 import Environment, FileSystemLoader, select_autoescape
from weasyprint import HTML

from libs.config_utils import BASE_DIR, load_config
from libs.excel_export import load_excel_row_by_cislo


def _s(v: Any) -> str:
    return str(v or "").strip()


@dataclass(frozen=True)
class PdfRenderResult:
    cislo_vyjadreni: str
    template_name: str
    output_path: Path
    cj: str


def build_template_context(row: Dict[str, Any], template_name: str, *, cfg: dict) -> Dict[str, Any]:
    t3 = cfg.get("trigger3", {})

    ctx = {k: (v if v is not None else "") for k, v in row.items()}

    ctx["datum"] = date.today().strftime("%-d.%-m.%Y")  # %-d strips leading zeros (Linux only)

    templates_map = t3.get("templates", {}) or {}
    vyrizuje_map = t3.get("template_vyrizuje", {}) or {}

    file_to_type = {v: k for k, v in templates_map.items() if v}  # reverse: file -> type key

    template_type = file_to_type.get(template_name, None)
    ctx["vyrizuje"] = vyrizuje_map.get(template_type, "")

    if not str(ctx.get("stavebnik_jmeno") or "").strip():
        ctx["stavebnik_jmeno"] = str(ctx.get("zadatel_jmeno") or "").strip()

    cislo = str(ctx.get("cislo_vyjadreni") or "").strip()
    yyyy = date.today().strftime("%Y")

    vyrizuje = str(ctx.get("vyrizuje") or "").strip()

    if vyrizuje:
       parts = [p for p in vyrizuje.split() if p]
       initials = "".join(p[0] for p in parts[:2])  # vezmeme max první 2 slova
       suffix = initials.upper()
    else:
       suffix = "KM"  # nebo můžeš dát fallback např. "XX"

    if cislo:
        ctx["cislo_jednaci"] = f"{cislo}/{yyyy}{suffix}"
    else:
        ctx["cislo_jednaci"] = f"/{yyyy}{suffix}"

    logo_path = (Path(BASE_DIR) / "trigger3" / "assets" / "images" / "logo-firma.png").resolve()
    ctx["logo_src"] = logo_path.as_uri()

    return ctx


def pick_template_for_kolize(kolize: str, *, cfg: dict) -> str:
   
    kolize_norm = (kolize or "").strip().lower()

    t3 = cfg.get("trigger3") or {}
    templates = t3.get("templates") or {}

    if not templates:
        raise RuntimeError("V config.yml chybí sekce trigger3.templates")

    # projdi všechny definované položky v configu
    for key, template_name in templates.items():
        if kolize_norm == (key or "").strip().lower():
            return template_name

    # Pokud nic neodpovídá → chyba (žádné fallbacky natvrdo)
    allowed = ", ".join(templates.keys())
    raise RuntimeError(
        f"Pro hodnotu DOJDE/NEDOJDE ke styku='{kolize}' není definována šablona. "
        f"Povolené hodnoty: {allowed}"
    )


def render_pdf_bytes_from_template(template_name: str, context: Dict[str, Any]) -> bytes:
    """
    Vyrenderuje PDF (bytes) z HTML šablony v trigger3/assets/templates pomocí WeasyPrint.
    """
    template_dir = Path(BASE_DIR) / "trigger3" / "assets" / "templates"
    env = Environment(
        loader=FileSystemLoader(str(template_dir)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    tpl = env.get_template(template_name)

    # Kontext a drobné helpery do šablony
    safe_ctx = {k: (v if v is not None else "") for k, v in context.items()}
    html_str = tpl.render(**safe_ctx)

    return HTML(string=html_str, base_url=str(template_dir)).write_pdf()


def generate_pdf_to_storage_folder(cislo_vyjadreni: str) -> PdfRenderResult:
    """
    Načte řádek z Excelu dle cisla_vyjadreni, vybere šablonu dle 'kolize',
    vygeneruje PDF a uloží ho do složky vyjádření:
      {storage.base_path}/{cislo}/Vyjadreni.pdf
    """
    cfg = load_config()
    row = load_excel_row_by_cislo(cislo_vyjadreni)

    cislo = _s(row.get("cislo_vyjadreni"))
    if not cislo:
        raise RuntimeError("Řádek neobsahuje cislo_vyjadreni (prázdné).")

    kolize = _s(row.get("kolize"))
    template_name = pick_template_for_kolize(kolize, cfg=cfg)

    storage_base = Path(BASE_DIR) / _s(((cfg.get("storage") or {}).get("base_path") or "data/storage"))
    folder = storage_base / cislo
    folder.mkdir(parents=True, exist_ok=True)

    ctx = build_template_context(row, template_name, cfg=cfg)
    pdf_bytes = render_pdf_bytes_from_template(template_name, ctx)

    cj = ctx["cislo_jednaci"]

    trigger3_cfg = cfg.get("trigger3") or {}
    doc_name = (trigger3_cfg.get("name_of_doc") or "Vyjadreni.pdf").strip()

    if not doc_name.lower().endswith(".pdf"):
        doc_name += ".pdf"

    out_path = folder / doc_name
    out_path.write_bytes(pdf_bytes)

    return PdfRenderResult(
        cislo_vyjadreni=cislo,
        template_name=template_name,
        output_path=out_path,
        cj = cj
    )


def generate_test_pdf_and_html(
    cislo_vyjadreni: str,
    *,
    out_dir: Path | None = None,
) -> tuple[Path, Path]:
    """
    TEST režim:
    - vygeneruje HTML + PDF
    - uloží je do adresáře testovacího skriptu (nebo do out_dir)
    """
    cfg = load_config()
    row = load_excel_row_by_cislo(cislo_vyjadreni)

    cislo = _s(row.get("cislo_vyjadreni"))
    if not cislo:
        raise RuntimeError("Řádek neobsahuje cislo_vyjadreni.")

    kolize = _s(row.get("kolize"))

    template_name = pick_template_for_kolize(kolize, cfg=cfg)

    if out_dir is None:
        out_dir = Path.cwd()

    out_dir.mkdir(parents=True, exist_ok=True)

    # Kontext pro šablonu
    context = build_template_context(row, cfg=cfg)

    template_dir = Path(BASE_DIR) / "trigger3" / "assets" / "templates"

    env = Environment(
        loader=FileSystemLoader(str(template_dir)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    tpl = env.get_template(template_name)

    html_str = tpl.render(**context)

    pdf_path = out_dir / f"Vyjadreni.pdf"

    HTML(
        string=html_str,
        base_url=str(template_dir),
    ).write_pdf(pdf_path)

    return pdf_path

