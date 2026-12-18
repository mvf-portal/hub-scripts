#!/usr/bin/env python3
"""Aktualisiert den Studien-Block in index.html mit den neuesten PubMed-Treffern.

Ablauf:
  1. PubMed E-utilities: zwei Abfragen - die neuesten Treffer allgemein und
     zusaetzlich die mit Deutschlandbezug (MeSH/Affiliation), zusammengefuehrt.
  2. Claude-API: Studien auswaehlen, die konkrete Ergebnisse nennen UND auf
     das deutsche Versorgungssystem uebertragbar sind, und auf Deutsch
     zusammenfassen (strukturierte JSON-Ausgabe). Kriterien: thema.py.
  3. Nur den Marker-Block (SNAP_DATE + STUDIES) in index.html ersetzen.

Bricht mit Exit-Code != 0 ab, wenn etwas fehlschlaegt - dann bleibt index.html
unveraendert und der Workflow schlaegt sichtbar fehl (kein kaputter Commit).
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import sys
import time
from zoneinfo import ZoneInfo

import anthropic
import requests

# Alles Themenspezifische steht in thema.py - Suchabfrage, Rollenbeschreibung,
# Auswahlregeln, Anzahl. Diese Datei bleibt in allen Portalen wortgleich; wer
# hier etwas korrigiert, kann es mit vorlage-abgleich.py in die Schwesterportale
# uebernehmen. Wer das Thema aendert, aendert thema.py.
from thema import (ANZAHL_MAX, ANZAHL_MIN, ANZAHL_SOLL, EUROPA_ZUERST, KAPPEN,
                   NCBI_TOOL, POOL_ALLGEMEIN, POOL_EUROPA, SYSTEM, TERM, TERM_DE,
                   USER_TEMPLATE)

# GitHub gibt ein Secret genau so weiter, wie es eingefuegt wurde - mit einem
# angehaengten Zeilenumbruch, wenn beim Einfuegen einer mitkam. httpx weigert
# sich dann, den Kopfzeilenwert zu senden, und der Abbruch erscheint als
# "APIConnectionError: Connection error" - also als Netzproblem, das keines ist.
# Beim Longevity-Portal hat das am 18.08.2026 zwei Laeufe gekostet. Deshalb hier
# einmal abschneiden, statt den Fehler spaeter im Secret zu suchen.
# schluessel() statt os.environ: entfernt BOM und geschuetzte
# Leerzeichen. Ein Anthropic-Schluessel geht genauso als HTTP-Header
# hinaus wie der von Mailchimp und bricht an derselben Stelle.
import portalwerte

_schluessel = portalwerte.schluessel("ANTHROPIC_API_KEY")
if _schluessel:
    os.environ["ANTHROPIC_API_KEY"] = _schluessel

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
MODEL = os.environ.get("MODEL", "claude-haiku-4-5")  # Standard: guenstig; via MODEL-env aenderbar
INDEX = "index.html"

# NCBI bittet bei automatisierten Zugriffen um Tool-Kennung und Kontaktadresse.
# Die Kennung kommt aus thema.py (Repo-Name des jeweiligen Portals).
NCBI_EMAIL = os.environ.get("NCBI_EMAIL", "stegmaier@m-vf.de")

START = "// === STUDIES-BLOCK-START (taeglich 06:00 Uhr von GitHub Actions ersetzt) ==="
END = "// === STUDIES-BLOCK-ENDE ==="
POOLDATEI = "pool-status.json"   # Zwischenstand fuer mailchimp_entwurf.py im selben Lauf;
                                 # bewusst NICHT im Repo, siehe .gitignore
ARCHIVE = "studien-archiv.json"   # Vollstaendige Historie; die Seite laedt sie fuer den Ordner
                                  # "Aeltere Suchergebnisse" nach und blendet die aktuellen aus.

MONTHS = {1: "Jan.", 2: "Feb.", 3: "März", 4: "Apr.", 5: "Mai", 6: "Juni",
          7: "Juli", 8: "Aug.", 9: "Sept.", 10: "Okt.", 11: "Nov.", 12: "Dez."}

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["studies"],
    "properties": {
        "studies": {
            "type": "array",
            # **Hier keine Laengenbegrenzung eintragen.** Am 17.08.2026 nacheinander
            # ausprobiert und beide Male mit HTTP 400 abgelehnt:
            #   minItems -> "values other than 0 or 1 are not supported"
            #   maxItems -> "property 'maxItems' is not supported"
            # Die Anzahl wird deshalb in pick_studies() geregelt, nicht im Schema.
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["journal", "year", "pmid", "titel_original", "title",
                             "sum", "result", "transfer"],
                "properties": {
                    "journal": {"type": "string"},
                    "year": {"type": "string"},
                    "pmid": {"type": "string"},
                    # Englischer Originaltitel, woertlich aus dem Abstract-Block.
                    # Nur zur Kontrolle der PMID - siehe pmid_abgleich().
                    "titel_original": {"type": "string"},
                    "title": {"type": "string"},
                    "sum": {"type": "string"},
                    "result": {"type": "string"},
                    # Kurze Begruendung, warum das Ergebnis auf Deutschland
                    # uebertragbar ist - oder warum nur bedingt.
                    "transfer": {"type": "string"},
                },
            },
        }
    },
}

# Wie lange ein Lauf insgesamt auf PubMed warten darf, und in welchen Schritten.
#
# Bis zum 27.09.2026 waren es drei Versuche mit 5 und 10 Sekunden Pause - nach
# einer Viertelminute gab ein Lauf auf. An diesem Morgen antwortete PubMed von
# 06:20 bis mindestens 06:25 Uhr mit "500 Internal Server Error", und alle
# fuenfzehn Hubs, die der Dirigent nacheinander weckte, starben daran. Erst die
# Laufwache holte sie um 09:46 Uhr nach - an einem Versandtag eine Viertelstunde
# vor Schluss.
#
# Das Budget gilt fuer den ganzen Lauf, nicht je Aufruf: _get() wird mehrmals
# gerufen (zwei Suchen, efetch, esummary), und der Job hat 15 Minuten
# (timeout-minutes im Workflow). Acht Minuten Warten lassen Luft fuer Checkout,
# Modellanfrage und Push. Ist das Budget verbraucht, bekommt jeder weitere
# Aufruf noch seinen ersten Versuch, wartet aber nicht mehr.
PUBMED_PAUSEN = (15, 30, 60, 120, 180)
PUBMED_BUDGET = 8 * 60
_pubmed_gewartet = 0


def _wiederholbar(exc: requests.RequestException) -> bool:
    """Lohnt ein neuer Versuch? Bei Verbindungsfehlern, 429 und 5xx ja.

    Ein anderer 4xx (etwa 414, zu lange Adresse, oder 400) kommt beim zweiten
    Mal genauso zurueck - darauf Minuten zu warten, verschoebe nur den Abbruch.
    """
    antwort = getattr(exc, "response", None)
    if antwort is None:
        return True
    return antwort.status_code == 429 or antwort.status_code >= 500


def _get(path: str, params: dict, timeout: int) -> requests.Response:
    """Abfrage mit Wiederholung - PubMed ist gelegentlich minutenlang nicht erreichbar.

    **POST, nicht GET.** Die Abfrage steht im Rumpf, nicht in der Adresse. Als
    GET scheitert ein langer Suchausdruck mit HTTP 414 (Request-URI Too Long),
    und zwar erst dann, wenn das Portal schon gebaut ist: Am 25.08.2026 ist der
    erste Lauf des Mental-Hubs genau daran gestorben - zwei Listen von
    Majr-Begriffen plus NOT-Block plus Europa-Zusatz ergaben rund 3.000 Zeichen.
    NCBI nimmt fuer esearch, efetch und esummary ausdruecklich POST entgegen;
    die Antwort ist dieselbe. Der Name bleibt `_get`, damit die Aufrufstellen
    unveraendert bleiben - was er tut, steht hier.
    """
    global _pubmed_gewartet
    params = {**params, "tool": NCBI_TOOL, "email": NCBI_EMAIL}
    last: Exception | None = None
    for versuch in range(len(PUBMED_PAUSEN) + 1):
        try:
            r = requests.post(f"{EUTILS}/{path}", data=params, timeout=timeout)
            r.raise_for_status()
            return r
        except requests.RequestException as exc:
            last = exc
            if not _wiederholbar(exc) or versuch == len(PUBMED_PAUSEN):
                break
            wait = min(PUBMED_PAUSEN[versuch], PUBMED_BUDGET - _pubmed_gewartet)
            if wait <= 0:
                print(f"PubMed-Abruf fehlgeschlagen ({exc}); Wartebudget von "
                      f"{PUBMED_BUDGET // 60} Minuten fuer diesen Lauf ist aufgebraucht.")
                break
            print(f"PubMed-Abruf fehlgeschlagen ({exc}); neuer Versuch in {wait}s "
                  f"(bisher {_pubmed_gewartet}s gewartet) ...")
            time.sleep(wait)
            _pubmed_gewartet += wait
    raise RuntimeError(f"PubMed nicht erreichbar: {last}")


# Publikationstypen, die nie in eine Ausgabe gehoeren. Eine Berichtigung
# ("Corrigendum to ...") traegt keine eigenen Ergebnisse; das Modell waehlt sie
# trotzdem, wenn sie im Pool liegt, und schreibt dann Platzhalter in die Felder.
# Am 20.08.2026 im Versorgungsforschungs-Portal passiert (PMID 42617323).
# Der Ausschluss steht hier und nicht im Prompt: Was gar nicht erst im Pool
# liegt, kann auch nicht ausgewaehlt werden.
AUSSCHLUSS = ('NOT ("Published Erratum"[pt] OR "Retraction of Publication"[pt] '
              'OR "Retracted Publication"[pt] OR "Duplicate Publication"[pt])')

# Tierversuche und reine Laborarbeiten gehoeren in keinen Hub - die Leserschaft
# arbeitet in der Versorgung. Am 01.10.2026 stand im Kardio-Newsletter ein
# Mausversuch ("Immune responses following myocardial infarction in aged
# mice") und musste zwanzig Minuten vor dem Versand von Hand heraus.
#
# Zwei Wege, weil einer nicht reicht: Der MeSH-Filter greift nur bei
# verschlagworteten Arbeiten, und die tagesfrischen sind es fast nie - der
# Mausversuch hatte am Versandtag noch kein einziges Schlagwort. Deshalb
# zusaetzlich Titelwoerter. Die gelten NICHT, wenn der Titel zugleich Menschen
# nennt (Mischstudien, Kohorten mit In-vitro-Teil), und "in vitro" gilt nicht
# bei Fertilisation, Reifung, IVF und Diagnostika - das sind Humanstudien.
# "canine" steht bewusst nicht darin: tiergestuetzte Therapie in der
# Psychiatrie ist Versorgung.
#
# Gemessen am 01.10.2026 ueber 365 Tage: Der Filter nimmt je Hub 0 bis 2,8 %
# (Kardio 185 von 6.559, Diabetes 121 von 4.568), in der Titelprobe fast nur
# Tier- und Zellarbeiten. Dahinter stehen zwei weitere Stufen: die Regel im
# Prompt (TIER_REGEL) und die Nachkontrolle in auswahl_pruefen().
TIER_AUSSCHLUSS = (
    'NOT ((animals[mh] NOT humans[mh]) OR ((mice[ti] OR mouse[ti] OR murine[ti] '
    'OR rat[ti] OR rats[ti] OR rodent*[ti] OR zebrafish[ti] OR porcine[ti] '
    'OR swine[ti] OR "animal model"[ti] OR "animal models"[ti] '
    'OR ("in vitro"[ti] NOT (fertili*[ti] OR maturation[ti] OR IVF[ti] OR diagnos*[ti])) '
    'OR "cell line"[ti] OR "cell lines"[ti]) '
    'NOT (human[ti] OR humans[ti] OR patient*[ti] OR adults[ti] OR cohort[ti] '
    'OR women[ti] OR men[ti] OR children[ti])))')


# Beim Nachtrag wird die Abfrage auf EINEN Tag eingeschnuert. Massgeblich ist
# [EDAT] - der Tag, an dem PubMed die Arbeit aufgenommen hat, nicht das
# Publikationsdatum. Genau dieser Tag ist es, den der taegliche Lauf gesehen
# haette: Er sortiert nach `date`, und das ist die Aufnahme. Ueber [DP] zu
# fenstern ergaebe eine andere, nie dagewesene Auswahl.
NACHTRAG_TAG: str | None = None

# Wie viele Studien diesem Lauf noch fehlen, bis ANZAHL_SOLL des Tages erreicht
# ist. 0 heisst: Regellauf, es gilt ANZAHL_SOLL. Ein Wert groesser 0 heisst:
# heute steht schon etwas da, und es wird nur die Luecke gefuellt.
NACHLEGEN: int = 0
# Die Studien, die heute bereits ausgewaehlt wurden. Sie gehoeren beim
# Nachlegen mit auf die Seite, sonst wirft der zweite Lauf die Auswahl des
# ersten herunter.
HEUTE_BEREITS: list[dict] = []


def _fenster(term: str) -> str:
    """Die Abfrage, im Nachtrag auf den Aufnahmetag begrenzt."""
    if not NACHTRAG_TAG:
        return term
    d = NACHTRAG_TAG.replace("-", "/")
    return f'({term}) AND ("{d}"[EDAT] : "{d}"[EDAT])'


# Mitgezaehlt wird, was zwischen PubMed und Ausgabe verlorengeht. Ohne diese
# Zahlen sah der Ausfall vom 26.08.2026 aus wie ein ruhiger Tag: Der Lauf war
# erfolgreich, das Archiv bekam nichts, und niemand konnte sehen, woran es lag.
POOLZAHLEN = {"geholt": 0, "bekannt": 0, "pool": 0, "gewaehlt": 0, "neu": 0}

# Die PMIDs des Pools, aus dem das Modell gewaehlt hat - fuer pmid_abgleich().
POOL_IDS: list[str] = []


def schreibe_poolzahlen() -> None:
    """Legt die Zahlen fuer mailchimp_entwurf.py im Arbeitsverzeichnis ab.

    Bewusst eine eigene Datei und kein Rueckgabewert: Die beiden Skripte
    laufen als getrennte Schritte desselben Workflows, teilen sich aber das
    Verzeichnis. Die Datei wird nicht committet - sie gilt nur fuer diesen Lauf.
    """
    with open(POOLDATEI, "w", encoding="utf-8") as f:
        json.dump({"datum": dt.datetime.now(ZoneInfo("Europe/Berlin")).date().isoformat(),
                   **POOLZAHLEN}, f, ensure_ascii=False, indent=1)


def heute_im_archiv() -> list[dict]:
    """Welche Studien stehen heute schon im Archiv?

    Der zweite Zeitplan (05:30 UTC) ist ein Netz fuer den Fall, dass der erste
    ausgefallen ist - am 27.08.2026 hat GitHub die geplanten Laeufe aller
    dreizehn Repos verschluckt. An normalen Tagen soll er nichts tun: weder
    PubMed fragen noch das Modell, und schon gar nicht die Auswahl des Tages
    neu wuerfeln.

    Bis zum 08.11.2026 fragte diese Funktion nur, OB ueberhaupt etwas von
    heute dasteht. Damit blieb ein duenner Tag duenn: Am 03.11.2026 waehlte
    das Modell im Versorgungsforschungs-Hub aus 53 Kandidaten genau EINE
    Studie, und die drei spaeteren Laeufe desselben Tages meldeten
    "nichts zu tun". Der Lauf galt als erfolgreich, die Seite zeigte einen
    einzigen Eintrag, und niemand konnte es sehen. Deshalb gibt sie jetzt die
    Liste zurueck - gezaehlt wird gegen ANZAHL_SOLL, nicht gegen null.
    """
    try:
        with open(ARCHIVE, encoding="utf-8") as f:
            eintraege = json.load(f)
    except FileNotFoundError:
        return []
    heute = dt.datetime.now(ZoneInfo("Europe/Berlin")).date().isoformat()
    return [e for e in eintraege
            if e.get("aufgenommen") == heute and not e.get("nachtrag")]


def bekannte_pmids() -> set[str]:
    """Was schon einmal ausgeliefert wurde - aus dem Archiv."""
    try:
        with open(ARCHIVE, encoding="utf-8") as f:
            return {e["pmid"] for e in json.load(f)}
    except FileNotFoundError:
        return set()


def _suche(term: str, anzahl: int, bekannt: set[str] | None = None) -> list[str]:
    # **Mehr holen, als in den Pool passt, und das Bekannte herauswerfen.**
    # Das Modell weiss nicht, was gestern schon erschienen ist; es waehlt aus
    # dem Pool jedes Mal die staerksten Arbeiten - und das sind an ruhigen
    # Tagen dieselben wie gestern. Anschliessend wirft das Archiv sie als
    # Doppel weg, und uebrig bleibt eine duenne oder leere Ausgabe. Am
    # 26.08.2026 im Gesundheitskompetenz-Hub gemessen: 34 der 51 Arbeiten im
    # Pool waren neu, geliefert wurden trotzdem null - das Modell hatte
    # sechsmal dieselben Bekannten gewaehlt. Seither sieht es nur noch, was
    # es noch nie gesehen hat.
    faktor = 4 if bekannt else 1
    r = _get(
        "esearch.fcgi",
        {"db": "pubmed", "term": f"({_fenster(term)}) {AUSSCHLUSS} {TIER_AUSSCHLUSS}",
         "sort": "date",
         "retmax": str(min(anzahl * faktor, 200)), "retmode": "json"},
        timeout=30,
    )
    treffer = r.json().get("esearchresult", {}).get("idlist", [])
    POOLZAHLEN["geholt"] += len(treffer)
    if bekannt:
        frisch = [p for p in treffer if p not in bekannt]
        POOLZAHLEN["bekannt"] += len(treffer) - len(frisch)
        if len(frisch) < anzahl and len(treffer) >= anzahl:
            print(f"Nur {len(frisch)} unbekannte von {len(treffer)} Treffern - "
                  f"der Pool faellt entsprechend kleiner aus.")
        treffer = frisch
    return treffer[:anzahl]


def fetch_pubmed() -> str:
    """Zwei Abfragen statt einer, zusammengefuehrt und entdoppelt.

    Die allgemeine Abfrage allein reicht in keinem der Portale. Publiziert wird
    weltweit, mit starkem Uebergewicht der USA und Asiens; die tagesaktuellen
    Neuaufnahmen sind entsprechend dominiert. Fuer eine deutsche Leserschaft
    zaehlt aber, was in einem vergleichbaren Versorgungs- und Rechtsrahmen gilt.

    Deshalb stellt die Europa-Abfrage die MEHRHEIT des Pools und steht vorn:
    Ein Sprachmodell gewichtet, was es zuerst liest. Die Groessen stehen in
    thema.py (POOL_EUROPA, POOL_ALLGEMEIN).

    Beide Abfragen liefern seit dem 26.08.2026 nur Arbeiten, die noch nicht im
    Archiv stehen - siehe _suche(). Der Pool ist damit immer so gross wie
    bestellt, aber garantiert frisch.
    """
    bekannt = bekannte_pmids()
    europa = _suche(TERM_DE, POOL_EUROPA, bekannt)
    allgemein = _suche(TERM, POOL_ALLGEMEIN, bekannt)
    # Reihenfolge: in der Regel erst Europa, dann der Rest der weltweit neuesten.
    # Wer das umdreht, bekommt eine Auswahl ohne Bezug zu hiesigen Verhaeltnissen
    # - im Klima-Portal nachgewiesen. EUROPA_ZUERST steht in thema.py, weil das
    # Versorgungsforschungs-Portal es seit jeher andersherum haelt.
    if EUROPA_ZUERST:
        ids = europa + [p for p in allgemein if p not in europa]
    else:
        ids = allgemein + [p for p in europa if p not in allgemein]
    POOLZAHLEN["pool"] = len(ids)
    POOL_IDS[:] = ids
    if not ids:
        raise RuntimeError("esearch lieferte keine PMIDs")
    print(f"{len(europa)} mit Europa-/Deutschlandbezug, {len(allgemein)} weltweit, "
          f"zusammengefuehrt {len(ids)} Kandidaten "
          f"({'Europa zuerst' if EUROPA_ZUERST else 'weltweit zuerst'}).")
    r2 = _get(
        "efetch.fcgi",
        {"db": "pubmed", "id": ",".join(ids), "rettype": "abstract", "retmode": "text"},
        timeout=60,
    )
    return r2.text


MONATE_NUM = {"Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
               "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12}


def _datum_teile(roh: str) -> tuple[int, str]:
    """PubMed-Datum -> (Genauigkeit, deutsche Schreibweise).

    Genauigkeit 3 = Tag, 2 = Monat, 1 = Jahr, 0 = unbrauchbar.
    """
    if not roh:
        return (0, "")
    m = re.match(r"^(\d{4})(?:\s+([A-Za-z]{3})[a-z]*)?(?:\s+(\d{1,2}))?", roh.strip())
    if not m:
        return (0, "")
    jahr, mon, tag = m.group(1), m.group(2), m.group(3)
    if mon and mon[:3] in MONATE_NUM:
        nr = MONATE_NUM[mon[:3]]
        if tag:
            return (3, f"{int(tag):02d}.{nr:02d}.{jahr}")
        return (2, f"{MONTHS[nr]} {jahr}")
    return (1, jahr)


def _sortschluessel(e: dict) -> str:
    """ISO-Datum zum Sortieren - aus den Rohfeldern, nicht aus dem Anzeigetext.

    Fehlt der Tag, wird der 1. angenommen: nur zum Sortieren, angezeigt wird
    weiterhin die unvollstaendige Angabe.
    """
    for feld in ("epubdate", "pubdate"):
        m = re.match(r"^(\d{4})(?:\s+([A-Za-z]{3}))?(?:\s+(\d{1,2}))?", (e.get(feld) or "").strip())
        if m:
            jahr = m.group(1)
            mon = MONATE_NUM.get((m.group(2) or "")[:3], 0)
            tag = int(m.group(3) or 1)
            if mon:
                return f"{jahr}-{mon:02d}-{tag:02d}"
    return (e.get("sortpubdate") or "").replace("/", "-")[:10]


def fetch_meta(pmids: list[str]) -> dict[str, dict]:
    """Journal, Jahr, Autor und Publikationsdatum ueber esummary holen.

    Bewusst nicht vom Sprachmodell erraten lassen: Das sind harte Fakten.
    sortpubdate wird ignoriert - PubMed setzt dort bei reinen Monatsangaben
    den 1. ein, was einen Tag vortaeuschen wuerde. Genommen wird die
    genaueste ECHTE Angabe aus pubdate und epubdate.

    **Das Journal gehoert unbedingt hierher, nicht in die Modellantwort.** Beim
    ersten Lauf dieses Portals am 17.08.2026 stand ueber einer Studie aus
    NPJ Prim Care Respir Med der Name Nat Commun, und aus Qual Life Res wurde
    das ausgeschriebene Quality of Life Research. Beides plausibel, beides
    falsch: Der Abstract-Block nennt das Journal nur in der Kopfzeile, und ein
    Sprachmodell ergaenzt dort bereitwillig, was haeufig vorkommt. Eine falsche
    Quellenangabe ist in einem Rechercheportal der teuerste aller kleinen
    Fehler - sie macht die Studie unauffindbar und das Portal unglaubwuerdig.
    """
    r = _get("esummary.fcgi",
             {"db": "pubmed", "retmode": "json", "id": ",".join(pmids)},
             timeout=60)
    roh = r.json().get("result", {})
    aus: dict[str, dict] = {}
    for pmid in pmids:
        e = roh.get(pmid)
        if not e or "error" in e:
            continue
        namen = e.get("authors") or []
        erster = e.get("sortfirstauthor") or (namen[0]["name"] if namen else "")
        autor = f"{erster} et al." if erster and len(namen) > 1 else erster
        genauigkeit, datum = max(_datum_teile(e.get("pubdate", "")),
                                 _datum_teile(e.get("epubdate", "")),
                                 key=lambda x: x[0])
        # Tag, an dem PubMed den Eintrag aufgenommen hat. Danach waehlt esearch
        # aus - er liegt oft Wochen nach dem Erscheinen und erklaert, warum die
        # Publikationsdaten springen.
        aufnahme = ""
        for h in e.get("history", []):
            if h.get("pubstatus") == "entrez":
                d = h.get("date", "")[:10].split("/")
                if len(d) == 3:
                    aufnahme = f"{d[2]}.{d[1]}.{d[0]}"
                break
        # Die DOI steht in derselben Antwort, im Feld articleids. Sie kostet
        # also keinen zusaetzlichen Abruf und kein NCBI-Kontingent. 99,0
        # Prozent der Studien fuehren eine (Stichprobe 200 aus 8.231 PMIDs,
        # Saat 20261201, gemessen am 01.12.2026 von der Sitzung Augenheilkunde,
        # nachgerechnet mit eigener Saat).
        #
        # Genommen wird nur, was als idtype "doi" ausgewiesen ist UND mit 10.
        # beginnt. Das Feld pii traegt bei manchen Verlagen denselben Wert,
        # bei anderen eine Hausnummer wie 00006982-990000000-01604, und eine
        # falsche DOI fuehrt den Leser auf eine fremde Arbeit. Dieselbe Falle
        # in anderer Gestalt: PubMed nennt als Registernamen oft
        # ClinicalTrials.gov, auch wenn die Nummer eine DRKS-Nummer ist.
        # Verlaesslich ist das Praefix, nie der Name des Feldes daneben.
        doi = ""
        for a in e.get("articleids", []):
            if a.get("idtype") == "doi":
                wert = str(a.get("value") or "").strip().rstrip(".")
                if wert.startswith("10."):
                    doi = wert
                break
        # Publikationsart und Erratum, Peters Anweisung vom 02.12.2026. Beides
        # liegt in DERSELBEN Antwort wie Journal, Autor und DOI, in pubtype und
        # references. Kein zusaetzlicher Abruf, kein NCBI-Kontingent.
        #
        # pubtype wird UNGEFILTERT uebernommen. Die Versuchung ist, "Journal
        # Article" und die Research-Support-Zeilen wegzuwerfen, weil sie nichts
        # sagen. Gemessen am 02.12.2026 kostet die ganze Liste 30,4 Zeichen je
        # Studie, hochgerechnet 268 KiB ueber 9.018 Studien in zwanzig
        # Archiven, also rund 13 KiB je Archiv. Gefiltert waeren es 86 KiB,
        # aber 134 von 200 Studien trugen dann GAR KEINE Art mehr, und welche
        # Art nichts sagt, waere unsere Wertung und nicht die der Quelle. Fuer
        # 182 KiB behalten wir die Angabe, wie NLM sie indexiert hat.
        #
        # In pubtype steht auch das Studiendesign aus der Quelle, von NLM von
        # Hand indexiert: in der Probe 11 Observational Study, 8 Systematic
        # Review, 7 Randomized Controlled Trial, 6 Meta-Analysis. Das ist die
        # Angabe, die pick_studies() bisher dem Sprachmodell ueberlaesst -
        # dieselbe Lehre wie beim Journal weiter oben.
        arten = [str(x) for x in (e.get("pubtype") or []) if x]

        # references traegt vier reftype-Werte, und sie zeigen in
        # VERSCHIEDENE Richtungen. "Erratum in" und "Comment in" heissen: zu
        # DIESER Arbeit ist etwas erschienen. "Comment on" und "Update of"
        # heissen das Gegenteil, die Arbeit IST der Kommentar oder die
        # Berichtigung. Wer beides in einen Topf wirft, haengt einer Studie
        # eine Berichtigung an, die sie selbst ist.
        #
        # Ein Erratum ist KEINE Ruecknahme. Oft ist es eine berichtigte
        # Autorenangabe. Im Bestand vom 02.12.2026 trug keine einzige Arbeit
        # ein "Retraction in", gemessen ueber beide NCBI-Schnittstellen.
        # Deshalb wird hier nur vermerkt, nie ausgeschlossen.
        #
        # ACHTUNG, DAS FELD REIFT NACH. Am Aufnahmetag ist ein Erratum oft
        # noch nicht eingetragen. Wer die Zahl aktuell haelt, muss spaetere
        # Laeufe darueberlaufen lassen, einmaliges Erfassen genuegt nicht.
        errata = []
        for ref in (e.get("references") or []):
            if ref.get("reftype") != "Erratum in":
                continue
            errata.append({k: str(ref.get(k) or "")
                           for k in ("refsource", "pmid") if ref.get(k)})

        # doi, pubtype und errata werden IMMER gesetzt, auch leer. Eine leere
        # Angabe sagt "nachgesehen und nichts gefunden", ein fehlender
        # Schluessel sagt "nie nachgesehen". Bei Angaben, die nachreifen, ist
        # das der Unterschied zwischen einer Auskunft und einer Vermutung -
        # und doi_nachtragen.py entscheidet genau daran, wem noch etwas fehlt.
        #
        # Bis zum 18.12.2026 standen die drei nur bei Inhalt da. Im Archiv ist
        # dadurch nichts falsch geworden: update_archive() und build_block()
        # setzen beide ihren eigenen leeren Standardwert, und auch die
        # Notbesetzung beim Aufruf weiter unten fuehrt alle drei. Die Luecke
        # lag allein im Rueckgabewert dieser Funktion, und sie zwang jeden,
        # der ihn benutzt, denselben Standardwert noch einmal zu setzen. Wer
        # das an einer vierten Stelle vergessen haette, haette es nicht
        # gemerkt - und bei einer Angabe, die nachreift, faellt der
        # Unterschied erst beim naechsten Nachtrag auf.
        eintrag = {"author": autor, "pubdate": datum,
                   "added": aufnahme, "_sort": _sortschluessel(e),
                   "doi": doi, "pubtype": arten, "errata": errata}
        # source ist die von PubMed gefuehrte Journal-Abkuerzung. Nur setzen,
        # wenn sie wirklich da ist - sonst bliebe die Angabe leer, und eine
        # ungefaehre Angabe ist immer noch besser als gar keine.
        if e.get("source"):
            eintrag["journal"] = e["source"]
        jahr = (datum or "")[-4:]
        if jahr.isdigit():
            eintrag["year"] = jahr
        aus[pmid] = eintrag
    print(f"Metadaten zu {len(aus)}/{len(pmids)} PMIDs geladen.")
    return aus


def _studien_im_text(resp) -> bool:
    """Enthaelt die Antwort mindestens eine Studie? Unlesbares zaehlt als ja -
    das soll weiter unten an json.loads sichtbar scheitern, nicht hier."""
    try:
        text = next(b.text for b in resp.content if b.type == "text")
        return bool(json.loads(text).get("studies"))
    except Exception:  # noqa: BLE001
        return True


def pick_studies(abstracts: str, zusatz: str = "") -> list[dict]:
    client = anthropic.Anthropic()
    # Nur strukturierte Ausgabe erzwingen (kein effort/thinking), damit es auch
    # mit guenstigen Modellen wie claude-haiku-4-5 laeuft (die effort/thinking
    # nicht unterstuetzen).
    # Drei Versuche - aus demselben Grund wie beim PubMed-Abruf in _get().
    #
    # Ein einziger Aussetzer hat hier zweimal einen ganzen Lauf beendet: am
    # 30.08.2026 im NCD-Hub mit einem 500er, am 03.09.2026 im Impf-Hub mit
    # einem 400er ("Invalid request data"). Beide Male lief derselbe Zuschnitt
    # kurz darauf anstandslos durch - beim Impf-Hub sogar mit genau denselben
    # 53 Kandidaten. Es war also kein Fehler in der Anfrage.
    #
    # Wiederholt wird deshalb bei JEDEM API-Fehler, auch bei 400. Das SDK
    # selbst nimmt nur 5xx und 429 noch einmal; ein 400 gilt ihm als Schuld des
    # Aufrufers, und normalerweise ist das richtig. Hier ist die Erfahrung eine
    # andere, und der Preis liegt bei fuenfzehn Sekunden: Ist die Anfrage
    # wirklich fehlerhaft, scheitern alle drei Versuche und der Fehler steht
    # unveraendert im Protokoll.
    #
    # Abgeschnittene Antworten zaehlen ebenfalls als Fehlversuch. Am
    # 03.10.2026 endete die Antwort im NCD-Hub nach 20.368 Zeichen mitten
    # in einer Zeichenkette - die Grenze von 8.000 Tokens war erreicht,
    # vermutlich weil das Modell weit mehr als sechs Studien lieferte (das
    # Schema laesst keine Laengenbegrenzung zu, siehe SCHEMA). json.loads
    # brach mit "Unterminated string" ab, der ganze Lauf mit ihm. Deshalb
    # mehr Spielraum und bei stop_reason "max_tokens" ein neuer Versuch;
    # gekappt wird danach ohnehin auf ANZAHL_SOLL.
    letzter: Exception | None = None
    resp = None
    leer_wiederholt = False
    for versuch in range(3):
        try:
            resp = client.messages.create(
                model=MODEL,
                max_tokens=16000,
                output_config={"format": {"type": "json_schema", "schema": SCHEMA}},
                system=SYSTEM,
                messages=[{"role": "user",
                           "content": USER_TEMPLATE.format(abstracts=abstracts)
                                      + TIER_REGEL + HERKUNFT_REGEL + zusatz}],
            )
            if resp.stop_reason == "max_tokens":
                letzter = RuntimeError("Antwort an der Token-Grenze abgeschnitten")
                print(f"Modellantwort abgeschnitten (stop_reason max_tokens, "
                      f"{resp.usage.output_tokens} Tokens); neuer Versuch ...")
                resp = None
                continue
            # Eine leere Auswahl wird EINMAL neu angefragt. Am 15.10.2026
            # waehlte das Modell im Impf-Hub aus 43 Kandidaten keine einzige
            # Studie; der Lauf brach ab, die spaeteren Laeufe mit demselben
            # Pool fanden welche - aber erst nach 10:00, und der Newsletter
            # fiel aus. Bleibt auch der zweite Versuch leer, bricht der Lauf
            # wie bisher unten ab ("Unerwartete Studienanzahl: 0").
            if not leer_wiederholt and not _studien_im_text(resp):
                leer_wiederholt = True
                print("Modell hat keine Studie ausgewählt; einmal neu angefragt ...")
                resp = None
                continue
            break
        except anthropic.APIError as exc:
            letzter = exc
            if versuch < 2:
                wart = 5 * (versuch + 1)
                print(f"Modellaufruf fehlgeschlagen ({exc}); neuer Versuch in {wart}s ...")
                time.sleep(wart)
    if resp is None:
        raise RuntimeError(f"Modell nicht erreichbar: {letzter}") from letzter
    text = next(b.text for b in resp.content if b.type == "text")
    studies = json.loads(text)["studies"]
    # Das Modell liefert alle Felder als Text - und schreibt gelegentlich ein
    # Leerzeichen davor. Am 15.09.2026 im Kardio-Hub: sechs PMIDs kamen als
    # " 42726202" statt "42726202". Der Schaden reichte weit ueber die Optik
    # hinaus:
    #   - Der Torwaechter verwarf sie mit "PMID ist keine Zahl" - isdigit()
    #     prueft ohne strip(). Vier brauchbare Studien fielen aus der Ausgabe.
    #   - Die Dublettenpruefung in update_archive() vergleicht auf das Zeichen
    #     genau. " 42677938" galt als neu, obwohl "42677938" schon im Archiv
    #     stand - zwei Studien doppelt.
    #   - Im RSS-Feed standen eine kaputte PubMed-Adresse und eine kaputte
    #     GUID. An der GUID erkennt Mailchimps RSS-Versand, was schon
    #     hinausging; "pmid- 42677938" und "pmid-42677938" sind zwei
    #     verschiedene, dieselbe Studie waere zweimal verschickt worden.
    #
    # Hier laeuft alles einmal durch. Deshalb wird hier bereinigt und nicht an
    # den drei Stellen, an denen es wehtat.
    for s in studies:
        for feld, wert in s.items():
            if isinstance(wert, str):
                s[feld] = wert.strip()
    # Zu viele ist kein Grund abzubrechen: Die Auswahl ist nach Relevanz
    # geordnet, die vorderen sechs sind brauchbar. Am 17.08.2026 lieferte das
    # Modell trotz "waehle GENAU 6" neun Stueck - und weil das Schema keine
    # Laengenbegrenzung zulaesst (siehe SCHEMA), wird hier gekappt.
    if len(studies) > ANZAHL_MAX:
        if not KAPPEN:
            raise RuntimeError(f"Unerwartete Studienanzahl: {len(studies)}")
        print(f"{len(studies)} Studien geliefert - auf die ersten {ANZAHL_SOLL} gekuerzt.")
        studies = studies[:ANZAHL_SOLL]
    # Beim Nachlegen wird nur die Luecke des Tages gefuellt. Ohne diese zweite
    # Kappung brachte ein Nachlege-Lauf volle ANZAHL_SOLL mit, und ein Tag mit
    # einer schwachen ersten Auswahl haette am Abend zwoelf Studien gehabt.
    if NACHLEGEN and len(studies) > NACHLEGEN:
        print(f"Nachlegen: von {len(studies)} gewaehlten werden {NACHLEGEN} "
              f"uebernommen, mehr fehlt dem Tag nicht.")
        studies = studies[:NACHLEGEN]
    # Zu wenige dagegen heisst, dass etwas grundsaetzlich schieflief - dann
    # lieber sichtbar scheitern als eine duenne Auswahl veroeffentlichen.
    if len(studies) < ANZAHL_MIN:
        raise RuntimeError(f"Unerwartete Studienanzahl: {len(studies)}")
    POOLZAHLEN["gewaehlt"] = len(studies)
    return studies


# Am 01.10.2026 kamen im Kardio-Hub alle sechs Studien auf Englisch zurueck -
# Titel, Zusammenfassung, Ergebnis, Uebertragbarkeit; nur die Dezimalkommas
# waren deutsch. Der Prompt verlangt Deutsch, die sieben Tage davor waren
# deutsch: ein Ausrutscher des Modells. Der Torwaechter hat den Versand
# gestoppt, aber erst NACH dem Commit - die englischen Eintraege standen da
# schon auf der Seite und im Archiv, und das Archiv sperrte die sechs Studien
# zugleich fuer jeden Neulauf.
#
# Deshalb wird hier geprueft, bevor irgendetwas geschrieben wird, und zwar mit
# derselben Erkennung wie im Torwaechter (gleiche Woerter, gleiche Schwelle) -
# sonst urteilten zwei Stellen verschieden ueber dieselbe Studie.
DEUTSCH_NACHDRUCK = (
    "\n\nACHTUNG: Ein vorheriger Versuch hat title, sum, result und transfer auf "
    "Englisch geliefert. Schreibe diese Felder AUSSCHLIESSLICH auf Deutsch - "
    "nur etablierte Fachbegriffe bleiben englisch.")


def auswahl_auf_deutsch(abstracts: str) -> list[dict]:
    """pick_studies() mit Sprachpruefung und hoechstens einem zweiten Versuch.

    Bleibt auch der zweite Versuch teilweise englisch, wird der bessere der
    beiden genommen und das Englische herausgenommen - mit Zahl im Protokoll.
    Reicht der Rest nicht fuer ANZAHL_MIN, scheitert der Lauf sichtbar: Seite
    und Archiv bleiben unberuehrt, und die Laufwache stoesst spaeter neu an.
    """
    from torwaechter import ENGLISCH_SCHWELLE, _englisch

    def englische(studien: list[dict]) -> list[dict]:
        return [s for s in studien if _englisch(s) >= ENGLISCH_SCHWELLE]

    erste = pick_studies(abstracts)
    eng = englische(erste)
    if not eng:
        return erste
    print(f"Sprachpruefung: {len(eng)} von {len(erste)} Studien auf Englisch "
          f"({', '.join(s['pmid'] for s in eng)}) - frage einmal neu an.")
    zweite = pick_studies(abstracts, DEUTSCH_NACHDRUCK)
    eng2 = englische(zweite)
    if not eng2:
        print(f"Sprachpruefung: zweiter Versuch deutsch ({len(zweite)} Studien).")
        return zweite
    beste, rest_eng = (zweite, eng2) if len(eng2) <= len(eng) else (erste, eng)
    deutsch = [s for s in beste if s not in rest_eng]
    print(f"Sprachpruefung: auch der zweite Versuch hat {len(eng2)} englische "
          f"Studie(n); genommen wird der Versuch mit weniger, "
          f"{len(rest_eng)} englische fallen heraus, {len(deutsch)} bleiben.")
    if len(deutsch) < ANZAHL_MIN:
        raise RuntimeError("Studienauswahl zweimal auf Englisch - nichts geschrieben.")
    POOLZAHLEN["gewaehlt"] = len(deutsch)
    return deutsch


# Zweite Stufe gegen Tierversuche (die erste ist TIER_AUSSCHLUSS in der
# Abfrage): Was durch den Titelfilter rutscht, weil der Titel das Versuchstier
# nicht nennt, steht meist im Abstract - das liest nur das Modell.
TIER_REGEL = (
    "\n\nAUSSCHLUSS: Waehle KEINE Tierversuche (Maus, Ratte, andere Versuchstiere), "
    "keine reinen Labor-, Zell- oder In-vitro-Arbeiten und keine praeklinischen "
    "Mechanismusstudien. Die Leserschaft arbeitet in der Versorgung von Menschen.")

# Zwei Fehler, die am 11.10.2026 bei einer Pruefung aller 4.224 Archiveintraege
# gegen PubMed auffielen:
#
# 1. Das Land im Titel. Aus einer daenischen Registerstudie wurde "...: Deutschland",
#    aus einer italienischen Konsensarbeit eine "Implementierungs-Roadmap fuer
#    Deutschland" (beide Kardio), aus Schweden die Schweiz (KI-Hub). Das Modell
#    hatte den Uebertragbarkeitshinweis in den Titel gezogen - der Prompt
#    verlangt die Einordnung fuer Deutschland, und sie landete im falschen Feld.
#
# 2. Die PMID. Deutscher Text und PMID gehoerten zu verschiedenen Arbeiten: Unter
#    "Raeumliche Erreichbarkeit stationaerer Hospize in Deutschland" stand die ID
#    einer chinesischen Multimorbiditaetskohorte. fetch_meta() holt Journal und
#    Jahr zur PMID - und machte die falsche Zuordnung damit unsichtbar, denn auch
#    der Torwaechter prueft nur, ob Journal und PMID zusammenpassen, und das tun
#    sie dann immer. Abhilfe: Das Modell schreibt den Originaltitel ab, und
#    pmid_abgleich() vergleicht ihn mit dem PubMed-Titel zur genannten PMID.
HERKUNFT_REGEL = (
    "\n\nHERKUNFT UND PMID: Nenne im deutschen Titel ein Land nur, wenn die Studie "
    "dort durchgefuehrt wurde oder ihre Daten von dort stammen. Die Einordnung fuer "
    "Deutschland gehoert AUSSCHLIESSLICH in transfer, nie in title. "
    "Schreibe in titel_original den englischen Originaltitel der Arbeit WOERTLICH ab, "
    "so wie er im Abstract-Block steht, und nimm als pmid die Nummer aus der Zeile "
    "'PMID:' DESSELBEN Blocks.")


def _titelwoerter(t: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]{3,}", (t or "").lower()))


def _aehnlich(a: str, b: str) -> float:
    wa, wb = _titelwoerter(a), _titelwoerter(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


PMID_SCHWELLE = 0.5


def pmid_abgleich(studies: list[dict]) -> list[dict]:
    """Prueft, ob die PMID zu der Arbeit gehoert, die das Modell zusammengefasst hat.

    Massstab ist der abgeschriebene Originaltitel. Passt er nicht zum PubMed-Titel
    der genannten PMID, wird im Pool die Arbeit gesucht, zu der er passt, und die
    PMID ersetzt. Findet sich keine, faellt die Studie heraus - eine Zusammenfassung
    unter fremder Nummer ist schlimmer als eine Studie weniger.
    """
    ids = list(dict.fromkeys(POOL_IDS + [s["pmid"] for s in studies if s["pmid"].isdigit()]))
    titel: dict[str, str] = {}
    for i in range(0, len(ids), 200):
        r = _get("esummary.fcgi",
                 {"db": "pubmed", "retmode": "json", "id": ",".join(ids[i:i + 200])},
                 timeout=60)
        for pm, e in r.json().get("result", {}).items():
            if isinstance(e, dict) and e.get("title"):
                titel[pm] = e["title"]
    behalten = []
    for s in studies:
        orig = s.pop("titel_original", "")
        if _aehnlich(orig, titel.get(s["pmid"], "")) >= PMID_SCHWELLE:
            behalten.append(s)
            continue
        beste, wert = None, 0.0
        for pm in POOL_IDS:
            w = _aehnlich(orig, titel.get(pm, ""))
            if w > wert:
                beste, wert = pm, w
        if beste and wert >= PMID_SCHWELLE:
            print(f"PMID-Abgleich: {s['pmid']} passt nicht zu '{orig[:70]}' - "
                  f"ersetzt durch {beste} (Uebereinstimmung {wert:.2f}).")
            s["pmid"] = beste
            behalten.append(s)
        else:
            print(f"PMID-Abgleich: {s['pmid']} passt nicht zu '{orig[:70]}', "
                  f"im Pool keine passende Arbeit - Studie herausgenommen.")
    if len(behalten) < ANZAHL_MIN:
        raise RuntimeError("Nach dem PMID-Abgleich bleibt zu wenig - nichts geschrieben.")
    # Doppelte PMIDs nach einer Ersetzung: die erste behalten.
    gesehen: set[str] = set()
    eindeutig = [s for s in behalten if not (s["pmid"] in gesehen or gesehen.add(s["pmid"]))]
    POOLZAHLEN["gewaehlt"] = len(eindeutig)
    return eindeutig

# Dritte Stufe: Nachkontrolle der deutschen Ausgabe. Gleiche Ausnahme wie in
# der Abfrage - nennt der Text zugleich Menschen, bleibt die Studie.
#
# "praeklinisch" steht bewusst NICHT darin: Im deutschen Rettungswesen heisst
# es "vor dem Krankenhaus". Gegen alle 2.559 Archiveintraege gemessen
# (01.10.2026) haette es eine Schlaganfall-Erkennung im Rettungsdienst und eine
# Reanimationsstudie aus dem deutschen Register herausgeworfen - beides
# Versorgungsforschung. Ohne das Wort bleiben 12 Treffer, alle Tier- oder
# Laborarbeiten.
TIER_WORTE = re.compile(
    r"\b(Maus|Mäuse|Mäusen|murin\w*|Ratte|Ratten|"
    r"Nagetier\w*|Zebrafisch\w*|Tiermodell\w*|Tierversuch\w*|tierexperimentell\w*|"
    r"in vitro|In-vitro-\w+|Zelllinie\w*|Zellkultur\w*)", re.I)
MENSCH_WORTE = re.compile(
    r"\b(Patient\w*|Mensch\w*|Erwachsene\w*|Kohorte\w*|Frauen|Männer\w*|Kinder\w*|"
    r"Proband\w*|Teilnehmer\w*|Versicherte\w*|Humanstudie\w*)", re.I)


def ist_tierversuch(s: dict) -> bool:
    text = f"{s.get('title', '')} {s.get('sum', '')}"
    return bool(TIER_WORTE.search(text)) and not MENSCH_WORTE.search(text)


def auswahl_pruefen(abstracts: str) -> list[dict]:
    """Sprachpruefung, dann Tierversuche heraus - beides vor dem Schreiben."""
    studies = auswahl_auf_deutsch(abstracts)
    tier = [s for s in studies if ist_tierversuch(s)]
    if not tier:
        return studies
    rest = [s for s in studies if s not in tier]
    print(f"Tierversuch-Kontrolle: {len(tier)} herausgenommen "
          f"({', '.join(s['pmid'] + ' ' + s['title'][:60] for s in tier)}), "
          f"{len(rest)} bleiben.")
    if len(rest) < ANZAHL_MIN:
        raise RuntimeError("Nach der Tierversuch-Kontrolle bleibt nichts - nichts geschrieben.")
    POOLZAHLEN["gewaehlt"] = len(rest)
    return rest


def build_block(studies: list[dict], status: str = "neu") -> str:
    now = dt.datetime.now(ZoneInfo("Europe/Berlin"))
    snap = f"{now.day}. {MONTHS[now.month]} {now.year}, {now:%H:%M} Uhr"

    def js(v: str) -> str:
        """Sicheres JS-String-Literal MIT HTML-Escaping.

        Zwei Ebenen muessen stimmen: index.html setzt die Werte per innerHTML ein,
        deshalb wird zuerst HTML-maskiert (& < >), damit ein Zeichen wie < im
        generierten Text das Markup nicht zerlegt. json.dumps erzeugt danach ein
        gueltiges JS-Literal (Anfuehrungszeichen, Backslashes, Zeilenumbrueche).
        """
        return json.dumps(html.escape(v, quote=False), ensure_ascii=False)

    def jsl(werte) -> str:
        """Dasselbe fuer eine Liste von Zeichenketten, als JS-Array."""
        return ("[" + ", ".join(js(str(x)) for x in (werte or []) if x) + "]")

    items = []
    for s in studies:
        items.append(
            "  {\n"
            f"    journal:{js(s['journal'])}, year:{js(s['year'])}, pmid:{js(s['pmid'])},\n"
            f"    author:{js(s.get('author', ''))}, pubdate:{js(s.get('pubdate', ''))},\n"
            f"    added:{js(s.get('added', ''))}, doi:{js(s.get('doi', ''))},\n"
            # Listen gehen NICHT durch js(). Das escapt HTML in einer
            # Zeichenkette und wuerde aus einer Liste den Text
            # "['Letter']" machen, also ein JS-Literal mit einer
            # Zeichenkette statt eines Arrays. jsl() nimmt jeden Eintrag
            # einzeln.
            f"    pubtype:{jsl(s.get('pubtype'))}, "
            f"errata:{jsl([e.get('refsource', '') for e in (s.get('errata') or [])])},\n"
            f"    title:{js(s['title'])},\n"
            f"    sum:{js(s['sum'])},\n"
            f"    result:{js(s['result'])},\n"
            f"    transfer:{js(s.get('transfer', ''))}\n"
            "  }"
        )
    # SNAP_DATE wird per textContent gesetzt, nicht per innerHTML -> kein HTML-Escaping.
    return (
        f"{START}\n"
        f"const SNAP_DATE = {json.dumps(snap, ensure_ascii=False)};\n"
        # "neu" = die Auswahl hat sich geaendert, "unveraendert" = der Lauf lief,
        # PubMed hatte aber nichts Neues. Die Seite unterscheidet das vom
        # technischen Ausfall - dann bleibt SNAP_DATE einfach alt stehen.
        f"const SNAP_STATUS = {json.dumps(status, ensure_ascii=False)};\n"
        "const STUDIES = [\n"
        + ",\n".join(items)
        + ",\n];\n"
        f"{END}"
    )


def update_archive(studies: list[dict]) -> int:
    """Nimmt die aktuellen Studien ins Archiv auf. Rueckgabe: Gesamtzahl im Archiv.

    Dedupliziert ueber die PMID; das zuerst gesehene Aufnahmedatum bleibt erhalten,
    damit eine Studie nicht bei jedem Lauf nach vorne rutscht.
    """
    try:
        with open(ARCHIVE, encoding="utf-8") as f:
            entries = json.load(f)
    except FileNotFoundError:
        entries = []

    known = {e["pmid"] for e in entries}
    # Im Nachtrag traegt der Eintrag den nachgetragenen Tag, nicht den Tag des
    # Laufs. Sonst rutschte ein Bestand von Wochen als "heute aufgenommen" in
    # die Sortierung - und in den offenen Bestand des Newsletters.
    heute = NACHTRAG_TAG or dt.datetime.now(ZoneInfo("Europe/Berlin")).strftime("%Y-%m-%d")
    neu = 0
    for s in studies:
        if s["pmid"] in known:
            continue
        eintrag = {
            "pmid": s["pmid"], "journal": s["journal"], "year": s["year"],
            "author": s.get("author", ""), "pubdate": s.get("pubdate", ""),
            "added": s.get("added", ""),
            "doi": s.get("doi", ""),
            # Beide als Liste, auch wenn sie leer ist. Eine leere Liste sagt
            # "nachgesehen und nichts gefunden", ein fehlender Schluessel sagt
            # "nie nachgesehen". Bei einem Feld, das nachreift, ist das der
            # Unterschied zwischen einer Auskunft und einer Vermutung.
            "pubtype": s.get("pubtype") or [],
            "errata": s.get("errata") or [],
            "transfer": s.get("transfer", ""),
            "title": s["title"], "sum": s["sum"], "result": s["result"],
            "aufgenommen": heute,
        }
        if NACHTRAG_TAG:
            # Das Kennzeichen ist keine Formalie: Es haelt den Nachtrag aus dem
            # Newsletter heraus (mailchimp_entwurf.py) und sagt im Archiv
            # ehrlich, dass diese Auswahl spaeter entstanden ist und an jenem
            # Tag nie verschickt wurde.
            eintrag["nachtrag"] = True
        entries.append(eintrag)
        known.add(s["pmid"])
        neu += 1

    entries.sort(key=lambda e: (e["aufgenommen"], e["pmid"]), reverse=True)
    with open(ARCHIVE, "w", encoding="utf-8") as f:
        json.dump(entries, f, ensure_ascii=False, indent=1)
    POOLZAHLEN["neu"] = neu
    schreibe_poolzahlen()
    print(f"Archiv: {neu} neu, {len(entries)} gesamt. "
          f"(Pool {POOLZAHLEN['pool']} aus {POOLZAHLEN['geholt']} Treffern, "
          f"{POOLZAHLEN['bekannt']} davon bereits im Archiv.)")
    return len(entries)


def main() -> int:
    global NACHTRAG_TAG, NACHLEGEN, HEUTE_BEREITS
    a = argparse.ArgumentParser(description="Studienauswahl des Tages")
    a.add_argument("--nachtrag", metavar="JJJJ-MM-TT",
                   help="Auswahl fuer einen zurueckliegenden Aufnahmetag nachholen. "
                        "Schreibt NUR ins Archiv - die Seite behaelt ihre aktuelle "
                        "Auswahl, und der Newsletter uebergeht die Eintraege.")
    # Bis zum 01.10.2026 fehlte dieser Eintrag: main() fragte "--erzwingen" in
    # sys.argv ab, argparse kannte den Schalter aber nicht und brach mit
    # "unrecognized arguments" ab. Der Workflow-Schalter "erzwingen" war damit
    # seit der Einfuehrung von --nachtrag tot - aufgefallen erst, als er beim
    # englisch gebliebenen Kardio-Lauf gebraucht wurde.
    a.add_argument("--erzwingen", action="store_true",
                   help="Auswahl des Tages neu wuerfeln, auch wenn heute schon gelaufen.")
    args = a.parse_args()
    if args.nachtrag:
        try:
            tag = dt.date.fromisoformat(args.nachtrag)
        except ValueError:
            print(f"--nachtrag braucht JJJJ-MM-TT, nicht '{args.nachtrag}'.")
            return 2
        if tag >= dt.datetime.now(ZoneInfo("Europe/Berlin")).date():
            print(f"{tag} liegt nicht in der Vergangenheit - das ist der Regellauf.")
            return 2
        NACHTRAG_TAG = tag.isoformat()
        print(f"Nachtrag fuer den {tag.strftime('%d.%m.%Y')} "
              f"(Aufnahmetag in PubMed, nur Archiv).")

    if not NACHTRAG_TAG and not args.erzwingen:
        HEUTE_BEREITS = heute_im_archiv()
        if len(HEUTE_BEREITS) >= ANZAHL_SOLL:
            print(f"Fuer heute stehen bereits {len(HEUTE_BEREITS)} Studien im "
                  f"Archiv (Soll {ANZAHL_SOLL}) - nichts zu tun. "
                  f"(--erzwingen wuerfelt die Auswahl des Tages neu.)")
            return 0
        if HEUTE_BEREITS:
            NACHLEGEN = ANZAHL_SOLL - len(HEUTE_BEREITS)
            print(f"Heute stehen erst {len(HEUTE_BEREITS)} von {ANZAHL_SOLL} "
                  f"Studien im Archiv - es werden bis zu {NACHLEGEN} nachgelegt.")

    try:
        abstracts = fetch_pubmed()
        studies = pmid_abgleich(auswahl_pruefen(abstracts))
    except RuntimeError as e:
        # Ein Nachlege-Lauf, der nichts findet, ist KEIN Fehler. Wuerde er
        # scheitern, erzeugte er an jedem ruhigen Tag eine Fehlermail je Hub -
        # genau die Flut, die am 05.11.2026 den Blick auf den echten Ausfall
        # verstellt hat. Der Regellauf scheitert weiterhin sichtbar.
        if NACHLEGEN:
            print(f"Nachlegen nicht moeglich ({e}). Die Auswahl des Tages "
                  f"bleibt bei {len(HEUTE_BEREITS)} Studien.")
            return 0
        raise
    meta = fetch_meta([s["pmid"] for s in studies])
    for s in studies:
        s.update(meta.get(s["pmid"], {"author": "", "pubdate": "",
                                      "added": "", "doi": "", "pubtype": [],
                                      "errata": [], "_sort": ""}))

    # Nach Publikationsdatum absteigend. Vorher bestimmte das Sprachmodell die
    # Reihenfolge - es kann aus einem Abstract kein verlaessliches Datum lesen,
    # weshalb aeltere Studien zwischen neueren standen.
    studies.sort(key=lambda s: s.get("_sort") or "", reverse=True)

    # Beim Nachlegen gehoeren die Studien vom Morgen MIT auf die Seite. Der
    # Block ersetzt die ganze Auswahl, nicht nur einen Teil davon - ohne diese
    # Zeile wuerfe der zweite Lauf des Tages die erste Auswahl herunter und
    # das Nachlegen machte die Lage schlimmer statt besser. Sie stehen vorn
    # und behalten ihre Reihenfolge: Die Archiveintraege tragen kein _sort,
    # eine gemeinsame Sortierung waere geraten.
    if HEUTE_BEREITS:
        bekannt = {s["pmid"] for s in studies}
        studies = [e for e in HEUTE_BEREITS if e["pmid"] not in bekannt] + studies

    with open(INDEX, encoding="utf-8") as f:
        html = f.read()

    # Hat sich die Auswahl ueberhaupt geaendert? Ein Lauf ohne neue Studien ist
    # kein Fehler - die Seite soll das aber sagen koennen.
    vorher = set(re.findall(r'pmid:"(\d+)"', html))
    jetzt = {s["pmid"] for s in studies}
    status = "neu" if jetzt != vorher else "unveraendert"
    print(f"Auswahl: {status} ({len(jetzt - vorher)} neue PMIDs).")

    for s in studies:
        s.pop("_sort", None)

    if NACHTRAG_TAG:
        # Kein Eingriff in index.html: Die Startseite zeigt weiter die Auswahl
        # des heutigen Tages. Der Nachtrag fuellt den Ordner, nicht die Bühne.
        update_archive(studies)
        return 0

    block = build_block(studies, status)
    update_archive(studies)

    pattern = re.compile(re.escape(START) + r".*?" + re.escape(END), re.DOTALL)
    if not pattern.search(html):
        raise RuntimeError("Marker-Block nicht in index.html gefunden")
    new_html = pattern.sub(lambda _m: block, html, count=1)

    if new_html == html:
        print("Inhalt unveraendert.")
        return 0

    with open(INDEX, "w", encoding="utf-8") as f:
        f.write(new_html)
    print(f"index.html aktualisiert: {len(studies)} Studien.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
