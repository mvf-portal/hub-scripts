#!/usr/bin/env python3
"""Traegt DOI, Publikationsart und Erratum in die bestehenden Archive nach.

Warum es das braucht: Seit dem 01./02.12.2026 holt `fetch_meta()` in
`update_studies.py` diese drei Angaben aus derselben `esummary`-Antwort wie
Journal, Autor und Datum. Alles, was VORHER aufgenommen wurde, fuehrt sie
nicht - und das sind, Stand 18.12.2026, alle 11.471 Eintraege in 21 Archiven,
weil der Code bis dahin nicht auf dem Zweig `stabil` lag, von dem der
Nachtlauf holt.

**Der Nachtrag benutzt denselben Code, der nachts laeuft.** `fetch_meta()`
wird aus `update_studies.py` importiert, nicht nachgebaut. Sonst liefen zwei
Regeln nebeneinander, und die Regel ist hier der ganze Punkt: Genommen wird
nur, was als `idtype` "doi" ausgewiesen ist UND mit `10.` beginnt, weil `pii`
bei manchen Verlagen eine Hausnummer traegt und eine falsche DOI den Leser
auf eine fremde Arbeit fuehrt. Wer das hier nachbaut, baut irgendwann eine
andere Regel.

`update_studies.py` laedt `thema`, das es nur in den Portalordnern gibt. Statt
in einen Portalordner zu wechseln, wird ein Platzhalter eingesetzt:
`fetch_meta()` ruehrt nichts daraus an, und so laeuft der Nachtrag einmal
ueber ALLE Archive statt einundzwanzigmal ueber je eines.

Was geschrieben wird, und was nicht:

- `doi` wird IMMER gesetzt, auch als leere Zeichenkette. Eine leere Angabe
  sagt "nachgesehen, die Arbeit fuehrt keine", ein fehlender Schluessel sagt
  "nie nachgesehen". Bei einer Angabe, die nachreift, ist das der Unterschied
  zwischen einer Auskunft und einer Vermutung. `studienseiten.py` liest
  ueberall `s.get("doi") or ""`, eine leere Angabe laesst die Stelle weg.
- `pubtype` und `errata` ebenso, als Listen, auch leer.
- **Alles andere bleibt unberuehrt.** Journal, Autor, Datum und die deutschen
  Texte sind teils von Hand oder vom Berichtigungslauf veraendert worden. Ein
  Nachtrag, der sie ueberschriebe, machte stillschweigend Redaktionsarbeit
  rueckgaengig.

Aufruf:

    py doi_nachtragen.py --probe 200    # nur messen, nichts schreiben
    py doi_nachtragen.py --schreiben    # Nachtrag ueber den Bestand

Kostet kein Geld und kein Anthropic-Kontingent, nur NCBI-Abrufe: ein Abruf je
200 PMIDs, bei 11.471 Eintraegen rund 50 Abrufe.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
import time
import types

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HIER = pathlib.Path(__file__).resolve().parent
WURZEL = HIER.parent
sys.path.insert(0, str(HIER))

# Platzhalter fuer thema.py, das nur in den Portalordnern liegt. fetch_meta()
# ruehrt keinen dieser Werte an - sie stehen nur da, damit der Import von
# update_studies.py durchlaeuft.
# `portalwerte` sucht `portal.json` im LAUFENDEN Verzeichnis und bricht den
# Lauf ab, wenn dort keine liegt. Der Nachtrag laeuft aber ueber alle Archive
# und gehoert in keinen einzelnen Portalordner. Deshalb wird fuer die Dauer
# des Imports in irgendeinen Portalordner gewechselt - welcher, ist gleich,
# denn aus `portal.json` wird nur der Anthropic-Schluessel gelesen, den
# `fetch_meta()` gar nicht braucht. Danach geht es zurueck, damit ein
# relativer Pfad auf der Kommandozeile bleibt, was er war.
_vorher = pathlib.Path.cwd()
_portalordner = next((o for o in sorted(WURZEL.glob("*-portal"))
                      if (o / "portal.json").exists()), None)
if _portalordner is None:
    raise SystemExit("Kein Portalordner mit portal.json gefunden - der "
                     "Nachtrag braucht die Hub-Ordner neben hub-scripts.")

if "thema" not in sys.modules:
    platzhalter = types.ModuleType("thema")
    for name in ("ANZAHL_MAX", "ANZAHL_MIN", "ANZAHL_SOLL", "KAPPEN"):
        setattr(platzhalter, name, 0)
    for name in ("POOL_ALLGEMEIN", "POOL_EUROPA", "SYSTEM", "TERM", "TERM_DE",
                 "USER_TEMPLATE"):
        setattr(platzhalter, name, "")
    platzhalter.EUROPA_ZUERST = False
    platzhalter.NCBI_TOOL = "mvf-hub-nachtrag"
    sys.modules["thema"] = platzhalter

import os  # noqa: E402

os.chdir(_portalordner)
try:
    from update_studies import fetch_meta  # noqa: E402
finally:
    os.chdir(_vorher)

JE_BLOCK = 200        # esummary nimmt deutlich mehr, 200 haelt die Antwort lesbar
PAUSE = 0.4           # NCBI bittet um hoechstens drei Anfragen je Sekunde
NEUE_FELDER = ("doi", "pubtype", "errata")
LEER: dict[str, object] = {"doi": "", "pubtype": [], "errata": []}


def archivdateien() -> list[pathlib.Path]:
    return [d for d in
            (o / "studien-archiv.json" for o in sorted(WURZEL.glob("*-portal")))
            if d.exists()]


def lesen(datei: pathlib.Path) -> list[dict]:
    daten = json.loads(datei.read_text(encoding="utf-8"))
    if not isinstance(daten, list):
        raise ValueError(f"{datei} ist keine Liste, sondern {type(daten).__name__}")
    return daten


def offene_pmids(dateien: list[pathlib.Path]) -> tuple[list[str], int, int]:
    """PMIDs, denen mindestens eines der drei Felder fehlt. Jede nur einmal.

    Eine Arbeit kann in mehreren Hubs liegen - abgerufen wird sie trotzdem
    nur einmal und ueberall eingetragen.
    """
    offen: dict[str, None] = {}
    ges = ohne_pmid = 0
    for datei in dateien:
        for e in lesen(datei):
            ges += 1
            pmid = str(e.get("pmid") or "").strip()
            if not pmid.isdigit():
                ohne_pmid += 1
                continue
            if any(f not in e for f in NEUE_FELDER):
                offen[pmid] = None
    return list(offen), ges, ohne_pmid


def nachtragen(schreiben: bool, grenze: int) -> int:
    dateien = archivdateien()
    if not dateien:
        print("Keine Archive gefunden - liegt das Skript im richtigen Ordner?")
        return 1
    offen, ges, ohne_pmid = offene_pmids(dateien)
    print(f"{len(dateien)} Archive, {ges} Eintraege, "
          f"{len(offen)} verschiedene PMIDs ohne die drei Felder.")
    if ohne_pmid:
        print(f"  {ohne_pmid} Eintraege ohne gueltige PMID - die bleiben liegen.")
    if not offen:
        print("Nichts nachzutragen.")
        return 0
    if grenze:
        offen = offen[:grenze]
        print(f"  Probe: nur die ersten {len(offen)}.")

    gefunden: dict[str, dict] = {}
    bloecke = (len(offen) + JE_BLOCK - 1) // JE_BLOCK
    for i in range(0, len(offen), JE_BLOCK):
        teil = offen[i:i + JE_BLOCK]
        print(f"  Block {i // JE_BLOCK + 1}/{bloecke} ({len(teil)} PMIDs) ...",
              flush=True)
        try:
            gefunden.update(fetch_meta(teil))
        except Exception as fehler:                        # noqa: BLE001
            # Ein Block, der scheitert, darf den Lauf nicht beenden. Was fehlt,
            # faellt beim naechsten Aufruf wieder als offen an.
            print(f"    Block uebersprungen: {type(fehler).__name__}: "
                  f"{str(fehler)[:120]}")
        time.sleep(PAUSE)

    mit_doi = sum(1 for m in gefunden.values() if m.get("doi"))
    mit_art = sum(1 for m in gefunden.values() if m.get("pubtype"))
    mit_err = sum(1 for m in gefunden.values() if m.get("errata"))
    print(f"\n  Metadaten zu {len(gefunden)} von {len(offen)} PMIDs.")
    print(f"  mit DOI            {mit_doi}"
          f"  ({mit_doi / max(len(gefunden), 1) * 100:.1f} Prozent)")
    print(f"  mit Publikationsart {mit_art}")
    print(f"  mit Erratum         {mit_err}")
    if not schreiben:
        print("\nNichts geschrieben. Mit --schreiben wird eingetragen.")
        return 0

    gesamt = 0
    for datei in dateien:
        daten = lesen(datei)
        geaendert = 0
        for e in daten:
            pmid = str(e.get("pmid") or "").strip()
            if not pmid.isdigit() or pmid not in gefunden:
                continue
            meta = gefunden[pmid]
            vorher = [(f in e, e.get(f)) for f in NEUE_FELDER]
            for f in NEUE_FELDER:
                # Leere Angabe setzen, nicht weglassen: nachgesehen und nichts
                # gefunden ist eine Auskunft, ein fehlender Schluessel nicht.
                e[f] = meta.get(f, LEER[f])
            if vorher != [(True, e[f]) for f in NEUE_FELDER]:
                geaendert += 1
        if geaendert:
            datei.write_text(json.dumps(daten, ensure_ascii=False, indent=1),
                             encoding="utf-8")
        print(f"  {datei.parent.name:28s} {geaendert:5d} Eintraege ergaenzt")
        gesamt += geaendert
    print(f"\n{gesamt} Eintraege in {len(dateien)} Archiven ergaenzt.")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--schreiben", action="store_true",
                   help="Eintragen. Ohne diesen Schalter wird nur gemessen.")
    p.add_argument("--probe", type=int, default=0, metavar="N",
                   help="Nur die ersten N offenen PMIDs abrufen.")
    a = p.parse_args()
    return nachtragen(a.schreiben, a.probe)


if __name__ == "__main__":
    raise SystemExit(main())
