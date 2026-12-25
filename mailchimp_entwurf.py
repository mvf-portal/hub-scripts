#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Legt bei Mailchimp einen Kampagnen-ENTWURF fuer die Studien des Tages an.

Das Skript baut den fertigen Newsletter, legt ihn als Entwurf an, laesst ihn
vom Torwaechter pruefen und terminiert ihn auf TERMIN_LOKAL. Bis dahin ist er
in Mailchimp mit einem Klick absagbar - das Veto-Fenster ersetzt die Freigabe
von Hand.

Eine E-Mail geht nur noch heraus, wenn der Torwaechter etwas beanstandet: Dann
bekommt die Redaktion die Testausgabe mit dem Grund, und der Entwurf bleibt
liegen. Im Regelfall meldet der taegliche Sammelbericht ueber alle Hubs
(knowledge-hubs/scripts/versand_bericht.py), was terminiert wurde - eine
Meldung statt sechs Vorschauen.

Warum ueberhaupt ein Skript: Mailchimp hat die klassischen Automationen im
Juni 2025 abgeschaltet, darunter die RSS-Kampagne. Der Journey-Builder, der
sie ersetzt, kennt keinen RSS-Ausloeser. Uebrig bleibt die API.

Ablauf:
  1. juengsten Tag aus studien-archiv.json holen; ist er nicht von heute,
     endet das Skript ohne Entwurf - kein Versand ohne neue Studien.
  2. pruefen, ob fuer diesen Tag schon ein Entwurf besteht (doppelte Laeufe).
  3. Kampagne anlegen, Empfaenger ist der Tag "Studien-Newsletter Pubmed".
  4. Inhalt setzen - in der Fassung, die die Leserschaft sieht.
  5. Torwaechter pruefen lassen.
  6. Sauber: terminieren, keine E-Mail. Beanstandet: Inhalt mit Stopp-Kasten
     erneut setzen und als Testausgabe an die Redaktion schicken.

Aufruf:
    python scripts/mailchimp_entwurf.py            # Entwurf anlegen
    python scripts/mailchimp_entwurf.py --probe    # nur HTML nach _probe.html schreiben
    python scripts/mailchimp_entwurf.py --termin 11:00   # einmalig spaeter versenden
    python scripts/mailchimp_entwurf.py --neu      # Entwurf von heute verwerfen
    python scripts/mailchimp_entwurf.py --neu --auch-terminierte
                                                  # ... auch, wenn er schon terminiert ist
                                                   # und neu bauen

--neu ist fuer den Tag gedacht, an dem der Torwaechter morgens gestoppt hat
und die Ursache noch am selben Vormittag behoben wurde. Ohne den Schalter
haelt der liegengebliebene Entwurf den Tag blockiert - sein Titel traegt das
Datum, und Schritt 2 bricht daraufhin ab. Eine bereits **terminierte**
Kampagne wird nie angetastet.

Der Schluessel kommt aus der Umgebung (MAILCHIMP_API_KEY), niemals aus dem
Quelltext. Sein Anhaengsel nach dem Bindestrich ist das Rechenzentrum.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import sys
import time

import ruhetage
import sponsoren
import torwaechter
from html import escape
from zoneinfo import ZoneInfo

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_newsletter import load, utm            # gemeinsame Basis, kein zweiter Datenpfad
from thema import ANZAHL_SOLL                    # fuer den Hinweis an duennen Tagen

# Die Werte dieses Portals - Domain, Titel, Newsletter-Praefix -
# kommen seit dem 04.09.2026 zur Laufzeit aus portal.json, nicht mehr
# als Platzhalter beim Erzeugen des Portals. Erst dadurch laesst sich
# diese Datei gemeinsam nutzen.
import portalwerte
from portalwerte import (DATEI_PRAEFIX, DOMAIN, MC_GRUPPE_NAME, MC_PRAEFIX, MC_TAG_ID,
                         REPO, THEMA_ASCII, TITEL)

TZ = ZoneInfo("Europe/Berlin")

LIST_ID = "1c8fc10ec7"          # Zielgruppe "eRelation GESAMT"
# Tag "Studien-Newsletter <Titel>" (Tags sind statische Segmente). Die Nummer steht
# in der Adresszeile, wenn man den Tag in Mailchimp anklickt. Ohne sie faellt das
# Skript auf die Gruppe zurueck - siehe GRUPPE_NAME.
TAG_ID = MC_TAG_ID
# Dieselbe Bestellung kann auch als Gruppe vorliegen: Mailchimps eigene
# Anmeldeseite kann nur Gruppen setzen, keine Tags. Wer sich dort eintraegt,
# traegt nur diese - und bekaeme ohne die zweite Bedingung nie eine Ausgabe.
# Die API kennt Gruppen nicht unter der Nummer aus dem Formular (512), sondern
# unter einer eigenen Kennung; die wird zur Laufzeit ueber den Namen gesucht.
GRUPPE_NAME = MC_GRUPPE_NAME
FROM_NAME = "Monitor Versorgungsforschung"
REPLY_TO = "redaktion@m-vf.de"   # Antworten sollen in der Redaktion landen,
                                # nicht beim Redaktionssystem. Die Adresse muss in
                                # Mailchimp als Absender freigegeben sein.
# Kampagnenordner "Hubs" (seit 30.10.2026, Wunsch von Anke Heiser): Alle Hub-
# Ausgaben landen dort statt zwischen MVF-Newsletter und eBlasts. Mailchimp nimmt
# den Ordner nur beim Anlegen an - eine verschickte Kampagne laesst sich ueber
# die API nicht mehr verschieben (PATCH antwortet 200 und aendert nichts).
ORDNER_HUBS = "fc54b16261"
# Empfaenger der einzigen E-Mail, die dieses Skript noch verschickt: der
# Testausgabe im Stopp-Fall. Im Regelfall meldet der Sammelbericht.
SEITE = f"https://{DOMAIN}"   # DOMAIN kommt seit dem 04.09.2026 aus
                             # portal.json, nicht mehr aus einer Ersetzung
                             # beim Erzeugen des Portals.
FREIGABE_MAIL = "stegmaier@m-vf.de"

# Wann eine gepruefte Ausgabe rausgeht - **deutsche Ortszeit**, in
# Viertelstundenschritten (Mailchimp nimmt nichts anderes an). Bewusst nicht in
# UTC festgeschrieben: Eine feste UTC-Zeit verschoebe den Versand bei der
# Zeitumstellung um eine Stunde, ohne dass es jemand bemerkt - aus 09:00 wuerde
# im Winter 08:00. naechster_termin() rechnet deshalb von hier nach UTC um.
#
# Der naechtliche Lauf beginnt um 05:00 Ortszeit, die Sammelmeldung kommt um
# 05:45 (beides am 24.08.2026 um eine Stunde vorgezogen). Es bleiben also gut
# vier Stunden, in denen sich die Terminierung mit einem Klick absagen
# laesst. Dieses Fenster ist der ganze Sinn der Sache: Der
# Torwaechter faengt mechanischen Unfug, das Fenster faengt den inhaltlichen.
TERMIN_LOKAL = "10:00"

# Titel aller von hier erzeugten Kampagnen. Daran erkennt das Skript spaeter,
# was schon versendet wurde und was noch aussteht - Mailchimp fuehrt darueber
# selbst kein Buch, seit die RSS-Kampagne weg ist.
#
# **Der Praefix MUSS sich vom Schwesterportal unterscheiden.** Beide Portale
# schreiben in dasselbe Mailchimp-Konto. Am 17.08.2026 lief dieses Skript mit
# dem geerbten Praefix "MVF Studien-Newsletter" und meldete: "Entwurf besteht
# bereits" - es hatte den Entwurf des Versorgungsforschungs-Portals fuer seinen
# eigenen gehalten und legte gar keinen an.
#
# Und er darf mit dem anderen auch nicht *anfangen*: datum_aus_titel() prueft
# mit startswith(), also wuerde "MVF Studien-Newsletter <Titel> ..." drueben als
# eigene Kampagne durchgehen. Deshalb ein voellig eigener Name. Ein drittes
# Portal braucht wieder einen, der mit keinem der beiden beginnt.
PRAEFIX = MC_PRAEFIX
# Obergrenze, falls laenger nicht freigegeben wurde. Eine Ausgabe mit 80
# Studien liest niemand; der Rest bleibt im Archiv und im Hub sichtbar.
MAX_STUDIEN = 25

# =========================================================================
# Die drei Spuren (seit 13.11.2026)
# =========================================================================
# Zwanzig Hubs heissen fuer jemanden mit drei Interessen drei E-Mails am Tag.
# Das ist die Menge, bei der Leute abbestellen - nicht wegen des Inhalts,
# sondern wegen der Frequenz. Seit dem 13.11.2026 gibt es deshalb drei Spuren:
# taeglich wie bisher, woechentlich freitags, monatlich am ersten Werktag.
#
# **Was eine Spur ist und was nicht.** Eine Spur ist ein eigener
# Kampagnen-Praefix plus eine Bedingung auf EINE gemeinsame Gruppenmenge. Der ganze
# uebrige Apparat - Auswahl des Offenen, Torwaechter, Terminierung,
# Statusdatei - bleibt unveraendert, und das ist der Trick: `datum_aus_titel()`
# erkennt eine Kampagne an ihrem Praefix, also fuehrt JEDE Spur ihren eigenen
# Stand. Die Wochenausgabe bekommt damit von selbst genau das, was seit der
# letzten Wochenausgabe dazugekommen ist. Es braucht keinen zweiten
# Versandstatus und keine Sonderlogik ueber das Archiv.
#
# **Der Praefix muss sich unterscheiden, und zwar am Anfang.**
# `datum_aus_titel()` prueft mit startswith(). Ein Wochenpraefix, der mit dem
# Tagespraefix beginnt, liesse die Tagesspur Wochenausgaben fuer ihre eigenen
# halten - derselbe Fehler, der am 17.08.2026 zwischen zwei Portalen passiert
# ist. Deshalb wird "-Newsletter" ersetzt, nicht ergaenzt, und spur_setzen()
# bricht ab, wenn das nicht greift.
#
# **Der Tag bleibt der Tagesspur vorbehalten.** TAG_ID ist ein statisches
# Segment ohne Frequenzangabe; wer den Tag traegt, bekaeme sonst alle drei
# Spuren. Woche und Monat adressieren ausschliesslich ueber die Gruppen.
#
# **Warum EINE Frequenzmenge und nicht drei Gruppen je Hub.** Der erste
# Entwurf vom 13.11.2026 gab jedem Hub zwei zusaetzliche Gruppen. Beim
# Anlegen der vierzigsten kam Mailchimps Antwort: "Cannot have more than 60
# interests per list (across all categories)" - eine harte Grenze ueber ALLE
# Gruppenmengen der Liste hinweg. Mit zwanzig Hub-Gruppen, den redaktionellen
# Newslettern und vierzig Spur-Gruppen war das Kontingent voll, und es
# haette sich kein einziger Hub mehr anlegen lassen. Die 34 bereits
# angelegten Gruppen sind am selben Tag wieder entfernt worden.
#
# Stattdessen gibt es EINE Gruppenmenge "Wie oft sollen die Studien kommen"
# mit drei Gruppen - drei statt vierzig. Der Versand verknuepft sie mit der
# Hub-Gruppe: Hub UND Frequenz.
#
# **Der Preis:** Die Frequenz gilt fuer alle Hubs eines Menschen gleich. Wer
# drei Hubs bezieht, bekommt alle drei taeglich oder alle drei monatlich,
# nicht den einen so und den anderen anders. Fuer den Zweck - nicht jeder
# will jeden Tag Post - reicht das, und es ist die einzige Form, die in das
# Kontingent passt.
#
# **Wer nichts gewaehlt hat, bleibt auf der Tagesspur.** Die Tagesspur
# adressiert "Hub-Gruppe UND NICHT (woechentlich ODER monatlich)". Sonst
# verloere jeder heutige Abonnent seinen Newsletter in dem Augenblick, in dem
# die Frequenzmenge entsteht.
SPUREN = {
    "tag": {
        "praefix": None,          # MC_PRAEFIX unveraendert
        "frequenz": None,         # alles ausser Woche und Monat
        "max": MAX_STUDIEN,
        "tag_erlaubt": True,      # darf zusaetzlich ueber TAG_ID adressieren
        "wann": "werktags",
    },
    "woche": {
        "praefix": ("-Newsletter", "-Wochenausgabe"),
        "frequenz": "Einmal die Woche, freitags",
        "max": 40,
        "tag_erlaubt": False,
        "wann": "freitags",
    },
    "monat": {
        "praefix": ("-Newsletter", "-Monatsausgabe"),
        "frequenz": "Einmal im Monat",
        "max": 60,
        "tag_erlaubt": False,
        "wann": "erster Werktag im Monat",
    },
}
# Die Gruppenmenge, in der die Frequenz steht. Typ "radio": genau eine Wahl.
FREQUENZ_MENGE = "Wie oft sollen die Studien kommen"
SPUR = "tag"
# Ob --spur ueberhaupt gegeben wurde. OHNE den Schalter darf sich am Versand
# NICHTS aendern - das war die Zusage beim Bau der Spuren am 13.11.2026, und
# sie ist am selben Nachmittag gebrochen worden: Die Frequenzbedingung lief
# auch ohne --spur mit, Mailchimp wies das Segment ab ("conditions.1.
# condition_type ... should match one item from enum"), und der
# Newsletter-Schritt scheiterte in jedem Hub. Aufgefallen am Augenhub um
# 13:39 UTC, zwei Stunden nach dem Einspielen.
SPUR_GESETZT = False


