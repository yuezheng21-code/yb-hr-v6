import { useState, useEffect } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { openFile } from './PersonnelFile.jsx';

const P = '/api/v1/personnel';
const CAT = { safety: '安全', process: '作业流程', quality: '质量', client: '客户要求', onboarding: '入职培训', other: '其他' };
const LANG = { zh: '中文', de: 'Deutsch', en: 'English', pl: 'Polski', tr: 'Türkçe', hu: 'Magyar', vi: 'Tiếng Việt', ar: 'العربية' };
const ROLES = [
  ['worker', '一线工人'], ['team_leader', '班组长'], ['warehouse_manager', '仓库经理'], ['regional_manager', '区域经理'],
  ['operations_director', '运营总监'], ['wh', '仓库主管'], ['sup', '驻仓组长'], ['mgr', '管理人员'],
  ['hr', '人事'], ['finance_director', '财务总监'], ['hr_director', '人事总监'], ['hr_assistant', '人事助理'],
  ['finance_assistant', '财务助理'], ['administrative_secretary', '行政秘书'], ['technical_support', '技术支持'],
  ['ceo', 'CEO'], ['chair', '董事长'], ['admin', '系统管理员'],
];
const ROLE_NAMES = Object.fromEntries(ROLES);
const ALL_ROLE_KEYS = ROLES.map(([key]) => key);
const newKey = (prefix = 'node') => prefix + '-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8);
const EMPTY_STEP = () => ({ key: newKey('step'), title: '', instruction: '', check: '', evidence: '' });
const EMPTY_FLOW_NODE = () => ({ key: newKey('flow'), type: 'action', label: '', yes: '', no: '' });
const EMPTY = { title: '', category: 'process', language: 'zh', warehouse_code: '', description: '', version: '1.0', required: false, is_active: true, intro: '', steps: [EMPTY_STEP()], flowchart: [], media: [], audience_roles: ['worker'] };
const decode = (content) => {
  try {
    const parsed = JSON.parse(content || '');
    if (parsed?.format === 'shenyisop-v1') return parsed;
  } catch {}
  return { intro: content || '', steps: [], audience_roles: ALL_ROLE_KEYS };
};

