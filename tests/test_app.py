"""Testet app.py gegen die Immich-3.3.5-Attrappe (mock_immich.py).  Aufruf: python tests/test_app.py"""
import base64, hashlib, html, io, json, os, re, shutil, subprocess, sys, tempfile, time, urllib.parse, urllib.request, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "..", "app", "app.py")
def free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); return s.getsockname()[1]


sys.path.insert(0, HERE)
MOCK, PORT, LPORT, GPORT = free_port(), free_port(), free_port(), free_port()  # freie Ports: unter Windows teilen sich sonst Reste alter Läufe den Port
data = tempfile.mkdtemp()
os.makedirs(os.path.join(data, "family-state"))  # Anmeldesperre der Familie (Entscheid 33), gemeinsame Datei
env = dict(os.environ, CONNECT_KEY="connkey", IMMICH_URL=f"http://127.0.0.1:{MOCK}", IMMICH_API_KEY="testkey", DATA_DIR=data, PORT=str(PORT), SYNC_INTERVAL_MIN="999",
           LINK_PORT=str(LPORT), LINK_URL=f"http://127.0.0.1:{LPORT}", AUTH_SETUP_CODE="test-setup",
           GALLERY_PORT=str(GPORT), GALLERY_URL="https://public.example.test",
           SHARE_URL="https://links.example.test", PREVIEW_PIP="0",
           FAMILY_FILE=os.path.join(data, "family.json"), FAMILY_ID="smart",
           FAMILY_STATE_DIR=os.path.join(data, "family-state"), TRUSTED_PROXIES="198.51.100.30",
           FAMILY_SECRET="familie.test.0123.4567.89", FAMILY_COOKIE_DOMAIN=".example.test", FAMILY_SSO="on", SHARES_API_KEY="shares-test-key", VALID_CHECK_SEC="1",
           STATS_BRANDS="mosaik,collage,reels,timelapse,puzzle", EVENTS_ADMIN_URL="https://events.example.test",
           UMAMI_URL="https://umami.example.test/", UMAMI_WEBSITE_ID="id-adm", UMAMI_LINKS_ID="id-lnk", UMAMI_ID_GALLERY="id-gal")  # Galerie bewusst alter Name: Übergang 1.0.68
for _k in [k for k in env if k.startswith("SMTP_") or k == "MAIL_REPLY_TO"]:
    env.pop(_k)  # E-Mail im App-Lauf bewusst nicht eingerichtet (1.0.124)
procs = [subprocess.Popen([sys.executable, "-I", os.path.join(HERE, "mock_immich.py"), str(MOCK)]),
         subprocess.Popen([sys.executable, "-I", "-u", APP], env=env)]
for _ in range(120):  # warten, bis App und Mock antworten (statt fester 1,5 s: auf einem vollen Rechner zu kurz)
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{PORT}/healthz", timeout=2).close()
        urllib.request.urlopen(f"http://127.0.0.1:{MOCK}/api/debug", timeout=2).close()
        break
    except Exception:
        time.sleep(0.25)


COOKIE = ""  # Sitzung nach der Anmeldung (Verwaltung nur angemeldet)


def call(m, path, body=None, base=f"http://127.0.0.1:{PORT}"):
    req = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(), method=m,
                                 headers={"Content-Type": "application/json", "x-api-key": "testkey",
                                          "Cookie": f"sa_session={COOKIE}"})
    try:
        with urllib.request.urlopen(req) as r:
            c = r.read(); return json.loads(c) if c else None
    except urllib.error.HTTPError as e:
        raise AssertionError(f"{m} {path}: {e.code} {e.read().decode()}")


def call_err(*a):
    try:
        call(*a); return ""
    except AssertionError as e:
        return str(e)


def mock(): return call("GET", "/api/debug", base=f"http://127.0.0.1:{MOCK}")


def wait_sync(did, before=None):
    for _ in range(100):
        d = next(x for x in call("GET", "/api/defs")["defs"] if x["id"] == did)
        if d.get("lastSync") and d.get("_seen") != before and (d.get("lastCount") is not None or d.get("lastError")):
            if before is None or (d.get("lastAdded"), d.get("lastRemoved"), d.get("lastCount")) != before:
                return d
        time.sleep(0.1)
    return d


ok = True
def appmod_version():
    """Version wie sie die App liest: erste Überschrift im Changelog."""
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app", "CHANGELOG.md"), encoding="utf-8") as f:
        return next(l for l in f if l.startswith("## ")).split()[1]


def day_end(d):
    """Entscheid 38: Ablauf 23:59:59 Lokalzeit, gespeichert in UTC (wie app.day_end_utc)."""
    from datetime import datetime as _d, timezone as _z
    return _d(*map(int, d.split("-")), 23, 59, 59).astimezone(_z.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def check(name, cond, info=""):
    global ok
    print(("OK   " if cond else "FAIL ") + name, info); ok &= bool(cond)


class NoRedir(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a): return None


def web(m, path, form=None, cookie="", headers=None):
    """Verwaltung ohne Weiterleitungen: (Status, Text, Header)"""
    h = dict(headers or {}, **({"Cookie": f"sa_session={cookie}"} if cookie else {}))
    rq = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", method=m, headers=h,
                                data=None if form is None else urllib.parse.urlencode(form).encode())
    try:
        with urllib.request.build_opener(NoRedir).open(rq) as r: return r.status, r.read().decode(), r.headers
    except urllib.error.HTTPError as e: return e.code, e.read().decode(), e.headers


try:
    # --- Anmeldung: Passwort und TOTP ------------------------------------------------
    sys.path.insert(0, os.path.dirname(os.path.abspath(APP)))
    import auth
    rfc = base64.b32encode(b"12345678901234567890").decode()  # RFC 6238, Anhang B (SHA1, letzte 6 Stellen)
    check("TOTP: Testwerte aus RFC 6238", auth.totp(rfc, 59 // 30) == "287082" and auth.totp(rfc, 1111111109 // 30) == "081804"
          and auth.totp(rfc, 2000000000 // 30) == "279037")
    check("TOTP: ±1 Schritt, jeder Code nur einmal", auth.code_step(rfc, "287082", now=89) == 1
          and auth.code_step(rfc, "287 082", now=59) == 1 and auth.code_step(rfc, "287082", 1, now=59) is None
          and auth.code_step(rfc, "287082", now=150) is None and auth.code_step(rfc, "12345", now=59) is None)
    check("QR: Reed-Solomon, Format- und Versionsbits wie in der Norm",
          auth.rs_ecc([32, 91, 11, 120, 209, 114, 220, 77, 67, 64, 236, 17, 236, 17, 236, 17], 10)
          == [196, 35, 39, 119, 235, 215, 231, 226, 93, 23]
          and format(auth.format_bits(0), "015b") == "101010000010010"
          and format(auth.version_bits(7), "018b") == "000111110010010100")
    qm = auth.qr_matrix(auth.otp_uri(auth.new_secret(), "Verwaltung"))
    check("QR: Version 6 (41×41), Suchmuster in drei Ecken", len(qm) == 41 and all(len(r) == 41 for r in qm)
          and all(qm[y][x] for y, x in ((0, 0), (0, 40), (40, 0), (3, 3), (3, 37), (37, 3)))
          and qm[1][1] == 0 and qm[33][8] == 1, len(qm))
    pw_hash = auth.hash_pw("richtig horse")
    check("Passwort: scrypt, falsches abgelehnt", pw_hash.startswith("scrypt$") and auth.check_pw("richtig horse", pw_hash)
          and not auth.check_pw("falsch", pw_hash) and not auth.check_pw("x", "kaputt"))

    st, body, hd = web("GET", "/")
    check("Ohne Einrichtung: Seite führt zu /setup", st == 303 and hd["Location"] == "/setup", st)
    st, body, hd = web("GET", "/api/defs")
    check("Ohne Einrichtung: API gesperrt", st == 401 and json.loads(body)["login"] == "/setup", body)
    check("healthz ohne Anmeldung", web("GET", "/healthz")[0] == 200)
    st, body, _ = web("GET", "/health")
    check("health (Alias wie bei den anderen Marken) ohne Anmeldung, mit Version", st == 200 and sorted(json.loads(body)) == ["ok", "version"] and json.loads(body)["ok"] is True
          and re.fullmatch(r"\d+\.\d+\.\d+", json.loads(body)["version"]), (st, body))

    def pub_url(**kv):  # PUBLIC_URL beim Import, ohne Server
        e = {k: v for k, v in env.items() if k not in ("PUBLIC_URL", "IMMICH_PUBLIC_URL")}
        e.update(kv, DATA_DIR=tempfile.mkdtemp())
        return subprocess.run([sys.executable, "-I", "-c", f"import sys;sys.path.insert(0,{os.path.dirname(APP)!r});import app;print('URL='+app.PUBLIC_URL)"],
                              env=e, capture_output=True, text=True, timeout=30).stdout.split("URL=")[-1].strip()
    pu = (pub_url(IMMICH_PUBLIC_URL="https://neu.example.test/", PUBLIC_URL="https://alt.example.test"),
          pub_url(PUBLIC_URL="https://alt.example.test"), pub_url())
    check("IMMICH_PUBLIC_URL vor PUBLIC_URL, sonst Rückfall und Standard", pu == ("https://neu.example.test", "https://alt.example.test", env["IMMICH_URL"].rstrip("/")), pu)
    def urls(**kv):  # SHARE_URL/OVERVIEW_URL beim Import, ohne Server
        e = {k: v for k, v in env.items() if k not in ("SHARE_URL", "OVERVIEW_URL")}
        e.update(kv, DATA_DIR=tempfile.mkdtemp(), IMMICH_PUBLIC_URL="https://immich.example.test")
        out = subprocess.run([sys.executable, "-I", "-c", f"import sys;sys.path.insert(0,{os.path.dirname(APP)!r});import app;print('URL='+app.SHARE_URL+'|'+app.OVERVIEW_URL)"],
                             env=e, capture_output=True, text=True, timeout=30).stdout.split("URL=")[-1].strip()
        return tuple(out.split("|"))
    uu = (urls(SHARE_URL="", OVERVIEW_URL=""), urls(SHARE_URL="https://links.example.test/", OVERVIEW_URL=""), urls())
    check("SHARE_URL/OVERVIEW_URL leer = Standard wie ohne Angabe (1.0.151)",
          uu == (("https://immich.example.test",) * 2, ("https://links.example.test",) * 2, ("https://immich.example.test",) * 2), uu)
    st, body, hd = web("GET", "/setup")
    secret = re.search(r'name="secret" value="([A-Z2-7]{32})"', body).group(1)
    check("Einrichtung: QR-Code und Geheimnis, CSP", st == 200 and "<svg" in body and "<path d=\"M" in body
          and "form-action 'self'" in hd["Content-Security-Policy"] and hd["Cache-Control"] == "no-store", st)
    step = lambda: int(time.time() // 30)  # noqa: E731
    form = {"setup": "falsch", "user": "roger", "pw": "geheim-geheim", "pw2": "geheim-geheim", "secret": secret,
            "code": auth.totp(secret, step())}
    st, body, _ = web("POST", "/setup", form)
    check("Einrichtung: falscher Einrichtungscode abgelehnt", st == 400 and "Einrichtungscode falsch" in body
          and not os.path.exists(os.path.join(data, "auth.json")), body[-300:])
    st, body, _ = web("POST", "/setup", dict(form, setup="test-setup", pw2="anders-anders"))
    check("Einrichtung: Passwörter verschieden", st == 400 and "stimmen nicht" in body and secret in body and 'value="roger"' in body)
    st, body, _ = web("POST", "/setup", dict(form, setup="test-setup", code="000000" if form["code"] != "000000" else "111111"))
    check("Einrichtung: falscher App-Code", st == 400 and "Code aus der App stimmt nicht" in body)
    st, body, hd = web("POST", "/setup", dict(form, setup="test-setup"))
    with open(os.path.join(data, "auth.json"), encoding="utf-8") as f:
        aj = json.load(f)
    check("Einrichtung gespeichert, Passwort nur als Hash", st == 303 and hd["Location"] == "/login" and aj["user"] == "roger"
          and aj["pw"].startswith("scrypt$") and "geheim" not in json.dumps(aj) and aj["totp"] == secret, (st, aj))
    check("Einrichtung danach nicht mehr möglich", web("GET", "/setup")[2]["Location"] == "/login"
          and web("POST", "/setup", dict(form, setup="test-setup"))[2]["Location"] == "/login")
    check("Ohne Anmeldung: Seite -> /login, API 401", web("GET", "/")[2]["Location"] == "/login"
          and web("GET", "/api/defs")[0] == 401 and web("GET", "/api/defs", cookie="erfunden")[0] == 401)
    code = auth.totp(secret, step() + 1)  # Schritt der Einrichtung ist verbraucht
    st, body, _ = web("POST", "/login", {"user": "roger", "pw": "falsch-falsch", "code": code})
    check("Anmeldung: falsches Passwort", st == 401 and "falsch" in body)
    st, body, _ = web("POST", "/login", {"user": "rogerx", "pw": "geheim-geheim", "code": code})
    check("Anmeldung: falscher Benutzer", st == 401)
    st, body, hd = web("POST", "/login", {"user": "roger", "pw": "geheim-geheim", "code": code},
                       headers={"X-Forwarded-Proto": "https", "Host": "smartalbum.example.test"})
    fam_ck = next((c for c in hd.get_all("Set-Cookie") or [] if c.startswith("family_session=")), "")
    ck = hd["Set-Cookie"] or ""
    COOKIE = ck.split(";")[0].partition("=")[2]
    check("Anmeldung: Cookie HttpOnly, SameSite=Strict, über HTTPS Secure", st == 303 and hd["Location"] == "/" and len(COOKIE) > 30
          and "HttpOnly" in ck and "SameSite=Strict" in ck and "Secure" in ck and "Max-Age=43200" in ck, ck)
    st, body, _ = web("POST", "/login", {"user": "roger", "pw": "geheim-geheim", "code": code})
    check("Anmeldung: derselbe Code gilt nur einmal", st == 401)
    import family
    fam_val = fam_ck.split(";")[0].partition("=")[2]
    check("Familien-Login B: nach der Anmeldung family_session gesetzt (Mosaik-Format, Elterndomain, 12 h, Secure)",
          family.FamilyLogin("familie.test.0123.4567.89").user_from_value(fam_val) == "roger"
          and "Domain=.example.test" in fam_ck and "Max-Age=43200" in fam_ck and "Secure" in fam_ck and "HttpOnly" in fam_ck, fam_ck)
    check("Familien-Login B: family_session wird nie zur Anmeldung angenommen",
          web("GET", "/api/defs", headers={"Cookie": f"family_session={fam_val}"})[0] == 401
          and web("GET", "/", headers={"Cookie": f"family_session={fam_val}"})[2]["Location"] == "/login")
    st, body, hd = web("GET", "/login", cookie=COOKIE)
    check("Angemeldet: /login leitet in die App (Browser-Zurück, 1.0.103)", st == 303 and hd["Location"] == "/", st)
    st, body, hd = web("GET", "/login")
    import hashlib as _hl, base64 as _b64
    _bj = "addEventListener('pageshow',function(e){if(e.persisted)location.reload()})"
    check("Anmeldeseite: bfcache-Handler (pageshow → neu laden) mit Hash in der CSP (1.0.103)",
          f"<script>{_bj}</script>" in body
          and "'sha256-" + _b64.b64encode(_hl.sha256(_bj.encode()).digest()).decode() + "'" in hd["Content-Security-Policy"], hd["Content-Security-Policy"])
    _pj = open(os.path.join(HERE, "..", "app", "profile.js"), encoding="utf-8").read()
    _ix = open(os.path.join(HERE, "..", "app", "index.html"), encoding="utf-8").read()
    _en = [l.strip() for l in open(os.path.join(HERE, "..", "app", "texts.en.js"), encoding="utf-8").read().splitlines()[3:]]
    _bad = [l for l in _en if l and not l.startswith(('"', "//", "}"))]
    check("texts.en.js: jede Zeile ein Eintrag, Zeilenumbruch als \\n (sonst fehlt das ganze Englisch, 1.0.138)", not _bad, _bad[:3])
    _r = subprocess.run([sys.executable, os.path.join(HERE, "test_en_texts.py")], capture_output=True, text=True,
                        encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"})
    check("EN: keine deutschen Texte ohne Eintrag bei lang=en (tests/test_en_texts.py, 1.0.149)", _r.returncode == 0,
          _r.stdout[-1500:] + _r.stderr[-500:])
    check("Abmelden und abgelaufene Sitzung springen mit location.replace zur Anmeldung (1.0.103)",
          'location.replace("/login")' in _pj and 'location.assign("/login")' not in _pj
          and "location.replace(t.login)" in _ix and "location.href=t.login" not in _ix)
    st, body, _ = web("GET", "/", cookie=COOKIE)
    check("Angemeldet: Verwaltung mit Abmelden", st == 200 and 'id="profile"' in body and '/profile.js' in body, st)

    people = call("GET", "/api/people")
    check("Personen ohne Namen ausgeblendet", [p["name"] for p in people] == ["Anna", "Ben", "Cara"], people)
    users = call("GET", "/api/users")
    check("Benutzer ohne mich", [u["id"] for u in users] == ["u-bob"], users)
    users = call("GET", "/api/users?owner=1")
    check("Benutzer mit Eigentümer zuoberst (1.0.108)", [(u["id"], u.get("owner", False)) for u in users][1:] == [("u-bob", False)]
          and users[0].get("owner") is True, users)


    did = call("POST", "/api/defs", {"name": "Anna & Ben ohne Cara", "people": ["p-anna", "p-ben"], "exclude": ["p-cara"],
                                     "logic": "AND", "mode": "exact", "users": [{"userId": "u-bob", "role": "viewer"}],
                                     "link": {"allowDownload": True, "showMetadata": False, "password": "geheim", "expiresAt": "2026-12-31"}})["id"]
    d = wait_sync(did)
    a = mock()["albums"][0]
    check("UND + ohne: 150 Fotos", len(a["assets"]) == 150 and d["lastCount"] == 150, (len(a["assets"]), d.get("lastError")))
    check("Besitzer + Bob viewer", {u["user"]["id"]: u["role"] for u in a["albumUsers"]} == {"u-me": "owner", "u-bob": "viewer"})
    L = mock()["links"][0]
    check("Smart-Album: Typ Person als Standard (1.0.99)", d.get("type") == "person", d)
    check("Link mit Passwort/Ablauf", L["password"] == "geheim" and L["expiresAt"].startswith("2026-12-31") and d["shareLink"]["hasPassword"])

    # ODER, Bob -> editor, Passwort entfernen, Ablauf entfernen
    call("PUT", f"/api/defs/{did}", {"name": "Anna oder Ben", "people": ["p-anna", "p-ben"], "logic": "OR", "mode": "exact",
                                     "users": [{"userId": "u-bob", "role": "editor"}],
                                     "link": {"allowDownload": False, "showMetadata": True, "password": "", "removePassword": True, "expiresAt": ""}})
    d = wait_sync(did, (d["lastAdded"], d["lastRemoved"], d["lastCount"]))
    a = mock()["albums"][0]
    # 1..1800 ohne a6 (hidden), a7 (Papierkorb), a8 (locked); a5 (Archiv) bleibt drin
    check("ODER: 1797 Fotos, Archiv ja, Papierkorb/hidden nein", len(a["assets"]) == 1797 and "a5" in a["assets"] and not {"a6", "a7", "a8"} & set(a["assets"]), (len(a["assets"]), d.get("lastError")))
    check("Albumname geändert", a["albumName"] == "Anna oder Ben")
    check("Bob editor", {u["user"]["id"]: u["role"] for u in a["albumUsers"]} == {"u-me": "owner", "u-bob": "editor"})
    check("Bearbeiten merkt sich den Zeitpunkt für «Zuletzt» (Entscheid 68, 1.0.131)", len(d.get("edited") or "") == 16 and d.get("created"), d)
    L = mock()["links"][0]
    check("Passwort + Ablauf entfernt", L["password"] is None and L["expiresAt"] is None and not d["shareLink"]["hasPassword"], L)

    # nur Anna, nur ergänzen -> nichts fliegt raus; Bob entfernen; Link weg
    call("PUT", f"/api/defs/{did}", {"name": "Anna oder Ben", "people": ["p-anna"], "logic": "AND", "mode": "add", "users": [], "link": None})
    d = wait_sync(did, (d["lastAdded"], d["lastRemoved"], d["lastCount"]))
    a = mock()["albums"][0]
    check("Nur ergänzen: nichts entfernt", len(a["assets"]) == 1797 and d["lastRemoved"] == 0, (len(a["assets"]), d.get("lastError")))
    check("Bob entfernt, Besitzer bleibt", {u["user"]["id"]: u["role"] for u in a["albumUsers"]} == {"u-me": "owner"})
    check("Link gelöscht", mock()["links"] == [])

    # Sperrliste «Nur ergänzen» (1.0.138): von Hand entfernte Fotos kommen nicht wieder
    def sync_now(i, start=True):
        if start:
            call("POST", f"/api/defs/{i}/sync")
        for _ in range(100):
            r = call("GET", "/api/defs")
            if i not in r["running"]:
                return next(x for x in r["defs"] if x["id"] == i)
            time.sleep(0.1)
    aid0 = mock()["albums"][0]["id"]
    MK = f"http://127.0.0.1:{MOCK}"
    anna = [x["id"] for x in call("POST", "/api/search/metadata", {"filter": {"personIds": {"any": ["p-anna"]}}, "size": 3}, base=MK)["assets"]["items"]]
    check("Sperrliste: am Anfang leer", d.get("blockedCount") == 0, d)
    call("DELETE", f"/api/albums/{aid0}/assets", {"ids": anna}, base=MK)
    d = sync_now(did)
    a = mock()["albums"][0]
    check("Sperrliste: 3 von Hand entfernte Fotos bleiben draussen", d["blockedCount"] == 3 and d["lastBlocked"] == 3
          and d["lastAdded"] == 0 and not set(anna) & set(a["assets"]), (d.get("blockedCount"), d.get("lastError")))
    d = sync_now(did)
    check("Sperrliste: auch beim nächsten Abgleich", d["blockedCount"] == 3 and d["lastBlocked"] == 0 and d["lastAdded"] == 0, d)
    b = call("GET", f"/api/defs/{did}/blocked")
    check("Sperrliste: GET /blocked zeigt die 3", b["count"] == 3 and set(b["ids"]) == set(anna) and b["next"] is None, b)
    call("PUT", f"/api/albums/{aid0}/assets", {"ids": anna[:1]}, base=MK)
    d = sync_now(did)
    check("Sperrliste: von Hand zurückgelegt = nicht mehr gesperrt", d["blockedCount"] == 2, d)
    r = call("POST", f"/api/defs/{did}/unblock", {"ids": anna[1:2]})
    d = sync_now(did, start=False)  # «unblock» gleicht selbst ab
    check("Sperrliste: ein Foto wieder zulassen", r["unblocked"] == 1 and d["blockedCount"] == 1 and anna[1] in mock()["albums"][0]["assets"], (r, d))
    all_ids = list(mock()["albums"][0]["assets"])
    for k in range(0, len(all_ids), 500):
        call("DELETE", f"/api/albums/{aid0}/assets", {"ids": all_ids[k:k + 500]}, base=MK)
    d = sync_now(did)
    check("Sperrliste: leeres Album sperrt nichts (Sicherheit)", "Album ist leer" in (d.get("lastError") or "")
          and d["blockedCount"] == 1 and mock()["albums"][0]["assets"] == [], d.get("lastError"))
    r = call("POST", f"/api/defs/{did}/unblock", {})
    d = sync_now(did, start=False)
    check("Sperrliste zurücksetzen: Album wieder voll", r["unblocked"] == 1 and d["blockedCount"] == 0 and not d.get("lastError")
          and len(mock()["albums"][0]["assets"]) == 1197, (r, d.get("lastError"), len(mock()["albums"][0]["assets"])))
    check("Sperrliste: Datei pro Smart-Album", did in json.load(open(os.path.join(data, "smart_tracked.json"), encoding="utf-8")))

    call("PUT", f"/api/defs/{did}", {"name": "Anna oder Ben", "people": ["p-anna"], "logic": "AND", "mode": "exact", "users": []})
    d = wait_sync(did, (d["lastAdded"], d["lastRemoved"], d["lastCount"]))
    a = mock()["albums"][0]
    check("Exakt: auf Anna reduziert (1197)", len(a["assets"]) == 1197, (len(a["assets"]), d.get("lastError")))
    check("Exakt: Sperrliste verworfen", did not in json.load(open(os.path.join(data, "smart_tracked.json"), encoding="utf-8")))

    call("DELETE", f"/api/defs/{did}?album=1")
    check("Definition + Album gelöscht", mock()["albums"] == [] and call("GET", "/api/defs")["defs"] == [])

    # --- Robustheit ---------------------------------------------------------------
    M = f"http://127.0.0.1:{MOCK}"

    # gleichzeitig anlegen: keine Definition darf verloren gehen
    import threading
    ids = []
    th = [threading.Thread(target=lambda n=n: ids.append(call("POST", "/api/defs", {"name": f"P{n}", "people": ["p-cara"]})["id"]))
          for n in range(6)]
    [t.start() for t in th]; [t.join() for t in th]
    for i in ids: wait_sync(i)
    check("6 parallel angelegt, alle gespeichert", len(call("GET", "/api/defs")["defs"]) == 6 and len(mock()["albums"]) == 6)
    for i in ids: call("DELETE", f"/api/defs/{i}?album=1")

    did = call("POST", "/api/defs", {"name": "Robust", "people": ["p-ben"], "exclude": ["p-cara"],
                                     "users": [{"userId": "u-bob", "role": "viewer"}],
                                     "link": {"allowDownload": True, "showMetadata": True}})["id"]
    d = wait_sync(did)
    check("Robust: 750 Fotos", d["lastCount"] == 750, d.get("lastError"))

    # Link in Immich von Hand gelöscht -> beim Bearbeiten neu angelegt
    call("DELETE", f"/api/debug/links/{d['shareLink']['id']}", base=M)
    call("PUT", f"/api/defs/{did}", {"name": "Robust", "people": ["p-ben"], "exclude": ["p-cara"],
                                     "users": [{"userId": "u-bob", "role": "viewer"}],
                                     "link": {"allowDownload": False, "showMetadata": True}})
    d = wait_sync(did, (d["lastAdded"], d["lastRemoved"], d["lastCount"]))
    L = mock()["links"]
    check("Gelöschter Link neu angelegt", len(L) == 1 and L[0]["allowDownload"] is False and d["shareLink"]["id"] == L[0]["id"], L)

    # Album in Immich von Hand gelöscht -> Hinweis, kein Abgleich mehr, neu anlegen
    old_album = d["albumId"]
    call("DELETE", f"/api/debug/albums/{old_album}", base=M)
    call("POST", f"/api/defs/{did}/sync")
    for _ in range(50):
        d = next(x for x in call("GET", "/api/defs")["defs"] if x["id"] == did)
        if d.get("albumMissing"): break
        time.sleep(0.1)
    check("Gelöschtes Album erkannt", d.get("albumMissing") and "gelöscht" in d["lastError"], d.get("lastError"))
    call("POST", "/api/sync")
    time.sleep(0.5)
    check("Alle abgleichen überspringt es", mock()["albums"] == [] and call("GET", "/api/defs")["running"] == [])
    call("POST", f"/api/defs/{did}/recreate")
    d = wait_sync(did, (d["lastAdded"], d["lastRemoved"], d["lastCount"]))
    a = mock()["albums"][0]
    check("Album neu angelegt, Bob + Link wieder da", a["id"] != old_album and len(a["assets"]) == 750 and not d.get("albumMissing")
          and {u["user"]["id"] for u in a["albumUsers"]} == {"u-me", "u-bob"} and mock()["links"][0]["albumId"] == a["id"],
          (len(a["assets"]), d.get("lastError")))

    # ausgeschlossene Person gelöscht -> Abgleich läuft, mit Warnung
    call("DELETE", "/api/debug/people/p-cara", base=M)
    call("POST", f"/api/defs/{did}/sync")
    time.sleep(1)
    d = next(x for x in call("GET", "/api/defs")["defs"] if x["id"] == did)
    check("Ausgeschlossene Person fehlt: Warnung, kein Fehler", not d["lastError"] and "Cara" in d.get("lastWarning", ""), d)

    # eingeschlossene Person gelöscht -> Abgleich stoppt, Album bleibt unverändert
    call("DELETE", "/api/debug/people/p-ben", base=M)
    call("POST", f"/api/defs/{did}/sync")
    time.sleep(1)
    d = next(x for x in call("GET", "/api/defs")["defs"] if x["id"] == did)
    check("Eingeschlossene Person fehlt: Stopp, nichts entfernt", "Ben" in d["lastError"] and len(mock()["albums"][0]["assets"]) >= 750, d["lastError"])

    # Benutzer in Immich gelöscht -> Bearbeiten klappt trotzdem
    call("DELETE", "/api/debug/users/u-bob", base=M)
    call("PUT", f"/api/defs/{did}", {"name": "Robust", "people": ["p-anna"], "users": [{"userId": "u-bob", "role": "editor"}]})
    check("Gelöschter Benutzer übersprungen", True)
    call("DELETE", f"/api/defs/{did}?album=1")

    # --- Titelbild: Vorschau der Regel, wählen, beim Abgleich setzen -------------
    pv = call("POST", "/api/preview", {"people": ["p-anna"]})
    pv2 = call("POST", "/api/preview", {"people": ["p-anna"], "cursor": pv["next"]})
    check("Vorschau seitenweise", len(pv["ids"]) == 60 and pv["next"] and not set(pv["ids"]) & set(pv2["ids"]), (len(pv["ids"]), pv["next"]))
    check("Vorschau ohne Person abgelehnt", "Person" in call_err("POST", "/api/preview", {"people": []}))
    cover = pv["ids"][5]
    did = call("POST", "/api/defs", {"name": "Titelbild", "people": ["p-anna"], "cover": cover})["id"]
    wait_sync(did)
    alb = lambda: next(a for a in mock()["albums"] if a["albumName"] == "Titelbild")
    check("Titelbild gesetzt", alb()["albumThumbnailAssetId"] == cover and alb()["coverSets"] == 1, alb()["albumThumbnailAssetId"])
    call("POST", f"/api/defs/{did}/sync"); time.sleep(1.5)
    check("Titelbild nicht bei jedem Abgleich neu gesetzt", alb()["coverSets"] == 1, alb()["coverSets"])
    call("PUT", f"/api/defs/{did}", {"name": "Titelbild", "people": ["p-anna"], "cover": "a-gibtsnicht"})
    for _ in range(50):
        d = next(x for x in call("GET", "/api/defs")["defs"] if x["id"] == did)
        if d.get("lastWarning"): break
        time.sleep(0.1)
    check("Titelbild nicht im Album: Warnung", "Titelbild" in d["lastWarning"] and alb()["albumThumbnailAssetId"] == cover, d["lastWarning"])
    check("Ungültige Titelbild-ID abgelehnt", "ungültige" in call_err("PUT", f"/api/defs/{did}", {"name": "T", "people": ["p-anna"], "cover": "../x"}))
    call("DELETE", f"/api/defs/{did}?album=1")

    # --- Typen und Baustein-Formel (1.0.102) -------------------------------------
    # Attrappe: Anna a1..a1200, Ben a1001..a1800; Ort nach i%4: 0 Zürich, 1 Lugano, 2 Paris, 3 ohne; a6/a7/a8 nie im Album
    call("POST", "/api/debug/people", {"id": "p-ben", "name": "Ben"}, base=M)  # oben gelöscht
    A, B = {"person": "p-anna"}, {"person": "p-ben"}
    paris, zh = {"place": {"city": "Paris"}}, {"place": {"country": "Switzerland", "city": "Zürich"}}
    combo = {"op": "or", "items": [{"op": "and", "items": [A, B]}, paris]}
    check("Formel: (Anna und Ben) oder Paris = 774", call("POST", "/api/preview", {"rule": combo})["count"] == 774)
    check("Formel: Ort Zürich = 624 (a8 gesperrt)", call("POST", "/api/preview", {"rule": {"op": "and", "items": [zh]}})["count"] == 624)
    check("Formel: Anna in Zürich ohne Ben = 249 (ein Filter mit none)",
          call("POST", "/api/preview", {"rule": {"op": "and", "items": [A, zh], "without": [B]}})["count"] == 249)
    check("Formel: Anna ohne Frankreich = 898",
          call("POST", "/api/preview", {"rule": {"op": "and", "items": [A], "without": [{"place": {"country": "France"}}]}})["count"] == 898)
    # Zeitraum März 2021 = 42 Fotos; Ränder in Lokalzeit: a2401 00:30 am 1.3. (UTC noch Februar) zählt, a2402 am 28.2. nicht,
    # a2403 23:30 am 31.3. zählt
    for aid, t in (("a2401", "2021-03-01T00:30:00.000Z"), ("a2402", "2021-02-28T23:30:00.000Z"), ("a2403", "2021-03-31T23:30:00.000Z")):
        call("POST", "/api/debug/asset", {"asset": aid, "localDateTime": t}, base=M)
    march = {"period": {"from": "2021-03-01", "to": "2021-03-31"}}
    pv = call("POST", "/api/preview", {"rule": {"op": "and", "items": [march]}})
    check("Formel: Zeitraum März 2021 nach Lokalzeit (42 + 2 Ränder)", pv["count"] == 44 and "a2401" in pv["ids"] and "a2402" not in pv["ids"], pv["count"])
    check("Formel: Vorschau neuestes zuerst", pv["ids"][0] == "a2403", pv["ids"][:3])
    check("Formel: Ort aus Immich gesetzt zählt", (call("POST", "/api/debug/asset", {"asset": "a2403", "city": "Bern", "country": "Switzerland"}, base=M) or 1)
          and call("POST", "/api/preview", {"rule": {"op": "and", "items": [{"place": {"city": "Bern"}}]}})["count"] == 1)

    # --- Album aus einer Suche (1.0.127) -------------------------------------------
    # Attrappe: Foto ai hat Jahr 2020 + i%5, Monat 1 + i%12; a5 archiviert (Juni 2020), a6 versteckt, a7 im Papierkorb, a8 gesperrt
    SP = "/api/search-album/preview"
    may = {"op": "and", "items": [A, {"period": {"months": [5]}}]}
    may22 = {"op": "and", "items": [A, {"period": {"years": [2022], "months": [5]}}]}
    jun20 = {"op": "and", "items": [A, {"period": {"years": [2020], "months": [6]}}]}
    check("Suche: Anna im Mai, jedes Jahr = 100", call("POST", SP, {"rule": may})["count"] == 100)
    pv = call("POST", SP, {"rule": may22})
    check("Suche: Anna Mai 2022 = 20, mit Tag pro Foto", pv["count"] == 20 and all(pv["days"][i][:7] == "2022-05" for i in pv["ids"]), pv["count"])
    check("Suche: Jahr allein (2022) = 239, a7 im Papierkorb nicht",
          call("POST", SP, {"rule": {"op": "and", "items": [A, {"period": {"years": [2022]}}]}})["count"] == 239)
    check("Suche: Archivierte nur mit Schalter (19 / 20)", call("POST", SP, {"rule": jun20})["count"] == 19
          and call("POST", SP, {"rule": jun20, "archived": True})["count"] == 20)
    check("Suche: Monat 13 abgelehnt", "Monat" in call_err("POST", SP, {"rule": {"op": "and", "items": [{"period": {"months": [13]}}]}}))
    check("Suche: Jahr/Monat auch in der Smart-Album-Vorschau",
          call("POST", "/api/preview", {"rule": may22})["count"] == 20)

    r1 = call("POST", "/api/search-album/run", {"rule": may22, "exclude": pv["ids"][:2], "count": 20,
                                                "new": {"name": "Anna · Mai 2022", "description": "aus Suche", "cover": pv["ids"][3]}})
    alb = next(a for a in mock()["albums"] if a["id"] == r1["albumId"])
    check("Suche: neues Album mit 18 Fotos (2 abgewählt), Titelbild gesetzt",
          r1["added"] == 18 and not r1["changed"] and len(alb["assets"]) == 18 and pv["ids"][0] not in alb["assets"]
          and alb["albumThumbnailAssetId"] == pv["ids"][3] and alb["description"] == "aus Suche", (r1, len(alb["assets"])))
    pt = call("POST", SP, {"rule": may, "target": r1["albumId"]})
    check("Suche: Vorschau mit Ziel kennt «schon im Album» (82 neu, 18 drin)",
          pt["dup"] == 18 and pt["new"] == 82 and set(pt["inTarget"]) <= set(alb["assets"]) and len(pt["inTarget"]) == 18, (pt.get("dup"), pt.get("new")))
    r2 = call("POST", "/api/search-album/run", {"rule": may, "target": r1["albumId"], "count": 99})
    check("Suche: bestehendes Album ergänzt (82 neu, 18 doppelt), Ergebnis geändert gemeldet",
          r2["added"] == 82 and r2["duplicates"] == 18 and r2["changed"] and r2["count"] == 100, r2)
    check("Suche: nur der letzte Lauf lässt sich rückgängig machen",
          "letzte" in call_err("POST", "/api/search-album/undo", {"runId": r1["runId"]}))
    u2 = call("POST", "/api/search-album/undo", {"runId": r2["runId"]})
    alb = next(a for a in mock()["albums"] if a["id"] == r1["albumId"])
    check("Suche: Rückgängig beim bestehenden Album nimmt nur die neuen Fotos", u2["removed"] == 82 and not u2["deleted"]
          and len(alb["assets"]) == 18, (u2, len(alb["assets"])))
    check("Suche: Badge-Daten in /api/share", r1["albumId"] in call("GET", "/api/share")["searchAlbums"])
    u1 = call("POST", "/api/search-album/undo", {"runId": r1["runId"]})
    check("Suche: Rückgängig beim neuen Album löscht es", u1["deleted"] and not any(a["id"] == r1["albumId"] for a in mock()["albums"])
          and r1["albumId"] not in call("GET", "/api/share")["searchAlbums"])
    prot = [e["what"] for e in call("GET", "/api/protocol")["entries"]]
    check("Suche: Protokoll erstellt / ergänzt / rückgängig",
          "Album aus Suche: Anna · Mai 2022 erstellt, 18 Fotos" in prot and "Album aus Suche: Anna · Mai 2022 – 82 Fotos ergänzt" in prot
          and "Album aus Suche: Anna · Mai 2022 rückgängig gemacht" in prot, prot[:4])

    puts0 = len(mock()["albumPuts"])
    r3 = call("POST", "/api/search-album/run", {"rule": {"op": "and", "items": [A]}, "new": {"name": "Anna alle"}})
    check("Suche: Stapel zu 500 (1196 Fotos = 500 + 500 + 196)", r3["added"] == 1196 and mock()["albumPuts"][puts0:] == [500, 500, 196],
          mock()["albumPuts"][puts0:])
    call("DELETE", f"/api/albums/{r3['albumId']}/assets", {"ids": ["a1"]}, base=M)
    check("Suche: Rückgängig abgelehnt, wenn das Album geändert wurde", "geändert" in call_err("POST", "/api/search-album/undo", {"runId": r3["runId"]}))
    r4 = call("POST", "/api/search-album/run", {"rule": may22, "new": {"name": "Geteilt"}})
    call("POST", "/api/debug/users", {"id": "u-bob", "name": "Bob", "email": "b@x"}, base=M)
    call("PUT", f"/api/albums/{r4['albumId']}/users", {"albumUsers": [{"userId": "u-bob", "role": "viewer"}]}, base=M)
    check("Suche: Rückgängig abgelehnt, wenn das Album geteilt ist", "geteilt" in call_err("POST", "/api/search-album/undo", {"runId": r4["runId"]}))
    check("Suche: ohne Namen abgelehnt", "Albumname" in call_err("POST", "/api/search-album/run", {"rule": may22, "new": {"name": " "}}))
    check("Suche: alles abgewählt abgelehnt", "Keine Fotos" in call_err("POST", "/api/search-album/run",
                                                                       {"rule": may22, "exclude": pv["ids"], "new": {"name": "Leer"}}))
    sx = call("POST", "/api/defs", {"name": "Exakt Cara", "people": ["p-cara"]})["id"]
    sxd = wait_sync(sx)
    check("Suche: Smart-Album «Exakt» als Ziel gesperrt",
          "Exakt" in call_err("POST", "/api/search-album/run", {"rule": may22, "target": sxd["albumId"]}), sxd.get("albumId"))
    call("DELETE", f"/api/defs/{sx}?album=1")
    for a in (r3["albumId"], r4["albumId"]):
        call("DELETE", f"/api/debug/albums/{a}", base=M)
    call("DELETE", "/api/debug/users/u-bob", base=M)  # war oben schon gelöscht, spätere Tests rechnen ohne Bob

    did = call("POST", "/api/defs", {"name": "Kombi", "type": "combo", "rule": combo, "people": ["p-anna", "p-ben"],
                                     "peopleNames": ["Anna", "Ben"]})["id"]
    d = wait_sync(did)
    alb = next(a for a in mock()["albums"] if a["albumName"] == "Kombi")
    check("Kombination: Abgleich 774 Fotos, Regel gespeichert", d["lastCount"] == 774 and len(alb["assets"]) == 774
          and d["type"] == "combo" and d["rule"]["op"] == "or" and d["people"] == ["p-anna", "p-ben"], (d.get("lastCount"), d.get("lastError")))
    call("PUT", f"/api/defs/{did}", {"name": "Kombi", "type": "place", "rule": {"op": "or", "items": [paris, zh]}})
    d = wait_sync(did, (d["lastAdded"], d["lastRemoved"], d["lastCount"]))
    check("Typ Ort: Paris oder Zürich = 1248, keine Personen", d["lastCount"] == 1248 and d["people"] == [] and d["type"] == "place", (d.get("lastCount"), d.get("lastError")))
    call("DELETE", f"/api/defs/{did}?album=1")

    did = call("POST", "/api/defs", {"name": "Einfach", "type": "person", "rule": {"op": "or", "items": [A, B], "without": [{"person": "p-cara"}]}})["id"]
    d = wait_sync(did)
    check("Einfache Personen-Formel: wie bisher gespeichert (people/logic/exclude, keine Regel)",
          d.get("rule") is None and d["people"] == ["p-anna", "p-ben"] and d["logic"] == "OR" and d["exclude"] == ["p-cara"], d)
    call("DELETE", f"/api/defs/{did}?album=1")

    err = lambda typ, rule: call_err("POST", "/api/defs", {"name": "X", "type": typ, "rule": rule})
    check("Typ Person mit Ort-Baustein: Kombination vorschlagen", "Kombination" in err("person", {"op": "and", "items": [A, paris]}))
    check("Typ Zeitraum mit Person abgelehnt", "Kombination" in err("period", {"op": "and", "items": [A, march]}))
    check("Typ Objekt kommt später", "später" in err("object", {"op": "and", "items": [A]}))
    check("Typ Person ohne Person abgelehnt", "Person" in call_err("POST", "/api/defs", {"name": "X", "type": "person", "people": []}))
    deep = {"op": "and", "items": [{"op": "or", "items": [{"op": "and", "items": [{"op": "or", "items": [A]}]}]}]}
    check("Höchstens 3 Ebenen", "Ebenen" in err("combo", deep))
    check("Gruppe nur mit «ohne» abgelehnt", "Baustein" in err("combo", {"op": "and", "items": [], "without": [A]}))
    check("Ungültiges Datum abgelehnt", "Datum" in err("period", {"op": "and", "items": [{"period": {"from": "2021-02-30"}}]}))
    check("von nach bis abgelehnt", "nach" in err("period", {"op": "and", "items": [{"period": {"from": "2022-01-01", "to": "2021-01-01"}}]}))
    check("Ort ohne Wert abgelehnt", "Ort" in err("place", {"op": "and", "items": [{"place": {"city": " "}}]}))
    check("Keine Definition durch Fehler angelegt", not any(x["name"] == "X" for x in call("GET", "/api/defs")["defs"]))

    sg = call("GET", "/api/suggest?type=country")
    check("Vorschläge Länder aus Immich", sg == ["France", "Switzerland"], sg)
    sg = call("GET", "/api/suggest?type=city&country=Switzerland")
    check("Vorschläge Städte nach Land eingegrenzt", "Zürich" in sg and "Paris" not in sg, sg)
    check("Vorschläge: unbekannter Typ abgelehnt", "country" in call_err("GET", "/api/suggest?type=x"))
    call("DELETE", "/api/debug/people/p-ben", base=M)  # wie vor dem Block: Ben gelöscht

    # --- Ältere Freigaben: Link-Codes aus link_codes.json (seit 1.0.142 ohne Umstellung aus dem alten Export) ---
    codes_file = os.path.join(data, "link_codes.json")
    call("GET", "/api/share")
    check("Link-Codes: ohne link_codes.json keine Codes, keine Datei angelegt", not os.path.exists(codes_file))
    # Stand wie nach der früheren Übernahme: Smart Album mit Links <Code>-<album>, normale Alben in pp_albums.json
    sl = lambda: sorted(l["slug"] or "" for l in mock()["links"])
    tail = lambda u: u.rsplit("/", 1)[1]
    alb = lambda i: next(a for a in mock()["albums"] if a["id"] == i)
    r = call("POST", "/api/defs", {"name": "Anna (PP)", "description": "Beschrieb", "people": ["p-anna"], "logic": "AND",
                                   "link": {"allowDownload": True, "showMetadata": True}})
    d = wait_sync(r["id"])
    call("DELETE", f"/api/debug/links/{d['shareLink']['id']}", base=M)
    mk = lambda aid, slug: call("POST", "/api/shared-links", {"type": "ALBUM", "albumId": aid, "slug": slug, "allowUpload": False,
                                                              "allowDownload": True, "showMetadata": True}, base=M)
    ref = lambda x: {"id": x["id"], "key": x["key"], "slug": x["slug"], "url": f"https://links.example.test/s/{x['slug']}"}
    seeded = [mk(d["albumId"], s) for s in ("tok1aaaa-anna", "tok2aaaa-anna", "tok4aaaa-anna2")]
    defs = json.load(open(os.path.join(data, "albums.json"), encoding="utf-8"))
    for x in defs:
        if x["id"] == r["id"]:
            x.update(shareLink=dict(d["shareLink"], **ref(seeded[0])), extraLinks=[ref(y) for y in seeded[1:]])
    json.dump(defs, open(os.path.join(data, "albums.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    d = next(x for x in call("GET", "/api/defs")["defs"] if x["id"] == r["id"])
    check("Smart Album mit älteren Links: Hauptlink und weitere", d["description"] == "Beschrieb"
          and tail(d["shareLink"]["url"]) == "tok1aaaa-anna" and [tail(x["url"]) for x in d["extraLinks"]] == ["tok2aaaa-anna", "tok4aaaa-anna2"]
          and sl() == ["tok1aaaa-anna", "tok2aaaa-anna", "tok4aaaa-anna2"], (d.get("shareLink"), sl()))
    call("PUT", f"/api/defs/{r['id']}", {"name": "Anna (PP)", "people": ["p-anna"], "link": {"allowDownload": False, "showMetadata": True}})
    check("Bearbeiten behält den Slug", sl() == ["tok1aaaa-anna", "tok2aaaa-anna", "tok4aaaa-anna2"]
          and tail(next(x for x in call("GET", "/api/defs")["defs"] if x["id"] == r["id"])["shareLink"]["url"]) == "tok1aaaa-anna", mock()["links"])
    call("DELETE", f"/api/debug/albums/{d['albumId']}", base=M)
    call("POST", f"/api/defs/{r['id']}/sync")
    for _ in range(50):
        d = next(x for x in call("GET", "/api/defs")["defs"] if x["id"] == r["id"])
        if d.get("albumMissing"): break
        time.sleep(0.1)
    call("POST", f"/api/defs/{r['id']}/recreate")
    d = next(x for x in call("GET", "/api/defs")["defs"] if x["id"] == r["id"])
    check("Neu anlegen: alle Links mit Slug wieder da", sl() == ["tok1aaaa-anna", "tok2aaaa-anna", "tok4aaaa-anna2"] and not d["lastError"]
          and all(l["albumId"] == d["albumId"] for l in mock()["links"]) and not mock()["links"][0]["allowDownload"], (sl(), d["lastError"]))
    mk(d["albumId"], "tok3aaaa-ben")  # tok3: Link in Immich, aber nicht von Smart angelegt -> Code fällt weg
    r2 = call("POST", "/api/defs", {"name": "Ben & Xaver", "people": ["p-anna", "p-x"], "logic": "AND"})
    wait_sync(r2["id"])
    old = call("POST", "/api/albums", {"albumName": "Ferien  2020"}, base=M)["id"]
    call("PUT", f"/api/albums/{old}/assets", {"ids": ["a1", "a3", "a9"]}, base=M)
    decoy = call("POST", "/api/albums", {"albumName": "ferien 2020"}, base=M)["id"]
    gross = call("POST", "/api/albums", {"albumName": "Grosses Album"}, base=M)["id"]
    call("PUT", f"/api/albums/{gross}/assets", {"ids": ["a1", "a2"]}, base=M)
    pp_recs = {"su1": {"albumId": old, "name": "Ferien  2020", "adopted": True, "created": "2026-10-20T10:00:00",
                       "links": [ref(mk(old, s)) for s in ("tok1aaaa-ferien", "tok1aaaa-ferien-2020")]},
               "su2": {"albumId": gross, "name": "Grosses Album", "created": "2026-10-20T10:00:00", "links": [ref(mk(gross, "töken12-gross"))]}}
    json.dump(pp_recs, open(os.path.join(data, "pp_albums.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    lc = {"tok1aaaa": {"albums": [["Anna", "tok1aaaa-anna"], ["Ferien 2020", "tok1aaaa-ferien"]],
                       "slugs": {"anna": "tok1aaaa-anna", "ferien": "tok1aaaa-ferien", "ferien-2020": "tok1aaaa-ferien-2020"}},
          "tok2aaaa": {"albums": [["Anna", "tok2aaaa-anna"]], "slugs": {"anna": "tok2aaaa-anna"}},
          "tok4aaaa": {"albums": [["Anna nochmal", "tok4aaaa-anna2"]], "slugs": {"anna2": "tok4aaaa-anna2"}},
          "töken12": {"albums": [["Grosses Album", "töken12-gross"]], "slugs": {"gross": "töken12-gross"}}}
    json.dump(lc, open(codes_file, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    call("GET", "/api/share")
    check("Link-Codes: link_codes.json wird gelesen und nicht verändert", json.load(open(codes_file, encoding="utf-8")) == lc)
    pl = call("GET", "/api/defs")["personLinks"].get(old, [])
    check("Alben: älterer Code einmal, Hauptlink zum Kopieren, beide Adressen als Slugs, keine alten PhotoPrism-Adressen",
          len(pl) == 1 and pl[0]["url"].endswith("/s/tok1aaaa-ferien") and pl[0]["overview"].endswith("/s/tok1aaaa")
          and "old" not in pl[0] and pl[0]["slugs"] == ["tok1aaaa-ferien", "tok1aaaa-ferien-2020"], pl)


    # öffentlicher Port: nur Übersicht und Weiterleitung
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a): return None
    opener = urllib.request.build_opener(NoRedirect)
    ipn = iter(range(1, 10**6))
    def pub(path, ip=None, lang=None):  # jede Anfrage von einer anderen IP, ausser beim Test der Sperre
        rq = urllib.request.Request(f"http://127.0.0.1:{LPORT}{path}", headers={"X-Real-IP": ip or f"10.9.{next(ipn) % 250}.{next(ipn) % 250}",
                                                                                **({"Accept-Language": lang} if lang else {})})
        try:
            with opener.open(rq) as r: return r.status, r.read().decode(), r.headers
        except urllib.error.HTTPError as e: return e.code, e.read().decode(), e.headers
    # später in Immich geteilt: Link-Adresse mit <Code>- landet auf derselben Übersicht
    sa_id = next(d for d in call("GET", "/api/defs")["defs"] if d["id"] == r["id"])["albumId"]
    neu_id = call("POST", "/api/albums", {"albumName": "Neu geteilt"}, base=M)["id"]
    call("POST", "/api/shared-links", {"type": "ALBUM", "albumId": neu_id, "slug": "tok1aaaa-neu"}, base=M)
    for slug, exp in (("tok1aaaa-alt", "2000-01-01T00:00:00.000Z"), ("xtok1aaaa-fremd", None)):
        call("POST", "/api/shared-links", {"type": "ALBUM", "albumId": sa_id, "slug": slug, "expiresAt": exp}, base=M)
    call("GET", "/api/share")  # Link-Zwischenspeicher (60 s) neu laden: die Links oben kamen direkt in die Attrappe (1.0.127)
    st, body, hd = pub("/s/tok1aaaa")
    check("Übersicht: neu geteiltes Album mit Code-Präfix dabei, abgelaufenes/fremdes nicht",
          "/s/tok1aaaa-neu\"" in body and "Neu geteilt" in body and "tok1aaaa-alt" not in body and "fremd" not in body
          and pub("/s/tok1aaaa/neu")[2]["Location"].endswith("/s/tok1aaaa-neu"), body)
    def like(code, visitor, on=None):
        rq = urllib.request.Request(f"http://127.0.0.1:{LPORT}/s/{code}/like", headers={"X-Visitor": visitor, "Content-Type": "application/json",
                                    "X-Real-IP": f"10.6.{next(ipn) % 250}.1"},
                                    data=None if on is None else json.dumps({"on": on}).encode(), method="GET" if on is None else "POST")
        try:
            with opener.open(rq) as r: return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e: return e.code, None
    va, vb = "a" * 32, "b" * 32
    check("Like: Knopf mit Zahl auf der Übersicht, Fusszeile mit Standardtext, CSP erlaubt Abruf an sich selbst",
          'id="lk"' in body and 'data-n="0"' in body and 'aria-pressed="false"' in body and "Erstellt mit Immich Smart Albums" in body
          and "connect-src 'self'" in hd["Content-Security-Policy"], body[-800:])
    check("Like: Stand ohne Like", like("tok1aaaa", va) == (200, {"likes": 0, "liked": False}))
    check("Like: setzen, doppelt zählt nicht, zweiter Besucher zählt",
          like("tok1aaaa", va, True) == (200, {"likes": 1, "liked": True}) and like("tok1aaaa", va, True) == (200, {"likes": 1, "liked": True})
          and like("tok1aaaa", vb, True) == (200, {"likes": 2, "liked": True}) and like("tok1aaaa", va) == (200, {"likes": 2, "liked": True}))
    check("Like: zurücknehmen", like("tok1aaaa", vb, False) == (200, {"likes": 1, "liked": False}))
    check("Like: ungültige Kennung oder Angabe abgelehnt, unbekannter Code 404",
          like("tok1aaaa", "kurz", True)[0] == 400 and like("tok1aaaa", va, "ja")[0] == 400 and like("unbekannt9", va)[0] == 404)
    lk_ov = json.load(open(os.path.join(data, "link_likes.json"), encoding="utf-8")).get("code:tok1aaaa", {})
    check("Like: nur Hash gespeichert, gesetzte Likes pro Tag", lk_ov.get("likes") == 1 and va not in json.dumps(lk_ov)
          and len(lk_ov.get("likers", [])) == 1 and sum(lk_ov.get("days", {}).values()) == 2, lk_ov)
    lk_log = [e for e in call("GET", "/api/protocol")["entries"] if e.get("who") == "Besucher"]
    check("Like: Protokoll mit Wer «Besucher»", any(e["what"].startswith("Like gesetzt: Übersicht für") for e in lk_log)
          and any(e["what"].startswith("Like zurückgenommen: Übersicht für") for e in lk_log), lk_log[:3])
    check("Like: Übersicht zeigt die Zahl, Linkübersicht zählt die Likes",
          'data-n="1"' in pub("/s/tok1aaaa")[1] and any(o["code"] == "tok1aaaa" and o["likes"] == 1 for o in call("GET", "/api/links")["overviews"]))
    sf = call("POST", "/api/settings", {"pageFooter": {"made_with_text": "Familie <Test>", "made_with_url": "https://example.test/", "copyright": "R & H"}})
    ft = pub("/s/tok1aaaa")[1]
    check("Fusszeile: einstellbar, Text maskiert, Jahr automatisch", sf["pageFooter"]["copyright"] == "R & H"
          and '<a href="https://example.test/" target="_blank" rel="noopener">Familie &lt;Test&gt;</a>' in ft
          and f"© {time.strftime('%Y')} by R &amp; H" in ft, ft[-500:])
    check("Fusszeile: ungültiger Link und zu lang abgelehnt",
          "http" in call_err("POST", "/api/settings", {"pageFooter": {"made_with_text": "x", "made_with_url": "javascript:alert(1)", "copyright": ""}})
          and "120" in call_err("POST", "/api/settings", {"pageFooter": {"made_with_text": "x" * 121, "made_with_url": "", "copyright": ""}}))
    call("POST", "/api/settings", {"pageFooter": {"made_with_text": "", "made_with_url": "", "copyright": ""}})
    check("Fusszeile: alles leer = keine Fusszeile", 'class="ft"' not in pub("/s/tok1aaaa")[1])
    call("POST", "/api/settings", {"pageFooter": sf["pageFooterDefault"]})
    en, de_ = pub("/s/tok1aaaa", lang="en-US,en;q=0.9")[1], pub("/s/tok1aaaa", lang="de-CH,de;q=0.9")[1]
    check("Like und Fusszeile nach Accept-Language (Entscheid 81), übriger Inhalt deutsch",
          'title="Like" aria-label="Like" data-l0="Like" data-l1="You like this, {n} like in total"' in en and "Made with Immich Smart Albums" in en
          and "Alben durchsuchen" in en and 'title="Gefällt mir"' in de_ and "Erstellt mit Immich Smart Albums" in de_
          and "data-ln=\"Dir gefällt das, zusammen {n} Likes\"" in de_, en[-900:])
    check("Dunkler Modus (Entscheid 82): startet hell ohne System-Vorgabe, Knopf DE/EN, Werte wie Puzzle",
          "prefers-color-scheme" not in body and "dataset.theme=t==='dark'?'dark':'light'" in body
          and 'id="tm" type="button" title="Dunkel" aria-label="Dunkel" data-d="Dunkel" data-l="Hell"' in body
          and 'title="Dark" aria-label="Dark" data-d="Dark" data-l="Light"' in en
          and "--bg:#16191b" in body and "--bar:rgba(20,22,24,.6)" in body and "--edge:rgba(255,255,255,.3)" in body
          and "--ftl:#ccc" in body and ".ft{font-size:12px;color:#aaa" in body
          and body.index('id="tm"') < body.index('id="lk"'), body[:1500])
    check("Übersicht: Alben des Codes, absteigend", st == 200 and body.index("Ferien 2020") < body.index("Anna")
          and "https://links.example.test/s/tok1aaaa-anna" in body and "/s/tok1aaaa-ferien\"" in body
          and "Grosses" not in body and "noindex" in hd["X-Robots-Tag"] and "default-src 'none'" in hd["Content-Security-Policy"], body)
    shas = [base64.b64encode(hashlib.sha256(js.split("</script>")[0].encode()).digest()).decode()
            for js in body.split("<script>")[1:]]
    check("Übersicht: Suche, Ansicht, Hell/Dunkel, Titelbilder, Skripte per CSP-Hash erlaubt",
          'id="q"' in body and 'id="vb"' in body and 'id="tm"' in body and "/thumbnail?slug=tok1aaaa-" in body
          and " Elemente<" in body and 'data-k="t" data-s="desc"' in body and len(shas) == 3
          and all(f"'sha256-{s}'" in hd["Content-Security-Policy"] for s in shas)
          and "img-src https://links.example.test" in hd["Content-Security-Policy"], hd["Content-Security-Policy"])
    check("Übersicht: Anzahl und Zeitraum aus /albums (in /shared-links fehlen sie)",
          "Mai 2020 – Juni 2024" in body and ">01.05.2020<" in body and ">02.06.2024<" in body
          and re.search(r">[1-9][\d']* Elemente?<", body), body)
    html_src = open(os.path.join(HERE, "..", "app", "index.html"), encoding="utf-8").read()
    fns = re.findall(r"\bfunction (\w+)\(", html_src)
    check("Oberfläche: Kopfzeile mit Marke links, Profil (Hell/Dunkel, Sprache) rechts, Boxen links, Panel rechts",
          html_src.index('<header class="top">') < html_src.index('class="brandText"><h1>Smart Albums</h1>') < html_src.index('id="profile"') < html_src.index('</header>')
          and 'id="left"' in html_src and 'id="viewPanel"' in html_src and 'id="themeBtn"' not in html_src and "data-theme" in html_src)
    # profile.js ist 1:1 aus Mosaik übernommen (Vorlage für alle Marken). Liegt Mosaik daneben, müssen sie gleich sein (Zeilenenden egal)
    def _read(path):
        with open(path, encoding="utf-8") as f:
            return f.read().replace(chr(13) + chr(10), chr(10))
    mosaik_profile = os.path.join(HERE, "..", "..", "immich-mosaik", "app", "profile.js")
    if os.path.isfile(mosaik_profile):
        check("profile.js gleich wie in Mosaik", _read(os.path.join(HERE, "..", "app", "profile.js")) == _read(mosaik_profile))
    else:
        print("SKIP profile.js gleich wie in Mosaik (immich-mosaik liegt nicht daneben)")
    # family.py ebenso Byte für Byte aus Mosaik (Register, Familien-Login, Anmeldesperre); die eigene id setzt app.py
    mosaik_family = os.path.join(HERE, "..", "..", "immich-mosaik", "app", "family.py")
    if os.path.isfile(mosaik_family):
        check("family.py gleich wie in Mosaik", _read(os.path.join(HERE, "..", "app", "family.py")) == _read(mosaik_family))
    else:
        print("SKIP family.py gleich wie in Mosaik (immich-mosaik liegt nicht daneben)")
    # profile.js fällt nicht auf einen Markennamen zurück: jeder Profil-Platz nennt Buchstabe und Dienst selbst
    slots = []
    for name in sorted(os.listdir(os.path.join(HERE, "..", "app"))):
        if name.endswith(".html"):
            slots += re.findall(r'<span id="profile"[^>]*>', _read(os.path.join(HERE, "..", "app", name)))
    check("Profil-Plätze mit data-letter, data-service und data-logout=/logout", slots and all(
        re.search(r'data-letter="\w"', x) and 'data-service="Smart Albums"' in x and 'data-logout="/logout"' in x for x in slots), slots)
    check("Oberfläche: Box «Protokoll» unter «Einstellungen» (Entscheid 112b), Panel Wann/Wer/Was, Filter, CSV",
          html_src.index('id="box_einstellungen"') < html_src.index('id="box_protokoll"')  # Entscheid 112b: Gruppe System
          and "protokoll:['protokoll','tLog','Protokoll']" in html_src and "[['when','Wann'],['who','Wer'],['what','Was']]" in html_src
          and "Alle Personen" in html_src and "/api/protocol.csv" in html_src)
    check("Oberfläche: Widerrufen nur mit Aktion revoke", "can('revoke')" in html_src and "/revoke`" in html_src)
    check("Oberfläche: Events nur noch als Link auf die eigene Verwaltung", 'id="ev"' not in html_src and "/api/events" not in html_src and "evRender" not in html_src
          and 'href="{{EVENTS_ADMIN_URL}}" target="_blank" rel="noopener"' in html_src)
    ui = web("GET", "/", cookie=COOKIE)[1]
    _feat = re.search(r'<body data-features="([^"]*)">', ui)
    check("Schalter: Seite bekommt die Schalter als data-features, Oberfläche blendet Events, Familie und «Aus Ordnern» aus",
          bool(_feat) and json.loads(html.unescape(_feat.group(1)))["family"] is True and "function featApply()" in html_src
          and "$('box_events').hidden=!FEAT.events" in html_src and "$('setOpenSec').hidden=!FEAT.family" in html_src
          and "$('acDir').hidden=!FEAT.trigger" in html_src and "if(!FEAT.trigger)return;" in html_src, _feat and _feat.group(1))
    check("Oberfläche: Link «Events» führt auf EVENTS_ADMIN_URL, Platzhalter ersetzt", '<a class="paneBtn" href="https://events.example.test" target="_blank" rel="noopener"' in ui and "{{EVENTS_ADMIN_URL}}" not in ui)
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/smart-icon.png") as resp:  # Ohne Anmeldung: auch die Anmeldeseite zeigt das Symbol
        ico, ico_type = resp.read(), resp.headers["Content-Type"]
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/favicon.ico") as resp:
        ico2 = resp.read()
    check("Oberfläche: Tab-Symbol als PNG, auch ohne Anmeldung", ico_type == "image/png" and ico[:4] == bytes([137, 80, 78, 71]) and ico2 == ico)
    brand = {}
    for name in ("/favicon.svg", "/brand/icon-smart-light.svg", "/brand/icon-smart-dark.svg", "/brand/smart-logo-light.svg",
                 "/brand/smart-logo-dark.svg", "/brand/favicon-smart.png", "/brand/apple-touch-icon-smart.png", "/brand/og-smart.png"):
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}{name}") as resp:  # Ohne Anmeldung
            brand[name] = (resp.status, resp.headers["Content-Type"], resp.read())
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{PORT}/brand/../app.py")
        brand_bad = 200
    except urllib.error.HTTPError as e:
        brand_bad = e.code
    login_html = web("GET", "/login")[1]
    head = ('<link rel="icon" type="image/svg+xml" href="/favicon.svg">', 'href="/brand/favicon-smart.png"', 'href="/brand/apple-touch-icon-smart.png"')
    check("Marke S51: Icon B im Familienblau, Favicon SVG/PNG und Touch-Icon in Verwaltung und Anmeldung, nur bekannte Dateien",
          all(v[0] == 200 for v in brand.values()) and b"#2f6f8f" in brand["/favicon.svg"][2] and b"#6db3d6" in brand["/favicon.svg"][2]
          and brand["/brand/og-smart.png"][1] == "image/png" and brand["/favicon.svg"][1] == "image/svg+xml" and brand_bad in (400, 404)
          and all(h in ui and h in login_html for h in head) and "<title>Smart Albums</title>" in ui
          and "--acc:#2f6f8f" in ui and "--acc:#6db3d6" in ui and "#4250af" not in ui and "#4250af" not in login_html
          and "Share your moments" in ui and "/brand/icon-smart-light.svg" in ui and "favicon-144" not in ui, brand_bad)
    check("Marke S51: Anmeldung mit Bildmarke, Kicker, Untertitel und Link-Vorschau og-smart.png",
          "/brand/smart-logo-light.svg" in login_html and '<p class="kicker">Smart Albums</p>' in login_html
          and '<p class="tagline">Share your moments</p>' in login_html and "/brand/og-smart.png" in login_html
          and 'og:title" content="Smart Albums"' in login_html and "<!--OG-->" not in login_html)
    # --- Familien-Umschalter (Entscheid 21) ---------------------------------------------
    fam_file = os.path.join(data, "family.json")
    fam_none = call("GET", "/api/family")
    fam_anon = web("GET", "/api/family")[0]
    with open(fam_file, "w", encoding="utf-8") as f:
        f.write("{kaputt")
    fam_broken = call("GET", "/api/family")
    with open(fam_file, "w", encoding="utf-8") as f:
        json.dump([{"id": "smart", "name": "Immich Smart Albums", "url": "https://smartalbum.example.test/", "new_path": "/#neu"}], f)
    fam_alone = call("GET", "/api/family")
    with open(fam_file, "w", encoding="utf-8") as f:
        json.dump([{"id": "mosaik", "name": "Immich Mosaik", "claim": " Photo mosaics from your Immich library ", "url": "https://mosaik.example.test", "new_path": "/"},
                   {"id": "smart", "name": "Immich Smart Albums", "url": "https://smartalbum.example.test/", "new_path": "/#neu"},
                   {"id": "reels", "name": "Immich Reels", "url": "https://reels.example.test", "enabled": False},
                   {"id": "Böse", "name": "x", "url": "https://x.example.test"},
                   {"id": "evil", "name": "x", "url": "javascript:alert(1)"},
                   {"id": "weg", "name": "x", "url": "https://weg.example.test", "new_path": "//fremd.example.test"}], f)
    fam = call("GET", "/api/family")
    os.remove(fam_file)
    check("Familie: /api/family nur angemeldet; ohne, kaputte oder nur eigene family.json leer; ungültige und abgeschaltete Einträge fehlen",
          fam_anon in (302, 401) and fam_none == fam_broken == fam_alone == {"self": "smart", "services": [], "openMode": "same"}
          and [s["id"] for s in fam["services"]] == ["mosaik", "smart"] and fam["self"] == "smart"
          and fam["services"][1] == {"id": "smart", "name": "Immich Smart Albums", "claim": "Share your moments", "url": "https://smartalbum.example.test", "new_path": "/#neu",
                                     "version": fam["services"][1].get("version"), "status": "ok"} and re.fullmatch(r"\d+\.\d+\.\d+", str(fam["services"][1].get("version")))  # eigene Version ohne HTTP (Entscheid 53, 1.0.129)
          and fam["services"][0]["claim"] == "Photo mosaics from your Immich library",
          (fam_anon, fam))
    check("Familie: Versionen im Panel «Andere Dienste» (Entscheid 53, 1.0.129): famVer neben dem Namen, Tooltip, einmal nachladen",
          ".famVer{margin-left:6px;color:var(--muted);font-size:12px" in html_src and "ver.className='famVer'" in html_src
          and "ver.title=`Version ${s.version}`" in html_src and "if(FAMILY.versionsPending&&!retry)setTimeout(()=>loadFamily(true),2000)" in html_src)
    check("Über: Familien-Dienste mit Statuspunkt im eigenen Abschnitt «Dienste» (Entscheid 65, Roger 25.11.2026): eigener Dienst grün ohne «(diese App)», ok grün, down rot, ohne Status grau",
          '<div id="abFamT" hidden><h3 class="abSec">Dienste</h3><table class="aboutTable"><tbody id="abFam">' in html_src and "(diese App)" not in html_src and "function abFam(){" in html_src and "const own=x.id===f.self,st=own?'ok':x.status" in html_src
          and "{ok:'connected',down:'error'}[st]||'unknown'" in html_src and ".immichDot.dot-unknown{background:#9ca3af}" in html_src
          and "if(VIEW==='about')abFam();" in html_src and "clShow();loadFamily()}" in html_src)
    check("Schritt-Fussleiste (Entscheid 64, 1.0.130): ‹ Vorheriger | Nächster › | Fertig in Suche/Treffer/Album wählen und Was teilen?/Für wen und wie?, Handy « » 52 px",
          "function stepNav(bd,prev,next){" in html_src and "function stepGo(bl,fn,back){" in html_src
          and "stepNav(b,null,['Treffer',sqToHits,!state.rule.items.length])" in html_src
          and "stepNav(b,['Suche',()=>CB.close(CB.level('treffer'))],['Album wählen',sqTarget])" in html_src
          and "stepNav(b,['Treffer',()=>CB.close(CB.level('ziel'))],null)" in html_src
          and "stepNav(LB.body('how'),['Was teilen?',()=>LB.close(LB.level('how'))],null);nwNav();" in html_src
          and ",!NW.target])}" in html_src and "if(!keep)NW.sel=new Set();" in html_src
          and ".stepRow>.stepPrev,.stepRow>.stepNext{flex:0 0 52px" in html_src and "prefers-reduced-motion:reduce" in html_src)
    check("Entscheide 67–77 (1.0.131): Fertig ohne Akzent, Zuletzt öffnet, Startkarte, Gültig ab/bis, Über-Zustand, Einstellungen-Reihenfolge, Schalter, Segment 6 px, CSV",
          "button.paneDone{background:var(--accent)" not in html_src
          and "function hmRecent(){" in html_src and ".slice(0,5)" in html_src and "li.className='hmOpen'" in html_src
          and "()=>{view('alben');abOpen(d.id)}" in html_src and "HMOPEN=l.id;view('links')" in html_src and "if(HMOPEN){const x=HMOPEN;HMOPEN=null;" in html_src
          and 'class="hmStep hmStart" onclick="famNew()"' in html_src and "<b>Jetzt bist du dran</b>" in html_src
          and "<label>Gültig</label>" not in html_src and html_src.count("<label>Gültig bis</label><select id=") == 2
          and "function abSum(im){" in html_src and "abSum(im);clShow();loadFamily()}" in html_src and "j('/api/about').then(r=>{ABOUT=r;abSum(r.immich)})" in html_src
          and html_src.index('id="setOpen"') < html_src.index('id="setMail"') < html_src.index('id="setNtfy"') < html_src.index('<div id="acView"')
          and ">Meldungen aufs Handy (ntfy)</h2>" in html_src
          and 'class="cb"><input type="checkbox" id="gl' not in html_src and '<input type="checkbox" class="sw" role="switch" id="glNoidx">' in html_src
          and ".seg{display:inline-flex;border:1px solid var(--line);border-radius:6px;" in html_src
          and 'onclick="logCsv()" title="Als CSV exportieren">CSV</button>' in html_src and 'placeholder="Suchen: Wann, Wer, Was, Empfänger"' in html_src)
    check("Familie: Box «Was möchtest du heute erstellen?», Panel «Andere Dienste», #neu öffnet «Neues Smart-Album»",
          'id="famBox"' in ui and "Was möchtest du heute erstellen?" in ui and ">Neues Smart-Album</button>" in ui
          and 'id="familyBtn"' in ui and "'Andere Dienste'" in ui and "location.hash==='#neu'" in ui and "/api/family" in ui)
    um = '<script defer src="https://umami.example.test/script.js" data-website-id="{}"'
    check("Umami: Verwaltung und Übersicht mit eigener Website-ID, Übersicht per CSP erlaubt, Album-Klick als Ereignis",
          um.format("id-adm") in ui and "{{UMAMI}}" not in ui and um.format("id-lnk") + ' data-tag="smart-album" data-before-send="saUmami"' in body and "window.saUmami" in body
          and "script-src https://umami.example.test 'sha256-" in hd["Content-Security-Policy"]
          and hd["Content-Security-Policy"].endswith("; connect-src 'self' https://umami.example.test")
          and 'data-umami-event="Album" data-umami-event-album="Ferien 2020"' in body, hd["Content-Security-Policy"])
    ab = call("GET", "/api/about")
    check("About: Version aus der ersten Überschrift des Changelogs, unten links angezeigt",
          re.fullmatch(r"\d+\.\d+\.\d+", ab["version"]) and ab["changelog"][0]["version"] == ab["version"]
          and ab["changelog"][0]["items"] and f"<span translate=\"no\">{ab['version']} · Immich …</span></p>" in ui and f"t.textContent='{ab['version']} · Immich '" in ui and "{{VERSION}}" not in ui, ab)
    _it = [i for c in ab["changelog"] for i in c["items"]]
    check("About: Changelog-Einträge mit Typ NEW/CHG/FIX/LNG, Präfix aus dem Text entfernt (1.0.104, Entscheid 43)",
          all(set(i) == {"type", "text"} and i["type"] in ("", "NEW", "CHG", "FIX", "LNG") for i in _it)
          and ab["changelog"][0]["items"][0]["type"] and not any(re.match(r"`(NEW|CHG|FIX|LNG)`", i["text"]) for i in _it), _it[:3])
    _fs = os.path.join(data, "family-state", "family-settings.json")
    check("Familie: openMode ohne Datei = same, in /api/family und /api/settings (1.0.104, Entscheid 44)",
          call("GET", "/api/family").get("openMode") == "same" and call("GET", "/api/settings").get("openMode") == "same")
    os.makedirs(os.path.dirname(_fs), exist_ok=True)
    _s = call("POST", "/api/settings", {"openMode": "tab"})
    with open(_fs, encoding="utf-8") as _f:
        _fj = json.load(_f)
    check("Familie: openMode speichern schreibt family-settings.json, /api/family liefert ihn (1.0.104)",
          _s.get("openMode") == "tab" and _fj == {"version": 1, "openMode": "tab"}
          and call("GET", "/api/family").get("openMode") == "tab", (_s, _fj))
    _bad = call_err("POST", "/api/settings", {"openMode": "popup"})
    check("Familie: unbekannter openMode -> 400, Datei bleibt (1.0.104)", ": 400 " in _bad
          and json.load(open(_fs, encoding="utf-8"))["openMode"] == "tab", _bad)
    call("POST", "/api/settings", {"openMode": "same"})
    check("Familie: Auswahl in den Einstellungen und Öffnen per window.open (1.0.104)", 'id="setOpenMode"' in ui
          and "FAM_OPEN={tab:'noopener',window:'noopener,popup,width=1280,height=860'}" in ui
          and "e.button||e.ctrlKey||e.metaKey||e.shiftKey||e.altKey" in ui)
    check("About: Immich-Version aus /server/version (1.0.104)", ab["immich"] == {"ok": True, "version": "2.3.1"}, ab.get("immich"))
    check("About: Box «Changelog» mit «>» öffnet rechts das Panel mit Release-Auswahl und Typ-Chips (1.0.104)",
          'id="abLogBox"' in ui and 'onclick="clOpen()"' in ui and "Blades('about')" in ui and 'id="clRel"' in ui
          and "CLT=['NEW','CHG','FIX','LNG']" in ui and 'id="abLog"' not in ui)
    _ab = ui[ui.index('<div id="about"'):ui.index('id="abLogBox"')]
    check("Über einheitlich (Roger 25.11.2026): Box ohne Statuspunkt, Blade ohne Untertitel, Reihenfolge Version, Immich, Dienste, Herkunft, Lizenzen, Changelog",
          'id="sumAb"><span translate="no">' in ui and "· Immich '+(im.ok&&im.version||'–');$('sumAb').replaceChildren(t)" in ui and 'class="aboutName"' not in ui
          and "<th>Erstellt</th>" in _ab and [_ab.index(h) for h in ('>Version</h3>', '>Immich</h3>', '>Dienste</h3>', '>Herkunft</h3>', '>Lizenzen</h3>')]
          == sorted(_ab.index(h) for h in ('>Version</h3>', '>Immich</h3>', '>Dienste</h3>', '>Herkunft</h3>', '>Lizenzen</h3>')))
    _abr = call("GET", "/api/about")
    check("Über: Erstellt mit Datum und Uhrzeit (Entscheid 27), Herkunft «Projekt | Original», Lizenzen Marke + Pillow, kein PhotoPrism-Teil mehr (1.0.139)",
          re.fullmatch(r"\d\d\.\d\d\.\d{4}, \d\d:\d\d", _abr.get("built", "")) is not None and "$('abDate').textContent=r.built||" in ui
          and "<tr><th>Projekt</th><td>Original</td></tr>" in _ab and '<th translate="no">Smart Albums</th><td>Privat</td>' in _ab
          and '<th translate="no">Pillow</th><td translate="no">MIT-CMU</td>' in _ab and "PhotoPrism" not in _ab and "github.com" not in _ab
          and 'id="setPp"' not in ui and "view('migration')" not in ui and "#migration" not in ui and "PhotoPrism" not in ui
          and "txtLink" not in ui, _abr.get("built"))
    check("Textlinks ohne Klasse: Markenfarbe, auch besucht, unterstrichen, Hover 2px, Fokusring (Entscheid 101)",
          '""], [class="hidden"]), a:where(:not([class]), [class=""], [class="hidden"]):visited { color:var(--accent); text-decoration:underline; text-decoration-thickness:1px; text-underline-offset:2px; }' in ui
          and ':hover { text-decoration-thickness:2px; }' in ui and ':focus-visible { outline:2px solid var(--accent); outline-offset:2px; border-radius:2px; }' in ui
          and all(f'{k} a.u{{' in ui and f'{k} a.u:hover{{text-decoration-thickness:2px}}{k} a.u:focus-visible{{outline:2px' in ui for k in ('.abKv .kvLink', '.abUrl'))
          and "color:var(--acc);text-decoration:none}" not in ui)
    check("About: Aufbau wie Mosaik/Face-Timelapse mit Abschnitten Version, Immich, Herkunft, Lizenzen (1.0.105)",
          all(s in ui for s in ('<h3 class="abSec abFirst">Version</h3>', '<h3 class="abSec">Immich</h3>',
                                '<h3 class="abSec">Herkunft</h3>', '<h3 class="abSec">Lizenzen</h3>', 'id="abImRetry"',
                                'class="clBox" id="abLogBox"')) and 'id="abDate"' in ui)
    check("Album-Panel: Link «Album in Immich öffnen» zuoberst in Freigaben und Smart-Alben (1.0.105)",
          "abLink('Immich Album'" in ui and '<dt>Immich Album</dt><dd class="kvLink">' in ui
          and '<dt>Automatisch abgleichen</dt><dd><input type="checkbox" class="sw" role="switch" disabled' in ui
          and '<dt></dt><dd><div class="err box kvBox">' in ui and "abLink('Immich Album',IMMICH+'/albums/'+encodeURIComponent(id))" in ui)
    check("Smart-Album-Panel: «>» bei Fotos öffnet Panel mit den Fotos (1.0.107); Person «+ Teilen» öffnet «Teilen mit…» mit der Person vorgewählt",
          "onclick=\"abPhotos('${d.id}')\">&gt;</button>" in ui and "afOpen(AB,'fotos',fotosT(d.name)" in ui and "/api/album-photos?id=" in ui
          and "onclick=\"nlFix(${codes},['${esc(a.id)}'],RB.level('pshare')+1)\">+ Teilen</button>" in ui and "rcSDl" not in ui)
    check("Bearbeiten nur Metadaten, Formel-Editor eigenes Panel mit Vorschau, Schalter, Eigentümer, Titel zweizeilig (1.0.108)",
          "formPanel(AB,'formel','Selektions-Editor','feForm'" in ui and "function photoPanel(B,key,title,level,fetch,tag,acts,pick,head)" in ui
          and "photoPanel(AB,'vorschau'" in ui and 'id="fEnabled" type="checkbox" class="sw" role="switch"' in ui
          and "input.sw:checked" in ui and "edStep" not in ui and "j('/api/users?owner=1')" in ui
          and "kicker:'Smart-Album'" in ui
          and ui.index('id="cover"') < ui.index('id="fType"') < ui.index('id="fMode"') < ui.index('id="ruleSum"') < ui.index('id="ruleEd"'))
    check("Smart-Album-Panel: Kübel pro Person, «Teilen mit…» unten links (1.0.106)",
          "abDelBtn(d,l,i)" in ui and "async function abUnshare(" in ui and "onclick=\"abShareOpen('${d.albumId}')\">Smart-Album teilen mit…" in ui
          and "function nlOpen(id,B=SB,o={})" in ui and "formClose(NL.B,'nl')" in ui)
    check("Smart-Alben-Liste: Haken und Aktionsleiste mit «Smart-Album löschen» (1.0.106)",
          'id="dAll"' in ui and 'id="dBar"' in ui and "['del','Smart-Album löschen']" in ui and "async function dBulk(" in ui)
    check("Oberfläche: keine Funktion doppelt definiert", len(fns) == len(set(fns)),
          sorted({f for f in fns if fns.count(f) > 1}))
    check("Weiterleitung alter Album-Adresse", [pub(p)[2]["Location"] for p in ("/s/tok1aaaa/ferien", "/s/tok1aaaa/ferien-2020/", "/s/tok1aaaa/anna")]
          == [f"https://links.example.test/s/tok1aaaa-{x}" for x in ("ferien", "ferien-2020", "anna")])
    st, _, hd = pub("/s/t%C3%B6ken12/gross")
    check("Umlaut-Code wird weitergeleitet", st == 302 and hd["Location"].endswith("/s/t%C3%B6ken12-gross"), (st, hd["Location"]))
    # Teilen: Immich-Album direkt einer Person (Code) zuordnen, ohne Export
    fest = call("POST", "/api/albums", {"albumName": "Fest Zürich 2026"}, base=M)["id"]
    sh = call("GET", "/api/share")
    p1 = next(p for p in sh["people"] if p["code"] == "tok1aaaa")
    check("Teilen: Personen und Immich-Alben zur Auswahl", p1["label"] and any(a["id"] == fest for a in sh["albums"])
          and any(a["title"] == "Ferien 2020" and not a["id"] for a in p1["albums"])
          and all("count" in a for a in p1["albums"]) and any(isinstance(a["count"], int) for a in p1["albums"]), sh)
    q1 = call("POST", "/api/share", {"code": "tok1aaaa", "albumId": fest})
    q2 = call("POST", "/api/share", {"code": "tok1aaaa", "albumId": fest})
    check("Teilen: Link <Code>-<album> angelegt, zweites Mal derselbe", q1["new"] and not q2["new"] and q1["url"] == q2["url"]
          and q1["url"].endswith("/s/tok1aaaa-fest-zuerich-2026")
          and len([l for l in mock()["links"] if l["albumId"] == fest]) == 1, (q1, q2))
    check("Teilen: erscheint sofort auf der Übersicht", "/s/tok1aaaa-fest-zuerich-2026\"" in pub("/s/tok1aaaa")[1])
    # Dasselbe Album unter einem zweiten Link: auf der Übersicht nur einmal, beide Links gültig
    call("POST", "/api/shared-links", {"type": "ALBUM", "albumId": fest, "slug": "tok1aaaa-fest-kopie"}, base=M)
    call("GET", "/api/share")  # Link-Zwischenspeicher auffrischen
    ov = pub("/s/tok1aaaa")[1]
    pl = call("GET", "/api/defs")["personLinks"].get(fest, [])
    check("Alben: Karte zeigt die Person einmal, mit Album- und Übersichts-Link", len(pl) == 1 and pl[0]["person"] == p1["label"]
          and pl[0]["url"].endswith("/s/tok1aaaa-fest-kopie") and pl[0]["overview"].endswith("/s/tok1aaaa") and "old" not in pl[0]
          and pl[0]["slugs"] == ["tok1aaaa-fest-kopie", "tok1aaaa-fest-zuerich-2026"], pl)
    check("Übersicht: gleiches Album nur einmal", ov.count(">Fest Zürich 2026<") == 1
          and pub("/s/tok1aaaa/fest-kopie")[0] != 404, ov.count(">Fest Zürich 2026<"))
    call("DELETE", "/api/debug/links/" + next(l["id"] for l in mock()["links"] if l["slug"] == "tok1aaaa-fest-kopie"), base=M)
    check("Teilen: unbekannte Person abgelehnt", "Unbekannte" in call_err("POST", "/api/share", {"code": "xxx", "albumId": fest}))
    call("POST", "/api/recipients", {"code": "tok1aaaa", "name": "Roli"})
    p1 = next(p for p in call("GET", "/api/share")["people"] if p["code"] == "tok1aaaa")
    lid = next(a["id"] for a in p1["albums"] if a["title"] == "Fest Zürich 2026")
    check("Teilen: Name gespeichert", p1["label"] == "Roli" and p1["name"] == "Roli", p1)
    # Download: beim Teilen standardmässig aus, pro Album umschaltbar, bei allen ausschaltbar
    fl = lambda: next(l for l in mock()["links"] if l["slug"] == "tok1aaaa-fest-zuerich-2026")
    fa = lambda p: next(a for a in p["albums"] if a["title"] == "Fest Zürich 2026")
    check("Download: beim Teilen standardmässig aus", fl()["allowDownload"] is False
          and fa(p1)["lid"] == lid and fa(p1)["dl"] is False, fa(p1))
    rd = call("POST", "/api/share/download", {"ids": [lid], "on": True})
    p1 = next(p for p in call("GET", "/api/share")["people"] if p["code"] == "tok1aaaa")
    check("Download: pro Album eingeschaltet, Adresse bleibt", rd["changed"] == 1 and fl()["allowDownload"] is True
          and fa(p1)["dl"] is True, (rd, fl()))
    pl = call("GET", "/api/defs")["personLinks"].get(fest, [])
    check("Smart-Album-Panel: Personen-Link mit Download-Angabe (1.0.97)", len(pl) == 1 and pl[0]["dl"] is True, pl)
    slugs = sorted(str(l["slug"]) for l in mock()["links"])
    for d in call("GET", "/api/defs")["defs"]:
        if d.get("shareLink"):
            call("POST", "/api/share/download", {"ids": [d["shareLink"]["id"]], "on": True})
    check("Download: Zähler über alle Links", call("GET", "/api/share")["links"]["download"] >= 2)
    rd = call("POST", "/api/share/download", {"on": False})
    check("Download bei allen: läuft im Hintergrund", "running" in rd)
    for _ in range(100):
        rd = call("GET", "/api/share/download")
        if not rd["running"]: break
        time.sleep(0.1)
    check("Download: bei allen Links aus, Adressen und Smart-Album-Einstellung nachgeführt",
          rd["changed"] >= 2 and not rd["errors"] and rd["done"] == rd["total"] == rd["changed"] and not any(l.get("allowDownload") for l in mock()["links"])
          and sorted(str(l["slug"]) for l in mock()["links"]) == slugs
          and call("GET", "/api/share")["links"]["download"] == 0
          and not any((d.get("shareLink") or {}).get("allowDownload") for d in call("GET", "/api/defs")["defs"]), rd)
    check("Download: ungültige Link-Liste abgelehnt", "ids" in call_err("POST", "/api/share/download", {"ids": "x", "on": True}))
    check("Teilen: übernommene Links nicht hier entfernbar", "nicht entfernen" in call_err(
        "DELETE", "/api/share/" + next(l["id"] for l in mock()["links"] if l["slug"] == "tok1aaaa-ferien")))
    call("DELETE", "/api/share/" + lid)
    check("Teilen: entfernt", not any(l["albumId"] == fest for l in mock()["links"])
          and "fest-zuerich" not in pub("/s/tok1aaaa")[1])
    # Teilen nach Album: alle Links eines Albums, neuer Link mit/ohne Person, zuweisen, löschen
    sa = lambda: call("GET", f"/api/share/album/{fest}")
    check("Nach Album: noch keine Links", sa()["links"] == [] and sa()["name"] == "Fest Zürich 2026")
    n1 = call("POST", "/api/share/link", {"albumId": fest, "code": "tok1aaaa", "allowDownload": True})
    n2 = call("POST", "/api/share/link", {"albumId": fest})
    ls = sa()["links"]
    check("Nach Album: Link mit Person und Link ohne Person", n1["new"] and n1["url"].endswith("/s/tok1aaaa-fest-zuerich-2026")
          and n2["new"] and "/share/" in n2["url"] and len(ls) == 2 and ls[0]["person"] == "Roli" and ls[0]["dl"]
          and not ls[1]["person"] and not ls[1]["dl"] and not ls[1]["managed"], ls)
    fa_ = next(a for a in call("GET", "/api/share")["albums"] if a["id"] == fest)
    check("Nach Album: Anzahl Links und Download pro Album", fa_["links"] == 2 and fa_["download"] == 1, fa_)
    # Abgelaufener Link (1.0.99): zählt nicht als Link, wird als ungültig gezählt und im Album-Panel markiert
    xl = call("POST", "/api/shared-links", {"type": "ALBUM", "albumId": fest, "allowDownload": True,
                                           "expiresAt": "2001-01-01T00:00:00.000Z"}, base=M)
    fa2 = next(a for a in call("GET", "/api/share")["albums"] if a["id"] == fest)
    xs = next(x for x in sa()["links"] if x["id"] == xl["id"])
    check("Freigaben: Besitzer pro Album (1.0.99)", fa2.get("owner") == "Roger", fa2)
    check("Freigaben: abgelaufener Link nicht gezählt, als ungültig markiert (1.0.99)",
          fa2["links"] == 2 and fa2["download"] == 1 and fa2["invalid"] == 1 and xs["expired"]
          and not any(x["expired"] for x in sa()["links"] if x["id"] != xl["id"]), (fa2, xs))
    call("DELETE", "/api/shared-links/" + xl["id"], base=M)
    # Sammelaktionen (1.0.100): Download und Gültigkeit für alle Links der ausgewählten Alben
    rb = call("POST", "/api/share/bulk", {"albums": [fest], "action": "download", "on": False})
    for _ in range(100):
        if not rb["running"]: break
        time.sleep(0.1)
        rb = call("GET", "/api/share/download")
    check("Sammelaktion: Download aus bei allen Links des Albums (1.0.100)",
          rb["changed"] == 1 and not any(x["dl"] for x in sa()["links"]), (rb, sa()["links"]))
    fest_name = next(a["name"] for a in call("GET", "/api/share")["albums"] if a["id"] == fest)
    pw = [e["what"] for e in call("GET", "/api/protocol")["entries"]]
    check("Sammelaktion: Protokoll pro Album und Zusammenfassung mit Album (1.0.101)",
          f"Download gesperrt: '{fest_name}' (1 Link)" in pw
          and any(w.startswith("Download gesperrt bei 1 Links in 1 Alben: ") and f"'{fest_name}'" in w for w in pw), pw[-5:])
    re_ = call("POST", "/api/share/bulk", {"albums": [fest], "action": "expiry", "days": 30})
    check("Sammelaktion: Gültigkeit verlängert (1.0.100)", re_["changed"] == 2 and all(x["expires"] for x in sa()["links"]), re_)
    check("Sammelaktion: Gültigkeit im Protokoll mit Album (1.0.101)",
          any(e["what"] == f"Gültigkeit bei 2 Links um 30 Tage verlängert: '{fest_name}'" for e in call("GET", "/api/protocol")["entries"]))
    call("POST", "/api/share/bulk", {"albums": [fest], "action": "expiry", "days": None})
    check("Sammelaktion: unbegrenzt, falsche Eingaben abgelehnt (1.0.100)", not any(x["expires"] for x in sa()["links"])
          and "albums" in call_err("POST", "/api/share/bulk", {"albums": [], "action": "download"})
          and "action" in call_err("POST", "/api/share/bulk", {"albums": [fest], "action": "x"}))
    # Quellen (1.0.143, TQ5): Library aus dem Pfad der Fotos, «gemischt» bei mehreren, Zwischenspeicher nach Stand des Albums
    def lib_path(i): return f"/mnt/library/{['2024-06 Ferien Tessin', '2023-01 Skiferien', 'Familie'][i % 3]}/Tag {i % 4}/IMG_{i}.jpg"
    for i in (2481, 2482, 2483):
        call("POST", "/api/debug/asset", {"asset": f"a{i}", "originalPath": f"/mnt/petra/2019/IMG_{i}.jpg"}, base=M)
    alb_pe = call("POST", "/api/albums", {"albumName": "Petra Ferien"}, base=M)["id"]
    alb_mx = call("POST", "/api/albums", {"albumName": "Gemischt Weihnachten"}, base=M)["id"]
    call("PUT", f"/api/albums/{alb_pe}/assets", {"ids": ["a2481", "a2482"]}, base=M)
    call("PUT", f"/api/albums/{alb_mx}/assets", {"ids": ["a2483", "a2480", "a2479"]}, base=M)

    def src_wait():
        for _ in range(200):
            r = call("GET", "/api/sources")
            if not r["running"] and alb_pe in r["albums"] and alb_mx in r["albums"]:
                return r
            time.sleep(0.1)
        return r
    sr = src_wait()
    check("Quellen: Libraries + Hochgeladen, Petra allein, gemischt mit Fotos und Hochgeladen (1.0.144)",
          [x["id"] for x in sr["sources"]] == ["lib-main", "lib-events", "lib-petra", "upload"]
          and sr["albums"][alb_pe] == ["lib-petra"] and sr["albums"][alb_mx] == ["lib-main", "lib-petra", "upload"]
          and not sr["errors"], sr)
    sh_src = call("GET", "/api/share")
    check("Quellen: in Alben teilen pro Album und als Liste, Schalter in data-features (1.0.144)",
          next(a for a in sh_src["albums"] if a["id"] == alb_pe).get("sources") == ["lib-petra"]
          and len(sh_src["sources"]) == 4 and "&quot;sources&quot;: true" in web("GET", "/", cookie=COOKIE)[1], sh_src["sources"])
    cache = json.load(open(os.path.join(data, "album_sources.json"), encoding="utf-8"))
    call("PUT", f"/api/albums/{alb_pe}/assets", {"ids": ["a2470"]}, base=M)
    sr2 = src_wait()
    check("Quellen: im Zwischenspeicher, geändertes Album neu berechnet (1.0.144)",
          cache["albums"][alb_mx]["s"] == ["lib-main", "lib-petra", "upload"] and sr2["albums"][alb_pe] == ["lib-main", "lib-petra"], sr2["albums"].get(alb_pe))
    check("Quellen: schneller Weg, pro Library eine Frage mit size 1 (1.0.144)", call("GET", "/api/debug", base=M)["libraryIdSearches"] > 0)
    call("POST", "/api/debug/library-filter", {"on": False}, base=M)  # Immich ohne Filter libraryId: Treffer passen nicht zum Pfad
    call("PUT", f"/api/albums/{alb_pe}/assets", {"ids": ["a2472"]}, base=M)
    sr3 = src_wait()
    call("POST", "/api/debug/library-filter", {"on": True}, base=M)
    check("Quellen: ohne Filter libraryId der langsame Weg, gleiches Ergebnis (1.0.144)",
          sr3["albums"][alb_pe] == ["lib-main", "lib-petra"] and sr3["albums"][alb_mx] == ["lib-main", "lib-petra", "upload"] and not sr3["errors"], sr3)
    # Tag-Verwaltung (1.0.144, TQ1–TQ4): Baum, Zählen, Anlegen/Umbenennen/Farbe/Löschen, Setzen/Entfernen ohne Doppelte
    def tag_job_wait(r):
        for _ in range(200):
            if not r["running"]: return r
            time.sleep(0.1)
            r = call("GET", "/api/tags/job")
        return r

    def tags_wait():
        for _ in range(200):
            r = call("GET", "/api/tags")
            if not r["counting"] and all(t["count"] is not None for t in r["tags"]): return r
            time.sleep(0.1)
        return r
    tq = call("POST", "/api/tags", {"name": " Quelle / Petra ", "color": "#AA3366"})
    tg = {t["value"]: t for t in tags_wait()["tags"]}
    check("Tags: «Quelle/Petra» mit Eltern angelegt, Farbe, Anzahl 0, schreibbar (1.0.144)",
          tq["value"] == "Quelle/Petra" and tg["Quelle/Petra"]["parent"] == tg["Quelle"]["id"] and tg["Quelle/Petra"]["color"] == "#aa3366"
          and tg["Quelle/Petra"]["name"] == "Petra" and tg["Quelle/Petra"]["count"] == 0 and call("GET", "/api/tags")["write"], tg)
    check("Tags: doppelter Name und leerer Teil abgelehnt (1.0.144)",
          "400" in call_err("POST", "/api/tags", {"name": "quelle/petra"}) and "400" in call_err("POST", "/api/tags", {"name": "Quelle//X"})
          and "400" in call_err("POST", "/api/tags", {"name": "X", "color": "rot"}))
    tp = tq["id"]
    call("POST", "/api/debug/tags", {"reset": True}, base=M)
    d1 = tag_job_wait(call("POST", f"/api/tags/{tp}/apply", {"mode": "set", "albums": [alb_pe], "dry": True}))
    check("Tags: Zusammenfassung zuerst, schreibt nichts (1.0.144)",
          d1["photos"] == 4 and d1["have"] == 0 and d1["total"] == 4 and d1["changed"] == 0 and not mock()["tagCalls"], d1)
    s1 = tag_job_wait(call("POST", f"/api/tags/{tp}/apply", {"mode": "set", "albums": [alb_pe]}))
    s2 = tag_job_wait(call("POST", f"/api/tags/{tp}/apply", {"mode": "set", "albums": [alb_pe, alb_mx]}))
    tcalls = mock()["tagCalls"]
    check("Tags: an Alben gesetzt, zweites Mal nur die neuen Fotos (1.0.144)",
          s1["changed"] == 4 and s2["photos"] == 7 and s2["have"] == 4 and s2["changed"] == 3
          and tcalls == [["PUT", tp, 4], ["PUT", tp, 3]] and not s2["errors"], (s1, s2, tcalls))
    check("Tags: Auftrag meldet Start und Ende, damit die Kachel ihn nach dem Zurückkommen zeigt (1.0.146)",
          s2["started"] and s2["finished"] and s2["finished"] >= s2["started"] and s2["where"] == "2 Alben"
          and call("GET", "/api/tags/job")["finished"] == s2["finished"], s2)
    tg = {t["value"]: t for t in tags_wait()["tags"]}
    check("Tags: neu gezählt, Eltern-Tag zählt die Fotos des Unter-Tags mit (1.0.144)",
          tg["Quelle/Petra"]["count"] == 7 and tg["Quelle"]["count"] == 7, tg)
    # Fotos eines Tags und Angaben zum Foto (1.0.144)
    tph = call("GET", f"/api/tags/{tp}/photos")
    tpar = call("GET", f"/api/tags/{tg['Quelle']['id']}/photos")
    fi = call("GET", "/api/assets/a2481/info")
    check("Tags: Fotos des Tags, Eltern-Tag mit den Fotos der Unter-Tags (1.0.144)",
          set(tph["ids"]) == set(mock()["tags"][tp]["assets"]) and len(tph["ids"]) >= 6 and set(tpar["ids"]) == set(tph["ids"])
          and tph["next"] is None and "400" in call_err("GET", "/api/tags/x%20y/photos"), (tph, tpar))
    check("Foto-Angaben: Datei, Quelle, Tags, Alben (1.0.144)",
          fi["id"] == "a2481" and fi["name"] == "IMG_a2481.jpg" and fi["path"] == "/mnt/petra/2019/IMG_2481.jpg" and fi["source"] == "Petra"
          and [t["value"] for t in fi["tags"]] == ["Quelle/Petra"] and fi["tags"][0]["color"] == "#aa3366"
          and "Petra Ferien" in [a["name"] for a in fi["albums"]] and "Gemischt Weihnachten" not in [a["name"] for a in fi["albums"]]
          and fi["people"] == [] and "400" in call_err("GET", "/api/assets/x%20y/info") and "502" in call_err("GET", "/api/assets/gibts-nicht/info"), fi)
    before = set(mock()["tags"][tp]["assets"])
    r1 = tag_job_wait(call("POST", f"/api/tags/{tp}/apply", {"mode": "remove", "source": "lib-petra"}))
    after = set(mock()["tags"][tp]["assets"])
    check("Tags: bei einer Quelle entfernt, nur deren Fotos (1.0.144)",
          r1["changed"] == len(before) - len(after) and 0 < len(after) < len(before) and after <= before
          and r1["have"] == r1["total"] == r1["changed"], (r1, before, after))
    check("Tags: Ziel fehlt, falscher Modus, unbekannte Quelle, unbekannter Tag abgelehnt (1.0.144)",
          "400" in call_err("POST", f"/api/tags/{tp}/apply", {"mode": "set"}) and "400" in call_err("POST", f"/api/tags/{tp}/apply", {"mode": "x", "albums": [alb_pe]})
          and "404" in call_err("POST", f"/api/tags/{tp}/apply", {"mode": "set", "source": "gibts-nicht"})
          and "404" in call_err("PUT", "/api/tags/gibts-nicht", {"color": ""}))
    u1 = call("PUT", f"/api/tags/{tp}", {"name": "Petra S", "color": ""})
    tg = {t["value"]: t for t in call("GET", "/api/tags")["tags"]}
    call("POST", "/api/debug/tags", {"noRename": True}, base=M)
    u_err = call_err("PUT", f"/api/tags/{tp}", {"name": "Petra"})
    call("POST", "/api/debug/tags", {"noRename": False}, base=M)
    check("Tags: Umbenennen nur letzter Teil, Farbe weg; Immich ohne Umbenennen gibt klaren Fehler (1.0.144)",
          u1["value"] == "Quelle/Petra S" and "Quelle/Petra S" in tg and not tg["Quelle/Petra S"]["color"]
          and "400" in call_err("PUT", f"/api/tags/{tp}", {"name": "a/b"}) and "nicht umbenennen" in u_err, (u1, u_err))
    dq = call("DELETE", f"/api/tags/{tg['Quelle']['id']}")
    tq_log = [e["what"] for e in call("GET", "/api/protocol")["entries"]]
    check("Tags: Löschen nimmt die Unter-Tags mit, alles im Protokoll (1.0.144)",
          dq["subs"] == ["Quelle/Petra S"] and not any(t["value"].startswith("Quelle") for t in call("GET", "/api/tags")["tags"])
          and any("«Quelle/Petra» angelegt" in w for w in tq_log) and any("an 1 Album gesetzt: 4 Fotos" in w for w in tq_log)
          and any("bei Quelle «Petra» entfernt" in w for w in tq_log) and any("umbenannt in «Quelle/Petra S»" in w for w in tq_log)
          and any("Tag «Quelle» gelöscht" in w and "1 Unter-Tags" in w for w in tq_log), tq_log[:8])
    call("POST", "/api/debug/tags", {"deny": True}, base=M)
    t_deny = call_err("GET", "/api/tags")
    call("POST", "/api/debug/tags", {"deny": False}, base=M)
    check("Tags: Key ohne tag.read gibt 403, nach «Neu laden» wieder da (1.0.144)",
          "403" in t_deny and "tag.read" in t_deny and "tags" in call("GET", "/api/tags?fresh=1"), t_deny)
    pg_tags = web("GET", "/", cookie=COOKIE)[1]
    check("Tags: Kachel, Ansicht, Farbwähler und Sammelaktion in der Seite, Schalter an (1.0.144)",
          'id="box_tags"' in pg_tags and 'id="tagsV"' in pg_tags and "function tgPicker" in pg_tags and "['tagset','Tag setzen …']" in pg_tags
          and '&quot;tags&quot;: true' in pg_tags.replace('"tags": true', '&quot;tags&quot;: true'))
    # Smart-Tags (1.0.145, Version C): Regel → Tag mit Job, Sperrliste, Tag ändern, Kreis-Prüfung, Ziel Tag in der Suche
    def strule_wait(rid):
        for _ in range(300):
            st = call("GET", "/api/tag-rules")
            r = next((x for x in st["rules"] if x["id"] == rid), None)
            if r and not r["running"] and r["lastRun"]: return r
            time.sleep(0.1)
        return r
    st_t = call("POST", "/api/tags", {"name": "Smart/Petra"})["id"]
    st_t2 = call("POST", "/api/tags", {"name": "Smart/Zwei"})["id"]
    pe_assets = set(next(a for a in mock()["albums"] if a["id"] == alb_pe)["assets"])
    sr = call("POST", "/api/tag-rules", {"name": "Petra-Album", "tagId": st_t, "rule": {"op": "and", "items": [{"album": alb_pe}]}})
    sr1 = strule_wait(sr["id"])
    check("Smart-Tags: Regel «Album → Tag» taggt beim Speichern alle Fotos des Albums (1.0.145)",
          set(mock()["tags"][st_t]["assets"]) == pe_assets and sr1["lastAdded"] == len(pe_assets) and not sr1["lastError"]
          and sr1["tagValue"] == "Smart/Petra", (sr1, pe_assets))
    one = sorted(pe_assets)[0]
    rt = call("POST", "/api/assets/retag", {"ids": [one], "remove": [st_t]})
    call("POST", f"/api/tag-rules/{sr['id']}/run")
    time.sleep(0.3)
    sr2 = strule_wait(sr["id"])
    bl = call("GET", f"/api/tag-rules/{sr['id']}/blocked")
    check("Smart-Tags: «Tag ändern» entfernt und sperrt, der nächste Lauf taggt das Foto nicht wieder (C4a)",
          rt["blocked"] == 1 and one not in mock()["tags"][st_t]["assets"] and sr2["blockedCount"] == 1 and sr2["lastAdded"] == 0
          and bl["ids"] == [one] and bl["count"] == 1, (rt, sr2, bl))
    pv = call("POST", "/api/tag-rules/preview", {"id": sr["id"], "tagId": st_t, "rule": {"op": "and", "items": [{"album": alb_pe}]}})
    check("Smart-Tags: Vorschau zählt Treffer, schon getaggt, gesperrt, neu (1.0.145)",
          pv["count"] == len(pe_assets) and pv["have"] == len(pe_assets) - 1 and pv["blocked"] == 1 and pv["new"] == 0
          and pv["inBlocked"] == [one], pv)
    call("POST", f"/api/tag-rules/{sr['id']}/unblock", {"ids": [one]})
    time.sleep(0.3)
    sr3 = strule_wait(sr["id"])
    check("Smart-Tags: «Wieder zulassen» taggt das Foto wieder (1.0.145)",
          one in mock()["tags"][st_t]["assets"] and sr3["blockedCount"] == 0, sr3)
    rt2 = call("POST", "/api/assets/retag", {"ids": [one], "remove": [st_t], "block": False})
    call("POST", f"/api/tag-rules/{sr['id']}/run")
    time.sleep(0.3)
    strule_wait(sr["id"])
    check("Smart-Tags: «nicht wieder taggen» abgewählt: der nächste Lauf taggt es wieder (1.0.145)",
          rt2["blocked"] == 0 and one in mock()["tags"][st_t]["assets"], rt2)
    self_err = call_err("POST", "/api/tag-rules", {"tagId": st_t, "rule": {"op": "and", "items": [{"tag": st_t}]}})
    sz = call("POST", "/api/tag-rules", {"name": "Zwei", "tagId": st_t2, "rule": {"op": "and", "items": [{"tag": st_t}]}, "run": False})
    ring = call_err("PUT", f"/api/tag-rules/{sr['id']}", {"name": "Petra-Album", "tagId": st_t, "rule": {"op": "and", "items": [{"tag": st_t2}]}})
    order_ok = [r["id"] for r in call("GET", "/api/tag-rules")["rules"]] == [sr["id"], sz["id"]]
    check("Smart-Tags: eigener Ziel-Tag und Kreis A → B → A abgelehnt (1.0.145)",
          "400" in self_err and "Ziel-Tag" in self_err and "400" in ring and "Kreis" in ring and order_ok, (self_err, ring))
    miss = call_err("POST", "/api/tag-rules", {"tagId": st_t2, "rule": {"op": "and", "items": [{"album": "00000000-0000-4000-8000-000000000000"}]}})
    check("Smart-Tags: fehlendes Album beim Speichern abgelehnt (C1a)", "400" in miss and "Album fehlt" in miss, miss)
    js2 = {x["key"]: x for x in call("GET", "/api/jobs")["jobs"]}
    check("Smart-Tags: Job in der Kachel «Jobs», Takt wie der Abgleich (1.0.145)",
          js2["smarttags"]["every"] == 999 and js2["smarttags"]["last"] is not None, js2.get("smarttags"))
    # Ziel «Tag» in «Album aus Suche» (C2)
    spv = call("POST", "/api/search-album/preview", {"rule": {"op": "and", "items": [{"album": alb_pe}]}, "tag": st_t2})
    srun = call("POST", "/api/search-album/run", {"rule": {"op": "and", "items": [{"album": alb_pe}]}, "tag": st_t2, "exclude": [one]})
    got = set(mock()["tags"][st_t2]["assets"])
    sundo = call("POST", "/api/search-album/undo", {"runId": srun["runId"]})
    check("Suche: Ziel Tag zeigt schon getaggte, taggt ohne abgewählte, Rückgängig nimmt die Tags weg (C2)",
          spv["dup"] == 0 and spv["new"] == len(pe_assets) and srun["added"] == len(pe_assets) - 1 and got == pe_assets - {one}
          and sundo["removed"] == len(pe_assets) - 1 and not mock()["tags"][st_t2]["assets"], (spv, srun, sundo))
    # Smart-Album mit sich selbst als Baustein (C1a)
    d_any = next(d for d in call("GET", "/api/defs")["defs"] if d.get("albumId") and not d.get("albumMissing"))
    selfa = call_err("PUT", f"/api/defs/{d_any['id']}", dict(d_any, type="combo", rule={"op": "and", "items": [{"album": d_any["albumId"]}]}))
    check("Smart-Album: sich selbst als Baustein Album abgelehnt (C1a)", "400" in selfa and "sich selbst" in selfa, selfa)
    call("DELETE", f"/api/tag-rules/{sz['id']}")
    call("DELETE", f"/api/tag-rules/{sr['id']}")
    st_log = [e["what"] for e in call("GET", "/api/protocol")["entries"]]
    check("Smart-Tags: Löschen lässt die Tags an den Fotos, alles im Protokoll (1.0.145)",
          not call("GET", "/api/tag-rules")["rules"] and set(mock()["tags"][st_t]["assets"]) == pe_assets
          and any("Smart-Tag «Petra-Album» angelegt" in w for w in st_log) and any("gelöscht (die Tags an den Fotos bleiben)" in w for w in st_log)
          and any(w.startswith("Tag ändern an 1 Fotos") for w in st_log), st_log[:10])
    # Für Person freigeben (1.0.143, TQ7): bestehende überspringen, Fehler einzeln, ein Protokolleintrag
    def bulk_wait(r):
        for _ in range(200):
            if not r["running"]: return r
            time.sleep(0.1)
            r = call("GET", "/api/share/bulk")
        return r
    nlinks = len(mock()["links"])
    rs = bulk_wait(call("POST", "/api/share/bulk", {"albums": [fest, alb_pe, alb_mx, "kein-album"], "action": "share",
                                                    "code": "tok1aaaa", "days": 30}))
    mine_pe = [l for l in mock()["links"] if l["albumId"] in (alb_pe, alb_mx)]
    pw_sh = [e["what"] for e in call("GET", "/api/protocol")["entries"]]
    check("Für Person freigeben: 2 neu, 1 übersprungen, 1 Fehler, Ablauf gesetzt (1.0.144)",
          rs["created"] == 2 and rs["skipped"] == 1 and len(rs["errors"]) == 1 and rs["done"] == 4
          and len(mock()["links"]) == nlinks + 2 and all(l["slug"].startswith("tok1aaaa-") and l.get("expiresAt") for l in mine_pe), (rs, mine_pe))
    check("Für Person freigeben: ein Protokolleintrag, Alben auf der Übersicht (1.0.144)",
          sum(w.startswith("2 Links erstellt für") and "1 übersprungen" in w and "'Petra Ferien'" in w for w in pw_sh) == 1
          and not any(w.startswith("Link für 'Petra Ferien'") for w in pw_sh)
          and "/s/tok1aaaa-petra-ferien\"" in pub("/s/tok1aaaa")[1], pw_sh[-3:])
    rs2 = bulk_wait(call("POST", "/api/share/bulk", {"albums": [alb_pe, alb_mx], "action": "share", "code": "tok1aaaa"}))
    check("Für Person freigeben: zweiter Lauf überspringt alle, falsche Eingaben abgelehnt (1.0.144)",
          rs2["created"] == 0 and rs2["skipped"] == 2 and len(mock()["links"]) == nlinks + 2
          and "Unbekannte Person" in call_err("POST", "/api/share/bulk", {"albums": [fest], "action": "share", "code": "nix"})
          and "days" in call_err("POST", "/api/share/bulk", {"albums": [fest], "action": "share", "code": "tok1aaaa", "days": "x"})
          and "Vergangenheit" in call_err("POST", "/api/share/bulk", {"albums": [fest], "action": "share", "code": "tok1aaaa", "expiresAt": "2001-01-01"}), rs2)
    for l in mine_pe:
        call("DELETE", "/api/shared-links/" + l["id"], base=M)
    for i in (2481, 2482, 2483):
        call("POST", "/api/debug/asset", {"asset": f"a{i}", "originalPath": lib_path(i)}, base=M)
    for a_ in (alb_pe, alb_mx):
        call("DELETE", f"/api/albums/{a_}", base=M)
    call("GET", "/api/share")  # Link-Zwischenspeicher auffrischen
    call("POST", "/api/share/download", {"ids": [ls[0]["id"]], "on": True})
    check("Zuweisen: Person hat schon einen Link", "schon einen Link" in call_err(
        "POST", "/api/share/assign", {"id": ls[1]["id"], "code": "tok1aaaa"}))
    check("Zuweisen: Link einer Person nicht umhängbar", "gehört schon" in call_err(
        "POST", "/api/share/assign", {"id": ls[0]["id"], "code": "tok1aaaa"}))
    call("DELETE", "/api/share/" + ls[0]["id"])
    ra = call("POST", "/api/share/assign", {"id": ls[1]["id"], "code": "tok1aaaa"})
    ls = sa()["links"]
    check("Zuweisen: Link bekommt <Code>-<album>, erscheint auf Übersicht", ra["url"].endswith("/s/tok1aaaa-fest-zuerich-2026")
          and len(ls) == 1 and ls[0]["person"] == "Roli" and "/s/tok1aaaa-fest-zuerich-2026\"" in pub("/s/tok1aaaa")[1], (ra, ls))
    check("Zuweisen: unbekannte Person abgelehnt", "Unbekannte" in call_err("POST", "/api/share/assign", {"id": ls[0]["id"], "code": "xxx"}))
    call("DELETE", "/api/share/" + ls[0]["id"])
    check("Nach Album: Link gelöscht", sa()["links"] == [])
    check("Mehrere Links: ohne Auswahl abgelehnt", "Keine Person" in call_err("POST", "/api/share/links", {"albumId": fest, "codes": []}))
    check("Mehrere Links: Ablauf in der Vergangenheit abgelehnt", "Vergangenheit" in call_err(
        "POST", "/api/share/links", {"albumId": fest, "codes": ["tok1aaaa"], "expiresAt": "2001-01-01"}) and sa()["links"] == [])
    check("Mehrere Links: unbekannte Person, nichts angelegt", "Unbekannte" in call_err(
        "POST", "/api/share/links", {"albumId": fest, "codes": ["tok1aaaa", "xxx"]}) and sa()["links"] == [])
    call("POST", "/api/share/link", {"albumId": fest, "code": "tok2aaaa"})
    mr = call("POST", "/api/share/links", {"albumId": fest, "codes": ["tok1aaaa", "tok2aaaa", "tok1aaaa"], "withoutPerson": True,
                                           "expiresAt": "2099-12-31", "password": "geheim", "showMetadata": False})
    ls = sa()["links"]
    new1 = next(l for l in mock()["links"] if l["slug"] == "tok1aaaa-fest-zuerich-2026")
    check("Mehrere Links: je Person einer, bestehender bleibt, Einstellungen übernommen",
          mr["created"] == 2 and mr["existing"] == 1 and len(ls) == 3 and sum(bool(l["person"]) for l in ls) == 2
          and not new1["allowDownload"] and new1["expiresAt"] == day_end("2099-12-31") and new1["password"] == "geheim"
          and new1["showMetadata"] is False and any(l["expires"] == "2099-12-31" and l["password"] for l in ls), (mr, ls))
    for l in ls: call("DELETE", "/api/share/" + l["id"])
    dfa = next(d for d in call("GET", "/api/defs")["defs"] if d.get("shareLink"))
    ml = call("GET", f"/api/share/album/{dfa['albumId']}")["links"]
    check("Nach Album: Smart-Album-Link als verwaltet markiert, nicht löschbar",
          any(x["managed"].startswith("Smart-Album") for x in ml)
          and "nicht entfernen" in call_err("DELETE", "/api/share/" + dfa["shareLink"]["id"]), ml)
    check("Album Creator: ohne Einrichtung kein Knopf", call("GET", "/api/trigger") == {"configured": False}
          and "nicht eingerichtet" in call_err("POST", "/api/trigger", {"mode": "albums"}))
    # Zeitplan des Album Creators (1.0.81): Attrappe des Triggers mit /status und /schedule, App per Import
    import http.server, threading
    TRG = {"old": False, "got": None}
    class _Trg(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def _j(self, code, obj):
            b = json.dumps(obj).encode(); self.send_response(code); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
        def do_GET(self):
            sch = None if TRG["old"] else {"minutes": 15, "mode": "albums", "next": "2026-11-17T18:00:00+01:00", "saved": True}
            self._j(200, {"running": False, "phase": "idle", "trigger": "zeitplan", "result": "ok", "log": ["a"], **({"schedule": sch} if sch else {})})
        def do_POST(self):
            if TRG["old"] or self.path != "/schedule": return self._j(404, {"error": "nicht gefunden"})
            TRG["got"] = (self.headers.get("X-API-Key"), json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self._j(200, {**TRG["got"][1], "next": None, "saved": True})
    _ts = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Trg); threading.Thread(target=_ts.serve_forever, daemon=True).start()
    def trg(code):
        e = dict(env, DATA_DIR=tempfile.mkdtemp(), TRIGGER_URL=f"http://127.0.0.1:{_ts.server_address[1]}", TRIGGER_API_KEY="trg-key")
        out = subprocess.run([sys.executable, "-I", "-c", "import sys,json;sys.path.insert(0," + repr(os.path.dirname(APP)) + ");import app" + chr(10) +
                              "def t(f,*a):" + chr(10) + " try: return f(*a)" + chr(10) + " except ValueError as x: return 'ERR '+str(x)" + chr(10) + "print('R='+json.dumps(" + code + "))"],
                             env=e, capture_output=True, text=True, timeout=30).stdout
        return json.loads(out.split("R=")[-1])
    ts1 = trg("t(app.trigger_status)")
    ts2 = trg("t(app.trigger_schedule,60,'full')"); got = TRG["got"]
    ts3 = trg("[t(app.trigger_schedule,-5,'albums'),t(app.trigger_schedule,True,'albums'),t(app.trigger_schedule,30,'scan')]")
    TRG["old"] = True
    ts4 = trg("[t(app.trigger_status),t(app.trigger_schedule,30,'albums')]")
    _ts.shutdown()
    check("Album Creator: Status reicht Zeitplan und Auslöser durch", ts1["schedule"]["minutes"] == 15 and ts1["trigger"] == "zeitplan", ts1)
    check("Album Creator: Zeitplan setzen schickt Minuten und Modus mit Schlüssel", got == ("trg-key", {"minutes": 60, "mode": "full"}) and ts2["minutes"] == 60, (ts2, got))
    check("Album Creator: ungültiger Zeitplan abgelehnt", all(str(x).startswith("ERR ") for x in ts3), ts3)
    # Schalter (1.0.140): ohne FAMILY_ID, SHARES_API_KEY, STATS_BRANDS, CONNECT_KEY, EVENTS_ADMIN_URL, TRIGGER_* ist alles aus
    _e0 = {k: v for k, v in env.items() if k not in ("FAMILY_ID", "SHARES_API_KEY", "STATS_BRANDS", "CONNECT_KEY", "EVENTS_ADMIN_URL",
                                                     "TRIGGER_URL", "TRIGGER_API_KEY")}
    _e0["DATA_DIR"] = tempfile.mkdtemp()
    with open(os.path.join(_e0["DATA_DIR"], "family.json"), "w", encoding="utf-8") as _f0:  # family.json liegt da: ohne FAMILY_ID trotzdem keine Dienste
        json.dump([{"id": "mosaik", "name": "Immich Mosaik", "url": "https://mosaik.example.test", "new_path": "/"},
                   {"id": "smart", "name": "Immich Smart Albums", "url": "https://smartalbum.example.test/", "new_path": "/#neu"}], _f0)
    _e0["FAMILY_FILE"] = os.path.join(_e0["DATA_DIR"], "family.json")
    _o0 = subprocess.run([sys.executable, "-I", "-c", "import sys,json;sys.path.insert(0," + repr(os.path.dirname(APP)) + ");import app" + chr(10) +
                          "print('R='+json.dumps([app.features(),app.family_view(),app.fetch_brands(),app.trigger_status(),app.SHARES_ON]))"],
                         env=_e0, capture_output=True, text=True, timeout=30).stdout
    sw_off = json.loads(_o0.split("R=")[-1])
    check("Schalter: ohne Werte ist alles aus (Familie, fremde Links, Statistik, Connect, Events, Album Creator); Quellen und Tags an (1.0.144)",
          sw_off[0] == {"family": False, "shares": False, "stats": [], "connect": False, "events": False, "trigger": False, "sources": True,
                        "folders": True, "tags": True, "smartTags": True}
          and sw_off[1]["services"] == [] and sw_off[2] == [] and sw_off[3] == {"configured": False} and sw_off[4] is False, sw_off)
    _e3 = dict(_e0, FAMILY_ID="smart")  # Befund 2 (Roger 28.11.2026): Familie zählt, nicht der Schlüssel
    _o3 = subprocess.run([sys.executable, "-I", "-c", "import sys,json;sys.path.insert(0," + repr(os.path.dirname(APP)) + ");import app" + chr(10) +
                          "print('R='+json.dumps([[s['id'],d] for s,d in app.fetch_brands()]+[app.features()['stats']]))"],
                         env=_e3, capture_output=True, text=True, timeout=30).stdout
    sw_fam = json.loads(_o3.split("R=")[-1])
    check("Marken-Chips: mit FAMILY_ID genau die Mitglieder aus family.json, ohne SHARES_API_KEY ausgegraut (nichts geholt); ohne FAMILY_ID keine",
          sw_fam[:-1] == [["mosaik", None]] and "mosaik" in sw_fam[-1] and sw_off[2] == [], sw_fam)
    _e1 = dict(env, STATS_BRANDS="mosaik, Reels,unbekannt,smart", SOURCES_ENABLED="off", TAGS_ENABLED="off")
    _o1 = subprocess.run([sys.executable, "-I", "-c", "import sys,json;sys.path.insert(0," + repr(os.path.dirname(APP)) + ");import app" + chr(10) +
                          "print('R='+json.dumps(app.features()))"], env=_e1, capture_output=True, text=True, timeout=30).stdout
    sw_on = json.loads(_o1.split("R=")[-1])
    check("Schalter: mit Werten an; STATS_BRANDS nimmt nur bekannte andere Marken; SOURCES_ENABLED=off schaltet Quellen ab, TAGS_ENABLED=off die Tags",
          sw_on == {"family": True, "shares": True, "stats": ["mosaik", "reels"], "connect": True, "events": True, "trigger": False, "sources": False, "folders": False, "tags": False, "smartTags": False}, sw_on)
    _e2 = {k: v for k, v in env.items() if k != "STATS_BRANDS"}
    _o2 = subprocess.run([sys.executable, "-I", "-c", "import sys,json;sys.path.insert(0," + repr(os.path.dirname(APP)) + ");import app" + chr(10) +
                          "print('R='+json.dumps(app.features()['stats']))"], env=_e2, capture_output=True, text=True, timeout=30).stdout
    check("Schalter: STATS_BRANDS nicht gesetzt = alle bekannten Marken", json.loads(_o2.split("R=")[-1]) == ["mosaik", "collage", "timelapse", "reels", "puzzle"], _o2[-200:])
    zh = trg("[app.day_end_utc('2026-07-01'),app.day_end_utc('2026-12-01'),app.exp_day('2026-03-28T23:30:00.000Z'),app.exp_day('2026-12-01T22:59:59.000Z')]")
    check("Ablauf in Zürcher Zeit (Entscheid 84): Ende 23:59:59 Sommer/Winter, Anzeige nach Zürcher Datum",
          zh == ["2026-07-01T21:59:59.000Z", "2026-12-01T22:59:59.000Z", "2026-03-29", "2026-12-01"]
          and "\"expires\": exp_raw[:10]" not in open(APP, encoding="utf-8").read(), zh)
    check("Album Creator: alter Trigger ohne /schedule, Status ohne Zeitplan und Klartext-Hinweis",
          ts4[0]["schedule"] is None and "den Album Creator aktualisieren" in ts4[1], ts4)
    _src = open(os.path.join(HERE, "..", "app", "index.html"), encoding="utf-8").read()
    _py = open(os.path.join(HERE, "..", "app", "app.py"), encoding="utf-8").read()
    check("Album Creator: Panel links statt Popup, Fehler des Triggers im Klartext (1.0.78)",
          'id="acView"' in _src and "creator:['acView','acBtn','Album Creator']" in _src and 'id="acdlg"' not in _src
          and "openAC" not in _src and "view('creator',1)" in _src and 'body.get("error")' in _py and '"error": str(e)' in _py)
    check("Smart-Alben: Typ (Spalte, Chips, Detail), Freigaben-Chips ODER/UND, Shared-Links-Chips aufgeteilt (1.0.99)",
          'id="dF"' in _src and '<th data-k="typ">Typ</th>' in _src and "const dType=d=>d.type||'person'" in _src
          and 'id="saF"' in _src and 'id="saOnly"' not in _src and "const saOk=a=>saGroups().every(" in _src
          and "['smart:person','Smart-Alben · Person'" in _src and "['immich','Smart Albums'" not in _src
          and "function lkSrcOk(l,k)" in _src and "l.expired?`<span class=\"d-exp\"" in _src
          and 'DEF_TYPES = ("person", "object", "place", "period", "folder", "combo")' in _py and '<th data-k="owner" class="hs own">Besitzer</th>' in _src
          and "const saGroups=()=>" in _src)
    check("Neues Smart-Album: Typwahl, Baustein-Editor, Ort aus /api/suggest, Formel als Klartext (1.0.102)",
          'id="fType"' in _src and 'id="feForm"' in _src and 'id="ruleEd"' in _src and "function ruleText(n,top=true)" in _src
          and "body:JSON.stringify({rule:state.rule,cursor:more?C.next:null})" in _src and "/api/suggest?" in _src
          and "type:state.type,rule:state.rule" in _src and "<td>${ruleText(treeOf(d))}</td>" in _src
          and "setLogic" not in _src)
    check("Personen als Liste: Tabelle, Status-Chips, Auswahl, Aktionen teilen/deaktivieren/löschen, Zuletzt aktiv (1.0.101, 1.0.109)",
          '<table class="ltab rct">' in _src and 'id="rcAll"' in _src and 'id="rcBar"' in _src and 'id="rcF"' in _src
          and "function rcStat(p,m)" in _src and "const RCACTS=[['share','Alben teilen'],['deact','Deaktivieren'],['del','Löschen']]" in _src
          and "await j('/api/person/'+(del?'delete':'deactivate')" in _src and '<th data-k="last" class="hs lo">Zuletzt aktiv</th>' in _src
          and 'class="grid np rc"' not in _src and '"retired": retired' in _py)
    check("Album Creator: Zeitplan im Panel und «Fertig» unten (1.0.81)",
          'id="acSchForm"' in _src and "'/api/trigger/schedule'" in _src and "const full=true;" in _src and '"/api/trigger/schedule"' in _py)
    check("Alben: Liste mit > und Detail-Panel pro Album, Knöpfe neben Fertig (1.0.84)",
          'tbody id="list"' in _src and "const full=true;" in _src and "AB=Blades('alben')" in _src
          and "onclick=\"abOpen('${d.id}')\"" in _src and "acts:abActs(d)" in _src and "renderDefs();abSync();" in _src
          and "Jetzt abgleichen" in _src and "abLink('Link',l.url" in _src)
    check("Links kopieren mit Symbol statt «Kopieren» (1.0.84)",
          'const copyBtn=u=>`<button class="cpy"' in _src and "event.stopPropagation();copyText(" in _src
          and '">Kopieren</button>' not in _src)
    check("Neuer Link: beide Panels mit Fertig unten (1.0.78)", "done:false" not in _src)
    check("Erneuter Klick auf > schliesst auch offene Detail-Panels (1.0.86)",
          "if(v!==VIEW||user)closeBlades();" in _src)
    check("Start nur mit dem Menü, ohne Hinweis und ohne offenen Bereich (1.0.85)",
          "stageEmpty" not in _src and "view('alben')}" not in _src)
    check("Startseite: Box Start, Logo, Willkommen, Kennzahlen, Zuletzt; Start auf dem Computer, #- nur Menü (1.0.87)",
          "start:['home','tSt','Start']" in _src and 'id="hmTiles"' in _src and "Willkommen bei Smart Albums" in _src
          and "innerWidth>860)view('start');HISTPUSH=true}" in _src and "Was du hier tun kannst" not in _src)
    check("Browser-Zurück: Ansichten als eigene History-Einträge, popstate wechselt zurück (1.0.103)",
          "history[HISTPUSH?'pushState':'replaceState']" in _src and "addEventListener('popstate'" in _src
          and "history.replaceState(null,'',a?location.pathname" not in _src)
    check("Album-Detail: Eckdaten als Liste, Links einzeilig mit Kopieren, keine PhotoPrism-Reste (1.0.88, 1.0.139)",
          'dl class="abKv"' in _src and 'class="abPerson"' in _src and "PhotoPrism" not in _src
          and 'title="Ältere Freigabe, ohne Datum">älter' in _src)  # Personen (1.0.119): Erstellt-Datum fehlt bei älteren Codes
    check("Teilen mit: nlOpen gibt «Link erstellen» wieder frei, Panel mobil ohne Seitwärts-Verschieben (1.0.124)",
          "NL.fix=null;$('nlBtn').disabled=false;" in _src and "z-index:50;overflow-x:hidden" in _src)
    check("Panel lässt sich schliessen, auch Alben, Shared Links und Album Creator (1.0.87)",
          "#viewPanel[hidden]{display:none!important}" in _src)
    # Jobs (1.0.89): Register, Takt, Laufprotokoll, ntfy
    NT = []
    class _Ntfy(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_POST(self):
            NT.append((self.path, self.headers.get("Authorization"), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"{}")
    _ns = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Ntfy); threading.Thread(target=_ns.serve_forever, daemon=True).start()
    nurl = f"http://127.0.0.1:{_ns.server_address[1]}/smart-test"
    js = call("GET", "/api/jobs")
    jk = {x["key"]: x for x in js["jobs"]}
    check("Jobs: Abgleich, Galerie, Vorschaubilder, Freischalten; ohne Trigger kein Album Creator",
          list(jk) == ["sync", "gallery", "previews", "activate", "smarttags"] and jk["sync"]["every"] == 999 and jk["activate"]["kind"] == "fest"
          and js["ntfy"] == {"url": "", "token": False, "fromEnv": False, "last": None}, js)
    check("Jobs: ungültiger Takt und fester Job abgelehnt",
          "Minuten" in call_err("POST", "/api/jobs/sync/every", {"minutes": -1}) and "Minuten" in call_err("POST", "/api/jobs/sync/every", {"minutes": "60"})
          and "nicht einstellen" in call_err("POST", "/api/jobs/activate/every", {"minutes": 5}))
    js = call("POST", "/api/jobs/gallery/every", {"minutes": 0})
    check("Jobs: Takt «Aus» gespeichert, kein nächster Lauf",
          [x for x in js["jobs"] if x["key"] == "gallery"][0]["every"] == 0 and [x for x in js["jobs"] if x["key"] == "gallery"][0]["next"] is None
          and json.load(open(os.path.join(data, "jobs.json"), encoding="utf-8"))["every"]["gallery"] == 0)
    call("POST", "/api/jobs/gallery/every", {"minutes": 999})
    n0 = len(call("GET", "/api/jobs/runs?job=previews")["runs"])
    call("POST", "/api/jobs/previews/run", {})
    for _ in range(60):
        rr = call("GET", "/api/jobs/runs?job=previews")["runs"]
        if len(rr) > n0: break
        time.sleep(0.5)
    check("Jobs: «Jetzt starten» schreibt einen Lauf ins Protokoll",
          len(rr) > n0 and rr[0]["trigger"] == "von Hand" and "Vorschaubilder" in rr[0]["summary"]
          and os.path.isfile(os.path.join(data, "job-runs.jsonl")), rr[:1])
    check("Jobs: Album Creator ohne Einrichtung nicht startbar", call_err("POST", "/api/jobs/creator/run", {}) != "")
    check("Jobs: ntfy-Adresse geprüft (nur http/https, genau ein Thema)",
          all(call_err("POST", "/api/jobs/ntfy", {"url": u}) for u in ["ftp://x/t", "https://ntfy.example.test", "https://ntfy.example.test/a/b"]))
    call("POST", "/api/jobs/ntfy", {"url": nurl})
    tr = call("POST", "/api/jobs/ntfy/test", {})
    check("Jobs: Testmeldung geht als JSON mit Thema an die ntfy-Wurzel",
          tr.get("ok") and NT and NT[-1][0] == "/" and NT[-1][2]["topic"] == "smart-test" and "Testmeldung" in NT[-1][2]["title"]
          and call("GET", "/api/jobs")["ntfy"]["last"]["ok"], (tr, NT))
    call("POST", "/api/jobs/ntfy", {"url": ""})
    # Meldungen pro Job (1.0.92)
    js = call("POST", "/api/jobs/previews/notify", {"ok": True, "err": False})
    jn = {x["key"]: x["notify"] for x in js["jobs"]}
    check("Jobs: Meldungen pro Job gespeichert (Standard: nur bei Fehler)",
          jn["previews"] == {"ok": True, "err": False} and jn["sync"] == {"ok": False, "err": True} and jn["activate"] == {"ok": False, "err": True}
          and json.load(open(os.path.join(data, "jobs.json"), encoding="utf-8"))["notify"]["previews"] == {"ok": True, "err": False}, jn)
    check("Jobs: Erfolgsmeldung bei Job jede Minute und ungültige Werte abgelehnt",
          "jede Minute" in call_err("POST", "/api/jobs/activate/notify", {"ok": True})
          and "ja oder nein" in call_err("POST", "/api/jobs/sync/notify", {"err": "nein"}))
    call("POST", "/api/jobs/previews/notify", {"ok": False, "err": True})
    # Meldelogik direkt: nur beim Wechsel, Token als Bearer
    sys.path.insert(0, os.path.join(HERE, "..", "app"))
    import jobs as _jobs
    _jd = tempfile.mkdtemp(); NT.clear(); FAIL = {"e": ["Album X: Fehler"]}
    jb = _jobs.Jobs(_jd, 30, lambda *_: None, nurl, "tok-test")
    jb.add("t", "Testjob", "", lambda: {"summary": "s", "errors": list(FAIL["e"])})
    def jrun():
        n = len(jb.history("t")["runs"]); jb.run_now("t")
        for _ in range(50):
            if len(jb.history("t")["runs"]) > n and not jb.state["t"]["running"]: break
            time.sleep(0.1)
        time.sleep(0.5)  # Meldung geht im Hintergrund raus
    jrun(); jrun(); FAIL["e"] = []; jrun(); jrun()
    titles = [x[2]["title"] for x in NT]
    check("Jobs: ntfy nur beim Wechsel (Fehler einmal, dann «wieder in Ordnung»), mit Bearer-Token",
          titles == ["Smart Albums: Testjob mit Fehler", "Smart Albums: Testjob wieder in Ordnung"] and NT[0][1] == "Bearer tok-test"
          and "Album X" in NT[0][2]["message"] and jb.status()["jobs"][0]["status"] == "ok", (titles, NT[:1]))
    jb2 = _jobs.Jobs(_jd, 30, lambda *_: None); jb2.add("t", "T", "", None)
    check("Jobs: Laufprotokoll überlebt den Neustart", len(jb2.history("t")["runs"]) == 4 and jb2.status()["jobs"][0]["last"]["ok"])
    # Pro Job: Erfolg an, Fehler aus (1.0.92)
    _jd3 = tempfile.mkdtemp(); NT.clear(); FAIL["e"] = []
    jb = _jobs.Jobs(_jd3, 30, lambda *_: None, nurl)
    jb.add("t", "Testjob", "", lambda: {"summary": "3 Bilder", "errors": list(FAIL["e"])})
    jb.set_notify("t", ok=True, err=False)
    jrun(); FAIL["e"] = ["kaputt"]; jrun(); FAIL["e"] = []; jrun()
    titles = [x[2]["title"] for x in NT]
    check("Jobs: «bei Erfolg» meldet jeden Lauf ohne Fehler, «bei Fehler» aus meldet keine Fehler",
          titles == ["Smart Albums: Testjob erfolgreich", "Smart Albums: Testjob erfolgreich"] and NT[0][2]["message"] == "3 Bilder"
          and jb.status()["jobs"][0]["notify"] == {"ok": True, "err": False}, titles)
    NT.clear(); jb.set_notify("t", err=True); FAIL["e"] = ["kaputt"]; jrun(); FAIL["e"] = []; jrun()
    titles = [x[2]["title"] for x in NT]
    check("Jobs: beide an – nach Fehler nur «wieder in Ordnung», keine doppelte Meldung",
          titles == ["Smart Albums: Testjob mit Fehler", "Smart Albums: Testjob wieder in Ordnung"], titles)
    _ns.shutdown(); shutil.rmtree(_jd, ignore_errors=True); shutil.rmtree(_jd3, ignore_errors=True)
    check("Jobs: Panel mit Takt, Laufprotokoll, ntfy und roter Kachel auf der Startseite (1.0.89)",
          "jobs:['jobs','tJob','Jobs']" in _src and 'id="box_jobs"' in _src and "JB_B.open('runs'" in _src and 'id="jbList"' in _src and 'id="jbNtfy"' in _src
          and "'Job mit Fehler – ansehen'" in _src and "def scheduler" not in _py and "def sync_all" not in _py
          and "threading.Thread(target=JOBS.loop" in _py)
    check("Jobs als Liste mit Detail-Panel und Läufe-Panel wie die Alben (1.0.90)",
          "JB_B=Blades('jobs')" in _src and "JB_B.open('job'" in _src and "onclick=\"jbOpenJob('" in _src
          and "jbRunsOpen('${x.key}')" in _src and "const full=true;" in _src and 'id="jbFilter"' not in _src)
    check("ntfy in den Einstellungen, Meldungen pro Job als Tabelle, im Job-Detail nur angezeigt (1.0.92)",
          _src.index('id="set"') < _src.index('id="jbNtfy"') < _src.index('id="acView"') and 'id="setNtfyJobs"' in _src
          and "jbNotify('${x.key}',{err:this.checked})" in _src and "jbNotify('${x.key}',{ok:this.checked})" in _src
          and "jbShow(await j('/api/jobs'))}" in _src and "in den Einstellungen ändern" in _src
          and '"every", "run", "notify"' in _py)
    check("Personen: «+ Neue Person» im Kopf, Kachel öffnet Panel rechts, «Alben ›» daneben mit Suche und Fotos (1.0.92)",
          "rcDet(" not in _src and _src.index('id="rcBtns"') < _src.index('id="rcQ"') and "RB.open('person',p.label,rcHtml(p)" in _src
          and "RB.open('palb','Geteilte Alben: '+p.label" in _src and 'id="rcAQ"' in _src and "a.count.toLocaleString(LOC)" in _src
          and "setDl(['${esc(a.lid)}']" in _src and "unshare('${esc(a.id)}')" in _src
          and "formPanel(RB,'pic','Profilbild: '+p.label,'pcForm',{level:RB.level('person')+1," in _src)
    check("Personen: Neue Person als Panel, Schritte im Personen-Panel (1.0.93)",
          "askText('Name der neuen Person:')" not in _src and "formPanel(NPB,'newp','Neuer Empfänger','npForm'" in _src
          and "${rcSteps(p)}" in _src and "function rcSaNew()" in _src)
    check("Hilfe: eigene Box zwischen Jobs und Protokoll, Seiten als Panel mit vor/zurück, nicht mehr in Smart-Alben und Personen (1.0.94)",
          _src.index('id="box_jobs"') < _src.index('id="box_hilfe"') < _src.index('id="box_protokoll"')
          and "hilfe:['hilfe','tHelp','Hilfe']" in _src and "HB=Blades('hilfe')" in _src
          and "HB.open('hlp',x.t," in _src and 'onclick="hlOpen(${i-1})"' in _src and 'onclick="hlOpen(${i+1})"' in _src
          and _src.count('<section data-ch=') >= 24 and 'id="hlPagesEn"' in _src and 'data-t="Deaktivieren und löschen"' in _src and 'data-t="Deactivate and delete"' in _src
          and 'class="card help"' not in _src and "rcHelp" not in _src and "RB.open('help'" not in _src)
    check("Freigaben-Liste als Tabelle wie Smart-Alben, Personen und Freigaben mit Fertig-Fusszeile (1.0.98)",
          '<table class="ltab sat">' in _src and '<tbody id="saList">' in _src and "document.querySelectorAll('.sat th[data-k]')" in _src
          and "/api/assets/${esc(a.thumb)}/thumb" in _src and ".sat .hd" not in _src
          and "const full=true;" in _src and "Smart Albums füllt es automatisch mit den passenden Fotos aus Immich" in _src and '"thumb": a.get("albumThumbnailAssetId")' in _py)
    check("Smart-Album-Panel: «Geteilt mit» nur Anzeige mit Link, Download, Übersicht und Weg zu Freigaben (1.0.97)",
          "abLink('Link',l.url)" in _src and "lkSw(l.dl,'Download erlaubt')" in _src and "function abPers(d,l,i)" in _src and "abLink('Persönliches Album'" not in _src
          and "onclick=\"abToShare('${d.albumId}')\">&gt;</button>" in _src
          and "function abToShare(id){SA.pend=id;" in _src and "if(SA.pend){const id=SA.pend;SA.pend=null;saPick(id)}" in _src)
    check("Freigaben statt Teilen: alle Alben mit Abzeichen, Album-Panel mit «Teilen mit…», «Nach Person» weg (1.0.96)",
          "teilen:['share','tSh','Alben verwalten']" in _src and '<h2 class="boxTitle">Alben verwalten</h2>' in _src
          and "SB.open('alb',a.name," in _src and "onclick=\"nlOpen('${esc(id)}')\">+ Teilen</button>" in _src
          and "formPanel(B,'nl','Teilen mit…','nlForm',{level:o.lv??B.level('alb')+1,ok:['Fertig'" in _src and "function nlOpen(id,B=SB,o={})" in _src and "saPick('${esc(a.id)}')" in _src
          and "const saBadge=" in _src and "shByP" not in _src and "doShare" not in _src and "Nach Person" not in _src
          and "saToggle" not in _src and "Nach Album" not in _src)
    check("Personen: «Album teilen…» öffnet Panel «Album wählen» mit allen Alben, Schritte Person – Bild – Alben teilen (1.0.95)",
          "RB.open('pshare','Album wählen: '+ps.map(p=>p.label).join(', ')" in _src and "function rcShRender()" in _src
          and "grp('Smart-Album dieser Person')" in _src and "if(SHAFTER)await shAfterSave(sid||r.id)" in _src
          and "Smart-Album mit ihren Fotos" not in _src and "onclick=\"shGo(" not in _src.split("const rcActs=")[1][:200]
          and '"aid": x.get("albumId", "")' in _py and 'for q in ("", "?shared=true"):' in _py)
    check("Andere Dienste: Name und Claim statt «Neues …», eigener Dienst «Du bist hier» rechts (Entscheid 41, 1.0.92)",
          "puzzle:'Photo puzzles from your Immich library'" in _src and "['puzzle','Puzzle']" in _src
          and "FAMILY_NEW" not in _src and "s.claim||FAMILY_CLAIM[s.id]" in _src and "timelapse:'Face timelapses from your Immich library'" in _src
          and "own?'Du bist hier':'›'" in _src and ".famHere{color:var(--muted);font-size:12px" in _src and "Ein Klick öffnet dort ein neues Projekt." in _src)
    check("Smart-Album, wo die Regel gemeint ist; Album bleibt für das Immich-Album (1.0.91)",
          "alben:['albums','tAlb','Smart-Alben']" in _src and "+ Neues Smart-Album</button>" in _src and "'Smart-Album bearbeiten':'Neues Smart-Album'" in _src
          and "hmTile(DEFS.length,'Smart-Alben','alben')" in _src and "Neues Album" not in _src.replace("sqMode('new')\">Neues Album<", "") and ">Alben</h2>" not in _src
          and "Album fehlt in Immich" in _src and "'aktive Links'" in _src)
    check("Formulare als Panel rechts, Rückfragen als Leiste: keine Popups und Browserfenster mehr (1.0.89)",
          'id="edForm"' in _src and "AB.open('edit'" not in _src and "formPanel(AB,'edit'" in _src and "<dialog" not in _src
          and all(f"formPanel({b},'{k}'" in _src for b, k in [("B", "nl"), ("SB", "pv"), ("RB", "pic"), ("GB", "gname")])
          and not re.search(r"(?<![\w.])(confirm|alert|prompt)\(", _src) and 'id="askBar"' in _src)
    _opts = '<option value="0">Heute</option><option value="1">bis Morgen</option><option value="7" selected>7 Tage</option><option value="30">30 Tage</option><option value="60">60 Tage</option><option value="90">90 Tage</option><option value="365">1 Jahr</option><option value="">unbegrenzt</option><option value="x">bis Datum…</option>'
    check("Sortierköpfe nach Entscheid 36: Button, ▲/▼, aria-sort in allen Tabellen; Schalter gesperrt einheitlich (1.0.109)",
          "function thMark(sel,k,d)" in _src and all(f"thMark('.{t}'," in _src for t in ("dtab", "sat", "rct", "rat"))
          and "th[data-s" not in _src and "dataset.s=" not in _src and "aria-sort=\"${ZG.d>0?" in _src
          and _src.count("input.sw:disabled") == 1 and "input.sw:disabled{opacity:.75" in _src
          and "toISOString().slice(0,10)" not in _src)
    check("Link gültig (Entscheid 38): gleiche Liste in beiden Auswahlen, 7 Tage vorgewählt, lokales Datum, frühestens heute",
          _src.count(_opts) == 2 and "toISOString().slice(0,10)" not in _src and "$(inp).min=f;" in _src
          and "$('nlDur').value='7';durSet('nlDur','nlExp','nlFrom')" in _src and "$('nwDur').value='7';durSet('nwDur','nwExp','nwFrom')" in _src
          and "function nlDur(" not in _src)
    _heads = re.findall(r'<div class="boxHead">(.*?)</div>', _src)
    check("Ganze Box öffnet ihr Panel (P1, 1.0.128): [>] bleibt einziger Knopf, Bedienelemente behalten ihren Klick, Hover nur mit Maus",
          len(_heads) >= 12 and all(h.count('class="paneBtn"') == 1 and h.count("<button") <= 1 for h in _heads)
          and "function boxLead(box)" in _src and ":scope > .boxHead > .paneBtn, :scope > .clBoxHead > .paneBtn" in _src
          and "a,button,input,label,select,textarea,summary,[contenteditable]" in _src
          and "e.target.closest('#left section.box, .tgMenu section.box, .clBox')" in _src and "String(getSelection()).trim()" in _src and "lead.click()" in _src
          and "#left section.box:has(> .boxHead > .paneBtn),.tgMenu section.box,.clBox:has(> .clBoxHead > .paneBtn){cursor:pointer}" in _src
          and "@media (hover:hover){#left section.box:has(> .boxHead > .paneBtn):hover,.tgMenu section.box:hover{border-color:" in _src)
    check("Shared Links: Fertig als Fusszeile, bleibt beim Scrollen sichtbar (1.0.79)",
          ".blade>.doneRow,#viewPanel.full>#vpDone{position:sticky;bottom:0" in _src)
    check("Shared Links: Kachel Aufrufe filtert auf Links mit Aufrufen, meistgesehene oben (1.0.79)",
          "seen:['mit Aufrufen',l=>l.views>0]" in _src and "t('seen','',`Aufrufe" in _src and "if(k==='seen'&&!again){LKSORT.k='views';LKSORT.d=-1}" in _src)
    check("Link gültig (Entscheid 38): Tagesende Lokalzeit in UTC, kein festes T23:59:59Z mehr",
          "T23:59:59.000Z" not in _py and _py.count("day_end_utc(") >= 5)
    call("POST", "/api/recipients", {"code": "tok1aaaa", "name": ""})
    call("DELETE", f"/api/debug/albums/{fest}", base=M)
    # neue Person ohne PhotoPrism: zufälliger Code, Übersicht sofort da
    check("Neue Person: Name nötig", "Name fehlt" in call_err("POST", "/api/recipients/new", {"name": " "}))
    np_ = call("POST", "/api/recipients/new", {"name": "Neu Nina"})
    import re as _re
    nc = np_["code"]
    check("Neue Person: Code mit Präfix und 16 Zufallszeichen", _re.fullmatch(r"sa[a-z0-9]{16}", nc)
          and np_["overview"] == f"https://links.example.test/s/{nc}"
          and call("POST", "/api/recipients/new", {"name": "Neu Nina"})["code"] != nc, np_)
    pn = next(p for p in call("GET", "/api/share")["people"] if p["code"] == nc)
    check("Neue Person: in der Auswahl, leere Übersicht", pn["new"] and pn["label"] == "Neu Nina" and not pn["albums"]
          and pub(f"/s/{nc}")[0] == 200, pn)
    check("Neue Person: Name nicht leer setzbar", "Name fehlt" in call_err("POST", "/api/recipients", {"code": nc, "name": ""}))
    # Verbindung zu Immich Mosaik: eigener Schlüssel, keine Codes
    def connect(m, path, body=None, key="connkey"):
        req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=None if body is None else json.dumps(body).encode(),
                                     method=m, headers={"X-Connect-Key": key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    check("Verbindung: ohne richtigen Schlüssel abgewiesen", connect("GET", "/api/connect/people", key="falsch")[0] == 403
          and connect("GET", "/api/connect/people", key="")[0] == 403)
    st, cp = connect("GET", "/api/connect/people")
    cn = next((x for x in cp.get("people", []) if x["name"] == "Neu Nina" and not x["albums"]), None)
    check("Verbindung: Personen ohne Codes", st == 200 and cn and nc not in json.dumps(cp), cp)
    check("Verbindung: Personen mit Bildfeld", all("pic" in x for x in cp["people"]), cp)
    ca = call("POST", "/api/albums", {"albumName": "Mosaik Test"}, base=M)["id"]
    st, cs = connect("POST", "/api/connect/share", {"person": cn["id"], "albumId": ca})
    check("Verbindung: Teilen legt den Link der Person an", st == 200 and cs["new"] and f"/s/{nc}-" in cs["url"]
          and cs["overview"] == f"https://links.example.test/s/{nc}", cs)
    st2, cs2 = connect("POST", "/api/connect/share", {"person": cn["id"], "albumId": ca})
    cp = connect("GET", "/api/connect/people")[1]
    check("Verbindung: zweites Mal derselbe Link, Album steht bei der Person", not cs2["new"] and cs2["url"] == cs["url"]
          and [a["id"] for x in cp["people"] if x["id"] == cn["id"] for a in x["albums"]] == [ca], cp)
    check("Verbindung: Unbekannte Person abgelehnt", connect("POST", "/api/connect/share", {"person": "x", "albumId": ca})[0] == 400)
    check("Verbindung: Album auf der Übersicht", "Mosaik Test" in pub(f"/s/{nc}")[1])
    check("Verbindung: Links löschen braucht eine gültige Album-ID", connect("POST", "/api/connect/unshare", {"albumId": "../x"})[0] == 400)
    st, cu = connect("POST", "/api/connect/unshare", {"albumId": ca})
    check("Verbindung: Links des Albums gelöscht", st == 200 and cu["removed"] == 1 and "Mosaik Test" not in pub(f"/s/{nc}")[1], cu)
    check("Verbindung: Zweites Löschen findet nichts mehr", connect("POST", "/api/connect/unshare", {"albumId": ca})[1]["removed"] == 0)
    call("DELETE", f"/api/debug/albums/{ca}", base=M)
    # Bild: Vorschlag bei gleichem Namen, verknüpfen, Foto, entfernen – nur in den App-Daten
    ip = call("GET", "/api/people")
    bx = next(x for x in ip if [y["name"].lower() for y in ip].count(x["name"].lower()) == 1)
    bid, bname = bx["id"], bx["name"]
    bc = call("POST", "/api/recipients/new", {"name": " " + bname.upper()})["code"]
    who = lambda c: next(p for p in call("GET", "/api/share")["people"] if p["code"] == c)
    check("Bild: Vorschlag bei gleichem Namen, sonst keiner, ohne Bild leer",
          who(bc)["suggest"] == {"id": bid, "name": bname} and who(bc)["pic"] == "" and who(nc)["suggest"] is None, who(bc))
    r1 = call("POST", "/api/recipients/pic", {"code": bc, "person": bid})
    check("Bild: mit Immich-Person verknüpft, Vorschlag weg", r1["pic"] == f"/api/people/{bid}/thumb"
          and who(bc)["person"] == bid and who(bc)["suggest"] is None, who(bc))
    me = lambda c: re.search(r'<div class="me">.*?</div>', pub(f"/s/{c}")[1], re.S)
    with open(os.path.join(data, "recipients.json"), encoding="utf-8") as f:
        own_names = json.load(f)
    own = me(bc) and f"<span>{html.escape(own_names[bc].strip())}</span>" in me(bc).group(0)
    pp = next(p["code"] for p in call("GET", "/api/share")["people"] if p["code"] not in own_names and not p["pic"])
    call("POST", "/api/recipients/pic", {"code": pp, "person": bid})
    imm = me(pp) and f"<span>{html.escape(bname)}</span>" in me(pp).group(0)
    call("POST", "/api/recipients/pic", {"code": pp})
    check("Bild: Name rechts daneben – eigener Name, sonst Name der Immich-Person, nie der Code",
          own and imm and bc not in re.sub(r"<img[^>]*>", "", me(bc).group(0)), (own, imm, me(pp) and me(pp).group(0)))
    call("POST", "/api/recipients/pic", {"code": nc, "asset": "a1001"})
    check("Bild: Foto für Gruppe", who(nc)["pic"] == "/api/assets/a1001/thumb" and who(nc)["asset"] == "a1001"
          and web("GET", who(nc)["pic"], cookie=COOKIE)[0] == 200, who(nc))
    ov = pub(f"/s/{nc}")
    with urllib.request.urlopen(f"http://127.0.0.1:{LPORT}/s/{nc}/_bild") as rb:
        img_ok = rb.status == 200 and "max-age" in rb.headers["Cache-Control"] and len(rb.read()) > 0
    check("Bild: auf der Übersicht über dem Titel, über den Link-Port abrufbar",
          ov[0] == 200 and f'src="/s/{nc}/_bild"' in ov[1] and "img-src" in ov[2]["Content-Security-Policy"]
          and "'self'" in ov[2]["Content-Security-Policy"] and img_ok, ov[1][:300])
    check("Bild: unbekannte Person / Immich-Person / ID abgelehnt",
          "Unbekannte Person" in call_err("POST", "/api/recipients/pic", {"code": "xxx", "person": bid})
          and "Unbekannte Immich" in call_err("POST", "/api/recipients/pic", {"code": bc, "person": "p-gibtsnicht"})
          and "ungültige" in call_err("POST", "/api/recipients/pic", {"code": bc, "asset": "../x"}))
    call("POST", "/api/recipients/pic", {"code": bc})
    check("Bild: ohne Bild keins auf der Übersicht, Bildadresse 404", '_bild"' not in pub(f"/s/{bc}")[1]
          and pub(f"/s/{bc}/_bild")[0] == 404)
    pic_only = who(bc)["pic"] == "" and who(bc)["person"] == bid and who(bc)["suggest"] is None
    call("POST", "/api/person/link", {"code": bc, "person": ""})
    check("Bild: entfernt, Immich-Person bleibt; Verknüpfung gelöst, Vorschlag wieder da (1.0.109)",
          pic_only and who(bc)["person"] == "" and who(bc)["suggest"]["id"] == bid, who(bc))
    call("POST", "/api/recipients/pic", {"code": bc, "person": bid})
    call("DELETE", f"/api/recipients/{bc}")
    check("Bild: beim Löschen der Person entfernt", bc not in json.load(open(os.path.join(data, "recipients_pics.json"))))
    fest2 = call("POST", "/api/albums", {"albumName": "Party"}, base=M)["id"]
    q3 = call("POST", "/api/share", {"code": nc, "albumId": fest2})
    st, body, _ = pub(f"/s/{nc}")
    check("Neue Person: geteiltes Album auf Übersicht und Weiterleitung", q3["url"].endswith(f"/s/{nc}-party")
          and f"/s/{nc}-party\"" in body and pub(f"/s/{nc}/party")[2]["Location"].endswith(f"/s/{nc}-party"), body)
    # Person-Panel (1.0.109): Angaben, Passwort, Deaktivieren/Reaktivieren, Beziehungen
    call("POST", "/api/person", {"code": nc, "email": "nina@example.test", "phone": "079 000 00 00", "birth": "1990-05-01"})
    pd = call("GET", f"/api/person?code={nc}")
    check("Person: Angaben gespeichert, Detail ohne Immich-Person (1.0.109)",
          who(nc)["email"] == "nina@example.test" and who(nc)["phone"] == "079 000 00 00" and who(nc)["birth"] == "1990-05-01"
          and pd["code"] == nc and pd["person"] == "" and pd["immich"] is None, (who(nc), pd))
    check("Person: E-Mail, Geburtstag und Unbekannte geprüft (1.0.109)",
          "E-Mail" in call_err("POST", "/api/person", {"code": nc, "email": "kaputt"})
          and "Zukunft" in call_err("POST", "/api/person", {"code": nc, "birth": "2999-01-01"})
          and "JJJJ" in call_err("POST", "/api/person", {"code": nc, "birth": "1.5.1990"})
          and "Unbekannte" in call_err("POST", "/api/person", {"code": "xxx", "email": ""})
          and who(nc)["email"] == "nina@example.test")
    call("POST", "/api/person", {"code": nc, "pw": "nina-test-pw"})
    st_pw, body_pw, hd_pw = pub(f"/s/{nc}")
    check("Person: Passwort sperrt die Übersicht mit Formular (1.0.109)", st_pw == 200 and "Passwort" in body_pw
          and "/s/" + nc + "-party\"" not in body_pw and who(nc)["pw"], body_pw[:300])

    check("Like: Übersicht mit Passwort ohne Anmeldung gesperrt (403)", like(nc, "c" * 32)[0] == 403 and like(nc, "c" * 32, True)[0] == 403)

    check("Startseite: fünf Kacheln Smart-Alben, aktive Links, Aufrufe, ♥ Likes, Personen (Entscheid 81), Silbentrennung (Entscheid 83)",
          ".hmTiles{display:grid;grid-template-columns:repeat(5,minmax(0,1fr))" in ui and "#viewPanel.home{width:680px" in ui and "@media (max-width:860px){#viewPanel.home{width:100%}}" in ui
          and "#viewPanel.home .hmSteps{grid-template-columns:repeat(3,minmax(0,1fr))}" in ui
          and "hmTile(DEFS.length,'Smart-Alben','alben')+hmTile(L.active??'–','aktive Links','links')" in ui
          and "+hmTile(L.views??'–','Aufrufe','statistik')+hmTile(L.likes??'–','♥ Likes','statistik')+hmTile(pers,'Empfänger','empfaenger')" in ui
          and "@media (max-width:520px){.hmTiles{gap:6px}button.hmTile{padding:8px}.hmTile .v{font-size:18px}.hmTile .l{font-size:12px}}" in ui
          and ".hmTile .l{-webkit-hyphens:auto;hyphens:auto;overflow-wrap:break-word}" in ui and ".hmTile .l{overflow-wrap:anywhere" not in ui)
    check("Tabellen Alben verwalten und Empfänger: Name kürzt, Besitzer/Erstellt/Zuletzt aktiv erst ab 1400 px (Globales Design 1.0.150)",
          ".sat td:nth-child(2),.rct td:nth-child(2){width:100%;max-width:0}" in ui and "@container (max-width:1399px){.sat .own,.rct .lo{display:none}}" in ui
          and '<th data-k="created" class="hs lo">Erstellt</th><th data-k="last" class="hs lo">Zuletzt aktiv</th>' in ui
          and '<th data-k="owner" class="hs own">Besitzer</th>' in ui and '<td class="hs own" translate="no">' in ui)
    check("Einzahl «1 Bibliothek» und «1 Vorschlag verknüpfen», Galerie «Alle Medien» (Globales Design 1.0.150)",
          "${st.roots.length===1?'Bibliothek':'Bibliotheken'} · " in ui and "sug.length===1?'1 Vorschlag verknüpfen':" in ui
          and '<option value="">Alle Medien</option>' in open(os.path.join(os.path.dirname(os.path.abspath(APP)), "gallery.html"), encoding="utf-8").read())
    _en150 = open(os.path.join(os.path.dirname(os.path.abspath(APP)), "texts.en.js"), encoding="utf-8").read()
    check("EN-Texte Abgleich, «+ Source», Chip «Smart album», «Shared links»; «+ Gruppe» ohne leere Klammern (Globales Design 1.0.150)",
          all(x in _en150 for x in ['"Art": "Mode"', '"Exakt": "Exact"', '"Letzter Abgleich": "Last sync"', '"· {0} neu, {1} entfernt": "· {0} new, {1} removed"',
              '"+ Quelle": "+ Source"', '"Geteilte Links": "Shared links"', '"+ Gruppe": "+ Group"', '"Download an": "Download on"', '"Alben mit mindestens einem gültigen Link mit Passwort": "Albums with at least one valid link with password"'])
          and "SAF_TIP[c]?` title=\"${SAF_TIP[c]}\"`" in ui and "dl:'Alben mit mindestens einem gültigen Link mit Download'" in ui
          and "Gruppe ( )" not in ui and "if(b.key==='smart')b.label=stT('Smart-Album','Smart album')" in ui)
    _i18n151 = open(os.path.join(os.path.dirname(os.path.abspath(APP)), "i18n.js"), encoding="utf-8").read()
    check("EN-Zähler mit 1 in der Einzahl, z. B. «1 folder» (Globales Design 1.0.151)",
          'folders: "folder"' in _i18n151 and 'recipients: "recipient"' in _i18n151 and "m[1] + one(out) + m[3]" in _i18n151)
    check("Startseite: unter 600 px «Auf einen Blick» 3 + 2 ohne Silbentrennung, «Mehr in der Hilfe» in Akzentfarbe (Globales Design 1.0.149)",
          "@media (max-width:599px){.hmTiles{grid-template-columns:repeat(3,minmax(0,1fr))}.hmTile .v,.hmTile .l{-webkit-hyphens:none;hyphens:none;overflow-wrap:normal}}" in ui
          and ".hmMore .hmHelp{grid-column:1/-1;font-size:14px;color:var(--acc);text-decoration:underline}" in ui)
    check("Eingabefelder wie Puzzle (Entscheid 85): 6/8 px, Ecken 5 px, Adresse und Zahl dabei, textarea nur vertikal, Platzhalter grau",
          "input[type=url],input[type=number],select,textarea{width:100%;font:inherit;padding:6px 8px;border:1px solid var(--line);border-radius:5px;" in ui
          and "textarea{resize:vertical}select{min-height:2.3em}input::placeholder,textarea::placeholder{color:var(--muted)" in ui
          and "textarea{width:100%;font:inherit;padding:8px;" not in ui
          and "input[type=color]{background:var(--bg);border:1px solid var(--line);border-radius:5px}" in ui and "#viewPanel.full>*,.blade.panel>*{flex-shrink:0}" in ui)

    def hint_ok(res, code, grund):  # Hinweisseite mit Umami (1.0.116): Grund, Pfad /s/, kein Code, CSP mit Umami
        st, pg, hd = res
        csp = hd.get("Content-Security-Policy", "")
        return (st == code and f'data-k="s" data-g="{grund}"' in pg and 'data-auto-track="false"' in pg
                and 'data-before-send="saWait"' in pg and 'data-website-id="id-lnk"' in pg
                and "script-src https://umami.example.test 'sha256-" in csp and "connect-src https://umami.example.test" in csp)
    rq_pf = urllib.request.Request(f"http://127.0.0.1:{LPORT}/s/{nc}", data=b"pw=falsch", headers={"X-Real-IP": "10.8.1.1"})
    try:
        with opener.open(rq_pf) as r_pf: st_pf, body_pf, hd_pf = r_pf.status, r_pf.read().decode(), r_pf.headers
    except urllib.error.HTTPError as e_pf: st_pf, body_pf, hd_pf = e_pf.code, e_pf.read().decode(), e_pf.headers
    check("Hinweisseite Passwort meldet Umami (grund passwort), Formular 200, falsches Passwort 401, ohne Code (1.0.116)",
          hint_ok((st_pw, body_pw, hd_pw), 200, "passwort") and hint_ok((st_pf, body_pf, hd_pf), 401, "passwort")
          and "Passwort falsch" in body_pf and nc not in body_pw.split("<form")[0], (body_pw[:400], body_pf[:200]))
    call("POST", "/api/person", {"code": nc, "pw": ""})
    dz = call("POST", "/api/person/deactivate", {"code": nc})
    check("Hinweisseite nicht aktiv (403 nach Entscheid 52, grund nicht-aktiv), Bild darunter 404 ohne Umami (1.0.116)",
          hint_ok(pub(f"/s/{nc}"), 403, "nicht-aktiv") and pub(f"/s/{nc}/_bild")[0] == 404
          and "umami" not in pub(f"/s/{nc}/_bild")[1])
    check("Person deaktiviert: Übersicht 403 (1.0.116, vorher 410), Album bleibt bei der Person, zweimal abgelehnt (1.0.109)",
          dz["links"] == 1 and not dz["errors"] and pub(f"/s/{nc}")[0] == 403 and who(nc)["off"]
          and len(who(nc)["albums"]) == 1 and "schon" in call_err("POST", "/api/person/deactivate", {"code": nc}), (dz, who(nc)))
    check("Für Person freigeben: deaktivierte Person abgelehnt (1.0.144)",
          "deaktiviert" in call_err("POST", "/api/share/bulk", {"albums": [fest], "action": "share", "code": nc}))
    rz = call("POST", "/api/person/reactivate", {"code": nc})
    check("Person reaktiviert: Übersicht und Album wieder da (1.0.109)",
          rz["links"] == 1 and not rz["errors"] and not who(nc)["off"] and pub(f"/s/{nc}")[0] == 200
          and f"/s/{nc}-party\"" in pub(f"/s/{nc}")[1]
          and "nicht deaktiviert" in call_err("POST", "/api/person/reactivate", {"code": nc}), rz)
    call("POST", "/api/person/rel", {"code": nc, "rel": {"tok1aaaa": "kind"}})
    check("Person: Beziehung gilt in beide Richtungen, Kind ↔ Elternteil (1.0.109)",
          who(nc)["rel"] == {"tok1aaaa": "kind"} and who("tok1aaaa")["rel"].get(nc) == "eltern"
          and "Art" in call_err("POST", "/api/person/rel", {"code": nc, "rel": {"tok1aaaa": "chef"}})
          and "Unbekannte" in call_err("POST", "/api/person/rel", {"code": nc, "rel": {nc: "partner"}}))
    call("POST", "/api/person/rel", {"code": nc, "rel": {}})
    check("Person: Beziehung entfernt, auch bei der anderen (1.0.109)",
          who(nc)["rel"] == {} and nc not in who("tok1aaaa")["rel"])
    # Personen als CSV (1.0.114): Export, Vorschau, Übernehmen; Immich-Geburtstag nur bei verknüpften Personen
    lc = call("POST", "/api/recipients/new", {"name": "Lina Csv"})["code"]
    call("POST", "/api/person/link", {"code": lc, "person": bid})
    call("POST", "/api/person", {"code": lc, "birth": "1985-03-04", "phone": "044 111 11 11"})
    rq = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/persons.csv", headers={"Cookie": f"sa_session={COOKIE}"})
    with urllib.request.urlopen(rq) as pcsv_r:
        pcsv_b, pcsv_h = pcsv_r.read(), pcsv_r.headers
    pcsv_l = pcsv_b.decode("utf-8-sig").splitlines()
    pcsv_rows = {l.split(";")[0]: l.split(";") for l in pcsv_l[1:]}
    check("Personen-CSV: Export mit BOM, Strichpunkt, Kopf und Feldern als Download (1.0.114)",
          pcsv_b.startswith(b"\xef\xbb\xbf") and pcsv_l[0] == "ID;Name;Vorname;Nachname;Gruppe;Anrede;Geburtstag;Telefon;E-Mail"
          and pcsv_rows.get(nc) == [nc, who(nc)["name"], "", "", "", "", "1990-05-01", "079 000 00 00", "nina@example.test"]
          and pcsv_rows.get(lc) == [lc, "Lina Csv", "", "", "", "", "1985-03-04", "044 111 11 11", ""] and "tok1aaaa" in pcsv_rows
          and "attachment" in (pcsv_h.get("Content-Disposition") or "") and "text/csv" in (pcsv_h.get("Content-Type") or ""), pcsv_l[:4])
    imm_birth = lambda: (call("GET", f"/api/people/{bid}", base=M).get("birthDate") or "")[:10]
    imm_before = imm_birth()
    csv_in = "﻿ID;Name;Geburtstag;Telefon;E-Mail\r\n" + "\r\n".join([
        f"{nc};{who(nc)['name']};01.06.1990;;nina@example.test",          # Geburtstag TT.MM.JJJJ, Telefon löschen
        f"{lc};Lina Neu;1985-13-40;044 222 22 22;lina@example.test",      # Datum ungültig, Rest gilt
        "gibtsnicht1;Fremd;;;",                                            # unbekannte ID
        ";Ohne ID;;;",                                                     # leere ID
        ";;;;",                                                            # leere Zeile: still übergangen
        f"{nc};Doppelt;;;",                                                # doppelte ID
    ]) + "\r\n"
    pv = call("POST", "/api/persons/csv/preview", {"csv": csv_in})
    pv_p = {p["code"]: p for p in pv["people"]}
    pv_ch = lambda c: {x["field"]: (x["old"], x["new"]) for x in pv_p[c]["changes"]}
    check("Personen-CSV: Vorschau mit Änderung, Löschen per leerer Zelle und TT.MM.JJJJ (1.0.114)",
          pv_ch(nc) == {"birth": ("1990-05-01", "1990-06-01"), "phone": ("079 000 00 00", "")} and not pv_p[nc]["errors"]
          and pv_p[nc]["immich"] is False, pv_p.get(nc))
    check("Personen-CSV: Vorschau meldet ungültiges Datum, übrige Änderungen der Zeile bleiben (1.0.114)",
          pv_ch(lc) == {"name": ("Lina Csv", "Lina Neu"), "phone": ("044 111 11 11", "044 222 22 22"), "email": ("", "lina@example.test")}
          and [e["field"] for e in pv_p[lc]["errors"]] == ["birth"] and pv_p[lc]["immich"] is False and pv["errors"] == 1, pv_p.get(lc))
    check("Personen-CSV: unbekannte, leere und doppelte ID übergangen mit Grund (1.0.114)",
          [(s["id"], s["reason"]) for s in pv["skipped"]] == [("gibtsnicht1", "Unbekannte ID"), ("", "ID fehlt"), (nc, "ID doppelt, es gilt Zeile 2")]
          and pv["rows"] == 5 and "Doppelt" != who(nc)["name"], pv["skipped"])
    check("Personen-CSV: Vorschau ändert nichts (1.0.114)", who(nc)["birth"] == "1990-05-01" and who(lc)["name"] == "Lina Csv"
          and imm_birth() == imm_before)
    check("Personen-CSV: ohne Spalte ID abgelehnt, Zukunft und E-Mail geprüft (1.0.114)",
          "ID" in call_err("POST", "/api/persons/csv/preview", {"csv": "Name;Telefon\nx;y\n"})
          and [e["msg"] for e in call("POST", "/api/persons/csv/preview", {"csv": f"ID;Geburtstag;E-Mail\n{nc};2999-01-01;kaputt\n"})["people"][0]["errors"]]
          == ["liegt in der Zukunft", "ungültig"])
    proto_n = len(call("GET", "/api/protocol")["entries"])
    ap = call("POST", "/api/persons/csv/apply", {"csv": csv_in})
    check("Personen-CSV: Übernehmen schreibt gültige Werte, ungültiges Datum bleibt (1.0.114)",
          ap["changed"] == 2 and ap["immich"] == 0 and not ap["failed"]
          and who(nc)["birth"] == "1990-06-01" and who(nc)["phone"] == "" and who(nc)["email"] == "nina@example.test"
          and who(lc)["name"] == "Lina Neu" and who(lc)["birth"] == "1985-03-04" and who(lc)["email"] == "lina@example.test"
          and not any(p["code"] == "gibtsnicht1" for p in call("GET", "/api/share")["people"]), (ap, who(nc), who(lc)))
    pe = call("GET", "/api/protocol")["entries"]
    check("Personen-CSV: ein Protokoll-Eintrag pro geänderter Person (1.0.114)",
          len(pe) - proto_n == 2 and any(e["what"] == "Angaben von 'Lina Neu' aus CSV übernommen: Name (vorher 'Lina Csv'), Telefon geändert, E-Mail geändert"
                                         for e in pe[:2]), [e["what"] for e in pe[:3]])
    check("Personen-CSV: Geburtstag der unverknüpften Person nicht an Immich (1.0.114)", imm_birth() == imm_before)
    ap2 = call("POST", "/api/persons/csv/apply", {"csv": f"ID;Geburtstag\n{lc};7.8.1986\n{nc};\n"})
    check("Personen-CSV: Geburtstag der verknüpften Person auch an Immich, Löschen nur in der App (1.0.114)",
          ap2["changed"] == 2 and ap2["immich"] == 1 and who(lc)["birth"] == "1986-08-07" and imm_birth() == "1986-08-07"
          and who(nc)["birth"] == "" and who(nc)["phone"] == "" and who(lc)["name"] == "Lina Neu", (ap2, imm_birth()))
    check("Personen-CSV: zweites Übernehmen findet nichts mehr (1.0.114)",
          call("POST", "/api/persons/csv/apply", {"csv": f"ID;Geburtstag\n{lc};1986-08-07\n"})["changed"] == 0)
    check("Personen-CSV: neue Person ohne Name abgelehnt, Komma-Datei gelesen (1.0.114)",
          call("POST", "/api/persons/csv/preview", {"csv": f"ID;Name\n{lc};\n"})["people"][0]["errors"][0]["msg"] == "darf nicht leer sein"
          and call("POST", "/api/persons/csv/preview", {"csv": f"ID,Telefon\n{lc},055 1\n"})["people"][0]["changes"][0]["new"] == "055 1")
    call("POST", "/api/person/link", {"code": lc, "person": ""})
    call("PUT", f"/api/people/{bid}", {"birthDate": imm_before or None}, base=M)
    call("DELETE", f"/api/recipients/{lc}")
    # Vor- und Nachname, Gruppen mit Anrede und Mitgliedern (1.0.125)
    fa = call("POST", "/api/recipients/new", {"first": "Zora", "last": "Abc", "email": "zora@example.test"})["code"]
    check("Name: neue Person mit Vor- und Nachname, Anzeigename folgt, Vorname Pflicht (1.0.125)",
          who(fa)["label"] == "Zora Abc" and who(fa)["first"] == "Zora" and who(fa)["lastName"] == "Abc" and not who(fa)["group"]
          and "Vorname" in call_err("POST", "/api/recipients/new", {"last": "Ohne"}), who(fa))
    call("POST", "/api/person", {"code": fa, "first": "Zoe"})
    check("Name: Vorname geändert, Anzeigename folgt «Vorname Nachname» (1.0.125)", who(fa)["label"] == "Zoe Abc", who(fa))
    call("POST", "/api/person", {"code": fa, "name": "Zoe die Grosse"})
    call("POST", "/api/person", {"code": fa, "last": "Xyz"})
    check("Name: eigener Anzeigename bleibt, Vorname leeren abgelehnt (1.0.125)",
          who(fa)["label"] == "Zoe die Grosse" and who(fa)["lastName"] == "Xyz"
          and "Vorname fehlt" in call_err("POST", "/api/person", {"code": fa, "first": " "}), who(fa))
    gr = call("POST", "/api/recipients/new", {"name": "Familie Abc", "group": True, "greet": "Hallo zäme"})["code"]
    check("Gruppe: angelegt mit Anrede, ohne Vorname, Name Pflicht (1.0.125)",
          who(gr)["group"] and who(gr)["greet"] == "Hallo zäme" and who(gr)["first"] == "" and who(gr)["suggest"] is None
          and "Gruppe" in call_err("POST", "/api/recipients/new", {"group": True}), who(gr))
    mb = call("POST", "/api/recipients/new", {"first": "Max", "into": gr})["code"]
    mm = call("POST", "/api/person/members", {"code": gr, "members": [mb, fa]})
    check("Gruppe: «+ Mitglied» neu und bestehend, Zeile Gruppen beim Mitglied (1.0.125)",
          mm["members"] == [mb, fa] and who(gr)["members"] == [mb, fa] and who(fa)["groups"] == [gr] and who(mb)["groups"] == [gr], (mm, who(gr)))
    check("Gruppe: Mail je Mitglied mit «Hallo Vorname», ohne E-Mail übersprungen (1.0.125)",
          [(x["code"], x["greet"]) for x in mm["mail"]["to"]] == [(fa, "Hallo Zoe")]
          and [x["code"] for x in mm["mail"]["missing"]] == [mb] and mm["mail"]["greet"] == "Hallo zäme", mm["mail"])
    g2 = call("POST", "/api/recipients/new", {"name": "Clique", "group": True})["code"]
    check("Gruppe: Gruppe als Mitglied, sich selbst, Mitglieder bei Person, Mitglied wird Gruppe – abgelehnt (1.0.125)",
          "Mitglied einer Gruppe" in call_err("POST", "/api/person/members", {"code": gr, "members": [g2]})
          and "Unbekannte" in call_err("POST", "/api/person/members", {"code": gr, "members": [gr]})
          and "Nur Gruppen" in call_err("POST", "/api/person/members", {"code": fa, "members": [mb]})
          and "Mitglied einer Gruppe" in call_err("POST", "/api/person", {"code": mb, "group": True})
          and "Mitglieder" in call_err("POST", "/api/person", {"code": gr, "group": False}))
    check("Gruppe: keine Immich-Person (1.0.125)", "Gruppen" in call_err("POST", "/api/person/link", {"code": gr, "person": bid}))
    fd = call("GET", f"/api/person?code={fa}")
    check("Mail: Person «Hallo Vorname» (1.0.125)", fd["mail"]["greet"] == "Hallo Zoe"
          and fd["mail"]["to"][0]["email"] == "zora@example.test", fd["mail"])
    order = [p["code"] for p in call("GET", "/api/share")["people"] if p["code"] in (fa, mb)]
    check("Liste: Sortierung nach Vorname (Max vor Zoe) (1.0.125)", order == [mb, fa], order)
    rq = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/persons.csv", headers={"Cookie": f"sa_session={COOKIE}"})
    with urllib.request.urlopen(rq) as pcsv_r:
        g_rows = {l.split(";")[0]: l.split(";") for l in pcsv_r.read().decode("utf-8-sig").splitlines()[1:]}
    check("CSV: Spalten Vorname, Nachname, Gruppe, Anrede (1.0.125)",
          g_rows[fa][2:6] == ["Zoe", "Xyz", "", ""] and g_rows[gr][2:6] == ["", "", "ja", "Hallo zäme"], (g_rows.get(fa), g_rows.get(gr)))
    gp = call("POST", "/api/persons/csv/preview", {"csv": f"ID;Vorname;Nachname;Gruppe;Anrede\n{fa};;Neu;;\n{mb};Maxi;;ja;\n{gr};;;ja;Hoi\n{g2};;;vielleicht;\n"})
    gpp = {p["code"]: p for p in gp["people"]}
    check("CSV: Vorname leeren, Mitglied als Gruppe und «vielleicht» abgelehnt, Anrede der Gruppe übernommen (1.0.125)",
          [e["field"] for e in gpp[fa]["errors"]] == ["first"] and [c["field"] for c in gpp[fa]["changes"]] == ["last"]
          and [e["field"] for e in gpp[mb]["errors"]] == ["group"] and [c["new"] for c in gpp[mb]["changes"]] == ["Maxi"]
          and [(c["field"], c["new"]) for c in gpp[gr]["changes"]] == [("greet", "Hoi")]
          and [e["msg"] for e in gpp[g2]["errors"]] == ["ja oder leer"], gp)
    ga = call("POST", "/api/persons/csv/apply", {"csv": f"ID;Vorname;Anrede\n{mb};Maxi;\n{gr};;Hoi\n"})
    check("CSV: Übernehmen schreibt Vorname und Anrede (1.0.125)", ga["changed"] == 2 and who(mb)["first"] == "Maxi"
          and who(gr)["greet"] == "Hoi", (ga, who(mb), who(gr)))
    npn = call("GET", "/api/persons/names")["people"]
    npx = {x["code"]: x for x in npn}
    check("Prüfliste: nur Personen ohne Vornamen, keine Gruppen, Vorschlag aufgeteilt (1.0.125)",
          gr not in npx and fa not in npx and npx.get(nc, {}).get("first") == "Neu" and npx[nc]["last"] == "Nina"
          and npx[nc]["why"] == "", npn[:5])
    nap = call("POST", "/api/persons/names", {"people": [{"code": nc, "first": "Nina", "last": "Neu"}, {"code": "gibtsnicht", "first": "X"}]})
    check("Prüfliste: Übernehmen setzt Vor-/Nachname, Anzeigename bleibt, Unbekannte gemeldet (1.0.125)",
          nap["changed"] == 1 and len(nap["failed"]) == 1 and who(nc)["first"] == "Nina" and who(nc)["label"] == "Neu Nina", (nap, who(nc)))
    call("POST", "/api/person/link", {"code": fa, "person": bid})
    check("Name-Abgleich: Immich-Name anders → diff (1.0.125)", call("GET", f"/api/person?code={fa}")["sync"]["name"] == "diff")
    sp = call("POST", "/api/person/sync", {"code": fa, "what": "name", "dir": "pull"})
    check("Name aus Immich: Anzeigename und Vor-/Nachname übernommen (1.0.125)", sp["sync"]["name"] == "same"
          and who(fa)["label"] == bname and who(fa)["first"] == bname.split()[0], (sp["sync"], who(fa)))
    call("POST", "/api/person", {"code": fa, "name": "Zoe Push"})
    call("POST", "/api/person/sync", {"code": fa, "what": "name", "dir": "push"})
    check("Name an Immich: Anzeigename übergeben (1.0.125)", call("GET", f"/api/people/{bid}", base=M)["name"] == "Zoe Push")
    call("PUT", f"/api/people/{bid}", {"name": bname}, base=M)
    call("POST", "/api/person/link", {"code": fa, "person": ""})
    call("DELETE", f"/api/recipients/{mb}")
    check("Löschen: Person fällt aus der Gruppe (1.0.125)", who(gr)["members"] == [fa], who(gr))
    call("DELETE", f"/api/recipients/{gr}")
    check("Löschen: Gruppe weg, Mitglied bleibt ohne Gruppe (1.0.125)", who(fa)["groups"] == []
          and not any(p["code"] == gr for p in call("GET", "/api/share")["people"]))
    call("DELETE", f"/api/recipients/{fa}")
    call("DELETE", f"/api/recipients/{g2}")
    check("Person: Smart-Album nur mit verknüpfter Immich-Person (1.0.109)",
          "Zuerst" in call_err("POST", "/api/person/sa", {"code": nc, "def": dd0_any["id"]})
          if (dd0_any := next(iter(call("GET", "/api/defs")["defs"]), None)) else False)
    check("Neue Person mit Alben: nicht löschbar", "Zuerst" in call_err("DELETE", f"/api/recipients/{nc}"))
    check("Älterer Code: nicht löschbar", "Nur hier" in call_err("DELETE", "/api/recipients/tok1aaaa"))
    call("DELETE", "/api/share/" + next(l["id"] for l in mock()["links"] if l["albumId"] == fest2))
    call("DELETE", f"/api/recipients/{nc}")
    check("Hinweisseite unbekannt (404, grund ungueltig) und Basisadresse /s/ (grund basis), Bild ohne Umami (1.0.116)",
          hint_ok(pub(f"/s/{nc}"), 404, "ungueltig") and hint_ok(pub(f"/s/{nc}/weg"), 404, "ungueltig")
          and hint_ok(pub("/s/"), 404, "basis") and "umami" not in pub(f"/s/{nc}/_bild")[1]
          and "umami" not in pub("/og/unbekannt.jpg")[1])
    check("Neue Person gelöscht: Übersicht weg", pub(f"/s/{nc}")[0] == 404
          and not any(p["code"] == nc for p in call("GET", "/api/share")["people"]))
    call("DELETE", f"/api/debug/albums/{fest2}", base=M)
    # Code stilllegen: Immich-Links weg, Code gesperrt, auch erneutes Übernehmen legt nichts an
    check("Stilllegen: unbekannter Code abgelehnt", "Unbekannte" in call_err("POST", "/api/retire-code", {"code": "xxx"}))
    dd0 = next(d for d in call("GET", "/api/defs")["defs"] if d["id"] == r["id"])
    tok2_label = next(p["label"] for p in call("GET", "/api/share")["people"] if p["code"] == "tok2aaaa")
    check("Vor Stilllegen: tok2 aktiv", pub("/s/tok2aaaa")[0] == 200 and any(l["slug"] == "tok2aaaa-anna" for l in mock()["links"]))
    # Personen-Album direkt unter dem Code geteilt (Slug ohne Album-Zusatz)
    call("POST", "/api/shared-links", {"type": "ALBUM", "albumId": dd0["albumId"], "slug": "tok2aaaa"}, base=M)
    rt = call("POST", "/api/retire-code", {"code": "tok2aaaa"})
    dd = next(d for d in call("GET", "/api/defs")["defs"] if d["id"] == r["id"])
    check("Stilllegen: pro gelöschtem Link ein Protokolleintrag mit Album und Person (1.0.101)",
          sum(e["what"].startswith("Link von '") and e["what"].endswith(f"('{tok2_label}' gelöscht)")
              and e.get("person") == tok2_label for e in call("GET", "/api/protocol")["entries"]) == rt["links"])
    check("Stilllegen: Links gelöscht, Übersicht 404, nicht mehr in Auswahl und Block",
          rt["links"] >= 1 and not rt["errors"] and not any(l["slug"] == "tok2aaaa" or l["slug"].startswith("tok2aaaa-") for l in mock()["links"])
          and pub("/s/tok2aaaa")[0] == 404 and pub("/s/tok2aaaa/anna")[0] == 404
          and not any(p["code"] == "tok2aaaa" for p in call("GET", "/api/share")["people"])
          and not any(x["url"].endswith("tok2aaaa-anna") for x in dd.get("extraLinks", [])), rt)
    call("POST", f"/api/defs/{dd['id']}/sync")
    wait_sync(dd["id"], (dd.get("lastAdded"), dd.get("lastRemoved"), dd.get("lastCount")))
    check("Stilllegen: Abgleich legt keinen Link an, andere Codes bleiben", not any(l["slug"].startswith("tok2aaaa-") for l in mock()["links"])
          and pub("/s/tok1aaaa")[0] == 200)
    check("Stilllegen: zweites Mal unbekannt", "Unbekannte" in call_err("POST", "/api/retire-code", {"code": "tok2aaaa"}))
    sr = call("GET", "/api/share")
    check("Personen-Liste: stillgelegter Code mitgeliefert, Label ohne vollen Code (1.0.101)",
          [r for r in sr.get("retired", []) if r["code"] == "tok2aaaa"] and all(set(r) == {"code", "label", "pic"} for r in sr["retired"])
          and next(r for r in sr["retired"] if r["code"] == "tok2aaaa")["label"] == tok2_label != "tok2aaaa"
          and not any(p["code"] == "tok2aaaa" for p in sr["people"]), sr.get("retired"))
    # Sperre: 10 ungültige Links von derselben IP -> 429, auch für gültige; andere IPs nicht betroffen
    bad = [pub(f"/s/sa{i:016d}", ip="203.0.113.7")[0] for i in range(10)]
    check("Sperre nach 10 ungültigen Links", bad == [404] * 10 and pub("/s/tok1aaaa", ip="203.0.113.7")[0] == 429
          and pub("/s/tok1aaaa", ip="203.0.113.8")[0] == 200, bad)
    check("Sperre 429: Seite meldet Umami mit grund passwort, Bild nicht, Code nirgends (1.0.116, Entscheid 52)",
          hint_ok(pub("/s/tok1aaaa", ip="203.0.113.7"), 429, "passwort") and "tok1aaaa" not in pub("/s/tok1aaaa", ip="203.0.113.7")[1]
          and pub("/s/tok1aaaa/_bild", ip="203.0.113.7")[0] == 429 and "umami" not in pub("/s/tok1aaaa/_bild", ip="203.0.113.7")[1])
    check("Unbekanntes wird 404", [pub(p)[0] for p in ("/s/tok3aaaa", "/s/tok1aaaa/gross", "/", "/api/pp-albums", "/api/defs", "/s/")]
          == [404] * 6)

    # Aufräumen: Alben und Links weg, ohne link_codes.json keine Codes
    for x in (old, decoy, gross): call("DELETE", f"/api/debug/albums/{x}", base=M)
    for x in (r["id"], r2["id"]): call("DELETE", f"/api/defs/{x}?album=1")
    for l in list(mock()["links"]): call("DELETE", f"/api/shared-links/{l['id']}", base=M)
    json.dump({}, open(os.path.join(data, "pp_albums.json"), "w", encoding="utf-8"))
    os.remove(codes_file)
    call("GET", "/api/share")
    check("Link-Codes: ohne link_codes.json keine Codes, Übersicht weg", not os.path.exists(codes_file)
          and pub("/s/tok1aaaa")[0] == 404)
    with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{PORT}/api/assets/a1/thumb", headers={"Cookie": f"sa_session={COOKIE}"})) as r:
        check("Foto-Vorschau durchgereicht", r.read() == b"WEBPa1" and r.headers["Content-Type"] == "image/webp")
    try:
        urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{PORT}/api/assets/a99999/thumb", headers={"Cookie": f"sa_session={COOKIE}"}))
        _tc = 200
    except urllib.error.HTTPError as e:
        _tc = e.code
    check("Foto-Vorschau: fehlt das Bild in Immich, 404 statt 502 (1.0.148)", _tc == 404, _tc)


    # --- Öffentliche Galerie ------------------------------------------------------------
    sys.path.insert(0, os.path.dirname(os.path.abspath(APP)))
    import gallery as _g
    _as = [{"originalPath": p} for p in ("/mnt/x/A/1.jpg", "/mnt/x/B/c/2.jpg", "/upload/library/3.jpg")]
    check("Galerie: ohne passende Bibliothek die Wurzel aus den Pfaden (1.0.144)",
          _g.lib_roots([], _as) == ["/mnt/x"] and _g.lib_roots(["/falsch"], _as) == ["/mnt/x"] and _g.lib_roots(["/mnt/x"], _as) == ["/mnt/x"]
          and [_g.album_of(x["originalPath"], ["/mnt/x"]) for x in _as] == ["A", "B", ""], _g.lib_roots([], _as))
    def gal_wait(before):
        for _ in range(100):
            g = call("GET", "/api/gallery")
            if not g["status"]["running"] and g["status"]["lastRun"] != before:
                return g
            time.sleep(0.1)
        return g

    def gweb(path, headers=None):
        rq = urllib.request.Request(f"http://127.0.0.1:{GPORT}{path}", headers=headers or {})
        try:
            with urllib.request.urlopen(rq) as r: return r.status, r.read(), r.headers
        except urllib.error.HTTPError as e: return e.code, e.read(), e.headers

    def gidx(): return json.loads(gweb("/index.json")[1])

    def glinks(): return {x["albumId"]: x for x in mock()["links"] if (x.get("slug") or "").startswith("galerie-")}
    mb = f"http://127.0.0.1:{MOCK}"
    pub1 = call("POST", "/api/albums", {"albumName": "Public"}, base=mb)["id"]
    pub2 = call("POST", "/api/albums", {"albumName": "Public 2"}, base=mb)["id"]
    call("PUT", f"/api/albums/{pub1}/assets", {"ids": [f"a{i}" for i in range(1, 31)]}, base=mb)
    call("PUT", f"/api/albums/{pub2}/assets", {"ids": [f"a{i}" for i in range(25, 41)]}, base=mb)
    g = call("GET", "/api/gallery")
    check("Galerie: Standard leer, Download aus, Alben zur Auswahl", g["config"]["albums"] == [] and g["config"]["download"] is False
          and {pub1, pub2} <= {a["id"] for a in g["albums"]} and g["url"] == "https://public.example.test", g["config"])
    check("Galerie: ohne Abgleich leerer Index", gidx()["assets"] == [] and gweb("/")[0] == 200)
    check("Galerie: ungültige Album-ID abgelehnt", "400" in call_err("POST", "/api/gallery", {"albums": ["../x"]}))
    before = g["status"]["lastRun"]
    call("POST", "/api/gallery", {"title": "Familie <Heckly>", "albums": [pub1, pub2], "stripDate": True})
    g = gal_wait(before)
    idx, links = gidx(), glinks()
    names = {a["name"]: a for a in idx["albums"]}
    # a1–a40 ohne a6 (versteckt), a7 (Papierkorb) und a8 (gesperrt), a25–a30 in beiden Alben nur einmal
    check("Galerie: Fotos aus beiden Alben, jedes einmal", len(idx["assets"]) == 37 and g["status"]["photos"] == 37
          and len({a[0] for a in idx["assets"]}) == 37 and not g["status"]["errors"], (len(idx["assets"]), g["status"]))
    check("Galerie: oberster Ordner = Album, Datum abgeschnitten, Rest unter „Weitere Fotos“",
          set(names) == {"Ferien Tessin", "Skiferien", "Familie", "Weitere Fotos"}
          and names["Ferien Tessin"]["slug"] == "2024-06-ferien-tessin" and names["Weitere Fotos"]["count"] == 4, list(names))
    import gallery
    dn = {n: gallery.display_name(n, True) for n in ("2026 10 30 - Caumasee", "2024-06 Ferien", "2023_01_15 Ski", "2024 Rom",
                                                      "Zurich by Roger", "Recents", "PhotoSync", "2024", "1000 Seen",
                                                      "9999 99 98 - Zurich by Roger", "_Zurich")}
    check("Galerie: Datum vorne auch mit Leerzeichen erkannt, Namen ohne Datum unverändert", dn == {
        "2026 10 30 - Caumasee": "Caumasee", "2024-06 Ferien": "Ferien", "2023_01_15 Ski": "Ski", "2024 Rom": "Rom",
        "Zurich by Roger": "Zurich by Roger", "Recents": "Recents", "PhotoSync": "PhotoSync", "2024": "2024",
        "1000 Seen": "1000 Seen", "9999 99 98 - Zurich by Roger": "Zurich by Roger", "_Zurich": "_Zurich"} and gallery.display_name("2026 10 30 - Caumasee", False) == "2026 10 30 - Caumasee", dn)
    a = {x[0]: x for x in idx["assets"]}
    check("Galerie: Seitenverhältnis mit Drehung, Video erkannt, neueste zuerst",
          a["a3"][3] == 0.75 and a["a2"][3] == 1.333 and a["a17"][4] == 1 and a["a1"][4] == 0
          and idx["assets"] == sorted(idx["assets"], key=lambda r: r[2], reverse=True), (a["a3"], a["a2"], a["a17"]))
    check("Galerie: je Album ein Link, ohne Download und Metadaten", set(links) == {pub1, pub2}
          and all(not x["allowDownload"] and not x["showMetadata"] for x in links.values())
          and all(re.fullmatch(r"galerie-[0-9a-f]{24}", x["slug"]) for x in links.values()), links)
    raw = gweb("/index.json")[1].decode()
    check("Galerie: keine Pfade, kein GPS, keine Keys im Index", "/mnt/" not in raw and "upload" not in raw and "latitude" not in raw
          and idx["geo"] == {} and all(x[6] == 0 for x in idx["assets"])
          and not any(x["key"] in raw or x["slug"] in raw for x in links.values()) and "immich" not in raw and "links" not in idx, raw[:200])
    # Bilder und Videos über den Galerie-Server: nur Fotos der Galerie, Immich sieht nur den Link, nie den API-Key
    nv, vid = next(x[0] for x in idx["assets"] if not x[4]), next(x[0] for x in idx["assets"] if x[4])
    t, pv, t2 = gweb(f"/thumb/{nv}"), gweb(f"/preview/{nv}"), gweb(f"/thumb/{nv}")
    seen = [x for x in mock()["media"] if x[0] == nv]
    check("Galerie: Vorschaubilder vom Galerie-Server, über den Link ohne API-Key, im RAM zwischengespeichert",
          t[0] == 200 and t[1] == f"WEBP{nv}-thumbnail".encode() and t[2]["Content-Type"] == "image/webp"
          and "max-age=86400" in t[2]["Cache-Control"] and pv[1] == f"WEBP{nv}-preview".encode() and t2[1] == t[1]
          and seen == [[nv, "thumbnail", None]] * 2, (t[:2], pv[:2], seen))
    v, vf = gweb(f"/video/{vid}", {"Range": "bytes=10-19"}), gweb(f"/video/{vid}")
    check("Galerie: Video gestreamt, Spulen mit Range",
          v[0] == 206 and v[1] == bytes(range(10, 20)) and v[2]["Content-Range"] == "bytes 10-19/1000" and v[2]["Content-Type"] == "video/mp4"
          and vf[0] == 200 and vf[1] == bytes(range(250)) * 4 and vf[2]["Content-Length"] == "1000"
          and gweb(f"/video/{vid}", {"Range": "bytes=2000-"})[0] == 416, (v[0], v[2].items()))
    check("Galerie: nichts ausserhalb der Galerie über den Galerie-Server",
          all(gweb(x)[0] == 404 for x in (f"/video/{nv}", "/thumb/a6", "/thumb/a45", "/preview/a1000", "/thumb/", "/thumb/a1/x",
                                          "/original/a1", f"/thumb/{nv}%2F..")), [gweb(x)[0] for x in ("/thumb/a6", "/thumb/a45")])
    # Slugs bis 1.0.21 (12 Zeichen, standen im Browser): beim nächsten Abgleich ersetzt, Link-ID bleibt
    l2 = links[pub2]
    call("PATCH", f"/api/shared-links/{l2['id']}", {"slug": "galerie-0123456789ab", "allowDownload": False, "showMetadata": False}, base=mb)
    before = g["status"]["lastRun"]
    call("POST", "/api/gallery/sync")
    g = gal_wait(before)
    n2 = glinks()[pub2]
    check("Galerie: kurzer Slug einmal durch langen ersetzt, Bilder laufen weiter",
          n2["id"] == l2["id"] and re.fullmatch(r"galerie-[0-9a-f]{24}", n2["slug"]) and n2["slug"] != l2["slug"]
          and gweb("/thumb/a35")[0] == 200 and gidx() == idx and not g["status"]["errors"], (n2, g["status"]))
    st, body, hd = gweb("/a/2024-06-ferien-tessin")
    check("Galerie: Seite mit CSP, noindex, Titel escaped", st == 200 and "img-src 'self' data:" in hd["Content-Security-Policy"]
          and "media-src 'self';" in hd["Content-Security-Policy"] and env["IMMICH_URL"].encode() not in body and b"/api/" not in body
          and "immich" not in hd["Content-Security-Policy"]
          and "noindex" in hd["X-Robots-Tag"] and b"Familie &lt;Heckly&gt;" in body and gweb("/p/a1")[0] == 200 and gweb("/a/familie/p/a1")[0] == 200
          and gweb("/gallery.js")[0] == 200, hd["Content-Security-Policy"])
    # App-Symbol: in der Verwaltung hochladen, Galerie liefert es aus und verlinkt es im Kopf der Seite
    png = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4
    no_icon = gweb("/apple-touch-icon.png")[0] == 404 and b"apple-touch-icon" not in body and call("GET", "/api/gallery")["icon"] == ""
    v = call("POST", "/api/gallery/icon", {"data": base64.b64encode(png).decode()})["icon"]
    ic, page = gweb("/apple-touch-icon.png"), gweb("/")[1].decode()
    check("Galerie: App-Symbol hochgeladen, ausgeliefert und im Kopf der Seite verlinkt",
          no_icon and len(v) == 10 and ic[0] == 200 and ic[1] == png and ic[2]["Content-Type"] == "image/png"
          and f'<link rel="apple-touch-icon" href="/apple-touch-icon.png?v={v}">' in page
          and gweb("/apple-touch-icon-precomposed.png")[1] == png and call("GET", "/api/gallery")["icon"] == v
          and urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{PORT}/api/gallery/icon",
                                     headers={"Cookie": f"sa_session={COOKIE}"})).read() == png, (v, ic[0], page[:600]))
    check("Galerie: App-Symbol nur PNG/JPG bis 1 MB, altes bleibt",
          "400" in call_err("POST", "/api/gallery/icon", {"data": base64.b64encode(b"GIF89a....").decode()})
          and "400" in call_err("POST", "/api/gallery/icon", {"data": base64.b64encode(png + bytes(1024 * 1024)).decode()})
          and "400" in call_err("POST", "/api/gallery/icon", {"data": "kein base64!"})
          and gweb("/apple-touch-icon.png")[1] == png)
    call("POST", "/api/gallery/icon", {"data": ""})
    check("Galerie: App-Symbol entfernt", gweb("/apple-touch-icon.png")[0] == 404 and b"apple-touch-icon" not in gweb("/")[1]
          and call("GET", "/api/gallery")["icon"] == "")
    check("Umami: Galerie mit eigener Website-ID, ohne Suchtext in der Adresse, per CSP erlaubt",
          '<script defer src="https://umami.example.test/script.js" data-website-id="id-gal" data-exclude-search="true">' in body.decode()
          and "script-src 'self' https://umami.example.test;" in hd["Content-Security-Policy"]
          and "connect-src 'self' https://umami.example.test;" in hd["Content-Security-Policy"], hd["Content-Security-Policy"])
    st, svg, hd = gweb("/qr.svg?p=" + urllib.parse.quote("/a/familie/p/a3?view=tiles"))
    import auth
    check("Galerie: QR-Code für die eigene Adresse, fremde Adressen abgelehnt",
          st == 200 and hd["Content-Type"] == "image/svg+xml" and svg.decode() == auth.qr_svg("https://public.example.test/a/familie/p/a3?view=tiles")
          and all(gweb("/qr.svg?p=" + urllib.parse.quote(x))[0] == 400 for x in ("https://evil.test/", "//evil.test", "", "/" + "x" * 200))
          and "img-src 'self' data:" in hd["Content-Security-Policy"], st)
    def gpost(path, body, headers=None):
        rq = urllib.request.Request(f"http://127.0.0.1:{GPORT}{path}", data=json.dumps(body).encode(), method="POST",
                                    headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(rq) as r: return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e: return e.code, None
    hid = idx["assets"][0][0]
    h1, h2 = gpost("/heart", {"id": hid}), gpost("/heart", {"id": hid, "on": True}, {"X-Real-IP": "10.0.0.2"})
    h3 = gpost("/heart", {"id": hid, "on": False})
    hs = json.loads(gweb("/hearts.json")[1])
    top = call("GET", "/api/gallery")["status"]["hearts"]
    check("Galerie: Herz setzen und zurücknehmen, Zähler in hearts.json und in der Verwaltung",
          h1 == (200, {"n": 1}) and h2 == (200, {"n": 2}) and h3 == (200, {"n": 1}) and hs == {hid: 1}
          and top[0]["id"] == hid and top[0]["n"] == 1 and top[0]["date"] == idx["assets"][0][2], (h1, h2, h3, hs, top))
    check("Galerie: Herz nur für Fotos der Galerie, nur von der eigenen Seite",
          gpost("/heart", {"id": "gibtsnicht"})[0] == 400 and gpost("/heart", {"x": 1})[0] == 400
          and gpost("/heart", {"id": hid}, {"Origin": "https://evil.test"})[0] == 403 and gpost("/hearts.json", {})[0] == 404
          and json.loads(gweb("/hearts.json")[1]) == {hid: 1})
    lim = [gpost("/heart", {"id": hid, "on": k % 2 == 0}, {"X-Real-IP": "10.9.9.9"})[0] for k in range(201)]
    check("Galerie: höchstens 200 Herz-Klicks pro IP und Tag", lim[:200] == [200] * 200 and lim[200] == 429
          and gpost("/heart", {"id": hid, "on": False}, {"X-Real-IP": "10.9.9.8"})[0] == 200, lim[195:])
    check("Galerie: Verwaltung und API nicht auf dem öffentlichen Port", gweb("/api/defs")[0] == 404 and gweb("/api/gallery")[0] == 404
          and gweb("/login")[0] == 404 and gweb("/a/x/y")[0] == 404)
    st, gz, hd = gweb("/index.json", {"Accept-Encoding": "gzip"})
    import gzip
    check("Galerie: Index gzip und ETag", hd.get("Content-Encoding") == "gzip" and json.loads(gzip.decompress(gz)) == idx
          and gweb("/index.json", {"If-None-Match": hd["ETag"]})[0] == 304)
    lid = links[pub1]["id"]
    check("Galerie: Link unter Teilen nicht löschbar", "nicht entfernen" in call_err("DELETE", f"/api/share/{lid}"))
    before = g["status"]["lastRun"]
    call("POST", "/api/gallery", {"title": "Familie", "albums": [pub1], "download": True})
    g = gal_wait(before)
    idx, links = gidx(), glinks()
    check("Galerie: Album abgewählt -> Link weg, Download nachgeführt, Link bleibt", set(links) == {pub1} and links[pub1]["allowDownload"]
          and links[pub1]["id"] == lid and len(idx["assets"]) == 27 and idx["download"]
          and "2024-06 Ferien Tessin" in {x["name"] for x in idx["albums"]}, (links, len(idx["assets"])))
    call("DELETE", f"/api/debug/links/{lid}", base=mb)
    before = g["status"]["lastRun"]
    call("POST", "/api/gallery/sync")
    g = gal_wait(before)
    links = glinks()
    check("Galerie: von Hand gelöschter Link wird neu angelegt", pub1 in links and links[pub1]["id"] != lid
          and gweb("/thumb/a1")[0] == 200 and not g["status"]["errors"], g["status"])
    # Tag „nicht-öffentlich“: aus eigenem Album genommen, im Ordner-Album (Name = Ordner) nur ausgeblendet und gemeldet
    pub3 = call("POST", "/api/albums", {"albumName": "Public 3"}, base=mb)["id"]
    fam = call("POST", "/api/albums", {"albumName": "Familie", "description": "Alle zusammen\nim Garten"}, base=mb)["id"]
    call("PUT", f"/api/albums/{pub3}/assets", {"ids": [f"a{i}" for i in range(41, 51)]}, base=mb)
    call("PUT", f"/api/albums/{fam}/assets", {"ids": ["a44", "a47", "a53", "a56"]}, base=mb)
    other = call("POST", "/api/tags", {"name": "Ferien"}, base=mb)["id"]
    check("Galerie: ohne Tag „nicht-öffentlich“ im Admin gemeldet", g["status"]["privateTag"] is False, g["status"])
    priv = call("POST", "/api/tags", {"name": "Nicht O\u0308ffentlich"}, base=mb)["id"]  # wie vom iPhone: o + ¨, Leerzeichen
    call("PUT", f"/api/tags/{other}/assets", {"ids": ["a41"]}, base=mb)
    priv2 = call("POST", "/api/tags", {"name": "Galerie/Not Public"}, base=mb)["id"]
    call("PUT", f"/api/tags/{priv}/assets", {"ids": ["a42", "a47"]}, base=mb)
    call("PUT", f"/api/tags/{priv2}/assets", {"ids": ["a43"]}, base=mb)
    before = g["status"]["lastRun"]
    call("POST", "/api/gallery", {"title": "Familie", "albums": [pub1, pub3, fam], "map": [pub3, pub2]})
    g = gal_wait(before)
    ids, al = {x[0] for x in gidx()["assets"]}, {x["id"]: x for x in mock()["albums"]}
    check("Galerie: Tag „nicht-öffentlich“ nie in der Galerie, aus eigenem Album genommen, Ordner-Album nur gemeldet",
          not ids & {"a42", "a43", "a47"} and {"a41", "a44", "a53"} <= ids
          and set(al[pub3]["assets"]) == {f"a{i}" for i in range(41, 51)} - {"a42", "a43", "a47"} and "a47" in al[fam]["assets"]
          and g["status"]["hidden"] == [{"album": "Familie", "ids": ["a47"]}] and not g["status"]["errors"] and g["status"]["privateTag"]
          and gweb("/thumb/a47")[0] == 404 and gweb("/thumb/a42")[0] == 404 and gweb("/thumb/a44")[0] == 200,
          (sorted(ids), sorted(al[pub3]["assets"]), sorted(al[fam]["assets"]), g["status"]["hidden"], g["status"]["errors"]))
    idx = gidx()
    rows, fa = {x[0]: x for x in idx["assets"]}, next(x for x in idx["albums"] if x["name"] == "Familie")
    check("Galerie: Beschreibung des gleichnamigen Immich-Albums, Orte nur aus freigegebenen Alben (gerundet), neue Fotos mit Zeitpunkt",
          fa.get("desc") == "Alle zusammen\nim Garten" and g["config"]["map"] == [pub3] and g["config"]["descriptions"] is True
          and set(idx["geo"]) == ids & {f"a{i}" for i in range(41, 51)} - (ids & set(al[pub1]["assets"]))
          and idx["geo"]["a44"] == [46.01, round(8.9 + 44 / 1000, 2)]
          and rows["a53"][6] > 0 and rows["a1"][6] == 0 and fa["added"] == rows["a53"][6], (fa, idx["geo"], rows["a53"], rows["a1"]))
    st, body, hd = gweb("/feed.xml")
    check("Galerie: RSS-Feed je Album mit öffentlichem Link", st == 200 and "rss" in hd["Content-Type"]
          and body.count(b"<item>") == len(idx["albums"]) and b"<link>https://public.example.test/a/familie</link>" in body
          and b"<title>Familie</title>" in body, body[:300])
    body = gweb("/")[1].decode()
    ver = re.search(r"^## (\S+) – (\d{4})-(\d\d)-(\d\d)", open(os.path.join(os.path.dirname(os.path.abspath(APP)), "CHANGELOG.md"), encoding="utf-8").read(), re.M)
    check("Galerie: links unten Version und Datum aus dem Changelog",
          f"Version: {ver[1]}<br>Datum: {ver[4]}.{ver[3]}.{ver[2]}" in body and "{{" not in body, ver.groups())
    check("Galerie: Info mit Urheberrecht DE/EN, ohne Inhaber neutral",
          'href="#info">© ' in body and "Urheber und Inhaber aller Rechte ist der Inhaber dieser Website" in body
          and "All rights are held by the owner of this website" in body and "Über diese Seite" not in body)
    # Anzeigename: ersetzt den Ordnernamen überall öffentlich, bestimmt Reihenfolge und Adresse, bleibt gespeichert
    check("Galerie: Anzeigename ohne Ordner abgelehnt", "400" in call_err("POST", "/api/gallery/name", {"folder": "", "name": "x"}))
    check("Galerie: Verwaltung kennt den echten Ordner", "2024-06 Ferien Tessin" in {a["folder"] for a in g["status"]["albums"]}
          and None not in {a["folder"] for a in g["status"]["albums"]}, g["status"]["albums"])
    before = g["status"]["lastRun"]
    call("POST", "/api/gallery/name", {"folder": "2024-06 Ferien Tessin", "name": "  2020-01   Südtirol "})
    g = gal_wait(before)
    before = g["status"]["lastRun"]
    call("POST", "/api/gallery/name", {"folder": "Familie", "name": "1999 Verwandte", "hideDesc": True})
    g = gal_wait(before)
    raw, feed, page = gweb("/index.json")[1].decode(), gweb("/feed.xml")[1].decode(), gweb("/a/2020-01-suedtirol")[1].decode()
    al = gidx()["albums"]
    check("Galerie: Anzeigename bestimmt Name, Reihenfolge und Adresse",
          [a["name"] for a in al[:2]] == ["1999 Verwandte", "2020-01 Südtirol"] and [a["slug"] for a in al[:2]] == ["1999-verwandte", "2020-01-suedtirol"]
          and al[-1]["name"] == "Weitere Fotos", al)
    check("Galerie: echter Ordner nirgends öffentlich, Beschreibung abschaltbar",
          not any("Ferien Tessin" in x or "ferien-tessin" in x for x in (raw, feed, page))
          and "folder" not in raw and "Alle zusammen" not in raw and "2020-01 Südtirol" in page and "2020-01 Südtirol" in feed, raw[:300])
    check("Galerie: Verwaltung zeigt Ordner und Anzeigename", g["config"]["names"] == {"2024-06 Ferien Tessin": "2020-01 Südtirol", "Familie": "1999 Verwandte"}
          and g["config"]["hideDesc"] == ["Familie"]
          and {a["name"]: a["folder"] for a in g["status"]["albums"]}["2020-01 Südtirol"] == "2024-06 Ferien Tessin", g["config"])
    before = g["status"]["lastRun"]
    call("POST", "/api/gallery", {"title": "Familie", "albums": [fam], "map": []})
    g = gal_wait(before)
    check("Galerie: Anzeigename bleibt, wenn der Ordner aus der Galerie fällt",
          "2020-01 Südtirol" not in {a["name"] for a in gidx()["albums"]} and g["config"]["names"]["2024-06 Ferien Tessin"] == "2020-01 Südtirol", gidx()["albums"])
    before = g["status"]["lastRun"]
    call("POST", "/api/gallery", {"title": "Familie", "albums": [pub1, pub3, fam], "map": [pub3]})
    g = gal_wait(before)
    check("Galerie: Anzeigename greift wieder, wenn die Fotos zurückkommen", "2020-01-suedtirol" in {a["slug"] for a in gidx()["albums"]}
          and "Ferien Tessin" not in gweb("/index.json")[1].decode(), gidx()["albums"])
    before = g["status"]["lastRun"]
    call("POST", "/api/gallery/name", {"folder": "2024-06 Ferien Tessin", "name": ""})
    g = gal_wait(before)
    before = g["status"]["lastRun"]
    call("POST", "/api/gallery/name", {"folder": "Familie", "name": "Familie"})
    g = gal_wait(before)
    al = {a["slug"]: a for a in gidx()["albums"]}
    check("Galerie: leerer Name oder Ordnername = zurück zum Ordner", g["config"]["names"] == {} and g["config"]["hideDesc"] == []
          and "2024-06-ferien-tessin" in al and al["familie"].get("desc") == "Alle zusammen\nim Garten", g["config"])
    shot = lambda f, t: {"id": f + t, "originalPath": f"/lib/{f}/x.jpg", "localDateTime": f"{t}T10:00", "width": 4, "height": 3}
    ni = gallery.build_index({"stripDate": True, "names": {"2026 11 02 - Thomas - Spinas": "2026 11 02 - Spinas", "B": "2026 11 03 - Spinas", "C": "2026 11 03 - Spinas"}},
                             [("s", [shot(f, "2026-11-02") for f in ("2026 11 02 - Thomas - Spinas", "B", "C", "2026 11 02 - Aarau", "Zurich")])], "/lib", "")
    check("Galerie: Datum im Anzeigenamen wie im Ordner abgeschnitten, sortiert mit Datum, gleiche Namen mit eigener Adresse",
          [(a["name"], a["slug"]) for a in ni["albums"]] == [("Aarau", "2026-11-02-aarau"), ("Spinas", "2026-11-02-spinas"), ("Spinas", "2026-11-03-spinas"),
                                                             ("Spinas", "2026-11-03-spinas-2"), ("Zurich", "zurich")], ni["albums"])
    before = g["status"]["lastRun"]
    call("POST", "/api/gallery", {"title": "Familie", "albums": [pub1, pub3, fam], "map": [pub3], "descriptions": False})
    g = gal_wait(before)
    check("Galerie: Beschreibungen abschaltbar", not any("desc" in x for x in gidx()["albums"]), gidx()["albums"])
    before = g["status"]["lastRun"]
    call("POST", "/api/gallery", {"title": "Familie", "albums": [pub1, pub3, fam], "map": [pub3], "descriptions": False, "owner": "Anna <b>Muster</b>",
                                  "contact": "anna@example.test", "about": "Hallo <script>x</script>\n\nMehr: https://example.test/a?b=1&c=2"})
    g = gal_wait(before)
    body = gweb("/")[1].decode()
    check("Galerie: Info mit Name, Kontakt als Link, eigener Text escaped",
          "Anna &lt;b&gt;Muster&lt;/b&gt; · Info" in body and '<a href="mailto:anna@example.test"' in body
          and "<p>Hallo &lt;script&gt;x&lt;/script&gt;</p>" in body and 'href="https://example.test/a?b=1&amp;c=2"' in body
          and "<script>x" not in body, re.findall(r'class="cr"[^<]*<', body))
    before = g["status"]["lastRun"]
    call("POST", "/api/gallery", {"title": "Familie", "albums": [pub1]})
    g = gal_wait(before)
    call("DELETE", f"/api/debug/albums/{pub1}", base=mb)
    before = g["status"]["lastRun"]
    call("POST", "/api/gallery/sync")
    g = gal_wait(before)
    check("Galerie: gelöschtes Album gemeldet", any("nicht mehr" in e for e in g["status"]["errors"]) and gidx()["assets"] == [], g["status"])
    call("POST", "/api/gallery", {"albums": []})

    # --- Linkvorschau -------------------------------------------------------------------
    def pv_wait():
        for _ in range(100):
            r = call("GET", "/api/share/preview")
            if not r["running"]:
                return r
            time.sleep(0.1)
        return r

    def pv_index(): return json.load(open(os.path.join(data, "og", "index.json"), encoding="utf-8"))
    pv_wait()
    pva = call("POST", "/api/albums", {"albumName": "Vorschau"}, base=mb)["id"]
    pv_ids = {f"a{i}" for i in range(60, 70)}
    call("PUT", f"/api/albums/{pva}/assets", {"ids": sorted(pv_ids) + ["a42", "a43"]}, base=mb)  # a42, a43: Tag „nicht-öffentlich“
    pv1 = call("POST", "/api/shared-links", {"type": "ALBUM", "albumId": pva, "slug": "pvtest-eins"}, base=mb)
    pv2 = call("POST", "/api/shared-links", {"type": "ALBUM", "albumId": pva}, base=mb)
    pvpw = call("POST", "/api/shared-links", {"type": "ALBUM", "albumId": pva, "slug": "pvtest-pw", "password": "x"}, base=mb)
    call("POST", "/api/share/preview", {})
    pj = pv_wait()
    e = pv_index().get(pv1["id"], {})
    check("Vorschau: einmal für alle Links, 6 Fotos, nie mit dem Tag", pj["built"] >= 2 and len(e.get("ids", [])) == 6
          and set(e["ids"]) <= pv_ids and pv2["id"] in pv_index() and pvpw["id"] not in pv_index(), (pj, e))
    check("Vorschau: Stand zählt Links mit Passwort nicht", pj["have"] == pj["links"] and pj["errors"] == [], pj)
    st, body, hd = pub("/og/pvtest-eins.jpg")
    check("Vorschau: öffentlich per Slug, ohne Pillow ein einzelnes Foto", st == 200 and body == "WEBP" + e["ids"][0] and hd["Content-Type"] == "image/webp"
          and e["single"] is True, (st, body))
    check("Vorschau: auch für Links ohne Slug (per Key)", pub(f"/og/{pv2['key']}.jpg")[0] == 200)
    check("Vorschau: Link mit Passwort ohne Bild, zählt nicht als Durchprobieren",
          all(pub("/og/pvtest-pw.jpg", ip="10.77.0.1")[0] == 404 for _ in range(12)))
    check("Vorschau: Unsinn zählt als Durchprobieren", [pub("/og/gibtsnicht.jpg", ip="10.77.0.2")[0] for _ in range(11)][-1] == 429)
    first = e["ids"][0]
    call("PUT", f"/api/tags/{priv}/assets", {"ids": [first]}, base=mb)
    call("POST", "/api/share/preview", {})
    pv_wait()
    e2 = pv_index()[pv1["id"]]
    check("Vorschau: Foto bekommt den Tag -> Bild wird ersetzt", first not in e2["ids"] and len(e2["ids"]) == 6, e2)
    call("POST", "/api/share/preview", {"id": pv1["id"]})
    sh = call("GET", f"/api/share/album/{pva}")["links"]
    row = next(x for x in sh if x["id"] == pv1["id"])
    st, body, hd = web("GET", f"/api/share/preview/{pv1['id']}", cookie=COOKIE)
    check("Vorschau: Knopf „Neues Vorschaubild“, Bild in der Verwaltung", row["preview"] and st == 200 and body.startswith("WEBP")
          and hd["Content-Type"].startswith("image/"), (row, st))
    check("Vorschau: ohne Anmeldung nicht aus der Verwaltung", web("GET", f"/api/share/preview/{pv1['id']}")[0] == 401)
    check("Vorschau: Link mit Passwort abgelehnt", "Passwort" in call_err("POST", "/api/share/preview", {"id": pvpw["id"]}))
    pvc = call("POST", "/api/recipients/new", {"name": "Vorschau Vera"})["code"]
    call("POST", "/api/share", {"code": pvc, "albumId": pva})
    pv_wait()
    st, body, _ = pub(f"/s/{pvc}")
    check("Vorschau: Übersicht hat Tags und Bild aus den Alben der Person", st == 200 and 'property="og:image"' in body
          and f"/s/{pvc}/_vorschau" in body and pub(f"/s/{pvc}/_vorschau")[0] == 200, body[:400])
    call("DELETE", f"/api/debug/links/{pv2['id']}", base=mb)
    call("POST", "/api/share/preview", {})
    pv_wait()
    check("Vorschau: Link weg -> Bild weg", pv2["id"] not in pv_index() and pub(f"/og/{pv2['key']}.jpg")[0] == 404)
    check("Vorschau: normaler Durchgang erstellt nichts neu", pv_wait()["built"] == 0, pv_wait())
    call("POST", "/api/share/preview", {"all": True})
    pj = pv_wait()
    check("Vorschau: Knopf „Alle neu“ erstellt Links und Übersichten, Passwort-Link nicht", pj["built"] >= 2 and pj["errors"] == []
          and pv1["id"] in pv_index() and "code:" + pvc in pv_index() and pvpw["id"] not in pv_index(), pj)
    before = call("GET", "/api/gallery")["status"]["lastRun"]
    call("POST", "/api/gallery", {"albums": [pva]})
    gal_wait(before)
    slug = gidx()["albums"][0]["slug"]
    home, alb = gweb("/")[1].decode(), gweb(f"/a/{slug}")[1].decode()
    aid = gidx()["assets"][0][0]
    photo = gweb(f"/a/{slug}/p/{aid}")[1].decode()
    check("Vorschau: Galerie mit Tags für Start, Album und Foto", "https://public.example.test/og/_alle.jpg" in home
          and f"https://public.example.test/og/{slug}.jpg" in alb and f"https://public.example.test/preview/{aid}" in photo, home[:600])
    check("Vorschau: Galerie-Bild öffentlich, unbekanntes Album nicht", gweb("/og/_alle.jpg")[0] == 200 and gweb(f"/og/{slug}.jpg")[0] == 200
          and gweb("/og/gibtsnicht.jpg")[0] == 404)
    call("POST", "/api/gallery", {"albums": []})
    st0 = call("GET", "/api/settings")
    check("Einstellungen: Standardfarbe", st0["previewBg"] == st0["previewBgDefault"] == "#55585d", st0)
    check("Einstellungen: ungültige Farbe abgelehnt", "#rrggbb" in call_err("POST", "/api/settings", {"previewBg": "rot"}))
    check("Einstellungen: Farbe gespeichert", call("POST", "/api/settings", {"previewBg": "#1A2B3C"})["previewBg"] == "#1a2b3c"
          and call("GET", "/api/settings")["previewBg"] == "#1a2b3c")
    check("Einstellungen: ohne Anmeldung nicht erreichbar", web("GET", "/api/settings")[0] == 401)
    call("POST", "/api/settings", {"previewBg": st0["previewBg"]})
    # E-Mail (1.0.124): App ohne SMTP-Variablen = nicht eingerichtet; Versand gegen einen kleinen SMTP-Server im Thread
    m0 = st0.get("mail") or {}
    check("E-Mail: ohne SMTP_* nicht eingerichtet, Gründe genannt", m0.get("configured") is False
          and "SMTP_HOST fehlt" in m0.get("problems", []) and m0.get("security") == "starttls" and m0.get("port") == 587, m0)
    _mt = call("POST", "/api/mail/test", {"to": "a@example.test"})
    check("E-Mail: Test-Mail ohne Einrichtung = ok false mit Ursache", _mt.get("ok") is False and "nicht eingerichtet" in _mt.get("error", ""), _mt)
    check("E-Mail: Test-Mail ohne Anmeldung nicht erreichbar", web("POST", "/api/mail/test", {"to": "a@example.test"})[0] == 401)
    sys.path.insert(0, os.path.join(HERE, "..", "app"))
    import mailer, socketserver, threading
    MAILS = []

    class _Smtp(socketserver.StreamRequestHandler):  # SMTP-Attrappe: EHLO, AUTH PLAIN (user/richtig), MAIL, RCPT (nein@ abgelehnt), DATA
        def handle(self):
            w = lambda t: self.wfile.write((t + "\r\n").encode())
            w("220 test ESMTP")
            frm, rcpt = "", []
            while True:
                ln = self.rfile.readline().decode().rstrip("\r\n")
                if not ln:
                    return
                u = ln.upper()
                if u.startswith("EHLO"):
                    w("250-test"); w("250 AUTH PLAIN")
                elif u.startswith("AUTH PLAIN"):
                    arg = ln.split(" ", 2)[2] if ln.count(" ") >= 2 else ""
                    if not arg:
                        w("334 "); arg = self.rfile.readline().decode().strip()
                    parts = base64.b64decode(arg).split(b"\0")
                    w("235 ok" if parts[1:] == [b"user", b"richtig"] else "535 5.7.8 bad credentials")
                elif u.startswith("MAIL FROM"):
                    frm = ln; w("250 ok")
                elif u.startswith("RCPT TO"):
                    if "nein@" in ln:
                        w("550 5.1.1 no such user")
                    else:
                        rcpt.append(ln); w("250 ok")
                elif u == "DATA":
                    w("354 go"); body = []
                    while True:
                        d = self.rfile.readline().decode()
                        if d.rstrip("\r\n") == ".":
                            break
                        body.append(d)
                    MAILS.append({"from": frm, "rcpt": rcpt, "data": "".join(body)}); w("250 queued")
                elif u == "QUIT":
                    w("221 bye"); return
                else:
                    w("250 ok")
    _srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Smtp)
    _srv.daemon_threads = True
    threading.Thread(target=_srv.serve_forever, daemon=True).start()
    menv = {"SMTP_HOST": "127.0.0.1", "SMTP_PORT": str(_srv.server_address[1]), "SMTP_SECURITY": "none",
            "SMTP_FROM": "Smart Albums <smart@example.test>", "MAIL_REPLY_TO": "antwort@example.test",
            "SMTP_USER": "user", "SMTP_PASSWORD": "richtig"}
    try:
        ms = mailer.status(menv)
        check("E-Mail: Status eingerichtet, Passwort nur als ja/nein", ms["configured"] and ms["password"] is True
              and "richtig" not in json.dumps(ms) and ms["host"] == "127.0.0.1" and ms["security"] == "none", ms)
        check("E-Mail: Standard-Ports zur Sicherheit, falsche Werte gemeldet",
              mailer.config({"SMTP_SECURITY": "ssl"})["port"] == 465 and mailer.config({})["port"] == 587
              and "SMTP_SECURITY kennt nur starttls, ssl oder none" in mailer.status(dict(menv, SMTP_SECURITY="tls"))["problems"]
              and any("SMTP_PORT" in x for x in mailer.status(dict(menv, SMTP_PORT="abc"))["problems"])
              and "SMTP_FROM ist keine E-Mail-Adresse" in mailer.status(dict(menv, SMTP_FROM="smart"))["problems"]
              and "SMTP_PASSWORD ist gesetzt, SMTP_USER fehlt" in mailer.status(dict(menv, SMTP_USER=""))["problems"])
        mailer.test_mail("roger@example.test", env=menv)
        _m = MAILS[-1] if MAILS else {}
        check("E-Mail: Test-Mail versendet mit Absender, Empfänger, Betreff und Reply-To",
              "smart@example.test" in _m.get("from", "") and "roger@example.test" in " ".join(_m.get("rcpt", []))
              and "Subject: Smart Albums: Test-Mail" in _m.get("data", "") and "Reply-To: antwort@example.test" in _m.get("data", ""), _m)
        def _err(**kw):
            try:
                mailer.test_mail(kw.pop("to", "roger@example.test"), env=dict(menv, **kw))
            except mailer.MailError as e:
                return str(e)
            return ""
        e1 = _err(SMTP_PASSWORD="falsch-geheim-42")
        check("E-Mail: falsches Passwort = verständliche Ursache, ohne Passwort", e1.startswith("Anmeldung abgelehnt") and "falsch-geheim-42" not in e1, e1)
        e2 = _err(to="nein@example.test")
        check("E-Mail: abgelehnter Empfänger benannt", e2.startswith("Empfänger abgelehnt") and "nein@example.test" in e2, e2)
        e3 = _err(SMTP_PORT=str(free_port()))
        check("E-Mail: Port ohne Server = Verbindung abgelehnt", "abgelehnt" in e3 and "SMTP_PORT" in e3, e3)
        e4 = _err(to="kein-mail")
        check("E-Mail: Empfänger ohne @ abgelehnt, ohne Versand", e4 == "Empfänger ist keine E-Mail-Adresse", e4)
    finally:
        _srv.shutdown()
    pylib = os.environ.get("TEST_PYLIB")
    sys.path.insert(0, os.path.join(HERE, "..", "app"))
    import preview as pvm
    check("Vorschau: Auswahl aus mehreren Alben reihum", {x[0] for x in pvm.pick([{"a1", "a2", "a3"}, {"b1", "b2", "b3"}])} == {"a", "b"}
          and len(pvm.pick([{"a1"}, {"a1", "b1"}, set()])) == 2 and pvm.pick([]) == [])
    if pylib and pvm.load_pil(pylib, install=False):
        import io
        from PIL import Image
        def jpg(w, h):
            b = io.BytesIO(); Image.new("RGB", (w, h), (200, 100, 50)).save(b, "JPEG"); return b.getvalue()
        for n in range(1, 8):
            out = Image.open(io.BytesIO(pvm.collage([(jpg(800, 600), [(0.5, 0.3)])] * n)))
            check(f"Vorschau: Stapel aus {n} Fotos 1200×675 JPEG", out.size == (1200, 675) and out.format == "JPEG", out.size)
        check("Vorschau: Hintergrund Schiefergrau", all(abs(a - b) <= 3 for a, b in zip(Image.open(io.BytesIO(pvm.collage([(jpg(800, 600), [])]))).getpixel((3, 3)), (85, 88, 93))))
        pvs = pvm.Preview(os.path.join(data, "pvstil"), None, print, install=False)
        pvs.index = {"alt": {"ids": [], "ctype": "image/jpeg", "single": False}, "neu": {"ids": [], "ctype": "image/jpeg", "single": False, "style": pvm.STYLE}}
        check("Vorschau: Bild im alten Aussehen wird einmal neu erstellt", pvs.stale("alt") and not pvs.stale("neu"))
        check("Vorschau: gewählte Hintergrundfarbe", all(abs(a - b) <= 3 for a, b in zip(Image.open(io.BytesIO(pvm.collage([(jpg(800, 600), [])], "#1a2b3c"))).getpixel((3, 3)), (26, 43, 60))))
        os.makedirs(os.path.join(data, "pvfarbe"), exist_ok=True)
        pvc = pvm.Preview(os.path.join(data, "pvfarbe"), None, print, install=False)
        pvc.index = {"alt": {"ids": [], "ctype": "image/jpeg", "single": False, "style": pvm.STYLE}}
        fresh = not pvc.stale("alt")
        changed = pvc.set_background("#1a2b3c")
        check("Vorschau: andere Farbe wird neu erstellt, dieselbe nicht", fresh and changed and pvc.stale("alt") and not pvc.set_background("#1A2B3C"))
        film = Image.open(io.BytesIO(pvm.collage([(jpg(800, 600), [], True)])))
        still = Image.open(io.BytesIO(pvm.collage([(jpg(800, 600), [], False)])))
        check("Vorschau: Film mit Play-Symbol in der Mitte", film.size == (1200, 675) and film.getpixel((600, 337)) != still.getpixel((600, 337)),
              (film.getpixel((600, 337)), still.getpixel((600, 337))))
        check("Vorschau: nicht lesbares Foto fällt weg", pvm.collage([(b"kaputt", []), (jpg(600, 800), [])]) and pvm.collage([(b"kaputt", [])]) is None)
    else:
        print("-- Stapel-Test übersprungen: TEST_PYLIB mit Pillow nicht gesetzt")

    # --- Shared Links: alle Links, Ablauf, Aufräumen, Foto-Links, Aufrufe -------------------
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    utc_day = lambda n: (_dt.now(_tz.utc) + _td(days=n)).strftime("%Y-%m-%d")
    sl_alb = call("POST", "/api/albums", {"albumName": "Links Test"}, base=mb)["id"]
    call("PUT", f"/api/albums/{sl_alb}/assets", {"ids": ["a11", "a12"]}, base=mb)
    sl_code = call("POST", "/api/recipients/new", {"name": "Links Lea"})["code"]
    sl_old = call("POST", "/api/shared-links", {"type": "ALBUM", "albumId": sl_alb, "expiresAt": "2020-01-01T23:59:59.000Z", "description": "Alt"}, base=mb)
    sl_soon = call("POST", "/api/shared-links", {"type": "ALBUM", "albumId": sl_alb, "slug": "sltest-bald", "expiresAt": day_end(utc_day(3))}, base=mb)
    sl_ind = call("POST", "/api/shared-links", {"type": "INDIVIDUAL", "assetIds": ["a11"]}, base=mb)
    LL = lambda: {r["id"]: r for r in call("GET", "/api/links")["links"]}
    ls = LL()
    check("Shared Links: alle Links, auch der Foto-Link (INDIVIDUAL)", {sl_old["id"], sl_soon["id"], sl_ind["id"]} <= ls.keys()
          and ls[sl_ind["id"]]["type"] == "INDIVIDUAL" and ls[sl_ind["id"]]["what"] == "IMG_a11.jpg" and ls[sl_ind["id"]]["thumb"] == "a11", ls.get(sl_ind["id"]))
    check("Shared Links: abgelaufen, Tage bis Ablauf, unbegrenzt", ls[sl_old["id"]]["expired"] and ls[sl_old["id"]]["days"] < 0
          and not ls[sl_soon["id"]]["expired"] and ls[sl_soon["id"]]["days"] == 3 and ls[sl_soon["id"]]["count"] == 2 and ls[sl_ind["id"]]["days"] is None, ls[sl_soon["id"]])
    check("Shared Links: Herkunft und Adresse ohne Slug", ls[sl_ind["id"]]["origin"] == "Immich / Allgemein"
          and ls[sl_ind["id"]]["url"] == f"https://links.example.test/share/{sl_ind['key']}" and ls[sl_soon["id"]]["url"].endswith("/s/sltest-bald"))
    mlink = lambda i: next(l for l in mock()["links"] if l["id"] == i)
    call("POST", f"/api/links/{sl_soon['id']}/expiry", {"days": 7})
    check("Ablauf: +7 Tage ab bisherigem Ablauf, Slug bleibt", LL()[sl_soon["id"]]["expires"] == utc_day(10) and mlink(sl_soon["id"])["slug"] == "sltest-bald",
          mlink(sl_soon["id"]))
    call("POST", f"/api/links/{sl_old['id']}/expiry", {"days": 30})
    check("Ablauf: abgelaufener Link +30 ab heute", LL()[sl_old["id"]]["expires"] == utc_day(30) and not LL()[sl_old["id"]]["expired"])
    call("POST", f"/api/links/{sl_soon['id']}/expiry", {"days": None})
    check("Ablauf: unbegrenzt", mlink(sl_soon["id"])["expiresAt"] is None and LL()[sl_soon["id"]]["days"] is None and mlink(sl_soon["id"])["slug"] == "sltest-bald")
    check("Ablauf: ungültige Tage abgelehnt", "days" in call_err("POST", f"/api/links/{sl_soon['id']}/expiry", {"days": "x"})
          and "days" in call_err("POST", f"/api/links/{sl_soon['id']}/expiry", {"days": 0}))
    check("Ablauf: unbekannter Link abgelehnt", "nicht gefunden" in call_err("POST", "/api/links/gibts-nicht/expiry", {"days": 7}))
    # 1.0.110: deaktivieren/aktivieren, Einstellungen, bis-Datum, Sammelaktionen
    call("POST", f"/api/links/{sl_ind['id']}/off", {})
    li = LL()[sl_ind["id"]]
    check("Deaktivieren: Link gesperrt, Adresse bleibt (1.0.110)", li["off"] and li["offSince"] and li["expired"]
          and li["url"] == f"https://links.example.test/share/{sl_ind['key']}", li)
    call("POST", f"/api/links/{sl_ind['id']}/on", {"days": 30})
    li = LL()[sl_ind["id"]]
    check("Aktivieren: wieder gültig, 30 Tage (1.0.110)", not li["off"] and not li["expired"] and li["days"] == 30, li)
    call("POST", f"/api/links/{sl_ind['id']}/settings", {"allowDownload": False, "showMetadata": False, "password": "abcd1234"})
    check("Link-Einstellungen: Download, Metadaten, Passwort (1.0.110)", not mlink(sl_ind["id"])["allowDownload"]
          and not mlink(sl_ind["id"])["showMetadata"] and mlink(sl_ind["id"])["password"] == "abcd1234", mlink(sl_ind["id"]))
    check("Link-Einstellungen: Passwort zu kurz abgelehnt", call_err("POST", f"/api/links/{sl_ind['id']}/settings", {"password": "ab"}))
    call("POST", f"/api/links/{sl_ind['id']}/expiry", {"until": utc_day(20)})
    check("Gültig bis als Datum (1.0.110)", LL()[sl_ind["id"]]["expires"] == utc_day(20), LL()[sl_ind["id"]])
    bk = call("POST", "/api/links/bulk", {"ids": [sl_ind["id"], sl_soon["id"]], "action": "dl", "on": True})
    bk2 = call("POST", "/api/links/bulk", {"ids": [sl_ind["id"]], "action": "dl", "on": True})
    check("Sammelaktion: Download an, schon so übersprungen (1.0.110)", bk["changed"] == 2 and not bk["skipped"]
          and mlink(sl_soon["id"])["allowDownload"] and bk2["changed"] == 0 and bk2["skipped"][0]["why"] == "schon so", (bk, bk2))
    bk = call("POST", "/api/links/bulk", {"ids": [sl_ind["id"], sl_soon["id"]], "action": "extend", "days": 7})
    check("Sammelaktion: Verlängern überspringt unbegrenzte Links", bk["changed"] == 1 and bk["skipped"][0]["why"] == "unbegrenzt"
          and LL()[sl_ind["id"]]["expires"] == utc_day(27), bk)
    check("Sammelaktion: unbekannte Aktion abgelehnt", call_err("POST", "/api/links/bulk", {"ids": [sl_ind["id"]], "action": "x"}))
    before = call("GET", "/api/gallery")["status"]["lastRun"]
    call("POST", "/api/gallery", {"albums": [sl_alb]})
    gal_wait(before)
    managed_l = next((r for r in LL().values() if r["managed"] == "Öffentliche Galerie"), None)
    check("Verwaltete Links: Ablauf und Löschen gesperrt", managed_l and "verwaltet" in call_err("POST", f"/api/links/{managed_l['id']}/expiry", {"days": 7})
          and "verwaltet" in call_err("DELETE", f"/api/links/{managed_l['id']}"), managed_l)
    before = call("GET", "/api/gallery")["status"]["lastRun"]
    call("POST", "/api/gallery", {"albums": []})
    gal_wait(before)
    common = {"id", "source", "title", "url", "person", "created", "expires", "protection", "owner", "preview", "actions"}
    check("Quellen: gemeinsames Format, Quelle Immich", all(common <= r.keys() and r["source"] == "Immich" for r in LL().values())
          and ls[sl_ind["id"]]["preview"] == "/api/assets/a11/thumb" and ls[sl_ind["id"]]["title"] == "IMG_a11.jpg", ls[sl_ind["id"]])
    app_src = open(os.path.join(HERE, "..", "app", "app.py"), encoding="utf-8").read()
    _zday = lambda v: v and __import__("datetime").datetime.fromisoformat(v.replace("Z", "+00:00")).astimezone().date().isoformat()
    check("Erstellt am: voller Zeitpunkt für die Spalte (createdAt), created ist der Zürcher Tag davon (Entscheid 84)",
          all(isinstance(r.get("createdAt"), str) and _zday(r["createdAt"]) == r["created"] for r in LL().values()))
    check("Erstellt am: Links-Ansicht nimmt stat_day statt UTC-Datum (Immich und fremde Marken)",
          app_src.count('"created": stat_day(x.get("createdAt"))') == 1 and app_src.count('"created": stat_day(text("created"))') == 1
          and '"created": (x.get("createdAt") or "")[:10]' not in app_src)
    check("Quellen: Aktionen je Link, verwaltete nur QR", managed_l["actions"] == ["qr"]
          and {"expiry", "delete", "assign"} <= set(ls[sl_ind["id"]]["actions"]), (managed_l["actions"], ls[sl_ind["id"]]["actions"]))
    check("Quellen: unbekannte Quelle abgelehnt", "Quelle" in call_err("POST", "/api/links/fremd:abc/expiry", {"days": 7})
          and "Quelle" in call_err("DELETE", "/api/links/fremd:abc"))
    ra = call("POST", f"/api/links/{sl_ind['id']}/assign", {"code": sl_code})
    check("Zuweisen: Foto-Link bekommt <Code>-<Titel>", ra["url"] == f"https://links.example.test/s/{sl_code}-img-a11" and LL()[sl_ind["id"]]["person"] == "Links Lea", ra)
    check("Zuweisen: zweites Mal abgelehnt", "Person" in call_err("POST", f"/api/links/{sl_ind['id']}/assign", {"code": sl_code}))
    cr = call("POST", "/api/links", {"albumId": sl_alb, "codes": [sl_code], "withoutPerson": True, "expiresAt": utc_day(20)})
    check("Erstellen: Album mit Person und ohne", cr["created"] == 2 and cr["links"][0]["url"].endswith(f"/s/{sl_code}-links-test")
          and "/share/" in cr["links"][1]["url"], cr)
    cf = call("POST", "/api/links", {"assetIds": ["a12"], "codes": [sl_code], "allowDownload": True})
    nl = next(l for l in mock()["links"] if l.get("slug") == f"{sl_code}-img-a12")
    check("Erstellen: Foto-Link (INDIVIDUAL) mit Person", cf["created"] == 1 and nl["assetIds"] == ["a12"] and nl["allowDownload"] is True
          and nl["allowUpload"] is False, nl)
    check("Erstellen: ohne Person, falsche ID, Datum vorbei abgelehnt", "Keine Person" in call_err("POST", "/api/links", {"assetIds": ["a12"], "codes": []})
          and "ungültige ID" in call_err("POST", "/api/links", {"assetIds": ["a/1"], "codes": [sl_code]})
          and "Vergangenheit" in call_err("POST", "/api/links", {"assetIds": ["a12"], "codes": [sl_code], "expiresAt": "2001-01-01"}))
    uid_asset = "0b9f0e0e-1111-4222-8333-444455556666"
    call("POST", "/api/debug/faces", {"asset": uid_asset, "person": "p-anna"}, base=mb)
    check("Was teilen: Album aus Immich-Adresse", call("POST", "/api/links/resolve", {"q": f"https://immich.example.test/albums/{sl_alb}"})["kind"] == "album")
    rv = call("POST", "/api/links/resolve", {"q": f"https://immich.example.test/albums/{sl_alb}/photos/{uid_asset}"})
    check("Was teilen: Foto aus Immich-Adresse und aus ID", rv["kind"] == "asset" and rv["id"] == uid_asset
          and call("POST", "/api/links/resolve", {"q": uid_asset})["kind"] == "asset", rv)
    check("Was teilen: ohne ID abgelehnt", "Keine ID" in call_err("POST", "/api/links/resolve", {"q": "quatsch"}))
    check("Monitoring: ohne Zählbild keine Aufrufe", call("GET", "/api/links")["views"] is False)

    def hit(path, ip, ua="Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)"):
        rq = urllib.request.Request(f"http://127.0.0.1:{LPORT}{path}", headers={"X-Real-IP": ip, "User-Agent": ua})
        try:
            with urllib.request.urlopen(rq) as r: return r.status, r.headers.get("Content-Type")
        except urllib.error.HTTPError as e: return e.code, ""
    h1 = hit("/og/v/sltest-bald.gif", "10.7.0.1")
    hit("/og/v/sltest-bald.gif", "10.7.0.1")
    hit(f"/og/v/{sl_ind['key']}.gif", "10.7.0.2")
    hit("/og/v/sltest-bald.gif", "10.7.0.3")
    hit("/og/v/sltest-bald.gif", "10.7.0.4", "WhatsApp/2.23.20.0")
    hit("/og/v/sltest-bald.gif", "10.7.0.5", "facebookexternalhit/1.1")
    check("Aufrufe: Zählbild ist ein GIF, auch für unbekannte Links", h1 == (200, "image/gif") and hit("/og/v/gibtsnicht.gif", "10.7.0.6") == (200, "image/gif"))
    lv = call("GET", "/api/links")
    byid = {r["id"]: r for r in lv["links"]}
    check("Aufrufe: pro Adresse einmal in 30 Min, keine Bots, auch per Key", lv["views"] and byid[sl_soon["id"]]["views"] == 2
          and byid[sl_ind["id"]]["views"] == 1 and byid[sl_soon["id"]]["lastView"], byid[sl_soon["id"]])
    hit(f"/s/{sl_code}", "10.7.0.7")
    check("Aufrufe: Personen-Übersicht gezählt", any(o["code"] == sl_code and o["views"] == 1 for o in call("GET", "/api/links")["overviews"]))
    import datetime as dt
    today, sid = dt.date.today(), sl_soon["id"]
    dd = call("GET", f"/api/links/{sid}/days")
    check("Statistik: Aufrufe pro Tag", dd["days"] == [{"date": today.isoformat(), "views": 2, "likes": 0}] and dd["views"] == 2
          and dd["since"] == today.isoformat() and dd["undated"] == 0 and dd["lastView"], dd)
    vf = os.path.join(data, "link_views.json")
    with open(vf, encoding="utf-8") as f: vj = json.load(f)
    old, mid = (today - dt.timedelta(days=400)).isoformat(), (today - dt.timedelta(days=10)).isoformat()
    vj[sid]["days"].update({old: 4, mid: 3}); vj[sid]["views"] += 7
    vj["legacy-link-1"] = {"views": 5, "last": "2026-01-02T10:00:00Z"}  # vor dem Update gezählt: nur Total
    with open(vf, "w", encoding="utf-8") as f: json.dump(vj, f)
    hit("/og/v/sltest-bald.gif", "10.7.0.8")
    dd = call("GET", f"/api/links/{sid}/days")
    check("Statistik: Tage älter als ein Jahr gelöscht, Total bleibt", [d["date"] for d in dd["days"]] == [today.isoformat(), mid]
          and dd["days"][0]["views"] == 3 and dd["views"] == 10 and dd["undated"] == 4, dd)
    dr = call("GET", f"/api/links/{sid}/days?from={mid}&to={mid}")
    df = call("GET", f"/api/links/{sid}/days?from={(today - dt.timedelta(days=5)).isoformat()}")
    check("Statistik: Datumsfilter von/bis", dr["days"] == [{"date": mid, "views": 3, "likes": 0}] and dr["total"] == 3 and dr["views"] == 10
          and [d["date"] for d in df["days"]] == [today.isoformat()] and df["total"] == 3, (dr, df))
    lg = call("GET", "/api/links/legacy-link-1/days")
    check("Statistik: alte Zähler ohne Tageswerte", lg["views"] == 5 and lg["days"] == [] and lg["since"] == "" and lg["undated"] == 5, lg)
    check("Statistik: falsche Eingaben abgelehnt", "JJJJ-MM-TT" in call_err("GET", f"/api/links/{sid}/days?from=15.11.2026")
          and "nach" in call_err("GET", f"/api/links/{sid}/days?from={today.isoformat()}&to={mid}")
          and "Unbekannte Quelle" in call_err("GET", "/api/links/xyz:1/days")
          and "ungültige ID" in call_err("GET", "/api/links/a.b/days"))
    check("Statistik: ohne Anmeldung nicht", web("GET", f"/api/links/{sid}/days")[0] == 401)
    av = call("GET", f"/api/album-views?id={sl_alb}")
    check("Album-Zugriffe: Summe aller Links des Albums, pro Tag mit Wer", av["views"] == 10 and av["lastView"] and av["since"]
          and [(d["date"], d["views"], d["who"]) for d in av["days"]] == [(today.isoformat(), 3, [["Allgemein", 3]]), (mid, 3, [["Allgemein", 3]])], av)
    ar = call("GET", f"/api/album-views?id={sl_alb}&from={mid}&to={mid}")
    check("Album-Zugriffe: von/bis, falsche Eingaben abgelehnt", ar["total"] == 3 and ar["views"] == 10 and len(ar["days"]) == 1
          and "nach" in call_err("GET", f"/api/album-views?id={sl_alb}&from={today.isoformat()}&to={mid}")
          and "JJJJ-MM-TT" in call_err("GET", f"/api/album-views?id={sl_alb}&from=1.1.2026")
          and web("GET", f"/api/album-views?id={sl_alb}")[0] == 401, ar)
    dv = call("GET", "/api/defs")
    an = [r for r in dv["anonLinks"].get(sl_alb, []) if r["url"].endswith("/s/sltest-bald")]
    check("Smart-Album-Panel: Link ohne Person als «Allgemein» mit Zustand, Aufrufe pro Album", len(an) == 1 and an[0]["person"] == "Allgemein"
          and an[0]["valid"] and an[0]["meta"] and not an[0]["pw"] and an[0]["ids"] == [sid]
          and dv["albumViews"][sl_alb]["views"] == 10 and not any(sl_alb == a and any(r["person"] == "Allgemein" for r in rs) for a, rs in dv["personLinks"].items()), (an, dv["albumViews"].get(sl_alb)))
    st, svg, hd = web("GET", f"/api/links/{sl_soon['id']}/qr", cookie=COOKIE)
    check("QR-Code: SVG zum Link", st == 200 and svg.startswith("<svg") and hd["Content-Type"] == "image/svg+xml", svg[:80])
    check("QR-Code: ohne Anmeldung nicht", web("GET", f"/api/links/{sl_soon['id']}/qr")[0] == 401)
    call("PATCH", f"/api/shared-links/{sl_old['id']}", {"expiresAt": "2020-01-01T23:59:59.000Z"}, base=mb)
    expired_managed = [r["id"] for r in LL().values() if r["expired"] and r["managed"]]
    cu = call("POST", "/api/links/cleanup", {})
    after = LL()
    check("Aufräumen: abgelaufene weg, gültige und verwaltete bleiben", cu["removed"] >= 1 and sl_old["id"] not in after and sl_soon["id"] in after
          and all(i in after for i in expired_managed) and not any(r["expired"] and not r["managed"] for r in after.values()), cu)
    call("DELETE", f"/api/links/{sl_ind['id']}")
    check("Löschen: Foto-Link weg", sl_ind["id"] not in LL() and not any(l["id"] == sl_ind["id"] for l in mock()["links"]))
    # --- Fremde Quellen (docs/shares-api.md): Mosaik liefert, Collage 401, Reels nicht erreichbar ----------------
    import threading as _th
    from http.server import BaseHTTPRequestHandler as _BH, ThreadingHTTPServer as _TS
    seen_auth = []
    _vd_today = dt.date.today().isoformat(); _vd_old = (dt.date.today() - dt.timedelta(days=3)).isoformat()
    _vd_today2 = (dt.date.today() - dt.timedelta(days=1)).isoformat()
    class _Shares(_BH):
        def log_message(self, *a): pass
        def do_GET(self):
            seen_auth.append(self.headers.get("Authorization"))
            if self.path != "/api/internal/shares" or self.headers.get("Authorization") != "Bearer shares-test-key":
                self.send_response(401); self.end_headers(); return
            body = json.dumps({"source": "mosaik", "version": "0.4.26",
                "works": [{"id": "w1", "title": "Sommer-Mosaik", "created": "2026-11-16T18:30:00Z", "bytes": 5000, "video": True},
                          {"id": "w/2", "title": "kaputt"}, "quatsch", {"id": "w3", "title": "Ohne Grösse", "created": "2026-11-01", "bytes": -1}],
                "storage": {"bytes": 123456, "files": 7, "measured": "2026-11-25T05:00:00Z"}, "shares": [
                {"id": "m1", "title": "Sommer", "url": "https://links.example.test/mosaics/m1/", "item": "Sommer-Mosaik", "person": "Petra",
                 "created": "2026-11-16T18:30:00Z", "expires": utc_day(2) + "T18:30:00Z", "protected": True, "views": 5,
                 "viewDays": [{"date": _vd_today, "views": 3}, {"date": _vd_old, "views": 1}, {"date": "2001-01-01", "views": 9},
                              {"date": "17.11.2026", "views": 2}, {"date": _vd_today2, "views": 0}, "kaputt"],
                 "likes": 4, "likeDays": [{"date": _vd_today, "likes": 2}, {"date": "2001-01-01", "likes": 1}, {"date": _vd_old, "likes": True}],
                 "preview": "https://links.example.test/mosaics/m1/poster.jpg", "open": "https://mosaik.example.test/#p=1", "revocable": True,
                 "work": "w1", "downloads": 2, "downloadDays": [{"date": _vd_today, "downloads": 2}, {"date": _vd_old, "downloads": "x"}]},
                {"id": "m0", "title": "Alt", "url": "https://links.example.test/mosaics/m0/", "item": "Alt", "person": None,
                 "created": "2026-01-01T00:00:00Z", "expires": "2026-02-01T00:00:00Z", "protected": False, "views": None, "preview": None, "open": "https://mosaik.example.test/"},
                {"id": "x');alert(1)//", "title": "Böse", "url": "https://x.example.test/", "item": "", "created": "", "expires": None, "protected": False, "open": ""},
                {"id": "m2", "title": "Kein Link", "url": "javascript:alert(1)", "item": "", "created": "", "expires": None, "protected": False, "open": ""},
                {"id": "m3", "title": "Herbst", "url": "https://links.example.test/mosaics/m3/", "item": "", "person": "Petra", "created": "2026-11-01T10:00:00Z",
                 "expires": utc_day(2) + "T18:30:00Z", "protected": False, "download": True, "metadata": False, "active": True, "open": "",
                 "actions": ["expiry", "validFrom", "password", "download", "metadata", "off", "delete", "quatsch", 7]},
                {"id": "m4", "title": "Winter", "url": "https://links.example.test/mosaics/m4/", "item": "", "created": "", "expires": None,
                 "protected": False, "active": False, "offSince": "2026-11-19T08:00:00Z", "open": "", "actions": ["expiry", "off"]}]}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(body)
        def do_PATCH(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            seen_patch.append((self.path, self.headers.get("Authorization"), body))
            if self.path == "/api/internal/shares/m4" and "expires" in body:
                self.send_response(409); self.end_headers(); return
            if body.get("password") == "nein!":
                out = json.dumps({"error": "Passwort  zu\neinfach"}).encode()
                self.send_response(400); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(out); return
            self.send_response(200 if self.path in ("/api/internal/shares/m3", "/api/internal/shares/m4") else 404)
            self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(b"{}")
        def do_DELETE(self):
            seen_del.append((self.path, self.headers.get("Authorization")))
            self.send_response(204 if self.path == "/api/internal/shares/m1" else 404); self.end_headers()
    seen_del, seen_patch = [], []
    SP = free_port(); srv = _TS(("127.0.0.1", SP), _Shares); _th.Thread(target=srv.serve_forever, daemon=True).start()
    with open(fam_file, "w", encoding="utf-8") as f:
        json.dump([{"id": "smart", "name": "Immich Smart Albums", "url": f"http://127.0.0.1:{PORT}"},
                   {"id": "mosaik", "name": "Mosaik", "url": f"http://127.0.0.1:{SP}"},
                   {"id": "collage", "name": "Collage", "url": f"http://127.0.0.1:{SP}/falsch"},
                   {"id": "reels", "name": "Reels", "url": f"http://127.0.0.1:{free_port()}"}], f)
    fl = call("GET", "/api/links")
    fx = {r["id"]: r for r in fl["links"] if r.get("sourceKey") != "immich"}
    check("Fremde Quellen: Mosaik mit Schlüssel geholt, Collage 401 und Reels unerreichbar ausgegraut, Immich unverändert",
          "Bearer shares-test-key" in seen_auth and fl["sources"].get("mosaik") == {"label": "Mosaik", "ok": True}
          and fl["sources"]["collage"]["ok"] is False and fl["sources"]["reels"]["ok"] is False and "smart" not in fl["sources"]
          and any(r.get("sourceKey") == "immich" for r in fl["links"]), fl["sources"])
    m1 = fx.get("mosaik:m1") or {}
    check("Fremde Quellen: Erstellt am mit Uhrzeit", m1.get("createdAt") == "2026-11-16T18:30:00Z" and m1.get("created") == "2026-11-16", m1.get("createdAt"))
    check("Fremde Quellen: Zeile im gemeinsamen Format, ohne Aktionen, Öffnen in Mosaik; abgelaufene markiert; ungültige ID/URL fallen weg",
          set(fx) == {"mosaik:m1", "mosaik:m0", "mosaik:m3", "mosaik:m4"} and m1.get("person") == "Petra" and m1.get("password") is True and m1.get("days") == 2
          and m1.get("expired") is False and m1.get("views") == 5 and m1.get("actions") == ["qr", "revoke"] and fx["mosaik:m0"]["actions"] == ["qr"] and m1.get("open") == "https://mosaik.example.test/#p=1"
          and m1.get("openLabel") == "Mosaik" and m1.get("type") == "FOREIGN" and m1.get("preview", "").endswith("poster.jpg")
          and fx["mosaik:m0"]["expired"] is True and fx["mosaik:m0"]["person"] == "", fx)
    check("Fremde Quellen: Statistik mit %3A in der ID geht", call("GET", "/api/links/mosaik%3Am1/days")["id"] == "mosaik:m1")
    vd = call("GET", "/api/links/mosaik:m1/days")
    check("Fremde Quellen: viewDays als Tageswerte, Rest «ohne Datum», Unbrauchbares und zu Altes fallen weg (Entscheid 37)",
          vd["days"] == [{"date": _vd_today, "views": 3, "likes": 2}, {"date": _vd_old, "views": 1, "likes": 0}] and vd["views"] == 5 and vd["undated"] == 1
          and vd["since"] == _vd_old and m1.get("viewDays") is True and fx["mosaik:m0"].get("viewDays") is False, vd)
    vdr = call("GET", f"/api/links/mosaik:m1/days?from={_vd_today}")
    check("Fremde Quellen: viewDays mit Zeitraum", vdr["days"] == [{"date": _vd_today, "views": 3, "likes": 2}] and vdr["total"] == 3, vdr)
    # --- Likes der Marken (Entscheid 79) und QR für alle Links (Entscheid 80) -------------------------------
    lk_file = json.load(open(os.path.join(data, "link_likes.json"), encoding="utf-8"))
    check("Likes: Zahl und Tageswerte der Marke, fehlendes Feld = None, Unbrauchbares und zu Altes fallen weg",
          m1.get("likes") == 4 and m1.get("likeDays") is True and fx["mosaik:m0"].get("likes") is None
          and vd["likes"] == 4 and vd["likeTotal"] == 2 and lk_file.get("mosaik:m1") == {"likes": 4, "days": {_vd_today: 2}}
          and "mosaik:m0" not in lk_file, (vd, lk_file))
    # --- Statistik (Entscheide 86–93): Rohdaten aller Marken -----------------------------------------------
    sx = call("GET", "/api/stats")
    sb = {b["key"]: b for b in sx["brands"]}
    sl = {l["id"]: l for l in sx["links"]}
    sm1 = sl.get("mosaik:m1") or {}
    check("Statistik: Marken in fester Reihenfolge, Smart ohne Downloads, Collage/Reels nicht erreichbar",
          [b["key"] for b in sx["brands"]] == ["smart", "mosaik", "collage", "reels"] and sb["smart"]["downloads"] is False
          and sb["mosaik"] == {"key": "mosaik", "label": "Mosaik", "ok": True, "works": True, "storage": True, "downloads": True}
          and sb["collage"]["ok"] is False and sb["reels"]["works"] is False and sx["today"] == _vd_today, sx["brands"])
    check("Statistik: Markenfilter nach dem ersten Laden gezeichnet (Chips fehlten, wenn die Box vor den Daten offen war)",
          "await stLoad();stCtl();stRender()" in open(os.path.join(HERE, "..", "app", "index.html"), encoding="utf-8").read())
    _ui = open(os.path.join(HERE, "..", "app", "index.html"), encoding="utf-8").read()
    _en = open(os.path.join(HERE, "..", "app", "texts.en.js"), encoding="utf-8").read()
    check("Smart-Tags UI (1.0.145): Editor, Tag ändern, Suche mit Ziel Tag, Album-Knopf, Hilfe DE/EN, Texte EN",
          all(x in _ui for x in ("function stgOpen(", "function retagOpen(", 'id="sqMTag"', "function stgForAlbum(", "function stgBlocked("))
          and _ui.count('data-k="smart-tags"') == 2 and "const STG=" in _ui and "const ST=" not in _ui
          and all(f'"{k}":' in _en for k in ("Smart-Tags", "Speichern und jetzt taggen", "Wieder zulassen", "Tag ändern …", "Ändern")))
    check("Tags: laufender Auftrag von Hand in der Kachel Tags, auch nach dem Zurückkommen (1.0.146)",
          'id="tgRun"' in _ui and "async function tgRunWatch(" in _ui and "tgRunWatch()});" in _ui and "localStorage.tgRunSeen=r.finished" in _ui
          and all(f'"{k}":' in _en for k in ("» wird gesetzt:", "{0} von {1} Fotos", "· fertig {0}", "Quelle «{0}»")))
    check("Tags: erste Ebene mit Kennzahlen und Menü «Smart-Tags» / «Tags verwalten», Tag-Tabelle im Panel (1.0.146)",
          'id="tgKpi"' in _ui and '<div class="tgMenu"><div id="stgLine" hidden></div><div id="tgLine"></div></div>' in _ui
          and '<div id="tgHome" hidden><div id="tgMgr">' in _ui and "function tgMgr(keep)" in _ui and "function tgKpi()" in _ui
          and "TB.open('tgm','Tags verwalten'" in _ui and "{level:0,acts:TG.write" not in _ui and "level:tgB()+lv" in _ui
          and "e.target.closest('#left section.box, .tgMenu section.box, .clBox')" in _ui and 'id="tgMB"' in _ui and 'id="stgMB"' in _ui
          and all(f'"{k}":' in _en for k in ("Tags verwalten", "Läuft gerade", "{0} oberste Ebene")))
    check("Statistik: Werke der Marke geprüft (ungültige ID fällt weg, Grösse nur ganzzahlig ≥ 0), Smart-Werke = Smart-Alben",
          [w for w in sx["works"] if w["brand"] == "mosaik"] == [
              {"id": "w1", "title": "Sommer-Mosaik", "created": "2026-11-16", "video": True, "bytes": 5000, "brand": "mosaik"},
              {"id": "w3", "title": "Ohne Grösse", "created": "2026-11-01", "video": False, "bytes": None, "brand": "mosaik"}]
          and len([w for w in sx["works"] if w["brand"] == "smart"]) == len(call("GET", "/api/defs")["defs"]), ([w for w in sx["works"] if w["brand"] == "smart"], len(call("GET", "/api/defs")["defs"])))
    check("Statistik: Speicher der Marke und von Smart",
          sx["storage"]["mosaik"] == {"bytes": 123456, "files": 7, "measured": "2026-11-25T05:00:00Z"}
          and isinstance(sx["storage"]["smart"]["bytes"], int) and sx["storage"]["smart"]["files"] > 0, sx["storage"])
    check("Statistik: Link der Marke mit Tageswerten, Downloads, Video aus dem Werk, Einstellungen",
          sm1.get("viewDays") == {_vd_today: 3, _vd_old: 1} and sm1.get("likeDays") == {_vd_today: 2} and sm1.get("downloads") == 2
          and sm1.get("downloadDays") == {_vd_today: 2} and sm1.get("video") is True and sm1.get("work") == "w1" and sm1.get("pw") is True
          and sm1.get("exp") is True and sm1.get("active") is True and sm1.get("overview") is False and sm1.get("last") == _vd_today
          and sl["mosaik:m0"]["active"] is False and sl["mosaik:m0"]["downloads"] is None, sm1)
    check("Statistik: Smart-Links und Übersichten (Übersicht ist kein Link)",
          any(l["brand"] == "smart" and not l["overview"] for l in sx["links"])
          and any(l["brand"] == "smart" and l["overview"] and l["id"].startswith("code:") for l in sx["links"]), [l["id"] for l in sx["links"]])
    check("Statistik: ohne Anmeldung 401", web("GET", "/api/stats")[0] == 401)
    _sr = subprocess.run([sys.executable, "-I", "-c", "import sys,json;sys.path.insert(0," + repr(os.path.dirname(APP)) + ");import app;"
                          "print('R='+json.dumps([app.stat_row('smart',r,{},{},None)['created'] for r in ("
                          "{'id':'a','created':'2026-11-25','createdAt':'2026-11-25T23:30:00.000Z'},{'id':'b','created':'2026-11-25 23:30'},{'id':'c'})]))"],
                         env=dict(env, DATA_DIR=tempfile.mkdtemp()), capture_output=True, text=True, timeout=30).stdout
    _sr = json.loads(_sr.split("R=")[-1]) if "R=" in _sr else _sr
    check("Statistik: Erstelldatum eines Links als Zürcher Tag (23:30 UTC = nächster Tag), nicht als UTC-Datum",
          _sr == [__import__("datetime").datetime(2026, 11, 25, 23, 30, tzinfo=__import__("datetime").timezone.utc).astimezone().date().isoformat(),
                  "2026-11-25", ""] and _sr[0] != "2026-11-25" or time.localtime().tm_gmtoff == 0, _sr)
    st, svg, hd = web("GET", "/api/links/mosaik:m1/qr", cookie=COOKIE)
    check("QR-Code: auch für Links anderer Marken", st == 200 and svg.startswith("<svg") and "svg" in hd.get("Content-Type", ""), (st, svg[:80]))
    check("QR-Code: unbekannter Link der Marke abgelehnt", web("GET", "/api/links/mosaik:zz/qr", cookie=COOKIE)[0] == 400)
    check("Fremde Quellen: Ändern ohne gemeldete Aktion und Löschen abgelehnt", "Mosaik kann das noch nicht" in call_err("POST", "/api/links/mosaik:m1/expiry", {"days": 7})
          and "Geht hier nicht" in call_err("DELETE", "/api/links/mosaik:m1") and not seen_patch, seen_patch)
    # --- Links der Marken ändern (Vorschlag 20.11.2026: actions + PATCH) -----------------------------------
    m3, m4 = fx["mosaik:m3"], fx["mosaik:m4"]
    check("Marken ändern: Aktionen aus actions übernommen, Unbekanntes fällt weg; Download und Deaktiviert aus der Marke",
          m3["actions"] == ["qr", "dl", "expiry", "meta", "off", "pw", "revoke", "validfrom", "settings"] and m3["dl"] is True and m3["off"] is False
          and m3["meta"] is False and m4["meta"] is True
          and m4["actions"] == ["qr", "expiry", "off"] and m4["off"] is True and m4["offSince"] == "2026-11-19T08:00:00Z", (m3, m4))
    def _dend(d):
        return dt.datetime(d.year, d.month, d.day, 23, 59, 59).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    def last_patch():
        return seen_patch[-1] if seen_patch else None
    _u = dt.date.today() + dt.timedelta(days=10)
    call("POST", "/api/links/mosaik%3Am3/expiry", {"until": _u.isoformat()})
    check("Marken ändern: Gültig bis als PATCH mit Schlüssel, Ende des Tages", last_patch() == ("/api/internal/shares/m3", "Bearer shares-test-key", {"expires": _dend(_u)}), seen_patch)
    call("POST", "/api/links/mosaik:m3/expiry", {"until": None})
    check("Marken ändern: unbegrenzt = expires null", last_patch()[2] == {"expires": None}, last_patch())
    _old = dt.datetime.fromisoformat(utc_day(2) + "T18:30:00+00:00").astimezone().date()
    call("POST", "/api/links/mosaik:m3/expiry", {"days": 7})
    check("Marken ändern: Verlängern ab dem bisherigen Ende", last_patch()[2] == {"expires": _dend(_old + dt.timedelta(days=7))}, last_patch())
    _f = dt.date.today() + dt.timedelta(days=1)
    call("POST", "/api/links/mosaik:m3/validfrom", {"validFrom": _f.isoformat()})
    _vf = dt.datetime(_f.year, _f.month, _f.day).astimezone().astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    check("Marken ändern: Gültig ab als Tagesbeginn", last_patch()[2] == {"validFrom": _vf}, last_patch())
    call("POST", "/api/links/mosaik:m3/validfrom", {"validFrom": ""})
    check("Marken ändern: Gültig ab leer = sofort", last_patch()[2] == {"validFrom": None}, last_patch())
    call("POST", "/api/links/mosaik:m3/settings", {"allowDownload": False, "password": " geheim "})
    check("Marken ändern: Download und Passwort", last_patch()[2] == {"download": False, "password": "geheim"}, last_patch())
    call("POST", "/api/links/mosaik:m3/settings", {"password": ""})
    check("Marken ändern: Passwort entfernen = null", last_patch()[2] == {"password": None}, last_patch())
    call("POST", "/api/links/mosaik:m3/settings", {"showMetadata": True})
    check("Marken ändern: Metadaten (Entscheid 50)", last_patch()[2] == {"metadata": True}, last_patch())
    n = len(seen_patch)
    check("Marken ändern: zu kurzes Passwort und Metadaten ohne gemeldete Aktion abgelehnt, ohne PATCH",
          "4 Zeichen" in call_err("POST", "/api/links/mosaik:m3/settings", {"password": "abc"})
          and "kann das noch nicht" in call_err("POST", "/api/links/mosaik:m4/settings", {"showMetadata": False}) and len(seen_patch) == n)
    check("Marken ändern: Fehlertext der Marke (400) weitergegeben", "Mosaik: Passwort zu einfach" in call_err("POST", "/api/links/mosaik:m3/settings", {"password": "nein!"}))
    call("POST", "/api/links/mosaik:m3/off", {})
    _p1 = last_patch()[2]
    call("POST", "/api/links/mosaik:m4/on", {"days": 30})
    check("Marken ändern: Deaktivieren und Aktivieren", _p1 == {"active": False} and last_patch() == ("/api/internal/shares/m4", "Bearer shares-test-key", {"active": True}), seen_patch[-2:])
    n = len(seen_patch)
    check("Marken ändern: nicht gemeldete Aktion ohne PATCH abgelehnt", "kann das noch nicht" in call_err("POST", "/api/links/mosaik:m4/settings", {"password": "geheim"})
          and "kann das noch nicht" in call_err("POST", "/api/links/mosaik:m4/validfrom", {"validFrom": _f.isoformat()})
          and "Schon deaktiviert" in call_err("POST", "/api/links/mosaik:m4/off", {}) and len(seen_patch) == n)
    check("Marken ändern: 409 der Marke = kann das noch nicht", "Mosaik kann das noch nicht" in call_err("POST", "/api/links/mosaik:m4/expiry", {"until": None}))
    check("Marken ändern: Protokoll mit Marke und Person", any("in Mosaik: Download aus, Passwort gesetzt" in e.get("what", "") and e.get("person") == "Petra"
          for e in call("GET", "/api/protocol")["entries"]), call("GET", "/api/protocol")["entries"][:3])
    n = len(seen_patch)
    bk = call("POST", "/api/links/bulk", {"ids": ["mosaik:m3", "mosaik:m0", "mosaik:m4"], "action": "off"})
    check("Marken ändern: Mehrfachaktion über die Marke, ohne Aktion übersprungen", bk["changed"] == 1 and [x["why"] for x in bk["skipped"]] == ["Mosaik kann das noch nicht", "schon deaktiviert"]
          and seen_patch[n:] == [("/api/internal/shares/m3", "Bearer shares-test-key", {"active": False})], (bk, seen_patch[n:]))
    n = len(seen_patch)
    bm = call("POST", "/api/links/bulk", {"ids": ["mosaik:m3", "mosaik:m4"], "action": "meta", "on": True})
    check("Marken ändern: Metadaten in der Mehrfachaktion über die Marke", bm["changed"] == 1 and [x["why"] for x in bm["skipped"]] == ["Mosaik kann das noch nicht"]
          and seen_patch[n:] == [("/api/internal/shares/m3", "Bearer shares-test-key", {"metadata": True})], (bm, seen_patch[n:]))
    check("Widerrufen: nur wenn die Marke revocable meldet", "noch nicht" in call_err("POST", "/api/links/mosaik:m0/revoke", {})
          and not seen_del, seen_del)
    imm_id = next(r["id"] for r in fl["links"] if r.get("sourceKey") == "immich")
    check("Widerrufen: nicht für Immich-Links", "Geht hier nicht" in call_err("POST", f"/api/links/{imm_id}/revoke", {}))
    rv = call("POST", "/api/links/mosaik%3Am1/revoke", {})
    check("Widerrufen: DELETE an die Marke mit Schlüssel", rv == {"ok": True}
          and seen_del == [("/api/internal/shares/m1", "Bearer shares-test-key")], seen_del)
    os.remove(fam_file); srv.shutdown()
    for r in LL().values():
        if r["albumId"] == sl_alb or (r["slug"] or "").startswith(sl_code):
            call("DELETE", f"/api/links/{r['id']}")

    # --- Einzelne Dateien (Filme, Fotos) teilen -----------------------------------------
    oi = call("POST", "/api/links/objects", {"q": "https://immich.example.test/photos/a17\nhttps://immich.example.test/albums/x?at=a21, a22 a7 a99999"})
    check("Dateien: aus Adressen, ?at= und IDs; Papierkorb und Unbekannte gemeldet", [o["id"] for o in oi["objects"]] == ["a17", "a21", "a22"]
          and oi["missing"] == ["a7", "a99999"] and oi["objects"][0]["type"] == "VIDEO" and oi["objects"][0]["title"] == "IMG_a17"
          and oi["objects"][1]["type"] == "IMAGE", oi)
    check("Dateien: leere oder falsche Adresse abgelehnt", "Keine Adresse" in call_err("POST", "/api/links/objects", {"q": " "})
          and "Adresse" in call_err("POST", "/api/links/objects", {"q": "https://immich.example.test/albums/"}))
    fs = call("POST", "/api/links/objects/search", {"q": "IMG_a17"})
    check("Suche: nach Dateiname", "a17" in [o["id"] for o in fs["objects"]], fs)
    fv = call("POST", "/api/links/objects/search", {"q": "img", "kind": "VIDEO"})
    check("Suche: Kleinschreibung findet IMG_, Filter nur Filme", fv["objects"] and all(o["type"] == "VIDEO" for o in fv["objects"])
          and fv["more"] is True and all(o["duration"] is not None for o in fv["objects"]), fv["objects"][:2])
    call("PUT", "/api/assets/a27", {"description": "Hochzeit Tanz"}, base=mb)
    check("Suche: nach Beschreibung, gross oder klein", [o["id"] for o in call("POST", "/api/links/objects/search", {"q": "hochzeit"})["objects"]] == ["a27"])
    check("Suche: zu kurz oder falscher Typ abgelehnt", "2 Zeichen" in call_err("POST", "/api/links/objects/search", {"q": "a"})
          and "kind" in call_err("POST", "/api/links/objects/search", {"q": "img", "kind": "PDF"}))
    ob_code = call("POST", "/api/recipients/new", {"name": "Film Fritz"})["code"]
    co = call("POST", "/api/links", {"assetIds": ["a17"], "codes": [ob_code], "allowDownload": True, "title": "Hochzeitsfilm"})
    film = next(l for l in mock()["links"] if l.get("slug") == f"{ob_code}-hochzeitsfilm")
    check("Film teilen: Link <Code>-<titel>, Titel als Beschreibung, 30 Tage", co["created"] == 1 and film["assetIds"] == ["a17"]
          and film["description"] == "Hochzeitsfilm" and (film["expiresAt"] or "")[:10] == utc_day(30) and film["allowDownload"] is True, film)
    co2 = call("POST", "/api/links", {"assetIds": ["a21", "a22"], "codes": [ob_code], "expiresAt": ""})
    two = next(l for l in mock()["links"] if l.get("slug") == f"{ob_code}-2-dateien")
    check("Mehrere Dateien: ein Link, leeres Ablaufdatum = unbegrenzt", co2["created"] == 1 and two["assetIds"] == ["a21", "a22"]
          and not two.get("expiresAt"), two)
    old_f = call("POST", "/api/shared-links", {"type": "INDIVIDUAL", "assetIds": ["a23"], "slug": f"{ob_code}-alt", "expiresAt": "2020-01-01T23:59:59.000Z"}, base=mb)
    trash_f = call("POST", "/api/shared-links", {"type": "INDIVIDUAL", "assetIds": ["a7"], "slug": f"{ob_code}-weg"}, base=mb)
    st, body, _ = pub(f"/s/{ob_code}")
    check("Übersicht: Abschnitt «Einzelne Dateien» mit Film und Vorschaubild", st == 200 and "Einzelne Dateien (2)" in body
          and f'/s/{ob_code}-hochzeitsfilm"' in body and f"/api/assets/a17/thumbnail?slug={ob_code}-hochzeitsfilm" in body
          and "Film · 1:23" in body and "2 Dateien" in body, body[-1500:])
    check("Übersicht: abgelaufene Datei und Papierkorb nicht dabei", f"{ob_code}-alt" not in body and f"{ob_code}-weg" not in body)
    check("Übersicht: Beschreibung zählt Dateien", 'content="0 Alben · 2 Dateien"' in body, re.findall(r'og:description" content="[^"]*"', body))
    pv_wait()  # Erstellen stösst die Vorschau an
    call("POST", "/api/share/preview", {})
    pv_wait()
    fe = pv_index().get(film["id"], {})
    st, img, hd = pub(f"/og/{ob_code}-hochzeitsfilm.jpg")
    check("Vorschau: Film-Link aus dem Film selbst", fe.get("ids") == ["a17"] and fe.get("videos") == ["a17"] and st == 200
          and img == "WEBPa17", (fe, st, img[:20]))
    check("Vorschau: Übersicht nimmt die Dateien mit", set(pv_index().get("code:" + ob_code, {}).get("ids", [])) <= {"a17", "a21", "a22"}
          and pub(f"/s/{ob_code}/_vorschau")[0] == 200)
    check("Person mit Dateien: nicht löschbar", "geteilten Dateien" in call_err("DELETE", f"/api/recipients/{ob_code}"))
    for l in mock()["links"]:
        if (l.get("slug") or "").startswith(ob_code):
            call("DELETE", f"/api/links/{l['id']}")
    call("DELETE", f"/api/recipients/{ob_code}")
    check("Person ohne Dateien: gelöscht", pub(f"/s/{ob_code}")[0] == 404)

    # --- Protokoll: wann, wer, was ------------------------------------------------------
    pr = call("GET", "/api/protocol")
    pe = pr["entries"]
    check("Protokoll: neueste zuerst, Anmelden, Mosaik über die Verbindung, Link für eine Person, Widerruf",
          pr["keep"] == 2000 and pe and pe[0]["when"] >= pe[-1]["when"]
          and any(e["what"] == "Angemeldet" and e["who"] == "roger" for e in pe)
          and any("erstellt für 'Neu Nina'" in e["what"] and e["who"] == "Mosaik" and e["person"] == "Neu Nina" for e in pe)
          and any("in Mosaik widerrufen" in e["what"] and e["person"] == "Petra" and e["who"] == "roger" for e in pe),
          [e["what"] for e in pe[:8]])
    rq = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/protocol.csv?who=Petra", headers={"Cookie": f"sa_session={COOKIE}"})
    with urllib.request.urlopen(rq) as r:
        csv_b, csv_h = r.read(), r.headers
    csv_l = csv_b.decode("utf-8-sig").strip().splitlines()
    check("Protokoll: CSV mit BOM und Kopf, gefiltert nach Person, als Download",
          csv_b.startswith(b"\xef\xbb\xbf") and csv_l[0] == "Wann;Wer;Was;Person" and len(csv_l) >= 2
          and all("Petra" in l for l in csv_l[1:]) and "attachment" in (csv_h.get("Content-Disposition") or ""), csv_l[:3])
    check("Protokoll: Datei im Datenordner", os.path.isfile(os.path.join(data, "protocol.jsonl")))
    rq = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/protocol.csv?q=WIDERRUF+mosaik", headers={"Cookie": f"sa_session={COOKIE}"})
    with urllib.request.urlopen(rq) as r:
        csv_q = r.read().decode("utf-8-sig").strip().splitlines()
    check("Protokoll: CSV mit Suche, alle Wörter, Wortteil, ohne Gross/klein", len(csv_q) >= 2
          and all("widerrufen" in l.lower() and "mosaik" in l.lower() for l in csv_q[1:]), csv_q[:3])
    rq = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/protocol.csv?q=GELOSCHT", headers={"Cookie": f"sa_session={COOKIE}"})
    with urllib.request.urlopen(rq) as r:
        csv_a = r.read().decode("utf-8-sig").strip().splitlines()
    check("Protokoll: Suche ohne Akzente («geloscht» trifft «gelöscht»)", len(csv_a) >= 2 and all("gelöscht" in l for l in csv_a[1:]), csv_a[:3])
    check("Protokoll und Shared Links: Suche und Sortieren in der Seite", all(x in html_src for x in ('id="logQ"', "logSortBy", "sortRows(", "lkSortBy", "ohne Datum")))
    # --- Gültig ab (Entscheid 39) -----------------------------------------------------------
    d_ = lambda n: (dt.date.today() + dt.timedelta(days=n)).isoformat()
    de_ = lambda d: f"{d[8:10]}.{d[5:7]}.{d[:4]}"
    vfile = os.path.join(data, "link_valid.json")
    vread = lambda: json.load(open(vfile, encoding="utf-8")) if os.path.isfile(vfile) else {}
    plog = lambda: open(os.path.join(data, "protocol.jsonl"), encoding="utf-8").read()

    def lget(path, headers=None):
        rq = urllib.request.Request(f"http://127.0.0.1:{LPORT}{path}", headers=headers or {})
        try:
            with urllib.request.build_opener(NoRedir).open(rq) as r: return r.status, r.read().decode(), r.headers
        except urllib.error.HTTPError as e: return e.code, e.read().decode(), e.headers

    def wait_for(f, sec=8):
        end = time.time() + sec
        while time.time() < end:
            if f(): return True
            time.sleep(0.3)
        return False
    cv = call("POST", "/api/links", {"assetIds": ["a13"], "codes": [sl_code], "validFrom": d_(3), "expiresAt": d_(20), "title": "Vorfreude"})
    vl = next(l for l in mock()["links"] if l.get("assetIds") == ["a13"])
    vslug, vid, vj = vl["slug"], vl["id"], vread()
    check("Gültig ab: in Immich gesperrt (Ablauf in der Vergangenheit), Start und Ende in link_valid.json", cv["created"] == 1
          and vl["expiresAt"] == "2000-01-01T00:00:00.000Z" and vj.get(vid, {}).get("from") == d_(3)
          and (vj[vid].get("exp") or "")[:10] == d_(20), (vl, vj))
    check("Gültig ab: link_valid.json ohne Codes und Slugs", sl_code not in open(vfile, encoding="utf-8").read())
    vr = LL()[vid]
    check("Gültig ab: Liste mit pending, validFrom (00:00 Lokalzeit als UTC), Ablauf aus der Datei, Aktion validfrom",
          vr["pending"] and not vr["expired"] and vr["expires"] == d_(20) and vr["days"] == 20 and "validfrom" in vr["actions"]
          and vr["validFrom"] == _dt(*map(int, d_(3).split("-"))).astimezone(_tz.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), vr)
    check("Gültig ab: sofort gültige Links ohne pending", len(LL()) > 1 and all(not r["pending"] and r["validFrom"] is None for k, r in LL().items() if k != vid))
    check("Gültig ab: Vergangenheit, Ablauf vor Start und falsches Format abgelehnt",
          "Vergangenheit" in call_err("POST", "/api/links", {"assetIds": ["a14"], "codes": [sl_code], "validFrom": d_(-1)})
          and "bevor er gilt" in call_err("POST", "/api/links", {"assetIds": ["a14"], "codes": [sl_code], "validFrom": d_(9), "expiresAt": d_(5)})
          and "JJJJ-MM-TT" in call_err("POST", "/api/links", {"assetIds": ["a14"], "codes": [sl_code], "validFrom": "1.1.2030"})
          and not any(l.get("assetIds") == ["a14"] for l in mock()["links"]))
    # Smart merkt sich Slugs kurz (link_by_ref: unbekannte frühestens nach 5 s neu): neuer Link ist nach höchstens 5 s bekannt
    wait_for(lambda: "/og/wait/" in lget(f"/og/g/{vslug}.js")[1], 8)
    st, js, hd = lget(f"/og/g/{vslug}.js")
    st2, js2, _ = lget("/og/g/sltest-bald.js")
    check("Gültig ab: Skript /og/g/ leitet gesperrte Links zur Hinweisseite, sonst leer", st == 200 and f"/og/wait/{vslug}" in js
          and hd["Content-Type"].startswith("text/javascript") and hd["Cache-Control"] == "no-store" and st2 == 200 and js2 == "", (st, js, js2))
    st, pg, _ = lget(f"/og/wait/{vslug}", {"Accept-Language": "de-CH,de;q=0.9"})
    st_en, pg_en, _ = lget(f"/og/wait/{vslug}", {"Accept-Language": "en-GB"})
    d3 = d_(3)
    en_d = f"{int(d3[8:10])} {['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][int(d3[5:7]) - 1]} {d3[:4]}"
    check("Gültig ab: Hinweisseite deutsch und englisch", st == 200 and f"Dieser Link ist ab {de_(d3)} gültig." in pg
          and st_en == 200 and f"This link is valid from {en_d}." in pg_en, (pg[-200:], pg_en[-200:]))
    st_u, pg_u, hd_u = lget(f"/og/wait/{vslug}")
    csp_u = hd_u.get("Content-Security-Policy", "")
    check("Gültig ab: Hinweisseite mit Umami (ohne Auto-Track, Pfad /s/, Ereignis «Hinweis»), Slug nirgends, CSP erlaubt Umami",
          st_u == 200 and 'data-website-id="id-lnk"' in pg_u and 'data-auto-track="false"' in pg_u and 'data-tag="smart-album"' in pg_u
          and 'data-k="s" data-g="noch-nicht"' in pg_u and "umami.track('Hinweis',{grund:g})" in pg_u and vslug not in pg_u
          and "script-src https://umami.example.test 'sha256-" in csp_u and "connect-src https://umami.example.test" in csp_u, (pg_u[-500:], csp_u))

    def wait_html(**kv):  # Hinweisseite beim Import mit/ohne UMAMI_LINKS_ID, Key-Link (share)
        e = {k: v for k, v in env.items() if k not in ("UMAMI_LINKS_ID", "UMAMI_ID_LINKS")}
        e.update(kv, DATA_DIR=tempfile.mkdtemp())
        return subprocess.run([sys.executable, "-I", "-c", f"import sys;sys.path.insert(0,{os.path.dirname(APP)!r});import app;"
                               "sys.stdout.buffer.write(app.wait_page('2030-05-01','de','share').encode())"], env=e, capture_output=True, timeout=30).stdout.decode("utf-8")
    w1, w0 = wait_html(UMAMI_LINKS_ID="id-lnk"), wait_html()
    check("Gültig ab: Umami nur mit UMAMI_LINKS_ID, Key-Link zählt als /share/", 'data-website-id="id-lnk"' in w1 and 'data-k="share"' in w1
          and "ab 01.05.2030" in w1 and "<script" not in w0 and "ab 01.05.2030" in w0, (w1[-300:], w0[-300:]))
    check("Gültig ab: kein Vorschaubild, kein Zähler", lget(f"/og/{vslug}.jpg")[0] == 404
          and hit(f"/og/v/{vslug}.gif", "10.7.0.20") == (200, "image/gif") and not LL()[vid].get("views"), LL()[vid].get("views"))
    st, ov, _ = lget(f"/s/{sl_code}")
    check("Gültig ab: Übersicht zeigt den Link ausgegraut mit «ab …», ohne Adresse", st == 200 and 'class="wait"' in ov
          and f"ab {de_(d3)}" in ov and f"/s/{vslug}" not in ov, (st, ov[-600:]))
    call("POST", f"/api/links/{vid}/expiry", {"days": 7})
    check("Gültig ab: Verlängern merkt nur das Ende, Immich bleibt gesperrt", LL()[vid]["expires"] == d_(27)
          and mlink(vid)["expiresAt"] == "2000-01-01T00:00:00.000Z" and mlink(vid)["slug"] == vslug, (LL()[vid], mlink(vid)))
    check("Gültig ab: später ändern, Ablauf vor Start abgelehnt", "bevor er gilt" in call_err("POST", f"/api/links/{vid}/validfrom", {"validFrom": d_(40)}))
    call("POST", f"/api/links/{vid}/validfrom", {"validFrom": d_(5)})
    check("Gültig ab: Startdatum nachträglich geändert", vread()[vid]["from"] == d_(5) and LL()[vid]["pending"])
    # fällig: Start auf heute setzen, der Hintergrund schaltet frei (VALID_CHECK_SEC=1)
    vj = vread(); vj[vid]["from"] = d_(0)
    with open(vfile, "w", encoding="utf-8") as f: json.dump(vj, f)
    freed = wait_for(lambda: vid not in vread())
    check("Gültig ab: fällig freigeschaltet, Ende und Slug in Immich, Protokoll", freed and (mlink(vid)["expiresAt"] or "")[:10] == d_(27)
          and mlink(vid)["slug"] == vslug and not LL()[vid]["pending"] and f"Link 'Vorfreude' freigeschaltet (gültig ab {de_(d_(0))})" in plog(),
          (mlink(vid), plog()[-300:]))
    st, js, _ = lget(f"/og/g/{vslug}.js")
    st_w, _, hd_w = lget(f"/og/wait/{vslug}")
    check("Gültig ab: nach der Freischaltung leeres Skript, Hinweisseite leitet zum Link", js == "" and st_w == 302
          and hd_w["Location"] == f"https://links.example.test/s/{vslug}", (js, st_w, hd_w.get("Location")))
    # gültigen Link sperren, wieder sofort gültig machen, löschen; in Immich gelöschter Link
    call("POST", f"/api/links/{vid}/validfrom", {"validFrom": d_(4)})
    locked = mlink(vid)["expiresAt"] == "2000-01-01T00:00:00.000Z" and vread()[vid]["from"] == d_(4)
    call("POST", f"/api/links/{vid}/validfrom", {"validFrom": ""})
    check("Gültig ab: gültigen Link sperren und wieder sofort gültig machen", locked and vid not in vread()
          and (mlink(vid)["expiresAt"] or "")[:10] == d_(27) and "freigeschaltet (sofort gültig)" in plog(), mlink(vid))
    call("POST", f"/api/links/{vid}/validfrom", {"validFrom": d_(4)})
    call("DELETE", f"/api/links/{vid}")
    call("POST", "/api/links", {"assetIds": ["a15"], "codes": [sl_code], "validFrom": d_(2)})
    gone = next(l for l in mock()["links"] if l.get("assetIds") == ["a15"])["id"]
    call("DELETE", f"/api/debug/links/{gone}", base=mb)
    vj = vread(); vj[gone]["from"] = d_(0)
    with open(vfile, "w", encoding="utf-8") as f: json.dump(vj, f)
    check("Gültig ab: Eintrag weg beim Löschen und wenn der Link in Immich fehlt", vid not in vread() and wait_for(lambda: gone not in vread()), vread())
    # wartender Album-Link (Ablauf 2000-01-01 in Immich): nie aufgeräumt, nirgends als abgelaufen behandelt
    before = {l["id"] for l in mock()["links"]}
    call("POST", "/api/links", {"albumId": sl_alb, "codes": [sl_code], "validFrom": d_(6), "expiresAt": d_(30)})
    wl = next(l for l in mock()["links"] if l["id"] not in before)
    wid = wl["id"]
    cu = call("POST", "/api/links/cleanup", {})
    sa_w = next(r for r in call("GET", f"/api/share/album/{sl_alb}")["links"] if r["id"] == wid)
    pl = call("GET", "/api/defs")["personLinks"].get(sl_alb, [])
    check("Gültig ab: wartender Link bleibt beim Aufräumen, gilt nicht als abgelaufen", wl["expiresAt"] == "2000-01-01T00:00:00.000Z"
          and any(l["id"] == wid for l in mock()["links"]) and wid in vread() and not LL()[wid]["expired"] and LL()[wid]["pending"], (cu, LL().get(wid)))
    check("Gültig ab: Album teilen zeigt «ab …» und das gewünschte Ende, nicht 2000-01-01", sa_w["from"] == d_(6) and sa_w["expires"] == d_(30), sa_w)
    check("Gültig ab: wartender Link unter den Personen-Links des Albums", any(wl["slug"] in r.get("slugs", []) for r in pl), pl)
    call("DELETE", f"/api/links/{wid}")
    # Links mit Passwort: Übersicht ohne Bild und ohne Asset-ID (Immich prüft das Passwort bei ?slug= nicht)
    before = {l["id"] for l in mock()["links"]}
    call("POST", "/api/links", {"assetIds": ["a16"], "codes": [sl_code], "password": "geheim-test", "title": "Mit Passwort"})
    call("POST", "/api/links", {"albumId": sl_alb, "codes": [sl_code], "password": "geheim-test"})
    pw = [l for l in mock()["links"] if l["id"] not in before]
    st, ov, _ = lget(f"/s/{sl_code}")
    check("Passwort: Übersicht zeigt Links mit Passwort ohne Bild und ohne Asset-ID", len(pw) == 2 and all(l.get("password") for l in pw)
          and "Mit Passwort" in ov and ov.count("🔒") >= 2
          and not any(f"thumbnail?slug={urllib.parse.quote(l['slug'])}" in ov for l in pw) and "a16/thumbnail" not in ov, ov[-800:])
    for l in pw:
        call("DELETE", f"/api/links/{l['id']}")
    check("Gültig ab: Felder und Panel in der Seite", all(x in html_src for x in ('id="nlFrom"', 'id="nwFrom"', "fromErr(", "lkGSave(", "function setTop")))
    # --- Typ «Ordner» und Ordnerstruktur (1.0.147, docs/konzept-smart-album-typen.md §8) -------------------
    # Eigene Fotos fo1..fo12 mit eigenen Personen, damit die Zählungen der übrigen Tests gleich bleiben
    FO = "/mnt/library/photos"
    fo_paths = {"fo1": f"{FO}/2024/IMG_1.jpg", "fo2": f"{FO}/2024/Ferien Tessin/IMG_2.jpg", "fo3": f"{FO}/2024/Ferien Tessin/IMG_3.jpg",
                "fo4": f"{FO}/2024/Ferien Tessin/Tag 2/IMG_4.jpg", "fo5": f"{FO}/2024/Arbeit/IMG_5.jpg", "fo6": f"{FO}/2024-alt/IMG_6.jpg",
                "fo7": f"{FO}/2023/IMG_7.jpg", "fo8": "/mnt/library/PHOTOS/2024/IMG_8.jpg", "fo9": "/upload/library/fo9.jpg",
                "fo10": "/photos/2024/IMG_10.jpg", "fo11": "/photos/2024-alt/IMG_11.jpg", "fo12": "/photos/2024/Sub/IMG_12.jpg"}
    call("POST", "/api/debug/people", {"id": "p-fo", "name": "Ordner Test"}, base=M)
    call("POST", "/api/debug/people", {"id": "p-fo2", "name": "Ordner Zwei"}, base=M)
    for n, (aid, pth) in enumerate(fo_paths.items(), 1):
        call("POST", "/api/debug/faces", {"asset": aid, "person": "p-fo"}, base=M)
        call("POST", "/api/debug/asset", {"asset": aid, "originalPath": pth, "localDateTime": f"2024-0{1 + n % 9}-1{n % 10}T10:00:00.000Z"}, base=M)
    for aid in ("fo2", "fo4", "fo6"):
        call("POST", "/api/debug/faces", {"asset": aid, "person": "p-fo2"}, base=M)

    def fpv(rule):
        return set(call("POST", "/api/preview", {"rule": rule})["ids"])
    F24 = {"folder": {"path": f"{FO}/2024"}}
    lib0 = call("GET", "/api/debug", base=M)["libraryIdSearches"]
    check("Ordner: /photos/2024 mit Unterordnern, nie /photos/2024-alt, Gross/Klein am Pfad nachgeprüft (1.0.147)",
          fpv({"op": "and", "items": [F24], "without": []}) == {"fo1", "fo2", "fo3", "fo4", "fo5"})
    _fl = subprocess.run([sys.executable, "-I", "-c", "import sys,json;sys.path.insert(0," + repr(os.path.dirname(APP)) + ");import app" + chr(10) +
                          "s=[{'id':'lib-main','paths':['/mnt/library/']}]" + chr(10) +
                          "print('R='+json.dumps([app.folder_library(p,s) for p in ('/mnt/library/photos/2024','/photos/2024')]))"],
                         env=dict(env, DATA_DIR=tempfile.mkdtemp()), capture_output=True, text=True, timeout=30).stdout
    check("Ordner: Vorfilter libraryId, wenn der Ordner unter einem Importpfad liegt (1.0.147)",
          json.loads(_fl.split("R=")[-1]) == ["lib-main", None] and call("GET", "/api/debug", base=M)["libraryIdSearches"] >= lib0, _fl[-300:])
    check("Ordner: ohne Unterordner nur die Fotos direkt im Ordner (1.0.147)",
          fpv({"op": "and", "items": [{"folder": {"path": f"{FO}/2024/", "sub": False}}], "without": []}) == {"fo1"})
    check("Ordner: ausserhalb einer Bibliothek ohne Vorfilter, /photos/2024 trifft nicht /photos/2024-alt (1.0.147)",
          fpv({"op": "and", "items": [{"folder": {"path": "/photos/2024"}}], "without": []}) == {"fo10", "fo12"}
          and fpv({"op": "and", "items": [{"folder": {"path": "/photos/2024", "sub": False}}], "without": []}) == {"fo10"})
    check("Ordner: UND mit Person (1.0.147)",
          fpv({"op": "and", "items": [F24, {"person": "p-fo2"}], "without": []}) == {"fo2", "fo4"})
    check("Ordner: OHNE Unterordner Arbeit (1.0.147)",
          fpv({"op": "and", "items": [F24], "without": [{"folder": {"path": f"{FO}/2024/Arbeit"}}]}) == {"fo1", "fo2", "fo3", "fo4"})
    check("Ordner: ODER zweier Ordner (1.0.147)",
          fpv({"op": "or", "items": [{"folder": {"path": f"{FO}/2023"}}, {"folder": {"path": f"{FO}/2024-alt"}}], "without": []}) == {"fo6", "fo7"})
    check("Ordner: ungültige Pfade abgelehnt (relativ, *, .., nur /) (1.0.147)",
          all("Ordner ungültig" in call_err("POST", "/api/preview", {"rule": {"op": "and", "items": [{"folder": {"path": p}}], "without": []}})
              for p in ("photos/2024", "/photos/*", "/photos/../etc", "/", 5)))
    e_typ = call_err("POST", "/api/defs", {"name": "Ordner + Person", "type": "folder",
                                          "rule": {"op": "and", "items": [F24, {"person": "p-fo2"}], "without": []}})
    check("Ordner: Typ «Ordner» nur mit Ordner-Bausteinen, sonst Kombination (1.0.147)",
          "nicht zum Typ «Ordner» passen" in e_typ
          and "mindestens einen Baustein" in call_err("POST", "/api/defs", {"name": "Leer", "type": "folder",
                                                                      "rule": {"op": "and", "items": [], "without": [F24]}}), e_typ)
    fd = call("POST", "/api/defs", {"name": "Ordner 2024", "type": "folder", "mode": "exact",
                                    "rule": {"op": "and", "items": [F24], "without": []}})["id"]
    fdd = wait_sync(fd)
    fd_alb = fdd["albumId"]
    check("Ordner: Smart-Album vom Typ «Ordner» gespeichert und abgeglichen (1.0.147)",
          fdd.get("type") == "folder" and fdd["lastCount"] == 5 and not fdd.get("lastError")
          and set(next(a for a in mock()["albums"] if a["id"] == fdd["albumId"])["assets"]) == {"fo1", "fo2", "fo3", "fo4", "fo5"}, fdd)
    # Ordnerstruktur: Baum aus /view/folder/unique-paths, Zwischenebenen ohne eigene Fotos, Smart-Alben je Ordner
    for _ in range(200):
        fs = call("GET", "/api/folders?fresh=1" if _ == 0 else "/api/folders")
        if not fs["running"]:
            break
        time.sleep(0.1)
    fmap = {x["path"]: x for x in fs["folders"]}
    check("Ordnerstruktur: Wurzeln = Importpfade, Zwischenebene ohne eigene Fotos, Anzahl mit Unterordnern (1.0.147)",
          [r["path"] for r in fs["roots"]][:1] == ["/mnt/library"] and fmap[FO]["own"] == 0 and fmap[FO]["count"] == 7
          and fmap[f"{FO}/2024"]["count"] == 5 and fmap[f"{FO}/2024"]["own"] == 1 and f"{FO}/2024-alt" in fmap
          and "/photos/2024" not in fmap and not any(p.startswith("/upload") for p in fmap) and not fs["errors"], fs.get("errors"))
    check("Ordnerstruktur: Smart-Album am Ordner (1.0.147)",
          [a["id"] for a in fs["albums"].get(f"{FO}/2024", [])] == [fd], fs["albums"])
    fv = call("GET", "/api/folder?path=" + urllib.parse.quote(f"{FO}/2024"))
    fk = {x["name"]: x for x in fv["folders"]}
    check("Ordnerstruktur: Ordner zeigt Unterordner als Kacheln (Anzahl, Zeitraum, Titelbilder) und die Fotos der Ebene (1.0.147)",
          list(fk) == ["Arbeit", "Ferien Tessin"] and fk["Ferien Tessin"]["count"] == 3 and fk["Ferien Tessin"]["subs"] == 1
          and len(fk["Ferien Tessin"]["thumbs"]) == 3 and fk["Ferien Tessin"]["from"] <= fk["Ferien Tessin"]["to"]
          and fv["ids"] == ["fo1"] and fv["root"]["id"] == "lib-main" and [a["id"] for a in fv["albums"]] == [fd], fv)
    fv2 = call("GET", "/api/folder?sub=1&path=" + urllib.parse.quote(f"{FO}/2024"))
    check("Ordnerstruktur: «inkl. Unterordner» zeigt alle Fotos darunter (1.0.147)",
          set(fv2["ids"]) == {"fo1", "fo2", "fo3", "fo4", "fo5"} and fv2["count"] == 5, fv2)
    check("Ordnerstruktur: Ordner ausserhalb der Bibliotheken abgelehnt (1.0.147)",
          "in keiner Bibliothek" in call_err("GET", "/api/folder?path=/photos/2024"))
    _fc = json.load(open(os.path.join(data, "folder_cache.json"), encoding="utf-8"))
    check("Ordnerstruktur: Stand in folder_cache.json gemerkt, für den Neustart (1.0.148)",
          [x[0] for x in _fc["dirs"][f"{FO}/2024"]] == ["fo1"] and _fc["roots"][0]["path"] == "/mnt/library", list(_fc))

    def frun():
        for _ in range(200):
            r = call("GET", "/api/folders?fresh=1" if _ == 0 else "/api/folders")
            if not r["running"]:
                return {x["path"]: x for x in r["folders"]}
            time.sleep(0.1)
    call("POST", "/api/debug/asset", {"asset": "fo7", "isOffline": True}, base=M)
    _fo = frun()
    call("POST", "/api/debug/asset", {"asset": "fo7", "isOffline": False}, base=M)
    check("Ordnerstruktur: Offline-Fotos zählen nicht (1.0.148)",
          _fo[FO]["count"] == 6 and _fo[f"{FO}/2023"]["count"] == 0 and frun()[FO]["count"] == 7, _fo.get(FO))
    # Album-Detail: Kacheln mit Ordnern, Ordner der Regel als Album-Ordner, Hochgeladene als «Weitere Fotos»
    call("PUT", f"/api/albums/{fd_alb}/assets", {"ids": ["fo9"]}, base=M)
    af = call("GET", f"/api/album-folders?id={fd_alb}")
    check("Album-Detail: Kacheln der ersten Ebene, Fotos direkt im Album-Ordner, Hochgeladene als «Weitere Fotos» (1.0.147)",
          af["base"] == "2024" and [x["name"] for x in af["folders"]] == ["Arbeit", "Ferien Tessin"] and af["ids"] == ["fo1"]
          and af["outside"]["count"] == 1 and af["total"] == 6, af)
    af2 = call("GET", f"/api/album-folders?id={fd_alb}&rel=" + urllib.parse.quote("Ferien Tessin"))
    af3 = call("GET", f"/api/album-folders?id={fd_alb}&other=1")
    check("Album-Detail: Absteigen in einen Ordner und in «Weitere Fotos» (1.0.147)",
          [x["name"] for x in af2["folders"]] == ["Tag 2"] and set(af2["ids"]) == {"fo2", "fo3"} and af2["outside"] is None
          and af3["ids"] == ["fo9"] and af3["other"], (af2, af3))
    alb_any = call("POST", "/api/albums", {"albumName": "Gemischt Ordner"}, base=M)["id"]
    call("PUT", f"/api/albums/{alb_any}/assets", {"ids": ["fo4", "fo6", "fo7"]}, base=M)
    afx = call("GET", f"/api/album-folders?id={alb_any}")
    check("Album-Detail: jedes Album, Album-Ordner = gemeinsamer Anfang der Pfade (1.0.147)",
          afx["base"] == "photos" and [x["name"] for x in afx["folders"]] == ["2023", "2024", "2024-alt"] and afx["outside"] is None, afx)
    # Ordner umbenannt: kein Foto mehr darunter -> Stopp mit Hinweis, Album bleibt
    f23 = call("POST", "/api/defs", {"name": "Ordner 2023", "type": "folder", "rule": {"op": "and", "items": [{"folder": {"path": f"{FO}/2023"}}], "without": []}})["id"]
    d23 = wait_sync(f23)
    call("POST", "/api/debug/asset", {"asset": "fo7", "originalPath": f"{FO}/2023 neu/IMG_7.jpg"}, base=M)
    d23b = sync_now(f23)
    check("Ordner: umbenannter Ordner stoppt mit Hinweis, Album bleibt (1.0.147)",
          d23["lastCount"] == 1 and d23b["lastError"].startswith(f"Ordner nicht gefunden: {FO}/2023. Umbenannt? Neuen Ordner wählen.")
          and next(a for a in mock()["albums"] if a["id"] == d23["albumId"])["assets"] == ["fo7"], d23b.get("lastError"))
    _en_txt = open(os.path.join(HERE, "..", "app", "texts.en.js"), encoding="utf-8").read()
    check("Ordner: Schalter folders in data-features, Box und Panels in der Seite (1.0.147)",
          "&quot;folders&quot;: true" in web("GET", "/", cookie=COOKIE)[1]
          and all(x in html_src for x in ('id="box_folders"', "function fdOpen(", "function fdTree(", "function afOpen(", "SATYPES={",
                                       "title='Ordner: '+", "fdShare(this.dataset.a))\">${TK('Teilen (Knopf)','Teilen')}</button>",
                                       "const nAlb=DEFS.length===1?'1 Smart-Album':`${DEFS.length} Smart-Alben`;"))
          and '"Teilen (Knopf)": "Share"' in _en_txt and '"Teilen": "Sharing"' in _en_txt and '"{0} · Abgleich alle {1} min":' in _en_txt
          and all(f'"{k}":' in _en_txt for k in ("Ordnerstruktur", "Ordner", "Kacheln mit Ordnern", "Flach", "inkl. Unterordner",
                                              "Datum im Namen ausblenden", "+ Smart-Album aus diesem Ordner", "Ordner wählen")))
    for i in (fd, f23):
        call("DELETE", f"/api/defs/{i}")
    # --- Abmelden und Sperre nach Fehlversuchen ----------------------------------------
    st, _, hd = web("POST", "/logout", cookie=COOKIE, headers={"Host": "smartalbum.example.test"})
    fam_out = next((c for c in hd.get_all("Set-Cookie") or [] if c.startswith("family_session=")), "")
    check("Familien-Login B: Abmelden löscht auch family_session", fam_out.startswith("family_session=;")
          and "Max-Age=0" in fam_out and "Domain=.example.test" in fam_out, fam_out)
    check("Abmelden: Cookie gelöscht, Sitzung ungültig", st == 303 and hd["Location"] == "/login"
          and "Max-Age=0" in hd["Set-Cookie"] and web("GET", "/api/defs", cookie=COOKIE)[0] == 401)
    tries = [web("POST", "/login", {"user": "roger" if i % 2 else "niemand", "pw": "falsch-falsch", "code": "123456"})
             for i in range(5)]
    sts = [t[0] for t in tries]  # ein Fehlversuch weiter oben im Test zählt mit
    first = sts.index(429) if 429 in sts else -1
    check("Sperre: Fehlversuche 401, der 5. sperrt sofort mit 429", 3 <= first <= 4 and set(sts[:first]) == {401}, sts)
    st, body, hd = tries[first]
    ra = int(hd.get("Retry-After") or 0)
    check("Sperre (Entscheid 33): Retry-After 5 Min, Meldung in der Karte, Knopf gesperrt mit Countdown",
          290 <= ra <= 300 and "Zu viele Anmeldeversuche. Bitte in 5 Minuten wieder versuchen." in body
          and f'disabled data-wait="{ra}"' in body and "<script>" in body, (ra, body[-400:]))
    import base64 as _b64, hashlib as _hl
    js = body.split("<script>", 1)[1].split("</script>", 1)[0]
    check("Sperre: Countdown-Skript per CSP-Hash erlaubt",
          "'sha256-" + _b64.b64encode(_hl.sha256(js.encode()).digest()).decode() + "'" in hd["Content-Security-Policy"])
    st, body, hd = web("POST", "/login", {"user": "roger", "pw": "geheim-geheim", "code": auth.totp(secret, step() + 1)})
    check("Sperre: nach 5 Fehlversuchen auch richtige Angaben abgelehnt", st == 429 and "Zu viele" in body, st)
    check("Absender: X-Real-IP nur vom vertrauenswürdigen Proxy",
          auth.client_ip("198.51.100.30", {"X-Real-IP": "203.0.113.9"}, {"198.51.100.30"}) == "203.0.113.9"
          and auth.client_ip("198.51.100.77", {"X-Real-IP": "203.0.113.9"}, {"198.51.100.30"}) == "198.51.100.77"
          and auth.client_ip("198.51.100.30", {}, {"198.51.100.30"}) == "198.51.100.30")
    st, body, hd = web("GET", "/login")
    check("Sperre: auch die Login-Seite zeigt Meldung und Countdown", st == 429 and "data-wait=" in body
          and hd.get("Retry-After"), st)
    # Anmeldesperre der Familie: gemeinsame Datei, IP nur als HMAC-Schlüssel (docs/family-lockout.md in Mosaik)
    import family as _fam
    lf = os.path.join(data, "family-state", "login-fails.json")
    lf_data = json.load(open(lf, encoding="utf-8")) if os.path.isfile(lf) else {}
    lo = _fam.FamilyLockout("familie.test.0123.4567.89", os.path.join(data, "family-state"), log=lambda *_: None)
    check("Familien-Sperre: Fehlversuche in /family-state/login-fails.json, IP nur gehasht",
          lf_data.get("version") == 1 and len(lf_data.get("fails", {}).get(lo.key("127.0.0.1"), [])) == 5
          and "127.0.0.1" not in open(lf, encoding="utf-8").read() and lo.retry_after("127.0.0.1") > 0, lf_data)
    lo.succeeded("127.0.0.1")
    check("Familien-Sperre: Erfolg in einem anderen Dienst gibt auch Smart frei", web("GET", "/login")[0] == 200)
    ref = _fam.FamilyLockout("beispiel-geheimnis-0123456789", "", log=lambda *_: None)
    check("Familien-Sperre: Prüfwerte der Spezifikation",
          ref.key("::ffff:203.0.113.7") == "3442b8661e6f57ea41f25940f3780940370399a193d8cad5eab70d866c242ca4"
          and ref.key("2001:db8::1") == "9fdc122ff4bd801d84b4d5c94144d97c7d2b75bf31a1ce8fee0a9076f2b5f4d2")
    check("Absender: vom Proxy ohne X-Real-IP gilt der letzte Eintrag von X-Forwarded-For",
          auth.client_ip("198.51.100.30", {"X-Forwarded-For": "9.9.9.9, 8.8.8.8"}, {"198.51.100.30"}) == "8.8.8.8"
          and auth.client_ip("::ffff:198.51.100.30", {"X-Real-IP": "81.62.10.20"}, {"198.51.100.30"}) == "81.62.10.20"
          and auth.client_ip("172.18.0.1", {"X-Forwarded-For": "2.2.2.2"}, {"198.51.100.30"}) == "172.18.0.1")
finally:
    for p in procs: p.terminate()
    for p in procs: p.wait()
    shutil.rmtree(data, ignore_errors=True)
sys.exit(0 if ok else 1)
