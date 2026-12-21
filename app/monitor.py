"""Job Monitor (Konzept Jobs-Hub 9.8, Entscheide 164–174): Verlauf aller Quellen, Kennzahlen, Probleme, Tagesbericht,
Ausfall-Log, Alarm-Schalter und die Nur-Lese-Ansicht (Token, nur im LAN). Nur Standardbibliothek, ohne App testbar.

Ablage im Datenordner:
- hub-runs.jsonl: eine Zeile pro Lauf (kind «lauf») oder fertigem Auftrag (kind «auftrag») jeder Quelle, 90 Tage.
- monitor.json: Stand pro Quelle (cursor), Schalter, Hash des Ansicht-Tokens, Ausfall-Log, verschickte Alarme.
"""
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import statistics
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

DAYS = 90  # Verlauf und Ausfall-Log
OUTLIER_FACTOR = 3  # Ausreisser: mehr als 3× der Median der 20 Läufe davor …
OUTLIER_MIN = 5  # … und erst ab 5 Läufen davor
HANG_MIN_SECS = 1800  # Hängt: 3× der Schnitt der letzten 20 Läufe, mindestens 30 min
HANG_DEFAULT_SECS = 3600  # ohne Verlauf und ohne max_secs: 60 min
BEHIND_SECS = 600  # Im Verzug (orange): nächster Lauf seit 10 min fällig und nichts läuft (wie der Alarm «Job überfällig»)
REPORT_LINES = 10
OUTAGES_MAX = 500

SETTINGS = {"down_kiosk": True, "down_brand": False, "hang": False, "late": False, "report": True}
ORDER_FAILED = "Auftrag fehlgeschlagen"


def ts(v):
    """ISO-Zeitpunkt (mit oder ohne Zone, ohne = Lokalzeit) → Sekunden; Unlesbares → None."""
    if not isinstance(v, str) or not v:
        return None
    try:
        d = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.astimezone()).timestamp()


def iso(t=None):
    return datetime.fromtimestamp(time.time() if t is None else t).astimezone().isoformat(timespec="seconds")


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else None


def _pct(vals, p):
    """Perzentil (nächster Rang) einer sortierten Liste."""
    if not vals:
        return None
    k = max(0, min(len(vals) - 1, int(round(p / 100 * len(vals) + 0.5)) - 1))
    return vals[k]


