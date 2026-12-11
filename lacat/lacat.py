#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = [
#     "presidio-analyzer>=2.2.356",
#     "spacy>=3.7,<4.0.0",
#     "tldextract>=5,<6",
#     "ro_core_news_md @ https://github.com/explosion/spacy-models/releases/download/ro_core_news_md-3.8.0/ro_core_news_md-3.8.0-py3-none-any.whl",
#     "rapidocr>=3.10",
#     "onnxruntime>=1.20",
#     "pypdfium2>=4.30",
#     "pillow>=10",
# ]
# ///
"""Lacătul cabinetului: Claude nu vede datele reale ale pacienților.

Trei comenzi, chemate de hook-urile pluginului „lacat-cabinet” (prin usa.py) sau de om:

  paznic       (PreToolUse: Read, Grep, Glob) Când Claude încearcă să ajungă în privat/, lacătul
               pseudonimizează tot ce e nou acolo (text, scanări prin OCR local, înregistrări prin Vibe,
               dacă e instalat), scrie copiile în pseudonimizat/ și îi refuză lui Claude accesul,
               spunându-i ce copie să citească.
  reintregire  (PostToolUse: Write, Edit, Bash) Ce scrie Claude în de-reintregit/ primește înapoi datele
               reale și ajunge în privat/finale/, unde doar medicul are acces.
  verifica     Pentru om: arată dacă lacătul e instalat corect (model, OCR, Vibe, seif).

Se bazează pe presidio_ro_anonymizer.py (github.com/madascicom/presidio-romanian-anonymizer, MIT).
Etichetele au forma [PERSOANA_1], [CNP_1], [DATA_3]. Aceeași valoare primește aceeași etichetă în toate
documentele, pentru că seiful (privat/.seif/seif.json) e comun.
"""
from __future__ import annotations

import csv
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import unicodedata
import zipfile
from datetime import datetime

AICI = pathlib.Path(__file__).resolve().parent
PROIECT = pathlib.Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()).resolve()
PRIVAT = PROIECT / "privat"
PSEUDO = PROIECT / "pseudonimizat"
SPRE_REINTREGIRE = PROIECT / "de-reintregit"
FINALE = PRIVAT / "finale"
SEIF = PRIVAT / ".seif" / "seif.json"
OCR_BRUT = PRIVAT / "ocr"
EXCEPTII = PROIECT / "cabinet" / "exceptii-anonimizare.txt"
ASCUNS = PROIECT / "cabinet" / "de-ascuns-mereu.txt"
CONFIG = PROIECT / ".claude" / "lacat.json"

TEXT = {".txt", ".md", ".csv", ".json", ".srt", ".vtt", ".html"}
SCAN = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".pdf", ".heic", ".webp"}
AUDIO = {".mp3", ".wav", ".m4a", ".ogg", ".opus", ".mp4", ".aac", ".flac"}
DOCUMENTE_OFFICE = {".docx", ".xlsx", ".pptx", ".odt"}
IGNORATE = {"finale", ".seif", "ocr"}  # privat/finale, privat/.seif, privat/ocr nu se trimit la Claude

ETICHETE = {
    "PERSON": "PERSOANA", "LOCATION": "LOC", "ORGANIZATION": "INSTITUTIE", "DATE_TIME": "DATA",
    "CNP_RO": "CNP", "PHONE_NUMBER": "TELEFON", "EMAIL_ADDRESS": "EMAIL", "IBAN_CODE": "IBAN",
    "RO_ADDRESS": "ADRESA", "RO_CARD16": "CARD_SANATATE", "RO_INSURANCE_FILE": "FISA_ASIGURAT",
    "NR_DOCUMENT": "NR_DOCUMENT", "DETALIU": "DETALIU",
}
TOKEN = re.compile(r"\[(" + "|".join(sorted(set(ETICHETE.values()), key=len, reverse=True)) +
                   r")_(\d+)(?:\s*\|\s*(ziua\s*[+-]?\d+|ini[tț]iale))?\]")
ZIUA = re.compile(r"\[ziua\s*([+-]?\d+)\]")
DATA_GOALA = re.compile(r"\[DATA_(\d+)\]")

# Durate, vârste și ani singuri nu identifică pe nimeni și contează clinic: rămân în text.
DURATA = re.compile(
    r"^(?:(?:în\s+|in\s+)?(?:ultimele|ultimii|următoarele|urmatoarele|primele|primii)\s+|de\s+|aproximativ\s+|~\s*|cca\.?\s+|peste\s+|sub\s+)?"
    r"(?:\d+(?:[.,]\d+)?|un|o|una|două|doua|doi|trei|patru|cinci|șase|sase|șapte|sapte|opt|nouă|noua|zece|"
    r"câteva|cateva|câțiva|cativa)\s*(?:-\s*\d+\s*)?"
    r"(?:de\s+)?(?:ani|an|a|luni|lună|luna|zile|zi|săptămâni|săptămână|saptamani|saptamana|ore|oră|ora|h|"
    r"minute|min)(?:\s+(?:în urmă|in urma|înainte|inainte))?\.?$", re.IGNORECASE)
AN_SINGUR = re.compile(r"^(?:în\s+|in\s+|din\s+|anul\s+)?(?:19|20)\d{2}$", re.IGNORECASE)
ORA = re.compile(r"^(?:ora\s+)?\d{1,2}[:.]\d{2}$", re.IGNORECASE)
MOMENT_RELATIV = re.compile(r"^(?:azi|ieri|mâine|maine|azi-noapte|astăzi|astazi|dimineața|dimineata|seara|"
                            r"noaptea|la prânz|la pranz|prânz|pranz|după-amiază)$", re.IGNORECASE)
