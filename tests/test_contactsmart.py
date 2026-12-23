"""Smart-Daten der Kontakte (contactsmart.py): Gesicht, Beziehungen, unvollständige Kontakte, Gruppen; dazu die Anbindung in app.py
(Codes, Personen-Gruppen für die anderen Marken) ohne Immich."""
import hashlib
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))

import contacts as ct  # noqa: E402
import contactsmart as cs  # noqa: E402

KINDS = {"partner": "", "kind": "", "eltern": "", "geschwister": "", "verwandt": "", "freund": ""}
BACK = {"kind": "eltern", "eltern": "kind"}


def person(first, last="Test", email=None):
    return {"first": first, "last": last, "email": f"{first.lower()}@example.com" if email is None else email}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.book = ct.Book(os.path.join(self.tmp.name, "contacts"), "smart", log=lambda *a: None)
        self.path = os.path.join(self.tmp.name, "contact_smart.json")
        self.s = cs.Store(self.path, self.book, KINDS, BACK)

    def full(self, first):
        return self.book.add_contact(person(first))["id"]

    def part(self, first, last="Test", email=""):
        return self.s.add_incomplete(person(first, last, email))[0]["id"]


class Face(Base):
    def test_one_face_per_contact(self):
        a, b = self.full("Anna"), self.part("Ben")
        self.s.set_face(a, "f1")
        with self.assertRaisesRegex(ValueError, "Anna Test"):
            self.s.set_face(b, "f1")
        self.s.set_face(a, "f1")  # nochmals dasselbe geht
        self.s.set_face(a, "")
        self.s.set_face(b, "f1")
        self.assertEqual(self.s.get(b)["face"], "f1")
        self.assertNotIn("face", self.s.get(a))

    def test_face_change_drops_smart_album(self):
        a = self.full("Anna")
        self.s.set_face(a, "f1")
        self.s.update(a, sa="d1")
        self.s.set_face(a, "f1")
        self.assertEqual(self.s.get(a)["sa"], "d1")
        self.s.set_face(a, "f2")
        self.assertNotIn("sa", self.s.get(a))

    def test_face_free_after_delete(self):
        a, b = self.full("Anna"), self.full("Ben")
        self.s.set_face(a, "f1")
        self.book.delete_contact(a)
        self.s.set_face(b, "f1")

    def test_unknown_contact(self):
        with self.assertRaises(cs.Missing):
            self.s.set_face(ct.new_id(), "f1")

    def test_not_synced(self):
        a = self.full("Anna")
        self.s.update(a, face="gesicht-1", code="code-1", greet="Hoi", name="Grosi")
        out = json.dumps(self.book.outgoing("contacts", self.book.contact(a)))
        for x in ("gesicht-1", "code-1", "Hoi", "Grosi"):
            self.assertNotIn(x, out)

    def test_display_name(self):
        a, b = self.full("Anna"), self.part("Ben", "")
        self.assertEqual((self.s.name(a), self.s.name(b), self.s.name("weg")), ("Anna Test", "Ben", ""))
        self.s.update(a, name="Grosi", face="f1")
        self.s.update(b, name="Beni")
        self.assertEqual((self.s.name(a), self.s.name(b)), ("Grosi", "Beni"))
        with self.assertRaisesRegex(ValueError, "Grosi"):
            self.s.set_face(b, "f1")
        new, full = self.s.edit_incomplete(b, person("Ben"))  # vollständig: der Name zieht mit
        self.assertTrue(full)
        self.assertEqual(self.s.name(new["id"]), "Beni")
        self.s.update(a, name="")
        self.assertEqual(self.s.name(a), "Anna Test")
        self.assertNotIn("name", self.s.get(a))
        self.book.delete_contact(new["id"])
        self.assertEqual((self.s.name(new["id"]), self.s.get(new["id"])), ("", {}))


