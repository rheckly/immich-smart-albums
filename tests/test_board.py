"""Board: Marke und Schritt aus Umami-Pfaden (ohne Netz)."""
import os, sys, unittest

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

    def test_tag_and_fallback(self):
        self.assertEqual(board.brand_of(LINKS, "/link/", "puzzle"), "puzzle")
        self.assertEqual(board.brand_of(LINKS, "/anders"), "")
        self.assertEqual(board.step_of("/anders"), "Seite")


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
