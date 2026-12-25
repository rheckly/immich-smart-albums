"""Jobs-Hub (app/hub.py): Kiosk-Register (kiosks.json, SMART_HUB_KIOSK_API_KEY), Abfrage der Quellen, Steuerung mit 409/400.
Schnell und ohne App: eigener kleiner HTTP-Server als Kiosk bzw. Marke."""
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app")]

import hub  # noqa: E402

GOOD = "hk_good"
KEYS = {GOOD}  # Schlüssel, die der Fake annimmt
JOBS = {"api": 1, "brand": "collage", "instance": "Kiosk Wohnzimmer", "version": "0.9.3", "secret": "x",
        "jobs": [{"key": "render", "name": "Rendern", "desc": "Collagen bauen", "kind": "takt", "every": 60,
                  "status": "error", "running": False, "next": "2026-12-03T10:00:00", "errors": 2, "actions": ["run", "every", "fly"],
                  "last": {"start": "2026-12-03T09:00:00", "end": "2026-12-03T09:01:00", "secs": 60, "ok": False,
                           "trigger": "auto", "summary": "2 Fehler", "errors": ["a"], "foo": 1}, "zzz": "weg"},
                 {"key": "clean", "name": "Aufräumen", "kind": "fest", "status": "wild", "actions": []},
                 "kein Objekt"],
        "queue": {"max": 2, "waiting": 1, "items": [{"id": "q1", "title": "Reel Mama", "kind": "reel", "state": "running",
                                                     "progress": 0.4, "started": "2026-12-03T09:30:00", "by": "Roger",
                                                     "actions": ["cancel"], "x": 1},
                                                    {"id": "q2", "title": "Reel Papa", "state": "egal", "progress": 7}]}}
CALLS = []


class Fake(http.server.BaseHTTPRequestHandler):
    """Kiosk/Marke: /k/ verlangt GOOD, /old/ kennt die Schnittstelle nicht (404), /slow/ antwortet zu spät"""

    def _answer(self, method):
        CALLS.append((method, self.path, self.headers.get("Authorization"), self.rfile.read(int(self.headers.get("Content-Length") or 0))))
        if self.path.startswith("/slow/"):
            time.sleep(2)
        if self.path.startswith("/old/"):
            return self._send(404, {"error": "nicht gefunden"})
        if self.headers.get("Authorization") not in {f"Bearer {k}" for k in KEYS}:
            return self._send(401, {"error": "Falscher Schlüssel"})
        p = self.path.split("?")[0]
        routes = {("GET", "/k/api/internal/jobs"): (200, JOBS),
                  ("GET", "/k/api/internal/jobs/runs"): (200, {"runs": [{"job": "render", "start": "2026-12-03T09:00:00", "ok": True}]}),
                  ("POST", "/k/api/internal/jobs/render/run"): (409, {"error": "läuft schon"}),
                  ("POST", "/k/api/internal/jobs/clean/run"): (202, {"ok": True}),
                  ("POST", "/k/api/internal/jobs/render/every"): (400, {"error": "Takt: 5 bis 1440 Minuten"}),
                  ("POST", "/k/api/internal/queue/q1/cancel"): (202, {"ok": True}),
                  ("POST", "/k/api/internal/queue/q9/cancel"): (404, {"error": "nicht gefunden"}),
                  ("POST", "/k/api/internal/jobs/render/pause"): (200, {"key": "render", "paused": True}),
                  ("POST", "/k/api/internal/jobs/clean/pause"): (409, {"error": "nicht pausierbar"}),
                  ("POST", "/k/api/internal/queue/r1/retry"): (202, {"id": "q7"}),
                  ("POST", "/k/api/internal/queue/r2/retry"): (409, {"error": "nicht mehr möglich"}),
                  ("GET", "/k/api/internal/stats"): (200, {"works": [], "storage": {}})}
        self._send(*routes.get((method, p), (404, {"error": "nicht gefunden"})))

    def _send(self, code, body):
        data = json.dumps(body).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            pass

    def do_GET(self):
        self._answer("GET")

    def do_POST(self):
        self._answer("POST")

    def log_message(self, *args):
        pass


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        cls.base = f"http://127.0.0.1:{cls.http.server_address[1]}"
        threading.Thread(target=cls.http.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "kiosks.json")
        self.k = hub.Kiosks(self.path)
        CALLS.clear()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)