class Rel(Base):
    def test_both_sides(self):
        a, b, c = self.full("Anna"), self.full("Ben"), self.part("Lia")
        self.s.set_rel(a, {b: "partner", c: "kind"})
        self.assertEqual(self.s.get(b)["rel"], {a: "partner"})
        self.assertEqual(self.s.get(c)["rel"], {a: "eltern"})
        self.s.set_rel(a, {c: "geschwister"})
        self.assertNotIn("rel", self.s.get(b))
        self.assertEqual(self.s.get(c)["rel"], {a: "geschwister"})

    def test_keeps_other_relations(self):
        a, b, c = self.full("Anna"), self.full("Ben"), self.full("Clara")
        self.s.set_rel(b, {c: "freund"})
        self.s.set_rel(a, {b: "partner"})
        self.assertEqual(self.s.get(b)["rel"], {c: "freund", a: "partner"})

    def test_invalid(self):
        a, b = self.full("Anna"), self.full("Ben")
        for bad in ({a: "partner"}, {b: "xy"}, {ct.new_id(): "kind"}, []):
            with self.assertRaises(ValueError):
                self.s.set_rel(a, bad)
        self.assertFalse(os.path.exists(self.path))

    def test_delete_removes_other_side(self):
        a, b = self.full("Anna"), self.part("Lia")
        self.s.set_rel(a, {b: "kind"})
        self.s.delete_incomplete(b)
        self.assertNotIn("rel", self.s.get(a))
        c = self.full("Clara")
        self.s.set_rel(a, {c: "freund"})
        self.book.delete_contact(c)
        self.assertNotIn("rel", self.s.get(a))


class Incomplete(Base):
    def test_not_in_book(self):
        i = self.part("Lia")
        self.assertEqual(self.book.contacts(), [])
        self.assertIsNone(self.book.contact(i))
        self.assertEqual([c["id"] for c in self.s.view()["incomplete"]], [i])

    def test_missing_last_name_stays(self):
        rec, full = self.s.add_incomplete(person("Vera", "", "vera@example.com"))
        self.assertFalse(full)
        rec, full = self.s.edit_incomplete(rec["id"], {"last": "Test"})
        self.assertTrue(full)

    def test_first_name_required(self):
        with self.assertRaises(ct.ContactError):
            self.s.add_incomplete({"last": "Test"})

    def test_complete_moves_everything(self):
        a, i = self.full("Anna"), self.part("Lia")
        self.s.set_face(i, "f1")
        self.s.set_rel(i, {a: "eltern"})
        g = self.s.add_group({"name": "Familie", "members": [a, i], "rule": {"op": "and", "items": [{"contact": i}]}})
        rec, full = self.s.edit_incomplete(i, {"email": "lia@example.com"})
        n = rec["id"]
        self.assertTrue(full)
        self.assertNotEqual(n, i)
        self.assertEqual(self.book.contact(n)["email"], "lia@example.com")
        self.assertEqual(self.s.get(n), {"face": "f1", "rel": {a: "eltern"}})
        self.assertEqual(self.s.get(a)["rel"], {n: "kind"})
        g = self.s.group(g["id"])
        self.assertEqual((g["members"], g["rule"]["items"]), ([a, n], [{"contact": n}]))
        self.assertNotIn(i, json.dumps(self.s.load()))

    def test_email_unique(self):
        a = self.full("Anna")
        i = self.part("Lia")
        with self.assertRaises(ct.ContactError) as e:
            self.s.edit_incomplete(i, {"email": "ANNA@example.com"})
        self.assertEqual((e.exception.code, e.exception.vars["id"]), ("emailTaken", a))
        self.part("Vera", "", "vera@example.com")
        with self.assertRaises(ct.ContactError):
            self.part("Vera2", "", "vera@example.com")


class Groups(Base):
    def test_rule_becomes_faces(self):
        a, b, c = self.full("Anna"), self.full("Ben"), self.part("Lia")
        self.s.set_face(a, "f1")
        self.s.set_face(b, "f2")
        rule = {"op": "and", "items": [{"contact": a}, {"op": "or", "items": [{"contact": b}, {"contact": c}]}]}
        g = self.s.add_group({"name": "Familie", "members": [a, b, c], "rule": rule})
        self.assertRegex(g["id"], r"^pg_[0-9a-f]{8}$")
        self.assertEqual(self.s.face_groups(), [{"id": g["id"], "label": "Familie", "rule": {
            "op": "and", "items": [{"person": "f1"}, {"op": "or", "items": [{"person": "f2"}]}]}}])
        self.s.set_face(a, "f9")  # Gesicht wechselt: die Gruppe folgt
        self.s.set_face(b, "")
        self.assertEqual(self.s.face_groups()[0]["rule"], {"op": "and", "items": [{"person": "f9"}]})

    def test_member_removed_from_rule(self):
        a, b = self.full("Anna"), self.full("Ben")
        g = self.s.add_group({"name": "Clique", "members": [a, b], "rule": {"op": "or", "items": [
            {"contact": a}, {"op": "and", "items": [{"contact": b}]}]}})
        self.assertEqual(self.s.edit_group(g["id"], {"members": [a]})["rule"], {"op": "or", "items": [{"contact": a}]})
        self.book.delete_contact(a)
        g = self.s.group(g["id"])
        self.assertEqual((g["members"], g["rule"]), ([], {"op": "or", "items": []}))

    def test_rule_only_members(self):
        a, b = self.full("Anna"), self.full("Ben")
        g = self.s.add_group({"name": "Clique", "members": [a]})
        for bad in ({"contact": a}, {"op": "and", "items": [{"contact": b}]}, {"op": "and", "items": [{"person": "f1"}]},
                    {"op": "xor", "items": []}, {"op": "and", "items": [{"op": "or", "items": []}]}):
            with self.assertRaises(ValueError):
                self.s.edit_group(g["id"], {"rule": bad})

    def test_name_and_unknown(self):
        for bad in ({}, {"name": " "}, {"name": "x" * 81}, {"name": "A", "members": [ct.new_id()]}):
            with self.assertRaises(ValueError):
                self.s.add_group(bad)
        with self.assertRaises(cs.Missing):
            self.s.delete_group("pg_0")


