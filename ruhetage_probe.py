"""Gegentest fuer ruhetage.py - laeuft ohne Netz.

    py -I -X utf8 ruhetage_probe.py          # gegen die Abschrift unten
    py -I -X utf8 ruhetage_probe.py --netz   # zusaetzlich gegen feiertage-api.de

Die Abschrift stammt von feiertage-api.de, abgerufen am 25.12.2026 fuer
Nordrhein-Westfalen. Sie steht hier, damit der Test auch dann noch prueft,
wenn der Dienst eines Tages nicht mehr antwortet - und damit er nicht aus
derselben Quelle stammt wie die Rechnung, die er prueft.

Dass eine Pruefung "0 Abweichungen" meldet, beweist fuer sich genommen gar
nichts: Eine Pruefung, die nichts prueft, meldet dasselbe. Deshalb kehrt
`gegenprobe()` die Rechnung absichtlich kaputt und besteht nur, wenn der
Vergleich daraufhin anschlaegt.
"""

from __future__ import annotations

import datetime as dt
import pathlib
import sys

# Damit der Aufruf auch mit `py -I` traegt: `-I` nimmt den Ordner des Skripts
# aus dem Suchpfad, und dann findet `import ruhetage` seine Nachbardatei nicht.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import ruhetage as rt  # noqa: E402

# Abschrift von feiertage-api.de, nur_land=NW, abgerufen am 25.12.2026.
ABSCHRIFT = {
    2026: {
        "2026-01-01": "Neujahrstag", "2026-04-03": "Karfreitag",
        "2026-04-06": "Ostermontag", "2026-05-01": "Tag der Arbeit",
        "2026-05-14": "Christi Himmelfahrt", "2026-05-25": "Pfingstmontag",
        "2026-06-04": "Fronleichnam", "2026-10-03": "Tag der Deutschen Einheit",
        "2026-11-01": "Allerheiligen", "2026-12-25": "1. Weihnachtstag",
        "2026-12-26": "2. Weihnachtstag",
    },
    2027: {
        "2027-01-01": "Neujahrstag", "2027-03-26": "Karfreitag",
        "2027-03-29": "Ostermontag", "2027-05-01": "Tag der Arbeit",
        "2027-05-06": "Christi Himmelfahrt", "2027-05-17": "Pfingstmontag",
        "2027-05-27": "Fronleichnam", "2027-10-03": "Tag der Deutschen Einheit",
        "2027-11-01": "Allerheiligen", "2027-12-25": "1. Weihnachtstag",
        "2027-12-26": "2. Weihnachtstag",
    },
    2028: {
        "2028-01-01": "Neujahrstag", "2028-04-14": "Karfreitag",
        "2028-04-17": "Ostermontag", "2028-05-01": "Tag der Arbeit",
        "2028-05-25": "Christi Himmelfahrt", "2028-06-05": "Pfingstmontag",
        "2028-06-15": "Fronleichnam", "2028-10-03": "Tag der Deutschen Einheit",
        "2028-11-01": "Allerheiligen", "2028-12-25": "1. Weihnachtstag",
        "2028-12-26": "2. Weihnachtstag",
    },
    2029: {
        "2029-01-01": "Neujahrstag", "2029-03-30": "Karfreitag",
        "2029-04-02": "Ostermontag", "2029-05-01": "Tag der Arbeit",
        "2029-05-10": "Christi Himmelfahrt", "2029-05-21": "Pfingstmontag",
        "2029-05-31": "Fronleichnam", "2029-10-03": "Tag der Deutschen Einheit",
        "2029-11-01": "Allerheiligen", "2029-12-25": "1. Weihnachtstag",
        "2029-12-26": "2. Weihnachtstag",
    },
    2030: {
        "2030-01-01": "Neujahrstag", "2030-04-19": "Karfreitag",
        "2030-04-22": "Ostermontag", "2030-05-01": "Tag der Arbeit",
        "2030-05-30": "Christi Himmelfahrt", "2030-06-10": "Pfingstmontag",
        "2030-06-20": "Fronleichnam", "2030-10-03": "Tag der Deutschen Einheit",
        "2030-11-01": "Allerheiligen", "2030-12-25": "1. Weihnachtstag",
        "2030-12-26": "2. Weihnachtstag",
    },
}

