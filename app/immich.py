"""Kleine Hilfen für die Immich-API: Aufruf mit Schlüssel, Fehlerklasse, Protokollzeile.

Ohne Abhängigkeiten zu Smart Albums oder Events, damit beide Teile dasselbe Modul nutzen können.
"""
import json
import urllib.error
import urllib.request
from datetime import datetime


def log(msg):
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


class ImmichError(Exception):
    def __init__(self, msg, status=None):
        super().__init__(msg)
        self.status = status


def is_not_found(e):
    # Immich meldet fehlende Alben/Links mit 400 "Not found or no album.read access" bzw. "… not found"
    return isinstance(e, ImmichError) and e.status in (400, 404) and "not found" in str(e).lower()


def make_api(base_url, default_key=""):
    """Gibt api(method, path, body=None, raw=False, key=None) zurück: Aufruf von <base_url>/api<path>.
    Ohne key gilt default_key. raw=True liefert (Bytes, Content-Type) statt JSON."""
    base = base_url.rstrip("/")

    def api(method, path, body=None, raw=False, key=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(base + "/api" + path, data=data, method=method)
        req.add_header("x-api-key", key or default_key)
        req.add_header("Accept", "*/*" if raw else "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                content = r.read()
                if raw:
                    return content, r.headers.get("Content-Type", "application/octet-stream")
                return json.loads(content) if content else None
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:300]
            raise ImmichError(f"{method} {path}: HTTP {e.code} {detail}", e.code)
        except urllib.error.URLError as e:
            raise ImmichError(f"{method} {path}: {e.reason}")

    return api
