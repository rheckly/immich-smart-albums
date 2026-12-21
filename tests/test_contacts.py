"""Bausteine contacts.py 1.0.3 und contact_request.py 1.0.5 (api 1).

Geprüft: Felder bereinigen, E-Mail eindeutig, Zusammenführen feldweise (Stammdaten, state, Sperren) mit Gleichstand nach
Name und sha256, gleiches Ergebnis bei umgekehrter Reihenfolge, state nur vorwärts, done/error nur durch die Marke,
Grabsteine und Fristen, seq und since, Sperren (global, Marke, lokal, fail closed), Weissliste, Lesen ohne Fehler,
Freigabe mit Kontakt zuerst active, Verarbeitung genau einmal, Abgleich mit der Drehscheibe (Attrappe), Handler,
Schlüssel pro Marke (caller), Routen-Reihenfolge und uuid4, who ohne E-Mail, Wiederaufleben nach Grabstein,
öffentliches Formular mit Schutz, IP hinter Proxy, Gesamtlimit, gleicher Antwortzeit und ohne Zugriff auf Kontakte.
"""
import io
import itertools
import json
import os
import queue
import sys
import tempfile
import threading
import time as _time
import unittest
import urllib.error
from unittest import mock

for _d in ("app", "src"):  # immich-booklet/app bzw. bausteine/src; die Datei passt byte-gleich in beide
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", _d))

import contact_request as cr  # noqa: E402
import contacts as ct  # noqa: E402

DAY = ct.DAY_MS
WISHES = [{"wish": "booklet", "label": "Booklet", "expires_days": 30,
           "params": [{"name": "occasion", "label": "Anlass", "type": "text", "max": 80, "required": True}]}]


class Clock:
    def __init__(self, t=1_800_000_000_000):
        self.t = t

    def __call__(self):
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.clock = Clock()
        self.logs = []
        self.book = self.make(self.tmp.name, "booklet")

    def make(self, path, brand, **kw):
        return ct.Book(path, brand, clock=self.clock, log=self.logs.append, **kw)

    def other(self, brand="smart", **kw):
        d = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(d.cleanup)
        return self.make(d.name, brand, **kw)

    def tearDown(self):
        self.tmp.cleanup()

    def person(self, **kw):
        return self.book.add_contact({"first": "Anna", "last": "Muster", "email": "Anna@Example.CH", **kw})


class Fields(Base):
    def test_clean(self):
        self.assertEqual(ct.clean_phone("079 123 45 67"), "+41791234567")
        self.assertEqual(ct.clean_phone("0049 30 1234567"), "+49301234567")
        self.assertEqual(ct.clean_phone(""), "")
        self.assertEqual(ct.clean_birth("--02-29"), "--02-29")
        self.assertEqual(ct.clean_email(" A@B.ch "), "a@b.ch")
        for bad, fn in (("x", ct.clean_email), ("12", ct.clean_phone), ("2099-01-01", ct.clean_birth),
                        ("--13-01", ct.clean_birth)):
            with self.assertRaises(ct.ContactError):
                fn(bad)

    def test_codes_only(self):
        with self.assertRaises(ct.ContactError) as e:
            ct.clean_email("x")
        self.assertEqual(e.exception.json(), {"error": "email", "field": "email"})
        self.assertFalse(hasattr(e.exception, "text"))

    def test_email_unique(self):
        a = self.person()
        self.assertEqual(a["email"], "anna@example.ch")
        with self.assertRaises(ct.ContactError) as e:
            self.person(first="Anne")
        self.assertEqual((e.exception.code, e.exception.status), ("emailTaken", 409))
        b = self.book.add_contact({"first": "Ben", "last": "B", "email": "ben@example.ch"})
        with self.assertRaises(ct.ContactError):
            self.book.edit_contact(b["id"], {**b, "email": "anna@example.ch"})

    def test_persisted_lf(self):
        a = self.person()
        again = self.make(self.tmp.name, "booklet")
        self.assertEqual(again.contact(a["id"])["first"], "Anna")
        self.assertEqual(again.sync["pending"]["contacts"], [a["id"]])
        with open(os.path.join(self.tmp.name, "contacts.json"), "rb") as f:
            self.assertNotIn(b"\r\n", f.read())

    def test_broken_file_reads_empty(self):
        self.person()
        with open(os.path.join(self.tmp.name, "contacts.json"), "w") as f:
            f.write("{kaputt")
        with open(os.path.join(self.tmp.name, "local.json"), "w") as f:
            f.write("[1, 2]")
        again = self.make(self.tmp.name, "booklet")
        self.assertEqual((again.contacts(), again.local), ([], {}))
        self.assertEqual(len(self.logs), 2)

    def test_time_strictly_rises(self):
        a = self.person()
        b = self.book.edit_contact(a["id"], {**a, "note": "x"})
        c = self.book.edit_contact(a["id"], {**a, "note": "y"})
        self.assertTrue(a["updated"] < b["updated"] < c["updated"])  # Uhr steht still


class Whitelist(Base):
    def test_default_full_record(self):
        self.assertEqual(self.book.fields, ct.FIELDS)
        a = self.person(phone="079 123 45 67", birth="--05-17")
        out = self.book.changes("contacts")["items"][0]
        self.assertEqual((out["phone"], out["birth"]), ("+41791234567", "--05-17"))
        self.assertEqual(out["id"], a["id"])

    def test_restricted(self):
        old = os.environ.get("CONTACTS_FIELDS")
        os.environ["CONTACTS_FIELDS"] = "lang, note"
        self.addCleanup(lambda: os.environ.pop("CONTACTS_FIELDS") if old is None
                        else os.environ.__setitem__("CONTACTS_FIELDS", old))
        small = self.other("fold")
        self.assertEqual(small.fields, ("first", "last", "email", "lang", "note"))
        full = self.person(phone="079 123 45 67", note="n")
        self.assertEqual(small.receive("contacts", self.book.outgoing("contacts", full)), "ok")
        got = small.contact(full["id"])
        self.assertNotIn("phone", got)
        self.assertEqual(got["note"], "n")
        self.assertNotIn("phone", json.dumps(small.changes("contacts")))


