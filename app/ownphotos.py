"""«Etwas daraus machen»: Gäste geben auf ihrer Homepage gewählte Fotos an einen Kiosk oder als Anfrage an Fold-Image.

Reine Ablage und Regeln ohne Immich: Tickets (einmalig, 60 Sekunden, nur als Hash gespeichert), Vorgänge, Rückmeldungen
und der Schalter pro Album. Die Rechte an Alben und Fotos prüft app.py, beim Ausstellen und nochmals beim Einlösen.
Ein Kiosk erfährt nur Vorgangsnummer, Sprache und Anzahl.
"""
import base64
import binascii
import hashlib
import io
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
from datetime import datetime, timezone

COUNTS = {"puzzle": (1, 1), "collage": (2, 20), "fold-image": (1, 24)}  # wie viele Fotos (von, bis)
MIN_VERSION = {"puzzle": (0, 1, 53), "collage": (0, 22, 1)}  # erste Version des Kiosks mit POST /from-hub
FOLD, FOLD_WISH = "fold-image", "own-photos"  # Fold-Image ist bereit, sobald seine Wunschliste diese Art nennt
TICKET_SEC, IMAGES_SEC = 60, 600
MAX_OPEN, MAX_DAY, MAX_REDEEM = 3, 20, 30  # offene Tickets und Übergaben pro Tag je Homepage, Einlöse-Versuche pro Minute je Kiosk
DAY = 86400
KEEP_DONE, KEEP_SILENT, KEEP_WISH = 30 * DAY, 365 * DAY, 30 * DAY
IMAGE_EDGE, THUMB_EDGE, THUMB_BYTES = 2400, 400, 60 * 1024
REPORT_BYTES = 128 * 1024
TICKET_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
CASE_RE = re.compile(r"^[A-Za-z0-9_-]{22}$")
_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_images = threading.Semaphore(2)  # grosse Originale nicht alle gleichzeitig im Speicher


class Busy(Exception):
    """Grenze pro Homepage oder Kiosk erreicht."""


class Gone(Exception):
    """Ticket oder Vorgang gilt nicht. Der Grund bleibt im Server."""


class BadReport(ValueError):
    """Rückmeldung unbrauchbar (422)."""


def version_ok(typ, version):
    m = re.match(r"^v?(\d+)\.(\d+)\.(\d+)", version or "")
    return typ in MIN_VERSION and bool(m) and tuple(map(int, m.groups())) >= MIN_VERSION[typ]


def origin(url):
    """https-Adresse → (Host, Port), sonst None."""
    try:
        u = urllib.parse.urlsplit(url)
        if u.scheme != "https" or not u.hostname or u.username is not None or u.password is not None:
            return None
        return u.hostname.lower(), u.port or 443
    except (ValueError, TypeError, AttributeError):
        return None


def clean_url(url, allowed):
    """Adresse eines Werks: https, Host und Port genau wie eine der eingetragenen Adressen."""
    if not isinstance(url, str) or len(url) > 2000 or re.search(r"[\s\\\x00-\x1f\x7f]", url):
        raise BadReport("url")
    mine = origin(url)
    if not mine or mine not in {origin(a) for a in allowed if a} - {None}:
        raise BadReport("url")
    return url


def clean_thumb(data, image=None):
    """Kleines Bild der Kachel (Base64) prüfen und neu speichern. image: Modul PIL.Image."""
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError, TypeError):
        raise BadReport("thumb") from None
    if not raw.startswith(b"\xff\xd8\xff") or len(raw) > THUMB_BYTES:
        raise BadReport("thumb")
    if image is None:
        return raw
    try:
        with image.open(io.BytesIO(raw), formats=("JPEG",)) as im:
            if max(im.size) > THUMB_EDGE:
                raise BadReport("thumb")
            return _jpeg(im, 85)
    except (OSError, SyntaxError, image.DecompressionBombError):
        raise BadReport("thumb") from None


def _jpeg(im, quality):
    """Nur die Bildpunkte und das Farbprofil, keine Metadaten."""
    icc = im.info.get("icc_profile") if im.mode == "RGB" else None
    out = im.convert("RGB")
    out.info = {}
    buf = io.BytesIO()
    out.save(buf, "JPEG", quality=quality, **({"icc_profile": icc} if icc else {}))
    return buf.getvalue()


