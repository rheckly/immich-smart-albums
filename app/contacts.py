"""contacts.py 1.0.8 (api 1) – Adressbuch und Anfragen mit Abgleich über eine Drehscheibe, Partner von contact_request.py und hp-contacts.js.

Gemeinsamer Baustein (Entscheid 207). Quelle: immich-tools-template/bausteine/src/, Änderungen nur über «Marken Entwicklungen».

Nur Standardbibliothek. Marke, Ablage und Schlüssel kommen als Parameter oder Umgebungsvariable:
  CONTACTS_DIR     Ablageordner (contacts.json, requests.json, local.json, sync.json)
  CONTACTS_BRAND   Name dieser App in updated_by, by und brand (^[a-z][a-z0-9-]{0,31}$)
  SMART_HUB_URL    interne Adresse von Smart (Drehscheibe für den Abgleich), leer = die App läuft allein
  SMART_HUB_API_KEY gemeinsamer Bearer-Schlüssel aller Marken, auch für den Abgleich (beide Richtungen)
  CONTACTS_KEY     freiwillig: eigener Schlüssel dieser Marke statt SMART_HUB_API_KEY
  CONTACTS_FIELDS  Weissliste der Stammdaten, mit Komma getrennt; Vorgabe ist der volle Datensatz (FIELDS)
Texte liefert die Marke über ihr i18n; der Baustein meldet nur ContactError(field, code).
by ist immer der Name einer App, who eine Rolle oder ein Benutzername ohne @domain (clean_who), nie eine E-Mail.

Schlüssel: alle Marken teilen sich SMART_HUB_API_KEY und nennen ihren Namen im Header X-Contacts-Brand; die Drehscheibe
nimmt nur ihr bekannte Marken an. Damit vertrauen sich die Marken gegenseitig: der Name ist eine Angabe, kein Nachweis.
Mit einem eigenen Schlüssel (CONTACTS_KEY) kommt die Marke aus dem Schlüssel (caller_for, hmac.compare_digest).
Nie kommt sie aus dem Body. Was ein Absender (caller) ändert, muss sein
by bzw. updated_by tragen; disabled_brands.<marke> setzt nur die Marke selbst (oder der Admin der Drehscheibe lokal),
done/error nur die Marke der Anfrage. Sonst «forbidden» (403), und nichts wird übernommen. Ins Log kommt dann
«contacts: 403 <caller> <kind> <id> <reason>» (reason: tomb, brand, core, state, brandOnly, disabled, disabledBrands, page),
ohne Inhalt und Personendaten, höchstens einmal pro caller und Minute.
Die Marke bietet intern nur POST /api/internal/contacts/hint an und holt selbst ab; PUT und GET bedient nur die Drehscheibe
(handle_internal mit hub=True).

Datensätze (seq nur lokal, nie übertragen):
  Kontakt  {id, <Weissliste>, updated, updated_by, state {v, at, by, who},
            disabled {on, at, by, who, note}, disabled_brands {<marke>: {on, at, by, who, note}},
            page {id, origin, updated, by}, deleted, seq}
           page (seit 1.0.7, Konzept Persönliche Homepage Kap. 7): wo die Persönliche Homepage des Kontakts liegt,
           nie mit Schlüssel. id = link-id (16 hex, "" = keine Homepage), origin = öffentliche Adresse der App,
           updated = Zeit der letzten Erneuerung. Setzt nur die App, die die Homepage führt (Smart-Album, set_page);
           den ganzen Link holt eine Marke einzeln über GET /api/internal/contact-page/<contact-id> (Entscheid 236).
           state.v: open | active | rejected
  Anfrage  {id, contact, brand, wish, params, reason, created, updated, updated_by,
            state {v, at, by, who, note, expires_days, grant, error}, deleted, seq}
           state.v nur vorwärts: open → released | rejected, released → done | error (done/error setzt nur brand)
  Grabstein {id, deleted, updated, updated_by, seq}: ohne Inhalt, 12 Monate
  local.json {id: {on, at, by, who, note}}: Sperre nur in dieser App, nie im Abgleich

Zusammenführen, auf allen Seiten gleich:
- state, disabled, page und jeder Eintrag in disabled_brands sind eigene Felder mit eigenem at/by und werden einzeln
  zusammengeführt. Der Rest (Stammdaten bzw. Kopf der Anfrage) gleicht sich als Ganzes nach updated/updated_by ab.
- Für jedes Feld und jeden Block: 1. das grössere at bzw. updated gewinnt; 2. bei Gleichstand das alphabetisch spätere
  by bzw. updated_by; 3. bei Gleichstand der grössere sha256 über das kanonische JSON (sort_keys, separators=(',',':'),
  ensure_ascii=False, UTF-8, ohne seq und ohne lokale Felder); 4. sind auch die Hashes gleich, ist es dieselbe Fassung.
- Sperren vor allem anderen: im Zweifel gesperrt. Eine kaputte Sperre wird nie übernommen; fehlt die eigene auch, gilt
  {on: true}. Aufheben setzt {on: false} mit Zeitstempel, der Eintrag wird nie gelöscht.
- Ein Rückschritt von state.v wird abgewiesen, auch mit neuerem at.
- Ein Grabstein gewinnt, wenn sein updated mindestens so neu ist wie die neueste Zeit im Datensatz.
- Eigene Zeiten steigen streng (mindestens letzte eigene + 1 ms).
- Änderungen, deren neueste Zeit älter als 12 Monate ist, werden mit «stale» abgewiesen; dann folgt ein voller Abgleich.
  Lehnt die Drehscheibe einen Datensatz auch direkt nach dem vollen Abgleich als stale ab, bleibt er hier, wird aber
  nicht mehr gemeldet (sync.json refused), bis er sich wieder ändert.
- Fristen: Anfragen open/rejected und Kontakte open ohne Anfrage werden nach 30 Tagen zum Grabstein. Gesperrte Kontakte
  bleiben, bis die Sperre weg ist. Eine Sperre nur in local.json kennen die anderen Apps nicht: ihr Grabstein gilt auch hier.
- Eine E-Mail, ein Kontakt: «+ Kontakt» übernimmt einen nie freigegebenen Datensatz mit derselben E-Mail (samt Sperre),
  und eine Freigabe geht an den schon aktiven Kontakt. Bestehende doppelte werden nie gelöscht oder zusammengelegt.
"""
import hashlib
import hmac
import json
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.request
import uuid
from datetime import date

