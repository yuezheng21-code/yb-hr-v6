import { useEffect, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { LifeBuoy } from 'lucide-react';
import { api } from '../services/api.js';
import { useAuth } from '../context/AuthContext.jsx';
import { useToast } from '../context/ToastContext.jsx';
import { Modal } from './Modal.jsx';
import { NAV_ITEMS } from '../router/index.jsx';

const A = '/api/v1/tickets';
const KINDS = [['bug', '系统故障', '报错、卡住、数字不对、点了没反应'], ['optimization', '优化建议', '能用但别扭、太多步、看不懂'],
  ['feature', '新功能需求', '现在系统做不到的事'], ['data', '数据问题', '某条记录错了、少了、重复了'], ['question', '使用问题', '不知道该怎么操作']];
const PRIOS = [['normal', '普通'], ['high', '高'], ['urgent', '紧急（影响工作）'], ['low', '低']];
const OPEN_EVENT = 'open-feedback';

/** Open the 反馈 / 工单 window from anywhere, prefilled: openFeedback({ kind, title, body, priority }). */
export function openFeedback(detail = {}) {
  window.dispatchEvent(new CustomEvent(OPEN_EVENT, { detail }));
}

/** 反馈 / 工单 — one button on every page. Captures where you are and the last API error so IT does not have to ask. */
export default function Feedback({ user, currentPage }) {
  const { token } = useAuth();
  const toast = useToast();
  const navigate = useNavigate();
  const location = useLocation();
  const [open, setOpen] = useState(false);
  const [kind, setKind] = useState('bug');
  const [title, setTitle] = useState('');
  const [desc, setDesc] = useState('');
  const [prio, setPrio] = useState('normal');
  const [files, setFiles] = useState([]);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    const onOpen = e => {
      const d = e.detail || {};
      if (d.kind && KINDS.some(k => k[0] === d.kind)) setKind(d.kind);
      if (d.priority && PRIOS.some(p => p[0] === d.priority)) setPrio(d.priority);
      if (d.title) setTitle(String(d.title).slice(0, 200));
      if (d.body) setDesc(String(d.body).slice(0, 8000));
      setOpen(true);
    };
    window.addEventListener(OPEN_EVENT, onOpen);
    return () => window.removeEventListener(OPEN_EVENT, onOpen);
  }, []);
  if (!user || user.role === 'worker' || user.role === 'client') return null;
  const nav = NAV_ITEMS.find(n => n.key === currentPage);
  const pageLabel = nav?.label || currentPage;
  const context = () => ({ url: location.pathname + location.search, page: pageLabel, browser: navigator.userAgent.slice(0, 160),
    screen: `${window.innerWidth}×${window.innerHeight}`, lang: document.documentElement.lang,
    last_error: window.__lastApiError ? `${window.__lastApiError.method} ${window.__lastApiError.path} → ${window.__lastApiError.status} ${window.__lastApiError.detail}` : '' });
  const upload = async f => {
    const form = new FormData(); form.append('file', f);
    const r = await fetch(`${A}/files`, { method: 'POST', body: form, credentials: 'same-origin', headers: token ? { Authorization: 'Bearer ' + token } : {} });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || '上传失败');
    return r.json();
  };
  const submit = async () => {
    setBusy(true);
    try {
      const r = await api(A, { method: 'POST', token, body: { kind, title, description: desc, priority: prio, page_path: location.pathname + location.search, page_label: pageLabel, context: context(), attachment_ids: files.map(f => f.id) } });
      toast(`已提交工单 ${r.ticket_no}，IT 接单后会在「消息」通知你`, 'ok');
      setOpen(false); setTitle(''); setDesc(''); setFiles([]); setKind('bug'); setPrio('normal');
    } catch (e) { toast(e.message, 'err'); } finally { setBusy(false); }
  };
  const ctx = context();
  return (
    <>
      <button type="button" className="fb-btn" onClick={() => setOpen(true)} title="发现问题、想要改进？提工单"><LifeBuoy size={15} strokeWidth={1.75} /><span>反馈 / 工单</span></button>
      {open && (
        <Modal title="提工单：发现问题 · 提建议 · 要功能" onClose={() => setOpen(false)}
          footer={<><button className="mz-btn" onClick={() => { setOpen(false); navigate('/tickets'); }}>看我的工单</button><span className="mz-grow" />
            <button className="mz-btn" onClick={() => setOpen(false)}>取消</button>
            <button className="mz-btn mz-btn-p" disabled={busy || title.trim().length < 2 || desc.trim().length < 2} onClick={submit}>{busy ? '提交中…' : '提交'}</button></>}>
          <div className="as-chips">{KINDS.map(([k, l, hint]) => <button key={k} type="button" className={`as-chip${kind === k ? ' on' : ''}`} title={hint} onClick={() => setKind(k)}>{l}</button>)}</div>
          <div className="mz-muted" style={{ marginBottom: 8 }}>{KINDS.find(k => k[0] === kind)?.[2]}</div>
          <div className="cb-form">
            <label className="cb-wide">一句话说清楚<input className="mz-input" value={title} maxLength={200} onChange={e => setTitle(e.target.value)} placeholder={kind === 'bug' ? '例如：锁定工资月时提示 409' : kind === 'feature' ? '例如：工作包要能填最低承诺量' : '例如：现金账的收据能批量上传'} /></label>
            <label className="cb-wide">具体情况（做了什么、看到什么、期望什么）<textarea className="mz-input as-q" rows="4" value={desc} onChange={e => setDesc(e.target.value)} /></label>
            <label>紧急程度<select className="mz-select" value={prio} onChange={e => setPrio(e.target.value)}>{PRIOS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
            <label>截图 / 文件<input type="file" multiple accept="image/*,.pdf,.csv,.xlsx" onChange={async e => { const list = Array.from(e.target.files); e.target.value = ''; for (const f of list) { try { setFiles(p => [...p, { ...{} , ...{} }].slice(0, -1)); const x = await upload(f); setFiles(p => [...p, x]); } catch (err) { toast(err.message, 'err'); } } }} />
              {files.map(f => <span key={f.id} className="mj-tag ok" style={{ marginRight: 4 }}>{f.filename}</span>)}</label>
          </div>
          <div className="fb-ctx" style={{ marginTop: 10 }}>自动附带：页面「{ctx.page}」{ctx.url} · {ctx.screen} · {ctx.last_error ? `最近接口错误：${ctx.last_error}` : '最近没有接口错误'}</div>
        </Modal>
      )}
    </>
  );
}
