// Warehouse artwork in local coordinates. No network, fonts or game RNG required.
(function(root){
  'use strict';
  function sheet(w,h,draw){
    const c=document.createElement('canvas');c.width=w;c.height=h;
    draw(c.getContext('2d'),w,h);
    return c
  }
  // Code 128 widths, in alternating black/white modules, starting with black.
  const widths=('212222 222122 222221 121223 121322 131222 122213 122312 132212 221213 221312 231212 '+
    '112232 122132 122231 113222 123122 123221 223211 221132 221231 213212 223112 312131 '+
    '311222 321122 321221 312212 322112 322211 212123 212321 232121 111323 131123 131321 '+
    '112313 132113 132311 211313 231113 231311 112133 112331 132131 113123 113321 133121 '+
    '313121 211331 231131 213113 213311 213131 311123 311321 331121 312113 312311 332111 '+
    '314111 221411 431111 111224 111422 121124 121421 141122 141221 112214 112412 122114 '+
    '122411 142112 142211 241211 221114 413111 241112 134111 111242 121142 121241 114212 '+
    '124112 124211 411212 421112 421211 212141 214121 412121 111143 111341 131141 114113 '+
    '114311 411113 411311 113141 114131 311141 411131 211412 211214 211232 2331112').split(' ');
  function code128(value){
    const seq=[104];let sum=104;
    for(const c of value){
      const n=c.charCodeAt(0)-32;
      if(n<0||n>94)throw new Error('Invalid Code 128 B input');
      sum+=seq.length*n;seq.push(n)
    }
    seq.push(sum%103,106);
    return seq.map(n=>widths[n]).join('')
  }
  const areas={rack:['PR','Palettenregal','#185686'],pick:['FR','Fachbodenregal','#096659'],field:['BL','Bodenlager','#755014']};
  function address(kind,id){return 'H03-'+areas[kind][0]+'-'+id}
  function bars(g,value,cx,y,m,height){
    const seq=code128(value);
    let x=Math.round(cx-m*(11*(value.length+3)+2)/2);
    g.fillStyle='#080a0c';
    for(let i=0;i<seq.length;i++){
      const d=m*Number(seq[i]);if(i%2===0)g.fillRect(x,y,d,height);x+=d
    }
  }
  function sticker(kind,id,large){
    const a=areas[kind],value=address(kind,id);
    if(!large)return sheet(512,128,(g,w,h)=>{
      g.fillStyle='#fffef6';g.fillRect(0,0,w,h);
      g.fillStyle=a[2];g.fillRect(0,0,13,h);
      g.fillStyle='#111b21';g.font='900 110px Arial';g.textAlign='center';g.fillText(id,141,104,224);
      bars(g,value,387,19,1,69);
      g.font='bold 22px monospace';g.fillText(value,387,115,213)
    });
    return sheet(840,396,(g,w,h)=>{
      g.fillStyle='#fff';g.fillRect(0,0,w,h);
      g.fillStyle=a[2];g.fillRect(0,0,w,64);
      g.font='bold 32px Arial';g.fillStyle='white';g.fillText('HALLE 03',28,44);
      g.textAlign='right';g.fillText(a[1].toUpperCase(),w-28,44);
      g.textAlign='center';g.fillStyle='#10171e';g.font='900 144px Arial';g.fillText(id,420,201);
      bars(g,value,420,223,4,103);
      g.font='bold 34px monospace';g.fillText(value,420,372)
    })
  }
  function rect(g,x,y,w,h,fill){g.fillStyle=fill;g.fillRect(x,y,w,h)}
  function vertical(g,h,...colors){
    const gr=g.createLinearGradient(0,0,0,h);
    colors.forEach((v,i)=>gr.addColorStop(i/(colors.length-1),v));return gr
  }
  // One map for all six faces. Local creases, tape and stretch-film highlights
  // are baked per style instead of allocating a transparent mesh per carton.
  function carton(style){
    return sheet(384,256,(g,w,h)=>{
      const box=style==='loose',pack=style==='crate',cols=pack||box?1:style==='tall'?3:2,rows=box?1:pack?3:2;
      const tones=['#ca975f','#dcb27c','#bd8b54','#d4a266','#d5aa78','#c18855'];
      let seed=8127;
      function rnd(){seed=(Math.imul(seed,1664525)+1013904223)>>>0;return seed/4294967296}
      rect(g,0,0,w,h,'#503425');
      for(let j=0;j<rows;j++)for(let i=0;i<cols;i++){
        const a=w/cols,b=h/rows;
        g.save();g.translate(a*i,b*j);
        rect(g,1,1,a-2,b-2,style==='grey'?'#9ca8af':tones[(i+j*3)%6]);
        if(pack){
          for(let k=0;k<34;k++)rect(g,rnd()*a,rnd()*b,rnd()*a*.42,1,'#48291044')
        }else{
          rect(g,a*.45,1,a*.1,b*.27,'#f8e6ab9a');rect(g,a*.45,b*.84,a*.1,b*.14,'#f8e6ab87');
          rect(g,1,1,4,b-3,'#fce8bb80');
          rect(g,a-7,1,5,b-3,'#37200935');
          if(style!=='grey'){
            rect(g,a*.12,b*.57,a*.22,b*.24,'#f4f0de');
            for(let k=0;k<7;k++)rect(g,a*.14+k*a*.026,b*.61,k%2?2:1,b*.1,'#3b3e40');
            rect(g,a*.14,b*.75,a*.16,2,'#61615d')
          }
        }
        rect(g,0,0,a,b,vertical(g,b,'#49291444','#fff7cf0a','#40230f40'));
        g.restore()
      }
      for(let i=0;i<2700;i++)rect(g,rnd()*w,rnd()*h,1+rnd()*4,1,i%2?'#53301f20':'#fff6df29');
      if(!box){
        for(let i=0;i<13;i++){
          const y=5+rnd()*(h-9);
          g.beginPath();g.moveTo(0,y);g.lineTo(w,y+(rnd()-.5)*23);
          g.lineWidth=i%3?1:4;g.strokeStyle='#e6f4ff4a';g.stroke()
        }
        for(const x of [19,w-29]){
          rect(g,x,0,11,h,pack?'#344d59':'#255950');rect(g,x+1,0,2,h,'#97c3bb')
        }
        for(const x of [3,w-9])rect(g,x,0,6,h,'#f1ffff70')
      }
    })
  }
  function rackSteel(k){
    const b=k.box;
    for(let i=0;i<=8;i++){
      const x=-4.4+i*1.1;
      b(x,.019,-.535,.218,.035,.23,0x293f51);
      for(const d of [-1,1])b(x+d*.083,.051,-.452,.029,.035,.035,0x9ca9ae);
      for(let n=0;n<29;n++)b(x,.42+n*.107,-.574,.027,.043,.009,0x102843);
      for(const y of [.15,1.29,2.43]){
        b(x,y,-.55,.126,.205,.048,0xe76419);
        for(const d of [-1,1])b(x+.012,y+d*.052,-.519,.035,.035,.024,0xc0c7ca,.78);
        b(x-.036,y+.026,-.51,.018,.099,.025,0xfcc433)
      }
      for(const y of [.105,.27])b(x,y,-.476,.154,.04,.016,0x232e34)
    }
    for(const x of [-4.56,4.56]){
      for(const z of [-1.6,-.53]){
        b(x,.265,z,.102,.53,.105,0xffad21);
        b(x,.026,z,.25,.05,.22,0x3f515c);
        b(x,.42,z,.105,.071,.11,0x111f2a)
      }
      for(const y of [.18,.36])b(x,y,-1.06,.08,.08,1.09,0xffa51b)
    }
    for(let i=0;i<8;i++){
      const x=(i-3.5)*1.1;
      for(const y of [.25,1.39,2.53]){
        b(x,y-.04,-1.33,1.02,.08,.08,0x8894a0);
        b(x,y-.04,-.83,1.02,.08,.08,0x8894a0)
      }
    }
  }
  function firePanel(){
    return sheet(384,432,(g,w,h)=>{
      rect(g,0,0,w,h,vertical(g,h,'#ee5142','#ac1417','#871d18'));
      rect(g,12,12,360,408,'#6a1412');rect(g,17,17,350,398,'#c82f29');
      rect(g,39,45,272,310,'#711313');rect(g,44,50,262,300,'#262d32');
      function ring(r,t,c){g.beginPath();g.arc(175,189,r,0,2*Math.PI);g.lineWidth=t;g.strokeStyle=c;g.stroke()}
      ring(114,12,'#ba3530');
      for(let i=0;i<7;i++){ring(102-i*12,12,'#54342a');ring(102-i*12,8,'#dbc195')}
      ring(20,14,'#ad3022');ring(11,14,'#b8bdba');
      rect(g,72,304,140,12,'#b1b8bf');rect(g,186,299,65,21,'#bc3134');
      rect(g,247,294,16,30,'#aab7bf');
      g.fillStyle='#bbd5e51d';g.beginPath();g.moveTo(44,50);g.lineTo(288,50);g.lineTo(110,350);g.lineTo(44,350);g.fill();
      rect(g,328,160,20,112,'#3b3230');rect(g,332,172,10,87,'#d9d4c9');
      for(const y of [63,330])rect(g,7,y,14,44,'#adb5b4');
      g.fillStyle='#fff';g.font='bold 23px Arial';g.textAlign='center';g.fillText('WANDHYDRANT',178,396)
    })
  }
  function focusCamera(cam,half,w,h){
    const x=half*2.2;
    cam.position.set(x,2.53,4.65);cam.lookAt(x,1.96,-.55);
    // Leave room for the view selector above the highest tier on short screens.
    const height=Math.max(4.79*h/w,4.04*h/Math.max(1,h-49));
    cam.fov=2*Math.atan(height/10.4)*180/Math.PI
  }
  root.WarehouseDetail={code128,address,sticker,carton,rackSteel,firePanel,focusCamera}
})(typeof window==='undefined'?module.exports:window);
