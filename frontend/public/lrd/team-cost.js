/* 班组成本账：把三个人的时间分成干活、空走、白等，换成钱。只算账和给配合提示，不碰 KPI 公式。
   单价是教学示例，不是公司真实成本；时间按现场时钟换算（一班标准 120 分钟）。 */
(function(root){
  'use strict';
  var RATE={hour:24,truckHour:60,reworkMin:15},STD=120,STILL=2.5;
  function start(names){return {p:names.map(function(n){return {n:n,work:0,walk:0,wait:0,still:0,x:null,z:null}}),relief:0,jam:null,jams:{},over:0,min:0}}
  /* o: {x,z,busy:手上有活,off:依法或安全原因停工（检查、处理事故），不算白等} */
  function person(q,o,dt,k){
    var mv=q.x!=null&&Math.hypot(o.x-q.x,o.z-q.z)>.25*dt;q.x=o.x;q.z=o.z;
    if(o.off){q.still=0;return}
    if(o.busy){q.work+=dt*k;q.still=0}
    else if(mv){q.walk+=dt*k;q.still=0}
    else{var b=q.still;q.still+=dt;if(q.still<=STILL)q.work+=dt*k;else{if(b<=STILL){q.work-=Math.min(q.work,b*k);q.wait+=b*k}q.wait+=dt*k}}   /* 短停当作看单、找货；站久了，从站住那刻起算白等 */
  }
  function tick(c,list,dt,time0,late){
    if(!c||!(time0>0))return;var k=STD/time0;c.min+=dt*k;if(late)c.over+=dt*k;
    list.forEach(function(o,i){if(c.p[i])person(c.p[i],o,dt,k)})
  }
  function eur(m,rate){return m/60*rate}
  function bill(c,errs){
    var n=c.p.length,s=c.p.reduce(function(a,q){a.work+=q.work;a.walk+=q.walk;a.wait+=q.wait;return a},{work:0,walk:0,wait:0});
    var b={labour:eur(c.min*n,RATE.hour),walk:eur(s.walk,RATE.hour),wait:eur(s.wait,RATE.hour),truck:eur(c.over,RATE.truckHour),rework:eur((errs||0)*RATE.reworkMin,RATE.hour)};
    b.total=b.labour+b.truck+b.rework;b.std=eur(STD*n,RATE.hour);b.save=b.std-b.total;
    var t=s.work+s.walk+s.wait;b.useful=t?s.work/t:1;b.waitShare=t?s.wait/t:0;b.min=c.min;b.relief=c.relief;b.people=c.p.map(function(q){var a=q.work+q.walk+q.wait||1;return {n:q.n,work:q.work/a,walk:q.walk/a,wait:q.wait/a}});
    var L=[['wait',b.wait],['walk',b.walk],['truck',b.truck],['rework',b.rework]].sort(function(x,y){return y[1]-x[1]});b.worst=L[0][1]>=1?L[0][0]:'';
    return b}
  /* 卡点提示：持续 2.5 秒才报；卡点消失而且你这段时间动过手，算你解围一次 */
  function jam(c,now,j,act){
    var out=null,o=c.jam;
    if(o&&(!j||j.key!==o.key)){if(o.shown&&o.act!==act){c.relief++;out={solved:o}}c.jam=o=null}
    if(j&&!o){c.jam={key:j.key,who:j.who,do_:j.do_,x:j.x,z:j.z,at:now,act:act,shown:false};return out}
    if(o&&!o.shown&&now-o.at>=2.5){o.shown=true;o.act=act;c.jams[o.key]=(c.jams[o.key]||0)+1;out=out||{};out.show=o}
    return out}
  var api={RATE:RATE,STD:STD,start:start,tick:tick,bill:bill,jam:jam};
  if(typeof module!=='undefined'&&module.exports)module.exports=api;root.LRDCOST=api;
})(typeof window!=='undefined'?window:globalThis);
