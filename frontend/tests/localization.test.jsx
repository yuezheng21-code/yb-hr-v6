import { parse } from '@babel/parser';
import { WorkTimeView } from '../src/pages/MyWorkTime.jsx';
import { PayslipList } from '../src/pages/MyPayslips.jsx';
import { openFile, saveFile } from '../src/pages/PersonnelFile.jsx';
import { formatCount } from '../src/i18n/counts.js';
import assert from 'node:assert/strict';
import test from 'node:test';
import fs from 'node:fs';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { activateLanguage, normalizeLanguage, persistLanguage, savedLanguage, direction, formatDate, formatMoney, formatNumber, businessToday } from '../src/i18n/locale.js';
import { validTranslation } from '../src/i18n/catalog.js';
import { uiText, UI_CATALOG, bundledDictionary } from '../src/i18n/uiText.js';
import { brandCompanyName } from '../src/brand.js';
import i18n from '../src/i18n/index.js';
import { LangProvider } from '../src/context/LangContext.jsx';
import { AuthCtx } from '../src/context/AuthContext.jsx';
import { NAV_ITEMS } from '../src/router/index.jsx';
import { ENTRANCES } from '../src/services/entrances.js';
import Landing from '../src/pages/Landing.jsx';
import Login from '../src/pages/Login.jsx';
import PasswordRecovery from '../src/pages/PasswordRecovery.jsx';
import AppCenter from '../src/pages/AppCenter.jsx';
import OFFICE_DE_ONLY from '../src/i18n/ui-office.json';
import { ExpiredLine } from '../src/pages/ClockCorrectionDesk.jsx';
import { ExpiredNote } from '../src/components/ClockCorrections.jsx';
import { deskText, expiredKeys } from '../src/components/clockDeskText.js';
import { textFor, expiredNoteKey } from '../src/components/clockCorrectionText.js';
import ClockCorrectionCases, { CaseWords, Records, ExpiredRequest, eventNote, parseRequest } from '../src/pages/ClockCorrectionCases.jsx';
import Sidebar from '../src/components/layout/Sidebar.jsx';
import Header from '../src/components/layout/Header.jsx';
import { badgeHtml, printBadges } from '../src/components/BadgeCards.jsx';
import QrClock, { qrTokenFrom } from '../src/components/QrClock.jsx';
import CameraScanButton, { scannerStatusContent } from '../src/components/CameraScanButton.jsx';
import { api, downloadCsv, downloadBlob } from '../src/services/api.js';
import { setUiLanguage } from '../src/services/uiTranslate.js';
import FirstAttendanceCases, { CaseList, canReadCases, intakeBody, commandBody, caseWriteGate } from '../src/components/FirstAttendanceCases.jsx';

const languages = ['zh', 'de', 'en', 'ar'];
const CJK = /[\u3400-\u9fff]/;
const read = f => JSON.parse(fs.readFileSync(f, 'utf8'));
const flatten = (v, prefix='') => typeof v === 'string' ? [prefix] : Object.entries(v).flatMap(([k,x])=>flatten(x, prefix+'.'+k));
let storage = new Map();
globalThis.localStorage = { getItem: k=>storage.get(k)||null, setItem:(k,v)=>storage.set(k,v) };
globalThis.window = { location: { search:'', pathname:'/apps' }, matchMedia:()=>({matches:false}), navigator:{}, addEventListener:()=>{}, history:{state:{idx:0}} };
globalThis.document = { documentElement:{getAttribute:()=> 'light'}, querySelector:()=>null };