def spur_setzen(name: str) -> None:
    """Schaltet Praefix, Gruppe und Obergrenze auf eine der drei Spuren.

    Wird NUR von main() aufgerufen, und ohne --spur gar nicht: Ein Lauf ohne
    Schalter verhaelt sich Byte fuer Byte wie vor dem 13.11.2026.
    """
    global SPUR, SPUR_GESETZT, PRAEFIX, GRUPPE_NAME, MAX_STUDIEN, TAG_ID, STATUSDATEI
    if name not in SPUREN:
        raise SystemExit(f"Unbekannte Spur '{name}'. Bekannt: {', '.join(SPUREN)}")
    SPUR = name
    SPUR_GESETZT = True
    s = SPUREN[name]
    if s["praefix"]:
        alt, neu_ = s["praefix"]
        if alt not in MC_PRAEFIX:
            raise SystemExit(
                f"Der Praefix dieses Portals ('{MC_PRAEFIX}') enthaelt '{alt}' "
                f"nicht, der Spur-Praefix liesse sich nur anhaengen - und ein "
                f"angehaengter Praefix beginnt mit dem Tagespraefix. Die "
                f"Tagesspur wuerde die Ausgaben dieser Spur fuer ihre eigenen "
                f"halten. Bitte mc_praefix in portal.json anpassen.")
        PRAEFIX = MC_PRAEFIX.replace(alt, neu_)
        if PRAEFIX.startswith(MC_PRAEFIX) or MC_PRAEFIX.startswith(PRAEFIX):
            raise SystemExit(
                f"'{PRAEFIX}' und '{MC_PRAEFIX}' beginnen gleich - siehe oben.")
    MAX_STUDIEN = s["max"]
    if not s["tag_erlaubt"]:
        TAG_ID = 0
    # Eigene Statusdatei je Spur. Ohne sie ueberschriebe die Freitagsausgabe
    # den Tagesbericht, und der Sammelbericht ueber alle Hubs meldete fuer
    # diesen Hub die Wochenausgabe als Tagesversand.
    global STATUSDATEI
    STATUSDATEI = f"versand-status-{name}.json"
    print(f"Spur '{name}': Praefix '{PRAEFIX}', Gruppe '{GRUPPE_NAME}'"
          + (f" UND Frequenz '{s['frequenz']}'" if s["frequenz"]
             else " OHNE Woche und Monat")
          + f", hoechstens {MAX_STUDIEN} Studien.")


def spur_faellig(spur: str, heute: dt.date) -> tuple[bool, str]:
    """Ist diese Spur heute dran? Gibt (ja/nein, Begruendung) zurueck."""
    if spur == "tag":
        # Zwei verschiedene Dinge, deshalb zwei Bedingungen: Das Wochenende
        # haengt an WOCHENENDE_AUS und laesst sich abschalten. Ein Feiertag
        # und eine Redaktionspause sind keine Einstellung - sie gelten.
        grund = ruhetage.ruht(heute)
        if grund and (WOCHENENDE_AUS or grund not in ("Samstag", "Sonntag")):
            return False, grund
        return True, ""
    if spur == "woche":
        # Freitag. Faellt er aus, laeuft die Ausgabe am naechsten Lauf mit -
        # die Auswahl haengt am letzten Versand, nicht am Kalender. Das gilt
        # auch fuer einen Karfreitag: Dann kommt die Wochenausgabe eine Woche
        # spaeter und traegt beide Wochen.
        if heute.weekday() != 4:
            return False, "nicht Freitag"
        grund = ruhetage.ruht(heute)
        return (False, grund) if grund else (True, "")
    if spur == "monat":
        # Erster Werktag des Monats, und Werktag heisst hier: kein Wochenende,
        # kein Feiertag, keine Pause. Der Januar ist der Grund, warum das
        # zaehlt - der 1. ist immer Neujahrstag, und 2027 faellt er auf einen
        # Freitag. Der erste Werktag ist dann der 7., nicht der 1. oder 4.
        grund = ruhetage.ruht(heute)
        if grund:
            return False, grund
        erster = ruhetage.naechster_werktag(heute.replace(day=1))
        return heute == erster, f"nicht der erste Werktag (das waere der {erster})"
    return False, "unbekannte Spur"

# Tagesbericht fuer den Sammelbericht ueber alle Hubs.
STATUSDATEI = "versand-status.json"

MONATE = ["Januar", "Februar", "März", "April", "Mai", "Juni",
          "Juli", "August", "September", "Oktober", "November", "Dezember"]

# Farben des Hubs seit der Umstellung auf das MVF-Erscheinungsbild.
BLAU, GOLD, GOLD_TIEF = "#0051A1", "#BE9E53", "#8A6E28"

# MVF setzt ausschliesslich Lato - auch hier. In E-Mails laesst sich das aber
# nur anbieten, nicht erzwingen: Outlook rendert mit der Word-Engine und kennt
# @font-face nicht, Gmail entfernt es. Apple Mail und iOS laden die Schrift,
# alle anderen fallen auf Helvetica/Arial zurueck - dieselbe humanistische
# Grotesk-Anmutung, keine Serifen. Kein Georgia mehr: Eine Serifenschrift
# widerspricht dem Erscheinungsbild deutlicher als eine Ersatz-Grotesk.
FONT = "'Lato',Helvetica,Arial,sans-serif"
# Bewusst verkettet und kein f-String: Der Block besteht aus CSS-Regeln,
# und in einem f-String muesste jede ihrer geschweiften Klammern
# verdoppelt werden. Ein vergessenes Paar faellt erst im ausgelieferten
# Newsletter auf.
SCHRIFT_EINBINDEN = (
    '<style type="text/css">\n'
    "@font-face{font-family:'Lato';font-style:normal;font-weight:400;\n"
    "  src:url('https://" + DOMAIN + "/fonts/lato-400.woff2') format('woff2');}\n"
    "@font-face{font-family:'Lato';font-style:normal;font-weight:700;\n"
    "  src:url('https://" + DOMAIN + "/fonts/lato-700.woff2') format('woff2');}\n"
    "</style>"
)


def lang(iso: str) -> str:
    d = dt.date.fromisoformat(iso)
    return f"{d.day}. {MONATE[d.month - 1]} {d.year}"


# --------------------------------------------------------------- Newsletter

def studie_html(e: dict) -> str:
    """Eine Studie als Tabellenzeile - Outlook rendert mit der Word-Engine."""
    pubmed = utm(f"https://pubmed.ncbi.nlm.nih.gov/{e['pmid']}/", "email", "studie")
    kopf = "  ·  ".join(x for x in (e.get("author"), e.get("pubdate")) if x)
    titel = escape(e["title"])
    quelle = " · ".join(x for x in (e.get("journal"), str(e.get("year") or "")) if x)
    return f"""
    <tr><td style="padding:22px 28px 0;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
        <tr><td style="border-top:1px solid #D0D8E4;padding-top:20px;">
          <h2 style="margin:0 0 6px;font:bold 19px/1.35 {FONT};color:{BLAU};">
            <a href="{escape(pubmed)}" style="color:{BLAU};text-decoration:none;">{titel}</a>
          </h2>
          <p style="margin:0 0 10px;font:12px/1.5 {FONT};color:#545C63;">{escape(quelle)}</p>
          {f'<p style="margin:0 0 8px;font:italic 13px {FONT};color:#545C63;">{escape(kopf)}</p>' if kopf else ''}
          <p style="margin:0 0 10px;font:15px/1.65 {FONT};color:#333;">{escape(e["sum"])}</p>
          <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%">
            <tr><td style="background:#F7FAFD;border-left:3px solid {BLAU};padding:10px 14px;
                           font:15px/1.6 {FONT};color:#222;">
              <strong>Ergebnis:</strong> {escape(e["result"])}</td></tr>
          </table>
          {f'<p style="margin:8px 0 0;font:13px/1.6 {FONT};color:#545C63;"><strong>Übertragbarkeit:</strong> {escape(e["transfer"])}</p>' if e.get("transfer") else ''}
          <p style="margin:10px 0 0;font:13px {FONT};">
            <a href="{escape(pubmed)}" style="color:{GOLD_TIEF};">Studie in PubMed ansehen &rarr;</a></p>
        </td></tr>
      </table>
    </td></tr>"""


def tage(studien: list[dict]) -> list[str]:
    """Die vertretenen Aufnahmetage, neueste zuerst."""
    gesehen: list[str] = []
    for e in studien:
        if e["aufgenommen"] not in gesehen:
            gesehen.append(e["aufgenommen"])
    return gesehen


def einleitung(studien: list[dict]) -> str:
    """Sagt, welchen Zeitraum die Ausgabe abdeckt - eine Ausgabe kann mehrere
    Tage nachholen, wenn zwischendurch keine freigegeben wurde."""
    t = tage(studien)
    zeitraum = (f"vom {escape(lang(t[0]))}" if len(t) <= 1
                else f"vom {escape(lang(t[-1]))} bis {escape(lang(t[0]))}")
    return (f"Eine Auswahl aus den PubMed-Neuzugängen {zeitraum}, auf Deutsch "
            f"zusammengefasst und jeweils mit den konkreten Ergebniszahlen versehen.")


def studienteil(studien: list[dict]) -> str:
    """Die Studien, bei mehreren Tagen mit Tagesbalken dazwischen."""
    mehrtaegig = len(tage(studien)) > 1
    teile, letzter = [], None
    for e in studien:
        if mehrtaegig and e["aufgenommen"] != letzter:
            teile.append(tagesbalken(e["aufgenommen"]))
            letzter = e["aufgenommen"]
        teile.append(studie_html(e))
    return "".join(teile)


def tagesbalken(datum: str) -> str:
    """Trennt die Tage, wenn eine Ausgabe mehrere umfasst."""
    return f"""
    <tr><td style="padding:26px 28px 0;">
      <p style="margin:0;font:bold 11px/1.4 {FONT};letter-spacing:1.5px;
                text-transform:uppercase;color:{GOLD_TIEF};">
        Aufgenommen am {escape(lang(datum))}</p>
    </td></tr>"""


