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
const ONLY_SPACE = /^\s*$/;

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

function lookupWhole(t) {
  if (dict[t]) return dict[t];
  const [key, nums] = templated(t);
  const hit = dict[key];
  if (hit) return hit.replace(/\{(\d+)\}/g, (_, i) => nums[Number(i)] ?? '');
  return null;
}

function lookup(text) {
  const t = text.trim();
  if (!t || !CJK.test(t) || !dict) return null;
  const whole = lookupWhole(t);
  if (whole) return whole;
  // "Label · code · code": translate the Chinese parts, keep codes and names as they are.
  if (t.includes(' · ')) {
    const parts = t.split(' · ');
    const out = parts.map(p => (CJK.test(p) ? lookupWhole(p.trim()) : null));
    // Names and other data stay as they are; at least one part must be interface text.
    if (out.some(Boolean)) return parts.map((p, i) => out[i] || p).join(' · ');
  }
  // "Label：value" where the value is data: translate the label only.
  const m = t.match(/^([^：]{1,40})：(.+)$/s);
  if (m && !CJK.test(m[2])) {
    const label = lookupWhole(m[1].trim() + '：') || lookupWhole(m[1].trim());
    if (label) return `${label.replace(/[:：]\s*$/, '')}: ${m[2]}`;
  }
  return null;
}

// Full-width punctuation that sits in a text node of its own between translated parts ("）", "：").
const FULL_WIDTH = { '（': ' (', '）': ')', '：': ': ', '，': ', ', '；': '; ', '。': '. ', '、': ', ' };
const ONLY_FULL_WIDTH = /^[\s（）：，；。、]+$/;

/** Translate one message for a native dialog (confirm / prompt / alert): whole text, else line by line. */
export function translateMessage(message) {
  if (typeof message !== 'string' || !dict || !CJK.test(message)) return message;
  const whole = lookup(message);
  if (whole) return whole;
  return message.split('\n').map(line => lookup(line) || line).join('\n');
}

function patchDialogs() {
  if (typeof window === 'undefined') return;
  for (const name of ['confirm', 'prompt', 'alert']) {
    const original = window[name];
    if (typeof original !== 'function' || original.uiTranslated) continue;
    const translated = function translatedDialog(message, ...rest) { return original.call(window, translateMessage(message), ...rest); };
    translated.uiTranslated = true;
    window[name] = translated;
  }
}


function translateText(node) {
  const src = original.get(node) ?? node.nodeValue;
  if (ONLY_FULL_WIDTH.test(src) && !ONLY_SPACE.test(src)) {
    const out = src.replace(/[（）：，；。、]/g, c => FULL_WIDTH[c]);
    if (!original.has(node)) original.set(node, src);
    applied.set(node, out);
    if (node.nodeValue !== out) node.nodeValue = out;
    return;
  }
  if (!CJK.test(src)) return;
  const lead = src.match(/^\s*/)[0], trail = src.match(/\s*$/)[0];
  let tr = lookup(src);
  if (!tr) return;
  // Chinese needs no space after full-width punctuation; the translation does when another text node follows.
  if (/[：。；！？，]\s*$/.test(src) && /[:.;!?,]$/.test(tr) && !trail) tr += ' ';
  if (/^\s*（/.test(src) && /^\(/.test(tr) && !lead) tr = ' ' + tr;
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
// A textarea's value is the user's text and stays as it is, but its placeholder / title is interface text.
function attributesOnly(el) { return el?.tagName === 'TEXTAREA' && !(typeof el.closest === 'function' && el.closest(SKIP_SEL)); }

function walk(root) {
  if (!root) return;
  if (root.nodeType === Node.TEXT_NODE) { if (!skip(root.parentElement)) translateText(root); return; }
  if (root.nodeType === Node.ELEMENT_NODE && attributesOnly(root)) { translateAttrs(root); return; }
  if (root.nodeType !== Node.ELEMENT_NODE || skip(root)) return;
  translateAttrs(root);
  const it = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT, {
    acceptNode: n => n.nodeType === Node.ELEMENT_NODE
      ? (attributesOnly(n) ? (translateAttrs(n), NodeFilter.FILTER_REJECT) : skip(n) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT)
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
          if (m.target.nodeType === 1 && (attributesOnly(m.target) || !skip(m.target))) translateAttrs(m.target);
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
  patchDialogs();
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
