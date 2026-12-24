/**
 * Figures of the 现场基础教材 (SOP 「教材」 format): schematic SVG drawings, one function per figure name.
 * The chapter data names a figure as ['fig', '<name>', {args}, 'caption'] (backend/seed/handbook_chapters.json);
 * backend/tests/test_handbook_sops.py checks that every name used there is drawn here.
 * All drawings are our own structural sketches — no carrier or marketplace logo and no real label is reproduced.
 * Ported unchanged from the training game 莱茵渡 (ird-app, www/handbook.html); keep the two in step.
 * Every text that comes from the data goes through e() before it enters the SVG string.
 */
import { SIGNS } from './signs.js';

function e(s) { return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); }
var INK='#1b1f24',GR='#6b7280',LT='#d9d5c9',AM='#e0a000',RD='#d93025',GN='#237F52',BL='#1a5fb4',WH='#ffffff',PA='#f6f4ee';
function sv(h,inner,w){return '<svg viewBox="0 0 '+(w||360)+' '+h+'" role="img" xmlns="http://www.w3.org/2000/svg" font-family="system-ui,-apple-system,Segoe UI,Roboto,PingFang SC,Noto Sans SC,Microsoft YaHei,sans-serif">'+inner+'</svg>'}
function R(x,y,w,h,f,s,rx,sw){return '<rect x="'+x+'" y="'+y+'" width="'+w+'" height="'+h+'" fill="'+(f||'none')+'"'+(s?' stroke="'+s+'" stroke-width="'+(sw||1.5)+'"':'')+(rx?' rx="'+rx+'"':'')+'/>'}
function T(x,y,s,z,f,a,w){return '<text x="'+x+'" y="'+y+'" font-size="'+(z||11)+'" fill="'+(f||INK)+'"'+(a?' text-anchor="'+a+'"':'')+(w?' font-weight="'+w+'"':'')+'>'+e(s)+'</text>'}
function L(a,b,c,d,s,w,dash){return '<line x1="'+a+'" y1="'+b+'" x2="'+c+'" y2="'+d+'" stroke="'+(s||INK)+'" stroke-width="'+(w||1.5)+'"'+(dash?' stroke-dasharray="'+dash+'"':'')+' stroke-linecap="round"/>'}
function P(d,f,s,w){return '<path d="'+d+'" fill="'+(f||'none')+'"'+(s?' stroke="'+s+'" stroke-width="'+(w||1.5)+'" stroke-linejoin="round" stroke-linecap="round"':'')+'/>'}
function C(x,y,r,f,s,w){return '<circle cx="'+x+'" cy="'+y+'" r="'+r+'" fill="'+(f||'none')+'"'+(s?' stroke="'+s+'" stroke-width="'+(w||1.5)+'"':'')+'/>'}
function N(n,x,y){return C(x,y,8.5,AM)+T(x,y+3.8,n,11,'#1a1300','middle',700)}
function BC(x,y,w,h,seed){var o='',p=x,k=seed||7;while(p<x+w-1){k=(k*73+19)%97;var bw=1+(k%3);if(p+bw>x+w)break;o+=R(p,y,bw,h,INK);k=(k*31+7)%89;p+=bw+1+(k%3)}return o}
function QR(x,y,s,seed){var o=R(x,y,s,s,WH,INK,0,1),n=9,c=s/n,k=seed||5;for(var i=0;i<n;i++)for(var j=0;j<n;j++){k=(k*57+13)%101;if(k%2)o+=R(x+i*c,y+j*c,c,c,INK)}return o}
function AR(x1,y1,x2,y2,s){var a=Math.atan2(y2-y1,x2-x1),h=6;return L(x1,y1,x2,y2,s||INK,1.5)+P('M'+x2+' '+y2+'L'+(x2-h*Math.cos(a-.45))+' '+(y2-h*Math.sin(a-.45))+'L'+(x2-h*Math.cos(a+.45))+' '+(y2-h*Math.sin(a+.45))+'Z',s||INK)}
function LEG(items,x,y,dy,z){var o='';items.forEach(function(it,i){o+=N(i+1,x,y+i*dy)+T(x+14,y+i*dy+4,it,z||11.5)});return o}
function BOX(x,y,w,h,d,f){f=f||'#d8b98a';return P('M'+x+' '+y+'l'+d+' '+(-d*.6)+'h'+w+'l'+(-d)+' '+(d*.6)+'Z','#e7cda3',INK,1.2)+P('M'+(x+w)+' '+y+'l'+d+' '+(-d*.6)+'v'+h+'l'+(-d)+' '+(d*.6)+'Z','#c2a070',INK,1.2)+R(x,y,w,h,f,INK,0,1.2)}
const F = {};
F.door=function(){var o=R(0,0,360,300,PA);
 o+=R(12,14,206,272,'#b5532a',INK,2,2);
 for(var i=0;i<2;i++){var x=18+i*100;o+=R(x,20,94,260,'#c9632f',INK,0,1.2);for(var j=0;j<5;j++)o+=L(x+12+j*17.5,24,x+12+j*17.5,276,'#a94f22',3);o+=L(x+26,20,x+26,280,'#3a3f45',3)+L(x+68,20,x+68,280,'#3a3f45',3)+R(x+20,150,14,8,'#3a3f45')+R(x+62,150,14,8,'#3a3f45')}
 o+=R(120,30,92,104,'#f6f4ee',INK,2,1);
 o+=T(125,46,'CSQU 305438',9.5,INK,null,700)+R(196,37,11,12,'none',INK,0,1)+T(201.5,46,'3',9.5,INK,'middle',700);
 o+=T(125,61,'45G1',10,INK,null,700);
 o+=T(125,77,'MAX GROSS 32,500 KG',6.6)+T(125,90,'TARE          3,900 KG',6.6)+T(125,103,'NET         28,600 KG',6.6)+T(125,116,'CU.CAP.     76.4 CU.M',6.6);
 o+=C(190,170,6,'#ffd400',INK,1.2)+R(186,174,8,10,'#ffd400',INK,1,1);
 var ys=[42,58,74,87,100,113,172],xs=[122,122,122,122,122,122,180];
 for(var k=0;k<7;k++)o+=N(k+1,k<6?108:176,ys[k]);
 o+=LEG(['柜号 + 校验位','尺寸类型代码','最大总重','空柜自重','最多装货重','容积','封条（右门把）'],236,36,26,11.5);
 o+=T(228,232,'先读柜门，再开柜。',11.5,GR)+T(228,250,'封条号要和单据一致。',11.5,GR);
 return sv(300,o)};
