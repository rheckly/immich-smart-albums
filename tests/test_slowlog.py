"""Dauer-Log (slowlog.py): nur Weg und Dauer, nie IDs, Codes, Namen oder Suchtext. Erfundene Daten."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))

import slowlog  # noqa: E402

AID = "11111111-2222-3333-4444-555555555555"


class Clean(unittest.TestCase):
    def test_paths(self):
        for path, want in (
                (f"/people/{AID}/statistics", "/people/<id>/statistics"),
                ("/people?withHidden=false&size=500&page=2", "/people"),
                ("/albums?shared=true", "/albums?shared=true"),
                (f"/albums?assetId={AID}", "/albums"),
                ("/api/share", "/api/share"),
                ("/api/recipients/anna-muster-x7", "/api/recipients/<id>"),
                ("/api/suggest?q=Anna%20Muster&shared=true1", "/api/suggest"),
                ("/monitor/view/geheimer-token", "/monitor/view/<id>"),
                ("/api/tag-rules/Ferien%20Tessin", "/api/tag-rules/<id>")):
            self.assertEqual(slowlog.clean(path), want)


class Watch(unittest.TestCase):
    def run_block(self, secs, fail=False):
        lines, t = [], iter((10.0, 10.0 + secs))
        try:
            with slowlog.watch("Immich", "GET", f"/albums/{AID}?x=Anna", 1.0, lines.append, clock=lambda: next(t)):
                if fail:
                    raise OSError("Anna")
        except OSError:
            self.assertTrue(fail)
        return lines

    def test_only_slow(self):
        self.assertEqual(self.run_block(0.9), [])
        self.assertEqual(self.run_block(1.84), ["langsam: Immich GET /albums/<id> 1.8 s"])

    def test_error_is_measured_without_text(self):
        self.assertEqual(self.run_block(120, fail=True), ["langsam: Immich GET /albums/<id> 120.0 s (Fehler)"])


class Wired(unittest.TestCase):
    """app.py: Immich-Aufrufe und Aufrufe der Verwaltung laufen durch die Messung."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        os.environ["DATA_DIR"] = tmp.name
        import app
        cls.app = app

    def setUp(self):
        self.lines = []
        for name, value in (("log", self.lines.append), ("_immich_call", lambda *a: ["ok"])):
            self.addCleanup(setattr, self.app, name, getattr(self.app, name))
            setattr(self.app, name, value)
        for name in ("IMMICH_SECS", "PAGE_SECS"):
            self.addCleanup(setattr, slowlog, name, getattr(slowlog, name))
            setattr(slowlog, name, 0)

    def test_immich(self):
        self.assertEqual(self.app.api("GET", f"/people/{AID}/statistics"), ["ok"])
        self.assertEqual(self.lines, ["langsam: Immich GET /people/<id>/statistics 0.0 s"])

    def test_page(self):
        class Fake:
            path = "/api/suggest?q=Anna"

            def handle_request(self, method):
                return method
        self.assertEqual(self.app.Handler.handle_any(Fake(), "GET"), "GET")
        self.assertEqual(self.lines, ["langsam: Seite GET /api/suggest 0.0 s"])


if __name__ == "__main__":
    unittest.main()