class Merge(Base):
    def test_last_write_wins(self):
        a = self.person()
        newer = {**ct.public(a), "first": "Annette", "updated": a["updated"] + 5, "updated_by": "smart"}
        self.assertEqual(self.book.receive("contacts", newer), "ok")
        self.assertEqual(self.book.contact(a["id"])["first"], "Annette")
        self.assertEqual(self.book.receive("contacts", newer), "same")
        older = {**newer, "first": "Alt", "updated": a["updated"] + 1}
        self.assertEqual(self.book.receive("contacts", older), "older")
        tie_low = {**newer, "first": "Tief", "updated_by": "fold"}  # gleiche Zeit, «fold» < «smart»
        self.assertEqual(self.book.receive("contacts", tie_low), "older")
        tie_high = {**newer, "first": "Hoch", "updated_by": "zeta"}
        self.assertEqual(self.book.receive("contacts", tie_high), "ok")
        self.assertNotIn(a["id"], self.book.sync["pending"]["contacts"])  # fremde Fassung gilt ganz

    def test_hash_breaks_full_tie(self):
        a = self.person()
        x = {**ct.public(a), "note": "x", "updated": a["updated"] + 5, "updated_by": "smart"}
        y = {**x, "note": "y"}
        hx = self.book._core("contacts", x)
        hy = self.book._core("contacts", y)
        winner = "x" if ct.wins(hx, hy) else "y"
        self.assertNotEqual(ct.wins(hx, hy), ct.wins(hy, hx))
        self.assertFalse(ct.wins(hx, dict(hx)))  # gleiche Fassung: nichts tun
        self.book.receive("contacts", x)
        self.book.receive("contacts", y)
        self.assertEqual(self.book.contact(a["id"])["note"], winner)

    def test_canonical(self):
        self.assertEqual(ct.canonical({"b": "ä", "a": 1, "seq": 9}), '{"a":1,"b":"ä"}'.encode("utf-8"))

    def test_same_result_any_order(self):
        """Zwei Seiten bekommen dieselben Eingaben in umgekehrter Reihenfolge und landen gleich."""
        src = self.person()
        base, t = ct.public(src), src["updated"]
        mark = lambda on, at, by: {"on": on, "at": at, "by": by, "who": "", "note": ""}
        inputs = [
            {**base, "note": "a", "updated": t + 5, "updated_by": "fold"},
            {**base, "note": "b", "updated": t + 5, "updated_by": "fold"},            # Gleichstand → sha256
            {**base, "note": "c", "updated": t + 5, "updated_by": "smart"},           # gleiche Zeit, späterer Name
            {**base, "disabled": mark(True, t + 3, "smart"), "updated": t, "updated_by": "booklet"},
            {**base, "disabled": mark(False, t + 2, "fold"), "note": "d", "updated": t + 1, "updated_by": "fold"},
            {**base, "disabled_brands": {"fold": mark(True, t + 4, "fold")}},
            {**base, "state": {"v": "rejected", "at": t + 6, "by": "smart", "who": ""}},
        ]
        results = []
        for order in itertools.islice(itertools.permutations(inputs), 0, None, 701):
            side = self.other("fold")
            side.receive("contacts", base)
            for rec in order:
                side.receive("contacts", rec)
            results.append(ct.canonical(side.outgoing("contacts", side.contact(src["id"]))))
        a, b = self.other("fold"), self.other("smart")
        for side, order in ((a, inputs), (b, inputs[::-1])):
            side.receive("contacts", base)
            for rec in order:
                side.receive("contacts", rec)
        results += [ct.canonical(s.outgoing("contacts", s.contact(src["id"]))) for s in (a, b)]
        self.assertEqual(len(set(results)), 1)
        final = a.contact(src["id"])
        self.assertEqual((final["note"], final["disabled"]["on"], final["state"]["v"]), ("c", True, "rejected"))
        self.assertTrue(final["disabled_brands"]["fold"]["on"])

    def test_invalid_and_stale(self):
        self.assertEqual(self.book.receive("contacts", {"id": "x"}), "invalid")
        a = self.person()
        old = {**ct.public(a), "updated": self.clock() - 400 * DAY, "updated_by": "smart",
               "state": {**a["state"], "at": self.clock() - 400 * DAY},
               "disabled": {**a["disabled"], "at": self.clock() - 400 * DAY}}
        self.assertEqual(self.book.receive("contacts", old), "stale")

    def test_request_forward_only(self):
        a = self.person()
        r = ct.public(self.book.add_request(a["id"], "booklet"))
        st = lambda v, dt, by="smart": {**r, "state": {**r["state"], "v": v, "at": self.clock.t + dt, "by": by}}
        self.assertEqual(self.book.receive("requests", st("released", 1)), "ok")
        self.assertEqual(self.book.receive("requests", st("open", 2)), "backward")
        self.assertEqual(self.book.receive("requests", st("done", 3)), "backward")  # nicht die Marke
        self.assertEqual(self.book.request(r["id"])["state"]["v"], "released")
        self.assertEqual(self.book.receive("requests", st("done", 4, "booklet")), "ok")

    def test_state_independent_of_core(self):
        """Neuere Stammdaten ändern state nicht, neuerer state ändert Stammdaten nicht."""
        a = ct.public(self.person())
        self.book.set_state(a["id"], "rejected")
        self.assertEqual(self.book.receive("contacts", {**a, "note": "neu", "updated": a["updated"] + 99,
                                                         "updated_by": "smart"}), "ok")
        c = self.book.contact(a["id"])
        self.assertEqual((c["note"], c["state"]["v"]), ("neu", "rejected"))

    def test_changes_since(self):
        a = self.person()
        b = self.book.add_contact({"first": "Ben", "last": "B", "email": "ben@example.ch"})
        all_ = self.book.changes("contacts", 0)
        self.assertEqual([x["id"] for x in all_["items"]], [a["id"], b["id"]])
        self.assertNotIn("seq", all_["items"][0])
        self.book.edit_contact(a["id"], {**a, "note": "neu"})
        later = self.book.changes("contacts", all_["seq"])
        self.assertEqual([x["id"] for x in later["items"]], [a["id"]])


class Tombs(Base):
    def test_delete_and_purge(self):
        a = self.person()
        r = self.book.add_request(a["id"], "booklet")
        gone = []
        self.book.on_delete.append(gone.append)
        self.book.delete_contact(a["id"])
        self.assertEqual(gone, [a["id"]])
        self.assertIsNone(self.book.contact(a["id"]))
        tomb = self.book.data["contacts"][a["id"]]
        self.assertEqual(set(tomb) - {"seq"}, {"id", "deleted", "updated", "updated_by"})
        self.assertTrue(self.book.data["requests"][r["id"]]["deleted"])
        self.book.sync["pending"] = {k: [] for k in ct.KINDS}  # gemeldet
        self.clock.t += 366 * DAY
        self.assertEqual(self.book.expire()["purged"], 2)
        self.assertNotIn(a["id"], self.book.data["contacts"])

    def test_tomb_vs_newer_edit(self):
        a = ct.public(self.person())
        tomb = {"id": a["id"], "deleted": a["updated"] - 1, "updated": a["updated"] - 1, "updated_by": "smart"}
        self.assertEqual(self.book.receive("contacts", tomb), "older")
        tomb = {**tomb, "deleted": a["updated"] + 1, "updated": a["updated"] + 1}
        self.assertEqual(self.book.receive("contacts", tomb), "ok")
        self.assertIsNone(self.book.contact(a["id"]))

    def test_deadline_30_days(self):
        anna = self.book.add_contact({"first": "Anna", "last": "M", "email": "a@x.ch"}, state="open")
        ben = self.book.add_contact({"first": "Ben", "last": "B", "email": "b@x.ch"}, state="open")
        r = self.book.add_request(anna["id"], "booklet")
        self.clock.t += 29 * DAY
        self.assertEqual(self.book.expire()["expired"], 0)
        self.clock.t += 2 * DAY
        self.assertEqual(self.book.expire()["expired"], 3)  # Annas Anfrage, danach beide Kontakte open ohne Anfrage
        self.assertIsNone(self.book.request(r["id"]))
        self.assertIsNone(self.book.contact(ben["id"]))
        self.assertIsNone(self.book.contact(anna["id"]))
        active = self.person(email="c@x.ch")
        self.clock.t += 31 * DAY
        self.book.expire()
        self.assertIsNotNone(self.book.contact(active["id"]))  # active verfällt nie


