// The worker's 打卡更正 panel: what it sends, what a row allows, how failures read, and that every language has every text.
import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import {
  PAGE, SEARCH_MAX, canWithdraw, correctionRequest, dayPunchesUrl, dayStateKey, directBody, earliestDate, employeeSearchUrl, failureKey, lastSundayOfOctober,
  DESK_ROLES, mayNeedFold, mayUseDesk, needsAnswer, openCount, pageOf, pageUrl, pendingUrl, personOf, punchesUrl, reasonLength, recentPeople, rowStatus, sendCorrection,
  foldMark, isOwn, ownBefore, pendingBadge, refusalText, scrollBehavior, sendDesk, siteSuggestion, tabTarget, usablePunches,
} from '../src/components/clockCorrectionForm.js';
import { TEXT, expiredNoteKey, fill, textFor } from '../src/components/clockCorrectionText.js';
import { DESK, deskText, expiredKeys } from '../src/components/clockDeskText.js';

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
  // closed by the system when the 7 days ran out (F-24): stored as rejected, shown as expired, with its own texts in every language
  assert.equal(rowStatus({ status: 'rejected', withdrawn: false, expired: true }), 'expired');
  // … or because a lead had already made the same correction directly (nothing was handed over): shown as moot
  assert.equal(rowStatus({ status: 'rejected', withdrawn: false, expired: false, moot: true }), 'moot');
  assert.equal(rowStatus({ status: 'rejected', withdrawn: false, expired: true, moot: false }), 'expired');
  for (const lang of ['zh', 'de', 'en', 'ar']) {
    assert.ok(textFor(lang).expired && textFor(lang).expiredNote && textFor(lang).expiredNoteNoManager, `${lang}: the worker panel says what expired means`);
    assert.notEqual(textFor(lang).expiredNoteNoManager, textFor(lang).expiredNote, `${lang}: at a site with no manager the worker is not pointed at one`);
    assert.ok(textFor(lang).moot && textFor(lang).mootNote, `${lang}: the worker panel says why a request was not needed any more`);
    const desk = deskText(lang);
    for (const key of ['expiredWhere', 'expiredWhereOther', 'expiredWhereNoManager', 'expiredTold', 'expiredToldNoLogin', 'expiredToldNoManager', 'expiredToldNoManagerNoLogin', 'mootLead']) {
      assert.ok(desk[key], `${lang}: the desk has ${key}`);
    }
    assert.equal(new Set([desk.expiredWhere, desk.expiredWhereOther, desk.expiredWhereNoManager]).size, 3, `${lang}: each place an expired request can go has its own text`);
    assert.equal(new Set([desk.expiredTold, desk.expiredToldNoLogin, desk.expiredToldNoManager, desk.expiredToldNoManagerNoLogin]).size, 4, `${lang}: who was told has a text for each place and each state of the worker`);
  }
  assert.equal(canWithdraw({ status: 'pending_approval', source: 'worker' }), true);
  assert.equal(canWithdraw({ status: 'pending_approval', source: 'leader' }), false);
  assert.equal(canWithdraw({ status: 'applied', source: 'worker' }), false);
  assert.equal(needsAnswer({ status: 'applied', worker_status: 'pending' }), true);
  assert.equal(needsAnswer({ status: 'applied', worker_status: 'confirmed' }), false);
  assert.equal(openCount([{ status: 'pending_approval' }, { status: 'applied', worker_status: 'pending' }, { status: 'rejected' }, { status: 'applied', worker_status: 'confirmed' }]), 2);
});

