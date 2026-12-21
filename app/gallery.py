"""Öffentliche Galerie: Fotos aus Public-Alben in Immich, gruppiert nach Ordner (oberster Ordner = Album).

Die Verwaltung (app.py) speichert die Einstellungen in DATA_DIR/gallery.json, der Abgleich baut daraus
DATA_DIR/gallery_index.json. Ein eigener, öffentlicher Port liefert die Seite, diesen Index und die Bilder
und Videos (/thumb/<ID>, /preview/<ID>, /video/<ID>): der Galerie-Server holt sie intern von Immich über je
einen Shared-Link pro Public-Album (Slug galerie-…, ohne API-Key, Immich prüft dort den Zugriff) und reicht
sie durch – nur Fotos, die im Index stehen; Vorschaubilder höchstens im RAM, nie auf Platte. Weder Immich-
Adresse, Slugs, API-Key noch Pfade verlassen den Server – im Index steht pro Foto nur ID, Ordner-Album,
Datum, Seitenverhältnis, ob es ein Video ist und seit wann es in der Galerie ist; Orte (auf ca. 1 km
gerundet) nur aus Alben, die dafür freigegeben sind.
"""
import email.utils
import gzip
import hashlib
import html
import json
import os
import posixpath
import random
import re
import secrets
import threading
import time
import traceback
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from datetime import datetime
from http.server import BaseHTTPRequestHandler

import auth  # QR-Code
import preview as previews

HEARTS_PER_DAY = 200  # Herz-Klicks pro IP und Tag, darüber 429
CACHE_BYTES = 100 * 2**20  # Vorschaubilder im RAM (zuletzt gebrauchte bleiben), nie auf Platte
MEDIA = {"thumb": "thumbnail?size=thumbnail", "preview": "thumbnail?size=preview", "video": "video/playback"}
SLUG = re.compile(r"galerie-[0-9a-f]{24}")  # 96 Bit Zufall; kürzere (bis 1.0.21, waren im Browser sichtbar) werden ersetzt

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULTS = {"title": "Fotos", "albums": [], "download": False, "stripDate": False, "noindex": True,
            "descriptions": True, "map": [], "owner": "", "contact": "", "about": "", "names": {}, "hideDesc": []}
# map: Alben, deren Orte auf der Karte erscheinen; owner/contact/about: Info-Seite mit Urheberrecht
# names: {Ordner: Anzeigename}, hideDesc: Ordner ohne Beschreibung; beide bleiben, auch wenn der Ordner gerade nicht in der Galerie ist
# «2024-06 Ferien», «2026 10 30 - Caumasee» -> «Ferien», «Caumasee»; nur Jahre 1800–2099 und 9999 (Platzhalter), «1000 Seen» bleibt
DATE_PREFIX = re.compile(r"^(?:1[89]\d\d|20\d\d|9999)(?:[-_. ]\d{2}){0,2}[\s_-]+")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
PRIVATE_TAG = "nicht-öffentlich"  # Fotos mit diesem Tag in Immich nie in der Galerie
PRIVATE_ALIASES = ("not-public", "non-public")  # gleichwertig, englisch
OTHER = "Weitere Fotos"  # Fotos ausserhalb der Bibliothek (z. B. vom Handy hochgeladen) oder direkt im Wurzelordner