class Blocking(Base):
    def test_scopes_and_unlock(self):
        a = self.person()
        self.assertFalse(self.book.blocked(a["id"]))
        for scope in ("global", "brand", "local"):
            self.book.disable(a["id"], True, scope, note="x")
            self.assertTrue(self.book.blocked(a["id"]), scope)
            self.book.disable(a["id"], False, scope)
            self.assertFalse(self.book.blocked(a["id"]), scope)
        c = self.book.contact(a["id"])
        self.assertEqual((c["disabled"]["on"], c["disabled_brands"]["booklet"]["on"]), (False, False))  # bleibt stehen
        self.assertEqual(self.book.local[a["id"]]["on"], False)
        self.book.disable(a["id"], True, "brand")
        self.assertFalse(self.book.blocked(a["id"], "fold"))
        self.book.disable(a["id"], False, "brand")
        self.book.disable(a["id"], True, "local")
        self.assertNotIn("local", json.dumps(self.book.changes("contacts")))  # lokal nie im Abgleich
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "local.json")))

    def test_newer_core_does_not_unlock(self):
        a = ct.public(self.person())
        self.book.disable(a["id"], True, "global")
        newer = {**a, "first": "Annette", "updated": self.clock.t + 50, "updated_by": "smart"}  # alte Sperre {on: false}
        self.assertEqual(self.book.receive("contacts", newer), "ok")
        c = self.book.contact(a["id"])
        self.assertEqual(c["first"], "Annette")
        self.assertTrue(self.book.blocked(a["id"]))
        self.assertIn(a["id"], self.book.sync["pending"]["contacts"])  # die Sperre geht wieder hinaus

    def test_fail_closed(self):
        a = ct.public(self.person())
        broken = {**a, "disabled": {"on": "vielleicht"}, "disabled_brands": {"fold": "x"},
                  "updated": self.clock.t + 5, "updated_by": "smart"}
        self.book.receive("contacts", broken)
        self.assertFalse(self.book.blocked(a["id"]))      # eigene gültige globale Sperre bleibt
        self.assertTrue(self.book.blocked(a["id"], "fold"))  # unklare Sperre für fold → gesperrt
        fresh = {**a, "id": ct.new_id(), "email": "neu@x.ch", "disabled": None}
        self.assertEqual(self.other("fold").receive("contacts", fresh), "ok")
        side = self.other("fold")
        side.receive("contacts", fresh)
        self.assertTrue(side.blocked(fresh["id"]))           # neu und ohne Sperre → gesperrt
        self.book.local[a["id"]] = {"on": 1}
        self.assertTrue(self.book.blocked(a["id"]))
        self.assertTrue(self.book.blocked(ct.new_id()))     # unbekannt → gesperrt


class Decide(Base):
    def test_approve_makes_contact_active_first(self):
        c = self.book.add_contact({"first": "Anna", "last": "M", "email": "a@x.ch"}, state="open")
        r = self.book.add_request(c["id"], "booklet")
        self.book.decide(r["id"], True, expires_days=30)
        c2, r2 = self.book.contact(c["id"]), self.book.request(r["id"])
        self.assertEqual((c2["state"]["v"], r2["state"]["v"]), ("active", "released"))
        self.assertLess(c2["state"]["at"], r2["state"]["at"])  # seq zählt je Art; Abgleich holt Kontakte vor Anfragen
        self.assertEqual(r2["state"]["expires_days"], 30)
        with self.assertRaises(ct.ContactError) as e:
            self.book.decide(r["id"], False)
        self.assertEqual(e.exception.code, "requestDone")

    def test_reject_keeps_contact(self):
        c = self.book.add_contact({"first": "Anna", "last": "M", "email": "a@x.ch"}, state="open")
        r = self.book.add_request(c["id"], "booklet")
        self.book.decide(r["id"], False, note="nein")
        self.assertEqual(self.book.contact(c["id"])["state"]["v"], "open")
        self.assertEqual(self.book.request(r["id"])["state"]["v"], "rejected")

    def test_blocked_cannot_be_approved(self):
        c = self.person()
        r = self.book.add_request(c["id"], "booklet")
        self.book.disable(c["id"], True, "local")
        with self.assertRaises(ct.ContactError) as e:
            self.book.decide(r["id"], True)
        self.assertEqual(e.exception.code, "contactBlocked")

    def test_process_exactly_once(self):
        c = self.person()
        r1 = self.book.add_request(c["id"], "booklet")
        r2 = self.book.add_request(c["id"], "booklet")
        self.book.decide(r1["id"], True)
        self.book.decide(r2["id"], True)
        made = []

        def grant(req, contact):
            made.append(req["id"])
            if req["id"] == r2["id"]:
                raise ValueError("no room")
            return "g1"

        self.assertEqual(self.book.process(grant), 2)
        self.assertEqual(made, [r1["id"], r2["id"]])  # Reihenfolge seq
        s1, s2 = self.book.request(r1["id"])["state"], self.book.request(r2["id"])["state"]
        self.assertEqual((s1["v"], s1["grant"]), ("done", "g1"))
        self.assertEqual((s2["v"], s2["error"]), ("error", "no room"))
        self.assertEqual(self.book.process(grant), 0)

    def test_process_waits_for_open_contact(self):
        c = self.book.add_contact({"first": "Anna", "last": "M", "email": "a@x.ch"}, state="open")
        r = ct.public(self.book.add_request(c["id"], "booklet"))
        rec = {**r, "state": {**r["state"], "v": "released", "at": self.clock() + 1, "by": "smart"}}
        self.book.receive("requests", rec)  # die Drehscheibe hat freigegeben, der Kontakt ist hier noch open
        self.assertEqual(self.book.process(lambda q, k: "g"), 0)
        self.assertEqual(self.book.request(r["id"])["state"]["v"], "released")

    def test_other_brand_not_processed(self):
        c = self.person()
        t = self.clock()
        fold = {"id": ct.new_id(), "contact": c["id"], "brand": "fold", "wish": "x", "params": {}, "reason": "",
                "created": t, "updated": t, "updated_by": "smart", "deleted": None,
                "state": {"v": "released", "at": t, "by": "smart", "who": "", "note": "", "expires_days": None,
                          "grant": None, "error": ""}}
        self.assertEqual(self.book.receive("requests", fold), "ok")
        self.assertEqual(self.book.process(lambda q, k: "g"), 0)
        with self.assertRaises(ct.ContactError):
            self.book.finish(fold["id"], "g")


class Reason(Base):
    """ME (a): Grund höchstens 300 Zeichen für neue Eingaben, 400 statt still kürzen; der Abgleich lässt alte durch."""

    def test_new_too_long_is_400(self):
        a = self.person()
        self.assertEqual(len(self.book.add_request(a["id"], "booklet", reason="x" * 300)["reason"]), 300)
        with self.assertRaises(ct.ContactError) as e:
            self.book.add_request(a["id"], "booklet", reason="y" * 301)
        self.assertEqual((e.exception.status, e.exception.json()),
                         (400, {"error": "tooLong", "field": "reason", "max": 300}))
        self.assertEqual(len(self.book.requests()), 1)  # nichts gespeichert

    def test_old_long_record_passes_sync(self):
        hub = self.other("smart")
        a = ct.public(self.person())
        self.assertEqual(hub.receive("contacts", a), "ok")
        r = ct.public(self.book.add_request(a["id"], "booklet", reason="kurz"))
        old = {**r, "reason": "z" * 500}
        self.assertEqual(hub.receive("requests", old), "ok")
        self.assertEqual(hub.request(r["id"])["reason"], "z" * 500)  # weder abgelehnt noch gekürzt
        self.assertEqual(hub.receive("requests", old, "booklet"), "same")


