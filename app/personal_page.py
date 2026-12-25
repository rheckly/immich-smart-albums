"""personal_page.py 1.2.0 (api 1) – Persönliche Homepage eines Kontakts (Entscheid 238), Partner von hp-personal-page.js/.css.

Gemeinsamer Baustein (Entscheid 191). Quelle: immich-tools-template/bausteine/src/, Änderungen nur über «Marken Entwicklungen».
Herausgelöst aus Fold-Image (personen.py Link/Schlüssel, server.py _person/_person_api/_person_page); Auftrag Roger
23.12.2026 («setze 2b-5 um», Konzept Kontakte und Personen Kap. 8 und 12, Schritt 4).

Nur Standardbibliothek. Der Baustein kennt keine Datenbank und keinen Server: Die Marke sucht den Kontakt zur link-id,
prüft mit key_ok() und schickt Seite und Antworten mit ihrem eigenen _send. Was die Marke tut:

    lid, sub = personal_page.split(rest)                 # <Präfix>/p/<link-id>/<sub…>
    p = app.contacts.by_page_link(lid)                   # eigene Suche, None → hint.notice(…, "ungueltig")
    if sub == ["api", "auth"]:                           # POST {key}: Schlüssel aus dem Fragment, nie als Query
        if not personal_page.key_ok(p["link"], body.get("key"), p.get("legacy_links")): 401
        headers = personal_page.auth_cookie(key, own, secure)
    elif sub[:1] == ["api"] and not personal_page.key_ok(p["link"], cookie("fp"), p.get("legacy_links")): 401
    page = personal_page.page(template, info={"base": own, "lang": …, "root": root}, values={"{{VERSION}}": …})
    self._send(200, page.encode(), "text/html; charset=utf-8", personal_page.headers())

Adresse /p/<link-id>/#<schlüssel> (Kap. 8.3): Der Teil nach # kommt nie zum Server und nie in ein Protokoll; der Browser
schickt ihn einmal per POST an …/api/auth, danach gilt das Cookie (HttpOnly, SameSite=Lax, Pfad = eigene Seite).
Gespeichert wird nur der Hash (link_hash); den Klartext hält die Marke, solange Roger den Link sehen muss (F2 Fold-Image).

«Link erneuern» (Kap. 8.3, festgelegt von «Marken Entwicklungen» 23.12.2026): eigene interne Route
POST /api/internal/contact-page/<contact-id>/revoke mit dem gemeinsamen Schlüssel (Entscheid 48), Body {"before": <Unix-Zeit>}.
Die Marke macht alle Links des Kontakts ungültig, die vor «before» erstellt sind (revoke()), und antwortet 200 {"revoked": n};
das ist die Bestätigung. Smart-Album wiederholt bei jedem Abgleich, bis 200 kommt (Freigabe nach 24 h, Entscheid 237).
Idempotent: ein zweiter Aufruf gibt 200 {"revoked": 0}. Kein Link, kein Schlüssel in Body, Antwort oder Protokoll.

Persönliche Homepage (1.1.0, Konzept persönliche Homepage, festgelegt von «Marken Entwicklungen» 24.12.2026):
- Kästen nach Art (KINDS): Die Marken melden in GET /api/internal/grants?contact=<id> das Feld kind mit einem dieser
  Werte; unbekannte Werte kommen in «Weiteres». state "open" (Einladung, noch nicht gemacht) oder "made".
- Gast-Links mit Schlüssel stehen nie in grants. Die Kachel zeigt auf die eigene Route /p/<link-id>/go/<marke>/<grant-id>
  (go_path, parse_go); der Server der Homepage holt den Link erst beim Klick bei der Marke über
  GET /api/internal/grants/<grant-id>/link?contact=<contact-id> → {"url": "…#schlüssel"} (GRANT_LINK_PATH, link_answer)
  und leitet mit 302 weiter. Nicht protokollieren, nicht zwischenspeichern.
- Vorschaubilder ebenso: thumb in grants ist ein Pfad am Admin-Port der Marke; die Seite bekommt
  /p/<link-id>/thumb/<marke>/<grant-id> (go_path/parse_go mit what="thumb"), der Server holt das Bild mit dem
  gemeinsamen Schlüssel und gibt es mit Cache-Control private weiter.
- invites() baut aus den grants aller Marken die Liste für die Seite, ohne open-Pfad und ohne fremde Felder.
- greet() nimmt aus dem Kiosk-Register (Entscheid 206, family.Kiosks) die öffentlichen Kiosks für den Gruss.
- page_ref() ist das Feld page im Kontakt-Abgleich (contacts.py 1.0.7): {id, origin}, nie der Schlüssel.

Rechte Spalte (1.2.0, Konzept persönliche Homepage Kap. 2, Roger 25.12.2026, Entscheid 272):
- side() baut die Zeilen in fester Reihenfolge ROWS: Puzzle- und Collage-Gruss (erster öffentlicher Kiosk pro Typ),
  Fold-Image anfragen (nur wenn die Marke Anfragen annimmt), Einen Event beantragen (nur mit Adresse des Formulars
  /antrag von Event Tesserae, ohne Abfrage dort, 48), Booklet und Duplicates «In Entwicklung» (DEV).
  Die Marke legt das Ergebnis als view.side in die Antwort von …/api/.
- request_ok(): Anfragen an eine Marke in DEV beantwortet die Marke mit 409, auch wenn sie technisch Anfragen annimmt.
- Pro Marke ist eine Anfrage offen (open: [{brand, name}]); die Zeile zeigt dann «✓ angefragt: …» ohne Knopf.
"""
import hashlib
import hmac
import json
import re
import secrets
import time