VERSION = "1.0.7"
API = 1
KINDS = ("contacts", "requests")
FIELDS = ("first", "last", "email", "phone", "lang", "note", "birth", "has_overview")  # voller Datensatz
REQUIRED = ("first", "last", "email")
REQUEST_CORE = ("contact", "brand", "wish", "params", "reason", "created")
CONTACT_STATES = ("open", "active", "rejected")
REQUEST_STATES = ("open", "released", "rejected", "done", "error")
REQUEST_NEXT = {"open": ("released", "rejected"), "released": ("done", "error")}
BRAND_ONLY = ("done", "error")
TOMB_DAYS, OPEN_DAYS = 365, 30
DAY_MS = 86400 * 1000
NAME_LEN, NOTE_LEN, REASON_LEN, TEXT_LEN = 60, 500, 300, 200
ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")  # nur uuid4
NAME = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
EMAIL = re.compile(r"[^@\s]+@(?:[\w-]+\.)+[\w-]{2,}")
PAGE_ID = re.compile(r"^(?:[0-9a-f]{16})?$")
ORIGIN = re.compile(r"^https?://[A-Za-z0-9.-]+(?::[0-9]{1,5})?(?:/[A-Za-z0-9._~/-]*)?$")
CLOSED = {"on": True, "at": 0, "by": "", "who": "", "note": "invalid"}  # fail closed


class ContactError(ValueError):
    """Feldfehler mit Code für das i18n der Marke. status: HTTP-Status für die Antwort."""

    def __init__(self, field, code, status=400, **vars):
        super().__init__(code)
        self.field, self.code, self.status, self.vars = field, code, status, vars

    def json(self):
        return {"error": self.code, "field": self.field, **self.vars}


def now_ms():
    return int(time.time() * 1000)


def new_id():
    return str(uuid.uuid4())


# ---------- Felder ----------
def clean_text(v, limit):
    return " ".join(unicodedata.normalize("NFC", str(v or "")).split())[:limit]


def clean_limited(v, limit, field):
    """Benutzereingabe: Leerraum zusammengefasst, zu lang = 400 tooLong mit field und max, nie still gekürzt.
    Gilt für neue Eingaben (Formular und Verwaltung); der Abgleich prüft Längen nicht, damit ältere, längere Einträge
    durchkommen. Vom System gefüllte Felder (who, Fehlertext, Sperrgrund «disabled») werden weiter gekürzt."""
    s = " ".join(unicodedata.normalize("NFC", str(v or "")).split())
    if len(s) > limit:
        raise ContactError(field, "tooLong", max=limit)
    return s


def clean_reason(v):
    """Grund einer neuen Anfrage, höchstens REASON_LEN."""
    return clean_limited(v, REASON_LEN, "reason")


def clean_params(params, limit=None):
    """Zusatzangaben einer neuen Anfrage: Schlüssel höchstens 32, Werte höchstens limit (Vorgabe TEXT_LEN)."""
    out = {}
    for k, v in (params or {}).items():
        k = str(k)
        if not k or len(k) > 32:
            raise ContactError("params", "param")
        out[k] = clean_limited(v, limit or TEXT_LEN, f"params.{k}")
    return out


def clean_who(v):
    """Rolle oder Benutzername für «who», nie eine E-Mail: alles ab «@» fällt weg (admin:booklet, anna)."""
    return re.sub(r"[^\w:.-]", "", str(v or "").split("@")[0])[:NAME_LEN]


def clean_name(v, field):
    s = clean_limited(v, NAME_LEN, field)
    if not s:
        raise ContactError(field, "required")
    return s


def clean_email(v):
    s = unicodedata.normalize("NFC", str(v or "")).strip().lower()
    if not s:
        raise ContactError("email", "required")
    if len(s) > 100 or not EMAIL.fullmatch(s):
        raise ContactError("email", "email")
    return s


def clean_phone(v):
    """079 123 45 67 → +41791234567, 0049… → +49… (Vorgabe-Land Schweiz). Leer erlaubt."""
    s = "".join(str(v or "").split())
    for c in "-/().":
        s = s.replace(c, "")
    if not s:
        return ""
    if s.startswith("00"):
        s = "+" + s[2:]
    elif s.startswith("0"):
        s = "+41" + s[1:]
    elif not s.startswith("+"):
        s = "+" + s
    if not re.fullmatch(r"\+[1-9]\d{7,14}", s):
        raise ContactError("phone", "phone")
    return s


def clean_birth(v):
    """«1966-05-17» oder ohne Jahr «--05-17», leer = keins."""
    s = str(v or "").strip()
    if not s:
        return ""
    m = re.fullmatch(r"(\d{4}|-)-(\d{2})-(\d{2})", s)
    try:
        if not m:
            raise ValueError
        year = int(m.group(1)) if m.group(1) != "-" else 2000  # Schaltjahr: 29.2. ohne Jahr geht
        d = date(year, int(m.group(2)), int(m.group(3)))
        if m.group(1) != "-" and not (1900 <= year and d <= date.today()):
            raise ValueError
    except ValueError:
        raise ContactError("birth", "birth") from None
    return s


def parse_fields(value):
    """Weissliste aus Parameter oder CONTACTS_FIELDS; first, last, email gehören immer dazu."""
    if value is None:
        value = os.environ.get("CONTACTS_FIELDS", "")
    if isinstance(value, str):
        value = [v.strip() for v in value.split(",") if v.strip()]
    chosen = [f for f in FIELDS if f in (value or FIELDS)]
    return tuple(dict.fromkeys(list(REQUIRED) + chosen))


# ---------- Zusammenführen ----------
def canonical(obj):
    """Kanonisches JSON als UTF-8-Bytes, ohne seq."""
    if isinstance(obj, dict):
        obj = {k: v for k, v in obj.items() if k != "seq"}
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _order(d, ts, by):
    return (int(d.get(ts) or 0), str(d.get(by) or ""), hashlib.sha256(canonical(d)).hexdigest())


def wins(a, b, ts="updated", by="updated_by"):
    """Gewinnt a gegen b? Zeit, dann Name alphabetisch, dann sha256. Gleich = False (dieselbe Fassung)."""
    return b is None or _order(a, ts, by) > _order(b, ts, by)


def valid_mark(m):
    return (isinstance(m, dict) and isinstance(m.get("on"), bool) and isinstance(m.get("at"), int)
            and isinstance(m.get("by"), str))


