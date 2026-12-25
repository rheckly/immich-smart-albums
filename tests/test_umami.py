"""Einheitliches Umami aller Marken (1.0.174): Baustein hp-umami.js, feste Pfade, nur fünf Ereignisse, Tag smart-album.

Statisch: Baustein byte-gleich, kein umami.track( und kein data-umami-event ausserhalb des Bausteins, nur erlaubte Ereignisnamen.
End-to-End (Playwright, Edge): Verwaltung, Übersicht, Hinweisseite und Galerie im Browser; die Sendungen an Umami werden
abgefangen und geprüft.  Aufruf: python tests/test_umami.py  (Python mit Playwright)
"""
import base64, hashlib, json, os, re, shutil, subprocess, sys, tempfile, time, unittest, urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
APP = os.path.join(ROOT, "app")
HP_UMAMI_SHA256 = "f5a45533afb79163d225576b1e45534c2ec5c2e24e6adb56b0151f3064b01f3c"  # hp-umami 1.5.0: Pfade /link/personal-site und /link/album-overview
EVENTS = {"Erstellt", "Geteilt", "Gespeichert", "Like", "Hinweis"}
UMAMI = "https://umami.example.test"


def app_files():
    for folder, _, names in os.walk(APP):
        if "__pycache__" in folder or "vendor" in folder:
            continue
        for name in names:
            if name.endswith((".html", ".js", ".py")) and name != "hp-umami.js":
                yield os.path.join(folder, name)


