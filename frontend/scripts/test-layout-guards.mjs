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
