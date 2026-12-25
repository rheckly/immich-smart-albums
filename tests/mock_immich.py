"""Attrappe von Immich 3.3.5 – verhält sich wie der echte Server-Code (v3-Suche, owner in albumUsers)."""
import base64, hashlib, json, os, re, sys, time, urllib.parse, uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ME, BOB = "u-me", "u-bob"
P = {"anna": "p-anna", "ben": "p-ben", "cara": "p-cara"}
# asset -> (personen, visibility, trashed)
UPLOAD_CHECK = {"forbidden": False}
ASSETS = {f"a{i}": (set(), "timeline", False) for i in range(1, 2501)}
for i in range(1, 1201): ASSETS[f"a{i}"][0].add(P["anna"])
for i in range(1001, 1801): ASSETS[f"a{i}"][0].add(P["ben"])
for i in range(1101, 1151): ASSETS[f"a{i}"][0].add(P["cara"])
ASSETS["a5"] = ({P["anna"]}, "archive", False)
ASSETS["a6"] = ({P["anna"]}, "hidden", False)
ASSETS["a7"] = ({P["anna"]}, "timeline", True)
ASSETS["a8"] = ({P["anna"]}, "locked", False)
ALBUMS, LINKS, TAGS, MEDIA_LOG = {}, {}, {}, []  # TAGS: id -> {"name", "value", "assets"}
UPLOADS, DESCRIPTIONS = {}, {}  # UPLOADS: ID -> Felder und Bytes eines Uploads über einen Link
NAMES = {v: k.title() for k, v in P.items()} | {"p-x": ""}
# Gesicht -> [asset, person]; die Personen pro Asset werden daraus abgeleitet
FACES = {f"f-{aid}-{pid}": [aid, pid] for aid, (ppl, _, _) in ASSETS.items() for pid in ppl}
BIRTH, COVER = {}, {}  # Geburtsdatum und Titelbild pro Person (1.0.109)
ALBUM_PUTS = []  # Grösse jedes PUT /albums/{id}/assets (Stapel, 1.0.127)


def faces_changed(*aids):
    for aid in aids:
        ASSETS[aid][0].clear(); ASSETS[aid][0].update(p for a, p in FACES.values() if a == aid and p)
DEPRECATED = {"personIds", "albumIds", "page", "withDeleted", "visibility"}
USERS = {ME: {"id": ME, "name": "Roger", "email": "r@x"}, BOB: {"id": BOB, "name": "Bob", "email": "b@x"}}


FOLDERS = ["2024-06 Ferien Tessin", "2023-01 Skiferien", "Familie"]
# Ort wie Immich ihn per Reverse-Geocoding speichert (city/state/country); jedes 4. Foto ohne GPS hat keinen Ort
PLACES = [("Zürich", "Zürich", "Switzerland"), ("Lugano", "Ticino", "Switzerland"), ("Paris", "Île-de-France", "France"), (None, None, None)]
ASSET_SET = {}  # von Tests gesetzt: aid -> {"localDateTime", "city", "state", "country", "originalPath"}
FILTER_KEYS = {"personIds", "albumIds", "tagIds", "trashedAt", "visibility", "originalFileName", "description", "type", "or",
               "originalPath", "city", "state", "country", "takenAt", "libraryId",
               "make", "model", "lensModel", "rating", "isFavorite", "isMotion"}  # andere Felder: 400 wie Immich bei Validierungsfehlern
# Kamera (1.0.157): Hersteller, Modell, Objektiv aus dem Exif; jedes 4. Paar Fotos ohne Kameradaten (z.B. Scan)
CAMERAS = [("Sony", "ILCE-7M3", "FE 24-70mm F2.8 GM"), ("Apple", "iPhone 13", "iPhone 13 back camera 5.1mm f/1.6"),
           ("Sony", "ILCE-6400", "E 18-135mm F3.5-5.6 OSS"), (None, None, None)]


