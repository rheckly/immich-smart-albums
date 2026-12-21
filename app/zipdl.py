"""ZIP-Downloads (1.0.183): Fotos als ZIP bereitstellen, mit Link, Passwort und Ablauf; abgelaufene löscht cleanup().

Nur Python-Stdlib. Marken-neutral: die Marke liefert fetch(item, content) -> (Datenstrom, Endung, Tag, Grösse) oder None
(überspringen). Ein Eintrag (item) ist ein dict, heute {"asset": <Immich-ID>, "day": "JJJJ-MM-TT"}; andere Quellen
(z.B. Dateien einer Marke) brauchen nur ein eigenes fetch.

Ablage in DATA_DIR:
  zip/<id>.zip       fertige ZIPs; <id>.zip.part während des Baus (nach Neustart verworfen und neu gebaut)
  zip_links.json     {id: Eintrag}: Token, Passwort (Hash + Klartext für «Passwort kopieren» in der Verwaltung), Titel,
                     Inhalt, Ablauf, Status (wait/build/ready/error/expired), Zähler. Abgelaufene bleiben KEEP_DAYS Tage
                     als «abgelaufen» in der Liste (ohne Datei), danach fallen sie weg.

Namen im ZIP: JJJJ-MM-TT_0001.<endung> nach Aufnahmetag aufsteigend, keine Originalnamen, keine Ordner.
Ablauf: bis 23:59:59 Lokalzeit (TZ des Containers) des letzten Tages, wie die Links (Entscheide 38, 84).
"""
import hashlib
import hmac
import json
import os
import secrets
import shutil
import struct
import threading
import time
import uuid
import zipfile
from datetime import date, datetime, timedelta, timezone

GB = 1024 ** 3
KEEP_DAYS = 30  # abgelaufene Einträge (ohne Datei) so lange in der Liste
DAYS = (1, 7, 30)  # Auswahl Ablauf; Verlängern um 7 oder 30
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".mts", ".m2ts", ".3gp", ".webm", ".mpg", ".mpeg", ".wmv"}
CHUNK = 1024 * 1024
STRIP_MAX = 200 * 1024 * 1024  # grössere JPEGs nicht in den Speicher laden (Ort bleibt, wird gezählt)
PW_ITER = 120_000
TOKEN_LEN = 32


def day_end(day):
    """Ablauf eines Tages JJJJ-MM-TT: 23:59:59 Lokalzeit als ISO UTC."""
    y, m, d = map(int, day[:10].split("-"))
    return datetime(y, m, d, 23, 59, 59).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_today():
    return datetime.now().astimezone().date().isoformat()


def last_day(days, start=None):
    """Letzter gültiger Tag: heute + days (wie «+7 Tage» bei Links)."""
    return ((date.fromisoformat(start) if start else datetime.now().astimezone().date()) + timedelta(days=days)).isoformat()


def is_expired(rec, now=None):
    exp = rec.get("expires") or ""
    return bool(exp) and exp <= (now or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))


# ------------------------------------------------------------- Passwort
_CONS, _VOW = "bdfgklmnprstvz", "aeiou"


def suggest_password():
    """Gut lesbar, z.B. «Moka-Tiru-47»: zwei Silbenpaare und zwei Ziffern (ohne 0/1, kein l/I-Verwechseln)."""
    def word():
        w = "".join(secrets.choice(_CONS) + secrets.choice(_VOW) for _ in range(2))
        return w[0].upper() + w[1:]
    return f"{word()}-{word()}-{secrets.choice('23456789')}{secrets.choice('23456789')}"


def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt + "$" + hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), PW_ITER).hex()


def check_pw(stored, pw):
    salt, _, h = (stored or "").partition("$")
    if not salt or not h or not isinstance(pw, str):
        return False
    return hmac.compare_digest(hash_pw(pw, salt), stored)


# ------------------------------------------------------------- Ort entfernen (JPEG)
_TSIZE = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8}


