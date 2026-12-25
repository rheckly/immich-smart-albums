"""Personen pro Abgleichlauf und geteilte Links aus dem Speicher (app.py) ohne Immich. Erfundene Daten."""
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
TMP = tempfile.TemporaryDirectory()
os.environ.update(DATA_DIR=TMP.name, IMMICH_URL="http://127.0.0.1:9", IMMICH_API_KEY="x")

import app  # noqa: E402

AL = ["aaaaaaaa-0000-4000-8000-00000000000%d" % i for i in range(4)]
L1, L2 = "11111111-0000-4000-8000-000000000001", "11111111-0000-4000-8000-000000000002"


class Immich:
    """Personen, Alben, Suche nach Personen (any/all) und Links; hook(method, path) läuft vor jeder Antwort."""
    def __init__(self):
        self.people = {"p-anna": "Anna", "p-ben": "Ben"}
        self.photos = {"p-anna": {"a1", "a2"}, "p-ben": {"b1"}}
        self.albums = {a: set() for a in AL}
        self.links, self.calls, self.hook = {}, [], None
        self.info, self.shared = {}, {}  # Name und Anzahl eigener Alben; mit mir geteilte Alben
        self.hidden, self.users, self.per_page = set(), {"u-ich": "Ich", "u-eva": "Eva"}, 500

    def __call__(self, method, path, body=None, raw=False, key=None):
        self.calls.append(f"{method} {path.split('?')[0]}")
        if self.hook:
            self.hook(method, path)
        base = path.split("?")[0]
        if base == "/people":
            q = dict(x.split("=") for x in path.partition("?")[2].split("&"))
            rows = [{"id": i, "name": n, "isHidden": i in self.hidden} for i, n in self.people.items()
                    if q["withHidden"] == "true" or i not in self.hidden]
            a = (int(q["page"]) - 1) * self.per_page
            return {"people": rows[a:a + self.per_page], "hasNextPage": len(rows) > a + self.per_page}
        if base.startswith("/people/"):
            pid = base.split("/")[2]
            if method == "PUT":
                self.people[pid] = body["name"]
                return {}
            return {"assets": len(self.photos.get(pid, ()))}
        if base.startswith("/users"):
            rows = [{"id": i, "name": n, "email": f"{i}@example.test"} for i, n in self.users.items()]
            return rows[0] if base == "/users/me" else rows
        if base == "/search/metadata":
            f = body["filter"].get("personIds", {})
            sets = [self.photos.get(p, set()) if p in self.people else set() for p in f.get("any") or f.get("all") or []]
            ids = set().union(*sets) if f.get("any") else set.intersection(*sets) if sets else set()
            return {"assets": {"items": [{"id": i} for i in sorted(ids)], "nextCursor": None}}
        if base == "/shared-links":
            if method == "POST":
                self.links[body["id"]] = dict(body)
                return dict(body)
            return [dict(x) for x in self.links.values()]
        if base.startswith("/shared-links/"):
            lid = base.split("/")[2]
            if method == "PATCH":
                self.links[lid].update(body)
            return dict(self.links[lid])
        if base.endswith("/assets"):
            a = self.albums[base.split("/")[2]]
            a.update(body["ids"]) if method == "PUT" else a.difference_update(body["ids"])
            return []
        if base == "/albums":
            if method == "POST":
                self.albums[body["id"]], self.info[body["id"]] = set(), (body["albumName"], 0)
                return self.album(body["id"])
            return [dict(x) for x in self.shared.values()] if "shared=true" in path else [self.album(a) for a in self.albums]
        if base.startswith("/albums/"):
            aid = base.split("/")[2]
            if "?" in path:
                raise app.ImmichError("Validation failed", 400)
            if method == "DELETE":
                del self.albums[aid]
                return {}
            if aid not in self.albums and aid not in self.shared:
                raise app.ImmichError("Not found or no album.read access", 400)
            if method == "PATCH":
                self.info[aid] = (body["albumName"], self.album(aid)["assetCount"])
            return dict(self.shared[aid]) if aid in self.shared else self.album(aid)
        raise AssertionError(f"unerwartet: {method} {path}")

    def album(self, a):
        name, n = self.info.get(a, ("X", 1))
        return {"id": a, "albumName": name, "assetCount": n, "albumThumbnailAssetId": "t-" + a[-1], "startDate": "2020-01-01",
                "albumUsers": [{"role": "owner", "user": {"id": "u-ich", "name": "Ich", "email": "ich@example.test"}}]}

    def count(self, call):
        return self.calls.count(call)


