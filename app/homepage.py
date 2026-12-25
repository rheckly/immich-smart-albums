"""Persönliche Homepage /p/<id>/#<schlüssel> eines Kontakts (1.0.253): HTML-Vorlage, Texte, CSP und Mail.
Verhalten und Aussehen kommen aus dem Baustein (personal_page.py, hp-personal-page.js/.css), die Daten aus app.py.
Der Schlüssel kommt nur per POST herein und steht nie in Seite, Antwort oder Protokoll."""
import base64
import hashlib
import html
import json
import os
import re

import personal_page as pp

HERE = os.path.dirname(os.path.abspath(__file__))
# Dateien am öffentlichen Port unter /p/<name>; Link-IDs sind 16 hex und stossen nie damit zusammen
STATIC = {"hp-personal-page.js": "hp-personal-page.js", "hp-personal-page.css": "hp-personal-page.css",
          "homepage-make.js": "homepage-make.js", "homepage-make.css": "homepage-make.css",
          "i18n.js": "homepage-i18n.js", "profile.js": "profile.js",
          "icon.svg": "brand/icon-homepage.svg", "favicon.png": "brand/favicon-homepage.png",
          "apple-touch-icon.png": "brand/apple-touch-icon-homepage.png", "og.png": "brand/og-homepage.png"}
CTYPES = {"js": "text/javascript; charset=utf-8", "css": "text/css; charset=utf-8", "svg": "image/svg+xml", "png": "image/png"}
OWNER_MAX = 60


def owner():
    """OWNER_NAME: Name der einladenden Person in den Texten für Gäste; leer = neutrale Texte ohne Namen."""
    return " ".join(os.environ.get("OWNER_NAME", "").split())[:OWNER_MAX].strip()


def page_texts(name):
    """TEXTS für die Seite: mit Namen gilt die Fassung «<Schlüssel>.owner», sonst die neutrale."""
    out = {}
    for lang, texts in TEXTS.items():
        out[lang] = {k: v for k, v in texts.items() if not k.endswith(".owner")}
        if name:
            out[lang].update({k[:-6]: v.replace("{owner}", name) for k, v in texts.items() if k.endswith(".owner")})
    return out


MAIL_GAP, MAIL_DAY = 15 * 60, 5  # höchstens eine Mail pro 15 Minuten und fünf pro Tag und Kontakt

TEXTS = {
    "de": {
        "_locale": "de-CH", "_label": "DE",
        "first.2": "Es ist sichtbar, ob du ein geteiltes Album oder eine Einladung geöffnet hast.",
        "first.2.owner": "{owner} sieht, ob du ein geteiltes Album oder eine Einladung geöffnet hast.",
        "first.3": "Unter «Meine Daten» siehst du, was gespeichert ist, und kannst alles löschen.",
        "ph.created": "Homepage angelegt", "ph.info": "Hinweise gelesen", "ph.mail": "Link per E-Mail geschickt",
        "ph.request": "Angefragt: {title}",
        "srv.gone": "Dieser Link ist nicht (mehr) gültig.", "srv.failed": "Das hat nicht geklappt. Bitte versuch es später nochmals.",
        "srv.reqName": "Bitte schreib kurz, was du möchtest.", "srv.reqOpen": "Deine letzte Anfrage dort ist noch offen.",
        "srv.reqTitle": "Bitte gib dem Heft einen Namen.",
        "srv.reqBrand": "Dort sind gerade keine Anfragen möglich.",
        "srv.busy": "Im Moment geht das nicht. Bitte versuch es später nochmals.", "srv.pw": "Das Passwort stimmt nicht.",
    },
    "en": {
        "_locale": "en-GB", "_label": "EN",
        "first.2": "It is visible whether you opened a shared album or an invitation.",
        "first.2.owner": "{owner} can see whether you opened a shared album or an invitation.",
        "first.3": "Under “My data” you see what is stored and can delete everything.",
        "ph.created": "Homepage created", "ph.info": "Notes read", "ph.mail": "Link sent by email",
        "ph.request": "Requested: {title}",
        "srv.gone": "This link is not valid (any more).", "srv.failed": "That did not work. Please try again later.",
        "srv.reqName": "Please write briefly what you would like.", "srv.reqOpen": "Your last request there is still open.",
        "srv.reqTitle": "Please give the booklet a name.",
        "srv.reqBrand": "Requests are not possible there right now.",
        "srv.busy": "That is not possible right now. Please try again later.", "srv.pw": "The password is not correct.",
    },
}