class Pages(Base):
    def test_created_once(self):
        a, i = self.full("Anna"), self.part("Lia")
        self.s.set_face(a, "f1")
        o = self.book.add_contact(person("Olaf"), state="open")["id"]
        self.assertEqual(self.s.ensure_pages(), 4)  # je Seite und vorgemerkter Code
        pa, pi = self.s.get(a)["page"], self.s.get(i)["page"]
        self.assertRegex(pa["id"], r"^[0-9a-f]{16}$")
        self.assertEqual(pa["key_hash"], hashlib.sha256(pa["key"].encode()).hexdigest())
        self.assertNotEqual((pa["id"], pa["key"]), (pi["id"], pi["key"]))
        self.assertNotIn("page", self.s.get(o))  # nur angefragt
        self.assertEqual(self.s.ensure_pages(), 0)
        self.assertEqual((self.s.get(a)["page"], self.s.get(a)["face"]), (pa, "f1"))
        self.book.set_state(o, "active")
        self.assertEqual(self.s.ensure_pages(), 2)

    def test_moves_and_goes_with_contact(self):
        i = self.part("Lia")
        self.s.ensure_pages()
        page = self.s.get(i)["page"]
        n = self.s.edit_incomplete(i, {"email": "lia@example.com"})[0]["id"]
        self.assertEqual(self.s.ensure_pages(), 0)
        self.assertEqual(self.s.get(n)["page"], page)
        self.book.delete_contact(n)
        self.assertEqual(self.s.ensure_pages(), 0)
        self.assertNotIn(page["id"], json.dumps(self.s.load()))

    def test_key_stays_inside(self):
        a = self.full("Anna")
        self.s.ensure_pages()
        page = self.s.get(a)["page"]
        out = json.dumps([self.s.view(), self.book.outgoing("contacts", self.book.contact(a))])
        self.assertNotIn(page["key"], out)
        self.assertNotIn(page["key_hash"], out)


class Sweep(Base):
    def test_only_tombstones(self):
        a, b = self.full("Anna"), self.full("Ben")
        self.s.set_rel(a, {b: "freund"})
        self.book._tomb("contacts", b)  # wie Book.expire: ohne Rückruf
        self.assertEqual(self.s.sweep(), 1)
        self.assertNotIn("rel", self.s.get(a))
        self.s.update(a, face="f1")
        self.book.data["contacts"].clear()  # leeres Adressbuch löscht nichts
        self.assertEqual(self.s.sweep(), 0)
        self.assertEqual(self.s.get(a), {"face": "f1"})