COD_CIM = re.compile(r"^[A-Z]\d{2}(?:\.\d{1,2})?$")
NUMAR = re.compile(r"^\d+(?:[.,]\d+)?$")
LUNI = r"(?:ianuarie|februarie|martie|aprilie|mai|iunie|iulie|august|septembrie|octombrie|noiembrie|decembrie|ian|feb|mar|apr|iun|iul|aug|sep|sept|oct|nov|dec)\.?"
DATA_CALENDAR = re.compile(
    r"\b(?:(?:0?[1-9]|[12]\d|3[01])[./-](?:0?[1-9]|1[0-2])[./-](?:19|20)?\d{2}"
    r"|(?:0[1-9]|[12]\d|3[01])\.(?:0[1-9]|1[0-2])(?![.,]?\d)"
    r"|(?:0?[1-9]|[12]\d|3[01])\s+" + LUNI + r"(?:\s+(?:19|20)\d{2})?)\b", re.IGNORECASE)
NR_SIMPLU = re.compile(r"(?i)\bnr\.?\s*(\d{4,7})\b")
NR_DOC = re.compile(
    r"(?i)\b(?:FO|F\.O\.|foaia de observa\w+|buletin(?:ul)?(?: de analize)?(?: UPU)?|scrisoare(?:a)? medical\w*|"
    r"nr\.?\s*(?:de\s+)?(?:înregistrare|inregistrare|internare|registru))\s*(?:nr\.?)?\s*[:.]?\s*(\d{3,7})\b")


# ---------------------------------------------------------------------------------------------- utilitare

def fara_diacritice(s: str) -> str:
    s = s.replace("ș", "s").replace("ş", "s").replace("ț", "t").replace("ţ", "t")
    s = s.replace("Ș", "S").replace("Ş", "S").replace("Ț", "T").replace("Ţ", "T")
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def normal(eticheta: str, valoare: str) -> str:
    v = fara_diacritice(valoare).casefold()
    v = re.sub(r"\b(dl|dna|dra|dr|prof|domnul|doamna|domnului|doamnei|d-l|d-na)\b\.?", " ", v)
    if eticheta in ("CNP", "TELEFON", "CARD_SANATATE", "IBAN", "NR_DOCUMENT"):
        return re.sub(r"\D", "", v) or v
    v = re.sub(r"[^\w\s]", " ", v)
    cuvinte = v.split()
    if eticheta == "PERSOANA":
        cuvinte = sorted(cuvinte)
    return " ".join(cuvinte)


def citeste_seif() -> dict:
    if SEIF.exists():
        return json.loads(SEIF.read_text(encoding="utf-8"))
    return {"etichete": {}, "chei": {}, "documente": {}}