def newsletter_html(studien: list[dict], hinweis: str = "",
                    rubriken: str = "") -> str:
    """Die vollstaendige E-Mail.

    `hinweis` erscheint nur in der Testausgabe, `rubriken` nur, wenn sich
    an Ausschreibungen oder News seit der letzten Ausgabe etwas geaendert
    hat (siehe rubriken_html).
    """
    dl = f"https://{DOMAIN}/download"
    p = "utm_source=newsletter&amp;utm_medium=email&amp;utm_campaign=studien-entwurf"
    return f"""{SCHRIFT_EINBINDEN}
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#EDF2FA;margin:0;padding:0;">
<tr><td align="center" style="padding:24px 12px;">
  <table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" style="width:600px;max-width:600px;background:#ffffff;">
    {hinweis}
    <!-- Logo auf weissem Grund: Die Wortmarke ist blau-gold, auf dem blauen
         Kopf ginge der blaue Anteil unter. Viele Programme laden Bilder erst
         auf Klick - deshalb traegt sie einen Alternativtext, und die
         Absenderzeile darunter wiederholt den Namen in Schrift. -->
    <tr><td style="background:#ffffff;padding:18px 28px 14px;">
      <a href="https://{DOMAIN}/?{p}&amp;utm_content=logo" style="text-decoration:none;">
        <img src="https://{DOMAIN}/logo/mvf-logo.png" width="170" height="45"
             alt="Monitor Versorgungsforschung"
             style="display:block;border:0;width:170px;height:auto;"></a>
    </td></tr>

    <tr><td style="background:{BLAU};padding:22px 28px;">
      <p style="margin:0;font:bold 12px/1.5 {FONT};letter-spacing:1.5px;color:#C9DCF2;">
        VOM KNOWLEDGE-HUB VON MONITOR VERSORGUNGSFORSCHUNG</p>
      <p style="margin:4px 0 0;font:bold 24px/1.3 {FONT};color:#ffffff;">
        Neueste Studien - {THEMA_ASCII}</p>
      <p style="margin:6px 0 0;font:13px/1.5 {FONT};color:#D8E5F5;">
        Ausgabe vom {escape(lang(tage(studien)[0]))}</p>
    </td></tr>

    <tr><td style="padding:24px 28px 4px;">
      <p style="margin:0;font:15px/1.65 {FONT};color:#333;">
        {einleitung(studien)} Ausgewählt wird nach Übertragbarkeit auf das
        deutsche Versorgungssystem. Die vollständige Auswahl samt Archiv finden Sie im
        <a href="https://{DOMAIN}/?{p}&amp;utm_content=intro" style="color:{BLAU};font-weight:bold;">Knowledge-Hub</a>.</p>
    </td></tr>
{studienteil(studien)}
{rubriken}
    <tr><td style="padding:30px 28px 0;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"
             style="background:#F7FAFD;border:1px solid #D0D8E4;">
        <tr><td style="padding:18px 22px;">
          <p style="margin:0 0 4px;font:bold 15px/1.4 {FONT};color:{BLAU};">
            Diese Ausgabe herunterladen</p>
          <p style="margin:0 0 12px;font:13px/1.6 {FONT};color:#545C63;">
            Word zum Weiterverarbeiten, Excel zum Auswerten &ndash; jeweils auf dem Stand dieser Ausgabe.</p>
          <p style="margin:0;font:14px/2 {FONT};">
            <a href="{dl}/studien-aktuell.docx?{p}&amp;utm_content=dl-word" style="color:{GOLD_TIEF};font-weight:bold;">&#10515; Word (.docx)</a>
            &nbsp;&nbsp;|&nbsp;&nbsp;
            <a href="{dl}/studien-aktuell.csv?{p}&amp;utm_content=dl-excel" style="color:{GOLD_TIEF};font-weight:bold;">&#10515; Excel (.csv)</a></p>
          <p style="margin:12px 0 0;padding-top:12px;border-top:1px solid #D0D8E4;font:13px/1.7 {FONT};color:#545C63;">
            Das <strong>vollständige Archiv</strong> aller bisher vorgestellten Studien:
            <a href="{dl}/studien-archiv.docx?{p}&amp;utm_content=dl-archiv-word" style="color:{GOLD_TIEF};">Word</a> &middot;
            <a href="{dl}/studien-archiv.csv?{p}&amp;utm_content=dl-archiv-excel" style="color:{GOLD_TIEF};">Excel</a></p>
        </td></tr>
      </table>
    </td></tr>

    <tr><td style="padding:26px 28px 0;" align="center">
      <table role="presentation" cellpadding="0" cellspacing="0" border="0">
        <tr><td style="background:{GOLD};">
          <a href="https://{DOMAIN}/?{p}&amp;utm_content=cta"
             style="display:inline-block;padding:13px 28px;font:bold 15px {FONT};color:#2A2207;text-decoration:none;">
            Zum MVF-Knowledge-Hub</a>
        </td></tr>
      </table>
      <p style="margin:12px 0 0;font:13px/1.6 {FONT};color:#545C63;">
        56 Fachdatenbanken, 29 davon mit Direktsuche &ndash; ein Suchbegriff, alle Quellen.</p>
    </td></tr>
{takthinweis(p)}
    <tr><td style="padding:28px;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
        <tr><td style="border-top:1px solid #D0D8E4;padding-top:18px;font:12px/1.7 {FONT};color:#777;">
          {sponsor_fuss()}
          <p style="margin:0 0 8px;">
            <strong>Monitor Versorgungsforschung</strong><br>
            eRelation AG &ndash; Content in Health<br>
            *|HTML:LIST_ADDRESS_HTML|*</p>
          <p style="margin:0;">
            Sie erhalten diese E-Mail, weil Sie den Studien-Newsletter abonniert haben.<br>
            <a href="*|UNSUB|*" style="color:#777;">Abmelden</a> &middot;
            <a href="https://{DOMAIN}/newsletter.html?{p}&amp;utm_content=fuss-einstellungen" style="color:#777;">Einstellungen ändern</a> &middot;
            <a href="https://{DOMAIN}/#datenschutz" style="color:#777;">Datenschutz</a></p>
        </td></tr>
      </table>
    </td></tr>
  </table>
</td></tr>
</table>"""


# ------------------------------------------------------ Rubriken (Punkt C)
# Beide erscheinen NUR, wenn sich seit der letzten versendeten Ausgabe etwas
# geaendert hat - Entscheidung des Herausgebers vom 28.08.2026. Ausschreibungen
# aendern sich im Wochen-, nicht im Tagesrhythmus; stuende die Rubrik jeden Tag
# darin, waere sie nach drei Ausgaben unsichtbar. Verglichen wird ueber eine
# Signatur der Adressen, die in versand-status.json mitgeschrieben wird.

# Hoechstens so viele Zeilen je Rubrik. Der Newsletter ist die Studienauswahl;
# die Rubriken sind Beiwerk und duerfen sie nicht ueberwachsen.
RUBRIK_MAX = 3


def signatur(adressen: list[str]) -> str:
    """Ein kurzer Fingerabdruck einer Rubrik - unabhaengig von der Reihenfolge."""
    if not adressen:
        return ""
    roh = "|".join(sorted(adressen))
    return hashlib.sha1(roh.encode("utf-8")).hexdigest()[:16]


def radar_eintraege() -> list[dict]:
    """Die offenen Ausschreibungen des eigenen Themengebiets.

    Geholt ueber `radar_hinweis.gliederung()` - dieselbe Quelle wie die Karte
    auf der Seite, damit Newsletter und Hub nicht auseinanderlaufen. Faellt
    der Abruf aus, entfaellt die Rubrik; sie ist Beiwerk, kein Grund, eine
    Ausgabe zu verzoegern.
    """
    try:
        import radar_hinweis
        daten = radar_hinweis.gliederung()
        slug = json.loads(pathlib.Path("portal.json").read_text(
            encoding="utf-8")).get("SLUG")
    except Exception as fehler:  # noqa: BLE001 - Beiwerk darf ausfallen
        print(f"Radar-Rubrik entfaellt: {fehler}")
        return []
    heute = dt.datetime.now(TZ).date()
    for gebiet in daten.get("themen") or []:
        if gebiet.get("slug") != slug:
            continue
        # Im Browser rechnet die Seite die Fristen nach; hier muss es das
        # Skript tun, sonst steht im Newsletter eine abgelaufene Frist.
        return [e for e in gebiet.get("ausschreibungen") or []
                if (e.get("frist") or "9999") >= heute.isoformat()][:RUBRIK_MAX]
    return []


def zulassung_eintraege() -> list[dict]:
    """Neue Arzneimittel und DiGA des eigenen Themengebiets.

    Dieselbe Quelle wie die Hinweiskarte auf der Seite - `zulassungen.json`
    aus dem Versorgungsforschungs-Hub -, damit Newsletter und Hub nicht
    auseinanderlaufen. Faellt der Abruf aus, entfaellt die Rubrik; sie ist
    Beiwerk und kein Grund, eine Ausgabe zu verzoegern.

    **Anders als beim Radar wird hier nichts nachgerechnet.** Eine Zulassung
    laeuft nicht ab; die Liste ist gueltig, bis der naechste Lauf sie
    fortschreibt.
    """
    try:
        import zulassungen_hinweis
        daten = zulassungen_hinweis.daten_holen()
        slug = json.loads(pathlib.Path("portal.json").read_text(
            encoding="utf-8")).get("SLUG")
    except Exception as fehler:  # noqa: BLE001 - Beiwerk darf ausfallen
        print(f"Zulassungs-Rubrik entfaellt: {fehler}")
        return []
    meine = [e for e in daten.get("eintraege") or []
             if slug in (e.get("hubs") or [])]
    # Schon absteigend sortiert, aber nicht darauf verlassen: Die Datei wird
    # von einem anderen Skript geschrieben, und eine Annahme ueber fremde
    # Sortierung ist eine Annahme zu viel.
    meine.sort(key=lambda e: e.get("datum") or "", reverse=True)
    return meine[:RUBRIK_MAX]


# Wie die vier Stufen im Newsletter heissen. **Die Stufe muss dastehen**:
# Stuende "empfiehlt die Zulassung" neben "ist zugelassen", hielte der Leser
# beides fuer dasselbe - und die Empfehlung ist der Vorsprung von zwei
# Monaten, nicht die Zulassung.
STUFEN = {
    "zulassung": ("Zugelassen", "#0051A1"),
    "gutachten": ("Empfohlen", "#8A5608"),
    "diga": ("DiGA aufgenommen", "#0E5A5E"),
    "diga-streichung": ("DiGA gestrichen", "#973030"),
    # **Die Behoerde gehoert in die Marke.** Seit dem 22.10.2026 liefert der
    # Radar auch amerikanische Erstzulassungen. Ohne diese beiden Zeilen
    # fiele eine FDA-Zulassung auf den Standardwert unten zurueck und stuende
    # im Newsletter als "Zugelassen" in der Hausfarbe - also als
    # europaeische Zulassung. Das waere der teuerste Fehler dieser Rubrik:
    # Der Leser schloesse auf Verfuegbarkeit und Erstattung in Deutschland.
    "fda": ("FDA zugelassen", "#4B3E80"),
    "fda-wartet": ("FDA zugelassen", "#4B3E80"),
}


