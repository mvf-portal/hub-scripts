# hub-scripts

Die gemeinsamen Skripte der MVF-Knowledge-Hubs. Sie lagen bis zum 04.09.2026 in
jedem der zwoelf Portal-Repos als eigene Kopie - 96 Dateien, die von Hand
synchron gehalten werden mussten.

## Wie sie in die Portale kommen

Die Workflows der Portale holen dieses Repo zur Laufzeit:

```yaml
- name: Gemeinsame Skripte auschecken
  uses: actions/checkout@v4
  with:
    repository: mvf-portal/hub-scripts
    ref: stabil
    path: scripts/gemeinsam
```

und rufen danach `python scripts/gemeinsam/<skript>.py` auf, mit
`PYTHONPATH: scripts`, damit `thema.py` des Portals importierbar bleibt.

## Zwei Branches, mit Absicht

- **`main`** - hier wird entwickelt.
- **`stabil`** - das, was die zwoelf Portale jeden Morgen ausfuehren.

Ausgerollt wird mit einem Befehl:

```
git push origin main:stabil
```

Das ist der ganze Unterschied zum frueheren `vorlage-abgleich.py --uebernehmen`
ueber zwoelf Repos - aber es bleibt ein **bewusster** Schritt. Ein Checkout von
`main` haette geheissen: Jeder Commit laeuft am naechsten Morgen in zwoelf
Produktivsystemen, ohne dass jemand dazwischen zustimmt.

## Was hier NICHT hineingehoert

`thema.py` - das ist die einzige Datei, die sich von Portal zu Portal
inhaltlich unterscheidet, und sie bleibt dort. Ebenso die drei Workflows und
die HTML-Dateien: Sie tragen Platzhalter, die je Portal ersetzt werden.

Die drei Skripte, die es nur im Versorgungsforschungs-Portal gibt
(`ausschreibungen.py`, `radar_themen.py`), bleiben ebenfalls dort - sie laufen
zentral und nur einmal.

## Die DOI auf den Studienseiten, seit 01.12.2026

Die DOI steht in der `esummary`-Antwort, die `update_studies.py` ohnehin
abruft, im Feld `articleids`. Sie kostet also keinen zusaetzlichen Abruf und
kein NCBI-Kontingent. 99,0 Prozent der Studien fuehren eine (Stichprobe 200
aus 8.231 PMIDs, Saat 20261201, gemessen von der Sitzung Augenheilkunde am
01.12.2026). Gegengerechnet mit eigener Saat 7731 und 150 aus 9.012: 99,3
Prozent. Beide Zahlen tragen ihren Stand, die Grundgesamtheit waechst jede
Nacht.

**Genommen wird nur, was als `idtype` "doi" ausgewiesen ist UND mit `10.`
beginnt.** Das Feld `pii` traegt bei manchen Verlagen denselben Wert, bei
anderen eine Hausnummer wie `00006982-990000000-01604`. Eine falsche DOI
fuehrt den Leser auf eine fremde Arbeit, und das ist in einem
Rechercheportal der teuerste aller kleinen Fehler. Dieselbe Falle in anderer
Gestalt, von der Sitzung Augenheilkunde gefunden: PubMed nennt als
Registernamen oft `ClinicalTrials.gov`, auch wenn die Nummer eine
DRKS-Nummer ist, gesehen bei PMID 42745240. Verlaesslich ist das Praefix der
Nummer, nie der Name des Feldes daneben.

Drei Stellen zeigen sie, alle in `studienseiten.py`:

- strukturierte Daten: zweite Kennung mit `propertyID` DOI, und `sameAs`
  wird zur Liste aus PubMed-Adresse und `https://doi.org/<doi>`
- Metazeile: `DOI <a href=...>`, anklickbar und kopierbar
- Linkkasten: "Volltext suchen" ueber Unpaywall, das nur die DOI braucht

**Alte Datensaetze haben keine DOI.** Deshalb ueberall `s.get("doi")` und
kein `s["doi"]`, und ohne DOI bleibt jeder der drei Punkte weg. Ein toter
Knopf ist schlimmer als keiner. Geprueft mit je einem Datensatz mit und ohne
DOI: mit DOI drei Vorkommen von `doi.org` und eines von Unpaywall, ohne DOI
keines, und die strukturierten Daten bleiben in beiden Faellen gueltig.

## Der Nachtrag, `doi_nachtragen.py`, seit 18.12.2026

Alles, was vor dem 01.12.2026 aufgenommen wurde, fuehrt die drei Angaben
nicht. Das waren am 18.12.2026 **11.014 verschiedene PMIDs in 11.471
Eintraegen ueber 21 Archive**, also der ganze Bestand: Der Code lag bis zum
18.12.2026 nicht auf dem Zweig `stabil`, von dem der Nachtlauf holt, und ist
deshalb nie gelaufen.

