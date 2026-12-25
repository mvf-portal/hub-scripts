"""Tage, an denen kein Newsletter hinausgeht.

Bis zum 25.12.2026 kannte die Kette nur Samstag und Sonntag. Am 24. und am
25.12.2026 gingen deshalb zwanzig Ausgaben hinaus, an Heiligabend und am
ersten Weihnachtstag. Aufgefallen ist es erst danach, denn mechanisch war
alles richtig: Beide Tage sind Werktage im Sinne von `weekday() < 5`.

Drei Arten von Ruhetag, und sie werden verschieden gepflegt:

1. **Wochenende** - Samstag und Sonntag, aus dem Datum selbst.
2. **Gesetzliche Feiertage** - GERECHNET, nicht eingetippt. Eine Jahresliste
   von Hand waere im uebernaechsten Jahr still falsch, und still ist die
   gefaehrliche Richtung: Ein fehlender Eintrag faellt niemandem auf, er
   schickt einfach eine Mail.
3. **Redaktionspausen** - von Hand, in `PAUSEN`. Sie sind eine Entscheidung,
   keine Rechnung, und muessen deshalb dastehen.

Massgeblich ist Nordrhein-Westfalen, der Sitz der Redaktion. Fronleichnam und
Allerheiligen sind bundesweit KEINE Feiertage, in NRW schon. Wer hier auf die
neun bundeseinheitlichen Tage kuerzt, laesst an zwei Tagen im Jahr eine Mail
hinausgehen, an denen in Bonn niemand am Platz ist.

Diese Datei ist die EINZIGE Stelle, an der die Rechnung steht. `knowledge-hubs`
checkt sie in `versand-bericht.yml` und `versandkontrolle.yml` mit aus, genau
wie die Hubs es in `update-studies.yml` tun. Eine zweite Kopie waere eine
Kopie zu viel, siehe den Kommentar ueber ANKER_TAKT in `laufwache.py`.

Gegengeprueft am 25.12.2026 gegen feiertage-api.de fuer die Jahre 2026 bis
2030, NRW: 55 Tage, alle deckungsgleich. Der Gegentest steht in
`ruhetage_probe.py` und laeuft ohne Netz gegen eine mitgelieferte Abschrift.
"""

from __future__ import annotations

import datetime as dt

# --- Gesetzliche Feiertage in Nordrhein-Westfalen --------------------------

# Feste Tage: (Monat, Tag, Name)
FESTE = [
    (1, 1, "Neujahrstag"),
    (5, 1, "Tag der Arbeit"),
    (10, 3, "Tag der Deutschen Einheit"),
    (11, 1, "Allerheiligen"),
    (12, 25, "1. Weihnachtstag"),
    (12, 26, "2. Weihnachtstag"),
]

# Bewegliche Tage: Abstand zum Ostersonntag in Tagen.
BEWEGLICH = [
    (-2, "Karfreitag"),
    (1, "Ostermontag"),
    (39, "Christi Himmelfahrt"),
    (50, "Pfingstmontag"),
    (60, "Fronleichnam"),
]


def ostersonntag(jahr: int) -> dt.date:
    """Ostersonntag nach der gregorianischen Osterrechnung (Meeus/Butcher)."""
    a = jahr % 19
    b, c = divmod(jahr, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    ll = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ll) // 451
    monat, tag = divmod(h + ll - 7 * m + 114, 31)
    return dt.date(jahr, monat, tag + 1)


def feiertage(jahr: int) -> dict[dt.date, str]:
    """Alle gesetzlichen Feiertage eines Jahres in NRW, Datum -> Name."""
    ostern = ostersonntag(jahr)
    tage = {dt.date(jahr, mo, tg): name for mo, tg, name in FESTE}
    for abstand, name in BEWEGLICH:
        tage[ostern + dt.timedelta(days=abstand)] = name
    return tage


# --- Redaktionspausen ------------------------------------------------------

# Zwei Arten, und der Unterschied ist keine Formsache: Ein einmaliger Zeitraum
# laeuft ab, eine jaehrliche Pause nicht. Wer eine wiederkehrende Pause als
# einmaligen Zeitraum eintraegt, hat im naechsten Jahr wieder ein Weihnachten
# ohne Sperre - und merkt es erst, wenn die Mail drausssen ist.

# Einmalig, je Eintrag (erster Tag, letzter Tag, Grund) - BEIDE Tage gehoeren
# dazu. Ein Eintrag darf ueber den Jahreswechsel laufen.
#
# Peter am 25.12.2026: "Pause auch von heute bis morgen."
#
# Nur dieser eine Eintrag ist wirklich einmalig. Die Weihnachtspause gilt erst
# ab 2027 vom 24.12. an, und am 25.12.2026 war der 24. schon vorbei - deshalb
# steht 2026 hier und nicht in der jaehrlichen Liste. Gesperrt waeren der 25.
# und der 26. ohnehin, es sind gesetzliche Feiertage; der Eintrag haelt fest,
# was Peter gesagt hat.
PAUSEN = [
    ("2026-12-25", "2026-12-26", "Redaktionspause Weihnachten"),
]

