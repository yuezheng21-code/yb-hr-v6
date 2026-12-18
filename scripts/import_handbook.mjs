// Rebuild backend/seed/handbook_chapters.json from the 莱茵渡 handbook data files (ird-app: www/handbook-1.js … -3.js).
// Usage: node scripts/import_handbook.mjs <dir with handbook-*.js>
import { readFileSync, writeFileSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

const dir = process.argv[2];
if (!dir) { console.error('usage: node scripts/import_handbook.mjs <dir>'); process.exit(1); }
const sandbox = { window: {} };
for (const n of [1, 2, 3]) vm.runInNewContext(readFileSync(join(dir, `handbook-${n}.js`), 'utf8'), sandbox);
const chapters = [...sandbox.window.HB].sort((a, b) => a.n - b.n)
  .map(c => ({ id: c.id, n: c.n, title: c.t, sum: c.sum, blocks: c.b }));
const out = join(dirname(fileURLToPath(import.meta.url)), '..', 'backend', 'seed', 'handbook_chapters.json');
writeFileSync(out, JSON.stringify(chapters, null, 1) + '\n');
console.log(`${chapters.length} chapters → ${out}`);