F.ctnsize=function(){var o=R(0,0,360,236,PA),d=[['20 尺普柜 · 22G1 · 约 33 m³',133,26,0],['40 尺普柜 · 42G1 · 约 67 m³',268,26,0],['40 尺高柜 · 45G1 · 约 76 m³',268,31,1],['45 尺高柜 · L5G1 · 约 86 m³',302,31,1]];
 d.forEach(function(r,i){var y=24+i*52;o+=T(14,y-7,r[0],11.5,INK,null,600)+R(14,y+(31-r[2]),r[1],r[2],'#c9632f',INK,2,1.3);
  if(r[3]){for(var s=0;s<4;s++)o+=R(14+r[1]-28+s*7,y,3.5,5,'#ffd400')+R(14+r[1]-24.5+s*7,y,3.5,5,INK)}});
 o+=T(14,228,'高柜比普柜高约 30 cm，柜顶角有黄黑条。',11,GR);return sv(236,o)};
F.timeline=function(){var o=R(0,0,360,214,PA),x=[28,104,186,250,332],lb=['卸船','提柜出码头','到仓报到','卸完放车','还空柜'];
 o+=R(x[0],34,x[1]-x[0],24,'#c9dcf5',BL,4)+T((x[0]+x[1])/2,50,'码头堆存期',11,BL,'middle',600);
 o+=R(x[1],70,x[4]-x[1],24,'#fde7a6',AM,4)+T((x[1]+x[4])/2,86,'用柜期（空柜还回去之前）',11,'#7a5600','middle',600);
 o+=R(x[2],106,x[3]-x[2],24,'#f8c9c4',RD,4)+T((x[2]+x[3])/2,122,'司机等待',11,RD,'middle',600);
 o+=L(20,150,344,150,INK,2);x.forEach(function(v,i){o+=L(v,30,v,154,GR,1,'3 3')+C(v,150,4,INK)+T(v,168,lb[i],10.5,INK,i==0?'start':i==4?'end':'middle')});
 o+=T(x[0],22,'Demurrage',10,BL)+T(x[4],22,'Detention',10,'#7a5600','end');
 o+=T(20,192,'我们能控制的是红色这一段：一般 2 小时内卸完放车。',11.5,INK)+T(20,208,'超时按「每开始的半小时」计费。',11.5,GR);return sv(214,o)};
F.cmr=function(){var o=R(0,0,360,330,PA)+R(14,12,332,306,WH,INK,2,1.5);
 function b(n,x,y,w,h,t,hot){return R(x,y,w,h,hot?'#fde3e0':WH,hot?RD:GR,0,hot?1.6:.8)+T(x+4,y+12,n,10,hot?RD:GR,null,700)+(t?T(x+18,y+12,t,9.5,hot?INK:GR):'')}
 o+=b(1,14,12,166,34,'发货人 Absender')+b(2,14,46,166,34,'收货人 Empfänger',1)+b(3,14,80,166,30,'交货地点',1)+b(4,14,110,166,24,'装货地点和日期')+b(5,14,134,166,22,'随附单据');
 o+=R(180,12,166,34,WH,GR,0,.8)+T(263,33,'CMR',16,INK,'middle',700)+b(16,180,46,166,34,'承运人 Frachtführer',1)+b(17,180,80,166,30,'后续承运人')+b(18,180,110,166,46,'保留意见和备注',1)+T(186,146,'Vorbehalte · 有问题写这里',9.5,RD);
 o+=R(14,156,332,84,'#fde3e0',RD,0,1.6);['6 唛头','7 件数','8 包装','9 货名','11 毛重 kg','12 体积'].forEach(function(s,i){var x=14+i*55.3;o+=L(x,156,x,176,RD,.8)+T(x+4,169,s,9.5,RD,null,700)});o+=L(14,176,346,176,RD,.8);
 o+=T(20,200,'6–9、11：件数是托还是箱？和实物对一遍',10.5,INK)+T(20,220,'Paletten = 托 · Kartons = 箱 · Colli = 件',10,GR);
 o+=b(13,14,240,332,22,'发货人指示 / 海关手续');
 o+=b(22,14,262,110,56,'发货人签章')+b(23,124,262,110,56,'承运人签章')+b(24,234,262,112,56,'收货签字',1)+T(240,292,'日期 · 时间',9.5,RD)+T(240,306,'签名 · 公司章',9.5,RD);
 return sv(330,o)};
F.flow=function(a){var s=a.s||[],h=s.length*60+8,o=R(0,0,360,h,PA);s.forEach(function(it,i){var y=10+i*60;o+=R(30,y,300,44,WH,INK,10,1.4)+N(i+1,52,y+22)+T(72,y+(it[1]?19:27),it[0],14,INK,null,700)+(it[1]?T(72,y+35,it[1],11,GR):'');if(i<s.length-1)o+=AR(180,y+46,180,y+58,GR)});return sv(h,o)};
F.flow4=function(a){return F.flow({s:['a','b','c','d','e'].filter(function(k){return a[k]}).map(function(k){return a[k]})})};
F.carton=function(){var o=R(0,0,360,268,PA);o+=BOX(40,70,190,120,60);
 o+=R(50,80,76,40,WH,INK,2,1)+T(88,108,'DTM2',20,INK,'middle',800);
 o+=R(134,80,88,40,WH,INK,2,1)+BC(140,85,76,18,11)+T(178,114,'FBA…U000012',8,INK,'middle');
 o+=R(50,128,76,34,WH,INK,2,1)+BC(56,132,64,14,23)+T(88,157,'SKU AB-1203',8,INK,'middle');
 o+=T(140,140,'QTY 24 PCS',9,INK,null,700)+T(140,153,'G.W. 12.5 KG',9)+T(140,166,'60×40×35 CM',9);
 o+=P('M246 62l40-24v46l-40 24Z',WH,INK,1)+L(252,76,280,60,INK,1)+L(252,84,280,68,INK,2.5)+L(252,92,270,81,INK,1);
 o+=P('M62 182v-12m-5 5l5-6 5 6M76 182v-12m-5 5l5-6 5 6',null,INK,1.6)+L(56,186,82,186,INK,1.6);
 [[42,74],[128,74],[42,124],[216,150],[292,40],[98,178]].forEach(function(p,i){o+=N(i+1,p[0],p[1])});
 o+=LEG(['目的地 / 分货代码','货件号 + 箱序','货品条码'],16,214,19,11);
 ['数量和规格','快递面单','操作标志'].forEach(function(s,i){o+=N(i+4,190,214+i*19)+T(204,218+i*19,s,11)});
 return sv(268,o)};
