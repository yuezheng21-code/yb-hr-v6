// Owner's decisions of 2026-11-21 on the worker's phone: 逐条核对 as a phone page of one's own records, the receipt of protective
// equipment confirmed on the phone, and one language for the page, the account and the system messages.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import { TEXT, reported, waitsForWorker, textFor, fill } from '../src/components/workerChecks.js';

const src = path => fs.readFileSync(new URL(`../src/${path}`, import.meta.url), 'utf8');

test('逐条核对: the numbers a confirmation carries and which records wait for the worker', () => {
  const time = { kind: 'time', status: 'open', worker_status: 'pending', source_snapshot: { reported_hours: 7.5, break_minutes: 30 } };
  const piece = { kind: 'piece', status: 'open', worker_status: 'pending', source_snapshot: { reported_qty: 168, unit: 'Stück' } };
  assert.deepEqual(reported(time), { actual_hours: 7.5, break_minutes: 30 }, 'an unchanged confirmation sends what was reported');
  assert.deepEqual(reported(piece), { completed_qty: 168 });
  assert.deepEqual(reported({ kind: 'time', source_snapshot: {} }), { actual_hours: 0, break_minutes: 0 });
  assert.equal(waitsForWorker(time), true);
  assert.equal(waitsForWorker({ ...time, worker_status: 'confirmed' }), false);
  assert.equal(waitsForWorker({ ...time, worker_status: 'disputed' }), false);
  assert.equal(waitsForWorker({ ...time, status: 'closed' }), false, 'a closed record waits for nobody');
  assert.equal(fill(TEXT.de.hours, '7,5'), '7,5 Std.');
});

test('逐条核对: four languages with the same texts, others read English', () => {
  const keys = Object.keys(TEXT.zh).sort();
  for (const lang of ['de', 'en', 'ar']) assert.deepEqual(Object.keys(TEXT[lang]).sort(), keys, lang);
  for (const lang of Object.keys(TEXT)) for (const key of keys) assert.ok(TEXT[lang][key].trim(), `${lang}.${key}`);
  assert.equal(textFor('pl'), TEXT.en);
});

test('逐条核对: the worker portal shows the phone page, not the office three-party page', () => {
  const portal = src('pages/WorkerMobilePortal.jsx');
  assert.match(portal, /\{checks \? <WorkerChecks token=\{token\} \/> : <MyWorkTime token=\{token\} \/>\}/);
  assert.doesNotMatch(portal, /import Verifications from/);
  const page = src('components/WorkerChecks.jsx');
  assert.match(page, /api\(`\/api\/v1\/verifications\/\$\{item\.id\}\/confirm`, \{ method: 'POST'/, 'the same interface as before');
  assert.match(page, /if \(decision === 'dispute' && !reason\.trim\(\)\)/, 'a dispute needs the reason');
  assert.match(page, /out\?\.items/, 'the list interface answers { total, items }');
  assert.doesNotMatch(page, /\/generate|Assistant|ProcessGuide|import Verifications/, 'no office tools');
});

test('安全用品: the worker confirms on the phone; the pre-start panel confirms in person only after asking', () => {
  const ppe = src('components/MyPpe.jsx');
  assert.match(ppe, /api\('\/api\/v1\/hr\/my\/ppe-issues'/);
  assert.match(ppe, /api\(`\/api\/v1\/hr\/ppe-issues\/\$\{id\}\/acknowledge`, \{ method: 'POST', token \}\)/);
  for (const lang of ['zh', 'de', 'en', 'ar']) assert.match(ppe, new RegExp(`\\n  ${lang}: \\{ title: `), lang);
  assert.match(src('pages/WorkerMobilePortal.jsx'), /<MyPpe token=\{token\} \/>/);
  const panel = src('pages/HRManagement.jsx');
  assert.match(panel, /window\.confirm\('这件用品已经当面交到本人手里了吗？/);
  assert.match(panel, /body: \{ in_person: true \}/);
  assert.match(panel, /PPE_STATUS\[row\.status\]/, 'the status in words, not the code');
});

test('语言: the account language follows the page, and a device without a choice takes the account\'s', () => {
  const auth = src('context/AuthContext.jsx');
  assert.match(auth, /if \(!hasSavedLanguage\(\) && account && account !== lang\) \{ setLang\(account\); return; \}/);
  assert.match(auth, /api\('\/api\/v1\/auth\/me\/lang', \{ method: 'PUT', token, body: \{ lang \} \}\)/);
  for (const page of ['pages/Talent.jsx', 'pages/Attendance.jsx']) assert.match(src(page), /account_lang/, `${page}: HR chooses it at hiring`);
});
