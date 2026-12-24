import FreightTraining from './FreightTraining.jsx';
import { useState, useEffect } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { openFile } from './PersonnelFile.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';
import Handbook from '../components/Handbook.jsx';

const P = '/api/v1/personnel';
const SK = '/api/v1/skills';
// 改版类别（P0-5）：小改不用重新确认；大改、安全相关要所有相关人员重新确认（安全相关另做书面签字的安全指导）
const CLASS = { minor: ['小改', '措辞、图片：已有的确认继续有效'], major: ['大改', '判定标准、测试步骤、等级定义：所有人要重新确认'], safety: ['安全相关', '电气、锂电池、叉车：重新确认，并做书面签字的安全指导'] };
const PAPER_ROLES = ['admin', 'hr', 'mgr', 'team_leader', 'warehouse_manager', 'wh', 'sup', 'operations_director', 'regional_manager'];
const MODEL = { aueg: '派遣', werkvertrag: '承揽', dienstvertrag: '服务' };
const short = (sha) => (sha ? sha.slice(0, 12) : '');
async function postForm(path, fd, token) {
  const res = await fetch(path, { method: 'POST', headers: token ? { Authorization: 'Bearer ' + token } : {}, body: fd, credentials: 'same-origin' });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : (data.detail?.message || res.statusText));
  return data;
}
const CAT ={ safety: '安全', process: '作业流程', quality: '质量', client: '客户要求', onboarding: '入职培训', other: '其他' };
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
const EMPTY = { title: '', category: 'process', language: 'zh', warehouse_code: '', description: '', code: '', required: false, is_active: true, intro: '', steps: [EMPTY_STEP()], flowchart: [], media: [], audience_roles: ['worker'] };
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
  const [revs, setRevs] = useState(null);       // SOP whose versions / bindings drawer is open
  const [status, setStatus] = useState(null);   // SOP whose acknowledgement status (+ paper sheets) is open
  const canEdit = ['admin', 'hr', 'mgr'].includes(user?.role);
  const canPaper = PAPER_ROLES.includes(user?.role);
  const load = () => api(`${P}/sop`, { token }).then(setList).catch(e => showToast(e.message, 'err'));
  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  if (!list) return <Loading />;
  const shown = list.filter(s => (!cat || s.category === cat) && (!q || (s.title + (s.description || '')).toLowerCase().includes(q.toLowerCase())));
  const todo = list.filter(s => s.required && s.is_active && !s.acked && !s.unpublished).length;
  const templates = list.filter(s => s.unpublished).length;   // seeded templates: only editors see them, workers see nothing until published
  const ack = async (s) => {
    try { await api(`${P}/sop/${s.id}/ack`, { method: 'POST', token }); showToast('已确认学习'); setOpen(null); load(); }
    catch (e) { showToast(e.message, 'err'); }
  };
  const showAcks = async (s) => {
    try { setAcks({ sop: s, rows: await api(`${P}/sop/${s.id}/acks`, { token }) }); } catch (e) { showToast(e.message, 'err'); }
  };
  const startEdit = (published) => {
    // editors work on the draft (working copy); the published revision never changes
    const s = { ...published, ...(published.draft || {}), id: published.id, revision: published.revision, draft_dirty: published.draft_dirty, unpublished: !!published.unpublished };
    if (s.unpublished) s.is_active = true;   // a template is reviewed in order to publish it: publishing makes it live
    const body = decode(s.content);
    setEdit({ ...EMPTY, ...s, code: s.code || '', warehouse_code: s.warehouse_code || '', description: s.description || '',
      intro: body.intro || '',
      audience_roles: s.audience_roles?.length ? s.audience_roles : (body.audience_roles?.length ? body.audience_roles : ALL_ROLE_KEYS),
      steps: (body.steps?.length ? body.steps : []).map((item, i) => ({ ...item, key: item.key || `legacy-step-${i}` })).length
        ? body.steps.map((item, i) => ({ ...item, key: item.key || `legacy-step-${i}` })) : [EMPTY_STEP()],
      flowchart: (body.flowchart || []).map((item, i) => ({ ...item, key: item.key || `legacy-flow-${i}` })),
      media: s.media || [],
      // 教材格式 (components/Handbook.jsx): the blocks are edited as text and travel with every save
      handbook: body.handbook || null, handbookText: body.handbook ? JSON.stringify(body.handbook.blocks || [], null, 1) : '' });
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
      {canEdit && <FreightTraining token={token} refresh={load} />}
      {canEdit && (() => {
        const dirty = list.filter(s => s.draft_dirty).length;
        const bound = list.filter(s => s.binding_count > 0).length;
        const steps = [
          { label: '写草稿', sub: templates ? `${list.length} 份 SOP · ${templates} 份模板待审核` : `${list.length} 份 SOP`, state: list.length ? 'done' : 'cur', help: '「新建 SOP」按向导写步骤、检查点、凭证；改已有的 SOP 时点「编辑草稿」，员工看不到草稿。系统模板（逆向处理 R01–R14、锂电池）没有发布：质量负责人点「审核模板」按客户要求改好再发布，员工才看得到。', onClick: () => setEdit({ ...EMPTY }) },
          { label: '发布版本', sub: dirty ? `${dirty} 份草稿未发布` : '都已发布', state: dirty ? 'jam' : list.length ? 'done' : 'todo', help: '发布时选改版类别：小改不用重新确认；大改、安全相关要所有人重新确认。发布的版本带哈希，永远不改。' },
          { label: '绑定作业 / 工作包', sub: `${bound} 份已绑定`, state: bound ? 'done' : list.length ? 'cur' : 'todo', help: '在「版本与绑定」里把 SOP 挂到工作包或作业类型上；作业任务和工单冻结当时的版本编号和哈希。' },
          { label: '员工确认', sub: '本人确认或纸面签字', state: bound ? 'done' : 'todo', help: '有账号的员工自己确认；没有账号的，组长在「确认情况」上传签字页。' },
          { label: '派工自动检查', sub: '没确认的派不了', state: bound ? 'done' : 'todo', help: '派工、开工时系统检查是否确认了有效版本，没有就拒绝并说明是谁、哪份 SOP。技能要求在「技能与资质」里设。' },
        ];
        return <ProcessGuide title="SOP 流程" page="SOP 流程与岗位发布" path="/sop" token={token} steps={steps}
          facts={{ SOP数: list.length, 未发布草稿: dirty, 待审核模板: templates, 已绑定: bound }} />;
      })()}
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
                {s.unpublished ? <span className="mz-tag" style={{ color: 'var(--og)' }}>{s.template ? '系统模板 · 未发布（员工看不到）' : '未发布（员工看不到）'}</span>
                  : !s.is_active && <span className="mz-tag">已停用</span>}
              </div>
              <div style={{ fontSize: 14, fontWeight: 600 }}>{s.title}</div>
              {s.description && <div className="mz-muted" style={{ lineHeight: 1.5 }}>{s.description}</div>}
              <div className="mz-muted">适用岗位：{(s.audience_roles || []).map(r => ROLE_NAMES[r] || r).join('、') || '全部内部岗位'}</div>
              <div className="mz-muted" style={{ marginTop: 'auto' }} title={s.revision ? `SHA-256 ${s.revision.content_sha256}` : ''}>
                {`${s.code || s.revision?.sop_code} · 第 ${s.revision?.revision_no ?? '—'} 版${s.revision ? ` · ${CLASS[s.revision.change_class]?.[0] || ''} · ${String(s.revision.published_at).slice(0, 10)} · #${short(s.revision.content_sha256)}` : ''}${s.file ? ` · ${s.file.filename}` : ''}`}</div>
              {canEdit && (s.draft_dirty || s.binding_count > 0) && <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                {s.draft_dirty && <span className="mz-tag" style={{ color: 'var(--og)' }}>{s.unpublished ? '审核、按客户要求修改后发布第 1 版' : '草稿有未发布的修改'}</span>}
                {s.binding_count > 0 && <span className="mz-tag">绑定 {s.binding_count} 处 · 派工检查确认</span>}
              </div>}
              <div className="mz-actions" style={{ justifyContent: 'space-between' }}>
                <span style={{ fontSize: 12, color: s.acked ? 'var(--gn)' : 'var(--tx3)' }}>{s.unpublished ? '还不能确认' : s.acked ? '✓ 已学习' : s.revision?.revision_no > 1 && s.ack_revision_no > 1 ? `需确认第 ${s.ack_revision_no} 版` : '未学习'}</span>
                <div className="mz-actions" style={{ gap: 6 }}>
                  {canEdit && !s.unpublished && <button className="mz-btn mz-btn-s" onClick={() => showAcks(s)}>{s.ack_count} 人已学</button>}
                  {canPaper && !s.unpublished && <button className="mz-btn mz-btn-s" onClick={() => setStatus(s)}>确认情况</button>}
                  {canEdit && <button className="mz-btn mz-btn-s" onClick={() => setRevs(s)}>版本与绑定</button>}
                  {canEdit && <button className={'mz-btn mz-btn-s' + (s.unpublished ? ' mz-btn-p' : '')} onClick={() => startEdit(s)}>{s.unpublished ? '审核模板' : '编辑草稿'}</button>}
                  <button className="mz-btn mz-btn-s mz-btn-p" onClick={() => setOpen(s)}>查看</button>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
      {open && <SopReader sop={open} token={token} onClose={() => setOpen(null)} onAck={() => ack(open)} />}
      {edit && <SopEditor init={edit} token={token} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); load(); }} />}
      {revs && <RevisionsDrawer sop={revs} token={token} onClose={() => setRevs(null)} onChanged={load} />}
      {status && <AckStatusDrawer sop={status} token={token} onClose={() => setStatus(null)} onChanged={load} />}
      {acks && (
        <div className="mz-drawer-bg" onClick={e => { if (e.target === e.currentTarget) setAcks(null); }}>
          <div className="mz-drawer">
            <div className="mz-drawer-h"><div><div style={{ fontSize: 15, fontWeight: 600 }}>学习记录</div><div className="mz-muted" style={{ marginTop: 2 }}>{`${acks.sop.title} · 当前第 ${acks.sop.revision?.revision_no} 版 · 第 ${acks.sop.ack_revision_no} 版起的确认有效`}</div></div>
              <button className="mz-link" style={{ fontSize: 18 }} onClick={() => setAcks(null)}>×</button></div>
            <div className="mz-drawer-b" style={{ gap: 0 }}>
              {acks.rows.length === 0 && <div className="mz-empty">还没有人确认</div>}
              {acks.rows.map(a => { const valid = a.revision_no != null && a.revision_no >= (acks.sop.ack_revision_no || 1);
                return <div key={a.id} className="mz-row"><div className="mz-grow">{a.display_name}{a.method === 'paper' && <span className="mz-muted"> · 纸面签字（{a.recorded_by} 录入）</span>}</div>
                  <span className="mz-muted" style={{ color: valid ? undefined : 'var(--og)' }}>{a.revision_no != null ? `第 ${a.revision_no} 版` : `v${a.version}`}{valid ? '' : '（旧版，需重新确认）'}</span>
                  {a.has_evidence && <button className="mz-link" onClick={() => openFile(`${P}/sop/${acks.sop.id}/acks/${a.id}/evidence`, token).catch(e => showToast(e.message, 'err'))}>签字页</button>}
                  <span className="mz-num mz-muted">{String(a.acked_at).slice(0, 16).replace('T', ' ')}</span></div>; })}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

/** 教材格式的草稿：左边改内容块（JSON），随时看员工会看到的样子。 */
function HandbookDraft({ chapter, text, onText }) {
  const [preview, setPreview] = useState(true);
  let blocks = null;
  try { const parsed = JSON.parse(text); if (Array.isArray(parsed)) blocks = parsed; } catch { /* shown below */ }
  return <div className="mz-card" style={{ display: 'grid', gap: 9 }}>
    <div className="mz-actions" style={{ justifyContent: 'space-between' }}><b>教材内容</b>
      <div className="mz-seg"><button className={preview ? 'on' : ''} onClick={() => setPreview(true)}>预览</button><button className={!preview ? 'on' : ''} onClick={() => setPreview(false)}>修改内容</button></div></div>
    <div className="mz-hint">这是「教材」格式的 SOP：图文、表格和三语用语按内容块显示。审核时对照客户当期的入仓要求和现场实际，改完再发布。</div>
    {preview ? (blocks ? <Handbook chapter={{ ...chapter, blocks }} /> : <div className="mz-muted" style={{ color: 'var(--rd)' }}>内容不是有效的 JSON，回到「修改内容」改好。</div>)
      : <><div className="mz-muted">一行一个内容块：["p", 文字]、["ul", [条目…]]、["tb", 表头, 行…]、["fig", 图名, 参数, 图注]、["warn", 文字]、["tip", 文字]、["terms", [[中文, 德语, 英语]…]]、["photo", [照片说明…]]、["src", [[标题, 网址]…]]。图名只能用已有的示意图。</div>
        <textarea className="mz-input" spellCheck={false} style={{ height: 360, padding: 10, fontFamily: 'ui-monospace, Menlo, Consolas, monospace', fontSize: 12, lineHeight: 1.5 }} value={text} onChange={e => onText(e.target.value)} />
        {!blocks && <div className="mz-muted" style={{ color: 'var(--rd)' }}>现在的内容不是有效的 JSON 列表，保存不了。</div>}</>}
  </div>;
}

function SopReader({ sop, token, onClose, onAck }) {
  const showToast = useToast();
  const body = decode(sop.content);
  return <div className="mz-drawer-bg" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
    <div className="mz-drawer" style={{ width: 720 }}>
      <div className="mz-drawer-h"><div><div style={{ fontSize: 15, fontWeight: 600 }}>{sop.title}</div><div className="mz-muted" style={{ marginTop: 2 }}>{`${CAT[sop.category]} · ${sop.code || sop.revision?.sop_code} · 第 ${sop.revision?.revision_no ?? sop.version} 版${sop.revision?.change_note ? ` · 本版：${sop.revision.change_note}` : ''}`}</div></div>
        <button className="mz-link" style={{ fontSize: 18 }} onClick={onClose}>×</button></div>
      <div className="mz-drawer-b">
        {sop.description && !body.handbook && <div className="mz-muted">{sop.description}</div>}
        {sop.file && <button className="mz-btn" style={{ alignSelf: 'flex-start' }} onClick={() => openFile(`${P}/sop/${sop.id}/file`, token).catch(e => showToast(e.message, 'err'))}>打开附件：{sop.file.filename}</button>}
        {body.handbook ? <>
          <Handbook chapter={body.handbook} />
          <MediaGallery items={sop.media || []} sopId={sop.id} token={token} />
        </> : body.intro && <div style={{ whiteSpace: 'pre-wrap', lineHeight: 1.7, fontSize: 13 }}>{body.intro}</div>}
        {!body.handbook && <MediaGallery items={(sop.media || []).filter(x => !x.step_key)} sopId={sop.id} token={token} />}
        {body.flowchart?.length > 0 && <FlowDiagram nodes={body.flowchart} />}
        {!body.handbook && body.steps?.map((step, i) => <section key={step.key || i} className="mz-card" style={{ padding: 14 }}>
          <div style={{ fontWeight: 700, marginBottom: 6 }}>步骤 {i + 1}：{step.title}</div><div style={{ whiteSpace: 'pre-wrap', lineHeight: 1.65 }}>{step.instruction}</div>
          <MediaGallery items={(sop.media || []).filter(x => x.step_key === step.key)} sopId={sop.id} token={token} />
          {step.check && <div className="mz-hint"><b>检查点：</b>{step.check}</div>}{step.evidence && <div className="mz-muted"><b>完成凭证：</b>{step.evidence}</div>}
        </section>)}
      </div>
      <div className="mz-drawer-f">
        {sop.unpublished ? <span className="mz-muted" style={{ marginRight: 'auto', color: 'var(--og)' }}>这是还没发布的模板（草稿），员工看不到，也不能确认；审核修改后点「审核模板」→「保存并发布」</span>
          : sop.acked ? <span style={{ color: 'var(--gn)', marginRight: 'auto', fontSize: 12 }}>✓ 你已确认学习此版本</span>
          : <span className="mz-muted" style={{ marginRight: 'auto' }}>阅读完成后确认，系统记录学习时间与版本；绑定到作业的 SOP 不确认就派不了这类活</span>}
        <button className="mz-btn" onClick={onClose}>关闭</button>
        {!sop.acked && sop.is_active && !sop.unpublished && <button className="mz-btn mz-btn-p" onClick={onAck}>我已阅读并理解</button>}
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
  const [pub, setPub] = useState({ change_class: 'minor', note: '' });   // how the next revision is published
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
  const save = async (publish) => {
    if (!f.title.trim() || !f.steps.length || f.steps.some(s => !s.title.trim() || !s.instruction.trim()) || !f.audience_roles.length) {
      showToast('请完成基本信息、操作步骤和岗位范围', 'err'); setStep(0); return;
    }
    if (publish && f.id && !f.unpublished && pub.change_class !== 'minor' && !pub.note.trim()) { showToast('大改 / 安全相关请写明改了什么', 'err'); setStep(3); return; }
    let handbook = null;
    if (f.handbook) {
      // 教材: the blocks come back from the text box; the server checks their shape and refuses what it cannot render
      try { handbook = { ...f.handbook, blocks: JSON.parse(f.handbookText) }; }
      catch { showToast('教材内容不是有效的 JSON，改好再保存', 'err'); setStep(1); return; }
    }
    setBusy(true);
    try {
      const fd = new FormData();
      ['title', 'category', 'language', 'warehouse_code', 'description', 'code'].forEach(k => fd.append(k, f[k] ?? ''));
      fd.append('content', JSON.stringify({ format: 'shenyisop-v1', intro: f.intro || '', steps: f.steps, flowchart: f.flowchart || [], audience_roles: f.audience_roles, ...(handbook ? { handbook } : {}) }));
      fd.append('required', f.required ? 'true' : 'false');
      if (f.id) fd.append('is_active', f.is_active ? 'true' : 'false');
      if (file) fd.append('file', file);
      const res = await fetch(f.id ? `${P}/sop/${f.id}` : `${P}/sop`, { method: f.id ? 'PUT' : 'POST', headers: { Authorization: 'Bearer ' + token }, body: fd });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || res.statusText);
      const sopId = f.id || data.id;
      if (!f.id && sopId) set('id', sopId);
      const hadImages = Object.values(stagedImages).some(list => list.length);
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
      // a new SOP is published as revision 1 on creation; its step images arrive just after → one more (minor) revision
      if (!f.id && hadImages) await api(`${P}/sop/${sopId}/publish`, { method: 'POST', token, body: { change_class: 'minor', note: '补上步骤图片' } });
      if (f.id && publish && f.unpublished) {
        // a template's first publish is always a full (major) revision: everyone concerned acknowledges it
        await api(`${P}/sop/${sopId}/publish`, { method: 'POST', token, body: { change_class: 'major', note: pub.note.trim() || '质量负责人审核后首次发布' } });
        showToast(f.is_active ? '已发布第 1 版：员工现在能看到；在「版本与绑定」里挂到工作包或作业类型后，派工才检查确认' : '已发布第 1 版，但 SOP 还是停用状态：员工看不到，需要时打开「启用并发布」');
      } else if (f.id && publish) {
        const rev = await api(`${P}/sop/${sopId}/publish`, { method: 'POST', token, body: { change_class: pub.change_class, note: pub.note.trim() || null } });
        showToast(`已发布第 ${rev.revision_no} 版${pub.change_class === 'minor' ? '（已有的确认继续有效）' : '：相关人员要重新确认，确认前派不了绑定的作业'}`);
      } else if (f.id) {
        showToast(f.unpublished ? '模板草稿已保存；还没发布，员工看不到' : '草稿已保存；员工仍看到当前版本，发布后才生效');
      } else {
        showToast('SOP 已发布（第 1 版），已推送到所选岗位');
      }
      onSaved();
    } catch (e) { showToast(e.message, 'err'); }
    setBusy(false);
  };

  const labels = ['基本信息', '作业步骤', '发布岗位', '预览确认'];
  return <div className="mz-drawer-bg" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
    <div className="mz-drawer" style={{ width: 720 }}>
      <div className="mz-drawer-h"><div><div style={{ fontSize: 15, fontWeight: 600 }}>{f.unpublished ? '审核模板 · 还没有发布（员工看不到）' : f.id ? `编辑草稿 · 当前发布第 ${f.revision?.revision_no ?? '—'} 版` : 'SOP 创建向导'}</div>
        <div className="mz-muted">第 {step + 1} 步 / 4 · {labels[step]}</div></div><button className="mz-link" style={{ fontSize: 18 }} onClick={onClose}>×</button></div>
      <div className="mz-drawer-b">
        <div className="mz-seg">{labels.map((x, i) => <button key={x} className={step === i ? 'on' : ''} onClick={() => setStep(i)}>{i + 1}. {x}</button>)}</div>
        {step === 0 && <>
          <div className="mz-field"><label>SOP 名称 *</label><input className="mz-input" value={f.title} onChange={e => set('title', e.target.value)} placeholder="例如：入库收货与异常登记" /></div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
            <div className="mz-field"><label>类别</label><select className="mz-select" value={f.category} onChange={e => set('category', e.target.value)}>{Object.entries(CAT).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></div>
            <div className="mz-field"><label>语言</label><select className="mz-select" value={f.language} onChange={e => set('language', e.target.value)}>{Object.entries(LANG).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></div>
            <div className="mz-field"><label>适用仓库（留空表示所有仓库）</label><input className="mz-input" value={f.warehouse_code} onChange={e => set('warehouse_code', e.target.value.toUpperCase())} /></div>
            <div className="mz-field"><label>SOP 代码（可选，如 SOP-RET-01；版本号由系统自动递增）</label><input className="mz-input" value={f.code || ''} onChange={e => set('code', e.target.value.toUpperCase())} placeholder={f.id ? `SOP-${f.id}` : '自动'} /></div>
          </div>
          <div className="mz-field"><label>用途与适用场景</label><input className="mz-input" value={f.description} onChange={e => set('description', e.target.value)} placeholder="谁在什么情况下使用这份 SOP" /></div>
          <div className="mz-field"><label>目的、前置条件或补充说明</label><textarea className="mz-input" style={{ height: 100, padding: 10 }} value={f.intro} onChange={e => set('intro', e.target.value)} /></div>
        </>}
        {step === 1 && f.handbook && <HandbookDraft chapter={f.handbook} text={f.handbookText} onText={v => set('handbookText', v)} />}
        {step === 1 && <>
          <div className="mz-hint">{f.handbook ? '下面的步骤是教材里的现场要点，派工和仓库系统读的是这些步骤；员工看到的是上面的教材。' : ''}按现场实际执行顺序填写。每步需有明确动作；检查点和完成凭证可选。</div>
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
          {f.unpublished && <div className="mz-card" style={{ display: 'grid', gap: 8, borderColor: 'var(--og)' }}>
            <b>审核后发布第 1 版</b>
            <div className="mz-muted">这是系统模板（建议值）。请按客户的要求核对每一步、检查点和凭证，改好后点「保存并发布」：发布后员工才看得到，第 1 版按大改处理，相关人员都要确认。挂到工作包或作业类型（「版本与绑定」）之后，派工才检查确认。</div>
            <input className="mz-input" placeholder="发布说明（可选，例如：按客户 X 的等级标准改了第 3 步）" value={pub.note} onChange={e => setPub({ ...pub, note: e.target.value })} />
            <div className="mz-muted">只点「只保存草稿」：还是模板，员工看不到。</div>
          </div>}
          {f.id && !f.unpublished && <div className="mz-card" style={{ display: 'grid', gap: 8, borderColor: 'var(--og)' }}>
            <b>{`发布新版本（当前第 ${f.revision?.revision_no ?? '—'} 版不会被改动，发布后是第 ${(f.revision?.revision_no || 0) + 1} 版）`}</b>
            {Object.entries(CLASS).map(([k, [label, help]]) => <label key={k} style={{ display: 'flex', gap: 8, alignItems: 'baseline' }}>
              <input type="radio" name="sop-change-class" checked={pub.change_class === k} onChange={() => setPub({ ...pub, change_class: k })} />
              <span><b>{label}</b> <span className="mz-muted">{help}</span></span></label>)}
            <input className="mz-input" placeholder={pub.change_class === 'minor' ? '改了什么（可选）' : '改了什么 *（员工重新确认时会看到）'} value={pub.note} onChange={e => setPub({ ...pub, note: e.target.value })} />
            <div className="mz-muted">只点「保存草稿」：员工继续看到当前版本，派工也按当前版本检查。</div>
          </div>}
          <h3 style={{ margin: 0 }}>{f.title || '未命名 SOP'}{f.code ? ` · ${f.code}` : ''}</h3><div>{CAT[f.category]} · {LANG[f.language]} · {f.warehouse_code || '所有仓库'}</div>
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
        {f.id && <button className="mz-btn" disabled={busy} onClick={() => save(false)}>只保存草稿</button>}
        {step < 3 ? <button className="mz-btn mz-btn-p" onClick={next}>下一步</button>
          : <button className="mz-btn mz-btn-p" disabled={busy} onClick={() => save(true)}>{busy ? '发布中…' : f.id && !f.unpublished ? '保存并发布新版本' : '保存并发布'}</button>}
      </div>
    </div>
  </div>;
}

/** 版本与绑定：不可修改的发布版本（编号、哈希、改版类别、谁发布、多少人确认）+ 绑定到工作包 / 作业类型（派工时检查确认）。 */
function RevisionsDrawer({ sop, token, onClose, onChanged }) {
  const showToast = useToast();
  const [d, setD] = useState(null);
  const [opts, setOpts] = useState(null);
  const [view, setView] = useState(null);
  const [b, setB] = useState({ work_package_id: '', operation_type_id: '' });
  const load = () => api(`${P}/sop/${sop.id}/revisions`, { token }).then(setD).catch(e => showToast(e.message, 'err'));
  useEffect(() => { load(); api(`${SK}/options`, { token }).then(setOpts).catch(() => {}); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const addBinding = async () => {
    if (!b.work_package_id && !b.operation_type_id) return showToast('选工作包或作业类型（两个都选 = 只对这个工作包里的这类作业）', 'err');
    try {
      await api(`${P}/sop/${sop.id}/bindings`, { method: 'POST', token, body: { work_package_id: b.work_package_id ? Number(b.work_package_id) : null, operation_type_id: b.operation_type_id ? Number(b.operation_type_id) : null } });
      showToast('已绑定：派到这类活的人必须先确认这份 SOP'); setB({ work_package_id: '', operation_type_id: '' }); load(); onChanged();
    } catch (e) { showToast(e.message, 'err'); }
  };
  const removeBinding = async (x) => {
    if (!window.confirm(`解除绑定 ${x.package_no || '所有工作包'} / ${x.operation_name || '所有作业类型'}？`)) return;
    try { await api(`${P}/sop/${sop.id}/bindings/${x.id}`, { method: 'DELETE', token }); load(); onChanged(); } catch (e) { showToast(e.message, 'err'); }
  };
  const openRevision = async (r) => { try { setView(await api(`${P}/sop/${sop.id}/revisions/${r.id}`, { token })); } catch (e) { showToast(e.message, 'err'); } };
  const copy = (text) => { try { navigator.clipboard.writeText(text); showToast('已复制哈希'); } catch { /* clipboard blocked */ } };
  return <div className="mz-drawer-bg" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
    <div className="mz-drawer" style={{ width: 760 }}>
      <div className="mz-drawer-h"><div><div style={{ fontSize: 15, fontWeight: 600 }}>版本与绑定 · {d?.sop_code || sop.title}</div>
        <div className="mz-muted" style={{ marginTop: 2 }}>发布的版本永远不改；作业任务和工单冻结的是版本编号和哈希。{d?.draft_dirty && <span style={{ color: 'var(--og)' }}> 草稿有未发布的修改。</span>}</div></div>
        <button className="mz-link" style={{ fontSize: 18 }} onClick={onClose}>×</button></div>
      <div className="mz-drawer-b">
        {!d ? <Loading /> : <>
          <section className="mz-card" style={{ display: 'grid', gap: 8 }}>
            <b>绑定（派工检查）</b>
            <div className="mz-muted">{`绑定后，派到这个工作包 / 这类作业的人必须确认过第 ${d.ack_revision_no ?? '—'} 版或之后的版本，否则系统拒绝派工；没有系统账号的工人由组长录入纸面签字。`}</div>
            {d.bindings.length === 0 && <div className="mz-empty">还没有绑定：这份 SOP 现在只是学习资料，派工不检查。</div>}
            {d.bindings.map(x => <div key={x.id} className="mz-row"><div className="mz-grow">
              {x.package_no ? `${x.package_no} ${x.package_name}（${x.warehouse_code} · ${MODEL[x.delivery_model] || x.delivery_model}）` : '所有工作包'} / {x.operation_name ? `${x.operation_code} ${x.operation_name}` : '所有作业类型'}</div>
              <button className="mz-btn mz-btn-s" onClick={() => removeBinding(x)}>解除</button></div>)}
            {opts && <div className="mz-actions" style={{ flexWrap: 'wrap' }}>
              <select className="mz-select" value={b.work_package_id} onChange={e => setB({ ...b, work_package_id: e.target.value })}>
                <option value="">（任何工作包）</option>{opts.work_packages.map(p => <option key={p.id} value={p.id}>{p.package_no} {p.name} · {MODEL[p.delivery_model] || p.delivery_model}</option>)}</select>
              <select className="mz-select" value={b.operation_type_id} onChange={e => setB({ ...b, operation_type_id: e.target.value })}>
                <option value="">（任何作业类型）</option>{opts.operation_types.map(o => <option key={o.id} value={o.id}>{o.code} {o.name}</option>)}</select>
              <button className="mz-btn mz-btn-p" onClick={addBinding}>绑定</button>
            </div>}
          </section>
          <section className="mz-card" style={{ display: 'grid', gap: 0 }}>
            <b style={{ marginBottom: 6 }}>发布历史</b>
            {d.revisions.length === 0 && <div className="mz-empty">还没有发布的版本：员工看不到这份 SOP，也不能绑定。先点「审核模板」改好并发布。</div>}
            {d.revisions.map(r => <div key={r.id} className="mz-row" style={{ flexWrap: 'wrap', alignItems: 'baseline' }}>
              <div className="mz-grow"><b>{`第 ${r.revision_no} 版`}</b>{r.version_label !== String(r.revision_no) && <span className="mz-muted">（{r.version_label}）</span>}
                {' '}<span className="mz-tag">{CLASS[r.change_class]?.[0] || r.change_class}</span>{r.is_current && <span className="mz-tag" style={{ color: 'var(--gn)' }}>当前</span>}
                <div className="mz-muted">{r.published_by} · {String(r.published_at).slice(0, 16).replace('T', ' ')}{r.change_note ? ` · ${r.change_note}` : ''}</div>
                <div className="mz-muted mz-num" title={r.content_sha256} style={{ cursor: 'copy' }} onClick={() => copy(r.content_sha256)}>SHA-256 {r.content_sha256}</div></div>
              <span className="mz-muted">{r.ack_count} 人确认</span>
              {r.file && <button className="mz-link" onClick={() => openFile(`${P}/sop/${sop.id}/file?revision_id=${r.id}`, token).catch(e => showToast(e.message, 'err'))}>附件</button>}
              <button className="mz-btn mz-btn-s" onClick={() => openRevision(r)}>查看内容</button>
            </div>)}
          </section>
          {view && <section className="mz-card" style={{ display: 'grid', gap: 6 }}>
            <div className="mz-actions"><b>{`第 ${view.revision_no} 版内容（只读）`}</b><span className="mz-grow" /><button className="mz-link" onClick={() => setView(null)}>收起</button></div>
            <div style={{ fontWeight: 600 }}>{view.title}</div>
            {view.description && <div className="mz-muted">{view.description}</div>}
            {(() => { const body = decode(view.content); return <>
              {body.intro && <div style={{ whiteSpace: 'pre-wrap' }}>{body.intro}</div>}
              {(body.steps || []).map((s, i) => <div key={s.key || i}><b>{i + 1}. {s.title}</b><div style={{ whiteSpace: 'pre-wrap' }}>{s.instruction}</div>
                {s.check && <div className="mz-muted">检查：{s.check}</div>}{s.evidence && <div className="mz-muted">凭证：{s.evidence}</div>}</div>)}
            </>; })()}
            {view.media?.length > 0 && <div className="mz-muted">图片 {view.media.length} 张（随版本保存）</div>}
          </section>}
        </>}
      </div>
    </div>
  </div>;
}

/** 确认情况：相关人员是否确认了有效的版本；没有系统账号（或安全指导要书面签字）的，由组长上传签字页。 */
function AckStatusDrawer({ sop, token, onClose, onChanged }) {
  const showToast = useToast();
  const [d, setD] = useState(null);
  const [q, setQ] = useState('');
  const [busy, setBusy] = useState(null);
  const load = () => api(`${P}/sop/${sop.id}/ack-status`, { token }).then(setD).catch(e => showToast(e.message, 'err'));
  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const paper = async (person, file) => {
    if (!file) return;
    setBusy(person.employee_id);
    try {
      const fd = new FormData();
      fd.append('employee_id', String(person.employee_id));
      fd.append('file', file);
      await postForm(`${P}/sop/${sop.id}/paper-ack`, fd, token);
      showToast(`${person.name} 的纸面签字已录入`); load(); onChanged();
    } catch (e) { showToast(e.message, 'err'); }
    setBusy(null);
  };
  const rows = (d?.people || []).filter(p => !q || (p.name + p.emp_no).toLowerCase().includes(q.toLowerCase()));
  const open = (d?.people || []).filter(p => !p.acked).length;
  return <div className="mz-drawer-bg" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
    <div className="mz-drawer" style={{ width: 640 }}>
      <div className="mz-drawer-h"><div><div style={{ fontSize: 15, fontWeight: 600 }}>确认情况 · {sop.title}</div>
        <div className="mz-muted" style={{ marginTop: 2 }}>{d ? `当前第 ${d.revision?.revision_no} 版，第 ${d.ack_revision_no} 版起的确认有效 · ${open} 人未确认` : '…'}</div></div>
        <button className="mz-link" style={{ fontSize: 18 }} onClick={onClose}>×</button></div>
      <div className="mz-drawer-b" style={{ gap: 0 }}>
        <div className="mz-hint" style={{ marginBottom: 8 }}>有账号的员工自己在「SOP 库」点「我已阅读并理解」。没有账号的：打印 SOP，班前讲解后让员工签字，拍照或扫描签字页，在这里点「上传签字页」。</div>
        <input className="mz-input" placeholder="搜索姓名 / 工号" value={q} onChange={e => setQ(e.target.value)} style={{ marginBottom: 8 }} />
        {!d ? <Loading /> : rows.length === 0 ? <div className="mz-empty">你的范围内没有相关人员。</div> : rows.map(p => <div key={p.employee_id} className="mz-row">
          <div className="mz-grow">{p.name} <span className="mz-muted">{p.emp_no}{!p.has_account && ' · 无账号'}</span></div>
          {p.acked ? <span style={{ color: 'var(--gn)', fontSize: 12 }}>✓ 第 {p.acked_revision_no} 版{p.last_method === 'paper' ? '（纸面）' : ''}</span>
            : <span style={{ color: 'var(--og)', fontSize: 12 }}>{p.acked_revision_no ? `只确认过第 ${p.acked_revision_no} 版` : '未确认'}</span>}
          {!p.acked && <label className="mz-btn mz-btn-s" style={{ cursor: 'pointer' }}>{busy === p.employee_id ? '上传中…' : '上传签字页'}
            <input type="file" accept="image/*,application/pdf" hidden onChange={e => paper(p, e.target.files[0])} /></label>}
        </div>)}
      </div>
    </div>
  </div>;
}
