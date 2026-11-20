// The server's English refusals reach the reader as a sentence in their language (patrol 2026-11-20: a bare "Forbidden").
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import { plainRefusal, PLAIN_REFUSALS } from '../src/services/refusals.js';

test('an English refusal becomes the plain sentence, anything else is left alone', () => {
  assert.equal(plainRefusal('Forbidden'), '你的账号没有这项权限');
  assert.equal(plainRefusal('Permission denied'), '你的账号没有这项权限');
  assert.equal(plainRefusal('Scoped account cannot access an unfiltered global endpoint'), '你的账号限定了仓库或供应商范围，不能看全公司的这项数据');
  assert.equal(plainRefusal('税号（Steuer-ID）是 11 位数字'), '税号（Steuer-ID）是 11 位数字');
  assert.equal(plainRefusal('toString'), 'toString', 'not a key inherited from Object');
  assert.equal(plainRefusal(undefined), undefined);
  assert.deepEqual(plainRefusal({ message: 'x' }), { message: 'x' });
});

test('every plain sentence has German, English and Arabic, and the request helper uses the table', () => {
  const dir = new URL('../src/i18n/', import.meta.url);
  const catalog = {};
  for (const file of fs.readdirSync(dir).filter(name => /^ui-.*\.json$/.test(name)))
    for (const [source, entry] of Object.entries(JSON.parse(fs.readFileSync(new URL(file, dir), 'utf8')))) catalog[source] = { ...catalog[source], ...entry };
  for (const text of new Set(Object.values(PLAIN_REFUSALS))) for (const lang of ['de', 'en', 'ar']) assert.ok(catalog[text]?.[lang], `${text} has no ${lang}`);
  const api = fs.readFileSync(new URL('../src/services/api.js', import.meta.url), 'utf8');
  assert.match(api, /const detail = plainRefusal\(/);
  assert.match(api, /plainRefusal\(err\.detail\)/, 'file downloads too');
});

test('the refusals the server words in English most often are covered', () => {
  // read from the server source: the texts used at five or more places
  const count = {};
  const walk = folder => { for (const item of fs.readdirSync(folder, { withFileTypes: true })) {
    const at = new URL(item.name + (item.isDirectory() ? '/' : ''), folder);
    if (item.isDirectory()) { if (!['tests', '__pycache__'].includes(item.name)) walk(at); }
    else if (item.name.endsWith('.py')) for (const m of fs.readFileSync(at, 'utf8').matchAll(/HTTPException\((?:status_code=)?40[13], (?:detail=)?"([A-Za-z][^"]*)"/g)) count[m[1]] = (count[m[1]] || 0) + 1;
  } };
  walk(new URL('../../backend/', import.meta.url));
  assert.ok(count.Forbidden > 50, 'the reader still finds the refusals in the server source');
  for (const [text, n] of Object.entries(count)) if (n >= 4) assert.ok(Object.hasOwn(PLAIN_REFUSALS, text), `"${text}" (${n} places) has no plain sentence`);
});
