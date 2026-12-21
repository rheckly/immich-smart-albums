"""Drehscheibe Kontakte (Entscheid 207): Smart hält das zentrale Adressbuch (contacts.py, hub=True).

Schlüssel: der gemeinsame SMART_HUB_API_KEY, dazu nennt die Marke ihren Namen im Header X-Contacts-Brand; es gelten nur
die Marken aus family.json, und erst wenn sie in der Einstellung eingeschaltet sind. Freiwillig hat eine Marke einen
eigenen Schlüssel CONTACTS_KEY_<MARKE> (Grossbuchstaben, «-» als «_»); dann kommt sie nur aus dem Schlüssel.
Nach jeder Änderung hier (Verwaltung, Fristen, angenommener PUT einer Marke) schickt Smart allen eingeschalteten Marken mit
Adresse POST <url>/api/internal/contacts/hint mit demselben Schlüssel; die Marken holen dann selbst ab.
Adresse: nur die interne (Einstellung «Kontaktverwaltung synchronisieren», sonst CONTACTS_URL_<MARKE> als Vorgabe),
nie die öffentliche url aus family.json. Fehlt sie, geht kein Hinweis an die Marke (einmal geloggt «keine interne
Adresse»); sie holt dann nur in ihrem eigenen Takt über GET ab.
Kommt ein Hinweis nicht an, versucht Smart es alle RETRY Sekunden nochmals, bis er ankommt. Smart ruft bei den Marken nie PUT oder GET auf.
Pro Marke ein Schalter (Sync): ausgeschaltet bekommt sie keinen Hinweis und die internen Routen antworten 403.
Nur Standardbibliothek. Schlüssel stehen nie im Log, in einer Antwort oder in einer Datei."""
import hmac
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

PREFIX = "CONTACTS_KEY_"
URL_PREFIX = "CONTACTS_URL_"
BRAND_HEADER = "X-Contacts-Brand"  # Name der Marke beim gemeinsamen Schlüssel
NAME = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
_URL = re.compile(r"^https?://[^\s\"'<>]+$")
DEBOUNCE = 2.0
TIMEOUT = 5
RETRY = 600  # Sekunden bis zum nächsten Versuch, wenn ein Hinweis nicht ankam
FETCH_SAVE = 60  # «zuletzt abgeholt» höchstens jede Minute pro Marke in die Datei


def _brand(var, prefix):
    name = var[len(prefix):].lower().replace("_", "-")
    return name if NAME.match(name) else None


def brand_keys(environ):
    """{marke: schlüssel} aus CONTACTS_KEY_<MARKE>; leere Werte fallen weg."""
    out = {}
    for var, val in environ.items():
        if var.startswith(PREFIX) and (val or "").strip():
            b = _brand(var, PREFIX)
            if b:
                out[b] = val.strip()
    return out


def brand_urls(environ):
    """{marke: url} aus CONTACTS_URL_<MARKE>, die interne Adresse der Marke."""
    out = {}
    for var, val in environ.items():
        if var.startswith(URL_PREFIX) and _URL.match((val or "").strip()):
            b = _brand(var, URL_PREFIX)
            if b:
                out[b] = val.strip().rstrip("/")
    return out


def valid_url(url):
    return bool(_URL.match(url or ""))


def same_host(a, b):
    """True, wenn beide Adressen auf denselben Host zeigen (öffentliche Adresse aus family.json erkennen)."""
    try:
        ha, hb = urllib.parse.urlsplit(a or "").hostname, urllib.parse.urlsplit(b or "").hostname
    except ValueError:
        return False
    return bool(ha and ha == hb)


