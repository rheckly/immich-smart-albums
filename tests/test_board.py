"""Board: Marke und Schritt aus Umami-Pfaden (ohne Netz)."""
import os, sys, unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
import board  # noqa: E402

LINKS = "links.example.com"


class BrandStep(unittest.TestCase):
    def test_bare_link_is_smart_album(self):
        # alter NPM-Tracker: /link/ ohne Marken-Stufe und ohne Tag (Realtime hat keins)
        self.assertEqual(board.brand_of(LINKS, "/link/"), "smart-album")
        self.assertEqual(board.step_of("/link/"), "Link geöffnet")
        self.assertEqual(board.brand_of(LINKS, "/link/hinweis"), "smart-album")
        self.assertEqual(board.step_of("/link/hinweis"), "Hinweis")

    def test_link_with_brand(self):
        self.assertEqual(board.brand_of(LINKS, "/link/puzzle/"), "puzzle")
        self.assertEqual(board.step_of("/link/puzzle/"), "Link geöffnet")
        self.assertEqual(board.step_of("/link/puzzle/hinweis"), "Hinweis")
        self.assertEqual(board.step_of("/link/puzzle/kiosk"), "Link geöffnet (Kiosk)")
        self.assertEqual(board.step_of("/link/smart-album/zip"), "ZIP-Download")
        self.assertEqual(board.step_of("/link/smart-album/upload"), "Upload-Bereich")

    def test_overview_and_homepage(self):
        for path, step in (("/link/smart-album/album-overview", "Album Overview"), ("/link/smart-album/personal-site", "Personal Site")):
            self.assertEqual(board.brand_of(LINKS, path), "smart-album")
            self.assertEqual(board.step_of(path), step)

    def test_link_total(self):
        """Die Albumübersicht zählt als geöffneter Link wie früher /link/, die Homepage nicht: ihre Einladungen zählen schon bei ihrer Marke."""
        paths = {"/link/": 1, "/link/smart-album/": 2, "/link/smart-album/album-overview": 4, "/link/smart-album/personal-site": 8,
                 "/link/smart-album/hinweis": 16, "/link/puzzle/kiosk": 32}
        with mock.patch.object(board, "SITES", {"public": "pub"}), mock.patch.object(board, "sites", lambda: ["pub"]), \
                mock.patch.object(board, "stats", lambda *a: {}), mock.patch.object(board, "series", lambda *a: ({}, {})), \
                mock.patch.object(board, "event_values", lambda *a: {}), \
                mock.patch.object(board, "metrics", lambda site, kind, *a: dict(paths) if kind == "path" else {}):
            self.assertEqual(board.period_data("heute")["events"]["links"]["total"], 39)
            self.assertEqual(board.period_data("heute", brand="smart-album")["events"]["links"]["total"], 7)

    def test_tag_and_fallback(self):
        self.assertEqual(board.brand_of(LINKS, "/link/", "puzzle"), "puzzle")
        self.assertEqual(board.brand_of(LINKS, "/anders"), "")
        self.assertEqual(board.step_of("/anders"), "Seite")

    def test_gallery(self):
        self.assertEqual(board.step_of("/galerie/smart-album/"), "Public Gallery")
        self.assertEqual(board.step_of("/galerie/smart-album/foto"), "Public Gallery · Foto")


