"""Familien-Einstellungen (app/family.py FamilySettings, Entscheid 44): family-settings.json lesen und schreiben, openMode."""
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app"), os.path.join(ROOT, "tests")]

import family  # noqa: E402

DEFAULT = {"version": 1, "openMode": "same"}
SPEC = os.path.join(ROOT, "docs", "family-settings.md")


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.logs = []
        self.settings = family.FamilySettings(self.dir, log=self.logs.append)
        self.path = os.path.join(self.dir, "family-settings.json")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def put(self, text):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)
        os.utime(self.path, ns=(0, os.stat(self.path).st_mtime_ns + 1_000_000_000))  # sicher neuer Stempel

    def test_missing_folder_file_or_mount(self):
        self.assertEqual(self.settings.read(), DEFAULT)
        self.assertEqual(family.FamilySettings("").read(), DEFAULT)
        self.assertEqual(family.FamilySettings(os.path.join(self.dir, "fehlt")).read(), DEFAULT)
        self.assertEqual(self.logs, [])  # Fehlen ist normal, keine Meldung

    def test_valid_values(self):
        for mode in ("same", "tab", "window"):
            self.put(json.dumps({"version": 1, "openMode": mode}))
            self.assertEqual(self.settings.read()["openMode"], mode)

    def test_broken_or_unknown_gives_default(self):
        for text in ("{kaputt", "", "42", "null", '{"openMode": "tab"}', '{"version": 2, "openMode": "tab"}',
                     '{"version": 1, "openMode": "popup"}', '{"version": 1, "openMode": 3}', '{"version": 1}'):
            self.put(text)
            self.assertEqual(self.settings.read()["openMode"], "same", text)
        self.assertEqual(len(self.logs), 1)  # Unlesbar nur einmal gemeldet

    def test_read_returns_copy(self):
        self.put('{"version": 1, "openMode": "tab"}')
        self.settings.read()["openMode"] = "window"
        self.assertEqual(self.settings.read()["openMode"], "tab")

    def test_cache_by_stamp(self):
        self.put('{"version": 1, "openMode": "tab"}')
        self.assertEqual(self.settings.read()["openMode"], "tab")
        opened = []
        real_open = open

        def counting_open(*args, **kwargs):
            opened.append(args[0])
            return real_open(*args, **kwargs)

        import builtins
        builtins.open, saved = counting_open, builtins.open
        try:
            self.assertEqual(self.settings.read()["openMode"], "tab")
        finally:
            builtins.open = saved
        self.assertEqual(opened, [])  # Unverändert: nicht neu gelesen
        self.put('{"version": 1, "openMode": "window"}')
        self.assertEqual(self.settings.read()["openMode"], "window")

    def test_write_atomic_and_format(self):
        self.assertEqual(self.settings.write("window"), {"version": 1, "openMode": "window"})
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(f.read(), '{"openMode":"window","version":1}')
        self.assertEqual(self.settings.write("tab")["openMode"], "tab")
        self.assertEqual(family.FamilySettings(self.dir).read()["openMode"], "tab")  # Anderer Dienst liest den neuen Wert
        self.assertEqual([n for n in os.listdir(self.dir)], ["family-settings.json"])  # Keine .tmp übrig

    def test_write_keeps_other_fields_and_replaces_broken(self):
        self.put('{"version": 1, "openMode": "tab", "later": {"x": 1}}')
        self.assertEqual(self.settings.write("same"), {"version": 1, "openMode": "same", "later": {"x": 1}})
        self.put("{kaputt")
        self.assertEqual(self.settings.write("window"), {"version": 1, "openMode": "window"})

    def test_write_rejects(self):
        with self.assertRaises(ValueError):
            self.settings.write("popup")
        with self.assertRaises(OSError):
            family.FamilySettings(os.path.join(self.dir, "fehlt")).write("tab")
        with self.assertRaises(OSError):
            family.FamilySettings("").write("tab")
        self.assertFalse(os.path.exists(self.path))

    def test_register_view_has_open_mode(self):
        reg_path = os.path.join(self.dir, "family.json")
        with open(reg_path, "w", encoding="utf-8") as f:
            json.dump([{"id": "mosaik", "name": "Mosaik", "url": "https://m.ch"},
                       {"id": "smart", "name": "Smart Albums", "url": "https://s.ch"}], f)
        self.assertEqual(family.Register(reg_path, "mosaik").view()["openMode"], "same")  # Ohne Einstellungen
        reg = family.Register(reg_path, "mosaik", self.settings)
        self.assertEqual(reg.view()["openMode"], "same")
        self.settings.write("tab")
        self.assertEqual(reg.view()["openMode"], "tab")

    @unittest.skipUnless(os.path.exists(SPEC), "spec only in dev repo")  # Spezifikation nur im Dev-Repo, nicht im Public-Stand
    def test_spec_names_the_same_values(self):
        with open(SPEC, encoding="utf-8") as f:
            spec = f.read()
        for word in ("family-settings.json", '"version":1', "FAMILY_STATE_DIR", *family.OPEN_MODES,
                     "noopener,popup,width=1280,height=860"):
            self.assertIn(word, spec)


if __name__ == "__main__":
    unittest.main()
