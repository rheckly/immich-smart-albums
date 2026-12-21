"""Speicher der gesammelten Quellen (Marken-Speicher, 1.0.x): eine JSON-Datei pro Quelle und ein Protokoll-Archiv.

Der Job «Marken sammeln» holt Immich, die Marken und die Kioske im Hintergrund und legt den Stand hier ab;
Geteilte Links, Statistik und Startseite lesen nur noch diesen Stand. Fällt eine Quelle aus, bleibt ihr letzter
guter Stand stehen und sie ist als «stale» markiert.

  <dir>/<quelle>.json   {"at": letzter guter Stand, "tried": letzter Versuch, "ok": bool, "code": int, "data": …}
  <dir>/protocol.jsonl  Einträge aller fremden Quellen, ein Eintrag pro Zeile, KEEP_DAYS Tage, ohne Doppel

Ohne Abhängigkeit zu app.py; Zeiten als lokale ISO-Zeit mit Sekunden.
"""
import json
import os
import re
import threading
from datetime import datetime, timedelta, timezone

KEEP_DAYS = 90  # Protokoll: so lange bleiben Einträge im Archiv
KEEP_PER_SRC = 5000  # Protokoll: höchstens so viele Einträge pro Quelle
_NAME_RE = re.compile(r"[A-Za-z0-9_.-]{1,80}")


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _write(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


class Store:
    """Stand pro Quelle, im Speicher gehalten und bei jeder Änderung atomar geschrieben."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        self._mem = {}
        os.makedirs(path, exist_ok=True)

    def _file(self, src):
        name = src.replace(":", "_")
        if not _NAME_RE.fullmatch(name):
            raise ValueError(f"Speicher: ungültige Quelle {src!r}")
        return os.path.join(self.path, name + ".json")

    def get(self, src):
        """{"at", "tried", "ok", "code", "data"} oder None (noch nie gesammelt)."""
        with self.lock:
            if src not in self._mem:
                try:
                    with open(self._file(src), encoding="utf-8") as f:
                        e = json.load(f)
                    self._mem[src] = e if isinstance(e, dict) else None
                except (OSError, ValueError):
                    self._mem[src] = None
            return self._mem[src]

    def data(self, src):
        e = self.get(src)
        return e.get("data") if e else None

    def _save(self, src, e):
        self._mem[src] = e
        _write(self._file(src), e)

    def put(self, src, data, code=200):
        """Guter Stand: ersetzt die Daten."""
        t = now_iso()
        with self.lock:
            self._save(src, {"at": t, "tried": t, "ok": True, "code": code, "data": data})

    def fail(self, src, code=0):
        """Fehlgeschlagener Versuch: der letzte gute Stand bleibt, die Quelle gilt als stale."""
        with self.lock:
            e = dict(self.get(src) or {"at": "", "data": None})
            e.update(tried=now_iso(), ok=False, code=code)
            self._save(src, e)

    def update(self, src, fn):
        """Daten unter Sperre ändern: fn(data) gibt die neuen Daten zurück. Zeitpunkt «at» bleibt."""
        with self.lock:
            e = self.get(src)
            if not e:
                return None
            e = dict(e, data=fn(e.get("data")))
            self._save(src, e)
            return e

    def drop(self, src):
        with self.lock:
            self._mem.pop(src, None)
            try:
                os.remove(self._file(src))
            except OSError:
                pass

    def meta(self, src):
        """Zustand ohne Daten für die Seite: {at, tried, ok, stale, code} oder None."""
        e = self.get(src)
        if not e:
            return None
        return {"at": e.get("at") or "", "tried": e.get("tried") or "", "ok": bool(e.get("ok")),
                "stale": not e.get("ok"), "code": e.get("code")}


def _when(v):
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


class Protocol:
    """Archiv der Protokolle aller fremden Quellen. ingest() hängt nur Neues an (Vergleich when, who, what)."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self._rows = None

    def _load(self):
        if self._rows is None:
            rows = []
            try:
                with open(self.path, encoding="utf-8") as f:
                    for line in f:
                        try:
                            e = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(e, dict) and e.get("src"):
                            rows.append(e)
            except OSError:
                pass
            self._rows = rows
        return self._rows

    @staticmethod
    def _key(e):
        return (e.get("src"), e.get("when"), e.get("who"), e.get("what"))

    def ingest(self, src, entries):
        """Neue Einträge einer Quelle übernehmen; gibt die Zahl der neuen zurück. Alte (KEEP_DAYS) fallen weg, sobald die Quelle
        sie selbst nicht mehr liefert."""
        with self.lock:
            rows = self._load()
            have = {self._key(e) for e in rows if e.get("src") == src}
            new = [dict(e, src=src) for e in entries if self._key(dict(e, src=src)) not in have]
            limit = datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)
            cur = {self._key(dict(e, src=src)) for e in entries}  # was die Quelle selbst noch liefert, bleibt sichtbar
            keep = [e for e in rows + new if self._key(e) in cur or (_when(e.get("when")) or limit) >= limit]
            mine = [e for e in keep if e.get("src") == src]
            if len(mine) > KEEP_PER_SRC:
                mine.sort(key=lambda e: _when(e.get("when")) or limit)
                cut = {id(e) for e in mine[:len(mine) - KEEP_PER_SRC]}
                keep = [e for e in keep if id(e) not in cut]
            if new or len(keep) != len(rows):
                self._rows = keep
                tmp = self.path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    for e in keep:
                        f.write(json.dumps(e, ensure_ascii=False) + "\n")
                os.replace(tmp, self.path)
            return len(new)

    def drop(self, src):
        """Quelle entfernen (Kiosk gelöscht)."""
        with self.lock:
            rows = self._load()
            keep = [e for e in rows if e.get("src") != src]
            if len(keep) != len(rows):
                self._rows = keep
                tmp = self.path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    for e in keep:
                        f.write(json.dumps(e, ensure_ascii=False) + "\n")
                os.replace(tmp, self.path)

    def entries(self):
        with self.lock:
            return list(self._load())