F.sscc=function(){var o=R(0,0,360,300,PA)+R(14,10,196,280,WH,INK,3,1.5);
 o+=T(22,28,'FROM',8,GR)+T(22,40,'Lieferant GmbH · 12345 Ort',8.5)+T(22,56,'TO',8,GR)+T(22,68,'Lager · 54321 Zielort',8.5)+L(14,78,210,78,INK,1);
 o+=T(22,94,'SSCC',8,GR)+T(22,108,'3 4012345 000000012 8',11,INK,null,700)+T(22,124,'CONTENT',8,GR)+T(70,124,'04012345123456',8.5)+T(22,138,'COUNT',8,GR)+T(70,138,'48',8.5)+T(110,138,'BEST BEFORE',8,GR)+T(170,138,'31.12.27',8.5)+L(14,148,210,148,INK,1);
 o+=BC(26,158,172,40,3)+T(112,208,'(02)04012345123456(37)48',8,INK,'middle')+BC(26,218,172,48,17)+T(112,278,'(00)340123450000000128',9,INK,'middle',700);
 o+=N(1,206,44)+N(2,206,112)+N(3,206,180)+N(4,206,242);
 o+=LEG(['发货人和收货人','人看的关键数据','内容条码','SSCC 条码'],236,44,56,11.5);
 o+=T(228,64,'文字区',10.5,GR)+T(228,120,'和条码内容一致',10.5,GR)+T(228,176,'货号、数量、',10.5,GR)+T(228,190,'保质期',10.5,GR)+T(228,232,'(00) 后 18 位，',10.5,GR)+T(228,246,'扫这一个就够',10.5,GR)+T(228,286,'版式示意，数字为虚构',10,GR);
 return sv(300,o)};
F.amzbox=function(){var o=R(0,0,360,250,PA)+R(14,12,332,174,WH,INK,3,1.5);
 o+=T(24,34,'FBA',18,INK,null,800)+T(322,34,'箱 12 / 80',11,INK,'end',700)+L(14,44,346,44,INK,1);
 o+=T(24,58,'发货地 SHIP FROM',8,GR)+T(24,72,'卖家名称和地址',9.5)+T(184,58,'目的地 SHIP TO',8,GR)+T(184,72,'亚马逊运营中心地址',9.5)+T(184,98,'DTM2',24,INK,null,800)+L(174,44,174,106,INK,1)+L(14,106,346,106,INK,1);
 o+=BC(40,114,280,42,29)+T(180,172,'FBA15XXXXXXXU000012',11,INK,'middle',700);
 o+=N(1,276,90)+N(2,28,134)+N(3,334,30);
 ['目的仓代码：分托只看这个','条码 = 货件号 + U + 6 位箱序','第几箱 / 共几箱（示意）'].forEach(function(s,i){o+=N(i+1,24,202+i*17)+T(38,206+i*17,s,11)});
 return sv(250,o)};
F.amzpal=function(){var o=R(0,0,360,262,PA);
 o+=R(30,214,170,8,'#b98a4e',INK,0,1.2);[30,105,188].forEach(function(x){o+=R(x,222,12,12,'#b98a4e',INK,0,1.2)});o+=R(30,234,170,6,'#b98a4e',INK,0,1.2);
 for(var r=0;r<4;r++)for(var c=0;c<3;c++){var x=32+c*55.5,y=54+r*40;o+=R(x,y,55,39.5,'#d8b98a',INK,0,1)+R(x+16,y+12,24,14,WH,INK,0,.7)+BC(x+19,y+15,18,7,r*3+c+5)}
 o+=R(88,60,54,36,'#ffe9a8',AM,2,2)+T(115,76,'托标',11,'#7a5600','middle',700)+T(115,89,'1 / 8',9,'#7a5600','middle');
 o+=L(214,54,214,240,INK,1.2)+L(208,54,220,54,INK,1.2)+L(208,240,220,240,INK,1.2)+T(222,144,'≤ 1.8 m',13,INK,null,700)+T(222,160,'含托盘',10.5,GR);
 o+=T(115,30,'正面',11,GR,'middle');
 o+=R(268,70,72,48,'#d8b98a',INK,0,1.2)+T(304,60,'俯视',11,GR,'middle');[[296,64],[296,112],[262,86],[334,86]].forEach(function(p){o+=R(p[0],p[1],p[0]==296?16:10,p[0]==296?10:16,'#ffe9a8',AM,1,1.5)});
 o+=T(304,140,'四面各一张',11.5,INK,'middle',700)+T(304,156,'贴在上部中间',10.5,GR,'middle');
 o+=T(268,190,'箱标朝外',11.5,INK,null,700)+T(268,206,'同托同一个仓',11.5,INK,null,700)+T(268,222,'货不悬出托盘',11.5,INK,null,700);
 return sv(262,o)};
