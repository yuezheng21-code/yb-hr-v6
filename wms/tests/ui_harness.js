/* A small stand-in for the browser, so pytest can run the console's own page code under node (no browser, no npm
   package). Elements are made from the HTML a page writes into innerHTML (tags and attributes only, enough to find them
   again), selectors are the simple ones the pages use ('#id', '.class', 'tag', '[attr]', '[attr="v"]', compounds like
   '.aiBase[data-p="openai"]' and descendant chains like '#aiCard button'), and every fetch goes to the routes the test
   gives. Used by tests/test_link_ui_r11afix.py:

     const H = require('./ui_harness.js');
     const t = H.page({search: '?slug=qa1', routes: [{method: 'GET', path: '/api/v1/instance', body: {...}}]});
     t.load('v2.js'); t.load('sys.js');      // files of wms/static, run in the page's global scope
     await t.settle();                         // let pending promises / timers run
     t.calls                                   // [{method, path, body}] of every fetch, in order */
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const STATIC = path.join(__dirname, '..', 'static');
const ENT = {'&amp;': '&', '&lt;': '<', '&gt;': '>', '&quot;': '"', '&#39;': "'"};
const decode = s => String(s ?? '').replace(/&(amp|lt|gt|quot|#39);/g, m => ENT[m]);
const camel = s => s.replace(/-([a-z])/g, (_, c) => c.toUpperCase());
const TAG = /<\/([a-zA-Z][\w-]*)\s*>|<([a-zA-Z][\w-]*)((?:\s+[^\s=>\/]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+))?)*)\s*\/?>/g;
const VOID = new Set(['AREA', 'BASE', 'BR', 'COL', 'EMBED', 'HR', 'IMG', 'INPUT', 'LINK', 'META', 'SOURCE', 'TRACK', 'WBR']);
const ATTR = /([^\s=>\/]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g;

function page(opts = {}) {
  const all = [];
  const calls = [];
  const acts = [];
  const toasts = [];

  class El {
    constructor(tag, attrs = {}, owner = null) {
      this.tagName = String(tag).toUpperCase();
      this.attrs = Object.assign({}, attrs);
      this.owner = owner;
      this.dead = false;
      this._html = '';
      this.textContent = '';
      this.value = 'value' in attrs ? decode(attrs.value) : '';
      this.readOnly = 'readonly' in attrs;
      this.hidden = 'hidden' in attrs;
      this.disabled = 'disabled' in attrs;
      this.checked = 'checked' in attrs;
      this.href = decode(attrs.href || '');
      this.id = decode(attrs.id || '');
      this.className = decode(attrs.class || '');
      this.type = decode(attrs.type || '');
      this.style = {setProperty() {}};
      this.dataset = {};
      for (const [k, v] of Object.entries(attrs)) if (k.startsWith('data-')) this.dataset[camel(k.slice(5))] = decode(v);
      this.kids = [];
      this.after_ = [];
      this.classList = {contains: c => this.className.split(/\s+/).includes(c), add() {}, remove() {}, toggle() {}};
    }
    set innerHTML(html) {
      for (const k of this.kids) k.dead = true;
      this._html = String(html);
      this.kids = [];
      const stack = [this];  // open elements: a new element belongs to the innermost one
      const re = new RegExp(TAG.source, 'g');
      let m;
      while ((m = re.exec(this._html))) {
        if (m[1]) {  // </tag>: close up to the matching open element (if there is one)
          const tag = m[1].toUpperCase();
          const at = stack.map(e => e.tagName).lastIndexOf(tag);
          if (at > 0) stack.length = at;
          continue;
        }
        const attrs = {};
        let a;
        const ar = new RegExp(ATTR.source, 'g');
        while ((a = ar.exec(m[3] || ''))) attrs[a[1].toLowerCase()] = a[2] ?? a[3] ?? a[4] ?? '';
        const parent = stack[stack.length - 1];
        const el = new El(m[2], attrs, parent);
        (parent === this ? this.kids : parent.kids).push(el);
        all.push(el);
        if (!VOID.has(el.tagName) && !m[0].endsWith('/>')) stack.push(el);
      }
    }
    get innerHTML() { return this._html; }
    getAttribute(a) { return a in this.attrs ? this.attrs[a] : null; }
    setAttribute(a, v) { this.attrs[a] = String(v); }
    removeAttribute(a) { delete this.attrs[a]; if (a in this && typeof this[a] === 'string') this[a] = ''; }
    appendChild(c) { c.owner = this; c.dead = false; this.kids.push(c); all.push(c); return c; }
    prepend(c) { return this.appendChild(c); }
    after(c) { c.owner = this.owner; c.dead = false; this.after_.push(c); if (this.owner) this.owner.kids.push(c); all.push(c); }
    insertAdjacentHTML(where, html) { const box = new El('div', {}, this.owner || this); box.innerHTML = html; all.push(box); }
    remove() { this.dead = true; }
    addEventListener() {}
    querySelector(s) { return query(s, this)[0] || null; }
    querySelectorAll(s) { return query(s, this); }
    closest() { return null; }
    click() { if (this.onclick) return this.onclick({preventDefault() {}, stopPropagation() {}}); }
    showModal() { this.open = true; }
    close() { this.open = false; }
    focus() {}
    select() {}
    scrollIntoView() {}
    get live() { for (let e = this; e; e = e.owner) { if (e.dead) return false; if (e === document) return true; } return false; }
    within(root) { for (let e = this.owner; e; e = e.owner) if (e === root) return true; return false; }
  }

  // one simple selector: tag? #id? .class* [attr(="v")]*
  function simple(sel) {
    const out = {tag: '', id: '', classes: [], attrs: []};
    const re = /^([a-zA-Z][\w-]*)|#([\w-]+)|\.([\w-]+)|\[([\w-]+)(?:="([^"]*)")?\]/g;
    let m, seen = 0;
    while ((m = re.exec(sel))) {
      if (m.index !== seen) throw new Error('selector not supported by the harness: ' + sel);
      seen = re.lastIndex;
      if (m[1]) out.tag = m[1].toUpperCase();
      else if (m[2]) out.id = m[2];
      else if (m[3]) out.classes.push(m[3]);
      else out.attrs.push([m[4].toLowerCase(), m[5]]);
    }
    if (seen !== sel.length) throw new Error('selector not supported by the harness: ' + sel);
    return out;
  }
  function matches(el, s) {
    if (s.tag && el.tagName !== s.tag) return false;
    if (s.id && el.id !== s.id) return false;
    const cls = el.className.split(/\s+/);
    if (s.classes.some(c => !cls.includes(c))) return false;
    for (const [a, v] of s.attrs) {
      if (a === 'open') { if (!el.open) return false; continue; }
      const got = a.startsWith('data-') && camel(a.slice(5)) in el.dataset ? el.dataset[camel(a.slice(5))] : el.attrs[a] !== undefined ? decode(el.attrs[a]) : undefined;
      if (got === undefined || (v !== undefined && got !== v)) return false;
    }
    return true;
  }
  function query(selector, root) {
    const parts = selector.trim().split(/\s+/).map(simple);
    const last = parts[parts.length - 1];
    return all.filter((el, i) => all.indexOf(el) === i && el.live && (root === document || el.within(root)) && matches(el, last) && (() => {
      let e = el.owner;
      for (let p = parts.length - 2; p >= 0; p--) {
        while (e && e !== root && !matches(e, parts[p])) e = e.owner;
        if (!e || e === root) return parts.length === 1;
        e = e.owner;
      }
      return true;
    })());
  }

  const document = new El('#document');
  document.dead = false;
  const body = new El('body', {}, document);
  document.body = body;
  document.documentElement = {dir: 'ltr', lang: 'zh'};
  document.readyState = 'complete';
  document.createElement = tag => new El(tag);
  document.getElementById = id => query('#' + id, document)[0] || null;
  document.createTreeWalker = () => ({nextNode: () => null});
  all.push(body);

  const store = () => { const m = new Map(); return {getItem: k => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), removeItem: k => m.delete(k)}; };
  const routes = opts.routes || [];
  async function fetchStub(url, init = {}) {
    const method = (init.method || 'GET').toUpperCase();
    const full = String(url);
    let body = init.body;
    try { body = body === undefined ? undefined : JSON.parse(body); } catch (e) { /* not json */ }
    calls.push({method, path: full, body});
    const pathOnly = full.split('?')[0];
    const route = routes.find(r => (r.method || 'GET') === method && (r.path === full || r.path === pathOnly || (r.prefix && full.startsWith(r.prefix))));
    const status = route ? (route.status || 200) : 404;
    const data = route ? route.body : {detail: 'Not Found'};
    return {ok: status < 400, status, headers: {get: () => 'application/json'}, json: async () => JSON.parse(JSON.stringify(data)),
      text: async () => JSON.stringify(data), blob: async () => ({})};
  }

  const ctx = {
    document, console, setTimeout, clearTimeout, setInterval, clearInterval, URL, URLSearchParams, crypto: globalThis.crypto,
    encodeURIComponent, decodeURIComponent, fetch: fetchStub, sessionStorage: store(), localStorage: store(),
    navigator: {userAgent: 'node', platform: '', maxTouchPoints: 0, vibrate() {}},
    matchMedia: () => ({matches: false}), addEventListener() {}, innerWidth: 1280,
    location: {search: opts.search || '', pathname: opts.pathname || '/console', hash: '', reload() {}},
    confirm: () => (opts.confirm === undefined ? true : opts.confirm), prompt: () => null, alert() {},
    open: () => ({}), CSS: {escape: s => s},
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  const t = {
    ctx, document, calls, acts, toasts, El,
    load(file) { vm.runInContext(fs.readFileSync(path.join(STATIC, file), 'utf8'), ctx, {filename: file}); return t; },
    run(code) { return vm.runInContext(code, ctx); },
    $(sel) { return document.querySelector(sel); },
    async settle(rounds = 30) { for (let i = 0; i < rounds; i++) await new Promise(r => setTimeout(r, 0)); },
    // the console's page helpers that sys.js expects (console.html defines the real ones)
    consoleGlobals() {
      const mainEl = new El('main', {id: 'main'});
      body.appendChild(mainEl);
      const dlgBody = new El('div', {id: 'dlgBody'});
      body.appendChild(dlgBody);
      ctx.main = () => mainEl;
      ctx.dlg = new El('dialog', {id: 'dlg'});
      ctx.modal = html => { dlgBody.innerHTML = html; };
      ctx.show = v => { t.shown = v; };
      ctx.act = (label, fn, cls) => { const i = acts.push({label, fn, cls: cls || ''}) - 1; return `<button class="sm ${cls || ''}" data-act="${i}">${ctx.W.esc(label)}</button>`; };
      return mainEl;
    },
    actsSince(mark) { return acts.slice(mark); },
  };
  return t;
}

module.exports = {page, STATIC};
