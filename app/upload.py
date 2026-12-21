"""Upload-Bereiche: Gäste laden per Link (Ablauf, wahlweise Passwort) Fotos und Videos hoch, nur hochladen, nie herunterladen.

Nur Python-Stdlib. Die Dateien landen in einer Sammelablage; die Verwaltung übernimmt sie später (Album/Ordner, ZIP, löschen).

Ablage in DATA_DIR:
  upload/<Bereich-ID>/<Datei-ID><.endung>   fertige Dateien
  upload/<Bereich-ID>/<Upload-ID>.part      angefangene Uploads (Fortsetzen mit Offset, nach PART_HOURS verworfen)
  upload_areas.json                         {id: Bereich}: Token, Passwort (Hash + Klartext für «Passwort kopieren»),
                                            Grenzen, Ablauf, Dateien mit Gastname, offene Uploads, Zähler pro Tag

Ablauf: bis 23:59:59 Lokalzeit des letzten Tages (wie Links und ZIP). Abgelaufen = keine Uploads mehr, die Dateien bleiben,
bis sie übernommen oder gelöscht sind. cleanup() wirft alte angefangene Uploads weg und vergisst abgelaufene Bereiche ohne
Dateien nach KEEP_DAYS.
"""
import hmac
import json
import os
import re
import secrets
import shutil
import threading
import uuid
from datetime import date, datetime, timedelta, timezone

from zipdl import GB, check_pw, day_end, hash_pw, is_expired, last_day, local_today, suggest_password  # noqa: F401

MB = 1024 * 1024
KEEP_DAYS = 30
DAYS = (1, 3, 7, 14, 30)
TOKEN_LEN = 32
CHUNK = 8 * MB  # Teilgrösse, die der Browser schickt
CHUNK_MAX = CHUNK + 64 * 1024
PART_HOURS = 48
MAX_FILE_MB = (1, 4096)
MAX_FILES = (1, 5000)
NAME_MAX = 60

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".tif", ".tiff", ".dng", ".avif"}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".3gp", ".webm", ".mkv", ".avi"}
MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".heic": "image/heic", ".heif": "image/heif",
        ".webp": "image/webp", ".gif": "image/gif", ".tif": "image/tiff", ".tiff": "image/tiff", ".dng": "image/x-adobe-dng",
        ".avif": "image/avif", ".mp4": "video/mp4", ".mov": "video/quicktime", ".m4v": "video/mp4", ".3gp": "video/3gpp",
        ".webm": "video/webm", ".mkv": "video/x-matroska", ".avi": "video/x-msvideo"}


def kind_of(ext):
    return "video" if ext in VIDEO_EXT else "image" if ext in IMAGE_EXT else ""


# Filter «Dateitypen» pro Bereich: Gruppen statt einzelner Endungen; leer = alle (Videos zusätzlich über «video»)
TYPES = {"jpg": (".jpg", ".jpeg"), "heic": (".heic", ".heif"), "png": (".png",), "webp": (".webp",), "gif": (".gif",),
         "tiff": (".tif", ".tiff"), "dng": (".dng",), "avif": (".avif",), "mp4": (".mp4", ".m4v"), "mov": (".mov",),
         "3gp": (".3gp",), "webm": (".webm",), "mkv": (".mkv",), "avi": (".avi",)}


def clean_types(v):
    """Liste der Gruppen aus TYPES, Reihenfolge wie TYPES; leer oder alle = [] (kein Filter)."""
    if v is None or v == "":
        return []
    if not isinstance(v, list) or any(t not in TYPES for t in v):
        raise ValueError("Dateitypen: " + ", ".join(TYPES))
    out = [t for t in TYPES if t in v]
    return [] if len(out) == len(TYPES) else out


def allowed_ext(r):
    """Erlaubte Endungen eines Bereichs (Filter und Videos-Schalter zusammen)."""
    ext = {e for t in (r.get("types") or TYPES) for e in TYPES[t]}
    return sorted(e for e in ext if r.get("video") or e not in VIDEO_EXT)


