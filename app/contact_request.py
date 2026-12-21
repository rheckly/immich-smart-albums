"""contact_request.py 1.0.5 (api 1) – öffentliches Formular «Zugang anfragen», Partner von contacts.py.

Gemeinsamer Baustein (Entscheid 207). Quelle: immich-tools-template/bausteine/src/, Änderungen nur über «Marken Entwicklungen».

Nur Standardbibliothek. Läuft nur auf dem öffentlichen Port der Marke. Es gibt nie Kontakte aus und verrät nie, ob eine
E-Mail bekannt ist: jede gültige Eingabe bekommt dieselbe Antwort {"ok": true}. Intern braucht es vom Adressbuch nur
by_email, add_contact, open_request, blocked und add_request (PUBLIC_USES).
Schutz: Körper höchstens 1 KB (413 tooLarge), Limit pro IP und Stunde (CONTACTS_RATE, Vorgabe 5) und für alle IPs
zusammen (CONTACTS_RATE_TOTAL, Vorgabe 50), beides 429 tooMany ohne Meldung; unsichtbares Köder-Feld «website»; höchstens
eine offene Anfrage pro E-Mail und App; bestehende Kontakte bleiben unverändert.
Die IP gibt die Marke mit client_ip(): X-Forwarded-For gilt nur, wenn der direkte Absender in trusted_proxies steht.
Jede POST-Antwort dauert gleich lang (MIN_SECONDS, Vorgabe 0.3 s), damit auch die Zeit nichts über Kontakte verrät:
geprüft wird ohne Adressbuch, gespeichert und gemeldet (notify) danach im Arbeitsfaden. Scheitert das Speichern, bekommt
der Besucher trotzdem {"ok": true}; der Fehler geht ohne Inhalt an on_error (Vorgabe stderr).
Gesperrter Kontakt: Anfrage sofort rejected mit note «disabled», notify=False.
Die Marke gibt die Wunscharten [{wish, label, params, expires_days}] und meldet neue Anfragen über Form(notify=…); Texte über ihr i18n.
"""
import json
import os
import queue
import sys
import threading
import time

from contacts import TEXT_LEN, ContactError, clean_email, clean_limited, clean_name, clean_reason

VERSION = "1.0.5"
API = 1
MAX_BODY = 1024
TRAP = "website"
MIN_SECONDS = 0.3
PUBLIC_USES = ("lock", "by_email", "add_contact", "open_request", "blocked", "add_request")


def _rate(name, default):
    try:
        return max(1, int(os.environ.get(name, str(default))))
    except ValueError:
        return default


def client_ip(remote, forwarded="", trusted_proxies=()):
    """Adresse für das Limit. X-Forwarded-For nur hinter einem vertrauenswürdigen Proxy, dann der letzte fremde Eintrag."""
    remote = str(remote or "").strip()
    if remote not in set(trusted_proxies or ()):
        return remote
    chain = [p.strip() for p in str(forwarded or "").split(",") if p.strip()]
    for ip in reversed(chain):
        if ip not in set(trusted_proxies):
            return ip
    return remote


class Limiter:
    """Gleitendes Fenster pro IP und für alle zusammen, nur im Speicher; ein Neustart setzt es zurück."""

    def __init__(self, per_hour=None, total=None, clock=time.time):
        self.per_hour = per_hour or _rate("CONTACTS_RATE", 5)
        self.total = total or _rate("CONTACTS_RATE_TOTAL", 50)
        self.clock = clock
        self.hits, self.all = {}, []
        self.lock = threading.Lock()

    def allow(self, ip):
        now = self.clock()
        with self.lock:
            self.all = [t for t in self.all if t > now - 3600]
            hits = [t for t in self.hits.get(ip, []) if t > now - 3600]
            ok = len(hits) < self.per_hour and len(self.all) < self.total
            if ok:
                hits.append(now)
                self.all.append(now)
            self.hits[ip] = hits
            if len(self.hits) > 10000:
                self.hits = {k: v for k, v in self.hits.items() if v and v[-1] > now - 3600}
            return ok


def clean_params(wish, body):
    out = {}
    given = body.get("params") if isinstance(body.get("params"), dict) else {}
    for p in wish.get("params") or []:
        limit = min(int(p.get("max") or TEXT_LEN), TEXT_LEN)  # nie mehr, als der Kern annimmt
        v = clean_limited(given.get(p["name"]), limit, f"params.{p['name']}")
        if p.get("required") and not v:
            raise ContactError(f"params.{p['name']}", "required")
        if v:
            out[p["name"]] = v
    return out