class TooLong(Base):
    """Roger: zu lange Benutzereingaben werden abgelehnt (400 tooLong), nie gekürzt; der Abgleich lässt alte durch."""

    def err(self, fn, field, limit):
        with self.assertRaises(ct.ContactError) as e:
            fn()
        self.assertEqual((e.exception.status, e.exception.json()), (400, {"error": "tooLong", "field": field, "max": limit}))

    def snapshot(self):
        return json.dumps([self.book.data, self.book.local], sort_keys=True)

    def test_names_admin(self):
        for field in ("first", "last"):
            body = {"first": "A", "last": "B", "email": f"{field}@x.ch", field: "n" * 60}
            status, rec = ct.handle_admin(self.book, "POST", "", body=body)
            self.assertEqual((status, len(rec[field])), (201, 60))
            before = self.snapshot()
            status, data = ct.handle_admin(self.book, "POST", "", body={**body, "email": f"{field}2@x.ch", field: "n" * 61})
            self.assertEqual((status, data), (400, {"error": "tooLong", "field": field, "max": 60}))
            status, data = ct.handle_admin(self.book, "PUT", rec["id"], body={**body, field: "n" * 61})
            self.assertEqual(status, 400)
            self.assertEqual(self.snapshot(), before)  # nichts gespeichert

    def test_contact_note(self):
        a = self.person()
        self.assertEqual(len(self.book.edit_contact(a["id"], {**a, "note": "n" * 500})["note"]), 500)
        before = self.snapshot()
        self.err(lambda: self.book.edit_contact(a["id"], {**a, "note": "n" * 501}), "note", 500)
        self.err(lambda: self.book.add_contact({"first": "C", "last": "D", "email": "c@d.ch", "note": "n" * 501}),
                 "note", 500)
        self.assertEqual(self.snapshot(), before)

    def test_disable_note_all_scopes(self):
        a = self.person()
        for scope in ("global", "brand", "local"):
            self.book.disable(a["id"], True, scope, note="d" * 500)
            before = self.snapshot()
            status, data = ct.handle_admin(self.book, "POST", f"{a['id']}/disable",
                                           body={"scope": scope, "on": False, "note": "d" * 501})
            self.assertEqual((status, data), (400, {"error": "tooLong", "field": "note", "max": 500}), scope)
            self.assertEqual(self.snapshot(), before)

    def test_decide_note(self):
        a = self.book.add_contact({"first": "O", "last": "P", "email": "o@p.ch"}, state="open")
        r = self.book.add_request(a["id"], "booklet")
        before = self.snapshot()
        status, data = ct.handle_admin(self.book, "POST", f"requests/{r['id']}/decide", body={"ok": True, "note": "e" * 501})
        self.assertEqual((status, data), (400, {"error": "tooLong", "field": "note", "max": 500}))
        self.assertEqual(self.snapshot(), before)  # auch der Kontakt bleibt open
        self.assertEqual(self.book.decide(r["id"], True, note="e" * 500)["state"]["note"], "e" * 500)

    def test_params_book(self):
        a = self.person()
        self.assertEqual(self.book.add_request(a["id"], "booklet", {"occasion": "p" * 200})["params"]["occasion"], "p" * 200)
        a2 = self.book.add_contact({"first": "Q", "last": "R", "email": "q@r.ch"})
        before = self.snapshot()
        self.err(lambda: self.book.add_request(a2["id"], "booklet", {"occasion": "p" * 201}), "params.occasion", 200)
        self.assertEqual(self.snapshot(), before)

    def test_system_fields_still_shortened(self):
        a = self.person()
        r = self.book.add_request(a["id"], "booklet", state="rejected", note="s" * 900)  # Sperrgrund vom System
        self.assertEqual(len(r["state"]["note"]), 500)
        self.assertEqual(len(ct.clean_who("w" * 90)), 60)

    def test_old_long_record_passes_sync(self):
        hub = self.other("smart")
        a = ct.public(self.person())
        old = {**a, "first": "f" * 90, "note": "n" * 900, "updated": a["updated"] + 5, "updated_by": "booklet"}
        self.assertEqual(hub.receive("contacts", old, "booklet"), "ok")
        self.assertEqual((hub.contact(a["id"])["first"], hub.contact(a["id"])["note"]), ("f" * 90, "n" * 900))
        r = ct.public(self.book.add_request(a["id"], "booklet", {"occasion": "x"}))
        long_r = {**r, "params": {"occasion": "p" * 400}}
        self.assertEqual(hub.receive("requests", long_r, "booklet"), "ok")
        self.assertEqual(hub.request(r["id"])["params"]["occasion"], "p" * 400)


class Who(Base):
    def test_never_email(self):
        self.assertEqual(ct.clean_who("anna@example.ch"), "anna")
        self.assertEqual(ct.clean_who("admin:booklet"), "admin:booklet")
        a = self.book.add_contact({"first": "A", "last": "B", "email": "a@b.ch"}, who="roger@x.ch")
        self.book.disable(a["id"], True, "brand", who="r@y.ch")
        dump = json.dumps(self.book.changes("contacts"))
        self.assertNotIn("@x.ch", dump)
        self.assertNotIn("@y.ch", dump)