class FakeUmami:
    """Rechnet wie Umami aus Aufrufen (Website, Sitzung, Pfad, Tag): Tag- und Pfadfilter mit eq und Liste."""
    def __init__(self, views, fail=()):
        self.views, self.fail = views, fail

    def get(self, path, params=None):
        parts, p = path.strip("/").split("/"), params or {}
        site = parts[2]
        if site in self.fail:
            raise RuntimeError("Umami antwortet mit 401")
        rows = [v for v in self.views if v[0] == site]
        for i, key in ((2, "path"), (3, "tag")):
            if key in p:
                rows = [v for v in rows if v[i] in p[key][3:].split(",")]
        if parts[1] == "realtime":
            now = int(board.time.time() * 1000)
            return {"events": [{"__type": "pageview", "sessionId": s, "urlPath": u, "hostname": "", "createdAt": now} for _, s, u, _ in rows]}
        if parts[3] == "active":
            return {"visitors": len({v[1] for v in rows})}
        if parts[3] == "stats":
            return {"pageviews": len(rows), "visitors": len({v[1] for v in rows}), "visits": 0, "bounces": 0, "totaltime": 0}
        if parts[3] == "metrics":
            i = {"path": 2, "tag": 3}.get(p["type"])
            return [{"x": x, "y": len({v[1] for v in rows if v[i] == x})} for x in {v[i] for v in rows if v[i]}] if i else []
        return [] if parts[3] == "event-data" else {}


class Services(unittest.TestCase):
    """Unterzeilen von Smart-Album und die Hilfe-Website."""
    SA = "smart-album"
    VIEWS = [("apps", "a", "/app/alben", SA), ("apps", "a", "/app/links", SA),
             ("pub", "b", "/link/smart-album/zip", SA), ("pub", "b", "/link/smart-album/zip", SA), ("pub", "c", "/link/smart-album/zip", SA),
             ("pub", "b", "/link/smart-album/personal-site", SA), ("pub", "d", "/galerie/smart-album/", SA), ("pub", "d", "/galerie/smart-album/foto", SA),
             ("pub", "e", "/link/smart-album/", SA), ("pub", "f", "/link/puzzle/", "puzzle"),
             ("help", "h", "/de/smart-albums/ueberblick", ""), ("help", "h", "/en/smart-albums/overview", ""),
             ("help", "i", "/de/reels/ueberblick", ""), ("help", "j", "/de/homelab", ""), ("help", "j", "/", "")]

    def run_with(self, fn, fail=()):
        with mock.patch.object(board, "SITES", {"apps": "apps", "public": "pub", "help": "help"}), \
                mock.patch.object(board, "UMAMI", FakeUmami(self.VIEWS, fail)):
            return fn()

    def test_help_brand(self):
        for path, brand in (("/de/smart-albums/ueberblick", "smart-album"), ("/en/reels/x", "reel"), ("/de/duplicates", "duplicates"),
                            ("/de/mein-setup/speicher-vergleich", "help"), ("/", "help"), ("", "help")):
            self.assertEqual(board.help_brand(path), brand)

    def test_rows(self):
        d = self.run_with(lambda: board.period_data("heute"))
        rows = {b["brand"]: b for b in d["brands"]}
        self.assertEqual({k: (b["visitors"], b["views"]) for k, b in rows.items()},
                         {"smart-album": (6, 11), "puzzle": (1, 1), "reel": (1, 1), "help": (1, 2)})
        self.assertEqual({s["key"]: (s["visitors"], s["views"]) for s in rows["smart-album"]["subs"]},
                         {"zip": (2, 3), "personal-site": (1, 1), "gallery": (1, 2), "help": (1, 2), "rest": (2, 3)})
        self.assertEqual(rows["smart-album"]["subs"][-1]["key"], "rest")
        self.assertEqual([s["key"] for s in rows["reel"]["subs"]], ["help"])
        self.assertNotIn("subs", rows["puzzle"])
        self.assertEqual(d["kpis"]["now"]["pageviews"], len(self.VIEWS))

    def test_filter_counts_help(self):
        d = self.run_with(lambda: board.period_data("heute", brand="reel"))
        self.assertEqual((d["kpis"]["now"]["visitors"], d["kpis"]["now"]["pageviews"]), (1, 1))
        d = self.run_with(lambda: board.period_data("heute", brand="puzzle"))  # ohne Hilfe-Seiten: nicht die ganze Hilfe
        self.assertEqual(d["kpis"]["now"]["pageviews"], 1)

    def test_live(self):
        d = self.run_with(board.realtime)
        steps = {(t["brand"], t["step"]) for t in d["ticker"]}
        self.assertLessEqual({("smart-album", "Help"), ("reel", "Help"), ("help", "Allgemein"), ("smart-album", "Public Gallery")}, steps)

    def test_without_access_to_help(self):
        """Fehlt dem Board-Benutzer das Leserecht auf die Hilfe, bleibt der Rest stehen."""
        d = self.run_with(lambda: board.period_data("heute"), fail=("help",))
        self.assertTrue(d["helpError"])
        self.assertNotIn("help", [b["brand"] for b in d["brands"]])
        self.assertTrue(self.run_with(board.realtime, fail=("help",))["ticker"])

    def test_path_filter(self):
        self.assertIsNone(board.path_filter({}))
        self.assertIsNone(board.path_filter({"/a,b": 1}))
        self.assertEqual(board.path_filter({"/a": 1, "/b": 2}), {"path": "eq./b,/a"})
        self.assertLess(len(board.path_filter({f"/link/{i}": 1 for i in range(2000)})["path"]), board.LIST_MAX)


