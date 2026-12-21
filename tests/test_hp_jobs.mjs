// Tests für app/hp-jobs.js (node --test tests/test_hp_jobs.mjs). Byte-gleiche Kopien in allen Marken.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import vm from 'node:vm';

const here = dirname(fileURLToPath(import.meta.url));
const src = readFileSync(join(here, '..', 'app', 'hp-jobs.js'), 'utf8');

function load() {
  const win = {};
  win.globalThis = win;
  vm.runInNewContext(src, { window: win, globalThis: win });
  return win.hpJobs;
}
const H = load();
const T = H._t;
const NOW = new Date(2026, 11, 4, 14, 0, 0);  // Fr 04.12.2026 14:00 lokal
const at = (d, h, m = 0) => new Date(2026, 11, d, h, m, 0).toISOString();

function el(w = 1280) {
  return {
    innerHTML: '', clientWidth: w, ls: {},
    addEventListener(t, f) { this.ls[t] = f; }, removeEventListener() {},
    querySelectorAll() { return []; }, contains() { return false; },
  };
}
const tick = () => new Promise((r) => setTimeout(r, 0));

const JOBS = [
  { key: 'scan', name: 'Ordner scannen', kind: 'takt', every: 15, status: 'ok', next: at(4, 14, 15),
    last: { start: at(4, 13, 45), secs: 42, ok: true, summary: '12 neue Bilder' }, actions: ['run', 'every', 'pause'], notify: { ok: false, err: true } },
  { key: 'render', name: 'Collagen rendern', kind: 'fest', every: 1440, at: '03:00', status: 'error', next: at(5, 3),
    last: { start: at(4, 3), secs: 600, ok: false, errors: ['Immich antwortet nicht'] }, errors: ['Immich antwortet nicht'], actions: ['run', 'at', 'pause'] },
  { key: 'sync', name: 'Abgleich', kind: 'takt', every: 60, status: 'ok', paused: true, paused_since: at(3, 9), paused_by: 'roger', next: null,
    last: { start: at(3, 8), secs: 5, ok: true }, actions: ['run', 'every', 'pause'] },
];

function fakeFetch(map, calls) {
  return (url, opts) => {
    calls.push([url, opts && opts.method || 'GET', opts && opts.body]);
    const path = url.split('?')[0];
    if (map[path] instanceof Error) return Promise.reject(map[path]);
    return Promise.resolve(map[path] || { runs: [], days: [] });
  };
}

test('Texte: Dauer, Häufigkeit, Zeitpunkt', () => {
  assert.equal(T.dur(42), '42 s');
  assert.equal(T.dur(125), '2:05 min');
  assert.equal(T.dur(3 * 3600 + 20 * 60), '3 h 20 min');
  assert.equal(T.dur(null), '—');
  assert.equal(T.everyL(15), 'alle 15 Minuten');
  assert.equal(T.everyL(60), 'jede Stunde');
  assert.equal(T.everyL(120), 'alle 2 Stunden');
  assert.equal(T.everyL(2880), 'alle 2 Tage');
  assert.equal(T.everyL(0), 'aus');
  assert.equal(T.freqL({ at: '03:00', every: 1440 }), 'täglich 03:00');
  assert.equal(T.freqL({ kind: 'extern', every: 0 }), 'wird von aussen gestartet');
  assert.equal(T.when(at(4, 9, 5), NOW), 'heute 09:05');
  assert.equal(T.when(at(3, 9, 5), NOW), 'gestern 09:05');
  assert.equal(T.when(at(5, 3), NOW), 'morgen 03:00');
  assert.equal(T.when(at(1, 3), NOW), 'Di 01.12. 03:00');
  assert.equal(T.localIso(new Date(2026, 0, 2, 3, 4, 5)), '2026-01-02T03:04:05');
  assert.equal(T.esc('<a href="x">&'), '&lt;a href=&quot;x&quot;&gt;&amp;');
});

test('Status: läuft vor pausiert vor Status, off heisst «aus»', () => {
  assert.equal(T.statusOf({ status: 'error', running: true }), 'running');
  assert.equal(T.statusOf({ status: 'error', paused: true }), 'pause');
  assert.equal(T.statusOf({ status: 'late' }), 'late');
  assert.equal(T.statusOf({ status: 'gibtsnicht' }), 'ok');
  assert.deepEqual([...T.ST.off], ['off', 'aus']);  // eigene ruhige Klasse, nicht wie pausiert (Entscheid 176)
  assert.equal(T.lastText({ ok: false, errors: ['kaputt'], summary: 'x' }), 'kaputt');
  assert.equal(T.lastText({ ok: true, summary: '3 Bilder' }), '3 Bilder');
});

test('Probleme: Reihenfolge Fehler, Überfällig, nicht erreichbar, Rückstand', () => {
  const P = T.problems([
    { id: 'a', name: 'A', jobs: [{ key: 'b', name: 'B', status: 'behind', behind: '40 offen' }, { key: 'p', name: 'P', status: 'error', paused: true }] },
    { id: 'k', name: 'Kiosk', error: 'HTTP 502', lastOk: new Date(2026, 11, 4, 13, 10) },
    { id: 'c', name: 'C', jobs: [{ key: 'e', name: 'E', status: 'error', errors: ['weg'] }, { key: 'l', name: 'L', status: 'late', next: at(4, 12) }] },
  ], NOW);
  assert.deepEqual([...P].map((p) => p.s), ['error', 'late', 'down', 'behind']);
  assert.equal(P[0].what, 'weg');
  assert.match(P[1].what, /fällig war er um 12:00/);
  assert.equal(P[2].t, 'seit 13:10');
  assert.equal(T.severity(P), 'err');
  assert.equal(T.severity(P.slice(3)), 'warn');
  assert.equal(T.severity(P.slice(2, 3)), 'muted');
  assert.equal(T.severity([]), 'ok');
});

