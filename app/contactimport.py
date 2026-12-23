"""Übernahme von «Personen» in Kontakte und Personengruppen (1.0.238): Prüfliste und Übernahme.

plan() liest nur. Jeder Eintrag hat einen Vorschlag; was nicht eindeutig ist, bleibt offen, bis eine Wahl da ist (picks).
apply() rechnet dieselbe Prüfliste nochmals und übernimmt nur die gewählten Einträge, deren Wahl vollständig ist.
Codes, Links, Passwörter und «deaktiviert» gehören dem Code und werden hier nie geändert. Was zugeordnet ist
(Store.owners, codes, pairs), kommt nicht mehr in die Prüfliste: Ein zweiter Lauf legt nichts doppelt an.

src (vom Server): persons, names (Anzeigenamen), pics, codes {Code: {"label", "albums"}}, faces {Immich-ID: Name} oder
None (Immich nicht erreichbar), pgroups (Personen-Gruppen aus Gesichtern), split(Name) → {first, last, group}.

Eintrag: {key, kind: person|group|code|faces|rel, codes, name, to, options, fields, missing, ready, left, …}
  to       gewähltes oder vorgeschlagenes Ziel, "" = bitte wählen:
           new, leave (so lassen), group, c:<Kontakt>, g:<Gruppe>, same (alle Codes = eine Person), keep:<Code>
           (dieser behält gemeinsame E-Mail und Gesicht, die übrigen werden eigene Kontakte ohne), k:<Art>, skip
  fields   abweichende Angaben [{f, values: [{by: "c"|Code, v}], pick}]; ohne pick nicht übernehmbar
"""
import contacts as contactsmod
import contactsmart

BASE = ("first", "last", "email", "phone", "birth")
EXTRA = ("name", "face", "sa", "pic")
DATA_KEYS = ("first", "last", "email", "phone", "birth", "person", "group", "sa", "rel", "members", "greet")


def _try(fn, v):
    try:
        return fn(v), True
    except ValueError:
        return "", False


def _low(s):
    return " ".join(str(s or "").split()).lower()


