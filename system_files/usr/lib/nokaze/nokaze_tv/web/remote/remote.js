'use strict';
const $ = s => document.querySelector(s);
const memory = {get key() { try { return localStorage.getItem('nokaze'); } catch { return this.k; } }, set key(v) { this.k = v; try { v ? localStorage.setItem('nokaze', v) : localStorage.removeItem('nokaze'); } catch {} }};
let ws, noteTimer;

function note(t, keep) { $('#note').textContent = t; clearTimeout(noteTimer); if (!keep) noteTimer = setTimeout(() => $('#note').textContent = '', 5000); }
function show(paired) { $('#pair').hidden = paired; $('#remote').hidden = !paired; }

function connect() {
  show(true); note('Connecting to the TV', true);
  ws = new WebSocket(`ws://${location.host}/ws`);
  ws.onopen = () => ws.send(JSON.stringify({key: memory.key}));
  ws.onmessage = e => {
    const m = JSON.parse(e.data);
    if (m.event === 'unpaired') { memory.key = null; ws.onclose = null; show(false); }
    if (m.event === 'toast') note(m.text);
    if (m.event === 'state') {
      const s = m.state; note('');
      $('#now').textContent = s.running && s.front === 'app' ? s.running : s.profile ? s.profile : s.product.name;
      $('#apps').replaceChildren(...s.apps.map(a => { const b = document.createElement('button'); b.textContent = a.name; b.onclick = () => send({t: 'launch', app: a.id}); return b; }));
    }
  };
  ws.onclose = () => { note('Lost the TV. Trying again.', true); setTimeout(connect, 1500); };
}
const send = m => ws?.readyState === 1 && ws.send(JSON.stringify(m));
const buzz = () => navigator.vibrate?.(8);

$('#code').oninput = e => { const d = e.target.value.replace(/\D/g, '').slice(0, 6); e.target.value = d.length > 3 ? d.slice(0, 3) + ' ' + d.slice(3) : d; };
$('#pair').onsubmit = async e => {
  e.preventDefault(); $('#why').textContent = '';
  try {
    const r = await fetch('/pair', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({code: $('#code').value.replace(/\s/g, ''), name: $('#name').value})});
    const body = await r.json();
    if (!r.ok) throw new Error(body.error);
    memory.key = body.key; connect();
  } catch (err) { $('#why').textContent = err instanceof TypeError ? 'Can’t reach the TV. Check that this phone is on the same Wi-Fi.' : err.message; }
};

/* Holding an arrow repeats it */
for (const b of document.querySelectorAll('[data-a]')) {
  let t;
  const a = b.dataset.a, repeats = /up|down|left|right/.test(a);
  const press = () => { send({t: 'press', a}); };
  const stop = () => { clearTimeout(t); clearInterval(t); b.classList.remove('hit'); };
  b.onpointerdown = e => { e.preventDefault(); b.setPointerCapture(e.pointerId); b.classList.add('hit'); buzz(); press(); if (repeats) t = setTimeout(() => { t = setInterval(press, 120); }, 420); };
  b.onpointerup = b.onpointercancel = stop;
  b.onclick = e => { if (e.detail === 0) press(); };       // keyboard and screen readers
}
for (const b of document.querySelectorAll('[data-tab]')) b.onclick = () => {
  for (const o of document.querySelectorAll('[data-tab]')) { o.classList.toggle('on', o === b); $('#' + o.dataset.tab).hidden = o !== b; }
};

/* Trackpad: movement is gathered up and sent 30 times a second */
const fingers = new Map(); let dx = 0, dy = 0, sc = 0, moved = 0, began = 0, most = 0;
const pad = $('#touch');
pad.onpointerdown = e => { pad.setPointerCapture(e.pointerId); fingers.set(e.pointerId, [e.clientX, e.clientY]); if (fingers.size === 1) { moved = 0; began = Date.now(); most = 1; } most = Math.max(most, fingers.size); };
pad.onpointermove = e => {
  const was = fingers.get(e.pointerId); if (!was) return;
  const x = e.clientX - was[0], y = e.clientY - was[1]; fingers.set(e.pointerId, [e.clientX, e.clientY]);
  moved += Math.abs(x) + Math.abs(y);
  if (fingers.size > 1) sc += y / 2; else if (most === 1) { const speed = 1.4 + Math.min(2.2, Math.hypot(x, y) / 9); dx += x * speed; dy += y * speed; }
};
pad.onpointerup = pad.onpointercancel = e => { fingers.delete(e.pointerId); if (!fingers.size && most === 1 && moved < 8 && Date.now() - began < 300) { buzz(); send({t: 'tap'}); } };
setInterval(() => {
  if (Math.abs(dx) >= 1 || Math.abs(dy) >= 1) { send({t: 'move', x: Math.round(dx), y: Math.round(dy)}); dx = dy = 0; }
  if (Math.abs(sc) >= 24) { send({t: 'scroll', n: Math.trunc(sc / 24)}); sc %= 24; }
}, 33);

$('#typing').onsubmit = e => { e.preventDefault(); const v = $('#text').value; if (v) { send({t: 'text', s: v}); $('#text').value = ''; } else send({t: 'enter'}); };
$('#erase').onclick = () => send({t: 'erase'});

$('#name').value = /iPhone/.test(navigator.userAgent) ? 'iPhone' : /iPad/.test(navigator.userAgent) ? 'iPad' : /Android/.test(navigator.userAgent) ? 'Android phone' : 'Phone';
const scanned = location.hash.slice(1);
if (/^\d{6}$/.test(scanned)) { history.replaceState(null, '', '/'); $('#code').value = scanned; $('#code').oninput({target: $('#code')}); show(false); $('#pair').requestSubmit(); }
else if (memory.key) connect(); else show(false);
