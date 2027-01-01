'use strict';
/* Nokaze TV home screen. Every screen is a "view" with draw() and key(name).
   The view on top of the stack gets the button presses. */

const $ = s => document.querySelector(s);
let st = null;                    // latest state from the system
const stack = [];                 // open views, last one on top
const waiting = new Map();
let ws, nextId = 1;

/* The system's name lives in product.json; every sentence picks it up from there. */
const brand = s => st?.product && typeof s === 'string' ? s.replaceAll('Nokaze TV', st.product.name) : s;

function el(tag, props = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === 'style') for (const [p, x] of Object.entries(v)) n.style.setProperty(p, x);
    else if (k.startsWith('on')) n[k] = v;
    else if (k === 'class') n.className = v;
    else n.setAttribute(k, v === true ? '' : v);
  }
  n.append(...kids.flat().filter(k => k !== null && k !== undefined && k !== false).map(brand));
  return n;
}

/* Talking to the system */
function connect() {
  ws = new WebSocket(`ws://${location.host}/ws${location.search}`);
  ws.onmessage = e => {
    const m = JSON.parse(e.data);
    if (m.id) { const w = waiting.get(m.id); waiting.delete(m.id); m.error ? w?.no(new Error(m.error)) : w?.yes(m.result); }
    else if (m.event === 'state') onState(m.state);
    else if (m.event === 'key') key(m.key);
    else if (m.event === 'toast') toast(m.text);
    else if (m.event === 'text') current()?.text?.(m.text);
    else if (m.event === 'erase') current()?.erase?.();
    else if (m.event === 'menu') { closeAll(); appMenu(m.app); }
    else if (m.event === 'paired') { if (current() instanceof PhoneCode) pop(); toast('Phone connected.'); }
  };
  ws.onclose = () => { for (const w of waiting.values()) w.no(new Error('Reconnecting. Try again.')); waiting.clear(); setTimeout(connect, 800); };
}
const ask = (op, a = {}) => new Promise((yes, no) => {
  if (ws.readyState !== 1) return no(new Error('Reconnecting. Try again.'));
  const id = nextId++; waiting.set(id, {yes, no}); ws.send(JSON.stringify({id, op, a}));
});
/* Send a request and show the reason if it is refused. */
const go = (op, a) => ask(op, a).catch(e => { toast(e.message); throw e; });
const quiet = p => p.catch(() => {});

let toastTimer;
function toast(text) {
  const t = $('#toast'); t.textContent = brand(text); t.classList.add('on');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove('on'), 5200);
}

/* Views */
const current = () => stack[stack.length - 1];
function push(view) { stack.push(view); draw(); return view; }
function pop() { const v = stack.pop(); v?.gone?.(); draw(); }
function closeAll() { while (stack.length) stack.pop().gone?.(); draw(); }

let shown = null;
function draw() {
  if (!st) return;
  const v = current();
  document.body.classList.toggle('panel-open', !!v);
  home.draw();
  const box = $('#layers');
  if (!v) { box.replaceChildren(); shown = null; document.body.classList.remove('first'); return; }
  const node = v.draw();
  if (shown && shown.constructor === v.constructor) node.classList.add('still');
  shown = v;
  document.body.classList.toggle('first', !st.setup_done);
  box.replaceChildren(...(st.setup_done || !(v instanceof List) ? [] : [el('div', {class: 'big-mark'}, el('img', {src: '/brand/nokaze-logo.svg', alt: 'Logo'}))]), node);
  v.drawn?.(node);
}

function key(name) {
  if (!st) return;
  if (st.saver) return quiet(ask('touch'));
  if (name === 'home') { if (st.setup_done && st.profile) closeAll(); home.i = 0; home.row = 1; return draw(); }
  (current() || home).key(name);
}

/* Home */
const home = {
  i: 0, row: 1, topI: 0,
  /* Installed apps, then the store. Kids don't get the store. */
  get tiles() { return st.admin ? [...st.apps, STORE] : st.apps; },
  get tops() {
    const t = [{t: st.profile?.name || 'Choose profile', go: () => push(new Profiles())}];
    if (st.assistant?.here) t.push({t: 'Yuki', go: () => quiet(go('launch', {app: 'yuki'}))});
    t.push({t: 'Settings', go: () => push(settings())});
    return t;
  },
  draw() {
    const apps = this.tiles, box = $('#home');
    this.i = Math.min(this.i, Math.max(0, apps.length - 1));
    const a = apps[this.i], art = shownArt;
    const nodes = [el('div', {class: 'top'}, el('img', {class: 'mark', src: '/brand/nokaze-logo.svg', alt: 'Logo'}),
      this.tops.map((t, n) => el('button', {class: this.row === 0 && n === this.topI ? 'on' : '', onclick: t.go}, t.t)),
      el('span', {class: 'clock'}, st.clock))];
    if (st.blocked) {
      this.row = this.row === 0 ? 0 : 1;
      nodes.push(el('div', {class: 'stop'}, st.blocked));
      nodes.push(el('div', {class: 'rail'}, el('button', {class: 'name' + (this.row ? ' on' : ''), 'data-t': 'Ask for more time', onclick: moreTime}, 'Ask for more time')));
      box.replaceChildren(...nodes);
      return;
    }
    if (art) nodes.push(el('div', {class: 'label'}, el('i', {}, art.title), byline(art) && el('br'), byline(art)));
    const rail = el('div', {class: 'rail'}, apps.map((x, n) => el('button', {
      class: 'app' + (this.row && n === this.i ? ' on' : '') + (x.id === st.running ? ' open' : '') + (x.icon?.fills ? ' fills' : '') + (x.progress !== null ? ' away' : '') + (x === STORE ? ' store' : ''), 'aria-label': x.name,
      onclick: () => { this.i = n; this.row = 1; openApp(x); }}, logo(x))));
    nodes.push(rail);
    if (a && this.row) nodes.push(el('div', {class: 'chosen'}, a.name), el('div', {class: 'hint'}, this.hint(a)));
    if (!apps.length) nodes.push(el('div', {class: 'hint'}, 'No apps here yet. A parent can choose some in Settings, under Profiles.'));
    const old = box.querySelector('.rail')?.style.transform || '';
    box.replaceChildren(...nodes);
    rail.style.transform = old;
    this.scroll(rail);
  },
  hint(a) {
    if (a === STORE) return [el('span', {}, st.apps.length ? 'Streaming, games, music and more' : 'Start here. Pick the apps you want on this screen.')];
    const kids = [];
    if (st.opening === a.id) kids.push('Opening');
    else if (a.progress !== null) kids.push(el('span', {class: 'meter'}, el('b', {style: {width: Math.round(a.progress * 100) + '%'}})), a.progress ? `Installing, ${Math.round(a.progress * 100)}%` : 'Starting the install');
    else if (a.id === st.running) kids.push('Still open. Press OK to go back to it.');
    else if (a.kind === 'web' && !a.installed) kids.push('Ready when the web player finishes installing');
    else if (a.about) kids.push(a.about);
    if (st.minutes_left !== null) kids.push(`${st.minutes_left} min of screen time left`);
    if (st.admin) kids.push(el('span', {class: 'keys'}, 'Down for options'));
    return kids.map(k => typeof k === 'string' ? el('span', {}, k) : k);
  },
  scroll(rail) {
    const on = rail.querySelector('.on'); if (!on) return;
    const edge = parseFloat(getComputedStyle(rail).paddingLeft), now = -(new DOMMatrix(rail.style.transform || 'none').m41);
    const l = on.offsetLeft - edge, r = on.offsetLeft + on.offsetWidth + edge * 2.2 - innerWidth;
    const x = Math.max(0, Math.min(l, Math.max(now, r)));
    requestAnimationFrame(() => rail.style.transform = `translateX(${-x}px)`);
  },
  key(k) {
    const tiles = this.tiles, n = tiles.length;
    if (k === 'up') this.row = 0;
    else if (k === 'down') { if (this.row === 0) this.row = 1; else if (n && st.admin && !st.blocked && tiles[this.i] !== STORE) return appMenu(tiles[this.i].id); }
    else if (k === 'left') this.row ? this.i = Math.max(0, this.i - 1) : this.topI = Math.max(0, this.topI - 1);
    else if (k === 'right') this.row ? this.i = Math.min(n - 1, this.i + 1) : this.topI = Math.min(1, this.topI + 1);
    else if (k === 'ok') { if (!this.row) return this.tops[this.topI].go(); if (st.blocked) return moreTime(); if (n) return openApp(tiles[this.i]); }
    else if (k === 'menu') { if (n && st.admin && !st.blocked && tiles[this.i] !== STORE) return appMenu(tiles[this.i].id); }
    else if (k === 'back') this.row = 1;
    draw();
  },
};
/* The app's own logo, or its first letter until the logo arrives. */
const STORE = {id: 'store', name: 'App store', progress: null, installed: true};
const BAG = 'data:image/svg+xml;utf8,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48" fill="none" stroke="#fff" stroke-width="3.4" stroke-linejoin="round" stroke-linecap="round"><path d="M9 16h30l-2.4 24H11.4z"/><path d="M17 21v-6a7 7 0 0 1 14 0v6"/></svg>');
const logo = a => a === STORE ? el('img', {src: BAG, alt: ''}) : a.icon ? el('img', {src: a.icon.src, alt: ''}) : el('span', {}, [...a.name][0].toUpperCase());
const openApp = a => a === STORE ? push(new Store()) : quiet(go('launch', {app: a.id}));
function moreTime() {
  push(new List('Ask for more time', () => [15, 30, 60].map(m => ({
    label: m === 60 ? 'One hour' : `${m} minutes`,
    act: () => withPin('Parent PIN', pin => ask('more_time', {minutes: m, pin})).then(closeAll),
  })), 'A parent enters the PIN to add time for today.'));
}

/* A settings list. rows() runs again whenever something changes. */
class List {
  constructor(title, rows, lead) { Object.assign(this, {title, rows, lead, i: 0, y: 0}); }
  draw() {
    this.now = this.rows().filter(Boolean);
    this.i = Math.max(0, Math.min(this.i, this.now.length - 1));
    const lead = typeof this.lead === 'function' ? this.lead() : this.lead;
    return el('section', {class: 'sheet'}, el('h1', {}, typeof this.title === 'function' ? this.title() : this.title), lead && el('p', {class: 'lead'}, lead),
      el('div', {class: 'rows'}, this.now.map((r, n) => el('div', {
        class: 'row' + (n === this.i ? ' on' : '') + (r.gap ? ' gap' : '') + (r.off ? ' off' : ''),
        onclick: () => { this.i = n; this.pick(); }},
        el('span', {}, r.label), r.value !== undefined && el('span', {class: 'v'}, String(r.value)),
        r.note && el('span', {class: 'n' + (r.always ? ' always' : '')}, r.note)))));
  }
  drawn(node) {
    const box = node.querySelector('.rows'), on = box.querySelector('.on');
    box.scrollTop = this.y;
    if (on) {
      const t = on.offsetTop - box.offsetTop, b = t + on.offsetHeight;
      if (t < box.scrollTop + 40) box.scrollTop = t - 40;
      if (b > box.scrollTop + box.clientHeight - 110) box.scrollTop = b - box.clientHeight + 110;
    }
    this.y = box.scrollTop;
  }
  pick() { const r = this.now[this.i]; if (r && !r.off && r.act) quiet(Promise.resolve(r.act())); else draw(); }
  key(k) {
    const n = this.now.length;
    if (k === 'up') this.i = (this.i + n - 1) % n;
    else if (k === 'down') this.i = (this.i + 1) % n;
    else if (k === 'ok') return this.pick();
    else if (k === 'back' || k === 'left') { if (!this.stay) return pop(); return; }
    draw();
  }
}
/* A list of choices with the current one marked. */
const choose = (title, options, current, act, lead) => {
  const v = new List(title, () => options.map(([value, label, note]) => ({label, note, value: value === current ? 'Now' : undefined,
    act: async () => { await act(value); pop(); }})), lead);
  v.i = Math.max(0, options.findIndex(o => o[0] === current));
  return push(v);
};
const confirm = (title, lead, yes, act) => push(new List(title, () => [
  {label: 'Cancel', act: pop}, {label: yes, act: async () => { pop(); await act(); }}], lead));