class Import:
    def __init__(self, store, src, kinds, back):
        self.s, self.src, self.kinds, self.back = store, src, kinds, back
        self.reload()

    def reload(self):
        self.data = self.s.load()
        self.owner = self.s.owners(self.data)
        self.cts = {c["id"]: c for c in self.s.book.contacts()}
        self.cts.update(self.data["incomplete"])
        self.face_of = {r["face"]: c for c, r in self.data["contacts"].items() if r.get("face") and c in self.cts}
        self.gids = {g["id"]: g for g in self.data["groups"]}

    # ---------- Angaben ----------
    def smart(self, cid):
        return self.data["contacts"].get(cid) or {}

    def label(self, code):
        return (self.src["codes"].get(code) or {}).get("label") or self.src["names"].get(code) or code[:3] + "…"

    def rec(self, code):
        """Angaben eines Codes in der Form der Kontakte. Was das Adressbuch nicht annimmt, steht in odd (kommt in die Notiz)."""
        p, label = self.src["persons"].get(code) or {}, self.label(code)
        sp = self.src["split"](label)
        first = str(p.get("first") or "").strip()
        own = bool(first)
        last = str(p.get("last") or "").strip()
        if not first:
            first, last = (sp["first"] or label)[:contactsmod.NAME_LEN], last or sp["last"][:contactsmod.NAME_LEN]
        odd = []
        out = {"first": first, "last": last}
        for k, fn, title in (("email", contactsmod.clean_email, "E-Mail"), ("phone", contactsmod.clean_phone, "Telefon"),
                             ("birth", contactsmod.clean_birth, "Geburtstag")):
            v = str(p.get(k) or "").strip()
            out[k], ok = _try(fn, v) if v else ("", True)
            if not ok:
                odd.append(f"{title}: {v}")
        pic = self.src["pics"].get(code) or {}
        face = p["person"] if "person" in p else pic.get("person", "")
        full = contactsmart.full_name(out)
        return {**out, "face": face or "", "sa": p.get("sa") or "", "pic": pic, "odd": odd, "own": own,
                "name": label[:contactsmart.SHOW_NAME_LEN] if label != full else ""}

    def is_group(self, code):
        return bool((self.src["persons"].get(code) or {}).get("group"))

    def bare(self, code):
        """Alter Code: Übersicht ohne Angaben zur Person und ohne eigenen Namen."""
        p = self.src["persons"].get(code) or {}
        return not any(p.get(k) for k in DATA_KEYS) and not self.src["pics"].get(code) and not self.src["names"].get(code)

    def albums(self, code):
        return (self.src["codes"].get(code) or {}).get("albums", 0)

    def codes_of(self, ref):
        return [c for c, r in self.owner.items() if r == ref and c in self.src["codes"]]

    def ct_view(self, cid):
        return {"id": cid, "name": self.s.name(cid, self.data), "email": self.cts[cid].get("email") or "",
                "codes": [{"code": c, "albums": self.albums(c)} for c in self.codes_of(cid)], "face": bool(self.smart(cid).get("face")),
                "req": (self.cts[cid].get("state") or {}).get("v") == "open"}

    # ---------- Prüfliste ----------
    def plan(self, picks=None, final=False):
        """picks {key: {to, f, off}}: off = nicht angehakt. final: bei der Übernahme zählt nur, was schon übernommen ist."""
        picks = picks if isinstance(picks, dict) else {}
        self.reload()
        items = self._persons(picks) + self._groups(picks)
        # Wer als Personengruppe kommt, ist danach kein einzelner Kontakt
        self.as_group = {c for i in items if i["to"] == "group" and not (picks.get(i["key"]) or {}).get("off")
                         for c in i["codes"]} if not final else set()
        # Wer in diesem Lauf mitkommt, gilt für Beziehungen und Gesichter schon als Kontakt
        self.coming = {c for i in items if i["kind"] in ("person", "code") and i["ready"] and i["to"] not in ("leave", "group")
                       and not (picks.get(i["key"]) or {}).get("off") for c in i["codes"]} if not final else set()
        items += self._faces(picks) + self._rels(picks)
        return {"items": items, "open": sum(not i["left"] for i in items), "faces_ok": self.src["faces"] is not None,
                "contacts": sorted((self.ct_view(c) for c in self.cts), key=lambda c: c["name"].lower())}

    def count(self):
        """Dieselbe Zahl wie plan()["open"], ohne Vorschläge zu rechnen. Alben und Namen der Gesichter spielen dafür keine Rolle."""
        self.reload()
        groups = [c for c in self._open_groups() if not self._left(c)]
        faces = [g for g in self.src["pgroups"] if g["id"] not in self.gids]
        return sum(not self._left(c[0]) for c in self._clusters()) + len(groups) + len(faces) + len(self._open_pairs())

    def _item(self, kind, key, codes, name, picks, **more):
        p = picks.get(key)
        p = p if isinstance(p, dict) else {}
        left = bool(codes) and all(self.data["codes"].get(c) == "" and c in self.data["codes"] for c in codes)
        return {"key": key, "kind": kind, "codes": codes, "name": name, "to": "", "options": [], "fields": [], "missing": "",
                "ready": False, "left": left, **more}, (p.get("to") if isinstance(p.get("to"), str) else None), \
            (p.get("f") if isinstance(p.get("f"), dict) else {})

    def _clusters(self):
        """Offene Personen, zusammengefasst wenn sie dieselbe E-Mail oder dasselbe Gesicht haben."""
        self.recs = {c: self.rec(c) for c in self.src["codes"] if c not in self.owner and not self.is_group(c)}
        groups, by = {}, {}  # {Nummer: (Codes, Merkmale)}, {Merkmal: Nummer}
        for n, (code, r) in enumerate(self.recs.items()):
            marks = {(k, r[k]) for k in ("email", "face") if r[k]} if not self._left(code) else set()
            codes = [code]
            for old in sorted({by[m] for m in marks if m in by}):
                g = groups.pop(old)
                codes, marks = g[0] + codes, marks | g[1]
            groups[n] = (codes, marks)
            by.update(dict.fromkeys(marks, n))
        return [sorted(g[0], key=lambda c: (-self.albums(c), self.label(c).lower())) for g in groups.values()]

    def _left(self, code):
        return self.data["codes"].get(code) == ""

    def _persons(self, picks):
        out = []
        member = {c for p in self.src["persons"].values() if p.get("group") for c in p.get("members") or []}
        for codes in self._clusters():
            main = codes[0]
            recs = [self.recs[c] for c in codes]
            bare = len(codes) == 1 and self.bare(main)
            it, to, f = self._item("code" if bare else "person", "p:" + main, codes, self.label(main), picks)
            hits = []  # (Kontakt, Grund)
            for r in recs:
                for why, cid in (("email", next((c for c, x in self.cts.items() if r["email"] and x.get("email") == r["email"]), "")),
                                 ("face", self.face_of.get(r["face"], ""))):
                    if cid and cid not in [h[0] for h in hits]:
                        hits.append((cid, why))
            sure = len(hits) == 1
            if not hits and not bare:  # gleicher Name ist nur ein Hinweis, kein Beweis
                names = {_low(contactsmart.full_name(r)) for r in recs} | {_low(self.label(c)) for c in codes}
                hits = [(c, "name") for c, x in self.cts.items() if _low(contactsmart.full_name(x)) in names]
                sure = False
            it["hits"] = [{"id": c, "why": w} for c, w in hits]
            guess_group = len(codes) == 1 and not bare and not self.src["persons"].get(main, {}).get("first") and \
                self.src["split"](self.label(main))["group"]
            it["guess"] = bool(guess_group)
            # Was eine Gruppe nicht haben kann, sagt die Liste vorher
            it["group_drops"] = [k for k, on in (("mail", any(r[x] for r in recs for x in ("email", "phone", "birth"))),
                                                 ("face", any(r["face"] for r in recs)), ("member", member & set(codes))) if on]
            it["options"] = ["leave"] if bare else []
            it["options"] += [f"c:{c}" for c, _ in hits]
            if len(codes) > 1:
                it["options"] += (["same"] if len(hits) != 1 else []) + [f"keep:{c}" for c in codes]
            else:
                it["options"].append("new")
            it["options"].append("group")
            if not bare:
                it["options"].append("leave")
            if it["left"] or bare:
                auto = "leave"
            elif len(codes) > 1 or guess_group:
                auto = ""
            else:
                auto = f"c:{hits[0][0]}" if sure else "" if hits else "new"
            ok = to in it["options"] or (to or "").startswith("c:") and to[2:] in self.cts
            it["to"] = to if ok else auto
            it["auto"] = auto
            it["mail"] = next((r["email"] for r in recs if r["email"]), "")
            it["rows"] = [{"code": c, "name": self.label(c), "albums": self.albums(c), "email": r["email"], "odd": r["odd"]}
                          for c, r in zip(codes, recs)]
            it["pic"], it["face"] = next((r["pic"] for r in recs if r["pic"]), {}), next((r["face"] for r in recs if r["face"]), "")
            self._target(it, f)
            out.append(it)
        return out

    def _target(self, it, f):
        """Ziel des Eintrags: Kontakt, Angaben nach der Übernahme, abweichende Felder."""
        to, codes = it["to"], it["codes"]
        if not to:
            it["missing"] = "to"
            return
        if to in ("leave", "group"):
            it["ready"] = True
            return
        if to.startswith("keep:"):
            it["ready"] = True
            keep = to[5:]
            it["parts"] = [self._merge(self._keep_target(c, it) if c == keep else "", [c], {}, bare=c != keep) for c in codes]
            it["fields"] = [dict(x, code=keep) for p in it["parts"] for x in p["fields"]]
            for x in it["fields"]:
                x["pick"] = f.get(x["f"]) if f.get(x["f"]) in [v["by"] for v in x["values"]] else ""
        else:
            cid = to[2:] if to.startswith("c:") else ""
            # «Neuer Kontakt», obwohl E-Mail oder Gesicht schon einem anderen gehört: dann ohne diese Angabe
            part = self._merge(cid, codes, f)
            it["parts"], it["fields"] = [part], part["fields"]
        it["incomplete"] = [p["codes"][0] for p in it["parts"] if not (p["cid"] in self.s.book.data["contacts"]) and
                            not (p["base"]["last"] and p["base"]["email"])]
        fresh = [p["codes"][0] for p in it["parts"] if not p["cid"]]
        it["new"], it["send"] = len(fresh), sum(c not in it["incomplete"] for c in fresh)  # send: neu und vollständig, geht an die Marken
        it["dropped"] = sorted({d for p in it["parts"] for d in p["dropped"]})
        if any(not x["pick"] for x in it["fields"]):
            it["missing"] = "fields"
        it["ready"] = not it["missing"]

    def _keep_target(self, code, it):
        """Wer E-Mail und Gesicht behält, wird mit dem Kontakt verknüpft, der sie schon hat."""
        r = self.recs[code]
        return next((c for c, x in self.cts.items() if r["email"] and x.get("email") == r["email"]), "") or \
            self.face_of.get(r["face"], "")

    def _merge(self, cid, codes, f, bare=False):
        """Angaben zusammenlegen: Leeres füllt der andere, Gleiches bleibt, Abweichendes braucht eine Wahl.
        bare: gemeinsame E-Mail und gemeinsames Gesicht bleiben weg."""
        ct, sm = dict(self.cts.get(cid) or {}), self.smart(cid) if cid else {}
        cur = {**{k: ct.get(k) or "" for k in BASE}, **{k: sm.get(k) or "" for k in EXTRA}}
        vals, fields, dropped, odd = {}, [], [], []
        recs = [(c, dict(self.recs[c])) for c in codes]
        for c, r in recs:
            odd += r["odd"]
            if self.bare(c):  # alter Code ohne Angaben: nur zuordnen, nichts mischen
                r.update({k: "" for k in BASE + EXTRA})
                if not cid:
                    r["first"] = self.recs[c]["first"]
            elif cid and not r["own"]:  # Vor-/Nachname nur aus dem Anzeigenamen geraten: Der Kontakt weiss es besser
                r["first"] = r["last"] = ""
            other = next((x for x, y in self.cts.items() if x != cid and r["email"] and y.get("email") == r["email"]), "")
            shared = bare and any(r["email"] == o["email"] for k, o in self.recs.items() if k != c and not self._left(k))
            if r["email"] and (other or shared):
                r["email"] = ""
                dropped.append("email")
            shared = bare and any(r["face"] == o["face"] for k, o in self.recs.items() if k != c and not self._left(k))
            if r["face"] and (self.face_of.get(r["face"], cid) != cid or shared):
                r["face"] = r["sa"] = ""
                dropped.append("face")
        for k in BASE + EXTRA:
            seen = [("c", cur[k])] if cur[k] else []
            for c, r in recs:
                if not r[k]:
                    continue
                same = next((i for i, (_, v) in enumerate(seen) if self._same(k, v, r[k])), None)
                if same is None:
                    seen.append((c, r[k]))
                elif k == "birth" and seen[same][1].startswith("--"):
                    seen[same] = (seen[same][0], r[k])  # mit Jahr ist genauer
            if k == "pic" and len(seen) > 1:
                seen = seen[:1]  # Bild des Kontakts bleibt; das andere bleibt am Code
            if len(seen) > 1:
                pick = f.get(k) if f.get(k) in [b for b, _ in seen] else ""
                fields.append({"f": k, "values": [{"by": b, "v": v} for b, v in seen], "pick": pick})
                vals[k] = next((v for b, v in seen if b == pick), "")
            else:
                vals[k] = seen[0][1] if seen else ""
        if any(x["f"] == "face" for x in fields):  # das Smart-Album folgt dem gewählten Gesicht
            by = next(x["pick"] for x in fields if x["f"] == "face")
            fields = [x for x in fields if x["f"] != "sa"]
            vals["sa"] = cur["sa"] if by == "c" else next((r["sa"] for c, r in recs if c == by), "")
        if vals["sa"] and not any(r["sa"] == vals["sa"] and r["face"] == vals["face"] for _, r in recs) and \
                not (cur["sa"] == vals["sa"] and cur["face"] == vals["face"]):
            vals["sa"] = ""  # gehört zu einem anderen Gesicht
        if not vals["name"] and not self.bare(codes[0]) and not any(x["f"] in ("first", "last", "name") for x in fields):
            vals["name"] = self.label(codes[0])[:contactsmart.SHOW_NAME_LEN]  # der Anzeigename bleibt, wie er war
        if vals["name"] and vals["name"] == contactsmart.full_name(vals):
            vals["name"] = ""
        return {"cid": cid, "codes": codes, "base": {k: vals[k] for k in BASE}, "extra": {k: vals[k] for k in EXTRA},
                "fields": fields, "dropped": dropped, "odd": odd}

    @staticmethod
    def _same(k, a, b):
        if k == "birth" and "--" in (a[:2], b[:2]):
            return a[-5:] == b[-5:]
        return _low(a) == _low(b) if isinstance(a, str) else a == b

    def _open_groups(self):
        return [c for c in self.src["codes"] if c not in self.owner and self.is_group(c)]

    def _groups(self, picks):
        out = []
        for code in self._open_groups():
            it, to, _ = self._item("group", "g:" + code, [code], self.label(code), picks)
            p, same = self.src["persons"][code], [g["id"] for g in self.gids.values() if _low(g["name"]) == _low(self.label(code))]
            it["options"] = [f"g:{g}" for g in same] + ["new", "leave"]
            it["auto"] = "leave" if it["left"] else "" if same else "new"
            it["to"] = to if to in it["options"] else it["auto"]
            it["group_names"] = {g: self.gids[g]["name"] for g in same}
            it["group_albums"] = {g: [self.albums(c) for c in self.codes_of(g)] for g in same}
            it["members"], it["pic"], it["albums"] = len(p.get("members") or []), self.src["pics"].get(code) or {}, self.albums(code)
            it["ready"], it["missing"] = bool(it["to"]), "" if it["to"] else "to"
            out.append(it)
        return out

    def _faces(self, picks):
        out = []
        names, taken = self.src["faces"] or {}, {}
        for c, r in self.recs.items():
            if r["face"] and not self._left(c) and c not in self.as_group:
                taken.setdefault(r["face"], c)

        def walk(n):
            return [n["person"]] if "person" in n else [x for y in n.get("items") or [] for x in walk(y)]
        for g in self.src["pgroups"]:
            if g["id"] in self.gids:
                continue
            it, _, f = self._item("faces", "f:" + g["id"], [], g["label"], picks, gid=g["id"], faces=[], to="new")
            for face in dict.fromkeys(walk(g["rule"])):
                x = {"face": face, "name": names.get(face) or "", "to": self.face_of.get(face, ""), "options": [], "wait": ""}
                if not x["to"] and face in taken:  # kommt mit seiner Person, sonst gäbe es sie doppelt
                    x["wait"] = "" if taken[face] in self.coming else self.label(taken[face])
                    x["name"] = x["name"] or self.label(taken[face])
                    x["with"] = taken[face]
                elif not x["to"]:
                    like = [c for c in self.cts if x["name"] and not self.smart(c).get("face") and
                            _low(x["name"]) in (_low(contactsmart.full_name(self.cts[c])), _low(self.smart(c).get("name")))]
                    x["options"] = [f"c:{c}" for c in like] + (["new"] if x["name"] else [])
                    v = f.get(face)
                    free = isinstance(v, str) and v.startswith("c:") and v[2:] in self.cts and not self.smart(v[2:]).get("face")
                    x["pick"] = v if v in x["options"] or free else ("" if like or not x["name"] else "new")
                it["faces"].append(x)
            picked = [x["pick"] for x in it["faces"] if x.get("pick", "").startswith("c:")]
            if any(x["wait"] for x in it["faces"]):
                it["missing"] = "wait"
            elif any(x.get("pick") == "" for x in it["faces"]) or len(picked) != len(set(picked)):
                it["missing"] = "faces"
            it["ready"] = not it["missing"]
            out.append(it)
        return out

    def _open_pairs(self):
        """Noch nicht entschiedene Beziehungen: {(a, b): [Arten aus Sicht von a]}."""
        done, seen = set(self.data["pairs"]), {}
        for a, p in self.src["persons"].items():
            for b, k in (p.get("rel") or {}).items():
                if a in self.src["codes"] and k in self.kinds:
                    x, y = sorted((a, b))
                    seen.setdefault((x, y), []).append(k if a == x else self.back.get(k, k))
        return {(a, b): list(dict.fromkeys(ks)) for (a, b), ks in seen.items()
                if f"{a}|{b}" not in done and a in self.src["codes"] and b in self.src["codes"] and a != b}

    def _rels(self, picks):
        out = []
        for (a, b), kinds in self._open_pairs().items():
            pair = f"{a}|{b}"
            it, to, _ = self._item("rel", "r:" + pair, [], "", picks, pair=[a, b], names=[self.label(a), self.label(b)], kinds=kinds)
            sides = [self.owner.get(c) for c in (a, b)]
            bad = [c for c in (a, b) if self.is_group(c) or self.owner.get(c) in self.gids or c in self.as_group or
                   (self._left(c) and c not in self.coming)]
            it["wait"] = [self.label(c) for c, o in zip((a, b), sides) if not o and c not in self.coming and c not in bad]
            if bad:  # Gruppe oder nicht übernommen: weglassen oder dafür einen Kontakt wählen
                it["bad"], it["options"] = [self.label(c) for c in bad], ["skip"]
                good = len(bad) == 1 and len(kinds) == 1
                other = self.owner.get(b if bad[0] == a else a)
                ok = to == "skip" or good and (to or "").startswith("c:") and to[2:] in self.cts and to[2:] != other
                it["to"], it["swap"] = to if ok else "", bad[0] if good else ""
            elif all(sides):
                if sides[0] == sides[1]:
                    it["to"], it["options"] = "skip", ["skip"]
                else:
                    now = (self.smart(sides[0]).get("rel") or {}).get(sides[1])
                    kinds = list(dict.fromkeys(([now] if now else []) + kinds))
            if not bad and not it["options"]:
                it["options"] = [f"k:{k}" for k in kinds]
                it["to"] = to if to in it["options"] else it["options"][0] if len(kinds) == 1 else ""
            it["kinds"] = kinds
            it["missing"] = "wait" if it["wait"] and it["to"] != "skip" else "" if it["to"] else "to"
            it["ready"] = not it["missing"]
            out.append(it)
        return out

    # ---------- Übernahme ----------
    def apply(self, picks, who=""):
        """Gewählte Einträge übernehmen: zuerst Personen, dann Gruppen, Gesichter und Beziehungen (die brauchen die Kontakte).
        Antwort: {done: {Art: Anzahl}, failed: [{key, name, msg}], refs: berührte Kontakte und Gruppen, book: Adressbuch geändert}."""
        out = {"done": {}, "failed": [], "refs": [], "book": False}
        picks = picks if isinstance(picks, dict) else {}
        with self.s.lock:
            for kinds, fn in ((("person", "code"), self._do_person), (("group",), self._do_group), (("faces",), self._do_faces),
                              (("rel",), self._do_rel)):
                for key in [i["key"] for i in self.plan(picks, True)["items"] if i["key"] in picks and i["kind"] in kinds]:
                    # nach jedem Eintrag neu rechnen: Zwei können zum selben Kontakt gehören
                    it = next((i for i in self.plan(picks, True)["items"] if i["key"] == key), None)
                    if not it:
                        continue
                    name = it["name"] or " – ".join(it.get("names") or [])
                    if not it["ready"]:
                        out["failed"].append({"key": key, "name": name, "msg": "Wartet auf einen anderen Eintrag"
                                              if it["missing"] == "wait" else "Noch nicht entschieden"})
                        continue
                    try:
                        fn(it, out, who)
                        kind = "left" if it["to"] in ("leave", "skip") else "group" if it["to"] == "group" else it["kind"]
                        out["done"][kind] = out["done"].get(kind, 0) + 1
                    except (ValueError, contactsmart.Missing) as e:
                        out["failed"].append({"key": key, "name": name, "msg": self._why(e)})
            self.reload()
            out["refs"] = [r for r in dict.fromkeys(out["refs"]) if r in self.cts or r in self.gids]
        return out

    @staticmethod
    def _why(e):
        if isinstance(e, contactsmod.ContactError):
            return {"emailTaken": "Diese E-Mail gehört schon zu einem anderen Kontakt"}.get(e.code, f"Angabe ungültig: {e.field}")
        return str(e)

    def _do_person(self, it, out, who):
        if it["to"] == "leave":
            for c in it["codes"]:
                self.s.assign(c, "")
            return
        if it["to"] == "group":
            self._do_group(dict(it, to="new"), out, who)
            return
        for p in it["parts"]:
            cid, base = p["cid"], p["base"]
            note = " · ".join(p["odd"])
            if not cid:
                rec, full = self.s.add_incomplete({**base, "note": note[:contactsmod.NOTE_LEN]}, who)
                cid, out["book"] = rec["id"], out["book"] or full
            else:
                old = self.cts[cid]
                text = " · ".join(x for x in (old.get("note") or "", note) if x)
                new = {**{k: old.get(k) for k in contactsmod.FIELDS}, **base,
                       "note": text if len(text) <= contactsmod.NOTE_LEN else old.get("note") or ""}
                if any((new[k] or "") != (old.get(k) or "") for k in BASE + ("note",)):
                    if cid in self.data["incomplete"]:
                        rec, full = self.s.edit_incomplete(cid, new, who)
                        cid, out["book"] = rec["id"], out["book"] or full
                    else:
                        self.s.book.edit_contact(cid, new)
                        out["book"] = True
            x = p["extra"]
            self.s.set_face(cid, x["face"])
            self.s.update(cid, sa=x["sa"], pic=x["pic"], name=x["name"])
            for c in p["codes"]:  # der erste mit den meisten Alben; ein bisheriger Code des Kontakts bleibt der erste
                self.s.assign(c, cid, main=self.s.get(cid).get("code") not in self.src["codes"])
            out["refs"].append(cid)
            for g in self._joined(p["codes"], cid):
                out["refs"].append(g)

    def _joined(self, codes, cid):
        """Schon übernommene Gruppen, in denen die Person Mitglied ist: Jetzt kommt der Kontakt dazu."""
        out = []
        for code, ref in self.owner.items():
            g = self.gids.get(ref)
            if g and set((self.src["persons"].get(code) or {}).get("members") or []) & set(codes):
                self.s.edit_group(ref, {"members": self.s.group(ref)["members"] + [cid]})
                out.append(ref)
        return out

    def _do_group(self, it, out, who):
        codes = it["codes"]
        code = codes[0]
        if it["to"] == "leave":
            self.s.assign(code, "")
            return
        recs = [self.src["persons"].get(c) or {} for c in codes]
        mem = list(dict.fromkeys(r for r in (self.owner.get(c) for p in recs for c in p.get("members") or []) if r and r not in self.gids))
        pic = next((self.src["pics"][c] for c in codes if self.src["pics"].get(c)), {})
        greet = next((p["greet"] for p in recs if p.get("greet")), "")
        if it["to"] == "new":
            gid = self.s.add_group({"name": self.label(code), "members": mem, "greet": greet})["id"]
        else:
            gid = it["to"][2:]
            g = self.s.group(gid)
            self.s.edit_group(gid, {"members": g["members"] + mem, "greet": g.get("greet") or greet})
            pic = g.get("pic") or pic
        self.s.set_group(gid, pic=pic)
        for c in codes:
            self.s.assign(c, gid, main=self.s.group(gid).get("code") not in self.src["codes"])
        out["refs"].append(gid)

    def _do_faces(self, it, out, who):
        g = next(x for x in self.src["pgroups"] if x["id"] == it["gid"])
        ref = {}
        for x in it["faces"]:
            cid = x["to"] or (x.get("pick") or "")[2:] if x.get("pick") != "new" else ""
            if not cid:
                sp = self.src["split"](x["name"])
                first = (sp["first"] or x["name"])[:contactsmod.NAME_LEN]
                cid = self.s.add_incomplete({"first": first, "last": sp["last"][:contactsmod.NAME_LEN]}, who)[0]["id"]
            if not x["to"]:
                self.s.set_face(cid, x["face"])
                if not self.s.get(cid).get("pic"):
                    self.s.update(cid, pic={"person": x["face"]})
                out["refs"].append(cid)
            ref[x["face"]] = cid

        def turn(n):
            return {"contact": ref[n["person"]]} if "person" in n else {"op": n["op"], "items": [turn(y) for y in n["items"]]}
        self.s.adopt_group(g["id"], g["label"], list(ref.values()), turn(g["rule"]))
        out["refs"].append(g["id"])

    def _do_rel(self, it, out, who):
        a, b = it["pair"]
        pair, ra, rb, kind = f"{a}|{b}", self.owner.get(a), self.owner.get(b), ""
        if it["to"] == "skip":
            self.s.put_rel("", "", "", pair)
            return
        if it["to"].startswith("c:"):
            ra, rb = (it["to"][2:], rb) if it["swap"] == a else (ra, it["to"][2:])
            kind = it["kinds"][0]
        else:
            kind = it["to"][2:]
        self.s.put_rel(ra, rb, kind, pair)
        out["refs"] += [ra, rb]