class Caller(Base):
    """Auf der Drehscheibe: die Marke kommt aus dem Schlüssel, nicht aus dem Body."""

    def setUp(self):
        super().setUp()
        self.hub = self.other("smart")
        self.a = ct.public(self.person())
        self.assertEqual(self.hub.receive("contacts", self.a, "booklet"), "ok")

    def put(self, kind, rec, caller):
        return self.hub.receive(kind, rec, caller)

    def test_core_and_state_need_own_name(self):
        t = self.clock.t + 10
        fake = {**self.a, "note": "x", "updated": t, "updated_by": "smart"}
        self.assertEqual(self.put("contacts", fake, "booklet"), "forbidden")
        self.assertEqual(self.put("contacts", {**fake, "updated_by": "booklet"}, "booklet"), "ok")
        st = {**self.a, "state": {**self.a["state"], "v": "rejected", "at": t + 1, "by": "fold"}}
        self.assertEqual(self.put("contacts", st, "booklet"), "forbidden")
        self.assertEqual(self.hub.contact(self.a["id"])["state"]["v"], "active")

    def test_disabled_brands_only_own(self):
        t = self.clock.t + 10
        mark = lambda by: {"on": True, "at": t, "by": by, "who": "", "note": ""}
        self.assertEqual(self.put("contacts", {**self.a, "disabled_brands": {"fold": mark("fold")}}, "booklet"),
                         "forbidden")
        self.assertEqual(self.put("contacts", {**self.a, "disabled_brands": {"fold": mark("booklet")}}, "booklet"),
                         "forbidden")
        self.assertEqual(self.put("contacts", {**self.a, "disabled_brands": {"booklet": mark("booklet")}}, "booklet"),
                         "ok")
        self.assertEqual(self.put("contacts", {**self.a, "disabled": mark("booklet")}, "booklet"), "ok")  # global darf
        self.assertTrue(self.hub.blocked(self.a["id"], "fold"))

    def test_done_only_by_request_brand(self):
        r = ct.public(self.book.add_request(self.a["id"], "booklet"))
        self.assertEqual(self.put("requests", r, "fold"), "forbidden")  # neue Anfrage einer fremden Marke
        self.assertEqual(self.put("requests", r, "booklet"), "ok")
        self.hub.decide(r["id"], True)
        cur = ct.public(self.hub.request(r["id"]))
        done = {**cur, "state": {**cur["state"], "v": "done", "at": self.clock.t + 50, "by": "fold"}}
        self.assertIn(self.put("requests", done, "fold"), ("forbidden", "backward"))
        self.assertEqual(self.put("requests", {**done, "state": {**done["state"], "by": "booklet"}}, "fold"),
                         "forbidden")
        self.assertEqual(self.put("requests", {**done, "state": {**done["state"], "by": "booklet"}}, "booklet"), "ok")

    def test_tomb_needs_own_name(self):
        t = self.clock.t + 10
        tomb = {"id": self.a["id"], "deleted": t, "updated": t, "updated_by": "smart"}
        self.assertEqual(self.put("contacts", tomb, "booklet"), "forbidden")
        self.assertEqual(self.put("contacts", {**tomb, "updated_by": "booklet"}, "booklet"), "ok")

    def test_403_logged_once_per_minute(self):
        logs = []
        self.hub.log = logs.append
        t = self.clock.t + 10
        fake = {**self.a, "note": "geheim", "updated": t, "updated_by": "smart"}
        self.assertEqual(self.put("contacts", fake, "booklet"), "forbidden")
        self.assertEqual(logs, [f"contacts: 403 booklet contacts {self.a['id']} core"])
        self.assertEqual(self.put("contacts", {**fake, "updated": t + 1}, "booklet"), "forbidden")
        self.assertEqual(len(logs), 1)  # gedrosselt
        self.assertEqual(self.put("contacts", {**fake, "updated": t + 2}, "fold"), "forbidden")
        self.assertEqual(len(logs), 2)  # pro caller
        self.clock.t += 60000
        self.assertEqual(self.put("contacts", {**fake, "updated": self.clock.t}, "booklet"), "forbidden")
        self.assertEqual(len(logs), 3)
        for line in logs:
            for secret in ("geheim", self.a["email"], self.a["first"], self.a["last"]):
                self.assertNotIn(secret, line)

    def test_http_403(self):
        t = self.clock.t + 10
        fake = {**self.a, "note": "x", "updated": t, "updated_by": "smart"}
        self.assertEqual(ct.handle_internal(self.hub, "PUT", f"contacts/{self.a['id']}", body=fake, caller="booklet",
                                            hub=True), (403, {"error": "forbidden"}))


class Revive(Base):
    def test_revived_record_uses_its_locks(self):
        a = ct.public(self.person())
        self.book.delete_contact(a["id"])
        t = self.book.data["contacts"][a["id"]]["updated"] + 10
        alive = {**a, "updated": t, "updated_by": "smart"}
        self.assertEqual(self.book.receive("contacts", alive), "ok")
        self.assertFalse(self.book.blocked(a["id"]))  # Sperrfelder der lebenden Fassung
        self.book.delete_contact(a["id"])
        t = self.book.data["contacts"][a["id"]]["updated"] + 10
        bare = {k: v for k, v in alive.items() if k not in ("disabled", "disabled_brands")}
        self.assertEqual(self.book.receive("contacts", {**bare, "updated": t}), "ok")
        self.assertTrue(self.book.blocked(a["id"]))  # fehlen sie: gesperrt


class FakeHub:
    """Drehscheibe als Attrappe: speichert PUTs über handle_internal, liefert GET ?since= aus einem zweiten Book."""

    def __init__(self, book):
        self.book = book
        self.calls = []
        self.stale = False

    def __call__(self, req, timeout=None):
        path = req.full_url.split("/api/internal/", 1)[1]
        self.calls.append((req.get_method(), path))
        assert req.headers["Authorization"] == "Bearer k"
        assert req.get_header("X-contacts-brand") == "booklet"
        if self.stale and req.get_method() == "PUT":
            raise urllib.error.HTTPError(req.full_url, 409, "x", {}, io.BytesIO(b'{"error":"stale"}'))
        path, _, qs = path.partition("?")
        query = dict(p.split("=") for p in qs.split("&")) if qs else {}
        body = json.loads(req.data) if req.data else None
        caller = ct.caller_for(req.headers["Authorization"], {"booklet": "k", "fold": "f"})
        status, data = ct.handle_internal(self.book, req.get_method(), path, query, body, caller, hub=True)
        if status >= 400:
            raise urllib.error.HTTPError(req.full_url, status, "x", {}, io.BytesIO(json.dumps(data).encode()))
        return Resp(data)