def scrie_seif(seif: dict) -> None:
    SEIF.parent.mkdir(parents=True, exist_ok=True)
    tmp = SEIF.with_suffix(".tmp")
    tmp.write_text(json.dumps(seif, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(SEIF)


def config() -> dict:
    if CONFIG.exists():
        try:
            return json.loads(CONFIG.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {}


def rubrici() -> set[str]:
    """Doar listele scrise de om (de bază + a clinicii): se taie de la marginile unei etichete."""
    cuv = set()
    for f in (AICI / "exceptii-de-baza.txt", EXCEPTII):
        if f.exists():
            for linie in f.read_text(encoding="utf-8").splitlines():
                linie = linie.split("#", 1)[0].strip()
                if linie:
                    cuv.add(fara_diacritice(linie).casefold())
    return cuv


def exceptii() -> set[str]:
    """Cuvinte care nu se mască niciodată: lista clinicii + denumirile de medicamente din nomenclator."""
    cuv = set()
    for f in (AICI / "exceptii-de-baza.txt", EXCEPTII):
        if f.exists():
            for linie in f.read_text(encoding="utf-8").splitlines():
                linie = linie.split("#", 1)[0].strip()
                if linie:
                    cuv.add(fara_diacritice(linie).casefold())
    cim = next(iter(sorted((PROIECT / "referinte").glob("cim10*.csv"))), None)
    if cim:
        with cim.open(encoding="utf-8", errors="replace") as f:
            for rand in csv.DictReader(f):
                for c in re.split(r"[^\w]+", fara_diacritice(rand.get("denumire") or "").casefold()):
                    if len(c) > 3 and not c.isdigit():
                        cuv.add(c)
    nomenclator = next(iter(sorted((PROIECT / "referinte").glob("nomenclator*.csv"))), None)
    if nomenclator:
        with nomenclator.open(encoding="utf-8", errors="replace") as f:
            for rand in csv.DictReader(f):
                for camp in ("Denumire comerciala", "DCI"):
                    nume = (rand.get(camp) or "").split()
                    if nume and len(nume[0]) > 3:
                        n = fara_diacritice(nume[0]).casefold().strip(".,")
                        cuv.add(n)
                        if n.endswith("um"):
                            cuv.add(n[:-2])
    return cuv


def de_ascuns() -> list[tuple[str, str]]:
    """Lista clinicii de lucruri care se ascund mereu (un sat, o meserie rară): „text” sau „text | ETICHETA”."""
    if not ASCUNS.exists():
        return []
    valide = set(ETICHETE.values())
    rez = []
    for linie in ASCUNS.read_text(encoding="utf-8").splitlines():
        linie = linie.split("#", 1)[0].strip()
        if not linie:
            continue
        text, _, et = (x.strip() for x in linie.partition("|"))
        et = et.upper() if et.upper() in valide else "DETALIU"
        if len(text) >= 3:
            rez.append((text, et))
    return sorted(rez, key=lambda x: -len(x[0]))


def e_exceptie(valoare: str, exc: set[str]) -> bool:
    v = fara_diacritice(valoare).casefold().strip(" .,:;()")
    if v in exc:
        return True
    cuvinte = [c for c in re.split(r"[^\w]+", v) if c]
    # „Furosemid i.v.”, „Metformin 1000 mg”: prescurtările scurte nu fac dintr-un medicament un nume
    return any(c in exc for c in cuvinte) and all(c in exc or c.isdigit() or len(c) <= 2 for c in cuvinte)


def pastreaza_data(valoare: str) -> bool:
    v = valoare.strip(" .,;:()")
    return bool(DURATA.match(v) or AN_SINGUR.match(v) or ORA.match(v) or MOMENT_RELATIV.match(v))


# ---------------------------------------------------------------------------------------------- pseudonimizare

_ANALIZOR = None


def analizor():
    global _ANALIZOR
    if _ANALIZOR is None:
        sys.path.insert(0, str(AICI))
        import presidio_ro_anonymizer as pra  # noqa: E402
        _ANALIZOR = (pra, pra.build_analyzer())
    return _ANALIZOR


def pseudonimizeaza_text(text: str, seif: dict, exc: set[str]) -> tuple[str, dict]:
    pra, an = analizor()
    _, entitati = pra.anonymize_text(an, text)
    spani = []
    for e in entitati:
        eticheta = ETICHETE.get(e["type"])
        if not eticheta:
            continue
        valoare = text[e["start"]:e["end"]]
        if eticheta in ("PERSOANA", "LOC", "INSTITUTIE", "DATA") and e_exceptie(valoare, exc):
            continue
        if eticheta == "DATA" and (pastreaza_data(valoare) or COD_CIM.match(valoare.strip(" ()"))
                                   or (NUMAR.match(valoare.strip()) and not DATA_CALENDAR.search(valoare))):
            continue
        spani.append((e["start"], e["end"], eticheta))
    # o etichetă nu trece niciodată peste un capăt de rând
    pe_randuri = []
    for s0, f0, eticheta in spani:
        poz = s0
        for bucata in re.split(r"(\r?\n)", text[s0:f0]):
            if bucata.strip() and not bucata.startswith(("\n", "\r")):
                pe_randuri.append((poz, poz + len(bucata), eticheta))
            poz += len(bucata)
    # cuvintele de rubrică („Pacientul”, „Medic curant”) nu intră în etichetă
    rub = rubrici()
    curatati = []
    for s0, f0, eticheta in pe_randuri:
        if eticheta == "DATA":
            bucata = text[s0:f0]
            if pastreaza_data(bucata) or not (DATA_CALENDAR.search(bucata) or re.search(r"\b" + LUNI + r"\b", bucata, re.I)
                                              or re.search(r"\b(?:19|20)\d{2}\b", bucata)) \
                    or re.search(r"/\s*[a-zμµ]", bucata, re.I):
                continue  # „noaptea”, „103/μl 4,00”: nu sunt date calendaristice
        if eticheta in ("PERSOANA", "LOC", "INSTITUTIE"):
            taiat = re.split(r"[):;]", text[s0:f0], maxsplit=1)[0]
            f0 = s0 + len(taiat.rstrip(" (,"))
            bucata = text[s0:f0]
            if re.search(r"[\d/]", bucata) or re.match(r"^\s*\w+\s*:", bucata):
                continue  # valori și unități de laborator, rubrici („Ocupație:”)
            inceput_rand = text.rfind("\n", 0, s0) + 1
            if not text[inceput_rand:s0].strip() and text[f0:f0 + 2].lstrip().startswith(":"):
                continue  # „Motivele internării:” la început de rând e o rubrică
            if not any(c[:1].isupper() for c in re.findall(r"\w+", bucata)):
                continue  # numele de persoane și locuri se scriu cu majusculă
            cuvinte = list(re.finditer(r"\S+", text[s0:f0]))
            while cuvinte and e_exceptie(cuvinte[0].group(), rub):
                cuvinte.pop(0)
            while cuvinte and e_exceptie(cuvinte[-1].group(), rub):
                cuvinte.pop()
            if not cuvinte or all(len(c.group().strip(".,:;()")) <= 2 for c in cuvinte):
                continue
            if len(cuvinte) == 1:
                # „Alergic la penicilină?”: la început de propoziție, un cuvânt care apare în text și cu literă mică
                # e un cuvânt obișnuit. În mijlocul propoziției, majuscula e a unui nume, și îl ascundem.
                cuv = cuvinte[0].group().strip(".,:;()?!")
                inainte = text[max(0, s0 + cuvinte[0].start() - 3):s0 + cuvinte[0].start()]
                la_inceput = not inainte.strip() or re.search(r"[.?!:]\s*$", inainte)
                if la_inceput and cuv[:1].isupper() and \
                        re.search(r"(?<![\w])" + re.escape(cuv.lower()) + r"(?![\w])", text):
                    continue
            s0, f0 = s0 + cuvinte[0].start(), s0 + cuvinte[-1].end()
            # semnele de punctuație de la capăt rămân în afara etichetei
            while f0 > s0 and text[f0 - 1] in ",.;:)(":
                f0 -= 1
        curatati.append((s0, f0, eticheta))
    spani = curatati
    # lista „de ascuns mereu” a clinicii: are întâietate și înghite ce se suprapune cu ea
    for valoare, et in de_ascuns():
        for m in tipar(valoare).finditer(text):
            s0, f0 = m.span()
            suprapuse = [sp for sp in spani if sp[0] < f0 and s0 < sp[1]]
            for sp in suprapuse:
                spani.remove(sp)
            if suprapuse:
                s0, f0 = min([s0] + [sp[0] for sp in suprapuse]), max([f0] + [sp[1] for sp in suprapuse])
                et_final = suprapuse[0][2]
            else:
                et_final = et
            spani.append((s0, f0, et_final))
    for regex, eticheta, grup in ((DATA_CALENDAR, "DATA", 0), (NR_DOC, "NR_DOCUMENT", 1), (NR_SIMPLU, "NR_DOCUMENT", 1)):
        for m in regex.finditer(text):
            s0, f0 = m.span(grup)
            if not any(a < f0 and s0 < b for a, b, _ in spani):
                spani.append((s0, f0, eticheta))
    spani.sort()

    contori = {}
    parti, cursor = [], 0
    for s, f, eticheta in spani:
        if s < cursor:
            continue
        valoare = text[s:f]
        # păstrăm spațiile/rândurile de la margini în afara etichetei
        st = len(valoare) - len(valoare.lstrip())
        dr = len(valoare) - len(valoare.rstrip())
        s2, f2 = s + st, f - dr
        valoare = text[s2:f2]
        if not valoare:
            continue
        cheie = f"{eticheta}|{normal(eticheta, valoare)}"
        token = seif["chei"].get(cheie)
        if not token:
            n = 1 + sum(1 for t in seif["etichete"] if t.startswith(eticheta + "_"))
            token = f"{eticheta}_{n}"
            seif["chei"][cheie] = token
            seif["etichete"][token] = valoare.replace("\n", " ")
        parti.extend((text[cursor:s2], f"[{token}]"))
        cursor = f2
        contori[eticheta] = contori.get(eticheta, 0) + 1
    parti.append(text[cursor:])
    return "".join(parti), contori


LITERE = {"a": "[aăâ]", "i": "[iî]", "s": "[sșş]", "t": "[tțţ]"}


def tipar(valoare: str) -> re.Pattern:
    baza = fara_diacritice(valoare).casefold()
    bucati = []
    for c in baza:
        if c.isspace():
            bucati.append(r"[\s\-]+")
        else:
            bucati.append(LITERE.get(c, re.escape(c)))
    return re.compile(r"(?<![\w\[])" + "".join(bucati) + r"(?![\w\]])", re.IGNORECASE)


def plasa_de_siguranta(text: str, seif: dict, rub: set[str]) -> tuple[str, int]:
    """Orice nume deja cunoscut în seif se maschează oriunde apare, chiar dacă modelul l-a ratat."""
    global _EXC
    if "_EXC" not in globals():
        _EXC = exceptii()
    rub = rub | _EXC
    candidati = []
    for token, original in seif["etichete"].items():
        et = token.rsplit("_", 1)[0]
        if et in ("PERSOANA", "LOC") and not re.search(r"\d", original) and not e_exceptie(original, rub) \
                and any(c[:1].isupper() for c in re.findall(r"\w+", original)):
            candidati.append((original, et))
            for cuv in re.findall(r"[^\W\d_]{4,}", original):
                if not e_exceptie(cuv, rub):
                    candidati.append((cuv, et))
    n = 0
    for valoare, et in sorted(set(candidati), key=lambda x: -len(x[0])):
        def repl(m):
            nonlocal n
            cheie = f"{et}|{normal(et, m.group(0))}"
            token = seif["chei"].get(cheie)
            if not token:
                k = 1 + sum(1 for t in seif["etichete"] if t.startswith(et + "_"))
                token = f"{et}_{k}"
                seif["chei"][cheie] = token
                seif["etichete"][token] = m.group(0)
            n += 1
            return f"[{token}]"
        text = tipar(valoare).sub(repl, text)
    return text, n


LUNI_NR = {"ian": 1, "feb": 2, "mar": 3, "apr": 4, "mai": 5, "iun": 6, "iul": 7, "aug": 8, "sep": 9, "oct": 10,
           "noi": 11, "nov": 11, "dec": 12}


def citeste_data(valoare: str, an_implicit: int | None = None):
    """„14.01.2027”, „08.01”, „18 februarie”, „12 aprilie 2025” → date; altfel None."""
    from datetime import date
    v = fara_diacritice(valoare).casefold().strip(" .,;:()")
    m = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})(?:[./-](\d{2,4}))?", v)
    if m:
        z, l, a = int(m.group(1)), int(m.group(2)), m.group(3)
    else:
        m = re.fullmatch(r"(\d{1,2})\s+([a-z]+)\.?(?:\s+(\d{4}))?", v)
        if not m or m.group(2)[:3] not in LUNI_NR:
            return None
        z, l, a = int(m.group(1)), LUNI_NR[m.group(2)[:3]], m.group(3)
    if a is None:
        if an_implicit is None:
            return None
        an = an_implicit
    else:
        an = int(a) + (2000 if len(a) == 2 else 0)
    try:
        return date(an, l, z)
    except ValueError:
        return None


def ancoreaza(seif: dict) -> None:
    """Ziua 0 = cea mai veche dată din ultimul an al dosarului (începutul episodului actual). Se fixează o dată."""
    if seif.get("ancora"):
        return
    date_ = [d for d in (citeste_data(v) for t, v in seif["etichete"].items() if t.startswith("DATA_")) if d]
    if not date_:
        return
    ultima = max(date_)
    seif["ancora"] = min(d for d in date_ if (ultima - d).days <= 365).isoformat()


def adnoteaza_date(text: str, seif: dict) -> str:
    from datetime import date
    if not seif.get("ancora"):
        return text
    ancora = date.fromisoformat(seif["ancora"])

    def repl(m):
        original = seif["etichete"].get(f"DATA_{m.group(1)}", "")
        d = citeste_data(original, ancora.year)
        if d and abs((d - ancora).days) > 200 and not re.search(r"\d{4}", original):
            d = citeste_data(original, ancora.year + (1 if d < ancora else -1))
        return f"[DATA_{m.group(1)} | ziua {(d - ancora).days}]" if d else m.group(0)

    return DATA_GOALA.sub(repl, text)


def nume_sigur(rel: pathlib.PurePath, seif: dict) -> pathlib.PurePath:
    """Dacă numele fișierului conține un nume din seif, îl înlocuim cu eticheta."""
    s = str(rel)
    for token, original in seif["etichete"].items():
        if len(original) >= 4:
            s = re.sub(re.escape(original), token, s, flags=re.IGNORECASE)
            s = re.sub(re.escape(fara_diacritice(original)), token, s, flags=re.IGNORECASE)
    return pathlib.PurePath(s)


# ---------------------------------------------------------------------------------------------- OCR și transcriere

def tesseract_exe() -> str | None:
    gasit = shutil.which("tesseract")
    if gasit:
        return gasit
    for p in (r"C:\Program Files\Tesseract-OCR\tesseract.exe", r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
              os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
              "/opt/homebrew/bin/tesseract", "/usr/local/bin/tesseract"):
        if os.path.exists(p):
            return p
    return None


def pagini_imagine(cale: pathlib.Path, tmp: pathlib.Path) -> list[pathlib.Path]:
    if cale.suffix.lower() != ".pdf":
        return [cale]
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument(str(cale))
    iesire = []
    for i in range(len(pdf)):
        img = pdf[i].render(scale=300 / 72).to_pil()
        f = tmp / f"{cale.stem}-p{i + 1}.png"
        img.save(f)
        iesire.append(f)
    return iesire


def ocr_tesseract(imagine: pathlib.Path) -> str:
    exe = tesseract_exe()
    if not exe:
        raise RuntimeError("Tesseract nu e instalat (vezi PREGATIRE.md).")
    extra = ["--tessdata-dir", str(AICI / "tessdata")] if (AICI / "tessdata" / "ron.traineddata").exists() else []
    r = subprocess.run([exe, str(imagine), "stdout", "-l", "ron", *extra, "--psm", "4"], capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise RuntimeError("Tesseract a dat eroare: " + r.stderr.strip()[:200])
    return r.stdout


DIACRITICE_OCR = str.maketrans({"Å": "Ă", "å": "ă", "ã": "ă", "Ã": "Ă", "ā": "ă", "Ā": "Ă", "ş": "ș", "Ş": "Ș", "ţ": "ț", "Ţ": "Ț"})


def ocr_rapid(imagine: pathlib.Path) -> str:
    """RapidOCR, modelul PP-OCRv6 pentru română: rulează local, pe procesor, fără internet."""
    global _RAPID
    if "_RAPID" not in globals():
        import logging
        from rapidocr import RapidOCR
        logging.getLogger("RapidOCR").setLevel(logging.ERROR)
        _RAPID = RapidOCR(params={"Rec.lang_type": "ro", "Global.log_level": "error"})
    r = _RAPID(str(imagine))
    if r.txts is None:
        return ""
    # înclinarea scanării: panta mediană a marginii de sus a casetelor
    pante = sorted((b[1][1] - b[0][1]) / (b[1][0] - b[0][0]) for b in r.boxes if b[1][0] - b[0][0] > 40)
    panta = pante[len(pante) // 2] if pante else 0.0
    casete = []
    for box, txt in zip(r.boxes, r.txts):
        ys = [pt[1] for pt in box]
        cx = sum(pt[0] for pt in box) / 4
        casete.append((sum(ys) / 4 - panta * cx, max(ys) - min(ys), min(pt[0] for pt in box), txt))
    casete.sort()
    randuri = []
    for y, h, x, txt in casete:
        if randuri and abs(randuri[-1][0] - y) < 0.55 * max(h, randuri[-1][1]):
            randuri[-1][2].append((x, txt))
        else:
            randuri.append([y, h, [(x, txt)]])
    text = "\n".join("  ".join(t for _, t in sorted(r[2])) for r in randuri).translate(DIACRITICE_OCR)
    return re.sub(r"(\d)([A-ZĂÂÎȘȚ][a-zăâîșț])", r"\1 \2", text)  # „02:50Bârsan” → „02:50 Bârsan”


def ocr(cale: pathlib.Path) -> tuple[str, str]:
    """Întoarce (text, motor). Implicit RapidOCR (română); Tesseract doar dacă RapidOCR lipsește."""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        texte = []
        try:
            for img in pagini_imagine(cale, pathlib.Path(d)):
                texte.append(ocr_rapid(img))
            motor = "RapidOCR, model românesc"
        except ImportError:
            texte = [ocr_tesseract(img) for img in pagini_imagine(cale, pathlib.Path(d))]
            motor = "Tesseract (ron)"
    return "\n\n".join(t.strip() for t in texte) + "\n", motor


def vibe_server() -> tuple[str, str] | None:
    """Caută vibe-server și un model Whisper descărcat de aplicația Vibe."""
    cfg = config()
    exe = cfg.get("vibe_server")
    if not exe:
        for p in ("/Applications/vibe.app/Contents/MacOS/vibe-server",
                  os.path.expandvars(r"%LOCALAPPDATA%\vibe\vibe-server.exe"),
                  r"C:\Program Files\vibe\vibe-server.exe", shutil.which("vibe-server") or ""):
            if p and os.path.exists(p):
                exe = p
                break
    if not exe:
        return None
    model = cfg.get("vibe_model")
    if not model:
        for d in (pathlib.Path.home() / "Library/Application Support/github.com.thewh1teagle.vibe",
                  pathlib.Path(os.path.expandvars(r"%LOCALAPPDATA%\github.com.thewh1teagle.vibe"))):
            if d.exists():
                modele = sorted(d.rglob("ggml-*.bin"), key=lambda p: p.stat().st_size, reverse=True)
                if modele:
                    model = str(modele[0])
                    break
    return (exe, model) if model else None


def transcrie(cale: pathlib.Path) -> str:
    vs = vibe_server()
    if not vs:
        raise RuntimeError("fără vibe-server")
    exe, model = vs
    comanda = [exe, "transcribe", model, str(cale), "--language", "ro"]
    r = subprocess.run(comanda, capture_output=True, text=True, encoding="utf-8", timeout=3600)
    if r.returncode != 0:  # placa video nu merge pe unele calculatoare: a doua încercare, pe procesor
        r = subprocess.run(comanda + ["--no-gpu"], capture_output=True, text=True, encoding="utf-8", timeout=3600)
    if r.returncode != 0 or not r.stdout.strip():
        raise RuntimeError("Vibe a dat eroare")
    return r.stdout


# ---------------------------------------------------------------------------------------------- paznicul

def versiune_exceptii() -> int:
    return sum(f.stat().st_mtime_ns for f in (AICI / "exceptii-de-baza.txt", EXCEPTII, ASCUNS) if f.exists()) % 10**9


def asigura_ignore() -> None:
    """Căutările fără cale (Grep, Glob pe tot folderul) ocolesc privat/: o regulă în .ignore."""
    f = PROIECT / ".ignore"
    linii = f.read_text(encoding="utf-8").splitlines() if f.exists() else []
    if "privat/" not in linii:
        f.write_text("\n".join(linii + ["privat/"]) + "\n", encoding="utf-8")


def surse_noi() -> list[pathlib.Path]:
    surse = []
    for p in sorted(PRIVAT.rglob("*")):
        if not p.is_file() or p.name.startswith("."):
            continue
        rel = p.relative_to(PRIVAT)
        if rel.parts[0] in IGNORATE or rel.parts[0].startswith("_") or p.name.upper().startswith("CITESTE"):
            continue
        surse.append(p)
    return surse


def pseudonimizeaza_tot() -> tuple[list[dict], list[str]]:
    """Procesează tot ce e nou sau schimbat în privat/. Întoarce (rapoarte, probleme)."""
    asigura_ignore()
    seif = citeste_seif()
    rapoarte, probleme = [], []
    exc = None
    for sursa in surse_noi():
        rel = sursa.relative_to(PRIVAT)
        cheie = rel.as_posix()
        amprenta = f"{sursa.stat().st_mtime_ns}:{sursa.stat().st_size}:{versiune_exceptii()}"
        vechi = seif["documente"].get(cheie)
        if vechi and vechi.get("amprenta") == amprenta and (PROIECT / vechi["copie"]).exists():
            rapoarte.append(vechi)
            continue
        ext = sursa.suffix.lower()
        try:
            if ext in TEXT:
                text, origine = sursa.read_text(encoding="utf-8-sig", errors="replace"), "text"
            elif ext in SCAN:
                text, motor = ocr(sursa)
                OCR_BRUT.mkdir(parents=True, exist_ok=True)
                (OCR_BRUT / (sursa.stem + ".txt")).write_text(text, encoding="utf-8")
                origine = f"OCR local, {motor}"
            elif ext in AUDIO:
                transcriere = PRIVAT / "transcrieri" / (sursa.stem + ".txt")
                if transcriere.exists():
                    continue  # transcrierea există deja și se procesează separat
                try:
                    if not config().get("transcriere_automata"):
                        raise RuntimeError("transcrierea automată e oprită")  # implicit: medicul transcrie în Vibe
                    text = transcrie(sursa)
                except RuntimeError:
                    probleme.append(f"{cheie}: înregistrare netranscrisă. Medicul o transcrie local în Vibe "
                                    f"și salvează textul ca privat/transcrieri/{sursa.stem}.txt")
                    continue
                transcriere.parent.mkdir(parents=True, exist_ok=True)
                transcriere.write_text(text, encoding="utf-8")
                sursa, rel, cheie = transcriere, transcriere.relative_to(PRIVAT), transcriere.relative_to(PRIVAT).as_posix()
                amprenta = f"{sursa.stat().st_mtime_ns}:{sursa.stat().st_size}:{versiune_exceptii()}"
                origine = "transcriere locală cu Vibe"
            else:
                probleme.append(f"{cheie}: format {ext} necunoscut lacătului; nu am făcut copie.")
                continue
        except Exception as e:  # noqa: BLE001
            probleme.append(f"{cheie}: nu am putut citi local ({e}).")
            continue
        if exc is None:
            exc = exceptii()
        pseudo, contori = pseudonimizeaza_text(text, seif, exc)
        rel_copie = nume_sigur(pathlib.PurePath("pseudonimizat") / rel.with_suffix(".txt" if ext not in TEXT else ext),
                               seif)
        antet = (f"[Copie pseudonimizată automat de lacătul cabinetului, {datetime.now():%d.%m.%Y %H:%M}. "
                 f"Sursa: {origine}. Datele personale sunt înlocuite cu etichete ca [PERSOANA_n]. "
                 f"Datele calendaristice apar ca [DATA_n | ziua N]: ziua 0 e începutul episodului actual, "
                 f"intervalele sunt reale. În documentele care trebuie reîntregite, etichetele se scriu exact așa; "
                 f"o dată nouă, calculată, se scrie [ziua N].]\n\n")
        dest = PROIECT / rel_copie
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(antet + pseudo, encoding="utf-8")
        raport = {"sursa": f"privat/{nume_sigur(rel, seif).as_posix()}", "copie": rel_copie.as_posix(),
                  "origine": origine, "inlocuiri": contori, "amprenta": amprenta,
                  "data": f"{datetime.now():%d.%m.%Y %H:%M}"}
        seif["documente"][cheie] = raport
        rapoarte.append(raport)
    # a doua trecere, pe toate copiile: ce s-a aflat dintr-un document acoperă și celelalte
    rub = rubrici()
    ancoreaza(seif)
    for raport in rapoarte:
        copie = PROIECT / raport["copie"]
        if copie.exists():
            continut = copie.read_text(encoding="utf-8")
            antet, _, corp = continut.partition("\n\n")
            corp2, n = plasa_de_siguranta(corp, seif, rub)
            corp2 = adnoteaza_date(corp2, seif)
            if corp2 != corp:
                copie.write_text(antet + "\n\n" + corp2, encoding="utf-8")
            if n:
                raport["inlocuiri"]["PLASA"] = raport["inlocuiri"].get("PLASA", 0) + n
    scrie_seif(seif)
    scrie_index(rapoarte, probleme)
    return rapoarte, probleme


def scrie_index(rapoarte: list[dict], probleme: list[str]) -> None:
    PSEUDO.mkdir(exist_ok=True)
    r = ["# Copiile pseudonimizate", "",
         "Le face automat lacătul, din `privat/`. Claude lucrează numai pe ele.", "",
         "| Copie | Din | Cum a fost citit | Înlocuiri |", "|---|---|---|---|"]
    for d in rapoarte:
        inloc = ", ".join(f"{k.lower()} {v}" for k, v in sorted(d["inlocuiri"].items())) or "niciuna"
        r.append(f"| `{d['copie']}` | `{d['sursa']}` | {d['origine']} | {inloc} |")
    if probleme:
        r += ["", "## Ce n-a intrat", ""] + [f"- {p}" for p in probleme]
    (PSEUDO / "INDEX.md").write_text("\n".join(r) + "\n", encoding="utf-8")


def atinge_privat(date: dict) -> pathlib.Path | None:
    ti = date.get("tool_input") or {}
    cwd = pathlib.Path(date.get("cwd") or PROIECT)
    for camp in ("file_path", "path", "notebook_path"):
        v = ti.get(camp)
        if v:
            p = pathlib.Path(v)
            p = p if p.is_absolute() else cwd / p
            try:
                p.resolve().relative_to(PRIVAT.resolve())
                return p.resolve()
            except ValueError:
                pass
    for camp in ("pattern", "glob"):
        v = str(ti.get(camp) or "")
        if re.search(r"(^|[/\\*])privat([/\\]|$)", v):
            return PRIVAT
    return None


def paznic() -> None:
    date = json.load(sys.stdin)
    tinta = atinge_privat(date)
    if tinta is None:
        return
    if tinta.name == "proba-lacat":  # proba de la pregătire: lacătul răspunde, fără să proceseze nimic
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": "🔒 Lacătul e instalat și răspunde. "
                                                 "privat/ e închis pentru Claude."}}, ensure_ascii=False))
        return
    rapoarte, probleme = pseudonimizeaza_tot()
    ceruta = None
    if tinta != PRIVAT and tinta.is_file():
        cheie = tinta.relative_to(PRIVAT.resolve()).as_posix()
        seif = citeste_seif()
        if cheie in seif["documente"]:
            ceruta = seif["documente"][cheie]["copie"]
        elif tinta.suffix.lower() in AUDIO:
            t = (PRIVAT / "transcrieri" / (tinta.stem + ".txt")).relative_to(PRIVAT).as_posix()
            ceruta = seif["documente"].get(t, {}).get("copie")
    mesaj = ["🔒 privat/ e închis pentru Claude. Lacătul a făcut copiile pseudonimizate local, pe calculator."]
    if ceruta:
        mesaj.append(f"Copia documentului cerut: {ceruta}. Citește-o pe aceea.")
    mesaj.append(f"Toate copiile ({len(rapoarte)}) sunt listate în pseudonimizat/INDEX.md.")
    if probleme:
        mesaj.append("Neprocesate: " + " | ".join(probleme))
    mesaj.append("Nu căuta alt drum spre privat/. Etichetele [PERSOANA_1], [CNP_1] etc. se păstrează exact; "
                 "documentele care trebuie să ajungă la pacient sau la alți medici se scriu în de-reintregit/.")
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": " ".join(mesaj)}}, ensure_ascii=False))


