"""Drehscheibe Kontakte (contacthub.py): Schlüssel und Adressen pro Marke, Hinweis an die Marken, pending leeren."""
import io
import os
import sys
import tempfile
import time
import unittest
import urllib.error

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))

import contacthub as ch  # noqa: E402
import contacts as ct  # noqa: E402


class Resp:
    def __init__(self, status):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Opener:
    def __init__(self, status=202, exc=None):
        self.status, self.exc, self.calls = status, exc, []

    def __call__(self, req, timeout=None):
        self.calls.append((req.full_url, req.get_method(), req.get_header("Authorization"), timeout))
        if self.exc:
            raise self.exc
        return Resp(self.status)


class EnvTest(unittest.TestCase):
    def test_brand_keys(self):
        env = {"CONTACTS_KEY_BOOKLET": " k1 ", "CONTACTS_KEY_FOLD_IMAGE": "k2", "CONTACTS_KEY_DUPLICATES": "",
               "CONTACTS_KEY_": "x", "CONTACTS_KEY_9X": "y", "OTHER": "z"}
        self.assertEqual(ch.brand_keys(env), {"booklet": "k1", "fold-image": "k2"})

    def test_brand_urls(self):
        env = {"CONTACTS_URL_BOOKLET": "https://booklet.example/", "CONTACTS_URL_DUPLICATES": "ftp://x",
               "CONTACTS_URL_FOLD_IMAGE": "http://a b"}
        self.assertEqual(ch.brand_urls(env), {"booklet": "https://booklet.example"})


class HubTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.book = ct.Book(self.tmp.name, "smart", log=lambda *a: None)
        self.logs = []
        self.now = [1_000_000.0]

    def tearDown(self):
        self.tmp.cleanup()

    def hub(self, opener, urls=None, keys=None):
        return ch.Hub(self.book, keys if keys is not None else {"booklet": "k-b", "duplicates": "k-d"},
                      lambda: urls if urls is not None else {"booklet": "http://b.local/"}, log=self.logs.append,
                      opener=opener, clock=lambda: self.now[0])

    def test_hint_ok(self):
        op = Opener(202)
        h = self.hub(op)
        self.assertTrue(h.hint("booklet", "http://b.local/"))
        url, method, auth, timeout = op.calls[0]
        self.assertEqual((url, method, auth, timeout),
                         ("http://b.local/api/internal/contacts/hint", "POST", "Bearer k-b", ch.TIMEOUT))
        self.assertEqual(h.last["booklet"], {"at": 1_000_000_000, "ok": True, "status": 202})
        self.assertEqual(self.logs, [])

    def test_hint_fail_logs_once_per_hour_without_key(self):
        op = Opener(exc=urllib.error.URLError("down"))
        h = self.hub(op)
        self.assertFalse(h.hint("booklet", "http://b.local"))
        self.assertFalse(h.hint("booklet", "http://b.local"))
        self.assertEqual(len(self.logs), 1)
        self.assertNotIn("k-b", self.logs[0])
        self.assertEqual(h.last["booklet"]["status"], 0)
        self.now[0] += 3601
        h.hint("booklet", "http://b.local")
        self.assertEqual(len(self.logs), 2)

    def test_hint_http_error(self):
        err = urllib.error.HTTPError("http://b.local", 401, "no", {}, io.BytesIO(b""))
        h = self.hub(Opener(exc=err))
        self.assertFalse(h.hint("booklet", "http://b.local"))
        self.assertEqual(h.last["booklet"]["status"], 401)

    def test_hint_all_only_brands_with_url(self):
        op = Opener(200)
        h = self.hub(op)
        h.hint_all()
        self.assertEqual([c[0] for c in op.calls], ["http://b.local/api/internal/contacts/hint"])

    def test_missed_hint_is_repeated(self):
        """Kam ein Hinweis nicht an, geht er nach RETRY nochmals, nur an diese Marke und bis er ankommt."""
        op = Opener(exc=urllib.error.URLError("down"))
        h = self.hub(op, urls={"booklet": "http://b.local", "duplicates": "http://d.local"})
        self.assertEqual(h.retry, 600)
        h.hint_all()
        self.assertEqual(h.missed, {"booklet", "duplicates"})
        first = h._retry_timer
        self.assertEqual(first.interval, 600)
        h.hint_all()
        self.assertIs(h._retry_timer, first)  # nur ein Wecker
        first.cancel()
        op.exc = None
        h.hint("duplicates", "http://d.local")  # Verbindungstest gelungen: gilt als angekommen
        op.calls.clear()
        h._again()
        self.assertEqual([c[0] for c in op.calls], ["http://b.local/api/internal/contacts/hint"])
        self.assertEqual((h.missed, h._retry_timer), (set(), None))

    def test_missed_hint_dropped_when_switched_off(self):
        on = [True]
        op = Opener(500)
        h = ch.Hub(self.book, {"booklet": "k-b"}, lambda: {"booklet": "http://b.local"}, log=self.logs.append,
                   opener=op, enabled=lambda b: on[0], retry=0.05)
        h.hint_all()
        time.sleep(0.3)
        self.assertGreater(len(op.calls), 2)  # weiter, solange es scheitert
        on[0] = False
        time.sleep(0.2)
        n = len(op.calls)
        time.sleep(0.2)
        self.assertEqual((len(op.calls), h.missed), (n, set()))

    def test_no_url_no_call_logged_once(self):
        """Ohne CONTACTS_URL_<MARKE> kein Aufruf (nie die öffentliche Adresse), einmal geloggt «keine interne Adresse»."""
        op = Opener(200)
        h = self.hub(op, urls={})
        h.hint_all()
        h.hint_all()
        self.assertEqual(op.calls, [])
        self.assertEqual(len([x for x in self.logs if "keine interne Adresse" in x]), 2)  # booklet + duplicates, je einmal
        self.assertTrue(all("k-" not in x for x in self.logs))
        self.assertEqual(h.last, {})

    def test_hint_all_skips_brands_switched_off(self):
        """Schalter «Kontaktverwaltung synchronisieren» aus: kein Hinweis, auch mit Adresse."""
        op = Opener(200)
        h = ch.Hub(self.book, {"booklet": "k-b"}, lambda: {"booklet": "http://b.local"}, log=self.logs.append,
                   opener=op, enabled=lambda b: False)
        h.hint_all()
        self.assertEqual(op.calls, [])
        self.assertEqual(h.brands()[0]["on"], False)

    def test_brands_without_secrets(self):
        h = self.hub(Opener(200))
        h.hint("booklet", "http://b.local")
        out = h.brands()
        self.assertEqual([b["brand"] for b in out], ["booklet", "duplicates"])
        self.assertEqual([b["url"] for b in out], [True, False])
        self.assertNotIn("k-b", repr(out))
        self.assertNotIn("b.local", repr(out))

    def test_urls_error_is_logged(self):
        def bad():
            raise OSError("x")
        h = ch.Hub(self.book, {"booklet": "k"}, bad, log=self.logs.append, opener=Opener())
        self.assertEqual(h.brands(), [{"brand": "booklet", "url": False, "on": True, "last": None}])
        self.assertTrue(self.logs)

    def shared_hub(self, opener=None, keys=None, on=("duplicates",)):
        return ch.Hub(self.book, keys or {}, lambda: {"duplicates": "http://d.local"}, log=self.logs.append,
                      opener=opener or Opener(), enabled=lambda b: b in on, shared="k-all",
                      members=lambda: ["mosaik", "duplicates"])

    def test_shared_key_caller(self):
        """Gemeinsamer Schlüssel: Marke aus dem Header, nur Marken der Familie; falscher Schlüssel bleibt 401."""
        h = self.shared_hub()
        self.assertEqual(h.caller("Bearer k-all", "duplicates"), ("duplicates", ""))
        for name in (None, "", "smart", "unknown", "Dupli cates"):
            self.assertEqual(h.caller("Bearer k-all", name), (None, "brand"))
        for auth in (None, "", "Bearer ", "Bearer x", "k-all"):
            self.assertEqual(h.caller(auth, "duplicates"), (None, "unauthorized"))
        self.assertEqual(self.hub(Opener()).caller("Bearer ", "booklet"), (None, "unauthorized"))  # ohne gemeinsamen

    def test_own_key_beats_header(self):
        """Eigener Schlüssel weist die Marke allein aus; der gemeinsame öffnet sie dann nicht mehr."""
        h = self.shared_hub(keys={"mosaik": "k-m"})
        self.assertEqual(h.caller("Bearer k-m", "duplicates"), ("mosaik", ""))
        self.assertEqual(h.caller("Bearer k-all", "mosaik"), (None, "brand"))
        self.assertEqual((h.key("mosaik"), h.key("duplicates"), h.key("unknown")), ("k-m", "k-all", ""))

    def test_shared_value_as_own_key_is_no_own_key(self):
        h = self.shared_hub(keys={"mosaik": "k-all"})
        self.assertEqual(h.caller("Bearer k-all", "duplicates"), ("duplicates", ""))
        self.assertEqual(h.keys, {})

    def test_shared_key_hints_and_brands(self):
        """Nur eingeschaltete Marken bekommen den Hinweis und gelten als verbunden."""
        op = Opener(202)
        h = self.shared_hub(op)
        h.hint_all()
        self.assertEqual([(c[0], c[2]) for c in op.calls],
                         [("http://d.local/api/internal/contacts/hint", "Bearer k-all")])
        self.assertEqual([b["brand"] for b in h.brands()], ["duplicates"])
        self.assertNotIn("k-all", repr(h.brands()))

    def test_flush_clears_pending(self):
        self.book.add_contact({"first": "Anna", "last": "Muster", "email": "anna@example.ch"})
        self.book.sync["pending"] = {"contacts": ["x"], "requests": ["y"]}
        self.book.save_sync()
        self.hub(Opener()).flush()
        self.assertFalse(any(self.book.sync["pending"].values()))

    def test_changed_without_keys_sends_nothing(self):
        op = Opener()
        h = self.hub(op, keys={})
        h.changed()
        self.assertIsNone(h._timer)
        self.assertEqual(op.calls, [])

    def test_changed_debounced(self):
        op = Opener(200)
        h = self.hub(op)
        h.debounce = 60
        h.changed()
        first = h._timer
        h.changed()
        self.assertIs(h._timer, first)
        first.cancel()
        h._fire()
        self.assertIsNone(h._timer)
        self.assertEqual(len(op.calls), 1)