class Base(unittest.TestCase):
    def setUp(self):
        self.im = Immich()
        for p in (mock.patch.object(app, "_immich_api", self.im), mock.patch.object(app, "log", lambda *a: None),
                  mock.patch.object(app, "album_ids", lambda a: set(self.im.albums[a])),
                  mock.patch.object(app, "apply_cover", lambda *a: "")):
            p.start()
            self.addCleanup(p.stop)


class Run(Base):
    def defs(self, *people):
        app.save_defs([{"id": f"d{i}", "name": f"Album {i}", "albumId": AL[i], "people": p, "peopleNames": p, "logic": "OR",
                        "exclude": [], "mode": "exact"} for i, p in enumerate(people)])

    def test_once_per_run(self):
        self.defs(["p-anna"], ["p-ben"], ["p-anna", "p-ben"])
        r = app.job_sync()
        self.assertEqual(r["errors"], [])
        self.assertEqual(self.im.count("GET /people"), 1)
        self.assertEqual(self.im.albums[AL[2]], {"a1", "a2", "b1"})

    def test_new_person_during_run(self):
        """Während des Laufs angelegt: gilt nicht als gelöscht, «Exakt» verliert keine Fotos."""
        self.defs(["p-anna"], ["p-ben", "p-neu"])
        self.im.albums[AL[1]] = {"b1", "n1"}

        def hook(method, path):
            if path == f"/albums/{AL[1]}":
                self.im.people["p-neu"], self.im.photos["p-neu"] = "Neu", {"n1"}
        self.im.hook = hook
        self.assertEqual(app.job_sync()["errors"], [])
        self.assertEqual(self.im.albums[AL[1]], {"b1", "n1"})
        self.assertEqual(self.im.count("GET /people"), 2)

    def test_deleted_person_during_run(self):
        """Während des Laufs gelöscht: vor dem Entfernen fällt es auf, das Album bleibt."""
        self.defs(["p-anna"], ["p-anna", "p-ben"])
        self.im.albums[AL[1]] = {"a1", "a2", "b1"}
        self.im.hook = lambda m, path: self.im.people.pop("p-ben", None) if path == f"/albums/{AL[1]}" else None
        r = app.job_sync()
        self.assertEqual(len(r["errors"]), 1)
        self.assertIn("nicht mehr in Immich", r["errors"][0])
        self.assertEqual(self.im.albums[AL[1]], {"a1", "a2", "b1"})

    def test_missing_person_stops(self):
        self.defs(["p-anna"], ["p-anna", "p-weg"])
        self.im.albums[AL[1]] = {"a1", "w1"}
        self.assertEqual(len(app.job_sync()["errors"]), 1)
        self.assertEqual(self.im.albums[AL[1]], {"a1", "w1"})

    def test_removes_after_check(self):
        self.defs(["p-anna"], ["p-ben"])
        self.im.albums[AL[1]] = {"b1", "x9"}
        self.assertEqual(app.job_sync()["errors"], [])
        self.assertEqual(self.im.albums[AL[1]], {"b1"})
        self.assertEqual(self.im.count("GET /people"), 2)

    def test_old_list_again(self):
        p = app.RunPeople()
        p.get(["p-anna"])
        p.get(["p-ben"])
        self.assertEqual(self.im.count("GET /people"), 1)
        p.at -= p.MAX + 1
        p.get(["p-ben"])
        self.assertEqual(self.im.count("GET /people"), 2)


