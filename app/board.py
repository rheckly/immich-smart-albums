"""
Umami-Board (Prototyp, 1.0.182): Vollbildseite /board für den Pi, ohne Smart-Anmeldung.

* Zugang nur mit dem Schlüssel BOARD_KEY in der Adresse (/board?k=…); fehlt er oder ist er falsch: 404.
* Der Server liest Umami mit dem API-Schlüssel UMAMI_BOARD_API_KEY (Benutzer nur mit Leserecht); ohne Schlüssel
  meldet er sich mit UMAMI_BOARD_USER / UMAMI_BOARD_PASSWORD an. Er holt die Websites («Apps», «Öffentlich», freiwillig «Hilfe») und gibt der Seite ein einziges JSON (/board/data).
* Zwischenspeicher: Echtzeit 10 s, heute 60 s, 7 und 30 Tage 10 Min.
* Gibt nur Summen weiter: nie Token, Sitzungs-IDs, Codes, Titel oder Namen. Pfade werden auf bekannte Formen gekürzt.

Nur Python-Standardbibliothek, ohne App testbar.
"""
import concurrent.futures
import hmac
import ipaddress
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

import family

KEY = os.environ.get("BOARD_KEY", "")
LAN_ONLY = os.environ.get("BOARD_LAN_ONLY", "").lower() in ("1", "on", "true", "yes")
URL = (os.environ.get("UMAMI_API_URL") or os.environ.get("UMAMI_URL") or "").strip().rstrip("/")
USER = os.environ.get("UMAMI_BOARD_USER", "")
PASSWORD = os.environ.get("UMAMI_BOARD_PASSWORD", "")
API_KEY = os.environ.get("UMAMI_BOARD_API_KEY", "")
# Website-IDs: eigene Variablen fürs Board, sonst die schon vorhandenen des Stacks
SITES = {"apps": os.environ.get("UMAMI_WEBSITE_APPS") or os.environ.get("UMAMI_WEBSITE_ID", ""),
         "public": os.environ.get("UMAMI_WEBSITE_PUBLIC") or os.environ.get("UMAMI_PUBLIC_ID", ""),
         "help": os.environ.get("UMAMI_WEBSITE_HELP", "")}  # Hilfe-Website: kein Tag, Marke steht im Pfad; leer = ohne Hilfe
PROXY_HEADERS = ("X-Real-IP", "X-Forwarded-For", "Forwarded")
TIMEOUT = 10

BRANDS = ["smart-album", "mosaic", "collage", "reel", "face-timelapse", "puzzle", "booklet", "duplicates", "fold-image", "events"]
# Host der Apps (erste Stufe) -> Marke; öffentliche Pfade tragen die Marke selbst (/link/<marke>/…)
HOSTS = {"smart-album": "smart-album", "mosaik": "mosaic", "mosaic": "mosaic", "collage": "collage", "reel": "reel",
         "reels": "reel", "face-timelapse": "face-timelapse", "timelapse": "face-timelapse", "puzzle": "puzzle",
         "booklet": "booklet", "duplicates": "duplicates", "fold-image": "fold-image", "events": "events", "eventadmin": "events", "myevents": "events", "immich": "immich",
         "links": "", "public": "smart-album"}
# Hilfe-Website: Bereich im Pfad (/de/<bereich>/…) -> Marke; alles andere sind allgemeine Seiten (Marke «help»)
HELP = {"smart-albums": "smart-album", "smart-album": "smart-album", "mosaic": "mosaic", "mosaik": "mosaic", "collage": "collage",
        "reels": "reel", "reel": "reel", "face-timelapse": "face-timelapse", "puzzle": "puzzle", "booklet": "booklet",
        "duplicates": "duplicates", "fold-image": "fold-image", "events": "events"}