class WishesTest(unittest.TestCase):
    GOOD = [{"wish": "booklet", "label": "Booklet wünschen", "expires_days": 30, "secret": "x",
             "params": [{"name": "occasion", "label": "Für welchen Anlass?"}, {"name": 1}]}]

    def make(self, answer):
        self.now, self.calls = 1000.0, []

        def fetch(url):
            self.calls.append(url)
            if isinstance(answer, Exception):
                raise answer
            return answer
        return ch.Wishes(fetch, lambda: {"booklet": "http://b:8080/"}, clock=lambda: self.now)

    def test_labels_and_cache(self):
        w = self.make((200, self.GOOD))
        want = {"booklet": {"booklet": {"label": "Booklet wünschen", "days": 30,
                                        "params": {"occasion": "Für welchen Anlass?"}}}}
        self.assertEqual(w.view(["booklet", "ohne-adresse"]), want)
        self.assertEqual(w.view(["booklet"]), want)
        self.assertEqual(self.calls, ["http://b:8080/api/internal/wishes"])
        self.now += w.KEEP + 1
        w.view(["booklet"])
        self.assertEqual(len(self.calls), 2)

    def test_failure_leaves_brand_out_and_retries_later(self):
        for bad in ((0, None), (401, {"error": "x"}), (200, {"kein": "Array"}), OSError("weg")):
            w = self.make(bad)
            self.assertEqual(w.view(["booklet"]), {})
            w.view(["booklet"])
            self.assertEqual(len(self.calls), 1)
            self.now += w.RETRY + 1
            w.view(["booklet"])
            self.assertEqual(len(self.calls), 2)

    def test_clean_drops_broken_entries(self):
        self.assertEqual(ch.Wishes.clean([1, {"wish": "a"}, {"wish": "b", "label": "B", "expires_days": True}]),
                         {"b": {"label": "B", "days": None, "params": {}}})


