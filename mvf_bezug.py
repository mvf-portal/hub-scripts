# -*- coding: utf-8 -*-
"""MVF-Beitraege zu einem Arzneimittel oder einem Verfahren.

Peter am 18.12.2026: "Nun Baue fuer zulassungs und amnog radar wie beim
innofonds Radar eine Verknuepfung zu den Artikeln und news auf mvf".

Das Vorbild ist `newsfeed.py`, das die Hubs mit Meldungen aus dem
MVF-Archiv versorgt. Der Unterschied: Dort wird nach dem Themengebiet
eines Hubs gesucht, hier nach einem einzelnen Mittel oder Wirkstoff.

**Wonach gesucht wird, in dieser Reihenfolge.** Ein Treffer auf der
engen Stufe ist mehr wert als zehn auf der weiten, deshalb bricht die
Suche ab, sobald eine Stufe traegt:

  1. Handelsname, etwa "Wegovy". Eng und eindeutig.
  2. Wirkstoff, etwa "Semaglutid". Faengt auch Beitraege, die das
     Mittel unter anderem Namen behandeln.
  3. Indikation auf Deutsch, etwa "Adipositas". Weit, darum nur, wenn
     die beiden ersten nichts bringen, und nur mit Jahresgrenze.

Gemessen am 18.12.2026 gegen das Archiv mit 8.579 Beitraegen:
Nutzenbewertung 238 Beitraege, AMNOG 179, Zusatznutzen 157,
Erstattungsbetrag 80, Semaglutid 13, Tirzepatid 4, Adipositas 266.
Orforglipron null, weil der Wirkstoff zu neu ist. Das ist der
Normalfall bei einer frischen Zulassung und kein Fehler.

**Das Modul wertet nicht.** Es sucht, prueft den Treffer am Titel und
gibt zurueck, was dasteht. Welcher Beitrag der wichtigste ist,
entscheidet die Reihenfolge von WordPress nach Relevanz, nicht wir.
"""
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from html import unescape

WP = "https://www.monitor-versorgungsforschung.de/wp-json/wp/v2"
UA = "MVF-Knowledge-Hubs/1.0 (+https://knowledge-hubs.m-vf.de)"
ZEITGRENZE = 30

# Hoechstens so viele Beitraege je Mittel. Mehr fuellt die Karte zu und
# liest niemand.
HOECHSTENS = 3
# Die weite Stufe nur aus den letzten Jahren: Ein Beitrag von 2009 zur
# Adipositas sagt ueber ein Mittel von 2026 nichts.
WEIT_AB = "2022-01-01T00:00:00"

# Begriffe, die zu allem passen und deshalb zu nichts. Ein Mittel, dessen
# Indikation nur "Arzneimittel" hergibt, bekommt keine weite Stufe.
ZU_WEIT = {
    "arzneimittel", "medikament", "therapie", "behandlung", "patienten",
    "krankheit", "erkrankung", "versorgung", "studie", "studien",
    "gesundheit", "medizin", "pharma", "diagnose", "praevention",
}

