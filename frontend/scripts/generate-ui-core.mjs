import { fileURLToPath } from 'node:url';
process.chdir(fileURLToPath(new URL('..', import.meta.url)));
import fs from 'node:fs';
const read=p=>JSON.parse(fs.readFileSync(p,'utf8'));
const core=read('../backend/seed/ui_translations_core.json');
const zh=read('src/i18n/zh.json');
for(const lang of ['en','de','ar']) {
 const entries=read(`src/i18n/${lang}.json`);
 for(const [key,source] of Object.entries(zh))if(entries[key]){core[source]||={};core[source][lang]=entries[key];}
}
fs.writeFileSync('src/i18n/ui-core.json',JSON.stringify(core,null,2)+'\n');
