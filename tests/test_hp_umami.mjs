// Tests für app/hp-umami.js (node --test tests/test_hp_umami.mjs). Byte-gleiche Kopien in allen Marken.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, existsSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import vm from 'node:vm';

const here = dirname(fileURLToPath(import.meta.url));
// Marken: ../app/hp-umami.js, Markenvorlage (bausteine): ../src/hp-umami.js
const file = ['app', 'src'].map(d => join(here, '..', d, 'hp-umami.js')).find(f => existsSync(f));
const src = readFileSync(file, 'utf8');

function load(dataset) {
  const sent = [];
  const win = {
    umami: { track: (...a) => sent.push(a) },
    addEventListener() {},
    document: dataset ? { currentScript: { dataset } } : undefined,
  };
  win.globalThis = win;
  vm.runInNewContext(src, { window: win, globalThis: win });
  return { win, sent };
}

const view = (url = 'https://links.example.org/s/abc123?x=1', extra = {}) =>
  ({ website: 'w', url, referrer: 'https://immich.example.org/share/geheim', title: 'Ferien Grosi', tag: 'family', ...extra });

test('Auto-Start aus dem Skript-Tag setzt hp und hpSend', () => {
  const { win } = load({ brand: 'mosaic', path: '/link/' });
  assert.equal(typeof win.hpSend, 'function');
  assert.equal(win.hp.path(), '/link/');
});

test('Seitenaufruf: fester Pfad, Tag = Marke, Titel und Referrer leer', () => {
  const hp = load().win.hpUmami.create({ brand: 'collage', path: '/link/' });
  const p = hp.send('event', view());
  assert.equal(p.url, 'https://links.example.org/link/collage/');
  assert.equal(p.tag, 'collage');
  assert.equal(p.title, '');
  assert.equal(p.referrer, '');
});

test('Relativer URL bleibt relativ', () => {
  const hp = load().win.hpUmami.create({ brand: 'reel', path: '/galerie/foto' });
  assert.equal(hp.send('event', view('/x/y?q=Grosi')).url, '/galerie/reel/foto');
});

test('Öffentliche Pfade mit Marke als zweiter Stufe, App unverändert', () => {
  const { hpUmami } = load().win;
  const url = (brand, path) => hpUmami.create({ brand, path }).send('event', view()).url.replace('https://links.example.org', '');
  assert.equal(url('puzzle', '/link/'), '/link/puzzle/');
  assert.equal(url('puzzle', '/link/hinweis'), '/link/puzzle/hinweis');
  assert.equal(url('collage', '/link/kiosk'), '/link/collage/kiosk');
  assert.equal(url('collage', '/kiosk/'), '/kiosk/collage/');
  assert.equal(url('collage', '/kiosk/fotos'), '/kiosk/collage/fotos');
  assert.equal(url('smart-album', '/galerie/'), '/galerie/smart-album/');
  assert.equal(url('mosaic', '/app/mosaike'), '/app/mosaike');
  const hp = hpUmami.create({ brand: 'puzzle', path: '/kiosk/' });
  hp.page('/kiosk/gestalten');
  assert.equal(hp.path(), '/kiosk/gestalten');
  assert.equal(hp.send('event', view()).url, 'https://links.example.org/kiosk/puzzle/gestalten');
});

test('Kiosk behält den Referrer, App auch', () => {
  const { hpUmami } = load().win;
  assert.notEqual(hpUmami.create({ brand: 'puzzle', path: '/kiosk/' }).send('event', view()).referrer, '');
  assert.notEqual(hpUmami.create({ brand: 'puzzle', path: '/app/editor' }).send('event', view()).referrer, '');
});

test('Derselbe Seitenaufruf zweimal hintereinander geht nur einmal', () => {
  const hp = load().win.hpUmami.create({ brand: 'mosaic', path: '/app/mosaike' });
  assert.ok(hp.send('event', view()));
  assert.equal(hp.send('event', view()), false);
});

test('Ungültige Marke oder ungültiger Pfad werfen', () => {
  const { hpUmami } = load().win;
  assert.throws(() => hpUmami.create({ brand: 'family', path: '/link/' }));
  assert.throws(() => hpUmami.create({ brand: 'mosaic', path: '/s/abc123' }));
  assert.throws(() => hpUmami.create({ brand: 'mosaic', path: '/app/Ferien Grosi' }));
  const hp = hpUmami.create({ brand: 'mosaic', path: '/link/' });
  assert.throws(() => hp.page('/mosaics/abc'));
});

test('Pfad-Tabelle', () => {
  const { validPath } = load().win.hpUmami;
  for (const p of ['/app/', '/app/personen', '/kiosk/', '/kiosk/fotos', '/link/', '/link/hinweis', '/link/kiosk', '/link/zip', '/link/upload', '/link/personal-site', '/link/album-overview', '/galerie/', '/galerie/foto'])
    assert.ok(validPath(p), p);
  for (const p of ['/', '/link', '/link/abc', '/link/puzzle/', '/link/kiosk/', '/link/personal-site/', '/link/homepage', '/link/uebersicht', '/link/home', '/p/', '/s/', '/galerie/x', '/app/a/b', '/kiosk/A'])
    assert.ok(!validPath(p), p);
});

