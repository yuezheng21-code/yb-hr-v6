// 标签页 (F-40, owner 2026-11-18): which tab a page opens in, closing, the limit, and what is kept for the next visit.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import {
  HOME_PATH, MAX_TABS, closeAll, closeOthers, closeRight, closeTab, duplicateTab, hrefOf, parseTabs, refreshTab, resolveTab,
  serializeTabs, setTitle, tabKeyOf, upsertTab,
} from '../src/services/pageTabs.js';

const loc = (pathname, search = '') => ({ pathname, search, hash: '', key: pathname + search });
const open = (...paths) => paths.reduce((tabs, p, i) => upsertTab(tabs, loc(...[].concat(p)), { now: i + 1 }), []);

test('a page is one tab whatever its query; a personnel record is a tab of its own', () => {
  assert.equal(tabKeyOf('/employees'), '/employees');
  assert.equal(tabKeyOf('/employees/12'), '/employees/12');
  assert.equal(tabKeyOf('/inbox'), '/inbox');
  assert.equal(tabKeyOf('/'), '/');
  assert.equal(tabKeyOf('/tickets/7'), '/tickets', 'only listed pages open records as tabs');
  const tabs = open('/inbox', ['/inbox', '?open=3'], '/employees', '/employees/12', '/employees/15');
  assert.deepEqual(tabs.map(t => t.key), [HOME_PATH, '/inbox', '/employees', '/employees/12', '/employees/15']);
  assert.equal(hrefOf(tabs[1]), '/inbox?open=3', 'the tab follows the page it shows');
});

test('应用中心 is pinned first and cannot be closed', () => {
  const tabs = open('/employees', '/apps', '/inbox');
  assert.equal(tabs[0].key, HOME_PATH);
  assert.equal(tabs.filter(t => t.key === HOME_PATH).length, 1);
  assert.equal(closeTab(tabs, HOME_PATH, HOME_PATH).tabs, tabs);
  assert.deepEqual(closeAll(tabs).map(t => t.key), [HOME_PATH]);
});

test('closing the tab on screen shows the one in its place; a record\'s 返回 shows its list as it was left', () => {
  const tabs = open(['/employees', '?status=left'], '/employees/12', '/inbox');
  let r = closeTab(tabs, '/employees/12', '/employees/12');
  assert.equal(r.go.key, '/inbox', 'the tab to its right');
  r = closeTab(tabs, '/inbox', '/inbox');
  assert.equal(r.go.key, '/employees/12', 'the last tab: the one to its left');
  r = closeTab(tabs, '/employees/12', '/employees/12', '/employees');
  assert.equal(hrefOf(r.go), '/employees?status=left', 'the list keeps its filter');
  assert.equal(closeTab(open('/employees/12'), '/employees/12', '/employees/12', '/employees').go, '/employees', 'no list tab: the list');
  r = closeTab(tabs, '/inbox', '/employees/12');
  assert.equal(r.go, null, 'a background tab closes without moving');
  assert.deepEqual(r.tabs.map(t => t.key), [HOME_PATH, '/employees', '/employees/12']);
  assert.deepEqual(closeOthers(tabs, '/employees/12').map(t => t.key), [HOME_PATH, '/employees/12']);
  assert.deepEqual(closeRight(tabs, '/employees').map(t => t.key), [HOME_PATH, '/employees']);
});

test('a page can be open in several tabs; a link from elsewhere does not overwrite the one in use', () => {
  const at = (pathname, search = '', state = null) => ({ ...loc(pathname, search), state });
  let tabs = open('/inbox', '/clock-corrections');
  const mounted = () => true;
  // the page on screen navigating within itself stays in its tab
  assert.equal(resolveTab(tabs, at('/clock-corrections', '?case=5'), '/clock-corrections', mounted), '/clock-corrections');
  // from 待办 to a particular case while the page is open (and in use) for something else: a tab of its own
  assert.equal(resolveTab(tabs, at('/clock-corrections', '?case=5'), '/inbox', mounted), '/clock-corrections~2');
  // ... unless that tab was never shown in this visit (restored from the last one): it is used
  assert.equal(resolveTab(tabs, at('/clock-corrections', '?case=5'), '/inbox', () => false), '/clock-corrections');
  // the bare page (a button) → the tab showing the bare page, else the page's most recently used tab
  tabs = upsertTab(tabs, loc('/clock-corrections', '?case=5'), { key: '/clock-corrections~2', now: 9 });
  assert.equal(resolveTab(tabs, at('/clock-corrections'), '/inbox', mounted), '/clock-corrections');
  const filtered = upsertTab(tabs, loc('/clock-corrections', '?status=open'), { key: '/clock-corrections', now: 3 });
  assert.equal(resolveTab(filtered, at('/clock-corrections'), '/inbox', mounted), '/clock-corrections~2');
  assert.equal(resolveTab(tabs, at('/clock-corrections', '?case=5'), '/inbox', mounted), '/clock-corrections~2', 'already shown there');
  assert.equal(resolveTab(tabs, at('/clock-corrections', '', { ptab: '/clock-corrections' }), '/inbox', mounted), '/clock-corrections', 'a tab click names its tab');
  assert.equal(resolveTab(tabs, at('/timesheets'), '/inbox', mounted), '/timesheets', 'a page not open yet');
  // 再开一个: one more tab of the page, right after it
  const copy = duplicateTab(tabs, '/inbox');
  assert.equal(copy.key, '/inbox~2');
  assert.deepEqual(copy.tabs.map(t => t.key), [HOME_PATH, '/inbox', '/inbox~2', '/clock-corrections', '/clock-corrections~2']);
  // closing a record goes to the list's most recently used tab
  const two = upsertTab(upsertTab(open(['/employees', '?a=1'], '/employees/7'), loc('/employees', '?b=2'), { key: '/employees~2', now: 50 }),
    loc('/employees/7'), { now: 60 });
  assert.equal(closeTab(two, '/employees/7', '/employees/7', '/employees').go.key, '/employees~2');
  // several tabs of a page come back on the next visit
  assert.deepEqual(parseTabs(serializeTabs(copy.tabs)).map(t => t.key), copy.tabs.map(t => t.key));
  assert.deepEqual(parseTabs(JSON.stringify([{ key: '/inbox~x', path: '/inbox' }, { key: '/other~2', path: '/inbox' }])).map(t => t.key),
    [HOME_PATH, '/inbox'], 'a broken instance key falls back to the page');
});