def news_eintraege() -> list[dict]:
    """Die Beitraege, die scharf vorher `newsfeed.py` in index.html gesetzt hat.

    Aus der Seite gelesen und nicht neu gesucht: Newsletter und Hub sollen
    dieselben Beitraege zeigen, und der Workflow hat den Block Minuten vorher
    geschrieben.
    """
    try:
        seite = pathlib.Path("index.html").read_text(encoding="utf-8")
    except OSError:
        return []
    m = re.search(r"const NEWS = \[(.*?)\];", seite, re.S)
    if not m:
        return []
    eintraege = []
    for stueck in re.finditer(
            r'\{titel:"(.*?)", datum:"(.*?)", url:"(.*?)"\}', m.group(1)):
        eintraege.append({"titel": json.loads(f'"{stueck.group(1)}"'),
                          "datum": stueck.group(2), "url": stueck.group(3)})
    return eintraege[:RUBRIK_MAX]


def rubrik_html(ueberschrift: str, unterzeile: str, zeilen: list[str],
                knopf: tuple[str, str] | None = None) -> str:
    """Ein Kasten im Stil des Download-Kastens - oder nichts."""
    if not zeilen:
        return ""
    knopfzeile = ""
    if knopf:
        knopfzeile = (
            f'\n          <p style="margin:12px 0 0;font:14px/1.7 {FONT};">'
            f'<a href="{knopf[1]}" style="color:{GOLD_TIEF};font-weight:bold;">'
            f'{knopf[0]} &#8599;</a></p>')
    return f"""
    <tr><td style="padding:26px 28px 0;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"
             style="background:#F7FAFD;border:1px solid #D0D8E4;">
        <tr><td style="padding:18px 22px;">
          <p style="margin:0 0 4px;font:bold 15px/1.4 {FONT};color:{BLAU};">
            {ueberschrift}</p>
          <p style="margin:0 0 12px;font:13px/1.6 {FONT};color:#545C63;">
            {unterzeile}</p>
          {"".join(zeilen)}{knopfzeile}
        </td></tr>
      </table>
    </td></tr>"""


def rubriken_html(radar: list[dict], news: list[dict],
                  zulassungen: list[dict] | None = None) -> str:
    """Die Rubriken, soweit sie heute etwas Neues zu sagen haben.

    `zulassungen` hat einen Vorgabewert, damit der zweite Aufrufer (die
    Testausgabe) unveraendert weiterlaeuft.
    """
    p = "utm_source=newsletter&amp;utm_medium=email&amp;utm_campaign=rubriken"
    teile = []

    zeilen = []
    for e in (zulassungen or []):
        # **Der Rueckfall darf nichts behaupten.** Bis zum 22.10.2026 fiel
        # eine unbekannte Stufe auf "Zugelassen" zurueck - eine Vermutung, die
        # sich als Tatsache liest. Kommt eine fuenfte Stufe hinzu und wird
        # hier vergessen, steht jetzt das neutrale "Neu" da: sichtbar
        # unfertig, aber nicht falsch.
        marke, farbe = STUFEN.get(e.get("stufe", ""), ("Neu", "#5A6B7D"))
        datum = ""
        try:
            datum = dt.date.fromisoformat(e["datum"]).strftime("%d.%m.%Y")
        except (ValueError, KeyError):
            pass
        # Nur Felder, die immer gefuellt sind: stufe, datum, name, satz, url.
        # `wirkstoff` fehlt bei jeder DiGA, `atc` bei acht von 48 - fest
        # eingesetzt haette die Rubrik an jedem zweiten Eintrag ein Loch.
        # Gemessen am 22.10.2026 an der ganzen Datei, nicht am Einzelfall.
        stoff = e.get("wirkstoff") or ""
        zeilen.append(
            f'<p style="margin:0 0 10px;font:14px/1.5 {FONT};color:#333;">'
            f'<a href="{escape(e.get("url", ""))}" style="color:{BLAU};font-weight:bold;">'
            f'{escape(e.get("name", ""))}</a>'
            + (f' <span style="font:12px/1.5 {FONT};color:#545C63;">'
               f'{escape(stoff)}</span>' if stoff else "")
            + f'<br><span style="font:12px/1.5 {FONT};color:{farbe};'
              f'font-weight:bold;">{marke}</span>'
            + (f'<span style="font:12px/1.5 {FONT};color:#545C63;">'
               f' &middot; {datum}</span>' if datum else "")
            + f'<br><span style="font:13px/1.5 {FONT};color:#333;">'
              f'{escape(e.get("satz", ""))}</span></p>')
    teile.append(rubrik_html(
        "Neu zugelassen und empfohlen",
        # Der Einleitungssatz muss alle Quellen nennen, die in der Rubrik
        # auftauchen koennen - sonst steht unter einer Ueberschrift, die
        # &bdquo;der EMA&ldquo; sagt, eine amerikanische Zulassung. Seit dem
        # 22.10.2026 sind es drei Behoerden.
        "Arzneimittel der Europ&auml;ischen Arzneimittel-Agentur, Erstzulassungen "
        "der US-Beh&ouml;rde FDA und digitale Gesundheitsanwendungen des BfArM. "
        "&bdquo;Empfohlen&ldquo; hei&szlig;t: Der Ausschuss hat die Zulassung "
        "empfohlen, die EU-Kommission hat noch nicht entschieden. "
        "&bdquo;FDA zugelassen&ldquo; hei&szlig;t: in den USA zugelassen, "
        "nicht in der EU.",
        zeilen,
        ("Alle Eintr&auml;ge im Zulassungs-/DiGA-Radar",
         f"https://wissen.m-vf.de/zulassungen.html?{p}")))

    zeilen = []
    for e in radar:
        frist = dt.date.fromisoformat(e["frist"]).strftime("%d.%m.%Y")
        zeilen.append(
            f'<p style="margin:0 0 10px;font:14px/1.5 {FONT};color:#333;">'
            f'<a href="{escape(e["url"])}" style="color:{BLAU};font-weight:bold;">'
            f'{escape(e["titel"])}</a><br>'
            f'<span style="font:12px/1.5 {FONT};color:#545C63;">'
            f'Frist: {frist} &middot; {escape(e.get("quelle", ""))}</span></p>')
    teile.append(rubrik_html(
        "Neue Ausschreibungen zu diesem Themenfeld",
        "Offene F&ouml;rderbekanntmachungen aus Bund, DFG und grants.gov. "
        "Ma&szlig;geblich ist stets die Bekanntmachung selbst.",
        zeilen,
        ("Alle Ausschreibungen im Radar",
         f"https://wissen.m-vf.de/ausschreibungen.html?{p}")))

    zeilen = []
    for e in news:
        datum = ""
        try:
            datum = dt.date.fromisoformat(e["datum"]).strftime("%d.%m.%Y")
        except ValueError:
            pass
        zeilen.append(
            f'<p style="margin:0 0 10px;font:14px/1.5 {FONT};color:#333;">'
            f'<a href="{escape(e["url"])}" style="color:{BLAU};font-weight:bold;">'
            f'{escape(e["titel"])}</a>'
            + (f'<br><span style="font:12px/1.5 {FONT};color:#545C63;">{datum}'
               f'</span>' if datum else "") + "</p>")
    teile.append(rubrik_html(
        "Ausgesuchte News zu diesem Themenfeld",
        "Beitr&auml;ge aus dem Portal von &bdquo;Monitor Versorgungsforschung&ldquo; "
        "(www.m-vf.de).",
        zeilen))

    return "".join(teile)


# ------------------------------------------------------ Hinweis auf den Takt
#
# Seit dem 13.11.2026 kann jede:r waehlen, wie oft die Studien kommen sollen.
# Gemessen am 20.11.2026, eine Woche spaeter: Von rund 250 Bestellungen ueber
# alle zwanzig Hubs hatten GENAU FUENF Personen je eine Wahl getroffen - eine
# taeglich, zwei woechentlich, zwei monatlich. Deshalb liefen an jenem Freitag
# fuenfzehn von zwanzig Wochenausgaben ins Leere.
#
# Das lag nicht an der Wahl, sondern daran, dass sie niemand kannte: Sie steht
# auf der Anmeldeseite, und wer laengst angemeldet ist, sieht die nie wieder.
#
# DER KASTEN RAEUMT SICH SELBST AB. Ein Hinweis, der bleibt, ist nach drei
# Ausgaben Tapete und verdeckt dann den naechsten, der wirklich zaehlt. Nach
# HINWEIS_BIS verschwindet er ohne weiteres Zutun.
HINWEIS_BIS = dt.date(2026, 12, 12)


def takthinweis(p: str, heute: dt.date | None = None) -> str:
    """Der Kasten mit der Taktwahl - leer, sobald die Frist abgelaufen ist.

    Verwiesen wird auf UNSERE Newsletterseite, nicht auf *|UPDATE_PROFILE|*.
    Jener Weg fuehrt auf eine Zwischenseite von Mailchimp, die erst noch eine
    zweite Mail mit einem Link verschickt, und die Taktwahl steht dort
    ueberhaupt nicht drin (gemessen am 20.11.2026). Wer zwei Mails braucht,
    um eine Einstellung zu aendern, aendert sie nicht.

    Die Adresse steht NICHT im Link. Sie gehoerte damit in jedes Protokoll
    jedes Zwischenservers, und wer den weitergeleiteten Link bekaeme, koennte
    fremde Einstellungen aendern. Die paar Sekunden Tippen sind der Preis.
    """
    if (heute or dt.date.today()) > HINWEIS_BIS:
        return ""
    return f"""
    <tr><td style="padding:26px 28px 0;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"
             style="background:#FBF7EF;border-left:4px solid {GOLD};">
        <tr><td style="padding:18px 22px;">
          <p style="margin:0 0 6px;font:bold 15px/1.4 {FONT};color:{BLAU};">
            Jetzt haben Sie die Wahl</p>
          <p style="margin:0 0 10px;font:13px/1.6 {FONT};color:#545C63;">
            Sie bestimmen, wann Sie die Studien k&uuml;nftig bekommen wollen:
            <strong>jeden Werktag</strong>, <strong>einmal die Woche</strong> freitags
            oder <strong>einmal im Monat</strong>. Die Wahl gilt f&uuml;r alle Ihre
            Studien-Newsletter zusammen und l&auml;sst sich jederzeit wieder &auml;ndern.</p>
          <p style="margin:0;font:14px/1.6 {FONT};">
            <a href="https://{DOMAIN}/newsletter.html?{p}&amp;utm_content=takt"
               style="color:{GOLD_TIEF};font-weight:bold;">Takt w&auml;hlen</a>
            <span style="color:#777;">&nbsp;&middot;&nbsp;Sie tragen dort Ihre Adresse ein,
            eine zweite Best&auml;tigungsmail bekommen Sie nicht.</span></p>
        </td></tr>
      </table>
    </td></tr>"""