F.parcel=function(){var o=R(0,0,360,304,PA)+R(12,10,200,284,WH,INK,3,1.5);
 o+=T(20,26,'承运商',12,INK,null,800)+R(150,14,56,18,INK)+T(178,27,'服务',10,WH,'middle',700)+L(12,36,212,36,INK,1);
 o+=T(20,50,'收件人',8,GR)+T(20,64,'Max Mustermann',10.5,INK,null,700)+T(20,77,'Musterstraße 12',10)+T(20,92,'50858 Köln',13,INK,null,800)+T(20,104,'DE',9)+L(12,110,212,110,INK,1);
 o+=T(20,140,'50-KLN-07',24,INK,null,800)+L(12,150,212,150,INK,1);
 o+=QR(20,158,52,9)+T(82,170,'12,4 kg',11,INK,null,700)+T(82,184,'1 / 2',11)+T(82,198,'寄件人：',8,GR)+T(82,209,'Lager · 12345 Ort',8.5)+L(12,218,212,218,INK,1);
 o+=BC(24,226,176,40,41)+T(112,277,'0034 0123 4500 0001 28',9,INK,'middle')+T(20,288,'Ref: 订单号',8,GR);
 [[206,72],[206,132],[206,246],[26,164],[206,22],[150,180],[84,284]].forEach(function(p,i){o+=N(i+1,p[0],p[1])});
 o+=LEG(['收件人和邮编','路由码（大字）','运单号条码','二维码','服务标记','重量和件数','寄件人和参考号'],236,30,30,11.5);
 o+=T(228,250,'通用结构示意，',10,GR)+T(228,264,'不是任何一家的',10,GR)+T(228,278,'真实版式',10,GR);
 return sv(304,o)};
F.girth=function(){var o=R(0,0,360,200,PA);o+=BOX(40,70,170,70,56);
 o+=L(40,150,210,150,BL,1.5)+T(125,166,'长 L（最长边）',11.5,BL,'middle',700);
 o+=L(28,70,28,140,RD,1.5)+T(22,108,'高 H',11.5,RD,'end',700);
 o+=L(218,146,274,112,GN,1.5)+T(256,144,'宽 B',11.5,GN,null,700);
 o+=P('M230 60v70l-18 11v-70Z',null,AM,2.2)+P('M212 71l18-11',null,AM,2.2);
 o+=T(292,58,'围长',13,INK,null,700)+T(292,76,'Gurtmaß',11,GR)+T(292,100,'= L',12)+T(292,118,'+ 2 × B',12)+T(292,136,'+ 2 × H',12);
 o+=T(20,190,'黄色一圈就是「2 × 宽 + 2 × 高」，再加上最长边。',11.5,INK);return sv(200,o)};
F.handling=function(){var o=R(0,0,360,246,PA),it=['此面向上','易碎','怕湿','最多叠 n 层','不可堆叠','堆叠限重','重心','吊装点','不可用钩','温度范围'];
 it.forEach(function(s,i){var x=14+(i%5)*68,y=12+Math.floor(i/5)*116,cx=x+30,g='';o+=R(x,y,60,74,WH,INK,3,1.3);
  if(i==0)g=P('M'+(cx-12)+' '+(y+54)+'v-34m-7 9l7-10 7 10M'+(cx+12)+' '+(y+54)+'v-34m-7 9l7-10 7 10',null,INK,2.4)+L(cx-22,y+60,cx+22,y+60,INK,2.4);
  if(i==1)g=P('M'+(cx-13)+' '+(y+14)+'h26c0 18-6 24-13 26c-7-2-13-8-13-26Z',null,INK,2.2)+L(cx,y+40,cx,y+58,INK,2.2)+L(cx-10,y+60,cx+10,y+60,INK,2.4)+P('M'+(cx-2)+' '+(y+16)+'l-4 9 6 3-3 8',null,INK,1.4);
  if(i==2)g=P('M'+(cx-22)+' '+(y+36)+'a22 20 0 0 1 44 0Z',INK)+L(cx,y+36,cx,y+56,INK,2.2)+P('M'+cx+' '+(y+56)+'a4 4 0 0 0 8 0',null,INK,2.2)+P('M'+(cx-14)+' '+(y+10)+'l-2 5M'+cx+' '+(y+8)+'l-2 5M'+(cx+14)+' '+(y+10)+'l-2 5',null,INK,1.6);
  if(i==3)g=R(cx-13,y+42,26,18,null,INK,0,2)+R(cx-13,y+24,26,18,null,INK,0,2)+L(cx-18,y+18,cx+18,y+18,INK,2.4)+T(cx,y+15,'n',11,INK,'middle',800);
  if(i==4)g=R(cx-13,y+42,26,18,null,INK,0,2)+R(cx-13,y+16,26,18,null,INK,0,2)+L(cx-18,y+12,cx+18,y+38,INK,2.4)+L(cx+18,y+12,cx-18,y+38,INK,2.4);
  if(i==5)g=R(cx-15,y+44,30,16,null,INK,0,2)+P('M'+cx+' '+(y+22)+'v18m-6-7l6 8 6-8',null,INK,2.2)+T(cx,y+18,'kg max',9,INK,'middle',700);
  if(i==6)g=C(cx,y+37,15,null,INK,2.2)+L(cx-22,y+37,cx+22,y+37,INK,2)+L(cx,y+15,cx,y+59,INK,2)+P('M'+cx+' '+(y+37)+'v-15a15 15 0 0 1 15 15ZM'+cx+' '+(y+37)+'v15a15 15 0 0 1-15-15Z',INK);
  if(i==7){for(var k=0;k<4;k++)g+='<ellipse cx="'+cx+'" cy="'+(y+16+k*13)+'" rx="'+(k%2?3:6)+'" ry="8" fill="none" stroke="'+INK+'" stroke-width="2"/>'}
  if(i==8)g=P('M'+(cx-2)+' '+(y+12)+'v22a10 10 0 1 1-12-2',null,INK,2.6)+L(cx-20,y+12,cx+20,y+60,INK,2.4)+L(cx+20,y+12,cx-20,y+60,INK,2.4);
  if(i==9)g=R(cx-4,y+12,8,34,null,INK,4,2)+C(cx,y+52,8,INK)+L(cx,y+26,cx,y+50,INK,3)+L(cx+8,y+18,cx+18,y+18,INK,1.6)+L(cx+8,y+40,cx+18,y+40,INK,1.6);
  o+=g+T(cx,y+92,s,10.5,INK,'middle',600)});return sv(246,o)};
