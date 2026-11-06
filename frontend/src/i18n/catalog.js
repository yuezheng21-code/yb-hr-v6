import { normalizeLanguage } from './locale.js';

export const placeholders = text => [...String(text).matchAll(/\{([\w]+)\}/g)].map(m => m[1]).sort();
export function validTranslation(source, target) {
  return typeof target === 'string' && target.trim().length > 0
    && JSON.stringify(placeholders(source)) === JSON.stringify(placeholders(target));
}
export function buildDictionary(catalog, language) {
  const lang = normalizeLanguage(language);
  return Object.fromEntries(Object.entries(catalog).flatMap(([source, entries]) =>
    validTranslation(source, entries[lang]) ? [[source, entries[lang]]] : []));
}
export function translate(source, entries, values = {}) {
  if (typeof source !== 'string') return source;
  const text = Object.hasOwn(entries, source) ? entries[source] : source;
  // Values are data, never translated or interpreted as HTML; replace each placeholder once.
  return text.replace(/\{([\w]+)\}/g, (match, key) => Object.hasOwn(values, key) ? String(values[key]) : match);
}
