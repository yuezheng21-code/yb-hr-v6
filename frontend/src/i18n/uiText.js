import core from './ui-core.json';
import automation from './ui-automation.json';
import domain from './ui-domain.json';
import verifications from './ui-verifications.json';
import operationsOverview from './ui-operations-overview.json';
import firstAttendance from './ui-first-attendance.json';
import clockCorrections from './ui-clock-corrections.json';
import staff from './ui-staff.json';
import office from './ui-office.json';
import { buildDictionary, translate } from './catalog.js';
import { currentLanguage, normalizeLanguage } from './locale.js';

// later files win per language: an entry of the office pages (German only) must not take the English / Arabic of the same text from an earlier file
const mergeCatalogs = (...catalogs) => catalogs.reduce((all, catalog) => { for (const [source, entry] of Object.entries(catalog)) all[source] = { ...all[source], ...entry }; return all; }, {});
export const UI_CATALOG = mergeCatalogs(core, domain, verifications, operationsOverview, firstAttendance, automation, clockCorrections, staff, office);
const dictionaries = Object.create(null);
export const bundledDictionary = lang => {
  const normalized = normalizeLanguage(lang);
  if (!Object.hasOwn(dictionaries, normalized)) {
    dictionaries[normalized] = buildDictionary(UI_CATALOG, normalized);
  }
  return dictionaries[normalized];
};
export function uiText(source, lang = currentLanguage(), values = {}) {
  const dictionary = bundledDictionary(lang);
  if (typeof source !== 'string' || Object.hasOwn(dictionary, source)) return translate(source, dictionary, values);
  // Legacy server messages may include numeric retry durations. Match a whole known template only.
  let i = 0;
  const numeric = {};
  const key = source.replace(/\d+(?:[.,]\d+)?/g, value => { numeric[i] = value; return `{${i++}}`; });
  return Object.hasOwn(dictionary, key) ? translate(key, dictionary, { ...numeric, ...values }) : translate(source, dictionary, values);
}
const ROLES = { admin: '管理员', hr: '人事', fin: '财务', mgr: '运营经理', wh: '驻仓经理', sup: '供应商', worker: '员工', client: '客户门户', chair: '董事长', ceo: 'CEO', operations_director: '运营总监', regional_manager: '区域经理', warehouse_manager: '驻仓经理', team_leader: '驻仓组长', office_admin: '行政' };
export const roleLabel = (role, lang) => uiText(ROLES[role] || role || '', lang);