def _strip_gps_tiff(t):
    """GPS-IFD in einem TIFF-Block (EXIF) leeren: Werte und Einträge mit Nullen überschreiben, Anzahl 0. True = geändert."""
    if len(t) < 8 or t[:2] not in (b"II", b"MM"):
        return False
    e = "<" if t[:2] == b"II" else ">"
    try:
        ifd0 = struct.unpack_from(e + "I", t, 4)[0]
        n = struct.unpack_from(e + "H", t, ifd0)[0]
        gps = None
        for i in range(n):
            tag, _, _, val = struct.unpack_from(e + "HHII", t, ifd0 + 2 + 12 * i)
            if tag == 0x8825:
                gps = val
        if not gps or gps + 2 > len(t):
            return False
        m = struct.unpack_from(e + "H", t, gps)[0]
        if gps + 2 + 12 * m > len(t):
            return False
        for i in range(m):
            _, typ, cnt, val = struct.unpack_from(e + "HHII", t, gps + 2 + 12 * i)
            size = _TSIZE.get(typ, 1) * cnt
            if size > 4 and val + size <= len(t):
                t[val:val + size] = bytes(size)
        t[gps:gps + 2 + 12 * m] = bytes(2 + 12 * m)  # Anzahl 0, nächster IFD-Zeiger danach ebenfalls 0
        return True
    except struct.error:
        return False


def strip_gps(data):
    """JPEG ohne Ortsangaben: GPS-Teil der EXIF-Daten geleert, XMP entfernt (kann den Ort auch enthalten).
    Ausrichtung, Kamera und Aufnahmezeit bleiben. Gibt (Bytes, geändert) zurück; kein JPEG = unverändert."""
    if data[:2] != b"\xff\xd8":
        return data, False
    out, pos, changed = bytearray(b"\xff\xd8"), 2, False
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            break
        marker = data[pos + 1]
        if marker == 0xDA or not (0xE0 <= marker <= 0xEF or marker in (0xDB, 0xC4, 0xFE) or 0xC0 <= marker <= 0xCF):
            break  # Bilddaten oder Unbekanntes: Rest unverändert anhängen
        size = struct.unpack_from(">H", data, pos + 2)[0]
        seg = data[pos:pos + 2 + size]
        body = seg[4:]
        if marker == 0xE1 and body.startswith(b"Exif\x00\x00"):
            t = bytearray(body[6:])
            if _strip_gps_tiff(t):
                seg, changed = seg[:4] + b"Exif\x00\x00" + bytes(t), True
        elif marker == 0xE1 and (body.startswith(b"http://ns.adobe.com/xap/1.0/") or body.startswith(b"http://ns.adobe.com/xmp/extension/")):
            pos += 2 + size
            changed = True
            continue
        out += seg
        pos += 2 + size
    out += data[pos:]
    return bytes(out), changed


