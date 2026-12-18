import { useEffect, useState } from 'react';
import { api } from '../services/api.js';

const path = '/api/v1/personnel/freight';
const practice = [
  ['同一车次有两个目的仓，怎么防止混装？', '分开暂存，逐箱核对目的仓和货件，交接前双人核对。'],
  ['平台已指定面单，系统又提示购买运单，怎么处理？', '核对包裹和平台指令，避免重复购标，向现场主管反馈冲突。'],
  ['打包后重量或围长超过渠道限制，怎么处理？', '复秤复尺，标记异常，向甲方核对渠道和包装，不能自行换单。'],
  ['旺季预约取消，货物已到月台，怎么处理？', '复核送仓指令和新窗口，分区暂存并向主管报告，记录甲方回复。'],
];
const scope = p => [p.program,p.site,p.fc,p.channel].join('\n');

export default function FreightTraining({token, refresh}) {
  const [data,setData] = useState(null);
  const [err,setErr] = useState('');
  const [packet,setPacket] = useState(null);
  const [sid,setSid] = useState('');
  const [busy,setBusy] = useState(false);
  const [message,setMessage] = useState('');
  const load = () => api(path,{token}).then(setData).catch(e=>setErr(e.message));
  useEffect(()=>{load();},[token]); // eslint-disable-line react-hooks/exhaustive-deps
  if(!data) return err?<p role="alert">{err}</p>:null;
  const [exercise,answer] = practice[Number(data.quarter.slice(-1))-1];
  const pending = data.rows.filter(r=>r.state!=='本季已更新');
  const current = packet && data.rows.find(r=>r.source_id===Number(sid)&&scope(r.packet)===scope(packet));
  async function importFile(e){
    const file=e.target.files?.[0];
    e.target.value='';
    if(!file)return;
    setPacket(null);setSid('');setErr('');setMessage('');
    try {
      if(file.size>65536)throw Error();
      const p=JSON.parse(await file.text());
      if(p?.format!=='freight-v1'||!p.program||!p.instruction||!p.checks||!p.limits)throw Error();
      setPacket(p);
    } catch {setErr('请使用 WMS 导出的单条培训摘要 JSON，文件不超过 64 KB。');}
  }
  async function publish(e){
    e.preventDefault();
    const form=new FormData(e.currentTarget);
    setBusy(true);setErr('');
    try{
      const r=await api(path,{method:'POST',token,body:{packet,source_id:Number(sid),quarter:data.quarter,
        previous:current?.previous||0,note:form.get('note'),exercise:form.get('exercise'),answer:form.get('answer')}});
      setMessage('已发布第 '+r.revision+' 版，可在下方查看教材和签收。');
      setPacket(null);await load();refresh();
    }catch(ex){setErr(ex.message);}finally{setBusy(false);}
  }
  const who=id=>data.sources.find(x=>x.id===id);
  return <details className="mz-card" style={{padding:16, marginBottom:14}}>
    <summary style={{cursor:'pointer',fontWeight:650}}>平台与承运商培训 · {data.quarter} · {pending.length} 份待复核</summary>
    <p>德国自然季度换版。先核对现行规定，再发布练习与操作步骤。签收单独留档，不改变甲方工单。</p>
    {!data.sources.length?<p>请先在作业管理中配置绑定仓库并可推送作业的接入源。</p>:
      <label>导入 WMS 培训摘要 <input type="file" accept=".json,application/json" onChange={importFile}/></label>}
    {data.rows.map(r=><div key={r.sop_id} style={{padding:'10px 0',borderBottom:'1px solid #d6e0ea'}}>
      <strong>{[who(r.source_id)?.warehouse,who(r.source_id)?.name,r.packet.name,r.packet.site,r.packet.fc,r.packet.channel].filter(Boolean).join(' · ')}</strong>
      <p>{r.quarter} 第 {r.previous} 版 · {r.state} · 依据复核日 {r.packet.review}</p>
      <button className="mz-btn mz-btn-s" onClick={()=>{setSid(String(r.source_id));setPacket(r.packet);setErr('');setMessage('');}}>用上期依据编写本季教材</button>
    </div>)}
    {packet&&<form key={JSON.stringify([scope(packet),packet.version,sid])} onSubmit={publish} style={{display:'grid',gap:10,marginTop:16}}>
      <select aria-label="仓库与推单源" required value={sid} onChange={e=>setSid(e.target.value)}>
        <option value="">选择仓库与甲方推单源</option>
        {data.sources.map(s=><option key={s.id} value={s.id}>{s.warehouse} · {s.name}</option>)}
      </select>
      <b>{[packet.name,packet.site,packet.fc,packet.channel,packet.carrier].filter(Boolean).join(' · ')} · {current?'修订':'新建'}</b>
      <pre style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{[packet.enabled?'启用':'暂停',packet.tip,packet.instruction,packet.change,packet.source,
        'v'+packet.version+' · '+packet.effective+' 至复核日 '+packet.review,Object.values(packet.checks).join('、'),JSON.stringify(packet.limits,null,2)].join('\n')}</pre>
      <label>本期核验和变更说明<textarea name="note" minLength={4} maxLength={480} required/></label>
      <label>班前练习<textarea name="exercise" defaultValue={exercise} maxLength={500} required/></label>
      <label>参考处理<textarea name="answer" defaultValue={answer} maxLength={600} required/></label>
      <label><input required type="checkbox"/> 已核对来源、适用范围和有效期，内容适合本仓员工阅读</label>
      <div><button disabled={busy} className="mz-btn mz-btn-p">发布季度培训并重新签收</button>
      <button type="button" className="mz-btn mz-btn-s" onClick={()=>setPacket(null)}>取消</button></div>
    </form>}
    {err&&<p role="alert">{err}</p>}{message&&<p role="status">{message}</p>}
  </details>;
}
