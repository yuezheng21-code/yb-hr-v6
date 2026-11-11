// The offline copy of API answers belongs to one account (src/services/offlineCopy.js), and sign-in / logout go through it.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import { build } from 'esbuild';
import { API_CACHE, claimOfflineCopy, dropOfflineCopy } from '../src/services/offlineCopy.js';

const root = new URL('..', import.meta.url).pathname;
const fakes = (owner, { failDelete = false } = {}) => {
  const kept = new Map(owner == null ? [] : [['hr7_offline_owner', owner]]);
  const deleted = [];
  return {
    kept, deleted,
    storage: { getItem: key => (kept.has(key) ? kept.get(key) : null), setItem: (key, value) => kept.set(key, String(value)), removeItem: key => kept.delete(key) },
    cacheStorage: { delete: async name => { deleted.push(name); if (failDelete) throw new Error('UnknownError'); return true; } },
  };
};

test('the first account on a device takes the copy over: whatever was there goes', async () => {
  const f = fakes(null);
  assert.equal(await claimOfflineCopy({ id: 7 }, f), true);
  assert.deepEqual(f.deleted, [API_CACHE]);
  assert.equal(f.kept.get('hr7_offline_owner'), '7');
});

test('the same account keeps its copy (page reload, session restored through the cookie)', async () => {
  const f = fakes('7');
  assert.equal(await claimOfflineCopy({ id: 7 }, f), false);
  assert.deepEqual(f.deleted, []);
});

test('another account drops the copy: a session that ended without a logout leaves nothing to the next person', async () => {
  const f = fakes('7');
  assert.equal(await claimOfflineCopy({ id: 8 }, f), true);
  assert.deepEqual(f.deleted, [API_CACHE]);
  assert.equal(f.kept.get('hr7_offline_owner'), '8');
  assert.equal(await claimOfflineCopy({ id: 8 }, f), false);          // and from then on it is that person's
});

test('a failed delete leaves the copy ownerless: the next sign-in of anyone, the old account included, tries again', async () => {
  const f = fakes('7', { failDelete: true });
  assert.equal(await claimOfflineCopy({ id: 8 }, f), false);
  assert.equal(f.kept.has('hr7_offline_owner'), false);               // not '7' any more, not '8' yet
  // the old account comes back before anything else: it must not find the copy its own (B's answers may be in it now)
  const again = fakes(null);
  again.kept = f.kept; again.storage = f.storage;
  assert.equal(await claimOfflineCopy({ id: 7 }, { storage: f.storage, cacheStorage: again.cacheStorage }), true);
  assert.equal(again.deleted.length, 1);
  assert.equal(f.kept.get('hr7_offline_owner'), '7');
  // and the other way: B's retry succeeds
  const g = fakes('7', { failDelete: true });
  await claimOfflineCopy({ id: 8 }, g);
  assert.equal(await claimOfflineCopy({ id: 8 }, { storage: g.storage, cacheStorage: fakes(null).cacheStorage }), true);
  assert.equal(g.kept.get('hr7_offline_owner'), '8');
});

test('an account without an id never inherits a copy', async () => {
  const f = fakes('');
  assert.equal(await claimOfflineCopy({}, f), true);
  assert.equal(await claimOfflineCopy(null, f), true);
  assert.equal(f.deleted.length, 2);
});

test('without storage to remember the owner the copy is dropped at every sign-in', async () => {
  const deleted = [];
  const broken = { getItem() { throw new Error('denied'); }, setItem() { throw new Error('denied'); } };
  const cacheStorage = { delete: async name => { deleted.push(name); } };
  assert.equal(await claimOfflineCopy({ id: 7 }, { storage: broken, cacheStorage }), true);
  assert.equal(await claimOfflineCopy({ id: 7 }, { storage: broken, cacheStorage }), true);
  assert.equal(deleted.length, 2);
});

test('no cache storage (old browser, private mode) is not an error', async () => {
  assert.equal(await dropOfflineCopy(null), true);
  assert.equal(await dropOfflineCopy({ delete: async () => { throw new Error('unavailable'); } }), false);
  assert.equal(await claimOfflineCopy({ id: 7 }, { ...fakes(null), cacheStorage: null }), true);
});