class SyncTest(unittest.TestCase):
    """Einstellung «Kontaktverwaltung synchronisieren»: Schalter, interne Adresse, «zuletzt abgeholt»."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "sub", "contacts-sync.json")
        self.logs, self.now = [], [1_000_000.0]

    def tearDown(self):
        self.tmp.cleanup()

    def sync(self, env=None):
        return ch.Sync(self.path, env if env is not None else {"booklet": "http://env.b"}, log=self.logs.append,
                       clock=lambda: self.now[0])

    def test_defaults_on_and_stack_url(self):
        s = self.sync()
        self.assertTrue(s.on("booklet"))
        self.assertEqual((s.url("booklet"), s.url_from("booklet")), ("http://env.b", "stack"))
        self.assertEqual((s.url("fold-image"), s.url_from("fold-image")), ("", ""))
        self.assertEqual(s.urls(), {"booklet": "http://env.b"})
        self.assertFalse(os.path.exists(self.path))

    def test_default_off_until_switched_on(self):
        s = ch.Sync(self.path, {}, log=self.logs.append, default=lambda b: b == "booklet")
        self.assertEqual((s.on("booklet"), s.on("duplicates")), (True, False))
        s.set("duplicates", url="http://dup:8080")  # Adresse allein schaltet nicht ein
        self.assertFalse(s.on("duplicates"))
        s.set("duplicates", on=True)
        self.assertTrue(s.on("duplicates"))

    def test_setting_overrides_stack_and_persists(self):
        s = self.sync()
        s.set("booklet", on=False, url="http://immich-booklet:8080/")
        s.set("fold-image", url="http://fold:9000")
        s2 = self.sync()
        self.assertFalse(s2.on("booklet"))
        self.assertEqual((s2.url("booklet"), s2.url_from("booklet")), ("http://immich-booklet:8080", "setting"))
        self.assertEqual(s2.urls(), {"booklet": "http://immich-booklet:8080", "fold-image": "http://fold:9000"})
        s2.set("booklet", url="")  # leer: wieder die Vorgabe aus dem Stack
        self.assertEqual((self.sync().url("booklet"), self.sync().url_from("booklet")), ("http://env.b", "stack"))
        self.assertFalse(self.sync().on("booklet"))

    def test_fetch_saved_at_most_every_minute(self):
        s = self.sync()
        s.fetch("booklet")
        self.assertEqual(self.sync().fetched, {"booklet": 1_000_000_000})
        self.now[0] += 30
        s.fetch("booklet")
        self.assertEqual(s.fetched["booklet"], 1_000_030_000)  # im Speicher sofort
        self.assertEqual(self.sync().fetched["booklet"], 1_000_000_000)  # Datei erst nach einer Minute
        self.now[0] += 31
        s.fetch("booklet")
        self.assertEqual(self.sync().fetched["booklet"], 1_000_061_000)

    def test_broken_file_falls_back(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{kaputt")
        s = self.sync()
        self.assertTrue(s.on("booklet"))
        self.assertTrue(any("nicht lesbar" in x for x in self.logs))

    def test_file_has_no_keys(self):
        s = self.sync()
        s.set("booklet", on=True, url="http://immich-booklet:8080")
        with open(self.path, encoding="utf-8") as f:
            self.assertNotIn("KEY", f.read().upper().replace("BOOKLET", ""))

    def test_url_helpers(self):
        self.assertTrue(ch.valid_url("http://immich-booklet:8080"))
        self.assertFalse(ch.valid_url("ftp://x"))
        self.assertFalse(ch.valid_url("http://a b"))
        self.assertTrue(ch.same_host("https://booklet.example.com/x", "https://booklet.example.com"))
        self.assertFalse(ch.same_host("http://immich-booklet:8080", "https://booklet.example.com"))
        self.assertFalse(ch.same_host("http://x", ""))


if __name__ == "__main__":
    unittest.main()
