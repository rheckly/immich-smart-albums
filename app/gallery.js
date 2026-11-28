// Öffentliche Galerie: Index von /index.json, Bilder und Videos vom Galerie-Server (/thumb, /preview, /video).
// Fotos im Index: [ID, Album-Nr., "JJJJ-MM-TTThh:mm", Seitenverhältnis, Video 0/1, Link-Nr., in der Galerie seit (Unix-Minute)], neueste zuerst.
(() => {
  const $ = s => document.querySelector(s);
  const esc = s => String(s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const MONTH = new Intl.DateTimeFormat('de-CH', {month: 'long', year: 'numeric'});
  const DAY = new Intl.DateTimeFormat('de-CH', {weekday: 'short', day: 'numeric', month: 'long', year: 'numeric'});
  const WEEKDAY = new Intl.DateTimeFormat('de-CH', {weekday: 'long', day: 'numeric', month: 'long'});
  const MNAME = new Intl.DateTimeFormat('de-CH', {month: 'long'}), monthName = m => MNAME.format(new Date(2000, +m - 1, 15));
  const ymd = t => new Date(t - new Date(t).getTimezoneOffset() * 6e4).toISOString().slice(0, 10);
  const dayLabel = d => d === ymd(Date.now()) ? 'Heute' : d === ymd(Date.now() - 864e5) ? 'Gestern' : WEEKDAY.format(new Date(d + 'T12:00'));
  const CHUNK = 400;  // so viele Fotos auf einmal, weitere beim Scrollen
  let D = null, bySlug = {}, shown = [], done = 0, layoutW = 0, lbIdx = -1, drawn = '', months = [], hearts = {}, years = [];
  const NEW = '_neu';  // eigenes „Album“ für neue Fotos; Ordner-Slugs beginnen nie mit _

  // Neu seit dem letzten Besuch: nur im Browser gemerkt; nach 1 h Pause zählt es als neuer Besuch, beim ersten Besuch ist nichts neu
  let since = Date.now() / 6e4 | 0;
  try {
    const v = JSON.parse(localStorage.getItem('visit') || '{}'), now = since;
    if (v.last) since = now - v.last > 60 ? v.last : (v.since || v.last);
    localStorage.setItem('visit', JSON.stringify({last: now, since}));
  } catch (e) {}
  const isNew = a => a[6] > since;
  // Filter Jahr, Monat und Foto/Video
  const pass = s => a => (!s.y || a[2].startsWith(s.y)) && (!s.m || a[2].slice(5, 7) === s.m) && (!s.t || (s.t === 'video') === !!a[4]);

  const state = () => {
    const p = location.pathname.split('/').filter(Boolean), u = new URLSearchParams(location.search);
    // /, /a/<Album>, /p/<Foto>, /a/<Album>/p/<Foto>
    return {album: p[0] === 'a' ? p[1] : '', photo: p[p.length - 2] === 'p' ? p[p.length - 1] : '',
            view: ['grid', 'tiles', 'map'].includes(u.get('view')) ? u.get('view') : 'time', q: u.get('q') || '', sort: u.get('sort') || 'name',
            y: /^\d{4}$/.test(u.get('y') || '') ? u.get('y') : '', m: /^(0[1-9]|1[0-2])$/.test(u.get('m') || '') ? u.get('m') : '',
            t: ['foto', 'video'].includes(u.get('t')) ? u.get('t') : '', l: u.get('l') === 'list' ? 'list' : ''};
  };
  const url = s => {
    const u = new URLSearchParams();
    if (s.view !== 'time') u.set('view', s.view);
    if (s.q) u.set('q', s.q);
    if (s.y) u.set('y', s.y);
    if (s.m) u.set('m', s.m);
    if (s.t) u.set('t', s.t);
    if (s.l) u.set('l', s.l);
    if (s.sort !== 'name') u.set('sort', s.sort);
    const base = (s.album ? '/a/' + s.album : '') + (s.photo ? '/p/' + s.photo : '') || '/';
    return base + (u.toString() ? '?' + u : '');
  };
  const go = (patch, replace) => {
    const s = {...state(), ...patch};
    history[replace ? 'replaceState' : 'pushState'](null, '', url(s));
    render();
  };
  // Bilder und Videos liefert der Galerie-Server selbst (holt sie intern von Immich)
  const img = (a, size) => `/${size === 'thumbnail' ? 'thumb' : 'preview'}/${encodeURIComponent(a[0])}`;
  const video = a => `/video/${encodeURIComponent(a[0])}`;
  const range = m => {
    const f = m.from && m.from.slice(0, 7), t = m.to && m.to.slice(0, 7);
    const fmt = x => x ? MONTH.format(new Date(x + '-01T12:00')) : '';
    return f === t ? fmt(f) : `${fmt(f)} – ${fmt(t)}`;
  };

  // ---------------------------------------------------------------- Seitenleiste
  function side() {
    const s = state(), q = s.q.toLowerCase();
    $('#q').value = s.q;
    $('#sort').value = s.sort;
    $('#year').value = s.y;
    $('#type').value = s.t;
    // Anzahl je Album mit Filter, dazu wie viele davon neu sind
    const f = pass(s), filt = s.y || s.m || s.t, cnt = [], nw = [];
    let all = 0, allNew = 0;
    for (const a of D.assets) if (f(a)) {
      all++; cnt[a[1]] = (cnt[a[1]] || 0) + 1;
      if (isNew(a)) { allNew++; nw[a[1]] = (nw[a[1]] || 0) + 1; }
    }
    D.albums.forEach((a, i) => { a.n = filt ? cnt[i] || 0 : a.count; a.nw = nw[i] || 0; });
    const cmp = {
      'date-desc': (a, b) => b.to.localeCompare(a.to), 'date-asc': (a, b) => a.from.localeCompare(b.from),
      // A–Z nach Ordnername inkl. Datum (Reihenfolge im Index), nicht nach dem angezeigten Namen
      name: (a, b) => D.albums.indexOf(a) - D.albums.indexOf(b), 'name-desc': (a, b) => D.albums.indexOf(b) - D.albums.indexOf(a),
      count: (a, b) => b.n - a.n,
    }[s.sort] || (() => 0);
    const list = D.albums.filter(a => (!q || a.name.toLowerCase().includes(q)) && a.n).sort(cmp);
    const link = (href, name, n, on, k) => `<li><a href="${href}"${on ? ' class="on"' : ''}><span class="n">${esc(name)}</span>` +
      `<span class="c">${n}${k ? ` <span class="nw" title="neu seit deinem letzten Besuch">+${k}</span>` : ''}</span></a></li>`;
    const view = ['map', 'grid'].includes(s.view) ? s.view : 'time';
    $('#list').innerHTML = link(url({...s, album: '', photo: '', view: s.view === 'tiles' ? 'tiles' : view}), 'Alle Fotos', all, !s.album) +
      (allNew ? link(url({...s, album: NEW, photo: '', view}), '✦ Neu seit deinem letzten Besuch', allNew, s.album === NEW) : '') +
      list.map(a => link(url({...s, album: a.slug, photo: '', view}), a.name, a.n, s.album === a.slug, a.nw)).join('') +
      (list.length ? '' : '<li class="mut" style="padding:8px 10px">Kein Album gefunden</li>');
    return list;
  }

  // ---------------------------------------------------------------- Timeline (Blocksatz, nach Monat und Tag)
  function rows(items, width) {
    const H = width < 600 ? 120 : 200, gap = 4, out = [];
    let row = [], sum = 0;
    for (const a of items) {
      row.push(a); sum += a[3];
      if (sum * H + gap * (row.length - 1) >= width) {
        out.push({items: row, h: (width - gap * (row.length - 1)) / sum});
        row = []; sum = 0;
      }
    }
    if (row.length) out.push({items: row, h: H});
    return out;
  }
  function more() {
    const main = $('#main'), w = main.clientWidth - parseFloat(getComputedStyle(main).paddingLeft) * 2;
    const end = Math.min(shown.length, done + CHUNK);
    let html = '', i = done;
    if (state().view === 'grid') {  // Raster: nur quadratische Kacheln, das erste Foto eines Monats trägt den Anker für die Zeitleiste
      for (; i < end; i++) {
        const a = shown[i], m = a[2].slice(0, 7), first = m && (!i || shown[i - 1][2].slice(0, 7) !== m);
        html += `<button class="ph"${first ? ` id="m-${m}"` : ''} data-id="${a[0]}"><img loading="lazy" alt="" src="${img(a, 'thumbnail')}">` +
          `${a[4] ? '<span class="v">▶</span>' : ''}</button>`;
      }
    }
    while (i < end) {  // ein Monat nach dem andern, ein Monat wird nie auf zwei Blöcke verteilt; darin je Tag ein Block
      const m = shown[i][2].slice(0, 7);
      html += m ? `<div class="anc" id="m-${m}"></div><h3>${MONTH.format(new Date(m + '-01T12:00'))}</h3>` : '<h3>Ohne Datum</h3>';
      while (i < shown.length && shown[i][2].slice(0, 7) === m) {
        const d = shown[i][2].slice(0, 10), grp = [];
        while (i < shown.length && shown[i][2].slice(0, 10) === d) grp.push(shown[i++]);
        if (m) html += `<h4>${esc(dayLabel(d))}</h4>`;
        for (const r of rows(grp, w)) {
          html += '<div class="row">' + r.items.map(a =>
            `<button class="ph" data-id="${a[0]}" style="width:${(a[3] * r.h).toFixed(1)}px;height:${r.h.toFixed(1)}px">` +
            `<img loading="lazy" alt="" src="${img(a, 'thumbnail')}">${a[4] ? '<span class="v">▶</span>' : ''}</button>`).join('') + '</div>';
        }
      }
    }
    done = i;
    $('#more')?.remove();
    $('#tl').insertAdjacentHTML('beforeend', html + (done < shown.length ? '<div id="more" style="height:1px"></div>' : ''));
    if (done < shown.length) io.observe($('#more'));
  }
  const io = new IntersectionObserver(e => { if (e.some(x => x.isIntersecting)) { io.disconnect(); more(); } }, {root: $('#main'), rootMargin: '1500px'});

  // ---------------------------------------------------------------- Zeitleiste rechts (wie in Immich): Jahre, Punkte für Monate
  // Höhe je Monat nach Anzahl Fotos; Klick oder Ziehen springt zum Monat (lädt bis dorthin nach)
  function scrub() {
    const el = $('#scrub');
    months = [];
    if ($('#tl')) for (let i = 0; i < shown.length; i++) {
      const m = shown[i][2].slice(0, 7);
      if (!m) break;  // „Ohne Datum“ steht zuletzt
      if (!months.length || months[months.length - 1].m !== m) months.push({m, i, n: 0});
      months[months.length - 1].n++;
    }
    el.hidden = months.length < 2;
    if (el.hidden) { el.innerHTML = ''; return; }
    const H = el.clientHeight - 24, tot = months.reduce((s, x) => s + x.n, 0);
    let y = 12, lbl = -99, dot = -99, html = '';
    months.forEach((x, k) => {
      x.y = y;
      if ((!k || months[k - 1].m.slice(0, 4) !== x.m.slice(0, 4)) && y - lbl >= 18) {
        html += `<span class="yr" style="top:${y.toFixed(1)}px">${x.m.slice(0, 4)}</span>`; lbl = dot = y;
      } else if (y - dot >= 8 && y - lbl >= 10) { html += `<i style="top:${y.toFixed(1)}px"></i>`; dot = y; }
      y += x.n / tot * H;
    });
    el.innerHTML = html + '<b id="pos"></b><span id="tip"></span>';
    pos();
  }
  const monthAt = y => months.reduce((p, x) => x.y <= y ? x : p, months[0]);
  function jump(x) {
    while (done <= x.i && done < shown.length) more();
    const a = document.getElementById('m-' + x.m);
    if (a) $('#main').scrollTop = a.offsetTop + (a.classList.contains('anc') ? 30 : -8);  // Monatstitel genau an seiner festen Position (Abstand + top:-8px)
  }
  function pos() {  // Strich auf der Zeitleiste beim Monat, der gerade oben steht
    const p = $('#pos'), st = $('#main').scrollTop;
    if (!p) return;
    let cur = months[0];
    for (const x of months) { const a = document.getElementById('m-' + x.m); if (!a || a.offsetTop > st + 30) break; cur = x; }
    p.style.top = cur.y.toFixed(1) + 'px';
  }

  // ---------------------------------------------------------------- Ansicht
  function render(force) {
    if (!D) return;
    const s = state(), key = url({...s, photo: ''});
    if (key === drawn && !force) {  // nur die Lightbox hat sich geändert: Liste und Scrollposition bleiben
      if (s.photo) open(s.photo); else close(true);
      return;
    }
    drawn = key;
    const list = side(), main = $('#main');
    $('#play').hidden = (s.view === 'tiles' && !s.album) || s.view === 'map';
    for (const v of ['time', 'grid', 'tiles', 'map']) $('#v' + v[0].toUpperCase() + v.slice(1)).classList.toggle('on', s.view === v);
    document.body.classList.remove('side');
    M = null;
    const isN = s.album === NEW, al = s.album && !isN ? bySlug[s.album] : null;
    const filt = [[s.m && monthName(s.m), s.y].filter(Boolean).join(' '), s.t === 'foto' ? 'nur Fotos' : s.t === 'video' ? 'nur Videos' : '']
      .filter(Boolean).map(x => ' · ' + x).join('');
    const foc = document.activeElement && document.activeElement.id === 'aq' ? document.activeElement.selectionStart : -1;
    if (s.album && !al && !isN) {
      main.innerHTML = '<p class="empty">Dieses Album gibt es nicht (mehr).</p>';
    } else if (s.view === 'tiles' && !al && !isN) {
      // Suche oben: Albumname, Jahr, Monat; Kacheln oder Liste
      const opt = (v, t, on) => `<option value="${v}"${on ? ' selected' : ''}>${esc(t)}</option>`;
      main.innerHTML = `<div class="head"><h2>Alben</h2><span class="mut">${list.length} von ${D.albums.length}${esc(filt)}</span></div>` +
        `<div class="abar"><input id="aq" type="search" placeholder="Albumname …" autocomplete="off" value="${esc(s.q)}">` +
        `<select id="ay" aria-label="Jahr">${opt('', 'Alle Jahre')}${years.map(y => opt(y, y, y === s.y)).join('')}</select>` +
        `<select id="am" aria-label="Monat">${opt('', 'Alle Monate')}${Array.from({length: 12}, (_, i) => String(i + 1).padStart(2, '0'))
          .map(m => opt(m, monthName(m), m === s.m)).join('')}</select>` +
        `<div class="seg" role="group" aria-label="Darstellung"><button data-l=""${s.l ? '' : ' class="on"'}>Kacheln</button>` +
        `<button data-l="list"${s.l ? ' class="on"' : ''}>Liste</button></div></div>` +
        (!list.length ? '<p class="empty">Kein Album gefunden.</p>' : s.l ? '<div class="alist" role="list">' +
          '<div class="ar hd"><span></span><span>Album</span><span>Jahr</span><span class="cn">Fotos</span></div>' + list.map(m => {
            const c = D.assets.find(a => a[0] === m.cover), f = (m.from || '').slice(0, 4), t = (m.to || '').slice(0, 4);
            return `<a class="ar" role="listitem" href="${url({...s, album: m.slug, view: 'time'})}"><span class="th">${c ? `<img loading="lazy" alt="" src="${img(c, 'thumbnail')}">` : ''}</span>` +
              `<span class="nm"><b>${esc(m.name)}</b>${m.nw ? ` <span class="nw" title="neu seit deinem letzten Besuch">+${m.nw}</span>` : ''}</span>` +
              `<span class="yr">${esc(f === t ? f : `${f}–${t}`)}</span><span class="cn">${m.n}</span></a>`;
          }).join('') + '</div>' : '<div class="tiles">' + list.map(m => {
          const c = D.assets.find(a => a[0] === m.cover);
          return `<a class="tile" href="${url({...s, album: m.slug, view: 'time'})}"><div class="img">${c ? `<img loading="lazy" alt="" src="${img(c, 'thumbnail')}">` : ''}` +
            `${m.nw ? '<span class="new">Neu</span>' : ''}</div>` +
            `<b>${esc(m.name)}</b><span class="mut">${esc(range(m))} · ${m.n} ${m.n === 1 ? 'Foto' : 'Fotos'}</span></a>`;
        }).join('') + '</div>');
      if (foc >= 0) { const q = $('#aq'); q.focus(); q.setSelectionRange(foc, foc); }
    } else {
      const nr = al ? D.albums.indexOf(al) : -1, f = pass(s);
      shown = D.assets.filter(a => (nr < 0 || a[1] === nr) && (!isN || isNew(a)) && f(a));
      done = 0;
      main.innerHTML = `<div class="head"><h2>${esc(isN ? 'Neu seit deinem letzten Besuch' : al ? al.name : 'Alle Fotos')}</h2>` +
        `<span class="mut">${shown.length} ${shown.length === 1 ? 'Foto' : 'Fotos'}${al ? ' · ' + esc(range(al)) : ''}${esc(filt)}</span></div>` +
        (al && al.desc ? `<p class="desc">${esc(al.desc)}</p>` : '') +
        (s.view === 'map' ? '<div id="map"></div>' : shown.length ? `<div id="tl"${s.view === 'grid' ? ' class="sq"' : ''}></div>` : '<p class="empty">Keine Fotos.</p>');
      if (s.view === 'map') { map(shown); document.title = (al ? al.name + ' – ' : '') + D.title; if (s.photo) open(s.photo); else close(true); scrub(); return; }
      scrub();  // Zeitleiste vor dem Layout einblenden, sonst stimmt die Breite der Zeilen nicht
      main.scrollTop = 0;
      layoutW = main.clientWidth;
      if (shown.length) more();
    }
    scrub();
    document.title = (isN ? 'Neu – ' : al ? al.name + ' – ' : '') + D.title;
    if (s.photo) open(s.photo); else close(true);
  }

  // ---------------------------------------------------------------- Karte: Kacheln von OpenStreetMap, Fotos in Gruppen
  // Orte gibt es nur aus Alben, die in der Verwaltung dafür freigegeben sind, auf ca. 1 km gerundet
  const TS = 256;
  const merc = (g, z) => {
    const n = TS * 2 ** z, r = g[0] * Math.PI / 180;
    return [(g[1] + 180) / 360 * n, (1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2 * n];
  };
  let M = null;
  function fit(pts, minZ) {  // grösster Zoom, bei dem alle Punkte Platz haben (mindestens minZ)
    const w = M.el.clientWidth - 100, h = M.el.clientHeight - 100;
    for (M.z = 16; ; M.z--) {
      let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
      for (const a of pts) {
        const [x, y] = merc(D.geo[a[0]], M.z);
        x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y);
      }
      M.x = (x0 + x1) / 2; M.y = (y0 + y1) / 2;
      if (M.z <= minZ || (x1 - x0 <= w && y1 - y0 <= h)) return;
    }
  }
  function map(items) {
    const el = $('#map'), pts = items.filter(a => D.geo[a[0]]);
    if (!pts.length) { el.outerHTML = '<p class="empty">Keine Fotos mit freigegebenem Ort.</p>'; return; }
    if (pts.length < items.length) $('.head .mut').insertAdjacentText('beforeend', ` · ${pts.length} mit Ort`);
    M = {el, pts, z: 1, x: 0, y: 0, cl: []};
    el.innerHTML = '<div class="ly"></div><div class="zm"><button data-z="1" aria-label="Vergrössern">+</button><button data-z="-1" aria-label="Verkleinern">−</button></div>' +
      '<a class="attr" href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">© OpenStreetMap-Mitwirkende</a>';
    fit(pts, 2);
    draw();
    if (window.umami) umami.track('Karte');
  }
  function draw() {
    const w = M.el.clientWidth, h = M.el.clientHeight, n = 2 ** M.z, x0 = M.x - w / 2, y0 = M.y - h / 2;
    let html = '';
    for (let ty = Math.max(0, Math.floor(y0 / TS)); ty <= Math.min(n - 1, Math.floor((y0 + h) / TS)); ty++)
      for (let tx = Math.floor(x0 / TS); tx <= Math.floor((x0 + w) / TS); tx++)  // OSM verlangt einen Referer
        html += `<img class="t" alt="" referrerpolicy="strict-origin-when-cross-origin" style="left:${tx * TS - x0}px;top:${ty * TS - y0}px" ` +
          `src="https://tile.openstreetmap.org/${M.z}/${((tx % n) + n) % n}/${ty}.png">`;
    const cl = new Map();  // Gruppen im Raster von 64 px, Bild = neuestes Foto
    for (const a of M.pts) {
      const [x, y] = merc(D.geo[a[0]], M.z), k = Math.floor(x / 64) + ',' + Math.floor(y / 64);
      if (!cl.has(k)) cl.set(k, {x: 0, y: 0, items: []});
      const c = cl.get(k); c.x += x; c.y += y; c.items.push(a);
    }
    M.cl = [...cl.values()];
    M.cl.forEach((c, i) => {
      const x = c.x / c.items.length - x0, y = c.y / c.items.length - y0;
      if (x < -40 || y < -40 || x > w + 40 || y > h + 40) return;
      html += `<button class="mk" data-c="${i}" style="left:${x.toFixed(1)}px;top:${y.toFixed(1)}px" aria-label="${c.items.length} Fotos">` +
        `<img alt="" loading="lazy" src="${img(c.items[0], 'thumbnail')}">${c.items.length > 1 ? `<b>${c.items.length}</b>` : ''}</button>`;
    });
    const ly = M.el.querySelector('.ly');
    ly.style.transform = '';
    ly.innerHTML = html;
  }
  function zoom(d, cx, cy) {  // um den Punkt cx/cy im Ausschnitt
    const z = Math.min(18, Math.max(2, M.z + d)), w = M.el.clientWidth, h = M.el.clientHeight;
    if (z === M.z) return;
    cx ??= w / 2; cy ??= h / 2;
    const f = 2 ** (z - M.z);
    M.x = (M.x - w / 2 + cx) * f - cx + w / 2; M.y = (M.y - h / 2 + cy) * f - cy + h / 2; M.z = z;
    draw();
  }
  function mapClick(e) {
    const zb = e.target.closest('.zm button'), mk = e.target.closest('.mk');
    if (zb) zoom(+zb.dataset.z);
    if (!mk) return;
    const c = M.cl[+mk.dataset.c];
    if (c.items.length > 1 && M.z < 16) { fit(c.items, M.z + 2); draw(); return; }
    shown = c.items;  // Lightbox blättert durch die Fotos dieser Gruppe
    history.pushState(null, '', url({...state(), photo: c.items[0][0]}));
    open(c.items[0][0]);
  }
  let pan = null, wt = 0;
  $('#main').addEventListener('pointerdown', e => {
    if (!M || !e.target.closest('#map') || e.target.closest('button,a')) return;
    pan = {x: e.clientX, y: e.clientY, dx: 0, dy: 0};
    M.el.setPointerCapture(e.pointerId);
  });
  $('#main').addEventListener('pointermove', e => {
    if (!pan) return;
    pan.dx = e.clientX - pan.x; pan.dy = e.clientY - pan.y;
    M.el.querySelector('.ly').style.transform = `translate(${pan.dx}px,${pan.dy}px)`;
  });
  $('#main').addEventListener('pointerup', () => { if (!pan) return; M.x -= pan.dx; M.y -= pan.dy; pan = null; draw(); });
  $('#main').addEventListener('wheel', e => {
    if (!M || !e.target.closest('#map')) return;
    e.preventDefault();
    if (Date.now() - wt < 250) return;
    wt = Date.now();
    const r = M.el.getBoundingClientRect();
    zoom(e.deltaY < 0 ? 1 : -1, e.clientX - r.left, e.clientY - r.top);
  }, {passive: false});
  $('#main').addEventListener('dblclick', e => {
    if (!M || !e.target.closest('#map') || e.target.closest('button,a')) return;
    const r = M.el.getBoundingClientRect();
    zoom(1, e.clientX - r.left, e.clientY - r.top);
  });

  // ---------------------------------------------------------------- Lightbox
  function open(id) {
    if (!shown.some(a => a[0] === id)) shown = D.assets;
    lbIdx = shown.findIndex(a => a[0] === id);
    if (lbIdx < 0) return close(true);
    show();
  }
  function show() {
    const a = shown[lbIdx], al = D.albums[a[1]];
    $('#lbm').innerHTML = a[4]
      ? `<video controls autoplay playsinline ${D.download ? '' : 'controlslist="nodownload" disablepictureinpicture'} poster="${img(a, 'preview')}" src="${video(a)}"></video>`
      : `<img alt="" src="${img(a, 'preview')}">`;
    $('#lb img')?.addEventListener('contextmenu', e => D.download || e.preventDefault());
    const copy = $('aside .cr').textContent.split(' · ')[0];  // „© 2026 Name“, ohne Namen weglassen
    $('#cap').textContent = [al ? al.name : '', a[2] ? DAY.format(new Date(a[2])) : '', /^© \d{4} ./.test(copy) ? copy : '']
      .filter(Boolean).join(' · ');
    heartBtn();
    $('#lb').classList.add('on');
    for (const n of [lbIdx - 1, lbIdx + 1]) if (shown[n] && !shown[n][4]) new Image().src = img(shown[n], 'preview');
    tick();
  }
  function close(silent) {
    play(false);
    $('#lb').classList.remove('on');
    $('#lbm').innerHTML = '';
    lbIdx = -1;
    if (!silent && state().photo) history.pushState(null, '', url({...state(), photo: ''}));
  }
  const step = d => {
    if (lbIdx < 0 || !shown[lbIdx + d]) return;
    lbIdx += d;
    history.replaceState(null, '', url({...state(), photo: shown[lbIdx][0]}));
    show();
  };

  // ---------------------------------------------------------------- Diashow: alle 5 s weiter, Videos bis zum Ende, danach wieder von vorn
  let playing = false, slideT = 0;
  function tick() {
    clearTimeout(slideT);
    if (!playing) return;
    const next = () => playing && step(shown[lbIdx + 1] ? 1 : -lbIdx), v = $('#lbm video');
    if (v) v.onended = next; else slideT = setTimeout(next, 5000);
  }
  function play(on) {
    if (on === playing) return;
    playing = on;
    $('#lb').classList.toggle('play', on);
    $('#lb .p').textContent = on ? '❚❚' : '▶';
    if (on) {
      if (document.fullscreenEnabled && !document.fullscreenElement) $('#lb').requestFullscreen().catch(() => {});
      if (window.umami) umami.track('Diashow');
    } else if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    tick();
  }

  // ---------------------------------------------------------------- Herz: anonym, eines pro Foto und Browser (gemerkt im Browser)
  let mine = new Set();
  try { mine = new Set(JSON.parse(localStorage.getItem('hearts') || '[]')); } catch (e) {}
  function heartBtn() {
    const id = shown[lbIdx][0], on = mine.has(id), b = $('#lb .h');
    b.classList.toggle('on', on);
    b.firstChild.textContent = on ? '♥' : '♡';
    b.lastChild.textContent = hearts[id] || '';
    b.setAttribute('aria-pressed', on);
  }
  async function heart() {
    if (lbIdx < 0) return;
    const id = shown[lbIdx][0], on = !mine.has(id);
    try {
      const r = await fetch('/heart', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({id, on})});
      if (!r.ok) return;
      hearts[id] = (await r.json()).n;
    } catch (e) { return; }
    mine[on ? 'add' : 'delete'](id);
    try { localStorage.setItem('hearts', JSON.stringify([...mine])); } catch (e) {}
    if (on && window.umami) umami.track('Herz');
    if (lbIdx >= 0 && shown[lbIdx][0] === id) heartBtn();
  }
  $('#lb .h').onclick = heart;

  // ---------------------------------------------------------------- QR-Code und Link der aktuellen Seite (Album, Foto)
  function qr() {
    const p = location.pathname + location.search;
    $('#qr img').src = '/qr.svg?p=' + encodeURIComponent(p);
    $('#qrUrl').textContent = $('#qrUrl').href = location.href;
    $('#qrCopy').textContent = 'Link kopieren';
    $('#qr').classList.add('on');
    if (playing) play(false);
    if (window.umami) umami.track('QR-Code');
  }
  $('#share').onclick = $('#lb .q').onclick = qr;
  $('#qrClose').onclick = () => $('#qr').classList.remove('on');
  $('#qr').addEventListener('click', e => { if (e.target.id === 'qr') $('#qr').classList.remove('on'); });
  $('#qrCopy').onclick = () => navigator.clipboard.writeText(location.href).then(() => { $('#qrCopy').textContent = '✓ Kopiert'; }, () => {});
  $('#lb .p').onclick = () => play(!playing);
  $('#play').onclick = () => {  // Diashow ab dem ersten Foto der Timeline
    if (!$('#tl') || !shown.length) return;
    history.pushState(null, '', url({...state(), photo: shown[0][0]}));
    open(shown[0][0]);
    play(true);
  };

  // ---------------------------------------------------------------- Ereignisse
  $('#main').addEventListener('click', e => {
    if (M && e.target.closest('#map')) return mapClick(e);
    const lb = e.target.closest('.abar [data-l]');
    if (lb) return go({l: lb.dataset.l}, true);
    const b = e.target.closest('.ph');
    if (b) { history.pushState(null, '', url({...state(), photo: b.dataset.id})); open(b.dataset.id); }
  });
  document.addEventListener('click', e => {
    const a = e.target.closest('a[href^="/"]:not([target])');
    if (!a || e.ctrlKey || e.metaKey || e.shiftKey || e.button) return;
    e.preventDefault();
    history.pushState(null, '', a.getAttribute('href'));
    render();
  });
  $('#vTime').onclick = () => go({view: 'time'});
  $('#vGrid').onclick = () => go({view: 'grid'});
  $('#vTiles').onclick = () => go({view: 'tiles', album: ''});
  $('#vMap').onclick = () => go({view: 'map'});
  $('#year').onchange = e => go({y: e.target.value}, true);
  $('#type').onchange = e => go({t: e.target.value}, true);
  // Umami zählt Seitenaufrufe ohne ?q= (data-exclude-search); die Suche geht als Ereignis, erst nach einer Tipp-Pause
  let qTimer;
  const search = v => {
    go({q: v.trim()}, true);
    clearTimeout(qTimer);
    qTimer = setTimeout(() => state().q && window.umami && umami.track('Suche', {q: state().q}), 1500);
  };
  $('#q').oninput = e => search(e.target.value);
  // Suche über den Alben (wird mit der Ansicht neu gezeichnet, daher über #main)
  $('#main').addEventListener('input', e => { if (e.target.id === 'aq') search(e.target.value); });
  $('#main').addEventListener('change', e => {
    if (e.target.id === 'ay') go({y: e.target.value}, true);
    if (e.target.id === 'am') go({m: e.target.value}, true);
  });
  $('#sort').onchange = e => go({sort: e.target.value}, true);
  $('#menu').onclick = () => document.body.classList.toggle('side');
  // Handy: Seitenleiste schliessen mit ✕, Tipp daneben oder Wischen nach links
  const sideOff = () => document.body.classList.remove('side');
  $('#sideX').onclick = sideOff;
  $('#scrim').onclick = sideOff;
  let sx = null;
  $('aside').addEventListener('touchstart', e => { sx = e.touches[0].clientX; }, {passive: true});
  $('aside').addEventListener('touchend', e => { if (sx !== null && sx - e.changedTouches[0].clientX > 60) sideOff(); sx = null; });
  // Info und Urheberrecht (#info in der Adresse, damit direkt verlinkbar)
  const info = on => {
    $('#info').classList.toggle('on', on);
    if (on) { sideOff(); if (location.hash !== '#info') history.replaceState(null, '', location.pathname + location.search + '#info'); }
    else if (location.hash === '#info') history.replaceState(null, '', location.pathname + location.search);
  };
  $('aside .cr').onclick = e => { e.preventDefault(); info(true); };
  $('#infoClose').onclick = () => info(false);
  $('#info').addEventListener('click', e => { if (e.target.id === 'info') info(false); });
  if (location.hash === '#info') info(true);
  window.addEventListener('hashchange', () => info(location.hash === '#info'));
  $('#lb .x').onclick = () => close();
  $('#lb .l').onclick = () => step(-1);
  $('#lb .r').onclick = () => step(1);
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && $('#qr').classList.contains('on')) return $('#qr').classList.remove('on');
    if (e.key === 'Escape' && $('#info').classList.contains('on')) return info(false);
    if (e.key === 'Escape' && document.body.classList.contains('side')) return sideOff();
    if (lbIdx < 0) return;
    if (e.key === ' ' && !e.target.closest('input,button')) { e.preventDefault(); play(!playing); }
    if (e.key === 'Escape') close();
    if (e.key === 'ArrowLeft') step(-1);
    if (e.key === 'ArrowRight') step(1);
    if ((e.key === 'h' || e.key === 'H') && !e.target.closest('input')) heart();
  });
  let tx = null;
  $('#lb').addEventListener('touchstart', e => { tx = e.touches[0].clientX; }, {passive: true});
  $('#lb').addEventListener('touchend', e => {
    if (tx === null) return;
    const dx = e.changedTouches[0].clientX - tx; tx = null;
    if (Math.abs(dx) > 50) step(dx < 0 ? 1 : -1);
  });
  const sc = $('#scrub');
  let drag = false, pf = 0;
  const tip = e => {
    const x = monthAt(e.clientY - sc.getBoundingClientRect().top), t = $('#tip');
    t.textContent = MONTH.format(new Date(x.m + '-01T12:00'));
    t.style.top = x.y.toFixed(1) + 'px'; t.style.display = 'block';
    return x;
  };
  sc.addEventListener('pointerdown', e => { if (!months.length) return; drag = true; sc.setPointerCapture(e.pointerId); jump(tip(e)); });
  sc.addEventListener('pointermove', e => { if (!months.length) return; const x = tip(e); if (drag) jump(x); });
  sc.addEventListener('pointerup', () => { drag = false; });
  sc.addEventListener('pointerleave', () => { if (!drag && $('#tip')) $('#tip').style.display = 'none'; });
  $('#main').addEventListener('scroll', () => { cancelAnimationFrame(pf); pf = requestAnimationFrame(pos); }, {passive: true});
  window.addEventListener('popstate', render);
  let rt;
  window.addEventListener('resize', () => {
    clearTimeout(rt);
    rt = setTimeout(() => {
      if (M) draw();
      else if (Math.abs($('#main').clientWidth - layoutW) > 20 && state().view === 'time' && lbIdx < 0) render(true); else scrub();
    }, 200);
  });

  // Hell/Dunkel: Wahl merken, sonst System
  const theme = t => { try { t ? localStorage.setItem('theme', t) : 0; } catch (e) {} if (t) document.documentElement.dataset.theme = t; };
  try { theme(localStorage.getItem('theme')); } catch (e) {}
  $('#theme').onclick = () => {
    const dark = document.documentElement.dataset.theme ? document.documentElement.dataset.theme === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches;
    theme(dark ? 'light' : 'dark');
  };

  fetch('/index.json').then(r => r.json()).then(d => {
    D = d;
    D.geo = D.geo || {};
    d.albums.forEach(a => { bySlug[a.slug] = a; });
    $('#vMap').hidden = !Object.keys(D.geo).length;
    years = [...new Set(d.assets.map(a => a[2].slice(0, 4)).filter(Boolean))].sort().reverse();
    $('#year').insertAdjacentHTML('beforeend', years.map(y => `<option>${y}</option>`).join(''));
    render();
    fetch('/hearts.json').then(r => r.json()).then(h => { hearts = h; if (lbIdx >= 0) heartBtn(); }).catch(() => {});
  }).catch(() => { $('#main').innerHTML = '<p class="empty">Die Galerie konnte nicht geladen werden.</p>'; });
})();
