/**
 * Menu model shared by the sidebar and the app center.
 * Admin sees every module ("god view") and arranges groups/order for everyone;
 * other roles see the same layout filtered by their role and permissions.
 */
import { useEffect, useState } from 'react';
import { api } from './api.js';
import { NAV_ITEMS } from '../router/index.jsx';
import { hasPermission } from './permissions.js';
import { getUser } from './auth.js';

const NAV_PERMISSION = { employees: 'employees.read', org_chart: 'employees.read', hr_management: 'hr.roster.read', personnel_changes: 'changes.read', templates: 'personnel.read' };
export const GROUP_COLORS = ['#2563eb', '#ea580c', '#7c3aed', '#059669', '#64748b', '#db2777', '#0891b2', '#ca8a04'];
const ITEM_BY_KEY = Object.fromEntries(NAV_ITEMS.filter(n => n.key).map(n => [n.key, n]));

export function defaultLayout() {
  const groups = [];
  for (const n of NAV_ITEMS) {
    if (n.group) groups.push({ group: n.group, items: [] });
    else if (n.key && groups.length) groups[groups.length - 1].items.push(n.key);
  }
  return groups;
}

// Saved layout + modules added later (appended to their default group), unknown keys dropped.
export function normalizeLayout(saved) {
  const base = defaultLayout();
  if (!Array.isArray(saved) || !saved.length) return base;
  const groups = saved.map(g => ({ group: g.group, items: (g.items || []).filter(k => ITEM_BY_KEY[k]) }));
  const placed = new Set(groups.flatMap(g => g.items));
  for (const g of base) {
    for (const key of g.items) {
      if (placed.has(key)) continue;
      let target = groups.find(x => x.group === g.group);
      if (!target) { target = { group: g.group, items: [] }; groups.push(target); }
      target.items.push(key);
    }
  }
  return groups;
}

export function canSee(user, item) {
  if (!user || !item) return false;
  if (user.role === 'admin') return true;
  return (!item.roles || item.roles.includes(user.role))
    && (item.key !== 'permission_delegation' || user.can_delegate_permissions)
    && (!user.permissions || !NAV_PERMISSION[item.key] || hasPermission(user, NAV_PERMISSION[item.key]));
}

// [{ group, items: [navItem] }] for this user, empty groups removed.
export function buildMenu(user, layout) {
  return normalizeLayout(layout)
    .map(g => ({ group: g.group, items: g.items.map(k => ITEM_BY_KEY[k]).filter(item => canSee(user, item)) }))
    .filter(g => g.items.length);
}

let cache = null;
const listeners = new Set();
function publish(layout) { cache = { layout }; listeners.forEach(fn => fn(layout)); }

export function useNavLayout(token) {
  const [layout, setLayout] = useState(cache?.layout ?? null);
  useEffect(() => {
    listeners.add(setLayout);
    // a client account may only call the client dashboard API (backend CLIENT_ALLOWED_PREFIXES: this would be a 403
    // on every page); it only ever sees its own entries, so the built-in layout is enough
    if (!cache && token && getUser()?.role !== 'client') api('/api/v1/admin/nav-layout', { token }).then(d => publish(d.layout)).catch(() => {});
    return () => listeners.delete(setLayout);
  }, [token]);
  return layout;
}

export async function saveNavLayout(token, layout) {
  const d = await api('/api/v1/admin/nav-layout', { method: 'PUT', token, body: { layout } });
  publish(d.layout);
  return d.layout;
}
