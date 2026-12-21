"""Job Monitor in app/jobs.py: Pausieren (übersteht Neustart), runs?since (strikt), feste Uhrzeit, queue.recent,
Tagesdateien über 90 Tage, runs?day und days.
Schnell und ohne App."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app")]

import jobs as jobmod  # noqa: E402


def quiet(*a, **k):
    pass


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.audits = []

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self, pause_api=True):
        j = jobmod.Jobs(self.dir, 30, quiet, pause_api=pause_api, audit=lambda who, what: self.audits.append((who, what)))
        j.add("sync", "Sync", "Alben", lambda: {"summary": "ok"})
        j.add("links", "Links", "jede Minute", lambda: {}, kind="fest", every=1)
        j.add("creator", "Album Creator", "extern", None, kind="extern")
        j.add("report", "Tagesbericht", "Bericht", lambda: {"summary": "Bericht"}, at="07:00")
        return j

    def job(self, j, key):
        return next(x for x in j.api("smart", "1.0")["jobs"] if x["key"] == key)


class Pause(Base):
    def test_pause_survives_restart(self):
        j = self.make()
        out = j.set_paused("sync", True, by="Roger")
        self.assertTrue(out["paused"])
        self.assertEqual(out["paused_by"], "Roger")
        self.assertEqual(out["status"], "off")
        self.assertIsNone(out["next"])
        self.assertIn("pause", out["actions"])
        j2 = self.make()  # Neustart: liest jobs.json
        x = self.job(j2, "sync")
        self.assertTrue(x["paused"])
        self.assertEqual(x["paused_since"], out["paused_since"])
        self.assertEqual(x["status"], "off")
        j2.set_paused("sync", False, by="Roger")
        x = self.job(self.make(), "sync")
        self.assertFalse(x["paused"])
        self.assertIsNone(x["paused_since"])
        self.assertNotEqual(x["status"], "off")

    def test_audit_only_on_change(self):
        j = self.make()
        j.set_paused("sync", True, by="Roger")
        j.set_paused("sync", True, by="Roger")
        j.set_paused("sync", False)
        self.assertEqual(self.audits, [("Roger", "Job ‹Sync› pausiert"), ("Smart Albums", "Job ‹Sync› fortgesetzt")])

    def test_not_pausable(self):
        j = self.make()
        for key in ("links", "creator", "nope"):
            with self.assertRaises(ValueError):
                j.set_paused(key, True)
        with self.assertRaises(ValueError):
            j.set_paused("sync", "ja")
        self.assertNotIn("pause", self.job(j, "links")["actions"])
        self.assertNotIn("paused", self.job(j, "links"))
        self.assertIn("pause", self.job(j, "report")["actions"])

    def test_without_pause_api_contract_unchanged(self):
        j = self.make(pause_api=False)
        x = self.job(j, "sync")
        self.assertEqual(x["actions"], ["run", "every", "at"])
        self.assertNotIn("paused", x)

    def test_loop_and_watch_skip_paused(self):
        j = self.make()
        j.set_paused("sync", True)
        st = j.state["sync"]
        st["next"] = time.time() - 1
        st["late"] = True
        j._watch()
        self.assertFalse(st["late"])
        self.assertIsNone(self.job(j, "sync")["next"])
        # pausiert läuft nie, auch nicht von Hand (17.12.2026)
        with self.assertRaises(jobmod.JobPaused):
            j.run_now("sync")

    def test_resume_sets_next(self):
        j = self.make()
        j.set_paused("sync", True)
        j.set_paused("sync", False)
        self.assertGreater(j.state["sync"]["next"], time.time())
        j.set_paused("report", True)
        j.set_paused("report", False)
        n = datetime.fromtimestamp(j.state["report"]["next"])
        self.assertEqual((n.hour, n.minute), (7, 0))


class History(Base):
    def setUp(self):
        super().setUp()
        base = (datetime.now() - timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0).astimezone()
        with open(os.path.join(self.dir, "job-runs.jsonl"), "w", encoding="utf-8") as f:
            for i in range(10):
                t = (base + timedelta(minutes=i)).isoformat(timespec="seconds")
                f.write(json.dumps({"job": "sync" if i % 2 == 0 else "links", "start": t, "end": t, "ok": True}) + "\n")
        self.base = base

    def test_since_strict(self):
        j = self.make()
        since = (self.base + timedelta(minutes=4)).isoformat(timespec="seconds")
        rs = j.history(since=since)["runs"]
        self.assertEqual(len(rs), 5)  # Minuten 5..9, nicht 4
        self.assertTrue(rs[0]["start"] > rs[-1]["start"])
        self.assertEqual(len(j.history("sync", since=since)["runs"]), 2)  # 6, 8

    def test_since_naive_is_local(self):
        j = self.make()
        naive = (self.base + timedelta(minutes=4)).replace(tzinfo=None).isoformat(timespec="seconds")
        self.assertEqual(len(j.history(since=naive)["runs"]), 5)
        utc = (self.base + timedelta(minutes=4)).astimezone(jobmod.datetime.now().astimezone().tzinfo).isoformat()
        self.assertEqual(len(j.history(since=utc)["runs"]), 5)

    def test_bad_since(self):
        with self.assertRaises(ValueError):
            self.make().history(since="gestern")

    def test_runs_args(self):
        f = jobmod.Jobs.runs_args
        self.assertEqual(f(), ("", 100, None))
        self.assertEqual(f("sync", "5"), ("sync", 5, None))
        self.assertEqual(f(since="2026-12-04T10:00:00"), ("", 1000, "2026-12-04T10:00:00"))
        self.assertEqual(f(n="1000", since="2026-12-04T10:00:00Z")[1], 1000)
        for bad in ({"n": "101"}, {"n": "0"}, {"n": "x"}, {"n": "1001", "since": "2026-12-04"}, {"since": "bald"}):
            with self.assertRaises(ValueError, msg=bad):
                f(**bad)


class FixedTime(Base):
    def test_next_at(self):
        now = datetime(2026, 12, 4, 6, 59, 30).timestamp()
        self.assertEqual(datetime.fromtimestamp(jobmod._next_at("07:00", now)), datetime(2026, 12, 4, 7, 0))
        now = datetime(2026, 12, 4, 7, 0, 0).timestamp()
        self.assertEqual(datetime.fromtimestamp(jobmod._next_at("07:00", now)), datetime(2026, 12, 5, 7, 0))
        for bad in ("7", "24:00", "07:60", "", None, "abc"):
            with self.assertRaises(ValueError):
                jobmod._hm(bad)
        self.assertEqual(jobmod._hm("7:05"), (7, 5))

    def test_report_job(self):
        j = self.make()
        x = self.job(j, "report")
        self.assertEqual(x["kind"], "fest")
        self.assertEqual(x["at"], "07:00")
        self.assertEqual(x["actions"], ["run", "every", "at", "pause"])
        self.assertIsNotNone(x["next"])
        self.assertEqual(j.set_at("report", "6:30", by="Roger"), "06:30")
        self.assertEqual(self.job(self.make(), "report")["at"], "06:30")  # übersteht Neustart
        self.assertIn(("Roger", "Job ‹Tagesbericht› Uhrzeit 06:30"), self.audits)
        j.add("fixed", "Fest", "", lambda: {}, switch=False)
        self.assertEqual(self.job(j, "fixed")["actions"], ["run", "every", "pause"])
        with self.assertRaises(ValueError):
            j.set_at("fixed", "07:00")
        with self.assertRaises(ValueError):
            j.set_at("links", "07:00")
        with self.assertRaises(ValueError):
            j.set_at("report", "25:00")
        self.assertNotIn("at", self.job(j, "sync"))

    def test_notify_ok_allowed(self):
        j = self.make()
        self.assertTrue(j.set_notify("report", ok=True)["ok"])

    def test_loop_starts_due_report(self):
        j = jobmod.Jobs(self.dir, 0, quiet, tick=0.05)
        hits = []
        j.add("report", "Tagesbericht", "", lambda: hits.append(1) or {}, at="07:00")
        j.state["report"]["next"] = time.time() - 1
        import threading
        threading.Thread(target=j.loop, daemon=True).start()
        for _ in range(60):
            if hits and not j.state["report"]["running"]:
                break
            time.sleep(0.05)
        self.assertEqual(hits, [1])
        n = datetime.fromtimestamp(j.state["report"]["next"])
        self.assertEqual((n.hour, n.minute), (7, 0))
        self.assertGreater(j.state["report"]["next"], time.time())


class Switch(Base):
    """Häufigkeit ↔ feste Uhrzeit umschalten (Mockup Job Monitor, abgenommen 04.12.2026)."""

    def test_every_to_at_and_back(self):
        j = self.make()
        self.assertEqual(j.set_at("sync", "05:15", by="Roger"), "05:15")
        x = self.job(j, "sync")
        self.assertEqual((x["kind"], x["at"], x["every"]), ("fest", "05:15", 1440))
        n = datetime.fromtimestamp(j.state["sync"]["next"])
        self.assertEqual((n.hour, n.minute), (5, 15))
        self.assertEqual(self.job(self.make(), "sync")["at"], "05:15")  # übersteht Neustart
        j.set_every("sync", 60)
        x = self.job(j, "sync")
        self.assertEqual((x["kind"], x["every"]), ("takt", 60))
        self.assertNotIn("at", x)
        self.assertLess(j.state["sync"]["next"], time.time() + 3601)
        j.set_at("sync", None)  # nur umschalten: alte Uhrzeit bleibt
        self.assertEqual(self.job(j, "sync")["at"], "05:15")
        j.set_every("sync", None)  # nur umschalten: alter Takt bleibt
        self.assertEqual(self.job(j, "sync")["every"], 60)
        j.add("fresh", "Neu", "", lambda: {})
        j.set_every("fresh", None)
        self.assertEqual(self.job(j, "fresh")["every"], 30)  # Vorgabe der Marke
        j.set_at("fresh", None)
        self.assertEqual(self.job(j, "fresh")["at"], jobmod.DEFAULT_AT)

    def test_at_job_to_every(self):
        j = self.make()
        j.set_every("report", 360)
        x = self.job(j, "report")
        self.assertEqual((x["kind"], x["every"]), ("takt", 360))
        self.assertNotIn("at", x)
        j2 = self.make()
        self.assertEqual(self.job(j2, "report")["kind"], "takt")  # übersteht Neustart
        j2.set_at("report", "07:30")
        self.assertEqual(self.job(j2, "report")["at"], "07:30")

    def test_default_at_and_not_switchable(self):
        j = self.make()
        j.cfg["mode"]["sync"] = "at"
        self.assertEqual(j.at("sync"), jobmod.DEFAULT_AT)
        for key in ("links", "creator"):
            with self.assertRaises(ValueError):
                j.set_every(key, 15)
            self.assertNotIn("at", self.job(j, key)["actions"])

    def test_loop_follows_mode(self):
        j = jobmod.Jobs(self.dir, 0, quiet, tick=0.05)
        hits = []
        j.add("sync", "Sync", "", lambda: hits.append(1) or {})
        j.set_at("sync", "07:00")
        j.state["sync"]["next"] = time.time() - 1
        import threading
        threading.Thread(target=j.loop, daemon=True).start()
        for _ in range(60):
            if hits and not j.state["sync"]["running"]:
                break
            time.sleep(0.05)
        self.assertEqual(hits, [1])
        n = datetime.fromtimestamp(j.state["sync"]["next"])
        self.assertEqual((n.hour, n.minute), (7, 0))


class Recent(unittest.TestCase):
    def test_filter_sort_limit(self):
        now = datetime(2026, 12, 4, 12, 0).timestamp()
        items = [{"id": f"q{i}", "title": f"T{i}", "kind": "reel", "by": "Roger", "state": "done",
                  "started": datetime.fromtimestamp(now - i * 3600).isoformat(), "ended": datetime.fromtimestamp(now - i * 3600 + 60).isoformat(),
                  "secs": 60, "x": "weg"} for i in range(30)]
        items.append({"id": "old", "state": "done", "ended": datetime.fromtimestamp(now - 8 * 86400).isoformat()})
        items.append({"id": "run", "state": "running", "ended": datetime.fromtimestamp(now).isoformat()})
        out = jobmod.recent_items(items, now=now)
        self.assertEqual(len(out), 20)
        self.assertEqual(out[0]["id"], "q0")
        self.assertEqual(set(out[0]), {"id", "title", "kind", "by", "started", "ended", "secs", "state", "actions"})
        self.assertNotIn("old", [r["id"] for r in out])

    def test_failed_guest_and_clean(self):
        now = time.time()
        end = datetime.fromtimestamp(now).astimezone().isoformat()
        err = ("Fehler in /srv/PHOTO_TOOLS/reels/mama.mp4 von roger@example.com via http://10.0.0.1:2283/api "
               "Bearer abcdefgh token=xyz 10.0.0.5 C:\\Users\\x\\y.txt " + "A" * 40)
        out = jobmod.recent_items([
            {"id": "f", "title": "Puzzle Lisa", "by": "Lisa", "guest": True, "state": "failed", "ended": end, "error": err, "retry": True},
            {"id": "c", "title": "X", "state": "cancelled", "ended": end, "error": "egal"},
        ], now=now, guest_title="Puzzle (Gast)")
        f = next(r for r in out if r["id"] == "f")
        self.assertEqual((f["title"], f["by"], f["actions"]), ("Puzzle (Gast)", "Gast", ["retry"]))
        for leak in ("/srv", "PHOTO_TOOLS", "example.com", "10.0.0.1", "abcdefgh", "xyz", "10.0.0.5", "Users", "A" * 40):
            self.assertNotIn(leak, f["error"], leak)
        c = next(r for r in out if r["id"] == "c")
        self.assertNotIn("error", c)
        self.assertEqual(c["actions"], [])


def run(job, t, ok=True, secs=2.0):
    s = t.astimezone().isoformat(timespec="seconds")
    return {"job": job, "start": s, "end": s, "secs": secs, "ok": ok, "summary": "", "errors": [] if ok else ["x"], "details": []}


class Days(Base):
    def day(self, back):
        return (datetime.now() - timedelta(days=back)).strftime("%Y-%m-%d")

    def write_day(self, back, runs):
        os.makedirs(os.path.join(self.dir, "job-runs"), exist_ok=True)
        with open(os.path.join(self.dir, "job-runs", self.day(back) + ".jsonl"), "a", encoding="utf-8") as f:
            for r in runs:
                f.write(json.dumps(r) + "\n")

    def at(self, back, h, m=0, s=0):
        return (datetime.now() - timedelta(days=back)).replace(hour=h, minute=m, second=s, microsecond=0)

    def test_migrate_old_file(self):
        with open(os.path.join(self.dir, "job-runs.jsonl"), "w", encoding="utf-8") as f:
            for back in (0, 1, 1, 95):
                f.write(json.dumps(run("sync", self.at(back, 9))) + "\n")
        j = self.make()
        self.assertFalse(os.path.exists(os.path.join(self.dir, "job-runs.jsonl")))
        self.assertTrue(os.path.exists(os.path.join(self.dir, "job-runs.jsonl.bak")))
        self.assertEqual(sorted(os.listdir(os.path.join(self.dir, "job-runs"))), [self.day(1) + ".jsonl", self.day(0) + ".jsonl"])
        self.assertEqual(len(j.history("sync")["runs"]), 3)
        self.assertIsNotNone(self.job(j, "sync")["last"])
        self.assertEqual(len(self.make().history("sync")["runs"]), 3)  # zweiter Start übernimmt nichts doppelt

    def test_prune_90_days(self):
        self.write_day(89, [run("sync", self.at(89, 12))])
        self.write_day(90, [run("sync", self.at(90, 12))])
        j = self.make()
        names = os.listdir(os.path.join(self.dir, "job-runs"))
        self.assertIn(self.day(89) + ".jsonl", names)
        self.assertNotIn(self.day(90) + ".jsonl", names)
        self.assertEqual(j.history(day=self.day(90))["runs"], [])  # ausserhalb: leer, kein Fehler
        self.assertEqual(len(j.history(day=self.day(89))["runs"]), 1)

    def test_day_query(self):
        self.write_day(2, [run("sync", self.at(2, 8)), run("links", self.at(2, 9)), run("sync", self.at(2, 23, 59, 59))])
        self.write_day(1, [run("sync", self.at(1, 0, 0, 1))])
        j = self.make()
        rs = j.history(day=self.day(2))["runs"]
        self.assertEqual(len(rs), 3)
        self.assertTrue(rs[0]["start"] > rs[1]["start"] > rs[2]["start"])
        self.assertEqual(len(j.history("sync", day=self.day(2))["runs"]), 2)
        self.assertEqual(j.history(day=self.day(-1))["runs"], [])  # Zukunft
        with self.assertRaises(ValueError):
            j.history(day=self.day(2), since="2026-12-01T00:00:00")
        with self.assertRaises(ValueError):
            j.history(day="2026-02-30")

    def test_days(self):
        self.write_day(3, [run("sync", self.at(3, 8), secs=1.5), run("sync", self.at(3, 9), ok=False, secs=2.5),
                           run("links", self.at(3, 10), secs=1)])
        self.write_day(1, [run("links", self.at(1, 8))])
        j = self.make()
        self.assertEqual(j.days()["days"], [{"day": self.day(1), "runs": 1, "errors": 0, "duration": 2.0},
                                            {"day": self.day(3), "runs": 3, "errors": 1, "duration": 5.0}])
        self.assertEqual(j.days("sync")["days"], [{"day": self.day(3), "runs": 2, "errors": 1, "duration": 4.0}])
        self.assertEqual(j.days("nope")["days"], [])
        j.days()  # Zwischenspeicher für heute anlegen
        j._add_run(run("sync", self.at(0, 0, 0, 5), ok=False))
        self.assertEqual(j.days("sync")["days"][0], {"day": self.day(0), "runs": 1, "errors": 1, "duration": 2.0})

    def test_memory_50_per_job_history_from_disk(self):
        base = self.at(0, 0, 1)
        self.write_day(1, [run("links", self.at(1, 12))])
        self.write_day(0, [run("sync", base + timedelta(seconds=i)) for i in range(60)])
        j = self.make()
        self.assertEqual(len(j.recent["sync"]), 50)
        self.assertEqual(j.state["sync"]["last"]["start"], (base + timedelta(seconds=59)).astimezone().isoformat(timespec="seconds"))
        self.assertEqual(len(j.history("sync")["runs"]), 60)
        rs = j.history(n=61)["runs"]
        self.assertEqual((len(rs), rs[-1]["job"]), (61, "links"))  # über den Tageswechsel
        self.assertEqual(len(j.runs), 51)

    def test_since_reaches_back_on_disk(self):
        self.write_day(10, [run("sync", self.at(10, 12))])
        self.write_day(0, [run("sync", self.at(0, 0, 0, 1))])
        j = self.make()
        since = self.at(11, 0).astimezone().isoformat(timespec="seconds")
        self.assertEqual(len(j.history(since=since)["runs"]), 2)

    def test_runs_query(self):
        f = jobmod.Jobs.runs_query
        self.assertEqual(f({"job": ["sync"], "day": ["2026-12-04"]}), {"key": "sync", "day": "2026-12-04"})
        self.assertEqual(f({}), {"key": "", "n": 100, "since": None})
        self.assertEqual(f({"n": ["5"], "since": ["2026-12-04T10:00:00"]}), {"key": "", "n": 5, "since": "2026-12-04T10:00:00"})
        for bad in ({"day": "2026-12-04", "since": "2026-12-04T10:00:00"}, {"day": "2026-12-04", "n": "5"},
                    {"day": "04.12.2026"}, {"day": "2026-13-01"}, {"n": "0"}):
            with self.assertRaises(ValueError, msg=bad):
                f(bad)
        self.assertEqual(jobmod.Jobs.days_query({"job": ["sync"]}), {"key": "sync"})
        self.assertEqual(jobmod.Jobs.days_query({}), {"key": ""})


if __name__ == "__main__":
    unittest.main()