F.dg=function(){var o=R(0,0,360,236,PA);
 var st='';for(var i=0;i<10;i++)st+=P('M'+(20+i*14)+' 18l8 0-6 10h-8Z',RD)+P('M'+(20+i*14)+' 98l8 0-6 10h-8Z',RD);
 o+=R(16,16,148,94,WH,RD,0,2.5)+st+R(48,40,22,34,null,INK,2,2)+R(54,36,10,4,INK)+R(74,44,22,30,null,INK,2,2)+R(80,40,10,4,INK)+P('M106 46l14 10-9 3 12 12',null,INK,2.2)+T(90,92,'UN 3481',12,INK,'middle',800);
 o+=T(90,128,'锂电池标记',11.5,INK,'middle',700)+T(90,143,'长方形，红色斜纹边',10,GR,'middle');
 function dia(cx,cy,r,f){return P('M'+cx+' '+(cy-r)+'l'+r+' '+r+'l'+(-r)+' '+r+'l'+(-r)+' '+(-r)+'Z',f||WH,INK,2)}
 var cx=262,cy=62;o+=dia(cx,cy,48);o+='<clipPath id="c9"><path d="M'+cx+' '+(cy-46)+'l46 46h-92Z"/></clipPath><g clip-path="url(#c9)">';for(var s=0;s<7;s++)o+=R(cx-45.5+s*13,cy-48,6.5,50,INK);o+='</g>'+R(cx-14,cy+10,10,14,null,INK,1,1.6)+R(cx+2,cy+12,10,12,null,INK,1,1.6)+T(cx,cy+42,'9',11,INK,'middle',800);
 o+=T(cx,128,'第 9 类（锂电池）',11.5,INK,'middle',700)+T(cx,143,'较大的电池，专人处理',10,GR,'middle');
 cx=50;cy=190;o+=dia(cx,cy,34)+P('M'+cx+' '+(cy-34)+'l14 14h-28Z',INK)+P('M'+cx+' '+(cy+34)+'l14-14h-28Z',INK);
 o+=T(92,186,'限量标记（LQ）',11.5,INK,null,700)+T(92,202,'喷雾罐、香水、清洁剂',10,GR);
 cx=250;cy=190;o+=dia(cx,cy,34,'#e53935')+P('M'+cx+' '+(cy-18)+'c8 8 10 14 6 22c-2-4-4-5-6-8c-2 5-6 6-6 12a8 8 0 0 0 16 0',null,INK,1.8)+T(cx,cy+28,'3',10,INK,'middle',800);
 o+=T(292,186,'第 3 类',11.5,INK,null,700)+T(292,202,'易燃液体',10,GR);
 return sv(236,o)};
F.labelpos=function(){var o=R(0,0,360,206,PA);
 function bx(x,t,ok,draw){var s=R(x,34,74,96,'#d8b98a',INK,0,1.3)+L(x+37,34,x+37,130,'#a98755',1.2,'5 3')+draw(x)+C(x+37,152,11,ok?GN:RD)+P(ok?'M'+(x+31)+' 152l4 5 8-9':'M'+(x+32)+' 147l10 10m0-10l-10 10',null,WH,2.4);return s+T(x+37,180,t[0],10.5,INK,'middle',600)+(t[1]?T(x+37,194,t[1],10,GR,'middle'):'')}
 function lab(x,y,w,h,rot){return '<g transform="rotate('+(rot||0)+' '+(x+w/2)+' '+(y+h/2)+')">'+R(x,y,w,h,WH,INK,1,1)+BC(x+3,y+h-12,w-6,8,x)+L(x+3,y+5,x+w-8,y+5,INK,1)+L(x+3,y+10,x+w-14,y+10,INK,1)+'</g>'}
 o+=T(180,20,'从上往下看箱子的最大面（虚线是箱缝）',11,GR,'middle');
 o+=bx(12,['平贴在一侧','不压箱缝'],1,function(x){return lab(x+42,54,28,42)});
 o+=bx(98,['跨箱缝','开箱会划断'],0,function(x){return lab(x+22,54,30,42)});
 o+=bx(184,['包过棱角','条码被折'],0,function(x){return lab(x+56,58,30,40)+R(x+74,34,14,96,PA)+L(x+74,34,x+74,130,INK,1.3)});
 o+=bx(270,['旧面单没撕','分拣会送错'],0,function(x){return lab(x+4,44,28,38,-8)+lab(x+42,70,28,42)+L(x+4,44,x+32,82,RD,1.5)});
 return sv(206,o)};