test(`past ${MAX_TABS} tabs the least recently used one goes, never the page just opened or 应用中心`, () => {
  const paths = Array.from({ length: MAX_TABS + 3 }, (_, i) => `/employees/${i + 1}`);
  let tabs = open('/inbox', ...paths);
  assert.equal(tabs.length, MAX_TABS);
  assert.equal(tabs[0].key, HOME_PATH);
  assert.equal(tabs.at(-1).key, `/employees/${MAX_TABS + 3}`);
  assert.ok(!tabs.some(t => t.key === '/inbox'), 'the oldest went first');
  tabs = upsertTab(tabs, loc('/employees/5'), { now: 100 });       // used again: kept
  tabs = upsertTab(tabs, loc('/messages'), { now: 101 });
  assert.ok(tabs.some(t => t.key === '/employees/5'));
});

test('the background tab keeps the very location object it was left at (its page is not rendered again)', () => {
  const first = loc('/employees', '?q=a');
  const tabs = upsertTab(upsertTab([], first, { now: 1 }), loc('/inbox'), { now: 2 });
  assert.equal(tabs.find(t => t.key === '/employees').loc, first);
});

test('titles, reload and what is kept for the next visit', () => {
  let tabs = open(['/employees', '?new=1'], '/employees/12');
  tabs = setTitle(tabs, '/employees/12', '张三');
  assert.equal(tabs.find(t => t.key === '/employees/12').title, '张三');
  assert.equal(setTitle(tabs, '/employees/12', '张三'), tabs, 'no change, same list');
  tabs = refreshTab(tabs, '/employees/12');
  assert.equal(tabs.find(t => t.key === '/employees/12').nonce, 1);
  const saved = serializeTabs(tabs);
  assert.ok(!saved.includes('new=1'), 'a one-off query action is not kept');
  const back = parseTabs(saved, path => path !== '/employees');
  assert.deepEqual(back.map(t => [t.key, t.title]), [[HOME_PATH, ''], ['/employees/12', '张三']]);
  assert.deepEqual(parseTabs('{broken').map(t => t.key), [HOME_PATH]);
  assert.deepEqual(parseTabs(JSON.stringify([{ path: 'javascript:alert(1)' }, { path: '/inbox?x=1' }, { path: '/inbox' }, { path: '/inbox' }])).map(t => t.key),
    [HOME_PATH, '/inbox'], 'only clean page paths, once each');
});

test('pages that poll only poll on screen (usePolling instead of a bare interval)', () => {
  for (const page of ['Dashboard', 'ExecutiveDashboard', 'Inbox', 'IssueMonitor', 'LiveBoard', 'SiteDispatch', 'WarehouseOps']) {
    const src = fs.readFileSync(new URL(`../src/pages/${page}.jsx`, import.meta.url), 'utf8');
    assert.match(src, /usePolling\(/, page);
    assert.doesNotMatch(src, /setInterval\((load|refresh),/, page);
  }
});

test('tabs on every office screen, phones too; not in print; 返回 only on a record', () => {
  const css = fs.readFileSync(new URL('../src/styles/theme.css', import.meta.url), 'utf8');
  assert.doesNotMatch(css, /\.ptabs \{ display: none; \}/);
  assert.match(css, /\.sidebar, \.mob-hdr, \.hdr, \.ptabs,/);
  const app = fs.readFileSync(new URL('../src/App.jsx', import.meta.url), 'utf8');
  assert.match(app, /const tabsOn = !!user && !\['client', 'worker'\]\.includes\(user\.role\);/);
  const header = fs.readFileSync(new URL('../src/components/layout/Header.jsx', import.meta.url), 'utf8');
  assert.match(header, /const showBack = !atHomeOf\(location\.pathname\) && \(!tabs\.enabled \|\| location\.pathname\.split\('\/'\)\.filter\(Boolean\)\.length > 1\);/);
});