def sponsor_fuss() -> str:
    """Der Hinweis auf Sponsoren und Medienpartner - leer, wenn es keine gibt.

    Das Logo braucht hier eine ABSOLUTE Adresse: E-Mail-Programme loesen keine
    relativen Pfade auf. Sie zeigt auf das Portal selbst, nicht auf den Server
    des Unterstuetzers - damit gilt auch im Newsletter, was auf der Seite gilt.

    Drei Arten, drei Wortlaute (siehe sponsoren.py). Die Medienkooperation
    zeigt ihr Logo groesser und traegt den Unabhaengigkeitssatz als eigenen
    Satz unter der Zeile - in der Fusszeile einer E-Mail gibt es kein
    Kleingedrucktes, in das man ihn schieben koennte.

    Hat ein Hub zwei Arten, bekommt jede ihren eigenen Absatz. Sie in einen zu
    ziehen hiesse, eine der beiden Zusagen falsch wiederzugeben - ein ideeller
    Foerderer zahlt nichts, und das darf hier nicht anders stehen als auf der
    Seite.
    """
    # Je Art eine Logohoehe. Ein ideeller Foerderer steht zwischen beiden:
    # groesser als ein Sponsor, weil sein Logo in aller Regel kein
    # querformatiger Schriftzug ist (siehe den CSS-Block in index.html),
    # zurueckhaltender als eine bezahlte Kooperation.
    HOEHE = {sponsoren.KOOP: 48, sponsoren.IDEELL: 44, sponsoren.SPONSOR: 34}
    bloecke = []
    for art, liste in sponsoren.gruppen():
        hoehe = HOEHE.get(art, 34)
        bilder = "".join(
            f'<a href="{escape(s["u"])}" style="text-decoration:none;">'
            f'<img src="{SEITE}/{escape(s["logo"])}" height="{hoehe}" alt="{escape(s["n"])}"'
            f' style="height:{hoehe}px;width:auto;border:0;vertical-align:middle;margin-right:14px;"></a>'
            for s in liste)
        # Den Namen traegt das Logo, nicht die Zeile darueber - deshalb steht er
        # hier nicht noch einmal. Beim Sponsor haengt die Zusage gleich an der
        # Zeile, bei der Kooperation steht sie als eigener Satz darunter.
        vor = escape(sponsoren.VOR[art] if art == sponsoren.KOOP
                     else f'{sponsoren.VOR[art]} '
                          f'– {sponsoren.ZUSATZ[art]}')
        fuss = (f'<span style="display:block;margin-top:6px;">'
                f'{escape(sponsoren.ZUSATZ[sponsoren.KOOP])}</span>'
                if art == sponsoren.KOOP else "")
        bloecke.append(f'<p style="margin:0 0 14px;">'
                       f'<span style="display:block;margin-bottom:6px;">{vor}:</span>'
                       f'{bilder}{fuss}</p>')
    return "".join(bloecke)


# Kein Versand am Wochenende. Die Hubs werden weiter taeglich aktualisiert -
# nur die E-Mail pausiert. Was am Samstag und Sonntag hinzukommt, bleibt offen
# und laeuft montags mit; das Skript versendet ohnehin nicht "die Studien von
# heute", sondern alle noch nicht versendeten.
#
# Dieser Schalter gilt NUR fuer Samstag und Sonntag. Feiertage und
# Redaktionspausen stehen in ruhetage.py und haengen bewusst nicht an ihm: Ein
# Feiertag ist keine Einstellung. Wer hier auf False stellt, schaltet das
# Wochenende frei und sonst nichts.
WOCHENENDE_AUS = True


def montags_hinweis(studien: list[dict]) -> str:
    """Erklaert die laengere Montagsausgabe - sonst wirkt sie wie ein Fehler."""
    return f"""
    <tr><td style="background:#E3EBF7;padding:14px 28px;">
      <p style="margin:0;font:13px/1.6 {FONT};color:#1B3352;">
        <strong>Ausgabe vom Montag.</strong> Sie erhalten heute die Studien vom
        Wochenende und von heute in einer Ausgabe &ndash; deshalb ist diese
        Liste länger als sonst.</p>
    </td></tr>"""


def duenner_tag_hinweis(studien: list[dict]) -> str:
    """Erklaert eine kurze Ausgabe - sonst wirkt sie wie ein Fehler.

    Die Auswahl trifft taeglich SOLL Studien, aber was davon schon einmal im
    Archiv stand, faellt heraus. An ruhigen Tagen bleiben davon ein bis vier
    uebrig. Am 26.08.2026 gingen so neun Ausgaben mit ein bis vier Studien
    hinaus, ohne dass ein Wort dazu darin stand - fuer die Leserschaft sieht
    das nach einer kaputten Ausgabe aus, nicht nach einem ruhigen Tag in
    PubMed.

    Keine Studien heisst weiterhin: kein Newsletter. Das entscheidet der
    Torwaechter ("keine Studien in der Ausgabe"), nicht dieser Kasten.
    """
    n = len(studien)
    if n >= ANZAHL_SOLL:
        return ""
    wieviel = "nur eine Studie" if n == 1 else f"nur {n} Studien"
    return f"""
    <tr><td style="background:#F5F0E4;padding:14px 28px;">
      <p style="margin:0;font:13px/1.6 {FONT};color:#4A3B18;">
        <strong>Heute eine kurze Ausgabe.</strong> Die Ausbeute an neuen
        PubMed-Zugängen war geringer als sonst &ndash; deshalb erhalten Sie
        heute {wieviel}. Morgen früh geht es wie gewohnt weiter.</p>
    </td></tr>"""


def stopp_hinweis(studien: list[dict], link: str, gruende: list[str]) -> str:
    """Steht nur in der Testausgabe nach einer Beanstandung, nie im Versand.

    Der Kasten sagt bewusst, dass NICHTS terminiert ist. Solange er im
    Regelfall mitlief, behauptete er "Entwurf zur Freigabe", obwohl der
    Versand langst auf 10:00 Uhr stand - eine Meldung, die das Gegenteil
    dessen sagte, was geschah.

    **Der erste Satz gilt erst seit dem 24.08.2026.** Die Testausgabe ist
    eine Kopie des Kampagneninhalts; dieser Kasten muss also in die Kampagne
    geschrieben werden, um in der Testmail zu landen. Vorher blieb er danach
    darin stehen - und der Handversand, den der Kasten selbst anbietet,
    haette ihn an die Leserschaft geschickt. Der Aufrufer setzt den Inhalt
    unmittelbar nach dem Testversand wieder zurueck; wer diese Zeile
    entfernt, macht den Satz erneut zur Unwahrheit.
    """
    anzahl = len(studien)
    t = tage(studien)
    zeitraum = (f" vom {lang(t[0])}" if len(t) == 1
                else f" aus {len(t)} Tagen ({lang(t[-1])} bis {lang(t[0])})")
    return f"""
    <tr><td style="background:{GOLD};padding:16px 28px;">
      <p style="margin:0 0 6px;font:bold 15px/1.4 {FONT};color:#2A2207;">
        Gestoppt &ndash; diese Ausgabe wird nicht versendet</p>
      <p style="margin:0;font:13px/1.6 {FONT};color:#2A2207;">
        {anzahl} Studien{zeitraum}. Der Torwächter hat beanstandet:<br>
        <strong>{escape('; '.join(gruende) or 'unbekannt')}</strong><br>
        Der Entwurf liegt in Mailchimp und ist nicht terminiert. Zum Ansehen,
        Bearbeiten und gegebenenfalls Senden von Hand:<br>
        <a href="{escape(link)}" style="color:#2A2207;"><strong>{escape(link)}</strong></a><br>
        Dieser Kasten steht nur in dieser Testausgabe. Der Entwurf in Mailchimp
        enth&auml;lt ihn nicht und kann unver&auml;ndert gesendet werden.</p>
    </td></tr>"""


# ---------------------------------------------------------------- Mailchimp

# Vier Versuche mit 5, 10 und 15 Sekunden Pause - hoechstens dreissig Sekunden
# Verzug. Die Grenze der gleichzeitigen Verbindungen loest sich in Sekunden
# auf, sobald die anderen Hubs fertig sind; laenger zu warten hilft nicht, und
# bis zum Versand um 10:00 ist ohnehin Luft.
MC_VERSUCHE = 4
MC_PAUSE = 5