def valid_page(p):
    """page nur mit den vier Feldern, ohne Schlüssel; alles andere wird nicht übernommen."""
    return (isinstance(p, dict) and set(p) == {"id", "origin", "updated", "by"} and isinstance(p["id"], str)
            and bool(PAGE_ID.match(p["id"])) and isinstance(p["origin"], str) and len(p["origin"]) <= 200
            and (p["origin"] == "" or bool(ORIGIN.match(p["origin"]))) and isinstance(p["updated"], int)
            and isinstance(p["by"], str) and bool(NAME.match(p["by"])))


def _valid_state(kind, s):
    states = CONTACT_STATES if kind == "contacts" else REQUEST_STATES
    return isinstance(s, dict) and s.get("v") in states and isinstance(s.get("at"), int) and isinstance(s.get("by"), str)


def newest(rec):
    """Neueste Zeit im Datensatz (Kopf, state, Sperren, Grabstein)."""
    times = [rec.get("updated"), rec.get("deleted"), (rec.get("state") or {}).get("at"),
             (rec.get("disabled") or {}).get("at") if isinstance(rec.get("disabled"), dict) else 0,
             (rec.get("page") or {}).get("updated") if isinstance(rec.get("page"), dict) else 0]
    marks = rec.get("disabled_brands") if isinstance(rec.get("disabled_brands"), dict) else {}
    times += [m.get("at") for m in marks.values() if isinstance(m, dict)]
    return max([t for t in times if isinstance(t, int)] or [0])


def public(rec):
    return {k: v for k, v in rec.items() if k != "seq"}