test('Kennzahlen: Anzahl, Fehlerquote, Median, p90, Trend', () => {
  const runs = [];
  for (let i = 0; i < 10; i++) runs.push({ job: 'x', start: at(3, 1 + i), secs: 10 * (i + 1), ok: i !== 9 });
  for (let i = 0; i < 4; i++) runs.push({ job: 'x', start: new Date(2026, 10, 30 - i, 5).toISOString(), secs: 20, ok: true });
  runs.push({ job: 'x', start: new Date(2026, 10, 20).toISOString(), secs: 999, ok: false });  // vor beiden Zeiträumen
  const [m] = T.metrics(runs, NOW, 3);
  assert.equal(m.runs, 10);
  assert.equal(m.err, 10);
  assert.equal(m.med, 50);
  assert.equal(m.p90, 90);
  assert.equal(m.lastErr.secs, 100);
  assert.equal(m.te, '↑ 10,0 Pkt.');
  assert.equal(m.tm, '↑ 150 %');
});

test('Tageszahlen: Läufe und Fehlerquote genau, Trend, letzter Fehlertag', () => {
  const days = [
    { day: '2026-12-05', runs: 9, errors: 9 },  // Zukunft, zählt nicht
    { day: '2026-12-04', runs: 96, errors: 0 }, { day: '2026-12-03', runs: 96, errors: 2 }, { day: '2026-12-02', runs: 96, errors: 0 },
    { day: '2026-12-01', runs: 96, errors: 0 }, { day: '2026-11-30', runs: 96, errors: 0 }, { day: '2026-11-29', runs: 96, errors: 4 },
    { day: '2026-11-27', runs: 50, errors: 50 },  // ausserhalb von 2 × 3 Tagen
  ];
  const x = T.dayStats(days, NOW, 3);
  assert.equal(x.n, 288);
  assert.equal(x.lastErrDay, '2026-12-03');
  assert.equal(x.pn, 288);
  assert.equal(x.pe, 4);
  assert.equal(x.te, '↓ 0,7 Pkt.');
});

test('Box und Hub: Zusammenfassung, Monitor- und Jobs-Zeile', async () => {
  const box = el(), blades = el(), calls = [];
  const j = H.create({ sources: [{ id: 'c', name: 'Collage', base: '/api/jobs' }], box, blades, refresh: 0, now: () => NOW,
    fetch: fakeFetch({ '/api/jobs': { jobs: JOBS } }, calls) });
  await j.ready;
  assert.match(box.innerHTML, /1 Problem<\/span> · 3 Jobs/);
  j.open();
  assert.match(blades.innerHTML, /Monitor/);
  assert.match(blades.innerHTML, /3 Jobs · <span class="hpj-err">1 mit Fehler<\/span> · 1 pausiert/);
  // B7 (Entscheid 179): Fussleiste mit «Fertig», normaler Knopf, schliesst das Blade
  assert.match(blades.innerHTML, /<div class="hpj-ft doneRow"><button data-a="close" data-v="0">Fertig<\/button><\/div><\/section>/);
  j.destroy();
});

test('Administration (O11): Zeile «Jobs» und summary() mit Problemen', async () => {
  const row = el(), blades = el(), calls = [];
  const j = H.create({ sources: [{ id: 'c', name: 'Collage', base: '/api/jobs' }], row, blades, refresh: 0, now: () => NOW,
    fetch: fakeFetch({ '/api/jobs': { jobs: JOBS } }, calls) });
  assert.deepEqual({ ...j.summary() }, { loaded: false, n: 0, level: 'ok', jobs: 0, area: 'Jobs' });
  await j.ready;
  assert.match(row.innerHTML, /^<div class="hpj-box hpj-arow"><div class="hpj-brow" data-a="hub"><span class="hpj-bl">Jobs<\/span>/);
  assert.match(row.innerHTML, /<p class="hpj-sum"><span class="hpj-err">1 Problem<\/span> · 3 Jobs<\/p>/);
  assert.deepEqual({ ...j.summary() }, { loaded: true, n: 1, level: 'err', jobs: 3, area: 'Jobs' });
  row.ls.click({ target: { closest: () => ({ getAttribute: (k) => (k === 'data-a' ? 'hub' : null), tagName: 'DIV' }) }, stopPropagation() {} });
  assert.match(row.innerHTML, /hpj-brow on/);
  assert.match(blades.innerHTML, /Monitor/);
  j.destroy();
  assert.equal(row.innerHTML, '');
});