class Mailchimp:
    def __init__(self, key: str):
        if "-" not in key:
            raise SystemExit("MAILCHIMP_API_KEY ohne Rechenzentrum (erwartet: ...-usX)")
        self.dc = key.rsplit("-", 1)[1]
        self.basis = f"https://{self.dc}.api.mailchimp.com/3.0"
        self.auth = ("anystring", key)

    def _ruf(self, methode: str, pfad: str, **kw):
        """Ein Mailchimp-Aufruf, mit Wiederholung bei 429.

        Mailchimp laesst je Konto nur ZEHN gleichzeitige Verbindungen zu, und
        alle fuenfzehn Hubs teilen sich ein Konto. Der Dirigent weckte sie bis
        zum 22.09.2026 auf dieselbe Minute - an diesem Morgen fielen drei in
        die Grenze:

            429 "You have exceeded the limit of 10 simultaneous connections."

        Pflege, NCD und Onkologie verloren dadurch ihre Ausgabe. Beim
        Pflege-Hub traf es zwischen Anlegen und Terminieren: Der Entwurf lag
        danach in Mailchimp, war aber nie terminiert, und jeder weitere Lauf
        des Tages sah "Entwurf besteht bereits" und ging weiter. Aufgefallen
        ist das erst der Versandkontrolle, eine Stunde nach dem Versandtermin -
        der Workflow-Schritt traegt `continue-on-error: true` und blieb gruen.

        Der Dirigent staffelt seinen Weckruf seither (dirigent.yml); das hier
        ist die zweite Linie, denn gestaffelt heisst nicht einzeln.

        Wiederholt wird NUR, was sicher wiederholbar ist:
          - 429 immer. Die Anfrage wurde abgewiesen, nicht ausgefuehrt.
          - 5xx nur bei GET. Ein POST /campaigns, das mit 500 antwortet, KANN
            die Kampagne angelegt haben; ein zweiter Versuch legte dann eine
            zweite an, und zwei gleichnamige Kampagnen sind der Doppelversand,
            gegen den die halbe Datei geschrieben ist.
        Alles andere - 400, 401, 404 - ist Schuld des Aufrufers und wird
        unveraendert durchgereicht.
        """
        letzter = ""
        for versuch in range(MC_VERSUCHE):
            r = requests.request(methode, self.basis + pfad,
                                 auth=self.auth, timeout=45, **kw)
            if r.ok:
                return r.json() if r.text else {}
            # Mailchimps Fehler stecken im Rumpf, nicht im Statustext.
            letzter = f"{r.status_code} {r.text[:500]}"
            wiederholbar = r.status_code == 429 or (
                r.status_code >= 500 and methode.upper() == "GET")
            if not wiederholbar or versuch == MC_VERSUCHE - 1:
                break
            wart = MC_PAUSE * (versuch + 1)
            print(f"Mailchimp {methode} {pfad}: {r.status_code} - "
                  f"neuer Versuch in {wart}s ...")
            time.sleep(wart)
        raise SystemExit(f"Mailchimp {methode} {pfad}: {letzter}")

    def entwuerfe(self) -> list[dict]:
        """Entwuerfe UND bereits terminierte Kampagnen.

        Mailchimp filtert /campaigns nur nach EINEM Status, deshalb mehrere
        Abrufe. Bis zum 31.08.2026 wurde nur "save" geholt, und das war teuer:
        Eine bereits TERMINIERTE Kampagne war fuer die Doppelpruefung weiter
        unten unsichtbar. Jeder weitere Lauf des Tages legte deshalb eine
        zweite mit demselben Titel an und terminierte sie auf dieselbe Minute.
        Am 31.08.2026 liefen drei Laeufe - GitHub-Cron, Reservecron und der
        neue Weckruf vom MVF-Server - und die Leserschaft bekam jede Ausgabe
        dreimal.

        Versendete Kampagnen fehlen hier bewusst: Die faengt `seit` ab. Nach
        einem Versand steht nichts Offenes mehr an, und das Skript endet
        vorher mit "Nichts offen".
        """
        raus = []
        for stand in ("save", "schedule", "sending"):
            d = self._ruf("GET", "/campaigns", params={
                "status": stand, "count": 50,
                "sort_field": "create_time", "sort_dir": "DESC"})
            raus.extend(d.get("campaigns", []))
        return raus

    def gruppe_suchen(self, name: str) -> tuple[str, str] | None:
        """Kennung von Kategorie und Gruppe zum sichtbaren Namen - oder None."""
        try:
            kats = self._ruf("GET", f"/lists/{LIST_ID}/interest-categories",
                             params={"count": 60}).get("categories", [])
            for k in kats:
                ints = self._ruf("GET", f"/lists/{LIST_ID}/interest-categories/{k['id']}/interests",
                                 params={"count": 60}).get("interests", [])
                for i in ints:
                    if i.get("name", "").strip().lower() == name.strip().lower():
                        return k["id"], i["id"]
        except SystemExit as fehler:
            print(f"Gruppe '{name}' nicht ermittelbar ({fehler}) - nur ueber den Tag.")
        return None

    def frequenz_kategorie(self) -> tuple[str, dict[str, str]] | None:
        """Kennung der Frequenzmenge und {Gruppenname: Kennung} - oder None."""
        try:
            kats = self._ruf("GET", f"/lists/{LIST_ID}/interest-categories",
                             params={"count": 60}).get("categories", [])
            for k in kats:
                if k.get("title", "").strip() != FREQUENZ_MENGE:
                    continue
                ints = self._ruf(
                    "GET", f"/lists/{LIST_ID}/interest-categories/{k['id']}/interests",
                    params={"count": 60}).get("interests", [])
                return k["id"], {i["name"].strip(): i["id"] for i in ints}
        except SystemExit as fehler:
            print(f"Frequenzmenge nicht ermittelbar ({fehler}).")
        return None

    def anlegen(self, titel: str, betreff: str) -> dict:
        # Empfaenger: Tag ODER Gruppe. "any" ist hier wesentlich - mit "all"
        # bekaeme die Ausgabe nur, wer zufaellig beide Kennzeichen traegt.
        # Solange keine Tag-Nummer hinterlegt ist, darf die Tag-Bedingung nicht
        # mitgeschickt werden - Mailchimp lehnt "static_is 0" ab und der ganze
        # Entwurf scheitert. Dann traegt die Gruppe den Versand allein.
        bedingungen = []
        if TAG_ID:
            bedingungen.append({"condition_type": "StaticSegment", "field": "static_segment",
                                "op": "static_is", "value": TAG_ID})
        gruppe = self.gruppe_suchen(GRUPPE_NAME)
        if gruppe:
            kat, interesse = gruppe
            bedingungen.append({"condition_type": "Interests", "field": f"interests-{kat}",
                                "op": "interestcontains", "value": [interesse]})
            print(f"Empfaenger: {'Tag %d oder ' % TAG_ID if TAG_ID else ''}"
                  f"Gruppe '{GRUPPE_NAME}' ({interesse}).")
        elif TAG_ID:
            print(f"Empfaenger: nur Tag {TAG_ID} - Gruppe '{GRUPPE_NAME}' nicht gefunden.")
        else:
            raise SystemExit(
                f"Kein Empfaenger bestimmbar: TAG_ID ist 0 und die Gruppe "
                f"'{GRUPPE_NAME}' wurde in Mailchimp nicht gefunden. Bitte die "
                f"Tag-Nummer in scripts/mailchimp_entwurf.py eintragen.")

        # --- Frequenz (seit 13.11.2026) -------------------------------
        # Bis hierher sind die Bedingungen mit "any" verknuepft: Tag ODER
        # Gruppe. Die Frequenz muss aber UND sein, sonst bekaeme jeder
        # Frequenz-Waehler jede Spur. Mailchimp kann in einem Segment nur EIN
        # match fuehren, also wird aus "Tag oder Gruppe" ein vorab gefiltertes
        # "alles muss zutreffen", sobald eine Frequenzbedingung dazukommt -
        # und die Tagesspur verliert dabei den Tag, weil sich "Tag ODER
        # Gruppe UND nicht-woechentlich" nicht in einem Segment ausdruecken
        # laesst. Das ist vertretbar: Der Tag ist seit dem 01.09.2026 ohnehin
        # nur noch der Rueckfall fuer Eintraege ohne Gruppe.
        verknuepfung = "any"
        freq = SPUREN[SPUR]["frequenz"]
        # OHNE --spur bleibt der Versand, wie er vor dem 13.11.2026 war: Tag
        # ODER Gruppe, keine Frequenzbedingung, kein zusaetzlicher Abruf.
        freq_kat = self.frequenz_kategorie() if SPUR_GESETZT else None
        if freq_kat and gruppe:
            kat_f, alle_f = freq_kat
            verknuepfung = "all"
            bedingungen = [b for b in bedingungen
                           if b["condition_type"] != "StaticSegment"]
            if freq:
                ja = [i for n, i in alle_f.items() if n == freq]
                if not ja:
                    raise SystemExit(f"Frequenzgruppe '{freq}' nicht gefunden.")
                bedingungen.append({"condition_type": "Interests",
                                    "field": f"interests-{kat_f}",
                                    "op": "interestcontains", "value": ja})
                print(f"   und Frequenz '{freq}'.")
            else:
                # Tagesspur: alles, was NICHT Woche oder Monat gewaehlt hat.
                # So behaelt jeder heutige Abonnent seinen Newsletter.
                nein = [i for n, i in alle_f.items()
                        if n in (SPUREN["woche"]["frequenz"], SPUREN["monat"]["frequenz"])]
                if nein:
                    bedingungen.append({"condition_type": "Interests",
                                        "field": f"interests-{kat_f}",
                                        "op": "interestcontainsnone", "value": nein})
                    print("   und NICHT woechentlich oder monatlich.")
        elif freq:
            raise SystemExit(
                f"Spur '{SPUR}' braucht die Gruppenmenge '{FREQUENZ_MENGE}', "
                f"sie wurde in Mailchimp nicht gefunden.")

        rumpf = {
            "type": "regular",
            "recipients": {"list_id": LIST_ID,
                           "segment_opts": {"match": verknuepfung,
                                            "conditions": bedingungen}},
            "settings": {"subject_line": betreff, "title": titel,
                         "from_name": FROM_NAME, "reply_to": REPLY_TO,
                         "to_name": "*|FNAME|*", "auto_footer": False,
                         "folder_id": ORDNER_HUBS},
        }
        try:
            try:
                return self._ruf("POST", "/campaigns", json=rumpf)
            except SystemExit as fehler:
                # Der Ordner ist Ordnung, kein Versandgrund: Gibt es ihn nicht
                # mehr, wird die Ausgabe ohne Ordner angelegt statt gar nicht.
                if "folder" not in str(fehler).lower():
                    raise
                print(f"Ordner {ORDNER_HUBS} abgelehnt ({fehler}) - Kampagne ohne Ordner.")
                del rumpf["settings"]["folder_id"]
                return self._ruf("POST", "/campaigns", json=rumpf)
        except SystemExit as fehler:
            # Lieber an die Tag-Traeger allein als gar nicht: Wird die
            # Gruppenbedingung abgelehnt, faellt der Empfaenger auf den Tag
            # zurueck. Ein Entwurf ohne Empfaenger waere wertlos.
            # Ohne Tag-Nummer gibt es keinen Rueckfallweg - dann lieber laut
            # scheitern als einen Entwurf ohne Empfaenger anlegen.
            if not gruppe or not TAG_ID or "segment" not in str(fehler).lower():
                raise
            print(f"Gruppenbedingung abgelehnt ({fehler}) - nur ueber den Tag.")
            rumpf["recipients"]["segment_opts"] = {"saved_segment_id": TAG_ID}
            return self._ruf("POST", "/campaigns", json=rumpf)

    def gleichnamige(self, titel: str, ausser: str) -> list[tuple[str, str]]:
        """Kampagnen desselben Titels, die hinausgehen oder schon draussen sind.

        Grundlage der Torwaechter-Pruefung gegen den Doppelversand. Entwuerfe
        bleiben absichtlich aussen vor: Die verschicken nichts, und ein
        liegengebliebener Entwurf desselben Tages ist ein normaler Zustand.
        """
        raus = []
        for stand in ("schedule", "sending", "sent"):
            d = self._ruf("GET", "/campaigns", params={
                "status": stand, "count": 50,
                "sort_field": "create_time", "sort_dir": "DESC"})
            for k in d.get("campaigns", []):
                if (k.get("id") != ausser
                        and k.get("settings", {}).get("title") == titel):
                    raus.append((k["id"], stand))
        return raus

    def gesendet(self) -> list[dict]:
        d = self._ruf("GET", "/campaigns", params={
            "status": "sent", "count": 50, "sort_field": "send_time", "sort_dir": "DESC"})
        return d.get("campaigns", [])

    def loeschen(self, kid: str) -> None:
        self._ruf("DELETE", f"/campaigns/{kid}")

    def inhalt(self, kid: str, html: str) -> None:
        self._ruf("PUT", f"/campaigns/{kid}/content", json={"html": html})

    def testen(self, kid: str, adresse: str) -> None:
        self._ruf("POST", f"/campaigns/{kid}/actions/test",
                  json={"test_emails": [adresse], "send_type": "html"})

    def empfaengerzahl(self, kid: str) -> int:
        """Wie viele die Ausgabe bekaemen. Null heisst: etwas stimmt nicht."""
        d = self._ruf("GET", f"/campaigns/{kid}")
        return int(d.get("recipients", {}).get("recipient_count", 0))

    def listengroesse(self) -> int:
        """Wie viele Menschen insgesamt in der Zielgruppe stehen.

        Nur als Bezugsgroesse: Eine Ausgabe, die fast die ganze Liste
        erreicht, hat ihr Segment verloren - siehe torwaechter.pruefe().
        """
        d = self._ruf("GET", f"/lists/{LIST_ID}")
        return int(d.get("stats", {}).get("member_count", 0))

    def termin_aufheben(self, kid: str) -> None:
        """Hebt den Versandtermin auf. Danach ist die Kampagne wieder Entwurf."""
        self._ruf("POST", f"/campaigns/{kid}/actions/unschedule")

    def terminieren(self, kid: str, zeitpunkt: str) -> None:
        # Mailchimp nimmt nur volle Viertelstunden an und lehnt alles in der
        # Vergangenheit ab. Absagen laesst sich das bis zur letzten Minute -
        # ueber die Oberflaeche oder mit actions/unschedule.
        self._ruf("POST", f"/campaigns/{kid}/actions/schedule",
                  json={"schedule_time": zeitpunkt})


# --------------------------------------------------------------------- main

def naechster_termin(uhrzeit: str | None = None) -> str:
    """Der naechste TERMIN_LOKAL, der noch in der Zukunft liegt - als UTC-ISO.

    Gerechnet wird in Europe/Berlin und erst am Ende nach UTC gewandelt, damit
    der Versand sommers wie winters um dieselbe Ortszeit stattfindet.

    `uhrzeit` weicht einmalig ab - fuer den Tag, an dem der Lauf spaeter kam als
    sonst. Am 27.08.2026 hat GitHub die naechtlichen Laeufe verschluckt; die
    Ausgabe war erst gegen 11:00 fertig, und statt sie auf den naechsten Morgen
    zu schieben (wo sie mit der regulaeren Ausgabe kollidiert waere), ging sie
    noch am selben Tag um 11:00 hinaus. Mailchimp nimmt nur volle
    Viertelstunden.
    """
    jetzt = dt.datetime.now(TZ)
    stunde, minute = (int(x) for x in (uhrzeit or TERMIN_LOKAL).split(":"))
    ziel = jetzt.replace(hour=stunde, minute=minute, second=0, microsecond=0)
    if ziel <= jetzt + dt.timedelta(minutes=20):
        # Zu knapp oder schon vorbei: dann morgen. Ein Termin in zehn Minuten
        # waere kein Veto-Fenster, sondern nur eine Verzoegerung.
        ziel += dt.timedelta(days=1)
    if WOCHENENDE_AUS:
        # Ein Freitagslauf nach 10:00 wuerde sonst auf Samstag rutschen, ein
        # Lauf am 24.12. auf den ersten Weihnachtstag. Gerechnet wird auf dem
        # Datum, die Uhrzeit bleibt stehen.
        tag = ruhetage.naechster_werktag(ziel.date())
        if tag != ziel.date():
            ziel = ziel.replace(year=tag.year, month=tag.month, day=tag.day)
    return ziel.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def poolzahlen() -> dict:
    """Die Zahlen des heutigen Studienlaufs, falls er im selben Workflow lief.

    Fehlt die Datei oder ist sie von gestern, bleibt das Feld leer - beim
    Neubau von Hand (--neu) lief kein Studienlauf, und eine alte Zahl waere
    schlimmer als keine.
    """
    try:
        with open("pool-status.json", encoding="utf-8") as f:
            z = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    if z.get("datum") != dt.datetime.now(TZ).date().isoformat():
        return {}
    return {k: z[k] for k in ("geholt", "bekannt", "pool", "gewaehlt", "neu") if k in z}


