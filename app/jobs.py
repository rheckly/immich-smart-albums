"""Hintergrund-Jobs (1.0.89): Takt pro Job einstellbar, Laufprotokoll, Meldung per ntfy bei Fehlern.

Ein Job ist eine Funktion, die ein dict zurückgibt: {"summary": str, "errors": [str], "details": [str]}.
Eine Ausnahme zählt als Fehler. Gespeichert wird in DATA_DIR:
  jobs.json       Takt pro Job, ntfy-Adresse, Meldungen pro Job (1.0.92), zuletzt gesehener Lauf externer Jobs
  job-runs/JJJJ-MM-TT.jsonl  ein Lauf pro Zeile, eine Datei pro Tag (Start, Lokalzeit), RUNS_DAYS Tage
                  (heute eingeschlossen); ältere Tage löscht jobs.py selbst. Eine alte job-runs.jsonl wird beim
                  ersten Start einmal übernommen und als job-runs.jsonl.bak liegen gelassen.
  Im Speicher bleiben die letzten RUNS_PER_JOB Läufe pro Job (Status, letzter Lauf); history() liest die Tagesdateien.

Marken-neutral (1.0.164): der Markenname kommt als Parameter (brand), die Status-Codes sind englisch
(ok, running, error, late, off; behind ist für Marken mit Rückstand reserviert). api() liefert den
Vertrag für GET /api/internal/jobs (Jobs-Hub, api 1).

Job Monitor (Erweiterung von api 1, ohne neue api-Nummer):
  - Pausieren: set_paused() hält den Zustand in jobs.json ("paused"), er übersteht Neustart und Deploy.
    Ein pausierter Job läuft nie (17.12.2026, Auftrag Roger): nicht nach Takt, nicht von Hand. run_now() wirft
    JobPaused (Route run → 409, Msg jobPaused), _run() prüft die Pause direkt vor dem Start noch einmal.
    Er gilt nicht als überfällig, Status off.
    Aktion "pause" und die Felder paused/paused_since/paused_by meldet api() nur mit pause_api=True,
    also erst, wenn die Marke die Route POST /api/internal/jobs/<key>/pause hat.
  - history(since=…): nur Läufe mit Start strikt nach since; runs_args() prüft die Abfrage (ValueError → 400).
  - Feste Uhrzeit: add(..., at="07:00") läuft einmal am Tag zur eingestellten Lokalzeit (kind fest, Feld at,
    Aktion "at"); set_at() ändert sie und speichert in jobs.json.
  - Umschalten Häufigkeit ↔ feste Uhrzeit: Jobs mit Takt oder fester Uhrzeit (und eigener Funktion) melden beide
    Aktionen "every" und "at", ausser add(..., switch=False). set_every() auf einem Job mit Uhrzeit stellt ihn auf
    Takt um, set_at() auf einem Takt-Job auf feste Uhrzeit (jobs.json "mode"). kind folgt dem Modus (takt/fest).
    Ohne Wert (minutes bzw. at null) gilt der zuletzt gespeicherte Takt bzw. die zuletzt gespeicherte Uhrzeit.
  - history(key, day="JJJJ-MM-TT"): alle Läufe dieses Tages (ohne Grenze n), Tag ausserhalb RUNS_DAYS → leer.
    days(key=""): Tage mit Läufen (day, runs, errors, duration), neueste zuerst, ohne key alle Jobs zusammen.
    runs_query()/days_query() prüfen die Abfrage für GET /api/internal/jobs/runs bzw. …/jobs/days (ValueError → 400).
  - recent_items(): fertige Aufträge für queue.recent (höchstens 20, 7 Tage, ohne Pfade/Mails/IPs/Tokens im Fehler).
"""
import json
import os
import re
import threading
import time
from collections import deque
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

RUNS_KEEP = 300  # höchstes n der alten Abfrage runs?n= (Marken prüfen damit)
RUNS_DAYS = 90  # Tagesdateien, heute eingeschlossen
RUNS_PER_JOB = 50  # im Speicher pro Job
MAX_MIN = 7 * 24 * 60
FIRST_DELAY = 10  # Sekunden nach dem Start bis zum ersten Lauf (wie bisher)
RUNS_MAX_N = 100   # runs ohne since
RUNS_MAX_SINCE = 1000  # runs mit since
RECENT_MAX = 20
RECENT_DAYS = 7
DEFAULT_AT = "03:00"  # Uhrzeit, wenn ein Takt-Job zum ersten Mal auf feste Uhrzeit umgestellt wird


class JobPaused(ValueError):
    """run_now() auf einem pausierten Job. Unterklasse von ValueError, damit alte Routen weiter 400 statt 500 geben;
    Routen sollen JobPaused vorher fangen und 409 {"error": "jobPaused"} antworten."""


def stamp(t=None):
    return datetime.fromtimestamp(t if t is not None else time.time()).astimezone().isoformat(timespec="seconds")


