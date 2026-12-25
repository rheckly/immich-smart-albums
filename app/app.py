#!/usr/bin/env python3
"""
Immich Smart Albums – dynamische Personen-Alben mit kleiner Weboberfläche.

* Regeln: Personen mit UND / ODER, Personen ausschliessen
* legt das Album in Immich an, gleicht es per Zeitplan ab
* Freigaben wie in Immich: an Immich-Benutzer (Viewer/Editor) und öffentlicher Link
* Definitionen in DATA_DIR/albums.json
* Verwaltung nur nach Anmeldung: Passwort und Code aus der Authenticator-App (auth.py, DATA_DIR/auth.json)
* öffentliche Galerie (gallery.py): Fotos aus Public-Alben nach Ordner, auf einem eigenen Port
* Übersicht pro Person: /s/<Code> (und /s/<Code>/<album>) über einen zweiten, öffentlichen Port
  (nur Übersicht und Weiterleitung) auf Immich; Codes älterer Freigaben in DATA_DIR/link_codes.json

Nur Python-Standardbibliothek (läuft in python:3.12-alpine); einzig die Linkvorschau holt sich Pillow selbst (preview.py).
"""
import base64
import concurrent.futures
import functools
import hashlib
import hmac
import html
import io
import json
import os
import posixpath
import re
import secrets
import shutil
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # eigene Module daneben, auch mit python -I
import auth  # noqa: E402
import board as boardmod  # noqa: E402
import contacthub  # noqa: E402
import contactimport  # noqa: E402
import contacts as contactsmod  # noqa: E402
import contactsmart  # noqa: E402
import family  # noqa: E402
import gallery  # noqa: E402
import immich  # noqa: E402
import homepage  # noqa: E402
import hub as hubmod  # noqa: E402
import jobs as jobmod  # noqa: E402
import mailer  # noqa: E402
import monitor as monmod  # noqa: E402
import ownphotos  # noqa: E402
import personal_page as pp  # noqa: E402
import preview as previews  # noqa: E402
import slowlog  # noqa: E402
import store as storemod  # noqa: E402
import upload as upmod  # noqa: E402
import zipdl  # noqa: E402

sys.stdout.reconfigure(errors="replace")  # Umlaute/Pfeile im Log dürfen nie eine Aktion abbrechen

IMMICH_URL = os.environ.get("IMMICH_URL", "http://immich_server:2283").rstrip("/")
API_KEY = os.environ.get("IMMICH_API_KEY", "")
# Immich öffentlich: einheitlicher Name IMMICH_PUBLIC_URL (wie Mosaik/Collage), PUBLIC_URL bleibt als Rückfall lesbar
PUBLIC_URL = (os.environ.get("IMMICH_PUBLIC_URL") or os.environ.get("PUBLIC_URL") or IMMICH_URL).rstrip("/")  # ohne Wert: interne Adresse
SHARE_URL = (os.environ.get("SHARE_URL") or PUBLIC_URL).rstrip("/")  # leer = Standard (1.0.151); Freigabelinks: eigener Name, intern auf die öffentliche Adresse (WhatsApp Desktop)
DATA_DIR = os.environ.get("DATA_DIR", "/data")
SYNC_INTERVAL_MIN = int(os.environ.get("SYNC_INTERVAL_MIN", "30"))  # Standard-Takt der Jobs, solange unter Jobs nichts eingestellt ist
# Meldungen der Jobs (1.0.89): Adresse mit Thema lässt sich auch in der App setzen, Token nur hier
NTFY_URL = os.environ.get("NTFY_URL", "")
NTFY_TOKEN = os.environ.get("NTFY_TOKEN", "")
JOBS_POLL_SEC = int(os.environ.get("JOBS_POLL_SEC") or 60)  # so oft fragt Smart Albums den Album Creator nach seinem Stand
PORT = int(os.environ.get("PORT", "8080"))
LINK_PORT = int(os.environ.get("LINK_PORT", "8081"))  # öffentlich über NPM: nur Übersicht und Weiterleitung
LINK_URL = (os.environ.get("LINK_URL") or f"http://localhost:{LINK_PORT}").rstrip("/")  # so erreicht der Reverse Proxy diesen Port
TRIGGER_URL = os.environ.get("TRIGGER_URL", "").rstrip("/")  # immich-album-creator (Folder Album Creator), leer = aus
TRIGGER_API_KEY = os.environ.get("TRIGGER_API_KEY", "")
TRIGGER_ON = bool(TRIGGER_URL and TRIGGER_API_KEY)  # Schalter «Aus Ordnern»: beide gesetzt = an
OVERVIEW_URL = (os.environ.get("OVERVIEW_URL") or SHARE_URL).rstrip("/")  # leer = Standard (1.0.151); dort sehen Personen ihre Übersicht
# öffentlicher Port: nach so vielen ungültigen Links in FAIL_WINDOW Sekunden ist die IP BLOCK_MIN Minuten gesperrt
FAIL_LIMIT = int(os.environ.get("LINK_FAIL_LIMIT", "10"))
FAIL_WINDOW = int(os.environ.get("LINK_FAIL_WINDOW", "600"))
BLOCK_MIN = int(os.environ.get("LINK_BLOCK_MIN", "60"))
DEFS_FILE = os.path.join(DATA_DIR, "albums.json")
SEARCH_FILE = os.path.join(DATA_DIR, "search_albums.json")  # Alben aus einer Suche (1.0.127): Formel, Läufe für «Rückgängig»
TRACK_FILE = os.path.join(DATA_DIR, "smart_tracked.json")  # «Nur ergänzen» (1.0.138): ergänzte und gesperrte Fotos pro Smart-Album
CODES_FILE = os.path.join(DATA_DIR, "link_codes.json")  # Codes älterer Freigaben (seit 1.0.139, vorher aus DATA_DIR/import berechnet)
RETIRED_FILE = os.path.join(DATA_DIR, "retired_codes.json")  # stillgelegte Codes, bleiben es auch nach neuem Export
RETIRED_NAMES_FILE = os.path.join(DATA_DIR, "retired_names.json")  # Anzeigename beim Stilllegen, nur für die Personen-Liste
NEW_CODE = re.compile(r"sa[a-z0-9]{16}")  # Code einer in Smart Albums angelegten Person
RCPT_FILE = os.path.join(DATA_DIR, "recipients.json")  # Namen zu den Codes; neue Personen nur hier – ins Backup!
PIC_FILE = os.path.join(DATA_DIR, "recipients_pics.json")  # Bild pro Code: {"person": Immich-Person} oder {"asset": Foto}
CONNECT_KEY = os.environ.get("CONNECT_KEY", "")  # Zugang für Immich Mosaik zu /api/connect/; leer = aus
# Schalter (1.0.140): leer = aus, die Oberfläche blendet aus, was nicht aktiv ist (features()). Familie: Umschalter
# «Etwas anderes», Dienste unter «Über», «Andere Dienste öffnen»; ohne Familie auch keine fremden Links und Marken-Statistik.
FAMILY_ON = bool((os.environ.get("FAMILY_ID") or "").strip())
AUTH = auth.Store(os.path.join(DATA_DIR, "auth.json"))  # Zugang zur Verwaltung; löschen = neu einrichten
PP_FILE = os.path.join(DATA_DIR, "pp_albums.json")  # früher übernommene Alben mit ihren Links (nur noch gelesen)
IMMICH_LIBRARY = os.environ.get("IMMICH_LIBRARY", "").strip()  # Galerie: oberster Ordner unter diesem Pfad = Album;
# leer = Importpfade der externen Bibliotheken aus Immich, mehrere mit Komma
# Quellen (1.0.144, TQ5): externe Libraries aus Immich + «Hochgeladen»; SOURCES_ENABLED=off schaltet den Filter ab.
# SOURCE_PATHS nur, wenn der Key GET /libraries nicht darf: «Name=/pfad,/pfad2;Name2=/pfad3», Standard leer
SOURCES_ON = os.environ.get("SOURCES_ENABLED", "on").strip().lower() not in ("0", "off", "false", "no", "aus")
SOURCE_PATHS = os.environ.get("SOURCE_PATHS", "").strip()
# Tag-Verwaltung (1.0.144, TQ1–TQ4): TAGS_ENABLED=off blendet den Bereich aus; ohne Recht tag.read ist er auch weg
TAGS_ON = os.environ.get("TAGS_ENABLED", "on").strip().lower() not in ("0", "off", "false", "no", "aus")
# Smart-Tags (1.0.145, Version C): Regel → Tag mit Job; SMART_TAGS_ENABLED=off blendet sie aus (Tag-Verwaltung bleibt)
SMART_TAGS_ON = TAGS_ON and os.environ.get("SMART_TAGS_ENABLED", "on").strip().lower() not in ("0", "off", "false", "no", "aus")
HERE =os.path.dirname(os.path.abspath(__file__))

# Protokoll (wann, wer, was): alle Tätigkeiten in der Verwaltung, die letzten PROTOCOL_KEEP Einträge
PROTOCOL_FILE = os.path.join(DATA_DIR, "protocol.jsonl")
PROTOCOL_KEEP = 2000
_protocol_lock = threading.Lock()
_protocol_n = None  # Zeilen in der Datei, beim ersten Schreiben gezählt
_actor = threading.local()  # pro Anfrage: wer handelt; Hintergrund-Arbeiten = «System»


def set_actor(who):
    _actor.who = who


def actor():
    return getattr(_actor, "who", "") or "System"


def protocol(what, person=""):
    """Eintrag ins Protokoll; beim Überlauf bleiben die letzten PROTOCOL_KEEP."""
    global _protocol_n
    e = {"when": datetime.now().astimezone().isoformat(timespec="seconds"), "who": actor(), "what": str(what)[:500]}
    if person:
        e["person"] = str(person)[:80]
    with _protocol_lock:
        try:
            if _protocol_n is None:
                _protocol_n = sum(1 for _ in open(PROTOCOL_FILE, encoding="utf-8")) if os.path.exists(PROTOCOL_FILE) else 0
            with open(PROTOCOL_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
            _protocol_n += 1
            if _protocol_n > PROTOCOL_KEEP + 200:
                with open(PROTOCOL_FILE, encoding="utf-8") as f:
                    keep = f.readlines()[-PROTOCOL_KEEP:]
                with open(PROTOCOL_FILE + ".tmp", "w", encoding="utf-8") as f:
                    f.writelines(keep)
                os.replace(PROTOCOL_FILE + ".tmp", PROTOCOL_FILE)
                _protocol_n = len(keep)
        except OSError as ex:
            print(f"Protokoll: {ex}", flush=True)


def act(msg, person=""):
    """Tätigkeit: ins Log und ins Protokoll."""
    log(msg)
    protocol(msg, person)


def load_protocol(who=""):
    """Einträge, neueste zuerst; who = nur die einer Person (handelnd oder betroffen)."""
    out = []
    with _protocol_lock:
        if os.path.exists(PROTOCOL_FILE):
            with open(PROTOCOL_FILE, encoding="utf-8") as f:
                for line in f.readlines()[-PROTOCOL_KEEP:]:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(e, dict) and (not who or who in (e.get("who"), e.get("person"))):
                        out.append({k: str(e.get(k) or "") for k in ("when", "who", "what", "person")})
    out.reverse()
    return out


def _fold(t):
    """Für die Suche: klein, ohne Akzente (ä = a), wie norm() in der Seite."""
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", str(t or "")) if not unicodedata.combining(c)).lower()


def protocol_match(e, q):
    """Alle Wörter der Suche kommen in Wann, Wer, Was oder Person vor (Teilwörter: «widerruf» trifft «widerrufen»)."""
    hay = _fold(" ".join((e["when"].replace("T", " ")[:16], e["who"], e["what"], e["person"])))
    return all(w in hay for w in _fold(q).split())


def protocol_csv(who="", q=""):
    import csv
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Wann", "Wer", "Was", "Kontakt"])
    for e in (x for x in load_protocol(who) if protocol_match(x, q)):
        w.writerow([e["when"].replace("T", " ")[:19], e["who"], e["what"], e["person"]])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")

GALLERY_PORT = int(os.environ.get("GALLERY_PORT", "8082"))  # öffentlich über NPM: nur die Galerie
GALLERY_URL = (os.environ.get("GALLERY_URL") or f"http://localhost:{GALLERY_PORT}").rstrip("/")  # so sehen Besucher sie
EVENTS_ADMIN_URL = os.environ.get("EVENTS_ADMIN_URL", "").strip()  # eigene Events-Verwaltung (Repo immich_events); leer = keine Box «Events»
# Events nur als Protokoll-Quelle (Entscheid 163, Schritt 1): Docker-intern, mit SMART_HUB_API_KEY; nur lesen, keine Jobs, kein Steuern
EVENTS_INTERNAL_URL = (os.environ.get("EVENTS_INTERNAL_URL") or ("http://immich_events:8080" if EVENTS_ADMIN_URL else "")).strip().rstrip("/")
# Statistik in Umami: je Seite eine Website-ID, leer = kein Tracking. Einheitliche Namen in allen Marken (16.11.2026):
# UMAMI_WEBSITE_ID (Verwaltung), UMAMI_LINKS_ID (Freigabeseiten), UMAMI_PUBLIC_ID (Galerie public.immich, nur Smart). Übergang 1.0.68: die alten
# Namen UMAMI_ID_ADMIN/_LINKS/_GALLERY gelten noch, wenn der neue fehlt; fallen in der nächsten Version weg.
def env_new_old(new, old):
    v = os.environ.get(new)
    return (v if v is not None else os.environ.get(old, "")).strip()


UMAMI_URL = os.environ.get("UMAMI_URL", "").strip().rstrip("/")  # leer = kein Tracking, auch wenn Website-IDs gesetzt sind
UMAMI_ORIGIN = "{0.scheme}://{0.netloc}".format(urllib.parse.urlparse(UMAMI_URL)) if UMAMI_URL else ""
UMAMI_ADMIN = env_new_old("UMAMI_WEBSITE_ID", "UMAMI_ID_ADMIN")
UMAMI_LINKS = env_new_old("UMAMI_LINKS_ID", "UMAMI_ID_LINKS")
UMAMI_GALLERY = env_new_old("UMAMI_PUBLIC_ID", "UMAMI_ID_GALLERY")
if not UMAMI_URL:
    UMAMI_ADMIN = UMAMI_LINKS = UMAMI_GALLERY = ""
UMAMI_BRAND = "smart-album"  # Tag aller Seiten der Marke (Verwaltung, Übersichten, Hinweisseiten, Galerie)
# data-domains von hp.js: nur auf diesen Hosts melden (Komma-Liste, leer = überall). Nur Hostnamen, nichts anderes
UMAMI_DOMAINS = re.sub(r"[^A-Za-z0-9.,:-]", "", os.environ.get("UMAMI_DOMAINS", ""))
# Gemeinsamer Baustein aller Marken (hp-umami.js, byte-gleich): einziges Tor nach Umami. Auf den Seiten mit Hash-CSP
# (Übersicht, Hinweisseite) inline, damit kein Pfad auf dem gemeinsamen Links-Host belegt wird
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "hp-umami.js"), encoding="utf-8") as _f:
    HP_UMAMI_JS = _f.read().replace("</", "<\\/")  # inline: «</script>» im Kommentar des Bausteins würde das Skript beenden
HP_HINT_JS = "hp.track('Hinweis',{grund:document.documentElement.dataset.g})"  # Grund aus data-g an <html>


def csp_hash(js):
    return f"'sha256-{base64.b64encode(hashlib.sha256(js.encode()).digest()).decode()}'"


def umami_links_attrs():
    """Attribute von hp.js auf den Freigabeseiten, wenn ein Skript es selbst anhängt."""
    attrs = {"src": UMAMI_URL + "/hp.js", "data-website-id": UMAMI_LINKS, "data-tag": UMAMI_BRAND, "data-before-send": "hpSend",
             "data-exclude-search": "true", "data-exclude-hash": "true"}
    if UMAMI_DOMAINS:
        attrs["data-domains"] = UMAMI_DOMAINS
    return attrs


def share_track_js():
    """Umami für die Immich-Seiten /s/<Slug> und /share/<Key> (über /og/g/…js, das NPM einfügt): Baustein mit Marke und /link/,
    dann hp.js. Solange NPM noch seinen alten Tracker (data-before-send="hpLink") einsetzt, bleibt es still, sonst zählt alles doppelt."""
    if not UMAMI_LINKS:
        return ""
    attrs = umami_links_attrs()
    return (HP_UMAMI_JS + "\n(function(){var d=document;function go(){if(window.hpSend||d.querySelector('script[data-before-send=\"hpLink\"]'))return;"
            f"var hp=window.hpUmami.create({{brand:{json.dumps(UMAMI_BRAND)},path:'/link/'}});window.hp=hp;window.hpSend=hp.send;"
            f"var s=d.createElement('script'),a={json.dumps(attrs)};s.defer=true;for(var k in a)s.setAttribute(k,a[k]);d.head.appendChild(s)}}"
            "if(d.readyState==='loading')d.addEventListener('DOMContentLoaded',go);else go()})();")


SHARE_TRACK_JS = share_track_js()


def umami_tags(site, path, inline=False):
    """Baustein hp-umami.js mit festem Pfad (/app/, /link/album-overview, /link/hinweis, /link/zip, /link/upload, /galerie/…) und danach hp.js von Umami.
    inline: Baustein im Dokument (Hash in der CSP) statt /hp-umami.js. Leer ohne Website-ID."""
    if not site:
        return ""
    attrs = f'data-brand="{UMAMI_BRAND}" data-path="{html.escape(path)}"'
    module = f"<script {attrs}>{HP_UMAMI_JS}</script>" if inline else f'<script src="/hp-umami.js" {attrs}></script>'
    domains = f' data-domains="{html.escape(UMAMI_DOMAINS)}"' if UMAMI_DOMAINS else ""
    return (module + f'<script defer src="{html.escape(UMAMI_URL)}/hp.js" data-website-id="{html.escape(site)}" data-tag="{UMAMI_BRAND}"'
            f' data-before-send="hpSend" data-exclude-search="true" data-exclude-hash="true"{domains}></script>')


def read_changelog():
    """CHANGELOG.md: «## <Version> – <Datum>», darunter «- Punkt» (Folgezeilen eingerückt). Neueste zuerst.
    Punkt mit Typ (1.0.104, Entscheid 43): «- `FIX` Text» -> {"type": "FIX", "text": "Text"}; ohne Präfix type="" (kein Abzeichen)."""
    out = []
    try:
        with open(os.path.join(HERE, "CHANGELOG.md"), encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return out
    for ln in lines:
        if ln.startswith("## "):
            ver, _, date = ln[3:].partition(" – ")
            out.append({"version": ver.strip(), "date": date.strip(), "items": []})
        elif out and ln.startswith("- "):
            m = re.match(r"`(NEW|CHG|FIX|LNG)`\s+(.*)", ln[2:].strip())
            out[-1]["items"].append({"type": m[1], "text": m[2]} if m else {"type": "", "text": ln[2:].strip()})
        elif out and out[-1]["items"] and ln.startswith("  ") and ln.strip():
            out[-1]["items"][-1]["text"] += " " + ln.strip()
    return out


CHANGELOG = read_changelog()
VERSION = CHANGELOG[0]["version"] if CHANGELOG else "?"
VERSION_DATE = ".".join(reversed(CHANGELOG[0]["date"].split("-"))) if CHANGELOG else ""  # 2026-11-01 -> 01.11.2026


def built_at():
    """«Erstellt» in «Über» (Entscheid 27): jüngste App-Datei, Datum und Uhrzeit in der Zeitzone des Containers (TZ),
    z. B. «25.11.2026, 22:43». Das Deploy kopiert die Dateien, also ist das der Zeitpunkt des Builds auf dem NAS."""
    try:
        ts = max(os.path.getmtime(os.path.join(HERE, f)) for f in os.listdir(HERE)
                 if f.endswith((".py", ".html", ".js", ".md")) and os.path.isfile(os.path.join(HERE, f)))
    except (OSError, ValueError):
        return ""
    return datetime.fromtimestamp(ts).astimezone().strftime("%d.%m.%Y, %H:%M")

# defs_lock schützt jedes Lesen-Ändern-Schreiben von albums.json (auch über Immich-Aufrufe hinweg),
# sync_lock sorgt dafür, dass immer nur ein Abgleich läuft
defs_lock = threading.RLock()
sync_lock = threading.Lock()
pp_lock = threading.RLock()  # pp_albums.json
running = set()  # Definitionen, deren Abgleich läuft oder wartet


log = immich.log
ImmichError = immich.ImmichError
is_not_found = immich.is_not_found


class SyncStop(Exception):
    """Abgleich bewusst nicht ausgeführt (Meldung landet als lastError in der Definition)."""


class AlbumMissing(SyncStop):
    pass


_immich_call = immich.make_api(IMMICH_URL, API_KEY)


def _immich_api(method, path, body=None, raw=False, key=None):
    """Immich-Aufruf mit Dauer-Log: lange Abfragen stehen mit Weg und Dauer im Log, ohne IDs und Suchtext."""
    with slowlog.watch("Immich", method, path, slowlog.IMMICH_SECS, log):
        return _immich_call(method, path, body, raw, key)


STORE = storemod.Store(os.path.join(DATA_DIR, "store"))  # Marken-Speicher: gesammelter Stand aller Quellen
_LINK_PATH_RE = re.compile(r"^/shared-links/([0-9a-fA-F-]{36})$")
_ALBUM_PATH_RE = re.compile(r"^/albums/([0-9a-fA-F-]{36})$")
# Immich-Links, die seit dem letzten Stand geändert wurden. Jede Änderung hat eine laufende Nummer: Eine Liste, deren Abfrage
# vorher begann, kennt sie vielleicht nicht und darf sie nicht als erledigt abhaken (hist: Link -> Nummer, full: ganze Liste).
_link_dirty = {"ids": set(), "full": False, "n": 0, "hist": {}, "fulln": 0}
_link_dirty_lock = threading.Lock()


def link_mark(lid=None):
    """Link (ohne lid: die ganze Liste) als geändert merken."""
    with _link_dirty_lock:
        d = _link_dirty
        d["n"] += 1
        if lid is None:
            d["full"], d["fulln"] = True, d["n"]
            return
        d["ids"].add(lid)
        d["hist"].pop(lid, None)
        d["hist"][lid] = d["n"]
        while len(d["hist"]) > 500:
            d["hist"].pop(next(iter(d["hist"])))


def link_seq():
    with _link_dirty_lock:
        return _link_dirty["n"]


def link_done(start):
    """Ganze Liste übernommen, deren Abfrage bei Nummer start begann: offen bleibt, was danach geändert wurde."""
    with _link_dirty_lock:
        d = _link_dirty
        d["ids"] = {i for i, n in d["hist"].items() if n > start}
        d["full"] = d["fulln"] > start


def api(method, path, body=None, raw=False, key=None):
    """Immich-Aufruf; Änderungen an Links (und gelöschte/umbenannte Alben) merkt sich der Speicher, damit Geteilte Links
    sie beim nächsten Lesen ohne ganze Sammlung nachführt; ebenso umbenannte Personen und geänderte Alben."""
    start = link_seq()
    r = _immich_api(method, path, body, raw, key)
    if not key and not raw:
        try:
            link_track(method, path, r, start)
            people_track(method, path, body)
            album_track(method, path, r)
        except Exception as e:  # noqa: BLE001  nie eine Aktion wegen des Speichers abbrechen
            log(f"Speicher: {method} {path}: {e}")
    return r


def link_track(method, path, r, start):
    base = path.split("?")[0]
    if method == "GET" and base == "/shared-links" and isinstance(r, list) and STORE.get("immich"):
        immich_store_links(r, start)
        return
    m = _LINK_PATH_RE.match(base)
    if method == "POST" and base == "/shared-links" and isinstance(r, dict) and r.get("id"):
        lid = r["id"]
    elif m and method in ("PATCH", "DELETE"):
        lid = m.group(1)
    elif _ALBUM_PATH_RE.match(base) and method in ("PATCH", "DELETE"):
        link_mark()
        return
    else:
        return
    link_mark(lid)


def fetch_people(with_hidden):
    people, page = [], 1
    while True:
        r = api("GET", f"/people?withHidden={str(with_hidden).lower()}&size=500&page={page}")
        people += r.get("people", [])
        if not r.get("hasNextPage"):
            break
        page += 1
    return people


def known_people():
    """{id: name} aller Personen inkl. ausgeblendeter, immer frisch aus Immich – zum Prüfen vor dem Schreiben und zum
    Erkennen gelöschter/zusammengeführter. Zum Anzeigen people_shown() oder names_shown() nehmen."""
    return {p["id"]: p.get("name") or "" for p in fetch_people(True)}


# ------------------------------------------------- Personen-Speicher (1.0.250): Personen, Fotozahlen, Benutzer
# DATA_DIR/store/people.json, gefüllt vom Job «Personen aus Immich holen». Ansichten lesen nur *_shown() und warten nie auf
# Immich; Prüfungen vor dem Schreiben nehmen known_people(). Die Datei enthält Namen: nie ins Log.
#   {"people": [{"id", "name", "hidden"}], "users": [{"id", "name", "email"}] | None, "me": Benutzer, "counts": {id: Zahl},
#    "countsAt": Zeitpunkt der letzten ganzen Zählung}
PEOPLE_COUNT_SECS = 24 * 3600  # so lange gelten die Fotozahlen; neue Personen zählt jeder Lauf
PEOPLE_COUNT_PAR = 4  # Immich zählt einzeln: höchstens so viele Abfragen gleichzeitig
PEOPLE_COUNT_GIVEUP = 10  # so viele Fehler nacheinander: Immich ist weg, Zählung abbrechen
_people_fill = threading.Lock()  # nur einer holt die Liste, die anderen warten und lesen dann denselben Stand
_people_force = {"counts": False}  # «Jetzt synchronisieren»: alle Fotozahlen neu
_people_named = {"n": 0, "hist": {}}  # eigene Umbenennungen: id -> (laufende Nummer, Name); schützt sie vor einem laufenden Abruf
_PERSON_PATH_RE = re.compile(r"^/people/([0-9A-Za-z-]+)$")


def _people_data():
    d = STORE.data("people")
    return d if isinstance(d, dict) and isinstance(d.get("people"), list) else None


def people_track(method, path, body):
    """Eigene Umbenennung in Immich gleich im Speicher nachführen."""
    m = _PERSON_PATH_RE.match(path.split("?")[0])
    if method != "PUT" or not m or not isinstance(body, dict) or "name" not in body:
        return
    pid, name = m.group(1), body["name"] or ""
    with STORE.lock:
        h = _people_named
        h["n"] += 1
        h["hist"].pop(pid, None)
        h["hist"][pid] = (h["n"], name)
        while len(h["hist"]) > 500:
            h["hist"].pop(next(iter(h["hist"])))
        if _people_data():
            STORE.update("people", lambda d: dict(d, people=[dict(p, name=name) if p["id"] == pid else p for p in d["people"]]))


def _user_row(u):
    return {"id": u["id"], "name": u.get("name") or u.get("email"), "email": u.get("email")}


def _people_list():
    """Personen und Benutzer holen und speichern; nur ganze Listen, sonst bleibt der alte Stand. Aufrufer hält _people_fill.
    Antwort: Fehlertext der Benutzer oder ""."""
    start = _people_named["n"]
    raw = list({p["id"]: p for p in fetch_people(True)}.values())  # beim Blättern verschobene Personen kämen doppelt
    seen = None
    if any("isHidden" not in p for p in raw):
        seen = {p["id"] for p in fetch_people(False)}
    rows = [{"id": p["id"], "name": p.get("name") or "",
             "hidden": bool(p.get("isHidden")) if seen is None else p["id"] not in seen} for p in raw]
    err, users, me = "", None, None
    try:
        users, me = [_user_row(u) for u in api("GET", "/users")], _user_row(api("GET", "/users/me"))
    except (ImmichError, OSError) as e:
        err, users = f"Benutzer: {e}"[:200], None
    with STORE.lock:
        old = _people_data() or {}
        named = {i: name for i, (n, name) in _people_named["hist"].items() if n > start}
        rows = [dict(p, name=named[p["id"]]) if p["id"] in named else p for p in rows]
        ids = {p["id"] for p in rows}
        STORE.put("people", {"people": rows, "users": old.get("users") if users is None else users,
                             "me": old.get("me") if users is None else me,
                             "counts": {i: n for i, n in (old.get("counts") or {}).items() if i in ids},
                             "countsAt": old.get("countsAt") or ""})
    return err


def _people_count(force):
    """Fotozahlen: nur Personen ohne Zahl, alle bei force oder nach PEOPLE_COUNT_SECS. Schlägt eine fehl, bleibt die alte.
    Antwort: (gezählt, fehlgeschlagen)."""
    d = _people_data()
    ids, have = [p["id"] for p in d["people"] if p["name"] and not p["hidden"]], d["counts"]
    whole = force or _age(d["countsAt"]) > PEOPLE_COUNT_SECS
    todo = ids if whole else [i for i in ids if i not in have]
    row, got, bad = [0], {}, []

    def one(pid):
        if row[0] < PEOPLE_COUNT_GIVEUP:
            try:
                got[pid] = int(api("GET", f"/people/{pid}/statistics")["assets"])
                row[0] = 0
                return
            except (ImmichError, OSError, KeyError, TypeError, ValueError):
                row[0] += 1
        bad.append(pid)
    if todo:
        with concurrent.futures.ThreadPoolExecutor(PEOPLE_COUNT_PAR) as ex:
            list(ex.map(one, todo))
        done = whole and row[0] < PEOPLE_COUNT_GIVEUP
        STORE.update("people", lambda x: dict(x, counts={**x["counts"], **got}, countsAt=storemod.now_iso() if done else x["countsAt"]))
    return len(got), len(bad)


def job_people():
    """Ein Lauf: zuerst die Listen (gleich gespeichert), danach die Fotozahlen."""
    force, _people_force["counts"] = _people_force["counts"], False
    try:
        with _people_fill:
            err = _people_list()
    except Exception as e:  # noqa: BLE001
        STORE.fail("people", getattr(e, "status", 0) or 0)
        return {"summary": "Immich nicht erreichbar, letzter Stand bleibt", "errors": [f"Immich: {e}"[:200]]}
    n, bad = _people_count(force)
    gave_up = bad >= PEOPLE_COUNT_GIVEUP and not n
    return {"summary": f"{len(_people_data()['people'])} Personen, {n} Fotozahlen" + (f", {bad} nicht erhalten" if bad else ""),
            "errors": ([err] if err else []) + (["Fotozahlen nicht erhalten, letzter Stand bleibt"] if gave_up else [])}


def people_missing():
    """Prüfung fand die gewählte Person nicht in Immich: die Auswahl ist alt, darum die Personen gleich neu holen."""
    if not JOBS.paused("people") and not JOBS.state["people"]["running"]:
        try:
            JOBS.run_now("people", "Person fehlt")
        except ValueError:
            pass
    return ValueError("Unbekannte Immich-Person. Die Personen werden gerade neu geholt, bitte danach nochmals wählen.")


def _people_shown():
    """Stand zum Anzeigen; ganz ohne Stand (erster Start) einmal direkt aus Immich."""
    d = _people_data()
    if d is None:
        with _people_fill:
            if _people_data() is None:
                _people_list()
        d = _people_data()
    return d


def people_shown():
    """Personen für die Auswahl, aus dem Speicher: nur sichtbare mit Namen."""
    return sorted(({"id": p["id"], "name": p["name"]} for p in _people_shown()["people"] if p["name"] and not p["hidden"]),
                  key=lambda p: p["name"].lower())


def names_shown():
    """{id: Name} aller Personen (auch ausgeblendete) zum Anzeigen, aus dem Speicher; None ohne Stand und ohne Immich."""
    try:
        return {p["id"]: p["name"] for p in _people_shown()["people"]}
    except (ImmichError, OSError):
        return None


def counts_shown():
    """Anzahl Fotos pro Person aus dem Speicher; fehlende stehen nicht darin."""
    return _people_shown()["counts"]


# ------------------------------------------------- Alben-Speicher (1.0.251): alle Immich-Alben, eigene und geteilte
# DATA_DIR/store/albums.json, gefüllt vom Job «Alben aus Immich holen», mit den Feldnamen von Immich. Ansichten lesen nur
# albums_shown(); eigene Änderungen merkt album_track(), sie werden beim nächsten Lesen einzeln nachgeholt. Vor jeder
# Änderung an einem Album wird dieses weiterhin direkt geholt. Die Datei enthält Albumnamen: nie ins Log, nie an Gäste.
ALBUM_FIX_MAX = 40  # so viele Alben einzeln nachholen, sonst die ganze Liste
ALBUM_FIX_PAR = 4
ALBUM_FIX_WAIT = 60  # Sekunden Pause, wenn das Nachholen nicht ging
ALBUM_OLD_SECS = 600  # Freigaben geöffnet und Stand älter: Job im Hintergrund starten
_album_fill = threading.Lock()  # nur einer holt die ganze Liste
_album_fix_lock = threading.Lock()  # nur einer holt einzelne Alben nach
# dirty: noch nachzuholen; hist: eigene Änderungen (id -> laufende Nummer) seit Beginn des letzten ganzen Abrufs, damit ein
# laufender Abruf sie nicht überschreibt; gone: id -> bis wann nicht nochmals fragen
_album_mark = {"n": 0, "dirty": set(), "hist": {}, "gone": {}, "wait": 0}
_ALBUM_SUB_RE = re.compile(r"^/albums/([0-9a-fA-F-]{36})(/.+)?$")


def _album_rows():
    d = STORE.data("albums")
    return d["albums"] if isinstance(d, dict) and isinstance(d.get("albums"), list) else None


def _album_owner(a):
    """Besitzer {id, name}: v3 nur in albumUsers mit role owner; älter als Feld owner; sonst ownerId."""
    u = next((x.get("user") or {} for x in a.get("albumUsers") or [] if x.get("role") == "owner"), None) or a.get("owner") or {}
    return {"id": u.get("id") or a.get("ownerId") or "", "name": u.get("name") or ""}


def _album_row(a, own=None):
    owner = _album_owner(a)
    if own is None:
        me = (_people_data() or {}).get("me") or {}
        own = not me.get("id") or not owner["id"] or owner["id"] == me["id"]
    return dict({k: a.get(k) for k in ("id", "albumThumbnailAssetId", "startDate", "endDate", "updatedAt")},
                albumName=a.get("albumName") or "", assetCount=a.get("assetCount") or 0, owner=owner, own=own)


def _album_put(rows, gone=()):
    """Einzelne Zeilen ersetzen, anfügen oder entfernen. Aufrufer hält STORE.lock."""
    new = {r["id"]: r for r in rows}
    drop = set(gone)

    def apply(d):
        have = {r["id"] for r in d["albums"]}
        return dict(d, albums=[new.get(r["id"], r) for r in d["albums"] if r["id"] not in drop]
                    + [r for i, r in new.items() if i not in have])
    if _album_rows() is not None and (new or drop):
        STORE.update("albums", apply)


def album_track(method, path, r):
    """Eigene Änderung an einem Album: neues und gelöschtes gleich nachführen, alles andere beim nächsten Lesen nachholen."""
    if method == "GET":
        return
    base = path.split("?")[0]
    m = _ALBUM_SUB_RE.match(base)
    new = method == "POST" and base == "/albums" and isinstance(r, dict) and r.get("id")
    if not m and not new:
        return
    aid = r["id"] if new else m.group(1)
    with STORE.lock:
        k = _album_mark
        k["n"] += 1
        k["hist"][aid] = k["n"]
        k["gone"].pop(aid, None)
        if new:
            _album_put([_album_row(r, True)])
        elif method == "DELETE" and not m.group(2):
            k["dirty"].discard(aid)
            _album_put([], [aid])
        else:
            k["dirty"].add(aid)


def _album_list():
    """Eigene und geteilte Alben holen und speichern. Scheitert eine der beiden Abfragen, bleibt der alte Stand (nie eine
    halbe Liste). Aufrufer hält _album_fill."""
    start = _album_mark["n"]
    with concurrent.futures.ThreadPoolExecutor(2) as ex:
        f_own, f_shared = ex.submit(_immich_api, "GET", "/albums"), ex.submit(_immich_api, "GET", "/albums?shared=true")
        lists = ((True, f_own.result()), (False, f_shared.result()))
    rows = {}
    for own, got in lists:
        for a in got:
            rows.setdefault(a["id"], _album_row(a, own))
    with STORE.lock:
        k = _album_mark
        late = {i: n for i, n in k["hist"].items() if n > start}  # während des Abrufs selbst geändert: unser Stand gilt
        have = {r["id"]: r for r in _album_rows() or []}
        for i in late:
            if i in have:
                rows[i] = have[i]
            elif i not in k["dirty"]:
                rows.pop(i, None)  # selbst gelöscht
        STORE.put("albums", {"albums": list(rows.values())})
        k["hist"], k["gone"], k["wait"] = late, {}, 0
        k["dirty"] &= set(late)


def _album_fetch(ids):
    """Alben einzeln holen: ({id: Album oder None = gibt es nicht mehr}); fehlende Schlüssel = nicht erhalten."""
    got = {}

    def one(aid):
        try:
            got[aid] = _immich_api("GET", f"/albums/{aid}")
        except ImmichError as e:
            if is_not_found(e):  # jede andere Absage lässt die Zeile stehen
                got[aid] = None
        except OSError:
            pass
    with concurrent.futures.ThreadPoolExecutor(ALBUM_FIX_PAR) as ex:
        list(ex.map(one, ids))
    return got


def _album_fix(links):
    """Geänderte Alben und solche aus links, die im Speicher fehlen, einzeln nachholen; sehr viele holt der Job."""
    with _album_fix_lock:
        k, now = _album_mark, time.time()
        if now < k["wait"]:
            return
        with STORE.lock:
            have = {r["id"]: r for r in _album_rows()}
            want = {(x.get("album") or {}).get("id") or x.get("albumId") for x in links or [] if x.get("type") != "INDIVIDUAL"}
            todo = k["dirty"] | {i for i in want if i and i not in have and k["gone"].get(i, 0) < now}
            seen = {i: k["hist"].get(i) for i in todo}
        if not todo:
            return
        if len(todo) > ALBUM_FIX_MAX:
            album_refresh("viele Änderungen")
            return
        got = _album_fetch(sorted(todo))
        with STORE.lock:
            same = {i for i in got if k["hist"].get(i) in (seen[i], None)}  # inzwischen nochmals geändert: bleibt offen
            _album_put([_album_row(got[i], (have.get(i) or {}).get("own")) for i in same if got[i]],
                       [i for i in same if not got[i] and i in have])
            k["dirty"] -= same
            k["gone"].update({i: now + ALBUM_FIX_WAIT for i in same if not got[i]})
        if len(got) < len(todo):
            k["wait"] = time.time() + ALBUM_FIX_WAIT


def albums_shown(links=None):
    """Alle Alben zum Anzeigen aus dem Speicher, mit den eigenen Änderungen: [{id, albumName, assetCount,
    albumThumbnailAssetId, startDate, endDate, updatedAt, owner, own}]. links: Immich-Links, deren Alben dabei sein müssen.
    Ganz ohne Stand (erster Start) einmal direkt aus Immich."""
    if _album_rows() is None:
        with _album_fill:
            if _album_rows() is None:
                _album_list()
    _album_fix(links)
    return _album_rows()


def album_refresh(why):
    """Job im Hintergrund starten, wenn er nicht pausiert ist und nicht schon läuft."""
    if not JOBS.paused("albums") and not JOBS.state["albums"]["running"]:
        try:
            JOBS.run_now("albums", why)
        except ValueError:
            pass


def album_opened():
    """Freigaben geöffnet: ist der Stand älter als ALBUM_OLD_SECS, holt der Job im Hintergrund einen neuen."""
    m = STORE.meta("albums") or {}
    if JOBS.every("albums") and min(_age(m.get("at")), _age(m.get("tried"))) > ALBUM_OLD_SECS:
        album_refresh("Stand älter als 10 Minuten")


def job_albums():
    try:
        with _album_fill:
            _album_list()
    except Exception as e:  # noqa: BLE001
        STORE.fail("albums", getattr(e, "status", 0) or 0)
        return {"summary": "Immich nicht erreichbar, letzter Stand bleibt", "errors": [f"Immich: {e}"[:200]]}
    return {"summary": f"{len(_album_rows())} Alben", "errors": []}


class RunPeople:
    """Personen für einen Abgleichlauf: einmal frisch aus Immich statt pro Smart-Album, nie aus dem Speicher.
    Fehlt eine Person, holt get() die Liste nochmals, bevor jemand sie für gelöscht hält; ebenso nach MAX Sekunden."""
    MAX = 300

    def __init__(self):
        self.known, self.at, self.new = None, 0.0, False

    def load(self):
        t = time.monotonic()
        self.known, self.at, self.new = known_people(), t, True  # new: für dieses Album eben geholt
        return self.known

    def get(self, need):
        self.new = False
        if self.known is None or time.monotonic() - self.at > self.MAX or set(need) - self.known.keys():
            return self.load()
        return self.known


def check_id(i):
    if not isinstance(i, str) or not i or not all(c.isalnum() or c == "-" for c in i):
        raise ValueError(f"ungültige ID: {i!r}")
    return i


def list_users(owner=False):
    """Immich-Benutzer ohne mich zur Anzeige, aus dem Speicher; mit owner=True steht der Eigentümer (API-Schlüssel) zuoberst."""
    d = _people_shown()
    users, me = d["users"], d["me"]
    if users is None:
        users, me = [_user_row(u) for u in api("GET", "/users")], _user_row(api("GET", "/users/me"))
    return ([dict(me, owner=True)] if owner else []) + [u for u in users if u["id"] != me["id"]]


def search_ids(flt):
    """Alle Asset-IDs zu einem Such-Filter (neue Such-API ab Immich 3.2: filter + cursor)."""
    ids, cursor = set(), None
    while True:
        body = {"filter": flt, "size": 1000, "withExif": False}
        if cursor:
            body["cursor"] = cursor
        r = api("POST", "/search/metadata", body)
        assets = r.get("assets", {})
        ids.update(a["id"] for a in assets.get("items", []))
        cursor = assets.get("nextCursor")
        if not cursor:
            break
    return ids


# ------------------------------------------------- Regel als Ausdrucksbaum (1.0.102, docs/konzept-smart-album-typen.md)
# Gruppe:   {"op": "and"|"or", "items": [...], "without": [...]}  – «without» wird abgezogen (OHNE), nie allein
# Baustein: {"person": id} | {"place": {"country"?, "state"?, "city"?}} | {"period": {"from"?, "to"?}} (Tage in Lokalzeit)
#           oder {"period": {"years"?: [2012], "months"?: [5]}} (1.0.127, Album aus einer Suche): Monate ohne Jahr = jedes Jahr
#           oder {"source": id} | {"tag": id} | {"album": id} (Version C, docs/konzept-tag-manager-quellen.md C1/C1a, nur «Kombination»)
#           oder {"folder": {"path": "/photos/2024", "sub": true}} (1.0.147, Typ «Ordner», docs/konzept-smart-album-typen.md §8)
#           oder Merkmale (1.0.157, nur «Kombination»): {"camera": {"make"?, "model"?, "lens"?}} | {"rating": 1..5} (ab n Sternen)
#           | {"favorite": true} | {"kind": "image"|"video"|"live"} (Live Photo = Foto mit Videoteil)
#           oder {"pgroup": "pg_…"} (1.0.159): eine gespeicherte Personen-Gruppe, beim Rechnen durch ihre Formel ersetzt
# Alte Alben (people/logic/exclude) sind eine Gruppe; einfache Personen-Formeln werden weiter so gespeichert.
RULE_DEPTH = 3
PLACE_FIELDS = ("country", "state", "city")
LEAF_KINDS = ("person", "place", "period", "folder", "source", "tag", "album", "camera", "rating", "favorite", "kind", "pgroup")
CAMERA_FIELDS = {"make": "make", "model": "model", "lens": "lensModel"}  # Baustein -> Immich-Filter
KIND_FILTER = {"image": ("type", "IMAGE"), "video": ("type", "VIDEO"), "live": ("isMotion", True)}
TYPE_KINDS = {"person": {"person", "pgroup"}, "person_group": {"person", "pgroup"}, "place": {"place"}, "period": {"period"}, "folder": {"folder"}, "combo": set(LEAF_KINDS)}
TYPE_LABEL = {"person": "Person", "person_group": "Personengruppe", "object": "Objekt", "place": "Ort", "period": "Zeitraum", "folder": "Ordner",
              "combo": "Kombination"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PGROUP_ID_RE = re.compile(r"^pg_[A-Za-z0-9-]{1,40}$")


def base_filter(archived=True):
    # Papierkorb ausschliessen (die neue Suche tut das nicht von sich aus),
    # "hidden" = Videoteil von Live-Fotos, "locked" = gesperrter Ordner.
    # archived=False: nur die Zeitachse (Album aus einer Suche, Schalter «Archivierte mitnehmen»)
    return {"trashedAt": {"eq": None}, "visibility": {"in": ["timeline", "archive"] if archived else ["timeline"]}}


def rule_tree(d):
    """Regel einer Definition als Baum; alte Personen-Regeln werden übersetzt (am Ergebnis ändert sich nichts)."""
    if d.get("rule"):
        return d["rule"]
    return {"op": "or" if d.get("logic") == "OR" else "and", "items": [{"person": p} for p in d.get("people", [])],
            "without": [{"person": p} for p in d.get("exclude", [])]}


def is_group(n):
    return "items" in n


def leaf_kind(n):
    return next((k for k in LEAF_KINDS if k in n), None)


def rule_leaves(n, neg=False):
    """Alle Bausteine mit der Angabe, ob sie in einem «ohne» stehen."""
    if is_group(n):
        for x in n["items"]:
            yield from rule_leaves(x, neg)
        for x in n.get("without", []):
            yield from rule_leaves(x, True)
    else:
        yield n, neg


def clean_date(v):
    if not isinstance(v, str) or not DATE_RE.match(v):
        raise ValueError(f"Zeitraum: ungültiges Datum {v!r}")
    try:
        date.fromisoformat(v)
    except ValueError:
        raise ValueError(f"Zeitraum: ungültiges Datum {v}") from None
    return v


def clean_node(n, depth=1):
    if not isinstance(n, dict):
        raise ValueError("Selektion ungültig")
    if is_group(n) or "op" in n:
        if depth > RULE_DEPTH:
            raise ValueError(f"Höchstens {RULE_DEPTH} Ebenen (Klammern) in der Selektion")
        items = [clean_node(x, depth + 1) for x in n.get("items") or []]
        without = [clean_node(x, depth + 1) for x in n.get("without") or []]
        if not items:
            raise ValueError("Jede Gruppe braucht mindestens einen Baustein" + (" (nicht nur «ohne»)" if without else ""))
        return {"op": "or" if n.get("op") == "or" else "and", "items": items, "without": without}
    kind = leaf_kind(n)
    if kind == "person":
        return {"person": check_id(n["person"])}
    if kind == "place":
        p = n["place"] if isinstance(n["place"], dict) else {}
        out = {f: p[f].strip()[:200] for f in PLACE_FIELDS if isinstance(p.get(f), str) and p[f].strip()}
        if not out:
            raise ValueError("Ort: Land, Kanton oder Stadt wählen")
        return {"place": out}
    if kind == "period":
        p = n["period"] if isinstance(n["period"], dict) else {}
        if p.get("years") or p.get("months"):
            return {"period": clean_ym(p)}
        out = {f: clean_date(p[f]) for f in ("from", "to") if p.get(f)}
        if not out:
            raise ValueError("Zeitraum: «von» oder «bis» angeben")
        if out.get("from", "") > out.get("to", "9999"):
            raise ValueError("Zeitraum: «von» liegt nach «bis»")
        return {"period": out}
    if kind == "source":
        v = n["source"]
        if not isinstance(v, str) or not v or len(v) > 200 or any(ord(c) < 32 for c in v):
            raise ValueError("Quelle ungültig")
        return {"source": v}
    if kind in ("tag", "album"):
        return {kind: check_id(n[kind])}
    if kind == "pgroup":
        v = n["pgroup"]
        if not isinstance(v, str) or not PGROUP_ID_RE.match(v):
            raise ValueError("Personen-Gruppe ungültig")
        return {"pgroup": v}
    if kind == "folder":
        return {"folder": clean_folder(n["folder"])}
    if kind == "camera":
        c = n["camera"] if isinstance(n["camera"], dict) else {}
        out = {f: c[f].strip()[:200] for f in CAMERA_FIELDS if isinstance(c.get(f), str) and c[f].strip()}
        if not out:
            raise ValueError("Kamera: Hersteller, Modell oder Objektiv wählen")
        return {"camera": out}
    if kind == "rating":
        v = n["rating"]
        if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 5:
            raise ValueError("Bewertung: 1 bis 5 Sterne")
        return {"rating": v}
    if kind == "favorite":
        if n["favorite"] is not True:
            raise ValueError("Favorit ungültig")
        return {"favorite": True}
    if kind == "kind":
        if n["kind"] not in KIND_FILTER:
            raise ValueError("Medienart: Fotos, Videos oder Live Photos")
        return {"kind": n["kind"]}
    raise ValueError("Unbekannter Baustein in der Selektion")


def clean_folder(f):
    """Ordner-Baustein: absoluter Pfad ohne «/» am Ende, sub = mit Unterordnern (Standard)."""
    f = f if isinstance(f, dict) else {"path": f}
    p = f.get("path")
    if not isinstance(p, str) or not p.startswith("/") or len(p) > 1000 or any(ord(c) < 32 for c in p) or "*" in p:
        raise ValueError("Ordner ungültig")
    p = p.rstrip("/")
    if not p or "//" in p or "/../" in p + "/" or "/./" in p + "/":
        raise ValueError("Ordner ungültig")
    return {"path": p, "sub": f.get("sub", True) is not False}


def folder_ok(f, path):
    """Liegt das Foto im Ordner? Genau am Pfad, «/photos/2024» trifft nie «/photos/2024-alt»; ohne sub nur direkt darin."""
    pre = f["path"] + "/"
    return path.startswith(pre) and (f.get("sub", True) or "/" not in path[len(pre):])


def folder_library(path, srcs):
    """Library, unter deren Importpfad der Ordner liegt (Vorfilter libraryId), sonst None."""
    lib = source_of_path(path + "/", srcs)
    return None if lib == UPLOAD_SOURCE or lib.startswith("p:") else lib


def folder_missing(tree):
    """Ordner der Selektion ohne ein einziges Foto: umbenannt oder gelöscht, Abgleich stoppt (§8)."""
    out = []
    for path in sorted({n["folder"]["path"] for n, neg in rule_leaves(tree) if "folder" in n and not neg}):
        flt = base_filter()
        flt["originalPath"] = {"startsWith": path + "/"}
        found, cursor = False, None
        while not found:
            body = {"filter": flt, "size": 1000, "withExif": False}
            if cursor:
                body["cursor"] = cursor
            assets = api("POST", "/search/metadata", body).get("assets", {})
            found = any((a.get("originalPath") or "").startswith(path + "/") for a in assets.get("items", []))
            cursor = assets.get("nextCursor")
            if not cursor:
                break
        if not found:
            out.append(path)
    return out


def rule_refs(tree):
    """Verwendete Quellen, Tags, Alben und Personen-Gruppen eines Baums: {"source": {...}, "tag": {...}, ...}."""
    out = {"source": set(), "tag": set(), "album": set(), "pgroup": set()}
    for n, _ in rule_leaves(tree):
        k = leaf_kind(n)
        if k in out:
            out[k].add(n[k])
    return out


def rule_missing(tree, tags=None):
    """Was die Selektion nennt und es in Immich nicht mehr gibt (Abgleich stoppt dann, C1/C1a)."""
    refs, out = rule_refs(tree), []
    if refs["source"]:
        have = {x["id"] for x in source_list()}
        out += [f"Quelle fehlt: {i}" for i in sorted(refs["source"] - have)]
    if refs["tag"]:
        have = {x["id"] for x in (tags if tags is not None else tag_all())}
        out += [f"Tag fehlt: {i}" for i in sorted(refs["tag"] - have)]
    for a in sorted(refs["album"]):
        try:
            api("GET", f"/albums/{a}")  # Immich 3 kennt withoutAssets nicht mehr
        except ImmichError as e:
            if not is_not_found(e):
                raise
            out.append(f"Album fehlt: {a}")
    return out + pgroup_missing(tree)


def pgroup_missing(tree):
    """Personen-Gruppen der Selektion, die es nicht (mehr) gibt oder die noch keine Person haben (wie «Tag fehlt»)."""
    ids = rule_refs(tree)["pgroup"]
    if not ids:
        return []
    by = {g["id"]: g for g in all_pgroups()}
    out = [f"Gruppe ohne Person: {by[i]['label']}" for i in sorted(ids) if i in by and not pgroup_people(by[i]["rule"])]
    return (["Gruppe fehlt"] if ids - by.keys() else []) + out  # ID sagt dem Benutzer nichts


def pgroup_tree(g):
    """Formel einer Personen-Gruppe als Regel-Baum (Normalform, ohne «ohne»)."""
    def conv(n):
        return n if "person" in n else {"op": n["op"], "items": [conv(x) for x in n["items"]], "without": []}
    return conv(pgroup_norm(g["rule"]))


def expand_pgroups(tree, by=None):
    """Bausteine {"pgroup": id} durch die Formel der Gruppe ersetzen; fehlende Gruppe = leere ODER-Klammer (trifft nichts)."""
    if by is None:
        if not rule_refs(tree)["pgroup"]:
            return tree
        by = {g["id"]: g for g in all_pgroups()}
    if "pgroup" in tree:
        g = by.get(tree["pgroup"])
        return pgroup_tree(g) if g and pgroup_people(g["rule"]) else {"op": "or", "items": [], "without": []}
    if not is_group(tree):
        return tree
    return dict(tree, items=[expand_pgroups(x, by) for x in tree["items"]],
                without=[expand_pgroups(x, by) for x in tree.get("without", [])])


def formula_type(tree, stored, by=None):
    """Der Typ ergibt sich aus der Formel: verschiedene Personen ohne die im «ohne» (Gruppen zählen mit ihren Personen).
    Eine = Person, ab zwei = Personengruppe, Personen zusammen mit anderem = Kombination. Ohne zählbare Person bleibt stored."""
    kinds = {leaf_kind(n) for n, _ in rule_leaves(tree)}
    if not kinds & {"person", "pgroup"}:
        return stored
    if kinds - {"person", "pgroup"}:
        return "combo"
    n = len({x["person"] for x, neg in rule_leaves(expand_pgroups(tree, by)) if not neg and "person" in x})
    return "person_group" if n > 1 else "person" if n else stored


def typed_defs():
    """Definitionen mit dem Typ aus der Formel; Bestand wird nur beim Lesen umbenannt, die Datei bleibt."""
    defs = load_defs()
    by = {g["id"]: g for g in all_pgroups()} if any(rule_refs(rule_tree(d))["pgroup"] for d in defs) else {}
    return [dict(d, type=formula_type(rule_tree(d), d.get("type") or "person", by)) for d in defs]


def pgroup_dead_in(tree, known):
    """Namen der Gruppen (nicht im «ohne»), die wegen gelöschter Personen kein Foto mehr treffen."""
    ids = {n["pgroup"] for n, neg in rule_leaves(tree) if "pgroup" in n and not neg}
    out = []
    for g in all_pgroups() if ids else []:
        if g["id"] in ids:
            rule = pgroup_norm(g["rule"])
            gone = {i for i in pgroup_people(rule) if i not in known}
            if gone and pgroup_dead(rule, gone):
                out.append(g["label"])
    return sorted(out)


def clean_ym(p):
    """Jahre und Monate eines Zeitraum-Bausteins: ganze Zahlen, sortiert, ohne Doppelte."""
    def nums(v, lo, hi, what):
        if not isinstance(v, list) or len(v) > 200:
            raise ValueError(f"Zeitraum: {what} ungültig")
        out = set()
        for x in v:
            if isinstance(x, bool) or not isinstance(x, int) or not lo <= x <= hi:
                raise ValueError(f"Zeitraum: {what} {x!r} ungültig")
            out.add(x)
        return sorted(out)
    out = {"years": nums(p.get("years") or [], 1900, 2100, "Jahr"), "months": nums(p.get("months") or [], 1, 12, "Monat")}
    return {k: v for k, v in out.items() if v}


def period_ok(period, day):
    """Liegt der Tag (JJJJ-MM-TT, Lokalzeit) im Zeitraum?"""
    if not day:
        return False
    if "years" in period or "months" in period:
        return ((not period.get("years") or int(day[:4]) in period["years"])
                and (not period.get("months") or int(day[5:7]) in period["months"]))
    return period.get("from", "") <= day <= period.get("to", "9999")


def clean_rule(r):
    tree = clean_node(r)
    return tree if is_group(tree) else {"op": "and", "items": [tree], "without": []}


def simple_people(tree):
    """Nur Personen, keine Klammern: so speichern wie bisher (people/logic/exclude), dann rechnet alles andere wie gewohnt."""
    return all(not is_group(x) and "person" in x for x in tree["items"] + tree["without"])


def leaf_filter(n):
    """Immich-Filter eines Merkmal-Bausteins (Kamera, Bewertung, Favorit, Art), alle serverseitig in /search/metadata."""
    if "camera" in n:
        return {CAMERA_FIELDS[f]: {"eq": v} for f, v in n["camera"].items()}
    if "rating" in n:
        return {"rating": {"gte": n["rating"]}}
    if "favorite" in n:
        return {"isFavorite": {"eq": True}}
    f, v = KIND_FILTER[n["kind"]]
    return {f: {"eq": v}}


def taken_at(period):
    """takenAt vergleicht in UTC, die Fotos sind in Lokalzeit: einen Tag Puffer, genau wird über localDateTime gefiltert."""
    if "years" in period or "months" in period:  # Jahre: vom ersten bis zum letzten eingrenzen, Monate prüft period_ok
        ys = period.get("years")
        period = {"from": f"{ys[0]}-01-01", "to": f"{ys[-1]}-12-31"} if ys else {}
    t = {}
    if period.get("from"):
        t["gte"] = (date.fromisoformat(period["from"]) - timedelta(days=1)).isoformat() + "T00:00:00.000Z"
    if period.get("to"):
        t["lt"] = (date.fromisoformat(period["to"]) + timedelta(days=2)).isoformat() + "T00:00:00.000Z"
    return t


class RuleEval:
    """Rechnet einen Regel-Baum über Mengen aus: UND = Schnittmenge, ODER = Vereinigung, OHNE = Differenz.
    Bausteine einer Gruppe, die Immich in einem Filter kann, gehen als eine Suche (z.B. «Anna und Ben in Zürich»).
    known: bekannte Personen (None = nicht prüfen); unbekannte Personen finden nichts."""

    def __init__(self, known=None, archived=True):
        self.known, self.dates, self.searches, self.archived = known, {}, 0, archived

    def ok(self, pid):
        return self.known is None or pid in self.known

    def search(self, flt, period=None, src=None, fold=None):
        """src: Quelle, jedes Foto am Pfad nachgeprüft (Library-Filter allein reicht nicht, «Hochgeladen», p:-Quellen).
        fold: Ordner-Baustein, ebenso am Pfad nachgeprüft (Immich vergleicht originalPath nicht genau)."""
        srcs = source_list() if src else None
        ids, cursor = set(), None
        while True:
            body = {"filter": flt, "size": 1000, "withExif": False}
            if cursor:
                body["cursor"] = cursor
            r = api("POST", "/search/metadata", body)
            self.searches += 1
            assets = r.get("assets", {})
            for a in assets.get("items", []):
                day = (a.get("localDateTime") or "")[:10]
                if period and not period_ok(period, day):
                    continue
                if src and source_of_path(a.get("originalPath") or "", srcs) != src:
                    continue
                if fold and not folder_ok(fold, a.get("originalPath") or ""):
                    continue
                ids.add(a["id"])
                self.dates[a["id"]] = a.get("localDateTime") or ""
            cursor = assets.get("nextCursor")
            if not cursor:
                return ids

    def node(self, n):
        if "pgroup" in n:
            return self.node(expand_pgroups(n))
        return self.group(n if is_group(n) else {"op": "and", "items": [n], "without": []})

    def group(self, g):
        items, without = g["items"], g.get("without", [])
        leaves = [x for x in items if not is_group(x)]
        flt, period, src, fold, rest = base_filter(self.archived), None, None, None, []
        if g["op"] == "and":
            used = set()
            for x in leaves:
                kind = leaf_kind(x)
                if kind == "person":
                    if not self.ok(x["person"]):
                        return set()
                    flt.setdefault("personIds", {}).setdefault("all", []).append(x["person"])
                elif kind == "place" and not used & x["place"].keys():
                    used |= x["place"].keys()
                    flt.update({f: {"eq": v} for f, v in x["place"].items()})
                elif kind == "period" and period is None:
                    period = x["period"]
                    if taken_at(period):
                        flt["takenAt"] = taken_at(period)
                elif kind == "tag":
                    flt.setdefault("tagIds", {}).setdefault("all", []).append(x["tag"])
                elif kind == "album" and "albumIds" not in flt:
                    flt["albumIds"] = {"any": [x["album"]]}
                elif kind == "source" and src is None:
                    src = x["source"]
                    if not src.startswith("p:") and _src.get("fast", True):
                        flt["libraryId"] = {"eq": None if src == UPLOAD_SOURCE else src}
                elif kind in ("camera", "rating", "favorite", "kind") and not used & set(leaf_filter(x)):
                    used |= set(leaf_filter(x))
                    flt.update(leaf_filter(x))
                elif kind == "folder" and fold is None:
                    fold = x["folder"]
                    flt["originalPath"] = {"startsWith": fold["path"] + "/"}
                    lib = folder_library(fold["path"], source_list()) if _src.get("fast", True) else None
                    if lib and "libraryId" not in flt:
                        flt["libraryId"] = {"eq": lib}
                else:
                    rest.append(x)
            rest += [x for x in items if is_group(x)]
        else:
            ps = [x["person"] for x in leaves if "person" in x and self.ok(x["person"])]
            if ps:
                flt["personIds"] = {"any": ps}
            rest = [x for x in items if "person" not in x]
        merged = len(flt) > len(base_filter()) or period is not None or src is not None or fold is not None
        ex_people = [x["person"] for x in without if "person" in x]
        ex_rest = [x for x in without if "person" not in x]
        if merged and ex_people and (g["op"] == "and" or not rest):  # wie bisher: personIds.none im selben Filter
            known_ex = [p for p in ex_people if self.ok(p)]
            if known_ex:
                flt.setdefault("personIds", {})["none"] = known_ex
            ex_people = []
        parts = ([lambda: self.search(flt, period, src, fold)] if merged else []) + [lambda x=x: self.node(x) for x in rest]
        res = None
        for part in parts:
            if g["op"] == "and":
                res = part() if res is None else res & part()
                if not res:
                    return set()
            else:
                res = part() if res is None else res | part()
        res = res or set()
        for x in [{"person": p} for p in ex_people] + ex_rest:
            if not res:
                break
            res -= self.node(x)
        return res


def wanted_ids(d, known=None):
    return RuleEval(known).node(rule_tree(d))


_PV_CACHE = {}  # Formel -> (Zeit, Fotos nach Datum), damit «Weitere Fotos» nicht alles neu sucht


def preview(p):
    """Eine Seite der Fotos, die eine (noch ungespeicherte) Regel findet – für Titelbild und Anzahl im Formular."""
    if p.get("rule"):
        tree = clean_rule(p["rule"])
    else:
        tree = rule_tree({"people": [check_id(x) for x in p.get("people", []) if x], "logic": p.get("logic"),
                          "exclude": [check_id(x) for x in p.get("exclude", []) if x]})
        if not tree["items"]:
            raise ValueError("Mindestens eine Person wählen")
    miss = pgroup_missing(tree)
    if miss:
        raise ValueError(" · ".join(miss))
    key = json.dumps(expand_pgroups(tree), sort_keys=True)  # Gruppe geändert = neu suchen
    hit = _PV_CACHE.get(key)
    if not p.get("cursor") or not hit or time.time() - hit[0] > 120:
        ev = RuleEval()
        ids = ev.node(tree)
        hit = _PV_CACHE[key] = (time.time(), sorted(ids, key=lambda i: (ev.dates.get(i, ""), i), reverse=True))
        for k in sorted(_PV_CACHE, key=lambda k: _PV_CACHE[k][0])[:-20]:
            _PV_CACHE.pop(k, None)
    order = hit[1]
    try:
        off = max(0, int(p.get("cursor") or 0))
    except ValueError:
        off = 0
    return {"ids": order[off:off + 60], "next": str(off + 60) if off + 60 < len(order) else None, "count": len(order)}


# ------------------------------------------------- Album aus einer Suche (1.0.127, docs/konzept-album-creator.md)
# Einmalig: Fotos einer Suche in ein neues oder bestehendes Album, danach ist es ein normales Album.
# search_albums.json: {albumId: {"name", "rule", "archived", "exclude", "created", "runs": [{"id", "when", "who", "added", "after", "new"}]}}
SEARCH_LIMIT = 10000
search_lock = threading.Lock()
_SA_CACHE = {}  # (Formel, Archiv) -> (Zeit, Fotos nach Datum, Tag pro Foto)


def load_search_albums():
    with search_lock:
        return load_json_file(SEARCH_FILE)


def save_search_albums(data):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = SEARCH_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, SEARCH_FILE)


def search_hits(p, fresh=False):
    """Alle Treffer einer Suche, neueste zuerst, mit Tag (Lokalzeit) pro Foto. 120 s im Speicher, für Blättern und Ziel."""
    tree = clean_rule(p.get("rule") or {})
    miss = pgroup_missing(tree)
    if miss:
        raise ValueError(" · ".join(miss))
    archived = bool(p.get("archived"))
    key = json.dumps([expand_pgroups(tree), archived], sort_keys=True)
    hit = _SA_CACHE.get(key)
    if fresh or not hit or time.time() - hit[0] > 120:
        ev = RuleEval(archived=archived)
        ids = ev.node(tree)
        order = sorted(ids, key=lambda i: (ev.dates.get(i, ""), i), reverse=True)
        hit = _SA_CACHE[key] = (time.time(), order, {i: (ev.dates.get(i) or "")[:10] for i in order})
        for k in sorted(_SA_CACHE, key=lambda k: _SA_CACHE[k][0])[:-10]:
            _SA_CACHE.pop(k, None)
    return tree, archived, hit[1], hit[2]


def clean_exclude(v):
    if not isinstance(v, list):
        return set()
    return {check_id(x) for x in v if isinstance(x, str) and x}


def exact_smart(album_id):
    """Smart-Album im Modus «Exakt»: Der nächste Abgleich entfernte die Fotos aus der Suche wieder."""
    return next((d for d in load_defs() if d.get("albumId") == album_id and d.get("mode", "exact") == "exact"), None)


def search_album_recent(limit=8):
    """Zuletzt erstellte bzw. ergänzte Alben aus einer Suche (AC6), mit Regel für «Suche bearbeiten». Ohne Tags, ohne gelöschte."""
    data = load_search_albums()
    recs = sorted(((a, r) for a, r in data.items() if not r.get("tag") and not a.startswith("tag:") and r.get("runs")),
                  key=lambda x: x[1]["runs"][-1].get("when") or "", reverse=True)
    if not recs:
        return {"albums": []}
    have = {a["id"]: a for a in albums_shown()}
    out = []
    for aid, r in recs:
        a = have.get(aid)
        if not a:
            continue
        out.append({"albumId": aid, "name": a.get("albumName") or r.get("name") or "", "count": a.get("assetCount") or 0,
                    "thumb": a.get("albumThumbnailAssetId") or "", "when": r["runs"][-1].get("when") or "",
                    "created": bool(r.get("created")), "rule": r.get("rule") or {}, "archived": bool(r.get("archived")),
                    "exclude": r.get("exclude") or [], "exact": bool(exact_smart(aid))})
        if len(out) >= limit:
            break
    return {"albums": out}


def search_album_preview(p):
    """Eine Seite Treffer (200, nach Tag gruppierbar) und die Anzahl; mit target: welche Fotos schon im Album sind."""
    _, _, order, days = search_hits(p, fresh=not p.get("cursor"))
    try:
        off = max(0, int(p.get("cursor") or 0))
    except ValueError:
        off = 0
    page = order[off:off + 200]
    out = {"ids": page, "days": {i: days[i] for i in page}, "count": len(order),
           "next": str(off + 200) if off + 200 < len(order) else None}
    if not p.get("cursor") and p.get("exclude"):  # «Suche bearbeiten»: früher abgewählte, die noch Treffer sind
        out["exIn"] = sorted(clean_exclude(p.get("exclude")) & set(order))
    target, tag = p.get("target"), p.get("tag")
    if target or tag:  # Ziel Album oder Tag (C2)
        have = tag_ids(check_id(tag)) if tag else album_ids(check_id(target))
        exclude = clean_exclude(p.get("exclude"))
        out["inTarget"] = [i for i in page if i in have]
        want = set(order) - exclude
        out["dup"] = len(want & have)
        out["new"] = len(want - have)
    return out


def search_album_run(p):
    """Fotos der Suche (ohne abgewählte) in ein neues oder bestehendes Album. Doppelte lässt Immich weg."""
    tree, archived, order, _ = search_hits(p, fresh=True)
    exclude = clean_exclude(p.get("exclude"))
    want = [i for i in order if i not in exclude]
    if not want:
        raise ValueError("Keine Fotos gewählt")
    if len(want) > SEARCH_LIMIT:
        raise ValueError(f"Höchstens {SEARCH_LIMIT:,} Fotos auf einmal – Suche eingrenzen".replace(",", "'"))
    changed = isinstance(p.get("count"), int) and p["count"] != len(order)
    if p.get("tag"):
        return search_tag_run(p, tree, archived, order, want, exclude, changed)
    new = p.get("new") if isinstance(p.get("new"), dict) else None
    if new:
        name = str(new.get("name") or "").strip()[:200]
        if not name:
            raise ValueError("Albumname fehlt")
        album = api("POST", "/albums", {"albumName": name, "description": str(new.get("description") or "").strip()[:2000]})
        aid, have = album["id"], set()
    else:
        aid = check_id(p.get("target") or "")
        if exact_smart(aid):
            raise ValueError("Smart-Album im Modus «Exakt»: Der nächste Abgleich nähme die Fotos wieder heraus")
        album = api("GET", f"/albums/{aid}")
        name, have = album.get("albumName", ""), album_ids(aid)
    add = [i for i in want if i not in have]
    for c in chunks(add):
        api("PUT", f"/albums/{aid}/assets", {"ids": c})
    warn = ""
    cover = new.get("cover") if new else ""
    if cover and cover in add:
        try:
            api("PATCH", f"/albums/{aid}", {"albumThumbnailAssetId": cover})
        except ImmichError as e:
            warn = f"Titelbild: {e}"[:300]
    run = {"id": uuid.uuid4().hex[:12], "when": datetime.now().astimezone().isoformat(timespec="seconds"), "who": actor(),
           "added": add, "after": len(have) + len(add), "new": bool(new)}
    with search_lock:
        data = load_json_file(SEARCH_FILE)
        rec = data.get(aid) or {"created": bool(new), "runs": []}
        rec.update(name=name, rule=tree, archived=archived, exclude=sorted(exclude))
        rec["runs"] = (rec.get("runs") or [])[-9:] + [run]
        data[aid] = rec
        save_search_albums(data)
    act(f"Album aus Suche: {name} " + (f"erstellt, {len(add)} Fotos" if new else f"– {len(add)} Fotos ergänzt"))
    return {"runId": run["id"], "albumId": aid, "name": name, "added": len(add), "duplicates": len(want) - len(add),
            "changed": changed, "count": len(order), "warning": warn}


def search_tag_run(p, tree, archived, order, want, exclude, changed):
    """Ziel «Tag»: Fotos der Suche taggen (einmalig; «Als Smart-Tag speichern» macht daraus eine Regel)."""
    if not TAGS_ON:
        raise ValueError("Tags sind ausgeschaltet")
    if not tag_rights()["write"]:
        raise TagDenied("Der API-Key darf Tags nicht ändern")
    t = tag_find(check_id(p["tag"]))
    have = tag_ids(t["id"])
    add = [i for i in want if i not in have]
    done = []
    for c in chunks(add, TAG_CHUNK):
        r = _tag_write("PUT", f"/tags/{t['id']}/assets", {"ids": c})
        done += [x.get("id") for x in r if x.get("success")] if isinstance(r, list) else c
    if SMART_TAGS_ON and done:
        mark_tag_removed(t["id"], done, False)  # von Hand gesetzt: nicht mehr gesperrt
    _recount(tag_all(), [t["id"]])
    key, name = "tag:" + t["id"], tag_value(t)
    run = {"id": uuid.uuid4().hex[:12], "when": datetime.now().astimezone().isoformat(timespec="seconds"), "who": actor(),
           "added": done, "after": len(have) + len(done), "new": False, "tag": t["id"]}
    with search_lock:
        data = load_json_file(SEARCH_FILE)
        rec = data.get(key) or {"created": False, "runs": []}
        rec.update(name=name, rule=tree, archived=archived, exclude=sorted(exclude), tag=True)
        rec["runs"] = (rec.get("runs") or [])[-9:] + [run]
        data[key] = rec
        save_search_albums(data)
    act(f"Tag aus Suche: «{name}» an {len(done)} Fotos gesetzt")
    return {"runId": run["id"], "tagId": t["id"], "name": name, "added": len(done), "duplicates": len(want) - len(done),
            "changed": changed, "count": len(order), "warning": ""}


def search_album_undo(p):
    """Nur der letzte Lauf eines Albums, nur solange es unverändert und nicht geteilt ist."""
    rid = str(p.get("runId") or "")
    with search_lock:
        data = load_json_file(SEARCH_FILE)
        aid = next((a for a, r in data.items() if (r.get("runs") or [{}])[-1].get("id") == rid), None)
        if not aid:
            raise ValueError("Nur der letzte Lauf eines Albums lässt sich rückgängig machen")
        rec, run = data[aid], data[aid]["runs"][-1]
        if run.get("tag"):  # Ziel Tag: gesetzte Tags wieder weg, ohne zu sperren
            for c in chunks(run["added"], TAG_CHUNK):
                _tag_write("DELETE", f"/tags/{run['tag']}/assets", {"ids": c})
            rec["runs"].pop()
            save_search_albums(data)
            _recount(tag_all(), [run["tag"]])
            act(f"Tag aus Suche: «{rec.get('name', '')}» rückgängig gemacht, {len(run['added'])} Fotos")
            return {"ok": True, "deleted": False, "removed": len(run["added"])}
        try:
            album = api("GET", f"/albums/{aid}")
        except ImmichError as e:
            if is_not_found(e):
                raise ValueError("Album gibt es in Immich nicht mehr") from e
            raise
        if any(u.get("role") != "owner" for u in album.get("albumUsers", [])) or any(
                ((x.get("album") or {}).get("id") or x.get("albumId")) == aid for x in api("GET", "/shared-links")):
            raise ValueError("Album ist schon geteilt – in Immich von Hand bereinigen")
        if album.get("assetCount", 0) != run["after"]:
            raise ValueError("Album wurde seither geändert – in Immich von Hand bereinigen")
        if run["new"]:
            api("DELETE", f"/albums/{aid}")
            data.pop(aid)
        else:
            for c in chunks(run["added"]):
                api("DELETE", f"/albums/{aid}/assets", {"ids": c})
            rec["runs"].pop()
        save_search_albums(data)
    act(f"Album aus Suche: {rec.get('name', '')} rückgängig gemacht"
        + ("" if run["new"] else f", {len(run['added'])} Fotos entfernt"))
    return {"ok": True, "deleted": run["new"], "removed": len(run["added"])}


SUGGEST_TYPES = ("country", "state", "city", "camera-make", "camera-model", "camera-lens-model")


def suggest(q):
    """Werte für Ort- und Kamera-Bausteine aus Immich (wie Immich sie speichert, darum wählen statt tippen).
    Kamera: Hersteller grenzt Modelle ein, Hersteller und Modell die Objektive (camera-lens-model ab Immich 3.4)."""
    typ = q.get("type", [""])[0]
    if typ not in SUGGEST_TYPES:
        raise ValueError("Vorschläge nur für " + ", ".join(SUGGEST_TYPES))
    params = {"type": typ, **{k: q[k][0] for k in ("country", "state", "make", "model") if q.get(k, [""])[0]}}
    vals = api("GET", "/search/suggestions?" + urllib.parse.urlencode(params)) or []
    return sorted({v for v in vals if isinstance(v, str) and v.strip()}, key=str.casefold)


def apply_cover(d, album, ids):
    """Gewähltes Titelbild setzen, falls es im Album ist und Immich ein anderes zeigt."""
    cover = d.get("cover")
    if not cover:
        return ""
    if cover not in ids:
        return "Titelbild ist nicht mehr im Album – unter «Bearbeiten» ein anderes wählen"
    if album.get("albumThumbnailAssetId") != cover:
        try:
            api("PATCH", f"/albums/{d['albumId']}", {"albumThumbnailAssetId": cover})
        except ImmichError as e:
            return f"Titelbild: {e}"[:300]
    return ""


def album_photos(album_ids, cursor=None):
    """Eine Seite Fotos aus einem oder mehreren Alben, jedes Foto einmal: IDs und Cursor für «Weitere Fotos»."""
    body = {"filter": {"albumIds": {"any": [check_id(a) for a in album_ids]}}, "size": 120, "withExif": False}
    if cursor:
        body["cursor"] = cursor
    assets = api("POST", "/search/metadata", body).get("assets", {})
    return {"ids": [a["id"] for a in assets.get("items", [])], "next": assets.get("nextCursor")}


def album_ids(album_id):
    return search_ids({"albumIds": {"any": [album_id]}})


def chunks(seq, n=500):
    seq = list(seq)
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


# ------------------------------------------------- Sperrliste für «Nur ergänzen» (1.0.138, docs/konzept-smart-album-typen.md §4)
# smart_tracked.json: {defId: {"albumId", "added": [Fotos, die passen und im Album waren], "blocked": {Foto: {"at", "why"}}}}
# Fehlt ein Foto aus «added» später im Immich-Album und passt es noch, hat es jemand von Hand entfernt: Es kommt auf
# «blocked» und wird nicht mehr ergänzt (C4a). Passt es nicht mehr, fällt es nur aus «added». Gilt nur für dasselbe
# Immich-Album (nach «Album neu anlegen» beginnt es leer). Smart-Tags (Version C) stehen unter «tag:<Regel>» mit dem Tag
# als albumId. Alte Einträge {Foto: Datum} gelten als «von Hand in Immich».
track_lock = threading.Lock()
BLOCK_WHY = {"manual": "Von Hand in Immich entfernt", "retag": "Tag geändert", "remove": "Tag entfernt",
             "deselect": "Bei der Suche abgewählt", "hand": "Von Hand gesperrt", "album": "Aus dem Album entfernt"}


def blk(v, why="manual"):
    """Eintrag der Sperrliste in der neuen Form {"at", "why"}."""
    return dict(v) if isinstance(v, dict) else {"at": v or now(), "why": why}


def load_tracked(def_id, album_id):
    with track_lock:
        rec = load_json_file(TRACK_FILE).get(def_id) or {}
    if rec.get("albumId") != album_id:
        return set(), {}
    return set(rec.get("added") or []), dict(rec.get("blocked") or {})


def save_tracked(def_id, album_id=None, added=(), blocked=None):
    """Ohne album_id: Eintrag löschen (Modus «Exakt», Definition gelöscht)."""
    with track_lock:
        data = load_json_file(TRACK_FILE)
        if album_id is None:
            if def_id not in data:
                return
            data.pop(def_id)
        else:
            data[def_id] = {"albumId": album_id, "added": sorted(added), "blocked": dict(sorted((blocked or {}).items()))}
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = TRACK_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, TRACK_FILE)


def blocked_list(def_id, cursor=None):
    """Gesperrte Fotos eines Smart-Albums, zuletzt gesperrte zuerst, für das Fotos-Panel."""
    d = get_def(def_id)
    if not d:
        raise ValueError("Definition nicht gefunden")
    _, blocked = load_tracked(def_id, d.get("albumId"))
    return blocked_page(blocked, cursor)


def blocked_page(blocked, cursor=None):
    """Eine Seite der Sperrliste, zuletzt gesperrte zuerst, mit Datum und Grund pro Foto."""
    b = {k: blk(v) for k, v in blocked.items()}
    order = sorted(b, key=lambda i: (b[i]["at"], i), reverse=True)
    try:
        off = max(0, int(cursor or 0))
    except ValueError:
        off = 0
    page = order[off:off + 120]
    return {"ids": page, "info": {i: {"at": b[i]["at"], "why": BLOCK_WHY.get(b[i]["why"], b[i]["why"])} for i in page},
            "next": str(off + 120) if off + 120 < len(order) else None, "count": len(order)}


def unblock(def_id, ids=None):
    """Sperrliste zurücksetzen (ohne ids: alles, auch «added»), danach abgleichen: Die Fotos kommen wieder ins Album."""
    d = get_def(def_id)
    if not d:
        raise ValueError("Definition nicht gefunden")
    with sync_lock:  # kein Abgleich dazwischen, der die alte Liste zurückschriebe
        added, blocked = load_tracked(def_id, d.get("albumId"))
        if ids is None:
            n = len(blocked)
            save_tracked(def_id, d.get("albumId"), (), {})
        else:
            ids = {x for x in ids if isinstance(x, str)}
            n = len(ids & set(blocked))
            save_tracked(def_id, d.get("albumId"), added, {k: v for k, v in blocked.items() if k not in ids})
        update_def(def_id, blockedCount=len(blocked) - n)
    act(f"Smart-Album '{d['name']}': Sperrliste " + ("zurückgesetzt" if ids is None else "geändert") + f", {n} Fotos wieder zugelassen")
    start_sync([def_id])
    return {"ok": True, "unblocked": n}


# ---------------------------------------------------------------- Definitionen
def load_defs():
    with defs_lock:
        if not os.path.exists(DEFS_FILE):
            return []
        with open(DEFS_FILE, encoding="utf-8") as f:
            return json.load(f)


def save_defs(defs):
    with defs_lock:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = DEFS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(defs, f, ensure_ascii=False, indent=2)
        os.replace(tmp, DEFS_FILE)


def get_def(def_id):
    return next((x for x in load_defs() if x["id"] == def_id), None)


def update_def(def_id, **fields):
    with defs_lock:
        defs = load_defs()
        for d in defs:
            if d["id"] == def_id:
                d.update(fields)
        save_defs(defs)


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def sync_people(d, tree, known):
    """Bricht ab, wenn eine Person der Regel fehlt: Die Suche fände dann nichts und «exakt» würde das Album leeren."""
    old = dict(zip(d.get("people", []), d.get("peopleNames", [])))
    gone = [i for i in dict.fromkeys(n["person"] for n, neg in rule_leaves(tree) if "person" in n and not neg) if i not in known]
    if gone:
        raise SyncStop("Person nicht mehr in Immich (gelöscht oder zusammengeführt): "
                       + ", ".join(old.get(i) or i for i in gone) + " – Regel bearbeiten")


def sync_dead(tree, known):
    dead = pgroup_dead_in(tree, known)
    if dead:
        raise SyncStop("Gruppe trifft kein Foto mehr (Person in Immich gelöscht): " + ", ".join(dead)
                       + " – Gruppe bearbeiten")


def sync_one(d, people=None):
    """people: RunPeople des Laufs, sonst holt der Abgleich die Personen selbst."""
    people = people or RunPeople()
    t0 = time.time()
    try:
        album = api("GET", f"/albums/{d['albumId']}")
    except ImmichError as e:
        if is_not_found(e):
            raise AlbumMissing("Album wurde in Immich gelöscht – «Album neu anlegen» oder Regel löschen") from e
        raise
    # Gelöschte oder zusammengeführte Personen: abbrechen (eingeschlossene) bzw. ignorieren (ausgeschlossene).
    tree = rule_tree(d)
    used = {n["person"] for n, _ in rule_leaves(expand_pgroups(tree)) if "person" in n}
    known = people.get(used)
    old_names = dict(zip(d.get("people", []), d.get("peopleNames", [])))
    old_names.update(zip(d.get("exclude", []), d.get("excludeNames", [])))

    def name(i):
        return known.get(i) or old_names.get(i) or i

    pos = list(dict.fromkeys(n["person"] for n, neg in rule_leaves(tree) if "person" in n and not neg))
    neg = list(dict.fromkeys(n["person"] for n, neg in rule_leaves(tree) if "person" in n and neg))
    sync_people(d, tree, known)
    gone_ex = [i for i in neg if i not in known and i not in pos]
    miss = rule_missing(tree)
    if miss:
        raise SyncStop(" · ".join(miss) + " – Regel bearbeiten")
    sync_dead(tree, known)
    fmiss = folder_missing(tree)
    if fmiss:
        raise SyncStop(" · ".join(f"Ordner nicht gefunden: {p}" for p in fmiss) + ". Umbenannt? Neuen Ordner wählen.")
    want = wanted_ids(d, known)  # ausgeschlossene, nicht mehr bekannte Personen finden nichts (= nichts abziehen)
    have = album_ids(d["albumId"])
    exact = d.get("mode", "exact") == "exact"
    if exact and not want and have:
        raise SyncStop(f"Suche ergab 0 Fotos, Album hat {len(have)} – zur Sicherheit nichts entfernt")
    blocked_now = []
    if exact:
        save_tracked(d["id"])  # Sperrliste gilt nur für «Nur ergänzen»
        blocked = {}
    else:
        added, blocked = load_tracked(d["id"], d["albumId"])
        gone_now = added - have
        if added and not have:
            raise SyncStop(f"Album ist leer, Smart Albums hatte {len(added)} Fotos darin – zur Sicherheit nichts "
                           "gesperrt und nichts ergänzt. Absicht? Dann im Detail «Sperrliste zurücksetzen».")
        stamp = now()
        blocked = {k: v for k, v in blocked.items() if k not in have}  # von Hand wieder hineingelegt: nicht mehr gesperrt
        gone_now &= want  # passt nicht mehr: nur aus «added», nicht sperren (C4a Fall 2)
        for i in gone_now:
            blocked.setdefault(i, {"at": stamp, "why": "manual"})
        blocked_now = sorted(gone_now)
    add = want - have - set(blocked)
    remove = (have - want) if exact else set()
    if remove and not people.new:  # Liste stammt vom Anfang des Laufs: vor dem Entfernen prüfen, ob noch alle Personen da sind
        lost = used & known.keys() - people.load().keys()
        sync_people(d, tree, people.known)
        sync_dead(tree, people.known)
        if lost:
            raise SyncStop("Während des Abgleichs wurde in Immich eine Person gelöscht oder zusammengeführt – "
                           "zur Sicherheit nichts entfernt, der nächste Abgleich prüft neu")
    for c in chunks(add):
        api("PUT", f"/albums/{d['albumId']}/assets", {"ids": c})
    for c in chunks(remove):
        api("DELETE", f"/albums/{d['albumId']}/assets", {"ids": c})
    if not exact:  # erst nach dem Ergänzen merken, damit ein Fehler oben nichts sperrt
        save_tracked(d["id"], d["albumId"], (want & have) | add, blocked)
    warn = [w for w in [
        ("Ausgeschlossene Person nicht mehr in Immich: " + ", ".join(name(i) for i in gone_ex)) if gone_ex else "",
        apply_cover(d, album, (have | add) - remove)] if w]
    res = {"lastSync": now(), "lastCount": len(want), "lastAdded": len(add), "lastRemoved": len(remove),
           "blockedCount": len(blocked), "lastBlocked": len(blocked_now),
           "lastError": "", "albumMissing": False,
           "lastWarning": " · ".join(warn),
           # Namen nachführen (in Immich umbenannte Personen)
           "peopleNames": [name(i) for i in d.get("people", [])],
           "excludeNames": [name(i) for i in d.get("exclude", [])]}
    log(f"Sync '{d['name']}': {len(want)} Fotos, +{len(add)} -{len(remove)}"
        + (f", {len(blocked_now)} gesperrt" if blocked_now else "") + f" ({time.time()-t0:.1f}s)")
    return res


def sync_def(def_id, people=None):
    running.add(def_id)
    try:
        with sync_lock:
            d = get_def(def_id)
            if not d:
                return
            try:
                res = sync_one(d, people)
                # Freigabe-Fehler (z.B. Slug vergeben) gehören nicht zum Abgleich: nicht überschreiben
                if (get_def(def_id) or {}).get("lastError", "").startswith("Freigabe:"):
                    res.pop("lastError", None)
                update_def(def_id, **res)
            except AlbumMissing as e:
                log(f"Sync '{d['name']}': {e}")
                with defs_lock:  # inzwischen neu angelegt: der alte Abgleich darf das neue Album nicht als gelöscht melden
                    if (get_def(def_id) or {}).get("albumId") == d["albumId"]:
                        update_def(def_id, albumMissing=True, lastError=str(e), lastSync=now())
            except SyncStop as e:
                log(f"Sync '{d['name']}' gestoppt: {e}")
                update_def(def_id, lastError=str(e), lastSync=now())
            except Exception as e:  # noqa: BLE001
                log(f"Sync '{d['name']}' FEHLER: {e}")
                update_def(def_id, lastError=str(e)[:300], lastSync=now())
    finally:
        running.discard(def_id)


def sync_ids():
    # Alben, die in Immich gelöscht wurden, nicht alle 30 min erneut versuchen
    return [d["id"] for d in load_defs() if d.get("enabled", True) and not d.get("albumMissing")]


def start_sync(def_ids):
    """Abgleich im Hintergrund; die Oberfläche sieht die Definitionen sofort als "läuft"."""
    def_ids = list(def_ids)
    running.update(def_ids)

    def run():
        people = RunPeople()
        for i in def_ids:
            sync_def(i, people)
    threading.Thread(target=run, daemon=True).start()


# ------------------------------------------------------------- Jobs (1.0.89): Takt, Laufprotokoll, ntfy
def job_sync():
    ids = sync_ids()
    running.update(ids)  # Oberfläche sieht alle sofort als «läuft»
    add = rem = 0
    errs, det, people = [], [], RunPeople()
    for i in ids:
        sync_def(i, people)
        d = get_def(i)
        if not d:
            continue
        if d.get("lastError"):
            errs.append(f"«{d['name']}»: {d['lastError']}")
            det.append(f"{d['name']}: Fehler")
        else:
            add, rem = add + (d.get("lastAdded") or 0), rem + (d.get("lastRemoved") or 0)
            det.append(f"{d['name']}: {d.get('lastCount') or 0} Fotos, {d.get('lastAdded') or 0} neu, {d.get('lastRemoved') or 0} entfernt")
    defs = load_defs()
    miss, paused = sum(1 for d in defs if d.get("albumMissing")), sum(1 for d in defs if d.get("enabled") is False)
    extra = (f", {paused} pausiert" if paused else "") + (f", {miss} ohne Album in Immich" if miss else "")
    return {"summary": f"{len(ids)} Smart-Alben abgeglichen: {add} Fotos neu, {rem} entfernt{extra}", "errors": errs, "details": det}


def job_gallery():
    if not GALLERY.config()["albums"]:
        return {"summary": "Keine Alben für die Galerie gewählt, nichts zu tun"}
    GALLERY.sync()
    while GALLERY.state.get("running"):  # lief schon (z.B. nach dem Speichern): auf ihn warten
        time.sleep(1)
    st = GALLERY.status()
    return {"summary": f"{st.get('photos', 0)} Fotos in {len(st.get('albums') or [])} Alben", "errors": list(st.get("errors") or [])}


def job_previews():
    try:
        start_previews()
    except ValueError:
        pass  # läuft schon: auf ihn warten
    while _pv_job["running"]:
        time.sleep(1)
    return {"summary": f"{_pv_job['built']} Vorschaubilder erstellt", "errors": list(_pv_job["errors"])}


def jobs_audit(by, what):
    """Pausieren und Uhrzeit (jobs.py) ins Protokoll; by = Benutzer der Seite oder «Smart Albums» (Hub)."""
    set_actor(by)
    act("Jobs: " + what)


JOBS = jobmod.Jobs(DATA_DIR, SYNC_INTERVAL_MIN, log, NTFY_URL, NTFY_TOKEN, brand="Smart Albums", pause_api=True, audit=jobs_audit)
JOBS.add("sync", "Smart-Alben abgleichen", "Sucht pro Smart-Album die passenden Fotos in Immich und fügt neue hinzu. "
         "Bei «Exakt» wird entfernt, was nicht mehr passt; pausierte Alben bleiben, wie sie sind.", job_sync)
JOBS.add("gallery", "Öffentliche Galerie", "Liest die Fotos der gewählten Alben neu ein und pflegt ihre Immich-Links.", job_gallery)
JOBS.add("previews", "Linkvorschau-Bilder", "Erstellt fehlende Vorschaubilder für Links und Übersichten und ersetzt veraltete.", job_previews)
JOBS.add("activate", "Links freischalten", "Schaltet Links mit «Gültig ab» frei, sobald das Datum erreicht ist.", None, kind="fest", every=1)
if TRIGGER_ON:
    JOBS.add("creator", "Album Creator", "Legt aus der Ordnerstruktur der externen Bibliothek Alben an. Läuft im eigenen Container, "
             "Takt und Start unter Album Creator.", None, kind="extern")
CREATOR_ST = {}


def creator_counts(st):
    """Kennzahlen eines Laufs für das Jobs-Protokoll (Album Creator api 2), sonst leer."""
    if not isinstance(st, dict):
        return ""
    n = lambda k: f"{int(st.get(k) or 0):,}".replace(",", "'")
    return f" ({n('created')} Alben neu, {n('updated')} ergänzt, {n('assets')} Fotos hinzugefügt)"


def creator_watch():
    """Hintergrund: Stand des Album Creators abfragen, fertige Läufe ins Laufprotokoll, Ausfälle melden."""
    fails = 0
    while True:
        s = trigger_status()
        if s.get("error"):
            fails += 1
            if fails == 3:
                JOBS.mark("creator", [f"Album Creator nicht erreichbar: {s['error']}"])
        else:
            if fails >= 3:
                last = JOBS.state["creator"]["last"]
                JOBS.mark("creator", (last or {}).get("errors") or [])
            fails = 0
            sch = s.get("schedule") or {}
            CREATOR_ST.update(every=sch.get("minutes"), next=sch.get("next"), running=bool(s.get("running")))
            fin = s.get("finished")
            if fin and not s.get("running") and fin != JOBS.cfg["seen"].get("creator"):
                ok = s.get("result") == "ok"
                JOBS.record("creator", s.get("started"), fin, ok,
                            f"{'Bibliothek einlesen, dann Alben' if s.get('mode') == 'full' else 'Alben nachführen'}: "
                            f"{'erfolgreich' if ok else s.get('result') or 'unbekannt'}" + creator_counts(s.get("stats")),
                            [] if ok else [f"Lauf endete mit «{s.get('result') or '?'}»"] + (s.get("log") or [])[-3:],
                            s.get("log") or [], "zeitplan" if s.get("trigger") == "zeitplan" else "von Hand")
                with JOBS.lock:
                    JOBS.cfg["seen"]["creator"] = fin
                    JOBS._save()
                if ok and "smarttags" in JOBS.jobs and not JOBS.paused("smarttags"):  # neue Fotos: Smart-Tags nachziehen (C3)
                    try:
                        JOBS.run_now("smarttags", "Album Creator")
                    except jobmod.JobPaused:  # pausierter Job läuft nie
                        pass
        time.sleep(JOBS_POLL_SEC)


def jobs_state():
    return JOBS.status({"creator": {**CREATOR_ST, "actions": ["run"]}})


def jobs_internal():
    """Vertrag GET /api/internal/jobs (Jobs-Hub, api 1): nur Zustand aus dem Speicher, ruft Immich nicht auf."""
    zq = ZIPS.queue()  # ZIP-Bau nur als Warteschlange, wenn etwas wartet oder läuft
    zq = dict(zq, items=zq["items"] + up_queue())  # dazu: Upload übernehmen
    return JOBS.api("smart", VERSION, "app", {"creator": {**CREATOR_ST, "actions": ["run"]}},
                    queue=zq if zq["items"] or zq.get("recent") else None)


# ------------------------------------------------------------- Freigaben
def apply_users(album_id, wanted):
    """wanted: {userId: role}. Gleicht die Album-Benutzer ab."""
    album = api("GET", f"/albums/{album_id}")
    # in Immich gelöschte Benutzer überspringen (sonst schlägt das Hinzufügen fehl)
    exists = {u["id"] for u in api("GET", "/users")}
    for uid in [u for u in wanted if u not in exists]:
        log(f"Benutzer {uid} gibt es in Immich nicht mehr – übersprungen")
    wanted = {uid: role for uid, role in wanted.items() if uid in exists}
    # albumUsers enthält in v3 auch den Besitzer (role "owner") – nie anfassen
    current = {u["user"]["id"]: u["role"] for u in album.get("albumUsers", []) if u["role"] != "owner"}
    owners = {u["user"]["id"] for u in album.get("albumUsers", []) if u["role"] == "owner"}
    wanted = {uid: role for uid, role in wanted.items() if uid not in owners}
    new = [{"userId": uid, "role": role} for uid, role in wanted.items() if uid not in current]
    if new:
        api("PUT", f"/albums/{album_id}/users", {"albumUsers": new})
    for uid, role in wanted.items():
        if uid in current and current[uid] != role:
            api("PUT", f"/albums/{album_id}/user/{uid}", {"role": role})
    for uid in current:
        if uid not in wanted:
            api("DELETE", f"/albums/{album_id}/user/{uid}")


def apply_link(d, link):
    """link: None (keine) oder {allowDownload, showMetadata, password, expiresAt, slug}."""
    old = d.get("shareLink") or {}
    if not link:
        if old.get("id"):
            try:
                api("DELETE", f"/shared-links/{old['id']}")
            except ImmichError as e:
                log(f"Link löschen: {e}")
        return None
    body = {"allowDownload": bool(link.get("allowDownload", True)),
            "showMetadata": bool(link.get("showMetadata", True)),
            "allowUpload": False,
            "description": d["name"]}
    # Immich setzt beim Ändern den Slug zurück, wenn er fehlt – darum immer mitschicken
    slug = link.get("slug") or old.get("slug") or ""
    if slug:
        body["slug"] = slug
    if link.get("expiresAt"):
        body["expiresAt"] = day_end_utc(link["expiresAt"])
    elif old.get("id"):
        body["expiresAt"] = None
    if link.get("password"):
        body["password"] = link["password"]
    elif link.get("removePassword") and old.get("id"):
        body["password"] = None
    r = None
    if old.get("id"):
        try:
            r = api("PATCH", f"/shared-links/{old['id']}", body)
        except ImmichError as e:
            if not is_not_found(e):
                raise
            # Link wurde in Immich von Hand gelöscht -> neu anlegen, aber nie still ohne Passwort
            if old.get("hasPassword") and not link.get("password") and not link.get("removePassword"):
                raise ValueError("Der Link wurde in Immich gelöscht und hatte ein Passwort – "
                                 "bitte Passwort neu eingeben oder «Passwort entfernen» wählen") from e
            log(f"Link für '{d['name']}' fehlte in Immich – wird neu angelegt")
    if r is None:
        post = {k: v for k, v in body.items() if v is not None}
        r = api("POST", "/shared-links", dict(post, type="ALBUM", albumId=d["albumId"]))
    return dict(link_ref(r, slug), allowDownload=body["allowDownload"], showMetadata=body["showMetadata"],
                expiresAt=link.get("expiresAt") or "", hasPassword=bool(r.get("password")))


def link_ref(r, slug=""):
    """Kurzangaben zu einem Immich-Link; mit Slug (Code einer Person) lautet er /s/<slug>."""
    slug = r.get("slug") or slug or ""
    return {"id": r["id"], "key": r["key"], "slug": slug,
            "url": f"{SHARE_URL}/s/{slug}" if slug else f"{SHARE_URL}/share/{r['key']}"}


def add_extra_links(d, slugs):
    """Weitere öffentliche Links (ältere Freigaben) – gleiche Einstellungen wie der Hauptlink."""
    main = d.get("shareLink") or {}
    have = {main.get("slug")} | {x.get("slug") for x in d.get("extraLinks", [])}
    errors = []
    for slug in slugs:
        if slug in have:
            continue
        body = {"type": "ALBUM", "albumId": d["albumId"], "slug": slug, "allowUpload": False,
                "allowDownload": bool(main.get("allowDownload", True)),
                "showMetadata": bool(main.get("showMetadata", True)), "description": d["name"]}
        if main.get("expiresAt"):
            body["expiresAt"] = day_end_utc(main["expiresAt"])
        try:
            d.setdefault("extraLinks", []).append(link_ref(api("POST", "/shared-links", body), slug))
            have.add(slug)
        except ImmichError as e:
            errors.append(f"Link {slug[:3]}…: {e}")
    return errors


# ------------------------------------------------------------- Aktionen
DEF_TYPES = ("person", "person_group", "object", "place", "period", "folder", "combo")  # Objekt (Smart Search) folgt später


def clean_formula(p, typ):
    """Formel aus dem Formular (rule = Baum, sonst alte Felder people/logic/exclude) prüfen und zum Typ passend speichern."""
    names = dict(zip(p.get("people") or [], p.get("peopleNames") or []))
    names.update(zip(p.get("exclude") or [], p.get("excludeNames") or []))
    if p.get("rule"):
        tree = clean_rule(p["rule"])
    else:
        people = [check_id(x) for x in p.get("people", []) if x]
        if not people:
            raise ValueError("Mindestens eine Person wählen")
        tree = rule_tree({"people": people, "logic": p.get("logic"),
                          "exclude": [check_id(x) for x in p.get("exclude", []) if x and x not in people]})
    leaves = list(rule_leaves(tree))
    if not {leaf_kind(n) for n, _ in leaves} <= TYPE_KINDS[typ]:
        raise ValueError(f"Die Selektion enthält Bausteine, die nicht zum Typ «{TYPE_LABEL[typ]}» passen – Typ «Kombination» wählen")
    pos = list(dict.fromkeys(n["person"] for n, neg in leaves if "person" in n and not neg))
    neg = [x for x in dict.fromkeys(n["person"] for n, neg in leaves if "person" in n and neg) if x not in pos]
    if typ == "person" and not pos and not any("pgroup" in n and not neg for n, neg in leaves):
        raise ValueError("Typ Person: mindestens eine Person (Gesicht aus Immich) wählen")
    if typ == "folder" and not any("folder" in n and not neg for n, neg in leaves):
        raise ValueError("Typ Ordner: einen Ordner wählen")
    miss = rule_missing(tree) if any(rule_refs(tree).values()) else []
    if miss:
        raise ValueError(" · ".join(miss))
    if typ == "person_group" and formula_type(tree, "") != "person_group":
        raise ValueError("Typ Personengruppe: mindestens zwei Personen wählen")
    simple = simple_people(tree)
    return {"people": pos, "peopleNames": [names.get(x, "") for x in pos],
            "logic": "OR" if simple and tree["op"] == "or" else "AND",
            "exclude": neg, "excludeNames": [names.get(x, "") for x in neg],
            "rule": None if simple else tree}


def clean_payload(p):
    name = (p.get("name") or "").strip()
    if not name:
        raise ValueError("Albumname fehlt")
    typ = p.get("type") if p.get("type") in DEF_TYPES else "person"
    if typ == "object":
        raise ValueError("Typ «Objekt» (Begriffe über Smart Search) kommt in einer späteren Version")
    formula = clean_formula(p, typ)
    return {
        "name": name,
        "type": formula_type(rule_tree(formula), typ),
        "description": (p.get("description") or "").strip(),
        **formula,
        "mode": "add" if p.get("mode") == "add" else "exact",
        "enabled": bool(p.get("enabled", True)),
        "users": {u["userId"]: ("editor" if u.get("role") == "editor" else "viewer")
                  for u in p.get("users", []) if u.get("userId")},
        "userNames": p.get("userNames", {}),
        "cover": check_id(p["cover"]) if p.get("cover") else "",
    }


def apply_shares(d, link):
    """Freigaben setzen; ein Fehler hier soll die Definition nicht verlieren, nur melden."""
    try:
        if d["users"]:
            apply_users(d["albumId"], d["users"])
        d["shareLink"] = apply_link(d, link)
    except (ImmichError, ValueError) as e:
        d["lastError"] = f"Freigabe: {e}"[:300]


def album_cycle(defs, def_id, tree):
    """Baustein Album (C1a): kein Smart-Album mit sich selbst, keine zwei, die sich (über Umwege) gegenseitig nennen."""
    by_album = {d["albumId"]: d for d in defs if d.get("albumId")}
    me = next((d for d in defs if d["id"] == def_id), None)
    if not tree:
        return
    if me and me.get("albumId") in rule_refs(tree)["album"]:
        raise ValueError("Ein Smart-Album kann nicht sich selbst als Baustein haben")
    rules = {d["id"]: d.get("rule") for d in defs}
    rules[def_id] = tree
    seen = set()

    def walk(i, path):
        for a in sorted(rule_refs(rules.get(i) or {"op": "and", "items": []})["album"]):
            o = by_album.get(a)
            if not o:
                continue
            if o["id"] == def_id:
                raise ValueError("Smart-Alben im Kreis: " + " → ".join(path + [o["name"]]))
            if o["id"] not in seen:
                seen.add(o["id"])
                walk(o["id"], path + [o["name"]])
    walk(def_id, [me["name"] if me else "Neues Album"])


def create_def(p):
    d = clean_payload(p)
    album = api("POST", "/albums", {"albumName": d["name"], "description": d["description"]})
    d.update(id=str(uuid.uuid4()), albumId=album["id"], created=now(), shareLink=None)
    apply_shares(d, p.get("link"))
    with defs_lock:
        defs = load_defs()
        defs.append(d)
        save_defs(defs)
    act(f"Neues Album '{d['name']}' ({d['albumId']})")
    start_sync([d["id"]])
    return d["id"]


def edit_def(def_id, p):
    new = clean_payload(p)
    with defs_lock:  # bis zum Speichern, damit kein Abgleich-Ergebnis die Änderung überschreibt
        defs = load_defs()
        d = next((x for x in defs if x["id"] == def_id), None)
        if not d:
            raise ValueError("Definition nicht gefunden")
        if d.get("albumMissing"):
            raise ValueError("Das Album fehlt in Immich – zuerst «Album neu anlegen»")
        album_cycle(defs, def_id, new.get("rule"))
        if new["name"] != d["name"] or new["description"] != d.get("description", ""):
            api("PATCH", f"/albums/{d['albumId']}", {"albumName": new["name"], "description": new["description"]})
        apply_users(d["albumId"], new["users"])
        d.update(new, edited=now())  # Entscheid 68: «Zuletzt» auf der Startseite
        if "link" in p:
            d["shareLink"] = apply_link(d, p.get("link"))
        save_defs(defs)
    act(f"Smart-Album '{d['name']}' bearbeitet")
    start_sync([def_id])


def recreate_def(def_id):
    """Album neu anlegen, nachdem es in Immich von Hand gelöscht wurde."""
    with defs_lock:
        defs = load_defs()
        d = next((x for x in defs if x["id"] == def_id), None)
        if not d:
            raise ValueError("Definition nicht gefunden")
        album = api("POST", "/albums", {"albumName": d["name"], "description": d.get("description", "")})
        old_link, extra = d.get("shareLink"), [x["slug"] for x in d.get("extraLinks", []) if x.get("slug")]
        d.update(albumId=album["id"], albumMissing=False, lastError="", lastWarning="", shareLink=None, extraLinks=[])
        link = None
        if old_link and old_link.get("hasPassword"):
            d["lastWarning"] = "Der öffentliche Link hatte ein Passwort – bitte unter «Bearbeiten» neu einrichten"
        elif old_link:
            link = {k: old_link.get(k) for k in ("allowDownload", "showMetadata", "expiresAt", "slug")}
        apply_shares(d, link)
        errors = add_extra_links(d, extra)
        if errors:
            d["lastError"] = " · ".join(filter(None, [d.get("lastError"), *errors]))[:300]
        save_defs(defs)
    act(f"Album '{d['name']}' neu angelegt ({d['albumId']})")
    start_sync([def_id])


def delete_def(def_id, delete_album):
    with defs_lock:
        defs = load_defs()
        d = next((x for x in defs if x["id"] == def_id), None)
        if not d:
            return
        if delete_album and not d.get("albumMissing"):
            try:
                api("DELETE", f"/albums/{d['albumId']}")  # löscht nur das Album, nicht die Fotos
            except ImmichError as e:
                if not is_not_found(e):
                    raise
        save_defs([x for x in defs if x["id"] != def_id])
    save_tracked(def_id)
    act(f"Definition '{d['name']}' entfernt (Album gelöscht: {delete_album})")


# ------------------------------------------------- übernommene Alben (pp_albums.json, nur noch gelesen)
def load_pp():
    with pp_lock:
        if not os.path.exists(PP_FILE):
            return {}
        with open(PP_FILE, encoding="utf-8") as f:
            return json.load(f)


def save_pp(recs):
    with pp_lock:
        tmp = PP_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(recs, f, ensure_ascii=False, indent=2)
        os.replace(tmp, PP_FILE)


def person_links(links=None, anon=None):
    """Album-Links, die einer Person gehören (<Code>-…), pro Album und Person ein Eintrag:
    {Album-ID: [{person, overview, url, slugs, dl, ids, fixed}]} – für die Karten unter Alben. url: der Immich-Link (bei älteren
    Codes der Hauptlink, sonst der kürzeste). dl: der Hauptlink erlaubt Download.
    Heissen zwei Personen gleich, steht der Code-Anfang dahinter.
    Direkt von Immich, nicht über album_links() (dessen Zwischenspeicher gehört den Übersichten). Ohne Immich leer.
    Seit 1.0.108 auch abgelaufene Links (gültige zuerst), pro Zeile valid/exp/from/meta/pw für die Schalter im Smart-Album-Panel;
    Links ohne Person landen in anon (falls übergeben): {Album-ID: [{person: "Allgemein", url, ids, fixed, …}]}."""
    try:
        links = api("GET", "/shared-links") if links is None else links
        codes, names = known_codes(), load_rcpt()
    except (ImmichError, OSError):
        return {}
    by, info, pend = {}, {}, load_valid()
    owner, lid, persons = link_owners(), {}, load_persons()
    for x in links:
        code = slug_code(x.get("slug") or "", codes) if x.get("slug") else ""
        album = (x.get("album") or {}).get("id") or x.get("albumId")
        if not album:
            continue
        i = link_state(x, pend)
        if code:
            by.setdefault(album, {}).setdefault(code, []).append(x["slug"])
            info[x["slug"]] = i
            lid[x["slug"]] = x["id"]
        elif anon is not None:
            slug = x.get("slug") or ""
            mine = owner.get(slug, "") if slug else ""
            anon.setdefault(album, []).append(dict(
                i, person="Allgemein", ids=[] if mine else [x["id"]], fixed=[mine] if mine else [],
                url=f"{SHARE_URL}/s/{urllib.parse.quote(slug)}" if slug else f"{SHARE_URL}/share/{x.get('key', '')}"))
    for rows in (anon or {}).values():
        rows.sort(key=lambda r: (not r["valid"], r["url"]))
    out = {}
    for album, per in by.items():
        rows = []
        for code, sl in per.items():
            main = {s for _, s in codes[code]["albums"]}
            sl.sort(key=lambda s: (not info[s]["valid"], s not in main, len(s), s))
            # ids: Links, die man hier löschen darf (Kübel im Smart-Album-Panel, 1.0.106); fixed: wer die übrigen verwaltet
            rows.append({"person": person_label(code, codes[code], names), "code": code, "slugs": sl,
                         "ids": [lid[s] for s in sl if s not in owner],
                         "fixed": sorted({owner[s] for s in sl if s in owner})})
        labels = [r["person"] for r in rows]
        for r in rows:
            code = r.pop("code")
            if labels.count(r["person"]) > 1:
                r["person"] += f" ({code[:4]}…)"
            r.update(info[r["slugs"][0]], url=f"{SHARE_URL}/s/{urllib.parse.quote(r['slugs'][0])}",
                     overview=ov_url(code, persons))
        out[album] = sorted(rows, key=lambda r: (not r["valid"], r["person"].lower()))
    return out


def link_state(x, pend):
    """Zustand eines Links fürs Smart-Album-Panel: gültig, Ablauf (lokales Datum), gültig ab, Download, Metadaten, Passwort.
    Gesperrt bis «Gültig ab» (Ablauf 2000-01-01 in Immich): noch nicht gültig, Ende aus link_valid.json."""
    e = pend.get(x["id"])
    if e:
        exp, frm, valid = exp_day(e.get("exp")) or "", e.get("from") or "", False
    else:
        t = parse_exp(x.get("expiresAt") or "")
        exp, frm = t.astimezone().date().isoformat() if t else "", ""
        valid = not (t and t < datetime.now(timezone.utc))
    return {"valid": valid, "exp": exp, "from": frm, "dl": bool(x.get("allowDownload")),
            "meta": x.get("showMetadata") is not False, "pw": bool(x.get("password"))}


def album_views(links):
    """Aufrufe pro Album, Summe aller seiner Links (Personen und allgemein): {Album-ID: {views, last}}."""
    v, out = load_views(), {}
    for x in links or []:
        album, e = (x.get("album") or {}).get("id") or x.get("albumId"), v.get(x["id"])
        if album and e:
            a = out.setdefault(album, {"views": 0, "last": ""})
            a["views"] += e.get("views", 0)
            a["last"] = max(a["last"], e.get("last", ""))
    return out


def links_view():
    """links_shown() für reine Anzeigen; ohne jeden Stand der Fehler «Immich nicht erreichbar» statt einer leeren Liste."""
    links = links_shown()
    if links is None:
        raise ImmichError("Immich nicht erreichbar")
    return links


def album_days(album_id, frm="", to=""):
    """Aufrufe eines Albums pro Tag (alle seine Links), neueste zuerst, optional von/bis; wer: Person bzw. «Allgemein» mit Anzahl."""
    album_id = check_id(album_id)
    frm, to = check_date(frm, "von"), check_date(to, "bis")
    if frm and to and frm > to:
        raise ValueError("«von» liegt nach «bis»")
    codes, names, v = known_codes(), load_rcpt(), load_views()
    views, last, since, days = 0, "", "", {}
    for x in links_view():
        if ((x.get("album") or {}).get("id") or x.get("albumId")) != album_id or x["id"] not in v:
            continue
        e = v[x["id"]]
        code = slug_code(x.get("slug") or "", codes) if x.get("slug") else ""
        who = person_label(code, codes[code], names) if code else "Allgemein"
        views, last = views + e.get("views", 0), max(last, e.get("last", ""))
        s = e.get("since", "") or (min(e["days"]) if e.get("days") else "")
        since = min(since, s) if since and s else since or s
        for d, n in (e.get("days") or {}).items():
            if (not frm or d >= frm) and (not to or d <= to):
                w = days.setdefault(d, {})
                w[who] = w.get(who, 0) + n
    rows = [{"date": d, "views": sum(w.values()), "who": sorted(w.items(), key=lambda p: (-p[1], p[0].lower()))}
            for d, w in sorted(days.items(), reverse=True)]
    return {"id": album_id, "views": views, "lastView": last, "since": since, "from": frm, "to": to,
            "days": rows, "total": sum(r["views"] for r in rows)}


def def_slugs(d):
    return {x.get("slug") for x in [d.get("shareLink") or {}, *d.get("extraLinks", [])] if x.get("slug")}


def created_slugs(defs=None, recs=None):
    """Alle Immich-Slugs, die Smart Albums angelegt hat."""
    out = set()
    for d in load_defs() if defs is None else defs:
        out |= def_slugs(d)
    for r in (load_pp() if recs is None else recs).values():
        out |= {x["slug"] for x in r.get("links", []) if x.get("slug")}
    return out


codes_lock = threading.Lock()


def link_index():
    """Codes älterer Freigaben ohne stillgelegte: {Code: {"albums": [(Titel, Immich-Slug)], "slugs": {Adress-Slug: Immich-Slug}}}
    aus link_codes.json; ohne Datei keine Codes."""
    with codes_lock:
        if not os.path.exists(CODES_FILE):
            return {}
        with open(CODES_FILE, encoding="utf-8") as f:
            data = json.load(f)
    retired = set(load_retired())
    return {t: {"albums": [tuple(a) for a in c.get("albums", [])], "slugs": dict(c.get("slugs", {}))}
            for t, c in data.items() if t not in retired}


def load_retired():
    if not os.path.exists(RETIRED_FILE):
        return []
    with open(RETIRED_FILE, encoding="utf-8") as f:
        return json.load(f)


def code_id(code):
    # die Oberfläche bekommt die Codes nicht zu sehen, nur diese Kennung
    return hashlib.sha1(code.encode()).hexdigest()[:12]


_links_cache = {"at": 0, "links": [], "objects": []}
_links_new = []  # (Zeit, "links"/"objects", Eintrag): eben angelegte Links, damit ein gleichzeitiges Neuladen sie nicht verliert
_links_lock = threading.Lock()


def link_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def link_live(x, pend, now):
    """Link gilt: nicht abgelaufen, oder bis «Gültig ab» gesperrt (Eintrag in link_valid.json)."""
    return bool((pend.get(x["id"]) or {}).get("from")) or not (x.get("expiresAt") and x["expiresAt"] < now)


def link_entry(x, album, pend, now):
    """Immich-Link als Eintrag für _links_cache: ("links" oder "objects", Eintrag), None wenn abgelaufen oder ohne Adresse.
    Gesperrt bis «Gültig ab»: mit "from", die Übersicht zeigt sie ausgegraut."""
    if not x.get("slug") or not link_live(x, pend, now):
        return None
    frm = (pend.get(x["id"]) or {}).get("from", "")
    if x.get("type") == "ALBUM" and album:
        return "links", {"slug": x["slug"], "name": album.get("albumName") or x.get("description") or x["slug"],
                         "id": x["id"], "albumId": album.get("id", ""), "dl": bool(x.get("allowDownload")), "from": frm,
                         "password": bool(x.get("password")), "thumb": album.get("albumThumbnailAssetId") or "", "count": album.get("assetCount") or 0,
                         "start": (album.get("startDate") or "")[:10], "end": (album.get("endDate") or "")[:10]}
    assets = [a for a in x.get("assets") or [] if not a.get("isTrashed")] if x.get("type") == "INDIVIDUAL" else []
    if not assets:
        return None
    first = assets[0]
    return "objects", {"slug": x["slug"], "id": x["id"], "from": frm, "name": x.get("description") or first.get("originalFileName") or x["slug"],
                       "password": bool(x.get("password")), "thumb": first["id"], "count": len(assets),
                       "ids": [a["id"] for a in assets], "videos": [a["id"] for a in assets if a.get("type") == "VIDEO"],
                       "type": first.get("type") or "IMAGE", "duration": first.get("duration") or "",
                       "date": (first.get("localDateTime") or first.get("fileCreatedAt") or "")[:10]}


def album_links(fresh=False, data=None, since=None):
    """Alle gültigen Album-Links in Immich als {slug, name, id, albumId, thumb, count, start, end}
    – kurz zwischengespeichert, damit der öffentliche Port Immich nicht bei jedem Aufruf abfragt.
    data: schon geladene (Alben, Links), dann ohne eigene Abfrage; since: Beginn dieser Abfrage."""
    if fresh or data or time.time() - _links_cache["at"] > 60:
        since, out = since or time.time(), {"links": [], "objects": []}
        # Anzahl und Zeitraum fehlen in /shared-links: aus dem Alben-Speicher. Die Links selbst sind immer frisch.
        if data:
            albums, shared = data
        else:
            shared = api("GET", "/shared-links")
            albums = albums_shown(shared)
        info, pend, now = {a["id"]: a for a in albums}, load_valid(), link_now()
        for x in shared:
            album = x.get("album") or {}
            fresh_name = {k: album[k] for k in ("albumName", "albumThumbnailAssetId") if album.get(k)}
            e = link_entry(x, {**album, **info.get(album.get("id"), {}), **fresh_name}, pend, now)
            if e:
                out[e[0]].append(e[1])
        with _links_lock:
            have = {x["id"] for x in shared}
            for t, kind, e in _links_new:  # während dieser Abfrage angelegt
                if t >= since and e["id"] not in have:
                    out[kind].append(e)
            _links_new[:] = [n for n in _links_new if n[0] > time.time() - 600]
            _links_cache.update(at=time.time(), **out)
    return _links_cache["links"]


def remember_link(x, album=None):
    """Eben angelegten Link in den Zwischenspeicher nachtragen, statt alle Alben und Links neu zu laden."""
    e = link_entry(x, album or {}, load_valid(), link_now())
    if e:
        with _links_lock:
            _links_new.append((time.time(), *e))
            if all(y["id"] != e[1]["id"] for y in _links_cache[e[0]]):
                _links_cache[e[0]] = _links_cache[e[0]] + [e[1]]


def shared_now():
    """Alle Immich-Links mit Adresse als {slug, albumId, live}, frisch und mit einer einzigen Abfrage: Grundlage für neue Links.
    Abgelaufene gelten nicht als geteilt (live), ihre Adresse ist in Immich aber weiterhin belegt."""
    shared = api("GET", "/shared-links")
    pend, now = load_valid(), link_now()
    return [{"slug": x["slug"], "live": link_live(x, pend, now),
             "albumId": ((x.get("album") or {}).get("id") or x.get("albumId") or "") if x.get("type") == "ALBUM" else ""}
            for x in shared if x.get("slug")]


def object_links(fresh=False):
    """Gültige Links für einzelne Dateien (INDIVIDUAL) mit Adresse, ohne Dateien im Papierkorb – mit album_links zwischengespeichert."""
    album_links(fresh)
    return _links_cache["objects"]


def code_objects(code):
    """Einzelne Dateien einer Person für ihre Übersicht: Objekt-Links mit Adresse <Code>-…, nach Titel."""
    codes = known_codes()
    return sorted((o for o in object_links() if slug_code(o["slug"], codes) == code), key=lambda o: o["name"].lower())


def code_albums(code):
    """Übersicht eines Codes: die Alben aus link_codes.json und dazu jedes Immich-Album,
    dessen Link-Adresse mit <Code>- beginnt (so landen neu geteilte Alben bei derselben Person).
    Ergibt {"albums": [(Titel, Immich-Slug)], "slugs": {Adress-Slug: Immich-Slug}} oder None."""
    c = known_codes().get(code)
    if c is None:  # Kontakt, mit dem noch nichts geteilt ist: leere Übersicht
        return {"albums": [], "slugs": {}} if contact_spare(code) else None
    slugs, links = dict(c["slugs"]), album_links()
    have = {s for _, s in c["albums"]}
    album_of = {x["slug"]: x["albumId"] for x in links}
    pairs = list(c["albums"]) + [(x["name"], x["slug"]) for x in links
                                 if x["slug"].startswith(code + "-") and x["slug"] not in have]
    for _, sl in pairs[len(c["albums"]):]:
        slugs.setdefault(sl[len(code) + 1:], sl)
    # Jedes Immich-Album nur einmal zeigen, auch wenn es unter mehreren Links geteilt ist
    # (z.B. ältere Freigabe und zusätzlich vom Smart Album) – alle Links bleiben gültig
    albums, shown = [], set()
    for t, sl in pairs:
        aid = album_of.get(sl)
        if aid and aid in shown:
            continue
        shown.add(aid)
        albums.append((t, sl))
    albums.sort(key=lambda x: x[0].lower(), reverse=True)  # neueste (Datum vorne im Titel) zuoberst
    return {"albums": albums, "slugs": slugs}


def overview_groups(code):
    """Gruppen, in denen der Kontakt hinter einem Code Mitglied ist, für seine Übersicht: [{"name", "url", "albums", "lock"}].
    Nur solche mit offener Übersicht, auf der etwas geteilt ist. Hat sie ein eigenes Passwort (lock), fehlen ihre Alben."""
    data, persons, codes = CONTACT_SMART.load(), load_persons(), known_codes()
    ref = CONTACT_SMART.owners(data).get(code) or (CONTACT_SMART.spare(code) or ("", ""))[1]
    mine = {code} | {c for c, r in CONTACT_SMART.owners(data).items() if ref and r == ref}
    smart = {g["id"] for g in data["groups"] if ref and ref in g["members"]}
    found = [g for c in sorted(mine) for g in groups_of(c, persons)]
    found += [c for c, r in CONTACT_SMART.owners(data).items() if r in smart]
    names, out = load_rcpt(), []
    for g in dict.fromkeys(found):
        rec = person_rec(g, persons)
        if g not in codes or g in mine or rec.get("off") or access_state(rec.get("ov") or {}) != "on":
            continue
        albums = code_albums(g)["albums"]
        if names.get(g) and (albums or code_objects(g)):
            out.append({"name": names[g], "url": ov_url(g, persons), "lock": bool(rec.get("pw")),
                        "albums": [] if rec.get("pw") else albums})
    return sorted(out, key=lambda g: g["name"].lower())


def overview_albums(albums, groups):
    """Eigene Alben und die der Gruppen, jedes Immich-Album einmal: [(Titel, Slug, [Gruppen])], Gruppen leer = direkt geteilt.
    Der eigene Link hat Vorrang, ausser er ist noch gesperrt bis «Gültig ab» und der Gruppe steht das Album schon offen."""
    meta, best = {x["slug"]: x for x in album_links()}, {}
    for t, sl, g in [(t, sl, None) for t, sl in albums] + [(t, sl, g) for g in groups for t, sl in g["albums"]]:
        m = meta.get(sl, {})
        key, wait = m.get("albumId") or "slug:" + sl, bool(m.get("from"))
        e = best.get(key)
        if not e or e["wait"] and not wait:
            best[key] = {"t": t, "slug": sl, "wait": wait, "from": [g] if g else []}
        elif e["from"] and g and wait == e["wait"] and g not in e["from"]:
            e["from"].append(g)
    return sorted(((e["t"], e["slug"], e["from"]) for e in best.values()), key=lambda x: x[0].lower(), reverse=True)


def overview_members(code):
    """Anzeigenamen der Mitglieder, wenn der Code einer Gruppe gehört, sonst []. Nur Namen, nie Codes, Links oder Angaben."""
    data, rec, names = CONTACT_SMART.load(), person_rec(code), load_rcpt()
    own = CONTACT_SMART.owners(data)
    ref = own.get(code) or (CONTACT_SMART.spare(code) or ("", ""))[1]
    g = next((x for x in data["groups"] if x["id"] == ref), None)
    if g and g.get("auto"):  # «Alle Kontakte»: Niemand soll dort das ganze Adressbuch lesen
        return []
    out = [CONTACT_SMART.name(c, data) for c in g["members"]] if g else []
    if rec.get("group"):  # Mitglieder aus «Personen», die noch kein Kontakt sind
        out += [names.get(c, "") for c in rec.get("members") or [] if not (g and own.get(c))]
    return sorted((n for n in out if n), key=str.lower)


def name_list(names, n=8):
    """Namen für einen Protokolleintrag: die ersten n, Rest als «(+k)»."""
    names = sorted(dict.fromkeys(names), key=str.lower)
    return ", ".join(f"'{x}'" for x in names[:n]) + (f" … (+{len(names) - n})" if len(names) > n else "")


def load_json_file(path):
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_rcpt():
    if not os.path.exists(RCPT_FILE):
        return {}
    with open(RCPT_FILE, encoding="utf-8") as f:
        return json.load(f)


def save_rcpt(names):
    tmp = RCPT_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(names, f, ensure_ascii=False, indent=2)
    os.replace(tmp, RCPT_FILE)


def load_pics():
    if not os.path.exists(PIC_FILE):
        return {}
    with open(PIC_FILE, encoding="utf-8") as f:
        return json.load(f)


def save_pics(pics):
    tmp = PIC_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(pics, f, ensure_ascii=False, indent=2)
    os.replace(tmp, PIC_FILE)


def drop_pic(code):
    pics = load_pics()
    if pics.pop(code, None) is not None:
        save_pics(pics)


# ------------------------------------------------------------ Personen-Gruppen (1.0.158)
# Immich-Personen als Formel ({op, items}, nur Personen, ohne «ohne»), gepflegt hier, gelesen auch von den anderen Marken
# über GET /api/internal/person-groups (Bearer SMART_HUB_API_KEY). Pro Gruppe: {id, label, rule}.
PGROUP_FILE = os.path.join(DATA_DIR, "person_groups.json")
_pgroup_lock = threading.RLock()


class PgroupMissing(Exception):
    """Personen-Gruppe gibt es nicht (mehr): 404."""


def load_pgroups():
    data = load_json_file(PGROUP_FILE)
    return data.get("groups", []) if isinstance(data, dict) else []


def all_pgroups():
    """Personen-Gruppen und Gruppen aus Kontakten (1.0.237); deren Mitglieder stehen hier schon als Immich-Gesichter."""
    ct = CONTACT_SMART.face_groups()
    ids = {g["id"] for g in ct}  # übernommene Gruppe (1.0.238): gleiche ID, es gilt die aus Kontakten
    return [g for g in load_pgroups() if g["id"] not in ids] + ct


def save_pgroups(groups):
    tmp = PGROUP_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"groups": groups}, f, ensure_ascii=False, indent=2)
    os.replace(tmp, PGROUP_FILE)


def pgroup_pid(i):
    """Person-ID in Personen-Gruppen: Buchstaben, Ziffern und «-», 1–64 Zeichen (beim Speichern und beim Ausliefern)."""
    check_id(i)
    if len(i) > 64:
        raise ValueError("Person-ID zu lang (höchstens 64 Zeichen)")
    return i


def pgroup_pid_ok(i):
    try:
        pgroup_pid(i)
        return True
    except ValueError:
        return False


def clean_pgroup_rule(n, depth=1):
    """Formel einer Personen-Gruppe: Klammern mit UND/ODER und Personen, höchstens RULE_DEPTH Ebenen; die oberste darf leer sein."""
    if not isinstance(n, dict):
        raise ValueError("Formel ungültig")
    if "items" in n or "op" in n:
        if depth > RULE_DEPTH:
            raise ValueError(f"Höchstens {RULE_DEPTH} Ebenen (Klammern) in der Formel")
        if n.get("op") not in ("and", "or"):
            raise ValueError("Verknüpfung muss UND oder ODER sein")
        if n.get("without"):
            raise ValueError("Personen-Gruppen kennen kein «ohne»")
        items = n.get("items") or []
        if not isinstance(items, list) or len(items) > 500:
            raise ValueError("Formel ungültig")
        items = [clean_pgroup_rule(x, depth + 1) for x in items]
        if depth > 1 and not items:
            raise ValueError("Jede Klammer braucht mindestens eine Person")
        return {"op": n["op"], "items": items}
    if set(n) != {"person"}:
        raise ValueError("In Personen-Gruppen sind nur Personen erlaubt")
    return {"person": pgroup_pid(n["person"])}


def pgroup_norm(n, top=True):
    """Normalform für Auswertung und Schnittstelle: leere Klammern weg, Klammern mit nur einem Teil aufgelöst; die oberste bleibt eine Klammer."""
    if "person" in n:
        return n
    items = [pgroup_norm(x, False) for x in n["items"]]
    items = [x for x in items if "person" in x or x["items"]]
    items = [x["items"][0] if "items" in x and len(x["items"]) == 1 else x for x in items]
    if top and len(items) == 1 and "items" in items[0]:  # nur eine Klammer: sie ist die Formel
        return items[0]
    return {"op": n["op"], "items": items}


def pgroup_people(n):
    """Alle Personen der Formel, ohne Doppelte, in der Reihenfolge des ersten Auftretens."""
    if "person" in n:
        return [n["person"]]
    return list(dict.fromkeys(p for x in n["items"] for p in pgroup_people(x)))


def pgroup_match(rule):
    """"any"/"all" bei flacher Formel (nur Personen), sonst None: dann braucht es expression."""
    if all("person" in x for x in rule["items"]):
        return "any" if rule["op"] == "or" else "all"
    return None


def pgroup_expr(n):
    """Formel im Format der Schnittstelle: {"person": id} | {"all": [...]} | {"any": [...]}."""
    if "person" in n:
        return {"person": n["person"]}
    return {"all" if n["op"] == "and" else "any": [pgroup_expr(x) for x in n["items"]]}


def pgroup_dead(n, gone):
    """Trifft dieser Teil wegen gelöschter Personen kein Foto mehr? UND: ein Teil tot genügt, ODER: alle Teile tot."""
    if "person" in n:
        return n["person"] in gone
    if n["op"] == "and":
        return any(pgroup_dead(x, gone) for x in n["items"])
    return bool(n["items"]) and all(pgroup_dead(x, gone) for x in n["items"])


def pgroup_dead_brackets(n, gone):
    """Anzahl Klammern unter n, die nichts mehr treffen (die äusserste zählt, darin nicht weiter)."""
    return sum((1 if pgroup_dead(x, gone) else pgroup_dead_brackets(x, gone)) for x in n["items"] if "items" in x)


def pgroup_lost(rule, gone):
    """Hinweis an der Gruppe: {"kind": "group", "n": gelöschte Personen} wenn die ganze Formel nichts mehr trifft,
    {"kind": "brackets", "n": tote Klammern} wenn nur ein Teil, sonst None."""
    if not gone:
        return None
    if pgroup_dead(rule, gone):
        return {"kind": "group", "n": len(gone)}
    k = pgroup_dead_brackets(rule, gone)
    return {"kind": "brackets", "n": k} if k else None


def pgroup_view(g, names):
    """Eine Gruppe für Oberfläche und Schnittstelle; names = {id: Name} aus Immich oder None (nicht erreichbar)."""
    rule = pgroup_norm(g["rule"])
    ids = pgroup_people(rule)
    out = {"id": g["id"], "label": g["label"], "match": pgroup_match(rule), "person_ids": ids,
           "names": [(names or {}).get(i, "") for i in ids], "expression": pgroup_expr(rule)}
    if names is not None:  # ohne Immich ist unklar, ob jemand fehlt: kein Hinweis
        gone = [i for i in ids if i not in names]
        out["gone"] = gone
        out["warn"] = pgroup_lost(rule, set(gone))
        out["lost"] = out["warn"] is not None
    return out


def pgroup_names():
    """{id: Name} aller Immich-Personen (auch ausgeblendete) frisch, None wenn Immich nicht erreichbar ist."""
    try:
        return known_people()
    except (ImmichError, OSError):
        return None


def pgroups_sorted():
    return sorted(all_pgroups(), key=lambda g: g["label"].lower())


def smart_albums_internal(types=None):
    """Antwort für GET /api/internal/smart-albums?type=person,person_group. Ohne type alle; unbekannte Typen zählen nicht."""
    want = None if types is None else {x.strip() for x in types.split(",")} & set(DEF_TYPES)
    out = []
    for d in typed_defs():
        typ = d["type"]
        if want is not None and typ not in want:
            continue
        try:
            upd = int(datetime.strptime(d.get("lastSync") or "", "%Y-%m-%d %H:%M").timestamp())
        except ValueError:
            upd = None  # noch nie abgeglichen
        out.append({"id": d["id"], "name": d.get("name") or "", "type": typ, "album_id": d.get("albumId"), "count": d.get("lastCount"), "updated": upd})
    return {"items": sorted(out, key=lambda x: (x["name"].casefold(), x["id"]))}


def pgroup_uses():
    """{Gruppen-ID: Anzahl Regeln} über Smart-Alben, Smart-Tags und Album Creator (für die Rückfrage beim Löschen)."""
    trees = [rule_tree(d) for d in load_defs()] + [r["rule"] for r in load_tag_rules() if r.get("rule")]
    sa = load_search_albums()
    trees += [r["rule"] for r in (sa.values() if isinstance(sa, dict) else []) if isinstance(r, dict) and r.get("rule")]
    out = {}
    for t in trees:
        for i in rule_refs(t)["pgroup"]:
            out[i] = out.get(i, 0) + 1
    return out


def pgroups_admin():
    nm, uses, own = names_shown(), pgroup_uses(), {g["id"] for g in load_pgroups()}
    # contacts: Gruppe aus Kontakten, gepflegt unter «Kontakte», hier nur zur Auswahl in Formeln
    return {"groups": [dict(pgroup_view(g, nm), rule=g["rule"], uses=uses.get(g["id"], 0), contacts=g["id"] not in own)
                       for g in pgroups_sorted()],
            "names_ok": nm is not None}


def pgroups_internal():
    """Nur lesen; Namen frisch aus Immich, ohne Immich trotzdem die Gruppen mit leeren Namen (names_ok false)."""
    nm = pgroup_names()
    groups = [pgroup_view(g, nm) for g in pgroups_sorted()]
    # Entwurf ohne Person (erst Name vergeben) ist noch keine Gruppe; ungültige IDs (Datei von Hand geändert) gehen nie nach aussen
    groups = [g for g in groups if g["person_ids"] and all(pgroup_pid_ok(i) for i in g["person_ids"])]
    for g in groups:
        for k in ("lost", "gone", "warn"):
            g.pop(k, None)
    return {"version": 1, "names_ok": nm is not None, "groups": groups}


def clean_pgroup_label(v):
    if not isinstance(v, str) or not v.strip():
        raise ValueError("Name fehlt")
    v = " ".join(v.split())
    if len(v) > 120:
        raise ValueError("Name zu lang (höchstens 120 Zeichen)")
    return v


def pgroup_create(p):
    label = clean_pgroup_label(p.get("label"))
    rule = clean_pgroup_rule(p.get("rule") or {"op": "or", "items": []})
    with _pgroup_lock:
        groups = load_pgroups()
        g = {"id": "pg_" + secrets.token_hex(4), "label": label, "rule": rule}
        groups.append(g)
        save_pgroups(groups)
    protocol(f"Personen-Gruppe «{label}» angelegt")
    return {"id": g["id"]}


def pgroup_update(gid, p):
    with _pgroup_lock:
        groups = load_pgroups()
        g = next((x for x in groups if x["id"] == gid), None)
        if not g:
            raise PgroupMissing("Personen-Gruppe nicht gefunden")
        if "label" in p:
            g["label"] = clean_pgroup_label(p["label"])
        if "rule" in p:
            g["rule"] = clean_pgroup_rule(p["rule"])
        contact_pgroup(g, p)
        save_pgroups(groups)
    return {"ok": True}


def contact_pgroup(g, p):
    """Übernommene Gruppe (1.0.238) in der alten Ansicht geändert: gilt auch für die Gruppe aus Kontakten."""
    ct = next((x for x in CONTACT_SMART.groups() if x["id"] == g["id"]), None)
    if not ct:
        return
    b, of = {}, {CONTACT_SMART.get(c).get("face"): c for c in [x["id"] for x in CONTACT_SMART.people()]}
    if "label" in p:
        b["name"] = g["label"]
    if "rule" in p:
        def turn(n):
            if "person" not in n:
                return {"op": n["op"], "items": [turn(x) for x in n["items"]]}
            if n["person"] not in of:
                raise ValueError("Dieses Gesicht gehört noch zu keinem Kontakt. Zuerst unter «Kontakte» verknüpfen")
            return {"contact": of[n["person"]]}
        if any(not CONTACT_SMART.get(c).get("face") for c in contactsmart.rule_contacts(ct["rule"])):
            raise ValueError("Die Formel enthält Kontakte ohne Gesicht. Bitte unter «Kontakte» ändern")
        b["rule"] = turn(g["rule"])
        b["members"] = list(dict.fromkeys(ct["members"] + contactsmart.rule_contacts(b["rule"])))
    CONTACT_SMART.edit_group(g["id"], b)
    contact_mirror_group(g["id"])


def pgroup_delete(gid):
    with _pgroup_lock:
        groups = load_pgroups()
        g = next((x for x in groups if x["id"] == gid), None)
        if not g:
            raise PgroupMissing("Personen-Gruppe nicht gefunden")
        save_pgroups([x for x in groups if x["id"] != gid])
        if gid in {x["id"] for x in CONTACT_SMART.groups()}:
            contact_unlink_code(CONTACT_SMART.delete_group(gid).get("code"))
    protocol(f"Personen-Gruppe «{g['label']}» gelöscht")
    return {"ok": True}


# ------------------------------------------------------------ Personen (1.0.109)
PERSON_FILE = os.path.join(DATA_DIR, "persons.json")  # pro Code: Immich-Person, E-Mail, Telefon, Passwort, Geburtstag, Beziehungen, Smart-Album, deaktiviert
REL_KINDS = {"partner": "Partner/in", "kind": "Kind", "eltern": "Elternteil", "geschwister": "Geschwister", "verwandt": "Verwandt", "freund": "Freund/in"}
REL_BACK = {"kind": "eltern", "eltern": "kind"}  # Gegenrichtung; die übrigen gelten gleich in beide Richtungen
_person_lock = threading.RLock()


def load_persons():
    return load_json_file(PERSON_FILE)


def save_persons(p):
    tmp = PERSON_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(p, f, ensure_ascii=False, indent=2)
    os.replace(tmp, PERSON_FILE)


def person_rec(code, persons=None, pics=None):
    """Angaben einer Person. Vor 1.0.109 stand die Verknüpfung mit der Immich-Person nur im Bild: dann gilt die."""
    r = dict((load_persons() if persons is None else persons).get(code) or {})
    if "person" not in r:
        r["person"] = ((load_pics() if pics is None else pics).get(code) or {}).get("person", "")
    return r


def update_person(code, **fields):
    """Felder setzen; None entfernt das Feld."""
    with _person_lock:
        persons = load_persons()
        r = person_rec(code, persons)
        for k, v in fields.items():
            if v is None:
                r.pop(k, None)
            else:
                r[k] = v
        persons[code] = r
        save_persons(persons)
        return r


_follow = threading.local()


def follow_state():
    """Stand der zugeordneten Codes in «Personen» (Name, Angaben, Bild)."""
    persons, names, pics, codes = load_persons(), load_rcpt(), load_pics(), known_codes()
    return {c: {**person_rec(c, persons, pics), "name": names.get(c) or "", "pic": pics.get(c) or {}} if c in codes else None
            for c in CONTACT_SMART.owners()}


def contact_follow(fn):
    """Für Funktionen, die «Personen» ändern: danach Geändertes an Kontakt oder Gruppe übertragen. Geht das nicht (z. B. E-Mail
    vergeben), gilt wieder der Stand des Kontakts, und die Meldung sagt warum."""
    @functools.wraps(fn)
    def run(*a, **kw):
        if getattr(_follow, "on", False):
            return fn(*a, **kw)
        _follow.on, before, errs = True, follow_state(), []
        try:
            return fn(*a, **kw)
        finally:
            try:
                errs = follow_apply(before)
            finally:
                _follow.on = False
            if errs and not sys.exc_info()[0]:
                raise ValueError(errs[0])
    return run


def ov_addr(code, persons=None):
    """Adresse der Albumübersicht /s/<…>: der Code, nach «Neuer Link» die neue Adresse. Album-Links behalten den Code."""
    return (((load_persons() if persons is None else persons).get(code) or {}).get("ov") or {}).get("addr") or code


def ov_url(code, persons=None):
    return f"{OVERVIEW_URL}/s/{urllib.parse.quote(ov_addr(code, persons))}"


def ov_code(addr):
    """Code zu einer aufgerufenen Adresse: (Code, ersetzt). ersetzt = seit «Neuer Link» gilt eine andere Adresse."""
    if NEW_CODE.fullmatch(addr):
        for code, r in load_persons().items():
            if (r.get("ov") or {}).get("addr") == addr:
                return code, False
        # Vorgemerkte Adresse eines Kontakts, der seither einen anderen Code hat (Übernahme aus «Personen»): Der Link führt dorthin
        ref = CONTACT_SMART.spare(addr)
        code = contact_code((CONTACT_SMART.group(ref[1]) if ref[0] == "group" else CONTACT_SMART.get(ref[1])).get("code")) if ref else ""
        if code:
            return code, ov_addr(code) != code
    return addr, ov_addr(addr) != addr


def access_state(a):
    """Zugang einer Landingpage (off, until = letzter gültiger Tag): on, off oder exp (abgelaufen)."""
    return "off" if a.get("off") else "exp" if a.get("until") and a["until"] < local_today() else "on"


def access_fields(b, a):
    """Änderung an einer Landingpage {"do": "on"|"off"} oder {"until": JJJJ-MM-TT|""}. Antwort: neue Felder, None = weg."""
    if "until" in b:
        until = str(b["until"] or "")
        if until:
            last = (date.fromisoformat(local_today()) + timedelta(days=3650)).isoformat()
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", until):
                raise ValueError("until: JJJJ-MM-TT oder leer")
            date.fromisoformat(until)
            if not local_today() <= until <= last:
                raise ValueError("«bis» muss zwischen heute und 10 Jahren liegen")
        return {"until": until or None}
    if b.get("do") == "off":
        return {"off": True}
    if b.get("do") == "on":  # abgelaufen: wie bei den geteilten Links 30 Tage ab heute
        exp = access_state(dict(a, off=None)) == "exp"
        return {"off": None, **({"until": (date.fromisoformat(local_today()) + timedelta(days=30)).isoformat()} if exp else {})}
    raise ValueError("do: on, off oder new, sonst until")


def person_name(code):
    return load_rcpt().get(code) or code[:3] + "…"


# ------------------------------------------------------------ Vor- und Nachname, Gruppen (1.0.125)
# persons.json: first, last; Gruppen: group true, greet (Anrede), members [Codes]. Der Name in rcpt bleibt der Anzeigename.
GREET_DEFAULT = "Hallo zäme"
EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def full_name(first, last):
    return " ".join(x for x in (first or "", last or "") if x)


def groups_of(code, persons):
    """Codes der Gruppen, in denen die Person Mitglied ist."""
    return [c for c, r in persons.items() if r.get("group") and code in (r.get("members") or [])]


def name_split(name):
    """Vorschlag aus dem Anzeigenamen: erstes Wort = Vorname, Rest = Nachname. why ≠ "" = unsicher
    (group: «Familie», «Clique» …; one: ein Wort; many: drei und mehr Wörter; particle: «von», «de» …)."""
    w = str(name or "").split()
    why = ""
    if re.search(r"(?i)\b(familie|family|fam\.|clique|gruppe|team)", name or ""):
        why = "group"
    elif len(w) == 1:
        why = "one"
    elif len(w) >= 3:
        why = "many"
    elif any(x.lower() in ("von", "van", "vom", "de", "del", "der", "di", "du", "la", "le", "zu") for x in w):
        why = "particle"
    if why == "group":
        return {"first": "", "last": "", "group": True, "why": why}
    return {"first": w[0] if w else "", "last": " ".join(w[1:]), "group": False, "why": why}


def person_mail(code, persons=None, names=None):
    """Anrede und Empfänger einer Mail an diese Person (der Versand selbst kommt später).
    Person: «Hallo {Vorname}». Gruppe: je Mitglied eine Mail mit «Hallo {Vorname}»; ohne Mitglieder eine Mail mit der Anrede
    an die Adresse der Gruppe. Wer keine E-Mail hat, steht unter missing und wird übersprungen."""
    persons = load_persons() if persons is None else persons
    names = load_rcpt() if names is None else names
    r = persons.get(code) or {}

    def one(c, greet=None):
        x = persons.get(c) or {}
        return {"code": c, "name": names.get(c) or c[:3] + "…", "email": x.get("email") or "",
                "greet": greet or "Hallo " + (x.get("first") or names.get(c) or "").strip()}
    if r.get("group"):
        mem = [c for c in r.get("members") or [] if c in persons or c in names]
        rc = [one(c) for c in mem] if mem else [one(code, r.get("greet") or GREET_DEFAULT)]
        greet = r.get("greet") or GREET_DEFAULT
    else:
        rc = [one(code)]
        greet = rc[0]["greet"] if r.get("first") else ""
    return {"greet": greet, "to": [x for x in rc if x["email"]], "missing": [x for x in rc if not x["email"]]}


def check_person(code):
    if not isinstance(code, str) or code not in known_codes():
        raise ValueError("Unbekannte Person")
    return code


def code_links(code, links=None):
    """Alle Immich-Links einer Person (Alben und einzelne Dateien), auch abgelaufene."""
    codes = known_codes()
    links = api("GET", "/shared-links") if links is None else links
    return [x for x in links if x.get("slug") and slug_code(x["slug"], codes) == code]


def immich_person(pid):
    """Immich-Person: Name, Geburtsdatum, Anzahl Fotos (soweit Immich sie liefert)."""
    p = api("GET", f"/people/{check_id(pid)}") or {}
    try:
        n = (api("GET", f"/people/{check_id(pid)}/statistics") or {}).get("assets")
    except ImmichError:
        n = None
    return {"id": pid, "name": p.get("name") or "", "birth": (p.get("birthDate") or "")[:10], "count": n}


def person_detail(code):
    """Für P2: verknüpfte Immich-Person und Abgleich von Geburtstag und Profilbild."""
    check_person(code)
    r, pic = person_rec(code), load_pics().get(code) or {}
    out = {"code": code, "person": r.get("person", ""), "immich": None, "sync": {"birth": "app", "pic": "app", "name": "app"},
           "mail": person_mail(code)}
    if r.get("person"):
        try:
            ip = immich_person(r["person"])
        except (ImmichError, ValueError):
            ip = None
        out["immich"] = ip
        if ip:
            out["sync"]["birth"] = "same" if ip["birth"] == (r.get("birth") or "") else "diff"
            out["sync"]["pic"] = "same" if pic.get("person") == r["person"] else "diff"
            mine = {x.strip().casefold() for x in (load_rcpt().get(code) or "", r.get("first") or "", full_name(r.get("first"), r.get("last"))) if x.strip()}
            out["sync"]["name"] = "same" if ip["name"].strip().casefold() in mine else "diff"
    return out


def check_day(v, name):
    v = str(v or "").strip()
    if v:
        try:
            datetime.strptime(v, "%Y-%m-%d")
        except ValueError:
            raise ValueError(f"{name}: JJJJ-MM-TT") from None
    return v


@contact_follow
def person_set(code, b):
    """Angaben aus P2, jede für sich (speichert sofort): first, last, group, greet, name, email, phone, birth, pw."""
    check_person(code)
    if any(k in b for k in ("first", "last", "group", "greet")):
        person_names(code, b)
    if "name" in b:
        name_recipient(code, str(b.get("name") or ""))
    who, out = person_name(code), {"ok": True}
    for k, label, n in (("email", "E-Mail", 120), ("phone", "Telefon", 40)):
        if k in b:
            v = str(b.get(k) or "").strip()[:n]
            if k == "email" and v and not EMAIL_RE.fullmatch(v):
                raise ValueError("E-Mail ungültig")
            if (person_rec(code).get(k) or "") != v:
                update_person(code, **{k: v})
                act(f"{label} von '{who}' {'geändert' if v else 'entfernt'}", who)
    if "birth" in b:
        v = check_day(b.get("birth"), "Geburtstag")
        if v and v > local_today():
            raise ValueError("Der Geburtstag liegt in der Zukunft")
        if (person_rec(code).get("birth") or "") != v:
            update_person(code, birth=v)
            act(f"Geburtstag von '{who}' {'geändert' if v else 'entfernt'}", who)
    if "pw" in b:
        out.update(set_person_pw(code, str(b.get("pw") or "")))
    return out


def person_names(code, b):
    """Vorname, Nachname, Schalter Gruppe und Anrede. Vorname ist Pflicht, ausser bei Gruppen. Der Anzeigename folgt
    «Vorname Nachname», solange er leer ist oder dem bisherigen «Vorname Nachname» entspricht."""
    with _person_lock:
        persons, names = load_persons(), load_rcpt()
        r = person_rec(code, persons)
        was = bool(r.get("group"))
        grp = bool(b["group"]) if "group" in b else was
        if grp and not was:
            if r.get("person"):
                raise ValueError("Gruppen haben keine Immich-Person: zuerst die Verknüpfung lösen")
            if groups_of(code, persons):
                raise ValueError("Wer Mitglied einer Gruppe ist, kann keine Gruppe sein")
        if was and not grp and r.get("members"):
            raise ValueError("Zuerst alle Mitglieder entfernen")
        first = str((b["first"] if "first" in b else r.get("first")) or "").strip()[:40]
        last = str((b["last"] if "last" in b else r.get("last")) or "").strip()[:60]
        greet = str((b["greet"] if "greet" in b else r.get("greet")) or "").strip()[:80]
        if not grp and not first and ("first" in b or "group" in b):
            raise ValueError("Vorname fehlt")
        old_auto, cur = full_name(r.get("first"), r.get("last")), names.get(code) or ""
        r.update(first=first, last=last, group=grp, greet=greet if grp else "")
        for k in ("first", "last", "group", "greet"):
            if not r[k]:
                r.pop(k)
        persons[code] = r
        save_persons(persons)
    who = person_name(code)
    if grp != was:
        act(f"'{who}' {'ist jetzt eine Gruppe' if grp else 'ist keine Gruppe mehr'}", who)
    new_auto = full_name(first, last)
    if new_auto != old_auto:
        act(f"Vor-/Nachname von '{who}' geändert", who)
        if not grp and new_auto and (not cur or cur == old_auto) and "name" not in b:
            name_recipient(code, new_auto)
    if grp and "greet" in b:
        act(f"Anrede von '{who}' geändert", who)


@contact_follow
def person_members(code, members):
    """Mitglieder einer Gruppe ersetzen (Liste von Codes). Keine Gruppe in einer Gruppe, nicht sich selbst."""
    check_person(code)
    if not isinstance(members, list):
        raise ValueError("members: [Code]")
    codes = known_codes()
    with _person_lock:
        persons = load_persons()
        me = person_rec(code, persons)
        if not me.get("group"):
            raise ValueError("Nur Gruppen haben Mitglieder")
        out = []
        for c in members:
            if not isinstance(c, str) or c == code or c not in codes:
                raise ValueError("Unbekannte Person")
            if (persons.get(c) or {}).get("group"):
                raise ValueError("Eine Gruppe kann nicht Mitglied einer Gruppe sein")
            if c not in out:
                out.append(c)
        before = me.get("members") or []
        if out:
            me["members"] = out
        else:
            me.pop("members", None)
        persons[code] = me
        save_persons(persons)
    who = person_name(code)
    if out != before:
        act(f"Mitglieder von '{who}' geändert ({len(out)})", who)
    return {"members": out, "mail": person_mail(code)}


def names_plan():
    """Prüfliste: Vorschlag Vor-/Nachname für alle Personen ohne Vornamen, die keine Gruppe sind. Ändert nichts."""
    index, names, persons = known_codes(), load_rcpt(), load_persons()
    out = []
    for code, c in index.items():
        r = persons.get(code) or {}
        if r.get("first") or r.get("group"):
            continue
        label = person_label(code, c, names)
        out.append({"code": code, "name": label, **name_split(label)})
    out.sort(key=lambda x: (bool(x["why"]), x["name"].casefold()))
    return {"people": out}


@contact_follow
def names_apply(items):
    """Angehakte Einträge der Prüfliste speichern: [{code, first, last, group}]. Der Anzeigename bleibt."""
    if not isinstance(items, list):
        raise ValueError("people: [{code, first, last, group}]")
    done, fails = 0, []
    for x in items:
        code = (x or {}).get("code")
        try:
            check_person(code)
            person_names(code, {"first": str(x.get("first") or ""), "last": str(x.get("last") or ""), "group": bool(x.get("group")), "name": None})
            done += 1
        except ValueError as e:
            fails.append({"code": code, "name": person_name(code) if isinstance(code, str) else "", "msg": str(e)})
    return {"changed": done, "failed": fails}


def set_person_pw(code, pw):
    """Passwort der Person (zentral): gilt sofort für alle ihre Links in Immich und für ihre Übersicht. Leer = keins."""
    if len(pw) > 100:
        raise ValueError("Passwort zu lang")
    who = person_name(code)
    if (person_rec(code).get("pw") or "") == pw:
        return {"links": 0, "errors": []}
    update_person(code, pw=pw)
    n, errors = 0, []
    for x in code_links(code):
        try:
            # Immich setzt beim Ändern den Slug zurück, wenn er fehlt
            api("PATCH", f"/shared-links/{x['id']}", {"password": pw or None, "slug": x["slug"]})
            n += 1
        except ImmichError as e:
            if not is_not_found(e):
                errors.append(str(e)[:200])
    album_links(fresh=True)
    act(f"Passwort von '{who}' {'gesetzt' if pw else 'entfernt'} ({n} Links)", who)
    return {"links": n, "errors": errors}


@contact_follow
def person_link(code, pid):
    """Mit einer Immich-Person verknüpfen (pid) oder die Verknüpfung lösen (""). Das Profilbild bleibt;
    ohne Bild wird das Titelbild der Immich-Person zum Profilbild, ohne Geburtstag gilt der aus Immich."""
    check_person(code)
    who = person_name(code)
    if pid:
        pid = check_id(pid)
        if person_rec(code).get("group"):
            raise ValueError("Gruppen haben keine Immich-Person")
        if pid not in known_people():
            raise people_missing()
        r, ip = person_rec(code), immich_person(pid)
        upd = {"person": pid}
        if r.get("person") != pid:
            upd["sa"] = None  # das Smart-Album gehörte zur bisherigen Immich-Person
        if not r.get("birth") and ip["birth"]:
            upd["birth"] = ip["birth"]
        update_person(code, **upd)
        pics = load_pics()
        if code not in pics:
            pics[code] = {"person": pid}
            save_pics(pics)
        act(f"'{who}' mit Immich-Person '{ip['name'] or '?'}' verknüpft", who)
    else:
        update_person(code, person="", sa=None)
        act(f"Verknüpfung von '{who}' mit der Immich-Person gelöst", who)
    return person_detail(code)


@contact_follow
def person_sync(code, what, way):
    """Geburtstag, Profilbild oder Name mit der verknüpften Immich-Person abgleichen: push = an Immich, pull = aus Immich.
    Name: push gibt den Anzeigenamen an Immich; pull übernimmt den Immich-Namen als Anzeigenamen und teilt ihn in Vor-/Nachname."""
    check_person(code)
    if what not in ("birth", "pic", "name") or way not in ("push", "pull"):
        raise ValueError("what: birth|pic|name, dir: push|pull")
    r, who = person_rec(code), person_name(code)
    pid = r.get("person")
    if not pid:
        raise ValueError("Keine Immich-Person verknüpft")
    ip = immich_person(pid)
    if what == "name":
        if way == "push":
            api("PUT", f"/people/{check_id(pid)}", {"name": load_rcpt().get(code) or full_name(r.get("first"), r.get("last"))})
        else:
            n = ip["name"].strip()
            if not n:
                raise ValueError("Die Immich-Person hat keinen Namen")
            sp = name_split(n)
            person_names(code, {"first": sp["first"] or n, "last": sp["last"], "name": None})
            name_recipient(code, n)
        act(f"Name von '{person_name(code)}' {'an Immich übergeben' if way == 'push' else 'aus Immich übernommen'}", person_name(code))
    elif what == "birth":
        if way == "push":
            api("PUT", f"/people/{check_id(pid)}", {"birthDate": r.get("birth") or None})
        else:
            update_person(code, birth=ip["birth"])
        act(f"Geburtstag von '{who}' {'an Immich übergeben' if way == 'push' else 'aus Immich übernommen'}", who)
    else:
        pics = load_pics()
        if way == "push":
            asset = (pics.get(code) or {}).get("asset")
            if not asset:
                raise ValueError("Kein eigenes Foto gewählt")
            try:
                api("PUT", f"/people/{check_id(pid)}", {"featureFaceAssetId": check_id(asset)})
            except ImmichError as e:
                raise ValueError("Immich nimmt das Foto nicht als Titelbild – ist die Person darauf erkannt?") from e
        pics[code] = {"person": pid}
        save_pics(pics)
        act(f"Profilbild von '{who}' {'an Immich übergeben' if way == 'push' else 'aus Immich übernommen'}", who)
    return person_detail(code)


# ------------------------------------------------------------ Personen als CSV (1.0.114)
# Export und Import von Name, Geburtstag, Telefon und E-Mail. Schlüssel ist die ID (Code der Person); unbekannte
# oder leere IDs werden übergangen, neue Personen entstehen keine. Leere Zelle = Wert löschen. Fehlt eine Spalte, bleibt das Feld.
PERSON_CSV_COLS = [("code", "ID"), ("name", "Name"), ("first", "Vorname"), ("last", "Nachname"), ("group", "Gruppe"), ("greet", "Anrede"),
                   ("birth", "Geburtstag"), ("phone", "Telefon"), ("email", "E-Mail")]
PERSON_CSV_HEAD = {"id": "code", "code": "code", "name": "name", "geburtstag": "birth", "birthday": "birth",
                   "telefon": "phone", "phone": "phone", "email": "email", "e-mail": "email", "mail": "email",
                   "vorname": "first", "firstname": "first", "first": "first", "nachname": "last", "lastname": "last", "last": "last",
                   "gruppe": "group", "group": "group", "anrede": "greet", "greeting": "greet"}
CSV_YES, CSV_NO = {"ja", "yes", "x", "1", "true", "wahr"}, {"", "nein", "no", "0", "false", "falsch"}
PERSON_CSV_MAX = 2_000_000


def persons_csv():
    """Alle Personen (ohne gelöschte) nach Name: ID;Name;Vorname;Nachname;Gruppe;Anrede;Geburtstag;Telefon;E-Mail, UTF-8 mit BOM für Excel."""
    import csv
    names, persons, pics = load_rcpt(), load_persons(), load_pics()
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    w.writerow([label for _, label in PERSON_CSV_COLS])
    for code in sorted(known_codes(), key=lambda c: ((names.get(c) or "").casefold() or "￿", c)):
        r = person_rec(code, persons, pics)
        w.writerow([code, names.get(code) or "", r.get("first") or "", r.get("last") or "", "ja" if r.get("group") else "",
                    r.get("greet") or "", r.get("birth") or "", r.get("phone") or "", r.get("email") or ""])
    return ("﻿" + buf.getvalue()).encode("utf-8")


def csv_day(v):
    """Geburtstag aus der CSV: JJJJ-MM-TT oder TT.MM.JJJJ (auch T.M.JJJJ) → JJJJ-MM-TT; leer bleibt leer."""
    v = str(v or "").strip()
    if not v:
        return ""
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            d = datetime.strptime(v, fmt).date().isoformat()
        except ValueError:
            continue
        if d > local_today():
            raise ValueError("liegt in der Zukunft")
        return d
    raise ValueError("JJJJ-MM-TT oder TT.MM.JJJJ")


def persons_csv_plan(text):
    """Vorschau des Imports: pro Person die Änderungen alt → neu und ungültige Werte, übergangene Zeilen mit Grund.
    Ändert nichts. Ungültige Werte bleiben beim Übernehmen weg, die übrigen Änderungen der Zeile gelten."""
    import csv
    text = str(text or "")
    if len(text) > PERSON_CSV_MAX:
        raise ValueError("Datei zu gross")
    text = text.lstrip("﻿")
    first = text.split("\n", 1)[0]
    delim = ";" if ";" in first or "," not in first else ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    if not rows:
        raise ValueError("Die Datei ist leer")
    cols = {}
    for i, h in enumerate(rows[0]):
        k = PERSON_CSV_HEAD.get(re.sub(r"\s+", "", h.strip().lower()))
        if k and k not in cols:
            cols[k] = i
    if "code" not in cols:
        raise ValueError("Spalte «ID» fehlt in der ersten Zeile")
    names, persons, pics, codes = load_rcpt(), load_persons(), load_pics(), known_codes()
    labels = dict(PERSON_CSV_COLS)
    out = {"people": [], "skipped": [], "unchanged": 0, "rows": 0, "columns": [labels[k] for k, _ in PERSON_CSV_COLS if k in cols]}
    seen = {}
    for line, row in enumerate(rows[1:], start=2):
        if not any(c.strip() for c in row):
            continue
        out["rows"] += 1

        def cell(k, row=row):
            return row[cols[k]].strip() if k in cols and cols[k] < len(row) else ""
        code = cell("code")
        if not code:
            out["skipped"].append({"line": line, "id": "", "name": cell("name"), "reason": "ID fehlt"})
            continue
        if code not in codes:
            out["skipped"].append({"line": line, "id": code, "name": cell("name"), "reason": "Unbekannte ID"})
            continue
        if code in seen:
            out["skipped"].append({"line": line, "id": code, "name": cell("name"), "reason": f"ID doppelt, es gilt Zeile {seen[code]}"})
            continue
        seen[code] = line
        r = person_rec(code, persons, pics)
        old = {"name": names.get(code) or "", "birth": r.get("birth") or "", "phone": r.get("phone") or "", "email": r.get("email") or "",
               "first": r.get("first") or "", "last": r.get("last") or "", "group": "ja" if r.get("group") else "", "greet": r.get("greet") or ""}
        ch, err = [], []
        grp = old["group"]
        if "group" in cols and cell("group").lower() in CSV_YES | CSV_NO:
            grp = "ja" if cell("group").lower() in CSV_YES else ""
        for k in ("name", "first", "last", "group", "greet", "birth", "phone", "email"):
            if k not in cols:
                continue
            v = cell(k)
            try:
                if k == "group":
                    if v.lower() not in CSV_YES | CSV_NO:
                        raise ValueError("ja oder leer")
                    v = grp
                    if v and not old["group"] and (r.get("person") or groups_of(code, persons)):
                        raise ValueError("mit Immich-Person verknüpft oder Mitglied einer Gruppe")
                    if not v and old["group"] and r.get("members"):
                        raise ValueError("Gruppe hat noch Mitglieder")
                elif k == "first":
                    v = v[:40]
                    if not v and old["first"] and not grp:
                        raise ValueError("darf nicht leer sein")
                elif k == "last":
                    v = v[:60]
                elif k == "greet":
                    v = v[:80] if grp else old["greet"]
                elif k == "name":
                    v = v[:80]
                    if not v and NEW_CODE.fullmatch(code):
                        raise ValueError("darf nicht leer sein")
                elif k == "birth":
                    v = csv_day(v)
                elif k == "phone":
                    v = v[:40]
                else:
                    v = v[:120]
                    if v and not EMAIL_RE.fullmatch(v):
                        raise ValueError("ungültig")
            except ValueError as e:
                err.append({"field": k, "label": labels[k], "value": cell(k), "msg": str(e)})
                continue
            if v != old[k]:
                ch.append({"field": k, "label": labels[k], "old": old[k], "new": v})
        if ch or err:
            out["people"].append({"code": code, "line": line, "name": old["name"] or code[:3] + "…", "changes": ch, "errors": err,
                                  "immich": bool(r.get("person")) and any(c["field"] == "birth" for c in ch)})
        else:
            out["unchanged"] += 1
    out["changed"] = sum(1 for p in out["people"] if p["changes"])
    out["errors"] = sum(len(p["errors"]) for p in out["people"])
    return out


@contact_follow
def persons_csv_apply(text):
    """Import übernehmen: Vorschau neu rechnen und die gültigen Änderungen schreiben, ein Protokoll-Eintrag pro Person.
    Ein geänderter Geburtstag geht bei verknüpften Personen auch an Immich (wie «An Immich übergeben» im Personen-Panel)."""
    with _person_lock:
        plan = persons_csv_plan(text)
        done, immich_n, fails = 0, 0, []
        for p in plan["people"]:
            if not p["changes"]:
                continue
            code, new = p["code"], {c["field"]: c["new"] for c in p["changes"]}
            old_name = person_name(code)
            if "name" in new:
                names = load_rcpt()
                if new["name"]:
                    names[code] = new["name"]
                else:
                    names.pop(code, None)
                save_rcpt(names)
            upd = {k: new[k] for k in ("birth", "phone", "email") if k in new}
            upd.update({k: new[k] or None for k in ("first", "last", "greet") if k in new})
            if "group" in new:
                upd["group"] = True if new["group"] else None
            if upd:
                update_person(code, **upd)
            who = person_name(code)
            parts = [f"Name (vorher '{old_name}')" if c["field"] == "name" else f"{c['label']} {'geändert' if c['new'] else 'entfernt'}"
                     for c in p["changes"]]
            act(f"Angaben von '{who}' aus CSV übernommen: {', '.join(parts)}", who)
            done += 1
            if p["immich"]:
                try:
                    person_sync(code, "birth", "push")
                    immich_n += 1
                except (ImmichError, ValueError) as e:
                    fails.append({"code": code, "name": who, "msg": f"Geburtstag nicht an Immich übergeben: {e}"})
        return {"changed": done, "immich": immich_n, "failed": fails, "skipped": len(plan["skipped"]), "errors": plan["errors"]}


def person_deactivate(code):
    """Umkehrbar sperren: Ablauf aller Links der Person auf jetzt, das alte Ablaufdatum merkt sich die App.
    Links, die auf «Gültig ab» warten, bleiben gesperrt und warten nicht mehr. Die Übersicht zeigt «nicht mehr verfügbar»."""
    check_person(code)
    with _person_lock:
        if person_rec(code).get("off"):
            raise ValueError("Die Person ist schon deaktiviert")
        who, pend, now_ = person_name(code), load_valid(), datetime.now(timezone.utc)
        stamp, keep, errors = now_.strftime("%Y-%m-%dT%H:%M:%S.000Z"), [], []
        for x in code_links(code):
            e = {"id": x["id"], "exp": x.get("expiresAt"), "slug": x["slug"], "title": link_label(x),
                 "aid": (x.get("album") or {}).get("id") or x.get("albumId") or "", "dl": bool(x.get("allowDownload"))}
            if x["id"] in pend:
                e["pend"] = pend[x["id"]]
                drop_valid(x["id"])  # liegt schon auf VALID_LOCK, also gesperrt
            else:
                t = parse_exp(x.get("expiresAt") or "")
                if not (t and t < now_):
                    try:
                        api("PATCH", f"/shared-links/{x['id']}", {"expiresAt": stamp, "slug": x["slug"]})
                    except ImmichError as ex:
                        errors.append(str(ex)[:200])
                        continue
            keep.append(e)
            act(f"Link von '{e['title']}' gesperrt ('{who}' deaktiviert)", who)
        update_person(code, off={"since": local_today(), "links": keep})
    album_links(fresh=True)
    act(f"Person '{who}' deaktiviert ({len(keep)} Links gesperrt" + (f", {len(errors)} Fehler" if errors else "") + ")", who)
    return {"links": len(keep), "errors": errors}


def person_reactivate(code):
    """Alte Ablaufdaten zurück (auch «unbegrenzt»): gleiche Adressen, Einstellungen und Zugriffszahlen."""
    check_person(code)
    with _person_lock:
        off = person_rec(code).get("off")
        if not off:
            raise ValueError("Die Person ist nicht deaktiviert")
        who, n, errors = person_name(code), 0, []
        for e in off.get("links") or []:
            try:
                if e.get("pend"):
                    with _valid_lock:
                        v = load_valid()
                        v[e["id"]] = e["pend"]
                        save_valid(v)
                else:
                    api("PATCH", f"/shared-links/{e['id']}", {"expiresAt": e.get("exp"), "slug": e["slug"]})
                n += 1
                act(f"Link von '{e.get('title') or ''}' wieder freigegeben ('{who}' reaktiviert)", who)
            except ImmichError as ex:
                if not is_not_found(ex):  # inzwischen in Immich gelöscht: nichts zurückzusetzen
                    errors.append(str(ex)[:200])
        update_person(code, off=None)
    album_links(fresh=True)
    act(f"Person '{who}' reaktiviert ({n} Links freigegeben" + (f", {len(errors)} Fehler" if errors else "") + ")", who)
    return {"links": n, "errors": errors}


@contact_follow
def person_delete(code):
    """Endgültig: alle Links weg, Code gesperrt (retire_code), Angaben und Beziehungen weg. Alben und Immich-Person bleiben."""
    check_person(code)
    r = retire_code(code)
    with _person_lock:
        persons = load_persons()
        persons.pop(code, None)
        for p in persons.values():
            (p.get("rel") or {}).pop(code, None)
            if code in (p.get("members") or []):
                p["members"] = [c for c in p["members"] if c != code]
        save_persons(persons)
    return r


@contact_follow
def person_rel(code, rel):
    """Beziehungen {Code: Art} ersetzen, gilt in beide Richtungen (bei der anderen Person in Gegenrichtung)."""
    check_person(code)
    if not isinstance(rel, dict):
        raise ValueError("rel: {Code: Art}")
    codes = known_codes()
    for c, k in rel.items():
        if c == code or c not in codes:
            raise ValueError("Unbekannte Person")
        if k not in REL_KINDS:
            raise ValueError("Bitte für jede Beziehung eine Art wählen")
    with _person_lock:
        persons = load_persons()
        me = person_rec(code, persons)
        me["rel"] = dict(rel)
        persons[code] = me
        for c in set(codes) - {code}:
            o = persons.get(c)
            if c in rel:
                o = person_rec(c, persons)
                o.setdefault("rel", {})[code] = REL_BACK.get(rel[c], rel[c])
                persons[c] = o
            elif o and code in (o.get("rel") or {}):
                o["rel"].pop(code)
        save_persons(persons)
    who = person_name(code)
    act(f"Beziehungen von '{who}' geändert ({len(rel)})", who)
    return {"rel": rel}


@contact_follow
def person_sa(code, def_id):
    """Personen-Smart-Album verknüpfen (höchstens eins) oder lösen (""). Nur Typ Person mit der verknüpften Immich-Person."""
    check_person(code)
    r, who = person_rec(code), person_name(code)
    if def_id:
        d = get_def(def_id)
        if not d:
            raise ValueError("Smart-Album nicht gefunden")
        if not r.get("person"):
            raise ValueError("Zuerst eine Immich-Person verknüpfen")
        if def_id != r.get("sa") and (formula_type(rule_tree(d), "person") != "person" or r["person"] not in (d.get("people") or [])):
            raise ValueError("Nur Smart-Alben vom Typ Person mit dieser Immich-Person")
        update_person(code, sa=def_id)
        act(f"Smart-Album '{d['name']}' mit '{who}' verknüpft", who)
    else:
        update_person(code, sa=None)
        act(f"Smart-Album von '{who}' gelöst", who)
    return {"sa": def_id or ""}


OV_SECRET_FILE = os.path.join(DATA_DIR, "overview_secret")


def ov_secret():
    if not os.path.exists(OV_SECRET_FILE):
        with open(OV_SECRET_FILE, "w", encoding="utf-8") as f:
            f.write(secrets.token_hex(32))
    with open(OV_SECRET_FILE, encoding="utf-8") as f:
        return f.read().strip().encode()


def ov_cookie(code, pw):
    """Cookie-Name und -Wert für die Übersicht mit Passwort; ändert sich das Passwort, gilt der alte Wert nicht mehr."""
    return "ov" + code_id(code), hmac.new(ov_secret(), (code + "\0" + pw).encode(), hashlib.sha256).hexdigest()[:40]


OV_FORM = ('<p>Diese Seite ist mit einem Passwort geschützt.</p>{err}<form method="post">'
           '<p><input type="password" name="pw" autocomplete="current-password" required autofocus aria-label="Passwort" '
           'placeholder="Passwort" style="font:inherit;padding:8px;width:100%;box-sizing:border-box"></p>'
           '<p><button style="font:inherit;padding:8px 16px">Öffnen</button></p></form>')


def pic_url(pic):
    if pic.get("person"):
        return f"/api/people/{pic['person']}/thumb"
    return f"/api/assets/{pic['asset']}/thumb" if pic.get("asset") else ""


@contact_follow
def set_pic(code, person="", asset=""):
    """Profilbild einer Person: Titelbild einer Immich-Person (verknüpft sie auch, falls noch keine verknüpft ist)
    oder ein eigenes Foto; beides leer = Bild entfernen. Seit 1.0.109 löst ein Foto die Verknüpfung nicht mehr."""
    if code not in known_codes():
        raise ValueError("Unbekannte Person")
    pics = load_pics()
    if person:
        if check_id(person) not in known_people():
            raise people_missing()
        if not person_rec(code).get("person"):
            update_person(code, person=person)
        pics[code] = {"person": person}
    elif asset:
        pics[code] = {"asset": check_id(asset)}
    else:
        pics.pop(code, None)
    save_pics(pics)
    who = load_rcpt().get(code) or code[:3] + "…"
    act(f"Bild von '{who}' {'gesetzt' if person or asset else 'entfernt'}", load_rcpt().get(code) or "")
    return {"pic": pic_url(pics.get(code, {}))}


def known_codes():
    """Codes älterer Freigaben (link_codes.json) und in Smart Albums angelegte Personen: {Code: {"albums", "slugs"}}."""
    out, retired = link_index(), set(load_retired())
    for code in load_rcpt():
        if NEW_CODE.fullmatch(code) and code not in retired:
            out.setdefault(code, {"albums": [], "slugs": {}})
    return out


def retire_code(code):
    """Code stilllegen: alle Immich-Links <Code>-… löschen (die Alben bleiben), Code sperren – auch für
    spätere Exporte und erneute Übernahmen. Nicht rückgängig zu machen."""
    codes = known_codes()
    if code not in codes:
        raise ValueError("Unbekannte Person")
    # Codes dürfen «-» enthalten: Links eines längeren Codes mit gleichem Anfang nicht mitnehmen
    longer = [c for c in codes if len(c) > len(code) and c.startswith(code + "-")]

    def mine(slug):
        # Personen-Alben sind teils direkt unter dem Code geteilt (Slug ohne Album-Zusatz)
        return slug == code or (slug.startswith(code + "-") and not any(slug.startswith(c + "-") for c in longer))

    label = load_rcpt().get(code) or code[:3] + "…"
    shown = person_label(code, codes[code], load_rcpt())
    gone, errors = 0, []
    pname = shown if shown != code else code[:3] + "…"
    for x in api("GET", "/shared-links"):  # seit 1.0.109 auch abgelaufene und gesperrte (deaktivierte Person)
        if x.get("slug") and mine(x["slug"]):
            try:
                api("DELETE", f"/shared-links/{x['id']}")
                drop_valid(x["id"])
                gone += 1
                act(f"Link von '{link_label(x)}' gelöscht ('{pname}' gelöscht)", pname)
            except ImmichError as e:
                if not is_not_found(e):
                    errors.append(str(e))
    # Smart Albums und Übernahmen sollen die Links nicht wieder anlegen
    with defs_lock:
        defs = load_defs()
        for d in defs:
            if mine((d.get("shareLink") or {}).get("slug") or ""):
                d["shareLink"] = None
            d["extraLinks"] = [x for x in d.get("extraLinks", []) if not mine(x.get("slug") or "")]
        save_defs(defs)
    with pp_lock:
        recs = load_pp()
        for r in recs.values():
            r["links"] = [x for x in r.get("links", []) if not mine(x.get("slug") or "")]
        save_pp(recs)
    retired = [c for c in load_retired() if c != code] + [code]
    tmp = RETIRED_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(retired, f, indent=2)
    os.replace(tmp, RETIRED_FILE)
    # Name merken (1.0.101), damit die Personen-Liste zeigt, wer stillgelegt ist; nie den Code selbst
    rn = load_json_file(RETIRED_NAMES_FILE)
    rn[code] = shown if shown != code else code[:3] + "…"
    tmp = RETIRED_NAMES_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rn, f, ensure_ascii=False, indent=2)
    os.replace(tmp, RETIRED_NAMES_FILE)
    names = load_rcpt()
    if names.pop(code, None) is not None:
        save_rcpt(names)
    drop_pic(code)
    album_links(fresh=True)
    act(f"Person '{label}' gelöscht ({gone} Links gelöscht"
        + (f", {len(errors)} Fehler: {errors[0][:120]}" if errors else "") + ")", label)
    return {"links": gone, "errors": errors}


def trigger(method, path, body=None):
    """Immich Trigger (Folder Album Creator) aufrufen; Fehler als ValueError mit Klartext."""
    if not TRIGGER_URL or not TRIGGER_API_KEY:
        raise ValueError("Album Creator nicht eingerichtet (TRIGGER_URL / TRIGGER_API_KEY)")
    data = json.dumps(body).encode() if body is not None else (b"" if method == "POST" else None)
    req = urllib.request.Request(TRIGGER_URL + path, method=method, data=data,
                                 headers={"X-API-Key": TRIGGER_API_KEY, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read())
            msg = body.get("error") or body.get("status") or e.reason  # Trigger meldet Fehler unter "error" (z.B. 429 Sperre)
        except ValueError:
            msg = e.reason
        raise ValueError(f"Album Creator: {msg} ({e.code})") from e
    except (urllib.error.URLError, OSError) as e:
        raise ValueError(f"Album Creator nicht erreichbar: {e}") from e


def features():
    """Schalter für die Oberfläche (1.0.140): was ausgeschaltet ist, blendet sie aus."""
    return {"family": FAMILY_ON, "shares": SHARES_ON, "stats": [k for k in STATS_BRANDS if FAMILY_ON], "connect": bool(CONNECT_KEY),
            "events": bool(EVENTS_ADMIN_URL), "trigger": TRIGGER_ON, "sources": SOURCES_ON, "folders": folders_on(),
            "tags": TAGS_ON and tag_rights()["read"], "smartTags": SMART_TAGS_ON and tag_rights()["read"]}


def family_view():
    """GET /api/family: ohne FAMILY_ID keine anderen Dienste, auch wenn eine family.json gemountet ist."""
    return FAMILY.view() if FAMILY_ON else {"self": "smart", "services": [], "openMode": "same"}


def trigger_status():
    if not TRIGGER_ON:
        return {"configured": False}
    try:
        s = trigger("GET", "/status")
    except ValueError as e:  # Panel zeigt den Grund, statt dass die Box verschwindet
        return {"configured": True, "error": str(e)}
    keep = ("running", "mode", "phase", "started", "finished", "result", "trigger", "scanSecs", "stats", "events")
    # schedule fehlt bei einem Album Creator ohne /schedule (server.py vor 17.11.2026): Panel zeigt dann den Hinweis.
    # events/stats/runError ab Album Creator api 2 (29.11.2026); ältere liefern nur log, das Panel zeigt dann die Textzeilen.
    return {"configured": True, **{k: s.get(k) for k in keep}, "runError": s.get("error"), "api": s.get("api") or 1,
            "schedule": s.get("schedule"), "log": (s.get("log") or [])[-60:]}


def trigger_run(mode):
    if mode not in ("albums", "full"):
        raise ValueError("Modus: albums oder full")
    r = trigger("POST", f"/run?mode={mode}")
    act(f"Album Creator gestartet ({'Bibliothek einlesen, dann Alben' if mode == 'full' else 'Alben nachführen'})")
    return r


def trigger_schedule(minutes, mode, at=None):
    """Zeitplan des Album Creators setzen (0 = aus); at "HH:MM" nur bei einmal am Tag. Gespeichert wird im Album Creator selbst."""
    if isinstance(minutes, bool) or not isinstance(minutes, int) or not 0 <= minutes <= 7 * 24 * 60:
        raise ValueError("Zeitplan: Minuten von 0 bis 10080")
    if mode not in ("albums", "full"):
        raise ValueError("Modus: albums oder full")
    at = at or None
    if at is not None and (minutes != 1440 or not isinstance(at, str) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at)):
        raise ValueError("Uhrzeit nur als HH:MM und nur bei «einmal am Tag»")
    try:
        r = trigger("POST", "/schedule", {"minutes": minutes, "mode": mode, **({"at": at} if at else {})})
    except ValueError as e:
        if "(404)" in str(e):
            raise ValueError("Der Album Creator kennt den Zeitplan noch nicht: den Album Creator aktualisieren (neuere Version mit Zeitplan nötig) "
                             "und den Container immich-album-creator neu starten.") from e
        raise
    act("Album-Creator-Zeitplan: " + (f"alle {minutes} min{f' um {at}' if at else ''}, "
                                      f"{'Bibliothek einlesen, dann Alben' if mode == 'full' else 'Alben nachführen'}" if minutes else "aus"))
    return r


slugify = gallery.slugify


def person_label(code, c, names):
    """Anzeigename einer Person: eigener Name, sonst «Person - X» aus dem Albumtitel, sonst erster Albumtitel."""
    person = next((t.split(" - ", 1)[1] for t, _ in c["albums"] if t.lower().startswith("person - ")), "")
    return names.get(code) or person or (c["albums"][0][0] if c["albums"] else code)


def slug_code(slug, codes):
    """Code der Person, zu der ein Link gehört (längster passender Code), sonst ""."""
    hits = [c for c in codes if slug == c or slug.startswith(c + "-")]
    return max(hits, key=len) if hits else ""


def new_slug(code, album_name, links):
    base = f"{code}-{slugify(album_name)}"
    taken, slug, n = {x["slug"] for x in links if x.get("slug")}, base, 2
    while slug in taken:
        slug, n = f"{base}-{n}", n + 1
    return slug


def link_owners():
    """Slugs, die Smart Albums oder Übernahmen verwalten: {Slug: Beschreibung}."""
    owner = {sl: f"Smart-Album «{d['name']}»" for d in load_defs() for sl in def_slugs(d)}
    for r in load_pp().values():
        for x in r.get("links", []):
            if x.get("slug"):
                owner.setdefault(x["slug"], "übernommenes Album")
    return {**GALLERY.owners(), **owner}


def album_shares(album_id):
    """Alle öffentlichen Links eines Albums: wem zugewiesen, Download, wer sie verwaltet."""
    album = api("GET", f"/albums/{check_id(album_id)}")
    codes, names, owner, pend, views = known_codes(), load_rcpt(), link_owners(), load_valid(), load_views()
    out, now = [], datetime.now(timezone.utc)
    for x in api("GET", "/shared-links"):
        if ((x.get("album") or {}).get("id") or x.get("albumId")) != album["id"]:
            continue
        e = pend.get(x["id"])  # gesperrt bis «Gültig ab»: Ende aus link_valid.json, nicht Immichs Sperrdatum
        slug = x.get("slug") or ""
        code = slug_code(slug, codes) if slug else ""
        out.append({"id": x["id"], "url": f"{SHARE_URL}/s/{urllib.parse.quote(slug)}" if slug else f"{SHARE_URL}/share/{x['key']}",
                    "code": code, "person": person_label(code, codes[code], names) if code else "",
                    "dl": bool(x.get("allowDownload")), "password": bool(x.get("password")),
                    "expires": exp_day((e.get("exp") or "") if e else (x.get("expiresAt") or "")) or "", "from": e["from"] if e else "",
                    "managed": owner.get(slug, ""), "meta": x.get("showMetadata") is not False,
                    "views": (views.get(x["id"]) or {}).get("views", 0), "last": (views.get(x["id"]) or {}).get("last", ""),
                    "expired": not e and bool(parse_exp(x.get("expiresAt") or "") and parse_exp(x["expiresAt"]) < now),
                    "off": x["id"] in load_off(),
                    "preview": (PREVIEW.info(x["id"]) or {}).get("built", "")})
    out.sort(key=lambda x: (not x["person"], x["person"].lower(), x["expired"]))
    return {"id": album["id"], "name": album.get("albumName", ""), "description": album.get("description") or "",
            "created": album.get("createdAt") or "", "updated": album.get("updatedAt") or "", "links": out}


# ------------------------------------------------------------- Linkvorschau
_pv_job = {"running": False, "total": 0, "done": 0, "built": 0, "errors": []}
_pv_lock = threading.Lock()


def visible_photos(album_id):
    """Fotos eines Albums, die in eine Vorschau dürfen: wie die Galerie ohne Papierkorb und gesperrten Ordner, ohne Tag «nicht-öffentlich»."""
    flt = {"albumIds": {"any": [album_id]}, "trashedAt": {"eq": None}, "visibility": {"in": ["timeline", "archive"]}}
    ids, tag = search_ids(flt), GALLERY.private_tag()
    return ids - search_ids({**flt, "tagIds": {"any": tag}}) if tag and ids else ids


def preview_links(links=None):
    """Links, die eine Vorschau haben können: nicht abgelaufen, nicht die der Galerie (die teilt niemand).
    Album-Links nehmen Fotos aus dem Album, Links für einzelne Dateien (INDIVIDUAL) ihre eigenen, Filme mit Play-Symbol."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    own = {x.get("id") for x in GALLERY.config()["links"].values()}
    out = []
    for x in api("GET", "/shared-links") if links is None else links:
        if x["id"] in own or (x.get("expiresAt") and x["expiresAt"] < today):
            continue
        t = {"key": x["id"], "refs": [r for r in (x.get("slug"), x.get("key")) if r], "password": bool(x.get("password")),
             "albums": [], "assets": [], "videos": []}
        album = (x.get("album") or {}).get("id") or x.get("albumId")
        if x.get("type") == "ALBUM" and album:
            t["albums"] = [album]
        elif x.get("type") == "INDIVIDUAL":
            files = [a for a in x.get("assets") or [] if not a.get("isTrashed")]
            if not files:
                continue
            t["assets"] = [[a["id"] for a in files]]
            t["videos"] = [a["id"] for a in files if a.get("type") == "VIDEO"]
        else:
            continue
        out.append(t)
    return out


def target_pools(t, pool=None):
    """Fotos, aus denen die Vorschau eines Ziels wählt: je Album eines, je Objekt-Link seine Dateien."""
    pool = pool or visible_photos
    return [pool(a) for a in t["albums"]] + [set(x) for x in t.get("assets", [])]


def code_preview_albums(code):
    """Alben der Übersicht einer Person; solche, deren Link ein Passwort hat, zählen nicht."""
    c = code_albums(code)
    meta = {x["slug"]: x for x in album_links()}
    return list(dict.fromkeys(meta[sl]["albumId"] for _, sl in (c or {"albums": []})["albums"] if sl in meta and not meta[sl]["password"] and not meta[sl]["from"]))


def code_preview_target(code):
    """Vorschau der Übersicht einer Person: ihre Alben und einzelnen Dateien, ohne Links mit Passwort."""
    objs = [o for o in code_objects(code) if not o["password"] and not o["from"]]
    return {"key": "code:" + code, "refs": [], "password": False, "albums": code_preview_albums(code),
            "assets": [o["ids"] for o in objs], "videos": [v for o in objs for v in o["videos"]]}


def preview_targets():
    """Alles mit Vorschau: jeder Link und jede Personen-Übersicht."""
    return preview_links() + [code_preview_target(c) for c in known_codes()]


def sync_previews(fresh=False):
    """Fehlende Bilder erstellen und solche ersetzen, deren Fotos nicht mehr ins Album gehören oder den Tag bekommen haben.
    Bilder weggefallener Links und solcher mit Passwort löschen. fresh: alle neu, mit neuen Zufallsfotos."""
    targets, pools = preview_targets(), {}

    def pool(aid):
        if aid not in pools:
            pools[aid] = visible_photos(aid)
        return pools[aid]
    keep = {t["key"] for t in targets if not t["password"]}
    for key in PREVIEW.entries():
        later = key.startswith("gallery:")  # Galerie: beim nächsten Abruf
        if later and fresh or not later and key not in keep:
            PREVIEW.forget(key)
    todo = [t for t in targets if not t["password"]]
    _pv_job["total"] = len(todo)
    for t in todo:
        try:
            ps, e = target_pools(t, pool), PREVIEW.info(t["key"])
            valid = not fresh and e and set(e["ids"]) <= set().union(*ps)
            if valid and not PREVIEW.stale(t["key"]):
                PREVIEW.set_refs(t["key"], t["refs"])
            elif PREVIEW.build(t["key"], e["ids"] if valid else previews.pick(ps), t["refs"], t.get("videos", ())):  # gültige Fotos bleiben
                _pv_job["built"] += 1
        except Exception as ex:  # noqa: BLE001
            _pv_job["errors"].append(str(ex)[:200])
            log(f"Linkvorschau: {ex}"[:300])
        _pv_job["done"] += 1


def start_previews(fresh=False):
    with _pv_lock:
        if _pv_job["running"]:
            raise ValueError("Läuft bereits")
        _pv_job.update(running=True, total=0, done=0, built=0, errors=[])

    def run():
        try:
            sync_previews(fresh)
            if _pv_job["built"]:
                log(f"Linkvorschau: {_pv_job['built']} Bilder erstellt")
        except Exception as e:  # noqa: BLE001
            _pv_job["errors"].append(str(e)[:200])
            log(f"Linkvorschau: {e}"[:300])
        finally:
            _pv_job["running"] = False
    threading.Thread(target=run, daemon=True).start()
    return preview_job()


FOOTER_FILE = os.path.join(DATA_DIR, "page_footer.json")
FOOTER_DEFAULT = {"made_with_text": "Immich Smart Albums", "made_with_url": "", "copyright": ""}


def page_footer():
    """Fusszeile der Übersicht /s/<Code> (Entscheid 78): «Erstellt mit …» und «© <Jahr> by …», Felder wie in Puzzle."""
    try:
        with open(FOOTER_FILE, encoding="utf-8") as f:
            v = json.load(f)
    except (OSError, ValueError):
        v = {}
    v = v if isinstance(v, dict) else {}
    return {k: v[k] if isinstance(v.get(k), str) else d for k, d in FOOTER_DEFAULT.items()}


def set_page_footer(b):
    if not isinstance(b, dict):
        raise ValueError("Fusszeile: Angaben fehlen")
    out = {}
    for k in FOOTER_DEFAULT:
        v = b.get(k, "")
        if not isinstance(v, str) or len(v.strip()) > 120:
            raise ValueError("Fusszeile: höchstens 120 Zeichen")
        out[k] = v.strip()
    if out["made_with_url"] and not _http_url(out["made_with_url"]):
        raise ValueError("Fusszeile: Link muss mit http:// oder https:// beginnen")
    if out == page_footer():
        return
    tmp = FOOTER_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, ensure_ascii=False)
    os.replace(tmp, FOOTER_FILE)
    act("Einstellungen: Fusszeile der Übersichten geändert")


def footer_html(lang="de"):
    """lang: «Erstellt mit» bzw. «Made with» nach Accept-Language (wie Puzzle, Entscheid 81)."""
    f = page_footer()
    t, u, c = (html.escape(f[k]) for k in ("made_with_text", "made_with_url", "copyright"))
    lines = []
    if t:
        lines.append(("Made with " if lang == "en" else "Erstellt mit ") + (f'<a href="{u}" target="_blank" rel="noopener">{t}</a>' if u else t))
    if c:
        lines.append(f"© {date.today().year} by {c}")
    return f'<footer class="ft">{"<br>".join(lines)}</footer>' if lines else ""


def settings_state():
    # openMode (1.0.104, Entscheid 44): wie «Andere Dienste» in allen Marken öffnet, für alle Benutzer; nur Smart schreibt
    return {"previewBg": PREVIEW.background(), "previewBgDefault": previews.BG, "openMode": FAMILY_SETTINGS.read()["openMode"],
            "openModes": list(family.OPEN_MODES), "mail": mailer.status(),  # mail (1.0.124): ohne Passwort
            "eventsUrl": events_url(), "applyUrl": apply_url(), "pageFooter": page_footer(), "pageFooterDefault": FOOTER_DEFAULT}


OPEN_MODE_TEXT = {"same": "im gleichen Fenster", "tab": "in einem neuen Tab", "window": "in einem neuen Fenster"}


def set_open_mode(mode):
    """Schreibt family-settings.json (atomar). ValueError bei unbekanntem Wert (HTTP 400); fehlt der Ordner, ebenfalls
    ValueError mit klarem Text, damit die Oberfläche sagt, was fehlt."""
    if mode == FAMILY_SETTINGS.read()["openMode"] and os.path.exists(FAMILY_SETTINGS.path):
        return
    try:
        FAMILY_SETTINGS.write(mode)
    except ValueError:
        raise
    except OSError as e:
        log(f"Familien-Einstellungen: schreiben fehlgeschlagen: {e}")
        raise ValueError(f"Einstellung nicht gespeichert: Ordner {FAMILY_SETTINGS.dir or '(leer)'} fehlt oder ist nicht "
                         f"beschreibbar (Volume /family-state im Stack prüfen). {e}") from e
    act(f"Einstellungen: andere Dienste öffnen {OPEN_MODE_TEXT.get(mode, mode)}")


def kick_previews():
    try:
        start_previews()
    except ValueError:
        pass  # der laufende Durchgang oder der nächste Abgleich holt es nach


def preview_job():
    return dict(_pv_job, errors=list(_pv_job["errors"]))


def preview_status(links=None):
    """Stand für die Oberfläche: wie viele Links ein Bild haben (Links mit Passwort nie)."""
    wanted, have = [t["key"] for t in preview_links(links) if not t["password"]], PREVIEW.entries()
    return dict(preview_job(), links=len(wanted), have=sum(k in have for k in wanted))


def new_preview(link_id):
    """Knopf «Neues Vorschaubild»: neue Zufallsauswahl für einen Link."""
    t = next((t for t in preview_links() if t["key"] == link_id), None)
    if not t:
        raise ValueError("Unbekannter Link")
    if t["password"]:
        raise ValueError("Links mit Passwort haben kein Vorschaubild")
    e = PREVIEW.build(link_id, previews.pick(target_pools(t)), t["refs"], t["videos"])
    if not e:
        raise ValueError("Im Album gibt es keine passenden Fotos")
    return {"preview": e["built"], "single": e["single"]}


def link_preview_image(ref):
    """Bild zum Slug oder Key eines Links, fehlt es: gleich erstellen. None = kein solcher Link; False = Passwort oder keine Fotos."""
    key = PREVIEW.find(ref)
    if key:
        return PREVIEW.get(key)
    t = next((t for t in preview_links() if ref in t["refs"]), None)
    if t is None:
        return None
    if t["password"]:
        return False
    PREVIEW.build(t["key"], previews.pick(target_pools(t)), t["refs"], t["videos"])
    return PREVIEW.get(t["key"]) or False


def code_preview_image(code):
    key = "code:" + code
    if not PREVIEW.info(key):
        t = code_preview_target(code)
        PREVIEW.build(key, previews.pick(target_pools(t)), (), t["videos"])
    return PREVIEW.get(key)


# ------------------------------------------------------------ Gültig ab (Entscheid 39)
# Ein Link mit «Gültig ab» in der Zukunft wird in Immich mit einem Ablauf in der Vergangenheit gesperrt (Immich prüft
# das Passwort bei ?slug=/?key= nicht, den Ablauf aber immer). Das gewünschte Ende steht in data/link_valid.json
# ({Link-ID: {"from": JJJJ-MM-TT, "exp": ISO oder null}}, keine Codes, keine Slugs). Ab 00:00 Lokalzeit des Starttags
# setzt valid_watch den Ablauf auf das gewünschte Ende. Schlägt das fehl, bleibt der Link gesperrt (fail closed).
VALID_FILE = os.path.join(DATA_DIR, "link_valid.json")
VALID_LOCK = "2000-01-01T00:00:00.000Z"
VALID_EVERY = int(os.environ.get("VALID_CHECK_SEC") or 60)  # Sekunden zwischen zwei Prüfungen (Tests: 1)
_valid_lock = threading.RLock()
_valid_err = {}


def load_valid():
    try:
        with open(VALID_FILE, encoding="utf-8") as f:
            v = json.load(f)
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def save_valid(v):
    tmp = VALID_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(v, f, indent=1)
    os.replace(tmp, VALID_FILE)


# ------------------------------------------------------------ Deaktiviert (1.0.110, Geteilte Links)
# «Link deaktivieren» setzt den Ablauf in Immich auf jetzt und merkt sich das in data/link_off.json
# ({Link-ID: {"since": ISO, "exp": früherer Ablauf oder null}}), damit die Liste «deaktiviert» statt «abgelaufen» zeigt.
# «Aktivieren» setzt einen neuen Ablauf und löscht die Marke. Läuft ein Link sonst wieder (Ablauf in der Zukunft), gilt die Marke nicht mehr.
OFF_FILE = os.path.join(DATA_DIR, "link_off.json")


def load_off():
    try:
        with open(OFF_FILE, encoding="utf-8") as f:
            v = json.load(f)
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def save_off(v):
    tmp = OFF_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(v, f, indent=1)
    os.replace(tmp, OFF_FILE)


def local_today():
    """Heute in der Zeitzone des Containers (TZ), JJJJ-MM-TT."""
    return datetime.now().astimezone().date().isoformat()


def de_date(d):
    return f"{d[8:10]}.{d[5:7]}.{d[:4]}" if d else ""


def valid_from_utc(day):
    """Beginn eines Tages JJJJ-MM-TT: 00:00 Lokalzeit als ISO UTC (für validFrom in Listen und der Shares-API)."""
    y, m, d = map(int, day[:10].split("-"))
    return datetime(y, m, d).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def exp_day(exp):
    """Letzter gültiger Tag (Lokalzeit) eines Ablaufs als JJJJ-MM-TT, None = unbegrenzt."""
    e = parse_exp(exp or "")
    return e.astimezone().date().isoformat() if e else None


def check_valid_from(frm, last_day=None):
    """«Gültig ab» prüfen: JJJJ-MM-TT, nicht vor heute, nicht nach dem Ablauf. Ergibt das Datum, wenn es in der Zukunft liegt, sonst ""."""
    frm = str(frm or "").strip()
    if not frm:
        return ""
    frm = check_date(frm, "Gültig ab")
    if frm < local_today():
        raise ValueError("«Gültig ab» liegt in der Vergangenheit")
    if last_day and last_day < frm:
        raise ValueError("Der Link läuft ab, bevor er gilt")
    return frm if frm > local_today() else ""


def ref_pending(ref):
    """Startdatum JJJJ-MM-TT eines gesperrten Links zu Slug oder Key, sonst ""."""
    v = load_valid()
    if not v or not ref:
        return ""
    lid = link_by_ref(ref)
    return (v.get(lid) or {}).get("from", "") if lid else ""


def post_link(post):
    """Neuen Link in Immich anlegen. Mit _validFrom (aus link_options) gesperrt anlegen und das Ende merken."""
    frm = post.pop("_validFrom", "")
    if not frm:
        return api("POST", "/shared-links", post)
    exp = post.get("expiresAt")
    post["expiresAt"] = VALID_LOCK
    with _valid_lock:
        r = api("POST", "/shared-links", post)
        v = load_valid()
        v[r["id"]] = {"from": frm, "exp": exp}
        save_valid(v)
    return r


def drop_valid(link_id):
    """Eintrag weg (Link gelöscht oder widerrufen)."""
    with _valid_lock:
        v = load_valid()
        if v.pop(link_id, None) is not None:
            save_valid(v)
    _valid_err.pop(link_id, None)


def link_label(x):
    return (x.get("album") or {}).get("albumName") or x.get("description") or "Link"


def valid_note(frm):
    return f", gültig ab {de_date(frm)}" if frm else ""


def unlock_link(x, e):
    """Gesperrten Link freischalten: Ablauf auf das gewünschte Ende, Slug mitschicken (sonst setzt Immich ihn zurück)."""
    api("PATCH", f"/shared-links/{x['id']}", {"expiresAt": e.get("exp"), **({"slug": x["slug"]} if x.get("slug") else {})})


def activate_due():
    """Fällige Links freischalten. Jede Freischaltung und jeder Fehler (einmal pro Fehlertext) kommt ins Protokoll;
    ein Fehler wird beim nächsten Lauf neu versucht. Ergibt die Zahl der freigeschalteten Links."""
    today = local_today()
    if not any(e.get("from", "") <= today for e in load_valid().values()):
        return 0
    links, n = {x["id"]: x for x in api("GET", "/shared-links")}, 0
    for lid in list(load_valid()):
        with _valid_lock:
            v = load_valid()
            e = v.get(lid)
            if not e or e.get("from", "") > today:
                continue
            x = links.get(lid)
            if x is None:  # in Immich gelöscht
                v.pop(lid)
                save_valid(v)
                continue
            try:
                unlock_link(x, e)
            except (ImmichError, OSError) as err:
                msg = str(err)[:200]
                if _valid_err.get(lid) != msg:
                    _valid_err[lid] = msg
                    act(f"Link '{link_label(x)}' konnte nicht freigeschaltet werden: {msg}. Neuer Versuch in einer Minute")
                continue
            v.pop(lid)
            save_valid(v)
        _valid_err.pop(lid, None)
        act(f"Link '{link_label(x)}' freigeschaltet (gültig ab {de_date(e.get('from', ''))})")
        n += 1
    if n:
        album_links(fresh=True)
        kick_previews()
    return n


def valid_watch():
    """Hintergrund: jede Minute fällige Links freischalten (auch gleich beim Start)."""
    while True:
        try:
            activate_due()
        except Exception as err:  # noqa: BLE001  (Immich nicht erreichbar o.ä.: nächste Minute wieder)
            msg = f"Links mit «Gültig ab» konnten nicht geprüft werden: {err}"[:300]
            if _valid_err.get("") != msg:
                _valid_err[""] = msg
                act(msg + ". Neuer Versuch in einer Minute")
        else:
            _valid_err.pop("", None)
        JOBS.mark("activate", list(_valid_err.values()))
        time.sleep(VALID_EVERY)


def set_valid_from(link_id, frm):
    """«Gültig ab» nachträglich ändern: leer, heute oder früher = sofort gültig; später = sperren bis dann."""
    if is_foreign(link_id):
        return foreign_valid_from(link_id, frm)
    x = find_link(link_id)
    managed = link_managed(x)
    if managed:
        raise ValueError(f"Diesen Link verwaltet: {managed}. Hier nicht änderbar")
    frm = str(frm or "").strip()
    if frm:
        frm = check_date(frm, "Gültig ab")
    later = frm > local_today()
    with _valid_lock:
        v = load_valid()
        e = v.get(link_id)
        exp = e.get("exp") if e else x.get("expiresAt")
        if later:
            if e is None and parse_exp(exp or "") and parse_exp(exp) < datetime.now(timezone.utc):
                raise ValueError("Der Link ist abgelaufen")
            if exp_day(exp) and exp_day(exp) < frm:
                raise ValueError("Der Link läuft ab, bevor er gilt")
            if e is None:
                api("PATCH", f"/shared-links/{link_id}", {"expiresAt": VALID_LOCK, **({"slug": x["slug"]} if x.get("slug") else {})})
            v[link_id] = {"from": frm, "exp": exp}
            save_valid(v)
            msg = f"Link '{link_label(x)}': gültig ab {de_date(frm)}"
        elif e is not None:
            unlock_link(x, e)
            v.pop(link_id)
            save_valid(v)
            msg = f"Link '{link_label(x)}' freigeschaltet (sofort gültig)"
        else:
            return {"validFrom": ""}
    _valid_err.pop(link_id, None)
    album_links(fresh=True)
    act(msg)
    return {"validFrom": frm if later else ""}


# Öffentliche Hinweis- und ZIP-Seiten (GD 1.0.188/1.0.189): eine zentrierte Karte, oben die Kleinzeile der Marke.
# Ohne «</head>»: NPM setzt auf den Links-Hosts sein Umami-Skript vor «</head>» (sub_filter), das hier die CSP verletzen
# würde. Die Seiten melden selbst über den Baustein (inline, Hash in der CSP).
CARD_PAGE = """<!doctype html><html lang="{lang}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow">
<title>{title}</title><style>
body{{margin:0;min-height:100vh;display:grid;place-items:center;font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;
background:#f5f6f8;color:#1f2933}}main{{box-sizing:border-box;width:min(28rem,calc(100% - 3rem));margin:1.5rem;padding:2rem 2.2rem;
background:#fff;border-radius:14px;box-shadow:0 2px 14px rgba(0,0,0,.08);text-align:center}}
.brand{{margin:0 0 .9rem;font-size:12px;letter-spacing:.06em;text-transform:uppercase;color:#7b8794}}
h1{{font-size:1.25rem;margin:0 0 .6rem;overflow-wrap:anywhere}}p{{margin:0 0 .8rem;color:#52606d}}
input{{font:inherit;padding:8px 10px;width:100%;box-sizing:border-box;border:1px solid #cbd2d9;border-radius:8px}}
.btn{{display:inline-block;font:inherit;padding:10px 18px;background:#2f6f8f;color:#fff;border:0;border-radius:8px;
text-decoration:none;cursor:pointer}}.err{{color:#b91c1c}}.hint{{font-size:14px;opacity:.8}}
@media(prefers-color-scheme:dark){{body{{background:#111;color:#e5e5e5}}main{{background:#1d1d1d}}p{{color:#9ca3af}}
input{{background:#111;color:#e5e5e5;border-color:#3e4c59}}.err{{color:#f87171}}}}
</style>{umami}<body><main><p class="brand">Immich Smart Albums</p><h1>{title}</h1>{body}</main></body></html>"""


def card_html(lang, title, body, umami=""):
    return CARD_PAGE.format(lang="en" if lang == "en" else "de", title=title, body=body, umami=umami)


# Umami auf jeder Hinweisseite: Baustein inline mit Pfad /link/hinweis (nie Key/Slug/Code, Referrer leer), dazu Ereignis
# «Hinweis» mit grund aus data-g. Ein Skript für alle Fälle, also feste Hashes in der CSP
WAIT_CSP = ("default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'self'; script-src " + UMAMI_ORIGIN
            + f" {csp_hash(HP_UMAMI_JS)} {csp_hash(HP_HINT_JS)}; connect-src " + (UMAMI_ORIGIN or "'none'"))
HINT_GRUENDE = ("ungueltig", "abgelaufen", "nicht-aktiv", "noch-nicht", "passwort", "basis", "gesperrt")


def is_hint_page(parts):
    """Seite, die ein Mensch öffnet (Basis /s/, Übersicht, Album darunter, Warte-Seite): dort meldet Umami; Bilder, Skripte nicht."""
    return (parts == ["s"] or parts[:1] == ["s"] and (len(parts) == 2 or (len(parts) == 3 and parts[2] not in (PIC_PATH, OG_PATH)))
            or (len(parts) == 3 and parts[:2] == ["og", "wait"]) or (len(parts) == 2 and parts[0] == "p"))


def hint_html(title, body, grund, lang="de"):
    """Hinweisseite als Karte (card_html) mit Umami (nur mit UMAMI_LINKS_ID): Baustein und Ereignis inline, Grund als data-g an <html>."""
    assert grund in HINT_GRUENDE, grund
    if not UMAMI_LINKS:
        return card_html(lang, title, body)
    um = umami_tags(UMAMI_LINKS, "/link/hinweis", inline=True) + f"<script>{HP_HINT_JS}</script>"
    return card_html(lang, title, body, um).replace("<html ", f'<html data-g="{grund}" ', 1)
MONTHS_EN = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def wait_page(frm, lang, kind="s"):
    """Hinweis für frühe Besucher eines Links mit «Gültig ab» (Entscheid 39). kind: share (Key) oder s (Slug), nur für Umami."""
    if lang == "en":
        d = f"{int(frm[8:10])} {MONTHS_EN[int(frm[5:7]) - 1]} {frm[:4]}"
        return hint_html("Not yet valid", f"<p>This link is valid from {d}.</p>", "noch-nicht", "en")
    return hint_html("Noch nicht gültig", f"<p>Dieser Link ist ab {de_date(frm)} gültig.</p>", "noch-nicht")


def link_options(o):
    """Einstellungen neuer Links: Download (Standard aus), Metadaten, Ablaufdatum JJJJ-MM-TT, Passwort, Gültig ab JJJJ-MM-TT."""
    exp = str(o.get("expiresAt") or "").strip()
    if exp:
        try:
            datetime.strptime(exp, "%Y-%m-%d")
        except ValueError:
            raise ValueError("Ablaufdatum: JJJJ-MM-TT") from None
        if exp < datetime.now().strftime("%Y-%m-%d"):
            raise ValueError("Das Ablaufdatum liegt in der Vergangenheit")
    frm = check_valid_from(o.get("validFrom"), exp or None)
    body = {"allowUpload": False, "allowDownload": bool(o.get("allowDownload")),
            "showMetadata": bool(o.get("showMetadata", True))}
    if exp:
        body["expiresAt"] = day_end_utc(exp)
    if frm:
        body["_validFrom"] = frm  # post_link legt den Link gesperrt an
    if o.get("password"):
        body["password"] = str(o["password"])
    return body


def new_link(album_id, code="", allow_download=False, opts=None, album=None):
    """Neuer Link für ein Album – mit Person (erscheint auf ihrer Übersicht) oder ohne (/share/<key>). album: schon geladenes Album."""
    opts = {"allowDownload": allow_download} if opts is None else opts
    if code:
        return share_album(code, album_id, opts=opts)
    album = album or api("GET", f"/albums/{check_id(album_id)}")
    body = link_options(opts)
    frm = body.get("_validFrom", "")
    r = post_link({"type": "ALBUM", "albumId": album["id"], **body, "description": album.get("albumName", "")})
    act(f"Link für '{album.get('albumName', '')}' erstellt (Allgemein){valid_note(frm)}")
    return {"url": link_ref(r)["url"], "new": True}


def check_recipients(codes, refs=()):
    """Empfänger prüfen, bevor etwas angelegt wird: codes (Übersicht /s/<Code>) und refs (IDs von Kontakten und Gruppen, 1.0.246).
    Gesperrte Kontakte bekommen keine neuen Links, unvollständige (ohne E-Mail) schon. Antwort ohne Doppelte: (codes, refs)."""
    for name, v in (("codes", codes), ("refs", refs)):
        if not isinstance(v, (list, tuple)) or not all(isinstance(c, str) and c for c in v):
            raise ValueError(f"{name}: Liste von Texten")
    codes, refs = list(dict.fromkeys(codes)), list(dict.fromkeys(refs))
    known = known_codes()
    if any(c not in known for c in codes):
        raise ValueError("Unbekannter Kontakt oder unbekannte Gruppe")
    owners = CONTACT_SMART.owners() if codes else {}
    for ref in refs + [owners[c] for c in codes if c in owners]:
        CONTACT_SMART.need_target(ref)
        if CONTACT_BOOK.contact(ref) and CONTACT_BOOK.blocked(ref):
            raise ValueError(f"'{CONTACT_SMART.name(ref)}' ist gesperrt – zuerst die Sperre aufheben")
        code = next(iter(contact_codes(ref)), "") if ref in refs else ""
        if code and person_rec(code).get("off"):
            raise ValueError(f"'{person_name(code)}' ist deaktiviert – zuerst reaktivieren")
    return codes, refs


def recipient_code(ref):
    """Code eines Kontakts oder einer Gruppe; beim ersten Teilen entsteht er samt Übersicht."""
    kind = "group" if CONTACT_SMART.target(ref).get("kind") == "groups" else "contact"
    return contact_share_code(kind, ref)["code"]


def recipient_codes(code):
    """Alle Codes des Empfängers, dem dieser Code gehört: Ein Kontakt aus «Personen» kann mehrere haben."""
    ref = CONTACT_SMART.owners().get(code)
    return [code] + [c for c in (contact_codes(ref) if ref else []) if c != code]


def new_links(album_id, codes, without_person=False, opts=None, refs=()):
    """Je einen Link für mehrere Kontakte und Gruppen (wer schon einen hat, behält ihn), optional einen allgemeinen."""
    codes, refs = check_recipients(codes, refs)
    if not codes and not refs and not without_person:
        raise ValueError("Kein Kontakt und keine Gruppe gewählt")
    opts = opts or {}
    link_options(opts)  # erst prüfen, dann anlegen
    # Album und Linkliste einmal für alle Personen: Mehr Abfragen dauern bei vielen Alben länger als der Proxy wartet (504)
    album = api("GET", f"/albums/{check_id(album_id)}")
    links = shared_now() if codes or refs else []
    by_code = {recipient_code(ref): ref for ref in refs}  # erst jetzt: Ohne Album soll keine leere Übersicht entstehen
    out = [dict(share_album(c, album_id, opts=opts, links=links, album=album), code=c, **({"ref": by_code[c]} if c in by_code else {}))
           for c in dict.fromkeys(codes + list(by_code))]
    if without_person:
        out.append(dict(new_link(album_id, opts=opts, album=album), code=""))
    kick_previews()
    return {"links": out, "created": sum(x["new"] for x in out), "existing": sum(not x["new"] for x in out)}


def assign_link(link_id, code):
    """Allgemeinen Link einem Kontakt oder einer Gruppe zuweisen: Er bekommt die Adresse <Code>-<album>, die alte gilt nicht mehr."""
    codes = known_codes()
    if code not in codes:
        raise ValueError("Unbekannter Kontakt oder unbekannte Gruppe")
    x = next((x for x in api("GET", "/shared-links") if x["id"] == link_id), None)
    if not x:
        raise ValueError("Link nicht gefunden")
    slug = x.get("slug") or ""
    if slug and (slug_code(slug, codes) or slug in created_slugs()):
        raise ValueError("Dieser Link gehört schon einem Kontakt, einer Gruppe oder einem Smart-Album")
    album = api("GET", f"/albums/{(x.get('album') or {}).get('id') or x['albumId']}")
    links = album_links(fresh=True)
    mine = recipient_codes(code)
    if any(y["albumId"] == album["id"] and slug_code(y["slug"], codes) in mine for y in links):
        raise ValueError(f"'{person_name(code)}' hat schon einen Link für dieses Album")
    slug = new_slug(code, album.get("albumName", ""), links)
    rec = person_rec(code)
    if rec.get("off"):
        raise ValueError(f"'{person_name(code)}' ist deaktiviert – zuerst reaktivieren")
    api("PATCH", f"/shared-links/{link_id}", {"slug": slug, **({"password": rec["pw"]} if rec.get("pw") else {})})
    album_links(fresh=True)
    act(f"Link von '{album.get('albumName', '')}' zugewiesen an '{load_rcpt().get(code) or code[:3] + '…'}'", load_rcpt().get(code) or "")
    return {"url": f"{SHARE_URL}/s/{urllib.parse.quote(slug)}"}


# ------------------------------------------------------- Öffentliche Galerie
os.makedirs(DATA_DIR, exist_ok=True)
GALLERY = gallery.Gallery(DATA_DIR, api, log, IMMICH_LIBRARY, IMMICH_URL, ImmichError, is_not_found)
PREVIEW = previews.Preview(DATA_DIR, api, log, install=os.environ.get("PREVIEW_PIP", "1") != "0")
GALLERY.preview = PREVIEW


def gallery_state():
    """Einstellungen, Alben zur Auswahl (eigene und geteilte) und Stand des letzten Abgleichs."""
    cfg = GALLERY.config()
    albums = {a["id"]: {"id": a["id"], "name": a["albumName"], "count": a["assetCount"]} for a in albums_shown()}
    ic = GALLERY.icon()
    return {"config": {k: cfg[k] for k in gallery.DEFAULTS}, "url": GALLERY_URL, "immich": PUBLIC_URL, "status": GALLERY.status(),
            "icon": ic[2] if ic else "", "store": store_state("albums"),
            "albums": sorted(albums.values(), key=lambda a: (a["id"] not in cfg["albums"], a["name"].lower()))}


_created_done = False


def backfill_created(index, names):
    """Einmal pro Start: neuen Personen ohne «created» (vor 1.0.119 angelegt) das Datum aus dem Protokoll geben.
    Spielt «Neue Person 'X' angelegt» und «Person 'A' umbenannt in 'B'» der Reihe nach durch; nur eindeutige Namen."""
    global _created_done
    if _created_done:
        return
    _created_done = True
    persons = load_persons()
    todo = {c: names.get(c, "") for c in index if NEW_CODE.fullmatch(c) and not (persons.get(c) or {}).get("created")}
    if not todo:
        return
    when, dup = {}, set()
    for e in reversed(load_protocol()):  # älteste zuerst
        m = re.fullmatch(r"Neue Person '(.*)' angelegt", e["what"])
        if m:
            dup.add(m.group(1)) if m.group(1) in when else None
            when[m.group(1)] = e["when"]
            continue
        m = re.fullmatch(r"Person '(.*)' umbenannt in '(.*)'", e["what"])
        if m and m.group(1) in when:
            when[m.group(2)] = when.pop(m.group(1))
    for code, name in todo.items():
        if name and name in when and name not in dup and list(todo.values()).count(name) == 1:
            update_person(code, created=when[name])


def share_state():
    """Personen (Codes) mit ihren Alben und die Immich-Alben zur Auswahl."""
    # Links frisch aus Immich; Alben, Personen und Benutzer aus dem Speicher
    album_opened()
    since = time.time()
    with concurrent.futures.ThreadPoolExecutor(3) as ex:
        f_links, f_people, f_users = ex.submit(api, "GET", "/shared-links"), ex.submit(people_shown), ex.submit(list_users, True)
    all_links, people = f_links.result(), f_people.result()
    all_albums = albums_shown(all_links)
    index, names = known_codes(), load_rcpt()
    links = album_links(data=(all_albums, all_links), since=since)
    backfill_created(index, names)
    created, by_slug = created_slugs(), {x["slug"]: x for x in links}
    pics, out, by_name = load_pics(), [], {}
    persons, views = load_persons(), load_views()
    ids_of = {}  # Links pro Person, für «Zuletzt aktiv»
    for x in all_links:
        if x.get("slug"):
            ids_of.setdefault(slug_code(x["slug"], index), []).append(x["id"])
    for x in people:  # Vorschlag: Immich-Person mit genau demselben Namen
        by_name.setdefault(x["name"].strip().lower(), []).append(x)

    def dl(sl):
        x = by_slug.get(sl)
        return ({"lid": x["id"], "dl": x["dl"], "count": x.get("count"), "aid": x.get("albumId", "")} if x
                else {"lid": "", "dl": False, "count": None, "aid": ""})
    for code, c in index.items():
        albums = [{"title": t, "url": f"{SHARE_URL}/s/{urllib.parse.quote(sl)}", "id": "", **dl(sl)} for t, sl in c["albums"]]
        have = {sl for _, sl in c["albums"]}
        albums += [{"title": x["name"], "url": f"{SHARE_URL}/s/{urllib.parse.quote(x['slug'])}", "id": x["id"], **dl(x["slug"])}
                   for x in links if x["slug"].startswith(code + "-") and x["slug"] not in have and x["slug"] not in created]
        rec = person_rec(code, persons, pics)
        off = rec.get("off") or {}
        if off:  # deaktiviert: Alben aus den gesperrten Links (album_links kennt nur gültige)
            albums = [{"title": e.get("title") or "", "url": f"{SHARE_URL}/s/{urllib.parse.quote(e['slug'])}", "id": "",
                       "lid": e["id"], "dl": bool(e.get("dl")), "count": None, "aid": e.get("aid") or ""}
                      for e in off.get("links") or [] if e.get("aid")]
        albums.sort(key=lambda x: x["title"].lower(), reverse=True)
        label, pic = person_label(code, c, names), pics.get(code, {})
        same = []  # Vorschlag: Anzeigename, «Vorname Nachname» oder Vorname allein, jeweils genau ein Treffer
        for k in (label, full_name(rec.get("first"), rec.get("last")), rec.get("first") or ""):
            if k.strip() and len(by_name.get(k.strip().lower(), [])) == 1:
                same = by_name[k.strip().lower()]
                break
        last = max([(views.get(i) or {}).get("last") or "" for i in ids_of.get(code, [])]
                   + [(views.get("code:" + code) or {}).get("last") or ""])
        out.append({"code": code, "name": names.get(code, ""), "overview": ov_url(code, persons),
                    "new": bool(NEW_CODE.fullmatch(code)), "label": label, "albums": albums,
                    "pic": pic_url(pic), "person": rec.get("person", ""), "asset": pic.get("asset", ""),
                    "picPerson": pic.get("person", ""), "email": rec.get("email", ""), "phone": rec.get("phone", ""),
                    "pw": rec.get("pw", ""), "birth": rec.get("birth", ""), "rel": rec.get("rel") or {}, "sa": rec.get("sa", ""),
                    "off": off.get("since", ""), "last": last, "created": rec.get("created", ""),
                    "first": rec.get("first", ""), "lastName": rec.get("last", ""), "group": bool(rec.get("group")), "contact": rec.get("contact", ""),
                    "greet": rec.get("greet", ""), "members": rec.get("members") or [], "groups": groups_of(code, persons),
                    "suggest": same[0] if len(same) == 1 and not rec.get("person") and not pic and not rec.get("group") else None})
    out.sort(key=lambda x: ((x["first"] or x["label"]).casefold(), x["label"].casefold()))  # nach Vorname (N3)
    per_album, pend, now = {}, load_valid(), datetime.now(timezone.utc)
    for x in all_links:
        n = per_album.setdefault((x.get("album") or {}).get("id") or x.get("albumId"), [0, 0, 0, 0])
        exp = parse_exp(x.get("expiresAt") or "")
        if exp and exp < now and x["id"] not in pend:
            n[2] += 1  # abgelaufen: zählt nicht als Link
            continue
        n[0] += 1
        n[1] += bool(x.get("allowDownload"))
        n[3] += bool(x.get("password"))
    # Alle Immich-Alben, auch die von anderen mit mir geteilten (Entscheid Roger 18.11.2026, 1.0.95)
    try:
        unames = {u["id"]: u.get("name") or "" for u in f_users.result()}
    except ImmichError:
        unames = {}

    def owner_name(a):
        return a["owner"]["name"] or unames.get(a["owner"]["id"], "")
    mine = [{"id": a["id"], "name": a.get("albumName", ""), "count": a.get("assetCount", 0),
             "start": (a.get("startDate") or "")[:10], "end": (a.get("endDate") or "")[:10], "own": a["own"],
             "owner": owner_name(a),
             "thumb": a.get("albumThumbnailAssetId") or "", "links": per_album.get(a["id"], [0, 0, 0, 0])[0], "download": per_album.get(a["id"], [0, 0, 0, 0])[1],
             "invalid": per_album.get(a["id"], [0, 0, 0, 0])[2], "pw": per_album.get(a["id"], [0, 0, 0, 0])[3]}
            for a in all_albums]
    srcs = source_list()  # Quellen (1.0.144): pro Album, sobald berechnet; Liste nur bei mehr als einer
    per_src = album_sources({a["id"]: album_stand(a) for a in all_albums}) if len(srcs) > 1 else {}
    for x in mine:
        if x["id"] in per_src:
            x["sources"] = per_src[x["id"]]
    mine.sort(key=lambda x: x["name"].lower(), reverse=True)
    # Stillgelegte Codes (1.0.101): grau in der Personen-Liste, ohne Alben und ohne Aktionen
    rn = load_json_file(RETIRED_NAMES_FILE)
    retired = [{"code": c, "label": rn.get(c) or names.get(c) or c[:3] + "…", "pic": pic_url(pics.get(c, {}))}
               for c in dict.fromkeys(load_retired())]
    return {"people": out, "retired": retired, "albums": mine, "previews": preview_status(all_links),
            "store": store_state("albums"),
            "links": {"total": len(all_links), "download": sum(bool(x.get("allowDownload")) for x in all_links)},
            "searchAlbums": sorted(load_search_albums()),  # Badge «Suche» (1.0.127)
            "sources": [{"id": x["id"], "name": x["name"]} for x in srcs] if len(srcs) > 1 else [],
            "sourcesPending": _src_job["running"]}


def share_album(code, album_id, allow_download=False, opts=None, links=None, album=None, quiet=False):
    """Immich-Album mit einem Kontakt oder einer Gruppe teilen: Link <Code>-<album-slug>, erscheint auf der Übersicht.
    links (aus shared_now), album: schon geladen, links wird nachgeführt; quiet (Sammelaktion): ohne Protokolleintrag."""
    if code not in known_codes():
        raise ValueError("Unbekannter Kontakt oder unbekannte Gruppe")
    rec = person_rec(code)
    if rec.get("off"):
        raise ValueError(f"'{person_name(code)}' ist deaktiviert – zuerst reaktivieren")
    album = album or api("GET", f"/albums/{check_id(album_id)}")
    links = shared_now() if links is None else links
    mine = tuple(c + "-" for c in recipient_codes(code))
    same = next((x for x in links if x["live"] and x["albumId"] == album["id"] and x["slug"].startswith(mine)), None)
    if same:
        return {"url": f"{SHARE_URL}/s/{urllib.parse.quote(same['slug'])}", "new": False}
    slug = new_slug(code, album.get("albumName", ""), links)
    opts = {"allowDownload": allow_download} if opts is None else dict(opts)
    if rec.get("pw"):  # Passwort der Person gilt für alle ihre Links (1.0.109)
        opts["password"] = rec["pw"]
    body = link_options(opts)
    frm = body.get("_validFrom", "")
    post = {"type": "ALBUM", "albumId": album["id"], "slug": slug, **body, "description": album.get("albumName", "")}
    r = post_link(post)  # nimmt _validFrom heraus und setzt dann die Sperre als Ablauf
    links.append({"slug": slug, "albumId": album["id"], "live": True})
    remember_link({**post, "id": r["id"]}, album)
    if not quiet:
        act(f"Link für '{album.get('albumName', '')}' erstellt für '{load_rcpt().get(code) or code[:3] + '…'}'{valid_note(frm)}",
            load_rcpt().get(code) or "")
    return {"url": f"{SHARE_URL}/s/{urllib.parse.quote(slug)}", "new": True}


def connect_people():
    """Für Immich Mosaik: Personen mit den Alben, die mit ihnen geteilt sind. Statt des Codes nur die Kennung."""
    names, links, pics = load_rcpt(), album_links(fresh=True), load_pics()
    by_slug, out = {x["slug"]: x for x in links}, []
    for code, c in known_codes().items():
        slugs = [sl for _, sl in c["albums"]] + [x["slug"] for x in links if x["slug"].startswith(code + "-")]
        albums = {by_slug[sl]["albumId"]: by_slug[sl] for sl in slugs if sl in by_slug and by_slug[sl]["albumId"]}
        out.append({"id": code_id(code), "name": person_label(code, c, names), "pic": pic_url(pics.get(code, {})),
                    "albums": [{"id": a, "name": x["name"], "count": x["count"]} for a, x in albums.items()]})
    out.sort(key=lambda x: x["name"].lower())
    return {"people": out}


def connect_share(cid, album_id, allow_download=False):
    """Für Immich Mosaik: Album mit einer Person teilen, wie im Reiter Teilen. Es erscheint auf ihrer Übersicht."""
    code = next((c for c in known_codes() if code_id(c) == cid), None)
    if not code:
        raise ValueError("Diese Person gibt es in Smart Albums nicht mehr")
    link = new_links(album_id, [code], opts={"allowDownload": bool(allow_download)})["links"][0]
    return {"url": link["url"], "new": link["new"], "overview": ov_url(code)}


def connect_unshare(album_id):
    """Für Immich Mosaik: Alle Links eines Albums löschen, bevor Mosaik das Album löscht."""
    check_id(album_id)
    links = [x for x in api("GET", "/shared-links") if ((x.get("album") or {}).get("id") or x.get("albumId")) == album_id]
    for x in links:
        api("DELETE", f"/shared-links/{x['id']}")
        PREVIEW.forget(x["id"])
    if links:
        act(f"{len(links)} Links eines Mosaik-Albums gelöscht")
        album_links(fresh=True)
    return {"removed": len(links)}


def set_download(on, link_ids=None, job=None):
    """Download bei öffentlichen Links ein-/ausschalten – bei den genannten oder (None) bei allen.
    Den Slug immer mitschicken, sonst setzt Immich ihn beim Ändern zurück. job: Fortschritt."""
    done, errors, names = set(), job["errors"] if job else [], {}
    todo = [x for x in api("GET", "/shared-links")
            if (link_ids is None or x["id"] in link_ids) and bool(x.get("allowDownload")) != on]
    if job:
        job["total"] = len(todo)
    for x in todo:
        if job:
            job["done"] += 1
        body = {"allowDownload": on, **({"slug": x["slug"]} if x.get("slug") else {})}
        try:
            api("PATCH", f"/shared-links/{x['id']}", body)
            done.add(x["id"])
            nm = (x.get("album") or {}).get("albumName") or x.get("description") or "Link"
            names[nm] = names.get(nm, 0) + 1
        except ImmichError as e:
            errors.append(f"{(x.get('album') or {}).get('albumName') or x.get('description') or 'Link'}: {e}")
    if done:
        # Smart Albums merken sich die Einstellung ihres Links – sonst stellt der Dialog sie zurück
        with defs_lock:
            defs = load_defs()
            for d in defs:
                if (d.get("shareLink") or {}).get("id") in done:
                    d["shareLink"]["allowDownload"] = on
            save_defs(defs)
        album_links(fresh=True)
        # Pro Album ein Eintrag (1.0.101), damit die Suche im Protokoll das Album findet
        for nm, k in sorted(names.items(), key=lambda t: t[0].lower()):
            act(f"Download {'erlaubt' if on else 'gesperrt'}: '{nm}' ({k} {'Link' if k == 1 else 'Links'})")
        act(f"Download {'erlaubt' if on else 'gesperrt'} bei {len(done)} Links in {len(names)} Alben: {name_list(names)}")
    return {"changed": len(done), "errors": errors}


# Alle Links: dauert bei Hunderten Links länger als der Proxy wartet (504) – darum im Hintergrund
_dl_job = {"running": False, "on": False, "total": 0, "done": 0, "changed": 0, "errors": []}
_dl_lock = threading.Lock()


def start_download_all(on, link_ids=None):
    with _dl_lock:
        if _dl_job["running"]:
            raise ValueError("Läuft bereits")
        _dl_job.update(running=True, on=on, total=0, done=0, changed=0, errors=[])

    def run():
        try:
            _dl_job["changed"] = set_download(on, link_ids, _dl_job)["changed"]
        except Exception as e:  # noqa: BLE001 – im Status melden statt still abbrechen
            _dl_job["errors"].append(str(e))
            log(f"Download bei allen Links: {e}")
        finally:
            _dl_job["running"] = False
    threading.Thread(target=run, daemon=True).start()
    return dict(_dl_job)


# ------------------------------------------------------------ Quellen eines Albums (1.0.144, docs/konzept-tag-manager-quellen.md TQ5)
SOURCES_FILE = os.path.join(DATA_DIR, "album_sources.json")
UPLOAD_SOURCE = "upload"  # alles ausserhalb der Libraries (Handy-Upload)
_src = {"at": 0, "list": None, "cache": None}
_src_job = {"running": False, "total": 0, "done": 0, "errors": []}
_src_lock = threading.Lock()


def source_list(fresh=False):
    """Quellen: externe Libraries (Name, Importpfade) aus Immich, sonst SOURCE_PATHS; dazu «Hochgeladen».
    Ohne Library gibt es keine Quellen (leere Liste), dann auch keinen Filter."""
    if not SOURCES_ON:
        return []
    if _src["list"] is not None and not fresh and time.time() - _src["at"] < 600:
        return _src["list"]
    out = []
    try:
        out = [{"id": lb["id"], "name": lb.get("name") or lb["id"],
                "paths": [p.rstrip("/") + "/" for p in lb.get("importPaths") or [] if p]} for lb in api("GET", "/libraries")]
    except Exception as e:  # noqa: BLE001 – z. B. Key ohne library.read: dann SOURCE_PATHS
        if not SOURCE_PATHS:
            log(f"Quellen: Libraries nicht lesbar ({e}), SOURCE_PATHS setzen")
    if not out and SOURCE_PATHS:
        for part in SOURCE_PATHS.split(";"):
            name, _, paths = part.partition("=")
            if name.strip() and paths.strip():
                out.append({"id": "p:" + name.strip(), "name": name.strip(),
                            "paths": [p.strip().rstrip("/") + "/" for p in paths.split(",") if p.strip()]})
    out = [x for x in out if x["paths"]]
    if out:
        out.append({"id": UPLOAD_SOURCE, "name": "Hochgeladen", "paths": []})
    _src.update(at=time.time(), list=out)
    return out


def source_of_path(path, srcs):
    """Quelle eines Fotos: die Library mit dem längsten passenden Importpfad, sonst «Hochgeladen»."""
    best, n = UPLOAD_SOURCE, 0
    for s in srcs:
        for p in s["paths"]:
            if len(p) > n and path.startswith(p):
                best, n = s["id"], len(p)
    return best


def album_source_ids(album_id, srcs):
    """Quellen der Fotos eines Albums (sortiert). Schnell: pro Library eine Frage mit size 1 (gibt es ein Foto
    aus dieser Library?). Jeder Treffer wird am Pfad nachgeprüft; passt er nicht, kennt Immich den Filter
    nicht, dann für immer der langsame Weg (alle Fotos durchblättern)."""
    if _src.get("fast", True) and all(not s["id"].startswith("p:") for s in srcs):
        try:
            return _album_sources_fast(album_id, srcs)
        except (ImmichError, ValueError) as e:
            if isinstance(e, ImmichError) and e.status not in (400, 422):
                raise  # Netz oder Rechte: Album als Fehler melden, schneller Weg bleibt
            _src["fast"] = False
            log(f"Quellen: schneller Weg geht nicht ({e}), blättere alle Fotos durch")
    return _album_sources_paged(album_id, srcs)


def _album_sources_fast(album_id, srcs):
    seen, hits = set(), 0
    for s in srcs:
        f = {"albumIds": {"any": [album_id]}, "trashedAt": {"eq": None},
             "libraryId": {"eq": None if s["id"] == UPLOAD_SOURCE else s["id"]}}
        items = api("POST", "/search/metadata", {"filter": f, "size": 1, "withExif": False}).get("assets", {}).get("items", [])
        for a in items:
            got = source_of_path(a.get("originalPath") or "", srcs)
            if got != s["id"]:
                raise ValueError(f"Filter libraryId liefert {got} statt {s['id']}")
            seen.add(got)
            hits += 1
    if not hits:  # leeres Album oder Filter findet nichts: einmal ohne Filter nachsehen
        probe = api("POST", "/search/metadata", {"filter": {"albumIds": {"any": [album_id]}, "trashedAt": {"eq": None}},
                                                 "size": 1, "withExif": False}).get("assets", {}).get("items", [])
        if probe:
            raise ValueError("Filter libraryId findet nichts")
    return sorted(seen)


def _album_sources_paged(album_id, srcs):
    seen, cursor = set(), None
    while True:
        body = {"filter": {"albumIds": {"any": [album_id]}, "trashedAt": {"eq": None}}, "size": 1000, "withExif": False}
        if cursor:
            body["cursor"] = cursor
        assets = api("POST", "/search/metadata", body).get("assets", {})
        seen.update(source_of_path(a.get("originalPath") or "", srcs) for a in assets.get("items", []))
        cursor = assets.get("nextCursor")
        if not cursor or len(seen) >= len(srcs):
            return sorted(seen)


def _src_cache(srcs):
    """Zwischenspeicher {Album-ID: {"u": Stand, "s": [Quellen]}}; neu, wenn sich die Quellen (Pfade) geändert haben."""
    sig = hashlib.sha1(json.dumps([[s["id"], s["paths"]] for s in srcs]).encode()).hexdigest()[:12]
    c = _src["cache"]
    if c is None:
        c = load_json_file(SOURCES_FILE)
    if c.get("sig") != sig:
        c = {"sig": sig, "albums": {}}
    _src["cache"] = c
    return c


def _src_save():
    tmp = SOURCES_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(_src["cache"], f, ensure_ascii=False)
    os.replace(tmp, SOURCES_FILE)


def album_sources(albums):
    """Quellen der Alben aus dem Zwischenspeicher. albums: {ID: Stand (updatedAt|assetCount)}.
    Fehlende oder geänderte rechnet ein Hintergrundlauf; bis dahin fehlen sie in der Antwort."""
    srcs = source_list()
    if len(srcs) < 2:
        return {}
    with _src_lock:
        c = _src_cache(srcs)["albums"]
        known = {a: c[a]["s"] for a, u in albums.items() if a in c and c[a].get("u") == u}
    todo = {a: u for a, u in albums.items() if a not in known}
    if todo:
        start_sources(todo, srcs)
    return known


def start_sources(todo, srcs):
    with _src_lock:
        if _src_job["running"]:
            return
        _src_job.update(running=True, total=len(todo), done=0, errors=[])

    def run():
        try:
            for n, (aid, u) in enumerate(todo.items(), 1):
                try:
                    s = album_source_ids(aid, srcs)
                    with _src_lock:
                        _src["cache"]["albums"][aid] = {"u": u, "s": s}
                except ImmichError as e:
                    _src_job["errors"].append(f"{aid}: {e}")
                _src_job["done"] = n
                if n % 25 == 0:
                    with _src_lock:
                        _src_save()
            with _src_lock:
                ids = set(todo) | set(_src["cache"]["albums"])
                _src_save()
            log(f"Quellen: {len(todo)} Alben neu berechnet ({len(ids)} bekannt)")
        except Exception as e:  # noqa: BLE001 – im Status melden statt still abbrechen
            _src_job["errors"].append(str(e))
            log(f"Quellen: {e}")
        finally:
            _src_job["running"] = False
    threading.Thread(target=run, daemon=True).start()


def album_stand(a):
    """Stand eines Albums für den Zwischenspeicher: ändert sich, wenn Fotos dazukommen oder wegfallen."""
    return f"{a.get('updatedAt') or ''}|{a.get('assetCount', 0)}"


def sources_state():
    """GET /api/sources: Quellen, Quellen pro Album, Fortschritt des Hintergrundlaufs."""
    srcs = source_list()
    alb = {a["id"]: album_stand(a) for a in albums_shown()}
    return {"sources": [{"id": s["id"], "name": s["name"]} for s in srcs] if len(srcs) > 1 else [],
            "albums": album_sources(alb), **{k: (list(v) if k == "errors" else v) for k, v in _src_job.items()}}


# ------------------------------------------------------------ Ordnerstruktur (1.0.147, docs/konzept-smart-album-typen.md §8)
# Ordner der externen Bibliotheken: GET /view/folder/unique-paths (alle Ordner mit Fotos), GET /view/folder?path= (Fotos
# genau eines Ordners). Ein Hintergrundlauf liest jeden Ordner einmal (10 min zwischengespeichert), daraus Anzahl, Zeitraum
# und Titelbilder je Ordner mit allen Unterordnern. Nur in der Verwaltung, nie öffentlich.
FOLDER_TTL = 3600  # danach liest ein neuer Lauf nach; bis er fertig ist, gilt der alte Stand (1.0.148)
FOLDER_WORKERS = 6  # Ordner gleichzeitig lesen (1.0.148: nacheinander dauerte es bei 2'400 Ordnern ~20 min)
FOLDER_FILE = os.path.join(DATA_DIR, "folder_cache.json")  # letzter Stand, damit nach einem Neustart nicht alles fehlt
_fdir = {"at": 0, "roots": [], "dirs": {}, "running": False, "done": 0, "total": 0, "errors": []}
_fold_lock = threading.Lock()


def _folder_load():
    """Gemerkter Stand nach dem Start; gilt als veraltet, der erste Abruf liest im Hintergrund nach."""
    try:
        d = load_json_file(FOLDER_FILE)
    except (OSError, ValueError):
        return
    if isinstance(d.get("dirs"), dict):
        _fdir.update(roots=d.get("roots") or [], dirs=d["dirs"], at=0)


def _folder_save(roots, dirs):
    try:
        tmp = FOLDER_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"roots": roots, "dirs": dirs}, f, separators=(",", ":"))
        os.replace(tmp, FOLDER_FILE)
    except OSError as e:
        log(f"Ordner: Stand nicht gespeichert: {e}")


def folder_roots():
    """Importpfade der Bibliotheken als Wurzeln: [{"id", "name", "path"}] (Pfad ohne «/» am Ende)."""
    return [{"id": s["id"], "name": s["name"], "path": p.rstrip("/")}
            for s in source_list() if s["id"] != UPLOAD_SOURCE for p in s["paths"] if p.rstrip("/")]


def folders_on():
    return bool(SOURCES_ON and folder_roots())


def folder_assets(path):
    """Fotos genau eines Ordners als [[ID, Tag]] nach Datum, ohne Papierkorb und gesperrte."""
    out = []
    for a in api("GET", "/view/folder?" + urllib.parse.urlencode({"path": path})) or []:
        if a.get("isTrashed") or a.get("isOffline") or a.get("visibility") in ("hidden", "locked"):
            continue
        if (a.get("originalPath") or "").rsplit("/", 1)[0] != path:
            continue
        out.append([a["id"], (a.get("localDateTime") or a.get("fileCreatedAt") or "")[:10]])
    return sorted(out, key=lambda x: (x[1], x[0]))


def folder_tree_paths(roots):
    """Alle Ordner unter den Wurzeln, auch die ohne eigene Fotos (Zwischenebenen), sortiert."""
    pre = [r["path"] + "/" for r in roots]
    seen = {r["path"] for r in roots}
    for p in api("GET", "/view/folder/unique-paths") or []:
        p = (p or "").rstrip("/")
        root = max((r for r in pre if p.startswith(r)), key=len, default=None)
        if not root:
            continue
        while len(p) >= len(root) and p not in seen:
            seen.add(p)
            p = p.rsplit("/", 1)[0]
    return sorted(seen)


def folder_index(fresh=False):
    """Stand der Ordner; startet den Hintergrundlauf, wenn er fehlt oder älter als FOLDER_TTL ist."""
    with _fold_lock:
        stale = fresh or time.time() - _fdir["at"] > FOLDER_TTL
        if stale and not _fdir["running"]:
            _fdir.update(running=True, done=0, total=0, errors=[])
            threading.Thread(target=_folder_run, daemon=True).start()
        return _fdir


def _folder_run():
    try:
        roots = folder_roots()
        paths = folder_tree_paths(roots)
        _fdir["total"] = len(paths)
        dirs = {}

        def one(p):
            try:
                return p, folder_assets(p)
            except ImmichError as e:
                _fdir["errors"].append(f"{p}: {e}"[:300])
                return p, _fdir["dirs"].get(p) or []
        with concurrent.futures.ThreadPoolExecutor(FOLDER_WORKERS) as ex:
            for n, (p, v) in enumerate(ex.map(one, paths), 1):
                dirs[p] = v
                _fdir["done"] = n
                if n % 50 == 0:
                    with _fold_lock:
                        _fdir["dirs"] = {**_fdir["dirs"], **dirs}
        with _fold_lock:
            _fdir.update(roots=roots, dirs=dirs, at=time.time())
        _folder_save(roots, dirs)
    except Exception as e:  # noqa: BLE001 – Lauf darf den Dienst nicht stören
        _fdir["errors"].append(str(e)[:300])
        log(f"Ordner: {e}")
    finally:
        _fdir["running"] = False


def folder_albums():
    """Smart-Alben mit Ordner-Baustein (nicht im «ohne»): {Pfad: [{"id", "name", "albumId", "sub"}]}."""
    out = {}
    for d in load_defs():
        for n, neg in rule_leaves(rule_tree(d)):
            if "folder" in n and not neg:
                out.setdefault(n["folder"]["path"], []).append(
                    {"id": d["id"], "name": d["name"], "albumId": d.get("albumId") or "", "sub": n["folder"].get("sub", True)})
    return out


def folder_summary(path, dirs, paths):
    """Kachel eines Ordners: Anzahl mit Unterordnern, Zeitraum, drei Titelbilder (eigene zuerst), Anzahl Unterordner."""
    pre = path + "/"
    below = [p for p in paths if p.startswith(pre)]
    own = dirs.get(path) or []
    rest = [x for p in below for x in dirs.get(p) or []]
    days = [x[1] for x in own + rest if x[1]]
    thumbs = [x[0] for x in (own[-3:][::-1] + sorted(rest, key=lambda x: x[1], reverse=True)[:3])][:3]
    return {"path": path, "name": path.rsplit("/", 1)[-1], "count": len(own) + len(rest), "own": len(own),
            "from": min(days) if days else "", "to": max(days) if days else "", "thumbs": thumbs,
            "subs": sum(1 for p in below if "/" not in p[len(pre):])}


def folders_state():
    """GET /api/folders: Wurzeln, alle Ordner mit Anzahl (eigene und mit Unterordnern), Smart-Alben je Ordner, Fortschritt."""
    f = folder_index()
    with _fold_lock:
        roots, dirs = list(f["roots"]) or folder_roots(), dict(f["dirs"])
    paths = sorted(set(dirs) | {r["path"] for r in roots})
    tot = {p: len(dirs.get(p) or []) for p in paths}
    rootset = {r["path"] for r in roots}
    for p in sorted(paths, key=lambda x: -x.count("/")):
        par = p.rsplit("/", 1)[0]
        if par in tot and p not in rootset:
            tot[par] += tot[p]
    return {"roots": roots, "folders": [{"path": p, "own": len(dirs.get(p) or []), "count": tot[p]} for p in paths],
            "albums": folder_albums(), "running": f["running"], "done": f["done"], "total": f["total"],
            "errors": list(f["errors"])}


def folder_view(path, sub=False):
    """GET /api/folder: Unterordner als Kacheln und die Fotos der Ebene (sub: alle darunter), neueste zuerst."""
    path = clean_folder({"path": path})["path"]
    roots = [r for r in folder_roots() if path == r["path"] or path.startswith(r["path"] + "/")]
    if not roots:
        raise ValueError("Ordner liegt in keiner Bibliothek")
    f = folder_index()
    with _fold_lock:
        dirs = dict(f["dirs"])
    if path not in dirs:
        try:
            dirs[path] = folder_assets(path)
        except ImmichError as e:
            if not is_not_found(e):
                raise
            dirs[path] = []
    paths = sorted(dirs)
    pre = path + "/"
    kids = sorted({pre + p[len(pre):].split("/", 1)[0] for p in paths if p.startswith(pre)}, key=str.lower)
    photos = list(dirs.get(path) or [])
    if sub:
        photos += [x for p in paths if p.startswith(pre) for x in dirs.get(p) or []]
    photos.sort(key=lambda x: (x[1], x[0]), reverse=True)
    days = [x[1] for x in photos if x[1]]
    return {"path": path, "sub": bool(sub), "root": max(roots, key=lambda r: len(r["path"])),
            "folders": [folder_summary(k, dirs, paths) for k in kids], "ids": [x[0] for x in photos], "count": len(photos),
            "from": min(days) if days else "", "to": max(days) if days else "",
            "albums": folder_albums().get(path, []), "running": f["running"]}


_afold = {}  # Album-ID -> (Zeit, Fotos [[ID, Pfad, Tag, aus Library]])


def album_folder_assets(album_id):
    hit = _afold.get(album_id)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    out, cursor = [], None
    while True:
        body = {"filter": {"albumIds": {"any": [album_id]}, "trashedAt": {"eq": None}}, "size": 1000, "withExif": False}
        if cursor:
            body["cursor"] = cursor
        assets = api("POST", "/search/metadata", body).get("assets", {})
        out += [[a["id"], a.get("originalPath") or "", (a.get("localDateTime") or "")[:10], bool(a.get("libraryId"))]
                for a in assets.get("items", [])]
        cursor = assets.get("nextCursor")
        if not cursor:
            break
    if len(_afold) > 50:
        _afold.clear()
    _afold[album_id] = (time.time(), out)
    return out


def album_folders(album_id, rel="", other=False):
    """GET /api/album-folders: Album nach Ordnern (Kachelansicht, §8). Album-Ordner = Ordner der Regel (Typ «Ordner»),
    sonst der gemeinsame Anfang der Pfade aller Library-Fotos (wie lib_roots). Fotos ausserhalb = «Weitere Fotos»."""
    album_id = check_id(album_id)
    assets = album_folder_assets(album_id)
    d = next((x for x in load_defs() if x.get("albumId") == album_id), None)
    fl = sorted({n["folder"]["path"] for n, neg in rule_leaves(rule_tree(d)) if "folder" in n and not neg}) if d else []
    roots = [r["path"] + "/" for r in folder_roots()]
    lib = [a for a in assets if a[1].startswith(tuple(roots))] if roots else [
        a for a in assets if a[3] or (a[1].startswith("/") and "/upload/" not in a[1] and not a[1].startswith(("/data/", "/usr/src/app/")))]
    if len(fl) == 1:
        base = fl[0]
    elif lib:
        dirs = sorted({a[1].rsplit("/", 1)[0] for a in lib})
        base = posixpath.commonpath(dirs) if len(dirs) > 1 else dirs[0]
    else:
        base = ""
    base = "" if base == "/" else base
    inside = [a for a in assets if base and a[1].startswith(base + "/")]
    outside = [a for a in assets if not (base and a[1].startswith(base + "/"))]

    def summ(items):
        days = [a[2] for a in items if a[2]]
        return {"count": len(items), "from": min(days) if days else "", "to": max(days) if days else "",
                "thumbs": [a[0] for a in sorted(items, key=lambda a: a[2], reverse=True)[:3]]}
    rel = "/".join(x for x in (rel or "").split("/") if x and x not in (".", ".."))
    kids, level = {}, []
    if other or not base:
        level = list(outside)
    else:
        pre = base + "/" + (rel + "/" if rel else "")
        for a in inside:
            if a[1].startswith(pre):
                tail = a[1][len(pre):]
                if "/" in tail:
                    kids.setdefault(tail.split("/", 1)[0], []).append((a, tail.split("/", 1)[1]))
                else:
                    level.append(a)
    folders = [{"rel": (rel + "/" if rel else "") + k, "name": k, "subs": len({t.split("/", 1)[0] for _, t in v if "/" in t}),
                **summ([a for a, _ in v])} for k, v in sorted(kids.items(), key=lambda kv: kv[0].lower())]
    level.sort(key=lambda a: (a[2], a[0]), reverse=True)
    return {"base": base.rsplit("/", 1)[-1] if base else "", "rel": "" if other else rel, "other": bool(other and base),
            "folders": folders, "ids": [a[0] for a in level], "count": len(level), "total": len(assets),
            "outside": summ(outside) if outside and base and not other and not rel else None}


# ------------------------------------------------------------ Tag-Verwaltung (1.0.144, docs/konzept-tag-manager-quellen.md TQ1–TQ4)
# Baum über die «/» im Namen, Anzahl Fotos im Hintergrund (Suche mit tagIds, 10 min zwischengespeichert),
# anlegen/umbenennen/Farbe/löschen, Setzen und Entfernen für Alben oder eine Quelle als Hintergrund-Job (Pakete zu 500).
TAG_COUNTS_FILE = os.path.join(DATA_DIR, "tag_counts.json")


class TagDenied(Exception):
    """Key ohne Tag-Recht: 403."""


class TagMissing(Exception):
    """Tag oder Quelle gibt es nicht: 404."""


TAG_CHUNK = 500
TAG_COUNT_AGE = 600
HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_tagc = {"counts": None, "running": False}  # counts: {Tag-ID: {"n": Anzahl, "at": Zeit}}
_tagr = {"at": 0, "read": True, "write": True}
_tag_job = {"running": False, "tag": "", "name": "", "mode": "", "dry": False, "phase": "", "photos": 0, "have": 0,
            "total": 0, "done": 0, "changed": 0, "errors": [], "where": "", "started": "", "finished": ""}
_tag_lock = threading.Lock()


def tag_rights(fresh=False):
    """Darf der Key Tags lesen und schreiben? Lesen: GET /tags (401/403 = nein). Schreiben: Rechte aus
    GET /api-keys/me, wenn Immich sie nennt; sonst ja, bis Immich ein Schreiben mit 403 ablehnt. 10 min gemerkt."""
    if not TAGS_ON:
        return {"read": False, "write": False}
    if fresh or time.time() - _tagr["at"] > 600:
        read, write = True, _tagr["write"]
        try:
            api("GET", "/tags")
        except ImmichError as e:
            read = e.status not in (401, 403)
        except Exception:  # noqa: BLE001 – Immich nicht erreichbar: Bereich zeigen, Fehler kommt beim Laden
            pass
        try:
            perms = set((api("GET", "/api-keys/me") or {}).get("permissions") or [])
            if perms:
                write = "all" in perms or {"tag.create", "tag.update", "tag.delete", "tag.asset"} <= perms
        except Exception:  # noqa: BLE001 – ältere Immich oder anderes Recht: beim ersten Schreiben merken
            pass
        _tagr.update(at=time.time(), read=read, write=read and write)
    return {"read": _tagr["read"], "write": _tagr["write"]}


def _tag_write(method, path, body=None):
    """Schreiben an Immich; 403 heisst: der Key darf Tags nicht ändern, dann ist der Bereich nur lesbar."""
    try:
        return api(method, path, body)
    except ImmichError as e:
        if e.status == 403:
            _tagr.update(write=False, at=time.time())
            raise ValueError("Der API-Key darf Tags nicht ändern (Rechte tag.create, tag.update, tag.delete, tag.asset)") from e
        raise


def _tag_counts():
    c = _tagc["counts"]
    if c is None:
        c = _tagc["counts"] = load_json_file(TAG_COUNTS_FILE) or {}
    return c


def _tag_counts_save():
    tmp = TAG_COUNTS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(_tag_counts(), f)
    os.replace(tmp, TAG_COUNTS_FILE)


def tag_ids(tid):
    """Fotos mit dem Tag (ohne Papierkorb). Immich zählt Fotos eines Unter-Tags beim Eltern-Tag mit."""
    return search_ids({"tagIds": {"any": [tid]}, "trashedAt": {"eq": None}})


def start_tag_counts(ids):
    with _tag_lock:
        if _tagc["running"]:
            return
        _tagc["running"] = True

    def run():
        try:
            for tid in ids:
                try:
                    n = len(tag_ids(tid))
                except ImmichError as e:
                    log(f"Tags: Anzahl für {tid} nicht lesbar ({e})")
                    continue
                with _tag_lock:
                    _tag_counts()[tid] = {"n": n, "at": time.time()}
            with _tag_lock:
                _tag_counts_save()
        except Exception as e:  # noqa: BLE001
            log(f"Tags: Zählen abgebrochen ({e})")
        finally:
            _tagc["running"] = False
    threading.Thread(target=run, daemon=True).start()


def tag_all():
    return api("GET", "/tags")


def tag_find(tid):
    t = next((x for x in tag_all() if x["id"] == tid), None)
    if not t:
        raise TagMissing("Tag nicht gefunden")
    return t


def tag_photos(tid, cursor=None):
    """Eine Seite Fotos eines Tags (Panel «Fotos» in der Tag-Verwaltung). Wie Immich mit den Unter-Tags."""
    body = {"filter": {"tagIds": {"any": [check_id(tid)]}}, "size": 120, "withExif": False}
    if cursor:
        body["cursor"] = cursor
    assets = api("POST", "/search/metadata", body).get("assets", {})
    return {"ids": [a["id"] for a in assets.get("items", [])], "next": assets.get("nextCursor")}


def asset_info(aid):
    """GET /api/assets/{id}/info: Angaben zu einem Foto wie das «i» in Immich (Datei, Aufnahme, Ort, Tags, Personen, Alben)."""
    a = api("GET", f"/assets/{check_id(aid)}")
    x = a.get("exifInfo") or {}
    srcs = source_list()
    sid = source_of_path(a.get("originalPath") or "", srcs)
    src = "Hochgeladen" if sid == UPLOAD_SOURCE else next((s["name"] for s in srcs if s["id"] == sid), "")
    try:  # Alben mit diesem Foto; ohne album.read bleibt die Liste leer
        albums = [{"id": b["id"], "name": b.get("albumName") or ""} for b in api("GET", f"/albums?assetId={a['id']}")]
    except ImmichError:
        albums = None
    keep = ("make", "model", "lensModel", "fNumber", "exposureTime", "iso", "focalLength", "exifImageWidth", "exifImageHeight",
            "fileSizeInByte", "dateTimeOriginal", "timeZone", "city", "state", "country", "latitude", "longitude", "description", "rating")
    return {
        "id": a["id"], "name": a.get("originalFileName") or (a.get("originalPath") or "").rsplit("/", 1)[-1],
        "path": a.get("originalPath") or "", "type": a.get("type") or "IMAGE", "source": src,
        "taken": a.get("localDateTime") or a.get("fileCreatedAt") or "", "duration": a.get("duration") or "",
        "favorite": bool(a.get("isFavorite")), "archived": bool(a.get("isArchived")) or a.get("visibility") == "archive",
        "width": a.get("width") or x.get("exifImageWidth"), "height": a.get("height") or x.get("exifImageHeight"),
        "exif": {k: x[k] for k in keep if x.get(k) not in (None, "")},
        "tags": [{"id": t["id"], "value": tag_value(t), "color": t.get("color") or ""} for t in a.get("tags") or []],
        "people": [{"id": pp["id"], "name": pp.get("name") or ""} for pp in a.get("people") or []],
        "albums": albums,
    }


def tag_value(t):
    return t.get("value") or t.get("name") or ""


def tags_state(fresh=False):
    """GET /api/tags: alle Tags (Wert = ganzer Pfad), Anzahl Fotos (null, solange gezählt wird), Abzeichen Galerie.
    fresh: Rechte neu fragen (Knopf «Neu laden»)."""
    r = tag_rights(fresh)
    if not r["read"]:
        raise TagDenied("Der API-Key darf keine Tags lesen (Recht tag.read)")
    try:
        tags = tag_all()
    except ImmichError as e:
        if e.status in (401, 403):
            _tagr.update(read=False, write=False, at=time.time())
            raise TagDenied("Der API-Key darf keine Tags lesen (Recht tag.read)") from e
        raise
    priv = set(GALLERY.private_tag()) if tags else set()
    now, cnt, old = time.time(), _tag_counts(), []
    out = []
    for t in tags:
        c = cnt.get(t["id"])
        if not c or now - c.get("at", 0) > TAG_COUNT_AGE:
            old.append(t["id"])
        out.append({"id": t["id"], "value": tag_value(t), "name": t.get("name") or tag_value(t).rsplit("/", 1)[-1],
                    "color": t.get("color") or "", "parent": t.get("parentId") or "", "updated": t.get("updatedAt") or "",
                    "count": c["n"] if c else None, "gallery": t["id"] in priv})
    if old:
        start_tag_counts(old)
    out.sort(key=lambda x: x["value"].lower())
    return {"tags": out, "counting": bool(old) or _tagc["running"], "write": r["write"]}


def _tag_color(c):
    c = (c or "").strip()
    if c and not HEX_RE.match(c):
        raise ValueError("Farbe als #rrggbb oder leer")
    return c.lower()


def tag_create(b):
    """POST /api/tags: Name auch mit «/» (die Eltern legt Immich an), Farbe optional."""
    parts = [p.strip() for p in str(b.get("name") or "").split("/")]
    if not parts or any(not p for p in parts):
        raise ValueError("Name fehlt (Teile mit / trennen, keiner leer)")
    value, color = "/".join(parts), _tag_color(b.get("color"))
    if any(tag_value(t).lower() == value.lower() for t in tag_all()):
        raise ValueError(f"Tag «{value}» gibt es schon")
    r = _tag_write("PUT", "/tags", {"tags": [value]})
    t = next((x for x in r or [] if tag_value(x) == value), None)
    if not t:
        raise ValueError("Immich hat den Tag nicht angelegt")
    if color:
        t = _tag_write("PUT", f"/tags/{t['id']}", {"color": color})
    with _tag_lock:
        _tag_counts()[t["id"]] = {"n": 0, "at": time.time()}
    act(f"Tag «{value}» angelegt" + (f", Farbe {color}" if color else ""))
    return {"id": t["id"], "value": value}


def tag_update(tid, b):
    """PUT /api/tags/{id}: neuer letzter Teil des Namens und/oder Farbe ("" = keine)."""
    t = tag_find(check_id(tid))
    old, body = tag_value(t), {}
    if "name" in b:
        n = str(b.get("name") or "").strip()
        if not n or "/" in n:
            raise ValueError("Neuer Name ohne / und nicht leer")
        if n != t.get("name"):
            new = old.rsplit("/", 1)[0] + "/" + n if "/" in old else n
            if any(tag_value(x).lower() == new.lower() and x["id"] != t["id"] for x in tag_all()):
                raise ValueError(f"Tag «{new}» gibt es schon")
            body["name"] = n
    if "color" in b:
        c = _tag_color(b.get("color"))
        if c != (t.get("color") or "").lower():
            body["color"] = c or None
    if not body:
        return {"id": t["id"], "value": old, "changed": False}
    try:
        r = _tag_write("PUT", f"/tags/{t['id']}", body)
    except ImmichError as e:
        if "name" in body and e.status in (400, 422):
            raise ValueError("Diese Immich-Version kann Tags nicht umbenennen") from e
        raise
    if "name" in body and (r or {}).get("name") != body["name"]:
        raise ValueError("Diese Immich-Version kann Tags nicht umbenennen")
    new = tag_value(r) if r else old
    what = []
    if "name" in body:
        what.append(f"umbenannt in «{new}»")
    if "color" in body:
        what.append(f"Farbe {body['color']}" if body["color"] else "ohne Farbe")
    act(f"Tag «{old}» " + ", ".join(what))
    return {"id": t["id"], "value": new, "changed": True}


def tag_delete(tid):
    """DELETE /api/tags/{id}: Immich löscht die Unter-Tags mit; die Fotos bleiben."""
    t = tag_find(check_id(tid))
    v = tag_value(t)
    subs = [tag_value(x) for x in tag_all() if tag_value(x).startswith(v + "/")]
    n = (_tag_counts().get(t["id"]) or {}).get("n")
    _tag_write("DELETE", f"/tags/{t['id']}")
    with _tag_lock:
        _tag_counts().pop(t["id"], None)
        _tag_counts_save()
    act(f"Tag «{v}» gelöscht" + (f" (war an {n:,} Fotos)".replace(",", "'") if n else "")
        + (f", mit {len(subs)} Unter-Tags" if subs else ""))
    return {"ok": True, "subs": subs}


def _ids_of_albums(albums):
    ids = set()
    for i in range(0, len(albums), 50):
        ids |= search_ids({"albumIds": {"any": albums[i:i + 50]}, "trashedAt": {"eq": None}})
    return ids


def _ids_of_source(sid):
    """Fotos einer Quelle: mit Library-Filter, jedes Foto am Pfad nachgeprüft (kennt Immich den Filter nicht, stimmt es trotzdem)."""
    srcs = source_list()
    if not any(s["id"] == sid for s in srcs):
        raise TagMissing("Quelle nicht gefunden")
    flt = {"trashedAt": {"eq": None}}
    if not sid.startswith("p:") and _src.get("fast", True):
        flt["libraryId"] = {"eq": None if sid == UPLOAD_SOURCE else sid}
    ids, cursor = set(), None
    while True:
        body = {"filter": flt, "size": 1000, "withExif": False}
        if cursor:
            body["cursor"] = cursor
        assets = api("POST", "/search/metadata", body).get("assets", {})
        ids.update(a["id"] for a in assets.get("items", []) if source_of_path(a.get("originalPath") or "", srcs) == sid)
        cursor = assets.get("nextCursor")
        if not cursor:
            return ids


def tag_apply(tid, b):
    """POST /api/tags/{id}/apply: mode set|remove, Ziel albums: [...] oder source: id; dry = nur zählen.
    Der Server rechnet die Fotos selbst aus; schon getaggte werden nicht nochmals geschickt."""
    t = tag_find(check_id(tid))
    mode = b.get("mode")
    if mode not in ("set", "remove"):
        raise ValueError("mode: set oder remove")
    albums, source = b.get("albums"), b.get("source")
    if albums is not None:
        if not (isinstance(albums, list) and albums and all(isinstance(a, str) for a in albums)):
            raise ValueError("albums: Liste von Album-IDs")
        albums = [check_id(a) for a in albums]
        where = f"{len(albums)} Alben" if len(albums) != 1 else "1 Album"
    elif isinstance(source, str) and source:
        name = next((s["name"] for s in source_list() if s["id"] == source), None)
        if name is None:
            raise TagMissing("Quelle nicht gefunden")
        where = f"Quelle «{'Hochgeladen' if source == UPLOAD_SOURCE else name}»"
    else:
        raise ValueError("Ziel fehlt: albums oder source")
    dry = bool(b.get("dry"))
    block = b.get("block", True) is not False  # Entfernen sperrt bei Smart-Tags mit diesem Ziel (C4a)
    if not dry and not tag_rights()["write"]:
        raise TagDenied("Der API-Key darf Tags nicht ändern")
    with _tag_lock:
        if _tag_job["running"]:
            raise ValueError("Es läuft schon ein Tag-Auftrag")
        _tag_job.update(running=True, tag=t["id"], name=tag_value(t), mode=mode, dry=dry, phase="count", photos=0,
                        have=0, total=0, done=0, changed=0, blocked=0, errors=[], where=where,
                        started=datetime.now().astimezone().isoformat(timespec="seconds"), finished="")  # Zeiten: Kachel Tags zeigt den Lauf nach dem Zurückkommen (1.0.146)
    v = tag_value(t)

    def run():
        try:
            ids = _ids_of_albums(albums) if albums is not None else _ids_of_source(source)
            have = tag_ids(t["id"]) & ids
            todo = sorted(ids - have) if mode == "set" else sorted(have)
            _tag_job.update(photos=len(ids), have=len(have), total=len(todo))
            if dry:
                return
            _tag_job["phase"] = "write"
            wrote = set()
            for i in range(0, len(todo), TAG_CHUNK):
                part = todo[i:i + TAG_CHUNK]
                try:
                    r = _tag_write("PUT" if mode == "set" else "DELETE", f"/tags/{t['id']}/assets", {"ids": part})
                    okids = ({x.get("id") for x in r if x.get("success")} if isinstance(r, list) else set(part))
                    _tag_job["changed"] += len(okids)
                    wrote |= okids
                except (ImmichError, ValueError) as e:
                    _tag_job["errors"].append(str(e))
                    if isinstance(e, ValueError):
                        break
                _tag_job["done"] = min(len(todo), i + TAG_CHUNK)
            if SMART_TAGS_ON and wrote:
                _tag_job["blocked"] = mark_tag_removed(t["id"], wrote, mode == "remove" and block, "remove")
            with _tag_lock:  # der Tag und seine Eltern zählen neu
                for x in tag_all():
                    if v == tag_value(x) or v.startswith(tag_value(x) + "/"):
                        _tag_counts().pop(x["id"], None)
            n = f"{_tag_job['changed']:,}".replace(",", "'")
            act(f"Tag «{v}» " + (f"an {where} gesetzt: {n} Fotos" if mode == "set" else f"bei {where} entfernt: {n} Fotos"))
        except Exception as e:  # noqa: BLE001 – im Status melden
            _tag_job["errors"].append(str(e))
            log(f"Tags: {e}")
        finally:
            _tag_job["finished"] = datetime.now().astimezone().isoformat(timespec="seconds")
            _tag_job["running"] = False
    threading.Thread(target=run, daemon=True).start()
    return tag_job()


def tag_job():
    return dict(_tag_job, errors=list(_tag_job["errors"]))


# ------------------------------------------------------------ Smart-Tags (Version C, docs/konzept-tag-manager-quellen.md C3–C9)
# tag_rules.json: [{id, name, rule, tagId, tagValue, mode "add", on, created, updated, lastRun, lastCount, lastAdded,
#                   lastBlocked, blockedCount, lastError}]. Abgleich wie «Nur ergänzen» bei Smart-Alben: have = Fotos mit dem
# Tag, Sperrliste unter «tag:<id>» in smart_tracked.json. Nimmt jemand den Tag weg und das Foto passt noch, bleibt es gesperrt.
TAG_RULES_FILE = os.path.join(DATA_DIR, "tag_rules.json")
tag_rules_lock = threading.Lock()  # Datei
stag_lock = threading.RLock()  # Abgleich und Sperrliste der Smart-Tags, nie gleichzeitig
_stag_running = set()
_stag_only = set()  # «Jetzt taggen», Speichern: der nächste Lauf nimmt nur diese Regeln (leer = alle eingeschalteten)


def stag_key(rid):
    return "tag:" + rid


def load_tag_rules():
    with tag_rules_lock:
        data = load_json_file(TAG_RULES_FILE)
    return data if isinstance(data, list) else []


def _write_tag_rules(rules):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = TAG_RULES_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rules, f, ensure_ascii=False, indent=2)
    os.replace(tmp, TAG_RULES_FILE)


def change_tag_rules(fn):
    """Liste unter Sperre lesen, mit fn(rules) ändern, speichern."""
    with tag_rules_lock:
        data = load_json_file(TAG_RULES_FILE)
        rules = data if isinstance(data, list) else []
        fn(rules)
        _write_tag_rules(rules)


def get_tag_rule(rid):
    r = next((x for x in load_tag_rules() if x["id"] == rid), None)
    if not r:
        raise TagMissing("Smart-Tag nicht gefunden")
    return r


def update_tag_rule(rid, **fields):
    change_tag_rules(lambda rules: [r.update(fields) for r in rules if r["id"] == rid])


def _under(v, u):
    """Wirkt ein Tag mit Wert v auf eine Suche nach dem Tag u? Immich findet beim Eltern-Tag die Unter-Tags mit."""
    return bool(v) and bool(u) and (v == u or v.startswith(u + "/"))


def rule_deps(rules, tags):
    """{Regel-ID: {Regeln, deren Ziel-Tag die Selektion braucht}}; ValueError bei eigenem Ziel-Tag oder Kreis."""
    val = {t["id"]: tag_value(t) for t in tags}
    deps = {}
    for r in rules:
        used = [val.get(t, "") for t in rule_refs(r["rule"])["tag"]]
        mine = val.get(r["tagId"], "")
        if any(_under(mine, u) or _under(u, mine) for u in used):
            raise ValueError(f"«{r.get('name') or mine}»: Die Selektion nennt den Ziel-Tag selbst (oder einen Eltern- oder Unter-Tag)")
        deps[r["id"]] = {o["id"] for o in rules if o["id"] != r["id"] and any(_under(val.get(o["tagId"], ""), u) for u in used)}
    state = {}
    name = {r["id"]: r.get("name") or "?" for r in rules}

    def visit(i, path):
        if state.get(i) == 1:
            raise ValueError("Smart-Tags im Kreis: " + " → ".join(name[j] for j in path[path.index(i):] + [i]))
        if state.get(i) == 2:
            return
        state[i] = 1
        for j in sorted(deps[i]):
            visit(j, path + [i])
        state[i] = 2
    for i in deps:
        visit(i, [])
    return deps


def rule_order(rules, tags):
    """Regeln so, dass jede nach denen läuft, deren Tag sie braucht."""
    deps, done, out = rule_deps(rules, tags), set(), []
    by = {r["id"]: r for r in rules}

    def add(i):
        if i in done:
            return
        done.add(i)
        for j in sorted(deps[i]):
            add(j)
        out.append(by[i])
    for r in rules:
        add(r["id"])
    return out


def clean_tag_rule(p, rid=None):
    """Formular eines Smart-Tags prüfen: Name, Ziel-Tag, Selektion (alle Bausteine in Immich vorhanden), kein Kreis."""
    tags = tag_all()
    tid = check_id(p.get("tagId") or "")
    t = next((x for x in tags if x["id"] == tid), None)
    if not t:
        raise ValueError("Ziel-Tag gibt es in Immich nicht")
    tree = clean_rule(p.get("rule") or {})
    miss = rule_missing(tree, tags)
    if miss:
        raise ValueError(" · ".join(miss))
    name = str(p.get("name") or "").strip()[:200] or tag_value(t)
    out = {"name": name, "rule": tree, "tagId": tid, "tagValue": tag_value(t), "mode": "add", "on": bool(p.get("on", True))}
    others = [r for r in load_tag_rules() if r["id"] != rid]
    rule_deps(others + [dict(out, id=rid or "_neu")], tags)
    return out


def tag_rules_state():
    """GET /api/tag-rules: alle Smart-Tags mit aktuellem Tag-Namen, Takt und ob gerade einer läuft."""
    rules = load_tag_rules()
    try:
        val = {t["id"]: tag_value(t) for t in tag_all()}
    except ImmichError:
        val = None
    out = []
    for r in rules:
        x = dict(r, running=r["id"] in _stag_running)
        if val is not None:
            x["tagMissing"] = r["tagId"] not in val
            x["tagValue"] = val.get(r["tagId"], r.get("tagValue", ""))
        out.append(x)
    return {"rules": out, "interval": JOBS.every("smarttags"), "write": tag_rights()["write"]}


def create_tag_rule(p):
    if not tag_rights()["write"]:
        raise TagDenied("Der API-Key darf Tags nicht ändern")
    r = clean_tag_rule(p)
    r.update(id=uuid.uuid4().hex[:12], created=now(), updated=now(), lastRun="", lastCount=0, lastAdded=0, lastBlocked=0,
             blockedCount=0, lastError="")
    block = clean_exclude(p.get("block"))  # «Als Smart-Tag speichern»: bei der Suche abgewählte Fotos (C2)
    change_tag_rules(lambda rules: rules.append(r))
    if block:
        with stag_lock:
            save_tracked(stag_key(r["id"]), r["tagId"], (), {i: {"at": now(), "why": "deselect"} for i in block})
        update_tag_rule(r["id"], blockedCount=len(block))
    act(f"Smart-Tag «{r['name']}» angelegt (Tag «{r['tagValue']}»)" + (f", {len(block)} Fotos gesperrt" if block else ""))
    if r["on"] and p.get("run", True):
        start_tag_rule(r["id"])
    return get_tag_rule(r["id"])


def edit_tag_rule(rid, p):
    old = get_tag_rule(rid)
    new = clean_tag_rule(p, rid)
    with stag_lock:
        if new["tagId"] != old["tagId"]:  # anderer Tag: Sperrliste galt dem alten
            save_tracked(stag_key(rid))
            new.update(blockedCount=0)
        update_tag_rule(rid, **new, updated=now())
    was, on = old.get("on", True), new["on"]
    act(f"Smart-Tag «{new['name']}» " + ("ausgeschaltet" if was and not on else "eingeschaltet" if on and not was else "bearbeitet"))
    if on and p.get("run", True):
        start_tag_rule(rid)
    return get_tag_rule(rid)


def delete_tag_rule(rid):
    r = get_tag_rule(rid)
    with stag_lock:
        change_tag_rules(lambda rules: rules.__setitem__(slice(None), [x for x in rules if x["id"] != rid]))
        save_tracked(stag_key(rid))
    act(f"Smart-Tag «{r['name']}» gelöscht (die Tags an den Fotos bleiben)")
    return {"ok": True}


def tag_rule_preview(p):
    """Vorschau-Zeile «x Treffer, davon y schon mit Tag, z gesperrt → n neu» und die erste Seite Treffer."""
    tree = clean_rule(p.get("rule") or {})
    miss = rule_missing(tree)
    if miss:
        raise ValueError(" · ".join(miss))
    _, _, order, days = search_hits({"rule": tree, "archived": True}, fresh=not p.get("cursor"))
    try:
        off = max(0, int(p.get("cursor") or 0))
    except ValueError:
        off = 0
    page = order[off:off + 200]
    out = {"ids": page, "days": {i: days[i] for i in page}, "count": len(order),
           "next": str(off + 200) if off + 200 < len(order) else None, "have": 0, "blocked": 0, "new": len(order),
           "inTag": [], "inBlocked": []}
    tid = p.get("tagId")
    if tid:
        want, have = set(order), tag_ids(check_id(tid))
        blocked = {}
        r = next((x for x in load_tag_rules() if x["id"] == p.get("id")), None)
        if r and r["tagId"] == tid:
            _, blocked = load_tracked(stag_key(r["id"]), tid)
        bl = set(blocked) - have
        out.update(have=len(want & have), blocked=len(want & bl), new=len(want - have - bl),
                   inTag=[i for i in page if i in have], inBlocked=[i for i in page if i in bl])
    return out


def _recount(tags, tids):
    """Anzahl beim Tag und seinen Eltern neu zählen lassen."""
    with _tag_lock:
        for tid in tids:
            v = next((tag_value(t) for t in tags if t["id"] == tid), "")
            for x in tags:
                if _under(v, tag_value(x)):
                    _tag_counts().pop(x["id"], None)


def sync_tag_rule(r):
    """Ein Smart-Tag abgleichen (C4): fehlende Fotos taggen, von Hand entfernte sperren. Wirft SyncStop."""
    t0 = time.time()
    tags = tag_all()
    if not any(t["id"] == r["tagId"] for t in tags):
        raise SyncStop("Tag fehlt in Immich – Tag neu anlegen und im Smart-Tag wählen")
    tree = r["rule"]
    miss = rule_missing(tree, tags)
    if miss:
        raise SyncStop(" · ".join(miss) + " – Smart-Tag bearbeiten")
    known = known_people()
    if {n["person"] for n, neg in rule_leaves(tree) if "person" in n and not neg} - set(known):
        raise SyncStop("Person nicht mehr in Immich (gelöscht oder zusammengeführt) – Smart-Tag bearbeiten")
    dead = pgroup_dead_in(tree, known)
    if dead:
        raise SyncStop("Gruppe trifft kein Foto mehr (Person in Immich gelöscht): " + ", ".join(dead)
                       + " – Gruppe bearbeiten")
    want = RuleEval(known).node(tree)
    key = stag_key(r["id"])
    with stag_lock:
        have = tag_ids(r["tagId"])
        added, blocked = load_tracked(key, r["tagId"])
        if added and not have:
            raise SyncStop(f"Der Tag hat keine Fotos mehr, Smart Albums hatte {len(added)} getaggt – zur Sicherheit nichts "
                           "gesperrt und nichts getaggt. Absicht? Dann «Gesperrt › Alle wieder zulassen».")
        stamp = now()
        blocked = {k: v for k, v in blocked.items() if k not in have}  # von Hand wieder getaggt: nicht mehr gesperrt
        gone_now = (added - have) & want  # passt nicht mehr: nur vergessen (C4a Fall 2)
        for i in gone_now:
            blocked.setdefault(i, {"at": stamp, "why": "manual"})
        add = sorted(want - have - set(blocked))
        done, errs = [], []
        for i in range(0, len(add), TAG_CHUNK):
            part = add[i:i + TAG_CHUNK]
            res = _tag_write("PUT", f"/tags/{r['tagId']}/assets", {"ids": part})
            ok = ({x.get("id") for x in res if x.get("success") or x.get("error") == "duplicate"}
                  if isinstance(res, list) else set(part))
            done += [x for x in part if x in ok]
            errs += [x for x in part if x not in ok]
        save_tracked(key, r["tagId"], (want & have) | set(done), blocked)
    if done:
        _recount(tags, [r["tagId"]])
    log(f"Smart-Tag '{r['name']}': {len(want)} Treffer, +{len(done)}" + (f", {len(gone_now)} gesperrt" if gone_now else "")
        + (f", {len(errs)} nicht getaggt" if errs else "") + f" ({time.time() - t0:.1f}s)")
    if done or gone_now:
        act(f"Smart-Tag «{r['name']}»: {len(done)} Fotos getaggt" + (f", {len(gone_now)} gesperrt" if gone_now else ""))
    return {"lastRun": now(), "lastCount": len(want), "lastAdded": len(done), "lastBlocked": len(gone_now),
            "blockedCount": len(blocked), "lastError": f"{len(errs)} Fotos liess Immich nicht taggen" if errs else ""}


def run_tag_rule(rid):
    """Abgleich, Ergebnis in die Regel; gibt die Regel danach zurück."""
    _stag_running.add(rid)
    try:
        r = next((x for x in load_tag_rules() if x["id"] == rid), None)
        if not r:
            return None
        try:
            update_tag_rule(rid, **sync_tag_rule(r))
        except SyncStop as e:
            log(f"Smart-Tag '{r['name']}' gestoppt: {e}")
            update_tag_rule(rid, lastError=str(e)[:300], lastRun=now())
        except Exception as e:  # noqa: BLE001
            log(f"Smart-Tag '{r['name']}' FEHLER: {e}")
            update_tag_rule(rid, lastError=str(e)[:300], lastRun=now())
        return next((x for x in load_tag_rules() if x["id"] == rid), None)
    finally:
        _stag_running.discard(rid)


def start_tag_rule(rid, quiet=True):
    """«Jetzt taggen» und nach dem Speichern: über den Job, damit nie zwei Läufe gleichzeitig taggen.
    Ist der Job pausiert, läuft nichts: nach dem Speichern still (quiet), «Jetzt taggen» wirft JobPaused (409)."""
    if JOBS.paused("smarttags"):
        if quiet:
            return
        raise jobmod.JobPaused("Dieser Job ist pausiert. Zuerst «Fortsetzen» wählen.")
    _stag_running.add(rid)
    _stag_only.add(rid)
    try:
        JOBS.run_now("smarttags", "von Hand")
    except jobmod.JobPaused:  # eben pausiert
        _stag_running.discard(rid)
        _stag_only.discard(rid)
        if not quiet:
            raise


def defs_use_tags():
    return any(rule_refs(d["rule"])["tag"] for d in load_defs() if d.get("enabled", True) and d.get("rule"))


def job_smarttags():
    only = set(_stag_only)
    _stag_only.difference_update(only)
    waited = 0
    while _tag_job["running"] and waited < 1800:  # Tag-Auftrag von Hand läuft: danach
        time.sleep(2)
        waited += 2
    rules = load_tag_rules()
    order = rule_order(rules, tag_all())
    todo = [r for r in order if r["id"] in only] if only else [r for r in order if r.get("on", True)]
    _stag_running.update(r["id"] for r in todo)
    added, errs, det = 0, [], []
    for r in todo:
        x = run_tag_rule(r["id"]) or r
        if x.get("lastError"):
            errs.append(f"«{x['name']}»: {x['lastError']}")
            det.append(f"{x['name']}: Fehler")
        else:
            added += x.get("lastAdded") or 0
            det.append(f"{x['name']}: {x.get('lastCount') or 0} Treffer, {x.get('lastAdded') or 0} getaggt, "
                       f"{x.get('lastBlocked') or 0} neu gesperrt")
    if added and defs_use_tags() and not JOBS.paused("sync"):  # Smart-Alben mit Baustein Tag gleich nachziehen (C5)
        running.update(sync_ids())
        try:
            JOBS.run_now("sync", "Smart-Tags")
        except jobmod.JobPaused:  # zwischen Prüfung und Start pausiert
            running.difference_update(sync_ids())
    paused = sum(1 for r in rules if not r.get("on", True))
    return {"summary": f"{len(todo)} Smart-Tags abgeglichen: {added} Fotos getaggt" + (f", {paused} aus" if paused and not only else ""),
            "errors": errs, "details": det}


def mark_tag_removed(tid, ids, block, why="remove"):
    """Tag tid wurde an ids entfernt (oder gesetzt, block=False): bei Smart-Tags mit diesem Ziel sperren (block) oder
    vergessen, damit der nächste Lauf sie wieder taggt (C4a). Gibt die Anzahl gesperrter Fotos zurück."""
    ids, n = set(ids), 0
    if not ids:
        return 0
    with stag_lock:
        for r in load_tag_rules():
            if r["tagId"] != tid:
                continue
            added, blocked = load_tracked(stag_key(r["id"]), tid)
            for i in ids:
                if block:
                    blocked[i] = {"at": now(), "why": why}
                else:
                    blocked.pop(i, None)
            n = max(n, len(ids) if block else 0)
            save_tracked(stag_key(r["id"]), tid, added - ids, blocked)
            update_tag_rule(r["id"], blockedCount=len(blocked))
    return n


def tag_rule_blocked(rid, cursor=None):
    r = get_tag_rule(rid)
    with stag_lock:
        _, blocked = load_tracked(stag_key(rid), r["tagId"])
    return blocked_page(blocked, cursor)


def tag_rule_unblock(rid, ids=None):
    """«Wieder zulassen» (ids) bzw. «Alle wieder zulassen» (ohne ids, auch «added»); danach taggt ein Lauf sie wieder."""
    r = get_tag_rule(rid)
    with stag_lock:
        added, blocked = load_tracked(stag_key(rid), r["tagId"])
        if ids is None:
            n, rest = len(blocked), {}
            save_tracked(stag_key(rid), r["tagId"], (), {})
        else:
            ids = {x for x in ids if isinstance(x, str)}
            n = len(ids & set(blocked))
            rest = {k: v for k, v in blocked.items() if k not in ids}
            save_tracked(stag_key(rid), r["tagId"], added, rest)
        update_tag_rule(rid, blockedCount=len(rest))
    act(f"Smart-Tag «{r['name']}»: " + ("Sperrliste zurückgesetzt, " if ids is None else "") + f"{n} Fotos wieder zugelassen")
    if r.get("on", True):
        start_tag_rule(rid)
    return {"ok": True, "unblocked": n}


def tag_rule_block(rid, ids):
    """«Sperren …» aus der Vorschau: Fotos nicht taggen; haben sie den Tag schon, wird er entfernt."""
    r = get_tag_rule(rid)
    ids = sorted(clean_exclude(ids))
    if not ids:
        raise ValueError("Keine Fotos gewählt")
    if not tag_rights()["write"]:
        raise TagDenied("Der API-Key darf Tags nicht ändern")
    with stag_lock:
        have = sorted(tag_ids(r["tagId"]) & set(ids))
        for c in chunks(have, TAG_CHUNK):
            _tag_write("DELETE", f"/tags/{r['tagId']}/assets", {"ids": c})
        added, blocked = load_tracked(stag_key(rid), r["tagId"])
        for i in ids:
            blocked[i] = {"at": now(), "why": "hand"}
        save_tracked(stag_key(rid), r["tagId"], added - set(ids), blocked)
        update_tag_rule(rid, blockedCount=len(blocked))
    if have:
        _recount(tag_all(), [r["tagId"]])
    act(f"Smart-Tag «{r['name']}»: {len(ids)} Fotos gesperrt" + (f", Tag an {len(have)} entfernt" if have else ""))
    return {"ok": True, "blocked": len(ids), "untagged": len(have)}


def asset_retag(b):
    """POST /api/assets/retag {ids, remove: [Tag-IDs], add: [Tag-IDs], block}: «Tag ändern …» (C4a).
    Entfernte Ziel-Tags von Smart-Tags werden gesperrt (Vorgabe block=true), sonst taggt sie der nächste Lauf wieder."""
    ids = sorted(clean_exclude(b.get("ids")))
    if not ids:
        raise ValueError("Keine Fotos gewählt")
    if len(ids) > 5000:
        raise ValueError("Höchstens 5000 Fotos auf einmal")
    rem = list(dict.fromkeys(check_id(x) for x in b.get("remove") or [] if isinstance(x, str)))
    add = list(dict.fromkeys(check_id(x) for x in b.get("add") or [] if isinstance(x, str) and x not in rem))
    if not rem and not add:
        raise ValueError("Kein Tag zum Entfernen oder Setzen gewählt")
    if not tag_rights()["write"]:
        raise TagDenied("Der API-Key darf Tags nicht ändern")
    tags = tag_all()
    by = {t["id"]: t for t in tags}
    if any(x not in by for x in rem + add):
        raise TagMissing("Tag nicht gefunden")
    block = b.get("block", True) is not False
    blocked = 0
    with stag_lock:
        for tid in rem:
            for c in chunks(ids, TAG_CHUNK):
                _tag_write("DELETE", f"/tags/{tid}/assets", {"ids": c})
            blocked = max(blocked, mark_tag_removed(tid, ids, block, "retag"))
        for tid in add:
            for c in chunks(ids, TAG_CHUNK):
                _tag_write("PUT", f"/tags/{tid}/assets", {"ids": c})
            mark_tag_removed(tid, ids, False)  # von Hand gesetzt: nicht mehr gesperrt
    _recount(tags, rem + add)
    names = lambda xs: ", ".join(f"«{tag_value(by[x])}»" for x in xs)
    act(f"Tag ändern an {len(ids)} Fotos" + (f": entfernt {names(rem)}" if rem else "") + (f"; gesetzt {names(add)}" if add else "")
        + (f"; {blocked} bei Smart-Tags gesperrt" if blocked else ""))
    return {"ok": True, "photos": len(ids), "blocked": blocked}


if SMART_TAGS_ON:
    JOBS.add("smarttags", "Smart-Tags", "Sucht pro Smart-Tag die passenden Fotos und taggt neue. Von Hand entfernte Tags "
             "bleiben weg (Sperrliste); ausgeschaltete Smart-Tags bleiben, wie sie sind.", job_smarttags,
             enabled=lambda: any(r.get("on", True) for r in load_tag_rules()))


# ------------------------------------------------------------ Sammelaktion «Für Person freigeben» (1.0.144, TQ7)
_sh_job = {"running": False, "code": "", "total": 0, "done": 0, "created": 0, "skipped": 0, "errors": []}
_sh_lock = threading.Lock()


def start_share_bulk(code, album_ids, opts):
    """Viele Alben mit einem Kontakt oder einer Gruppe teilen, im Hintergrund (bei 100+ Alben länger als der Proxy wartet).
    Lädt die Linkliste einmal; bestehende Links des Empfängers werden übersprungen, Fehler einzeln gemeldet."""
    with _sh_lock:
        if _sh_job["running"]:
            raise ValueError("Läuft bereits")
        _sh_job.update(running=True, code=code, total=len(album_ids), done=0, created=0, skipped=0, errors=[])

    def run():
        names = []
        try:
            links = shared_now()
            title = {a["id"]: a["albumName"] for a in albums_shown()}
            for aid in album_ids:
                try:
                    r = share_album(code, aid, opts=opts, links=links, quiet=True)
                    if r["new"]:
                        _sh_job["created"] += 1
                        names.append(title.get(aid) or aid)
                    else:
                        _sh_job["skipped"] += 1
                except (ValueError, ImmichError) as e:
                    _sh_job["errors"].append(f"{title.get(aid) or aid}: {e}")
                _sh_job["done"] += 1
        except Exception as e:  # noqa: BLE001
            _sh_job["errors"].append(str(e))
            log(f"Für Kontakte freigeben: {e}")
        finally:
            try:
                album_links(fresh=True)
                if names:
                    who = load_rcpt().get(code) or code[:3] + "…"
                    act(f"{len(names)} Links erstellt für '{who}' ({_sh_job['skipped']} übersprungen): {name_list(names)}",
                        load_rcpt().get(code) or "")
                    kick_previews()
            except Exception as e:  # noqa: BLE001
                log(f"Für Kontakte freigeben (Abschluss): {e}")
            _sh_job["running"] = False
    threading.Thread(target=run, daemon=True).start()
    return dict(_sh_job, errors=[])


def unshare(link_id):
    """Link löschen – nicht die von Smart Albums und Übernahmen (sonst fiele die Übersicht des Codes weg
    bzw. das Smart Album legte ihn wieder an; dafür «Code stilllegen» oder das Smart Album bearbeiten)."""
    x = next((x for x in api("GET", "/shared-links") if x["id"] == link_id), None)
    if not x or (x.get("slug") or "") in link_owners():
        raise ValueError("Diesen Link kann man hier nicht entfernen")
    api("DELETE", f"/shared-links/{link_id}")
    PREVIEW.forget(link_id)
    drop_valid(link_id)
    act(f"Link von '{(x.get('album') or {}).get('albumName') or x.get('description') or ''}' gelöscht")
    album_links(fresh=True)



# ------------------------------------------------------------ Shared Links (alle Links in Immich)
VIEWS_FILE = os.path.join(DATA_DIR, "link_views.json")
VIEW_GAP = 30 * 60  # dieselbe Adresse zählt pro Link nur einmal in 30 Minuten
VIEW_DAYS_KEEP = 366  # Tageswerte ein Jahr behalten
VIEW_BOTS = re.compile(r"bot|crawl|spider|slurp|preview|facebookexternalhit|whatsapp|telegram|slack|discord|skype|"
                       r"linkedin|twitter|signal|viber|embedly|curl|wget|python|httpclient|headless|okhttp", re.I)
_views_lock = threading.Lock()
_view_seen = {}
_ref_cache = {"at": 0, "refs": {}}
UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def load_views():
    try:
        with open(VIEWS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_views(v):
    tmp = VIEWS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(v, f, indent=1)
    os.replace(tmp, VIEWS_FILE)


def link_by_ref(ref):
    """Link-ID zu einem Slug oder Key. Kurz zwischengespeichert, sonst fragt der Zähler Immich bei jedem Aufruf;
    unbekannte Werte frühestens nach 5 s neu nachschlagen."""
    age = time.time() - _ref_cache["at"]
    if age > 60 or (ref not in _ref_cache["refs"] and age > 5):
        refs, keys = {}, set()
        for x in api("GET", "/shared-links"):
            for r in (x.get("slug"), x.get("key")):
                if r:
                    refs[r] = x["id"]
            if x.get("key"):
                keys.add(x["key"])
        _ref_cache.update(at=time.time(), refs=refs, keys=keys)
    return _ref_cache["refs"].get(ref)


def count_view(key, ip, ua):
    """Aufruf zählen: keine Bots und Linkvorschauen, pro Adresse und Link einmal in 30 Minuten.
    Gespeichert werden nur Anzahl und Zeitpunkt, keine Adressen."""
    if not key or not ua or VIEW_BOTS.search(ua):
        return False
    now = time.time()
    with _views_lock:
        for k in [k for k, t in _view_seen.items() if now - t > VIEW_GAP]:
            del _view_seen[k]
        if (key, ip) in _view_seen:
            return False
        _view_seen[(key, ip)] = now
        v = load_views()
        e = v.setdefault(key, {"views": 0})
        e["views"] += 1
        e["last"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        today = datetime.now().astimezone().date()  # Tag in der Zeitzone des Containers (TZ)
        days = e.setdefault("days", {})
        e.setdefault("since", today.isoformat())  # ab hier gibt es Tageswerte; ältere Aufrufe nur im Total
        days[today.isoformat()] = days.get(today.isoformat(), 0) + 1
        prune_days(e, today)
        save_views(v)
    return True


def prune_days(e, today):
    """Tageswerte älter als ein Jahr löschen, damit die Datei klein bleibt. Das Total bleibt."""
    cut = (today - timedelta(days=VIEW_DAYS_KEEP)).isoformat()
    for d in [d for d in e.get("days", {}) if d < cut]:
        del e["days"][d]


DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def check_date(s, name):
    if not s:
        return ""
    s = str(s)
    try:
        if DATE_RE.fullmatch(s):
            return date.fromisoformat(s).isoformat()
    except ValueError:
        pass
    raise ValueError(f"{name}: Datum als JJJJ-MM-TT")


def link_days(link_id, frm="", to=""):
    """Aufrufe eines Links pro Tag, neueste zuerst, optional von/bis (beide eingeschlossen). Für jede Quelle in LINK_SOURCES:
    der Zähler speichert unter derselben ID, die die Liste liefert."""
    link_id = urllib.parse.unquote(link_id or "")  # «:» kommt als %3A an
    link_source(link_id)
    if ":" not in link_id:
        check_id(link_id)
    frm, to = check_date(frm, "von"), check_date(to, "bis")
    if frm and to and frm > to:
        raise ValueError("«von» liegt nach «bis»")
    e = load_views().get(link_id) or {}
    days = dict(e.get("days") or {})
    views = e.get("views", 0)
    le = load_likes().get(link_id) or {}  # Likes (Entscheid 79): gespeicherte Tageswerte; None = Marke liefert keine
    ldays, likes = dict(le.get("days") or {}), le.get("likes")
    if ":" in link_id:  # fremde Quelle: Tageswerte der Marke (viewDays, Entscheid 37) dazu, pro Tag der grössere Wert
        x = foreign_share(link_id)
        if x is not None:
            for d, n in view_days(x.get("viewDays")).items():
                days[d] = max(days.get(d, 0), n)
            views = max(views, share_views(x))
            for d, n in view_days(x.get("likeDays"), "likes").items():
                ldays[d] = max(ldays.get(d, 0), n)
            if share_likes(x) is not None:
                likes = share_likes(x)
    inr = lambda d: (not frm or d >= frm) and (not to or d <= to)  # noqa: E731
    rows = [{"date": d, "views": days.get(d, 0), "likes": ldays.get(d, 0)}
            for d in sorted(set(days) | set(ldays), reverse=True) if inr(d)]
    return {"id": link_id, "views": views, "lastView": e.get("last", ""), "since": e.get("since", "") or (min(days) if days else ""),
            "undated": max(0, views - sum(days.values())), "keep": VIEW_DAYS_KEEP,
            "likes": likes, "likeTotal": sum(r["likes"] for r in rows),
            "from": frm, "to": to, "days": rows, "total": sum(r["views"] for r in rows)}


def day_end_utc(day):
    """Ablauf eines Tages JJJJ-MM-TT: 23:59:59 Lokalzeit (TZ des Containers) als ISO UTC (Entscheide 38, 84)."""
    y, m, d = map(int, day[:10].split("-"))
    return datetime(y, m, d, 23, 59, 59).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def parse_exp(exp):
    try:
        return datetime.fromisoformat(exp.replace("Z", "+00:00")) if exp else None
    except ValueError:
        return None


def link_managed(x, owner=None, gal=None):
    """Wer den Link verwaltet (Smart Album, Übernahme, Galerie): solche Links ändert und löscht man hier nicht."""
    owner = link_owners() if owner is None else owner
    gal = {g.get("id") for g in GALLERY.config()["links"].values()} if gal is None else gal
    return owner.get(x.get("slug") or "", "") or ("Öffentliche Galerie" if x["id"] in gal else "")


def slim_link(x):
    """Was Geteilte Links und Statistik von einem Immich-Link brauchen; ohne Passwort (nur ob es eines gibt)."""
    album = x.get("album") or {}
    out = {k: x.get(k) for k in ("id", "key", "slug", "type", "description", "expiresAt", "allowDownload", "showMetadata",
                                 "createdAt", "albumId")}
    out["password"] = bool(x.get("password"))
    out["album"] = {k: album.get(k) for k in ("id", "albumName", "albumThumbnailAssetId", "assetCount")} if album else None
    out["assets"] = [{"id": a.get("id"), "originalFileName": a.get("originalFileName")} for a in x.get("assets") or [] if isinstance(a, dict)]
    return out


def _age(iso):
    try:
        return time.time() - datetime.fromisoformat(iso).timestamp()
    except (TypeError, ValueError):
        return float("inf")


def immich_store_links(links, start):
    """Ganze Linkliste aus Immich in den Speicher. start: link_seq() vor der Abfrage."""
    STORE.put("immich", {"links": [slim_link(x) for x in links]})
    link_done(start)


def immich_collect():
    """Alle Links aus Immich in den Speicher; die Fotozahlen kommen aus dem Alben-Speicher."""
    start = link_seq()
    links = _immich_api("GET", "/shared-links")
    immich_store_links(links, start)
    return len(links)


_immich_fill = threading.RLock()  # nur einer führt den Speicher nach, die anderen warten und lesen dann denselben Stand


def links_shown():
    """Geteilte Links zum Anzeigen, aus dem Speicher und mit den eigenen Änderungen; in Immich selbst geänderte erscheinen
    nach dem nächsten Sammellauf. Ohne Speicher einmal direkt aus Immich. None: kein Stand und Immich nicht erreichbar.
    Nie für Prüfungen vor dem Schreiben benutzen."""
    try:
        if (STORE.data("immich") or {}).get("links") is None:
            return api("GET", "/shared-links")
        return immich_data(counts=False)[0]
    except (ImmichError, OSError):
        return (STORE.data("immich") or {}).get("links")


def immich_data(counts=True):
    with _immich_fill:
        return _immich_data(counts)


def _immich_data(counts):
    """(Links, Fotozahlen) aus dem Speicher. Seit dem letzten Stand geänderte Links holt es einzeln nach
    (GET /shared-links/<id>), bei vielen Änderungen oder geänderten Alben die ganze Liste."""
    if (STORE.data("immich") or {}).get("links") is None:
        store_first()
    with _link_dirty_lock:
        ids, full = set(_link_dirty["ids"]), _link_dirty["full"]
        seen = {i: _link_dirty["hist"].get(i) for i in ids}
    if full or len(ids) > 40:
        immich_collect()
    elif ids:
        got = {}
        for lid in ids:
            try:
                got[lid] = slim_link(_immich_api("GET", f"/shared-links/{lid}"))
            except ImmichError as e:
                if is_not_found(e) or e.status in (400, 404):
                    got[lid] = None
                else:
                    log(f"Speicher: Link {lid} nicht nachgeführt: {e}")

        def apply(d):
            links = [x for x in d.get("links") or [] if x.get("id") not in got] + [x for x in got.values() if x]
            return dict(d, links=links)
        STORE.update("immich", apply)
        with _link_dirty_lock:
            _link_dirty["ids"] -= {i for i in got if _link_dirty["hist"].get(i) == seen[i]}  # inzwischen nochmals geändert: bleibt
    links = (STORE.data("immich") or {}).get("links") or []
    if not counts:
        return links, {}
    try:
        return links, {a["id"]: a["assetCount"] for a in albums_shown(links)}
    except (ImmichError, OSError):
        return links, {}


def immich_links(views, codes, names, now):
    """Quelle «Immich»: alle Links in Immich, auch die für einzelne Fotos (INDIVIDUAL). Liest den Speicher."""
    links, acount = immich_data()
    owner, rows, pend, offs = link_owners(), [], load_valid(), load_off()
    gal = {g.get("id") for g in GALLERY.config()["links"].values()}
    for x in links:
        slug, typ = x.get("slug") or "", x.get("type") or "ALBUM"
        code = slug_code(slug, codes) if slug else ""
        album, assets = x.get("album") or {}, x.get("assets") or []
        if typ == "ALBUM":
            what, thumb, count = (album.get("albumName") or x.get("description") or "Album",
                                  album.get("albumThumbnailAssetId") or "", acount.get(album.get("id")) or album.get("assetCount") or 0)
        else:
            first = assets[0] if assets else {}
            what = x.get("description") or (first.get("originalFileName") if len(assets) == 1 else f"{len(assets)} Fotos")
            thumb, count = first.get("id") or "", len(assets)
        e = pend.get(x["id"])  # gesperrt bis «Gültig ab»: Ende aus link_valid.json, nicht Immichs Sperrdatum
        exp_raw = (e.get("exp") or "") if e else (x.get("expiresAt") or "")
        exp = parse_exp(exp_raw)
        days = None if exp is None else (exp.astimezone().date() - now.astimezone().date()).days  # Tage in Zürcher Zeit (Entscheid 84)
        managed = link_managed(x, owner, gal)
        v = views.get(x["id"]) or {}
        off = x["id"] in offs and not e and exp is not None and exp <= now  # deaktiviert: Marke gilt nur, solange der Link abgelaufen ist
        rows.append({"id": x["id"], "type": typ, "off": off, "offSince": (offs.get(x["id"]) or {}).get("since", "") if off else "", "what": what or "Link", "albumId": album.get("id") or x.get("albumId") or "",
                     "thumb": thumb, "count": count, "slug": slug, "code": code,
                     "person": person_label(code, codes[code], names) if code else "",
                     "url": f"{SHARE_URL}/s/{urllib.parse.quote(slug)}" if slug else f"{SHARE_URL}/share/{x['key']}",
                     "expires": exp_day(exp_raw) or "", "days": days, "expired": bool(exp and exp < now) and not e,
                     "validFrom": valid_from_utc(e["from"]) if e else None, "pending": bool(e),
                     "password": bool(x.get("password")), "dl": bool(x.get("allowDownload")), "meta": bool(x.get("showMetadata")),
                     "managed": managed, "origin": managed or ("Teilen" if code else "Immich / Allgemein"),
                     "views": v.get("views", 0), "lastView": v.get("last", ""),
                     "title": what or "Link", "created": stat_day(x.get("createdAt")), "createdAt": x.get("createdAt") or "",
                     "protection": [k for k, on in (("Passwort", x.get("password")), ("Download", x.get("allowDownload"))) if on],
                     "owner": managed or ("Teilen" if code else "Immich / Allgemein"),
                     "preview": f"/api/assets/{thumb}/thumb" if thumb else "",
                     "actions": ["qr"] + ([] if managed else ["expiry", "validfrom", "delete", "settings", "off"] + ([] if code else ["assign"]))})
    return rows


# Quellen der Linkliste. Jede liefert Zeilen im gemeinsamen Format (id, source, title, url, person, created, expires,
# protection, owner, preview) und nennt die Aktionen, die hier gehen. Fremde Quellen (S50: Mosaik, Reels, Timelapse)
# bekommen keine Aktionen, nur «Öffnen in …» über open/openLabel. IDs fremder Quellen haben die Form <quelle>:<id>.
LINK_SOURCES = {"immich": {"label": "Immich", "collect": immich_links, "actions": {"expiry", "validfrom", "delete", "assign", "qr", "settings", "off"}}}

# Fremde Quellen: die anderen Marken aus family.json, GET <url>/api/internal/shares mit
# Authorization: Bearer SMART_HUB_API_KEY. Nicht erreichbar, 401 oder 404 = Quelle ausgegraut, kein Fehler auf der Seite.
FOREIGN_SOURCES = ("mosaik", "collage", "timelapse", "reels", "puzzle", "booklet", "duplicates", "fold-image")  # Puzzle seit 1.0.126, Booklet seit 1.0.181, Duplicates seit 1.0.215, Fold-Image seit 1.0.230
SMART_HUB_API_KEY = hubmod.env_key(os.environ, "SMART_HUB_API_KEY")[0]  # Datenaustausch Smart-Hub ↔ Marken (Entscheid 161)
SHARES_ON = bool(SMART_HUB_API_KEY and FAMILY_ON)  # fremde Links brauchen Schlüssel und family.json (Adressen der Marken)
SHARES_TIMEOUT = 4
SHARE_ID_RE = re.compile(r"[A-Za-z0-9._~-]{1,100}")


def _http_url(v):
    return v if isinstance(v, str) and re.match(r"^https?://[^\s\"'<>]+$", v) else ""


def fetch_brand(svc):
    """Antwort einer Marke ganz holen (shares, dazu works und storage für die Statistik, Entscheid 91);
    None, wenn die Quelle nicht antwortet oder keine Linkliste liefert."""
    req = urllib.request.Request(svc["url"] + "/api/internal/shares",
                                 headers={"Authorization": f"Bearer {SMART_HUB_API_KEY}", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=SHARES_TIMEOUT) as r:
            data = json.loads(r.read(4 * 1024 * 1024))
    except Exception:  # Netz, 401/404, kaputtes JSON: Quelle bleibt ausgegraut
        return None
    return data if isinstance(data, dict) and isinstance(data.get("shares"), list) else None


def fetch_shares(svc):
    """Linkliste einer Marke holen; None, wenn die Quelle nicht antwortet oder nichts Brauchbares liefert."""
    data = fetch_brand(svc)
    return data["shares"] if data else None


def fetch_brands():
    """Alle anderen Marken aus family.json parallel holen: [(Dienst, Antwort oder None)] in der Reihenfolge der Datei.
    Massgebend ist die Familie (Befund 2, Roger 28.11.2026): jedes aktive Mitglied bekommt seinen Chip, auch ohne
    SMART_HUB_API_KEY; ohne Schlüssel wird nichts geholt und die Marke bleibt ausgegraut. Ohne FAMILY_ID: keine Marken."""
    svcs = [s for s in family.load_register(FAMILY.path) if s["id"] in FOREIGN_SOURCES] if FAMILY_ON else []
    if not SHARES_ON:
        return [(s, None) for s in svcs]
    res = {}
    def run(s):
        res[s["id"]] = fetch_brand(s)
    threads = [threading.Thread(target=run, args=(s,), daemon=True) for s in svcs]
    for t in threads:
        t.start()
    for t in threads:
        t.join(SHARES_TIMEOUT + 1)
    return [(s, res.get(s["id"])) for s in svcs]


# Links eines Kontakts aus den Marken mit Kontakten (Antwortfeld «grants»). Immer live geholt, Smart behält keine Kopie.
GRANT_SOURCES = ("booklet", "duplicates", "fold-image")


def _unix(v):
    """Unix-Sekunden einer Marke als datetime (UTC), None bei allem Unbrauchbaren."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
        return None
    try:
        return datetime.fromtimestamp(v, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def grant_row(svc, g):
    """Ein Link einer Marke für die Oberfläche; None, wenn Pflichtangaben fehlen."""
    if not isinstance(g, dict) or not isinstance(g.get("id"), (str, int)) or isinstance(g.get("id"), bool):
        return None
    text = lambda k: g[k].strip()[:200] if isinstance(g.get(k), str) else ""
    exp, seen, path = _unix(g.get("expires")), _unix(g.get("lastSeen")), g.get("open")
    # Nur ein Pfad der Marke selbst, nie eine fremde Adresse
    ok = isinstance(path, str) and re.fullmatch(r"/(?![/\\])[^\s\"'<>\\]*", path)
    days = g.get("viewDays")
    return {"id": str(g["id"])[:100], "title": text("title") or text("bookletName"),
            "state": "rev" if g.get("revoked") else "exp" if exp and exp <= datetime.now(timezone.utc) else "off" if g.get("active") is False else "on",
            "until": exp.astimezone().date().isoformat() if exp else "", "url": svc["url"] + (path if ok else "/"),
            "views": share_views({"views": g.get("visits")}), "last": seen.strftime("%Y-%m-%dT%H:%M:%SZ") if seen else "",
            "days": view_days([{**d, "date": d.get("day") or d.get("date")} for d in days if isinstance(d, dict)]) if isinstance(days, list) else None}


def raw_grants(svc, cid):
    """Einladungen des Kontakts bei einer Marke, wie sie kommen; [] = keine, None = nicht erreichbar, False = die Marke kennt die Abfrage noch nicht (404)."""
    req = urllib.request.Request(svc["url"] + "/api/internal/grants?contact=" + urllib.parse.quote(cid, safe=""),
                                 headers={"Authorization": f"Bearer {SMART_HUB_API_KEY}", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=SHARES_TIMEOUT) as r:
            items = json.loads(r.read(4 * 1024 * 1024))["items"]
    except urllib.error.HTTPError as e:
        return False if e.code == 404 else None
    except Exception:  # Netz, kaputtes JSON
        return None
    if not isinstance(items, list):
        return None
    # Nur Zeilen dieses Kontakts, auch wenn eine Marke zu viel liefert
    return [g for g in items if isinstance(g, dict) and g.get("contact") == cid]


def fetch_grants(svc, cid):
    """Links des Kontakts bei einer Marke für die Anzeige; None und False wie raw_grants."""
    items = raw_grants(svc, cid)
    return [x for x in (grant_row(svc, g) for g in items) if x] if items else items


def contact_grants(cid):
    """Links eines Kontakts nach Marke [{brand, name, url, up, items}] in der Reihenfolge der Familie.
    Unvollständige Kontakte kennt keine Marke; Marken ohne diese Abfrage fehlen."""
    if not SHARES_ON or not CONTACT_BOOK.contact(cid):
        return []
    svcs, res = [s for s in family.load_register(FAMILY.path) if s["id"] in GRANT_SOURCES], {}
    def run(s):
        res[s["id"]] = fetch_grants(s, cid)
    threads = [threading.Thread(target=run, args=(s,), daemon=True) for s in svcs]
    for t in threads:
        t.start()
    for t in threads:
        t.join(SHARES_TIMEOUT + 1)
    return [{"brand": s["id"], "name": s["name"], "url": s["url"], "up": res.get(s["id"]) is not None, "items": res.get(s["id"]) or []}
            for s in svcs if res.get(s["id"]) is not False]


def share_views(x):
    n = x.get("views")
    return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0


def view_days(raw, key="views"):
    """viewDays einer Marke (docs/shares-api.md, Entscheid 37) prüfen: {JJJJ-MM-TT: Aufrufe}, nur Tage mit Aufrufen,
    höchstens VIEW_DAYS_KEEP Tage zurück. Unbrauchbares fällt weg; fehlt das Feld, gibt es keine Tage.
    key="likes" prüft likeDays genauso (Entscheid 79)."""
    out = {}
    if not isinstance(raw, list):
        return out
    oldest = (date.today() - timedelta(days=VIEW_DAYS_KEEP)).isoformat()
    for d in raw[:1000]:
        if not isinstance(d, dict) or not isinstance(d.get("date"), str) or not DATE_RE.fullmatch(d["date"]):
            continue
        n = d.get(key)
        if not isinstance(n, int) or isinstance(n, bool) or n <= 0 or d["date"] < oldest:
            continue
        try:
            date.fromisoformat(d["date"])
        except ValueError:
            continue
        out[d["date"]] = out.get(d["date"], 0) + n
    return out


def share_likes(x):
    """likes einer Marke (Entscheid 79): Zahl ab 0, None wenn das Feld fehlt (Marke noch alt: nichts anzeigen)."""
    n = x.get("likes") if isinstance(x, dict) else None
    return n if isinstance(n, int) and not isinstance(n, bool) and n >= 0 else None


# Likes (Entscheide 78/79): Stand und gesetzte Likes pro Tag je Link aller Marken, dazu die eigenen der Übersichten
# (Schlüssel code:<Code>, mit Hash-Liste der Besucher). Eigene Datei, damit link_views.json nur echte Aufrufe kennt.
LIKES_FILE = os.path.join(DATA_DIR, "link_likes.json")
LIKERS_MAX = 10000
VISITOR_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
_likes_lock = threading.Lock()


def load_likes():
    try:
        with open(LIKES_FILE, encoding="utf-8") as f:
            v = json.load(f)
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def save_likes(v):
    tmp = LIKES_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(v, f, indent=1)
    os.replace(tmp, LIKES_FILE)


def prune_like_days(days):
    cut = (date.today() - timedelta(days=VIEW_DAYS_KEEP)).isoformat()
    old = [d for d in days if d < cut]
    for d in old:
        del days[d]
    return bool(old)


def store_likes(items):
    """Likes der Marken übernehmen: Stand überschreiben, pro Tag den grösseren Wert, Tage älter als ein Jahr weg.
    items: {Link-ID: (likes, {Tag: n})}. Schreibt nur, wenn sich etwas geändert hat."""
    if not items:
        return
    with _likes_lock:
        v, changed = load_likes(), False
        for lid, (n, days) in items.items():
            e = v.setdefault(lid, {})
            if e.get("likes") != n:
                e["likes"], changed = n, True
            ld = e.setdefault("days", {})
            for d, k in days.items():
                if k > ld.get(d, 0):
                    ld[d], changed = k, True
            changed = prune_like_days(ld) or changed
        if changed:
            save_likes(v)


def visitor_hash(code, visitor):
    """Nur dieser Hash wird gespeichert, nie die Kennung selbst (Entscheid 78)."""
    return hashlib.sha256(f"{code}:{visitor}".encode()).hexdigest()[:32]


def overview_likes(code, visitor=""):
    """Likes der Übersicht /s/<Code>: {likes, liked}."""
    likers = (load_likes().get("code:" + code) or {}).get("likers") or []
    return {"likes": len(likers), "liked": bool(VISITOR_RE.fullmatch(visitor or "")) and visitor_hash(code, visitor) in likers}


def overview_like(code, visitor, on):
    """Like auf der Übersicht setzen oder zurücknehmen (Entscheid 78): gespeichert wird nur ein Hash aus Code und
    Besucher-Kennung, keine IP. Gesetzte Likes zählen pro Tag, Zurücknehmen zieht nichts ab. Protokoll: Wer «Besucher»."""
    if not VISITOR_RE.fullmatch(visitor or ""):
        raise ValueError("Besucher-Kennung fehlt")
    h = visitor_hash(code, visitor)
    with _likes_lock:
        v = load_likes()
        e = v.setdefault("code:" + code, {})
        likers = e.setdefault("likers", [])
        was = h in likers
        if on and not was and len(likers) < LIKERS_MAX:
            likers.append(h)
            days = e.setdefault("days", {})
            today = local_today()
            days[today] = days.get(today, 0) + 1
            prune_like_days(days)
        elif not on and was:
            likers.remove(h)
        e["likes"] = len(likers)
        now = h in likers
        if now != was:
            save_likes(v)
    if now != was:
        name = (load_rcpt().get(code) or "").strip() or code
        set_actor("Besucher")
        act(f"{'Like gesetzt' if now else 'Like zurückgenommen'}: Übersicht für '{name}'", name)
    return {"likes": len(likers), "liked": now}


def foreign_share(link_id):
    """Ein Link einer anderen Marke (<quelle>:<id>) aus ihrer Liste; None, wenn die Quelle nicht antwortet."""
    key, _, sid = link_id.partition(":")
    svc = next((x for x in family.load_register(FAMILY.path) if x["id"] == key), None) if SHARES_ON else None
    if not svc or key not in FOREIGN_SOURCES:
        return None
    return next((x for x in fetch_shares(svc) or [] if isinstance(x, dict) and str(x.get("id")) == sid), None)


# Aktionen, die eine Marke pro Link meldet (Feld actions, Entscheid 48, docs/shares-api.md «Ändern aus Smart Albums»); revocable:true = delete.
BRAND_ACTIONS = {"expiry": "expiry", "validFrom": "validfrom", "password": "pw", "download": "dl", "metadata": "meta",
                 "off": "off", "delete": "revoke"}


def brand_actions(x):
    """Was die Marke bei diesem Link von hier ändern lässt (Werte aus BRAND_ACTIONS)."""
    a = x.get("actions") if isinstance(x, dict) else None
    out = {v for v in a if isinstance(v, str) and v in BRAND_ACTIONS} if isinstance(a, list) else set()
    if isinstance(x, dict) and x.get("revocable") is True:
        out.add("delete")
    return out


def brand_off(x):
    """Deaktiviert: active:false (Entscheid 48); off:true gilt auch."""
    return x.get("active") is False or x.get("off") is True


def row_actions(ba):
    """Aktionen der Marke in der Sprache der Linkliste: revoke, expiry, validfrom, off, settings mit pw/dl."""
    out = sorted(BRAND_ACTIONS[a] for a in ba)
    if ba & {"password", "download", "metadata"}:
        out.append("settings")
    return out


def foreign_row(key, label, x, views, now):
    """Eine Zeile aus der Linkliste einer Marke im gemeinsamen Format. Unbrauchbare Einträge fallen weg."""
    if not isinstance(x, dict) or not SHARE_ID_RE.fullmatch(str(x.get("id") or "")):
        return None
    url = _http_url(x.get("url"))
    if not url:
        return None
    exp_raw = x.get("expires") if isinstance(x.get("expires"), str) else ""
    exp = parse_exp(exp_raw)
    if exp is not None and exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    text = lambda k: x[k].strip() if isinstance(x.get(k), str) else ""
    title, item = text("title") or text("item") or "Link", text("item")
    lid = f"{key}:{x['id']}"
    vf = parse_exp(x.get("validFrom") if isinstance(x.get("validFrom"), str) else "")
    if vf is not None and vf.tzinfo is None:
        vf = vf.replace(tzinfo=timezone.utc)
    pending = bool(vf and vf > now)
    v = views.get(lid) or {}
    n = share_views(x)
    vd = view_days(x.get("viewDays"))
    return {"id": lid, "type": "FOREIGN", "what": title, "item": item if item != title else "", "albumId": "",
            "thumb": "", "preview": _http_url(x.get("preview")), "count": 0, "slug": "", "code": "",
            "person": text("person"), "url": url,
            "expires": exp.astimezone().date().isoformat() if exp else "",
            "days": None if exp is None else (exp.astimezone().date() - now.astimezone().date()).days,
            "expired": bool(exp and exp < now), "password": x.get("protected") is True, "dl": x.get("download") is True,
            "meta": x.get("metadata") is not False,  # fehlt = true (Entscheid 50)
            "off": brand_off(x), "offSince": text("offSince") if brand_off(x) else "",
            "validFrom": vf.strftime("%Y-%m-%dT%H:%M:%SZ") if pending else None, "pending": pending,
            "managed": label, "origin": label, "views": max(n, v.get("views", 0)), "lastView": v.get("last", ""), "viewDays": bool(vd),
            "likes": share_likes(x), "likeDays": bool(view_days(x.get("likeDays"), "likes")),
            "title": title, "created": stat_day(text("created")), "createdAt": text("created"),
            "protection": ["Passwort"] if x.get("protected") is True else [], "owner": label,
            "open": _http_url(x.get("open")), "openLabel": label,
            "actions": ["qr"] + row_actions(brand_actions(x))}  # QR-Code für jeden Link (Entscheid 80)


def foreign_links(views, now):
    """Links der anderen Marken aus dem Speicher. Liefert (Zeilen, {Quelle: {label, ok, at, stale}}); eine ausgefallene
    Marke behält ihre Zeilen mit dem letzten guten Stand (stale)."""
    got = brands_stored()
    rows, state = foreign_rows([(s, d) for s, d, _ in got], views, now)
    for s, d, m in got:
        state[s["id"]] = store_src_state(s["name"], d, m)
    return rows, state


def store_src_state(label, data, meta, **extra):
    """Zustand einer Quelle für Geteilte Links: ok = letzter Versuch gut; at = Zeitpunkt des Stands; stale = Zeilen vom
    letzten guten Stand (Versuch fehlgeschlagen); ohne Stand: ok False, at leer."""
    m = meta or {}
    return dict({"label": label, "ok": bool(m.get("ok")) and data is not None, "at": m.get("at") or "",
                 "stale": bool(m) and not m.get("ok") and data is not None}, **extra)


def brands_stored():
    """Die anderen Marken aus family.json mit ihrem gespeicherten Stand: [(Dienst, Antwort oder None, Meta oder None)]."""
    svcs = [s for s in family.load_register(FAMILY.path) if s["id"] in FOREIGN_SOURCES] if FAMILY_ON else []
    return [(s, STORE.data("brand:" + s["id"]), STORE.meta("brand:" + s["id"])) for s in svcs]


def brand_store(svc, data):
    """Antwort einer Marke in den Speicher (None = fehlgeschlagen, der alte Stand bleibt)."""
    if data is not None:
        STORE.put("brand:" + svc["id"], data)
    else:
        STORE.fail("brand:" + svc["id"])


def brand_refresh(key):
    """Nach einer Aktion: Stand einer Marke gleich neu holen, damit die Liste die Änderung zeigt."""
    svc = next((x for x in family.load_register(FAMILY.path) if x["id"] == key), None) if FAMILY_ON else None
    if svc and SHARES_ON:
        brand_store(svc, fetch_brand(svc))


def foreign_rows(brands, views, now):
    """Zeilen und Zustand aus den Antworten der Marken; Likes für ein Jahr speichern (Entscheid 79)."""
    rows, state, likes = [], {}, {}
    for s, data in brands:
        shares = data["shares"] if data else None
        state[s["id"]] = {"label": s["name"], "ok": shares is not None}
        for x in shares or []:
            r = foreign_row(s["id"], s["name"], x, views, now)
            if r:
                rows.append(dict(r, source=s["name"], sourceKey=s["id"]))
                if r["likes"] is not None:
                    likes[r["id"]] = (r["likes"], view_days(x.get("likeDays"), "likes"))
    try:
        store_likes(likes)  # Tageswerte ein Jahr behalten (Entscheid 79)
    except OSError as e:
        log(f"Likes speichern: {e}")
    return rows, state


# Statistik (Entscheide 86–93, docs/konzept-statistik.md): GET /api/stats liefert die Rohdaten aller Marken,
# Zeitraum und Marken-Filter rechnet die Seite. Feste Reihenfolge der Marken = Reihenfolge der Farben (Entscheid 93).
KIOSKS = hubmod.Kiosks(os.path.join(DATA_DIR, "kiosks.json"))  # Jobs-Hub: Collage- und Puzzle-Kioske mit eigenem SMART_HUB_KIOSK_API_KEY
KIOSK_PROMO = family.Kiosks.from_env(log)  # Werbesatz (Entscheid 206): angehakte Kiosks nach /family-state/kiosks.json, ohne Schlüssel
KIOSK_PROMO_ERR = ""


def kiosk_promo_sync():
    """Nach jeder Änderung im Register und beim Start; fällt nie, der Fehler steht in der Administration (Kioske)."""
    global KIOSK_PROMO_ERR
    try:
        KIOSK_PROMO.write(KIOSKS.promo_rows())
        KIOSK_PROMO_ERR = ""
    except OSError as e:
        KIOSK_PROMO_ERR = "Werbesatz nicht geschrieben: Ordner /family-state fehlt oder ist nicht beschreibbar. Die anderen Marken zeigen die Kiosks nicht."
        log(f"Kioske: Werbesatz nicht geschrieben ({type(e).__name__})")
HUB_CACHE = {}  # Jobs-Hub: letzte Sammlung {"at", "data"} für Startseite und Panel
HUB_STREAKS = hubmod.Streaks()  # Fehlversuche der Marken-Quellen im Jobs-Kasten, nur im Speicher (1.0.170)

# Drehscheibe Kontakte (Entscheid 207, contacts.py 1.0.1 mit hub=True): zentrales Adressbuch und Anfragen aller Marken.
# Ablage CONTACTS_DIR (Vorgabe DATA_DIR/contacts), Marke CONTACTS_BRAND (Vorgabe smart). Schlüssel
# SMART_HUB_API_KEY samt Name im Header, freiwillig ein eigener CONTACTS_KEY_<MARKE>; ohne antworten die internen Routen 401.
CONTACT_BOOK = contactsmod.Book(os.environ.get("CONTACTS_DIR", "").strip() or os.path.join(DATA_DIR, "contacts"),
                                os.environ.get("CONTACTS_BRAND", "").strip() or "smart", log=log)


# Einstellung «Kontaktverwaltung synchronisieren»: pro Marke Ja/Nein und interne Adresse (Vorgabe CONTACTS_URL_<MARKE>),
# nie die öffentliche aus family.json (NPM). Schlüssel bleiben im Stack. Mit dem gemeinsamen Schlüssel ist eine Marke erst
# dabei, wenn sie hier eingeschaltet ist; mit eigenem Schlüssel gilt sie ohne Eintrag als eingeschaltet.
def contact_members():
    """Marken, für die der gemeinsame Schlüssel gilt: alle aus family.json ausser Smart."""
    return [s["id"] for s in family.load_register(FAMILY.path) if s["id"] != CONTACT_BOOK.brand] if FAMILY_ON else []


CONTACT_SYNC = contacthub.Sync(os.path.join(DATA_DIR, "contacts-sync.json"), contacthub.brand_urls(os.environ), log,
                               default=lambda brand: brand in CONTACT_HUB.keys)
CONTACT_HUB = contacthub.Hub(CONTACT_BOOK, contacthub.brand_keys(os.environ), CONTACT_SYNC.urls, log,
                             enabled=CONTACT_SYNC.on, shared=SMART_HUB_API_KEY, members=contact_members)
CONTACT_MAX_BODY = 65536
# Smart-Daten je Kontakt, unvollständige Kontakte und Gruppen aus Kontakten: nur hier, nie im Abgleich (1.0.237)
CONTACT_SMART = contactsmart.Store(os.path.join(DATA_DIR, "contact_smart.json"), CONTACT_BOOK, REL_KINDS, REL_BACK)


def contact_code(code):
    """Code eines Kontakts oder einer Gruppe, solange es ihn noch gibt (unter «Personen» löschbar), sonst ""."""
    return code if code and code in known_codes() else ""


def contact_codes(ref):
    """Alle Codes eines Kontakts oder einer Gruppe, zuerst der, über den er teilt (1.0.238: aus «Personen» können es mehrere sein)."""
    data, codes = CONTACT_SMART.load(), known_codes()
    main = next((g.get("code") for g in data["groups"] if g["id"] == ref), None) or (data["contacts"].get(ref) or {}).get("code")
    return [c for c in dict.fromkeys([main] + [c for c, r in data["codes"].items() if r == ref]) if c and c in codes]


def contact_mirror(cid):
    """Hat der Kontakt einen Code, gelten seine Angaben auch dort: Übersicht /s/<Code>, Teilen und «Personen» lesen persons.json.
    Passwort, «deaktiviert» und Links gehören dem Code und bleiben unberührt."""
    c, r = CONTACT_SMART.person(cid), CONTACT_SMART.get(cid)
    codes = contact_codes(cid) if c else []
    for code in codes:
        names = load_rcpt()
        names[code] = CONTACT_SMART.name(cid)[:80]
        save_rcpt(names)
        update_person(code, contact=cid, first=c["first"], last=c.get("last") or None, email=c.get("email") or None,
                      phone=c.get("phone") or None, birth=c["birth"] if re.match(r"\d{4}-", c.get("birth") or "") else None,
                      greet=r.get("greet") or None, person=r.get("face") or "", sa=r.get("sa") or None, group=None, members=None)
    if codes:
        if contact_code(r.get("code")):
            contact_mirror_pic(codes[0], r.get("pic"))  # ein weiterer Code behält sein Bild
        contact_mirror_rel(cid)


def contact_mirror_rel(cid):
    """Beziehungen des Kontakts nach persons.json, in beide Richtungen. Was dort noch nicht entschieden ist (Prüfliste) oder zu
    einer Gruppe oder einem nicht übernommenen Code gehört, bleibt stehen."""
    with CONTACT_SMART.lock:
        data, codes = CONTACT_SMART.load(), known_codes()
        owner = {c: o for c, o in CONTACT_SMART.owners(data).items() if c in codes and CONTACT_SMART.person(o, data)}
        rel, pairs = (data["contacts"].get(cid) or {}).get("rel") or {}, set(data["pairs"])
        main = {c for c, o in owner.items() if (data["contacts"].get(o) or {}).get("code") == c}
        with _person_lock:
            persons, seen = load_persons(), set()
            before = json.dumps(persons, sort_keys=True)
            for a in [c for c, o in owner.items() if o == cid]:
                for b, o in owner.items():
                    if o == cid:
                        continue
                    pair, kind = "|".join(sorted((a, b))), rel.get(o)
                    has = b in ((persons.get(a) or {}).get("rel") or {}) or a in ((persons.get(b) or {}).get("rel") or {})
                    if kind and (has and pair in pairs or not has and {a, b} <= main):
                        for x, y, k in ((a, b, kind), (b, a, REL_BACK.get(kind, kind))):
                            persons.setdefault(x, {}).setdefault("rel", {})[y] = k
                        seen.add(pair)
                    elif has and not kind and pair in pairs:
                        for x, y in ((a, b), (b, a)):
                            ((persons.get(x) or {}).get("rel") or {}).pop(y, None)
            if json.dumps(persons, sort_keys=True) != before:
                save_persons(persons)
        if seen - pairs:
            data["pairs"] += sorted(seen - pairs)
            CONTACT_SMART.save(data)


def contact_mirror_pic(code, pic):
    pics = load_pics()
    if (pics.get(code) or {}) != (pic or {}):
        if pic:
            pics[code] = pic
        else:
            pics.pop(code, None)
        save_pics(pics)


def contact_mirror_group(gid):
    """Wie contact_mirror für eine Gruppe; Mitglieder sind dort die Codes jener Kontakte, die schon einen haben,
    dazu Mitglieder, die noch nicht übernommen sind."""
    g, own = CONTACT_SMART.group(gid), CONTACT_SMART.owners()
    codes = contact_codes(gid)
    mine = [(contact_codes(c), c) for c in g["members"]]
    for code in codes:
        names = load_rcpt()
        names[code] = g["name"][:80]
        save_rcpt(names)
        old = person_rec(code).get("members") or []
        keep = [c for c in old if c not in own or own[c] in g["members"]]
        mem = keep + [cs[0] for cs, _ in mine if cs and not set(cs) & set(keep)]
        if g.get("auto"):  # «Alle Kontakte»: berechnet, hier würde die Liste veralten (Sperren) und Mails gingen an alle
            mem = []
        # Gruppen haben keine Immich-Person; E-Mail und übrige Angaben des Codes bleiben unter «Personen» stehen
        face = {"person": "", "sa": None} if person_rec(code).get("person") else {}
        update_person(code, contact=gid, group=True, greet=g.get("greet") or None, members=mem or None, **face)
    for code, r in load_persons().items():  # eine Gruppe ist nie Mitglied einer Gruppe
        if set(r.get("members") or []) & set(codes):
            update_person(code, members=[c for c in r["members"] if c not in codes] or None)
    if codes and contact_code(g.get("code")):
        contact_mirror_pic(codes[0], g.get("pic"))


# ------------------------------------------------------------ Übernahme aus «Personen» (1.0.238)
# Nach der Übernahme führt der Kontakt. contact_mirror* schreibt ihn nach persons.json, contact_follow trägt Änderungen aus den
# alten Dialogen zum Kontakt. So lesen beide Ansichten denselben Stand.
def follow_apply(before):
    errs, now, owner = [], follow_state(), CONTACT_SMART.owners()
    for code in [c for c, r in before.items() if r and not now.get(c)]:  # Code gelöscht oder stillgelegt
        CONTACT_SMART.drop_code(code, known_codes())
        contact_refresh(owner[code])
    for code, old in before.items():
        new = now.get(code)
        ref = CONTACT_SMART.owners().get(code)
        if not old or not new or new == old or not ref:
            continue
        diff = {k for k in {*old, *new} if (old.get(k) or "") != (new.get(k) or "")}
        try:
            follow_one(code, ref, old, new, diff)
        except (ValueError, contactsmart.Missing) as e:
            msg = contactimport.Import._why(e) if isinstance(e, contactsmod.ContactError) else str(e)
            errs.append(f"«{old['name'] or person_name(code)}» ist ein Kontakt: {msg}")
        contact_refresh(CONTACT_SMART.owners().get(code) or ref)
    return errs


def contact_refresh(ref):
    if ref in {g["id"] for g in CONTACT_SMART.groups()}:
        contact_mirror_group(ref)
    else:
        contact_mirror(ref)


def follow_one(code, ref, old, new, diff):
    owner, grp = CONTACT_SMART.owners(), ref in {g["id"] for g in CONTACT_SMART.groups()}
    if bool(new.get("group")) != grp:
        raise ValueError("Aus einer Gruppe wird keine Person und umgekehrt")
    main = (CONTACT_SMART.group(ref) if grp else CONTACT_SMART.get(ref)).get("code") == code
    if grp:
        g, b = CONTACT_SMART.group(ref), {}
        if "name" in diff and new["name"]:
            b["name"] = new["name"]
        if "greet" in diff:
            b["greet"] = new.get("greet") or ""
        if "members" in diff:
            was, cur = ({owner.get(c) for c in r.get("members") or []} for r in (old, new))
            add = [owner[c] for c in new.get("members") or [] if owner.get(c)]
            b["members"] = list(dict.fromkeys([m for m in g["members"] if m in cur or m not in was] + add))
        CONTACT_SMART.edit_group(ref, b)
        if "pic" in diff and main:
            CONTACT_SMART.set_group(ref, pic=new["pic"])
        return
    base = {k: new.get(k) or "" for k in diff & set(contactimport.BASE)}
    if base:
        rec, who = CONTACT_SMART.person(ref), (AUTH.load() or {}).get("user", "") or "admin"
        body = {**{k: rec.get(k) for k in contactsmod.FIELDS}, **base}
        if CONTACT_BOOK.contact(ref):
            CONTACT_BOOK.edit_contact(ref, body)
            CONTACT_HUB.changed()
        else:
            rec, full = CONTACT_SMART.edit_incomplete(ref, body, who)
            ref = rec["id"]  # vollständig geworden: neue ID im Adressbuch
            if full:
                CONTACT_HUB.changed()
    if diff & {"name", "first", "last"}:
        full = contactsmart.full_name(CONTACT_SMART.person(ref))
        CONTACT_SMART.update(ref, name="" if new["name"] == full else new["name"])
    if "greet" in diff:
        CONTACT_SMART.update(ref, greet=new.get("greet"))
    if "person" in diff:
        CONTACT_SMART.set_face(ref, new.get("person") or "")
    if diff & {"person", "sa"}:
        CONTACT_SMART.update(ref, sa=new.get("sa"))
    if "pic" in diff and main:
        CONTACT_SMART.update(ref, pic=new["pic"])
    if "rel" in diff:
        a, b = old.get("rel") or {}, new.get("rel") or {}
        for c in {*a, *b}:
            o = owner.get(c)
            if a.get(c) != b.get(c) and o and o != ref and CONTACT_SMART.person(o):
                CONTACT_SMART.put_rel(ref, o, b.get(c) or "", "|".join(sorted((code, c))))


def code_album_counts(codes, persons, links=None):
    """Geteilte Alben pro Code wie in «Personen»: alte Freigaben und Links mit der Adresse <Code>-…, jedes Album einmal.
    Ohne Immich zählen nur die alten Freigaben."""
    links = links or []
    of, out = {x["slug"]: x["albumId"] for x in links}, {}
    mine = {}
    for x in links:
        mine.setdefault(slug_code(x["slug"], codes), []).append(x["slug"])
    for code, c in codes.items():
        off = (persons.get(code) or {}).get("off")
        slugs = [e["slug"] for e in off.get("links") or [] if e.get("aid")] if off else [sl for _, sl in c["albums"]] + mine.get(code, [])
        out[code] = len({of.get(sl) or sl for sl in slugs})
    return out


# Die Links für die Prüfliste kurz behalten: Sie rechnet bei jeder Wahl neu. Die Namen der Gesichter liegen im Personen-Speicher
IMPORT_KEEP = 600
_import_links = {"at": 0, "v": None}
_import_lock = threading.Lock()


def import_links(fresh=False):
    """None, wenn Immich nicht antwortet (das wird nicht behalten)."""
    with _import_lock:
        c = _import_links
        if fresh or c["v"] is None or time.time() - c["at"] > IMPORT_KEEP:
            try:
                v = album_links()
            except Exception as e:
                log(f"Übernahme: Links nicht lesbar ({type(e).__name__}), Alben unvollständig gezählt")
                v = None
            c.update(at=time.time(), v=v)
        return c["v"]


def import_warm():
    """Links im Voraus holen, damit die Prüfliste nicht wartet.
    Beim Öffnen kommen sie frisch (album_links behält sie selbst 60 s), sonst fehlen eben geteilte Alben."""
    t = threading.Thread(target=import_links, args=(True,), daemon=True)
    t.start()
    return t


def contact_import(fresh=False, immich=True, opened=False):
    """opened: Liste wird geöffnet. fresh: Gesichter neu aus Immich (Übernahme). Die Alben ordnen nur die Codes, dort gilt derselbe Stand wie in der Liste.
    immich=False: ohne Abfrage, genügt für count()."""
    persons, names, pics, codes = load_persons(), load_rcpt(), load_pics(), known_codes()
    links = faces = None
    if immich:
        links, faces = import_links(opened), pgroup_names() if fresh else names_shown()
    count = code_album_counts(codes, persons, links)
    src = {"persons": persons, "names": names, "pics": pics, "pgroups": load_pgroups(), "faces": faces, "split": name_split,
           "codes": {c: {"label": person_label(c, x, names), "albums": count[c]} for c, x in codes.items()}}
    return contactimport.Import(CONTACT_SMART, src, REL_KINDS, REL_BACK)


def contact_import_count():
    """Offene Einträge für den Hinweis bei «Kontakte», ohne Immich."""
    return contact_import(immich=False).count()


def contact_import_view(picks, opened=False):
    """Prüfliste für die Oberfläche: nur, was sie zeigt, dazu Bildadressen und Namen der Smart-Alben."""
    p = contact_import(opened=opened).plan(picks)
    show = {"pic": pic_url, "face": lambda v: pic_url({"person": v}), "sa": lambda v: (get_def(v) or {}).get("name") or v}
    for it in p["items"]:
        it.pop("parts", None)
        it["pic"] = pic_url(it.get("pic") or ({"person": it["face"]} if it.get("face") else {}))
        for f in it["fields"]:
            f["values"] = [{"by": v["by"], "v": show.get(f["f"], str)(v["v"])} for v in f["values"]]
    return p


def contact_backup():
    """Sicherung vor der Übernahme: Ordner in DATA_DIR mit allen Dateien, die sie ändert. Antwort: Name des Ordners."""
    base = name = f"backup-kontakte-{datetime.now():%Y%m%d-%H%M%S}"
    n = 1
    while os.path.exists(os.path.join(DATA_DIR, name)):
        n += 1
        name = f"{base}-{n}"
    path = os.path.join(DATA_DIR, name)
    os.makedirs(path)
    for f in (PERSON_FILE, RCPT_FILE, PIC_FILE, PGROUP_FILE, CONTACT_SMART.path):
        if os.path.exists(f):
            shutil.copy2(f, path)
    if os.path.isdir(CONTACT_BOOK.root):
        shutil.copytree(CONTACT_BOOK.root, os.path.join(path, "contacts"))
    return name


def contact_import_apply(picks, who):
    """Gewählte Einträge übernehmen. Ohne Sicherung keine Übernahme (ein Fehler dort bricht ab)."""
    if not isinstance(picks, dict) or not picks:
        raise ValueError("Nichts gewählt")
    imp = contact_import(fresh=True)  # fragt Immich, darum vor der Sperre
    with CONTACT_SMART.lock, _person_lock:
        backup = contact_backup()
        out = imp.apply(picks, who)
        CONTACT_SMART.ensure_pages(known_codes())
        for ref in out.pop("refs"):
            contact_refresh(ref)
    if out.pop("book"):
        CONTACT_HUB.changed()
    n = sum(out["done"].values())
    protocol(f"Aus «Personen» übernommen: {n} Einträge, Sicherung {backup}")
    return {**out, "backup": backup}


def contact_to_group(cid):
    """Kontakt in eine Personengruppe umwandeln: Codes, Links, Passwort, Zugang und Bild bleiben, der Kontakt verschwindet in allen
    Marken. Ohne Sicherung keine Umwandlung. Antwort: {"group", "backup"}."""
    with CONTACT_SMART.lock, _person_lock:
        if not CONTACT_SMART.person(cid):
            raise contactsmart.Missing("Kontakt nicht gefunden")
        if CONTACT_BOOK.contact(cid) and CONTACT_BOOK.blocked(cid):  # eine Gruppe kennt keine Sperre, sie ginge still verloren
            raise ValueError("Der Kontakt ist gesperrt. Bitte zuerst die Sperre aufheben.")
        backup, full = contact_backup(), bool(CONTACT_BOOK.contact(cid))
        g = CONTACT_SMART.to_group(cid)
        codes = set(contact_codes(g["id"]))
        persons = load_persons()
        for code, r in persons.items():  # eine Gruppe hat keine Beziehungen
            rel = r.get("rel") or {}
            keep = {} if code in codes else {k: v for k, v in rel.items() if k not in codes}
            if keep != rel:
                r["rel"] = keep
                if not keep:
                    r.pop("rel")
        save_persons(persons)
        if full:
            CONTACT_BOOK.delete_contact(cid)
        CONTACT_SMART.ensure_pages(known_codes())
        contact_mirror_group(g["id"])
    if full:
        CONTACT_HUB.changed()
    protocol(f"Kontakt «{g['name']}» in eine Personengruppe umgewandelt, Sicherung {backup}")
    return {"group": g["id"], "backup": backup}


def contact_share_code(kind, ref):
    """Erstes Teilen: Code mit Übersicht /s/<Code> anlegen. Hat der Kontakt oder die Gruppe schon einen, gilt der."""
    with CONTACT_SMART.lock:
        rec = CONTACT_SMART.group(ref) if kind == "group" else CONTACT_SMART.get(ref)
        code = contact_code(rec.get("code"))
        if not code:
            if kind == "group":
                code = new_person(name=rec["name"], group=True, code=rec.get("spare") or "")["code"]
                CONTACT_SMART.set_group(ref, code=code, spare="")
            else:
                c = CONTACT_SMART.person(ref)
                if not c:
                    raise contactsmart.Missing("Kontakt nicht gefunden")
                code = new_person(first=c["first"][:40], last=(c.get("last") or "")[:60], code=rec.get("spare") or "")["code"]
                CONTACT_SMART.update(ref, code=code, spare=None)
        (contact_mirror_group if kind == "group" else contact_mirror)(ref)
        if kind != "group":  # Gruppen, in denen der Kontakt ist, kennen seinen Code erst jetzt
            for g in CONTACT_SMART.groups():
                if ref in g["members"]:
                    contact_mirror_group(g["id"])
    return {"code": code, "overview": ov_url(code)}


def contact_access(kind, ref, b):
    """Zugang ändern: what=overview (Albumübersicht, auch für Gruppen) oder page (persönliche Seite).
    do=new ersetzt nur die Adresse der Landingpage, geteilte Alben und ihre Links bleiben."""
    what, new = b.get("what"), b.get("do") == "new"
    if what == "page" and kind == "contact":
        page = CONTACT_SMART.get(ref).get("page") or {}
        if b.get("do") == "release":  # Marke bestätigt den Widerruf nicht: nach 24 Stunden trotzdem öffnen
            r = page.get("revoke") or {}
            if not r.get("open") or time.time() - r["before"] < HP_RELEASE_SEC:
                raise ValueError("Freigeben geht erst 24 Stunden nach «Link erneuern»")
            CONTACT_SMART.set_page(ref, revoke=dict(r, released=True))
            page_sync()
            return "trotz offenem Widerruf freigegeben"
        CONTACT_SMART.set_page(ref, renew=new, **({} if new else access_fields(b, page)))
        if new:
            revoke_start(ref)
        page_sync()
    elif what == "overview":
        rec = CONTACT_SMART.group(ref) if kind == "group" else CONTACT_SMART.get(ref)
        code = contact_code(rec.get("code"))
        ov = dict(person_rec(code).get("ov") or {}) if code else {}
        f = {"addr": contactsmart.new_code(), "off": None} if new else access_fields(b, ov)
        code = code or contact_share_code(kind, ref)["code"]  # erst nach der Prüfung anlegen
        ov = {k: v for k, v in {**ov, **f}.items() if v is not None}
        update_person(code, ov=ov or None)
    else:
        raise ValueError("what: overview oder page")
    return "neuer Link" if new else "Gültigkeit geändert" if "until" in b else "aktiviert" if b["do"] == "on" else "deaktiviert"


def contact_spare(code):
    """Vorgemerkte Albumübersicht (Kontakt oder Gruppe, noch nichts geteilt): {"name", "pic"}, sonst None."""
    hit = CONTACT_SMART.spare(code) if NEW_CODE.fullmatch(code or "") else None
    if not hit:
        return None
    if hit[0] == "group":
        g = CONTACT_SMART.group(hit[1])
        return {"name": g["name"], "pic": g.get("pic") or {}}
    name = CONTACT_SMART.name(hit[1])
    return {"name": name, "pic": CONTACT_SMART.get(hit[1]).get("pic") or {}} if name else None


def code_pic(code):
    return load_pics().get(code) or (contact_spare(code) or {}).get("pic") or {}


def contact_unlink_code(code, *extra):
    """Kontakt oder Gruppe gelöscht: Code, Übersicht und Links bleiben, der Eintrag steht nur noch unter «Personen»."""
    for c in {code, *extra}:
        if contact_code(c):
            update_person(c, contact=None)


# Vor Store.forget (schon angemeldet), solange der Code noch beim Kontakt steht; auch bei Löschungen aus anderen Marken
CONTACT_BOOK.on_delete.insert(0, lambda cid: contact_unlink_code(*contact_codes(cid) or [""]))


def contact_pic(b):
    """Profilbild aus der Anfrage: Titelbild einer Immich-Person oder ein eigenes Foto, beides leer = keines."""
    if b.get("person"):
        if check_id(b["person"]) not in known_people():
            raise people_missing()
        return {"person": b["person"]}
    return {"asset": check_id(b["asset"])} if b.get("asset") else {}


def contact_face(cid, pid):
    """Immich-Gesicht verknüpfen (pid) oder lösen (""). Ohne Bild wird das Titelbild des Gesichts zum Profilbild."""
    if pid and check_id(pid) not in known_people():
        raise people_missing()
    r = CONTACT_SMART.set_face(cid, pid)
    if pid and not r.get("pic"):
        CONTACT_SMART.update(cid, pic={"person": pid})


def contact_sa(cid, def_id):
    """Personen-Smart-Album verknüpfen (höchstens eins) oder lösen (""); wie person_sa."""
    if def_id:
        d, rec = get_def(def_id), CONTACT_SMART.get(cid)
        face = rec.get("face")
        if not d:
            raise ValueError("Smart-Album nicht gefunden")
        if not face:
            raise ValueError("Zuerst eine Immich-Person verknüpfen")
        if def_id != rec.get("sa") and (formula_type(rule_tree(d), "person") != "person" or face not in (d.get("people") or [])):
            raise ValueError("Nur Smart-Alben vom Typ Person mit dieser Immich-Person")
    CONTACT_SMART.update(cid, sa=def_id)


def contact_views(kind, ref):
    """Öffnungen für das Blade «Statistik»: pro Tag und Objekt eine Zeile, neueste zuerst. Objekte: Albumübersicht,
    geteilte Alben, zugewiesene ZIP-Downloads und Upload-Bereiche (Aufrufe ihrer Seite) und beim Kontakt die Links der Marken.
    Marken ohne Tageswerte stehen mit Summe und letztem Aufruf in «sums», nicht erreichbare in «down».
    Die Zeilen aus den Gruppen eines Kontakts tragen «via» und zählen nicht zum Total: Den Link haben alle Mitglieder."""
    rec = CONTACT_SMART.group(ref) if kind == "group" else CONTACT_SMART.get(ref)
    if kind != "group" and not CONTACT_SMART.name(ref):
        raise contactsmart.Missing("Kontakt nicht gefunden")
    src = [(rec.get("code"), "", ref)]
    if kind != "group":
        src += [(g.get("code"), g["name"], g["id"]) for g in CONTACT_SMART.groups() if ref in g["members"]]
    given = contact_links()
    codes, stored, persons, links = known_codes(), load_views(), load_persons(), {}
    for x in links_view():
        alb = x.get("album") or {}
        links.setdefault(slug_code(x.get("slug") or "", codes), {})[x["id"]] = (
            alb.get("id") or x.get("albumId") or x["id"], alb.get("albumName") or "")
    total, last, since, rows = 0, "", "", {}
    for code, via, to in src:
        refs = {x["key"]: (x["kind"], x["id"], x["title"]) for x in given.get(to, [])}
        if code and code in codes:
            refs["code:" + code] = ("overview", "", "")
            for x in ((persons.get(code) or {}).get("off") or {}).get("links") or []:  # deaktiviert: Links ohne Adresse in Immich
                refs[x["id"]] = ("album", x.get("aid") or x["id"], x.get("title") or "")
            refs.update({k: ("album", *x) for k, x in (links.get(code) or {}).items()})
        for key, (obj, oid, title) in refs.items():
            e = stored.get(key) or {}
            for d, n in (e.get("days") or {}).items():
                r = rows.setdefault((d, to, obj, oid), {"date": d, "kind": obj, "title": title, "via": via, "views": 0})
                r["views"] += n
            if not via and e:
                total, last = total + e.get("views", 0), max(last, e.get("last") or "")
                since = min(x for x in (since, e.get("since") or "9") if x)
    sums, down = [], []
    for b in contact_grants(ref) if kind != "group" else []:
        if not b["up"]:
            down.append(b["name"])
        for g in b["items"]:
            for d, n in (g["days"] or {}).items():
                rows[(d, ref, b["brand"], g["id"])] = {"date": d, "kind": b["brand"], "title": g["title"], "via": "", "views": n}
            total, last = total + max(g["views"], sum((g["days"] or {}).values())), max(last, g["last"])
            if g["days"] is None and g["views"]:
                sums.append({"kind": b["brand"], "title": g["title"], "views": g["views"], "last": g["last"]})
    out = sorted(rows.values(), key=lambda r: (r["via"].casefold(), r["kind"] != "overview", r["title"].casefold()))
    out.sort(key=lambda r: r["date"], reverse=True)
    return {"views": total, "last": last, "since": "" if since == "9" else since, "rows": out, "sums": sums, "down": down}


def contact_links():
    """Zugewiesene ZIP-Downloads und Upload-Bereiche {Kontakt- oder Gruppen-ID: [Zeile]}, neueste zuerst."""
    to, views, out = CONTACT_SMART.load()["to"], load_views(), {}
    if not to:
        return out
    rows = [("zip", "zip", z, zip_url(z), z["status"] == "expired" or zipdl.is_expired(z)) for z in ZIPS.rows()] + \
           [("upload", "up", u, up_url(u), u["expired"]) for u in UPLOADS.rows()]
    for kind, pre, r, url, exp in sorted(rows, key=lambda x: x[2].get("created") or "", reverse=True):
        key = f"{pre}:{r['id']}"
        if key in to:
            v = views.get(key) or {}
            out.setdefault(to[key], []).append({
                "key": key, "kind": kind, "id": r["id"], "title": r["title"], "url": url, "until": r.get("day") or "",
                "state": "exp" if exp else "off" if r["off"] else "on", "views": v.get("views", 0), "last": v.get("last", "")})
    return out


def contact_assign(key, title, ref):
    """ZIP-Download oder Upload-Bereich zuweisen, "" = anonym. Im Protokoll steht kein Name."""
    CONTACT_SMART.set_to(key, ref)
    act(f"{'ZIP-Download' if key.startswith('zip:') else 'Upload-Bereich'} «{title}»: "
        + ("einem Kontakt oder einer Gruppe zugewiesen" if ref else "Zuweisung aufgehoben, wieder anonym"))


def contact_smart_view():
    """Smart-Daten aller Kontakte, unvollständige Kontakte und Gruppen für die Oberfläche."""
    codes, uses, persons = known_codes(), pgroup_uses(), load_persons()
    CONTACT_SMART.ensure_all()
    CONTACT_SMART.ensure_pages(codes)
    v, given, more = CONTACT_SMART.view(), contact_links(), {}
    for code, ref in CONTACT_SMART.owners().items():  # weitere Codes aus «Personen», ihre Links gelten weiter
        if code in codes:
            more.setdefault(ref, []).append(code)
    for cid in given:  # auch ein Kontakt ohne andere Smart-Daten
        if CONTACT_SMART.target(cid).get("kind") == "smart":
            v["contacts"].setdefault(cid, {})

    def overview(r):  # Albumübersicht: Adresse und Zugang, auch solange der Code erst vorgemerkt ist
        code, spare = r.get("code") if r.get("code") in codes else "", r.pop("spare", "")
        ov = (persons.get(code) or {}).get("ov") or {}
        if code or spare:
            r["ov"] = {"url": ov_url(code or spare, persons), "state": access_state(ov), "until": ov.get("until") or ""}
    for cid, r in v["contacts"].items():
        overview(r)
        r["links"] = given.get(cid, [])
        page = r.pop("page", None)
        if page:  # Adresse ohne Schlüssel; die ganze holt die Oberfläche erst beim Klick
            r["pg"] = page_admin(cid, page)
            r["pageUrl"] = r["pg"]["url"]
        r["picUrl"] = pic_url(r.get("pic") or {})
        if r.get("code") not in codes:
            r.pop("code", None)
        r["more"] = [c for c in more.get(cid, []) if c != r.get("code")]
    for g in v["groups"]:
        overview(g)
        g["links"] = given.get(g["id"], [])
        g["picUrl"], g["uses"] = pic_url(g.get("pic") or {}), uses.get(g["id"], 0)
        if g.get("code") not in codes:
            g["code"] = ""
        g["more"] = [c for c in more.get(g["id"], []) if c != g.get("code")]
    return dict(v, kinds=REL_KINDS)


def contact_wish_urls():
    """Adresse pro Marke für die Wunscharten: die interne, sonst die aus family.json. Ohne SMART_HUB_API_KEY keine."""
    if not SMART_HUB_API_KEY:
        return {}
    reg = family.load_register(FAMILY.path) if FAMILY_ON else []
    return {**{s["id"]: s["url"] for s in reg if s.get("url")}, **CONTACT_SYNC.urls()}


CONTACT_WISHES = contacthub.Wishes(
    lambda url: hubmod.fetch_json(url, SMART_HUB_API_KEY, timeout=contacthub.TIMEOUT)[:2], contact_wish_urls)


def contact_sync_view():
    """Marken für die Einstellung: alle aus family.json ausser Smart, dazu jede mit Schlüssel. Ohne Schlüsselwerte."""
    reg = [s for s in family.load_register(FAMILY.path) if s["id"] != CONTACT_BOOK.brand] if FAMILY_ON else []
    public = {s["id"]: s.get("url") or "" for s in reg}
    order = [s["id"] for s in reg] + sorted(b for b in CONTACT_HUB.keys if b not in public)
    out = []
    for b in order:
        if not contacthub.NAME.match(b):
            continue
        key = bool(CONTACT_HUB.key(b))
        out.append({"brand": b, "label": BRAND_LABELS.get(b, b), "key": key, "on": key and CONTACT_SYNC.on(b),
                    "url": CONTACT_SYNC.url(b), "urlFrom": CONTACT_SYNC.url_from(b), "public": public.get(b, ""),
                    "fetched": CONTACT_SYNC.fetched.get(b), "last": CONTACT_HUB.last.get(b)})
    return out


def contact_watch():
    """Fristen (contacts.expire) stündlich; gab es Grabsteine, erfahren es die Marken. Beim Start ein Hinweis an alle:
    vor dem Neustart verpasste sind nur im Speicher gemerkt."""
    CONTACT_HUB.changed()
    while True:
        try:
            r = CONTACT_BOOK.expire()
            CONTACT_SMART.sweep()
            CONTACT_SMART.ensure_pages()
            page_sync()
            revoke_run()
            if r["expired"]:
                log(f"contacts: {r['expired']} abgelaufen")
                CONTACT_HUB.changed()
        except Exception as e:  # der Faden darf nie sterben
            log(f"contacts: Fristen fehlgeschlagen ({type(e).__name__})")
        time.sleep(3600)

BRAND_LABELS = {"smart": "Smart-Album", "mosaik": "Mosaik", "collage": "Collage", "reels": "Reels", "timelapse": "Face-Timelapse", "puzzle": "Puzzle", "booklet": "Booklet", "duplicates": "Duplicates", "fold-image": "Fold-Image"}

# ------------------------------------------------------------------ Persönliche Homepage /p/
HP_FILE = os.path.join(DATA_DIR, "homepage.json")  # Einstellungen: Adressen von Event Tesserae (events) und Antragsformular (apply)
HP_GRANTS_SEC = 30  # so lange gelten die Einladungen eines Kontakts aus dem Speicher (Seite, Bilder, Weiterleitungen)
HP_RELEASE_SEC = 86400  # so lange nach «Link erneuern» sperrt eine Marke, die den Widerruf nicht bestätigt
_hp_lock, _hp_grants, _hp_mail_lock, _hp_revoke_lock = threading.Lock(), {}, threading.Lock(), threading.Lock()


def _hp_urls():
    try:
        with open(HP_FILE, encoding="utf-8") as f:
            v = json.load(f)
    except (OSError, ValueError):
        return {}
    return v if isinstance(v, dict) else {}


def events_url():
    return _http_url(_hp_urls().get("events"))


def apply_url():
    """Adresse des Antragsformulars von Event Tesserae (/antrag) für die Zeile «Event» der rechten Spalte."""
    return _http_url(_hp_urls().get("apply"))


def _set_hp_url(key, v, what):
    v = v.strip() if isinstance(v, str) else ""
    if v and (len(v) > 300 or not _http_url(v)):
        raise ValueError(f"{what}: Adresse muss mit http:// oder https:// beginnen")
    with _hp_lock:
        d = {**_hp_urls(), key: v}
        tmp = HP_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f)
        os.replace(tmp, HP_FILE)
    act(f"Einstellungen: Adresse {'geändert' if v else 'entfernt'} ({what})")


def set_events_url(v):
    _set_hp_url("events", v, "Event Tesserae")


def set_apply_url(v):
    _set_hp_url("apply", v, "Antragsformular")


def page_state(cid, page):
    """Zustand der Homepage: on, off, exp, lock (Kontakt gesperrt) oder revoke (neuer Link, Marken noch nicht alle bestätigt)."""
    if CONTACT_BOOK.contact(cid) and CONTACT_BOOK.blocked(cid):
        return "lock"
    r = page.get("revoke") or {}
    return "revoke" if r.get("open") and not r.get("released") else access_state(page)


def page_url(page):
    """Ganze Adresse mit Schlüssel: nur für die Mail, den Klick in der Verwaltung und den Abruf der Marken, nie protokollieren."""
    return f"{SHARE_URL}/p/{page['id']}/#{page['key']}"


def page_sync():
    """Feld page im Adressbuch nachführen: Link-ID und Adresse, solange die Homepage offen ist, sonst leer. Nie der Schlüssel."""
    changed = False
    for cid, page in CONTACT_SMART.pages().items():
        rec = CONTACT_BOOK.contact(cid)
        if not rec:
            continue
        lid, old = page["id"] if page_state(cid, page) in ("on", "lock") else "", rec.get("page") or {}
        if (old.get("id") or "") == lid and (not lid or old.get("origin") == SHARE_URL):
            continue
        try:
            CONTACT_BOOK.set_page(cid, lid, SHARE_URL)
            changed = True
        except (KeyError, ValueError) as e:
            log(f"Homepage: Abgleich nicht möglich ({type(e).__name__})")
    if changed:
        CONTACT_HUB.changed()


def code_contact(code):
    """Kontakt-ID hinter einem Code der Übersicht (auch vorgemerkt), None bei Gruppen und Codes ohne Kontakt."""
    ref = CONTACT_SMART.owners().get(code)
    if not ref:
        hit = CONTACT_SMART.spare(code)
        ref = hit[1] if hit and hit[0] == "contact" else None
    return ref if ref and CONTACT_SMART.person(ref) else None


def code_locked(code):
    """Gesperrter Kontakt: auch seine Albumübersicht ist zu."""
    cid = code_contact(code)
    return bool(cid and CONTACT_BOOK.contact(cid) and CONTACT_BOOK.blocked(cid))


def hp_grants(cid):
    """({Marke: Einladungen}, [Namen der Marken ohne Antwort]) eines Kontakts mit E-Mail, kurz gemerkt."""
    if not SHARES_ON or not (CONTACT_BOOK.contact(cid) or {}).get("email"):
        return {}, []
    with _hp_lock:
        for k in [k for k, v in _hp_grants.items() if v[0] < time.time() - HP_GRANTS_SEC]:
            del _hp_grants[k]
        if cid in _hp_grants:
            return _hp_grants[cid][1]
    svcs, res = [s for s in family.load_register(FAMILY.path) if s["id"] in GRANT_SOURCES], {}
    threads = [threading.Thread(target=lambda s=s: res.__setitem__(s["id"], raw_grants(s, cid)), daemon=True) for s in svcs]
    for t in threads:
        t.start()
    for t in threads:
        t.join(SHARES_TIMEOUT + 1)
    items = {b: [dict(g, title=g.get("title") or g.get("bookletName") or "") for g in v] for b, v in res.items() if v}
    out = items, [s["name"] for s in svcs if res.get(s["id"]) is None]
    with _hp_lock:
        _hp_grants[cid] = (time.time(), out)
    return out


def hp_rows(code, is_open, groups):
    """Sichtbare Alben einer Homepage als [(Titel, Link, [Gruppen], Angaben zum Link)], ohne gesperrte («Gültig ab»)."""
    meta = {x["slug"]: x for x in album_links()}
    own = (code_albums(code) or {}).get("albums") or [] if is_open else []
    rows = [(t, sl, frm, meta.get(sl, {})) for t, sl, frm in overview_albums(own, groups)]
    rows = [r for r in rows if not r[3].get("from")]
    rows.sort(key=lambda r: r[3].get("end") or "", reverse=True)
    rows.sort(key=lambda r: bool(r[2]))  # direkt geteilte zuerst, darin die neusten
    return rows


def hp_albums(cid):
    """Foto-Alben der Homepage: eigene und die offener Gruppen, jedes einmal. Wie auf /s/, nur ohne gesperrte («Gültig ab»)."""
    rec = CONTACT_SMART.get(cid)
    code = contact_code(rec.get("code")) or rec.get("spare") or ""
    if not code:
        return {"count": 0, "items": []}
    persons = load_persons()
    me, url = person_rec(code), ov_url(code, persons)
    is_open = not me.get("off") and access_state(me.get("ov") or {}) == "on"
    if is_open and me.get("pw"):
        return {"count": 0, "items": [], "locked": url}  # weder Titel noch Bilder, auch nicht die der Gruppen
    groups, items = overview_groups(code), []
    for t, sl, frm, m in hp_rows(code, is_open, groups):
        q = urllib.parse.quote(sl)
        it = {"name": t, "url": f"{SHARE_URL}/s/{q}"}
        if m.get("thumb") and not m.get("password"):
            it["thumb"] = f"{SHARE_URL}/api/assets/{urllib.parse.quote(m['thumb'])}/thumbnail?slug={q}"
        if frm:
            it["group"] = ", ".join(g["name"] for g in frm)
        items.append(it)
    out = {"count": len(items), "items": items, "groups": [{"name": g["name"], "url": g["url"]} for g in groups if g["lock"]]}
    if is_open:
        out["more"] = url
    return out


def hp_wishes(cid):
    """{Marke: erster Wunsch} für «Anfragen»; leer ohne E-Mail. Marken ohne Antwort fehlen."""
    if not (CONTACT_BOOK.contact(cid) or {}).get("email"):
        return {}
    down = set(hp_grants(cid)[1])
    brands = [s["id"] for s in family.load_register(FAMILY.path) if s["id"] != CONTACT_BOOK.brand and s["name"] not in down] if FAMILY_ON else []
    return {b: next(iter(w)) for b, w in CONTACT_WISHES.view(brands).items() if w}


def hp_view(cid, page):
    """Alles für die Startseite der Homepage. Enthält nie den Schlüssel und keine Adressen der Marken."""
    p, base = CONTACT_SMART.person(cid) or {}, pp.own_path("", page["id"])
    grants, down = hp_grants(cid)
    rec = CONTACT_SMART.get(cid)
    asked = CONTACT_BOOK.requests(state="open", contact=cid) if p.get("email") else []
    last = asked[0] if asked else None
    out = {"first": p.get("first") or "", "initials": homepage.initials(p.get("first"), p.get("last")),
           "lang": "en" if p.get("lang") == "en" else "de", "info_seen": bool(page.get("info")),
           "albums": hp_albums(cid), "invites": pp.invites(base, grants, time.time()),
           "events": {"url": events_url()} if events_url() else None, "greet": pp.greet(KIOSK_PROMO.read()),
           "requests": [{"brand": b, "name": BRAND_LABELS.get(b, b)} for b in hp_wishes(cid)],
           "request": {"brand": last["brand"], "name": last.get("reason") or BRAND_LABELS.get(last["brand"], last["brand"])} if last else None,
           "unreachable": down}
    out["side"] = pp.side(out["greet"], out["requests"], [{"brand": r["brand"], "name": r.get("reason") or BRAND_LABELS.get(r["brand"], r["brand"])}
                                                          for r in asked], apply_url())
    fold = next((r for r in asked if r["brand"] == ownphotos.FOLD), None)
    if fold and fold.get("wish") == ownphotos.FOLD_WISH:  # Rätselheft: Titel und Anzahl statt des Wunschtexts
        par = fold.get("params") or {}
        for row in out["side"]:
            if row["id"] == ownphotos.FOLD and row.get("open"):
                row["open"].update(title=par.get("title") or "", count=int(par["count"]) if str(par.get("count") or "").isdigit() else 0)
    out["make"] = own_brands(cid)
    out["made"] = [dict(w, thumb=base + "made/" + w.pop("id")) for w in OWN_PHOTOS.works(cid)]
    if pic_url(rec.get("pic") or {}):
        out["photo"] = base + "photo"
    return out


def hp_data(cid, page):
    """«Meine Daten»: Angaben und Verlauf des Kontakts."""
    p = CONTACT_SMART.person(cid) or {}
    hist = [{"t": page.get("created") or 0, "what": "created"}]
    if page.get("info"):
        hist.append({"t": page["info"], "what": "info"})
    hist += [{"t": t, "what": "mail"} for t in page.get("mails") or []]
    if CONTACT_BOOK.contact(cid):
        hist += [{"t": r.get("created") or 0, "what": "request", "title": r.get("reason") or BRAND_LABELS.get(r["brand"], r["brand"])}
                 for r in CONTACT_BOOK.requests(contact=cid)]
    return {"person": {k: p.get(k) or "" for k in ("first", "last", "email", "phone", "lang")},
            "history": sorted(hist, key=lambda h: -h["t"])}


def hp_request(cid, b):
    """Anfrage an eine Marke. Antwort: Fehlercode oder "". Pro Marke höchstens eine offene."""
    name, brand = " ".join(str(b.get("name") or "").split())[:200], str(b.get("brand") or "")
    if not name:
        return "reqName"
    wish = hp_wishes(cid).get(brand)
    if not wish:
        return "reqBrand"
    with _hp_mail_lock:
        if CONTACT_BOOK.open_request(cid, brand):
            return "reqOpen"
        CONTACT_BOOK.add_request(cid, wish, reason=name, brand=brand)
    CONTACT_HUB.changed()
    act(f"Homepage: Anfrage von {CONTACT_SMART.name(cid)} an {BRAND_LABELS.get(brand, brand)}")
    return ""


# ------------------------------------------------- «Etwas daraus machen» (1.0.257): eigene Fotos an Puzzle, Collage und Fold-Image
OWN_PHOTOS = ownphotos.Store(DATA_DIR)
OWN_ALL = "*"  # Freischaltung für die ganze Übersicht statt für ein Album
OWN_THUMB_SEC = 3600
_own_ok, _own_ok_lock = {}, threading.Lock()  # Vorgang -> bis wann die zweite Prüfung gilt (24 Bilder = eine Prüfung)


def own_kiosks():
    """{Marke: Kiosk}, an die Gäste Fotos geben können: angeschlossen, erreichbar, mit Kiosk-URL und passender Version."""
    out = {}
    for k in KIOSKS.public():
        if (k["type"] in ("puzzle", "collage") and k["type"] not in out and not k["paused"] and k["status"] == "online"
                and ownphotos.origin(k["publicUrl"]) and ownphotos.version_ok(k["type"], k.get("version"))):
            out[k["type"]] = k
    return out


def own_fold(cid):
    """Kann dieser Kontakt Fotos an Fold-Image geben? Nur mit E-Mail und wenn die Marke diese Anfrage kennt."""
    brand = ownphotos.FOLD
    return bool(FAMILY_ON and brand in hp_wishes(cid) and ownphotos.FOLD_WISH in (CONTACT_WISHES.view([brand]).get(brand) or {}))


def own_brands(cid):
    have = own_kiosks()
    return [b for b in ("puzzle", "collage") if b in have] + ([ownphotos.FOLD] if own_fold(cid) else [])


def own_form_origins():
    """Kiosk-Adressen für form-action der Homepage, auch gerade nicht erreichbarer Kioske."""
    urls = [k["publicUrl"] for k in KIOSKS.public() if k["type"] in ("puzzle", "collage") and not k["paused"]]
    return sorted({"https://" + urllib.parse.urlsplit(u).netloc for u in urls if ownphotos.origin(u)})


def own_unlock(cid, slug, pw):
    """(Name, Wert) der Freischaltung nach richtigem Passwort. Neues Passwort = anderer Wert, die alte gilt nicht mehr."""
    sig = hmac.new(ov_secret(), "\0".join(("own", cid, slug, pw)).encode(), hashlib.sha256).hexdigest()[:40]
    return "ow" + hashlib.sha256(slug.encode()).hexdigest()[:12], sig


def own_open(cid, slug, pw, have):
    name, val = own_unlock(cid, slug, pw)
    return hmac.compare_digest(str(have.get(name) or "").encode(), val.encode())


def own_link_pw(slug):
    """Passwort eines Album-Links, frisch aus Immich. Bleibt im Server."""
    return next((x.get("password") or "" for x in api("GET", "/shared-links") if x.get("slug") == slug), "")


def own_page_on(cid):
    page = CONTACT_SMART.get(cid).get("page")
    return bool(page and CONTACT_SMART.person(cid) and page_state(cid, page) == "on")


def own_albums(cid, have, fresh=False):
    """Alben zum Auswählen: [{slug, albumId, name, locked}] oder None, wenn zuerst das Passwort der Übersicht nötig ist.
    have: Freischaltungen (Cookies der Sitzung oder die im Ticket gemerkten)."""
    rec = CONTACT_SMART.get(cid)
    code = contact_code(rec.get("code")) or rec.get("spare") or ""
    if not code or not own_page_on(cid):
        return []
    if fresh:
        album_links(fresh=True)
    me = person_rec(code)
    is_open = not me.get("off") and access_state(me.get("ov") or {}) == "on"
    if is_open and me.get("pw") and not own_open(cid, OWN_ALL, me["pw"], have):
        return None
    off, seen, out, pws = OWN_PHOTOS.off(), set(), [], None
    for t, sl, _frm, m in hp_rows(code, is_open, overview_groups(code)):
        aid = m.get("albumId")
        if not aid or aid in off or aid in seen:
            continue
        seen.add(aid)
        locked = bool(m.get("password"))
        if locked and own_unlock(cid, sl, "")[0] in have:
            if pws is None:
                pws = {x.get("slug"): x.get("password") or "" for x in api("GET", "/shared-links")}
            locked = not (pws.get(sl) and own_open(cid, sl, pws[sl], have))
        out.append({"slug": sl, "albumId": aid, "name": t, "locked": locked})
    return out


def own_filter(album_id):
    return {"albumIds": {"any": [check_id(album_id)]}, "type": {"eq": "IMAGE"}}  # keine Videos


def own_has(album_id, ids):
    """Sind alle diese Fotos im Album? Fragt nur nach ihnen: Alle IDs eines grossen Albums zu laden dauert länger, als ein Kiosk wartet."""
    return ids <= search_ids(dict(own_filter(album_id), **{"or": [{"id": {"eq": check_id(i)}} for i in sorted(ids)]}))


def own_check(cid, photos, have):
    """Darf dieser Kontakt genau diese Fotos weitergeben? Immer mit frischem Stand aus Immich."""
    albums = {a["slug"]: a for a in own_albums(cid, have, fresh=True) or [] if not a["locked"]}
    want = {}
    for slug, pid in photos:
        want.setdefault(slug, set()).add(pid)
    return bool(want) and all(s in albums and own_has(albums[s]["albumId"], ids) for s, ids in want.items())


def own_recheck(rec):
    """Zweite Prüfung beim Einlösen. Fehler in Immich gelten als «nein»."""
    try:
        return own_check(rec["cid"], rec["photos"], rec.get("unlock") or {})
    except (ImmichError, ValueError, KeyError) as e:
        log(f"Eigene Fotos: Prüfung nicht möglich ({type(e).__name__})")
        return False


def own_selection(b, brand):
    """Auswahl aus der Anfrage: {"photos": [[Link, Foto], …]} in der Reihenfolge des Gastes, sonst None."""
    rows, (lo, hi) = b.get("photos"), ownphotos.COUNTS[brand]
    if not isinstance(rows, list) or not lo <= len(rows) <= hi:
        return None
    out = []
    for r in rows:
        if not (isinstance(r, list) and len(r) == 2 and all(isinstance(x, str) for x in r) and re.match(r"^[0-9a-fA-F-]{36}$", r[1])):
            return None
        out.append(r)
    return out if len({r[1] for r in out}) == len(out) else None


def own_start(cid, b, have):
    """Fotos an einen Kiosk geben → (Fehlercode, Antwort). Das Ticket steht nur in dieser Antwort, nie im Protokoll."""
    brand = b.get("brand")
    kiosk = own_kiosks().get(brand) if isinstance(brand, str) else None
    photos = own_selection(b, brand) if kiosk else None
    if not photos or not own_check(cid, photos, have):
        return "failed", None
    used = {n: have[n] for n in [own_unlock(cid, s, "")[0] for s in {p[0] for p in photos} | {OWN_ALL}] if n in have}
    try:
        ticket, track = OWN_PHOTOS.issue(cid, kiosk["id"], brand, photos, used, "en" if b.get("lang") == "en" else "de")
    except ownphotos.Busy:
        return "busy", None
    act(f"Homepage: {CONTACT_SMART.name(cid)} gibt {len(photos)} Foto(s) an {BRAND_LABELS[brand]}")
    return "", {"action": kiosk["publicUrl"].rstrip("/") + "/from-hub", "ticket": ticket, "track": track}


def own_wish(cid, b, have):
    """Rätselheft anfragen → Fehlercode oder "". Fold-Image holt die Fotos erst nach der Freigabe."""
    brand = ownphotos.FOLD
    photos = own_selection(b, brand) if own_fold(cid) else None
    if not photos or not own_check(cid, photos, have):
        return "failed"
    title, text = (" ".join(str(b.get(k) or "").split())[:n] for k, n in (("name", 100), ("wish", 180)))
    if not title:
        return "reqTitle"
    with _hp_mail_lock:
        if CONTACT_BOOK.open_request(cid, brand):
            return "reqOpen"
        used = {n: have[n] for n in [own_unlock(cid, s, "")[0] for s in {p[0] for p in photos} | {OWN_ALL}] if n in have}
        try:
            case = OWN_PHOTOS.wish(cid, photos, used)
        except ownphotos.Busy:
            return "busy"
        try:
            CONTACT_BOOK.add_request(cid, ownphotos.FOLD_WISH, params={"case": case, "count": str(len(photos)), "title": title},
                                     reason=text or title, brand=brand)
        except Exception:
            OWN_PHOTOS.drop(case)
            raise
    CONTACT_HUB.changed()
    act(f"Homepage: Anfrage von {CONTACT_SMART.name(cid)} an {BRAND_LABELS[brand]} mit {len(photos)} Foto(s)")
    return ""


def own_photos_page(cid, slug, cursor, have):
    """Eine Seite Fotos eines Albums mit unterschriebenen Vorschau-Pfaden, None = nicht erlaubt."""
    a = next((x for x in own_albums(cid, have) or [] if x["slug"] == slug and not x["locked"]), None)
    if not a:
        return None
    body = {"filter": own_filter(a["albumId"]), "size": 120, "withExif": False}
    if cursor:
        body["cursor"] = cursor
    r = api("POST", "/search/metadata", body).get("assets", {})
    return {"items": [{"id": x["id"], "thumb": f"make/{x['id']}/{own_thumb_sig(cid, x['id'])}"} for x in r.get("items", [])],
            "next": r.get("nextCursor")}


def own_thumb_sig(cid, pid, until=0):
    until = until or int(time.time()) // OWN_THUMB_SEC * OWN_THUMB_SEC + 2 * OWN_THUMB_SEC
    sig = hmac.new(ov_secret(), f"ownthumb\0{cid}\0{pid}\0{until}".encode(), hashlib.sha256).hexdigest()[:32]
    return f"{until}-{sig}"


def own_thumb(cid, pid, sig):
    """Vorschaubild, nur mit gültiger Unterschrift aus own_photos_page."""
    m = re.match(r"^(\d{10})-[0-9a-f]{32}$", sig)
    if not m or int(m[1]) < time.time() or not hmac.compare_digest(sig, own_thumb_sig(cid, pid, int(m[1]))):
        return None
    try:
        return api("GET", f"/assets/{check_id(pid)}/thumbnail?size=thumbnail", raw=True)
    except (ImmichError, ValueError):
        return None


def own_image(pid):
    """Bild für Kiosk oder Fold-Image, verkleinert und ohne Angaben zu Ort und Kamera. Rohdaten kann Pillow nicht lesen: dann die Vorschau."""
    if not previews.load_pil(PREVIEW.pylib, PREVIEW.install, log):
        raise RuntimeError("Pillow fehlt")
    from PIL import Image, ImageOps
    for path in ("original", "thumbnail?size=preview"):
        try:
            return ownphotos.plain_image(api("GET", f"/assets/{check_id(pid)}/{path}", raw=True)[0], Image, ImageOps)
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
            continue
    raise RuntimeError("Bild nicht lesbar")


def own_case_ok(case, rec):
    """Rechte vor dem Abholen durch Fold-Image nochmals prüfen, für alle Bilder eines Vorgangs einmal pro Minute."""
    with _own_ok_lock:
        if _own_ok.get(case, 0) > time.time():
            return True
    if not own_recheck(rec):
        return False
    with _own_ok_lock:
        for k in [k for k, t in _own_ok.items() if t < time.time()]:
            del _own_ok[k]
        _own_ok[case] = time.time() + 60
    return True


def own_pil():
    if not previews.load_pil(PREVIEW.pylib, PREVIEW.install, log):
        return None
    from PIL import Image
    return Image


def own_clean():
    """Job: Abgelaufenes, abgelehnte Anfragen und Vorgänge gelöschter Kontakte weg."""
    for r in CONTACT_BOOK.requests(brand=ownphotos.FOLD):
        case = (r.get("params") or {}).get("case")
        if case and r.get("state") == "rejected":
            OWN_PHOTOS.drop(case)
    for cid in OWN_PHOTOS.contacts():
        if not CONTACT_SMART.person(cid):
            OWN_PHOTOS.forget(cid)
    return {"removed": OWN_PHOTOS.clean()}


def hp_grant(cid, brand, gid):
    """(Dienst, Einladung) nur, wenn die Marke sie diesem Kontakt zuordnet, sonst (None, None)."""
    g = next((x for x in hp_grants(cid)[0].get(brand) or [] if str(x.get("id")) == gid), None)
    svc = g and next((s for s in family.load_register(FAMILY.path) if s["id"] == brand), None)
    return (svc, g) if svc else (None, None)


def hp_go(cid, brand, gid):
    """(Adresse, "") der Einladung frisch bei der Marke, sonst ("", Hinweis). Sie enthält den Schlüssel: nie merken oder protokollieren."""
    svc, _g = hp_grant(cid, brand, gid)
    if not svc:
        down = hp_grants(cid)[1]
        return "", "away" if any(s["id"] == brand and s["name"] in down for s in family.load_register(FAMILY.path)) else "gone"
    url = svc["url"].rstrip("/") + pp.GRANT_LINK_PATH.format(gid=gid) + "?contact=" + urllib.parse.quote(cid, safe="")
    code, body, _ms, _err = hubmod.fetch_json(url, SMART_HUB_API_KEY, timeout=SHARES_TIMEOUT)
    links = urllib.parse.urlsplit(SHARE_URL).netloc  # dort liegen die Gast-Links der Marken, nur https und genau dieser Host
    url = (pp.link_answer(body, svc["url"]) or (pp.link_answer(body, "https://" + links) if links else None)) if code == 200 else None
    return (url, "") if url else ("", "away")  # auch 404: die Marke kennt den Weg vielleicht noch nicht


def hp_thumb(cid, brand, gid):
    """(Bytes, Typ) des Vorschaubilds einer Einladung, None = keines. Der Pfad kommt von der Marke, die Adresse aus family.json."""
    svc, g = hp_grant(cid, brand, gid)
    path = (g or {}).get("thumb")
    if not isinstance(path, str) or not re.match(r"^/[^/\\\s][^\\\s]*$", path):
        return None
    req = urllib.request.Request(svc["url"].rstrip("/") + path, headers={"Authorization": f"Bearer {SMART_HUB_API_KEY}"})
    try:
        with urllib.request.urlopen(req, timeout=SHARES_TIMEOUT) as r:
            ctype, data = r.headers.get_content_type(), r.read(5 * 1024 * 1024 + 1)
    except Exception:  # noqa: BLE001  Netz, 404: die Kachel zeigt ihren Platzhalter
        return None
    return (data, ctype) if ctype in ("image/jpeg", "image/png", "image/webp", "image/gif") and len(data) <= 5 * 1024 * 1024 else None


def hp_can_mail(cid):
    """Seite des Kontakts, wenn der Link per Mail gehen kann, sonst None."""
    return CONTACT_SMART.get(cid)["page"] if cid and not hp_mail_missing(cid) else None


def hp_mail_missing(cid):
    """Warum der Link nicht per Mail gehen kann (Text für die Verwaltung), leer = geht. Nennt Einstellungen nur beim Namen, nie ihren Wert."""
    page = CONTACT_SMART.get(cid).get("page")
    if not page or page_state(cid, page) != "on":
        return "Die persönliche Homepage ist nicht offen. Zuerst aktivieren oder die Gültigkeit prüfen."
    if not (CONTACT_BOOK.contact(cid) or {}).get("email"):
        return "Beim Kontakt fehlt die E-Mail-Adresse."
    st = mailer.status()
    if st["configured"]:
        return ""
    # Ein Punkt beginnt mit dem Namen der Einstellung; beim Passwort ohne Benutzer fehlt der Benutzer
    names = ["SMTP_USER" if p.startswith("SMTP_PASSWORD") else p.split(" ", 1)[0] for p in st.get("problems") or []]
    return "Der Mailversand ist nicht eingerichtet. Fehlt oder stimmt nicht: " + ", ".join(names or ["SMTP_HOST"])


def hp_mail(cid, limit=True):
    """Link zur Homepage an die hinterlegte E-Mail-Adresse. False = nicht möglich oder Grenze erreicht. MailError vom Mailserver."""
    with _hp_mail_lock:
        page = hp_can_mail(cid)
        if not page:
            return False
        ok, sent = homepage.mail_allowed(page.get("mails"), int(time.time()))
        if limit and not ok:
            return False
        CONTACT_SMART.set_page(cid, mails=sent + [int(time.time())])  # vor dem Senden: auch Fehlversuche zählen
    c = CONTACT_BOOK.contact(cid)
    mailer.send(c["email"], *homepage.mail(c.get("first") or "", page_url(page), c.get("lang")))
    act(f"Homepage: Link an {CONTACT_SMART.name(cid)} geschickt")
    return True


def hp_mail_quiet(cid):
    try:
        hp_mail(cid)
    except Exception as e:  # noqa: BLE001  Der Besucher sieht immer dieselbe Antwort
        log(f"Homepage: Mail nicht geschickt ({type(e).__name__})")


def hp_delete(cid):
    """«Alles löschen»: Kontakt in allen Marken weg (Grabstein), Fotos und geteilte Alben bleiben."""
    name = CONTACT_SMART.name(cid)
    OWN_PHOTOS.forget(cid)
    if CONTACT_BOOK.contact(cid):
        CONTACT_BOOK.delete_contact(cid)
    else:
        codes = contact_codes(cid)
        CONTACT_SMART.delete_incomplete(cid)
        contact_unlink_code(*codes or [""])
    CONTACT_HUB.changed()
    act(f"Homepage: {name} hat die eigenen Daten gelöscht")


def revoke_start(cid):
    """Nach «Link erneuern»: Marken, die den alten Link kennen können, müssen ihn sperren. Bis dahin bleibt die neue Seite zu."""
    if not CONTACT_BOOK.contact(cid):
        return
    brands = [s["brand"] for s in contact_sync_view() if s["key"] and s["on"] and (s["url"] or s["public"])]
    CONTACT_SMART.set_page(cid, revoke={"before": int(time.time()), "open": brands} if brands else None)
    if brands:
        threading.Thread(target=revoke_run, args=(cid,), daemon=True).start()


def revoke_run(only=None):
    """Offene Widerrufe schicken; 200 oder 404 (Marke kennt es nicht) bestätigt. Stündlich wiederholt, mehrfach unschädlich."""
    with _hp_revoke_lock:
        urls = {s["brand"]: s["url"] or s["public"] for s in contact_sync_view()}
        for cid, page in CONTACT_SMART.pages().items():
            r = page.get("revoke") or {}
            if only and cid != only or not r.get("open"):
                continue
            left = []
            for b in r["open"]:
                code = 404 if b not in urls else hubmod.fetch_json(
                    urls[b].rstrip("/") + pp.REVOKE_PATH.format(cid=cid), CONTACT_HUB.key(b), "POST", {"before": r["before"]}, SHARES_TIMEOUT)[0]
                if code not in (200, 404):
                    left.append(b)
            now = (CONTACT_SMART.get(cid).get("page") or {}).get("revoke") or {}
            if now.get("before") == r["before"]:  # inzwischen nochmals erneuert: der neue Lauf zählt
                CONTACT_SMART.set_page(cid, revoke=dict(now, open=left) if left else None)
    page_sync()


def page_admin(cid, page):
    """Homepage für die Verwaltung, ohne Schlüssel."""
    r = page.get("revoke") or {}
    return {"url": f"{SHARE_URL}/p/{page['id']}/", "state": access_state(page), "until": page.get("until") or "",
            "revoke": {"open": [BRAND_LABELS.get(b, b) for b in r["open"]], "released": bool(r.get("released")),
                       "can": time.time() - r["before"] >= HP_RELEASE_SEC} if r.get("open") else None}


HP_HINTS = {  # Zustand → (Code, Grund, Titel und Text DE, EN)
    "lock": (403, "gesperrt", ("Zugang gesperrt", "Dein Zugang ist gesperrt. Bitte melde dich bei der Person, die ihn dir gegeben hat."),
             ("Access blocked", "Your access is blocked. Please contact the person who gave it to you.")),
    "off": (403, "nicht-aktiv", ("Im Moment nicht verfügbar", "Diese Homepage ist im Moment nicht aktiv."),
            ("Not available right now", "This homepage is not active right now.")),
    "exp": (403, "abgelaufen", ("Abgelaufen", "Diese Homepage ist abgelaufen."), ("Expired", "This homepage has expired.")),
    "revoke": (503, "nicht-aktiv", ("Gleich so weit", "Dein neuer Link wird gerade eingerichtet. Bitte versuch es später nochmals."),
               ("Almost ready", "Your new link is being set up. Please try again later.")),
    "away": (503, "nicht-aktiv", ("Gerade nicht erreichbar", "Das lässt sich im Moment nicht öffnen. Bitte versuch es später nochmals."),
             ("Not reachable right now", "This cannot be opened at the moment. Please try again later.")),
    "gone": (404, "ungueltig", ("Nicht gefunden", "Dieser Link ist nicht (mehr) gültig."), ("Not found", "This link is not valid (any more)."))}


class HomepageRoutes:
    """/p/<Link-ID>/ auf dem öffentlichen Port, Teil von LinkHandler. Der Schlüssel kommt nur einmal, im Körper von auth."""

    def same_origin(self):
        o = self.headers.get("Origin")
        own = {self.headers.get("Host") or "", self.headers.get("X-Forwarded-Host") or "",
               urllib.parse.urlparse(SHARE_URL).netloc, urllib.parse.urlparse(PUBLIC_URL).netloc} - {""}
        return not o or urllib.parse.urlparse(o).netloc in own

    def hp_hint(self, state):
        code, grund, de, en = HP_HINTS[state]
        lang = auth_lang(self.headers)
        t, b = en if lang == "en" else de
        return self.reply(code, hint_html(t, f"<p>{b}</p>", grund, lang), csp=WAIT_CSP)

    def hp_err(self, code, err):
        return self.jsend(code, {"error": homepage.TEXTS["de"]["srv." + err], "error_code": err})

    def hp_key(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == pp.COOKIE:
                return v
        return ""

    def hp_file(self, name):
        f = homepage.static(name)
        if not f:
            return self.reply(404, PAGE.format(title="Nicht gefunden", body=""))
        self.send_response(200)
        for k, v in {"Content-Type": f[1], "Content-Length": str(len(f[0])), "Cache-Control": "public, max-age=3600",
                     "X-Content-Type-Options": "nosniff", "X-Robots-Tag": "noindex, nofollow"}.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(f[0])

    def hp_get(self, rest, ip):
        if len(rest) == 1 and rest[0] == "geloescht":
            en = auth_lang(self.headers) == "en"
            return self.reply(200, card_html("en" if en else "de", "Deleted" if en else "Gelöscht",
                              "<p>Your details have been deleted.</p>" if en else "<p>Deine Angaben sind gelöscht.</p>"), csp=WAIT_CSP)
        if len(rest) == 1 and rest[0] in homepage.STATIC:
            return self.hp_file(rest[0])
        lid, sub = pp.split(rest)
        cid, page = CONTACT_SMART.by_page(lid) if lid else (None, None)
        if not cid:
            note_fail(ip)
            return self.hp_err(410, "gone") if sub[:1] == ["api"] else self.hp_hint("gone")
        state = page_state(cid, page)
        if state != "on":
            return self.hp_err(410, "gone") if sub[:1] == ["api"] else self.hp_hint(state)
        if not sub:
            origin = "{0.scheme}://{0.netloc}".format(urllib.parse.urlparse(SHARE_URL))
            lang = (CONTACT_SMART.person(cid) or {}).get("lang") or auth_lang(self.headers)
            body, csp = homepage.render(lid, lang, VERSION, (origin,), SHARE_URL, own_form_origins(),
                                        (HP_UMAMI_JS, umami_links_attrs(), UMAMI_ORIGIN) if UMAMI_LINKS else None)
            return self.reply(200, body, csp=csp)
        if not pp.key_ok(page, self.hp_key()):  # Seite ohne Cookie: kein Fehlversuch, der Schlüssel fehlt nur
            return self.hp_err(410, "gone") if sub[0] == "api" else self.hp_hint("gone")
        if sub == ["api"]:
            return self.jsend(200, hp_view(cid, page))
        if sub == ["api", "meine-daten"]:
            return self.jsend(200, hp_data(cid, page))
        if sub == ["photo"]:
            rec = CONTACT_SMART.get(cid)
            code = contact_code(rec.get("code")) or rec.get("spare") or ""
            try:
                img = pic_data(code) if code else None
            except (ImmichError, ValueError):
                img = None
            return self.image(*img) if img else self.reply(404, PAGE.format(title="Nicht gefunden", body="<p>Kein Bild.</p>"))
        if sub[:2] == ["api", "make"]:
            return self.own_get(cid, sub[2:])
        if sub[0] in ("make", "made"):
            img = own_thumb(cid, *sub[1:]) if sub[0] == "make" and len(sub) == 3 else None
            work = OWN_PHOTOS.thumb(cid, sub[1]) if sub[0] == "made" and len(sub) == 2 else None
            img = (work, "image/jpeg") if work else img
            return self.image(*img) if img else self.reply(404, PAGE.format(title="Nicht gefunden", body="<p>Kein Bild.</p>"))
        go, th = pp.parse_go(sub), pp.parse_go(sub, "thumb")
        if go:
            url, why = hp_go(cid, *go)
            return self.reply(302, location=url) if url else self.hp_hint(why)
        if th:
            img = hp_thumb(cid, *th)
            return self.image(*img) if img else self.reply(404, PAGE.format(title="Nicht gefunden", body="<p>Kein Bild.</p>"))
        return self.hp_hint("gone")

    def own_cookies(self):
        """Freischaltungen dieser Sitzung (Passwort eines Albums oder der Übersicht eingegeben)."""
        pairs = (part.strip().partition("=") for part in (self.headers.get("Cookie") or "").split(";"))
        return {k: v for k, _, v in pairs if re.match(r"^ow[0-9a-f]{12}$", k)}

    def own_get(self, cid, sub):
        """GET api/make = Alben zum Auswählen, api/make/photos?album=&cursor= = eine Seite Fotos, api/make/progress/<Kennung> = übertragene Fotos."""
        if len(sub) == 2 and sub[0] == "progress":
            out = OWN_PHOTOS.progress(cid, sub[1])
            return self.jsend(200, out) if out else self.hp_err(404, "failed")
        have = self.own_cookies()
        try:
            if not sub:
                rows = own_albums(cid, have)
                return self.jsend(200, {"locked": rows is None, "albums": [{k: a[k] for k in ("slug", "name", "locked")} for a in rows or []]})
            if sub == ["photos"]:
                q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
                out = own_photos_page(cid, q.get("album") or "", q.get("cursor"), have)
                return self.jsend(200, out) if out else self.hp_err(403, "failed")
        except (ImmichError, ValueError) as e:
            log(f"Eigene Fotos: Auswahl nicht möglich ({type(e).__name__})")
            return self.hp_err(502, "failed")
        return self.hp_err(404, "failed")

    def own_post(self, cid, page, sub, b, ip):
        """POST api/make/unlock {album, pw}, /start {brand, photos, lang}, /wish {photos, name, wish}."""
        have = self.own_cookies()
        try:
            if sub == ["unlock"]:
                rows, slug, given = own_albums(cid, have), str(b.get("album") or ""), str(b.get("pw") or "")
                if rows is None:
                    rec = CONTACT_SMART.get(cid)
                    slug, pw = OWN_ALL, person_rec(contact_code(rec.get("code")) or rec.get("spare") or "").get("pw") or ""
                else:
                    pw = own_link_pw(slug) if any(a["slug"] == slug for a in rows) else ""
                if not pw or not hmac.compare_digest(given.encode(), pw.encode()):
                    note_fail(ip)
                    return self.hp_err(403, "pw")
                name, val = own_unlock(cid, slug, pw)
                secure = "; Secure" if SHARE_URL.startswith("https") else ""
                return self.jsend(200, {"ok": True}, f"{name}={val}; Path={pp.own_path('', page['id'])}; HttpOnly; SameSite=Strict{secure}")
            if sub == ["start"]:
                err, out = own_start(cid, b, have)
                return self.hp_err(429 if err == "busy" else 400, err) if err else self.jsend(200, out)
            if sub == ["wish"]:
                err = own_wish(cid, b, have)
                return self.hp_err(429 if err == "busy" else 400, err) if err else self.jsend(200, hp_view(cid, page))
        except (ImmichError, ValueError) as e:
            log(f"Eigene Fotos: Übergabe nicht möglich ({type(e).__name__})")
            return self.hp_err(502, "failed")
        return self.hp_err(404, "failed")

    def hp_post(self, rest, ip):
        try:  # zuerst lesen: Bleibt der Inhalt liegen, bricht die Verbindung ab, bevor die Absage ankommt
            n = int(self.headers.get("Content-Length") or 0)
            b = json.loads(self.rfile.read(n).decode("utf-8") or "{}") if 0 <= n <= 4096 else None
        except ValueError:
            b = None
        if not self.same_origin():
            return self.jsend(403, {"error": "Nicht erlaubt"})
        lid, sub = pp.split(rest)
        cid, page = CONTACT_SMART.by_page(lid) if lid else (None, None)
        if not cid:
            note_fail(ip)
        if not cid or page_state(cid, page) != "on":
            return self.hp_err(410, "gone")
        if not isinstance(b, dict):
            return self.hp_err(400, "failed")
        secure = SHARE_URL.startswith("https")
        path = pp.own_path("", lid)
        if sub == ["api", "auth"]:
            key = str(b.get("key") or "")
            if not pp.key_ok(page, key):
                note_fail(ip)
                return self.hp_err(410, "gone")
            return self.jsend(200, hp_view(cid, page), pp.auth_cookie(key, path, secure)["Set-Cookie"])
        if not pp.key_ok(page, self.hp_key()):
            return self.hp_err(410, "gone")
        if sub == ["api", "info-seen"]:
            if not page.get("info"):
                page = CONTACT_SMART.set_page(cid, info=int(time.time()))
            return self.jsend(200, hp_view(cid, page))
        if sub == ["api", "request"]:
            if not pp.request_ok(b.get("brand")):  # Marke «In Entwicklung»
                return self.hp_err(409, "reqBrand")
            err = hp_request(cid, b)
            return self.hp_err(400, err) if err else self.jsend(200, hp_view(cid, page))
        if sub[:2] == ["api", "make"]:
            return self.own_post(cid, page, sub[2:], b, ip)
        if sub == ["api", "loeschen"]:
            hp_delete(cid)
            return self.jsend(200, {"ok": True}, pp.clear_cookie(path, secure)["Set-Cookie"])
        return self.hp_err(404, "failed")

    def hp_send(self, code):
        """Knopf auf /s/<Code>: Link per Mail. Immer dieselbe Antwort, ob und wohin eine Mail geht, erfährt niemand."""
        if self.headers.get("Sec-Fetch-Site") == "cross-site":  # Origin ist hier «null» (Referrer-Policy)
            return self.reply(403, PAGE.format(title="Nicht erlaubt", body=""))
        cid = code_contact(code)
        if cid:
            threading.Thread(target=hp_mail_quiet, args=(cid,), daemon=True).start()
        en, back = auth_lang(self.headers) == "en", "/s/" + urllib.parse.quote(ov_addr(code))
        t, b, z = ("Link sent", "The link is on its way to your email address.", "Back") if en else \
            ("Link unterwegs", "Der Link ist unterwegs an deine E-Mail-Adresse.", "Zurück")
        return self.reply(200, card_html("en" if en else "de", t, f'<p>{b}</p><p><a href="{back}">{z}</a></p>'), csp=WAIT_CSP)


KIOSK_WATCH = int(os.environ.get("KIOSK_WATCH_SEC") or 300)  # Wächter: Kioske alle 5 min abfragen (0 = aus, Tests)
hubmod.KIOSK_DOWN_SECS = int(os.environ.get("KIOSK_DOWN_MIN") or 15) * 60  # ntfy erst nach 3 Fehlern in Folge und so lange (Tests: 0)
KIOSK_STATS_FILE = os.path.join(DATA_DIR, "kiosk_stats.json")  # letzte gute Zahlen pro Kiosk (pausiert: bleiben in der Statistik)
_kiosk_stats_lock = threading.Lock()


def kiosk_record(kid, ok, code=0, version=""):
    """Ergebnis eines Abrufs festhalten; beim Ausfall (3 Fehler in Folge, KIOSK_DOWN_MIN) und bei der Entwarnung ntfy."""
    kiosk_event(kid, KIOSKS.record(kid, ok, code, version))


def kiosk_event(kid, ev):
    """Ausfall oder Entwarnung über den ntfy von Smart (JOBS.notify), einmal pro Ausfall."""
    r = KIOSKS.get(kid) if ev else None
    if not r:
        return
    name = r.get("name", "")
    has = bool(JOBS.ntfy_url())
    on = MON.settings()["down_kiosk"]  # Job Monitor D6: «Quelle nicht erreichbar» → Kioske (Vorgabe an)
    if ev in ("down", "up"):
        MON.outage("kiosk_" + kid, name, True, ev)
    if ev == "down":
        err = (r.get("lastErr") or {}).get("msg") or "nicht erreichbar"
        mins = int((time.time() - (r.get("downSince") or time.time())) // 60)
        if on:
            JOBS.notify(f"{JOBS.brand}: Kiosk «{name}» nicht erreichbar",
                        f"Seit {mins} min keine Antwort, {r.get('fails', 0)} Versuche in Folge. Letzter Fehler: {err}.", prio=4, tags=["warning"])
        act(f"Kioske: «{name}» nicht erreichbar, " + ("Meldung ausgeschaltet" if not on else "Meldung verschickt" if has
                                                     else "keine ntfy-Adresse für eine Meldung"))
    elif ev == "up":
        if on:
            JOBS.notify(f"{JOBS.brand}: Kiosk «{name}» wieder erreichbar", "Der Kiosk antwortet wieder.", prio=2, tags=["white_check_mark"])
        act(f"Kioske: «{name}» wieder erreichbar")


def kiosk_watch():
    """Hintergrund: alle KIOSK_WATCH Sekunden jeden nicht pausierten Kiosk abfragen (GET /api/internal/jobs)."""
    while True:
        time.sleep(KIOSK_WATCH)
        try:
            for r in hubmod.collect([s for s in KIOSKS.sources() if s["url"]]):
                kid = r["src"][len("kiosk_"):]
                kiosk_record(kid, r["ok"], r.get("code", 0), ((r.get("data") or {}).get("version") or ""))
        except Exception as err:  # noqa: BLE001
            log(f"Kioske: Wächter: {err}")


def kiosk_stats_cache():
    try:
        with open(KIOSK_STATS_FILE, encoding="utf-8") as f:
            c = json.load(f)
        return c if isinstance(c, dict) else {}
    except (OSError, ValueError):
        return {}


def kiosk_stats_save(c):
    tmp = KIOSK_STATS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False)
    os.replace(tmp, KIOSK_STATS_FILE)


def kiosk_stats_drop(kid):
    with _kiosk_stats_lock:
        c = kiosk_stats_cache()
        if c.pop(kid, None) is not None:
            kiosk_stats_save(c)
    STORE.drop("kiosk:" + kid)
    STORE.drop("proto:kiosk_" + kid)
    PROTO.drop("kiosk_" + kid)


def kiosks_stored():
    """Alle Kioske mit dem letzten guten Stand aus kiosk_stats.json und dem Zustand des letzten Versuchs:
    [(Quelle, Antwort oder None, Meta oder None)]. Pausierte Kioske: Meta None, ihre Zahlen bleiben."""
    cache = kiosk_stats_cache()
    return [(s, (cache.get(s["id"]) or {}).get("data"), None if s["paused"] else STORE.meta("kiosk:" + s["id"]))
            for s in KIOSKS.sources(paused=True)]


def kiosk_ok(s, data, meta):
    return data is not None and (s["paused"] or bool(meta and meta["ok"]))


def kiosk_detail(kid):
    """GET /api/kiosks/<id>: Stammdaten, Verbindung, Verlauf; Jobs frisch vom Kiosk (pausiert: keine), Kurzstatistik
    aus den letzten guten Zahlen. Nie der Schlüssel."""
    src = next((s for s in KIOSKS.sources(paused=True) if s["id"] == kid), None)
    if src is None:
        raise KeyError(kid)
    jobs = None
    if not src["paused"] and src["url"]:
        r = hubmod.collect([src])[0]
        kiosk_record(kid, r["ok"], r.get("code", 0), ((r.get("data") or {}).get("version") or ""))
        if r["ok"]:
            jobs = [{"key": j.get("key"), "name": j.get("name"), "status": j.get("status")} for j in r["data"].get("jobs", [])]
    c = kiosk_stats_cache().get(kid)
    stats = None
    if c and isinstance(c.get("data"), dict):
        d = c["data"]
        shares = [x for x in kiosk_links(d) or [] if kiosk_row("k", x, datetime.now(timezone.utc))]
        st = d.get("storage") if isinstance(d.get("storage"), dict) else {}
        stats = {"works": len(d.get("works") or []), "links": len(shares),
                 "views": sum(stat_int(x.get("views")) or 0 for x in shares), "bytes": stat_int(st.get("bytes")) or 0, "at": c.get("at", "")}
    pub = next(k for k in KIOSKS.public() if k["id"] == kid)
    return {"kiosk": pub, "jobs": jobs, "stats": stats}


HUB_TTL = 300  # Startseite: Sammlung höchstens alle 5 min neu holen; das offene Panel holt mit fresh=1 alle 30 s


def hub_sources():
    """Fremde Quellen des Jobs-Hubs (mit Schlüssel, nur im Server): Familie in Markenreihenfolge, jeder Kiosk nach
    seiner Marke. Familienmitglieder ohne SMART_HUB_API_KEY erscheinen ohne Adresse (ausgegraut, «kein Schlüssel»)."""
    fam = [s for s in family.load_register(FAMILY.path) if s["id"] in FOREIGN_SOURCES] if FAMILY_ON else []
    out = [{"src": s["id"], "brand": s["id"], "label": BRAND_LABELS.get(s["id"], s["id"]),
            "url": s["url"] if SHARES_ON else "", "key": SMART_HUB_API_KEY, "kiosk": False} for s in fam]
    out += KIOSKS.sources()
    order = list(BRAND_LABELS)
    return sorted(out, key=lambda s: (order.index(s["brand"]) if s["brand"] in order else len(order), s["kiosk"]))


PROTOCOL_LEVELS = ("info", "warn", "error")


def protocol_entry(e, src):
    """Ein Eintrag aus GET /api/internal/protocol (ME-Entscheid 04.12.2026) im Format von load_protocol, mit Quelle.
    Pflicht: when, who, what; ohne when oder what fällt er weg."""
    if not isinstance(e, dict):
        return None
    t = lambda k, n: e[k].strip()[:n] if isinstance(e.get(k), str) else ""  # noqa: E731
    out = {"when": t("when", 40), "who": t("who", 80) or "System", "what": t("what", 500), "person": t("person", 80),
           "level": e["level"] if e.get("level") in PROTOCOL_LEVELS else "info", "src": src}
    return out if out["when"] and out["what"] else None


def protocol_sources():
    """Quellen des Protokolls: die des Jobs-Hubs und dazu Events (nur Protokoll, Entscheid 163); ohne Schlüssel ohne Adresse."""
    ev = [{"src": "events", "brand": "events", "label": "Event Tesserae", "url": EVENTS_INTERNAL_URL if SMART_HUB_API_KEY else "",
           "key": SMART_HUB_API_KEY, "kiosk": False}] if EVENTS_INTERNAL_URL else []
    hs = hub_sources()
    i = next((n + 1 for n, s in enumerate(hs) if s["src"] == "mosaik"), len(hs))  # Reihenfolge der Farbstufen: nach Mosaik (Entscheid 175)
    return hs[:i] + ev + hs[i:]


PROTO = storemod.Protocol(os.path.join(DATA_DIR, "store", "protocol.jsonl"))  # Protokolle der fremden Quellen, 90 Tage
PROTOCOL_FETCH = 500  # pro Quelle und Lauf die letzten so vielen Einträge holen; Neues hängt PROTO an


def job_protocol():
    """Job «Protokoll sammeln»: jede Marke, jeder Kiosk und Events über GET /api/internal/protocol, parallel; neue Einträge
    ins Archiv. 404 = liefert noch kein Protokoll (kein Fehler im Lauf)."""
    srcs = [s for s in protocol_sources() if s["url"]]
    res = protocol_fetch(srcs, PROTOCOL_FETCH)
    new, bad = 0, []
    for s in srcs:
        code, rows = res.get(s["src"], (0, None))
        if rows is None:
            STORE.fail("proto:" + s["src"], code)
            if code != 404:
                bad.append(s["label"])
        else:
            new += PROTO.ingest(s["src"], rows)
            STORE.put("proto:" + s["src"], None, code)
    return {"summary": f"{new} neue Einträge aus {len(srcs) - len(bad)} von {len(srcs)} Quellen",
            "errors": [f"Protokoll von «{x}» nicht lesbar" for x in bad]}


def protocol_fetch(srcs, n):
    res = {}
    def run(s):
        code, data, _, _ = hubmod.fetch_json(s["url"] + f"/api/internal/protocol?n={n}", s["key"])
        rows = data.get("entries") if code == 200 and isinstance(data, dict) else None
        res[s["src"]] = (code, [x for x in (protocol_entry(e, s["src"]) for e in rows[:1000]) if x] if isinstance(rows, list) else None)
    threads = [threading.Thread(target=run, args=(s,), daemon=True) for s in srcs]
    for th in threads:
        th.start()
    for th in threads:
        th.join(hubmod.TIMEOUT + 1)
    return res


def protocol_all():
    """GET /api/protocol/all: Smart direkt aus der Datei, alle anderen Quellen aus dem Archiv des Jobs «Protokoll sammeln».
    Quellen: {src, label, brand, kiosk, ok, code, at, stale}; 404 = liefert noch nichts (Chip ausgegraut). Nie ein Schlüssel.
    Events liefert Gäste nur als «Gast» (Entscheid 163); Smart reichert nichts an. Noch nie gesammelt: einmal live."""
    allsrc = protocol_sources()
    if any(s["url"] for s in allsrc) and not any(STORE.get("proto:" + s["src"]) for s in allsrc):
        with _store_first_lock:
            if not any(STORE.get("proto:" + s["src"]) for s in allsrc):
                job_protocol()
    known = {s["src"] for s in allsrc}
    entries = [dict(e, level="info", src="smart") for e in load_protocol()]
    entries += [e for e in PROTO.entries() if e.get("src") in known]
    sources = [{"src": "smart", "label": BRAND_LABELS["smart"], "brand": "smart", "kiosk": False, "ok": True, "code": 200}]
    for s in allsrc:
        m = STORE.meta("proto:" + s["src"]) or {}
        sources.append({"src": s["src"], "label": s["label"], "brand": s["brand"], "kiosk": s["kiosk"], "ok": bool(m.get("ok")),
                        "code": m.get("code") if s["url"] else None, "at": m.get("at") or "",
                        "stale": bool(m) and not m.get("ok") and bool(m.get("at"))})
    entries.sort(key=lambda e: stat_sort_when(e["when"]), reverse=True)
    return {"entries": entries, "sources": sources, "keep": PROTOCOL_KEEP, "store": store_state("protocol")}


def stat_sort_when(v):
    """Zeitpunkt zum Sortieren über Quellen hinweg (mit und ohne Zone); Unlesbares ganz nach hinten."""
    t = parse_exp(v)
    if t is None:
        return 0.0
    return (t if t.tzinfo else t.astimezone()).timestamp()


def hub_source(src):
    return next((s for s in hub_sources() if s["src"] == src and s["url"]), None)


def hub_jobs(fresh=False):
    """GET /api/hub/jobs: Smart (aus dem Speicher) und alle fremden Quellen; fremde aus dem Cache, wenn jünger als HUB_TTL."""
    c = HUB_CACHE.get("jobs")
    if fresh or not c or time.time() - c["t"] > HUB_TTL:
        srcs = hub_sources()
        res = {r["src"]: r for r in hubmod.collect([s for s in srcs if s["url"]])}
        for s in srcs:
            r = res.get(s["src"])
            if r is not None:
                code = r.pop("code", 0)
                if s["kiosk"]:
                    kiosk_record(s["id"], r["ok"], code, ((r.get("data") or {}).get("version") or ""))
                else:
                    before = HUB_STREAKS.get(s["src"])["status"]
                    after = HUB_STREAKS.record(s["src"], r["ok"], code)["status"]
                    if before != after:
                        brand_event(s, "down" if after == "offline" else "up")
        rows = [res.get(s["src"]) or {"src": s["src"], "brand": s["brand"], "label": s["label"], "kiosk": s["kiosk"], "ok": False,
                                       "reason": "kein Schlüssel"} for s in srcs]
        c = HUB_CACHE["jobs"] = {"t": time.time(), "at": datetime.now().isoformat(timespec="seconds"), "rows": rows}
    me = {"src": "smart", "brand": "smart", "label": BRAND_LABELS["smart"], "kiosk": False, "ok": True, "self": True, "data": jobs_internal()}
    # Kiosk-Status nur aus dem Register (Schwelle wie der Alarm), der Jobs-Kasten rechnet nicht selbst
    # Marken-Quellen mit derselben Schwelle aus HUB_STREAKS (nur im Speicher, 1.0.170); ohne Adresse kein Status
    reg = {k["id"]: k for k in KIOSKS.public()}
    urls = {s["src"] for s in hub_sources() if s["url"] and not s["kiosk"]}
    rows = [dict(r, status=reg[kid]["status"], lastErr=reg[kid]["lastErr"]) if r.get("kiosk") and (kid := r["src"][len("kiosk_"):]) in reg
            else dict(r, **HUB_STREAKS.get(r["src"])) if not r.get("kiosk") and r["src"] in urls
            else r for r in c["rows"]]
    return {"at": c["at"], "sources": [me] + rows}


def hub_name(src, key, queue=False):
    """Job- oder Auftragsname aus der letzten Sammlung (fürs Protokoll), sonst der Schlüssel."""
    row = next((r for r in (HUB_CACHE.get("jobs") or {}).get("rows", []) if r["src"] == src and r.get("ok")), None)
    qd = ((row or {}).get("data") or {}).get("queue") or {}
    items = (qd.get("items", []) + qd.get("recent", [])) if queue else ((row or {}).get("data") or {}).get("jobs", [])  # recent: Wiederholen
    return next(((x.get("title") if queue else x.get("name")) for x in items if x.get("id" if queue else "key") == key), None) or key


# ------------------------------------------------------------- Job Monitor (Konzept Jobs-Hub 9.8, Entscheide 164–174)
MON = monmod.Store(DATA_DIR)  # Verlauf hub-runs.jsonl (90 Tage) und monitor.json (Schalter, Ausfälle, Ansicht-Token als Hash)
MON_TTL = HUB_TTL
MONITOR_SWITCHES = {"down_kiosk": "Kiosk nicht erreichbar", "down_brand": "Marke nicht erreichbar", "hang": "Job hängt",
                    "late": "Job überfällig", "report": "Tagesbericht"}


def brand_event(s, ev):
    """Marke nicht erreichbar oder wieder da (Schwelle wie Kioske): Ausfall-Log, Protokoll; Meldung nur mit Schalter
    «Quelle nicht erreichbar → Marken» (Vorgabe aus, D6)."""
    MON.outage(s["src"], s["label"], False, ev)
    on = MON.settings()["down_brand"]
    if ev == "down":
        if on:
            JOBS.notify(f"{JOBS.brand}: «{s['label']}» nicht erreichbar", "Die Marke antwortet dem Jobs-Hub nicht mehr.", prio=4, tags=["warning"])
        act(f"Jobs-Hub: «{s['label']}» nicht erreichbar" + (", Meldung verschickt" if on and JOBS.ntfy_url() else ""))
    else:
        if on:
            JOBS.notify(f"{JOBS.brand}: «{s['label']}» wieder erreichbar", "Die Marke antwortet wieder.", prio=2, tags=["white_check_mark"])
        act(f"Jobs-Hub: «{s['label']}» wieder erreichbar")


def events_source():
    return next((s for s in protocol_sources() if s["src"] == "events" and s["url"]), None)


def events_jobs(fresh=False):
    """Events im Monitor: nur lesen (kein Pausieren, kein Wiederholen), darum ohne Aktionen. Liefert eine Zeile oder None."""
    if not EVENTS_INTERNAL_URL:
        return None
    c = HUB_CACHE.get("events")
    if fresh or not c or time.time() - c["t"] > MON_TTL:
        s = events_source()
        if s:
            r = hubmod.collect([s])[0]
            code = r.pop("code", 0)
            if code != 404:
                before = HUB_STREAKS.get("events")["status"]
                after = HUB_STREAKS.record("events", r["ok"], code)["status"]
                if before != after:
                    brand_event({"src": "events", "label": "Event Tesserae"}, "down" if after == "offline" else "up")
        else:
            r = {"src": "events", "brand": "events", "label": "Event Tesserae", "kiosk": False, "ok": False, "reason": "kein Schlüssel"}
        if r.get("ok"):
            d = r["data"]
            for j in d.get("jobs") or []:
                j["actions"] = []
            q = d.get("queue")
            if isinstance(q, dict):
                for it in (q.get("items") or []) + (q.get("recent") or []):
                    it["actions"] = []
        c = HUB_CACHE["events"] = {"t": time.time(), "row": r}
    r = c["row"]
    return dict(r, **HUB_STREAKS.get("events")) if r.get("ok") or r.get("reason") != "kein Schlüssel" else r


def monitor_sources(fresh=False):
    """Alle Quellen des Monitors: Smart, Marken, Kioske (hub_jobs) und Events (nur lesen)."""
    srcs = hub_jobs(fresh)["sources"]
    ev = events_jobs(fresh)
    return srcs + ([ev] if ev else [])


def monitor_url():
    """Adresse der Monitor-Seite für den Klick in der Meldung (Familien-Register), sonst leer."""
    try:
        base = next((s["url"] for s in family.load_register(FAMILY.path) if s["id"] == "smart"), "") if FAMILY_ON else ""
    except Exception:  # noqa: BLE001
        base = ""
    return base.rstrip("/") + "/monitor" if base else ""


def monitor_send(title, message, prio=4, tags=("warning",)):
    return monmod.send_ntfy(JOBS.ntfy_url(), JOBS.token, title, message, prio, tags, click=monitor_url())


def job_history():
    """Verlauf sammeln: Läufe aller Quellen seit dem letzten Stand (since; alter Stand ohne since: die letzten 100),
    fertige Aufträge aus queue.recent; dann Alarme «Job hängt» und «Job überfällig» (Schalter, einmal pro Ereignis)."""
    now = time.time()
    srcs = monitor_sources(fresh=True)
    targets = [s for s in hub_sources() if s["url"]]
    ev = events_source()
    if ev:
        targets.append(ev)
    reach = {s["src"] for s in srcs if s.get("ok")}
    targets = [s for s in targets if s["src"] in reach]

    def pull(s):
        cur = MON.cursor(s["src"])
        code, data = hubmod.runs(s, "", 1000 if cur else 100, since=cur)
        if code == 400 and cur:  # kennt since noch nicht
            code, data = hubmod.runs(s, "", 100)
        return s["src"], (data.get("runs") if code == 200 else None)

    new, failed = 0, []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        for src, runs in ex.map(pull, targets):
            if runs is None:
                failed.append(src)
            else:
                new += MON.ingest(src, runs, None, now)
    cur = MON.cursor("smart")
    new += MON.ingest("smart", JOBS.history("", 1000, since=cur)["runs"] if cur else JOBS.history("", 100)["runs"], None, now)
    for s in srcs:
        rec = ((s.get("data") or {}).get("queue") or {}).get("recent") if s.get("ok") else None
        if rec:
            new += MON.ingest(s["src"], None, rec, now)
    MON.prune(now)
    probs = monmod.problems(srcs, MON.since(now - 7 * 86400), now)
    sent = 0
    for kind, whats, word in (("hang", ("hang",), "hängt"), ("late", ("late", "behind"), "überfällig")):
        hits = {f"{p['src']}/{p['job']}": p for p in probs if p["what"] in whats and p["src"] != "smart"}  # Smart meldet selbst (jobs.py)
        for k, p in hits.items():
            if MON.alert_once(kind, k, now):
                ok, _ = monitor_send(f"{JOBS.brand}: {p['label']} · {p['name']} {word}", p["text"])
                sent += ok
        MON.alert_clear(kind, set(hits))
    labels = {s["src"]: s["label"] for s in srcs}
    out = f"{new} neue Einträge aus {len(targets) + 1 - len(failed)} Quellen" + (f", {sent} Meldungen" if sent else "")
    return {"summary": out, "errors": [f"Verlauf von «{labels.get(x, x)}» nicht lesbar" for x in failed]}


def monitor_names(srcs):
    return {(s["src"], j.get("key")): j.get("name") or j.get("key") for s in srcs if s.get("ok") for j in (s.get("data") or {}).get("jobs") or []}


def job_report():
    """Tagesbericht: nur mit Befund eine Meldung (Klick öffnet /monitor), sonst nichts."""
    now = time.time()
    srcs = monitor_sources(fresh=True)
    rows = MON.since(now - 7 * 86400)
    probs = monmod.problems(srcs, rows, now)
    r = monmod.report(probs, rows, MON.outages(now - 86400), {s["src"]: s["label"] for s in srcs}, monitor_names(srcs), JOBS.brand, now)
    if not r:
        return {"summary": "keine Probleme, nichts gesendet", "errors": []}
    if not MON.settings()["report"]:
        return {"summary": r["title"] + ", Tagesbericht ausgeschaltet", "errors": []}
    ok, err = monitor_send(r["title"], r["message"], r["prio"], r["tags"])
    return {"summary": r["title"] + (", gesendet" if ok else ""), "errors": [] if ok else [err]}


JOBS.add("history", "Verlauf sammeln", "Holt die Läufe und Aufträge aller Marken, Kioske und von Events für den Job Monitor "
         "(90 Tage) und meldet hängende oder überfällige Jobs, wenn eingeschaltet.", job_history, switch=False)
JOBS.cfg["every"].setdefault("history", int(os.environ.get("MONITOR_HISTORY_MIN", "15") or 0))  # Tests: 0 = nur von Hand
JOBS.add("report", "Tagesbericht", "Schickt einmal am Tag eine Meldung mit den Problemen der letzten 24 Stunden. "
         "Ohne Probleme geht nichts hinaus.", job_report, at="07:00", switch=False)


def monitor_state():
    """GET /api/monitor: alles für die Monitor-Seite. Nie ein Schlüssel; die Ansicht nur als an/aus."""
    now = time.time()
    srcs = monitor_sources()
    rows = MON.since(now - 30 * 86400)
    probs = monmod.problems(srcs, rows, now)
    reg = {k["id"]: k for k in KIOSKS.public()}
    about = []
    for s in srcs:
        d = s.get("data") or {}
        k = reg.get(s["src"][len("kiosk_"):]) if s.get("kiosk") else None
        about.append({"src": s["src"], "label": s["label"], "kiosk": bool(s.get("kiosk")), "version": d.get("version") or (k or {}).get("version"),
                      "instance": d.get("instance"), "api": d.get("api"), "lastOk": (k or {}).get("lastOk"), "adminUrl": (k or {}).get("adminUrl")})
    jobs = [j for s in srcs if s.get("ok") for j in (s.get("data") or {}).get("jobs") or []]
    return {"at": monmod.iso(now), "summary": {"sources": len(srcs), "reachable": sum(1 for s in srcs if s.get("ok")), "jobs": len(jobs),
                                               "running": sum(1 for j in jobs if j.get("running")), "problems": len(probs),
                                               "severe": sum(1 for p in probs if p["severe"])},
            "sources": srcs, "problems": probs, "names": [[a, b, n] for (a, b), n in monitor_names(srcs).items()],
            "metrics": {"7": monmod.metrics(rows, now, 7), "30": monmod.metrics(rows, now, 30)}, "timeline": monmod.timeline(rows, now, 7),
            "outages": MON.outages(now - 30 * 86400), "about": about, "settings": MON.settings(), "view": MON.view(),
            "report": {"at": JOBS.at("report"), "paused": JOBS.paused("report")}}


def monitor_view_data():
    """Daten der Nur-Lese-Ansicht (Wand, D2): ohne Namen von Kiosken, Titeln, Fehlertexten und Aktionen."""
    srcs = monitor_sources()
    now = time.time()
    return monmod.anonymize(srcs, monmod.problems(srcs, MON.since(now - 7 * 86400), now), BRAND_LABELS, now)


# ------------------------------------------------------------- ZIP-Downloads (1.0.183)
ZIP_MAX_GB = float(os.environ.get("ZIP_MAX_GB", "20") or 20)  # pro ZIP
ZIP_TOTAL_GB = float(os.environ.get("ZIP_TOTAL_GB", "100") or 100)  # alle ZIPs zusammen
ZIP_PREVIEW_EST = 600 * 1024  # geschätzte Grösse einer Vorschau (Immich preview, ~1440 px)
ZIP_COOKIE_SEC = 3600


def zip_fetch(item, content):
    """Datenstrom eines Fotos für zipdl: Original oder Immich-Vorschau. Filme in «Vorschau» überspringen."""
    aid = check_id(item.get("asset") or "")
    meta = api("GET", f"/assets/{aid}")
    day = item.get("day") or (meta.get("localDateTime") or meta.get("fileCreatedAt") or "")[:10]
    if content == "preview":
        if meta.get("type") == "VIDEO":
            raise ValueError("Film (nur bei Originalen dabei)")
        path, size = f"/assets/{aid}/thumbnail?size=preview", None
    else:
        path, size = f"/assets/{aid}/original", (meta.get("exifInfo") or {}).get("fileSizeInByte")
    req = urllib.request.Request(IMMICH_URL + "/api" + path)
    req.add_header("x-api-key", API_KEY)
    try:
        r = urllib.request.urlopen(req, timeout=300)
    except urllib.error.HTTPError as e:
        raise ValueError(f"HTTP {e.code}") from None
    if content == "preview":
        ct = r.headers.get("Content-Type") or ""
        ext = ".webp" if "webp" in ct else ".jpg"
    else:
        ext = os.path.splitext(meta.get("originalFileName") or "")[1].lower()[:10] or ".bin"
        size = size or int(r.headers.get("Content-Length") or 0) or None
    return r, ext, day, size


ZIPS = zipdl.Store(DATA_DIR, zip_fetch, log, ZIP_MAX_GB, ZIP_TOTAL_GB)


def zip_selection(b):
    """Fotos für ein ZIP: aus der Suche (rule, archived, exclude wie «Album aus Suche») oder als Liste ids.
    Ohne Fotos mit Tag «nicht-öffentlich». Gibt (Einträge, ausgelassene privat) zurück, nach Tag aufsteigend."""
    if isinstance(b.get("ids"), list):
        ids = list(dict.fromkeys(check_id(x) for x in b["ids"]))
        days = {}
    else:
        _, _, order, days = search_hits(b, fresh=True)
        exclude = clean_exclude(b.get("exclude"))
        ids = [i for i in order if i not in exclude]
    if not ids:
        raise ValueError("Keine Fotos gewählt")
    if len(ids) > SEARCH_LIMIT:
        raise ValueError(f"Höchstens {SEARCH_LIMIT:,} Fotos auf einmal – Suche eingrenzen".replace(",", "'"))
    tag = GALLERY.private_tag()
    priv = search_ids({"tagIds": {"any": tag}, "visibility": {"in": ["timeline", "archive"]}}) if tag else set()
    keep = [i for i in ids if i not in priv]
    if not keep:
        raise ValueError("Alle gewählten Fotos haben den Tag «nicht-öffentlich»")
    items = sorted(({"asset": i, "day": days.get(i, "")} for i in keep), key=lambda x: x["day"] or "9999")
    return items, len(ids) - len(keep)


def zip_estimate(items, content):
    if content == "preview":
        return len(items) * ZIP_PREVIEW_EST
    total = 0
    for c in chunks([x["asset"] for x in items], 1000):
        try:
            total += int((api("POST", "/download/info", {"assetIds": c}) or {}).get("totalSize") or 0)
        except ImmichError as e:  # Schätzung ist nur ein Vorab-Check; der Bau prüft die Grenze nochmals
            log(f"ZIP: Grösse schätzen: {e}"[:300])
            return 0
    return total


def zip_check(b):
    """Vorab für das Panel: Anzahl, ausgelassene, geschätzte Grösse, Grenzen, Passwort-Vorschlag."""
    content = "preview" if b.get("content") == "preview" else "original"
    items, priv = zip_selection(b)
    est = zip_estimate(items, content)
    err = ""
    try:
        ZIPS.check_space(est)
    except ValueError as e:
        err = str(e)
    return {"count": len(items), "private": priv, "estimate": est, "error": err, "usage": ZIPS.usage(),
            "password": zipdl.suggest_password()}


def zip_create(b):
    to = CONTACT_SMART.need_target(b.get("to"))
    content = "preview" if b.get("content") == "preview" else "original"
    items, priv = zip_selection(b)
    try:
        days = int(b.get("days") or 7)
    except (TypeError, ValueError):
        raise ValueError("Ablauf: 1, 7 oder 30 Tage") from None
    rule = {"rule": b.get("rule"), "archived": bool(b.get("archived"))} if not isinstance(b.get("ids"), list) else None
    rec = ZIPS.create(b.get("title"), items, content, bool(b.get("strip")), days, b.get("password"), actor(),
                      zip_estimate(items, content), extra={"rule": rule, "private": priv})
    act(f"ZIP-Download «{rec['title']}» erstellt: {rec['count']} Fotos, "
        f"{'Vorschau' if content == 'preview' else 'Originale'}{', ohne Ort' if rec['strip'] else ''}, gültig bis {rec['day']}"
        + (f", {priv} nicht-öffentliche ausgelassen" if priv else ""))
    if to:
        contact_assign("zip:" + rec["id"], rec["title"], to)
    return {"zip": rec, "url": zip_url(rec)}


def zip_url(rec):
    return f"{SHARE_URL}/og/zip/{rec['token']}"


def zip_list():
    rows, views, smart = ZIPS.rows(), load_views(), CONTACT_SMART.load()
    for r in rows:
        r["to"] = CONTACT_SMART.target(smart["to"].get("zip:" + r["id"]), smart)
        v = views.get("zip:" + r["id"]) or {}  # Aufrufe der Download-Seite (1.0.206, Liste wie Geteilte Links)
        r["url"], r["views"], r["lastView"] = zip_url(r), v.get("views", 0), v.get("last", "")
    return {"zips": rows, "usage": ZIPS.usage(), "today": local_today()}


def zip_update(zid, b):
    if "to" in b:
        rec = ZIPS.get(zid)
        contact_assign("zip:" + zid, rec["title"], b["to"])
        return {"zip": ZIPS.view(rec)}
    if b.get("extend") is not None:
        try:
            days = int(b.get("extend"))
        except (TypeError, ValueError):
            raise ValueError("Verlängern: 7 oder 30 Tage") from None
        rec = ZIPS.extend(zid, days)
        act(f"ZIP-Download «{rec['title']}» um {days} Tage verlängert, gültig bis {rec['day']}")
        return {"zip": rec}
    if b.get("password") is not None:  # neues Passwort (Roger 1.0.203): alte Freischaltungen gelten nicht mehr
        rec = ZIPS.set_password(zid, b.get("password"))
        act(f"ZIP-Download «{rec['title']}»: Passwort geändert")
        return {"zip": rec}
    if isinstance(b.get("off"), bool):  # deaktivieren / aktivieren (Roger 1.0.203): Datei und Ablauf bleiben
        rec = ZIPS.set_off(zid, b["off"])
        act(f"ZIP-Download «{rec['title']}» {'deaktiviert' if b['off'] else 'wieder aktiviert'}")
        return {"zip": rec}
    raise ValueError("Nichts zu ändern")


def zip_delete(zid):
    rec = ZIPS.delete(zid)
    CONTACT_SMART.set_to("zip:" + zid, "")
    act(f"ZIP-Download «{rec['title']}» gelöscht")
    return {"ok": True}


def job_zipclean():
    r = ZIPS.cleanup()
    CONTACT_SMART.prune_to("zip", {z["id"] for z in ZIPS.rows()})
    return r


def zip_cookie(rec):
    """Cookie nach richtigem Passwort (1 h, nur für diesen ZIP-Pfad); ändert sich nichts am Passwort, bleibt er gültig."""
    return "zp" + rec["token"][:8], hmac.new(ov_secret(), ("zip\0" + rec["token"] + "\0" + rec["pwHash"]).encode(),
                                             hashlib.sha256).hexdigest()[:40]


ZIP_EN = {"Fotos zum Herunterladen": "Photos to download", "Fotos": "photos", "gültig bis": "valid until",
          "Herunterladen": "Download", "Passwort": "Password", "Öffnen": "Open", "Passwort falsch.": "Wrong password.",
          "Nicht mehr verfügbar": "No longer available",
          "Dieser Download ist abgelaufen oder wurde gelöscht.": "This download has expired or was deleted.",
          "Diese Seite ist mit einem Passwort geschützt.": "This page is protected by a password.",
          "Der Download kann je nach Grösse einige Minuten dauern.": "Depending on its size, the download may take a few minutes.",
          "Gültig bis": "Valid until", "Dieser Download ist abgelaufen.": "This download has expired.",
          "Der Download startet automatisch.": "The download starts automatically.",
          "Falls nicht, kannst du ihn über diesen Link anstossen:": "If it does not, you can start it with this link:",
          "Nicht aktiv": "Not active", "Dieser Download ist zurzeit nicht aktiv.": "This download is currently not active."}


def zip_text(s, lang):
    return ZIP_EN.get(s, s) if lang == "en" else s


def zip_size(n):
    return f"{n / zipdl.GB:.1f} GB" if n >= zipdl.GB else f"{max(1, round(n / 1024 / 1024))} MB"


ZIP_CSP = ("default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'self'"
           + (f"; script-src {UMAMI_ORIGIN} {csp_hash(HP_UMAMI_JS)}; connect-src {UMAMI_ORIGIN}" if UMAMI_LINKS else ""))


def zip_html(lang, title, body, head=""):
    return card_html(lang, title, body, head + umami_tags(UMAMI_LINKS, "/link/zip", inline=True))


def zip_page(rec, lang, unlocked, err=False, start=False):
    """Öffentliche ZIP-Seite: Titel, «n Fotos · x MB», «Gültig bis …», Passwortfeld und Hauptknopf «Herunterladen»;
    mit gültigem Cookie nur noch der Knopf. start (gleich nach dem Passwort): Download startet von selbst
    (meta refresh, kein Skript nötig), daneben der Link zum Anstossen."""
    t = lambda s: zip_text(s, lang)  # noqa: E731
    day = rec["day"]
    if lang != "en":
        day = ".".join(reversed(day.split("-")))
    n = max(0, rec["count"] - (rec.get("skipped") or 0))
    info = f'<p>{n} {t("Fotos")} · {zip_size(rec.get("size") or 0)}<br>{t("Gültig bis")} {day}</p>'
    dl = f'/og/zip/{rec["token"]}/dl'
    if unlocked and start:
        body = (info + f'<p>{t("Der Download startet automatisch.")}<br>{t("Falls nicht, kannst du ihn über diesen Link anstossen:")}</p>'
                f'<p><a class="btn" href="{dl}">{t("Herunterladen")}</a></p>'
                f'<p class="hint">{t("Der Download kann je nach Grösse einige Minuten dauern.")}</p>')
        return zip_html(lang, html.escape(rec["title"]), body, f'<meta http-equiv="refresh" content="1;url={dl}">')
    if unlocked:
        body = (info + f'<p><a class="btn" href="{dl}">{t("Herunterladen")}</a></p>'
                f'<p class="hint">{t("Der Download kann je nach Grösse einige Minuten dauern.")}</p>')
    else:
        e = f'<p class="err">{t("Passwort falsch.")}</p>' if err else ""
        body = info + (f'{e}<form method="post">'
                       f'<p><input type="password" name="pw" autocomplete="current-password" required autofocus aria-label="{t("Passwort")}" '
                       f'placeholder="{t("Passwort")}"></p><p><button class="btn">{t("Herunterladen")}</button></p></form>')
    return zip_html(lang, html.escape(rec["title"]), body)


def zip_gone_page(lang, expired=False, off=False):
    if off:
        return zip_html(lang, zip_text("Nicht aktiv", lang), f'<p>{zip_text("Dieser Download ist zurzeit nicht aktiv.", lang)}</p>')
    msg = "Dieser Download ist abgelaufen." if expired else "Dieser Download ist abgelaufen oder wurde gelöscht."
    return zip_html(lang, zip_text("Nicht mehr verfügbar", lang), f'<p>{zip_text(msg, lang)}</p>')


JOBS.add("zipclean", "ZIP-Downloads aufräumen", "Löscht abgelaufene ZIP-Downloads samt Datei und entfernt verwaiste Dateien "
         "im ZIP-Ordner. Abgelaufene bleiben 30 Tage in der Liste.", job_zipclean)
JOBS.cfg["every"].setdefault("zipclean", 60)
JOBS.add("ownclean", "Eigene Fotos aufräumen", "Löscht alte Übergaben an Puzzle, Collage und Fold-Image samt Kachelbildern: "
         "30 Tage nach Ablauf oder Löschen des Werks, ohne Rückmeldung nach einem Jahr, Anfragen ohne Antwort nach 30 Tagen.", own_clean)
JOBS.cfg["every"].setdefault("ownclean", 60)


# ------------------------------------------------------------- Upload-Bereiche (Gäste laden hoch)
UPLOAD_TOTAL_GB = float(os.environ.get("UPLOAD_TOTAL_GB", "100") or 100)  # alle Upload-Bereiche zusammen
# Ziel «Ordner»: Importpfad in Immich = Pfad im Container (beschreibbar gemountet), z.B. «/mnt/my_pictures=/library».
# Leer = Ziel «Ordner» nicht eingerichtet (nur Immich-Album)
UPLOAD_FOLDER_MAP = os.environ.get("UPLOAD_FOLDER_MAP", "").strip()
UP_COOKIE_SEC = 12 * 3600
UP_DEV_SEC = 400 * 86400  # Geräteschlüssel der Gästevorschau (Browser kappen bei 400 Tagen)
UPLOADS = upmod.Store(DATA_DIR, log, UPLOAD_TOTAL_GB)
_up_task = {"cur": None, "recent": []}  # Übernehmen läuft im Hintergrund, einer nach dem anderen
_up_task_lock = threading.Lock()


def up_accept(rec):
    """accept fürs Dateifeld: ohne Filter die MIME-Gruppen, mit Filter die Endungen (iOS wandelt HEIC dann in JPG)."""
    if not rec.get("types"):
        return "image/*,video/*" if rec.get("video") else "image/*"
    return ",".join(upmod.allowed_ext(rec))


def up_types_hint(rec, t):
    if not rec.get("types"):
        return ""
    names = [x.upper() for x in rec["types"] if rec.get("video") or upmod.TYPES[x][0] not in upmod.VIDEO_EXT]
    return " · " + t("erlaubt:") + " " + html.escape(", ".join(names))


def up_url(rec):
    return f"{SHARE_URL}/og/up/{rec['token']}"


def up_folder_map():
    """(Immich-Präfix, Container-Präfix) oder None."""
    imm, _, ctr = UPLOAD_FOLDER_MAP.partition("=")
    imm, ctr = imm.strip().rstrip("/"), ctr.strip().rstrip("/")
    if not imm.startswith("/") or not ctr.startswith("/") or not os.path.isdir(ctr):
        return None
    return imm, ctr


def up_list():
    rows, views, smart = UPLOADS.rows(), load_views(), CONTACT_SMART.load()
    for r in rows:
        r["to"] = CONTACT_SMART.target(smart["to"].get("up:" + r["id"]), smart)
        v = views.get("up:" + r["id"]) or {}
        r["url"], r["views"], r["lastView"] = up_url(r), v.get("views", 0), v.get("last", "")
    fm = up_folder_map()
    return {"uploads": rows, "usage": UPLOADS.usage(), "today": local_today(), "folder": fm[0] if fm else "",
            "task": up_task_state(), "password": zipdl.suggest_password()}


def up_create(b):
    to = CONTACT_SMART.need_target(b.get("to"))
    rec = UPLOADS.create(b.get("title"), b.get("days") or 7, b.get("password") or "", b.get("video", True) is not False,
                         b.get("maxMB") or 200, b.get("maxFiles") or 500, actor(), b.get("types"))
    act(f"Upload-Bereich «{rec['title']}» erstellt: bis {rec['day']}, {'mit' if rec['pw'] else 'ohne'} Passwort, "
        f"{'Fotos und Videos' if rec['video'] else 'nur Fotos'}, max. {rec['maxMB']} MB pro Datei, {rec['maxFiles']} Dateien"
        + (f", nur {', '.join(rec['types'])}" if rec.get("types") else ""))
    if to:
        contact_assign("up:" + rec["id"], rec["title"], to)
    return {"upload": UPLOADS.view(rec), "url": up_url(rec)}


def up_detail(aid):
    d = UPLOADS.detail(aid)
    v = load_views().get("up:" + aid) or {}
    d["url"], d["views"], d["lastView"] = up_url(d), v.get("views", 0), v.get("last", "")
    d["to"] = CONTACT_SMART.target(CONTACT_SMART.load()["to"].get("up:" + aid))
    d["task"] = up_task_state(aid)
    fm = up_folder_map()
    d["folder"] = fm[0] if fm else ""
    return d


def up_update(aid, b):
    if "to" in b:
        rec = UPLOADS.get(aid)
        contact_assign("up:" + aid, rec["title"], b["to"])
    elif b.get("extend") is not None:
        try:
            days = int(b.get("extend"))
        except (TypeError, ValueError):
            raise ValueError("Verlängern: 1, 7 oder 30 Tage") from None
        rec = UPLOADS.extend(aid, days)
        act(f"Upload-Bereich «{rec['title']}» um {days} Tage verlängert, offen bis {rec['day']}")
    elif b.get("password") is not None:
        rec = UPLOADS.set_password(aid, b.get("password"))
        act(f"Upload-Bereich «{rec['title']}»: " + ("Passwort geändert" if rec["pw"] else "Passwort entfernt"))
    elif isinstance(b.get("off"), bool):
        rec = UPLOADS.set_off(aid, b["off"])
        act(f"Upload-Bereich «{rec['title']}» {'deaktiviert' if b['off'] else 'wieder aktiviert'}")
    elif any(k in b for k in ("video", "maxMB", "maxFiles", "types")):
        rec = UPLOADS.set_limits(aid, b.get("video"), b.get("maxMB"), b.get("maxFiles"), b.get("types"))
        act(f"Upload-Bereich «{rec['title']}»: Grenzen geändert ({rec['maxMB']} MB, {rec['maxFiles']} Dateien, "
            f"{'mit' if rec['video'] else 'ohne'} Videos, Dateitypen {', '.join(rec.get('types') or []) or 'alle'})")
    else:
        raise ValueError("Nichts zu ändern")
    return {"upload": UPLOADS.view(rec)}


def up_busy(aid):
    with _up_task_lock:
        return bool(_up_task.get("cur")) and _up_task["cur"].get("area") == aid


def up_delete(aid):
    if up_busy(aid):
        raise ValueError("Übernehmen läuft noch – danach löschen")
    rec = UPLOADS.delete(aid)
    CONTACT_SMART.set_to("up:" + aid, "")
    act(f"Upload-Bereich «{rec['title']}» ganz gelöscht ({len(rec.get('files') or [])} Dateien)")
    return {"ok": True}


def up_remove(aid, b):
    ids = [x for x in b.get("ids") or [] if isinstance(x, str)]
    if not ids:
        raise ValueError("Keine Dateien gewählt")
    if up_busy(aid):
        raise ValueError("Übernehmen läuft noch")
    title = UPLOADS.get(aid)["title"]
    n = UPLOADS.remove_files(aid, ids)
    act(f"Upload-Bereich «{title}»: {n} Dateien gelöscht")
    return {"ok": True, "removed": n}


def job_upclean():
    r = UPLOADS.cleanup()
    CONTACT_SMART.prune_to("up", {u["id"] for u in UPLOADS.rows()})
    return r


# -- Übernehmen
def up_tag_name(rec, guest):
    def clean(s):  # «/» würde eine weitere Tag-Ebene anlegen
        return " ".join(str(s).replace("/", "-").split()) or "-"
    return f"Upload/{clean(rec['title'])}/{clean(guest)}"


def up_xmp(description, tags):
    """Sidecar für den Ordner: Beschreibung und Tags, die Immich beim Scan liest."""
    def e(s):
        return html.escape(s, quote=False)
    lis = "".join(f"<rdf:li>{e(t)}</rdf:li>" for t in tags)
    desc = f'<dc:description><rdf:Alt><rdf:li xml:lang="x-default">{e(description)}</rdf:li></rdf:Alt></dc:description>' if description else ""
    tl = f"<digiKam:TagsList><rdf:Seq>{lis}</rdf:Seq></digiKam:TagsList>" if tags else ""
    return ('<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>\n<x:xmpmeta xmlns:x="adobe:ns:meta/">'
            '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description rdf:about="" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:digiKam="http://www.digikam.org/ns/1.0/">'
            f'{desc}{tl}</rdf:Description></rdf:RDF></x:xmpmeta>\n<?xpacket end="w"?>\n')


def immich_upload(path, f):
    """Datei als Asset nach Immich (multipart, gestreamt). Gibt (Asset-ID, «created»|«duplicate») zurück."""
    b = "----smart" + secrets.token_hex(12)
    when = f.get("modified") or f.get("at") or datetime.now(timezone.utc).isoformat()
    fields = {"deviceAssetId": f"smart-upload-{f['id']}", "deviceId": "immich-smart-albums", "fileCreatedAt": when,
              "fileModifiedAt": when, "filename": f["name"]}
    fname = f["name"].replace('"', "'").replace("\r", " ").replace("\n", " ")
    pre = "".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n' for k, v in fields.items())
    pre += (f'--{b}\r\nContent-Disposition: form-data; name="assetData"; filename="{fname}"\r\n'
            f'Content-Type: {upmod.MIME.get(f["ext"], "application/octet-stream")}\r\n\r\n')
    pre, post = pre.encode(), f"\r\n--{b}--\r\n".encode()
    size = len(pre) + os.path.getsize(path) + len(post)
    with open(path, "rb") as fh:
        def body():
            yield pre
            while True:
                chunk = fh.read(1024 * 1024)
                if not chunk:
                    break
                yield chunk
            yield post
        req = urllib.request.Request(IMMICH_URL + "/api/assets", data=body(), method="POST")
        req.add_header("x-api-key", API_KEY)
        req.add_header("Accept", "application/json")
        req.add_header("Content-Type", f"multipart/form-data; boundary={b}")
        req.add_header("Content-Length", str(size))
        try:
            with urllib.request.urlopen(req, timeout=900) as r:
                res = json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            msg = e.read()[:300].decode("utf-8", "replace")
            if e.code in (401, 403):
                msg = "Der API-Key darf nicht hochladen (Recht asset.upload)"
            raise ImmichError(msg, e.code) from None
    return res["id"], res.get("status") or "created"


def up_task_state(aid=None):
    with _up_task_lock:
        cur = _up_task.get("cur")
        if aid is None:
            return dict(cur) if cur else None
        if cur and cur.get("area") == aid:
            return dict(cur)
        return next((dict(t) for t in reversed(_up_task["recent"]) if t.get("area") == aid), None)


def up_albums():
    """Nur die Immich-Alben (eigene und geteilte) für «Übernehmen», aus dem Speicher."""
    return sorted(({"id": a["id"], "name": a["albumName"], "count": a["assetCount"]} for a in albums_shown()),
                  key=lambda x: x["name"].casefold())


def up_take(aid, b):
    """Gewählte Dateien übernehmen: target album (id oder neuer Name) bzw. folder (Pfad in Immich); mode copy|move;
    desc = Gastname als Beschreibung, tag = Tag Upload/<Bereich>/<Gast>; dupe skip|rename (Ordner: gleicher Name im Ziel
    auslassen oder mit neuem Namen ablegen, nie überschreiben). Läuft im Hintergrund."""
    rec = UPLOADS.get(aid)
    ids = {x for x in b.get("ids") or [] if isinstance(x, str)}
    files = UPLOADS.files(aid, ids)
    if not files:
        raise ValueError("Keine Dateien gewählt")
    mode = "move" if b.get("mode") == "move" else "copy"
    target = b.get("target")
    job = {"area": aid, "title": rec["title"], "mode": mode, "count": len(files), "done": 0, "ok": 0, "dup": 0, "skip": 0, "errors": [],
           "dupe": "rename" if b.get("dupe") == "rename" else "skip", "log": [],
           "desc": b.get("desc", True) is not False, "tag": b.get("tag", True) is not False, "by": actor(),
           "started": datetime.now().astimezone().isoformat(timespec="seconds"), "state": "running"}
    if target == "album":
        album, name = str(b.get("album") or ""), " ".join(str(b.get("albumName") or "").split())[:200]
        if album:
            job["album"] = check_id(album)
            job["where"] = "Album " + (api("GET", f"/albums/{job['album']}").get("albumName") or album)
        elif name:
            job["albumName"], job["where"] = name, f"Album {name} (neu)"
        else:
            raise ValueError("Album wählen oder Namen für ein neues eingeben")
    elif target == "folder":
        fm = up_folder_map()
        if not fm:
            raise ValueError("Ziel «Ordner» ist nicht eingerichtet (UPLOAD_FOLDER_MAP)")
        folder = clean_folder({"path": b.get("folder") or ""})["path"]
        if not (folder == fm[0] or folder.startswith(fm[0] + "/")):
            raise ValueError(f"Ordner muss unter {fm[0]} liegen")
        roots = [r for r in folder_roots() if folder == r["path"] or folder.startswith(r["path"] + "/")]
        if not roots:
            raise ValueError("Ordner liegt in keiner Bibliothek")
        job["folder"], job["library"], job["where"] = folder, max(roots, key=lambda r: len(r["path"]))["id"], "Ordner " + folder
    else:
        raise ValueError("Ziel: album oder folder")
    with _up_task_lock:
        if _up_task.get("cur"):
            raise ValueError("Es läuft schon eine Übernahme – kurz warten")
        _up_task["cur"] = job
    threading.Thread(target=up_take_run, args=(rec, files, job), daemon=True).start()
    return {"task": dict(job)}


def up_write_new(path, src):
    """Datei exklusiv anlegen (nie überschreiben); FileExistsError, wenn der Name schon da ist."""
    with open(src, "rb") as i, open(path, "xb") as o:
        try:
            shutil.copyfileobj(i, o, 1 << 20)
        except OSError:
            o.close()
            try:
                os.remove(path)
            except OSError:
                pass
            raise


def up_take_run(rec, files, job):
    taken, skipped, tags, assets, dest = [], [], {}, [], ""
    try:
        if job.get("folder"):
            imm, ctr = up_folder_map()
            dest = ctr + job["folder"][len(imm):]
            try:
                os.makedirs(dest, exist_ok=True)
                if not os.access(dest, os.W_OK):
                    raise PermissionError(13, "Permission denied")
            except PermissionError:
                raise ValueError(f"Ordner {job['folder']}: keine Schreibrechte für den Container "
                                 f"(Benutzer {getattr(os, 'getuid', lambda: '?')()}:{getattr(os, 'getgid', lambda: '?')()})") from None
            except OSError as e:
                raise ValueError(f"Ordner {job['folder']} anlegen: {e.strerror or e}") from None
        for f in files:
            src = UPLOADS.file_path(rec, f)
            desc = f"Hochgeladen von {f['guest']}" if job["desc"] else ""
            tag = up_tag_name(rec, f["guest"]) if job["tag"] else ""
            try:
                if dest:
                    base, ext = os.path.splitext(upmod.file_name(f["name"]))
                    name, n = base + ext, 1
                    while True:
                        free = not os.path.lexists(os.path.join(dest, name)) and not os.path.lexists(os.path.join(dest, name + ".xmp"))
                        if free or job["dupe"] == "skip":
                            break
                        n += 1
                        name = f"{base}_{n}{ext}"
                    try:
                        if not free:
                            raise FileExistsError
                        up_write_new(os.path.join(dest, name), src)
                    except FileExistsError:
                        skipped.append(f["id"])
                        job["skip"] += 1
                        job["log"].append({"name": f["name"], "skip": 1})
                        job["done"] += 1
                        continue
                    if desc or tag:
                        try:
                            with open(os.path.join(dest, name + ".xmp"), "x", encoding="utf-8") as x:
                                x.write(up_xmp(desc, [tag] if tag else []))
                        except FileExistsError:
                            job["errors"].append(f"{name}.xmp: schon da, nicht überschrieben"[:200])
                    job["log"].append({"name": f["name"], "to": name} if name != f["name"] else {"name": f["name"]})
                else:
                    asset, status = immich_upload(src, f)
                    assets.append(asset)
                    if status == "duplicate":
                        job["dup"] += 1
                    elif desc:
                        api("PUT", f"/assets/{asset}", {"description": desc})
                    if tag:
                        tags.setdefault(tag, []).append(asset)
                    job["log"].append({"name": f["name"], "dup": 1} if status == "duplicate" else {"name": f["name"]})
                taken.append(f["id"])
                job["ok"] += 1
            except (ImmichError, OSError, ValueError, KeyError) as e:
                job["errors"].append(f"{f['name']}: {e}"[:200])
            job["done"] += 1
        if assets:
            if job.get("albumName"):
                job["album"] = api("POST", "/albums", {"albumName": job["albumName"]})["id"]
                job["where"] = "Album " + job["albumName"]
            for c in chunks(assets, 500):
                api("PUT", f"/albums/{job['album']}/assets", {"ids": c})
            for value, ids in tags.items():
                try:
                    r = _tag_write("PUT", "/tags", {"tags": [value]})
                    t = next((x for x in r or [] if tag_value(x) == value), None)
                    if t:
                        for c in chunks(ids, 500):
                            _tag_write("PUT", f"/tags/{t['id']}/assets", {"ids": c})
                except (ImmichError, ValueError) as e:
                    job["errors"].append(f"Tag {value}: {e}"[:200])
        if dest and taken:
            try:
                api("POST", f"/libraries/{job['library']}/scan")
            except ImmichError as e:
                job["errors"].append(f"Bibliothek scannen: {e} (Recht library.update)"[:200])
        if job["mode"] == "move":
            UPLOADS.remove_files(rec["id"], taken)
            UPLOADS.mark_taken(rec["id"], [], job["where"], skipped, job.get("folder", ""))
        else:
            UPLOADS.mark_taken(rec["id"], taken, job["where"], skipped, job.get("folder", ""))
    except Exception as e:  # noqa: BLE001 – Fehler gehören in den Auftrag, nicht in den Thread
        traceback.print_exc()
        job["errors"].append(str(e)[:200])
    finally:
        job["state"] = "error" if job["errors"] and not job["ok"] else "done"
        job["ended"] = datetime.now().astimezone().isoformat(timespec="seconds")
        with _up_task_lock:
            _up_task["cur"] = None
            _up_task["recent"] = (_up_task["recent"] + [job])[-10:]
        act(f"Upload-Bereich «{job['title']}»: {job['ok']} von {job['count']} Dateien "
            f"{'verschoben' if job['mode'] == 'move' else 'kopiert'} nach {job.get('where')}"
            + (f", {job['dup']} schon in Immich" if job["dup"] else "")
            + (f", {job['skip']} ausgelassen (Name schon im Ordner)" if job["skip"] else "")
            + (f"; übernommen: {', '.join(x['name'] + (' → ' + x['to'] if x.get('to') else '') for x in job['log'] if not x.get('skip'))[:1500]}"
               if job["ok"] else "")
            + (f", {len(job['errors'])} Fehler: {' | '.join(job['errors'][:3])}" if job["errors"] else ""))


def up_queue():
    """Übernehmen für den Job-Monitor (wie ZIP)."""
    cur = up_task_state()
    if not cur:
        return []
    return [{"id": "up-" + cur["area"], "title": f"Upload übernehmen: {cur['title']}", "kind": "upload", "state": "running",
             "progress": round(cur["done"] / cur["count"], 3) if cur["count"] else None, "started": cur.get("started"),
             "by": cur.get("by") or "", "actions": []}]


def up_zip(handler, aid, ids):
    """ZIP der gewählten Dateien direkt an die Verwaltung (gestreamt, ohne Zwischendatei)."""
    rec = UPLOADS.get(aid)
    files = UPLOADS.files(aid, set(ids) if ids else None)
    if not files:
        raise ValueError("Keine Dateien gewählt")
    name = re.sub(r"[^\w.-]+", "_", rec["title"]).strip("_")[:60] or "upload"
    handler.send_response(200)
    handler.send_header("Content-Type", "application/zip")
    handler.send_header("Content-Disposition", f'attachment; filename="{name}.zip"')
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Connection", "close")
    handler.end_headers()
    handler.close_connection = True
    seen = set()

    class Out(io.RawIOBase):
        def writable(self):
            return True

        def write(self, b):
            handler.wfile.write(b)
            return len(b)

    with zipfile.ZipFile(Out(), "w", zipfile.ZIP_STORED, allowZip64=True) as z:
        for f in files:
            guest = re.sub(r"[^\w .-]+", "_", f["guest"]).strip() or "Gast"
            arc = f"{guest}/{upmod.file_name(f['name'])}"
            base, ext = os.path.splitext(arc)
            n = 1
            while arc.lower() in seen:
                n += 1
                arc = f"{base}_{n}{ext}"
            seen.add(arc.lower())
            z.write(UPLOADS.file_path(rec, f), arc)
    act(f"Upload-Bereich «{rec['title']}»: ZIP mit {len(files)} Dateien heruntergeladen")


UP_PLACEHOLDER = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48"><rect width="48" height="48" fill="#e4e7eb"/>'
                  '<path d="M19 15v18l15-9z" fill="#7b8794"/></svg>')
UP_NOPIC = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48"><rect width="48" height="48" fill="#e4e7eb"/>'
            '<path d="M12 34l9-11 7 8 4-5 6 8z" fill="#7b8794"/><circle cx="31" cy="17" r="3" fill="#7b8794"/></svg>')


def up_thumb(aid, fid):
    """Vorschaubild einer hochgeladenen Datei für die Verwaltung (Pillow, zwischengespeichert); Video/HEIC ohne Pillow: Platzhalter."""
    rec = UPLOADS.get(aid)
    f = next(iter(UPLOADS.files(aid, {fid})), None)
    if not f:
        raise KeyError(fid)
    if f["kind"] == "video":
        return UP_PLACEHOLDER.encode(), "image/svg+xml"
    tp = UPLOADS.thumb_path(rec, f)
    try:
        with open(tp, "rb") as x:
            return x.read(), "image/jpeg"
    except OSError:
        pass
    if previews.load_pil(PREVIEW.pylib, PREVIEW.install, log):
        try:
            from PIL import Image, ImageOps
            with Image.open(UPLOADS.file_path(rec, f)) as im:
                im = ImageOps.exif_transpose(im)
                im.thumbnail((400, 400))
                buf = io.BytesIO()
                im.convert("RGB").save(buf, "JPEG", quality=80)
            with open(tp + ".tmp", "wb") as x:
                x.write(buf.getvalue())
            os.replace(tp + ".tmp", tp)
            return buf.getvalue(), "image/jpeg"
        except Exception:  # noqa: BLE001 – z.B. HEIC/DNG ohne Plugin: Platzhalter
            pass
    if f["ext"] in (".jpg", ".jpeg", ".png", ".webp", ".gif") and f["size"] <= 8 * 1024 * 1024:
        with open(UPLOADS.file_path(rec, f), "rb") as x:
            return x.read(), upmod.MIME[f["ext"]]
    return UP_NOPIC.encode(), "image/svg+xml"


# -- Gästeseite
def up_cookie(rec):
    return "up" + rec["token"][:8], hmac.new(ov_secret(), ("up\0" + rec["token"] + "\0" + rec["pwHash"]).encode(),
                                             hashlib.sha256).hexdigest()[:40]


def up_dev_name(rec):
    return "upd" + rec["token"][:8]


def up_dev_id(rec, key):
    """Geräte-ID eines Gastes aus dem zufälligen Cookie-Schlüssel (HMAC, der Schlüssel selbst wird nie gespeichert)."""
    if not re.fullmatch(r"[0-9a-f]{32}", key or ""):
        return ""
    return hmac.new(ov_secret(), ("updev\0" + rec["token"] + "\0" + key).encode(), hashlib.sha256).hexdigest()[:24]


UP_EN = {"Fotos für {0} hochladen": "Upload photos for {0}", "Deine Uploads": "Your uploads",
         "Nur du siehst diese Vorschau, auf diesem Gerät.": "Only you can see this preview, on this device.", "Lade deine Fotos und Videos hoch.": "Upload your photos and videos.", "Lade deine Fotos hoch.": "Upload your photos.",
         "offen bis": "open until", "Dein Name": "Your name",
         "Steht bei deinen Fotos, damit man weiss, von wem sie sind.": "Shown with your photos so everyone knows who took them.",
         "Fotos und Videos wählen": "Choose photos and videos", "Fotos wählen": "Choose photos", "höchstens": "at most",
         "pro Datei": "per file", "Seite offen lassen,": "Keep this page open", "bis alles hochgeladen ist.": "until everything is uploaded.",
         "Du lädst als": "Uploading as", "hoch.": "", "gespeichert": "saved", "wartet": "waiting", "Fehler": "error",
         "Danke": "Thank you", "angekommen.": "arrived.", "Fotos": "photos", "Foto": "photo", "Videos": "videos", "Video": "video",
         "und": "and", "sind": "", "ist": "", "Weitere hochladen": "Upload more", "Bitte zuerst deinen Namen eingeben.": "Please enter your name first.",
         "Die Fotos sieht nur, wer den Bereich angelegt hat.": "Only the person who created this page sees the photos.",
         "Passwort": "Password", "Öffnen": "Open", "Passwort falsch.": "Wrong password.",
         "Diese Seite ist mit einem Passwort geschützt.": "This page is protected by a password.",
         "Nicht mehr verfügbar": "No longer available", "Dieser Upload ist abgelaufen oder wurde gelöscht.":
         "This upload page has expired or was deleted.", "Nicht aktiv": "Not active",
         "Dieser Upload ist zurzeit nicht aktiv.": "This upload page is currently not active.",
         "Verbindung unterbrochen, versuche es erneut …": "Connection lost, retrying …", "zu gross": "too large",
         "nicht hochgeladen": "not uploaded", "Nicht erlaubt": "Not allowed", "Dateityp nicht erlaubt": "File type not allowed", "erlaubt:": "allowed:",
         "Videos sind hier nicht erlaubt": "Videos are not allowed here", "Der Bereich ist voll": "This page is full",
         "Der Speicher ist voll": "Storage is full", "Datei passt nicht zum Typ": "File does not match its type",
         "Name fehlt": "Name missing", "Datei zu gross": "File too large", "Datei leer": "File is empty",
         "Upload abgelaufen": "Upload expired", "Bitte neu laden": "Please reload the page"}


def up_text(s, lang):
    return UP_EN.get(s, s) if lang == "en" else s


UP_JS = r"""(function(){
var m=document.getElementById('up'),C=JSON.parse(m.dataset.cfg),T=C.t,t=function(s){return T[s]===undefined?s:T[s]};
var base=location.pathname.replace(/\/+$/,''),name=document.getElementById('name'),pick=document.getElementById('files'),
list=document.getElementById('list'),start=document.getElementById('start'),busy=document.getElementById('busy'),
done=document.getElementById('done'),who=document.getElementById('who'),err=document.getElementById('err');
var KEY='smart-up-name',run='',queue=[],active=0,lock=null,okP=0,okV=0;
try{name.value=localStorage.getItem(KEY)||''}catch(e){}
function rid(){return Date.now().toString(36)+Math.random().toString(36).slice(2,8)}
function mb(n){return n>=1073741824?(n/1073741824).toFixed(1)+' GB':(n/1048576).toFixed(1)+' MB'}
function el(tag,cls,txt){var e=document.createElement(tag);if(cls)e.className=cls;if(txt!=null)e.textContent=txt;return e}
function show(x){start.hidden=x!=='start';busy.hidden=x!=='busy';done.hidden=x!=='done';if(x==='busy')document.getElementById('mine').hidden=true}
async function mine(){try{var r=await fetch(base+'/mine',{credentials:'same-origin'});if(!r.ok)return;var j=await r.json(),g=document.getElementById('mg'),it=j.items||[];
  g.textContent='';it.forEach(function(f){var i=el('img');i.loading='lazy';i.alt='';i.src=base+'/mine/'+encodeURIComponent(f.id);
  var d=el('div',f.kind==='video'?'v':'');d.appendChild(i);g.appendChild(d)});
  document.getElementById('mn').textContent=it.length?'('+it.length+')':'';document.getElementById('mine').hidden=!it.length||!busy.hidden}catch(e){}}
function sleep(ms){return new Promise(function(r){setTimeout(r,ms)})}
function wake(on){try{if(on&&navigator.wakeLock&&!lock)navigator.wakeLock.request('screen').then(function(l){lock=l},function(){});
if(!on&&lock){lock.release();lock=null}}catch(e){}}
async function post(path,body,type){var r=await fetch(base+path,{method:'POST',body:body,credentials:'same-origin',
headers:{'Content-Type':type||'application/json'}});var j={};try{j=await r.json()}catch(e){}return{s:r.status,j:j}}
function state(it,s){it.st.textContent=s}
async function send(it){
  var f=it.file,tries=0,s;
  while(true){try{s=await post('/start',JSON.stringify({guest:name.value,name:f.name,size:f.size,run:run,
    modified:f.lastModified?new Date(f.lastModified).toISOString():''}));
    if(s.s>=500&&s.s!==507&&++tries<=6){await sleep(1500*tries);continue}break}
    catch(e){if(++tries>6)throw e;state(it,t('Verbindung unterbrochen, versuche es erneut …'));await sleep(1500*tries)}}
  if(s.s!==200)throw new Error(t(s.j.error||'Fehler'));
  var id=s.j.id,off=s.j.offset,ch=s.j.chunk;tries=0;
  while(off<f.size){
    var r;
    try{r=await post('/put/'+id+'?at='+off,f.slice(off,Math.min(f.size,off+ch)),'application/octet-stream')}
    catch(e){if(++tries>8)throw e;state(it,t('Verbindung unterbrochen, versuche es erneut …'));await sleep(1500*tries);continue}
    if(r.s===200){off=r.j.offset;tries=0}else if(r.s===409&&typeof r.j.offset==='number'){off=r.j.offset}
    else if(r.s>=500&&r.s!==507&&++tries<=8){await sleep(1500*tries);continue}else throw new Error(t(r.j.error||'Fehler'));
    it.bar.style.width=Math.round(off/f.size*100)+'%';state(it,Math.round(off/f.size*100)+' %');
  }
  return s.j.kind;
}
async function worker(){
  while(queue.length){var it=queue.shift();active++;
    try{var k=await send(it);it.row.className='up ok';it.bar.style.width='100%';state(it,t('gespeichert'));if(k==='video')okV++;else okP++}
    catch(e){it.row.className='up bad';state(it,e.message||t('Fehler'))}
    active--}
}
async function go(files){
  err.hidden=true;
  if(!name.value.trim()){err.textContent=t('Bitte zuerst deinen Namen eingeben.');err.hidden=false;name.focus();pick.value='';return}
  try{localStorage.setItem(KEY,name.value.trim())}catch(e){}
  if(!run)run=rid();
  who.textContent=name.value.trim();show('busy');wake(true);
  for(var i=0;i<files.length;i++){var f=files[i],row=el('div','up'),tt=el('div','t'),bar=el('div','bar'),b=el('i');
    tt.appendChild(el('span','n',f.name+' · '+mb(f.size)));var st=el('span','s',t('wartet'));tt.appendChild(st);bar.appendChild(b);
    row.appendChild(tt);row.appendChild(bar);list.appendChild(row);
    if(f.size>C.max*1048576){row.className='up bad';st.textContent=t('zu gross')+' (max. '+C.max+' MB)';continue}
    queue.push({file:f,row:row,bar:b,st:st})}
  pick.value='';
  if(active)return;
  await Promise.all([worker(),worker()]);
  wake(false);
  try{await post('/done',JSON.stringify({guest:name.value,run:run}))}catch(e){}
  document.getElementById('thanks').textContent=t('Danke')+', '+name.value.trim()+'!';
  var parts=[];if(okP)parts.push(okP+' '+(okP===1?t('Foto'):t('Fotos')));if(okV)parts.push(okV+' '+(okV===1?t('Video'):t('Videos')));
  document.getElementById('count').textContent=parts.length?(parts.join(' '+t('und')+' ')+' '+t(okP+okV===1?'ist':'sind')+' '+t('angekommen.')).replace(/\s+/g,' '):'';
  var bad=list.querySelectorAll('.up.bad').length;document.getElementById('bad').textContent=bad?bad+' '+t('nicht hochgeladen'):'';
  show('done');mine();
}
pick.addEventListener('change',function(){if(pick.files.length)go(pick.files)});
document.getElementById('more').addEventListener('click',function(){list.textContent='';run=rid();okP=0;okV=0;show('start')});
mine();
window.addEventListener('beforeunload',function(e){if(active||queue.length){e.preventDefault();e.returnValue=''}});
})();"""

UP_CSS = """<style>.pick{position:relative;display:flex;flex-direction:column;align-items:center;gap:2px;margin:12px 0 0;padding:22px 12px;
border:2px dashed #7b8794;border-radius:12px;cursor:pointer}.pick svg{width:38px;height:38px;color:#2f6f8f}.pick b{font-size:17px}
.pick input{position:absolute;width:1px;height:1px;opacity:0}.pick:focus-within{outline:2px solid #2f6f8f;outline-offset:2px}
.mut{color:#7b8794;font-size:13px}.legal{text-align:left;margin:12px 0 0;padding:8px 10px;border-left:3px solid #2f6f8f;
background:#e2edf2;border-radius:0 8px 8px 0;font-size:13px}.up{text-align:left;padding:7px 0;border-top:1px solid #e4e7eb;font-size:13px}
.up:first-child{border-top:0}.up .t{display:flex;justify-content:space-between;gap:8px}
.up .n{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.up .s{flex:none}.up.ok .s{color:#1f7a3d}.up.bad .s{color:#b91c1c}
.bar{height:4px;background:#e4e7eb;border-radius:2px;margin-top:4px;overflow:hidden}.bar i{display:block;height:100%;width:0;background:#2f6f8f}
.up.ok .bar i{background:#1f7a3d}.ok-mark{font-size:40px;color:#1f7a3d;line-height:1;margin:0 0 .4rem}.btn.wide{width:100%}
#name{width:100%;box-sizing:border-box}.mh{font-size:16px;margin:1.4rem 0 .5rem;text-align:left}
.mg{display:grid;grid-template-columns:repeat(auto-fill,minmax(4.5rem,1fr));gap:6px}.mg div{position:relative;aspect-ratio:1;border-radius:6px;overflow:hidden;background:#e4e7eb}
.mg img{width:100%;height:100%;object-fit:cover;display:block}.mg .v:after{content:"▶";position:absolute;left:5px;top:3px;font-size:11px;color:#fff;text-shadow:0 0 3px #000}
#mine .mut{text-align:left;margin:6px 0 0}[hidden]{display:none!important}
@media(prefers-color-scheme:dark){.legal{background:#24343c}.up{border-color:#333}.bar{background:#333}.mg div{background:#333}}</style>"""


UP_CSP = ("default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; base-uri 'none'; form-action 'self'; connect-src 'self'"
          + (f" {UMAMI_ORIGIN}" if UMAMI_LINKS else "") + f"; script-src {csp_hash(UP_JS)}"
          + (f" {UMAMI_ORIGIN} {csp_hash(HP_UMAMI_JS)}" if UMAMI_LINKS else ""))


def up_html(lang, title, body):
    return card_html(lang, title, UP_CSS + body, umami_tags(UMAMI_LINKS, "/link/upload", inline=True))


def up_day(rec, lang):
    d = date.fromisoformat(rec["day"])
    return f"{d.day} {MONTHS_EN[d.month - 1]} {d.year}" if lang == "en" else f"{d.day}.{d.month}.{d.year}"


def up_page(rec, lang, unlocked, err=False):
    def t(s):
        return html.escape(up_text(s, lang))
    vid = rec.get("video")
    head = html.escape(up_text("Fotos für {0} hochladen", lang).format(rec["title"]))  # Gästetext statt Claim (GD)
    lead = (f'<p>{t("Lade deine Fotos und Videos hoch." if vid else "Lade deine Fotos hoch.")}<br>'
            f'<span class="mut">{t("offen bis")} {up_day(rec, lang)}</span></p>')
    if not unlocked:
        e = f'<p class="err">{t("Passwort falsch.")}</p>' if err else ""
        body = lead + (f'<p>{t("Diese Seite ist mit einem Passwort geschützt.")}</p>{e}<form method="post">'
                       f'<p><input type="password" name="pw" autocomplete="current-password" required autofocus aria-label="{t("Passwort")}" '
                       f'placeholder="{t("Passwort")}"></p><p><button class="btn">{t("Öffnen")}</button></p></form>')
        return up_html(lang, head, body)
    cfg = {"max": rec["maxMB"], "t": dict(UP_EN) if lang == "en" else {}}
    legal = f'<p class="legal"><b>{t("Seite offen lassen,")}</b> {t("bis alles hochgeladen ist.")}</p>'
    body = (f'<div id="up" data-cfg="{html.escape(json.dumps(cfg, ensure_ascii=False))}">'
            f'<div id="start">{lead}<p><input id="name" maxlength="{upmod.NAME_MAX}" autocomplete="name" '
            f'placeholder="{t("Dein Name")}" aria-label="{t("Dein Name")}"></p>'
            f'<p class="mut" style="text-align:left;margin:4px 0 0">{t("Steht bei deinen Fotos, damit man weiss, von wem sie sind.")}</p>'
            f'<p class="err" id="err" role="alert" hidden></p>'
            f'<label class="pick"><b>{t("Fotos und Videos wählen" if vid else "Fotos wählen")}</b>'
            f'<span class="mut">{t("höchstens")} {rec["maxMB"]} MB {t("pro Datei")}{up_types_hint(rec, t)}</span>'
            f'<input type="file" id="files" multiple accept="{up_accept(rec)}"></label>{legal}</div>'
            f'<div id="busy" hidden><p>{t("Du lädst als")} <b id="who"></b> {t("hoch.")}</p><div id="list" aria-live="polite"></div>'
            f'{legal}</div>'
            f'<div id="done" hidden><p class="ok-mark" aria-hidden="true">✓</p><h2 id="thanks" style="margin:0 0 .4rem"></h2>'
            f'<p id="count"></p><p class="err" id="bad"></p><p><button class="btn wide" id="more" type="button">{t("Weitere hochladen")}</button></p>'
            f'<p class="mut">{t("Die Fotos sieht nur, wer den Bereich angelegt hat.")}</p></div>'
            f'<div id="mine" hidden><h2 class="mh">{t("Deine Uploads")} <span id="mn"></span></h2><div id="mg" class="mg"></div>'
            f'<p class="mut">{t("Nur du siehst diese Vorschau, auf diesem Gerät.")}</p></div></div>'
            f"<script>{UP_JS}</script>")
    return up_html(lang, head, body)


def up_gone_page(lang, off=False):
    if off:
        return up_html(lang, up_text("Nicht aktiv", lang), f'<p>{up_text("Dieser Upload ist zurzeit nicht aktiv.", lang)}</p>')
    return up_html(lang, up_text("Nicht mehr verfügbar", lang),
                   f'<p>{up_text("Dieser Upload ist abgelaufen oder wurde gelöscht.", lang)}</p>')


def up_notify(rec, guest, photos, videos):
    """ntfy nach einem fertigen Durchgang eines Gastes (nie pro Foto)."""
    what = " und ".join(x for x in (f"{photos} {'Foto' if photos == 1 else 'Fotos'}" if photos else "",
                                    f"{videos} {'Video' if videos == 1 else 'Videos'}" if videos else "") if x)
    msg = f"{guest} hat {what} in {rec['title']} hochgeladen"
    log(f"Upload-Bereich: {msg}")

    def go():
        try:
            ok, why = monitor_send(f"Upload: {rec['title']}", msg, prio=3, tags=("inbox_tray",))
            if not ok and why:
                log(f"Upload-Meldung: {why}"[:200])
        except Exception as e:  # noqa: BLE001 – Meldung darf den Gast nie stören
            log(f"Upload-Meldung: {e}"[:200])
    threading.Thread(target=go, daemon=True).start()


JOBS.add("upclean", "Upload-Bereiche aufräumen", "Verwirft angefangene Uploads (älter als 48 h oder Bereich zu), entfernt "
         "verwaiste Dateien und vergisst abgelaufene leere Bereiche nach 30 Tagen. Dateien bleiben, bis sie übernommen "
         "oder gelöscht sind.", job_upclean)
JOBS.cfg["every"].setdefault("upclean", 60)


# Marken, deren Zahlen die Statistik mitzeigt (Komma-Liste, z.B. «mosaik,collage»); gesetzt und leer = nur Smart, nicht gesetzt = alle
# bekannten Marken. Wirkt nur mit fremden Links (SMART_HUB_API_KEY und Familie), ohne sie zeigt die Statistik immer nur Smart.
STATS_BRANDS = [k for k in (x.strip().lower() for x in os.environ.get("STATS_BRANDS", ",".join(FOREIGN_SOURCES)).split(",")) if k in FOREIGN_SOURCES]
STORAGE_TTL = 3600  # Speicher höchstens einmal pro Stunde neu zählen (Entscheid 91)
STORAGE_SKIP = {"import", "zip", "upload", "assetindex"}  # import: alter Export früherer Versionen; zip: ZIP-Downloads, eigene Zeile «zip»
# (1.0.183); assetindex: Altdaten des zu Duplicates umgezogenen Asset-Index (1.0.214), zählen nicht mit
_storage_cache = {}


def dir_storage(path, skip=()):
    """Belegter Speicher eines Ordners: {bytes, files, measured}. Zwischengespeichert, nie im Takt der Anfragen."""
    c = _storage_cache.get(path)
    if c and time.time() - c["at"] < STORAGE_TTL:
        return c["val"]
    total = files = 0
    for root, dirs, names in os.walk(path):
        if os.path.normpath(root) == os.path.normpath(path):
            dirs[:] = [d for d in dirs if d not in skip]
        for n in names:
            try:
                total += os.path.getsize(os.path.join(root, n))
                files += 1
            except OSError:
                pass
    val = {"bytes": total, "files": files, "measured": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    _storage_cache[path] = {"at": time.time(), "val": val}
    return val


def stat_int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def stat_day(v):
    """Zeitpunkt ISO (UTC oder mit Zone) oder JJJJ-MM-TT -> Kalendertag in Zürcher Zeit (Entscheid 84); sonst ""."""
    if not isinstance(v, str) or not v:
        return ""
    if DATE_RE.fullmatch(v[:10]) and "T" not in v:  # «2026-11-25» oder «2026-11-25 14:30» (Smart, Lokalzeit)
        return v[:10]
    t = parse_exp(v)
    if t is None:
        return ""
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone().date().isoformat()


def brand_works(raw):
    """works einer Marke prüfen (Entscheid 91); None, wenn das Feld fehlt (Marke noch alt)."""
    if not isinstance(raw, list):
        return None
    out = []
    for w in raw[:5000]:
        if not isinstance(w, dict) or not SHARE_ID_RE.fullmatch(str(w.get("id") or "")):
            continue
        t = w.get("title")
        out.append({"id": str(w["id"]), "title": t.strip()[:200] if isinstance(t, str) else "", "created": stat_day(w.get("created")),
                    "video": w.get("video") is True, "bytes": stat_int(w.get("bytes"))})
    return out


def board_works():
    """Werke für das Umami-Board («Booklets/Abgleiche/Hefte erstellt») aus dem Marken-Speicher; None = noch kein Stand."""
    return {s["id"]: brand_works((d or {}).get("works")) for s, d, _ in brands_stored() if s["id"] in boardmod.WORKS}


def brand_storage(raw):
    """storage einer Marke prüfen; None, wenn es fehlt oder unbrauchbar ist."""
    if not isinstance(raw, dict) or stat_int(raw.get("bytes")) is None:
        return None
    m = raw.get("measured")
    out = {"bytes": raw["bytes"], "files": stat_int(raw.get("files")),
           "measured": m if isinstance(m, str) and parse_exp(m) is not None else ""}
    parts = storage_parts(raw.get("parts"))
    if parts:
        out["parts"] = parts
    return out


def storage_parts(raw):
    """Optionale Aufteilung des Speichers einer Marke (1.0.215, z. B. Duplicates: Index, Thumbnails):
    [{key, label, labelEn, bytes, files}]; unbrauchbare Einträge fallen weg, höchstens 12."""
    out = []
    for x in raw if isinstance(raw, list) else []:
        if not isinstance(x, dict) or stat_int(x.get("bytes")) is None:
            continue
        key = str(x.get("key") or "")[:40]
        label = str(x.get("label") or key)[:60]
        out.append({"key": key, "label": label, "labelEn": str(x.get("labelEn") or label)[:60],
                    "bytes": x["bytes"], "files": stat_int(x.get("files"))})
        if len(out) >= 12:
            break
    return out


def merge_days(*parts):
    """Tageswerte zusammenführen: pro Tag der grössere Wert (eigener Zähler und Marke zählen denselben Aufruf)."""
    out = {}
    for p in parts:
        for d, n in (p or {}).items():
            if isinstance(n, int) and n > 0:
                out[d] = max(out.get(d, 0), n)
    return out


def stat_row(brand, r, vdays, ldays, likes, ddays=None, downloads=None, video=False, work="", overview=False):
    """Eine Link-Zeile der Statistik: Einstellungen von heute, Tageswerte für Aufrufe, Likes und Downloads."""
    return {"brand": brand, "id": r["id"], "title": r.get("title") or r.get("what") or "Link", "person": r.get("person") or "",
            "created": stat_day(r.get("createdAt") or r.get("created")), "active": not (r.get("expired") or r.get("off") or r.get("pending")),
            "dl": bool(r.get("dl")), "pw": bool(r.get("password")), "exp": bool(r.get("expires")), "video": bool(video),
            "work": work, "overview": overview, "views": r.get("views") or 0, "viewDays": vdays,
            "likes": likes, "likeDays": ldays, "downloads": downloads, "downloadDays": ddays or {},
            "last": max(vdays) if vdays else ""}


def brand_rank(key):
    return list(BRAND_LABELS).index(key) if key in BRAND_LABELS else len(BRAND_LABELS)


def stats_data():
    """Rohdaten der Statistik (Entscheid 92): Marken, Werke, Speicher und Links mit Tageswerten. Smart sind die eigenen
    Immich-Links und Übersichten; Werke nur Smart-Alben (Entscheid 89). Fehlt einer Marke ein Feld, steht es auf None."""
    codes, names, views, now = known_codes(), load_rcpt(), load_views(), datetime.now(timezone.utc)
    defs = load_defs()
    work_of = {sl: d["id"] for d in defs for sl in def_slugs(d)}
    stored = [g for g in brands_stored() if g[0]["id"] in STATS_BRANDS]  # Stand aus dem Marken-Speicher
    got = [(s, d) for s, d, _ in stored]
    bmeta = {s["id"]: m for s, _, m in stored}
    rows, _ = foreign_rows(got, views, now)
    lk = load_likes()
    own_days = lambda lid: dict((views.get(lid) or {}).get("days") or {})  # noqa: E731
    like_days = lambda lid: dict((lk.get(lid) or {}).get("days") or {})  # noqa: E731
    links = [stat_row("smart", r, own_days(r["id"]), {}, None, work=work_of.get(r.get("slug") or "", ""))
             for r in immich_links(views, codes, names, now)]
    for k in sorted(set(views) | set(lk)):
        c = k[5:]
        if k.startswith("code:") and c in codes:  # Übersichten /s/<Code>: zählen zu Smart, sind aber keine Links
            r = {"id": k, "title": "Übersicht " + person_label(c, codes[c], names), "views": (views.get(k) or {}).get("views", 0)}
            links.append(stat_row("smart", r, own_days(k), like_days(k), len((lk.get(k) or {}).get("likers") or []), overview=True))
    brands = [{"key": "smart", "label": BRAND_LABELS["smart"], "ok": True, "works": True, "storage": True, "downloads": False}]
    works = [{"brand": "smart", "id": d["id"], "title": d.get("name") or "", "created": stat_day(d.get("created")),
              "video": False, "bytes": None} for d in defs]
    storage = {"smart": dir_storage(DATA_DIR, STORAGE_SKIP)}
    by_id = {r["id"]: r for r in rows}
    for s, data in sorted(got, key=lambda g: brand_rank(g[0]["id"])):
        key = s["id"]
        w = brand_works(data.get("works")) if data else None
        st = brand_storage(data.get("storage")) if data else None
        wv = {x["id"]: x["video"] for x in w or []}
        has_dl = False
        for x in (data or {}).get("shares") or []:
            r = by_id.get(f"{key}:{x.get('id')}") if isinstance(x, dict) else None
            if not r:
                continue
            wk = x.get("work")
            work = str(wk) if isinstance(wk, (str, int)) and not isinstance(wk, bool) else ""
            dls = stat_int(x.get("downloads"))
            has_dl = has_dl or dls is not None
            video = x["video"] if isinstance(x.get("video"), bool) else wv.get(work, False)
            links.append(stat_row(key, r, merge_days(own_days(r["id"]), view_days(x.get("viewDays"))),
                                  merge_days(like_days(r["id"]), view_days(x.get("likeDays"), "likes")), r.get("likes"),
                                  view_days(x.get("downloadDays"), "downloads"), dls, video, work))
        works += [dict(x, brand=key) for x in w or []]
        if st:
            storage[key] = st
        m = bmeta.get(key) or {}
        brands.append({"key": key, "label": BRAND_LABELS.get(key, s["name"]), "ok": data is not None and bool(m.get("ok")),
                       "works": w is not None, "storage": st is not None, "downloads": has_dl, "at": m.get("at") or "",
                       "stale": data is not None and bool(m) and not m.get("ok")})
    zl = zip_link_rows(views, now)  # ZIP-Downloads als eigene Quelle (Roger 1.0.205): Werke = ZIPs, Aufrufe = Seite /og/zip
    for r in zl:
        z = ZIPS.recs.get(r["zip"]) or {}
        links.append(stat_row("zip", dict(r, views=(views.get(r["id"]) or {}).get("views", 0)), own_days(r["id"]), {}, None,
                              {d: n for d, n in (z.get("dlDays") or {}).items() if isinstance(n, int) and n > 0},
                              r["views"], work=r["zip"]))
        works.append({"brand": "zip", "id": r["zip"], "title": r["title"], "created": stat_day(r["createdAt"]), "video": False,
                      "bytes": z.get("size") if z.get("status") == "ready" else None})
    zu = ZIPS.usage()
    storage["zip"] = {"bytes": zu["bytes"], "files": zu["count"], "measured": ""}
    brands.append({"key": "zip", "label": "ZIP-Download", "ok": True, "works": True, "storage": True, "downloads": True})
    for r in up_link_rows(views, now):  # Upload-Bereiche wie ZIP: Werke = Bereiche, Aufrufe = Gästeseite /og/up
        links.append(stat_row("upload", r, own_days(r["id"]), {}, None, work=r["upload"]))
        works.append({"brand": "upload", "id": r["upload"], "title": r["title"], "created": stat_day(r["createdAt"]),
                      "video": False, "bytes": r["bytes"]})
    uu = UPLOADS.usage()
    storage["upload"] = {"bytes": uu["bytes"], "files": uu["files"], "measured": ""}
    brands.append({"key": "upload", "label": "Upload-Bereich", "ok": True, "works": True, "storage": True, "downloads": False})
    for s, data, meta in kiosks_stored():  # Kioske (Entscheid 146): eigener Eintrag direkt nach der Marke ihres Typs
        key = s["src"]
        w = brand_works(data.get("works")) if data else None
        st = brand_storage(data.get("storage")) if data else None
        has_dl = False
        for x in kiosk_links(data) or []:
            r = kiosk_row(key, x, now)
            if not r:
                continue
            wk = x.get("work")
            dls = stat_int(x.get("downloads"))
            has_dl = has_dl or dls is not None
            links.append(stat_row(key, r, view_days(x.get("viewDays")), view_days(x.get("likeDays"), "likes"), r.get("likes"),
                                  view_days(x.get("downloadDays"), "downloads"), dls, x.get("video") is True,
                                  str(wk) if isinstance(wk, (str, int)) and not isinstance(wk, bool) else ""))
        works += [dict(x, brand=key) for x in w or []]
        if st:
            storage[key] = st
        brands.append({"key": key, "label": s["label"], "kiosk": True, "type": s["brand"], "ok": kiosk_ok(s, data, meta),
                       "works": w is not None, "storage": st is not None, "downloads": has_dl, "paused": s["paused"],
                       "at": (meta or {}).get("at") or "", "stale": data is not None and not s["paused"] and bool(meta) and not meta.get("ok")})
    brands.sort(key=lambda b: (brand_rank(b.get("type") or b["key"]), bool(b.get("kiosk"))))
    return {"today": local_today(), "keep": VIEW_DAYS_KEEP, "brands": brands, "works": works, "storage": storage, "links": links,
            "zip": ZIPS.usage(), "store": store_state()}



def kiosk_links(data):
    """Linkliste aus /api/internal/stats eines Kiosks: «links» (Collage- und Puzzle-Kiosk, ohne Adressen), «shares» als
    Rückfall. Keine Liste = None (die Antwort taugt nicht)."""
    if not isinstance(data, dict):
        return None
    for k in ("links", "shares"):
        if isinstance(data.get(k), list):
            return data[k]
    return None


def kiosk_row(key, x, now):
    """Eine Kiosk-Link-Zeile für stat_row. Kioske geben keine Adresse heraus; Kennung ist «id», sonst das Werk
    (Collage-Kiosk: ein Link pro Werk). Ohne brauchbare Kennung fällt der Eintrag weg."""
    if not isinstance(x, dict):
        return None
    lid = next((str(x[k]) for k in ("id", "work") if isinstance(x.get(k), (str, int)) and not isinstance(x.get(k), bool)
                and SHARE_ID_RE.fullmatch(str(x[k]))), "")
    if not lid:
        return None
    text = lambda k: x[k].strip() if isinstance(x.get(k), str) else ""  # noqa: E731
    exp = parse_exp(text("expires"))
    if exp is not None and exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    return {"id": f"{key}:{lid}", "title": text("title") or text("item") or "Link", "createdAt": text("created"),
            "expires": exp.astimezone().date().isoformat() if exp else "", "expired": bool(exp and exp < now),
            "off": x.get("active") is False, "password": x.get("protected") is True, "views": stat_int(x.get("views")) or 0}


def kiosk_link_rows(now):
    """Geteilte Links (1.0.173): Links der Kioske aus /api/internal/stats, nur zum Ansehen. Kioske geben keine Adresse
    heraus, ändern geht nur im Kiosk-Admin. ([Zeilen], {Quelle: {label, ok, kiosk}})."""
    rows, sources = [], {}
    for s, data, meta in kiosks_stored():
        key = s["src"]
        st = store_src_state(s["label"], data, meta, kiosk=True, type=s["brand"], paused=s["paused"])
        st["ok"] = kiosk_ok(s, data, meta)
        sources[key] = st
        for x in kiosk_links(data) or []:
            r = kiosk_row(key, x, now)
            if not r:
                continue
            exp = parse_exp(x.get("expires") if isinstance(x.get("expires"), str) else "")
            if exp is not None and exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            vd, ld = view_days(x.get("viewDays")), view_days(x.get("likeDays"), "likes")
            rows.append(dict(r, type="FOREIGN", what=r["title"], item="", albumId="", thumb="", preview="", count=0, slug="", code="",
                             person="", url="", days=None if exp is None else (exp.astimezone().date() - now.astimezone().date()).days,
                             dl=False, meta=True, offSince="", validFrom=None, pending=False, managed=s["label"], origin=s["label"],
                             lastView="", viewDays=bool(vd), likes=stat_int(x.get("likes")), likeDays=bool(ld),
                             created=stat_day(r["createdAt"]), protection=["Passwort"] if r["password"] else [], owner=s["label"],
                             open="", openLabel=s["label"], actions=[], source=s["label"], sourceKey=key, kiosk=True))
    return rows, sources


def kiosk_stats():
    """Zahlen aller Kioske parallel holen: GET <Kiosk>/api/internal/stats mit seinem SMART_HUB_KIOSK_API_KEY (nie SMART_HUB_API_KEY).
    [(Quelle, Antwort oder None)]; None = nicht erreichbar, falscher Schlüssel oder keine Linkliste (kiosk_links).
    Pausierte Kioske werden nicht abgefragt, sie behalten ihre letzten guten Zahlen (kiosk_stats.json)."""
    srcs, res = KIOSKS.sources(paused=True), {}
    def run(s):
        code, data, _, _ = hubmod.fetch_json(s["url"] + "/api/internal/stats", s["key"])
        good = code == 200 and kiosk_links(data) is not None
        res[s["src"]] = data if good else None
        kiosk_record(s["id"], good, code)
    live = [s for s in srcs if s["url"] and s["key"] and not s["paused"]]
    threads = [threading.Thread(target=run, args=(s,), daemon=True) for s in live]
    for t in threads:
        t.start()
    for t in threads:
        t.join(hubmod.TIMEOUT + 1)
    with _kiosk_stats_lock:
        cache, at = kiosk_stats_cache(), datetime.now().isoformat(timespec="seconds")
        changed = False
        for s in live:
            if res.get(s["src"]) is not None:
                cache[s["id"]] = {"at": at, "data": res[s["src"]]}
                changed = True
        if changed:
            kiosk_stats_save(cache)
    return [(s, res.get(s["src"]) if not s["paused"] else (cache.get(s["id"]) or {}).get("data")) for s in srcs]


def revoke_foreign(link_id):
    """Link einer anderen Marke widerrufen: DELETE <url>/api/internal/shares/<id> (docs/shares-api.md).
    Die Marke löscht den Link bei sich, wie «Widerrufen» in ihrer App; 404 = schon weg."""
    key, _, sid = link_id.partition(":")
    svc = next((x for x in family.load_register(FAMILY.path) if x["id"] == key), None)
    if not SHARES_ON or not svc or key not in FOREIGN_SOURCES or not SHARE_ID_RE.fullmatch(sid):
        raise ValueError("Unbekannter Link")
    x = next((x for x in fetch_shares(svc) or [] if isinstance(x, dict) and str(x.get("id")) == sid), None)
    if x is not None and "delete" not in brand_actions(x):
        raise ValueError(f"{svc['name']} kann Links noch nicht von hier widerrufen lassen")
    title = (x or {}).get("title") or (x or {}).get("item") or sid
    person = (x or {}).get("person") or ""
    req = urllib.request.Request(svc["url"] + "/api/internal/shares/" + urllib.parse.quote(sid, safe=""), method="DELETE",
                                 headers={"Authorization": f"Bearer {SMART_HUB_API_KEY}", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=SHARES_TIMEOUT * 2):
            pass
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise ValueError(f"{svc['name']} hat den Widerruf abgelehnt (HTTP {e.code})")
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"{svc['name']} antwortet nicht: {e}")
    with _views_lock:
        v = load_views()
        if v.pop(link_id, None) is not None:
            save_views(v)
    act(f"Link '{title}' in {svc['name']} widerrufen" + (f" (für '{person}')" if person else ""), person)
    brand_refresh(key)
    return {"ok": True}


def is_foreign(link_id):
    return (link_id or "").partition(":")[0] in FOREIGN_SOURCES


def foreign_patch(link_id, need, build):
    """Link einer anderen Marke ändern: PATCH <url>/api/internal/shares/<id> (Entscheid 48, docs/shares-api.md).
    need = Aktionen, die die Marke melden muss; build(share) gibt (Body, Text fürs Protokoll). Nur mitgeschickte Felder ändern."""
    key, _, sid = link_id.partition(":")
    svc = next((x for x in family.load_register(FAMILY.path) if x["id"] == key), None)
    if not SHARES_ON or not svc or key not in FOREIGN_SOURCES or not SHARE_ID_RE.fullmatch(sid):
        raise ValueError("Unbekannter Link")
    name = svc["name"]
    shares = fetch_shares(svc)
    if shares is None:
        raise ValueError(f"{name} antwortet nicht")
    x = next((x for x in shares if isinstance(x, dict) and str(x.get("id")) == sid), None)
    if x is None:
        raise ValueError(f"Link in {name} nicht gefunden")
    if not set(need) <= brand_actions(x):
        raise ValueError(f"{name} kann das noch nicht")
    body, msg = build(x)
    req = urllib.request.Request(svc["url"] + "/api/internal/shares/" + urllib.parse.quote(sid, safe=""), method="PATCH",
                                 data=json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {SMART_HUB_API_KEY}", "Accept": "application/json",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=SHARES_TIMEOUT * 2):
            pass
    except urllib.error.HTTPError as e:
        if e.code == 400:
            try:
                err = json.loads(e.read(64 * 1024)).get("error")
            except Exception:  # noqa: BLE001
                err = None
            err = re.sub(r"\s+", " ", err).strip()[:200] if isinstance(err, str) else ""
            raise ValueError(f"{name}: {err or 'Wert ungültig'}")
        if e.code == 404:
            raise ValueError(f"Link in {name} nicht gefunden")
        if e.code in (405, 409, 501):
            raise ValueError(f"{name} kann das noch nicht")
        raise ValueError(f"{name} hat die Änderung abgelehnt (HTTP {e.code})")
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"{name} antwortet nicht: {e}")
    title = x.get("title") or x.get("item") or sid
    person = x.get("person") if isinstance(x.get("person"), str) else ""
    act(f"Link '{title}' in {name}: {msg}" + (f" (für '{person}')" if person else ""), person)
    brand_refresh(key)
    return {"ok": True}


def _brand_exp(x):
    e = parse_exp(x.get("expires") if isinstance(x.get("expires"), str) else "")
    return e.replace(tzinfo=timezone.utc) if e is not None and e.tzinfo is None else e


def foreign_expiry(link_id, days):
    """Verlängern um days Tage wie bei Immich: ab dem bisherigen Ende, wenn es noch kommt, sonst ab heute bzw. «Gültig ab»."""
    if days is not None and (not isinstance(days, int) or isinstance(days, bool) or not 0 < days <= 3650):
        raise ValueError("days: 1 bis 3650 oder null")

    def build(x):
        if days is None:
            return {"expires": None}, "gültig unbegrenzt"
        today = datetime.now().astimezone().date()
        vf = parse_exp(x.get("validFrom") if isinstance(x.get("validFrom"), str) else "")
        if vf is not None:
            today = max(today, (vf if vf.tzinfo is None else vf.astimezone()).date())
        old = _brand_exp(x)
        base = max(today, old.astimezone().date()) if old else today
        exp = day_end_utc((base + timedelta(days=days)).isoformat())
        return {"expires": exp}, f"gültig bis {de_date(exp_day(exp))}"
    return foreign_patch(link_id, ["expiry"], build)


def foreign_until(link_id, until):
    if until is None:
        return foreign_patch(link_id, ["expiry"], lambda x: ({"expires": None}, "gültig unbegrenzt"))
    try:
        d = date.fromisoformat(str(until)[:10])
    except ValueError:
        raise ValueError("Gültig bis: JJJJ-MM-TT")
    if d < datetime.now().astimezone().date():
        raise ValueError("Gültig bis liegt vor heute bzw. vor «Gültig ab»")

    def build(x):
        vf = parse_exp(x.get("validFrom") if isinstance(x.get("validFrom"), str) else "")
        if vf is not None and d < (vf if vf.tzinfo is None else vf.astimezone()).date():
            raise ValueError("Gültig bis liegt vor heute bzw. vor «Gültig ab»")
        return {"expires": day_end_utc(d.isoformat())}, f"gültig bis {de_date(d.isoformat())}"
    return foreign_patch(link_id, ["expiry"], build)


def foreign_valid_from(link_id, frm):
    frm = str(frm or "").strip()
    if frm:
        frm = check_date(frm, "Gültig ab")
    if not frm or frm <= local_today():
        return foreign_patch(link_id, ["validFrom"], lambda x: ({"validFrom": None}, "sofort gültig"))

    def build(x):
        old = _brand_exp(x)
        if old and old.astimezone().date().isoformat() < frm:
            raise ValueError("Der Link läuft ab, bevor er gilt")
        start = datetime.fromisoformat(frm).astimezone().astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        return {"validFrom": start}, f"gültig ab {de_date(frm)}"
    return foreign_patch(link_id, ["validFrom"], build)


def foreign_settings(link_id, b):
    """Download, Metadaten (Entscheid 50) und Passwort."""
    body, need, what = {}, [], []
    if "showMetadata" in b:
        body["metadata"] = bool(b["showMetadata"])
        need.append("metadata")
        what.append("Metadaten " + ("an" if body["metadata"] else "aus"))
    if "allowDownload" in b:
        body["download"] = bool(b["allowDownload"])
        need.append("download")
        what.append("Download " + ("an" if body["download"] else "aus"))
    if "password" in b:
        pw = b.get("password")
        if pw is not None and not isinstance(pw, str):
            raise ValueError("password: Text")
        pw = (pw or "").strip()
        if pw and len(pw) < 4:
            raise ValueError("Passwort: mindestens 4 Zeichen")
        body["password"] = pw or None
        need.append("password")
        what.append("Passwort " + ("gesetzt" if pw else "entfernt"))
    if not body:
        raise ValueError("Nichts zu ändern")
    return foreign_patch(link_id, need, lambda x: (body, ", ".join(what)))


def foreign_off(link_id, off):
    def build(x):
        if off and brand_off(x):
            raise ValueError("Schon deaktiviert")
        return {"active": not off}, "deaktiviert" if off else "aktiviert"
    return foreign_patch(link_id, ["off"], build)


def link_source(link_id):
    """Quelle eines Links aus seiner ID: <quelle>:<id> oder sonst Immich."""
    src = link_id.partition(":")[0] if ":" in (link_id or "") else "immich"
    if src not in LINK_SOURCES and src not in FOREIGN_SOURCES:
        raise ValueError("Unbekannte Quelle")
    return src


def check_link_action(link_id, action):
    """Aktionen hängen an der Quelle: was die Quelle nicht kann, wird abgelehnt."""
    link_id = urllib.parse.unquote(link_id or "")  # «:» kommt als %3A an
    key = link_source(link_id)
    # fremde Marken: was die Marke pro Link meldet, prüft foreign_patch bzw. revoke_foreign
    src = LINK_SOURCES.get(key) or {"label": key, "actions": {"revoke", "expiry", "validfrom", "settings", "off", "qr"}}
    if action not in src["actions"]:
        raise ValueError(f"Geht hier nicht, bitte in {src['label']} öffnen")
    return link_id


def list_links():
    """Alle Links aller Quellen: was, für wen, gültig bis, Schutz, Herkunft, Aufrufe."""
    codes, names, views, now, rows = known_codes(), load_rcpt(), load_views(), datetime.now(timezone.utc), []
    for key, src in LINK_SOURCES.items():  # alles aus dem Marken-Speicher (Job «Marken sammeln»)
        for r in src["collect"](views, codes, names, now):
            r.setdefault("actions", [])
            rows.append(dict(r, source=src["label"], sourceKey=key))
    foreign, sources = foreign_links(views, now)
    krows, ksources = kiosk_link_rows(now)
    rows += foreign + krows + zip_link_rows(views, now) + up_link_rows(views, now)
    sources = dict(sources, **ksources)
    rows.sort(key=lambda r: (r["days"] is None, r["days"] or 0, r["what"].lower()))
    lk = load_likes()
    ov_codes = {k[5:] for k in list(views) + list(lk) if k.startswith("code:")}
    overviews = [{"code": c, "person": person_label(c, codes[c], names), "views": (views.get("code:" + c) or {}).get("views", 0),
                  "lastView": (views.get("code:" + c) or {}).get("last", ""),
                  "likes": len((lk.get("code:" + c) or {}).get("likers") or [])} for c in ov_codes if c in codes]
    return {"links": rows, "views": bool(views), "overviews": sorted(overviews, key=lambda o: -o["views"]),
            "sources": dict({"immich": store_src_state("Immich", True, STORE.meta("immich"))}, **sources), "store": store_state()}


# Marken-Speicher: Job «Marken sammeln» holt Immich, die Marken und die Kioske im Hintergrund; Geteilte Links, Statistik
# und Startseite lesen nur noch den Speicher. «Jetzt synchronisieren» startet den Job von Hand.
_store_first_lock = threading.Lock()


def collect_all():
    """Ein Sammellauf: Immich, alle Marken und alle Kioske parallel in den Speicher. Fehler einer Quelle = Fehler im Lauf."""
    t0, out = time.time(), {}

    def run_immich():
        try:
            out["immich"] = immich_collect()
        except Exception as e:  # noqa: BLE001
            STORE.fail("immich", getattr(e, "status", 0) or 0)
            out["immich_err"] = str(e)[:200]
    ti = threading.Thread(target=run_immich, daemon=True)
    ti.start()
    brands = fetch_brands()
    for s, data in brands:
        brand_store(s, data)
    foreign_rows(brands, load_views(), datetime.now(timezone.utc))  # Likes der Marken ein Jahr behalten (Entscheid 79)
    kio = kiosk_stats()  # schreibt den letzten guten Stand in kiosk_stats.json
    for s, data in kio:
        if not s["paused"] and s["url"] and s["key"]:
            if data is not None:
                STORE.put("kiosk:" + s["id"], None)
            else:
                STORE.fail("kiosk:" + s["id"])
    ti.join()
    grey = ([s["name"] for s, d in brands if d is None] if SHARES_ON else []) + \
        [s["label"] for s, d in kio if d is None and not s["paused"] and s["url"] and s["key"]]
    errors = [f"Immich: {out['immich_err']}"] if "immich_err" in out else []
    errors += [f"«{x}» nicht erreichbar" for x in grey]
    n = 1 + len(brands) + len(kio)
    STORE.put("collect", {"secs": round(time.time() - t0, 1), "sources": n, "grey": grey})
    summary = f"{n} Quellen" + (f", {len(grey)} ausgegraut ({', '.join(grey)})" if grey else "") + \
        (f", {out['immich']} Immich-Links" if "immich" in out else "")
    return {"summary": summary, "errors": errors}


def store_first():
    """Erster Aufruf ohne Speicher: einmal live sammeln (andere Anfragen warten darauf)."""
    with _store_first_lock:
        if (STORE.data("immich") or {}).get("links") is None:
            collect_all()
            if (STORE.data("immich") or {}).get("links") is None:
                raise ImmichError("Immich nicht erreichbar, noch kein Stand gesammelt")


def store_state(key="collect"):
    """Stand für die Kopfzeile: at = Ende des letzten Sammellaufs, running, every (min), old = älter als 3 Takte."""
    st = JOBS.state.get(key) or {}
    m = STORE.meta(key) if key in ("collect", "people", "albums") else None
    at = (m or {}).get("at") or ""
    if key == "protocol":
        at = max([(STORE.meta("proto:" + s["src"]) or {}).get("tried") or "" for s in protocol_sources()] or [""])
    every = JOBS.every(key) if key in JOBS.jobs else 0
    return {"job": key, "at": at, "running": bool(st.get("running")), "every": every, "stale": bool((m or {}).get("stale")),
            "tried": (m or {}).get("tried") or "", "old": bool(at and every and _age(at) > 3 * every * 60)}


JOBS.add("collect", "Marken sammeln", "Holt die Links aus Immich, allen Marken und Kiosken in den Speicher. Geteilte Links, "
         "Statistik und Startseite zeigen diesen Stand; «Jetzt synchronisieren» startet ihn von Hand.", lambda: collect_all(), switch=False)
JOBS.cfg["every"].setdefault("collect", int(os.environ.get("STORE_SYNC_MIN", "10") or 0))  # Tests: 0 = nur von Hand
JOBS.add("protocol", "Protokoll sammeln", "Holt die neuen Protokoll-Einträge aller Marken, Kioske und von Events "
         "(90 Tage) für «Protokoll aller Quellen».", job_protocol, switch=False)
JOBS.cfg["every"].setdefault("protocol", int(os.environ.get("STORE_PROTOCOL_MIN", "15") or 0))
JOBS.add("people", "Personen aus Immich holen", "Holt Personen, Fotozahlen und Benutzer aus Immich in den Speicher. Kontakte und "
         "alle Auswahlen zeigen diesen Stand. Die Fotozahlen kommen einmal am Tag neu.", job_people, switch=False)
JOBS.cfg["every"].setdefault("people", int(os.environ.get("STORE_PEOPLE_MIN", "60") or 0))
JOBS.add("albums", "Alben aus Immich holen", "Holt alle Alben mit Fotozahl aus Immich in den Speicher. Freigaben, Geteilte Links "
         "und alle Albumauswahlen zeigen diesen Stand.", job_albums, switch=False)
JOBS.cfg["every"].setdefault("albums", int(os.environ.get("STORE_ALBUMS_MIN", "60") or 0))
STORE_JOBS = ("collect", "protocol", "people", "albums")


def store_sync(b):
    """POST /api/store/sync {"job": collect|protocol|people|albums}: Job von Hand starten; läuft er schon, kein zweiter Start."""
    key = b.get("job") or "collect"
    if key not in STORE_JOBS:
        raise ValueError("job: collect, protocol, people oder albums")
    if JOBS.paused(key):  # pausierter Job läuft nie → 409
        raise jobmod.JobPaused("Dieser Job ist pausiert. Zuerst «Fortsetzen» wählen.")
    if key == "collect":
        album_refresh("von Hand")  # Fotozahlen auch frisch
    if key == "people":
        _people_force["counts"] = True
    if key == "people" or not JOBS.state[key]["running"]:  # läuft «people» schon, folgt danach ein Lauf mit allen Fotozahlen
        JOBS.run_now(key, "von Hand")
    return store_state(key)


def zip_link_rows(views, now):
    """ZIP-Downloads als Zeilen in Geteilte Links (Roger 1.0.203), Quelle «ZIP-Download». Ändern über /api/zip, nicht
    über die Link-Aktionen (actions leer); lkOpen zeigt dafür die ZIP-Felder."""
    rows, today = [], datetime.now().astimezone().date()
    for z in ZIPS.rows():
        expired = z["status"] == "expired" or zipdl.is_expired(z)
        rows.append({"id": "zip:" + z["id"], "zip": z["id"], "type": "ZIP", "what": z["title"], "item": "", "albumId": "", "thumb": "",
                     "preview": "", "count": z["count"], "slug": "", "code": "", "person": "", "url": zip_url(z),
                     "expires": z["day"] or "", "days": (date.fromisoformat(z["day"]) - today).days if z.get("day") else None,
                     "expired": expired, "password": True, "dl": True, "meta": False, "off": z["off"], "offSince": z.get("offSince") or "",
                     "validFrom": None, "pending": False, "managed": "", "origin": "Smart Albums",
                     "views": z.get("downloads") or 0, "lastView": z.get("last") or "", "viewDays": False, "likes": None, "likeDays": False,
                     "title": z["title"], "created": (z.get("created") or "")[:10], "createdAt": z.get("created") or "",
                     "protection": ["Passwort"], "owner": "Smart Albums", "open": "", "openLabel": "", "actions": [],
                     "status": z["status"], "source": "ZIP-Download", "sourceKey": "zip"})
    return rows


def up_link_rows(views, now):
    """Upload-Bereiche als Zeilen in Geteilte Links, Quelle «Upload-Bereich». Ändern über /api/uploads (actions leer)."""
    rows, today = [], datetime.now().astimezone().date()
    for u in UPLOADS.rows():
        v = views.get("up:" + u["id"]) or {}
        rows.append({"id": "up:" + u["id"], "upload": u["id"], "type": "Upload", "what": u["title"], "item": "", "albumId": "",
                     "thumb": "", "preview": "", "count": u["files"], "slug": "", "code": "", "person": "", "url": up_url(u),
                     "expires": u["day"] or "", "days": (date.fromisoformat(u["day"]) - today).days if u.get("day") else None,
                     "expired": u["expired"], "password": bool(u["pw"]), "dl": False, "meta": False, "off": u["off"],
                     "offSince": u.get("offSince") or "", "validFrom": None, "pending": False, "managed": "", "origin": "Smart Albums",
                     "views": v.get("views", 0), "lastView": v.get("last", ""), "viewDays": False, "likes": None, "likeDays": False,
                     "title": u["title"], "created": (u.get("created") or "")[:10], "createdAt": u.get("created") or "",
                     "protection": ["Passwort"] if u["pw"] else [], "owner": "Smart Albums", "open": "", "openLabel": "",
                     "actions": [], "bytes": u["bytes"], "source": "Upload-Bereich", "sourceKey": "upload"})
    return rows


def find_link(link_id):
    """Einen Immich-Link live holen (GET /shared-links/<id>), nie aus dem Speicher: Aktionen ändern immer den echten Stand."""
    check_id(link_id)
    try:
        x = api("GET", f"/shared-links/{link_id}")
    except ImmichError as e:
        if is_not_found(e) or e.status in (400, 404):
            raise ValueError("Link nicht gefunden")
        raise
    if not isinstance(x, dict) or x.get("id") != link_id:
        raise ValueError("Link nicht gefunden")
    return x


def share_bulk(album_ids, action, b):
    """Sammelaktion für ausgewählte Alben in Freigaben (1.0.100): alle Links dieser Alben.
    download: im Hintergrund wie «bei allen» (Status über GET /api/share/download); expiry: um days verlängern oder unbegrenzt."""
    if not (isinstance(album_ids, list) and album_ids and all(isinstance(i, str) for i in album_ids)):
        raise ValueError("albums: Liste von Album-IDs")
    if action == "share":  # 1.0.144 (TQ7): alle gewählten Alben mit einem Kontakt oder einer Gruppe teilen, im Hintergrund
        code, ref = b.get("code") or "", b.get("ref") or ""  # ref: Kontakt oder Gruppe (1.0.246)
        if not (code or ref):
            raise ValueError("Kein Kontakt und keine Gruppe gewählt")
        check_recipients([] if ref else [code], [ref] if ref else [])
        if not ref and person_rec(code).get("off"):
            raise ValueError(f"'{person_name(code)}' ist deaktiviert – zuerst reaktivieren")
        opts, exp, days = {"allowDownload": bool(b.get("allowDownload"))}, b.get("expiresAt") or "", b.get("days")
        if days:
            if not isinstance(days, int) or isinstance(days, bool) or not 0 < days <= 3650:
                raise ValueError("days: 1 bis 3650")
            exp = (date.today() + timedelta(days=days)).isoformat()
        if exp:
            opts["expiresAt"] = exp
        link_options(opts)  # erst prüfen, dann anlegen
        if ref and not _sh_job["running"]:
            code = recipient_code(ref)
        return start_share_bulk(code, list(dict.fromkeys(album_ids)), opts)
    want = set(album_ids)
    links = [x for x in api("GET", "/shared-links") if ((x.get("album") or {}).get("id") or x.get("albumId")) in want]
    if action == "download":
        return start_download_all(bool(b.get("on")), {x["id"] for x in links})
    if action == "expiry":
        days, done, errors, names = b.get("days"), 0, [], []
        for x in links:
            try:
                set_expiry(x["id"], days)
                done += 1
                names.append((x.get("album") or {}).get("albumName") or "Link")
            except (ValueError, ImmichError) as e:
                errors.append(f"{(x.get('album') or {}).get('albumName') or 'Link'}: {e}")
        if done:
            act(f"Gültigkeit bei {done} Links {'unbegrenzt' if days is None else f'um {days} Tage verlängert'}: {name_list(names)}")
        return {"changed": done, "errors": errors}
    raise ValueError("action: download, expiry oder share")


def set_expiry(link_id, days):
    """Ablauf verlängern um days Tage (ab dem bisherigen Ablauf, wenn der noch kommt, sonst ab heute) oder None = unbegrenzt.
    Den Slug immer mitschicken, sonst setzt Immich ihn zurück."""
    if is_foreign(link_id):
        return foreign_expiry(link_id, days)
    x = find_link(link_id)
    managed = link_managed(x)
    if managed:
        raise ValueError(f"Diesen Link verwaltet: {managed}. Den Ablauf dort ändern")
    if days is None:
        exp = None
    else:
        if not isinstance(days, int) or isinstance(days, bool) or not 0 < days <= 3650:
            raise ValueError("days: 1 bis 3650 oder null")
        e = load_valid().get(link_id)
        today = datetime.now().astimezone().date()
        if e:  # gesperrt bis «Gültig ab»: ab dem gewünschten Ende, sonst ab dem Starttag
            today = max(today, date.fromisoformat(e["from"]))
            old = parse_exp(e.get("exp") or "")
        else:
            old = parse_exp(x.get("expiresAt") or "")
        base = max(today, old.astimezone().date()) if old else today  # Datum wie in der Liste (Zürcher Zeit, Entscheid 84)
        exp = day_end_utc((base + timedelta(days=days)).isoformat())
    return store_expiry(x, exp)


def store_expiry(x, exp):
    """Neues Ende (ISO UTC oder None) speichern: noch gesperrte Links nur in link_valid.json, sonst in Immich. Hebt «deaktiviert» auf."""
    link_id = x["id"]
    with _valid_lock:
        v = load_valid()
        if link_id in v:  # noch gesperrt: nur das gewünschte Ende merken, Immich bleibt gesperrt
            v[link_id]["exp"] = exp
            save_valid(v)
        else:
            api("PATCH", f"/shared-links/{link_id}", {"expiresAt": exp, **({"slug": x["slug"]} if x.get("slug") else {})})
    drop_off(link_id)
    album_links(fresh=True)
    act(f"Link '{link_name(x)}': gültig {'bis ' + exp_day(exp) if exp else 'unbegrenzt'}")
    return {"expires": exp_day(exp) or ""}


def link_name(x):
    return (x.get("album") or {}).get("albumName") or x.get("description") or "Link"


def drop_off(link_id):
    with _valid_lock:
        o = load_off()
        if o.pop(link_id, None) is not None:
            save_off(o)


def set_until(link_id, until):
    """«Gültig» als Dauer oder Datum (1.0.110): until = JJJJ-MM-TT (Ende dieses Tages), None = unbegrenzt. Ab heute, nicht ab dem alten Ende."""
    if is_foreign(link_id):
        return foreign_until(link_id, until)
    x = find_link(link_id)
    managed = link_managed(x)
    if managed:
        raise ValueError(f"Diesen Link verwaltet: {managed}. Den Ablauf dort ändern")
    if until is None:
        return store_expiry(x, None)
    try:
        d = date.fromisoformat(str(until)[:10])
    except ValueError:
        raise ValueError("Gültig bis: JJJJ-MM-TT")
    e = load_valid().get(link_id)
    if d < datetime.now().astimezone().date() or (e and d.isoformat() < e["from"]):
        raise ValueError("Gültig bis liegt vor heute bzw. vor «Gültig ab»")
    return store_expiry(x, day_end_utc(d.isoformat()))


def link_settings(link_id, b):
    """Download, Metadaten, Passwort eines Links (1.0.110). password: Text = setzen, "" = entfernen, fehlt = bleibt."""
    if is_foreign(link_id):
        return foreign_settings(link_id, b)
    x = find_link(link_id)
    managed = link_managed(x)
    if managed:
        raise ValueError(f"Diesen Link verwaltet: {managed}. Dort ändern")
    body = {k: bool(b[k]) for k in ("allowDownload", "showMetadata") if k in b}
    if "password" in b:
        pw = b.get("password")
        if pw is not None and not isinstance(pw, str):
            raise ValueError("password: Text")
        pw = (pw or "").strip()
        if pw and len(pw) < 4:
            raise ValueError("Passwort: mindestens 4 Zeichen")
        body["password"] = pw or None
    if not body:
        raise ValueError("Nichts zu ändern")
    api("PATCH", f"/shared-links/{x['id']}", dict(body, **({"slug": x["slug"]} if x.get("slug") else {})))
    album_links(fresh=True)
    what = [("Download " + ("an" if body["allowDownload"] else "aus")) if "allowDownload" in body else "",
            ("Metadaten " + ("an" if body["showMetadata"] else "aus")) if "showMetadata" in body else "",
            ("Passwort " + ("gesetzt" if body["password"] else "entfernt")) if "password" in body else ""]
    act(f"Link '{link_name(x)}': {', '.join(w for w in what if w)}")
    return {"ok": True}


def link_off(link_id):
    """Deaktivieren (umkehrbar): Ende in Immich auf jetzt, Marke in link_off.json mit dem alten Ende."""
    if is_foreign(link_id):
        return foreign_off(link_id, True)
    x = find_link(link_id)
    managed = link_managed(x)
    if managed:
        raise ValueError(f"Diesen Link verwaltet: {managed}. Dort ändern")
    if x["id"] in load_off():
        raise ValueError("Schon deaktiviert")
    now = datetime.now(timezone.utc)
    old = x.get("expiresAt") or None
    drop_valid(x["id"])  # «Gültig ab» gilt nicht mehr
    api("PATCH", f"/shared-links/{x['id']}", {"expiresAt": now.strftime("%Y-%m-%dT%H:%M:%S.000Z"), **({"slug": x["slug"]} if x.get("slug") else {})})
    with _valid_lock:
        o = load_off()
        o[x["id"]] = {"since": now.isoformat(timespec="seconds"), "exp": old}
        save_off(o)
    album_links(fresh=True)
    act(f"Link '{link_name(x)}' deaktiviert")
    return {"ok": True}


def link_on(link_id, days=30):
    """Aktivieren: neues Ende ab heute (Standard 30 Tage, None = unbegrenzt), Marke weg."""
    if is_foreign(link_id):
        return foreign_off(link_id, False)
    x = find_link(link_id)
    managed = link_managed(x)
    if managed:
        raise ValueError(f"Diesen Link verwaltet: {managed}. Dort ändern")
    if days is not None and (not isinstance(days, int) or isinstance(days, bool) or not 0 < days <= 3650):
        raise ValueError("days: 1 bis 3650 oder null")
    exp = None if days is None else day_end_utc((datetime.now().astimezone().date() + timedelta(days=days)).isoformat())
    r = store_expiry(x, exp)
    act(f"Link '{link_name(x)}' aktiviert")
    return r


LINK_BULK = {"until", "extend", "dl", "meta", "pw", "off", "on", "delete"}
LINK_BULK_LABEL = {"extend": "verlängert", "pw": "Passwort geändert", "off": "deaktiviert", "on": "wieder aktiviert", "delete": "gelöscht"}


def links_bulk(ids, action, b):
    """Mehrfachaktion in Geteilte Links (1.0.110). Antwort: geändert, übersprungen (mit Grund), Fehler.
    Links anderer Marken: was die Marke meldet, geht über ihre Schnittstelle; sonst übersprungen («X kann das noch nicht»)."""
    if action not in LINK_BULK:
        raise ValueError("action: " + ", ".join(sorted(LINK_BULK)))
    if not (isinstance(ids, list) and ids and all(isinstance(i, str) for i in ids)) or len(ids) > 1000:
        raise ValueError("ids: Liste von Link-IDs")
    rows = {r["id"]: r for r in list_links()["links"]}
    done, skipped, errors = 0, [], []

    def skip(r, why):
        skipped.append({"id": r["id"], "what": r["what"], "person": r.get("person") or "", "why": why})
    for i in ids:
        r = rows.get(i)
        if not r:
            errors.append(f"{i}: nicht gefunden")
            continue
        acts = r.get("actions") or []
        try:
            if r.get("type") == "ZIP":  # ZIP-Downloads (1.0.203): verlängern 7/30, Passwort, aus/ein, löschen
                zid = r["zip"]
                if action == "extend" and b.get("days") in (7, 30) and not r.get("expired"):
                    ZIPS.extend(zid, b["days"])
                elif action == "pw" and (b.get("password") or "").strip():
                    if len(b["password"].strip()) < 6:
                        skip(r, "ZIP-Passwort: mindestens 6 Zeichen")
                        continue
                    ZIPS.set_password(zid, b["password"])
                elif action in ("off", "on"):
                    if bool(r.get("off")) == (action == "off"):
                        skip(r, "schon deaktiviert" if action == "off" else "nicht deaktiviert")
                        continue
                    ZIPS.set_off(zid, action == "off")
                elif action == "delete":
                    ZIPS.delete(zid)
                else:
                    skip(r, "ZIP-Download kann das nicht")
                    continue
                act(f"ZIP-Download «{r['what']}»: {LINK_BULK_LABEL.get(action, action)}")
                done += 1
                continue
            if r.get("type") == "FOREIGN":
                need = {"until": "expiry", "extend": "expiry", "dl": "dl", "meta": "meta", "pw": "pw",
                        "off": "off", "on": "off", "delete": "revoke"}[action]
                if need not in acts:
                    skip(r, f"{r.get('source') or 'Die Marke'} kann das noch nicht")
                    continue
                if action == "delete":
                    revoke_foreign(i)
                    done += 1
                    continue
            elif r.get("managed"):
                skip(r, "Löschen über die Person" if action == "delete" else f"verwaltet von {r['managed']}")
                continue
            if action == "until":
                set_until(i, b.get("until"))
            elif action == "extend":
                if r.get("off"):
                    skip(r, "deaktiviert")
                    continue
                if r.get("days") is None and not r.get("pending"):
                    skip(r, "unbegrenzt")
                    continue
                set_expiry(i, b.get("days"))
            elif action in ("dl", "meta"):
                key = "allowDownload" if action == "dl" else "showMetadata"
                if bool(r.get(action)) == bool(b.get("on")):
                    skip(r, "schon so")
                    continue
                link_settings(i, {key: bool(b.get("on"))})
            elif action == "pw":
                pw = (b.get("password") or "").strip()
                if not pw and not r.get("password"):
                    skip(r, "ohne Passwort")
                    continue
                link_settings(i, {"password": pw})
            elif action == "off":
                if r.get("off"):
                    skip(r, "schon deaktiviert")
                    continue
                link_off(i)
            elif action == "on":
                if not r.get("off"):
                    skip(r, "nicht deaktiviert")
                    continue
                link_on(i, b.get("days", 30))
            elif action == "delete":
                delete_link(i)
            done += 1
        except (ValueError, ImmichError) as e:
            errors.append(f"{r['what']}: {e}")
            if action in ("until", "pw", "on") and str(e).startswith(("Gültig bis", "Passwort", "days")):
                break  # Eingabe falsch: bei allen gleich
    return {"changed": done, "skipped": skipped, "errors": errors}


def delete_link(link_id):
    x = find_link(link_id)
    managed = link_managed(x)
    if managed:
        raise ValueError(f"Diesen Link verwaltet: {managed}. Hier nicht löschbar")
    api("DELETE", f"/shared-links/{link_id}")
    PREVIEW.forget(link_id)
    drop_valid(link_id)
    drop_off(link_id)
    with _views_lock:
        v = load_views()
        if v.pop(link_id, None) is not None:
            save_views(v)
    act(f"Link '{(x.get('album') or {}).get('albumName') or x.get('description') or ''}' gelöscht")
    album_links(fresh=True)


def cleanup_links():
    """Alle abgelaufenen Links löschen, ausser den verwalteten."""
    todo = [r for r in list_links()["links"] if r["expired"] and "delete" in r["actions"]]
    gone, errors = 0, []
    for r in todo:
        try:
            delete_link(r["id"])
            gone += 1
        except (ImmichError, ValueError) as e:
            errors.append(f"{r['what']}: {e}")
    return {"removed": gone, "errors": errors}


def resolve_target(q):
    """Album oder Foto aus einer ID oder Immich-Adresse (…/albums/<id>, …/photos/<id>, auch beides)."""
    q = str(q or "").strip()
    ids = UUID_RE.findall(q)
    if not ids:
        raise ValueError("Keine ID gefunden: ID oder Immich-Adresse eines Albums oder Fotos eingeben")
    tries = [("asset", ids[-1])] if "/photos/" in q else [("album", ids[0]), ("asset", ids[0])]
    for kind, i in tries:
        try:
            if kind == "album":
                a = api("GET", f"/albums/{i}")
                return {"kind": "album", "id": a["id"], "name": a.get("albumName", ""), "count": a.get("assetCount", 0),
                        "thumb": a.get("albumThumbnailAssetId") or ""}
            a = api("GET", f"/assets/{i}")
            return {"kind": "asset", "id": a["id"], "name": a.get("originalFileName") or "Foto", "count": 1, "thumb": a["id"]}
        except ImmichError:
            continue
    raise ValueError("Kein Album und kein Foto mit dieser ID gefunden")


OBJECT_DAYS = 30  # Links für einzelne Dateien laufen ohne andere Angabe nach 30 Tagen ab
ASSET_IN_URL = re.compile(r"(?:/photos/|[?&#]at=)([0-9A-Za-z-]+)")


def asset_refs(text):
    """Asset-IDs aus eingefügten Immich-Adressen (…/photos/<id>, …?at=<id>) oder blossen IDs, getrennt durch Zeilen, Leerzeichen, Komma."""
    out = []
    for tok in re.split(r"[\s,;]+", str(text or "").strip()):
        if not tok:
            continue
        m = ASSET_IN_URL.search(tok)
        aid = m[1] if m else ("" if "/" in tok else tok)
        if not aid:
            raise ValueError(f"Keine Adresse eines Fotos oder Films: {tok[:80]}")
        out.append(check_id(aid))
    if not out:
        raise ValueError("Keine Adresse eingegeben")
    if len(out) > 200:
        raise ValueError("Höchstens 200 Dateien auf einmal")
    return list(dict.fromkeys(out))


def object_json(a):
    """Eine Datei für die Auswahl: Name, Typ (IMAGE/VIDEO), Datum, Dauer, Vorschaubild."""
    name = a.get("originalFileName") or os.path.basename(a.get("originalPath") or "") or a["id"]
    dur = str(a.get("duration") or "")
    return {"id": a["id"], "type": a.get("type") or "IMAGE", "name": name, "title": os.path.splitext(name)[0],
            "date": (a.get("localDateTime") or a.get("fileCreatedAt") or "")[:10],
            "duration": duration_label(dur) if a.get("type") == "VIDEO" else "", "thumb": a["id"]}


def duration_label(d):
    """Immich-Dauer 0:01:23.456 -> 1:23, 1:02:03.000 -> 1:02:03."""
    m = re.fullmatch(r"(\d+):(\d\d):(\d\d)(?:\.\d+)?", d or "")
    if not m:
        return ""
    h, mi, se = int(m[1]), int(m[2]), m[3]
    return f"{h}:{mi:02d}:{se}" if h else f"{mi}:{se}"


def object_info(text):
    """Dateien zu eingefügten Adressen oder IDs. Unbekannte melden, statt still wegzulassen."""
    out, missing = [], []
    for aid in asset_refs(text):
        try:
            a = api("GET", f"/assets/{aid}")
        except ImmichError:
            missing.append(aid)
            continue
        if a.get("isTrashed"):
            missing.append(aid)
            continue
        out.append(object_json(a))
    return {"objects": out, "missing": missing}


def search_objects(q, kind=""):
    """Dateien nach Dateiname oder Beschreibung suchen; kind "VIDEO" = nur Filme, "IMAGE" = nur Fotos.
    Gross-/Kleinschreibung: Varianten als or-Zweige, falls Immich «like» genau vergleicht."""
    q = str(q or "").strip()
    if len(q) < 2:
        raise ValueError("Mindestens 2 Zeichen eingeben")
    q = q[:100]
    variants = list(dict.fromkeys((q, q.lower(), q.upper(), q[:1].upper() + q[1:].lower())))
    flt = {"or": [{field: {"like": f"%{v}%"}} for field in ("originalFileName", "description") for v in variants],
           "trashedAt": {"eq": None}, "visibility": {"in": ["timeline", "archive"]}}
    if kind in ("VIDEO", "IMAGE"):
        flt["type"] = {"eq": kind}
    elif kind:
        raise ValueError("kind: VIDEO, IMAGE oder leer")
    r = api("POST", "/search/metadata", {"filter": flt, "size": 60, "withExif": False})
    items = (r.get("assets") or {}).get("items") or []
    return {"objects": [object_json(a) for a in items], "more": bool((r.get("assets") or {}).get("nextCursor"))}


def new_asset_links(asset_ids, codes, without_person=False, opts=None, title="", refs=()):
    """Links für einzelne Fotos und Filme (INDIVIDUAL): je Kontakt oder Gruppe einer mit Adresse <Code>-<titel>, optional ein allgemeiner.
    Kein Ablaufdatum angegeben (Feld fehlt): nach 30 Tagen; leer = unbegrenzt."""
    opts = dict(opts or {})
    if "expiresAt" not in opts:
        opts["expiresAt"] = (datetime.now() + timedelta(days=OBJECT_DAYS)).strftime("%Y-%m-%d")
    if not isinstance(asset_ids, list) or not asset_ids or len(asset_ids) > 1000:
        raise ValueError("assetIds: Liste mit 1 bis 1000 IDs")
    asset_ids = list(dict.fromkeys(check_id(i) for i in asset_ids))
    codes, refs = check_recipients(codes, refs)
    if not codes and not refs and not without_person:
        raise ValueError("Kein Kontakt und keine Gruppe gewählt")
    body = link_options(opts)
    if not title:
        title = (api("GET", f"/assets/{asset_ids[0]}").get("originalFileName") or "Foto") if len(asset_ids) == 1 else f"{len(asset_ids)} Dateien"
    title = str(title)[:120]
    taken = [{"slug": x.get("slug")} for x in api("GET", "/shared-links")]
    by_code = {recipient_code(ref): ref for ref in refs}
    codes = list(dict.fromkeys(codes + list(by_code)))
    out, made = [], []
    for c in codes + ([""] if without_person else []):
        post = {"type": "INDIVIDUAL", "assetIds": asset_ids, **body, "description": title}
        if c:
            post["slug"] = new_slug(c, title.rsplit(".", 1)[0], taken)
            taken.append({"slug": post["slug"]})
        r = post_link(post)
        out.append({"url": link_ref(r)["url"], "code": c, "new": True, **({"ref": by_code[c]} if c in by_code else {})})
        if c:
            made.append({**post, "id": r["id"]})
    act(f"Link für einzelne Dateien '{title}' ({len(asset_ids)}) erstellt für "
        + ", ".join(load_rcpt().get(c) or c[:3] + "…" if c else "Allgemein" for c in codes + ([""] if without_person else []))
        + valid_note(body.get("_validFrom", "")))
    if made:  # die Dateien sind bei allen Links gleich, darum genügt eine Abfrage
        try:
            assets = api("GET", f"/shared-links/{made[0]['id']}").get("assets") or []
            for x in made:
                remember_link({**x, "assets": assets})
        except ImmichError as e:  # die Links bestehen, die Übersicht lädt sie beim nächsten Aufruf
            log(f"Foto-Link nachtragen: {e}")
            _links_cache["at"] = 0
    kick_previews()
    return {"links": out, "created": len(out), "existing": 0}


def create_links(b):
    opts = {k: b.get(k) for k in ("allowDownload", "showMetadata", "expiresAt", "password", "validFrom") if k in b}
    if b.get("assetIds") is not None:
        return new_asset_links(b.get("assetIds"), b.get("codes") or [], bool(b.get("withoutPerson")), opts, b.get("title") or "",
                               b.get("refs") or [])
    return new_links(b.get("albumId"), b.get("codes") or [], bool(b.get("withoutPerson")), opts, b.get("refs") or [])


def assign_any(link_id, code, ref=""):
    """Allgemeinen Link einem Kontakt oder einer Gruppe (ref oder code) zuweisen; Album-Links wie unter Teilen, Foto-Links bekommen <Code>-<titel>."""
    x = find_link(link_id)
    if link_managed(x):
        raise ValueError("Diesen Link verwaltet ein Smart-Album, eine Übernahme oder die Galerie")
    if x.get("slug") and slug_code(x["slug"], known_codes()):
        raise ValueError("Dieser Link gehört schon einem Kontakt oder einer Gruppe")
    check_recipients([] if ref else [code or ""], [ref] if ref else [])
    if ref:
        code = recipient_code(ref)
    if (x.get("type") or "ALBUM") == "ALBUM":
        return assign_link(link_id, code)
    assets = x.get("assets") or []
    title = (x.get("description") or (assets[0].get("originalFileName") if len(assets) == 1 else "") or "foto").rsplit(".", 1)[0]
    slug = new_slug(code, title, [{"slug": y.get("slug")} for y in api("GET", "/shared-links")])
    api("PATCH", f"/shared-links/{link_id}", {"slug": slug})
    album_links(fresh=True)
    act(f"Foto-Link '{title}' zugewiesen an '{load_rcpt().get(code) or code[:3] + '…'}'", load_rcpt().get(code) or "")
    return {"url": f"{SHARE_URL}/s/{urllib.parse.quote(slug)}"}

@contact_follow
def name_recipient(code, name):
    if code not in known_codes():
        raise ValueError("Unbekannte Person")
    names = load_rcpt()
    old = names.get(code) or code[:3] + "…"
    if name.strip():
        names[code] = name.strip()[:80]
    elif NEW_CODE.fullmatch(code):
        raise ValueError("Name fehlt")  # neue Personen gibt es nur über ihren Namen
    else:
        names.pop(code, None)
    save_rcpt(names)
    if (names.get(code) or code[:3] + "…") != old:
        act(f"Person '{old}' umbenannt in '{names.get(code) or code[:3] + '…'}'", names.get(code) or "")


@contact_follow
def new_person(name="", first="", last="", group=False, greet="", email="", into="", code=""):
    """Neue Person: zufälliger Code (oder code, beim Kontakt schon vorgemerkt) mit festem Präfix (NPM leitet das Muster weiter).
    Person: Vorname Pflicht, Anzeigename = «Vorname Nachname». Gruppe: Name Pflicht, dazu Anrede.
    into = Code einer Gruppe, der die neue Person gleich beitritt («+ Mitglied»)."""
    name, first, last = str(name or "").strip()[:80], str(first or "").strip()[:40], str(last or "").strip()[:60]
    greet, email = str(greet or "").strip()[:80], str(email or "").strip()[:120]
    if group:
        if not name:
            raise ValueError("Name der Gruppe fehlt")
        if into:
            raise ValueError("Eine Gruppe kann nicht Mitglied einer Gruppe sein")
    elif first or last or into:
        if not first:
            raise ValueError("Vorname fehlt")
    name = name or full_name(first, last)
    if not name:
        raise ValueError("Name fehlt")
    if email and not EMAIL_RE.fullmatch(email):
        raise ValueError("E-Mail ungültig")
    if into:
        check_person(into)
        if not person_rec(into).get("group"):
            raise ValueError("Nur Gruppen haben Mitglieder")
    names = load_rcpt()
    code = code or contactsmart.new_code()
    names[code] = name
    save_rcpt(names)
    update_person(code, created=datetime.now().astimezone().isoformat(timespec="seconds"), first=first or None, last=last or None,
                  group=True if group else None, greet=(greet or None) if group else None, email=email or None)
    act(f"Neue {'Gruppe' if group else 'Person'} '{name}' angelegt", name)
    if into:
        person_members(into, (person_rec(into).get("members") or []) + [code])
    return {"code": code, "overview": ov_url(code)}


@contact_follow
def delete_person(code):
    names = load_rcpt()
    if not NEW_CODE.fullmatch(code or "") or code not in names:
        raise ValueError("Nur hier angelegte Personen lassen sich löschen")
    if any(x["slug"].startswith(code + "-") for x in album_links(fresh=True)):
        raise ValueError("Zuerst die geteilten Alben entfernen")
    if any(x["slug"].startswith(code + "-") for x in object_links()):
        raise ValueError("Zuerst die geteilten Dateien entfernen")
    gone = names.pop(code)
    act(f"Person '{gone}' gelöscht", gone)
    save_rcpt(names)
    drop_pic(code)
    with _person_lock:  # fällt aus allen Gruppen und Beziehungen
        persons = load_persons()
        persons.pop(code, None)
        for p in persons.values():
            (p.get("rel") or {}).pop(code, None)
            if code in (p.get("members") or []):
                p["members"] = [c for c in p["members"] if c != code]
        save_persons(persons)


PAGE = """<!doctype html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex, nofollow">
<title>{title}</title><style>
body{{font:16px/1.5 system-ui,sans-serif;margin:0;background:#f6f6f4;color:#222}}
main{{max-width:640px;margin:0 auto;padding:24px 16px}}h1{{font-size:1.4em;margin:0 0 16px}}
ul{{list-style:none;padding:0;margin:0}}li a{{display:block;padding:12px 14px;margin:0 0 8px;background:#fff;
border-radius:8px;color:inherit;text-decoration:none;box-shadow:0 1px 2px #0002}}li a:hover{{background:#eef3ff}}
@media (prefers-color-scheme:dark){{body{{background:#1b1b1d;color:#eee}}li a{{background:#2a2a2e}}li a:hover{{background:#33384a}}}}
</style></head><body><main><h1>{title}</h1>{body}</main></body></html>"""


# Übersicht im Stil der Immich-Albenliste: Suche, Liste (Standard) oder Kacheln mit Titelbild
OVERVIEW_JS = """const al=document.getElementById('al'),q=document.getElementById('q'),n=document.getElementById('n'),
vb=document.getElementById('vb'),ob=document.getElementById('ob'),obs=document.getElementById('obs'),items=[...al.children,...(ob?ob.children:[])];
const norm=s=>s.normalize('NFD').replace(/[\\u0300-\\u036f]/g,'').toLowerCase();
items.forEach(li=>li.k=norm(li.dataset.t));
q.oninput=()=>{const w=norm(q.value).split(/\\s+/).filter(Boolean);let k=0;
for(const li of items){const ok=w.every(x=>li.k.includes(x));li.hidden=!ok;k+=ok}
n.textContent=w.length?k+' von '+items.length:'';document.getElementById('none').hidden=k>0;
if(obs)obs.hidden=![...ob.children].some(li=>!li.hidden)};
function view(v){document.body.className=v;vb.dataset.v=v;try{localStorage.setItem('albenAnsicht',v)}catch(e){}}
vb.onclick=()=>view(document.body.className==='tiles'?'list':'tiles');
let sk='t',sd=-1;
document.querySelectorAll('.head button').forEach(b=>b.onclick=()=>{const k=b.dataset.k;sd=k===sk?-sd:(k==='t'?1:-1);sk=k;
const val=li=>k==='t'?li.k:+li.dataset[k]||0;
items.sort((a,b)=>(val(a)<val(b)?-1:val(a)>val(b)?1:0)*sd).forEach(li=>li.parentNode.appendChild(li));
document.querySelectorAll('.head button').forEach(x=>x.dataset.s=x===b?(sd>0?'asc':'desc'):'')});
let v='list';try{v=localStorage.getItem('albenAnsicht')||'list'}catch(e){}view(v);
const tm=document.getElementById('tm');
function tmSync(){const x=tm.dataset[document.documentElement.dataset.theme==='dark'?'l':'d'];tm.title=x;tm.setAttribute('aria-label',x)}
tm.onclick=()=>{const t=document.documentElement.dataset.theme==='dark'?'light':'dark';
document.documentElement.dataset.theme=t;try{localStorage.setItem('albenTheme',t)}catch(e){}tmSync()};tmSync();"""
# Hell/Dunkel schon im <head> setzen (gespeicherte Wahl, sonst hell, Entscheid 82), damit nichts aufblitzt
OVERVIEW_THEME_JS = """let t;try{t=localStorage.getItem('albenTheme')}catch(e){}
document.documentElement.dataset.theme=t==='dark'?'dark':'light';"""
# Like (Entscheid 78): Besucher-Kennung 16 Byte hex in localStorage, Header X-Visitor; optimistisch zeichnen, bei Fehler zurück
OVERVIEW_LIKE_JS = """(()=>{const b=document.getElementById('lk');if(!b)return;const h=b.querySelector('.h'),k=b.querySelector('.k');
let id='';try{id=localStorage.getItem('smartVisitor')||'';if(!/^[A-Za-z0-9_-]{8,64}$/.test(id)){const a=new Uint8Array(16);
crypto.getRandomValues(a);id=[...a].map(x=>x.toString(16).padStart(2,'0')).join('');localStorage.setItem('smartVisitor',id)}}catch(e){id=''}
let n=+b.dataset.n||0,on=false;const p=location.pathname,u=(p.endsWith('/')?p.slice(0,-1):p)+'/like';
function draw(pulse){h.textContent=on?'\u2665':'\u2661';k.textContent=n>0?n:'';b.setAttribute('aria-pressed',on);
const d=b.dataset,t=on?(n===1?d.l1:d.ln).replace('{n}',n):d.l0;b.title=t;b.setAttribute('aria-label',t);
if(pulse){b.classList.remove('p');void b.offsetWidth;b.classList.add('p')}}
function send(m,body){return fetch(u,{method:m,headers:{'X-Visitor':id,'Content-Type':'application/json'},body,credentials:'same-origin'})
.then(r=>r.ok?r.json():Promise.reject(r.status))}
draw();if(!id){b.disabled=true;return}
send('GET').then(j=>{n=j.likes;on=j.liked;draw()}).catch(()=>{});
b.onclick=()=>{const o=[n,on];on=!on;n=Math.max(0,n+(on?1:-1));draw(on);
if(on&&window.hp)hp.track('Like');send('POST',JSON.stringify({on})).then(j=>{n=j.likes;on=j.liked;draw()}).catch(()=>{[n,on]=o;draw()})}})();"""
# Logo von Immich (dessen icon.svg), eingebettet: Immich benennt seine Dateien um, und aussen kommt nur /s/ zu dieser App
IMMICH_LOGO = "data:image/svg+xml;base64," + base64.b64encode(
    b'<svg xmlns="http://www.w3.org/2000/svg" xml:space="preserve" viewBox="0 0 792 792">'
    b'<path fill="#fa2921" d="M375.5 267.6c38.6 34.2 69.8 70.9 89.8 105.4 34.4-61.5 57.4-134.7 57.7-181.2v-1c0-68.9-68.8-95.7-128-95.7s-128 26.8-128 95.7v3.8c33 14.6 72.1 40.9 108.5 73"/>'
    b'<path fill="#ed79b5" d="M164.7 455.6c24.2-26.8 61.2-56 103-80.6 44.5-26.2 89-44.5 128-52.8-47.9-51.8-110.3-96.3-154.6-111l-.8-.2c-65.6-21.3-112.4 35.8-130.7 92.1-18.3 56.4-14 130 51.6 151.4z"/>'
    b'<path fill="#ffb400" d="M681 302.2c-18.2-56.3-65-113.5-130.6-92.2l-3.5 1.2c-3.8 36-16.6 81.3-36 125.8-20.6 47.3-45.8 88.2-72.5 118 69.2 13.7 145.9 13 190.3-1.2q.5 0 .8-.3c65.6-21.3 69.9-95 51.6-151.3"/>'
    b'<path fill="#1e83f7" d="M336.5 510.7c-11.1-50.4-14.8-98.4-10.7-138-64 29.5-125.6 75.2-153.2 112.7l-.5.7c-40.6 55.8-.7 118 47.2 152.7 48 34.9 119.4 53.6 159.9-2.2l2.2-3c-18.1-31.3-34.4-75.5-44.9-122.9"/>'
    b'<path fill="#18c249" d="M617.6 482.5c-35.4 7.6-82.4 9.3-130.7 4.7-51.4-5-98.2-16.3-134.7-32.5 8.4 70 32.8 142.7 59.9 180.6l.5.7c40.5 55.8 112 37 159.9 2.2s87.8-96.9 47.3-152.7z"/></svg>').decode()
OVERVIEW_CSP = ("default-src 'none'; style-src 'unsafe-inline'; img-src {origin} 'self' data:; script-src "
                + (f"{UMAMI_ORIGIN} " if UMAMI_LINKS else "")
                + " ".join(csp_hash(s) for s in (OVERVIEW_THEME_JS, OVERVIEW_JS, OVERVIEW_LIKE_JS)
                           + ((HP_UMAMI_JS,) if UMAMI_LINKS else ()))
                + "; connect-src 'self'" + (f" {UMAMI_ORIGIN}" if UMAMI_LINKS else ""))
# Dunkel wie Puzzle (Entscheid 82): Hintergrund #16191b, Leiste rgba(20,22,24,.6), Rand rgba(255,255,255,.3), Links der Fusszeile #ccc
OVERVIEW_DARK = ("--bg:#16191b;--fg:#e5e5e5;--mut:#9ca3af;--pri:#adcbfa;--soft:#25292c;--row:#1c1f21;--line:#2f3336;--ph:#2a2e31;"
                 "--bar:rgba(20,22,24,.6);--edge:rgba(255,255,255,.3);--ftl:#ccc")
# Hell/Dunkel-Knopf: Tooltip und aria-label zeigen, wohin er schaltet
THEME_TEXT = {"de": ("Dunkel", "Hell"), "en": ("Dark", "Light")}
OVERVIEW = """<!doctype html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex, nofollow">
<title>{title}</title>{og}<link rel="icon" type="image/svg+xml" href="{logo}"><script>{theme}</script>{umami}<style>
:root{{--bg:#fff;--fg:#111;--mut:#6b7280;--pri:#4250af;--soft:#f1f1f4;--row:#f9f9fb;--line:#e5e7eb;--ph:#e5e7eb;
--bar:#fff;--edge:#e5e7eb;--ftl:inherit;color-scheme:light}}
:root[data-theme=dark]{{{dark};color-scheme:dark}}
#tools{{margin-left:auto;display:flex;align-items:center;gap:8px}}
#tools button{{height:40px;min-width:40px;display:flex;align-items:center;justify-content:center;gap:6px;border:1px solid var(--edge);
background:var(--bar);color:inherit;font:inherit;font-size:15px;padding:0;border-radius:999px;cursor:pointer}}
#tools button:hover{{background:var(--soft)}}#tm svg{{width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}}
#lk{{padding:0 14px!important}}#lk .h{{color:#ff5a6e;font-size:19px;line-height:1}}#lk .k:empty{{display:none}}
#lk.p .h{{animation:lp .4s ease}}@keyframes lp{{40%{{transform:scale(1.35)}}}}
.ft{{font-size:12px;color:#aaa;text-align:center;padding:8px 16px 24px;line-height:1.6}}.ft a{{color:var(--ftl);text-decoration:underline}}
:root[data-theme=dark] #tm .moon,:root:not([data-theme=dark]) #tm .sun{{display:none}}
*{{box-sizing:border-box}}body{{font:16px/1.4 system-ui,-apple-system,"Segoe UI",sans-serif;margin:0;background:var(--bg);color:var(--fg)}}
header{{display:flex;align-items:center;gap:10px;padding:12px 16px;border-bottom:1px solid var(--edge);background:var(--bar)}}
header img{{width:34px;height:34px}}header b{{font-size:28px;font-weight:600;color:var(--pri);letter-spacing:-.5px}}
main{{max-width:1400px;margin:0 auto;padding:0 16px 32px}}
.bar{{display:flex;align-items:center;gap:12px;flex-wrap:wrap;padding:14px 0;position:sticky;top:0;background:var(--bar);-webkit-backdrop-filter:blur(12px);backdrop-filter:blur(12px);z-index:2}}
h1{{font-size:18px;font-weight:500;margin:0 8px 0 0;white-space:nowrap}}
.search{{flex:1;min-width:200px;max-width:480px;display:flex;align-items:center;gap:8px;background:var(--soft);border-radius:999px;padding:0 16px}}
.search input{{flex:1;border:0;background:none;font:inherit;color:inherit;padding:10px 0;outline:none;min-width:0}}
.search svg,#vb svg{{width:20px;height:20px;flex:none;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}}
#n{{color:var(--mut);font-size:14px;white-space:nowrap}}
#vb{{margin-left:auto;display:flex;align-items:center;gap:6px;border:0;background:none;color:inherit;font:inherit;font-size:15px;
padding:8px 12px;border-radius:999px;cursor:pointer}}#vb:hover{{background:var(--soft)}}
#vb[data-v=list] .il,#vb[data-v=tiles] .it{{display:none}}
ul{{list-style:none;margin:0;padding:0}}a{{color:inherit;text-decoration:none}}
.ph{{display:flex;align-items:center;justify-content:center;background:var(--ph);color:var(--mut)}}
a.wait{{opacity:.5;cursor:default;pointer-events:none}}
.head{{display:none}}
.list .head{{display:grid;border:1px solid var(--line);border-radius:12px;margin:0 0 12px;padding:10px 20px}}
.list .head,.list li a{{grid-template-columns:minmax(0,1fr) 130px 150px 150px;gap:12px;align-items:center}}
.head button{{border:0;background:none;color:var(--pri);font:inherit;font-weight:500;cursor:pointer;text-align:center;padding:4px}}
.head button:first-child{{text-align:left}}.head button[data-s=asc]::before{{content:"↑ "}}.head button[data-s=desc]::before{{content:"↓ "}}
.list ul{{border-radius:12px;overflow:hidden}}
.list li a{{display:grid;padding:14px 20px}}.list li:nth-child(odd) a{{background:var(--row)}}.list li a:hover{{background:var(--soft)}}
.list li .c,.list li .e,.list li .o{{text-align:center}}.list li img,.list li .ph,.list li .d{{display:none}}
.tiles ul{{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:28px 20px}}
.tiles li a{{display:block}}.tiles li img,.tiles li .ph{{display:block;width:100%;aspect-ratio:1;object-fit:cover;border-radius:14px}}
.tiles li a:hover img{{filter:brightness(.9)}}
.tiles li .t{{display:block;font-weight:600;font-size:17px;line-height:1.25;margin:10px 0 2px;word-break:break-word}}
.tiles li .d,.tiles li .c{{display:block;color:var(--mut);font-size:14px}}.tiles li .e,.tiles li .o{{display:none}}
@media (max-width:640px){{.list .head,.list li a{{grid-template-columns:minmax(0,1fr) auto}}.list li .c{{white-space:nowrap;font-size:14px}}.list .e,.list .o,.head .x{{display:none}}
.list li a,.list .head{{padding:12px 14px}}.tiles ul{{grid-template-columns:1fr 1fr;gap:20px 12px}}.tiles li .t{{font-size:15px}}h1{{width:100%}}}}
#none{{color:var(--mut);padding:12px 4px}}
#obs h2{{font-size:18px;font-weight:500;margin:28px 0 12px}}.pl{{display:none}}.tiles li a{{position:relative}}
.tiles .pl{{display:flex;align-items:center;gap:4px;position:absolute;top:10px;left:10px;background:#000a;color:#fff;
font-size:13px;padding:3px 8px;border-radius:999px}}
.list li a.g,.tiles li a.g{{display:inline-block;padding:0;background:none;color:var(--mut);font-size:13px;line-height:1.35;text-decoration:underline;overflow-wrap:anywhere}}
.list li a.g:hover,.tiles li a.g:hover{{color:var(--pri);background:none}}.gs{{display:block;position:relative;z-index:1;font-size:13px;color:var(--mut)}}
.list li:nth-child(odd){{background:var(--row)}}.list .gs{{padding:0 20px 12px;margin-top:-10px}}.tiles .gs{{margin-top:2px}}
.grp{{margin:14px 0 0;color:var(--mut);font-size:15px;line-height:1.6;overflow-wrap:anywhere}}.grp b{{color:var(--fg);font-weight:500}}
.grp a{{color:var(--pri);text-decoration:underline}}@media (max-width:640px){{.list .gs{{padding:0 14px 10px;margin-top:-8px}}}}
.me{{display:flex;align-items:center;gap:18px;padding:20px 0 0}}.me span{{font-size:26px;font-weight:600;line-height:1.2;word-break:break-word}}
.me img{{display:block;flex:none;width:96px;height:96px;border-radius:50%;object-fit:cover;background:var(--ph)}}
@media (max-width:640px){{.me{{padding-top:14px;gap:14px}}.me img{{width:72px;height:72px}}.me span{{font-size:21px}}}}
.hpSend{{padding:12px 0 0}}.hpSend button{{font:inherit;font-size:14px;padding:8px 14px;border-radius:8px;border:1px solid color-mix(in srgb,currentColor 30%,transparent);background:none;color:inherit;cursor:pointer}}
</style></head><body class="list"><header><img src="{logo}" alt=""><b>immich</b><div id="tools">
<button id="tm" type="button" title="{tmd}" aria-label="{tmd}" data-d="{tmd}" data-l="{tml}">
<svg class="moon" viewBox="0 0 24 24"><path d="M12 3c.132 0 .263 0 .393 0a7.5 7.5 0 0 0 7.92 12.446a9 9 0 1 1 -8.313 -12.454z"/></svg>
<svg class="sun" viewBox="0 0 24 24"><circle cx="12" cy="12" r="4"/>
<path d="M3 12h1m8 -9v1m8 8h1m-9 8v1m-6.4 -15.4l.7 .7m12.1 -.7l-.7 .7m0 11.4l.7 .7m-12.1 -.7l-.7 .7"/></svg></button>
<button id="lk" type="button" data-n="{likes}" aria-pressed="false" title="{lk0}" aria-label="{lk0}" data-l0="{lk0}" data-l1="{lk1}" data-ln="{lkn}"><span class="h">♡</span><span class="k"></span></button>
</div></header><main>{me}
<div class="bar"><h1>{title}</h1>
<label class="search"><svg viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/></svg>
<input id="q" type="search" placeholder="Alben durchsuchen" autocomplete="off" aria-label="Alben durchsuchen"></label>
<span id="n"></span>
<button id="vb" type="button" data-v="list"><span class="it"><svg viewBox="0 0 24 24"><rect x="4" y="4" width="6" height="6" rx="1"/>
<rect x="14" y="4" width="6" height="6" rx="1"/><rect x="4" y="14" width="6" height="6" rx="1"/><rect x="14" y="14" width="6" height="6" rx="1"/>
</svg></span><span class="it">Kacheln</span><span class="il"><svg viewBox="0 0 24 24"><path d="M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01"/>
</svg></span><span class="il">Liste</span></button></div>
<div class="head"><button data-k="t" data-s="desc">Titel</button><button data-k="n">Anzahl</button><button class="x" data-k="e">Neuestes Foto</button>
<button class="x" data-k="s">Ältestes Foto</button></div>
<ul id="al">{items}</ul><div id="none" hidden>Kein Album gefunden.</div>{objects}</main>{footer}
<script>{script}</script><script>{like}</script></body></html>"""
MONTHS = ["Jan.", "Feb.", "März", "Apr.", "Mai", "Juni", "Juli", "Aug.", "Sep.", "Okt.", "Nov.", "Dez."]


def date_range(start, end):
    """Zeitraum wie in Immich: «Okt. 2026», «Sep. – Okt. 2026», «Dez. 1974 – Okt. 2026»."""
    if not (start and end):
        return ""
    (y1, m1), (y2, m2) = (start[:4], MONTHS[int(start[5:7]) - 1]), (end[:4], MONTHS[int(end[5:7]) - 1])
    if (y1, m1) == (y2, m2):
        return f"{m1} {y1}"
    return f"{m1} – {m2} {y2}" if y1 == y2 else f"{m1} {y1} – {m2} {y2}"


def object_items(objs, base):
    """Einzelne Dateien der Übersicht, im selben Format wie die Alben; Filme mit Play-Zeichen und Dauer."""
    out = []
    for o in objs:
        s, t = urllib.parse.quote(o["slug"]), o["name"]
        video = o["type"] == "VIDEO"
        dur = duration_label(o["duration"]) if video else ""
        label = (f"{o['count']} Dateien" if o["count"] > 1 else ("Film" + (f" · {dur}" if dur else "") if video else "Foto"))
        d, num = o["date"], o["date"].replace("-", "")
        de = f"{d[8:10]}.{d[5:7]}.{d[:4]}" if d else ""
        pl = f'<span class="pl">▶ {html.escape(dur)}</span>' if video else ""
        if o.get("from"):  # gesperrt bis «Gültig ab»: ausgegraut, ohne Link und ohne Bild (Entscheid 39)
            label, a, img = f"ab {de_date(o['from'])}", '<a class="wait" aria-disabled="true">', '<span class="ph">–</span>'
        else:
            a = f'<a href="{base}/s/{s}">'
            # mit Passwort kein Bild: Immich prüft das Passwort bei ?slug= nicht, Asset-ID und Bild blieben sonst offen
            img = ('<span class="ph">🔒</span>' if o.get("password") else
                   f'<img loading="lazy" alt="" src="{base}/api/assets/{urllib.parse.quote(o["thumb"])}/thumbnail?slug={s}">{pl}')
        out.append(f'<li data-t="{html.escape(t)}" data-n="{o["count"]}" data-e="{num}" data-s="{num}">{a}{img}'
                   f'<span class="t">{html.escape(t)}</span><span class="d">{de}</span><span class="c">{label}</span>'
                   f'<span class="e">{de}</span><span class="o">{de}</span></a></li>')
    return out


# Like-Texte der Übersicht nach Sprache (Entscheid 81, wie Puzzle); der übrige Inhalt bleibt deutsch
LIKE_TEXT = {"de": ("Gefällt mir", "Dir gefällt das, zusammen {n} Like", "Dir gefällt das, zusammen {n} Likes"),
             "en": ("Like", "You like this, {n} like in total", "You like this, {n} likes in total")}


def overview_page(code, albums, objs=None, lang="de"):
    """Übersicht einer Person: ihre Alben und die ihrer Gruppen, darunter die einzeln geteilten Fotos und Filme.
    Übersicht einer Gruppe: oben ihre Mitglieder."""
    groups, members, own = overview_groups(code), overview_members(code), albums
    albums = overview_albums(own, groups)
    objs = code_objects(code) if objs is None else objs
    meta, base, items = {x["slug"]: x for x in album_links()}, html.escape(SHARE_URL), []
    link = lambda g, cls="": f'<a{cls} href="{html.escape(g["url"], quote=True)}">{html.escape(g["name"])}</a>'  # noqa: E731
    for t, slug, frm in albums:
        m, s = meta.get(slug, {}), urllib.parse.quote(slug)
        src = f'<span class="gs">aus Gruppe {", ".join(link(g, " class=g") for g in frm)}</span>' if frm else ""
        img = (f'<img loading="lazy" alt="" src="{base}/api/assets/{urllib.parse.quote(m["thumb"])}/thumbnail?slug={s}">'
               if m.get("thumb") and not m.get("password") else '<span class="ph">🔒</span>' if m.get("password") else '<span class="ph">–</span>')
        de = lambda d: f"{d[8:10]}.{d[5:7]}.{d[:4]}" if d else ""  # noqa: E731
        num = lambda d: d.replace("-", "")  # noqa: E731
        cnt = m.get("count") or 0
        label = f"{cnt:,}".replace(",", "'") + (" Element" if cnt == 1 else " Elemente")
        a = f'<a href="{base}/s/{s}">'
        if m.get("from"):  # gesperrt bis «Gültig ab»: ausgegraut, ohne Link und ohne Bild (Entscheid 39)
            a, img, label = '<a class="wait" aria-disabled="true">', '<span class="ph">–</span>', f"ab {de_date(m['from'])}"
        items.append(f'<li data-t="{html.escape(t)}" data-n="{cnt}" data-e="{num(m.get("end", ""))}" '
                     f'data-s="{num(m.get("start", ""))}">{a}{img}<span class="t">{html.escape(t)}</span>'
                     f'<span class="d">{date_range(m.get("start"), m.get("end"))}</span><span class="c">{label}</span>'
                     f'<span class="e">{de(m.get("end", ""))}</span><span class="o">{de(m.get("start", ""))}</span></a>{src}</li>')
    # Bild der Person (unter «Personen» gewählt) über dem Titel, rechts daneben ihr Name;
    # das Bild kommt über diesen Port, nicht über Immich
    pic, name = code_pic(code), overview_name(code, own)
    img = f'<img alt="" src="/s/{urllib.parse.quote(ov_addr(code))}/{PIC_PATH}">' if pic_url(pic) else ""
    me = f'<div class="me">{img}<span>{html.escape(name)}</span></div>' if img or name else ""
    if members:
        me += f'<p class="grp"><b>Mitglieder ({len(members)}):</b> {html.escape(", ".join(members))}</p>'
    if groups:
        me += (f'<p class="grp"><b>{"Deine Gruppe" if len(groups) == 1 else "Deine Gruppen"}:</b> '
               + ", ".join(link(g) + (" (mit Passwort)" if g["lock"] else "") for g in groups) + "</p>")
    if hp_can_mail(code_contact(code)):
        me += (f'<form class="hpSend" method="post" action="/s/{urllib.parse.quote(ov_addr(code))}/homepage"><button>'
               + ("Send link to my homepage" if lang == "en" else "Link zu meiner Homepage senden") + "</button></form>")
    objects = (f'<section id="obs"><h2>Einzelne Dateien ({len(objs)})</h2><ul id="ob">{"".join(object_items(objs, base))}</ul></section>'
               if objs else "")
    return OVERVIEW.format(title=f"Alben ({len(albums)})", og=overview_og(code, albums, name, len(objs)), logo=IMMICH_LOGO, items="".join(items),
                           objects=objects, script=OVERVIEW_JS, me=me, like=OVERVIEW_LIKE_JS,
                           likes=overview_likes(code)["likes"], footer=footer_html(lang),
                           **dict(zip(("lk0", "lk1", "lkn"), LIKE_TEXT.get(lang, LIKE_TEXT["de"]))),
                           **dict(zip(("tmd", "tml"), THEME_TEXT.get(lang, THEME_TEXT["de"]))),
                           theme=OVERVIEW_THEME_JS, dark=OVERVIEW_DARK, umami=umami_tags(UMAMI_LINKS, "/link/album-overview", inline=True))


PIC_PATH = "_bild"
OG_PATH = "_vorschau"


def overview_og(code, albums, name, files=0):
    """Für Messenger: Name, Anzahl Alben (und Dateien) und der Polaroid-Stapel aus Alben und Dateien der Person."""
    n = len(albums)
    desc = f'{n} {"Album" if n == 1 else "Alben"}' + (f' · {files} {"Datei" if files == 1 else "Dateien"}' if files else "")
    return (f'<meta property="og:type" content="website"><meta property="og:title" content="{html.escape(name or "Alben", quote=True)}">'
            f'<meta property="og:description" content="{desc}">'
            f'<meta property="og:image" content="{html.escape(OVERVIEW_URL, quote=True)}/s/{urllib.parse.quote(ov_addr(code))}/{OG_PATH}">'
            '<meta property="og:image:width" content="1200"><meta property="og:image:height" content="675">'
            '<meta name="twitter:card" content="summary_large_image">')


def overview_name(code, albums):
    """Name über der Übersicht: eigener Name, sonst die verknüpfte Immich-Person, sonst «Person - X» aus
    dem Albumtitel. Nie Code oder Albumtitel."""
    name = load_rcpt().get(code, "").strip() or (contact_spare(code) or {}).get("name", "")
    pid = person_rec(code).get("person") or (load_pics().get(code) or {}).get("person")
    if not name and pid:
        try:
            name = (api("GET", f"/people/{check_id(pid)}") or {}).get("name", "").strip()
        except (ImmichError, ValueError):
            pass
    return name or next((t.split(" - ", 1)[1].strip() for t, _ in albums if t.lower().startswith("person - ")), "")


def pic_data(code):
    """Bild einer Person für ihre Übersicht (Gesicht der verknüpften Immich-Person oder gewähltes Foto)."""
    pic = code_pic(code)
    if pic.get("person"):
        return api("GET", f"/people/{check_id(pic['person'])}/thumbnail", raw=True)
    if pic.get("asset"):
        return api("GET", f"/assets/{check_id(pic['asset'])}/thumbnail?size=thumbnail", raw=True)
    return None


_fails, _blocked, _fails_lock = {}, {}, threading.Lock()


def note_fail(ip):
    """Ungültigen Link von dieser IP zählen; ab FAIL_LIMIT in FAIL_WINDOW wird sie gesperrt."""
    now = time.time()
    with _fails_lock:
        if len(_fails) > 10000:  # Speicher begrenzen
            _fails.clear()
        for k in [k for k, t in _blocked.items() if t < now]:
            del _blocked[k]
        t = [x for x in _fails.get(ip, []) if x > now - FAIL_WINDOW] + [now]
        _fails[ip] = t
        if len(t) >= FAIL_LIMIT:
            _blocked[ip] = now + BLOCK_MIN * 60
            del _fails[ip]
            log(f"Öffentlicher Port: {ip} für {BLOCK_MIN} Min gesperrt ({FAIL_LIMIT} ungültige Links)")


class LinkHandler(HomepageRoutes, BaseHTTPRequestHandler):
    """Öffentlicher Port (über NPM): /s/<Code> -> Übersicht der Alben dieses Codes,
    /s/<Code>/<album>[/…] -> Weiterleitung auf das Immich-Album,
    /og/<Slug oder Key>.jpg -> Linkvorschau eines Immich-Links,
    /p/<Link-ID>/ -> persönliche Homepage eines Kontakts. Sonst nichts."""

    def log_message(self, fmt, *args):
        pass

    def reply(self, code, body="", location=None, csp="default-src 'none'; style-src 'unsafe-inline'", cookie=None):
        data = body.encode()
        self.send_response(code)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", csp)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def hint(self, code, title, body, grund):
        """Hinweisseite eines Links (kein Inhalt, kein eigener Zähler) als Karte, mit Umami-Meldung und passender CSP."""
        return self.reply(code, hint_html(title, body, grund), csp=WAIT_CSP)

    def link_parts(self):
        """Pfadteile der Anfrage; http.server liest die Anfragezeile als Latin-1, Umlaute im Code kommen roh oder als %C3%B6."""
        raw = urllib.parse.urlparse(self.path).path.encode("latin-1", "replace").decode("utf-8", "replace")
        return [x for x in urllib.parse.unquote(raw).split("/") if x]

    def blocked(self):
        """Sperre nach zu vielen Fehlversuchen (429): gehört zum Fall Passwort (Entscheid 52), Umami nur auf Seiten."""
        t, b = "Zu viele Versuche", "<p>Bitte später nochmals versuchen.</p>"
        return self.hint(429, t, b, "passwort") if is_hint_page(self.link_parts()) else self.reply(429, PAGE.format(title=t, body=b))

    def pixel(self):
        data = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")
        self.send_response(200)
        self.send_header("Content-Type", "image/gif")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def image(self, data, ctype):
        self.send_response(200)
        self.send_header("Content-Type", ctype if ctype.startswith("image/") else "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=3600")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def script(self, body):
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/javascript; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def jsend(self, code, obj, cookie=None):
        data = json.dumps(obj).encode()
        self.send_response(code)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def like_route(self, parts):
        """/s/<Code>/like (Entscheid 78): GET = Stand für diesen Besucher, POST {"on":bool} = setzen/zurücknehmen.
        Deaktiviert oder Passwort nicht freigeschaltet: 403. Nie ein Fehlversuch (keine Sperre)."""
        code = parts[1]
        if self.ov_gate(code):
            return self.jsend(403, {"error": "Nicht verfügbar"})
        visitor = (self.headers.get("X-Visitor") or "").strip()
        if self.command == "POST":
            n = min(int(self.headers.get("Content-Length") or 0), 1024)
            try:
                on = json.loads(self.rfile.read(n).decode("utf-8") or "{}").get("on")
            except (ValueError, AttributeError):
                on = None
            if not isinstance(on, bool):
                return self.jsend(400, {"error": "on fehlt"})
            try:
                return self.jsend(200, overview_like(code, visitor, on))
            except ValueError as e:
                return self.jsend(400, {"error": str(e)})
        return self.jsend(200, overview_likes(code, visitor))

    def is_like(self, parts):
        if len(parts) != 3 or parts[0] != "s" or parts[2] != "like":
            return False
        c = code_albums(parts[1])
        return bool(c) and "like" not in c["slugs"]

    def do_GET(self):
        # hinter NPM ist die Absender-IP im Header; direkt im LAN die der Verbindung
        ip = self.headers.get("X-Real-IP") or self.client_address[0]
        if _blocked.get(ip, 0) > time.time():
            return self.blocked()
        try:
            # http.server liest die Anfragezeile als Latin-1; Umlaute im Code kommen roh oder als %C3%B6
            raw = urllib.parse.urlparse(self.path).path.encode("latin-1", "replace").decode("utf-8", "replace")
            path = urllib.parse.unquote(raw)
            parts = self.ov_parts([x for x in path.split("/") if x])
            if parts[:1] == ["p"]:
                return self.hp_get(parts[1:], ip)
            c = code_albums(parts[1]) if len(parts) >= 2 and parts[0] == "s" else None
            if len(parts) == 3 and parts[:2] == ["og", "g"] and parts[2].endswith(".js"):
                # Auf jeder Immich-Seite /s/<Slug> und /share/<Key> (NPM fügt es ein): gesperrt bis «Gültig ab» ->
                # weiter zur Hinweisseite, sonst leer. Nie ein Fehlversuch, bei Störung leer (der Link bleibt in Immich gesperrt)
                ref = parts[2][:-3]
                try:
                    frm = ref_pending(ref)
                except (ImmichError, OSError) as e:
                    log(f"Gültig ab prüfen: {e}"[:300])
                    frm = ""
                return self.script(f"location.replace({json.dumps('/og/wait/' + urllib.parse.quote(ref))});" if frm else SHARE_TRACK_JS)
            if len(parts) == 3 and parts[:2] == ["og", "wait"]:
                ref = parts[2]
                frm = ref_pending(ref)
                kind = "share" if ref in _ref_cache.get("keys", ()) else "s"
                if frm:  # Umami ja, eigener Aufrufzähler nein (zählt erst den gültigen Link)
                    return self.reply(200, wait_page(frm, auth_lang(self.headers), kind), csp=WAIT_CSP)  # wait_page setzt grund selbst
                if link_by_ref(ref):  # inzwischen gültig: zurück zum Link
                    return self.reply(302, location=f"{SHARE_URL}/{kind}/{urllib.parse.quote(ref)}")
            if len(parts) == 3 and parts[:2] == ["og", "v"] and parts[2].endswith(".gif"):
                # Zählbild auf den Immich-Seiten /s/<Slug> und /share/<Key> (NPM fügt es ein); zählt nur echte Browser
                try:
                    lid = self.command == "GET" and link_by_ref(parts[2][:-4])
                    if lid and not ref_pending(parts[2][:-4]):
                        count_view(lid, ip, self.headers.get("User-Agent", ""))
                except (ImmichError, OSError) as e:  # Zählen darf die Seite nie stören
                    log(f"Aufruf zählen: {e}"[:300])
                return self.pixel()
            if c and len(parts) == 3 and parts[2] == "like" and "like" not in c["slugs"]:
                return self.like_route(parts)
            if c and len(parts) >= 2 and len(parts) <= 3:
                gate = self.ov_gate(parts[1])
                if gate == "lock":
                    return self.hp_hint("lock") if len(parts) == 2 else self.reply(404, PAGE.format(title="Nicht gefunden", body=""))
                if gate == "off" and not (len(parts) == 3 and parts[2] in c["slugs"] and not person_rec(parts[1]).get("off")):  # Album-Links bleiben
                    t, b = "Nicht mehr verfügbar", "<p>Diese Seite ist nicht mehr verfügbar.</p>"
                    return self.hint(403, t, b, "nicht-aktiv") if len(parts) == 2 else self.reply(404, PAGE.format(title=t, body=b))
                if gate == "pw" and len(parts) == 2:
                    return self.hint(200, "Passwort", OV_FORM.format(err=""), "passwort")
                if gate == "pw" and parts[2] in (PIC_PATH, OG_PATH):
                    return self.reply(404, PAGE.format(title="Nicht gefunden", body="<p>Kein Bild.</p>"))
            if c and len(parts) == 2:
                if self.command == "GET" and "prefetch" not in (self.headers.get("Purpose") or self.headers.get("Sec-Purpose") or ""):
                    count_view("code:" + parts[1], ip, self.headers.get("User-Agent", ""))
                origin = "{0.scheme}://{0.netloc}".format(urllib.parse.urlparse(SHARE_URL))
                return self.reply(200, overview_page(parts[1], c["albums"], lang=auth_lang(self.headers)), csp=OVERVIEW_CSP.format(origin=origin))
            if c and len(parts) == 3 and parts[2] == PIC_PATH and PIC_PATH not in c["slugs"]:
                try:
                    img = pic_data(parts[1])
                except (ImmichError, ValueError) as e:  # Bild in Immich weg: kein Fehlversuch, Seite zeigt den Platzhalter
                    log(f"Übersicht-Bild: {e}"[:300])
                    img = None
                if img:
                    return self.image(*img)
                return self.reply(404, PAGE.format(title="Nicht gefunden", body="<p>Kein Bild.</p>"))
            if c and len(parts) == 3 and parts[2] == OG_PATH and OG_PATH not in c["slugs"]:
                img = code_preview_image(parts[1])
                if img:
                    return self.image(*img)
                return self.reply(404, PAGE.format(title="Nicht gefunden", body="<p>Kein Bild.</p>"))
            if len(parts) == 2 and parts[0] == "og" and parts[1].endswith(".jpg"):
                if ref_pending(parts[1][:-4]):
                    return self.reply(404, PAGE.format(title="Nicht gefunden", body="<p>Kein Bild.</p>"))
                img = link_preview_image(parts[1][:-4])
                if img:
                    return self.image(*img)
                if img is False:  # echter Link mit Passwort oder ohne Fotos: kein Durchprobieren, nur kein Bild
                    return self.reply(404, PAGE.format(title="Nicht gefunden", body="<p>Kein Bild.</p>"))
            if len(parts) in (3, 4) and parts[:2] == ["og", "zip"]:
                return self.zip_get(parts)
            if len(parts) in (3, 4, 5) and parts[:2] == ["og", "up"]:
                return self.up_get(parts)
            target = c and c["slugs"].get(parts[2])
            if target:
                return self.reply(302, location=f"{SHARE_URL}/s/{urllib.parse.quote(target)}")
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            parts = []
        if self.path.startswith(("/s/", "/og/")):
            note_fail(ip)
        t, b = "Nicht gefunden", "<p>Dieser Link ist nicht (mehr) gültig.</p>"
        if parts == ["s"]:
            return self.hint(404, t, b, "basis")
        if is_hint_page(parts):
            return self.hint(404, t, b, "ungueltig")
        self.reply(404, PAGE.format(title=t, body=b))

    do_HEAD = do_GET

    def zip_unlocked(self, rec):
        name, val = zip_cookie(rec)
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == name and hmac.compare_digest(v, val):
                return True
        return False

    def zip_get(self, parts):
        """/og/zip/<Token>: Seite mit Passwort bzw. Knopf, /og/zip/<Token>/dl: die Datei (mit Range). Abgelaufen: 404 ohne Sperre."""
        lang, token = auth_lang(self.headers), parts[2]
        rec = ZIPS.by_token(token)
        if not rec:
            if ZIPS.is_off(token):
                return self.reply(403, zip_gone_page(lang, off=True), csp=ZIP_CSP)
            if ZIPS.known(token):
                return self.reply(404, zip_gone_page(lang, expired=True), csp=ZIP_CSP)
            note_fail(self.headers.get("X-Real-IP") or self.client_address[0])
            return self.reply(404, zip_gone_page(lang), csp=ZIP_CSP)
        ok = self.zip_unlocked(rec)
        if len(parts) == 3 or parts[3] != "dl" or not ok:
            if len(parts) == 4 and parts[3] in ("dl", "start"):
                if ok:  # /start: gleich nach dem Passwort, Download startet von selbst
                    return self.reply(200, zip_page(rec, lang, True, start=True), csp=ZIP_CSP)
                return self.reply(303, location=f"/og/zip/{token}")
            if len(parts) == 4:
                return self.reply(404, zip_gone_page(lang), csp=ZIP_CSP)
            count_view("zip:" + rec["id"], self.headers.get("X-Real-IP") or self.client_address[0], self.headers.get("User-Agent") or "")
            return self.reply(200, zip_page(rec, lang, ok), csp=ZIP_CSP)
        return self.zip_send(rec)

    def zip_send(self, rec):
        path = ZIPS.path(rec)
        try:
            f = open(path, "rb")
        except OSError:
            return self.reply(404, zip_gone_page(auth_lang(self.headers)), csp=ZIP_CSP)
        with f:
            size = os.fstat(f.fileno()).st_size
            start, end = 0, size - 1
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", (self.headers.get("Range") or "").strip())
            partial = bool(m and (m.group(1) or m.group(2)))
            if partial:
                if m.group(1):
                    start = int(m.group(1))
                    end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
                else:
                    start = max(0, size - int(m.group(2)))
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
            name = re.sub(r"[^\w .()-]+", "_", rec["title"], flags=re.ASCII).strip(" ._") or "Fotos"
            self.send_response(206 if partial else 200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            if partial:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Disposition", f'attachment; filename="{name}.zip"; '
                             f"filename*=UTF-8''{urllib.parse.quote(rec['title'][:100])}.zip")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Robots-Tag", "noindex, nofollow")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command == "HEAD":
                return
            if start == 0:
                ZIPS.count_download(rec["id"])
            f.seek(start)
            left = end - start + 1
            try:
                while left > 0:
                    b = f.read(min(zipdl.CHUNK, left))
                    if not b:
                        break
                    self.wfile.write(b)
                    left -= len(b)
            except (ConnectionError, OSError):
                pass  # Abbruch beim Besucher; Browser setzt mit Range fort

    def zip_post(self, token, pw):
        ip = self.headers.get("X-Real-IP") or self.client_address[0]
        lang, rec = auth_lang(self.headers), ZIPS.by_token(token)
        if not rec:
            if ZIPS.is_off(token):
                return self.reply(403, zip_gone_page(lang, off=True), csp=ZIP_CSP)
            known = ZIPS.known(token)
            if not known:
                note_fail(ip)
            return self.reply(404, zip_gone_page(lang, expired=known), csp=ZIP_CSP)
        if zipdl.check_pw(rec["pwHash"], pw):
            name, val = zip_cookie(rec)
            path = f"/og/zip/{token}"
            self.send_response(303)
            self.send_header("Location", path + "/start")  # Seite «Download startet automatisch» mit Link
            self.send_header("Set-Cookie", f"{name}={val}; Path={path}; Max-Age={ZIP_COOKIE_SEC}; HttpOnly; SameSite=Lax"
                             + ("; Secure" if SHARE_URL.startswith("https") else ""))
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        note_fail(ip)
        return self.reply(401, zip_page(rec, lang, False, err=True), csp=ZIP_CSP)

    def up_unlocked(self, rec):
        if not rec.get("pwHash"):
            return True
        name, val = up_cookie(rec)
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == name and hmac.compare_digest(v, val):
                return True
        return False

    def up_dev(self, rec):
        """(Geräte-ID, Set-Cookie oder None): vorhandener Schlüssel aus dem Cookie, sonst ein neuer (nur dieses Gerät, nur dieser Bereich)."""
        name = up_dev_name(rec)
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == name and up_dev_id(rec, v):
                return up_dev_id(rec, v), None
        key = secrets.token_hex(16)
        return up_dev_id(rec, key), (f"{name}={key}; Path=/og/up/{rec['token']}; Max-Age={UP_DEV_SEC}; HttpOnly; SameSite=Lax"
                                     + ("; Secure" if SHARE_URL.startswith("https") else ""))

    def up_rec(self, token, api_call):
        """Bereich zum Token oder Antwort schon gesendet (None). Unbekannt = Fehlversuch, abgelaufen/aus = ohne Sperre."""
        lang, rec = auth_lang(self.headers), UPLOADS.find(token)
        if rec and UPLOADS.is_open(rec):
            return rec
        if not rec:
            note_fail(self.headers.get("X-Real-IP") or self.client_address[0])
        if api_call:
            self.jsend(410 if rec else 404, {"error": up_text("Upload abgelaufen", lang) if rec else "Nicht gefunden"})
        else:
            self.reply(403 if rec and rec.get("off") else 404, up_gone_page(lang, off=bool(rec and rec.get("off"))), csp=UP_CSP)
        return None

    def up_get(self, parts):
        """/og/up/<Token>: Gästeseite (bzw. Passwort); /og/up/<Token>/status/<ID>: Stand eines angefangenen Uploads."""
        rec = self.up_rec(parts[2], len(parts) > 3)
        if not rec:
            return
        if len(parts) == 3:
            ok = self.up_unlocked(rec)
            count_view("up:" + rec["id"], self.headers.get("X-Real-IP") or self.client_address[0], self.headers.get("User-Agent") or "")
            return self.reply(200, up_page(rec, auth_lang(self.headers), ok), csp=UP_CSP, cookie=self.up_dev(rec)[1] if ok else None)
        if parts[3] == "mine" and self.up_unlocked(rec):
            dev = self.up_dev(rec)[0] if up_dev_name(rec) in (self.headers.get("Cookie") or "") else ""
            mine = UPLOADS.mine(rec, dev)
            if len(parts) == 4:
                return self.jsend(200, {"items": mine})
            if len(parts) == 5 and any(f["id"] == parts[4] for f in mine):
                return self.image(*up_thumb(rec["id"], parts[4]))
            return self.jsend(404, {"error": "Nicht gefunden"})
        if len(parts) == 5 and parts[3] == "status" and self.up_unlocked(rec):
            try:
                return self.jsend(200, UPLOADS.status(rec, parts[4]))
            except KeyError:
                return self.jsend(404, {"error": "Bitte neu laden"})
        return self.jsend(404, {"error": "Nicht gefunden"})

    def up_post(self, parts):
        """Gäste-Upload: /start {guest,name,size,run,modified}, /put/<ID>?at=N (roher Teil), /done {guest,run}.
        Nur gleiche Herkunft und nach dem Passwort (Cookie). Antworten ohne Asset- oder Datei-IDs aus Immich."""
        ip = self.headers.get("X-Real-IP") or self.client_address[0]
        rec = self.up_rec(parts[2], True)
        if not rec:
            return
        lang = auth_lang(self.headers)
        origin = self.headers.get("Origin")
        # NPM leitet mit interner Adresse weiter (Host = <Server>:<Port>): öffentliche Namen gelten auch
        own = {self.headers.get("Host") or "", self.headers.get("X-Forwarded-Host") or "",
               urllib.parse.urlparse(SHARE_URL).netloc, urllib.parse.urlparse(PUBLIC_URL).netloc} - {""}
        if origin and urllib.parse.urlparse(origin).netloc not in own:
            return self.jsend(403, {"error": "Nicht erlaubt"})
        if not self.up_unlocked(rec):
            note_fail(ip)
            return self.jsend(403, {"error": up_text("Bitte neu laden", lang)})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        try:
            if len(parts) == 5 and parts[3] == "put":
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                try:
                    at = int((q.get("at") or ["x"])[0])
                except ValueError:
                    return self.jsend(400, {"error": "at fehlt"})
                return self.jsend(200, UPLOADS.put(rec, parts[4], at, self.rfile, length))
            if len(parts) != 4 or parts[3] not in ("start", "done") or not 0 < length <= 4096:
                return self.jsend(404, {"error": "Nicht gefunden"})
            try:
                b = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            except ValueError:
                b = None
            if not isinstance(b, dict):
                return self.jsend(400, {"error": "Fehler"})
            if parts[3] == "start":
                dev, cookie = self.up_dev(rec)
                res = UPLOADS.start(rec, b.get("guest"), b.get("name"), b.get("size"), b.get("run"), b.get("modified"), dev)
                res["kind"] = upmod.kind_of(os.path.splitext(upmod.file_name(b.get("name")))[1].lower())
                return self.jsend(200, res, cookie=cookie)
            guest = upmod.clean_name(b.get("guest"))
            photos, videos, _ = UPLOADS.finish(rec, guest, b.get("run"))
            if photos or videos:
                up_notify(rec, guest, photos, videos)
            return self.jsend(200, {"ok": True})
        except KeyError:
            return self.jsend(404, {"error": up_text("Bitte neu laden", lang)})
        except ValueError as e:
            code = e.args[1] if len(e.args) > 1 and isinstance(e.args[1], int) else 400
            if code == 409 and str(e.args[0]).isdigit():
                return self.jsend(409, {"offset": int(e.args[0])})
            msg = str(e.args[0])
            return self.jsend(code, {"error": up_text(msg, lang) if msg in UP_EN else msg})

    def up_login(self, token, pw):
        ip = self.headers.get("X-Real-IP") or self.client_address[0]
        rec = self.up_rec(token, False)
        if not rec:
            return
        if not rec.get("pwHash") or zipdl.check_pw(rec["pwHash"], pw):
            name, val = up_cookie(rec)
            path = f"/og/up/{token}"
            self.send_response(303)
            self.send_header("Location", path)
            self.send_header("Set-Cookie", f"{name}={val}; Path={path}; Max-Age={UP_COOKIE_SEC}; HttpOnly; SameSite=Lax"
                             + ("; Secure" if SHARE_URL.startswith("https") else ""))
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        note_fail(ip)
        return self.reply(401, up_page(rec, auth_lang(self.headers), False, err=True), csp=UP_CSP)

    replaced = False  # Aufruf über eine Adresse, die «Neuer Link» ersetzt hat

    def ov_parts(self, parts):
        """Adresse der Übersicht in den Code übersetzen, damit alles Weitere nur den Code kennt."""
        self.replaced = False
        if len(parts) >= 2 and parts[0] == "s":
            code, self.replaced = ov_code(parts[1])
            return ["s", code] + parts[2:]
        return parts

    def ov_gate(self, code):
        """Übersicht einer Person (1.0.109): "off" = deaktiviert, abgelaufen oder durch «Neuer Link» ersetzt,
        "lock" = Kontakt gesperrt, "pw" = Passwort nötig, "" = frei."""
        rec = person_rec(code)
        if rec.get("off") or self.replaced or access_state(rec.get("ov") or {}) != "on":
            return "off"
        if code_locked(code):
            return "lock"
        if rec.get("pw"):
            name, val = ov_cookie(code, rec["pw"])
            have = {}
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                have[k] = v
            return "" if hmac.compare_digest(have.get(name, ""), val) else "pw"
        return ""

    def do_POST(self):
        """Passwort der Übersicht /s/<Code>: richtig = Cookie (30 Tage, nur für diesen Pfad) und zurück zur Übersicht."""
        ip = self.headers.get("X-Real-IP") or self.client_address[0]
        if _blocked.get(ip, 0) > time.time():
            return self.blocked()
        try:
            raw = urllib.parse.urlparse(self.path).path.encode("latin-1", "replace").decode("utf-8", "replace")
            parts = self.ov_parts([x for x in urllib.parse.unquote(raw).split("/") if x])
            if self.is_like(parts):
                return self.like_route(parts)
            if len(parts) in (4, 5) and parts[:2] == ["og", "up"]:
                return self.up_post(parts)
            if parts[:1] == ["p"]:
                return self.hp_post(parts[1:], ip)
            if len(parts) == 3 and parts[0] == "s" and parts[2] == "homepage" and code_albums(parts[1]) is not None and not self.ov_gate(parts[1]):
                return self.hp_send(parts[1])
            n = min(int(self.headers.get("Content-Length") or 0), 4096)
            pw = (urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8", "replace")).get("pw") or [""])[0]
            if len(parts) == 3 and parts[:2] == ["og", "zip"]:
                return self.zip_post(parts[2], pw)
            if len(parts) == 3 and parts[:2] == ["og", "up"]:
                return self.up_login(parts[2], pw)
            if len(parts) == 2 and parts[0] == "s" and code_albums(parts[1]) is not None:
                rec = person_rec(parts[1])
                if rec.get("pw") and self.ov_gate(parts[1]) not in ("off", "lock"):
                    if hmac.compare_digest(pw.encode(), rec["pw"].encode()):
                        name, val = ov_cookie(parts[1], rec["pw"])
                        path = "/s/" + urllib.parse.quote(ov_addr(parts[1]))
                        self.send_response(303)
                        self.send_header("Location", path)
                        self.send_header("Set-Cookie", f"{name}={val}; Path={path}; Max-Age={30 * 86400}; HttpOnly; SameSite=Lax"
                                         + ("; Secure" if OVERVIEW_URL.startswith("https") else ""))
                        self.send_header("Content-Length", "0")
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        return
                    note_fail(ip)
                    return self.hint(401, "Passwort", OV_FORM.format(err='<p class="err">Passwort falsch.</p>'), "passwort")  # Entscheid 52
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        note_fail(ip)
        self.reply(404, PAGE.format(title="Nicht gefunden", body="<p>Dieser Link ist nicht (mehr) gültig.</p>"))


# ------------------------------------------------------------------ Anmeldung
COOKIE = "sa_session"
# Marke (S51): Icon B «Stapel + Teilen» im Familienblau, erzeugt mit docs/build_brand_smart.py
FAMILY = family.Register.from_env(VERSION)  # Versionen der Familie (Entscheid 53); family.json bei jeder Anfrage neu gelesen; fehlt sie: kein Umschalter
if not FAMILY_ON:
    FAMILY.own_id = "smart"  # family.py ist Byte für Byte aus Mosaik und nimmt ohne FAMILY_ID «mosaik» an
# Familien-Login Variante B ("nur geben"): Smart setzt family_session nach dem eigenen Login, liest es aber nie
FAMILY_SETTINGS = FAMILY.settings or family.FamilySettings.from_env(log)  # family-settings.json (Entscheid 44)
FAMILY_LOGIN = family.FamilyLogin.from_env()
# Anmeldesperre der Familie (Entscheid 33, docs/family-lockout.md in Mosaik): /family-state/login-fails.json
auth.use_lockout(family.FamilyLockout.from_env(log))
STATIC_JS = ("/i18n.js", "/texts.en.js", "/profile.js", "/hp-umami.js", "/hp-jobs.js", "/contacts-ui.js")  # hp-umami.js: Umami-Baustein (Verwaltung)
# Umami-Board: Skript und Stil inline in board.html, deshalb Hash statt 'unsafe-inline'; Bilder nur vom eigenen Server
BOARD_CSP = ("default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
             "frame-ancestors 'none'; script-src {}")
with open(os.path.join(HERE, "board.html"), encoding="utf-8") as _f:
    BOARD_CSP = BOARD_CSP.format(" ".join(csp_hash(j) for j in re.findall(r"<script>(.*?)</script>", _f.read(), re.S)) or "'none'")
STATIC_CSS = ("/hp-jobs.css",)  # hp-jobs: Baustein Jobs mit Monitor (1.0.179), byte-gleich in allen Marken
CONTAINER_NAME = os.environ.get("CONTAINER_NAME", "").strip() or "immich-smart-albums"  # nur für den Hinweis auf /setup (container_name aus Compose)
LOGIN_NAME = os.environ.get("LOGIN_NAME", "").strip()  # Anzeigename im Profil-Menü («Roger Heckly» → RH), leer = Benutzername
BRAND_FILES = {n: ("image/svg+xml" if n.endswith(".svg") else "image/png") for n in (
    "icon-smart.svg", "icon-smart-light.svg", "icon-smart-dark.svg", "smart-logo-light.svg", "smart-logo-dark.svg",
    "favicon-smart.png", "apple-touch-icon-smart.png", "og-smart.png")}
BRAND_HEAD = ('<link rel="icon" type="image/svg+xml" href="/favicon.svg">'
              '<link rel="icon" type="image/png" sizes="32x32" href="/brand/favicon-smart.png">'
              '<link rel="apple-touch-icon" href="/brand/apple-touch-icon-smart.png">')
# Countdown im gesperrten Knopf (Entscheid 33): «Anmelden (4:59)», danach wieder aktiv
LOGIN_WAIT_JS = ("(function(){var b=document.getElementById('go');var t=+b.dataset.wait||0;if(!t)return;"
                 "var end=Date.now()+t*1000,lab=b.textContent;function f(){var s=Math.ceil((end-Date.now())/1000);"
                 "if(s<=0){b.disabled=false;b.textContent=lab;var e=document.getElementById('err');if(e)e.remove();return}"
                 "b.textContent=lab+' ('+Math.floor(s/60)+':'+('0'+s%60).slice(-2)+')';setTimeout(f,250)}f()})()")
# Safari zeigt die Anmeldeseite bei «Zurück» aus dem bfcache (1.0.103, Entscheid 42): neu laden, dann leitet der Server
# angemeldet mit 303 in die App (ersetzt den Eintrag, kein neuer in der History)
# 1.0.206: Ansicht (#jobs …) über die Anmeldung mitnehmen; der Anker geht beim Formular-POST sonst verloren
LOGIN_BACK_JS = ("addEventListener('pageshow',function(e){if(e.persisted)location.reload()});"
                 "(function(){var n=document.getElementById('next'),h=location.hash.slice(1);if(n&&!n.value&&/^[a-z0-9_-]{1,40}$/.test(h))n.value=h})()")
LOGIN_NEXT_RE = re.compile(r"[a-z0-9_-]{1,40}")


def login_next(v):
    """Nur ein einfacher Anker der eigenen App, nie eine fremde Adresse"""
    v = (v or "").strip()
    return v if LOGIN_NEXT_RE.fullmatch(v) else ""
AUTH_CSP = ("default-src 'none'; script-src " + " ".join("'sha256-" + base64.b64encode(hashlib.sha256(j.encode()).digest()).decode() + "'"
                                                       for j in (LOGIN_WAIT_JS, LOGIN_BACK_JS)) + "; style-src 'unsafe-inline'; img-src 'self' data:; form-action 'self'; frame-ancestors 'none'")
AUTH_PAGE = """<!doctype html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex, nofollow">
<title>{title} – Smart Albums</title>""" + BRAND_HEAD + """<!--OG--><style>
:root{{color-scheme:light;--bg:#f4f4f2;--card:#fff;--fg:#23272b;--muted:#667;--line:#dcdcd8;--acc:#2f6f8f;--on:#fff;--err:#a4262c;--shadow:rgba(0,0,0,.15)}}
@media (prefers-color-scheme:dark){{:root{{color-scheme:dark;--bg:#17191b;--card:#222528;--fg:#e8e8e6;--muted:#a0a4a8;--line:#3a3e42;--acc:#6db3d6;--on:#111;--err:#ff8a8f;--shadow:rgba(0,0,0,.5)}}}}
*{{box-sizing:border-box}}body{{margin:0;font:15px/1.45 system-ui,-apple-system,Segoe UI,sans-serif;background:var(--bg);color:var(--fg)}}
main{{max-width:420px;margin:48px auto;padding:28px 24px;background:var(--card);border:1px solid var(--line);border-radius:14px;box-shadow:0 10px 40px var(--shadow)}}
.logo{{display:flex;justify-content:center;margin-bottom:12px}}.logo img{{width:65px;height:65px;display:block}}
.logo .dark{{display:none}}@media (prefers-color-scheme:dark){{.logo .light{{display:none}}.logo .dark{{display:block}}}}
.kicker{{text-align:center;color:var(--muted);font-size:13px;letter-spacing:.06em;text-transform:uppercase;margin:0 0 2px}}
.tagline{{text-align:center;color:var(--muted);font-size:13px;margin:0 0 18px}}
h1{{font-size:1.3em;margin:0 0 16px;text-align:center;font-weight:600}}label{{display:block;margin:12px 0 4px;font-weight:600}}
input{{width:100%;padding:9px 10px;font:inherit;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:inherit}}
input:focus{{outline:none;border-color:var(--acc);box-shadow:0 0 0 3px color-mix(in srgb,var(--acc) 20%,transparent)}}
button{{margin-top:18px;width:100%;padding:10px;font:inherit;font-weight:600;border:0;border-radius:8px;background:var(--acc);color:var(--on);cursor:pointer}}
.err{{color:var(--err);margin:0 0 8px;padding:9px 12px;border-radius:8px;background:color-mix(in srgb,var(--err) 10%,transparent);border:1px solid color-mix(in srgb,var(--err) 30%,transparent)}}
button:disabled{{opacity:.55;cursor:not-allowed}}.muted{{color:var(--muted);font-size:13px}}.qr{{text-align:center;margin:12px 0}}
.qr svg{{max-width:100%;height:auto;border-radius:6px}}code{{word-break:break-all}}
@media (max-width:460px){{main{{margin:0;border:0;border-radius:0;box-shadow:none}}}}
</style></head><body><main><div class="logo" aria-hidden="true"><img class="light" src="/brand/smart-logo-light.svg" alt=""><img class="dark" src="/brand/smart-logo-dark.svg" alt=""></div><p class="kicker">Smart Albums</p><p class="tagline">Share your moments</p>
<h1>{title}</h1>{body}</main></body></html>"""


LOGIN_BLOCKED = "Zu viele Anmeldeversuche. Bitte in 5 Minuten wieder versuchen."
SETUP_BLOCKED = "Zu viele Versuche, bitte später nochmals."
LOGIN_WRONG = "Benutzer, Passwort oder Code falsch."

# Anmelde- und Einrichtungsseite auf Englisch: Sprache aus dem Cookie "lang" (Wahl im Profil-Menü, i18n.js),
# sonst aus Accept-Language; ohne beides deutsch. Ersetzt wird im fertigen HTML, längster Text zuerst.
AUTH_EN = {
    LOGIN_BLOCKED: "Too many sign-in attempts. Please try again in 5 minutes.",
    SETUP_BLOCKED: "Too many attempts, please try again later.",
    LOGIN_WRONG: "User, password or code is wrong.",
    "Die Anmeldung ist schon eingerichtet.": "Sign-in is already set up.",
    "Einrichtungscode falsch (steht im Log des Containers).": "Setup code is wrong (see the container log).",
    "Benutzername fehlt.": "User name is missing.",
    "Passwort: mindestens 10 Zeichen.": "Password: at least 10 characters.",
    "Die Passwörter stimmen nicht überein.": "The passwords do not match.",
    "Ungültiges Geheimnis, Seite neu laden.": "Invalid secret, reload the page.",
    "Code aus der App stimmt nicht (Uhrzeit des Handys prüfen).": "The code from the app is wrong (check the phone's clock).",
    "Einmalig: Benutzer und Passwort festlegen und die Authenticator-App verbinden. Der Einrichtungscode\n"
    "steht nur im Log des Containers:":
        "One time only: choose user and password and connect the authenticator app. The setup code\n"
        "is only in the container log:",
    "Der Code wechselt bei jedem Neustart. Die Authenticator-App (TOTP) ist Pflicht.":
        "The code changes on every restart. The authenticator app (TOTP) is required.",
    "QR-Code scannen (z. B. Google oder Microsoft Authenticator, 1Password) oder von Hand eingeben:":
        "Scan the QR code (e.g. Google or Microsoft Authenticator, 1Password) or enter it by hand:",
    "(zeitbasiert, 6 Stellen, 30 s)": "(time-based, 6 digits, 30 s)",
    "Code aus der Authenticator-App": "Code from the authenticator app",
    "Passwort (mind. 10 Zeichen)": "Password (min. 10 characters)",
    "Passwort wiederholen": "Repeat password",
    "Anmeldung einrichten": "Set up sign-in",
    "Einrichtungscode": "Setup code",
    "Authenticator-App": "Authenticator app",
    "Code aus der App": "Code from the app",
    ">Einrichten<": ">Set up<",
    ">Anmelden<": ">Sign in<",
    "<title>Anmelden ": "<title>Sign in ",
    ">Passwort<": ">Password<",
    ">Benutzer<": ">User<",
    '<html lang="de">': '<html lang="en">',
}
AUTH_EN_ORDER = sorted(AUTH_EN, key=len, reverse=True)


def auth_lang(headers):
    for part in (headers.get("Cookie") or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == "lang" and v in ("de", "en"):
            return v
    first = (headers.get("Accept-Language") or "").split(",")[0].strip().lower()
    return "en" if first and not first.startswith("de") else "de"


def auth_en(page):
    for de in AUTH_EN_ORDER:
        page = page.replace(de, AUTH_EN[de])
    return page


def login_page(err="", wait=0, nxt=""):
    """wait: Sekunden gesperrt (Entscheid 33), dann Knopf aus mit Countdown"""
    e = f'<p class="err" id="err" role="alert">{html.escape(err)}</p>' if err else ""
    btn = (f'<button id="go" disabled data-wait="{int(wait)}">Anmelden</button><script>{LOGIN_WAIT_JS}</script>' if wait
           else '<button id="go">Anmelden</button>')
    return AUTH_PAGE.format(title="Anmelden", body=f"""{e}<form method="post" action="/login"><input type="hidden" id="next" name="next" value="{html.escape(login_next(nxt))}">
<label for="u">Benutzer</label><input id="u" name="user" autocomplete="username" required autofocus>
<label for="p">Passwort</label><input id="p" name="pw" type="password" autocomplete="current-password" required>
<label for="c">Code aus der Authenticator-App</label><input id="c" name="code" inputmode="numeric" maxlength="7"
 autocomplete="one-time-code" required>{btn}</form><script>{LOGIN_BACK_JS}</script>""")


def setup_page(err="", form=None):
    form = form or {}
    secret = form.get("secret") or auth.new_secret()
    uri = auth.otp_uri(secret, "Verwaltung")
    e = f'<p class="err">{html.escape(err)}</p>' if err else ""
    v = lambda k: html.escape(form.get(k, ""), quote=True)  # noqa: E731
    return AUTH_PAGE.format(title="Anmeldung einrichten", body=f"""{e}
<p class="muted">Einmalig: Benutzer und Passwort festlegen und die Authenticator-App verbinden. Der Einrichtungscode
steht nur im Log des Containers: <code>docker logs {html.escape(CONTAINER_NAME)} 2&gt;&amp;1 | grep Einrichtungscode</code>
Der Code wechselt bei jedem Neustart. Die Authenticator-App (TOTP) ist Pflicht.</p>
<form method="post" action="/setup"><input type="hidden" name="secret" value="{html.escape(secret, quote=True)}">
<label for="s">Einrichtungscode</label><input id="s" name="setup" value="{v('setup')}" autocomplete="off" required>
<label for="u">Benutzer</label><input id="u" name="user" value="{v('user')}" autocomplete="username" required>
<label for="p">Passwort (mind. 10 Zeichen)</label><input id="p" name="pw" type="password" autocomplete="new-password" minlength="10" required>
<label for="p2">Passwort wiederholen</label><input id="p2" name="pw2" type="password" autocomplete="new-password" minlength="10" required>
<label>Authenticator-App</label><div class="qr">{auth.qr_svg(uri)}</div>
<p class="muted">QR-Code scannen (z. B. Google oder Microsoft Authenticator, 1Password) oder von Hand eingeben:
<code>{html.escape(" ".join(secret[i:i + 4] for i in range(0, len(secret), 4)))}</code> (zeitbasiert, 6 Stellen, 30 s).</p>
<label for="c">Code aus der App</label><input id="c" name="code" inputmode="numeric" maxlength="7" autocomplete="one-time-code" required>
<button>Einrichten</button></form>""")


# ------------------------------------------------------------------ HTTP
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def send(self, code, body, ctype="application/json", cache="no-store", headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def form(self):
        n = min(int(self.headers.get("Content-Length") or 0), 10000)
        return {k: v[0] for k, v in urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8", "replace")).items()}

    def app_card(self):
        """Link-Vorschau der Verwaltung (S51): og-smart.png mit voller Adresse aus dem Host der Anfrage"""
        scheme = "https" if self.headers.get("X-Forwarded-Proto") == "https" else "http"
        base = html.escape(f"{scheme}://{self.headers.get('Host', '')}", quote=True)
        return ('<meta property="og:type" content="website"><meta property="og:site_name" content="Smart Albums">'
                '<meta property="og:title" content="Smart Albums"><meta property="og:description" content="Share your moments">'
                f'<meta property="og:image" content="{base}/brand/og-smart.png"><meta property="og:image:type" content="image/png">'
                '<meta property="og:image:width" content="1200"><meta property="og:image:height" content="630">'
                '<meta name="twitter:card" content="summary_large_image">')

    def page(self, code, body="", location=None, cookie=None, family_value=None, retry_after=0):
        if body and auth_lang(self.headers) == "en":
            body = auth_en(body)
        data = body.replace("<!--OG-->", self.app_card(), 1).encode()
        self.send_response(code)
        if retry_after:
            self.send_header("Retry-After", str(int(retry_after)))
        if location:
            self.send_header("Location", location)
        if cookie is not None:
            # Secure nur über HTTPS (NPM); direkt über http://<Server>:<Port> würde der Browser es sonst verwerfen
            sec = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
            age = int(auth.SESSION_HOURS * 3600) if cookie else 0
            self.send_header("Set-Cookie", f"{COOKIE}={cookie}; Path=/; Max-Age={age}; HttpOnly; SameSite=Strict{sec}")
            if family_value is not None and FAMILY_LOGIN.enabled:  # gleiche Laufzeit wie die eigene Session; "" löscht
                https = self.headers.get("X-Forwarded-Proto") == "https"
                self.send_header("Set-Cookie", FAMILY_LOGIN.header(family_value, self.headers.get("Host", ""), https, age))
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", AUTH_CSP)
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)

    def session(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE:
                return v
        return ""

    def gate(self, method, path):
        """Anmeldung, Einrichtung, Abmelden. True = Anfrage erledigt (oder abgewiesen), sonst weiter zur Verwaltung."""
        # Sperre pro Absender (family.client_ip): X-Real-IP/X-Forwarded-For nur von NPM (TRUSTED_PROXIES), sonst die Verbindung
        ip = who = auth.client_ip(self.client_address[0], self.headers)
        if path in ("/healthz", "/health"):  # /health wie bei den anderen Marken
            return False
        if not AUTH.configured():
            auth.setup_code(log)
            if path == "/setup" and method == "POST":
                f = self.form()
                if auth.blocked(ip):
                    self.page(429, setup_page(SETUP_BLOCKED, f), retry_after=auth.blocked_for(ip))
                    return True
                err = auth.setup(AUTH, log, f)
                if err:
                    if err.startswith("Einrichtungscode"):
                        auth.note_fail(ip, log)
                    self.page(400, setup_page(err, f))
                else:
                    self.page(303, location="/login")
                return True
            if path == "/setup" and method == "GET":
                self.page(200, setup_page())
            elif path.startswith("/api/"):
                self.send(401, {"error": "Anmeldung nicht eingerichtet", "login": "/setup"})
            else:
                self.page(303, location="/setup")
            return True
        if path == "/login" and method == "GET":
            if auth.valid(self.session()):  # schon angemeldet (z.B. «Zurück» im Browser): direkt in die App (1.0.103)
                self.page(303, location="/")
                return True
            wait = auth.blocked_for(ip)  # gesperrt: Karte gleich mit Meldung und Countdown (Entscheid 33)
            self.page(429 if wait else 200, login_page(LOGIN_BLOCKED if wait else "", wait), retry_after=wait)
            return True
        if path == "/login" and method == "POST":
            f = self.form()
            wait = auth.blocked_for(ip)
            if not wait:
                token = auth.login(AUTH, log, ip, f.get("user", ""), f.get("pw", ""), f.get("code", ""), who=who)
                if token:
                    set_actor(LOGIN_NAME or AUTH.load()["user"])
                    protocol("Angemeldet")
                    fam = FAMILY_LOGIN.make_value(AUTH.load()["user"], auth.SESSION_HOURS / 24) if FAMILY_LOGIN.enabled else None
                    nxt = login_next(f.get("next", ""))
                    self.page(303, location="/#" + nxt if nxt else "/", cookie=token, family_value=fam)
                    return True
                wait = auth.blocked_for(ip)  # der 5. Fehlversuch sperrt sofort
            if wait:  # gleiche Meldung, ob der Benutzer existiert oder nicht
                self.page(429, login_page(LOGIN_BLOCKED, wait, f.get("next", "")), retry_after=wait)
            else:
                self.page(401, login_page(LOGIN_WRONG, nxt=f.get("next", "")))
            return True
        if path == "/logout" and method == "POST":
            if auth.valid(self.session()):
                set_actor(LOGIN_NAME or (AUTH.load() or {}).get("user", ""))
                protocol("Abgemeldet")
            auth.logout(self.session())
            self.page(303, location="/login", cookie="", family_value="")  # abgemeldet bei der ganzen Familie
            return True
        if path == "/setup":
            self.page(303, location="/login")
            return True
        if auth.valid(self.session()):
            set_actor(LOGIN_NAME or (AUTH.load() or {}).get("user", ""))
            return False
        if path.startswith("/api/"):
            self.send(401, {"error": "nicht angemeldet", "login": "/login"})
        else:
            self.page(303, location="/login")
        return True

    def handle_any(self, method):
        with slowlog.watch("Seite", method, self.path, slowlog.PAGE_SECS, log):
            return self.handle_request(method)

    def handle_request(self, method):
        path = urllib.parse.urlparse(self.path).path
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        parts = [x for x in path.split("/") if x]
        set_actor("")  # Keep-Alive: der Thread kann schon eine andere Anfrage bedient haben
        try:
            if path.startswith("/api/connect/"):  # Eigener Schlüssel statt Anmeldung
                return self.connect(method, path)
            if path == "/api/internal/person-groups":  # andere Marken: nur lesen, Bearer SMART_HUB_API_KEY statt Anmeldung
                return self.internal_pgroups(method)
            if path == "/api/internal/smart-albums":
                return self.internal_smart_albums(method, q)
            if path == "/api/internal/jobs" or path.startswith("/api/internal/jobs/"):  # Jobs-Hub (api 1), Bearer SMART_HUB_API_KEY
                return self.internal_jobs(method, path, q)
            if parts[:3] in (["api", "kiosk", "redeem"], ["api", "kiosk", "cases"]):  # Kiosk holt eigene Fotos ab, eigener Schlüssel
                return self.kiosk_photos(method, parts[2:])
            if parts[:3] == ["api", "internal", "cases"]:  # dasselbe für Fold-Image nach der Freigabe, Bearer SMART_HUB_API_KEY
                return self.own_case(method, parts[3:], None) if self.internal_key() else None
            if parts[:3] == ["api", "internal", "contact-page"] and len(parts) == 4:  # ganzer Link zur Homepage für eine Marke
                return self.internal_contact_page(method, parts[3])
            if parts[:3] in (["api", "internal", "contacts"], ["api", "internal", "requests"]):  # Drehscheibe Kontakte, Schlüssel pro Marke
                return self.internal_contacts(method, path, q)
            if parts[:1] == ["board"] and len(parts) <= 3:  # Umami-Board (Prototyp): ohne Anmeldung, nur mit BOARD_KEY, sonst 404
                return self.board(method, parts, q)
            if parts[:2] == ["monitor", "view"] and len(parts) in (3, 4):  # Job Monitor: Nur-Lese-Ansicht (Token, nur LAN)
                return self.monitor_view(method, parts)
            if method == "GET" and path in ("/smart-icon.png", "/favicon.ico"):  # Auch die Anmeldeseite braucht das Symbol
                with open(os.path.join(HERE, "smart-icon.png"), "rb") as f:
                    return self.send(200, f.read(), "image/png", "public, max-age=86400")
            if method == "GET" and (path == "/favicon.svg" or path.startswith("/brand/")):  # Marke (S51), ohne Anmeldung
                name = "icon-smart.svg" if path == "/favicon.svg" else path[7:]
                if name not in BRAND_FILES:
                    return self.send(404, {"error": "nicht gefunden"})
                with open(os.path.join(HERE, "brand", name), "rb") as f:
                    return self.send(200, f.read(), BRAND_FILES[name], "public, max-age=86400")
            if self.gate(method, path):
                return
            if method == "GET" and path in STATIC_JS:  # Sprache und Profil-Menü der Verwaltung
                with open(os.path.join(HERE, path[1:]), "rb") as f:
                    return self.send(200, f.read(), "text/javascript; charset=utf-8", "no-cache")
            if method == "GET" and path in STATIC_CSS:
                with open(os.path.join(HERE, path[1:]), "rb") as f:
                    return self.send(200, f.read(), "text/css; charset=utf-8", "no-cache")
            if method == "GET" and path == "/api/auth/session":  # Profil-Kreis (profile.js): Initialen und «Angemeldet als …»
                return self.send(200, {"enabled": True, "user": (AUTH.load() or {}).get("user", ""), "name": LOGIN_NAME})
            if method == "GET" and path in ("/", "/index.html"):
                with open(os.path.join(HERE, "index.html"), "rb") as f:
                    page = f.read().replace(b"{{PUBLIC_URL}}", html.escape(PUBLIC_URL).encode()).replace(
                        b"{{VERSION}}", html.escape(VERSION).encode()).replace(b"{{UMAMI}}", umami_tags(UMAMI_ADMIN, "/app/").encode()).replace(
                        b"{{EVENTS_ADMIN_URL}}", html.escape(EVENTS_ADMIN_URL).encode()).replace(
                        b"{{FEATURES}}", html.escape(json.dumps(features())).encode())
                return self.send(200, page, "text/html; charset=utf-8")
            if method == "GET" and path in ("/healthz", "/health"):  # version: «Andere Dienste» der Familie (Entscheid 53)
                return self.send(200, {"ok": True, "version": VERSION})
            if method == "GET" and path == "/api/family":  # Familien-Umschalter (Entscheid 21): aktive Dienste aus family.json
                return self.send(200, family_view())
            if method == "GET" and path == "/api/people":
                return self.send(200, people_shown())
            if method == "GET" and path == "/api/people/counts":  # Anzahl Fotos für die Auswahl-Tabelle (Personen-Gruppen)
                return self.send(200, counts_shown())
            if method == "GET" and path == "/api/person-groups":
                return self.send(200, pgroups_admin())
            if method == "POST" and path == "/api/person-groups":
                return self.send(200, pgroup_create(self.body()))
            if method == "PUT" and len(parts) == 3 and parts[:2] == ["api", "person-groups"]:
                return self.send(200, pgroup_update(parts[2], self.body()))
            if method == "DELETE" and len(parts) == 3 and parts[:2] == ["api", "person-groups"]:
                return self.send(200, pgroup_delete(parts[2]))
            if method == "GET" and len(parts) == 4 and parts[:2] == ["api", "people"] and parts[3] == "thumb":
                data, ctype = api("GET", f"/people/{check_id(parts[2])}/thumbnail", raw=True)
                return self.send(200, data, ctype, cache="private, max-age=3600")
            if method == "GET" and len(parts) == 4 and parts[:2] == ["api", "assets"] and parts[3] == "thumb":
                size = "preview" if q.get("size") == ["preview"] else "thumbnail"  # Titelbild im Album-Panel (1.0.110)
                try:
                    data, ctype = api("GET", f"/assets/{check_id(parts[2])}/thumbnail?size={size}", raw=True)
                except ImmichError as e:  # Immich hat kein Vorschaubild («Asset media not found»): 404 statt 502 (1.0.148)
                    if is_not_found(e):
                        return self.send(404, {"error": "Kein Vorschaubild"})
                    raise
                return self.send(200, data, ctype, cache="private, max-age=604800")
            if method == "GET" and path == "/api/links":
                return self.send(200, list_links())
            if method == "GET" and path == "/api/stats":  # Statistik (Entscheid 92)
                return self.send(200, stats_data())
            if method == "GET" and path == "/api/protocol/all":  # Protokoll aller Marken und Kioske (1.0.172)
                return self.send(200, protocol_all())
            if method == "GET" and path == "/api/protocol":
                return self.send(200, {"entries": load_protocol(), "keep": PROTOCOL_KEEP})
            if method == "GET" and path == "/api/protocol.csv":
                return self.send(200, protocol_csv((q.get("who") or [""])[0], (q.get("q") or [""])[0]), "text/csv; charset=utf-8", headers={
                    "Content-Disposition": f'attachment; filename="smart-albums-protokoll-{date.today()}.csv"'})
            if method == "POST" and path == "/api/links":
                return self.send(200, create_links(self.body()))
            if method == "POST" and path == "/api/links/resolve":
                return self.send(200, resolve_target(self.body().get("q")))
            if method == "POST" and path == "/api/links/objects":  # einzelne Dateien aus eingefügten Adressen
                return self.send(200, object_info(self.body().get("q")))
            if method == "POST" and path == "/api/links/objects/search":
                b = self.body()
                return self.send(200, search_objects(b.get("q"), b.get("kind") or ""))
            if method == "POST" and path == "/api/links/cleanup":
                return self.send(200, cleanup_links())
            if method == "POST" and path == "/api/links/bulk":  # Mehrfachaktion (1.0.110)
                b = self.body()
                return self.send(200, links_bulk(b.get("ids"), b.get("action"), b))
            if len(parts) == 4 and parts[:2] == ["api", "links"]:
                if method == "POST" and parts[3] == "expiry":
                    b = self.body()
                    if "until" in b:  # «Gültig» als Dauer/Datum ab heute (1.0.110)
                        return self.send(200, set_until(check_link_action(parts[2], "expiry"), b.get("until")))
                    return self.send(200, set_expiry(check_link_action(parts[2], "expiry"), b.get("days")))
                if method == "POST" and parts[3] == "settings":  # Download, Metadaten, Passwort (1.0.110)
                    return self.send(200, link_settings(check_link_action(parts[2], "settings"), self.body()))
                if method == "POST" and parts[3] == "off":
                    return self.send(200, link_off(check_link_action(parts[2], "off")))
                if method == "POST" and parts[3] == "on":
                    return self.send(200, link_on(check_link_action(parts[2], "off"), self.body().get("days", 30)))
                if method == "POST" and parts[3] == "validfrom":  # «Gültig ab» ändern (Entscheid 39)
                    return self.send(200, set_valid_from(check_link_action(parts[2], "validfrom"), self.body().get("validFrom")))
                if method == "POST" and parts[3] == "revoke":  # Link einer anderen Marke
                    return self.send(200, revoke_foreign(check_link_action(parts[2], "revoke")))
                if method == "POST" and parts[3] == "assign":
                    b = self.body()
                    return self.send(200, assign_any(check_link_action(parts[2], "assign"), b.get("code"), b.get("ref") or ""))
                if method == "GET" and parts[3] == "days":  # Aufrufe pro Tag, ?from=JJJJ-MM-TT&to=JJJJ-MM-TT
                    return self.send(200, link_days(parts[2], (q.get("from") or [""])[0], (q.get("to") or [""])[0]))
                if method == "GET" and parts[3] == "qr":  # jeder Link aller Marken (Entscheid 80)
                    lid = check_link_action(parts[2], "qr")
                    if ":" in lid:
                        url = _http_url((foreign_share(lid) or {}).get("url"))
                        if not url:
                            raise ValueError("Link nicht gefunden")
                    else:
                        url = link_ref(find_link(lid))["url"]
                    return self.send(200, auth.qr_svg(url).encode(), "image/svg+xml")
            if method == "DELETE" and len(parts) == 3 and parts[:2] == ["api", "links"]:
                delete_link(check_link_action(parts[2], "delete"))
                return self.send(200, {"ok": True})
            if method == "GET" and path == "/api/share":
                return self.send(200, share_state())
            if method == "POST" and path == "/api/share":
                b = self.body()
                r = share_album(b.get("code"), b.get("albumId"), bool(b.get("allowDownload")))
                kick_previews()
                return self.send(200, r)
            if method == "POST" and path == "/api/share/download":
                b = self.body()
                ids = b.get("ids")
                if ids is not None and not (isinstance(ids, list) and all(isinstance(i, str) for i in ids)):
                    raise ValueError("ids: Liste von Link-IDs oder weglassen")
                if ids is None:
                    return self.send(200, start_download_all(bool(b.get("on"))))
                return self.send(200, set_download(bool(b.get("on")), set(ids)))
            if method == "POST" and path == "/api/share/bulk":
                b = self.body()
                return self.send(200, share_bulk(b.get("albums"), b.get("action"), b))
            if method == "GET" and path == "/api/share/bulk":  # Fortschritt «Für Kontakte freigeben» (1.0.144)
                return self.send(200, dict(_sh_job, errors=list(_sh_job["errors"])))
            if path.startswith("/api/tag-rules") or path == "/api/assets/retag":
                if not SMART_TAGS_ON:
                    return self.send(404, {"error": "Smart-Tags sind ausgeschaltet"})
                if path == "/api/assets/retag" and method == "POST":
                    return self.send(200, asset_retag(self.body()))
                if method == "GET" and path == "/api/tag-rules":
                    return self.send(200, tag_rules_state())
                if method == "POST" and path == "/api/tag-rules":
                    return self.send(200, create_tag_rule(self.body()))
                if method == "POST" and path == "/api/tag-rules/preview":
                    return self.send(200, tag_rule_preview(self.body()))
                if len(parts) == 3 and method == "PUT":
                    return self.send(200, edit_tag_rule(parts[2], self.body()))
                if len(parts) == 3 and method == "DELETE":
                    return self.send(200, delete_tag_rule(parts[2]))
                if len(parts) == 4 and method == "POST" and parts[3] == "run":
                    get_tag_rule(parts[2])
                    start_tag_rule(parts[2], quiet=False)
                    return self.send(202, {"ok": True})
                if len(parts) == 4 and method == "GET" and parts[3] == "blocked":
                    return self.send(200, tag_rule_blocked(parts[2], q.get("cursor", [""])[0] or None))
                if len(parts) == 4 and method == "POST" and parts[3] == "unblock":
                    ids = self.body().get("ids")
                    return self.send(200, tag_rule_unblock(parts[2], ids if isinstance(ids, list) else None))
                if len(parts) == 4 and method == "POST" and parts[3] == "block":
                    return self.send(200, tag_rule_block(parts[2], self.body().get("ids")))
                return self.send(404, {"error": "nicht gefunden"})
            if path == "/api/tags" or path.startswith("/api/tags/"):
                if not TAGS_ON:
                    return self.send(404, {"error": "Tags sind ausgeschaltet"})
                if method == "GET" and path == "/api/tags":
                    return self.send(200, tags_state(bool(q.get("fresh"))))
                if method == "POST" and path == "/api/tags":
                    return self.send(200, tag_create(self.body()))
                if method == "GET" and path == "/api/tags/job":
                    return self.send(200, tag_job())
                if len(parts) == 4 and parts[3] == "photos" and method == "GET":
                    return self.send(200, tag_photos(parts[2], q.get("cursor", [""])[0] or None))
                if len(parts) == 3 and method == "PUT":
                    return self.send(200, tag_update(parts[2], self.body()))
                if len(parts) == 3 and method == "DELETE":
                    return self.send(200, tag_delete(parts[2]))
                if len(parts) == 4 and parts[3] == "apply" and method == "POST":
                    return self.send(200, tag_apply(parts[2], self.body()))
                return self.send(404, {"error": "nicht gefunden"})
            if method == "GET" and path == "/api/sources":
                if not SOURCES_ON:
                    return self.send(404, {"error": "Quellen sind ausgeschaltet"})
                return self.send(200, sources_state())
            if method == "GET" and path == "/api/share/download":
                return self.send(200, dict(_dl_job, errors=list(_dl_job["errors"])))
            if method == "GET" and path == "/api/share/preview":
                return self.send(200, preview_status())
            if method == "POST" and path == "/api/share/preview":
                b = self.body()
                return self.send(200, new_preview(str(b["id"])) if b.get("id") else start_previews(bool(b.get("all"))))
            if method == "GET" and len(parts) == 4 and parts[:3] == ["api", "share", "preview"]:
                img = PREVIEW.get(parts[3])
                return self.send(200, img[0], img[1]) if img else self.send(404, {"error": "Kein Vorschaubild"})
            if method == "GET" and len(parts) == 4 and parts[:3] == ["api", "share", "album"]:
                return self.send(200, album_shares(parts[3]))
            if method == "POST" and path == "/api/share/link":
                b = self.body()
                r = new_link(b.get("albumId"), b.get("code") or "", bool(b.get("allowDownload")))
                kick_previews()
                return self.send(200, r)
            if method == "POST" and path == "/api/share/links":
                b = self.body()
                return self.send(200, new_links(b.get("albumId"), b.get("codes") or [], bool(b.get("withoutPerson")),
                                                {k: b.get(k) for k in ("allowDownload", "showMetadata", "expiresAt", "password")
                                                 if k in b}, b.get("refs") or []))
            if method == "POST" and path == "/api/share/assign":
                b = self.body()
                return self.send(200, assign_link(b.get("id") or "", b.get("code") or ""))
            if method == "GET" and path == "/api/gallery":
                return self.send(200, gallery_state())
            if method == "POST" and path == "/api/gallery":
                GALLERY.save(self.body())
                act("Galerie-Einstellungen gespeichert")
                GALLERY.start_sync()
                return self.send(200, gallery_state())
            if method == "POST" and path == "/api/gallery/name":
                b = self.body()
                GALLERY.set_name(b.get("folder"), b.get("name"), bool(b.get("hideDesc")))
                act(f"Galerie: Name für '{b.get('folder')}' gesetzt: '{b.get('name') or ''}'")
                return self.send(200, gallery_state())
            if method == "GET" and path == "/api/gallery/icon":
                ic = GALLERY.icon()
                return self.send(200, ic[1], ic[0], "private, max-age=3600") if ic else self.send(404, {"error": "kein Symbol"})
            if method == "POST" and path == "/api/gallery/icon":
                # {data: Base64 des Bildes, leer = entfernen}
                ic = GALLERY.set_icon(base64.b64decode(self.body().get("data") or "", validate=True))
                return self.send(200, {"icon": ic[2] if ic else ""})
            if method == "POST" and path == "/api/gallery/sync":
                GALLERY.start_sync()
                return self.send(202, {"ok": True})
            if method == "POST" and path == "/api/store/sync":
                return self.send(200, store_sync(self.body()))
            if method == "GET" and path == "/api/store":
                k = q.get("job", ["collect"])[0]
                return self.send(200, store_state(k if k in STORE_JOBS else "collect"))
            if method == "GET" and path == "/api/jobs":
                return self.send(200, jobs_state())
            if method == "GET" and path == "/api/jobs/runs":
                if (q.get("day") or q.get("since")):  # Job Monitor: ein Tag oder seit
                    return self.send(200, JOBS.history(**JOBS.runs_query(q)))
                return self.send(200, JOBS.history(q.get("job", [""])[0], min(300, int(q.get("n", ["100"])[0] or 100))))
            if method == "GET" and path == "/api/jobs/days":
                return self.send(200, JOBS.days(**JOBS.days_query(q)))
            if method == "POST" and len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[2] in JOBS.jobs and parts[3] in ("pause", "at"):
                b = self.body()
                if parts[3] == "pause":  # Protokoll schreibt jobs.py (audit) mit dem angemeldeten Benutzer
                    JOBS.set_paused(parts[2], b.get("paused"), actor())
                else:
                    JOBS.set_at(parts[2], b.get("at"), actor())
                return self.send(200, jobs_state())
            if parts[:2] == ["api", "monitor"]:
                return self.monitor_api(method, parts)
            if method == "POST" and path == "/api/jobs/ntfy":
                url = (self.body().get("url") or "").strip()
                JOBS.set_ntfy(url)
                act("Jobs: Meldungen an ntfy " + ("eingerichtet" if url else "ausgeschaltet"))
                return self.send(200, jobs_state())
            if method == "POST" and path == "/api/jobs/ntfy/test":
                r = JOBS.notify("Smart Albums: Testmeldung", "So kommen Meldungen der Jobs an. Welche Jobs bei Erfolg "
                                "oder bei Fehler melden, steht in den Einstellungen.", prio=3, tags=["bell"], wait=True)
                act("Jobs: Testmeldung an ntfy " + ("gesendet" if r.get("ok") else "fehlgeschlagen"))
                return self.send(200, r)
            if method == "POST" and len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[2] in JOBS.jobs and parts[3] in ("every", "run", "notify"):
                name = JOBS.jobs[parts[2]]["name"]
                if parts[3] == "notify":
                    b = self.body()
                    c = JOBS.set_notify(parts[2], b.get("ok"), b.get("err"))
                    act(f"Jobs: Meldungen «{name}»: bei Fehler {'ja' if c['err'] else 'nein'}, bei Erfolg {'ja' if c['ok'] else 'nein'}")
                elif parts[3] == "every":
                    m = self.body().get("minutes")
                    JOBS.set_every(parts[2], m)
                    m = JOBS.every(parts[2])  # null = auf Takt umschalten mit dem letzten Wert
                    act(f"Jobs: Takt «{name}» auf {jobmod._every(m) if m else 'aus'} gesetzt")
                elif parts[2] == "creator":
                    if JOBS.paused("creator"):
                        raise jobmod.JobPaused("Dieser Job ist pausiert. Zuerst «Fortsetzen» wählen.")
                    trigger_run("albums")
                else:
                    JOBS.run_now(parts[2])  # wirft JobPaused (409), bevor etwas markiert wird
                    if parts[2] == "sync":
                        running.update(sync_ids())
                    act(f"Jobs: «{name}» von Hand gestartet")
                return self.send(200, jobs_state())
            if parts[:2] == ["api", "hub"]:
                return self.hub_api(method, parts, q)
            if parts[:2] == ["api", "own-photos"]:  # Schalter «Gäste dürfen daraus etwas machen» pro Album
                if method == "GET" and len(parts) == 2:
                    return self.send(200, {"off": sorted(OWN_PHOTOS.off())})
                if method == "PUT" and len(parts) == 3:
                    on = self.body().get("on")
                    if not isinstance(on, bool):
                        raise ValueError("on: ja oder nein")
                    OWN_PHOTOS.switch(check_id(parts[2]), on)
                    act("Album: Gäste dürfen daraus " + ("etwas" if on else "nichts mehr") + " machen")
                    return self.send(200, {"ok": True, "on": on})
                return self.send(405, {"error": "nur GET oder PUT"}, headers={"Allow": "GET, PUT"})
            if parts[:2] == ["api", "kiosks"]:
                return self.kiosks_api(method, parts)
            if parts[:2] == ["api", "contacts"]:
                return self.contacts_api(method, path, q)
            if parts[:2] == ["api", "contact-smart"]:
                return self.contact_smart_api(method, parts[2:])
            if parts[:2] == ["api", "contact-groups"]:
                return self.contact_groups_api(method, parts[2:])
            if parts[:2] == ["api", "contact-import"] and len(parts) == 2:
                return self.contact_import_api(method, q)
            if method == "GET" and path == "/api/settings":
                return self.send(200, settings_state())
            if method == "POST" and path == "/api/settings":
                b = self.body()
                if "openMode" in b:
                    set_open_mode(b["openMode"])
                    return self.send(200, settings_state())
                if "eventsUrl" in b:
                    set_events_url(b["eventsUrl"])
                if "applyUrl" in b:
                    set_apply_url(b["applyUrl"])
                    return self.send(200, settings_state())
                if "pageFooter" in b:
                    set_page_footer(b["pageFooter"])
                    return self.send(200, settings_state())
                if PREVIEW.set_background(b.get("previewBg")):
                    act("Einstellungen: Hintergrund der Linkvorschau geändert")
                    kick_previews()
                return self.send(200, settings_state())
            if method == "POST" and path == "/api/mail/test":  # Einstellungen › E-Mail (1.0.124)
                to = (self.body().get("to") or "").strip()
                try:
                    mailer.test_mail(to)
                except mailer.MailError as e:
                    act(f"Einstellungen: Test-Mail an {to} fehlgeschlagen: {e}")
                    return self.send(200, {"ok": False, "error": str(e)})
                act(f"Einstellungen: Test-Mail an {to} gesendet")
                return self.send(200, {"ok": True})
            if method == "GET" and path == "/go/board":  # feste Adresse (Tools-Seite): weiter aufs Board mit aktuellem Schlüssel
                if not boardmod.KEY:
                    return self.send(404, {"error": "nicht gefunden"})
                keep = {n: q[n][0] for n in ("zeit", "verlauf", "marke", "theme") if (q.get(n) or [""])[0]}
                loc = "/board?" + urllib.parse.urlencode({"k": boardmod.KEY, **keep})
                return self.send(303, b"", "text/plain; charset=utf-8",
                                 headers={"Location": loc, "Referrer-Policy": "no-referrer"})
            if method == "GET" and path == "/api/board":  # Administration › Board: Link mit Schlüssel nur für Angemeldete
                return self.send(200, {"on": bool(boardmod.KEY), "ready": boardmod.configured(), "key": boardmod.KEY,
                                       "check": boardmod.check(self.client_address[0], self.headers)})
            if method == "GET" and path == "/api/about":
                try:  # «Über» zeigt Immich mit Version (1.0.104, Entscheid 43)
                    v = api("GET", "/server/version")
                    im = {"ok": True, "version": f"{v['major']}.{v['minor']}.{v['patch']}"}
                except Exception as e:
                    im = {"ok": False, "error": str(e)[:200]}
                # Fehlende Key-Rechte für die Box «Administration» (O11): nur was eine eingeschaltete Funktion unbrauchbar macht
                rights = ["tag.read"] if TAGS_ON and im["ok"] and not tag_rights()["read"] else []
                return self.send(200, {"version": VERSION, "built": built_at(), "changelog": CHANGELOG, "immich": im, "rights": rights})
            if path.startswith("/api/trigger") and not TRIGGER_ON and not (method == "GET" and path == "/api/trigger"):
                return self.send(404, {"error": "Album Creator nicht eingerichtet"})
            if method == "GET" and path == "/api/trigger":
                return self.send(200, trigger_status())
            if method == "POST" and path == "/api/trigger/schedule":
                b = self.body()
                return self.send(200, trigger_schedule(b.get("minutes"), b.get("mode") or "albums", b.get("at")))
            if method == "POST" and path == "/api/trigger":
                return self.send(200, trigger_run(self.body().get("mode") or "albums"))
            if method == "DELETE" and len(parts) == 3 and parts[:2] == ["api", "share"]:
                unshare(parts[2])
                return self.send(200, {"ok": True})
            if method == "POST" and path == "/api/retire-code":
                return self.send(200, person_delete(self.body().get("code") or ""))
            if method == "GET" and path == "/api/persons.csv":
                return self.send(200, persons_csv(), "text/csv; charset=utf-8", headers={
                    "Content-Disposition": f'attachment; filename="smart-albums-personen-{date.today()}.csv"'})
            if method == "POST" and path == "/api/persons/csv/preview":
                return self.send(200, persons_csv_plan(self.body().get("csv")))
            if method == "POST" and path == "/api/persons/csv/apply":
                return self.send(200, persons_csv_apply(self.body().get("csv")))
            if method == "GET" and path == "/api/person":
                return self.send(200, person_detail(urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("code", [""])[0]))
            if method == "POST" and path == "/api/person":
                b = self.body()
                return self.send(200, person_set(b.get("code"), b))
            if method == "POST" and path == "/api/person/link":
                b = self.body()
                return self.send(200, person_link(b.get("code"), b.get("person") or ""))
            if method == "POST" and path == "/api/person/sync":
                b = self.body()
                return self.send(200, person_sync(b.get("code"), b.get("what"), b.get("dir")))
            if method == "POST" and path == "/api/person/deactivate":
                return self.send(200, person_deactivate(self.body().get("code")))
            if method == "POST" and path == "/api/person/reactivate":
                return self.send(200, person_reactivate(self.body().get("code")))
            if method == "POST" and path == "/api/person/delete":
                return self.send(200, person_delete(self.body().get("code")))
            if method == "POST" and path == "/api/person/members":
                b = self.body()
                return self.send(200, person_members(b.get("code"), b.get("members")))
            if method == "GET" and path == "/api/persons/names":
                return self.send(200, names_plan())
            if method == "POST" and path == "/api/persons/names":
                return self.send(200, names_apply(self.body().get("people")))
            if method == "POST" and path == "/api/person/rel":
                b = self.body()
                return self.send(200, person_rel(b.get("code"), b.get("rel")))
            if method == "POST" and path == "/api/person/sa":
                b = self.body()
                return self.send(200, person_sa(b.get("code"), b.get("def") or ""))
            if method == "POST" and path == "/api/recipients/new":
                b = self.body()
                return self.send(200, new_person(b.get("name") or "", b.get("first") or "", b.get("last") or "", bool(b.get("group")),
                                                 b.get("greet") or "", b.get("email") or "", b.get("into") or ""))
            if method == "DELETE" and len(parts) == 3 and parts[:2] == ["api", "recipients"]:
                delete_person(parts[2])
                return self.send(200, {"ok": True})
            if method == "POST" and path == "/api/recipients/pic":
                b = self.body()
                return self.send(200, set_pic(b.get("code") or "", b.get("person") or "", b.get("asset") or ""))
            if method == "POST" and path == "/api/recipients":
                b = self.body()
                name_recipient(b.get("code"), b.get("name") or "")
                return self.send(200, {"ok": True})
            if method == "POST" and path == "/api/preview":
                return self.send(200, preview(self.body()))
            if method == "GET" and path == "/api/search-album/recent":
                return self.send(200, search_album_recent())
            if method == "POST" and path == "/api/search-album/preview":
                return self.send(200, search_album_preview(self.body()))
            if method == "POST" and path == "/api/search-album/run":
                return self.send(200, search_album_run(self.body()))
            if method == "POST" and path == "/api/search-album/undo":
                return self.send(200, search_album_undo(self.body()))
            if path == "/api/zip" and method == "GET":
                return self.send(200, zip_list())
            if path == "/api/zip" and method == "POST":
                return self.send(201, zip_create(self.body()))
            if path == "/api/zip/check" and method == "POST":
                return self.send(200, zip_check(self.body()))
            if method == "GET" and len(parts) == 4 and parts[:2] == ["api", "zip"] and parts[3] == "qr":
                try:
                    return self.send(200, auth.qr_svg(zip_url(ZIPS.get(parts[2]))).encode(), "image/svg+xml")
                except KeyError:
                    return self.send(404, {"error": "ZIP-Download nicht gefunden"})
            if len(parts) == 3 and parts[:2] == ["api", "zip"] and method in ("PUT", "DELETE"):
                try:
                    return self.send(200, zip_update(parts[2], self.body()) if method == "PUT" else zip_delete(parts[2]))
                except KeyError:
                    return self.send(404, {"error": "ZIP-Download nicht gefunden"})
            if parts[:2] == ["api", "uploads"]:
                return self.uploads_api(method, parts)
            if method == "GET" and len(parts) == 4 and parts[:2] == ["api", "assets"] and parts[3] == "info":
                return self.send(200, asset_info(parts[2]))
            if method == "GET" and path in ("/api/folders", "/api/folder", "/api/album-folders"):
                q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
                if path == "/api/album-folders":
                    return self.send(200, album_folders(q.get("id", ""), q.get("rel", ""), q.get("other") == "1"))
                if not folders_on():
                    return self.send(404, {"error": "Ordnerstruktur ist aus (keine externe Bibliothek)"})
                if path == "/api/folders":
                    if q.get("fresh") == "1":
                        folder_index(fresh=True)
                    return self.send(200, folders_state())
                return self.send(200, folder_view(q.get("path", ""), q.get("sub") == "1"))
            if method == "GET" and path == "/api/album-photos":
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                return self.send(200, album_photos([q.get("id", [""])[0]], q.get("cursor", [""])[0] or None))
            if method == "POST" and path == "/api/album-photos":  # mehrere Alben (Profilbild «Alle»), im Körper wegen der Länge
                b = self.body()
                ids = b.get("ids") if isinstance(b.get("ids"), list) else []
                return self.send(200, album_photos(ids, b.get("cursor") or None) if ids else {"ids": [], "next": None})
            if method == "GET" and path == "/api/suggest":
                return self.send(200, suggest(urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)))
            if method == "GET" and path == "/api/users":
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                return self.send(200, list_users(q.get("owner", [""])[0] == "1"))
            if method == "GET" and path == "/api/defs":
                links, anon = links_shown(), {}
                return self.send(200, {"defs": typed_defs(), "interval": JOBS.every("sync"), "running": sorted(running),
                                       "personLinks": person_links(links, anon) if links is not None else {},
                                       "anonLinks": anon, "albumViews": album_views(links)})
            if method == "GET" and path == "/api/defs/running":  # nur der Laufstand: die Seite fragt ihn alle 2 s ab
                return self.send(200, {"running": sorted(running)})
            if method == "GET" and path == "/api/album-views":
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                return self.send(200, album_days(q.get("id", [""])[0], q.get("from", [""])[0], q.get("to", [""])[0]))
            if method == "POST" and path == "/api/defs":
                return self.send(200, {"id": create_def(self.body())})
            if method == "POST" and path == "/api/sync":
                JOBS.run_now("sync")  # pausiert: JobPaused → 409
                act("Abgleich aller Smart-Alben gestartet")
                running.update(sync_ids())
                return self.send(202, {"ok": True})
            if len(parts) == 3 and parts[:2] == ["api", "defs"]:
                if method == "PUT":
                    edit_def(parts[2], self.body())
                    return self.send(200, {"ok": True})
                if method == "DELETE":
                    delete_def(parts[2], q.get("album", ["0"])[0] == "1")
                    return self.send(200, {"ok": True})
            if method == "POST" and len(parts) == 4 and parts[:2] == ["api", "defs"] and parts[3] == "sync":
                start_sync([parts[2]])
                return self.send(202, {"ok": True})
            if method == "GET" and len(parts) == 4 and parts[:2] == ["api", "defs"] and parts[3] == "blocked":
                return self.send(200, blocked_list(parts[2], q.get("cursor", [""])[0] or None))
            if method == "POST" and len(parts) == 4 and parts[:2] == ["api", "defs"] and parts[3] == "unblock":
                ids = self.body().get("ids")
                return self.send(200, unblock(parts[2], ids if isinstance(ids, list) else None))
            if method == "POST" and len(parts) == 4 and parts[:2] == ["api", "defs"] and parts[3] == "recreate":
                recreate_def(parts[2])
                return self.send(200, {"ok": True})
            return self.send(404, {"error": "nicht gefunden"})
        except jobmod.JobPaused:  # pausierter Job läuft nie, auch nicht von Hand
            return self.send(409, {"error": "jobPaused"})
        except ValueError as e:
            return self.send(400, {"error": str(e)})
        except TagDenied as e:
            return self.send(403, {"error": str(e)})
        except (TagMissing, PgroupMissing) as e:
            return self.send(404, {"error": str(e)})
        except ImmichError as e:
            log(f"Immich-Fehler: {e}")
            return self.send(502, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return self.send(500, {"error": str(e)})

    def uploads_api(self, method, parts):
        """Upload-Bereiche: /api/uploads (GET Liste, POST neu), /api/uploads/<id> (GET, PUT, DELETE),
        /<id>/qr, /<id>/thumb/<Datei>, /<id>/zip?ids=, POST /<id>/take und /<id>/remove; GET /api/uploads/albums für «Übernehmen»."""
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        try:
            if method == "GET" and len(parts) == 3 and parts[2] == "albums":
                return self.send(200, {"albums": up_albums(), "store": store_state("albums")})
            if len(parts) == 2:
                if method == "GET":
                    return self.send(200, up_list())
                if method == "POST":
                    return self.send(201, up_create(self.body()))
            elif len(parts) == 3:
                if method == "GET":
                    return self.send(200, up_detail(parts[2]))
                if method == "PUT":
                    return self.send(200, up_update(parts[2], self.body()))
                if method == "DELETE":
                    return self.send(200, up_delete(parts[2]))
            elif method == "GET" and len(parts) == 4 and parts[3] == "qr":
                return self.send(200, auth.qr_svg(up_url(UPLOADS.get(parts[2]))).encode(), "image/svg+xml")
            elif method == "GET" and len(parts) == 5 and parts[3] == "thumb":
                data, ctype = up_thumb(parts[2], parts[4])
                return self.send(200, data, ctype, cache="private, max-age=86400", headers={"X-Content-Type-Options": "nosniff"})
            elif method == "GET" and len(parts) == 4 and parts[3] == "zip":
                ids = [x for x in (q.get("ids") or [""])[0].split(",") if x]
                return up_zip(self, parts[2], ids)
            elif method == "POST" and len(parts) == 4 and parts[3] == "take":
                return self.send(202, up_take(parts[2], self.body()))
            elif method == "POST" and len(parts) == 4 and parts[3] == "remove":
                return self.send(200, up_remove(parts[2], self.body()))
            return self.send(404, {"error": "nicht gefunden"})
        except KeyError:
            return self.send(404, {"error": "Upload-Bereich oder Datei nicht gefunden"})
        except ValueError as e:
            return self.send(e.args[1] if len(e.args) > 1 and isinstance(e.args[1], int) else 400, {"error": str(e.args[0])})

    def kiosks_api(self, method, parts):
        """Kiosk-Register (Einstellungen → Kioske, hub.py). Der SMART_HUB_KIOSK_API_KEY kommt nur bei POST /api/kiosks und
        POST /api/kiosks/<id>/key zurück, sonst nie."""
        try:
            if len(parts) == 2:
                if method == "GET":
                    return self.send(200, {"kiosks": KIOSKS.public(), "types": hubmod.KIOSK_TYPES, "promoError": KIOSK_PROMO_ERR})
                if method == "POST":
                    b = self.body()
                    rec, key = KIOSKS.create(b.get("name"), b.get("type"), b.get("url"), b.get("adminUrl") or "",
                                             b.get("publicUrl") or "", b.get("promo") is True, b.get("shareUrl") or "")
                    kiosk_promo_sync()
                    act(f"Kioske: «{rec['name']}» ({rec['typeLabel']}) angelegt, Schlüssel erzeugt")
                    return self.send(201, {"kiosk": rec, "key": key})
                return self.send(405, {"error": "nur GET oder POST"}, headers={"Allow": "GET, POST"})
            kid = parts[2]
            if len(parts) == 3 and method == "GET":
                return self.send(200, kiosk_detail(kid))
            if len(parts) == 3 and method == "PUT":
                b = self.body()
                b = b if isinstance(b, dict) else {}
                was = KIOSKS.get(kid)
                if was is None:
                    raise KeyError(kid)
                rec = KIOSKS.update(kid, b)
                kiosk_promo_sync()
                if "paused" in b and bool(was.get("paused")) != rec["paused"]:
                    HUB_CACHE.clear()
                    act(f"Kioske: «{rec['name']}» " + ("pausiert" if rec["paused"] else "fortgesetzt"))
                if set(b) - {"paused"}:
                    act(f"Kioske: «{rec['name']}» gespeichert")
                return self.send(200, {"kiosk": rec})
            if len(parts) == 3 and method == "DELETE":
                rec = KIOSKS.remove(kid)
                kiosk_promo_sync()
                kiosk_stats_drop(kid)
                HUB_CACHE.clear()
                act(f"Kioske: «{rec['name']}» entfernt")
                return self.send(200, {"ok": True})
            if len(parts) == 4 and method == "POST" and parts[3] == "key":
                key = KIOSKS.new_key(kid)
                act(f"Kioske: Schlüssel für «{KIOSKS.get(kid)['name']}» neu erzeugt, der alte gilt nicht mehr")
                return self.send(200, {"key": key})
            if len(parts) == 4 and method == "POST" and parts[3] == "test":
                r = KIOSKS.test(kid)
                kiosk_event(kid, r.get("event"))
                act(f"Kioske: Verbindung zu «{KIOSKS.get(kid)['name']}» getestet: " + ("in Ordnung" if r["ok"] else r["error"]))
                return self.send(200, r)
            return self.send(404, {"error": "nicht gefunden"})
        except KeyError:
            return self.send(404, {"error": "Kiosk nicht gefunden"})

    def hub_api(self, method, parts, q):
        """Jobs-Hub: GET /api/hub/jobs[?fresh=1], GET /api/hub/<src>/jobs/runs, POST /api/hub/<src>/jobs/<key>/run|every,
        POST /api/hub/<src>/queue/<id>/cancel. Smart selbst steuert die Seite über /api/jobs.
        Für hp-jobs (base /api/hub/<src>/jobs, 1.0.179): GET …/jobs, …/jobs/runs?day=, …/jobs/days?job=, POST …/jobs/<key>/at."""
        if parts == ["api", "hub", "jobs"] and method == "GET":
            return self.send(200, hub_jobs(fresh=(q.get("fresh") or [""])[0] == "1"))
        src = hub_source(parts[2]) if len(parts) > 2 else None
        if parts[2:3] and parts[2] in FOREIGN_SOURCES and not src and any(s["src"] == parts[2] for s in hub_sources()):
            return self.send(502, {"error": "Quelle nicht erreichbar"})
        if not src:
            return self.send(404, {"error": "Quelle unbekannt"})
        label = f"«{src['label']}»"
        if parts[3:] == ["jobs"] and method == "GET":
            return self.send(*hubmod.jobs(src))
        if parts[3:] == ["jobs", "days"] and method == "GET":
            return self.send(*hubmod.days(src, (q.get("job") or [""])[0]))
        if len(parts) == 5 and parts[3:] == ["jobs", "runs"] and method == "GET":
            day = (q.get("day") or [""])[0] or None
            if day and not re.match(r"^\d{4}-\d{2}-\d{2}$", day):
                return self.send(400, {"error": "day: JJJJ-MM-TT"})
            try:
                n = max(1, min(300, int((q.get("n") or ["100"])[0] or 100)))
            except ValueError:
                return self.send(400, {"error": "n: Zahl von 1 bis 300"})
            code, data = hubmod.runs(src, (q.get("job") or [""])[0], n, since=(q.get("since") or [""])[0] or None, day=day)
            return self.send(code, data)
        if method == "POST" and len(parts) == 6 and parts[3] == "jobs" and parts[5] == "pause":
            b = self.body()
            code, data = hubmod.control(src, "pause", parts[4], {"paused": b.get("paused")} if isinstance(b, dict) else None)
            name = hub_name(src["src"], parts[4])
            act(f"Jobs: «{name}» bei {label} " + (("pausiert" if b.get("paused") else "fortgesetzt") if code < 400 else f"nicht geändert: {data['error']}"))
        elif method == "POST" and len(parts) == 6 and parts[3] == "jobs" and parts[5] == "at":
            b = self.body()
            try:
                code, data = hubmod.control(src, "at", parts[4], b if isinstance(b, dict) else {})
            except ValueError as e:
                return self.send(400, {"error": str(e)})
            name = hub_name(src["src"], parts[4])
            at = b.get("at") if isinstance(b, dict) else None
            act(f"Jobs: «{name}» bei {label}: " + ((f"täglich {at}" if at else "feste Uhrzeit") if code < 400 else f"Uhrzeit nicht geändert: {data['error']}"))
        elif method == "POST" and len(parts) == 6 and parts[3] == "queue" and parts[5] == "retry":
            code, data = hubmod.control(src, "retry", parts[4])
            name = hub_name(src["src"], parts[4], queue=True)
            if code == 409:
                data = {"error": "läuft schon oder nicht mehr wiederholbar"}
            act(f"Jobs: Auftrag «{name}» bei {label} " + ("neu gestartet" if code < 400 else f"nicht neu gestartet: {data['error']}"))
        elif method == "POST" and len(parts) == 6 and parts[3] == "jobs" and parts[5] in ("run", "every"):
            what, ident = parts[5], parts[4]
            body = self.body() if what == "every" else None
            code, data = hubmod.control(src, what, ident, body)
            name = hub_name(src["src"], ident)
            # pausiert (error oder error_code jobPaused): unverändert an hp-jobs, das die Meldung zeigt
            paused = code == 409 and "jobPaused" in (data.get("error"), data.get("error_code"))
            if code == 409 and not paused and not data.get("error_code"):
                data = {"error": "läuft schon"}
            if what == "run":
                act(f"Jobs: «{name}» bei {label} gestartet" if code < 400 else f"Jobs: «{name}» bei {label}: pausiert, nicht gestartet" if paused
                    else f"Jobs: «{name}» bei {label}: läuft schon" if code == 409
                    else f"Jobs: «{name}» bei {label} nicht gestartet: {data['error']}")
            else:
                m = (body or {}).get("minutes") if isinstance(body, dict) else None
                act(f"Jobs: Takt «{name}» bei {label}: " + (f"{jobmod._every(m) if m else 'aus'}" if code < 400 else data["error"]))
        elif method == "POST" and len(parts) == 6 and parts[3] == "queue" and parts[5] == "cancel":
            code, data = hubmod.control(src, "cancel", parts[4])
            name = hub_name(src["src"], parts[4], queue=True)
            act(f"Jobs: Auftrag «{name}» bei {label} " + ("abgebrochen" if code < 400 else f"nicht abgebrochen: {data['error']}"))
        else:
            return self.send(404, {"error": "nicht gefunden"})
        if code < 400 and HUB_CACHE.get("jobs"):
            HUB_CACHE["jobs"]["t"] = 0  # nächste Abfrage holt neu; Namen bleiben fürs Protokoll
        return self.send(code, data)

    def monitor_api(self, method, parts):
        """Job Monitor: GET /api/monitor, GET|PUT /api/monitor/settings, GET|POST|DELETE /api/monitor/view.
        Der Token der Ansicht kommt nur bei POST genau einmal zurück (D6), gespeichert ist nur sein Hash."""
        sub = parts[2] if len(parts) == 3 else None
        if len(parts) == 2 and method == "GET":
            return self.send(200, monitor_state())
        if sub == "settings" and method == "GET":
            return self.send(200, MON.settings())
        if sub == "settings" and method == "PUT":
            old, new = MON.settings(), MON.set_settings(self.body())
            for k in [k for k in new if new[k] != old[k]]:
                act(f"Job Monitor: Meldung «{MONITOR_SWITCHES[k]}» " + ("eingeschaltet" if new[k] else "ausgeschaltet"))
            return self.send(200, new)
        if sub == "view" and method == "GET":
            return self.send(200, MON.view())
        if sub == "view" and method == "POST":
            again = MON.view()["on"]
            tok = MON.view_create(actor())
            act("Job Monitor: Nur-Lese-Ansicht " + ("neu erzeugt, alte Adresse gilt nicht mehr" if again else "eingeschaltet"))
            return self.send(200, dict(MON.view(), path=f"/monitor/view/{tok}"))
        if sub == "view" and method == "DELETE":
            MON.view_delete()
            act("Job Monitor: Nur-Lese-Ansicht ausgeschaltet")
            return self.send(200, MON.view())
        return self.send(404, {"error": "nicht gefunden"})

    def board(self, method, parts, q):
        """Umami-Board für den Pi: /board, /board/data, /board/flag/<cc>.png. Schlüssel k in der Adresse, nie im Log."""
        if method != "GET" or not boardmod.key_ok((q.get("k") or [""])[0])                 or not boardmod.lan_ok(self.client_address[0], self.headers):
            return self.send(404, {"error": "nicht gefunden"})
        sec = {"X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex"}
        if len(parts) == 1:
            with open(os.path.join(HERE, "board.html"), "rb") as f:
                page = f.read()
            return self.send(200, page, "text/html; charset=utf-8", headers={**sec, "Content-Security-Policy": BOARD_CSP})
        if len(parts) == 2 and parts[1] == "data":
            return self.send(200, boardmod.data((q.get("zeit") or ["heute"])[0], (q.get("verlauf") or ["heute"])[0],
                                                (q.get("marke") or [""])[0], board_works()), headers=sec)
        if len(parts) == 3 and parts[1] == "flag" and parts[2].endswith(".png"):
            img = boardmod.flag(parts[2][:-4])
            if img:
                return self.send(200, img[0], img[1], "public, max-age=604800", headers=sec)
        return self.send(404, {"error": "nicht gefunden"})

    def monitor_view(self, method, parts):
        """Nur-Lese-Ansicht ohne Anmeldung: nur direkt aus dem LAN (nicht über NPM) und mit gültigem Token, sonst 404."""
        if method != "GET" or not monmod.lan_ok(self.client_address[0], self.headers, family.trusted_proxies()) \
                or not MON.view_check(parts[2] if len(parts) > 2 else ""):
            return self.send(404, {"error": "nicht gefunden"})
        if len(parts) == 4 and parts[3] == "data":
            return self.send(200, monitor_view_data())
        return self.send(404, {"error": "nicht gefunden"})  # Seite folgt mit der Oberfläche (Mockup MEO)

    def internal_pgroups(self, method):
        """Personen-Gruppen für die anderen Marken. Ohne Schlüssel im Container 404, falscher Schlüssel 401; nie Namen ins Log."""
        if not self.internal_key():
            return
        if method != "GET":
            return self.send(405, {"error": "nur GET"}, headers={"Allow": "GET"})
        return self.send(200, pgroups_internal())

    def internal_smart_albums(self, method, q):
        """Smart-Alben für die anderen Marken: nur Kennung, Name, Typ, Album, Anzahl, Stand; nie Regeln oder Personen."""
        if not self.internal_key():
            return
        if method != "GET":
            return self.send(405, {"error": "nur GET"}, headers={"Allow": "GET"})
        return self.send(200, smart_albums_internal((q.get("type") or [None])[0]))

    def kiosk_photos(self, method, parts):
        """/api/kiosk/redeem und /api/kiosk/cases/… mit dem Schlüssel des Kiosks. Jeder Fehler am Ticket gibt dieselbe Antwort."""
        auth_h = self.headers.get("Authorization") or ""
        kiosk = KIOSKS.by_key(auth_h[7:]) if auth_h.startswith("Bearer ") else None
        if not kiosk:
            return self.send(401, {"error": "key"})
        if parts[0] == "cases":
            return self.own_case(method, parts[1:], kiosk)
        if method != "POST" or len(parts) != 1:
            return self.send(405, {"error": "nur POST"}, headers={"Allow": "POST"})
        b = self.small_body(1024)
        try:
            return self.send(200, OWN_PHOTOS.redeem(b.get("ticket") if isinstance(b, dict) else None, kiosk["id"], own_recheck))
        except ownphotos.Busy:
            return self.send(429, {"error": "busy"})
        except ownphotos.Gone:
            return self.send(410, {"error": "ticket"})

    def small_body(self, limit):
        """JSON-Körper bis limit Bytes, sonst None."""
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if 0 < n <= limit:
                return json.loads(self.rfile.read(n))
        except (ValueError, UnicodeDecodeError):
            pass
        self.close_connection = True
        return None

    def own_case(self, method, parts, kiosk):
        """cases/<Vorgang>/images/<n> und cases/<Vorgang>/report; kiosk None = Fold-Image."""
        kid = kiosk["id"] if kiosk else ""
        try:
            if method == "GET" and len(parts) == 3 and parts[1] == "images":
                rec, photo = OWN_PHOTOS.photo(parts[0], parts[2], kid)
                if not kiosk and not own_case_ok(parts[0], rec):
                    raise ownphotos.Gone
                try:
                    self.send(200, own_image(photo[1]), "image/jpeg")
                    return OWN_PHOTOS.sent(rec, parts[2])
                except (ImmichError, RuntimeError) as e:
                    log(f"Eigene Fotos: Bild nicht lieferbar ({type(e).__name__})")
                    return self.send(502, {"error": "image"})
            if method == "POST" and len(parts) == 2 and parts[1] == "report":
                allowed = [kiosk.get("publicUrl"), kiosk.get("shareUrl")] if kiosk else []
                OWN_PHOTOS.report(parts[0], self.small_body(ownphotos.REPORT_BYTES), allowed, kid, own_pil())
                self.send_response(204)
                self.send_header("Cache-Control", "no-store")
                return self.end_headers()
        except ownphotos.Gone:
            return self.send(410, {"error": "case"})
        except ownphotos.BadReport as e:
            return self.send(422, {"error": str(e)})
        return self.send(404, {"error": "nicht gefunden"})

    def internal_key(self):
        """Bearer SMART_HUB_API_KEY prüfen. Ohne Schlüssel im Container 404, falscher Schlüssel 401; sendet die Antwort selbst."""
        if not SMART_HUB_API_KEY:
            self.send(404, {"error": "nicht gefunden"})
            return False
        given = (self.headers.get("Authorization") or "").encode()
        if not hmac.compare_digest(given, f"Bearer {SMART_HUB_API_KEY}".encode()):
            self.send(401, {"error": "Falscher oder fehlender Schlüssel"})
            return False
        return True

    def internal_jobs(self, method, path, q):
        """Jobs-Hub (docs: Vertrag api 1): lesen, Laufverlauf, starten, Takt ändern. Akteur «Smart Albums» im Protokoll."""
        if not self.internal_key():
            return
        parts = [x for x in path.split("/") if x]  # api internal jobs [runs | <key> run|every]
        if path == "/api/internal/jobs":
            if method != "GET":
                return self.send(405, {"error": "nur GET"}, headers={"Allow": "GET"})
            return self.send(200, jobs_internal())
        if path == "/api/internal/jobs/runs":
            if method != "GET":
                return self.send(405, {"error": "nur GET"}, headers={"Allow": "GET"})
            try:
                return self.send(200, JOBS.history(**JOBS.runs_query(q)))
            except ValueError as e:
                return self.send(400, {"error": str(e)})
        if path == "/api/internal/jobs/days":
            if method != "GET":
                return self.send(405, {"error": "nur GET"}, headers={"Allow": "GET"})
            return self.send(200, JOBS.days(**JOBS.days_query(q)))
        if len(parts) != 5 or parts[4] not in ("run", "every", "pause", "at") or parts[3] not in JOBS.jobs:
            return self.send(404, {"error": "nicht gefunden"})
        if method != "POST":
            return self.send(405, {"error": "nur POST"}, headers={"Allow": "POST"})
        key, what = parts[3], parts[4]
        set_actor("Smart Albums")
        name = JOBS.jobs[key]["name"]
        try:
            if what == "pause":  # Protokoll schreibt jobs.py (audit), Akteur «Smart Albums»
                return self.send(200, JOBS.set_paused(key, self.body().get("paused"), ""))
            if what == "at":
                JOBS.set_at(key, self.body().get("at"), "")
                return self.send(200, JOBS.api_job(key))
            if what == "every":
                m = self.body().get("minutes")
                JOBS.set_every(key, m)
                m = JOBS.every(key)  # null = auf Takt umschalten mit dem letzten Wert
                act(f"Jobs: Takt «{name}» auf {jobmod._every(m) if m else 'aus'} gesetzt")
                return self.send(200, next(j for j in jobs_internal()["jobs"] if j["key"] == key))
            if key == "creator":
                if JOBS.paused("creator"):
                    raise jobmod.JobPaused("Dieser Job ist pausiert. Zuerst «Fortsetzen» wählen.")
                trigger_run("albums")
            else:
                JOBS.run_now(key)  # wirft JobPaused, bevor etwas markiert wird
                if key == "sync":
                    running.update(sync_ids())
            act(f"Jobs: «{name}» gestartet")
            return self.send(202, {"ok": True})
        except jobmod.JobPaused:
            return self.send(409, {"error": "jobPaused"})
        except (ValueError, AttributeError) as e:  # AttributeError: Körper ist kein Objekt
            return self.send(400, {"error": str(e) if isinstance(e, ValueError) else "Körper: JSON-Objekt erwartet"})

    def contact_body(self, method):
        """JSON-Körper für PUT/POST, höchstens CONTACT_MAX_BODY. Zurück (ok, body); bei Fehler ist die Antwort schon gesendet."""
        if method not in ("PUT", "POST"):
            return True, None
        n = int(self.headers.get("Content-Length") or 0)
        if n > CONTACT_MAX_BODY:
            self.send(413, {"error": "tooLarge"})
            return False, None
        try:
            return True, json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            self.send(400, {"error": "invalid"})
            return False, None

    def internal_contact_page(self, method, cid):
        """GET /api/internal/contact-page/<Kontakt>: {"url"} mit Schlüssel, nur für Marken im Abgleich und Kontakte aus dem Adressbuch.
        404 auch, wenn die Homepage nicht offen ist. Protokolliert ohne Link."""
        caller, err = CONTACT_HUB.caller(self.headers.get("Authorization"), self.headers.get(contacthub.BRAND_HEADER))
        if not caller:
            return self.send(400 if err == "brand" else 401, {"error": err})
        if method != "GET":
            return self.send(405, {"error": "method"})
        if not CONTACT_SYNC.on(caller):
            return self.send(403, {"error": "syncOff"})
        page = CONTACT_SMART.get(cid).get("page") if CONTACT_BOOK.contact(cid) else None
        if not page or page_state(cid, page) != "on":
            return self.send(404, {"error": "nicht gefunden"})
        act(f"Homepage: {BRAND_LABELS.get(caller, caller)} hat den Link von {CONTACT_SMART.name(cid)} abgerufen")
        return self.send(200, {"url": page_url(page)})

    def internal_contacts(self, method, path, q):
        """Drehscheibe (contacts.handle_internal, hub=True): GET <kind>?since=, PUT <kind>/<uuid4>, POST contacts/hint.
        Die Marke kommt aus dem eigenen Schlüssel oder, mit dem gemeinsamen, aus X-Contacts-Brand. Nach einem übernommenen PUT erfahren es alle Marken (Hinweis)."""
        caller, err = CONTACT_HUB.caller(self.headers.get("Authorization"), self.headers.get(contacthub.BRAND_HEADER))
        if not caller:
            return self.send(400 if err == "brand" else 401, {"error": err})
        if not CONTACT_SYNC.on(caller):
            return self.send(403, {"error": "syncOff"})  # Einstellung «Kontaktverwaltung synchronisieren»: Nein
        ok, body = self.contact_body(method)
        if not ok:
            return
        st, data = contactsmod.handle_internal(CONTACT_BOOK, method, path[len("/api/internal/"):], q, body, caller,
                                               hub=True)
        if method == "GET" and st == 200:
            CONTACT_SYNC.fetch(caller)  # «zuletzt abgeholt»
        if method == "PUT" and st == 200 and data.get("result") in ("ok", "older"):
            CONTACT_HUB.changed()  # older: der Absender hat einen alten Stand und holt nach dem Hinweis ab
            if "/contacts/" in path:
                CONTACT_SMART.ensure_pages()
                contact_mirror(path.rstrip("/").rsplit("/", 1)[-1])
        return self.send(st, data)

    def contacts_api(self, method, path, q):
        """Kontaktverwaltung (Administration): contacts.handle_admin über alle Marken; dazu GET /api/contacts/hub
        mit den verbundenen Marken (ohne Schlüssel und Adresse)."""
        sub = path[len("/api/contacts"):]
        if sub.strip("/") in ("hub", "hub/test"):
            return self.contact_sync(method, sub.strip("/"))
        if sub.strip("/") == "wishes":  # Bezeichnungen der Wünsche, bei den Marken mit Anfragen geholt
            if method != "GET":
                return self.send(405, {"error": "method"})
            return self.send(200, {"brands": CONTACT_WISHES.view(sorted({r["brand"] for r in CONTACT_BOOK.requests()}))})
        ok, body = self.contact_body(method)
        if not ok:
            return
        who = (AUTH.load() or {}).get("user", "") or "admin"
        parts = [x for x in sub.split("/") if x]
        cid = parts[0] if parts and parts[0] != "requests" else None
        if parts[:1] == ["requests"] and len(parts) > 1:
            cid = (CONTACT_BOOK.request(parts[1]) or {}).get("contact") if contactsmod.ID.match(parts[1]) else None
        known = CONTACT_BOOK.contact(cid) if cid and contactsmod.ID.match(cid) else None  # Name vor dem Löschen merken
        st, data = contactsmod.handle_admin(CONTACT_BOOK, method, sub, q, body, who=who)
        if method != "GET" and 200 <= st < 300:
            CONTACT_SMART.ensure_pages()
            CONTACT_HUB.changed()
            if known and method == "PUT" and len(parts) == 1:
                contact_mirror(cid)
            what = {"POST": "angelegt", "PUT": "geändert", "DELETE": "gelöscht"}.get(method, "geändert")
            if parts[:1] == ["requests"]:
                what = "Anfrage freigegeben" if (body or {}).get("ok") else "Anfrage abgelehnt"
            elif len(parts) == 2:
                what = {"state": "Zustand geändert", "disable": "Sperre geändert"}.get(parts[1], what)
            rec = known or (data if isinstance(data, dict) and data.get("first") is not None else {})
            name = f"{rec.get('first', '')} {rec.get('last', '')}".strip()
            act(f"Kontakte: {name} {what}" if name else f"Kontakte: {what}")
        if isinstance(data, dict) and "items" in data and not sub.strip("/"):
            data["sync"] = {"hub": True, "brands": CONTACT_HUB.brands()}  # Drehscheibe: kein eigener Abgleich
        return self.send(st, data)

    def contact_smart_api(self, method, sub):
        """Smart-Daten der Kontakte (nur Smart-Album): GET alles; POST incomplete, PUT/DELETE incomplete/<id>;
        POST <id>/face|rel|pic|sa|greet|name|share|access|group; GET <id>/views."""
        ok, b = self.contact_body(method)
        if not ok:
            return
        b, who = b if isinstance(b, dict) else {}, (AUTH.load() or {}).get("user", "") or "admin"
        try:
            if not sub:
                return self.send(200, contact_smart_view()) if method == "GET" else self.send(405, {"error": "method"})
            if sub[0] == "incomplete" and len(sub) <= 2:
                if (method, len(sub)) not in (("POST", 1), ("PUT", 2), ("DELETE", 2)):
                    return self.send(405, {"error": "method"})
                if method == "DELETE":
                    name, codes = CONTACT_SMART.name(sub[1]), contact_codes(sub[1])
                    CONTACT_SMART.delete_incomplete(sub[1])
                    contact_unlink_code(*codes or [""])
                    act(f"Kontakte: {name} gelöscht")
                    return self.send(200, {"ok": True})
                rec, full = CONTACT_SMART.add_incomplete(b, who) if method == "POST" else \
                    CONTACT_SMART.edit_incomplete(sub[1], b, who)
                if full:  # jetzt im Adressbuch: alle Marken erfahren es
                    CONTACT_HUB.changed()
                CONTACT_SMART.ensure_pages(known_codes())
                contact_mirror(rec["id"])
                act(f"Kontakte: {CONTACT_SMART.name(rec['id'])} {'angelegt' if method == 'POST' else 'vervollständigt' if full else 'geändert'}")
                return self.send(201 if method == "POST" else 200, {"item": rec, "complete": full})
            if method == "GET" and len(sub) == 2 and sub[1] == "views":
                return self.send(200, contact_views("contact", sub[0]))
            if method == "GET" and len(sub) == 2 and sub[1] == "page":  # ganzer Link, erst beim Klick auf Kopieren oder Öffnen
                page = CONTACT_SMART.get(sub[0]).get("page")
                return self.send(200, {"url": page_url(page)}) if page else self.send(404, {"error": "Keine Homepage"})
            if method == "GET" and len(sub) == 2 and sub[1] == "grants":  # eigene Abfrage: der Reiter wartet nicht auf die Marken
                if not CONTACT_SMART.name(sub[0]):
                    raise contactsmart.Missing("Kontakt nicht gefunden")
                return self.send(200, {"brands": contact_grants(sub[0])})
            if len(sub) != 2 or method != "POST":
                return self.send(405 if len(sub) <= 2 else 404, {"error": "method" if len(sub) <= 2 else "nicht gefunden"})
            cid, what = sub
            name = CONTACT_SMART.name(cid)
            if not name:
                raise contactsmart.Missing("Kontakt nicht gefunden")
            if what == "share":
                return self.send(200, contact_share_code("contact", cid))
            if what == "group":
                return self.send(200, contact_to_group(cid))
            if what == "pagemail":
                missing = hp_mail_missing(cid)
                if missing:
                    return self.send(400, {"error": missing})
                try:
                    ok = hp_mail(cid, limit=False)
                except mailer.MailError as e:
                    return self.send(502, {"error": str(e)})
                return self.send(200, {"ok": True}) if ok else self.send(409, {"error": "Der Kontakt wurde gerade geändert. Bitte nochmals versuchen."})
            if what == "access":
                label = {"overview": "Albumübersicht", "page": "Persönliche Homepage"}.get(b.get("what"), "")
                act(f"Kontakte: {name}, {label}: {contact_access('contact', cid, b)}")
                return self.send(200, {"ok": True})
            if what == "face":
                contact_face(cid, b.get("person") or "")
                msg = "mit Immich-Person verknüpft" if b.get("person") else "Verknüpfung mit der Immich-Person gelöst"
            elif what == "rel":
                CONTACT_SMART.set_rel(cid, b.get("rel"))
                msg = "Beziehungen geändert"
            elif what == "pic":
                CONTACT_SMART.update(cid, pic=contact_pic(b))
                msg = "Bild geändert"
            elif what == "sa":
                contact_sa(cid, b.get("def") or "")
                msg = "Smart-Album verknüpft" if b.get("def") else "Smart-Album gelöst"
            elif what == "greet":
                CONTACT_SMART.update(cid, greet=" ".join(str(b.get("greet") or "").split())[:contactsmart.GREET_LEN])
                msg = "Anrede geändert"
            elif what == "name":
                CONTACT_SMART.update(cid, name=" ".join(str(b.get("name") or "").split())[:contactsmart.SHOW_NAME_LEN])
                msg = "Anzeigename geändert"
            else:
                return self.send(404, {"error": "nicht gefunden"})
            contact_mirror(cid)
            act(f"Kontakte: {name} {msg}")
            return self.send(200, {"ok": True})
        except contactsmod.ContactError as e:
            return self.send(e.status, e.json())
        except contactsmart.Missing as e:
            return self.send(404, {"error": str(e)})

    def contact_import_api(self, method, q):
        """Übernahme aus «Personen»: GET ?count=1 nur die Anzahl, GET Prüfliste, POST {picks} rechnet sie mit den Wahlen neu, POST {picks, apply: true} übernimmt."""
        if method == "GET":
            if q.get("count"):
                n = contact_import_count()
                if n:
                    import_warm()  # läuft im Hintergrund weiter, bis jemand die Liste öffnet
                return self.send(200, {"open": n})
            return self.send(200, contact_import_view({}, opened=True))
        ok, b = self.contact_body(method)
        if not ok:
            return
        b = b if isinstance(b, dict) else {}
        if method != "POST":
            return self.send(405, {"error": "method"})
        if b.get("apply") is True:
            return self.send(200, contact_import_apply(b.get("picks"), (AUTH.load() or {}).get("user", "") or "admin"))
        return self.send(200, contact_import_view(b.get("picks")))

    def contact_groups_api(self, method, sub):
        """Gruppen aus Kontakten: POST neu, PUT/DELETE <id>, POST <id>/share|pic|access, GET <id>/views. Gelesen mit GET /api/contact-smart."""
        ok, b = self.contact_body(method)
        if not ok:
            return
        b = b if isinstance(b, dict) else {}
        try:
            if method == "POST" and not sub:
                g = CONTACT_SMART.add_group(b)
                protocol(f"Gruppe «{g['name']}» angelegt")
                return self.send(201, g)
            if method == "PUT" and len(sub) == 1:
                g = CONTACT_SMART.edit_group(sub[0], b)
                contact_mirror_group(g["id"])
                return self.send(200, g)
            if method == "DELETE" and len(sub) == 1:
                codes = contact_codes(sub[0])
                g = CONTACT_SMART.delete_group(sub[0])
                contact_unlink_code(*codes or [""])
                with _pgroup_lock:  # übernommene Personen-Gruppe: sonst käme die alte zurück
                    if g["id"] in {x["id"] for x in load_pgroups()}:
                        save_pgroups([x for x in load_pgroups() if x["id"] != g["id"]])
                protocol(f"Gruppe «{g['name']}» gelöscht")
                return self.send(200, {"ok": True})
            if method == "GET" and len(sub) == 2 and sub[1] == "views":
                return self.send(200, contact_views("group", sub[0]))
            if method == "POST" and len(sub) == 2 and sub[1] == "share":
                return self.send(200, contact_share_code("group", sub[0]))
            if method == "POST" and len(sub) == 2 and sub[1] == "access":
                protocol(f"Gruppe «{CONTACT_SMART.group(sub[0])['name']}», Albumübersicht: {contact_access('group', sub[0], b)}")
                return self.send(200, {"ok": True})
            if method == "POST" and len(sub) == 2 and sub[1] == "pic":
                CONTACT_SMART.set_group(sub[0], pic=contact_pic(b))
                contact_mirror_group(sub[0])
                return self.send(200, {"ok": True})
            return self.send(405, {"error": "method"})
        except contactsmart.Missing as e:
            return self.send(404, {"error": str(e)})

    def contact_sync(self, method, sub):
        """Einstellung «Kontaktverwaltung synchronisieren». GET hub: Marken mit Schalter, interner Adresse und
        «zuletzt abgeholt»; PUT hub {brand, on?, url?}; POST hub/test {brand, url?}: Hinweis als Verbindungstest.
        Schlüssel nie in der Antwort, nur ob einer im Stack steht."""
        if sub == "hub" and method == "GET":
            return self.send(200, {"brand": CONTACT_BOOK.brand, "brands": CONTACT_HUB.brands(),
                                   "labels": BRAND_LABELS, "sync": contact_sync_view()})
        if (sub, method) not in (("hub", "PUT"), ("hub/test", "POST")):
            return self.send(405, {"error": "method"})
        ok, body = self.contact_body(method)
        if not ok:
            return
        body = body if isinstance(body, dict) else {}
        rows = {r["brand"]: r for r in contact_sync_view()}
        b = body.get("brand")
        if b not in rows:
            return self.send(400, {"error": "brand"})
        url = body.get("url")
        if url is not None:
            url = str(url).strip().rstrip("/")
            if url and not contacthub.valid_url(url):
                return self.send(400, {"error": "url"})
            if url and contacthub.same_host(url, rows[b]["public"]):
                return self.send(400, {"error": "publicUrl"})  # nie über NPM
        if sub == "hub/test":
            if not rows[b]["key"]:
                return self.send(400, {"error": "noKey"})
            url = url or CONTACT_SYNC.url(b)
            if not url:
                return self.send(400, {"error": "noUrl"})
            CONTACT_HUB.hint(b, url)
            status = (CONTACT_HUB.last.get(b) or {}).get("status", 0)
            res = "ok" if 200 <= status < 300 else "key" if status in (401, 403) else "unreachable" if not status \
                else "other"
            return self.send(200, {"brand": b, "status": status, "result": res})
        on = body.get("on")
        if on is not None and not isinstance(on, bool):
            return self.send(400, {"error": "on"})
        if on and not rows[b]["key"]:
            return self.send(400, {"error": "noKey"})
        CONTACT_SYNC.set(b, on=on, url=url)
        label = BRAND_LABELS.get(b, b)
        if on is not None:
            act(f"Kontakte: Synchronisieren mit {label} {'ein' if on else 'aus'}")
        if url is not None:
            act(f"Kontakte: interne Adresse für {label} {'gespeichert' if url else 'zurückgesetzt'}")
        if on:
            CONTACT_HUB.changed()  # frisch eingeschaltet: die Marke holt gleich ab
        return self.send(200, {"sync": contact_sync_view()})

    def connect(self, method, path):
        given = (self.headers.get("X-Connect-Key") or "").encode()
        if not CONNECT_KEY or not hmac.compare_digest(given, CONNECT_KEY.encode()):
            return self.send(403, {"error": "Falscher oder fehlender CONNECT_KEY"})
        set_actor("Mosaik")
        if method == "GET" and path == "/api/connect/people":
            return self.send(200, connect_people())
        if method == "POST" and path == "/api/connect/share":
            b = self.body()
            return self.send(200, connect_share(b.get("person"), b.get("albumId"), b.get("allowDownload")))
        if method == "POST" and path == "/api/connect/unshare":
            return self.send(200, connect_unshare(self.body().get("albumId")))
        return self.send(404, {"error": "nicht gefunden"})

    def do_GET(self):
        self.handle_any("GET")

    def do_POST(self):
        self.handle_any("POST")

    def do_PUT(self):
        self.handle_any("PUT")

    def do_DELETE(self):
        self.handle_any("DELETE")


if __name__ == "__main__":
    if not API_KEY:
        log("WARNUNG: IMMICH_API_KEY ist nicht gesetzt")
    os.makedirs(DATA_DIR, exist_ok=True)
    _folder_load()
    kiosk_promo_sync()  # Werbesatz für die anderen Marken nach /family-state
    threading.Thread(target=JOBS.loop, daemon=True).start()
    if "creator" in JOBS.jobs:
        threading.Thread(target=creator_watch, daemon=True).start()
    threading.Thread(target=valid_watch, daemon=True).start()
    ZIPS.start()  # wartende ZIPs nach Neustart weiterbauen
    if KIOSK_WATCH:
        threading.Thread(target=kiosk_watch, daemon=True).start()
    threading.Thread(target=contact_watch, daemon=True).start()
    threading.Thread(target=ThreadingHTTPServer(("0.0.0.0", LINK_PORT), LinkHandler).serve_forever, daemon=True).start()
    threading.Thread(target=ThreadingHTTPServer(("0.0.0.0", GALLERY_PORT), gallery.make_handler(GALLERY, umami_tags(UMAMI_GALLERY, "{{HP_PATH}}"), UMAMI_GALLERY and UMAMI_ORIGIN, GALLERY_URL, (VERSION, VERSION_DATE))).serve_forever,
                     daemon=True).start()
    log(f"Smart Albums {VERSION} auf Port {PORT} (Links {LINK_PORT}, Galerie {GALLERY_PORT}), Immich {IMMICH_URL}, Abgleich alle {JOBS.every('sync')} min")
    for line in hubmod.env_key_log(os.environ, "SMART_HUB_API_KEY"):  # nie mit Werten
        log(line)
    if not AUTH.configured():
        auth.setup_code(log)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
