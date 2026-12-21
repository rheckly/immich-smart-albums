// Sprache der Verwaltung (Deutsch | English), Wahl im Profil-Menü (Familienregel, Entscheid 20).
// Gespeichert in localStorage "lang" und im Cookie "lang" (für die Anmeldeseite des Servers); ohne Wahl die Sprache des Browsers.
// Die Seite ist deutsch geschrieben. Übersetzt wird wie bei gettext über den deutschen Text als Schlüssel (EN in texts.en.js):
// - Textknoten und die Attribute placeholder, title, aria-label, beim Laden und laufend für alles, was die Seite neu zeichnet
//   (MutationObserver). Elemente mit translate="no" (Namen, Adressen, Logs) bleiben, wie sie sind.
// - Muster mit {0}, {1} … für Texte mit Zahlen oder Namen; die eingesetzten Teile werden wiederum übersetzt
//   (so wird auch «Fehler: <Meldung des Servers>» ganz englisch).
// - T(text) für alles ausserhalb des DOM; alert, confirm und prompt laufen von selbst durch T.
// Sprachwechsel lädt die Seite neu, damit alles in einem Zug in der neuen Sprache steht.
const LANGS = ["de", "en"];
let lang = (() => {
  try { const l = localStorage.getItem("lang"); if (LANGS.includes(l)) return l; } catch (e) { /* ohne Speicher: Browser */ }
  return (navigator.language || "").toLowerCase().startsWith("de") ? "de" : "en";
})();
document.documentElement.lang = lang;
const LOC = lang === "de" ? "de-CH" : "en-GB";
// Texte mit Schlüssel, nur für profile.js
const TEXTS = {
  de: { "lang.de": "Deutsch", "lang.en": "English", "lang.label": "Sprache", "profile.light": "Hell", "profile.dark": "Dunkel",
    "profile.appearance": "Darstellung", "profile.menu": "Profil und Einstellungen", "profile.settings": "Einstellungen",
    "profile.signedInAs": "Angemeldet als {user}", "auth.logout": "Abmelden" },
  en: { "lang.de": "Deutsch", "lang.en": "English", "lang.label": "Language", "profile.light": "Light", "profile.dark": "Dark",
    "profile.appearance": "Appearance", "profile.menu": "Profile and settings", "profile.settings": "Settings",
    "profile.signedInAs": "Signed in as {user}", "auth.logout": "Sign out" },
};
function t(key, vars) {
  let s = (TEXTS[lang] && TEXTS[lang][key]) || TEXTS.de[key] || key;
  for (const [k, v] of Object.entries(vars || {})) s = s.split(`{${k}}`).join(v);
  return s;
}
function setLang(l) {
  if (!LANGS.includes(l) || l === lang) return;
  try { localStorage.setItem("lang", l); } catch (e) { /* nur Cookie */ }
  document.cookie = `lang=${l}; path=/; max-age=31536000; SameSite=Lax`;
  location.reload();
}
function onLang() { /* Sprachwechsel lädt neu, nichts nachzuzeichnen */ }

// ---- Einzahl im Englischen (Globales Design 1.0.151): «1 <Mehrzahl>» wird zur Einzahl, auch in Bereichen mit eigenen Texten
// (data-en-one, z. B. Statistik 1.0.152), die sonst nicht übersetzt werden
const ONE = { folders: "folder", libraries: "library", albums: "album", photos: "photo", videos: "video", recipients: "recipient",
  links: "link", suggestions: "suggestion", people: "person", tags: "tag", errors: "error", views: "view",
  days: "day", works: "work", likes: "like" };
const reOne = new RegExp(`(^|[^\\d.,'’])1 (${Object.keys(ONE).join("|")})\\b`, "g");
const one = s => s.replace(reOne, (_, a, w) => `${a}1 ${ONE[w]}`);