VERSION = "1.2.0"
API = 1
LINK_ID = re.compile(r"^[0-9a-f]{16}$")
LINK_KEY = re.compile(r"^[A-Za-z0-9_-]{43}$")
COOKIE = "fp"
COOKIE_DAYS = 365
REVOKE_PATH = "/api/internal/contact-page/{cid}/revoke"
GRANT_LINK_PATH = "/api/internal/grants/{gid}/link"
# Reihenfolge der Kästen; "album" sind die Foto-Alben der Homepage selbst, "other" = «Weiteres»
KINDS = ("album", "booklet", "riddle", "puzzle", "collage", "mosaic", "film", "timelapse", "other")
NAME = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
GRANT_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
URL = re.compile(r"^https?://[^\s\"'<>]+$")
INVITE_FIELDS = ("title", "thumb", "created", "expires")
# Rechte Spalte, feste Reihenfolge (272); kind: greet = Kiosk, request = «Anfragen», event = Antrag, dev = «In Entwicklung»
ROWS = (("puzzle", "greet"), ("collage", "greet"), ("fold-image", "request"), ("event", "event"),
        ("booklet", "dev"), ("duplicates", "dev"))
DEV = ("booklet", "duplicates")  # freigeschaltet wird eine Marke auf Rogers Wort


def link_hash(key):
    return hashlib.sha256(str(key).encode()).hexdigest()


def new_link(now=None):
    """Neuer fester Link: id (16 hex), key (43 Zeichen, nur für die Anzeige hinter Login), key_hash, created."""
    key = secrets.token_urlsafe(32)
    return {"id": secrets.token_hex(8), "key": key, "key_hash": link_hash(key), "created": int(now or time.time())}


def link_id_ok(lid):
    return bool(LINK_ID.match(lid or ""))


def key_ok(link, key, legacy=None):
    """Schlüssel passt zum Link oder zu einem übernommenen Link einer anderen Marke (legacy, Liste von Links mit
    key_hash, gültig bis «Link erneuern», Kap. 8.3). Vergleich in konstanter Zeit, kaputte Schlüssel gelten nie."""
    if not LINK_KEY.match(key or ""):
        return False
    h = link_hash(key)
    links = [link or {}] + [x for x in (legacy or []) if not x.get("revoked")]
    ok = False
    for x in links:
        ok |= hmac.compare_digest(h, x.get("key_hash") or "")
    return ok


def revoke(link, legacy, before, renew=False):
    """«Link erneuern» bei der Marke: alle Links mit created < before ungültig → (link, legacy, n, gone_ids).
    Der aktuelle Link fällt weg (None), wenn er älter ist; mit renew=True kommt sofort ein neuer (Marken, die immer
    einen Link voraussetzen, z. B. Fold-Image). Die Antwort an Smart bleibt {"revoked": n}, ohne den neuen Link. gone_ids hängt die Marke an ihre Liste alter IDs
    (Fold-Image old_links), damit der alte Link die Hinweisseite «erneuert» zeigt statt «unbekannt»."""
    n, out, gone = 0, [], []
    for x in legacy or []:
        if not x.get("revoked") and int(x.get("created") or 0) < before:
            x = {**x, "revoked": int(time.time())}
            x.pop("key", None)
            n += 1
            gone.append(x.get("id"))
        out.append(x)
    if link and int(link.get("created") or 0) < before:
        n += 1
        gone.append(link.get("id"))
        link = new_link() if renew else None
    return link, out, n, [g for g in gone if g]


def link_ids(link, legacy=None):
    """IDs, unter denen die Marke den Kontakt zu einer link-id suchen muss: aktueller Link und nicht widerrufene
    übernommene Links (sonst kommt key_ok für übernommene Links nie zum Zug)."""
    ids = [link["id"]] if link and link.get("id") else []
    return ids + [x["id"] for x in legacy or [] if x.get("id") and not x.get("revoked")]


