"""Job Monitor (app/monitor.py): Verlauf, Kennzahlen, Ausreisser, Hängt-Grenze, Probleme, Tagesbericht, Ausfall-Log,
Alarme einmal pro Ereignis, Ansicht-Token, LAN-Prüfung, Anonymisierung. Ohne App und ohne Netz."""
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app")]

import monitor as mon  # noqa: E402

NOW = mon.ts("2026-12-04T12:00:00+01:00")


def at(hours_ago):
    return mon.iso(NOW - hours_ago * 3600)


def run(job, hours_ago, secs=60, ok=True, errors=()):
    return {"job": job, "start": at(hours_ago), "end": at(hours_ago - secs / 3600), "secs": secs, "ok": ok,
            "trigger": "zeitplan", "summary": "s", "errors": list(errors), "details": ["weg"]}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.st = mon.Store(self.dir)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)


class StoreTest(Base):
    def test_ingest_dedupe_cursor_reload(self):
        runs = [run("render", 2), run("render", 1, ok=False, errors=["kaputt", "zwei"])]
        self.assertEqual(self.st.ingest("collage", runs, now=NOW), 2)
        self.assertEqual(self.st.ingest("collage", runs, now=NOW), 0)  # doppelt
        self.assertEqual(self.st.ingest("mosaik", runs[:1], now=NOW), 1)  # andere Quelle zählt
        self.assertEqual(mon.ts(self.st.cursor("collage")), mon.ts(at(1)))
        r = [x for x in self.st.rows if x["src"] == "collage"][-1]
        self.assertEqual((r["ok"], r["errors"], r["error"]), (False, 2, "kaputt"))
        self.assertNotIn("details", r)
        again = mon.Store(self.dir)
        self.assertEqual(len(again.rows), 3)
        self.assertEqual(again.ingest("collage", runs, now=NOW), 0)

    def test_ok_true_but_errors_is_failure_and_junk_ignored(self):
        self.st.ingest("x", [run("a", 1, ok=True, errors=["e"]), {"job": 5}, "quatsch", {"job": "b", "start": "nie"}], now=NOW)
        self.assertEqual([r["ok"] for r in self.st.rows], [False])

    def test_recent_orders(self):
        rec = [{"id": "r1", "title": "Reel Oma", "state": "failed", "error": "Kein Platz", "ended": at(3), "secs": 10},
               {"id": "r2", "title": "Reel Opa", "state": "done", "ended": at(2)}]
        self.assertEqual(self.st.ingest("reels", recent=rec, now=NOW), 2)
        self.assertEqual(self.st.ingest("reels", recent=rec, now=NOW), 0)
        o = self.st.rows[0]
        self.assertEqual((o["kind"], o["state"], o["error"]), ("auftrag", "failed", "Kein Platz"))
        self.assertEqual(self.st.rows[1]["error"], "")

    def test_prune_90_days(self):
        self.st.ingest("x", [run("a", 24 * 89), run("a", 1)], now=NOW)
        self.assertEqual(self.st.prune(NOW + 2 * 86400), 1)
        self.assertEqual(len(mon.Store(self.dir).rows), 1)
        self.assertEqual(self.st.prune(NOW + 2 * 86400), 0)  # heute schon
        # älter als 90 Tage wird gar nicht erst übernommen
        self.assertEqual(self.st.ingest("x", [run("a", 24 * 91)], now=NOW), 0)

    def test_prune_outages_iso(self):  # Ausfälle tragen ISO-Zeiten; alte fallen weg, offene und neue bleiben
        self.st.outage("k1", "Alt", True, "down", now=NOW - 95 * 86400)
        self.st.outage("k1", "Alt", True, "up", now=NOW - 94 * 86400)
        self.st.outage("k2", "Neu", True, "down", now=NOW - 3600)
        self.st.outage("k3", "Offen", True, "down", now=NOW - 100 * 86400)
        self.st.prune(NOW, force=True)
        self.assertEqual(sorted(o["src"] for o in self.st.cfg["outages"]), ["k2", "k3"])

    def test_settings(self):
        self.assertEqual(self.st.settings(), mon.SETTINGS)
        self.assertTrue(self.st.settings()["down_kiosk"])
        self.assertFalse(self.st.settings()["down_brand"])
        self.st.set_settings({"down_brand": True})
        self.assertTrue(mon.Store(self.dir).settings()["down_brand"])
        for bad in ({"x": True}, {"hang": "ja"}, []):
            with self.assertRaises(ValueError):
                self.st.set_settings(bad)

    def test_broken_cfg(self):
        with open(os.path.join(self.dir, "monitor.json"), "w") as f:
            f.write('{"settings": {"hang": "ja", "late": true}, "view": 5, "outages": {}}')
        s = mon.Store(self.dir)
        self.assertEqual((s.settings()["hang"], s.settings()["late"]), (False, True))
        self.assertEqual((s.view()["on"], s.outages()), (False, []))

    def test_alert_once(self):
        self.assertFalse(self.st.alert_once("hang", "x/a"))  # Schalter aus
        self.st.set_settings({"hang": True})
        self.assertTrue(self.st.alert_once("hang", "x/a"))
        self.assertFalse(self.st.alert_once("hang", "x/a"))
        self.st.alert_clear("hang", {"x/b"})
        self.assertTrue(self.st.alert_once("hang", "x/a"))

    def test_outages(self):
        self.st.outage("kiosk_1", "Kiosk", True, "down", now=NOW - 3600)
        self.st.outage("kiosk_1", "Kiosk", True, "down", now=NOW - 1800)  # doppelt: bleibt einer
        self.st.outage("kiosk_1", "Kiosk", True, "up", now=NOW - 600)
        self.st.outage("kiosk_1", "Kiosk", True, "up", now=NOW)
        o = self.st.outages()
        self.assertEqual(len(o), 1)
        self.assertEqual(o[0]["mins"], 50)
        self.assertEqual(o[0]["kiosk"], True)

    def test_view_token(self):
        self.assertFalse(self.st.view_check("x"))
        tok = self.st.view_create("Roger")
        self.assertTrue(self.st.view_check(tok))
        with open(os.path.join(self.dir, "monitor.json"), encoding="utf-8") as f:
            raw = f.read()
        self.assertNotIn(tok, raw)  # nur der Hash liegt in der Datei
        self.assertTrue(mon.Store(self.dir).view_check(tok))
        self.assertEqual(self.st.view()["by"], "Roger")
        new = self.st.view_create()
        self.assertFalse(self.st.view_check(tok))
        self.assertTrue(self.st.view_check(new))
        self.st.view_delete()
        self.assertFalse(self.st.view_check(new))
        for bad in (None, "", 5, "x" * 200):
            self.assertFalse(self.st.view_check(bad))


