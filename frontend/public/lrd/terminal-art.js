// Coordinates in warehouse metres. One baked texture, no extra render passes.
// Never draw from Math.random: the assessment and daily manifest use its sequence.
(function(root){
  'use strict';
  function paintFloor(tile, compact){
    const c=document.createElement('canvas'), size=compact?1024:2048;
    c.width=c.height=size;
    const g=c.getContext('2d');
    g.scale(size/40,size/34);
    g.translate(20,17);
    for(let i=-4;i<4;i++)for(let j=-3;j<3;j++){
      g.save();
      g.scale(i%2?-1:1,j%2?-1:1);
      g.drawImage(tile,(i%2?-i-1:i)*6,(j%2?-j-1:j)*6,6.015,6.015);
      g.restore();
    }
    function fill(x,z,w,h,color){g.fillStyle=color;g.fillRect(x,z,w,h)}
    function spot(x,z,w,h,col){
      g.save();g.translate(x,z);g.scale(w,h);
      const gr=g.createRadialGradient(0,0,0,0,0,1);
      gr.addColorStop(0,col);gr.addColorStop(1,'transparent');
      fill(-1,-1,2,2,gr);g.restore()
    }
    function stencil(word,x,z,size,color){
      g.fillStyle=color;g.textAlign='center';g.textBaseline='middle';
      g.font='900 100px Arial,sans-serif';
      g.save();g.translate(x,z);g.scale(size/122,size/100);g.fillText(word,0,0);g.restore()
    }
    const yellow='#ffbd30',white='#e1e4dc';
    fill(-12,3.2,24,3.45,'#1c344552');
    fill(-13,3.2,26,.085,yellow);
    fill(-13,6.75,26,.06,white);fill(-13,7.8,26,.06,white);
    fill(5.85,.18,1.6,2.78,'#172a3699');
    for(const x of [5.85,7.42])fill(x,.18,.045,2.78,yellow);
    fill(5.85,.18,1.6,.045,yellow);
    // Passing lane, zebra crossings and protected footpath.
    fill(-13,6.53,26,.085,yellow);
    fill(-13,6.75,26,1.05,'#1f625b');
    for(let i=-12;i<=12;i+=2)fill(i,4.87,1.1,.07,'#e1e4dcbd');
    for(const x of [-7.3,4.8]){
      for(let j=0;j<7;j++)fill(x-.7,3.45+j*.43,1.4,.225,'#d4d7ccdd')
    }
    for(const x of [-10.8,-3.6,2.1,10.8]){
      for(const d of [-1,1]){
        g.save();g.translate(x,4.9+d*.78);g.scale(d,1);
        fill(-.54,-.068,.78,.136,white);
        g.beginPath();g.moveTo(.16,-.26);g.lineTo(.65,0);g.lineTo(.16,.26);g.fill();g.restore()
      }
    }
    stencil('FUSSGÄNGER',-4.9,7.26,.42,white);
    stencil('FUSSGÄNGER',6.9,7.26,.42,white);
    // Recessed drainage strip in the apron and the three dock numbers.
    for(const x of [-7.1,0,6.1]){
      fill(x-2.1,-3.65,4.2,.19,'#222930');
      for(let k=0;k<46;k++)fill(x-2+k*.09,-3.635,.028,.16,'#7f8a92');
      fill(x-2.1,-3.68,4.2,.03,'#919aa0');
      stencil('TOR 0'+(x<0?2:x===0?3:4),x,-2.97,.67,white);
      for(const side of [-1,1]){
        fill(x+side*2.15-.045,-3.55,.09,.94,yellow);
        fill(x+side*2.15-(side>0?.36:0),-2.65,.36,.065,yellow);
      }
    }
    for(const x of [-2.4,0,2.4]){
      for(const d of [-1,1])for(const e of [-1,1]){
        fill(x+d*.8,-1.7+e*.67,-d*.37,-e*.065,'#ffd56c');
        fill(x+d*.8,-1.7+e*.67,-d*.065,-e*.34,'#ffd56c')
      }
    }
    // Worn turning paths. Use a private seed so the marks stay put across saves.
    let seed=8731;
    function noise(){seed=(Math.imul(seed,1664525)+1013904223)>>>0;return seed/4294967296}
    g.lineCap='round';
    for(let i=0;i<8;i++){
      const x=noise()*14-7, z=3.9+noise()*2, dir=i%2?1:-1;
      for(const tyre of [-.38,.38]){
        g.beginPath();g.moveTo(x+tyre,-2);
        g.bezierCurveTo(x+tyre,4,x+dir,z-tyre*dir,x+dir*6,z-tyre*dir);
        g.lineWidth=.09+noise()*.05;g.strokeStyle='#0a11191f';g.stroke()
      }
    }
    for(let i=0;i<8200;i++)fill(noise()*24-12,noise()*13-5,.015+noise()*.095,.014+noise()*.025,'#3038425c');
    // High bays, oblique spill from clerestory glazing and soft contact shadows.
    g.globalCompositeOperation='screen';
    for(const x of [-6,0,6]){
      spot(x,-2,4,3.5,'#ffdea334');spot(x,5,4,3.5,'#b3dfff39');
      spot(x,-4.75,2,.75,'#ffc46047')
    }
    g.save();g.transform(1,0,-.52,1,0,0);
    for(let i=-4;i<4;i++){
      const x=i*3.65+.9;
      const glaze=g.createLinearGradient(0,-2,0,5);
      glaze.addColorStop(0,'#a8cded00');glaze.addColorStop(.52,'#aecfee32');glaze.addColorStop(1,'#b9d1ef00');
      for(let p=0;p<3;p++)fill(x+p*.8,-2,.75,7,glaze)
    }
    g.restore();g.globalCompositeOperation='source-over';
    for(const x of [-13.5,13.5])spot(x,0,2.45,22,'#06101fee');
    for(const x of [-9.55,-4.65,-2.42,2.42,3.68,8.52])spot(x,-4.95,.58,.72,'#070d18ce');
    spot(-9.5,2.2,1.7,1.15,'#04080eb5');
    spot(-9.5,5.2,1.6,.8,'#04080eaf');
    return c
  }

  // The deck, stringers, nine blocks and runners share a single draw call.
  function pallet(T,w,h,d){
    const vertices=[],normal=[],uv=[],faces=[];
    function plank(x,y,z,a,b,c){
      const size=[a*w,b*h,c*d],mid=[x*w,y*h,z*d];
      for(let axis=0;axis<3;axis++)for(const sign of [-1,1]){
        const u=(axis+1)%3,v=(axis+2)%3,offset=vertices.length/3;
        for(const [i,j] of [[0,0],[1,0],[1,1],[0,1]]){
          const p=mid.slice(),n=[0,0,0];n[axis]=sign;
          p[axis]+=sign*size[axis]/2;p[u]+=(i-.5)*size[u]*sign;p[v]+=(j-.5)*size[v];
          vertices.push(...p);normal.push(...n);uv.push(i,j)
        }
        faces.push(offset,offset+1,offset+2,offset,offset+2,offset+3)
      }
    }
    for(const x of [-.415,0,.415]){
      plank(x,-.425,0,.17,.15,1);
      for(const z of [-.42,0,.42])plank(x,-.095,z,.16,.51,.155)
    }
    for(const z of [-.42,0,.42])plank(0,.24,z,1,.16,.16);
    for(const x of [-.415,-.2075,0,.2075,.415])plank(x,.41,0,.17,.18,1);
    const geo=new T.BufferGeometry();
    geo.setIndex(faces);geo.setAttribute('position',new T.Float32BufferAttribute(vertices,3));
    geo.setAttribute('normal',new T.Float32BufferAttribute(normal,3));
    geo.setAttribute('uv',new T.Float32BufferAttribute(uv,2));
    return geo
  }
  root.TerminalArt={paintFloor,pallet};
})(typeof window==='undefined'?module.exports:window);