```
py doi_nachtragen.py --probe 200    # nur messen, nichts schreiben
py doi_nachtragen.py --schreiben    # Nachtrag ueber den Bestand
```

Kostet kein Geld und kein Anthropic-Kontingent, nur NCBI-Abrufe, einen je
200 PMIDs.

**Der Nachtrag benutzt denselben Code, der nachts laeuft.** `fetch_meta()`
wird aus `update_studies.py` importiert, nicht nachgebaut. Haette man die
Extraktion hier ein zweites Mal geschrieben, liefen zwei Regeln nebeneinander
und gaeben nach der naechsten Berichtigung verschiedene Antworten. Die Regel
ist bei der DOI der ganze Punkt, siehe oben zu `pii`.

Zwei Dinge musste der Import umgehen, beide stehen als Kommentar in der
Datei: `update_studies.py` laedt `thema`, das es nur in den Portalordnern
gibt, und `portalwerte` sucht `portal.json` im laufenden Verzeichnis und
bricht sonst ab. Fuer `thema` steht ein Platzhalter in `sys.modules`, fuer
`portal.json` wird nur fuer die Dauer des Imports in irgendeinen Portalordner
gewechselt. `fetch_meta()` ruehrt aus beiden nichts an.

**Geschrieben wird nur, was das Skript selbst holt.** Journal, Autor, Datum
und die deutschen Texte bleiben unberuehrt, auch wenn `fetch_meta()` sie
mitliefert. Sie sind teils von Hand und teils vom Berichtigungslauf
veraendert worden, und ein Nachtrag, der sie ueberschriebe, machte
stillschweigend Redaktionsarbeit rueckgaengig.

**`doi`, `pubtype` und `errata` werden immer gesetzt, auch leer.** Eine leere
Angabe sagt "nachgesehen und nichts gefunden", ein fehlender Schluessel sagt
"nie nachgesehen". Bei Angaben, die nachreifen, ist das der Unterschied
zwischen einer Auskunft und einer Vermutung. Genau darin weicht der Nachtrag
vom Nachtlauf ab: `fetch_meta()` setzt die drei Felder nur, wenn sie etwas
enthalten. Neue Eintraege tragen also weiter keinen Schluessel, wenn die
Arbeit keine DOI fuehrt, und sehen damit aus wie nie nachgesehen. Ob der
Nachtlauf darin nachziehen soll, ist am 18.12.2026 offen.

Weil ein Eintrag ohne eines der drei Felder als offen gilt, laeuft das
Werkzeug beliebig oft: Was beim letzten Mal fehlschlug, faellt wieder an. Ein
Block, der scheitert, beendet den Lauf nicht. **Das Erratum reift nach**, ein
spaeterer Lauf findet also mehr als dieser. Dafuer muessten die drei Felder
geleert oder das Werkzeug um einen Schalter erweitert werden, der auch
vorhandene Eintraege noch einmal abruft. Den gibt es noch nicht.

## Publikationsart und Erratum, seit 02.12.2026

Peter am 02.12.2026: "Wir muessen publikationsart und errate mitaufnehmen."

Beides liegt in derselben `esummary`-Antwort wie Journal, Autor und DOI, in
den Feldern `pubtype` und `references`. **Kein zusaetzlicher Abruf, kein
NCBI-Kontingent.** In einer eigenen Stichprobe von 200 aus 9.018 PMIDs, Saat
2122, trugen 200 von 200 ein `pubtype` und 200 von 200 den Schluessel
`references`.

### pubtype wird ungefiltert uebernommen

Die Versuchung ist, "Journal Article" und die Research-Support-Zeilen
wegzuwerfen. Gemessen kostet die ganze Liste 30,4 Zeichen je Studie, also
268 KiB ueber 9.018 Studien in zwanzig Archiven, rund 13 KiB je Archiv.
Gefiltert waeren es 86 KiB, aber **134 von 200 Studien trugen dann gar keine
Art mehr**, und welche Art nichts sagt, waere unsere Wertung und nicht die
der Quelle. Fuer 182 KiB bleibt die Angabe, wie NLM sie indexiert hat.

In `pubtype` steht auch das **Studiendesign aus der Quelle**, von Hand
indexiert. In der Stichprobe 11 Observational Study, 8 Systematic Review, 7
Randomized Controlled Trial, 6 Meta-Analysis, 5 Scoping Review, dazu
Clinical Trial Protocol, Phase I und II, Network Meta-Analysis, Pragmatic
Clinical Trial und Consensus Statement. Genau diese Angabe ueberlaesst
`pick_studies()` bisher dem Sprachmodell. Dieselbe Lehre wie beim Journal
weiter oben in `fetch_meta()`: harte Fakten gehoeren nicht in die
Modellantwort. Umgestellt ist das noch nicht.

