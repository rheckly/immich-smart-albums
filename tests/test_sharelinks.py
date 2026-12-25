"""Links anlegen (app.py) ohne Immich: Wie viele Immich-Aufrufe braucht das Teilen, und stimmt der Zwischenspeicher danach?"""
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))
TMP = tempfile.TemporaryDirectory()
os.environ.update(DATA_DIR=TMP.name, IMMICH_URL="http://127.0.0.1:9", IMMICH_API_KEY="x")

import app  # noqa: E402

A1, A2 = "aaaaaaaa-0000-4000-8000-000000000001", "aaaaaaaa-0000-4000-8000-000000000002"
ALBUMS = {A1: "Ferien", A2: "Geburtstag"}


class Immich:
    """Nur die Aufrufe, die das Teilen braucht; wie Immich lehnt es eine schon belegte Adresse ab, auch von abgelaufenen Links."""
    def __init__(self):
        self.links, self.calls, self.hook = [], [], None

    def album(self, i):
        return {"id": i, "albumName": ALBUMS[i], "assetCount": 3, "albumThumbnailAssetId": "t1",
                "startDate": "2026-07-01T10:00:00.000Z", "endDate": "2026-07-05T10:00:00.000Z"}

    def add(self, slug, album=A1, exp=None):
        x = {"id": f"l{len(self.links) + 1}", "key": f"k{len(self.links) + 1}", "slug": slug, "type": "ALBUM", "expiresAt": exp,
             "album": {"id": album, "albumName": ALBUMS[album]}}
        self.links.append(x)
        return x

    def __call__(self, method, path, body=None, raw=False, key=None):
        self.calls.append(f"{method} {path}")
        if method == "GET" and path.startswith("/albums?"):
            return []
        if method == "GET" and path == "/albums":
            return [self.album(i) for i in ALBUMS]
        if method == "GET" and path.startswith("/albums/"):
            return self.album(path.split("/")[2])
        if method == "GET" and path == "/shared-links":
            r = [dict(x) for x in self.links]
            if self.hook:
                self.hook()
            return r
        if method == "GET" and path.startswith("/shared-links/"):
            return next(x for x in self.links if x["id"] == path.split("/")[2])
        if method == "GET" and path.startswith("/assets/"):
            return {"originalFileName": "IMG_1.jpg"}
        if method == "POST" and path == "/shared-links":
            if body.get("slug") and any(x["slug"] == body["slug"] for x in self.links):
                raise app.ImmichError("Failed to save shared link")
            x = {"id": f"l{len(self.links) + 1}", "key": f"k{len(self.links) + 1}", "slug": body.get("slug"), "type": body["type"],
                 "expiresAt": body.get("expiresAt"), "description": body.get("description")}
            if body["type"] == "ALBUM":
                x["album"] = {"id": body["albumId"], "albumName": ALBUMS[body["albumId"]]}
            else:
                x["assets"] = [{"id": i, "type": "IMAGE", "originalFileName": "IMG_1.jpg"} for i in body["assetIds"]]
            self.links.append(x)
            return x
        raise AssertionError(f"unerwartet: {method} {path}")


