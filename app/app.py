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
import hashlib
import hmac
import html
import io
import json
import os
import posixpath
import re
import secrets
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # eigene Module daneben, auch mit python -I
import auth  # noqa: E402
import family  # noqa: E402
import gallery  # noqa: E402
import immich  # noqa: E402
import jobs as jobmod  # noqa: E402
import mailer  # noqa: E402
import preview as previews  # noqa: E402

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
    w.writerow(["Wann", "Wer", "Was", "Person"])
    for e in (x for x in load_protocol(who) if protocol_match(x, q)):
        w.writerow([e["when"].replace("T", " ")[:19], e["who"], e["what"], e["person"]])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")

GALLERY_PORT = int(os.environ.get("GALLERY_PORT", "8082"))  # öffentlich über NPM: nur die Galerie
GALLERY_URL = (os.environ.get("GALLERY_URL") or f"http://localhost:{GALLERY_PORT}").rstrip("/")  # so sehen Besucher sie
EVENTS_ADMIN_URL = os.environ.get("EVENTS_ADMIN_URL", "").strip()  # eigene Events-Verwaltung (Repo immich_events); leer = keine Box «Events»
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
UMAMI_TAG_LINKS = "smart-album"  # Tag der Freigabeseiten = App-Host der Marke (smart-album, mosaic, collage, reel, face-timelapse, puzzle)


def umami_tag(site, **opts):
    """<script> von Umami für eine Website-ID; opts als data-Attribute (exclude_search -> data-exclude-search)."""
    if not site:
        return ""
    extra = "".join(f' data-{k.replace("_", "-")}="{html.escape(v)}"' for k, v in opts.items())
    return f'<script defer src="{html.escape(UMAMI_URL)}/script.js" data-website-id="{html.escape(site)}"{extra}></script>'


def read_changelog():
    """CHANGELOG.md: „## <Version> – <Datum>“, darunter „- Punkt“ (Folgezeilen eingerückt). Neueste zuerst.
    Punkt mit Typ (1.0.104, Entscheid 43): „- `FIX` Text“ -> {"type": "FIX", "text": "Text"}; ohne Präfix type="" (kein Abzeichen)."""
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


api = immich.make_api(IMMICH_URL, API_KEY)


def fetch_people(with_hidden):
    people, page = [], 1
    while True:
        r = api("GET", f"/people?withHidden={str(with_hidden).lower()}&size=500&page={page}")
        people += r.get("people", [])
        if not r.get("hasNextPage"):
            break
        page += 1
    return people


def list_people():
    """Personen für die Auswahl: nur sichtbare mit Namen."""
    people = fetch_people(False)
    named = [{"id": p["id"], "name": p["name"]} for p in people if p.get("name")]
    return sorted(named, key=lambda p: p["name"].lower())


def known_people():
    """{id: name} aller Personen inkl. ausgeblendeter – zum Erkennen gelöschter/zusammengeführter."""
    return {p["id"]: p.get("name") or "" for p in fetch_people(True)}


def check_id(i):
    if not isinstance(i, str) or not i or not all(c.isalnum() or c == "-" for c in i):
        raise ValueError(f"ungültige ID: {i!r}")
    return i


def list_users(owner=False):
    """Immich-Benutzer ohne mich; mit owner=True steht der Eigentümer (API-Schlüssel) zuoberst, nur zur Anzeige (1.0.108)."""
    users = api("GET", "/users")
    me = api("GET", "/users/me")
    row = lambda u: {"id": u["id"], "name": u.get("name") or u.get("email"), "email": u.get("email")}
    return ([dict(row(me), owner=True)] if owner else []) + [row(u) for u in users if u["id"] != me["id"]]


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
# Alte Alben (people/logic/exclude) sind eine Gruppe; einfache Personen-Formeln werden weiter so gespeichert.
RULE_DEPTH = 3
PLACE_FIELDS = ("country", "state", "city")
LEAF_KINDS = ("person", "place", "period", "folder", "source", "tag", "album")
TYPE_KINDS = {"person": {"person"}, "place": {"place"}, "period": {"period"}, "folder": {"folder"}, "combo": set(LEAF_KINDS)}
TYPE_LABEL = {"person": "Person", "object": "Objekt", "place": "Ort", "period": "Zeitraum", "folder": "Ordner",
              "combo": "Kombination"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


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
    if kind == "folder":
        return {"folder": clean_folder(n["folder"])}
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
    """Verwendete Quellen, Tags und Alben eines Baums: {"source": {...}, "tag": {...}, "album": {...}}."""
    out = {"source": set(), "tag": set(), "album": set()}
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
    return out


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
    key = json.dumps(tree, sort_keys=True)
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
    archived = bool(p.get("archived"))
    key = json.dumps([tree, archived], sort_keys=True)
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


SUGGEST_TYPES = ("country", "state", "city")


def suggest(q):
    """Werte für Ort-Bausteine aus Immich (wie Immich sie speichert, darum wählen statt tippen)."""
    typ = q.get("type", [""])[0]
    if typ not in SUGGEST_TYPES:
        raise ValueError("Vorschläge nur für country, state, city")
    params = {"type": typ, **{k: q[k][0] for k in ("country", "state") if q.get(k, [""])[0]}}
    vals = api("GET", "/search/suggestions?" + urllib.parse.urlencode(params)) or []
    return sorted({v for v in vals if isinstance(v, str) and v.strip()}, key=str.casefold)


def apply_cover(d, album, ids):
    """Gewähltes Titelbild setzen, falls es im Album ist und Immich ein anderes zeigt."""
    cover = d.get("cover")
    if not cover:
        return ""
    if cover not in ids:
        return "Titelbild ist nicht mehr im Album – unter „Bearbeiten“ ein anderes wählen"
    if album.get("albumThumbnailAssetId") != cover:
        try:
            api("PATCH", f"/albums/{d['albumId']}", {"albumThumbnailAssetId": cover})
        except ImmichError as e:
            return f"Titelbild: {e}"[:300]
    return ""


def album_photos(album_id, cursor=None):
    """Eine Seite Fotos eines Albums (Panel «Fotos» im Smart-Album, 1.0.107): IDs und Cursor für «Weitere Fotos»."""
    body = {"filter": {"albumIds": {"any": [check_id(album_id)]}}, "size": 120, "withExif": False}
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


def sync_one(d):
    t0 = time.time()
    try:
        album = api("GET", f"/albums/{d['albumId']}")
    except ImmichError as e:
        if is_not_found(e):
            raise AlbumMissing("Album wurde in Immich gelöscht – „Album neu anlegen“ oder Regel löschen") from e
        raise
    # Gelöschte oder zusammengeführte Personen: Die Suche fände dann nichts, und im Modus "exakt"
    # würde das Album geleert. Deshalb abbrechen (eingeschlossene) bzw. ignorieren (ausgeschlossene).
    known = known_people()
    old_names = dict(zip(d.get("people", []), d.get("peopleNames", [])))
    old_names.update(zip(d.get("exclude", []), d.get("excludeNames", [])))

    def name(i):
        return known.get(i) or old_names.get(i) or i

    tree = rule_tree(d)
    pos = list(dict.fromkeys(n["person"] for n, neg in rule_leaves(tree) if "person" in n and not neg))
    neg = list(dict.fromkeys(n["person"] for n, neg in rule_leaves(tree) if "person" in n and neg))
    gone = [i for i in pos if i not in known]
    if gone:
        raise SyncStop("Person nicht mehr in Immich (gelöscht oder zusammengeführt): "
                       + ", ".join(name(i) for i in gone) + " – Regel bearbeiten")
    gone_ex = [i for i in neg if i not in known and i not in pos]
    miss = rule_missing(tree)
    if miss:
        raise SyncStop(" · ".join(miss) + " – Regel bearbeiten")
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


def sync_def(def_id):
    running.add(def_id)
    try:
        with sync_lock:
            d = get_def(def_id)
            if not d:
                return
            try:
                res = sync_one(d)
                # Freigabe-Fehler (z.B. Slug vergeben) gehören nicht zum Abgleich: nicht überschreiben
                if (get_def(def_id) or {}).get("lastError", "").startswith("Freigabe:"):
                    res.pop("lastError", None)
                update_def(def_id, **res)
            except AlbumMissing as e:
                log(f"Sync '{d['name']}': {e}")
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
        for i in def_ids:
            sync_def(i)
    threading.Thread(target=run, daemon=True).start()


# ------------------------------------------------------------- Jobs (1.0.89): Takt, Laufprotokoll, ntfy
def job_sync():
    ids = sync_ids()
    running.update(ids)  # Oberfläche sieht alle sofort als «läuft»
    add = rem = 0
    errs, det = [], []
    for i in ids:
        sync_def(i)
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


JOBS = jobmod.Jobs(DATA_DIR, SYNC_INTERVAL_MIN, log, NTFY_URL, NTFY_TOKEN)
JOBS.add("sync", "Smart-Alben abgleichen", "Sucht pro Smart-Album die passenden Fotos in Immich und fügt neue hinzu. "
         "Bei «Exakt» wird entfernt, was nicht mehr passt; pausierte Alben bleiben, wie sie sind.", job_sync)
JOBS.add("gallery", "Öffentliche Galerie", "Liest die Fotos der gewählten Alben neu ein und pflegt ihre Immich-Links.", job_gallery)
JOBS.add("previews", "Linkvorschau-Bilder", "Erstellt fehlende Vorschaubilder für Links und Übersichten und ersetzt veraltete.", job_previews)
JOBS.add("activate", "Links freischalten", "Schaltet Links mit «Gültig ab» frei, sobald das Datum erreicht ist.", None, kind="fest", every=1)
if TRIGGER_ON:
    JOBS.add("creator", "Album Creator", "Legt aus der Ordnerstruktur der externen Bibliothek Alben an. Läuft im eigenen Container, "
             "Takt und Start unter Album Creator.", None, kind="extern")
CREATOR_ST = {}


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
                            f"{'Scan + Alben' if s.get('mode') == 'full' else 'Nur Alben'}: {'erfolgreich' if ok else s.get('result') or 'unbekannt'}",
                            [] if ok else [f"Lauf endete mit «{s.get('result') or '?'}»"] + (s.get("log") or [])[-3:],
                            s.get("log") or [], "zeitplan" if s.get("trigger") == "zeitplan" else "von Hand")
                with JOBS.lock:
                    JOBS.cfg["seen"]["creator"] = fin
                    JOBS._save()
                if ok and "smarttags" in JOBS.jobs:  # neue Fotos in den Alben: Smart-Tags gleich nachziehen (C3)
                    JOBS.run_now("smarttags", "Album Creator")
        time.sleep(JOBS_POLL_SEC)