/* PIN pad */
class Pin {
  constructor(title, done, lead) { Object.assign(this, {title, done, lead, v: '', i: 4, bad: ''}); }
  static keys = ['1', '2', '3', '4', '5', '6', '7', '8', '9', 'Cancel', '0', 'Erase'];
  draw() {
    return el('section', {class: 'center'}, el('h1', {}, this.title),
      el('p', {class: 'lead' + (this.bad ? ' bad' : '')}, this.bad || this.lead || 'Enter four digits.'),
      el('div', {class: 'dots'}, [0, 1, 2, 3].map(n => el('b', {class: n < this.v.length ? 'f' : ''}))),
      el('div', {class: 'keys-grid', style: {'grid-template-columns': 'repeat(3,8rem)'}},
        Pin.keys.map((k, n) => el('button', {class: 'k' + (n === this.i ? ' on' : ''), onclick: () => { this.i = n; this.press(k); }}, k))));
  }
  async press(k) {
    if (this.busy) return;
    if (k === 'Cancel') return this.cancel();
    if (k === 'Erase') this.v = this.v.slice(0, -1);
    else if (this.v.length < 4) this.v += k;
    this.bad = '';
    draw();
    if (this.v.length === 4) {
      this.busy = true;
      try { await this.done(this.v); } catch (e) { this.bad = e.message; this.v = ''; draw(); }
      this.busy = false;
    }
  }
  cancel() { pop(); this.stopped?.(); }
  text(t) { for (const c of t) if (/\d/.test(c)) this.press(c); }
  erase() { this.press('Erase'); }
  key(k) {
    if (k === 'back') return this.cancel();
    if (k === 'ok') return this.press(Pin.keys[this.i]);
    const d = {left: -1, right: 1, up: -3, down: 3}[k];
    if (d && this.i + d >= 0 && this.i + d < 12 && !(Math.abs(d) === 1 && Math.floor(this.i / 3) !== Math.floor((this.i + d) / 3))) this.i += d;
    draw();
  }
}
/* Ask for the PIN if there is one, then run the request with it. */
const withPin = (title, act, lead) => new Promise((yes, no) => {
  if (!st.has_pin) return act().then(yes, e => { toast(e.message); no(e); });
  const v = push(new Pin(title, async pin => { const r = await act(pin); stack.splice(stack.indexOf(v), 1); draw(); yes(r); }, lead));
  v.stopped = () => no(new Error('stopped'));
});

/* On-screen keyboard. A real keyboard or a paired phone can type here too. */
class Keyboard {
  constructor(title, done, {value = '', lead = '', secret = false} = {}) { Object.assign(this, {title, done, v: value, lead, secret, r: 1, c: 0, shift: !value && !secret, sym: false, bad: ''}); }
  get grid() {
    const rows = this.sym ? ['1234567890', '!@#$%^&*()', '-_=+[]{};:', '\'",.<>/?\\|~`'] : ['1234567890', 'qwertyuiop', 'asdfghjkl-', 'zxcvbnm.@_'];
    return [...rows.map(r => [...r].map(c => this.shift && !this.sym ? c.toUpperCase() : c)), ['Shift', this.sym ? 'Letters' : 'Symbols', 'Space', 'Erase', 'Done']];
  }
  draw() {
    return el('section', {class: 'center'}, el('h1', {}, this.title),
      el('p', {class: 'lead' + (this.bad ? ' bad' : '')}, this.bad || this.lead || 'You can also type on a paired phone.'),
      el('div', {class: 'field'}, el('span', {}, this.v)),
      el('div', {class: 'keys-grid'}, this.grid.map((row, r) => el('div', {style: {display: 'flex', gap: '.7rem'}}, row.map((k, c) =>
        el('button', {class: 'k' + (r === this.r && c === this.c ? ' on' : ''), onclick: () => { this.r = r; this.c = c; this.press(k); }}, k))))));
  }
  async press(k) {
    if (this.busy) return;
    this.bad = '';
    if (k === 'Shift') this.shift = !this.shift;
    else if (k === 'Symbols' || k === 'Letters') this.sym = !this.sym;
    else if (k === 'Erase') this.v = this.v.slice(0, -1);
    else if (k === 'Done') {
      this.busy = true; this.lead = this.wait || this.lead; draw();
      try { await this.done(this.v); } catch (e) { this.bad = e.message; draw(); }
      this.busy = false; return;
    } else { this.v = (this.v + (k === 'Space' ? ' ' : k)).slice(0, 120); if (!this.sym && k.length === 1) this.shift = false; }
    draw();
  }
  text(t) { this.v = (this.v + t).slice(0, 120); this.shift = false; this.bad = ''; draw(); }
  erase() { this.press('Erase'); }
  key(k) {
    const g = this.grid, last = g.length - 1;
    if (k === 'back') return pop();
    if (k === 'ok') return this.press(g[this.r][this.c]);
    if (k === 'menu') return this.press('Shift');
    if (k === 'left') this.c = (this.c + g[this.r].length - 1) % g[this.r].length;
    if (k === 'right') this.c = (this.c + 1) % g[this.r].length;
    if (k === 'up' || k === 'down') {
      const r = Math.max(0, Math.min(last, this.r + (k === 'up' ? -1 : 1)));
      if (r !== this.r) this.c = r === last ? Math.floor(this.c / 2) : this.r === last ? this.c * 2 : this.c;
      this.r = r; this.c = Math.min(this.c, g[r].length - 1);
    }
    draw();
  }
}

/* Who's watching */
class People {
  constructor() { this.i = 0; }
  draw() {
    const people = st.profiles;
    this.i = Math.min(this.i, people.length - 1);
    return el('section', {class: 'center'}, el('h1', {}, 'Who’s watching?'),
      el('div', {class: 'people'}, people.map((p, n) => el('button', {class: 'person' + (n === this.i ? ' on' : ''), style: {'--c': p.color},
        onclick: () => { this.i = n; this.key('ok'); }}, p.name, el('small', {}, p.kid ? 'Kids' : '\u00a0')))));
  }
  key(k) {
    const n = st.profiles.length;
    if (k === 'left') this.i = Math.max(0, this.i - 1);
    if (k === 'right') this.i = Math.min(n - 1, this.i + 1);
    if (k === 'ok') {
      const p = st.profiles[this.i], locked = !p.kid && st.has_pin && st.profiles.some(x => x.kid);
      home.i = 0; home.row = 1;
      quiet(locked ? withPin(`PIN for ${p.name}`, pin => ask('choose_profile', {id: p.id, pin})) : go('choose_profile', {id: p.id}));
      return;
    }
    draw();
  }
}

/* Profiles: opened by the name at the top of the home screen. Switch here; a parent can also add one. */
class Profiles {
  constructor() { this.i = Math.max(0, st.profiles.findIndex(p => p.id === st.profile?.id)); this.row = 0; }
  get items() { return [...st.profiles, ...(st.admin && st.profiles.length < 6 ? [{add: true}] : [])]; }
  draw() {
    const items = this.items;
    this.i = Math.min(this.i, items.length - 1);
    return el('section', {class: 'center'}, el('h1', {}, 'Profiles'),
      el('div', {class: 'people'}, items.map((p, n) => el('button', {class: 'person' + (p.add ? ' add' : '') + (this.row === 0 && n === this.i ? ' on' : ''), style: {'--c': p.color || '#fff'},
        onclick: () => { this.row = 0; this.i = n; this.key('ok'); }}, p.add ? 'New' : p.name, el('small', {}, p.add ? 'Add a profile' : p.id === st.profile?.id ? 'Watching now' : p.kid ? 'Kids' : '\u00a0')))),
      st.admin && el('button', {class: 'more' + (this.row === 1 ? ' on' : ''), onclick: () => { this.row = 1; this.key('ok'); }}, 'Kids’ profiles, PIN and parental controls'));
  }
  key(k) {
    if (k === 'back') return pop();
    if (k === 'down' && st.admin) this.row = 1;
    if (k === 'up') this.row = 0;
    if (k === 'left' && this.row === 0) this.i = Math.max(0, this.i - 1);
    if (k === 'right' && this.row === 0) this.i = Math.min(this.items.length - 1, this.i + 1);
    if (k === 'ok') {
      if (this.row === 1) return push(profilesPage());
      const p = this.items[this.i];
      if (p.add) return askName('Name', '', name => ask('save_profile', {name}));
      if (p.id === st.profile?.id) return pop();
      // Leaving a kids' profile for a grown-up's needs the parent PIN.
      const locked = !p.kid && st.has_pin && st.profile?.kid;
      const done = () => { home.i = 0; home.row = 1; closeAll(); };
      return quiet((locked ? withPin(`PIN for ${p.name}`, pin => ask('choose_profile', {id: p.id, pin})) : go('choose_profile', {id: p.id})).then(done));
    }
    draw();
  }
}

/* Phone pairing */
class PhoneCode {
  constructor() {
    this.load();
    this.timer = setInterval(() => { if (this.d && --this.d.seconds <= 0) this.load(); }, 1000);
  }
  async load() { try { this.d = await ask('phone_code'); } catch (e) { this.bad = e.message; } draw(); }
  gone() { clearInterval(this.timer); quiet(ask('phone_close')); }
  draw() {
    return el('section', {class: 'center'}, el('h1', {}, 'Use your phone as the remote'),
      el('p', {class: 'lead' + (this.bad ? ' bad' : '')}, this.bad || 'Join the same Wi-Fi as Nokaze TV, then scan this with your phone’s camera. It works as a remote, a trackpad and a keyboard.'),
      this.d && el('div', {class: 'phone'}, el('img', {alt: 'Pairing code', src: 'data:image/svg+xml;utf8,' + encodeURIComponent(this.d.qr)}),
        el('div', {}, el('p', {class: 'lead'}, 'Or open this address'), el('p', {style: {'font-size': '2.2rem', 'font-weight': '600'}}, this.d.url.replace('http://', '').replace(/\/$/, '')),
          el('p', {class: 'lead', style: {'margin-top': '2rem'}}, 'and enter this code'), el('p', {class: 'code'}, this.d.code.replace(/(...)/, '$1 ')))));
  }
  key(k) { if (k === 'back' || k === 'ok') pop(); }
}

/* Settings pages */
const mins = m => m === 0 ? 'Never' : m === 60 ? '1 hour' : m === 120 ? '2 hours' : `${m} min`;
const set = (k, value) => go('setting', {key: k, value});
const netName = () => !st.net.online ? 'Not connected' : st.net.kind === 'ethernet' ? 'Wired' : st.net.name;
const shapeOf = m => st.screen?.shape_of?.[`${m.width}x${m.height}`] || '16:9';
/* "4K, 120 Hz" for a TV-shaped picture; the size and its shape for any other, such as "1920 × 1200 (16:10), 60 Hz". */
const hz = m => `${['16:9', '17:9'].includes(shapeOf(m)) ? (m.height >= 2160 ? '4K' : m.height + 'p') + (m.width > 3840 ? ' wide' : '') : `${m.width} × ${m.height} (${shapeOf(m)})`}, ${(m.refresh / 1000).toFixed(2).replace(/\.?0+$/, '')} Hz`;

function settings() {
  return new List('Settings', () => {
    const a = st.admin;
    return [
      a && {label: 'Profiles and parental controls', value: st.profiles.length, act: () => push(profilesPage())},
      !a && {label: 'Switch profile', note: 'Most settings are for parents.', always: true, act: () => { closeAll(); return go('leave_profile'); }},
      {label: 'Phone remote', value: st.remotes.length ? `${st.remotes.length} paired` : 'Set up', act: () => push(phonesPage())},
      {label: 'Controllers and TV remote', value: st.controllers.length || 'None', act: () => push(controllersPage())},
      {label: 'Internet', value: netName(), act: () => push(wifiPage())},
      a && {label: 'Picture', value: st.screen ? hz(st.screen.mode) : 'No TV found', act: () => push(picturePage())},
      a && st.surround && {label: 'Surround sound', value: !st.surround.speakers.length ? 'Set up' : !st.surround.on ? 'Off' : st.surround.playing ? st.surround.shape : 'Waiting for a speaker', act: () => push(new Setup())},
      a && {label: 'Artwork and screensaver', value: st.collections[st.settings.art_collection], act: () => push(artPage())},
      a && {label: 'App store', value: st.apps.length ? `${st.apps.length} installed` : '', act: () => push(new Store())},
      a && {label: 'Yuki', value: !st.assistant ? 'Not set up' : st.assistant.on ? 'On' : 'Off', act: () => push(yukiPage())},
      a && {label: 'Updates and time zone', act: () => push(systemPage())},
      a && {label: 'Developer mode', value: st.settings.developer ? 'On' : 'Off', note: 'Adds a page with every detail about this PC and TV.', act: () => set('developer', !st.settings.developer)},
      a && st.settings.developer && {label: 'System details', act: () => push(new Specs())},
      {label: 'Sleep', gap: true, act: () => { closeAll(); return go('power', {how: 'sleep'}); }},
      {label: 'Restart', act: () => confirm('Restart Nokaze TV?', 'It takes about a minute.', 'Restart', () => go('power', {how: 'restart'}))},
      {label: 'Turn off', act: () => confirm('Turn off Nokaze TV?', 'Use the PC’s power button to turn it back on.', 'Turn off', () => go('power', {how: 'off'}))},
    ];
  });
}

