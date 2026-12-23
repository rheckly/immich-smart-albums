"""Prüfung «keine deutschen Wörter bei lang=en» (1.0.149).

Sucht in app/index.html sichtbare deutsche Texte ohne Eintrag in app/texts.en.js:
- statisches HTML (Textknoten, title, placeholder, aria-label) streng: jeder Text braucht einen Eintrag,
- JS-Strings und Vorlagen über eine Wort-Heuristik.
Ausgenommen: Hilfe-Vorlagen (eigene EN-Seiten), <code>/<pre>/<script>/<style>, translate="no", stT('de','en').
Bekannte Bruchstücke (Teile ganzer Schlüssel, Namen) stehen in tests/en_allow.txt.

Aufruf: python tests/test_en_texts.py            -> Exit 1 bei neuen Funden
        python tests/test_en_texts.py --update   -> Ausnahmeliste neu schreiben (nur nach Prüfung!)
"""
import html as H
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(HERE, "..", "app")
ALLOW = os.path.join(HERE, "en_allow.txt")


def load_en():
    js = open(os.path.join(APP, "texts.en.js"), encoding="utf-8").read()
    body = js[js.index("window.EN = {") + len("window.EN = "):]
    body = body[:body.rindex("}") + 1]
    body = re.sub(r"^\s*//.*$", "", body, flags=re.M)
    body = re.sub(r",\s*}", "}", body)
    return json.loads(body)


EN = load_en()
EXACT = {k for k in EN if not re.search(r"\{\d+\}", k)}
PATS = [re.compile("^" + "".join("([\\s\\S]+?)" if re.fullmatch(r"\{\d+\}", p) else re.escape(p)
                                  for p in re.split(r"(\{\d+\})", k)) + "$")
        for k in EN if re.search(r"\{\d+\}", k)]

GER = re.compile(r"[äöüÄÖÜ]|\b(und|der|die|das|den|dem|des|mit|nicht|kein|keine|alle|oder|ist|ein|eine|einen|wird|werden|noch"
                 r"|aus|bei|zum|zur|für|von|bis|auf|nach|neu|neue|neues|Fotos?|Personen?|Empfänger|öffnen|bearbeiten|Abgleich"
                 r"|gelöscht|geteilt|erstellen|Speichern|Abbrechen|Schliessen|Zurück|Zeitraum|Ordner|Freigabe|heute|gestern|Woche"
                 r"|Monat|Jahr|Tage|Tag|Std|Uhr|jede|jeden|Fehler|Meldung|Lauf|Läufe|anlegen|wählen|Einstellungen|Hilfe|Seite"
                 r"|Bild|Bilder|Wann|Wie|Was|Wer|Wo|Ort|Name|Datum|Jetzt|setzen|fehlt|läuft|Treffer|Auswahl|zeigen|ausblenden"
                 r"|Alben|Album)\b")
CODE = re.compile(r"[=;{}()\[\]]|=>|&&|\|\||^[#./]|https?:|^[a-z][a-zA-Z0-9]*$|^[a-z-]+:[^ ]|^--|^\.|px")


def known(s):
    s = s.strip()
    return s in EXACT or any(rx.match(s) for rx in PATS)