# Dienste von Smart-Album als Unterzeilen der Markentabelle, erkannt am Pfad
SERVICES = ("album-overview", "personal-site", "zip", "upload")
LIST_MAX = 5000  # Zeichen einer Pfadliste in der Adresse der Abfrage (Proxys nehmen meist höchstens 8 KB)
LINK_BARE = ("/link/", "/link/hinweis")  # ohne Marken-Stufe: nur der alte NPM-Tracker der Smart-Übersichten
STEPS = ["fotos", "gestalten", "teilen"]
EVENTS = ["Erstellt", "Geteilt", "Gespeichert", "Like", "Hinweis"]
# «… erstellt» je Marke: nicht aus Umami, sondern aus den Werken, die Smart von den Marken holt (Roger 21.12.2026)
WORKS = {"booklet": "booklets", "duplicates": "comparisons", "fold-image": "foldbooks"}
WORK_ID_DAY = re.compile(r"(\d{4})(\d\d)(\d\d)-\d{6}-")  # Kennung eines Abgleichs: JJJJMMTT-HHMMSS-xxxx
PERIODS = {"heute": 0, "7": 7, "30": 30}
VERLAUF = ("heute", "24h")  # Verlauf bei «Heute»: Kalendertag 00–24 Uhr oder die letzten 24 Stunden rollend
TTL = {"realtime": 10, "heute": 60, "7": 600, "30": 600}
FLAG_TTL = 7 * 86400


def configured():
    return bool(KEY and URL and (API_KEY or (USER and PASSWORD)) and any(SITES.values()))


def key_ok(given):
    """Schlüssel aus der Adresse. Ohne BOARD_KEY im Container gibt es kein Board."""
    return bool(KEY) and hmac.compare_digest((given or "").encode(), KEY.encode())


def lan_ok(peer, headers):
    """BOARD_LAN_ONLY (Roger 09.12.2026): nur aus dem Heimnetz. Kommt die Verbindung von einem Proxy aus
    TRUSTED_PROXIES, zählt die echte Client-IP aus X-Real-IP bzw. dem letzten X-Forwarded-For-Eintrag, sonst die IP der
    Verbindung. Trägt die Anfrage Proxy-Kopfzeilen, ohne dass der Absender in TRUSTED_PROXIES steht,
    ist sie nicht erlaubt: Sie könnte von aussen kommen. Erlaubt sind nur private oder lokale Adressen."""
    if not LAN_ONLY:
        return True
    trusted = family.trusted_proxies()
    if family.canonical_ip(peer) not in trusted and any((headers.get(h) or "").strip() for h in PROXY_HEADERS):
        return False
    ip = family.client_ip(peer, headers, trusted)
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if family.canonical_ip(ip) in trusted:  # Proxy ohne Client-IP: nicht erlaubt
        return False
    return a.is_private or a.is_loopback


# ------------------------------------------------------------------ Umami-Zugang