class Book:
    """Adressbuch und Anfragen einer App. Alle Angaben als Parameter, sonst aus CONTACTS_*."""

    def __init__(self, data_dir=None, brand=None, fields=None, clock=now_ms, log=print):
        brand = brand or os.environ.get("CONTACTS_BRAND", "")
        if not NAME.match(brand or ""):
            raise ValueError(f"brand ungültig: {brand!r}")
        self.brand, self.clock, self.log = brand, clock, log
        self.fields = parse_fields(fields)
        self.root = data_dir or os.environ.get("CONTACTS_DIR", "")
        if not self.root:
            raise ValueError("CONTACTS_DIR fehlt")
        os.makedirs(self.root, exist_ok=True)
        self.lock = threading.RLock()
        self._forbid_logged = {}
        self.data = {k: self._read(k) for k in KINDS}
        self.local = self._read("local")
        sync = self._read("sync")
        self.sync = {"seq": {k: int((sync.get("seq") or {}).get(k) or 0) for k in KINDS},
                     "pending": {k: list((sync.get("pending") or {}).get(k) or []) for k in KINDS},
                     "refused": {k: list((sync.get("refused") or {}).get(k) or []) for k in KINDS},
                     "since": {k: int((sync.get("since") or {}).get(k) or 0) for k in KINDS},
                     "full": bool(sync.get("full")), "synced": bool(sync.get("synced")),
                     "last": int(sync.get("last") or 0)}
        self.on_delete = []  # Rückrufe fn(contact_id): die Marke löscht ihre Einladungen und Verläufe

    # ---------- Ablage ----------
    def _file(self, name):
        return os.path.join(self.root, f"{name}.json")

    def _read(self, name):
        """Liest nie mit Fehler: fehlt die Datei oder ist sie kaputt, leer und ein Log-Eintrag."""
        path = self._file(name)
        if not os.path.exists(path):
            return {}
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
        self.log(f"contacts: {name}.json unlesbar, leer")
        return {}

    def _write(self, name, data):
        path = self._file(name)
        with open(path + ".tmp", "w", encoding="utf-8", newline="") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(path + ".tmp", path)

    def save_sync(self):
        with self.lock:
            self._write("sync", self.sync)

    def tick(self):
        """Eigene Zeit, streng steigend."""
        with self.lock:
            self.sync["last"] = max(self.clock(), self.sync["last"] + 1)
            return self.sync["last"]

    def _after(self, rec):
        """Eigene Zeit, sicher neuer als alles im Datensatz, auch wenn die Uhr der anderen App vorgeht."""
        with self.lock:
            self.sync["last"] = max(self.tick(), newest(rec) + 1)
            return self.sync["last"]

    def _store(self, kind, rec, report=True):
        with self.lock:
            self.sync["seq"][kind] += 1
            rec = {**public(rec), "seq": self.sync["seq"][kind]}
            self.data[kind][rec["id"]] = rec
            pending = self.sync["pending"][kind]
            if report and rec["id"] not in pending:
                pending.append(rec["id"])
            elif not report and rec["id"] in pending:
                pending.remove(rec["id"])
            if rec["id"] in self.sync["refused"][kind]:
                self.sync["refused"][kind].remove(rec["id"])
            self._write(kind, self.data[kind])
            self._write("sync", self.sync)
            return rec

    def _live(self, kind, rid):
        rec = self.data[kind].get(rid)
        if not rec or rec.get("deleted"):
            raise KeyError(rid)
        return public(rec)

    def _mark(self, on=False, who="", note=""):
        note = clean_limited(note, NOTE_LEN, "note")
        return {"on": bool(on), "at": self.tick(), "by": self.brand, "who": clean_who(who), "note": note}

    def _core_keys(self, kind):
        return self.fields if kind == "contacts" else REQUEST_CORE

    # ---------- Kontakte ----------
    def clean_contact(self, body):
        body = body if isinstance(body, dict) else {}
        out = {"first": clean_name(body.get("first"), "first"), "last": clean_name(body.get("last"), "last"),
               "email": clean_email(body.get("email"))}
        cleaners = {"phone": clean_phone, "birth": clean_birth, "lang": lambda v: "en" if v == "en" else "de",
                    "note": lambda v: clean_limited(v, NOTE_LEN, "note"), "has_overview": bool}
        for f in self.fields:
            if f in cleaners:
                out[f] = cleaners[f](body.get(f))
        return out

    def contact(self, cid):
        rec = self.data["contacts"].get(cid)
        return rec if rec and not rec.get("deleted") else None

    def contacts(self, state=None):
        out = [c for c in self.data["contacts"].values() if not c.get("deleted")
               and (not state or (c.get("state") or {}).get("v") == state)]
        return sorted(out, key=lambda c: (c["first"].lower(), c["last"].lower(), c["id"]))

    def by_email(self, email):
        """Kontakt zur E-Mail. Gibt es aus dem Abgleich mehrere, zählt der aktive."""
        email = str(email or "").strip().lower()
        found = [c for c in self.contacts() if c.get("email") == email]
        return next((c for c in found if c["state"]["v"] == "active"), found[0] if found else None)

    def _email_free(self, email, cid=None):
        other = self.by_email(email)
        if other and other["id"] != cid:
            raise ContactError("email", "emailTaken", 409, id=other["id"])

    def add_contact(self, body, state="active", who=""):
        """Neuer Kontakt. Gehört die E-Mail einem nie freigegebenen ohne offene Anfrage, wird dieser aktiv: Angaben aus
        body, was dort fehlt, bleibt; eine Sperre auch."""
        if state not in CONTACT_STATES:
            raise ContactError("state", "state")
        with self.lock:
            clean = self.clean_contact(body)
            old = self.by_email(clean["email"])
            if (old and state == "active" and old["state"]["v"] != "active"
                    and not self.requests(contact=old["id"], state="open")):
                rec = public(old)
                rec.update(self.clean_contact({**{k: rec[k] for k in self.fields if k in rec}, **body}))
                t = self._after(old)
                rec.update(updated=t, updated_by=self.brand,
                           state={"v": state, "at": t, "by": self.brand, "who": clean_who(who)})
                return self._store("contacts", rec)
            self._email_free(clean["email"])
            t = self.tick()
            return self._store("contacts", {
                "id": new_id(), **clean, "updated": t, "updated_by": self.brand,
                "state": {"v": state, "at": t, "by": self.brand, "who": clean_who(who)},
                "disabled": {"on": False, "at": t, "by": self.brand, "who": "", "note": ""},
                "disabled_brands": {}, "deleted": None})

    def edit_contact(self, cid, body):
        with self.lock:
            rec = self._live("contacts", cid)
            clean = self.clean_contact(body)
            self._email_free(clean["email"], cid)
            rec.update(clean, updated=self.tick(), updated_by=self.brand)
            return self._store("contacts", rec)

    def set_state(self, cid, state, who=""):
        if state not in CONTACT_STATES:
            raise ContactError("state", "state")
        with self.lock:
            rec = self._live("contacts", cid)
            rec["state"] = {"v": state, "at": self.tick(), "by": self.brand, "who": clean_who(who)}
            return self._store("contacts", rec)

    def disable(self, cid, on, scope="global", who="", note=""):
        """scope: global (alle Apps), brand (nur diese App, im Abgleich sichtbar), local (nur hier, nie im Abgleich)."""
        with self.lock:
            rec = self._live("contacts", cid)
            mark = self._mark(on, who, note)
            if scope == "local":
                self.local[cid] = mark
                self._write("local", self.local)
                self._write("sync", self.sync)
                return self.contact(cid)
            if scope == "global":
                rec["disabled"] = mark
            elif scope == "brand":
                rec["disabled_brands"] = {**(rec.get("disabled_brands") or {}), self.brand: mark}
            else:
                raise ContactError("scope", "scope")
            return self._store("contacts", rec)

    def set_page(self, cid, link_id, origin):
        """Persönliche Homepage am Kontakt eintragen (nur die App, die sie führt). link_id "" = keine Homepage.
        Nie den Schlüssel übergeben: es gibt kein Feld dafür."""
        page = {"id": str(link_id or ""), "origin": str(origin or "").rstrip("/"), "updated": 0, "by": self.brand}
        if not valid_page(page):
            raise ContactError("page", "page")
        with self.lock:
            rec = self._live("contacts", cid)
            old = rec.get("page") or {}
            if old.get("id") == page["id"] and old.get("origin") == page["origin"] and old.get("by") == self.brand:
                return rec
            rec["page"] = {**page, "updated": self._after(rec)}
            return self._store("contacts", rec)

    def blocked(self, cid, brand=None):
        """Gesperrt für die App: global, pro App oder lokal, oder unklar (fail closed). Fehlt der Kontakt: gesperrt."""
        brand = brand or self.brand
        c = self.contact(cid)
        if not c:
            return True
        d = c.get("disabled")
        if not valid_mark(d) or d["on"]:
            return True
        marks = c.get("disabled_brands")
        m = marks.get(brand) if isinstance(marks, dict) else CLOSED
        if m is not None and (not valid_mark(m) or m["on"]):
            return True
        if brand == self.brand:
            loc = self.local.get(cid)
            if loc is not None and (not valid_mark(loc) or loc["on"]):
                return True
        return False

    def delete_contact(self, cid):
        """Grabstein für den Kontakt und seine Anfragen, danach die Rückrufe der Marke."""
        with self.lock:
            self._live("contacts", cid)
            for r in list(self.data["requests"].values()):
                if r.get("contact") == cid and not r.get("deleted"):
                    self._tomb("requests", r["id"])
            self._tomb("contacts", cid)
            if self.local.pop(cid, None) is not None:
                self._write("local", self.local)
        for fn in self.on_delete:
            fn(cid)

    def _tomb(self, kind, rid):
        t = self._after(self.data[kind].get(rid) or {})
        return self._store(kind, {"id": rid, "deleted": t, "updated": t, "updated_by": self.brand})

    # ---------- Anfragen ----------
    def request(self, rid):
        rec = self.data["requests"].get(rid)
        return rec if rec and not rec.get("deleted") else None

    def requests(self, brand=None, state=None, contact=None):
        out = [r for r in self.data["requests"].values() if not r.get("deleted")
               and (not brand or r.get("brand") == brand) and (not state or (r.get("state") or {}).get("v") == state)
               and (not contact or r.get("contact") == contact)]
        return sorted(out, key=lambda r: -int(r.get("created") or 0))

    def add_request(self, cid, wish, params=None, reason="", state="open", note="", brand=None):
        """brand: nur die Drehscheibe (Smart, persönliche Homepage) legt eine Anfrage für eine andere Marke an;
        die Marke übernimmt sie beim Abgleich und führt die Schritte BRAND_ONLY selbst."""
        if not self.contact(cid):
            raise KeyError(cid)
        brand = brand or self.brand
        if not NAME.match(str(brand)):
            raise ContactError("brand", "brand")
        if not NAME.match(str(wish or "")):
            raise ContactError("wish", "wish")
        if state not in ("open", "rejected"):
            raise ContactError("state", "state")
        reason, params = clean_reason(reason), clean_params(params)
        t = self.tick()
        return self._store("requests", {
            "id": new_id(), "contact": cid, "brand": brand, "wish": wish,
            "params": params,
            "reason": reason, "created": t, "updated": t, "updated_by": self.brand,
            "state": {"v": state, "at": t, "by": self.brand, "who": "", "note": clean_text(note, NOTE_LEN),
                      "expires_days": None, "grant": None, "error": ""},
            "deleted": None})

    def open_request(self, cid, brand=None):
        return next(iter(self.requests(brand=brand or self.brand, contact=cid, state="open")), None)

    def _set_request_state(self, rid, v, **extra):
        with self.lock:
            rec = self._live("requests", rid)
            cur = rec["state"]["v"]
            if v not in REQUEST_NEXT.get(cur, ()) or (v in BRAND_ONLY and rec["brand"] != self.brand):
                raise ContactError("state", "requestStep", 409)
            rec["state"] = {**rec["state"], **extra, "v": v, "at": self.tick(), "by": self.brand}
            return self._store("requests", rec)

    def decide(self, rid, ok, who="", note="", expires_days=None):
        """Freigeben oder ablehnen. Bei der Freigabe wird ein Kontakt open zuerst active (kleinere seq). Gibt es schon
        einen aktiven mit derselben E-Mail, geht die Anfrage an diesen, und der andere bleibt open."""
        note = clean_limited(note, NOTE_LEN, "note")
        with self.lock:
            r = self.request(rid)
            if not r:
                raise KeyError(rid)
            if r["state"]["v"] != "open":
                raise ContactError("state", "requestDone", 409)
            if ok:
                if self.blocked(r["contact"], r["brand"]):
                    raise ContactError("state", "contactBlocked", 409)
                c = self.contact(r["contact"])
                if c["state"]["v"] != "active":
                    twins = [x["id"] for x in self.contacts("active") if x.get("email") == c.get("email")]
                    if any(self.blocked(x, r["brand"]) for x in twins):
                        raise ContactError("state", "contactBlocked", 409)
                    if twins:
                        self._store("requests", {**public(r), "contact": twins[0], "updated": self._after(r),
                                                 "updated_by": self.brand})
                    else:
                        self.set_state(c["id"], "active", who)
            return self._set_request_state(rid, "released" if ok else "rejected", who=clean_who(who),
                                           note=note,
                                           expires_days=int(expires_days) if expires_days else None)

    def finish(self, rid, grant):
        return self._set_request_state(rid, "done", grant=str(grant), error="")

    def fail(self, rid, text):
        return self._set_request_state(rid, "error", error=clean_text(text, TEXT_LEN) or "error")

    def process(self, make_grant):
        """Freigaben dieser App genau einmal verarbeiten, in der Reihenfolge von seq.
        make_grant(request, contact) → id der Einladung; ValueError → error. Kontakt noch open: warten."""
        done = 0
        todo = sorted(self.requests(brand=self.brand, state="released"), key=lambda r: r["seq"])
        for r in todo:
            c = self.contact(r["contact"])
            if c and c["state"]["v"] == "open":
                continue
            try:
                if not c:
                    raise ValueError("contact missing")
                if self.blocked(c["id"]):
                    raise ValueError("disabled")
                grant = make_grant(r, c)
            except ValueError as e:
                self.fail(r["id"], str(e))
            else:
                self.finish(r["id"], grant)
            done += 1
        return done

    # ---------- Fristen ----------
    def _locked(self, c):
        """Irgendwo gesperrt: global, für irgendeine App oder nur hier (unklar = gesperrt)."""
        marks = c.get("disabled_brands")
        return any(self.blocked(c["id"], b) for b in {self.brand, *(marks if isinstance(marks, dict) else ())})

    def expire(self, now=None):
        """Job «aufräumen»: open/rejected-Anfragen und open-Kontakte ohne Anfrage und Sperre nach 30 Tagen zum Grabstein,
        Grabsteine nach 12 Monaten weg (nicht solange noch zu melden). Zurück: {expired, purged}."""
        now = now or self.clock()
        limit, tomb_limit = now - OPEN_DAYS * DAY_MS, now - TOMB_DAYS * DAY_MS
        expired = purged = 0
        with self.lock:
            for r in list(self.data["requests"].values()):
                if not r.get("deleted") and r["state"]["v"] in ("open", "rejected") and newest(r) < limit:
                    self._tomb("requests", r["id"])
                    expired += 1
            for c in list(self.data["contacts"].values()):
                mark = self.local.get(c["id"])
                last = max(newest(c), int(mark.get("at") or 0) if valid_mark(mark) else 0)
                if (not c.get("deleted") and c["state"]["v"] == "open" and last < limit
                        and not self.requests(contact=c["id"]) and not self._locked(c)):
                    self._tomb("contacts", c["id"])
                    self.local.pop(c["id"], None)
                    expired += 1
            for kind in KINDS:
                gone = [rid for rid, rec in self.data[kind].items() if rec.get("deleted")
                        and int(rec["deleted"]) < tomb_limit and rid not in self.sync["pending"][kind]]
                for rid in gone:
                    del self.data[kind][rid]
                self.sync["refused"][kind] = [x for x in self.sync["refused"][kind] if x in self.data[kind]]
                if gone:
                    purged += len(gone)
                    self._write(kind, self.data[kind])
            self._write("local", self.local)
        return {"expired": expired, "purged": purged}

    # ---------- Abgleich ----------
    def changes(self, kind, since=0):
        """GET …?since=<seq>: Datensätze mit grösserer seq, aufsteigend, ohne seq; dazu die höchste seq."""
        items = sorted((r for r in self.data[kind].values() if r["seq"] > int(since or 0)), key=lambda r: r["seq"])
        return {"items": [self.outgoing(kind, r) for r in items], "seq": self.sync["seq"][kind]}

    def outgoing(self, kind, rec):
        """Datensatz, wie er übertragen wird: ohne seq, Stammdaten nur nach Weissliste."""
        rec = public(rec)
        if kind == "contacts" and not rec.get("deleted"):
            rec = {k: v for k, v in rec.items() if k not in FIELDS or k in self.fields}
        return rec

    def _incoming(self, kind, rec):
        """Nur bekannte Felder, Weissliste angewendet, kaputte Sperren als None (beim Zusammenführen fail closed)."""
        if rec.get("deleted"):
            return {k: rec[k] for k in ("id", "deleted", "updated", "updated_by")}
        keys = ("id", "updated", "updated_by", "state", "deleted") + self._core_keys(kind)
        out = {k: rec[k] for k in keys if k in rec}
        if kind == "contacts":
            out["disabled"] = rec["disabled"] if valid_mark(rec.get("disabled")) else None
            marks = rec.get("disabled_brands") if isinstance(rec.get("disabled_brands"), dict) else {}
            out["disabled_brands"] = {b: (m if valid_mark(m) else None) for b, m in marks.items() if NAME.match(str(b))}
            if valid_page(rec.get("page")):
                out["page"] = {k: rec["page"][k] for k in ("id", "origin", "updated", "by")}
        return out

    def _valid(self, kind, rec):
        if not isinstance(rec, dict) or not ID.match(str(rec.get("id") or "")):
            return False
        if not isinstance(rec.get("updated"), int) or not NAME.match(str(rec.get("updated_by") or "")):
            return False
        if rec.get("deleted"):
            return isinstance(rec["deleted"], int)
        if not _valid_state(kind, rec.get("state")):
            return False
        if kind == "contacts":
            return all(isinstance(rec.get(k), str) for k in REQUIRED)
        return bool(ID.match(str(rec.get("contact") or "")) and NAME.match(str(rec.get("brand") or "")))

    def _core(self, kind, rec):
        return {k: rec.get(k) for k in ("updated", "updated_by") + self._core_keys(kind) if k in rec}

    def _merge(self, kind, cur, inc):
        """Zurück: (zusammengeführt, Ergebnis). Ergebnis: ok, older, same, backward. cur unverändert → cur selbst."""
        if cur is not None and canonical(self.outgoing(kind, cur)) == canonical(inc):
            return cur, "same"
        if cur is None or (cur.get("deleted") and not inc.get("deleted") and newest(inc) > cur["updated"]):
            return self._closed(kind, inc), "ok"
        if inc.get("deleted"):
            if cur.get("deleted"):
                return (inc, "ok") if wins(inc, public(cur)) else (cur, "older")
            return (inc, "ok") if inc["updated"] >= newest(cur) else (cur, "older")
        if cur.get("deleted"):
            return cur, "older"
        out, backward = public(cur), False
        if wins(self._core(kind, inc), self._core(kind, out)):
            for k in ("updated", "updated_by") + self._core_keys(kind):
                if k in inc:
                    out[k] = inc[k]
                else:
                    out.pop(k, None)
        si, sc = inc["state"], out["state"]
        if wins(si, sc, "at", "by"):
            # Die Marke darf eine offene Anfrage selbst freigeben und gleich erfüllen: open → done|error direkt (1.0.8)
            self_done = sc["v"] == "open" and si["v"] in BRAND_ONLY and si["by"] == out["brand"]
            if kind == "requests" and si["v"] != sc["v"] and not self_done and (si["v"] not in REQUEST_NEXT.get(sc["v"], ())
                                                                                or (si["v"] in BRAND_ONLY and si["by"] != out["brand"])):
                backward = True
            else:
                out["state"] = si
        if kind == "contacts":
            if inc["disabled"] is not None and wins(inc["disabled"], out.get("disabled"), "at", "by"):
                out["disabled"] = inc["disabled"]
            marks = dict(out.get("disabled_brands") or {})
            for b, m in inc["disabled_brands"].items():
                if m is None:
                    marks.setdefault(b, dict(CLOSED))
                elif wins(m, marks.get(b), "at", "by"):
                    marks[b] = m
            out["disabled_brands"] = marks
            if inc.get("page") is not None and wins(inc["page"], out.get("page"), "updated", "by"):
                out["page"] = inc["page"]
        if canonical(out) == canonical(public(cur)):
            return cur, "backward" if backward else "older"
        return out, "backward" if backward else "ok"

    def _closed(self, kind, rec):
        """Neuer Datensatz: kaputte Sperren werden zu gesperrt."""
        if kind == "contacts" and not rec.get("deleted"):
            rec = {**rec, "disabled": rec["disabled"] if rec.get("disabled") is not None else dict(CLOSED),
                   "disabled_brands": {b: m if m is not None else dict(CLOSED)
                                       for b, m in (rec.get("disabled_brands") or {}).items()}}
        return rec

    def _forbidden(self, kind, cur, merged, caller):
        """Grund, falls merged gegenüber cur etwas ändert, das caller nicht setzen darf, sonst None."""
        cur = public(cur) if cur else {}
        if merged.get("deleted"):
            return "tomb" if merged.get("updated_by") != caller else None
        if kind == "requests" and not cur.get("brand") and merged.get("brand") != caller:
            return "brand"  # neue Anfrage nur von der eigenen Marke
        if self._core(kind, merged) != self._core(kind, cur if not cur.get("deleted") else {}) \
                and merged.get("updated_by") != caller:
            return "core"
        if merged.get("state") != cur.get("state") and merged["state"].get("by") != caller:
            return "state"
        if kind == "requests" and merged["state"] != cur.get("state") and merged["state"]["v"] in BRAND_ONLY \
                and caller != merged["brand"]:
            return "brandOnly"
        if kind == "contacts":
            if merged.get("disabled") != cur.get("disabled") and (merged.get("disabled") or {}).get("by") != caller:
                return "disabled"
            if merged.get("page") != cur.get("page") and (merged.get("page") or {}).get("by") != caller:
                return "page"
            old = cur.get("disabled_brands") or {}
            for b, m in (merged.get("disabled_brands") or {}).items():
                if m != old.get(b) and (b != caller or m.get("by") != caller):
                    return "disabledBrands"
        return None

    def _log_forbidden(self, caller, kind, rid, reason):
        """Sicherheitsrelevant: eine Zeile ohne Inhalt und Personendaten, höchstens einmal pro caller und Minute."""
        now = self.clock()
        name = caller if NAME.match(str(caller)) else "?"
        if now - self._forbid_logged.get(name, -60000) < 60000:
            return
        self._forbid_logged[name] = now
        self.log(f"contacts: 403 {name} {kind} {rid} {reason}")

    def receive(self, kind, rec, caller=None):
        """Ankommender Datensatz. caller: Marke aus dem Schlüssel (nur auf der Drehscheibe), None = von der Drehscheibe.
        Zurück: ok, older, same, backward, forbidden, stale oder invalid."""
        if kind not in KINDS or not self._valid(kind, rec):
            return "invalid"
        if newest(rec) < self.clock() - TOMB_DAYS * DAY_MS:
            return "stale"
        inc = self._incoming(kind, rec)
        deleted = False
        with self.lock:
            cur = self.data[kind].get(inc["id"])
            merged, result = self._merge(kind, cur, inc)
            if merged is cur:
                return result
            reason = self._forbidden(kind, cur, merged, caller) if caller is not None else None
            if reason:
                self._log_forbidden(caller, kind, inc["id"], reason)
                return "forbidden"
            # Bleibt etwas Eigenes übrig, das der Absender nicht hat, geht es wieder hinaus.
            report = canonical(self.outgoing(kind, merged)) != canonical(inc)
            self._store(kind, merged, report)
            if kind == "contacts" and merged.get("deleted") and cur and not cur.get("deleted"):
                deleted = True
                if self.local.pop(inc["id"], None) is not None:
                    self._write("local", self.local)
        if deleted:
            for fn in self.on_delete:
                fn(inc["id"])
        return result

    def replace(self, kind, items):
        """Voller Abgleich (since=0): Kopie ersetzen, eigene noch nicht gemeldete Fassungen danach wieder einführen.
        Abgelehnte (refused), die die Drehscheibe nicht hat, bleiben hier und werden nicht gemeldet."""
        with self.lock:
            refused = set(self.sync["refused"][kind])
            own = dict.fromkeys(self.sync["pending"][kind] + self.sync["refused"][kind])
            mine = [public(self.data[kind][rid]) for rid in own if rid in self.data[kind]]
            self.data[kind] = {}
            self.sync["pending"][kind], self.sync["refused"][kind] = [], []
            for rec in items or []:
                if self._valid(kind, rec):
                    inc = self._incoming(kind, rec)
                    merged, _ = self._merge(kind, self.data[kind].get(inc["id"]), inc)
                    self.sync["seq"][kind] += 1
                    self.data[kind][inc["id"]] = {**public(merged), "seq": self.sync["seq"][kind]}
            for rec in mine:
                cur = self.data[kind].get(rec["id"])
                merged = self._merge(kind, cur, self._incoming(kind, rec))[0] if cur else rec
                if merged is not cur:
                    self.sync["seq"][kind] += 1
                    self.data[kind][rec["id"]] = {**public(merged), "seq": self.sync["seq"][kind]}
                    self.sync["refused" if rec["id"] in refused and not cur else "pending"][kind].append(rec["id"])
            self._write(kind, self.data[kind])
            self._write("sync", self.sync)

    def unreported(self):
        return {k: len(self.sync["pending"][k]) for k in KINDS}

    def export(self, cid):
        """«Meine Daten»: alles über die Person, ohne seq."""
        c = self.contact(cid)
        if not c:
            return None
        return {"contact": public(c), "requests": [public(r) for r in self.requests(contact=cid)],
                "local": self.local.get(cid)}


