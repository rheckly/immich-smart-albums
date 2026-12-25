// hp-personal-page.js 1.4.0 (api 1) – Persönliche Homepage eines Kontakts (Entscheid 238), Partner von personal_page.py.
// Gemeinsamer Baustein (Entscheid 191). Quelle: immich-tools-template/bausteine/src/, Änderungen nur über «Marken Entwicklungen».
// Herausgelöst aus Fold-Image person.js (Design GD «Personen» 16.12.2026); Umbau 1.1.0 nach Konzept persönliche Homepage
// (Freigabe Roger 24.12.2026, Kap. 2–8): ein Aufbau für alle, pro Art die neusten drei und «Mehr», rechts der Homepage-Text.
//
// Braucht i18n.js der Marke (t, lang, setLang, onLang, applyI18n, fmtDate, srvText) und window.PERSON {base, lang, root, owner?}.
// owner (1.4.0): Name des Betreibers aus OWNER_NAME der Marke. Fehlt er, stehen neutrale Sätze ohne Namen und ohne
//   Pronomen; mit Namen gilt die Fassung «<key>.owner» mit {owner}. Ein eigener Text der Marke für <key> gewinnt immer.
// Der Schlüssel steht im Fragment (#…): einmal per POST an …/api/auth, danach Cookie. Er kommt nie in Query, Verlauf oder Log.
//
//   HpPersonalPage.start({
//     brand: { name: "Fold-Image", slug: "fold-image", letter: "F" },   // Dienst im Profil-Menü und im Tab
//     slots: { top, afterInvites, afterRequest }: [(view, ui) => Node|Node[]|null],   // eigene Boxen der Marke (links)
//     aside: (view, ui) => Node|null,              // eigener Text der Marke, rechts unter dem Homepage-Text
//     homeClass: (view, ui) => "kl1 kl2",          // zusätzliche Klassen für .gHome (z. B. Fold gKatOn)
//     invites: (view, ui) => Node[]|null,          // eigene Darstellung der Einladungen, sonst Kästen pro Art
//     request: (view, ui) => Node|null,            // eigene Anfrage-Box rechts, sonst «Anfragen» pro Marke
//     dataRows: (d, ui) => [[label, value]],       // Zeilen in «Meine Daten», sonst Name, E-Mail, Telefon, Sprache
//     first: ["pp.first1", …],                     // Punkte beim ersten Besuch (revDSG), Texte der Marke
//     views: { name: (view, ui) => void },         // weitere Ansichten, ?ansicht=<name> öffnet sie
//     redraw: hook nach jedem Zeichnen (ui) => void
//     albumHead: (view, ui) => Node|null,          // 1.2.0: rechts im Kopf «Foto-Alben» (z. B. «Etwas daraus machen», 5a)
//     greetRow: (x, view, ui) => Node[]|null,      // 1.2.0: weitere Knöpfe vor «hochladen» in der Gruss-Zeile eines Kiosks
//     greetUpload: (x) => text|null,               // 1.2.0: eigene Beschriftung des Hochladen-Knopfs
//     requestOpen: (row, view, ui) => text|null,   // 1.3.0: eigene Zeile bei offener Anfrage (5a «Titel · n Fotos»)
//     requestAsk: (row, view, ui) => bool,         // 1.3.0: true = die Marke übernimmt «Anfragen» (z. B. eigener Blade)
//   })
// ui (1.2.0): box(key, label, items, count?, moreHref?, extra?) und tile(it) wie die geteilten Kästen
//   (it: {name, url, thumb?, sub?, chip?, blank?}; blank = neuer Tab), dialog(title, text, buttonsFn, body), thumb(src).
// ui.blade(title, body, foot, {trigger?, onClose?}) (1.3.0): Blade von rechts, unter 600 px ganze Breite; Esc, ✕ und
//   Schatten schliessen, Fokus auf ✕ und danach zurück. Gibt {el, body, foot, set(body, foot), close} zurück; nur einer offen.
//
// view vom Server (…/api/auth, …/api/):
//   first, initials, photo?, lang, info_seen
//   albums: {count, items: [{name, url, thumb?, group?}], more?: url, locked?: url, groups?: [{name, url}]}
//           (eine Liste, direkt geteilt zuerst, 246; locked = eigene Übersicht mit Passwort; groups = Gruppen mit Passwort)
//           Ein Array statt Objekt gilt als items (1.0.x).
//   invites: [{brand, kind, kid, name, state: open|made, url, thumb?, expires?, created?}]  (personal_page.invites,
//           url ist die eigene Weiterleitung /p/<id>/go/…, nie der Link der Marke); kid aus KINDS, sonst «Weiteres»
//   events: {url} | null                   (Box «Events», ohne Adresse keine Box)
//   side: [{id, kind: greet|request|event|dev, brand, url?, open?: {name}}]   (1.3.0, personal_page.side, Entscheid 272):
//           rechte Spalte in fester Reihenfolge Puzzle, Collage, Fold-Image, Event, Booklet, Duplicates. Fehlt side
//           (Server 1.2.x), baut die Seite sie aus greet, requests, request und eventRequest {url}.
//   greet: [{brand, url}]                  (öffentliche Kiosks aus dem Register 206, Reihenfolge wie dort)
//   requests: [{brand, name?, text?}]      (Marken, die Anfragen annehmen; «Anfragen» → Blade, POST request {name, brand})
//   request: {brand?, name} | null         (zuletzt gesendet), unreachable: ["Collage", …]
//   requestOn (1.0.x): ohne requests gilt dann die eigene Marke.
// Genau ein Knopf ist primary (O11): erste offene Einladung, sonst der erste Knopf der rechten Spalte.
// Eigene Boxen der Marke holen ihn über ui.btn(text, fn, {primary: true}) nur, wenn ui.primaryFree() wahr ist.
"use strict";
(function () {
  const DEFAULTS = {
    de: {
      "pp.title": "Persönliche Homepage", "pp.tagline": "Dein persönlicher Zugang zu deinen Fotos, Events und mehr",
      "pp.boxN": "{label} ({n})", "pp.k.album": "Foto-Alben", "pp.k.booklet": "Booklets", "pp.k.riddle": "Rätsel",
      "pp.k.puzzle": "Puzzles", "pp.k.collage": "Collagen", "pp.k.mosaic": "Mosaike", "pp.k.film": "Filme",
      "pp.k.timelapse": "Zeitraffer", "pp.k.other": "Weiteres",
      "pp.more": "Mehr", "pp.moreN": { one: "{n} weiterer", other: "{n} weitere" }, "pp.less": "Weniger",
      "pp.fromGroup": "aus Gruppe {name}", "pp.locked": "Foto-Alben (mit Passwort)",
      "pp.lockedText": "Deine Alben sind mit einem Passwort geschützt.", "pp.groupLocked": "Gruppe {name} (mit Passwort) ›",
      "pp.events": "Events", "pp.eventsText": "Fotos von Festen und Anlässen: Lade deine Bilder hoch und sieh, was die anderen Gäste aufgenommen haben. Zu deinem Event kommst du mit dem Link aus der Einladung.",
      "pp.eventsBtn": "Mehr über Events", "pp.side": "Das kannst du hier machen",
      "pp.greet": "Erstelle heute noch einen persönlichen {kinds}Gruss.", "pp.greetBtn": "{kind}-Gruss erstellen",
      "pp.kiosk.puzzle": "Puzzle", "pp.kiosk.collage": "Collage", "pp.kiosk.mosaic": "Mosaik",
      "pp.req.puzzle": "Ein Puzzle aus deinem Foto.", "pp.req.fold-image": "Ein Falt-Rätsel aus deinem Foto.",
      "pp.req.booklet": "Ein Fotobuch mit deinen Bildern.", "pp.req.collage": "Eine Collage aus mehreren Fotos.",
      "pp.req.mosaic": "Ein grosses Bild aus vielen kleinen Fotos.", "pp.req.reels": "Ein kurzer Film aus deinen Fotos.",
      "pp.req.timelapse": "Ein Zeitraffer, wie ein Gesicht über die Jahre wächst.",
      "pp.reqAsk": "Anfragen", "pp.reqWhere": "Bei", "pp.brand.puzzle": "Puzzle", "pp.brand.fold-image": "Fold-Image",
      "pp.brand.booklet": "Booklet", "pp.brand.collage": "Collage", "pp.brand.mosaic": "Mosaik", "pp.brand.reels": "Reels",
      "pp.brand.timelapse": "Face-Timelapse", "pp.dataView": "Ansehen",
      "pp.sub": "Deine persönliche Homepage", "pp.hi": "Hallo {name}", "pp.firstHi": "Hallo {name}, das ist deine persönliche Homepage",
      "pp.firstText": "Hier findest du, was mit dir geteilt ist.", "pp.firstGo": "Zur Seite",
      "pp.firstKeep": "Der Link ist nur für dich: Gib ihn nicht weiter. Speichere ihn dir, er bleibt gleich und geht auf Handy und Computer.",
      "pp.badHead": "Seite nicht geöffnet", "pp.loading": "Wird geladen …", "pp.albums": "Alben", "pp.myAlbums": "Meine Alben", "pp.albumsOpen": "Öffnen",
      "pp.invites": "Einladungen", "pp.invite": "Einladung: {name}", "pp.stOpen": "offen", "pp.stMade": "✓ erstellt",
      "pp.inviteGo": "Öffnen", "pp.inviteShow": "Ansehen", "pp.inviteUntil": "gilt bis {d}", "pp.until": "bis {d}",
      "pp.empty": "Im Moment ist nichts mit dir geteilt.",
      "pp.albumsSub": { one: "{n} Album · {m} Fotos", other: "{n} Alben · {m} Fotos" },
      "pp.groupSub": { one: "Gruppe · {n} Album", other: "Gruppe · {n} Alben" }, "pp.group": "Gruppe",
      "pp.unreachable": { one: "{brands} antwortet gerade nicht. Was von dort kommt, fehlt im Moment. Versuch es später nochmals.",
        other: "{brands} antworten gerade nicht. Was von dort kommt, fehlt im Moment. Versuch es später nochmals." },
      "pp.reqHead": "Etwas anfragen", "pp.reqText": "Deine Anfrage kommt als Nachricht an. Du bekommst eine Antwort.", "pp.reqText.owner": "{owner} bekommt eine Nachricht und meldet sich.", "pp.reqBtn": "Anfrage senden",
      "pp.reqName": "Was wünschst du dir?", "pp.reqNameNeed": "Bitte schreib kurz, was du dir wünschst.",
      "pp.reqDone": "✓ angefragt", "pp.reqSent": "Anfrage gesendet. Sobald sie freigeschaltet ist, steht die Einladung hier.", "pp.reqSent.owner": "Anfrage gesendet. Sobald {owner} sie freischaltet, steht die Einladung hier.", "pp.reqSentAt": "✓ angefragt: {name}",
      "pp.myData": "Meine Daten", "pp.back": "Zurück", "pp.dName": "Name", "pp.dEmail": "E-Mail", "pp.dPhone": "Telefon",
      "pp.dLang": "Sprache", "pp.dHist": { one: "Verlauf anzeigen ({n} Eintrag)", other: "Verlauf anzeigen ({n} Einträge)" },
      "pp.who": "Wer sieht was", "pp.whoText": "Wer diese Seite für dich eingerichtet hat, sieht diese Angaben und den Verlauf. Nicht gespeichert werden Ort, Gerät und IP-Adresse. Der Verlauf wird nach 12 Monaten gelöscht.", "pp.whoText.owner": "{owner} sieht diese Angaben und den Verlauf. Nicht gespeichert werden Ort, Gerät und IP-Adresse. Der Verlauf wird nach 12 Monaten gelöscht.",
      "pp.privacy": "Datenschutz", "pp.delHead": "Alles löschen", "pp.delSub": "Löscht deine Angaben, den Verlauf und offene Einladungen. Dieser Link geht danach nicht mehr.",
      "pp.delAll": "Alles löschen", "pp.delQ": "Alles löschen?", "pp.delText": "Deine Daten und dieser Link sind danach weg. Das lässt sich nicht rückgängig machen.",
      "pp.delOk": "Alles löschen", "pp.cancel": "Abbrechen", "pp.close": "Schliessen",
      // 1.3.0 rechte Spalte (GD 25.12.2026, Markentexte von Roger bestätigt)
      "pp.row.puzzle": "Puzzle-Gruss erstellen", "pp.row.collage": "Collage-Gruss erstellen", "pp.row.fold-image": "Fold-Image anfragen",
      "pp.row.event": "Einen Event beantragen", "pp.row.booklet": "Booklet", "pp.row.duplicates": "Duplicates", "pp.row.req": "{brand} anfragen",
      "pp.up.puzzle": "Eigenes Foto hochladen", "pp.up.collage": "Eigene Fotos hochladen", "pp.apply": "Beantragen",
      "pp.dev": "In Entwicklung", "pp.devText": "Daran wird noch gearbeitet. Sobald es bereit ist, findest du es hier.",
      "pp.info": "Was ist {brand}?", "pp.reqOpenText": "Deine Anfrage ist noch nicht beantwortet. Danach kannst du wieder etwas anfragen.", "pp.reqOpenText.owner": "{owner} hat deine Anfrage noch nicht beantwortet. Danach kannst du wieder etwas anfragen.",
      "pp.brand.duplicates": "Duplicates", "pp.brand.event": "Events",
      "pp.about.puzzle": "Aus einem Foto wird ein Puzzle, das sich beim Öffnen Teil für Teil zusammensetzt. Mit Musik und Text, als Link zum Weiterschicken.",
      "pp.about.collage": "2 bis 20 Fotos in einer Vorlage anordnen, mit Titel und Stickern, als Link zum Weiterschicken.",
      "pp.about.fold-image": "Falträtsel aus deinen Fotos, als Heft zum Ausdrucken: Wer das Blatt richtig faltet, sieht das Bild. Du fragst an, danach wird es freigegeben.", "pp.about.fold-image.owner": "Falträtsel aus deinen Fotos, als Heft zum Ausdrucken: Wer das Blatt richtig faltet, sieht das Bild. Du fragst an, {owner} gibt es frei.",
      "pp.about.event": "Ein eigener Event für ein Fest oder einen Anlass: Gäste laden ihre Fotos hoch und sehen, was die anderen aufgenommen haben. Du stellst einen Antrag, der dann geprüft wird.", "pp.about.event.owner": "Ein eigener Event für ein Fest oder einen Anlass: Gäste laden ihre Fotos hoch und sehen, was die anderen aufgenommen haben. Du stellst einen Antrag, {owner} prüft ihn.",
      "pp.about.booklet": "Ein Heft aus deinen Fotos, zum Blättern am Bildschirm und als PDF.",
      "pp.about.duplicates": "Doppelte Fotos in den Ordnern auf deinem Computer finden und aufräumen. Die Fotos bleiben auf deinem Computer.",
      "pp.reqTitle": "{brand} anfragen", "pp.reqPh.fold-image": "Zum Beispiel: ein Rätsel mit dem Foto vom Familienfest",
      "pp.reqHint.fold-image": "Deine Anfrage wird angeschaut. Nach der Freigabe findest du die Einladung hier unter «Rätsel».", "pp.reqHint.fold-image.owner": "{owner} schaut deine Anfrage an. Nach der Freigabe findest du die Einladung hier unter «Rätsel».",
      "pp.reqBusy": "Im Moment geht das nicht. Bitte versuch es später nochmals.", "pp.sentT": "Anfrage gesendet",
      "pp.reqSent.fold-image": "Sobald sie freigegeben ist, steht die Einladung hier unter «Rätsel».", "pp.reqSent.fold-image.owner": "Sobald {owner} sie freigibt, steht die Einladung hier unter «Rätsel».",
      "pp.evTitle": "Einen Event beantragen", "pp.evIntro": "So kommst du zu deinem Event:",
      "pp.evStep1T": "Formular ausfüllen", "pp.evStep1": "Worum es geht, wann der Event ist und wie du erreichbar bist.", "pp.evStep1.owner": "Worum es geht, wann der Event ist und wie {owner} dich erreicht.",
      "pp.evStep2T": "Mail bestätigen", "pp.evStep2": "Du bekommst eine Mail mit einem Link. Erst mit dem Klick darauf wird dein Antrag gesendet.", "pp.evStep2.owner": "Du bekommst eine Mail mit einem Link. Erst mit dem Klick darauf geht dein Antrag an {owner}.",
      "pp.evStep3T": "Antrag wird geprüft", "pp.evStep3T.owner": "{owner} prüft", "pp.evStep3": "Nach der Freigabe bekommst du per Mail den Link zu deinem Event.",
      "pp.evTab": "Das Formular öffnet sich in einem neuen Tab.", "pp.evGo": "Zum Formular", "pp.newTab": "(öffnet in neuem Tab)",
      // Menü (profile.js, O11): nur falls die Marke sie nicht schon hat
      "profile.menu": "Menü", "profile.appearance": "Darstellung", "profile.auto": "System", "profile.light": "Hell",
      "profile.dark": "Dunkel", "lang.label": "Sprache", "lang.de": "DE", "lang.en": "EN",
    },
    en: {
      "pp.title": "Personal homepage", "pp.tagline": "Your personal access to your photos, events and more",
      "pp.boxN": "{label} ({n})", "pp.k.album": "Photo albums", "pp.k.booklet": "Booklets", "pp.k.riddle": "Fold puzzles",
      "pp.k.puzzle": "Puzzles", "pp.k.collage": "Collages", "pp.k.mosaic": "Mosaics", "pp.k.film": "Films",
      "pp.k.timelapse": "Time-lapses", "pp.k.other": "Other",
      "pp.more": "More", "pp.moreN": { one: "{n} more", other: "{n} more" }, "pp.less": "Less",
      "pp.fromGroup": "from group {name}", "pp.locked": "Photo albums (with password)",
      "pp.lockedText": "Your albums are protected with a password.", "pp.groupLocked": "Group {name} (with password) ›",
      "pp.events": "Events", "pp.eventsText": "Photos of parties and occasions: upload your pictures and see what the other guests took. You reach your event with the link from the invitation.",
      "pp.eventsBtn": "More about Events", "pp.side": "What you can do here",
      "pp.greet": "Create a personal {kinds} greeting today.", "pp.greetBtn": "Create {kind} greeting",
      "pp.kiosk.puzzle": "puzzle", "pp.kiosk.collage": "collage", "pp.kiosk.mosaic": "mosaic",
      "pp.req.puzzle": "A puzzle from your photo.", "pp.req.fold-image": "A fold puzzle from your photo.",
      "pp.req.booklet": "A photo book with your pictures.", "pp.req.collage": "A collage from several photos.",
      "pp.req.mosaic": "One big picture made of many small photos.", "pp.req.reels": "A short film from your photos.",
      "pp.req.timelapse": "A timelapse of a face over the years.",
      "pp.reqAsk": "Request", "pp.reqWhere": "At", "pp.brand.puzzle": "Puzzle", "pp.brand.fold-image": "Fold-Image",
      "pp.brand.booklet": "Booklet", "pp.brand.collage": "Collage", "pp.brand.mosaic": "Mosaic", "pp.brand.reels": "Reels",
      "pp.brand.timelapse": "Face-Timelapse", "pp.dataView": "View",
      "pp.sub": "Your personal homepage", "pp.hi": "Hello {name}", "pp.firstHi": "Hello {name}, this is your personal homepage",
      "pp.firstText": "Here you find what is shared with you.", "pp.firstGo": "Go to the page",
      "pp.firstKeep": "This link is only for you: do not pass it on. Save it, it stays the same and works on phone and computer.",
      "pp.badHead": "Page not opened", "pp.loading": "Loading …", "pp.albums": "Albums", "pp.myAlbums": "My albums", "pp.albumsOpen": "Open",
      "pp.invites": "Invitations", "pp.invite": "Invitation: {name}", "pp.stOpen": "open", "pp.stMade": "✓ made",
      "pp.inviteGo": "Open", "pp.inviteShow": "View", "pp.inviteUntil": "valid until {d}", "pp.until": "until {d}",
      "pp.empty": "Nothing is shared with you at the moment.",
      "pp.albumsSub": { one: "{n} album · {m} photos", other: "{n} albums · {m} photos" },
      "pp.groupSub": { one: "Group · {n} album", other: "Group · {n} albums" }, "pp.group": "Group",
      "pp.unreachable": { one: "{brands} is not answering right now. What comes from there is missing for the moment. Please try again later.",
        other: "{brands} are not answering right now. What comes from there is missing for the moment. Please try again later." },
      "pp.reqHead": "Ask for something", "pp.reqText": "Your request arrives as a message. You will get an answer.", "pp.reqText.owner": "{owner} gets a message and will get back to you.", "pp.reqBtn": "Send request",
      "pp.reqName": "What would you like?", "pp.reqNameNeed": "Please write briefly what you would like.",
      "pp.reqDone": "✓ requested", "pp.reqSent": "Request sent. As soon as it is approved, the invitation appears here.", "pp.reqSent.owner": "Request sent. As soon as {owner} approves it, the invitation appears here.", "pp.reqSentAt": "✓ requested: {name}",
      "pp.myData": "My data", "pp.back": "Back", "pp.dName": "Name", "pp.dEmail": "Email", "pp.dPhone": "Phone",
      "pp.dLang": "Language", "pp.dHist": { one: "Show history ({n} entry)", other: "Show history ({n} entries)" },
      "pp.who": "Who sees what", "pp.whoText": "The person who set up this page for you sees these details and the history. Location, device and IP address are not stored. The history is deleted after 12 months.", "pp.whoText.owner": "{owner} sees these details and the history. Location, device and IP address are not stored. The history is deleted after 12 months.",
      "pp.privacy": "Privacy", "pp.delHead": "Delete everything", "pp.delSub": "Deletes your details, the history and open invitations. This link stops working afterwards.",
      "pp.delAll": "Delete everything", "pp.delQ": "Delete everything?", "pp.delText": "Your data and this link will be gone. This cannot be undone.",
      "pp.delOk": "Delete everything", "pp.cancel": "Cancel", "pp.close": "Close",
      "pp.row.puzzle": "Create puzzle greeting", "pp.row.collage": "Create collage greeting", "pp.row.fold-image": "Request Fold-Image",
      "pp.row.event": "Apply for an event", "pp.row.booklet": "Booklet", "pp.row.duplicates": "Duplicates", "pp.row.req": "Request {brand}",
      "pp.up.puzzle": "Upload your own photo", "pp.up.collage": "Upload your own photos", "pp.apply": "Apply",
      "pp.dev": "In development", "pp.devText": "This is still being worked on. As soon as it is ready, you will find it here.",
      "pp.info": "What is {brand}?", "pp.reqOpenText": "Your request has not been answered yet. After that you can request something again.", "pp.reqOpenText.owner": "{owner} has not answered your request yet. After that you can request something again.",
      "pp.brand.duplicates": "Duplicates", "pp.brand.event": "Events",
      "pp.about.puzzle": "A photo becomes a puzzle that puts itself together piece by piece when it is opened. With music and text, as a link to send on.",
      "pp.about.collage": "Arrange 2 to 20 photos in a template, with a title and stickers, as a link to send on.",
      "pp.about.fold-image": "Fold puzzles from your photos, as a booklet to print: whoever folds the sheet the right way sees the picture. You send a request, which is then approved.", "pp.about.fold-image.owner": "Fold puzzles from your photos, as a booklet to print: whoever folds the sheet the right way sees the picture. You send a request, {owner} approves it.",
      "pp.about.event": "An event of your own for a party or an occasion: guests upload their photos and see what the others took. You submit an application, which is then reviewed.", "pp.about.event.owner": "An event of your own for a party or an occasion: guests upload their photos and see what the others took. You submit an application, {owner} checks it.",
      "pp.about.booklet": "A booklet of your photos, to leaf through on screen and as a PDF.",
      "pp.about.duplicates": "Find and tidy up duplicate photos in the folders on your computer. The photos stay on your computer.",
      "pp.reqTitle": "Request {brand}", "pp.reqPh.fold-image": "For example: a puzzle with the photo from the family party",
      "pp.reqHint.fold-image": "Your request is being reviewed. Once it is approved, you will find the invitation here under “Fold puzzles”.", "pp.reqHint.fold-image.owner": "{owner} looks at your request. Once it is approved, you will find the invitation here under “Fold puzzles”.",
      "pp.reqBusy": "That is not possible right now. Please try again later.", "pp.sentT": "Request sent",
      "pp.reqSent.fold-image": "As soon as it is approved, the invitation will be here under “Fold puzzles”.", "pp.reqSent.fold-image.owner": "As soon as {owner} approves it, the invitation will be here under “Fold puzzles”.",
      "pp.evTitle": "Apply for an event", "pp.evIntro": "This is how you get your event:",
      "pp.evStep1T": "Fill in the form", "pp.evStep1": "What it is about, when the event takes place and how you can be reached.", "pp.evStep1.owner": "What it is about, when the event takes place and how {owner} can reach you.",
      "pp.evStep2T": "Confirm the email", "pp.evStep2": "You get an email with a link. Only when you click it is your application sent.", "pp.evStep2.owner": "You get an email with a link. Only when you click it does your application go to {owner}.",
      "pp.evStep3T": "Your application is reviewed", "pp.evStep3T.owner": "{owner} checks it", "pp.evStep3": "Once it is approved, you get the link to your event by email.",
      "pp.evTab": "The form opens in a new tab.", "pp.evGo": "Application form", "pp.newTab": "(opens in a new tab)",
      "profile.menu": "Menu", "profile.appearance": "Appearance", "profile.auto": "System", "profile.light": "Light",
      "profile.dark": "Dark", "lang.label": "Language", "lang.de": "DE", "lang.en": "EN",
    },
  };
  // Vorgaben nur dort, wo die Marke keinen eigenen Text hat (Texte der Marke gewinnen).
  // 1.4.0: Mit PERSON.owner gilt «<key>.owner» mit eingesetztem Namen, sonst der neutrale Satz.
  const P = window.PERSON || {};
  const OWNER = typeof P.owner === "string" ? P.owner.replace(/\s+/g, " ").trim().slice(0, 60) : "";
  const T = window.TEXTS || (window.TEXTS = {});
  for (const [lg, texts] of Object.entries(DEFAULTS)) {
    T[lg] = T[lg] || {};
    for (const [k, v] of Object.entries(texts)) {
      if (k.endsWith(".owner") || T[lg][k] !== undefined) continue;
      const own = texts[k + ".owner"];
      T[lg][k] = OWNER && own ? own.split("{owner}").join(OWNER) : v;
    }
  }

  const $ = id => document.getElementById(id);
  function el(tag, attrs, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === undefined || v === null || v === false) continue;
      if (k === "text") e.textContent = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else e.setAttribute(k, v === true ? "" : v);
    }
    for (const kid of kids.flat(Infinity)) if (kid !== null && kid !== undefined && kid !== false) e.append(kid);
    return e;
  }
  async function api(path, method = "GET", body) {
    const r = await fetch(P.base + "api/" + path, { method, credentials: "same-origin",
      headers: body !== undefined ? { "Content-Type": "application/json" } : {},
      body: body !== undefined ? JSON.stringify(body) : undefined });
    const text = await r.text();
    let b = null;
    try { b = text ? JSON.parse(text) : null; } catch { b = null; }
    if (!r.ok) { const e = new Error((b && (srvText(b, "error") || b.error)) || "HTTP " + r.status); e.status = r.status; throw e; }
    return b;
  }
  let toastTimer = 0;
  function toast(msg, err) {
    const box = $("toast");
    if (!box) return;
    box.textContent = msg; box.className = err ? "err" : "";
    clearTimeout(toastTimer); toastTimer = setTimeout(() => box.classList.add("hidden"), err ? 7000 : 3500);
  }
  const day = s => s ? fmtDate(s * 1000) : "";
  const when = s => s ? fmtDate(s * 1000, { dateStyle: "medium", timeStyle: "short" }) : "";

  const KINDS = ["album", "booklet", "riddle", "puzzle", "collage", "mosaic", "film", "timelapse", "other"];
  let cfg = {}, view = null, page = "main", primaryUsed = false;
  const expanded = new Set();  // Kästen, deren «Mehr» aufgeklappt ist (bleibt beim Neuzeichnen)
  const list = x => Array.isArray(x) ? x : [];
  const openInvite = () => list(view.invites).some(k => k.state === "open");
  // 1.0.x: requestOn ohne requests → die eigene Marke
  const requests = () => Array.isArray(view.requests) ? view.requests
    : (view.requestOn ? [{ brand: cfg.brand.slug, name: cfg.brand.name }] : []);
  const ui = {
    el, api, toast, day, when, P,
    get view() { return view; }, set view(v) { view = v; },
    // Knopf; primary nur auf Wunsch und nur einmal pro Seite (GD O11)
    btn(text, onclick, extra) {
      const { primary, cls, ...rest } = extra || {};
      const p = primary && !primaryUsed;
      if (p) primaryUsed = true;
      return el("button", { type: "button", class: ["gBtn", p ? "primary" : "", cls || ""].filter(Boolean).join(" "), text, onclick, ...rest });
    },
    primaryFree: () => !primaryUsed && !openInvite() && !rows().some(r => r.kind !== "dev" && !r.open),
    show: which => show(which),
    redraw: () => show(page),
    confirm: confirmDlg,
    box: (...a) => box(...a), tile: it => tile(it), thumb: src => thumb(src), dialog: (...a) => dialog(...a),
    blade: (...a) => blade(...a),
  };

  function langLink() {
    const next = lang === "en" ? "de" : "en";
    return el("a", { href: "#", text: next === "en" ? "English" : "Deutsch", lang: next,
      onclick: e => { e.preventDefault(); setLang(next); } });
  }
  // Logo B «Haus mit Foto» in den Familienfarben (Konzept Kap. 12, Raster 32)
  function logo() {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "2.5 2.5 27 27"); svg.setAttribute("class", "hpLogo"); svg.setAttribute("aria-hidden", "true");
    svg.innerHTML = '<path class="a" d="M14.8 4.9a1.9 1.9 0 0 1 2.4 0L27.3 13.3a2 2 0 0 1 .7 1.5V25.5A2 2 0 0 1 26 27.5H6A2 2 0 0 1 4 25.5V14.8A2 2 0 0 1 4.7 13.3Z"/>'
      + '<rect class="k" x="8" y="13.5" width="16" height="10.8" rx="1.4"/><path class="a" d="M9.6 22.7l4-5.2 2.9 3.2 2-2.1 3.9 4.1Z"/>'
      + '<circle class="a" cx="19.8" cy="16.3" r="1.3"/>';
    return svg;
  }
  // Kopf (K1/K2): links Logo, «Persönliche Homepage» und der Satz darunter, rechts der Profil-Kreis (202, mit Profilbild)
  function head() {
    const home = $("pgHome");
    if (home) {
      home.onclick = e => { e.preventDefault(); if (view) show("main"); };
      home.classList.add("hpHome");
      home.replaceChildren(logo(), el("span", { class: "hpTx" }, el("span", { class: "hpName", text: t("pp.title") }),
        el("span", { class: "hpTag", text: t("pp.tagline") })));
    }
    if (!view) { const l = $("kiLang"); if (l) l.replaceChildren(langLink()); return; }
    if ($("profile") || !$("kiLang")) return;
    $("kiLang").replaceWith(el("span", { id: "profile", "data-letter": cfg.brand.letter || (cfg.brand.name || "P")[0],
      "data-name": view.first, "data-initials": view.initials, "data-photo": view.photo || null }));
    document.addEventListener("click", e => {
      if (!e.target.closest("#profileMenu [data-act=myData]")) return;
      e.preventDefault(); $("profileBtn").click(); show("data");
    });
    const me = document.querySelector('script[src*="/hp-personal-page.js"]');
    const v = (me && me.src.split("?v=")[1]) || "";
    const js = el("script", { src: P.root + "/profile.js?v=" + v });
    js.onload = () => applyI18n($("profile"));
    document.head.append(js);
  }
  function card(...kids) {
    return el("div", { class: "cardWrap" }, el("main", { class: "kCard" },
      el("div", { class: "kLogo", "aria-hidden": "true" }, logo()),
      el("p", { class: "kicker", text: t("pp.title") }), ...kids));
  }
  function dialog(title, text, buttons, body) {
    const d = el("dialog", { class: "kiDlg" });
    d.append(el("button", { type: "button", class: "x dlgX", text: "×", "aria-label": t("pp.close"), onclick: () => d.close() }),
      el("div", { class: "dlgB" }, el("h3", { text: title }), text ? el("p", { text }) : null, body || null),
      el("div", { class: "dlgF" }, buttons(d)));
    d.addEventListener("close", () => d.remove());
    document.body.append(d); d.showModal();
    return d;
  }
  function confirmDlg(title, text, okText, onOk) {
    return dialog(title, text, d => [
      el("button", { type: "button", text: t("pp.cancel"), onclick: () => d.close() }),
      el("button", { type: "button", class: "primary dz", text: okText, onclick: async () => { d.close(); await onOk(); } })]);
  }
  function privacy() {
    dialog(t("pp.privacy"), t("pp.whoText"), d => [el("button", { type: "button", text: t("pp.close"), onclick: () => d.close() })]);
  }
  function deleteAll() {
    confirmDlg(t("pp.delQ"), t("pp.delText"), t("pp.delOk"), async () => {
      try { await api("loeschen", "POST", {}); location.replace(P.root + "/geloescht"); }
      catch (e) { toast(e.message, true); }
    });
  }
  // Fuss (O11): «Meine Daten · Alles löschen · Datenschutz» mittig; kein Sprachlink, die Sprache steht im Menü
  function foot() {
    const a = (text, fn) => el("a", { href: "#", text, onclick: e => { e.preventDefault(); fn(); } });
    return el("div", { class: "gFoot" }, a(t("pp.myData"), () => show("data")), " · ", a(t("pp.delAll"), deleteAll),
      " · ", a(t("pp.privacy"), privacy));
  }
  const slot = name => (cfg.slots && cfg.slots[name] || []).map(fn => fn(view, ui));

  // Erster Besuch: kurze Information nach revDSG
  function drawFirst() {
    const go = el("button", { type: "button", class: "go", text: t("pp.firstGo"), onclick: async () => {
      go.disabled = true;
      try { view = await api("info-seen", "POST", {}); show("main"); } catch (e) { go.disabled = false; toast(e.message, true); }
    } });
    $("pg").replaceChildren(card(
      el("h1", { text: t("pp.firstHi", { name: view.first }) }),
      el("p", { text: t("pp.firstText") }),
      (cfg.first || []).length ? el("ul", { class: "kList" }, cfg.first.map(k => el("li", { text: t(k) }))) : null,
      go,
      el("p", { class: "h", text: t("pp.firstKeep") }),
      el("p", { class: "kFoot" }, el("a", { href: "#", text: t("pp.myData"), onclick: e => { e.preventDefault(); show("data"); } }))));
  }

  // Kachel: Bild quadratisch, Titel, Unterzeile; ganze Kachel ist der Link. Offene Einladungen mit «Öffnen» (erste primary, O11)
  const thumb = src => el("span", { class: "pImg", "aria-hidden": "true" }, src ? el("img", { src, alt: "", loading: "lazy", onerror: e => e.target.remove() }) : null);  // fehlt das Bild: leere --line-Fläche
  function tile(it) {
    const go = () => { location.href = it.url; };
    return el("div", { class: "pTile" + (it.state === "open" ? " open" : "") },
      el("a", { href: it.url, class: "pLink", ...(it.blank ? { target: "_blank", rel: "noopener" } : {}) }, thumb(it.thumb), el("span", { class: "pTt", text: it.name || "" }),
        it.chip || it.sub ? el("span", { class: "pTs" }, it.chip ? el("span", { class: "st " + it.chip.cls, text: it.chip.text }) : null,
          it.chip && it.sub ? " · " : null, it.sub || null) : null),
      it.state === "open" ? ui.btn(t("pp.inviteGo"), go, { primary: true }) : null);
  }
  // «Mehr»-Kachel: erst ab vier Einträgen, nennt die Zahl der weiteren; href = Seite (Foto-Alben → /s/), sonst aufklappen
  function moreTile(n, href, key) {
    const tx = [el("span", { class: "pMoreT", text: t("pp.more") }), el("span", { class: "pTs", text: t("pp.moreN", { n }) })];
    if (href) return el("a", { class: "pTile pMore", href }, ...tx);
    return el("button", { type: "button", class: "pTile pMore", "aria-expanded": "false",
      onclick: () => { expanded.add(key); show(page); } }, ...tx);
  }
  // Kasten einer Art: Titel mit Anzahl, die neusten drei, dann «Mehr»
  function box(key, label, items, count, moreHref, extra, head) {
    const n = count != null ? count : items.length;
    if (!n && !(extra && extra.length)) return null;
    const open = expanded.has(key) && !moreHref;
    const shown = open ? items : items.slice(0, 3);
    const tiles = shown.map(tile);
    if (!open && n > 3) tiles.push(moreTile(n - 3, moreHref, key));
    return el("section", { class: "box pBox", "data-kind": key },
      el("div", { class: "pHead" }, el("h2", { class: "admT" }, label, " ", el("span", { class: "pN", text: "(" + n + ")" })),
        open && items.length > 3 ? el("a", { href: "#", class: "pLess", text: t("pp.less"),
          onclick: e => { e.preventDefault(); expanded.delete(key); show(page); } }) : null, head || null),
      tiles.length ? el("div", { class: "pTiles" }, tiles) : null, extra || null);
  }
  // Foto-Alben (Kap. 3): eine Liste, «aus Gruppe …» klein darunter; Gruppen mit Passwort nur als Zeile mit Link
  function albums() {
    const a = Array.isArray(view.albums) ? { items: view.albums } : (view.albums || {});
    const out = [];
    if (a.locked) {
      out.push(el("section", { class: "box pBox", "data-kind": "album-locked" },
        el("h2", { class: "admT", text: t("pp.locked") }), el("p", { class: "admS", text: t("pp.lockedText") }),
        ui.btn(t("pp.albumsOpen"), () => { location.href = a.locked; })));
    }
    const items = list(a.items).map(x => ({ name: x.name, url: x.url, thumb: x.thumb,
      sub: x.group ? t("pp.fromGroup", { name: x.group }) : "" }));
    const groups = list(a.groups).map(g => el("a", { class: "pGroup", href: g.url, text: t("pp.groupLocked", { name: g.name }) }));
    const count = a.count != null ? a.count : items.length;
    const b = box("album", t("pp.k.album"), items, count, a.more || null, groups.length ? [el("div", { class: "pGroups" }, groups)] : null,
      cfg.albumHead ? cfg.albumHead(view, ui) : null);
    if (b) out.push(b);
    return out;
  }
  // Einladungen aller Marken, ein Kasten pro Art; offen vor gemacht kommt sortiert vom Server (personal_page.invites)
  function invites() {
    if (cfg.invites) return cfg.invites(view, ui);
    const by = {};
    for (const k of list(view.invites)) {
      const kid = KINDS.includes(k.kid) && k.kid !== "album" ? k.kid : "other";
      const open = k.state === "open";
      (by[kid] = by[kid] || []).push({ ...k, chip: open ? { cls: "open", text: t("pp.stOpen") } : { cls: "made", text: t("pp.stMade") },
        sub: open && k.expires ? t("pp.until", { d: day(k.expires) }) : "" });
    }
    return KINDS.filter(k => by[k]).map(k => box(k, t("pp.k." + k), by[k]));
  }
  function events() {
    if (!view.events || !view.events.url) return null;
    return el("section", { class: "box pBox", "data-kind": "events" }, el("h2", { class: "admT", text: t("pp.events") }),
      el("p", { class: "admS", text: t("pp.eventsText") }),
      ui.btn(t("pp.eventsBtn"), () => { window.open(view.events.url, "_blank", "noopener"); }));
  }
  const tx = (key, fb, vars) => { const x = t(key, vars); return x && x !== key ? x : fb; };
  const brandName = r => r.name || tx("pp.brand." + r.brand, r.brand);

  // Blade (1.3.0, Mockup GD rechte-spalte.html): von rechts, ein einziger offen, Fokus gefangen bis zum Schliessen
  let bladeNow = null;
  function blade(title, body, foot, opts) {
    const o = opts || {};
    if (bladeNow) bladeNow.close(true);
    const trigger = o.trigger || document.activeElement;
    const id = "bHd" + Date.now();
    const x = el("button", { type: "button", class: "bX", text: "×", "aria-label": t("pp.close"), title: t("pp.close") });
    const bd = el("div", { class: "bBody" }), ft = el("div", { class: "bFt" });
    const box = el("div", { class: "blade", role: "dialog", "aria-modal": "true", "aria-labelledby": id },
      el("div", { class: "bHd" }, el("h2", { id, text: title }), x), bd, ft);
    const shade = el("div", { class: "shade" });
    const set = (b2, f2) => {
      if (b2 !== undefined) bd.replaceChildren(...list([b2]).flat(Infinity).filter(Boolean));
      if (f2 !== undefined) { const fs = list([f2]).flat(Infinity).filter(Boolean); ft.replaceChildren(...fs); ft.hidden = !fs.length; }
    };
    const key = e => {
      if (e.key === "Escape") { e.preventDefault(); h.close(); return; }
      if (e.key !== "Tab") return;
      const f = [...box.querySelectorAll("button,a[href],textarea,input,select,[tabindex]")].filter(n => !n.disabled && n.offsetParent !== null);
      if (!f.length) return;
      if (e.shiftKey && document.activeElement === f[0]) { e.preventDefault(); f[f.length - 1].focus(); }
      else if (!e.shiftKey && document.activeElement === f[f.length - 1]) { e.preventDefault(); f[0].focus(); }
    };
    const h = { el: box, body: bd, foot: ft, set, close(silent) {
      if (bladeNow !== h) return;
      bladeNow = null; document.removeEventListener("keydown", key, true);
      box.remove(); shade.remove(); document.body.classList.remove("bladeOpen");
      if (o.onClose && silent !== true) o.onClose();
      if (silent !== true && trigger && trigger.isConnected) trigger.focus();
    } };
    x.onclick = () => h.close(); shade.onclick = () => h.close();
    set(body, foot);
    document.body.append(shade, box); document.body.classList.add("bladeOpen");
    document.addEventListener("keydown", key, true);
    bladeNow = h; x.focus();
    return h;
  }

  // Rechte Spalte (1.3.0, Konzept Kap. 2, Entscheid 272): feste Zeilen, vom Server als view.side
  function rows() {
    if (!view) return [];
    if (Array.isArray(view.side)) return view.side.filter(r => r && r.id && r.kind);
    const out = [], seen = new Set();  // Server 1.2.x: aus greet, requests, request und eventRequest
    for (const g of list(view.greet)) if (g.url && !seen.has(g.brand)) { seen.add(g.brand); out.push({ id: g.brand, kind: "greet", brand: g.brand, url: g.url }); }
    for (const r of requests()) {
      if (seen.has(r.brand)) continue;  // eine Zeile pro Marke
      const open = view.request && (!view.request.brand || view.request.brand === r.brand) ? { name: view.request.name || "" } : null;
      out.push({ id: r.brand, kind: "request", brand: r.brand, name: r.name, ...(open ? { open } : {}) });
    }
    if (view.eventRequest && view.eventRequest.url) out.push({ id: "event", kind: "event", brand: "events", url: view.eventRequest.url });
    return out;
  }
  const rowTitle = r => r.kind === "greet" ? tx("pp.row." + r.id, t("pp.greetBtn", { kind: brandName(r) }))
    : tx("pp.row." + r.id, r.kind === "request" ? t("pp.row.req", { brand: brandName(r) }) : brandName(r));
  const bladeTitle = r => tx("pp.brand." + r.id, brandName(r));
  const askedText = r => (cfg.requestOpen && cfg.requestOpen(r, view, ui)) || t("pp.reqSentAt", { name: (r.open && r.open.name) || "" });
  // Knöpfe einer Zeile (auch im Fuss des Info-Blades); ohne Knopf bei «In Entwicklung» und offener Anfrage
  function rowButtons(r, close) {
    const b = (text, fn) => ui.btn(text, e => { if (close) close(); fn(e); }, close ? {} : { cls: "small" });  // im Blade-Fuss normal gross
    if (r.kind === "dev" || r.open) return [];
    if (r.kind === "greet") {
      const extra = cfg.greetRow ? list(cfg.greetRow({ brand: r.brand, url: r.url }, view, ui)).filter(Boolean) : [];
      if (close) for (const n of extra) n.addEventListener("click", () => close(), { capture: true });
      const label = (cfg.greetUpload && cfg.greetUpload({ brand: r.brand, url: r.url })) || tx("pp.up." + r.brand, t("pp.greetBtn", { kind: brandName(r) }));
      return [...extra, b(label, () => window.open(r.url, "_blank", "noopener"))];
    }
    if (r.kind === "request") return [b(t("pp.reqAsk"), () => askRow(r))];
    if (r.kind === "event") return [b(t("pp.apply"), () => eventBlade(r))];
    return [];
  }
  const devChip = () => el("span", { class: "st dev", text: t("pp.dev") });
  function info(r, trigger) {
    let h = null;
    const close = () => h && h.close(true);
    const btns = rowButtons(r, close);
    if (btns[0]) btns[0].classList.add("primary");
    const foot = r.kind === "dev" ? [devChip(), t("pp.devText")]
      : r.open ? [el("p", { class: "asked", text: askedText(r) }), t("pp.reqOpenText")]
      : btns;
    h = blade(bladeTitle(r), el("p", { class: "bTx", text: tx("pp.about." + r.id, "") }), foot, { trigger });
    h.foot.classList.toggle("devFt", r.kind === "dev" || !!r.open);
  }
  function row(r) {
    const title = rowTitle(r);
    const ib = el("button", { type: "button", class: "iBtn", text: "i", "aria-label": t("pp.info", { brand: bladeTitle(r) }),
      title: t("pp.info", { brand: bladeTitle(r) }) });
    ib.onclick = () => info(r, ib);
    const btns = rowButtons(r);
    return el("div", { class: "gRow", "data-row": r.id },
      el("div", { class: "gTop" }, el("b", { text: title }), ib),
      r.kind === "dev" ? devChip() : null,
      r.open ? el("p", { class: "asked", text: askedText(r) }) : null,
      btns.length ? el("div", { class: "gBtns" }, btns) : null);
  }
  // Anfrage-Blade: Wunsch ist Pflicht, POST request {name, brand}; danach «Anfrage gesendet»
  function askRow(r) {
    if (cfg.requestAsk && cfg.requestAsk(r, view, ui)) return;
    const name = brandName(r);
    const err = el("p", { class: "err", id: "rqErr", hidden: true, text: t("pp.reqNameNeed") });
    const ta = el("textarea", { id: "rqName", rows: 4, maxlength: 200, placeholder: tx("pp.reqPh." + r.brand, "") });
    const warn = el("p", { class: "warnbox", role: "alert", hidden: true });
    const send = el("button", { type: "button", class: "gBtn primary" , text: t("pp.reqBtn") });
    const cancel = el("button", { type: "button", class: "gBtn", text: t("pp.cancel") });
    let sent = false;
    const h = blade(t("pp.reqTitle", { brand: name }), [warn,
      el("label", { class: "kiL", for: "rqName", text: t("pp.reqName") }), ta, err,
      el("p", { class: "bHint", text: tx("pp.reqHint." + r.brand, t("pp.reqText")) })], [cancel, send],
      { onClose: () => { if (sent) show(page); } });
    cancel.onclick = () => h.close();
    ta.oninput = () => { if (ta.value.trim()) { err.hidden = true; ta.removeAttribute("aria-invalid"); ta.removeAttribute("aria-describedby"); } };
    send.onclick = async () => {
      const v = ta.value.trim();
      if (!v) { err.hidden = false; ta.setAttribute("aria-invalid", "true"); ta.setAttribute("aria-describedby", "rqErr"); ta.focus(); return; }
      send.disabled = true; warn.hidden = true;
      try {
        view = await api("request", "POST", { name: v, brand: r.brand });
        sent = true;
        const ok = el("button", { type: "button", class: "gBtn primary", text: t("pp.close"), onclick: () => h.close() });
        h.set(el("div", { class: "done", role: "status" }, el("div", { class: "big", "aria-hidden": "true", text: "✓" }),
          el("h3", { text: t("pp.sentT") }), el("p", { text: tx("pp.reqSent." + r.brand, t("pp.reqSent")) })), [ok]);
        ok.focus();
      } catch (e) {
        send.disabled = false;
        warn.textContent = !e.status || e.status >= 500 ? t("pp.reqBusy") : e.message; warn.hidden = false;
      }
    };
    ta.focus();
  }
  // Event-Blade (Ablauf): kein Formular hier, «Zum Antragsformular» öffnet /antrag von Event Tesserae in einem neuen Tab
  function eventBlade(r) {
    const step = n => el("li", {}, el("span", { class: "num", "aria-hidden": "true", text: String(n) }),
      el("div", {}, el("b", { text: t("pp.evStep" + n + "T") }), el("p", { text: t("pp.evStep" + n) })));
    const cancel = el("button", { type: "button", class: "gBtn", text: t("pp.cancel") });
    const go = el("a", { class: "gBtn primary", href: r.url, target: "_blank", rel: "noopener noreferrer",
      "aria-label": t("pp.evGo") + " " + t("pp.newTab"), text: t("pp.evGo") + " ↗" });
    const h = blade(t("pp.evTitle"), [el("p", { class: "bTx", text: t("pp.evIntro") }),
      el("ol", { class: "steps" }, [1, 2, 3].map(step)), el("p", { class: "bHint", text: t("pp.evTab") })], [cancel, go]);
    cancel.onclick = () => h.close();
    go.addEventListener("click", () => setTimeout(() => h.close(true), 0));
  }
  function side() {
    const rs = rows();
    const own = cfg.request ? cfg.request(view, ui) : null;  // eigene Anfrage-Box der Marke (1.0.x) unter den Zeilen
    if (!rs.length && !own) return null;
    return [rs.map(row), own];
  }
  const has = x => Array.isArray(x) ? x.flat(Infinity).some(Boolean) : !!x;
  function drawMain() {
    primaryUsed = false;
    const top = [el("h1", { class: "gHi", text: t("pp.hi", { name: view.first }) })];
    if (list(view.unreachable).length) {
      top.push(el("p", { class: "warnbox", role: "status",
        text: t("pp.unreachable", { n: view.unreachable.length, brands: new Intl.ListFormat(lang === "en" ? "en" : "de", { type: "conjunction" }).format(view.unreachable) }) }));
    }
    // Primary (O11): erste offene Einladung, sonst der erste Knopf rechts. Links wird zuerst gezeichnet.
    const shared = [slot("top"), albums(), invites(), slot("afterInvites")];
    const left = [...shared];
    if (!has(shared)) left.push(el("p", { class: "gNote pEmpty", text: t("pp.empty") }));
    left.push(events(), slot("afterRequest"));
    const col = [side(), cfg.aside ? cfg.aside(view, ui) : null];
    const right = has(col) ? el("aside", { class: "gHelp hpSide" }, el("h2", { text: t("pp.side") }), col) : null;
    if (right && !primaryUsed && !openInvite()) {
      const first = right.querySelector(".gBtns button, .gBtns a");
      if (first) { first.classList.add("primary"); primaryUsed = true; }
    }
    const cls = ["gHome", right ? "" : "solo", has(shared) ? "" : "empty", cfg.homeClass ? cfg.homeClass(view, ui) : ""].filter(Boolean).join(" ");
    $("pg").replaceChildren(el("div", { class: "hpWrap" }, el("div", { class: "hpTop" }, top),
      el("div", { class: cls }, el("div", { class: "gPage" }, left), right), el("div", { class: "hpFoot" }, foot())));
  }

  // Meine Daten: alles ausser Link, Schlüssel und interner Notiz, mit «Alles löschen …»
  async function drawData() {
    let d;
    try { d = await api("meine-daten"); } catch (e) { return toast(e.message, true); }
    const p = d.person || {};
    const rows = cfg.dataRows ? cfg.dataRows(d, ui) : [[t("pp.dName"), [p.first, p.last].filter(Boolean).join(" ")],
      [t("pp.dEmail"), p.email || "–"], [t("pp.dPhone"), p.phone || "–"], [t("pp.dLang"), p.lang === "en" ? "English" : "Deutsch"]];
    const hist = d.history || [];
    const tl = el("ol", { class: "tl hidden" }, hist.map(e => el("li", {}, el("time", { text: when(e.t) }),
      el("span", { text: t("ph." + e.what, { title: e.title || "", n: e.n || 0 }) }))));
    const more = el("button", { type: "button", class: "gBtn", text: t("pp.dHist", { n: hist.length }), disabled: !hist.length,
      onclick: () => { tl.classList.remove("hidden"); more.remove(); } });
    $("pg").replaceChildren(el("div", { class: "gPage" },
      el("p", { style: "margin:0" }, el("a", { href: "#", class: "back", text: "‹ " + t("pp.back"),
        onclick: e => { e.preventDefault(); show("main"); } })),
      el("h1", { class: "gHi", text: t("pp.myData") }),
      el("section", { class: "box" }, el("dl", { class: "kv" }, rows.map(([k, v]) => [el("dt", { text: k }), el("dd", { text: v })])), more, tl),
      el("section", { class: "box" }, el("div", { class: "admT", text: t("pp.who") }), el("p", { class: "admS", text: t("pp.whoText") })),
      el("section", { class: "box" }, el("div", { class: "admT", text: t("pp.delHead") }), el("p", { class: "admS", text: t("pp.delSub") }),
        el("button", { type: "button", class: "gBtn danger", text: t("pp.delAll"), onclick: deleteAll }))));
  }

  function show(which) {
    page = which;
    document.title = t("pp.title") + (view && view.first ? " · " + view.first : "");
    head();
    if (which === "data") return drawData();
    if (!view.info_seen) return drawFirst();
    if (cfg.views && cfg.views[which]) { primaryUsed = false; cfg.views[which](view, ui); }
    else drawMain();
    if (cfg.redraw) cfg.redraw(ui);
  }

  async function start(options) {
    cfg = { brand: { name: "", slug: "" }, ...options };
    if (P.lang && P.lang !== lang && !localStorage.getItem("lang")) setLang(P.lang);
    const key = location.hash.slice(1);
    head();  // 1.2.1: Kopf und Ladezeile sofort, die Antwort kann einige Sekunden dauern
    $("pg").replaceChildren(card(el("p", { class: "pLoad", role: "status", "aria-live": "polite" },
      el("span", { class: "pSpin", "aria-hidden": "true" }), t("pp.loading"))));
    try {
      if (key) {
        history.replaceState(null, "", location.pathname + location.search);  // Schlüssel nicht im Verlauf lassen
        view = await api("auth", "POST", { key });
      } else {
        view = await api("");
      }
    } catch (e) {
      head();
      $("pg").replaceChildren(card(el("h1", { text: t("pp.badHead") }), el("p", { text: e.message }),
        el("p", { class: "kFoot" }, langLink())));
      return;
    }
    applyI18n();
    const want = new URLSearchParams(location.search).get("ansicht");  // z. B. «Zurück» aus einer Unterseite
    if (want) history.replaceState(null, "", location.pathname);
    show(want && cfg.views && cfg.views[want] ? want : "main");
  }
  onLang(() => { applyI18n(); if (view) show(page); });
  window.HpPersonalPage = { VERSION: "1.3.0", API: 1, start, ui, DEFAULTS, KINDS };
})();