class People(Base):
    """Personen-Speicher: Ansichten lesen den Stand, Prüfungen fragen Immich."""
    def setUp(self):
        super().setUp()
        self.fresh()

    def fresh(self):
        app.STORE.drop("people")
        app._people_named.update(n=0, hist={})
        app._people_force["counts"] = False

    def down(self, *a):
        raise app.ImmichError("weg", 502)

    def names(self):
        return [p["name"] for p in app.people_shown()]

    def test_first_start_then_store(self):
        self.im.hidden.add("p-ben")
        self.assertEqual(self.names(), ["Anna"])  # ganz ohne Stand einmal direkt
        self.assertEqual(app.names_shown(), {"p-anna": "Anna", "p-ben": "Ben"})
        self.assertEqual(app.counts_shown(), {})
        self.assertEqual([u["name"] for u in app.list_users()], ["Eva"])
        self.assertEqual([u.get("owner") for u in app.list_users(True)], [True, None])
        self.assertEqual(self.im.count("GET /people"), 1)

    def test_first_start_loads_once(self):
        ts = [threading.Thread(target=app.people_shown) for _ in range(6)]
        [t.start() for t in ts], [t.join() for t in ts]
        self.assertEqual(self.im.count("GET /people"), 1)

    def test_restart_and_immich_gone(self):
        self.assertEqual(app.job_people()["errors"], [])
        self.im.hook, self.im.calls = self.down, []
        app.STORE._mem.clear()  # wie nach einem Neustart
        self.assertEqual(self.names(), ["Anna", "Ben"])
        self.assertEqual(app.counts_shown(), {"p-anna": 2, "p-ben": 1})
        self.assertEqual(self.im.calls, [])
        self.assertEqual(len(app.job_people()["errors"]), 1)
        self.assertEqual(self.names(), ["Anna", "Ben"])
        self.assertTrue(app.store_state("people")["stale"])

    def test_no_store_and_immich_gone(self):
        self.im.hook = self.down
        self.assertIsNone(app.names_shown())
        self.assertRaises(app.ImmichError, app.people_shown)

    def test_broken_page_keeps_old_list(self):
        self.im.per_page = 1
        app.job_people()
        self.im.people["p-cara"] = "Cara"
        self.im.hook = lambda m, path: self.down() if "page=2" in path else None
        self.assertEqual(len(app.job_people()["errors"]), 1)
        self.assertEqual(self.names(), ["Anna", "Ben"])

    def test_users_missing_keep_old(self):
        app.job_people()
        self.im.people["p-cara"] = "Cara"
        self.im.hook = lambda m, path: self.down() if path == "/users" else None
        self.assertEqual(len(app.job_people()["errors"]), 1)
        self.assertEqual(self.names(), ["Anna", "Ben", "Cara"])
        self.assertEqual([u["name"] for u in app.list_users()], ["Eva"])

    def test_counts(self):
        app.job_people()
        stat = "GET /people/p-anna/statistics"
        self.im.photos["p-anna"].add("a3")
        self.im.people["p-cara"], self.im.photos["p-cara"] = "Cara", {"c1"}
        app.job_people()  # nur die neue Person
        self.assertEqual((self.im.count(stat), app.counts_shown()), (1, {"p-anna": 2, "p-ben": 1, "p-cara": 1}))
        app._people_force["counts"] = True
        self.im.hook = lambda m, path: self.down() if "p-ben/" in path else None
        self.im.photos["p-ben"].add("b2")
        self.assertEqual(app.job_people()["errors"], [])
        self.assertEqual(app.counts_shown(), {"p-anna": 3, "p-ben": 1, "p-cara": 1})  # Ben behält die alte Zahl
        self.im.hook = None
        app.STORE.update("people", lambda d: dict(d, countsAt="2020-01-01T00:00:00Z"))
        app.job_people()
        self.assertEqual(app.counts_shown()["p-ben"], 2)

    def test_deleted_person_goes(self):
        app.job_people()
        del self.im.people["p-ben"]
        app.job_people()
        self.assertEqual((self.names(), app.counts_shown()), (["Anna"], {"p-anna": 2}))

    def test_rename(self):
        app.job_people()
        self.im.calls = []
        app.api("PUT", "/people/p-ben", {"name": "Benno"})
        self.assertEqual(self.names(), ["Anna", "Benno"])
        self.assertEqual(self.im.calls, ["PUT /people/p-ben"])

    def test_rename_during_run(self):
        """Umbenannt, nachdem der Lauf die Liste gelesen hat: der neue Name bleibt."""
        app.job_people()

        def hook(method, path):
            if path == "/users":
                self.im.hook = None
                app.api("PUT", "/people/p-ben", {"name": "Benno"})
        self.im.hook = hook
        app.job_people()
        self.assertEqual(self.names(), ["Anna", "Benno"])
        self.im.people["p-ben"] = "In Immich geändert"
        app.job_people()  # danach gilt wieder Immich
        self.assertEqual(self.names(), ["Anna", "In Immich geändert"])

    def test_checks_ask_immich(self):
        """Der Speicher kennt Ben noch, Immich nicht mehr: Verknüpfen und Bild wählen lehnen ab."""
        app.job_people()
        del self.im.people["p-ben"]
        with mock.patch.object(app.JOBS, "run_now") as run:
            self.assertRaises(ValueError, app.contact_face, "c1", "p-ben")
            self.assertRaises(ValueError, app.contact_pic, {"person": "p-ben"})
        run.assert_called_with("people", "Person fehlt")
        self.im.people["p-neu"] = "Neu"
        self.assertEqual(app.contact_pic({"person": "p-neu"}), {"person": "p-neu"})