fehler: list[str] = []


def melde(bedingung: bool, text: str) -> None:
    print(("  OK   " if bedingung else "  FEHLT ") + text)
    if not bedingung:
        fehler.append(text)


def vergleiche(jahr: int, fremd: dict[str, str], quelle: str) -> None:
    eigen = {d.isoformat(): n for d, n in rt.feiertage(jahr).items()}
    nur_fremd = sorted(set(fremd) - set(eigen))
    nur_eigen = sorted(set(eigen) - set(fremd))
    falsch = [d for d in set(fremd) & set(eigen) if fremd[d] != eigen[d]]
    melde(not nur_fremd, f"{jahr} ({quelle}): keiner fehlt"
          + (f" - fehlt: {[(d, fremd[d]) for d in nur_fremd]}" if nur_fremd else ""))
    melde(not nur_eigen, f"{jahr} ({quelle}): keiner zu viel"
          + (f" - zu viel: {[(d, eigen[d]) for d in nur_eigen]}" if nur_eigen else ""))
    melde(not falsch, f"{jahr} ({quelle}): Namen gleich"
          + (f" - abweichend: {[(d, fremd[d], eigen[d]) for d in falsch]}" if falsch else ""))


def gegenprobe() -> None:
    """Prueft die Pruefung: eine kaputt gerechnete Liste MUSS auffallen."""
    echt = rt.BEWEGLICH
    try:
        rt.BEWEGLICH = [b for b in echt if b[1] != "Fronleichnam"]
        eigen = {d.isoformat() for d in rt.feiertage(2027)}
        melde("2027-05-27" not in eigen,
              "Gegenprobe: Fronleichnam laesst sich entfernen")
        melde(set(ABSCHRIFT[2027]) - eigen == {"2027-05-27"},
              "Gegenprobe: der Vergleich schlaegt bei einer Fehlstelle an")
    finally:
        rt.BEWEGLICH = echt
    melde("2027-05-27" in {d.isoformat() for d in rt.feiertage(2027)},
          "Gegenprobe: Fronleichnam ist danach wieder da")