class Share(unittest.TestCase):
    def setUp(self):
        self.im = Immich()
        app.STORE.drop("albums")
        app._album_mark.update(n=0, dirty=set(), hist={}, gone={}, wait=0)
        app._links_cache.update(at=0, links=[], objects=[])
        app._links_new.clear()
        app.save_valid({})
        known = {c: {"albums": [], "slugs": {}} for c in ("code1", "code2")}
        for p in (mock.patch.object(app, "api", self.im), mock.patch.object(app, "_immich_api", self.im), mock.patch.object(app, "known_codes", lambda: known),
                  mock.patch.object(app, "person_rec", lambda c: {}), mock.patch.object(app, "kick_previews", lambda: None),
                  mock.patch.object(app, "act", lambda *a: None)):
            p.start()
            self.addCleanup(p.stop)

    def slugs(self):
        return [x["slug"] for x in self.im.links]

    def test_two_albums_one_person(self):
        for a in (A1, A2):
            self.assertEqual(app.new_links(a, ["code1"])["created"], 1)
        self.assertEqual(self.im.calls, [c for a in (A1, A2) for c in (f"GET /albums/{a}", "GET /shared-links", "POST /shared-links")])
        self.assertEqual(self.slugs(), ["code1-ferien", "code1-geburtstag"])

    def test_more_people_one_list(self):
        r = app.new_links(A1, ["code1", "code2"], without_person=True)
        self.assertEqual(r["created"], 3)
        self.assertEqual(self.im.calls, [f"GET /albums/{A1}", "GET /shared-links"] + ["POST /shared-links"] * 3)

    def test_existing_link(self):
        self.im.add("code1-ferien")
        r = app.new_links(A1, ["code1"])
        self.assertEqual((r["created"], r["existing"]), (0, 1))
        self.assertTrue(r["links"][0]["url"].endswith("/s/code1-ferien"))
        self.assertNotIn("POST /shared-links", self.im.calls)

    def test_list_is_fresh(self):  # nicht aus dem Zwischenspeicher
        app.album_links(fresh=True)
        self.im.add("code1-ferien")
        self.assertEqual(app.new_links(A1, ["code1"])["existing"], 1)

    def test_expired_link(self):  # gilt nicht als geteilt, die Adresse ist aber belegt
        self.im.add("code1-ferien", exp="2020-01-01T00:00:00.000Z")
        self.assertEqual(app.new_links(A1, ["code1"])["created"], 1)
        self.assertEqual(self.slugs(), ["code1-ferien", "code1-ferien-2"])

    def test_same_slug_other_album(self):
        self.im.add("code1-ferien", album=A2)
        self.assertEqual(app.new_links(A1, ["code1"])["created"], 1)
        self.assertEqual(self.slugs()[-1], "code1-ferien-2")

    def test_valid_from(self):  # gesperrt bis «Gültig ab»: gilt als geteilt und steht mit Datum im Zwischenspeicher
        day = (datetime.now() + timedelta(days=5)).strftime("%Y-%m-%d")
        self.assertEqual(app.new_links(A1, ["code1"], opts={"validFrom": day})["created"], 1)
        self.assertEqual(self.im.links[0]["expiresAt"], app.VALID_LOCK)
        self.assertEqual([x["from"] for x in app._links_cache["links"]], [day])
        self.assertEqual(app.new_links(A1, ["code1"])["existing"], 1)

    def test_cache_like_reload(self):  # nachgetragen = neu geladen
        app.album_links(fresh=True)
        self.im.calls.clear()
        app.new_links(A1, ["code1"], opts={"allowDownload": True})
        self.im.links[-1]["allowDownload"] = True
        noted = app.album_links()
        self.assertNotIn("GET /albums", self.im.calls)
        self.assertEqual(noted, app.album_links(fresh=True))

    def test_reload_at_the_same_time(self):  # die Abfrage begann vor dem Anlegen und endet danach
        def create():
            self.im.hook = None
            t = threading.Thread(target=app.new_links, args=(A1, ["code1"]))
            t.start()
            t.join()
        self.im.hook = create
        self.assertEqual([x["slug"] for x in app.album_links(fresh=True)], ["code1-ferien"])
        self.assertEqual([x["slug"] for x in app.album_links(fresh=True)], ["code1-ferien"])

    def test_files(self):
        app.album_links(fresh=True)
        self.im.calls.clear()
        self.assertEqual(app.new_asset_links(["f1"], ["code1", "code2"])["created"], 2)
        self.assertEqual(self.im.calls, ["GET /assets/f1", "GET /shared-links", "POST /shared-links", "POST /shared-links", "GET /shared-links/l1"])
        noted = app.object_links()
        self.assertEqual([x["slug"] for x in noted], ["code1-img-1", "code2-img-1"])
        self.assertEqual(noted, app.object_links(fresh=True))

    def test_bulk(self):
        job = app.start_share_bulk("code1", [A1, A2], {})
        for t in threading.enumerate():
            if t is not threading.current_thread() and t.name.endswith("(run)"):
                t.join(10)
        self.assertEqual((job["total"], app._sh_job["created"], app._sh_job["errors"]), (2, 2, []))