test('Administration: ohne Probleme level ok, nur Rückstand level warn', async () => {
  const ok = [JOBS[0]], warn = [JOBS[0], { ...JOBS[0], key: 'b', status: 'behind', behind: '3 offen' }];
  for (const [jobs, level, n] of [[ok, 'ok', 0], [warn, 'warn', 1]]) {
    const row = el(), j = H.create({ sources: [{ id: 'c', name: 'C', base: '/api/jobs' }], row, blades: el(), refresh: 0, now: () => NOW,
      fetch: fakeFetch({ '/api/jobs': { jobs } }, []) });
    await j.ready;
    assert.equal(j.summary().level, level);
    assert.equal(j.summary().n, n);
    if (!n) assert.match(row.innerHTML, /Keine Probleme · 1 Job/);
    j.destroy();
  }
});

test('B6 schmal (Puzzle): erstes Blade «✕» rechts, «‹» erst ab Ebene 2; Esc schliesst; done wide', async () => {
  const doc = { ls: {}, fullscreenElement: null, addEventListener(t, f) { this.ls[t] = f; }, removeEventListener(t) { delete this.ls[t]; } };
  const win = { document: doc };
  win.globalThis = win;
  vm.runInNewContext(src, { window: win, globalThis: win });
  const row = el(), blades = el(500);
  const j = win.hpJobs.create({ sources: [{ id: 'c', name: 'C', base: '/api/jobs' }], row, blades, refresh: 0, now: () => NOW, done: 'wide',
    fetch: fakeFetch({ '/api/jobs': { jobs: JOBS } }, []) });
  await j.ready;
  j.open();
  assert.match(blades.innerHTML, /hpj--one/);
  assert.match(blades.innerHTML, /class="hpj-x" data-a="close" data-v="0"/);
  assert.doesNotMatch(blades.innerHTML, /hpj-back/);
  assert.match(blades.innerHTML, /hpj-ft doneRow hpj-ft--wide/);
  j.open('mon');
  assert.match(blades.innerHTML, /hpj-back/);
  let prevented = false;
  doc.ls.keydown({ key: 'Escape', defaultPrevented: false, preventDefault() { prevented = true; } });
  assert.ok(prevented);
  assert.deepEqual([...j.state().stack], ['hub']);
  doc.fullscreenElement = {};
  doc.ls.keydown({ key: 'Escape', defaultPrevented: false, preventDefault() {} });
  assert.deepEqual([...j.state().stack], ['hub']);  // im Vollbild beendet Esc nur das Vollbild
  doc.fullscreenElement = null;
  doc.ls.keydown({ key: 'Escape', defaultPrevented: true, preventDefault() {} });
  assert.deepEqual([...j.state().stack], ['hub']);  // Marke hat Esc schon behandelt
  doc.ls.keydown({ key: 'Escape', defaultPrevented: false, preventDefault() {} });
  assert.deepEqual([...j.state().stack], []);
  j.destroy();
  assert.equal(doc.ls.keydown, undefined);
  const b2 = el(), j2 = H.create({ sources: [{ id: 'c', name: 'C', base: '/api/jobs' }], blades: b2, refresh: 0, now: () => NOW,
    fetch: fakeFetch({ '/api/jobs': { jobs: JOBS } }, []) });
  await j2.ready; j2.open();
  assert.match(b2.innerHTML, /<div class="hpj-ft doneRow"><button/);  // Vorgabe: klein rechts
  j2.destroy();
});

test('Knopf [›] in der Form der Marke (pane), .on bei offener Zeile', async () => {
  const row = el(), blades = el();
  const j = H.create({ sources: [{ id: 'c', name: 'C', base: '/api/jobs' }], row, blades, refresh: 0, now: () => NOW, pane: { cls: 'admBtn', text: '›' },
    fetch: fakeFetch({ '/api/jobs': { jobs: JOBS } }, []) });
  await j.ready;
  assert.match(row.innerHTML, /<button class="paneBtn admBtn" data-a="hub" aria-label="Jobs öffnen">›<\/button>/);
  j.open();
  assert.match(row.innerHTML, /<button class="paneBtn admBtn on" data-a="hub"/);
  assert.doesNotMatch(blades.innerHTML, /&gt;<\/button>/);
  assert.match(blades.innerHTML, /class="paneBtn admBtn" data-a="go" data-v="mon"[^>]*>›</);
  j.destroy();
  const r2 = el(), j2 = H.create({ sources: [{ id: 'c', name: 'C', base: '/api/jobs' }], row: r2, blades: el(), refresh: 0, now: () => NOW,
    fetch: fakeFetch({ '/api/jobs': { jobs: JOBS } }, []) });
  await j2.ready;
  assert.match(r2.innerHTML, /<button class="paneBtn" data-a="hub" aria-label="Jobs öffnen">&gt;<\/button>/);  // Vorgabe unverändert
  j2.destroy();
});

test('Zeichen im Schliessen-Knopf (close), Vorgabe ✕', async () => {
  const b1 = el(), j1 = H.create({ sources: [{ id: 'c', name: 'C', base: '/api/jobs' }], blades: b1, refresh: 0, now: () => NOW, close: '×',
    fetch: fakeFetch({ '/api/jobs': { jobs: JOBS } }, []) });
  await j1.ready; j1.open();
  assert.match(b1.innerHTML, /<button class="hpj-x" data-a="close"[^>]*>×<\/button>/);
  j1.destroy();
  const b2 = el(), j2 = H.create({ sources: [{ id: 'c', name: 'C', base: '/api/jobs' }], blades: b2, refresh: 0, now: () => NOW,
    fetch: fakeFetch({ '/api/jobs': { jobs: JOBS } }, []) });
  await j2.ready; j2.open();
  assert.match(b2.innerHTML, /<button class="hpj-x" data-a="close"[^>]*>✕<\/button>/);
  j2.destroy();
});