class Static(unittest.TestCase):
    def test_hp_umami_is_the_unchanged_copy(self):
        with open(os.path.join(APP, "hp-umami.js"), "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), HP_UMAMI_SHA256)

    def test_nothing_talks_to_umami_past_the_module(self):
        for path in app_files():
            with open(path, encoding="utf-8") as f:
                text = f.read()
            self.assertNotIn("umami.track(", text, path)
            self.assertNotIn("data-umami-event", text, path)
            self.assertNotIn("/script.js", text, path)  # Überall hp.js
            self.assertNotIn("saUmami", text, path)

    def test_only_the_five_events(self):
        names = set()
        for path in app_files():
            with open(path, encoding="utf-8") as f:
                names |= set(re.findall(r"""(?:hp\.track|umTrack)\(\s*["']([^"']+)["']""", f.read()))
        self.assertTrue(names)
        self.assertLessEqual(names, EVENTS)

    @unittest.skipUnless(shutil.which("node"), "node fehlt")
    def test_module_tests_pass(self):
        run = subprocess.run(["node", "--test", "tests/test_hp_umami.mjs"], cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


# Kleiner Ersatz für hp.js (wie in Mosaik): Seitenaufruf beim Laden und bei pushState, data-before-send, data-tag,
# data-domains, data-exclude-search, data-exclude-hash, umami.track(…).
FAKE_TRACKER = r"""(() => {
  const s = document.currentScript, a = n => s.getAttribute("data-" + n);
  const id = a("website-id"), tag = a("tag"), before = a("before-send"), exSearch = a("exclude-search") === "true", exHash = a("exclude-hash") === "true";
  const domains = (a("domains") || "").split(",").map(x => x.trim()).filter(Boolean);
  const endpoint = new URL(s.src).origin + "/api/send";
  const url = () => { const u = new URL(location.href); if (exSearch) u.search = ""; if (exHash) u.hash = ""; return u.toString(); };
  let ref = document.referrer, cur = url();
  const base = () => ({ website: id, hostname: location.hostname, screen: "1x1", language: "de", title: document.title, url: cur, referrer: ref, tag });
  const send = (payload, type = "event") => {
    if (domains.length && !domains.includes(location.hostname)) return;
    const cb = before && window[before];
    if (typeof cb === "function") payload = cb(type, payload);
    if (!payload) return;
    fetch(endpoint, { method: "POST", headers: { "Content-Type": "text/plain" }, body: JSON.stringify({ type, payload }) });
  };
  const track = (obj, data) => {
    if (typeof obj === "string") return send({ ...base(), name: obj, data });
    if (typeof obj === "object") return send({ ...obj });
    if (typeof obj === "function") return send(obj(base()));
    return send(base());
  };
  const push = history.pushState;
  history.pushState = function (st, t, u) { push.apply(this, arguments); if (!u) return; ref = cur; cur = url(); if (cur !== ref) setTimeout(track, 0); };
  window.umami = { track };
  if (document.readyState === "complete") track(); else document.addEventListener("readystatechange", () => { if (document.readyState === "complete") track(); });
})();"""


def free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def browser():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return None, None
    pw = sync_playwright().start()
    for kw in ({"channel": "msedge"}, {}):
        try:
            return pw, pw.chromium.launch(**kw)
        except Exception:
            pass
    pw.stop()
    return None, None


def req(base, m, path, body=None, cookie="", form=None):
    data = json.dumps(body).encode() if body is not None else (urllib.parse.urlencode(form).encode() if form else None)
    h = {"x-api-key": "testkey"}
    if body is not None:
        h["Content-Type"] = "application/json"
    if cookie:
        h["Cookie"] = f"sa_session={cookie}"

    class NoRedir(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a): return None
    try:
        with urllib.request.build_opener(NoRedir).open(urllib.request.Request(base + path, data=data, method=m, headers=h), timeout=30) as r:
            return r.status, r.read(), r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


class EndToEnd(unittest.TestCase):
    """Verwaltung öffnen → Bereich → Smart-Album erstellen → Link teilen (Link, QR) → Übersicht → Like
    → ungültiger Code (Hinweis) → Galerie → Foto → zurück. Gesendet wird nichts, die Sendungen werden abgefangen."""

    @classmethod
    def setUpClass(cls):
        cls.pw, cls.browser = browser()
        if not cls.browser:
            raise unittest.SkipTest("Playwright mit Edge oder Chromium fehlt")
        mock, port, lport, gport = free_port(), free_port(), free_port(), free_port()
        cls.mock, cls.base, cls.link_base, cls.gal_base = (f"http://127.0.0.1:{p}" for p in (mock, port, lport, gport))
        cls.data = tempfile.mkdtemp()
        os.makedirs(os.path.join(cls.data, "family-state"))
        with open(os.path.join(cls.data, "link_codes.json"), "w", encoding="utf-8") as f:
            json.dump({"tok1aaaa": {"albums": [["Geheimes Album", "tok1aaaa-x"]], "slugs": {"x": "tok1aaaa-x"}}}, f)
        env = dict(os.environ, IMMICH_URL=cls.mock, IMMICH_API_KEY="testkey", DATA_DIR=cls.data, PORT=str(port), SYNC_INTERVAL_MIN="999",
                   LINK_PORT=str(lport), LINK_URL=cls.link_base, AUTH_SETUP_CODE="test-setup", GALLERY_PORT=str(gport),
                   GALLERY_URL=cls.gal_base, SHARE_URL=cls.link_base, PREVIEW_PIP="0", FAMILY_FILE=os.path.join(cls.data, "family.json"),
                   FAMILY_ID="smart", FAMILY_STATE_DIR=os.path.join(cls.data, "family-state"), FAMILY_SSO="off", KIOSK_WATCH_SEC="0",
                   UMAMI_URL=UMAMI, UMAMI_WEBSITE_ID="app-id", UMAMI_LINKS_ID="links-id", UMAMI_PUBLIC_ID="gal-id", UMAMI_DOMAINS="127.0.0.1")
        for k in [k for k in env if k.startswith(("SMTP_", "FAMILY_SECRET", "SMART_HUB_"))]:
            env.pop(k)
        cls.procs = [subprocess.Popen([sys.executable, "-I", os.path.join(HERE, "mock_immich.py"), str(mock)]),
                     subprocess.Popen([sys.executable, "-I", "-u", os.path.join(APP, "app.py")], env=env,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)]
        for _ in range(160):
            try:
                urllib.request.urlopen(cls.base + "/healthz", timeout=2).close()
                urllib.request.urlopen(cls.mock + "/api/debug", timeout=2).close()
                break
            except urllib.error.HTTPError:  # antwortet, also bereit (der Ersatz für Immich kennt /api/debug nicht)
                break
            except Exception:
                time.sleep(0.25)
        # Anmeldung einrichten (wie test_app.py)
        sys.path.insert(0, APP)
        import auth
        secret = re.search(r'name="secret" value="([A-Z2-7]{32})"', req(cls.base, "GET", "/setup")[1].decode()).group(1)
        step = int(time.time() // 30)
        req(cls.base, "POST", "/setup", form={"setup": "test-setup", "user": "roger", "pw": "geheim-geheim", "pw2": "geheim-geheim",
                                               "secret": secret, "code": auth.totp(secret, step)})
        st, _, hd = req(cls.base, "POST", "/login", form={"user": "roger", "pw": "geheim-geheim", "code": auth.totp(secret, step + 1)})
        cls.cookie = (hd["Set-Cookie"] or "").split(";")[0].partition("=")[2]
        assert st == 303 and cls.cookie, st
        # Album mit Link für die Übersicht, Album mit Fotos für die Galerie
        api = lambda m, p, b=None, base=None: json.loads(req(base or cls.base, m, p, b, cls.cookie)[1] or b"null")  # noqa: E731
        cls.api = api
        alb = api("POST", "/api/albums", {"albumName": "Geheimes Album"}, cls.mock)["id"]
        api("PUT", f"/api/albums/{alb}/assets", {"ids": [f"a{i}" for i in range(1, 6)]}, cls.mock)
        api("POST", "/api/shared-links", {"type": "ALBUM", "albumId": alb, "slug": "tok1aaaa-x"}, cls.mock)
        cls.album = alb
        pub = api("POST", "/api/albums", {"albumName": "Public"}, cls.mock)["id"]
        api("PUT", f"/api/albums/{pub}/assets", {"ids": [f"a{i}" for i in range(1, 21)]}, cls.mock)
        before = api("GET", "/api/gallery")["status"]["lastRun"]
        api("POST", "/api/gallery", {"title": "Galerie", "albums": [pub]})
        for _ in range(200):
            g = api("GET", "/api/gallery")["status"]
            if not g["running"] and g["lastRun"] != before:
                break
            time.sleep(0.1)
        api("GET", "/api/share")  # Link-Zwischenspeicher neu laden

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        for p in cls.procs:
            p.terminate()
            p.wait(10)
        shutil.rmtree(cls.data, ignore_errors=True)

    def setUp(self):
        self.sent = []
        self.context = self.browser.new_context()
        self.context.add_cookies([{"name": "sa_session", "value": self.cookie, "url": self.base}])
        self.context.route(UMAMI + "/**", self.umami)

    def tearDown(self):
        self.context.close()

    def umami(self, route):
        cors = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "*", "Access-Control-Allow-Methods": "POST"}
        url = route.request.url
        if url.endswith("/hp.js"):
            route.fulfill(status=200, content_type="text/javascript", body=FAKE_TRACKER)
        elif url.endswith("/api/send") and route.request.method == "POST":
            self.sent.append(json.loads(route.request.post_data))
            route.fulfill(status=200, content_type="application/json", body="{}", headers=cors)
        else:
            route.fulfill(status=204, headers=cors)

    def pump(self, seconds):
        pages = [p for p in self.context.pages if not p.is_closed()]
        if pages:
            pages[-1].wait_for_timeout(seconds * 1000)
        else:
            time.sleep(seconds)

    def until(self, check, what, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            hit = [s["payload"] for s in self.sent if check(s["payload"])]
            if hit:
                return hit
            self.pump(0.1)
        self.fail(f"Nicht gesendet: {what}; gesendet: {json.dumps(self.sent, ensure_ascii=False)}")

    def view(self, path, origin=None, after=0):
        """Seitenaufruf mit festem Pfad; after: erst ab der n-ten Sendung (wenn derselbe Pfad schon früher kam)"""
        return self.until(lambda p: "name" not in p and p["url"] == (origin or self.base) + path
                          and any(s["payload"] is p for s in self.sent[after:]), f"Aufruf {path}")

    def event(self, name, data=None):
        return self.until(lambda p: p.get("name") == name and p.get("data") == data, f"{name} {data}")

    def test_flow(self):
        # Verwaltung: Start, dann Bereich Smart-Alben
        page = self.context.new_page()
        page.goto(self.base + "/")
        self.view("/app/start")
        page.wait_for_function("typeof view === 'function' && document.getElementById('tAlb')")
        page.wait_for_load_state("load")
        page.click("#tAlb")
        self.view("/app/alben")
        # Smart-Album erstellen
        page.wait_for_function("typeof openEdit === 'function' && typeof state !== 'undefined'")
        page.evaluate("openEdit(); document.getElementById('fName').value = 'Geheimer Name';"
                      " state.rule.items.push({person: 'p-anna'}); save()")
        self.event("Erstellt", {"quelle": "app"})
        # Link teilen: allgemeiner Link auf das Album
        page.evaluate("NL.id = %s; NL.m = 'a'; NL.fix = null; nlSave().catch(() => {})" % json.dumps(self.album))
        self.event("Geteilt", {"quelle": "app", "art": "link"})
        # QR-Code herunterladen: der Knopf im Link-Panel ruft umTrack (statisch in index.html geprüft)
        self.assertIn("""onclick="umTrack('Geteilt',{quelle:'app',art:'qr'})\"""", open(os.path.join(APP, "index.html"), encoding="utf-8").read())
        page.evaluate("umTrack('Geteilt', {quelle: 'app', art: 'qr'})")
        self.event("Geteilt", {"quelle": "app", "art": "qr"})
        # Bereich schliessen: zurück auf /app/
        n = len(self.sent)
        page.evaluate("view(null, 1)")
        self.view("/app/", after=n)  # kein Bereich offen

        # Übersicht: eigener Pfad, Like
        ov = self.context.new_page()
        ov.goto(self.link_base + "/s/tok1aaaa")
        self.view("/link/smart-album/album-overview", self.link_base)
        ov.wait_for_selector("#lk")
        ov.click("#lk")
        self.event("Like")

        # Unbekannter Code: Hinweisseite
        gone = self.context.new_page()
        gone.goto(self.link_base + "/s/zzzz9999")
        self.view("/link/smart-album/hinweis", self.link_base)
        self.event("Hinweis", {"grund": "ungueltig"})

        # Galerie: Übersicht, Foto öffnen, schliessen
        gal = self.context.new_page()
        gal.goto(self.gal_base + "/")
        self.view("/galerie/smart-album/", self.gal_base)
        gal.wait_for_selector("button.ph")
        n = len(self.sent)
        gal.click("button.ph")
        self.view("/galerie/smart-album/foto", self.gal_base)
        gal.keyboard.press("Escape")
        self.view("/galerie/smart-album/", self.gal_base, after=n + 1)
        foto = self.context.new_page()
        foto.goto(self.gal_base + "/p/a3")
        self.until(lambda p: "name" not in p and p["url"] == self.gal_base + "/galerie/smart-album/foto" and p["referrer"] == "", "Direktaufruf Foto")
        self.pump(1)

        # Jede Sendung: richtige Website, Tag smart-album, fester Pfad, leerer Titel, nichts Geheimes
        payloads = [s["payload"] for s in self.sent]
        for p in payloads:
            dump = json.dumps(p, ensure_ascii=False)
            self.assertEqual(p["tag"], "smart-album", dump)
            self.assertEqual(p["title"], "", dump)
            for secret in ("Geheim", "tok1aaaa", "zzzz9999", self.album, "/api/", "#", "/s/", "/p/"):
                self.assertNotIn(secret, dump)
            if "name" in p:
                self.assertIn(p["name"], EVENTS, dump)
            if p["url"].startswith(self.link_base):
                self.assertEqual(p["website"], "links-id", dump)
                self.assertIn(p["url"][len(self.link_base):], ("/link/smart-album/album-overview", "/link/smart-album/hinweis"), dump)
                self.assertEqual(p["referrer"], "", dump)
            elif p["url"].startswith(self.gal_base):
                self.assertEqual(p["website"], "gal-id", dump)
                self.assertIn(p["url"][len(self.gal_base):], ("/galerie/smart-album/", "/galerie/smart-album/foto"), dump)
                self.assertEqual(p["referrer"], "", dump)
            else:
                self.assertTrue(p["url"].startswith(self.base), dump)
                self.assertEqual(p["website"], "app-id", dump)
                self.assertRegex(p["url"][len(self.base):], r"^/app/[a-z0-9-]*$", dump)
        views = [p["url"] for p in payloads if "name" not in p]
        self.assertFalse([a for a, b in zip(views, views[1:]) if a == b], views)

    def test_overview_logo(self):
        """Das Immich-Logo der Übersicht steckt in der Seite: im Kopf und im Tab, auch wenn Immich die Datei nicht (mehr) hat."""
        errors, p = [], self.context.new_page()
        p.on("console", lambda m: errors.append(m.text) if "Content Security Policy" in m.text else None)
        p.goto(self.link_base + "/s/tok1aaaa")
        p.wait_for_load_state("load")
        got = p.evaluate("""async()=>{const i=document.querySelector('header img'),l=document.querySelector('link[rel=icon]');
            const t=new Image();t.src=l.href;await t.decode();return [i.src.slice(0,19),i.naturalWidth>0,i.offsetWidth,l.href===i.src,t.naturalWidth>0]}""")
        self.assertEqual(got, ["data:image/svg+xml;", True, 34, True, True])
        self.assertEqual(errors, [])

    def homepage(self):
        """Erfundener Kontakt mit Homepage: (Kontakt-ID, Adresse mit Schlüssel)."""
        api = type(self).api
        cid = api("POST", "/api/contacts", {"first": "Geheima", "last": "Muster", "email": "geheima@example.com"})["id"]
        return cid, api("GET", f"/api/contact-smart/{cid}/page")["url"]

    def test_homepage(self):
        cid, url = self.homepage()
        lid, key = re.search(r"/p/([^/]+)/#(.+)$", url).groups()
        errors = []

        def watch(p):
            p.on("console", lambda m: errors.append(m.text) if "Content Security Policy" in m.text else None)
            p.on("pageerror", lambda e: errors.append(str(e)))
        # Falscher Schlüssel und Seite ohne Schlüssel: nichts zählt als Homepage
        for bad in (url.split("#")[0], url.split("#")[0] + "#" + "x" * len(key)):
            p = self.context.new_page()
            watch(p)
            p.goto(bad)
            p.wait_for_load_state("networkidle")
            self.pump(0.5)
            p.close()
        self.assertEqual([s for s in self.sent if "personal-site" in json.dumps(s)], [])
        self.sent.clear()
        p = self.context.new_page()
        watch(p)
        p.goto(url)
        self.view("/link/smart-album/personal-site", self.link_base)
        p.evaluate("location.hash = '#data'")
        self.pump(1)
        self.assertEqual(len(self.sent), 1, self.sent)
        got = self.sent[0]["payload"]
        self.assertEqual((got["website"], got["tag"], got["title"], got["referrer"]), ("links-id", "smart-album", "", ""))
        for secret in (cid, lid, key, "Geheima", "Muster", "example.com", "#", "/p/"):
            self.assertNotIn(secret, json.dumps(got, ensure_ascii=False))
        # Neu laden ist ein neues Öffnen
        p.goto("about:blank")
        p.goto(url)
        self.pump(1.5)
        self.assertEqual(len(self.sent), 2, self.sent)
        self.assertEqual(errors, [])

    def test_homepage_without_umami(self):
        """Umami nicht erreichbar: die Homepage erscheint trotzdem."""
        self.context.unroute(UMAMI + "/**")
        self.context.route(UMAMI + "/**", lambda r: r.abort())
        _, url = self.homepage()
        p = self.context.new_page()
        p.goto(url)
        # nicht wait_for_function: Das braucht eval, und die CSP der Seite verbietet es
        ready = "!!(window.HpPersonalPage && HpPersonalPage.ui.view && document.getElementById('pg').innerText.length > 20)"
        for _ in range(40):
            if p.evaluate(ready):
                break
            self.pump(0.25)
        self.assertTrue(p.evaluate(ready))
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