def asset_meta(aid):
    """Kamera, Sterne (0 = keine Bewertung = null), Favorit und Live Photo eines Fotos; ASSET_SET überschreibt."""
    i = int(aid[1:]) if aid[1:].isdigit() else None  # Uploads und Event-Fotos: keine Kamera, keine Bewertung
    m = dict(zip(("make", "model", "lensModel"), CAMERAS[(i // 2) % 4 if i else 3]))
    m.update(rating=(i % 6) or None if i else None, isFavorite=bool(i) and i % 9 == 0, isMotion=bool(i) and i % 10 == 3)
    m.update({k: v for k, v in ASSET_SET.get(aid, {}).items() if k in m})
    return m


def num_ok(v, f):
    """NumberFilterNullable: eq/ne/lt/lte/gt/gte; null erfüllt keinen Vergleich."""
    if "eq" in f and v != f["eq"]: return False
    if "ne" in f and v == f["ne"]: return False
    ops = (("gte", float.__ge__), ("gt", float.__gt__), ("lte", float.__le__), ("lt", float.__lt__))
    return all(op not in f or (v is not None and fn(float(v), float(f[op]))) for op, fn in ops)


def asset_place(aid):
    i = int(aid[1:]) if aid[1:].isdigit() else 3
    c = dict(zip(("city", "state", "country"), PLACES[i % 4]))
    c.update({k: v for k, v in ASSET_SET.get(aid, {}).items() if k in c})
    return c


def taken_utc(aid):
    """takenAt in UTC: Lokalzeit der Attrappe ist Schweizer Zeit, vereinfacht immer UTC+1."""
    loc = datetime.strptime(asset_json(aid, False)["localDateTime"][:19], "%Y-%m-%dT%H:%M:%S")
    return (loc - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def cmp_ok(v, f):
    """eq/in/ne/notIn wie im SearchFilter von Immich 3.3.5"""
    if "eq" in f and v != f["eq"]: return False
    if "in" in f and v not in f["in"]: return False
    if "ne" in f and v == f["ne"]: return False
    if "notIn" in f and v in f["notIn"]: return False
    return True


def time_ok(t, f):
    return all(op not in f or fn(t, f[op]) for op, fn in (("gte", str.__ge__), ("gt", str.__gt__), ("lte", str.__le__), ("lt", str.__lt__)))


FOLDER_CALLS = [0, 0]  # Aufrufe /view/folder/unique-paths und /view/folder (1.0.146)
LIBRARY_FILTER = [True, 0]  # Filter libraryId an (aus: Immich ignoriert ihn), Anzahl Suchen damit


def asset_library(aid):
    """Library eines Fotos aus dem Pfad wie Immich (None = hochgeladen)."""
    path = asset_json(aid, False)["originalPath"]
    for lid, root in (("lib-main", "/mnt/library/"), (EVENT_LIBRARY, EVENT_MOUNT.rstrip("/") + "/"), ("lib-petra", "/mnt/petra/")):
        if path.startswith(root):
            return lid
    return None


def asset_json(aid, exif):
    """Pfad, Datum, Masse und Typ wie in Immich 3.3.5; jedes 10. Foto ausserhalb der Bibliothek (Upload vom Handy)."""
    i = int(aid[1:]) if aid[1:].isdigit() else 0
    path = f"/upload/library/{aid}.jpg" if i % 10 == 9 else f"/mnt/library/{FOLDERS[i % 3]}/Tag {i % 4}/IMG_{i}.jpg"
    a = {"id": aid, "type": "VIDEO" if i % 10 == 7 else "IMAGE", "originalPath": path, "width": 4000, "height": 3000,
         "isFavorite": asset_meta(aid)["isFavorite"], "livePhotoVideoId": f"lv-{aid}" if asset_meta(aid)["isMotion"] else None,
         "localDateTime": f"20{20 + i % 5}-{1 + i % 12:02d}-{1 + i % 28:02d}T10:{i % 60:02d}:00.000Z"}
    if "localDateTime" in ASSET_SET.get(aid, {}):
        a["localDateTime"] = ASSET_SET[aid]["localDateTime"]
    if "originalPath" in ASSET_SET.get(aid, {}):  # Quellen (1.0.143): Foto in eine andere Library legen
        a["originalPath"] = ASSET_SET[aid]["originalPath"]
    if ASSET_SET.get(aid, {}).get("isOffline"):  # Datei fehlt auf der Platte (1.0.148)
        a["isOffline"] = True
    for k in ("thumbhash", "checksum", "libraryId"):  # Dubletten (1.0.184): per /debug/asset setzbar
        if k in ASSET_SET.get(aid, {}):
            a[k] = ASSET_SET[aid][k]
    if aid in UPLOADS:
        u = UPLOADS[aid]
        a.update(type="VIDEO" if u["filename"].lower().endswith((".mov", ".mp4")) else "IMAGE", localDateTime=u["fileCreatedAt"],
                 originalPath=f"/upload/library/{aid}/{u['filename']}")
    if exif:  # ungerade: hochkant gedreht (Orientierung 6)
        a["exifInfo"] = {"exifImageWidth": 4000, "exifImageHeight": 3000, "orientation": "6" if i % 2 else "1",
                         "latitude": 46.0123, "longitude": 8.9 + i / 1000,
                         **{k: v for k, v in asset_meta(aid).items() if k in ("make", "model", "lensModel", "rating")}}
        if "fileSizeInByte" in ASSET_SET.get(aid, {}):  # wie in Immich in exifInfo
            a["exifInfo"]["fileSizeInByte"] = ASSET_SET[aid]["fileSizeInByte"]
    return a


# Event-Bibliothek wie External Library: Scan liest den Ordner (argv[2]), Pfade aus Sicht von Immich unter /mnt/events
EVENT_ROOT = sys.argv[2] if len(sys.argv) > 2 else ""
EVENT_LIBRARY, EVENT_MOUNT = "lib-events", "/mnt/events"
EVENT_EXT = (".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".avif", ".dng", ".tif", ".tiff", ".mov", ".mp4", ".m4v", ".webm", ".3gp")
EV = {}  # relativer Pfad -> Asset
EV_STAT = {"scans": 0, "failScan": False, "deleted": [], "searchKeys": set()}


def read_sidecar(a, full):
    """Wie SidecarCheck + Metadaten: Tags und Beschreibung aus dem .xmp, ohne .xmp bleiben sie leer."""
    a["sidecarReads"] += 1
    try:
        with open(full + ".xmp", encoding="utf-8") as f:
            x = f.read()
    except OSError:
        return
    tags = re.search(r"<digiKam:TagsList>(.*?)</digiKam:TagsList>", x, re.S)
    desc = re.search(r"<dc:description>.*?<rdf:li[^>]*>(.*?)</rdf:li>", x, re.S)
    a["tags"] = re.findall(r"<rdf:li>(.*?)</rdf:li>", tags[1]) if tags else []
    a["description"] = desc[1] if desc else ""


def event_scan():
    """Neue Dateien aufnehmen, geänderte mtime neu einlesen, fehlende in den Papierkorb, zurückgekehrte wieder online. Versteckte Pfade nie."""
    EV_STAT["scans"] += 1
    seen = set()
    for folder, dirs, files in os.walk(EVENT_ROOT):
        dirs[:] = [d for d in dirs if d[0] not in ".@#"]
        for name in files:
            if name[0] in ".@#" or not name.lower().endswith(EVENT_EXT):
                continue
            full = os.path.join(folder, name)
            rel = os.path.relpath(full, EVENT_ROOT).replace(os.sep, "/")
            seen.add(rel)
            st = os.stat(full)
            a = EV.get(rel)
            if not a:
                a = EV[rel] = {"id": str(uuid.uuid4()), "rel": rel, "mtime": int(st.st_mtime), "tags": [], "description": "", "sidecarReads": 0,
                               "trashed": False, "thumbAt": time.time() + 0.3, "scanMtime": st.st_mtime}
                read_sidecar(a, full)
            elif a["trashed"]:
                a["trashed"] = False
            elif a["mtime"] != int(st.st_mtime):
                a["mtime"] = int(st.st_mtime)
                read_sidecar(a, full)
    for rel, a in EV.items():
        if rel not in seen:
            a["trashed"] = True


def event_asset(a, exif):
    ext = os.path.splitext(a["rel"])[1].lower()
    out = {"id": a["id"], "type": "VIDEO" if ext in (".mov", ".mp4", ".m4v", ".webm", ".3gp") else "IMAGE", "originalPath": f"{EVENT_MOUNT}/{a['rel']}",
           "width": 4000, "height": 3000, "visibility": "timeline", "thumbhash": "aGFzaA==" if time.time() >= a["thumbAt"] else None,
           "localDateTime": datetime.fromtimestamp(a["mtime"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")}
    if exif:
        out["exifInfo"] = {"exifImageWidth": 4000, "exifImageHeight": 3000, "orientation": "1", "latitude": 46.0 if "mitort" in a["rel"] else None}
    return out


TAG_DENY = [False]  # True: Key ohne tag.read
TAG_NO_RENAME = [False]  # True: Immich kennt name bei PUT /tags/{id} nicht
TAG_PERMS = [["all"]]
LIST_CALLS = {"albums": 0, "links": 0}  # Aufrufe GET /albums (beide Varianten) und /shared-links (1.0.161)
TAG_CALLS = []  # (Methode, Tag, Anzahl IDs) pro PUT/DELETE /tags/{id}/assets


def tag_json(k):
    x = TAGS[k]
    return {"id": k, "name": x["name"], "value": x["value"], "color": x.get("color"), "parentId": x.get("parent"),
            "updatedAt": "2026-11-26T10:00:00.000Z"}


def asset_tags(aid):
    """Tags eines Fotos samt Eltern (Immich zählt ein Foto mit Unter-Tag beim Eltern-Tag mit)."""
    own = [x["value"] for x in TAGS.values() if aid in x["assets"]]
    return {k for k, x in TAGS.items() if any(v == x["value"] or v.startswith(x["value"] + "/") for v in own)}


def ids_ok(have, f):
    if "any" in f and not (have & set(f["any"])): return False
    if "all" in f and not set(f["all"]) <= have: return False
    if "none" in f and have & set(f["none"]): return False
    return True


def like(value, pattern):
    """SQL LIKE wie in Postgres: % beliebig, _ ein Zeichen, Gross-/Kleinschreibung zählt."""
    rx = "".join(".*" if c == "%" else "." if c == "_" else re.escape(c) for c in pattern)
    return re.fullmatch(rx, value or "", re.S) is not None


def text_ok(aid, f):
    """Filter auf Dateiname, Beschreibung und Typ (auch in or-Zweigen)."""
    vals = {"originalFileName": f"IMG_{aid}.jpg", "description": DESCRIPTIONS.get(aid) or ""}
    for k, v in vals.items():
        if k in f and "like" in f[k] and not like(v, f[k]["like"]): return False
    if "type" in f and asset_json(aid, False)["type"] != f["type"]["eq"]: return False
    return True


def album_json(a):
    return {"id": a["id"], "albumName": a["name"], "description": a["desc"], "assetCount": len(a["assets"]), "isActivityEnabled": a.get("activity", True),
            "createdAt": a.get("created", "2026-01-05T10:00:00.000Z"), "updatedAt": a.get("updated", "2026-11-18T07:30:00.000Z"),
            "albumThumbnailAssetId": a.get("cover") if a.get("cover") in a["assets"] else (min(a["assets"]) if a["assets"] else None),
            "albumUsers": [{"user": USERS[u], "role": r} for u, r in a["users"].items() if u in USERS]}


def album_dated(a):
    """Wie Immich in der Liste und beim einzelnen Album: Zeitraum, sobald Fotos darin sind."""
    return dict(album_json(a), **({"startDate": "2020-05-01T10:00:00.000Z", "endDate": "2024-06-02T10:00:00.000Z"} if a["assets"] else {}))


def drop_album(aid):
    # wie in Immich: Links des Albums verschwinden mit
    ALBUMS.pop(aid, None)
    for lid in [k for k, l in LINKS.items() if l["albumId"] == aid]: del LINKS[lid]


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def out(self, code, body=None):
        b = b"" if body is None else json.dumps(body).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def upload(self, raw, q):
        """POST /assets wie in Immich 3.3.5: Slug eines Links mit allowUpload, Pflichtfelder, Duplikat über die Prüfsumme, Foto kommt ins Album."""
        slug = urllib.parse.parse_qs(q).get("slug", [""])[0]
        l = next((x for x in LINKS.values() if x.get("slug") == slug), None) if slug else None
        if slug and not l: return self.out(401, {"message": "Invalid share slug"})
        if not slug and self.headers.get("x-api-key") != "testkey": return self.out(401, {"message": "Invalid API key"})  # Upload-Bereiche: eigener Schlüssel
        if l and not l.get("allowUpload"): return self.out(401, {"message": "Unauthorized"})
        boundary = re.search(r"boundary=(.+)", self.headers.get("Content-Type") or "")
        if not boundary: return self.out(400, {"message": "multipart erwartet"})
        f, data = {}, None
        for part in raw.split(b"--" + boundary[1].encode())[1:-1]:
            head, _, val = part.partition(b"\r\n\r\n")
            name = re.search(rb'name="([^"]+)"', head)[1].decode()
            val = val[:-2]
            if name == "assetData": data = val
            else: f[name] = val.decode()
        if not data or not {"fileCreatedAt", "fileModifiedAt"} <= f.keys(): return self.out(400, {"message": "Felder fehlen"})
        sum_ = hashlib.sha1(data).hexdigest()
        aid = next((k for k, u in UPLOADS.items() if u["sum"] == sum_), None)
        status = "duplicate" if aid else "created"
        if not aid:
            aid = str(uuid.uuid4())
            UPLOADS[aid] = {**f, "filename": f.get("filename") or "x.jpg", "sum": sum_, "data": data, "apiKey": self.headers.get("x-api-key")}
            ASSETS[aid] = (set(), "timeline", False)
        if l: ALBUMS[l["albumId"]]["assets"].add(aid)
        self.out(200 if status == "duplicate" else 201, {"id": aid, "status": status})

    def go(self, m):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        path, _, q = self.path.partition("?")
        if m == "POST" and path == "/api/assets": return self.upload(raw, q)
        body = json.loads(raw) if raw else {}
        parts = path.split("/")[2:]
        if "slug=" in q:  # Shared-Link wie in Immich: nur Fotos des Albums, hier Vorschau und Video
            qs = urllib.parse.parse_qs(q)
            l = next((x for x in LINKS.values() if x.get("slug") == qs.get("slug", [""])[0]), None)
            if not l: return self.out(401, {"message": "Invalid share key"})
            allowed = l.get("assetIds") or ALBUMS.get(l["albumId"], {}).get("assets", [])  # Foto-Link: seine Dateien, Album-Link: die des Albums
            if m != "GET" or parts[:1] != ["assets"] or len(parts) < 3 or parts[1] not in allowed:
                return self.out(400, {"message": "Not found or no asset.view access"})
            MEDIA_LOG.append((parts[1], "/".join(parts[2:]), self.headers.get("x-api-key")))
            ev_asset = next((x for x in EV.values() if x["id"] == parts[1]), None)
            if ev_asset and (ev_asset["trashed"] or not os.path.exists(os.path.join(EVENT_ROOT, ev_asset["rel"]))):
                return self.out(404, {"message": "Not found"})
            if parts[2:] == ["thumbnail"] and ev_asset:
                with open(os.path.join(EVENT_ROOT, ev_asset["rel"]), "rb") as f:
                    b, ctype, code, extra = f.read(), "image/png", 200, {}
            elif parts[2:] == ["thumbnail"] and parts[1] in UPLOADS:
                b, ctype, code, extra = UPLOADS[parts[1]]["data"], "image/png", 200, {}
            elif parts[2:] == ["thumbnail"]:
                b, ctype, code, extra = f"WEBP{parts[1]}-{qs.get('size', [''])[0]}".encode(), "image/webp", 200, {}
            elif parts[2:] == ["video", "playback"]:  # 1000 Bytes, mit Range wie ein Video
                b, ctype, code, extra = bytes(range(250)) * 4, "video/mp4", 200, {"Accept-Ranges": "bytes"}
                r = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range") or "")
                if r:
                    lo, hi = int(r[1]), min(int(r[2] or 999), 999)
                    if lo > hi: return self.out(416, {"message": "Range Not Satisfiable"})
                    b, code, extra = b[lo:hi + 1], 206, {**extra, "Content-Range": f"bytes {lo}-{hi}/1000"}
            else:
                return self.out(404, {"message": "Not found"})
            self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(b)))
            for k, v in extra.items(): self.send_header(k, v)
            self.end_headers(); return self.wfile.write(b)
        key = self.headers.get("x-api-key")
        if key == "adminkey":  # Admin: nur der Scan
            if not (m == "POST" and parts[:1] == ["libraries"] and parts[2:] == ["scan"]): return self.out(403, {"message": "Missing permission"})
            if parts[1] != EVENT_LIBRARY: return self.out(400, {"message": "Library not found"})
            if EV_STAT["failScan"]: return self.out(500, {"message": "Scan fehlgeschlagen"})
            event_scan(); return self.out(204)
        if key == "eventkey":  # Benutzer immich_events: genau die Rechte aus docs/EVENT_LIBRARY.md
            if not any(((m == "POST" and parts in (["albums"], ["shared-links"], ["search", "metadata"])), (m == "DELETE" and parts == ["assets"]),
                        (m == "GET" and parts == ["users"]),
                        (m == "DELETE" and parts[:1] == ["shared-links"] and len(parts) == 2),
                        (m == "PATCH" and parts[:1] == ["albums"] and len(parts) == 2),
                        (m == "PUT" and parts[:1] == ["albums"] and parts[2:] in (["users"], ["assets"])))):
                return self.out(403, {"message": f"Missing permission for {m} {path}"})
            if parts == ["search", "metadata"]:
                f = body["filter"]; size = body.get("size", 250)
                prefix = f.get("originalPath", {}).get("startsWith", "")
                off = json.loads(base64.urlsafe_b64decode(body["cursor"] + "=="))["offset"] if "cursor" in body else 0
                res = [a for a in EV.values() if f"{EVENT_MOUNT}/{a['rel']}".startswith(prefix) and not (f.get("trashedAt") == {"eq": None} and a["trashed"])]
                page = res[off:off + size]
                nxt = base64.urlsafe_b64encode(json.dumps({"offset": off + size}).encode()).decode().rstrip("=") if off + size < len(res) else None
                return self.out(200, {"assets": {"items": [event_asset(a, body.get("withExif")) for a in page], "nextCursor": nxt}, "albums": {}})
            if parts == ["assets"]:
                for rel in [r for r, a in EV.items() if a["id"] in body["ids"]]:
                    del EV[rel]
                EV_STAT["deleted"] += body["ids"]
                for a in ALBUMS.values():
                    a["assets"].difference_update(body["ids"])
                return self.out(204)
        elif key != "testkey": return self.out(401, {"message": "Invalid API key"})
        if m == "GET" and parts == ["people"]:
            return self.out(200, {"people": [{"id": k, "name": v} for k, v in NAMES.items()], "hasNextPage": False, "total": len(NAMES), "hidden": 0})
        if m == "POST" and parts == ["people"]:
            pid = "p-" + uuid.uuid4().hex[:8]; NAMES[pid] = body.get("name", ""); return self.out(201, {"id": pid, "name": NAMES[pid]})
        if parts[:1] == ["people"] and len(parts) >= 2 and parts[1] not in NAMES:
            return self.out(400, {"message": "Not found or no person.read access"})
        if m == "GET" and parts[:1] == ["people"] and len(parts) == 2:
            return self.out(200, {"id": parts[1], "name": NAMES[parts[1]], "birthDate": BIRTH.get(parts[1])})
        if m == "GET" and parts[:1] == ["people"] and parts[2:] == ["statistics"]:
            return self.out(200, {"assets": len({f[0] for f in FACES.values() if f[1] == parts[1]})})
        if m == "PUT" and parts[:1] == ["people"] and len(parts) == 2:
            if body.get("featureFaceAssetId") and not any(f == [body["featureFaceAssetId"], parts[1]] for f in FACES.values()):
                return self.out(400, {"message": "Person not found on asset"})
            if body.get("featureFaceAssetId"): COVER[parts[1]] = body["featureFaceAssetId"]
            if "birthDate" in body: BIRTH[parts[1]] = body["birthDate"]
            NAMES[parts[1]] = body.get("name", NAMES[parts[1]]); return self.out(200, {"id": parts[1], "name": NAMES[parts[1]], "birthDate": BIRTH.get(parts[1])})
        if m == "POST" and parts[:1] == ["people"] and parts[2:] == ["merge"]:
            res = []
            for sid in body["ids"]:
                if sid not in NAMES or sid == parts[1]: res.append({"id": sid, "success": False, "error": "not_found"}); continue
                moved = [f for f in FACES.values() if f[1] == sid]
                for f in moved: f[1] = parts[1]
                faces_changed(*{f[0] for f in moved}); del NAMES[sid]; res.append({"id": sid, "success": True})
            return self.out(200, res)
        if m == "GET" and parts == ["faces"]:
            aid = q.removeprefix("id=")
            return self.out(200, [{"id": fid, "person": {"id": p, "name": NAMES.get(p, "")} if p else None, "imageWidth": 100, "imageHeight": 100,
                                   "boundingBoxX1": 1, "boundingBoxY1": 1, "boundingBoxX2": 9, "boundingBoxY2": 9} for fid, (a, p) in FACES.items() if a == aid])
        if m == "PUT" and parts[:1] == ["faces"] and len(parts) == 2:
            if parts[1] not in FACES: return self.out(400, {"message": "Not found or no face.update access"})
            if body["id"] not in NAMES: return self.out(400, {"message": "Not found or no person.read access"})
            FACES[parts[1]][1] = body["id"]; faces_changed(FACES[parts[1]][0]); return self.out(200, {"id": body["id"], "name": NAMES[body["id"]]})
        if m == "GET" and parts[:1] == ["assets"] and parts[2:] == ["original"]:  # ZIP-Downloads (1.0.183)
            if parts[1] not in ASSETS: return self.out(400, {"message": "Not found"})
            b = b"ORIG" + parts[1].encode()
            self.send_response(200); self.send_header("Content-Type", "image/jpeg"); self.send_header("Content-Length", str(len(b)))
            self.end_headers(); return self.wfile.write(b)
        if m == "POST" and parts == ["download", "info"]:
            return self.out(200, {"totalSize": 1000 * len(body.get("assetIds") or []), "archives": []})
        if m == "GET" and parts[:1] == ["assets"] and parts[2:] == ["thumbnail"]:
            if parts[1] not in ASSETS: return self.out(400, {"message": "Not found"})
            b = b"WEBP" + parts[1].encode()
            self.send_response(200); self.send_header("Content-Type", "image/webp"); self.send_header("Content-Length", str(len(b)))
            self.end_headers(); return self.wfile.write(b)
        if m == "GET" and parts[:1] == ["assets"] and len(parts) == 2:
            if parts[1] not in ASSETS: return self.out(400, {"message": "Not found or no asset.read access"})
            return self.out(200, dict(asset_json(parts[1], True), originalFileName=f"IMG_{parts[1]}.jpg", isTrashed=ASSETS[parts[1]][2],
                                      tags=[tag_json(k) for k, x in TAGS.items() if parts[1] in x["assets"]]))
        if m == "PUT" and parts == ["assets"]:  # Dubletten (1.0.184): mehrere Fotos archivieren oder zurück in die Zeitachse
            if set(body) - {"ids", "visibility", "isFavorite", "rating", "description"}: return self.out(400, {"message": "property should not exist"})
            if body.get("visibility") not in (None, "archive", "timeline", "hidden", "locked"): return self.out(400, {"message": "visibility"})
            for i in body["ids"]:
                if i in ASSETS and "visibility" in body: ASSETS[i] = (ASSETS[i][0], body["visibility"], ASSETS[i][2])
            return self.out(204)
        if m == "DELETE" and parts == ["assets"]:  # in den Papierkorb (force=false) oder endgültig
            for i in body["ids"]:
                if i in ASSETS:
                    if body.get("force"): del ASSETS[i]
                    else: ASSETS[i] = (ASSETS[i][0], ASSETS[i][1], True)
            return self.out(204)
        if m == "POST" and parts == ["assets", "bulk-upload-check"]:  # Dubletten lokaler Ordner (1.0.186)
            if UPLOAD_CHECK["forbidden"]: return self.out(403, {"message": "Missing permission: asset.upload"})
            have = {v["checksum"]: k for k, v in ASSET_SET.items() if v.get("checksum")}
            return self.out(200, {"results": [{"id": x["id"], "action": "reject", "reason": "duplicate", "assetId": have[x["checksum"]],
                                               "isTrashed": False} if x.get("checksum") in have else {"id": x["id"], "action": "accept"}
                                              for x in body.get("assets") or []]})
        if m == "POST" and parts == ["debug", "upload-check"]:
            UPLOAD_CHECK["forbidden"] = bool(body.get("forbidden")); return self.out(200, {})
        if m == "POST" and parts == ["trash", "restore", "assets"]:
            n = 0
            for i in body["ids"]:
                if i in ASSETS and ASSETS[i][2]: ASSETS[i] = (ASSETS[i][0], ASSETS[i][1], False); n += 1
            return self.out(200, {"count": n})
        if m == "PUT" and parts[:1] == ["assets"] and len(parts) == 2:
            DESCRIPTIONS[parts[1]] = body.get("description"); return self.out(200, {"id": parts[1]})
        if m == "GET" and parts == ["server", "version"]: return self.out(200, {"major": 2, "minor": 3, "patch": 1})
        if m == "GET" and parts == ["users"]: return self.out(200, list(USERS.values()))
        if m == "GET" and parts == ["users", "me"]: return self.out(200, USERS[ME])
        if m == "POST" and parts == ["search", "metadata"]:
            if "filter" in body and DEPRECATED & body.keys():
                return self.out(400, {"message": "Deprecated field cannot be combined with filter"})
            if "filter" not in body: return self.out(400, {"message": "Attrappe: nur neue Form erwartet"})
            f = body["filter"]; size = body.get("size", 250)
            if "libraryId" in f: LIBRARY_FILTER[1] += 1
            bad = set(f) - FILTER_KEYS
            if bad: return self.out(400, {"message": f"filter: unbekannte Felder {sorted(bad)}"})
            off = json.loads(base64.urlsafe_b64decode(body["cursor"] + "==")) ["offset"] if "cursor" in body else 0
            res = []
            for aid, (ppl, vis, trashed) in sorted(ASSETS.items()):
                if vis == "locked" : continue
                if "personIds" in f and not ids_ok(ppl, f["personIds"]): continue
                if "albumIds" in f and not any(aid in ALBUMS.get(x, {}).get("assets", []) for x in f["albumIds"]["any"]): continue
                if "libraryId" in f and LIBRARY_FILTER[0] and asset_library(aid) != f["libraryId"]["eq"]: continue
                if "tagIds" in f and not ids_ok(asset_tags(aid), f["tagIds"]): continue
                # Ordner (1.0.146): wie ILIKE in Immich ohne Gross/Klein, deshalb prüft Smart Albums jeden Pfad nach
                if "originalPath" in f and not asset_json(aid, False)["originalPath"].lower().startswith(f["originalPath"].get("startsWith", "").lower()): continue
                if f.get("trashedAt") == {"eq": None} and trashed: continue
                if "visibility" in f and vis not in f["visibility"]["in"]: continue
                if not text_ok(aid, f) or ("or" in f and not any(text_ok(aid, b) for b in f["or"])): continue
                place = asset_place(aid)
                if any(k in f and not cmp_ok(place[k], f[k]) for k in place): continue
                if "takenAt" in f and not time_ok(taken_utc(aid), f["takenAt"]): continue
                meta = asset_meta(aid)  # Kamera, Sterne, Favorit, Live Photo (1.0.157)
                if any(k in f and not cmp_ok(meta[k], f[k]) for k in ("make", "model", "lensModel")): continue
                if "rating" in f and not num_ok(meta["rating"], f["rating"]): continue
                if any(k in f and meta[k] != f[k]["eq"] for k in ("isFavorite", "isMotion")): continue
                res.append(aid)
            page = res[off:off + size]
            nxt = base64.urlsafe_b64encode(json.dumps({"offset": off + size}).encode()).decode().rstrip("=") if off + size < len(res) else None
            return self.out(200, {"assets": {"items": [dict(asset_json(a, body.get("withExif")), originalFileName=f"IMG_{a}.jpg", visibility=ASSETS[a][1]) for a in page], "nextCursor": nxt, "nextPage": None, "count": len(page), "total": len(page), "facets": []}, "albums": {}})
        if m == "GET" and parts == ["search", "suggestions"]:  # Werte für Auswahlfelder, mit country/state eingrenzbar
            qs = {k: v[0] for k, v in urllib.parse.parse_qs(q).items()}
            if qs.get("type") not in ("country", "state", "city", "camera-make", "camera-model", "camera-lens-model"):
                return self.out(400, {"message": "type must be one of ..."})
            if set(qs) - {"type", "country", "state", "make", "model", "lensModel", "includeNull"}:
                return self.out(400, {"message": "property should not exist"})
            key = {"camera-make": "make", "camera-model": "model", "camera-lens-model": "lensModel"}.get(qs["type"], qs["type"])
            vals = set()
            for aid, (_, vis, trashed) in ASSETS.items():
                pl = asset_place(aid) | asset_meta(aid)
                if all(not qs.get(k) or pl[k] == qs[k] for k in ("country", "state", "make", "model")) and pl.get(key):
                    vals.add(pl[key])
            return self.out(200, sorted(vals))
        if m == "GET" and parts == ["view", "folder", "unique-paths"]:  # Ordneransicht von Immich: alle Ordner mit Fotos
            FOLDER_CALLS[0] += 1
            return self.out(200, sorted({asset_json(a, False)["originalPath"].rsplit("/", 1)[0] for a, (_, vis, tr) in ASSETS.items() if not tr}))
        if m == "GET" and parts == ["view", "folder"]:  # Fotos genau eines Ordners
            FOLDER_CALLS[1] += 1
            fp = urllib.parse.parse_qs(q).get("path", [""])[0]
            return self.out(200, [dict(asset_json(a, False), isTrashed=tr, visibility=vis) for a, (_, vis, tr) in sorted(ASSETS.items())
                                  if asset_json(a, False)["originalPath"].rsplit("/", 1)[0] == fp])
        if m == "GET" and parts == ["libraries"]:  # externe Bibliotheken: Galerie nimmt die Importpfade
            return self.out(200, [{"id": "lib-main", "name": "Fotos", "importPaths": ["/mnt/library"]},
                                  {"id": EVENT_LIBRARY, "name": "Events", "importPaths": [EVENT_MOUNT]},
                                  {"id": "lib-petra", "name": "Petra", "importPaths": ["/mnt/petra/"]}])
        if m == "GET" and parts == ["tags"]:
            if TAG_DENY[0]: return self.out(403, {"message": "Missing required permission: tag.read"})
            return self.out(200, [tag_json(k) for k in TAGS])
        if m == "POST" and parts == ["tags"]:
            k = str(uuid.uuid4()); TAGS[k] = {"name": body["name"], "value": body["name"], "assets": set()}
            return self.out(201, tag_json(k))
        if m == "PUT" and parts == ["tags"]:  # upsert wie Immich: legt die Eltern mit an, gibt den letzten Tag pro Wert
            out = []
            for v in body["tags"]:
                parent = None
                for i, name in enumerate(v.split("/")):
                    val = "/".join(v.split("/")[:i + 1])
                    k = next((k for k, x in TAGS.items() if x["value"] == val), None)
                    if not k:
                        k = str(uuid.uuid4()); TAGS[k] = {"name": name, "value": val, "assets": set(), "parent": parent}
                    parent = k
                out.append(tag_json(parent))
            return self.out(200, out)
        if parts[:1] == ["tags"] and len(parts) == 2 and parts[1] in TAGS and m in ("PUT", "DELETE"):
            k = parts[1]
            if m == "DELETE":
                v = TAGS[k]["value"]
                for x in [x for x, t in TAGS.items() if t["value"] == v or t["value"].startswith(v + "/")]: del TAGS[x]
                return self.out(204)
            if "name" in body:
                if TAG_NO_RENAME[0]: return self.out(400, {"message": "property name should not exist"})
                old = TAGS[k]["value"]; new = old.rsplit("/", 1)[0] + "/" + body["name"] if "/" in old else body["name"]
                TAGS[k]["name"] = body["name"]
                for t in TAGS.values():
                    if t["value"] == old or t["value"].startswith(old + "/"): t["value"] = new + t["value"][len(old):]
            if "color" in body: TAGS[k]["color"] = body["color"]
            return self.out(200, tag_json(k))
        if m in ("PUT", "DELETE") and parts[:1] == ["tags"] and parts[2:] == ["assets"]:
            TAG_CALLS.append((m, parts[1], len(body["ids"])))
            a = TAGS[parts[1]]["assets"]
            res = [{"id": i, "success": (i not in a) if m == "PUT" else (i in a)} for i in body["ids"]]
            (a.update if m == "PUT" else a.difference_update)(body["ids"])
            return self.out(200, res)
        if m == "GET" and parts == ["api-keys", "me"]:
            return self.out(200, {"id": "k1", "name": "smart", "permissions": TAG_PERMS[0]})
        if m == "GET" and parts == ["albums"] and "assetId" in urllib.parse.parse_qs(q):  # Alben eines Fotos
            aid = urllib.parse.parse_qs(q)["assetId"][0]
            return self.out(200, [album_json(x) for x in ALBUMS.values() if aid in x["assets"] and not x.get("events")])
        if m == "GET" and parts == ["albums"]:
            LIST_CALLS["albums"] += 1
            return self.out(200, [album_dated(x) for x in ALBUMS.values() if not x.get("events")])  # fremde Alben sieht der Schlüssel nicht
        if m == "POST" and parts == ["albums"]:
            a = {"id": str(uuid.uuid4()), "name": body["albumName"], "desc": body.get("description", ""), "assets": set(), "users": {"u-events": "owner"} if key == "eventkey" else {ME: "owner"}, "events": key == "eventkey"}
            ALBUMS[a["id"]] = a; return self.out(201, album_json(a))
        if parts[:1] == ["albums"] and len(parts) >= 2:
            a = ALBUMS.get(parts[1])
            if not a: return self.out(400, {"message": "Not found or no album.read access"})
            if len(parts) == 2:
                if m == "GET":
                    if q: return self.out(400, {"message": f"unbekannter Query-Parameter {q}"})
                    return self.out(200, album_dated(a))
                if m == "PATCH" and "albumThumbnailAssetId" in body:
                    if body["albumThumbnailAssetId"] not in a["assets"]: return self.out(400, {"message": "Asset not in album"})
                    a["cover"] = body["albumThumbnailAssetId"]; a["coverSets"] = a.get("coverSets", 0) + 1
                if m == "PATCH": a["activity"] = body.get("isActivityEnabled", a.get("activity", True)); a["name"] = body.get("albumName", a["name"]); a["desc"] = body.get("description", a["desc"]); return self.out(200, album_json(a))
                if m == "DELETE": drop_album(a["id"]); return self.out(204)
            if parts[2:] == ["assets"]:
                if len(body["ids"]) > 1000: return self.out(400, {"message": "too many"})
                if m == "PUT": ALBUM_PUTS.append(len(body["ids"]))
                if a.get("events") or m == "PUT":  # wie im echten Immich: schon im Album = duplicate (alle Alben seit 1.0.127)
                    res = [{"id": i, "success": False, "error": "duplicate"} if i in a["assets"] else {"id": i, "success": True} for i in body["ids"]]
                    a["assets"].update(body["ids"])
                    return self.out(200, res)
                (a["assets"].update if m == "PUT" else a["assets"].difference_update)(body["ids"])
                return self.out(200, [{"id": i, "success": True} for i in body["ids"]])
            if parts[2:] == ["users"] and m == "PUT":
                for u in body["albumUsers"]:
                    if u.get("role") == "owner": return self.out(400, {"message": "Cannot add another owner"})
                    if u["userId"] in a["users"]: return self.out(400, {"message": "User already added"})
                    if u["userId"] not in USERS: return self.out(400, {"message": "User not found"})
                    a["users"][u["userId"]] = u.get("role", "editor")
                return self.out(200, album_json(a))
            if parts[2] == "user":
                uid = parts[3]
                if a["users"].get(uid) == "owner": return self.out(400, {"message": "Cannot remove the last album owner" if m == "DELETE" else "User is owner"})
                if uid not in a["users"]: return self.out(400, {"message": "Album not shared with user"})
                if m == "PUT": a["users"][uid] = body["role"]; return self.out(204)
                if m == "DELETE": del a["users"][uid]; return self.out(204)
        # Slug: eindeutig (shared_link_slug_uq); beim Ändern wie in Immich "dto.slug || null"
        slug_taken = lambda s, lid=None: s and any(x.get("slug") == s and x["id"] != lid for x in LINKS.values())
        def link_json(l):  # wie Immich: Album-Links mit album (ohne Anzahl), Foto-Links (INDIVIDUAL) mit assets
            if l["albumId"]:
                return dict(l, type="ALBUM", album=dict(album_json(ALBUMS[l["albumId"]]), assetCount=0))
            return dict(l, type="INDIVIDUAL", album=None, assets=[dict(asset_json(a, False), originalFileName=f"IMG_{a}.jpg", isTrashed=ASSETS.get(a, (0, 0, True))[2],
                                                                    duration="0:01:23.456000" if asset_json(a, False)["type"] == "VIDEO" else "0:00:00.00000")
                                                               for a in l["assetIds"] if a in ASSETS])
        if parts == ["shared-links"] and m == "GET":
            LIST_CALLS["links"] += 1
            # wie Immich: Album-Links mit album (ohne Anzahl), Foto-Links (INDIVIDUAL) mit assets
            return self.out(200, [link_json(l) for l in LINKS.values() if (l["albumId"] in ALBUMS and not ALBUMS[l["albumId"]].get("events")) or l.get("assetIds")])
        if parts == ["shared-links"] and m == "POST":
            if slug_taken(body.get("slug")): return self.out(400, {"message": "Failed to save shared link"})
            if body.get("type") == "INDIVIDUAL" and not body.get("assetIds"): return self.out(400, {"message": "Invalid assetIds"})
            if body.get("type") == "INDIVIDUAL" and any(a not in ASSETS for a in body["assetIds"]): return self.out(400, {"message": "Not found or no asset.share access"})
            l = {"id": str(uuid.uuid4()), "key": uuid.uuid4().hex, **{k: body.get(k) for k in ("allowDownload", "allowUpload", "showMetadata", "password", "expiresAt", "description")},
                 "albumId": body.get("albumId") if body.get("type") != "INDIVIDUAL" else None, "slug": body.get("slug") or None}
            if body.get("type") == "INDIVIDUAL": l["assetIds"] = list(body["assetIds"])
            LINKS[l["id"]] = l; return self.out(201, l)
        if parts[:1] == ["shared-links"] and len(parts) == 2:
            l = LINKS.get(parts[1])
            if not l: return self.out(400, {"message": "Shared link not found"})
            if m == "GET":  # GET /shared-links/<id> (1.0.x: Marken-Speicher führt einzelne Links nach)
                LIST_CALLS["one"] = LIST_CALLS.get("one", 0) + 1
                if l["albumId"] and l["albumId"] not in ALBUMS: return self.out(400, {"message": "Shared link not found"})
                return self.out(200, link_json(l))
            if m == "PATCH":
                if slug_taken(body.get("slug"), l["id"]): return self.out(400, {"message": "Failed to save shared link"})
                for k in ("allowDownload", "showMetadata", "password", "expiresAt", "description"):
                    if k in body: l[k] = body[k]
                l["slug"] = body.get("slug") or None
                return self.out(200, l)
            if m == "DELETE": del LINKS[l["id"]]; return self.out(204)
        # "von Hand in Immich löschen" für die Tests
        if m == "DELETE" and parts[:1] == ["debug"] and len(parts) == 3:
            kind, key = parts[1], parts[2]
            if kind == "albums": drop_album(key)
            if kind == "links": LINKS.pop(key, None)
            if kind == "users": USERS.pop(key, None)
            if kind == "people": NAMES.pop(key, None)
            return self.out(204)
        if m == "POST" and parts == ["debug", "people"]:  # gelöschte Person zurückholen
            NAMES[body["id"]] = body["name"]; return self.out(204)
        if m == "POST" and parts == ["debug", "users"]:
            USERS[body["id"]] = body; return self.out(204)
        if m == "POST" and parts == ["debug", "faces"]:
            ASSETS.setdefault(body["asset"], (set(), "timeline", False))
            FACES[f"f-{body['asset']}-{body['person']}"] = [body["asset"], body["person"]]; faces_changed(body["asset"]); return self.out(204)
        if m == "POST" and parts == ["debug", "asset"]:  # Datum oder Ort eines Fotos setzen
            ASSET_SET.setdefault(body.pop("asset"), {}).update(body); return self.out(204)
        if m == "POST" and parts == ["debug", "tags"]:  # Rechte und Umbenennen umschalten, Aufrufe zurücksetzen
            if "deny" in body: TAG_DENY[0] = bool(body["deny"])
            if "noRename" in body: TAG_NO_RENAME[0] = bool(body["noRename"])
            if "perms" in body: TAG_PERMS[0] = body["perms"]
            if body.get("reset"): TAG_CALLS.clear()
            return self.out(204)
        if m == "POST" and parts == ["debug", "library-filter"]:
            LIBRARY_FILTER[0] = bool(body["on"]); return self.out(204)
        if m == "POST" and parts == ["debug", "event"]:
            EV_STAT["failScan"] = bool(body.get("failScan")); return self.out(204)
        if m == "GET" and parts == ["debug"]:
            return self.out(200, {"albums": [dict(album_json(a), assets=sorted(a["assets"]), coverSets=a.get("coverSets", 0), owner=next(iter(a["users"]))) for a in ALBUMS.values()], "links": list(LINKS.values()), "media": MEDIA_LOG, "descriptions": DESCRIPTIONS, "albumPuts": ALBUM_PUTS, "libraryIdSearches": LIBRARY_FILTER[1], "folderCalls": FOLDER_CALLS, "listCalls": LIST_CALLS, "tagCalls": TAG_CALLS,
                                  "tags": {k: dict(tag_json(k), assets=sorted(x["assets"])) for k, x in TAGS.items()},
                                  "event": {"assets": list(EV.values()), "scans": EV_STAT["scans"], "deleted": EV_STAT["deleted"]},
                                  "uploads": {k: {x: v for x, v in u.items() if x != "data"} for k, u in UPLOADS.items()}})
        return self.out(404, {"message": f"{m} {path} nicht in Attrappe"})

    def do_GET(self): self.go("GET")
    def do_POST(self): self.go("POST")
    def do_PUT(self): self.go("PUT")
    def do_PATCH(self): self.go("PATCH")
    def do_DELETE(self): self.go("DELETE")


ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
