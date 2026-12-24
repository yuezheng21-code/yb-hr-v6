/* 生涯传承：下层成绩换成上层开局加成。所有模块共用这一份。 */
(function(){
function cl(v,a,b){return Math.max(a,Math.min(b,v))}
function r1(v){return Math.round(v*10)/10}
window.LEG=function(C){
  C=C||{};var s=C.site||{},m=C.multi||{};
  var v={mentor:C.inst||0,months:C.month||0,rep:C.rep==null?50:C.rep,sDays:s.days||0,sBest:s.best||0,par:s.par||0,mWeeks:m.weeks||0,mInst:m.inst||0,mBest:m.best||0,mSat:m.sat||0};
  var p={
    siteSk:1+cl(.02*v.mentor,0,.10),
    siteSat:cl(80+(v.rep-70)/4,74,86),
    multiSk:1+cl(.01*v.sDays+.02*v.par,0,.12),
    multiSat:v.sDays?cl(70+(v.sBest-65)/3,62,85):70,
    multiVan:v.par>=2?1:0,
    corpTrust:Math.round(cl(60+(v.rep-70)/2+2*v.mInst,45,82)),
    corpCash:1500*Math.min(v.mInst,6),
    corpSat:v.mWeeks?Math.round(cl((v.mSat-70)/3,-6,8)):0
  };
  var t=[];
  if(v.mentor)t.push(['驻仓层','现场副本通关 '+v.mentor+' 次，你带过的组效率 +'+Math.round((p.siteSk-1)*100)+'%']);
  if(v.months)t.push(['驻仓层','口碑 '+Math.round(v.rep)+'，客户开局满意 '+Math.round(p.siteSat)]);
  if(v.sDays)t.push(['多仓层','驻仓 '+v.sDays+' 天、平行经营通关 '+v.par+' 次，组的熟练度 +'+Math.round((p.multiSk-1)*100)+'%']);
  if(v.sDays)t.push(['多仓层','驻仓最好成绩 '+v.sBest+' 分，五个仓开局满意 '+Math.round(p.multiSat)]);
  if(p.multiVan)t.push(['多仓层','平行经营带出来的信任：多一辆九座车']);
  if(v.mWeeks)t.push(['公司层','投资人开局信任 '+p.corpTrust+(p.corpCash?'，副本攒下的预算 +€'+p.corpCash.toLocaleString('de-DE'):'')]);
  if(v.mWeeks&&p.corpSat)t.push(['公司层','多仓客户口碑带过去：客户满意 '+(p.corpSat>0?'+':'')+p.corpSat]);
  return {v:v,p:p,txt:t};
};
})();
