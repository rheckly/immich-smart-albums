/* hp-jobs.js – Box «Jobs», Blade «Jobs» mit «Monitor» und «Jobs», Job-Detail mit Einplanung und Läufen (api 1).
 * Gemeinsamer Baustein aller Marken; Kopien bleiben byte-gleich.
 * Quelle: immich-tools-template/bausteine/src/, Änderungen nur über «Marken Entwicklungen» (Entscheid 191).
 * Aussehen in hp-jobs.css (nutzt die Tokens der Marke: --bg --card --text --muted --line --accent --on-accent --err --ok --warn --soft).
 * Form an die Marke anlehnen: --hpj-close-size/--hpj-close-box (✕, ‹ haben standardmässig Rahmen 1px --hpj-line, Radius 5px, Grund --hpj-bg), --hpj-done-justify, Optionen done, pane und close (siehe unten).
 *
 * Einbinden (gleiche Herkunft, ohne weitere Abhängigkeiten):
 *   <link rel="stylesheet" href="/hp-jobs.css"><script src="/hp-jobs.js"></script>
 *   const jobs = hpJobs.create({
 *     brand: 'collage',                                  // Farbstufe der Marke (smart, duplicates, mosaik, events, collage, fold-image, reels, ft, puzzle, booklet)
 *     sources: [{id: 'collage', name: 'Collage', base: '/api/jobs'},
 *               {id: 'k1', name: 'Kiosk Turnhalle', base: '/api/kiosks/k1/jobs', kiosk: true, of: 'Collage'}],
 *     box: document.getElementById('jobsBox'),           // Platz der Box «Jobs» in der Navigation (alt, ohne Administration)
 *     row: document.getElementById('jobsRow'),           // oder: Platz der Zeile «Jobs» im Blade «Administration» (O11)
 *     blades: document.getElementById('jobsBlades'),     // Platz für die Blades
 *     pane: {cls: 'admBtn', text: '›'},                  // Form des Knopfs [›] wie in der Marke (Klasse dazu, Zeichen); Vorgabe: paneBtn mit «>».
 *                                                        // Ist die Zeile offen, bekommt der Knopf .on (die Marke füllt ihn, wenn ihr Mockup das tut)
 *     done: 'wide',                                      // Knopf «Fertig» über die ganze Breite (Puzzle, Mosaik); Vorgabe: klein rechts (Smart).
 *                                                        // Ausrichtung per CSS: --hpj-done-justify (Vorgabe flex-end)
 *     close: '×',                                        // Zeichen im Schliessen-Knopf wie im eigenen Panel-✕ der Marke; Vorgabe: «✕».
 *     done: {wide: true, cls: 'btn'},                    // auch als Objekt: wide wie oben, cls = Klasse der Marke für den Knopf «Fertig».
 *     path: false,                                       // Pfad «Start › Jobs» im Blade-Kopf weglassen, wenn die Marke ihn schon im Kopf zeigt; Vorgabe: klein über dem Titel.
 *     fit: true,                                         // nur auf Wunsch: Baustein misst die Oberkante selbst; Vorgabe: Höhe aus --hpj-top bzw. --paneTop der Marke.
 *     readOnly: false,                                   // true: ohne Einplanung, Pausieren und Jetzt starten (Events)
 *     lang: 'de',                                        // 'de' oder 'en', auch als Funktion (() => aktuelleSprache, danach jobs.render()); Vorgabe: <html lang>
 *     onOpen() {}, onClose() {}, onChange(state) {},     // Navigation der Marke zeigen, verstecken, ausweichen lassen
 *     onSettings() {},                                   // Link «in den Einstellungen ändern»; ohne: nur Text
 *     fetch(url, {method, body}) {}                      // eigene Anfrage (Token, Session); Vorgabe: fetch mit Cookie
 *   });
 *
 * jobs.summary() → {loaded, n, level ('ok'|'warn'|'err'), jobs, area: 'Jobs'}: Probleme für die Box «Administration»
 * (Entscheid 147: err bei Fehler/Überfällig, sonst warn); nach jeder Änderung ruft der Baustein onChange.
 *
 * Vertrag pro Quelle (base), wie jobs.py:
 *   GET  base                       → {jobs: [...]} (status() oder api())
 *   GET  base/runs?job=&n=50        → {runs: [...]}, neueste zuerst
 *   GET  base/runs?job=&day=JJJJ-MM-TT, GET base/runs?since=<ISO>&n=1000
 *   GET  base/days?job=             → {days: [{day, runs, errors, duration}]}
 *   POST base/<key>/run | every {minutes} | at {at: "HH:MM"} | pause {paused}
 *   run auf einen pausierten Job: 409 {error: "jobPaused"} (jobs.py JobPaused); «Jetzt starten» ist dann gesperrt.
 *   (auch {error_code: "jobPaused", error: "<Text>"}; hp-jobs zeigt dann immer den eigenen Text in der Sprache des Hubs).
 * Welche Knöpfe erscheinen, sagt job.actions (run, every, at, pause). Hat ein Job every und at, schaltet der
 * Umschalter Häufigkeit/Feste Uhrzeit um: POST every {minutes: null} bzw. at {at: null} (Server nimmt den letzten Wert).
 * Sprache: Quelltexte deutsch, Englisch über EN (Schlüssel = deutscher Text, «|…» unterscheidet gleiche Wörter).
 * Texte vom Server (Namen, Beschreibungen, Zusammenfassungen, Fehlermeldungen) bleiben unübersetzt.
 */
