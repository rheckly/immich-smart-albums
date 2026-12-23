/* Kontaktliste und Kontaktfelder, wiederverwendbar für alle Marken mit Kontaktverwaltung.
 *
 * Die Datei kennt keine Marke: sie liest keine globalen Namen, macht keine Abrufe und speichert nur den gesetzten Filter
 * (localStorage, Name aus `key`). Alles Markeneigene kommt über Optionen.
 *
 * hpContacts.list(o) baut Suche, Filter-Chips, erweiterten Filter, Auswahl mit Aktionen und eine sortierbare Tabelle in o.el:
 *   el           Element, das die Liste füllt
 *   key          Name des gespeicherten Filters, z.B. 'ctFlt'
 *   items()      alle Einträge
 *   id(r)        Schlüssel, name(r) Anzeigename, search(r) durchsuchter Text
 *   cols         Spalten [{k,t,cls,val(r),html(r),desc}]: die erste ist der Name; desc = zuerst absteigend sortieren
 *   chips        Zustände [[k,Text,test(r)]], der erste ohne Schlüssel ist «alle»
 *   hint(k)      HTML unter den Chips zum gewählten Zustand k, leer = nichts
 *   marks        Merkmale für den erweiterten Filter [[k,Name,'mit …','ohne …',test(r)]]
 *   acts()       Aktionen für die Auswahl [[k,Text]], run(k,Einträge) führt sie aus
 *   open(id)     Zeile angeklickt, cur() Schlüssel des offenen Eintrags, rowCls(r) zusätzliche Klasse
 *   placeholder  Suchfeld, add {t,run} Knopf daneben, empty/none Text ohne Einträge / ohne Treffer
 *   pane         {open(Titel,html,Knöpfe),body()}: Panel für den erweiterten Filter; filterTitle, filterNoun (Mehrzahl)
 *   t(s,…)       Übersetzer, Vorgabe: deutscher Text mit eingesetzten {0}
 * Rückgabe: {draw(), picked(), clear(), reset(), filter()}
 *
 * hpContacts.fields / values / fieldError: Formular der gemeinsamen Kontaktfelder; name, initials, birth, birthIso, mail, doubles: Helfer.
 *
 * Nötige Klassen der Marke: ltab rct r ck num hs lo sel pk off thS thA · fchip on rfOn rfSep rfRow seg · saBar pri saX paneBtn
 * · addB row muted err · ctFld ctNm okc
 */
