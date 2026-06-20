from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Tuple
import io

import fitz  # PyMuPDF
from PIL import Image, ImageDraw, ImageFont

CM_TO_PT = 72.0 / 2.54
MM_TO_PT = 72.0 / 25.4


@dataclass(frozen=True)
class StampPlacement:
    # PDF placement (points)
    top_cm: float = 3.0
    right_cm: float = 2.0
    width_mm: float = 35.0
    # text under stamp
    text_gap_mm: float = 2.0
    font_size_pt: float = 10.0

    # Image placement (pixels)
    # Use a "virtual DPI" to convert cm/mm to px for images that have no reliable DPI.
    image_virtual_dpi: int = 300


def _fmt_date(d: date) -> str:
    return d.strftime("%d.%m.%Y")


def stamp_pdf_first_page(
    pdf_in: Path,
    pdf_out: Path,
    *,
    stamp_png: Path,
    when: date,
    placement: StampPlacement,
) -> None:
    if not pdf_in.exists():
        raise FileNotFoundError(str(pdf_in))
    if not stamp_png.exists():
        raise FileNotFoundError(str(stamp_png))

    doc = fitz.open(str(pdf_in))
    try:
        if doc.page_count < 1:
            raise ValueError(f"PDF nemá žádné stránky: {pdf_in.name}")

        page = doc[0]

        # "Visible" rect (to, co vnímáš jako stránku v vieweru)
        vrect = page.rect

        rot = page.rotation  # 0/90/180/270
        counter = (-rot) % 360   # 0/270/180/90

        # --- Stamp image size (pt) ---
        stamp_w = placement.width_mm * MM_TO_PT

        pix = fitz.Pixmap(str(stamp_png))
        ratio = (pix.height / pix.width) if pix.width else 1.0
        stamp_h = stamp_w * ratio

        top = placement.top_cm * CM_TO_PT
        right = placement.right_cm * CM_TO_PT

        # 1) Pozice počítaná v "viewer" souřadnicích (pravý horní roh)
        left_v = vrect.width - right - stamp_w
        top_v = top

        stamp_rect_v = fitz.Rect(left_v, top_v, left_v + stamp_w, top_v + stamp_h)

        # 2) Převod do interního (neotočeného) page space
        m = page.derotation_matrix
        stamp_rect = stamp_rect_v * m

        # 3) Vlož razítko
        page.insert_image(
          stamp_rect,
          filename=str(stamp_png),
          overlay=True,
          rotate=rot,     
        )

        # --- Datum pod razítkem (taky nejdřív ve viewer souřadnicích) ---
        date_str = _fmt_date(when)

        gap = placement.text_gap_mm * MM_TO_PT
        text_h = placement.font_size_pt * 1.8

        text_rect_v = fitz.Rect(
            stamp_rect_v.x0,
            stamp_rect_v.y1 + gap,
            stamp_rect_v.x1,
            stamp_rect_v.y1 + gap + text_h,
        )

        text_rect = text_rect_v * m

        page.insert_textbox(
          text_rect,
          date_str,
          fontname="Helvetica-Bold",
          fontsize=placement.font_size_pt,
          align=fitz.TEXT_ALIGN_CENTER,
          overlay=True,
          rotate=rot,  
       )

        doc.save(str(pdf_out))
    finally:
        doc.close()




def _mm_to_px(mm: float, dpi: float) -> int:
    return int(round(mm / 25.4 * dpi))

def stamp_image_inplace(src: Path, dst: Path, *, stamp_png: Path, when, placement: StampPlacement) -> None:
    img = Image.open(src).convert("RGBA")
    stamp = Image.open(stamp_png).convert("RGBA")

    # 1) DPI pro obrázek: z metadat, jinak fallback (ale níž, ať to nebobtná)
    dpi = 96.0
    try:
        dpi_info = img.info.get("dpi")
        if dpi_info and dpi_info[0]:
            dpi = float(dpi_info[0])
    except Exception:
        pass

    # 2) cílová šířka razítka v px z mm→px
    target_w_px = _mm_to_px(placement.width_mm, dpi)

    # 3) CLAMP: na fotkách to nesmí být obří
    max_w_px = int(img.width * 0.6)  # x % šířky obrázku
    if target_w_px > max_w_px:
        target_w_px = max_w_px

    # resize stamp při zachování poměru
    ratio = target_w_px / stamp.width
    target_h_px = int(round(stamp.height * ratio))
    stamp_rs = stamp.resize((target_w_px, target_h_px), Image.LANCZOS)

    # 4) Pozice razítka (vpravo nahoře) – stejné jako v PDF, jen v px
    right_px = _mm_to_px(placement.right_cm * 10.0, dpi)  # cm -> mm -> px
    top_px = _mm_to_px(placement.top_cm * 10.0, dpi)

    x0 = img.width - right_px - stamp_rs.width
    y0 = top_px

    # bezpečnost: když by to lezlo mimo
    x0 = max(0, x0)
    y0 = max(0, y0)

    # 5) vložení razítka
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    overlay.alpha_composite(stamp_rs, (x0, y0))

    # 6) datum pod razítkem – centrované, tučné
    date_str = when.strftime("%-d.%-m.%Y")  # na Linuxu; jinak "%d.%m.%Y"
    gap_px = _mm_to_px(placement.text_gap_mm, dpi)

    # Bold font (DejaVuSans-Bold na RPi obvykle existuje)

    font_size_px = max(10, int(round(placement.font_size_pt * dpi / 72.0)))
    font = _load_bold_font(font_size_px)

    draw = ImageDraw.Draw(overlay)
    bbox = draw.textbbox((0, 0), date_str, font=font)
    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]

    x_text = x0 + (stamp_rs.width - text_w) // 2
    y_text = y0 + stamp_rs.height + gap_px

    # když by text lezl mimo obrázek dolů, posuň ho nahoru pod razítko/na razítko
    if y_text + text_h > img.height:
        y_text = max(0, img.height - text_h - 2)

    draw.text((x_text, y_text), date_str, font=font, fill=(0, 0, 0, 255))

    out = Image.alpha_composite(img, overlay).convert("RGB")
    out.save(dst)


DEJAVU_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

def _load_bold_font(font_size_px: int):
    font_size_px = int(font_size_px) if font_size_px else 12
    try:
        with open(DEJAVU_BOLD, "rb") as f:
            buf = io.BytesIO(f.read())
        return ImageFont.truetype(buf, font_size_px)
    except Exception:
        return ImageFont.load_default()
