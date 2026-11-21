// Layout rules that were broken once and are cheap to keep (checked in Chromium on 2026-11-11, see issue #128, F-19 / F-20).
// These read the style sheets and the page source; they do not render.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';

const css = name => fs.readFileSync(new URL(`../src/styles/${name}`, import.meta.url), 'utf8');

test('F-19: in right-to-left layouts the floating feedback button leaves the sidebar corner', () => {
  const base = css('minimal.css');
  assert.match(base, /\.fb-btn \{[^}]*position: fixed;[^}]*right: 18px/, 'the button is fixed at the right edge by default');
  const rtl = css('localization.css');
  assert.match(rtl, /\[dir="rtl"\] \.fb-btn \{ right: auto; left: 18px; \}/, 'desktop: moved to the left corner in RTL');
  assert.match(rtl, /@media \(max-width: 760px\) \{ \[dir="rtl"\] \.fb-btn \{ right: auto; left: 12px; \} \}/, 'phone: same');
});

test('F-20: the worker feedback recipient list cannot be wider than the phone screen', () => {
  const page = fs.readFileSync(new URL('../src/pages/WorkerMobilePortal.jsx', import.meta.url), 'utf8');
  const select = page.match(/<select aria-label=\{ui\('反馈接收人'\)\}.*?style=\{\{[^}]*\}\}>/s)?.[0] || '';
  assert.ok(select, 'the recipient select is found');
  assert.match(select, /width: '100%'/);
  assert.match(select, /maxWidth: '100%'/);
  assert.match(select, /minWidth: 0/);
  assert.match(page, /<label style=\{\{ display: 'grid', gap: 6, minWidth: 0 \}\}>\{ui\('反馈接收人'\)\}/, 'the label is a grid that may shrink');
});