def jobs_state():
    return JOBS.status({"creator": CREATOR_ST})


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
                                 "bitte Passwort neu eingeben oder „Passwort entfernen“ wählen") from e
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
DEF_TYPES = ("person", "object", "place", "period", "folder", "combo")  # Objekt (Smart Search) folgt später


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
    if typ == "person" and not pos:
        raise ValueError("Typ Person: mindestens eine Person (Gesicht aus Immich) wählen")
    if typ == "folder" and not any("folder" in n and not neg for n, neg in leaves):
        raise ValueError("Typ Ordner: einen Ordner wählen")
    miss = rule_missing(tree) if any(rule_refs(tree).values()) else []
    if miss:
        raise ValueError(" · ".join(miss))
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
    return {
        "name": name,
        "type": typ,
        "description": (p.get("description") or "").strip(),
        **clean_formula(p, typ),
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
            raise ValueError("Das Album fehlt in Immich – zuerst „Album neu anlegen“")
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
            d["lastWarning"] = "Der öffentliche Link hatte ein Passwort – bitte unter „Bearbeiten“ neu einrichten"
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
    owner, lid = link_owners(), {}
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
                     overview=f"{OVERVIEW_URL}/s/{urllib.parse.quote(code)}")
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


def album_days(album_id, frm="", to=""):
    """Aufrufe eines Albums pro Tag (alle seine Links), neueste zuerst, optional von/bis; wer: Person bzw. «Allgemein» mit Anzahl."""
    album_id = check_id(album_id)
    frm, to = check_date(frm, "von"), check_date(to, "bis")
    if frm and to and frm > to:
        raise ValueError("«von» liegt nach «bis»")
    codes, names, v = known_codes(), load_rcpt(), load_views()
    views, last, since, days = 0, "", "", {}
    for x in api("GET", "/shared-links"):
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


def album_links(fresh=False):
    """Alle gültigen Album-Links in Immich als {slug, name, id, albumId, thumb, count, start, end}
    – kurz zwischengespeichert, damit der öffentliche Port Immich nicht bei jedem Aufruf abfragt."""
    if fresh or time.time() - _links_cache["at"] > 60:
        out, objs, today = [], [], datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        pend = load_valid()  # gesperrt bis «Gültig ab»: mit "from", die Übersicht zeigt sie ausgegraut
        # Anzahl, Zeitraum und Titelbild liefert nur /albums (in /shared-links fehlen sie)
        info = {a["id"]: a for q in ("", "?shared=true") for a in api("GET", "/albums" + q)}
        for x in api("GET", "/shared-links"):
            album = x.get("album") or {}
            album = dict(album, **info.get(album.get("id"), {}))
            frm = (pend.get(x["id"]) or {}).get("from", "")
            live = frm or not (x.get("expiresAt") and x["expiresAt"] < today)
            if x.get("type") == "ALBUM" and x.get("slug") and album and live:
                out.append({"slug": x["slug"], "name": album.get("albumName") or x.get("description") or x["slug"],
                            "id": x["id"], "albumId": album.get("id", ""), "dl": bool(x.get("allowDownload")), "from": frm,
                            "password": bool(x.get("password")), "thumb": album.get("albumThumbnailAssetId") or "", "count": album.get("assetCount") or 0,
                            "start": (album.get("startDate") or "")[:10], "end": (album.get("endDate") or "")[:10]})
            elif x.get("type") == "INDIVIDUAL" and x.get("slug") and live:
                assets = [a for a in x.get("assets") or [] if not a.get("isTrashed")]
                if assets:
                    first = assets[0]
                    objs.append({"slug": x["slug"], "id": x["id"], "from": frm, "name": x.get("description") or first.get("originalFileName") or x["slug"],
                                 "password": bool(x.get("password")), "thumb": first["id"], "count": len(assets),
                                 "ids": [a["id"] for a in assets], "videos": [a["id"] for a in assets if a.get("type") == "VIDEO"],
                                 "type": first.get("type") or "IMAGE", "duration": first.get("duration") or "",
                                 "date": (first.get("localDateTime") or first.get("fileCreatedAt") or "")[:10]})
        _links_cache.update(at=time.time(), links=out, objects=objs)
    return _links_cache["links"]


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
    if c is None:
        return None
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
            raise ValueError("Unbekannte Immich-Person")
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
        if (d.get("type") or "person") != "person" or r["person"] not in (d.get("people") or []):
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


def set_pic(code, person="", asset=""):
    """Profilbild einer Person: Titelbild einer Immich-Person (verknüpft sie auch, falls noch keine verknüpft ist)
    oder ein eigenes Foto; beides leer = Bild entfernen. Seit 1.0.109 löst ein Foto die Verknüpfung nicht mehr."""
    if code not in known_codes():
        raise ValueError("Unbekannte Person")
    pics = load_pics()
    if person:
        if check_id(person) not in known_people():
            raise ValueError("Unbekannte Immich-Person")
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
    # Codes dürfen „-“ enthalten: Links eines längeren Codes mit gleichem Anfang nicht mitnehmen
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
    keep = ("running", "mode", "phase", "started", "finished", "result", "trigger")
    # schedule fehlt bei einem Album Creator ohne /schedule (server.py vor 17.11.2026): Panel zeigt dann den Hinweis
    return {"configured": True, **{k: s.get(k) for k in keep}, "schedule": s.get("schedule"), "log": (s.get("log") or [])[-15:]}


def trigger_run(mode):
    if mode not in ("albums", "full"):
        raise ValueError("Modus: albums oder full")
    r = trigger("POST", f"/run?mode={mode}")
    act(f"Album Creator gestartet ({'Scan + Alben' if mode == 'full' else 'nur Alben'})")
    return r