class App(unittest.TestCase):
    """Anbindung in app.py, eigenes DATA_DIR, Immich ersetzt durch feste Listen."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        os.environ.update(DATA_DIR=cls.tmp.name, IMMICH_URL="http://127.0.0.1:9", IMMICH_API_KEY="x")
        os.environ.pop("CONTACTS_DIR", None)
        import app
        cls.app = app
        app.fetch_people = lambda *a: [{"id": "f1", "name": "Anna"}, {"id": "f2", "name": "Ben"}]
        app.log = lambda *a: None

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_internal_groups(self):
        app = self.app
        a = app.CONTACT_BOOK.add_contact(person("Anna"))["id"]
        i = app.CONTACT_SMART.add_incomplete(person("Lia", email=""))[0]["id"]
        old = app.pgroup_create({"label": "Alt", "rule": {"op": "or", "items": [{"person": "f2"}]}})["id"]
        before = [g for g in app.pgroups_internal()["groups"] if g["id"] == old]
        g = app.CONTACT_SMART.add_group({"name": "Neu", "members": [a, i], "rule": {
            "op": "and", "items": [{"contact": a}, {"contact": i}]}})
        self.assertEqual([x["id"] for x in app.pgroups_internal()["groups"]], [old])  # noch ohne Gesicht
        app.contact_face(a, "f1")
        out = {x["id"]: x for x in app.pgroups_internal()["groups"]}
        self.assertEqual([out[old]], before)
        self.assertEqual(out[g["id"]], {"id": g["id"], "label": "Neu", "match": "all", "person_ids": ["f1"],
                                        "names": ["Anna"], "expression": {"all": [{"person": "f1"}]}})
        self.assertNotIn(a, json.dumps(out))  # keine Kontakt-IDs nach aussen
        self.assertEqual(app.expand_pgroups({"pgroup": g["id"]})["items"], [{"person": "f1"}])
        self.assertEqual(app.load_pgroups(), [{"id": old, "label": "Alt", "rule": {"op": "or", "items": [{"person": "f2"}]}}])

    def test_share_code(self):
        app = self.app
        old = app.new_person(first="Bestand", last="Test")["code"]
        rec = dict(app.person_rec(old))
        c = app.CONTACT_BOOK.add_contact(person("Clara"))["id"]
        app.contact_face(c, "f2")
        code = app.contact_share_code("contact", c)["code"]
        self.assertEqual(app.contact_share_code("contact", c)["code"], code)
        p = app.person_rec(code)
        self.assertEqual((p["contact"], p["person"], p["first"]), (c, "f2", "Clara"))
        app.update_person(code, pw="geheim")
        g = app.CONTACT_SMART.add_group({"name": "Clique", "members": [c]})
        gc = app.contact_share_code("group", g["id"])["code"]
        self.assertEqual((app.person_rec(gc)["group"], app.person_rec(gc)["members"]), (True, [code]))
        app.CONTACT_BOOK.edit_contact(c, person("Clara", "Neu"))
        app.contact_mirror(c)
        self.assertEqual((app.load_rcpt()[code], app.person_rec(code)["pw"]), ("Clara Neu", "geheim"))
        for show, want in (("Clärli", "Clärli"), ("", "Clara Neu")):  # Anzeigename gilt auch für den Link
            app.CONTACT_SMART.update(c, name=show)
            app.contact_mirror(c)
            self.assertEqual((app.load_rcpt()[code], app.person_rec(code)["first"]), (want, "Clara"))
        app.CONTACT_BOOK.delete_contact(c)  # Code und Übersicht bleiben unter «Personen»
        self.assertIn(code, app.known_codes())
        self.assertNotIn("contact", app.person_rec(code))
        self.assertEqual(app.person_rec(old), rec)

    def test_page_address(self):
        app = self.app
        c = app.CONTACT_BOOK.add_contact(person("Emil"))["id"]
        r = app.contact_smart_view()["contacts"][c]
        page = app.CONTACT_SMART.get(c)["page"]
        self.assertEqual(r["pageUrl"], f"{app.SHARE_URL}/p/{page['id']}/")
        self.assertNotIn(page["key"], json.dumps(app.contact_smart_view()))
        self.assertEqual(app.contact_smart_view()["contacts"][c]["pageUrl"], r["pageUrl"])

    def call(self, method, addr, sub="", data=None):
        """Aufruf auf dem öffentlichen Port: (Status, Text)."""
        import http.client
        import threading
        from http.server import ThreadingHTTPServer
        old, self.app.api = self.app.api, lambda *a, **k: []  # Immich ohne Alben und Links
        srv = ThreadingHTTPServer(("127.0.0.1", 0), self.app.LinkHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            con = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=10)
            con.request(method, f"/s/{addr}{sub}", data)
            r = con.getresponse()
            return r.status, r.read().decode("utf-8", "replace")
        finally:
            srv.shutdown()
            srv.server_close()
            self.app.api = old

    def test_overview_from_the_start(self):
        app = self.app
        c = app.CONTACT_BOOK.add_contact(person("Fina"))["id"]
        v = app.contact_smart_view()["contacts"][c]
        addr = v["ov"]["url"].rsplit("/", 1)[1]
        self.assertRegex(addr, app.NEW_CODE)
        self.assertEqual((v["ov"]["state"], v["ov"]["until"], v["pg"]["state"]), ("on", "", "on"))
        self.assertNotIn("code", v)
        self.assertNotIn("spare", v)
        self.assertNotIn(addr, app.known_codes())  # «Personen» bleibt unverändert
        status, page = self.call("GET", addr)
        self.assertEqual(status, 200)
        self.assertIn("Fina", page)
        self.assertEqual(self.call("GET", "sa" + "0" * 16)[0], 404)
        self.assertEqual(app.contact_share_code("contact", c)["code"], addr)  # Adresse bleibt beim ersten Teilen
        self.assertEqual(self.call("GET", addr)[0], 200)

    def test_overview_access(self):
        app = self.app
        c = app.CONTACT_BOOK.add_contact(person("Gina"))["id"]
        go = lambda **b: app.contact_access("contact", c, dict(b, what="overview"))
        ov = lambda: app.contact_smart_view()["contacts"][c]["ov"]
        addr = ov()["url"].rsplit("/", 1)[1]
        for bad in ({"until": "2020-01-01"}, {"until": "morgen"}, {"until": "2999-01-01"}, {"do": "x"}, {}):
            with self.assertRaises(ValueError):
                go(**bad)
        self.assertNotIn(addr, app.known_codes())  # Fehleingabe legt nichts an
        go(do="off")
        self.assertEqual((ov()["state"], self.call("GET", addr)[0]), ("off", 403))
        go(do="on")
        self.assertEqual((ov()["state"], self.call("GET", addr)[0]), ("on", 200))
        go(until=app.local_today())
        self.assertEqual((ov()["state"], self.call("GET", addr)[0]), ("on", 200))
        app.update_person(addr, ov={"until": "2020-01-01"})
        self.assertEqual((ov()["state"], self.call("GET", addr)[0]), ("exp", 403))
        go(do="on")
        self.assertGreater(ov()["until"], app.local_today())
        go(do="new")
        new = ov()["url"].rsplit("/", 1)[1]
        self.assertNotEqual(new, addr)
        self.assertEqual((self.call("GET", addr)[0], self.call("GET", new)[0]), (403, 200))
        self.assertEqual(app.CONTACT_SMART.get(c)["code"], addr)  # Code und Album-Links bleiben
        go(do="new")
        self.assertEqual(self.call("GET", new)[0], 404)
        app.update_person(addr, pw="geheim")
        self.assertEqual(self.call("POST", addr, data=b"pw=geheim")[0], 404)  # ersetzt: auch mit Passwort zu

    def test_page_access(self):
        app = self.app
        c = app.CONTACT_BOOK.add_contact(person("Hans"))["id"]
        app.contact_smart_view()
        old = app.CONTACT_SMART.get(c)["page"]
        go = lambda **b: app.contact_access("contact", c, dict(b, what="page"))
        pg = lambda: app.contact_smart_view()["contacts"][c]["pg"]
        go(do="off")
        self.assertEqual(pg()["state"], "off")
        go(until=app.local_today())
        go(do="on")
        self.assertEqual((pg()["state"], pg()["until"]), ("on", app.local_today()))
        go(do="new")
        now = app.CONTACT_SMART.get(c)["page"]
        self.assertNotIn(old["id"], json.dumps(app.CONTACT_SMART.load()))
        self.assertNotEqual(now["key"], old["key"])
        self.assertNotIn(now["key"], json.dumps(app.contact_smart_view()))
        g = app.CONTACT_SMART.add_group({"name": "Ohne Seite", "members": [c]})["id"]
        with self.assertRaises(ValueError):
            app.contact_access("group", g, {"what": "page", "do": "off"})

    def test_views(self):
        app = self.app
        c = app.CONTACT_BOOK.add_contact(person("Vera"))["id"]
        g = app.CONTACT_SMART.add_group({"name": "Chor", "members": [c]})["id"]
        code, gcode = app.contact_share_code("contact", c)["code"], app.contact_share_code("group", g)["code"]
        links = [{"id": i, "slug": s, "album": {"id": a, "albumName": n}} for i, s, a, n in (
            ("l1", code + "-ferien", "a1", "Ferien"), ("l2", code + "-ferien-2", "a1", "Ferien"), ("l3", gcode + "-chor", "a2", "Konzert"))]
        real, app.api = app.api, lambda m, p, *a, **k: links
        old = app.load_views()
        try:
            self.assertEqual(app.contact_views("contact", c), {"views": 0, "last": "", "since": "", "rows": []})
            e = lambda n, last, **days: {"views": n, "last": last, "since": "2026-12-01", "days": {k[1:].replace("_", "-"): v for k, v in days.items()}}
            app.save_views({"code:" + code: e(5, "2026-12-20T08:00:00Z", d2026_12_20=2), "l1": e(1, "2026-12-21T08:00:00Z", d2026_12_21=1),
                            "l2": e(2, "2026-12-21T09:00:00Z", d2026_12_21=2), "l3": e(4, "2026-12-22T08:00:00Z", d2026_12_22=4)})
            v = app.contact_views("contact", c)
            self.assertEqual((v["views"], v["last"], v["since"]), (8, "2026-12-21T09:00:00Z", "2026-12-01"))  # ohne Gruppe
            self.assertEqual([(r["date"], r["kind"], r["title"], r["via"], r["views"]) for r in v["rows"]], [
                ("2026-12-22", "album", "Konzert", "Chor", 4), ("2026-12-21", "album", "Ferien", "", 3), ("2026-12-20", "overview", "", "", 2)])
            v = app.contact_views("group", g)
            self.assertEqual((v["views"], [r["via"] for r in v["rows"]]), (4, [""]))
            with self.assertRaises(app.contactsmart.Missing):
                app.contact_views("contact", "gibt-es-nicht")
        finally:
            app.api = real
            app.save_views(old)

    def test_assign_upload(self):
        """Upload-Bereich: anonym, dann zugewiesen; Aufrufe beim Kontakt, bei der Gruppe mit «via»; Löschen räumt auf."""
        app = self.app
        c = app.CONTACT_BOOK.add_contact(person("Zoe"))["id"]
        g = app.CONTACT_SMART.add_group({"name": "Band", "members": [c]})["id"]
        real, app.api, old = app.api, lambda m, p, *a, **k: [], app.load_views()
        new = {"title": "Fest", "days": 7, "video": True, "types": [], "maxMB": 100, "maxFiles": 10, "password": ""}
        row = lambda: next(u for u in app.up_list()["uploads"] if u["id"] == uid)
        try:
            with self.assertRaises(ValueError):
                app.up_create({**new, "to": "gibt-es-nicht"})
            self.assertEqual(app.up_list()["uploads"], [])  # nichts halb erstellt
            uid = app.up_create(new)["upload"]["id"]
            app.save_views({"up:" + uid: {"views": 3, "last": "2026-12-22T08:00:00Z", "since": "2026-12-01", "days": {"2026-12-22": 3}}})
            self.assertEqual(row()["to"], {})
            self.assertEqual(app.contact_views("contact", c)["rows"], [])
            app.up_update(uid, {"to": c})
            self.assertEqual((row()["to"]["kind"], row()["to"]["id"]), ("smart", c))
            v = app.contact_views("contact", c)  # ohne Code des Kontakts
            self.assertEqual((v["views"], v["rows"][0]["kind"], v["rows"][0]["title"]), (3, "upload", "Fest"))
            link = app.contact_smart_view()["contacts"][c]["links"][0]
            self.assertEqual((link["kind"], link["id"], link["state"], link["last"]), ("upload", uid, "on", "2026-12-22T08:00:00Z"))
            app.up_update(uid, {"to": g})
            v = app.contact_views("contact", c)
            self.assertEqual((v["views"], v["rows"][0]["via"]), (0, "Band"))
            self.assertEqual(app.contact_views("group", g)["views"], 3)
            with self.assertRaises(ValueError):
                app.up_update(uid, {"to": "gibt-es-nicht"})
            app.CONTACT_SMART.delete_group(g)
            self.assertEqual(row()["to"], {})  # Gruppe weg: wieder anonym, der Bereich bleibt
            app.up_update(uid, {"to": c})
            app.up_update(uid, {"to": ""})
            self.assertEqual(app.CONTACT_SMART.load()["to"], {})
            app.up_update(uid, {"to": c})
            app.up_delete(uid)
            self.assertEqual(app.CONTACT_SMART.load()["to"], {})
        finally:
            app.api = real
            app.save_views(old)

    def test_deleted_code_is_gone(self):
        app = self.app
        c = app.CONTACT_BOOK.add_contact(person("Dora"))["id"]
        code = app.contact_share_code("contact", c)["code"]
        names = app.load_rcpt()
        names.pop(code)
        app.save_rcpt(names)
        self.assertNotIn("code", app.contact_smart_view()["contacts"][c])
        self.assertNotEqual(app.contact_share_code("contact", c)["code"], code)


if __name__ == "__main__":
    unittest.main()
