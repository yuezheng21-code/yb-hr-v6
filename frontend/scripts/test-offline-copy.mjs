// The offline copy of API answers belongs to one account (src/services/offlineCopy.js).
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import { API_CACHE, claimOfflineCopy, dropOfflineCopy } from '../src/services/offlineCopy.js';

const fakes = (owner) => {
  const kept = new Map(owner == null ? [] : [['hr7_offline_owner', owner]]);
  const deleted = [];
  return {
    kept, deleted,
    storage: { getItem: key => (kept.has(key) ? kept.get(key) : null), setItem: (key, value) => kept.set(key, String(value)) },
    cacheStorage: { delete: async name => { deleted.push(name); return true; } },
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
  await dropOfflineCopy(undefined);
  await dropOfflineCopy({ delete: async () => { throw new Error('unavailable'); } });
  assert.equal(await claimOfflineCopy({ id: 7 }, { ...fakes(null), cacheStorage: undefined }), true);
});

test('sign-in and logout both go through it, and corrections are never answered from the copy', () => {
  const auth = fs.readFileSync(new URL('../src/services/auth.js', import.meta.url), 'utf8');
  assert.match(auth, /persistSession\(token, user\) \{[^}]*claimOfflineCopy\(user\)/s);
  assert.match(auth, /await dropOfflineCopy\(\)/);
  const config = fs.readFileSync(new URL('../vite.config.js', import.meta.url), 'utf8');
  const corrections = config.indexOf('clock\\/corrections(?:[/?]|$)/');
  const generic = config.indexOf("urlPattern: /\\/api\\/v1\\//");
  assert.ok(corrections > 0 && generic > corrections, 'the NetworkOnly rule for corrections comes before the generic API rule');
  assert.match(config.slice(corrections, corrections + 120), /handler: 'NetworkOnly'/);
});
