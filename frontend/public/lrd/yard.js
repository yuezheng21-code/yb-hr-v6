// Side elevation of the Rhine terminal. Cache the yard, repaint just the road.
(function () {
  'use strict';
  function mount(main) {
    const strip = document.createElement('div');
    strip.id = 'terminal';
    const canvas = document.createElement('canvas');
    canvas.id = 'scape';
    canvas.setAttribute('role','img');
    strip.appendChild(canvas);
    main.before(strip);
    const g = canvas.getContext('2d');
    const reduced = matchMedia('(prefers-reduced-motion: reduce)');
    let data, width, height, road, count, timer, last = -Infinity;
    function rect(x,y,w,h,c){g.fillStyle=c; g.fillRect(x,y,w,h)}
    function line(x,y,endX,endY,c,weight=1){
      g.beginPath();g.moveTo(x,y);g.lineTo(endX,endY);g.strokeStyle=c;g.lineWidth=weight;g.stroke()
    }
    function shade(y,end,a,b){
      const gr=g.createLinearGradient(0,y,0,end);gr.addColorStop(0,a);gr.addColorStop(1,b);return gr
    }
    function light(x,y,r,color){
      const gr=g.createRadialGradient(x,y,0,x,y,r);gr.addColorStop(0,color);gr.addColorStop(1,'transparent');
      rect(x-r,y-r,r*2,r*2,gr)
    }
    function sky(){
      const season = data.week <= 8 || data.week >= 49 ? 0 : data.week <= 21 ? 1 : data.week <= 35 ? 2 : 3;
      rect(0,0,width,road,shade(0,road*.85,['#162b47','#224464','#24587e','#25334a'][season],
        ['#df9f78','#edbc8b','#ffd18a','#e58854'][season]));
      light(width*.73,road*.55,road*.94,'#ffc07991');
      // Distant silos, stacked containers, the crane trusses and suspended hoist.
      for(let x=0;x<width;x+=9){
        const y=road-19-(x*17%19);
        rect(x,y,8,road-y,'#1c344b77');
        if(x%4===0)rect(x+3,y+1,2,1,'#fbbe7e')
      }
      for(let x=33;x<width+65;x+=153){
        g.save();g.translate(x,road-36);
        const c='#172838b0';
        line(-12,23,2,-23,c,2);line(7,22,2,-23,c,1.3);
        line(-30,-8,40,-8,c,2.4);line(-30,-8,2,-23,c,.9);
        line(2,-23,38,-8,c,.9);line(-16,-8,9,10,c,1);
        line(24,-7,24,3,c,.8);line(29,-7,29,3,c,.8);rect(21,3,11,2,c);
        rect(-14,-7,7,5,c);rect(1,-24,2,1.5,'#ff815a');g.restore()
      }
    }
    function gate(x,w,label,score,head) {
      const col=head?'#ffc460':score>=70?'#58e2b0':score>=55?'#ffbf57':'#ff7162';
      const bottom=road-2, top=bottom-(head?34:27), dark='#101c28';
      rect(x+1,top,w-2,bottom-top,shade(top,bottom,'#607687','#23303e'));
      for(let j=2;j<w-2;j+=3)rect(x+j,top+1,1,bottom-top-1,'#16233150');
      rect(x,top-2,w,3,dark);rect(x,top-2,w,1,col);
      if(head){
        for(let i=0;i<4;i++)for(let j=0;j<4;j++) {
          const px=x+4+j*(w-6)/4,py=top+4+i*7;
          rect(px,py,6,5,dark);rect(px+.7,py+.7,4.6,3.8,(i+j)%3?'#ffc27b':'#6188a1')
        }
      } else {
        const docks = Math.max(2,Math.floor(w/25)),slot=(w-8)/docks;
        for(let i=0;i<docks;i++){
          const dx=x+5+i*slot;
          rect(dx,top+8,slot-3,19,dark);
          rect(dx+2,top+10,slot-7,16,shade(top+10,bottom,'#445868','#172431'));
          for(let j=1;j<=4;j++)rect(dx+2,top+10+j*3,slot-7,.6,'#a4bfce57');
          rect(dx-1,bottom-5,1.6,5,'#e2a233');rect(dx+slot-4,bottom-5,1.6,5,'#df9e29');
          rect(dx+1,top+5,slot-5,1.6,'#ffe7b0');light(dx+slot/2-2,top+6,10,'#ffb4567a');
          rect(dx+slot-2,top+10,1.6,2.5,col);
        }
      }
      // High contrast nameplates live above the doors, never under a truck.
      const bw=Math.min(w,head?38:79),cx=x+w/2;
      rect(cx-bw/2,4,bw,17,'#081622e8');
      g.font='bold 11px system-ui,sans-serif';g.textAlign='center';g.fillStyle='#f0f5fa';
      g.fillText(label,cx-(head?0:10),16.7,bw-(head?6:29));
      if(!head){g.fillStyle=col;g.font='bold 11px monospace';g.fillText(String(score),cx+bw/2-12,16.5,20)}
      line(cx,21,cx,top-2,'#ceddec9c',.7)
    }
    function truck(x,y,direction,paint){
      g.save();g.translate(x,y);g.scale(direction,1);
      rect(-16,1,29,1.7,'#030912');
      rect(-16,-6.8,20,7.5,paint);
      for(let p=-14;p<4;p+=2)rect(p,-6,.7,6,'#11213640');
      rect(-16,-7,20,.75,'#eef5ff99');rect(5,-5.7,6,6.6,'#db8733');
      rect(7,-5,4,2.5,'#23384a');rect(11,-3,1.6,4,'#e69b4d');
      rect(11,-.8,2,1,'#fff3c2');rect(-16,-1.7,1,1.6,'#ff6745');
      for(const wx of [-13,-9,4,10]){
        g.beginPath();g.arc(wx,1,1.65,0,Math.PI*2);g.fillStyle='#05090d';g.fill();
        rect(wx-.5,.5,1,1,'#98a7af')
      }
      light(14,0,6,'#ffd582b0');g.restore()
    }
    function traffic(t){
      rect(0,road,width,22,shade(road,height,'#283646','#101b26'));
      rect(0,road,width,1,'#788994');
      for(let x=0;x<width;x+=14)rect(x,road+10,8,.8,'#93a2ab');
      for(let i=0;i<count;i++){
        const d=i%2?-1:1, span=width+50;
        const x=((t*.024+Math.floor(i/2)*span/Math.ceil(count/2)+width*(d===1 ? .23 : .54))%span)-25;
        truck(d===1?x:width-x,road+(d===1?18:8),d,i%2?'#b4c6cf':'#cf782e')
      }
    }
    function tick(t){
      if(t-last>55){traffic(t);last=t}
      timer=requestAnimationFrame(tick)
    }
    function draw(){
      if(!data)return;
      cancelAnimationFrame(timer);
      const dpr=Math.min(devicePixelRatio||1,2), sites=data.sites;
      width=Math.max(strip.clientWidth,54+sites.length*69);
      height=strip.clientHeight;road=height-21;
      if(!height||!width)return;
      canvas.width=Math.round(width*dpr);canvas.height=Math.round(height*dpr);
      canvas.style.width=width+'px';g.setTransform(dpr,0,0,dpr,0,0);
      sky();gate(5,41,'总部',0,true);
      const step=(width-52)/Math.max(1,sites.length);
      sites.forEach((s,i)=>gate(51+i*step,step-5,s.name.replace(/仓储|海外仓|快转仓/,''),
        Math.round(s.sat),false));
      count=data.teams;traffic(0);
      if(count&&!reduced.matches&&!document.hidden)timer=requestAnimationFrame(tick)
    }
    window.addEventListener('resize',draw);
    document.addEventListener('visibilitychange',draw);
    if(reduced.addEventListener)reduced.addEventListener('change',draw);
    else reduced.addListener(draw);
    return function(state){
      data={week:state.week,sites:state.clients.filter(c=>c.on),teams:state.teams.length};
      canvas.setAttribute('aria-label','总部及各仓满意度。'+data.sites.map(s=>s.name+' '+Math.round(s.sat)).join('，'));
      draw()
    }
  }
  window.RhineYard={mount};
})();
