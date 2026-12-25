"""Smart-Daten zu den Kontakten (1.0.237): nur in Smart-Album, nie im Abgleich mit den anderen Marken.

Datei contact_smart.json in DATA_DIR:
  contacts    {Kontakt-ID: {name, face, greet, rel {Kontakt-ID: Art}, pic {person|asset}, sa, code, page}}
              name: freiwilliger Anzeigename, fehlt er, gilt «Vorname Nachname»
              page {id, key, key_hash, created}: persönliche Homepage /p/<id>/#<key>. Dazu off, until, info (Hinweise gelesen),
              mails (Zeiten der letzten Mails), revoke {before, open [Marke]} (Widerruf noch nicht bestätigt). Der Schlüssel steht nur
              hier: nie in Antworten, Export, Abgleich oder Log (view gibt ihn nicht heraus)
  incomplete  {Kontakt-ID: {id, first, last, email, phone, lang, note, birth, created, updated}}
              Kontakte ohne E-Mail oder Nachname. Mit beidem werden sie ein Kontakt im Adressbuch (complete).
  groups      [{id "pg_…", name, greet, pic, members [Kontakt-ID], rule, code}]
              rule: {op, items} aus Mitgliedern ({"contact": id}). Das Gesicht kommt beim Lesen vom Kontakt.
              auto "all" (1.0.252): «Alle Kontakte». members ist in der Datei leer und wird beim Lesen berechnet.
  to          {"zip:<id>"|"up:<id>": Kontakt- oder Gruppen-ID}: ZIP-Downloads und Upload-Bereiche, die jemandem zugewiesen
              sind. Fehlt der Eintrag, ist der Link anonym. Er steht hier und nicht beim Link: Dessen Seite weiss nichts davon.
  codes       {Code aus «Personen»: Kontakt- oder Gruppen-ID, "" = bewusst so gelassen} (1.0.238): Zuordnung der Übernahme.
              Ein Kontakt kann mehrere Codes haben; code beim Kontakt ist der, über den er teilt.
  pairs       ["CodeA|CodeB"]: Beziehungen aus «Personen», die entschieden sind. Nur diese gleicht der Kontakt dort ab.

Die Sperre ist die des Adressbuchs: seine Rückrufe und die Aufrufe hier greifen so nie gegenläufig zu.
"""
import hashlib
import json
import os
import secrets
import threading
import time

import contacts as contactsmod

FIELDS = ("first", "last", "email", "phone", "lang", "note", "birth")
RULE_DEPTH, RULE_ITEMS, GREET_LEN, GROUP_NAME_LEN, SHOW_NAME_LEN = 3, 500, 80, 80, 80
ALL_NAME = "Alle Kontakte"


class Missing(ValueError):
    """Kontakt oder Gruppe gibt es nicht (mehr): 404."""


def full_name(rec):
    return " ".join(x for x in (rec.get("first") or "", rec.get("last") or "") if x)


def new_page(used):
    """Seitendaten eines Kontakts: Link-ID (nicht in used) und Schlüssel, dazu sein Hash zum Nachschlagen."""
    pid = secrets.token_hex(8)
    while pid in used:
        pid = secrets.token_hex(8)
    key = secrets.token_urlsafe(32)
    return {"id": pid, "key": key, "key_hash": hashlib.sha256(key.encode()).hexdigest(), "created": int(time.time())}


def new_code():
    """Code für /s/<Code>: gleiches Muster wie bei «Personen», NPM leitet es weiter."""
    return "sa" + "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(16))


def clean_partial(body):
    """Angaben eines unvollständigen Kontakts: Vorname Pflicht, alles andere darf fehlen."""
    body = body if isinstance(body, dict) else {}
    return {"first": contactsmod.clean_name(body.get("first"), "first"),
            "last": contactsmod.clean_limited(body.get("last"), contactsmod.NAME_LEN, "last"),
            "email": contactsmod.clean_email(body.get("email")) if str(body.get("email") or "").strip() else "",
            "phone": contactsmod.clean_phone(body.get("phone")), "birth": contactsmod.clean_birth(body.get("birth")),
            "lang": "en" if body.get("lang") == "en" else "de",
            "note": contactsmod.clean_limited(body.get("note"), contactsmod.NOTE_LEN, "note")}