def slugify(t):
    t = unicodedata.normalize("NFKD", t.lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue"))
    t = "".join(c if c.isascii() and c.isalnum() else "-" for c in t if not unicodedata.combining(c))
    return "-".join(x for x in t.split("-") if x)[:80] or "album"


def album_of(path, library):
    """Oberster Ordner unter der Bibliothek, wie beim Album Creator; "" = kein Ordner-Album.
    library: ein Pfad oder eine Liste (mehrere externe Bibliotheken)."""
    for root in ([library] if isinstance(library, str) else library):
        lib = root.rstrip("/") + "/"
        if root and path.startswith(lib):
            parts = path[len(lib):].split("/")
            return parts[0] if len(parts) > 1 else ""
    return ""


def lib_roots(library, assets):
    """Wurzeln für album_of: die angegebenen, solange ein Foto der externen Bibliothek darunter liegt; sonst aus den Pfaden
    abgeleitet (gemeinsamer Ordner), z. B. wenn der Schlüssel die Bibliotheken in Immich nicht lesen darf."""
    roots = [library] if isinstance(library, str) else list(library)
    paths = [a.get("originalPath") or "" for a in assets if a.get("libraryId")] or [
        p for p in (a.get("originalPath") or "" for a in assets)
        if p.startswith("/") and "/upload/" not in p and not p.startswith(("/data/", "/usr/src/app/"))]
    if not paths or any(r and p.startswith(r.rstrip("/") + "/") for r in roots for p in paths):
        return roots
    return [posixpath.commonpath(paths) if len(paths) > 1 else posixpath.dirname(posixpath.dirname(paths[0]))]


def display_name(folder, strip_date):
    if not folder:
        return OTHER
    return (DATE_PREFIX.sub("", folder).strip() or folder) if strip_date else folder


def ratio(a):
    """Seitenverhältnis wie angezeigt: EXIF-Masse mit Drehung, sonst width/height von Immich."""
    ex = a.get("exifInfo") or {}
    w, h = ex.get("exifImageWidth"), ex.get("exifImageHeight")
    if w and h and str(ex.get("orientation") or "") in ("5", "6", "7", "8"):
        w, h = h, w
    if not (w and h):
        w, h = a.get("width"), a.get("height")
    return round(w / h, 3) if w and h else 1.5


def build_index(cfg, found, library, built, added=None, descs=None):
    """found: [(Link-Slug, [Assets aus Immich])]. Ein Foto in mehreren Public-Alben zählt einmal (erstes gewinnt).
    Fotos: [ID, Album-Nr., "JJJJ-MM-TTThh:mm", Seitenverhältnis, Video 0/1, Link-Nr. (nur intern), in der Galerie seit (Unix-Minuten,
    0 = schon vor dieser Funktion)], neueste zuerst. added: {ID: Minute}, descs: {Albumname in Immich: Beschreibung}."""
    rows, seen, geo, added, descs = [], set(), {}, added or {}, descs or {}
    library = lib_roots(library, [a for _, al in found for a in al])
    for li, (_, assets) in enumerate(found):
        for a in assets:
            if a["id"] in seen:
                continue
            seen.add(a["id"])
            t = (a.get("localDateTime") or a.get("fileCreatedAt") or "")[:16]
            rows.append([a["id"], album_of(a.get("originalPath") or "", library), t, ratio(a),
                         1 if a.get("type") == "VIDEO" else 0, li, added.get(a["id"], 0)])
            if a.get("geo"):
                geo[a["id"]] = a["geo"]
    rows.sort(key=lambda r: r[2], reverse=True)
    # Anzeigename statt Ordnername, wo einer gesetzt ist: für Slug, Reihenfolge und Titel, der Ordner erscheint dann nirgends öffentlich.
    # Slug aus dem vollen Namen (bleibt gleich, auch wenn die Anzeige das Datum abschneidet).
    # Reihenfolge der Alben = voller Name A–Z (mit Datum, also «2026 10 30 - …» vor «Zurich»), Fotos ohne Ordner zuletzt
    names, hide = cfg.get("names") or {}, set(cfg.get("hideDesc") or [])
    label = lambda f: names.get(f) or f
    albums, nr, taken = [], {}, set()
    folders = sorted({r[1] for r in rows}, key=lambda f: (not f, label(f).casefold(), f))
    for f in folders:
        base = slugify(label(f)) if f else "weitere"
        s, n = base, 2
        while s in taken:
            s, n = f"{base}-{n}", n + 1
        taken.add(s)
        nr[f] = len(albums)
        albums.append({"slug": s, "name": display_name(label(f), cfg.get("stripDate")), "count": 0, "from": "", "to": "", "cover": "", "added": 0})
        # Beschreibung des gleichnamigen Immich-Albums (der Album Creator benennt sie nach dem Ordner)
        if f and cfg.get("descriptions", True) and f not in hide and descs.get(f):
            albums[-1]["desc"] = descs[f]
    for r in rows:
        m = albums[nr[r[1]]]
        m["count"] += 1
        m["added"] = max(m["added"], r[6])
        if not m["cover"]:
            m["to"], m["cover"] = r[2][:10], r[0]
        if r[2]:
            m["from"] = r[2][:10]
        r[1] = nr[r[1]]
    return {"title": cfg.get("title") or DEFAULTS["title"], "built": built,
            "download": bool(cfg.get("download")), "links": [s for s, _ in found], "folders": folders, "albums": albums, "assets": rows, "geo": geo}


LINK = re.compile(r"https?://[^\s<>\"']+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


ICON_MAX = 1024 * 1024


def icon_type(data):
    """Bildtyp eines App-Symbols oder None (nur PNG und JPEG, die kennt auch das iPhone)."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return None


def linkify(text):
    """Text sicher als HTML, Adressen und E-Mails als Link."""
    out, pos = [], 0
    for m in LINK.finditer(text):
        u = m[0].rstrip(".,;:!?)")
        href = u if u.startswith("http") else "mailto:" + u
        out += [html.escape(text[pos:m.start()]), f'<a href="{html.escape(href)}" rel="noopener">{html.escape(u)}</a>']
        pos = m.start() + len(u)
    return "".join(out) + html.escape(text[pos:])


def info_html(cfg):
    """Info-Seite: eigener Text, dann Urheberrecht deutsch und englisch (Schweizer Recht, URG)."""
    owner = cfg.get("owner") or ""
    who_de, who_en = html.escape(owner) or "der Inhaber dieser Website", html.escape(owner) or "the owner of this website"
    contact = linkify(cfg.get("contact") or "")
    about = "".join(f"<p>{linkify(p).replace(chr(10), '<br>')}</p>" for p in re.split(r"\n\s*\n", cfg.get("about") or "") if p.strip())
    return ((f"<h2>Über diese Seite</h2>{about}" if about else "") +
            f"<h2>Urheberrecht</h2><p>Alle Fotos und Videos auf dieser Website sind urheberrechtlich geschützt. "
            f"Urheber und Inhaber aller Rechte ist {who_de}, soweit nicht anders vermerkt.</p>"
            "<p>Jede Verwendung ohne vorgängige schriftliche Zustimmung ist untersagt, insbesondere das Vervielfältigen, "
            "Bearbeiten, Veröffentlichen (auch in sozialen Medien), Weitergeben an Dritte, die kommerzielle Nutzung und die "
            "Verwendung zum Training von KI-Systemen. Vorbehalten bleibt der gesetzlich erlaubte Eigengebrauch (Art. 19 URG). "
            "Den Link zu dieser Seite dürfen Sie gerne teilen.</p>"
            f"<p>{f'Anfragen zur Verwendung: {contact}' if contact else 'Anfragen zur Verwendung bitte direkt an ' + who_de}.</p>"
            "<p>Personen auf den Fotos: Wer sich auf einem Bild erkennt und es nicht veröffentlicht haben möchte, "
            "meldet sich bitte – das Bild wird umgehend entfernt.</p>"
            f'<h2 lang="en">Copyright</h2><div lang="en"><p>All photos and videos on this website are protected by copyright. '
            f"All rights are held by {who_en} unless stated otherwise.</p>"
            "<p>Any use without prior written permission is prohibited, in particular reproducing, editing, publishing "
            "(including on social media), passing on to third parties, commercial use and use for training AI systems. "
            "Private use permitted by law (Art. 19 Swiss Copyright Act) remains unaffected. You are welcome to share the link to this page.</p>"
            f"<p>{f'Requests for permission: {contact}' if contact else 'Please send requests for permission directly to ' + who_en}.</p>"
            "<p>People in the photos: if you recognise yourself in a picture and do not want it published, please get in touch "
            "and it will be removed promptly.</p></div>")


class Gallery:
    """Einstellungen, Abgleich mit Immich und der fertige Index (im Speicher, auch gzip) für den öffentlichen Port."""

    def __init__(self, data_dir, api, log, library, immich_url, error_cls, not_found):
        """immich_url: interne Adresse von Immich (z. B. http://immich_server:2283), nur für Bilder und Videos."""
        self.cfg_file = os.path.join(data_dir, "gallery.json")
        self.idx_file = os.path.join(data_dir, "gallery_index.json")
        self.api, self.log, self.immich_url = api, log, immich_url
        self.lib_env, self.lib_found = library, None  # leer = Importpfade aus Immich (einmal geholt)
        self.error_cls, self.not_found = error_cls, not_found
        self.lock, self.cfg_lock = threading.Lock(), threading.RLock()
        self.state = {"running": False, "errors": [], "lastRun": "", "hidden": [], "privateTag": None}
        self.again = False
        self.public = {"json": b"", "gz": b"", "etag": "", "summary": {}, "info": {}, "src": {}}
        self.cache, self.cache_bytes, self.cache_lock = OrderedDict(), 0, threading.Lock()
        # Herzen: {Foto-ID: Anzahl}, anonym; pro IP nur ein Tageszähler im Speicher
        self.votes_file = os.path.join(data_dir, "gallery_votes.json")
        self.votes_lock, self.hits = threading.Lock(), {}
        # seit wann jedes Foto in der Galerie ist {ID: Unix-Minute}; fehlt die Datei, gilt der erste Stand als alt (0)
        self.added_file = os.path.join(data_dir, "gallery_added.json")
        try:
            with open(self.added_file, encoding="utf-8") as f:
                self.added = {str(k): int(v) for k, v in json.load(f).items()}
        except (OSError, ValueError, AttributeError):
            self.added = None
        try:
            with open(self.votes_file, encoding="utf-8") as f:
                self.votes = {str(k): int(v) for k, v in json.load(f).items() if int(v) > 0}
        except (OSError, ValueError, AttributeError):
            self.votes = {}
        # App-Symbol (Home-Bildschirm, Browser-Tab): PNG oder JPEG, im Speicher
        self.icon_file, self.icon_data = os.path.join(data_dir, "gallery_icon"), None
        try:
            with open(self.icon_file, "rb") as f:
                d = f.read()
            self.icon_data = d if icon_type(d) else None
        except OSError:
            pass
        try:
            with open(self.idx_file, "rb") as f:
                self.publish(f.read())
        except (OSError, ValueError):
            self.publish(json.dumps(build_index(self.config(), [], library, "")).encode())

    @property
    def library(self):
        """Wurzeln der externen Bibliotheken: IMMICH_LIBRARY (Komma) oder die Importpfade aus Immich."""
        if self.lib_env:
            return [x.strip() for x in self.lib_env.split(",") if x.strip()]
        if self.lib_found is None:
            try:
                self.lib_found = sorted({p for lb in self.api("GET", "/libraries") for p in (lb.get("importPaths") or [])},
                                        key=len, reverse=True)
                self.log(f"Galerie: Bibliotheken aus Immich: {', '.join(self.lib_found) or 'keine'}")
            except Exception as e:  # z. B. Schlüssel ohne Recht library.read: dann keine Ordner-Alben
                self.log(f"Galerie: Bibliotheken nicht lesbar ({e}), IMMICH_LIBRARY setzen")
                return []
        return self.lib_found

    # ---------------------------------------------------------------- App-Symbol
    def icon(self):
        """(Typ, Bytes, Version) oder None."""
        d = self.icon_data
        return (icon_type(d), d, hashlib.sha1(d).hexdigest()[:10]) if d else None

    def set_icon(self, data):
        """Neues App-Symbol speichern (None/leer = entfernen); ValueError bei falschem Typ oder zu gross."""
        if data:
            if len(data) > ICON_MAX:
                raise ValueError("Bild zu gross (höchstens 1 MB)")
            if not icon_type(data):
                raise ValueError("Nur PNG oder JPG")
            tmp = self.icon_file + ".tmp"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, self.icon_file)
            self.icon_data = bytes(data)
        else:
            try:
                os.remove(self.icon_file)
            except FileNotFoundError:
                pass
            self.icon_data = None
        return self.icon()

    # ---------------------------------------------------------------- Einstellungen
    def config(self):
        with self.cfg_lock:
            try:
                with open(self.cfg_file, encoding="utf-8") as f:
                    cfg = json.load(f)
            except (OSError, ValueError):
                cfg = {}
        return {**DEFAULTS, "links": {}, **cfg}

    def write_config(self, cfg):
        with self.cfg_lock:
            tmp = self.cfg_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.cfg_file)

    def save(self, p):
        albums = [str(x) for x in p.get("albums") or []]
        if any(not UUID.fullmatch(x) for x in albums):
            raise ValueError("Ungültige Album-ID")
        albums = list(dict.fromkeys(albums))
        with self.cfg_lock:
            cfg = self.config()
            cfg.update(title=str(p.get("title") or "").strip()[:80] or DEFAULTS["title"], albums=albums,
                       download=bool(p.get("download")), stripDate=bool(p.get("stripDate")), noindex=bool(p.get("noindex", True)),
                       descriptions=bool(p.get("descriptions", True)), map=[x for x in albums if x in set(map(str, p.get("map") or []))],
                       owner=str(p.get("owner") or "").strip()[:80], contact=str(p.get("contact") or "").strip()[:200],
                       about=str(p.get("about") or "").strip()[:4000])
            self.write_config(cfg)
        return cfg

    def set_name(self, folder, name, hide_desc):
        """Anzeigename eines Ordners, leer oder gleich wie der Ordner = keiner. Bleibt gespeichert, auch ohne Fotos in der Galerie."""
        folder = str(folder or "")
        if not folder or len(folder) > 255:
            raise ValueError("Ungültiger Ordner")
        name = " ".join(str(name or "").split())[:120]
        with self.cfg_lock:
            cfg = self.config()
            names, hide = dict(cfg["names"]), [x for x in cfg["hideDesc"] if x != folder]
            names.pop(folder, None)
            if name and name != folder:
                names[folder] = name
            cfg.update(names=names, hideDesc=hide + [folder] if hide_desc else hide)
            self.write_config(cfg)
        self.start_sync(again=True)

    def owners(self):
        """Slugs der Galerie-Links (für «Teilen nach Album»: nicht löschbar, weil verwaltet)."""
        return {x["slug"]: "Öffentliche Galerie" for x in self.config()["links"].values() if x.get("slug")}

    # ---------------------------------------------------------------- Abgleich
    def assets(self, album_id, tag=None, geo=False):
        """Fotos des Albums; mit tag nur die mit diesem Tag; mit geo der Ort auf 2 Stellen gerundet (ca. 1 km)."""
        out, cursor = [], None
        keep = ("id", "type", "originalPath", "localDateTime", "fileCreatedAt", "width", "height")
        while True:
            # wie die Smart Albums: Papierkorb, Videoteil von Live-Fotos und gesperrter Ordner nie
            body = {"filter": {"albumIds": {"any": [album_id]}, "trashedAt": {"eq": None},
                               "visibility": {"in": ["timeline", "archive"]}}, "size": 1000, "withExif": True}
            if tag:
                body["filter"]["tagIds"] = {"any": tag}
            if cursor:
                body["cursor"] = cursor
            r = self.api("POST", "/search/metadata", body).get("assets", {})
            for a in r.get("items", []):
                ex = a.get("exifInfo") or {}
                out.append({**{k: a.get(k) for k in keep},
                            "exifInfo": {k: ex.get(k) for k in ("exifImageWidth", "exifImageHeight", "orientation")}})
                lat, lon = ex.get("latitude"), ex.get("longitude")
                if geo and isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and (lat or lon):
                    out[-1]["geo"] = [round(lat, 2), round(lon, 2)]
            cursor = r.get("nextCursor")
            if not cursor:
                return out

    def private_tag(self):
        """IDs der Tags «nicht-öffentlich» oder «not-public»/«non-public» (auch als Unter-Tag, z. B. «Galerie/nicht-öffentlich»), leer = gibt es nicht.
        Schreibweise egal: gross/klein, Leerzeichen statt Bindestrich, oe statt ö, ö vom iPhone (o + ¨)."""
        def key(t):
            return slugify(unicodedata.normalize("NFC", t.rsplit("/", 1)[-1])).replace("-", "")
        want = {key(x) for x in (PRIVATE_TAG, *PRIVATE_ALIASES)}
        return [t["id"] for t in self.api("GET", "/tags") if want & {key(t.get("name") or ""), key(t.get("value") or "")}]

    def drop_private(self, album_id, name, assets, tag, hidden):
        """Fotos mit dem Tag weglassen. Eigenes Album (z. B. «Public»): auch aus dem Album nehmen, sonst zeigt sie
        der Immich-Link weiter. Ordner-Album des Album Creators: nur ausblenden (er legt sie wieder hinein) und melden."""
        hide = {a["id"] for a in self.assets(album_id, tag)}
        if not hide:
            return assets
        roots = lib_roots(self.library, assets)
        if name in {album_of(a.get("originalPath") or "", roots) for a in assets}:
            hidden.append({"album": name, "ids": sorted(hide)})
        else:
            ids = sorted(hide)
            for i in range(0, len(ids), 500):
                self.api("DELETE", f"/albums/{album_id}/assets", {"ids": ids[i:i + 500]})
            self.log(f"Galerie: {len(ids)} Fotos mit Tag «{PRIVATE_TAG}» aus Album «{name}» genommen")
        return [a for a in assets if a["id"] not in hide]

    def ensure_link(self, cfg, album_id, links):
        """Ein Shared-Link pro Public-Album: ohne Upload und Metadaten, Download wie eingestellt, Slug lang und zufällig."""
        mine = cfg["links"].get(album_id) or {}
        x = links.get(mine.get("id"))
        want = {"allowDownload": bool(cfg["download"]), "showMetadata": False, "allowUpload": False}
        old = (x or mine).get("slug") or ""
        slug = old if SLUG.fullmatch(old) else "galerie-" + secrets.token_hex(12)
        if x:
            if slug != old or any(bool(x.get(k)) != v for k, v in want.items()):
                # Slug immer mitschicken, ohne löscht Immich ihn
                self.api("PATCH", f"/shared-links/{x['id']}", {**want, "slug": slug})
                if slug != old:
                    self.log(f"Galerie: Link für Album {album_id} erneuert")
            cfg["links"][album_id] = {"id": x["id"], "slug": slug}
            return slug
        r = self.api("POST", "/shared-links", {"type": "ALBUM", "albumId": album_id, "slug": slug, **want,
                                               "description": "Öffentliche Galerie"})
        cfg["links"][album_id] = {"id": r["id"], "slug": r.get("slug") or slug}
        self.log(f"Galerie: Link für Album {album_id} angelegt")
        return cfg["links"][album_id]["slug"]

    def sync(self):
        if not self.lock.acquire(blocking=False):
            return False
        self.state["running"] = True
        try:
            with self.cfg_lock:
                cfg = self.config()
            links = {x["id"]: x for x in self.api("GET", "/shared-links")}
            albums = [a for q in ("", "?shared=true") for a in self.api("GET", "/albums" + q)]
            names, descs = {a["id"]: a.get("albumName", "") for a in albums}, {}
            for a in albums:
                if (a.get("description") or "").strip():
                    descs.setdefault(a.get("albumName", ""), a["description"].strip()[:1000])
            for aid in [a for a in cfg["links"] if a not in cfg["albums"]]:  # abgewählt: Link weg
                lid = cfg["links"].pop(aid).get("id")
                if lid in links:
                    self.api("DELETE", f"/shared-links/{lid}")
                    self.log(f"Galerie: Link für Album {aid} gelöscht")
            found, errors, broken, hidden = [], [], False, []
            tag = self.private_tag()
            for aid in cfg["albums"]:
                label = f"«{names[aid]}»" if aid in names else aid
                if aid not in names:
                    errors.append(f"Album {label} gibt es in Immich nicht mehr")
                    continue
                try:
                    assets = self.assets(aid, geo=aid in cfg["map"])
                    if tag:
                        assets = self.drop_private(aid, names[aid], assets, tag, hidden)
                    found.append((self.ensure_link(cfg, aid, links), assets))
                except self.error_cls as e:
                    errors.append(f"Album {label}: {e}"[:300])
                    broken |= not self.not_found(e)
            with self.cfg_lock:  # nur die Links zurückschreiben, Einstellungen könnten sich inzwischen geändert haben
                cur = self.config()
                cur["links"] = {k: v for k, v in cfg["links"].items() if k in cur["albums"]} | {
                    k: v for k, v in cur["links"].items() if k not in cfg["links"] and k in cur["albums"]}
                self.write_config(cur)
            if broken:  # Immich gestört: alten Index behalten statt Fotos verschwinden zu lassen
                errors.append("Index nicht erneuert, die Galerie zeigt den letzten Stand")
            else:
                now, first = int(time.time() // 60), self.added is None
                self.added = {i: (self.added or {}).get(i, 0 if first else now) for _, al in found for i in (a["id"] for a in al)}
                tmp = self.added_file + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.added, f, separators=(",", ":"))
                os.replace(tmp, self.added_file)
                idx = build_index(cfg, found, self.library, datetime.now().strftime("%Y-%m-%d %H:%M"), self.added, descs)
                data = json.dumps(idx, ensure_ascii=False, separators=(",", ":")).encode()
                tmp = self.idx_file + ".tmp"
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, self.idx_file)
                self.publish(data)
                self.log(f"Galerie: {len(idx['assets'])} Fotos in {len(idx['albums'])} Alben")
            self.state.update(errors=errors, hidden=hidden, privateTag=bool(tag))
            return True
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self.state["errors"] = [f"Abgleich: {e}"[:300]]
            return False
        finally:
            self.state.update(running=False, lastRun=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            self.lock.release()
            if self.again:
                self.again = False
                self.start_sync()

    def start_sync(self, again=False):
        """again: läuft schon ein Abgleich, danach noch einer (er könnte die Änderung verpasst haben)."""
        self.again = self.again or (again and self.state["running"])
        if not self.state["running"]:
            self.state["running"] = True  # Oberfläche sieht sofort «läuft»
            threading.Thread(target=self.sync, daemon=True).start()

    def publish(self, data):
        """Index für Besucher, ohne Slugs und echte Ordnernamen (und ohne Immich-Adresse aus Indexen bis 1.0.21);
        src: {ID: (Slug, Video)} und summary nur intern. Indexe vor 1.0.30 haben keine folders."""
        idx = json.loads(data)
        al, links, folders = idx.get("albums", []), idx.pop("links", []), idx.pop("folders", [])
        idx.pop("immich", None)
        src = {a[0]: (links[a[5]], bool(a[4])) for a in idx.get("assets", []) if len(a) > 5 and a[5] < len(links)}
        data = json.dumps(idx, ensure_ascii=False, separators=(",", ":")).encode()
        with self.cache_lock:  # Fotos, die nicht mehr in der Galerie sind, auch aus dem RAM
            for k in [k for k in self.cache if k[1] not in src]:
                self.cache_bytes -= len(self.cache.pop(k)[1])
        self.public = {"json": data, "src": src, "gz": gzip.compress(data, 6), "etag": '"' + hashlib.sha1(data).hexdigest()[:16] + '"',
                       "info": {a[0]: (al[a[1]]["name"] if a[1] < len(al) else "", a[2], a[1]) for a in idx.get("assets", [])},
                       "summary": {"built": idx.get("built", ""), "photos": len(idx.get("assets", [])),
                                   "albums": [{**{k: a.get(k) for k in ("name", "slug", "count", "from", "to", "added")}, "folder": folders[n] if n < len(folders) else None}
                                              for n, a in enumerate(al)]}}

    # ---------------------------------------------------------------- Bilder und Videos
    def open_media(self, kind, asset_id, rng=None):
        """Antwort von Immich für thumb/preview/video, über den Galerie-Link ohne API-Key (Immich prüft, dass das Foto
        im Album ist). KeyError = nicht in der Galerie; Fehler von urllib gehen durch."""
        slug, video = self.public["src"][asset_id]
        if kind == "video" and not video:
            raise KeyError(asset_id)
        url = (f"{self.immich_url}/api/assets/{urllib.parse.quote(asset_id, safe='')}/{MEDIA[kind]}"
               f"{'&' if '?' in MEDIA[kind] else '?'}slug={urllib.parse.quote(slug, safe='')}")
        return urllib.request.urlopen(urllib.request.Request(url, headers={"Range": rng} if rng else {}), timeout=30)

    def og_image(self, slug):
        """Linkvorschau der Galerie (_alle) oder eines Albums: bleibt, bis eines ihrer Fotos aus der Galerie fällt. None = kein solches Album."""
        pub, key = self.public, "gallery:" + slug
        nr = next((n for n, a in enumerate(pub["summary"].get("albums", [])) if a.get("slug") == slug), None)
        if slug != "_alle" and nr is None:
            return None
        e = self.preview.info(key)
        if not e or not set(e["ids"]) <= pub["src"].keys() or self.preview.stale(key):
            pool = [i for i, x in pub["info"].items() if slug == "_alle" or x[2] == nr]
            self.preview.build(key, random.sample(pool, min(len(pool), previews.MAX_PHOTOS)))
        return self.preview.get(key)

    def og_tags(self, base, parts, title):
        """Open-Graph-Tags einer Seite: Foto-Adresse -> dieses Foto; Album -> Stapel des Albums; sonst Stapel der ganzen Galerie."""
        pub = self.public
        albums = {a.get("slug"): a for a in pub["summary"].get("albums", [])}
        album = albums.get(parts[1]) if parts[:1] == ["a"] and len(parts) >= 2 else None
        photo = parts[-1] if len(parts) >= 2 and parts[-2] == "p" and parts[-1] in pub["info"] else ""
        if not base or not pub["info"]:
            return ""
        slug = album["slug"] if album else "_alle"
        image = f"{base}/preview/{photo}" if photo else f"{base}/og/{urllib.parse.quote(slug)}.jpg"
        n = album.get("count", 0) if album else pub["summary"].get("photos", 0)
        name = f"{album['name']} – {title}" if album else title
        out = (f'<meta property="og:type" content="website"><meta property="og:title" content="{html.escape(name, quote=True)}">'
               f'<meta property="og:description" content="{n} Fotos und Videos">'
               f'<meta property="og:image" content="{html.escape(image, quote=True)}">'
               '<meta name="twitter:card" content="summary_large_image">')
        if not photo:
            out += '<meta property="og:image:width" content="1200"><meta property="og:image:height" content="675">'
        return out

    def cached(self, key):
        with self.cache_lock:
            hit = self.cache.get(key)
            if hit:
                self.cache.move_to_end(key)
            return hit

    def remember(self, key, ctype, data):
        if len(data) > CACHE_BYTES // 20:
            return
        with self.cache_lock:
            if key in self.cache or key[1] not in self.public["src"]:
                return
            self.cache[key], self.cache_bytes = (ctype, data), self.cache_bytes + len(data)
            while self.cache_bytes > CACHE_BYTES:
                self.cache_bytes -= len(self.cache.popitem(last=False)[1][1])

    def status(self):
        info = self.public["info"]
        top = sorted(((n, i) for i, n in self.hearts().items()), key=lambda x: (-x[0], info[x[1]][1]))[:30]
        return {**self.state, **self.public["summary"],
                "hearts": [{"id": i, "n": n, "album": info[i][0], "date": info[i][1]} for n, i in top]}

    def feed(self, public_url):
        """RSS 2.0: je Album ein Eintrag, zuletzt ergänzte zuerst; kommen Fotos dazu, gibt es einen neuen Eintrag."""
        def when(a):
            if a.get("added"):
                return a["added"] * 60
            try:
                return datetime.strptime(a.get("to") or "", "%Y-%m-%d").timestamp()
            except ValueError:
                return 0
        e, title = html.escape, self.config()["title"]
        items = "".join(
            f"<item><title>{e(a['name'])}</title><link>{e(public_url)}/a/{e(a['slug'])}</link>"
            f'<guid isPermaLink="false">{e(a["slug"])}-{int(when(a))}</guid><pubDate>{email.utils.formatdate(when(a), usegmt=True)}</pubDate>'
            f"<description>{a['count']} {'Foto' if a['count'] == 1 else 'Fotos'} · {e(a.get('from') or '')} – {e(a.get('to') or '')}</description></item>"
            for a in sorted(self.public["summary"].get("albums", []), key=when, reverse=True)[:50])
        return (f'<?xml version="1.0" encoding="utf-8"?>\n<rss version="2.0"><channel><title>{e(title)}</title>'
                f"<link>{e(public_url)}/</link><description>Neue Alben: {e(title)}</description><language>de-ch</language>"
                f"{items}</channel></rss>").encode()

    # ---------------------------------------------------------------- Herzen
    def hearts(self):
        """Herzen der Fotos, die gerade in der Galerie sind."""
        info = self.public["info"]
        return {i: n for i, n in self.votes.items() if i in info}

    def heart(self, asset_id, on, ip):
        """Herz setzen (on) oder zurücknehmen. None = zu viele Klicks von dieser IP heute; KeyError = Foto nicht in der Galerie."""
        if asset_id not in self.public["info"]:
            raise KeyError(asset_id)
        day = datetime.now().strftime("%Y-%m-%d")
        with self.votes_lock:
            if len(self.hits) > 5000:  # alte Tage wegräumen
                self.hits = {k: v for k, v in self.hits.items() if v[0] == day}
            d, n = self.hits.get(ip, ("", 0))
            n = n + 1 if d == day else 1
            if n > HEARTS_PER_DAY:
                return None
            self.hits[ip] = (day, n)
            c = max(0, self.votes.get(asset_id, 0) + (1 if on else -1))
            if c:
                self.votes[asset_id] = c
            else:
                self.votes.pop(asset_id, None)
            tmp = self.votes_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.votes, f, separators=(",", ":"))
            os.replace(tmp, self.votes_file)
            return c