def trigger_schedule(minutes, mode):
    """Zeitplan des Album Creators setzen (0 = aus); gespeichert wird im Album Creator selbst."""
    if isinstance(minutes, bool) or not isinstance(minutes, int) or not 0 <= minutes <= 7 * 24 * 60:
        raise ValueError("Zeitplan: Minuten von 0 bis 10080")
    if mode not in ("albums", "full"):
        raise ValueError("Modus: albums oder full")
    try:
        r = trigger("POST", "/schedule", {"minutes": minutes, "mode": mode})
    except ValueError as e:
        if "(404)" in str(e):
            raise ValueError("Der Album Creator kennt den Zeitplan noch nicht: den Album Creator aktualisieren (neuere Version mit Zeitplan nötig) "
                             "und den Container immich-album-creator neu starten.") from e
        raise
    act("Album-Creator-Zeitplan: " + (f"alle {minutes} min, {'Scan + Alben' if mode == 'full' else 'nur Alben'}" if minutes else "aus"))
    return r


slugify = gallery.slugify


def person_label(code, c, names):
    """Anzeigename einer Person: eigener Name, sonst „Person - X“ aus dem Albumtitel, sonst erster Albumtitel."""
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
    """Fotos eines Albums, die in eine Vorschau dürfen: wie die Galerie ohne Papierkorb und gesperrten Ordner, ohne Tag „nicht-öffentlich“."""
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
            "pageFooter": page_footer(), "pageFooterDefault": FOOTER_DEFAULT}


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
    """Knopf „Neues Vorschaubild“: neue Zufallsauswahl für einen Link."""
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


WAIT_PAGE = """<!doctype html><html lang="{lang}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow">
<title>{title}</title><style>
body{{margin:0;min-height:100vh;display:grid;place-items:center;font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;
background:#f5f6f8;color:#1f2933}}main{{max-width:28rem;margin:1.5rem;padding:2rem 2.2rem;background:#fff;border-radius:14px;
box-shadow:0 2px 14px rgba(0,0,0,.08);text-align:center}}h1{{font-size:1.25rem;margin:0 0 .6rem}}p{{margin:0;color:#52606d}}
@media(prefers-color-scheme:dark){{body{{background:#111;color:#e5e5e5}}main{{background:#1d1d1d}}p{{color:#9ca3af}}}}
</style></head><body><main><h1>{title}</h1><p>{text}</p></main></body></html>"""
# Umami auf jeder Hinweisseite (Vorlage Kap. 7): kein Auto-Track; Aufruf mit maskiertem Pfad (/share/ oder /s/ aus data-k,
# nie Key/Slug/Code), Referrer leer, dazu Ereignis «Hinweis» mit grund aus data-g. saWait gilt für jedes Senden, auch fürs
# Ereignis (sonst stünde die echte Adresse drin). Ein Skript für alle Fälle, also ein Hash in der CSP
WAIT_JS = """window.saWait=(k,p)=>{if(p){p.url='/'+(document.documentElement.dataset.k||'s')+'/';p.referrer=''}return p};
addEventListener('load',()=>{const g=document.documentElement.dataset.g;if(window.umami&&g){umami.track();umami.track('Hinweis',{grund:g})}});"""
WAIT_CSP = ("default-src 'none'; style-src 'unsafe-inline'; script-src " + UMAMI_ORIGIN
            + f" 'sha256-{base64.b64encode(hashlib.sha256(WAIT_JS.encode()).digest()).decode()}'; connect-src " + (UMAMI_ORIGIN or "'none'"))
HINT_GRUENDE = ("ungueltig", "abgelaufen", "nicht-aktiv", "noch-nicht", "passwort", "basis")


def is_hint_page(parts):
    """Seite, die ein Mensch öffnet (Basis /s/, Übersicht, Album darunter, Warte-Seite): dort meldet Umami; Bilder, Skripte nicht."""
    return (parts == ["s"] or parts[:1] == ["s"] and (len(parts) == 2 or (len(parts) == 3 and parts[2] not in (PIC_PATH, OG_PATH)))
            or (len(parts) == 3 and parts[:2] == ["og", "wait"]))


def hint_html(page, grund, kind="s"):
    """Hinweisseite mit Umami (nur mit UMAMI_LINKS_ID): Skript in den Kopf, Präfix und Grund als data-k/data-g an <html>."""
    if not UMAMI_LINKS:
        return page
    assert grund in HINT_GRUENDE, grund
    um = f"<script>{WAIT_JS}</script>" + umami_tag(UMAMI_LINKS, tag=UMAMI_TAG_LINKS, auto_track="false", before_send="saWait")
    page = page.replace("</head>", um + "</head>", 1)
    return page.replace("<html ", f'<html data-k="{"share" if kind == "share" else "s"}" data-g="{grund}" ', 1)
MONTHS_EN = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def wait_page(frm, lang, kind="s"):
    """Hinweis für frühe Besucher eines Links mit «Gültig ab» (Entscheid 39). kind: share (Key) oder s (Slug), nur für Umami."""
    if lang == "en":
        d = f"{int(frm[8:10])} {MONTHS_EN[int(frm[5:7]) - 1]} {frm[:4]}"
        page = WAIT_PAGE.format(lang="en", title="Not yet valid", text=f"This link is valid from {d}.")
    else:
        page = WAIT_PAGE.format(lang="de", title="Noch nicht gültig", text=f"Dieser Link ist ab {de_date(frm)} gültig.")
    return hint_html(page, "noch-nicht", kind)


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


def new_link(album_id, code="", allow_download=False, opts=None):
    """Neuer Link für ein Album – mit Person (erscheint auf ihrer Übersicht) oder ohne (/share/<key>)."""
    opts = {"allowDownload": allow_download} if opts is None else opts
    if code:
        return share_album(code, album_id, opts=opts)
    album = api("GET", f"/albums/{check_id(album_id)}")
    body = link_options(opts)
    frm = body.get("_validFrom", "")
    r = post_link({"type": "ALBUM", "albumId": album["id"], **body, "description": album.get("albumName", "")})
    album_links(fresh=True)
    act(f"Link für '{album.get('albumName', '')}' erstellt (Allgemein){valid_note(frm)}")
    return {"url": link_ref(r)["url"], "new": True}


def new_links(album_id, codes, without_person=False, opts=None):
    """Je einen Link für mehrere Personen (wer schon einen hat, behält ihn), optional einen ohne Person."""
    if not isinstance(codes, list) or not all(isinstance(c, str) for c in codes):
        raise ValueError("codes: Liste von Codes")
    codes = list(dict.fromkeys(codes))
    if not codes and not without_person:
        raise ValueError("Keine Person gewählt")
    opts = opts or {}
    link_options(opts)  # erst prüfen, dann anlegen
    known = known_codes()
    if any(c not in known for c in codes):
        raise ValueError("Unbekannte Person")
    out = [dict(share_album(c, album_id, opts=opts), code=c) for c in codes]
    if without_person:
        out.append(dict(new_link(album_id, opts=opts), code=""))
    kick_previews()
    return {"links": out, "created": sum(x["new"] for x in out), "existing": sum(not x["new"] for x in out)}