class Resp:
    def __init__(self, data):
        self.status, self.raw = 200, json.dumps(data).encode()

    def read(self):
        return self.raw

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class SyncTest(Base):
    def test_off_without_hub(self):
        with mock.patch.dict(os.environ):
            for k in ("SMART_HUB_URL", "CONTACTS_KEY", "SMART_HUB_API_KEY"):
                os.environ.pop(k, None)
            self.assertEqual(ct.Sync(self.book).run(), {"enabled": False})
            os.environ["SMART_HUB_API_KEY"] = "s"
            self.assertFalse(ct.Sync(self.book).enabled)  # ohne SMART_HUB_URL bleibt der Abgleich aus

    def test_key_from_env(self):
        """Eigener Schlüssel CONTACTS_KEY, sonst der gemeinsame SMART_HUB_API_KEY."""
        for own, shared, want in (("", " s ", "s"), (" c ", "s", "c"), ("  ", "s", "s"), ("c", "", "c"), ("", "", "")):
            with mock.patch.dict(os.environ, {"SMART_HUB_URL": "http://hub", "CONTACTS_KEY": own, "SMART_HUB_API_KEY": shared}):
                sync = ct.Sync(self.book)
                self.assertEqual((sync.key, sync.enabled), (want, bool(want)))
        with mock.patch.dict(os.environ, {"SMART_HUB_API_KEY": "s"}):
            self.assertEqual(ct.Sync(self.book, "http://hub", "k").key, "k")

    def test_sync_off_keeps_pending(self):
        """403 syncOff und 400 brand: Fehler mit Code, die eigene Änderung bleibt; 403 forbidden wird verworfen."""
        def answer(status, code):
            def call(req, timeout=None):
                if req.get_method() == "GET":
                    return Resp({"items": [], "seq": 0})
                raise urllib.error.HTTPError(req.full_url, status, "x", {}, io.BytesIO(json.dumps({"error": code}).encode()))
            return call
        self.person()
        for status, code in ((403, "syncOff"), (400, "brand")):
            out = ct.Sync(self.book, "http://hub", "k", opener=answer(status, code)).run()
            self.assertIn(f"HTTP {status} {code}", out["error"])
            self.assertEqual(len(self.book.sync["pending"]["contacts"]), 1)
        ct.Sync(self.book, "http://hub", "k", opener=answer(403, "forbidden")).run()
        self.assertEqual(self.book.sync["pending"]["contacts"], [])

    def test_roundtrip(self):
        hub = FakeHub(self.other("smart"))
        theirs = hub.book.add_contact({"first": "Zora", "last": "Z", "email": "z@x.ch"})
        mine = self.person()
        sync = ct.Sync(self.book, "http://hub", "k", opener=hub)
        out = sync.run()
        self.assertEqual((out["pulled"], out["pushed"]), (1, 1))
        self.assertIsNotNone(self.book.contact(theirs["id"]))
        self.assertIsNotNone(hub.book.contact(mine["id"]))
        self.assertEqual(self.book.sync["pending"]["contacts"], [])
        self.assertIn(("GET", "contacts?since=0"), hub.calls)
        self.clock.t += 5
        hub.book.edit_contact(theirs["id"], {**theirs, "note": "neu"})
        hub.book.disable(mine["id"], True, "global", note="spam")
        hub.calls.clear()
        sync.run()
        self.assertEqual(self.book.contact(theirs["id"])["note"], "neu")
        self.assertTrue(self.book.blocked(mine["id"]))
        self.assertTrue(any(c[1].startswith("contacts?since=") and not c[1].endswith("=0") for c in hub.calls))

    def test_stale_triggers_full(self):
        hub = FakeHub(self.other("smart"))
        sync = ct.Sync(self.book, "http://hub", "k", opener=hub)
        sync.run()
        hub.stale = True
        hub.calls.clear()
        self.person()
        sync.run()
        self.assertTrue(self.book.sync["full"])
        self.assertEqual(len(self.book.sync["pending"]["contacts"]), 1)  # bleibt, geht nach dem vollen Abgleich
        puts = sum(1 for c in hub.calls if c[0] == "PUT")
        self.assertEqual(puts, 1)  # 409 nie in einer Schleife wiederholt
        hub.stale = False
        sync.run()
        self.assertEqual((self.book.sync["full"], self.book.sync["pending"]["contacts"]), (False, []))
        self.assertIn("contacts: voller Abgleich nach stale fertig", self.logs)
        self.assertEqual(len(hub.book.contacts()), 1)

    def test_error_keeps_pending(self):
        def down(req, timeout=None):
            raise urllib.error.URLError("down")
        self.person()
        out = ct.Sync(self.book, "http://hub", "k", opener=down).run()
        self.assertIn("error", out)
        self.assertEqual(len(self.book.sync["pending"]["contacts"]), 1)


class Handlers(Base):
    def test_internal_brand_only_hint(self):
        """ME C: die Marke bietet nur POST /hint, kein PUT und kein GET."""
        self.person()
        hi = lambda *a, **kw: ct.handle_internal(self.book, *a, **kw)
        self.assertIsNone(hi("GET", "other", caller="hub"))
        self.assertEqual(hi("POST", "contacts/hint")[0], 401)  # ohne Schlüssel
        hint = []
        self.assertEqual(hi("POST", "contacts/hint", caller="hub", on_hint=lambda: hint.append(1))[0], 202)
        self.assertEqual(hint, [1])
        self.assertEqual(hi("GET", "contacts", {"since": "0"}, caller="hub"), (404, {"error": "notFound"}))
        self.assertEqual(hi("PUT", f"contacts/{ct.new_id()}", body={}, caller="hub")[0], 404)

    def test_internal_hub(self):
        hub = self.other("smart")
        a = hub.add_contact({"first": "A", "last": "B", "email": "a@b.ch"})
        hi = lambda *a, **kw: ct.handle_internal(hub, *a, hub=True, **kw)
        status, data = hi("GET", "contacts", {"since": "0"}, caller="booklet")
        self.assertEqual((status, len(data["items"])), (200, 1))
        self.assertEqual(hi("PUT", f"contacts/{a['id']}", body={"id": "x"}, caller="booklet")[0], 400)
        r = ct.public(hub.add_request(a["id"], "fold"))
        hub.decide(r["id"], True)
        back = {**ct.public(hub.request(r["id"])), "state": {**r["state"], "v": "open", "at": self.clock.t + 99, "by": "fold"}}
        self.assertEqual(hi("PUT", f"requests/{r['id']}", body=back, caller="fold"), (409, {"error": "backward"}))

    def test_caller_for(self):
        keys = {"booklet": "k1", "fold": "k2"}
        self.assertEqual(ct.caller_for("Bearer k2", keys), "fold")
        for bad in ("Bearer k3", "k1", "", None, "Bearer "):
            self.assertIsNone(ct.caller_for(bad, keys))
        self.assertIsNone(ct.caller_for("Bearer ", {"x": ""}))

    def test_route_order_and_uuid4(self):
        a = self.person()
        r = self.book.add_request(a["id"], "booklet")
        ha = lambda *x, **kw: ct.handle_admin(self.book, *x, **kw)
        self.assertEqual(ha("GET", "requests")[1]["items"][0]["id"], r["id"])  # requests vor <id>
        self.assertEqual(ha("GET", "requests/")[0], 200)
        self.assertEqual(ha("GET", a["id"])[0], 200)
        for bad in ("abc", a["id"].upper(), "00000000-0000-1000-8000-000000000000", "../x"):
            self.assertEqual(ha("GET", bad), (404, {"error": "notFound"}), bad)
            self.assertEqual(ha("POST", f"{bad}/disable", body={"on": True})[0], 404)
        self.assertEqual(ha("POST", "requests/abc/decide", body={"ok": True}), (404, {"error": "notFound"}))

    def test_admin(self):
        status, a = ct.handle_admin(self.book, "POST", "", body={"first": "A", "last": "B", "email": "a@b.ch"},
                                    who="admin:booklet")
        self.assertEqual((status, a["state"]["who"]), (201, "admin:booklet"))
        self.assertEqual(ct.handle_admin(self.book, "POST", "", body={"first": "A", "last": "B", "email": "a@b.ch"})[1]["error"],
                         "emailTaken")
        status, data = ct.handle_admin(self.book, "GET", "")
        self.assertEqual((status, data["items"][0]["blocked"], data["sync"]["enabled"]), (200, False, False))
        self.assertEqual(ct.handle_admin(self.book, "POST", f"{a['id']}/disable", body={"on": True, "scope": "brand"})[0], 200)
        self.assertTrue(self.book.blocked(a["id"]))
        self.assertEqual(ct.handle_admin(self.book, "GET", f"{a['id']}/export")[0], 200)
        r = self.book.add_request(a["id"], "booklet")
        status, data = ct.handle_admin(self.book, "GET", "requests")
        self.assertEqual((data["items"][0]["name"], data["items"][0]["blocked"]), ("A B", True))
        self.assertEqual(ct.handle_admin(self.book, "POST", f"requests/{r['id']}/decide", body={"ok": True})[1]["error"],
                         "contactBlocked")
        self.assertEqual(ct.handle_admin(self.book, "DELETE", a["id"]), (200, {"ok": True}))
        self.assertEqual(ct.handle_admin(self.book, "GET", a["id"])[0], 404)


