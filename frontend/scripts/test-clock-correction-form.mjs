// The worker's 打卡更正 panel: what it sends, what a row allows, how failures read, and that every language has every text.
import assert from 'node:assert/strict';
import test from 'node:test';
import {
  PAGE, canWithdraw, correctionRequest, earliestDate, failureKey, lastSundayOfOctober, mayNeedFold, needsAnswer, openCount, pageOf, pageUrl,
  punchesUrl, reasonLength, rowStatus, sendCorrection, usablePunches,
} from '../src/components/clockCorrectionForm.js';
import { TEXT, fill, textFor } from '../src/components/clockCorrectionText.js';

const TODAY = '2026-11-10';
const add = over => ({ kind: 'add', clock_type: 'out', work_date: '2026-11-09', clock_time: '17:00', warehouse_code: ' qa1 ', day_offset: '0', time_fold: '', punch: null, reason: '手机没电漏打卡了', ...over });
const punch = over => ({ id: 7, clock_type: 'in', clock_time: '08:05', warehouse_code: 'QA1', day_offset: 0, voided: false, ...over });
const refusal = (form, key) => assert.throws(() => correctionRequest(form, TODAY), e => e.message === key, key);

test('an add sends only the worker fields, upper-cases the warehouse and trims the reason', () => {
  assert.deepEqual(correctionRequest(add({ reason: '  手机没电漏打卡了  ' }), TODAY), {
    kind: 'add', clock_type: 'out', work_date: '2026-11-09', clock_time: '17:00', warehouse_code: 'QA1', reason: '手机没电漏打卡了', day_offset: 0 });
});

test('a void repeats the chosen punch exactly (direction, time, warehouse, next day, id), whatever else is in the form', () => {
  const body = correctionRequest(add({ kind: 'void', clock_type: 'out', clock_time: '09:00', warehouse_code: 'XX', day_offset: '0', punch: punch({ day_offset: 1 }) }), TODAY);
  assert.deepEqual(body, { kind: 'void', clock_type: 'in', work_date: '2026-11-09', clock_time: '08:05', warehouse_code: 'QA1', reason: '手机没电漏打卡了', day_offset: 1, event_id: 7 });
  refusal(add({ kind: 'void' }), 'eventInvalid');                          // nothing chosen
  refusal(add({ kind: 'void', punch: punch({ voided: true }) }), 'eventInvalid');   // an already voided punch cannot be chosen
});

test('the reason is counted in characters, as the server counts it', () => {
  assert.equal(reasonLength('😀😀😀'), 3);
  refusal(add({ reason: '😀😀😀' }), 'reasonInvalid');                      // 6 UTF-16 units, 3 characters
  assert.ok(correctionRequest(add({ reason: '😀'.repeat(5) }), TODAY));
  assert.ok(correctionRequest(add({ reason: '😀'.repeat(500) }), TODAY));
  refusal(add({ reason: '😀'.repeat(501) }), 'reasonInvalid');
  refusal(add({ reason: ' abcd ' }), 'reasonInvalid');
});

test('the date must be real and inside today and the 7 days before', () => {
  assert.equal(earliestDate(TODAY), '2026-11-03');
  assert.ok(correctionRequest(add({ work_date: '2026-11-03' }), TODAY));
  assert.ok(correctionRequest(add({ work_date: TODAY }), TODAY));
  refusal(add({ work_date: '2026-11-02' }), 'dateRange');
  refusal(add({ work_date: '2026-11-11' }), 'dateRange');
  for (const bad of ['2026-02-31', '2026-13-45', '', 'heute']) refusal(add({ work_date: bad }), 'timeInvalid');
  refusal(add({ clock_time: '24:00' }), 'timeInvalid');
  refusal(add({ clock_time: '' }), 'timeInvalid');
  refusal(add({ warehouse_code: '' }), 'siteInvalid');
  refusal(add({ warehouse_code: 'ABCDEFGHIJK' }), 'siteInvalid');
  refusal(add({ day_offset: '2' }), 'timeInvalid');
});