def assign_link(link_id, code):
    """Link ohne Person einer Person zuweisen: Er bekommt die Adresse <Code>-<album>, die alte gilt nicht mehr."""
    codes = known_codes()
    if code not in codes:
        raise ValueError("Unbekannte Person")
    x = next((x for x in api("GET", "/shared-links") if x["id"] == link_id), None)
    if not x:
        raise ValueError("Link nicht gefunden")
    slug = x.get("slug") or ""
    if slug and (slug_code(slug, codes) or slug in created_slugs()):
        raise ValueError("Dieser Link gehört schon einer Person oder einem Smart Album")
    album = api("GET", f"/albums/{(x.get('album') or {}).get('id') or x['albumId']}")
    links = album_links(fresh=True)
    if any(y["albumId"] == album["id"] and slug_code(y["slug"], codes) == code for y in links):
        raise ValueError("Diese Person hat schon einen Link für dieses Album")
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
    albums = {a["id"]: {"id": a["id"], "name": a.get("albumName", ""), "count": a.get("assetCount", 0)}
              for q in ("", "?shared=true") for a in api("GET", "/albums" + q)}
    ic = GALLERY.icon()
    return {"config": {k: cfg[k] for k in gallery.DEFAULTS}, "url": GALLERY_URL, "immich": PUBLIC_URL, "status": GALLERY.status(),
            "icon": ic[2] if ic else "",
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
    index, names, links = known_codes(), load_rcpt(), album_links(fresh=True)
    backfill_created(index, names)
    created, by_slug = created_slugs(), {x["slug"]: x for x in links}
    pics, out, by_name = load_pics(), [], {}
    persons, views, all_links = load_persons(), load_views(), api("GET", "/shared-links")
    ids_of = {}  # Links pro Person, für «Zuletzt aktiv»
    for x in all_links:
        if x.get("slug"):
            ids_of.setdefault(slug_code(x["slug"], index), []).append(x["id"])
    for x in list_people():  # Vorschlag: Immich-Person mit genau demselben Namen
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
        out.append({"code": code, "name": names.get(code, ""), "overview": f"{OVERVIEW_URL}/s/{urllib.parse.quote(code)}",
                    "new": bool(NEW_CODE.fullmatch(code)), "label": label, "albums": albums,
                    "pic": pic_url(pic), "person": rec.get("person", ""), "asset": pic.get("asset", ""),
                    "picPerson": pic.get("person", ""), "email": rec.get("email", ""), "phone": rec.get("phone", ""),
                    "pw": rec.get("pw", ""), "birth": rec.get("birth", ""), "rel": rec.get("rel") or {}, "sa": rec.get("sa", ""),
                    "off": off.get("since", ""), "last": last, "created": rec.get("created", ""),
                    "first": rec.get("first", ""), "lastName": rec.get("last", ""), "group": bool(rec.get("group")),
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
    alb = {}
    for q in ("", "?shared=true"):
        for a in api("GET", "/albums" + q):
            alb.setdefault(a["id"], dict(a, own=q == ""))
    try:
        unames = {u["id"]: u.get("name") or "" for u in api("GET", "/users")}
    except ImmichError:
        unames = {}

    def owner_name(a):
        """Besitzer (1.0.100): v3 nur in albumUsers mit role owner; älter als Feld owner; sonst ownerId."""
        u = next((x.get("user") or {} for x in a.get("albumUsers", []) if x.get("role") == "owner"), None) or a.get("owner") or {}
        return u.get("name") or unames.get(u.get("id") or a.get("ownerId") or "", "")
    mine = [{"id": a["id"], "name": a.get("albumName", ""), "count": a.get("assetCount", 0),
             "start": (a.get("startDate") or "")[:10], "end": (a.get("endDate") or "")[:10], "own": a["own"],
             "owner": owner_name(a),
             "thumb": a.get("albumThumbnailAssetId") or "", "links": per_album.get(a["id"], [0, 0, 0, 0])[0], "download": per_album.get(a["id"], [0, 0, 0, 0])[1],
             "invalid": per_album.get(a["id"], [0, 0, 0, 0])[2], "pw": per_album.get(a["id"], [0, 0, 0, 0])[3]}
            for a in alb.values()]
    srcs = source_list()  # Quellen (1.0.144): pro Album, sobald berechnet; Liste nur bei mehr als einer
    per_src = album_sources({a["id"]: album_stand(a) for a in alb.values()}) if len(srcs) > 1 else {}
    for x in mine:
        if x["id"] in per_src:
            x["sources"] = per_src[x["id"]]
    mine.sort(key=lambda x: x["name"].lower(), reverse=True)
    # Stillgelegte Codes (1.0.101): grau in der Personen-Liste, ohne Alben und ohne Aktionen
    rn = load_json_file(RETIRED_NAMES_FILE)
    retired = [{"code": c, "label": rn.get(c) or names.get(c) or c[:3] + "…", "pic": pic_url(pics.get(c, {}))}
               for c in dict.fromkeys(load_retired())]
    return {"people": out, "retired": retired, "albums": mine, "previews": preview_status(all_links),
            "links": {"total": len(all_links), "download": sum(bool(x.get("allowDownload")) for x in all_links)},
            "searchAlbums": sorted(load_search_albums()),  # Badge «Suche» (1.0.127)
            "sources": [{"id": x["id"], "name": x["name"]} for x in srcs] if len(srcs) > 1 else [],
            "sourcesPending": _src_job["running"]}


def share_album(code, album_id, allow_download=False, opts=None, links=None):
    """Immich-Album mit einer Person teilen: Link <Code>-<album-slug>, erscheint auf ihrer Übersicht.
    links (1.0.144, Sammelaktion): schon geladene Linkliste, wird lokal nachgeführt; dann ohne Protokolleintrag."""
    if code not in known_codes():
        raise ValueError("Unbekannte Person")
    rec = person_rec(code)
    if rec.get("off"):
        raise ValueError(f"'{person_name(code)}' ist deaktiviert – zuerst reaktivieren")
    album = api("GET", f"/albums/{check_id(album_id)}")
    bulk = links is not None
    links = links if bulk else album_links(fresh=True)
    same = next((x for x in links if x["albumId"] == album["id"] and x["slug"].startswith(code + "-")), None)
    if same:
        return {"url": f"{SHARE_URL}/s/{urllib.parse.quote(same['slug'])}", "new": False}
    slug = new_slug(code, album.get("albumName", ""), links)
    opts = {"allowDownload": allow_download} if opts is None else dict(opts)
    if rec.get("pw"):  # Passwort der Person gilt für alle ihre Links (1.0.109)
        opts["password"] = rec["pw"]
    body = link_options(opts)
    frm = body.get("_validFrom", "")
    post_link({"type": "ALBUM", "albumId": album["id"], "slug": slug, **body, "description": album.get("albumName", "")})
    if bulk:
        links.append({"slug": slug, "albumId": album["id"], "name": album.get("albumName", "")})
        return {"url": f"{SHARE_URL}/s/{urllib.parse.quote(slug)}", "new": True}
    album_links(fresh=True)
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
    return {"url": link["url"], "new": link["new"], "overview": f"{OVERVIEW_URL}/s/{urllib.parse.quote(code)}"}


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
    alb = {}
    for q in ("", "?shared=true"):
        for a in api("GET", "/albums" + q):
            alb.setdefault(a["id"], album_stand(a))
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


def start_tag_rule(rid):
    """«Jetzt taggen» und nach dem Speichern: über den Job, damit nie zwei Läufe gleichzeitig taggen."""
    _stag_running.add(rid)
    _stag_only.add(rid)
    JOBS.run_now("smarttags", "von Hand")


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
    if added and defs_use_tags():  # Smart-Alben mit Baustein Tag gleich nachziehen (C5)
        running.update(sync_ids())
        JOBS.run_now("sync", "Smart-Tags")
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
    """Viele Alben mit einer Person teilen, im Hintergrund (bei 100+ Alben länger als der Proxy wartet).
    Lädt die Linkliste einmal; bestehende Links der Person werden übersprungen, Fehler einzeln gemeldet."""
    with _sh_lock:
        if _sh_job["running"]:
            raise ValueError("Läuft bereits")
        _sh_job.update(running=True, code=code, total=len(album_ids), done=0, created=0, skipped=0, errors=[])

    def run():
        names = []
        try:
            links = album_links(fresh=True)
            title = {}
            for q in ("", "?shared=true"):
                for a in api("GET", "/albums" + q):
                    title.setdefault(a["id"], a.get("albumName") or "")
            for aid in album_ids:
                try:
                    r = share_album(code, aid, opts=opts, links=links)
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
            log(f"Für Person freigeben: {e}")
        finally:
            try:
                album_links(fresh=True)
                if names:
                    who = load_rcpt().get(code) or code[:3] + "…"
                    act(f"{len(names)} Links erstellt für '{who}' ({_sh_job['skipped']} übersprungen): {name_list(names)}",
                        load_rcpt().get(code) or "")
                    kick_previews()
            except Exception as e:  # noqa: BLE001
                log(f"Für Person freigeben (Abschluss): {e}")
            _sh_job["running"] = False
    threading.Thread(target=run, daemon=True).start()
    return dict(_sh_job, errors=[])


def unshare(link_id):
    """Link löschen – nicht die von Smart Albums und Übernahmen (sonst fiele die Übersicht des Codes weg
    bzw. das Smart Album legte ihn wieder an; dafür „Code stilllegen“ oder das Smart Album bearbeiten)."""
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


def immich_links(views, codes, names, now):
    """Quelle «Immich»: alle Links in Immich, auch die für einzelne Fotos (INDIVIDUAL)."""
    links, owner, rows, pend, offs = api("GET", "/shared-links"), link_owners(), [], load_valid(), load_off()
    gal = {g.get("id") for g in GALLERY.config()["links"].values()}
    acount = {a["id"]: a.get("assetCount") or 0 for a in api("GET", "/albums")} if any(x.get("album") for x in links) else {}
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

# Fremde Quellen (docs/shares-api.md): die anderen Marken aus family.json, GET <url>/api/internal/shares mit
# Authorization: Bearer SHARES_API_KEY. Nicht erreichbar, 401 oder 404 = Quelle ausgegraut, kein Fehler auf der Seite.
FOREIGN_SOURCES = ("mosaik", "collage", "timelapse", "reels", "puzzle")  # Puzzle seit 1.0.126
SHARES_API_KEY = os.environ.get("SHARES_API_KEY", "").strip()
SHARES_ON = bool(SHARES_API_KEY and FAMILY_ON)  # fremde Links brauchen Schlüssel und family.json (Adressen der Marken)
SHARES_TIMEOUT = 4
SHARE_ID_RE = re.compile(r"[A-Za-z0-9._~-]{1,100}")


def _http_url(v):
    return v if isinstance(v, str) and re.match(r"^https?://[^\s\"'<>]+$", v) else ""


def fetch_brand(svc):
    """Antwort einer Marke ganz holen (shares, dazu works und storage für die Statistik, Entscheid 91);
    None, wenn die Quelle nicht antwortet oder keine Linkliste liefert."""
    req = urllib.request.Request(svc["url"] + "/api/internal/shares",
                                 headers={"Authorization": f"Bearer {SHARES_API_KEY}", "Accept": "application/json"})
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
    SHARES_API_KEY; ohne Schlüssel wird nichts geholt und die Marke bleibt ausgegraut. Ohne FAMILY_ID: keine Marken."""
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
    """Links der anderen Marken, parallel geholt. Liefert (Zeilen, {Quelle: {label, ok}})."""
    return foreign_rows(fetch_brands(), views, now)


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
BRAND_LABELS = {"smart": "Smart-Album", "mosaik": "Mosaik", "collage": "Collage", "reels": "Reels", "timelapse": "Face-Timelapse", "puzzle": "Puzzle"}
# Marken, deren Zahlen die Statistik mitzeigt (Komma-Liste, z.B. «mosaik,collage»); gesetzt und leer = nur Smart, nicht gesetzt = alle
# bekannten Marken. Wirkt nur mit fremden Links (SHARES_API_KEY und Familie), ohne sie zeigt die Statistik immer nur Smart.
STATS_BRANDS = [k for k in (x.strip().lower() for x in os.environ.get("STATS_BRANDS", ",".join(FOREIGN_SOURCES)).split(",")) if k in FOREIGN_SOURCES]
STORAGE_TTL = 3600  # Speicher höchstens einmal pro Stunde neu zählen (Entscheid 91)
STORAGE_SKIP = {"import"}  # alter Export früherer Versionen, keine Daten von Smart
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


def brand_storage(raw):
    """storage einer Marke prüfen; None, wenn es fehlt oder unbrauchbar ist."""
    if not isinstance(raw, dict) or stat_int(raw.get("bytes")) is None:
        return None
    m = raw.get("measured")
    return {"bytes": raw["bytes"], "files": stat_int(raw.get("files")),
            "measured": m if isinstance(m, str) and parse_exp(m) is not None else ""}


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
    got = [g for g in fetch_brands() if g[0]["id"] in STATS_BRANDS]
    rows, _ = foreign_rows(got, views, now)  # speichert auch die Likes der Marken (Entscheid 79)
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
        brands.append({"key": key, "label": BRAND_LABELS.get(key, s["name"]), "ok": data is not None,
                       "works": w is not None, "storage": st is not None, "downloads": has_dl})
    return {"today": local_today(), "keep": VIEW_DAYS_KEEP, "brands": brands, "works": works, "storage": storage, "links": links}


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
                                 headers={"Authorization": f"Bearer {SHARES_API_KEY}", "Accept": "application/json"})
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
                                 headers={"Authorization": f"Bearer {SHARES_API_KEY}", "Accept": "application/json",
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
    for key, src in LINK_SOURCES.items():
        for r in src["collect"](views, codes, names, now):
            r.setdefault("actions", [])
            rows.append(dict(r, source=src["label"], sourceKey=key))
    foreign, sources = foreign_links(views, now)
    rows += foreign
    rows.sort(key=lambda r: (r["days"] is None, r["days"] or 0, r["what"].lower()))
    lk = load_likes()
    ov_codes = {k[5:] for k in list(views) + list(lk) if k.startswith("code:")}
    overviews = [{"code": c, "person": person_label(c, codes[c], names), "views": (views.get("code:" + c) or {}).get("views", 0),
                  "lastView": (views.get("code:" + c) or {}).get("last", ""),
                  "likes": len((lk.get("code:" + c) or {}).get("likers") or [])} for c in ov_codes if c in codes]
    return {"links": rows, "views": bool(views), "overviews": sorted(overviews, key=lambda o: -o["views"]),
            "sources": dict({"immich": {"label": "Immich", "ok": True}}, **sources)}


def find_link(link_id):
    check_id(link_id)
    x = next((x for x in api("GET", "/shared-links") if x["id"] == link_id), None)
    if not x:
        raise ValueError("Link nicht gefunden")
    return x


def share_bulk(album_ids, action, b):
    """Sammelaktion für ausgewählte Alben in Freigaben (1.0.100): alle Links dieser Alben.
    download: im Hintergrund wie «bei allen» (Status über GET /api/share/download); expiry: um days verlängern oder unbegrenzt."""
    if not (isinstance(album_ids, list) and album_ids and all(isinstance(i, str) for i in album_ids)):
        raise ValueError("albums: Liste von Album-IDs")
    if action == "share":  # 1.0.144 (TQ7): alle gewählten Alben mit einer Person teilen, im Hintergrund
        code = b.get("code") if isinstance(b.get("code"), str) else ""
        if code not in known_codes():
            raise ValueError("Unbekannte Person")
        if person_rec(code).get("off"):
            raise ValueError(f"'{person_name(code)}' ist deaktiviert – zuerst reaktivieren")
        opts, exp, days = {"allowDownload": bool(b.get("allowDownload"))}, b.get("expiresAt") or "", b.get("days")
        if days:
            if not isinstance(days, int) or isinstance(days, bool) or not 0 < days <= 3650:
                raise ValueError("days: 1 bis 3650")
            exp = (date.today() + timedelta(days=days)).isoformat()
        if exp:
            opts["expiresAt"] = exp
        link_options(opts)  # erst prüfen, dann anlegen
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


def new_asset_links(asset_ids, codes, without_person=False, opts=None, title=""):
    """Links für einzelne Fotos und Filme (INDIVIDUAL): je Person einer mit Adresse <Code>-<titel>, optional einer ohne Person.
    Kein Ablaufdatum angegeben (Feld fehlt): nach 30 Tagen; leer = unbegrenzt."""
    opts = dict(opts or {})
    if "expiresAt" not in opts:
        opts["expiresAt"] = (datetime.now() + timedelta(days=OBJECT_DAYS)).strftime("%Y-%m-%d")
    if not isinstance(asset_ids, list) or not asset_ids or len(asset_ids) > 1000:
        raise ValueError("assetIds: Liste mit 1 bis 1000 IDs")
    asset_ids = list(dict.fromkeys(check_id(i) for i in asset_ids))
    if not isinstance(codes, list) or not all(isinstance(c, str) for c in codes):
        raise ValueError("codes: Liste von Codes")
    codes = list(dict.fromkeys(codes))
    if not codes and not without_person:
        raise ValueError("Keine Person gewählt")
    body = link_options(opts)
    known = known_codes()
    if any(c not in known for c in codes):
        raise ValueError("Unbekannte Person")
    if not title:
        title = (api("GET", f"/assets/{asset_ids[0]}").get("originalFileName") or "Foto") if len(asset_ids) == 1 else f"{len(asset_ids)} Dateien"
    title = str(title)[:120]
    taken = [{"slug": x.get("slug")} for x in api("GET", "/shared-links")]
    out = []
    for c in codes + ([""] if without_person else []):
        post = {"type": "INDIVIDUAL", "assetIds": asset_ids, **body, "description": title}
        if c:
            post["slug"] = new_slug(c, title.rsplit(".", 1)[0], taken)
            taken.append({"slug": post["slug"]})
        out.append({"url": link_ref(post_link(post))["url"], "code": c, "new": True})
    act(f"Link für einzelne Dateien '{title}' ({len(asset_ids)}) erstellt für "
        + ", ".join(load_rcpt().get(c) or c[:3] + "…" if c else "Allgemein" for c in codes + ([""] if without_person else []))
        + valid_note(body.get("_validFrom", "")))
    album_links(fresh=True)
    kick_previews()
    return {"links": out, "created": len(out), "existing": 0}


def create_links(b):
    opts = {k: b.get(k) for k in ("allowDownload", "showMetadata", "expiresAt", "password", "validFrom") if k in b}
    if b.get("assetIds") is not None:
        return new_asset_links(b.get("assetIds"), b.get("codes") or [], bool(b.get("withoutPerson")), opts, b.get("title") or "")
    return new_links(b.get("albumId"), b.get("codes") or [], bool(b.get("withoutPerson")), opts)


def assign_any(link_id, code):
    """Link ohne Person einer Person zuweisen; Album-Links wie unter Teilen, Foto-Links bekommen <Code>-<titel>."""
    x = find_link(link_id)
    if link_managed(x):
        raise ValueError("Diesen Link verwaltet ein Smart-Album, eine Übernahme oder die Galerie")
    if (x.get("type") or "ALBUM") == "ALBUM":
        return assign_link(link_id, code)
    codes = known_codes()
    if code not in codes:
        raise ValueError("Unbekannte Person")
    if x.get("slug") and slug_code(x["slug"], codes):
        raise ValueError("Dieser Link gehört schon einer Person")
    assets = x.get("assets") or []
    title = (x.get("description") or (assets[0].get("originalFileName") if len(assets) == 1 else "") or "foto").rsplit(".", 1)[0]
    slug = new_slug(code, title, [{"slug": y.get("slug")} for y in api("GET", "/shared-links")])
    api("PATCH", f"/shared-links/{link_id}", {"slug": slug})
    album_links(fresh=True)
    act(f"Foto-Link '{title}' zugewiesen an '{load_rcpt().get(code) or code[:3] + '…'}'", load_rcpt().get(code) or "")
    return {"url": f"{SHARE_URL}/s/{urllib.parse.quote(slug)}"}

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


def new_person(name="", first="", last="", group=False, greet="", email="", into=""):
    """Neue Person: zufälliger Code mit festem Präfix (NPM leitet das Muster weiter).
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
    code = "sa" + "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(16))
    names[code] = name
    save_rcpt(names)
    update_person(code, created=datetime.now().astimezone().isoformat(timespec="seconds"), first=first or None, last=last or None,
                  group=True if group else None, greet=(greet or None) if group else None, email=email or None)
    act(f"Neue {'Gruppe' if group else 'Person'} '{name}' angelegt", name)
    if into:
        person_members(into, (person_rec(into).get("members") or []) + [code])
    return {"code": code, "overview": f"{OVERVIEW_URL}/s/{code}"}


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
# Umami (data-before-send): nur der Pfad der Marke, nie der Code, auch nicht im Referrer
OVERVIEW_THEME_JS = """let t;try{t=localStorage.getItem('albenTheme')}catch(e){}
document.documentElement.dataset.theme=t==='dark'?'dark':'light';
window.saUmami=(k,p)=>{if(p){p.url='/s/';const r=p.referrer||'',i=Math.max(r.indexOf('/s/'),r.indexOf('/share/'));if(i>=0)p.referrer=r.slice(0,r.indexOf('/',i+1)+1)}return p};"""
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
send('POST',JSON.stringify({on})).then(j=>{n=j.likes;on=j.liked;draw()}).catch(()=>{[n,on]=o;draw()})}})();"""
OVERVIEW_CSP = ("default-src 'none'; style-src 'unsafe-inline'; img-src {origin} 'self'; script-src "
                + (f"{UMAMI_ORIGIN} " if UMAMI_LINKS else "")
                + " ".join(f"'sha256-{base64.b64encode(hashlib.sha256(s.encode()).digest()).decode()}'"
                           for s in (OVERVIEW_THEME_JS, OVERVIEW_JS, OVERVIEW_LIKE_JS))
                + "; connect-src 'self'" + (f" {UMAMI_ORIGIN}" if UMAMI_LINKS else ""))
# Dunkel wie Puzzle (Entscheid 82): Hintergrund #16191b, Leiste rgba(20,22,24,.6), Rand rgba(255,255,255,.3), Links der Fusszeile #ccc
OVERVIEW_DARK = ("--bg:#16191b;--fg:#e5e5e5;--mut:#9ca3af;--pri:#adcbfa;--soft:#25292c;--row:#1c1f21;--line:#2f3336;--ph:#2a2e31;"
                 "--bar:rgba(20,22,24,.6);--edge:rgba(255,255,255,.3);--ftl:#ccc")
# Hell/Dunkel-Knopf: Tooltip und aria-label zeigen, wohin er schaltet
THEME_TEXT = {"de": ("Dunkel", "Hell"), "en": ("Dark", "Light")}
OVERVIEW = """<!doctype html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex, nofollow">
<title>{title}</title>{og}<link rel="icon" href="{base}/favicon-144.png"><script>{theme}</script>{umami}<style>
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
.me{{display:flex;align-items:center;gap:18px;padding:20px 0 0}}.me span{{font-size:26px;font-weight:600;line-height:1.2;word-break:break-word}}
.me img{{display:block;flex:none;width:96px;height:96px;border-radius:50%;object-fit:cover;background:var(--ph)}}
@media (max-width:640px){{.me{{padding-top:14px;gap:14px}}.me img{{width:72px;height:72px}}.me span{{font-size:21px}}}}
</style></head><body class="list"><header><img src="{base}/favicon-144.png" alt=""><b>immich</b><div id="tools">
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
            a = f'<a href="{base}/s/{s}" data-umami-event="Datei" data-umami-event-album="{html.escape(t)}">'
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
    """Übersicht einer Person: ihre Alben, darunter die einzeln geteilten Fotos und Filme."""
    objs = code_objects(code) if objs is None else objs
    meta, base, items = {x["slug"]: x for x in album_links()}, html.escape(SHARE_URL), []
    for t, slug in albums:
        m, s = meta.get(slug, {}), urllib.parse.quote(slug)
        img = (f'<img loading="lazy" alt="" src="{base}/api/assets/{urllib.parse.quote(m["thumb"])}/thumbnail?slug={s}">'
               if m.get("thumb") and not m.get("password") else '<span class="ph">🔒</span>' if m.get("password") else '<span class="ph">–</span>')
        de = lambda d: f"{d[8:10]}.{d[5:7]}.{d[:4]}" if d else ""  # noqa: E731
        num = lambda d: d.replace("-", "")  # noqa: E731
        cnt = m.get("count") or 0
        label = f"{cnt:,}".replace(",", "'") + (" Element" if cnt == 1 else " Elemente")
        a = f'<a href="{base}/s/{s}" data-umami-event="Album" data-umami-event-album="{html.escape(t)}">'
        if m.get("from"):  # gesperrt bis «Gültig ab»: ausgegraut, ohne Link und ohne Bild (Entscheid 39)
            a, img, label = '<a class="wait" aria-disabled="true">', '<span class="ph">–</span>', f"ab {de_date(m['from'])}"
        items.append(f'<li data-t="{html.escape(t)}" data-n="{cnt}" data-e="{num(m.get("end", ""))}" '
                     f'data-s="{num(m.get("start", ""))}">{a}{img}<span class="t">{html.escape(t)}</span>'
                     f'<span class="d">{date_range(m.get("start"), m.get("end"))}</span><span class="c">{label}</span>'
                     f'<span class="e">{de(m.get("end", ""))}</span><span class="o">{de(m.get("start", ""))}</span></a></li>')
    # Bild der Person (unter „Personen“ gewählt) über dem Titel, rechts daneben ihr Name;
    # das Bild kommt über diesen Port, nicht über Immich
    pic, name = load_pics().get(code, {}), overview_name(code, albums)
    img = f'<img alt="" src="/s/{urllib.parse.quote(code)}/{PIC_PATH}">' if pic_url(pic) else ""
    me = f'<div class="me">{img}<span>{html.escape(name)}</span></div>' if img or name else ""
    objects = (f'<section id="obs"><h2>Einzelne Dateien ({len(objs)})</h2><ul id="ob">{"".join(object_items(objs, base))}</ul></section>'
               if objs else "")
    return OVERVIEW.format(title=f"Alben ({len(albums)})", og=overview_og(code, albums, name, len(objs)), base=base, items="".join(items),
                           objects=objects, script=OVERVIEW_JS, me=me, like=OVERVIEW_LIKE_JS,
                           likes=overview_likes(code)["likes"], footer=footer_html(lang),
                           **dict(zip(("lk0", "lk1", "lkn"), LIKE_TEXT.get(lang, LIKE_TEXT["de"]))),
                           **dict(zip(("tmd", "tml"), THEME_TEXT.get(lang, THEME_TEXT["de"]))),
                           theme=OVERVIEW_THEME_JS, dark=OVERVIEW_DARK, umami=umami_tag(UMAMI_LINKS, tag=UMAMI_TAG_LINKS, before_send="saUmami"))


