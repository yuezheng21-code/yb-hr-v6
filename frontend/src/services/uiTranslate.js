/**
 * Run-time UI translation. Chinese is the source language of the interface; when another language is chosen,
 * this walks the page and replaces Chinese text with the translation from /api/v1/i18n/{lang}, then keeps doing so
 * for everything React renders later (MutationObserver). Text that is already translated (no CJK) is left alone,
 * so the i18next strings and user data in other scripts are untouched.
 *
 * Numbers are matched by template: "本月在审 3 条" ↔ dictionary key "本月在审 {0} 条".
 * Skipped: inputs' values, textareas, code, document bodies (.kb-article), assistant answers, anything with data-no-i18n.
 * Unknown text is left unchanged. Never upload rendered names, notes or business data as translation candidates.
 */
import { api } from './api.js';
import { bundledDictionary } from '../i18n/uiText.js';
import { normalizeLanguage } from '../i18n/locale.js';
import { validTranslation } from '../i18n/catalog.js';

const CJK = /[一-鿿]/;
const NUM = /\d[\d.,:/-]*/g;
const SKIP_TAGS = new Set(['SCRIPT', 'STYLE', 'TEXTAREA', 'CODE', 'PRE', 'NOSCRIPT', 'BDI']);
const SKIP_SEL = '.kb-article, .as-answer, [data-no-i18n], [contenteditable]';
const ATTRS = ['placeholder', 'title', 'aria-label'];

let lang = 'zh', dict = null, observer = null;
let generation = 0;
const original = new WeakMap();   // text node → its Chinese
const applied = new WeakMap();    // text node → the translation we wrote (to tell our own mutations from React's)
const attrOriginal = new WeakMap(); // element → { attr: Chinese }
const attrNodes = new Set();      // elements whose attributes we changed
const attrApplied = new WeakMap();

function templated(text) {
  let n = 0;
  const nums = [];
  const key = text.replace(NUM, m => { nums.push(m); return `{${n++}}`; });
  return [key, nums];
}

function lookup(text) {
  const t = text.trim();
  if (!t || !CJK.test(t) || !dict) return null;
  if (dict[t]) return dict[t];
  const [key, nums] = templated(t);
  const hit = dict[key];
  if (hit) return hit.replace(/\{(\d+)\}/g, (_, i) => nums[Number(i)] ?? '');
  return null;
}


function translateText(node) {
  const src = original.get(node) ?? node.nodeValue;
  if (!CJK.test(src)) return;
  const lead = src.match(/^\s*/)[0], trail = src.match(/\s*$/)[0];
  const tr = lookup(src);
  if (!tr) return;
  if (!original.has(node)) original.set(node, src);
  const out = lead + tr + trail;
  applied.set(node, out);
  if (node.nodeValue !== out) node.nodeValue = out;
}

function translateAttrs(el) {
  if (typeof el.getAttribute !== 'function') return;
  for (const a of ATTRS) {
    const v = el.getAttribute(a);
    const last = attrApplied.get(el) || {};
    if (v === last[a]) continue;
    const o = attrOriginal.get(el) || {};
    // React updated an attribute: forget its old source, even if the new value is empty.
    delete o[a]; delete last[a];
    attrOriginal.set(el, o); attrApplied.set(el, last);
    if (!v || !CJK.test(v)) continue;
    const tr = lookup(v);
    if (!tr) continue;
    o[a] = v; last[a] = tr; attrNodes.add(el);
    el.setAttribute(a, tr);
  }
}

function skip(el) { return !el || SKIP_TAGS.has(el.tagName) || (typeof el.closest === 'function' && el.closest(SKIP_SEL)); }

function walk(root) {
  if (!root) return;
  if (root.nodeType === Node.TEXT_NODE) { if (!skip(root.parentElement)) translateText(root); return; }
  if (root.nodeType !== Node.ELEMENT_NODE || skip(root)) return;
  translateAttrs(root);
  const it = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT, {
    acceptNode: n => n.nodeType === Node.ELEMENT_NODE ? (skip(n) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT)
      : (skip(n.parentElement) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT),
  });
  let n;
  while ((n = it.nextNode())) {
    try { if (n.nodeType === Node.TEXT_NODE) translateText(n); else translateAttrs(n); } catch { /* one odd node must not stop the page */ }
  }
}

function restore() {
  const it = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let n;
  while ((n = it.nextNode())) {
    const o = original.get(n);
    if (o != null) { if (n.nodeValue === applied.get(n)) n.nodeValue = o; applied.delete(n); original.delete(n); }
  }
  attrNodes.forEach(el => {
    const o = attrOriginal.get(el) || {};
    for (const a of Object.keys(o)) {
      if (el.getAttribute(a) === (attrApplied.get(el) || {})[a]) el.setAttribute(a, o[a]);
    }
    attrApplied.delete(el);
    attrOriginal.delete(el);
  });
  attrNodes.clear();
}

function observe() {
  if (observer) return;
  observer = new MutationObserver(muts => {
    if (!dict) return;
    for (const m of muts) {
      try {
        if (m.type === 'characterData') {
          const node = m.target;
          if (applied.get(node) === node.nodeValue) continue;      // our own write
          original.delete(node); applied.delete(node);              // React changed the text: translate the new text
          if (!skip(node.parentElement)) translateText(node);
        } else if (m.type === 'attributes') {
          if (m.target.nodeType === 1 && !skip(m.target)) translateAttrs(m.target);
        } else m.addedNodes.forEach(walk);
      } catch { /* keep observing */ }
    }
  });
  observer.observe(document.body, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ATTRS });
}

/** Switch the run-time translator to `l` (zh = off). `tk` is the session token for the API. */
export async function setUiLanguage(value, token) {
  const l = normalizeLanguage(value);
  const revision = ++generation;
  lang = l;
  // Restore synchronously, before awaiting any network request. Failed fetches cannot leave the old language.
  observer?.disconnect(); observer = null;
  dict = null; restore();
  if (l === 'zh') return;
  dict = bundledDictionary(l);
  walk(document.body); observe();
  // Public / offline UI works without a session. Only fetch approved server additions when authenticated.
  if (!token) return;
  let entries;
  try { entries = (await api(`/api/v1/i18n/${l}`, { token })).entries || {}; } catch { return; }
  if (revision !== generation || lang !== l) return;
  entries = Object.fromEntries(Object.entries(entries).filter(([src, tr]) => validTranslation(src, tr)));
  observer?.disconnect(); observer = null;
  dict = null; restore();
  // Checked-in product copy is authoritative; server dictionaries extend legacy coverage.
  dict = { ...entries, ...bundledDictionary(l) };
  walk(document.body); observe();
}

export function currentUiLanguage() { return lang; }