def sniff(head, ext):
    """Passt der Anfang der Datei zur Endung? Schützt vor umbenannten Dateien (Server prüft, nicht nur der Browser)."""
    ftyp = head[4:8] == b"ftyp"
    if ext in (".jpg", ".jpeg"):
        return head[:3] == b"\xff\xd8\xff"
    if ext == ".png":
        return head[:8] == b"\x89PNG\r\n\x1a\n"
    if ext == ".gif":
        return head[:6] in (b"GIF87a", b"GIF89a")
    if ext == ".webp":
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    if ext in (".tif", ".tiff", ".dng"):
        return head[:4] in (b"II*\x00", b"MM\x00*")
    if ext in (".heic", ".heif", ".avif", ".mp4", ".mov", ".m4v", ".3gp"):
        return ftyp or (ext == ".mov" and head[4:8] in (b"moov", b"wide", b"mdat", b"free", b"skip"))
    if ext in (".mkv", ".webm"):
        return head[:4] == b"\x1a\x45\xdf\xa3"
    if ext == ".avi":
        return head[:4] == b"RIFF" and head[8:12] == b"AVI "
    return False


def clean_name(s, limit=NAME_MAX):
    """Text ohne Steuerzeichen und doppelte Leerzeichen, gekürzt."""
    return " ".join("".join(c for c in str(s or "") if c.isprintable()).split())[:limit]


def file_name(s):
    """Dateiname für die Ablage-Anzeige: ohne Pfad, ohne Steuerzeichen."""
    s = clean_name(re.split(r"[\\/]", str(s or ""))[-1], 120)
    return s or "datei"


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