# Englische MeSH-Gebiete auf deutsche Suchbegriffe. Nur was im Archiv
# auch vorkommt: Gemessen am 18.12.2026, Begriffe ohne Treffer stehen
# nicht drin. Die Liste ist bewusst kurz, sie waechst mit dem Bedarf.
GEBIET_DE = {
    "obesity": "Adipositas",
    "overweight": "Adipositas",
    "diabetes mellitus": "Diabetes",
    "diabetes mellitus, type 2": "Typ-2-Diabetes",
    "neoplasms": "Krebs",
    "breast neoplasms": "Brustkrebs",
    "lung neoplasms": "Lungenkrebs",
    "carcinoma": "Karzinom",
    "leukemia": "Leukaemie",
    "multiple sclerosis": "Multiple Sklerose",
    "alzheimer disease": "Alzheimer",
    "parkinson disease": "Parkinson",
    "depressive disorder": "Depression",
    "schizophrenia": "Schizophrenie",
    "asthma": "Asthma",
    "hypertension": "Bluthochdruck",
    "heart failure": "Herzinsuffizienz",
    "atrial fibrillation": "Vorhofflimmern",
    "hiv infections": "HIV",
    "hepatitis c": "Hepatitis C",
    "influenza, human": "Grippe",
    "covid-19": "COVID-19",
    "rheumatoid arthritis": "Rheuma",
    "psoriasis": "Schuppenflechte",
    "crohn disease": "Morbus Crohn",
    "cystic fibrosis": "Mukoviszidose",
    "hemophilia a": "Haemophilie",
    "macular degeneration": "Makuladegeneration",
    "glaucoma": "Glaukom",
    "osteoporosis": "Osteoporose",
    "migraine disorders": "Migraene",
    "epilepsy": "Epilepsie",
    "sleep initiation and maintenance disorders": "Insomnie",
    "sleep apnea, obstructive": "Schlafapnoe",
    "narcolepsy": "Narkolepsie",
    # Am 18.12.2026 nachgetragen, nachdem 26 von 30 Radar-Eintraegen
    # leer ausgingen. Jeder deutsche Begriff ist vorher gegen das Archiv
    # geprueft worden, die Zahl dahinter ist die Trefferzahl an dem Tag.
    "hypercholesterolemia": "Cholesterin",            # 53
    "dyslipidemias": "Fettstoffwechsel",              # 29
    "carcinoma, non-small-cell lung": "Lungenkrebs",  # 100
    "ovarian neoplasms": "Eierstockkrebs",            # 21
    "carcinoma, ovarian epithelial": "Eierstockkrebs",
    "primary myelofibrosis": "Myelofibrose",          # 2
    "polycythemia vera": "Polycythaemia",             # 3
    "graft vs host disease": "Graft-versus-Host",     # 3
    "myocardial infarction": "Herzinfarkt",           # 188
    "colorectal neoplasms": "Darmkrebs",              # 131
    "carcinoma, renal cell": "Nierenzellkarzinom",    # 10
    "uterine cervical neoplasms": "Gebaermutterhalskrebs",   # 5
    "lymphoma, mantle-cell": "Mantelzelllymphom",     # 3
    "pancreatic neoplasms": "Bauchspeicheldruesenkrebs",     # 2
    "melanoma": "Melanom",                            # 24
    "prostatic neoplasms": "Prostatakrebs",           # 50
    "wet macular degeneration": "Makuladegeneration",
    # "Macular Edema" steht bewusst NICHT drin: "Makuloedem" und
    # "Makulaoedem" bringen beide null Treffer. Ein Begriff ohne
    # Treffer kostet einen Abruf und liefert nichts.
}


