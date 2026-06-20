# Automatizace vyjádření k sítím

Systém automatizuje celý životní cyklus žádosti o vyjádření k existenci podzemních sítí:
od příchozího e-mailu přes vystavení zálohové faktury a spárování platby
až po vygenerování a odeslání vyjádření žadateli.

Integruje se s účetním systémem **Pohoda** (XML API), IMAP/SMTP e-mailem a lokálním Excelem jako evidence.

---

## Workflow

```mermaid
flowchart TD
    INBOX[(E-mailová schránka\nIMAP)]

    subgraph T1["Trigger 1 — příchozí žádost"]
        T1A[Stáhni nové e-maily]
        T1B{Typ e-mailu}
        T1C[Parsuj PDF\npdfplumber]
        T1D[Parsuj textový e-mail]
        T1E[Zapiš do Excelu\nvytvoř složku]
        T1F[Vytvoř ZFA v Pohodě\nXML API]
        T1G[Exportuj ZFA PDF]
        T1H[Odešli ZFA žadateli]
    end

    subgraph T2["Trigger 2 — příchozí platba"]
        T2A[Stáhni nové e-maily]
        T2B[Parsuj notifikaci z banky\nextrahuj VS]
        T2C[Najdi řádek v Excelu dle VS]
        T2D[Vytvoř FA v Pohodě\nXML API]
        T2E[Exportuj FA PDF]
        T2F[Odešli FA žadateli]
        T2G[Aktualizuj stav v Excelu]
    end

    subgraph T3["Trigger 3 — odeslání vyjádření"]
        T3A[Čti Excel\nstav = Ověřit]
        T3B[Vyber HTML šablonu\ndle typu kolize]
        T3C[Vygeneruj PDF vyjádření\nWeasyPrint]
        T3D[Orazítkuj přílohy\nPDF + obrázky]
        T3E[Odešli vyjádření\n+ přílohy žadateli]
        T3F[Aktualizuj stav v Excelu]
    end

    WEBGUI[Web GUI\nFlask + SSE]
    EXCEL[(Excel\nevidence)]
    STORAGE[(Storage\nsložky dle č.v.)]
    POHODA[(Pohoda\nXML Worker)]

    INBOX --> T1A --> T1B
    T1B -- PDF / MAWIS --> T1C --> T1E
    T1B -- textový e-mail --> T1D --> T1E
    T1E --> EXCEL
    T1E --> STORAGE
    T1E --> T1F --> POHODA
    T1F --> T1G --> T1H

    INBOX --> T2A --> T2B --> T2C
    T2C --> EXCEL
    T2C --> T2D --> POHODA
    T2D --> T2E --> T2F
    T2F --> T2G --> EXCEL

    EXCEL --> T3A --> T3B --> T3C
    T3C --> STORAGE
    T3C --> T3D
    T3D --> T3E --> T3F --> EXCEL

    WEBGUI -- spustí --> T1A
    WEBGUI -- spustí --> T2A
    WEBGUI -- spustí --> T3A
```

---

## Struktura projektu

```
trigger1/   – zpracování příchozí žádosti (PDF nebo text e-mail)
trigger2/   – zpracování platby z bankovní notifikace
trigger3/   – generování a odeslání vyjádření (batch)
libs/       – sdílené utility (mail, Pohoda XML, Excel, PDF, fakturace)
trigger3/assets/templates/  – HTML šablony vyjádření (Jinja2 → WeasyPrint)
web_gui/    – frontend (SSE logy, spouštění triggerů z prohlížeče)
web_gui.py  – Flask server
config.example  – vzor konfigurace (bez hesel)
```

## Spuštění

```bash
pip install -r requirements.txt
cp config.example config.yml   # doplnit hesla a cesty
python web_gui.py
```

Web GUI běží na `http://localhost:5000` (pouze LAN — bez autentizace).

## Závislosti

- **pdfplumber** — parsování PDF žádostí
- **WeasyPrint** + **Jinja2** — generování PDF vyjádření z HTML šablon
- **Pillow** + **pypdf** — razítkování příloh
- **openpyxl** — čtení a zápis evidence v Excelu
- **Flask** — web GUI se Server-Sent Events
- Pohoda XML Worker API (lokální síť)