# ------------------------------------------------------------------ Ablage
class Store:
    def __init__(self, data_dir):
        self.file = os.path.join(data_dir, "hub-runs.jsonl")
        self.cfg_file = os.path.join(data_dir, "monitor.json")
        self.lock = threading.RLock()
        self.rows = []
        self.seen = set()
        self.pruned = None
        self.cfg = self._load_cfg()
        self._load_rows()

    # Zustand
    def _load_cfg(self):
        try:
            with open(self.cfg_file, encoding="utf-8") as f:
                c = json.load(f)
        except (OSError, ValueError):
            c = {}
        c = c if isinstance(c, dict) else {}
        for k, v in (("cursor", {}), ("settings", {}), ("outages", []), ("sent", {})):
            if not isinstance(c.get(k), type(v)):
                c[k] = v
        c["settings"] = {k: c["settings"].get(k, d) if isinstance(c["settings"].get(k), bool) else d for k, d in SETTINGS.items()}
        if not isinstance(c.get("view"), dict) or not isinstance(c["view"].get("hash"), str):
            c["view"] = None
        return c

    def save(self):
        with self.lock:
            tmp = self.cfg_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, ensure_ascii=False)
            os.replace(tmp, self.cfg_file)

    @staticmethod
    def _key(r):
        return (r["src"], "a", r["id"]) if r.get("kind") == "auftrag" else (r["src"], "l", r.get("job"), r.get("start"))

    def _load_rows(self):
        try:
            with open(self.file, encoding="utf-8") as f:
                for line in f:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(r, dict) and isinstance(r.get("src"), str) and r.get("t") is not None:
                        k = self._key(r)
                        if k not in self.seen:
                            self.seen.add(k)
                            self.rows.append(r)
        except OSError:
            pass
        self.rows.sort(key=lambda r: r["t"])

    def _append(self, new):
        if not new:
            return
        with open(self.file, "a", encoding="utf-8") as f:
            for r in new:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

    # Sammeln
    def cursor(self, src):
        return self.cfg["cursor"].get(src)

    def ingest(self, src, runs=None, recent=None, now=None):
        """Läufe (Format von GET /api/internal/jobs/runs) und fertige Aufträge (queue.recent, normalisiert) einer Quelle
        übernehmen; Doppelte (gleiche Quelle, Job und Start bzw. Auftrags-ID) fallen weg. Gibt die Zahl neuer Zeilen."""
        now = time.time() if now is None else now
        lim = now - DAYS * 86400
        new = []
        cur = ts(self.cursor(src)) or 0
        top = cur
        for x in runs or []:
            if not isinstance(x, dict) or not isinstance(x.get("job"), str):
                continue
            t = ts(x.get("start")) or ts(x.get("end"))
            if t is None or t < lim:
                continue
            errs = x.get("errors") if isinstance(x.get("errors"), list) else []
            r = {"src": src, "kind": "lauf", "job": x["job"][:80], "start": x.get("start"), "t": t, "end": x.get("end"),
                 "secs": _num(x.get("secs")), "ok": x.get("ok") is not False and not errs, "trigger": str(x.get("trigger") or "")[:40],
                 "summary": str(x.get("summary") or "")[:300], "errors": len(errs), "error": str(errs[0])[:300] if errs else ""}
            new.append(r)
            top = max(top, t)
        for x in recent or []:
            if not isinstance(x, dict) or not isinstance(x.get("id"), str):
                continue
            t = ts(x.get("ended")) or ts(x.get("started"))
            if t is None or t < lim:
                continue
            new.append({"src": src, "kind": "auftrag", "id": x["id"], "t": t, "title": str(x.get("title") or "")[:120],
                        "okind": str(x.get("kind") or "")[:40], "by": str(x.get("by") or "")[:80], "started": x.get("started"),
                        "ended": x.get("ended"), "secs": _num(x.get("secs")), "state": x.get("state"),
                        "error": str(x.get("error") or "")[:300] if x.get("state") == "failed" else ""})
        with self.lock:
            fresh = []
            for r in new:
                k = self._key(r)
                if k not in self.seen:
                    self.seen.add(k)
                    fresh.append(r)
            self._append(fresh)
            self.rows.extend(fresh)
            if fresh:
                self.rows.sort(key=lambda r: r["t"])
            if top > cur:
                self.cfg["cursor"][src] = iso(top)
                self.save()
        return len(fresh)

    def prune(self, now=None, force=False):
        """Älter als DAYS weg; die Datei wird höchstens einmal am Tag neu geschrieben."""
        now = time.time() if now is None else now
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        if self.pruned == day and not force:
            return 0
        lim = now - DAYS * 86400
        with self.lock:
            self.pruned = day
            keep = [r for r in self.rows if r["t"] >= lim]
            gone = len(self.rows) - len(keep)
            if gone:
                self.rows = keep
                self.seen = {self._key(r) for r in keep}
                tmp = self.file + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    for r in keep:
                        f.write(json.dumps(r, ensure_ascii=False) + "\n")
                os.replace(tmp, self.file)
            out = [o for o in self.cfg["outages"] if (ts(o.get("end")) or now) >= lim][-OUTAGES_MAX:]
            if len(out) != len(self.cfg["outages"]):
                self.cfg["outages"] = out
                self.save()
        return gone

    def since(self, t, kind=None):
        with self.lock:
            return [r for r in self.rows if r["t"] >= t and (kind is None or r.get("kind") == kind)]

    # Schalter
    def settings(self):
        return dict(self.cfg["settings"])

    def set_settings(self, body):
        if not isinstance(body, dict):
            raise ValueError("Schalter als Objekt")
        bad = [k for k in body if k not in SETTINGS or not isinstance(body[k], bool)]
        if bad:
            raise ValueError("unbekannt oder nicht true/false: " + ", ".join(sorted(map(str, bad))))
        with self.lock:
            self.cfg["settings"].update(body)
            self.save()
        return self.settings()

    # Alarme: einmal pro Ereignis
    def alert_once(self, kind, key, now=None):
        """True, wenn der Schalter kind an ist und für key noch keine Meldung lief (merkt sie sich dann)."""
        k = f"{kind}:{key}"
        with self.lock:
            if not self.cfg["settings"].get(kind) or k in self.cfg["sent"]:
                return False
            self.cfg["sent"][k] = iso(now)
            self.save()
        return True

    def alert_clear(self, kind, keys_now):
        """Alarme von kind, deren Ereignis vorbei ist, vergessen (beim nächsten Mal wird wieder gemeldet)."""
        with self.lock:
            gone = [k for k in self.cfg["sent"] if k.startswith(kind + ":") and k[len(kind) + 1:] not in keys_now]
            for k in gone:
                del self.cfg["sent"][k]
            if gone:
                self.save()

    # Ausfall-Log
    def outage(self, src, label, kiosk, ev, now=None):
        """ev «down»: Ausfall beginnt, «up»: endet. Nur Wechsel, doppelte down/up ändern nichts."""
        now = time.time() if now is None else now
        with self.lock:
            open_ = next((o for o in reversed(self.cfg["outages"]) if o["src"] == src and not o.get("end")), None)
            if ev == "down" and not open_:
                self.cfg["outages"].append({"src": src, "label": label, "kiosk": bool(kiosk), "start": iso(now), "end": None})
                self.cfg["outages"] = self.cfg["outages"][-OUTAGES_MAX:]
            elif ev == "up" and open_:
                open_["end"] = iso(now)
            else:
                return
            self.save()

    def outages(self, since=None):
        with self.lock:
            out = [dict(o) for o in self.cfg["outages"]]
        if since is not None:
            out = [o for o in out if (ts(o.get("end")) or time.time()) >= since]
        for o in out:
            s, e = ts(o["start"]), ts(o.get("end"))
            o["mins"] = int(((e or time.time()) - s) // 60) if s else None
        return sorted(out, key=lambda o: o["start"], reverse=True)

    # Nur-Lese-Ansicht
    def view(self):
        v = self.cfg.get("view")
        return {"on": bool(v), "since": v and v.get("since"), "by": v and v.get("by")}

    def view_create(self, by=""):
        """Neuer Token (ersetzt den alten); nur der Hash bleibt, der Token selbst geht genau einmal zurück."""
        tok = secrets.token_urlsafe(24)
        with self.lock:
            self.cfg["view"] = {"hash": hashlib.sha256(tok.encode()).hexdigest(), "since": iso(), "by": str(by)[:80]}
            self.save()
        return tok

    def view_delete(self):
        with self.lock:
            self.cfg["view"] = None
            self.save()

    def view_check(self, tok):
        v = self.cfg.get("view")
        if not v or not isinstance(tok, str) or not tok or len(tok) > 100:
            return False
        return hmac.compare_digest(hashlib.sha256(tok.encode()).hexdigest(), v["hash"])


# ------------------------------------------------------------------ LAN
def _ip(v):
    try:
        a = ipaddress.ip_address(str(v or "").strip().split("%")[0])
    except ValueError:
        return None
    return a.ipv4_mapped or a if a.version == 6 else a


def lan_ok(peer, headers, proxies=()):
    """Nur direkt aus dem LAN: keine Proxy-Kopfzeilen, nicht vom Proxy (TRUSTED_PROXIES), private oder lokale IP."""
    if any((headers.get(h) or "").strip() for h in ("X-Forwarded-For", "X-Real-IP", "Forwarded")):
        return False
    a = _ip(peer)
    if a is None:
        return False
    if a in {_ip(p) for p in proxies}:
        return False
    return a.is_private or a.is_loopback


# ------------------------------------------------------------------ Kennzahlen
def _groups(rows):
    g = {}
    for r in rows:
        if r.get("kind") == "lauf":
            g.setdefault((r["src"], r["job"]), []).append(r)
    return g


def metrics(rows, now=None, days=7):
    """Pro Quelle und Job: Läufe, Fehlerquote, Median, p90, letzter Fehler, Trend zur Vorperiode gleicher Länge.
    Sortiert nach Fehlerquote, dann p90 (beide absteigend)."""
    now = time.time() if now is None else now
    a, b = now - days * 86400, now - 2 * days * 86400
    out = []
    for (src, job), rs in _groups(rows).items():
        cur = [r for r in rs if a <= r["t"] <= now]
        prev = [r for r in rs if b <= r["t"] < a]
        if not cur:
            continue
        secs = sorted(r["secs"] for r in cur if r.get("secs") is not None)
        errs = [r for r in cur if not r["ok"]]
        rate = len(errs) / len(cur)
        med = statistics.median(secs) if secs else None
        last = max(errs, key=lambda r: r["t"]) if errs else None
        m = {"src": src, "job": job, "runs": len(cur), "errors": len(errs), "rate": round(rate, 3),
             "median": round(med, 1) if med is not None else None, "p90": _pct(secs, 90),
             "last_error": {"when": last["start"], "text": last.get("error") or last.get("summary") or ""} if last else None,
             "trend": None}
        if prev:
            psecs = sorted(r["secs"] for r in prev if r.get("secs") is not None)
            prate = sum(1 for r in prev if not r["ok"]) / len(prev)
            pmed = statistics.median(psecs) if psecs else None
            m["trend"] = {"runs": len(cur) - len(prev), "rate": round(rate - prate, 3),
                          "median": round(med - pmed, 1) if med is not None and pmed is not None else None}
        out.append(m)
    out.sort(key=lambda m: (-m["rate"], -(m["p90"] or 0), m["src"], m["job"]))
    return out


def outlier_flags(rs):
    """Für Läufe eines Jobs (alt → neu): True, wenn secs > OUTLIER_FACTOR × Median der bis zu 20 Läufe davor (ab OUTLIER_MIN)."""
    flags, prev = [], []
    for r in rs:
        s = r.get("secs")
        base = [x for x in prev[-20:] if x is not None]
        flags.append(bool(s is not None and len(base) >= OUTLIER_MIN and s > OUTLIER_FACTOR * statistics.median(base)
                          and statistics.median(base) > 0))
        prev.append(s)
    return flags


def timeline(rows, now=None, days=7):
    """Läufe und fertige Aufträge der letzten days Tage (alt → neu), Läufe mit Ausreisser-Markierung.
    Die Markierung rechnet mit dem ganzen Verlauf, damit die ersten Läufe des Fensters auch eine Grundlage haben."""
    now = time.time() if now is None else now
    a = now - days * 86400
    out = []
    for (src, job), rs in _groups(rows).items():
        for r, o in zip(rs, outlier_flags(rs)):
            if r["t"] >= a:
                out.append({"src": src, "kind": "lauf", "job": job, "start": r["start"], "t": r["t"], "secs": r.get("secs"),
                            "ok": r["ok"], "trigger": r.get("trigger", ""), "outlier": o})
    for r in rows:
        if r.get("kind") == "auftrag" and r["t"] >= a:
            out.append({"src": r["src"], "kind": "auftrag", "id": r["id"], "title": r.get("title", ""), "start": r.get("started"),
                        "t": r["t"], "secs": r.get("secs"), "ok": r.get("state") != "failed", "state": r.get("state")})
    out.sort(key=lambda r: r["t"])
    return out


def hang_limit(job, rs):
    """Ab wann ein laufender Job hängt: max_secs der Quelle, sonst 3× Schnitt der letzten 20 Läufe (mind. 30 min), ohne Verlauf 60 min."""
    m = _num((job or {}).get("max_secs"))
    if m:
        return m
    secs = [r["secs"] for r in rs[-20:] if r.get("secs") is not None]
    if not secs:
        return HANG_DEFAULT_SECS
    return max(HANG_MIN_SECS, 3 * statistics.mean(secs))


# ------------------------------------------------------------------ Probleme
def _mins(s):
    m = int(s // 60)
    return f"{m} min" if m < 120 else f"{m // 60} h {m % 60} min" if m < 2880 else f"{m // 1440} Tagen"


def _dur(s):
    s = int(round(s or 0))
    return f"{s} s" if s < 120 else _mins(s)


def problems(sources, rows, now=None):
    """Aktuelle Probleme aus der Sammlung (hub_jobs()["sources"]) und dem Verlauf.
    Schwer (rot): Fehler, überfällig, hängt, nicht erreichbar (erst nach der Schwelle), Schlüssel abgelehnt, Auftrag in
    den letzten 24 h fehlgeschlagen. Orange: im Verzug. Keine Probleme: 404 (bietet noch keine Jobs an), kein Schlüssel,
    pausierte Jobs. Jedes Problem: src, label, kiosk, job, name, what, text, severe, since."""
    now = time.time() if now is None else now
    groups = _groups(rows)
    out = []

    def add(s, what, text, severe, job="", name="", since=None):
        out.append({"src": s["src"], "label": s.get("label") or s["src"], "kiosk": bool(s.get("kiosk")), "job": job,
                    "name": name, "what": what, "text": text, "severe": severe, "since": since})

    for s in sources:
        if not s.get("ok"):
            reason = s.get("reason") or ""
            if reason == "Schlüssel abgelehnt":
                add(s, "key", "Schlüssel abgelehnt", True)
            elif reason in ("bietet noch keine Jobs an", "kein Schlüssel", ""):
                pass
            elif s.get("status") == "offline":  # Schwelle wie der Alarm (Kiosk-Register bzw. Streaks)
                add(s, "unreachable", "nicht erreichbar", True, since=(s.get("lastErr") or {}).get("when"))
            continue
        data = s.get("data") or {}
        for j in data.get("jobs") or []:
            if j.get("paused"):
                continue
            name, key = j.get("name") or j.get("key"), j.get("key")
            st = j.get("status")
            if st == "error":
                last_errs = (j.get("last") or {}).get("errors")
                first = last_errs[0] if isinstance(last_errs, list) and last_errs and isinstance(last_errs[0], str) else ""
                n = j.get("errors") if isinstance(j.get("errors"), int) else 0
                add(s, "error", "Fehler" + (f": {first}" if first else f" ({n})" if n else ""), True, key, name,
                    (j.get("last") or {}).get("end"))
                continue
            if st == "late":
                add(s, "late", "überfällig", True, key, name, j.get("next"))
                continue
            if st == "behind":  # die Quelle meldet es selbst
                add(s, "behind", "im Verzug", False, key, name, j.get("next"))
                continue
            started = ts(j.get("started"))
            if j.get("running") and started:
                lim = hang_limit(j, groups.get((s["src"], key), []))
                if now - started > lim:
                    add(s, "hang", f"hängt seit {_mins(now - started)}", True, key, name, j.get("started"))
                    continue
            nxt = ts(j.get("next"))
            if not j.get("running") and nxt and now - nxt > BEHIND_SECS:
                add(s, "behind", f"im Verzug seit {_mins(now - nxt)}", False, key, name, j.get("next"))
    labels = {s["src"]: s for s in sources}
    for r in rows:
        if r.get("kind") == "auftrag" and r.get("state") == "failed" and r["t"] >= now - 86400:
            s = labels.get(r["src"]) or {"src": r["src"]}
            add(s, "order", ORDER_FAILED + (f": {r['title']}" if r.get("title") else ""), True, r["id"], r.get("title") or "", r.get("ended"))
    out.sort(key=lambda p: (not p["severe"], p["label"], p["name"]))
    return out


def report(probs, rows, outages=(), labels=None, names=None, brand="Smart Albums", now=None):
    """Tagesbericht: aktuelle Probleme, dazu Fehlläufe (Anzahl, letzter Fehlertext), Ausfälle und Ausreisser der Dauer
    der letzten 24 h. Ohne Befund None (dann geht keine Meldung hinaus).
    Zeilen «<Quelle> · <Job>: <Befund>», höchstens REPORT_LINES plus «und n weitere»."""
    now = time.time() if now is None else now
    labels, names = labels or {}, names or {}
    lines, seen = [], set()
    for p in sorted(probs, key=lambda p: not p["severe"]):
        lines.append((p["severe"], f"{p['label']} · {p['name']}: {p['text']}" if p["name"] and p["what"] != "order" else f"{p['label']}: {p['text']}"))
        seen.add((p["src"], p["job"]))
    bad = {}
    for r in rows:
        if r.get("kind") == "lauf" and not r["ok"] and r["t"] >= now - 86400 and (r["src"], r["job"]) not in seen:
            n, _ = bad.get((r["src"], r["job"]), (0, ""))
            bad[(r["src"], r["job"])] = (n + 1, r.get("error") or r.get("summary") or "")  # rows alt → neu: zuletzt der neueste
    for (src, job), (n, err) in sorted(bad.items()):
        lines.append((True, f"{labels.get(src, src)} · {names.get((src, job), job)}: {n} {'Lauf' if n == 1 else 'Läufe'} mit Fehler"
                      + (f", zuletzt: {err[:120]}" if err else "")))
    for (src, job), rs in _groups(rows).items():
        for r, o in zip(rs, outlier_flags(rs)):
            if o and r["t"] >= now - 86400:
                base = statistics.median([x["secs"] for x in rs[:rs.index(r)][-20:] if x.get("secs") is not None])
                lines.append((False, f"{labels.get(src, src)} · {names.get((src, job), job)}: dauerte {_dur(r['secs'])} statt üblich {_dur(base)}"))
    for o in outages:
        if (ts(o.get("end")) or now) >= now - 86400 and (o["src"], "") not in seen:
            lines.append((True, f"{o.get('label') or o['src']}: {'war' if o.get('end') else 'ist seit'} {o.get('mins') or 0} min nicht erreichbar"))
    if not lines:
        return None
    lines.sort(key=lambda x: not x[0])
    n = len(lines)
    text = [t for _, t in lines[:REPORT_LINES]] + ([f"und {n - REPORT_LINES} weitere"] if n > REPORT_LINES else [])
    return {"title": f"{brand}: {n} {'Problem' if n == 1 else 'Probleme'} in den letzten 24 h", "message": "\n".join(text),
            "prio": 4 if any(sev for sev, _ in lines) else 3, "tags": ["warning"]}


def send_ntfy(url, token, title, message, prio=3, tags=(), click="", timeout=10):
    """Meldung an ntfy mit Klick-Adresse (Jobs.notify kennt kein click). Gibt (ok, Fehlertext)."""
    if not url:
        return False, "Keine ntfy-Adresse eingetragen"
    p = urllib.parse.urlsplit(url)
    body = {"topic": p.path.strip("/"), "title": title, "message": message, "priority": prio, "tags": list(tags)}
    if click:
        body["click"] = click
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(f"{p.scheme}://{p.netloc}/", data=json.dumps(body).encode(), method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            r.read()
        return True, ""
    except urllib.error.HTTPError as e:
        return False, f"ntfy antwortet {e.code} {e.reason}"
    except (OSError, ValueError) as e:
        return False, f"ntfy nicht erreichbar: {e}"[:200]


# ------------------------------------------------------------------ Nur-Lese-Ansicht
def anonymize(sources, probs, brand_labels=None, now=None):
    """Für die Wand (D2): Kioske als «<Marke>-Kiosk n», keine Titel, Zusammenfassungen und Fehlertexte, keine Aktionen,
    keine Kennzahlen. Kiosk-Aufträge nur als «Auftrag fehlgeschlagen»."""
    names, count = {}, {}
    for s in sources:
        if s.get("kiosk"):
            b = (brand_labels or {}).get(s.get("brand")) or s.get("brand") or "Kiosk"
            count[b] = count.get(b, 0) + 1
            names[s["src"]] = f"{b}-Kiosk {count[b]}"
        else:
            names[s["src"]] = s.get("label") or s["src"]
    tiles = []
    for s in sources:
        jobs = []
        if s.get("ok"):
            for j in (s.get("data") or {}).get("jobs") or []:
                jobs.append({"name": j.get("name") or j.get("key"), "status": "off" if j.get("paused") else j.get("status"),
                             "running": bool(j.get("running")), "next": j.get("next"),
                             "last": {"end": (j.get("last") or {}).get("end"), "ok": (j.get("last") or {}).get("ok")} if j.get("last") else None})
        tiles.append({"name": names[s["src"]], "kiosk": bool(s.get("kiosk")), "ok": bool(s.get("ok")),
                      "status": s.get("status") or ("online" if s.get("ok") else None), "jobs": jobs})
    plist = []
    for p in probs:
        if p["what"] == "order":
            text, name = ORDER_FAILED, ""
        elif p["what"] == "error":
            text, name = "Fehler", p["name"]
        else:
            text, name = p["text"], p["name"]
        plist.append({"source": names.get(p["src"], p["label"]), "name": name, "text": text, "severe": p["severe"]})
    return {"at": iso(now), "tiles": tiles, "problems": plist}