class Store:
    def __init__(self, data_dir, log, total_gb=100, keep_days=KEEP_DAYS):
        self.dir = os.path.join(data_dir, "upload")
        self.file = os.path.join(data_dir, "upload_areas.json")
        self.log = log
        self.total_bytes = int(total_gb * GB)
        self.keep_days = keep_days
        self.lock = threading.RLock()
        self.recs = self._load()
        for r in self.recs.values():  # nach Neustart: kein Teil ist mehr im Schreiben
            for p in (r.get("parts") or {}).values():
                p.pop("busy", None)

    # -- Speicher
    def _load(self):
        try:
            with open(self.file, encoding="utf-8") as f:
                v = json.load(f)
            return v if isinstance(v, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self):
        os.makedirs(os.path.dirname(self.file) or ".", exist_ok=True)
        tmp = self.file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.recs, f, indent=1)
        os.replace(tmp, self.file)

    def area_dir(self, rec):
        return os.path.join(self.dir, rec["id"])

    def file_path(self, rec, f):
        return os.path.join(self.area_dir(rec), f["id"] + f["ext"])

    def thumb_path(self, rec, f):
        return os.path.join(self.area_dir(rec), f["id"] + ".thumb.jpg")

    def part_path(self, rec, uid):
        return os.path.join(self.area_dir(rec), uid + ".part")

    # -- Grenzen
    def used(self):
        with self.lock:
            return sum(sum(f.get("size") or 0 for f in r.get("files") or [])
                       + sum(p.get("size") or 0 for p in (r.get("parts") or {}).values()) for r in self.recs.values())

    def usage(self):
        with self.lock:
            files = [f for r in self.recs.values() for f in r.get("files") or []]
            return {"bytes": sum(f.get("size") or 0 for f in files), "files": len(files),
                    "new": sum(1 for f in files if not f.get("taken")), "areas": len(self.recs),
                    "open": sum(1 for r in self.recs.values() if self.is_open(r)), "totalBytes": self.total_bytes}

    # -- Verwaltung
    def _limits(self, max_mb, max_files):
        try:
            max_mb, max_files = int(max_mb), int(max_files)
        except (TypeError, ValueError):
            raise ValueError("Grenzen: ganze Zahlen") from None
        if not MAX_FILE_MB[0] <= max_mb <= MAX_FILE_MB[1]:
            raise ValueError(f"Max. pro Datei: {MAX_FILE_MB[0]} bis {MAX_FILE_MB[1]} MB")
        if not MAX_FILES[0] <= max_files <= MAX_FILES[1]:
            raise ValueError(f"Max. Dateien: {MAX_FILES[0]} bis {MAX_FILES[1]}")
        return max_mb, max_files

    @staticmethod
    def _pw(password):
        password = str(password or "").strip()
        if password and len(password) < 6:
            raise ValueError("Passwort: mindestens 6 Zeichen")
        if len(password) > 200:
            raise ValueError("Passwort zu lang")
        return password

    def create(self, title, days=7, password="", video=True, max_mb=200, max_files=500, who="", types=None):
        title = clean_name(title, 120)
        if not title:
            raise ValueError("Name fehlt")
        try:
            days = int(days)
        except (TypeError, ValueError):
            raise ValueError("Ablauf: " + ", ".join(map(str, DAYS)) + " Tage") from None
        if days not in DAYS:
            raise ValueError("Ablauf: " + ", ".join(map(str, DAYS)) + " Tage")
        max_mb, max_files = self._limits(max_mb, max_files)
        types = clean_types(types)
        password = self._pw(password)
        day = last_day(days)
        rec = {"id": uuid.uuid4().hex[:12], "token": secrets.token_urlsafe(24)[:TOKEN_LEN], "title": title,
               "created": _now(), "by": who, "day": day, "expires": day_end(day), "video": bool(video),
               "maxMB": max_mb, "maxFiles": max_files, "types": types, "pwHash": hash_pw(password) if password else "", "pw": password,
               "files": [], "parts": {}, "upDays": {}, "runs": {}}
        with self.lock:
            self.recs[rec["id"]] = rec
            self._save()
        os.makedirs(self.area_dir(rec), exist_ok=True)
        return self.view(rec)

    def get(self, aid):
        with self.lock:
            r = self.recs.get(aid)
            if not r:
                raise KeyError(aid)
            return r

    def extend(self, aid, days):
        if days not in (1, 7, 30):
            raise ValueError("Verlängern: 1, 7 oder 30 Tage")
        with self.lock:
            r = self.get(aid)
            start = max(r["day"], local_today())
            r["day"] = last_day(days, start)
            r["expires"] = day_end(r["day"])
            self._save()
            return self.view(r)

    def set_password(self, aid, password):
        """Neues Passwort ("" = ohne). Alter Hash weg, damit Cookies vom alten Passwort nicht mehr gelten."""
        password = self._pw(password)
        with self.lock:
            r = self.get(aid)
            r["pwHash"], r["pw"] = (hash_pw(password) if password else ""), password
            self._save()
            return self.view(r)

    def set_limits(self, aid, video=None, max_mb=None, max_files=None, types=None):
        types = None if types is None else clean_types(types)
        with self.lock:
            r = self.get(aid)
            mb, n = self._limits(r["maxMB"] if max_mb is None else max_mb, r["maxFiles"] if max_files is None else max_files)
            r["maxMB"], r["maxFiles"] = mb, n
            if video is not None:
                r["video"] = bool(video)
            if types is not None:
                r["types"] = types
            self._save()
            return r

    def set_off(self, aid, off):
        with self.lock:
            r = self.get(aid)
            if bool(r.get("off")) == bool(off):
                raise ValueError("Schon deaktiviert" if off else "Nicht deaktiviert")
            if off:
                r["off"], r["offSince"] = True, _now()
            else:
                r.pop("off", None)
                r.pop("offSince", None)
            self._save()
            return self.view(r)

    def delete(self, aid):
        """Bereich ganz löschen: alle Dateien, angefangene Uploads, Link und Zähler."""
        with self.lock:
            r = self.recs.pop(aid, None)
            if not r:
                raise KeyError(aid)
            self._save()
        shutil.rmtree(self.area_dir(r), ignore_errors=True)
        return r

    def remove_files(self, aid, fids):
        """Dateien aus der Ablage löschen (nach «Verschieben» oder «Löschen»). Gibt die Anzahl zurück."""
        fids = set(fids)
        with self.lock:
            r = self.get(aid)
            gone = [f for f in r["files"] if f["id"] in fids]
            r["files"] = [f for f in r["files"] if f["id"] not in fids]
            self._save()
        for f in gone:
            for path in (self.file_path(r, f), self.thumb_path(r, f)):
                try:
                    os.remove(path)
                except OSError:
                    pass
        return len(gone)

    def mark_taken(self, aid, fids, where, skipped=None, folder=""):
        """Übernommene markieren (taken), ausgelassene (gleicher Name im Ziel) als skipped mit Ziel-Ordner."""
        fids, skipped = set(fids), set(skipped or ())
        with self.lock:
            r = self.get(aid)
            for f in r["files"]:
                if f["id"] in fids:
                    f["taken"] = {"to": where, "at": _now()}
                    f.pop("skipped", None)
                elif f["id"] in skipped:
                    f["skipped"] = {"to": where, "folder": folder, "at": _now()}
            self._save()

    def files(self, aid, fids=None):
        with self.lock:
            r = self.get(aid)
            return [dict(f) for f in r["files"] if fids is None or f["id"] in fids]

    # -- Gäste
    def by_token(self, token):
        """Bereich zum Token, nur wenn offen (nicht abgelaufen, nicht deaktiviert), sonst None."""
        r = self.find(token)
        return r if r and self.is_open(r) else None

    def find(self, token):
        if not isinstance(token, str) or len(token) != TOKEN_LEN:
            return None
        with self.lock:
            for r in self.recs.values():
                if hmac.compare_digest(r.get("token", ""), token):
                    return r
        return None

    @staticmethod
    def is_open(r):
        return not r.get("off") and not is_expired(r)

    def count(self, r):
        """Dateien im Bereich: fertige und angefangene (für die Grenze max. Dateien)."""
        return len(r.get("files") or []) + len(r.get("parts") or {})

    def start(self, r, guest, name, size, run, modified="", dev=""):
        """Upload anmelden. Gleicher Gast, Name und Grösse noch offen = fortsetzen (gleiche ID, Offset).
        Gibt {id, offset, chunk} zurück; Fehler als ValueError mit Text für den Gast und HTTP-Code im args[1]."""
        guest = clean_name(guest)
        if not guest:
            raise ValueError("Name fehlt", 400)
        name = file_name(name)
        ext = os.path.splitext(name)[1].lower()
        kind = kind_of(ext)
        if not kind or (kind == "video" and not r.get("video")):
            raise ValueError("Dateityp nicht erlaubt" if kind != "video" else "Videos sind hier nicht erlaubt", 415)
        if ext not in allowed_ext(r):
            raise ValueError("Dateityp nicht erlaubt", 415)
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            raise ValueError("Grösse fehlt", 400)
        if size > r["maxMB"] * MB:
            raise ValueError(f"zu gross (max. {r['maxMB']} MB)", 413)
        run = re.sub(r"[^A-Za-z0-9_-]", "", str(run or ""))[:40] or "x"
        with self.lock:
            for uid, p in (r.get("parts") or {}).items():
                if p["guest"] == guest and p["name"] == name and p["size"] == size and p.get("dev", "") == dev:
                    p["run"], p["seen"] = run, _now()
                    self._save()
                    return {"id": uid, "offset": p["offset"], "chunk": CHUNK}
            if self.count(r) >= r["maxFiles"]:
                raise ValueError("Der Bereich ist voll", 409)
            if self.used() + size > self.total_bytes:
                raise ValueError("Der Speicher ist voll", 507)
            os.makedirs(self.area_dir(r), exist_ok=True)
            if size + GB > shutil.disk_usage(self.area_dir(r)).free:
                raise ValueError("Der Speicher ist voll", 507)
            uid = uuid.uuid4().hex[:16]
            r.setdefault("parts", {})[uid] = {"guest": guest, "name": name, "ext": ext, "kind": kind, "size": size,
                                              "offset": 0, "run": run, "modified": str(modified or "")[:40], "seen": _now(), "dev": dev}
            open(self.part_path(r, uid), "wb").close()
            self._save()
        return {"id": uid, "offset": 0, "chunk": CHUNK}

    def mine(self, r, dev):
        """Fertige Dateien dieses Geräts (Gästevorschau): nur mit passendem Geräteschlüssel, nie die anderer Gäste."""
        if not dev:
            return []
        with self.lock:
            return [{"id": f["id"], "kind": f["kind"]} for f in r.get("files") or [] if f.get("dev") == dev]

    def status(self, r, uid):
        with self.lock:
            p = (r.get("parts") or {}).get(uid)
            if p:
                return {"offset": p["offset"], "done": False}
            f = next((f for f in r.get("files") or [] if f.get("upload") == uid), None)
            if f:
                return {"offset": f["size"], "done": True}
        raise KeyError(uid)

    def put(self, r, uid, at, stream, length):
        """Teil anhängen: at muss dem bisherigen Offset entsprechen. Beim letzten Teil Dateityp prüfen und ablegen."""
        if length <= 0 or length > CHUNK_MAX:
            raise ValueError("Teil zu gross", 413)
        with self.lock:
            p = (r.get("parts") or {}).get(uid)
            if not p:
                raise KeyError(uid)
            if p.get("busy"):
                raise ValueError(str(p["offset"]), 409)
            if at != p["offset"]:
                raise ValueError(str(p["offset"]), 409)  # Browser setzt beim gemeldeten Offset fort
            if at + length > p["size"]:
                raise ValueError("Mehr Daten als angemeldet", 400)
            p["busy"] = True
        path = self.part_path(r, uid)
        try:  # schreiben ausserhalb der Sperre, damit parallele Uploads sich nicht blockieren
            with open(path, "r+b" if os.path.exists(path) else "wb") as f:
                f.seek(at)
                f.truncate()
                left = length
                while left > 0:
                    b = stream.read(min(1024 * 1024, left))
                    if not b:
                        break
                    f.write(b)
                    left -= len(b)
            if left:
                with open(path, "r+b") as f:
                    f.truncate(at)
                raise ValueError("Verbindung abgebrochen", 400)
        finally:
            p.pop("busy", None)
        with self.lock:
            if (r.get("parts") or {}).get(uid) is not p:
                raise KeyError(uid)
            p["offset"], p["seen"] = at + length, _now()
            if p["offset"] < p["size"]:
                self._save()
                return {"offset": p["offset"], "done": False}
            with open(path, "rb") as f:
                head = f.read(32)
            if not sniff(head, p["ext"]):
                r["parts"].pop(uid)
                self._save()
                os.remove(path)
                raise ValueError("Datei passt nicht zum Typ", 415)
            fid = uuid.uuid4().hex[:16]
            item = {"id": fid, "upload": uid, "name": p["name"], "ext": p["ext"], "kind": p["kind"], "size": p["size"],
                    "guest": p["guest"], "run": p["run"], "at": _now(), "modified": p.get("modified") or "", "dev": p.get("dev") or ""}
            os.replace(path, self.file_path(r, item))
            r["parts"].pop(uid)
            r.setdefault("files", []).append(item)
            today = local_today()
            days = r.setdefault("upDays", {})
            days[today] = days.get(today, 0) + 1
            for d in sorted(days)[:-400]:
                del days[d]
            self._save()
            return {"offset": p["size"], "done": True}

    def finish(self, r, guest, run):
        """Gast ist mit einem Durchgang fertig: Anzahl Fotos/Videos dieses Durchgangs, die noch nicht gemeldet sind.
        Gibt (Fotos, Videos, alle des Gastes) zurück; (0, 0, n) wenn schon gemeldet."""
        guest = clean_name(guest)
        run = re.sub(r"[^A-Za-z0-9_-]", "", str(run or ""))[:40] or "x"
        with self.lock:
            mine = [f for f in r.get("files") or [] if f["guest"] == guest]
            new = [f for f in mine if f["run"] == run and not f.get("told")]
            for f in new:
                f["told"] = True
            if new:
                self._save()
            return (sum(1 for f in new if f["kind"] == "image"), sum(1 for f in new if f["kind"] == "video"),
                    sum(1 for f in mine if f["run"] == run))

    # -- Liste
    def view(self, r):
        files = r.get("files") or []
        days = (date.fromisoformat(r["day"]) - date.fromisoformat(local_today())).days if r.get("day") else None
        return {k: r.get(k) for k in ("id", "token", "title", "created", "by", "day", "expires", "video", "maxMB", "maxFiles",
                                      "pw", "offSince")} | {"types": list(r.get("types") or []),
            "off": bool(r.get("off")), "expired": is_expired(r), "days": days, "files": len(files),
            "new": sum(1 for f in files if not f.get("taken")), "taken": sum(1 for f in files if f.get("taken")),
            "photos": sum(1 for f in files if f["kind"] == "image"), "videos": sum(1 for f in files if f["kind"] == "video"),
            "bytes": sum(f.get("size") or 0 for f in files), "guests": len({f["guest"] for f in files}),
            "pending": len(r.get("parts") or {}), "last": max((f["at"] for f in files), default=""),
            "upDays": dict(r.get("upDays") or {})}

    def rows(self):
        with self.lock:
            recs = sorted(self.recs.values(), key=lambda r: r.get("created") or "", reverse=True)
            return [self.view(r) for r in recs]

    def detail(self, aid):
        """Bereich mit Dateien (neueste zuerst) für die Ansicht in der Verwaltung."""
        with self.lock:
            r = self.get(aid)
            v = self.view(r)
            v["items"] = [{k: f.get(k) for k in ("id", "name", "ext", "kind", "size", "guest", "at", "taken", "skipped", "modified")}
                          for f in sorted(r.get("files") or [], key=lambda f: f["at"], reverse=True)]
            return v

    # -- Aufräumen
    def cleanup(self):
        """Angefangene Uploads älter als PART_HOURS verwerfen, verwaiste Dateien entfernen, abgelaufene Bereiche ohne Dateien
        nach keep_days vergessen. Dateien abgelaufener Bereiche bleiben, bis sie übernommen oder gelöscht sind."""
        now = datetime.now().astimezone()
        stale = (now - timedelta(hours=PART_HOURS)).isoformat(timespec="seconds")
        forget = (datetime.now(timezone.utc) - timedelta(days=self.keep_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        parts = dropped = orphans = 0
        details, waiting = [], []
        with self.lock:
            for aid, r in list(self.recs.items()):
                for uid, p in list((r.get("parts") or {}).items()):
                    if (p.get("seen") or "") < stale or not self.is_open(r):
                        r["parts"].pop(uid)
                        parts += 1
                        try:
                            os.remove(self.part_path(r, uid))
                        except OSError:
                            pass
                if is_expired(r) and not r.get("files") and (r.get("expires") or "") < forget:
                    self.recs.pop(aid)
                    shutil.rmtree(self.area_dir(r), ignore_errors=True)
                    dropped += 1
                    details.append(f"{r['title']}: abgelaufen am {r['day']}, leer, vergessen")
                elif is_expired(r):
                    n = sum(1 for f in r.get("files") or [] if not f.get("taken"))
                    if n:
                        waiting.append(f"{r['title']}: abgelaufen, {n} Dateien noch nicht übernommen")
            self._save()
            known = {aid: {n for f in r.get("files") or [] for n in (f["id"] + f["ext"], f["id"] + ".thumb.jpg")}
                     | {u + ".part" for u in r.get("parts") or {}}
                     for aid, r in self.recs.items()}
        for aid in (os.listdir(self.dir) if os.path.isdir(self.dir) else []):
            d = os.path.join(self.dir, aid)
            if aid not in known:
                shutil.rmtree(d, ignore_errors=True)
                orphans += 1
                continue
            for name in os.listdir(d):
                if name not in known[aid]:
                    try:
                        os.remove(os.path.join(d, name))
                        orphans += 1
                    except OSError:
                        pass
        u = self.usage()
        s = (f"{parts} angefangene Uploads verworfen" if parts else "Nichts aufzuräumen") + (
            f", {orphans} verwaiste Dateien entfernt" if orphans else "")
        s += f"; {u['files']} Dateien, {u['bytes'] / GB:.2f} von {self.total_bytes / GB:.0f} GB belegt"
        return {"summary": s, "errors": [], "details": details + waiting}
