"""
Linkvorschau: Polaroid-Stapel (bis 6 Fotos, 1200×675 JPEG), abgelegt in DATA_DIR/og.

JPEG lesen kann die Standardbibliothek nicht. Pillow wird deshalb beim ersten Bild nach DATA_DIR/pylib
installiert (Version fest); klappt das nicht, gilt als Vorschau ein einzelnes Foto, bis Pillow da ist.
"""
import hashlib
import importlib
import io
import json
import os
import random
import re
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

PILLOW = "pillow==11.3.0"
MAX_PHOTOS = 6
CANVAS, OUT, BG = (1600, 900), (1200, 675), "#55585d"  # BG: Standard, änderbar unter Einstellungen
STYLE = 2  # hochzählen, wenn sich das Aussehen ändert: vorhandene Bilder werden dann einmal neu erstellt
FRAME, INSET, PAPER = (450, 520), 24, (250, 249, 245)
FRONT = (800, 450)  # vorderstes Foto, Winkel bis ±15°
# Bereiche der Bildmitten für die Fotos dahinter, rechts nach links (x von, y von, x bis, y bis), Winkel bis ±30°
SLOTS = ((1375, 380, 1475, 600), (1075, 360, 1205, 540), (775, 380, 935, 600), (475, 360, 665, 540), (175, 380, 355, 600))
# welche Bereiche bei weniger als 5 Fotos dahinter, damit der Stapel nicht einseitig wird
USE = {0: (), 1: (1,), 2: (1, 3), 3: (1, 3, 2), 4: (0, 1, 3, 4), 5: (0, 1, 2, 3, 4)}

_pil, _pil_lock = {}, threading.Lock()


def load_pil(pylib, install=True, log=print):
    """Pillow laden, wenn nötig installieren (pro Prozessstart ein Versuch). Ergibt True, wenn es da ist."""
    with _pil_lock:
        if "ok" in _pil:
            return _pil["ok"]
        if pylib not in sys.path:
            sys.path.insert(0, pylib)
        try:
            importlib.import_module("PIL.Image")
            _pil["ok"] = True
        except ImportError:
            _pil["ok"] = False
            if install:
                try:
                    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--no-cache-dir",
                                    "--only-binary", ":all:", "--target", pylib, PILLOW],
                                   check=True, capture_output=True, timeout=300)
                    importlib.invalidate_caches()
                    importlib.import_module("PIL.Image")
                    _pil["ok"] = True
                    log(f"Linkvorschau: {PILLOW} installiert")
                except (OSError, ImportError, subprocess.SubprocessError) as e:
                    log(f"Linkvorschau: {PILLOW} nicht installierbar, nur einzelne Fotos: {e}"[:300])
        return _pil["ok"]


def _square(img, faces):
    """Quadratischer Ausschnitt um die Gesichter (Liste von (x, y) relativ 0–1), ohne Gesichter etwas über der Mitte."""
    w, h = img.size
    side = min(w, h)
    cx = sum(f[0] for f in faces) / len(faces) if faces else 0.5
    cy = sum(f[1] for f in faces) / len(faces) if faces else 0.42
    left = min(max(int(cx * w - side / 2), 0), w - side)
    top = min(max(int(cy * h - side / 2), 0), h - side)
    return img.crop((left, top, left + side, top + side))


def _polaroid(img, faces):
    from PIL import Image
    frame = Image.new("RGBA", FRAME, PAPER + (255,))
    side = FRAME[0] - 2 * INSET
    frame.paste(_square(img, faces).resize((side, side), Image.LANCZOS).convert("RGB"), (INSET, INSET))
    return frame


