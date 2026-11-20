// The shared "loading" spinner must not spin for good after a refused or failed request (patrol 2026-11-20).
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import { stalledNote, stopsLoading, FAILED_GRACE, STILL_LOADING_AFTER } from '../src/services/stalledLoad.js';

test('which failed requests keep a page from appearing', () => {
  assert.equal(stopsLoading({ method: 'GET', status: 403 }), true, 'a refused read');
  assert.equal(stopsLoading({ method: 'GET', status: 500 }), true, 'a read the server failed on');
  assert.equal(stopsLoading({ method: 'GET', status: 503 }), true);
  assert.equal(stopsLoading({ method: 'GET', status: 404 }), false, '"nothing there yet" is an ordinary answer (no clock record today)');
  assert.equal(stopsLoading({ method: 'GET', status: 422 }), false);
  assert.equal(stopsLoading({ method: 'POST', status: 403 }), false, 'a refused save is not why a page is still loading');
  assert.equal(stopsLoading(null), false);
});

test('what the spinner says', () => {
  assert.deepEqual(stalledNote(null), { failed: false, text: '比平时慢，可以再等一下，或者刷新页面。' });
  assert.equal(stalledNote({ status: 403 }).text, '你的账号没有这项内容的权限。');
  assert.equal(stalledNote({ status: 502 }).text, '可能是网络断了，或者服务器暂时出错。刷新后再试。');
  assert.ok(stalledNote({ status: 403 }).failed && stalledNote({ status: 500 }).failed);
  assert.ok(FAILED_GRACE >= 1500 && FAILED_GRACE < STILL_LOADING_AFTER, 'the page gets a moment to handle the failure itself');
});

test('the spinner listens, the request helper tells, and every text has three languages', () => {
  const spinner = fs.readFileSync(new URL('../src/components/Spinner.jsx', import.meta.url), 'utf8');
  assert.match(spinner, /window\.addEventListener\('hr:api-error', failed\)/);
  assert.match(spinner, /window\.removeEventListener\('hr:api-error', failed\)/, 'and stops listening when it goes away');
  assert.match(spinner, /if \(!stopsLoading\(event\.detail\)\) return;/);
  assert.match(spinner, /role="alert"/);
  const api = fs.readFileSync(new URL('../src/services/api.js', import.meta.url), 'utf8');
  assert.match(api, /window\.dispatchEvent\(new CustomEvent\('hr:api-error', \{ detail: window\.__lastApiError \}\)\)/);
  const staff = JSON.parse(fs.readFileSync(new URL('../src/i18n/ui-staff.json', import.meta.url), 'utf8'));
  for (const text of [stalledNote(null).text, stalledNote({ status: 403 }).title, stalledNote({ status: 403 }).text, stalledNote({ status: 500 }).text, '刷新页面'])
    for (const lang of ['de', 'en', 'ar']) assert.ok(staff[text]?.[lang], `${text} has no ${lang}`);
});
