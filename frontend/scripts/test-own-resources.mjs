// A page may link to other sites, but must not load anything from them: the visitor's IP address would go to a third
// party just by opening it (fonts from Google: LG München I, 20.01.2022, 3 O 17493/20). Fonts come from our own server.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

const root = new URL('..', import.meta.url).pathname;
const files = ['index.html', ...['src', 'public'].flatMap(dir => readdirSync(join(root, dir), { recursive: true }).map(f => join(dir, f)))]
  .filter(f => /\.(html|css|jsx?)$/.test(f) && !/three\.min\.js$/.test(f));
const LOADS = [
  /<link\b[^>]*\bhref=["']?(?:https?:)?\/\/[^"'\s>]+/gi,
  /<(?:script|img|iframe|video|audio|source)\b[^>]*\bsrc=["']?(?:https?:)?\/\/[^"'\s>]+/gi,
  /@import\s+(?:url\()?["']?(?:https?:)?\/\/[^"')\s]+/gi,
  /\burl\(\s*["']?(?:https?:)?\/\/[^"')\s]+/gi,
  /fonts\.(?:googleapis|gstatic)\.com/gi,
];

test('no page loads fonts, styles, scripts or pictures from another site', () => {
  assert.ok(files.length > 100, `only ${files.length} files read`);
  const found = files.flatMap(f => { const text = readFileSync(join(root, f), 'utf8'); return LOADS.flatMap(re => (text.match(re) || []).map(hit => `${f}: ${hit}`)); });
  assert.deepEqual(found, []);
});
