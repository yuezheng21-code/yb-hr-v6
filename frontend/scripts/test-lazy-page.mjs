// Pages are fetched when first opened (services/lazyPage.js). After a release, or without a connection, a page that
// was not fetched yet cannot be opened: the error box must say so and offer a reload, and office users get the rest of
// the pages in the background so that it rarely comes to that.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import { PageLoadError, isPageLoadError, pageLoader, preloadPages } from '../src/services/lazyPage.js';

const quiet = { pause: () => Promise.resolve(), online: () => true, saveData: () => false, once: false };

test('a page that cannot be fetched is told apart from any other error', async () => {
  const gone = pageLoader(() => Promise.reject(new TypeError('Failed to fetch dynamically imported module: /assets/Timesheets-old.js')));
  await assert.rejects(gone(), error => isPageLoadError(error) && error instanceof PageLoadError
    && /Timesheets-old/.test(error.message) && error.cause instanceof TypeError);
  assert.equal(isPageLoadError(new Error('render failed')), false);
  assert.equal(isPageLoadError(null), false);
  assert.deepEqual(await pageLoader(() => Promise.resolve({ default: 'Page' }))(), { default: 'Page' });
});

test('the remaining pages are fetched one at a time and the first failure stops it', async () => {
  const seen = [];
  let active = 0, most = 0;
  const page = (name, ok = true) => async () => {
    active += 1; most = Math.max(most, active);
    await new Promise(resolve => setTimeout(resolve, 2));
    active -= 1; seen.push(name);
    if (!ok) throw new Error('gone');
  };
  assert.equal(await preloadPages({ ...quiet, pages: [page('a'), page('b'), page('c')] }), 3);
  assert.equal(most, 1);
  seen.length = 0;
  assert.equal(await preloadPages({ ...quiet, pages: [page('a'), page('b', false), page('c')] }), 1);
  assert.deepEqual(seen, ['a', 'b']);
});

test('nothing is fetched without a connection or on a data-saving device, and only once per app load', async () => {
  let calls = 0;
  const pages = [async () => { calls += 1; }];
  assert.equal(await preloadPages({ ...quiet, pages, online: () => false }), 0);
  assert.equal(await preloadPages({ ...quiet, pages, saveData: () => true }), 0);
  assert.equal(calls, 0);
  assert.equal(await preloadPages({ ...quiet, pages, once: true }), 1);
  assert.equal(await preloadPages({ ...quiet, pages, once: true }), 0);
  assert.equal(calls, 1);
});

test('every page goes through the loader, office screens preload, and the error box offers a reload', () => {
  const read = path => fs.readFileSync(new URL(path, import.meta.url), 'utf8');
  const app = read('../src/App.jsx');
  assert.equal(/\blazy\(/.test(app), false, 'a page declared with React.lazy directly would fail without the reload offer');
  assert.ok((app.match(/= lazyPage\(\(\) => import\(/g) || []).length >= 50);
  assert.match(app, /if \(!tabsOn \|\| !srvReady\) return undefined;\s+const timer = setTimeout\(\(\) => \{ preloadPages\(\); \}/);
  const box = read('../src/components/ErrorBoundary.jsx');
  assert.match(box, /const notLoaded = isPageLoadError\(this\.state\.error\);/);
  assert.match(box, /onClick=\{\(\) => window\.location\.reload\(\)\}>\{uiText\('刷新页面'\)\}/);
});