for (const lang of languages) {
 test(`${lang}: primary keys, placeholders and public copy have parity`, ()=> {
  const zh=read('src/i18n/zh.json'), target=read(`src/i18n/${lang}.json`);
  assert.deepEqual(Object.keys(target).sort(), Object.keys(zh).sort());
  for(const [key,value] of Object.entries(zh)) assert.ok(validTranslation(value,target[key]), key);
  for(const name of ['public-site','login','password-recovery']) {
   const copy=read(`src/i18n/${name}.json`);assert.deepEqual(flatten(copy[lang]),flatten(copy.zh));
  }
  for(const entry of ENTRANCES) assert.equal(entry[lang]?.length,2, entry.id);
  for(const item of NAV_ITEMS) for(const label of [item.label,item.group].filter(Boolean)) {
   const translated=uiText(label,lang);if(lang!=='zh')assert.ok(!CJK.test(translated),label);
  }
  for(const [src, entries] of Object.entries(UI_CATALOG)) if(lang!=='zh') {
   // the office pages (ui-office.json) are German only (owner decision of 2026-11-13): English and Arabic read the Chinese there
   if(entries[lang]===undefined&&lang!=='de'){assert.ok(Object.hasOwn(OFFICE_DE_ONLY,src)&&entries.de,src);continue;}
   assert.ok(validTranslation(src,entries[lang]),src);assert.ok(!CJK.test(entries[lang]),src);
  }
 });
 test(`${lang}: public, auth, navigation and initial case page render without mixed Chinese UI`, async()=>{
  activateLanguage(lang);await i18n.changeLanguage(lang);
  const user={role:'admin',display_name:'Test User',username:'test'};
  const pages=[<Landing onLogin={()=>{}}/>,<Login onLogin={()=>{}}/>,<PasswordRecovery/>,<AppCenter user={user} keyToPath={{}}/>,<ClockCorrectionCases/>,<Sidebar user={user} currentPage="apps"/>,<Header user={user} currentPage="apps"/>];
  for(let index=0;index<pages.length;index++){
   const html=renderToStaticMarkup(<MemoryRouter initialEntries={['/apps']}><LangProvider><AuthCtx.Provider value={{user,token:null}}>{pages[index]}</AuthCtx.Provider></LangProvider></MemoryRouter>);
   const visible=html.replace(/<select[^>]*class="[^"]*(?:lp-lang|lang-sw)[^"]*"[^>]*>[\s\S]*?<\/select>/g,'').replace(/<[^>]+>/g,'');
   if(lang!=='zh')assert.ok(!CJK.test(visible),`${index}: ${visible.match(/.{0,30}[\u3400-\u9fff].{0,45}/g)?.join('\n')}`);
   assert.ok(!html.includes('神益集团'));
  }
 });
 test(`${lang}: case evidence preserves source identifiers and localizes record state`, async()=>{
  activateLanguage(lang);await i18n.changeLanguage(lang);
  const data={closed_periods:['2026-10'],accounting_restricted:true,punches:[{id:1,clock_type:'in',clock_time:'08:00',voided_at:null,break_declaration:true,declared_break_minutes:30}],timesheets:[{id:1,ts_no:'TS-001',start_time:'08:00',end_time:'16:00',hours:8,approval_status:'booked',paid_period:'2026-10'}]};
  const html=renderToStaticMarkup(<LangProvider><Records data={data}/></LangProvider>);
  assert.ok(html.includes('TS-001'));assert.ok(html.includes('2026-10'));assert.ok(html.includes('08:00'));
  assert.ok(html.includes('<bdi>08:00–16:00</bdi>'));assert.ok(html.includes('<bdi>2026-10</bdi>'));
  if(lang!=='zh')assert.ok(!CJK.test(html.replace(/<[^>]+>/g,'')));
 });
 test(`${lang}: an expired request on the case page is worded in the reader's language and the worker's words are isolated`, async()=>{
  activateLanguage(lang);await i18n.changeLanguage(lang);
  const request={id:12,kind:'add',clock_type:'out',clock_time:'06:00',day_offset:1,requested_by:'test6',created_at:'2026-11-05T09:30Z',warehouse_code:'W1'};
  const reason='Ich konnte nicht ausstempeln, weil der Akku leer war.';
  const attached=renderToStaticMarkup(<LangProvider>{eventNote({action:'expired_request',note:JSON.stringify({...request,reason})},'W2',lang)}</LangProvider>);
  assert.ok(attached.includes('<bdi>#12</bdi>'));assert.ok(attached.includes('<bdi dir="ltr">06:00</bdi>'));assert.ok(attached.includes('<bdi>test6</bdi>'));
  assert.ok(attached.includes('<bdi>W1</bdi>'),'the request came from another site than the case: the site is named');
  assert.ok(attached.includes(`<bdi>${reason}</bdi>`),'the worker\'s own words are isolated (an Arabic page would move the full stop)');
  assert.ok(!/expired_request|"id"|"kind"/.test(attached),'no raw key or JSON');
  if(lang!=='zh'){
   assert.ok(!CJK.test(attached.replace(/<[^>]+>/g,'')),'nothing Chinese outside what the worker wrote');
   assert.ok(/<\/bdi> ?[(（][^)）]+[)）]/.test(attached) && !/<\/bdi>[(（]/.test(attached),'a space between the time and the next-day mark');
  }
  const same=renderToStaticMarkup(<LangProvider><ExpiredRequest request={{...request,warehouse_code:'W2'}} site="W2" lead="来自超期的更正申请" lang={lang}/></LangProvider>);
  assert.ok(!same.includes('<bdi>W2</bdi>'),'the site is only named when it differs from the case\'s');
  const plain=renderToStaticMarkup(<LangProvider>{eventNote({action:'note',note:'Bitte prüfen.'},'W2',lang)}</LangProvider>);
  assert.ok(plain.includes('<bdi>Bitte prüfen.</bdi>'));
  const jsonLike=renderToStaticMarkup(<LangProvider>{eventNote({action:'note',note:'{"id":5}'},'W2',lang)}</LangProvider>);
  assert.ok(jsonLike.includes('{&quot;id&quot;:5}'),'only an attached expired request is read as structure');
  assert.equal(parseRequest('not json'),null);assert.equal(parseRequest('{"kind":"add"}'),null);assert.equal(parseRequest('{"id":3}').id,3);
  const words=renderToStaticMarkup(<LangProvider><CaseWords detail={{reason:'Akku leer.',evidence:'Liste geprüft (Nr. 5).',proposal:{request:{id:1}}}}/></LangProvider>);
  assert.ok(words.includes('<bdi>Akku leer.</bdi>'),'the reason is isolated');assert.ok(words.includes('<bdi>Liste geprüft (Nr. 5).</bdi>'),'the evidence note is isolated');
  // the lines under an expired request, on the desk and in the worker's panel: by where it went and whether the worker was told
  const desk=deskText(lang), worker=textFor(lang);
  const line=row=>renderToStaticMarkup(<LangProvider><ExpiredLine row={row} text={desk}/></LangProvider>);
  assert.ok(line({expired_into:null,worker_reached:true}).includes(desk.expiredWhere)&&line({expired_into:null,worker_reached:true}).includes(desk.expiredTold));
  const noManager=line({expired_into:'no_manager',worker_reached:true});
  assert.ok(noManager.includes(desk.expiredWhereNoManager)&&noManager.includes(desk.expiredToldNoManager),'at a site with no manager who can review it, operations leadership was told');
  const noManagerLost=line({expired_into:'no_manager',worker_reached:false});
  assert.ok(noManagerLost.includes(desk.expiredToldNoManagerNoLogin)&&!noManagerLost.includes(desk.expiredToldNoLogin));
  assert.ok(line({expired_into:'other_site',worker_reached:false}).includes(desk.expiredToldNoLogin));
  const note=row=>renderToStaticMarkup(<LangProvider><ExpiredNote row={row} text={worker}/></LangProvider>);
  assert.ok(note({expired_into:'no_manager'}).includes(worker.expiredNoteNoManager)&&!note({expired_into:'no_manager'}).includes(worker.expiredNote+'<'));
  assert.ok(note({expired_into:null}).includes(worker.expiredNote));
  const byHand=renderToStaticMarkup(<LangProvider><CaseWords detail={{reason:'Von Hand.',evidence:'',proposal:{}}}/></LangProvider>);
  assert.ok(byHand.includes('<bdi>Von Hand.</bdi>')&&!byHand.includes('cc-pre'),'no evidence paragraph without evidence');
  // the labels: an expired request's reason is the applicant's own words, a hand-made case's is not; the evidence has its own label
  const esc=t=>t.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#x27;');
  const applicant=esc(uiText('申请人写的原因')), evidenceLabel=esc(uiText('证据说明'));
  assert.ok(words.includes(`${applicant}: <bdi>Akku leer.</bdi>`),'the reason of an expired request is labelled as the applicant\'s');
  assert.ok(!byHand.includes(applicant),'the reason of a case made by hand is not labelled as written by the worker');
  assert.ok(words.includes(`${evidenceLabel}: <bdi>Liste geprüft (Nr. 5).</bdi>`)&&applicant!==evidenceLabel,'the evidence note keeps its own label');
  const handWithEvidence=renderToStaticMarkup(<LangProvider><CaseWords detail={{reason:'Von Hand.',evidence:'Liste.',proposal:{}}}/></LangProvider>);
  assert.ok(!handWithEvidence.includes(applicant)&&handWithEvidence.includes(`${evidenceLabel}: <bdi>Liste.</bdi>`));
  // the sentences under an expired request are joined with a space (a full stop is glued to the next sentence otherwise), and the
  // two pages really show them
  for(const row of [{expired_into:null,worker_reached:true},{expired_into:'no_manager',worker_reached:false},{expired_into:'other_site',worker_reached:true}]){
   const joined=expiredKeys(row).map(key=>desk[key]).join(' ');
   assert.ok(expiredKeys(row).length>1&&line(row).includes(`>${esc(joined)}<`),`the desk line is one sentence after the other: ${JSON.stringify(row)}`);
  }
  // the keys by name, not by the function's own answer: where it went × whether the worker was told
  const expectedKeys=[
   [{},['expiredWhere','expiredTold']],
   [{expired_into:null,worker_reached:true},['expiredWhere','expiredTold']],
   [{expired_into:null,worker_reached:false},['expiredWhere','expiredToldNoLogin']],
   [{expired_into:null,worker_reached:null},['expiredWhere','expiredTold']],
   [{expired_into:'other_site',worker_reached:true},['expiredWhereOther','expiredTold']],
   [{expired_into:'other_site',worker_reached:false},['expiredWhereOther','expiredToldNoLogin']],
   [{expired_into:'no_manager',worker_reached:true},['expiredWhereNoManager','expiredToldNoManager']],
   [{expired_into:'no_manager',worker_reached:false},['expiredWhereNoManager','expiredToldNoManagerNoLogin']],
   [{expired_into:'nobody',worker_reached:true},['expiredWhereNobody','expiredToldNobody']],
   [{expired_into:'nobody',worker_reached:false},['expiredWhereNobody','expiredToldNobodyNoLogin']],
   [{expired_into:'other_site_nobody',worker_reached:true},['expiredWhereOtherNobody','expiredToldNobody']],
   [{expired_into:'other_site_nobody',worker_reached:false},['expiredWhereOtherNobody','expiredToldNobodyNoLogin']],
  ];
  for(const [row,keys] of expectedKeys){
   assert.deepEqual(expiredKeys(row),keys,JSON.stringify(row));
   for(const key of keys){assert.ok(typeof desk[key]==='string'&&desk[key].length>10,`${lang}: ${key}`);if(lang!=='zh'&&/Nobody|NoManager/.test(key))assert.ok(!CJK.test(desk[key]),`${lang}: ${key} has Chinese`);}
  }
  assert.deepEqual([null,'other_site','no_manager','nobody','other_site_nobody'].map(into=>expiredNoteKey({expired_into:into})),['expiredNote','expiredNote','expiredNoteNoManager','expiredNoteNobody','expiredNoteNobody']);
  for(const key of ['expiredNote','expiredNoteNoManager','expiredNoteNobody']){assert.ok(worker[key]&&worker[key].length>10,`${lang}: ${key}`);if(lang!=='zh')assert.ok(!CJK.test(worker[key]),`${lang}: ${key} has Chinese`);}
  assert.equal(new Set(['expiredNote','expiredNoteNoManager','expiredNoteNobody'].map(key=>worker[key])).size,3,'three different notes');
  assert.match(fs.readFileSync('src/pages/ClockCorrectionDesk.jsx','utf8'),/row\.expired && <ExpiredLine row=\{row\} text=\{text\} \/>/,'the desk shows the line under an expired request');
  assert.match(fs.readFileSync('src/components/ClockCorrections.jsx','utf8'),/row\.expired && <ExpiredNote row=\{row\} text=\{text\} \/>/,'the worker\'s panel shows the note under an expired request');
 });
 test(`${lang}: installed manifest and printable badges match language`,()=> {
  const manifest=read(`public/manifest-${lang}.webmanifest`);
  assert.equal(manifest.name,brandCompanyName(lang));assert.equal(manifest.dir,direction(lang));assert.equal(manifest.id,'/apps');
  assert.equal(manifest.shortcuts.length,4);
  const html=badgeHtml([{name:'A <B>',emp_no:'EMP-012',warehouse_code:'MG-1',badge_seq:2,badge_code:'TOKEN-8',qr_svg:'<svg/>'}],null,lang);
  assert.ok(html.includes(`dir="${direction(lang)}"`));assert.ok(html.includes('A &lt;B&gt;'));assert.ok(html.includes('EMP-012'));
  if(lang!=='zh')assert.ok(!CJK.test(html.replace(/<style>[\s\S]*?<\/style>/g,'').replace(/<[^>]*>/g,'')));
 });
 test(`${lang}: QR clock and scanner initial states are native`, async()=> {
  activateLanguage(lang);await i18n.changeLanguage(lang);
  const qr=renderToStaticMarkup(<LangProvider><QrClock token="t" qr="RAW-SITE-TOKEN"/></LangProvider>);
  const scanner=renderToStaticMarkup(<LangProvider><CameraScanButton onScan={()=>{}}/></LangProvider>);
  if(lang!=='zh'){
   assert.ok(!CJK.test(qr.replace(/<[^>]+>/g,'')),qr);
   assert.ok(!CJK.test(scanner.replace(/<[^>]+>/g,'')),scanner);
  }
 });
}
test('stored language normalizes tags and survives blocked storage',()=>{
 assert.equal(normalizeLanguage('AR-eg'),'ar');assert.equal(normalizeLanguage('de_DE'),'de');assert.equal(normalizeLanguage('invalid'),'zh');
 const previous=globalThis.localStorage;globalThis.localStorage={getItem(){throw Error('blocked');},setItem(){throw Error('blocked');}};
 assert.equal(savedLanguage(),'zh');assert.equal(persistLanguage('ar'),'ar');globalThis.localStorage=previous;
});
test('numeric and monetary displays preserve values; date-only does not shift',()=>{
 assert.match(formatMoney(1234.5,'de'),/1\.234,50/);assert.match(formatMoney(1234.5,'en'),/1,234\.50/);assert.match(formatMoney(1234.5,'ar'),/€/);
 assert.equal(formatNumber(null,'ar'),'—');assert.equal(formatNumber('bad','de'),'—');assert.equal(formatDate('2026-11-05','de'),'05.11.2026');
 assert.equal(formatDate('bad','de'),'—');assert.equal(businessToday(new Date('2026-11-04T23:30:00Z')),'2026-11-05');
 assert.equal(businessToday(new Date('2026-03-29T22:30:00Z')),'2026-03-30');
 assert.match(formatDate('2026-11-05','ar'),/٢٠٢٦/);
});
test('template values and unknown business data remain verbatim',()=>{
 assert.equal(uiText('未知客户 李明','ar'),'未知客户 李明');
 assert.equal(uiText('{count} 项','de',{count:12}),'12 Anwendungen');
 assert.equal(uiText('登录失败次数过多，请 15 分钟后再试','en'),'Too many failed sign-ins. Try again in 15 minutes.');
 assert.equal(validTranslation('Hello {name}','Hallo'),false);assert.equal(validTranslation('{0} {0}','{0}'),false);
 assert.equal(qrTokenFrom(' RAW-SITE-TOKEN '),'RAW-SITE-TOKEN');
 assert.equal(qrTokenFrom('https://example.test/clock?qr=SITE%2F42'),'SITE/42');
});

