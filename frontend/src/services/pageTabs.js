// 标签页 (owner, 2026-11-18: 「打开多个小窗口还能单独关闭…可以多开工作，不用来回退回」; 「普及到整个系统…多线操作而且互不干扰」).
// Every page opens in a tab of its own; a personnel record opens a tab of its own; a page can be open in several tabs
// (instances: '/timesheets', '/timesheets~2'), each kept as it was left. 应用中心 is pinned. Pure functions here
// (tested in scripts/test-page-tabs.mjs); App.jsx renders the tabs.

export const HOME_PATH = '/apps';
export const MAX_TABS = 12;
// Pages whose records open as tabs of their own (/employees/12); every other page is one tab whatever its query.
export const DETAIL_PAGES = ['/employees'];

const segments = pathname => String(pathname || '/').split('/').filter(Boolean);

/** The page a path belongs to: '/employees?status=left' → '/employees'; '/employees/12' → '/employees/12'. */
export function tabKeyOf(pathname) {
  const parts = segments(pathname);
  if (!parts.length) return '/';
  const top = '/' + parts[0];
  return parts.length === 2 && DETAIL_PAGES.includes(top) ? `${top}/${parts[1]}` : top;
}

/** The page of a tab key ('/timesheets~2' → '/timesheets') and its instance number (1 for the first). */
export const baseOf = key => String(key || '').split('~')[0];
export const instanceOf = key => Number(String(key || '').split('~')[1] || 1);
export const isDetailKey = key => segments(baseOf(key)).length > 1;
export const parentOf = key => '/' + (segments(baseOf(key))[0] || '');
export const hrefOf = tab => tab.path + (tab.search || '');

/** The pinned home tab first, every other tab once. */
function withHome(tabs) {
  const home = tabs.find(t => t.key === HOME_PATH) || { key: HOME_PATH, path: HOME_PATH, search: '', title: '', used: 0 };
  return [home, ...tabs.filter(t => t.key !== HOME_PATH)];
}

/** A free key for one more tab of this page. */
export function newInstanceKey(tabs, base) {
  if (!tabs.some(t => t.key === base)) return base;
  for (let n = 2; n < 100; n += 1) if (!tabs.some(t => t.key === `${base}~${n}`)) return `${base}~${n}`;
  return `${base}~${Date.now()}`;
}

/** Which tab a location is shown in.
 *  - a navigation that names its tab (location.state.ptab: a tab click, the menu, 再开一个) → that tab;
 *  - the page on screen navigating within itself (its own filters, a record in it) → the same tab;
 *  - from another tab to a page already open: the tab already showing exactly this; a link to a particular item (a
 *    query) of a page whose open tab is in use for something else → a new tab of that page, so the work there is not
 *    overwritten; else the page's most recently used tab;
 *  - a page not open yet → its first tab. */
export function resolveTab(tabs, loc, prevKey, isMounted = () => true) {
  const named = loc.state?.ptab;
  const base = tabKeyOf(loc.pathname);
  if (named && baseOf(named) === base && tabs.some(t => t.key === named)) return named;
  if (prevKey && baseOf(prevKey) === base) return prevKey;
  const open = tabs.filter(t => baseOf(t.key) === base).sort((a, b) => (b.used || 0) - (a.used || 0));
  if (!open.length) return named && baseOf(named) === base ? named : base;
  const search = loc.search || '';
  const exact = open.find(t => t.path === loc.pathname && (t.search || '') === search);
  if (exact) return exact.key;
  if (search && isMounted(open[0].key)) return newInstanceKey(tabs, base);
  return open[0].key;
}

/** Put a location on a tab (`key`, default: the page's first tab), updated in place or added at the end. Past `max`
 *  tabs the least recently used one other than this and the home tab is closed. `loc` is kept as given (App passes the
 *  router's location object, so a page left in a background tab sees the very same location again). */
export function upsertTab(tabs, loc, { key = tabKeyOf(loc.pathname), now = 0, max = MAX_TABS } = {}) {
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
    const oldest = closable.reduce((a, b) => ((b.used || 0) < (a.used || 0) ? b : a));
    next = next.filter(t => t !== oldest);
  }
  return next;
}

/** One more tab of the page of `key`, right after it, at the same place (not mounted until shown). */
export function duplicateTab(tabs, key) {
  const i = tabs.findIndex(t => t.key === key);
  if (i < 0) return { tabs, key: null };
  const source = tabs[i];
  const copy = { key: newInstanceKey(tabs, baseOf(key)), path: source.path, search: source.search || '', title: source.title || '', used: 0 };
  return { tabs: [...tabs.slice(0, i + 1), copy, ...tabs.slice(i + 1)], key: copy.key };
}

/** Close one tab. Closing the tab on screen moves to `goTo` if given (a record's 返回 goes to its list, as that list was
 *  left), else to the tab now in its place (the one to its right, or to its left). The home tab is never closed. */
export function closeTab(tabs, key, activeKey, goTo = null) {
  const i = tabs.findIndex(t => t.key === key);
  if (key === HOME_PATH || i < 0) return { tabs, go: null };
  const next = tabs.filter(t => t.key !== key);
  if (key !== activeKey) return { tabs: next, go: null };
  if (goTo) {
    const target = next.filter(t => baseOf(t.key) === tabKeyOf(goTo)).sort((a, b) => (b.used || 0) - (a.used || 0))[0];
    return { tabs: next, go: target || goTo };
  }
  const neighbour = next[i] || next[i - 1];
  return { tabs: next, go: neighbour || HOME_PATH };
}

export function closeOthers(tabs, keepKey) {
  return withHome(tabs.filter(t => t.key === keepKey));
}

export function closeRight(tabs, key) {
  const i = tabs.findIndex(t => t.key === key);
  return i < 0 ? tabs : tabs.slice(0, i + 1);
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
  return JSON.stringify(tabs.filter(t => t.key !== HOME_PATH).map(t => ({ key: t.key, path: baseOf(t.key), title: t.title || '' })));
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
    const base = tabKeyOf(path);
    const key = typeof item.key === 'string' && /^~\d{1,2}$/.test(item.key.slice(base.length)) && item.key.startsWith(base) ? item.key : base;
    if (base !== path || key === HOME_PATH || seen.has(key) || !allowed(base)) continue;
    seen.add(key);
    tabs.push({ key, path: base, search: '', title: typeof item.title === 'string' ? item.title.slice(0, 60) : '', used: 0 });
  }
  return withHome(tabs).slice(0, max);
}