// ── the real src/services/auth.js, with its API client stubbed, against fake browser storage ──
async function loadAuth() {
  const bundle = await build({
    stdin: { contents: "export * from './src/services/auth.js';", resolveDir: root, loader: 'js' },
    bundle: true, write: false, format: 'esm', platform: 'node', logLevel: 'silent',
    plugins: [{ name: 'stub-api', setup(b) {
      b.onResolve({ filter: /\/api\.js$/ }, () => ({ path: 'api-stub', namespace: 'stub' }));
      b.onLoad({ filter: /.*/, namespace: 'stub' }, () => ({ loader: 'js', contents: 'export const api = async () => ({}); export const resetSessionGuard = () => {};' }));
    } }],
  });
  return import('data:text/javascript;base64,' + Buffer.from(bundle.outputFiles[0].text).toString('base64'));
}
const install = (name, value) => Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });
const uninstall = name => { delete globalThis[name]; };

test('auth.js: sign-in claims the copy, a second sign-in of the same account keeps it, another account drops it, logout drops it', async () => {
  const f = fakes(null);
  install('localStorage', f.storage);
  install('caches', f.cacheStorage);
  try {
    const auth = await loadAuth();
    auth.persistSession('t1', { id: 7 });
    await new Promise(r => setImmediate(r));
    assert.equal(f.deleted.length, 1);
    auth.persistSession('t1b', { id: 7 });                    // restored through the cookie after a reload
    await new Promise(r => setImmediate(r));
    assert.equal(f.deleted.length, 1);
    auth.persistSession('t2', { id: 8 });                     // someone else on the same device
    await new Promise(r => setImmediate(r));
    assert.equal(f.deleted.length, 2);
    assert.equal(auth.getToken(), 't2');
    await auth.logout('t2');
    assert.equal(f.deleted.length, 3);
    assert.equal(auth.getToken(), null);
  } finally { uninstall('localStorage'); uninstall('caches'); }
});

test('auth.js: browsers whose storage or cache storage throws when read can still sign in and out', async () => {
  const f = fakes(null);
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, get() { throw new Error('SecurityError'); } });
  Object.defineProperty(globalThis, 'caches', { configurable: true, get() { throw new Error('SecurityError'); } });
  try {
    const auth = await loadAuth();
    auth.persistSession('tk', { id: 9 });
    assert.equal(auth.getToken(), 'tk');
    install('localStorage', f.storage);                        // logout also clears the stored session keys
    await auth.logout('tk');
    assert.equal(auth.getToken(), null);
  } finally { uninstall('localStorage'); uninstall('caches'); }
});

// ── the service worker rules (vite.config.js): which rule answers a URL first ──
const rules = () => {
  const text = fs.readFileSync(new URL('../vite.config.js', import.meta.url), 'utf8').replace(/^\s*\/\/.*$/gm, '');   // whole-line comments only: a regex literal can end in '//'
  // a regex literal: escapes, character classes (which may hold a bare '/') and anything but '/'
  return [...text.matchAll(/urlPattern:\s*\/((?:\\.|\[(?:\\.|[^\]\\])*\]|[^/\\[])+)\/[,\s]+handler:\s*'(\w+)'/g)].map(m => ({ re: new RegExp(m[1]), handler: m[2] }));
};
const answeredBy = url => rules().find(r => r.re.test(url))?.handler;
test('service worker: the rules are read from the config', () => assert.ok(rules().length >= 6, `${rules().length} rules found`));

test('service worker: corrections and automation answers are never kept; other API answers still are', () => {
  for (const url of ['/api/v1/clock/corrections', '/api/v1/clock/corrections?skip=50&limit=50', '/api/v1/clock/corrections/',
                     '/api/v1/clock/corrections/punches?work_date=2026-11-10&employee_id=4', '/api/v1/clock/corrections/12/withdraw',
                     '/api/v1/clock/cases', '/api/v1/automation/templates/clock_cases/flow']) {
    assert.equal(answeredBy(url), 'NetworkOnly', url);
  }
  for (const url of ['/api/v1/employees?limit=3', '/api/v1/auth/me', '/api/v1/clock/today', '/api/v1/clock/correction-cases']) {
    assert.equal(answeredBy(url), 'NetworkFirst', url);
  }
});
