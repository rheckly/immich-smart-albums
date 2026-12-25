"""«Etwas daraus machen»: Übergabe eigener Fotos an Kioske und Fold-Image. Ohne Immich, mit erfundenen Kontakten und Testbildern."""
import base64
import http.client
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import uuid
from http.server import ThreadingHTTPServer
from unittest import mock

from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))
TMP = tempfile.TemporaryDirectory()
os.environ.update(DATA_DIR=TMP.name, IMMICH_URL="http://127.0.0.1:9", IMMICH_API_KEY="x", SHARE_URL="https://links.example.com")
os.environ.pop("CONTACTS_DIR", None)

import app  # noqa: E402
import ownphotos  # noqa: E402

KEY = "s" * 40
LOG = []


def jpeg(size=(3000, 2000), exif=True):
    im, buf = Image.new("RGB", size, "teal"), io.BytesIO()
    ex = Image.Exif()
    ex[0x010F], ex[0x0112] = "GeheimeKamera", 6  # Hersteller, um 90 Grad gedreht
    ex.get_ifd(0x8825)[1] = "N"
    im.save(buf, "JPEG", **({"exif": ex, "comment": b"GeheimerKommentar"} if exif else {}))
    return buf.getvalue()


def serve(handler):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class Clock:
    t = 1_800_000_000.0

    def __call__(self):
        return self.t