PIC_PATH = "_bild"
OG_PATH = "_vorschau"


def overview_og(code, albums, name, files=0):
    """Für Messenger: Name, Anzahl Alben (und Dateien) und der Polaroid-Stapel aus Alben und Dateien der Person."""
    n = len(albums)
    desc = f'{n} {"Album" if n == 1 else "Alben"}' + (f' · {files} {"Datei" if files == 1 else "Dateien"}' if files else "")
    return (f'<meta property="og:type" content="website"><meta property="og:title" content="{html.escape(name or "Alben", quote=True)}">'
            f'<meta property="og:description" content="{desc}">'
            f'<meta property="og:image" content="{html.escape(OVERVIEW_URL, quote=True)}/s/{urllib.parse.quote(code)}/{OG_PATH}">'
            '<meta property="og:image:width" content="1200"><meta property="og:image:height" content="675">'
            '<meta name="twitter:card" content="summary_large_image">')


def overview_name(code, albums):
    """Name über der Übersicht: eigener Name, sonst die verknüpfte Immich-Person, sonst „Person - X“ aus
    dem Albumtitel. Nie Code oder Albumtitel."""
    name = load_rcpt().get(code, "").strip()
    pid = person_rec(code).get("person") or (load_pics().get(code) or {}).get("person")
    if not name and pid:
        try:
            name = (api("GET", f"/people/{check_id(pid)}") or {}).get("name", "").strip()
        except (ImmichError, ValueError):
            pass
    return name or next((t.split(" - ", 1)[1].strip() for t, _ in albums if t.lower().startswith("person - ")), "")