class Sync:
    """Abgleich mit der Drehscheibe. Ohne URL oder Schlüssel aus.
    key ist der wirksame Schlüssel: CONTACTS_KEY, sonst SMART_HUB_API_KEY; die Marke prüft damit auch den Hinweis.
    Drehscheibe: PUT /api/internal/<kind>/<id>, GET /api/internal/<kind>?since=<seq>, Bearer key, X-Contacts-Brand: Marke.
    400 brand (Marke unbekannt) und 403 syncOff (Marke ausgeschaltet) sind Fehler: nichts wird verworfen.
    PUT-Antworten: 200 {result}, 409 {"error":"stale"} → voller Abgleich beim nächsten Durchgang (nie in einer Schleife
    wiederholt), direkt danach nochmals stale → nicht mehr gemeldet; 409 backward und 403 forbidden → verworfen.
    Ändert sich ein Datensatz, während er unterwegs ist, bleibt er gemerkt und geht beim nächsten Durchgang hinaus."""

    def __init__(self, book, url=None, key=None, timeout=10, opener=None):
        self.book = book
        self.url = (url if url is not None else os.environ.get("SMART_HUB_URL", "")).strip().rstrip("/")
        self.key = (key if key is not None else os.environ.get("CONTACTS_KEY", "").strip()
                    or os.environ.get("SMART_HUB_API_KEY", "")).strip()
        self.timeout = timeout
        self.opener = opener or urllib.request.urlopen
        self.last = None

    @property
    def enabled(self):
        return bool(self.url and self.key)

    def _call(self, method, path, body=None):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method,
                                     headers={"Authorization": f"Bearer {self.key}", "X-Contacts-Brand": self.book.brand,
                                              "Content-Type": "application/json"})
        try:
            with self.opener(req, timeout=self.timeout) as r:
                raw = r.read()
                return r.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {}

    @staticmethod
    def _reason(status, data):
        """«HTTP 403 syncOff»: Status und, falls vorhanden, der Fehlercode der Drehscheibe."""
        code = data.get("error") if isinstance(data, dict) else None
        return f"HTTP {status} {code}" if isinstance(code, str) and re.fullmatch(r"[A-Za-z]{1,30}", code) else f"HTTP {status}"

    def pull(self, kind, full=False):
        since = 0 if full else self.book.sync["since"][kind]
        status, data = self._call("GET", f"/api/internal/{kind}?since={since}")
        if status != 200 or not isinstance(data, dict):
            raise OSError(f"{kind}: {self._reason(status, data)}")
        items = data.get("items") or []
        if full:
            self.book.replace(kind, items)
        else:
            for rec in items:
                self.book.receive(kind, rec)
        self.book.sync["since"][kind] = int(data.get("seq") or since)
        self.book.save_sync()
        return len(items)

    def push(self, kind, full=False):
        """Eigene Änderungen melden. full: der volle Abgleich ist eben gelaufen, stale ist dann endgültig."""
        book, sent, refused = self.book, 0, 0
        for rid in list(book.sync["pending"][kind]):
            with book.lock:
                rec = book.data[kind].get(rid)
                if rec is None:
                    self._reported(kind, rid)
                    continue
                body = book.outgoing(kind, rec)
            status, data = self._call("PUT", f"/api/internal/{kind}/{rid}", body)
            code = data.get("error") if isinstance(data, dict) else None
            if status == 409 and code == "stale":
                if not full:
                    book.sync["full"] = True
                elif self._reported(kind, rid, rec["seq"], refused=True):
                    refused += 1
            elif 200 <= status < 300 or status == 409 or (status == 403 and code != "syncOff"):
                self._reported(kind, rid, rec["seq"])
                sent += 1
            else:
                raise OSError(f"{kind}/{rid}: {self._reason(status, data)}")
        if refused:
            book.log(f"contacts: {refused} {kind} auch nach vollem Abgleich stale, nicht mehr gemeldet")
        book.save_sync()
        return sent

    def _reported(self, kind, rid, seq=None, refused=False):
        """Aus pending nehmen, ausser der Datensatz hat seit dem Senden (seq) geändert. Zurück: weggenommen?"""
        book = self.book
        with book.lock:
            cur, pending = book.data[kind].get(rid), book.sync["pending"][kind]
            if rid not in pending or (cur is not None and cur["seq"] != seq):
                return False
            pending.remove(rid)
            if refused and cur is not None:
                book.sync["refused"][kind].append(rid)
            return True

    def run(self):
        """Ein Durchgang: zuerst abholen (Kontakte, dann Anfragen), dann melden. Fehler: beim nächsten Mal weiter."""
        if not self.enabled:
            return {"enabled": False}
        out = {"enabled": True, "pulled": 0, "pushed": 0}
        try:
            full = self.book.sync["full"] or not self.book.sync["synced"]
            for kind in KINDS:
                out["pulled"] += self.pull(kind, full)
            if self.book.sync["full"]:
                self.book.log("contacts: voller Abgleich nach stale fertig")
            self.book.sync["full"], self.book.sync["synced"] = False, True
            for kind in KINDS:
                out["pushed"] += self.push(kind, full)
            self.last = {"at": now_ms(), "ok": True, "error": ""}
        except (OSError, ValueError) as e:
            self.last = {"at": now_ms(), "ok": False, "error": str(e)[:200]}
            out["error"] = self.last["error"]
        return out