test('expired requests: the desk and the worker panel pick the sentences by where the request went and whether the worker was reached', () => {
  assert.deepEqual(expiredKeys({ expired_into: null, worker_reached: true }), ['expiredWhere', 'expiredTold']);
  assert.deepEqual(expiredKeys({ expired_into: null, worker_reached: false }), ['expiredWhere', 'expiredToldNoLogin']);
  assert.deepEqual(expiredKeys({ expired_into: 'other_site', worker_reached: true }), ['expiredWhereOther', 'expiredTold']);
  assert.deepEqual(expiredKeys({ expired_into: 'other_site', worker_reached: false }), ['expiredWhereOther', 'expiredToldNoLogin']);
  assert.deepEqual(expiredKeys({ expired_into: 'no_manager', worker_reached: true }), ['expiredWhereNoManager', 'expiredToldNoManager']);
  assert.deepEqual(expiredKeys({ expired_into: 'no_manager', worker_reached: false }), ['expiredWhereNoManager', 'expiredToldNoManagerNoLogin']);
  // an entry from before the details were kept (worker_reached unknown), a place this version does not know, today's has_login: no guess
  assert.deepEqual(expiredKeys({ expired_into: null, worker_reached: null, has_login: false }), ['expiredWhere', 'expiredTold']);
  assert.deepEqual(expiredKeys({ expired_into: 'elsewhere', worker_reached: true }), ['expiredWhere', 'expiredTold']);
  assert.deepEqual(expiredKeys({ expired_into: 'constructor' }), ['expiredWhere', 'expiredTold']);
  assert.deepEqual(expiredKeys(undefined), ['expiredWhere', 'expiredTold']);
  assert.equal(expiredNoteKey({ expired_into: 'no_manager' }), 'expiredNoteNoManager');
  for (const into of [null, undefined, 'other_site', 'elsewhere']) assert.equal(expiredNoteKey({ expired_into: into }), 'expiredNote');
  assert.equal(expiredNoteKey(undefined), 'expiredNote');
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

// ── the desk of the people who decide (pages/ClockCorrectionDesk.jsx) ──
const waiting = over => ({ id: 31, status: 'pending_approval', source: 'worker', employee_id: 21, emp_name: 'Test Worker', emp_no: 'E021', ...over });
const person = { id: 21, name: 'Test Worker', emp_no: 'E021' };

test('desk urls: the waiting requests, the punches of another person\'s day, the employee search (always encoded)', () => {
  assert.equal(pendingUrl(0), '/api/v1/clock/corrections?status=pending_approval&skip=0&limit=51');
  assert.equal(pendingUrl(50), '/api/v1/clock/corrections?status=pending_approval&skip=50&limit=51');
  assert.equal(dayPunchesUrl('2026-11-09', 21), '/api/v1/clock/corrections/punches?work_date=2026-11-09&employee_id=21');
  // the correction's own people route (the reach of the correction: secondary warehouses, placements, people who left in the window), no status filter
  assert.equal(employeeSearchUrl(' Müller & Co '), '/api/v1/clock/corrections/people?limit=8&q=M%C3%BCller%20%26%20Co');
  assert.equal(employeeSearchUrl('a&limit=500'), '/api/v1/clock/corrections/people?limit=8&q=a%26limit%3D500');   // no way to add a parameter
  assert.equal(SEARCH_MAX, 60);
  assert.equal(decodeURIComponent(employeeSearchUrl('x'.repeat(200)).split('&q=')[1]).length, 60);   // the route refuses a longer text
  // a cut through an emoji (or a stray half of one, e.g. from a paste) must not make the url builder throw — the search would hang on "Loading"
  const q = url => decodeURIComponent(url.split('&q=')[1]);
  assert.equal(q(employeeSearchUrl('x'.repeat(59) + '😀😀')), 'x'.repeat(59));
  assert.equal(q(employeeSearchUrl('ab\uD83Dcd')), 'abcd');
  assert.equal(q(employeeSearchUrl('ab\uDE00cd')), 'abcd');
  assert.equal(q(employeeSearchUrl('Müller 😀')), 'Müller 😀');               // a whole pair stays
});

test('desk people: a row names its person once; a row without a name falls back to the id, never to nothing', () => {
  assert.deepEqual(personOf(waiting()), person);
  assert.deepEqual(personOf({ employee_id: 5 }), { id: 5, name: '#5', emp_no: '' });
  assert.deepEqual(recentPeople([waiting({ id: 3 }), waiting({ id: 2 }), waiting({ id: 1, employee_id: 8, emp_name: 'B', emp_no: 'E8' })]).map(p => p.id), [21, 8]);
  assert.deepEqual(recentPeople([]), []);
  // the caller's own record is never offered (nobody corrects their own punches), however often it appears
  assert.deepEqual(recentPeople([waiting({ id: 3, own: true }), waiting({ id: 2, employee_id: 8, emp_name: 'B', emp_no: 'E8' }), waiting({ id: 1, own: false })]).map(p => p.id), [8, 21]);
  assert.deepEqual([isOwn({ own: true }), isOwn({ own: false }), isOwn({}), isOwn(null), isOwn({ own: 'true' })], [true, false, false, false, false]);
});

test('desk badge: what the lead can decide, counted over the pages; "+" when another page follows; nothing while the list is not read', () => {
  const list = over => ({ state: 'ready', skip: 0, more: false, rows: [waiting({ id: 1 }), waiting({ id: 2 })], ...over });
  assert.deepEqual(pendingBadge(list()), { count: 2, more: false });
  assert.deepEqual(pendingBadge(list({ more: true })), { count: 2, more: true });
  assert.deepEqual(pendingBadge(list({ skip: 50, rows: [waiting({ id: 1 })] })), { count: 51, more: false });   // page 2 of 51: 51, not 1
  assert.deepEqual(pendingBadge(list({ rows: [waiting({ id: 1, own: true }), waiting({ id: 2 })] })), { count: 1, more: false });   // one's own is not theirs to decide
  for (const state of ['loading', 'idle', 'failed']) assert.deepEqual(pendingBadge(list({ state })), { count: 0, more: false }, state);
  // own requests on the pages before the one on screen are not decidable either: 60 waiting, 25 of them own on page 1 → 35, on both pages
  assert.deepEqual(pendingBadge(list({ skip: 50, ownBefore: 25, rows: Array.from({ length: 10 }, (_, i) => waiting({ id: i + 1 })) })), { count: 35, more: false });
  assert.deepEqual(pendingBadge(list({ skip: 50, ownBefore: 1, rows: [waiting({ id: 1 }), waiting({ id: 2, own: true })] })), { count: 50, more: false });
  assert.deepEqual(pendingBadge(list({ skip: 50, ownBefore: 99, rows: [] })), { count: 0, more: false });   // never below nothing
  const pages = { 0: 3, 50: 2, 100: 4 };
  assert.deepEqual([0, 50, 100, 150].map(skip => ownBefore(pages, skip)), [0, 3, 5, 9]);   // the own rows of the pages before, a page not read counts none
  assert.equal(ownBefore(undefined, 50), 0);
});

test('desk tabs: arrows move between the tabs and wrap, mirrored in a right-to-left page; Home / End jump; other keys are left alone', () => {
  assert.deepEqual(['ArrowRight', 'ArrowLeft', 'Home', 'End'].map(k => tabTarget(k, 1, 3, false)), [2, 0, 0, 2]);
  assert.deepEqual(['ArrowRight', 'ArrowLeft'].map(k => tabTarget(k, 1, 3, true)), [0, 2]);
  assert.equal(tabTarget('ArrowRight', 2, 3, false), 0);
  assert.equal(tabTarget('ArrowLeft', 0, 3, false), 2);
  for (const k of ['Enter', ' ', 'Tab', 'ArrowDown', 'a']) assert.equal(tabTarget(k, 1, 3, false), null, k);
  // Alt / Ctrl / Meta held: the browser's own shortcut (Alt+← is "back"), never the tabs'
  for (const k of ['ArrowRight', 'ArrowLeft', 'Home', 'End']) assert.equal(tabTarget(k, 1, 3, false, true), null, k);
});

test('desk: what the day looks like after a correction reads as the key of a text; an unknown state reads as nothing', () => {
  assert.deepEqual(['complete', 'unpaired', 'running', 'empty'].map(dayStateKey), ['dayComplete', 'dayUnpaired', 'dayRunning', 'dayEmpty']);
  for (const odd of [undefined, null, 'constructor', 'toString', 'x']) assert.equal(dayStateKey(odd), null);
});

test('desk: a direct correction names the person and enters as the site lead; an add and a void each send what the server compares', () => {
  const body = directBody(add({ person, warehouse_code: 'qa1' }), TODAY);
  assert.equal(body.employee_id, 21);
  assert.equal(body.source, 'leader');
  assert.equal(body.warehouse_code, 'QA1');
  const gone = directBody(add({ person, kind: 'void', punch: punch({ day_offset: 1 }) }), TODAY);
  assert.deepEqual([gone.kind, gone.event_id, gone.clock_time, gone.day_offset, gone.employee_id], ['void', 7, '08:05', 1, 21]);
  for (const bad of [null, undefined, { id: 0 }, { id: -3 }, { id: 'x' }, { id: 1.5 }, {}]) {
    assert.throws(() => directBody(add({ person: bad }), TODAY), e => e.message === 'personInvalid', JSON.stringify(bad));
  }
  assert.throws(() => directBody(add({ person, reason: 'kurz' }), TODAY), e => e.message === 'reasonInvalid');   // the same checks as the worker's form
  assert.throws(() => directBody(add({ person, work_date: '2026-11-01' }), TODAY), e => e.message === 'dateRange');
});

test('desk sending: approve, reject and direct use their routes; nothing is sent for a request that is not waiting or without a reason', async () => {
  const r = recorder({ id: 31, day_state: 'complete' });
  await sendDesk(r.api, 'tk', 'approve', { row: waiting() });
  assert.deepEqual([r.calls[0][0], r.calls[0][1].method], ['/api/v1/clock/corrections/31/approve', 'POST']);
  await sendDesk(r.api, 'tk', 'reject', { row: waiting(), reason: '  时间对不上门禁记录  ' });
  assert.equal(r.calls[1][0], '/api/v1/clock/corrections/31/reject');
  assert.deepEqual(r.calls[1][1].body, { reason: '时间对不上门禁记录' });
  const out = await sendDesk(r.api, 'tk', 'direct', { form: add({ person }), today: TODAY });
  assert.equal(r.calls[2][0], '/api/v1/clock/corrections');
  assert.equal(r.calls[2][1].body.employee_id, 21);
  assert.equal(out.day_state, 'complete');
  const before = r.calls.length;
  for (const [action, row, reason] of [['approve', waiting({ status: 'applied' })], ['approve', waiting({ status: 'rejected' })], ['approve', null], ['approve', waiting({ id: 0 })],
                                        ['reject', waiting(), 'no'], ['reject', waiting(), ''], ['reject', waiting({ status: 'applied' }), '原因很清楚的一条'], ['confirm', waiting()], ['withdraw', waiting()]]) {
    await assert.rejects(sendDesk(r.api, 'tk', action, { row, reason }), e => ['stateInvalid', 'reasonInvalid'].includes(e.message), `${action} ${row?.status} ${reason}`);
  }
  await assert.rejects(sendDesk(r.api, 'tk', 'direct', { form: add({ person: null }), today: TODAY }), e => e.message === 'personInvalid');
  assert.equal(r.calls.length, before);
  for (const answer of [undefined, {}, { id: 0 }]) await assert.rejects(sendDesk(recorder(answer).api, 'tk', 'approve', { row: waiting() }), e => e.message === 'unknown');
});

test('desk texts: every language has every desk text; de / en / ar hold no Chinese; the others read English', () => {
  const keys = Object.keys(DESK.zh);
  for (const lang of ['de', 'en', 'ar']) {
    assert.deepEqual(Object.keys(DESK[lang]).sort(), [...keys].sort(), `${lang}: the same keys as zh`);
    for (const key of keys) {
      assert.ok(DESK[lang][key].trim(), `${lang}.${key} is empty`);
      assert.ok(!/[㐀-鿿]/.test(DESK[lang][key]), `${lang}.${key} has Chinese`);
    }
  }
  assert.equal(deskText('hu').approve, DESK.en.approve);
  assert.equal(deskText('constructor').approve, DESK.en.approve);
  assert.equal(deskText('de').loading, TEXT.de.loading);          // the shared texts come from the worker panel
  assert.equal(deskText('de').title, DESK.de.title);              // … and the desk's own win
  assert.notEqual(deskText('zh').objection, TEXT.zh.objection);   // the lead reads the person's objection, not "your" objection
});

test('desk page: every text it asks for exists in every language, and the workflow states of the rows each have a label', () => {
  const page = readFileSync(new URL('../src/pages/ClockCorrectionDesk.jsx', import.meta.url), 'utf8');
  const asked = new Set([...page.matchAll(/\btext\.([A-Za-z_]\w*)/g)].map(m => m[1]));
  for (const key of ['nextDayMark', 'voided', 'in', 'out']) asked.add(key);
  assert.ok(asked.size > 40, `found ${asked.size} text keys`);
  for (const lang of ['zh', 'de', 'en', 'ar']) {
    const text = deskText(lang);
    for (const key of asked) assert.ok(Object.hasOwn(text, key) && String(text[key]).trim(), `${lang}.${key}`);
    for (const state of ['pending', 'confirmed', 'objected', 'deemed']) assert.ok(text[`ws_${state}`], `${lang}.ws_${state}`);
    for (const k of ['add_in', 'add_out', 'void_in', 'void_out', 'pending_approval', 'applied', 'rejected', 'withdrawn']) assert.ok(text[k], `${lang}.${k}`);
  }
});

test('desk roles: the page, the sidebar entry and the server agree on who decides a correction', () => {
  const list = text => [...text.matchAll(/'([a-z_]+)'/g)].map(m => m[1]).sort();
  const server = readFileSync(new URL('../../backend/routers/clock.py', import.meta.url), 'utf8').match(/^ROLL_CALL_ROLES = \{([^}]*)\}/m);
  assert.ok(server, 'ROLL_CALL_ROLES not found');
  assert.deepEqual([...DESK_ROLES].sort(), list(server[1].replace(/"/g, "'")));
  const nav = readFileSync(new URL('../src/router/index.jsx', import.meta.url), 'utf8').match(/key: 'clock_corrections'[^\n]*roles: \[([^\]]*)\]/);
  assert.ok(nav, 'nav entry not found');
  assert.deepEqual([...DESK_ROLES].sort(), list(nav[1]));
  for (const role of DESK_ROLES) assert.equal(mayUseDesk({ role }), true, role);
  for (const role of ['worker', 'client', 'fin', 'sup', undefined, 'constructor']) assert.equal(mayUseDesk({ role }), false, String(role));
  assert.equal(mayUseDesk(null), false);
});

// ── review of the worker panel (aabf483): rules that nothing pinned, and the fixes ──
test('the repeated hour: the choice is sent only on the day it exists; the last Sunday of October in other years', () => {
  assert.equal('time_fold' in correctionRequest(add({ work_date: '2026-10-25', time_fold: '' }), '2026-10-27'), false);   // not chosen: not sent
  assert.equal(correctionRequest(add({ work_date: '2026-10-25', time_fold: '0' }), '2026-10-27').time_fold, 0);          // '0' is a choice
  // a void repeats the punch as it stands: a fold chosen for an add before the form was switched to void is not sent (the row would read 「second 2 a.m. hour」)
  assert.equal('time_fold' in correctionRequest(add({ kind: 'void', punch: punch(), work_date: '2026-10-25', time_fold: '1' }), '2026-10-27'), false);
  assert.equal(correctionRequest(add({ work_date: '2026-10-25', time_fold: 'x' }), '2026-10-27').time_fold, undefined);
  assert.deepEqual([2027, 2028, 2032].map(lastSundayOfOctober), ['2027-10-31', '2028-10-29', '2032-10-31']);
  assert.equal(mayNeedFold('2027-10-31', '0'), true);
  assert.equal(mayNeedFold('2026-10-31', '0'), false);
});

test('the request fields at their edges: a 10-character warehouse code, a void of a punch with a broken id or of another day', () => {
  assert.equal(correctionRequest(add({ warehouse_code: 'ABCDEFGHIJ' }), TODAY).warehouse_code, 'ABCDEFGHIJ');
  for (const id of [0, -1, 1.5, '7', NaN, null]) refusal(add({ kind: 'void', punch: punch({ id }) }), 'eventInvalid');
  refusal(add({ kind: 'void', work_date: '2026-11-09', punch: punch({ work_date: '2026-11-08' }) }), 'eventInvalid');   // the list of another day was still on screen
  assert.equal(correctionRequest(add({ kind: 'void', work_date: '2026-11-09', punch: punch({ work_date: '2026-11-09' }) }), TODAY).event_id, 7);
  assert.equal(correctionRequest(add({ kind: 'void', punch: punch() }), TODAY).event_id, 7);   // the punch list of the day always has work_date; one without is not refused here
});

test('confirm, object and withdraw: method, address and the session token; the objection is trimmed', async () => {
  const r = recorder({ id: 5 });
  const applied = { id: 9, status: 'applied', worker_status: 'pending' };
  await sendCorrection(r.api, 'tk', 'confirm', { row: applied });
  await sendCorrection(r.api, 'tk', 'object', { row: applied, reason: '   时间不对，我 17:00 才下班   ' });
  await sendCorrection(r.api, 'tk', 'withdraw', { row: { id: 4, status: 'pending_approval', source: 'worker' } });
  assert.deepEqual(r.calls.map(([path, o]) => [path, o.method, o.token]), [
    ['/api/v1/clock/corrections/9/confirm', 'POST', 'tk'], ['/api/v1/clock/corrections/9/object', 'POST', 'tk'], ['/api/v1/clock/corrections/4/withdraw', 'POST', 'tk']]);
  assert.deepEqual(r.calls[1][1].body, { reason: '时间不对，我 17:00 才下班' });
  assert.equal(r.calls[0][1].body, undefined);
});

test('the site code follows the day until the worker has typed one', () => {
  const only = codes => ({ codes });
  assert.deepEqual(siteSuggestion({ current: '', auto: null, ...only(['QA1']) }), { value: 'QA1', auto: 'QA1' });          // one site that day: suggested
  assert.deepEqual(siteSuggestion({ current: 'QA1', auto: 'QA1', ...only(['QB2']) }), { value: 'QB2', auto: 'QB2' });      // another day, another site: follows
  assert.deepEqual(siteSuggestion({ current: 'QA1', auto: 'QA1', ...only([]) }), { value: '', auto: null });               // a day without a punch: the old suggestion goes
  assert.deepEqual(siteSuggestion({ current: 'QA1', auto: 'QA1', ...only(['QA1', 'QB2']) }), { value: '', auto: null });   // two sites that day: no guess
  assert.deepEqual(siteSuggestion({ current: 'XX9', auto: 'QA1', ...only(['QB2']) }), { value: 'XX9', auto: 'QA1' });      // typed by the worker: never replaced
  assert.deepEqual(siteSuggestion({ current: 'QA1', auto: null, ...only(['QB2']) }), { value: 'QA1', auto: null });        // typed (auto is cleared by typing), even if equal to a suggestion
});

test('a refusal of the server reads in the page language; tr / pl / hu / vi read English; what has no translation is not shown in Chinese', () => {
  const dictionary = { '只能更正今天及此前 7 天的打卡': { de: 'Nur heute und die 7 Tage davor.', en: 'Only today and the 7 days before.', ar: 'اليوم والأيام السبعة السابقة فقط.' } };
  const translate = (source, lang) => dictionary[source]?.[lang] ?? source;
  const error = Object.assign(new Error('Nur heute und die 7 Tage davor.'), { status: 409, sourceMessage: '只能更正今天及此前 7 天的打卡' });
  const of = (lang, own, e = error) => refusalText(e, { lang, own, translate });
  assert.equal(of('zh', true), '只能更正今天及此前 7 天的打卡');
  assert.equal(of('de', true), 'Nur heute und die 7 Tage davor.');
  assert.equal(of('ar', true), 'اليوم والأيام السبعة السابقة فقط.');
  assert.equal(of('hu', false), 'Only today and the 7 days before.');              // no panel texts of its own: English, not Chinese
  const unknown = Object.assign(new Error('没有译文的新提示'), { status: 409, sourceMessage: '没有译文的新提示' });
  assert.equal(of('de', true, unknown), null);                                      // nothing the reader can read: the panel's generic text
  assert.equal(of('hu', false, unknown), null);
  assert.equal(of('zh', true, unknown), '没有译文的新提示');
  assert.equal(of('de', true, new Error('Server said: 42')), 'Server said: 42');    // no sourceMessage: the message itself
});

test('scrolling is smooth unless the device asks for less motion', () => {
  assert.equal(scrollBehavior(), 'smooth');
  const before = globalThis.matchMedia;
  try {
    globalThis.matchMedia = query => ({ matches: query.includes('reduce') });
    assert.equal(scrollBehavior(), 'auto');
    globalThis.matchMedia = () => ({ matches: false });
    assert.equal(scrollBehavior(), 'smooth');
  } finally { if (before === undefined) delete globalThis.matchMedia; else globalThis.matchMedia = before; }
});

test('the help texts say who can confirm: only a correction a lead entered directly; an approved request just takes effect', () => {
  for (const lang of ['zh', 'de', 'en', 'ar']) {
    assert.ok(TEXT[lang].help.includes('48'), `${lang}: the 48 hours are still named`);
    assert.ok(DESK[lang].lead.includes('48'), `${lang} desk`);
  }
  assert.match(TEXT.en.help, /corrects a punch for you directly, you can confirm it or object within 48 hours/);
  assert.match(DESK.en.lead, /correct it directly for the person; then they have 48 hours/);
  assert.match(TEXT.zh.help, /替你直接更正时，你有 48 小时/);
  assert.doesNotMatch(TEXT.en.help, /within 48 hours of approval/);
});

test('rows say which of the two repeated hours was named', () => {
  const text = TEXT.en;
  assert.equal(foldMark({ time_fold: 0 }, text), ` · ${text.foldFirst}`);
  assert.equal(foldMark({ time_fold: 1 }, text), ` · ${text.foldSecond}`);
  for (const none of [null, undefined, 2, '1']) assert.equal(foldMark({ time_fold: none }, text), '');
  assert.equal(foldMark({}, text), '');
});

test('desk texts: a rejection or a direct correction that reached nobody says so (zh / de / en / ar), and a failed page read has its own words', () => {
  for (const lang of ['zh', 'de', 'en', 'ar']) {
    const text = deskText(lang);
    for (const key of ['rejectedDoneNoLogin', 'directDoneNoLogin']) assert.ok(text[key] && text[key] !== text[key === 'directDoneNoLogin' ? 'directDone' : 'rejectedDone'], `${lang}.${key}`);
    assert.ok(text.loadFailed.includes(text.refresh), `${lang}: a failed read points at the Refresh button the pager has`);
  }
});

test('desk texts: no text points at a 「Refresh」 button the desk does not have; an answer that did not come points at the History tab', () => {
  for (const lang of ['zh', 'de', 'en', 'ar']) {
    const text = deskText(lang);
    for (const key of ['network', 'unknown', 'stateInvalid', 'refused']) assert.ok(!text[key].includes(text.refresh), `${lang}.${key} names ${text.refresh}`);
    for (const key of ['network', 'unknown']) assert.ok(text[key].includes(text.tabHistory), `${lang}.${key} names ${text.tabHistory}`);
  }
  // the worker's panel keeps its own (it has a Refresh button)
  assert.ok(textFor('en').network.includes(textFor('en').refresh));
});