test('the repeated hour of the October change is asked for only on that day', () => {
  assert.equal(lastSundayOfOctober(2026), '2026-10-25');
  assert.equal(mayNeedFold('2026-10-25', '0'), true);
  assert.equal(mayNeedFold('2026-10-24', '1'), true);       // a night shift that ends in the repeated hour
  assert.equal(mayNeedFold('2026-10-24', '0'), false);
  assert.equal(mayNeedFold('2026-11-09', '0'), false);
  const body = correctionRequest(add({ work_date: '2026-10-25', time_fold: '1' }), '2026-10-27');
  assert.equal(body.time_fold, 1);
  assert.equal('time_fold' in correctionRequest(add({ time_fold: '1' }), TODAY), false);   // a stale choice is not sent on another day
});

test('a page asks for one row more, so a full last page offers no empty next page', () => {
  assert.equal(pageUrl(0), '/api/v1/clock/corrections?skip=0&limit=51');
  assert.equal(pageUrl(50), '/api/v1/clock/corrections?skip=50&limit=51');
  const rows = n => Array.from({ length: n }, (_, i) => ({ id: i + 1 }));
  assert.deepEqual([pageOf(rows(50)).rows.length, pageOf(rows(50)).more], [50, false]);
  assert.deepEqual([pageOf(rows(51)).rows.length, pageOf(rows(51)).more], [50, true]);
  assert.deepEqual(pageOf(undefined), { rows: [], more: false });       // a 401 answers nothing
  assert.deepEqual(pageOf({ detail: 'x' }), { rows: [], more: false });
  assert.equal(PAGE, 50);
});

test('the punch list of a day comes from the punches route and tolerates an odd answer', () => {
  assert.equal(punchesUrl('2026-11-09'), '/api/v1/clock/corrections/punches?work_date=2026-11-09');
  assert.deepEqual(usablePunches({ punches: [punch()] }), [punch()]);
  assert.deepEqual(usablePunches(undefined), []);
  assert.deepEqual(usablePunches({ punches: 'x' }), []);
});

test('rows: a withdrawn request reads withdrawn; what the worker may do depends on the state', () => {
  assert.equal(rowStatus({ status: 'rejected', withdrawn: true }), 'withdrawn');
  assert.equal(rowStatus({ status: 'rejected', withdrawn: false }), 'rejected');
  assert.equal(canWithdraw({ status: 'pending_approval', source: 'worker' }), true);
  assert.equal(canWithdraw({ status: 'pending_approval', source: 'leader' }), false);
  assert.equal(canWithdraw({ status: 'applied', source: 'worker' }), false);
  assert.equal(needsAnswer({ status: 'applied', worker_status: 'pending' }), true);
  assert.equal(needsAnswer({ status: 'applied', worker_status: 'confirmed' }), false);
  assert.equal(openCount([{ status: 'pending_approval' }, { status: 'applied', worker_status: 'pending' }, { status: 'rejected' }, { status: 'applied', worker_status: 'confirmed' }]), 2);
});

test('failures: the network, the server and bad input each read in the panel\'s own words; a refusal is shown as the server gave it', () => {
  assert.equal(failureKey(new TypeError('Failed to fetch')), 'network');
  assert.equal(failureKey(Object.assign(new Error('Network error'), { status: 502 })), 'network');
  assert.equal(failureKey(Object.assign(new Error('Internal Server Error'), { status: 500 })), 'server');
  assert.equal(failureKey(Object.assign(new Error('reason: String should have at most 500 characters'), { status: 422 })), 'invalid');
  assert.equal(failureKey(Object.assign(new Error('只能更正今天及此前 7 天的打卡'), { status: 409 })), null);
  assert.equal(failureKey(new Error('reasonInvalid')), 'reasonInvalid');
  // the page's own keys are not taken from whatever a server says: 'title' and 'constructor' are no texts
  for (const word of ['title', 'pending', 'constructor', 'toString']) assert.equal(failureKey(Object.assign(new Error(word), { status: 409 })), null);
});

const recorder = result => { const calls = []; const api = async (path, options) => { calls.push([path, options]); return typeof result === 'function' ? result(path) : result; }; return { api, calls }; };