test('Die fünf Ereignisse mit erlaubten Daten gehen durch', () => {
  const hp = load().win.hpUmami.create({ brand: 'collage', path: '/link/' });
  const ok = [['Erstellt', { quelle: 'kiosk' }], ['Geteilt', { quelle: 'app', art: 'qr' }], ['Gespeichert', { quelle: 'app' }],
    ['Like', undefined], ['Hinweis', { grund: 'abgelaufen' }]];
  for (const [name, data] of ok) {
    const p = hp.send('event', view(undefined, { name, data }));
    assert.ok(p, name);
    assert.equal(p.name, name);
    assert.equal(JSON.stringify(p.data), JSON.stringify(data));
    assert.equal(p.url, 'https://links.example.org/link/collage/');
  }
});

test('Unbekannte Daten-Schlüssel oder Werte werden verworfen', () => {
  const hp = load().win.hpUmami.create({ brand: 'smart-album', path: '/link/' });
  assert.equal(hp.send('event', view(undefined, { name: 'Like', data: { album: 'Ferien Grosi' } })), false);
  assert.equal(hp.send('event', view(undefined, { name: 'Geteilt', data: { quelle: 'app', art: 'mail' } })), false);
  assert.equal(hp.send('event', view(undefined, { name: 'Hinweis', data: { grund: 'abc123def' } })), false);
  assert.equal(hp.send('event', view(undefined, { name: 'Erstellt', data: { quelle: 'app', code: 'x' } })), false);
});

test('Öffentlich: nur die fünf Namen, keine technischen oder alten Ereignisse', () => {
  const hp = load().win.hpUmami.create({ brand: 'smart-album', path: '/galerie/' });
  for (const name of ['POST /api/mosaics', 'Herz', 'Suche', 'Album', 'Datei', 'QR-Code', 'Karte'])
    assert.equal(hp.send('event', view(undefined, { name, data: { q: 'Grosi' } })), false, name);
});

test('App: technische Ereignisse ohne Daten, aber nie mit langer ID', () => {
  const hp = load().win.hpUmami.create({ brand: 'mosaic', path: '/app/mosaike' });
  const p = hp.send('event', view(undefined, { name: 'POST /api/mosaics/…', data: { x: 1 } }));
  assert.equal(p.name, 'POST /api/mosaics/…');
  assert.equal(p.data, undefined);
  assert.equal(hp.send('event', view(undefined, { name: 'POST /api/mosaics/3f2a9c1e-77b4-4c1d-9e0a-1b2c3d4e5f60' })), false);
  assert.equal(hp.send('event', view(undefined, { name: 'Suche', data: { q: 'Grosi' } })), false);
});

test('identify und leere Payloads gehen nie raus', () => {
  const hp = load().win.hpUmami.create({ brand: 'mosaic', path: '/link/' });
  assert.equal(hp.send('identify', { id: 'user@example.com' }), false);
  assert.equal(hp.send('event', null), false);
});

test('Kein Code, Titel oder Suchtext im Payload', () => {
  const hp = load().win.hpUmami.create({ brand: 'smart-album', path: '/link/' });
  const p = hp.send('event', view('https://links.example.org/s/sa1234567890abcdef?q=Grosi', { name: 'Like' }));
  const s = JSON.stringify(p);
  for (const bad of ['sa1234567890abcdef', 'Grosi', 'geheim', 'family']) assert.ok(!s.includes(bad), bad);
});

test('hp.page und hp.track rufen umami.track, Unerlaubtes nicht', () => {
  const { win, sent } = load({ brand: 'reel', path: '/app/' });
  win.hp.page('/app/reels');
  assert.equal(win.hp.track('Geteilt', { quelle: 'app', art: 'link' }), true);
  assert.equal(win.hp.track('Suche', { q: 'x' }), false);
  assert.equal(win.hp.track('Like', { titel: 'x' }), false);
  assert.equal(JSON.stringify(sent), JSON.stringify([[], ['Geteilt', { quelle: 'app', art: 'link' }]]));
  assert.equal(win.hp.path(), '/app/reels');
});

test('Persönliche Homepage und Albumübersicht: eigener Pfad, nie ID, Code, Schlüssel, Name oder Referrer', () => {
  const { hpUmami } = load().win;
  const cases = [
    ['/link/personal-site', 'https://smart.example.org/p/c7f3a9e2b1d4/#k9QxZ2mT7vLw4RsYbN8pE3?lang=de',
      '/link/smart-album/personal-site', ['c7f3a9e2b1d4', 'k9QxZ2mT7vLw4RsYbN8pE3', '/p/', '#']],
    ['/link/album-overview', 'https://immich.example.org/s/sa1234567890abcdef#x',
      '/link/smart-album/album-overview', ['sa1234567890abcdef', '/s/', '#']],
  ];
  for (const [path, url, shown, bad] of cases) {
    const hp = hpUmami.create({ brand: 'smart-album', path });
    const p = hp.send('event', view(url, { title: 'Persönliche Homepage · Anna Muster', referrer: 'https://mail.example.org/?to=anna' }));
    assert.equal(p.url, 'https://' + url.split('/')[2] + shown);
    assert.equal(p.title, '');
    assert.equal(p.referrer, '');
    assert.equal(p.data, undefined);
    const s = JSON.stringify(p);
    for (const b of [...bad, 'Anna', 'Muster', 'mail.example.org', 'geheim', 'family']) assert.ok(!s.replace(shown, '').includes(b), path + ': ' + b);
    // Ereignis mit Kontaktdaten wird verworfen
    assert.equal(hp.send('event', view(url, { name: 'Like', data: { kontakt: 'c7f3a9e2b1d4' } })), false);
  }
});