test('scanner status isolates values and re-renders failure text in the selected language',()=>{
 const scanned={kind:'scanned',value:'SKU-123/אב'};
 const de=renderToStaticMarkup(scannerStatusContent(scanned,'de'));
 const ar=renderToStaticMarkup(scannerStatusContent(scanned,'ar'));
 assert.ok(de.includes('<bdi>SKU-123/אב</bdi>'));assert.ok(ar.includes('<bdi>SKU-123/אב</bdi>'));
 assert.notEqual(de,ar);assert.ok(!CJK.test(ar.replace(/<[^>]+>/g,'')));
 for(const lang of languages){
  const denied=renderToStaticMarkup(scannerStatusContent({key:'摄像头权限未开启；在浏览器设置里允许摄像头后重试，或用扫描枪 / 手动输入。'},lang));
  const unavailable=renderToStaticMarkup(scannerStatusContent({key:'此页面无法使用摄像头（需要 https）；可用手持扫描枪扫描，或在下方输入。'},lang));
  if(lang!=='zh'){assert.ok(!CJK.test(denied));assert.ok(!CJK.test(unavailable));}
 }
});
test('printing reuses the already-opened window',()=>{
 activateLanguage('ar');let body='',closed=false;
 printBadges([],null,{document:{write:html=>{body=html;},close:()=>{closed=true;}}});assert.ok(closed);assert.ok(body.includes('dir="rtl"'));
});
test('API and both download paths carry display language without changing the payload',async()=>{
 activateLanguage('de');const requests=[];let clicks=0;
 globalThis.fetch=async(path,options)=>{requests.push({path,options});return {ok:true,json:async()=>({ok:true}),blob:async()=>new Blob(['x'])};};
 document.createElement=()=>({click:()=>clicks++});
 const payload={hours:8.5,work_date:'2026-11-05',employee_name:'张三'};
 await api('/fixture',{method:'POST',body:payload});await downloadCsv('/fixture',null);await downloadBlob('/fixture',null);
 assert.deepEqual(JSON.parse(requests[0].options.body),payload);assert.equal(clicks,2);
 for(const r of requests)assert.equal(r.options.headers['Accept-Language'],'de');
});
test('known API errors translate without losing HTTP status',async()=>{
 activateLanguage('ar');globalThis.fetch=async()=>({ok:false,status:409,statusText:'Conflict',json:async()=>({detail:'案件已更新或结束，请刷新'})});
 await assert.rejects(api('/fixture'),e=>e.status===409&&!CJK.test(e.message)&&e.sourceMessage==='案件已更新或结束，请刷新');
});
// Lightweight DOM fixture for asynchronous translation state, not a browser/layout substitute.
class TextNode {constructor(value){this.nodeType=3;this.nodeValue=value;this.parentElement={tagName:'SPAN',closest:()=>null};}}
class Element {constructor(attrs={}){this.nodeType=1;this.tagName='INPUT';this.attrs={...attrs};}getAttribute(k){return this.attrs[k]??null;}setAttribute(k,v){this.attrs[k]=v;}closest(){return null;}}
let nodes=[],callback;
function domFixture(){
 globalThis.Node={TEXT_NODE:3,ELEMENT_NODE:1};globalThis.NodeFilter={SHOW_TEXT:4,SHOW_ELEMENT:1,FILTER_ACCEPT:1,FILTER_REJECT:2};
 globalThis.MutationObserver=class{constructor(cb){callback=cb;}observe(){}disconnect(){}};
 document.body=new Element();document.createTreeWalker=(_root,what)=>{let i=0;const filtered=nodes.filter(n=>what===4?n.nodeType===3:true);return {nextNode:()=>filtered[i++]||null};};
}
test('fallback handles offline switch, live attribute updates, stale fetches and no raw-text uploads',async()=>{
 domFixture();const node=new TextNode('保存'),input=new Element({placeholder:'姓名'});nodes=[node,input];
 let requests=0;globalThis.fetch=async()=>{requests++;throw Error('offline');};
 await setUiLanguage('ar');assert.equal(node.nodeValue,bundledDictionary('ar')['保存']);assert.equal(requests,0);
 await setUiLanguage('de','token');assert.equal(node.nodeValue,'Speichern');assert.equal(requests,1);
 input.attrs.placeholder='电话号码';callback([{type:'attributes',target:input}]);
 await setUiLanguage('zh');assert.equal(node.nodeValue,'保存');assert.equal(input.attrs.placeholder,'电话号码');
 let resolve;globalThis.fetch=()=>new Promise(r=>resolve=r);
 const slow=setUiLanguage('ar','token');await setUiLanguage('en');
 resolve({ok:true,json:async()=>({entries:{保存:'STALE'}})});await slow;assert.equal(node.nodeValue,'Save');
 nodes=[new TextNode('客户姓名 张三 12345')];await setUiLanguage('ar');assert.equal(nodes[0].nodeValue,'客户姓名 张三 12345');
});
// The office catalogue is merged last, so its German replaces the German of a shared (four-language) text on every page, worker
// pages included. Only these deliberate replacements (glossary terms, a full-width bracket, a wrong word) are allowed.
const OFFICE_REPLACES_SHARED_GERMAN = ["仓库 / 经理点上方「仓库待审」页签，逐条点「仓库通过」或「✗」拒绝（写原因）；财务点「财务待审」页签点「财务通过」。多条一起点右上「批量审批」。四眼原则：自己录的不能自己审。", "仓库运营看板", "供应商", "公司（人事 / 经理 / 财务）点该行「查看 / 处理」：派遣的，工人和甲方都确认了就点「三方已确认，确认并结案」；承揽 / 服务的，工人没提异议就点「公司确认并结案」；一方不回复或有差异，按证据填应付 / 可计费工时后点「按证据人工处理」并写处理依据。", "到了、还没派活的人数（实时，不留个人记录；在 WMS 里干活的仓不统计）", "到期提醒", "同事审批", "固定月薪员工", "工人只能看到自己的数据。", "工时、Brutto、SSI、Net 由系统根据员工时薪自动计算", "工资条（已签发", "已停用", "打卡更正", "按柜 (Container)", "政策变更", "自有", "财务通过后变「已过账」，进「结算」和「工资月」；工资月锁定后这里不能再改，要改用该行「历史」看记录并走更正流程。", "转待规则确认", "部门员工权限", "首次未到岗跟进"];
test('the office catalogue replaces the German of shared texts only where that was decided',()=>{
 const shared={};
 for(const name of ['core','domain','verifications','operations-overview','first-attendance','automation','clock-corrections','staff'])
  for(const [k,v] of Object.entries(read(`src/i18n/ui-${name}.json`)))if(v&&v.de)shared[k]=v.de;
 const replaced=Object.keys(OFFICE_DE_ONLY).filter(k=>k in shared&&OFFICE_DE_ONLY[k].de!==shared[k]).sort();
 assert.deepEqual(replaced,[...OFFICE_REPLACES_SHARED_GERMAN].sort());
});
test('office pages in German: dialogs, textarea placeholders, label · code, label：value and stray full-width punctuation',async()=>{
 domFixture();globalThis.fetch=async()=>{throw Error('offline');};
 const shown=[];window.confirm=m=>{shown.push(m);return true;};window.prompt=(m,d)=>{shown.push(m);return d;};
 const area=new Element({placeholder:'工作总结、运营数据、风险与需要协调的事项'});area.tagName='TEXTAREA';
 const colon=new TextNode('：'),bracket=new TextNode('）'),coded=new TextNode('公司资料 · RENTAL579'),colonKey=Object.keys(bundledDictionary('de')).find(k=>k.endsWith('：')&&/^[^{]*[^\s]:$/.test(bundledDictionary('de')[k])),label=new TextNode(colonKey),value=new TextNode('仓库：DO1'),data=new TextNode('张三 · RENTAL579'),mixed=new TextNode('张三 · 公司资料');
 nodes=[area,colon,bracket,coded,label,value,data,mixed];
 await setUiLanguage('de');const de=bundledDictionary('de');
 assert.equal(area.attrs.placeholder,de['工作总结、运营数据、风险与需要协调的事项']);
 assert.equal(colon.nodeValue,': ');assert.equal(bracket.nodeValue,')');
 assert.equal(coded.nodeValue,`${de['公司资料']} · RENTAL579`);
 assert.ok(colonKey);assert.equal(label.nodeValue,`${de[colonKey]} `);
 assert.equal(value.nodeValue,`${(de['仓库：']||de['仓库']).replace(/[:：]\s*$/,'')}: DO1`);
 assert.equal(data.nodeValue,'张三 · RENTAL579');   // a name is data: left as it is
 assert.equal(mixed.nodeValue,`张三 · ${de['公司资料']}`);
 window.confirm('怎么处理的？');window.prompt('怎么处理的？','');assert.deepEqual(shown,[de['怎么处理的？'],de['怎么处理的？']]);
 await setUiLanguage('zh');window.confirm('怎么处理的？');assert.equal(shown.at(-1),'怎么处理的？');
 assert.equal(coded.nodeValue,'公司资料 · RENTAL579');assert.equal(colon.nodeValue,'：');assert.equal(area.attrs.placeholder,'工作总结、运营数据、风险与需要协调的事项');
});

test('Arabic cardinal forms handle zero, singular, dual, few and many',()=>{
 assert.equal(formatCount(0,'apps','ar'),'لا توجد تطبيقات');
 assert.equal(formatCount(1,'apps','ar'),'تطبيق واحد');
 assert.equal(formatCount(2,'apps','ar'),'تطبيقان');
 assert.equal(formatCount(3,'apps','ar'),'٣ تطبيقات');
 assert.equal(formatCount(11,'apps','ar'),'١١ تطبيقاً');
 assert.equal(formatCount(1,'apps','de'),'1 Anwendung');
 assert.equal(formatCount(2,'apps','en'),'2 apps');
});

// Loaded worker views exercise statuses, notes and numbers that empty-page tests miss.
for (const lang of languages) {
 test(`${lang}: populated worker records and payslips localize labels while retaining evidence`, async () => {
  activateLanguage(lang); await i18n.changeLanguage(lang);
  const noop = () => {};
  const statements = ['issued', 'confirmed', 'disputed', 'superseded'].map((status, id) => ({id, status,
   period:'2026-10',total_hours:173.5,work_days:21,revision:2,worker_note:'张三 <原始备注>',resolution_note:'原始答复',resolved_by:'HR-01'}));
  const records = { total_hours:173.5, timesheets:['draft','wh_pending','fin_pending','booked','rejected'].map((approval_status,id)=>({id,approval_status,work_date:'2026-10-05',warehouse_code:'MG-01',start_time:'08:00',end_time:'16:30',break_minutes:30,hours:8,reject_reason:'原始理由'})),
   clock_events:['gps','qr','qr_gps','leader','kiosk','unknown'].map((clock_method,id)=>({id,clock_method,work_date:'2026-10-05',clock_type:id%2?'out':'in',clock_time:'08:00',warehouse_code:'MG-01',recorded_by:'USER-1'})) };
  const source = JSON.stringify({statements,records});
  const views = [<WorkTimeView {...{statements,records}} month="2026-10" setMonth={noop} confirm={noop} dispute={noop} exportCsv={noop} viewPdf={noop}/>,
   <WorkTimeView statements={[]} records={{timesheets:[],clock_events:[],total_hours:0}} month="2026-10"/>,
   <PayslipList list={[{id:1,period:'2026-10',payout:1234.5,gross:2000,work_days:21,total_hours:173.5,has_statutory:false}]} onOpen={noop}/>,
   <PayslipList list={[]} onOpen={noop}/>];
  const output = views.map(view=>renderToStaticMarkup(<LangProvider>{view}</LangProvider>));
  assert.ok(output[0].includes('张三 &lt;原始备注&gt;'));
  assert.ok(output[0].includes('<bdi>MG-01</bdi>'));
  assert.ok(output[0].includes('<bdi>08:00</bdi>'));
  assert.ok(output[2].includes(formatMoney(1234.5,lang)));
  for (const html of output) if(lang!=='zh') {
   const visible=html.replace(/<[^>]+>/g,'').replaceAll('张三 &lt;原始备注&gt;','').replaceAll('原始答复','');
   assert.ok(!CJK.test(visible),visible.match(/.{0,30}[\u3400-\u9fff].{0,45}/g)?.join('\n'));
  }
  assert.equal(JSON.stringify({statements,records}),source);
 });
}

test('worker, badge and QR workflow strings include native dialogs and dynamic states',()=>{
 const files=['src/pages/MyPayslips.jsx','src/pages/MyWorkTime.jsx','src/components/BadgeCards.jsx','src/components/QrClock.jsx','src/components/CameraScanButton.jsx','src/pages/MyJobs.jsx','src/pages/WorkerMobilePortal.jsx','src/i18n/worker.js'];
 for(const file of files){
  const ast=parse(fs.readFileSync(file,'utf8'),{sourceType:'module',plugins:['jsx']});
  const strings=[];
  const visit=node=>{
   if(!node||typeof node!=='object')return;
   if(node.type==='StringLiteral'&&CJK.test(node.value))strings.push(node.value);
   if(node.type==='JSXText')assert.ok(!CJK.test(node.value),`${file}: hardcoded JSX ${node.value}`);
   if(node.type==='TemplateElement')assert.ok(!CJK.test(node.value.raw),`${file}: untranslated template ${node.value.raw}`);
   for(const [k,value] of Object.entries(node))if(!['loc','comments','leadingComments','trailingComments','innerComments'].includes(k)){
    if(Array.isArray(value))value.forEach(visit);else if(value&&typeof value==='object')visit(value);
   }
  };visit(ast);
  for(const source of strings)for(const lang of languages.filter(l=>l!=='zh')){
   assert.ok(validTranslation(source,UI_CATALOG[source]?.[lang]),`${file}: ${lang}: ${source}`);
  }
 }
});

test('correction case isolates identifiers and time ranges in bidirectional text',()=>{
 const source=fs.readFileSync('src/pages/ClockCorrectionCases.jsx','utf8');
 assert.ok(source.includes('<bdi>{detail.proposal.start}–{detail.proposal.end}</bdi>'));
 assert.ok(source.includes('<bdi>{e.actor}</bdi>'));
});

test('PDF preview and file download send locale without altering routes or payloads',async()=>{
 activateLanguage('ar');const requests=[];const opened={location:null,close(){}};
 const previousOpen=window.open, previousTimeout=globalThis.setTimeout;
 window.open=()=>opened;globalThis.setTimeout=()=>0;
 globalThis.fetch=async(path,options)=>{requests.push({path,options});return {ok:true,blob:async()=>new Blob(['PDF'])};};
 document.createElement=()=>({click(){}});
 try{
  await openFile('/api/v1/finance/my/payslips/7/pdf',null);
  await saveFile('/api/v1/work-time/statements/7/pdf','token','statement.pdf');
  assert.equal(requests[0].path,'/api/v1/finance/my/payslips/7/pdf?inline=true');
  assert.equal(requests[0].options.headers['Accept-Language'],'ar');
  assert.equal(requests[0].options.headers.Authorization,undefined);
  assert.equal(requests[1].options.headers.Authorization,'Bearer token');
  assert.equal(requests[1].options.headers['Accept-Language'],'ar');
 }finally{window.open=previousOpen;globalThis.setTimeout=previousTimeout;}
});

// Loaded workflow coverage: keep business text verbatim while translating controls.
import WorkerMobilePortal, { FeedbackView, feedbackPayload } from '../src/pages/WorkerMobilePortal.jsx';
import { JobsView, JobsContent } from '../src/pages/MyJobs.jsx';
import { parseWorkQuantity, quantityPrompt, pauseLabel } from '../src/i18n/worker.js';
import Verifications, { SourceSummary, verificationPayload } from '../src/pages/Verifications.jsx';
import ProcessGuide from '../src/components/ProcessGuide.jsx';
import { DashboardView } from '../src/pages/Dashboard.jsx';
import { LiveBoardView } from '../src/pages/LiveBoard.jsx';
import { WorkStatsView } from '../src/pages/WorkStats.jsx';
import { Mosaic, Ring } from '../src/components/viz/index.jsx';
const taskFixture = {id:71,title:'Task ABC-12',op_label:'Packing',reference_no:'REF-7',unit:'件',done_qty:12.5,planned_qty:100,progress:.125,time_used:.5,crew_working:2,due_at:'2026-11-06T14:00:00Z'};
const jobsFixture = {jobs:[taskFixture,{...taskFixture,id:72,title:'Task 2',risk:'overdue',assigned:true}],active_job_id:71,active_since:'2026-11-06T10:00:00Z',on_site:{warehouse_code:'MG-1',since:'08:00:00'},pause_reasons:{waiting_release:'等甲方放行 / 工单',equipment:'设备故障'}};
const feedbackFixture = {recipients:[{id:12,display_name:'Leader ABC',kind:'supervisor'}],recipientId:'12',title:'Hours ABC',content:'Please review 08:30–17:00',sent:[{id:1,title:'Hours ABC',content:'Please review 08:30–17:00',status:'read',recipients:[{user_id:12,display_name:'Leader ABC',status:'acknowledged',response:'Review REF-7'}]}],busy:false,loading:false,loadError:false};
const plain = html => html.replace(/<select[^>]*class="[^"]*lang-sw[^\"]*"[^>]*>[\s\S]*?<\/select>/g,'').replace(/<[^>]+>/g,'');
for (const lang of languages) {
 test(`${lang}: populated jobs, pause reasons, badge and feedback states localize`, async()=>{
  activateLanguage(lang);await i18n.changeLanguage(lang);
  const badge={name:'Worker ABC',emp_no:'EMP-42',badge_code:'RAW-TOKEN-42',qr_svg:'<svg/>'};
  const views=[<JobsView d={jobsFixture} pauseFor={taskFixture} badge={badge} wms={[{instance_id:2,warehouse_code:'MG-1',warehouse_name:'Site ABC',here_today:true}]} />,
    <JobsView d={{jobs:[],on_site:null}}/>, <JobsView d={{jobs:[],on_site:jobsFixture.on_site}}/>,
    <FeedbackView {...feedbackFixture}/>,<FeedbackView {...feedbackFixture} loadError notice="反馈已发送。"/>,
    <FeedbackView {...feedbackFixture} sendError="收件人超出当前组织范围"/>,
    <WorkerMobilePortal user={{role:'worker',display_name:'Worker ABC'}}/>];
  for(const view of views){
   const html=renderToStaticMarkup(<MemoryRouter initialEntries={['/worker-feedback']}><LangProvider>{view}</LangProvider></MemoryRouter>);
   if(lang!=='zh')assert.ok(!CJK.test(plain(html)),plain(html));
  }
  const html=renderToStaticMarkup(<LangProvider><JobsView d={jobsFixture} badge={badge}/></LangProvider>);
  assert.ok(html.includes('<bdi>MG-1</bdi>'));assert.ok(html.includes('<bdi>Task ABC-12</bdi>'));assert.ok(html.includes('RAW-TOKEN-42'));
  assert.ok(html.includes(formatNumber(12.5,lang)));
 });
}
test('worker quantity input accepts Arabic digits without corrupting submitted numbers',()=>{
 for(const [input,expected] of [['١٢٫٥',12.5],['۱۲٫۵',12.5],['12,5',12.5],['12.5',12.5],[' 0 ',0],['',0]]) assert.equal(parseWorkQuantity(input),expected);
 for(const input of [null,'-2','NaN','Infinity','1e3','1,234.5','١٬٢٣٤','1 000','0x10','9007199254740992']) assert.equal(parseWorkQuantity(input),undefined,input);
 for(const lang of languages){assert.ok(quantityPrompt('finish','RAW-Unit/אב',lang).includes('\u2068RAW-Unit/אב\u2069'));assert.equal(pauseLabel('custom','RAW-Reason',lang),'RAW-Reason');}
});
function elements(tree) {
 if(!tree||typeof tree!=='object')return [];
 if(Array.isArray(tree))return tree.flatMap(elements);
 return [tree,...elements(tree.props?.children)];
}
test('actual job action callbacks keep IDs, pause enums, scan values and numeric payloads across locales',()=>{
 const savedConfirm=window.confirm;window.confirm=()=>true;
 try{for(const lang of languages){
  const calls=[],scans=[];
  const tree=JobsContent({d:jobsFixture,lang,pauseFor:taskFixture,askQty:()=>parseWorkQuantity('١٢٫٥'),act:(...args)=>calls.push(args),setPauseFor:()=>{},setQr:q=>scans.push(q)});
  const els=elements(tree),buttons=els.filter(e=>e.type==='button');
  const click=label=>{const button=buttons.find(e=>e.props.children?.some?.(x=>x===uiText(label,lang))||e.props.children===uiText(label,lang));assert.ok(button,label);button.props.onClick();};
  click('报数量');click('我的部分完成');click('整个任务完成');click('等甲方放行 / 工单');
  assert.deepEqual(calls.map(([job,action,body])=>[job.id,action,body]),[[71,'progress',{qty:12.5}],[71,'finish',{qty:12.5}],[71,'finish',{qty:12.5,finish_job:true}],[71,'pause',{reason:'waiting_release'}]]);
  els.find(e=>e.type===CameraScanButton).props.onScan('https://site.test/?qr=RAW%2F42');assert.deepEqual(scans,['RAW/42']);
 }}finally{window.confirm=savedConfirm;}
});
test('feedback rerender retains draft, recipient values and verbatim user data',async()=>{
 const raw={...feedbackFixture,title:'检查 ABC',content:'请核对 08:30–17:00',sent:[{id:1,title:'保存',content:'确认 工时 ABC',status:'read',recipients:[{user_id:12,display_name:'张三',status:'acknowledged',response:'保存原文'}]}]};
 for(const lang of ['ar','de']){
  activateLanguage(lang);await i18n.changeLanguage(lang);
  const html=renderToStaticMarkup(<LangProvider><FeedbackView {...raw}/></LangProvider>);
  assert.ok(html.includes('value="检查 ABC"'));assert.ok(html.includes('请核对 08:30–17:00'));assert.ok(html.includes('value="12" selected=""'));assert.ok(html.includes('<bdi>保存</bdi>'));assert.ok(html.includes('保存原文'));
  assert.deepEqual(feedbackPayload('12',raw.title,raw.content),{report_type:'feedback',title:'检查 ABC',content:'请核对 08:30–17:00',priority:'normal',recipient_user_ids:[12]});
 }
});
test('feedback saved and refresh-error states remain distinguishable from empty history',async()=>{
 activateLanguage('en');await i18n.changeLanguage('en');
 const html=renderToStaticMarkup(<LangProvider><FeedbackView {...feedbackFixture} sent={[]} loadError notice="反馈已发送。"/></LangProvider>);
 assert.ok(html.includes('Your feedback has been sent.'));assert.ok(html.includes('Feedback could not be loaded.'));assert.ok(!html.includes('You have not sent any feedback yet.'));
});

for (const lang of languages) {
 test(`${lang}: verification page, source values and shared process controls localize`, async()=>{
  activateLanguage(lang);await i18n.changeLanguage(lang);
  const item={kind:'piece',source_snapshot:{reported_qty:12.5,unit:'RAW-Unit/אב',task_ref:'REF-7/张三'}};
  const page=renderToStaticMarkup(<LangProvider><Verifications token="token" user={{role:'admin'}}/></LangProvider>);
  const guide=renderToStaticMarkup(<LangProvider><ProcessGuide title="三方核验的流程" page="三方核验" steps={[{label:'待工人确认',sub:uiText('{count} 条',lang,{count:2}),state:'cur',help:'提出异议时请写明原因'}]}/></LangProvider>);
  const summary=renderToStaticMarkup(<LangProvider><SourceSummary item={item}/></LangProvider>);
  assert.ok(summary.includes('RAW-Unit/אב'));assert.ok(summary.includes('REF-7/张三'));assert.ok(summary.includes('<bdi>'));
  if(lang!=='zh'){
   assert.ok(!CJK.test(plain(page)),plain(page));
   assert.ok(!CJK.test(plain(guide)),plain(guide));
   assert.ok(!CJK.test(plain(summary).replace('REF-7/张三','')),plain(summary));
  }
 });
}

test('verification payload accepts Arabic digits while preserving field names and bounds',()=>{
 assert.deepEqual(verificationPayload({actual_hours:'٨٫٥',break_minutes:'۳۰',completed_qty:12.5}),{actual_hours:8.5,break_minutes:30,completed_qty:12.5});
 assert.throws(()=>verificationPayload({actual_hours:'٢٥'}),/允许范围/);
 assert.throws(()=>verificationPayload({completed_qty:'١٬٠٠٠'}),/千位分隔符/);
});

test('verification and shared flow UI strings have four-language catalog entries',()=>{
 const files=['src/pages/Verifications.jsx','src/components/ProcessGuide.jsx','src/components/Flow.jsx','src/components/Assistant.jsx'];
 for(const file of files){
  const ast=parse(fs.readFileSync(file,'utf8'),{sourceType:'module',plugins:['jsx']});
  const strings=[];
  const visit=node=>{
   if(!node||typeof node!=='object')return;
   if(node.type==='StringLiteral'&&CJK.test(node.value))strings.push(node.value);
   if(node.type==='JSXText')assert.ok(!CJK.test(node.value),`${file}: hardcoded JSX ${node.value}`);
   if(node.type==='TemplateElement')assert.ok(!CJK.test(node.value.raw),`${file}: untranslated template ${node.value.raw}`);
   for(const [k,value] of Object.entries(node))if(!['loc','comments','leadingComments','trailingComments','innerComments'].includes(k)){
    if(Array.isArray(value))value.forEach(visit);else if(value&&typeof value==='object')visit(value);
   }
  };visit(ast);
  for(const source of strings)for(const target of languages.filter(value=>value!=='zh')) assert.ok(validTranslation(source,UI_CATALOG[source]?.[target]),`${file}: ${target}: ${source}`);
 }
});

const overviewFixture = {
 stats:{active_employees:12,pending_timesheets:2,current_month_hours:173.5,month_over_month_change_pct:5.2,total_suppliers:3,total_warehouses:2},
 charts:{monthly_hours:[{label:'2026-10',value:160}],monthly_amount:[{label:'2026-10',value:4200}],warehouse_distribution:[{label:'仓 A/אב',value:12.5}],biz_line_distribution:[{label:'承揽/包装',value:9.5}]},
 margin:{has_data:true,by_period:[{period:'2026-10',revenue:12000,profit:2300,margin:19.2}]},
 referralSummary:{total:4,active:2,completed:1,this_month:1,total_paid:500,total_pending:200},
 commissionSummary:{total:3,active:2,tier_breakdown:{gold:2},total_paid:800,total_pending:100},
 dispatchSummary:{demand_by_status:{open:1,recruiting:2,filled:3,closed:4},open_headcount:5,matched_count:4,fill_rate:80,talent_total:7,talent_by_status:{available:1,contacted:2,interviewing:3,hired:1}},
};
const liveFixture = {generated_at:'2026-11-06T14:00:00Z',warehouses:[{warehouse_code:'WH-אב',name:'仓一/אב',on_site:4,working:3,idle:1,jobs_active:1,risk:{overdue:1,risk:0,stalled:0},pulse:[2,0,0],jobs:[{id:71,title:'任务 ABC/张',op_label:'包装/אב',reference_no:'REF-7/אב',client:'客户甲',status:'active',risk:'overdue',crew_working:2,crew_total:3,done_qty:12.5,planned_qty:20,progress:.625,time_used:.8,due_at:'2026-11-06T14:30:00Z'}]}]};
const statsFixture = {date_from:'2026-11-01',date_to:'2026-11-06',total:{jobs_done:6,on_time_rate:.9,qty:1250.5,job_hours:40.5,clock_hours:48,utilization:.84375},
 warehouses:[{warehouse_code:'WH-אב',jobs_done:6,on_time_rate:.9,qty:1250.5,job_hours:40.5,clock_hours:48,utilization:.84375}],
 operations:[{operation:'包装/אב',jobs_done:6,qty:1250.5,job_hours:40.5,uph:30.9,standard_uph:32}],
 days:[{day:'2026-11-06',job_hours:8.5,clock_hours:9,jobs_done:2}],pauses:[{reason:'等货/אב',minutes:25}]};

for (const lang of languages) {
 test(`${lang}: populated operations overview keeps source data and localizes summaries`, async()=>{
  activateLanguage(lang);await i18n.changeLanguage(lang);
  const snapshot=JSON.stringify({overviewFixture,liveFixture,statsFixture});
  const views=[
   <DashboardView {...overviewFixture} user={{role:'admin'}}/>,
   <LiveBoardView data={liveFixture} boxRef={{current:null}}/>,
   <WorkStatsView data={statsFixture}/>,
  ];
  const html=views.map(view=>renderToStaticMarkup(<LangProvider>{view}</LangProvider>)).join('\n');
  const viz=renderToStaticMarkup(<LangProvider><><Ring parts={[{label:'RAW/אב',value:2}]}/><Mosaic items={[{label:'RAW/אב',value:2}]}/></></LangProvider>);
  assert.ok(html.includes('仓 A/אב'));assert.ok(html.includes('REF-7/אב'));assert.ok(html.includes('包装/אב'));assert.ok(html.includes('<bdi>WH-אב</bdi>'));
  assert.ok(html.includes(formatNumber(1250.5,lang,{maximumFractionDigits:1})));
  assert.ok(html.includes('width:84%'));
  assert.ok(viz.includes('<span dir="auto"><bdi>RAW/אב</bdi></span>'));assert.ok(viz.includes('<b><bdi>RAW/אב</bdi></b>'));
  assert.equal(JSON.stringify({overviewFixture,liveFixture,statsFixture}),snapshot);
  if(lang!=='zh'){
   const visible=plain(html).replaceAll('仓 A/אב','').replaceAll('承揽/包装','').replaceAll('仓一/אב','').replaceAll('任务 ABC/张','').replaceAll('包装/אב','').replaceAll('客户甲','').replaceAll('等货/אב','');
   assert.ok(!CJK.test(visible),visible.match(/.{0,30}[\u3400-\u9fff].{0,45}/g)?.join('\n'));
  }
 });
}

test('operations overview, first attendance and shared visualization strings have four-language catalog entries',()=>{
 const files=['src/pages/Dashboard.jsx','src/pages/LiveBoard.jsx','src/pages/WorkStats.jsx','src/components/viz/index.jsx','src/components/FirstAttendanceCases.jsx'];
 for(const file of files){
  const ast=parse(fs.readFileSync(file,'utf8'),{sourceType:'module',plugins:['jsx']});
  const strings=[];
  const visit=node=>{
   if(!node||typeof node!=='object')return;
   if(node.type==='StringLiteral'&&CJK.test(node.value))strings.push(node.value);
   if(node.type==='JSXText')assert.ok(!CJK.test(node.value),`${file}: hardcoded JSX ${node.value}`);
   if(node.type==='TemplateElement')assert.ok(!CJK.test(node.value.raw),`${file}: untranslated template ${node.value.raw}`);
   for(const [key,value] of Object.entries(node))if(!['loc','comments','leadingComments','trailingComments','innerComments'].includes(key)){
    if(Array.isArray(value))value.forEach(visit);else if(value&&typeof value==='object')visit(value);
   }
  };visit(ast);
  for(const source of strings)for(const target of languages.filter(value=>value!=='zh')) assert.ok(validTranslation(source,UI_CATALOG[source]?.[target]),`${file}: ${target}: ${source}`);
 }
});

const firstCase = {id:91,employee_id:7,contract_id:22,version:3,state:'hr_review',scheduled_at:'2026-11-06T08:00:00+01:00',location:'仓库/אב',verification_basis:'现场核实',instruction_reference:'通知/AB',events:[{version:1,action:'opened',actor:'HR/אב',recorded_at:'2026-11-06T09:00:00Z',note:'原始说明',evidence_refs:['document:42']},{version:2,action:'resolved',actor:'HR/אב',recorded_at:'2026-11-06T10:00:00Z',note:'原始说明',outcome:'later_attendance_agreed',agreement_reference:'安排/AB'}]};
for(const lang of languages) {
 test(`${lang}: first-attendance records preserve evidence and localize open and resolved controls`,async()=>{
  activateLanguage(lang);await i18n.changeLanguage(lang);
  const rows=[firstCase,{...firstCase,id:92,state:'resolved',outcome:'attended',actual_attendance_at:'2026-11-06T10:00:00Z'}];
  const snapshot=JSON.stringify(rows);
  const html=renderToStaticMarkup(<LangProvider><CaseList rows={rows} user={{role:'hr'}} documents={[{id:42,title:'档案/אב'}]}/></LangProvider>);
  for(const value of ['仓库/אב','现场核实','通知/AB','原始说明','安排/AB','document:42','档案/אב'])assert.ok(html.includes(value),value);
  assert.ok(html.includes('<bdi>HR/אב</bdi>'));assert.ok(html.includes('dir="auto"'));assert.ok(html.includes(uiText('重开案件',lang)));assert.ok(html.includes('value="transition"'));
  assert.equal(JSON.stringify(rows),snapshot);
  if(lang!=='zh')assert.ok(!CJK.test(plain(html).replaceAll('仓库/אב','').replaceAll('现场核实','').replaceAll('通知/AB','').replaceAll('原始说明','').replaceAll('安排/AB','').replaceAll('档案/אב','')));
 });
}
test('first-attendance UI excludes non-HR and respects explicit read/write/approve permissions',()=>{
 for(const role of ['mgr','worker','fin','sup','client']) {
  const user={role,permissions:['*']};assert.equal(canReadCases(user),false);
  assert.equal(renderToStaticMarkup(<LangProvider><FirstAttendanceCases employeeId={7} user={user}/><CaseList rows={[firstCase]} user={user}/></LangProvider>),'');
 }
 const render=permissions=>renderToStaticMarkup(<LangProvider><CaseList rows={[firstCase,{...firstCase,id:92,state:'resolved'}]} user={{role:'hr',permissions}}/></LangProvider>);
 const read=['personnel.read','employees.read'];
 assert.ok(!render(read).includes('<form'));
 const note=render([...read,'employees.write']);assert.equal((note.match(/<form/g)||[]).length,1);assert.ok(!note.includes('value="transition"'));
 assert.equal((render([...read,'employees.write','personnel.approve']).match(/<form/g)||[]).length,2);
 assert.equal(render(['employees.read','employees.write']),'');
});
test('first-attendance payloads preserve exact timezone and send only case fields',()=>{
 const input={contract_id:'22',scheduled_at:'2026-11-06T08:00:00+01:00',location:' 仓 A ',verification_basis:' 核实 ',instruction_reference:' 通知 ',actor:'forged',employer_id:888};
 assert.deepEqual(intakeBody(7,input),{employee_id:7,contract_id:22,scheduled_at:input.scheduled_at,location:'仓 A',verification_basis:'核实',instruction_reference:'通知'});
 for(const patch of [{contract_id:''},{scheduled_at:'2026-11-06T08:00:00'},{verification_basis:' '}])assert.throws(()=>intakeBody(7,{...input,...patch}));
 assert.deepEqual(commandBody(firstCase,'notes',{kind:'evidence_received',text:' 收件 ',document_ids:['42']}),{expected_version:3,kind:'evidence_received',note:'收件',document_ids:[42]});
 assert.deepEqual(commandBody(firstCase,'reopen',{text:' 补件 ',outcome:'attended',actual_attendance_at:'bad'}),{expected_version:3,reason:'补件'});
 const fields={text:'说明',target:'resolved',outcome:'attended',actual_attendance_at:'2026-11-06T09:00:00+01:00',agreement_reference:'old'};
 assert.deepEqual(commandBody(firstCase,'transition',fields),{expected_version:3,reason:'说明',target:'resolved',outcome:'attended',actual_attendance_at:fields.actual_attendance_at});
 assert.deepEqual(commandBody(firstCase,'transition',{...fields,outcome:'later_attendance_agreed'}),{expected_version:3,reason:'说明',target:'resolved',outcome:'later_attendance_agreed',agreement_reference:'old'});
 assert.deepEqual(commandBody(firstCase,'transition',{...fields,outcome:'termination_referred'}),{expected_version:3,reason:'说明',target:'resolved',outcome:'termination_referred'});
 assert.throws(()=>commandBody(firstCase,'transition',{...fields,actual_attendance_at:'2026-11-06T09:00:00'}));
 assert.throws(()=>commandBody(firstCase,'reopen',{text:' '}));
});
test('first-attendance write gate rejects simultaneous writes and preserves draft callbacks on failure/stale results',async()=>{
 const gate=caseWriteGate();let calls=0,saved=0,release;
 const first=gate(()=>{calls++;return new Promise(resolve=>{release=resolve;});},()=>{saved++;});
 assert.equal(await gate(async()=>{calls++;},()=>{saved++;}),false);assert.equal(calls,1);
 release({id:91});assert.equal(await first,true);assert.equal(saved,1);
 await assert.rejects(gate(async()=>{throw Object.assign(Error('conflict'),{status:409});},()=>{saved++;}),/conflict/);assert.equal(saved,1);
 assert.equal(await gate(async()=>null,()=>{saved++;}),false);assert.equal(saved,1);
 assert.equal(await gate(async()=>({id:91}),()=>{saved++;}),true);assert.equal(saved,2);
});