def pausen_pruefen() -> None:
    f = dt.date.fromisoformat
    # Einmalige Pausen, die Peter am 25.12.2026 genannt hat.
    melde(rt.ruht(f("2026-12-25")) == "Redaktionspause Weihnachten",
          "25.12.2026 ruht")
    melde(rt.ruht(f("2026-12-26")) == "Redaktionspause Weihnachten",
          "26.12.2026 ruht")
    melde(rt.ruht(f("2026-12-28")) == "", "28.12.2026 (Montag) geht hinaus")
    for tag in ("2026-12-31", "2027-01-01", "2027-01-04", "2027-01-06"):
        melde(rt.ruht(f(tag)) == "Redaktionspause Jahreswechsel", f"{tag} ruht")
    melde(rt.ruht(f("2027-01-07")) == "", "07.01.2027 geht wieder hinaus")
    # Jaehrliche Pause ab 2027, an beiden Raendern und im Jahr davor.
    melde(rt.ruht(f("2027-12-23")) == "", "23.12.2027 geht hinaus")
    for tag in ("2027-12-24", "2027-12-25", "2027-12-26"):
        melde(rt.ruht(f(tag)).startswith("Redaktionspause"), f"{tag} ruht")
    melde(rt.ruht(f("2027-12-27")) == "", "27.12.2027 geht wieder hinaus")
    melde(rt.ruht(f("2028-12-24")).startswith("Redaktionspause"),
          "24.12.2028 ruht auch - die Pause ist jaehrlich, nicht einmalig")
    melde(rt.ruht(f("2030-12-24")).startswith("Redaktionspause"),
          "24.12.2030 ruht auch")
    # Jahreswechselpause, ab 2026 jaehrlich, ueber den Jahreswechsel hinweg.
    for tag in ("2027-12-31", "2028-01-01", "2028-01-04", "2028-01-06",
                "2030-12-31", "2031-01-06"):
        melde(rt.ruht(f(tag)) == "Redaktionspause Jahreswechsel",
              f"{tag} ruht (Jahreswechsel)")
    melde(rt.ruht(f("2028-01-07")) == "", "07.01.2028 geht wieder hinaus")
    melde(rt.ruht(f("2027-12-30")) == "", "30.12.2027 geht hinaus")
    # Der 6.1. ist in NRW kein Feiertag. Ohne den Eintrag ginge dort eine Mail
    # hinaus, und genau das prueft dieser Fall: der Grund muss die PAUSE sein.
    melde("Heilige" not in str(rt.feiertage(2028).values()),
          "06.01. steht NICHT unter den NRW-Feiertagen")
    # Zwischen den beiden Dezemberpausen liegen Werktage, und die bleiben
    # Werktage: 2028 sind das der 27. bis 29.12. (Mittwoch bis Freitag).
    melde(rt.naechster_werktag(f("2028-12-24")) == f("2028-12-27"),
          "nach dem 24.12.2028 kommt der 27.12., nicht erst der Januar")
    melde(rt.ruht(f("2028-12-29")) == "", "29.12.2028 (Freitag) geht hinaus")
    melde(rt.naechster_werktag(f("2028-12-31")) == f("2029-01-08"),
          "nach dem 31.12.2028 kommt der 08.01.2029")
    # Wochenende bleibt, und der Feiertag hat Vorrang vor dem Wochentag.
    melde(rt.ruht(f("2027-01-09")) == "Samstag", "Samstag bleibt Samstag")
    melde(rt.ruht(f("2027-05-01")) == "Tag der Arbeit",
          "Feiertag auf einem Samstag wird als Feiertag benannt")
    melde(rt.ruht(f("2027-03-26")) == "Karfreitag", "Karfreitag 2027 ruht")
    melde(rt.ruht(f("2027-04-01")) == "", "ein gewoehnlicher Donnerstag geht hinaus")
    # Der naechste Werktag ueberspringt Pause UND Wochenende.
    melde(rt.naechster_werktag(f("2026-12-25")) == f("2026-12-28"),
          "nach dem 25.12.2026 kommt der 28.12.")
    melde(rt.naechster_werktag(f("2026-12-31")) == f("2027-01-07"),
          "nach dem 31.12.2026 kommt der 07.01.2027")
    melde(rt.naechster_werktag(f("2027-12-24")) == f("2027-12-27"),
          "nach dem 24.12.2027 kommt der 27.12.")
    melde(rt.naechster_werktag(f("2027-04-01")) == f("2027-04-01"),
          "ein Werktag bleibt er selbst")


def netz_pruefen() -> None:
    import json
    import urllib.request
    for jahr in sorted(ABSCHRIFT):
        with urllib.request.urlopen(
                f"https://feiertage-api.de/api/?jahr={jahr}&nur_land=NW",
                timeout=20) as r:
            fremd = {v["datum"]: k for k, v in json.load(r).items()}
        melde(fremd == ABSCHRIFT[jahr], f"{jahr}: Abschrift stimmt noch")
        vergleiche(jahr, fremd, "Netz")


if __name__ == "__main__":
    print("Feiertage gegen die Abschrift:")
    for jahr in sorted(ABSCHRIFT):
        vergleiche(jahr, ABSCHRIFT[jahr], "Abschrift")
    print("\nPruefung der Pruefung:")
    gegenprobe()
    print("\nPausen und Werktage:")
    pausen_pruefen()
    if "--netz" in sys.argv:
        print("\nAbschrift gegen feiertage-api.de:")
        netz_pruefen()
    tage = sum(len(v) for v in ABSCHRIFT.values())
    print(f"\n{tage} Feiertage geprueft, {len(fehler)} Beanstandung(en).")
    sys.exit(1 if fehler else 0)