class Jobs:
    def __init__(self, data_dir, default_min, log, ntfy_url="", ntfy_token="", tick=2, brand="Smart Albums",
                 pause_api=False, audit=None):
        self.file = os.path.join(data_dir, "jobs.json")
        self.runs_file = os.path.join(data_dir, "job-runs.jsonl")  # alt, nur noch für die Übernahme
        self.runs_dir = os.path.join(data_dir, "job-runs")
        self.default_min = max(0, int(default_min))
        self.log = log
        self.env_url = (ntfy_url or "").strip()
        self.token = (ntfy_token or "").strip()
        self.tick = tick
        self.brand = brand
        self.pause_api = pause_api  # True, sobald die Marke POST …/jobs/<key>/pause anbietet
        self.audit = audit  # optional audit(who, what): Protokolleintrag der Marke bei Pausieren/Fortsetzen/Uhrzeit
        self.lock = threading.RLock()
        self.order = []
        self.jobs = {}
        self.state = {}
        self.cfg = self._load()
        self.flock = threading.Lock()
        self.recent = {}  # key → deque der letzten RUNS_PER_JOB Läufe
        self.day_stats = {}  # JJJJ-MM-TT → {key: [runs, errors, secs]} (Zwischenspeicher für days())
        self.pruned = None
        self._load_runs()
        self.ntfy_last = None
        self.t0 = time.time()

    # ------------------------------------------------------------ Ablage
    def _load(self):
        try:
            with open(self.file, encoding="utf-8") as f:
                c = json.load(f)
        except (OSError, ValueError):
            c = {}
        c.setdefault("every", {})
        c.setdefault("ntfy", {})
        c.setdefault("seen", {})
        c.setdefault("notify", {})
        c.setdefault("paused", {})
        c.setdefault("at", {})
        c.setdefault("mode", {})
        return c

    def _save(self):
        tmp = self.file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.cfg, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.file)

    # ------------------------------------------------------------ Laufprotokoll (Tagesdateien)
    def _day_path(self, day):
        return os.path.join(self.runs_dir, day + ".jsonl")

    def _days_on_disk(self):
        """Vorhandene Tage, neueste zuerst."""
        try:
            names = os.listdir(self.runs_dir)
        except OSError:
            return []
        return sorted((n[:-6] for n in names if n.endswith(".jsonl") and _DAY.fullmatch(n[:-6])), reverse=True)

    @staticmethod
    def _read_day_file(path):
        out = []
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass
        except OSError:
            pass
        return out

    def _migrate(self):
        """Alte job-runs.jsonl einmal in Tagesdateien übernehmen, danach als .bak liegen lassen."""
        if not os.path.exists(self.runs_file):
            return
        old = self._read_day_file(self.runs_file)
        first = _first_day()
        by_day = {}
        for r in old:
            d = _run_day(r)
            if d and d >= first:
                by_day.setdefault(d, []).append(r)
        try:
            os.makedirs(self.runs_dir, exist_ok=True)
            for d, rs in by_day.items():
                with open(self._day_path(d), "a", encoding="utf-8") as f:
                    f.writelines(json.dumps(x, ensure_ascii=False) + "\n" for x in rs)
            os.replace(self.runs_file, self.runs_file + ".bak")
        except OSError as e:
            self.log(f"Jobs: alte Läufe nicht übernommen: {e}")

    def _load_runs(self):
        self._migrate()
        self._prune()
        for d in reversed(self._days_on_disk()):
            for r in self._read_day_file(self._day_path(d)):
                k = r.get("job")
                if k:
                    self.recent.setdefault(k, deque(maxlen=RUNS_PER_JOB)).append(r)

    def _prune(self):
        """Tagesdateien älter als RUNS_DAYS löschen (höchstens einmal pro Tag)."""
        today = _today()
        if self.pruned == today:
            return
        self.pruned = today
        first = _first_day()
        for d in self._days_on_disk():
            if d < first:
                try:
                    os.remove(self._day_path(d))
                except OSError as e:
                    self.log(f"Jobs: alte Läufe nicht gelöscht: {e}")
                self.day_stats.pop(d, None)

    @property
    def runs(self):
        """Läufe im Speicher (die letzten RUNS_PER_JOB pro Job), älteste zuerst."""
        with self.lock:
            rs = [r for q in self.recent.values() for r in q]
        return sorted(rs, key=lambda r: str(r.get("start") or ""))

    def _add_run(self, r):
        d = _run_day(r) or _today()
        with self.lock:
            self.recent.setdefault(r.get("job"), deque(maxlen=RUNS_PER_JOB)).append(r)
            if d in self.day_stats:
                _count(self.day_stats[d], r)
        with self.flock:
            try:
                self._prune()
                os.makedirs(self.runs_dir, exist_ok=True)
                with open(self._day_path(d), "a", encoding="utf-8") as f:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
            except OSError as e:
                self.log(f"Jobs: Laufprotokoll nicht geschrieben: {e}")

    # ------------------------------------------------------------ Jobs anmelden
    def add(self, key, name, desc, fn, kind="takt", every=None, enabled=None, overdue=True, at=None, switch=True):
        """kind: takt (Takt hier einstellbar), fest (fester Takt, z.B. jede Minute), extern (läuft woanders, hier nur beobachtet).
        at="HH:MM": einmal am Tag zu dieser Lokalzeit (Vorgabe, in jobs.json überschreibbar); kind ist dann fest.
        switch: Häufigkeit und feste Uhrzeit hier umschaltbar (nur Takt- oder Uhrzeit-Jobs mit Funktion)."""
        base = "at" if at is not None else "every" if kind == "takt" else None
        if at is not None:
            _hm(at)
            kind, every = "fest", 1440
        self.order.append(key)
        self.jobs[key] = {"name": name, "desc": desc, "fn": fn, "kind": kind, "fixed": every, "enabled": enabled, "overdue": overdue,
                          "at": at, "base": base, "switch": bool(switch and fn and base)}
        q = self.recent.get(key)
        last = q[-1] if q else None
        self.state[key] = {"running": False, "started": None, "again": False, "last": last,
                           "next": None,
                           "bad": bool(last and not last.get("ok")), "errs": sorted(last.get("errors") or []) if last else [],
                           "late": False, "check": None}
        self.state[key]["next"] = _next_at(self.at(key)) if self.timed(key) else self.t0 + FIRST_DELAY if self.kind(key) == "takt" else None

    # ------------------------------------------------------------ Feste Uhrzeit
    def mode(self, key):
        """every (Takt), at (feste Uhrzeit) oder None (fester Takt/extern)."""
        j = self.jobs[key]
        m = self.cfg["mode"].get(key) if j.get("switch") else None
        return m if m in ("every", "at") else j.get("base")

    def timed(self, key):
        return self.mode(key) == "at"

    def kind(self, key):
        """kind nach aussen: folgt dem Modus, sonst wie bei add()."""
        m = self.mode(key)
        return "fest" if m == "at" else "takt" if m == "every" else self.jobs[key]["kind"]

    def at(self, key):
        """Eingestellte Uhrzeit HH:MM eines Jobs mit fester Uhrzeit, sonst None."""
        if not self.timed(key):
            return None
        v = self.cfg["at"].get(key)
        try:
            _hm(v)
            return v
        except ValueError:
            return self.jobs[key]["at"] or DEFAULT_AT

    def set_at(self, key, hhmm, by=""):
        if key not in self.jobs or not (self.timed(key) or self.jobs[key].get("switch")):
            raise ValueError("Dieser Job hat keine feste Uhrzeit")
        if hhmm is None:  # nur umschalten: letzte Uhrzeit
            hhmm = self.cfg["at"].get(key) or self.jobs[key]["at"] or DEFAULT_AT
        hh, mm = _hm(hhmm)
        hhmm = f"{hh:02d}:{mm:02d}"
        with self.lock:
            self.cfg["at"][key] = hhmm
            if self.jobs[key].get("switch"):
                self.cfg["mode"][key] = "at"
            self.state[key]["late"] = False
            self._save()
            st = self.state[key]
            if not st["running"]:
                st["next"] = _next_at(hhmm)
        self._audit(by, f"Job ‹{self.jobs[key]['name']}› Uhrzeit {hhmm}")
        return hhmm

    # ------------------------------------------------------------ Pausieren
    def pausable(self, key):
        j = self.jobs[key]
        return j["kind"] != "extern" and bool(j["fn"]) and self.mode(key) is not None

    def paused(self, key):
        return key in self.cfg["paused"]

    def set_paused(self, key, paused, by=""):
        """Pausieren oder fortsetzen. by: Benutzername aus dem Hub oder leer (dann «Smart Albums» im Protokoll des Hubs).
        Gibt den Job im api()-Format zurück. ValueError, wenn der Job nicht pausierbar ist."""
        if key not in self.jobs or not self.pausable(key):
            raise ValueError("Diesen Job kann man nicht pausieren")
        if not isinstance(paused, bool):
            raise ValueError("paused: true oder false")
        changed = paused != self.paused(key)
        with self.lock:
            st = self.state[key]
            if paused and changed:
                self.cfg["paused"][key] = {"since": stamp(), "by": str(by or "Smart Albums")[:80]}
                st["late"] = False
            elif not paused and changed:
                self.cfg["paused"].pop(key, None)
                if not st["running"]:
                    if self.timed(key):
                        st["next"] = _next_at(self.at(key))
                    else:
                        m = self.every(key)
                        base = (self._t(st["last"].get("end")) if st["last"] else None) or time.time()
                        st["next"] = max(time.time() + 5, base + m * 60) if m else None
            if changed:
                self._save()
        if changed:
            self._audit(by, f"Job ‹{self.jobs[key]['name']}› {'pausiert' if paused else 'fortgesetzt'}")
        return self.api_job(key)

    def _audit(self, by, what):
        if self.audit:
            try:
                self.audit(by or "Smart Albums", what)
            except Exception as e:  # noqa: BLE001
                self.log(f"Jobs: Protokoll nicht geschrieben: {e}")

    def every(self, key):
        j = self.jobs[key]
        if self.timed(key):
            return 1440
        if self.kind(key) != "takt":
            return j["fixed"]
        v = self.cfg["every"].get(key)
        return self.default_min if v is None else v

    def set_every(self, key, minutes):
        if key not in self.jobs or not (self.mode(key) == "every" or self.jobs[key].get("switch")):
            raise ValueError("Diesen Job kann man hier nicht einstellen")
        if minutes is None:  # nur umschalten: letzter Takt
            minutes = self.cfg["every"].get(key)
            minutes = self.default_min if minutes is None else minutes
        if isinstance(minutes, bool) or not isinstance(minutes, int) or not 0 <= minutes <= MAX_MIN:
            raise ValueError(f"Takt: Minuten von 0 bis {MAX_MIN}")
        with self.lock:
            self.cfg["every"][key] = minutes
            if self.jobs[key].get("switch"):
                self.cfg["mode"][key] = "every"
            self._save()
            st = self.state[key]
            if minutes and not st["running"] and not self.paused(key):
                base = (self._t(st["last"].get("end")) if st["last"] else None) or time.time()
                st["next"] = max(time.time() + 5, base + minutes * 60)
            st["late"] = False

    def notify_cfg(self, key):
        """Meldungen pro Job (1.0.92): err = Fehler, überfällig, wieder in Ordnung; ok = jeder Lauf ohne Fehler."""
        c = self.cfg["notify"].get(key) or {}
        ok = bool(c.get("ok", False)) and (self.kind(key) != "fest" or self.timed(key))
        return {"err": bool(c.get("err", True)), "ok": ok}

    def set_notify(self, key, ok=None, err=None):
        if key not in self.jobs:
            raise ValueError("Unbekannter Job")
        for v in (ok, err):
            if v is not None and not isinstance(v, bool):
                raise ValueError("Meldungen: ja oder nein")
        if ok and self.kind(key) == "fest" and not self.timed(key):
            raise ValueError("Dieser Job läuft jede Minute, eine Meldung bei Erfolg geht hier nicht")
        with self.lock:
            c = self.notify_cfg(key)
            if ok is not None:
                c["ok"] = ok
            if err is not None:
                c["err"] = err
            self.cfg["notify"][key] = c
            self._save()
        return c

    @staticmethod
    def _t(s):
        try:
            return datetime.fromisoformat(s).timestamp()
        except (TypeError, ValueError):
            return None

    # ------------------------------------------------------------ Ausführen
    def run_now(self, key, trigger="von Hand"):
        if key not in self.jobs or self.jobs[key]["kind"] == "extern" or not self.jobs[key]["fn"]:
            raise ValueError("Diesen Job kann man hier nicht starten")
        if self.paused(key):
            raise JobPaused("Dieser Job ist pausiert. Zuerst «Fortsetzen» wählen.")
        with self.lock:
            st = self.state[key]
            if st["running"]:
                st["again"] = True  # danach gleich noch einmal, er könnte die Änderung verpasst haben
                return False
            st["running"], st["started"] = True, time.time()
        threading.Thread(target=self._run, args=(key, trigger), daemon=True).start()
        return True

    def _run(self, key, trigger):
        j, st = self.jobs[key], self.state[key]
        if self.paused(key):  # zwischen run_now und Start pausiert: nicht laufen, nichts protokollieren
            with self.lock:
                st["running"], st["started"], st["again"] = False, None, False
            return
        t0 = time.time()
        try:
            res = j["fn"]() or {}
            ok = not res.get("errors")
        except Exception as e:  # noqa: BLE001
            res, ok = {"summary": "Abgebrochen", "errors": [f"{type(e).__name__}: {e}"[:300]]}, False
        t1 = time.time()
        r = {"job": key, "start": stamp(t0), "end": stamp(t1), "secs": round(t1 - t0, 1), "ok": ok, "trigger": trigger,
             "summary": str(res.get("summary") or "")[:300], "errors": [str(x)[:300] for x in (res.get("errors") or [])][:30],
             "details": [str(x)[:300] for x in (res.get("details") or [])][:300]}
        self._add_run(r)
        self.log(f"Job {j['name']}: {r['summary']}{' – ' + str(len(r['errors'])) + ' Fehler' if r['errors'] else ''} ({r['secs']}s)")
        with self.lock:
            st["last"], st["running"], st["started"], st["late"] = r, False, None, False
            if self.timed(key):
                st["next"] = _next_at(self.at(key))
            else:
                m = self.every(key)
                st["next"] = t1 + m * 60 if m else None
            again, st["again"] = st["again"], False
        self._judge(key, r["errors"], r["summary"], run=True)
        if again and not self.paused(key):
            try:
                self.run_now(key, trigger)
            except ValueError:
                pass

    def record(self, key, start, end, ok, summary, errors=(), details=(), trigger="zeitplan"):
        """Lauf eines externen Jobs (Album Creator) ins Laufprotokoll übernehmen."""
        t0, t1 = self._t(start), self._t(end)
        r = {"job": key, "start": start or end, "end": end, "secs": round(t1 - t0, 1) if t0 and t1 else None, "ok": ok,
             "trigger": trigger, "summary": str(summary)[:300], "errors": [str(x)[:300] for x in errors][:30],
             "details": [str(x)[:300] for x in details][:300]}
        self._add_run(r)
        with self.lock:
            self.state[key]["last"] = r
        self._judge(key, r["errors"], r["summary"], run=True)

    def mark(self, key, errors, summary=""):
        """Zustand eines Jobs ohne eigenen Lauf-Eintrag (Links freischalten jede Minute, Erreichbarkeit)."""
        with self.lock:
            self.state[key]["check"] = stamp()
        self._judge(key, list(errors), summary)

    # ------------------------------------------------------------ Überwachung
    def _judge(self, key, errors, summary, run=False):
        """Fehler-Meldung nur beim Wechsel: neu mit Fehler, andere Fehler, wieder in Ordnung.
        run=True: ein echter Lauf; ohne Fehler gibt es dann die Erfolgsmeldung, falls für den Job eingeschaltet."""
        name, want = self.jobs[key]["name"], self.notify_cfg(key)
        with self.lock:
            st = self.state[key]
            errs = sorted(errors)
            was_bad, old = st["bad"], st["errs"]
            st["bad"], st["errs"] = bool(errs), errs
        if errs and (not was_bad or errs != old) and want["err"]:
            body = (summary + "\n" if summary else "") + "\n".join("• " + e for e in errs[:5]) + (f"\n… und {len(errs) - 5} weitere" if len(errs) > 5 else "")
            self.notify(f"{self.brand}: {name} mit Fehler", body, prio=4, tags=["warning"])
        elif was_bad and not errs and want["err"]:
            self.notify(f"{self.brand}: {name} wieder in Ordnung", summary or "Der letzte Lauf hatte keine Fehler.", prio=2, tags=["white_check_mark"])
        elif run and not errs and want["ok"]:
            self.notify(f"{self.brand}: {name} erfolgreich", summary or "Der Lauf hatte keine Fehler.", prio=2, tags=["white_check_mark"])

    def _watch(self):
        """Überfällig: lange kein Lauf, oder ein Lauf hängt. Eine Meldung, bis er wieder läuft."""
        now = time.time()
        for key in self.order:
            j, st = self.jobs[key], self.state[key]
            m = self.every(key)
            if self.kind(key) != "takt" or not m or not j["overdue"] or self.paused(key):
                st["late"] = st["late"] and not self.paused(key)
                continue
            limit = max(3 * m * 60, 15 * 60)
            if st["running"]:
                late = now - (st["started"] or now) > max(limit, 60 * 60)
                what = "läuft seit über " + _dur(max(limit, 3600))
            else:
                last = self._t(st["last"].get("end")) if st["last"] else None
                late = now - (last or self.t0) > limit + 10 * 60 and now - self.t0 > limit
                what = "lief seit über " + _dur(limit) + " nicht mehr"
            if late and not st["late"]:
                st["late"] = True
                if self.notify_cfg(key)["err"]:
                    self.notify(f"{self.brand}: {j['name']} überfällig", f"Der Job {what} (Takt {_every(m)}).", prio=4, tags=["hourglass"])

    def loop(self):
        """Hintergrund: fällige Jobs starten, Überfälliges melden."""
        while True:
            try:
                now = time.time()
                for key in self.order:
                    j, st = self.jobs[key], self.state[key]
                    timed = self.timed(key)
                    if (self.kind(key) != "takt" and not timed) or st["running"] or not self.every(key) or not st["next"] or now < st["next"]:
                        continue
                    if self.paused(key):
                        continue
                    if j["enabled"] and not j["enabled"]():
                        st["next"] = _next_at(self.at(key)) if timed else now + self.every(key) * 60
                        continue
                    self.run_now(key, "zeitplan")
                self._watch()
            except Exception as e:  # noqa: BLE001
                self.log(f"Jobs: {e}")
            time.sleep(self.tick)

    # ------------------------------------------------------------ ntfy
    def ntfy_url(self):
        return (self.cfg["ntfy"].get("url") or self.env_url or "").strip()

    def set_ntfy(self, url):
        url = (url or "").strip()
        if url:
            p = urllib.parse.urlsplit(url)
            if p.scheme not in ("http", "https") or not p.netloc or not p.path.strip("/") or "/" in p.path.strip("/"):
                raise ValueError("ntfy: Adresse mit Thema angeben, z.B. https://ntfy.example.ch/meine-marke")
        with self.lock:
            self.cfg["ntfy"]["url"] = url
            self._save()

    def notify(self, title, message, prio=3, tags=(), wait=False):
        url = self.ntfy_url()
        if not url:
            return {"ok": False, "error": "Keine ntfy-Adresse eingetragen"}
        p = urllib.parse.urlsplit(url)
        body = json.dumps({"topic": p.path.strip("/"), "title": title, "message": message, "priority": prio, "tags": list(tags)}).encode()
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request(f"{p.scheme}://{p.netloc}/", data=body, method="POST", headers=headers)

        def send():
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    r.read()
                res = {"ok": True, "when": stamp(), "title": title}
            except urllib.error.HTTPError as e:
                res = {"ok": False, "when": stamp(), "title": title, "error": f"ntfy antwortet {e.code} {e.reason}"}
            except (OSError, ValueError) as e:
                res = {"ok": False, "when": stamp(), "title": title, "error": f"ntfy nicht erreichbar: {e}"[:200]}
            self.ntfy_last = res
            if not res["ok"]:
                self.log(f"Jobs: {res['error']}")
            return res
        if wait:
            return send()
        threading.Thread(target=send, daemon=True).start()
        return {"ok": True}

    # ------------------------------------------------------------ Anzeige
    def status(self, extra=None):
        out = []
        for key in self.order:
            j, st = self.jobs[key], self.state[key]
            m = self.every(key)
            if st["running"]:
                s = "running"
            elif self.paused(key):
                s = "off"
            elif st["bad"]:
                s = "error"
            elif st["late"]:
                s = "late"
            elif self.kind(key) == "takt" and not m:
                s = "off"
            else:
                s = "ok"
            out.append({"key": key, "name": j["name"], "desc": j["desc"], "kind": self.kind(key), "every": m,
                        "status": s, "running": st["running"], "started": stamp(st["started"]) if st["started"] else None,
                        "next": stamp(st["next"]) if st["next"] and m and (self.kind(key) == "takt" or self.timed(key))
                        and not self.paused(key) else None,
                        "last": st["last"] and {k: v for k, v in st["last"].items() if k != "details"},
                        "errors": st["errs"], "check": st["check"], "notify": self.notify_cfg(key), "actions": self.actions(key),
                        **self._pause_fields(key), **({"at": self.at(key)} if self.timed(key) else {}),
                        **((extra or {}).get(key) or {})})
            if out[-1].get("running"):
                out[-1]["status"] = "running"
        return {"jobs": out, "ntfy": {"url": self.ntfy_url(), "token": bool(self.token), "fromEnv": bool(self.env_url and not self.cfg["ntfy"].get("url")),
                                      "last": self.ntfy_last}}

    def actions(self, key):
        """Welche Knöpfe ein Hub zeigen darf: run (Funktion hier), every (Takt hier einstellbar)."""
        j = self.jobs[key]
        if j["kind"] == "extern" or not j["fn"]:
            return []
        if j.get("switch"):
            a = ["run", "every", "at"]
        else:
            a = ["run", "every"] if self.kind(key) == "takt" else ["run", "at"] if self.timed(key) else ["run"]
        if self.pause_api and self.pausable(key):
            a.append("pause")
        return a

    def _pause_fields(self, key):
        if not self.pause_api or not self.pausable(key):
            return {}
        p = self.cfg["paused"].get(key)
        return {"paused": bool(p), "paused_since": p and p.get("since"), "paused_by": p and p.get("by")}

    API_FIELDS = ("key", "name", "desc", "kind", "every", "status", "running", "started", "next", "last", "errors", "actions")
    LAST_FIELDS = ("start", "end", "secs", "ok", "trigger", "summary", "errors")
    OPT_FIELDS = ("paused", "paused_since", "paused_by", "at", "max_secs", "min_every", "max_every")

    def api(self, brand, version, instance="app", extra=None, queue=None):
        """Vertrag GET /api/internal/jobs (api 1): nur Zustand aus dem Speicher, ohne ntfy-Adresse und Meldungen.
        brand ist der kurze Marken-Code (smart, mosaik, …), queue nur mitgeben, wenn es Aufträge gibt."""
        jobs = []
        for x in self.status(extra)["jobs"]:
            j = {k: x.get(k) for k in self.API_FIELDS}
            j.update({k: x[k] for k in self.OPT_FIELDS if k in x})
            j["last"] = x["last"] and {k: x["last"].get(k) for k in self.LAST_FIELDS}
            jobs.append(j)
        out = {"api": 1, "brand": brand, "instance": instance, "version": version, "jobs": jobs}
        if queue:
            out["queue"] = queue
        return out

    def api_job(self, key, extra=None):
        """Ein Job im api()-Format (Antwort auf POST …/pause)."""
        x = next(j for j in self.status(extra)["jobs"] if j["key"] == key)
        j = {k: x.get(k) for k in self.API_FIELDS}
        j.update({k: x[k] for k in self.OPT_FIELDS if k in x})
        j["last"] = x["last"] and {k: x["last"].get(k) for k in self.LAST_FIELDS}
        return j

    def history(self, key="", n=100, since=None, day=None):
        """Läufe, die neuesten zuerst. since (ISO, ohne Zone = Lokalzeit): nur Start strikt danach.
        day (JJJJ-MM-TT): alle Läufe dieses Tages, n gilt dann nicht; ein Tag ausserhalb RUNS_DAYS gibt keine Läufe."""
        if day is not None:
            if since is not None:
                raise ValueError("day und since nicht zusammen")
            day = _check_day(day)
            if day < _first_day() or day > _today():
                return {"runs": []}
            rs = [r for r in self._read_day_file(self._day_path(day)) if not key or r.get("job") == key]
            rs.sort(key=lambda r: self._t(r.get("start")) or 0, reverse=True)
            return {"runs": rs}
        t = None
        if since is not None:
            t = _iso(since)
            if t is None:
                raise ValueError("since: Zeitpunkt im ISO-Format")
        first = _first_day()
        if t is not None:
            first = max(first, (datetime.fromtimestamp(t) - timedelta(days=1)).strftime("%Y-%m-%d"))  # Zone/Tageswechsel
        rs = []
        for d in self._days_on_disk():
            if d < first:
                break
            day_rs = []
            for r in self._read_day_file(self._day_path(d)):
                if key and r.get("job") != key:
                    continue
                if t is not None:
                    s = self._t(r.get("start"))
                    if s is None or s <= t:
                        continue
                day_rs.append(r)
            day_rs.sort(key=lambda r: self._t(r.get("start")) or 0, reverse=True)
            rs.extend(day_rs[:n - len(rs)])
            if len(rs) >= n:
                break
        return {"runs": rs}

    def days(self, key=""):
        """Tage mit Läufen innerhalb RUNS_DAYS, neueste zuerst: day, runs, errors (Läufe mit Fehler), duration (Sekunden)."""
        out = []
        today, first = _today(), _first_day()
        for d in self._days_on_disk():
            if d < first:
                break
            with self.lock:
                st = self.day_stats.get(d)
            if st is None:
                st = {}
                for r in self._read_day_file(self._day_path(d)):
                    _count(st, r)
                if d <= today:
                    with self.lock:
                        self.day_stats[d] = st
            rows = [v for k, v in st.items() if not key or k == key]
            runs = sum(v[0] for v in rows)
            if runs:
                out.append({"day": d, "runs": runs, "errors": sum(v[1] for v in rows), "duration": round(sum(v[2] for v in rows), 1)})
        return {"days": out}

    @staticmethod
    def runs_query(q):
        """Abfrage für GET /api/internal/jobs/runs (q wie parse_qs oder dict) → kwargs für history(), ValueError → 400.
        Ohne day wie runs_args(); mit day: job, day (JJJJ-MM-TT), n und since nicht erlaubt."""
        g = _q(q)
        day = g("day")
        if day not in (None, ""):
            if g("since") not in (None, ""):
                raise ValueError("day und since nicht zusammen")
            if g("n") not in (None, ""):
                raise ValueError("day und n nicht zusammen")
            return {"key": g("job") or "", "day": _check_day(day)}
        job, n, since = Jobs.runs_args(g("job"), g("n"), g("since"))
        return {"key": job, "n": n, "since": since}

    @staticmethod
    def days_query(q):
        """Abfrage für GET /api/internal/jobs/days (job optional) → kwargs für days()."""
        return {"key": _q(q)("job") or ""}

    @staticmethod
    def runs_args(job="", n=None, since=None):
        """Abfrage für GET /api/internal/jobs/runs prüfen: gibt (job, n, since) zurück, ValueError → 400.
        n ohne since 1..100 (Vorgabe 100), mit since 1..1000 (Vorgabe 1000); leeres n gilt als keine Angabe."""
        since = None if since in (None, "") else since
        top = RUNS_MAX_SINCE if since is not None else RUNS_MAX_N
        if since is not None and _iso(since) is None:
            raise ValueError("since: Zeitpunkt im ISO-Format")
        if n in (None, ""):
            n = top
        else:
            try:
                n = int(str(n).strip(), 10)
            except ValueError:
                raise ValueError(f"n: ganze Zahl von 1 bis {top}") from None
            if not 1 <= n <= top:
                raise ValueError(f"n: ganze Zahl von 1 bis {top}")
        return (job or ""), n, since


