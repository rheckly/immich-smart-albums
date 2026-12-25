"""Smart-Daten der Kontakte (contactsmart.py): Gesicht, Beziehungen, unvollständige Kontakte, Gruppen; dazu die Anbindung in app.py
(Codes, Personen-Gruppen für die anderen Marken) ohne Immich."""
import hashlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from time import time as app_time
from unittest import mock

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


class File(Base):
    def test_read_while_saving(self):
        """Windows verweigert sonst das Lesen oder das Ersetzen (früher wacklig in test_homepage)."""
        a, errors, stop = self.full("Anna"), [], threading.Event()
        self.s.ensure_pages()

        def read():
            while not stop.is_set():
                try:
                    self.s.get(a)
                except OSError as e:
                    errors.append(e)

        readers = [threading.Thread(target=read) for _ in range(3)]
        for t in readers:
            t.start()
        try:
            for i in range(200):
                self.s.update(a, greet=f"Hallo {i}")
        except OSError as e:
            errors.append(e)
        finally:
            stop.set()
            for t in readers:
                t.join()
        self.assertEqual(errors, [])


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
        app.CONTACT_SMART.add_group({"name": "Ohne Formel", "members": [a, i], "rule": {"op": "and", "items": []}})
        out = {x["id"]: x for x in app.pgroups_internal()["groups"]}
        self.assertEqual(set(out), {old, g["id"]})  # Gruppen ohne Formel gibt es für den Editor und Reels nicht
        self.assertEqual([out[old]], before)
        self.assertEqual(out[g["id"]], {"id": g["id"], "label": "Neu", "match": "all", "person_ids": ["f1"],
                                        "names": ["Anna"], "expression": {"all": [{"person": "f1"}]}})
        self.assertNotIn(a, json.dumps(out))  # keine Kontakt-IDs nach aussen
        self.assertEqual(app.expand_pgroups({"pgroup": g["id"]})["items"], [{"person": "f1"}])
        self.assertEqual(app.load_pgroups(), [{"id": old, "label": "Alt", "rule": {"op": "or", "items": [{"person": "f2"}]}}])

    def test_smart_album_person_group(self):
        app = self.app
        rule = lambda *i, **k: {"rule": dict({"op": "and", "items": list(i)}, **k)}
        g = app.pgroup_create({"label": "Alt", "rule": {"op": "or", "items": [{"person": "f2"}]}})["id"]
        two = app.pgroup_create({"label": "Zwei", "rule": {"op": "or", "items": [{"person": "f1"}, {"person": "f2"}]}})["id"]
        P = lambda *i: [{"person": x} for x in i]
        typ = lambda r, t="person": app.clean_payload(dict(r, name="x", type=t))["type"]
        self.assertEqual(typ(rule(*P("f1"))), "person")
        self.assertEqual(typ(rule(*P("f1", "f1"))), "person")  # zweimal dieselbe
        self.assertEqual(typ(rule(*P("f1"), without=P("f2", "f3"))), "person")
        self.assertEqual(typ({"people": ["f1"], "exclude": ["f2"]}), "person")
        for op in ("and", "or"):
            self.assertEqual(typ(rule(*P("f1", "f2"), op=op)), "person_group")
        self.assertEqual(typ(rule(*P("f1", "f2"), without=P("f3")), "person_group"), "person_group")
        self.assertEqual(typ(rule({"op": "or", "items": P("f1", "f2"), "without": []})), "person_group")
        self.assertEqual(typ(rule(*P("f1", "f2"), {"place": {"country": "Italy"}}), "combo"), "combo")
        self.assertEqual(typ(rule({"place": {"country": "Italy"}}, without=P("f1")), "combo"), "combo")
        self.assertEqual([typ(rule(*P("f1")), "combo"), typ(rule(*P("f1", "f2")), "combo")], ["person", "person_group"])
        self.assertEqual(typ(rule({"place": {"country": "Italy"}}), "place"), "place")
        self.assertEqual([typ(rule({"pgroup": g})), typ(rule({"pgroup": two})), typ(rule({"pgroup": g}, *P("f1")))],
                         ["person", "person_group", "person_group"])
        for bad in (rule(*P("f2")), rule({"pgroup": g}), rule(*P("f1"), without=P("f2"))):
            with self.assertRaisesRegex(ValueError, "mindestens zwei"):
                app.clean_payload(dict(bad, name="x", type="person_group"))
        with self.assertRaisesRegex(ValueError, "passen"):
            app.clean_payload(dict(rule(*P("f1", "f2"), {"place": {"country": "Italy"}}), name="x", type="person_group"))
        # Bestand: der Typ wird beim Lesen abgeleitet, gespeichert bleibt alles, wie es ist
        old = [{"id": "o1", "name": "o1", "type": "person", "people": ["f1", "f2"], "logic": "OR"}, {"id": "o2", "name": "o2", "people": ["f1"], "exclude": ["f2"]},
               {"id": "o3", "name": "o3", "type": "person_group", "rule": rule({"pgroup": two})["rule"]},
               {"id": "o4", "name": "o4", "type": "person_group", "rule": rule({"pgroup": "pg_weg"})["rule"]}, {"id": "o5", "name": "o5", "type": "period", "rule": rule({"period": {"from": "2020-01-01"}})["rule"]}]
        keep = json.dumps(old)
        with mock.patch.object(app, "load_defs", lambda: old):
            got = app.typed_defs()
            self.assertEqual([d["type"] for d in got], ["person_group", "person", "person_group", "person_group", "period"])
            self.assertEqual([{k: v for k, v in d.items() if k != "type"} for d in got], [{k: v for k, v in d.items() if k != "type"} for d in old])
            self.assertEqual(json.dumps(old), keep)
            # Verknüpfen nur mit Typ Person; eine bestehende Verknüpfung bleibt gültig
            c = app.CONTACT_BOOK.add_contact(person("Typine"))["id"]
            self.addCleanup(app.CONTACT_SMART.update, c, sa="")
            face = mock.patch.object(app.CONTACT_SMART, "get", lambda i, _g=app.CONTACT_SMART.get: dict(_g(i), face="f1"))
            face.start()
            self.addCleanup(face.stop)
            with self.assertRaisesRegex(ValueError, "Typ Person"):
                app.contact_sa(c, "o1")
            app.contact_sa(c, "o2")
            app.CONTACT_SMART.update(c, sa="o1")
            app.contact_sa(c, "o1")
            self.assertEqual(app.CONTACT_SMART.get(c)["sa"], "o1")
        defs = [{"id": "d1", "name": "b", "type": "person_group", "albumId": "a1", "lastCount": 3, "lastSync": "2026-12-23 10:00", "rule": {}},
                {"id": "d2", "name": "A", "albumId": None}, {"id": "d3", "name": "c", "type": "place"}]
        with mock.patch.object(app, "load_defs", lambda: defs):
            ids = lambda t=None: [x["id"] for x in app.smart_albums_internal(t)["items"]]
            self.assertEqual([ids(), ids("person,person_group"), ids("place,neu"), ids("neu")], [["d2", "d1", "d3"], ["d2", "d1"], ["d3"], []])
            x = app.smart_albums_internal("person_group")["items"][0]
            self.assertEqual(set(x), {"id", "name", "type", "album_id", "count", "updated"})
            self.assertIsInstance(x["updated"], int)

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
        raw, self.app._immich_api = self.app._immich_api, lambda *a, **k: []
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
            self.app.api, self.app._immich_api = old, raw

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
            self.assertEqual(app.contact_views("contact", c), {"views": 0, "last": "", "since": "", "rows": [], "sums": [], "down": []})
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

    def test_grants(self):
        """Links aus den Marken: Status, Ablauf, Adresse, fremde Kontakte, 404 = fehlt still, sonst «nicht erreichbar»; Aufrufe in der Statistik."""
        app, now = self.app, int(app_time())
        c = app.CONTACT_BOOK.add_contact(person("Gerda"))["id"]
        day = app.date.today().isoformat()
        base = {"contact": c, "kind": "x", "created": now, "expires": None, "revoked": False, "active": True}
        answers = {
            "/b": {"items": [{**base, "id": "g1", "bookletName": "Familienbuch", "visits": 3, "lastSeen": now, "open": "/#links/g1", "key": "geheim"},
                             {**base, "id": "g2", "title": "Alt", "expires": now - 9 * 86400, "active": False},
                             {**base, "id": "g3", "title": "Weg", "revoked": True, "open": "//boese.example"},
                             {**base, "id": "g4", "title": "Fremd", "contact": "anderer"}, {"contact": c}, "kaputt"]},
            "/f": {"items": [{**base, "id": 7, "title": "Rätsel", "active": False, "open": "https://boese.example/", "visits": 2,
                              "viewDays": [{"day": day, "views": 2}, {"day": "x", "views": 5}, 3]}]}}
        asked = []

        def fake(req, timeout=0):
            asked.append((req.full_url, req.get_header("Authorization")))
            for k, v in answers.items():
                if k + "/api" in req.full_url:
                    if isinstance(v, int):
                        raise app.urllib.error.HTTPError(req.full_url, v, "x", {}, None)
                    return io.BytesIO(json.dumps(v).encode())
            raise OSError("weg")
        svcs = [{"id": i, "name": n, "url": "http://m" + p} for i, n, p in (
            ("booklet", "Booklet", "/b"), ("mosaik", "Mosaik", "/m"), ("duplicates", "Duplicates", "/d"), ("fold-image", "Fold-Image", "/f"))]
        with mock.patch.object(app, "SHARES_ON", True), mock.patch.object(app, "SMART_HUB_API_KEY", "k"), \
                mock.patch.object(app.family, "load_register", lambda p: svcs), mock.patch.object(app.urllib.request, "urlopen", fake), \
                mock.patch.object(app, "api", lambda *a, **k: []):
            b, d, f = app.contact_grants(c)
            self.assertEqual((b["brand"], b["up"], [(x["id"], x["title"], x["state"], x["url"]) for x in b["items"]]), ("booklet", True, [
                ("g1", "Familienbuch", "on", "http://m/b/#links/g1"), ("g2", "Alt", "exp", "http://m/b/"), ("g3", "Weg", "rev", "http://m/b/")]))
            self.assertEqual((d["brand"], d["up"], d["items"]), ("duplicates", False, []))
            self.assertEqual([(x["id"], x["state"], x["url"], x["days"]) for x in f["items"]], [("7", "off", "http://m/f/", {day: 2})])
            self.assertNotIn("geheim", json.dumps(b))
            self.assertEqual({a for _, a in asked}, {"Bearer k"})
            v = app.contact_views("contact", c)
            self.assertEqual((v["views"], v["down"], [(s["kind"], s["title"], s["views"]) for s in v["sums"]]), (5, ["Duplicates"], [("booklet", "Familienbuch", 3)]))
            self.assertEqual([(r["date"], r["kind"], r["title"], r["views"]) for r in v["rows"]], [(day, "fold-image", "Rätsel", 2)])
            answers["/d"], answers["/b"] = 404, 401
            self.assertEqual([(x["brand"], x["up"]) for x in app.contact_grants(c)], [("booklet", False), ("fold-image", True)])
            asked.clear()
            self.assertEqual(app.contact_grants("gibt-es-nicht"), [])
            self.assertEqual(asked, [])  # unvollständige oder unbekannte Kontakte: keine Anfrage an die Marken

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

    def test_to_group(self):
        """Kontakt → Personengruppe: Code, Zugang, Passwort, Bild und zugewiesene Links ziehen um, der Kontakt ist überall weg."""
        app, S = self.app, self.app.CONTACT_SMART
        c, o = (app.CONTACT_BOOK.add_contact(person(n))["id"] for n in ("Wanda", "Xaver"))
        g0 = S.add_group({"name": "Chor", "members": [c, o]})["id"]
        code, other = (app.contact_share_code("contact", x)["code"] for x in (c, o))
        S.assign("alt-242", c)
        S.update(c, name="Familie W", pic={"asset": "a" * 8}, greet="Hallo zäme")
        S.set_rel(c, {o: "freund"})
        app.contact_mirror(c)
        app.update_person(code, ov={"addr": "sa" + "x" * 16}, pw="geheim")
        S.set_to("zip:z242", c)
        self.assertIn(code, app.load_persons()[other]["rel"])
        r = app.contact_to_group(c)
        g = S.group(r["group"])
        self.assertTrue(os.path.isdir(os.path.join(app.DATA_DIR, r["backup"])))
        self.assertEqual((g["name"], g["code"], g["greet"], g["pic"], g["members"]), ("Familie W", code, "Hallo zäme", {"asset": "a" * 8}, []))
        data, p = S.load(), app.load_persons()
        self.assertEqual((data["to"]["zip:z242"], data["codes"][code], data["codes"]["alt-242"]), (g["id"],) * 3)
        self.assertNotIn(c, data["contacts"])
        self.assertEqual(S.group(g0)["members"], [o])
        self.assertNotIn("rel", S.get(o))
        self.assertIsNone(app.CONTACT_BOOK.contact(c))
        self.assertTrue(app.CONTACT_BOOK.data["contacts"][c]["deleted"])  # Grabstein für die anderen Marken
        self.assertEqual((p[code]["group"], p[code]["contact"], p[code]["ov"]["addr"], p[code]["pw"]), (True, g["id"], "sa" + "x" * 16, "geheim"))
        self.assertFalse(p[code].get("rel") or p[other].get("rel"))
        self.assertEqual(app.contact_share_code("group", g["id"])["code"], code)  # teilt weiter über denselben Code
        with self.assertRaises(app.contactsmart.Missing):
            app.contact_to_group(c)

    def test_to_group_unshared_and_blocked(self):
        app, S = self.app, self.app.CONTACT_SMART
        c = S.add_incomplete({"first": "Nachbarn"})[0]["id"]
        S.ensure_pages(app.known_codes())
        spare = S.get(c)["spare"]
        g = S.group(app.contact_to_group(c)["group"])
        self.assertEqual((g["name"], g["code"], g["spare"]), ("Nachbarn", "", spare))
        self.assertIsNone(S.person(c))
        b = app.CONTACT_BOOK.add_contact(person("Yara"))["id"]
        real, app.CONTACT_BOOK.blocked = app.CONTACT_BOOK.blocked, lambda cid, brand=None: True
        try:
            with self.assertRaises(ValueError):
                app.contact_to_group(b)
        finally:
            app.CONTACT_BOOK.blocked = real
        self.assertTrue(app.CONTACT_BOOK.contact(b))

    def overview(self, links):
        """Immich-Links für die Übersicht: [(Slug, Album-ID, Titel, Felder)]."""
        rows = [{"slug": s, "albumId": a, "name": t, "count": 3, "start": "", "end": "", "thumb": "", "password": False, "from": "", **f}
                for s, a, t, f in links]
        old = self.app.album_links, self.app.object_links
        self.addCleanup(lambda: (setattr(self.app, "album_links", old[0]), setattr(self.app, "object_links", old[1])))
        self.app.album_links, self.app.object_links = lambda *a: rows, lambda *a: []

    def test_group_albums_on_overview(self):
        app = self.app
        a, b = (app.CONTACT_BOOK.add_contact(person(n))["id"] for n in ("Gisa", "Hugo"))
        g, h = (app.CONTACT_SMART.add_group({"name": n, "members": m})["id"] for n, m in (("Chor <Nord>", [a, b]), ("Wandern", [a])))
        ca, cg, ch = (app.contact_share_code(k, r)["code"] for k, r in (("contact", a), ("group", g), ("group", h)))
        self.overview([(ca + "-eins", "A1", "Album eins", {}), (ca + "-drei", "A3", "Album drei", {}), (cg + "-drei", "A3", "Album drei", {}),
                       (cg + "-vier", "A4", "Album vier", {}), (ch + "-vier", "A4", "Album vier", {}), (cg + "-p", "A5", "Person - Fremd", {})])
        page = self.call("GET", ca)[1]
        self.assertIn("Alben (4)", page)
        for slug, n in ((ca + "-eins", 1), (ca + "-drei", 1), (cg + "-drei", 0), (cg + "-vier", 1), (ch + "-vier", 0)):
            self.assertEqual(page.count(f'/s/{slug}"'), n, slug)
        rows = {t: page.split(f'data-t="{t}"')[1].split("</li>")[0] for t in ("Album drei", "Album vier")}
        self.assertNotIn("aus Gruppe", rows["Album drei"])  # direkt geteilt hat Vorrang
        self.assertIn(f'href="{app.ov_url(cg)}">Chor &lt;Nord&gt;</a>', rows["Album vier"])
        self.assertIn(f'href="{app.ov_url(ch)}">Wandern</a>', rows["Album vier"])
        self.assertIn("Deine Gruppen:", page)
        self.assertNotIn("Mitglieder (", page)
        # noch nichts direkt geteilt: Hugo sieht nur die Alben der Gruppe
        spare = app.CONTACT_SMART.get(b).get("spare") or app.contact_smart_view()["contacts"][b]["ov"]["url"].rsplit("/", 1)[1]
        page = self.call("GET", spare)[1]
        self.assertIn("Alben (3)", page)
        self.assertNotIn("Wandern", page)
        self.assertIn("Hugo", page)
        # Neue Adresse der Gruppe: Absprung folgt; deaktiviert, abgelaufen: nichts mehr von ihr; Passwort: nur der Verweis
        app.contact_access("group", g, {"what": "overview", "do": "new"})
        self.assertIn(f'href="{app.ov_url(cg)}"', self.call("GET", ca)[1])
        self.assertNotIn(f'/s/{cg}"', self.call("GET", ca)[1])
        app.update_person(cg, pw="geheim")
        page = self.call("GET", ca)[1]
        self.assertIn("(mit Passwort)", page)
        self.assertNotIn("Person - Fremd", page)
        app.update_person(cg, pw=None, ov={"until": "2020-01-01"})
        self.assertNotIn("Chor", self.call("GET", ca)[1])
        app.update_person(cg, ov=None, off=True)
        self.assertNotIn("Chor", self.call("GET", ca)[1])
        app.update_person(cg, off=None)
        app.CONTACT_SMART.edit_group(g, {"members": [b]})
        app.contact_mirror_group(g)
        self.assertNotIn("Chor", self.call("GET", ca)[1])  # nicht mehr Mitglied

    def test_group_album_before_waiting_own(self):
        app = self.app
        a = app.CONTACT_BOOK.add_contact(person("Ida"))["id"]
        g = app.CONTACT_SMART.add_group({"name": "Turnen", "members": [a]})["id"]
        ca, cg = app.contact_share_code("contact", a)["code"], app.contact_share_code("group", g)["code"]
        self.overview([(ca + "-x", "A1", "Album x", {"from": "2099-01-01"}), (cg + "-x", "A1", "Album x", {})])
        page = self.call("GET", ca)[1]
        self.assertIn("Alben (1)", page)
        self.assertIn(f'/s/{cg}-x"', page)

    def test_members_on_group_overview(self):
        app = self.app
        a = app.CONTACT_BOOK.add_contact(person("Jana"))["id"]
        i = app.CONTACT_SMART.add_incomplete(person("Kim", "", ""))[0]["id"]
        app.CONTACT_SMART.update(i, name="Kim <3")
        old = app.new_person(first="Altbestand", last="Test")["code"]
        g = app.CONTACT_SMART.add_group({"name": "Nachbarn", "members": [a, i]})["id"]
        cg = app.contact_share_code("group", g)["code"]
        app.update_person(cg, members=[old])
        self.overview([])
        page = self.call("GET", cg)[1]
        self.assertIn("<b>Mitglieder (3):</b> Altbestand Test, Jana Test, Kim &lt;3</p>", page)
        for x in (a, i, old, "jana@example.com"):
            self.assertNotIn(x, page)
        self.assertNotIn("Deine Gruppe", page)
        app.update_person(cg, pw="geheim")
        self.assertNotIn("Jana", self.call("GET", cg)[1])  # erst nach dem Passwort

    def test_all_contacts_group(self):
        app, S, B = self.app, self.app.CONTACT_SMART, self.app.CONTACT_BOOK
        a, b = (B.add_contact(person(n))["id"] for n in ("Olga", "Paul"))
        i = S.add_incomplete(person("Quin", "", ""))[0]["id"]
        ask, no = B.add_contact(person("Rita"), state="open")["id"], B.add_contact(person("Sven"), state="rejected")["id"]
        app.contact_smart_view()
        app.contact_smart_view()
        auto = [g for g in S.groups() if g.get("auto")]
        self.assertEqual(len(auto), 1)  # nur einmal
        g = auto[0]["id"]
        self.assertEqual(auto[0]["name"], "Alle Kontakte")
        self.assertLessEqual({a, b, i}, set(auto[0]["members"]))
        self.assertFalse({ask, no} & set(auto[0]["members"]))
        with open(S.path, encoding="utf-8") as f:
            self.assertEqual([x["members"] for x in json.load(f)["groups"] if x.get("auto")], [[]])
        for bad in ({"members": [a]}, {"rule": None}):
            with self.assertRaises(ValueError):
                S.edit_group(g, bad)
        with self.assertRaises(ValueError):
            S.delete_group(g)
        self.assertEqual(S.edit_group(g, {"name": "Alle", "greet": "Hallo zäme"})["name"], "Alle")
        self.assertNotIn(g, [x["id"] for x in S.face_groups()])
        # ein Link für alle, auch für später angelegte Kontakte; auf der Seite der Gruppe steht kein Name
        ca, cg = app.contact_share_code("contact", a)["code"], app.contact_share_code("group", g)["code"]
        self.assertFalse(app.person_rec(cg).get("members"))
        self.overview([(cg + "-fest", "A1", "Dorffest", {})])
        new = B.add_contact(person("Tina"))["id"]
        cn = app.contact_smart_view()["contacts"][new]["ov"]["url"].rsplit("/", 1)[1]
        for c in (ca, cn):
            self.assertIn(f'/s/{cg}-fest"', self.call("GET", c)[1])
        page = self.call("GET", cg)[1]
        self.assertIn("Dorffest", page)
        for x in ("Mitglieder (", "Olga", "Paul", "Tina"):
            self.assertNotIn(x, page)
        # gesperrt: gehört nicht mehr dazu, danach wieder
        B.disable(a, True)
        self.assertNotIn(a, S.group(g)["members"])
        self.assertNotIn("Dorffest", self.call("GET", ca)[1])
        B.disable(a, False)
        self.assertIn("Dorffest", self.call("GET", ca)[1])
        B.delete_contact(b)
        self.assertNotIn(b, S.group(g)["members"])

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