/* Yuki: your own assistant on your server at home. Optional, and off until a parent sets her up. */
function yukiPage() {
  const setUp = () => {
    const k = new Keyboard('Yuki’s address', async v => {
      const found = await ask('yuki_look', {address: v});
      pop();
      confirm(`Safety code: ${found.code}`, 'Her installer printed a safety code. Go on only if it is the same as this one.' + (found.at_home ? '' : ' This address is not on your home network.'),
        'It’s the same', async () => { await go('yuki_save', {address: found.url, code: found.code}); toast('Yuki is on. Her button is at the top of the home screen.'); });
    }, {lead: 'What her installer printed, such as 192.168.1.20. You can also type on a paired phone.'});
    k.wait = 'Looking for her.'; k.shift = false; push(k);
  };
  return new List('Yuki', () => {
    const y = st.assistant;
    if (!y) return [{label: 'Set up Yuki', note: 'You need her address and the safety code from her installer.', always: true, act: setUp}];
    return [
      {label: 'Yuki', value: y.on ? 'On' : 'Off', note: 'On puts a Yuki button at the top of the home screen. Kids’ profiles never get it.', always: true, act: () => go('yuki_switch', {on: !y.on})},
      {label: 'Her address', value: y.url.replace('https://', '').replace(/\/$/, ''), act: setUp},
      {label: 'Safety code', value: y.code, off: true},
      {label: 'Forget Yuki', gap: true, act: () => confirm('Forget Yuki?', 'Her button and address leave Nokaze TV. Nothing changes on her server.', 'Forget', () => go('yuki_forget'))},
    ];
  }, 'Your own assistant, running on your server at home. Nokaze TV opens her page. To talk to her, this box needs a microphone.');
}

/* Surround sound: separate speakers, such as Bluetooth ones, each with a place in the room. Off until a parent sets it up. */
const PLACES = [      // where each place sits in the picture of the room, in percent from the left and the top
  ['front_left', 'Front left', 13, 15], ['front', 'TV or soundbar', 50, 15], ['front_right', 'Front right', 87, 15],
  ['sub', 'Subwoofer', 13, 42], ['center', 'Centre', 50, 35],
  ['rear_left', 'Rear left', 13, 79], ['rear', 'Behind you', 50, 82], ['rear_right', 'Rear right', 87, 79],
];
const ms = n => `${n} ms`;
/* How many speakers stand in the room: a stereo pair is two, and a subwoofer plugged into another speaker is one more. */
const boxes = u => { const n = u.speakers.reduce((sum, s) => sum + (s.pair ? 2 : 1) + (s.sub && s.role !== 'sub' ? 1 : 0), 0); return `${n} ${n === 1 ? 'speaker' : 'speakers'}`; };
const stopSound = () => quiet(ask('surround_sound', {what: 'stop'}));

/* What the last look at the room found, in words. */
const watched = l => ({
  in_time: `At ${l.at} every speaker it could hear was in time.`,
  moved: `At ${l.at} ${l.label} had drifted by ${ms(l.ms || 0)} and was set right.`,
  trying: `At ${l.at} ${l.label} seemed ${ms(l.ms || 0)} out of time. It was moved, and the next look checks that.`,
  undone: `At ${l.at} a change to ${l.label} did not help and was taken back.`,
  listening: 'It is listening. It acts once two looks in a row agree.',
  unclear: 'It could not make out the front speaker in the room. A quieter room or more volume helps.',
  needs_effect: 'This works with "Surround effect" under Shows and music in stereo.',
  needs_shape: 'This needs one front speaker or stereo pair, and a rear left or rear right speaker.',
  no_mic: 'The microphone is not plugged in.',
  cant: 'This build can not listen to the room.',
}[l.found] || '');
const feet = m => `${Math.round(m * 3.28)} ft (${m.toFixed(1)} m)`;

/* Surround sound, as one screen that leads through it: the speakers, the microphone, and one measurement that sets
   the timing, the loudness and the room correction. The room is shown beside it. Everything else is under Fine-tune. */
class Setup {
  constructor() { this.i = 0; this.mics = null; this.load(); }
  async load() { try { this.mics = await ask('surround_mics'); } catch (e) { this.mics = []; } draw(); }
  rows() {
    const u = st.surround, n = u.speakers.length, mic = this.mics?.[0];
    return [
      {step: 1, label: 'Speakers', done: u.complete, say: !n ? 'Put each speaker in its place in the room.' : u.complete ? `${boxes(u)}, ${u.shape === 'Stereo' ? 'stereo' : u.shape}.` : 'The front still needs both sides.',
        act: () => push(new Room())},
      {step: 2, label: 'Microphone', done: !!mic, say: this.mics === null ? 'Looking for one.' : mic ? `${mic.label}, ${u.mic.where === 'front' ? `by the TV, ${feet(u.mic.distance_m)} from your seat` : 'where you sit'}.` : 'Plug a USB microphone or a webcam into the box. Without one, set the timing by ear under Fine-tune.',
        act: () => { quiet(this.load()); push(new MicPlace()); }},
      {step: 3, label: 'Measure', done: !!u.measured, off: !u.complete || !mic,
        say: u.measured ? `Measured on ${u.measured.at}: ${u.measured.heard} of ${u.measured.of} speakers heard.` : 'Each speaker plays a few soft notes and one gliding tone. That sets the timing, the loudness and the room correction.',
        act: () => push(measurePage())},
      {label: 'Surround sound', gap: true, value: u.on ? (u.playing ? 'On' : 'Waiting for a speaker') : 'Off', off: !u.complete,
        say: u.on && !u.playing ? 'A front speaker is switched off or out of reach. Sound stays on the TV until it is back.' : '',
        act: () => go('surround_switch', {on: !u.on})},
      {label: 'Sound character', value: st.sound.name, off: !st.profile,
        say: st.profile ? `How it sounds, to taste. This one is for ${st.profile.name}: every profile keeps its own.` : 'Choose a profile first: every profile keeps its own.',
        act: () => push(characterPage())},
      {label: 'Fine-tune', off: !n, say: '', act: () => push(surroundPage())},
    ];
  }
  draw() {
    const rows = this.rows();
    if (this.came !== undefined && this.came === this.i && rows[this.i].done && rows[this.i + 1] && !rows[this.i + 1].off) this.i++;      // that step is done: on to the next
    this.came = undefined;
    return el('section', {class: 'center room setup'},
      el('div', {class: 'say'}, el('h1', {}, 'Surround sound'),
        el('p', {class: 'lead'}, 'Several speakers as one set around you. Three steps, then it looks after itself.'),
        el('div', {class: 'steps'}, rows.map((r, n) => el('div', {class: 'step' + (n === this.i ? ' on' : '') + (r.off ? ' off' : '') + (r.gap ? ' gap' : '') + (r.done ? ' done' : ''),
          onclick: () => { this.i = n; this.pick(); }},
          r.step ? el('i', {}, r.done ? '✓' : String(r.step)) : el('i', {class: 'none'}),
          el('b', {}, r.label), r.value && el('span', {class: 'v'}, r.value), r.say && el('span', {class: 'n'}, r.say))))),
      roomPicture());
  }
  pick() {
    const r = this.rows()[this.i];
    if (r.off) return toast(this.i === 2 ? 'First the speakers and a microphone.' : r.label === 'Sound character' ? 'Choose a profile first.' : 'First put the speakers in their places.');
    this.came = this.i;
    quiet(Promise.resolve(r.act()));
  }
  key(k) {
    const n = this.rows().length;
    if (k === 'back') return pop();
    if (k === 'ok') return this.pick();
    if (k === 'up') this.i = (this.i + n - 1) % n;
    if (k === 'down') this.i = (this.i + 1) % n;
    draw();
  }
}

/* The room from above, as a picture. `on` is the place that is marked, `tap` what a touch on a place does. */
function roomPicture(on = -1, tap = null) {
  const all = st.surround.speakers;
  const at = id => all.find(s => s.role === id && !s.pair) || (SIDES[id] && all.find(s => s.pair && s.role === SIDES[id][0]));
  return el('div', {class: 'plan'}, el('div', {class: 'tv'}, 'TV'), el('div', {class: 'sofa'}, 'You'),
    PLACES.map(([id, name, x, y], n) => {
      const wired = id === 'sub' && !at(id) && all.find(s => s.sub && s.role !== 'sub'), s = at(id) || wired, side = s?.pair && !wired ? `, ${SIDES[id][1]} one` : '';
      return el('div', {class: 'spot' + (n === on ? ' on' : '') + (s ? ' set' : '') + (s && !s.here ? ' away' : ''), style: {left: x + '%', top: y + '%'},
        onclick: tap && (() => tap(n))}, el('i'), el('b', {}, name),
        el('span', {}, !s ? 'Empty' : (wired ? `Through ${s.label}` : s.label + side) + (s.here ? '' : ' (off)')));
    }));
}

/* Sound character: how the whole set sounds, to the taste of whoever is watching. Every profile keeps its own. */
const signed = v => (v > 0 ? '+' : v < 0 ? '−' : '') + Math.abs(v);
const toneWords = tone => tone.every(v => !v) ? 'Nothing changed' : ['Bass', 'Voices', 'Treble'].map((name, n) => tone[n] ? `${name} ${signed(tone[n])}` : '').filter(Boolean).join(', ');
const sampleRow = () => ({label: st.sound.sample ? 'Stop the music' : 'Play some music', gap: true, off: !(st.surround.on && st.surround.playing),
  note: st.surround.on && st.surround.playing ? 'A short piece that repeats, so you can hear each character.' : 'The sound character is part of surround sound. Turn that on to hear it.',
  act: () => go('sound_sample', {on: !st.sound.sample})});
function characterPage() {
  const page = new List('Sound character', () => {
    const o = st.sound;
    return [...o.characters.map(([id, name, note, tone]) => ({label: name, value: o.character === id ? 'Chosen' : '', note: `${note}${tone.some(Boolean) ? ` ${toneWords(tone)} dB.` : ''}`,
      act: () => go('sound_character', {character: id})})),
      {label: 'Your own', value: o.character === 'custom' ? 'Chosen' : '', note: o.custom ? `${toneWords(o.custom)}${o.custom.some(Boolean) ? ' dB' : ''}. OK to change it.` : 'Set bass, voices and treble yourself. It starts from the one chosen now.',
        act: async () => { await go('sound_character', {character: 'custom'}); push(new Character()); }},
      sampleRow()];
  }, () => `For ${st.profile?.name || 'this profile'}. Everyone else keeps theirs. It changes how the whole set sounds, on top of the room correction, which is the same for everybody.`);
  page.gone = () => quiet(ask('sound_sample', {on: false}));
  return page;
}

