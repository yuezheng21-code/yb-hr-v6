import { fileURLToPath } from 'node:url';
process.chdir(fileURLToPath(new URL('..', import.meta.url)));
import fs from 'node:fs';
import { brandCompanyName, brandSystemName } from '../src/brand.js';
const shortcuts={zh:['我的作业 / 打卡','现场平板','实时作业看板','应用中心'],de:['Meine Arbeit / Stempeln','Standort-Tablet','Live-Arbeitsübersicht','App-Center'],en:['My work / Clock in','Site tablet','Live work board','App centre'],ar:['مهامي / تسجيل الحضور','جهاز الموقع','لوحة العمل المباشرة','مركز التطبيقات']};
const urls=['/my-jobs','/site-tablet','/live-board','/apps'];
for(const lang of Object.keys(shortcuts)){
 const manifest={id:'/apps',name:brandCompanyName(lang),short_name:brandCompanyName(lang),description:brandSystemName(lang),lang,dir:lang==='ar'?'rtl':'ltr',start_url:'/apps?source=app',scope:'/',display:'standalone',theme_color:'#1c2430',background_color:'#f6f5f2',icons:[{src:'/icon-192.png',sizes:'192x192',type:'image/png',purpose:'any'},{src:'/icon-512.png',sizes:'512x512',type:'image/png',purpose:'any'},{src:'/icon-maskable-512.png',sizes:'512x512',type:'image/png',purpose:'maskable'}],shortcuts:shortcuts[lang].map((name,i)=>({name,url:urls[i]+'?source=app',icons:[{src:'/icon-192.png',sizes:'192x192'}]}))};
 fs.writeFileSync(`public/manifest-${lang}.webmanifest`,JSON.stringify(manifest,null,2)+'\n');
}
