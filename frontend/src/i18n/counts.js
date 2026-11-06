import { normalizeLanguage, currentLanguage, formatNumber, LOCALES } from './locale.js';
// Arabic has six cardinal forms. Keep phrases complete so zero/one/two remain natural.
const FORMS = {
 apps: {
  zh:{other:'{count} 项'},de:{one:'{count} Anwendung',other:'{count} Anwendungen'},en:{one:'{count} app',other:'{count} apps'},
  ar:{zero:'لا توجد تطبيقات',one:'تطبيق واحد',two:'تطبيقان',few:'{count} تطبيقات',many:'{count} تطبيقاً',other:'{count} تطبيق'},
 },
 badges: {
  zh:{other:'{count} 张工牌'},de:{one:'{count} Ausweis',other:'{count} Ausweise'},en:{one:'{count} badge',other:'{count} badges'},
  ar:{zero:'لا توجد بطاقات',one:'بطاقة واحدة',two:'بطاقتان',few:'{count} بطاقات',many:'{count} بطاقةً',other:'{count} بطاقة'},
 },
};
export function formatCount(count, unit, language = currentLanguage()) {
 const lang = normalizeLanguage(language);
 const forms = FORMS[unit]?.[lang] || FORMS[unit]?.en;
 if (!forms || !Number.isFinite(Number(count))) return '—';
 const category = new Intl.PluralRules(LOCALES[lang]).select(Number(count));
 return (forms[category] || forms.other).replace('{count}',formatNumber(count,lang));
}