def plain_image(data, image, ops):
    """Bild für die Übergabe: JPEG, lange Seite höchstens 2400 px, richtig gedreht, ohne EXIF, GPS und XMP."""
    with _images, image.open(io.BytesIO(data)) as im:
        im.draft("RGB", (IMAGE_EDGE, IMAGE_EDGE))
        im = ops.exif_transpose(im)
        im.thumbnail((IMAGE_EDGE, IMAGE_EDGE))
        return _jpeg(im, 90)


def _when(v, now):
    """Zeitpunkt der Meldung als Zahl; die Zukunft zählt als jetzt, sonst sperrte eine falsche Uhr spätere Meldungen."""
    try:
        d = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        raise BadReport("at") from None
    return min((d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp(), now)


def _day(v):
    if v in (None, ""):
        return ""
    try:
        if not _DAY_RE.match(v):
            raise ValueError
        datetime.strptime(v, "%Y-%m-%d")
    except (ValueError, TypeError):
        raise BadReport("expires") from None
    return v


class Store:
    """Ablage in <DATA_DIR>/own_photos.json, die kleinen Bilder der Kacheln daneben in own_photos/."""

    def __init__(self, folder, clock=time.time):
        self.path, self.thumbs, self.clock = os.path.join(folder, "own_photos.json"), os.path.join(folder, "own_photos"), clock
        self._lock, self._tries = threading.RLock(), {}
        self._moves = {}  # Kennung -> laufende Übergabe, nur im Speicher und nur für die Anzeige auf der Warteseite

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
        except FileNotFoundError:
            d = {}
        return {k: d.get(k) or {} for k in ("off", "tickets", "cases", "days")}

    def _save(self, d):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            json.dump(d, f, ensure_ascii=False)
        os.replace(tmp, self.path)

    # ---------------------------------------------------------------- Schalter pro Album (Vorgabe: an)
    def off(self):
        with self._lock:
            return set(self._load()["off"])

    def switch(self, album, on):
        with self._lock:
            d = self._load()
            if on:
                d["off"].pop(album, None)
            else:
                d["off"][album] = int(self.clock())
            self._save(d)

    # ---------------------------------------------------------------- Übergabe
    def _today(self):
        return datetime.fromtimestamp(self.clock()).astimezone().date().isoformat()

    def _count(self, d, cid):
        """Eine Übergabe zählen oder Busy."""
        today, now = self._today(), self.clock()
        d["days"] = {k: v for k, v in d["days"].items() if v[0] == today}
        n = d["days"].get(cid, [today, 0])[1]
        waiting = sum(1 for t in d["tickets"].values() if t["cid"] == cid and t["exp"] > now)
        if n >= MAX_DAY or waiting >= MAX_OPEN:
            raise Busy
        d["days"][cid] = [today, n + 1]

    def issue(self, cid, kiosk, brand, photos, unlock, lang):
        """(Ticket, Kennung für den Fortschritt). photos: [[Link, Foto], …], unlock: Freischaltungen der Sitzung für die zweite Prüfung."""
        ticket, track = secrets.token_urlsafe(32), secrets.token_urlsafe(16)
        with self._lock:
            d = self._load()
            now = self.clock()
            d["tickets"] = {h: t for h, t in d["tickets"].items() if t["exp"] > now}
            self._count(d, cid)
            d["tickets"][hashlib.sha256(ticket.encode()).hexdigest()] = {
                "cid": cid, "kiosk": kiosk, "brand": brand, "photos": photos, "unlock": unlock, "lang": lang, "exp": now + TICKET_SEC, "track": track}
            self._save(d)
            self._moves = {k: m for k, m in self._moves.items() if m["until"] > now}
            self._moves[track] = {"cid": cid, "total": len(photos), "done": set(), "until": now + TICKET_SEC + IMAGES_SEC}
        return ticket, track

    def sent(self, rec, n):
        """Der Kiosk hat Bild n eines Vorgangs erhalten. Zweimal geholt zählt einmal."""
        with self._lock:
            move = self._moves.get(rec.get("track"))
            if move:
                move["done"].add(int(n))

    def progress(self, cid, track):
        """{done, total} einer eigenen Übergabe, sonst None."""
        with self._lock:
            move = self._moves.get(track)
            if not move or move["cid"] != cid or move["until"] <= self.clock():
                return None
            return {"done": len(move["done"]), "total": move["total"]}

    def redeem(self, ticket, kiosk, allowed):
        """Ticket einlösen → Antwort für den Kiosk. allowed(rec) prüft die Rechte nochmals. Jeder Fehler ist Gone."""
        with self._lock:
            now = self.clock()
            tries = [t for t in self._tries.get(kiosk, []) if t > now - 60]
            if len(tries) >= MAX_REDEEM:
                raise Busy
            self._tries[kiosk] = tries + [now]
            if not isinstance(ticket, str) or not TICKET_RE.match(ticket):
                raise Gone
            d, h = self._load(), hashlib.sha256(ticket.encode()).hexdigest()
            rec = d["tickets"].get(h)
            if not rec or rec["exp"] <= now or rec["kiosk"] != kiosk:
                raise Gone
            del d["tickets"][h]  # vor der Prüfung weg: ein zweiter Versuch gleichzeitig findet nichts mehr
            self._save(d)
        if not allowed(rec):
            raise Gone
        case, now = secrets.token_urlsafe(16), self.clock()
        with self._lock:
            d = self._load()
            d["cases"][case] = {"cid": rec["cid"], "kiosk": kiosk, "brand": rec["brand"], "photos": rec["photos"], "at": now, "until": now + IMAGES_SEC,
                                "track": rec.get("track")}
            self._save(d)
        return {"case": case, "lang": rec["lang"], "count": len(rec["photos"]),
                "expires": datetime.fromtimestamp(now + IMAGES_SEC, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}

    def wish(self, cid, photos, unlock):
        """Auswahl für eine Anfrage an Fold-Image → Vorgangsnummer."""
        case = secrets.token_urlsafe(16)
        with self._lock:
            d = self._load()
            self._count(d, cid)
            now = self.clock()
            d["cases"][case] = {"cid": cid, "kiosk": "", "brand": FOLD, "photos": photos, "unlock": unlock, "at": now, "until": now + KEEP_WISH}
            self._save(d)
        return case

    def drop(self, case):
        with self._lock:
            d = self._load()
            if d["cases"].pop(case, None):
                self._save(d)
            self._drop_thumb(case)

    def _case(self, d, case, kiosk):
        rec = d["cases"].get(case) if CASE_RE.match(case or "") else None
        if not rec or rec["kiosk"] != kiosk:
            raise Gone
        return rec

    def photo(self, case, n, kiosk=""):
        """(Vorgang, [Link, Foto]) zum Bild n (ab 1), solange die Bilder abholbar sind."""
        with self._lock:
            rec = self._case(self._load(), case, kiosk)
        if rec["until"] <= self.clock() or not str(n).isascii() or not str(n).isdigit() or not 1 <= int(n) <= len(rec["photos"]):
            raise Gone
        return rec, rec["photos"][int(n) - 1]

    # ---------------------------------------------------------------- Rückmeldung
    def report(self, case, body, allowed, kiosk="", image=None):
        """Meldung zu einem Werk; die neueste nach «at» zählt, Wiederholungen schaden nicht."""
        with self._lock:
            self._case(self._load(), case, kiosk)
        if not isinstance(body, dict) or body.get("state") not in ("shared", "changed", "deleted"):
            raise BadReport("state")
        now = self.clock()
        new, thumb = {"state": body["state"], "at": _when(body.get("at"), now)}, None
        if body["state"] != "deleted" and not kiosk:  # Hefte von Fold-Image erscheinen als Einladung, hier zählt nur der Stand
            new.update(expires=_day(body.get("expires")))
        elif body["state"] != "deleted":
            title = " ".join(body["title"].split())[:200] if isinstance(body.get("title"), str) else ""
            if not title:
                raise BadReport("title")
            new.update(url=clean_url(body.get("url"), allowed), title=title, expires=_day(body.get("expires")))
            thumb = clean_thumb(body.get("thumb"), image)
        with self._lock:
            d = self._load()
            rec = self._case(d, case, kiosk)
            old = rec.get("work")
            if old and old["at"] > new["at"]:
                return
            new["first"] = (old or {}).get("first") or now
            if new["state"] == "deleted":
                new["gone"] = (old or {}).get("gone") or now
                self._drop_thumb(case)
            elif thumb:
                os.makedirs(self.thumbs, exist_ok=True)
                with open(os.path.join(self.thumbs, case + ".jpg"), "wb") as f:
                    f.write(thumb)
            rec["work"] = new
            if not kiosk:  # Fold-Image hat die Fotos übernommen oder die Anfrage ist abgelehnt
                rec["photos"], rec["unlock"] = [], {}
            self._save(d)

    def _drop_thumb(self, case):
        try:
            os.remove(os.path.join(self.thumbs, case + ".jpg"))
        except FileNotFoundError:
            pass

    def _shown(self, rec):
        w = rec.get("work") or {}
        return w.get("state") in ("shared", "changed") and (not w.get("expires") or w["expires"] >= self._today())

    def works(self, cid):
        """«Von dir erstellt», neueste zuerst. Hefte von Fold-Image kommen als Einladung und stehen nicht hier."""
        with self._lock:
            cases = self._load()["cases"]
        rows = [(c, r) for c, r in cases.items() if r["cid"] == cid and r["kiosk"] and self._shown(r)]
        rows.sort(key=lambda x: -x[1]["work"]["first"])
        return [{"id": c, "brand": r["brand"], "title": r["work"]["title"], "url": r["work"]["url"], "until": r["work"]["expires"]}
                for c, r in rows]

    def thumb(self, cid, case):
        with self._lock:
            rec = self._load()["cases"].get(case) if CASE_RE.match(case or "") else None
            if not rec or rec["cid"] != cid or not self._shown(rec):
                return None
            try:
                with open(os.path.join(self.thumbs, case + ".jpg"), "rb") as f:
                    return f.read()
            except OSError:
                return None

    # ---------------------------------------------------------------- Aufräumen
    def contacts(self):
        with self._lock:
            d = self._load()
        return {r["cid"] for k in ("cases", "tickets") for r in d[k].values()}

    def forget(self, cid):
        """Kontakt gelöscht: alles von ihm weg."""
        with self._lock:
            d = self._load()
            gone = [c for c, r in d["cases"].items() if r["cid"] == cid]
            for c in gone:
                del d["cases"][c]
                self._drop_thumb(c)
            d["tickets"] = {h: t for h, t in d["tickets"].items() if t["cid"] != cid}
            d["days"].pop(cid, None)
            self._moves = {k: m for k, m in self._moves.items() if m["cid"] != cid}
            self._save(d)

    def _over(self, rec, now):
        w = rec.get("work")
        if not w:
            return rec["at"] + (KEEP_SILENT if rec["kiosk"] else KEEP_WISH) <= now
        if w["state"] == "deleted":
            return w["gone"] + KEEP_DONE <= now
        if not w["expires"]:
            return False
        end = datetime.strptime(w["expires"], "%Y-%m-%d").astimezone().timestamp() + DAY
        return end + KEEP_DONE <= now

    def clean(self):
        """Abgelaufenes löschen → Anzahl entfernter Vorgänge. Die Fotoauswahl eines Kiosks fällt mit der Abholfrist weg."""
        with self._lock:
            d, now = self._load(), self.clock()
            d["tickets"] = {h: t for h, t in d["tickets"].items() if t["exp"] > now}
            gone = [c for c, r in d["cases"].items() if self._over(r, now)]
            for c in gone:
                del d["cases"][c]
            for c, r in d["cases"].items():
                if r["until"] <= now:
                    r["photos"], r["unlock"] = [], {}
            self._save(d)
            keep = {c + ".jpg" for c, r in d["cases"].items() if self._shown(r)}
            for f in os.listdir(self.thumbs) if os.path.isdir(self.thumbs) else []:
                if f not in keep:
                    os.remove(os.path.join(self.thumbs, f))
        return len(gone)
