/**
 * One app, several doors. The public site and the login page offer the same entrances;
 * after sign-in the chosen door opens if this account may use it, else the role's home.
 */
import { BarChart3, Boxes, LayoutGrid, ListChecks, Smartphone } from 'lucide-react';
import { NAV_ITEMS } from '../router/index.jsx';
import { canSee } from './navLayout.js';

export const ENTRANCES = [
  { id: 'worker', ar: ["الموظفون", "الحضور · مهامي · قسائم الأجور"], icon: Smartphone, path: '/', key: null,
    zh: ['工人', '打卡 · 我的任务 · 工资单'], de: ['Mitarbeiter', 'Stempeln · Aufgaben · Lohn'], en: ['Workers', 'Clock in · My jobs · Payslips'] },
  { id: 'site', ar: ["إدارة الموقع", "الحضور · توزيع المهام · لوحة مباشرة"], icon: ListChecks, path: '/site-dispatch', key: 'site_dispatch',
    zh: ['现场管理', '点名 · 派工 · 实时看板'], de: ['Standortleitung', 'Anwesenheit · Einsatz · Live-Board'], en: ['Site lead', 'Roll call · Dispatch · Live board'] },
  { id: 'office', ar: ["إدارة العمليات", "الموارد البشرية · المالية · العملاء · الإدارة"], icon: LayoutGrid, path: '/apps', key: 'apps',
    zh: ['运营后台', '人事 · 财务 · 客户 · 行政'], de: ['Verwaltung', 'Personal · Finanzen · Kunden'], en: ['Back office', 'People · Finance · Clients'] },
  { id: 'client', ar: ["بوابة العملاء", "التحقق من السجلات · التقارير"], icon: BarChart3, path: '/client-bi', key: 'client_bi',
    zh: ['客户门户', '工时核验 · 作业报表'], de: ['Kundenportal', 'Nachweise · Berichte'], en: ['Client portal', 'Verification · Reports'] },
  // managers land on 仓库作业 (console / PDA per warehouse); a worker falls back to the portal (仓库扫码作业 card),
  // a client to /client-bi (进入客户门户) — the role homes, since neither may open 仓库作业
  { id: 'wms', ar: ["نظام إدارة المستودعات", "عمليات المستودع · دخول مباشر"], icon: Boxes, path: '/warehouse-ops', key: 'warehouse_ops',
    zh: ['仓储系统 WMS', '仓库作业 · 一键进入'], de: ['Lager-WMS', 'Lagerbetrieb · Direktzugang'], en: ['Warehouse WMS', 'Warehouse ops · One click'] },
];

export const entranceText = (e, lang) => e[lang] || e.en;

/** Path for the chosen entrance, or null when this account cannot use it. */
export function entrancePath(id, user) {
  const e = ENTRANCES.find(x => x.id === id);
  if (!e || !user) return null;
  if (!e.key) return e.path;
  return canSee(user, NAV_ITEMS.find(n => n.key === e.key)) ? e.path : null;
}