class Character {
  constructor() { this.i = 0; }
  draw() {
    const o = st.sound, tone = o.custom || [0, 0, 0], most = o.most;
    const lines = [['Bass', 'The low notes: drums, rumble, weight.'], ['Voices', 'Where speech is understood.'], ['Treble', 'The highs: sparkle, air, detail.']];
    return el('section', {class: 'center tune'}, el('h1', {}, 'Your own sound'),
      el('p', {class: 'lead'}, `For ${st.profile?.name || 'this profile'}. ${lines[this.i][1]}`),
      el('div', {class: 'tones'}, lines.map(([name], n) => el('div', {class: 'tone' + (n === this.i ? ' on' : ''), onclick: () => { this.i = n; draw(); }},
        el('b', {}, name),
        el('div', {class: 'track'}, el('i', {class: 'ref'}), el('i', {class: 'fill', style: {left: `${50 + Math.min(0, tone[n]) / most * 50}%`, width: `${Math.abs(tone[n]) / most * 50}%`}}),
          el('i', {class: 'me', style: {left: `${50 + tone[n] / most * 50}%`}})),
        el('span', {}, tone[n] ? `${signed(tone[n])} dB` : '0')))),
      el('p', {class: 'lead small'}, st.surround.on && st.surround.playing ? (o.sample ? 'Music is playing. OK stops it.' : 'OK plays some music to hear it with.') : 'Surround sound is off, so this can\'t be heard now. It is kept for when it is on.'),
      el('p', {class: 'lead keys'}, 'Up and down choose. Left is less, right is more. Back when it sounds right.'));
  }
  async change(by) {
    if (this.busy) return;
    const tone = [...(st.sound.custom || [0, 0, 0])], to = Math.max(-st.sound.most, Math.min(st.sound.most, tone[this.i] + by));
    if (to === tone[this.i]) return;
    tone[this.i] = to;
    this.busy = true;
    try { await go('sound_character', {custom: tone}); } catch (e) { /* the reason is on screen */ } finally { this.busy = false; draw(); }
  }
  key(k) {
    if (k === 'back') return pop();
    if (k === 'up') this.i = (this.i + 2) % 3;
    if (k === 'down') this.i = (this.i + 1) % 3;
    if (k === 'left') return this.change(-1);
    if (k === 'right') return this.change(1);
    if (k === 'ok' && st.surround.on && st.surround.playing) return quiet(go('sound_sample', {on: !st.sound.sample}));
    draw();
  }
}

/* Everything that can be set by hand, once the speakers have their places. */
function surroundPage() {
  return new List('Fine-tune', () => {
    const u = st.surround, ready = u.on && u.playing;
    return [
      {label: 'Timing by ear', off: !ready, note: 'You hear a click from two speakers and move one until it sounds like a single click.', act: () => push(new Tune('timing'))},
      {label: 'Loudness of each speaker', off: !ready, act: () => push(new Tune('level'))},
      {label: 'Room correction', value: !u.corrected ? 'Not measured' : u.correct ? `On, ${u.corrected} ${u.corrected === 1 ? 'speaker' : 'speakers'}` : 'Off', off: !u.corrected,
        note: 'Turns down low notes that boom in this room, and brings the other speakers towards the sound of the front one. Measured in step 3. Off plays every speaker as it is.',
        act: () => go('surround_correct', {on: !u.correct})},
      {label: 'Shows and music in stereo', gap: true, value: u.fills.find(f => f[0] === u.fill)[1], note: 'Most streaming is stereo. This decides what the other speakers play then.',
        act: () => choose('Shows and music in stereo', [
          ['effect', 'Surround effect', 'The rear speakers play the sound that differs between left and right, so voices stay in front.'],
          ['same', 'Same on every speaker', 'Every speaker plays the whole sound, like one big speaker around you.'],
          ['off', 'Front only', 'The other speakers only play when a show or game has real surround sound.']], u.fill, mode => go('surround_fill', {mode}))},
      {label: 'Sound behind the picture', value: ms(u.late), note: 'Waiting for the slowest speaker makes all sound late. Players that ask are told by how much, so they can hold the picture back.', act: () => push(new Tune('late'))},
      {label: 'Chime when a speaker comes back', gap: true, value: !u.chime.ready ? 'After measuring' : u.chime.on ? 'On' : 'Off', off: !u.chime.ready, always: !!u.chime.last,
        note: u.chime.last ? `At ${u.chime.last.at}: ` + u.chime.last.speakers.map(s => s.by_ms === null ? `${s.label} came back but was not heard clearly, so it was left as it was` : s.by_ms ? `${s.label} came back and now plays ${ms(Math.abs(s.by_ms))} ${s.by_ms > 0 ? 'later' : 'earlier'}` : `${s.label} came back still in time`).join('. ') + '.'
          : 'A Bluetooth speaker plays late by a new amount every time it reconnects. When one comes back, it and one other speaker play a short chime, and the microphone you measured with sets it right. Leave that microphone plugged in.',
        act: () => go('surround_chime', {on: !u.chime.on})},
      {label: 'Keep in time while playing', value: u.watch.on ? 'On' : 'Off', off: !ready && !u.watch.on, always: u.watch.on && !!u.watch.last,
        note: u.watch.on && u.watch.last ? watched(u.watch.last) : 'A trial that is not dependable yet: real wireless speakers wobble in time more than it can follow, so it often finds nothing. Leave the microphone plugged in: while a show or music plays with Surround effect, Soirée listens to the room and sets a rear speaker right when it drifts. It plays no test sound. What it hears stays on this box and is not kept.',
        act: async () => {
          if (u.watch.on) return go('surround_watch', {on: false});
          const mics = await go('surround_mics');
          if (mics.length < 2) return go('surround_watch', {on: true, source: mics[0]?.source});
          choose('Microphone', mics.map(m => [m.source, m.label]), null, source => go('surround_watch', {on: true, source}));
        }},
      u.watch.on && {label: 'What it heard', note: 'The last looks at the room, one line each.', act: () => push(heardPage())},
      {label: 'Pair a Bluetooth speaker', gap: true, note: 'Speakers with a place are called again by themselves whenever they are switched off and on.', act: () => push(pairSpeakerPage())},
    ];
  }, 'Each of these is set by the measurement in step 3, or has a sensible start. Change them here by hand.');
}

/* "Keep in time while playing": what each look at the room made out, newest first. For finding out why it does or doesn't act. */
function heardPage() {
  let got = null;
  const load = async () => { try { got = await ask('surround_watch_log'); } catch (e) { got = {looks: [], names: {}, target: 0}; } draw(); };
  load();
  const rear = (l, role, names) => l[role] === undefined ? '' : l[role] === null ? `${names[role] || role}: not made out. `
    : `${names[role] || role}: ${Math.abs(l[role][0] - got.target) < 0.05 ? 'in time' : `${ms(Math.abs(Math.round((l[role][0] - got.target) * 10) / 10))} ${l[role][0] > got.target ? 'late' : 'early'}`} (clear ${l[role][1]}). `;
  return new List('What it heard', () => !got ? [{label: 'Reading', off: true}] : [
    {label: 'Read again', act: load},
    ...got.looks.map((l, n) => ({label: l.at, gap: n === 0, value: l.front ? `Front clear ${l.front}` : 'Front not made out', always: true,
      note: rear(l, 'rear_left', got.names) + rear(l, 'rear_right', got.names) + (l.moves.length ? l.moves.map(([name, by]) => `Moved ${name} ${ms(Math.abs(by))} ${by > 0 ? 'later' : 'earlier'}.`).join(' ') : '')})),
    !got.looks.length && {label: 'Nothing yet', off: true, note: 'It looks every half minute while something plays.', always: true},
  ], 'One line for each look. "Clear" says how far a speaker stood out from the room: under 9 it is not trusted.');
}

function pairSpeakerPage() {
  let found = null, busy = false;
  return new List('Pair a Bluetooth speaker', () => [
    {label: busy ? 'Searching, about 15 seconds' : 'Search', off: busy, note: 'Put the speaker in pairing mode first. On most, hold the Bluetooth button until its light blinks.', always: true,
      act: async () => { busy = true; draw(); try { found = await go('find_speakers'); } finally { busy = false; draw(); } }},
    ...(found || []).map(f => ({label: f.name, value: f.connected ? 'Connected' : f.paired ? 'Pair again' : 'Connect', off: f.connected,
      act: async () => { toast(`Connecting to ${f.name}.`); await go('pair_speaker', {mac: f.mac}); toast(`${f.name} is paired. Give it a place under Speakers.`); found = null; draw(); }})),
    found && !found.length && {label: 'Nothing found', off: true},
  ], 'One Bluetooth radio carries two or three speakers well. For more, use the TV or a cable for the front.');
}

/* The room from above. Each place takes one speaker. */
const SIDES = {front_left: ['front', 'left', 'front_right'], front_right: ['front', 'right', 'front_left'],
  rear_left: ['rear', 'left', 'rear_right'], rear_right: ['rear', 'right', 'rear_left']};    // place: [what a pair there is saved as, its side, the other place]
const placeName = id => PLACES.find(p => p[0] === id)?.[1];

class Room {
  constructor() { this.i = 1; this.outs = []; this.load(); }
  async load() { try { this.outs = await ask('surround_outputs'); } catch (e) { toast(e.message); } draw(); }
  gone() { stopSound(); }
  /* The speaker at a place. A stereo pair is one speaker that stands at two places: the left and the right. */
  at(id) {
    const all = st.surround.speakers;
    return all.find(s => s.role === id && !s.pair) || (SIDES[id] && all.find(s => s.pair && s.role === SIDES[id][0]));
  }
  through() { return st.surround.speakers.find(s => s.sub && s.role !== 'sub'); }     // the speaker a subwoofer is plugged into
  where(sink) {
    const s = st.surround.speakers.find(x => x.sink === sink);
    return !s ? '' : s.pair ? `${s.role === 'front' ? 'Front' : 'Rear'}, left and right` : placeName(s.role);
  }
  draw() {
    const u = st.surround, has = r => u.speakers.some(s => s.role === r);
    const need = !u.speakers.length ? 'Start with the front: a TV or soundbar in the middle, or a speaker on each side. A stereo pair counts as one speaker for both sides.'
      : !(has('front') || (has('front_left') && has('front_right'))) ? 'The front needs both sides: a TV or soundbar in the middle, a stereo pair, or one speaker on each side.'
      : `${u.shape === 'Stereo' ? 'Stereo' : u.shape.endsWith('.1') && u.shape[0] === '2' ? 'Stereo and a subwoofer' : u.shape + ' surround'} with ${boxes(u)}.`;
    return el('section', {class: 'center room'},
      el('div', {class: 'say'}, el('h1', {}, 'Where the speakers are'),
        el('p', {class: 'lead'}, 'The room from above, with you on the sofa. Go to a place and press OK to put a speaker there.'),
        el('p', {class: 'lead tell'}, need),
        el('p', {class: 'lead keys'}, 'Back when you are done')),
      roomPicture(this.i, n => { this.i = n; this.pick(); }));
  }
  key(k) {
    if (k === 'back') return pop();
    if (k === 'ok') return this.pick();
    const [, , x, y] = PLACES[this.i];
    let best = -1, least = Infinity;
    PLACES.forEach(([, , px, py], n) => {      // the nearest place in that direction
      const dx = px - x, dy = py - y, along = {left: -dx, right: dx, up: -dy, down: dy}[k], across = Math.abs(k === 'left' || k === 'right' ? dy : dx);
      if (n !== this.i && along > 4 && along + across * 2.5 < least) { least = along + across * 2.5; best = n; }
    });
    if (best >= 0) this.i = best;
    draw();
  }
  /* The sound test of one speaker: it plays, and its own loudness can be set. */
  hear(sink, label, side, low) { setTimeout(() => push(new Tune('one', {sink, label, side, low})), 0); }
  put(o, id) {
    const done = side => { pop(); this.hear(o.sink, o.label, side); };
    if (!SIDES[id]) return quiet(go('surround_place', {sink: o.sink, role: id}).then(() => { pop(); this.hear(o.sink, o.label, undefined, id === 'sub' && 'own'); }));
    const [both, side, other] = SIDES[id];
    choose(o.label, [
      ['one', 'One speaker', 'A single speaker that stands here.'],
      ['pair', 'A stereo pair', `Two speakers that connect as one, like bookshelf speakers. Its ${side} one stands here, the other at ${placeName(other)}.`],
    ], null, async v => { await go('surround_place', v === 'pair' ? {sink: o.sink, role: both, pair: true} : {sink: o.sink, role: id}); done(v === 'pair' ? side : undefined); },
    'A pair plays left and right by itself, so it takes both places.');
  }
  /* The subwoofer: a speaker of its own, or one that is plugged into another speaker and gets its sound through it. */
  pickSub() {
    push(new List('Subwoofer', () => {
      const s = this.at('sub'), w = !s && this.through(), placed = st.surround.speakers.filter(x => x.role !== 'sub');
      return [
        s && {label: 'Sound test and loudness', value: `${s.label}, ${Math.round(s.volume * 100)}%`, act: () => this.hear(s.sink, s.label, undefined, 'own')},
        w && {label: 'Sound test', value: `Through ${w.label}`, act: () => this.hear(w.sink, w.label, undefined, 'wired')},
        (s || w) && {label: 'Take the subwoofer out', act: async () => { await go(s ? 'surround_place' : 'surround_sub_through', s ? {sink: s.sink, role: null} : {sink: null}); pop(); }},
        ...placed.filter(x => x !== w).map((x, n) => ({label: `Plugged into ${x.label}`, gap: !!(s || w) && n === 0,
          note: 'For a subwoofer wired to that speaker. The bass is sent there, and the speaker passes it on.',
          act: async () => { await go('surround_sub_through', {sink: x.sink}); pop(); this.hear(x.sink, x.label, undefined, 'wired'); }})),
        ...this.outs.filter(o => !placed.some(x => x.sink === o.sink) && o.sink !== s?.sink).map((o, n) => ({label: o.label, gap: n === 0, value: o.bluetooth ? 'Bluetooth' : '', act: () => this.put(o, 'sub')})),
        {label: 'Pair a Bluetooth speaker', gap: true, act: () => push(pairSpeakerPage())},
      ];
    }, 'A subwoofer with a connection of its own, or one that is plugged into another speaker. For the second kind, give that speaker its place first.'));
  }
  pick() {
    const [id, name] = PLACES[this.i];
    quiet(this.load());
    if (id === 'sub') return this.pickSub();
    push(new List(name, () => {
      const s = this.at(id), side = s?.pair ? SIDES[id][1] : undefined;
      return [
        s && {label: 'Sound test and loudness', value: `${s.label}, ${Math.round(s.volume * 100)}%`, act: () => this.hear(s.sink, s.label, side)},
        s && s.pair && {label: 'Swap left and right', note: 'If the sound came from the other speaker of the pair.', act: async () => { await go('surround_swap', {sink: s.sink}); this.hear(s.sink, s.label, side); }},
        s && {label: s.pair ? 'Take the pair out' : 'Take the speaker out', act: async () => { await go('surround_place', {sink: s.sink, role: null}); pop(); }},
        ...this.outs.filter(o => !s || o.sink !== s.sink).map((o, n) => ({label: o.label, gap: !!s && n === 0, value: this.where(o.sink) || (o.bluetooth ? 'Bluetooth' : ''),
          act: () => this.put(o, id)})),
        !this.outs.length && {label: 'No speakers found', off: true},
        {label: 'Pair a Bluetooth speaker', gap: true, act: () => push(pairSpeakerPage())},
      ];
    }, id === 'front' ? 'One speaker in the middle that plays both left and right: the TV’s own speakers or a soundbar. For a stereo pair, go to Front left or Front right instead.'
      : id === 'rear' ? 'One speaker behind you that plays both rear sides.'
      : SIDES[id] ? 'Choose the speaker that stands here. A stereo pair counts as one speaker for both sides. It then plays a sound, and you can set how loud it is.'
      : 'Choose the speaker that stands here. It then plays a sound, and you can set how loud it is.'));
  }
}

