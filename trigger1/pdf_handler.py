import re
import html
import zipfile
from pathlib import Path
import shutil
import requests
import pdfplumber

from libs.models import RequestData
from libs.parser_pdf import parse_pdf
from libs.numbering import get_next_cislo_vyjadreni

from trigger1.handler_context import get_handler_context


UTILITYREPORT_BASE = "https://utilityreport.eu/"
BASE_DIR = Path(__file__).resolve().parent

ZIP_URL_RE = re.compile(
    r"https?://utilityreport\.eu/collect/GetZipForSubjectTI\?id=[A-Za-z0-9%]+",
    re.IGNORECASE
)

TARGET_PDF_PHRASES = [
    "Žadatel",
]


class PdfDownloadError(Exception):
    pass

def extract_zip_url(body: str) -> str | None:
    if not body:
        return None

    # když je v body HTML, bývá tam &amp; apod.
    text = html.unescape(body)

    # 1) nejdřív zkus najít čistou URL přímo v textu
    m = ZIP_URL_RE.search(text)
    if m:
        return m.group(0)

    # 2) fallback: pokud je to v href="..."
    # vytáhneme obsah href a z něj znovu vytáhneme cílovou URL
    hrefs = re.findall(r'href=["\']([^"\']+)["\']', text, flags=re.IGNORECASE)
    for h in hrefs:
        hm = ZIP_URL_RE.search(h)
        if hm:
            return hm.group(0)

    return None


def find_utilityreport_link(body: str) -> str | None:
    """
    Najde první odkaz začínající na https://utilityreport.eu/
    v textu těla e-mailu.
    Umí poskládat URL i pokud je zalomená na více řádků.
    """
    if not body:
        return None

    lines = body.splitlines()

    for i, line in enumerate(lines):
        if UTILITYREPORT_BASE in line:
            # začátek URL v aktuálním řádku
            start = line.index(UTILITYREPORT_BASE)
            url = line[start:].strip()

            # přilepíme pokračující řádky, pokud vypadají jako „ocásek“ URL
            j = i + 1
            while j < len(lines):
                cont = lines[j].strip()
                if not cont:
                    break  # prázdný řádek = konec URL

                # když je v pokračování mezera, už to asi není část URL
                if " " in cont or "\t" in cont:
                    break

                # povolíme jen znaky, které typicky v URL parametrech jsou
                if not re.match(r"^[A-Za-z0-9%&=\?_./\-]+$", cont):
                    break

                url += cont
                j += 1

            # osekáme případnou tečku/závorku na konci
            url = url.rstrip(".,)>")

            return url

    return None


def clear_download_dir(download_dir: Path) -> None:
    """
    Vymaže obsah složky download_dir (soubory + podadresáře),
    ale samotnou složku nechá existovat.
    """
    if not download_dir.exists():
        download_dir.mkdir(parents=True, exist_ok=True)
        return

    for item in download_dir.iterdir():
        try:
            if item.is_file() or item.is_symlink():
                item.unlink()
            elif item.is_dir():
                shutil.rmtree(item)
        except Exception as e:
            print(f"Varování: Nepodařilo se smazat {item}: {e}")




def is_target_pdf(pdf_path: Path) -> bool:
    """
    Na základě textu z první stránky rozhodne, zda jde o "naši" žádost
    z Mawis/UtilityReportu.
    """
    try:
        with pdfplumber.open(pdf_path) as pdf:
            if not pdf.pages:
                return False
            first_page = pdf.pages[0]
            text = first_page.extract_text() or ""
    except Exception:
        return False

    text_norm = text.replace("\n", " ")
    matches = 0
    for phrase in TARGET_PDF_PHRASES:
        if phrase in text_norm:
            matches += 1

    # když se trefí aspoň 2 signatury, bereme to jako "naše" PDF
    return matches >= 1


def download_zip(url: str, target_dir: Path) -> Path:
    """
    Stáhne ZIP z dané URL a uloží ho do target_dir.
    Vrací cestu k ZIP souboru.
    """
    try:
        resp = requests.get(url, timeout=30)
        resp.raise_for_status()
    except Exception as e:
        raise PdfDownloadError(f"Chyba při stahování ZIP z {url}: {e}") from e

    # název souboru – nějaký rozumný základ z URL
    # např. GetZipForSubjectTI?id=.... -> GetZipForSubjectTI.zip
    name_part = url.split("/")[-1].split("?")[0] or "download"
    zip_path = target_dir / f"{name_part}.zip"

    zip_path.write_bytes(resp.content)
    return zip_path


