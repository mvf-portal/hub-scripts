# Prueft spur_faellig() und naechster_termin() SO, wie sie in
# mailchimp_entwurf.py stehen: die Funktionen werden aus der Datei
# herausgeschnitten und in einem eigenen Rahmen ausgefuehrt. Kein Nachbau,
# sonst prueft die Probe ihre eigene Abschrift.
import ast
import datetime as dt
import pathlib
import sys
from zoneinfo import ZoneInfo

# Liegt neben mailchimp_entwurf.py und ruhetage.py; ein Pfad als Argument
# geht trotzdem, fuer den Abgleich einer anderen Arbeitskopie.
ordner = (pathlib.Path(sys.argv[1]) if len(sys.argv) > 1
          else pathlib.Path(__file__).resolve().parent)
sys.path.insert(0, str(ordner))
import ruhetage  # noqa: E402

quelle = (ordner / "mailchimp_entwurf.py").read_text(encoding="utf-8")
baum = ast.parse(quelle)
gesucht = {"spur_faellig", "naechster_termin"}
rahmen = {"dt": dt, "ruhetage": ruhetage, "WOCHENENDE_AUS": True,
          "TZ": ZoneInfo("Europe/Berlin"), "TERMIN_LOKAL": "10:00"}
gefunden = set()
for knoten in baum.body:
    if isinstance(knoten, ast.FunctionDef) and knoten.name in gesucht:
        exec(compile(ast.Module([knoten], []), "<aus der Datei>", "exec"), rahmen)
        gefunden.add(knoten.name)
assert gefunden == gesucht, f"nicht gefunden: {gesucht - gefunden}"

spur_faellig = rahmen["spur_faellig"]
naechster_termin = rahmen["naechster_termin"]
fehler = []


def melde(ok, text):
    print(("  OK   " if ok else "  FEHLT ") + text)
    if not ok:
        fehler.append(text)


f = dt.date.fromisoformat
print("Tagesspur:")
for tag, erwartet in (("2026-12-23", ""), ("2026-12-28", ""),
                      ("2026-12-25", "Redaktionspause Weihnachten"),
                      ("2026-12-31", "Redaktionspause Jahreswechsel"),
                      ("2027-01-06", "Redaktionspause Jahreswechsel"),
                      ("2027-01-07", ""), ("2027-01-09", "Samstag"),
                      ("2027-03-26", "Karfreitag"),
                      ("2027-05-27", "Fronleichnam"),
                      ("2027-12-24", "Redaktionspause Weihnachten")):
    ja, grund = spur_faellig("tag", f(tag))
    melde(ja == (erwartet == "") and grund == erwartet,
          f"{tag}: {'geht hinaus' if ja else grund}"
          + ("" if ja == (erwartet == "") and grund == erwartet
             else f"  (erwartet: {erwartet or 'geht hinaus'})"))

print("\nWochenspur (nur freitags):")
for tag, erwartet_ja in (("2027-01-08", True), ("2027-03-26", False),
                         ("2027-01-07", False), ("2027-01-01", False)):
    ja, grund = spur_faellig("woche", f(tag))
    melde(ja == erwartet_ja, f"{tag}: {'ja' if ja else 'nein, ' + grund}")

print("\nMonatsspur (erster Werktag):")
for tag, erwartet_ja in (("2027-01-01", False), ("2027-01-04", False),
                         ("2027-01-07", True), ("2027-02-01", True),
                         ("2027-03-01", True)):
    ja, grund = spur_faellig("monat", f(tag))
    melde(ja == erwartet_ja, f"{tag}: {'ja' if ja else 'nein, ' + grund}")

print("\nTerminrechnung, Lauf jeweils um 15:00 Ortszeit (10:00 ist dann vorbei,")
print("der Termin liegt also fruehestens am naechsten Werktag):")
TZ = ZoneInfo("Europe/Berlin")


class UhrStellen:
    """Gibt dt weiter, nur `datetime.now` liefert einen festen Zeitpunkt."""

    def __init__(self, jetzt):
        self._jetzt = jetzt

    def __getattr__(self, name):
        return getattr(dt, name)

    @property
    def datetime(self):
        jetzt = self._jetzt

        class Datum(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return jetzt

        return Datum


for lauf, erwartet in (("2026-12-24", "2026-12-28"),   # Heiligabend -> Montag
                       ("2026-12-30", "2027-01-07"),   # vor der Pause
                       # Karfreitag 26.03., Wochenende, Ostermontag 29.03. -
                       # der naechste Werktag ist erst der Dienstag. Und er
                       # liegt nach der Zeitumstellung vom 28.03., der Termin
                       # steht deshalb auf 08:00 UTC statt 09:00: beides mal
                       # 10:00 Ortszeit, genau wofuer TERMIN_LOKAL da ist.
                       ("2027-03-25", "2027-03-30"),
                       ("2027-01-11", "2027-01-12")):  # gewoehnlicher Montag
    rahmen["dt"] = UhrStellen(
        dt.datetime.fromisoformat(lauf + "T15:00:00").replace(tzinfo=TZ))
    ergebnis = naechster_termin()
    rahmen["dt"] = dt
    tag = ergebnis[:10]
    melde(tag == erwartet, f"Lauf {lauf} 15:00 -> Termin {ergebnis}"
          + ("" if tag == erwartet else f"  (erwartet: {erwartet})"))

print(f"\n{len(fehler)} Beanstandung(en).")
sys.exit(1 if fehler else 0)
