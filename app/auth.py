"""Anmeldung für die Verwaltung: Passwort (scrypt) und zweiter Faktor per Authenticator-App (TOTP, RFC 6238).

* Zugang in DATA_DIR/auth.json (ein Benutzer); fehlt die Datei, führt /setup durch die Einrichtung
* Einrichtung nur mit dem Einrichtungscode aus dem Container-Log (oder AUTH_SETUP_CODE)
* Sitzungen nur im Speicher: nach einem Neustart des Containers neu anmelden
* QR-Code für die App wird hier erzeugt (SVG), das Geheimnis verlässt den Server nicht

Nur Python-Standardbibliothek.
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import threading
import time
import urllib.parse

import family as fam

ISSUER = "Smart Albums"
STEP = 30  # Sekunden pro Code
# Anmeldesperre (Entscheid 33): family.FamilyLockout, gemeinsam für alle Dienste der Familie in
# /family-state/login-fails.json; ohne den Ordner oder mit FAMILY_SSO=off nur hier nach derselben Regel.
LOGIN_LIMIT = fam.LOCK_FAILS  # 5 Fehlversuche ...
LOGIN_BLOCK = fam.LOCK_SECONDS  # ... sperren 5 Minuten ab dem letzten
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}
SESSION_HOURS = float(os.environ.get("SESSION_HOURS", "12"))  # danach neu anmelden

lock = threading.Lock()
_sessions = {}  # Token -> Ablaufzeit
_lockout = fam.FamilyLockout("", sso=False, log=lambda *_: None)  # bis use_lockout: nur im Speicher
_setup_code = None


# ------------------------------------------------------------------ Passwort und TOTP
def hash_pw(pw, salt=None):
    salt = salt or secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, maxmem=64 * 1024 * 1024, **SCRYPT)
    return f"scrypt${SCRYPT['n']}${SCRYPT['r']}${SCRYPT['p']}${salt.hex()}${h.hex()}"


def check_pw(pw, stored):
    try:
        _, n, r, p, salt, h = stored.split("$")
        got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p),
                             maxmem=64 * 1024 * 1024)
    except (ValueError, AttributeError):
        return False
    return hmac.compare_digest(got.hex(), h)


def new_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode()


def totp(secret, step):
    h = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), "sha1").digest()
    o = h[-1] & 15
    return "%06d" % ((int.from_bytes(h[o:o + 4], "big") & 0x7FFFFFFF) % 1000000)


def code_step(secret, code, after=-1, now=None):
    """Zeitschritt, zu dem der Code passt (±1 Schritt Toleranz für die Uhr), sonst None.
    Schritte bis und mit „after“ zählen nicht: jeder Code gilt nur einmal."""
    code = "".join(c for c in str(code) if c.isdigit())
    if len(code) != 6:
        return None
    t = int((now or time.time()) // STEP)
    for s in (t - 1, t, t + 1):
        if s > after and hmac.compare_digest(totp(secret, s), code):
            return s
    return None


def otp_uri(secret, user):
    label = urllib.parse.quote(f"{ISSUER}:{user}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={urllib.parse.quote(ISSUER)}"


# ------------------------------------------------------------------ auth.json
class Store:
    def __init__(self, path):
        self.path = path

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return None

    def save(self, a):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(a, f, indent=1)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.path)

    def configured(self):
        return self.load() is not None


def setup_code(log):
    """Einrichtungscode: aus AUTH_SETUP_CODE oder zufällig; steht im Log, solange niemand eingerichtet ist."""
    global _setup_code
    with lock:
        if not _setup_code:
            _setup_code = os.environ.get("AUTH_SETUP_CODE") or "-".join(secrets.token_hex(3) for _ in range(3))
            log(f"Anmeldung noch nicht eingerichtet: /setup öffnen, Einrichtungscode {_setup_code}")
        return _setup_code


def setup(store, log, form):
    """Einrichtung abschliessen. Gibt eine Fehlermeldung zurück oder None."""
    global _setup_code
    user, pw, secret = form.get("user", "").strip(), form.get("pw", ""), form.get("secret", "")
    if store.configured():
        return "Die Anmeldung ist schon eingerichtet."
    if not hmac.compare_digest(form.get("setup", "").strip(), setup_code(log)):
        return "Einrichtungscode falsch (steht im Log des Containers)."
    if not user or len(user) > 64:
        return "Benutzername fehlt."
    if len(pw) < 10:
        return "Passwort: mindestens 10 Zeichen."
    if pw != form.get("pw2", ""):
        return "Die Passwörter stimmen nicht überein."
    try:
        if len(base64.b32decode(secret)) != 20:
            raise ValueError
    except ValueError:
        return "Ungültiges Geheimnis, Seite neu laden."
    s = code_step(secret, form.get("code", ""))
    if s is None:
        return "Code aus der App stimmt nicht (Uhrzeit des Handys prüfen)."
    store.save({"user": user, "pw": hash_pw(pw), "totp": secret, "last": s,
                "created": time.strftime("%Y-%m-%d %H:%M:%S")})
    _setup_code = None
    log(f"Anmeldung eingerichtet für {user}")
    return None


# ------------------------------------------------------------------ Anmeldung und Sitzungen
def use_lockout(lockout):
    """Die Sperre der Familie setzen (app.py beim Start: family.FamilyLockout.from_env)."""
    global _lockout
    _lockout = lockout


def client_ip(peer, headers, trusted=None):
    """Absender für Sperre und Log nach der Regel der Familie (family.client_ip): X-Real-IP oder der letzte Eintrag in
    X-Forwarded-For nur von einem Proxy aus TRUSTED_PROXIES (ohne Vorgabe, Entscheid 55), sonst die Verbindung."""
    return fam.client_ip(peer, headers, None if trusted is None else fam.trusted_proxies(",".join(trusted)))


def blocked(ip):
    return blocked_for(ip) > 0


def blocked_for(ip):
    """Restliche Sperrzeit in ganzen Sekunden, 0 = nicht gesperrt; für Retry-After"""
    return _lockout.retry_after(ip)


def note_fail(ip, log):
    _lockout.failed(ip)
    if blocked(ip):
        log(f"Anmeldung: {ip} für {LOGIN_BLOCK // 60} Min gesperrt ({LOGIN_LIMIT} Fehlversuche)")


def login(store, log, ip, user, pw, code, who=None):
    """Gibt bei Erfolg ein neues Sitzungs-Token zurück, sonst None.
    ip: Schlüssel für die Sperre (client_ip), who: Absender fürs Log."""
    who = who or ip
    a = store.load()
    if not a or blocked(ip):
        return None
    ok_user = hmac.compare_digest(user.strip().encode(), a["user"].encode())
    ok_pw = check_pw(pw, a["pw"])  # immer prüfen: gleiche Dauer, auch wenn der Name falsch ist
    with lock:
        a = store.load()  # neu lesen: zwei gleichzeitige Anmeldungen dürfen denselben Code nicht beide nutzen
        s = code_step(a["totp"], code, a.get("last", -1)) if ok_user and ok_pw else None
        if s is None:
            note_fail(ip, log)
            log(f"Anmeldung fehlgeschlagen von {who}")
            return None
        a["last"] = s
        store.save(a)
        _lockout.succeeded(ip)
        now = time.time()
        for k in [k for k, exp in _sessions.items() if exp < now]:
            del _sessions[k]
        token = secrets.token_urlsafe(32)
        _sessions[token] = now + SESSION_HOURS * 3600
    log(f"Angemeldet: {a['user']} von {who}")
    return token


def valid(token):
    if not token:
        return False
    with lock:
        exp = _sessions.get(token)
        if exp and exp < time.time():
            del _sessions[token]
            exp = None
    return bool(exp)


def logout(token):
    with lock:
        _sessions.pop(token, None)


# ------------------------------------------------------------------ QR-Code (Byte-Modus, Korrekturstufe M, Version 1–10)
# Version: (Fehlerkorrektur-Bytes je Block, [(Anzahl Blöcke, Datenbytes je Block), …])
_QR_M = {1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]), 5: (24, [(2, 43)]),
         6: (16, [(4, 27)]), 7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]), 9: (22, [(3, 36), (2, 37)]),
         10: (26, [(4, 43), (1, 44)])}
_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42],
          9: [6, 26, 46], 10: [6, 28, 50]}
_MASKS = [lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0, lambda x, y: x % 3 == 0,
          lambda x, y: (x + y) % 3 == 0, lambda x, y: (x // 3 + y // 2) % 2 == 0,
          lambda x, y: x * y % 2 + x * y % 3 == 0, lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
          lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0]


def _gf_mul(x, y):
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def rs_ecc(data, degree):
    """Reed-Solomon-Korrekturbytes über GF(256), Generator mit den Nullstellen α^0 … α^(degree-1)."""
    div, root = [0] * (degree - 1) + [1], 1
    for _ in range(degree):
        for j in range(degree):
            div[j] = _gf_mul(div[j], root)
            if j + 1 < degree:
                div[j] ^= div[j + 1]
        root = _gf_mul(root, 2)
    res = [0] * degree
    for b in data:
        f = b ^ res.pop(0)
        res.append(0)
        for i, c in enumerate(div):
            res[i] ^= _gf_mul(c, f)
    return res


def format_bits(mask):
    d = (0b00 << 3) | mask  # Korrekturstufe M = 00
    r = d
    for _ in range(10):
        r = (r << 1) ^ ((r >> 9) * 0x537)
    return ((d << 10) | r) ^ 0x5412


def version_bits(ver):
    r = ver
    for _ in range(12):
        r = (r << 1) ^ ((r >> 11) * 0x1F25)
    return (ver << 12) | r


def _codewords(data, ver):
    ecc, groups = _QR_M[ver]
    cap = sum(n * k for n, k in groups)
    bits = [0, 1, 0, 0] + [(len(data) >> i) & 1 for i in reversed(range(16 if ver >= 10 else 8))]
    for b in data:
        bits += [(b >> i) & 1 for i in reversed(range(8))]
    bits += [0] * min(4, cap * 8 - len(bits))
    bits += [0] * (-len(bits) % 8)
    cw = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    cw += [0xEC, 0x11] * ((cap - len(cw)) // 2 + 1)
    cw = cw[:cap]
    blocks, i = [], 0
    for n, k in groups:
        for _ in range(n):
            blocks.append(cw[i:i + k])
            i += k
    eccs = [rs_ecc(b, ecc) for b in blocks]
    out = [b[j] for j in range(max(map(len, blocks))) for b in blocks if j < len(b)]
    return out + [e[j] for j in range(ecc) for e in eccs]


def _penalty(m):
    n, p = len(m), 0
    for lines in (m, list(zip(*m))):
        for row in lines:
            run = 1
            for a, b in zip(row, row[1:]):
                run = run + 1 if a == b else 1
                p += 3 if run == 5 else 1 if run > 5 else 0
    p += 3 * sum(m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1] for y in range(n - 1) for x in range(n - 1))
    dark = sum(map(sum, m))
    return p + 10 * (abs(dark * 20 - n * n * 10) // (n * n))


def qr_matrix(text, mask=None):
    """QR-Code als Liste von Zeilen (1 = dunkel). Kleinste passende Version 1–10."""
    data = text.encode()
    for ver in range(1, 11):
        if 4 + (16 if ver >= 10 else 8) + 8 * len(data) <= 8 * sum(n * k for n, k in _QR_M[ver][1]):
            break
    else:
        raise ValueError("Text zu lang für den QR-Code")
    size = 17 + 4 * ver
    m = [[0] * size for _ in range(size)]
    fn = [[False] * size for _ in range(size)]

    def put(x, y, dark):
        m[y][x], fn[y][x] = int(dark), True

    for i in range(size):  # Taktlinien
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):  # Suchmuster mit Rand
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                if 0 <= cx + dx < size and 0 <= cy + dy < size:
                    put(cx + dx, cy + dy, max(abs(dx), abs(dy)) not in (2, 4))
    al = _ALIGN[ver]
    for i, cx in enumerate(al):
        for j, cy in enumerate(al):
            if (i, j) in ((0, 0), (0, len(al) - 1), (len(al) - 1, 0)):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    put(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)

    def draw_format(mk):
        f = format_bits(mk)
        b = [(f >> i) & 1 for i in range(15)]
        for i in range(6):
            put(8, i, b[i])
        put(8, 7, b[6])
        put(8, 8, b[7])
        put(7, 8, b[8])
        for i in range(9, 15):
            put(14 - i, 8, b[i])
        for i in range(8):
            put(size - 1 - i, 8, b[i])
        for i in range(8, 15):
            put(8, size - 15 + i, b[i])
        put(8, size - 8, 1)

    draw_format(0)  # reserviert die Felder; echte Bits nach der Maskenwahl
    if ver >= 7:
        v = version_bits(ver)
        for i in range(18):
            a, b = size - 11 + i % 3, i // 3
            put(a, b, (v >> i) & 1)
            put(b, a, (v >> i) & 1)

    cw, i = _codewords(data, ver), 0
    right = size - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                x = right - j
                y = size - 1 - vert if ((right + 1) & 2) == 0 else vert
                if not fn[y][x] and i < len(cw) * 8:
                    m[y][x] = (cw[i >> 3] >> (7 - (i & 7))) & 1
                    i += 1
        right -= 2

    def masked(mk):
        out = [row[:] for row in m]
        for y in range(size):
            for x in range(size):
                if not fn[y][x] and _MASKS[mk](x, y):
                    out[y][x] ^= 1
        return out

    best = mask if mask is not None else min(range(8), key=lambda mk: (draw_format(mk), _penalty(masked(mk)))[1])
    draw_format(best)
    return masked(best)


def qr_svg(text, scale=6):
    m = qr_matrix(text)
    n = len(m) + 8  # 4 Module Ruhezone ringsum
    path = "".join(f"M{x + 4},{y + 4}h1v1h-1z" for y, row in enumerate(m) for x, d in enumerate(row) if d)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" width="{n * scale}" height="{n * scale}"'
            f' shape-rendering="crispEdges" role="img" aria-label="QR-Code"><rect width="{n}" height="{n}" fill="#fff"/>'
            f'<path d="{path}" fill="#000"/></svg>')