test('sending: the request, confirm, object and withdraw routes; nothing is sent for a row the state does not allow', async () => {
  const r = recorder({ id: 5 });
  await sendCorrection(r.api, 'tk', 'request', { form: add(), today: TODAY });
  assert.equal(r.calls[0][0], '/api/v1/clock/corrections/request');
  assert.equal(r.calls[0][1].method, 'POST');
  assert.equal(r.calls[0][1].body.warehouse_code, 'QA1');
  assert.deepEqual(Object.keys(r.calls[0][1].body).sort(), ['clock_time', 'clock_type', 'day_offset', 'kind', 'reason', 'warehouse_code', 'work_date']);   // no employee, source or status
  await sendCorrection(r.api, 'tk', 'confirm', { row: { id: 9, status: 'applied', worker_status: 'pending' } });
  assert.equal(r.calls[1][0], '/api/v1/clock/corrections/9/confirm');
  await sendCorrection(r.api, 'tk', 'object', { row: { id: 9, status: 'applied', worker_status: 'pending' }, reason: '时间不对，我 17:00 才下班' });
  assert.deepEqual(r.calls[2][1].body, { reason: '时间不对，我 17:00 才下班' });
  await sendCorrection(r.api, 'tk', 'withdraw', { row: { id: 4, status: 'pending_approval', source: 'worker' } });
  assert.equal(r.calls[3][0], '/api/v1/clock/corrections/4/withdraw');
  const before = r.calls.length;
  for (const [action, row, reason] of [['confirm', { id: 9, status: 'applied', worker_status: 'confirmed' }], ['withdraw', { id: 9, status: 'applied', source: 'worker' }],
                                        ['object', { id: 9, status: 'applied', worker_status: 'pending' }, 'no'], ['approve', { id: 9, status: 'pending_approval', source: 'worker' }], ['confirm', null]]) {
    await assert.rejects(sendCorrection(r.api, 'tk', action, { row, reason }), e => ['stateInvalid', 'reasonInvalid'].includes(e.message), action);
  }
  assert.equal(r.calls.length, before);
});

test('sending: an empty or id-less answer is no success (a 401 reload answers nothing)', async () => {
  for (const answer of [undefined, null, {}, { id: 0 }, { id: 'x' }]) {
    await assert.rejects(sendCorrection(recorder(answer).api, 'tk', 'request', { form: add(), today: TODAY }), e => e.message === 'unknown');
  }
});

test('every language has every text; German, English and Arabic hold no Chinese; the others read English', () => {
  const keys = Object.keys(TEXT.zh);
  for (const lang of ['de', 'en', 'ar']) {
    assert.deepEqual(Object.keys(TEXT[lang]).filter(k => !keys.includes(k)), [], `${lang}: no extra keys`);
    for (const key of keys) {
      assert.ok(Object.hasOwn(TEXT[lang], key), `${lang}.${key}`);
      assert.ok(!/[㐀-鿿]/.test(TEXT[lang][key]), `${lang}.${key} has Chinese`);
      if (key !== 'n/a') assert.ok(TEXT[lang][key].trim(), `${lang}.${key} is empty`);
    }
    assert.ok(TEXT[lang].pendingN.includes('{n}'));
  }
  assert.ok(/[؀-ۿ]/.test(TEXT.ar.help));
  for (const lang of ['tr', 'pl', 'hu', 'vi']) assert.equal(textFor(lang), TEXT.en);
  assert.equal(textFor('constructor'), TEXT.en);
  assert.equal(fill('{n} open', { n: 3 }), '3 open');
  assert.equal(fill('{n} {x}', { n: 3 }), '3 {x}');
});

test('the help text keeps the owner\'s rules apart: submitted or approved hours go to the site manager, locked hours are not changed', () => {
  assert.match(TEXT.zh.help, /已经提交或批准[^。]*驻仓经理/);
  assert.match(TEXT.zh.help, /已锁定期间的工时不会被修改[^。]*下一个财务周期/);
  assert.match(TEXT.en.help, /submitted or approved[^.]*site manager/);
  assert.match(TEXT.en.help, /Locked hours are never changed[^.]*next financial period/);
  assert.match(TEXT.de.help, /Gesperrte Zeiten werden nicht verändert[^.]*nächsten Abrechnungsperiode/);
});