class Recipients(unittest.TestCase):
    """Empfänger als Kontakt oder Gruppe (refs, 1.0.246) statt Code."""
    def setUp(self):
        self.im = Immich()
        app.STORE.drop("albums")
        app._album_mark.update(n=0, dirty=set(), hist={}, gone={}, wait=0)
        app._links_cache.update(at=0, links=[], objects=[])
        app._links_new.clear()
        for p in (mock.patch.object(app, "api", self.im), mock.patch.object(app, "_immich_api", self.im), mock.patch.object(app, "kick_previews", lambda: None),
                  mock.patch.object(app, "fetch_people", lambda *a: []), mock.patch.object(app, "act", lambda *a: None)):
            p.start()
            self.addCleanup(p.stop)
        self.a = app.CONTACT_BOOK.add_contact({"first": "Anna", "last": "Test", "email": "anna@example.com"})["id"]
        self.addCleanup(app.CONTACT_BOOK.delete_contact, self.a)

    def codes(self, ref):
        return app.contact_codes(ref)

    def test_first_share_makes_code(self):
        g = app.CONTACT_SMART.add_group({"name": "Chor", "members": [self.a]})["id"]
        self.assertEqual(self.codes(self.a), [])
        r = app.create_links({"albumId": A1, "refs": [g, self.a]})
        self.assertEqual([x["ref"] for x in r["links"]], [g, self.a])
        self.assertEqual([x["code"] for x in r["links"]], [self.codes(g)[0], self.codes(self.a)[0]])
        self.assertEqual([x["slug"] for x in self.im.links], [self.codes(g)[0] + "-ferien", self.codes(self.a)[0] + "-ferien"])
        r = app.create_links({"albumId": A1, "refs": [self.a]})
        self.assertEqual((r["created"], r["existing"]), (0, 1))

    def test_second_code_counts(self):  # Link auf dem zweiten Code eines Kontakts: kein doppelter
        app.recipient_code(self.a)
        old = app.new_person(first="Anna", last="Alt")["code"]
        app.CONTACT_SMART.assign(old, self.a, False)
        self.im.add(old + "-ferien")
        r = app.create_links({"albumId": A1, "refs": [self.a]})
        self.assertEqual((r["created"], len(self.im.links)), (0, 1))

    def test_blocked_and_unknown(self):
        app.CONTACT_BOOK.disable(self.a, True)
        for b in ({"refs": [self.a]}, {"refs": ["gibtsnicht"]}, {"refs": "x"}, {}, {"codes": ["gibtsnicht"]}):
            for what in ({"albumId": A1}, {"assetIds": ["f1"]}):
                with self.assertRaises(ValueError):
                    app.create_links({**what, **b})
        with self.assertRaisesRegex(ValueError, "gesperrt"):
            app.share_bulk([A1], "share", {"ref": self.a})
        self.assertEqual((self.im.links, self.codes(self.a)), ([], []))

    def test_no_code_without_album(self):  # Einstellungen falsch: keine leere Übersicht
        with self.assertRaises(ValueError):
            app.create_links({"albumId": A1, "refs": [self.a], "expiresAt": "2020-01-01"})
        self.assertEqual(self.codes(self.a), [])

    def test_incomplete_files_and_assign(self):
        i = app.CONTACT_SMART.add_incomplete({"first": "Kim", "last": "", "email": ""})[0]["id"]
        r = app.create_links({"assetIds": ["f1"], "refs": [i]})
        self.assertEqual(r["links"][0]["ref"], i)
        x = self.im.add("")
        with mock.patch.object(app, "find_link", lambda i: x), mock.patch.object(app, "link_managed", lambda x: ""):
            with self.assertRaises(ValueError):
                app.assign_any(x["id"], None)
            self.im.calls.clear()
            old = self.im.__call__
            with mock.patch.object(app, "api", lambda m, p, b=None, **k: x.update(b) if m == "PATCH" else old(m, p, b, **k)):
                app.assign_any(x["id"], None, self.a)
        self.assertEqual(x["slug"], self.codes(self.a)[0] + "-ferien")


if __name__ == "__main__":
    unittest.main()