test('Fertig mit Klasse der Marke (done-Objekt), Hub-Zeilen als B4-Karten', async () => {
  const b1 = el(), j1 = H.create({ sources: [{ id: 'c', name: 'C', base: '/api/jobs' }], blades: b1, refresh: 0, now: () => NOW, done: { wide: true, cls: 'btn' },
    fetch: fakeFetch({ '/api/jobs': { jobs: JOBS } }, []) });
  await j1.ready; j1.open();
  assert.match(b1.innerHTML, /<div class="hpj-ft doneRow hpj-ft--wide"><button class="hpj-own btn" data-a="close"/);
  assert.match(b1.innerHTML, /<div class="hpj-arow hpj-hub"><div class="hpj-brow" data-a="go" data-v="mon">/);
  j1.destroy();
});

test('Pfad im Blade-Kopf (nicht über dem Blade), path:false lässt ihn weg', async () => {
  const b1 = el(500), j1 = H.create({ sources: [{ id: 'c', name: 'C', base: '/api/jobs' }], blades: b1, refresh: 0, now: () => NOW,
    fetch: fakeFetch({ '/api/jobs': { jobs: JOBS } }, []) });
  await j1.ready; j1.open(); j1.open('mon');
  assert.match(b1.innerHTML, /<div class="hpj hpj--one"><div class="hpj-blades">/);  // nichts zwischen Rahmen und Blades
  assert.match(b1.innerHTML, /<div class="hpj-bhd"><nav class="hpj-path"[^>]*><a href="#" data-a="start">Start<\/a><span class="hpj-muted">›<\/span><a href="#" data-a="path" data-v="0">Jobs<\/a><\/nav><button class="hpj-back"[^>]*>‹<\/button><h2>Monitor/);  // Pfad eigene Zeile vor ‹ Titel ✕
  j1.open('jobs'); j1.open('det', 'c', 'scan');
  assert.deepEqual([...j1.state().stack], ['hub', 'jobs', 'det']);
  assert.equal((b1.innerHTML.match(/data-a="path"[^>]*>Jobs</g) || []).length, 1);  // «Jobs» nur einmal im Pfad
  assert.match(b1.innerHTML, /data-a="path" data-v="1">Jobs</);  // führt zur Liste, nicht zum Hub
  j1.destroy();
  const b2 = el(500), j2 = H.create({ sources: [{ id: 'c', name: 'C', base: '/api/jobs' }], blades: b2, refresh: 0, now: () => NOW, path: false,
    fetch: fakeFetch({ '/api/jobs': { jobs: JOBS } }, []) });
  await j2.ready; j2.open(); j2.open('mon');
  assert.doesNotMatch(b2.innerHTML, /hpj-path|hpj-ht/);
  j2.destroy();
});

test('Jobs-Liste und Detail mit Einplanung, Läufen und Log', async () => {
  const box = el(), blades = el(), calls = [];
  const runs = [{ job: 'scan', start: at(4, 13, 45), secs: 42, ok: true, summary: '12 neue Bilder', trigger: 'von Hand', details: ['a.jpg'] }];
  const j = H.create({ brand: 'collage', sources: [{ id: 'c', name: 'Collage', base: '/api/jobs' }], box, blades, refresh: 0, now: () => NOW,
    onSettings() {}, fetch: fakeFetch({ '/api/jobs': { jobs: JOBS }, '/api/jobs/runs': { runs }, '/api/jobs/days': { days: [{ day: '2026-12-04', runs: 60, errors: 0 }] } }, calls) });
  await j.ready;
  j.open('jobs');
  assert.match(blades.innerHTML, /Jobs von Collage\. Der Status zeigt das Ergebnis des letzten Laufs\./);
  assert.match(blades.innerHTML, /alle 15 Minuten · letzter Lauf heute 13:45 · nächster heute 14:15/);
  assert.match(blades.innerHTML, /nächster —, pausiert/);
  j.open('det', 'c', 'scan');
  await tick(); await tick();
  assert.ok(calls.some((c) => c[0] === '/api/jobs/runs?job=scan&n=50'));
  assert.ok(calls.some((c) => c[0] === '/api/jobs/days?job=scan'));
  const h = blades.innerHTML;
  assert.match(h, /Quelle: <b>Collage<\/b>/);
  assert.match(h, /bei Fehler · <a href="#" data-a="settings">/);
  assert.match(h, /<option value="15" selected>alle 15 Minuten<\/option>/);
  assert.match(h, />Pausieren</);
  assert.match(h, /Nächster Lauf: <b>heute 14:15<\/b> · Änderungen gelten sofort\./);
  assert.match(h, /Die letzten 50 von 60 Läufen der letzten 90 Tage/);
  // Log aufklappen
  const target = { getAttribute: (k) => ({ 'data-a': 'log', 'data-v': 'c/scan#0' })[k], tagName: 'BUTTON' };
  blades.ls.click({ target: { closest: () => target }, stopPropagation() {}, preventDefault() {} });
  assert.match(blades.innerHTML, /Auslöser: von Hand/);
  assert.match(blades.innerHTML, /<li>a\.jpg<\/li>/);
  // Jetzt starten → POST, danach Status neu
  const run = { getAttribute: (k) => ({ 'data-a': 'run' })[k], tagName: 'BUTTON' };
  const n = calls.length;
  blades.ls.click({ target: { closest: () => run }, stopPropagation() {} });
  await tick(); await tick();
  assert.deepEqual(calls[n].slice(0, 2), ['/api/jobs/scan/run', 'POST']);
  assert.equal(calls[n + 1][0], '/api/jobs');
  j.destroy();
});