class Umami:
    def __init__(self):
        self.token = ""
        self.lock = threading.Lock()
        self.key_header = "x-umami-api-key"  # Umami Cloud; Self-Hosted antwortet evtl. erst auf Bearer (dann dabei bleiben)

    def auth(self):
        """Kopfzeile für die Anfrage: API-Schlüssel, sonst Bearer-Token aus der Anmeldung."""
        if API_KEY:
            return ("Authorization", "Bearer " + API_KEY) if self.key_header == "bearer" else (self.key_header, API_KEY)
        with self.lock:
            if not self.token:
                self.login()
            return ("Authorization", "Bearer " + self.token)

    def refused(self, sent):
        """401: beim Schlüssel einmal auf Bearer wechseln, sonst Token verwerfen. True = nochmals versuchen."""
        with self.lock:
            if API_KEY:
                if self.key_header != "bearer":
                    self.key_header = "bearer"
                    return True
                return False
            if sent == ("Authorization", "Bearer " + self.token):
                self.token = ""
            return True

    def login(self):
        body = json.dumps({"username": USER, "password": PASSWORD}).encode()
        req = urllib.request.Request(URL + "/api/auth/login", data=body, method="POST",
                                     headers={"Content-Type": "application/json", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                self.token = json.loads(r.read() or b"{}").get("token", "")
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Umami-Anmeldung abgelehnt ({e.code})") from None
        except (urllib.error.URLError, OSError, ValueError):
            raise RuntimeError("Umami nicht erreichbar") from None
        if not self.token:
            raise RuntimeError("Umami-Anmeldung ohne Token")

    def get(self, path, params=None):
        """GET mit Bearer-Token; bei 401 einmal neu anmelden. Fehlertexte ohne Adresse und ohne Werte."""
        q = ("?" + urllib.parse.urlencode(params)) if params else ""
        for attempt in (0, 1):
            sent = self.auth()
            req = urllib.request.Request(URL + path + q, headers={sent[0]: sent[1], "Accept": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                    data = r.read()
                    return json.loads(data) if data else None
            except urllib.error.HTTPError as e:
                if e.code == 401 and not attempt and self.refused(sent):
                    continue
                raise RuntimeError(f"Umami antwortet {e.code}") from None
            except (urllib.error.URLError, OSError, ValueError):
                raise RuntimeError("Umami nicht erreichbar") from None
        raise RuntimeError("Umami lehnt den Zugang ab (401)")

    def raw(self, path):
        req = urllib.request.Request(URL + path)
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.read(), r.headers.get("Content-Type", "image/png")


UMAMI = Umami()
_cache = {}
_cache_lock = threading.Lock()


def cached(name, ttl, fn):
    """Ergebnis für ttl Sekunden behalten. Fehler werden nicht gespeichert; der alte Stand bleibt dann sichtbar."""
    now = time.time()
    with _cache_lock:
        hit = _cache.get(name)
        if hit and now - hit[0] < ttl:
            return hit[1]
    try:
        val = fn()
    except Exception:
        if hit:
            return hit[1]
        raise
    with _cache_lock:
        _cache[name] = (time.time(), val)
    return val


# ------------------------------------------------------------------ Hilfen

def num(x):
    """Umami 2 liefert {value, prev}, Umami 3 die Zahl direkt."""
    if isinstance(x, dict):
        x = x.get("value", 0)
    try:
        return float(x or 0)
    except (TypeError, ValueError):
        return 0.0


def ms(dt):
    return int(dt.timestamp() * 1000)


def window(period, now=None):
    """(start, ende, vorher_start, vorher_ende). Heute: seit Mitternacht, Vergleich gestern zur gleichen Zeit."""
    now = now or datetime.now().astimezone()
    days = PERIODS[period]
    if not days:
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return start, now, start - timedelta(days=1), now - timedelta(days=1)
    start = (now - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    span = now - start
    return start, now, start - span, start


def brand_of(host, path, tag=""):
    """Marke eines Ereignisses: zuerst der Umami-Tag (data-tag von hp-umami), wenn er eine bekannte Marke ist;
    sonst aus dem Pfad (öffentlich: /link/<marke>/…) oder aus dem Host (Apps)."""
    if isinstance(tag, str) and tag in BRANDS:
        return tag
    m = re.match(r"^/(link|kiosk|galerie)/([a-z-]+)/", path or "")
    if m and m.group(2) in BRANDS:
        return m.group(2)
    if path in LINK_BARE:  # alter NPM-Tracker der Smart-Übersichten: /link/ ohne Marken-Stufe
        return "smart-album"
    first = (host or "").split(".")[0].lower()
    return HOSTS.get(first, "")


def help_brand(path):
    """Marke einer Seite der Hilfe-Website, «help» für allgemeine Seiten."""
    m = re.match(r"^/[a-z]{2}/([a-z-]+)(/|$)", path or "")
    return HELP.get(m.group(1), "help") if m else "help"


def service_of(path):
    """Dienst von Smart-Album zu einem öffentlichen Pfad, "" = übrige Seiten."""
    m = re.match(r"^/link/smart-album/([a-z-]+)$", path or "")
    if m and m.group(1) in SERVICES:
        return m.group(1)
    return "gallery" if re.match(r"^/galerie/(smart-album/|foto$|$)", path or "") else ""


def path_filter(paths):
    """Umami-Filter «einer dieser Pfade», die häufigsten zuerst und höchstens LIST_MAX Zeichen. None = keiner."""
    out, size = [], 0
    for p in sorted(paths, key=lambda x: -paths[x]):
        size += len(urllib.parse.quote_plus(p)) + 3
        if "," in p:  # trennt bei Umami die Werte
            continue
        if size > LIST_MAX:
            break
        out.append(p)
    return {"path": "eq." + ",".join(out)} if out else None


def step_of(path, event=""):
    """Kurzer Schritt-Text, ohne Codes. Unbekannte Pfade werden auf die erste Stufe gekürzt."""
    if event:
        if event in EVENTS:
            return {"Like": "♥ Like"}.get(event, event)
        if re.match(r"^(GET|POST|PUT|PATCH|DELETE) ", event):
            return "App-Aktion"
        return "Ereignis"
    p = path or "/"
    m = re.match(r"^/kiosk/[a-z-]+/([a-z-]*)$", p)
    if m:
        return "Kiosk · " + ({"": "Start"}.get(m.group(1)) or m.group(1).capitalize())
    if p in LINK_BARE:  # /link/ ohne Marke (alter NPM-Tracker), vor /link/<marke>/
        return "Hinweis" if p.endswith("hinweis") else "Link geöffnet"
    m = re.match(r"^/link/[a-z-]+/([a-z-]*)$", p)
    if m:
        return {"": "Link geöffnet", "hinweis": "Hinweis", "kiosk": "Link geöffnet (Kiosk)", "zip": "ZIP-Download",
                "upload": "Upload-Bereich", "personal-site": "Personal Site", "album-overview": "Album Overview"}.get(m.group(1), "Link")
    m = re.match(r"^/galerie/[a-z-]+/([a-z]*)$", p)
    if m:
        return "Public Gallery · Foto" if m.group(1) == "foto" else "Public Gallery"
    m = re.match(r"^/app/([a-z0-9-]{0,30})$", p)
    if m:
        return "App · " + (m.group(1).replace("-", " ").capitalize() or "Start")
    first = p.strip("/").split("/")[0][:12]
    return {"s": "Link geöffnet", "share": "Link geöffnet", "e": "Link geöffnet", "reels": "Link geöffnet"}.get(first, "Seite")


def field(e, *names):
    for n in names:
        if n in e and e[n] is not None:
            return e[n]
    return ""


def pairs(rows):
    """metrics: [{x, y}] -> {x: y}"""
    out = {}
    for r in rows or []:
        if isinstance(r, dict):
            k = str(r.get("x") if r.get("x") is not None else "")
            out[k] = out.get(k, 0) + num(r.get("y"))
    return out


def add(a, b):
    out = dict(a)
    for k, v in b.items():
        out[k] = out.get(k, 0) + v
    return out


def sites():
    return [s for s in SITES.values() if s]


def is_help(site):
    return bool(site) and site == SITES.get("help")


def each_site(fn):
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        return list(ex.map(fn, sites()))


# ------------------------------------------------------------------ Abschnitte

def realtime():
    """Letzte 30 Min. aller Websites: jetzt aktiv (5 Min.) je Marke und der Ticker."""
    def one(site):
        try:
            active = num((UMAMI.get(f"/api/websites/{site}/active") or {}).get("visitors"))
        except RuntimeError:
            active = 0
        try:
            rt = UMAMI.get(f"/api/realtime/{site}") or {}
        except RuntimeError:
            if not is_help(site):
                raise
            rt = {}  # ohne Hilfe weiter; den Grund meldet period_data
        return is_help(site), active, rt.get("events") or []

    res = each_site(one)
    active = sum(a for _, a, _ in res)
    cut = time.time() - 300
    by, ticks = {}, []
    for hlp, _, events in res:
        for e in events:
            host = field(e, "hostname", "host")
            path = field(e, "urlPath", "url_path", "url")
            name = field(e, "eventName", "event_name")
            kind = field(e, "__type", "type")
            if kind == "session":
                continue
            brand = help_brand(path) if hlp else brand_of(host, path, field(e, "tag", "eventTag"))
            at = parse_time(field(e, "createdAt", "created_at", "timestamp"))
            sid = field(e, "sessionId", "session_id")
            if at and at >= cut and brand and sid:
                by.setdefault(brand, set()).add(sid)
            if hlp and name:  # Ereignisse der Hilfe (z. B. Suche) nicht zusätzlich zur Seite zeigen
                continue
            ticks.append({"t": at, "cc": str(field(e, "country") or "").lower()[:2], "brand": brand,
                          "step": ("Allgemein" if brand == "help" else "Help") if hlp else step_of(path, name if kind != "pageview" else ""),
                          "device": {"mobile": "Handy", "tablet": "Tablet", "desktop": "Desktop", "laptop": "Laptop"}.get(
                              str(field(e, "device")).lower(), "")})
    ticks.sort(key=lambda x: x["t"] or 0, reverse=True)
    return {"active": int(active), "activeBy": {k: len(v) for k, v in by.items()}, "ticker": ticks[:200]}


def parse_time(v):
    if isinstance(v, (int, float)):
        return v / 1000 if v > 1e11 else v
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0


def stats(site, start, end, extra=None):
    p = {"startAt": ms(start), "endAt": ms(end)}
    p.update(extra or {})
    s = UMAMI.get(f"/api/websites/{site}/stats", p) or {}
    return {k: num(s.get(k)) for k in ("pageviews", "visitors", "visits", "bounces", "totaltime")}


def sum_stats(rows):
    out = {}
    for r in rows:
        for k, v in r.items():
            out[k] = out.get(k, 0) + v
    return out


def kpis(cur, prev):
    def derived(s):
        visits = s.get("visits") or 0
        return {"visitors": s.get("visitors", 0), "visits": visits, "pageviews": s.get("pageviews", 0),
                "bounce": (s.get("bounces", 0) / visits * 100) if visits else 0,
                "duration": (s.get("totaltime", 0) / visits) if visits else 0}
    return {"now": derived(cur), "prev": derived(prev)}


def metrics(site, mtype, start, end, extra=None):
    p = {"type": mtype, "startAt": ms(start), "endAt": ms(end), "limit": 500}
    p.update(extra or {})
    return pairs(UMAMI.get(f"/api/websites/{site}/metrics", p))


def event_values(site, event, prop, start, end, extra=None):
    p = {"event": event, "propertyName": prop, "startAt": ms(start), "endAt": ms(end)}
    p.update(extra or {})
    out = {}
    for r in UMAMI.get(f"/api/websites/{site}/event-data/values", p) or []:
        if isinstance(r, dict):
            k = str(r.get("value") or "")
            out[k] = out.get(k, 0) + num(r.get("total") if r.get("total") is not None else r.get("y"))
    return out


def series(site, start, end, unit, extra=None):
    p = {"startAt": ms(start), "endAt": ms(end), "unit": unit, "timezone": os.environ.get("TZ") or "Europe/Zurich"}
    p.update(extra or {})
    d = UMAMI.get(f"/api/websites/{site}/pageviews", p) or {}
    return pairs(d.get("pageviews")), pairs(d.get("sessions"))


def period_data(period, verlauf="heute", brand=""):
    """Zahlen eines Zeitraums. brand: nur diese Marke (Umami-Filter tag), Kiosk und Links über den Pfad.
    verlauf «24h»: Verlauf der letzten 24 Stunden statt des Kalendertags (nur bei «heute»)."""
    start, end, pstart, pend = window(period)
    unit = "hour" if period == "heute" else "day"
    sstart = (end - timedelta(hours=23)).replace(minute=0, second=0, microsecond=0) if period == "heute" and verlauf == "24h" else start
    extra = {"tag": "eq." + brand} if brand else {}
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=8)
    try:
        # Hilfe-Website: ohne Tag, Marke über die Pfade. Fehlt der Zugriff, zeigt das Board alles andere trotzdem.
        hsite, help_error, hpaths, hprev = SITES.get("help") or "", "", {}, {}
        if hsite:
            try:
                f_h = pool.submit(metrics, hsite, "path", pstart, pend) if brand else None
                hpaths = metrics(hsite, "path", start, end)
                hprev = f_h.result() if f_h else {}
            except RuntimeError as e:
                hsite, help_error = "", str(e)
        ids = [s for s in sites() if not is_help(s)]
        hby = {}
        for p, n in hpaths.items():
            hby.setdefault(help_brand(p), {})[p] = n
        # je Website der passende Filter; ohne Hilfe-Seiten dieser Marke fällt die Hilfe weg
        hx = path_filter(hby.get(brand, {})) if brand else {}
        hxp = path_filter({p: n for p, n in hprev.items() if help_brand(p) == brand}) if brand else {}
        jobs = [(s, extra) for s in ids] + ([(hsite, hx)] if hsite and hx is not None else [])
        jobs_prev = [(s, extra) for s in ids] + ([(hsite, hxp)] if hsite and hxp is not None else [])
        f_cur = [pool.submit(stats, s, start, end, x) for s, x in jobs]
        f_prev = [pool.submit(stats, s, pstart, pend, x) for s, x in jobs_prev]
        f_tag = [] if brand else [pool.submit(metrics, s, "tag", start, end) for s in ids]
        f_cc = [pool.submit(metrics, s, "country", start, end, x) for s, x in jobs]
        f_ev = [pool.submit(metrics, s, "event", start, end, extra) for s in ids]
        f_path = pool.submit(metrics, SITES["public"], "path", start, end) if SITES["public"] else None
        f_ser = [pool.submit(series, s, sstart, end, unit, x) for s, x in jobs]
        f_val = {(ev, prop): [pool.submit(event_values, s, ev, prop, start, end, extra) for s in ids]
                 for ev, prop in (("Erstellt", "quelle"), ("Geteilt", "quelle"), ("Hinweis", "grund"))}

        tags = {}
        for f in f_tag:
            tags = add(tags, f.result())
        present = [b for b in BRANDS if tags.get(b)]
        f_brand = {b: {s: pool.submit(stats, s, start, end, {"tag": "eq." + b}) for s in ids} for b in present}
        f_help = {} if brand or not hsite else {
            b: pool.submit(stats, hsite, start, end, x) for b, x in ((b, path_filter(ps)) for b, ps in hby.items()) if x}

        cur = sum_stats([f.result() for f in f_cur])
        prev = sum_stats([f.result() for f in f_prev])
        countries = {}
        for f in f_cc:
            countries = add(countries, f.result())
        events = {}
        for f in f_ev:
            events = add(events, f.result())
        views, visitors = {}, {}
        for f in f_ser:
            v, s = f.result()
            views, visitors = add(views, v), add(visitors, s)
        paths = f_path.result() if f_path else {}
        services = {}  # Smart-Album je Dienst; übrige Seiten der Website «Öffentlich» unter ""
        if "smart-album" in present:
            for p, n in paths.items():
                if brand_of("", p) in ("", "smart-album"):
                    services.setdefault(service_of(p), {})[p] = n
        f_serv = {k: pool.submit(stats, SITES["public"], start, end, {**x, "tag": "eq.smart-album"})
                  for k, x in ((k, path_filter(ps)) for k, ps in services.items()) if x}
        values = {}
        for k, fs in f_val.items():
            acc = {}
            for f in fs:
                try:
                    acc = add(acc, f.result())
                except RuntimeError:
                    pass
            values[k[0]] = acc
        brands = []
        helps = {b: f.result() for b, f in f_help.items()}
        for b in present + [b for b in BRANDS + ["help"] if b in helps and b not in present]:
            res = {s: f.result() for s, f in f_brand.get(b, {}).items()}
            row = {"brand": b, **counts([*res.values(), helps.get(b, {})])}
            subs = []
            if b == "smart-album" and b in present:
                subs = [{"key": k, **counts([f.result()])} for k, f in f_serv.items() if k]
                # «Übriges»: Verwaltung (Website «Apps») und Links ohne eigenen Dienst
                rest = [res[s] for s in res if s != SITES["public"]] + ([f_serv[""].result()] if "" in f_serv else [])
                subs.append({"key": "rest", **counts(rest)})
            if b in helps and b != "help":
                subs.append({"key": "help", **counts([helps[b]])})
            subs = [x for x in subs if x["visitors"] or x["views"]]
            subs.sort(key=lambda x: (x["key"] == "rest", -x["visitors"], -x["views"]))
            if subs and (len(subs) > 1 or subs[0]["key"] != "rest"):
                row["subs"] = subs
            if row["visitors"] or row["views"] or b in present:
                brands.append(row)
    finally:
        pool.shutdown(wait=False)

    brands.sort(key=lambda x: (-x["visitors"], -x["views"]))
    # Kiosk-Ablauf und Links aus den Pfaden der Website «Öffentlich» (nur bekannte Formen, keine Codes)
    funnel, links, kiosk_start = {}, {}, {}
    for p, n in paths.items():
        m = re.match(r"^/kiosk/([a-z-]+)/([a-z-]*)$", p)
        if m and brand and m.group(1) != brand:
            continue
        if m and m.group(1) in BRANDS:
            st = m.group(2) or "start"
            if st == "start" or st in STEPS:
                funnel.setdefault(m.group(1), {})[st] = funnel.get(m.group(1), {}).get(st, 0) + n
            continue
        if p == "/link/" and brand in ("", "smart-album"):  # alter NPM-Tracker, Marke fehlt im Pfad
            links["smart-album"] = links.get("smart-album", 0) + n
            continue
        m = re.match(r"^/link/([a-z-]+)/(kiosk|album-overview)?$", p)
        if m and m.group(1) in BRANDS and (not brand or m.group(1) == brand):
            links[m.group(1)] = links.get(m.group(1), 0) + n
    fun = [{"brand": b, "steps": [int(s.get(k, 0)) for k in ["start"] + STEPS]} for b, s in funnel.items() if s.get("start")]
    fun.sort(key=lambda x: -x["steps"][0])
    kiosk_start = {x["brand"]: x["steps"][0] for x in fun}

    hours = []
    keys = sorted(set(views) | set(visitors))
    for k in keys:
        hours.append({"x": k, "views": int(views.get(k, 0)), "visitors": int(visitors.get(k, 0))})

    return {
        "helpError": help_error,
        "period": period, "verlauf": verlauf if period == "heute" else "", "brand": brand,
        "from": ms(start), "to": ms(end), "sfrom": ms(sstart), "unit": unit,
        "kpis": kpis(cur, prev),
        "brands": brands,
        "countries": [{"cc": cc.lower()[:2], "visitors": int(n)} for cc, n in sorted(countries.items(), key=lambda x: -x[1])
                      if re.match(r"^[A-Za-z]{2}$", cc)][:20],
        "series": hours,
        "funnel": fun,
        "events": {
            "links": {"total": int(sum(links.values())), "by": top(links)},
            "kiosk": {"total": int(sum(kiosk_start.values())), "by": top(kiosk_start)},
            **{ev: {"total": int(events.get(ev, 0)), "by": top(values.get(ev, {}))} for ev in EVENTS},
        },
    }


def counts(rows):
    s = sum_stats(rows)
    return {"visitors": int(s.get("visitors", 0)), "views": int(s.get("pageviews", 0))}


def top(d, n=3):
    return [[k, int(v)] for k, v in sorted(d.items(), key=lambda x: -x[1]) if k and v][:n]


def narrowed(brand, full, part):
    """Zeigt der gefilterte Teil (Länder, Verlauf) dieselben Zahlen wie ungefiltert, obwohl die Marke weniger Besucher hat,
    hat Umami den Filter nicht angewendet: dann gilt «alle Marken»."""
    bv = next((b["visitors"] for b in full.get("brands", []) if b["brand"] == brand), 0)
    tv = full.get("kpis", {}).get("now", {}).get("visitors", 0)
    out = {k: "all" if bv < tv and part.get(k) and part.get(k) == full.get(k) else "brand" for k in ("countries", "series")}
    out["events"] = out["countries"]  # gleicher Endpunkt (metrics); Links und Kiosk-Starts kommen aus dem Pfad
    return out


def work_day(w):
    """Kalendertag eines Werks: created (JJJJ-MM-TT), sonst aus der Kennung (Duplicates liefert kein created)."""
    m = WORK_ID_DAY.match(str(w.get("id") or ""))
    return w.get("created") or ("-".join(m.groups()) if m else "")


def created_events(period, works, brand=""):
    """Im Zeitraum erstellte Werke je Marke. works: {Marke: [{id, created}] oder None}; None = kein Stand (Seite zeigt «–»).
    Zählt, was es noch gibt; Gelöschtes fehlt. brand: die anderen Marken stehen auf 0 wie bei den Umami-Ereignissen."""
    first = window(period)[0].date().isoformat()
    out = {}
    for b, key in WORKS.items():
        rows = works.get(b)
        n = None if rows is None else 0 if brand and brand != b else sum(1 for w in rows if work_day(w) >= first)
        out[key] = {"total": n, "by": []}
    return out


def data(period, verlauf="heute", brand="", works=None):
    """Ganzes JSON für die Seite. Fehler einzelner Teile kommen als Text, ohne Adresse und ohne Werte.
    brand filtert alles ausser der Markentabelle; Kacheln, die Umami nicht filtert, kommen ungefiltert mit scope «all»."""
    if period not in PERIODS:
        period = "heute"
    verlauf = verlauf if period == "heute" and verlauf in VERLAUF else "heute"
    brand = brand if brand in BRANDS else ""
    out = {"ok": True, "at": int(time.time() * 1000), "errors": [], "filter": brand, "scope": {}}
    if not configured():
        out.update(ok=False, errors=["Umami-Zugang für das Board fehlt (UMAMI_BOARD_API_KEY, Website-IDs)"])
        return out
    try:
        live = cached("realtime", TTL["realtime"], realtime)
        if brand:  # Umami filtert Echtzeit nicht nach Tag: Marke aus Host und Pfad wie im Ticker
            n = live["activeBy"].get(brand, 0)
            live = {"active": n, "activeBy": {brand: n} if n else {}, "ticker": [t for t in live["ticker"] if t["brand"] == brand]}
            out["scope"]["live"] = "path"
        out["live"] = dict(live, ticker=live["ticker"][:24])
    except Exception as e:  # noqa: BLE001 – Board zeigt den Fehler, läuft weiter
        out["errors"].append("Echtzeit: " + safe(e))
    try:
        full = cached(f"p:{period}:{verlauf}:", TTL[period], lambda: period_data(period, verlauf))
        if brand:
            part = cached(f"p:{period}:{verlauf}:{brand}", TTL[period], lambda: period_data(period, verlauf, brand))
            scope = narrowed(brand, full, part)
            out.update(part, brands=full["brands"])
            for k, v in scope.items():
                if v == "all":
                    out[k] = full[k]
            out["scope"].update(scope)
        else:
            out.update(full)
        if out.pop("helpError", ""):
            out["errors"].append("Hilfe-Website: " + full["helpError"] if full["helpError"] else "Hilfe-Website: keine Antwort")
    except Exception as e:  # noqa: BLE001
        out["errors"].append("Zahlen: " + safe(e))
    if out.get("events"):  # neues dict: das gespeicherte Ergebnis bleibt unverändert
        out["events"] = {**out["events"], **created_events(period, works or {}, "" if out["scope"].get("events") == "all" else brand)}
    out["ok"] = not out["errors"]
    return out


def check(peer, headers):
    """Prüfung für Administration › Board (nur angemeldet): Umami-Zugangsart, gesehene Absender-IP, Zahlen von heute je
    Website direkt aus Umami. Ohne Schlüssel und ohne Codes."""
    out = {"auth": "", "peer": str(peer), "client": family.client_ip(peer, headers, family.trusted_proxies()),
           "lan_only": LAN_ONLY, "lan_ok": lan_ok(peer, headers) if LAN_ONLY else True, "today": {}, "error": ""}
    if configured():
        start, end = window("heute")[:2]
        try:
            for name, site in SITES.items():
                if site:
                    t = stats(site, start, end)
                    out["today"][name] = {"visitors": t["visitors"], "pageviews": t["pageviews"]}
        except Exception as e:
            out["error"] = safe(e)
    # erst nach den Abfragen: ein 401 auf x-umami-api-key schaltet auf Bearer um
    out["auth"] = ("bearer" if UMAMI.key_header == "bearer" else "x-umami-api-key") if API_KEY else ("login" if USER else "")
    return out


def safe(e):
    return str(e) if isinstance(e, RuntimeError) else type(e).__name__


_flags = {}


def flag(cc):
    """Länderflagge aus Umami, im Speicher behalten (der Pi braucht Umami nicht direkt). None = keine."""
    cc = (cc or "").lower()
    if not re.fullmatch(r"[a-z]{2}", cc) or not URL:
        return None
    hit = _flags.get(cc)
    if hit and time.time() - hit[0] < FLAG_TTL:
        return hit[1]
    try:
        body, ctype = UMAMI.raw(f"/images/country/{cc}.png")
        if not ctype.startswith("image/") or len(body) > 200000:
            return None
        _flags[cc] = (time.time(), (body, ctype))
        return _flags[cc][1]
    except (urllib.error.URLError, OSError):
        return hit[1] if hit else None