class LanOnly(unittest.TestCase):
    """BOARD_LAN_ONLY: ohne eingetragenen Proxy sperrt eine weitergeleitete Anfrage, statt als Heimnetz zu gelten."""
    def setUp(self):
        self.lan, board.LAN_ONLY = board.LAN_ONLY, True
        self.env = os.environ.pop("TRUSTED_PROXIES", None)

    def tearDown(self):
        board.LAN_ONLY = self.lan
        os.environ.pop("TRUSTED_PROXIES", None)
        if self.env is not None:
            os.environ["TRUSTED_PROXIES"] = self.env

    def test_direct(self):
        self.assertTrue(board.lan_ok("10.0.0.55", {}))
        self.assertTrue(board.lan_ok("::ffff:10.0.0.55", {}))
        self.assertFalse(board.lan_ok("8.8.8.8", {}))

    def test_unknown_proxy_is_refused(self):
        for h in ("X-Real-IP", "X-Forwarded-For", "Forwarded"):
            for ip in ("8.8.8.8", "10.0.0.55"):
                self.assertFalse(board.lan_ok("10.0.0.30", {h: ip}))

    def test_trusted_proxy(self):
        os.environ["TRUSTED_PROXIES"] = "10.0.0.30"
        self.assertTrue(board.lan_ok("10.0.0.30", {"X-Real-IP": "10.0.0.55"}))
        self.assertFalse(board.lan_ok("10.0.0.30", {"X-Real-IP": "8.8.8.8"}))
        self.assertFalse(board.lan_ok("10.0.0.30", {}))
        self.assertFalse(board.lan_ok("10.0.0.31", {"X-Real-IP": "10.0.0.55"}))


class CreatedWorks(unittest.TestCase):
    """«… erstellt» aus den Werken der Marken, nicht aus Umami."""
    def setUp(self):
        d = lambda n: (board.datetime.now() - board.timedelta(days=n)).strftime("%Y-%m-%d")  # noqa: E731
        self.works = {"booklet": [{"id": "a", "created": d(0)}, {"id": "b", "created": d(6)}, {"id": "c", "created": d(7)}],
                      "duplicates": [{"id": d(0).replace("-", "") + "-121507-0faf", "created": ""}, {"id": "ohne-datum", "created": ""}]}

    def totals(self, *a):
        return {k: v["total"] for k, v in board.created_events(*a).items()}

    def test_periods(self):
        self.assertEqual(self.totals("heute", self.works), {"booklets": 1, "comparisons": 1, "foldbooks": None})
        self.assertEqual(self.totals("7", self.works), {"booklets": 2, "comparisons": 1, "foldbooks": None})
        self.assertEqual(self.totals("30", self.works), {"booklets": 3, "comparisons": 1, "foldbooks": None})

    def test_brand_filter(self):
        self.assertEqual(self.totals("30", self.works, "booklet"), {"booklets": 3, "comparisons": 0, "foldbooks": None})


if __name__ == "__main__":
    unittest.main()