def _every(m):
    return {5: "alle 5 Minuten", 15: "alle 15 Minuten", 30: "alle 30 Minuten", 60: "jede Stunde", 120: "alle 2 Stunden",
            360: "alle 6 Stunden", 720: "alle 12 Stunden", 1440: "einmal am Tag"}.get(m, f"alle {m} Minuten")


def _dur(sec):
    return f"{sec // 3600} Stunden" if sec >= 7200 else f"{sec // 60} Minuten"


def _hm(v):
    """'HH:MM' → (h, m), sonst ValueError."""
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", str(v or "").strip())
    if not m:
        raise ValueError("Uhrzeit: HH:MM, z.B. 07:00")
    return int(m.group(1)), int(m.group(2))


def _next_at(hhmm, now=None):
    """Nächster Zeitpunkt (epoch) zur Lokalzeit hhmm, strikt nach now."""
    h, m = _hm(hhmm)
    base = datetime.fromtimestamp(now if now is not None else time.time())
    t = base.replace(hour=h, minute=m, second=0, microsecond=0)
    if t <= base:
        t += timedelta(days=1)
    return t.timestamp()


def _iso(s):
    try:
        return datetime.fromisoformat(str(s).strip().replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def _today():
    return datetime.now().strftime("%Y-%m-%d")


def _first_day():
    """Ältester Tag, der noch aufbewahrt wird (RUNS_DAYS Tage, heute eingeschlossen)."""
    return (datetime.now() - timedelta(days=RUNS_DAYS - 1)).strftime("%Y-%m-%d")


def _check_day(v):
    v = str(v or "").strip()
    try:
        if not _DAY.fullmatch(v):
            raise ValueError
        datetime.strptime(v, "%Y-%m-%d")
    except ValueError:
        raise ValueError("day: Datum JJJJ-MM-TT") from None
    return v


def _run_day(r):
    """Lokaler Tag eines Laufs nach seinem Start (Ende als Ersatz)."""
    t = _iso(r.get("start") or r.get("end") or "")
    return datetime.fromtimestamp(t).strftime("%Y-%m-%d") if t is not None else None


def _count(st, r):
    v = st.setdefault(r.get("job") or "", [0, 0, 0.0])
    v[0] += 1
    v[1] += 0 if r.get("ok") else 1
    v[2] += r.get("secs") or 0


def _q(q):
    """Wert aus parse_qs-dict (Listen) oder einfachem dict."""
    def g(k):
        v = (q or {}).get(k)
        if isinstance(v, (list, tuple)):
            v = v[0] if v else None
        return v
    return g


_SCRUB = [
    (re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+"), "‹Mail›"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b"), "‹IP›"),
    (re.compile(r"(?i)\b(bearer|token|key|apikey|api_key|secret|password|passwort)\b\s*[:=]?\s*\S+"), r"\1 ‹…›"),
    (re.compile(r"https?://\S+"), "‹Adresse›"),
    (re.compile(r"(?:[A-Za-z]:)?(?:[\\/][^\s\\/:*?\"<>|]+){2,}[\\/]?"), "‹Pfad›"),
    (re.compile(r"\b[A-Za-z0-9_-]{32,}\b"), "‹…›"),
]


