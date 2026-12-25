"""Jobs-Hub: Kiosk-Register und Abfrage fremder Quellen nach Vertrag api 1 (GET /api/internal/jobs, …/runs,
POST …/jobs/<key>/run|every|pause, …/queue/<id>/cancel|retry). Nur Standardbibliothek.

Job Monitor (Erweiterung von api 1, Entscheid 169): pro Job paused, paused_since, paused_by, max_secs, min_every,
max_every, at; in queue die fertigen Aufträge recent. Fehlt ein Feld (Quelle auf altem Stand), steht es als None da
(«fehlend», nicht Fehler); queue.recent ist dann None.

Kioske (Collage, Puzzle) stehen in DATA_DIR/kiosks.json, nicht in family.json: Sie sind keine Familienmitglieder,
bekommen nie SMART_HUB_API_KEY, sondern je einen eigenen SMART_HUB_KIOSK_API_KEY. Der Schlüssel wird beim Anlegen und beim Neu-Erzeugen
genau einmal ausgegeben; Liste, Test und Hub zeigen ihn nie."""
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date

KIOSK_TYPES = {"collage": "Collage", "puzzle": "Puzzle"}
TIMEOUT = 4
_URL = re.compile(r"^https?://[^\s\"'<>]+$")
_KEY = re.compile(r"^[A-Za-z0-9._~-]{1,100}$")  # Job-Schlüssel und Auftrags-IDs im Pfad
_AT = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")  # Uhrzeit HH:MM (POST …/at)
STATUS = ("ok", "running", "error", "late", "behind", "off")
KINDS = ("takt", "fest", "extern")
STATES = ("running", "waiting", "cancelling")
JOB_ACTIONS = ("run", "every", "pause")
QUEUE_ACTIONS = ("cancel",)
RECENT_STATES = ("done", "failed", "cancelled")
RECENT_ACTIONS = ("retry",)
KIOSK_DOWN_FAILS = 3  # Ausfall-Meldung: so viele Fehlschläge in Folge …
KIOSK_DOWN_SECS = 900  # … und so lange seit dem ersten; einmal pro Ausfall, Entwarnung beim ersten Erfolg danach


def env_key(env, new, old=None):
    """Schlüssel lesen, optional mit altem Namen als Rückfall (für künftige Umbenennungen; Smart nutzt seit 1.0.172 keinen).
    (Wert, Zustand «neu» | «alt (veraltet)» | «fehlt», Konflikt: beide gesetzt und verschieden, der neue gilt)."""
    nv, ov = (env.get(new) or "").strip(), (env.get(old) or "").strip() if old else ""
    if nv:
        return nv, "neu", bool(ov and ov != nv)
    if ov:
        return ov, "alt (veraltet)", False
    return "", "fehlt", False


def env_key_log(env, new, old=None):
    """Log-Zeilen zum Start, nie mit Werten."""
    _, state, clash = env_key(env, new, old)
    lines = [f"{new}: {state}"]
    if clash:
        lines.append(f"Warnung: {new} und {old} sind beide gesetzt und verschieden, es gilt {new}. {old} aus dem Stack entfernen.")
    return lines


def _url(v):
    v = (v or "").strip() if isinstance(v, str) else ""
    if not _URL.match(v):
        raise ValueError("Adresse: http:// oder https:// mit Rechnername, ohne Leerzeichen")
    return v.rstrip("/")


def _name(v):
    v = (v or "").strip() if isinstance(v, str) else ""
    if not v or len(v) > 80:
        raise ValueError("Name: 1 bis 80 Zeichen")
    return v


def _admin(v):
    """Admin-Adresse des Kiosks (Link «Kiosk-Admin öffnen»): leer, mit Port (http://192.0.2.10:8121/admin) oder ohne (https://…)"""
    if v is None or (isinstance(v, str) and not v.strip()):
        return ""
    try:
        return _url(v)
    except ValueError:
        raise ValueError("Admin-Adresse: http:// oder https:// mit Rechnername, mit oder ohne Port, ohne Leerzeichen") from None


def _pub(v):
    """Kiosk-URL: öffentliche Gäste-Adresse (https://collage.example.com) für den Werbesatz der Marken; leer erlaubt"""
    if v is None or (isinstance(v, str) and not v.strip()):
        return ""
    try:
        return _url(v)
    except ValueError:
        raise ValueError("Kiosk-URL: http:// oder https:// mit Rechnername, ohne Leerzeichen") from None