# ---------------------------------------------------------------------------------------------- reîntregirea

def inlocuieste(text: str, seif: dict, xml: bool = False) -> tuple[str, int, set[str]]:
    necunoscute, n = set(), 0

    def repl(m):
        nonlocal n
        t = f"{m.group(1)}_{m.group(2)}"
        if t in seif["etichete"]:
            n += 1
            v = seif["etichete"][t]
            if (m.group(3) or "").lower().startswith("ini"):  # [PERSOANA_1 | inițiale] → „B.G.”
                v = "".join(c[0].upper() + "." for c in re.findall(r"[^\W\d_]+", v))
            if xml:
                v = v.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            return v
        necunoscute.add(t)
        return m.group(0)

    text = TOKEN.sub(repl, text)
    if seif.get("ancora"):
        from datetime import date, timedelta
        ancora = date.fromisoformat(seif["ancora"])

        def zi(m):
            nonlocal n
            n += 1
            return (ancora + timedelta(days=int(m.group(1)))).strftime("%d.%m.%Y")

        text = ZIUA.sub(zi, text)
    return text, n, necunoscute


def deschide(cale: pathlib.Path) -> None:
    if os.environ.get("LACAT_NU_DESCHIDE"):
        return
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(cale)])
        elif os.name == "nt":
            os.startfile(str(cale))  # type: ignore[attr-defined]
        elif shutil.which("xdg-open"):
            subprocess.Popen(["xdg-open", str(cale)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def curata_iesirea(date: dict) -> dict | None:
    """Ce afișează o comandă Bash trece prin seif: orice dată reală cunoscută devine etichetă."""
    raspuns = date.get("tool_response")
    if not isinstance(raspuns, dict):
        return None
    tot_textul = " ".join(str(raspuns.get(c) or "") for c in ("stdout", "stderr", "output"))
    if "privat" in tot_textul or not SEIF.exists():
        if not PRIVAT.exists():
            return None
        pseudonimizeaza_tot()  # seiful trebuie să știe tot ce e în privat/ înainte de curățare
    seif = citeste_seif()
    valori = {(v, t) for t, v in seif["etichete"].items() if len(v.strip()) >= 4}
    # și numele de familie sau prenumele singure („Bârsan”), ca la plasa de siguranță
    exc = rubrici() | exceptii()
    for t, v in seif["etichete"].items():
        if t.rsplit("_", 1)[0] in ("PERSOANA", "LOC", "ADRESA", "DETALIU"):
            for cuv in re.findall(r"[^\W\d_]{4,}", v):
                if not e_exceptie(cuv, exc):
                    valori.add((cuv, t))
    valori = sorted(valori, key=lambda x: -len(x[0]))
    if not valori:
        return None
    schimbat = dict(raspuns)
    gasite = 0
    for camp in ("stdout", "stderr", "output"):
        text = raspuns.get(camp)
        if not isinstance(text, str) or not text:
            continue
        for valoare, token in valori:
            text, n = tipar(valoare).subn(f"[{token}]", text)
            gasite += n
        schimbat[camp] = text
    return schimbat if gasite else None


def reintregire() -> None:
    try:
        date = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        date = {}
    curatat = curata_iesirea(date) if date.get("tool_name") in ("Bash", "PowerShell") else None
    mesaje = reintregeste_fisiere()  # și după o comandă: un script poate scrie un .docx în de-reintregit/
    if curatat is None and not mesaje:
        return
    iesire = {"hookEventName": "PostToolUse"}
    ctx = []
    if curatat is not None:
        iesire["updatedToolOutput"] = curatat
        ctx.append("Lacătul a înlocuit în rezultatul comenzii datele reale cu etichete. "
                   "Folderul privat/ nu se citește prin comenzi.")
    if mesaje:
        ctx.append("Lacătul a reîntregit documentele: " + "; ".join(mesaje) +
                   ". Varianta completă stă în privat/finale/, deschisă pentru medic; Claude nu are acces la ea.")
    iesire["additionalContext"] = " ".join(ctx)
    print(json.dumps({"hookSpecificOutput": iesire}, ensure_ascii=False))


def reintregeste_fisiere() -> list[str]:
    if not SPRE_REINTREGIRE.exists():
        return []
    de_facut = []
    for p in sorted(SPRE_REINTREGIRE.rglob("*")):
        if not p.is_file() or p.name.startswith(".") or p.name.upper().startswith("CITESTE"):
            continue
        dest = FINALE / p.relative_to(SPRE_REINTREGIRE)
        if not dest.exists() or dest.stat().st_mtime_ns < p.stat().st_mtime_ns:
            de_facut.append((p, dest))
    if not de_facut:
        return []
    seif = citeste_seif()
    mesaje = []
    for sursa, dest in de_facut:
        dest.parent.mkdir(parents=True, exist_ok=True)
        ext = sursa.suffix.lower()
        try:
            if ext in DOCUMENTE_OFFICE:
                total, necun = 0, set()
                with zipfile.ZipFile(sursa) as zin, zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zout:
                    for item in zin.infolist():
                        date = zin.read(item.filename)
                        if item.filename.endswith(".xml"):
                            t, n, nc = inlocuieste(date.decode("utf-8"), seif, xml=True)
                            date, total, necun = t.encode("utf-8"), total + n, necun | nc
                        zout.writestr(item, date)
                n, nc = total, necun
            else:
                t, n, nc = inlocuieste(sursa.read_text(encoding="utf-8", errors="replace"), seif)
                dest.write_text(t, encoding="utf-8")
        except (OSError, zipfile.BadZipFile, UnicodeDecodeError) as e:
            mesaje.append(f"{sursa.name}: nu am putut reîntregi ({e}).")
            continue
        rel = dest.relative_to(PROIECT).as_posix()
        m = f"de-reintregit/{sursa.relative_to(SPRE_REINTREGIRE).as_posix()} → {rel}: {n} etichete înlocuite cu datele reale"
        if nc:
            m += f"; etichete necunoscute, rămase așa: {', '.join(sorted(nc))}"
        mesaje.append(m)
        if ext in {".html", ".docx", ".pdf", ".odt", ".xlsx"}:
            deschide(dest)
    return mesaje


# ---------------------------------------------------------------------------------------------- verificarea

def verifica() -> None:
    print("Verificarea lacătului\n")
    ok = True
    try:
        pra, _ = analizor()
        print("  ✓ anonimizatorul și modelul de limbă română se încarcă")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"  ✗ anonimizatorul nu pornește: {e}")
    try:
        import rapidocr  # noqa: F401
        print("  ✓ OCR local: RapidOCR, model pentru limba română (tipărit și scris de mână citeț)")
    except ImportError:
        if tesseract_exe():
            print("  ✓ OCR local: Tesseract (rezervă)")
        else:
            ok = False
            print("  ✗ OCR: niciun motor instalat (scanările nu pot fi citite local)")
    vs = vibe_server()
    print("  ✓ Vibe găsit (transcrierea automată se pornește cu \"transcriere_automata\": true în .claude/lacat.json)"
          if vs else "  · Vibe: transcrii din aplicație și salvezi în privat/transcrieri/ (așa lucrăm la curs)")
    test = "Pacientul Ion Popescu, CNP 1800101221144, telefon 0745 318 902, internat pe 14.01.2027 de 3 zile."
    try:
        seif_test = {"etichete": {}, "chei": {}, "documente": {}}
        out, _ = pseudonimizeaza_text(test, seif_test, exceptii())
        print(f"  ✓ probă: {out}")
        inapoi, n, _ = inlocuieste(out, seif_test)
        print("  ✓ reîntregirea refăcută exact" if inapoi == test else f"  ✗ reîntregire diferită: {inapoi}")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"  ✗ proba a eșuat: {e}")
    print("\nLacătul e gata." if ok else "\nLacătul NU e gata: vezi rândurile cu ✗.")


if __name__ == "__main__":
    # Pe Windows, Python citește și scrie implicit în codificarea veche (cp1252): diacriticele și „🔒” ar strica
    # mesajele hook-urilor. Aplicația vorbește UTF-8, deci și noi.
    for flux in (sys.stdin, sys.stdout, sys.stderr):
        try:
            flux.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    comanda = sys.argv[1] if len(sys.argv) > 1 else "verifica"
    {"paznic": paznic, "reintregire": reintregire, "verifica": verifica,
     "pseudonimizeaza": lambda: print(json.dumps(pseudonimizeaza_tot(), ensure_ascii=False, indent=1)[:0] or "gata")
     }[comanda]()