class RegisterTest(Base):
    def test_create_shows_key_once(self):
        rec, key = self.k.create("Kiosk Wohnzimmer", "collage", "http://kiosk.local:8121/")
        self.assertTrue(key.startswith("hk_") and len(key) > 20)
        self.assertEqual(rec["url"], "http://kiosk.local:8121")  # Schrägstrich weg
        self.assertNotIn("key", rec)
        listed = self.k.public()
        self.assertEqual([x["id"] for x in listed], [rec["id"]])
        self.assertNotIn(key, json.dumps(listed))
        self.assertTrue(listed[0]["keySet"])
        with open(self.path, encoding="utf-8") as f:
            self.assertIn(key, f.read())  # gespeichert, nur nicht ausgegeben

    def test_reload_from_file(self):
        rec, key = self.k.create("K", "puzzle", "https://puzzle-kiosk.example.com")
        again = hub.Kiosks(self.path)
        self.assertEqual(again.public()[0]["name"], "K")
        self.assertEqual(again.get(rec["id"])["key"], key)

    def test_new_key_replaces_old(self):
        rec, old = self.k.create("K", "collage", "http://a.local")
        new = self.k.new_key(rec["id"])
        self.assertNotEqual(old, new)
        self.assertEqual(hub.Kiosks(self.path).get(rec["id"])["key"], new)
        with open(self.path, encoding="utf-8") as f:
            self.assertNotIn(old, f.read())

    def test_validation(self):
        for name, typ, url in [("", "collage", "http://a"), ("K", "reels", "http://a"), ("K", "collage", "ftp://a"),
                               ("K", "collage", "http://a b"), ("K" * 81, "collage", "http://a")]:
            with self.assertRaises(ValueError, msg=(name, typ, url)):
                self.k.create(name, typ, url)
        self.assertEqual(self.k.public(), [])

    def test_update_and_remove(self):
        rec, key = self.k.create("K", "collage", "http://a.local")
        up = self.k.update(rec["id"], {"name": "Kiosk Küche", "url": "http://b.local/"})
        self.assertEqual((up["name"], up["url"], up["type"]), ("Kiosk Küche", "http://b.local", "collage"))
        self.assertEqual(self.k.get(rec["id"])["key"], key)  # Speichern lässt den Schlüssel
        with self.assertRaises(ValueError):
            self.k.update(rec["id"], {"url": "javascript:alert(1)"})
        with self.assertRaises(KeyError):
            self.k.update("nope", {"name": "x"})
        gone = self.k.remove(rec["id"])
        self.assertEqual(gone["name"], "Kiosk Küche")
        self.assertEqual(self.k.public(), [])
        with self.assertRaises(KeyError):
            self.k.remove(rec["id"])

    def test_sources_order_and_keys(self):
        a, ka = self.k.create("Puzzle Gang", "puzzle", "http://p.local")
        b, kb = self.k.create("Collage Küche", "collage", "http://c.local")
        src = self.k.sources()
        self.assertEqual([s["src"] for s in src], ["kiosk_" + a["id"], "kiosk_" + b["id"]])
        self.assertEqual((src[1]["brand"], src[1]["key"], src[1]["kiosk"]), ("collage", kb, True))

    def test_broken_file_is_empty(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{kaputt")
        self.assertEqual(hub.Kiosks(self.path).public(), [])


class KioskBoxTest(Base):
    """1.0.169: eigene Box «Kioske» – Admin-Adresse, Pausieren, letzter Zugriff, Ausfall-Meldung einmal pro Ausfall"""

    def test_admin_url_both_forms(self):
        rec, _ = self.k.create("K", "collage", "http://10.0.0.1:8123", admin="http://10.0.0.1:8121/admin")
        self.assertEqual(rec["adminUrl"], "http://10.0.0.1:8121/admin")
        up = self.k.update(rec["id"], {"adminUrl": "https://collage-kiosk.example.ch/admin/"})
        self.assertEqual(up["adminUrl"], "https://collage-kiosk.example.ch/admin")
        self.assertEqual(self.k.update(rec["id"], {"adminUrl": ""})["adminUrl"], "")
        for bad in ("javascript:alert(1)", "10.0.0.1:8121", "http://a b", "ftp://x"):
            with self.assertRaises(ValueError, msg=bad):
                self.k.update(rec["id"], {"adminUrl": bad})

    def test_history_and_status_fields(self):
        rec, _ = self.k.create("K", "puzzle", "http://p.local")
        self.assertEqual((rec["created"], rec["keyRenewed"], rec["paused"], rec["status"]), (rec["keySet"], None, False, "new"))
        self.k.new_key(rec["id"])
        self.assertTrue(self.k.public()[0]["keyRenewed"])

    def test_pause_hides_from_sources(self):
        a, _ = self.k.create("A", "collage", "http://a.local")
        b, _ = self.k.create("B", "puzzle", "http://b.local")
        up = self.k.update(a["id"], {"paused": True})
        self.assertEqual((up["paused"], up["status"]), (True, "paused"))
        self.assertEqual([s["src"] for s in self.k.sources()], ["kiosk_" + b["id"]])
        self.assertEqual(len(self.k.sources(paused=True)), 2)
        with self.assertRaises(ValueError):
            self.k.update(a["id"], {"paused": "ja"})
        self.assertFalse(self.k.update(a["id"], {"paused": False})["paused"])

    def test_record_ok_and_error(self):
        rec, _ = self.k.create("K", "collage", "http://a.local")
        self.assertIsNone(self.k.record(rec["id"], True, 200, version="0.9.3", now=1000))
        p = self.k.public()[0]
        self.assertEqual((p["status"], p["version"], p["fails"]), ("online", "0.9.3", 0))
        self.assertTrue(p["lastOk"])
        self.k.record(rec["id"], False, 0, now=1300)
        p = self.k.public()[0]
        # ein Fehlversuch: Status bleibt ruhig «online» (Entscheid 155, Schwelle wie der Alarm)
        self.assertEqual((p["status"], p["fails"], p["lastErr"]["msg"]), ("online", 1, "nicht erreichbar"))
        self.assertTrue(p["lastErr"]["when"] and p["lastOk"])  # letzter Erfolg bleibt stehen
        self.k.record(rec["id"], False, 401, now=1400)
        self.assertEqual(self.k.public()[0]["lastErr"]["msg"], "Schlüssel abgelehnt (401)")

    def test_down_alert_once_and_all_clear(self):
        rec, _ = self.k.create("K", "collage", "http://a.local")
        kid, t = rec["id"], 10000
        self.k.record(kid, True, 200, now=t)
        ev, st = [], []
        for i in range(1, 6):
            ev.append(self.k.record(kid, False, 0, now=t + 300 * i))
            st.append(self.k.public()[0]["status"])
        # Schwelle: 3 Fehlschläge in Folge und 15 Minuten seit dem ersten
        self.assertEqual(ev, [None, None, None, "down", None])
        # «nicht erreichbar» erst mit derselben Schwelle wie der Alarm, kein Flackern davor
        self.assertEqual(st, ["online", "online", "online", "offline", "offline"])
        self.assertTrue(hub.KIOSK_DOWN_FAILS == 3 and hub.KIOSK_DOWN_SECS == 900)
        self.assertEqual(self.k.record(kid, True, 200, now=t + 2000), "up")
        self.assertEqual(self.k.public()[0]["status"], "online")
        self.assertIsNone(self.k.record(kid, True, 200, now=t + 2300))
        # kurzer Aussetzer: keine Meldung, keine Entwarnung
        self.assertEqual([self.k.record(kid, False, 0, now=t + 2400 + i) for i in range(5)], [None] * 5)
        self.assertEqual(self.k.public()[0]["status"], "online")
        self.assertIsNone(self.k.record(kid, True, 200, now=t + 2500))

    def test_record_unknown_and_paused_ignored(self):
        rec, _ = self.k.create("K", "collage", "http://a.local")
        self.assertIsNone(self.k.record("nope", False, 0))
        self.k.update(rec["id"], {"paused": True})
        for i in range(5):
            self.assertIsNone(self.k.record(rec["id"], False, 0, now=1000 + 600 * i))
        self.assertEqual(self.k.public()[0]["status"], "paused")

    def test_connection_test_records(self):
        rec, _ = self.k.create("K", "collage", self.base + "/k")
        KEYS.add(self.k.get(rec["id"])["key"])
        try:
            self.k.test(rec["id"])
        finally:
            KEYS.discard(self.k.get(rec["id"])["key"])
        p = self.k.public()[0]
        self.assertEqual((p["status"], p["version"]), ("online", "0.9.3"))


class PromoTest(unittest.TestCase):
    """Kiosk-URL und «Im Werbesatz zeigen» (Entscheid 206): nur angehakte mit Kiosk-URL, ohne Schlüssel, pro Typ der erste"""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.k = hub.Kiosks(os.path.join(self.dir, "kiosks.json"))

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_rows_and_write(self):
        import family
        a, _ = self.k.create("Fest", "collage", "http://10.0.0.20:8123", public="https://collage.example.org/", promo=True)
        self.assertEqual((a["publicUrl"], a["promo"]), ("https://collage.example.org", True))
        self.k.create("Zweiter", "collage", "http://10.0.0.21:8123", public="https://c2.example.org", promo=True)
        b, _ = self.k.create("Puzzle", "puzzle", "http://10.0.0.22:8123")
        self.assertEqual((b["publicUrl"], b["promo"]), ("", False))
        self.k.update(b["id"], {"promo": True})  # angehakt ohne Kiosk-URL: nicht im Werbesatz
        self.assertEqual([r["type"] for r in self.k.promo_rows()], ["collage", "collage"])
        self.k.update(b["id"], {"publicUrl": "https://puzzle.example.org"})
        st = os.path.join(self.dir, "state")
        os.makedirs(st)
        rows = family.Kiosks(st).write(self.k.promo_rows())
        self.assertEqual(rows, [{"type": "collage", "url": "https://collage.example.org"}, {"type": "puzzle", "url": "https://puzzle.example.org"}])
        with open(os.path.join(st, "kiosks.json"), encoding="utf-8") as f:
            self.assertNotIn("hk_", f.read())
        with self.assertRaises(OSError):
            family.Kiosks(os.path.join(self.dir, "fehlt")).write([])
        with self.assertRaises(ValueError):
            self.k.update(b["id"], {"publicUrl": "kein url"})
        with self.assertRaises(ValueError):
            self.k.update(b["id"], {"promo": "ja"})

    def test_share_url_and_key(self):
        a, key = self.k.create("Fest", "collage", "http://10.0.0.20:8123", public="https://c.example.org", share="https://s.example.org:8443/")
        self.assertEqual(a["shareUrl"], "https://s.example.org:8443")
        self.k.update(a["id"], {"shareUrl": ""})
        self.assertEqual(self.k.public()[0]["shareUrl"], "")
        self.assertEqual(self.k.by_key(key)["id"], a["id"])
        for bad in ("", "hk_falsch", key + "x", None):
            self.assertIsNone(self.k.by_key(bad))


class StreakTest(unittest.TestCase):
    """1.0.170: Marken-Quellen im Jobs-Kasten erst ab derselben Schwelle wie Kioske «nicht erreichbar» (Entscheid ME)."""

    def test_threshold_like_kiosks_and_reset_on_success(self):
        st, t = hub.Streaks(), 10000
        self.assertEqual(st.get("ft"), {"status": "online", "lastErr": None})  # nie gesehen: kein Fehler
        res = [st.record("ft", False, 0, now=t + 300 * i)["status"] for i in range(5)]
        self.assertEqual(res, ["online", "online", "online", "offline", "offline"])  # 3 in Folge und 15 min
        self.assertEqual(st.get("ft")["lastErr"]["msg"], "nicht erreichbar")
        self.assertTrue(st.get("ft")["lastErr"]["when"])
        self.assertEqual(st.record("ft", True, 200, now=t + 2000), {"status": "online", "lastErr": None})
        # nach dem Erfolg zählt es von vorn: 3 schnelle Fehlschläge sind noch keine 15 min
        self.assertEqual([st.record("ft", False, 401, now=t + 2100 + i)["status"] for i in range(3)], ["online"] * 3)
        self.assertEqual(st.get("ft")["lastErr"]["msg"], "Schlüssel abgelehnt (401)")
        self.assertEqual(st.get("reels")["status"], "online")  # pro Quelle getrennt

    def test_zero_minutes_three_fails(self):
        old = hub.KIOSK_DOWN_SECS
        hub.KIOSK_DOWN_SECS = 0
        try:
            st = hub.Streaks()
            self.assertEqual([st.record("m", False, 0, now=5)["status"] for _ in range(3)], ["online", "online", "offline"])
        finally:
            hub.KIOSK_DOWN_SECS = old


class EnvKeyTest(unittest.TestCase):
    """env_key: neuer Name zuerst, optional alter als Rückfall (allgemein; Smart nutzt seit 1.0.172 keinen Rückfall)."""
    NEW, OLD = "SMART_HUB_API_KEY", "ALT_KEY"

    def test_only_new(self):
        self.assertEqual(hub.env_key({self.NEW: " k1 "}, self.NEW, self.OLD), ("k1", "neu", False))

    def test_only_old(self):
        self.assertEqual(hub.env_key({self.OLD: "k0"}, self.NEW, self.OLD), ("k0", "alt (veraltet)", False))

    def test_both_same(self):
        self.assertEqual(hub.env_key({self.NEW: "k", self.OLD: "k"}, self.NEW, self.OLD), ("k", "neu", False))

    def test_both_differ_new_wins(self):
        self.assertEqual(hub.env_key({self.NEW: "k1", self.OLD: "k0"}, self.NEW, self.OLD), ("k1", "neu", True))

    def test_missing(self):
        self.assertEqual(hub.env_key({self.NEW: "  ", self.OLD: ""}, self.NEW, self.OLD), ("", "fehlt", False))

    def test_log_lines_without_values(self):
        lines = hub.env_key_log({self.NEW: "geheim1", self.OLD: "geheim0"}, self.NEW, self.OLD)
        self.assertEqual(lines[0], "SMART_HUB_API_KEY: neu")
        self.assertEqual(len(lines), 2)
        self.assertIn("ALT_KEY", lines[1])
        self.assertNotIn("geheim", " ".join(lines))
        self.assertEqual(hub.env_key_log({self.OLD: "x"}, self.NEW, self.OLD), ["SMART_HUB_API_KEY: alt (veraltet)"])
        self.assertEqual(hub.env_key_log({}, self.NEW, self.OLD), ["SMART_HUB_API_KEY: fehlt"])

    def test_without_old_name(self):
        self.assertEqual(hub.env_key({self.OLD: "k0"}, self.NEW), ("", "fehlt", False))
        self.assertEqual(hub.env_key_log({self.NEW: "geheim"}, self.NEW), ["SMART_HUB_API_KEY: neu"])


class TestConnectionTest(Base):
    def test_ok(self):
        rec, key = self.k.create("K", "collage", self.base + "/k")
        KEYS.add(key)
        r = self.k.test(rec["id"])
        self.assertTrue(r["ok"], r)
        self.assertEqual((r["brand"], r["version"], r["instance"], r["jobs"]), ("collage", "0.9.3", "Kiosk Wohnzimmer", 2))
        self.assertIsInstance(r["ms"], int)
        self.assertEqual(CALLS[-1][:3], ("GET", "/k/api/internal/jobs", f"Bearer {key}"))
        self.assertTrue(self.k.public()[0]["last"]["ok"])

    def test_wrong_key(self):
        rec, _ = self.k.create("K", "collage", self.base + "/k")
        r = self.k.test(rec["id"])
        self.assertFalse(r["ok"])
        self.assertIn("401", r["error"])
        self.assertNotIn("hk_", json.dumps(r))

    def test_404_and_unreachable(self):
        rec, _ = self.k.create("K", "collage", self.base + "/old")
        self.assertIn("SMART_HUB_KIOSK_API_KEY", self.k.test(rec["id"])["error"])
        rec2, _ = self.k.create("K2", "puzzle", "http://127.0.0.1:1")
        self.assertIn("nicht erreichbar", self.k.test(rec2["id"])["error"])


class HubTest(Base):
    def src(self, path="/k", key=GOOD, sid="collage"):
        return {"src": sid, "brand": sid, "label": "Collage", "url": self.base + path, "key": key}

    def test_normalize_ignores_unknown(self):
        n = hub.normalize(JOBS)
        self.assertNotIn("secret", n)
        self.assertEqual(len(n["jobs"]), 2)
        j = n["jobs"][0]
        self.assertNotIn("zzz", j)
        self.assertNotIn("foo", j["last"])
        self.assertEqual(j["actions"], ["run", "every"])
        self.assertEqual(n["jobs"][1]["status"], "off")  # unbekannter Status
        q = n["queue"]
        self.assertEqual((q["max"], q["waiting"]), (2, 1))
        self.assertEqual(q["items"][0]["actions"], ["cancel"])
        self.assertNotIn("x", q["items"][0])
        self.assertEqual(q["items"][1]["state"], "waiting")
        self.assertEqual(q["items"][1]["progress"], 1)
        self.assertNotIn("queue", hub.normalize({"api": 1, "jobs": []}))
        self.assertEqual(hub.normalize("Quatsch"), None)

    def test_collect_parallel_and_grey(self):
        t = time.time()
        res = hub.collect([self.src(), self.src("/old", sid="mosaik"), self.src(key="falsch", sid="reels"),
                           self.src("/slow/k", sid="puzzle"), self.src(sid="timelapse") | {"url": "http://127.0.0.1:1"}], timeout=1)
        self.assertLess(time.time() - t, 2.5)
        by = {r["src"]: r for r in res}
        self.assertEqual([r["src"] for r in res], ["collage", "mosaik", "reels", "puzzle", "timelapse"])
        self.assertTrue(by["collage"]["ok"])
        self.assertEqual(by["collage"]["data"]["version"], "0.9.3")
        self.assertNotIn("key", by["collage"])
        self.assertEqual((by["mosaik"]["ok"], by["mosaik"]["reason"]), (False, "bietet noch keine Jobs an"))
        self.assertEqual(by["reels"]["reason"], "Schlüssel abgelehnt")
        self.assertEqual(by["puzzle"]["reason"], "nicht erreichbar")
        self.assertEqual(by["timelapse"]["reason"], "nicht erreichbar")

    def test_control_409_400_202(self):
        s = self.src()
        self.assertEqual(hub.control(s, "run", "render")[0], 409)
        self.assertEqual(hub.control(s, "run", "render")[1]["error"], "läuft schon")
        code, body = hub.control(s, "every", "render", {"minutes": 1})
        self.assertEqual((code, body["error"]), (400, "Takt: 5 bis 1440 Minuten"))
        self.assertEqual(json.loads(CALLS[-1][3]), {"minutes": 1})
        self.assertEqual(hub.control(s, "run", "clean")[0], 202)
        self.assertEqual(hub.control(s, "cancel", "q1")[0], 202)
        self.assertEqual(CALLS[-1][:3], ("POST", "/k/api/internal/queue/q1/cancel", f"Bearer {GOOD}"))
        self.assertEqual(hub.control(s, "cancel", "q9")[0], 404)
        self.assertEqual(hub.control(self.src(sid="x") | {"url": "http://127.0.0.1:1"}, "run", "a")[0], 502)
        with self.assertRaises(ValueError):
            hub.control(s, "run", "../x")

    def test_monitor_fields_and_missing(self):
        data = json.loads(json.dumps(JOBS))
        data["jobs"][0] |= {"paused": True, "paused_since": "2026-12-03T08:00:00", "paused_by": "Roger", "max_secs": 600,
                            "min_every": 5, "max_every": 1440, "at": "07:00", "actions": ["run", "pause"]}
        data["queue"]["recent"] = [{"id": "r1", "title": "Reel Oma", "state": "failed", "error": "Kein Platz", "actions": ["retry", "x"],
                                    "started": "2026-12-03T09:00:00", "ended": "2026-12-03T09:05:00", "secs": 300, "by": "Roger"},
                                   {"id": "r2", "title": "Reel Opa", "state": "done", "actions": ["retry"]},
                                   {"id": "r3", "state": "wild"}, {"id": "../x", "state": "done"}]
        n = hub.normalize(data)
        j = n["jobs"][0]
        self.assertEqual((j["paused"], j["paused_by"], j["max_secs"], j["at"]), (True, "Roger", 600, "07:00"))
        self.assertEqual(j["actions"], ["run", "pause"])
        r = n["queue"]["recent"]
        self.assertEqual([x["id"] for x in r], ["r1", "r2"])
        self.assertEqual((r[0]["error"], r[0]["actions"], r[0]["secs"]), ("Kein Platz", ["retry"], 300))
        self.assertEqual(r[1]["actions"], [])  # nur fehlgeschlagene lassen sich wiederholen
        self.assertNotIn("error", r[1])
        # alter Stand: Felder fehlen -> None («fehlend»), kein Fehler
        old = hub.normalize(JOBS)
        self.assertEqual((old["jobs"][0]["paused"], old["jobs"][0]["max_secs"], old["jobs"][0]["at"]), (None, None, None))
        self.assertIsNone(old["queue"]["recent"])

    def test_pause_and_retry(self):
        s = self.src()
        code, body = hub.control(s, "pause", "render", {"paused": True, "x": 1})
        self.assertEqual((code, body["paused"]), (200, True))
        self.assertEqual((CALLS[-1][1], json.loads(CALLS[-1][3])), ("/k/api/internal/jobs/render/pause", {"paused": True}))
        self.assertEqual(hub.control(s, "pause", "clean", {"paused": False})[0], 409)
        with self.assertRaises(ValueError):
            hub.control(s, "pause", "render", {"paused": "ja"})
        with self.assertRaises(ValueError):
            hub.control(s, "pause", "render")
        self.assertEqual(hub.control(s, "retry", "r1"), (202, {"id": "q7"}))
        self.assertEqual(CALLS[-1][3], b"")
        self.assertEqual(hub.control(s, "retry", "r2")[0], 409)

    def test_runs_since(self):
        hub.runs(self.src(), "", 1000, since="2026-12-03T00:00:00")
        self.assertIn("since=2026-12-03T00%3A00%3A00", CALLS[-1][1])
        self.assertIn("n=1000", CALLS[-1][1])
        self.assertNotIn("job=", CALLS[-1][1])

    def test_runs(self):
        code, data = hub.runs(self.src(), "render", 20)
        self.assertEqual((code, data["runs"][0]["job"]), (200, "render"))
        self.assertIn("job=render", CALLS[-1][1])
        self.assertIn("n=20", CALLS[-1][1])


if __name__ == "__main__":
    unittest.main()