def _play(frame):
    """Filme: weisses Dreieck im halbdunklen Kreis mitten auf dem Foto (Immich liefert für Filme schon ein Standbild).
    Über Masken gezeichnet: halbtransparente Flächen direkt gezeichnet bekämen Streifen, wo Pillow doppelt füllt."""
    from PIL import Image, ImageDraw
    side = FRAME[0] - 2 * INSET
    cx = cy = INSET + side // 2
    r = side // 7
    t = r * 0.55
    for colour, alpha, draw in (((0, 0, 0), 120, lambda d: d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=255)),
                                ((255, 255, 255), 235, lambda d: d.polygon([(cx - t * 0.6, cy - t), (cx - t * 0.6, cy + t), (cx + t, cy)], fill=255))):
        mask = Image.new("L", frame.size, 0)
        draw(ImageDraw.Draw(mask))
        frame.paste(Image.new(frame.mode, frame.size, colour + (255,) * (frame.mode == "RGBA")), (0, 0), mask.point(lambda v: v * alpha // 255))
    return frame


def _place(canvas, frame, centre, angle):
    from PIL import Image, ImageFilter
    turned = frame.rotate(angle, resample=Image.BICUBIC, expand=True)
    x, y = centre[0] - turned.width // 2, centre[1] - turned.height // 2
    pad = 36  # Schatten
    shadow = Image.new("L", (turned.width + 2 * pad, turned.height + 2 * pad), 0)
    shadow.paste(turned.getchannel("A").point(lambda a: a * 3 // 5), (pad, pad))
    canvas.paste((0, 0, 0), (x - pad + 6, y - pad + 10), shadow.filter(ImageFilter.GaussianBlur(14)))
    canvas.paste(turned, (x, y), turned)


def collage(photos, bg=BG):
    """JPEG aus [(Bilddaten, Gesichter[, Film])], das erste Foto liegt zuoberst; Filme mit Play-Symbol.
    Nicht lesbare Fotos fallen weg; keines lesbar: None."""
    from PIL import Image, ImageOps, UnidentifiedImageError
    frames = []
    for data, faces, *video in photos[:MAX_PHOTOS]:
        try:
            frame = _polaroid(ImageOps.exif_transpose(Image.open(io.BytesIO(data))), faces)
            frames.append(_play(frame) if video and video[0] else frame)
        except (UnidentifiedImageError, OSError, ValueError):
            continue
    if not frames:
        return None
    canvas = Image.new("RGB", CANVAS, bg)
    behind = frames[1:]
    for frame, slot in zip(behind, USE[len(behind)]):
        x0, y0, x1, y1 = SLOTS[slot]
        _place(canvas, frame, (random.randint(x0, x1), random.randint(y0, y1)), random.uniform(-30, 30))
    _place(canvas, frames[0], FRONT, random.uniform(-15, 15))
    out = io.BytesIO()
    canvas.resize(OUT, Image.LANCZOS).save(out, "JPEG", quality=85, optimize=True)
    return out.getvalue()


def pick(pools):
    """Bis 6 zufällige Fotos aus mehreren Alben, möglichst aus verschiedenen (Reihum in zufälliger Reihenfolge)."""
    pools = [random.sample(sorted(p), len(p)) for p in pools if p]
    random.shuffle(pools)
    out = []
    while pools and len(out) < MAX_PHOTOS:
        for p in pools:
            if p and len(out) < MAX_PHOTOS:
                x = p.pop()
                if x not in out:
                    out.append(x)
        pools = [p for p in pools if p]
    return out


class Preview:
    def __init__(self, data_dir, api, log, install=True):
        self.dir, self.api, self.log, self.install = os.path.join(data_dir, "og"), api, log, install
        self.pylib = os.path.join(data_dir, "pylib")
        self.file = os.path.join(self.dir, "index.json")
        self.settings = os.path.join(data_dir, "settings.json")
        self.lock = threading.Lock()
        self.index = None

    def _load(self):
        """Muss unter self.lock laufen."""
        if self.index is None:
            try:
                with open(self.file, encoding="utf-8") as f:
                    self.index = json.load(f)
            except (OSError, ValueError):
                self.index = {}
        return self.index

    def _save(self):
        os.makedirs(self.dir, exist_ok=True)
        tmp = self.file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.index, f, ensure_ascii=False)
        os.replace(tmp, self.file)

    def _path(self, key):
        return os.path.join(self.dir, hashlib.sha1(key.encode()).hexdigest() + ".img")

    def background(self):
        try:
            with open(self.settings, encoding="utf-8") as f:
                return json.load(f)["previewBg"]
        except (OSError, ValueError, KeyError):
            return BG

    def set_background(self, color):
        """Farbe #rrggbb speichern. Ergibt True, wenn sie sich geändert hat."""
        color = str(color or "").lower()
        if not re.fullmatch(r"#[0-9a-f]{6}", color):
            raise ValueError("Farbe als #rrggbb angeben")
        if color == self.background():
            return False
        tmp = self.settings + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"previewBg": color}, f)
        os.replace(tmp, self.settings)
        return True

    def entries(self):
        with self.lock:
            return dict(self._load())

    def info(self, key):
        with self.lock:
            return self._load().get(key)

    def find(self, ref):
        """Schlüssel zum Slug oder Key eines Links, sonst None."""
        with self.lock:
            return next((k for k, e in self._load().items() if ref in e.get("refs", ())), None)

    def get(self, key):
        """(Bilddaten, Content-Type) oder None."""
        e = self.info(key)
        try:
            with open(self._path(key), "rb") as f:
                return (f.read(), e["ctype"]) if e else None
        except OSError:
            return None

    def forget(self, key):
        with self.lock:
            if self._load().pop(key, None) is None:
                return
            self._save()
        try:
            os.remove(self._path(key))
        except OSError:
            pass

    def set_refs(self, key, refs):
        with self.lock:
            e = self._load().get(key)
            if e and sorted(e.get("refs", [])) != sorted(refs):
                e["refs"] = sorted(refs)
                self._save()

    def stale(self, key):
        """Nur ein einzelnes Foto als Ersatz, weil Pillow damals fehlte, älteres Aussehen oder andere Hintergrundfarbe, und Pillow ist da.
        Hatte Pillow die Fotos nur nicht lesen können, bleibt das Einzelfoto (sonst jedes Mal neu)."""
        e = self.info(key)
        return bool(e and (e.get("single") and not e.get("pil") or e.get("style") != STYLE or e.get("bg", BG) != self.background()) and load_pil(self.pylib, self.install, self.log))

    def _photo(self, aid):
        """(Bilddaten, Content-Type, Gesichter) eines Fotos; Fehler zählen als fehlendes Foto."""
        try:
            data, ctype = self.api("GET", f"/assets/{aid}/thumbnail?size=preview", raw=True)
        except Exception as e:  # noqa: BLE001
            self.log(f"Linkvorschau: Foto {aid}: {e}"[:300])
            return None
        faces = []
        try:
            for f in self.api("GET", f"/faces?id={aid}") or []:
                w, h = f.get("imageWidth"), f.get("imageHeight")
                if w and h:
                    faces.append(((f["boundingBoxX1"] + f["boundingBoxX2"]) / 2 / w, (f["boundingBoxY1"] + f["boundingBoxY2"]) / 2 / h))
        except Exception:  # noqa: BLE001, S110
            pass  # ohne Gesichter eben aus der Mitte
        return data, ctype, faces

    def build(self, key, ids, refs=(), videos=()):
        """Bild neu erstellen und ablegen; das alte bleibt, wenn kein Foto zu holen ist. Ergibt den Eintrag oder None.
        videos: IDs von Filmen, die bekommen ein Play-Symbol."""
        if not ids:
            return None
        with ThreadPoolExecutor(MAX_PHOTOS) as ex:
            got = [p + (aid in videos,) for aid, p in zip(ids, ex.map(self._photo, ids)) if p]
        if not got:
            return None
        bg = self.background()
        pil = load_pil(self.pylib, self.install, self.log)
        data = pil and collage([(p[0], p[2], p[3]) for p in got], bg)
        ctype, single = "image/jpeg", not data
        if single:  # kein Pillow oder nichts lesbar: das erste Foto, wie es von Immich kommt
            data, ctype = got[0][0], got[0][1]
        os.makedirs(self.dir, exist_ok=True)
        tmp = self._path(key) + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, self._path(key))
        e = {"ids": list(ids), "videos": [i for i in ids if i in videos], "refs": sorted(refs), "ctype": ctype, "single": single, "pil": bool(pil), "style": STYLE, "bg": bg,
             "built": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
        with self.lock:
            self._load()[key] = e
            self._save()
        return e
