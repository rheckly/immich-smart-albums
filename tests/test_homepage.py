"""Persönliche Homepage /p/ (homepage.py und die Anbindung in app.py) ohne Immich, ohne Mailserver, mit Marken-Attrappe."""
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))
TMP = tempfile.TemporaryDirectory()
os.environ.update(DATA_DIR=TMP.name, IMMICH_URL="http://127.0.0.1:9", IMMICH_API_KEY="x", SHARE_URL="https://links.example.com")
os.environ.pop("CONTACTS_DIR", None)

import app  # noqa: E402
import homepage  # noqa: E402
import mailer  # noqa: E402

app.log = lambda *a: None
KEY = "s" * 40


class Brand(BaseHTTPRequestHandler):
    grants, seen = [], []

    def do_GET(self):
        Brand.seen.append((self.path, self.headers.get("Authorization")))
        path, _, q = self.path.partition("?")
        out, ctype = None, "application/json"
        if path == "/api/internal/grants":
            out = json.dumps({"items": Brand.grants}).encode()
        elif path == "/api/internal/grants/g1/link" and q:
            out = json.dumps({"url": self.server.link}).encode()
        elif path == "/api/internal/thumb/g1":
            out, ctype = b"\xff\xd8bild", "image/jpeg"
        self.send_response(200 if out else 404)
        self.send_header("Content-Type", ctype)
        self.end_headers()
        self.wfile.write(out or b"{}")

    def log_message(self, *a):
        pass