test('Umschalter Häufigkeit ↔ feste Uhrzeit', async () => {
  const blades = el(), calls = [];
  const jobs = [
    { ...JOBS[0], actions: ['run', 'every', 'at', 'pause'] },
    { ...JOBS[1], actions: ['run', 'every', 'at', 'pause'] },
    JOBS[2],
  ];
  const j = H.create({ brand: 'collage', sources: [{ id: 'c', name: 'Collage', base: '/api/jobs' }], box: el(), blades, refresh: 0, now: () => NOW,
    fetch: fakeFetch({ '/api/jobs': { jobs } }, calls) });
  await j.ready;
  const click = (a, v) => blades.ls.click({ target: { closest: () => ({ getAttribute: (k) => ({ 'data-a': a, 'data-v': v })[k], tagName: 'BUTTON' }) }, stopPropagation() {} });
  j.open('det', 'c', 'scan');
  await tick(); await tick();
  assert.match(blades.innerHTML, /data-v="freq" disabled>Häufigkeit/);
  assert.match(blades.innerHTML, /aria-checked="false" data-a="mode" data-v="fix">Feste Uhrzeit/);
  let n = calls.length;
  click('mode', 'fix');
  await tick(); await tick();
  assert.deepEqual(calls[n], ['/api/jobs/scan/at', 'POST', '{"at":null}']);
  j.open('det', 'c', 'render');
  await tick(); await tick();
  assert.match(blades.innerHTML, /<input type="time" data-a="at" value="03:00"/);
  n = calls.length;
  click('mode', 'freq');
  await tick(); await tick();
  assert.deepEqual(calls[n], ['/api/jobs/render/every', 'POST', '{"minutes":null}']);
  // nur every: Umschalter gesperrt mit Hinweis
  j.open('det', 'c', 'sync');
  await tick(); await tick();
  assert.match(blades.innerHTML, /data-v="fix" disabled title="Bei diesem Job nicht möglich">Feste Uhrzeit/);
  j.destroy();
});

test('Nur zur Ansicht (Events): keine Knöpfe, Hinweis, kein POST', async () => {
  const box = el(), blades = el(), calls = [];
  const j = H.create({ brand: 'events', readOnly: true, sources: [{ id: 'e', name: 'Events', base: '/api/jobs' }], box, blades, refresh: 0, now: () => NOW,
    fetch: fakeFetch({ '/api/jobs': { jobs: JOBS } }, calls) });
  await j.ready;
  j.open('det', 'e', 'render');
  await tick();
  const h = blades.innerHTML;
  assert.match(h, /Nur zur Ansicht\. Einplanung ändern, Pausieren und Jetzt starten kommen später\./);
  assert.match(h, /<dt>Einplanung<\/dt><dd>täglich 03:00/);
  assert.doesNotMatch(h, /Jetzt starten<\/button>/);
  assert.doesNotMatch(h, /data-a="pause"/);
  j.destroy();
});

test('Monitor mit Kiosk: nicht erreichbare Quelle, Kacheln, Kennzahlen', async () => {
  const box = el(), blades = el(), calls = [];
  const runs = [{ job: 'scan', start: at(4, 13, 45), secs: 42, ok: true }, { job: 'render', start: at(4, 3), secs: 600, ok: false, errors: ['Immich antwortet nicht'] }];
  const j = H.create({ brand: 'collage', sources: [
    { id: 'c', name: 'Collage', base: '/api/jobs' },
    { id: 'k1', name: 'Kiosk Turnhalle', base: '/api/kiosks/k1/jobs', kiosk: true, of: 'Collage' }],
  box, blades, refresh: 0, now: () => NOW,
  fetch: fakeFetch({ '/api/jobs': { jobs: JOBS }, '/api/jobs/runs': { runs }, '/api/kiosks/k1/jobs': new Error('HTTP 502') }, calls) });
  await j.ready;
  j.open('mon');
  await tick(); await tick();
  const h = blades.innerHTML;
  assert.match(h, /2 Probleme/);
  assert.match(h, /nicht erreichbar/);
  assert.match(h, /hpj-stripe k/);
  assert.match(h, /Collage · Collagen rendern/);
  assert.ok(calls.some((c) => /^\/api\/jobs\/runs\?since=2026-11-20T14%3A00%3A00&n=1000$/.test(c[0])));
  assert.ok(!calls.some((c) => c[0].startsWith('/api/kiosks/k1/jobs/runs')));
  j.open('jobs');
  assert.match(blades.innerHTML, /Jobs von Collage und seinen Kiosken\./);
  j.destroy();
});