# Jaehrlich wiederkehrend, je Eintrag ((Monat, Tag) erster, (Monat, Tag)
# letzter, erstes Jahr, Grund). Laeuft der Zeitraum ueber den Jahreswechsel,
# gehoert der Teil im neuen Jahr zur Pause des Vorjahres.
#
# Peter am 25.12.2026: "2027ff. Von 24.12. bis 26.12." Heiligabend ist KEIN
# gesetzlicher Feiertag und braucht diesen Eintrag deshalb wirklich. Der 25.
# und der 26. stehen ohnehin schon in FESTE - doppelt gesperrt schadet nicht,
# und ein Zeitraum, aus dem die Mitte fehlt, liest sich falsch.
#
# Peter am 25.12.2026 zur Jahreswechselpause: "Jedes Jahr". Sie steht deshalb
# hier und nicht als einmaliger Zeitraum in PAUSEN. Ab 2026, weil der erste
# dieser Zeitraeume am 31.12.2026 beginnt. Der Teil im Januar gehoert zur
# Pause des Vorjahres, darum rechnet pause() beide Jahre durch.
#
# Der 1.1. ist ohnehin Neujahrstag und der 6.1. in NRW KEIN Feiertag
# (Heilige Drei Koenige sind es nur in Baden-Wuerttemberg, Bayern und
# Sachsen-Anhalt) - ohne diesen Eintrag ginge am 6.1. also eine Mail hinaus.
PAUSEN_JAEHRLICH = [
    ((12, 24), (12, 26), 2027, "Redaktionspause Weihnachten"),
    ((12, 31), (1, 6), 2026, "Redaktionspause Jahreswechsel"),
]


def pause(d: dt.date) -> str:
    """Grund der Redaktionspause an diesem Tag, sonst leer."""
    for von, bis, grund in PAUSEN:
        if dt.date.fromisoformat(von) <= d <= dt.date.fromisoformat(bis):
            return grund
    for (vm, vt), (bm, btg), ab_jahr, grund in PAUSEN_JAEHRLICH:
        # Jahreswechsel: Ein Zeitraum vom 27.12. bis zum 02.01. ist im Januar
        # die Pause des VORjahres. Deshalb beide Lesarten pruefen.
        for jahr in (d.year, d.year - 1):
            if jahr < ab_jahr:
                continue
            von = dt.date(jahr, vm, vt)
            bis = dt.date(jahr, bm, btg)
            if bis < von:
                bis = dt.date(jahr + 1, bm, btg)
            if von <= d <= bis:
                return grund
    return ""


# --- Die eine Frage, die alle Aufrufer stellen -----------------------------


def ruht(d: dt.date) -> str:
    """Grund, warum an diesem Tag nichts hinausgeht - leer heisst: es geht.

    Die Reihenfolge ist die der Aussagekraft, nicht die des Zufalls: Faellt
    ein Feiertag auf einen Samstag, soll im Bericht der Feiertag stehen.
    """
    grund = pause(d)
    if grund:
        return grund
    grund = feiertage(d.year).get(d, "")
    if grund:
        return grund
    if d.weekday() == 5:
        return "Samstag"
    if d.weekday() == 6:
        return "Sonntag"
    return ""


def naechster_werktag(d: dt.date) -> dt.date:
    """Der erste Tag ab d, an dem etwas hinausgehen darf - d selbst zaehlt mit.

    Die Schleife ist begrenzt: Eine Pause, die laenger als ein Jahr laeuft, ist
    ein Tippfehler in PAUSEN und soll auffallen, statt die Kette haengen zu
    lassen.
    """
    for _ in range(366):
        if not ruht(d):
            return d
        d += dt.timedelta(days=1)
    raise ValueError(f"Ab {d} liegt ein Jahr ohne Werktag - PAUSEN pruefen.")


if __name__ == "__main__":
    import sys

    jahr = int(sys.argv[1]) if len(sys.argv) > 1 else dt.date.today().year
    print(f"Gesetzliche Feiertage {jahr} in NRW:")
    for tag, name in sorted(feiertage(jahr).items()):
        print(f"  {tag:%d.%m.%Y} {tag:%a}  {name}")
    print("\nRedaktionspausen, einmalig:")
    for von, bis, grund in PAUSEN:
        print(f"  {von} bis {bis}  {grund}")
    print("\nRedaktionspausen, jaehrlich:")
    for (vm, vt), (bm, btg), ab_jahr, grund in PAUSEN_JAEHRLICH:
        print(f"  {vt:02d}.{vm:02d}. bis {btg:02d}.{bm:02d}., ab {ab_jahr}  {grund}")
    print(f"\nRuhetage im Jahr {jahr}, der Reihe nach:")
    tag, vorher = dt.date(jahr, 1, 1), None
    while tag <= dt.date(jahr, 12, 31):
        grund = ruht(tag)
        if grund and grund not in ("Samstag", "Sonntag") and grund != vorher:
            print(f"  ab {tag:%d.%m.} {grund}")
        vorher = grund
        tag += dt.timedelta(days=1)