(function(){
'use strict';
const E=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const T0=(s,...a)=>s.replace(/\{(\d)\}/g,(m,i)=>a[i]);
const N=s=>String(s||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase();

function list(o){
  const t=o.t||T0,S={q:'',chip:'',k:o.sort||o.cols[0].k,d:1,flt:{},pick:new Set(),last:null,act:'',shown:[],base:[]};
  const q1=s=>o.el.querySelector(s);
  try{S.flt=JSON.parse(localStorage.getItem(o.key))||{}}catch(e){}
  const save=()=>{try{localStorage.setItem(o.key,JSON.stringify(S.flt))}catch(e){}};
  const marks=o.marks||[],chips=o.chips||[],col=()=>o.cols.find(c=>c.k===S.k)||o.cols[0];
  const fits=(r,skip)=>marks.every(([k,,,,f])=>k===skip||!S.flt[k]||!!f(r)===(S.flt[k]==='has'));
  // Kopf nur einmal aufbauen: das Suchfeld behält beim Tippen den Fokus
  o.el.innerHTML=`<div class="row"><input type="search" data-e="q" autocomplete="off" placeholder="${E(t(o.placeholder))}" aria-label="${E(t(o.placeholder))}" style="flex:1;width:auto"><span class="muted" data-e="n"></span>${o.add?`<button class="addB" type="button" data-a="add">${E(t(o.add.t))}</button>`:''}</div>
<div class="row" data-e="chips" style="margin-top:10px;gap:6px;flex-wrap:wrap"></div><div data-e="hint"></div><div data-e="bar"></div>
<div style="overflow-x:auto;margin-top:10px"><table class="ltab rct"><thead><tr><th class="ck"><input type="checkbox" data-e="all" aria-label="${E(t('Alle Treffer auswählen'))}"></th>${o.cols.map(c=>`<th data-sk="${E(c.k)}" class="${c.cls||''}"><button class="thS" type="button"><span>${E(t(c.t))}</span><span class="thA" aria-hidden="true"></span></button></th>`).join('')}<th></th></tr></thead><tbody data-e="rows"></tbody></table></div>`;

  function draw(){
    const all=o.items(),ids=new Set(all.map(o.id)),w=N(S.q).split(/\s+/).filter(Boolean);
    for(const id of [...S.pick])if(!ids.has(id))S.pick.delete(id);
    const ch=chips.find(c=>c[0]===S.chip),nf=marks.filter(([k])=>S.flt[k]).length;
    S.base=all.filter(r=>{const x=N(o.search(r));return w.every(p=>x.includes(p))&&(!ch||!ch[2]||ch[2](r))});
    const c=col(),v=new Map(S.base.map(r=>[r,c.val(r)]));
    const rows=S.base.filter(r=>fits(r)).sort((a,b)=>{const x=v.get(a),y=v.get(b);return (x<y?-1:x>y?1:0)*S.d});
    S.shown=rows.map(o.id);
    q1('[data-e=n]').textContent=t('{0} von {1}',rows.length,all.length);
    q1('[data-e=chips]').innerHTML=chips.map(([k,n,f])=>`<button type="button" class="fchip${S.chip===k?' on':''}" aria-pressed="${S.chip===k}" data-a="chip" data-v="${E(k)}"><span>${E(t(n))}</span> <span style="opacity:.7">${f?all.filter(f).length:all.length}</span></button>`).join('')
      +(marks.length?`<span class="rfSep"></span><button type="button" class="fchip${nf?' on':''}" data-a="filter">${nf?E(t('Filter {0} …',nf)):E(t('Filter …'))}</button>`:'')
      +marks.filter(([k])=>S.flt[k]).map(([k,,a,b])=>`<button type="button" class="fchip rfOn" title="${E(t('Filter entfernen'))}" data-a="unset" data-v="${E(k)}"><span>${E(t(S.flt[k]==='has'?a:b))}</span> <span>×</span></button>`).join('')
      +(nf>1?`<button type="button" class="fchip rfOn" data-a="reset">${E(t('alle zurücksetzen'))}</button>`:'');
    q1('[data-e=hint]').innerHTML=o.hint&&o.hint(S.chip)||'';
    const a=q1('[data-e=all]');a.checked=!!S.shown.length&&S.shown.every(i=>S.pick.has(i));a.indeterminate=!a.checked&&S.shown.some(i=>S.pick.has(i));
    o.el.querySelectorAll('th[data-sk]').forEach(h=>{const on=h.dataset.sk===c.k;
      if(on)h.setAttribute('aria-sort',S.d>0?'ascending':'descending');else h.removeAttribute('aria-sort');h.querySelector('.thA').textContent=on?(S.d>0?'▲':'▼'):''});
    const cur=o.cur&&o.cur();
    q1('[data-e=rows]').innerHTML=rows.map(r=>{const id=o.id(r),n=E(o.name(r)),p=S.pick.has(id);
      return `<tr class="r${id===cur?' sel':''}${p?' pk':''}${o.rowCls&&o.rowCls(r)?' '+o.rowCls(r):''}" data-id="${E(id)}"><td class="ck"><input type="checkbox" aria-label="${E(t('{0} auswählen',o.name(r)))}"${p?' checked':''}></td>${o.cols.map(x=>`<td class="${x.cls||''}">${x.html(r)}</td>`).join('')}<td class="num"><button class="paneBtn" type="button" title="${E(t('Details öffnen'))}" aria-label="${E(t('Details zu {0} öffnen',o.name(r)))}">&gt;</button></td></tr>`}).join('')
      ||`<tr><td colspan="${o.cols.length+2}" class="muted">${E(t(all.length?o.none:o.empty))}</td></tr>`;
    bar();pane()}

  function bar(){const n=S.pick.size,b=q1('[data-e=bar]');if(!n){b.innerHTML='';return}
    b.innerHTML=`<div class="saBar" role="toolbar" aria-label="${E(t('Aktionen für die Auswahl'))}"><b>${E(t('{0} ausgewählt',n))}</b>
<select aria-label="${E(t('Aktion'))}"><option value="">${E(t('Aktion wählen …'))}</option>${o.acts().map(([k,x])=>`<option value="${E(k)}"${S.act===k?' selected':''}>${E(t(x))}</option>`).join('')}</select>
<button class="pri" type="button" data-a="run"${S.act?'':' disabled'}>${E(t('Ausführen'))}</button><button class="saX" type="button" data-a="none" title="${E(t('Auswahl aufheben'))}" aria-label="${E(t('Auswahl aufheben'))}">✕</button></div>`}

  // Erweiterter Filter: pro Merkmal egal / hat / fehlt, alle zusammen (UND)
  function pane(){const b=o.pane&&o.pane.body(),el=b&&b.querySelector('[data-e=marks]');if(!el)return;
    el.innerHTML=marks.map(([k,n,,,f])=>{const x=S.base.filter(r=>fits(r,k)),h=x.filter(f).length,v=S.flt[k]||'';
      const B=(z,txt)=>`<button type="button" class="${v===z?'on':''}" aria-pressed="${v===z}" data-m="${E(k)}" data-v="${z}">${E(txt)}</button>`;
      return `<div class="rfRow"><span>${E(t(n))}</span><div class="seg">${B('',t('egal'))}${B('has',t('hat {0}',h))}${B('no',t('fehlt {0}',x.length-h))}</div></div>`}).join('')}
  function filter(){
    const b=o.pane.open(t(o.filterTitle),`<p class="muted" style="margin-top:0">${E(t('Pro Merkmal: egal, hat oder fehlt. Mehrere Filter gelten zusammen. Die Zahl zeigt, wie viele {0} dann übrig bleiben.',t(o.filterNoun)))}</p><p><button type="button" data-m="*">${E(t('Alle zurücksetzen'))}</button></p><div data-e="marks"></div>`);
    b.onclick=e=>{const x=e.target.closest('[data-m]');if(!x)return;if(x.dataset.m==='*')reset();else set(x.dataset.m,x.dataset.v)};pane()}
  const set=(k,v)=>{if(v)S.flt[k]=v;else delete S.flt[k];save();draw()};
  const reset=()=>{S.flt={};save();draw()};
  const clear=()=>{S.pick.clear();S.act='';draw()};
  const picked=()=>o.items().filter(r=>S.pick.has(o.id(r)));
  function mark(id,on,shift){const i=S.shown.indexOf(id),k=S.shown.indexOf(S.last);
    (shift&&i>=0&&k>=0?S.shown.slice(Math.min(i,k),Math.max(i,k)+1):[id]).forEach(x=>on?S.pick.add(x):S.pick.delete(x));S.last=id;draw()}

  o.el.oninput=e=>{if(e.target.matches('[data-e=q]')){S.q=e.target.value;draw()}};
  o.el.onchange=e=>{if(e.target.matches('.saBar select')){S.act=e.target.value;bar()}};
  o.el.onclick=e=>{const x=e.target,a=x.closest('[data-a]'),h=x.closest('th[data-sk]'),tr=x.closest('tr[data-id]');
    if(x.matches('[data-e=all]')){const on=x.checked;S.shown.forEach(i=>on?S.pick.add(i):S.pick.delete(i));draw();return}
    if(a){const v=a.dataset.v;({add:()=>o.add.run(),chip:()=>{S.chip=v;draw()},filter,unset:()=>set(v,''),reset,none:clear,
      run:()=>{const r=picked();if(S.act&&r.length)o.run(S.act,r)}})[a.dataset.a]();return}
    if(h){const k=h.dataset.sk,c=o.cols.find(y=>y.k===k);S.d=k===S.k?-S.d:c.desc?-1:1;S.k=k;draw();return}
    if(!tr)return;
    if(x.closest('td.ck')){if(x.matches('input'))mark(tr.dataset.id,x.checked,e.shiftKey);return}
    o.open(tr.dataset.id)};
  return {draw,picked,clear,reset,filter}}

/* Kontaktfelder: Reihenfolge und Namen kommen vom Adressbuch (fields), hier liegen Beschriftung, Eingabe und Fehlerplatz */
const LABEL={first:'Vorname',last:'Nachname',email:'E-Mail',phone:'Telefon',lang:'Sprache',birth:'Geburtstag',note:'Notiz'};
const OPTIONAL=['phone','birth','note'];
const name=c=>`${c.first||''} ${c.last||''}`.trim()||c.email||'?';
const initials=c=>(((c.first||'')[0]||'')+((c.last||'')[0]||'')||'?').toUpperCase();
const mail=c=>String((c&&c.email)||'').trim().toLowerCase();
const doubles=L=>{const n={};for(const c of L){const e=mail(c);if(e)n[e]=(n[e]||0)+1}return n};
// Geburtstag: gespeichert als 1966-05-17 oder --05-17, gezeigt und getippt als 17.5.1966 oder 17.5.
const birth=v=>{const m=/^(\d{4}|-)-(\d\d)-(\d\d)$/.exec(v||'');return m?`${+m[3]}.${+m[2]}.${m[1]==='-'?'':m[1]}`:v||''};
const birthIso=s=>{s=s.trim();const m=/^(\d{1,2})\.\s*(\d{1,2})\.?\s*(\d{4})?$/.exec(s);
  return m&&(!m[3]||/\.\s*\d{4}$/.test(s))?`${m[3]||'-'}-${m[2].padStart(2,'0')}-${m[1].padStart(2,'0')}`:s};
// Name nebeneinander, Notiz zuletzt; interne Felder (hide) werden nicht gezeigt, values() gibt sie unverändert zurück
const shown=(fields,hide=['has_overview'])=>[...fields.filter(f=>!hide.includes(f)&&f!=='note'),...fields.filter(f=>f==='note')];
function fields(c,pre,o){const t=o.t||T0,ph={birth:'z. B. 17.5.1966 oder 17.5.',...(o.ph||{})};
  const one=f=>{const v=c[f],id=pre+f;
    const i=f==='lang'?`<select id="${id}"><option value="de"${v!=='en'?' selected':''}>${E(t('Deutsch'))}</option><option value="en"${v==='en'?' selected':''}>${E(t('Englisch'))}</option></select>`
      :f==='note'?`<textarea id="${id}" maxlength="500">${E(v)}</textarea>`
      :`<input id="${id}" type="${f==='email'?'email':f==='phone'?'tel':'text'}" ${ph[f]?`placeholder="${E(t(ph[f]))}" `:''}spellcheck="false" autocomplete="off" value="${E(f==='birth'?birth(v):v)}">`;
    return `<div class="ctFld"><label for="${id}"><span>${E(t(LABEL[f]||f))}</span>${OPTIONAL.includes(f)?` <span class="muted" style="font-weight:400">${E(t('(freiwillig)'))}</span>`:''}</label><span class="okc" id="${id}Ok" hidden>✓</span>${i}<p class="err" id="${id}Err" hidden></p></div>`};
  const fs=shown(o.fields,o.hide),nm=fs.filter(f=>f==='first'||f==='last');
  return `<div class="ctNm">${nm.map(one).join('')}</div>`+fs.filter(f=>!nm.includes(f)).map(one).join('')}
const el=id=>document.getElementById(id);
const values=(pre,fs,cur)=>Object.fromEntries(fs.map(f=>{const e=el(pre+f);return [f,!e?(cur||{})[f]:f==='birth'?birthIso(e.value):e.value]}));
// Fehler ans Feld schreiben; ohne Fehler (leeres Objekt) alle löschen. true = Fehler gehört zu einem gezeigten Feld
function fieldError(pre,fs,b,texts,t=T0){fs.forEach(f=>{const x=el(pre+f+'Err');if(x)x.hidden=true});
  const x=b.field&&el(pre+b.field)&&el(pre+b.field+'Err');if(!x)return false;
  x.textContent=b.error==='tooLong'&&b.max?t('Zu lang, höchstens {0} Zeichen',b.max):t(texts[b.error]||b.error);x.hidden=false;return true}

window.hpContacts={list,fields,values,fieldError,shown,name,initials,mail,doubles,birth,birthIso,LABEL,OPTIONAL};
})();
