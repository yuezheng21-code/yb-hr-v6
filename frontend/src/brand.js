export const BRAND_MOTTOS = {
  zh: '神赐无疆福，益济有缘人。',
  de: 'Segen ohne Grenzen – Hilfe für die Menschen, die uns begegnen.',
  en: 'A blessing has no bounds; its measure is the good it brings.',
  ar: 'بركةٌ بلا حدود، وخيرٌ يبلغ أهله.',
};
export const BRAND_SYSTEM_NAMES = {
  zh: '仓储运营与人力服务平台',
  de: 'Lagerbetrieb & Personallösungen',
  en: 'Warehouse Operations & Workforce Solutions',
  ar: 'إدارة المستودعات وحلول القوى العاملة',
};
const COMPANY_NAMES = {
  zh: '神益集团',
  de: 'Segen & Hilfe Gruppe',
  en: 'Shenyi Group',
  ar: 'مجموعة شين يي',
  hu: 'Shenyi Csoport',
  pl: 'Grupa Shenyi',
  tr: 'Shenyi Grubu',
  vi: 'Tập đoàn Shenyi',
};
const SHORT_NAMES = {
  zh: '神益集团',
  de: 'Segen & Hilfe',
  en: 'Shenyi Group',
  ar: 'شين يي',
  hu: 'Shenyi',
  pl: 'Shenyi',
  tr: 'Shenyi',
  vi: 'Shenyi',
};
function requestedLocale(language) {
  return String(language || 'zh').toLowerCase().split('-')[0];
}
export function brandLocale(language) {
  const key = requestedLocale(language);
  return BRAND_MOTTOS[key] ? key : 'en';
}
export function brandMotto(language) {
  return BRAND_MOTTOS[brandLocale(language)];
}
export function brandSystemName(language) {
  return BRAND_SYSTEM_NAMES[brandLocale(language)];
}
export function brandCompanyName(language) {
  const key = requestedLocale(language);
  return COMPANY_NAMES[key] || COMPANY_NAMES.en;
}
export function brandShortName(language) {
  const key = requestedLocale(language);
  return SHORT_NAMES[key] || SHORT_NAMES.en;
}