def renewed(lid, old_ids):
    """True, wenn lid ein früherer, erneuerter Link ist (Hinweis «erneuert» statt «unbekannt»)."""
    return link_id_ok(lid) and lid in (old_ids or [])


def parse_revoke(body):
    """Body der Widerrufs-Route prüfen → before (int). ValueError bei fehlender oder unsinniger Zeit."""
    try:
        before = int((body or {}).get("before"))
    except (TypeError, ValueError):
        raise ValueError("before") from None
    if before <= 0 or before > time.time() + 300:
        raise ValueError("before")
    return before


def split(rest):
    """Pfadteile nach /p/ → (link_id | None, sub). sub ist [] für die Seite selbst, sonst z. B. ["api", "auth"].
    Ungültige link-id gibt None (die Marke zeigt hint «ungueltig», ohne Suche)."""
    if not rest or not rest[0] or not link_id_ok(rest[0]):
        return None, []
    sub = [x for x in rest[1:]]
    if sub == [""]:
        sub = []
    return rest[0], sub


def own_path(prefix, lid):
    return f"{prefix.rstrip('/')}/p/{lid}/"


def auth_cookie(key, path, secure, name=COOKIE):
    """Set-Cookie nach erfolgreichem auth. Lax, damit der Link aus WhatsApp oder Mail die Seite öffnet."""
    flag = "; Secure" if secure else ""
    return {"Set-Cookie": f"{name}={key}; Path={path}; Max-Age={COOKIE_DAYS * 86400}; HttpOnly; SameSite=Lax{flag}"}


def clear_cookie(path, secure, name=COOKIE):
    flag = "; Secure" if secure else ""
    return {"Set-Cookie": f"{name}=; Path={path}; Max-Age=0; HttpOnly; SameSite=Lax{flag}"}


def page(template_html, info, values=None, head_extra=""):
    """Seite der Marke: Platzhalter ersetzen, window.PERSON (base, lang, root, …) für hp-personal-page.js einsetzen.
    info darf nie den Schlüssel enthalten."""
    if any(k in info for k in ("key", "key_hash")):
        raise ValueError("info")
    for k, v in (values or {}).items():
        template_html = template_html.replace(k, v)
    tag = "<script>window.PERSON=" + json.dumps(info, ensure_ascii=False).replace("<", "\\u003c") + ";</script>\n"
    return template_html.replace("<head>", "<head>\n" + tag + head_extra, 1)


def headers(frame="DENY", extra=None):
    """Kopfzeilen der Persönlichen Seite und ihrer API: nie zwischenspeichern, kein Referrer, nicht einbetten."""
    out = {"X-Frame-Options": frame, "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
           "X-Robots-Tag": "noindex, nofollow"}
    out.update(extra or {})
    return out


def data_view(person, drop=("link", "old_links", "legacy_links", "note", "bday_notified", "unsub")):
    """«Meine Daten»: alles ausser Link, Schlüssel und interner Notiz (revDSG Auskunft); filtert auch verschachtelt
    (z. B. Fold-Image raetseltag.unsub)."""
    def clean(v):
        if isinstance(v, dict):
            return {k: clean(x) for k, x in v.items() if k not in drop}
        if isinstance(v, list):
            return [clean(x) for x in v]
        return v
    return clean(person or {})


def kind(value):
    """Art aus grants → einer der KINDS (ohne "album"), sonst "other"."""
    return value if value in KINDS and value != "album" else "other"


def page_ref(link, origin):
    """Feld page für den Kontakt-Abgleich: wo die Homepage liegt, nie der Schlüssel."""
    return {"id": (link or {}).get("id") or "", "origin": str(origin or "").rstrip("/")}


def go_path(base, brand, gid, what="go"):
    """Eigene Weiterleitung für eine Kachel: <base>go/<marke>/<grant-id> (base endet auf /p/<link-id>/).
    what="thumb": Vorschaubild, das der Server mit dem gemeinsamen Schlüssel bei der Marke holt (thumb in grants)."""
    return f"{base}{what}/{brand}/{gid}"


def parse_go(sub, what="go"):
    """sub aus split() → (marke, grant-id) oder None; what="thumb" für die Vorschaubilder."""
    if len(sub) == 3 and sub[0] == what and NAME.match(sub[1] or "") and GRANT_ID.match(sub[2] or ""):
        return sub[1], sub[2]
    return None