class Spy:
    """Adressbuch, das jeden Zugriff des öffentlichen Formulars mitschreibt."""

    def __init__(self, book):
        self._book, self.used = book, set()

    def __getattr__(self, name):
        self.used.add(name)
        return getattr(self._book, name)


class FormTest(Base):
    def setUp(self):
        super().setUp()
        self.spy = Spy(self.book)
        self.form = cr.Form(self.spy, lambda: WISHES, min_seconds=0)

    def send(self, ip="1.2.3.4", **kw):
        body = {"first": "Anna", "last": "Muster", "email": "anna@x.ch", "wish": "booklet",
                "params": {"occasion": "Hochzeit"}, "reason": "Bitte", **kw}
        return self.form.submit(json.dumps(body).encode(), ip)

    def test_new_request(self):
        answer, r, notify = self.send()
        self.assertEqual(answer, {"ok": True})
        self.assertTrue(notify)
        self.assertEqual((r["state"]["v"], r["params"]), ("open", {"occasion": "Hochzeit"}))
        self.assertEqual(self.book.contact(r["contact"])["state"]["v"], "open")

    def test_public_never_reads_contacts(self):
        """Der öffentliche Teil gibt nie Kontakte aus und braucht nur die freigegebenen Aufrufe."""
        known = self.person(email="anna@x.ch", phone="079 123 45 67", note="geheim")
        outputs = [cr.handle_public(self.form, "GET", ip="1.1.1.1")]
        for kw in ({}, {"email": "neu@x.ch"}, {"email": "x"}, {"website": "spam"}):
            body = {"first": "A", "last": "B", "email": "anna@x.ch", "wish": "booklet", "params": {"occasion": "x"}, **kw}
            outputs.append(cr.handle_public(self.form, "POST", json.dumps(body).encode(), "1.1.1.2"))
        self.form.runner.flush()
        self.assertIsNotNone(self.book.by_email("neu@x.ch"))  # im Arbeitsfaden gespeichert
        dump = json.dumps(outputs, ensure_ascii=False)
        for secret in (known["id"], "anna@x.ch", "Muster", "+41791234567", "geheim", "neu@x.ch"):
            self.assertNotIn(secret, dump)
        self.assertEqual(outputs[1], outputs[2])  # bekannt und neu: gleiche Antwort
        self.assertTrue(self.spy.used <= set(cr.PUBLIC_USES), self.spy.used)
        self.assertNotIn("contacts", self.spy.used)
        self.assertNotIn("changes", self.spy.used)

    def test_one_open_per_email(self):
        self.send()
        answer, r, notify = self.send(first="Andere")
        self.assertEqual((answer, r, notify), ({"ok": True}, None, False))
        self.assertEqual(len(self.book.contacts()), 1)
        self.assertEqual(self.book.contacts()[0]["first"], "Anna")  # Formular ändert nie bestehende Kontakte

    def test_blocked_rejected_silently(self):
        c = self.person(email="anna@x.ch")
        self.book.disable(c["id"], True, "global")
        answer, r, notify = self.send()
        self.assertEqual(answer, {"ok": True})
        self.assertFalse(notify)
        self.assertEqual((r["state"]["v"], r["state"]["note"]), ("rejected", "disabled"))

    def test_guards(self):
        answer, r, notify = self.send(website="http://spam")
        self.assertEqual((answer, r), ({"ok": True}, None))
        self.assertEqual(self.book.contacts(), [])
        with self.assertRaises(ct.ContactError) as e:
            self.form.submit(b"x" * 1025, "9.9.9.9")
        self.assertEqual((e.exception.code, e.exception.status), ("tooLarge", 413))
        with self.assertRaises(ct.ContactError) as e:
            self.send(params={})
        self.assertEqual(e.exception.field, "params.occasion")
        with self.assertRaises(ct.ContactError):
            self.send(wish="nothing")
        for i in range(self.form.limiter.per_hour - 3):  # 3 schon verbraucht; tooLarge zählt nicht
            self.send(email=f"p{i}@x.ch")
        with self.assertRaises(ct.ContactError) as e:
            self.send(email="last@x.ch")
        self.assertEqual((e.exception.code, e.exception.status), ("tooMany", 429))
        self.send(ip="5.6.7.8", email="other@x.ch")

    def test_reason_too_long_400(self):
        form = cr.Form(self.book, lambda: WISHES, cr.Limiter(100), min_seconds=0)
        body = {"first": "A", "last": "B", "email": "long@x.ch", "params": {"occasion": "x"}, "reason": "r" * 301}
        status, data = cr.handle_public(form, "POST", json.dumps(body).encode(), "1.1.1.1")
        self.assertEqual((status, data), (400, {"error": "tooLong", "field": "reason", "max": 300}))
        form.runner.flush()
        self.assertIsNone(self.book.by_email("long@x.ch"))  # vor jeder Suche abgewiesen, nichts angelegt
        body["reason"] = "r" * 300
        self.assertEqual(cr.handle_public(form, "POST", json.dumps(body).encode(), "1.1.1.1")[0], 200)

    def test_form_fields_too_long(self):
        form = cr.Form(self.book, lambda: WISHES, cr.Limiter(100), min_seconds=0)
        base = {"first": "A", "last": "B", "email": "f@x.ch", "params": {"occasion": "o" * 80}}
        cases = [("first", {"first": "a" * 61}, 60), ("last", {"last": "b" * 61}, 60),
                 ("params.occasion", {"params": {"occasion": "o" * 81}}, 80)]
        for field, change, limit in cases:
            status, data = cr.handle_public(form, "POST", json.dumps({**base, **change}).encode(), "1.1.1.1")
            self.assertEqual((status, data), (400, {"error": "tooLong", "field": field, "max": limit}))
        form.runner.flush()
        self.assertIsNone(self.book.by_email("f@x.ch"))  # nichts angelegt
        ok = {**base, "first": "a" * 60, "last": "b" * 60}
        self.assertEqual(cr.handle_public(form, "POST", json.dumps(ok).encode(), "1.1.1.1")[0], 200)

    def test_form_param_never_above_core(self):
        wishes = [{"wish": "booklet", "params": [{"name": "occasion", "max": 999}]}]
        form = cr.Form(self.book, lambda: wishes, cr.Limiter(100), min_seconds=0)
        body = {"first": "A", "last": "B", "email": "g@x.ch", "params": {"occasion": "o" * 201}}
        self.assertEqual(cr.handle_public(form, "POST", json.dumps(body).encode(), "1.1.1.1")[1]["max"], 200)

    def test_client_ip(self):
        proxies = ("172.18.0.2",)
        self.assertEqual(cr.client_ip("1.2.3.4", "9.9.9.9", proxies), "1.2.3.4")  # nicht vom Proxy: Absender
        self.assertEqual(cr.client_ip("172.18.0.2", "9.9.9.9, 8.8.8.8", proxies), "8.8.8.8")
        self.assertEqual(cr.client_ip("172.18.0.2", "8.8.8.8, 172.18.0.2", proxies), "8.8.8.8")
        self.assertEqual(cr.client_ip("172.18.0.2", "", proxies), "172.18.0.2")
        self.assertEqual(cr.client_ip("172.18.0.2", "9.9.9.9"), "172.18.0.2")  # ohne Liste: nie XFF

    def test_total_limit(self):
        lim = cr.Limiter(5, 3, clock=lambda: 0.0)
        self.assertTrue(all(lim.allow(f"10.0.0.{i}") for i in range(3)))
        self.assertFalse(lim.allow("10.0.0.9"))
        self.assertEqual(cr.Limiter().total, 50)

    def test_429_no_notify(self):
        told = []
        form = cr.Form(self.book, lambda: WISHES, cr.Limiter(1, clock=lambda: 0.0), min_seconds=0, notify=told.append,
                       runner=lambda fn: fn())
        body = json.dumps({"first": "A", "last": "B", "email": "a@x.ch", "params": {"occasion": "x"}}).encode()
        self.assertEqual(cr.handle_public(form, "POST", body, "1.1.1.1")[0], 200)
        status, data = cr.handle_public(form, "POST", body.replace(b"a@x", b"b@x"), "1.1.1.1")
        self.assertEqual((status, data["error"], len(told)), (429, "tooMany", 1))
        self.assertIsNone(self.book.by_email("b@x.ch"))

    def test_notify_only_new(self):
        """Gemeldet wird nur eine neue offene Anfrage, nicht doppelte oder gesperrte."""
        told = []
        blocked = self.book.add_contact({"first": "B", "last": "B", "email": "blocked@x.ch"})
        self.book.disable(blocked["id"], True, "global")
        form = cr.Form(self.book, lambda: WISHES, cr.Limiter(100), min_seconds=0, notify=told.append)
        for email in ("n@x.ch", "n@x.ch", "blocked@x.ch"):
            body = {"first": "A", "last": "B", "email": email, "params": {"occasion": "x"}}
            self.assertEqual(cr.handle_public(form, "POST", json.dumps(body).encode(), "1.1.1.1"), (200, {"ok": True}))
        form.runner.flush()
        self.assertEqual([r["contact"] for r in told], [self.book.by_email("n@x.ch")["id"]])
        self.assertEqual(self.book.open_request(blocked["id"]), None)

    def test_store_fails_same_answer(self):
        """Scheitert das Speichern, bekommt der Besucher dasselbe {"ok": true}; der Fehler geht ohne Inhalt an on_error."""
        errors, told = [], []

        def broken(*a, **kw):
            raise OSError("Platte voll: anna@x.ch")
        self.book.add_contact = broken
        form = cr.Form(self.book, lambda: WISHES, cr.Limiter(100), min_seconds=0, notify=told.append,
                       on_error=errors.append)
        body = {"first": "A", "last": "B", "email": "anna@x.ch", "params": {"occasion": "x"}}
        self.assertEqual(cr.handle_public(form, "POST", json.dumps(body).encode(), "1.1.1.1"), (200, {"ok": True}))
        form.runner.flush()
        self.assertEqual(([type(e) for e in errors], told), ([OSError], []))
        # der Faden lebt weiter
        del self.book.add_contact
        cr.handle_public(form, "POST", json.dumps(body).encode(), "1.1.1.1")
        form.runner.flush()
        self.assertEqual(len(told), 1)

    def test_report_without_content(self):
        import contextlib
        import io
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            cr._report(OSError("anna@x.ch"))
        self.assertEqual(err.getvalue(), "contact_request: speichern fehlgeschlagen (OSError)\n")

    def test_worker_full(self):
        errors = []
        w = cr.Worker(errors.append, size=1)
        gate = threading.Event()
        w(gate.wait)
        _time.sleep(0.05)  # der Faden hält den ersten Auftrag
        w(lambda: None)
        w(lambda: None)  # Schlange voll
        gate.set()
        w.flush()
        self.assertEqual([type(e) for e in errors], [queue.Full])

    def test_same_time_padding(self):
        """ME D: die Antwortzeit verrät nichts; aufgefüllt auf min_seconds (Attrappen-Uhr)."""
        t, slept = [0.0], []
        form = cr.Form(self.book, lambda: WISHES, min_seconds=0.3, clock=lambda: t[0], sleep=slept.append)
        orig = form.check

        def slow(raw, ip):
            t[0] += 0.05
            return orig(raw, ip)
        form.check = slow
        cr.handle_public(form, "POST", b"{}", "1.1.1.1")
        self.assertAlmostEqual(slept[0], 0.25)

    def test_same_time_measured(self):
        """ME D gemessen: neue, bekannte, doppelte, gesperrte E-Mail und Köder dauern gleich lang, auch wenn das Speichern
        (Windows: Virenscanner, Platte) länger braucht als min_seconds. Je Fall der Median aus drei Runden, damit das
        zufällige Rauschen von sleep nicht zählt; ein Leck läge bei 0,2 + 0,35 s."""
        import statistics
        blocked = self.book.add_contact({"first": "B", "last": "B", "email": "blocked@x.ch"})
        self.book.disable(blocked["id"], True, "global")
        form = cr.Form(self.book, lambda: WISHES, cr.Limiter(100), min_seconds=0.2)
        real_add, real_req = self.book.add_contact, self.book.add_request

        def slow(fn):
            def run(*a, **kw):
                _time.sleep(0.35)
                return fn(*a, **kw)
            return run
        times = {}
        for r in range(3):
            self.person(email=f"known{r}@x.ch")
            self.book.add_contact, self.book.add_request = slow(real_add), slow(real_req)
            for name, email in (("new", f"fresh{r}@x.ch"), ("known", f"known{r}@x.ch"), ("dup", f"known{r}@x.ch"),
                                ("blocked", "blocked@x.ch"), ("spam", "s@x.ch")):
                body = {"first": "A", "last": "B", "email": email, "params": {"occasion": "x"}}
                if name == "spam":
                    body["website"] = "x"
                start = _time.perf_counter()
                status, data = cr.handle_public(form, "POST", json.dumps(body).encode(), "1.1.1.1")
                times.setdefault(name, []).append(_time.perf_counter() - start)
                self.assertEqual((status, data), (200, {"ok": True}), name)
                form.runner.flush()  # Speichern ausserhalb der Messung fertig, damit die Fälle sich nicht überlappen
            self.book.add_contact, self.book.add_request = real_add, real_req
        mid = {k: statistics.median(v) for k, v in times.items()}
        self.assertGreaterEqual(min(min(v) for v in times.values()), 0.19, times)
        self.assertLess(max(max(v) for v in times.values()), 0.45, times)  # nie das Speichern (0,35 s) dazu
        self.assertLess(max(mid.values()) - min(mid.values()), 0.05, mid)
        self.assertIsNotNone(self.book.by_email("fresh2@x.ch"))
        self.assertEqual(self.book.open_request(self.book.by_email("known0@x.ch")["id"])["wish"], "booklet")

    def test_limiter_window(self):
        t = [0.0]
        lim = cr.Limiter(2, 100, clock=lambda: t[0])
        self.assertTrue(lim.allow("a") and lim.allow("a"))
        self.assertFalse(lim.allow("a"))
        t[0] = 3601
        self.assertTrue(lim.allow("a"))


if __name__ == "__main__":
    unittest.main()
