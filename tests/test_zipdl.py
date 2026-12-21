"""ZIP-Downloads (app/zipdl.py, 1.0.183): Namen, Ablauf, Passwort, Aufräumen, Grenzen, Ort entfernen. Schnell und ohne App."""
import io
import json
import os
import shutil
import struct
import sys
import tempfile
import time
import unittest
import zipfile
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app")]

import zipdl  # noqa: E402


def fake_fetch(item, content):
    if item["asset"] == "bad":
        raise ValueError("kaputt")
    if item["asset"] == "skip":
        return None
    data = b"DATA" + item["asset"].encode()
    return io.BytesIO(data), ".heic" if item["asset"].startswith("h") else ".jpg", item.get("day") or "", len(data)


def wait(store, zid):
    for _ in range(100):
        if store.get(zid)["status"] in ("ready", "error"):
            return store.get(zid)
        time.sleep(0.02)
    return store.get(zid)


def exif_jpeg():
    """Kleines JPEG mit EXIF: IFD0 mit Orientation und GPS-Zeiger, GPS-IFD mit Breitengrad (RATIONAL x3), plus XMP."""
    e = "<"
    ifd0 = 8
    gps = ifd0 + 2 + 2 * 12 + 4
    lat = gps + 2 + 2 * 12 + 4
    t = bytearray(b"II*\x00" + struct.pack(e + "I", ifd0))
    t += struct.pack(e + "H", 2) + struct.pack(e + "HHII", 0x0112, 3, 1, 6) + struct.pack(e + "HHII", 0x8825, 4, 1, gps) + bytes(4)
    t += struct.pack(e + "H", 2) + struct.pack(e + "HHI", 0x0001, 2, 2) + b"N\x00\x00\x00" + struct.pack(e + "HHII", 0x0002, 5, 3, lat) + bytes(4)
    t += struct.pack(e + "6I", 47, 1, 22, 1, 1234, 100)
    app1 = b"Exif\x00\x00" + bytes(t)
    xmp = b"http://ns.adobe.com/xap/1.0/\x00<x:xmpmeta>GPSLatitude 47,22N</x:xmpmeta>"
    seg = lambda m, b: b"\xff" + bytes([m]) + struct.pack(">H", len(b) + 2) + b  # noqa: E731
    return b"\xff\xd8" + seg(0xE1, app1) + seg(0xE1, xmp) + seg(0xDB, bytes(65)) + b"\xff\xda\x00\x08" + bytes(6) + b"PIXELS\xff\xd9"


class ZipTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = zipdl.Store(self.dir, fake_fetch, lambda *a: None, max_gb=1, total_gb=2)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self, items, **kw):
        kw.setdefault("password", "geheim-123")
        return self.store.create("Test", items, **kw)

    def test_names_by_day_ascending(self):
        r = self.make([{"asset": "x3", "day": "2024-05-02"}, {"asset": "x1", "day": "2023-01-09"}, {"asset": "skip", "day": "2023-01-01"},
                       {"asset": "h2", "day": "2024-05-02"}, {"asset": "x9", "day": ""}, {"asset": "bad", "day": "2020-01-01"}])
        r = wait(self.store, r["id"])
        self.assertEqual(r["status"], "ready")
        with zipfile.ZipFile(self.store.path(r)) as zf:
            self.assertEqual(zf.namelist(), ["2023-01-09_0001.jpg", "2024-05-02_0002.jpg", "2024-05-02_0003.heic", "ohne-datum_0004.jpg"])
            self.assertEqual(zf.read("2023-01-09_0001.jpg"), b"DATAx1")
            self.assertEqual(zf.getinfo("2023-01-09_0001.jpg").compress_type, zipfile.ZIP_STORED)
        self.assertEqual(len(r["skipped"]), 2)
        self.assertEqual(self.store.view(r)["skipped"], 2)

    def test_expiry_local_day_end(self):
        r = self.make([{"asset": "x1", "day": "2024-01-01"}], days=1)
        day = (datetime.now().astimezone().date() + timedelta(days=1)).isoformat()
        self.assertEqual(r["day"], day)
        self.assertEqual(r["expires"], datetime.fromisoformat(day + "T23:59:59").astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        with self.assertRaises(ValueError):
            self.make([{"asset": "x1"}], days=3)
        x = self.store.extend(r["id"], 7)
        self.assertEqual(x["days"], 8)

    def test_password(self):
        h = zipdl.hash_pw("Moka-Tiru-47")
        self.assertTrue(zipdl.check_pw(h, "Moka-Tiru-47"))
        self.assertFalse(zipdl.check_pw(h, "moka-tiru-47"))
        self.assertFalse(zipdl.check_pw("", "x"))
        self.assertRegex(zipdl.suggest_password(), r"^[A-Z][a-z]{3}-[A-Z][a-z]{3}-[2-9]{2}$")
        with self.assertRaises(ValueError):
            self.make([{"asset": "x1"}], password="kurz")

    def test_token_and_cleanup(self):
        r = wait(self.store, self.make([{"asset": "x1", "day": "2024-01-01"}])["id"])
        self.assertIs(self.store.by_token(r["token"]), r)
        self.assertIsNone(self.store.by_token("x" * 32))
        open(os.path.join(self.store.dir, "verwaist.zip"), "wb").close()
        r["expires"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")  # eben abgelaufen
        res = self.store.cleanup()
        self.assertIn("1 abgelaufene ZIPs gelöscht", res["summary"])
        self.assertIn("1 verwaiste Dateien entfernt", res["summary"])
        self.assertEqual(r["status"], "expired")
        self.assertFalse(os.path.exists(self.store.path(r)))
        self.assertIsNone(self.store.by_token(r["token"]))
        self.assertTrue(self.store.known(r["token"]))
        r["expires"] = "2000-01-01T00:00:00Z"  # nach 30 Tagen vergessen
        res = self.store.cleanup()
        self.assertFalse(self.store.known(r["token"]))
        self.assertIn("1 alte Einträge vergessen", res["details"])

    def test_restart_rebuilds(self):
        r = self.make([{"asset": "x1", "day": "2024-01-01"}])
        wait(self.store, r["id"])
        with open(self.store.file, encoding="utf-8") as f:
            data = json.load(f)
        data[r["id"]].update(status="build", items=[{"asset": "x1", "day": "2024-01-01"}])
        with open(self.store.file, "w", encoding="utf-8") as f:
            json.dump(data, f)
        s2 = zipdl.Store(self.dir, fake_fetch, lambda *a: None)
        self.assertEqual(s2.get(r["id"])["status"], "wait")
        s2.start()
        self.assertEqual(wait(s2, r["id"])["status"], "ready")

    def test_limits(self):
        with self.assertRaisesRegex(ValueError, "erlaubt sind 1 GB"):
            self.make([{"asset": "x1"}], estimate=2 * zipdl.GB)
        self.store.total_bytes = 10
        with self.assertRaisesRegex(ValueError, "reicht nicht"):
            self.make([{"asset": "x1"}], estimate=20)

    def test_delete_and_queue(self):
        q = self.store.queue()
        self.assertEqual(q, {"max": 1, "waiting": 0, "items": []})
        r = wait(self.store, self.make([{"asset": "x1", "day": "2024-01-01"}])["id"])
        self.store.delete(r["id"])
        self.assertFalse(os.path.exists(self.store.path(r)))
        with self.assertRaises(KeyError):
            self.store.get(r["id"])

    def test_strip_gps(self):
        src = exif_jpeg()
        out, changed = zipdl.strip_gps(src)
        self.assertTrue(changed)
        self.assertNotIn(b"GPSLatitude", out)
        self.assertNotIn(struct.pack("<6I", 47, 1, 22, 1, 1234, 100), out)
        self.assertIn(struct.pack("<HHII", 0x0112, 3, 1, 6), out)  # Ausrichtung bleibt
        self.assertTrue(out.endswith(b"PIXELS\xff\xd9"))
        self.assertEqual(zipdl.strip_gps(b"\x89PNG....")[1], False)

    def test_strip_in_zip(self):
        def fetch(item, content):
            d = exif_jpeg()
            return io.BytesIO(d), ".jpg", "2024-01-01", len(d)
        s = zipdl.Store(self.dir, fetch, lambda *a: None)
        r = wait(s, s.create("Ort", [{"asset": "x1"}], password="geheim-123", strip=True)["id"])
        with zipfile.ZipFile(s.path(r)) as zf:
            self.assertNotIn(b"GPSLatitude", zf.read(zf.namelist()[0]))
        self.assertEqual(r["kept"], 0)


if __name__ == "__main__":
    unittest.main()