def make_handler(g, umami="", umami_origin="", public_url="", version=("", "")):
    """Öffentlicher Port der Galerie: Seite (/, /a/<Album>, /p/<Foto>, /a/<Album>/p/<Foto>), gallery.js, index.json,
    /thumb/<ID>, /preview/<ID>, /video/<ID> (von Immich durchgereicht, nur Fotos der Galerie),
    /qr.svg?p=<Pfad> (QR-Code für public_url + Pfad, nur eigene Adressen), /hearts.json, POST /heart {id, on} und /feed.xml (RSS).
    umami: fertige <script>-Tags (leer = kein Tracking, {{HP_PATH}} = /galerie/ oder /galerie/foto), umami_origin dazu für die CSP; version: (Version, Datum) für die Fusszeile."""
    um = f" {umami_origin}" if umami_origin else ""
    # Kartenkacheln von OpenStreetMap, nur in der Kartenansicht
    csp = (f"default-src 'none'; script-src 'self'{um}; style-src 'unsafe-inline'; connect-src 'self'{um}; "
           "img-src 'self' data: https://tile.openstreetmap.org; "
           "media-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")

    class GalleryHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def head(self, code, ctype, length, cache="no-cache", extra=None):
            self.send_response(code)
            for k, v in {"Content-Type": ctype, "Content-Length": length, "Cache-Control": cache,
                         "Content-Security-Policy": csp, "Referrer-Policy": "no-referrer",
                         "X-Content-Type-Options": "nosniff", **(extra or {})}.items():
                if v is not None:
                    self.send_header(k, str(v))
            if g.config().get("noindex", True):
                self.send_header("X-Robots-Tag", "noindex, nofollow")
            self.end_headers()

        def send(self, code, data, ctype, cache="no-cache", extra=None):
            self.head(code, ctype, len(data), cache, extra)
            if self.command != "HEAD":
                self.wfile.write(data)

        def media(self, kind, asset_id):
            """Bild oder Video von Immich durchreichen; Vorschaubilder aus dem RAM, Videos gestreamt (mit Range zum Spulen)."""
            key, cache = (kind, asset_id), "public, max-age=86400"
            hit = kind != "video" and g.cached(key)
            if hit:
                return self.send(200, hit[1], hit[0], cache)
            try:
                r = g.open_media(kind, asset_id, self.headers.get("Range") if kind == "video" else None)
            except KeyError:
                return self.send(404, "Nicht gefunden".encode(), "text/plain; charset=utf-8")
            except urllib.error.HTTPError as e:
                e.close()
                if e.code == 416:
                    return self.send(416, b"", "text/plain", extra={"Content-Range": e.headers.get("Content-Range")})
                return self.send(404 if e.code < 500 else 502, "Nicht verfügbar".encode(), "text/plain; charset=utf-8")
            except OSError:
                return self.send(502, "Immich nicht erreichbar".encode(), "text/plain; charset=utf-8")
            with r:
                ctype = r.headers.get("Content-Type") or "application/octet-stream"
                if kind != "video":
                    data = r.read()
                    g.remember(key, ctype, data)
                    return self.send(200, data, ctype, cache)
                self.head(r.status, ctype, r.headers.get("Content-Length"), cache,
                          {"Accept-Ranges": "bytes", "Content-Range": r.headers.get("Content-Range")})
                if self.command == "HEAD":
                    return
                try:
                    while chunk := r.read(65536):
                        self.wfile.write(chunk)
                except OSError:  # Besucher hat weitergeblättert oder gespult
                    self.close_connection = True

        def do_GET(self):
            path = urllib.parse.urlparse(self.path).path
            parts = [x for x in path.split("/") if x]
            try:
                if path == "/index.json":
                    pub = g.public
                    if self.headers.get("If-None-Match") == pub["etag"]:
                        return self.send(304, b"", "application/json", extra={"ETag": pub["etag"]})
                    gz = "gzip" in (self.headers.get("Accept-Encoding") or "")
                    return self.send(200, pub["gz"] if gz else pub["json"], "application/json",
                                     extra={"ETag": pub["etag"], "Vary": "Accept-Encoding", **({"Content-Encoding": "gzip"} if gz else {})})
                if path == "/feed.xml" and public_url:
                    return self.send(200, g.feed(public_url), "application/rss+xml; charset=utf-8")
                if path == "/hearts.json":
                    return self.send(200, json.dumps(g.hearts(), separators=(",", ":")).encode(), "application/json")
                if path == "/qr.svg":
                    p = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("p", [""])[0]
                    if not public_url or not p.startswith("/") or p.startswith("//") or len(p) > 180:
                        return self.send(400, "Ungültiger Pfad".encode(), "text/plain; charset=utf-8")
                    return self.send(200, auth.qr_svg(public_url + p).encode(), "image/svg+xml", "public, max-age=86400")
                m = re.fullmatch(r"/og/([^/]{1,200})\.jpg", path)
                if m:
                    img = g.og_image(urllib.parse.unquote(m[1]))
                    if img:
                        return self.send(200, img[0], img[1], "public, max-age=3600")
                    return self.send(404, "Kein Bild".encode(), "text/plain; charset=utf-8")
                m = re.fullmatch(r"/(thumb|preview|video)/([\w-]{1,64})", path)
                if m:
                    return self.media(m[1], m[2])
                if path in ("/apple-touch-icon.png", "/apple-touch-icon-precomposed.png", "/icon"):
                    ic = g.icon()
                    if not ic:
                        return self.send(404, "Kein Symbol".encode(), "text/plain; charset=utf-8")
                    return self.send(200, ic[1], ic[0], "public, max-age=86400")
                if path in ("/gallery.js", "/hp-umami.js"):  # hp-umami.js: gemeinsamer Umami-Baustein aller Marken
                    with open(os.path.join(HERE, path[1:]), "rb") as f:
                        return self.send(200, f.read(), "text/javascript; charset=utf-8")
                if not parts or (len(parts) == 2 and parts[0] in ("a", "p")) or (len(parts) == 4 and parts[::2] == ["a", "p"]):
                    cfg, ic = g.config(), g.icon()
                    icon = (f'\n<link rel="apple-touch-icon" href="/apple-touch-icon.png?v={ic[2]}">'
                            f'\n<link rel="icon" href="/apple-touch-icon.png?v={ic[2]}">') if ic else ""
                    with open(os.path.join(HERE, "gallery.html"), encoding="utf-8") as f:
                        page = f.read().replace("{{ICON}}", icon).replace("{{TITLE}}", html.escape(cfg["title"])).replace("{{UMAMI}}", umami).replace(
                            "{{HP_PATH}}", "/galerie/foto" if "p" in parts[::2] else "/galerie/").replace(
                            "{{VERSION}}", html.escape(version[0])).replace("{{DATE}}", html.escape(version[1])).replace(
                            "{{OWNER}}", html.escape(" " + cfg.get("owner", "") if cfg.get("owner") else "")).replace(
                            "{{YEAR}}", str(datetime.now().year)).replace("{{OG}}", g.og_tags(public_url, parts, cfg["title"])).replace("{{INFO}}", info_html(cfg))  # zuletzt: Text von aussen
                    return self.send(200, page.encode(), "text/html; charset=utf-8")
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                return self.send(500, b"Fehler", "text/plain; charset=utf-8")
            self.send(404, "Nicht gefunden".encode(), "text/plain; charset=utf-8")

        do_HEAD = do_GET

        def do_POST(self):
            path = urllib.parse.urlparse(self.path).path
            if path != "/heart":
                return self.send(404, "Nicht gefunden".encode(), "text/plain; charset=utf-8")
            # nur von der eigenen Seite (fremde Seiten könnten sonst per Formular Herzen verteilen)
            if public_url and self.headers.get("Origin") not in (None, public_url):
                self.close_connection = True
                return self.send(403, "Fremde Herkunft".encode(), "text/plain; charset=utf-8")
            try:
                n = int(self.headers.get("Content-Length") or 0)
                p = json.loads(self.rfile.read(n)) if 0 < n <= 200 else None
                c = g.heart(str(p["id"]), bool(p.get("on", True)), self.headers.get("X-Real-IP") or self.client_address[0])
            except (ValueError, TypeError, KeyError):
                return self.send(400, "Ungültig".encode(), "text/plain; charset=utf-8")
            if c is None:
                return self.send(429, "Zu viele Herzen heute".encode(), "text/plain; charset=utf-8")
            self.send(200, json.dumps({"n": c}).encode(), "application/json")

    return GalleryHandler