class Sync:
    """Einstellung «Kontaktverwaltung synchronisieren»: pro Marke Ja/Nein und interne Adresse, dazu «zuletzt abgeholt».
    Datei {"brands": {marke: {"on": bool, "url": str}}, "fetched": {marke: ms}}. Ohne Eintrag gilt: ein-
    geschaltet, wenn default(marke) es sagt (Vorgabe ja), Adresse aus CONTACTS_URL_<MARKE>. Keine Schlüssel in der Datei."""

    def __init__(self, path, env_urls=None, log=print, clock=time.time, default=None):
        self.default = default or (lambda brand: True)
        self.path, self.env, self.log, self.clock = path, dict(env_urls or {}), log, clock
        self._lock = threading.Lock()
        self.brands, self.fetched = {}, {}
        self._saved = {}  # marke -> Zeitpunkt, an dem «zuletzt abgeholt» zuletzt in die Datei ging
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                self.brands = {b: v for b, v in (data.get("brands") or {}).items() if NAME.match(b) and isinstance(v, dict)}
                self.fetched = {b: v for b, v in (data.get("fetched") or {}).items() if NAME.match(b) and isinstance(v, int)}
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            log(f"contacts: Einstellung Synchronisieren nicht lesbar ({type(e).__name__}), Vorgaben gelten")

    def on(self, brand):
        return bool(self.brands.get(brand, {}).get("on", self.default(brand)))

    def url(self, brand):
        return (self.brands.get(brand, {}).get("url") or self.env.get(brand) or "").rstrip("/")

    def url_from(self, brand):
        return "setting" if self.brands.get(brand, {}).get("url") else "stack" if self.env.get(brand) else ""

    def urls(self):
        return {b: u for b in set(self.brands) | set(self.env) if (u := self.url(b))}

    def set(self, brand, on=None, url=None):
        with self._lock:
            cur = dict(self.brands.get(brand, {}))
            if on is not None:
                cur["on"] = bool(on)
            if url is not None:
                if url:
                    cur["url"] = url.rstrip("/")
                else:
                    cur.pop("url", None)
            self.brands[brand] = cur
            self._save()

    def fetch(self, brand):
        """Die Marke hat abgeholt (GET): Zeitpunkt merken, höchstens jede Minute in die Datei."""
        now = self.clock()
        with self._lock:
            self.fetched[brand] = int(now * 1000)
            if now - self._saved.get(brand, 0) >= FETCH_SAVE:
                self._saved[brand] = now
                self._save()

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8", newline="") as f:
                json.dump({"brands": self.brands, "fetched": self.fetched}, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        except OSError as e:
            self.log(f"contacts: Einstellung Synchronisieren nicht gespeichert ({type(e).__name__})")


class Wishes:
    """Wunscharten der Marken (GET <url>/api/internal/wishes) für die Ansicht der Anfragen: Bezeichnung, Vorgabe der
    Gültigkeit in Tagen und Namen der Zusatzangaben. Nur im Speicher; antwortet eine Marke nicht, fehlt sie einfach."""

    KEEP, RETRY = 600, 60  # Sekunden bis zum nächsten Abruf nach Erfolg / nach Fehler

    def __init__(self, fetch, urls, clock=time.time):
        self.fetch, self.urls, self.clock = fetch, urls, clock  # fetch(url) -> (Status, JSON); urls() -> {marke: url}
        self._lock = threading.Lock()
        self._cache = {}  # marke -> (gilt bis, url, {wunsch: {...}} oder None)

    @staticmethod
    def clean(data):
        """Fremde Antwort auf die gebrauchten Felder kürzen; None, wenn sie keine Liste ist."""
        if not isinstance(data, list):
            return None
        out = {}
        for w in data[:50]:
            if not isinstance(w, dict) or not isinstance(w.get("wish"), str) or not isinstance(w.get("label"), str):
                continue
            days = w.get("expires_days")
            params = w.get("params") if isinstance(w.get("params"), list) else []
            out[w["wish"][:60]] = {
                "label": w["label"][:80],
                "days": days if isinstance(days, int) and not isinstance(days, bool) and 1 <= days <= 3650 else None,
                "params": {p["name"][:32]: p["label"][:80] for p in params[:20] if isinstance(p, dict)
                           and isinstance(p.get("name"), str) and isinstance(p.get("label"), str)}}
        return out

    def _load(self, brand, url):
        try:
            status, data = self.fetch(url.rstrip("/") + "/api/internal/wishes")
            got = self.clean(data) if status == 200 else None
        except (OSError, ValueError):
            got = None
        with self._lock:
            self._cache[brand] = (self.clock() + (self.RETRY if got is None else self.KEEP), url, got)

    def view(self, brands):
        """{marke: {wunsch: {label, days, params}}} für die gewünschten Marken; fällige parallel holen."""
        urls, now = self.urls(), self.clock()
        due = [(b, urls[b]) for b in brands if urls.get(b)
               and not (b in self._cache and self._cache[b][0] > now and self._cache[b][1] == urls[b])]
        threads = [threading.Thread(target=self._load, args=x, daemon=True) for x in due]
        for t in threads:
            t.start()
        for t in threads:
            t.join(TIMEOUT + 1)
        with self._lock:
            return {b: self._cache[b][2] for b in brands if b in self._cache and self._cache[b][2]}


class Hub:
    """Hinweise an die Marken, gebündelt: mehrere Änderungen in DEBOUNCE Sekunden = ein Hinweis pro Marke."""

    def __init__(self, book, keys, urls, log=print, opener=None, debounce=DEBOUNCE, clock=time.time, enabled=None,
                 shared="", members=None, retry=RETRY):
        self.book, self.log = book, log
        self.shared = shared or ""  # gemeinsamer Schlüssel aller Marken
        self.members = members or (lambda: [])  # fn() -> Marken, für die der gemeinsame Schlüssel gilt
        # Steht in CONTACTS_KEY_<MARKE> der gemeinsame Schlüssel, ist es kein eigener: er weist die Marke nicht aus.
        self.keys = {b: k for b, k in (keys or {}).items() if k != self.shared}
        self.urls = urls  # fn() -> {marke: url}, bei jedem Hinweis neu
        self.enabled = enabled or (lambda brand: True)  # Schalter «Kontaktverwaltung synchronisieren»
        self.opener = opener or urllib.request.urlopen
        self.debounce, self.clock = debounce, clock
        self.last = {}  # marke -> {at, ok, status}
        self._lock = threading.Lock()
        self._timer = None
        self.retry = retry
        self.missed = set()  # Marken, bei denen der letzte Hinweis nicht ankam
        self._retry_timer = None
        self._logged = {}
        self._nourl = set()  # Marken ohne interne Adresse, schon geloggt

    def key(self, brand):
        """Schlüssel für die Marke: der eigene, sonst der gemeinsame (nur Marken der Familie), sonst leer."""
        return self.keys.get(brand) or (self.shared if brand in self.members() else "")

    def known(self):
        return sorted(set(self.keys) | (set(self.members()) if self.shared else set()))

    def caller(self, header, name):
        """(Marke, "") oder (None, Fehler) zum Bearer-Schlüssel. unauthorized: Schlüssel falsch; brand: gemeinsamer
        Schlüssel, aber kein oder ein unbekannter Name. Marken mit eigenem Schlüssel kommen nur mit diesem hinein."""
        given = str(header or "")
        given = (given[7:].strip() if given.startswith("Bearer ") else "").encode("utf-8")
        found = None
        for b, k in self.keys.items():
            if given and hmac.compare_digest(given, k.encode("utf-8")):
                found = b
        if found:
            return found, ""
        if not (given and self.shared and hmac.compare_digest(given, self.shared.encode("utf-8"))):
            return None, "unauthorized"
        name = str(name or "").strip()
        if NAME.match(name) and name in self.members() and name not in self.keys:
            return name, ""
        return None, "brand"

    def brands(self):
        """Für die Verwaltung: jede verbundene Marke (eigener Schlüssel oder eingeschaltet), ob eine Adresse da ist,
        letzter Hinweis. Ohne Schlüssel und URL."""
        urls = self._urls()
        return [{"brand": b, "url": bool(urls.get(b)), "on": bool(self.enabled(b)), "last": self.last.get(b)}
                for b in self.known() if b in self.keys or self.enabled(b)]

    def _urls(self):
        try:
            return self.urls() or {}
        except (OSError, ValueError) as e:
            self.log(f"contacts: Adressen der Marken nicht lesbar ({type(e).__name__})")
            return {}

    def flush(self):
        """Die Drehscheibe meldet nirgends hin: pending leeren, damit Grabsteine nach 12 Monaten wegkommen."""
        with self.book.lock:
            if any(self.book.sync["pending"].values()):
                self.book.sync["pending"] = {k: [] for k in self.book.sync["pending"]}
                self.book.save_sync()

    def changed(self):
        """Nach jeder Änderung: pending leeren, Hinweis an alle Marken nach DEBOUNCE Sekunden."""
        self.flush()
        if not self.known():
            return
        with self._lock:
            if self._timer:
                return
            self._timer = threading.Timer(self.debounce, self._fire)
            self._timer.daemon = True
            self._timer.start()

    def _fire(self):
        with self._lock:
            self._timer = None
        self.hint_all()

    def _again(self):
        """Verpasste Hinweise nochmals schicken."""
        with self._lock:
            self._retry_timer = None
            todo = set(self.missed)
        self.hint_all(todo)

    def _plan_retry(self):
        with self._lock:
            if not self.missed or self._retry_timer:
                return
            self._retry_timer = threading.Timer(self.retry, self._again)
            self._retry_timer.daemon = True
            self._retry_timer.start()

    def hint_all(self, only=None):
        """Hinweis an alle eingeschalteten Marken mit Adresse, mit only nur an diese. Verpasste kommen später nochmals."""
        urls = self._urls()
        for b in self.known() if only is None else sorted(only):
            if not self.enabled(b) or not self.key(b):
                self.missed.discard(b)
                continue
            if urls.get(b):
                if not self.hint(b, urls[b]):
                    self.missed.add(b)
            elif b not in self._nourl:
                self._nourl.add(b)
                self.log(f"contacts: keine interne Adresse für {b} (CONTACTS_URL_{b.upper().replace('-', '_')}), kein Hinweis")
            if not urls.get(b):
                self.missed.discard(b)
        self._plan_retry()

    def hint(self, brand, url):
        """POST hint an die Marke; zurück True bei 2xx. Status steht danach in self.last[brand]."""
        req = urllib.request.Request(url.rstrip("/") + "/api/internal/contacts/hint", data=b"{}", method="POST",
                                     headers={"Authorization": f"Bearer {self.key(brand)}",
                                              "Content-Type": "application/json"})
        try:
            with self.opener(req, timeout=TIMEOUT) as r:
                status = r.status
        except urllib.error.HTTPError as e:
            status = e.code
        except (OSError, ValueError):
            status = 0
        ok = 200 <= status < 300
        self.last[brand] = {"at": int(self.clock() * 1000), "ok": ok, "status": status}
        if ok:
            self.missed.discard(brand)
        if not ok and self.clock() - self._logged.get(brand, 0) > 3600:
            self._logged[brand] = self.clock()
            self.log(f"contacts: Hinweis an {brand} nicht angekommen (HTTP {status or 'keine Verbindung'})")
        return ok
