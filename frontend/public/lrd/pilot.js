/* 试点后台：学员档案、进度同步、看板数据。只在大厅（index.html）里运行。
   数据存在本游戏的共享数据库里，路径 pilot/<学员id>，只有游戏的所有者和编辑者能读写。 */
(function(){
"use strict";
var KEYS=['lrd_run1','lrd_onb','lrd_pass','lrd_daily','lrd_assess_hist','lrd_hr_save5','lrd_ctl'];
var db=null,user=null,ready=false,canWrite=false,listeners=[];
function ls(k){try{return localStorage.getItem(k)}catch(e){return null}}
function lsSet(k,v){try{if(v==null)localStorage.removeItem(k);else localStorage.setItem(k,v)}catch(e){}}
function J(k){try{return JSON.parse(ls(k)||'null')}catch(e){return null}}
function today(){var d=new Date();return d.getFullYear()+'-'+('0'+(d.getMonth()+1)).slice(-2)+'-'+('0'+d.getDate()).slice(-2)}
function dayOf(t){var d=new Date(t);return d.getFullYear()+'-'+('0'+(d.getMonth()+1)).slice(-2)+'-'+('0'+d.getDate()).slice(-2)}
function emit(){listeners.forEach(function(f){try{f()}catch(e){}})}
// 从本机进度算出摘要
function summary(){
  var onb=J('lrd_onb')||{},pass=J('lrd_pass')||{},run=J('lrd_run1')||{},daily=J('lrd_daily')||{},ah=J('lrd_assess_hist')||[];
  var ch=onb.ch||{},chPass=Object.keys(ch).filter(function(k){return ch[k]&&ch[k].pass});
  var days={};Object.keys(daily).forEach(function(k){var s=String(k);days[s.slice(0,4)+'-'+s.slice(4,6)+'-'+s.slice(6,8)]=1});
  (pass.hist||[]).forEach(function(h){days[dayOf(h.t)]=1});
  var me=J('lrd_pmeta')||{};(me.days||[]).forEach(function(d){days[d]=1});
  var best=0;Object.keys(daily).forEach(function(k){best=Math.max(best,daily[k].best||0)});
  var lastA=ah.length?ah[ah.length-1]:null;
  return {onb:chPass.length,onbIds:chPass,onbLang:onb.lang||'',cards:Object.keys(pass.cards||{}),xp:pass.xp||0,lv:Math.min(20,Math.floor((pass.xp||0)/100)+1),
    quiz:pass.quiz?{score:pass.quiz.score,passed:!!pass.quiz.passed}:null,daily:{best:best,n:Object.keys(daily).length},
    career:{g:run.g||'',month:run.month||0,kpi:(run.kpi||[]).slice(-6),ach:Object.keys(run.ach||{}).length},
    assess:lastA?{total:lastA.total,L:lastA.L,red:lastA.red||0}:null,days:Object.keys(days).sort().slice(-60)};
}
function blob(){var o={};KEYS.forEach(function(k){var v=ls(k);if(v!=null)o[k]=v});return o}
function touchDay(){var m=J('lrd_pmeta')||{};m.days=m.days||[];var t=today();if(m.days.indexOf(t)<0){m.days.push(t);m.days=m.days.slice(-60);lsSet('lrd_pmeta',JSON.stringify(m))}}
var P={
  pid:function(){return ls('lrd_pid')||''},
  meta:function(){return J('lrd_pinfo')||null},
  ready:function(){return ready},online:function(){return !!(db&&canWrite)},
  on:function(f){listeners.push(f)},
  summary:summary,
  init:function(){
    if(!window.claude||!claude.use){ready=true;emit();return}
    var to=setTimeout(function(){ready=true;emit()},10000);
    Promise.all([claude.use('db'),claude.use('user')]).then(function(r){db=r[0];user=r[1];
      var c=user&&user.canEdit?user.canEdit():Promise.resolve(false);
      return Promise.resolve(c).then(function(v){canWrite=!!(db&&v);clearTimeout(to);ready=true;emit()})}).catch(function(){clearTimeout(to);ready=true;emit()});
  },
  // 新建学员（同意告知后）
  create:function(info){var id='p'+Date.now().toString(36)+Math.random().toString(36).slice(2,5);
    var doc={id:id,name:String(info.name).slice(0,30),team:String(info.team||'').slice(0,20),site:String(info.site||'').slice(0,30),lang:info.lang||'zh',role:info.role||'',consentAt:Date.now(),createdAt:Date.now(),s:null,fb:null,updatedAt:Date.now()};
    return (P.online()?db.doc('pilot/'+id).set(doc):Promise.resolve()).then(function(){return doc})},
  list:function(){if(!P.online())return Promise.resolve([]);return db.collection('pilot').limit(500).get().then(function(q){return q.docs.map(function(d){return d.data()})})},
  // 把当前学员的进度推上去
  sync:function(){var id=P.pid();if(!id||!P.online())return Promise.resolve(false);touchDay();
    var s=summary(),sj=JSON.stringify(s);if(sj===ls('lrd_plast'))return Promise.resolve(true);
    var info=P.meta()||{};
    return db.doc('pilot/'+id).get().then(function(d){var base=d.exists?Object.assign({},d.data()):{id:id,name:info.name||id,team:info.team||'',site:info.site||'',lang:info.lang||'',consentAt:info.consentAt||Date.now(),createdAt:Date.now()};
      base.s=s;base.updatedAt=Date.now();return db.doc('pilot/'+id).set(base)})
     .then(function(){return db.doc('pilot/'+id+'/save/data').set({b:blob(),at:Date.now()})})
     .then(function(){lsSet('lrd_plast',sj);lsSet('lrd_psync',String(Date.now()));emit();return true}).catch(function(){return false})},
  // 换学员：先存当前的，再把对方的进度装进本机
  switchTo:function(doc){var go=function(){
      return (P.online()?db.doc('pilot/'+doc.id+'/save/data').get():Promise.resolve({exists:false})).then(function(sv){
        KEYS.concat(['lrd_pmeta','lrd_plast','lrd_psync']).forEach(function(k){lsSet(k,null)});
        if(sv.exists){var b=(sv.data()||{}).b||{};KEYS.forEach(function(k){if(typeof b[k]==='string')lsSet(k,b[k])})}
        lsSet('lrd_pid',doc.id);lsSet('lrd_pinfo',JSON.stringify({name:doc.name,team:doc.team,site:doc.site,lang:doc.lang,consentAt:doc.consentAt}));
        // 入职培训和图鉴用学员登记的语言和名字
        var onb=J('lrd_onb')||{ch:{}};if(!onb.name){onb.name=doc.name;onb.lang=doc.lang==='ar'?'ar':doc.lang==='de'?'de':doc.lang==='en'?'en':'zh';lsSet('lrd_onb',JSON.stringify(onb))}
        var ps=J('lrd_pass');if(ps&&!ps.lang){ps.lang={zh:'z',de:'d',en:'e',ar:'a'}[doc.lang]||'z';lsSet('lrd_pass',JSON.stringify(ps))}
        emit();return true})};
    return (P.pid()?P.sync():Promise.resolve()).then(go)},
  leave:function(){return P.sync().then(function(){KEYS.concat(['lrd_pid','lrd_pinfo','lrd_pmeta','lrd_plast','lrd_psync']).forEach(function(k){lsSet(k,null)});emit()})},
  feedback:function(fb){var id=P.pid();if(!id||!P.online())return Promise.resolve(false);return db.doc('pilot/'+id).get().then(function(d){if(!d.exists)return false;var o=Object.assign({},d.data());o.fb=Object.assign({at:Date.now()},fb);o.updatedAt=Date.now();return db.doc('pilot/'+id).set(o).then(function(){return true})})},
  remove:function(id){if(!P.online())return Promise.resolve(false);return db.doc('pilot/'+id+'/save/data').delete().then(function(){return db.doc('pilot/'+id).delete()}).then(function(){return true})},
  // 成绩码：没有登录时交给培训负责人录入
  code:function(){var s=summary(),info=P.meta()||J('lrd_onb')||{};var o={n:(info.name||'').slice(0,20),t:info.team||'',o:s.onb,c:s.cards.length,l:s.lv,q:s.quiz?s.quiz.score:-1,d:s.daily.best,dn:s.days.length,a:s.assess?s.assess.total:-1,ts:Date.now()};
    var str=unescape(encodeURIComponent(JSON.stringify(o)));return 'LRD1-'+btoa(str).replace(/=+$/,'')},
  decode:function(code){var m=/^LRD1-([A-Za-z0-9+/]+)$/.exec(String(code).trim());if(!m)return null;try{return JSON.parse(decodeURIComponent(escape(atob(m[1]))))}catch(e){return null}},
  importCode:function(o){if(!P.online())return Promise.resolve(false);var id='c'+Date.now().toString(36);
    var s={onb:o.o,onbIds:[],cards:new Array(o.c).fill('?'),xp:0,lv:o.l,quiz:o.q>=0?{score:o.q,passed:o.q>=4}:null,daily:{best:o.d,n:0},career:{},assess:o.a>=0?{total:o.a}:null,days:[],fromCode:true,codeAt:o.ts};
    return db.doc('pilot/'+id).set({id:id,name:o.n||'（成绩码）',team:o.t||'',site:'',lang:'',consentAt:o.ts,createdAt:Date.now(),s:s,updatedAt:Date.now(),viaCode:true}).then(function(){return true})}
};
window.LRDPILOT=P;
})();