(function (root) {
  'use strict';

  var STEP = {smart: 100, duplicates: 90, mosaik: 80, events: 72, collage: 64, 'fold-image': 57, reels: 50, ft: 38, puzzle: 28, booklet: 18};
  // duplicates 90: GD 11.12.2026, ohne Rand (Rand erst unter etwa 25 nötig)
  // fold-image 57: GD 14.12.2026, ohne Rand (Rand bleibt Merkmal von Booklet)
  // Rand an hellen Quellfarben (GD 07.12.2026: Booklet 18 % steht auf der Karte nur 1,3:1 ab)
  var EDGE = {booklet: 45};
  // Statuswörter (Entscheide 147, 155 a)
  var ST = {
    ok: ['ok', 'In Ordnung'], running: ['run', 'Läuft…'], error: ['bad', 'Fehler'], late: ['bad', 'Überfällig'],
    behind: ['warn', 'Im Rückstand'], failed: ['bad', 'Fehlgeschlagen'], down: ['down', 'nicht erreichbar'],
    pause: ['pause', '⏸ pausiert'], off: ['off', 'aus'], done: ['', 'Erledigt'], cancelled: ['', 'Abgebrochen']
  };
  var RANK = {error: 0, late: 1, failed: 2, down: 3, behind: 4};
  var KEEP = 90, LAST = 50, SINCE_MAX = 1000, TICK = 30000;
  var EVERY = {1: 'jede Minute', 15: 'alle 15 Minuten', 60: 'jede Stunde', 360: 'alle 6 Stunden', 1440: 'einmal am Tag'};
  var CHOICES = [15, 60, 360, 1440];
  var WD = ['So', 'Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa'];
  var MONTHS = ['Januar', 'Februar', 'März', 'April', 'Mai', 'Juni', 'Juli', 'August', 'September', 'Oktober', 'November', 'Dezember'];
  var CW = ['Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa', 'So'];

  // ------------------------------------------------------------ Sprache
  var WD_EN = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  var MONTHS_EN = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
  var CW_EN = ['Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa', 'Su'];
  var EN = {
    // Statuswörter, Häufigkeit, Zeitpunkt
    'In Ordnung': 'OK', 'Läuft…': 'Running…', 'Fehler': 'Error', 'Überfällig': 'Overdue', 'Im Rückstand': 'Behind',
    'Fehlgeschlagen': 'Failed', 'nicht erreichbar': 'unreachable', '⏸ pausiert': '⏸ paused', 'aus': 'off',
    // Statuswörter (Badge) gross, Fliesstext klein (GD, Entscheid 176)
    'nicht erreichbar|st': 'Unreachable', '⏸ pausiert|st': '⏸ Paused', 'aus|st': 'Off', 'Erledigt': 'Done',
    'Abgebrochen': 'Cancelled', 'ok': 'OK',
    'jede Minute': 'every minute', 'alle 15 Minuten': 'every 15 minutes', 'jede Stunde': 'every hour', 'alle 6 Stunden': 'every 6 hours',
    'einmal am Tag': 'once a day', 'alle {n} Tage': 'every {n} days', 'alle {n} Stunden': 'every {n} hours', 'alle {n} Minuten': 'every {n} minutes',
    'täglich {t}': 'daily at {t}', 'wird von aussen gestartet': 'started externally', 'täglich': 'daily',
    'heute': 'today', 'gestern': 'yesterday', 'morgen': 'tomorrow', 'jetzt': 'now',
    'seit {t}': 'since {t}', 'seit {d}|dur': 'for {d}', 'läuft': 'running', 'läuft seit {d}': 'running for {d}', 'Pkt.': 'pts',
    // Mehrzahl (|1 eins, |n mehrere)
    'Job|1': 'job', 'Jobs|n': 'jobs', 'Problem|1': 'problem', 'Probleme|n': 'problems', 'Quelle|1': 'source', 'Quellen|n': 'sources',
    'Lauf|1': 'run', 'Läufe|n': 'runs', 'Fehler|1': 'error', 'Fehler|n': 'errors',
    '{n} mit Fehler|1': '{n} with an error', '{n} mit Fehler|n': '{n} with errors', '{n} Fehler|1': '{n} error', '{n} Fehler|n': '{n} errors',
    // Probleme
    'Letzter Lauf {t}': 'Last run {t}', 'Noch kein Lauf': 'No run yet', ', fällig war er um {t}': ', was due at {t}',
    // Box und Hub
    'Keine Probleme': 'No problems', 'Jobs': 'Jobs', 'Job': 'Job', 'Monitor': 'Monitor', 'Jobs öffnen': 'Open jobs', 'Lädt…': 'Loading…',
    '{t} öffnen': 'Open {t}', '{n} pausiert': '{n} paused', '1 läuft': '1 running', '{n} laufen': '{n} running',
    'in Ordnung': 'OK', 'alle in Ordnung': 'all OK',
    // Monitor
    'Alles in Ordnung': 'All OK', 'Stand {t} · alle 30 s': 'Updated {t} · every 30 s', 'Esc beendet das Vollbild': 'Esc leaves full screen',
    'Für Tablet oder TV: blendet die Navigation aus': 'For tablet or TV: hides the navigation', '⛶ Vollbild beenden': '⛶ Leave full screen',
    '⛶ Vollbild': '⛶ Full screen', 'Probleme': 'Problems', 'Details öffnen': 'Open details',
    'letzte Antwort {t}': 'last reply {t}', 'keine Antwort': 'no reply', 'keine Jobs': 'no jobs', '{n} überfällig': '{n} overdue',
    '{n} im Rückstand': '{n} behind', 'Quellen': 'Sources', 'Öffnet die Jobs': 'Opens the jobs',
    '{x}× länger als üblich': '{x}× longer than usual', 'pausiert': 'paused', 'Zeitraum': 'Period', '7 Tage': '7 days', '30 Tage': '30 days',
    'Lauf (Farbe der Marke)': 'Run (brand colour)', 'Kiosk': 'Kiosk', '▲ deutlich länger als üblich': '▲ much longer than usual',
    'keine Daten': 'no data', 'Läufe-Details ›': 'Run details ›', 'Tipp auf einen Balken: Start, Dauer, Ergebnis.': 'Tap a bar to see start, duration and result.',
    'Zeitstrahl': 'Timeline', 'letzte 24 h': 'last 24 h', 'letzte 7 Tage': 'last 7 days', 'Läufe werden geladen…': 'Loading runs…',
    'gegenüber den {n} Tagen davor': 'compared with the {n} days before', 'Zeitraum Kennzahlen': 'Period for key figures',
    'Kennzahlen': 'Key figures', 'pro Job': 'per job',
    'Trend {vs}. Bei Fehlerquote und Dauer heisst ↑ schlechter. Median = übliche Dauer, p90 = die langsamsten 10 %.':
      'Trend {vs}. For error rate and duration, ↑ means worse. Median = usual duration, p90 = the slowest 10%.',
    ' Median und p90 aus den letzten {n} Läufen der Quelle.': ' Median and p90 from the last {n} runs of the source.',
    'Keine Läufe in diesem Zeitraum.': 'No runs in this period.', 'Läufe': 'Runs', 'Fehlerquote': 'Error rate', 'Median': 'Median',
    'Letzter Fehler': 'Last error',
    // Jobs-Liste
    '—, pausiert': '—, paused', 'Details zu {n}': 'Details for {n}', ' · letzter Lauf ': ' · last run ', ' · nächster ': ' · next ',
    'Jobs von {a} und seinen Kiosken.': 'Jobs for {a} and its kiosks.', 'Jobs von {a}.': 'Jobs for {a}.',
    ' Der Status zeigt das Ergebnis des letzten Laufs.': ' The status shows the result of the last run.', ' Nur zur Ansicht.': ' View only.',
    // Job-Detail
    'Log ›': 'Log ›', 'Auslöser: {x}': 'Trigger: {x}', ' · Ende {t}': ' · ended {t}', 'Keine weiteren Angaben.': 'No further details.',
    'Läufe anzeigen': 'Show runs', 'Letzte {n}': 'Last {n}', 'Tag wählen': 'Pick a day', '{n} Tage aufbewahrt': 'kept for {n} days',
    'Noch keine Läufe.': 'No runs yet.',
    'Die letzten {n} von {t} Läufen der letzten {k} Tage. Ältere über «Tag wählen».': 'The last {n} of {t} runs in the last {k} days. For older runs, use “Pick a day”.',
    'Alle {t} Läufe der letzten {k} Tage.': 'All {t} runs in the last {k} days.',
    'noch nicht': 'not yet', 'älter als {k} Tage, schon gelöscht': 'older than {k} days, already deleted', ' · mit Fehler': ' · with errors',
    'Früherer Monat': 'Previous month', 'Späterer Monat': 'Next month',
    ' Tag mit Fehler · grau: älter als {k} Tage oder noch nicht': ' Day with errors · grey: older than {k} days or not yet',
    'Keine Läufe: pausiert.': 'No runs: paused.', 'Keine Läufe an diesem Tag.': 'No runs on this day.',
    'keine': 'none', 'bei Fehler und bei Erfolg': 'on error and on success', 'bei Fehler': 'on error', 'bei Erfolg': 'on success',
    'Bei diesem Job nicht möglich': 'Not possible for this job', 'Häufigkeit': 'Frequency', 'Uhrzeit': 'Time', 'Feste Uhrzeit': 'Fixed time',
    'Art der Einplanung': 'Type of schedule', 'keiner': 'none', ', pausiert': ', paused', 'Fortsetzen': 'Resume', 'Pausieren': 'Pause',
    'Jetzt starten': 'Run now', 'Läuft gerade, seit {t}.': 'Running since {t}.',
    'Pausiert: Der Job läuft weder nach Plan noch von Hand. Es gibt keine Warnung «Überfällig» oder «Hängt». Die Pause bleibt auch nach einem Neustart.':
      'Paused: the job runs neither on schedule nor by hand. There are no “Overdue” or “Stuck” warnings. The pause stays after a restart.',
    'Dieser Job ist pausiert. Zuerst «Fortsetzen» wählen.': 'This job is paused. Choose “Resume” first.',
    'Einplanung': 'Schedule', 'Nächster Lauf: ': 'Next run: ', ' · Änderungen gelten sofort.': ' · Changes apply immediately.',
    'noch keiner': 'none yet', 'davor: {x}': 'before that: {x}', 'in den Einstellungen ändern': 'change in settings', ' Quelle: ': ' Source: ',
    ' · Kiosk von {x}': ' · kiosk of {x}', 'Status': 'Status', 'Letzter Lauf': 'Last run', 'Meldungen': 'Notifications',
    ' · nächster Lauf {t}': ' · next run {t}',
    'Nur zur Ansicht. Einplanung ändern, Pausieren und Jetzt starten kommen später.': 'View only. Changing the schedule, pausing and running now will follow later.',
    // Blades
    'Zurück': 'Back', 'Schliessen': 'Close', 'Fertig': 'Done', 'Job · {s}': 'Job · {s}', 'Diesen Job gibt es nicht mehr.': 'This job no longer exists.',
    'Pfad': 'Path', 'Start': 'Start'
  };
  var LANG = 'de';  // gilt für den Baustein, der gerade zeichnet (pro Seite meist nur einer)
  function langOf(v) {
    if (typeof v === 'function') v = v();
    if (!v) { var d = root.document; v = (d && d.documentElement && d.documentElement.lang) || ''; }
    return /^en/i.test(String(v)) ? 'en' : 'de';
  }
  // Text in der aktuellen Sprache; {name} wird aus vars ersetzt, «|…» am Ende des Schlüssels fällt weg
  function tr(s, vars) {
    var t = LANG === 'en' && Object.prototype.hasOwnProperty.call(EN, s) ? EN[s] : s.replace(/\|[^|]*$/, '');
    return vars ? t.replace(/\{(\w+)\}/g, function (m, k) { return Object.prototype.hasOwnProperty.call(vars, k) ? String(vars[k]) : m; }) : t;
  }
  function dec(v, n) { var s = v.toFixed(n); return LANG === 'en' ? s : s.replace('.', ','); }  // 10,0 bzw. 10.0
  function pc(s) { return LANG === 'en' ? s + '%' : s + ' %'; }

  // ------------------------------------------------------------ Hilfen (ohne Zustand, für Tests offen)
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c];
    });
  }
  function pad(n) { return (n < 10 ? '0' : '') + n; }
  function toDate(v) {
    if (v == null || v === '') return null;
    var d = v instanceof Date ? new Date(v.getTime()) : new Date(v);
    return isNaN(d.getTime()) ? null : d;
  }
  function dayStart(d) { var x = new Date(d.getTime()); x.setHours(0, 0, 0, 0); return x; }
  function dayKey(d) { return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()); }
  function fromKey(k) { var p = String(k).split('-'); return new Date(+p[0], +p[1] - 1, +p[2]); }
  function addDays(d, n) { var x = new Date(d.getTime()); x.setDate(x.getDate() + n); return x; }
  function localIso(d) { return dayKey(d) + 'T' + pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds()); }
  function hm(d) { return pad(d.getHours()) + ':' + pad(d.getMinutes()); }
  function dLabel(d) {  // Mo 04.12. bzw. Fri 4 Dec
    if (LANG === 'en') return WD_EN[d.getDay()] + ' ' + d.getDate() + ' ' + MONTHS_EN[d.getMonth()].slice(0, 3);
    return WD[d.getDay()] + ' ' + pad(d.getDate()) + '.' + pad(d.getMonth() + 1) + '.';
  }
  function dayDiff(a, b) { return Math.round((dayStart(a) - dayStart(b)) / 864e5); }
  function when(v, now) {
    var d = toDate(v);
    if (!d) return '—';
    var n = dayDiff(d, now);
    return (n === 0 ? tr('heute') : n === -1 ? tr('gestern') : n === 1 ? tr('morgen') : dLabel(d)) + ' ' + hm(d);
  }
  function since(v, now) {  // «seit 13:10», heute ohne Tag
    var w = when(v, now), h = tr('heute') + ' ';
    return tr('seit {t}', {t: w.indexOf(h) === 0 ? w.slice(h.length) : w});
  }
  function dur(secs) {
    if (secs == null || !isFinite(secs) || secs < 0) return '—';
    var s = Math.round(secs);
    if (s < 60) return s + ' s';
    if (s < 3600) return Math.floor(s / 60) + ':' + pad(s % 60) + ' min';
    var m = Math.round(s / 60);
    return Math.floor(m / 60) + ' h ' + (m % 60) + ' min';
  }
  function fdur(secs) {  // Kennzahlen: m:ss oder h:mm h
    if (secs == null || !isFinite(secs)) return '—';
    var s = Math.round(secs);
    if (s < 3600) return Math.floor(s / 60) + ':' + pad(s % 60);
    var m = Math.round(s / 60);
    return Math.floor(m / 60) + ':' + pad(m % 60) + ' h';
  }
  function num(n) { return Number(n).toLocaleString(LANG === 'en' ? 'en-GB' : 'de-CH'); }
  function plural(n, one, many) { return n + ' ' + (n === 1 ? tr(one + '|1') : tr(many + '|n')); }
  function everyL(m) {
    if (!m) return tr('aus');
    if (EVERY[m]) return tr(EVERY[m]);
    if (m % 1440 === 0) return tr('alle {n} Tage', {n: m / 1440});
    if (m % 60 === 0) return tr('alle {n} Stunden', {n: m / 60});
    return tr('alle {n} Minuten', {n: m});
  }
  function freqL(j) {
    if (j.at) return tr('täglich {t}', {t: j.at});
    if (j.kind === 'extern' && !j.every) return tr('wird von aussen gestartet');
    return everyL(j.every);
  }
  function statusOf(j) {
    if (j.running) return 'running';
    if (j.paused) return 'pause';
    return ST[j.status] ? j.status : 'ok';
  }
  function runOk(r) { return r.ok !== false && !(r.errors && r.errors.length); }
  function lastText(r) {
    if (!r) return '';
    if (!runOk(r)) return (r.errors && r.errors[0]) || r.summary || tr('Fehler');
    return r.summary || tr('ok');
  }
  function badge(s) {
    var x = ST[s] || ST.ok, k = x[1] + '|st';
    return '<span class="hpj-st ' + x[0] + '">' + tr(Object.prototype.hasOwnProperty.call(EN, k) ? k : x[1]) + '</span>';
  }
  function col(brand) { return 'color-mix(in oklab,var(--hpj-accent) ' + (STEP[brand] == null ? 100 : STEP[brand]) + '%,var(--hpj-card))'; }
  function edge(brand) { return EDGE[brand] ? ';box-shadow:inset 0 0 0 1px color-mix(in oklab,var(--hpj-accent) ' + EDGE[brand] + '%,var(--hpj-card))' : ''; }
  function dot(brand, kiosk) {
    return '<i class="hpj-dot' + (kiosk ? ' k' : '') + '" style="--c:' + col(brand) + (kiosk ? '' : ';background:' + col(brand) + edge(brand)) + '"></i>';
  }
  function quant(sorted, q) {
    if (!sorted.length) return null;
    return sorted[Math.min(sorted.length - 1, Math.max(0, Math.ceil(q * sorted.length) - 1))];
  }
  function msgOf(e) {
    var m = (e && e.message) || String(e || tr('Fehler'));
    return m === 'jobPaused' ? tr('Dieser Job ist pausiert. Zuerst «Fortsetzen» wählen.') : m;  /* run auf pausierten Job: 409 */
  }

  /* Probleme aus dem Zustand der Quellen, schwerste zuerst: Fehler, Überfällig, nicht erreichbar, Rückstand.
     srcs: [{id, name, brand, kiosk, error, lastOk, jobs}] */
  function problems(srcs, now) {
    var out = [];
    srcs.forEach(function (s) {
      if (s.error) {
        out.push({s: 'down', src: s, job: null, what: s.error, t: s.lastOk ? since(s.lastOk, now) : ''});
        return;
      }
      (s.jobs || []).forEach(function (j) {
        var st = statusOf(j), last = j.last, what = '', t = '';
        if (st === 'error') {
          what = (j.errors && j.errors[0]) || lastText(last);
          t = last && last.start ? since(last.start, now) : '';
        } else if (st === 'late') {
          var nx = toDate(j.next);
          what = (last && last.start ? tr('Letzter Lauf {t}', {t: when(last.start, now)}) : tr('Noch kein Lauf')) + (nx && nx < now ? tr(', fällig war er um {t}', {t: hm(nx)}) : '');
          t = nx && nx < now ? since(nx, now) : '';
        } else if (st === 'behind') {
          what = j.behind || lastText(last);
        } else return;
        out.push({s: st, src: s, job: j, what: what, t: t});
      });
    });
    out.sort(function (a, b) { return RANK[a.s] - RANK[b.s]; });
    return out;
  }
  function severity(P) {
    if (P.some(function (p) { return p.s === 'error' || p.s === 'late' || p.s === 'failed'; })) return 'err';
    if (P.some(function (p) { return p.s === 'behind'; })) return 'warn';
    return P.length ? 'muted' : 'ok';
  }

  /* Kennzahlen pro Job über days Tage, mit Trend gegenüber den days Tagen davor.
     runs: [{job, start, secs, ok, errors, summary}] → [{job, runs, err (%), med, p90, lastErr, te, tm}] */
  function metrics(runs, now, days) {
    var t1 = now.getTime(), t0 = t1 - days * 864e5, tp = t0 - days * 864e5, by = {};
    runs.forEach(function (r) {
      var d = toDate(r.start);
      if (!d) return;
      var t = d.getTime(), k = r.job || '';
      if (t < tp || t > t1) return;
      var g = by[k] || (by[k] = {cur: [], prev: []});
      (t >= t0 ? g.cur : g.prev).push(r);
    });
    function stats(rs) {
      var e = rs.filter(function (r) { return !runOk(r); }).length;
      var s = rs.map(function (r) { return r.secs; }).filter(function (x) { return x != null && isFinite(x); }).sort(function (a, b) { return a - b; });
      return {n: rs.length, err: rs.length ? e / rs.length * 100 : 0, med: quant(s, 0.5), p90: quant(s, 0.9)};
    }
    var out = [];
    Object.keys(by).forEach(function (k) {
      var g = by[k];
      if (!g.cur.length) return;
      var c = stats(g.cur), p = stats(g.prev), le = null;
      g.cur.forEach(function (r) {
        if (!runOk(r) && (!le || toDate(r.start) > toDate(le.start))) le = r;
      });
      var te = '–', tm = '–';
      if (p.n) {
        var dp = c.err - p.err;
        if (Math.abs(dp) >= 0.1) te = (dp > 0 ? '↑ ' : '↓ ') + dec(Math.abs(dp), 1) + ' ' + tr('Pkt.');
        if (c.med != null && p.med) {
          var dm = Math.round((c.med - p.med) / p.med * 100);
          if (Math.abs(dm) >= 1) tm = (dm > 0 ? '↑ ' : '↓ ') + pc(Math.abs(dm));
        }
      }
      out.push({job: k, runs: c.n, err: c.err, med: c.med, p90: c.p90, lastErr: le, te: te, tm: tm});
    });
    return out;
  }

  /* Läufe und Fehlerquote genau aus den Tageszahlen (days), ohne Grenze von 1000 Läufen.
     Zeitraum = die letzten per Tage inklusive heute, Vergleich = die per Tage davor. */
  function dayStats(days, now, per) {
    var today = dayStart(now), c0 = dayKey(addDays(today, -(per - 1))), p0 = dayKey(addDays(today, -(2 * per - 1))), t1 = dayKey(today);
    var o = {n: 0, e: 0, pn: 0, pe: 0, lastErrDay: null};
    (days || []).forEach(function (d) {
      if (d.day > t1 || d.day < p0) return;
      if (d.day >= c0) {
        o.n += d.runs || 0; o.e += d.errors || 0;
        if (d.errors && (!o.lastErrDay || d.day > o.lastErrDay)) o.lastErrDay = d.day;
      } else { o.pn += d.runs || 0; o.pe += d.errors || 0; }
    });
    o.err = o.n ? o.e / o.n * 100 : 0;
    o.te = '–';
    if (o.pn) {
      var dp = o.err - o.pe / o.pn * 100;
      if (Math.abs(dp) >= 0.1) o.te = (dp > 0 ? '↑ ' : '↓ ') + dec(Math.abs(dp), 1) + ' ' + tr('Pkt.');
    }
    return o;
  }

  function defaultFetch(url, opts) {
    opts = opts || {};
    return root.fetch(url, {
      method: opts.method || 'GET', credentials: 'same-origin',
      headers: opts.body ? {'Content-Type': 'application/json'} : {}, body: opts.body
    }).then(function (r) {
      return r.text().then(function (t) {
        var b = null;
        try { b = t ? JSON.parse(t) : null; } catch (e) { b = null; }
        if (!r.ok) throw new Error((b && (b.error_code === 'jobPaused' ? 'jobPaused' : b.error || b.message)) || 'HTTP ' + r.status);
        return b;
      });
    });
  }

  // ------------------------------------------------------------ Baustein
  function create(o) {
    o = o || {};
    var srcs = (o.sources || []).map(function (s) {
      return {id: String(s.id), name: s.name || String(s.id), base: String(s.base || '').replace(/\/$/, ''), kiosk: !!s.kiosk,
        of: s.of || '', brand: s.brand || o.brand || 'smart', readOnly: !!(o.readOnly || s.readOnly)};
    });
    var now = o.now || function () { return new Date(); };
    var get = o.fetch || defaultFetch;
    var S = {stack: [], sid: null, key: null, lv: 'last', day: null, mon: 0, rng: 24, per: 7, sort: 'err', dir: -1,
      tip: null, sel: null, open: {}, msg: null, busy: false, bars: [], loaded: false};
    var D = {src: {}, runs: {}, days: {}, dayRuns: {}, mon: {}, at: null};
    var timer = null, dead = false;
    function useLang() { LANG = langOf(o.lang); }

    function src(id) { for (var i = 0; i < srcs.length; i++) if (srcs[i].id === id) return srcs[i]; return null; }
    function state(id) { return D.src[id] || {jobs: [], error: null}; }
    function view() {  // Quellen mit Zustand für problems()
      return srcs.map(function (s) {
        var d = state(s.id);
        return {id: s.id, name: s.name, brand: s.brand, kiosk: s.kiosk, error: d.error, lastOk: d.lastOk, jobs: d.error ? [] : d.jobs};
      });
    }
    function job(sid, key) {
      var js = state(sid).jobs;
      for (var i = 0; i < js.length; i++) if (js[i].key === key) return js[i];
      return null;
    }
    function allJobs() {
      var out = [];
      srcs.forEach(function (s) { var d = state(s.id); if (!d.error) d.jobs.forEach(function (j) { out.push({s: s, j: j}); }); });
      return out;
    }
    function rk(sid, key) { return sid + '/' + key; }
    function q(s, path, args) {
      var a = Object.keys(args || {}).filter(function (k) { return args[k] != null && args[k] !== ''; })
        .map(function (k) { return k + '=' + encodeURIComponent(args[k]); }).join('&');
      return s.base + path + (a ? '?' + a : '');
    }

    // ---------------------------------------------------------- Laden
    function loadStatus() {
      return Promise.all(srcs.map(function (s) {
        return Promise.resolve().then(function () { return get(q(s, '')); }).then(function (r) {
          D.src[s.id] = {jobs: (r && r.jobs) || [], error: null, at: now(), lastOk: now()};
        }, function (e) {
          var p = D.src[s.id];
          D.src[s.id] = {jobs: p ? p.jobs : [], error: msgOf(e), at: p && p.at, lastOk: p ? p.lastOk : null};
        });
      })).then(function () { D.at = now(); S.loaded = true; });
    }
    function loadRuns(sid, key) {
      var s = src(sid), k = rk(sid, key);
      return Promise.all([
        get(q(s, '/runs', {job: key, n: LAST})).then(function (r) { D.runs[k] = (r && r.runs) || []; }),
        get(q(s, '/days', {job: key})).then(function (r) { D.days[k] = (r && r.days) || []; })
      ]).catch(function (e) { S.msg = msgOf(e); });
    }
    function loadDay(sid, key, day) {
      var s = src(sid), k = rk(sid, key) + '@' + day;
      return get(q(s, '/runs', {job: key, day: day})).then(function (r) { D.dayRuns[k] = (r && r.runs) || []; },
        function (e) { S.msg = msgOf(e); });
    }
    function monDays() { return Math.max(S.rng === 168 ? 7 : 1, 2 * S.per); }
    function loadMon(force) {
      var need = monDays(), t = now();
      return Promise.all(srcs.map(function (s) {
        var m = D.mon[s.id];
        if (state(s.id).error) return null;
        if (!force && m && m.days >= need && t - m.at < TICK) return null;
        return get(q(s, '/runs', {since: localIso(new Date(t.getTime() - need * 864e5)), n: SINCE_MAX})).then(function (r) {
          var rs = (r && r.runs) || [];
          D.mon[s.id] = {runs: rs, days: need, at: t, cut: rs.length >= SINCE_MAX};
        }, function () { /* Zustand zeigt die Quelle schon als nicht erreichbar */ }).then(function () {
          return Promise.all(state(s.id).jobs.map(function (j) {
            return get(q(s, '/days', {job: j.key})).then(function (r) { D.days[rk(s.id, j.key)] = (r && r.days) || []; }, function () {});
          }));
        });
      }));
    }

    // ---------------------------------------------------------- Box und Blade «Jobs»
    function probSum(P) {
      if (!P.length) return tr('Keine Probleme');
      return '<span class="hpj-' + (severity(P) === 'err' ? 'err' : 'warnc') + '">' + plural(P.length, 'Problem', 'Probleme') + '</span>';
    }
    // Knopf [›] in der Form der Marke (Option pane: {cls, text}); .on, wenn die Zeile offen ist, damit die Marke ihn füllen kann
    function pbtn(attrs, on) {
      var pn = o.pane || {};
      return '<button class="paneBtn' + (pn.cls ? ' ' + esc(pn.cls) : '') + (on ? ' on' : '') + '" ' + attrs + '>' + esc(pn.text || '>') + '</button>';
    }
    function boxSum() { return S.loaded ? probSum(problems(view(), now())) + ' · ' + plural(allJobs().length, 'Job', 'Jobs') : tr('Lädt…'); }
    function boxHtml() {
      return '<div class="box hpj-box' + (S.stack.length ? ' sel' : '') + '"><div class="boxHead"><h2 class="boxTitle">' + tr('Jobs') + '</h2>' +
        pbtn('data-a="hub" aria-label="' + tr('Jobs öffnen') + '"') +
        '<p class="boxSum muted">' + boxSum() + '</p></div></div>';
    }
    // Zeile «Jobs» im Blade «Administration» der Marke (O11): Titel, [›], bisherige Box-Zusammenfassung
    function rowHtml() {
      return '<div class="hpj-box hpj-arow"><div class="hpj-brow' + (S.stack.length ? ' on' : '') + '" data-a="hub"><span class="hpj-bl">' + tr('Jobs') + '</span>' +
        pbtn('data-a="hub" aria-label="' + tr('Jobs öffnen') + '"', S.stack.length) +
        '<p class="hpj-sum">' + boxSum() + '</p></div></div>';
    }
    function summary() {
      var P = S.loaded ? problems(view(), now()) : [];
      return {loaded: !!S.loaded, n: P.length, level: !P.length ? 'ok' : severity(P) === 'err' ? 'err' : 'warn', jobs: allJobs().length, area: tr('Jobs')};
    }
    function brow(v, t, sum, on) {
      return '<div class="hpj-brow' + (on ? ' on' : '') + '" data-a="go" data-v="' + v + '"><span class="hpj-bl">' + tr(t) + '</span>' +
        pbtn('data-a="go" data-v="' + v + '" aria-label="' + tr('{t} öffnen', {t: tr(t)}) + '"', on) + '<p class="hpj-sum">' + sum + '</p></div>';
    }
    function hubBody() {
      var P = problems(view(), now()), all = allJobs(), n = srcs.length, top = S.stack[1];
      var bad = all.filter(function (x) { var s = statusOf(x.j); return s === 'error' || s === 'late'; }).length;
      var pz = all.filter(function (x) { return x.j.paused; }).length;
      var run = all.filter(function (x) { return x.j.running; }).length;
      var parts = [plural(all.length, 'Job', 'Jobs')];
      if (bad) parts.push('<span class="hpj-err">' + tr(bad === 1 ? '{n} mit Fehler|1' : '{n} mit Fehler|n', {n: bad}) + '</span>');
      if (pz) parts.push(tr('{n} pausiert', {n: pz}));
      if (run) parts.push(run === 1 ? tr('1 läuft') : tr('{n} laufen', {n: run}));
      if (parts.length === 1 && all.length) parts.push(all.length === 1 ? tr('in Ordnung') : tr('alle in Ordnung'));
      // gleiche B4-Karten wie die Zeile «Jobs» im Blade «Administration» (Entscheid 180)
      return '<div class="hpj-arow hpj-hub">' + brow('mon', 'Monitor', probSum(P) + ' · ' + plural(n, 'Quelle', 'Quellen'), top === 'mon') +
        brow('jobs', 'Jobs', parts.join(' · '), top === 'jobs') + '</div>';
    }

    // ---------------------------------------------------------- Monitor
    function head(P) {
      var w = severity(P), txt = P.length ? plural(P.length, 'Problem', 'Probleme') : tr('Alles in Ordnung');
      var fs = root.document && root.document.fullscreenElement;
      return '<div class="hpj-mhead"><p class="hpj-state" style="color:var(--hpj-' + (w === 'muted' ? 'muted' : w) + ')"><i class="hpj-bd"></i>' + txt + '</p>' +
        '<span class="hpj-muted hpj-tn">' + tr('Stand {t} · alle 30 s', {t: D.at ? hm(D.at) : '—'}) + '</span><span class="hpj-sp"></span>' +
        '<button data-a="full" aria-pressed="' + !!fs + '" title="' + tr(fs ? 'Esc beendet das Vollbild' : 'Für Tablet oder TV: blendet die Navigation aus') + '">' +
        tr(fs ? '⛶ Vollbild beenden' : '⛶ Vollbild') + '</button></div>';
    }
    function probList(P) {
      if (!P.length) return '';
      var t = now();
      return '<h4>' + tr('Probleme') + ' <span class="hpj-n">· ' + P.length + '</span></h4><ul class="hpj-plist">' + P.map(function (p) {
        var go = p.job ? pbtn('data-a="job" data-s="' + esc(p.src.id) + '" data-k="' + esc(p.job.key) + '" aria-label="' + tr('Details öffnen') + '"') : '';
        return '<li>' + badge(p.s) + '<span class="hpj-who hpj-src">' + dot(p.src.brand, p.src.kiosk) + esc(p.src.name) + (p.job ? ' · ' + esc(p.job.name) : '') + '</span>' +
          '<span class="hpj-what">' + esc(p.what) + '</span><span class="hpj-t hpj-tn">' + esc(p.t) + '</span>' + go + '</li>';
      }).join('') + '</ul>';
    }
    function tileState(v) {
      if (v.error) return 'down';
      var w = null, all = v.jobs.length, pz = 0;
      v.jobs.forEach(function (j) {
        var s = statusOf(j);
        if (s === 'pause') pz++;
        if (RANK[s] != null && (w == null || RANK[s] < RANK[w])) w = s;
      });
      return w || (all && pz === all ? 'pause' : 'ok');
    }
    function tileSum(v) {
      if (v.error) return v.lastOk ? tr('letzte Antwort {t}', {t: when(v.lastOk, now())}) : tr('keine Antwort');
      var c = {error: 0, late: 0, behind: 0, pause: 0}, a = [];
      v.jobs.forEach(function (j) { var s = statusOf(j); if (c[s] != null) c[s]++; });
      a.push(v.jobs.length ? plural(v.jobs.length, 'Job', 'Jobs') : tr('keine Jobs'));
      if (c.error) a.push('<span class="hpj-err">' + plural(c.error, 'Fehler', 'Fehler') + '</span>');
      if (c.late) a.push('<span class="hpj-err">' + tr('{n} überfällig', {n: c.late}) + '</span>');
      if (c.behind) a.push('<span class="hpj-warnc">' + tr('{n} im Rückstand', {n: c.behind}) + '</span>');
      if (c.pause) a.push(tr('{n} pausiert', {n: c.pause}));
      return a.join(' · ');
    }
    function tiles() {
      var V = view();
      return '<h4>' + tr('Quellen') + ' <span class="hpj-n">· ' + V.length + '</span></h4><div class="hpj-mtiles">' + V.map(function (v) {
        return '<button class="hpj-mt" data-a="go" data-v="jobs" title="' + tr('Öffnet die Jobs') + '"><div class="hpj-stripe' + (v.kiosk ? ' k' : '') + '" style="--c:' + col(v.brand) + edge(v.brand) + '"></div>' +
          '<div class="hpj-in"><span class="hpj-nm hpj-src">' + dot(v.brand, v.kiosk) + esc(v.name) + '</span><span>' + badge(tileState(v)) + '</span>' +
          '<span class="hpj-sm">' + tileSum(v) + '</span></div></button>';
      }).join('') + '</div>';
    }
    function medians() {  // übliche Dauer pro Quelle/Job für ▲ (7 Tage)
      var out = {};
      srcs.forEach(function (s) {
        var m = D.mon[s.id];
        if (!m) return;
        metrics(m.runs, now(), 7).forEach(function (r) { out[rk(s.id, r.job)] = r.med; });
      });
      return out;
    }
    function timeline(narrow) {
      var t = now(), R = narrow ? 24 : S.rng, span = R * 3600e3, padT = span * 0.03;
      var from = t.getTime() - span + padT, to = t.getTime() + padT;
      var pct = function (x) { return (x - from) / (to - from) * 100; };
      var perJob = srcs.length === 1, med = medians(), rows = [], ticks = '';
      S.bars = [];
      if (R === 24) {
        var h0 = new Date(from); h0.setMinutes(0, 0, 0); h0.setHours(Math.ceil(h0.getHours() / 3) * 3);
        for (var h = h0; h.getTime() < to; h = new Date(h.getTime() + 3 * 3600e3)) {
          if (pct(t.getTime()) - pct(h.getTime()) > (narrow ? 14 : 5)) ticks += '<span style="left:' + pct(h.getTime()) + '%">' + hm(h) + '</span>';
        }
      } else {
        for (var d = -7; d <= 0; d++) {
          var T = dayStart(addDays(t, d)).getTime();
          if (T > from) ticks += '<span style="left:' + pct(T) + '%">' + dLabel(new Date(T)) + '</span>';
        }
      }
      function bar(s, j, r, running) {
        var st = toDate(r.start);
        if (!st) return '';
        var a = st.getTime(), secs = running ? (t - st) / 1000 : (r.secs || 0), b = a + secs * 1000;
        if (b < from) return '';
        var L = Math.max(pct(a), 0), W = Math.max(pct(b) - L, 0), bad = !running && !runOk(r);
        var m = med[rk(s.id, r.job)], out = !running && m && secs > 60 && secs > 3 * m ? Math.round(secs / m * 10) / 10 : 0;
        var name = j ? j.name : r.job;
        var outT = out ? tr('{x}× länger als üblich', {x: LANG === 'en' ? String(out) : String(out).replace('.', ',')}) : '';
        var txt = s.name + ' · ' + name + ' · ' + when(st, t) + ' · ' + (running ? tr('läuft seit {d}', {d: dur(secs)}) : dur(secs)) + ' · ' +
          tr(running ? 'läuft' : bad ? 'Fehler' : 'ok') + (out ? ' · ' + outT : '');
        var i = S.bars.length, sel = S.sel === s.id + '/' + r.job + '/' + r.start;
        S.bars.push({t: txt, sid: s.id, key: r.job, day: dayKey(st), log: !running, id: s.id + '/' + r.job + '/' + r.start});
        return '<button class="hpj-r' + (s.kiosk ? ' k' : '') + (bad ? ' e' : '') + (running ? ' run' : '') + (sel ? ' sel' : '') + '" data-a="bar" data-i="' + i +
          '" title="' + esc(txt) + '" style="--c:' + col(s.brand) + (bad ? '' : edge(s.brand)) + ';left:' + L + '%;width:' + W + '%"></button>' +
          (out ? '<span class="hpj-o" style="left:' + (L + W / 2) + '%" title="' + esc(outT) + '">▲</span>' : '');
      }
      function track(s, filterKey, label, kiosk, gap) {
        var m = D.mon[s.id], bars = '';
        var jobsBy = {};
        state(s.id).jobs.forEach(function (j) { jobsBy[j.key] = j; });
        if (m) m.runs.forEach(function (r) { if (filterKey == null || r.job === filterKey) bars += bar(s, jobsBy[r.job], r, false); });
        state(s.id).jobs.forEach(function (j) {
          if (j.running && j.started && (filterKey == null || j.key === filterKey)) bars += bar(s, j, {job: j.key, start: j.started}, true);
        });
        if (gap) bars += gap;
        var nowL = '<i class="hpj-now" style="left:' + pct(t.getTime()) + '%"></i>';
        return '<div class="hpj-tlr"><span class="hpj-lb hpj-src">' + dot(s.brand, kiosk) + esc(label) + '</span><div class="hpj-track">' + bars + nowL + '</div></div>';
      }
      srcs.forEach(function (s) {
        var d = state(s.id), down = d.error ? '<span class="hpj-gap" style="left:' + Math.max(0, d.lastOk ? pct(d.lastOk.getTime()) : 0) + '%;right:' + (100 - pct(t.getTime())) + '%" title="' + tr('nicht erreichbar') + '">' + tr('nicht erreichbar') + '</span>' : '';
        if (perJob && !d.error && d.jobs.length) {
          d.jobs.forEach(function (j) {
            var ps = j.paused && toDate(j.paused_since), gap = ps ? '<span class="hpj-gap" style="left:' + Math.max(0, pct(ps.getTime())) + '%;right:' + (100 - pct(t.getTime())) + '%" title="' + tr('pausiert') + '">' + tr('⏸ pausiert') + '</span>' : '';
            rows.push(track(s, j.key, j.name, s.kiosk, gap));
          });
        } else rows.push(track(s, null, s.name, s.kiosk, down));
      });
      var ax = '<div class="hpj-tlr hpj-ax"><span class="hpj-hidePh"></span><div class="hpj-axis">' + ticks + '<i class="hpj-now" style="left:' + pct(t.getTime()) +
        '%"></i><span class="hpj-nl" style="left:' + pct(t.getTime()) + '%">' + tr('jetzt') + '</span></div></div>';
      var seg = narrow ? '' : '<span class="hpj-sp"></span><span class="hpj-seg" role="radiogroup" aria-label="' + tr('Zeitraum') + '">' +
        '<button data-a="rng" data-v="24" class="' + (R === 24 ? 'on' : '') + '" role="radio" aria-checked="' + (R === 24) + '">24 h</button>' +
        '<button data-a="rng" data-v="168" class="' + (R === 168 ? 'on' : '') + '" role="radio" aria-checked="' + (R === 168) + '">' + tr('7 Tage') + '</button></span>';
      var b0 = srcs[0] ? srcs[0].brand : 'smart';
      var leg = '<div class="hpj-legend"><span><i style="background:' + col(b0) + edge(b0) + '"></i>' + tr('Lauf (Farbe der Marke)') + '</span>' +
        (srcs.some(function (s) { return s.kiosk; }) ? '<span><i class="hpj-kl" style="--c:' + col(b0) + '"></i>' + tr('Kiosk') + '</span>' : '') +
        '<span><i style="background:var(--hpj-err)"></i>' + tr('Fehler') + '</span><span>' + tr('▲ deutlich länger als üblich') + '</span><span><i style="border:1px dashed var(--hpj-muted)"></i>' + tr('keine Daten') + '</span></div>';
      var tip = null;
      S.bars.forEach(function (b) { if (b.id === S.sel) tip = b; });
      var tipH = '<div class="hpj-tip">' + (tip ? '<span>' + esc(tip.t) + '</span>' + (tip.log ? '<a href="#" data-a="barlog">' + tr('Läufe-Details ›') + '</a>' : '') :
        '<span class="hpj-muted">' + tr('Tipp auf einen Balken: Start, Dauer, Ergebnis.') + '</span>') + '</div>';
      var loading = srcs.some(function (s) { return !state(s.id).error && !D.mon[s.id]; });
      return '<h4>' + tr('Zeitstrahl') + ' <span class="hpj-n">· ' + tr(R === 24 ? 'letzte 24 h' : 'letzte 7 Tage') + '</span>' + seg + '</h4>' +
        (loading ? '<p class="hpj-hint">' + tr('Läufe werden geladen…') + '</p>' : '') + '<div class="hpj-tl">' + rows.join('') + ax + '</div>' + leg + tipH;
    }
    function metricsHtml(narrow) {
      var t = now(), rows = [], cut = false;
      srcs.forEach(function (s) {
        var m = D.mon[s.id];
        if (!m) return;
        var by = {}, old = m.runs.length ? toDate(m.runs[m.runs.length - 1].start) : null;
        // Stichprobe deckt den Vergleichszeitraum nicht ganz ab: Median-Trend weglassen
        var short = m.cut && old && old.getTime() > t.getTime() - 2 * S.per * 864e5;
        var partial = m.cut && old && old.getTime() > t.getTime() - S.per * 864e5;
        if (partial) cut = true;
        metrics(m.runs, t, S.per).forEach(function (r) { by[r.job] = r; });
        state(s.id).jobs.forEach(function (j) {
          var r = by[j.key] || {job: j.key, runs: 0, err: 0, med: null, p90: null, lastErr: null, te: '–', tm: '–'};
          var d = D.days[rk(s.id, j.key)];
          if (d) {
            var x = dayStats(d, t, S.per);
            r.runs = x.n; r.err = x.err; r.te = x.te;
            if (!r.lastErr && x.lastErrDay) r.lastDay = x.lastErrDay;
          }
          if (short) r.tm = '–';
          if (!r.runs) return;
          r.s = s;
          r.name = (srcs.length > 1 ? s.name + ' · ' : '') + j.name;
          rows.push(r);
        });
      });
      var key = {job: function (x) { return x.name; }, runs: function (x) { return x.runs; }, err: function (x) { return x.err; },
        med: function (x) { return x.med || 0; }, p90: function (x) { return x.p90 || 0; }}[S.sort];
      rows.sort(function (a, b) {
        var A = key(a), B = key(b), c = (A > B ? 1 : A < B ? -1 : 0) * S.dir;
        return c || ((b.p90 || 0) - (a.p90 || 0));
      });
      var fq = function (v) { return pc(dec(v, 1)); };
      var vs = tr('gegenüber den {n} Tagen davor', {n: S.per});
      var trd = function (x) { return x === '–' ? '' : '<span class="hpj-tr" title="' + vs + '">' + x + '</span>'; };
      var le = function (r) { return r.lastErr ? when(r.lastErr.start, t) + ' · ' + lastText(r.lastErr) : r.lastDay ? dLabel(fromKey(r.lastDay)) : '—'; };
      var seg = '<span class="hpj-sp"></span><span class="hpj-seg" role="radiogroup" aria-label="' + tr('Zeitraum Kennzahlen') + '">' +
        '<button data-a="per" data-v="7" class="' + (S.per === 7 ? 'on' : '') + '" role="radio" aria-checked="' + (S.per === 7) + '">' + tr('7 Tage') + '</button>' +
        '<button data-a="per" data-v="30" class="' + (S.per === 30 ? 'on' : '') + '" role="radio" aria-checked="' + (S.per === 30) + '">' + tr('30 Tage') + '</button></span>';
      var h = '<h4>' + tr('Kennzahlen') + ' <span class="hpj-n">· ' + tr('pro Job') + '</span>' + seg + '</h4>';
      var foot = '<p class="hpj-foot">' + tr('Trend {vs}. Bei Fehlerquote und Dauer heisst ↑ schlechter. Median = übliche Dauer, p90 = die langsamsten 10 %.', {vs: vs}) +
        (cut ? tr(' Median und p90 aus den letzten {n} Läufen der Quelle.', {n: num(SINCE_MAX)}) : '') + '</p>';
      if (!rows.length) return h + '<p class="hpj-hint">' + tr('Keine Läufe in diesem Zeitraum.') + '</p>';
      if (narrow) {
        return h + rows.map(function (r) {
          return '<div class="hpj-kzc"><div class="hpj-h hpj-src">' + dot(r.s.brand, r.s.kiosk) + esc(r.name) + '</div><dl>' +
            '<div><dt>' + tr('Läufe') + '</dt><dd>' + num(r.runs) + '</dd></div><div><dt>' + tr('Fehlerquote') + '</dt><dd>' + (r.err ? '<b>' + fq(r.err) + '</b>' : fq(0)) + trd(r.te) + '</dd></div>' +
            '<div><dt>' + tr('Median') + '</dt><dd>' + fdur(r.med) + trd(r.tm) + '</dd></div></dl></div>';
        }).join('') + foot;
      }
      var th = function (k, l, cls) {
        var on = S.sort === k;
        return '<th class="' + (cls || '') + '"><button data-a="sort" data-v="' + k + '" class="' + (on ? 'on' : '') + '" aria-sort="' + (on ? (S.dir < 0 ? 'descending' : 'ascending') : 'none') + '">' +
          l + (on ? (S.dir < 0 ? ' ▼' : ' ▲') : '') + '</button></th>';
      };
      return h + '<table class="hpj-kz"><thead><tr>' + th('job', tr('Job'), 'l') + th('runs', tr('Läufe')) + th('err', tr('Fehlerquote')) + th('med', tr('Median')) + th('p90', 'p90') +
        '<th class="l">' + tr('Letzter Fehler') + '</th></tr></thead><tbody>' + rows.map(function (r) {
          return '<tr><td><span class="hpj-src">' + dot(r.s.brand, r.s.kiosk) + esc(r.name) + '</span></td><td>' + num(r.runs) + '</td><td>' +
            (r.err ? '<b>' + fq(r.err) + '</b>' : fq(0)) + trd(r.te) + '</td><td>' + fdur(r.med) + trd(r.tm) + '</td><td>' + fdur(r.p90) + '</td>' +
            '<td class="hpj-le" title="' + esc(le(r)) + '">' + esc(le(r)) + '</td></tr>';
        }).join('') + '</tbody></table>' + foot;
    }
    function monBody(narrow) {
      var P = problems(view(), now());
      return head(P) + probList(P) + tiles() + timeline(narrow) + metricsHtml(narrow);
    }

    // ---------------------------------------------------------- Jobs-Liste
    function jobRow(s, j) {
      var st = statusOf(j), on = S.stack[S.stack.length - 1] === 'det' && S.sid === s.id && S.key === j.key, t = now();
      var nx = j.paused ? tr('—, pausiert') : j.next ? when(j.next, t) : '—';
      return '<div class="hpj-jr' + (on ? ' on' : '') + '" data-a="job" data-s="' + esc(s.id) + '" data-k="' + esc(j.key) + '"><div class="hpj-a"><b>' + esc(j.name) + '</b>' +
        badge(st) + pbtn('data-a="job" data-s="' + esc(s.id) + '" data-k="' + esc(j.key) + '" aria-label="' + tr('Details zu {n}', {n: esc(j.name)}) + '"') + '</div>' +
        '<div class="hpj-b">' + esc(freqL(j)) + tr(' · letzter Lauf ') + (j.last && j.last.start ? when(j.last.start, t) : '—') + tr(' · nächster ') + esc(nx) + '</div></div>';
    }
    function jobsBody() {
      var many = srcs.length > 1, ro = srcs.every(function (s) { return s.readOnly; });
      var list = srcs.map(function (s) {
        var d = state(s.id);
        var headH = many ? '<div class="hpj-jg">' + dot(s.brand, s.kiosk) + '<b>' + esc(s.name) + '</b><span class="hpj-muted">· ' +
          (d.error ? tr('nicht erreichbar') : plural(d.jobs.length, 'Job', 'Jobs')) + '</span></div>' : '';
        if (d.error) return headH + '<div class="hpj-jr hpj-off"><div class="hpj-a"><b>' + esc(s.name) + '</b>' + badge('down') + '</div><div class="hpj-b">' +
          esc(d.lastOk ? tr('letzte Antwort {t}', {t: when(d.lastOk, now())}) : d.error) + '</div></div>';
        if (!d.jobs.length) return headH + '<div class="hpj-jr hpj-off"><div class="hpj-b">' + tr('keine Jobs') + '</div></div>';
        return headH + d.jobs.map(function (j) { return jobRow(s, j); }).join('');
      }).join('');
      var who = o.intro || (many ? tr('Jobs von {a} und seinen Kiosken.', {a: esc(srcs[0].name)}) : tr('Jobs von {a}.', {a: esc(srcs[0] ? srcs[0].name : '')}));
      return '<p class="hpj-intro">' + who + tr(' Der Status zeigt das Ergebnis des letzten Laufs.') + (ro ? tr(' Nur zur Ansicht.') : '') + '</p><div class="hpj-jl">' + list + '</div>';
    }

    // ---------------------------------------------------------- Job-Detail
    function runRow(r, withDate, k, i) {
      var t = now(), st = toDate(r.start), running = !!r.running, id = k + '#' + i, open = S.open[id];
      var secs = running ? (t - st) / 1000 : r.secs;
      var res = running ? tr('läuft') : lastText(r);
      var log = running ? '<span></span>' : '<button class="hpj-lnk" data-a="log" data-v="' + esc(id) + '" aria-expanded="' + !!open + '">' + tr('Log ›') + '</button>';
      var body = '';
      if (open && !running) {
        var lines = [];
        if (r.trigger) lines.push('<li class="hpj-muted">' + tr('Auslöser: {x}', {x: esc(r.trigger)}) + (r.end ? tr(' · Ende {t}', {t: esc(when(r.end, t))}) : '') + '</li>');
        if (r.summary) lines.push('<li>' + esc(r.summary) + '</li>');
        (r.errors || []).forEach(function (e) { lines.push('<li class="hpj-err">' + esc(e) + '</li>'); });
        (r.details || []).forEach(function (e) { lines.push('<li>' + esc(e) + '</li>'); });
        body = '<ul class="hpj-log">' + (lines.join('') || '<li class="hpj-muted">' + tr('Keine weiteren Angaben.') + '</li>') + '</ul>';
      }
      return '<div class="hpj-rn">' + badge(running ? 'running' : runOk(r) ? 'ok' : 'error') + '<span class="hpj-tn">' + (st ? (withDate ? dLabel(st) + ' ' : '') + hm(st) : '—') + '</span>' +
        '<span class="hpj-m2" title="' + esc(res) + '">' + (running ? tr('seit {d}|dur', {d: dur(secs)}) : dur(secs)) + ' · ' + esc(res) + '</span>' + log + body + '</div>';
    }
    function runsUI(s, j) {
      var k = rk(s.id, j.key), t = now(), today = dayStart(t), first = addDays(today, -(KEEP - 1));
      var seg = '<span class="hpj-sp"></span><span class="hpj-seg" role="radiogroup" aria-label="' + tr('Läufe anzeigen') + '">' +
        '<button data-a="lv" data-v="last" class="' + (S.lv === 'last' ? 'on' : '') + '" role="radio" aria-checked="' + (S.lv === 'last') + '">' + tr('Letzte {n}', {n: LAST}) + '</button>' +
        '<button data-a="lv" data-v="day" class="' + (S.lv === 'day' ? 'on' : '') + '" role="radio" aria-checked="' + (S.lv === 'day') + '">' + tr('Tag wählen') + '</button></span>';
      var h = '<h4>' + tr('Läufe') + ' <span class="hpj-n">· ' + tr('{n} Tage aufbewahrt', {n: KEEP}) + '</span>' + seg + '</h4>';
      var days = D.days[k], total = days ? days.reduce(function (a, d) { return a + (d.runs || 0); }, 0) : null;
      if (S.lv === 'last') {
        var L = D.runs[k];
        if (!L) return h + '<p class="hpj-hint">' + tr('Läufe werden geladen…') + '</p>';
        var rows = L.slice(0, LAST);
        if (j.running && j.started) rows = [{running: true, start: j.started, job: j.key}].concat(rows);
        if (!rows.length) return h + '<p class="hpj-muted">' + tr('Noch keine Läufe.') + '</p>';
        var foot = total == null ? '' : total > L.length ? tr('Die letzten {n} von {t} Läufen der letzten {k} Tage. Ältere über «Tag wählen».', {n: LAST, t: num(total), k: KEEP})
          : tr('Alle {t} Läufe der letzten {k} Tage.', {t: num(total), k: KEEP});
        return h + '<div class="hpj-runs">' + rows.map(function (r, i) { return runRow(r, true, k, i); }).join('') + '</div>' + (foot ? '<p class="hpj-foot">' + foot + '</p>' : '');
      }
      var base = new Date(today.getFullYear(), today.getMonth() + S.mon, 1), y = base.getFullYear(), mo = base.getMonth();
      var nd = new Date(y, mo + 1, 0).getDate(), lead = (base.getDay() + 6) % 7, err = {};
      (days || []).forEach(function (d) { if (d.errors) err[d.day] = d.errors; });
      var g = (LANG === 'en' ? CW_EN : CW).map(function (d) { return '<span class="hpj-cw">' + d + '</span>'; }).join('') + new Array(lead + 1).join('<span></span>');
      for (var d = 1; d <= nd; d++) {
        var dt = new Date(y, mo, d), key = dayKey(dt), out = dt > today || dt < first, e = err[key] && !out;
        g += '<button class="hpj-cd' + (key === S.day ? ' on' : '') + (key === dayKey(today) ? ' td' : '') + (e ? ' e' : '') + '" data-a="day" data-v="' + key + '"' + (out ? ' disabled' : '') +
          ' aria-pressed="' + (key === S.day) + '" title="' + (out ? (dt > today ? tr('noch nicht') : tr('älter als {k} Tage, schon gelöscht', {k: KEEP})) : dLabel(dt) + (e ? tr(' · mit Fehler') : '')) + '">' + d + '</button>';
      }
      var minMon = Math.round((first.getFullYear() - today.getFullYear()) * 12 + first.getMonth() - today.getMonth());
      var cal = '<div class="hpj-cal"><div class="hpj-calh"><button data-a="mon" data-v="-1"' + (S.mon <= minMon ? ' disabled' : '') + ' aria-label="' + tr('Früherer Monat') + '">‹</button>' +
        '<b>' + (LANG === 'en' ? MONTHS_EN : MONTHS)[mo] + ' ' + y + '</b><button data-a="mon" data-v="1"' + (S.mon >= 0 ? ' disabled' : '') + ' aria-label="' + tr('Späterer Monat') + '">›</button></div><div class="hpj-calg">' + g + '</div>' +
        '<p class="hpj-hint"><span class="hpj-err">●</span>' + tr(' Tag mit Fehler · grau: älter als {k} Tage oder noch nicht', {k: KEEP}) + '</p></div>';
      var R = D.dayRuns[k + '@' + S.day];
      if (!R) return h + cal + '<p class="hpj-hint">' + tr('Läufe werden geladen…') + '</p>';
      var E = R.filter(function (r) { return !runOk(r); }).length;
      var ps = j.paused && toDate(j.paused_since);
      var list = R.length ? '<div class="hpj-runs">' + R.map(function (r, i) { return runRow(r, false, k + '@' + S.day, i); }).join('') + '</div>'
        : '<p class="hpj-muted">' + tr(ps && addDays(fromKey(S.day), 1) > ps ? 'Keine Läufe: pausiert.' : 'Keine Läufe an diesem Tag.') + '</p>';
      return h + cal + '<p class="hpj-dh"><b>' + dLabel(fromKey(S.day)) + '</b> · ' + plural(R.length, 'Lauf', 'Läufe') + (E ? ' · <span class="hpj-err">' + tr(E === 1 ? '{n} Fehler|1' : '{n} Fehler|n', {n: E}) + '</span>' : '') + '</p>' + list;
    }
    function notifyL(n) {
      if (!n) return tr('keine');
      return tr(n.err && n.ok ? 'bei Fehler und bei Erfolg' : n.err ? 'bei Fehler' : n.ok ? 'bei Erfolg' : 'keine');
    }
    function segB(v, label, mode, can) {
      var on = mode === v, off = !can || on || S.busy;
      return '<button class="' + (on ? 'on' : '') + '" role="radio" aria-checked="' + on + '" data-a="mode" data-v="' + v + '"' + (off ? ' disabled' : '') +
        (can ? '' : ' title="' + tr('Bei diesem Job nicht möglich') + '"') + '>' + tr(label) + '</button>';
    }
    function planUI(s, j) {
      var A = j.actions || [], t = now(), run = !!j.running, id = esc(s.id + '-' + j.key);
      if (!A.length) return '';
      var canF = A.indexOf('every') >= 0, canT = A.indexOf('at') >= 0, ctl = '';
      var mode = j.at || !canF ? 'fix' : 'freq', sw = canF && canT && !S.busy;
      if (mode === 'freq') {
        var opts = CHOICES.slice();
        if (j.every && opts.indexOf(j.every) < 0) opts.push(j.every);
        opts = opts.filter(function (m) { return (!j.min_every || m >= j.min_every) && (!j.max_every || m <= j.max_every) || m === j.every; }).sort(function (a, b) { return a - b; });
        ctl = '<select data-a="every" aria-label="' + tr('Häufigkeit') + '"' + (S.busy ? ' disabled' : '') + '>' + (j.every ? '' : '<option value="0" selected>' + tr('aus') + '</option>') +
          opts.map(function (m) { return '<option value="' + m + '"' + (m === j.every ? ' selected' : '') + '>' + everyL(m) + '</option>'; }).join('') + '</select>';
      } else {
        ctl = '<input type="time" data-a="at" value="' + esc(j.at || '') + '" aria-label="' + tr('Uhrzeit') + '"' + (S.busy ? ' disabled' : '') + '><span class="hpj-muted">' + tr('täglich') + '</span>';
      }
      var segH = canF || canT ? '<span class="hpj-seg" role="radiogroup" aria-label="' + tr('Art der Einplanung') + '">' +
        segB('freq', 'Häufigkeit', mode, sw || canF && canT) + segB('fix', 'Feste Uhrzeit', mode, sw || canF && canT) + '</span>' : '';
      var nx = j.paused ? '<b>' + tr('keiner') + '</b>' + tr(', pausiert') : j.next ? '<b>' + when(j.next, t) + '</b>' : '<b>' + tr('keiner') + '</b>';
      var hasP = A.indexOf('pause') >= 0, hasR = A.indexOf('run') >= 0;
      var btn = '<div class="hpj-btnrow">' + (hasP ? '<button data-a="pause"' + (S.busy ? ' disabled' : '') + '>' + tr(j.paused ? 'Fortsetzen' : 'Pausieren') + '</button>' : '') +
        '<span class="hpj-sp"></span>' + (hasR ? '<button class="pri" data-a="run"' + (run || S.busy || j.paused ? ' disabled' : '') + (run ? ' aria-describedby="hpj-rw-' + id + '"' : j.paused ? ' aria-describedby="hpj-pz-' + id + '"' : '') + '>' + tr('Jetzt starten') + '</button>' : '') + '</div>' +
        (run && j.started ? '<p class="hpj-hint hpj-right" id="hpj-rw-' + id + '">' + tr('Läuft gerade, seit {t}.', {t: hm(toDate(j.started))}) + '</p>' : '') +
        (j.paused ? '<p class="hpj-hint" id="hpj-pz-' + id + '">' + tr('Pausiert: Der Job läuft weder nach Plan noch von Hand. Es gibt keine Warnung «Überfällig» oder «Hängt». Die Pause bleibt auch nach einem Neustart.') + '</p>' : '');
      return '<h4>' + tr('Einplanung') + '</h4>' + (segH || ctl ? '<div class="hpj-plan">' + segH + ctl + '</div>' : '<p class="hpj-hint">' + esc(freqL(j)) + '</p>') +
        '<p class="hpj-hint">' + tr('Nächster Lauf: ') + nx + ((canF || canT) ? tr(' · Änderungen gelten sofort.') : '') + '</p>' + btn;
    }
    function detailBody(s, j) {
      var t = now(), st = statusOf(j), last = j.last, ro = s.readOnly;
      var ps = j.paused ? '<br><span class="hpj-muted hpj-small">' + tr('pausiert') + (j.paused_since ? ' ' + tr('seit {t}', {t: esc(when(j.paused_since, t))}) : '') + (j.paused_by ? ' · ' + esc(j.paused_by) : '') + '</span>' : '';
      var lastH = last && last.start ? esc(when(last.start, t)) + ' <span class="hpj-muted">· ' + dur(last.secs) + '</span><br>' + esc(lastText(last)) : tr('noch keiner');
      if (j.running && j.started) lastH = esc(when(j.started, t)) + ' <span class="hpj-muted">· ' + tr('läuft seit {d}', {d: dur((t - toDate(j.started)) / 1000)}) + '</span>' + (last ? '<br><span class="hpj-muted">' + tr('davor: {x}', {x: esc(lastText(last))}) + '</span>' : '');
      var notify = o.onSettings ? notifyL(j.notify) + ' · <a href="#" data-a="settings">' + tr('in den Einstellungen ändern') + '</a>' : notifyL(j.notify);
      var top = '<p class="hpj-hint hpj-first">' + dot(s.brand, s.kiosk) + tr(' Quelle: ') + '<b>' + esc(s.name) + '</b>' + (s.kiosk && s.of ? tr(' · Kiosk von {x}', {x: esc(s.of)}) : '') + '</p>' +
        (j.desc ? '<p class="hpj-intro">' + esc(j.desc) + '</p>' : '') +
        '<dl class="hpj-kv"><dt>' + tr('Status') + '</dt><dd>' + badge(st) + ps + '</dd><dt>' + tr('Letzter Lauf') + '</dt><dd>' + lastH + '</dd>' +
        (j.notify ? '<dt>' + tr('Meldungen') + '</dt><dd>' + notify + '</dd>' : '') +
        (ro ? '<dt>' + tr('Einplanung') + '</dt><dd>' + esc(freqL(j)) + (j.next ? tr(' · nächster Lauf {t}', {t: esc(when(j.next, t))}) : '') + '</dd>' : '') + '</dl>' +
        (ro ? '<p class="hpj-hint">' + tr('Nur zur Ansicht. Einplanung ändern, Pausieren und Jetzt starten kommen später.') + '</p>' : '');
      var msg = S.msg ? '<p class="hpj-msg hpj-err" role="alert">' + esc(S.msg) + '</p>' : '';
      return top + (ro ? '' : planUI(s, j)) + msg + runsUI(s, j);
    }

    // ---------------------------------------------------------- Blades
    var BLADE_W = 440, BLADE_GAP = 12;  // gleich wie .hpj-blade{width} und .hpj-blades{gap} in hp-jobs.css
    function width() { return (o.blades && o.blades.clientWidth) || 1280; }
    // Modus der Blades aus der Breite: ein Blade unter 2 × Blade-Breite + Lücke, schmale Monitor-Ansicht unter 600 px
    function mode() { var w = width(); return (w < 2 * BLADE_W + BLADE_GAP ? 'one' : 'two') + (w < 600 ? '-narrow' : ''); }
    var shown = '';  // Modus der zuletzt gezeichneten Blades
    function blade(i, title, sub, body, wide, one, path) {
      // B6: eigenes Blade hat rechts «✕»; «‹» nur im Ein-Blade-Modus für den Schritt zurück im selben Blade (nicht auf der ersten Ebene)
      var up = one && i > 0;
      // Option done: 'wide' oder {wide, cls}; cls gibt dem Knopf «Fertig» die Klasse der Marke (wie pane.cls)
      var dn = o.done === 'wide' ? {wide: true} : (o.done && typeof o.done === 'object' ? o.done : {});
      var back = up ? '<button class="hpj-back" data-a="back" aria-label="' + tr('Zurück') + '">‹</button>' : '';
      var x = up ? '' : '<button class="hpj-x" data-a="close" data-v="' + i + '" aria-label="' + tr('Schliessen') + '">' + esc(o.close || '✕') + '</button>';
      var h = '<h2>' + esc(title) + (sub ? '<small>' + esc(sub) + '</small>' : '') + '</h2>';
      // Pfad steht klein über dem Titel im Blade-Kopf, damit die Oberkante gleich bleibt wie bei den Panels der Marke.
      // Eigene Zeile im Kopf (umbrechendes Flex), ‹ Titel ✕ bleiben darunter auf einer Zeile und mittig zum Titel
      return '<section class="hpj-blade' + (wide ? ' wide' : '') + '" data-i="' + i + '" aria-label="' + esc(title) + '"><div class="hpj-bhd">' + (path || '') + back +
        h + x + '</div><div class="hpj-bb">' + body + '</div>' +
        // Fussleiste B7: «Fertig» schliesst das Blade, normaler Knopf (Entscheid 67, 179); im Vollbild per CSS aus
        '<div class="hpj-ft doneRow' + (dn.wide ? ' hpj-ft--wide' : '') + '"><button' + (dn.cls ? ' class="hpj-own ' + esc(dn.cls) + '"' : '') + ' data-a="close" data-v="' + i + '">' + tr('Fertig') + '</button></div></section>';
    }
    function title(v) {
      if (v === 'mon') return tr('Monitor');
      if (v === 'det') { var j = job(S.sid, S.key); return j ? j.name : tr('Job'); }
      return tr('Jobs');
    }
    function renderBlades() {
      var el = o.blades;
      if (!el) return;
      if (!S.stack.length) { el.innerHTML = ''; shown = ''; return; }
      // ein Blade, sobald zwei Blades nicht nebeneinander passen (2 × Blade-Breite + Lücke, wie in hp-jobs.css); sonst läuft die Seite quer über
      if (!el.firstChild) el.innerHTML = '<div class="hpj"></div>';  // leer ist der Behälter ausgeblendet (.hpj-host:empty): erst sichtbar machen, dann messen
      var m = mode(), one = m.indexOf('one') === 0, narrow = m.indexOf('-narrow') > 0, cols = one ? 1 : 2;
      shown = m;
      var keep = {};
      Array.prototype.forEach.call(el.querySelectorAll('.hpj-blade'), function (b) {
        var r = b.querySelector('.hpj-runs');
        keep[b.getAttribute('data-i')] = [b.querySelector('.hpj-bb').scrollTop, r ? r.scrollTop : 0];
      });
      var from = Math.max(0, S.stack.length - cols), html = '', path = '';
      if (from > 0 && o.path !== false) {
        path = '<nav class="hpj-path" aria-label="' + tr('Pfad') + '"><a href="#" data-a="start">' + tr('Start') + '</a>' + S.stack.map(function (v, i) {
          // gleicher Titel zweimal hintereinander (Hub und Liste heissen beide «Jobs»): nur die tiefere Stufe zeigen
          return i < from && !(i + 1 < from && title(S.stack[i + 1]) === title(v)) ? '<span class="hpj-muted">›</span><a href="#" data-a="path" data-v="' + i + '">' + esc(title(v)) + '</a>' : '';
        }).join('') + '</nav>';
      }
      for (var i = from; i < S.stack.length; i++) {
        var v = S.stack[i];
        if (v === 'hub') html += blade(i, tr('Jobs'), '', hubBody(), false, one, i === from ? path : '');
        else if (v === 'jobs') html += blade(i, tr('Jobs'), '', jobsBody(), false, one, i === from ? path : '');
        else if (v === 'mon') html += blade(i, tr('Monitor'), '', monBody(narrow), true, one, i === from ? path : '');
        else if (v === 'det') {
          var s = src(S.sid), j = job(S.sid, S.key);
          var pp = i === from ? path : '';
          html += j ? blade(i, j.name, tr('Job · {s}', {s: s.name}), detailBody(s, j), false, one, pp)
            : blade(i, tr('Job'), '', '<p class="hpj-muted">' + tr('Diesen Job gibt es nicht mehr.') + '</p>', false, one, pp);
        }
      }
      el.innerHTML = '<div class="hpj' + (one ? ' hpj--one' : '') + '"><div class="hpj-blades">' + html + '</div></div>';
      Array.prototype.forEach.call(el.querySelectorAll('.hpj-blade'), function (b) {
        var k = keep[b.getAttribute('data-i')], r = b.querySelector('.hpj-runs');
        if (!k) return;
        b.querySelector('.hpj-bb').scrollTop = k[0];
        if (r) r.scrollTop = k[1];
      });
      fit();
      axisFit();
    }
    // Zeitachse: Beschriftungen nach Platz ausdünnen (mind. 48 px Abstand, nie über «jetzt»)
    function axisFit() {
      if (dead || !o.blades || !o.blades.querySelectorAll) return;
      Array.prototype.forEach.call(o.blades.querySelectorAll('.hpj-axis'), function (ax) {
        var nl = ax.querySelector('.hpj-nl'), ls = ax.querySelectorAll('span:not(.hpj-nl)');
        if (!ax.getBoundingClientRect) return;
        Array.prototype.forEach.call(ls, function (l) { l.style.visibility = ''; });
        var A = ax.getBoundingClientRect(), stop = nl ? nl.getBoundingClientRect().left - 6 : A.right, last = -1e9, lastC = -1e9;
        Array.prototype.forEach.call(ls, function (l) {
          var r = l.getBoundingClientRect(), c = (r.left + r.right) / 2;
          if (r.left < A.left - 2 || r.right > stop || r.left < last + 6 || c - lastC < 48) { l.style.visibility = 'hidden'; return; }
          last = r.right; lastC = c;
        });
      });
    }
    // Wechselt der Modus beim Ziehen des Fensters (über/unter 892 px oder 600 px), Blades neu zeichnen; sonst nur anpassen
    function onResize() {
      if (!dead && S.stack.length && o.blades && mode() !== shown) { renderBlades(); return; }
      fit(); axisFit();
    }
    // B6: Blade so hoch wie die Panels der Marke (--hpj-top, sonst --paneTop). Nur mit Option fit misst der
    // Baustein die Oberkante der Blades selbst (höchstens 160 px, darunter hilft das Kleben beim Scrollen)
    function fit() {
      var g = o.blades && o.blades.querySelector && o.blades.querySelector('.hpj-blades');
      if (dead || !o.fit || !g || !g.getBoundingClientRect || !root.getComputedStyle) return;
      if (root.getComputedStyle(o.blades).getPropertyValue('--hpj-top').trim()) return;
      var t = g.getBoundingClientRect().top + (root.scrollY || 0);
      g.style.setProperty('--hpj-top', Math.round(Math.min(160, Math.max(0, t))) + 'px');
    }
    function render() {
      if (dead) return;
      useLang();
      var ae = root.document && root.document.activeElement;
      if (ae && o.blades && o.blades.contains(ae) && (ae.tagName === 'SELECT' || ae.tagName === 'INPUT')) return;  // nicht unter der Hand neu zeichnen
      if (o.box) o.box.innerHTML = boxHtml();
      if (o.row) o.row.innerHTML = rowHtml();
      renderBlades();
      if (o.onChange) o.onChange({stack: S.stack.slice(), job: S.key ? {source: S.sid, key: S.key} : null});
    }

    // ---------------------------------------------------------- Navigation
    function setStack(st) {
      var was = S.stack.length;
      S.stack = st;
      S.msg = null;
      if (!was && st.length && o.onOpen) o.onOpen();
      if (was && !st.length && o.onClose) o.onClose();
      if (st.indexOf('mon') >= 0) loadMon(false).then(render);
      render();
    }
    function openJob(sid, key) {
      var i = Math.max(S.stack.indexOf('jobs'), S.stack.indexOf('mon'));
      var base = i >= 0 ? S.stack.slice(0, i + 1) : ['hub', 'jobs'];
      if (S.sid !== sid || S.key !== key) { S.lv = 'last'; S.day = null; S.mon = 0; S.open = {}; }
      S.sid = sid; S.key = key;
      setStack(base.concat('det'));
      loadRuns(sid, key).then(render);
    }
    function post(what, body) {
      var s = src(S.sid), key = S.key;
      if (!s || s.readOnly) return Promise.resolve();
      useLang();
      S.busy = true; S.msg = null; render();
      return Promise.resolve().then(function () {
        return get(s.base + '/' + encodeURIComponent(key) + '/' + what, {method: 'POST', body: JSON.stringify(body || {})});
      }).then(function () { return loadStatus(); }, function (e) { S.msg = msgOf(e); })
        .then(function () { S.busy = false; render(); });
    }
    function onClick(e) {
      var b = e.target.closest ? e.target.closest('[data-a]') : null;
      if (!b || b.disabled) return;
      var a = b.getAttribute('data-a'), v = b.getAttribute('data-v');
      if (a === 'every' || a === 'at') return;
      if (b.tagName === 'A') e.preventDefault();
      e.stopPropagation();
      if (a === 'hub') setStack(S.stack.length ? [] : ['hub']);
      else if (a === 'go') setStack(['hub', v]);
      else if (a === 'job') openJob(b.getAttribute('data-s'), b.getAttribute('data-k'));
      else if (a === 'close') setStack(S.stack.slice(0, +v));
      else if (a === 'back') setStack(S.stack.slice(0, -1));
      else if (a === 'path') setStack(S.stack.slice(0, +v + 1));
      else if (a === 'start') setStack([]);
      else if (a === 'settings') { if (o.onSettings) o.onSettings(); }
      else if (a === 'lv') {
        S.lv = v;
        if (v === 'day') { if (!S.day) S.day = dayKey(now()); loadDay(S.sid, S.key, S.day).then(render); }
        render();
      } else if (a === 'mon') { S.mon = Math.min(0, S.mon + +v); render(); }
      else if (a === 'day') { S.day = v; S.open = {}; loadDay(S.sid, S.key, v).then(render); render(); }
      else if (a === 'log') { S.open[v] = !S.open[v]; render(); }
      else if (a === 'rng') { S.rng = +v; S.sel = null; loadMon(false).then(render); render(); }
      else if (a === 'per') { S.per = +v; loadMon(false).then(render); render(); }
      else if (a === 'sort') { if (S.sort === v) S.dir *= -1; else { S.sort = v; S.dir = v === 'job' ? 1 : -1; } render(); }
      else if (a === 'bar') { var x = S.bars[+b.getAttribute('data-i')]; S.sel = x ? x.id : null; render(); }
      else if (a === 'barlog') {
        var t = null;
        S.bars.forEach(function (x) { if (x.id === S.sel) t = x; });
        if (t) { openJob(t.sid, t.key); S.lv = 'day'; S.day = t.day; S.mon = Math.round((fromKey(t.day).getFullYear() - now().getFullYear()) * 12 + fromKey(t.day).getMonth() - now().getMonth()); loadDay(t.sid, t.key, t.day).then(render); }
      } else if (a === 'pause') { var j = job(S.sid, S.key); if (j) post('pause', {paused: !j.paused}); }
      else if (a === 'run') post('run');
      else if (a === 'mode') { if (v === 'fix') post('at', {at: null}); else post('every', {minutes: null}); }
      else if (a === 'full') {
        var d = root.document, bl = b.closest('.hpj-blade');
        if (d.fullscreenElement) d.exitFullscreen(); else if (bl && bl.requestFullscreen) bl.requestFullscreen().then(render, function () {});
      }
    }
    function onChange(e) {
      var a = e.target.getAttribute && e.target.getAttribute('data-a');
      if (a === 'every') { e.target.blur(); post('every', {minutes: +e.target.value}); }
      else if (a === 'at' && /^\d\d:\d\d$/.test(e.target.value)) { e.target.blur(); post('at', {at: e.target.value}); }
    }
    function tick() {
      useLang();
      return loadStatus().then(function () {
        var w = [];
        if (S.stack.indexOf('mon') >= 0) w.push(loadMon(true));
        if (S.stack[S.stack.length - 1] === 'det') {
          if (S.lv === 'last') w.push(loadRuns(S.sid, S.key));
          else if (S.day === dayKey(now())) w.push(loadDay(S.sid, S.key, S.day));
        }
        return Promise.all(w);
      }).then(render);
    }

    if (o.box) o.box.addEventListener('click', onClick);
    if (o.row) o.row.addEventListener('click', onClick);
    // B6 «Keine Lücke unter den Blades» (GD 07.12.2026): leerer Behälter ausgeblendet, sonst kommt ein Gap der Spalte dazu
    if (o.blades && o.blades.classList) o.blades.classList.add('hpj-host');
    if (o.blades) { o.blades.addEventListener('click', onClick); o.blades.addEventListener('change', onChange); }
    if (root.document) root.document.addEventListener('fullscreenchange', function () { render(); });
    if (root.addEventListener) root.addEventListener('resize', onResize);
    // Breite des Behälters ändert sich auch ohne Fenster-resize (z.B. Startspalte der Marke ein/aus): beobachten.
    // Neu gezeichnet wird nur bei Moduswechsel (Anzahl Blades, ‹/✕ und Pfad hängen am Modus, eine Klasse allein reicht nicht)
    var ro = root.ResizeObserver && o.blades ? new root.ResizeObserver(function () { onResize(); }) : null;
    if (ro) ro.observe(o.blades);
    // B6: Esc schliesst das oberste Blade (nicht im Vollbild, nicht bei offenem Dialog, nicht wenn die Marke Esc schon behandelt hat)
    function onKey(e) {
      var d = root.document;
      if (e.key !== 'Escape' || e.defaultPrevented || !S.stack.length || d.fullscreenElement || (d.querySelector && d.querySelector('dialog[open]'))) return;
      e.preventDefault();
      setStack(S.stack.slice(0, -1));
    }
    if (root.document && o.blades) root.document.addEventListener('keydown', onKey);
    render();
    var ready = tick();
    if (o.refresh !== 0) timer = setInterval(tick, o.refresh || TICK);

    return {
      ready: ready,
      refresh: tick,
      render: render,
      open: function (v, sid, key) {
        if (v === 'det') openJob(sid || srcs[0].id, key);
        else setStack(v ? ['hub', v].filter(function (x, i, a) { return a.indexOf(x) === i; }) : ['hub']);
      },
      close: function () { setStack([]); },
      summary: summary,
      state: function () { return {stack: S.stack.slice(), source: S.sid, job: S.key}; },
      destroy: function () {
        dead = true;
        if (timer) clearInterval(timer);
        if (root.removeEventListener) root.removeEventListener('resize', onResize);
        if (ro) ro.disconnect();
        if (root.document && o.blades) root.document.removeEventListener('keydown', onKey);
        if (o.box) { o.box.removeEventListener('click', onClick); o.box.innerHTML = ''; }
        if (o.row) { o.row.removeEventListener('click', onClick); o.row.innerHTML = ''; }
        if (o.blades) { o.blades.removeEventListener('click', onClick); o.blades.removeEventListener('change', onChange); o.blades.innerHTML = ''; if (o.blades.classList) o.blades.classList.remove('hpj-host'); }
      }
    };
  }

  root.hpJobs = {
    version: 1, create: create,
    _t: {esc: esc, when: when, dur: dur, fdur: fdur, everyL: everyL, freqL: freqL, statusOf: statusOf, lastText: lastText,
      problems: problems, severity: severity, metrics: metrics, dayStats: dayStats, localIso: localIso, dayKey: dayKey, STEP: STEP, ST: ST,
      badge: badge, plural: plural, num: num, dLabel: dLabel, tr: tr, EN: EN, langOf: langOf,
      setLang: function (l) { LANG = langOf(l); return LANG; }}
  };
})(typeof window !== 'undefined' ? window : globalThis);