/* Setting things speaker by speaker while a test sound plays: one speaker's sound test ('one'), the timing by ear,
   the loudness of each, or how far sound is behind the picture. Every test with a sound can set that speaker's own loudness. */
class Tune {
  constructor(kind, only) { this.kind = kind; this.only = only; this.n = 0; this.play(); }
  ref() { return st.surround.speakers.find(s => s.here && ['front', 'front_left'].includes(s.role)); }
  list() {
    const all = st.surround.speakers, here = all.filter(s => s.here);
    return this.kind === 'late' ? [null] : this.kind === 'one' ? all.filter(s => s.sink === this.only.sink)
      : this.kind === 'timing' ? here.filter(s => s.sink !== this.ref()?.sink) : here;
  }
  now() { return this.list()[this.n]; }
  first(s, ref) {       // where this speaker stood against the front one when its turn began
    this.was ??= {};
    return this.was[s.sink] ??= s.delay_ms - (ref?.delay_ms || 0);
  }
  play() {
    const s = this.now();
    if (s) quiet(go('surround_sound', this.kind === 'one' ? {what: 'find', sink: s.sink, side: this.only.side, low: !!this.only.low}
      : this.kind === 'timing' ? {what: 'timing', sink: s.sink, against: this.ref()?.sink} : {what: 'level', sink: s.sink}));
  }
  gone() { stopSound(); }
  draw() {
    const u = st.surround, s = this.now(), list = this.list(), ref = this.ref();
    const step = list.length > 1 ? `Speaker ${this.n + 1} of ${list.length}` : '';
    const next = `OK ${this.n + 1 < list.length ? 'for the next speaker' : 'when done'}.`;
    const loud = () => [el('p', {class: 'big'}, `${Math.round(s.volume * 100)}%`), el('div', {class: 'meter wide'}, el('b', {style: {width: `${s.volume * 100}%`}}))];
    if (this.kind === 'late') return el('section', {class: 'center tune'}, el('h1', {}, 'Sound behind the picture'),
      el('p', {class: 'lead'}, 'Players that ask are told the sound is this late, and hold the picture back to match. Raise it if lips move before you hear the words, lower it if the words come first. A microphone sets this by itself.'),
      el('p', {class: 'big'}, ms(u.late)), el('p', {class: 'lead keys'}, 'Left and right change it. Back when it fits.'));
    if (!s) return el('section', {class: 'center tune'}, el('h1', {}, this.kind === 'timing' ? 'Timing by ear' : 'Loudness of each speaker'),
      el('p', {class: 'lead'}, this.kind === 'timing' ? 'This needs a front speaker and at least one more, switched on.' : 'No speaker is switched on.'), el('p', {class: 'lead keys'}, 'Back'));
    if (this.kind === 'one') {
      const side = this.only.side, low = this.only.low;
      if (low === 'wired') return el('section', {class: 'center tune'}, el('h1', {}, 'Subwoofer'),
        el('p', {class: 'lead'}, `A low hum is playing through ${s.label}, which passes it on to the subwoofer. No hum? Check the subwoofer's cable and its own volume knob. How loud it is against the speakers is set on the subwoofer itself.`),
        el('p', {class: 'lead keys'}, 'OK when done.'));
      return el('section', {class: 'center tune'}, el('h1', {}, s.label + (side ? `, ${side} one` : '')),
        el('p', {class: 'lead'}, (low ? 'It is playing a low hum now.' : side ? `Only the ${side} speaker of the pair is playing now. If the sound comes from the other one, go back and choose Swap left and right.` : 'It is playing a sound now, so you can check it is the one that stands here.')
          + ' Set how loud this speaker is.'),
        ...loud(), el('p', {class: 'lead keys'}, 'Left is quieter, right is louder. OK when done.'));
    }
    if (this.kind === 'level') return el('section', {class: 'center tune'}, el('h1', {}, s.label), el('p', {class: 'lead'}, `${step ? step + '. ' : ''}${s.place}. It plays a rushing sound. Set each speaker so they all sound equally loud from where you sit.`),
      ...loud(), el('p', {class: 'lead keys'}, `Left is quieter, right is louder. ${next}`));
    const gap = s.delay_ms - (ref?.delay_ms || 0) - this.first(s, ref);       // how far it has been moved on this screen
    return el('section', {class: 'center tune'}, el('h1', {}, s.label),
      el('p', {class: 'lead'}, `${step ? step + '. ' : ''}You hear a click from ${ref.label} and from this speaker. While you hear two clicks, move this one. It is right when they sound like one.`),
      el('p', {class: 'big'}, gap === 0 ? 'Not moved' : `${ms(Math.abs(gap))} ${gap > 0 ? 'later' : 'earlier'}`),
      el('div', {class: 'line'}, el('i', {class: 'ref'}), el('i', {class: 'me', style: {left: `${50 + Math.max(-46, Math.min(46, gap / 2))}%`}}), el('span', {class: 'a'}, 'Earlier'), el('span', {class: 'b'}, 'Later')),
      el('p', {class: 'lead small'}, `This speaker's loudness: ${Math.round(s.volume * 100)}%. ` + u.speakers.map(x => `${x.label} waits ${ms(x.delay_ms)}`).join(', ') + '.'),
      el('p', {class: 'lead keys'}, `Left is earlier, right is later. Up and down make this speaker louder or quieter. ${next}`));
  }
  async change(by, loudness) {
    if (this.busy) return;
    const s = this.now();
    this.busy = true;
    try {
      if (this.kind === 'late') await go('surround_late', {by: by * 10});
      else if (loudness) await go('surround_volume', {sink: s.sink, volume: s.volume + by * 0.05});
      else await go('surround_shift', {sink: s.sink, ms: by * 5});
    } catch (e) { /* the reason is on screen */ } finally { this.busy = false; draw(); }
  }
  key(k) {
    const sets = this.kind === 'one' || this.kind === 'level';      // on these, left and right are the loudness
    if (k === 'back') return pop();
    if ((k === 'left' || k === 'right') && this.only?.low === 'wired') return;       // nothing to set here: the subwoofer has its own knob
    if (k === 'left' || k === 'right') return this.change(k === 'left' ? -1 : 1, sets);
    if ((k === 'up' || k === 'down') && this.kind === 'timing' && this.now()) return this.change(k === 'down' ? -1 : 1, true);
    if ((k === 'up' || k === 'down') && this.kind === 'late') return this.change(k === 'down' ? -5 : 5);
    if (k === 'ok') {
      if (this.n + 1 >= this.list().length) { pop(); return ['late', 'one'].includes(this.kind) || toast(this.kind === 'timing' ? 'The timing is saved.' : 'The loudness is saved.'); }
      this.n++; this.play(); draw();
    }
  }
}

/* Where the microphone stands. Best where you sit. By the TV works too, once Soirée knows how far away you sit. */
class MicPlace {
  constructor() { this.where = st.surround.mic.where; this.m = st.surround.mic.distance_m; }
  draw() {
    const front = this.where === 'front';
    return el('section', {class: 'center room'},
      el('div', {class: 'say'}, el('h1', {}, 'Where the microphone is'),
        el('p', {class: 'lead'}, 'Sound should land together where you sit, so that is the best place for the microphone, pointing up at the ceiling. It can also stay by the TV: then say how far away you sit, and the timing is worked out for your seat.'),
        el('p', {class: 'lead tell'}, front ? `By the TV. You sit ${feet(this.m)} away.` : 'Where you sit.'),
        el('p', {class: 'lead keys'}, front ? 'Up and down move the microphone. Left and right set the distance. OK to save.' : 'Up and down move the microphone. OK to save.')),
      el('div', {class: 'plan'}, el('div', {class: 'tv'}, 'TV'), el('div', {class: 'sofa'}, 'You'),
        front && el('div', {class: 'gap', style: {top: '9%', height: '43%'}}, el('span', {}, feet(this.m))),
        el('div', {class: 'spot mic' + (front ? ' on set' : ''), style: {left: '50%', top: '7%'}}, el('i'), el('b', {}, 'By the TV')),
        el('div', {class: 'spot mic' + (front ? '' : ' on set'), style: {left: '50%', top: '66%'}}, el('i'), el('b', {}, 'Where you sit'))));
  }
  key(k) {
    if (k === 'back') return pop();
    if (k === 'up') this.where = 'front';
    if (k === 'down') this.where = 'seat';
    if ((k === 'left' || k === 'right') && this.where === 'front') this.m = Math.max(0.5, Math.min(12, Math.round((this.m + (k === 'left' ? -0.5 : 0.5)) * 2) / 2));
    if (k === 'ok') return quiet(go('surround_mic_place', {where: this.where, distance_m: this.m}).then(() => { pop(); toast('Saved. Measure once more from the new place.'); }));
    draw();
  }
}

