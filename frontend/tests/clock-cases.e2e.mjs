// Requires the optional Playwright package; fixture: python -m backend.tests.serve_clock_cases_e2e
// Uses the built SPA and real case endpoints. Login alone is a local test fixture.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const { chromium } = require('playwright');
const origin = 'http://127.0.0.1:8765';
const browser = await chromium.launch({ headless: true,
  ...(process.env.CHROMIUM_PATH ? { executablePath: process.env.CHROMIUM_PATH } : {}) });
const failures = [];
async function session(actor, viewport = { width: 1440, height: 1000 }) {
  const ctx = await browser.newContext({ viewport, serviceWorkers: 'block' });
  await ctx.addCookies([{ name: 'test_actor', value: actor, url: origin }]);
  await ctx.addInitScript(() => localStorage.setItem('hr7_lang', 'zh'));
  const page = await ctx.newPage();
  page.on('pageerror', e => failures.push(e.message));
  await page.goto(origin + '/clock-cases');
  await page.getByRole('heading', { name: '运营工时更正案件', exact: true }).waitFor();
  return { page, ctx };
}
async function caseButton(page) {
  const button = page.getByRole('button', { name: /Yuan Worker/ });
  await button.waitFor();
  await button.click();
  await page.getByRole('heading', { name: /案件 #1/ }).waitFor();
}
try {
  const { page, ctx } = await session('wm1');
  const fixture = await (await ctx.request.get(origin + '/__fixture')).json();
  await page.getByLabel('工作日期', { exact: true }).fill(fixture.day);
  await page.getByLabel('现场', { exact: true }).selectOption('W1');
  await page.getByLabel('员工', { exact: true }).selectOption(String(fixture.employee_id));
  await page.getByText(/涉及已入账、已付或锁定期间/).waitFor();
  await page.getByLabel('更正理由', { exact: true }).fill('浏览器核对实际下班时间');
  await page.getByLabel('证据说明', { exact: true }).fill('签到表和主管确认均已核对');
  await page.getByRole('button', { name: '保存案件', exact: true }).click();
  await page.getByText('案件已保存，原工时与账务未修改。', { exact: true }).waitFor();
  await page.getByRole('heading', { name: '案件 #1 · 待复核', exact: true }).waitFor();
  assert.equal(await page.getByRole('button', { name: '转待规则确认', exact: true }).count(), 0);
  const rows = await (await ctx.request.get(origin + '/api/v1/clock/cases')).json();
  assert.equal(rows.length, 1);
  const initial = await (await ctx.request.get(origin + '/api/v1/clock/cases/1')).json();
  assert.equal(initial.current.timesheets[0].approval_status, 'booked');
  assert.equal(initial.current.timesheets[0].hours, 8);

  // A different authorized reviewer records a decision while the creator has a stale page.
  const reviewer = await session('adm');
  await caseButton(reviewer.page);
  await reviewer.page.getByLabel('处理意见（会通知建案人和员工）').fill('复核通过，等待执行规则确认');
  await reviewer.page.getByRole('button', { name: '转待规则确认', exact: true }).click();
  await reviewer.page.getByRole('heading', { name: '案件 #1 · 待处理规则确认', exact: true }).waitFor();
  await page.getByLabel('处理意见（会通知建案人和员工）').fill('旧页面提交应当要求重新核对');
  const conflict = page.waitForResponse(r => r.url().endsWith('/1/actions') && r.status() === 409);
  await page.getByRole('button', { name: '补充意见', exact: true }).click();
  await conflict;
  await page.getByText('案件已更新或结束，请刷新', { exact: true }).waitFor();
  await page.getByRole('heading', { name: '案件 #1 · 待处理规则确认', exact: true }).waitFor();

  const other = await session('wm2');
  await other.page.getByText('暂无可见案件', { exact: true }).waitFor();
  assert.equal((await other.ctx.request.get(origin + '/api/v1/clock/cases/1')).status(), 403);

  const mobile = await session('wm1', { width: 390, height: 844 });
  await caseButton(mobile.page);
  assert(await mobile.page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  await mobile.page.screenshot({ path: process.env.CASE_SCREENSHOT || '/tmp/clock-case-mobile.png', fullPage: true });

  // A failed list refresh after a successful POST must not imply the mutation failed.
  await mobile.page.route('**/api/v1/clock/cases', route => route.request().method() === 'GET'
    ? route.fulfill({ status: 503, contentType: 'application/json', body: '{"detail":"fixture refresh failure"}' })
    : route.continue());
  await mobile.page.getByLabel('处理意见（会通知建案人和员工）').fill('撤回重复申请，保留原始记录');
  await mobile.page.getByRole('button', { name: '撤回案件', exact: true }).click();
  await mobile.page.getByRole('heading', { name: '案件 #1 · 已撤回', exact: true }).waitFor();
  await mobile.page.getByText('操作已保存，但列表刷新失败。请刷新页面核对。', { exact: true }).waitFor();
  const final = await (await ctx.request.get(origin + '/api/v1/clock/cases/1')).json();
  assert.equal(final.status, 'withdrawn');
  assert.equal(final.version, 3);
  assert.deepEqual(final.current, initial.current);
  assert.deepEqual(final.events.map(e => e.action), ['create', 'waiting_policy', 'withdraw']);
  assert.deepEqual(failures, []);
  console.log('PASS: browser create, second reviewer, stale 409, cross-site denial, mobile layout, refresh failure and unchanged booked records');
} finally {
  await browser.close();
}
