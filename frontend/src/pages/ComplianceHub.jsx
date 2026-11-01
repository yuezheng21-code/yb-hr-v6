import { useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import { openFile } from './PersonnelFile.jsx';
import ProcessGuide, { phaseSteps } from '../components/ProcessGuide.jsx';
import UserPicker from '../components/UserPicker.jsx';

const A = '/api/v1/compliance-hub';
const de = d => (d ? new Date(d).toLocaleDateString('de-DE') : '—');
const STATUS = { candidate: '候选', quoted: '已报价', contracted: '已签约', ended: '已结束' };
const KIND = { done: '完成', note: '记录', setup: '设置', ask: '向行政提问', file: '凭证' };

async function upload(file, token) {
  const form = new FormData(); form.append('file', file);
  const r = await fetch(`${A}/files`, { method: 'POST', body: form, credentials: 'same-origin', headers: token ? { Authorization: 'Bearer ' + token } : {} });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || '上传失败');
  return r.json();
}

function Files({ token, files, setFiles, toast }) {
  return (
    <div>
      <label className="mz-btn" style={{ cursor: 'pointer' }}>上传凭证 / 文件<input type="file" hidden onChange={async e => {
        const f = e.target.files[0]; e.target.value = '';
        if (f) try { const x = await upload(f, token); setFiles(p => [...p, x]); } catch (err) { toast(err.message, 'err'); }
      }} /></label>
      {files.map(f => <span key={f.id} className="mj-tag ok" style={{ marginLeft: 6 }}>{f.filename}</span>)}
    </div>
  );
}