def _hol(ziel: str) -> tuple[list, int]:
    """Gibt (Beitraege, Gesamtzahl) zurueck. Leer statt Ausnahme.

    Eine fehlgeschlagene Suche darf den Lauf nicht aufhalten. Dieselbe
    Entscheidung wie in newsfeed.suche(): Der Block bleibt dann stehen,
    wie er ist.
    """
    try:
        req = urllib.request.Request(
            ziel, headers={"User-Agent": UA, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=ZEITGRENZE) as r:
            gesamt = int(r.headers.get("X-WP-Total", "0") or 0)
            return json.load(r), gesamt
    except (urllib.error.URLError, ValueError, TimeoutError, OSError):
        return [], 0


def suche(begriff: str, ab: str = "", wieviel: int = HOECHSTENS
          ) -> tuple[list, int]:
    """Beitraege zu einem Begriff, nach Relevanz."""
    if not begriff or len(begriff) < 4:
        return [], 0
    ziel = (f"{WP}/posts?search={urllib.parse.quote(begriff)}"
            f"&per_page={wieviel}&orderby=relevance"
            f"&_fields=id,title,link,date,excerpt")
    if ab:
        ziel += f"&after={urllib.parse.quote(ab)}"
    return _hol(ziel)


def klartext(beitrag: dict) -> str:
    roh = (beitrag.get("title", {}).get("rendered", "") + " "
           + beitrag.get("excerpt", {}).get("rendered", ""))
    return unescape(re.sub(r"<[^>]+>", " ", roh))


def trifft(beitrag: dict, begriff: str) -> bool:
    """Steht der Begriff in Titel oder Auszug, nicht nur im Fliesstext?

    Die WordPress-Suche durchsucht den ganzen Beitrag. Ein Wirkstoff, der
    im vorletzten Absatz einmal faellt, macht die Meldung nicht zu einer
    Meldung ueber dieses Mittel. Dieselbe Pruefung wie in newsfeed.py,
    dort am 28.08.2026 im Gender-Hub belegt.
    """
    return begriff.lower() in klartext(beitrag).lower()


def sicher(text: str) -> str:
    """Entschaerft, was inline-JS in einer HTML-Seite zerlegen wuerde.

    Der Block steht in einem <script>-Element. Ein `</script>` in einem
    Beitragstitel wuerde das Element dort beenden, und weil das gesamte
    JS der Hubs in einem Block liegt, waere die Seite leer: weder
    Kacheln noch Studien. `json.dumps` maskiert Anfuehrungszeichen, aber
    **nicht** diese Zeichenfolge.

    Unwahrscheinlich bei eigenen Beitragstiteln, und genau darum hier
    abgefangen statt in der Pruefung: Wer sich darauf verlaesst, dass
    eine Quelle brav bleibt, hat die Pruefung nicht, wenn sie es einmal
    nicht ist.
    """
    return (text.replace("</", "<\\/")
                .replace(" ", " ").replace(" ", " "))


def aufbereiten(beitrag: dict, stufe: str, begriff: str) -> dict:
    titel = sicher(unescape(re.sub(
        r"<[^>]+>", "", beitrag.get("title", {}).get("rendered", ""))).strip())
    return {
        "titel": titel,
        "url": beitrag.get("link", ""),
        "datum": (beitrag.get("date") or "")[:10],
        "stufe": stufe,
        "begriff": begriff,
    }


def gebiet_begriffe(gebiet_mesh: str) -> list[str]:
    """Aus dem MeSH-Gebiet die deutschen Suchbegriffe, die es gibt."""
    raus = []
    for teil in (gebiet_mesh or "").split(";"):
        de = GEBIET_DE.get(teil.strip().lower())
        if de and de not in raus:
            raus.append(de)
    return raus


def schluessel(name: str, wirkstoff: str, gebiet_mesh: str) -> str:
    """Der Schluessel im Zwischenspeicher."""
    return "|".join((
        (name or "").split("(")[0].strip().lower(),
        re.split(r"[;,/]", wirkstoff or "")[0].strip().lower(),
        (gebiet_mesh or "").strip().lower(),
    ))


def speicher_lesen(datei) -> dict:
    """Den Zwischenspeicher lesen. Leeres Woerterbuch statt Ausnahme."""
    try:
        d = json.loads(datei.read_text(encoding="utf-8"))
        return d.get("bezuege", {}) if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def speicher_schreiben(datei, bezuege: dict, stand: str) -> None:
    """Den Zwischenspeicher schreiben, sortiert und ohne Zeitstempel.

    **Sortiert und ohne Systemuhr**, damit zwei Laeufe mit demselben
    Bestand bitgleiche Dateien erzeugen. Ohne das entstuende an jedem
    Tag ein Commit samt Pages-Bau, auch wenn sich nichts geaendert hat.
    Dieselbe Entscheidung wie bei build_newsletter.py.
    """
    datei.parent.mkdir(parents=True, exist_ok=True)
    datei.write_text(json.dumps(
        {"stand": stand, "anzahl": len(bezuege),
         "bezuege": dict(sorted(bezuege.items()))},
        ensure_ascii=False, indent=1, sort_keys=False), encoding="utf-8")


def alle(eintraege: list[dict], datei, stand: str,
         hoechstens_neu: int = 40) -> dict:
    """Jedem Eintrag seinen MVF-Bezug geben, ueber einen Zwischenspeicher.

    **Warum der Speicher noetig ist**, gemessen am 18.12.2026: Ein
    Eintrag kostet 2,07 Sekunden und bis zu drei Abrufe. Die 157
    Eintraege des Radars waeren 5,4 Minuten und 471 Abrufe an
    m-vf.de - jede Nacht, fuer ein Ergebnis, das sich nicht aendert.
    Ein Beitrag von gestern ist heute derselbe Beitrag.

    `hoechstens_neu` deckelt, was ein Lauf nachschlaegt. Beim ersten Mal
    bleibt deshalb ein Teil offen und wird in den folgenden Naechten
    nachgeholt. Das ist Absicht: Lieber ein Radar, das sich ueber eine
    Woche fuellt, als ein Lauf, der in die Zeitgrenze laeuft.
    """
    bezuege = speicher_lesen(datei)
    vorher = len(bezuege)
    neu = 0

    for e in eintraege:
        k = schluessel(e.get("name", ""), e.get("wirkstoff", ""),
                       e.get("gebiet_mesh", ""))
        if k in bezuege:
            if bezuege[k].get("beitraege"):
                e["mvf"] = bezuege[k]
            continue
        if neu >= hoechstens_neu:
            continue
        r = zu(e.get("name", ""), e.get("wirkstoff", ""),
               e.get("gebiet_mesh", ""))
        # Auch das leere Ergebnis wird gemerkt. Sonst fragte der Lauf
        # jede Nacht erneut nach denselben Mitteln, die nichts haben,
        # und das sind die meisten.
        bezuege[k] = r
        neu += 1
        if r.get("beitraege"):
            e["mvf"] = r

    speicher_schreiben(datei, bezuege, stand)
    offen = sum(1 for e in eintraege
                if schluessel(e.get("name", ""), e.get("wirkstoff", ""),
                              e.get("gebiet_mesh", "")) not in bezuege)
    return {
        "mvf_bekannt": len(bezuege),
        "mvf_neu": neu,
        "mvf_offen": offen,
        "mvf_mit_bezug": sum(1 for e in eintraege if e.get("mvf")),
        "mvf_vorher": vorher,
    }


def zu(name: str = "", wirkstoff: str = "", gebiet_mesh: str = ""
       ) -> dict:
    """Die MVF-Beitraege zu einem Mittel, dreistufig.

    Gibt immer ein Wörterbuch zurueck, auch ein leeres. Das Feld `stufe`
    sagt, worauf der Treffer beruht, damit auf der Seite steht, ob der
    Beitrag das Mittel selbst behandelt oder nur sein Krankheitsbild.
    """
    leer = {"beitraege": [], "stufe": "", "gesamt": 0}

    # Stufe 1: Handelsname.
    n = (name or "").split("(")[0].strip()
    if len(n) >= 4 and n.lower() not in ZU_WEIT:
        roh, gesamt = suche(n)
        echte = [aufbereiten(b, "mittel", n) for b in roh if trifft(b, n)]
        if echte:
            return {"beitraege": echte[:HOECHSTENS], "stufe": "mittel",
                    "gesamt": gesamt, "begriff": n}

    # Stufe 2: Wirkstoff. Der erste Bestandteil genuegt, Kombinationen
    # wie "Ivacaftor/Tezacaftor/Elexacaftor" findet das Archiv ohnehin
    # nur unter einem Namen.
    w = re.split(r"[;,/]", wirkstoff or "")[0].strip()
    if len(w) >= 5 and w.lower() not in ZU_WEIT:
        roh, gesamt = suche(w)
        echte = [aufbereiten(b, "wirkstoff", w) for b in roh if trifft(b, w)]
        if echte:
            return {"beitraege": echte[:HOECHSTENS], "stufe": "wirkstoff",
                    "gesamt": gesamt, "begriff": w}

    # Stufe 3: Das Krankheitsbild. Weit, darum nur mit Jahresgrenze und
    # nur, wenn die engen Stufen nichts brachten.
    for de in gebiet_begriffe(gebiet_mesh):
        roh, gesamt = suche(de, ab=WEIT_AB)
        echte = [aufbereiten(b, "gebiet", de) for b in roh if trifft(b, de)]
        if echte:
            return {"beitraege": echte[:HOECHSTENS], "stufe": "gebiet",
                    "gesamt": gesamt, "begriff": de}

    return leer