export default function Sop({ token, user }) {
  const showToast = useToast();
  const [list, setList] = useState(null);
  const [cat, setCat] = useState('');
  const [q, setQ] = useState('');
  const [open, setOpen] = useState(null);
  const [edit, setEdit] = useState(null);
  const [acks, setAcks] = useState(null);
  const canEdit = ['admin', 'hr', 'mgr'].includes(user?.role);
  const load = () => api(`${P}/sop`, { token }).then(setList).catch(e => showToast(e.message, 'err'));
  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  if (!list) return <Loading />;
  const shown = list.filter(s => (!cat || s.category === cat) && (!q || (s.title + (s.description || '')).toLowerCase().includes(q.toLowerCase())));
  const todo = list.filter(s => s.required && s.is_active && !s.acked).length;
  const ack = async (s) => {
    try { await api(`${P}/sop/${s.id}/ack`, { method: 'POST', token }); showToast('已确认学习'); setOpen(null); load(); }
    catch (e) { showToast(e.message, 'err'); }
  };
  const showAcks = async (s) => {
    try { setAcks({ sop: s, rows: await api(`${P}/sop/${s.id}/acks`, { token }) }); } catch (e) { showToast(e.message, 'err'); }
  };
  const startEdit = (s) => {
    const body = decode(s.content);
    setEdit({ ...EMPTY, ...s, warehouse_code: s.warehouse_code || '', description: s.description || '',
      intro: body.intro || '',
      audience_roles: s.audience_roles?.length ? s.audience_roles : (body.audience_roles?.length ? body.audience_roles : ALL_ROLE_KEYS),
      steps: (body.steps?.length ? body.steps : []).map((item, i) => ({ ...item, key: item.key || `legacy-step-${i}` })).length
        ? body.steps.map((item, i) => ({ ...item, key: item.key || `legacy-step-${i}` })) : [EMPTY_STEP()],
      flowchart: (body.flowchart || []).map((item, i) => ({ ...item, key: item.key || `legacy-flow-${i}` })),
      media: s.media || [] });
  };

  return (
    <div className="mz">
      <div className="mz-head">
        <div><div className="mz-title">SOP 流程与岗位发布</div>
          <div className="mz-sub">{todo > 0 ? <span style={{ color: 'var(--og)' }}>还有 {todo} 份必学 SOP 未确认</span> : '按步骤建立作业标准，发布到对应岗位，并跟踪版本学习确认。'}</div></div>
        <div className="mz-actions">
          <input className="mz-input" placeholder="搜索 SOP…" value={q} onChange={e => setQ(e.target.value)} style={{ width: 160 }} />
          {canEdit && <button className="mz-btn mz-btn-p" onClick={() => setEdit({ ...EMPTY })}>新建 SOP</button>}
        </div>
      </div>
      <div className="mz-seg">
        <button className={!cat ? 'on' : ''} onClick={() => setCat('')}>全部<em>{list.length}</em></button>
        {Object.entries(CAT).filter(([k]) => list.some(s => s.category === k)).map(([k, l]) => (
          <button key={k} className={cat === k ? 'on' : ''} onClick={() => setCat(k)}>{l}<em>{list.filter(s => s.category === k).length}</em></button>
        ))}
      </div>
      {shown.length === 0 ? <div className="mz-card"><div className="mz-empty">{canEdit ? '还没有 SOP，点击「新建 SOP」按向导建立并发布。' : '暂无适用于你岗位的 SOP'}</div></div> : (
        <div className="mz-grid" style={{ gridTemplateColumns: 'repeat(auto-fill, minmax(280px, 1fr))' }}>
          {shown.map(s => (
            <div key={s.id} className="mz-card" style={{ display: 'flex', flexDirection: 'column', gap: 8, opacity: s.is_active ? 1 : 0.55 }}>
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                <span className="mz-tag">{CAT[s.category] || s.category}</span><span className="mz-tag">{LANG[s.language] || s.language}</span>
                {s.warehouse_code && <span className="mz-tag">{s.warehouse_code}</span>}
                {s.required && <span className="mz-tag" style={{ color: 'var(--og)' }}>必学</span>}
                {!s.is_active && <span className="mz-tag">已停用</span>}
              </div>
              <div style={{ fontSize: 14, fontWeight: 600 }}>{s.title}</div>
              {s.description && <div className="mz-muted" style={{ lineHeight: 1.5 }}>{s.description}</div>}
              <div className="mz-muted">适用岗位：{(s.audience_roles || []).map(r => ROLE_NAMES[r] || r).join('、') || '全部内部岗位'}</div>
              <div className="mz-muted" style={{ marginTop: 'auto' }}>v{s.version} · {String(s.updated_at).slice(0, 10)}{s.file ? ` · ${s.file.filename}` : ''}</div>
              <div className="mz-actions" style={{ justifyContent: 'space-between' }}>
                <span style={{ fontSize: 12, color: s.acked ? 'var(--gn)' : 'var(--tx3)' }}>{s.acked ? '✓ 已学习' : '未学习'}</span>
                <div className="mz-actions" style={{ gap: 6 }}>
                  {canEdit && <button className="mz-btn mz-btn-s" onClick={() => showAcks(s)}>{s.ack_count} 人已学</button>}
                  {canEdit && <button className="mz-btn mz-btn-s" onClick={() => startEdit(s)}>编辑</button>}
                  <button className="mz-btn mz-btn-s mz-btn-p" onClick={() => setOpen(s)}>查看</button>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
      {open && <SopReader sop={open} token={token} onClose={() => setOpen(null)} onAck={() => ack(open)} />}
      {edit && <SopEditor init={edit} token={token} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); load(); }} />}
      {acks && (
        <div className="mz-drawer-bg" onClick={e => { if (e.target === e.currentTarget) setAcks(null); }}>
          <div className="mz-drawer">
            <div className="mz-drawer-h"><div><div style={{ fontSize: 15, fontWeight: 600 }}>学习记录</div><div className="mz-muted" style={{ marginTop: 2 }}>{acks.sop.title} · 当前 v{acks.sop.version}</div></div>
              <button className="mz-link" style={{ fontSize: 18 }} onClick={() => setAcks(null)}>×</button></div>
            <div className="mz-drawer-b" style={{ gap: 0 }}>
              {acks.rows.length === 0 && <div className="mz-empty">还没有人确认</div>}
              {acks.rows.map(a => <div key={a.id} className="mz-row"><div className="mz-grow">{a.display_name}</div>
                <span className="mz-muted" style={{ color: a.version === acks.sop.version ? undefined : 'var(--og)' }}>v{a.version}{a.version === acks.sop.version ? '' : '（旧版）'}</span>
                <span className="mz-num mz-muted">{String(a.acked_at).slice(0, 16).replace('T', ' ')}</span></div>)}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function SopReader({ sop, token, onClose, onAck }) {
  const showToast = useToast();
  const body = decode(sop.content);
  return <div className="mz-drawer-bg" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
    <div className="mz-drawer" style={{ width: 720 }}>
      <div className="mz-drawer-h"><div><div style={{ fontSize: 15, fontWeight: 600 }}>{sop.title}</div><div className="mz-muted" style={{ marginTop: 2 }}>{CAT[sop.category]} · v{sop.version}</div></div>
        <button className="mz-link" style={{ fontSize: 18 }} onClick={onClose}>×</button></div>
      <div className="mz-drawer-b">
        {sop.description && <div className="mz-muted">{sop.description}</div>}
        {sop.file && <button className="mz-btn" style={{ alignSelf: 'flex-start' }} onClick={() => openFile(`${P}/sop/${sop.id}/file`, token).catch(e => showToast(e.message, 'err'))}>打开附件：{sop.file.filename}</button>}
        {body.intro && <div style={{ whiteSpace: 'pre-wrap', lineHeight: 1.7, fontSize: 13 }}>{body.intro}</div>}
        <MediaGallery items={(sop.media || []).filter(x => !x.step_key)} sopId={sop.id} token={token} />
        {body.flowchart?.length > 0 && <FlowDiagram nodes={body.flowchart} />}
        {body.steps?.map((step, i) => <section key={step.key || i} className="mz-card" style={{ padding: 14 }}>
          <div style={{ fontWeight: 700, marginBottom: 6 }}>步骤 {i + 1}：{step.title}</div><div style={{ whiteSpace: 'pre-wrap', lineHeight: 1.65 }}>{step.instruction}</div>
          <MediaGallery items={(sop.media || []).filter(x => x.step_key === step.key)} sopId={sop.id} token={token} />
          {step.check && <div className="mz-hint"><b>检查点：</b>{step.check}</div>}{step.evidence && <div className="mz-muted"><b>完成凭证：</b>{step.evidence}</div>}
        </section>)}
      </div>
      <div className="mz-drawer-f">
        {sop.acked ? <span style={{ color: 'var(--gn)', marginRight: 'auto', fontSize: 12 }}>✓ 你已确认学习此版本</span>
          : <span className="mz-muted" style={{ marginRight: 'auto' }}>阅读完成后确认，系统记录学习时间与版本</span>}
        <button className="mz-btn" onClick={onClose}>关闭</button>
        {!sop.acked && sop.is_active && <button className="mz-btn mz-btn-p" onClick={onAck}>我已阅读并理解</button>}
      </div>
    </div>
  </div>;
}

function SopImage({ sopId, mediaId, token, filename }) {
  const [src, setSrc] = useState('');
  useEffect(() => {
    let objectUrl;
    fetch(`${P}/sop/${sopId}/media/${mediaId}`, { headers: { Authorization: 'Bearer ' + token } })
      .then(r => { if (!r.ok) throw new Error('image'); return r.blob(); })
      .then(blob => { objectUrl = URL.createObjectURL(blob); setSrc(objectUrl); })
      .catch(() => {});
    return () => { if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [sopId, mediaId, token]);
  return src ? <img src={src} alt={filename || 'SOP 图片'} style={{ maxWidth: '100%', maxHeight: 360, objectFit: 'contain', borderRadius: 10 }} /> : <span className="mz-muted">图片加载中…</span>;
}

function MediaGallery({ items = [], sopId, token }) {
  if (!items.length || !sopId) return null;
  return <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10, marginTop: 8 }}>
    {items.map(item => <figure key={item.id} style={{ margin: 0, display: 'grid', gap: 4 }}>
      <SopImage sopId={sopId} mediaId={item.id} token={token} filename={item.file?.filename} />
      {item.caption && <figcaption className="mz-muted">{item.caption}</figcaption>}
    </figure>)}
  </div>;
}

function FlowDiagram({ nodes = [] }) {
  const titles = { start: '开始', action: '操作', decision: '判断', end: '结束' };
  if (!nodes.length) return null;
  return <div className="mz-card" style={{ display: 'grid', justifyItems: 'center', gap: 6, padding: 14 }}>
    {nodes.map((node, i) => <div key={node.key || i} style={{ width: '100%', display: 'grid', justifyItems: 'center', gap: 6 }}>
      <div style={{ minWidth: 190, maxWidth: '90%', textAlign: 'center', padding: '10px 18px', border: '2px solid var(--br)', background: 'var(--bg2)', borderRadius: node.type === 'start' || node.type === 'end' ? 30 : 8, clipPath: node.type === 'decision' ? 'polygon(50% 0, 100% 50%, 50% 100%, 0 50%)' : undefined, minHeight: node.type === 'decision' ? 86 : undefined, display: 'grid', alignContent: 'center' }}>
        <small className="mz-muted">{titles[node.type] || '操作'}</small><b>{node.label || '未命名节点'}</b>
      </div>
      {node.type === 'decision' && <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12, width: 'min(100%, 500px)' }}>
        <div className="mz-tag" style={{ whiteSpace: 'normal' }}>是：{node.yes || '继续'}</div><div className="mz-tag" style={{ whiteSpace: 'normal' }}>否：{node.no || '返回处理'}</div>
      </div>}
      {i < nodes.length - 1 && <div aria-hidden="true" style={{ color: 'var(--tx3)', fontSize: 20 }}>↓</div>}
    </div>)}
  </div>;
}

function SopEditor({ init, token, onClose, onSaved }) {
  const showToast = useToast();
  const [f, setF] = useState(init);
  const [step, setStep] = useState(0);
  const [file, setFile] = useState(null);
  const [stagedImages, setStagedImages] = useState({});
  const [busy, setBusy] = useState(false);
  const set = (k, v) => setF(x => ({ ...x, [k]: v }));
  const updateStep = (i, key, value) => set('steps', f.steps.map((s, idx) => idx === i ? { ...s, [key]: value } : s));
  const updateFlow = (i, key, value) => set('flowchart', f.flowchart.map((n, idx) => idx === i ? { ...n, [key]: value } : n));
  const removeMedia = async (media) => {
    try { await api(`${P}/sop/${f.id}/media/${media.id}`, { method: 'DELETE', token }); setF(x => ({ ...x, media: (x.media || []).filter(item => item.id !== media.id) })); }
    catch (e) { showToast(e.message, 'err'); }
  };
  const deleteStep = async (index) => {
    const key = f.steps[index]?.key;
    for (const media of (f.media || []).filter(x => x.step_key === key)) await removeMedia(media);
    set('steps', f.steps.filter((_, i) => i !== index));
    setStagedImages(x => { const next = { ...x }; delete next[key]; return next; });
  };
  const toggleRole = (role) => set('audience_roles', f.audience_roles.includes(role) ? f.audience_roles.filter(x => x !== role) : [...f.audience_roles, role]);
  const next = () => {
    if (step === 0 && !f.title.trim()) return showToast('先填写 SOP 名称', 'err');
    if (step === 1 && (!f.steps.length || f.steps.some(s => !s.title.trim() || !s.instruction.trim()))) return showToast('每个步骤都要填写名称和操作说明', 'err');
    if (step === 2 && !f.audience_roles.length) return showToast('至少选择一个适用岗位', 'err');
    setStep(Math.min(3, step + 1));
  };
  const save = async () => {
    if (!f.title.trim() || !f.steps.length || f.steps.some(s => !s.title.trim() || !s.instruction.trim()) || !f.audience_roles.length) {
      showToast('请完成基本信息、操作步骤和岗位范围', 'err'); setStep(0); return;
    }
    setBusy(true);
    try {
      const fd = new FormData();
      ['title', 'category', 'language', 'warehouse_code', 'description', 'version'].forEach(k => fd.append(k, f[k] ?? ''));
      fd.append('content', JSON.stringify({ format: 'shenyisop-v1', intro: f.intro || '', steps: f.steps, flowchart: f.flowchart || [], audience_roles: f.audience_roles }));
      fd.append('required', f.required ? 'true' : 'false');
      if (f.id) fd.append('is_active', f.is_active ? 'true' : 'false');
      if (file) fd.append('file', file);
      const res = await fetch(f.id ? `${P}/sop/${f.id}` : `${P}/sop`, { method: f.id ? 'PUT' : 'POST', headers: { Authorization: 'Bearer ' + token }, body: fd });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || res.statusText);
      const sopId = f.id || data.id;
      if (!f.id && sopId) set('id', sopId);
      for (const [stepKey, images] of Object.entries(stagedImages)) {
        for (const image of images) {
          const mediaForm = new FormData();
          mediaForm.append('step_key', stepKey);
          mediaForm.append('file', image);
          const upload = await fetch(`${P}/sop/${sopId}/media`, { method: 'POST', headers: { Authorization: 'Bearer ' + token }, body: mediaForm });
          const result = await upload.json().catch(() => ({}));
          if (!upload.ok) throw new Error(result.detail || '图片上传失败');
          setStagedImages(current => {
            const next = { ...current, [stepKey]: (current[stepKey] || []).filter(x => x !== image) };
            if (!next[stepKey].length) delete next[stepKey];
            return next;
          });
        }
      }
      showToast('SOP 已保存，图文流程已发布到所选岗位'); onSaved();
    } catch (e) { showToast(e.message, 'err'); }
    setBusy(false);
  };

  const labels = ['基本信息', '作业步骤', '发布岗位', '预览确认'];
  return <div className="mz-drawer-bg" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
    <div className="mz-drawer" style={{ width: 720 }}>
      <div className="mz-drawer-h"><div><div style={{ fontSize: 15, fontWeight: 600 }}>{f.id ? '编辑 SOP' : 'SOP 创建向导'}</div>
        <div className="mz-muted">第 {step + 1} 步 / 4 · {labels[step]}</div></div><button className="mz-link" style={{ fontSize: 18 }} onClick={onClose}>×</button></div>
      <div className="mz-drawer-b">
        <div className="mz-seg">{labels.map((x, i) => <button key={x} className={step === i ? 'on' : ''} onClick={() => setStep(i)}>{i + 1}. {x}</button>)}</div>
        {step === 0 && <>
          <div className="mz-field"><label>SOP 名称 *</label><input className="mz-input" value={f.title} onChange={e => set('title', e.target.value)} placeholder="例如：入库收货与异常登记" /></div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
            <div className="mz-field"><label>类别</label><select className="mz-select" value={f.category} onChange={e => set('category', e.target.value)}>{Object.entries(CAT).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></div>
            <div className="mz-field"><label>语言</label><select className="mz-select" value={f.language} onChange={e => set('language', e.target.value)}>{Object.entries(LANG).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></div>
            <div className="mz-field"><label>适用仓库（留空表示所有仓库）</label><input className="mz-input" value={f.warehouse_code} onChange={e => set('warehouse_code', e.target.value.toUpperCase())} /></div>
            <div className="mz-field"><label>版本</label><input className="mz-input" value={f.version} onChange={e => set('version', e.target.value)} /></div>
          </div>
          <div className="mz-field"><label>用途与适用场景</label><input className="mz-input" value={f.description} onChange={e => set('description', e.target.value)} placeholder="谁在什么情况下使用这份 SOP" /></div>
          <div className="mz-field"><label>目的、前置条件或补充说明</label><textarea className="mz-input" style={{ height: 100, padding: 10 }} value={f.intro} onChange={e => set('intro', e.target.value)} /></div>
        </>}
        {step === 1 && <>
          <div className="mz-hint">按现场实际执行顺序填写。每步需有明确动作；检查点和完成凭证可选。</div>
          {f.steps.map((s, i) => <div key={s.key || i} className="mz-card" style={{ display: 'grid', gap: 9 }}>
            <div className="mz-actions" style={{ justifyContent: 'space-between' }}><b>步骤 {i + 1}</b><div className="mz-actions">
              <button className="mz-btn mz-btn-s" disabled={i === 0} onClick={() => { const a = [...f.steps]; [a[i - 1], a[i]] = [a[i], a[i - 1]]; set('steps', a); }}>上移</button>
              <button className="mz-btn mz-btn-s" disabled={i === f.steps.length - 1} onClick={() => { const a = [...f.steps]; [a[i + 1], a[i]] = [a[i], a[i + 1]]; set('steps', a); }}>下移</button>
              <button className="mz-btn mz-btn-s" disabled={f.steps.length <= 1} onClick={() => deleteStep(i)}>删除</button>
            </div></div>
            <div className="mz-field"><label>步骤名称 *</label><input className="mz-input" value={s.title} onChange={e => updateStep(i, 'title', e.target.value)} /></div>
            <div className="mz-field"><label>具体操作 *</label><textarea className="mz-input" style={{ height: 90, padding: 10 }} value={s.instruction} onChange={e => updateStep(i, 'instruction', e.target.value)} /></div>
            <div className="mz-field"><label>检查点 / 风险控制</label><input className="mz-input" value={s.check} onChange={e => updateStep(i, 'check', e.target.value)} /></div>
            <div className="mz-field"><label>完成凭证</label><input className="mz-input" value={s.evidence} onChange={e => updateStep(i, 'evidence', e.target.value)} /></div>
            <div className="mz-field"><label>步骤图片（现场照片、示意图）</label><input className="mz-input" type="file" accept="image/png,image/jpeg,image/webp,image/gif" multiple style={{ height: 'auto', padding: 8 }} onChange={e => setStagedImages(x => ({ ...x, [s.key]: [...(x[s.key] || []), ...Array.from(e.target.files || [])] }))} />
              <MediaGallery items={(f.media || []).filter(x => x.step_key === s.key)} sopId={f.id} token={token} />
              {(stagedImages[s.key] || []).map((img, n) => <div key={n} className="mz-muted">{img.name} · 待上传</div>)}
              {(f.media || []).filter(x => x.step_key === s.key).map(img => <button key={img.id} className="mz-link" onClick={() => removeMedia(img)}>删除：{img.file?.filename || '图片'}</button>)}
            </div>
          </div>)}
          <button className="mz-btn" onClick={() => set('steps', [...f.steps, EMPTY_STEP()])}>＋ 添加一步</button>
          <div className="mz-card" style={{ display: 'grid', gap: 10 }}>
            <div><b>流程图</b><div className="mz-muted">按节点顺序连接；判断节点可标注“是 / 否”分支，后续节点为汇合后的流程。</div></div>
            {f.flowchart.length > 0 && <FlowDiagram nodes={f.flowchart} />}
            {f.flowchart.map((node, i) => <div key={node.key || i} className="mz-row" style={{ flexWrap: 'wrap' }}>
              <select className="mz-select" value={node.type} onChange={e => updateFlow(i, 'type', e.target.value)}>
                <option value="start">开始</option><option value="action">操作</option><option value="decision">判断</option><option value="end">结束</option>
              </select>
              <input className="mz-input mz-grow" placeholder="节点内容" value={node.label} onChange={e => updateFlow(i, 'label', e.target.value)} />
              <button className="mz-btn mz-btn-s" disabled={i === 0} onClick={() => { const a = [...f.flowchart]; [a[i - 1], a[i]] = [a[i], a[i - 1]]; set('flowchart', a); }}>↑</button>
              <button className="mz-btn mz-btn-s" disabled={i === f.flowchart.length - 1} onClick={() => { const a = [...f.flowchart]; [a[i + 1], a[i]] = [a[i], a[i + 1]]; set('flowchart', a); }}>↓</button>
              <button className="mz-btn mz-btn-s" onClick={() => set('flowchart', f.flowchart.filter((_, j) => j !== i))}>删除</button>
              {node.type === 'decision' && <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8, width: '100%' }}>
                <input className="mz-input" placeholder="是 → 后续动作" value={node.yes} onChange={e => updateFlow(i, 'yes', e.target.value)} />
                <input className="mz-input" placeholder="否 → 后续动作" value={node.no} onChange={e => updateFlow(i, 'no', e.target.value)} />
              </div>}
            </div>)}
            <button className="mz-btn" onClick={() => set('flowchart', [...f.flowchart, EMPTY_FLOW_NODE()])}>＋ 添加流程节点</button>
            <div className="mz-field"><label>流程图图片（可选，可上传 Visio / draw.io 导出的图片）</label>
              <input className="mz-input" type="file" accept="image/png,image/jpeg,image/webp,image/gif" multiple style={{ height: 'auto', padding: 8 }} onChange={e => setStagedImages(x => ({ ...x, '': [...(x[''] || []), ...Array.from(e.target.files || [])] }))} />
              <MediaGallery items={(f.media || []).filter(x => !x.step_key)} sopId={f.id} token={token} />
              {(f.media || []).filter(x => !x.step_key).map(img => <button key={img.id} className="mz-link" onClick={() => removeMedia(img)}>删除：{img.file?.filename || '流程图图片'}</button>)}
              {(stagedImages[''] || []).map((img, n) => <div key={n} className="mz-muted">{img.name} · 待上传</div>)}
            </div>
          </div>
        </>}
        {step === 2 && <>
          <div className="mz-hint">员工仅能看到服务端判定为适用的岗位内容。必学 SOP 会要求员工逐版本确认。</div>
          <div className="mz-field"><label>推送到哪些岗位 *</label><div className="mz-grid" style={{ gridTemplateColumns: 'repeat(auto-fill, minmax(160px, 1fr))' }}>
            {ROLES.map(([key, label]) => <label key={key} className="mz-switch"><span>{label}</span><input type="checkbox" checked={f.audience_roles.includes(key)} onChange={() => toggleRole(key)} /></label>)}
          </div></div>
          <label className="mz-switch">必学：员工阅读后需要确认<input type="checkbox" checked={!!f.required} onChange={e => set('required', e.target.checked)} /></label>
          <div className="mz-field"><label>{f.file ? `附件（已有：${f.file.filename}，选择新文件则替换）` : '附件（PDF / 图片 / Office / MP4，单个 ≤ 15 MB，可选）'}</label>
            <input className="mz-input" style={{ height: 'auto', padding: 8 }} type="file" onChange={e => setFile(e.target.files[0] || null)} /></div>
          {f.id && <label className="mz-switch">启用并发布<input type="checkbox" checked={!!f.is_active} onChange={e => set('is_active', e.target.checked)} /></label>}
        </>}
        {step === 3 && <div className="mz-card" style={{ display: 'grid', gap: 10 }}>
          <h3 style={{ margin: 0 }}>{f.title || '未命名 SOP'} · v{f.version}</h3><div>{CAT[f.category]} · {LANG[f.language]} · {f.warehouse_code || '所有仓库'}</div>
          {f.description && <div>{f.description}</div>}{f.intro && <div style={{ whiteSpace: 'pre-wrap' }}>{f.intro}</div>}
          {f.flowchart.length > 0 && <><b>流程图预览</b><FlowDiagram nodes={f.flowchart} /></>}
          <b>操作步骤（{f.steps.length}）</b>
          {f.steps.map((s, i) => <div key={s.key || i}><b>{i + 1}. {s.title}</b><div style={{ whiteSpace: 'pre-wrap' }}>{s.instruction}</div>{s.check && <div className="mz-muted">检查：{s.check}</div>}{s.evidence && <div className="mz-muted">凭证：{s.evidence}</div>}
            {(stagedImages[s.key] || []).map((img, j) => <div className="mz-muted" key={j}>{img.name} · 待上传</div>)}</div>)}
          {(stagedImages[''] || []).map((img, i) => <div className="mz-muted" key={i}>流程图图片：{img.name} · 待上传</div>)}
          <div><b>发布岗位：</b>{f.audience_roles.map(r => ROLE_NAMES[r] || r).join('、') || '未选择'}</div>
          <div>{f.required ? '必学，需确认学习' : '普通学习资料'}{file ? ` · 新附件：${file.name}` : ''}</div>
        </div>}
      </div>
      <div className="mz-drawer-f">
        <button className="mz-btn" onClick={onClose}>取消</button>
        {step > 0 && <button className="mz-btn" onClick={() => setStep(step - 1)}>上一步</button>}
        {step < 3 ? <button className="mz-btn mz-btn-p" onClick={next}>下一步</button>
          : <button className="mz-btn mz-btn-p" disabled={busy} onClick={save}>{busy ? '发布中…' : '保存并发布'}</button>}
      </div>
    </div>
  </div>;
}
