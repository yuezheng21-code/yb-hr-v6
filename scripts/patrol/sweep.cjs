#!/usr/bin/env node
/**
 * Patrol, step 1 (no AI): sign in as one account per role, open every page that role has in the menu,
 * and write down what breaks — a page that shows the error screen, a request that fails, a script error,
 * a page that stays blank or shows one short line only. The menu and the addresses are read from the source, so a new page is covered
 * the day it gets a menu entry.
 *
 *   NODE_PATH=/opt/node22/lib/node_modules node scripts/patrol/sweep.cjs --accounts accounts.json --out sweep.json [--lang de] [--roles hr,fin]
 *
 * accounts.json: { "password": "...", "roles": { "admin": "r6admin", "hr": "qahr", ... } }  (see local_accounts.py)
 * Only for a local or test system: it signs in with test accounts and reads pages; it does not change data.
 */
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const ROOT = path.resolve(__dirname, '..', '..');
const arg = (name, fallback) => { const i = process.argv.indexOf('--' + name); return i > 0 ? process.argv[i + 1] : fallback; };
const BASE = arg('base', process.env.PATROL_BASE || 'http://127.0.0.1:8000');
const LANG = arg('lang', 'zh');
const OUT = arg('out', path.join(process.cwd(), `sweep-${LANG}.json`));
const ACCOUNTS = JSON.parse(fs.readFileSync(arg('accounts', path.join(process.cwd(), 'accounts.json')), 'utf8'));
const ONLY = (arg('roles', '') || '').split(',').filter(Boolean);
const WORKER_PAGES = ['/my-jobs', '/my-work-time', '/verifications', '/my-payslips', '/worker-feedback', '/messages', '/my-onboarding', '/clock'];
const CJK = /[㐀-鿿]/;

/** { role: [{ key, path, label }] } from the menu (router/index.jsx) and the address table (App.jsx). */
function menu() {
  const nav = fs.readFileSync(path.join(ROOT, 'frontend/src/router/index.jsx'), 'utf8');
  const app = fs.readFileSync(path.join(ROOT, 'frontend/src/App.jsx'), 'utf8');
  const table = app.slice(app.indexOf('const PATH_TO_KEY'), app.indexOf('const KEY_TO_PATH'));
  const pathOf = {};
  for (const m of table.matchAll(/'(\/[^']*)':\s*'(\w+)'/g)) if (!(m[2] in pathOf)) pathOf[m[2]] = m[1];
  const byRole = {};
  for (const m of nav.matchAll(/\{\s*key:\s*'(\w+)'[^\n]*?(?:label|labelKey):\s*'([^']+)'[^\n]*?roles:\s*\[([^\]]*)\]/g)) {
    const [, key, label, roles] = m;
    if (!pathOf[key]) { (byRole.__no_address = byRole.__no_address || []).push({ key, label }); continue; }
    for (const role of roles.match(/'(\w+)'/g).map(r => r.slice(1, -1))) (byRole[role] = byRole[role] || []).push({ key, path: pathOf[key], label });
  }
  return byRole;
}

const quiet = text => /Failed to load resource|favicon|ResizeObserver loop|Download the React DevTools/.test(text);

async function visit(page, address, seen) {
  seen.length = 0;
  const started = Date.now();
  await page.goto(BASE + address, { waitUntil: 'domcontentloaded' }).catch(e => seen.push({ kind: 'navigation', text: String(e).slice(0, 200) }));
  await page.waitForLoadState('networkidle', { timeout: 6000 }).catch(() => seen.push({ kind: 'still_loading', text: 'requests still running after 6 s' }));
  await page.waitForTimeout(400);
  const state = await page.evaluate(cjk => {
    const text = el => (el ? el.innerText || '' : '').trim();
    const main = document.querySelector('.ptab-panel:not([style*="display: none"])') || document.querySelector('main') || document.body;
    const alerts = [...document.querySelectorAll('[role=alert]')].filter(el => el.offsetParent !== null).map(el => text(el).slice(0, 240));
    const toasts = [...document.querySelectorAll('.toast, .toast-error, [role=status]')].filter(el => el.offsetParent !== null).map(el => text(el).slice(0, 200)).filter(Boolean);
    const lines = [...new Set(text(main).split('\n').map(l => l.trim()).filter(Boolean))];
    return { at: location.pathname + location.search, chars: text(main).length, shown: text(main).replace(/\s+/g, ' ').slice(0, 80), alerts, toasts, left: lines.filter(l => new RegExp(cjk).test(l)).slice(0, 400) };
  }, CJK.source);
  return { ms: Date.now() - started, ...state, seen: seen.slice() };
}

