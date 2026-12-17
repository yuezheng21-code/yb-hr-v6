// Shared hall furniture and signs. Dimensions and loads are game data only.
(function(root){
  'use strict';
  const D=root.WarehouseDetail||(typeof require==='function'&&require('./warehouse-detail.js').WarehouseDetail);
  const loads={
    pick:{type:'FR-3 · Fachbodenregal',id:'FR26',unit:20,count:3,levels:3},
    rack:{type:'PR-3 · Palettenregal',id:'PR26',unit:600,count:1,levels:3}
  };
  function position(p){
    const tier={A:2,B:1,C:0}[p.row];
    return {x:(p.bay-4.5)*1.1,y:.25+tier*1.14,z:-1.07,lev:tier+1}
  }
  function visual(fn){
    const old=root.LRDNATIVE;root.LRDNATIVE=1;
    try{return fn()}finally{root.LRDNATIVE=old}
  }
  function canvas(w,h,draw){
    const c=document.createElement('canvas');c.width=w;c.height=h;
    draw(c.getContext('2d'),w,h);return c
  }
  function loadPlate(kind){
    const a=loads[kind],fach=a.unit*a.count;
    const notice=canvas(800,1180,(g,w,h)=>{
      function label(s,x,y,size,color='#101922',align='left'){
        g.fillStyle=color;g.textAlign=align;g.font='bold '+size+'px Arial,sans-serif';g.fillText(s,x,y,w-64)
      }
      g.fillStyle='#fffcf2';g.fillRect(0,0,w,h);
      g.fillStyle='#ffd22e';g.fillRect(0,0,w,92);
      g.strokeStyle='#151f29';g.lineWidth=9;g.strokeRect(5,5,w-10,h-10);
      label('REGALBELASTUNG',32,64,50);
      label('LRD',766,64,43,'#151f29','right');
      label('Hersteller   LRD Simulation (fiktiv)',32,145,35);
      label('Typ   '+a.type,32,197,35);
      label('Baujahr   2026     Kom.-Nr.   '+a.id+'-01',32,248,32);
      for(let j=0;j<a.levels;j++){
        const y=390+j*96;
        g.fillStyle='#16569a';g.fillRect(40,y-90,12,100);g.fillRect(198,y-90,12,100);
        g.fillStyle='#e77819';g.fillRect(39,y,172,11);
        for(let i=0;i<a.count;i++){
          const x=58+i*136/a.count;
          g.fillStyle='#b59468';g.fillRect(x,y-48,136/a.count-3,46);
          label('↓',x+68/a.count,y-53,39,'#14283d','center')
        }
      }
      [['Max. Last je Ladeeinheit',a.unit],['Zulässige Fachlast',fach],['Zulässige Feldlast',fach*a.levels]].forEach(([name,kg],i)=>{
        const y=285+i*113;
        g.fillStyle='#e6e9ea';g.fillRect(232,y,533,104);
        label(name,246,y+39,33);label(kg+' kg',746,y+90,50,'#121d26','right')
      });
      label(a.levels+' Ebenen · max. '+a.count+' '+(kind==='rack'?'Palette':'Kartons')+' je Fach',32,672,36);
      label('Last gleichmäßig verteilen.',32,722,33);
      if(kind==='rack')label('Gewicht einschließlich Palette.',32,763,32);
      g.fillStyle='#172630';g.fillRect(7,1102,786,71);
      label('SPIELMODELL  /  MUSTERWERTE',400,1151,36,'#fff','center');
      label('Ebenenabstand   '+(kind==='rack'?'1 140':'560')+' mm',32,806,32);
      for(const [i,t] of ['Regelmäßig prüfen. Schäden sofort melden.','Regal nicht besteigen.','Kein Umbau ohne Freigabe.','Bei Zweifeln Lieferanten fragen.'].entries()){
        label(t,104,869+64*i,30,['#005387','#9b2423','#9b2423','#222c31'][i])
      }
    })
    if(typeof Image!=='undefined'){
      ['M001','P009','P001','W001'].forEach((id,i)=>{
        const draw=()=>{
          paintSign(notice.getContext('2d'),id,32,828+i*64,52);
          if(maps[kind])maps[kind].needsUpdate=true
        };
        if(symbol(id).naturalWidth)draw();else symbol(id).addEventListener('load',draw,{once:true})
      })
    }
    return notice
  }
  const images={},maps={};
  function symbol(id){
    if(images[id])return images[id];
    const image=new Image();
    image.src='data:image/svg+xml;charset=utf-8,'+encodeURIComponent(root.HallSVG[id]);images[id]=image;return image
  }
  function paintSign(g,id,x,y,h,dir){
    const pic=symbol(id),exit=id[0]==='E',left=id==='E001';
    const w=id[0]==='W'?h*1.145:h;
    if(exit){
      g.fillStyle='#237f52';g.fillRect(x,y,2*h,h);
      g.save();g.translate(x+h*(left?.5:1.5),y+h/2);g.scale(h/100,h/100);
      g.rotate(dir==='ahead'?-Math.PI/2:left?Math.PI:0);
      g.fillStyle='#fff';g.beginPath();g.moveTo(-37,-8);
      for(const [a,b] of [[8,-8],[-9,-25],[2,-36],[38,0],[2,36],[-9,25],[8,8],[-37,8]])g.lineTo(a,b);
      g.fill();g.restore()
    }
    if(pic.naturalWidth)g.drawImage(pic,x+(exit&&left?h:0),y,w,h)
  }
  function texture(T,key,c){
    if(!maps[key]){
      const t=new T.CanvasTexture(c());t.encoding=T.sRGBEncoding;t.anisotropy=4;maps[key]=t
    }
    return maps[key]
  }
  function wrap(T,style){return visual(()=>texture(T,'paper-'+style,()=>D.carton(style)))}
  function signMap(T,id,dir){
    return texture(T,id+dir,()=>{
      const c=canvas(id[0]==='E'?384:id[0]==='W'?220:192,192,()=>{});
      function draw(){paintSign(c.getContext('2d'),id,0,0,192,dir);const map=maps[id+dir];if(map)map.needsUpdate=true}
      if(symbol(id).naturalWidth)draw();else symbol(id).addEventListener('load',draw,{once:true});
      return c
    })
  }
  // Combine steelwork into one instanced draw per group, including diagonal braces.
  function kit(T,parent){
    const parts=[],tmp=new T.Object3D();
    function box(x,y,z,w,h,d,color,angle=0,axis='z'){
      tmp.position.set(x,y,z);tmp.rotation.set(0,0,0);tmp.rotation[axis]=angle;
      tmp.scale.set(w,h,d);tmp.updateMatrix();parts.push([tmp.matrix.clone(),color])
    }
    function finish(){
      const m=new T.InstancedMesh(new T.BoxGeometry(1,1,1),new T.MeshStandardMaterial({roughness:.6,metalness:.18}),parts.length);
      parts.forEach(([matrix,col],i)=>{m.setMatrixAt(i,matrix);m.setColorAt(i,new T.Color(col).convertSRGBToLinear())});
      m.receiveShadow=true;m.frustumCulled=false;parent.add(m);return m
    }
    function panel(map,x,y,z,w,h,flat=false){
      const o=new T.Mesh(new T.PlaneGeometry(w,h),new T.MeshBasicMaterial({map,toneMapped:false,transparent:true,alphaTest:.1}));
      o.position.set(x,y,z);if(flat)o.rotation.x=-Math.PI/2;parent.add(o);return o
    }
    function sign(id,x,y,z,h,dir=''){
      return panel(signMap(T,id,dir),x,y,z,h*(id[0]==='E'?2:id[0]==='W'?1.145:1),h)
    }
    function door(x,z,d){
      box(x,1.08,z,1.16,2.16,.14,0x18272e);box(x,1.04,z+.08,1.02,2.08,.06,0x227457);
      box(x,1.55,z+.12,.54,.5,.02,0x11232e);box(x,.97,z+.155,.93,.062,.07,0xd7dfe3);
      for(const dy of [.25,1.08,1.93])box(x-.493,dy,z+.126,.047,.118,.053,0xb7c0ba);
      for(const side of [-1,1]){
        box(x+side*.27,1.55,z+.134,.022,.54,.028,0x899f9d);
        box(x,1.55+side*.26,z+.135,.56,.022,.028,0x899f9d);
        box(x+side*.39,.97,z+.16,.099,.16,.09,0x203539)
      }
      box(x,1.7,z+.136,.506,.082,.01,0x415b65);
      box(x-.24,2.01,z+.15,.3,.077,.055,0x9ca9aa);
      box(x,2.4,z+.059,1.01,.54,.095,0x14252e);
      box(x,.04,z+.129,1.01,.035,.042,0x667882);
      sign(d<0?'E001':'E002',x,2.4,z+.11,.47,'ahead')
    }
    function fire(x,z){
      box(x,1.23,z,1.38,2.46,.12,0x304355);
      box(x-.23,1.04,z+.17,.78,.9,.26,0xbb2521);
      panel(texture(T,'hose-reel',D.firePanel),x-.23,1.04,z+.307,.775,.892);
      box(x-.23,1.72,z+.086,.085,.42,.058,0xb72322);
      box(x+.47,1.42,z+.085,.26,.26,.04,0x561012);
      box(x+.47,1.42,z+.1,.23,.23,.11,0xdf3028);
      box(x+.47,1.42,z+.16,.135,.135,.02,0xf7eee7);
      const cyl=new T.Mesh(new T.CylinderGeometry(.123,.123,.62,14),new T.MeshStandardMaterial({color:0xc30906}));
      cyl.position.set(x+.42,.67,z+.21);parent.add(cyl);
      box(x+.42,.68,z+.34,.15,.25,.015,0xfffcf4);box(x+.42,1.03,z+.21,.09,.13,.09,0x1e222b);
      box(x+.46,1.11,z+.21,.21,.045,.06,0xdb2623);box(x+.6,.86,z+.2,.032,.44,.03,0x111921);
      box(x+.47,1.42,z+.18,.061,.061,.03,0x211e1a);
      box(x+.42,.36,z+.21,.201,.066,.19,0x23252d);
      box(x+.42,.705,z+.352,.103,.057,.01,0x9c1313);
      box(x+.42,.64,z+.352,.096,.018,.01,0x091823);
      box(x+.52,1.04,z+.21,.202,.04,.045,0x141d22,-.38);
      box(x+.6,.63,z+.2,.06,.12,.064,0x141d22);
      for(const dx of [-.64,.64])for(const dy of [.08,2.39])box(x+dx,dy,z+.07,.04,.04,.03,0x97a8af,.78);
      sign('F002',x-.28,2.13,z+.08,.45);sign('F001',x+.37,2.13,z+.08,.45);
      sign('F005',x+.47,1.72,z+.08,.27);
      for(let i=-1;i<=1;i+=2)box(x+.76*i,.016,z+.83,.043,.014,1.36,0xf3cb52);
      box(x,.016,z+1.5,1.56,.014,.04,0xf3cb52);
      for(let i=-2;i<=2;i++)box(x+i*.23,.017,z+.93,.043,.014,.91,0xf3cb52,.52,'y')
    }
    return {box,finish,panel,sign,door,fire}
  }
  const steel=0x2563a2,amber=0xf79a26,guard=0xffbc22,dark=0x142331;
  function plaque(T,k,kind,x,z){
    k.box(x,1.2,z,.085,2.4,.085,steel);
    k.box(x,1.5,z+.06,.57,.83,.045,dark);
    k.panel(texture(T,kind,()=>loadPlate(kind)),x,1.5,z+.09,.55,.81)
  }
  function pick(T,parent){
    visual(()=>{
      const k=kit(T,parent);
      plaque(T,k,'pick',-4.76,.31);
      for(const x of [-4.4,-2.2,0,2.2,4.4]){
        for(let i=0;i<16;i++)k.box(x,.34+i*.09,.313,.037,.03,.015,0x142636);
        for(const y of [.1,.66,1.22])for(const d of [-1,1])k.box(x+d*.081,y,.327,.035,.035,.026,0xc3c6c1,.78);
        k.box(x,.026,.32,.28,.05,.22,dark)
      }
      for(const x of [-4.4,4.4]){
        for(let j=0;j<3;j++)k.box(x,.12+j*.118,.425,.204,.06,.02,dark);
        k.box(x,1.67,0,.11,.08,.68,steel)
      }
      k.finish()
    })
  }
  function rack(T,parent,places){
    const k=kit(T,parent),b=k.box;
    for(let i=0;i<=8;i++){
      const x=-4.4+i*1.1;
      for(const z of [-1.52,-.62]){
        b(x,1.77,z,.089,3.54,.085,steel);b(x,.03,z,.16,.06,.15,dark);
        b(x-.026,1.83,z+.044,.009,3.35,.007,0x7dadd1)
      }
      for(let j=0;j<4;j++)b(x,.5+j*.84,-1.07,.043,.036,1.21,0x8198a6,j%2?.74:-.74,'x');
      b(x,.19,-.54,.151,.38,.096,guard);b(x,.18,-.483,.153,.08,.015,dark);
      for(let j=0;j<3;j++)b(x,.148+j*1.14,-.558,.104,.18,.04,amber)
    }
    for(let j=0;j<3;j++){
      const y=.25+j*1.14;
      for(const z of [-1.52,-.62]){
        b(0,y-.1,z,8.85,.2,.1,0xe06b1c);b(0,y-.01,z+.05,8.85,.025,.01,amber)
      }
      for(let i=0;i<8;i++)for(const d of [-.29,.29])b((i-3.5)*1.1+d,y-.035,-1.07,.08,.068,.88,0x718695)
    }
    for(const p of places){
      Object.assign(p,position(p));
      const tag=texture(T,p.id,()=>D.sticker('rack',p.id,false));
      b(p.x,p.y-.105,-.549,.935,.259,.022,dark);
      k.panel(tag,p.x,p.y-.105,-.535,.907,.233)
    }
    // Perforated backstop, dark at the rail joints, bright steel on top.
    const screen=surface(T,'rack-back',512,192,(g,f,fade)=>{
      for(let j=0;j<4;j++){
        const x=128*j;
        fade(x,0,128,192,false,'#07111d','#294251','#3c5260','#172b37','#08131e');
        fade(x,0,128,192,true,'#020a11a6','#080e1300','#080e1300','#04071094');
        for(let i=0;i<128;i+=12)f(x+i,0,1.6,192,'#c7eaff21');
        for(let i=0;i<192;i+=16)f(x,i,128,1.5,'#beddf625');
        f(x,175,128,3,'#849aac');f(x,178,128,9,'#35424a')
      }
    });
    for(const y of [.25,1.39,2.53]){
      for(const x of [-2.2,2.2])k.panel(screen,x,y+.48,-1.62,4.4,1.14);
      b(0,y-.167,-.565,8.8,.038,.014,0xaa3911);
      b(0,y+.004,-.57,8.8,.022,.024,0xffcb69);
      for(let i=0;i<8;i++){
        const x=(i-3.5)*1.1;
        for(const z of [-1.45,-1.26,-1.07,-.88,-.69])b(x,y-.018,z,1.02,.024,.044,0x91a6b0)
      }
    }
    D.rackSteel(k);
    plaque(T,k,'rack',-4.76,-.55);k.finish().castShadow=true
  }
  function deck(g,dock,res){
    g.scale(res/18,res/18);g.translate(9,9);
    const fill=(x,z,w,h,c)=>{g.fillStyle=c;g.fillRect(x,z,w,h)};
    fill(-9,-9,18,18,'#52616c');
    for(let i=-9;i<9;i+=3){
      fill(i,-9,.027,18,'#384a58');fill(-9,i,18,.03,'#354551');
      const light=g.createLinearGradient(i,0,i+3,0);
      light.addColorStop(0,'#000f2000');light.addColorStop(.65,'#99c7e21c');light.addColorStop(1,'#15314615');
      fill(i,-9,3,18,light)
    }
    let seed=903;
    function noise(){seed=(Math.imul(seed,1664525)+1013904223)>>>0;return seed/4294967296}
    for(let j=0;j<25000;j++)fill(noise()*18-9,noise()*18-9,.01+noise()*.034,.017,'#0513252e');
    // Rubber transfer and paired wheel arcs under the paint.
    for(const x of [-1.4,-.54,.54,1.4])for(let i=0;i<55;i++){
      const dx=x+noise()*.134;
      g.beginPath();g.moveTo(dx,noise());g.bezierCurveTo(dx,3,dx+1.1,4.4,dx+6,5.3);
      g.lineWidth=.004+noise()*.024;g.strokeStyle='#0c15230b';g.stroke()
    }
    const ink='#f2bc49',white='#e1e7e4';
    const z=dock?5.25:1.55,x=dock?2.95:5.48;
    fill(-9,z,18,1.22,'#1b2b3788');
    for(const a of [z,z+1.22])fill(-9,a,18,.065,ink);
    for(let i=-9;i<9;i++)fill(i,z+.6,.6,.055,white);
    for(const d of [-1,1]){
      fill(d*x-.48,-2,.96,z+2.35,'#237067');
      for(const delta of [-.47,.47])fill(d*x+delta,-2,.052,z+2.35,white);
      for(let j=0;j<5;j++)fill(d*x-.46,z+.1+j*.235,.94,.13,white);
      for(let j=0;j<(dock?3:1);j++){
        g.save();g.translate(d*x,j*1.65+.14);
        g.beginPath();g.moveTo(-.25,0);g.lineTo(0,-.24);g.lineTo(.25,0);g.lineWidth=.085;g.strokeStyle=white;g.stroke();g.restore()
      }
    }
    if(dock){
      for(const x of [-1.22,0,1.22])for(const y of [1.45,2.95,4.45]){
        fill(x-.52,y-.43,1.04,.86,'#0e203148');
        for(const a of [-1,1])for(const d of [-1,1]){
          fill(x+a*.54,y+d*.46,-a*.23,-d*.054,ink);fill(x+a*.54,y+d*.46,-a*.054,-d*.19,ink)
        }
      }
    }else{
      fill(-4.52,-1.7,9.04,1.43,'#0b172386');
      for(let i=0;i<6;i++)fill(-2.9+i*.98,3.05,.91,.92,'#14283d4d');
    }
    if(!dock){
      fill(-9,5.1,18,1.23,'#21655f');
      for(const z of [5.1,6.32])fill(-9,z,18,.068,white);
      g.textAlign='center';g.fillStyle=white;g.font='bold .42px Arial';g.fillText('FUSSGÄNGER',0,5.86);
      for(const d of [-1,1]){
        g.save();g.translate(d*2.35,5.7);g.scale(d,1);
        fill(-.3,-.05,.51,.1,white);g.beginPath();g.moveTo(.12,-.2);g.lineTo(.38,0);g.lineTo(.12,.2);g.fill();g.restore()
      }
    }
    for(const z of [1.42,4.4]){
      const glow=g.createRadialGradient(0,z,.1,0,z,3.6);glow.addColorStop(0,'#ffecbb3b');glow.addColorStop(1,'#fff5b900');
      fill(-4,z-3.6,8,7.2,glow)
    }
    // Soft pools of angled light from the high windows, painted in ground metres.
    g.save();g.transform(1,0,-.59,1,1.22,0);
    for(let j=-4;j<=4;j++){
      const beam=g.createLinearGradient(0,.25,0,5.8);
      for(const [p,c] of [[0,'#e1f4ff00'],[.32,'#d3edff39'],[.86,'#fff0c420'],[1,'#fff5d400']])beam.addColorStop(p,c);
      for(const off of [0,.82])fill(j*1.76+off,.25,.78,5.55,beam)
    }
    g.restore();
    for(let i=0;i<3800;i++)fill(noise()*13-6.5,noise()*8-2,noise()*.036,.013,'#10172230')
  }
  function training(T,scene,dock){
    const k=kit(T,scene),b=k.box,x=dock?2.95:5.48;
    const res=root.LRDFX&&root.LRDFX.get()==='low'?1024:2048;
    const floor=k.panel(texture(T,dock?'dock':'store',()=>canvas(res,res,g=>deck(g,dock,res))),0,.002,0,18,18,true);
    lit(T,floor,.88);
    const wall=dock?-3.2:-2.6;
    b(0,4.6,wall,18,9.2,.15,0x293d50);b(0,.58,wall+.11,18,1.16,.09,0x243542);
    for(let i=-8;i<=8;i+=.25)b(i,3.8,wall+.1,.034,7.6,.06,0x41586c);
    for(const y of [3.66,4.72])b(0,y,wall+.18,18,.12,.19,dark);
    b(0,4.2,wall+.14,18,.83,.09,0x93b7c9);
    const glazing=texture(T,'clerestory',()=>canvas(512,192,(g,w,h)=>{
      const sky=g.createLinearGradient(0,0,0,h);
      sky.addColorStop(0,'#527899');sky.addColorStop(.58,'#b0cfe4');sky.addColorStop(1,'#ffdea4');
      g.fillStyle=sky;g.fillRect(0,0,w,h);
      for(let i=0;i<22;i++){
        g.fillStyle=i%2?'#627f93':'#495d70';g.fillRect(i*24,127+Math.sin(i*2.7)*24,30+i%3*17,96)
      }
      g.fillStyle='#243c52';g.fillRect(0,93,w,7);g.fillRect(251,0,9,h);
      g.fillStyle='#ffffff35';g.fillRect(0,101,w,3);
      for(let i=0;i<24;i++)g.fillRect(i*23,0,1,h)
    }));
    for(let i=-7;i<8;i+=2)k.panel(glazing,i,4.2,wall+.197,1.96,.82);
    for(const y of [5.08,5.25])b(0,y,wall+.55,17,.066,.066,0xb0322b);
    for(let i=-7;i<=7;i+=2){
      b(i,5.17,wall+.559,.052,.39,.094,0x82919c);
      b(i,4.94,wall+.55,.038,.21,.038,0xac3032);b(i,4.81,wall+.55,.13,.035,.12,0xc0ad80)
    }
    for(let i=-8;i<=8;i+=2){
      b(i,4.2,wall+.24,.07,1,.1,dark);
      b(i,3.59,wall+.31,1.65,.057,.12,0xffedb5)
    }
    for(const y of [5.15,6.2,7.6])b(0,y,wall+.32,18,.16,.28,dark);
    for(let i=-8;i<8;i++){
      b(i+.5,5.67,wall+.32,.105,1.46,.125,0x152737,i%2?.77:-.77);
      if(i%4===0){
        b(i,5.58,wall+.25,.22,4,.27,0x25394a);
        b(i,6.64,wall+.43,3.3,.105,.15,0xd3eafd)
      }
    }
    const lamp=surface(T,'louvre',256,64,(g,f,fade)=>{
      fade(0,0,256,64,false,'#ffeeb800','#ffd98c27','#fffce4','#ffdc9847','#ffd99000')
    });
    for(let i=-6;i<=6;i+=2)k.panel(lamp,i,3.59,wall+.39,1.64,.24);
    const sector=dock?'TOR 03':'HALLE 03';
    k.panel(texture(T,sector,()=>canvas(600,110,(g,w,h)=>{
      g.fillStyle='#13202c';g.fillRect(0,0,w,h);
      g.fillStyle='#ffbe39';g.fillRect(0,0,14,h);g.fillRect(w-14,0,14,h);
      g.fillStyle='#f0f3f5';g.font='900 84px Arial';g.textAlign='center';g.fillText(sector,300,85)
    })),0,dock?3.29:4.22,wall+.42,2.55,.47);
    for(const d of [-1,1]){
      k.door(d*x,-2.14,d);
      k.fire(d*(x+1.37),-2.14);

      const side=d*(x-.62),z=dock?4.48:1.23;
      b(side,.79,z,.055,1.58,.055,0x9caab5);
      const alarm=k.sign('W014',side,1.55,z+.06,.4),path=k.sign('M024',side,1.05,z+.06,.39);
      if(dock){alarm.rotation.x=path.rotation.x=-.77;alarm.rotation.y=path.rotation.y=-d*.24}
      if(dock){
        b(d*2.08,1.38,-.16,.22,2.76,.22,dark);
        for(let i=0;i<8;i++)b(d*2.08,.16+.31*i,-.041,.19,.16,.025,guard,.38);
        b(d*2.08,2.64,-.025,.14,.08,.05,0x9df6c3)
      }else{
        b(40+d*1.48,1.5,-.05,.19,3,.26,dark);
        for(let i=0;i<9;i++)b(40+d*1.48,.18+i*.31,.09,.19,.14,.022,guard,.42);
        b(40+d*1.48,2.91,.083,.15,.085,.025,0xb0f9cb);
        b(40+d*1.41,.03,1,.06,.02,1.8,guard)
      }
    }
    if(!dock)b(40,3,-.17,3.17,.085,.18,0xffe6ad);
    k.finish()
  }
  // Light and wear are baked once per material. Plane UVs run from the far
  // bulkhead down to the dock lip. Models, hit boxes and loading slots stay separate.
  function surface(T,key,w,h,draw){
    return texture(T,'finish:'+key,()=>canvas(w,h,(g)=>{
      let seed=2179;
      const rand=()=>((seed=(Math.imul(seed,1664525)+1013904223)>>>0)/4294967296);
      function rect(x,y,a,b,col){g.fillStyle=col;g.fillRect(x,y,a,b)}
      function fade(x,y,a,b,across,...colors){
        const grad=g.createLinearGradient(x,y,x+(across?a:0),y+(across?0:b));
        colors.forEach((v,i)=>grad.addColorStop(i/(colors.length-1),v));
        rect(x,y,a,b,grad)
      }
      draw(g,rect,fade,rand);
    }))
  }
  function grit(g,r,w,h,n){
    for(let i=0;i<n;i++){
      g.fillStyle=i%3?'#07172712':'#fff9e516';
      g.fillRect(r()*w,r()*h,1+r()*1.7,r()*2.2)
    }
  }
  function timber(T){
    return surface(T,'oak',256,128,(g,f,fade,r)=>{
      fade(0,0,256,128,true,'#8b6038','#dba76e','#dcb681','#b97840');
      for(let j=0;j<175;j++)f(r()*256,r()*128,1,6+r()*76,j%3?'#6c371525':'#ffebb451');
      for(const x of [37,211])for(const y of [16,108])f(x,y,6,6,'#66513b')
    })
  }
  function interior(T,k,depth,kind){
    const ctn=kind==='ctn',box=kind==='box',b=k.box;
    const floor=surface(T,'ply-'+kind,512,512,(g,f,fade,r)=>{
      for(let i=0;i<16;i++){
        const x=i*32;
        f(x,0,32,512,(box?['#58595a','#53575a','#606461']:ctn?['#9b683d','#ad7c4c','#98643d']:['#95704f','#997653','#aa8459'])[i%3]);
        f(x,0,1.8,512,'#211d1cbc');f(x+2,0,1,512,'#ffecbe66');
        for(let j=0;j<100;j++)f(x+r()*31,r()*512,.6+r(),8+r()*80,j%2?'#ffebc31f':'#1610091c');
        for(let y=22;y<512;y+=85)for(const d of [7,24]){
          f(x+d,y,3,4,'#352f2ae0');f(x+d,y+4,3,1,'#e1c4a4')
        }
      }
      for(const x of [132,345])for(let i=0;i<165;i++)f(x+r()*37,r()*512,1+r()*6,5+r()*90,'#0e111412');
      fade(0,0,512,512,false,'#07101bd9','#14202e73','#ffedcd0e','#ffedcd39');
      for(const x of [0,459])fade(x,0,53,512,true,...(x?['#12151a00','#12151aab']:['#12151aab','#12151a00']));
      grit(g,r,512,512,6000)
    });
    k.panel(floor,0,.161,-depth/2,2.51,depth,true);
    const metal=surface(T,'liner-'+kind,512,512,(g,f,fade,r)=>{
      const tone=ctn?['#552622','#ad5033','#883321','#4b211c']:box?['#667d87','#d1dce0','#cad8dc','#829ca6']:['#445262','#9bacb9','#8296a7','#425567'];
      fade(0,0,512,512,false,...tone);
      const step=ctn?32:box?128:64;
      for(let i=0;i<512;i+=step){
        if(ctn)fade(i,0,21,512,true,'#1d0e0a80','#fff4d127','#24110a00','#1812117c');
        else{
          f(i,0,2,512,'#20313d80');f(i+2,0,2,512,'#f3fcff80');
          for(let j=18;j<512;j+=48){f(i+6,j,3,4,'#273445af');f(i+6,j+4,3,1,'#ffffffaa')}
        }
      }
      for(let i=0;i<500;i++)f(r()*512,r()*512,2+r()*40,1,'#19242e1e');
      fade(0,0,512,512,true,'#0a1422a8','#07152200','#0a152000','#071324ab');
      grit(g,r,512,512,4200)
    });
    k.panel(metal,0,1.45,-depth+.004,2.52,2.6);
    for(const d of [-1,1]){
      const wall=k.panel(metal,d*1.257,1.45,-depth/2,depth,2.6);wall.rotation.y=-d*Math.PI/2;
      for(const y of [.205,2.69])b(d*1.23,y,-depth/2,.055,.085,depth,0x263645);
      // Recessed rear frame, rubber bumpers, exposed door hardware.
      for(const [x,w,c] of [[1.268,.038,0x202c38],[1.32,.049,0x9caab3],[1.365,.04,0x374658]])b(d*x,1.44,.029,w,2.67,.065,c);
      for(const y of [.34,1.43,2.5]){
        b(d*1.347,y,.071,.101,.162,.04,0x617384);
        b(d*1.347,y,.103,.05,.18,.042,0xc0c7ca);
        b(d*1.347,y-.022,.129,.054,.021,.015,dark)
      }
      for(const y of [.62,2.24])b(d*1.322,y,.068,.071,.17,.025,ctn?0xffba39:0xe24527);
      for(let i=0;i<3;i++)b(d*1.05,.138,.26+i*.16,.044,.014,.08,0xffcb43)
    }
    const roof=surface(T,'roof-'+kind,256,256,(g,f,fade)=>{
      fade(0,0,256,256,false,'#263543',ctn?'#854431':'#95b3c9',ctn?'#b35838':'#dce9ec','#475d71');
      for(let i=0;i<256;i+=16)f(0,i,256,2,'#19263149')
    });
    const ceil=k.panel(roof,0,2.766,-depth/2,2.51,depth);
    ceil.rotation.x=Math.PI/2;
    const strip=surface(T,'strip',128,32,(g,f,fade)=>{
      fade(0,0,128,32,false,'#64ceff00','#d6faff9c','#ffffff','#d6faff9c','#64ceff00')
    });
    for(const d of [-1,1]){
      b(d*.83,2.808,.045,.72,.093,.074,0x273441);
      k.panel(strip,d*.83,2.81,.088,.64,.084);
      if(!ctn)for(let i=0;i<(box?2:4);i++){
        const x=d*(box?.68:.88),z=-.31-i*.47;
        b(x,2.702,z,.092,.03,.325,0xf4fcff);
        const light=k.panel(strip,x,2.684,z,.32,.13);
        light.rotation.set(Math.PI/2,0,Math.PI/2)
      }
    }
    const ramp=surface(T,'chequer',512,128,(g,f,fade,r)=>{
      fade(0,0,512,128,true,'#1f2935','#74899a','#44576a','#8695a3','#202b37');
      for(let i=0;i<512;i+=16)for(let j=0;j<128;j+=10){
        g.save();g.translate(i+j%20*.8,j);g.rotate(i%32?.58:-.58);
        f(-5,0,11,3,'#21313e');f(-5,-1,11,1.4,'#dae5e7');g.restore()
      }
      for(let x=0;x<512;x+=37){f(x,2,35,8,'#24313b');f(x+1,3,34,2,'#90a5b8')}
      for(const x of [1,498])f(x,0,13,128,'#ffb326');
      grit(g,r,512,128,2500)
    });
    k.panel(ramp,0,.133,.485,2.74,.65,true);
    const road=surface(T,'apron',512,256,(g,f,fade,r)=>{
      fade(0,0,512,256,false,'#172634','#516478','#394b5a');
      grit(g,r,512,256,9300);
      for(let j=0;j<20;j++)f(j*28,62,18,4,'#efa92a');
      for(const x of [183,325])for(let i=0;i<80;i++)f(x+r()*16,r()*256,r()*3,35,'#050e1919')
    });
    k.panel(road,0,.008,1.9,7.6,4,true);
    for(let i=-1;i<=1;i++){
      const tag=surface(T,'spur'+i,160,52,(g,f)=>{
        f(0,0,160,52,'#14202c');f(0,0,9,52,'#ffba31');
        g.fillStyle='#ffda78';g.font='bold 40px monospace';g.textAlign='center';g.fillText('0'+(i+2),80,41)
      });
      k.panel(tag,i*.8,.069,.78,.34,.106)
    }
  }
  function zone(T,group,id,x,z){
    const k=kit(T,group);
    const tile=surface(T,'sort-'+id,512,384,(g,f,fade,r)=>{
      const over=id==='溢出',ink=over?'#ffd699':'#ffcf57';
      fade(0,0,512,384,false,...(over?['#76342c','#943d32','#552423']:['#344956','#4b616a','#253844']));
      for(let i=0;i<3;i++){
        const a=14+i*164;
        f(a,34,155,205,'#0c1a2636');
        for(const y of [34,235])for(const dx of [0,155]){
          f(a+dx,y,dx?-28:28,6,ink);f(a+dx,y,dx?-6:6,y===34?32:-32,ink)
        }
      }
      f(0,250,512,134,'#14212e');
      for(let i=0;i<5;i++)for(const d of [-1,1]){
        g.save();g.translate(256+d*(139+21*i),300);g.rotate(.39);f(-5,-32,10,75,over?'#f37839':'#476376');g.restore()
      }
      g.textAlign='center';g.fillStyle=ink;g.font='900 110px Arial,sans-serif';g.fillText(id,256,357,202);
      g.strokeStyle=ink;g.lineWidth=11;g.strokeRect(0,0,512,384);grit(g,r,512,384,6000)
    });
    const pad=k.panel(tile,x,.011,z,2.25,1.6,true);
    lit(T,pad,1.04)
  }
  function lit(T,panel,scale){
    const map=panel.material.map;
    panel.material.dispose();
    panel.material=new T.MeshStandardMaterial({map,metalness:.08,roughness:.65});
    panel.material.color.setScalar(scale);panel.receiveShadow=true
  }
  // The truck stage is offset from the main hall. Give it its own full apron.
  function trailer(T,parent,depth,kind){
    const container=kind==='ctn';
    const k=kit(T,parent),b=k.box;
    interior(T,k,depth,kind);
    b(0,-.055,1.9,14,.12,4,0x405365);
    b(0,.061,.46,2.77,.12,.6,0x657785);

    for(let i=-6;i<=6;i++){

      b(i*.19,1.46,-depth+.012,.044,2.63,.023,container?0x71322b:0x758594)
    }
    for(let i=0;i<depth/.4;i++){
      b(0,2.744,-.13-i*.4,2.5,.04,.055,0x687987);
      for(const d of [-1,1])b(d*1.243,1.46,-.13-i*.4,.031,2.6,.044,container?0x75372d:0x8795a2)
    }
    for(const y of [.34,1.15,1.95]){
      b(0,y,-depth+.045,2.52,.083,.045,0x445667);
      for(const d of [-1,1]){
        b(d*1.233,y,-depth/2,.042,.083,depth,0x445667);
        for(let i=.08;i<depth;i+=.115)b(d*1.21,y,-i,.01,.042,.045,0x101825)
      }
    }
    for(const d of [-1,1]){
      b(d*1.35,.124,.46,.069,.014,.61,guard);
      b(d*2.15,1.58,-.26,1.17,3.2,.1,dark);
      for(let j=0;j<12;j++)b(d*2.15,.22+j*.241,-.191,1.17,.035,.038,0x364b5d)
    }
    b(0,.144,.01,2.52,.036,.051,amber);
    k.finish()
  }
  function field(T,scene){
    visual(()=>{
      const k=kit(T,scene),b=k.box;
      for(const d of [-1,1]){
        const gate=new T.Group();scene.add(gate);gate.position.set(d*11.83,0,7.21);gate.rotation.y=-d*Math.PI/2;
        const leaf=kit(T,gate);leaf.door(0,0,d);leaf.finish();
        k.sign(d<0?'E001':'E002',d*10.67,2.28,6.42,.51);
        b(d*10.67,1.04,6.4,.06,2.08,.06,0x72899a)
      }
      k.fire(-10.65,-1.76);k.fire(11.45,-1.82);
      for(const x of [-8.42,5.91]){
        b(x,.97,3.06,.062,1.94,.062,0xafbdca);k.sign('W014',x,1.94,3.12,.51);k.sign('M024',x,1.29,3.12,.49)
      }
      for(const [a,end] of [[-11.4,-8.25],[-6.25,3.72],[5.87,11.44]]){
        for(let i=0;i<=Math.ceil((end-a)/1.8);i++){
          const x=a+i*(end-a)/Math.ceil((end-a)/1.8);
          b(x,.24,6.49,.088,.48,.088,guard);b(x,.055,6.49,.18,.11,.17,dark)
        }
        for(const y of [.19,.44])b((a+end)/2,y,6.49,end-a,.055,.056,guard)
      }
      k.finish()
    })
  }
  // Fire brigade access from the public road. No truck or crew parking here.
  function yard(g){
    g.save();
    function rect(x,y,w,h,c){g.fillStyle=c;g.fillRect(x,y,w,h)}
    rect(0,158,270,18,'#25323c');rect(0,181,270,15,'#206358');
    for(let i=0;i<270;i+=18)rect(i,167,10,1,'#bcc7c8');
    for(const y of [158,176])rect(0,y,270,1.5,'#ffb32f');
    for(const y of [181,196])rect(0,y,270,1,'#ecf0ea');
    for(const x of [51,182])for(let i=0;i<5;i++)rect(x,159+3.45*i,15,2,'#d4dce0');
    paintSign(g,'M024',86,181,15);paintSign(g,'W014',105,159,15);
    rect(271,148,27,152,'#273b48');
    for(const x of [271,297])rect(x,148,1,152,'#fcf6db');
    for(let y=163;y<290;y+=29){
      g.strokeStyle='#e2e8e8';g.lineWidth=2;g.beginPath();g.moveTo(278,y);g.lineTo(284,y-6);g.lineTo(290,y);g.stroke()
    }
    rect(199,269,68,24,'#fff');rect(200,270,66,22,'#ab231f');rect(202,272,62,18,'#fff');
    g.font='bold 8px Arial';g.fillStyle='black';g.textAlign='center';g.textBaseline='middle';g.fillText('Feuerwehrzufahrt',233,281,60);
    g.font='bold 9px Arial';g.fillStyle='#cee0e7';g.fillText('ZUFAHRT FREI HALTEN',111,282);
    g.restore()
  }
  function plan(kind,me){
    const shift=kind==='pick'||kind==='field',dock=kind==='dock';
    return canvas(720,460,(g,w,h)=>{
      g.scale(2,2);
      const rect=(x,y,w,h,c)=>{g.fillStyle=c;g.fillRect(x,y,w,h)};
      function text(t,x,y,size=12,c='#eaf2fa',max=350){g.textAlign='center';g.fillStyle=c;g.font='bold '+size+'px system-ui';g.fillText(t,x,y,max)}
      function block(t,x,y,w,h,c='#30485e'){rect(x,y,w,h,c);text(t,x+w/2,y+h/2+4,12,'#eaf2fa',w-8)}
      rect(0,0,360,230,'#101d2a');
      const path='#206557',line='#e6af48';
      if(shift){
        if(kind==='pick'){
          block('A-01    A-02    A-03    A-04',112,25,136,18);
          block('B-01    B-02    B-03    B-04',112,52,136,18);
          block('收货',48,32,49,26);block('打包',99,115,44,23);block('退货',231,94,42,23)
        }else{
          block('TOR 02',37,12,65,57);block('TOR 03',147,12,66,57);block('TOR 04',239,12,65,57);
          block('装卸区',130,93,100,36)
        }
        block('D-01',286,76,45,36);block('D-12',286,113,45,33);
        rect(0,158,360,35,'#253541');rect(0,158,360,2,line);rect(0,191,360,2,line);
        rect(0,197,360,27,path);
        for(const x of [70,252])for(let i=0;i<5;i++)rect(x-9,161+i*6,18,3,'#e1e9ed');
        for(const x of [2,337])paintSign(g,'F001',x,103,21);
        paintSign(g,'E001',1,200,21);paintSign(g,'E002',317,200,21);
        text('FLUCHTWEG',180,215);text('FAHRWEG',172,181);
        if(me){g.beginPath();g.arc((me.x+12)*15,(me.z+12)*10.7,6,0,Math.PI*2);g.fillStyle='#22afff';g.fill();g.strokeStyle='white';g.lineWidth=2;g.stroke()}
      }else{
        for(const x of [34,303]){
          rect(x,25,23,199,path);paintSign(g,x===34?'E001':'E002',x-11,4,22,'ahead');
          paintSign(g,'F002',x===34?4:333,34,22);paintSign(g,'F001',x===34?4:333,59,22);
          text('↑',x+11,102,19)
        }
        if(dock){
          block('TOR 03',113,8,134,54);block('分板区',91,79,178,78)
        }else if(kind==='zone')block('分区地堆',70,22,220,85);
        else for(let j=0;j<3;j++)block('ABC'[j]+'-01     ·     ·     ·     ·     ·     ·     '+'ABC'[j]+'-08',67,15+29*j,226,27);
        const y=dock?174:121;
        rect(0,y,360,30,'#304151');for(const off of [0,30])rect(0,y+off,360,2,line);
        for(const x of [34,303])for(let i=0;i<5;i++)rect(x,y+3+i*5.5,23,3,'#fff');
        text('FAHRWEG',180,y+20);
        if(!dock){block('暂存区',89,166,182,32);rect(34,204,292,20,path);text('←     FUSSGÄNGER     →',180,219)}
      }
    })
  }
  // Photograph the exact kit in an isolated render target. Keep the game camera
  // and its framebuffer intact, including while a shift is paused.
  function tour(ren){
    if(!ren)return null;
    const T=root.THREE,W=720,H=690,scene=new T.Scene(),group=new T.Group();
    scene.add(group);
    const k=kit(T,group),b=k.box;
    b(0,1.66,-.13,7,3.8,.18,0x354858);
    for(let i=-16;i<=16;i++)b(i*.15,1.66,-.03,.024,3.8,.02,0x526372);
    b(0,-.055,1,7,.1,6,0x596573);
    b(0,2.77,.04,4,.09,.08,0x172735);
    b(0,2.7,.095,3,.03,.045,0xffecb2);
    b(.037,1.36,.017,.089,2.72,.1,0x8394a0);
    k.door(-.73,.02,-1);k.fire(.86,.06);k.finish();
    const ambient=new T.HemisphereLight(0xebf6ff,0xaab3bd,.93);
    const main=new T.DirectionalLight(0xfff1d7,1.12);main.position.set(1,4,3);
    scene.add(ambient,main);
    const camera=new T.PerspectiveCamera(42,W/H,.1,15);camera.position.set(1.42,1.68,4.35);camera.lookAt(.08,1.27,.1);
    const old=ren.getRenderTarget(),target=new T.WebGLRenderTarget(W,H,{encoding:T.sRGBEncoding});
    const pixels=new Uint8Array(W*H*4);
    try{
      ren.setRenderTarget(target);ren.render(scene,camera);ren.readRenderTargetPixels(target,0,0,W,H,pixels);
      return canvas(W,H,g=>{
        const out=g.createImageData(W,H);
        for(let i=0;i<H;i++)out.data.set(pixels.subarray(i*W*4,(i+1)*W*4),(H-1-i)*W*4);
        g.putImageData(out,0,0)
      })
    }finally{
      ren.setRenderTarget(old);target.dispose();
      scene.traverse(o=>{if(o.geometry)o.geometry.dispose();if(o.material)o.material.dispose();if(o.isInstancedMesh)o.dispose()})
    }
  }
  let facilityPhoto;
  function showFire(body,ren){
    const photograph=document.createElement('figure');body.appendChild(photograph);
    const ready=['E001','F001','F002','F005'].map(id=>symbol(id).decode());
    Promise.all(ready).then(()=>{
      if(!photograph.isConnected)return;
      if(!facilityPhoto)facilityPhoto=visual(()=>tour(ren));
      if(facilityPhoto)photograph.appendChild(facilityPhoto)
    }).catch(()=>{photograph.remove()});
    const rows=[['F002','Löschschlauch','墙式消防栓箱内的水带'],['F001','Feuerlöscher','手提式灭火器'],['F005','Brandmelder (manuell)','手动火灾报警按钮'],['E001','Notausgang','门上方的直行出口指引']];
    for(const [id,title,zh] of rows){
      const line=document.createElement('div');
      line.innerHTML='<span>'+title+'<small>'+id+' · '+zh+'</small></span>';
      const icon=canvas(id==='E001'?192:96,96,g=>paintSign(g,id,0,0,96,'ahead'));
      if(!symbol(id).naturalWidth)symbol(id).addEventListener('load',()=>paintSign(icon.getContext('2d'),id,0,0,96,'ahead'),{once:true});
      line.prepend(icon);body.appendChild(line)
    }
    body.insertAdjacentHTML('beforeend','<p>库内设施示意 · 黄线斜纹区留空。室外消防车入口另标 Feuerwehrzufahrt。</p>')
  }
  function showBins(body,kind,choose){
    const zones=kind==='rack'?['rack']:kind==='pick'?['pick','field']:['field'];
    const bar=document.createElement('nav'),preview=document.createElement('figure');
    bar.setAttribute('aria-label','库位操作');
    body.appendChild(bar);
    let inspect=!choose;
    const buttons=[];
    function display(kind,id){
      const label=D.sticker(kind,id,true);label.setAttribute('aria-label',D.address(kind,id));
      const info=document.createElement('p'),n=Number(id.slice(-2));
      info.textContent=kind==='field'?('03 号库 · 地堆区 · 第 '+Math.ceil(n/6)+' 列 · 第 '+((n-1)%6+1)+' 位'):
        kind==='pick'?('03 号库 · 拣选架 · '+id[0]+' 排 · 第 '+n+' 跨'):
        ('03 号库 · 托盘架 · 第 '+n+' 跨 · 从下数第 '+position({row:id[0],bay:n}).lev+' 层');
      preview.replaceChildren(label,info);
      buttons.forEach(b=>b.setAttribute('aria-pressed',String(b.textContent===id)))
    }
    for(const zone of zones){
      const grid=document.createElement('section'),names=zone==='rack'?'ABC':zone==='pick'?'AB':'D';
      grid.className='grid-'+zone;
      for(const row of names)for(let i=1;i<=(zone==='rack'?8:zone==='pick'?4:12);i++){
        const key=row+'-'+String(i).padStart(2,'0'),b=document.createElement('button');
        b.textContent=key;
        b.onclick=()=>{if(inspect)display(zone,key);else{dlg.close();choose(key)}};
        grid.appendChild(b);buttons.push(b)
      }
      body.appendChild(grid)
    }
    const note=document.createElement('p');body.append(preview,note);
    function mode(check){
      inspect=check;preview.hidden=!check;
      for(const b of bar.children)b.setAttribute('aria-pressed',String((b===bar.lastChild)===check));
      if(check)buttons[0].click();else buttons.forEach(b=>b.removeAttribute('aria-pressed'));
      note.textContent=check?'标签仅显示库位地址，不会下达作业指令。':'点编号执行当前操作，和直接点货架相同。'
    }
    if(choose)for(const text of ['作业点选','查看标签']){
      const b=document.createElement('button');b.textContent=text;b.onclick=()=>mode(text==='查看标签');bar.appendChild(b)
    }
    mode(inspect)
  }

  let dlg;
  function show(kind,me,choose,ren){
    if(!dlg){
      dlg=document.createElement('dialog');dlg.id='hallGuide';dlg.setAttribute('aria-label','库内导览');document.body.appendChild(dlg)
    }
    const rackType=loads[kind]?kind:null;
    dlg.innerHTML='<header><button id="hallMap">仓图</button><button id="hallBins">库位</button><button id="hallLoad">载荷牌</button><button id="hallFire">消防</button><button id="hallClose" aria-label="关闭">×</button></header><article></article>';
    const body=dlg.querySelector('article'),map=dlg.querySelector('#hallMap'),load=dlg.querySelector('#hallLoad');
    load.hidden=!rackType;
    const bins=dlg.querySelector('#hallBins'),fire=dlg.querySelector('#hallFire');
    bins.hidden=!['field','pick','rack'].includes(kind);
    bins.onclick=()=>{page(bins);showBins(body,kind,choose)};
    fire.onclick=()=>{page(fire);showFire(body,ren)};
    function page(tab){
      body.replaceChildren();body.scrollTop=0;
      for(const b of [map,load,bins,fire])b.classList.toggle('active',tab===b)
    }
    load.onclick=()=>{
      if(!rackType)return;
      page(load);body.appendChild(loadPlate(kind));
      body.insertAdjacentHTML('beforeend','<p>单元上限 '+loads[kind].unit+' kg。Fachlast 是一跨内单层的允许载荷，Feldlast 是这一跨所有层的允许总载荷。</p><p>游戏模拟值。实仓以制造商铭牌和实际安装配置为准。</p>')
    };
    map.onclick=()=>{
      page(map);body.appendChild(plan(kind,me));
      body.insertAdjacentHTML('beforeend','<p>'+(me?'蓝点是你的位置。':'')+({pick:'A、B 为两排拣选架，D 为地堆区。',field:'D-01 至 D-12 为单托地堆位。',rack:'从上到下为 A、B、C，每层从左至右 01–08。',zone:'按目的地分区，溢出位单列。',dock:'中间分板，左右两侧通向出口。'})[kind]+'</p>');
      for(const [id,de,zh] of [['E001','Notausgang links','左侧出口'],['E002','Notausgang rechts','右侧出口'],['F001','Feuerlöscher','灭火器'],['F002','Löschschlauch','消防水带'],['F005','Brandmelder (manuell)','手动报警器'],['W014','Warnung vor Flurförderzeugen','注意叉车等车辆'],['M024','Fußgängerweg benutzen','走人行道']]){
        const row=document.createElement('div');row.innerHTML='<span>'+de+'<small>'+id+' · '+zh+'</small></span>';
        const icon=canvas(id[0]==='E'?192:id==='W'?110:96,96,g=>paintSign(g,id,0,0,96));
        if(!symbol(id).naturalWidth)symbol(id).addEventListener('load',()=>paintSign(icon.getContext('2d'),id,0,0,96),{once:true});
        row.prepend(icon);body.appendChild(row)
      }
      body.insertAdjacentHTML('beforeend','<p>游戏位置示意图 · 黄线分隔车道，斑马线为过街点。请保持消防器材前方畅通。</p>')
    };
    dlg.querySelector('#hallClose').onclick=()=>dlg.close();
    dlg.showModal();map.onclick()
  }
  if(typeof Image!=='undefined')Object.keys(root.HallSVG).forEach(symbol);
  root.Hall={timber,zone,wrap,loads,position,training,trailer,field,rack,pick,yard,show,open:()=>!!dlg&&dlg.open}
})(typeof window==='undefined'?module.exports:window);
