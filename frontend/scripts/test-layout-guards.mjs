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