// ------------------------------------------------------------ Englisch (lang)
const EN_JOBS = [...JOBS, { key: 'late', name: 'Mails', kind: 'fest', at: '08:00', status: 'late', next: at(4, 8), last: { start: at(3, 8), secs: 20, ok: true }, actions: [] }];
const SERVER = /Ordner scannen|Collagen rendern|Abgleich|Immich antwortet nicht|12 neue Bilder|Kiosk Turnhalle|Collage|Mails|roger|HTTP 502/g;
const GERMAN = /[äöüÄÖÜ]|Lauf|Fehler|heute|gestern|morgen|alle |Uhr|keine|seit|pausiert|Tage\b|Quelle|Stand|Einplanung|nächster|Probleme|Zeitraum|Monat/;
function en(fn) { T.setLang('en'); try { return fn(); } finally { T.setLang('de'); } }

test('Englisch: Statuswörter, Häufigkeit, Zeitpunkt, Mehrzahl, Zahlen', () => {
  en(() => {
    assert.match(T.badge('running'), />Running…</);
    assert.match(T.badge('late'), />Overdue</);
    assert.match(T.badge('pause'), />⏸ Paused</);
    assert.match(T.badge('off'), />Off</);
    assert.match(T.badge('down'), />Unreachable</);
    assert.equal(T.everyL(15), 'every 15 minutes');
    assert.equal(T.everyL(60), 'every hour');
    assert.equal(T.everyL(120), 'every 2 hours');
    assert.equal(T.everyL(2880), 'every 2 days');
    assert.equal(T.everyL(0), 'off');
    assert.equal(T.freqL({ at: '03:00', every: 1440 }), 'daily at 03:00');
    assert.equal(T.freqL({ kind: 'extern', every: 0 }), 'started externally');
    assert.equal(T.when(at(4, 9, 5), NOW), 'today 09:05');
    assert.equal(T.when(at(3, 9, 5), NOW), 'yesterday 09:05');
    assert.equal(T.when(at(5, 3), NOW), 'tomorrow 03:00');
    assert.equal(T.when(at(1, 3), NOW), 'Tue 1 Dec 03:00');
    assert.equal(T.plural(1, 'Problem', 'Probleme'), '1 problem');
    assert.equal(T.plural(3, 'Lauf', 'Läufe'), '3 runs');
    assert.equal(T.plural(2, 'Fehler', 'Fehler'), '2 errors');
    assert.equal(T.num(1000), '1,000');
    assert.equal(T.lastText({ ok: false }), 'Error');
    const P = T.problems([{ id: 'k', name: 'Kiosk', error: 'HTTP 502', lastOk: new Date(2026, 11, 4, 13, 10) }], NOW);
    assert.equal(P[0].t, 'since 13:10');
    assert.equal(T.dayStats([{ day: '2026-12-04', runs: 10, errors: 1 }, { day: '2026-12-01', runs: 10, errors: 0 }], NOW, 3).te, '↑ 10.0 pts');
  });
  // danach wieder deutsch
  assert.equal(T.everyL(15), 'alle 15 Minuten');
  assert.equal(T.plural(2, 'Fehler', 'Fehler'), '2 Fehler');
});

test('Englisch: Sprache aus Option, Funktion oder <html lang>', () => {
  assert.equal(T.langOf('en'), 'en');
  assert.equal(T.langOf('en-GB'), 'en');
  assert.equal(T.langOf('de'), 'de');
  assert.equal(T.langOf(() => 'en'), 'en');
  assert.equal(T.langOf(undefined), 'de');  // ohne document
  const win = { document: { documentElement: { lang: 'en' }, addEventListener() {} } };
  win.globalThis = win;
  vm.runInNewContext(src, { window: win, globalThis: win });
  assert.equal(win.hpJobs._t.langOf(undefined), 'en');
});