def rule_contacts(n):
    """Kontakte der Formel, ohne Doppelte."""
    if "contact" in n:
        return [n["contact"]]
    return list(dict.fromkeys(c for x in n["items"] for c in rule_contacts(x)))


def clean_rule(n, members, depth=1):
    """Formel aus Mitgliedern: Klammern mit UND/ODER, höchstens RULE_DEPTH Ebenen; die oberste darf leer sein."""
    if not isinstance(n, dict):
        raise ValueError("Formel ungültig")
    if "items" in n or "op" in n:
        if depth > RULE_DEPTH:
            raise ValueError(f"Höchstens {RULE_DEPTH} Ebenen (Klammern) in der Formel")
        if n.get("op") not in ("and", "or"):
            raise ValueError("Verknüpfung muss UND oder ODER sein")
        if n.get("without"):
            raise ValueError("Personen-Gruppen kennen kein «ohne»")
        items = n.get("items") or []
        if not isinstance(items, list) or len(items) > RULE_ITEMS:
            raise ValueError("Formel ungültig")
        items = [clean_rule(x, members, depth + 1) for x in items]
        if depth > 1 and not items:
            raise ValueError("Jede Klammer braucht mindestens eine Person")
        return {"op": n["op"], "items": items}
    if depth == 1 or set(n) != {"contact"} or n["contact"] not in members:
        raise ValueError("In der Formel sind nur Mitglieder der Gruppe erlaubt")
    return {"contact": n["contact"]}


def map_rule(n, fn, top=True):
    """Formel mit fn(Kontakt-ID) → neuer Baustein oder None (fällt weg); leer gewordene Klammern fallen auch weg."""
    if "contact" in n:
        return fn(n["contact"])
    items = [x for x in (map_rule(x, fn, False) for x in n["items"]) if x]
    return {"op": n["op"], "items": items} if items or top else None