F.fork=function(){var o=R(0,0,360,330,PA),nm=[['手动托盘车','Handhubwagen'],['电动托盘车','Niederhubwagen'],['电动堆高车','Hochhubwagen'],['平衡重叉车','Frontstapler'],['前移式叉车','Schubmaststapler'],['拣货车','Kommissionierer']];
 function wh(x,y,r){return C(x,y,r||7,'#2b2f35',INK,1)+C(x,y,2,GR)}
 nm.forEach(function(n,i){var x=10+(i%3)*116,y=10+Math.floor(i/3)*160,g='',gy=y+104;o+=R(x,y,108,150,WH,LT,6,1);
  g+=L(x+6,gy+8,x+102,gy+8,LT,2);
  if(i==0)g+=R(x+18,gy-4,56,5,AM,INK,0,1)+wh(x+26,gy+3,4)+wh(x+78,gy+2,6)+R(x+72,gy-22,14,18,AM,INK,2,1)+L(x+84,gy-20,x+96,gy-66,INK,3)+L(x+90,gy-68,x+102,gy-64,INK,3);
  if(i==1)g+=R(x+14,gy-4,50,5,AM,INK,0,1)+wh(x+22,gy+3,4)+R(x+62,gy-34,24,32,AM,INK,3,1)+wh(x+74,gy+1,7)+L(x+84,gy-30,x+96,gy-62,INK,3)+C(x+97,gy-64,4,INK);
  if(i==2)g+=R(x+56,gy-86,5,84,'#3a3f45')+R(x+14,gy-52,44,5,AM,INK,0,1)+R(x+20,gy-70,30,18,'#d8b98a',INK,0,1)+R(x+62,gy-36,24,34,AM,INK,3,1)+wh(x+74,gy+1,7)+wh(x+24,gy+3,4)+L(x+18,gy+2,x+60,gy+2,INK,2.5)+L(x+84,gy-30,x+96,gy-58,INK,3);
  if(i==3)g+=R(x+22,gy-88,5,88,'#3a3f45')+R(x+4,gy-7,20,4,'#3a3f45')+R(x+30,gy-34,60,30,AM,INK,5,1)+P('M'+(x+34)+' '+(gy-34)+'v-36h44l6 36',null,INK,3)+R(x+78,gy-24,14,20,'#3a3f45',null,3)+wh(x+42,gy,9)+wh(x+80,gy,8)+C(x+56,gy-48,6,'#3a3f45')+L(x+56,gy-42,x+56,gy-34,'#3a3f45',5);
  if(i==4)g+=R(x+30,gy-96,6,96,'#3a3f45')+R(x+8,gy-70,24,4,'#3a3f45')+R(x+10,gy-88,22,18,'#d8b98a',INK,0,1)+R(x+40,gy-40,50,36,AM,INK,5,1)+P('M'+(x+46)+' '+(gy-40)+'v-30h34v30',null,INK,3)+L(x+14,gy+2,x+60,gy+2,INK,3.5)+wh(x+18,gy+3,4)+wh(x+76,gy,9);
  if(i==5)g+=R(x+50,gy-90,5,90,'#3a3f45')+R(x+56,gy-44,34,6,AM,INK,0,1)+P('M'+(x+58)+' '+(gy-44)+'v-26h30v26',null,INK,2.5)+C(x+72,gy-62,5,'#3a3f45')+L(x+72,gy-57,x+72,gy-44,'#3a3f45',5)+R(x+12,gy-46,40,4,'#3a3f45')+R(x+56,gy-20,30,18,AM,INK,3,1)+wh(x+70,gy+1,7)+wh(x+22,gy+3,4)+L(x+16,gy+2,x+56,gy+2,INK,2.5);
  o+=g+T(x+54,y+130,n[0],12,INK,'middle',700)+T(x+54,y+144,n[1],9.5,GR,'middle')});return sv(330,o)};
F.loaddiag=function(){var o=R(0,0,360,236,PA);
 o+=R(18,30,8,130,'#3a3f45')+L(26,150,150,150,INK,4)+R(30,96,70,54,'#d8b98a',INK,0,1.3)+C(65,123,4,RD)+L(26,170,65,170,RD,1.5)+L(26,164,26,176,RD,1.5)+L(65,164,65,176,RD,1.5)+T(46,188,'重心距 c',11,RD,'middle',700);
 o+=R(96,60,60,36,'none',GR,0,1.2)+T(126,54,'货越长，重心越靠外',10,GR,'middle');
 o+=R(182,22,164,132,WH,INK,3,1.3)+T(264,40,'示例（看本车铭牌）',10.5,GR,'middle');
 [['重心距','举升 3 m','举升 5 m'],['500 mm','2000 kg','1600 kg'],['600 mm','1750 kg','1400 kg'],['800 mm','1400 kg','1100 kg']].forEach(function(r,i){var y=60+i*24;r.forEach(function(c,j){o+=T([190,240,294][j],y,c,i?11:10,i?INK:GR,null,i&&j?700:null)});if(i<3)o+=L(188,y+8,340,y+8,LT,1)});
 o+=T(18,212,'铭牌上的额定起重量只在规定的重心距和高度内成立。',11.5,INK)+T(18,228,'货叉没叉到底、货偏在一边，都算重心外移。',11.5,GR);return sv(236,o)};
F.signshape=function(){var o=R(0,0,360,128,PA),d=[['逃生 · 急救',GN],['消防器材',RD],['警告','#f5b400'],['必须做',BL],['禁止',WH]];
 d.forEach(function(r,i){var cx=38+i*71,cy=44;
  if(i<2)o+=R(cx-22,cy-22,44,44,r[1],null,3);
  if(i==2)o+=P('M'+cx+' '+(cy-24)+'l26 46h-52Z',r[1],INK,2.5);
  if(i==3)o+=C(cx,cy,23,r[1]);
  if(i==4)o+=C(cx,cy,21,WH,RD,5)+L(cx-15,cy-15,cx+15,cy+15,RD,5);
  o+=T(cx,90,r[0],11.5,INK,'middle',700)+T(cx,106,['绿色方形','红色方形','黄色三角','蓝色圆形','红圈斜杠'][i],10,GR,'middle')});return sv(128,o)};
F.pallet=function(){var o=R(0,0,360,248,PA);
 function pl(x,y,w,h,n,t,sub,f){var s=R(x,y,w,h,f||'#d9b07a',INK,0,1.3);for(var i=1;i<n;i++)s+=L(x,y+i*h/n,x+w,y+i*h/n,'#8a6a3d',1);return s+T(x+w/2,y+h+15,t,11,INK,'middle',700)+T(x+w/2,y+h+29,sub,10,GR,'middle')}
 o+=pl(14,14,108,72,5,'欧标 EPAL 1','1200 × 800 · 可交换');
 o+=pl(134,14,108,90,7,'工业托盘','1200 × 1000');
 o+=pl(258,14,72,54,4,'半托','800 × 600');
 o+=R(14,140,99,71,'#e6cfa6',INK,0,1.3);for(var q=1;q<6;q++)o+=L(14,140+q*11.8,113,140+q*11.8,'#8a6a3d',1);
 o+=T(63,226,'一次性托盘',11,INK,'middle',700)+T(63,240,'尺寸不固定 · 不可交换',10,GR,'middle');
 o+=R(134,140,108,72,'#cfd4da',INK,0,1.3);for(var i=1;i<9;i++)o+=L(134+i*12,140,134+i*12,212,'#7c838c',.8);for(var j=1;j<6;j++)o+=L(134,140+j*12,242,140+j*12,'#7c838c',.8);
 o+=T(188,226,'网格箱 Gitterbox',11,INK,'middle',700)+T(188,240,'底面 1200 × 800',10,GR,'middle');
 o+=R(258,140,90,60,'#2f6fd0',INK,0,1.3)+L(258,160,348,160,'#1d4f9c',1)+L(258,180,348,180,'#1d4f9c',1)+T(303,226,'租赁托盘',11,INK,'middle',700)+T(303,240,'整体蓝色或红色',10,GR,'middle');
 return sv(248,o)};
