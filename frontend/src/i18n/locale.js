// Display preferences never change the operating currency, calendar, timezone or API values.
export const PRIMARY_LANGUAGES = ['zh', 'de', 'en', 'ar'];
export const SUPPORTED_LANGUAGES = [...PRIMARY_LANGUAGES, 'tr', 'pl', 'hu', 'vi'];
export const LOCALES = { zh: 'zh-CN', de: 'de-DE', en: 'en-GB', ar: 'ar-EG', tr: 'tr-TR', pl: 'pl-PL', hu: 'hu-HU', vi: 'vi-VN' };
export const BUSINESS_TIMEZONE = 'Europe/Berlin';
export function normalizeLanguage(value, fallback = 'zh') {
  const code = String(value || '').toLowerCase().replace('_', '-').split('-')[0];
  return SUPPORTED_LANGUAGES.includes(code) ? code : fallback;
}
export function savedLanguage() {
  try { return normalizeLanguage(localStorage.getItem('hr7_lang')); } catch { return 'zh'; }
}
/** Has a language been chosen on this device (the picker, the sign-in page)? Otherwise the account's language is used. */
export function hasSavedLanguage() {
  try { return !!localStorage.getItem('hr7_lang'); } catch { return false; }
}
export function persistLanguage(value) {
  const lang = normalizeLanguage(value);
  try { localStorage.setItem('hr7_lang', lang); } catch { /* Private browsing may deny storage. */ }
  return lang;
}
let activeLanguage = savedLanguage();
export const currentLanguage = () => activeLanguage;
export const activateLanguage = value => (activeLanguage = normalizeLanguage(value));
export const direction = lang => normalizeLanguage(lang) === 'ar' ? 'rtl' : 'ltr';
export function formatNumber(value, lang = currentLanguage(), options = {}) {
  if (value == null || value === '' || !Number.isFinite(Number(value))) return '—';
  return new Intl.NumberFormat(LOCALES[normalizeLanguage(lang)], options).format(Number(value));
}
export const formatMoney = (value, lang, currency = 'EUR') => formatNumber(value, lang, { style: 'currency', currency });
export function formatDate(value, lang = currentLanguage(), options = {}) {
  if (!value) return '—';
  // Calendar dates are not instants: render at UTC noon without a day shift.
  const dateOnly = /^\d{4}-\d{2}-\d{2}$/.test(String(value));
  const date = new Date(dateOnly ? `${value}T12:00:00Z` : value);
  if (Number.isNaN(date.getTime())) return '—';
  return new Intl.DateTimeFormat(LOCALES[normalizeLanguage(lang)], {
    dateStyle: 'medium', ...options, calendar: 'gregory', timeZone: dateOnly ? 'UTC' : BUSINESS_TIMEZONE,
  }).format(date);
}
export const formatDateTime = (value, lang) => formatDate(value, lang, { dateStyle: 'short', timeStyle: 'short' });
// API/form dates stay ISO, including around Berlin midnight and DST transitions.
export function businessToday(now = new Date()) {
  const parts = new Intl.DateTimeFormat('en-GB', { timeZone: BUSINESS_TIMEZONE, year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(now);
  const get = type => parts.find(p => p.type === type).value;
  return `${get('year')}-${get('month')}-${get('day')}`;
}