class Store:
    def __init__(self, path, book, rel_kinds, rel_back):
        self.path, self.book, self.kinds, self.back = path, book, rel_kinds, rel_back
        self.lock = book.lock
        self._file = threading.Lock()  # nur ums Lesen und Ersetzen der Datei: Windows verweigert sonst eines von beiden
        book.on_delete.append(self.forget)

    # ---------- Datei ----------
    def load(self):
        data = {}
        with self._file:
            if os.path.exists(self.path):
                with open(self.path, encoding="utf-8") as f:
                    data = json.load(f)
        data = {"contacts": data.get("contacts") or {}, "incomplete": data.get("incomplete") or {},
                "groups": data.get("groups") or [], "to": data.get("to") or {}, "codes": data.get("codes") or {},
                "pairs": data.get("pairs") or []}
        for g in data["groups"]:
            if g.get("auto"):
                g["members"] = self.everyone(data)
        return data

    def everyone(self, data):
        """Mitglieder von «Alle Kontakte»: vollständige und unvollständige Kontakte. Wer gesperrt ist, nur angefragt hat oder
        abgelehnt wurde, gehört nicht dazu."""
        return [c["id"] for c in list(self.book.data["contacts"].values()) if not c.get("deleted")
                and (c.get("state") or {}).get("v") not in ("open", "rejected") and not self.book.blocked(c["id"])] + list(data["incomplete"])

    def save(self, data):
        data["contacts"] = {k: v for k, v in data["contacts"].items() if v}
        out = dict(data, groups=[dict(g, members=[]) if g.get("auto") else g for g in data["groups"]])
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        with self._file:
            os.replace(tmp, self.path)

    # ---------- Kontakte ----------
    def person(self, cid, data=None):
        """Angaben eines Kontakts, vollständig (Adressbuch) oder unvollständig; None wenn es ihn nicht gibt."""
        if not isinstance(cid, str):
            return None
        return self.book.contact(cid) or (data or self.load())["incomplete"].get(cid)

    def need(self, cid, data):
        rec = self.person(cid, data)
        if not rec:
            raise Missing("Kontakt nicht gefunden")
        return rec

    def name(self, cid, data=None):
        """Anzeigename, sonst «Vorname Nachname»; "" wenn es den Kontakt nicht gibt."""
        data = data or self.load()
        rec = self.person(cid, data)
        return ((data["contacts"].get(cid) or {}).get("name") or full_name(rec)) if rec else ""

    def get(self, cid):
        return dict(self.load()["contacts"].get(cid) or {})

    def update(self, cid, **fields):
        """Felder setzen; leer oder None entfernt das Feld."""
        with self.lock:
            data = self.load()
            self.need(cid, data)
            r = data["contacts"].setdefault(cid, {})
            for k, v in fields.items():
                if v:
                    r[k] = v
                else:
                    r.pop(k, None)
            self.save(data)
            return dict(r)

    def view(self):
        """Stand für die Oberfläche; Verweise auf nicht mehr vorhandene Kontakte bleiben weg."""
        data = self.load()
        ok = {c["id"] for c in self.book.contacts()} | set(data["incomplete"])
        out = {}
        for cid, r in data["contacts"].items():
            if cid in ok:
                out[cid] = dict(r, rel={k: v for k, v in (r.get("rel") or {}).items() if k in ok})
                if r.get("page"):  # ohne Schlüssel und Hash
                    out[cid]["page"] = {k: r["page"][k] for k in ("id", "created", "off", "until", "revoke") if k in r["page"]}
        return {"contacts": out, "incomplete": sorted(data["incomplete"].values(), key=lambda c: full_name(c).lower()),
                "groups": [dict(g, members=[c for c in g["members"] if c in ok]) for g in self.groups(data)]}

    def ensure_pages(self, codes=()):
        """Jeder Kontakt hat eine persönliche Seite (page) und eine Albumübersicht. Bis zum ersten Teilen ist deren Code nur
        vorgemerkt (spare) und erscheint nicht unter «Personen»; codes = vergebene Codes. Bestehendes bleibt, wie es ist.
        Personengruppen haben nur die Albumübersicht. Wer nur angefragt hat (Zustand open), ist noch kein Kontakt."""
        with self.lock:
            data, n = self.load(), 0
            ids = [c["id"] for c in self.book.contacts() if (c.get("state") or {}).get("v") != "open"]
            used = {r["page"]["id"] for r in data["contacts"].values() if r.get("page")}
            for c in ids + list(data["incomplete"]):
                r = data["contacts"].setdefault(c, {})
                if not r.get("page"):
                    r["page"], n = new_page(used), n + 1
                    used.add(r["page"]["id"])
            for r in [data["contacts"][c] for c in ids + list(data["incomplete"])] + data["groups"]:
                if not r.get("spare") and r.get("code") not in codes:
                    r["spare"], n = new_code(), n + 1
            if n:
                self.save(data)
            return n

    def spare(self, code):
        """Kontakt oder Gruppe mit diesem vorgemerkten Code: ("contact"|"group", ID), sonst None."""
        data = self.load()
        for cid, r in data["contacts"].items():
            if code and r.get("spare") == code:
                return "contact", cid
        return next((("group", g["id"]) for g in data["groups"] if code and g.get("spare") == code), None)

    def set_page(self, cid, renew=False, **fields):
        """Persönliche Seite: off (True/None) und until (JJJJ-MM-TT/None), oder renew = neue Adresse mit neuem Schlüssel."""
        with self.lock:
            data = self.load()
            page = (data["contacts"].get(cid) or {}).get("page")
            if not page:
                raise Missing("Kontakt nicht gefunden")
            if renew:  # der Mailzähler bleibt, sonst hebt «Link erneuern» die Grenze auf
                used = {r["page"]["id"] for r in data["contacts"].values() if r.get("page")}
                page = data["contacts"][cid]["page"] = dict(new_page(used), **{k: page[k] for k in ("until", "info", "mails") if k in page})
            for k, v in fields.items():
                if v is None:
                    page.pop(k, None)
                else:
                    page[k] = v
            self.save(data)
            return dict(page)

    def by_page(self, link_id):
        """(Kontakt-ID, Seitendaten mit Schlüssel) zur Link-ID, sonst (None, None). Nur für den Server, nie ausgeben."""
        data = self.load()
        for cid, r in data["contacts"].items():
            if link_id and (r.get("page") or {}).get("id") == link_id and self.person(cid, data):
                return cid, dict(r["page"])
        return None, None

    def pages(self):
        """{Kontakt-ID: Seitendaten} aller vorhandenen Kontakte. Nur für den Server."""
        data = self.load()
        return {c: dict(r["page"]) for c, r in data["contacts"].items() if r.get("page") and self.person(c, data)}

    def set_face(self, cid, face):
        """Immich-Gesicht setzen oder lösen (""). Ein Gesicht gehört höchstens zu einem Kontakt.
        Wechselt es, passt ein verknüpftes Smart-Album nicht mehr und wird gelöst."""
        with self.lock:
            data = self.load()
            self.need(cid, data)
            if face:
                for other, r in data["contacts"].items():
                    if other != cid and r.get("face") == face and self.person(other, data):
                        raise ValueError(f"Dieses Gesicht gehört schon zu «{self.name(other, data)}»")
            old = (data["contacts"].get(cid) or {}).get("face") or ""
            return self.update(cid, face=face, **({"sa": None} if face != old else {}))

    def set_rel(self, cid, rel):
        """Beziehungen {Kontakt-ID: Art} ersetzen, beim Gegenüber in Gegenrichtung."""
        if not isinstance(rel, dict):
            raise ValueError("rel: {Kontakt: Art}")
        with self.lock:
            data = self.load()
            self.need(cid, data)
            for c, k in rel.items():
                if c == cid or not self.person(c, data):
                    raise ValueError("Unbekannter Kontakt")
                if k not in self.kinds:
                    raise ValueError("Bitte für jede Beziehung eine Art wählen")
            recs = data["contacts"]
            recs.setdefault(cid, {})["rel"] = dict(rel)
            for c, k in rel.items():
                recs.setdefault(c, {}).setdefault("rel", {})[cid] = self.back.get(k, k)
            for c, r in recs.items():
                if c != cid and c not in rel:
                    (r.get("rel") or {}).pop(cid, None)
                if not r.get("rel"):
                    r.pop("rel", None)
            self.save(data)
            return dict(rel)

    # ---------- Unvollständige Kontakte ----------
    def _free(self, email, cid, data):
        """Eine E-Mail steht höchstens einmal, im Adressbuch und bei den unvollständigen."""
        if not email:
            return
        other = self.book.by_email(email) or next((c for c in data["incomplete"].values() if c["email"] == email), None)
        if other and other["id"] != cid:
            raise contactsmod.ContactError("email", "emailTaken", 409, id=other["id"])

    def add_incomplete(self, body, who=""):
        """Neuer Kontakt. Mit Nachname und E-Mail kommt er gleich ins Adressbuch. Antwort: (Datensatz, vollständig)."""
        with self.lock:
            data, rec = self.load(), clean_partial(body)
            self._free(rec["email"], None, data)
            if rec["last"] and rec["email"]:
                return self.book.add_contact(rec, who=who), True
            t = contactsmod.now_ms()
            rec = {"id": contactsmod.new_id(), **rec, "created": t, "updated": t}
            data["incomplete"][rec["id"]] = rec
            self.save(data)
            return rec, False

    def edit_incomplete(self, cid, body, who=""):
        """Angaben ändern. Sind Nachname und E-Mail da, wird daraus ein Kontakt im Adressbuch: Er bekommt dort eine neue ID,
        Gesicht, Beziehungen, Gruppen und Smart-Album ziehen mit. Antwort: (Datensatz, vollständig)."""
        with self.lock:
            data = self.load()
            old = data["incomplete"].get(cid)
            if not old:
                raise Missing("Kontakt nicht gefunden")
            rec = clean_partial({**old, **(body if isinstance(body, dict) else {})})
            self._free(rec["email"], cid, data)
            if rec["last"] and rec["email"]:
                new = self.book.add_contact(rec, who=who)
                self._move(data, cid, new["id"])
                self.save(data)
                return new, True
            old.update(rec, updated=contactsmod.now_ms())
            self.save(data)
            return old, False

    @staticmethod
    def _move(data, old, new):
        data["incomplete"].pop(old, None)
        if old in data["contacts"]:
            data["contacts"][new] = data["contacts"].pop(old)
        for r in data["contacts"].values():
            if old in (r.get("rel") or {}):
                r["rel"][new] = r["rel"].pop(old)
        for g in data["groups"]:
            g["members"] = [new if c == old else c for c in g["members"]]
            g["rule"] = map_rule(g["rule"], lambda c: {"contact": new if c == old else c})
        for m in ("to", "codes"):
            data[m] = {k: new if v == old else v for k, v in data[m].items()}

    def delete_incomplete(self, cid):
        with self.lock:
            if cid not in self.load()["incomplete"]:
                raise Missing("Kontakt nicht gefunden")
            self.forget(cid)

    # ---------- Aufräumen ----------
    def forget(self, *cids):
        """Alles zu gelöschten Kontakten entfernen: Angaben, Gegenseite der Beziehungen, Mitgliedschaften, Formeln.
        Zugewiesene ZIP-Downloads und Upload-Bereiche bleiben und sind wieder anonym."""
        with self.lock:
            data, gone = self.load(), set(cids)
            before = json.dumps(data, sort_keys=True)
            for c in gone:
                code = (data["contacts"].pop(c, None) or {}).get("code")
                if code:
                    data["codes"][code] = ""  # nicht von selbst nochmals zur Übernahme vorschlagen
                data["incomplete"].pop(c, None)
            for r in data["contacts"].values():
                if gone & (r.get("rel") or {}).keys():
                    r["rel"] = {k: v for k, v in r["rel"].items() if k not in gone}
                    if not r["rel"]:
                        r.pop("rel")
            for g in data["groups"]:
                g["members"] = [c for c in g["members"] if c not in gone]
                g["rule"] = map_rule(g["rule"], lambda c: None if c in gone else {"contact": c})
            data["to"] = {k: v for k, v in data["to"].items() if v not in gone}
            data["codes"] = {k: "" if v in gone else v for k, v in data["codes"].items()}
            if json.dumps(data, sort_keys=True) != before:
                self.save(data)

    def sweep(self):
        """Fristen des Adressbuchs (Book.expire) rufen on_delete nicht: Kontakte mit Grabstein hier nachziehen.
        Nur mit Grabstein, nie bloss «unbekannt»: ein leeres oder unlesbares Adressbuch löscht hier nichts."""
        with self.lock:
            data = self.load()
            ids = set(data["contacts"]) | {c for g in data["groups"] for c in g["members"]} | set(data["to"].values()) | \
                set(data["codes"].values())
            gone = [c for c in ids if (self.book.data["contacts"].get(c) or {}).get("deleted")]
            if gone:
                self.forget(*gone)
            return len(gone)

    # ---------- Gruppen ----------
    def groups(self, data=None):
        return sorted((data or self.load())["groups"], key=lambda g: (g["name"].lower(), g["id"]))

    def group(self, gid, data=None):
        g = next((x for x in (data or self.load())["groups"] if x["id"] == gid), None)
        if not g:
            raise Missing("Gruppe nicht gefunden")
        return g

    @staticmethod
    def _group_name(v):
        s = " ".join(str(v or "").split())
        if not s:
            raise ValueError("Name der Gruppe fehlt")
        if len(s) > GROUP_NAME_LEN:
            raise ValueError(f"Name zu lang (höchstens {GROUP_NAME_LEN} Zeichen)")
        return s

    def add_group(self, body):
        with self.lock:
            data = self.load()
            g = {"id": "pg_" + secrets.token_hex(4), "name": self._group_name(body.get("name")), "greet": "", "pic": {},
                 "members": [], "rule": {"op": "and", "items": []}, "code": ""}
            data["groups"].append(g)
            self._edit(g, body, data)
            self.save(data)
            return g

    def ensure_all(self):
        """Die Gruppe «Alle Kontakte» gibt es, sobald es einen Kontakt gibt, und nur einmal. Ihr Link gilt für alle, auch für
        künftige Kontakte. Name, Anrede und Bild sind frei, Mitglieder und Löschen nicht."""
        with self.lock:
            data = self.load()
            if any(g.get("auto") for g in data["groups"]) or not self.everyone(data):
                return
            data["groups"].append({"id": "pg_" + secrets.token_hex(4), "name": ALL_NAME, "greet": "", "pic": {}, "members": [],
                                   "rule": {"op": "and", "items": []}, "code": "", "auto": "all"})
            self.save(data)

    def edit_group(self, gid, body):
        with self.lock:
            data = self.load()
            g = self.group(gid, data)
            self._edit(g, body, data)
            self.save(data)
            return g

    def _edit(self, g, body, data):
        if g.get("auto") and ("members" in body or "rule" in body):
            raise ValueError(f"«{g['name']}» führt die Mitglieder von selbst")
        if "name" in body and body["name"] != g["name"]:  # ein übernommener Name darf länger sein
            g["name"] = self._group_name(body["name"])
        if "greet" in body:
            g["greet"] = " ".join(str(body["greet"] or "").split())[:GREET_LEN]
        if "members" in body:
            m = body["members"]
            if not isinstance(m, list) or not all(self.person(c, data) for c in m):
                raise ValueError("Unbekannter Kontakt")
            g["members"] = list(dict.fromkeys(m))
            g["rule"] = map_rule(g["rule"], lambda c: {"contact": c} if c in g["members"] else None)
        if "rule" in body:
            g["rule"] = clean_rule(body["rule"] or {"op": "and", "items": []}, set(g["members"]))

    def set_group(self, gid, **fields):
        """Vom Server gesetzte Felder (pic, code)."""
        with self.lock:
            data = self.load()
            g = self.group(gid, data)
            g.update(fields)
            self.save(data)
            return g

    def delete_group(self, gid):
        with self.lock:
            data = self.load()
            g = self.group(gid, data)
            if g.get("auto"):
                raise ValueError(f"«{g['name']}» lässt sich nicht löschen")
            data["groups"] = [x for x in data["groups"] if x["id"] != gid]
            data["to"] = {k: v for k, v in data["to"].items() if v != gid}
            data["codes"] = {k: "" if v == gid else v for k, v in {**data["codes"], **({g["code"]: gid} if g.get("code") else {})}.items()}
            self.save(data)
            return g

    def to_group(self, cid):
        """Neue Personengruppe aus einem Kontakt: Name, Anrede, Bild, alle Codes, die vorgemerkte Übersicht und zugewiesene Links
        ziehen um. Gesicht, Smart-Album, Beziehungen, Mitgliedschaften und persönliche Seite fallen weg, die Gruppe hat noch keine
        Mitglieder. Einen vollständigen Kontakt löscht danach der Aufrufer im Adressbuch."""
        with self.lock:
            data = self.load()
            self.need(cid, data)
            r = data["contacts"].get(cid) or {}
            g = {"id": "pg_" + secrets.token_hex(4), "name": self._group_name(self.name(cid, data)[:GROUP_NAME_LEN]),
                 "greet": r.get("greet") or "", "pic": r.get("pic") or {}, "members": [], "rule": {"op": "and", "items": []},
                 "code": r.get("code") or "", **({"spare": r["spare"]} if r.get("spare") else {})}
            data["groups"].append(g)
            for m in ("to", "codes"):
                data[m] = {k: g["id"] if v == cid else v for k, v in data[m].items()}
            if g["code"]:
                data["codes"][g["code"]] = g["id"]
            data["contacts"].pop(cid, None)  # der Code gehört jetzt der Gruppe, forget darf ihn nicht mehr freigeben
            self.save(data)
            self.forget(cid)
            return g

    # ---------- Übernahme aus «Personen» ----------
    def owners(self, data=None):
        """{Code: Kontakt- oder Gruppen-ID} aller zugeordneten Codes."""
        data = data or self.load()
        out = {k: v for k, v in data["codes"].items() if v}
        out.update({r["code"]: c for c, r in data["contacts"].items() if r.get("code") and self.person(c, data)})
        out.update({g["code"]: g["id"] for g in data["groups"] if g.get("code")})
        return out

    def people(self):
        """Alle Kontakte, vollständig und unvollständig."""
        return self.book.contacts() + list(self.load()["incomplete"].values())

    def assign(self, code, ref, main=False):
        """Code zuordnen ("" = so lassen). main: Über ihn teilt der Kontakt künftig; ein bisheriger bleibt zugeordnet."""
        with self.lock:
            data = self.load()
            data["codes"][code] = ref
            if ref:
                g = next((x for x in data["groups"] if x["id"] == ref), None)
                r = g if g else data["contacts"].setdefault(ref, {})
                if r.get("code") and r["code"] != code:
                    data["codes"][r["code"]] = ref
                if main or not r.get("code"):
                    r["code"] = code
            self.save(data)

    def drop_code(self, code, known=()):
        """Code gelöscht: Zuordnung weg; teilte der Kontakt darüber, übernimmt sein nächster Code aus known."""
        with self.lock:
            data = self.load()
            data["codes"].pop(code, None)
            data["pairs"] = [p for p in data["pairs"] if code not in p.split("|")]
            for ref, r in list(data["contacts"].items()) + [(g["id"], g) for g in data["groups"]]:
                if r.get("code") == code:
                    r["code"] = next((c for c, v in data["codes"].items() if v == ref and c in known), "")
            self.save(data)

    def put_rel(self, a, b, kind, pair=None):
        """Eine Beziehung setzen (a → b) oder lösen (kind leer), die übrigen bleiben; pair gilt danach als entschieden."""
        with self.lock:
            data = self.load()
            if a and b:
                self.need(a, data), self.need(b, data)
                if a == b or (kind and kind not in self.kinds):
                    raise ValueError("Beziehung ungültig")
                for x, y, k in ((a, b, kind), (b, a, self.back.get(kind, kind))):
                    r = data["contacts"].setdefault(x, {})
                    rel = {c: v for c, v in (r.get("rel") or {}).items() if c != y}
                    r["rel"] = {**rel, y: k} if k else rel
                    if not r["rel"]:
                        r.pop("rel")
            if pair and pair not in data["pairs"]:
                data["pairs"].append(pair)
            self.save(data)

    def adopt_group(self, gid, name, members, rule):
        """Personen-Gruppe aus Gesichtern übernehmen: gleiche ID, gleicher Name, gleiche Formel, Kontakte statt Gesichter."""
        with self.lock:
            data = self.load()
            if any(g["id"] == gid for g in data["groups"]):
                return
            g = {"id": gid, "name": name, "greet": "", "pic": {}, "members": [],
                 "rule": {"op": "and", "items": []}, "code": ""}
            self._edit(g, {"members": members, "rule": rule}, data)
            data["groups"].append(g)
            self.save(data)

    # ---------- Zugewiesene Links ----------
    def target(self, ref, data=None):
        """Empfänger eines Links für die Oberfläche {kind: smart|groups, id, name}; {} = anonym oder nicht mehr vorhanden."""
        data = data or self.load()
        g = next((x for x in data["groups"] if x["id"] == ref), None)
        if g:
            return {"kind": "groups", "id": ref, "name": g["name"]}
        name = self.name(ref, data) if ref else ""
        return {"kind": "smart", "id": ref, "name": name} if name else {}

    def need_target(self, ref):
        """Prüfen vor dem Speichern: "" (anonym) oder ID eines Kontakts oder einer Gruppe."""
        if ref and not (isinstance(ref, str) and self.target(ref)):
            raise ValueError("Kontakt oder Gruppe nicht gefunden")
        return ref or ""

    def set_to(self, key, ref):
        """Link zuweisen, "" macht ihn wieder anonym."""
        with self.lock:
            data = self.load()
            if self.need_target(ref):
                data["to"][key] = ref
            elif data["to"].pop(key, None) is None:
                return
            self.save(data)

    def prune_to(self, kind, ids):
        """Zuweisungen zu Links entfernen, die es nicht mehr gibt (vom Aufräum-Job gelöscht)."""
        with self.lock:
            data = self.load()
            keep = {k: v for k, v in data["to"].items() if not k.startswith(kind + ":") or k.split(":", 1)[1] in ids}
            if len(keep) != len(data["to"]):
                data["to"] = keep
                self.save(data)

    def face_groups(self):
        """Gruppen im Format der Personen-Gruppen {id, label, rule} mit Immich-Gesichtern statt Kontakten.
        Mitglieder ohne Gesicht zählen nicht für die Fotoauswahl."""
        data = self.load()
        face = {c: r["face"] for c, r in data["contacts"].items() if r.get("face")}
        return [{"id": g["id"], "label": g["name"],
                 "rule": map_rule(g["rule"], lambda c: {"person": face[c]} if c in face else None)}
                for g in data["groups"] if not g.get("auto")]