// ---- Übersetzen über den deutschen Text
const T = (() => {
  if (lang === "de") return s => s;
  const dict = window.EN || {}, exact = new Map(), pats = [], cache = new Map();
  const reEsc = s => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  for (const [de, en] of Object.entries(dict)) {
    if (/\{\d+\}/.test(de)) {
      const order = [];
      const src = de.split(/(\{\d+\})/).map(p => { const m = /^\{(\d+)\}$/.exec(p); if (m) { order.push(+m[1]); return "([\\s\\S]+?)"; } return reEsc(p); }).join("");
      pats.push({ re: new RegExp(`^${src}$`), order, en, fixed: de.replace(/\{\d+\}/g, "").length });
    } else exact.set(de, en);
  }
  pats.sort((a, b) => b.fixed - a.fixed);  // längster fester Text zuerst: genauere Muster gewinnen
  function tr(s) {
    if (!s || !/[A-Za-zÄÖÜäöü]/.test(s)) return s;
    const hit = cache.get(s);
    if (hit !== undefined) return hit;
    const m = /^(\s*)([\s\S]*?)(\s*)$/.exec(s), core = m[2];
    let out = exact.get(core);
    if (out === undefined) {
      for (const p of pats) {
        const r = p.re.exec(core);
        if (!r) continue;
        // kurze Muster («{0} von {1}», «{0} Fotos») nur mit Zahlen oder bekannten Begriffen, sonst träfen sie Namen der Nutzer
        if (p.fixed < 8 && r.slice(1).some(x => !/\d/.test(x) && !exact.has(x.trim()))) continue;
        const parts = [];
        p.order.forEach((n, i) => { parts[n] = tr(r[i + 1]); });
        out = p.en.replace(/\{(\d+)\}/g, (_, n) => parts[+n] ?? "");
        break;
      }
    }
    // Einzahl (Globales Design 1.0.151): «Ordner», «Empfänger» usw. sind im Deutschen in Ein- und Mehrzahl gleich
    // oder kommen als Muster «{0} …» – darum jede «1 <Mehrzahl>» im englischen Text in die Einzahl setzen
    const res = out === undefined ? s : m[1] + one(out) + m[3];
    if (cache.size > 20000) cache.clear();
    cache.set(s, res);
    return res;
  }
  return tr;
})();

if (lang !== "de") {
  const SKIP = new Set(["SCRIPT", "STYLE", "TEXTAREA", "CODE", "PRE"]);
  const ATTRS = ["placeholder", "title", "aria-label"];
  const keep = el => !el || el.closest('[translate="no"]') || SKIP.has(el.tagName);
  const oneEl = el => el && el.closest("[data-en-one]");
  function oneNode(n) {  // nur Einzahl, für data-en-one (eigene Texte, sonst translate="no")
    const fix = x => { const v = one(x.nodeValue); if (v !== x.nodeValue) x.nodeValue = v; };
    const fixT = el => { const v = el.getAttribute("title"); if (v) { const e = one(v); if (e !== v) el.setAttribute("title", e); } };
    if (n.nodeType === 3) return fix(n);
    fixT(n);
    const w = document.createTreeWalker(n, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
    for (let x = w.nextNode(); x; x = w.nextNode()) if (x.nodeType === 3) fix(x); else fixT(x);
  }
  function trNode(n) {
    if (n.nodeType === 3) {
      if (keep(n.parentElement)) { if (oneEl(n.parentElement)) oneNode(n); return; }
      const v = T(n.nodeValue);
      if (v !== n.nodeValue) n.nodeValue = v;
      return;
    }
    if (n.nodeType !== 1) return;
    if (keep(n)) { if (oneEl(n)) oneNode(n); return; }
    trAttrs(n);
    const w = document.createTreeWalker(n, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
      acceptNode: x => (x.nodeType === 1 && (SKIP.has(x.tagName) || x.getAttribute("translate") === "no")) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT });
    for (let x = w.nextNode(); x; x = w.nextNode()) {
      if (x.nodeType === 3) { const v = T(x.nodeValue); if (v !== x.nodeValue) x.nodeValue = v; }
      else trAttrs(x);
    }
  }
  function trAttrs(el) {
    for (const a of ATTRS) { const v = el.getAttribute(a); if (v) { const e = T(v); if (e !== v) el.setAttribute(a, e); } }
    if (el.tagName === "OPTION" || (el.tagName === "INPUT" && (el.type === "button" || el.type === "submit"))) {
      if (el.tagName === "INPUT") { const e = T(el.value); if (e !== el.value) el.value = e; }
    }
  }
  const start = () => {
    document.title = T(document.title);
    trNode(document.body);
    new MutationObserver(list => {
      for (const m of list) {
        if (m.type === "childList") m.addedNodes.forEach(trNode);
        else if (m.type === "characterData") trNode(m.target);
        else if (m.type === "attributes") { if (!keep(m.target)) trAttrs(m.target); else if (oneEl(m.target)) oneNode(m.target); }
      }
    }).observe(document.body, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ATTRS });
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
  const A = window.alert.bind(window), C = window.confirm.bind(window), P = window.prompt.bind(window);
  window.alert = m => A(T(String(m ?? "")));
  window.confirm = m => C(T(String(m ?? "")));
  window.prompt = (m, d) => P(T(String(m ?? "")), d);
}
