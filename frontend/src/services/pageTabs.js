// 标签页 (owner, 2026-11-18: 「打开多个小窗口还能单独关闭…可以多开工作，不用来回退回」).
// Every page opens in a tab of its own under the header; a personnel record opens a tab of its own too, so the roster
// stays as it was (filters, scroll) while several records are open. Switching tabs keeps each page as it was left;
// 应用中心 is pinned. Pure functions here (tested in scripts/test-page-tabs.mjs); App.jsx renders the tabs.

export const HOME_PATH = '/apps';
export const MAX_TABS = 12;
// Pages whose records open as tabs of their own (/employees/12); every other page is one tab whatever its query.
export const DETAIL_PAGES = ['/employees'];

const segments = pathname => String(pathname || '/').split('/').filter(Boolean);

/** The tab a path belongs to: '/employees?status=left' → '/employees'; '/employees/12' → '/employees/12'. */
export function tabKeyOf(pathname) {
  const parts = segments(pathname);
  if (!parts.length) return '/';
  const top = '/' + parts[0];
  return parts.length === 2 && DETAIL_PAGES.includes(top) ? `${top}/${parts[1]}` : top;
}

export const isDetailKey = key => segments(key).length > 1;
export const parentOf = key => '/' + (segments(key)[0] || '');
export const hrefOf = tab => tab.path + (tab.search || '');

/** The pinned home tab first, every other tab once. */
function withHome(tabs) {
  const home = tabs.find(t => t.key === HOME_PATH) || { key: HOME_PATH, path: HOME_PATH, search: '', title: '', used: 0 };
  return [home, ...tabs.filter(t => t.key !== HOME_PATH)];
}

/** Put a location on its tab (updated in place, or a new tab at the end). Past `max` tabs the least recently used
 *  one other than this and the home tab is closed. `loc` is kept as given (App passes the router's location object, so
 *  a page left in a background tab sees the very same location again). */
export function upsertTab(tabs, loc, { now = 0, max = MAX_TABS } = {}) {
  const key = tabKeyOf(loc.pathname);
  const search = loc.search || '';
  let found = false;
  let next = tabs.map(t => {
    if (t.key !== key) return t;
    found = true;
    return { ...t, path: loc.pathname, search, loc, used: now };
  });
  if (!found) next = [...next, { key, path: loc.pathname, search, loc, title: '', used: now }];
  next = withHome(next);
  while (next.length > max) {
    const closable = next.filter(t => t.key !== key && t.key !== HOME_PATH);
    if (!closable.length) break;
    const oldest = closable.reduce((a, b) => (b.used < a.used ? b : a));
    next = next.filter(t => t !== oldest);
  }
  return next;
}

/** Close one tab. Closing the tab on screen moves to `goTo` if given (a record's 返回 goes to its list), else to the
 *  tab now in its place (the one to its right, or to its left). The home tab is never closed. */
export function closeTab(tabs, key, activeKey, goTo = null) {
  const i = tabs.findIndex(t => t.key === key);
  if (key === HOME_PATH || i < 0) return { tabs, go: null };
  const next = tabs.filter(t => t.key !== key);
  if (key !== activeKey) return { tabs: next, go: null };
  if (goTo) {
    const target = next.find(t => t.key === tabKeyOf(goTo));
    return { tabs: next, go: target ? hrefOf(target) : goTo };
  }
  const neighbour = next[i] || next[i - 1];
  return { tabs: next, go: neighbour ? hrefOf(neighbour) : HOME_PATH };
}

export function closeOthers(tabs, activeKey) {
  return withHome(tabs.filter(t => t.key === activeKey));
}

export function closeAll(tabs) {
  return withHome(tabs.filter(t => t.key === HOME_PATH));
}

export function setTitle(tabs, key, title) {
  const value = String(title || '').slice(0, 60);
  return tabs.some(t => t.key === key && t.title !== value) ? tabs.map(t => (t.key === key ? { ...t, title: value } : t)) : tabs;
}

export function refreshTab(tabs, key) {
  return tabs.map(t => (t.key === key ? { ...t, nonce: (t.nonce || 0) + 1 } : t));
}

export const storageKey = user => `yb_page_tabs_v1:${user?.id ?? user?.username ?? ''}`;

/** What is kept for the next visit: the page of every tab and the name on a record's tab. Not the query: it can carry
 *  a one-off action (?new=1, ?open=…) that must not run again when the tab comes back. */
export function serializeTabs(tabs) {
  return JSON.stringify(tabs.filter(t => t.key !== HOME_PATH).map(t => ({ path: t.key, title: t.title || '' })));
}

/** Tabs from storage: unknown or no longer allowed pages are left out (`allowed(path)`); they open only when clicked. */
export function parseTabs(raw, allowed = () => true, max = MAX_TABS) {
  let list = [];
  try { list = JSON.parse(raw || '[]'); } catch { list = []; }
  if (!Array.isArray(list)) list = [];
  const seen = new Set();
  const tabs = [];
  for (const item of list) {
    const path = typeof item?.path === 'string' ? item.path : '';
    if (!/^\/[A-Za-z0-9_\-/]*$/.test(path) || path.length > 200) continue;
    const key = tabKeyOf(path);
    if (key !== path || key === HOME_PATH || seen.has(key) || !allowed(key)) continue;
    seen.add(key);
    tabs.push({ key, path: key, search: '', title: typeof item.title === 'string' ? item.title.slice(0, 60) : '', used: 0 });
  }
  return withHome(tabs).slice(0, max);
}