# ---------- Handler für die Marke ----------
def _q(query, name, default=""):
    v = (query or {}).get(name, default)
    return v[0] if isinstance(v, list) and v else v


def caller_for(header, keys):
    """Marke zum Bearer-Schlüssel. keys: {marke: schlüssel}; auf der Marke {"hub": sync.key}. Sonst None."""
    given = str(header or "")
    given = given[7:].strip() if given.startswith("Bearer ") else ""
    found = None
    for name, key in (keys or {}).items():
        if key and hmac.compare_digest(given.encode("utf-8"), str(key).encode("utf-8")) and given:
            found = name
    return found


def handle_internal(book, method, path, query=None, body=None, caller=None, on_hint=None, hub=False):
    """Interner Port. path relativ zu /api/internal/. caller: Marke aus caller_for(), None = 401.
    hub=False (Marke): nur POST contacts/hint. hub=True (Drehscheibe): dazu PUT und GET für alle Marken.
    Zurück: (status, json) oder None, wenn der Pfad nicht zum Baustein gehört."""
    parts = [p for p in path.strip("/").split("/") if p]
    if not parts or parts[0] not in KINDS:
        return None
    if not caller:
        return 401, {"error": "unauthorized"}
    kind = parts[0]
    if parts == ["contacts", "hint"]:
        if method != "POST":
            return 405, {"error": "method"}
        if on_hint:
            on_hint()
        return 202, {"ok": True}
    if not hub:
        return 404, {"error": "notFound"}
    if not NAME.match(caller):
        return 401, {"error": "unauthorized"}
    if len(parts) == 1 and method == "GET":
        try:
            since = int(_q(query, "since", "0") or 0)
        except ValueError:
            return 400, {"error": "since"}
        return 200, book.changes(kind, since)
    if len(parts) == 2 and method == "PUT":
        if not isinstance(body, dict) or body.get("id") != parts[1] or not ID.match(parts[1]):
            return 400, {"error": "invalid"}
        result = book.receive(kind, body, caller)
        if result in ("stale", "backward"):
            return 409, {"error": result}
        if result == "forbidden":
            return 403, {"error": result}
        if result == "invalid":
            return 400, {"error": "invalid"}
        return 200, {"ok": True, "result": result}
    return 405, {"error": "method"}