class LanTest(unittest.TestCase):
    def test_lan(self):
        self.assertTrue(mon.lan_ok("10.0.0.55", {}))
        self.assertTrue(mon.lan_ok("127.0.0.1", {}))
        self.assertTrue(mon.lan_ok("::ffff:10.0.0.55", {}))
        self.assertFalse(mon.lan_ok("8.8.8.8", {}))
        self.assertFalse(mon.lan_ok("10.0.0.30", {}, proxies=["10.0.0.30"]))
        self.assertFalse(mon.lan_ok("::ffff:10.0.0.30", {}, proxies=["10.0.0.30"]))
        self.assertFalse(mon.lan_ok("172.18.0.1", {}, proxies=["172.18.0.1"]))
        self.assertFalse(mon.lan_ok("10.0.0.55", {"X-Forwarded-For": "1.2.3.4"}))
        self.assertFalse(mon.lan_ok("10.0.0.55", {"X-Real-IP": "10.0.0.55"}))
        self.assertFalse(mon.lan_ok("10.0.0.55", {"Forwarded": "for=1.2.3.4"}))
        self.assertFalse(mon.lan_ok("kein", {}))


class MetricsTest(Base):
    def test_metrics_sort_and_trend(self):
        rs = [run("a", h, secs=s) for h, s in ((1, 10), (2, 20), (3, 30), (4, 40))] + [run("a", 5, ok=False, errors=["boom"])]
        rs += [run("a", 24 * 8, secs=10), run("a", 24 * 9, ok=False, errors=["alt"])]  # Vorperiode
        self.st.ingest("x", rs, now=NOW)
        self.st.ingest("y", [run("b", 1, secs=100), run("b", 2, secs=900)], now=NOW)
        m = mon.metrics(self.st.rows, NOW, 7)
        self.assertEqual([(x["src"], x["job"]) for x in m], [("x", "a"), ("y", "b")])
        a = m[0]
        self.assertEqual((a["runs"], a["errors"], a["rate"]), (5, 1, 0.2))
        self.assertEqual(a["median"], 30)
        self.assertEqual(a["p90"], 60)
        self.assertEqual(a["last_error"]["text"], "boom")
        self.assertEqual(a["trend"], {"runs": 3, "rate": -0.3, "median": -5.0})
        self.assertIsNone(m[1]["trend"])
        self.assertEqual(len(mon.metrics(self.st.rows, NOW, 30)), 2)

    def test_outliers_and_timeline(self):
        rs = [run("a", 30 - i, secs=10) for i in range(6)] + [run("a", 20, secs=31), run("a", 19, secs=29)]
        self.st.ingest("x", rs, now=NOW)
        self.st.ingest("x", recent=[{"id": "r1", "title": "T", "state": "failed", "ended": at(1)}], now=NOW)
        tl = mon.timeline(self.st.rows, NOW, 7)
        self.assertEqual([r["outlier"] for r in tl if r["kind"] == "lauf"], [False] * 6 + [True, False])
        self.assertEqual(tl[-1]["kind"], "auftrag")
        self.assertFalse(tl[-1]["ok"])
        self.assertEqual(mon.outlier_flags([{"secs": 1}] * 4 + [{"secs": 100}]), [False] * 5)  # zu wenig davor

    def test_hang_limit(self):
        self.assertEqual(mon.hang_limit({"max_secs": 120}, []), 120)
        self.assertEqual(mon.hang_limit({}, []), 3600)
        self.assertEqual(mon.hang_limit({}, [{"secs": 60}] * 3), 1800)
        self.assertEqual(mon.hang_limit({"max_secs": None}, [{"secs": 1000}] * 3), 3000)