class Links(Base):
    def setUp(self):
        super().setUp()
        app.STORE.drop("immich")
        app._link_dirty.update(ids=set(), full=False, n=0, hist={}, fulln=0)
        for i in (L1, L2):
            self.im.links[i] = {"id": i, "key": "k", "slug": "s" + i[-1], "type": "ALBUM", "album": {"id": AL[0]}, "password": "geheim"}

    def slugs(self):
        return sorted(x["slug"] for x in app.links_shown())

    def test_from_store(self):
        self.assertEqual(self.slugs(), ["s1", "s2"])  # ohne Stand direkt
        app.immich_collect()
        self.im.calls.clear()
        self.assertEqual(self.slugs(), ["s1", "s2"])
        self.assertEqual(self.im.calls, [])
        self.assertNotIn("geheim", json.dumps(app.STORE.data("immich")))
        app.api("PATCH", f"/shared-links/{L1}", {"slug": "neu"})  # eigene Änderung: sofort sichtbar
        self.assertEqual(self.slugs(), ["neu", "s2"])
        self.assertEqual(self.im.count("GET /shared-links"), 0)

    def test_same_view(self):
        """Der gekürzte Link aus dem Speicher ergibt dieselbe Anzeige wie der ganze aus Immich."""
        live = [dict(x) for x in self.im.links.values()]
        app.immich_collect()
        a, b = {}, {}
        self.assertEqual(app.person_links(live, a), app.person_links(app.links_shown(), b))
        self.assertEqual(a, b)
        self.assertTrue(a)

    def test_change_during_collect(self):
        app.immich_collect()
        old = [dict(x) for x in self.im.links.values()]
        real = self.im.__call__

        def slow(method, path, body=None, raw=False, key=None):
            if method == "GET" and path == "/shared-links":  # Antwort stammt von vor der Änderung
                app.api("PATCH", f"/shared-links/{L1}", {"slug": "neu"})
                return old
            return real(method, path, body, raw, key)
        with mock.patch.object(app, "_immich_api", slow):
            app.immich_collect()
        self.assertEqual(self.slugs(), ["neu", "s2"])

    def test_immich_away(self):
        app.immich_collect()
        app.link_mark()
        with mock.patch.object(app, "_immich_api", side_effect=OSError("weg")):
            self.assertEqual(self.slugs(), ["s1", "s2"])
            app.STORE.drop("immich")
            self.assertIsNone(app.links_shown())

    def test_views_from_store(self):
        """Aufrufe pro Album: aus dem Speicher; ohne jeden Stand ein Fehler, keine leere Liste."""
        app.immich_collect()
        self.im.calls.clear()
        v = {L1: {"views": 3, "last": "2026-12-01T10:00:00", "days": {"2026-12-01": 3}}}
        with mock.patch.object(app, "load_views", lambda: v):
            self.assertEqual(app.album_days(AL[0])["views"], 3)
            self.assertEqual(self.im.calls, [])
            app.STORE.drop("immich")
            with mock.patch.object(app, "_immich_api", side_effect=OSError("weg")), self.assertRaises(app.ImmichError):
                app.album_days(AL[0])