def alte_signaturen() -> dict:
    """Die Rubrik-Signaturen der letzten Ausgabe - oder ein leeres Paar.

    Sie stehen in versand-status.json, weil die Datei ohnehin bei jedem Lauf
    geschrieben und mitcommittet wird. Eine eigene Datei waere eine weitere,
    die jemand vergessen kann.
    """
    try:
        with open(STATUSDATEI, encoding="utf-8") as f:
            return (json.load(f).get("rubriken") or {})
    except (OSError, ValueError):
        return {}


def schreibe_status(stand: str, titel: str, betreff: str, studien: list[dict],
                    link: str, beanstandungen: list[str], termin: str | None,
                    empfaenger: int = 0, listengroesse: int = 0,
                    aussortiert: list[str] | None = None,
                    rubriken: dict | None = None) -> None:
    """Was heute geschah - fuer den Sammelbericht ueber alle Hubs.

    Die Datei wird vom Workflow mitcommittet; der Bericht im Repo
    knowledge-hubs liest sie von allen Portalen ein und macht daraus EINE
    Meldung statt fuenf.
    """
    with open(STATUSDATEI, "w", encoding="utf-8") as f:
        json.dump({
            "hub": TITEL,
            "domain": DOMAIN,
            "datum": dt.datetime.now(TZ).date().isoformat(),
            "stand": stand,                      # terminiert | gestoppt
            "titel": titel,
            "betreff": betreff,
            "anzahl": len(studien),
            "pmids": [str(e.get("pmid", "")) for e in studien],
            "kampagne": link,
            "termin_utc": termin,
            "empfaenger": empfaenger,
            "listengroesse": listengroesse,
            "beanstandungen": beanstandungen,
            # Was die Vorpruefung aussortiert hat. Steht hier, damit es nicht
            # still passiert: Der Sammelbericht zeigt es, und nur so faellt
            # auf, wenn taeglich eine Studie durchrutscht.
            "aussortiert": aussortiert or [],
            # Was zwischen PubMed und Ausgabe verlorenging: geholt, davon schon
            # bekannt, Poolgroesse, gewaehlt, davon neu im Archiv. Leer, wenn
            # dieser Lauf keinen Studienlauf hatte.
            "pool": poolzahlen(),
            # Fingerabdruecke der zuletzt AUSGESPIELTEN Rubriken. Sie werden
            # nur fortgeschrieben, wenn die Rubrik heute wirklich in der
            # Ausgabe stand - sonst zeigte der naechste Lauf sie nie wieder.
            "rubriken": rubriken or {},
        }, f, ensure_ascii=False, indent=1)


def datum_aus_titel(titel: str) -> str | None:
    """'MVF Studien-Newsletter 16.08.2026' -> '2026-08-16'."""
    if not titel.startswith(PRAEFIX):
        return None
    rest = titel[len(PRAEFIX):].strip()
    try:
        return dt.datetime.strptime(rest, "%d.%m.%Y").date().isoformat()
    except ValueError:
        return None