function measurePage() {
  let mics = null, mic = null, result = null, busy = false;
  const load = async () => { try { mics = await ask('surround_mics'); mic = mics.find(m => m.source === mic?.source) || mics[0] || null; } catch (e) { mics = []; } draw(); };
  const run = async () => {
    busy = true; result = null; draw();
    try {
      if (!st.surround.on) await go('surround_switch', {on: true});
      result = await go('surround_measure', {source: mic.source});
    } catch (e) { /* the reason is on screen */ } finally { busy = false; draw(); }
  };
  const pitch = hz => hz >= 1000 ? `${Math.round(hz / 100) / 10} kHz` : `${Math.round(hz)} Hz`;
  const told = s => !s.heard ? (s.unclear ? 'The microphone heard it, but not clearly enough to time it. Point the microphone at the ceiling, switch off any surround or voice mode on the speaker itself, and measure again.'
      : 'The microphone heard nothing from it. Turn it up, and check that this is the microphone you mean and that it is not switched off or turned down on the microphone itself.')
    : [s.changed_ms ? `Timing changed by ${ms(Math.abs(s.changed_ms))}.` : 'Timing was right.',
      s.by_tone ? 'Its short notes came out unclear, so it was timed from the long tone instead.' : '',
      s.too_quiet ? 'Much quieter than the others: turn it up on the speaker itself.' : '',
      s.noisy ? 'There was other noise every time, so its loudness and room correction were left as they were. Measure again when the room is calm.' : '',
      s.filters === null ? '' : !s.filters ? 'Room correction: nothing needed.' : `Room correction: ${s.filters} ${s.filters === 1 ? 'filter' : 'filters'}, the strongest ${Math.abs(s.biggest[2])} dB ${s.biggest[2] < 0 ? 'down' : 'up'} at ${pitch(s.biggest[0])}.`].filter(Boolean).join(' ');
  load();
  return new List('Measure', () => {
    const l = st.surround.listening;
    if (busy && l?.pass > 1) return [{label: l.label ? `Checking ${l.label}` : 'Checking the timing', value: l.n ? `${l.n} of ${l.of}` : '', always: true,
      note: `Pass ${l.pass}. Every speaker plays once more, now with its delay in place, to see that they really arrive together. What is still off is put right and checked again.`}];
    if (busy) return [{label: l?.label ? `Listening to ${l.label}` : 'Listening to the room', value: l?.n ? `${l.n} of ${l.of}` : '', always: true,
      note: l?.wait ? 'Someone is talking or something is making noise. Waiting for a calmer moment.' : l?.again ? 'There was other noise, like someone talking. That part is played once more.' : l?.label ? 'A few soft notes, then one gliding tone. About 15 seconds for each speaker.' : 'First the room by itself, so its own steady noise is known.'}];
    if (!mics) return [{label: 'Looking for a microphone', off: true}];
    if (!mic) return [{label: 'Look again', note: 'No microphone found. Plug a USB microphone or a webcam into this box.', always: true, act: load}];
    return [
      {label: result ? 'Measure again' : 'Start', note: result ? '' : 'About 15 seconds for each speaker, then it checks its own work. The microphone listens at its highest setting.', always: true, act: run},
      {label: 'Microphone', value: mic.label, off: mics.length < 2, act: () => choose('Microphone', mics.map(m => [m.source, m.label]), mic.source, v => { mic = mics.find(m => m.source === v); })},
      result && {label: 'Timing', gap: true, always: true,
        value: result.passes < 2 ? 'Set, not checked' : result.left_over_ms === null ? 'Set again, not checked after' : result.left_over_ms <= 3 ? (result.left_over_ms ? `Checked: within ${ms(result.left_over_ms)}` : 'Checked: together') : `Still ${ms(result.left_over_ms)} apart`,
        note: result.passes < 2 ? 'Only one speaker was heard, so there was nothing to compare.'
          : result.left_over_ms === null ? `Measured ${result.passes} times. The speakers were still apart on the last pass and were put right once more. Measure again to see where they are now.`
          : result.left_over_ms <= 3 ? `Measured ${result.passes} times: after setting the delays, every speaker was played again and they arrived together. A few ms is as close as Bluetooth speakers stay.`
          : `Measured ${result.passes} times and they still don't arrive together. A speaker whose lateness keeps changing does this: switch it off and on, then measure again.`},
      ...(result ? result.speakers.map((s, n) => ({label: s.label,
        value: !s.heard ? 'Not heard' : `${s.delay_ms ? `Waits ${ms(s.delay_ms)}` : 'Slowest, no wait'}${result.loudness_set ? `, volume ${Math.round(s.volume * 100)}%` : ''}`, note: told(s), always: true})) : []),
      result && {label: 'Sound behind the picture', value: ms(result.late)},
      result && !result.loudness_set && {label: result.at_seat ? 'Loudness not set' : 'Loudness and room correction not set', off: true, always: true,
        note: result.noise ? 'Other noise got in the way for at least one speaker, so the loudness of all was left as it was. Measure again when the room is calm.' : 'They are made for your seat: bass and tone are different in every spot of a room. From by the TV only the timing is set. Measure once from your seat for the rest.'},
    ];
  }, st.surround.mic.where === 'front' ? `The microphone is set as standing by the TV, with your seat ${feet(st.surround.mic.distance_m)} away. Set the volume to where you usually listen.` : 'Put the microphone where you sit, pointing up at the ceiling so no speaker is favoured, and set the volume to where you usually listen.');
}

function askName(title, value, act) { push(new Keyboard(title, async v => { await act(v); pop(); }, {value})); }

function newPin(done) {
  push(new Pin('Choose a parent PIN', async first => {
    pop();
    push(new Pin('Enter it again', async second => {
      if (second !== first) throw new Error('Those didn’t match. Enter the first PIN again, or cancel to start over.');
      const save = old => ask('set_pin', {pin: first, old});
      if (st.has_pin) { pop(); await withPin('Enter the old PIN', save); } else { await save(); pop(); }
      toast('PIN saved.'); done?.();
    }));
  }, 'Parents use it to change settings and to leave a kids’ profile.'));
}

function profilesPage() {
  return new List('Profiles and parental controls', () => [
    ...st.profiles.map(p => ({label: p.name, value: p.kid ? 'Kids' : '', act: () => push(profilePage(p.id))})),
    st.profiles.length < 6 && {label: 'Add a profile', gap: true, act: () => askName('Name', '', name => ask('save_profile', {name}))},
    st.profiles.length < 6 && {label: 'Add a kids’ profile', note: 'Pick which apps it can open, daily screen time and bedtime.', act: () => {
      const add = () => push(new Keyboard('Child’s name', async name => { const r = await ask('save_profile', {name, kid: true}); pop(); push(profilePage(r.id)); }));
      st.has_pin ? add() : newPin(add);
    }},
    {label: st.has_pin ? 'Change the parent PIN' : 'Set a parent PIN', gap: true, act: () => newPin()},
    st.has_pin && {label: 'Remove the PIN', act: () => withPin('Enter the PIN to remove it', old => ask('set_pin', {pin: '', old})).then(() => toast('PIN removed.'))},
  ]);
}

const clock12 = t => { const [h, m] = t.split(':').map(Number); return `${h % 12 || 12}:${String(m).padStart(2, '0')} ${h < 12 ? 'AM' : 'PM'}`; };
function profilePage(id) {
  const find = () => st.profiles.find(p => p.id === id) || {name: '', allowed_apps: []};
  const save = d => go('save_profile', {id, ...d});
  const time = (title, key, from) => {
    const b = find().bedtime || {start: '20:30', end: '07:00'}, all = [];
    for (let i = 0; i < 12; i++) { const m = (from + i * 30) % 1440; const v = `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`; all.push([v, clock12(v)]); }
    choose(title, all, b[key], v => save({bedtime: {...b, [key]: v}}));
  };
  return new List(() => find().name, () => {
    const p = find();
    return [
      {label: 'Name', value: p.name, act: () => askName('Name', p.name, name => ask('save_profile', {id, name}))},
      p.kid && {label: 'Apps', value: `${p.allowed_apps.filter(i => st.store.some(a => a.id === i && a.added)).length} allowed`, act: () => push(new List(`Apps for ${p.name}`, () => st.store.filter(a => a.added).map(a => {
        const on = find().allowed_apps.includes(a.id);
        return {label: a.name, value: on ? 'Allowed' : 'Off', act: () => save({allowed_apps: on ? find().allowed_apps.filter(x => x !== a.id) : [...find().allowed_apps, a.id]})};
      }), () => st.store.some(a => a.added) ? 'This controls which apps open. For age ratings inside Netflix or Crunchyroll, set up a kids’ profile in that app too.' : 'Install some apps from the app store first.'))},
      p.kid && {label: 'Screen time each day', value: p.daily_minutes ? mins(p.daily_minutes) : 'No limit', act: () => choose('Screen time each day', [[null, 'No limit'], ...[30, 60, 90, 120, 180, 240].map(m => [m, m < 60 || m === 90 ? `${m} min` : `${m / 60} hour${m > 60 ? 's' : ''}`])], p.daily_minutes, v => save({daily_minutes: v}))},
      p.kid && {label: 'Bedtime', value: p.bedtime ? clock12(p.bedtime.start) : 'Off', act: () => p.bedtime ? time('Apps close at', 'start', 18 * 60 + 30) : save({bedtime: {start: '20:30', end: '07:00'}})},
      p.kid && p.bedtime && {label: 'Apps open again', value: clock12(p.bedtime.end), act: () => time('Apps open again at', 'end', 5 * 60)},
      p.kid && p.bedtime && {label: 'Turn bedtime off', act: () => save({bedtime: null})},
      id !== st.profile?.id && {label: 'Delete this profile', gap: true, act: () => confirm(`Delete ${p.name}?`, 'This also signs it out of its streaming apps.', 'Delete', async () => { await go('delete_profile', {id}); pop(); })},
    ];
  });
}

function phonesPage() {
  return new List('Phone remote', () => [
    {label: 'Pair a phone', act: () => push(new PhoneCode())},
    ...st.remotes.map((r, n) => ({label: r.name, value: r.added, gap: !n, off: !st.admin, note: 'Press OK to remove it', act: () => confirm(`Remove ${r.name}?`, 'It stops working as a remote until you pair it again.', 'Remove', () => go('forget_phone', {id: r.id}))})),
  ], 'Paired phones can control the TV from anywhere on your home network.');
}

function controllersPage() {
  let found = null, busy = false;
  return new List('Controllers and TV remote', () => [
    ...st.controllers.map(c => ({label: c.name, value: c.kind === 'remote' ? 'TV remote' : 'Controller'})),
    {label: busy ? 'Searching, about 15 seconds' : 'Pair a Bluetooth controller or remote', gap: !!st.controllers.length, off: busy, note: 'Controller: hold its pairing button until the light blinks fast. Hisense remote: hold Back and Home for 5 seconds, or Menu on some models.',
      act: async () => { busy = true; draw(); try { found = await go('find_controllers'); } finally { busy = false; draw(); } }},
    ...(found || []).filter(f => !f.connected).map(f => ({label: f.name, value: f.paired ? 'Pair again' : 'Connect', act: async () => { toast(`Connecting to ${f.name}. Keep it in pairing mode: on a Hisense remote, hold Menu again each time the light stops.`); await go('pair_controller', {mac: f.mac}); toast(`${f.name} is paired.`); found = null; draw(); }})),
    found && !found.length && {label: 'Nothing found', off: true},
    {label: 'Change what a remote button does', gap: true, note: 'For a button that does nothing or the wrong thing, such as Back, a YouTube button or CC.',
      act: async () => { toast('Press that button on the remote now.'); const b = await go('learn_button'); push(buttonPage(b)); }},
    {label: 'Using your TV’s remote', gap: true, note: 'The TV needs HDMI-CEC switched on (Samsung calls it Anynet+), and the PC needs an adapter that carries it. Hold Back, or press it three times, to come home.', always: true},
  ]);
}

function buttonPage(b) {
  const names = {back: 'Back', home: 'Home', menu: 'Menu', ok: 'OK', playpause: 'Play or pause', captions: 'Subtitles on or off',
    rewind: 'Rewind', forward: 'Forward', volume_up: 'Volume up', volume_down: 'Volume down', mute: 'Mute', power: 'Sleep', none: 'Nothing'};
  const set = (action, text) => async () => { await go('set_button', {id: b.id, action}); toast(text); pop(); };
  const row = (action, label, gap) => ({label, gap, value: b.now === action ? 'Now' : undefined, act: set(action, `That button is now: ${label}.`)});
  return new List('What should that button do?', () => [
    ...['back', 'home', 'menu', 'playpause', 'captions'].map(a => row(a, names[a])),
    ...st.apps.filter(a => a.id).map((a, n) => row(`app:${a.id}`, `Open ${a.name}`, !n)),
    ...['ok', 'rewind', 'forward', 'volume_up', 'volume_down', 'mute', 'power', 'none'].map((a, n) => row(a, names[a], !n)),
    {label: 'What it did before', gap: true, act: set(null, 'That button is back to normal.')},
  ], 'Subtitles works in YouTube and in players that use the C key.');
}