/** 外部顾问与合规：必须项清单（谁负责、找谁、何时到期、凭证）、服务商（候选 → 筛选 → 主责）、去哪找·怎么选。 */
export default function ComplianceHub({ token, user }) {
  const toast = useToast();
  const [meta, setMeta] = useState(null);
  const [tab, setTab] = useState('obligations');
  useEffect(() => { api(`${A}/meta`, { token }).then(setMeta).catch(e => toast(e.message, 'err')); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  if (!meta) return <Loading />;
  return (
    <div className="mz">
      <div className="mz-head"><div><div className="mz-title">外部顾问与合规</div>
        <div className="mz-sub">财税、劳动法、外国人、劳动安全、企业医生、数据保护、保险、协会——每一项必须做的事、谁负责、对接哪家、什么时候到期；有问题直接转行政对接</div></div></div>
      <div className="tb">{[['obligations', '必须项'], ['playbooks', '应急流程'], ['advisors', '服务商'], ['guide', '去哪找 · 怎么选']].map(([k, l]) =>
        <button key={k} className={`tbn ${tab === k ? 'on' : ''}`} onClick={() => setTab(k)}>{l}</button>)}</div>
      {tab === 'obligations' && <Obligations token={token} meta={meta} toast={toast} />}
      {tab === 'playbooks' && <Playbooks token={token} meta={meta} toast={toast} />}
      {tab === 'advisors' && <Advisors token={token} meta={meta} toast={toast} />}
      {tab === 'guide' && <Guide meta={meta} />}
    </div>
  );
}

function Obligations({ token, meta, toast }) {
  const [data, setData] = useState(null);
  const [cat, setCat] = useState('');
  const [dept, setDept] = useState('');
  const [open, setOpen] = useState(null);
  const load = () => api(`${A}/obligations?${new URLSearchParams({ ...(cat && { category: cat }), ...(dept && { dept }) })}`, { token }).then(setData).catch(e => toast(e.message, 'err'));
  useEffect(() => { load(); }, [cat, dept]); // eslint-disable-line react-hooks/exhaustive-deps
  // deep link from 待办中心: ?open=<obligation id> scrolls to that row and opens it once the list has loaded
  const [params, setParams] = useSearchParams();
  useEffect(() => {
    const id = Number(params.get('open'));
    if (!id || !data) return;
    const next = new URLSearchParams(params); next.delete('open'); setParams(next, { replace: true });
    const row = (data.rows || []).find(r => r.id === id);
    if (!row) { toast('这条必须项不在当前列表里', 'err'); return; }
    setOpen(row);
    setTimeout(() => document.getElementById(`ob-${id}`)?.scrollIntoView({ block: 'center', behavior: 'smooth' }), 0);
  }, [data]); // eslint-disable-line react-hooks/exhaustive-deps
  const groups = useMemo(() => {
    const g = {};
    (data?.rows || []).forEach(r => { (g[r.category] = g[r.category] || []).push(r); });
    return g;
  }, [data]);
  if (!data) return <Loading />;
  const s = data.summary;
  const steps = [
    { label: '清单与负责人', sub: `${s.total - s.na} 项适用`, state: 'done', help: '系统已经列好必须做的事（财税、劳动法、外国人、劳动安全、企业医生、数据保护、保险、协会、集团），每项有负责部门。不适用的标「不适用」并写原因。' },
    { label: '指定对接顾问', sub: s.no_advisor ? `${s.no_advisor} 项没有顾问` : '已指定', state: s.no_advisor ? 'bad' : 'done', help: '在「服务商」登记律所 / 税务师 / 安全员等并设为主责，每项必须项自动带上联系人，应急流程里也直接显示电话。' },
    { label: '设定到期日', sub: s.not_set_up ? `${s.not_set_up} 项还没做过` : '已设置', state: s.not_set_up ? 'cur' : 'done', help: '点「打开 › 设置」填下次到期日。做过一次后系统按频率（月 / 季 / 年）自动推算下一次。' },
    { label: '到期提醒', sub: s.due_30 ? `${s.due_30} 项 30 天内到期` : '近期没有', state: s.due_30 ? 'cur' : 'done', help: '到期前 30 / 14 / 7 / 0 天给负责部门和行政发站内消息，不用自己盯日历。' },
    { label: '完成并留凭证', sub: s.overdue ? `${s.overdue} 项逾期` : '', state: s.overdue ? 'bad' : 'done', help: '做完点「完成」并上传凭证（申报回执、证书、保单、会议纪要）。有疑问点「向行政提问」，行政带着顾问联系方式去对接。' },
  ];
  return (
    <>
      <ProcessGuide title="合规必须项的流程" page="外部顾问与合规" path="/compliance-hub" token={token} steps={steps}
        facts={{ 适用项: s.total - s.na, 逾期: s.overdue, 三十天内到期: s.due_30, 未设置: s.not_set_up, 未指定顾问: s.no_advisor }}
        warnings={data.rows.filter(r => r.status !== 'na' && r.days_left != null && r.days_left < 0).map(r => `${r.title} 逾期 ${-r.days_left} 天`).slice(0, 10)} />
      <div className="mz-card">
        <div className="mz-stats">
          <div className="mz-stat"><div className="mz-stat-v">{s.total - s.na}</div><div className="mz-stat-l">适用的必须项</div></div>
          <div className="mz-stat"><div className="mz-stat-v" style={{ color: s.overdue ? 'var(--rd)' : undefined }}>{s.overdue}</div><div className="mz-stat-l">已逾期</div></div>
          <div className="mz-stat"><div className="mz-stat-v">{s.due_30}</div><div className="mz-stat-l">30 天内到期</div></div>
          <div className="mz-stat"><div className="mz-stat-v">{s.not_set_up}</div><div className="mz-stat-l">还没做过 / 没设置</div></div>
          <div className="mz-stat"><div className="mz-stat-v" style={{ color: s.no_advisor ? 'var(--rd)' : undefined }}>{s.no_advisor}</div><div className="mz-stat-l">还没指定对接顾问</div></div>
        </div>
        <div className="cb-actions" style={{ marginTop: 12 }}>
          <select className="mz-select" value={cat} onChange={e => setCat(e.target.value)}><option value="">全部类别</option>
            {Object.entries(meta.categories).map(([k, c]) => <option key={k} value={k}>{c.label}</option>)}</select>
          <select className="mz-select" value={dept} onChange={e => setDept(e.target.value)}><option value="">全部部门</option>
            {Object.entries(meta.depts).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select>
          <span className="mz-muted">不适用的项（例如没有派遣业务）点开后标记「不适用」并写原因。</span>
        </div>
      </div>
      {Object.entries(groups).map(([k, rows]) => (
        <div key={k} className="mz-card" style={{ marginTop: 14 }}>
          <h4 style={{ margin: '0 0 8px' }}>{meta.categories[k]?.label} <span className="mz-muted">{meta.categories[k]?.de}</span></h4>
          <div className="mz-scroll"><table className="ws-t" style={{ width: '100%' }}>
            <thead><tr><th>必须项</th><th>频率</th><th>负责</th><th>下次到期</th><th>对接</th><th>状态</th><th /></tr></thead>
            <tbody>{rows.map(r => (
              <tr key={r.id} id={`ob-${r.id}`} style={r.status === 'na' ? { opacity: 0.5 } : undefined}>
                <td>{r.title}<div className="mz-muted" style={{ fontSize: 12 }}>{r.legal_basis}</div></td>
                <td>{r.frequency_label}</td><td>{r.owner_label}</td>
                <td style={{ color: r.days_left != null && r.days_left < 0 ? 'var(--rd)' : r.days_left != null && r.days_left <= 14 ? 'var(--am, #c98a1b)' : undefined }}>
                  {de(r.next_due)}{r.days_left != null && r.status !== 'na' && <div className="mz-muted" style={{ fontSize: 12 }}>{r.days_left < 0 ? `逾期 ${-r.days_left} 天` : `还有 ${r.days_left} 天`}</div>}</td>
                <td>{r.advisor.missing ? <span className="mj-tag warn">{r.advisor.category_label ? `未指定${r.advisor.category_label}` : '—'}</span>
                  : <>{r.advisor.firm}<div className="mz-muted" style={{ fontSize: 12 }}>{[r.advisor.contact_person, r.advisor.phone].filter(Boolean).join(' · ')}</div></>}</td>
                <td>{r.status === 'na' ? <span className="mj-tag">不适用</span> : r.last_done ? <span className="mj-tag ok">上次 {de(r.last_done)}</span> : <span className="mj-tag warn">未做</span>}</td>
                <td><button className="mz-btn mz-btn-s" onClick={() => setOpen(r)}>打开</button></td>
              </tr>
            ))}</tbody>
          </table></div>
        </div>
      ))}
      {open && <Detail row={open} meta={meta} token={token} toast={toast} onClose={() => setOpen(null)} onChanged={() => { setOpen(null); load(); }} />}
    </>
  );
}

function Detail({ row, meta, token, toast, onClose, onChanged }) {
  const [events, setEvents] = useState(null);
  const [mode, setMode] = useState(null); // done | note | ask | setup
  const [text, setText] = useState('');
  const [title, setTitle] = useState('');
  const [handlers, setHandlers] = useState([]); // 行政 people picked for a question; empty = the whole 行政 role
  const [files, setFiles] = useState([]);
  const [setup, setSetup] = useState({ next_due: row.next_due || '', owner_dept: row.owner_dept, status: row.status, na_reason: row.na_reason || '', advisor_id: row.advisor_id || '' });
  const [advisors, setAdvisors] = useState([]);
  useEffect(() => {
    api(`${A}/obligations/${row.id}/events`, { token }).then(setEvents).catch(() => setEvents([]));
    if (row.advisor_category) api(`${A}/advisors?category=${row.advisor_category}`, { token }).then(setAdvisors).catch(() => {});
  }, [row.id]); // eslint-disable-line react-hooks/exhaustive-deps
  const post = async (path, body, ok) => {
    try { await api(path, { method: path.includes('/obligations/') && !path.endsWith('done') && !path.endsWith('notes') ? 'PUT' : 'POST', token, body }); toast(ok, 'ok'); onChanged(); }
    catch (e) { toast(e.message, 'err'); }
  };
  const a = row.advisor;
  return (
    <Modal wide title={row.title} onClose={onClose}
      footer={<>
        {meta.can_ask && <button className="mz-btn" onClick={() => { setMode('ask'); setTitle(row.title); }}>向行政提问</button>}
        <button className="mz-btn" onClick={() => setMode('note')}>记录沟通 / 进展</button>
        {row.can_edit && <button className="mz-btn" onClick={() => setMode('setup')}>设置</button>}
        {row.can_edit && <button className="mz-btn mz-btn-p" onClick={() => setMode('done')}>完成</button>}
      </>}>
      <div className="cb-form">
        <div className="cb-wide mz-muted">{row.category_label} · {row.frequency_label} · 负责：{row.owner_label} · 依据：{row.legal_basis || '—'}{row.applies_if ? ` · 适用：${row.applies_if}` : ''}</div>
        <div className="cb-wide"><b>怎么做</b><div style={{ whiteSpace: 'pre-wrap' }}>{row.how_to}</div></div>
        <div><b>要留存的凭证</b><div>{row.evidence || '—'}</div></div>
        <div><b>文件 / 表格去哪找</b><div style={{ wordBreak: 'break-all' }}>{row.sources || '—'}</div></div>
        <div className="cb-wide"><b>对接</b>{a.missing ? <div style={{ color: 'var(--rd)' }}>{a.hint}</div> : <div>
          {a.firm}{a.contact_person ? ` · ${a.contact_person}` : ''}{a.phone ? <> · <a href={`tel:${a.phone}`}>{a.phone}</a></> : ''}{a.email ? <> · <a href={`mailto:${a.email}`}>{a.email}</a></> : ''}{a.languages ? ` · 语言 ${a.languages}` : ''}</div>}</div>
      </div>
      {mode === 'done' && <div className="mz-card" style={{ marginTop: 12 }}>
        <b>登记完成</b>{row.frequency !== 'once' && row.frequency !== 'event' && <span className="mz-muted">（完成后自动排到下一期）</span>}
        <textarea className="mz-input" rows="3" style={{ width: '100%', marginTop: 6 }} placeholder="完成情况，例如回执号、顾问意见" value={text} onChange={e => setText(e.target.value)} />
        <Files token={token} files={files} setFiles={setFiles} toast={toast} />
        <button className="mz-btn mz-btn-p" style={{ marginTop: 8 }} onClick={() => post(`${A}/obligations/${row.id}/done`, { note: text, file_ids: files.map(f => f.id) }, '已登记完成')}>确认完成</button>
      </div>}
      {mode === 'note' && <div className="mz-card" style={{ marginTop: 12 }}>
        <textarea className="mz-input" rows="3" style={{ width: '100%' }} placeholder="和顾问的沟通、机关来信、进展" value={text} onChange={e => setText(e.target.value)} />
        <Files token={token} files={files} setFiles={setFiles} toast={toast} />
        <button className="mz-btn mz-btn-p" style={{ marginTop: 8 }} disabled={!text.trim()} onClick={() => post(`${A}/obligations/${row.id}/notes`, { note: text, file_ids: files.map(f => f.id) }, '已记录')}>保存记录</button>
      </div>}
      {mode === 'ask' && <div className="mz-card" style={{ marginTop: 12 }}>
        <p className="mz-muted" style={{ marginTop: 0 }}>问题会生成一张行政流转单，带上对接顾问的联系方式，由行政直接联系顾问并把答复写回来，你会收到通知。</p>
        <input className="mz-input" style={{ width: '100%' }} value={title} onChange={e => setTitle(e.target.value)} />
        <textarea className="mz-input" rows="4" style={{ width: '100%', marginTop: 6 }} placeholder="具体问题、背景、需要在哪天前答复" value={text} onChange={e => setText(e.target.value)} />
        <label style={{ display: 'block', marginTop: 8, fontSize: 12, color: 'var(--tx3)' }}>指定行政处理人（可多选，不选 = 行政全体）
          <UserPicker token={token} value={handlers} onChange={setHandlers} roles={['admin']} max={10} placeholder="输入姓名，从行政里选" /></label>
        <button className="mz-btn mz-btn-p" style={{ marginTop: 8 }} disabled={!text.trim() || title.trim().length < 2} onClick={async () => {
          try { const r = await api(`${A}/ask`, { method: 'POST', token, body: { obligation_id: row.id, title, question: text, handlers } }); toast(`已转行政：${r.request_no}`, 'ok'); onChanged(); }
          catch (e) { toast(e.message, 'err'); }
        }}>提交给行政</button>
      </div>}
      {mode === 'setup' && <div className="mz-card cb-form" style={{ marginTop: 12 }}>
        <label>下次到期<input className="mz-input" type="date" value={setup.next_due || ''} onChange={e => setSetup(p => ({ ...p, next_due: e.target.value }))} /></label>
        {meta.is_admin && <label>负责部门<select className="mz-select" value={setup.owner_dept} onChange={e => setSetup(p => ({ ...p, owner_dept: e.target.value }))}>
          {Object.entries(meta.depts).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>}
        <label>对接服务商（不选 = 该类别的主责）<select className="mz-select" value={setup.advisor_id} onChange={e => setSetup(p => ({ ...p, advisor_id: e.target.value }))}>
          <option value="">该类别的主责</option>{advisors.filter(x => x.status !== 'ended').map(x => <option key={x.id} value={x.id}>{x.firm}（{STATUS[x.status]}）</option>)}</select></label>
        <label>状态<select className="mz-select" value={setup.status} onChange={e => setSetup(p => ({ ...p, status: e.target.value }))}>
          <option value="open">待做</option><option value="ok">已满足</option><option value="na">不适用</option></select></label>
        {setup.status === 'na' && <label className="cb-wide">不适用的原因<input className="mz-input" value={setup.na_reason} onChange={e => setSetup(p => ({ ...p, na_reason: e.target.value }))} /></label>}
        <button className="mz-btn mz-btn-p cb-wide" onClick={() => post(`${A}/obligations/${row.id}`, {
          ...(setup.next_due ? { next_due: setup.next_due } : { clear_due: true }), ...(meta.is_admin ? { owner_dept: setup.owner_dept } : {}),
          ...(setup.advisor_id ? { advisor_id: Number(setup.advisor_id) } : { clear_advisor: true }), status: setup.status, na_reason: setup.na_reason || null,
        }, '已保存')}>保存设置</button>
      </div>}
      <h4 style={{ margin: '16px 0 6px' }}>记录</h4>
      {!events ? <Loading /> : !events.length ? <div className="mz-muted">还没有记录</div> : (
        <table className="ws-t" style={{ width: '100%' }}><tbody>{events.map(e => (
          <tr key={e.id}><td style={{ whiteSpace: 'nowrap' }}>{de(e.date)}</td><td>{KIND[e.kind] || e.kind}</td>
            <td style={{ whiteSpace: 'pre-wrap' }}>{e.note}{e.files.map(f => <button key={f.id} className="mz-link" style={{ marginLeft: 6 }} onClick={() => openFile(`${A}/files/${f.id}`, token).catch(x => toast(x.message, 'err'))}>{f.name}</button>)}</td>
            <td className="mz-muted">{e.by}</td></tr>
        ))}</tbody></table>
      )}
    </Modal>
  );
}

function Advisors({ token, meta, toast }) {
  const [rows, setRows] = useState(null);
  const [edit, setEdit] = useState(null);
  const load = () => api(`${A}/advisors`, { token }).then(setRows).catch(e => toast(e.message, 'err'));
  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  if (!rows) return <Loading />;
  const primary = async a => { try { await api(`${A}/advisors/${a.id}/primary`, { method: 'POST', token, body: {} }); toast(`${a.firm} 已设为主责`, 'ok'); load(); } catch (e) { toast(e.message, 'err'); } };
  return (
    <>
      <div className="mz-card"><p className="mz-muted" style={{ margin: 0, lineHeight: 1.7 }}>
        每一类先登记 2–3 家候选，按「去哪找 · 怎么选」里的问题面谈打分（0–5 分），签约后设为<b>主责</b>：这一类的所有必须项、提醒和「向行政提问」都会带上它的联系方式。
        {!meta.is_admin && ' 服务商由行政维护。'}</p></div>
      {Object.entries(meta.categories).map(([k, c]) => {
        const list = rows.filter(r => r.category === k);
        return (
          <div key={k} className="mz-card" style={{ marginTop: 14 }}>
            <div className="cb-actions"><b>{c.label}</b><span className="mz-muted">{c.de}</span><span className="mz-grow" />
              {meta.is_admin && <button className="mz-btn mz-btn-s" onClick={() => setEdit({ category: k, firm: '', status: 'candidate', screening: {} })}>+ 登记候选</button>}</div>
            {!list.length ? <div className="mz-muted" style={{ marginTop: 6 }}>还没有登记</div> : (
              <table className="ws-t" style={{ width: '100%', marginTop: 8 }}>
                <thead><tr><th>服务商</th><th>联系</th><th>状态</th><th>评分</th><th>合同到期</th><th /></tr></thead>
                <tbody>{list.map(a => <tr key={a.id}>
                  <td>{a.firm}{a.is_primary && <span className="mj-tag ok" style={{ marginLeft: 6 }}>主责</span>}<div className="mz-muted" style={{ fontSize: 12 }}>{a.scope}</div></td>
                  <td>{[a.contact_person, a.phone, a.email].filter(Boolean).join(' · ') || '—'}</td>
                  <td>{STATUS[a.status]}</td><td>{a.score ?? '—'}</td><td>{de(a.contract_end)}</td>
                  <td>{meta.is_admin && <><button className="mz-btn mz-btn-s" onClick={() => setEdit(a)}>编辑 / 打分</button>
                    {a.status === 'contracted' && !a.is_primary && <button className="mz-btn mz-btn-s" style={{ marginLeft: 4 }} onClick={() => primary(a)}>设为主责</button>}</>}</td>
                </tr>)}</tbody>
              </table>
            )}
          </div>
        );
      })}
      {edit && <AdvisorForm data={edit} meta={meta} token={token} toast={toast} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); load(); }} />}
    </>
  );
}

function AdvisorForm({ data, meta, token, toast, onClose, onSaved }) {
  const [v, setV] = useState({ ...data, screening: data.screening || {} });
  const [files, setFiles] = useState([]);
  const cat = meta.categories[v.category];
  const set = (k, x) => setV(p => ({ ...p, [k]: x }));
  const q = (k, field, x) => setV(p => ({ ...p, screening: { ...p.screening, [k]: { ...(p.screening[k] || {}), [field]: x } } }));
  const save = async () => {
    const body = { ...v, contract_start: v.contract_start || null, contract_end: v.contract_end || null,
      contract_file_ids: [...(v.contract_file_ids || []), ...files.map(f => f.id)],
      screening: Object.fromEntries(Object.entries(v.screening).map(([k, x]) => [k, { answer: x.answer || '', score: x.score === '' || x.score == null ? null : Number(x.score) }])) };
    ['id', 'category_label', 'is_primary', 'score'].forEach(k => delete body[k]);
    try { await api(v.id ? `${A}/advisors/${v.id}` : `${A}/advisors`, { method: v.id ? 'PUT' : 'POST', token, body }); toast('已保存', 'ok'); onSaved(); }
    catch (e) { toast(e.message, 'err'); }
  };
  return (
    <Modal wide title={`${cat.label} · ${v.id ? v.firm : '登记候选'}`} onClose={onClose}
      footer={<><button className="mz-btn" onClick={onClose}>取消</button><button className="mz-btn mz-btn-p" disabled={(v.firm || '').trim().length < 2} onClick={save}>保存</button></>}>
      <div className="cb-form">
        <label>机构名称<input className="mz-input" value={v.firm || ''} onChange={e => set('firm', e.target.value)} /></label>
        <label>状态<select className="mz-select" value={v.status} onChange={e => set('status', e.target.value)}>{Object.entries(STATUS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
        <label>联系人<input className="mz-input" value={v.contact_person || ''} onChange={e => set('contact_person', e.target.value)} /></label>
        <label>电话<input className="mz-input" value={v.phone || ''} onChange={e => set('phone', e.target.value)} /></label>
        <label>邮箱<input className="mz-input" value={v.email || ''} onChange={e => set('email', e.target.value)} /></label>
        <label>语言<input className="mz-input" placeholder="de, zh, en" value={v.languages || ''} onChange={e => set('languages', e.target.value)} /></label>
        <label className="cb-wide">地址<input className="mz-input" value={v.address || ''} onChange={e => set('address', e.target.value)} /></label>
        <label className="cb-wide">负责范围<input className="mz-input" placeholder="例：工资核算、年报、稽查陪同" value={v.scope || ''} onChange={e => set('scope', e.target.value)} /></label>
        {'fee_note' in v || !v.id ? <label className="cb-wide">报价 / 计费<input className="mz-input" value={v.fee_note || ''} onChange={e => set('fee_note', e.target.value)} /></label> : null}
        <label>合同开始<input className="mz-input" type="date" value={v.contract_start || ''} onChange={e => set('contract_start', e.target.value)} /></label>
        <label>合同到期<input className="mz-input" type="date" value={v.contract_end || ''} onChange={e => set('contract_end', e.target.value)} /></label>
        <label>解约期<input className="mz-input" placeholder="例：3 个月" value={v.notice_period || ''} onChange={e => set('notice_period', e.target.value)} /></label>
        <div className="cb-wide"><Files token={token} files={files} setFiles={setFiles} toast={toast} /></div>
      </div>
      <h4 style={{ margin: '14px 0 6px' }}>面谈打分（0–5 分）</h4>
      {cat.questions.map(([k, question]) => (
        <div key={k} style={{ display: 'grid', gridTemplateColumns: '1fr 80px', gap: 8, marginBottom: 8 }}>
          <label style={{ fontSize: 13 }}>{question}<input className="mz-input" style={{ width: '100%' }} value={v.screening[k]?.answer || ''} onChange={e => q(k, 'answer', e.target.value)} placeholder="对方的回答" /></label>
          <select className="mz-select" value={v.screening[k]?.score ?? ''} onChange={e => q(k, 'score', e.target.value)}><option value="">—</option>{[0, 1, 2, 3, 4, 5].map(n => <option key={n} value={n}>{n}</option>)}</select>
        </div>
      ))}
      {!!cat.red_flags.length && <p className="mz-muted">危险信号：{cat.red_flags.join('；')}</p>}
    </Modal>
  );
}

function Guide({ meta }) {
  return Object.entries(meta.categories).map(([k, c]) => (
    <div key={k} className="mz-card" style={{ marginTop: 14 }}>
      <h4 style={{ margin: '0 0 6px' }}>{c.label} <span className="mz-muted">{c.de}</span></h4>
      <b style={{ fontSize: 13 }}>去哪找</b>
      <ul style={{ margin: '4px 0 8px', paddingLeft: 18 }}>{c.find.map(([label, url], i) => <li key={i}>{url ? <a href={url} target="_blank" rel="noreferrer">{label}</a> : label}</li>)}</ul>
      <b style={{ fontSize: 13 }}>面谈时问</b>
      <ol style={{ margin: '4px 0 8px', paddingLeft: 18 }}>{c.questions.map(([qk, question]) => <li key={qk}>{question}</li>)}</ol>
      {!!c.red_flags.length && <div className="mz-muted">危险信号：{c.red_flags.join('；')}</div>}
    </div>
  ));
}

function Contact({ c }) {
  if (!c) return null;
  if (c.missing) return <span className="mj-tag warn">未指定{c.category_label}</span>;
  return <span>{c.category_label}：{c.firm}{c.contact_person ? ` · ${c.contact_person}` : ''}
    {c.phone && <> · <a href={`tel:${c.phone}`}>{c.phone}</a></>}{c.email && <> · <a href={`mailto:${c.email}`}>{c.email}</a></>}</span>;
}

/** One flow node per phase of a playbook: who acts, and the first action as the how-to. */
function playbookPhases(steps) {
  const out = [];
  steps.forEach(st => {
    const last = out[out.length - 1];
    if (last && last.label === st.phase) { last.help += `；${st.who}：${st.action}`; return; }
    out.push({ label: st.phase, sub: st.who, help: `${st.who}：${st.action}` });
  });
  return out;
}

/** 应急流程：检查、事故、罢工、工资晚发、临时加量、理赔、回款拖延时的报税缴税——每一步谁做、找谁（当前主责）、系统入口。 */
function Playbooks({ token, meta, toast }) {
  const [rows, setRows] = useState(null);
  const [open, setOpen] = useState('');
  const [ask, setAsk] = useState(null);
  useEffect(() => { api(`${A}/playbooks`, { token }).then(setRows).catch(e => toast(e.message, 'err')); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  if (!rows) return <Loading />;
  return (
    <>
      <div className="mz-card"><p className="mz-muted" style={{ margin: 0, lineHeight: 1.7 }}>
        出事时打开对应的流程，按步骤做。每一步的「对接」显示当前主责顾问的电话和邮件；还没指定的，请行政在「服务商」里设主责。
        建议把这一页打印出来放进每个现场的检查应急夹。⚠ 这是概要，具体以顾问意见为准。</p></div>
      {rows.map(p => (
        <div key={p.key} className="mz-card" style={{ marginTop: 14 }}>
          <div className="cb-actions" style={{ cursor: 'pointer' }} onClick={() => setOpen(open === p.key ? '' : p.key)}>
            <b>{p.title}</b><span className="mz-muted">{p.when}</span><span className="mz-grow" /><span className="mz-muted">{open === p.key ? '收起' : '展开'}</span>
          </div>
          {open === p.key && <div style={{ marginTop: 10 }}>
            <ProcessGuide title="流程图" page={p.title} path="/compliance-hub" token={token} note={p.when}
              steps={phaseSteps(playbookPhases(p.steps))} facts={{ 原则: p.principle }} warnings={p.donts} />
            <ul className="pm-checks"><li className="info"><b>原则：</b>{p.principle}</li></ul>
            {!!p.contacts.length && <div style={{ margin: '10px 0', display: 'grid', gap: 4, fontSize: 13, justifyItems: 'start' }}><b>找谁</b>{p.contacts.map(c => <Contact key={c.category} c={c} />)}</div>}
            <b style={{ fontSize: 13 }}>要知道的</b>
            <ul style={{ margin: '4px 0 10px', paddingLeft: 18, lineHeight: 1.7 }}>{p.facts.map((f, i) => <li key={i} dangerouslySetInnerHTML={{ __html: f.replace(/[&<>]/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[ch])).replace(/\*\*(.+?)\*\*/g, '<b>$1</b>') }} />)}</ul>
            <div className="mz-scroll"><table className="ws-t" style={{ width: '100%' }}>
              <thead><tr><th>阶段</th><th>谁</th><th>做什么</th><th>对接 / 系统</th></tr></thead>
              <tbody>{p.steps.map((st, i) => <tr key={i}>
                <td style={{ whiteSpace: 'nowrap' }}>{st.phase}</td><td style={{ whiteSpace: 'nowrap' }}>{st.who}</td><td>{st.action}</td>
                <td style={{ fontSize: 12 }}><Contact c={st.advisor} />{st.link && <div><a href={st.link.path}>{st.link.label} →</a></div>}</td>
              </tr>)}</tbody>
            </table></div>
            <div className="cb-form" style={{ marginTop: 10 }}>
              <div><b style={{ fontSize: 13 }}>不要做</b><ul style={{ margin: '4px 0', paddingLeft: 18 }}>{p.donts.map((d, i) => <li key={i}>{d}</li>)}</ul></div>
              <div><b style={{ fontSize: 13 }}>要留存</b><ul style={{ margin: '4px 0', paddingLeft: 18 }}>{p.keep.map((d, i) => <li key={i}>{d}</li>)}</ul></div>
            </div>
            <div className="cb-actions" style={{ marginTop: 8 }}>
              <span className="mz-muted">依据：{p.legal.join('；')}</span><span className="mz-grow" />
              {meta.can_ask && <button className="mz-btn mz-btn-p" onClick={() => setAsk({ playbook: p.key, title: p.title, category: p.contacts[0]?.category || 'labor_law', question: '' })}>向行政提问 / 报告事件</button>}
            </div>
          </div>}
        </div>
      ))}
      {ask && <Modal title={`向行政报告：${ask.title}`} onClose={() => setAsk(null)}
        footer={<><button className="mz-btn" onClick={() => setAsk(null)}>取消</button><button className="mz-btn mz-btn-p" disabled={ask.question.trim().length < 2} onClick={async () => {
          try { const r = await api(`${A}/ask`, { method: 'POST', token, body: { playbook: ask.playbook, category: ask.category, title: ask.title, question: ask.question, priority: 'urgent', handlers: ask.handlers || [] } });
            toast(`已转行政：${r.request_no}`, 'ok'); setAsk(null); } catch (e) { toast(e.message, 'err'); }
        }}>提交（紧急）</button></>}>
        <div className="cb-form">
          <label className="cb-wide">要对接的顾问<select className="mz-select" value={ask.category} onChange={e => setAsk(p => ({ ...p, category: e.target.value }))}>
            {Object.entries(meta.categories).map(([k, c]) => <option key={k} value={k}>{c.label}</option>)}</select></label>
          <label className="cb-wide">发生了什么（时间、地点、人员、目前状况）<textarea className="mz-input" rows="5" value={ask.question} onChange={e => setAsk(p => ({ ...p, question: e.target.value }))} /></label>
          <label className="cb-wide">指定行政处理人（可多选，不选 = 行政全体）
            <UserPicker token={token} value={ask.handlers || []} onChange={handlers => setAsk(p => ({ ...p, handlers }))} roles={['admin']} max={10} placeholder="输入姓名，从行政里选" /></label>
          <p className="mz-muted cb-wide">提交后行政会收到紧急流转单，带上该顾问的联系方式。人身安全的紧急情况先拨打 112。</p>
        </div>
      </Modal>}
    </>
  );
}
