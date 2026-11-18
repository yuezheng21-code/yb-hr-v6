// 标签页 (F-40, owner 2026-11-18): which tab a page opens in, closing, the limit, and what is kept for the next visit.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import {
  HOME_PATH, MAX_TABS, closeAll, closeOthers, closeTab, hrefOf, parseTabs, refreshTab, serializeTabs, setTitle, tabKeyOf, upsertTab,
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
  assert.equal(r.go, '/inbox', 'the tab to its right');
  r = closeTab(tabs, '/inbox', '/inbox');
  assert.equal(r.go, '/employees/12', 'the last tab: the one to its left');
  r = closeTab(tabs, '/employees/12', '/employees/12', '/employees');
  assert.equal(r.go, '/employees?status=left', 'the list keeps its filter');
  r = closeTab(tabs, '/inbox', '/employees/12');
  assert.equal(r.go, null, 'a background tab closes without moving');
  assert.deepEqual(r.tabs.map(t => t.key), [HOME_PATH, '/employees', '/employees/12']);
  assert.deepEqual(closeOthers(tabs, '/employees/12').map(t => t.key), [HOME_PATH, '/employees/12']);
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

test('the tab bar is hidden on phones and in print', () => {
  const css = fs.readFileSync(new URL('../src/styles/theme.css', import.meta.url), 'utf8');
  assert.match(css, /@media \(max-width: 768px\) \{ \.ptabs \{ display: none; \} \}/);
  assert.match(css, /\.sidebar, \.mob-hdr, \.hdr, \.ptabs,/);
  const app = fs.readFileSync(new URL('../src/App.jsx', import.meta.url), 'utf8');
  assert.match(app, /useMedia\('\(min-width: 769px\)'\)/);
});