function wifiPage() {
  let nets = null;
  const load = () => ask('wifi_list').then(r => { nets = r; draw(); }, () => { nets = []; draw(); });
  if (st.net.wifi) load(); else nets = [];
  return new List('Internet', () => [
    ...(nets || []).map(n => ({label: n.ssid, value: n.active ? 'Connected' : n.signal > 66 ? 'Strong' : n.signal > 33 ? 'Good' : 'Weak', act: async () => {
      if (n.active) return;
      const join = async password => { await ask('wifi_join', {ssid: n.ssid, password}); toast(`Connected to ${n.ssid}.`); };
      if (!n.secure) return join().catch(e => toast(e.message));
      const k = new Keyboard(`Password for ${n.ssid}`, async v => { await join(v); pop(); load(); }, {secret: true});
      k.wait = 'Connecting.'; push(k);
    }})),
    nets === null && {label: 'Looking for networks', off: true},
    nets && st.net.wifi && {label: 'Look again', gap: true, act: () => { nets = null; draw(); load(); }},
    nets && !st.net.wifi && {label: 'No Wi-Fi hardware found', off: true, note: 'Plug in a network cable.', always: true},
  ], () => st.net.online ? `Connected: ${netName()}` : 'Not connected');
}

function picturePage() {
  const matching = [['auto', 'When it helps', 'Only switches if the video would look uneven, so the screen rarely goes black.'], ['exact', 'Always exact', 'Matches every video exactly. The screen goes black for a second when a show starts.'], ['off', 'Off', 'Stays at one rate.']];
  return new List('Picture', () => [
    {label: 'Resolution', value: hz(st.screen?.chosen || st.screen?.mode || {height: 0, refresh: 0}), act: () => push(new List('Resolution', () => [
      {label: 'What the TV asks for', value: st.screen?.chosen ? undefined : 'Now', act: () => tryMode(null)},
      ...(st.screen?.modes || []).map(m => ({label: hz(m), value: st.screen.chosen && JSON.stringify(st.screen.chosen) === JSON.stringify(m) ? 'Now' : undefined, act: () => tryMode(m)})),
    ], 'Pick a faster rate here, such as 120 Hz, if your TV and cable can carry it. If the picture disappears, wait 15 seconds and it comes back.'))},
    {label: 'Picture shape', value: st.screen?.shape || undefined, off: (st.screen?.shapes || []).length < 2,
      note: (st.screen?.shapes || []).length < 2 ? 'This screen offers one shape only.' : 'For a screen that isn’t TV-shaped, such as a 16:10 monitor.',
      always: (st.screen?.shapes || []).length < 2,
      act: () => push(new List('Picture shape', () => (st.screen?.shapes || []).map(s => ({label: s.name, note: hz(s.mode), always: true,
        value: s.name === st.screen.shape ? 'Now' : undefined, act: () => tryMode(s.mode)})),
        'Pick the shape of your screen. If the picture disappears, wait 15 seconds and it comes back.'))},
    {label: 'Match the video’s frame rate', value: matching.find(m => m[0] === st.settings.match_refresh)[1], act: () => choose('Match the video’s frame rate', matching, st.settings.match_refresh, v => set('match_refresh', v))},
    {label: 'HDR', value: st.screen?.hdr_tv || st.settings.hdr !== 'off' ? {off: 'Off', apps: 'In apps that use it', always: 'Always on'}[st.settings.hdr] : 'Not offered by this TV', note: 'Brighter highlights and richer color, in apps that support it.', act: hdrPage},
    {label: 'Variable refresh rate in games', value: st.settings.vrr ? 'On' : 'Off', note: 'Smoother games on TVs with FreeSync or VRR.', act: () => set('vrr', !st.settings.vrr)},
  ], st.screen?.name);
}
async function tryMode(mode) {
  await go('try_mode', {mode});
  let left = 14, t;
  const v = push(new List('Keep this picture?', () => [
    {label: 'Keep it', act: async () => { await go('keep_mode'); pop(); }}], () => `Going back in ${left} seconds.`));
  v.gone = () => clearInterval(t);
  t = setInterval(() => { if (--left <= 0) { if (current() === v) pop(); } else if (current() === v) draw(); }, 1000);
}

function hdrPage() {
  const options = [['off', 'Off'], ['apps', 'In apps that use it', 'Recommended. Used for YouTube, Steam and Moonlight. The rest of Soirée stays in normal color.'], ['always', 'Always on', 'The home screen and older shows may look a little different.']];
  const v = new List('HDR', () => options.map(([value, label, note]) => ({label, note, value: st.settings.hdr === value ? 'Now' : undefined, act: async () => {
    const r = await go('hdr', {value});
    if (r.restart) toast('The screen restarts now, then shows HDR for 15 seconds so you can check it.');
    else if (!r.trial) pop();
  }})), 'Netflix, Disney+ and other streaming websites don’t send HDR to Linux, whatever is chosen here.');
  v.i = Math.max(0, options.findIndex(o => o[0] === st.settings.hdr));
  push(v);
}
/* Opens by itself while HDR is being tried */
function hdrQuestion() {
  let left = 14, t;
  const v = new List('Does HDR look right?', () => [{label: 'Yes, keep HDR', act: async () => { await go('keep_hdr'); closeAll(); toast('HDR is on.'); }}], () => `Turning it off again in ${left} seconds.`);
  v.hdr = true;
  v.gone = () => clearInterval(t);
  t = setInterval(() => { if (--left < 0) left = 0; if (current() === v) draw(); }, 1000);
  return v;
}

/* Developer mode: sections on the left, everything about one of them on the right */
class Specs {
  constructor() { this.i = 0; this.y = 0; this.inside = false; this.load(); this.timer = setInterval(() => this.load(), 2500); }
  async load() {
    if (this.busy) return;
    this.busy = true;
    try { this.d = await ask('specs'); this.bad = ''; } catch (e) { this.bad = e.message; }
    this.busy = false;
    if (current() === this) draw();
  }
  gone() { clearInterval(this.timer); }
  draw() {
    const d = this.d, s = d?.[this.i];
    return el('section', {class: 'specs'},
      el('nav', {}, el('h1', {}, 'System details'), d && d.map((x, n) => el('button', {class: n === this.i ? (this.inside ? 'was' : 'on') : '', onclick: () => { this.i = n; this.y = 0; draw(); }}, x.title))),
      el('div', {class: 'sheet-body' + (this.inside ? ' inside' : '')}, s ? el('dl', {}, s.rows.map(r => el('div', {}, el('dt', {}, r.label), el('dd', {}, r.value)))) : el('p', {class: 'lead'}, this.bad || 'Reading this PC. The first time takes a few seconds.')));
  }
  drawn(node) { const b = node.querySelector('.sheet-body'); this.max = b.scrollHeight - b.clientHeight; b.scrollTop = this.y = Math.max(0, Math.min(this.y, this.max)); b.classList.toggle('more', this.max - this.y > 4); }
  key(k) {
    if (k === 'back') { if (this.inside) { this.inside = false; return draw(); } return pop(); }
    if (!this.d) return;
    const step = innerHeight * .3;
    if (this.inside) {
      if (k === 'down') this.y += step;
      if (k === 'up') this.y -= step;
      if (k === 'left') this.inside = false;
    } else {
      if (k === 'down') { this.i = Math.min(this.d.length - 1, this.i + 1); this.y = 0; }
      if (k === 'up') { this.i = Math.max(0, this.i - 1); this.y = 0; }
      if ((k === 'right' || k === 'ok') && this.max > 4) this.inside = true;
    }
    draw();
  }
}

function artPage() {
  const s = () => st.settings; let busy = false;
  return new List('Artwork and screensaver', () => [
    {label: 'Collection', value: st.collections[s().art_collection], act: () => choose('Collection', Object.entries(st.collections), s().art_collection, v => set('art_collection', v))},
    {label: 'Start the screensaver after', value: mins(s().screensaver_minutes), act: () => choose('Start the screensaver after', [2, 5, 10, 20, 30, 0].map(m => [m, mins(m)]), s().screensaver_minutes, v => set('screensaver_minutes', v))},
    {label: 'Change the picture every', value: s().art_seconds < 60 ? '30 seconds' : `${Math.round(s().art_seconds / 60 * 10) / 10} min`, act: () => choose('Change the picture every', [[30, '30 seconds'], [90, '1.5 min'], [300, '5 min'], [900, '15 min']], s().art_seconds, v => set('art_seconds', v))},
    {label: 'Turn the screen off after', value: mins(s().screen_off_minutes), note: 'Saves power and protects OLED screens.', act: () => choose('Turn the screen off after', [15, 30, 60, 120, 0].map(m => [m, mins(m)]), s().screen_off_minutes, v => set('screen_off_minutes', v))},
    {label: 'Show the screensaver now', gap: true, act: () => { closeAll(); return go('start_saver'); }},
    {label: busy ? 'Downloading' : 'Get new artwork', off: busy || !st.net.online, act: async () => { busy = true; draw(); try { const r = await go('new_art'); toast(r.added ? `Added ${r.added} pictures.` : 'No new pictures this time.'); } finally { busy = false; draw(); } }},
  ], 'Paintings come from The Metropolitan Museum of Art’s open collection.');
}

const addSite = () => push(new Keyboard('Website address', async url => {
  const r = await ask('add_site', {url}); pop(); toast(`${r.name} is on your home screen.`);
}, {lead: 'For example, vimeo.com', secret: true}));

