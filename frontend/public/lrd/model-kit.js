/* 把 models.js（Blender 出的模型数据）变成 three.js 网格。
   每个模型只占一次绘制：颜色和暗部烘在顶点上，粗糙度/金属感/发光也按顶点走，全场共用一份材质。
   没有数据时 LRDKIT.ok 为 false，页面用原来的方块画法。 */
(function(){
  var D=window.LRDMODELDATA,T=window.THREE,K=window.LRDKIT={ok:!!(D&&T)};if(!K.ok)return;
  var SURF=[[.82,0,0],[.36,.72,0],[.5,0,1],[.4,.08,0]],RAW={},GEO={},MAT={};
  function quiet(f){var o=window.LRDNATIVE;window.LRDNATIVE=1;try{return f()}finally{window.LRDNATIVE=o}}   /* 建对象会调 Math.random，不能动到固定种子的题目 */
  function bytes(s){var b=atob(s),u=new Uint8Array(b.length);for(var i=0;i<b.length;i++)u[i]=b.charCodeAt(i);return u.buffer}
  function lin(c){return c<.04045?c*.0773993808:Math.pow(c*.9478672986+.0521327014,2.4)}
  var LUT=new Float32Array(256);for(var q=0;q<256;q++)LUT[q]=lin(q/255);
  function raw(name){if(RAW[name])return RAW[name];
    var d=D[name],n=0,m=0,parts=[];if(!d)return null;
    Object.keys(d).forEach(function(s){var e=d[s],x={e:e,s:+s,p:new Int16Array(bytes(e.p)),q:new Int8Array(bytes(e.q)),c:new Uint8Array(bytes(e.c)),i:e.w?new Uint32Array(bytes(e.i)):new Uint16Array(bytes(e.i))};n+=e.n;m+=x.i.length;parts.push(x)});
    var r={n:n,p:new Float32Array(n*3),q:new Float32Array(n*3),c:new Uint8Array(n*4),s:new Float32Array(n*3),i:n>65535?new Uint32Array(m):new Uint16Array(m)},v=0,w=0;
    parts.forEach(function(x){var b=x.e.b,k=b[3]/32767,sf=SURF[x.s];
      for(var i=0;i<x.e.n;i++)for(var a=0;a<3;a++){r.p[(v+i)*3+a]=x.p[i*3+a]*k+b[a];r.q[(v+i)*3+a]=x.q[i*3+a]/127;r.s[(v+i)*3+a]=sf[a]}
      r.c.set(x.c,v*4);for(i=0;i<x.i.length;i++)r.i[w+i]=x.i[i]+v;
      if(x.e.j){r.j=new Uint8Array(bytes(x.e.j));r.w=new Uint8Array(bytes(x.e.w4))}
      v+=x.e.n;w+=x.i.length});
    return RAW[name]=r}
  /* o.tint 换油漆色；o.pal={64:背心,128:皮肤,191:头盔} 按标记换色；o.size=[宽,高,深] 相对 o.base 缩放；o.mul 整体染色；o.mirror 左右翻 */
  K.geo=function(name,o){o=o||{};var key=name+JSON.stringify(o);if(GEO[key])return GEO[key];return GEO[key]=quiet(function(){
    var r=raw(name),n=r.n,g=new T.BufferGeometry(),p=r.p,q=r.q,ix=r.i,i,a,sc=o.scale||[1,1,1],of=o.at||[0,0,0],mx=o.mirror?-1:1;
    if(o.scale||o.at||o.mirror){p=new Float32Array(n*3);q=new Float32Array(n*3);for(i=0;i<n;i++){var nx=r.q[i*3]*mx/sc[0],ny=r.q[i*3+1]/sc[1],nz=r.q[i*3+2]/sc[2],l=Math.sqrt(nx*nx+ny*ny+nz*nz)||1;
      p[i*3]=r.p[i*3]*sc[0]*mx+of[0];p[i*3+1]=r.p[i*3+1]*sc[1]+of[1];p[i*3+2]=r.p[i*3+2]*sc[2]+of[2];q[i*3]=nx/l;q[i*3+1]=ny/l;q[i*3+2]=nz/l}}
    if(o.mirror){ix=r.i.slice();for(i=0;i<ix.length;i+=3){a=ix[i];ix[i]=ix[i+1];ix[i+1]=a}}
    function col(h){var t=new T.Color(h).convertSRGBToLinear();return [t.r,t.g,t.b]}
    var c=new Float32Array(n*3),tc=o.tint!==undefined?col(o.tint):null,mu=o.mul!==undefined?col(o.mul):null,pal={};for(var z in o.pal||{})pal[z]=col(o.pal[z]);
    for(i=0;i<n;i++){var m=r.c[i*4+3],t=m?(pal[m]||tc):null;for(a=0;a<3;a++)c[i*3+a]=LUT[r.c[i*4+a]]*(t?t[a]:1)*(mu?mu[a]:1)}
    g.setAttribute('position',new T.BufferAttribute(p,3));g.setAttribute('normal',new T.BufferAttribute(q,3));g.setAttribute('color',new T.BufferAttribute(c,3));g.setAttribute('surf',new T.BufferAttribute(r.s,3));
    if(r.j){g.setAttribute('skinIndex',new T.BufferAttribute(r.j,4));g.setAttribute('skinWeight',new T.BufferAttribute(r.w,4,true))}
    g.setIndex(new T.BufferAttribute(ix,1));g.computeBoundingSphere();return g})};
  K.mat=function(skin){var k=skin?'s':'m';if(MAT[k])return MAT[k];return MAT[k]=quiet(function(){
    var m=new T.MeshStandardMaterial({vertexColors:true,roughness:1,metalness:1,skinning:!!skin});
    m.onBeforeCompile=function(s){
      s.vertexShader=s.vertexShader.replace('#include <common>','#include <common>\nattribute vec3 surf;varying vec3 vSurf;').replace('#include <begin_vertex>','#include <begin_vertex>\nvSurf=surf;');
      s.fragmentShader=s.fragmentShader.replace('#include <common>','#include <common>\nvarying vec3 vSurf;').replace('#include <roughnessmap_fragment>','float roughnessFactor=vSurf.x;').replace('#include <metalnessmap_fragment>','float metalnessFactor=vSurf.y;')
        .replace('#include <emissivemap_fragment>','totalEmissiveRadiance+=diffuseColor.rgb*vSurf.z*1.5;')};
    m.customProgramCacheKey=function(){return 'lrdkit'};return m})};
  K.mesh=function(name,o,x,y,z,parent){return quiet(function(){var m=new T.Mesh(K.geo(name,o),K.mat());m.position.set(x||0,y||0,z||0);m.castShadow=m.receiveShadow=true;if(parent)parent.add(m);return m})};
  K.pallet=function(w,h,d,x,y,z,parent,mul){var o={scale:[w/1.2,h/.144,d/.8],at:[0,-h/2,0]};if(mul!==undefined)o.mul=mul;return K.mesh('pallet',o,x,y,z,parent)};
  var FM=null;K.film=function(w,h,d,x,y,z,parent){return quiet(function(){   /* 缠绕膜：y 是膜的下沿 */
    FM=FM||new T.MeshStandardMaterial({color:0xeaf4fa,transparent:true,opacity:.2,roughness:.12,metalness:.15,depthWrite:false,side:T.DoubleSide});
    var m=new T.Mesh(K.geo('film',{scale:[w/1.09,h/.93,d/.89],at:[0,-.06*h/.93,0]}),FM);m.position.set(x,y,z);m.castShadow=false;m.renderOrder=2;if(parent)parent.add(m);return m})};
  /* 圆角纸箱：0 组贴四周和底，1 组贴顶面，一箱两次绘制（原来六次） */
  K.box=function(w,h,d,b){var k='box'+[w,h,d,b];return GEO[k]||(GEO[k]=quiet(function(){
    var g=new T.BoxGeometry(w,h,d,3,3,3),p=g.attributes.position,n=g.attributes.normal,u=g.attributes.uv,H=[w/2,h/2,d/2],v=[0,0,0];
    for(var i=0;i<p.count;i++){var s=[p.getX(i),p.getY(i),p.getZ(i)],fn=[n.getX(i),n.getY(i),n.getZ(i)],l=0,inn=[];
      for(var a=0;a<3;a++){var e=H[a]-b;if(!fn[a]&&Math.abs(Math.abs(s[a])-H[a])>1e-4)s[a]=s[a]<0?-e:e;inn[a]=Math.max(-e,Math.min(e,s[a]));v[a]=s[a]-inn[a];l+=v[a]*v[a]}
      l=Math.sqrt(l)||1;for(a=0;a<3;a++)v[a]/=l;p.setXYZ(i,inn[0]+v[0]*b,inn[1]+v[1]*b,inn[2]+v[2]*b);n.setXYZ(i,v[0],v[1],v[2]);
      var f=fn[0]?[-fn[0]*s[2]/d,s[1]/h]:fn[1]?[s[0]/w,-fn[1]*s[2]/d]:[fn[2]*s[0]/w,s[1]/h];u.setXY(i,f[0]+.5,f[1]+.5)}
    var ix=Array.from(g.index.array),N=54;g.setIndex(ix.slice(0,N*2).concat(ix.slice(N*3),ix.slice(N*2,N*3)));g.clearGroups();g.addGroup(0,N*5,0);g.addGroup(N*5,N,1);return g}))};
  /* 一次绘制的贴图纸箱：1×1×1，用 mesh.scale 定大小。正面取贴图上面 80%，其余各面取下面的纸板条（K.face 画出这种贴图） */
  K.crate=function(){return GEO.crate||(GEO.crate=quiet(function(){var g=K.box(1,1,1,.022).clone(),u=g.attributes.uv;
    for(var i=0;i<u.count;i++){var f=Math.floor(i/16);if(f===4)u.setY(i,.2+u.getY(i)*.8);else u.setY(i,.02+u.getY(i)*.15)}g.clearGroups();return g}))};
  K.face=function(front,paper,shade){var w=front.width,h=front.height,c=document.createElement('canvas'),H=Math.round(h/.8);c.width=w;c.height=H;var g=c.getContext('2d');
    g.drawImage(paper,0,h,w,H-h);if(shade){g.globalCompositeOperation='multiply';g.fillStyle=shade;g.fillRect(0,h,w,H-h);g.globalCompositeOperation='source-over'}g.drawImage(front,0,0);return c};
})();
