/* hp-umami.js – einheitliches Umami-Tracking aller Marken (api 1).
 * Eine Quelle für alle Marken; Kopien bleiben byte-gleich. Quelle: immich-tools-template/bausteine/src/, Änderungen nur über «Marken Entwicklungen» (Entscheid 191).
 *
 * Einbinden (vor dem Umami-Skript, gleiche Herkunft, damit script-src 'self' reicht):
 *   <script src="/hp-umami.js" data-brand="marke" data-path="/link/"></script>
 *   <script defer src="https://<umami-host>/hp.js" data-website-id="…" data-tag="marke"
 *           data-before-send="hpSend" data-exclude-search="true" data-domains="…"></script>
 *
 * data-path: der gemeldete Pfad (/app/<bereich>, /kiosk/, /kiosk/<schritt>, /link/, /link/hinweis, /link/kiosk, /link/zip, /link/upload,
 *   /link/personal-site, /link/album-overview, /galerie/, /galerie/foto).
 * Öffentliche Pfade gehen mit der Marke als zweiter Stufe an Umami (/link/puzzle/, /kiosk/collage/fotos), /app/… bleibt.
 * /link/personal-site = persönliche Homepage (/p/<id>/#<schlüssel>), /link/album-overview = Albumübersicht (/s/<code>); ID, Code und #-Teil gehen nie mit.
 * /link/kiosk = Link, der am Kiosk entstanden ist. /link/zip = öffentlicher ZIP-Download. /link/upload = öffentlicher Upload-Bereich. Kiosk-Schritte einheitlich: fotos, gestalten, teilen.
 * Danach nur noch hp.page('/app/personen') bei einem Bereichswechsel und hp.track('Geteilt', {quelle: 'app', art: 'link'}).
 * Nie umami.track(…) oder data-umami-event direkt verwenden: hpSend ist das einzige Tor nach Umami.
 */
(function (root) {
  'use strict';

  var BRANDS = ['smart-album', 'mosaic', 'collage', 'reel', 'face-timelapse', 'puzzle', 'booklet', 'duplicates', 'fold-image', 'events', 'immich'];
  var EVENTS = {Erstellt: ['quelle'], Geteilt: ['quelle', 'art'], Gespeichert: ['quelle'], Like: [], Hinweis: ['grund']};
  var VALUES = {
    quelle: ['kiosk', 'app'],
    art: ['link', 'qr'],
    grund: ['ungueltig', 'abgelaufen', 'nicht-aktiv', 'noch-nicht', 'passwort', 'basis', 'gesperrt']
  };
  var PATH = /^\/(app\/[a-z0-9-]{0,30}|kiosk\/[a-z0-9-]{0,30}|link\/(hinweis|kiosk|zip|upload|personal-site|album-overview)?|galerie\/(foto)?)$/;
  // Technische Ereignisse der Apps («POST /api/…»), nur in «Apps» und ohne Daten. IDs und Codes sind schon maskiert.
  var TECH = /^(GET|POST|PUT|PATCH|DELETE) \/[A-Za-z0-9_\/.…-]{0,60}$/;
  var LONG_ID = /[0-9a-f-]{20,}|[A-Za-z0-9_-]{24,}/;

  function validPath(p) {
    return typeof p === 'string' && PATH.test(p);
  }

  function isPublic(p) {
    return p.indexOf('/app/') !== 0;
  }

  // Öffentlich: Marke als zweite Stufe, weil das Board nicht nach Tag auswertet (/link/hinweis -> /link/puzzle/hinweis).
  function shownPath(brand, p) {
    return isPublic(p) ? p.replace(/^\/(link|kiosk|galerie)\//, '/$1/' + brand + '/') : p;
  }

  function cleanData(name, data) {
    var keys = EVENTS[name], out = {}, any = false;
    if (!data) return null;
    for (var i = 0; i < keys.length; i++) {
      var k = keys[i], v = data[k];
      if (v === undefined) continue;
      if (VALUES[k].indexOf(v) < 0) return false;
      out[k] = v;
      any = true;
    }
    for (var key in data) if (Object.prototype.hasOwnProperty.call(data, key) && keys.indexOf(key) < 0) return false;
    return any ? out : null;
  }

  function create(cfg) {
    var brand = cfg.brand, path = cfg.path, lastView = null, queue = [];
    if (BRANDS.indexOf(brand) < 0) throw new Error('hp-umami: unbekannte Marke ' + brand);
    if (!validPath(path)) throw new Error('hp-umami: ungültiger Pfad ' + path);

    // Umami ruft hpSend(type, payload) vor jedem Senden. false = nicht senden.
    function send(type, payload) {
      if (!payload || type !== 'event') return false;
      var name = payload.name, pub = isPublic(path);
      if (name !== undefined) {
        if (EVENTS[name]) {
          var d = cleanData(name, payload.data);
          if (d === false) return false;
          if (d) payload.data = d; else delete payload.data;
        } else if (!pub && TECH.test(name) && !LONG_ID.test(name)) {
          delete payload.data;
        } else {
          return false;
        }
      } else {
        delete payload.data;
        if (lastView === path) return false; // derselbe Bereich nicht zweimal hintereinander
        lastView = path;
      }
      var u = String(payload.url || '');
      var origin = /^https?:\/\//.test(u) ? u.replace(/^(https?:\/\/[^\/?#]+).*$/, '$1') : '';
      payload.url = origin + shownPath(brand, path);
      payload.title = '';
      payload.tag = brand;
      if (pub && path.indexOf('/kiosk/') !== 0) payload.referrer = '';
      return payload;
    }

    function flush() {
      var u = root.umami;
      if (!u) return false;
      while (queue.length) {
        var q = queue.shift();
        if (q.length) u.track(q[0], q[1]); else u.track();
      }
      return true;
    }

    function call(args) {
      queue.push(args);
      if (!flush() && root.addEventListener) root.addEventListener('load', flush);
    }

    return {
      send: send,
      path: function () { return path; },
      // Bereichswechsel melden (Seitenaufruf mit festem Pfad).
      page: function (p) {
        if (!validPath(p)) throw new Error('hp-umami: ungültiger Pfad ' + p);
        path = p;
        call([]);
      },
      // Eines der fünf Ereignisse melden; anderes wird verworfen.
      track: function (name, data) {
        if (!EVENTS[name] || cleanData(name, data) === false) return false;
        call(data ? [name, data] : [name]);
        return true;
      }
    };
  }

  root.hpUmami = {create: create, BRANDS: BRANDS, EVENTS: EVENTS, VALUES: VALUES, validPath: validPath};

  var me = root.document && root.document.currentScript;
  if (me && me.dataset && me.dataset.brand) {
    var hp = create({brand: me.dataset.brand, path: me.dataset.path || '/app/'});
    root.hp = hp;
    root.hpSend = hp.send;
  }
})(typeof window !== 'undefined' ? window : globalThis);