def handle_admin(book, method, path, query=None, body=None, who="", sync=None):
    """Verwaltung hinter dem Login der Marke. path relativ zu /api/contacts. Zurück: (status, json).
    Reihenfolge: requests… vor <id>; <id> nur als uuid4, sonst 404. who: Rolle oder Benutzername (clean_who)."""
    parts = [p for p in path.strip("/").split("/") if p]
    body = body if isinstance(body, dict) else {}
    try:
        if not parts:
            if method == "GET":
                items = [{**public(c), "blocked": book.blocked(c["id"]), "local": book.local.get(c["id"])}
                         for c in book.contacts(_q(query, "state") or None)]
                info = {"enabled": bool(sync and sync.enabled), "last": sync.last if sync else None,
                        "pending": book.unreported()}
                return 200, {"items": items, "sync": info, "fields": list(book.fields)}
            if method == "POST":
                return 201, public(book.add_contact(body, body.get("state") or "active", who))
        elif parts[0] == "requests":
            if len(parts) == 1 and method == "GET":
                items = []
                for r in book.requests(state=_q(query, "state") or None):
                    c = book.contact(r["contact"]) or {}
                    items.append({**public(r), "name": f"{c.get('first', '')} {c.get('last', '')}".strip(),
                                  "blocked": book.blocked(r["contact"], r["brand"])})
                return 200, {"items": items}
            if len(parts) == 3 and parts[2] == "decide" and method == "POST":
                if not ID.match(parts[1]):
                    return 404, {"error": "notFound"}
                return 200, public(book.decide(parts[1], bool(body.get("ok")), who, body.get("note", ""),
                                               body.get("expires_days")))
        elif not ID.match(parts[0]):
            return 404, {"error": "notFound"}
        elif len(parts) == 1:
            if method == "GET":
                c = book.contact(parts[0])
                return (200, public(c)) if c else (404, {"error": "notFound"})
            if method == "PUT":
                return 200, public(book.edit_contact(parts[0], body))
            if method == "DELETE":
                book.delete_contact(parts[0])
                return 200, {"ok": True}
        elif len(parts) == 2:
            if parts[1] == "state" and method == "POST":
                return 200, public(book.set_state(parts[0], body.get("state"), who))
            if parts[1] == "disable" and method == "POST":
                return 200, public(book.disable(parts[0], bool(body.get("on")), body.get("scope") or "global",
                                                who, body.get("note", "")))
            if parts[1] == "export" and method == "GET":
                data = book.export(parts[0])
                return (200, data) if data else (404, {"error": "notFound"})
        return 405, {"error": "method"}
    except ContactError as e:
        return e.status, e.json()
    except KeyError:
        return 404, {"error": "notFound"}