def extract_target_pdf_from_zip(zip_path: Path, target_dir: Path) -> Path:
    """
    Z daného ZIP souboru najde "naše" PDF podle obsahu (signatury na 1. straně),
    extrahuje ho do target_dir a vrátí cestu k PDF.

    Pokud žádné odpovídající PDF nenajde, vyhodí PdfDownloadError.
    """
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            members = zf.namelist()
            pdf_members = [m for m in members if m.lower().endswith(".pdf")]

            if not pdf_members:
                raise PdfDownloadError(f"V ZIPu {zip_path} nebyl nalezen žádný PDF soubor.")

            candidate_paths: list[Path] = []

            # nejdřív všechna PDF uložíme (flattenneme názvy) a sbíráme cesty
            for member in pdf_members:
                member_name = Path(member).name  # zahodíme adresářovou strukturu
                out_path = target_dir / member_name

                with zf.open(member) as src, open(out_path, "wb") as dst:
                    dst.write(src.read())

                candidate_paths.append(out_path)

            for pdf_path in candidate_paths:
                if is_target_pdf(pdf_path):
                    return pdf_path

            raise PdfDownloadError(
                f"V ZIPu {zip_path} nebylo nalezeno cílové PDF dle obsahu "
                f"(zkontroluj TARGET_PDF_PHRASES)."
            )

    except zipfile.BadZipFile as e:
        raise PdfDownloadError(f"Soubor {zip_path} není platný ZIP: {e}") from e



def process_pdf_email(body: str, download_dir: Path) -> Path:
    """
    Hlavní funkce handleru:
    - najde URL z utilityreport.eu v těle e-mailu
    - stáhne z ní ZIP
    - v ZIPu najde "naše" PDF podle obsahu
    - vrátí cestu k PDF souboru
    """
    url = extract_zip_url(body)  # <-- místo find_utilityreport_link
    if not url:
        raise PdfDownloadError("V těle e-mailu nebyl nalezen žádný odkaz na utilityreport.eu (GetZipForSubjectTI).")

    # pro jistotu – kdyby se někde ještě objevilo zakončení z HTML
    url = url.strip().rstrip('">)\\]')

    zip_path = download_zip(url, download_dir)
    pdf_path = extract_target_pdf_from_zip(zip_path, download_dir)
    return pdf_path


def build_request_data_from_pdf(pdf_path: Path) -> RequestData:
    """
    Vezme PDF, rozparsuje ho přes parser_pdf.parse_pdf()
    a vrátí RequestData pro export.
    """
    raw = parse_pdf(pdf_path)  # dict z parser_pdf

    data: RequestData = {
        "evid_cislo_zadosti": raw.get("evid_cislo_zadosti"),
        "evid_cislo_subjektu": raw.get("evid_cislo_subjektu"),
        "zadatel_nazev": raw.get("zadatel_nazev"),
        "zadatel_jmeno": raw.get("zadatel_jmeno"),
        "zadatel_adresa": raw.get("zadatel_adresa"),
        "zadatel_ico": raw.get("zadatel_ico"),
        "zadatel_email": raw.get("zadatel_email"),
        "duvod": raw.get("duvod"),
        "nazev_akce": raw.get("nazev_akce"),
        "stavebnik_jmeno": raw.get("stavebnik_jmeno"),
        "stavebnik_adresa": raw.get("stavebnik_adresa"),
        "katastralni_uzemi": raw.get("katastralni_uzemi"),
        "handler_typ": "e-Utility", 
    }

    return data

def handle_pdf_email(body: str):
    ctx = get_handler_context()
    download_dir = ctx.downloads_dir

    clear_download_dir(download_dir)

    pdf_path = process_pdf_email(body, download_dir)
    print(f"PDF handler: cílové PDF je: {pdf_path}")

    data = build_request_data_from_pdf(pdf_path)
    data["datum_prijeti"] = ctx.email_date.strftime("%d.%m.%Y")
    data["cislo_vyjadreni"] = int(get_next_cislo_vyjadreni())

    extracted_dir = download_dir
    return data, extracted_dir