def pic_data(code):
    """Bild einer Person für ihre Übersicht (Gesicht der verknüpften Immich-Person oder gewähltes Foto)."""
    pic = load_pics().get(code) or {}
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


class LinkHandler(BaseHTTPRequestHandler):
    """Öffentlicher Port (über NPM): /s/<Code> -> Übersicht der Alben dieses Codes,
    /s/<Code>/<album>[/…] -> Weiterleitung auf das Immich-Album,
    /og/<Slug oder Key>.jpg -> Linkvorschau eines Immich-Links. Sonst nichts."""

    def log_message(self, fmt, *args):
        pass

    def reply(self, code, body="", location=None, csp="default-src 'none'; style-src 'unsafe-inline'"):
        data = body.encode()
        self.send_response(code)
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

    def hint(self, code, page, grund, kind="s"):
        """Hinweisseite eines Links (kein Inhalt, kein eigener Zähler), mit Umami-Meldung und passender CSP."""
        return self.reply(code, hint_html(page, grund, kind), **({"csp": WAIT_CSP} if UMAMI_LINKS else {}))

    def link_parts(self):
        """Pfadteile der Anfrage; http.server liest die Anfragezeile als Latin-1, Umlaute im Code kommen roh oder als %C3%B6."""
        raw = urllib.parse.urlparse(self.path).path.encode("latin-1", "replace").decode("utf-8", "replace")
        return [x for x in urllib.parse.unquote(raw).split("/") if x]

    def blocked(self):
        """Sperre nach zu vielen Fehlversuchen (429): gehört zum Fall Passwort (Entscheid 52), Umami nur auf Seiten."""
        page = PAGE.format(title="Zu viele Versuche", body="<p>Bitte später nochmals versuchen.</p>")
        return self.hint(429, page, "passwort") if is_hint_page(self.link_parts()) else self.reply(429, page)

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

    def jsend(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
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
            parts = [x for x in path.split("/") if x]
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
                return self.script(f"location.replace({json.dumps('/og/wait/' + urllib.parse.quote(ref))});" if frm else "")
            if len(parts) == 3 and parts[:2] == ["og", "wait"]:
                ref = parts[2]
                frm = ref_pending(ref)
                kind = "share" if ref in _ref_cache.get("keys", ()) else "s"
                if frm:  # Umami ja, eigener Aufrufzähler nein (zählt erst den gültigen Link)
                    return self.reply(200, wait_page(frm, auth_lang(self.headers), kind),
                                      **({"csp": WAIT_CSP} if UMAMI_LINKS else {}))  # wait_page setzt grund selbst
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
                if gate == "off":
                    page = PAGE.format(title="Nicht mehr verfügbar", body="<p>Diese Seite ist nicht mehr verfügbar.</p>")
                    return self.hint(403, page, "nicht-aktiv") if len(parts) == 2 else self.reply(404, page)
                if gate == "pw" and len(parts) == 2:
                    return self.hint(200, PAGE.format(title="Passwort", body=OV_FORM.format(err="")), "passwort")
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
            target = c and c["slugs"].get(parts[2])
            if target:
                return self.reply(302, location=f"{SHARE_URL}/s/{urllib.parse.quote(target)}")
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            parts = []
        if self.path.startswith(("/s/", "/og/")):
            note_fail(ip)
        page = PAGE.format(title="Nicht gefunden", body="<p>Dieser Link ist nicht (mehr) gültig.</p>")
        if parts == ["s"]:
            return self.hint(404, page, "basis")
        if is_hint_page(parts):
            return self.hint(404, page, "ungueltig")
        self.reply(404, page)

    do_HEAD = do_GET

    def ov_gate(self, code):
        """Übersicht einer Person (1.0.109): "off" = deaktiviert, "pw" = Passwort nötig, "" = frei."""
        rec = person_rec(code)
        if rec.get("off"):
            return "off"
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
            parts = [x for x in urllib.parse.unquote(raw).split("/") if x]
            if self.is_like(parts):
                return self.like_route(parts)
            n = min(int(self.headers.get("Content-Length") or 0), 4096)
            pw = (urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8", "replace")).get("pw") or [""])[0]
            if len(parts) == 2 and parts[0] == "s" and code_albums(parts[1]) is not None:
                rec = person_rec(parts[1])
                if rec.get("pw") and not rec.get("off"):
                    if hmac.compare_digest(pw.encode(), rec["pw"].encode()):
                        name, val = ov_cookie(parts[1], rec["pw"])
                        path = "/s/" + urllib.parse.quote(parts[1])
                        self.send_response(303)
                        self.send_header("Location", path)
                        self.send_header("Set-Cookie", f"{name}={val}; Path={path}; Max-Age={30 * 86400}; HttpOnly; SameSite=Lax"
                                         + ("; Secure" if OVERVIEW_URL.startswith("https") else ""))
                        self.send_header("Content-Length", "0")
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        return
                    note_fail(ip)
                    return self.hint(401, PAGE.format(title="Passwort", body=OV_FORM.format(err='<p style="color:#b91c1c">Passwort falsch.</p>')), "passwort")  # Entscheid 52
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
STATIC_JS = ("/i18n.js", "/texts.en.js", "/profile.js")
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
LOGIN_BACK_JS = "addEventListener('pageshow',function(e){if(e.persisted)location.reload()})"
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


def login_page(err="", wait=0):
    """wait: Sekunden gesperrt (Entscheid 33), dann Knopf aus mit Countdown"""
    e = f'<p class="err" id="err" role="alert">{html.escape(err)}</p>' if err else ""
    btn = (f'<button id="go" disabled data-wait="{int(wait)}">Anmelden</button><script>{LOGIN_WAIT_JS}</script>' if wait
           else '<button id="go">Anmelden</button>')
    return AUTH_PAGE.format(title="Anmelden", body=f"""{e}<form method="post" action="/login">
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
                    self.page(303, location="/", cookie=token, family_value=fam)
                    return True
                wait = auth.blocked_for(ip)  # der 5. Fehlversuch sperrt sofort
            if wait:  # gleiche Meldung, ob der Benutzer existiert oder nicht
                self.page(429, login_page(LOGIN_BLOCKED, wait), retry_after=wait)
            else:
                self.page(401, login_page(LOGIN_WRONG))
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
        path = urllib.parse.urlparse(self.path).path
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        parts = [x for x in path.split("/") if x]
        set_actor("")  # Keep-Alive: der Thread kann schon eine andere Anfrage bedient haben
        try:
            if path.startswith("/api/connect/"):  # Eigener Schlüssel statt Anmeldung
                return self.connect(method, path)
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
            if method == "GET" and path == "/api/auth/session":  # Profil-Kreis (profile.js): Initialen und «Angemeldet als …»
                return self.send(200, {"enabled": True, "user": (AUTH.load() or {}).get("user", ""), "name": LOGIN_NAME})
            if method == "GET" and path in ("/", "/index.html"):
                with open(os.path.join(HERE, "index.html"), "rb") as f:
                    page = f.read().replace(b"{{PUBLIC_URL}}", html.escape(PUBLIC_URL).encode()).replace(
                        b"{{VERSION}}", html.escape(VERSION).encode()).replace(b"{{UMAMI}}", umami_tag(UMAMI_ADMIN).encode()).replace(
                        b"{{EVENTS_ADMIN_URL}}", html.escape(EVENTS_ADMIN_URL).encode()).replace(
                        b"{{FEATURES}}", html.escape(json.dumps(features())).encode())
                return self.send(200, page, "text/html; charset=utf-8")
            if method == "GET" and path in ("/healthz", "/health"):  # version: «Andere Dienste» der Familie (Entscheid 53)
                return self.send(200, {"ok": True, "version": VERSION})
            if method == "GET" and path == "/api/family":  # Familien-Umschalter (Entscheid 21): aktive Dienste aus family.json
                return self.send(200, family_view())
            if method == "GET" and path == "/api/people":
                return self.send(200, list_people())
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
                    return self.send(200, assign_any(check_link_action(parts[2], "assign"), self.body().get("code")))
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
            if method == "GET" and path == "/api/share/bulk":  # Fortschritt «Für Person freigeben» (1.0.144)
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
                    start_tag_rule(parts[2])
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
                                                 if k in b}))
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
            if method == "GET" and path == "/api/jobs":
                return self.send(200, jobs_state())
            if method == "GET" and path == "/api/jobs/runs":
                return self.send(200, JOBS.history(q.get("job", [""])[0], min(300, int(q.get("n", ["100"])[0] or 100))))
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
                    act(f"Jobs: Takt «{name}» auf {jobmod._every(m) if m else 'aus'} gesetzt")
                elif parts[2] == "creator":
                    trigger_run("albums")
                else:
                    if parts[2] == "sync":
                        running.update(sync_ids())
                    JOBS.run_now(parts[2])
                    act(f"Jobs: «{name}» von Hand gestartet")
                return self.send(200, jobs_state())
            if method == "GET" and path == "/api/settings":
                return self.send(200, settings_state())
            if method == "POST" and path == "/api/settings":
                b = self.body()
                if "openMode" in b:
                    set_open_mode(b["openMode"])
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
            if method == "GET" and path == "/api/about":
                try:  # «Über» zeigt Immich mit Version (1.0.104, Entscheid 43)
                    v = api("GET", "/server/version")
                    im = {"ok": True, "version": f"{v['major']}.{v['minor']}.{v['patch']}"}
                except Exception as e:
                    im = {"ok": False, "error": str(e)[:200]}
                return self.send(200, {"version": VERSION, "built": built_at(), "changelog": CHANGELOG, "immich": im})
            if path.startswith("/api/trigger") and not TRIGGER_ON and not (method == "GET" and path == "/api/trigger"):
                return self.send(404, {"error": "Album Creator nicht eingerichtet"})
            if method == "GET" and path == "/api/trigger":
                return self.send(200, trigger_status())
            if method == "POST" and path == "/api/trigger/schedule":
                b = self.body()
                return self.send(200, trigger_schedule(b.get("minutes"), b.get("mode") or "albums"))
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
            if method == "POST" and path == "/api/search-album/preview":
                return self.send(200, search_album_preview(self.body()))
            if method == "POST" and path == "/api/search-album/run":
                return self.send(200, search_album_run(self.body()))
            if method == "POST" and path == "/api/search-album/undo":
                return self.send(200, search_album_undo(self.body()))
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
                return self.send(200, album_photos(q.get("id", [""])[0], q.get("cursor", [""])[0] or None))
            if method == "GET" and path == "/api/suggest":
                return self.send(200, suggest(urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)))
            if method == "GET" and path == "/api/users":
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                return self.send(200, list_users(q.get("owner", [""])[0] == "1"))
            if method == "GET" and path == "/api/defs":
                try:
                    links = api("GET", "/shared-links")
                except (ImmichError, OSError):
                    links = None
                anon = {}
                return self.send(200, {"defs": load_defs(), "interval": JOBS.every("sync"), "running": sorted(running),
                                       "personLinks": person_links(links, anon) if links is not None else {},
                                       "anonLinks": anon, "albumViews": album_views(links)})
            if method == "GET" and path == "/api/album-views":
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                return self.send(200, album_days(q.get("id", [""])[0], q.get("from", [""])[0], q.get("to", [""])[0]))
            if method == "POST" and path == "/api/defs":
                return self.send(200, {"id": create_def(self.body())})
            if method == "POST" and path == "/api/sync":
                act("Abgleich aller Smart-Alben gestartet")
                running.update(sync_ids())
                JOBS.run_now("sync")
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
        except ValueError as e:
            return self.send(400, {"error": str(e)})
        except TagDenied as e:
            return self.send(403, {"error": str(e)})
        except TagMissing as e:
            return self.send(404, {"error": str(e)})
        except ImmichError as e:
            log(f"Immich-Fehler: {e}")
            return self.send(502, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return self.send(500, {"error": str(e)})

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
    threading.Thread(target=JOBS.loop, daemon=True).start()
    if "creator" in JOBS.jobs:
        threading.Thread(target=creator_watch, daemon=True).start()
    threading.Thread(target=valid_watch, daemon=True).start()
    threading.Thread(target=ThreadingHTTPServer(("0.0.0.0", LINK_PORT), LinkHandler).serve_forever, daemon=True).start()
    threading.Thread(target=ThreadingHTTPServer(("0.0.0.0", GALLERY_PORT), gallery.make_handler(GALLERY, umami_tag(UMAMI_GALLERY, exclude_search="true"), UMAMI_GALLERY and UMAMI_ORIGIN, GALLERY_URL, (VERSION, VERSION_DATE))).serve_forever,
                     daemon=True).start()
    log(f"Smart Albums {VERSION} auf Port {PORT} (Links {LINK_PORT}, Galerie {GALLERY_PORT}), Immich {IMMICH_URL}, Abgleich alle {JOBS.every('sync')} min")
    if not AUTH.configured():
        auth.setup_code(log)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