F.palmark=function(){var o=R(0,0,360,176,PA);
 o+=R(16,40,328,12,'#d9b07a',INK,0,1.3);[16,154,294].forEach(function(x){o+=R(x,52,50,34,'#c99d62',INK,0,1.3)});o+=R(16,86,328,10,'#d9b07a',INK,0,1.3);
 o+='<ellipse cx="41" cy="69" rx="19" ry="10" fill="none" stroke="'+INK+'" stroke-width="1.3"/>'+T(41,73,'EPAL',9,INK,'middle',800);
 o+='<ellipse cx="319" cy="69" rx="19" ry="10" fill="none" stroke="'+INK+'" stroke-width="1.3"/>'+T(319,73,'EPAL',9,INK,'middle',800);
 o+=T(179,64,'IPPC · HT',7.5,INK,'middle',700)+T(179,76,'D-000-9-12',7.5,INK,'middle');
 o+=N(1,41,30)+N(2,179,30)+N(3,319,30);
 o+=T(180,20,'1200 mm 长边，三个墩',11,GR,'middle');
 ['左右角墩：椭圆圈里的 EPAL（旧托盘也有 EUR）','中墩：IPPC + HT、国家和厂家编号、年月','标记认不出来的托盘不能交换'].forEach(function(s,i){o+=N(i+1,24,120+i*19)+T(38,124+i*19,s,11)});
 return sv(176,o)};
F.rack=function(){var o=R(0,0,360,316,PA),nm=[['地堆','Blocklager'],['横梁式托盘货架','Palettenregal'],['层板货架','Fachbodenregal'],['悬臂货架','Kragarmregal'],['驶入式货架','Einfahrregal'],['流利式货架','Durchlaufregal']];
 function pb(x,y,w,h){return R(x,y,w,h,'#d8b98a',INK,0,1)+R(x,y+h,w,3,'#8a6a3d')}
 nm.forEach(function(n,i){var x=10+(i%3)*116,y=10+Math.floor(i/3)*152,g='',gy=y+106;o+=R(x,y,108,142,WH,LT,6,1)+L(x+6,gy,x+102,gy,GR,1.5);
  if(i==0){for(var c=0;c<3;c++)for(var r=0;r<3-(c==2?1:0);r++)g+=pb(x+12+c*30,gy-22-r*24,26,19);g+=L(x+10,gy+4,x+100,gy+4,AM,2,'6 4')}
  if(i==1){g+=R(x+12,gy-90,4,90,BL)+R(x+92,gy-90,4,90,BL);[30,60].forEach(function(h){g+=R(x+12,gy-h-2,84,4,'#f08a24')});[0,30,60].forEach(function(h){g+=pb(x+20,gy-h-(h?26:22),30,h?21:19)+pb(x+58,gy-h-(h?26:22),30,h?21:19)})}
  if(i==2){g+=R(x+14,gy-90,3,90,GR)+R(x+91,gy-90,3,90,GR);[0,22,44,66,88].forEach(function(h,k){g+=R(x+14,gy-h-2,80,2.5,GR);if(k<4)for(var b=0;b<4;b++)g+=R(x+20+b*18,gy-h-16,13,13,['#d8b98a','#9cc3f0','#f3c6c0','#cfe7c9'][(b+k)%4],INK,0,.8)})}
  if(i==3){g+=R(x+50,gy-92,8,92,BL)+R(x+36,gy-4,36,4,BL);[22,48,74].forEach(function(h){g+=R(x+14,gy-h,80,4,'#f08a24')+R(x+10,gy-h-8,88,7,'#b9bec5',INK,2,.8)})}
  if(i==4){[14,44,74].forEach(function(xx){g+=R(x+xx,gy-90,3,90,BL)});g+=R(x+91,gy-90,3,90,BL);[30,60].forEach(function(h){[14,44,74].forEach(function(xx){g+=R(x+xx,gy-h,8,2.5,'#f08a24')+R(x+xx+12,gy-h,8,2.5,'#f08a24')})});[0,30,60].forEach(function(h){g+=pb(x+18,gy-h-22,24,19)+pb(x+48,gy-h-22,24,19)});g+=AR(x+84,gy-12,x+78,gy-12,RD)}
  if(i==5){g+=R(x+12,gy-90,4,90,BL)+R(x+92,gy-90,4,90,BL);[26,62].forEach(function(h){g+=P('M'+(x+14)+' '+(gy-h-12)+'L'+(x+94)+' '+(gy-h),null,'#f08a24',3);for(var b=0;b<3;b++)g+=R(x+20+b*24,gy-h-27+b*3.6,18,15,'#d8b98a',INK,0,.8);g+=AR(x+30,gy-h-34,x+74,gy-h-27,RD)})}
  o+=g+T(x+54,y+124,n[0],11.5,INK,'middle',700)+T(x+54,y+137,n[1],9.5,GR,'middle')});return sv(316,o)};
