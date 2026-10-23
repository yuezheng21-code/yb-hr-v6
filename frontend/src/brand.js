export const BRAND_MOTTOS = {
  zh: '神赐无疆福，益济有缘人。',
  de: 'Segen kennt keine Grenzen; Güte findet ihren Weg zu den Menschen.',
  en: 'A blessing has no bounds; its measure is the good it brings.',
  ar: 'بركةٌ بلا حدود، وخيرٌ يبلغ أهله.',
};
export const BRAND_SYSTEM_NAMES = {
  zh: '仓储运营与人力服务平台',
  de: 'Lagerbetrieb & Personallösungen',
  en: 'Warehouse Operations & Workforce Solutions',
  ar: 'إدارة المستودعات وحلول القوى العاملة',
};
function locale(language) {
  const key = String(language || 'zh').toLowerCase().split('-')[0];
  return BRAND_MOTTOS[key] ? key : 'en';
}
export function brandMotto(language) { return BRAND_MOTTOS[locale(language)]; }
export function brandSystemName(language) { return BRAND_SYSTEM_NAMES[locale(language)]; }
