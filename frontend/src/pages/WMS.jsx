import { useEffect, useMemo, useState } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { ClipboardList, PackageCheck, ScanLine, Truck, Printer, RefreshCw, ArrowRightLeft } from 'lucide-react';

const BUSINESS = { drop_ship:'一件代发', fba:'FBA', temu:'Temu', tiktok:'TikTok', shein:'SHEIN', fast_transfer:'快转/备货中转', general:'通用仓储' };
const DOC = { inbound:'入库', outbound:'出库', return:'逆向退货', count:'盘点', transfer:'库内移库', fast_transfer:'快转' };
const STATUS = { planned:'待作业', in_progress:'进行中', exception:'有差异', completed:'已完成', cancelled:'已取消' };
const field = { width:'100%', minHeight:42, border:'1px solid var(--bd)', borderRadius:10, background:'var(--bg)', color:'var(--tx)', padding:'8px 10px', font:'inherit' };
const box = { background:'var(--card)', border:'1px solid var(--bd)', borderRadius:14, padding:16 };

export default function WMS({ token, user, mobileOnly = false }) {
  const toast = useToast();
  const [meta, setMeta] = useState({ warehouses:[], business_types:[], document_types:[] });
  const [warehouse, setWarehouse] = useState('');
  const [tab, setTab] = useState(mobileOnly ? 'pda' : 'overview');
  const [summary, setSummary] = useState({});
  const [docs, setDocs] = useState([]);
  const [inventory, setInventory] = useState([]);
  const [yard, setYard] = useState({ docks:[], vehicles:[] });
  const [events, setEvents] = useState([]);
  const [selected, setSelected] = useState(null);
  const [busy, setBusy] = useState(false);
  const [label, setLabel] = useState(null);
  const [docForm, setDocForm] = useState({ doc_type:'inbound', business_type:'drop_ship', owner_code:'', source_channel:'', external_ref:'', lines:'', sku:'', quantity:'1', bin:'' });
  const [scanForm, setScanForm] = useState({ action:'receive', sku:'', quantity:'1', lot_no:'', fnsku:'', from_bin:'', to_bin:'', expected_quantity:'', note:'', disposition:'restock' });
  const [vehicleForm, setVehicleForm] = useState({ plate_no:'', carrier:'', driver_name:'', phone:'', direction:'inbound', appointment_ref:'' });
  const [dockCode, setDockCode] = useState('');
  const [adjustForm, setAdjustForm] = useState({sku:'',owner_code:'',bin_code:'',quantity_delta:'',reason:''});
  const [labelForm, setLabelForm] = useState({ label_type:'carton', code:'', title:'神益集团', sku:'', fnsku:'', quantity:'', owner_code:'' });

  const load = async (code = warehouse) => {
    if (!code) return;
    const [s,d,i,y,e] = await Promise.all([
      api('/api/v1/wms/summary?warehouse_code='+encodeURIComponent(code), {token}),
      api('/api/v1/wms/documents?warehouse_code='+encodeURIComponent(code), {token}),
      api('/api/v1/wms/inventory?warehouse_code='+encodeURIComponent(code), {token}),
      api('/api/v1/wms/yard?warehouse_code='+encodeURIComponent(code), {token}),
      api('/api/v1/wms/events?warehouse_code='+encodeURIComponent(code), {token}),
    ]);
    setSummary(s); setDocs(d); setInventory(i); setYard(y); setEvents(e);
    setSelected(current => current ? d.find(x => x.id===current.id) || null : null);
  };
  useEffect(() => {
    api('/api/v1/wms/meta', {token}).then(m => { setMeta(m); if(m.warehouses?.length) setWarehouse(m.warehouses[0].code); }).catch(e => toast(e.message,'err'));
  }, [token]);
  useEffect(() => { if (warehouse) load().catch(e => toast(e.message,'err')); }, [warehouse]);
  const pdaAction = useMemo(() => ({ inbound:'receive', outbound:'pick', return:'inspect', count:'count', transfer:'putaway', fast_transfer:'pick' }[selected?.doc_type] || 'receive'), [selected]);

  const createDocument = async ev => {
    ev.preventDefault(); setBusy(true);
    try {
      const lines = docForm.lines.trim() ? docForm.lines.split('\\n').map(row=>row.split(',').map(x=>x.trim())).filter(row=>row[0]).map(row=>({sku:row[0],quantity:Number(row[1]||1),bin_code:row[2]||null})) : (docForm.sku.trim() ? [{sku:docForm.sku.trim(), quantity:Number(docForm.quantity), bin_code:docForm.bin || null}] : []);\n      if (lines.some(line=>!Number.isFinite(line.quantity)||line.quantity<=0)) throw new Error('商品明细数量必须大于零');
      const d=await api('/api/v1/wms/documents',{method:'POST',token,body:{doc_type:docForm.doc_type,business_type:docForm.business_type,warehouse_code:warehouse,owner_code:docForm.owner_code||null,source_channel:docForm.source_channel||null,external_ref:docForm.external_ref||null,lines}});
      setSelected(d); setScanForm(x=>({...x,action:({inbound:'receive',outbound:'pick',return:'inspect',count:'count',transfer:'putaway',fast_transfer:'pick'}[d.doc_type]||'receive')})); setTab(mobileOnly?'pda':'documents'); toast('单据已创建'); await load();
    } catch(e){toast(e.message,'err')} finally{setBusy(false)}
  };
  const scan = async ev => {
    ev.preventDefault(); if(!selected) return toast('先选择或创建一张单据','err');
    setBusy(true);
    try {
      const result=await api('/api/v1/wms/documents/'+selected.id+'/scan',{method:'POST',token,body:{...scanForm,quantity:Number(scanForm.quantity),expected_quantity:scanForm.expected_quantity===''?null:Number(scanForm.expected_quantity),event_key:crypto.randomUUID()}});
      toast(result.discrepancy?'已登记差异，追溯事件已留档':'扫码已记录'); await load();
      setScanForm(x=>({...x,sku:'',quantity:'1',expected_quantity:'',note:''}));
    }catch(e){toast(e.message,'err')}finally{setBusy(false)}
  };
  const status = async value => {
    if(!selected) return;
    try { const d=await api('/api/v1/wms/documents/'+selected.id+'/transition',{method:'POST',token,body:{status:value}}); setSelected(d); await load(); }
    catch(e){toast(e.message,'err')}
  };
  const registerVehicle = async ev => {
    ev.preventDefault(); setBusy(true);
    try { await api('/api/v1/wms/yard/vehicles',{method:'POST',token,body:{...vehicleForm,warehouse_code:warehouse}}); toast('车辆已报到进入待调度队列'); setVehicleForm({plate_no:'',carrier:'',driver_name:'',phone:'',direction:'inbound',appointment_ref:''}); await load(); }
    catch(e){toast(e.message,'err')}finally{setBusy(false)}
  };
  const addDock = async ev => {
    ev.preventDefault(); try { await api('/api/v1/wms/yard/docks',{method:'POST',token,body:{warehouse_code:warehouse,dock_code:dockCode,dock_type:'both'}}); setDockCode(''); await load(); } catch(e){toast(e.message,'err')}
  };
  const assignDock = async (vehicle,dock) => { try { await api('/api/v1/wms/yard/vehicles/'+vehicle+'/assign/'+dock,{method:'POST',token,body:{}}); toast('月台分配完成'); await load(); }catch(e){toast(e.message,'err')} };
  const dispatchVehicle = async id => { try { await api('/api/v1/wms/yard/vehicles/'+id+'/dispatch',{method:'POST',token,body:{}}); toast('车辆已调度放行'); await load(); }catch(e){toast(e.message,'err')} };
  const adjustInventory = async ev => { ev.preventDefault(); try { await api('/api/v1/wms/inventory/adjust',{method:'POST',token,body:{...adjustForm,warehouse_code:warehouse,quantity_delta:Number(adjustForm.quantity_delta),event_key:crypto.randomUUID()}}); toast('库存调整已登记并写入追溯'); setAdjustForm({sku:'',owner_code:'',bin_code:'',quantity_delta:'',reason:''}); await load(); } catch(e){toast(e.message,'err')} };
  const generateLabel = async ev => {
    ev.preventDefault(); try { const d=await api('/api/v1/wms/labels/generate',{method:'POST',token,body:{...labelForm,warehouse_code:warehouse,quantity:labelForm.quantity?Number(labelForm.quantity):null}}); setLabel(d); } catch(e){toast(e.message,'err')}
  };
  const fieldEl=(labelText,element)=><label style={{display:'grid',gap:5,fontSize:12,color:'var(--tx2)'}}>{labelText}{element}</label>;
  const select=(value,onChange,items)=><select style={field} value={value} onChange={onChange}>{items.map(([v,t])=><option key={v} value={v}>{t}</option>)}</select>;
  const tabs = mobileOnly ? [['pda','PDA扫码'],['documents','我的单据'],['yard','车辆月台']] : [['overview','作业总览'],['documents','入库 / 出库 / 逆向'],['inventory','库存与盘点'],['yard','月台与车辆'],['labels','标签中心'],['trace','差异追溯'],['pda','移动作业端']];
  const newDocForm = <form onSubmit={createDocument} style={{...box,display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(170px,1fr))',gap:10,marginBottom:14}}>
    {fieldEl('流程类型',select(docForm.doc_type,e=>setDocForm({...docForm,doc_type:e.target.value}),Object.entries(DOC)))}
    {fieldEl('业务线',select(docForm.business_type,e=>setDocForm({...docForm,business_type:e.target.value}),Object.entries(BUSINESS)))}
    {fieldEl('客户 / 货主编码',<input style={field} value={docForm.owner_code} onChange={e=>setDocForm({...docForm,owner_code:e.target.value})} placeholder="按客户/货主隔离"/> )}
    {fieldEl('平台/来源',<input style={field} value={docForm.source_channel} onChange={e=>setDocForm({...docForm,source_channel:e.target.value})} placeholder="Amazon / Temu / TikTok / SHEIN"/> )}
    {fieldEl('外部单号',<input style={field} value={docForm.external_ref} onChange={e=>setDocForm({...docForm,external_ref:e.target.value})}/> )}
    {fieldEl('SKU（首行）',<input style={field} value={docForm.sku} onChange={e=>setDocForm({...docForm,sku:e.target.value})} placeholder="盘点单可留空"/> )}
    {fieldEl('数量',<input style={field} type="number" min="0.01" step="any" value={docForm.quantity} onChange={e=>setDocForm({...docForm,quantity:e.target.value})}/> )}
    {fieldEl('目标库位',<input style={field} value={docForm.bin} onChange={e=>setDocForm({...docForm,bin:e.target.value})}/> )}
    <button className="b bga" disabled={busy} style={{alignSelf:'end',minHeight:42}}>创建作业单</button>
  </form>;

  return <div style={{padding:mobileOnly?'12px 10px 28px':undefined}}>
    <div style={{display:'flex',justifyContent:'space-between',alignItems:'center',gap:10,flexWrap:'wrap',marginBottom:14}}>
      <div><h2 style={{margin:'0 0 4px',fontSize:mobileOnly?21:24}}>神益仓储执行中心</h2><div style={{color:'var(--tx3)',fontSize:12}}>一件代发 · FBA · Temu · TikTok · SHEIN · 快转 · 逆向</div></div>
      <div style={{display:'flex',gap:8}}>{select(warehouse,e=>setWarehouse(e.target.value),meta.warehouses.map(w=>[w.code,w.name+' · '+w.code]))}<button className="b" onClick={()=>load().catch(e=>toast(e.message,'err'))} aria-label="刷新"><RefreshCw size={16}/></button><button className="b" onClick={()=>{window.location.href=mobileOnly?'/wms':'/wms-mobile'}}>{mobileOnly?'后台工作台':'手持作业端'}</button></div>
    </div>
    <div className="tb" style={{overflowX:'auto',marginBottom:14}}>{tabs.map(([key,name])=><button key={key} className={'tbn '+(tab===key?'on':'')} onClick={()=>setTab(key)}>{name}</button>)}</div>
    {tab==='overview'&&<div style={{display:'grid',gap:14}}>
      <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(150px,1fr))',gap:10}}>{[['待办单据',summary.documents_open||0,ClipboardList],['异常待处理',summary.exceptions||0,ArrowRightLeft],['有库存SKU',summary.sku_count||0,PackageCheck],['待调度车辆',summary.vehicle_waiting||0,Truck]].map(([t,v,I])=><div key={t} style={box}><I size={19}/><div style={{fontSize:24,fontWeight:750,marginTop:12}}>{v}</div><div style={{color:'var(--tx3)',fontSize:12}}>{t}</div></div>)}</div>
      <div style={{...box,display:'flex',gap:9,flexWrap:'wrap'}}>{Object.entries(BUSINESS).filter(([k])=>k!=='general').map(([k,v])=><span className="mz-badge" key={k}>{v}</span>)}</div>
      {newDocForm}
    </div>}
    {tab==='documents'&&<div>{newDocForm}<div style={{display:'grid',gap:8}}>{docs.map(d=><button key={d.id} onClick={()=>{setSelected(d);setTab(mobileOnly?'pda':'documents')}} style={{...box,textAlign:'left',color:'var(--tx)',cursor:'pointer',display:'flex',justifyContent:'space-between',gap:8,alignItems:'center'}}><span><b>{d.doc_no}</b><span style={{marginLeft:10}}>{DOC[d.doc_type]||d.doc_type} · {BUSINESS[d.business_type]||d.business_type}</span><small style={{display:'block',color:'var(--tx3)',marginTop:4}}>{d.external_ref||'无外部单号'} · {d.owner_code||'未绑定货主'} · {new Date(d.created_at).toLocaleString()}</small></span><span className="mz-badge">{STATUS[d.status]||d.status}</span></button>)}</div></div>}
    {tab==='pda'&&<div style={{maxWidth:680,margin:'0 auto',display:'grid',gap:12}}>
      {!selected&&<div style={box}><h3>选择当前作业单</h3><div style={{display:'grid',gap:8}}>{docs.filter(d=>!['completed','cancelled'].includes(d.status)).slice(0,20).map(d=><button className="b" key={d.id} onClick={()=>{setSelected(d);setScanForm(x=>({...x,action:({inbound:'receive',outbound:'pick',return:'inspect',count:'count',transfer:'putaway',fast_transfer:'pick'}[d.doc_type]||'receive')}))}}>{d.doc_no} · {DOC[d.doc_type]} · {STATUS[d.status]}</button>)}</div></div>}
      {selected&&<><div style={{...box,background:'var(--ac)',color:'#fff'}}><b style={{fontSize:20}}>{selected.doc_no}</b><div style={{marginTop:5}}>{DOC[selected.doc_type]} · {BUSINESS[selected.business_type]} · {selected.warehouse_code}</div><button className="b" style={{marginTop:10}} onClick={()=>setSelected(null)}>切换单据</button></div>
      <form onSubmit={scan} style={{...box,display:'grid',gap:12}}><h3 style={{margin:0}}><ScanLine size={19}/> 扫码作业</h3>
        {fieldEl('动作',select(scanForm.action,e=>setScanForm({...scanForm,action:e.target.value}),[['receive','收货'],['putaway','上架/移位'],['pick','拣货'],['pack','复核打包'],['ship','出库交接'],['inspect','退货质检'],['count','盘点'],['label','贴标'],['transfer','快转/转仓']]))}
        {fieldEl('扫码 SKU / 箱号',<input autoFocus style={{...field,minHeight:54,fontSize:18}} value={scanForm.sku} onChange={e=>setScanForm({...scanForm,sku:e.target.value})} placeholder="扫描枪或输入编码" required={['receive','putaway','pick','transfer','inspect'].includes(scanForm.action)}/> )}
        <div style={{display:'grid',gridTemplateColumns:'1fr 1fr',gap:8}}>{fieldEl('数量',<input style={field} type="number" min="0.01" step="any" value={scanForm.quantity} onChange={e=>setScanForm({...scanForm,quantity:e.target.value})}/>)}{fieldEl('批次',<input style={field} value={scanForm.lot_no} onChange={e=>setScanForm({...scanForm,lot_no:e.target.value})}/> )}</div>
        <div style={{display:'grid',gridTemplateColumns:'1fr 1fr',gap:8}}>{fieldEl('来源库位',<input style={field} value={scanForm.from_bin} onChange={e=>setScanForm({...scanForm,from_bin:e.target.value})}/>)}{fieldEl('目标库位',<input style={field} value={scanForm.to_bin} onChange={e=>setScanForm({...scanForm,to_bin:e.target.value})}/> )}</div>
        {scanForm.action==='inspect'&&fieldEl('退货质检去向',select(scanForm.disposition,e=>setScanForm({...scanForm,disposition:e.target.value}),[['restock','合格，重新上架'],['quarantine','待处理，隔离库位'],['damaged','破损，等待审批'],['dispose','报废，等待审批']]))}{fieldEl('FNSKU / 期望数量',<div style={{display:'flex',gap:8}}><input style={field} placeholder="FNSKU" value={scanForm.fnsku} onChange={e=>setScanForm({...scanForm,fnsku:e.target.value})}/><input style={field} type="number" placeholder="应有数量" value={scanForm.expected_quantity} onChange={e=>setScanForm({...scanForm,expected_quantity:e.target.value})}/></div>)}
        {fieldEl('差异备注',<input style={field} value={scanForm.note} onChange={e=>setScanForm({...scanForm,note:e.target.value})} placeholder="破损、短收、标签不符等"/> )}
        <button className="b bga" disabled={busy} style={{minHeight:52,fontSize:16}}>确认扫描并留痕</button>
        <div style={{display:'flex',gap:8}}>{selected.status==='planned'&&<button type="button" className="b" onClick={()=>status('in_progress')}>开始作业</button>}{['in_progress','exception'].includes(selected.status)&&<button type="button" className="b bga" onClick={()=>status('completed')}>完成单据</button>}<button type="button" className="b" onClick={()=>status('exception')}>标记异常</button></div>
      </form></>}
    </div>}
    {tab==='inventory'&&<div style={{display:'grid',gap:12}}><form onSubmit={adjustInventory} style={{...box,display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(160px,1fr))',gap:8}}><h3 style={{gridColumn:'1/-1',margin:0}}>盘点差异 / 库存调整（必须留原因）</h3>{fieldEl('货主编码',<input style={field} value={adjustForm.owner_code} onChange={e=>setAdjustForm({...adjustForm,owner_code:e.target.value})}/>)}{fieldEl('SKU',<input required style={field} value={adjustForm.sku} onChange={e=>setAdjustForm({...adjustForm,sku:e.target.value})}/>)}{fieldEl('库位',<input style={field} value={adjustForm.bin_code} onChange={e=>setAdjustForm({...adjustForm,bin_code:e.target.value})}/>)}{fieldEl('调整数量（正增负减）',<input required type="number" step="any" style={field} value={adjustForm.quantity_delta} onChange={e=>setAdjustForm({...adjustForm,quantity_delta:e.target.value})}/>)}{fieldEl('原因',<input required minLength="5" style={field} value={adjustForm.reason} onChange={e=>setAdjustForm({...adjustForm,reason:e.target.value})}/>)}<button className="b bga" style={{alignSelf:'end'}}>登记调整</button></form><div style={{...box,overflowX:'auto'}}><h3>SKU / FNSKU / 批次 / 库位</h3><table style={{width:'100%',borderCollapse:'collapse',fontSize:13}}><thead><tr>{['SKU','FNSKU','货主','批次','库位','在库','预占','可用'].map(x=><th key={x} style={{textAlign:'left',padding:8,borderBottom:'1px solid var(--bd)'}}>{x}</th>)}</tr></thead><tbody>{inventory.map((r,i)=><tr key={r.id||i}>{[r.sku,r.fnsku||'—',r.owner_code||'—',r.lot_no||'—',r.bin_code||'未上架',r.quantity,r.reserved,r.available].map((v,j)=><td key={j} style={{padding:8,borderBottom:'1px solid var(--bd)'}}>{v}</td>)}</tr>)}</tbody></table>{!inventory.length&&<p style={{color:'var(--tx3)'}}>暂无在库记录。收货扫描后库存会进入账面。</p>}</div></div>
    {tab==='yard'&&<div style={{display:'grid',gap:12}}>
      <form onSubmit={registerVehicle} style={{...box,display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(150px,1fr))',gap:8}}><h3 style={{gridColumn:'1/-1',margin:0}}>车辆报到</h3>{fieldEl('车牌',<input required style={field} value={vehicleForm.plate_no} onChange={e=>setVehicleForm({...vehicleForm,plate_no:e.target.value})}/>)}{fieldEl('承运商',<input style={field} value={vehicleForm.carrier} onChange={e=>setVehicleForm({...vehicleForm,carrier:e.target.value})}/>)}{fieldEl('司机',<input style={field} value={vehicleForm.driver_name} onChange={e=>setVehicleForm({...vehicleForm,driver_name:e.target.value})}/>)}{fieldEl('电话',<input style={field} value={vehicleForm.phone} onChange={e=>setVehicleForm({...vehicleForm,phone:e.target.value})}/>)}{fieldEl('进出方向',select(vehicleForm.direction,e=>setVehicleForm({...vehicleForm,direction:e.target.value}),[['inbound','入场/到货'],['outbound','出场/发运']]))}{fieldEl('预约/单号',<input style={field} value={vehicleForm.appointment_ref} onChange={e=>setVehicleForm({...vehicleForm,appointment_ref:e.target.value})}/>)}<button className="b bga" disabled={busy}>车辆报到</button></form>
      <form onSubmit={addDock} style={{...box,display:'flex',gap:8,alignItems:'end'}}>{fieldEl('新增月台/垛口编号',<input style={field} value={dockCode} onChange={e=>setDockCode(e.target.value)} placeholder="如 D01"/>)}<button className="b">添加月台</button></form>
      <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(220px,1fr))',gap:9}}>{yard.docks.map(d=><div key={d.id} style={box}><b>月台 {d.dock_code}</b><div style={{color:'var(--tx3)',margin:'5px 0'}}>占用状态：{d.status==='available'?'空闲':'占用'} · {d.dock_type}</div>{d.current_vehicle_id&&<span>车辆ID：{d.current_vehicle_id}</span>}</div>)}</div>
      {yard.vehicles.map(v=><div key={v.id} style={{...box,display:'grid',gridTemplateColumns:'1fr auto',gap:8,alignItems:'center'}}><span><b>{v.plate_no}</b> · {v.carrier||'未填承运商'} · {v.driver_name||'司机待确认'}<small style={{display:'block',color:'var(--tx3)'}}>{v.appointment_ref||'无预约单'} · {v.status} · {new Date(v.reported_at).toLocaleString()}</small></span><span style={{display:'flex',gap:6}}>{!v.dock_id&&yard.docks.filter(d=>d.status==='available').map(d=><button key={d.id} className="b" onClick={()=>assignDock(v.id,d.id)}>调度至 {d.dock_code}</button>)}<button className="b bga" onClick={()=>dispatchVehicle(v.id)}>放行</button></span></div>)}
    </div>}
    {tab==='labels'&&<form onSubmit={generateLabel} style={{...box,display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(180px,1fr))',gap:10}}><h3 style={{gridColumn:'1/-1',margin:0}}><Printer size={18}/> 标签生成中心 · Zebra ZPL</h3>{fieldEl('标签类型',select(labelForm.label_type,e=>setLabelForm({...labelForm,label_type:e.target.value}),[['sku','商品 SKU'],['carton','箱唛'],['pallet','托盘标签'],['return','退货标签'],['fba','FBA/FNSKU'],['shipment','出库/物流交接']]))}{fieldEl('主条码/单号',<input required style={field} value={labelForm.code} onChange={e=>setLabelForm({...labelForm,code:e.target.value})}/>)}{fieldEl('标题',<input style={field} value={labelForm.title} onChange={e=>setLabelForm({...labelForm,title:e.target.value})}/>)}{fieldEl('SKU',<input style={field} value={labelForm.sku} onChange={e=>setLabelForm({...labelForm,sku:e.target.value})}/>)}{fieldEl('FNSKU',<input style={field} value={labelForm.fnsku} onChange={e=>setLabelForm({...labelForm,fnsku:e.target.value})}/>)}{fieldEl('数量',<input style={field} type="number" value={labelForm.quantity} onChange={e=>setLabelForm({...labelForm,quantity:e.target.value})}/>)}{fieldEl('货主',<input style={field} value={labelForm.owner_code} onChange={e=>setLabelForm({...labelForm,owner_code:e.target.value})}/>)}<button className="b bga" style={{alignSelf:'end'}}>生成标签</button>{label&&<div style={{gridColumn:'1/-1'}}><pre style={{whiteSpace:'pre-wrap',background:'#111827',color:'#d1fae5',padding:12,borderRadius:10}}>{label.zpl}</pre><button type="button" className="b" onClick={()=>{const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([label.zpl],{type:'text/plain'}));a.download=label.code+'.zpl';a.click();URL.revokeObjectURL(a.href)}}>下载 .zpl 文件</button></div>}</form>}
    {tab==='trace'&&<div style={{display:'grid',gap:8}}>{events.map(e=><div key={e.id} style={{...box,display:'grid',gridTemplateColumns:'150px 1fr',gap:8}}><b>{e.event_type}</b><span>{e.reference||'—'} · {e.sku||'—'} · {e.quantity??'—'} {e.from_bin||''} → {e.to_bin||''}<small style={{display:'block',color:'var(--tx3)'}}>{e.actor} · {new Date(e.occurred_at).toLocaleString()} · {e.details?.note||''}</small></span></div>)}</div>}
    {tab==='documents'&&selected&&!mobileOnly&&<div style={{position:'fixed',right:20,bottom:20,zIndex:10}}><button className="b bga" onClick={()=>setTab('pda')}><ScanLine size={16}/> PDA作业 {selected.doc_no}</button></div>}
  </div>;
}