### Nur "Erratum in", und nur als Hinweis

`references` traegt vier `reftype`-Werte, und sie zeigen in **verschiedene
Richtungen**. "Erratum in" und "Comment in" heissen, zu DIESER Arbeit ist
etwas erschienen. "Comment on" und "Update of" heissen das Gegenteil, die
Arbeit IST der Kommentar oder die Berichtigung. Wer beides in einen Topf
wirft, haengt einer Studie eine Berichtigung an, die sie selbst ist.
Genommen wird allein "Erratum in".

**Ein Erratum ist keine Ruecknahme.** Oft berichtigt es eine Autorenangabe
oder eine Zahl. Deshalb steht auf der Seite, DASS es eines gibt und wo es
steht, und keine Zeile darueber, was es bedeutet. Im Bestand vom 02.12.2026
trug keine einzige Arbeit ein "Retraction in", gemessen ueber beide
NCBI-Schnittstellen.

**Das Feld reift nach.** Am Aufnahmetag ist ein Erratum oft noch nicht
eingetragen. Einmaliges Erfassen genuegt also nicht, spaetere Laeufe muessen
darueberlaufen. Ein Nachtragswerkzeug dafuer gibt es noch nicht, es waere
dasselbe, das die DOI fuer die alten Datensaetze nachtraegt.

### Wo es steht und was man sieht

| Stelle | Inhalt |
|---|---|
| `studien-archiv.json` | `pubtype` und `errata` als Listen, **auch leer** |
| Hubseite, JS-Block | `pubtype` und `errata` als Arrays ueber `jsl()` |
| Studienseite | Kasten ueber dem Text, Link auf die Berichtigung in PubMed |
| Studienseite, JSON-LD | `correction` im Block `isBasedOn` |

Eine leere Liste sagt "nachgesehen und nichts gefunden", ein fehlender
Schluessel sagt "nie nachgesehen". Bei einem Feld, das nachreift, ist das
der Unterschied zwischen einer Auskunft und einer Vermutung.

**Listen gehen nicht durch `js()`.** Das escapt HTML in einer Zeichenkette
und wuerde aus `["Letter"]` den Text `"['Letter']"` machen, also ein Literal
mit einer Zeichenkette statt eines Arrays. Dafuer gibt es `jsl()`.

**Die Publikationsart wird noch nicht angezeigt.** Jede Auswahl daraus waere
eine redaktionelle Entscheidung darueber, welche Art etwas sagt. Diese
Entscheidung liegt bei Peter und ist am 02.12.2026 nicht gefallen.

### Wie es geprueft ist

- Der eingebaute Block, aus der Datei geschnitten und mit `exec` auf echte
  `esummary`-Daten gelegt, also der Code, der nachts laeuft. 200 von 200
  Arten gefunden, ein Erratum, 24 verschiedene Arten.
- Dasselbe Erratum wie eine unabhaengige Messung derselben Probe, PMID
  42776257 mit der Berichtigung 43043433.
- Gegenprobe: kein "Comment in", "Comment on" oder "Update of" wird als
  Erratum vermerkt.
- Grenzfall ohne beide Felder: beide Listen leer, nichts wird erfunden.
- Studienseite mit und ohne Erratum gebaut. Mit: ein Kasten, Link dreimal,
  `correction` in den Daten. Ohne: kein Kasten, kein `correction`, JSON-LD
  in beiden Faellen gueltig.
- Der JS-Block mit dem **echten Parser** von Windows geprueft
  (`cscript //E:JScript`), fuenf boshafte Faelle: Anfuehrungszeichen,
  Backslash, `<script>`, Zeilenumbruch, beide Felder leer. Alle fuenf
  geparst, beide Felder in allen Faellen ein Array, das Script-Tag escapt.
  Ein Behelf mit einem Regex-Umbau nach JSON scheiterte und haette eine
  falsche Entwarnung gegeben.

### Kreuzprobe gegen die zweite Schnittstelle

Die Sitzung Augenheilkunde hat denselben Bestand ueber `efetch` gemessen,
ich ueber `esummary`, mit verschiedenen Saaten. Beide Richtungen stimmen
ueberein: 58 Arbeiten mit Erratum, 59 Eintraege, eine Arbeit mit zwei, alle
vom Typ ErratumIn, keine Ruecknahme. 46 Eintraege tragen Letter (23),
Editorial (22) oder Comment (1). Mein Erratum aus der eigenen Probe liegt in
ihren 58, und von ihren 58 fehlt keines in meiner Messung.