/* App store: one row of logos per category, the same way the home screen works */
class Store {
  constructor() { this.r = 1; this.c = {}; this.hits = null; quiet(ask('open_store')); }
  get rows() {
    const cats = [...new Set(st.store.map(a => a.cat))];
    return [
      {title: null, items: [{word: this.hits ? `Search again` : 'Search all apps', act: () => this.search()}, {word: 'Add a website', act: addSite}]},
      ...(this.hits ? [{title: this.hits.length ? `Results for “${this.query}”` : `Nothing found for “${this.query}”`, items: this.hits.map(h => {
        const a = h.id && st.store.find(x => x.id === h.id);
        return a || {...h, id: null, hit: h, icon: null, added: false, progress: null};
      })}] : []),
      ...cats.map(t => ({title: t, items: st.store.filter(a => a.cat === t)})),
    ].filter(r => r.items.length || r.title);
  }
  search() {
    const k = new Keyboard('Search all apps', async q => { this.hits = await ask('search_store', {q}); this.query = q.trim(); this.r = 1; this.c = {}; pop(); }, {lead: 'Searches thousands of Linux apps. Many are made for a mouse and keyboard.', secret: true});
    k.wait = 'Searching.'; push(k);
  }
  at(r) { return Math.min(this.c[r] || 0, Math.max(0, this.rows[r].items.length - 1)); }
  draw() {
    const rows = this.rows; this.r = Math.min(this.r, rows.length - 1);
    const now = rows[this.r].items[this.at(this.r)];
    return el('section', {class: 'store-page'}, el('h1', {}, 'App store'),
      el('div', {class: 'shelves'}, rows.map((row, r) => el('div', {class: 'shelf' + (r === this.r ? ' here' : '')}, row.title && el('h2', {}, row.title),
        el('div', {class: 'line'}, row.items.map((a, c) => {
          const on = r === this.r && c === this.at(r) ? ' on' : '', click = () => { this.r = r; this.c[r] = c; this.pick(); };
          return a.word ? el('button', {class: 'word' + on, onclick: click}, a.word)
            : el('button', {class: 'app' + on + (a.icon?.fills ? ' fills' : '') + (a.added ? ' have' : ''), 'aria-label': a.name, onclick: click}, logo(a));
        }))))),
      el('div', {class: 'about'}, now && !now.word && [el('div', {class: 'chosen'}, now.name), el('div', {class: 'hint'}, this.hint(now).map(t => typeof t === 'string' ? el('span', {}, t) : t))]));
  }
  hint(a) {
    const out = [];
    if (a.progress !== null && a.kind !== 'web') out.push(el('span', {class: 'meter'}, el('b', {style: {width: Math.round(a.progress * 100) + '%'}})), `Installing, ${Math.round(a.progress * 100)}%`);
    else out.push(el('b', {}, a.added ? 'Installed. OK to open' : 'OK to install'));
    if (a.about) out.push(a.about);
    if (a.hit && !a.verified) out.push(el('span', {class: 'keys'}, 'Not verified by its maker'));
    return out;
  }
  drawn(node) {
    const box = node.querySelector('.shelves'), here = box.querySelector('.here'), on = box.querySelector('.on');
    const y = Math.max(0, Math.min(here.offsetTop - box.clientHeight * .28, box.scrollHeight - box.clientHeight));
    box.scrollTop = this.y ?? y; box.scrollTo({top: y, behavior: matchMedia('(prefers-reduced-motion:reduce)').matches ? 'auto' : 'smooth'}); this.y = y;
    const line = on?.parentElement; if (line) line.scrollLeft = on.offsetLeft - line.clientWidth * .7;
  }
  pick() {
    const a = this.rows[this.r].items[this.at(this.r)];
    if (!a) return;
    if (a.word) return a.act();
    if (a.hit) return confirm(`Install ${a.name}?`, a.verified ? a.about : `${a.about} Its maker hasn’t verified this package.`, 'Install', () => go('add_found', {flatpak: a.flatpak}).then(r => { a.hit.id = r.id; }));
    if (!a.added) { if (a.progress === null || a.kind === 'web') quiet(go('add_app', {app: a.id})); return draw(); }
    closeAll(); openApp(a);
  }
  key(k) {
    const rows = this.rows, n = rows[this.r].items.length;
    if (k === 'back') return pop();
    if (k === 'ok') return this.pick();
    if (k === 'menu') { const a = rows[this.r].items[this.at(this.r)]; if (a?.added) return appMenu(a.id); }
    if (k === 'up') this.r = Math.max(0, this.r - 1);
    if (k === 'down') this.r = Math.min(rows.length - 1, this.r + 1);
    if (k === 'left') this.c[this.r] = Math.max(0, this.at(this.r) - 1);
    if (k === 'right') this.c[this.r] = Math.min(n - 1, this.at(this.r) + 1);
    draw();
  }
}
function appMenu(id) {
  const find = () => st.store.find(a => a.id === id);
  if (!find()) return;
  push(new List(() => find()?.name || '', () => {
    const a = find(); if (!a) return [{label: 'Back', act: pop}];
    return [
      {label: 'Open', act: () => { closeAll(); return openApp(a); }},
      st.running === id && {label: 'Close', act: async () => { pop(); await go('close'); }},
      !a.auto_hz && a.kind !== 'game' && {label: 'Refresh rate', value: a.hz ? `${a.hz} Hz` : 'Fastest', note: 'Nokaze TV can’t see this app’s frame rate, so pick one. 24 suits movies.', act: () => choose('Refresh rate', [[null, 'Fastest'], [24, '24 Hz for movies'], [25, '25 Hz'], [50, '50 Hz'], [60, '60 Hz']], a.hz, h => go('app_hz', {app: id, hz: h}))},
      st.admin && {label: 'Uninstall', gap: true, act: () => confirm(`Uninstall ${a.name}?`, a.custom && a.kind === 'web' ? 'You can add the website again later.' : 'You can get it back from the app store.', 'Uninstall', async () => { pop(); await go('remove_app', {app: id}); toast(`${a.name} uninstalled.`); })},
    ];
  }));
}

/* "1.0.55". Versions from before numbering are named by their date, such as 2026.12.30. */
const versionOf = v => v.version || (v.date ? day(v.date) : 'Unknown');
const day = d => { const t = new Date(d + 'T12:00:00'); return isNaN(t) ? d : t.toLocaleDateString(undefined, {day: 'numeric', month: 'long', year: 'numeric'}); };

function systemPage() {
  let busy = false, zones = null;
  return new List('Updates and time zone', () => [
    {label: 'Installed version', value: st.os.supported ? versionOf(st.os.current) : 'Unknown',
      note: st.os.supported && st.os.current.date ? `Built on ${day(st.os.current.date)}.` : undefined},
    st.os.waiting ? {label: 'Restart to finish updating', value: versionOf(st.os.waiting), note: st.settings.auto_update ? 'Or leave it. It installs tonight if nobody is using the TV.' : 'Your apps and sign-ins stay as they are.', act: () => go('power', {how: 'restart'})}
      : {label: busy ? 'Checking. You can keep using Nokaze TV.' : 'Check for updates', off: busy, note: 'Nokaze TV also checks by itself every night.', act: async () => { busy = true; draw(); try { const r = await go('check_updates'); toast(r.waiting ? `Version ${versionOf(st.os.waiting || {})} is ready. Restart to finish.` : 'Nokaze TV is up to date.'); } finally { busy = false; draw(); } }},
    {label: 'Install updates', value: st.settings.auto_update ? 'At night' : 'When I restart', note: st.settings.auto_update ? 'Restarts between 3 and 6 in the morning, never during a game or a film.' : 'Updates still download by themselves.', act: () => set('auto_update', !st.settings.auto_update)},
    st.os.previous && {label: 'Go back to the previous version', value: versionOf(st.os.previous), act: () => confirm('Go back a version?', 'Nokaze TV restarts on the earlier version and skips the one you have now. Your apps and sign-ins stay.', 'Go back', () => go('roll_back'))},
    {label: 'Time zone', gap: true, act: async () => {
      zones = zones || await go('time_zones');
      const areas = [...new Set(zones.map(z => z.split('/')[0]))];
      push(new List('Time zone', () => areas.map(a => ({label: a, act: () => push(new List(a, () => zones.filter(z => z.startsWith(a + '/')).map(z => ({label: z.slice(a.length + 1).replace(/_/g, ' ').replace(/\//g, ', '), act: async () => { await go('time_zone', {zone: z}); pop(); pop(); toast('Time zone changed.'); }}))))}))));
    }},
  ]);
}

/* First start */
function setup() {
  const v = new List('Welcome to Nokaze TV', () => {
    const named = st.profiles.length > 0;
    return [
      {label: 'Internet', value: netName(), act: () => push(wifiPage())},
      {label: 'Your name', value: named ? st.profiles[0].name : 'Add', act: () => askName('Your name', named ? st.profiles[0].name : '', name => ask('save_profile', {id: st.profiles[0]?.id, name}))},
      {label: 'Phone remote', value: st.remotes.length ? 'Paired' : 'Optional', note: 'Makes signing in to your apps much easier.', act: () => push(new PhoneCode())},
      {label: 'Start watching', gap: true, off: !named, note: named ? undefined : 'Add your name first.', always: true, act: async () => { await go('finish_setup'); closeAll(); }},
    ];
  }, () => st.browser_ready ? 'Everything is installed.' : st.browser_progress !== null ? `Getting the web player ready, ${Math.round(st.browser_progress * 100)}%. You can carry on.` : 'Connect to the internet so Nokaze TV can fetch its web player.');
  v.stay = true;
  return v;
}

/* Artwork */
const byline = a => [a.artist, a.date].filter(Boolean).join(', ');
let shownArt = null, artList = '', saverTimer, order = [];
const shuffle = a => { for (let i = a.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [a[i], a[j]] = [a[j], a[i]]; } return a; };
function nextArt() {
  if (!st?.art.length) return null;
  order = order.filter(s => st.art.some(a => a.src === s) && s !== shownArt?.src);
  if (!order.length) order = shuffle(st.art.map(a => a.src).filter(s => s !== shownArt?.src || st.art.length === 1));
  const src = order.shift();
  return st.art.find(a => a.src === src);
}
function swap(box, src, before) {
  const img = el('img', {src, alt: ''});
  before?.(img);
  img.decode().then(() => {
    // After the pictures already there, without moving them: moving a picture starts its slow drift again, which shows as a jump.
    const last = [...box.querySelectorAll('img')].pop();
    last ? last.after(img) : box.prepend(img);
    requestAnimationFrame(() => requestAnimationFrame(() => {
      img.classList.add('on');
      setTimeout(() => box.querySelectorAll('img').forEach(o => o !== img && o.remove()), 3200);
    }));
  }, () => img.remove());
}
function paint(a) {
  if (!a) return;
  shownArt = a;
  document.documentElement.style.setProperty('--accent', a.accent);
  document.documentElement.style.setProperty('--dark', a.dark);
  swap($('#art'), a.src);
}
function saverFrame() {
  const a = nextArt() || shownArt, box = $('#saver'); if (!a) return;
  shownArt = a;
  const t = st.settings.art_seconds;
  swap(box, a.src, img => { img.style.setProperty('--t', t + 4 + 's'); img.style.setProperty('--dx', Math.random() < .5 ? '1.4%' : '-1.4%'); img.style.setProperty('--dy', Math.random() < .5 ? '1%' : '-1%'); });
  // The words fade out with the old picture and in with the new one, on the other side so nothing burns in.
  const flip = !box.querySelector('.plaque.flip:not(.out)') && !!box.querySelector('.plaque');
  box.querySelectorAll('.plaque,.clock').forEach(n => { n.classList.add('out'); setTimeout(() => n.remove(), 1700); });
  if (!box.querySelector('.veil')) box.append(el('div', {class: 'veil'}));
  const side = flip ? ' flip' : '', words = [el('div', {class: 'plaque' + side}, el('i', {}, a.title), byline(a)), el('div', {class: 'clock' + side}, st.clock)];
  box.append(...words);
  setTimeout(() => words.forEach(n => n.classList.add('on')), 1500);
}
function showSaver(on) {
  const box = $('#saver');
  if (on === !box.hidden) { const c = box.querySelector('.clock:not(.out)'); if (c) c.textContent = st.clock; return; }
  clearInterval(saverTimer);
  box.hidden = !on;
  if (on) { saverFrame(); saverTimer = setInterval(saverFrame, st.settings.art_seconds * 1000); }
  else { box.replaceChildren(); paint(shownArt); }
}
setInterval(() => { if (st && !st.saver && st.front === 'home' && !stack.length) { paint(nextArt()); draw(); } }, 20 * 60 * 1000);

function onState(s) {
  const first = !st; st = s;
  const list = s.art.map(a => a.src).join();
  if (first || (list !== artList && !s.art.some(a => a.src === shownArt?.src))) paint(nextArt());
  artList = list;
  const people = stack.find(v => v instanceof People), first_run = stack.find(v => v.stay);
  if (!s.setup_done && !first_run) { stack.length = 0; stack.push(setup()); }
  else if (s.setup_done && first_run) stack.length = 0;
  else if (s.setup_done && !s.profile && !people) { closeAll(); stack.push(new People()); }
  else if (s.profile && people) { stack.splice(stack.indexOf(people), 1); }
  const asking = stack.find(v => v.hdr);
  if (s.hdr_trial && !asking) { closeAll(); stack.push(hdrQuestion()); }
  else if (!s.hdr_trial && asking) { asking.gone(); stack.splice(stack.indexOf(asking), 1); }
  showSaver(s.saver);
  draw();
  if (first) { document.title = s.product.name; $('#splash').classList.add('ready'); setTimeout(() => $('#splash').classList.add('done'), 1500); }
}

/* A keyboard or air mouse plugged into the PC */
const KEYS = {ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right', Enter: 'ok', Escape: 'back', ContextMenu: 'menu', F10: 'menu', Home: 'home', BrowserHome: 'home', BrowserBack: 'back'};
let touched = 0;
const someoneIsHere = () => { if (Date.now() - touched > 4000) { touched = Date.now(); quiet(ask('touch')); } };
addEventListener('keydown', e => {
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const wasSaver = st?.saver; someoneIsHere(); if (wasSaver) return e.preventDefault();
  const v = current();
  if (v?.text) {
    if (e.key === 'Backspace') { e.preventDefault(); return v.erase(); }
    if (e.key.length === 1) { e.preventDefault(); v.typed = true; return v.text(e.key); }
    if (e.key === 'Enter' && v instanceof Keyboard && v.typed) { e.preventDefault(); return v.press('Done'); }
  }
  const k = KEYS[e.key] || (e.key === 'Backspace' ? 'back' : null);
  if (k) { e.preventDefault(); key(k); }
});
let mouseTimer;
addEventListener('mousemove', e => {
  if (!e.movementX && !e.movementY) return;
  document.body.classList.add('mouse'); clearTimeout(mouseTimer); mouseTimer = setTimeout(() => document.body.classList.remove('mouse'), 2500);
  someoneIsHere();
});
addEventListener('contextmenu', e => { e.preventDefault(); });
connect();