class Form:
    """book: contacts.Book der Marke; wishes: fn() → Liste der Wunscharten; notify(req): neue Anfrage melden.
    Gespeichert wird in einem eigenen Arbeitsfaden (runner), damit die Antwortzeit nie vom Adressbuch abhängt."""

    def __init__(self, book, wishes, limiter=None, min_seconds=MIN_SECONDS, clock=time.perf_counter, sleep=time.sleep,
                 notify=None, runner=None, on_error=None):
        self.book, self.wishes = book, wishes
        self.limiter = limiter or Limiter()
        self.min_seconds, self.clock, self.sleep = min_seconds, clock, sleep
        self.notify = notify or (lambda req: None)
        self.on_error = on_error or _report
        self.runner = runner or Worker(self.on_error)

    def info(self):
        """GET: nur die Wunscharten."""
        return {"wishes": [{"wish": w["wish"], "label": w["label"], "params": w.get("params") or []}
                           for w in self.wishes()]}

    def check(self, raw, ip):
        """Prüft alles ohne Zugriff aufs Adressbuch. Zurück: Eingabe zum Speichern oder None (Köder). Wirft ContactError."""
        if len(raw or b"") > MAX_BODY:
            raise ContactError("", "tooLarge", 413)
        if not self.limiter.allow(ip or "?"):
            raise ContactError("", "tooMany", 429)
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            raise ContactError("", "badBody") from None
        if not isinstance(body, dict):
            raise ContactError("", "badBody")
        if str(body.get(TRAP) or "").strip():
            return None
        first, last = clean_name(body.get("first"), "first"), clean_name(body.get("last"), "last")
        email = clean_email(body.get("email"))
        wishes = {w["wish"]: w for w in self.wishes()}
        wish = wishes.get(body.get("wish"))
        if not wish and not body.get("wish") and len(wishes) == 1:
            wish = next(iter(wishes.values()))
        if not wish:
            raise ContactError("wish", "wish")
        return {"first": first, "last": last, "email": email, "lang": "en" if body.get("lang") == "en" else "de",
                "wish": wish["wish"], "params": clean_params(wish, body), "reason": clean_reason(body.get("reason"))}

    def store(self, given):
        """Speichert eine geprüfte Eingabe. Zurück: (Anfrage oder None, melden?)."""
        book = self.book
        with book.lock:
            c = book.by_email(given["email"])
            if not c:
                c = book.add_contact({k: given[k] for k in ("first", "last", "email", "lang")}, state="open")
            if book.open_request(c["id"]):
                return None, False
            if book.blocked(c["id"]):
                return book.add_request(c["id"], given["wish"], given["params"], given["reason"], "rejected",
                                        "disabled"), False
            return book.add_request(c["id"], given["wish"], given["params"], given["reason"]), True

    def submit(self, raw, ip):
        """Prüfen und gleich speichern (ohne Zeitschutz, für die Marke und Tests). Zurück: (Antwort, Anfrage, melden?)."""
        given = self.check(raw, ip)
        req, notify = self.store(given) if given else (None, False)
        return {"ok": True}, req, notify

    def store_and_notify(self, given):
        req, notify = self.store(given)
        if notify:
            self.notify(req)


def _report(exc):
    """Ohne Inhalt: der Fehlertext könnte Personendaten enthalten."""
    print(f"contact_request: speichern fehlgeschlagen ({type(exc).__name__})", file=sys.stderr, flush=True)


class Worker:
    """Ein Arbeitsfaden, der Speicheraufträge der Reihe nach erledigt. Fehler gehen an on_error, nie an den Besucher."""

    def __init__(self, on_error, size=100):
        self.on_error, self.jobs = on_error, queue.Queue(size)
        threading.Thread(target=self._run, name="contact-request", daemon=True).start()

    def __call__(self, fn):
        try:
            self.jobs.put_nowait(fn)
        except queue.Full as e:
            self.on_error(e)

    def _run(self):
        while True:
            fn = self.jobs.get()
            try:
                fn()
            except Exception as e:  # noqa: BLE001 – der Faden darf nie sterben
                self.on_error(e)
            finally:
                self.jobs.task_done()

    def flush(self):
        """Wartet, bis alle Aufträge erledigt sind (Tests, Herunterfahren)."""
        self.jobs.join()


def handle_public(form, method, raw=b"", ip=""):
    """Öffentlicher Port, /api/request-access. ip aus client_ip(). Zurück: (status, json).
    Geprüft wird sofort (400/413/429 wie bisher), gespeichert und gemeldet im Arbeitsfaden. Jede POST-Antwort kommt nach
    genau form.min_seconds, egal wie lange das Speichern dauert; das Prüfen liest das Adressbuch nie."""
    if method == "GET":
        return 200, form.info()
    if method != "POST":
        return 405, {"error": "method"}
    start = form.clock()
    try:
        given = form.check(raw, ip)
        if given:
            form.runner(lambda: form.store_and_notify(given))
        out = 200, {"ok": True}
    except ContactError as e:
        out = e.status, e.json()
    rest = form.min_seconds - (form.clock() - start)
    if rest > 0:
        form.sleep(rest)
    return out