def main() -> int:
    # --spur muss VOR allem anderen ausgewertet werden: spur_setzen() aendert
    # PRAEFIX und GRUPPE_NAME, und datum_aus_titel() liest PRAEFIX.
    if "--spur" in sys.argv:
        spur_setzen(sys.argv[sys.argv.index("--spur") + 1])
    probe = "--probe" in sys.argv
    neu = "--neu" in sys.argv
    # Nur zusammen mit --neu und nur von Hand: hebt den Termin einer bereits
    # terminierten Kampagne auf, statt sie stehen zu lassen.
    auch_terminierte = "--auch-terminierte" in sys.argv
    # --termin 11:00 verschiebt NUR diesen einen Versand; TERMIN_LOKAL bleibt.
    termin_arg = None
    if "--termin" in sys.argv:
        termin_arg = sys.argv[sys.argv.index("--termin") + 1]
        if len(termin_arg.split(":")) != 2 or int(termin_arg.split(":")[1]) % 15:
            raise SystemExit(f"--termin {termin_arg}: Mailchimp nimmt nur volle "
                             f"Viertelstunden, Form HH:MM.")
    alle = load()                       # neueste zuerst
    heute = dt.datetime.now(TZ).date().isoformat()

    if probe:
        # Fuer die Vorschau die letzten drei Tage nehmen - so laesst sich auch
        # die mehrtaegige Fassung mit Tagesbalken ansehen.
        drei = tage(alle)[:3]
        studien = [e for e in alle if e["aufgenommen"] in drei][:MAX_STUDIEN]
        # Die Probe zeigt ALLE Rubriken immer - ungeachtet der Signaturen.
        # Wer die Vorschau aufruft, will sehen, wie die Ausgabe aussieht, wenn
        # es etwas zu melden gibt, nicht ob heute zufaellig etwas neu ist.
        #
        # **Die dritte Rubrik fehlte hier bis zum 26.10.2026.** Der Kommentar
        # sagte "beide Rubriken" und stammte aus der Zeit, als es zwei gab;
        # beim Bau der Zulassungsrubrik am 22.10. wurde der echte Aufruf
        # angeschlossen, die Vorschau aber nicht. Sie zeigte also eine
        # Ausgabe, die es so nicht gibt - der unauffaelligste Fehler einer
        # Vorschau, denn sie sieht vollstaendig aus.
        html = newsletter_html(studien, stopp_hinweis(
            studien, "https://beispiel.invalid/entwurf",
            ["Beispielbeanstandung - so sieht der Stopp-Fall aus"]),
            rubriken_html(radar_eintraege(), news_eintraege(),
                          zulassung_eintraege()))
        with open("_probe.html", "w", encoding="utf-8") as f:
            f.write(html)
        print(f"{len(studien)} Studien aus {len(tage(studien))} Tagen -> _probe.html")
        return 0

    # schluessel() statt os.environ: entfernt BOM und geschuetzte
    # Leerzeichen, an denen der Augenhub am 13.11.2026 gescheitert ist.
    key = portalwerte.schluessel("MAILCHIMP_API_KEY")
    if not key:
        print("MAILCHIMP_API_KEY nicht gesetzt - kein Entwurf angelegt.")
        return 0
    mc = Mailchimp(key)

    # Bis wohin ist die Leserschaft bedient? Massgeblich ist der letzte
    # tatsaechlich VERSENDETE Entwurf - nicht der letzte angelegte. Wer eine
    # Ausgabe liegen laesst, soll ihre Studien in der naechsten wiederfinden.
    versendet = [d for d in (datum_aus_titel(k.get("settings", {}).get("title", ""))
                             for k in mc.gesendet()) if d]
    seit = max(versendet) if versendet else None

    # Nachgetragene Eintraege bleiben aussen vor. Sie stammen aus einem
    # spaeteren Lauf ueber zurueckliegende Aufnahmetage; sie gehoeren in den
    # Ordner, aber in keine Ausgabe - sonst bekaeme die Leserschaft nach einem
    # Nachtrag einmalig den gesamten Bestand von Wochen in einer E-Mail.
    alle = [e for e in alle if not e.get("nachtrag")]
    offen = [e for e in alle if seit is None or e["aufgenommen"] > seit]
    if not offen:
        print(f"Nichts offen - zuletzt versendet wurde der Stand vom {seit}.")
        return 0

    faellig, grund = spur_faellig(SPUR, dt.date.fromisoformat(heute))
    if not faellig:
        # Kein Entwurf, keine Terminierung - die offenen Studien laufen beim
        # naechsten faelligen Lauf dieser Spur mit. Die Seite selbst ist
        # laengst aktualisiert.
        print(f"{grund}: kein Versand auf der Spur '{SPUR}'. "
              f"{len(offen)} offene Studien warten.")
        return 0

    entwuerfe = [(k, datum_aus_titel(k.get("settings", {}).get("title", "")))
                 for k in mc.entwuerfe()]
    eigene = [(k, d) for k, d in entwuerfe if d]

    # Was von gestern oder frueher noch offen herumliegt, ist ueberholt: Seine
    # Studien stecken vollstaendig im heutigen Bestand. Zwei Kampagnen mit
    # ueberlappendem Inhalt sind eine Falle - man gibt beide frei und
    # verschickt doppelt.
    #
    # Diese Schleife stand bis zum 22.09.2026 GANZ AM ENDE, hinter dem
    # Terminieren. Sie raeumte damit nur auf, wenn der Lauf bis dorthin kam -
    # und die Wege, auf denen er vorher zurueckkehrt, sind gerade die
    # gestoerten Tage: "Nichts offen", "Keine neuen Studien heute", "Entwurf
    # besteht bereits". Genau dann liegt aber etwas herum.
    #
    # Zweitens kann das Ueberholte TERMINIERT sein, und dann ist Loeschen
    # allein zu wenig: Mailchimp will den Termin zuerst aufgehoben haben.
    # Am 22.09.2026 ist dieser Fall entstanden. NCD und Onkologie verloren
    # ihren Morgenlauf an Mailchimps Verbindungsgrenze; die verspaeteten
    # GitHub-Crons bauten die Ausgaben um 10:41 Uhr nach - nach dem
    # Versandtermin, also terminiert auf den FOLGETAG. Damit lagen zwei
    # Kampagnen fuer denselben Morgen bereit: die nachgebaute unter dem Titel
    # des Vortags und die regulaere des Folgetags. Die Doppelpruefung des
    # Torwaechters vergleicht Titel und sah sie deshalb nicht als Paar.
    #
    # Ohne dieses Aufheben haette die Leserschaft beider Hubs am naechsten
    # Morgen zwei Ausgaben bekommen - oder der Lauf waere an der abgewiesenen
    # Loeschung gescheitert, nachdem die neue Kampagne bereits terminiert war.
    # Beides Wege in denselben Doppelversand.
    #
    # Dass hier frueh geloescht wird, kostet nichts: Die Studien stehen in
    # studien-archiv.json, nicht in der Kampagne. Verloren geht nur eine
    # Huelle, die niemand mehr versenden soll.
    ueberholt = [(k, d) for k, d in eigene if d < heute]
    eigene = [(k, d) for k, d in eigene if d >= heute]
    for k, _ in ueberholt:
        if k.get("status") == "schedule":
            mc.termin_aufheben(k["id"])
            print(f"Ueberholte, aber noch TERMINIERTE Kampagne "
                  f"'{k['settings']['title']}' - Termin aufgehoben.")
        mc.loeschen(k["id"])
        print(f"Ueberholte Kampagne geloescht: {k['settings']['title']}")

    neu_heute = any(e["aufgenommen"] == heute for e in offen)

    if not neu_heute and eigene and not neu:
        # Nichts Neues, und der offene Bestand liegt bereits als Entwurf bereit.
        # --neu geht auch hier weiter: Wer den Neubau ausdruecklich anfordert,
        # will ihn gerade dann, wenn schon ein Entwurf liegt.
        print(f"Keine neuen Studien heute; {len(offen)} offene liegen im Entwurf "
              f"'{eigene[0][0]['settings']['title']}'.")
        return 0

    # Erste Stufe des Torwaechters: einzelne missglueckte Studien fallen hier
    # heraus, bevor die Ausgabe gebaut wird. Muss VOR dem HTML-Bau stehen -
    # der Torwaechter prueft spaeter, dass jede Studie auch im HTML vorkommt.
    offen, aussortiert = torwaechter.vorpruefung(offen)
    for x in aussortiert:
        print("  ~ aussortiert: " + x)
    if aussortiert:
        print(f"{len(aussortiert)} Studie(n) aussortiert, {len(offen)} bleiben.")

    if len(offen) > MAX_STUDIEN:
        print(f"{len(offen)} offene Studien - auf die {MAX_STUDIEN} neuesten begrenzt.")
        offen = offen[:MAX_STUDIEN]

    titel = f"{PRAEFIX} {dt.date.fromisoformat(heute).strftime('%d.%m.%Y')}"
    t = tage(offen)
    betreff = (f"Neueste Studien - {THEMA_ASCII} – " +
               (lang(t[0]) if len(t) == 1 else f"{lang(t[-1])} bis {lang(t[0])}"))

    for k, d in eigene:
        if k["settings"]["title"] == titel:
            # Mit --neu wird der bestehende Entwurf desselben Tages verworfen
            # und die Ausgabe neu gebaut. Gedacht fuer den Fall, dass der
            # Torwaechter morgens gestoppt hat und die Ursache am selben Tag
            # behoben wurde: Ohne das haelt der liegengebliebene Entwurf den
            # Tag blockiert, denn der Titel traegt das Datum. Ein terminierter
            # Entwurf wird nicht angetastet - der geht ohnehin raus.
            # Eine bereits TERMINIERTE Kampagne bleibt tabu - sie geht ohnehin
            # raus, und sie versehentlich zu verwerfen hiesse, den Versand des
            # Tages zu verlieren. Wer sie ausdruecklich ersetzen will, weil der
            # Inhalt vor 10:00 noch falsch ist, sagt es mit
            # --auch-terminierte; dann wird der Termin aufgehoben und die
            # Ausgabe neu gebaut und neu terminiert.
            if neu and k.get("status") == "schedule" and auch_terminierte:
                mc.termin_aufheben(k["id"])
                mc.loeschen(k["id"])
                print(f"TERMINIERTE Kampagne '{titel}' ({k['id']}) aufgehoben "
                      f"und verworfen - wird neu gebaut.")
                continue
            if neu and k.get("status") == "save":
                mc.loeschen(k["id"])
                print(f"Bestehenden Entwurf '{titel}' ({k['id']}) verworfen "
                      f"- wird neu gebaut.")
                continue
            print(f"Entwurf '{titel}' besteht bereits ({k['id']}) - nichts zu tun.")
            return 0

    kampagne = mc.anlegen(titel, betreff)
    kid = kampagne["id"]
    link = f"https://{mc.dc}.admin.mailchimp.com/campaigns/edit?id={kampagne.get('web_id', '')}"

    # Gleich die Fassung, die die Leserschaft sieht. Frueher lief hier erst
    # eine Testausgabe mit Freigabe-Kasten mit; die ist entfallen, seit der
    # Torwaechter terminiert und der Sammelbericht taeglich meldet.
    # Montags erklaert ein Kasten die laengere Ausgabe. Nur dann, und nur
    # wenn wirklich mehrere Tage darin stecken - sonst erklaert er nichts.
    montag = (WOCHENENDE_AUS and dt.date.fromisoformat(heute).weekday() == 0
              and len(t) > 1)
    hinweise = (montags_hinweis(offen) if montag else "") + duenner_tag_hinweis(offen)

    # ---- Rubriken: nur, wenn sich etwas geaendert hat ----------------------
    # Der Vergleich laeuft gegen die letzte Ausgabe, nicht gegen gestern: Wurde
    # gestern gestoppt, stand die Rubrik nicht drin, und sie soll heute
    # erscheinen. Deshalb werden die Signaturen weiter unten nur bei
    # tatsaechlich ausgespielten Rubriken fortgeschrieben.
    vorher = alte_signaturen()
    radar = radar_eintraege()
    news = news_eintraege()
    zulassungen = zulassung_eintraege()
    sig_radar = signatur([e["url"] for e in radar])
    sig_news = signatur([e["url"] for e in news])
    # **Nicht ueber die Adresse.** Alle DiGA zeigen auf dasselbe Verzeichnis;
    # ueber die Adresse signiert waeren drei neue DiGA dieselbe Rubrik wie
    # eine. `nummer` ist durchgaengig gefuellt und je Eintrag verschieden.
    sig_zul = signatur([e.get("nummer", "") for e in zulassungen])
    zeige_radar = bool(radar) and sig_radar != vorher.get("radar")
    zeige_news = bool(news) and sig_news != vorher.get("news")
    zeige_zul = bool(zulassungen) and sig_zul != vorher.get("zulassungen")
    for name, zeigen, wieviel in (("Ausschreibungen", zeige_radar, len(radar)),
                                  ("News", zeige_news, len(news)),
                                  ("Zulassungen", zeige_zul, len(zulassungen))):
        print(f"Rubrik {name}: "
              + (f"{wieviel} Eintrag/Eintraege" if zeigen
                 else "unveraendert seit der letzten Ausgabe - entfaellt"))
    rubriken = rubriken_html(radar if zeige_radar else [],
                             news if zeige_news else [],
                             zulassungen if zeige_zul else [])
    # Fortgeschrieben wird nur, was heute auch wirklich in der Ausgabe stand.
    signaturen = dict(vorher)
    if zeige_radar:
        signaturen["radar"] = sig_radar
    if zeige_news:
        signaturen["news"] = sig_news
    if zeige_zul:
        signaturen["zulassungen"] = sig_zul

    sauber = newsletter_html(offen, hinweise, rubriken)
    mc.inhalt(kid, sauber)

    # ------------------------------------------------------------ Torwaechter
    # Ab hier entscheidet die Maschine, ob die Ausgabe rausgeht. Schlaegt auch
    # nur eine Pruefung an, wird NICHT terminiert: Der Entwurf bleibt liegen,
    # der Grund steht in versand-status.json, und die Redaktion bekommt die
    # einzige E-Mail, die dieses Skript noch verschickt - die Testausgabe mit
    # dem Stopp-Kasten. Dann eben doch von Hand.
    empfaenger = mc.empfaengerzahl(kid)
    gesamt = mc.listengroesse()
    print(f"Empfaengerzahl: {empfaenger} von {gesamt} in der Zielgruppe.")
    # Zweite Linie gegen den Doppelversand: Was zaehlt, ist nicht die Absicht
    # dieses Laufs, sondern was bei Mailchimp fuer heute schon bereitliegt.
    doppelt = mc.gleichnamige(titel, kid)
    if doppelt:
        print(f"Gleichnamige Kampagne(n) fuer heute: "
              f"{', '.join(k for k, _ in doppelt)}")
    beanstandungen = torwaechter.pruefe(
        offen, html=sauber, empfaenger=empfaenger, listengroesse=gesamt,
        gleichnamige=doppelt)
    termin = naechster_termin(termin_arg)
    if beanstandungen:
        print(f"Torwaechter: {len(beanstandungen)} Beanstandung(en) - nicht terminiert.")
        for x in beanstandungen:
            print("  ! " + x)
        mc.inhalt(kid, newsletter_html(
            offen, stopp_hinweis(offen, link, beanstandungen) + hinweise,
            rubriken))
        # EIN LEERES SEGMENT IST KEIN FEHLER, SONDERN EIN ZUSTAND.
        #
        # Seit dem 23.11.2026, auf Peters Anweisung "nur noch Mails, wenn es
        # Fehler gibt". An jenem Tag kamen seine vier Hausadressen aus den
        # Verteilern heraus (24 Ausgaben je Werktag in ein Postfach), und
        # dabei fielen vier Hubs auf null Empfaenger: Augenheilkunde,
        # Muskel, Kinder und Genommedizin hatten ausser seinen eigenen
        # Adressen nie eine einzige. Ohne diese Zeilen haette der
        # Torwaechter ab dem naechsten Morgen taeglich VIER Testausgaben
        # geschickt - also genau den Posteingang, den er loswerden wollte,
        # nur mit anderem Absender.
        #
        # Unterdrueckt wird die Mail NUR, wenn das leere Segment die
        # EINZIGE Beanstandung ist. Kommt irgendetwas anderes dazu, geht
        # sie hinaus wie bisher. Sichtbar bleibt der Fall in jedem Fall:
        # Er steht in versand-status.json und damit im Sammelbericht.
        if beanstandungen == [torwaechter.SEGMENT_LEER]:
            print("Keine Testausgabe: Das Segment ist leer, und das ist kein "
                  "Fehler. Der Sammelbericht zeigt den Fall.")
        else:
            try:
                mc.testen(kid, FREIGABE_MAIL)
                print(f"Testausgabe mit Stopp-Kasten an {FREIGABE_MAIL} verschickt.")
            except SystemExit as fehler:
                # Kein Grund abzubrechen: Die Meldung steht ohnehin im
                # Sammelbericht, und der Kasten muss trotzdem wieder heraus.
                print(f"Testausgabe konnte nicht verschickt werden: {fehler}")

        # Und den Kasten in jedem Fall wieder aus der Kampagne nehmen.
        #
        # Bis zum 24.08.2026 blieb er darin stehen. Der Kasten behauptete
        # "Dieser Kasten steht nur in dieser Testausgabe; die Leserschaft
        # sieht ihn nicht" - und bot im selben Atemzug an, den Entwurf von
        # Hand zu senden. Am 24.08.2026 ist genau das passiert: Vier
        # Abonnenten des Pflege-Hubs bekamen "Gestoppt - diese Ausgabe wird
        # nicht versendet", die Beanstandung im Klartext und einen internen
        # Mailchimp-Bearbeitungslink. Die Testausgabe ist eben eine Kopie des
        # Kampagneninhalts, kein eigenes Dokument.
        #
        # Scheitert das Zurücksetzen, darf das NICHT still bleiben - dann
        # liegt in Mailchimp wieder ein Entwurf, dessen Handversand die
        # interne Notiz mitnimmt. Die Warnung geht deshalb in die
        # Beanstandungen und damit in den Sammelbericht.
        try:
            mc.inhalt(kid, sauber)
            print("Entwurf auf die saubere Fassung zurueckgesetzt - "
                  "er kann unveraendert von Hand gesendet werden.")
        except SystemExit as fehler:
            print(f"WARNUNG: Entwurf nicht zurueckgesetzt ({fehler})")
            beanstandungen = beanstandungen + [
                "ACHTUNG: Der Entwurf traegt noch den internen Stopp-Kasten "
                "- nicht von Hand senden, ohne ihn vorher zu entfernen"]

        # Bei einer gestoppten Ausgabe bleiben die alten Signaturen stehen:
        # Versendet wurde nichts, also hat die Leserschaft die Rubrik nicht
        # gesehen, und morgen soll sie es noch einmal versuchen.
        schreibe_status("gestoppt", titel, betreff, offen, link, beanstandungen,
                        None, empfaenger, gesamt, aussortiert, vorher)
    else:
        mc.terminieren(kid, termin)
        print(f"Torwaechter: nichts zu beanstanden - terminiert auf {termin}.")
        schreibe_status("terminiert", titel, betreff, offen, link, [], termin,
                        empfaenger, gesamt, aussortiert, signaturen)

    print(f"Entwurf angelegt: {titel} - {len(offen)} Studien aus {len(t)} Tag(en)")
    if len(t) > 1:
        print(f"  darunter Nachzuegler seit {t[-1]} (zuletzt versendet: {seit or 'noch nie'})")
    print(f"Kampagne: {link}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