def _promo(v):
    if not isinstance(v, bool):
        raise ValueError("Im Werbesatz zeigen: ja oder nein")
    return v


def _err_msg(code):
    if code in (401, 403):
        return f"Schlüssel abgelehnt ({code})"
    if code == 404:
        return "Schnittstelle fehlt (404)"
    if code == 200:
        return "Antwort unbrauchbar"
    return "nicht erreichbar" + (f" ({code})" if code else "")


def _iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t))


def _type(v):
    if v not in KIOSK_TYPES:
        raise ValueError("Typ: collage oder puzzle")
    return v


class Kiosks:
    """kiosks.json: {"kiosks": [{id, name, type, url, adminUrl, publicUrl, promo, key, keySet, keyRenewed, created, paused,
    last, lastOk, lastErr {when, msg}, version, fails, downSince, alerted}]}; bei jeder Anfrage neu gelesen."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            rows = data.get("kiosks") if isinstance(data, dict) else None
            return [r for r in rows if isinstance(r, dict) and r.get("id") and r.get("type") in KIOSK_TYPES] if isinstance(rows, list) else []
        except (OSError, ValueError):
            return []

    def _save(self, rows):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"kiosks": rows}, f, ensure_ascii=False, indent=1)
        try:
            os.chmod(tmp, 0o600)  # enthält die Schlüssel
        except OSError:
            pass
        os.replace(tmp, self.path)

    @staticmethod
    def _status(r):
        if r.get("paused"):
            return "paused"
        if r.get("alerted"):  # «nicht erreichbar» erst mit der Alarm-Schwelle, davor bleibt der Status ruhig (Entscheid 155)
            return "offline"
        return "online" if r.get("lastOk") else "new"

    @classmethod
    def _public(cls, r):
        return {"id": r["id"], "name": r.get("name", ""), "type": r["type"], "typeLabel": KIOSK_TYPES[r["type"]],
                "url": r.get("url", ""), "adminUrl": r.get("adminUrl", ""), "publicUrl": r.get("publicUrl", ""), "shareUrl": r.get("shareUrl", ""),
                "promo": bool(r.get("promo")), "keySet": r.get("keySet", ""),
                "keyRenewed": r.get("keyRenewed"), "created": r.get("created") or r.get("keySet", ""), "paused": bool(r.get("paused")),
                "last": r.get("last"), "lastOk": r.get("lastOk"), "lastErr": r.get("lastErr"), "version": r.get("version", ""),
                "fails": int(r.get("fails") or 0), "status": cls._status(r)}

    def public(self):
        return [self._public(r) for r in self._load()]

    def get(self, kid):
        return next((r for r in self._load() if r["id"] == kid), None)

    def _find(self, rows, kid):
        r = next((x for x in rows if x["id"] == kid), None)
        if r is None:
            raise KeyError(kid)
        return r

    def promo_rows(self):
        """Angehakte Kiosks mit Kiosk-URL [{"type", "url"}] in Register-Reihenfolge, ohne Schlüssel (für family.Kiosks.write)"""
        return [{"type": r["type"], "url": r["publicUrl"]} for r in self._load() if r.get("promo") and r.get("publicUrl")]

    def by_key(self, key):
        """Laufender Eintrag zum Schlüssel (SMART_HUB_KIOSK_API_KEY), None = unbekannt oder pausiert. Nur für den Server."""
        hit = None
        for r in self._load():
            if key and r.get("key") and hmac.compare_digest(str(r["key"]).encode(), key.encode()) and not r.get("paused"):
                hit = r
        return hit

    def create(self, name, typ, url, admin="", public="", promo=False, share=""):
        rec = {"id": secrets.token_hex(4), "name": _name(name), "type": _type(typ), "url": _url(url), "adminUrl": _admin(admin),
               "publicUrl": _pub(public), "shareUrl": _pub(share), "promo": _promo(bool(promo))}
        key = "hk_" + secrets.token_urlsafe(24)
        today = date.today().isoformat()
        rec.update(key=key, keySet=today, keyRenewed=None, created=today, paused=False, last=None)
        with self.lock:
            rows = self._load()
            while any(r["id"] == rec["id"] for r in rows):
                rec["id"] = secrets.token_hex(4)
            rows.append(rec)
            self._save(rows)
        return self._public(rec), key

    def update(self, kid, body):
        body = body if isinstance(body, dict) else {}
        with self.lock:
            rows = self._load()
            r = self._find(rows, kid)
            if "name" in body:
                r["name"] = _name(body["name"])
            if "url" in body:
                r["url"] = _url(body["url"])
            if "type" in body:
                r["type"] = _type(body["type"])
            if "adminUrl" in body:
                r["adminUrl"] = _admin(body["adminUrl"])
            if "publicUrl" in body:
                r["publicUrl"] = _pub(body["publicUrl"])
            if "shareUrl" in body:
                r["shareUrl"] = _pub(body["shareUrl"])
            if "promo" in body:
                r["promo"] = _promo(body["promo"])
            if "paused" in body:
                if not isinstance(body["paused"], bool):
                    raise ValueError("Pausieren: ja oder nein")
                r["paused"] = body["paused"]
                r.update(fails=0, downSince=None, alerted=False)  # pausiert zählt nicht als Ausfall
            self._save(rows)
            return self._public(r)

    def new_key(self, kid):
        key = "hk_" + secrets.token_urlsafe(24)
        with self.lock:
            rows = self._load()
            r = self._find(rows, kid)
            r.update(key=key, keySet=date.today().isoformat(), keyRenewed=date.today().isoformat(), last=None)
            self._save(rows)
        return key

    def remove(self, kid):
        with self.lock:
            rows = self._load()
            r = self._find(rows, kid)
            self._save([x for x in rows if x is not r])
        return self._public(r)

    def _touch(self, kid, last):
        with self.lock:
            rows = self._load()
            r = next((x for x in rows if x["id"] == kid), None)
            if r is not None:
                r["last"] = last
                self._save(rows)

    def record(self, kid, ok, code=0, version="", now=None):
        """Ergebnis eines Abrufs durch Smart (Jobs, Statistik, Wächter, Test) festhalten.
        Gibt "down" zurück, wenn der Ausfall jetzt zu melden ist, "up" für die Entwarnung, sonst None."""
        now = time.time() if now is None else now
        ev = None
        with self.lock:
            rows = self._load()
            r = next((x for x in rows if x["id"] == kid), None)
            if r is None or r.get("paused"):
                return None
            if ok:
                if r.get("alerted"):
                    ev = "up"
                r.update(lastOk=_iso(now), fails=0, downSince=None, alerted=False)
                if version:
                    r["version"] = _s(version, 40)
            else:
                r["fails"] = int(r.get("fails") or 0) + 1
                r["downSince"] = r.get("downSince") or now
                r["lastErr"] = {"when": _iso(now), "msg": _err_msg(code), "code": code}
                if not r.get("alerted") and r["fails"] >= KIOSK_DOWN_FAILS and now - r["downSince"] >= KIOSK_DOWN_SECS:
                    r["alerted"], ev = True, "down"
            self._save(rows)
        return ev

    def test(self, kid):
        """«Verbindung testen»: GET /api/internal/jobs mit dem SMART_HUB_KIOSK_API_KEY des Kiosks."""
        r = self.get(kid)
        if r is None:
            raise KeyError(kid)
        code, data, ms, _ = fetch_json(r["url"] + "/api/internal/jobs", r.get("key", ""))
        n = normalize(data) if code == 200 else None
        when = time.strftime("%Y-%m-%dT%H:%M:%S")
        if n is not None:
            out = {"ok": True, "brand": n.get("brand", ""), "version": n.get("version", ""), "instance": n.get("instance", ""),
                   "jobs": len(n["jobs"]), "ms": ms}
        else:
            if code == 401:
                err = "Der Kiosk lehnt den Schlüssel ab (401)."
            elif code == 404:
                err = "Der Kiosk kennt die Schnittstelle nicht (404) – SMART_HUB_KIOSK_API_KEY im Stack gesetzt?"
            elif code == 200:
                err = "Die Antwort ist kein Jobs-Vertrag api 1."
            else:
                err = "Kiosk nicht erreichbar" + (f" ({code})" if code else "")
            out = {"ok": False, "ms": ms, "error": err}
        self._touch(kid, {"when": when, "ok": out["ok"], "code": code, "version": out.get("version", "")})
        out["event"] = self.record(kid, out["ok"], code, out.get("version", ""))
        return out

    def sources(self, paused=False):
        """Kioske als Hub-Quellen (mit Schlüssel, nur für Abfragen im Server); pausierte nur mit paused=True"""
        return [{"src": "kiosk_" + r["id"], "id": r["id"], "brand": r["type"], "label": r.get("name", ""), "url": r.get("url", ""),
                 "key": r.get("key", ""), "kiosk": True, "paused": bool(r.get("paused"))}
                for r in self._load() if paused or not r.get("paused")]


def fetch_json(url, key, method="GET", body=None, timeout=TIMEOUT):
    """(Statuscode, JSON oder None, ms, Fehlertext); Code 0 = nicht erreichbar. Wirft nie."""
    data = json.dumps(body).encode() if body is not None else (b"" if method == "POST" else None)
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Authorization": f"Bearer {key}", "Accept": "application/json", "Content-Type": "application/json"})
    t = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            code, raw = r.status, r.read(4 * 1024 * 1024)
    except urllib.error.HTTPError as e:
        code, raw = e.code, (e.read(64 * 1024) if e.fp else b"")
    except Exception as e:  # Netz, Zeitlimit, TLS
        return 0, None, int((time.time() - t) * 1000), type(e).__name__
    ms = int((time.time() - t) * 1000)
    try:
        return code, json.loads(raw or b"null"), ms, ""
    except ValueError:
        return code, None, ms, "kein JSON"


def _s(v, n=200):
    return v[:n] if isinstance(v, str) else ""


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _acts(v, allowed):
    return [a for a in v if a in allowed] if isinstance(v, list) else []


def _last(v):
    if not isinstance(v, dict):
        return None
    out = {k: _s(v.get(k), 40) for k in ("start", "end", "trigger")}
    out.update(secs=_num(v.get("secs")), ok=v.get("ok") if isinstance(v.get("ok"), bool) else None, summary=_s(v.get("summary"), 300))
    errs = v.get("errors")
    out["errors"] = [_s(e, 300) for e in errs[:20] if isinstance(e, str)] if isinstance(errs, list) else (_num(errs) or 0)
    return out


def _bool(v):
    return v if isinstance(v, bool) else None


def _recent(v):
    """queue.recent: fertige Aufträge (höchstens 20), nur Vertragsfelder; None = Feld fehlt (alter Stand)."""
    if not isinstance(v, list):
        return None
    out = []
    for it in v[:20]:
        if not isinstance(it, dict) or not isinstance(it.get("id"), str) or not _KEY.match(it["id"]) or it.get("state") not in RECENT_STATES:
            continue
        r = {"id": it["id"], "title": _s(it.get("title"), 120) or it["id"], "kind": _s(it.get("kind"), 40), "by": _s(it.get("by"), 80),
             "started": _s(it.get("started"), 40), "ended": _s(it.get("ended"), 40), "secs": _num(it.get("secs")), "state": it["state"],
             "actions": _acts(it.get("actions"), RECENT_ACTIONS) if it["state"] == "failed" else []}
        if it["state"] == "failed":
            r["error"] = _s(it.get("error"), 300) or "Auftrag fehlgeschlagen"
        out.append(r)
    return out


def normalize(data):
    """Antwort nach Vertrag api 1 auf bekannte Felder kürzen; unbekannte fallen weg. None = unbrauchbar."""
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        return None
    jobs = []
    for j in data["jobs"][:100]:
        if not isinstance(j, dict) or not isinstance(j.get("key"), str) or not _KEY.match(j["key"]):
            continue
        jobs.append({"key": j["key"], "name": _s(j.get("name"), 80) or j["key"], "desc": _s(j.get("desc"), 300),
                     "kind": j.get("kind") if j.get("kind") in KINDS else "takt", "every": _num(j.get("every")),
                     "status": j.get("status") if j.get("status") in STATUS else "off", "running": j.get("running") is True,
                     "started": _s(j.get("started"), 40), "next": _s(j.get("next"), 40), "last": _last(j.get("last")),
                     "errors": _num(j.get("errors")) or 0, "actions": _acts(j.get("actions"), JOB_ACTIONS),
                     # Job Monitor: None = die Quelle liefert das Feld nicht («fehlend»)
                     "paused": _bool(j.get("paused")), "paused_since": _s(j.get("paused_since"), 40) or None,
                     "paused_by": _s(j.get("paused_by"), 80) or None, "max_secs": _num(j.get("max_secs")),
                     "min_every": _num(j.get("min_every")), "max_every": _num(j.get("max_every")), "at": _s(j.get("at"), 5) or None})
    out = {"api": _num(data.get("api")) or 1, "brand": _s(data.get("brand"), 40), "instance": _s(data.get("instance"), 80),
           "version": _s(data.get("version"), 40), "jobs": jobs}
    q = data.get("queue")
    if isinstance(q, dict):
        items = []
        for it in (q.get("items") if isinstance(q.get("items"), list) else [])[:50]:
            if not isinstance(it, dict) or not isinstance(it.get("id"), str) or not _KEY.match(it["id"]):
                continue
            p = _num(it.get("progress"))
            items.append({"id": it["id"], "title": _s(it.get("title"), 120) or it["id"], "kind": _s(it.get("kind"), 40),
                          "state": it.get("state") if it.get("state") in STATES else "waiting",
                          "progress": None if p is None else max(0, min(1, p)), "started": _s(it.get("started"), 40),
                          "by": _s(it.get("by"), 80), "actions": _acts(it.get("actions"), QUEUE_ACTIONS)})
        out["queue"] = {"max": _num(q.get("max")) or 0, "waiting": _num(q.get("waiting")) or 0, "items": items,
                        "recent": _recent(q.get("recent"))}
    return out


def reason(code):
    return {404: "bietet noch keine Jobs an", 401: "Schlüssel abgelehnt", 403: "Schlüssel abgelehnt"}.get(code, "nicht erreichbar")


class Streaks:
    """Fehlversuche der Marken-Quellen im Jobs-Kasten, nur im Speicher (ein Neustart setzt zurück).
    Dieselbe Schwelle wie bei Kiosken: «nicht erreichbar» erst nach KIOSK_DOWN_FAILS in Folge und KIOSK_DOWN_SECS
    seit dem ersten, davor «online» mit dem letzten Fehler. Kein Alarm (Entscheid ME, 1.0.170)."""

    def __init__(self):
        self.lock, self.rows = threading.Lock(), {}

    def record(self, src, ok, code=0, now=None):
        now = time.time() if now is None else now
        with self.lock:
            if ok:
                self.rows.pop(src, None)
            else:
                r = self.rows.setdefault(src, {"fails": 0, "since": now})
                r["fails"] += 1
                r["lastErr"] = {"when": _iso(now), "msg": _err_msg(code), "code": code}
                r["down"] = r.get("down") or (r["fails"] >= KIOSK_DOWN_FAILS and now - r["since"] >= KIOSK_DOWN_SECS)
        return self.get(src)

    def get(self, src):
        with self.lock:
            r = self.rows.get(src)
            return {"status": "offline" if r and r.get("down") else "online", "lastErr": dict(r["lastErr"]) if r else None}


def collect(sources, timeout=TIMEOUT):
    """Alle Quellen parallel holen. Ergebnis in Reihenfolge der Quellen, ohne Schlüssel:
    {src, brand, label, kiosk, ok, data | reason, ms, code}. Langsame Quellen gelten als nicht erreichbar."""
    res = {}

    def run(s):
        code, data, ms, _ = fetch_json(s["url"] + "/api/internal/jobs", s.get("key", ""), timeout=timeout)
        n = normalize(data) if code == 200 else None
        res[s["src"]] = {"ok": True, "data": n, "ms": ms, "code": code} if n is not None else {
            "ok": False, "reason": reason(code) if code != 200 else "Antwort unbrauchbar", "ms": ms, "code": code}

    threads = [threading.Thread(target=run, args=(s,), daemon=True) for s in sources if s.get("url")]
    for t in threads:
        t.start()
    end = time.time() + timeout + 0.5
    for t in threads:
        t.join(max(0, end - time.time()))
    out = []
    for s in sources:
        r = res.get(s["src"]) or {"ok": False, "reason": "nicht erreichbar" if s.get("url") else "keine Adresse"}
        out.append({"src": s["src"], "brand": s.get("brand", s["src"]), "label": s.get("label", ""), "kiosk": bool(s.get("kiosk")), **r})
    return out


def control(src, what, ident, body=None):
    """Steuern: what = run | every | at | pause (ident = Job-Schlüssel) oder cancel | retry (ident = Auftrags-ID).
    pause braucht body {"paused": true|false}, at {"at": "HH:MM" | null} (null = letzte Uhrzeit, Umschalter). (Code, Antwort) der Quelle; 502 = nicht erreichbar.
    Wirft ValueError bei unzulässigem ident, what oder body."""
    if not isinstance(ident, str) or not _KEY.match(ident):
        raise ValueError("unzulässige Kennung")
    q = urllib.parse.quote(ident, safe="")
    path = {"run": f"/api/internal/jobs/{q}/run", "every": f"/api/internal/jobs/{q}/every", "pause": f"/api/internal/jobs/{q}/pause",
            "at": f"/api/internal/jobs/{q}/at",
            "cancel": f"/api/internal/queue/{q}/cancel", "retry": f"/api/internal/queue/{q}/retry"}.get(what)
    if not path:
        raise ValueError("unbekannte Aktion")
    if what == "pause":
        if not isinstance(body, dict) or not isinstance(body.get("paused"), bool):
            raise ValueError("paused: true oder false")
        body = {"paused": body["paused"]}
    if what == "at":
        at = body.get("at") if isinstance(body, dict) else None
        if at is not None and not (isinstance(at, str) and _AT.match(at)):
            raise ValueError("at: HH:MM oder null")
        body = {"at": at}
    code, data, _, _ = fetch_json(src["url"] + path, src.get("key", ""), "POST", body if what in ("every", "pause", "at") else None)
    if not code:
        return 502, {"error": "Quelle nicht erreichbar"}
    if not isinstance(data, dict):
        data = {}
    if code >= 400:  # error_code (z. B. jobPaused) unverändert weiter, hp-jobs zeigt dazu den eigenen Text
        ec = data.get("error_code")
        data = {"error": _s(data.get("error"), 300) or f"Fehler {code}",
                **({"error_code": ec} if isinstance(ec, str) and _KEY.match(ec) else {})}
    return code, data


def runs(src, job="", n=100, since=None, timeout=TIMEOUT, day=None):
    """Laufverlauf einer Quelle: (Code, {runs:[...]}) unverändert durchgereicht (nur Grösse begrenzt).
    since (ISO): nur Läufe mit Start danach (Job Monitor); n dann bis 1000. Quellen auf altem Stand kennen since nicht
    und liefern einfach die letzten n, darum filtert der Aufrufer selbst nach.
    day (JJJJ-MM-TT): alle Läufe dieses Tages (hp-jobs, Kalender); ohne n. Quellen ohne day liefern die letzten n,
    darum bleiben hier nur Läufe mit Start an diesem Tag."""
    qs = urllib.parse.urlencode({k: v for k, v in (("job", job), ("n", "" if day else int(n)), ("since", since or ""), ("day", day or "")) if v})
    code, data, _, _ = fetch_json(src["url"] + "/api/internal/jobs/runs?" + qs, src.get("key", ""), timeout=timeout)
    if code == 200 and isinstance(data, dict) and isinstance(data.get("runs"), list):
        rs = [r for r in data["runs"][:1000 if since or day else 300] if isinstance(r, dict)]
        if day:
            rs = [r for r in rs if isinstance(r.get("start"), str) and r["start"][:10] == day]
        return 200, {"runs": rs}
    return (code or 502), {"error": reason(code)}


def jobs(src, timeout=TIMEOUT):
    """Jobs einer einzelnen Quelle (hp-jobs, base /api/hub/<src>/jobs): (Code, normalisierte Antwort api 1)."""
    code, data, _, _ = fetch_json(src["url"] + "/api/internal/jobs", src.get("key", ""), timeout=timeout)
    n = normalize(data) if code == 200 else None
    return (200, n) if n is not None else ((code if code and code != 200 else 502), {"error": reason(code) if code != 200 else "Antwort unbrauchbar"})


def days(src, job="", timeout=TIMEOUT):
    """Tage mit Läufen einer Quelle (hp-jobs, Kalender): (Code, {days: [{day, runs, errors, duration}]}).
    Quellen ohne …/jobs/days (404) liefern einen leeren Kalender statt eines Fehlers."""
    qs = urllib.parse.urlencode({"job": job} if job else {})
    code, data, _, _ = fetch_json(src["url"] + "/api/internal/jobs/days" + ("?" + qs if qs else ""), src.get("key", ""), timeout=timeout)
    if code == 200 and isinstance(data, dict) and isinstance(data.get("days"), list):
        return 200, {"days": [d for d in data["days"][:400] if isinstance(d, dict) and isinstance(d.get("day"), str)]}
    if code == 404:
        return 200, {"days": []}
    return (code or 502), {"error": reason(code)}