# Grundformen, die der Baustein von der Marke erwartet
STYLE = """
:root{--bg:#f4f4f2;--card:#fff;--text:#23272b;--muted:#667;--line:#dcdcd8;--accent:#2f6f8f;--on-accent:#fff;--ok:#2e7d32;--warn:#b7791f;--err:#b42318;--shade:rgba(0,0,0,.18);color-scheme:light}
:root[data-theme=dark]{--bg:#17191b;--card:#222528;--text:#e8e8e6;--muted:#a0a4a8;--line:#3a3e42;--accent:#6db3d6;--on-accent:#111;--ok:#81c784;--warn:#f0b75a;--err:#ff8a80;--shade:rgba(0,0,0,.5);color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;font:15px/1.45 system-ui,-apple-system,Segoe UI,sans-serif;background:var(--bg);color:var(--text)}
header{display:flex;align-items:center;gap:10px;padding:10px 14px;border-bottom:1px solid var(--line);background:var(--card)}
header a{color:inherit;text-decoration:none;font-weight:600}
header .sp{flex:1}
button{font:inherit;border:1px solid var(--line);background:var(--card);color:var(--text);border-radius:8px;padding:7px 14px;cursor:pointer}
button.primary{background:var(--accent);border-color:var(--accent);color:var(--on-accent)}
.danger{color:var(--err);border-color:var(--err)}
input,select{font:inherit;padding:7px 9px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--text)}
section.box{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 14px}
.admT{flex:1;font-weight:600}.admS{margin:4px 0 0;font-size:14px;color:var(--muted)}
.st{flex:none;font-size:11px;font-weight:600;padding:1px 8px;border-radius:999px;border:1px solid var(--line);color:var(--muted);white-space:nowrap}
.st.open{border-color:var(--accent);color:var(--accent)}.st.made{border-color:var(--ok);color:var(--ok)}
.kiF{display:flex;flex-direction:column;gap:4px;margin:10px 0 0}.kiF .kiL{font-weight:600;font-size:14px}
.cardWrap{display:flex;justify-content:center;padding:28px 16px 40px}
.kCard{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:32px 28px;width:100%;max-width:400px;text-align:center;box-shadow:0 10px 40px rgba(0,0,0,.15)}
.kLogo{width:56px;height:56px;margin:0 auto 12px}
.kicker{color:var(--muted);font-size:13px;letter-spacing:.06em;text-transform:uppercase;margin:0 0 18px}
.kCard h1{font-size:22px;margin:0 0 12px;font-weight:600}.kCard .h{color:var(--muted);font-size:14px}
.go{display:block;width:100%;background:var(--accent);color:var(--on-accent);border:0;border-radius:8px;padding:11px;font-weight:600;margin:14px 0 8px}
.kFoot{margin:14px 0 0;color:var(--muted);font-size:13px}.kFoot a{color:inherit}
.kiDlg{border:1px solid var(--line);border-radius:12px;padding:0;background:var(--card);color:var(--text);max-width:420px;position:relative}
.kiDlg .dlgB{padding:18px 20px 6px}.kiDlg .dlgF{display:flex;justify-content:flex-end;gap:8px;padding:10px 16px 16px}
.kiDlg .dlgX{position:absolute;top:8px;right:8px;width:40px;height:40px;padding:0;border:0}
.tl{list-style:none;margin:8px 0 0;padding:0 0 0 14px;border-left:2px solid var(--line)}
.tl li{padding:3px 0 7px;font-size:14px;display:grid;grid-template-columns:7.5rem 1fr;gap:8px}.tl time{color:var(--muted);font-size:13px}
.hidden{display:none!important}
#toast{position:fixed;left:50%;bottom:20px;transform:translateX(-50%);padding:10px 16px;border-radius:8px;background:var(--text);color:var(--card);font-size:14px;z-index:50}
#toast.err{background:var(--err);color:#fff}
"""
THEME_JS = ("(()=>{const d=matchMedia('(prefers-color-scheme: dark)');window.applyTheme=()=>{const s=localStorage.getItem('theme');"
            "document.documentElement.dataset.theme=s==='dark'||s==='light'?s:d.matches?'dark':'light'};"
            "applyTheme();d.addEventListener('change',applyTheme)})();")
START_JS = ('HpPersonalPage.start({brand:{name:"Smart-Album",slug:"smart-album",letter:"S"},'
            'first:["first.2","first.3"],slots:{afterInvites:[HpMake.made]},views:{make:HpMake.draw},redraw:HpMake.redraw,'
            'greetRow:HpMake.greetRow,requestOpen:HpMake.requestOpen,requestAsk:HpMake.requestAsk});')
# Zählung (1.0.263): hp.js zählt beim Laden, darum hängt es die Seite erst an, wenn der Schlüssel gültig war (ui.view gesetzt).
# Umami erhält nur den festen Pfad /link/smart-album/personal-site, siehe hp-umami.js
COUNT_JS = (".then(()=>{if(!HpPersonalPage.ui.view)return;const s=document.createElement('script'),a={attrs};"
            "s.defer=true;for(const k in a)s.setAttribute(k,a[k]);document.body.appendChild(s)});")