def src(sid="collage", label="Collage", jobs=(), ok=True, kiosk=False, **kw):
    return {"src": sid, "label": label, "brand": kw.pop("brand", sid), "kiosk": kiosk, "ok": ok,
            "data": {"jobs": list(jobs)} if ok else None, **kw}


class ProblemTest(Base):
    def test_problems(self):
        jobs = [{"key": "e", "name": "Fehlerjob", "status": "error", "errors": 2, "last": {"end": at(1), "errors": ["Disk voll"]}},
                {"key": "l", "name": "Spät", "status": "late", "next": at(2)},
                {"key": "h", "name": "Hänger", "status": "running", "running": True, "started": at(2), "max_secs": 600},
                {"key": "r", "name": "Läuft", "status": "running", "running": True, "started": at(0.1)},
                {"key": "b", "name": "Verzug", "status": "ok", "next": at(1)},
                {"key": "p", "name": "Pausiert", "status": "error", "paused": True},
                {"key": "o", "name": "Gut", "status": "ok", "next": at(-1)}]
        srcs = [src(jobs=jobs),
                src("mosaik", "Mosaik", ok=False, reason="Schlüssel abgelehnt"),
                src("reels", "Reels", ok=False, reason="nicht erreichbar", status="online"),  # unter der Schwelle
                src("timelapse", "Face-Timelapse", ok=False, reason="nicht erreichbar", status="offline", lastErr={"when": at(1)}),
                src("puzzle", "Puzzle", ok=False, reason="bietet noch keine Jobs an"),
                src("events", "Events", ok=False, reason="kein Schlüssel")]
        self.st.ingest("collage", recent=[{"id": "r1", "title": "Reel Oma", "state": "failed", "ended": at(3)},
                                          {"id": "r0", "title": "Alt", "state": "failed", "ended": at(30)}], now=NOW)
        p = mon.problems(srcs, self.st.rows, NOW)
        got = {(x["src"], x["job"], x["what"]): x for x in p}
        self.assertEqual(set(got), {("collage", "e", "error"), ("collage", "l", "late"), ("collage", "h", "hang"),
                                    ("collage", "b", "behind"), ("mosaik", "", "key"), ("timelapse", "", "unreachable"),
                                    ("collage", "r1", "order")})
        self.assertEqual(got[("collage", "e", "error")]["text"], "Fehler: Disk voll")
        self.assertEqual(got[("collage", "h", "hang")]["text"], "hängt seit 2 h 0 min")
        self.assertFalse(got[("collage", "b", "behind")]["severe"])
        self.assertEqual(p[-1]["what"], "behind")  # orange zuletzt

    def test_report(self):
        self.assertIsNone(mon.report([], [], now=NOW))
        self.st.ingest("x", [run("a", 2, ok=False, errors=["e"]), run("a", 3, ok=False), run("a", 30, ok=False)], now=NOW)
        probs = [{"src": "y", "label": "Mosaik", "kiosk": False, "job": "r", "name": "Rendern", "what": "behind",
                  "text": "im Verzug seit 20 min", "severe": False, "since": None}]
        outs = [{"src": "kiosk_1", "label": "Kiosk Stube", "start": at(5), "end": at(4), "mins": 60}]
        r = mon.report(probs, self.st.rows, outs, labels={"x": "Collage"}, names={("x", "a"): "Rendern"}, now=NOW)
        self.assertEqual(r["title"], "Smart Albums: 3 Probleme in den letzten 24 h")
        self.assertEqual(r["message"].split("\n"), ["Collage · Rendern: 2 Läufe mit Fehler, zuletzt: e", "Kiosk Stube: war 60 min nicht erreichbar",
                                                    "Mosaik · Rendern: im Verzug seit 20 min"])
        self.assertEqual((r["prio"], r["tags"]), (4, ["warning"]))
        # Ausreisser der letzten 24 h stehen im Bericht (orange)
        self.st.ingest("z", [run("c", 30 - i, secs=60) for i in range(6)] + [run("c", 1, secs=600)], now=NOW)
        r = mon.report([], self.st.rows, now=NOW)
        self.assertIn("z · c: dauerte 10 min statt üblich 60 s", r["message"])
        many = [dict(probs[0], job=str(i), name=f"J{i}") for i in range(12)]
        r = mon.report(many, [], now=NOW)
        self.assertEqual(r["prio"], 3)
        self.assertEqual(r["message"].split("\n")[-1], "und 2 weitere")
        self.assertEqual(len(r["message"].split("\n")), 11)
        self.assertEqual(mon.report(many[:1], [], now=NOW)["title"], "Smart Albums: 1 Problem in den letzten 24 h")

    def test_anonymize(self):
        jobs = [{"key": "e", "name": "Rendern", "status": "error", "last": {"end": at(1), "ok": False, "summary": "geheim", "errors": ["Pfad /x"]},
                 "actions": ["run"]}]
        srcs = [src(jobs=jobs), src("kiosk_a", "Kiosk Stube", kiosk=True, brand="collage", jobs=jobs),
                src("kiosk_b", "Kiosk Büro", kiosk=True, brand="collage", ok=False, status="offline")]
        probs = [{"src": "kiosk_a", "label": "Kiosk Stube", "job": "r1", "name": "Reel Oma", "what": "order",
                  "text": "Auftrag fehlgeschlagen: Reel Oma", "severe": True},
                 {"src": "collage", "label": "Collage", "job": "e", "name": "Rendern", "what": "error", "text": "Fehler: Pfad /x", "severe": True}]
        v = mon.anonymize(srcs, probs, {"collage": "Collage"}, now=NOW)
        raw = json.dumps(v, ensure_ascii=False)
        for secret in ("Stube", "Büro", "geheim", "Pfad", "Reel Oma", "actions", "rate", "median"):
            self.assertNotIn(secret, raw)
        self.assertEqual([t["name"] for t in v["tiles"]], ["Collage", "Collage-Kiosk 1", "Collage-Kiosk 2"])
        self.assertEqual(v["problems"][0], {"source": "Collage-Kiosk 1", "name": "", "text": "Auftrag fehlgeschlagen", "severe": True})
        self.assertEqual(v["problems"][1]["text"], "Fehler")


if __name__ == "__main__":
    unittest.main()