(async () => {
  const byRole = menu();
  const result = { base: BASE, lang: LANG, at: new Date().toISOString(), no_address: byRole.__no_address || [], roles: {} };
  const browser = await chromium.launch();
  for (const [role, username] of Object.entries(ACCOUNTS.roles)) {
    if (ONLY.length && !ONLY.includes(role)) continue;
    const worker = role === 'worker';
    const ctx = await browser.newContext({ serviceWorkers: 'block', viewport: worker ? { width: 390, height: 844 } : { width: 1440, height: 900 } });
    await ctx.addInitScript(l => localStorage.setItem('hr7_lang', l), LANG);
    const page = await ctx.newPage();
    const seen = [];
    page.on('pageerror', e => seen.push({ kind: 'script_error', text: String(e).slice(0, 300) }));
    page.on('console', m => { if (m.type() === 'error' && !quiet(m.text())) seen.push({ kind: 'console_error', text: m.text().slice(0, 300) }); });
    page.on('response', r => {
      const u = new URL(r.url());
      if (r.status() >= 400 && u.pathname.startsWith('/api/')) seen.push({ kind: 'request_failed', status: r.status(), text: `${r.request().method()} ${u.pathname}${u.search}`.slice(0, 220) });
    });
    page.on('requestfailed', r => { const u = new URL(r.url()); if (u.pathname.startsWith('/api/') && !/ERR_ABORTED/.test(r.failure()?.errorText || '')) seen.push({ kind: 'request_lost', text: `${r.method()} ${u.pathname} ${r.failure()?.errorText || ''}` }); });
    await page.goto(BASE + '/login');
    // without the built pages the server answers every address with a line of JSON, and each one would count as 「fine」
    if (!await page.waitForSelector('#root > *', { timeout: 15000 }).catch(() => null)) throw new Error(`${BASE} does not serve the pages: build them first (cd frontend && npm ci && npm run build)`);
    const signedIn = await page.evaluate(async ([u, p]) => (await fetch('/api/v1/auth/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ username: u, password: p }) })).status, [username, ACCOUNTS.password]);
    const entry = { username, signed_in: signedIn, pages: [] };
    result.roles[role] = entry;
    if (signedIn !== 200) { await ctx.close(); continue; }
    // The menu as this account really has it: the app centre lists exactly the entries the account sees (role, its
    // permission list, whether it is a department's permission owner). The role lists of the source are the
    // fallback for a build without the marks, and for the customer account, which has no app centre.
    let pages = worker ? WORKER_PAGES.map(p => ({ key: p.slice(1), path: p, label: p })) : (byRole[role] || []);
    if (!worker && role !== 'client') {
      await page.goto(BASE + '/apps', { waitUntil: 'domcontentloaded' }).catch(() => {});
      await page.waitForSelector('[data-nav]', { timeout: 8000 }).catch(() => {});
      const real = await page.$$eval('[data-nav]', els => els.map(el => ({ key: el.dataset.nav, path: el.dataset.path, label: (el.innerText || '').trim().split('\n').pop() })));
      if (real.length) { entry.menu = 'as shown to the account'; pages = [{ key: 'apps', path: '/apps', label: '应用中心' }, ...real.filter(item => item.path !== '/apps')]; }
      else entry.menu = 'role lists of the source (the app centre showed no marked entries)';
    }
    for (const item of pages) {
      const got = await visit(page, item.path, seen);
      const problems = [];
      if (got.alerts.length) problems.push({ kind: 'error_screen', text: got.alerts.join(' | ') });
      // a page with next to nothing on it: blank, or only one short line (which the reader then sees here)
      if (got.chars < 20) problems.push({ kind: got.chars ? 'nearly_empty' : 'blank_page', text: got.chars ? `only this on the page: ${got.shown}` : 'nothing on the page' });
      if (!worker && role !== 'client' && got.at.split('?')[0] !== item.path) problems.push({ kind: 'sent_elsewhere', text: `opened ${got.at}` });
      for (const s of got.seen) problems.push(s);
      entry.pages.push({ key: item.key, path: item.path, label: item.label, ms: got.ms, problems, toasts: got.toasts, untranslated: LANG === 'zh' ? undefined : got.left });
      process.stdout.write(problems.length ? 'x' : '.');
    }
    await ctx.close();
    process.stdout.write(` ${role}\n`);
  }
  await browser.close();
  fs.writeFileSync(OUT, JSON.stringify(result, null, 1));
  // short table for the reader
  let bad = 0;
  for (const [role, entry] of Object.entries(result.roles)) {
    if (entry.signed_in !== 200) { console.log(`${role}: sign-in failed (${entry.signed_in})`); bad++; continue; }
    for (const p of entry.pages) for (const pr of p.problems) { bad++; console.log(`${role} ${p.path} [${pr.kind}${pr.status ? ' ' + pr.status : ''}] ${pr.text}`); }
  }
  if (result.no_address.length) console.log('menu entries without an address:', result.no_address.map(n => n.key).join(', '));
  console.log(`${bad} problem line(s); full result in ${OUT}`);
})().catch(e => { console.error(e); process.exit(1); });
