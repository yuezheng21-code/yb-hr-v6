/* 莱茵渡音效：全部用 Web Audio 现场合成，不带音频文件。不使用 Math.random（不影响固定种子的题目）。 */
(function(){
var AC=window.AudioContext||window.webkitAudioContext,ctx=null,master=null,noise=null,on=true,hum=null,amb=null,seed=12345,hall=null,bus=null;
try{on=localStorage.getItem('lrd_snd')!=='0'}catch(e){}
function rnd(){seed=(seed*1664525+1013904223)>>>0;return seed/4294967296}
function boot(){if(ctx||!AC)return;try{ctx=new AC();master=ctx.createGain();master.gain.value=on?.9:0;var cp=ctx.createDynamicsCompressor();master.connect(cp);cp.connect(ctx.destination);
  var n=ctx.sampleRate,b=ctx.createBuffer(1,n,n),d=b.getChannelData(0);for(var i=0;i<n;i++)d[i]=rnd()*2-1;noise=b;
  /* 仓库大厅的混响：1.3 秒衰减，高频先没。只给现场声用，界面提示音保持干净 */
  var L=Math.floor(n*1.3),ir=ctx.createBuffer(2,L,n);for(var c=0;c<2;c++){var q=ir.getChannelData(c),lp=0;for(i=0;i<L;i++){var k=i/L;lp+=(rnd()*2-1-lp)*(.75-.6*k);q[i]=lp*Math.pow(1-k,2.6)*(i<n*.012?0:1)}[.019,.031,.047].forEach(function(t,j){q[Math.floor(n*(t+c*.004))]+=.5-.12*j})}
  var cv=ctx.createConvolver(),wet=ctx.createGain();cv.buffer=ir;wet.gain.value=.3;hall=ctx.createGain();hall.connect(master);hall.connect(cv);cv.connect(wet);wet.connect(master);bus=hall;ambient();if(rainWant){rainWant=false;rain(true)}}catch(e){ctx=null}}
function wake(){boot();if(ctx&&ctx.state==='suspended')ctx.resume()}
/* 切到后台就静音，回来再继续 */
document.addEventListener('visibilitychange',function(){if(!ctx)return;if(document.hidden)ctx.suspend();else ctx.resume()});
['pointerdown','keydown','touchstart'].forEach(function(e){window.addEventListener(e,wake,{passive:true,capture:true})});
function env(g,t,a,d,v){g.gain.setValueAtTime(0.0001,t);g.gain.exponentialRampToValueAtTime(v,t+a);g.gain.exponentialRampToValueAtTime(0.0001,t+a+d)}
function tone(f,dur,type,v,t0,f2){if(!ctx)return;var t=ctx.currentTime+(t0||0),o=ctx.createOscillator(),g=ctx.createGain();o.type=type||'sine';o.frequency.setValueAtTime(f,t);if(f2)o.frequency.exponentialRampToValueAtTime(f2,t+dur);env(g,t,.008,dur,v||.2);o.connect(g);g.connect(bus||master);o.start(t);o.stop(t+dur+.05)}
function nz(dur,fq,q,v,t0,type){if(!ctx||!noise)return;var t=ctx.currentTime+(t0||0),s=ctx.createBufferSource(),f=ctx.createBiquadFilter(),g=ctx.createGain();s.buffer=noise;s.loop=true;f.type=type||'bandpass';f.frequency.value=fq;f.Q.value=q||1;env(g,t,.004,dur,v||.2);s.connect(f);f.connect(g);g.connect(bus||master);s.start(t,rnd()*.5);s.stop(t+dur+.05)}
function ambient(){if(!ctx||amb)return;var s=ctx.createBufferSource(),f=ctx.createBiquadFilter(),g=ctx.createGain();s.buffer=noise;s.loop=true;f.type='lowpass';f.frequency.value=220;g.gain.value=.035;s.connect(f);f.connect(g);g.connect(master);s.start();amb=g}
function v(x){return x*(.86+rnd()*.28)}   /* 每次响度、音高略有不同，连着听不死板 */
var P={
 step:function(){tone(v(92),.07,'sine',.16,0,52);nz(.05,v(420),.9,.10);nz(.035,v(2600),1.4,.025,.018)},            /* 安全鞋踩水泥 */
 pick:function(){nz(.07,v(1500),.8,.10);nz(.12,v(620),1.1,.15,.03);tone(v(150),.1,'triangle',.10,.03,95)},                /* 手抠住纸箱、提起来 */
 drop:function(){tone(v(105),.16,'sine',.34,0,48);nz(.1,v(480),.8,.24);nz(.16,v(1300),.7,.05,.035);tone(v(190),.05,'triangle',.08,.05,120)},   /* 箱子落在木托盘上 */
 wrap:function(){for(var i=0;i<4;i++){nz(.3,2300+i*170+rnd()*200,2.4,.055,i*.34);nz(.05,5200,2,.03,i*.34+.28)}},                /* 拉缠绕膜，一圈一圈 */
 tape:function(){nz(.34,3300,1.6,.13);nz(.05,900,1,.16,.34)},
 jack:function(){for(var i=0;i<3;i++){nz(.07,v(700),2.5,.07,i*.17);tone(v(210),.06,'square',.018,i*.17,150)}nz(.2,260,.8,.12,.52,'lowpass')},   /* 地牛压三下 */
 seal:function(){nz(.03,3800,2,.42);tone(1900,.09,'triangle',.15,.01,1200);nz(.12,600,1,.09,.05)},
 scan:function(){tone(2350,.075,'square',.07);tone(2350,.075,'sine',.1)},
 good:function(){tone(784,.1,'triangle',.13);tone(1175,.22,'triangle',.12,.075);tone(2350,.16,'sine',.025,.08)},
 err:function(){tone(233,.16,'sawtooth',.09,0,196);tone(185,.28,'sawtooth',.09,.15,147);tone(92,.3,'sine',.12,.15,70)},
 combo:function(){[523,659,784,1047].forEach(function(f,i){tone(f,.13,'triangle',.12,i*.06);tone(f*2,.1,'sine',.03,i*.06)})},
 card:function(){[784,988,1175,1568].forEach(function(f,i){tone(f,.26,'sine',.11,i*.07);tone(f*2.01,.2,'sine',.025,i*.07)})},
 win:function(){[523,659,784,1047,1319].forEach(function(f,i){tone(f,.3,'triangle',.14,i*.1)});[262,392].forEach(function(f){tone(f,.95,'sine',.09,.1)});tone(1568,.6,'sine',.05,.5)},
 lose:function(){[392,330,262].forEach(function(f,i){tone(f,.35,'triangle',.13,i*.16)});tone(131,.7,'sine',.09,.3)},
 tap:function(){tone(1150,.022,'triangle',.07,0,700);nz(.014,3200,1,.035)},
 alarm:function(){for(var i=0;i<3;i++){tone(880,.16,'square',.07,i*.36);tone(660,.16,'square',.07,i*.36+.18)}},
 beep:function(){tone(1250,.12,'square',.05)},
 far:function(){for(var i=0;i<4;i++)tone(1180,.18,'square',.014,i*.5)},                                                         /* 远处倒车提示 */
 pa:function(){tone(660,.35,'sine',.03);tone(520,.5,'sine',.03,.3)},
 clank:function(){nz(.18,320,.7,.06,0,'lowpass');[410,663,1012].forEach(function(f,i){tone(v(f),.34-.08*i,'sine',.022-.005*i)});tone(90,.2,'sine',.05,.02,50)}
},DRY={tap:1,good:1,err:1,combo:1,card:1,win:1,lose:1};
function play(n){if(!on)return;wake();if(!ctx||ctx.state!=='running')return;bus=DRY[n]?master:hall;try{P[n]&&P[n]()}catch(e){}bus=hall}
function drive(v){if(!ctx)return;if(v&&on){if(!hum){var o=ctx.createOscillator(),o2=ctx.createOscillator(),g=ctx.createGain(),f=ctx.createBiquadFilter();o.type='sawtooth';o.frequency.value=58;o2.type='square';o2.frequency.value=87;f.type='lowpass';f.frequency.value=320;g.gain.value=.0001;o.connect(f);o2.connect(f);f.connect(g);g.connect(hall||master);var w=ctx.createOscillator(),wg=ctx.createGain();w.type='triangle';w.frequency.value=410;wg.gain.value=.09;w.connect(wg);wg.connect(g);w.start();o.start();o2.start();hum={o:o,o2:o2,w:w,g:g}}
    hum.g.gain.setTargetAtTime(.05+.05*Math.min(1,v),ctx.currentTime,.1);hum.o.frequency.setTargetAtTime(52+22*Math.min(1,v),ctx.currentTime,.15);hum.w.frequency.setTargetAtTime(330+260*Math.min(1,v),ctx.currentTime,.25)}
  else if(hum){hum.g.gain.setTargetAtTime(.0001,ctx.currentTime,.12)}}
document.addEventListener('click',function(e){var t=e.target;if(t&&t.closest&&t.closest('button,.btn,.sk,[data-h],[role=button]'))play('tap')},true);
var rainN=null;function rain(v){if(!ctx){rainWant=!!v;return}if(v&&on){if(!rainN){var sr=ctx.createBufferSource(),f=ctx.createBiquadFilter(),g=ctx.createGain();sr.buffer=noise;sr.loop=true;f.type='highpass';f.frequency.value=2400;g.gain.value=.0001;sr.connect(f);f.connect(g);g.connect(master);sr.start();rainN=g}rainN.gain.setTargetAtTime(.045,ctx.currentTime,.8)}else if(rainN)rainN.gain.setTargetAtTime(.0001,ctx.currentTime,.5)}
var rainWant=false;
window.LRDSFX={names:Object.keys(P),rain:rain,play:play,drive:drive,on:function(){return on},set:function(v){on=!!v;try{localStorage.setItem('lrd_snd',on?'1':'0')}catch(e){}if(master)master.gain.value=on?.9:0;if(!on){drive(0);rain(false)}}};
})();
