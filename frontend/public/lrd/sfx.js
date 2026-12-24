/* 莱茵渡音效：全部用 Web Audio 现场合成，不带音频文件。不使用 Math.random（不影响固定种子的题目）。 */
(function(){
var AC=window.AudioContext||window.webkitAudioContext,ctx=null,master=null,noise=null,on=true,hum=null,amb=null,seed=12345;
try{on=localStorage.getItem('lrd_snd')!=='0'}catch(e){}
function rnd(){seed=(seed*1664525+1013904223)>>>0;return seed/4294967296}
function boot(){if(ctx||!AC)return;try{ctx=new AC();master=ctx.createGain();master.gain.value=on?.9:0;var cp=ctx.createDynamicsCompressor();master.connect(cp);cp.connect(ctx.destination);
  var n=ctx.sampleRate,b=ctx.createBuffer(1,n,n),d=b.getChannelData(0);for(var i=0;i<n;i++)d[i]=rnd()*2-1;noise=b;ambient();if(rainWant){rainWant=false;rain(true)}}catch(e){ctx=null}}
function wake(){boot();if(ctx&&ctx.state==='suspended')ctx.resume()}
/* 切到后台就静音，回来再继续 */
document.addEventListener('visibilitychange',function(){if(!ctx)return;if(document.hidden)ctx.suspend();else ctx.resume()});
['pointerdown','keydown','touchstart'].forEach(function(e){window.addEventListener(e,wake,{passive:true,capture:true})});
function env(g,t,a,d,v){g.gain.setValueAtTime(0.0001,t);g.gain.exponentialRampToValueAtTime(v,t+a);g.gain.exponentialRampToValueAtTime(0.0001,t+a+d)}
function tone(f,dur,type,v,t0,f2){if(!ctx)return;var t=ctx.currentTime+(t0||0),o=ctx.createOscillator(),g=ctx.createGain();o.type=type||'sine';o.frequency.setValueAtTime(f,t);if(f2)o.frequency.exponentialRampToValueAtTime(f2,t+dur);env(g,t,.008,dur,v||.2);o.connect(g);g.connect(master);o.start(t);o.stop(t+dur+.05)}
function nz(dur,fq,q,v,t0,type){if(!ctx||!noise)return;var t=ctx.currentTime+(t0||0),s=ctx.createBufferSource(),f=ctx.createBiquadFilter(),g=ctx.createGain();s.buffer=noise;s.loop=true;f.type=type||'bandpass';f.frequency.value=fq;f.Q.value=q||1;env(g,t,.004,dur,v||.2);s.connect(f);f.connect(g);g.connect(master);s.start(t,rnd()*.5);s.stop(t+dur+.05)}
function ambient(){if(!ctx||amb)return;var s=ctx.createBufferSource(),f=ctx.createBiquadFilter(),g=ctx.createGain();s.buffer=noise;s.loop=true;f.type='lowpass';f.frequency.value=220;g.gain.value=.035;s.connect(f);f.connect(g);g.connect(master);s.start();amb=g}
var P={
 step:function(){nz(.07,180+rnd()*60,1.2,.10,0,'lowpass');nz(.03,1800,2,.02)},
 pick:function(){nz(.09,900,1.5,.16);tone(160,.09,'triangle',.12,0,110)},
 drop:function(){tone(120,.14,'sine',.3,0,60);nz(.12,400,.8,.2)},
 good:function(){tone(660,.12,'triangle',.16);tone(990,.2,'triangle',.14,.08)},
 err:function(){tone(180,.22,'sawtooth',.14,0,120);tone(140,.25,'square',.08,.12,90)},
 combo:function(){[523,659,784,1047].forEach(function(f,i){tone(f,.13,'triangle',.13,i*.06)})},
 card:function(){[784,988,1175,1568].forEach(function(f,i){tone(f,.22,'sine',.12,i*.07)})},
 win:function(){[523,659,784,1047,1319].forEach(function(f,i){tone(f,.3,'triangle',.15,i*.1)});tone(262,.9,'sine',.12,.1)},
 lose:function(){[392,330,262].forEach(function(f,i){tone(f,.35,'triangle',.14,i*.16)})},
 tap:function(){tone(820,.04,'square',.05)},
 alarm:function(){for(var i=0;i<3;i++){tone(880,.16,'square',.09,i*.36);tone(660,.16,'square',.09,i*.36+.18)}},
 beep:function(){tone(1250,.12,'square',.06)},
 scan:function(){tone(2100,.07,'square',.07)},
 wrap:function(){nz(.5,2600,3,.09)},
 far:function(){for(var i=0;i<4;i++)tone(1180,.18,'square',.018,i*.5)},
 pa:function(){tone(660,.35,'sine',.03);tone(520,.5,'sine',.03,.3)},
 clank:function(){nz(.18,320,.7,.05,0,'lowpass');tone(90,.2,'sine',.05,.02,50)}
};
function play(n){if(!on)return;wake();if(!ctx||ctx.state!=='running')return;try{P[n]&&P[n]()}catch(e){}}
function drive(v){if(!ctx)return;if(v&&on){if(!hum){var o=ctx.createOscillator(),o2=ctx.createOscillator(),g=ctx.createGain(),f=ctx.createBiquadFilter();o.type='sawtooth';o.frequency.value=58;o2.type='square';o2.frequency.value=87;f.type='lowpass';f.frequency.value=320;g.gain.value=.0001;o.connect(f);o2.connect(f);f.connect(g);g.connect(master);o.start();o2.start();hum={o:o,o2:o2,g:g}}
    hum.g.gain.setTargetAtTime(.05+.05*Math.min(1,v),ctx.currentTime,.1);hum.o.frequency.setTargetAtTime(52+22*Math.min(1,v),ctx.currentTime,.15)}
  else if(hum){hum.g.gain.setTargetAtTime(.0001,ctx.currentTime,.12)}}
document.addEventListener('click',function(e){var t=e.target;if(t&&t.closest&&t.closest('button,.btn,.sk,[data-h],[role=button]'))play('tap')},true);
var rainN=null;function rain(v){if(!ctx){rainWant=!!v;return}if(v&&on){if(!rainN){var sr=ctx.createBufferSource(),f=ctx.createBiquadFilter(),g=ctx.createGain();sr.buffer=noise;sr.loop=true;f.type='highpass';f.frequency.value=2400;g.gain.value=.0001;sr.connect(f);f.connect(g);g.connect(master);sr.start();rainN=g}rainN.gain.setTargetAtTime(.045,ctx.currentTime,.8)}else if(rainN)rainN.gain.setTargetAtTime(.0001,ctx.currentTime,.5)}
var rainWant=false;
window.LRDSFX={rain:rain,play:play,drive:drive,on:function(){return on},set:function(v){on=!!v;try{localStorage.setItem('lrd_snd',on?'1':'0')}catch(e){}if(master)master.gain.value=on?.9:0;if(!on){drive(0);rain(false)}}};
})();