def clean_error(text, limit=300):
    """Fehlertext für queue.recent: ohne Mail-Adressen, IPs, Tokens, Adressen und Pfade."""
    t = str(text or "")
    for rx, rep in _SCRUB:
        t = rx.sub(rep, t)
    return t[:limit]


def recent_items(items, now=None, guest_title=None):
    """Fertige Aufträge für queue.recent: höchstens 20 der letzten 7 Tage, die neuesten zuerst, nur Vertragsfelder.
    items: dicts mit id, title, kind, by, started, ended, secs, state (done/failed/cancelled), error, guest, retry.
    guest_title: neutraler Titel für Gast-Aufträge (Kiosk, z.B. «Puzzle (Gast)»); by ist bei Gästen «Gast»."""
    lim = (now if now is not None else time.time()) - RECENT_DAYS * 86400
    out = []
    for x in items or []:
        if not isinstance(x, dict) or x.get("state") not in ("done", "failed", "cancelled"):
            continue
        end = _iso(x.get("ended")) or _iso(x.get("started"))
        if end is None or end < lim:
            continue
        guest = bool(x.get("guest"))
        r = {"id": str(x.get("id") or ""), "title": (guest_title or "Gast") if guest else str(x.get("title") or "")[:120],
             "kind": str(x.get("kind") or ""), "by": "Gast" if guest else str(x.get("by") or "")[:80],
             "started": x.get("started"), "ended": x.get("ended"), "secs": x.get("secs"), "state": x["state"],
             "actions": ["retry"] if x["state"] == "failed" and x.get("retry") else []}
        if x["state"] == "failed":
            r["error"] = clean_error(x.get("error") or "Auftrag fehlgeschlagen")
        out.append((end, r))
    out.sort(key=lambda e: e[0], reverse=True)
    return [r for _, r in out[:RECENT_MAX]]