def scan():
    src = open(os.path.join(APP, "index.html"), encoding="utf-8").read()
    src += "\n<script>" + open(os.path.join(APP, "contacts-ui.js"), encoding="utf-8").read() + "</script>"  # Kontaktliste
    found = {}

    def add(s, where, strict=False):
        s = H.unescape(s).replace("\\n", "\n")
        if known(s):
            return
        s = re.sub(r"\s+", " ", s).strip()
        if len(s) < 2 or not re.search(r"[A-Za-zÄÖÜäöü]{2}", s):
            return
        if not strict:
            if not (GER.search(s) or (" " in s and not CODE.search(s) and re.search(r"[A-ZÄÖÜ][a-zäöü]+", s))):
                return
            if CODE.search(s) and not re.search(r"[äöüÄÖÜ]", s):
                return
        if not known(s):
            found.setdefault(s, where)

    blank = lambda m: "\n" * m.group(0).count("\n")
    # Statisches HTML ohne Hilfe-Vorlagen, Skripte, Stile, Code
    st = re.sub(r'<template id="hlPages(?:En)?">[\s\S]*?</template>', blank, src)
    st = re.sub(r"<script\b[\s\S]*?</script>|<style\b[\s\S]*?</style>|<code>[\s\S]*?</code>|<pre\b[\s\S]*?</pre>", blank, st)
    for i, ln in enumerate(st.split("\n"), 1):
        for m in re.finditer(r">([^<>{}]+)<", ln):
            add(m.group(1), f"html:{i}", True)
        for m in re.finditer(r'\b(?:title|placeholder|aria-label)="([^"]+)"', ln):
            add(m.group(1), f"attr:{i}", True)

    # JS-Strings in <script>; zweisprachige stT('de','en') zählen nicht
    q = r"'(?:[^'\\]|\\.)*'"
    for sm in re.finditer(r"<script\b[^>]*>([\s\S]*?)</script>", src):
        off = src[:sm.start(1)].count("\n")
        js = re.sub(r"stT\(\s*" + q + r"\s*,\s*" + q + r"\s*\)", "''", sm.group(1))
        for j, ln in enumerate(js.split("\n"), off + 1):
            code = re.sub(r"(^|[^:'\"`\\])//.*$", r"\1", ln)
            for m in re.finditer(r"'((?:[^'\\]|\\.)*)'|\"((?:[^\"\\]|\\.)*)\"|`((?:[^`\\]|\\.)*)`", code):
                s = next((g for g in m.groups() if g is not None), None)
                if s is None:
                    continue
                if m.group(3) is not None:  # Vorlage: Strings in ${…}, HTML-Teile, Attribute
                    for ex in re.findall(r"\$\{([^}]*)\}", s):
                        for qs in re.findall(r"'((?:[^'\\]|\\.)*)'", ex):
                            for p in re.split(r"<[^>]*>", qs):
                                add(p, f"js:{j}")
                    n = [0]

                    def rep(_):
                        n[0] += 1
                        return "{%d}" % (n[0] - 1)
                    s2 = re.sub(r"\$\{[^}]*\}", rep, s)
                    for am in re.finditer(r'\b(?:title|placeholder|aria-label)="([^"]*)"', s2):
                        add(am.group(1), f"js:{j}")
                    for p in re.split(r"<[^>]*>", s2):
                        add(p, f"js:{j}")
                elif "<" in s:
                    for p in re.split(r"<[^>]*>", s):
                        add(p, f"js:{j}")
                else:
                    add(s, f"js:{j}")
    return found


def esc(s):
    return s.replace("\\", "\\\\").replace("\n", "\\n")


def main():
    found = scan()
    if "--update" in sys.argv:
        with open(ALLOW, "w", encoding="utf-8", newline="\n") as f:
            f.write("# Bekannte Bruchstücke ohne eigenen EN-Eintrag (Teile ganzer Schlüssel, Namen, Beispiele).\n"
                    "# Neu schreiben: python tests/test_en_texts.py --update (erst prüfen, dass nichts Echtes dabei ist)\n")
            for s in sorted(found):
                f.write(esc(s) + "\n")
        print(f"en_allow.txt: {len(found)} Einträge")
        return 0
    allow = set()
    if os.path.isfile(ALLOW):
        allow = {l.rstrip("\n") for l in open(ALLOW, encoding="utf-8") if l.strip() and not l.startswith("#")}
    new = {s: w for s, w in found.items() if esc(s) not in allow}
    for s, w in sorted(new.items(), key=lambda x: (x[1].split(":")[0], int(x[1].split(":")[1]))):
        print(f"FEHLT EN  {w}  {s[:150]}")
    print(f"{'OK' if not new else 'FEHLER'}: {len(new)} deutsche Texte ohne EN-Eintrag ({len(found)} Funde, {len(allow)} erlaubt)")
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main())
