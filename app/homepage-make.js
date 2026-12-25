// «Etwas daraus machen» auf der persönlichen Homepage: Fotos aus geteilten Alben wählen und an Puzzle oder Collage übergeben
// oder als Rätselheft anfragen. Eigene Datei von Smart-Album, hängt sich über slots, views, redraw, greetRow, requestOpen und requestAsk in hp-personal-page.js ein.
//   view.make: ["puzzle", "collage", "fold-image"]   (nur was gerade geht)
//   view.made: [{brand, title, url, until, thumb}]   («Von dir erstellt»)
"use strict";
(function () {
  const RULES = { puzzle: { k: "Puzzle", min: 1, max: 1, icon: "🧩" }, collage: { k: "Collage", min: 2, max: 20, icon: "▦" },
    "fold-image": { k: "Fold", min: 1, max: 24, icon: "✎" } };
  const DEFAULTS = {
    de: {
      "pp.make": "Etwas daraus machen", "pp.makeT": "Was möchtest du machen?", "pp.makeS": "Danach wählst du die Fotos aus deinen Alben.",
      "pp.mkPuzzle": "Puzzle", "pp.mkPuzzleS": "1 Foto · zum Weiterschicken", "pp.mkCollage": "Collage", "pp.mkCollageS": "2 bis 20 Fotos · zum Weiterschicken",
      "pp.mkFold": "Rätselheft", "pp.mkFoldS": "1 bis 24 Fotos · wird zuerst geprüft", "pp.mkFoldS.owner": "1 bis 24 Fotos · {owner} sagt zuerst Ja",
      "pp.greetFromAlbum": "Foto aus deinen Alben", "pp.greetFromAlbums": "Fotos aus deinen Alben",
      "pk.titlePuzzle": "Puzzle machen", "pk.titleCollage": "Collage machen", "pk.titleFold": "Rätselheft anfragen",
      "pk.subPuzzle": "Wähle ein Foto aus deinen Alben.", "pk.subCollage": "Wähle 2 bis 20 Fotos aus deinen Alben.", "pk.subFold": "Wähle 1 bis 24 Fotos aus deinen Alben.",
      "pk.album": "Album", "pk.pwTag": "mit Passwort", "pk.keep": "Deine Auswahl bleibt, wenn du das Album wechselst.", "pk.noVideo": "Videos werden nicht angezeigt.",
      "pk.nonePuzzle": "Wähle ein Foto.", "pk.noneCollage": "Noch nichts gewählt · mindestens 2", "pk.noneFold": "Noch nichts gewählt",
      "pk.countPuzzle": "1 Foto gewählt", "pk.countN": "{n} von höchstens {max} gewählt", "pk.min": " · mindestens 2",
      "pk.goPuzzle": "Puzzle machen", "pk.goCollage": "Collage machen", "pk.goFold": "Weiter",
      "pk.limit": "Das sind {max} Fotos, mehr geht nicht. Nimm eines weg, um ein anderes zu wählen.",
      "pk.pw": "Dieses Album ist mit einem Passwort geschützt.", "pk.pwL": "Passwort", "pk.pwBtn": "Öffnen",
      "pk.empty": "In diesem Album gibt es keine Fotos zum Auswählen.", "pk.emptyS": "Videos lassen sich nicht verwenden. Wähle ein anderes Album.",
      "pk.photo": "Foto {n}",
      "pw.puzzle": "Dein Foto wird übertragen …", "pw.puzzleS": "Gleich öffnet sich das Puzzle.",
      "pw.collage": "Deine Fotos werden übertragen …", "pw.collageS": "Gleich öffnet sich die Collage.",
      "pw.count": "{n} von {total} übertragen", "pw.late": "Es dauert etwas länger, bitte den Tab offen lassen.",
      "rq.title": "Rätselheft anfragen", "rq.count": { one: "{n} Foto gewählt", other: "{n} Fotos gewählt" }, "rq.change": "Ändern",
      "rq.name": "Wie soll das Heft heissen? (Pflichtfeld)", "rq.nameNeed": "Bitte gib dem Heft einen Namen.", "rq.wish": "Dein Wunsch (freiwillig)", "rq.wish.owner": "Wunsch an {owner} (freiwillig)",
      "rq.info": "Deine Anfrage wird zuerst geprüft. Erst nach einem Ja entsteht das Rätselheft mit deinen Fotos. Du findest es dann hier unter «Rätsel».",
      "rq.info.owner": "{owner} schaut deine Anfrage an. Erst nach einem Ja entsteht das Rätselheft mit deinen Fotos. Du findest es dann hier unter «Rätsel».",
      "rq.send": "Anfrage senden", "rq.sentT": "Anfrage gesendet",
      "rq.sentS": "Sie wird jetzt geprüft. Bei einem Ja findest du das Rätselheft hier unter «Rätsel». Bei einem Nein oder nach 30 Tagen ohne Antwort wird deine Auswahl gelöscht.",
      "rq.sentS.owner": "{owner} schaut sie an. Bei einem Ja findest du das Rätselheft hier unter «Rätsel». Bei einem Nein oder nach 30 Tagen ohne Antwort wird deine Auswahl gelöscht.",
      "rq.home": "Zur Homepage", "rq.asked": { one: "✓ angefragt: {title} · {n} Foto", other: "✓ angefragt: {title} · {n} Fotos" },
      "pp.made": "Von dir erstellt",
    },
    en: {
      "pp.make": "Make something", "pp.makeT": "What would you like to make?", "pp.makeS": "Then you pick the photos from your albums.",
      "pp.mkPuzzle": "Puzzle", "pp.mkPuzzleS": "1 photo · to send on", "pp.mkCollage": "Collage", "pp.mkCollageS": "2 to 20 photos · to send on",
      "pp.mkFold": "Puzzle booklet", "pp.mkFoldS": "1 to 24 photos · is checked first", "pp.mkFoldS.owner": "1 to 24 photos · {owner} says yes first",
      "pp.greetFromAlbum": "Photo from your albums", "pp.greetFromAlbums": "Photos from your albums",
      "pk.titlePuzzle": "Make a puzzle", "pk.titleCollage": "Make a collage", "pk.titleFold": "Request a puzzle booklet",
      "pk.subPuzzle": "Pick one photo from your albums.", "pk.subCollage": "Pick 2 to 20 photos from your albums.", "pk.subFold": "Pick 1 to 24 photos from your albums.",
      "pk.album": "Album", "pk.pwTag": "with password", "pk.keep": "Your selection stays when you switch albums.", "pk.noVideo": "Videos are not shown.",
      "pk.nonePuzzle": "Pick a photo.", "pk.noneCollage": "Nothing picked yet · at least 2", "pk.noneFold": "Nothing picked yet",
      "pk.countPuzzle": "1 photo picked", "pk.countN": "{n} of at most {max} picked", "pk.min": " · at least 2",
      "pk.goPuzzle": "Make puzzle", "pk.goCollage": "Make collage", "pk.goFold": "Continue",
      "pk.limit": "That is {max} photos, no more fit. Remove one to pick another.",
      "pk.pw": "This album is protected with a password.", "pk.pwL": "Password", "pk.pwBtn": "Open",
      "pk.empty": "There are no photos to pick in this album.", "pk.emptyS": "Videos cannot be used. Pick another album.",
      "pk.photo": "Photo {n}",
      "pw.puzzle": "Your photo is being transferred …", "pw.puzzleS": "The puzzle will open in a moment.",
      "pw.collage": "Your photos are being transferred …", "pw.collageS": "The collage will open in a moment.",
      "pw.count": "{n} of {total} transferred", "pw.late": "This is taking a little longer, please keep this tab open.",
      "rq.title": "Request a puzzle booklet", "rq.count": { one: "{n} photo picked", other: "{n} photos picked" }, "rq.change": "Change",
      "rq.name": "What should the booklet be called? (required)", "rq.nameNeed": "Please give the booklet a name.", "rq.wish": "Your message (optional)", "rq.wish.owner": "Message to {owner} (optional)",
      "rq.info": "Your request is checked first. The puzzle booklet is made with your photos only after a yes. You will then find it here under “Fold puzzles”.",
      "rq.info.owner": "{owner} looks at your request. The puzzle booklet is made with your photos only after a yes. You will then find it here under “Fold puzzles”.",
      "rq.send": "Send request", "rq.sentT": "Request sent",
      "rq.sentS": "It is being checked now. After a yes, you will find the puzzle booklet here under “Fold puzzles”. After a no, or after 30 days without an answer, your selection is deleted.",
      "rq.sentS.owner": "{owner} will look at it. After a yes, you will find the puzzle booklet here under “Fold puzzles”. After a no, or after 30 days without an answer, your selection is deleted.",
      "rq.home": "To the homepage", "rq.asked": { one: "✓ requested: {title} · {n} photo", other: "✓ requested: {title} · {n} photos" },
      "pp.made": "Made by you",
    },
  };
  const T = window.TEXTS || (window.TEXTS = {});
  for (const [lg, texts] of Object.entries(DEFAULTS)) {
    T[lg] = T[lg] || {};
    for (const [k, v] of Object.entries(texts)) if (T[lg][k] === undefined) T[lg][k] = v;
  }

  // Name der einladenden Person (OWNER_NAME, window.PERSON.owner); ohne Namen gilt der neutrale Text
  const owner = (window.PERSON || {}).owner || "";
  const to = k => owner ? t(k + ".owner", { owner }) : t(k);

  let ui = null, el = null;
  let brand = "", sel = new Map(), albums = null, locked = false, slug = "", away = false, turn = 0;
  let thumbs = new Map(), form = { name: "", wish: "" };
  const $ = id => document.getElementById(id);
  const make = () => (ui.view.make || []).filter(b => RULES[b]);
  const key = k => k + RULES[brand].k;
  const err = e => ui.toast(e.message, true);

  function open(b) {
    brand = b; sel = new Map(); thumbs = new Map(); albums = null; slug = ""; form = { name: "", wish: "" };
    ui.show("make"); scrollTo(0, 0);
  }
  function home() { brand = ""; ui.show("main"); scrollTo(0, 0); }

  // Dialog «Was möchtest du machen?»: am Computer in der Mitte, am Handy von unten
  function choose() {
    const d = el("dialog", { class: "kiDlg mkDlg", "aria-label": t("pp.makeT") });
    d.append(el("button", { type: "button", class: "x dlgX", text: "×", "aria-label": t("pp.close"), onclick: () => d.close() }),
      el("div", { class: "dlgB" }, el("h3", { text: t("pp.makeT") }), el("p", { class: "h", text: t("pp.makeS") }),
        make().map(b => el("button", { type: "button", class: "mkOpt", onclick: () => { d.close(); open(b); } },
          el("span", { class: "mkIc", "aria-hidden": "true", text: RULES[b].icon }),
          el("span", { class: "mkTx" }, el("b", { text: t("pp.mk" + RULES[b].k) }), el("small", { text: (b === "fold-image" ? to : t)("pp.mk" + RULES[b].k + "S") })),
          el("span", { class: "mkCh", "aria-hidden": "true", text: "›" })))));
    d.addEventListener("click", e => { if (e.target === d) d.close(); });
    d.addEventListener("close", () => d.remove());
    document.body.append(d); d.showModal();
  }

  // ---------------------------------------------------------------- Startseite
  // «Von dir erstellt»: die ganze Kachel ist der Link, neuer Tab, kein Knopf
  let allMade = false;
  function made(view, u) {
    ui = u; el = u.el;
    const all = view.made || [];
    if (!all.length) return null;
    const cut = all.length > 4 && !allMade;
    const until = m => { const [y, mo, d] = String(m.until || "").split("-").map(Number); return y ? new Date(y, mo - 1, d) : null; };
    const tiles = (cut ? all.slice(0, 3) : all).map(m => el("a", { class: "pTile pLink", href: m.url, target: "_blank", rel: "noopener noreferrer" },
      el("span", { class: "pImg", "aria-hidden": "true" }, m.thumb ? el("img", { src: m.thumb, alt: "", loading: "lazy", onerror: e => e.target.remove() }) : null),
      el("span", { class: "pTt", text: m.title }),
      el("span", { class: "pTs", text: t("pp.mk" + (RULES[m.brand] || RULES.puzzle).k)
        + (until(m) ? " · " + t("pp.until", { d: fmtDate(until(m), { day: "2-digit", month: "2-digit", year: "numeric" }) }) : "") })));
    if (cut) {
      tiles.push(el("button", { type: "button", class: "pTile pMore", "aria-expanded": "false", onclick: () => { allMade = true; ui.redraw(); } },
        el("span", { class: "pMoreT", text: t("pp.more") }), el("span", { class: "pTs", text: t("pp.moreN", { n: all.length - 3 }) })));
    }
    return el("section", { class: "box pBox", "data-kind": "made" },
      el("div", { class: "pHead" }, el("h2", { class: "admT" }, t("pp.made"), " ", el("span", { class: "pN", text: "(" + all.length + ")" })),
        all.length > 4 && allMade ? el("a", { href: "#", class: "pLess", text: t("pp.less"), onclick: e => { e.preventDefault(); allMade = false; ui.redraw(); } }) : null),
      el("div", { class: "pTiles" }, tiles));
  }
  // Knopf im Kasten «Foto-Alben», nach jedem Zeichnen der Startseite
  const albumBox = () => $("pg").querySelector('.pBox[data-kind="album"] .pHead') || $("pg").querySelector('.pBox[data-kind="album-locked"]');
  function redraw(u) {
    ui = u; el = u.el;
    const box = albumBox();
    if (box && make().length) box.append(el("button", { type: "button", class: "gBtn small mkBtn", text: t("pp.make"), onclick: choose }));
  }
  // Rechte Spalte: zweiter Weg pro Gruss («Foto aus deinen Alben») und die Zeile einer offenen Rätselheft-Anfrage
  const canPick = (b, view) => {
    const a = view.albums || {};
    return !!RULES[b] && (view.make || []).includes(b) && !!(a.locked || (a.items || []).length);
  };
  function greetRow(x, view, u) {
    ui = u; el = u.el;
    if (!canPick(x.brand, view)) return null;
    return [el("button", { type: "button", class: "gBtn small", text: t(RULES[x.brand].max > 1 ? "pp.greetFromAlbums" : "pp.greetFromAlbum"), onclick: () => open(x.brand) })];
  }
  // «Anfragen»: gleicher Weg wie «Etwas daraus machen». Ohne Alben oder Fotoübergabe bleibt das Textformular des Bausteins.
  function requestAsk(row, view, u) {
    if (!canPick(row.brand, view)) return false;
    ui = u; el = u.el;
    open(row.brand);
    return true;
  }
  function requestOpen(row) {
    const o = row.open || {};
    return o.count ? t("rq.asked", { title: o.title || t("pp.mkFold"), n: o.count }) : null;
  }

  // ---------------------------------------------------------------- Fotoauswahl
  function top(title, sub, back) {
    return [el("p", { class: "mkBack" }, el("a", { href: "#", class: "back", text: "‹ " + t("pp.back"), onclick: e => { e.preventDefault(); back(); } })),
      el("h1", { class: "gHi", text: title }), sub ? el("p", { class: "gNote", text: sub }) : null];
  }
  async function load() {
    const r = await ui.api("make");
    albums = r.albums || []; locked = !!r.locked;
    if (!albums.some(a => a.slug === slug)) slug = (albums.find(a => !a.locked) || albums[0] || {}).slug || "";   // Start ohne Passwort, wenn es eines gibt
  }
  function pwForm(album) {
    const pw = el("input", { type: "password", autocomplete: "off", maxlength: 200, "aria-label": t("pk.pwL"), placeholder: t("pk.pwL") });
    const bad = el("p", { class: "mkErr", role: "alert" });
    const ok = el("button", { type: "submit", class: "gBtn primary", text: t("pk.pwBtn") });
    return el("form", { class: "mkPw", onsubmit: async e => {
      e.preventDefault(); ok.disabled = true; bad.textContent = "";
      try { await ui.api("make/unlock", "POST", { album, pw: pw.value }); await load(); ui.redraw(); }
      catch (x) { bad.textContent = x.message; ok.disabled = false; pw.select(); }
    } }, el("p", { text: album ? t("pk.pw") : t("pp.lockedText") }), el("div", { class: "mkRow" }, pw, ok), bad);
  }
  async function draw(_view, u) {
    ui = u; el = u.el;
    const mine = ++turn;
    if (!brand) return home();
    const page = (...kids) => $("pg").replaceChildren(el("div", { class: "hpWrap mkPage" }, top(t(key("pk.title")), t(key("pk.sub")), home), kids));
    if (!albums) {
      page();
      try { await load(); } catch (e) { if (mine === turn) { err(e); home(); } return; }
      if (mine !== turn) return;
    }
    if (locked) return page(pwForm(""));
    if (!albums.length) return page(el("div", { class: "mkEmpty" }, el("p", { text: t("pp.empty") })));
    const rule = RULES[brand], cur = albums.find(a => a.slug === slug);
    const pick = el("select", { onchange: e => { slug = e.target.value; ui.redraw(); } },
      albums.map(a => el("option", { value: a.slug, selected: a.slug === slug, text: a.name + (a.locked ? " · " + t("pk.pwTag") : "") })));
    const head = el("div", { class: "mkTop" }, el("label", { class: "mkRow" }, el("span", { text: t("pk.album") }), pick),
      el("span", { class: "gNote", text: (rule.max > 1 && albums.length > 1 ? t("pk.keep") + " " : "") + t("pk.noVideo") }));
    const limit = el("p", { class: "warnbox hidden", role: "status", text: t("pk.limit", { max: rule.max }) });
    const grid = el("div", { class: "mkGrid" }), end = el("div", { class: "mkEnd" });
    const count = el("span", { class: "mkCnt", role: "status" });
    const go = el("button", { type: "button", class: "gBtn primary", text: t(key("pk.go")), onclick: next });
    const buttons = new Map();
    const paint = () => {
      const n = sel.size, full = rule.max > 1 && n >= rule.max;
      count.textContent = !n ? t(key("pk.none")) : rule.max === 1 ? t("pk.countPuzzle") : t("pk.countN", { n, max: rule.max }) + (n < rule.min ? t("pk.min") : "");
      go.disabled = n < rule.min;
      limit.classList.toggle("hidden", !full);
      for (const [id, b] of buttons) {
        const on = sel.has(id);
        b.classList.toggle("on", on); b.setAttribute("aria-pressed", String(on)); b.disabled = full && !on;
      }
    };
    const toggle = id => {
      if (sel.has(id)) sel.delete(id);
      else { if (rule.max === 1) sel.clear(); if (sel.size < rule.max) sel.set(id, slug); }
      paint();
    };
    page(head, limit, cur.locked ? pwForm(cur.slug) : [grid, end], el("div", { class: "mkBar" }, count, go));
    paint();
    if (cur.locked) return;
    let cursor = "", busy = false, done = false;
    const more = async () => {
      if (busy || done || mine !== turn) return;
      busy = true;
      try {
        const r = await ui.api("make/photos?album=" + encodeURIComponent(cur.slug) + (cursor ? "&cursor=" + encodeURIComponent(cursor) : ""));
        if (mine !== turn) return;
        for (const it of r.items) {
          if (buttons.has(it.id)) continue;
          const b = el("button", { type: "button", class: "mkPh", "aria-label": t("pk.photo", { n: buttons.size + 1 }), onclick: () => toggle(it.id) },
            el("img", { src: ui.P.base + it.thumb, alt: "", loading: "lazy" }), el("span", { class: "mkCk", "aria-hidden": "true", text: "✓" }));
          thumbs.set(it.id, ui.P.base + it.thumb); buttons.set(it.id, b); grid.append(b);
        }
        cursor = r.next || ""; done = !cursor;
        if (done) { watch.disconnect(); if (!buttons.size) end.replaceChildren(el("div", { class: "mkEmpty" }, el("p", { text: t("pk.empty") }), el("p", { class: "gNote", text: t("pk.emptyS") }))); }
        paint();
      } catch (e) { done = true; if (mine === turn) err(e); }
      busy = false;
      if (!done && end.getBoundingClientRect().top < innerHeight + 600) more();
    };
    const watch = new IntersectionObserver(es => { if (es.some(e => e.isIntersecting)) more(); }, { rootMargin: "600px" });
    watch.observe(end);

    // Warteseite im neuen Tab. Sie bleibt nach dem Absenden stehen, bis der Kiosk antwortet. Den späten Hinweis zeigt CSS, damit er
    // auch kommt, wenn der Browser diese Seite im Hintergrund anhält. Rückgabe: Anzeige «n von total übertragen», bei einem Foto nur der Balken.
    function waitPage(doc) {
      const css = getComputedStyle(document.documentElement), c = n => css.getPropertyValue(n).trim();
      const add = (to, tag, cls, text) => {
        const x = doc.createElement(tag);
        if (cls) x.className = cls;
        if (text) x.textContent = text;
        to.append(x);
        return x;
      };
      doc.documentElement.lang = lang;
      doc.title = t("pw." + brand);
      const vp = add(doc.head, "meta");
      vp.name = "viewport"; vp.content = "width=device-width,initial-scale=1";
      add(doc.head, "style", "", `:root{color-scheme:${css.colorScheme || "normal"}}
body{margin:0;min-height:100vh;min-height:100dvh;display:grid;place-items:center;background:${c("--bg") || c("--card")};color:${c("--text")};font:16px/1.5 system-ui,sans-serif}
main{box-sizing:border-box;width:100%;max-width:420px;padding:24px;text-align:center}
.ph{display:flex;flex-wrap:wrap;justify-content:center;gap:6px;margin:0 0 20px}
.ph img{width:56px;height:56px;border-radius:6px;object-fit:cover;background:${c("--line")}}
.ph.one img{width:min(220px,60vw);height:min(220px,60vw);border-radius:12px}
.bar{height:4px;border-radius:2px;overflow:hidden;background:${c("--line")}}
.bar i{display:block;width:35%;height:100%;border-radius:2px;background:${c("--accent")};animation:run 1.4s ease-in-out infinite}
.bar.real i{width:0;animation:none;transition:width .4s}.n{margin:10px 0 0;color:${c("--text")};font-variant-numeric:tabular-nums}
h1{margin:18px 0 4px;font-size:19px;font-weight:600}p{margin:0;color:${c("--muted")}}
.late{margin-top:14px;visibility:hidden;animation:late 0s 10s forwards}
@keyframes run{from{transform:translateX(-100%)}to{transform:translateX(290%)}}@keyframes late{to{visibility:visible}}
@media (prefers-reduced-motion:reduce){.bar:not(.real) i{width:100%;animation:pulse 2s infinite alternate}.bar.real i{transition:none}@keyframes pulse{to{opacity:.4}}}`);
      const main = add(doc.body, "main"), ph = add(main, "div", sel.size === 1 ? "ph one" : "ph");
      for (const id of sel.keys()) {
        const img = add(ph, "img");
        img.alt = "";
        if (thumbs.get(id)) img.src = new URL(thumbs.get(id), location.href).href;
      }
      const bar = add(main, "div", "bar"), fill = add(bar, "i"), total = sel.size;
      const num = total > 1 && add(main, "p", "n", t("pw.count", { n: 0, total }));
      bar.setAttribute("role", "progressbar"); bar.setAttribute("aria-label", t("pw." + brand));
      const say = add(main, "div");
      say.setAttribute("role", "status");
      add(say, "h1", "", t("pw." + brand));
      add(say, "p", "", t("pw." + brand + "S"));
      add(say, "p", "late", t("pw.late"));
      return n => {
        if (!num || !n) return;
        num.textContent = t("pw.count", { n, total });
        bar.classList.add("real"); fill.style.width = 100 * n / total + "%";
        for (const [k, v] of [["min", 0], ["max", total], ["now", n]]) bar.setAttribute("aria-value" + k, v);
      };
    }

    // Fortschritt holen, bis der Kiosk den Tab übernimmt. Die Uhr des neuen Tabs läuft weiter, die dieser Seite bremst der Browser im Hintergrund.
    function follow(tab, doc, track, show, api) {
      const step = async () => {
        try {
          if (tab.closed || tab.document !== doc) return;
          const p = await api("make/progress/" + track);
          show(p.done);
          if (p.done < p.total) tab.setTimeout(step, 700);
        } catch { /* Tab gehört jetzt dem Kiosk, oder es gibt keine Angabe: Der Balken läuft weiter */ }
      };
      step();
    }

    async function next() {
      if (brand === "fold-image") return ask(go);
      go.disabled = true;
      // Der Tab muss schon beim Klick aufgehen, sonst blockt ihn der Browser. Er erbt die Regeln dieser Seite (CSP, kein Referrer).
      const tab = window.open("", "_blank");
      const show = tab && waitPage(tab.document);
      if (tab) tab.opener = null;
      try {
        const r = await ui.api("make/start", "POST", { brand, photos: [...sel].map(([id, s]) => [s, id]), lang });
        const doc = tab && !tab.closed ? tab.document : document;
        const f = doc.createElement("form"), i = doc.createElement("input");
        f.method = "POST"; f.action = r.action; i.type = "hidden"; i.name = "ticket"; i.value = r.ticket;
        f.append(i); doc.body.append(f); away = true; f.submit(); f.remove();
        if (doc !== document && sel.size > 1) follow(tab, doc, r.track, show, ui.api);
        home();
      } catch (e) { if (tab) tab.close(); go.disabled = false; err(e); }
    }
  }

  // ---------------------------------------------------------------- Rätselheft anfragen (Blade über der Auswahl)
  function ask(trigger) {
    let sent = false;
    const need = el("p", { class: "err", id: "rqTitleErr", hidden: true, text: t("rq.nameNeed") });
    const mark = bad => {
      need.hidden = !bad;
      if (bad) { nm.setAttribute("aria-invalid", "true"); nm.setAttribute("aria-describedby", "rqTitleErr"); }
      else { nm.removeAttribute("aria-invalid"); nm.removeAttribute("aria-describedby"); }
    };
    const nm = el("input", { id: "rqTitle", type: "text", maxlength: 100, "aria-required": "true",
      oninput: e => { form.name = e.target.value; if (form.name.trim()) mark(false); } });
    const wish = el("textarea", { id: "rqWish", maxlength: 180, rows: 3, oninput: e => { form.wish = e.target.value; } });
    nm.value = form.name; wish.value = form.wish;
    const warn = el("p", { class: "warnbox hidden", role: "alert" });
    const send = el("button", { type: "button", class: "gBtn primary", text: t("rq.send") });
    const h = ui.blade(t("rq.title"), [warn,
      el("div", { class: "mkSel" }, el("b", { text: t("rq.count", { n: sel.size }) }),
        el("button", { type: "button", class: "gBtn small", text: t("rq.change"), onclick: () => h.close() })),
      el("div", { class: "mkStrip", "aria-hidden": "true" }, [...sel.keys()].map(id => el("img", { src: thumbs.get(id), alt: "" }))),
      el("label", { class: "kiL", for: "rqTitle", text: t("rq.name") }), nm, need,
      el("label", { class: "kiL", for: "rqWish", text: to("rq.wish") }), wish,
      el("p", { class: "bHint", text: to("rq.info") })],
    [el("button", { type: "button", class: "gBtn", text: t("pp.cancel"), onclick: () => h.close() }), send],
    { trigger, onClose: () => { if (sent) home(); } });
    send.onclick = async () => {
      if (!form.name.trim()) { mark(true); nm.focus(); return; }
      send.disabled = true; warn.classList.add("hidden");
      try {
        ui.view = await ui.api("make/wish", "POST", { photos: [...sel].map(([id, s]) => [s, id]), name: form.name.trim(), wish: form.wish.trim() });
        sent = true;
        const ok = el("button", { type: "button", class: "gBtn primary", text: t("rq.home"), onclick: () => h.close() });
        h.set(el("div", { class: "done", role: "status" }, el("div", { class: "big", "aria-hidden": "true", text: "✓" }),
          el("h3", { text: t("rq.sentT") }), el("p", { text: to("rq.sentS") })), [ok]);
        if (h.el.isConnected) ok.focus(); else home();
      } catch (e) { send.disabled = false; warn.textContent = e.message; warn.classList.remove("hidden"); }
    };
    nm.focus();
  }

  // Zurück aus dem Kiosk: «Von dir erstellt» auffrischen, ohne neu zu laden
  document.addEventListener("visibilitychange", async () => {
    if (document.hidden || !away || !ui || brand) return;
    try { const v = await ui.api(""); if (!brand && $("pg").querySelector(".gHome")) { ui.view = v; ui.redraw(); } } catch { /* beim nächsten Mal */ }
  });
  window.HpMake = { made, redraw, draw, greetRow, requestOpen, requestAsk };
})();