def serve(handler):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class Homepage(unittest.TestCase):
    n = 0

    @classmethod
    def setUpClass(cls):
        cls.srv, cls.brand = serve(app.LinkHandler), serve(Brand)
        cls.brand_url = f"http://127.0.0.1:{cls.brand.server_port}"
        cls.brand.link = cls.brand_url + "/g/abc#geheim"

    @classmethod
    def tearDownClass(cls):
        for s in (cls.srv, cls.brand):
            s.shutdown()
            s.server_close()

    def setUp(self):
        self.rows, Brand.grants, Brand.seen = [], [], []
        reg = [{"id": "smart", "name": "Smart Albums", "url": "http://x"}, {"id": "booklet", "name": "Booklet", "url": self.brand_url}]
        for p in (mock.patch.object(app, "api", lambda *a, **k: []), mock.patch.object(app, "_immich_api", lambda *a, **k: []),
                  mock.patch.object(app, "album_links", lambda *a: self.rows), mock.patch.object(app, "object_links", lambda *a: []),
                  mock.patch.object(app, "SHARES_ON", True), mock.patch.object(app, "FAMILY_ON", True), mock.patch.object(app, "SMART_HUB_API_KEY", KEY),
                  mock.patch.object(app.family, "load_register", lambda *a: reg), mock.patch.object(app, "note_fail", self.fail_count),
                  mock.patch.object(app.CONTACT_WISHES, "view", lambda b: {"booklet": {"heft": {"label": "Heft", "days": None, "params": {}}}} if "booklet" in b else {})):
            p.start()
            self.addCleanup(p.stop)
        self.fails = 0
        app._hp_grants.clear()
        Homepage.n += 1
        self.cid = app.CONTACT_BOOK.add_contact({"first": f"Anna{self.n}", "last": "Muster", "email": f"anna{self.n}@example.com"})["id"]
        app.CONTACT_SMART.ensure_pages()

    def fail_count(self, ip):
        self.fails += 1

    @property
    def page(self):
        return app.CONTACT_SMART.get(self.cid)["page"]

    def call(self, method, path, body=None, cookie=None, **headers):
        con = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=15)
        h = {k.replace("_", "-"): v for k, v in headers.items()}
        if cookie:
            h["Cookie"] = "fp=" + cookie
        con.request(method, path, None if body is None else body if isinstance(body, bytes) else json.dumps(body), h)
        r = con.getresponse()
        text = r.read()
        con.close()
        return r.status, text, dict(r.getheaders())

    def api(self, sub="", body=None, cookie=True, method=None, **h):
        page = self.page
        c, t, hd = self.call(method or ("GET" if body is None else "POST"), f"/p/{page['id']}/api/{sub}", body, page["key"] if cookie is True else cookie, **h)
        return c, json.loads(t), hd

    def share(self, *albums, group=None, **fields):
        code = app.contact_share_code("group" if group else "contact", group or self.cid)["code"]
        for name, end in albums:
            self.rows.append({"slug": f"{code}-{name.lower()}", "albumId": name, "name": name, "count": 3, "start": "", "end": end,
                              "thumb": "th-" + name, "password": False, "from": "", **fields})
        return code

    def test_key_only_once(self):
        pid, key = self.page["id"], self.page["key"]
        c, html, h = self.call("GET", f"/p/{pid}/")
        self.assertEqual(c, 200)
        self.assertNotIn(key.encode(), html)
        self.assertNotIn(b"Anna", html)  # ohne Schlüssel steht nichts Persönliches darin
        self.assertIn(b'property="og:image" content="https://links.example.com/p/og.png', html)
        self.assertIn("no-store", h["Cache-Control"])
        self.assertEqual(self.api(cookie=None)[0], 410)
        self.assertEqual(self.fails, 0)
        c, v, _h = self.api("auth", {"key": "falsch"}, cookie=None)
        self.assertEqual((c, v["error_code"], self.fails), (410, "gone", 1))
        c, v, h = self.api("auth", {"key": key}, cookie=None)
        self.assertEqual((c, v["first"], v["info_seen"]), (200, f"Anna{self.n}", False))
        for part in (f"fp={key}", "HttpOnly", "Secure", f"Path=/p/{pid}/"):
            self.assertIn(part, h["Set-Cookie"])
        self.assertNotIn(key, json.dumps(v))
        self.assertEqual(self.api()[0], 200)
        self.assertEqual(self.api("info-seen", {})[1]["info_seen"], True)
        self.assertEqual(self.call("GET", "/p/0123456789abcdef/")[0], 404)
        self.assertEqual(self.fails, 2)
        self.assertEqual(self.api("auth", {"key": key}, cookie=None, Origin="https://boese.example")[0], 403)
        self.assertEqual(self.api("auth", b"x" * 5000, cookie=None)[0], 400)
        self.assertEqual(self.api("auth", b"[]", cookie=None)[0], 400)

    def test_albums(self):
        self.assertEqual(self.api()[1]["albums"], {"count": 0, "items": [], "groups": [], "more": mock.ANY})
        code = self.share(("Alt", "2020-01-01"), ("Neu", "2026-01-01"))
        self.share(("Spaeter", "2026-02-01"), **{"from": "2099-01-01"})
        self.share(("Geheim", "2019-01-01"), password=True)
        g = app.CONTACT_SMART.add_group({"name": "Chor", "members": [self.cid]})["id"]
        gcode = self.share(("Konzert", "2026-05-01"), ("Neu", "2026-01-01"), group=g)
        a = self.api()[1]["albums"]
        self.assertEqual([(x["name"], x.get("group"), "thumb" in x) for x in a["items"]],
                         [("Neu", None, True), ("Alt", None, True), ("Geheim", None, False), ("Konzert", "Chor", True)])
        self.assertEqual((a["count"], a["more"]), (4, app.ov_url(code)))
        # Gruppe mit Passwort: nur Name und Verweis. Eigene Übersicht mit Passwort: weder Titel noch Bild
        app.update_person(gcode, pw="geheim")
        a = self.api()[1]["albums"]
        self.assertEqual((a["count"], a["groups"]), (3, [{"name": "Chor", "url": app.ov_url(gcode)}]))
        app.update_person(code, pw="geheim")
        self.assertEqual(self.api()[1]["albums"], {"count": 0, "items": [], "locked": app.ov_url(code)})
        # Albumübersicht zu: Homepage bleibt, eigene Alben fehlen
        app.update_person(code, pw=None, ov={"until": "2020-01-01"})
        app.update_person(gcode, pw=None)
        a = self.api()[1]["albums"]
        self.assertEqual(([x["name"] for x in a["items"]], a.get("more")), (["Konzert", "Neu"], None))

    def test_invites(self):
        b = {"contact": self.cid, "kind": "booklet", "created": int(time.time()) - 60, "expires": None, "revoked": False, "active": True}
        Brand.grants = [{**b, "id": "g1", "bookletName": "Ferienbuch", "thumb": "/api/internal/thumb/g1"}, {**b, "id": "g9", "contact": "x" * 20, "bookletName": "Fremd"}]
        c, v, _h = self.api()
        text = json.dumps(v)
        self.assertIn("Ferienbuch", text)
        self.assertNotIn("Fremd", text)
        self.assertNotIn(self.brand_url, text)
        self.assertEqual(v["unreachable"], [])
        base, key = f"/p/{self.page['id']}/", self.page["key"]
        self.assertIn(base + "go/booklet/g1", text)
        c, _t, h = self.call("GET", base + "go/booklet/g1", cookie=key)
        self.assertEqual((c, h["Location"]), (302, self.brand.link))
        self.assertIn("no-store", h["Cache-Control"])
        self.assertTrue(all(a == "Bearer " + KEY for _p, a in Brand.seen))
        self.assertNotIn("Location", self.call("GET", base + "go/booklet/g1")[2])  # ohne Cookie
        for bad in ("go/booklet/g9", "go/reels/g1", "go/booklet/..%2Fx"):
            self.assertEqual(self.call("GET", base + bad, cookie=key)[0], 404, bad)
        with mock.patch.object(self.brand, "link", "https://boese.example/#x"):
            self.assertEqual(self.call("GET", base + "go/booklet/g1", cookie=key)[0], 503)  # keine brauchbare Adresse
        good = "https://links.example.org/falt/p/abc/?heft=1#geheim"
        with mock.patch.object(app, "SHARE_URL", "https://links.example.org"):  # gemeinsame Links-Adresse
            for url, want in ((good, 302), (good.replace("https", "http"), 503), ("https://links.example.org.boese.example/x", 503),
                              ("https://links.example.org@boese.example/x", 503), ("https://links.example.org:8443/x", 503),
                              ("https://links.example.org\\@boese.example/x", 503)):
                with mock.patch.object(self.brand, "link", url):
                    c, _t, h = self.call("GET", base + "go/booklet/g1", cookie=key)
                self.assertEqual((c, h.get("Location")), (want, url if want == 302 else None), url)
        with mock.patch.object(app, "SHARE_URL", ""), mock.patch.object(self.brand, "link", good):
            self.assertEqual(self.call("GET", base + "go/booklet/g1", cookie=key)[0], 503)
        c, t, h = self.call("GET", base + "thumb/booklet/g1", cookie=key)
        self.assertEqual((c, t, h["Content-Type"]), (200, b"\xff\xd8bild", "image/jpeg"))
        for path in ("//boese.example/x", "https://boese.example/x", "/\\boese.example"):
            app._hp_grants.clear()
            Brand.grants[0]["thumb"] = path
            self.assertEqual(self.call("GET", base + "thumb/booklet/g1", cookie=key)[0], 404, path)

    def test_unreachable_and_no_email(self):
        with mock.patch.object(app, "raw_grants", lambda *a: None):
            v = self.api()[1]
            self.assertEqual((v["unreachable"], v["requests"]), (["Booklet"], []))
            c, t, _h = self.call("GET", f"/p/{self.page['id']}/go/booklet/g1", cookie=self.page["key"])
            self.assertEqual((c, "Gerade nicht erreichbar" in t.decode() or "Not reachable right now" in t.decode()), (503, True))
            self.assertEqual(self.api("request", {"name": "Bitte", "brand": "booklet"})[1]["error_code"], "reqBrand")
        self.cid = app.CONTACT_SMART.add_incomplete({"first": "Ohne", "last": "Mail", "email": ""})[0]["id"]
        app.CONTACT_SMART.ensure_pages()
        v = self.api()[1]
        self.assertEqual((v["invites"], v["requests"], v["request"], v["unreachable"]), ([], [], None, []))
        self.assertFalse(app.hp_mail(self.cid))
        self.assertEqual(self.api("loeschen", {})[0], 200)
        self.assertIsNone(app.CONTACT_SMART.person(self.cid))

    DEV = [{"id": b, "kind": "dev", "brand": b} for b in ("booklet", "duplicates")]

    def test_request(self):
        self.assertEqual(self.api()[1]["requests"], [{"brand": "booklet", "name": "Booklet"}])
        c, v, _h = self.api("request", {"name": "Buch", "brand": "booklet"})  # «In Entwicklung»: technisch bereit, trotzdem gesperrt
        self.assertEqual((c, v["error_code"], app.CONTACT_BOOK.requests(contact=self.cid)), (409, "reqBrand", []))
        reg = [{"id": "smart", "name": "Smart Albums", "url": "http://x"}, {"id": "fold-image", "name": "Fold-Image", "url": self.brand_url}]
        for m in (mock.patch.object(app.family, "load_register", lambda *a: reg),
                  mock.patch.object(app.CONTACT_WISHES, "view", lambda b: {"fold-image": {"heft": {"label": "Heft", "days": None, "params": {}}}})):
            m.start()
            self.addCleanup(m.stop)
        self.assertEqual(self.api("request", {"name": " ", "brand": "fold-image"})[1]["error_code"], "reqName")
        self.assertEqual(self.api("request", {"name": "x", "brand": "fremd"})[1]["error_code"], "reqBrand")
        c, v, _h = self.api("request", {"name": "Buch zum Fest", "brand": "fold-image"})
        self.assertEqual((c, v["request"]), (200, {"brand": "fold-image", "name": "Buch zum Fest"}))
        self.assertEqual(v["side"], [{"id": "fold-image", "kind": "request", "brand": "fold-image", "open": {"name": "Buch zum Fest"}}, *self.DEV])
        r = app.CONTACT_BOOK.requests(contact=self.cid)
        self.assertEqual([(x["brand"], x["wish"], x["reason"], x["state"]["v"]) for x in r], [("fold-image", "heft", "Buch zum Fest", "open")])
        self.assertEqual(self.api("request", {"name": "Nochmals", "brand": "fold-image"})[1]["error_code"], "reqOpen")
        d = self.api("meine-daten")[1]
        self.assertEqual(d["person"]["email"], f"anna{self.n}@example.com")
        self.assertIn("request", [h["what"] for h in d["history"]])
        app.CONTACT_BOOK.decide(r[0]["id"], False)
        self.assertIsNone(self.api()[1]["request"])  # erledigt: «angefragt» verschwindet

    def test_states(self):
        base, go = f"/p/{self.page['id']}/", lambda **b: app.contact_access("contact", self.cid, dict(b, what="page"))
        code = self.share(("Fest", "2026-01-01"))
        go(do="off")
        self.assertEqual((self.call("GET", base)[0], self.api()[0], self.call("GET", "/s/" + code)[0]), (403, 410, 200))
        go(do="on")
        app.CONTACT_SMART.set_page(self.cid, until="2020-01-01")
        self.assertIn("abgelaufen", self.call("GET", base)[1].decode())
        app.CONTACT_SMART.set_page(self.cid, until=None)
        # Sperren schliesst Homepage und Albumübersicht, auch mit Passwort-Formular
        app.CONTACT_BOOK.disable(self.cid, True)
        for p in (base, "/s/" + code):
            c, t, _h = self.call("GET", p)
            self.assertEqual(c, 403, p)
            self.assertIn("gesperrt", t.decode())
        self.assertEqual(self.call("POST", "/s/" + code, b"pw=x")[0], 404)
        app.CONTACT_BOOK.disable(self.cid, False)
        self.assertEqual((self.call("GET", base)[0], self.call("GET", "/s/" + code)[0]), (200, 200))

    def test_delete(self):
        c, _v, h = self.api("loeschen", {})
        self.assertEqual(c, 200)
        self.assertIn("Max-Age=0", h["Set-Cookie"])
        self.assertIsNone(app.CONTACT_BOOK.contact(self.cid))
        self.assertEqual(self.call("GET", "/p/geloescht")[0], 200)
        for f in homepage.STATIC:
            self.assertEqual(self.call("GET", "/p/" + f)[0], 200, f)

    def test_mail(self):
        sent, ready = [], {"configured": True}
        code = self.share(("Fest", "2026-01-01"))
        self.assertNotIn(b"/homepage", self.call("GET", "/s/" + code)[1])  # kein Mailversand eingerichtet
        with mock.patch.object(mailer, "status", lambda *a: ready), mock.patch.object(mailer, "send", lambda *a: sent.append(a)):
            t = self.call("GET", "/s/" + code)[1].decode()
            self.assertIn(f'action="/s/{code}/homepage"', t)
            self.assertNotIn(self.page["key"], t)
            self.assertNotIn(self.page["id"], t)
            self.assertNotIn("@example.com", t)
            answers = [self.call("POST", f"/s/{code}/homepage", b"")[:2] for _ in range(3)]
            for _ in range(50):
                if sent and not any(x.name.startswith("Thread") and getattr(x, "_target", None) is app.hp_mail_quiet for x in threading.enumerate()):
                    break
                time.sleep(0.05)
            self.assertEqual(len({a for a in answers}), 1)
            self.assertNotIn(b"@example.com", answers[0][1])
            self.assertEqual(len(sent), 1)  # höchstens eine in 15 Minuten
            self.assertEqual(sent[0][0], f"anna{self.n}@example.com")
            self.assertIn(app.page_url(self.page), sent[0][2])
            self.assertEqual(self.call("POST", f"/s/{code}/homepage", b"", Sec_Fetch_Site="cross-site")[0], 403)
            self.assertTrue(app.hp_mail(self.cid, limit=False))  # Verwaltung ohne Grenze, aber gezählt
            self.assertEqual(len(self.page["mails"]), 2)
            app.update_person(code, pw="geheim")
            self.assertEqual(self.call("POST", f"/s/{code}/homepage", b"")[0] == 200 and len(sent) > 2, False)
            app.update_person(code, pw=None)
            g = app.CONTACT_SMART.add_group({"name": "Verein", "members": [self.cid]})["id"]
            self.assertNotIn(b"/homepage", self.call("GET", "/s/" + self.share(("Lager", ""), group=g))[1])
            t = self.call("GET", "/s/" + code)[1].decode()
            self.assertLess(0, t.index("Deine Gruppe:"))
            self.assertLess(t.index("Deine Gruppe:"), t.index('class="hpSend"'))  # Knopf unter den Gruppen
        now = 1_000_000
        self.assertTrue(homepage.mail_allowed([], now)[0])
        self.assertFalse(homepage.mail_allowed([now - 600], now)[0])
        self.assertFalse(homepage.mail_allowed([now - 3600 * i for i in range(1, 6)], now)[0])
        self.assertTrue(homepage.mail_allowed([now - 90000] * 5, now)[0])

    def test_key_nowhere(self):
        """Der Schlüssel steht weder im Protokoll noch im Adressbuch noch in der Verwaltung."""
        app.page_sync()
        key = self.page["key"]
        rec = app.CONTACT_BOOK.contact(self.cid)
        self.assertEqual((rec["page"]["id"], rec["page"]["origin"]), (self.page["id"], app.SHARE_URL))
        app.contact_access("contact", self.cid, {"what": "page", "do": "off"})
        self.assertEqual(app.CONTACT_BOOK.contact(self.cid)["page"]["id"], "")
        app.contact_access("contact", self.cid, {"what": "page", "do": "on"})
        self.assertEqual(app.CONTACT_BOOK.contact(self.cid)["page"]["id"], self.page["id"])
        self.assertNotIn(key, json.dumps(app.contact_smart_view()))
        for root, _d, files in os.walk(TMP.name):
            for f in files:
                if f != "contact_smart.json":
                    with open(os.path.join(root, f), "rb") as fh:
                        self.assertNotIn(key.encode(), fh.read(), f)

    def test_revoke(self):
        """«Link erneuern»: zu, bis alle Marken den alten Link gesperrt haben; freigeben geht erst nach 24 Stunden."""
        answer, sent = [503], []

        def fetch(url, key="", method="GET", body=None, timeout=0):
            sent.append((url, method, body))
            return answer[0], {}, 1, ""
        view = [{"brand": "booklet", "key": True, "on": True, "url": "http://b", "public": ""}, {"brand": "reels", "key": True, "on": False, "url": "http://r", "public": ""}]
        old = self.page
        with mock.patch.object(app, "contact_sync_view", lambda: view), mock.patch.object(app.hubmod, "fetch_json", fetch), \
                mock.patch.object(app.CONTACT_HUB, "key", lambda b: "k"):
            app.contact_access("contact", self.cid, {"what": "page", "do": "new"})
            for t in threading.enumerate():
                if "revoke_run" in t.name:
                    t.join(10)
            base = f"/p/{self.page['id']}/"
            self.assertNotEqual(old["id"], self.page["id"])
            self.assertEqual((self.call("GET", f"/p/{old['id']}/")[0], self.call("GET", base)[0], self.api()[0]), (404, 503, 410))
            self.assertEqual(sent[0], (f"http://b/api/internal/contact-page/{self.cid}/revoke", "POST", {"before": mock.ANY}))
            self.assertEqual(app.page_admin(self.cid, self.page)["revoke"], {"open": ["Booklet"], "released": False, "can": False})
            with self.assertRaises(ValueError):
                app.contact_access("contact", self.cid, {"what": "page", "do": "release"})
            r = self.page["revoke"]
            app.CONTACT_SMART.set_page(self.cid, revoke=dict(r, before=r["before"] - 90000))
            app.contact_access("contact", self.cid, {"what": "page", "do": "release"})
            self.assertEqual(self.call("GET", base)[0], 200)
            answer[0] = 200
            app.revoke_run()
            self.assertNotIn("revoke", self.page)

    def test_admin_routes(self):
        """Die Verwaltung ruft nur Adressen auf, die der Server kennt (GET page, POST pagemail)."""
        with open(os.path.join(HERE, "..", "app", "index.html"), encoding="utf-8") as f:
            html = f.read()
        with open(app.__file__, encoding="utf-8") as f:
            src = f.read()
        for part in set(re.findall(r"/api/(contact-[a-z]+)", html)):
            self.assertIn(f'["api", "{part}"]', src)
        out = []
        h = mock.Mock(contact_body=lambda m: (True, {}), send=lambda c, b=None, *a: out.append((c, b)))
        app.Handler.contact_smart_api(h, "GET", [self.cid, "page"])
        self.assertEqual(out.pop(), (200, {"url": app.page_url(self.page)}))
        app.Handler.contact_smart_api(h, "POST", [self.cid, "pagemail"])
        self.assertEqual(out.pop()[0], 400)  # kein Mailversand eingerichtet

    def test_pagemail_says_what_is_missing(self):
        """Die Verwaltung nennt genau, was fehlt; Einstellungen nur beim Namen, nie mit Wert. Nichts wird verschickt oder gezählt."""
        out, sent = [], []
        h = mock.Mock(contact_body=lambda m: (True, {}), send=lambda c, b=None, *a: out.append((c, b)))

        def ask():
            app.Handler.contact_smart_api(h, "POST", [self.cid, "pagemail"])
            return out.pop()
        smtp = {k: "" for k in ("SMTP_HOST", "SMTP_FROM", "SMTP_USER", "SMTP_SECURITY", "MAIL_REPLY_TO")}
        smtp.update(SMTP_PORT="geheimport", SMTP_PASSWORD="geheimwort")
        with mock.patch.object(mailer, "send", lambda *a: sent.append(a)), mock.patch.dict(os.environ, smtp):
            code, b = ask()
            self.assertEqual((code, b["error"]), (400, "Der Mailversand ist nicht eingerichtet. Fehlt oder stimmt nicht: "
                                                       "SMTP_HOST, SMTP_FROM, SMTP_PORT, SMTP_USER"))
            with mock.patch.object(mailer, "status", lambda *a: {"configured": True, "problems": []}):
                rec = app.CONTACT_BOOK.contact(self.cid)
                with mock.patch.object(app.CONTACT_BOOK, "contact", lambda cid: dict(rec, email="")):
                    self.assertEqual(ask(), (400, {"error": "Beim Kontakt fehlt die E-Mail-Adresse."}))
                app.contact_access("contact", self.cid, {"what": "page", "do": "off"})
                code, b = ask()
                self.assertEqual(code, 400)
                self.assertIn("nicht offen", b["error"])
                self.assertEqual((sent, self.page.get("mails") or []), ([], []))
                app.contact_access("contact", self.cid, {"what": "page", "do": "on"})
                self.assertEqual(ask(), (200, {"ok": True}))
                self.assertEqual(len(sent), 1)

    def test_owner_name(self):
        """OWNER_NAME: mit Namen die Fassung .owner, leer die neutrale; nie ein fester Name in den Texten."""
        def page(name):
            with mock.patch.dict(os.environ, {"OWNER_NAME": name}):
                body, csp = homepage.render("a" * 16, "de", "1.0.0")
            scripts = re.findall(r"<script>(.*?)</script>", body, re.S)
            texts = json.loads(next(s for s in scripts if s.startswith("window.TEXTS="))[len("window.TEXTS="):-1])
            person = json.loads(next(s for s in scripts if s.startswith("window.PERSON="))[len("window.PERSON="):-1])
            return body, texts, person
        _, texts, person = page("")
        self.assertNotIn("owner", person)
        self.assertEqual(texts["de"]["first.2"], homepage.TEXTS["de"]["first.2"])
        self.assertNotIn(".owner", json.dumps(texts))
        body, texts, person = page("  Kim </script><b>  Muster ")
        self.assertEqual(person["owner"], "Kim </script><b> Muster")
        self.assertNotIn("Kim </script>", body)
        self.assertTrue(texts["de"]["first.2"].startswith("Kim </script><b> Muster sieht"))
        self.assertTrue(texts["en"]["first.2"].startswith("Kim </script><b> Muster can see"))
        self.assertEqual(len(page("x" * 200)[2]["owner"]), homepage.OWNER_MAX)
        with open(os.path.join(HERE, "..", "app", "homepage-make.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertNotIn("Roger", js + json.dumps(homepage.TEXTS))
        keys = re.findall(r'"([\w.]+)\.owner":', js)
        self.assertEqual(sorted(keys), sorted(["pp.mkFoldS", "rq.wish", "rq.info", "rq.sentS"] * 2))
        for k in set(keys):
            self.assertEqual(js.count(f'"{k}":'), 2, k)

    def test_events_url(self):
        self.assertIsNone(self.api()[1]["events"])
        for bad in ("javascript:alert(1)", "events.example.com", "https://x/" + "a" * 400):
            with self.assertRaises(ValueError):
                app.set_events_url(bad)
        app.set_events_url("https://events.example.com")
        self.addCleanup(app.set_events_url, "")
        self.assertEqual(self.api()[1]["events"], {"url": "https://events.example.com"})
        self.assertNotIn("event", [r["id"] for r in self.api()[1]["side"]])
        app.set_apply_url("https://events.example.com/antrag")
        self.addCleanup(app.set_apply_url, "")
        with self.assertRaises(ValueError):
            app.set_apply_url("javascript:alert(1)")
        v = self.api()[1]
        self.assertEqual([r["url"] for r in v["side"] if r["id"] == "event"], ["https://events.example.com/antrag"])
        app.set_events_url("")  # die beiden Adressen überschreiben sich nicht
        self.assertEqual((app.events_url(), app.apply_url()), ("", "https://events.example.com/antrag"))

    def test_internal_contact_page(self):
        out = []
        h = mock.Mock(headers={}, send=lambda c, b=None, *a: out.append((c, b)))
        run = lambda m="GET", cid=None: (app.Handler.internal_contact_page(h, m, cid or self.cid), out.pop())[1]
        with mock.patch.object(app.CONTACT_HUB, "caller", lambda *a: (None, "key")):
            self.assertEqual(run()[0], 401)
        logged = []
        with mock.patch.object(app.CONTACT_HUB, "caller", lambda *a: ("booklet", "")), mock.patch.object(app, "act", logged.append):
            with mock.patch.object(app.CONTACT_SYNC, "on", lambda b: False):
                self.assertEqual(run()[0], 403)
            with mock.patch.object(app.CONTACT_SYNC, "on", lambda b: True):
                self.assertEqual(run(), (200, {"url": app.page_url(self.page)}))
                self.assertEqual((run("POST")[0], run(cid="f" * 20)[0]), (405, 404))
                app.CONTACT_BOOK.disable(self.cid, True)
                self.assertEqual(run()[0], 404)
        self.assertNotIn(self.page["key"], "".join(logged))
        self.assertNotIn(self.page["id"], "".join(logged))


class GuestTexts(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node fehlt")
    def test_module_tests_pass(self):
        run = subprocess.run(["node", "--test", os.path.join(HERE, "test_hp_personal_page_owner.mjs")], capture_output=True, text=True, encoding="utf-8", timeout=120)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


if __name__ == "__main__":
    unittest.main()