NEW, SHARED = "bbbbbbbb-0000-4000-8000-000000000001", "cccccccc-0000-4000-8000-000000000001"


class Albums(Base):
    def setUp(self):
        super().setUp()
        for s in ("albums", "immich"):
            app.STORE.drop(s)
        app._album_mark.update(n=0, dirty=set(), hist={}, gone={}, wait=0)
        app._link_dirty.update(ids=set(), full=False, n=0, hist={}, fulln=0)
        self.im.info[AL[0]] = ("Ferien", 7)

    def shown(self, links=None):
        return {a["id"]: (a["albumName"], a["assetCount"]) for a in app.albums_shown(links)}

    def lists(self):
        return self.im.count("GET /albums")

    def test_from_store(self):
        self.im.shared[SHARED] = {"id": SHARED, "albumName": "Von Eva", "assetCount": 4, "albumUsers": [
            {"role": "owner", "user": {"id": "u-eva", "name": "Eva", "email": "eva@example.test"}}]}
        self.assertEqual(self.shown()[AL[0]], ("Ferien", 7))  # ohne Stand einmal direkt
        self.assertEqual(self.lists(), 2)
        self.im.calls.clear()
        rows = {a["id"]: a for a in app.albums_shown()}
        self.assertEqual(self.im.calls, [])
        self.assertEqual((rows[SHARED]["own"], rows[SHARED]["owner"]["name"], rows[AL[0]]["own"]), (False, "Eva", True))
        self.assertNotIn("example.test", json.dumps(app.STORE.data("albums")))

    def test_own_changes(self):
        """Neu, umbenannt, Fotos dazu, gelöscht: sofort sichtbar, ohne die ganze Liste."""
        self.shown()
        self.im.calls.clear()
        app.api("POST", "/albums", {"id": NEW, "albumName": "Neu"})
        self.assertEqual(self.shown()[NEW], ("Neu", 0))
        app.api("PATCH", f"/albums/{NEW}", {"albumName": "Anders"})
        self.assertEqual(self.shown()[NEW], ("Anders", 0))
        self.im.info[NEW] = ("Anders", 5)
        app.api("PUT", f"/albums/{NEW}/assets", {"ids": ["a1"]})
        self.assertEqual(self.shown()[NEW], ("Anders", 5))
        app.api("DELETE", f"/albums/{NEW}")
        self.assertNotIn(NEW, self.shown())
        self.assertEqual(self.lists(), 0)

    def test_changed_in_immich(self):
        """In Immich selbst angelegt, umbenannt, gelöscht: nach dem Job richtig."""
        self.shown()
        self.im.albums[NEW], self.im.info[NEW], self.im.info[AL[0]] = set(), ("Neu", 2), ("Ferien 2", 8)
        del self.im.albums[AL[1]]
        self.assertNotIn(NEW, self.shown())
        self.assertEqual(app.job_albums(), {"summary": "4 Alben", "errors": []})
        got = self.shown()
        self.assertEqual((got[NEW], got[AL[0]], AL[1] in got), (("Neu", 2), ("Ferien 2", 8), False))

    def test_half_list(self):
        """Scheitert eine der beiden Abfragen, bleibt der alte Stand ganz."""
        before = self.shown()

        def hook(method, path):
            if "shared=true" in path:
                raise app.ImmichError("kaputt", 500)
        self.im.albums[NEW], self.im.hook = set(), hook
        self.assertTrue(app.job_albums()["errors"])
        self.assertEqual(self.shown(), before)
        self.assertTrue(app.store_state("albums")["stale"])

    def test_immich_away(self):
        before = self.shown()
        app._album_mark["dirty"].add(AL[0])
        with mock.patch.object(app, "_immich_api", side_effect=OSError("weg")):
            self.assertEqual(self.shown(), before)
        app._album_mark["wait"] = 0
        self.im.info[AL[0]] = ("Später", 9)
        self.assertEqual(self.shown()[AL[0]], ("Später", 9))  # bleibt vorgemerkt

    def test_change_during_run(self):
        """Eigene Änderungen während eines laufenden Abrufs gehen nicht verloren."""
        self.shown()
        old = [self.im.album(a) for a in self.im.albums]

        def slow(method, path, body=None, raw=False, key=None):
            if method == "GET" and path == "/albums":  # Antwort stammt von vor der Änderung
                app.api("PATCH", f"/albums/{AL[0]}", {"albumName": "Neuer Name"})
                app.api("POST", "/albums", {"id": NEW, "albumName": "Neu"})
                app.api("DELETE", f"/albums/{AL[1]}")
                return old
            return self.im(method, path, body, raw, key)
        with mock.patch.object(app, "_immich_api", slow):
            self.assertEqual(app.job_albums()["errors"], [])
        got = self.shown()
        self.assertEqual((got[AL[0]][0], got[NEW][0], AL[1] in got), ("Neuer Name", "Neu", False))

    def test_refused_keeps_row(self):
        """Lehnt Immich den Einzelabruf ab, ohne dass das Album fehlt, bleibt die Zeile und wird später nachgeholt."""
        self.shown()
        app._album_mark["dirty"].add(AL[0])

        def refuse(m, path):
            raise app.ImmichError("Validation failed", 400)
        self.im.hook = refuse
        self.assertEqual(self.shown()[AL[0]], ("Ferien", 7))
        self.assertIn(AL[0], app._album_mark["dirty"])
        self.im.hook = None
        app._album_mark["wait"] = 0
        self.im.info[AL[0]] = ("Ferien", 9)
        self.assertEqual(self.shown()[AL[0]], ("Ferien", 9))

    def test_link_album_missing(self):
        """Album eines Links fehlt im Speicher: einzeln nachgeholt, ein nicht lesbares nicht bei jedem Aufruf."""
        self.shown()
        self.im.albums[NEW], self.im.info[NEW] = set(), ("Neu", 2)
        links = [{"type": "ALBUM", "album": {"id": NEW}}, {"type": "ALBUM", "album": {"id": SHARED}}]
        self.im.calls.clear()
        self.assertEqual(self.shown(links)[NEW], ("Neu", 2))
        self.shown(links)
        self.assertEqual(sorted(self.im.calls), [f"GET /albums/{NEW}", f"GET /albums/{SHARED}"])

    def test_many_albums(self):
        """2500 Alben: gleich viele Abfragen wie bei vieren, danach keine mehr."""
        self.im.albums = {f"dddddddd-0000-4000-8000-{i:012d}": set() for i in range(2500)}
        self.assertEqual(len(self.shown()), 2500)
        self.assertEqual(self.im.calls, ["GET /albums"] * 2)
        self.shown()
        self.assertEqual(len(self.im.calls), 2)
        app._album_mark["dirty"].update(list(self.im.albums)[:app.ALBUM_FIX_MAX + 1])
        with mock.patch.object(app, "album_refresh") as job:  # viele Änderungen: der Job statt vieler Einzelabfragen
            self.shown()
        self.assertEqual((job.call_count, len(self.im.calls)), (1, 2))

    def test_links_fresh(self):
        """Links zum Ändern kommen frisch aus Immich, die Alben dazu aus dem Speicher."""
        self.shown()
        self.im.links[L1] = {"id": L1, "key": "k", "slug": "s1", "type": "ALBUM", "album": {"id": AL[0], "albumName": "Ferien"}}
        self.im.calls.clear()
        app.album_links()
        self.assertEqual((self.im.count("GET /shared-links"), self.lists()), (1, 0))

    def test_opened(self):
        self.shown()
        with mock.patch.object(app, "album_refresh") as job, mock.patch.object(app.JOBS, "every", lambda k: 60):
            app.album_opened()
            self.assertEqual(job.call_count, 0)
            with mock.patch.object(app, "_age", lambda iso: 700):
                app.album_opened()
            self.assertEqual(job.call_count, 1)


if __name__ == "__main__":
    unittest.main()