test('Englisch: Box, Hub, Monitor, Liste und Detail ohne deutsche Wörter', async () => {
  const box = el(), blades = el(), calls = [];
  const runs = [{ job: 'scan', start: at(4, 13, 45), secs: 42, ok: true, summary: '12 neue Bilder', trigger: 'manual', details: [] },
    { job: 'render', start: at(4, 3), secs: 600, ok: false, errors: ['Immich antwortet nicht'] }];
  const j = H.create({ brand: 'collage', lang: 'en', sources: [
    { id: 'c', name: 'Collage', base: '/api/jobs' },
    { id: 'k1', name: 'Kiosk Turnhalle', base: '/api/kiosks/k1/jobs', kiosk: true, of: 'Collage' }],
  box, blades, refresh: 0, now: () => NOW, onSettings() {},
  fetch: fakeFetch({ '/api/jobs': { jobs: EN_JOBS }, '/api/jobs/runs': { runs }, '/api/jobs/days': { days: [{ day: '2026-12-04', runs: 60, errors: 1 }] },
    '/api/kiosks/k1/jobs': new Error('HTTP 502') }, calls) });
  await j.ready;
  assert.match(box.innerHTML, /3 problems<\/span> · 4 jobs/);
  assert.match(box.innerHTML, /aria-label="Open jobs"/);
  const seen = [box.innerHTML];
  j.open();
  assert.match(blades.innerHTML, /4 jobs · <span class="hpj-err">2 with errors<\/span> · 1 paused/);
  assert.match(blades.innerHTML, />Done<\/button><\/div><\/section>/);
  seen.push(blades.innerHTML);
  j.open('mon');
  await tick(); await tick();
  assert.match(blades.innerHTML, /Updated 14:00 · every 30 s/);
  assert.match(blades.innerHTML, /was due at 08:00/);
  seen.push(blades.innerHTML);
  j.open('jobs');
  assert.match(blades.innerHTML, /Jobs for Collage and its kiosks\. The status shows the result of the last run\./);
  assert.match(blades.innerHTML, /every 15 minutes · last run today 13:45 · next today 14:15/);
  assert.match(blades.innerHTML, /next —, paused/);
  seen.push(blades.innerHTML);
  for (const k of ['scan', 'render', 'sync']) {
    j.open('det', 'c', k);
    await tick(); await tick();
    seen.push(blades.innerHTML);
  }
  const h = seen[seen.length - 3];
  assert.match(h, /on error · <a href="#" data-a="settings">change in settings<\/a>/);
  assert.match(h, /data-v="fix"[^>]*>Fixed time</);
  assert.match(h, /Next run: <b>today 14:15<\/b> · Changes apply immediately\./);
  assert.match(h, /All 60 runs in the last 90 days\.|The last 50 of 60 runs/);
  assert.match(seen[seen.length - 1], /title="Not possible for this job">Fixed time/);
  const click = (a, v) => blades.ls.click({ target: { closest: () => ({ getAttribute: (x) => ({ 'data-a': a, 'data-v': v })[x], tagName: 'BUTTON' }) }, stopPropagation() {} });
  click('lv', 'day');
  await tick(); await tick();
  assert.match(blades.innerHTML, /December 2026/);
  assert.match(blades.innerHTML, /Fri 4 Dec<\/b> · 2 runs · <span class="hpj-err">1 error<\/span>/);
  seen.push(blades.innerHTML);
  for (const html of seen) {
    const text = html.replace(/<[^>]*>/g, ' ').replace(SERVER, '');
    const attrs = (html.match(/(title|aria-label)="[^"]*"/g) || []).join(' ').replace(SERVER, '');
    assert.doesNotMatch(text, GERMAN, text.match(GERMAN) && text.slice(Math.max(0, text.search(GERMAN) - 40), text.search(GERMAN) + 40));
    assert.doesNotMatch(attrs, GERMAN, attrs.match(GERMAN) && attrs.slice(Math.max(0, attrs.search(GERMAN) - 40), attrs.search(GERMAN) + 40));
  }
  j.destroy();
});

test('Sprache: deutsche Instanz bleibt deutsch, Funktion schaltet nach render() um', async () => {
  const box = el(), blades = el(), calls = [];
  let lang = 'de';
  const j = H.create({ sources: [{ id: 'c', name: 'Collage', base: '/api/jobs' }], box, blades, refresh: 0, now: () => NOW, lang: () => lang,
    fetch: fakeFetch({ '/api/jobs': { jobs: JOBS } }, calls) });
  await j.ready;
  assert.match(box.innerHTML, /1 Problem<\/span> · 3 Jobs/);
  j.open('jobs');
  assert.match(blades.innerHTML, /alle 15 Minuten · letzter Lauf heute 13:45/);
  lang = 'en';
  j.render();
  assert.match(box.innerHTML, /1 problem<\/span> · 3 jobs/);
  assert.match(blades.innerHTML, /every 15 minutes · last run today 13:45/);
  lang = 'de';
  j.render();
  assert.match(box.innerHTML, /1 Problem<\/span> · 3 Jobs/);
  j.destroy();
  // ohne lang und ohne document: deutsch
  const b2 = el(), j2 = H.create({ sources: [{ id: 'c', name: 'Collage', base: '/api/jobs' }], box: b2, blades: el(), refresh: 0, now: () => NOW,
    fetch: fakeFetch({ '/api/jobs': { jobs: JOBS } }, []) });
  await j2.ready;
  assert.match(b2.innerHTML, /1 Problem<\/span> · 3 Jobs/);
  j2.destroy();
});

test('Fenster ziehen: Moduswechsel über/unter 892 px zeichnet die Blades neu, ohne Wechsel nicht', async () => {
  const win = { ls: {}, addEventListener(t, f) { this.ls[t] = f; }, removeEventListener(t) { delete this.ls[t]; } };
  win.globalThis = win;
  vm.runInNewContext(src, { window: win, globalThis: win });
  const b = el(1280);
  const j = win.hpJobs.create({ sources: [{ id: 'c', name: 'Collage', base: '/api/jobs' }], box: el(), blades: b, refresh: 0, now: () => NOW,
    fetch: fakeFetch({ '/api/jobs': { jobs: JOBS } }, []) });
  await j.ready;
  j.open('jobs'); j.open('det', 'c', 'scan');
  assert.ok(!/hpj--one/.test(b.innerHTML));
  b.clientWidth = 1000; b.innerHTML += '<!--x-->'; win.ls.resize();
  assert.ok(b.innerHTML.endsWith('<!--x-->'), 'gleicher Modus: nicht neu zeichnen');
  b.clientWidth = 880; win.ls.resize();
  assert.ok(/hpj--one/.test(b.innerHTML), 'unter 892: ein Blade');
  b.clientWidth = 1280; win.ls.resize();
  assert.ok(!/hpj--one/.test(b.innerHTML), 'wieder breit: zwei Blades');
  j.destroy();
  assert.equal(win.ls.resize, undefined);
});

test('Ein Blade, sobald zwei Blades (2 × 440 + 12 = 892 px) nicht passen; Zurück und ✕ gleich breit', async () => {
  const mk = (w) => { const b = el(w); const j = H.create({ sources: [{ id: 'c', name: 'Collage', base: '/api/jobs' }], box: el(), blades: b, refresh: 0, now: () => NOW,
    fetch: fakeFetch({ '/api/jobs': { jobs: JOBS } }, []) }); return [j, b]; };
  for (const [w, one] of [[809, true], [891, true], [892, false], [1280, false]]) {
    const [j, b] = mk(w);
    await j.ready;
    j.open('jobs'); j.open('det', 'c', 'scan');
    assert.equal(/hpj--one/.test(b.innerHTML), one, 'Breite ' + w);
    j.destroy();
  }
  const css = readFileSync(new URL('../app/hp-jobs.css', import.meta.url), 'utf8');
  assert.match(css, /\.hpj \.hpj-x,\.hpj \.hpj-back\{[^}]*;width:var\(--hpj-close-w,var\(--hpj-close-box,40px\)\);min-width:var\(--hpj-close-w,var\(--hpj-close-box,40px\)\);min-height:var\(--hpj-close-h,var\(--hpj-close-box,40px\)\)/);
  assert.match(css, /- var\(--hpj-bottom,16px\)\)/);
  assert.match(css, /\.hpj button:where\(:not\(\.hpj-own\)\),\.hpj input/);
  // Spezifität: Grundregel für Knöpfe (0,1,1) muss schwächer sein als .hpj .hpj-x/.hpj-back (0,2,0), sonst ist ✕ nicht --hpj-close-h hoch (Polsterung 5px 11px kommt zurück)
  const spec = (sel) => { const w = sel.replace(/:where\([^)]*\)+/g, ''); return [(w.match(/#/g) || []).length, (w.match(/[.:][\w-]+/g) || []).length, (w.replace(/[.:#][\w-]+|\([^)]*\)/g, '').match(/[a-z][\w-]*/gi) || []).length]; };
  const base = css.match(/(\.hpj button[^,{]*),\.hpj input/)[1];
  assert.deepEqual(spec(base), [0, 1, 1], base);
  assert.ok(spec(base).join() < spec('.hpj .hpj-x').join(), 'Grundregel schwächer als ✕');  // Fertig mit done.cls ohne Grundform von hp-jobs
  assert.match(css, /\.hpj-bhd\{[^}]*padding:var\(--hpj-head-pad,14px 16px 8px\)/);
  // Pfad als eigene Zeile im Kopf: ‹ und ✕ mittig zur Titelzeile, nicht zum Block aus Pfad und Titel
  assert.match(css, /\.hpj-bhd\{display:flex;flex-wrap:wrap;align-items:center;gap:0 8px;/);
  assert.match(css, /\.hpj-bhd>\.hpj-path\{flex:0 0 100%/);
  assert.match(css, /\.hpj-blades\{[^}]*gap:var\(--hpj-gap,12px\)/);  // Abstand zwischen Blades pro Marke (Events randlos 0px)
  assert.match(css, /\.hpj-blade\+\.hpj-blade\{border-left:var\(--hpj-sep,1px solid var\(--hpj-line\)\)\}/);  // Linie zwischen den Blades, auch ohne Rahmen  // Abstand unten als Variable (Collage schmal 12px)
  assert.match(css, /\.hpj-blade\{[^}]*border:var\(--hpj-blade-border,1px solid var\(--hpj-line\)\);border-radius:var\(--hpj-blade-radius,8px\)/);  // Rahmen/Radius des Blades pro Marke (Puzzle schmal randlos)
  assert.match(css, /\.hpj \.hpj-x,\.hpj \.hpj-back\{[^}]*line-height:var\(--hpj-close-lh,1\)/);  // Höhe nur aus --hpj-close-h, nicht aus der line-height des body
  assert.match(css, /\.hpj \.hpj-bhd h2\{[^}]*var\(--hpj-title-size,18px\)/);  // Titel stark genug gegen Marken-Regeln wie .guided h2
});

test('ResizeObserver auf dem Behälter: Breite ändert sich ohne Fenster-resize, Modus wechselt; destroy trennt', async () => {
  const obs = [];
  class RO { constructor(f) { this.f = f; this.on = false; obs.push(this); } observe() { this.on = true; } disconnect() { this.on = false; } }
  const win = { ResizeObserver: RO, addEventListener() {}, removeEventListener() {} };
  win.globalThis = win;
  vm.runInNewContext(src, { window: win, globalThis: win });
  const b = el(1280);
  const j = win.hpJobs.create({ sources: [{ id: 'c', name: 'Collage', base: '/api/jobs' }], box: el(), blades: b, refresh: 0, now: () => NOW,
    fetch: fakeFetch({ '/api/jobs': { jobs: JOBS } }, []) });
  await j.ready;
  j.open('jobs'); j.open('det', 'c', 'scan');
  assert.equal(obs.length, 1); assert.ok(obs[0].on);
  b.clientWidth = 700; obs[0].f([]);
  assert.ok(/hpj--one/.test(b.innerHTML));
  j.destroy();
  assert.ok(!obs[0].on);
});