test('F-17: a worker has a door to the system messages (corrections and case notices are sent as messages)', () => {
  const portal = fs.readFileSync(new URL('../src/pages/WorkerMobilePortal.jsx', import.meta.url), 'utf8');
  assert.match(portal, /\{ path: '\/messages', label: '消息', icon: Bell \}/, 'the tab exists');
  assert.match(portal, /active\.path === '\/messages'\s*\n?\s*\? <WorkerMessages token=\{token\}/, 'and shows the inbox');
  assert.match(portal, /useUnreadCount\(token,/, 'with the unread count on the tab');
  const inbox = fs.readFileSync(new URL('../src/components/WorkerMessages.jsx', import.meta.url), 'utf8');
  for (const route of ['/api/v1/messages?skip=', '/api/v1/messages/unread-count', '/read-all']) assert.ok(inbox.includes(route), route);
});

test('F-15: the attendance table of /clock marks a voided punch (the API sends voided_at)', () => {
  const clock = fs.readFileSync(new URL('../src/pages/Clock.jsx', import.meta.url), 'utf8');
  assert.match(clock, /className=\{record\.voided_at \? 'cx-voided' : undefined\}/);
  assert.match(clock, /record\.voided_at && <span className="cx-chip" data-tone="bad"[^>]*>已作废<\/span>/);
  // struck through and in the muted text colour — not faded (opacity .6 took the light theme below 4.5:1)
  assert.match(css('corrections.css'), /\.cx-voided td \{ color: var\(--tx2\); text-decoration: line-through; \}/);
  assert.doesNotMatch(css('corrections.css'), /\.cx-voided td \{[^}]*opacity/);
});

test('patrol: an automatic message names its sender in the reader\'s language (worker inbox)', () => {
  const inbox = fs.readFileSync(new URL('../src/components/WorkerMessages.jsx', import.meta.url), 'utf8');
  assert.match(inbox, /senderName = \(m, lang\) => m\.sender === 'system' \? uiText\(m\.sender_display, lang\) : m\.sender_display/, 'a function name is translated, a person\'s name is not');
  assert.match(inbox, /<bdi>\{senderName\(m, lang\)\}<\/bdi>/);
  // every sender name the server gives an automatic message has German, English and Arabic
  const catalog = {};
  const dir = new URL('../src/i18n/', import.meta.url);
  for (const file of fs.readdirSync(dir).filter(name => /^ui-.*\.json$/.test(name)))
    for (const [source, entry] of Object.entries(JSON.parse(fs.readFileSync(new URL(file, dir), 'utf8')))) catalog[source] = { ...catalog[source], ...entry };
  const names = new Set();
  const walk = folder => { for (const item of fs.readdirSync(folder, { withFileTypes: true })) {
    const at = new URL(item.name + (item.isDirectory() ? '/' : ''), folder);
    if (item.isDirectory()) { if (!['tests', '__pycache__'].includes(item.name)) walk(at); }
    else if (item.name.endsWith('.py')) for (const m of fs.readFileSync(at, 'utf8').matchAll(/sender_display=(["'])([^"']*[㐀-鿿][^"']*)\1/g)) names.add(m[2]);
  } };
  walk(new URL('../../backend/', import.meta.url));
  assert.ok(names.size >= 15, 'the reader still finds the sender names in the server source');
  for (const name of names) for (const lang of ['de', 'en', 'ar']) assert.ok(catalog[name]?.[lang], `${name} has no ${lang}`);
});

test('patrol: every reason "not ready for the first day" has German (岗前准备 is read by site managers)', () => {
  const source = fs.readFileSync(new URL('../../backend/services/hr_readiness.py', import.meta.url), 'utf8');
  const office = JSON.parse(fs.readFileSync(new URL('../src/i18n/ui-office.json', import.meta.url), 'utf8'));
  const labels = [...source.slice(source.indexOf('REQUIRED_TASKS = {'), source.indexOf('TRAINING_CATEGORIES')).matchAll(/"\w+":\s*"([^"]+)"/g)].map(m => m[1]);
  assert.equal(labels.length, 7, 'the task names are read from the server source');
  const training = [...source.slice(source.indexOf('TRAINING_CATEGORIES = {'), source.indexOf('PASSED_RESULTS')).matchAll(/"(\w+)":\s*\{/g)].length;
  const reasons = [];
  for (const m of source.matchAll(/blockers\.append\((f?)"([^"]+)"\)/g)) {
    if (!m[1]) reasons.push(m[2]);
    else for (const label of labels) reasons.push(m[2].replace(/\{[^}]+\}/, label));
  }
  assert.ok(reasons.length >= 4 + 2 * 7 + 7, `found ${reasons.length} reasons`);
  assert.equal(training, 3);
  // a training reason exists for the three trainings only; the other four combinations of that sentence are never shown
  const shown = reasons.filter(r => !r.startsWith('缺少有效且通过的培训记录：') || ['职业安全培训', '岗位与仓库 SOP 培训', '工时记录培训'].some(t => r.endsWith(t)));
  for (const reason of shown) assert.ok(office[reason]?.de, `no German for: ${reason}`);
  for (const label of labels) assert.ok(office[label]?.de, `no German for the task name: ${label}`);
});

test('patrol: the 行政工作台 page lets in the same roles as the server', () => {
  // The server was opened to 行政 (office_admin) on 2026-11-04; the page went on saying "administrators only",
  // so the role could not open its own workspace until the patrol's page sweep on 2026-11-20.
  const page = fs.readFileSync(new URL('../src/pages/admin/AdminWorkspace.jsx', import.meta.url), 'utf8');
  const server = fs.readFileSync(new URL('../../backend/routers/admin_workspace.py', import.meta.url), 'utf8');
  const onPage = [...page.match(/const MAY_USE = \[([^\]]+)\]/)[1].matchAll(/'(\w+)'/g)].map(m => m[1]).sort();
  const onServer = [...server.match(/def _admin_only[\s\S]*?user\.role not in \{([^}]+)\}/)[1].matchAll(/"(\w+)"/g)].map(m => m[1]).sort();
  assert.deepEqual(onPage, onServer);
  assert.doesNotMatch(page, /user\?\.role [!=]== 'admin'/, 'no check for the administrator alone is left on the page');
});

test('patrol: 企业研究 / 知识库 is in the menu of exactly the roles the server lets read it, and of no outside account', () => {
  const server = fs.readFileSync(new URL('../../backend/routers/knowledge.py', import.meta.url), 'utf8');
  const onServer = [...server.match(/^READ_ROLES = \{([^}]+)\}/m)[1].matchAll(/"(\w+)"/g)].map(m => m[1]).sort();
  const nav = fs.readFileSync(new URL('../src/router/index.jsx', import.meta.url), 'utf8');
  const inMenu = [...nav.match(/\{ key: 'research',[^\n]*roles: \[([^\]]*)\]/)[1].matchAll(/'(\w+)'/g)].map(m => m[1]).sort();
  assert.deepEqual(inMenu, onServer);
  for (const outside of ['sup', 'client', 'worker']) assert.ok(!onServer.includes(outside), `${outside} reads the internal manuals`);
});