# Ohne schliessendes head-Tag: der Proxy vor Immich setzt dort das Zählbild der Alben ein
TEMPLATE = """<!DOCTYPE html>
<html lang="{lang}">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow"><meta name="referrer" content="no-referrer">
<title>{title}</title>
<link rel="icon" type="image/svg+xml" href="/p/icon.svg?v={v}"><link rel="alternate icon" href="/p/favicon.png?v={v}">
<link rel="apple-touch-icon" href="/p/apple-touch-icon.png?v={v}">
{og}
<script>{theme}</script>
<style>{style}</style>
<link rel="stylesheet" href="/p/hp-personal-page.css?v={v}">
<link rel="stylesheet" href="/p/homepage-make.css?v={v}">
<body>
<header><a href="#" id="pgHome">{title}</a><span class="sp"></span><span id="kiLang"></span></header>
<main id="pg" aria-live="polite"></main>
<div id="toast" class="hidden" role="status"></div>
<script>{texts}</script>
<script src="/p/i18n.js?v={v}"></script>
<script src="/p/hp-personal-page.js?v={v}"></script>
<script src="/p/homepage-make.js?v={v}"></script>
{umami}<script>{start}</script>
</body>
</html>
"""


def og(lang, version, site):
    """Link-Vorschau im Messenger: für alle Kontakte gleich, ohne Namen und ohne Link-ID."""
    title, desc = (("Personal homepage", "Your personal access to your photos, events and more") if lang == "en" else
                   ("Persönliche Homepage", "Dein persönlicher Zugang zu deinen Fotos, Events und mehr"))
    img = html.escape(f"{site}/p/og.png?v={version}", quote=True)
    return (f'<meta property="og:type" content="website"><meta property="og:title" content="{title}">'
            f'<meta property="og:description" content="{desc}"><meta property="og:image" content="{img}">'
            '<meta property="og:image:width" content="1200"><meta property="og:image:height" content="630">')


def render(link_id, lang, version, img_origins=(), site="", form_origins=(), umami=None):
    """(HTML, CSP) der Homepage. Sie enthält nur ID, Pfad und Sprache; alles andere kommt nach der Prüfung des Schlüssels.
    umami: (Text von hp-umami.js, Attribute von hp.js, Herkunft) oder None = keine Zählung."""
    lang = "en" if lang == "en" else "de"
    name = owner()
    texts = "window.TEXTS=" + json.dumps(page_texts(name), ensure_ascii=False).replace("<", "\\u003c") + ";"
    start, module, origin = START_JS, "", ""
    if umami:
        module, attrs, origin = umami
        start = START_JS.rstrip(";") + COUNT_JS.replace("{attrs}", json.dumps(attrs).replace("<", "\\u003c"))
    body = TEMPLATE
    for k, v in {"lang": lang, "title": "Personal homepage" if lang == "en" else "Persönliche Homepage", "v": html.escape(version),
                 "theme": THEME_JS, "og": og(lang, version, site), "style": STYLE, "start": start, "texts": texts}.items():
        body = body.replace("{" + k + "}", v)
    body = pp.page(body, {"base": pp.own_path("", link_id), "root": "/p", "lang": lang, **({"owner": name} if name else {})})
    hashes = " ".join("'sha256-" + base64.b64encode(hashlib.sha256(s.encode()).digest()).decode() + "'"
                      for s in re.findall(r"<script>(.*?)</script>", body, re.S) + ([module] if module else []))
    body = body.replace("{umami}", f'<script data-brand="smart-album" data-path="/link/personal-site">{module}</script>\n' if module else "")
    origin = " " + origin if origin else ""
    csp = ("default-src 'none'; base-uri 'none'; form-action " + (" ".join(o for o in form_origins if o) or "'none'") + "; frame-ancestors 'none'; connect-src 'self'" + origin + "; "
           "style-src 'self' 'unsafe-inline'; img-src 'self' data: " + " ".join(o for o in img_origins if o)
           + f"; script-src 'self'{origin} {hashes}")
    return body, csp


def static(name):
    """(Bytes, Content-Type) einer Datei unter /p/, sonst None."""
    if name not in STATIC:
        return None
    with open(os.path.join(HERE, *STATIC[name].split("/")), "rb") as f:
        return f.read(), CTYPES[name.rsplit(".", 1)[1]]


def initials(first, last):
    return "".join(x.strip()[:1] for x in (first or "", last or "")).upper() or "?"


def mail_allowed(sent, now):
    """sent: Zeiten der letzten Mails → (erlaubt, bereinigte Liste der letzten 24 Stunden)."""
    sent = [t for t in sent or [] if isinstance(t, int) and t > now - 86400]
    return len(sent) < MAIL_DAY and not any(t > now - MAIL_GAP for t in sent), sent


def mail(first, url, lang):
    """(Betreff, Text) der Mail mit dem Link zur Homepage."""
    if lang == "en":
        return "Your personal homepage", (f"Hello {first}\n\nHere is the link to your personal homepage:\n{url}\n\n"
                                          "The link is only for you. Please do not forward it.\n")
    return "Deine persönliche Homepage", (f"Hallo {first}\n\nHier ist der Link zu deiner persönlichen Homepage:\n{url}\n\n"
                                          "Der Link ist nur für dich. Bitte leite ihn nicht weiter.\n")
