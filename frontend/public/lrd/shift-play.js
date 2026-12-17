// 生涯班次。每日挑战、测评和副本沿用各自的剧本。
var ShiftPlay = (function () {
  'use strict';
  function pick(list, avoid) {
    var fresh = list.filter(function (x) { return !avoid || avoid.indexOf(x.id) < 0; });
    var pool = fresh.length ? fresh : list;
    return pool[Math.floor(Math.random() * pool.length)];
  }
  function shuffled(list) {
    var a = list.slice();
    for (var i = a.length - 1; i > 0; i--) {
      var j = Math.floor(Math.random() * (i + 1)), tmp = a[i];
      a[i] = a[j]; a[j] = tmp;
    }
    return a;
  }
  function previous(career, type) {
    return (career.shiftHistory || {})[type] || {};
  }

  // P1 先跟教学。P2 起每轮三种班次各一次，跨轮不连排同类。
  function rota(career) {
    if (career.g==='P1' || career.month<2) return career.month%4===1?'ds':'unload';
    var bag=career.shiftQueue;
    if (!Array.isArray(bag) || !bag.length) {
      bag=shuffled(['unload','load','ds']);
      if (bag[0]===career.lastShift) bag.push(bag.shift());
      career.shiftQueue=bag;
    }
    return bag[0];
  }

  // 从实收货物反推预报，保证恰好一项少货，破损箱另选。
  function manifest(d, last) {
    var ids = Object.keys(d.bins).filter(function (id) { return d.bins[id].sku; });
    var shelves = shuffled(ids);
    ids.forEach(function (id) { delete d.bins[id].stray; });
    d.bins[shelves[0]].stray = d.bins[shelves[2]].sku;
    d.checkBins = shuffled(shelves.slice(0, 2));
    var sku = shuffled(ids.map(function (id) { return d.bins[id].sku; }));
    d.inb = shuffled([sku[0],sku[0],sku[1],sku[2],'CHR-08','TNT-3']);
    var keys = shuffled(Array.from(new Set(d.inb)));
    d.short = keys.find(function (k) { return k !== last.short; });
    d.dmg = shuffled([sku[1],sku[2]]).find(function (k) { return k !== d.short; });
    d.asn = keys.map(function (k) {
      return [k,d.inb.filter(function (x) { return x === k; }).length + Number(k === d.short)];
    });
    // 两单 DHL，至少一张复合单，纸单和 PDA 都保留。库存和地堆内的货才进入订单。
    var items = [['CBL-10B'],['CBL-10D'],[sku[3],sku[4]],[shuffled(['CHR-08','TNT-3'])[0]]];
    var size=4+Math.floor(Math.random()*3);
    if (size>=5) items.push([sku[0]]);
    if (size>=6) items.push([sku[1],sku[2]]);
    items=shuffled(items);
    var carriers = shuffled(['DHL','DHL'].concat(shuffled(['UPS','GLS','DPD','GLS']).slice(0,size-2)));
    var modes = shuffled(['paper','paper','pda','pda','pda','pda'].slice(0,size));
    d.orderCount=size+1;
    d.orders=items.map(function (it, i) {
      return {id:'DS-'+(1101+i),it:it,car:carriers[i],m:modes[i]};
    });
    d.extraAt = 1 + Math.floor(Math.random() * (size-1));
    d.extraOrder = {id:'微信单',it:[sku[5]],car:shuffled(['UPS','GLS','DPD'])[0],m:'wechat'};
    d.rets = shuffled(d.rets);
    d.rets.forEach(function (r) { r.o = shuffled(r.o); });
    d.sent = d.cleanSent = d.onTime = d.returnsOK = 0;
  }
  function dispatch(d, o, cage) {
    d.sent++;
    var correct = o.it.slice().sort().join() === o.got.slice().sort().join() &&
      o.car === o.lab && o.lab === cage && (o.m !== 'wechat' || o.sys);
    if (correct) {
      d.cleanSent++;
      if (cage === 'DHL' && !d.dhlGone) d.onTime++;
    }
    if (d.sent !== d.extraAt || d.wechatAdded) return false;
    d.wechatAdded = true; d.wechatPend = d.extraOrder;
    return true;
  }
  function next(d, index) {
    if (d.wechatPend) {
      var add = d.wechatPend; d.wechatPend = null; return add;
    }
    return d.orders.splice(index, 1)[0];
  }

  function count(id, text, read, target) {
    return {id:id,t:text,ok:function (s) { return (read(s)||0) >= target; },
      progress:function (s) { return Math.min(read(s)||0,target) + '/' + target; }};
  }
  function field(id, text, key, target) {
    return count(id, text, function (s) { return s[key]; }, target);
  }
  function order(id, text, key, target) {
    return count(id, text, function (s) { return s.ds[key]; }, target);
  }
  function goal(id, text, ok, end) { return {id:id,t:text,ok:ok,end:end}; }
  function combo(n) { return field('combo'+n,'打出 '+n+' 连击','maxStreak',n); }
  function pools(s, career) {
    var lead = career.g === 'P4', novice = career.g === 'P1';
    if (s.type === 'unload') {
      var actions = [field('haul','亲自送 2 托入位','hauled',2),field('wrap','亲自打膜 2 托','wrap',2),
        field('work','个人经手达到 8','mine',8)];
      if (lead) actions.push(goal('brief','完成班前交底',function (x) { return x.briefed; }));
      if (s.newOn) actions.push(goal('teach','帮发愣的新人认标签',function (x) { return x.helpedNew; }));
      var quality = [goal('clear','收工时个人零差错',function (x) {return x.err===0;},true),
        goal('mix','没有混托漏出库',function (x) { return !x.badPallets; },true)];
      if (s.paper) quality.push(count('hold','找齐拦截货',function (x) {
        return x.icptList.filter(function (sn) {return x.found[sn];}).length;
      },s.icptList.length));
      var hard = [combo(novice?10:15),field('pace','个人经手达到 20','mine',20),
        field('move','亲自送 4 托入位','hauled',4)];
      if (lead) hard.push(field('order','让组员执行 2 次指令','cmdDone',2));
      return [actions,quality,[field('tail','合理处理一次零托','partialOk',1),
        field('full','全组送出 2 个满托','fullOut',2),field('steady','亲自分对 3 箱','sorted',3)],hard];
    }
    if (s.type === 'load') {
      function role(k, label, n) {
        return count(k, '亲自'+label+' '+n+' 箱',function (x) { return (x.byRole||{})[k]; }, n);
      }
      return [[field('work','个人经手达到 6','mine',6),field('distinct','经手 4 个不同箱子','myBoxes',4),field('lights','经手 3 箱不同的轻货','myLight',3)],
        [goal('cr','不压坏轻货',function (x) {return !x.crush;},true),
         goal('wl','不装错别车货',function (x) {return !x.wrongLoad;},true),
         goal('accurate','个人零差错收工',function (x) {return x.err===0;},true)],
        [role('pick','挑货',3),role('check','递货',3),role('stack','码放',3)],
        [combo(12),field('versatile','亲自完成两种岗位操作','rolesDone',2),
         field('heavy','经手 5 箱不同的重货','myHeavy',5)]];
    }
    return [[order('rc','正确登记短收','reported',1),order('damage','破损到货拍照登记','dmgDone',1),
             order('tidy','盘点串位货归位','restored',1)],
      [order('wx','微信加单先补系统单','registered',1),order('return','正确判断 2 次退货','returnsOK',2),
       order('match','正确发出 4 单','cleanSent',4)],
      [field('work','个人经手达到 16','mine',16),order('label','贴对 5 张面单','labelsOK',5)],
      [order('dhl','两单 DHL 都赶上车','onTime',2),combo(20),
       goal('perfect','发货和退货全部正确',function (x) {return x.ds.cleanSent===x.ds.orderCount && x.ds.returnsOK===3;},true)]];
  }

  function deal(s, career) {
    var last = previous(career,s.type).ids || [];
    var bags = pools(s,career);
    var goals = bags.map(function (bag) {return pick(bag,last);});
    var target = 3 + Math.floor(Math.random()*3);
    return {bags:bags,goals:goals,chosen:2,rerolled:false,
      sprint:{at:3+Math.floor(Math.random()*5),target:target,
        seconds:target*({unload:6,load:8,ds:10}[s.type]),state:'waiting'}};
  }
  function reroll(plan) {
    if (plan.rerolled || plan.locked) return;
    plan.goals = plan.bags.map(function (bag,i) {return pick(bag,[plan.goals[i].id]);});
    plan.rerolled = true;
  }
  function lock(s) {
    var p=s.plan;
    if (p.locked) return;
    p.locked=true;
    s.msn=[0,1,p.chosen].map(function (i) {
      return {m:p.goals[i],done:false,reward:i===3?5:3};
    });
  }
  function remember(s,career) {
    if (!s.plan || !s.plan.locked) return;
    career.lastShift=s.type;
    if (career.shiftQueue && career.shiftQueue[0]===s.type) career.shiftQueue.shift();
    career.shiftHistory=career.shiftHistory||{};
    career.shiftHistory[s.type]={ids:s.msn.map(function (x) { return x.m.id; }),
      event:s.ev.id, mid:s.firstEvent, short:s.ds && s.ds.short};
  }
  // 只用实际操作时长。暂停、查看订单和司机催单不会吃掉挑战时间。
  function sprint(s,dt) {
    if (!s.plan || !s.plan.locked || s.phase!=='play') return;
    var q=s.plan.sprint;
    if (q.state==='waiting' && s.mine>=q.at) {
      q.state='live';q.base=s.mine;q.errors=s.err;q.progress=0;
      return 'start';
    }
    if (q.state!=='live') return;
    q.seconds-=dt;q.progress=Math.min(q.target,s.mine-q.base);
    if (s.err>q.errors || q.seconds<0) {
      q.state='miss';return 'miss';
    }
    if (q.progress>=q.target) {
      q.state='win';s.value+=4;s.vlog.push('限时零差错挑战完成（+4）');return 'win';
    }
  }
  return {rota:rota,previous:previous,manifest:manifest,dispatch:dispatch,next:next,
    deal:deal,reroll:reroll,lock:lock,remember:remember,sprint:sprint};
})();