# ------------------------------------------------------------- Ablage
class Store:
    def __init__(self, data_dir, fetch, log, max_gb=20, total_gb=100, keep_days=KEEP_DAYS):
        self.dir = os.path.join(data_dir, "zip")
        self.file = os.path.join(data_dir, "zip_links.json")
        self.fetch = fetch
        self.log = log
        self.max_bytes = int(max_gb * GB)
        self.total_bytes = int(total_gb * GB)
        self.keep_days = keep_days
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.cancel = set()
        self.cur = None  # id des ZIPs im Bau
        self.recs = self._load()
        self.thread = None
        for r in self.recs.values():  # nach Neustart: angefangene neu bauen (start() speichert)
            if r.get("status") == "build":
                r.update(status="wait", done=0, bytes=0, videos=0)

    # -- Speicher
    def _load(self):
        try:
            with open(self.file, encoding="utf-8") as f:
                v = json.load(f)
            return v if isinstance(v, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self):
        tmp = self.file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.recs, f, indent=1)
        os.replace(tmp, self.file)

    def path(self, rec, part=False):
        return os.path.join(self.dir, rec["id"] + (".zip.part" if part else ".zip"))

    def start(self):
        """Bau-Thread starten (beim Start der App und bei jedem neuen ZIP)."""
        if not self.thread:
            os.makedirs(self.dir, exist_ok=True)
            with self.lock:
                self._save()
            self.thread = threading.Thread(target=self._worker, daemon=True)
            self.thread.start()
        self.wake.set()

    # -- Grenzen
    def used(self):
        """Belegte Bytes: fertige ZIPs plus erwartete Grösse wartender und laufender."""
        with self.lock:
            return sum(r.get("size") or 0 if r.get("status") == "ready" else r.get("estimate") or 0
                       for r in self.recs.values() if r.get("status") in ("ready", "wait", "build"))

    def check_space(self, estimate):
        if estimate > self.max_bytes:
            raise ValueError(f"ZIP wäre etwa {estimate / GB:.1f} GB gross, erlaubt sind {self.max_bytes / GB:.0f} GB – Auswahl verkleinern")
        used = self.used()
        if used + estimate > self.total_bytes:
            raise ValueError(f"Speicher für ZIP-Downloads reicht nicht: {used / GB:.1f} von {self.total_bytes / GB:.0f} GB belegt, "
                             f"dieses ZIP braucht etwa {estimate / GB:.1f} GB – alte ZIPs löschen")
        os.makedirs(self.dir, exist_ok=True)
        free = shutil.disk_usage(self.dir).free
        if estimate + GB > free:
            raise ValueError(f"Zu wenig freier Speicher auf dem NAS ({free / GB:.1f} GB frei)")

    # -- Verwaltung
    def create(self, title, items, content="original", strip=False, days=7, password="", who="", estimate=0, extra=None):
        title = " ".join(str(title or "").split())[:120] or "Fotos"
        if content not in ("original", "preview"):
            raise ValueError("Inhalt: original oder preview")
        if days not in DAYS:
            raise ValueError("Ablauf: 1, 7 oder 30 Tage")
        password = str(password or "").strip()
        if len(password) < 6:
            raise ValueError("Passwort: mindestens 6 Zeichen")
        if len(password) > 200:
            raise ValueError("Passwort zu lang")
        if not items:
            raise ValueError("Keine Fotos gewählt")
        self.check_space(estimate)
        day = last_day(days)
        rec = {"id": uuid.uuid4().hex[:12], "token": secrets.token_urlsafe(24)[:TOKEN_LEN], "title": title,
               "content": content, "strip": bool(strip), "count": len(items), "items": items,
               "pwHash": hash_pw(password), "pw": password, "created": datetime.now().astimezone().isoformat(timespec="seconds"),
               "by": who, "day": day, "expires": day_end(day), "status": "wait", "done": 0, "bytes": 0, "size": 0,
               "estimate": int(estimate), "skipped": [], "kept": 0, "downloads": 0, "last": "", **(extra or {})}
        with self.lock:
            self.recs[rec["id"]] = rec
            self._save()
        self.start()
        return self.view(rec)

    def get(self, zid):
        with self.lock:
            r = self.recs.get(zid)
            if not r:
                raise KeyError(zid)
            return r

    def extend(self, zid, days):
        if days not in (7, 30):
            raise ValueError("Verlängern: 7 oder 30 Tage")
        with self.lock:
            r = self.get(zid)
            if r["status"] in ("expired", "error"):
                raise ValueError("Abgelaufen oder fehlgeschlagen – neu erstellen")
            start = max(r["day"], local_today())
            r["day"] = last_day(days, start)
            r["expires"] = day_end(r["day"])
            self._save()
            return self.view(r)

    def set_password(self, zid, password):
        """Neues Passwort: alter Hash weg, damit gelten auch die Cookies vom alten Passwort nicht mehr."""
        password = str(password or "").strip()
        if len(password) < 6:
            raise ValueError("Passwort: mindestens 6 Zeichen")
        if len(password) > 200:
            raise ValueError("Passwort zu lang")
        with self.lock:
            r = self.get(zid)
            r["pwHash"], r["pw"] = hash_pw(password), password
            self._save()
            return self.view(r)

    def set_off(self, zid, off):
        """Deaktivieren (Link sperrt sofort, Datei und Ablauf bleiben) bzw. wieder aktivieren."""
        with self.lock:
            r = self.get(zid)
            if bool(r.get("off")) == bool(off):
                raise ValueError("Schon deaktiviert" if off else "Nicht deaktiviert")
            if off:
                r["off"], r["offSince"] = True, datetime.now().astimezone().isoformat(timespec="seconds")
            else:
                r.pop("off", None)
                r.pop("offSince", None)
            self._save()
            return self.view(r)

    def delete(self, zid):
        with self.lock:
            r = self.get(zid)
            if r["status"] == "build":
                self.cancel.add(zid)
            self.recs.pop(zid)
            self._save()
        for p in (self.path(r), self.path(r, True)):
            try:
                os.remove(p)
            except OSError:
                pass
        return r

    def by_token(self, token):
        """Eintrag zum Token, nur wenn fertig und nicht abgelaufen (sonst None)."""
        if not isinstance(token, str) or len(token) != TOKEN_LEN:
            return None
        with self.lock:
            for r in self.recs.values():
                if hmac.compare_digest(r.get("token", ""), token):
                    if r["status"] == "ready" and not r.get("off") and not is_expired(r) and os.path.exists(self.path(r)):
                        return r
                    return None
        return None

    def is_off(self, token):
        """Token gehört zu einem deaktivierten Eintrag (Seite «zurzeit nicht aktiv»)."""
        with self.lock:
            return isinstance(token, str) and any(r.get("off") and hmac.compare_digest(r.get("token", ""), token) for r in self.recs.values())

    def known(self, token):
        """Token gehört zu einem (auch abgelaufenen) Eintrag: kein Fehlversuch, nur «nicht mehr verfügbar»."""
        with self.lock:
            return isinstance(token, str) and any(hmac.compare_digest(r.get("token", ""), token) for r in self.recs.values())

    def count_download(self, zid):
        with self.lock:
            r = self.recs.get(zid)
            if r:
                r["downloads"] = (r.get("downloads") or 0) + 1
                r["last"] = datetime.now().astimezone().isoformat(timespec="seconds")
                days, today = r.setdefault("dlDays", {}), local_today()  # Downloads pro Tag für die Statistik
                days[today] = days.get(today, 0) + 1
                for d in sorted(days)[:-400]:
                    del days[d]
                self._save()

    def view(self, r):
        """Zeile für die Verwaltung (ohne Fotoliste und Hash)."""
        days = (date.fromisoformat(r["day"]) - date.fromisoformat(local_today())).days if r.get("day") else None
        return {k: r.get(k) for k in ("id", "token", "title", "content", "strip", "count", "created", "by", "day", "expires",
                                      "status", "done", "bytes", "size", "estimate", "kept", "downloads", "last", "error", "pw",
                                      "rule", "offSince")} | {"dlDays": dict(r.get("dlDays") or {})} | {"off": bool(r.get("off"))} | {"skipped": len(r.get("skipped") or []), "skippedInfo": (r.get("skipped") or [])[:20],
                                                  "days": days, "videos": r.get("videos", 0)}

    def rows(self):
        with self.lock:
            recs = sorted(self.recs.values(), key=lambda r: r.get("created") or "", reverse=True)
            return [self.view(r) for r in recs]

    def usage(self):
        with self.lock:
            ready = [r for r in self.recs.values() if r["status"] == "ready"]
            return {"bytes": sum(r.get("size") or 0 for r in ready), "count": len(ready),
                    "building": sum(1 for r in self.recs.values() if r["status"] in ("wait", "build")),
                    "downloads": sum(r.get("downloads") or 0 for r in self.recs.values()),
                    "maxBytes": self.max_bytes, "totalBytes": self.total_bytes}

    def queue(self):
        """Aufträge für den Job-Monitor (api 1, queue): laufender und wartende ZIPs."""
        with self.lock:
            items = [{"id": "zip-" + r["id"], "title": r["title"], "kind": "zip",
                      "state": "running" if r["status"] == "build" else "waiting",
                      "progress": round(r["done"] / r["count"], 3) if r["status"] == "build" and r["count"] else None,
                      "started": r.get("started") if r["status"] == "build" else None, "by": r.get("by") or "", "actions": []}
                     for r in sorted(self.recs.values(), key=lambda r: r.get("created") or "") if r["status"] in ("wait", "build")]
        return {"max": 1, "waiting": sum(1 for x in items if x["state"] == "waiting"), "items": items}

    # -- Aufräumen
    def cleanup(self):
        """Abgelaufene ZIPs löschen, verwaiste Dateien entfernen, alte Einträge vergessen. Ergebnis für jobs.py."""
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        forget = (datetime.now(timezone.utc) - timedelta(days=self.keep_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        gone, freed, dropped, orphans, details = 0, 0, 0, 0, []
        with self.lock:
            for zid, r in list(self.recs.items()):
                if r["status"] != "expired" and is_expired(r, now):
                    if r["status"] == "build":
                        self.cancel.add(zid)
                    freed += r.get("size") or 0
                    r["status"], r["items"] = "expired", []
                    gone += 1
                    details.append(f"{r['title']}: abgelaufen am {r['day']}, gelöscht")
                if r["status"] in ("expired", "error"):
                    for p in (self.path(r), self.path(r, True)):
                        if os.path.exists(p):
                            os.remove(p)
                    if (r.get("expires") or "") < forget:
                        self.recs.pop(zid)
                        dropped += 1
            keep = {r["id"] for r in self.recs.values() if r["status"] in ("ready", "wait", "build")}
            self._save()
        for name in (os.listdir(self.dir) if os.path.isdir(self.dir) else []):
            zid = name.split(".")[0]
            if zid not in keep or (name.endswith(".part") and zid != self.cur):
                try:
                    os.remove(os.path.join(self.dir, name))
                    orphans += 1
                except OSError:
                    pass
        s = f"{gone} abgelaufene ZIPs gelöscht ({freed / GB:.2f} GB)" if gone else "Nichts abgelaufen"
        if orphans:
            s += f", {orphans} verwaiste Dateien entfernt"
        u = self.usage()
        s += f"; belegt {u['bytes'] / GB:.2f} von {self.total_bytes / GB:.0f} GB"
        return {"summary": s, "errors": [], "details": details + ([f"{dropped} alte Einträge vergessen"] if dropped else [])}

    # -- Bau
    def _next(self):
        with self.lock:
            w = sorted((r for r in self.recs.values() if r["status"] == "wait"), key=lambda r: r.get("created") or "")
            if not w:
                return None
            r = w[0]
            r.update(status="build", started=datetime.now().astimezone().isoformat(timespec="seconds"), done=0, bytes=0, videos=0,
                     skipped=[], kept=0, error="")
            self.cur = r["id"]
            self._save()
            return r

    def _worker(self):
        while True:
            r = self._next()
            if not r:
                self.wake.wait(30)
                self.wake.clear()
                continue
            try:
                self.build(r)
            except Exception as e:  # noqa: BLE001 – ein kaputtes ZIP darf den Bau der nächsten nicht stoppen
                self.log(f"ZIP {r['id']}: {e}"[:300])
                with self.lock:
                    if r["id"] in self.recs:
                        r.update(status="error", error=str(e)[:300], items=[])
                        self._save()
                try:
                    os.remove(self.path(r, True))
                except OSError:
                    pass
            finally:
                self.cur = None
                self.cancel.discard(r["id"])

    def _stopped(self, r):
        return r["id"] in self.cancel or r["id"] not in self.recs

    def build(self, r):
        items = sorted(enumerate(r.get("items") or []), key=lambda x: (x[1].get("day") or "9999", x[0]))
        part, n, last_save = self.path(r, True), 0, 0
        with zipfile.ZipFile(part, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
            for _, item in items:
                if self._stopped(r):
                    break
                try:
                    got = self.fetch(item, r["content"])
                except Exception as e:  # noqa: BLE001
                    got, why = None, str(e)[:200]
                else:
                    why = "übersprungen"
                if not got:
                    r["skipped"].append({"item": item.get("asset") or item.get("file") or "", "why": why})
                    r["done"] += 1
                    continue
                stream, ext, day, size = got
                n += 1
                if ext.lower() in VIDEO_EXT:
                    r["videos"] = r.get("videos", 0) + 1
                name = f"{day or 'ohne-datum'}_{n:04d}{ext}"
                try:
                    zi = zipfile.ZipInfo(name, _dt(day))
                    zi.compress_type = zipfile.ZIP_STORED
                    zi.external_attr = 0o644 << 16
                    jpeg = ext in (".jpg", ".jpeg")
                    if r["strip"] and jpeg and (size or 0) <= STRIP_MAX:
                        data, _ = strip_gps(stream.read(STRIP_MAX + 1))
                        with zf.open(zi, "w", force_zip64=len(data) > 2 * 10 ** 9) as w:
                            w.write(data)
                        r["bytes"] += len(data)
                    else:
                        if r["strip"]:
                            r["kept"] += 1  # Ort bleibt (kein JPEG oder zu gross)
                        with zf.open(zi, "w", force_zip64=(size or 0) > 2 * 10 ** 9 or not size) as w:
                            while True:
                                if self._stopped(r):
                                    break
                                b = stream.read(CHUNK)
                                if not b:
                                    break
                                w.write(b)
                                r["bytes"] += len(b)
                                if r["bytes"] > self.max_bytes:
                                    raise ValueError(f"ZIP grösser als {self.max_bytes / GB:.0f} GB – abgebrochen")
                finally:
                    close = getattr(stream, "close", None)
                    if close:
                        close()
                r["done"] += 1
                if time.time() - last_save > 5:
                    with self.lock:
                        self._save()
                    last_save = time.time()
        with self.lock:
            if self._stopped(r):
                try:
                    os.remove(part)
                except OSError:
                    pass
                return
            if n == 0:
                os.remove(part)
                raise ValueError("Keine Datei liess sich laden")
            os.replace(part, self.path(r))
            r.update(status="ready", size=os.path.getsize(self.path(r)), items=[], ended=datetime.now().astimezone().isoformat(timespec="seconds"))
            self._save()
        self.log(f"ZIP «{r['title']}» fertig: {n} Dateien, {r['size'] / GB:.2f} GB" + (f", {len(r['skipped'])} übersprungen" if r["skipped"] else ""))


def _dt(day):
    try:
        y, m, d = map(int, (day or "")[:10].split("-"))
        return (max(1980, y), m, d, 12, 0, 0)
    except ValueError:
        return (1980, 1, 1, 0, 0, 0)