def link_answer(body, origin=None):
    """Antwort der Marke auf GRANT_LINK_PATH prüfen → url oder None. Mit origin muss die Adresse dort liegen."""
    url = (body or {}).get("url") if isinstance(body, dict) else None
    if not isinstance(url, str) or len(url) > 2000 or not URL.match(url):
        return None
    if origin and not (url == origin.rstrip("/") or url.startswith(origin.rstrip("/") + "/")):
        return None
    return url


def invites(base, per_brand, now=None):
    """grants aller Marken → Liste für die Seite: [{brand, kind, kid, name, state, url, thumb?, expires?, created?}].
    per_brand: {marke: items aus GET /api/internal/grants}. Nur aktive, nicht abgelaufene; offene vor gemachten,
    sonst neueste zuerst. kid = Art (KINDS), url = eigene Weiterleitung, nie der Link der Marke; thumb ebenso
    (<base>thumb/<marke>/<grant-id>, der Server holt thumb aus grants am Admin-Port der Marke)."""
    now = int(now or time.time())
    out = []
    for brand, items in (per_brand or {}).items():
        if not NAME.match(brand or ""):
            continue
        for g in items if isinstance(items, list) else []:
            if not isinstance(g, dict) or not GRANT_ID.match(str(g.get("id") or "")):
                continue
            if g.get("revoked") or g.get("active") is False:
                continue
            exp = g.get("expires")
            if isinstance(exp, (int, float)) and exp and exp < now:
                continue
            state = "made" if g.get("state") == "made" else "open"
            row = {"brand": brand, "kind": str(g.get("kind") or ""), "kid": kind(g.get("kind")),
                   "name": str(g.get("title") or "")[:200], "state": state,
                   "url": go_path(base, brand, g["id"])}
            for k in ("thumb", "created", "expires"):
                v = g.get(k)
                if k == "thumb" and isinstance(v, str) and v.startswith("/") and not v.startswith("//"):
                    row[k] = go_path(base, brand, g["id"], "thumb")  # Pfad der Marke bleibt beim Server
                elif k != "thumb" and isinstance(v, (int, float)) and v:
                    row[k] = int(v)
            out.append(row)
    out.sort(key=lambda r: (r["state"] != "open", -(r.get("created") or 0)))
    return out


def greet(kiosks, names=None):
    """Kiosk-Register (family.Kiosks.read(): [{type, url}]) → [{brand, url}] für den Gruss, Reihenfolge wie im Register.
    names: optional nur diese Typen (z. B. die verbundenen Marken)."""
    out = []
    for k in kiosks or []:
        typ, url = (k or {}).get("type"), (k or {}).get("url")
        if NAME.match(typ or "") and isinstance(url, str) and URL.match(url) and (names is None or typ in names):
            out.append({"brand": typ, "url": url})
    return out


def request_ok(brand, dev=DEV):
    """Darf der Kontakt bei dieser Marke anfragen? Nein für Marken «In Entwicklung» (die Marke antwortet 409)."""
    return bool(NAME.match(brand or "")) and brand not in (dev or ())


def side(greet=None, requests=None, open_reqs=None, event_url=None, dev=DEV):
    """Zeilen der rechten Spalte in fester Reihenfolge (ROWS) → [{id, kind, brand, url?, open?}].
    greet: Ausgabe von greet() (erster Kiosk pro Typ gilt), requests: [{brand, …}] der Marken, die Anfragen annehmen,
    open_reqs: [{brand, name}] offene Anfragen des Kontakts, event_url: Adresse des Antragsformulars oder leer.
    Eine Marke in dev steht immer als «In Entwicklung» da, ohne Knopf. Adressen kommen nur für Kiosk und Antrag mit."""
    kiosk = {}
    for g in greet or []:
        kiosk.setdefault((g or {}).get("brand"), (g or {}).get("url"))
    can = {(r or {}).get("brand") for r in requests or []}
    asked = {}
    for r in open_reqs or []:
        b = (r or {}).get("brand")
        if NAME.match(b or "") and b not in asked:
            asked[b] = str((r or {}).get("name") or "")[:200]
    ev = event_url if isinstance(event_url, str) and URL.match(event_url) and len(event_url) <= 2000 else ""
    out = []
    for rid, kind_ in ROWS:
        if rid in (dev or ()):
            out.append({"id": rid, "kind": "dev", "brand": rid})
        elif kind_ == "greet" and kiosk.get(rid):
            out.append({"id": rid, "kind": "greet", "brand": rid, "url": kiosk[rid]})
        elif kind_ == "request" and rid in can:  # antwortet die Marke nicht, fehlt die Zeile (Kap. 5)
            row = {"id": rid, "kind": "request", "brand": rid}
            if rid in asked:
                row["open"] = {"name": asked[rid]}
            out.append(row)
        elif kind_ == "event" and ev:
            out.append({"id": rid, "kind": "event", "brand": "events", "url": ev})
    return out