F.rackparts=function(){var o=R(0,0,360,284,PA),gy=236;
 o+=L(10,gy,220,gy,GR,2)+R(24,40,8,gy-40,BL)+R(190,40,8,gy-40,BL);for(var k=0;k<6;k++)o+=L(26,60+k*30,30,75+k*30,'#0e3f80',1)+L(192,60+k*30,196,75+k*30,'#0e3f80',1);
 [70,140].forEach(function(h){o+=R(24,gy-h-3,174,7,'#f08a24',INK,0,1)+C(36,gy-h+.5,2.2,INK)+C(186,gy-h+.5,2.2,INK)});
 [0,70,140].forEach(function(h){[40,116].forEach(function(x){o+=R(x,gy-h-(h?44:40),64,h?37:36,'#d8b98a',INK,0,1)+R(x,gy-h-(h?7:4),64,4,'#8a6a3d')})});
 o+=R(16,gy-22,24,22,'#ffd400',INK,3,1.3)+R(182,gy-22,24,22,'#ffd400',INK,3,1.3);
 o+=R(80,6,62,36,WH,INK,2,1.2)+T(111,19,'Fachlast',8,INK,'middle',700)+T(111,29,'2000 kg',8,INK,'middle')+T(111,38,'Feldlast 6000 kg',6.5,GR,'middle');
 [[28,30],[111,gy-69.5],[210,gy-140],[28,gy-34],[152,24]].forEach(function(p,i){o+=N(i+1,p[0],p[1])});
 o+=LEG(['立柱 Ständer','横梁 Traverse','安全销','防撞护脚','承重牌（数字示例）'],240,50,32,11.5);
 o+=T(232,68,'撞弯就要报',10.5,GR)+T(232,100,'托盘两边都压上',10.5,GR)+T(232,132,'两端都要有',10.5,GR)+T(232,164,'保护立柱底部',10.5,GR)+T(232,196,'这是上限',10.5,GR);
 o+=T(12,262,'重货放下层。托盘前后居中，货不悬出。',11.5,INK)+T(12,278,'坏托盘不上架。',11.5,GR);return sv(284,o)};
F.printhead=function(){var o=R(0,0,360,214,PA);
 function base(x,t,sub){return R(x,12,164,190,WH,LT,6,1)+T(x+82,32,t,12.5,INK,'middle',700)+T(x+82,47,sub,10,GR,'middle')}
 o+=base(10,'热敏','Thermodirekt');
 o+=R(64,66,56,22,'#3a3f45',null,3)+T(92,81,'打印头',10,WH,'middle')+P('M88 88h8l-2 6h-4Z',RD);
 o+=L(22,98,162,98,INK,3)+L(22,101.5,162,101.5,'#b9bec5',3)+R(112,95.5,12,3,INK)+R(128,95.5,6,3,INK)+R(138,95.5,14,3,INK);
 o+=C(92,120,16,'#6b7280',INK,1.3)+T(92,124,'胶辊',9.5,WH,'middle');
 o+=T(92,158,'纸面涂层遇热变黑',11,INK,'middle')+T(92,174,'不用碳带',11,GN,'middle',700)+T(92,190,'怕热 · 怕晒 · 怕酒精',10,GR,'middle');
 o+=base(186,'热转印','Thermotransfer');
 o+=R(240,66,56,22,'#3a3f45',null,3)+T(268,81,'打印头',10,WH,'middle')+P('M264 88h8l-2 6h-4Z',RD);
 o+=C(206,72,10,'#222',INK,1)+C(330,72,7,'#222',INK,1)+P('M214 78L262 95.5h14L324 76',null,'#222',2.5)+T(206,60,'碳带',9.5,GR,'middle');
 o+=L(198,99,338,99,'#b9bec5',3)+R(288,96.5,12,2.6,INK)+R(304,96.5,6,2.6,INK)+R(314,96.5,14,2.6,INK);
 o+=C(268,120,16,'#6b7280',INK,1.3)+T(268,124,'胶辊',9.5,WH,'middle');
 o+=T(268,158,'把碳带上的墨烫到纸上',11,INK,'middle')+T(268,174,'要碳带',11,RD,'middle',700)+T(268,190,'耐磨 · 耐晒 · 能放很久',10,GR,'middle');
 return sv(214,o)};
F.labelsize=function(){var o=R(0,0,360,296,PA);
 function lb(x,y,w,h,t,s){return R(x,y,w,h,WH,INK,3,1.3)+T(x+w/2,y+h/2-(s?2:-4),t,w<60?9:11,INK,'middle',700)+(s?T(x+w/2,y+h/2+12,s,w<60?8:9.5,GR,'middle'):'')}
 o+=lb(10,12,118,168,'148 × 210','A5 · 托标');
 o+=lb(140,12,80,120,'100 × 150','面单 · 箱标');
 o+=lb(232,12,84,118,'105 × 148','A6');
 o+=lb(140,142,80,80,'100 × 100','箱唛');
 o+=lb(232,142,80,40,'100 × 50','库位标');
 o+=lb(232,192,48,32,'60 × 40');
 o+=lb(288,192,40,20,'50 × 25');
 o+=T(10,204,'单位 mm，同一比例',11,GR)+T(10,246,'100 × 150 和 105 × 148 很像，',11.5,INK)+T(10,262,'装错了内容会被切掉一边。',11.5,INK)+T(10,284,'买纸前量一下，或看旧卷的外包装。',11,GR);
 return sv(296,o)};

const SIGN_NAMES = { E001: '紧急出口 ←', E002: '紧急出口 →', F001: '灭火器', F002: '消防软管', F005: '报警按钮', W001: '一般警告', W014: '当心叉车', M001: '一般指令', M024: '走行人通道', P001: '一般禁止', P009: '禁止攀爬' };
F.signs = function () {
  return '<div class="hbk-signs">' + Object.keys(SIGN_NAMES).filter(k => SIGNS[k]).map(k => '<div>' + SIGNS[k] + '<b>' + k + '</b>' + e(SIGN_NAMES[k]) + '</div>').join('') + '</div>';
};

/** The figure's markup (an <svg> or the signs grid), or '' for a name this module does not draw. */
export function figureMarkup(name, args) {
  return Object.hasOwn(F, name) ? F[name](args && typeof args === 'object' ? args : {}) : '';
}
export const FIGURE_NAMES = Object.keys(F);
