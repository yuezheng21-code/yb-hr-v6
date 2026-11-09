import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import { createRequire } from 'node:module';
import { transformSync } from 'esbuild';
import { renderToStaticMarkup } from 'react-dom/server';
import React from 'react';
import * as helper from '../src/components/clockCorrectionForm.js';
import * as locale from '../src/i18n/locale.js';
const { correctionRequest, sendCorrection, canAcknowledge } = helper;
const form = { kind:'add',clock_type:'out',work_date:'2026-11-08',clock_time:'00:20',warehouse_code:' wh1 ',day_offset:'1',time_fold:'',event_id:'999',reason:' missed clock out ',employee_id:888,status:'applied',source:'leader' };
test('night shift keeps shift date and offset, excludes employee/source/status and stale original ID',()=>{
  assert.deepEqual(correctionRequest(form),{kind:'add',clock_type:'out',work_date:'2026-11-08',clock_time:'00:20',warehouse_code:'WH1',day_offset:1,reason:'missed clock out'});
});
test('void original ID and DST fold are explicit numbers',()=>{
  const r=correctionRequest({...form,kind:'void',event_id:'42',time_fold:'1'});assert.equal(r.event_id,42);assert.equal(r.time_fold,1);
});
test('invalid form inputs never send',async()=>{
  let calls=0;
  for(const patch of [{reason:'   no '},{kind:'void',event_id:''},{kind:'void',event_id:'1.5'},{day_offset:'2'},{time_fold:'2'},{clock_type:'admin'},{clock_time:'24:30'},{warehouse_code:''}])await assert.rejects(sendCorrection(async()=>{calls++;},'A','request',{form:{...form,...patch}}));
  assert.equal(calls,0);
});
test('request uses the existing worker endpoint and correct token, no privilege override',async()=>{
  const calls=[];await sendCorrection(async(...args)=>{calls.push(args);return{id:7};},'A','request',{form});
  assert.equal(calls.length,1);assert.equal(calls[0][0],'/api/v1/clock/corrections/request');assert.equal(calls[0][1].token,'A');assert.equal(calls[0][1].method,'POST');assert.equal(calls[0][1].body.employee_id,undefined);
});
test('confirm and object use correction ID and correct bodies',async()=>{
  const calls=[],api=async(...args)=>{calls.push(args);return{id:7};},row={id:7,status:'applied',worker_status:'pending'};
  await sendCorrection(api,'A','confirm',{row});await sendCorrection(api,'A','object',{row,reason:'  wrong punch  '});
  assert.equal(calls[0][0],'/api/v1/clock/corrections/7/confirm');assert.equal(calls[0][1].body,undefined);
  assert.equal(calls[1][0],'/api/v1/clock/corrections/7/object');assert.deepEqual(calls[1][1].body,{reason:'wrong punch'});
});
test('unapproved or completed feedback cannot be acknowledged',async()=>{
  let calls=0;for(const row of [{id:1,status:'pending_approval',worker_status:'pending'},{id:1,status:'applied',worker_status:'confirmed'}]){
    assert.equal(canAcknowledge(row),false);await assert.rejects(sendCorrection(async()=>{calls++;},'A','confirm',{row}));
  }assert.equal(calls,0);
});
test('409 propagates once without retry; undefined 401 response is never success',async()=>{
  let calls=0;const err=Object.assign(new Error('locked'),{status:409});
  await assert.rejects(sendCorrection(async()=>{calls++;throw err;},'A','request',{form}),e=>e===err);assert.equal(calls,1);
  await assert.rejects(sendCorrection(async()=>undefined,'A','request',{form}),/unknown/);
});
const require=createRequire(import.meta.url);let lang='en';
const source=fs.readFileSync(new URL('../src/components/ClockCorrections.jsx',import.meta.url),'utf8');
const compiled=transformSync(source,{loader:'jsx',format:'cjs',jsx:'automatic'}).code;
const module={exports:{}};
vm.runInNewContext(compiled,{module,exports:module.exports,require:name=>{
  if(name==='../services/api.js')return{api:()=>{throw new Error('SSR must not send requests');}};
  if(name==='../context/LangContext.jsx')return{useLang:()=>({lang})};
  if(name==='../i18n/locale.js')return locale;
  if(name==='./clockCorrectionForm.js')return helper;
  return require(name);
}});
const {TEXT,default:Panel,WorkerCorrections}=module.exports;
test('four languages have every displayed message',()=>{
  const keys=Object.keys(TEXT.zh).sort();for(const language of ['de','en','ar'])assert.deepEqual(Object.keys(TEXT[language]).sort(),keys);
  for(const t of Object.values(TEXT))for(const value of Object.values(t))assert.ok(value.trim());
});
for(const language of ['zh','de','en','ar'])test(`real React SSR: ${language} form and business boundaries`,()=>{
  lang=language;const html=renderToStaticMarkup(React.createElement(WorkerCorrections,{token:'A'}));
  assert.ok(html.includes(TEXT[language].title));assert.ok(html.includes(TEXT[language].help));assert.ok(html.includes('type="date"'));assert.ok(html.includes('type="time"'));
  assert.ok(html.includes(`dir="${language==='ar'?'rtl':'ltr'}"`));assert.ok(html.includes('role="status"'));assert.ok(!html.includes('undefined'));
});
test('role gate and different token/user IDs produce fresh keyed subtrees',()=>{
  assert.equal(Panel({token:'A',user:{id:1,role:'hr'}}),null);
  const key=(token,id)=>Panel({token,user:{id,username:'worker',role:'worker'}}).key;
  assert.notEqual(key('A',1),key('B',1));assert.notEqual(key('A',1),key('A',2));
});
