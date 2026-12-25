"""Übernahme von «Personen» in Kontakte und Personengruppen: jeder Fall der Prüfliste, Sicherung, zweiter Lauf und danach
derselbe Stand in beiden Ansichten. Eigenes DATA_DIR, Immich durch feste Listen ersetzt."""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))

FACES = [{"id": f"f{i}", "name": n} for i, n in enumerate(("Anna", "Ben Muster", "Cleo", "Dora", ""), 1)]

TMP = tempfile.TemporaryDirectory()


class Case(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if "app" not in sys.modules:
            os.environ.update(DATA_DIR=TMP.name, IMMICH_URL="http://127.0.0.1:9", IMMICH_API_KEY="x")
            os.environ.pop("CONTACTS_DIR", None)
        import app
        cls.app = app
        os.makedirs(app.CONTACT_BOOK.root, exist_ok=True)  # im selben Lauf kann ein anderer Test sein DATA_DIR schon gelöscht haben
        app.fetch_people = lambda *a: FACES
        app.log = lambda *a: None

    def setUp(self):
        app = self.app
        self.codes = {}
        old = app.link_index
        app.link_index = lambda: {c: {"albums": list(a), "slugs": {}} for c, a in self.codes.items()}
        self.addCleanup(setattr, app, "link_index", old)
        links = app.album_links
        app.album_links = lambda *a, **k: [{"slug": sl, "albumId": "id-" + sl, "name": t, "count": 3}
                                           for al in self.codes.values() for t, sl in al]
        self.addCleanup(setattr, app, "album_links", links)
        app._import_links.update(at=0, v=None)
        app.STORE.drop("people")
        self.clean()
        self.addCleanup(self.clean)

    def clean(self):
        app = self.app
        for f in (app.PERSON_FILE, app.RCPT_FILE, app.PIC_FILE, app.PGROUP_FILE, app.CONTACT_SMART.path):
            if os.path.exists(f):
                os.remove(f)
        for c in app.CONTACT_BOOK.contacts():
            app.CONTACT_BOOK.delete_contact(c["id"])
        if os.path.exists(app.CONTACT_SMART.path):
            os.remove(app.CONTACT_SMART.path)

    # ---------- Testdaten ----------
    def person(self, code, name="", albums=1, **p):
        app = self.app
        self.codes[code] = [(f"Album {i}", f"{code}-{i}") for i in range(albums)]
        if name:
            app.save_rcpt({**app.load_rcpt(), code: name})
            if not p.get("group") and "first" not in p:
                p["first"], _, p["last"] = name.partition(" ")
        if p:
            app.save_persons({**app.load_persons(), code: {k: v for k, v in p.items() if v}})
        return code

    def contact(self, first, last="Muster", email=None, **more):
        return self.app.CONTACT_BOOK.add_contact({"first": first, "last": last, **more,
                                                  "email": email or f"{first.lower()}@example.com"})["id"]

    def plan(self, picks=None):
        p = self.app.contact_import_view(picks or {})
        self.assertEqual(self.app.contact_import_count(), p["open"])  # der Hinweis zählt wie die Liste
        return {i["key"]: i for i in p["items"]}

    def take(self, picks=None):
        """Alles übernehmen, was bereit ist, dazu die Wahlen."""
        picks = {**{k: {} for k, i in self.plan(picks).items() if i["ready"] and not i["left"]}, **(picks or {})}
        return self.app.contact_import_apply(picks, "test")

    def owner(self, code):
        return self.app.CONTACT_SMART.owners().get(code)

    def book(self, code):
        return self.app.CONTACT_SMART.person(self.owner(code))


class Persons(Case):
    def test_reads_only(self):
        self.person("aaa111", "Anna Muster", email="anna@example.com")
        before = sorted(os.listdir(self.app.DATA_DIR))
        self.plan()
        self.assertEqual(sorted(os.listdir(self.app.DATA_DIR)), before)
        self.assertEqual(self.app.CONTACT_BOOK.contacts(), [])

    def test_email_matches(self):
        c = self.contact("Anna")
        self.person("aaa111", "Anna Muster", email="Anna@Example.com", phone="079 123 45 67", person="f1", sa="d1")
        it = self.plan()["p:aaa111"]
        self.assertEqual((it["to"], it["hits"], it["fields"], it["ready"]), (f"c:{c}", [{"id": c, "why": "email"}], [], True))
        self.take()
        self.assertEqual(self.owner("aaa111"), c)
        r = self.app.CONTACT_SMART.get(c)
        self.assertEqual((self.book("aaa111")["phone"], r["face"], r["sa"], r["code"]), ("+41791234567", "f1", "d1", "aaa111"))

    def test_different_values_need_a_choice(self):
        c = self.contact("Anna", phone="+41790000000", birth="--05-03")
        self.person("aaa111", "Anna Neu", email="anna@example.com", phone="079 123 45 67", birth="1990-05-03")
        it = self.plan()["p:aaa111"]
        self.assertEqual(([f["f"] for f in it["fields"]], it["ready"], it["missing"]), (["last", "phone"], False, "fields"))
        out = self.app.contact_import_apply({"p:aaa111": {}}, "test")
        self.assertEqual((out["done"], len(out["failed"]), self.owner("aaa111")), ({}, 1, None))
        self.take({"p:aaa111": {"f": {"last": "c", "phone": "aaa111"}}})
        b = self.book("aaa111")
        self.assertEqual((b["id"], b["last"], b["phone"], b["birth"]), (c, "Muster", "+41791234567", "1990-05-03"))
        self.assertEqual(self.app.load_rcpt()["aaa111"], "Anna Muster")  # der gewählte Name gilt überall

    def test_new_contact(self):
        self.person("aaa111", "Anna Muster", email="anna@example.com", birth="1990-05-03")
        self.assertEqual(self.plan()["p:aaa111"]["to"], "new")
        self.take()
        self.assertIn(self.owner("aaa111"), self.app.CONTACT_BOOK.data["contacts"])

    def test_incomplete(self):
        self.person("aaa111", "Anna", first="Anna", greet="", person="f1")
        self.person("bbb222", "Ben Muster")
        self.assertTrue(all(i["incomplete"] for i in self.plan().values()))
        self.take()
        self.assertEqual(self.app.CONTACT_BOOK.contacts(), [])
        self.assertEqual(len(self.app.CONTACT_SMART.load()["incomplete"]), 2)

    def test_invalid_values_go_to_note(self):
        self.person("aaa111", "Anna Muster", email="anna@", phone="abc")
        self.take()
        self.assertEqual(self.book("aaa111")["note"], "E-Mail: anna@ · Telefon: abc")

    def test_same_email_one_person(self):
        self.person("aaa111", "Anna Muster", 1, email="fam@example.com")
        self.person("bbb222", "Anna Muster", 3, email="fam@example.com", phone="079 123 45 67")
        it = self.plan()["p:bbb222"]
        self.assertEqual((it["codes"], it["to"], it["ready"]), (["bbb222", "aaa111"], "", False))
        self.take({"p:bbb222": {"to": "same"}})
        c = self.owner("aaa111")
        self.assertEqual((c, self.app.CONTACT_SMART.get(c)["code"]), (self.owner("bbb222"), "bbb222"))
        self.assertEqual(self.app.contact_smart_view()["contacts"][c]["more"], ["aaa111"])

    def test_same_email_two_people(self):
        self.person("aaa111", "Anna Muster", email="fam@example.com")
        self.person("bbb222", "Ben Muster", email="fam@example.com")
        key = next(iter(self.plan()))
        self.take({key: {"to": "keep:bbb222"}})
        self.assertNotEqual(self.owner("aaa111"), self.owner("bbb222"))
        self.assertEqual((self.book("aaa111")["email"], self.book("bbb222")["email"]), ("", "fam@example.com"))

    def test_same_name_is_only_a_hint(self):
        c = self.contact("Anna")
        self.person("aaa111", "Anna Muster")
        it = self.plan()["p:aaa111"]
        self.assertEqual((it["to"], it["hits"]), ("", [{"id": c, "why": "name"}]))
        self.take({"p:aaa111": {"to": "new"}})
        self.assertNotEqual(self.owner("aaa111"), c)

    def test_contact_with_own_code(self):
        app, c = self.app, self.contact("Anna")
        own = app.contact_share_code("contact", c)["code"]
        self.person("aaa111", "Anna Muster", email="anna@example.com", off={"since": "2026-01-01", "links": []}, pw="geheim")
        self.assertEqual([x["code"] for x in app.contact_import_view({})["contacts"][0]["codes"]], [own])
        self.take()
        self.assertEqual((app.CONTACT_SMART.get(c)["code"], self.owner("aaa111"), self.owner(own)), (own, c, c))
        self.assertEqual({k: app.person_rec("aaa111").get(k) for k in ("off", "pw")}, {"off": {"since": "2026-01-01", "links": []}, "pw": "geheim"})
        self.assertIn("aaa111", app.known_codes())

    def test_codes_of_contacts_are_no_people(self):
        """Beim Teilen angelegte Codes gehören dem Kontakt oder der Gruppe und erscheinen nie als Person."""
        app, c = self.app, self.contact("Anna")
        g = app.CONTACT_SMART.add_group({"name": "Clique", "members": [c]})["id"]
        app.contact_share_code("contact", c), app.contact_share_code("group", g)
        self.assertEqual((self.plan(), app.contact_import_view({})["open"]), ({}, 0))

    def test_both_overviews_stay(self):
        """Mensch mit altem Code und eigenem Code des Kontakts: Die Liste zeigt beide, danach öffnen beide Adressen."""
        app, c = self.app, self.contact("Anna")
        own = app.contact_share_code("contact", c)["code"]
        self.codes[own] = [("Neu", own + "-neu")]
        self.person("aaa111", "Anna Muster", 2)  # nur gleicher Name: nichts vorgewählt, aber beide sichtbar
        v = app.contact_import_view({})
        it = v["items"][0]
        self.assertEqual(([i["key"] for i in v["items"]], it["to"], it["hits"][0]["id"], it["rows"][0]["albums"]), (["p:aaa111"], "", c, 2))
        self.assertEqual(v["contacts"][0]["codes"], [{"code": own, "albums": 1}])
        self.take({"p:aaa111": {"to": f"c:{c}"}})
        for code, n in ((own, 1), ("aaa111", 2)):
            self.assertEqual((app.ov_code(code), len(app.code_albums(code)["albums"]), self.owner(code)), ((code, False), n, c))
        self.assertEqual(app.contact_smart_view()["contacts"][c]["more"], ["aaa111"])
        self.assertEqual(self.plan(), {})

    def test_link_before_first_share_stays(self):
        """Die Übersicht hat schon vor dem ersten Teilen eine Adresse. Bringt die Übernahme einen Code, führt sie dorthin."""
        app, c = self.app, self.contact("Anna")
        app.contact_smart_view()
        early = app.CONTACT_SMART.get(c)["spare"]
        self.assertEqual(app.ov_code(early), (early, False))
        self.person("aaa111", "Anna Muster", email="anna@example.com")
        self.take()
        self.assertEqual(app.ov_code(early), ("aaa111", False))
        app.contact_access("contact", c, {"what": "overview", "do": "new"})
        self.assertEqual(app.ov_code(early), ("aaa111", True))  # «Neuer Link» ersetzt auch diese Adresse
        self.assertEqual(app.ov_code("aaa111"), ("aaa111", True))

    def test_old_code(self):
        c = self.contact("Anna", phone="+41790000000")
        self.person("alt001"), self.person("alt002")
        p = self.plan()
        self.assertEqual({(i["kind"], i["to"]) for i in p.values()}, {("code", "leave")})
        self.take({"p:alt001": {}, "p:alt002": {"to": f"c:{c}"}})
        self.assertEqual((self.owner("alt001"), self.owner("alt002"), self.book("alt002")["phone"]), (None, c, "+41790000000"))
        self.assertEqual(self.book("alt002")["first"], "Anna")
        p = self.app.contact_import_view({})
        self.assertEqual((p["open"], [i["left"] for i in p["items"]]), (0, [True]))
        self.take({"p:alt001": {"to": "new"}})  # später doch noch
        self.assertTrue(self.owner("alt001"))


class Groups(Case):
    def test_group(self):
        app = self.app
        self.person("aaa111", "Anna Muster"), self.person("bbb222", "Ben Muster")
        self.person("ggg999", "Clique", group=True, members=["aaa111", "bbb222"], greet="Hoi")
        app.save_pics({"ggg999": {"asset": "a1"}})
        self.app.contact_import_apply({"p:aaa111": {}, "g:ggg999": {}}, "test")
        g = app.CONTACT_SMART.group(self.owner("ggg999"))
        self.assertEqual((g["name"], g["greet"], g["pic"], g["members"]), ("Clique", "Hoi", {"asset": "a1"}, [self.owner("aaa111")]))
        self.assertEqual(app.person_rec("ggg999")["members"], ["aaa111", "bbb222"])  # Ben fehlt noch bei Kontakten, nicht hier
        self.take()
        self.assertEqual(len(app.CONTACT_SMART.group(g["id"])["members"]), 2)

    def test_same_name(self):
        g = self.app.CONTACT_SMART.add_group({"name": "Clique", "members": []})["id"]
        self.person("ggg999", "Clique", group=True)
        self.assertEqual(self.plan()["g:ggg999"]["to"], "")
        self.take({"g:ggg999": {"to": f"g:{g}"}})
        self.assertEqual(self.owner("ggg999"), g)

    def test_albums_counted_like_people(self):
        """Links mit der Adresse <Code>-… zählen mit, dasselbe Album nur einmal, deaktivierte aus den gesperrten Links."""
        app = self.app
        self.person("aaa111", "Anna Muster", email="anna@example.com")
        self.person("bbb222", "Ben Muster", email="ben@example.com", off={"since": "2026-01-01", "links": [{"slug": "bbb222-x", "aid": "z"}, {"slug": "bbb222-foto"}]})
        links = app.album_links()
        app.album_links = lambda *a, **k: links + [{"slug": "aaa111-neu", "albumId": "n", "name": "Neu", "count": 1},
                                                   {"slug": "aaa111-neu2", "albumId": "n", "name": "Neu", "count": 1}]
        rows = {c: i["rows"][0]["albums"] for i in self.plan().values() if i["kind"] == "person" for c in i["codes"]}
        self.assertEqual(rows, {"aaa111": 2, "bbb222": 1})

    def test_face_group(self):
        app = self.app
        self.person("aaa111", "Anna Muster", person="f1")
        b = self.contact("Ben")
        rule = {"op": "and", "items": [{"person": "f1"}, {"op": "or", "items": [{"person": "f2"}, {"person": "f3"}]}]}
        gid = app.pgroup_create({"label": "G" * 100, "rule": rule})["id"]
        before, tree = app.pgroups_internal(), app.expand_pgroups({"pgroup": gid})
        self.assertEqual(self.app.contact_import_apply({"f:" + gid: {}}, "test")["done"], {})  # Anna und Ben offen
        self.take({"f:" + gid: {"f": {"f2": f"c:{b}"}}})
        self.assertEqual(app.pgroups_internal(), before)
        self.assertEqual(app.expand_pgroups({"pgroup": gid}), tree)
        self.assertEqual((app.CONTACT_SMART.get(b)["face"], app.CONTACT_SMART.get(self.owner("aaa111"))["face"]), ("f2", "f1"))
        self.assertEqual(app.CONTACT_SMART.group(gid)["id"], gid)
        app.pgroup_update(gid, {"label": "Neu"})
        self.assertEqual((app.CONTACT_SMART.group(gid)["name"], len(app.all_pgroups())), ("Neu", 1))
        with self.assertRaises(ValueError):
            app.pgroup_update(gid, {"rule": {"op": "or", "items": [{"person": "f4"}]}})
        app.pgroup_delete(gid)
        self.assertEqual((app.all_pgroups(), app.CONTACT_SMART.groups()), ([], []))

    def test_face_without_name(self):
        gid = self.app.pgroup_create({"label": "X", "rule": {"op": "or", "items": [{"person": "f5"}]}})["id"]
        self.assertEqual(self.plan()["f:" + gid]["missing"], "faces")


class AsGroup(Case):
    """Jede Person kann als Personengruppe kommen, mit allen geteilten Alben."""
    def test_person(self):
        app = self.app
        self.person("aaa111", "Anna Muster", 3, email="anna@example.com", phone="0791234567", person="f1", sa="d1", pw="x",
                    rel={"bbb222": "freund"})
        self.person("bbb222", "Ben Muster", email="ben@example.com")
        app.save_pics({"aaa111": {"asset": "a1"}})
        it = self.plan()["p:aaa111"]
        self.assertEqual((it["to"], it["guess"], "group" in it["options"], it["group_drops"]), ("new", False, True, ["mail", "face"]))
        rel = self.plan({"p:aaa111": {"to": "group"}})["r:aaa111|bbb222"]
        self.assertEqual((rel["bad"], rel["to"], rel["missing"]), (["Anna Muster"], "", "to"))
        out = self.take({"p:aaa111": {"to": "group"}, "r:aaa111|bbb222": {"to": "skip"}})
        self.assertEqual((out["done"], out["failed"]), ({"group": 1, "person": 1, "left": 1}, []))
        g, p = app.CONTACT_SMART.group(self.owner("aaa111")), app.load_persons()["aaa111"]
        self.assertEqual((g["name"], g["code"], g["pic"], g["members"]), ("Anna Muster", "aaa111", {"asset": "a1"}, []))
        self.assertEqual((p["group"], p["pw"], p["email"], p["phone"], p["person"], "sa" in p),
                         (True, "x", "anna@example.com", "0791234567", "", False))
        self.assertEqual((app.load_rcpt()["aaa111"], app.load_pics()["aaa111"], len(app.known_codes()["aaa111"]["albums"])),
                         ("Anna Muster", {"asset": "a1"}, 3))
        self.assertEqual([c["first"] for c in app.CONTACT_SMART.people()], ["Ben"])
        self.assertEqual(self.plan(), {})
        c = self.contact("Cleo")
        app.CONTACT_SMART.set_face(c, "f1")  # das Gesicht ist wieder frei

    def test_old_code_and_cluster(self):
        self.person("alt001")
        self.person("bbb222", "Ben Muster", 1, email="ben@example.com"), self.person("ccc333", "Benno Muster", 2, email="ben@example.com", greet="Hoi")
        p = self.plan()
        self.assertEqual((p["p:alt001"]["to"], p["p:ccc333"]["to"], p["p:ccc333"]["codes"]), ("leave", "", ["ccc333", "bbb222"]))
        out = self.take({"p:alt001": {"to": "group"}, "p:ccc333": {"to": "group"}})
        self.assertEqual((out["done"], out["failed"]), ({"group": 2}, []))
        g = self.app.CONTACT_SMART.group(self.owner("ccc333"))
        self.assertEqual((g["name"], g["code"], g["greet"], self.owner("bbb222")), ("Benno Muster", "ccc333", "Hoi", g["id"]))
        self.assertTrue(self.app.load_persons()["bbb222"]["group"] and self.owner("alt001"))
        self.assertEqual(self.plan(), {})

    def test_member_leaves_its_group(self):
        app = self.app
        self.person("aaa111", "Anna Muster"), self.person("bbb222", "Ben Muster")
        self.person("ggg999", "Clique", group=True, members=["aaa111", "bbb222"])
        self.person("hhh000", "Rest", group=True, members=["aaa111"])  # noch nicht übernommen
        self.app.contact_import_apply({"g:ggg999": {}, "p:bbb222": {}}, "test")
        self.assertEqual(self.plan()["p:aaa111"]["group_drops"], ["member"])
        self.take({"p:aaa111": {"to": "group"}})
        self.assertEqual((app.person_rec("ggg999")["members"], app.CONTACT_SMART.group(self.owner("ggg999"))["members"]),
                         (["bbb222"], [self.owner("bbb222")]))
        self.assertNotIn("members", app.load_persons()["hhh000"])

    def test_face_of_a_group_is_free(self):
        gid = self.app.pgroup_create({"label": "X", "rule": {"op": "or", "items": [{"person": "f1"}]}})["id"]
        self.person("aaa111", "Anna Muster", person="f1")
        self.assertEqual(self.plan()["f:" + gid]["faces"][0]["with"], "aaa111")
        self.assertEqual(self.plan({"p:aaa111": {"to": "group"}})["f:" + gid]["faces"][0]["pick"], "new")
        self.assertEqual(self.take({"p:aaa111": {"to": "group"}, "f:" + gid: {}})["failed"], [])


class Speed(Case):
    def test_count_in_every_state(self):
        app = self.app
        self.person("alt001"), self.person("alt002")
        self.person("aaa111", "Anna Muster", email="a@example.com", person="f1", rel={"bbb222": "freund", "weg000": "freund", "ggg999": "freund"})
        self.person("bbb222", "Ben Muster", email="b@example.com", rel={"aaa111": "verwandt"})
        self.person("ccc333", "Cleo Muster", email="b@example.com", person="f3"), self.person("ddd444", "Dora Muster", person="f3")
        self.person("eee555", "Eva Muster", email="a@example.com")
        self.person("ggg999", "Clique", group=True, members=["aaa111"]), self.person("hhh000", "Rest", group=True)
        app.pgroup_create({"label": "X", "rule": {"op": "or", "items": [{"person": "f4"}]}})
        p = self.plan()  # vergleicht die Zahl
        self.assertEqual(p["p:bbb222"]["codes"], ["bbb222", "ccc333", "ddd444"])  # über E-Mail und Gesicht verkettet
        self.assertEqual(len(p), 2 + 2 + 2 + 1 + 2)
        for pick in ({"p:alt001": {"to": "leave"}}, {"p:bbb222": {"to": "leave"}}, {"g:hhh000": {"to": "leave"}}, {"p:aaa111": {"to": "group"}},
                     {"g:ggg999": {}}, {"r:aaa111|ggg999": {"to": "skip"}}, {"p:alt002": {"to": "new"}}):
            n = app.contact_import_count()
            app.contact_import_apply(pick, "test")
            self.plan()
            self.assertEqual(app.contact_import_count(), n - 1, pick)

    def test_immich_only_for_the_list(self):
        app, asked = self.app, []
        self.person("aaa111", "Anna Muster", person="f1")
        links, faces = app.album_links, app.pgroup_names
        self.addCleanup(setattr, app, "pgroup_names", faces)
        app.album_links = lambda *a, **k: asked.append("links") or links()
        app.pgroup_names = lambda: asked.append("faces") or faces()
        app.contact_import_count()
        self.assertEqual(asked, [])
        app.contact_import_view({}, opened=True), app.contact_import_view({"p:aaa111": {"to": "group"}})
        self.assertEqual(asked, ["links"])  # die Namen der Gesichter kommen aus dem Speicher
        app.contact_import_apply({"p:aaa111": {}}, "test")
        self.assertEqual(sorted(asked), ["faces", "links"])  # die Übernahme liest die Gesichter frisch

    def test_open_shows_new_albums(self):
        """Vorgewärmt durch den Hinweis, danach ein Album geteilt: beim Öffnen zählt es mit."""
        self.person("aaa111", "Anna Muster", 1)
        self.app.import_warm().join()
        self.codes["aaa111"].append(("Neu", "aaa111-neu"))
        self.app.link_index = lambda: {"aaa111": {"albums": [], "slugs": {}}}  # nur über Immich sichtbar
        self.assertEqual(self.app.contact_import_view({})["items"][0]["rows"][0]["albums"], 1)
        self.assertEqual(self.app.contact_import_view({}, opened=True)["items"][0]["rows"][0]["albums"], 2)

    def test_failure_is_not_kept(self):
        app = self.app
        faces = app.names_shown
        self.addCleanup(setattr, app, "names_shown", faces)
        app.names_shown = lambda: None
        self.assertFalse(app.contact_import_view({})["faces_ok"])
        app.names_shown = faces
        self.assertTrue(app.contact_import_view({})["faces_ok"])


class Rels(Case):
    def test_rel(self):
        app = self.app
        self.person("aaa111", "Anna Muster", rel={"bbb222": "kind"}), self.person("bbb222", "Ben Muster", rel={"aaa111": "eltern"})
        self.take()
        a, b = self.owner("aaa111"), self.owner("bbb222")
        self.assertEqual((app.CONTACT_SMART.get(a)["rel"], app.CONTACT_SMART.get(b)["rel"]), ({b: "kind"}, {a: "eltern"}))

    def test_waits(self):
        self.person("aaa111", "Anna Muster", rel={"bbb222": "freund"}), self.person("bbb222", "Ben Muster")
        self.contact("Ben")
        it = self.plan()["r:aaa111|bbb222"]
        self.assertEqual((it["ready"], it["wait"]), (False, ["Ben Muster"]))

    def test_group_and_conflict(self):
        app = self.app
        self.person("ggg999", "Clique", group=True)
        self.person("aaa111", "Anna Muster", rel={"ggg999": "freund", "bbb222": "freund"})
        self.person("bbb222", "Ben Muster", rel={"aaa111": "verwandt"})
        p = self.plan()
        self.assertEqual((p["r:aaa111|ggg999"]["to"], p["r:aaa111|bbb222"]["to"]), ("", ""))
        self.take({"r:aaa111|ggg999": {"to": "skip"}, "r:aaa111|bbb222": {"to": "k:verwandt"}})
        self.assertEqual(app.CONTACT_SMART.get(self.owner("aaa111"))["rel"], {self.owner("bbb222"): "verwandt"})
        self.assertEqual(app.load_persons()["aaa111"]["rel"], {"ggg999": "freund", "bbb222": "verwandt"})
        self.assertEqual(app.contact_import_view({})["open"], 0)


class OtherInstalls(Case):
    """Installationen, die anders aussehen: ohne Personen, ohne alte Codes, mehrere Personen-Gruppen, ohne andere Marken."""
    def test_nothing_to_do(self):
        app = self.app
        v = app.contact_import_view({})
        self.assertEqual((v["open"], v["items"]), (0, []))
        with self.assertRaises(ValueError):
            app.contact_import_apply({}, "test")
        self.assertFalse(os.path.exists(app.PERSON_FILE))

    def test_only_contacts(self):
        self.contact("Anna")
        self.app.contact_smart_view()
        self.assertEqual(self.app.contact_import_view({})["open"], 0)

    def test_people_without_old_codes_or_groups(self):
        self.person("aaa111", "Anna Muster", email="anna@example.com")
        self.assertEqual({i["kind"] for i in self.plan().values()}, {"person"})
        out = self.take()
        self.assertEqual((out["done"], out["failed"], self.app.contact_import_view({})["open"]), ({"person": 1}, [], 0))

    def test_codes_with_only_a_name(self):
        """Nie Stammdaten gepflegt: Der Name kommt aus dem Anzeigenamen."""
        self.person("aaa111")
        self.app.save_rcpt({"aaa111": "Anna Muster"})
        self.take()
        self.assertEqual((self.book("aaa111")["first"], self.book("aaa111")["last"]), ("Anna", "Muster"))

    def test_several_face_groups(self):
        app = self.app
        ids = [app.pgroup_create({"label": n, "rule": {"op": "or", "items": [{"person": f} for f in fs]}})["id"]
               for n, fs in (("Eins", ("f1", "f2")), ("Zwei", ("f2", "f3")))]
        before = app.pgroups_internal()
        out = self.take()
        self.assertEqual((out["done"], out["failed"]), ({"faces": 2}, []))
        self.assertEqual(({g["id"] for g in app.CONTACT_SMART.groups()}, len(app.CONTACT_SMART.people())), (set(ids), 3))  # f2 nur einmal
        self.assertEqual((app.pgroups_internal(), app.contact_import_view({})["open"]), (before, 0))

    def test_without_immich(self):
        app = self.app
        self.person("aaa111", "Anna Muster", email="anna@example.com", person="f1")

        def gone(*a, **k):
            raise OSError("weg")
        for n in ("fetch_people", "album_links"):
            self.addCleanup(setattr, app, n, getattr(app, n))
            setattr(app, n, gone)
        v = app.contact_import_view({})
        self.assertEqual((v["faces_ok"], v["open"]), (False, 1))
        self.assertEqual(self.take()["done"], {"person": 1})


class After(Case):
    def setUp(self):
        super().setUp()
        self.person("aaa111", "Anna Muster", 2, email="anna@example.com", person="f1", rel={"bbb222": "partner"}, pw="x")
        self.person("bbb222", "Ben Muster", rel={"aaa111": "partner"})
        self.person("ggg999", "Clique", group=True, members=["aaa111", "bbb222"])
        self.person("alt001")

    def test_same_state_and_second_run(self):
        app = self.app

        def norm(d):
            return {c: {k: v for k, v in r.items() if k != "contact" and v} for c, r in d.items() if any(r.values())}
        before = norm(app.load_persons()), app.load_rcpt(), app.connect_people()
        out = self.take()
        self.assertEqual((out["done"], out["failed"]), ({"person": 2, "left": 1, "group": 1, "rel": 1}, []))
        self.assertEqual((norm(app.load_persons()), app.load_rcpt(), app.connect_people()), before)
        path = os.path.join(app.DATA_DIR, out["backup"])
        with open(os.path.join(path, os.path.basename(app.PERSON_FILE)), encoding="utf-8") as f:
            self.assertEqual(norm(json.load(f)), before[0])
        self.assertTrue(os.path.isdir(os.path.join(path, "contacts")))
        state = json.dumps(app.CONTACT_SMART.load(), sort_keys=True), app.CONTACT_BOOK.contacts()
        self.assertEqual(app.contact_import_view({})["open"], 0)
        keys = {k: {} for k in ("p:aaa111", "p:bbb222", "g:ggg999", "r:aaa111|bbb222")}
        self.assertEqual(app.contact_import_apply(keys, "test")["done"], {})
        self.assertEqual((json.dumps(app.CONTACT_SMART.load(), sort_keys=True), app.CONTACT_BOOK.contacts()), state)

    def test_no_backup_no_import(self):
        def fail():
            raise OSError("voll")
        old, self.app.contact_backup = self.app.contact_backup, fail
        self.addCleanup(setattr, self.app, "contact_backup", old)
        with self.assertRaises(OSError):
            self.take()
        self.assertEqual(self.app.CONTACT_SMART.owners(), {})

    def test_old_dialogs_change_the_contact(self):
        app = self.app
        self.take()
        a, b, g = (self.owner(c) for c in ("aaa111", "bbb222", "ggg999"))
        app.person_set("aaa111", {"phone": "079 123 45 67"})
        app.person_set("aaa111", {"last": "Neu"})
        self.assertEqual((self.book("aaa111")["phone"], self.book("aaa111")["last"]), ("+41791234567", "Neu"))
        app.person_rel("aaa111", {"bbb222": "freund"})
        self.assertEqual(app.CONTACT_SMART.get(b)["rel"], {a: "freund"})
        app.person_members("ggg999", ["bbb222"])
        self.assertEqual(app.CONTACT_SMART.group(g)["members"], [b])
        app.person_set("bbb222", {"email": "ben@example.com"})  # jetzt vollständig: neue ID im Adressbuch
        b = self.owner("bbb222")
        self.assertIn(b, app.CONTACT_BOOK.data["contacts"])
        self.assertEqual((app.CONTACT_SMART.group(g)["members"], app.CONTACT_SMART.get(a)["rel"]), ([b], {b: "freund"}))
        with self.assertRaises(ValueError):
            app.person_set("bbb222", {"email": "anna@example.com"})
        self.assertEqual(app.person_rec("bbb222")["email"], "ben@example.com")

    def test_contact_changes_the_old_view(self):
        app = self.app
        self.take()
        a, b, g = (self.owner(c) for c in ("aaa111", "bbb222", "ggg999"))
        app.CONTACT_BOOK.edit_contact(a, {"first": "Anni", "last": "Muster", "email": "anni@example.com"})
        app.CONTACT_SMART.set_rel(a, {})
        app.contact_mirror(a)
        p = app.load_persons()
        self.assertEqual((p["aaa111"]["first"], p["aaa111"]["email"], p["aaa111"]["pw"]), ("Anni", "anni@example.com", "x"))
        self.assertFalse(p["aaa111"].get("rel") or p["bbb222"].get("rel"))
        app.CONTACT_SMART.edit_group(g, {"members": [a]})
        app.contact_mirror_group(g)
        self.assertEqual(app.person_rec("ggg999")["members"], ["aaa111"])
        app.CONTACT_BOOK.delete_contact(a)
        self.assertIn("aaa111", app.known_codes())
        self.assertEqual(app.contact_import_view({})["open"], 0)  # gelöscht: nicht von selbst wieder anbieten


if __name__ == "__main__":
    unittest.main()