class OwnPhotos(unittest.TestCase):
    n = 0

    @classmethod
    def setUpClass(cls):
        cls.pub, cls.adm, cls.big = serve(app.LinkHandler), serve(app.Handler), jpeg()

    @classmethod
    def tearDownClass(cls):
        for s in (cls.pub, cls.adm):
            s.shutdown()
            s.server_close()

    def setUp(self):
        self.rows, self.passwords, self.photos, self.fails, self.searches = [], {}, {}, 0, []
        LOG.clear()
        self.clock, OwnPhotos.n = Clock(), OwnPhotos.n + 1
        self.store = ownphotos.Store(tempfile.mkdtemp(dir=TMP.name), self.clock)
        self.kiosks = app.hubmod.Kiosks(os.path.join(tempfile.mkdtemp(dir=TMP.name), "kiosks.json"))
        for p in (mock.patch.object(app, "api", self.immich), mock.patch.object(app, "_immich_api", self.immich),
                  mock.patch.object(app, "album_links", lambda *a, **k: self.rows), mock.patch.object(app, "object_links", lambda *a: []),
                  mock.patch.object(app, "SHARES_ON", True), mock.patch.object(app, "FAMILY_ON", True),
                  mock.patch.object(app, "SMART_HUB_API_KEY", KEY), mock.patch.object(app, "note_fail", self.fail_count),
                  mock.patch.object(app.family, "load_register", lambda *a: [{"id": "fold-image", "name": "Fold-Image", "url": "http://127.0.0.1:9"}]),
                  mock.patch.object(app, "hp_grants", lambda c: ({}, [])),
                  mock.patch.object(app.CONTACT_WISHES, "view", lambda b: {"fold-image": {"fold": {}, "own-photos": {}}} if "fold-image" in b else {}),
                  mock.patch.object(app, "OWN_PHOTOS", self.store), mock.patch.object(app, "KIOSKS", self.kiosks),
                  mock.patch.object(app, "log", lambda *a: LOG.append(" ".join(map(str, a)))),
                  mock.patch.object(app, "act", lambda *a, **k: LOG.append(" ".join(map(str, a))))):
            p.start()
            self.addCleanup(p.stop)
        self.key, self.kid = self.kiosk("puzzle", "https://puzzle.example.org", "0.1.53")
        self.ckey, self.ckid = self.kiosk("collage", "https://collage.example.org", "0.22.1")
        self.cid = self.person("Anna")
        self.a = self.album("Ferien", 25)

    # ------------------------------------------------------------ Attrappen
    def fail_count(self, ip):
        self.fails += 1

    def immich(self, method, path, body=None, raw=False, **k):
        if path == "/shared-links":
            return [{"slug": r["slug"], "password": self.passwords.get(r["slug"]) or None} for r in self.rows]
        if path == "/search/metadata":
            self.assertEqual(body["filter"]["type"], {"eq": "IMAGE"})
            only = {o["id"]["eq"] for o in body["filter"].get("or", [])}
            self.searches.append(len(only))
            ids = [i for a in body["filter"]["albumIds"]["any"] for i in self.photos.get(a, []) if not only or i in only]
            return {"assets": {"items": [{"id": i} for i in ids], "nextCursor": None}}
        if raw:
            return self.big, "image/jpeg"
        return []

    def kiosk(self, typ, public, version):
        rec, key = self.kiosks.create(typ, typ, "http://10.0.0.9:80", public=public)
        rows = self.kiosks._load()
        for r in rows:
            if r["id"] == rec["id"]:
                r["last"] = {"ok": True, "version": version, "at": 0}
        self.kiosks._save(rows)
        real = self.kiosks._public
        self.kiosks._public = lambda r, real=real, i=rec["id"], v=version: dict(real(r), **({"status": "online", "version": v} if r["id"] == i else {}))
        return key, rec["id"]

    def person(self, first):
        cid = app.CONTACT_BOOK.add_contact({"first": f"{first}{self.n}", "last": "Muster", "email": f"own-{first.lower()}{self.n}@example.com"})["id"]
        app.CONTACT_SMART.ensure_pages()
        return cid

    def album(self, name, count, cid=None, password="", **fields):
        code, aid = app.contact_share_code("contact", cid or self.cid)["code"], str(uuid.uuid4())
        self.photos[aid] = [str(uuid.uuid4()) for _ in range(count)]
        row = {"slug": f"{code}-{name.lower()}", "albumId": aid, "id": "l-" + name, "name": name, "count": count, "start": "", "end": "",
               "thumb": "", "password": bool(password), "from": "", **fields}
        self.rows.append(row)
        self.passwords[row["slug"]] = password
        return row

    def pick(self, row, n=1):
        return [[row["slug"], i] for i in self.photos[row["albumId"]][:n]]

    def call(self, srv, method, path, body=None, **headers):
        con = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=15)
        con.request(method, path, None if body is None else json.dumps(body), headers)
        r = con.getresponse()
        data = r.read()
        con.close()
        return r.status, data, dict(r.getheaders())

    def page(self, sub, body=None, cookies="", cid=None):
        p = app.CONTACT_SMART.get(cid or self.cid)["page"]
        c, t, h = self.call(self.pub, "GET" if body is None else "POST", f"/p/{p['id']}/{sub}", body, Cookie=f"fp={p['key']}; {cookies}")
        return c, json.loads(t) if h["Content-Type"].startswith("application/json") else t, h

    def start(self, photos, brand="puzzle", cookies="", **k):
        return self.page("api/make/start", {"brand": brand, "photos": photos, **k}, cookies)

    def ticket(self, **k):
        c, out, _h = self.start(self.pick(self.a), **k)
        self.assertEqual(c, 200, out)
        return out["ticket"]

    def kapi(self, method, sub, body=None, key=None):
        return self.call(self.adm, method, "/api/kiosk/" + sub, body, Authorization="Bearer " + (key or self.key))

    def redeem(self, ticket, key=None):
        c, t, _h = self.kapi("POST", "redeem", {"ticket": ticket}, key)
        return c, json.loads(t)

    def case(self):
        return self.redeem(self.ticket())[1]["case"]

    def report(self, case, key=None, **k):
        body = {"state": "shared", "url": "https://puzzle.example.org/p/abc", "title": "Mein Puzzle", "at": "2027-01-15T08:00:00Z",
                "thumb": base64.b64encode(jpeg((300, 200))).decode(), **k}
        return self.kapi("POST", f"cases/{case}/report", body, key)[0]

    def gone(self, ticket, key=None):
        self.assertEqual(self.redeem(ticket, key), (410, {"error": "ticket"}))

    # ------------------------------------------------------------ Übergabe
    def test_whole_way(self):
        c, v, _h = self.page("api")
        self.assertEqual((v["make"], v["made"]), (["puzzle", "collage", "fold-image"], []))
        c, out, h = self.start(self.pick(self.a), lang="en")
        self.assertEqual((c, out["action"], len(out["ticket"]), h["Cache-Control"]), (200, "https://puzzle.example.org/from-hub", 43, "no-store"))
        c, r = self.redeem(out["ticket"])
        self.assertEqual((c, set(r), len(r["case"]), r["lang"], r["count"]), (200, {"case", "lang", "count", "expires"}, 22, "en", 1))
        self.assertEqual(r["expires"], "2027-01-15T08:10:00Z")
        c, img, h = self.kapi("GET", f"cases/{r['case']}/images/1")
        self.assertEqual((c, h["Content-Type"], h["Cache-Control"]), (200, "image/jpeg", "no-store"))
        im = Image.open(io.BytesIO(img))
        self.assertEqual(im.size, (1600, 2400))  # gedreht und verkleinert
        self.assertEqual((dict(im.getexif()), "exif" in im.info, "comment" in im.info), ({}, False, False))
        self.assertFalse(b"Geheim" in img)
        self.assertEqual([self.kapi("GET", f"cases/{r['case']}/images/{n}")[0] for n in ("0", "2", "-1", "x")], [410] * 4)
        self.clock.t += 601
        self.assertEqual(self.kapi("GET", f"cases/{r['case']}/images/1")[0], 410)

    def test_check_asks_only_for_chosen_photos(self):
        b = self.album("Zweites", 5)
        out = self.start(self.pick(self.a, 3) + self.pick(b, 2), "collage")[1]
        self.assertEqual(self.redeem(out["ticket"], self.ckey)[0], 200)
        self.assertEqual(self.searches, [3, 2] * 2)  # nie alle Fotos eines Albums

    def test_progress(self):
        out = self.start(self.pick(self.a, 3), "collage")[1]
        see = lambda t=out["track"], **k: self.page("api/make/progress/" + t, **k)[:2]  # noqa: E731
        self.assertEqual(see(), (200, {"done": 0, "total": 3}))
        case = self.redeem(out["ticket"], self.ckey)[1]["case"]
        for n, done in ((1, 1), (1, 1), (3, 2), (4, 2), (2, 3)):
            self.kapi("GET", f"cases/{case}/images/{n}", key=self.ckey)
            self.assertEqual(see(), (200, {"done": done, "total": 3}))
        self.assertEqual([see(cid=self.person("Dora"))[0], see("x" * 22)[0], see(case)[0]], [404] * 3)
        self.clock.t += 661
        self.assertEqual(see()[0], 404)

    def test_progress_not_counted_when_image_fails(self):
        out = self.start(self.pick(self.a, 2), "collage")[1]
        case = self.redeem(out["ticket"], self.ckey)[1]["case"]
        with mock.patch.object(app, "own_image", mock.Mock(side_effect=RuntimeError)):
            self.assertEqual(self.kapi("GET", f"cases/{case}/images/1", key=self.ckey)[0], 502)
        self.assertEqual(self.page("api/make/progress/" + out["track"])[1]["done"], 0)

    def test_ticket_once_in_time_right_kiosk(self):
        t = self.ticket()
        self.gone(t, self.ckey)
        self.assertEqual(self.redeem(t)[0], 200)
        self.gone(t)
        t = self.ticket()
        self.clock.t += 61
        self.gone(t)
        for bad in ("", None, 5, "x" * 43):
            self.gone(bad)
        self.assertEqual(self.redeem(self.ticket(), "hk_falsch")[0], 401)
        self.kiosks.update(self.kid, {"paused": True})
        self.assertEqual(self.redeem("x" * 43)[0], 401)

    def test_parallel_redeem_gives_one(self):
        t, out = self.ticket(), []
        th = [threading.Thread(target=lambda: out.append(self.redeem(t)[0])) for _ in range(8)]
        for x in th:
            x.start()
        for x in th:
            x.join()
        self.assertEqual(sorted(out), [200] + [410] * 7)

    def test_rights_withdrawn(self):
        def photo_gone():
            self.photos[self.a["albumId"]].pop(0)

        def expired():
            self.rows.clear()

        for change in (photo_gone, lambda: self.store.switch(self.a["albumId"], False), lambda: self.a.update({"from": "2099-01-01"}), expired):
            t = self.ticket()
            change()
            self.gone(t)
            self.store.switch(self.a["albumId"], True)
            self.a["from"] = ""
        self.rows.append(self.a)
        t = self.ticket()
        app.CONTACT_BOOK.disable(self.cid, True)
        self.gone(t)

    def test_only_own_photos(self):
        other = self.album("Fremd", 3, cid=self.person("Berta"))
        mine = self.photos[self.a["albumId"]][0]
        for photos in (self.pick(other), [[self.a["slug"], self.photos[other["albumId"]][0]]], [[other["slug"], mine]], [],
                       [[self.a["slug"], "../x"]], [self.a["slug"]], "x", self.pick(self.a, 2)):
            self.assertEqual(self.start(photos)[0], 400, photos)
        self.assertEqual(self.start(self.pick(self.a, 1), "collage")[0], 400)
        self.assertEqual(self.start(self.pick(self.a, 21), "collage")[0], 400)
        self.assertEqual(self.start(self.pick(self.a) * 2, "collage")[0], 400)
        self.assertEqual(self.start(self.pick(self.a, 20), "collage")[0], 200)
        self.assertEqual([self.start(self.pick(self.a), b)[0] for b in ("fold-image", "mosaik", None, [])], [400] * 4)
        q = "api/make/photos?album="
        self.assertEqual(self.page(q + other["slug"])[0], 403)
        self.assertEqual(self.call(self.pub, "GET", f"/p/{app.CONTACT_SMART.get(self.cid)['page']['id']}/api/make")[0], 410)

    def test_locked_albums(self):
        self.album("Spaeter", 2, **{"from": "2099-01-01"})
        off = self.album("Aus", 2)
        self.store.switch(off["albumId"], False)
        c, v, _h = self.page("api/make")
        self.assertEqual([a["name"] for a in v["albums"]], ["Ferien"])
        self.assertEqual(self.start(self.pick(off))[0], 400)

    def test_album_password(self):
        p = self.album("Privat", 2, password="Rose")
        self.assertEqual([a["locked"] for a in self.page("api/make")[1]["albums"] if a["name"] == "Privat"], [True])
        self.assertEqual((self.start(self.pick(p))[0], self.page("api/make/photos?album=" + p["slug"])[0]), (400, 403))
        c, v, _h = self.page("api/make/unlock", {"album": p["slug"], "pw": "falsch"})
        self.assertEqual((c, v["error_code"], self.fails), (403, "pw", 1))
        c, _v, h = self.page("api/make/unlock", {"album": p["slug"], "pw": "Rose"})
        self.assertEqual(c, 200)
        for part in ("HttpOnly", "Secure", "SameSite=Strict"):
            self.assertIn(part, h["Set-Cookie"])
        ck = h["Set-Cookie"].split(";")[0]
        self.assertEqual(len(self.page("api/make/photos?album=" + p["slug"], cookies=ck)[1]["items"]), 2)
        self.assertEqual(self.start(self.pick(p), cookies=ck.split("=")[0] + "=" + "0" * 40)[0], 400)
        c, out, _h = self.start(self.pick(p), cookies=ck)
        self.assertEqual(c, 200)
        self.passwords[p["slug"]] = "Neu"  # geändertes Passwort: Ticket und Freischaltung gelten nicht mehr
        self.gone(out["ticket"])
        self.assertEqual(self.start(self.pick(p), cookies=ck)[0], 400)
        self.assertNotIn("Rose", "\n".join(LOG))

    def test_overview_password(self):
        real = app.person_rec
        with mock.patch.object(app, "person_rec", lambda c: dict(real(c), pw="Tulpe")):
            self.assertEqual(self.page("api/make")[1], {"locked": True, "albums": []})
            self.assertEqual(self.start(self.pick(self.a))[0], 400)
            self.assertEqual(self.page("api/make/unlock", {"pw": ""})[0], 403)
            ck = self.page("api/make/unlock", {"pw": "Tulpe"})[2]["Set-Cookie"].split(";")[0]
            c, out, _h = self.start(self.pick(self.a), cookies=ck)
            self.assertEqual((c, self.redeem(out["ticket"])[0]), (200, 200))

    def test_thumbs_signed(self):
        items = self.page("api/make/photos?album=" + self.a["slug"])[1]["items"]
        self.assertEqual((len(items), self.page(items[0]["thumb"])[0]), (25, 200))
        _m, _pid, sig = items[0]["thumb"].split("/")
        self.assertEqual([self.page(f"make/{i}/{s}")[0] for i, s in ((uuid.uuid4(), sig), (items[0]["id"], "0" * 43), (items[1]["id"], sig))], [404] * 3)
        self.assertEqual(self.page(items[0]["thumb"], cid=self.person("Carla"))[0], 404)

    def test_limits(self):
        for _ in range(3):
            self.ticket()
        c, v, _h = self.start(self.pick(self.a))
        self.assertEqual((c, v["error_code"]), (429, "busy"))
        for _ in range(17):
            self.clock.t += 61
            self.ticket()
        self.clock.t += 61
        self.assertEqual(self.start(self.pick(self.a))[0], 429)
        for _ in range(30):
            self.gone("x" * 43)
        self.assertEqual(self.redeem("x" * 43)[0], 429)
        self.assertEqual(self.redeem("x" * 43, self.ckey)[0], 410)

    def test_offered_only_when_ready(self):
        self.kiosks.update(self.kid, {"publicUrl": ""})
        self.assertEqual(self.page("api")[1]["make"], ["collage", "fold-image"])
        self.kiosks.update(self.ckid, {"paused": True})
        with mock.patch.object(app.CONTACT_WISHES, "view", lambda b: {"fold-image": {"fold": {}}}):
            self.assertEqual(self.page("api")[1]["make"], [])
        self.assertEqual([ownphotos.version_ok("puzzle", v) for v in ("0.1.52", "0.1.53", "0.2.0", "", None)], [False, True, True, False, False])

    def test_form_action(self):
        self.kiosks.update(self.ckid, {"paused": True})
        csp = self.page("")[2]["Content-Security-Policy"]
        self.assertIn("form-action https://puzzle.example.org;", csp)
        self.kiosks.update(self.kid, {"paused": True})
        self.assertIn("form-action 'none';", self.page("")[2]["Content-Security-Policy"])

    # ------------------------------------------------------------ Rückmeldung
    def test_report(self):
        case = self.case()
        self.kiosks.update(self.kid, {"shareUrl": "https://share.example.com:8443"})
        for url in ("https://puzzle.example.org.example.com/p/x", "https://puzzle.example.org:444/p/x", "http://puzzle.example.org/p/x",
                    "https://puzzle.example.org@example.com/", "https://share.example.com/x", "javascript:alert(1)", "", None, 5,
                    "https://puzzle.example.org\\@example.com/"):
            self.assertEqual(self.report(case, url=url), 422, url)
        self.assertEqual([self.report(case, **k) for k in ({"title": ""}, {"thumb": "x"}, {"thumb": None}, {"at": "gestern"}, {"state": "x"},
                          {"expires": "bald"}, {"thumb": base64.b64encode(jpeg((800, 600), False)).decode()})], [422] * 7)
        self.assertEqual(self.report(case, self.ckey), 410)
        self.assertEqual(self.page("api")[1]["made"], [])
        self.assertEqual((self.report(case), self.report(case)), (204, 204))
        made = self.page("api")[1]["made"]
        self.assertEqual([(m["brand"], m["title"], m["url"]) for m in made], [("puzzle", "Mein Puzzle", "https://puzzle.example.org/p/abc")])
        thumb = made[0]["thumb"].split("/", 3)[3]
        c, img, _h = self.page(thumb)
        self.assertEqual((c, b"Geheim" in img), (200, False))
        self.assertEqual(self.page(thumb, cid=self.person("Dora"))[0], 404)
        self.assertEqual(self.report(case, state="changed", title="Alt", at="2027-01-14T08:00:00Z"), 204)
        self.assertEqual(self.page("api")[1]["made"][0]["title"], "Mein Puzzle")  # ältere Meldung zählt nicht
        self.assertEqual(self.report(case, state="changed", title="Neu", url="https://share.example.com:8443/x"), 204)
        self.assertEqual(self.page("api")[1]["made"][0]["title"], "Neu")
        self.assertEqual(self.kapi("POST", f"cases/{case}/report", {"state": "deleted", "at": "2027-01-15T08:00:00Z"})[0], 204)
        self.assertEqual((self.page("api")[1]["made"], self.page(thumb)[0]), ([], 404))
        self.clock.t += 31 * 86400
        app.own_clean()
        self.assertEqual(self.report(case), 410)

    def test_expired_work_disappears(self):
        case = self.case()
        self.assertEqual(self.report(case, expires="2027-01-16"), 204)
        self.clock.t += 86400
        self.assertEqual(len(self.page("api")[1]["made"]), 1)
        self.clock.t += 86400
        self.assertEqual(self.page("api")[1]["made"], [])
        self.store.clean()
        self.assertEqual((os.listdir(self.store.thumbs), len(self.store._load()["cases"])), ([], 1))
        self.clock.t += 31 * 86400
        self.assertEqual(self.store.clean(), 1)

    def test_contact_deleted(self):
        case = self.case()
        self.report(case)
        t = self.ticket()
        self.assertEqual(self.page("api/loeschen", {})[0], 200)
        self.gone(t)
        self.assertEqual((self.report(case), self.store._load()["cases"], os.listdir(self.store.thumbs)), (410, {}, []))

    # ------------------------------------------------------------ Fold-Image
    def internal(self, method, sub, body=None, key=KEY):
        return self.call(self.adm, method, "/api/internal/cases/" + sub, body, Authorization="Bearer " + key)

    def test_fold(self):
        c, v, _h = self.page("api/make/wish", {"photos": self.pick(self.a, 3), "name": "Omas Garten", "wish": "Bitte leicht"})
        self.assertEqual((c, v["request"]["brand"]), (200, "fold-image"))
        self.assertEqual([r["open"] for r in v["side"] if r["id"] == "fold-image"], [{"name": "Bitte leicht", "title": "Omas Garten", "count": 3}])
        r = app.CONTACT_BOOK.open_request(self.cid, "fold-image")
        self.assertEqual((r["wish"], r["params"]["count"], r["params"]["title"], r["reason"]), ("own-photos", "3", "Omas Garten", "Bitte leicht"))
        self.assertEqual(self.page("api/make/wish", {"photos": self.pick(self.a), "name": "Zwei"})[1]["error_code"], "reqOpen")
        case = r["params"]["case"]
        self.assertEqual([self.internal("GET", f"{case}/images/{n}")[0] for n in (1, 3, 4)], [200, 200, 410])
        self.assertEqual(self.internal("GET", f"{case}/images/1", key="falsch")[0], 401)
        self.assertEqual(self.kapi("GET", f"cases/{case}/images/1")[0], 410)  # ein Kiosk kommt nicht an die Anfrage
        self.assertEqual(self.internal("GET", f"{self.case()}/images/1")[0], 410)
        app._own_ok.clear()
        self.store.switch(self.a["albumId"], False)
        self.assertEqual(self.internal("GET", f"{case}/images/1")[0], 410)
        self.store.switch(self.a["albumId"], True)
        self.assertEqual(self.internal("POST", f"{case}/report", {"state": "shared", "at": "2027-01-15T08:00:00Z"})[0], 204)
        self.assertEqual(self.page("api")[1]["made"], [])
        self.assertEqual(self.internal("GET", f"{case}/images/1")[0], 410)

    def test_fold_needs_a_name(self):
        for extra in ({}, {"name": ""}, {"name": "  \n "}, {"name": None}):
            with self.subTest(extra=extra):
                c, v, _h = self.page("api/make/wish", {"photos": self.pick(self.a), "wish": "Bitte leicht", **extra})
                self.assertEqual((c, v["error_code"], v["error"]), (400, "reqTitle", "Bitte gib dem Heft einen Namen."))
        self.assertIn("name", app.homepage.TEXTS["en"]["srv.reqTitle"])  # die Seite übersetzt über den Code
        self.assertEqual(self.store._load()["cases"], {})
        self.assertIsNone(app.CONTACT_BOOK.open_request(self.cid, "fold-image"))

    def test_fold_no_answer(self):
        self.assertEqual(self.page("api/make/wish", {"photos": self.pick(self.a), "name": "Heft"})[0], 200)
        self.clock.t += 31 * 86400
        app.own_clean()
        self.assertEqual(self.store._load()["cases"], {})

    # ------------------------------------------------------------ Verschwiegenheit
    def test_nothing_secret_in_logs_and_store(self):
        err = io.StringIO()
        with mock.patch.object(sys, "stderr", err), mock.patch.object(sys, "stdout", err):
            t = self.ticket()
            c, r = self.redeem(t)
            self.kapi("GET", f"cases/{r['case']}/images/1")
            self.report(r["case"])
        with open(self.store.path, encoding="utf-8") as f:
            self.assertNotIn(t, f.read())
        text = err.getvalue() + "\n".join(LOG)
        for secret in (t, self.key, app.CONTACT_SMART.get(self.cid)["page"]["key"], r["case"], "puzzle.example.org/p/abc"):
            self.assertNotIn(secret, text)


if __name__ == "__main__":
    unittest.main()
