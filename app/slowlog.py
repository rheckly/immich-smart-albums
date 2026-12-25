"""Dauer-Log: eine Zeile, wenn eine Immich-Abfrage oder ein Aufruf der Verwaltung lange dauert.

Im Log stehen nur Methode, Weg und Dauer. Vom Weg bleiben die Wörter aus WORDS, alles andere (IDs, Codes, Schlüssel, Namen)
wird zu <id>. Suchtexte und übrige Parameter fallen weg.
"""
import time
from contextlib import contextmanager

IMMICH_SECS = 1.0
PAGE_SECS = 2.0
WORDS = frozenset((
    # Immich
    "albums assets download faces folder info libraries me metadata people scan search server shared-links statistics "
    "suggestions tags thumbnail unique-paths user users version view api-keys "
    # Verwaltung
    "about album album-folders album-photos album-views all api apply assign auth block blocked board bulk check connect "
    "contact-groups contact-import contact-smart contacts counts days defs delete expiry family gallery healthz hub internal "
    "job jobs kiosks links monitor new objects off on person person-groups persons photos preview recent recipients recreate "
    "resolve retag revoke run runs schedule search-album session settings share shares sources stats store suggest sync "
    "tag-rules test thumb unblock undo unshare uploads validfrom zip").split())
KEEP_QUERY = ("shared=true",)  # unterscheidet die zwei Albumlisten von Immich


def clean(path):
    """Weg ohne IDs, Namen und Suchtext."""
    base, _, query = str(path).partition("?")
    out = "/" + "/".join(x if x in WORDS else "<id>" for x in base.split("/") if x)
    keep = [q for q in query.split("&") if q in KEEP_QUERY]
    return out + ("?" + "&".join(keep) if keep else "")


@contextmanager
def watch(what, method, path, limit, log, clock=time.monotonic):
    """Misst den Block und schreibt eine Zeile, sobald er mindestens limit Sekunden dauert, auch nach einem Fehler."""
    t0, failed = clock(), False
    try:
        yield
    except BaseException:
        failed = True
        raise
    finally:
        secs = clock() - t0
        if secs >= limit:
            log(f"langsam: {what} {method} {clean(path)} {secs:.1f} s" + (" (Fehler)" if failed else ""))
