"""Hintergrund-Jobs (1.0.89): Takt pro Job einstellbar, Laufprotokoll, Meldung per ntfy bei Fehlern.

Ein Job ist eine Funktion, die ein dict zurückgibt: {"summary": str, "errors": [str], "details": [str]}.
Eine Ausnahme zählt als Fehler. Gespeichert wird in DATA_DIR:
  jobs.json       Takt pro Job, ntfy-Adresse, Meldungen pro Job (1.0.92), zuletzt gesehener Lauf externer Jobs
  job-runs.jsonl  ein Lauf pro Zeile, die letzten RUNS_KEEP bleiben
"""
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

RUNS_KEEP = 300
MAX_MIN = 7 * 24 * 60
FIRST_DELAY = 10  # Sekunden nach dem Start bis zum ersten Lauf (wie bisher)


def stamp(t=None):
    return datetime.fromtimestamp(t if t is not None else time.time()).astimezone().isoformat(timespec="seconds")


class Jobs:
    def __init__(self, data_dir, default_min, log, ntfy_url="", ntfy_token="", tick=2):
        self.file = os.path.join(data_dir, "jobs.json")
        self.runs_file = os.path.join(data_dir, "job-runs.jsonl")
        self.default_min = max(0, int(default_min))
        self.log = log
        self.env_url = (ntfy_url or "").strip()
        self.token = (ntfy_token or "").strip()
        self.tick = tick
        self.lock = threading.RLock()
        self.order = []
        self.jobs = {}
        self.state = {}
        self.cfg = self._load()
        self.runs = self._load_runs()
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
        return c

    def _save(self):
        tmp = self.file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.cfg, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.file)

    def _load_runs(self):
        out = []
        try:
            with open(self.runs_file, encoding="utf-8") as f:
                for line in f:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass
        except OSError:
            pass
        return out[-RUNS_KEEP:]

    def _add_run(self, r):
        with self.lock:
            self.runs.append(r)
            try:
                if len(self.runs) > RUNS_KEEP + 50:
                    self.runs = self.runs[-RUNS_KEEP:]
                    tmp = self.runs_file + ".tmp"
                    with open(tmp, "w", encoding="utf-8") as f:
                        f.writelines(json.dumps(x, ensure_ascii=False) + "\n" for x in self.runs)
                    os.replace(tmp, self.runs_file)
                else:
                    with open(self.runs_file, "a", encoding="utf-8") as f:
                        f.write(json.dumps(r, ensure_ascii=False) + "\n")
            except OSError as e:
                self.log(f"Jobs: Laufprotokoll nicht geschrieben: {e}")

    # ------------------------------------------------------------ Jobs anmelden
    def add(self, key, name, desc, fn, kind="takt", every=None, enabled=None, overdue=True):
        """kind: takt (Takt hier einstellbar), fest (fester Takt, z.B. jede Minute), extern (läuft woanders, hier nur beobachtet)."""
        self.order.append(key)
        self.jobs[key] = {"name": name, "desc": desc, "fn": fn, "kind": kind, "fixed": every, "enabled": enabled, "overdue": overdue}
        last = next((r for r in reversed(self.runs) if r.get("job") == key), None)
        self.state[key] = {"running": False, "started": None, "again": False, "last": last,
                           "next": self.t0 + FIRST_DELAY if kind == "takt" else None,
                           "bad": bool(last and not last.get("ok")), "errs": sorted(last.get("errors") or []) if last else [],
                           "late": False, "check": None}

    def every(self, key):
        j = self.jobs[key]
        if j["kind"] != "takt":
            return j["fixed"]
        v = self.cfg["every"].get(key)
        return self.default_min if v is None else v

    def set_every(self, key, minutes):
        if key not in self.jobs or self.jobs[key]["kind"] != "takt":
            raise ValueError("Diesen Job kann man hier nicht einstellen")
        if isinstance(minutes, bool) or not isinstance(minutes, int) or not 0 <= minutes <= MAX_MIN:
            raise ValueError(f"Takt: Minuten von 0 bis {MAX_MIN}")
        with self.lock:
            self.cfg["every"][key] = minutes
            self._save()
            st = self.state[key]
            if minutes and not st["running"]:
                base = (self._t(st["last"].get("end")) if st["last"] else None) or time.time()
                st["next"] = max(time.time() + 5, base + minutes * 60)
            st["late"] = False

    def notify_cfg(self, key):
        """Meldungen pro Job (1.0.92): err = Fehler, überfällig, wieder in Ordnung; ok = jeder Lauf ohne Fehler."""
        c = self.cfg["notify"].get(key) or {}
        ok = bool(c.get("ok", False)) and self.jobs[key]["kind"] != "fest"
        return {"err": bool(c.get("err", True)), "ok": ok}

    def set_notify(self, key, ok=None, err=None):
        if key not in self.jobs:
            raise ValueError("Unbekannter Job")
        for v in (ok, err):
            if v is not None and not isinstance(v, bool):
                raise ValueError("Meldungen: ja oder nein")
        if ok and self.jobs[key]["kind"] == "fest":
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
        if key not in self.jobs or self.jobs[key]["kind"] == "extern":
            raise ValueError("Unbekannter Job")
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
            m = self.every(key)
            st["next"] = t1 + m * 60 if m else None
            again, st["again"] = st["again"], False
        self._judge(key, r["errors"], r["summary"], run=True)
        if again:
            self.run_now(key, trigger)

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
            self.notify(f"Smart Albums: {name} mit Fehler", body, prio=4, tags=["warning"])
        elif was_bad and not errs and want["err"]:
            self.notify(f"Smart Albums: {name} wieder in Ordnung", summary or "Der letzte Lauf hatte keine Fehler.", prio=2, tags=["white_check_mark"])
        elif run and not errs and want["ok"]:
            self.notify(f"Smart Albums: {name} erfolgreich", summary or "Der Lauf hatte keine Fehler.", prio=2, tags=["white_check_mark"])

    def _watch(self):
        """Überfällig: lange kein Lauf, oder ein Lauf hängt. Eine Meldung, bis er wieder läuft."""
        now = time.time()
        for key in self.order:
            j, st = self.jobs[key], self.state[key]
            m = self.every(key)
            if j["kind"] != "takt" or not m or not j["overdue"]:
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
                    self.notify(f"Smart Albums: {j['name']} überfällig", f"Der Job {what} (Takt {_every(m)}).", prio=4, tags=["hourglass"])

    def loop(self):
        """Hintergrund: fällige Jobs starten, Überfälliges melden."""
        while True:
            try:
                now = time.time()
                for key in self.order:
                    j, st = self.jobs[key], self.state[key]
                    if j["kind"] != "takt" or st["running"] or not self.every(key) or not st["next"] or now < st["next"]:
                        continue
                    if j["enabled"] and not j["enabled"]():
                        st["next"] = now + self.every(key) * 60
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
                raise ValueError("ntfy: Adresse mit Thema angeben, z.B. https://ntfy.example.ch/smart-albums")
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
                s = "läuft"
            elif st["bad"]:
                s = "fehler"
            elif st["late"]:
                s = "überfällig"
            elif j["kind"] == "takt" and not m:
                s = "aus"
            else:
                s = "ok"
            out.append({"key": key, "name": j["name"], "desc": j["desc"], "kind": j["kind"], "every": m,
                        "status": s, "running": st["running"], "started": stamp(st["started"]) if st["started"] else None,
                        "next": stamp(st["next"]) if st["next"] and m and j["kind"] == "takt" else None,
                        "last": st["last"] and {k: v for k, v in st["last"].items() if k != "details"},
                        "errors": st["errs"], "check": st["check"], "notify": self.notify_cfg(key), **((extra or {}).get(key) or {})})
            if out[-1].get("running"):
                out[-1]["status"] = "läuft"
        return {"jobs": out, "ntfy": {"url": self.ntfy_url(), "token": bool(self.token), "fromEnv": bool(self.env_url and not self.cfg["ntfy"].get("url")),
                                      "last": self.ntfy_last}}

    def history(self, key="", n=100):
        rs = [r for r in reversed(self.runs) if not key or r.get("job") == key][:n]
        return {"runs": rs}


def _every(m):
    return {5: "alle 5 Minuten", 15: "alle 15 Minuten", 30: "alle 30 Minuten", 60: "jede Stunde", 120: "alle 2 Stunden",
            360: "alle 6 Stunden", 720: "alle 12 Stunden", 1440: "einmal am Tag"}.get(m, f"alle {m} Minuten")


def _dur(sec):
    return f"{sec // 3600} Stunden" if sec >= 7200 else f"{sec // 60} Minuten"
