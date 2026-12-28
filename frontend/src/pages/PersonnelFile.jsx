import PersonnelCorrections from '../components/PersonnelCorrections.jsx';
import { currentLanguage } from '../i18n/locale.js';
import { uiText } from '../i18n/uiText.js';
import { useContext, useState, useEffect, useRef } from 'react';
import { PageTabsControl, useTabTitle } from '../context/PageTabContext.jsx';
import { useParams, useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { initials } from './admin/shared.js';
import { canApprove, hasPermission } from '../services/permissions.js';
import Flow from '../components/Flow.jsx';
import MailHistory from '../components/MailHistory.jsx';
import { AusbildungFields } from '../components/AusbildungFields.jsx';
import FirstAttendanceCases, { canReadCases } from '../components/FirstAttendanceCases.jsx';
import { useLang } from '../context/LangContext.jsx';
import PositionSelect from '../components/PositionSelect.jsx';

const P = '/api/v1/personnel';
const today = () => new Date().toISOString().slice(0, 10);
const plusDays = (d, n) => new Date(new Date(d).getTime() + n * 864e5).toISOString().slice(0, 10);

export const DOC_CAT = {
  id_doc: '身份证件', work_permit: '居留/工作许可', application: '求职材料', contract: '劳动合同', amendment: '合同补充协议',
  salary: '薪资', performance: '绩效', leave: '请假/病假证明', warning: 'Abmahnung', termination: '离职/解约',
  certificate: '证明/资质', training: '培训', other: '其他',
};
const EVENT = {
  hired: ['入职', 'var(--gn)'], contract: ['合同', 'var(--ac)'], amendment: ['合同修订', 'var(--ac)'],
  salary: ['调薪', 'var(--gn)'], performance: ['绩效', 'var(--pp)'], warning: ['警告', 'var(--rd)'],
  leave: ['请假', 'var(--og)'], termination: ['离职', 'var(--rd)'], document: ['文件', 'var(--tx3)'], note: ['备注', 'var(--tx3)'],
};
const LEAVE = { urlaub: '年假 Urlaub', krank: '病假 Krank', kind_krank: '子女病假', unbezahlt: '无薪假', sonderurlaub: '特别假', elternzeit: '育儿假', sonstiges: '其他' };
const CONTRACT = { befristet: '定期 befristet', unbefristet: '无固定期 unbefristet', minijob: 'Minijob', werkstudent: 'Werkstudent', aushilfe: '临时工 Aushilfe', kurzfristig: '短期用工框架 kurzfristig', ausbildung: '培训合同 Ausbildung（学徒）' };
const CONTRACT_STATUS = { draft: '草稿', active: '生效中', amended: '已修订', ended: '已结束', cancelled: '已作废' };
const TERM = { ordentlich: '普通解雇', fristlos: '即时解雇', aufhebung: '协议解除', befristung_ende: '合同到期', eigenkuendigung: '员工辞职', probezeit: '试用期解除' };
const LEAVE_STATUS = { pending: '待审批', requested: '待审批', approved: '已批准', rejected: '已拒绝' };
// action → template code offered after submit
const ACTION_TEMPLATE = { contract: 'AV_BEFRISTET', salary: 'AENDERUNG_LOHN', warning: 'ABMAHNUNG', termination: 'KUENDIGUNG_ORDENTLICH' };

const deDate = (v) => (v ? v.split('-').reverse().join('.') : '');
const deNum = (v) => (v === '' || v == null ? '' : Number(v).toFixed(2).replace('.', ','));
// Values the action form already knows → pre-filled into the template form
function prefillFor(kind, f, emp) {
  if (kind === 'salary') return { neuer_stundenlohn: deNum(f.new_rate), gueltig_ab: deDate(f.effective_date), bisheriger_stundenlohn: deNum(emp.hourly_rate) };
  if (kind === 'warning') return { vorfall_datum: deDate(f.incident_date), sachverhalt: f.description || f.reason, verletzte_pflicht: f.reason };
  if (kind === 'termination') return { beendigungsdatum: deDate(f.last_day) };
  return {};
}
const sizeLabel = (b) => (b > 1048576 ? `${(b / 1048576).toFixed(1)} MB` : `${Math.ceil(b / 1024)} KB`);

async function fetchBlob(path, token, opts = {}) {
  const res = await fetch(path, { ...opts, headers: { ...(token ? { Authorization: 'Bearer ' + token } : {}), 'Accept-Language': currentLanguage(), ...(opts.headers || {}) } });
  if (!res.ok) {
    const e = await res.json().catch(() => ({}));
    throw new Error(uiText(typeof e.detail === 'string' ? e.detail : e.detail?.message || res.statusText));
  }
  return res.blob();
}
export async function openFile(path, token) {
  const w = window.open('', '_blank');
  try {
    const blob = await fetchBlob(path + (path.includes('?') ? '&' : '?') + 'inline=true', token);
    const url = URL.createObjectURL(blob);
    if (w) w.location = url; else window.location = url;
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  } catch (e) { if (w) w.close(); throw e; }
}
export async function saveFile(path, token, filename, opts) {
  const blob = await fetchBlob(path, token, opts);
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url; a.download = filename; a.click();
  URL.revokeObjectURL(url);
}
export async function uploadDoc(token, empId, file, fields) {
  const fd = new FormData();
  fd.append('file', file);
  Object.entries(fields).forEach(([k, v]) => { if (v !== undefined && v !== null && v !== '') fd.append(k, v); });
  const res = await fetch(`${P}/employees/${empId}/documents`, { method: 'POST', headers: { Authorization: 'Bearer ' + token }, body: fd });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || res.statusText);
  return data;
}

async function uploadApprovalAttachment(token, approvalId, file, fields) {
  const fd = new FormData();
  fd.append('file', file);
  Object.entries(fields).forEach(([k, v]) => { if (v !== undefined && v !== null && v !== '') fd.append(k, v); });
  const res = await fetch(`${P}/approvals/${approvalId}/attachments`, { method: 'POST', headers: { Authorization: 'Bearer ' + token }, body: fd });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || res.statusText);
  return data;
}

// Employee lifecycle as a flowchart: 建档 → 合同 → 入职 → 在职 → 离职.
function lifecycle(e, d, left, setTab) {
  const today = new Date().toISOString().slice(0, 10);
  const hasContract = d.contracts.length > 0, joined = !!e.join_date && e.join_date <= today;
  const active = e.status === 'active' && !left;
  return [
    { label: '建档', state: 'done', sub: e.emp_no },
    // 断点: someone working without a contract, or an active record without a join date.
    hasContract ? { label: '签合同', state: 'done', sub: `${d.contracts.length} 份`, onClick: () => setTab('contracts') }
      : { label: '签合同', state: active ? 'bad' : 'cur', sub: active ? '在岗但无合同' : '待签订', onClick: () => setTab('contracts') },
    joined ? { label: '入职', state: 'done', sub: e.join_date, onClick: () => setTab('timeline') }
      : { label: '入职', state: active ? 'bad' : hasContract ? 'cur' : 'todo', sub: e.join_date || '入职日期未填', tag: active && !e.join_date ? '缺资料' : undefined, onClick: () => setTab('basic') },
    { label: '在职', state: left ? 'done' : active ? 'cur' : 'todo', sub: d.active_contract ? `合同至 ${d.active_contract.end_date || '无固定期限'}` : '', onClick: () => setTab('leaves') },
    { label: '离职', state: left ? 'done' : 'todo', sub: e.leave_date || '', onClick: () => setTab('timeline') },
  ];
}

export default function PersonnelFile({ token, user }) {
  const { ui } = useLang();
  const { id } = useParams();
  const navigate = useNavigate();
  const showToast = useToast();
  const [d, setD] = useState(null);
  const [err, setErr] = useState('');
  const [tab, setTab] = useState(() => new URLSearchParams(window.location.search).get('tab') || 'timeline');
  const [action, setAction] = useState(null);    // {kind, ...}
  const [gen, setGen] = useState(null);          // {templateCode?, eventId?, contractId?}
  const [templates, setTemplates] = useState([]);
  const [changes, setChanges] = useState([]);
  const [approvals, setApprovals] = useState([]);
  const [entities, setEntities] = useState([]);   // group companies: the employer (Arbeitgeber) of each contract
  const tabs = useContext(PageTabsControl);
  useTabTitle(d?.employee?.name);
  const canRead = hasPermission(user, 'personnel.read');
  const canWrite = hasPermission(user, 'employees.write');
  const canRequest = hasPermission(user, 'personnel.request');
  const canApproveAny = ['leave', 'salary', 'termination'].some(type => canApprove(user, type));
  const canSeeApprovals = canRequest || canApproveAny;

  const load = () => api(`${P}/employees/${id}`, { token }).then(setD).catch(e => setErr(e.message));
  const loadApprovals = () => {
    if (!canSeeApprovals) return setApprovals([]);
    return api(`${P}/approvals?employee_id=${id}&status=pending`, { token }).then(setApprovals).catch(() => {});
  };
  useEffect(() => {
    load();
    api(`${P}/templates`, { token }).then(setTemplates).catch(() => {});
    api(`${P}/changes?employee_id=${id}`, { token }).then(setChanges).catch(() => {});
    api('/api/v1/group/entities', { token }).then(setEntities).catch(() => setEntities([]));
    loadApprovals();
  }, [id]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!canRead) return <div className="mz-empty">您没有查看人事档案的权限</div>;
  if (err) return <div className="mz-empty">{err}</div>;
  if (!d) return <Loading />;

  const e = d.employee;
  const ac = d.active_contract;
  const ls = d.leave_summary;
  const left = e.status !== 'active';

  const after = async (kind, res, file, useTemplate, prefill) => {
    if (file) {
      try {
        if (res.approval_id) await uploadApprovalAttachment(token, res.approval_id, file, { category: fileCategory(kind), title: file.name });
        else await uploadDoc(token, e.id, file, { category: fileCategory(kind), title: file.name, event_id: res.event_id });
      }
      catch (x) { showToast('记录已保存，但附件上传失败：' + x.message, 'err'); }
    }
    setAction(null);
    await load();
    const training = kind === 'contract' && res.contract_type === 'ausbildung';  // Berufsausbildungsvertrag Muster, values from the contract
    if (useTemplate && !res.approval_id && ACTION_TEMPLATE[kind]) setGen({ templateCode: training ? 'AV_AUSBILDUNG' : ACTION_TEMPLATE[kind], eventId: res.event_id, contractId: kind === 'contract' ? res.id : undefined, values: training ? res.template_values : prefill });
  };

  return (
    <div className="mz">
      <div className="mz-head" style={{ alignItems: 'center' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 14 }}>
          <button className="mz-btn mz-btn-s" onClick={() => (tabs.enabled ? tabs.closeActive('/employees') : navigate('/employees'))}>← 花名册</button>
          <div className="mz-av" style={{ width: 44, height: 44, fontSize: 16, background: left ? 'var(--tx3)' : 'var(--ac)' }}>{initials(e.name)}</div>
          <div>
            <div style={{ fontSize: 18, fontWeight: 600 }}>{e.name} <span className="mz-muted" style={{ fontSize: 12, fontWeight: 400 }}>{e.emp_no}</span></div>
            <div className="mz-sub" style={{ marginTop: 2 }}>
              <span className="mz-tag"><span className="mz-dot" style={{ background: left ? 'var(--tx3)' : 'var(--gn)' }} />{left ? '已离职' : '在职'}</span>
              {' · '}{e.position || '—'} · {e.primary_warehouse || '—'} · {e.grade} · €{e.hourly_rate ?? '—'}/h
              {entities.length > 0 && <span title="今天在用的劳动合同的雇主公司（换公司：签一份新的劳动合同）">{' · 雇主 '}{entityName(entities, e.entity_id)}</span>}
              {e.join_date && ` · 入职 ${e.join_date}`}{e.leave_date && ` · 离职 ${e.leave_date}`}
            </div>
          </div>
        </div>
        <div className="mz-actions">
          {canWrite && <button className="mz-btn" onClick={() => setAction({ kind: 'upload' })}>上传文件</button>}
          <button className="mz-btn mz-btn-p" onClick={() => setGen({})}>生成文书</button>
        </div>
      </div>

      <div className="mz-card" style={{ padding: '12px 12px 6px' }}>
        <Flow steps={lifecycle(e, d, left, setTab)} />
      </div>

      <div className="mz-card" style={{ padding: 12 }}>
        <div className="mz-actions" style={{ gap: 6 }}>
          {[
            ['contract', '签订合同', canWrite], ['salary', '调薪', canRequest], ['performance', '绩效评估', canWrite],
            ['leave', '请假', canRequest], ['warning', 'Abmahnung', canWrite], ['note', '备注', canWrite], ['termination', '离职', canRequest],
          ].filter(([, , allowed]) => allowed).map(([k, l]) => (
            <button key={k} className={`mz-btn mz-btn-s ${k === 'termination' || k === 'warning' ? 'mz-btn-d' : ''}`} disabled={left && k !== 'note'} onClick={() => setAction({ kind: k })}>{l}</button>
          ))}
        </div>
      </div>

      {canWrite && ['hr','admin'].includes(user.role) && String(e.id) === String(id) &&
        <PersonnelCorrections key={user.id+':'+id} employeeId={e.id} token={token} user={user}
          onChanged={() => { load(); loadApprovals(); }} />}

      <div className="mz-grid mz-g4">
        <Stat label="当前合同" value={ac ? (CONTRACT[ac.contract_type] || ac.contract_type).split(' ')[0] : '无'} note={ac ? `${ac.start_date} → ${ac.end_date || '无固定期限'}` : '尚未签订生效合同'} warn={!ac && !left} />
        <Stat label="年假（今年）" value={`${ls.vacation_used} / ${ls.vacation_entitlement ?? '—'}`} note="已用 / 合同年假天数" />
        {ls.sick_days == null && ls.absence_days != null
          ? <Stat label="缺勤（今年）" value={`${ls.absence_days} 天`} note="已登记的缺勤工作日（原因只有 HR 可见）" />
          : <Stat label="病假（今年）" value={`${ls.sick_days} 天`} note="已批准的病假工作日" />}
        <Stat label="本月作业效率" value={d.performance_month?.efficiency != null ? `${d.performance_month.efficiency}%` : '—'} note={d.performance_month ? `综合 ${d.performance_month.score ?? '—'} · ${d.performance_month.grade}` : '本月暂无作业记录'} />
      </div>

      <div className="mz-card">
        <div className="tb" style={{ marginBottom: 16 }}>
          {[['timeline', `时间线 ${d.events.length}`], ['approvals', `待审批 ${approvals.length}`], ['changes', `变更汇总 ${changes.length}`], ['contracts', `合同 ${d.contracts.length}`], ['documents', `档案文件 ${d.documents.length}`], ['leaves', `请假 ${d.leaves.length}`], ['basic', '个人信息'], ...(canReadCases(user) ? [['first_attendance', ui('首次未到岗案件')]] : []), ...(['admin', 'hr'].includes(user?.role) ? [['mail', '邮件往来']] : [])].map(([k, l]) => (
            <button key={k} className={`tbn ${tab === k ? 'on' : ''}`} onClick={() => setTab(k)}>{l}</button>
          ))}
        </div>
        {tab === 'timeline' && <Timeline events={d.events} docs={d.documents} token={token} />}
        {tab === 'approvals' && <Approvals approvals={approvals} token={token} user={user} onChange={() => { load(); loadApprovals(); }} />}
        {tab === 'changes' && <ChangeSummary changes={changes} employeeId={id} token={token} />}
        {tab === 'contracts' && <Contracts contracts={d.contracts} entities={entities} canWrite={canWrite} onAmend={c => setAction({ kind: 'amend', contract: c })} onGenerate={c => setGen({ templateCode: c.contract_type === 'ausbildung' ? 'AV_AUSBILDUNG' : 'AV_BEFRISTET', contractId: c.id })} />}
        {tab === 'documents' && <Documents docs={d.documents} token={token} canWrite={canWrite} onChange={load} />}
        {tab === 'leaves' && <Leaves leaves={d.leaves} token={token} onChange={load} />}
        {tab === 'basic' && <Basic emp={e} token={token} canWrite={canWrite} onSaved={load} />}
        {tab === 'first_attendance' && canReadCases(user) && String(e.id) === String(id) && <FirstAttendanceCases key={`${id}:${user?.username || user?.id || ''}`} employeeId={e.id} token={token} user={user} contracts={d.contracts} documents={d.documents} />}
        {tab === 'mail' && ['admin', 'hr'].includes(user?.role) && <MailHistory token={token} type="employee" id={e.id} name={e.name} email={e.email} address={e.address} label={`${e.name} ${e.emp_no}`} />}
      </div>

      {action && <ActionDrawer action={action} emp={e} contract={ac} entities={entities} token={token} onClose={() => setAction(null)} onDone={after} />}
      {gen && <GenerateDrawer init={gen} emp={e} templates={templates} token={token} canWrite={canWrite} onClose={() => setGen(null)} onSaved={() => { setGen(null); load(); }} />}
    </div>
  );
}

function ChangeSummary({ changes, employeeId, token }) {
  const download = (format) => saveFile(`${P}/changes/export?employee_id=${employeeId}&format=${format}`, token, `employee_changes.${format}`);
  return <div>
    <div className="mz-actions" style={{ marginBottom: 12 }}>
      <button className="mz-btn" onClick={() => download('xlsx')}>下载 Excel</button>
      <button className="mz-btn" onClick={() => download('pdf')}>下载 PDF</button>
    </div>
    {!changes.length ? <div className="mz-empty">暂无人员变更</div> : <div className="mz-scroll"><table className="mz-table">
      <thead><tr><th>日期</th><th>类别</th><th>审批状态</th><th>变更内容</th><th>操作人</th></tr></thead>
      <tbody>{changes.map(c => <tr key={c.id}><td>{c.date}</td><td>{EVENT[c.type]?.[0] || c.type}</td><td>{c.approval_status || '—'}</td><td>{c.title}</td><td>{c.created_by || '—'}</td></tr>)}</tbody>
    </table></div>}
  </div>;
}

function Approvals({ approvals, token, user, onChange }) {
  const showToast = useToast();
  const decide = async (a, status) => {
    const note = window.prompt(status === 'approved' ? '审批意见（可选）' : '驳回原因（必填）');
    if (note == null || (status === 'rejected' && !note.trim())) return;
    const body = { status, note };
    if (status === 'approved' && a.approval_type === 'salary') {
      const requested = a.payload?.effective_date || '';
      const eff = window.prompt('生效日期（YYYY-MM-DD）。可修改；未来日期将在当天自动生效', requested);
      if (eff == null) return;
      if (eff && eff !== requested) body.effective_date = eff;
    }
    try {
      const r = await api(`${P}/approvals/${a.id}/decision`, { method: 'POST', token, body });
      showToast(status === 'rejected' ? '已驳回' : r.status === 'scheduled' ? `已批准，将于 ${r.payload?.effective_date} 生效` : '已批准并执行'); onChange();
    }
    catch (e) { showToast(e.message, 'err'); }
  };
  if (!approvals.length) return <div className="mz-empty">没有待审批申请，或您没有审批权限。</div>;
  return <div className="mz-scroll"><table className="mz-table"><thead><tr><th>类型</th><th>申请人</th><th>申请时间</th><th>内容</th><th /></tr></thead><tbody>
    {approvals.map(a => <tr key={a.id}><td>{a.approval_type}</td><td>{a.requested_by}</td><td>{a.requested_at?.slice(0, 16)}</td><td>{a.approval_type === 'salary' && <div>€{a.payload?.new_rate}/h · 申请生效 {a.payload?.effective_date}</div>}<div>{a.payload?.reason || a.payload?.notes || '—'}</div>
      {a.attachments?.map(file => <button key={file.id} className="mz-link" style={{ color: 'var(--ac2)', marginTop: 4 }}
        onClick={() => openFile(`${P}/approvals/${a.id}/attachments/${file.id}/file`, token).catch(e => showToast(e.message, 'err'))}>📎 {file.title}</button>)}</td>
      {/* people-6: the server says whether this account may decide (managers: ordinary leave only; never one's own request) */}
      <td>{a.can_decide ? <><button className="mz-btn mz-btn-s" onClick={() => decide(a, 'approved')}>批准</button><button className="mz-btn mz-btn-d mz-btn-s" onClick={() => decide(a, 'rejected')}>驳回</button></>
        : <span className="tm" style={{ fontSize: 11 }}>{a.requested_by === (user?.display_name || user?.username) ? '本人提交，由他人审批' : 'HR 审批'}</span>}</td></tr>)}
  </tbody></table></div>;
}

function fileCategory(kind) {
  return { contract: 'contract', amend: 'amendment', salary: 'salary', performance: 'performance', leave: 'leave', warning: 'warning', termination: 'termination' }[kind] || 'other';
}

function Stat({ label, value, note, warn }) {
  return (
    <div className="mz-card">
      <div className="mz-kpi-l">{label}</div>
      <div className="mz-kpi-v" style={{ fontSize: 22, ...(warn ? { color: 'var(--og)' } : {}) }}>{value}</div>
      <div className="mz-kpi-n">{note}</div>
    </div>
  );
}

function Timeline({ events, docs, token }) {
  const showToast = useToast();
  const docById = Object.fromEntries(docs.map(x => [x.id, x]));
  if (!events.length) return <div className="mz-empty">暂无记录</div>;
  return (
    <div>
      {events.map(ev => {
        const [label, color] = EVENT[ev.event_type] || [ev.event_type, 'var(--tx3)'];
        const det = ev.details || {};
        const lines = [];
        if (det.reason) lines.push(`原因：${det.reason}`);
        if (det.summary) lines.push(det.summary);
        if (det.text) lines.push(det.text);
        if (det.description) lines.push(det.description);
        if (det.ops?.efficiency != null) lines.push(`作业效率 ${det.ops.efficiency}% · 质量 ${det.ops.quality_score} · ${det.ops.grade}`);
        if (det.changes) lines.push(Object.entries(det.changes).map(([k, v]) => `${k}: ${v.from ?? '—'} → ${v.to}`).join('；'));
        return (
          <div key={ev.id} className="mz-row" style={{ alignItems: 'flex-start' }}>
            <div className="mz-num mz-muted" style={{ width: 84, flexShrink: 0, paddingTop: 1 }}>{ev.event_date}</div>
            <span className="mz-tag" style={{ width: 74, flexShrink: 0 }}><span className="mz-dot" style={{ background: color }} />{label}</span>
            <div className="mz-grow">
              <div style={{ fontSize: 13 }}>{ev.title}</div>
              {lines.map((l, i) => <div key={i} className="mz-muted" style={{ marginTop: 2 }}>{l}</div>)}
              {ev.documents?.length > 0 && (
                <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', marginTop: 4 }}>
                  {ev.documents.map(x => (
                    <button key={x.id} className="mz-link" style={{ color: 'var(--ac2)' }}
                      onClick={() => openFile(`${P}/documents/${x.id}/file`, token).catch(e => showToast(e.message, 'err'))}>
                      📎 {x.title}{docById[x.id]?.source === 'generated' ? '（生成）' : ''}
                    </button>
                  ))}
                </div>
              )}
            </div>
            <div className="mz-muted" style={{ flexShrink: 0 }}>{ev.created_by}</div>
          </div>
        );
      })}
    </div>
  );
}

const entityName = (entities, id) => {
  const x = (entities || []).find(en => en.id === id);
  return x ? (x.short_name || x.name) : (id ? `公司 #${id}` : '—');
};

function Contracts({ contracts, entities, canWrite, onAmend, onGenerate }) {
  if (!contracts.length) return <div className="mz-empty">暂无合同。点击上方「签订合同」录入，并可用模板直接生成合同文本。</div>;
  const showEmployer = (entities || []).length > 0 || contracts.some(c => c.employer_entity_id);
  return (
    <div className="mz-scroll"><table className="mz-table">
      <thead><tr><th>编号</th><th>类型</th>{showEmployer && <th title="签这份合同的集团公司（Arbeitgeber）：合同期间的工资条、LODAS 都归这家公司">雇主公司</th>}<th>期限</th><th>试用期至</th><th style={{ textAlign: 'right' }}>周工时</th><th style={{ textAlign: 'right' }}>时薪</th><th>岗位 / 地点</th><th>状态</th><th /></tr></thead>
      <tbody>{contracts.map(c => (
        <tr key={c.id} style={{ opacity: c.status === 'active' ? 1 : 0.6 }}>
          <td className="mz-num">{c.contract_no}{c.change_summary && <div className="mz-muted">{c.change_summary}</div>}</td>
          <td>{CONTRACT[c.contract_type] || c.contract_type}</td>
          {showEmployer && <td>{entityName(entities, c.employer_entity_id)}</td>}
          <td className="mz-num">{c.start_date} → {c.end_date || '—'}</td>
          <td className="mz-num mz-muted">{c.probation_end || '—'}</td>
          <td className="mz-num" style={{ textAlign: 'right' }}>{c.weekly_hours}h</td>
          <td className="mz-num" style={{ textAlign: 'right' }}>{c.contract_type === 'ausbildung' ? `€${c.monthly_allowance ?? '—'}/月` : `€${c.hourly_rate}`}</td>
          <td>{c.position || '—'} · {c.warehouse_code || '—'}</td>
          <td><span className="mz-tag"><span className="mz-dot" style={{ background: c.status === 'active' ? 'var(--gn)' : 'var(--tx3)' }} />{CONTRACT_STATUS[c.status] || c.status}</span></td>
          <td style={{ whiteSpace: 'nowrap', textAlign: 'right' }}>
            {canWrite && c.status === 'active' && <button className="mz-btn mz-btn-s" onClick={() => onAmend(c)}>修订</button>}{' '}
            <button className="mz-btn mz-btn-s" onClick={() => onGenerate(c)}>生成文本</button>
          </td>
        </tr>
      ))}</tbody>
    </table></div>
  );
}

function Documents({ docs, token, canWrite, onChange }) {
  const showToast = useToast();
  const [cat, setCat] = useState('');
  const cats = [...new Set(docs.map(x => x.category))];
  const list = docs.filter(x => !cat || x.category === cat);
  const del = async (x) => {
    if (!window.confirm(`从档案移除「${x.title}」？（文件仍保留以备审计）`)) return;
    try { await api(`${P}/documents/${x.id}`, { method: 'DELETE', token }); onChange(); } catch (e) { showToast(e.message, 'err'); }
  };
  if (!docs.length) return <div className="mz-empty">档案为空。可上传证件、合同扫描件等，或用模板生成文书。</div>;
  const soon = (v) => v && (new Date(v) - Date.now()) / 864e5 < 60;
  return (
    <div>
      <div className="mz-seg" style={{ marginBottom: 14 }}>
        <button className={!cat ? 'on' : ''} onClick={() => setCat('')}>全部<em>{docs.length}</em></button>
        {cats.map(c => <button key={c} className={cat === c ? 'on' : ''} onClick={() => setCat(c)}>{DOC_CAT[c] || c}<em>{docs.filter(x => x.category === c).length}</em></button>)}
      </div>
      <div className="mz-scroll"><table className="mz-table">
        <thead><tr><th>文件</th><th>类别</th><th>来源</th><th>有效期至</th><th>上传</th><th /></tr></thead>
        <tbody>{list.map(x => (
          <tr key={x.id}>
            <td><div>{x.title}</div><div className="mz-muted">{x.file?.filename} · {x.file ? sizeLabel(x.file.size) : ''}</div></td>
            <td>{DOC_CAT[x.category] || x.category}</td>
            <td className="mz-muted">{x.source === 'generated' ? '模板生成' : '上传'}</td>
            <td className="mz-num" style={{ color: soon(x.valid_until) ? 'var(--rd)' : undefined }}>{x.valid_until || '—'}</td>
            <td className="mz-muted">{String(x.created_at).slice(0, 10)} · {x.uploaded_by}</td>
            <td style={{ whiteSpace: 'nowrap', textAlign: 'right' }}>
              <button className="mz-btn mz-btn-s" onClick={() => openFile(`${P}/documents/${x.id}/file`, token).catch(e => showToast(e.message, 'err'))}>查看</button>{' '}
              <button className="mz-btn mz-btn-s" onClick={() => saveFile(`${P}/documents/${x.id}/file`, token, x.file?.filename || 'file').catch(e => showToast(e.message, 'err'))}>下载</button>{' '}
              {canWrite && <button className="mz-btn mz-btn-s mz-btn-d" onClick={() => del(x)}>移除</button>}
            </td>
          </tr>
        ))}</tbody>
      </table></div>
    </div>
  );
}

function Leaves({ leaves }) {
  if (!leaves.length) return <div className="mz-empty">暂无请假记录</div>;
  return (
    <div className="mz-scroll"><table className="mz-table">
      <thead><tr><th>类型</th><th>日期</th><th style={{ textAlign: 'right' }}>工作日</th><th>状态</th><th>病假证明</th><th>备注</th><th /></tr></thead>
      <tbody>{leaves.map(l => (
        <tr key={l.id}>
          <td>{LEAVE[l.leave_type] || l.leave_type}</td>
          <td className="mz-num">{l.start_date} → {l.end_date}</td>
          <td className="mz-num" style={{ textAlign: 'right' }}>{l.days}</td>
          <td><span className="mz-tag"><span className="mz-dot" style={{ background: l.status === 'approved' ? 'var(--gn)' : l.status === 'rejected' ? 'var(--rd)' : 'var(--og)' }} />{LEAVE_STATUS[l.status]}</span></td>
          <td className="mz-muted">{l.certificate_required ? '需要（>3 天）' : '—'}</td>
          <td className="mz-muted">{l.notes || ''}</td>
          <td />
        </tr>
      ))}</tbody>
    </table></div>
  );
}

// F-29: the personnel data, kept for reference only (no export; payroll data in DATEV come from the tax adviser / ELStAM).
// A field is [key, label, kind, options]: kind text (default) / date / select / bool (yes / no / not given).
const PERMIT_TYPES = [['', '未填'], ['not_required', '无需许可（欧盟 / 欧洲经济区 / 瑞士公民）'], ['residence_permit', '居留许可（Aufenthaltserlaubnis）'],
  ['blue_card', '欧盟蓝卡（Blaue Karte EU）'], ['settlement_permit', '永久居留（Niederlassungserlaubnis / Daueraufenthalt-EU）'],
  ['visa', '签证（Visum）'], ['fiktion', '临时证明（Fiktionsbescheinigung）'], ['toleration', '容忍居留（Duldung）'], ['other', '其他']];
const BASIC_SECTIONS = [
  ['基本信息', [['name', '姓名'], ['phone', '电话'], ['email', '邮箱'], ['birth_date', '出生日期', 'date'], ['nationality', '国籍'],
    ['address', '住址（合同使用）'], ['whatsapp', 'WhatsApp'], ['wechat', '微信']]],
  ['身份证件', [['id_type', '证件类型'], ['id_number', '证件号'], ['id_valid_until', '证件有效期至', 'date']]],
  ['工作许可', [['permit_type', '许可类型', 'select', PERMIT_TYPES], ['permit_number', '许可编号'], ['permit_valid_until', '许可有效期至', 'date'],
    ['permit_work_allowed', '是否允许工作', 'select', [['', '未填'], ['yes', '允许工作'], ['restricted', '有限制（写在下面）'], ['no', '不允许工作']]],
    ['permit_restriction', '限制条件（如：只允许在某雇主处工作）']]],
  ['税务与社保', [['tax_id', '税号 Steuer-ID'], ['tax_class', '税级 Steuerklasse', 'select', [['', '未填'], ...['1', '2', '3', '4', '5', '6'].map(c => [c, c])]],
    ['tax_factor', '系数 Faktor（只用于税级 4）'], ['child_allowances', '子女免税额 Kinderfreibeträge（如 0.5、1）'],
    ['church_tax', '教会税', 'bool', ['交教会税', '不交']], ['social_security_no', '社保号 SV-Nr.（养老保险号）'],
    ['health_insurance', '医保 Krankenkasse'], ['sv_person_group', '人员组代码 Personengruppe（如 101）'],
    ['employment_kind', '主业 / 副业', 'select', [['', '未填'], ['main', '主业（Hauptbeschäftigung）'], ['secondary', '副业（Nebenbeschäftigung）']]],
    ['datev_pnr', 'DATEV 人员编号（工资系统）'],
    ['severe_disability', '重度残疾（只为额外年假）', 'bool', ['有（每年额外 5 天年假）', '无']]]],
  ['银行', [['iban', 'IBAN'], ['bic', 'BIC'], ['account_holder', '账户持有人']]],
];
const BASIC_FIELDS = BASIC_SECTIONS.flatMap(([, fields]) => fields);
const formValue = (kind, v) => (kind === 'bool' ? (v === true ? 'true' : v === false ? 'false' : '') : v ?? '');
const bodyValue = (kind, v) => (kind === 'bool' ? (v === 'true' ? true : v === 'false' ? false : null) : v === '' ? null : v);

function Basic({ emp, token, canWrite, onSaved }) {
  const showToast = useToast();
  const [f, setF] = useState(() => Object.fromEntries(BASIC_FIELDS.map(([k, , kind]) => [k, formValue(kind, emp[k])])));
  const save = async () => {
    try {
      const body = Object.fromEntries(BASIC_FIELDS.map(([k, , kind]) => [k, bodyValue(kind, f[k])]));
      if (!body.name) { showToast('姓名不能为空', 'err'); return; }
      if (body.tax_class !== '4') body.tax_factor = null;   // the Faktor goes with class 4 only
      await api(`/api/v1/employees/${emp.id}`, { method: 'PUT', body, token });
      showToast('已保存'); onSaved();
    } catch (e) { showToast(e.message, 'err'); }
  };
  const input = ([k, , kind, options]) => {
    const set = e => setF({ ...f, [k]: e.target.value });
    if (kind === 'select') return <select className="mz-input" value={f[k]} onChange={set} disabled={!canWrite}>{options.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select>;
    if (kind === 'bool') return <select className="mz-input" value={f[k]} onChange={set} disabled={!canWrite}>
      <option value="">未填</option><option value="true">{options[0]}</option><option value="false">{options[1]}</option></select>;
    return <input className="mz-input" type={kind || 'text'} value={f[k]} onChange={set} readOnly={!canWrite}
      disabled={k === 'tax_factor' && f.tax_class !== '4'} />;
  };
  return (
    <div>
      <div className="mz-hint" style={{ marginBottom: 12 }}>
        这些资料只记在系统里备查，不导出；工资用的税级等以税务师在 DATEV / ELStAM 里的为准。宗教不记录，只记是否交教会税；重度残疾只在需要额外年假时填写。每次修改都记入操作日志。
      </div>
      {BASIC_SECTIONS.map(([title, fields]) => (
        <section key={title} style={{ marginBottom: 16 }}>
          <div className="fw6" style={{ margin: '4px 0 8px' }}>{title}</div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(240px, 1fr))', gap: 14 }}>
            {fields.map(field => <div key={field[0]} className="mz-field"><label>{field[1]}</label>{input(field)}</div>)}
          </div>
        </section>
      ))}
      {canWrite && <div style={{ marginTop: 16, textAlign: 'right' }}><button className="mz-btn mz-btn-p" onClick={save}>保存个人信息</button></div>}
    </div>
  );
}

// ─────────────────────────────────────────────────────────────────────
function ActionDrawer({ action, emp, contract, entities, token, onClose, onDone }) {
  const showToast = useToast();
  const kind = action.kind;
  const activeEntities = (entities || []).filter(en => en.status === 'active');
  // employer of a new contract: the employee's current employer if it is still active, else the only active company
  const defaultEmployer = activeEntities.some(en => en.id === emp.entity_id) ? emp.entity_id : (activeEntities.length === 1 ? activeEntities[0].id : '');
  const defaults = {
    contract: { employer_entity_id: defaultEmployer, contract_type: 'befristet', position: emp.position || '', warehouse_code: emp.primary_warehouse || '', start_date: today(), end_date: plusDays(today(), 364), weekly_hours: 40, workdays_per_week: 5, hourly_rate: emp.hourly_rate || '', vacation_days: 20, notice_period: '4 Wochen zum 15. oder Monatsende', status: 'active' },
    amend: { effective_date: today(), change_summary: '', hourly_rate: '', weekly_hours: '', workdays_per_week: contract?.workdays_per_week || 5, vacation_days: contract?.vacation_days || 20, warehouse_code: '', position: '', end_date: '' },
    salary: { new_rate: emp.hourly_rate ? (emp.hourly_rate + 0.5).toFixed(2) : '', effective_date: today(), reason: '' },
    performance: { period_from: plusDays(today(), -90), period_to: today(), rating: 3, summary: '', strengths: '', improvements: '', goals: '', include_ops: true },
    leave: { leave_type: 'urlaub', start_date: today(), end_date: today(), status: 'pending', notes: '' },
    warning: { incident_date: today(), reason: '', description: '' },
    termination: { last_day: plusDays(today(), 28), termination_type: 'ordentlich', notice_date: today(), reason: '', deactivate_login: true },
    note: { title: '', text: '', event_date: today() },
    upload: { category: 'id_doc', title: '', valid_until: '', notes: '' },
  }[kind];
  const [f, setF] = useState(defaults);
  const [file, setFile] = useState(null);
  const [useTpl, setUseTpl] = useState(!!ACTION_TEMPLATE[kind] && !['salary', 'termination'].includes(kind));
  const [busy, setBusy] = useState(false);
  // 0.3 / 0.4: a contract refused with 409 — another company's contract overlaps (confirm the change of employer) or a
  // placement of the person would break the AÜG / employer rules (end or move it first)
  const [conflict, setConflict] = useState(null);
  const set = (k, v) => setF({ ...f, [k]: v });
  const title = { contract: '签订劳动合同', amend: `修订合同 ${action.contract?.contract_no || ''}`, salary: '调薪', performance: '绩效评估', leave: '请假', warning: 'Abmahnung（书面警告）', termination: '办理离职', note: '添加备注', upload: '上传档案文件' }[kind];

  const submit = async (extra = {}) => {
    setBusy(true);
    setConflict(null);
    try {
      const clean = { ...Object.fromEntries(Object.entries(f).filter(([, v]) => v !== '')), ...extra };
      let res;
      if (kind === 'upload') {
        if (!file) throw new Error('请选择文件');
        res = await uploadDoc(token, emp.id, file, { ...clean, title: f.title || file.name });
        showToast('已存入档案'); onDone(kind, res, null, false); return;
      }
      const num = (k) => { if (clean[k] !== undefined) clean[k] = Number(clean[k]); };
      ['hourly_rate', 'weekly_hours', 'workdays_per_week', 'vacation_days', 'new_rate', 'rating', 'employer_entity_id'].forEach(num);
      if (kind === 'contract' && activeEntities.length > 1 && !clean.employer_entity_id) throw new Error('请选「雇主公司」：劳动合同必须写明是哪家公司雇用');
      if (Array.isArray(clean.allowance_by_year)) clean.allowance_by_year = clean.allowance_by_year.filter(v => v !== '').map(Number);
      const url = {
        contract: `${P}/employees/${emp.id}/contracts`, amend: `${P}/contracts/${action.contract?.id}/amend`,
        salary: `${P}/employees/${emp.id}/salary`, performance: `${P}/employees/${emp.id}/reviews`,
        leave: `${P}/employees/${emp.id}/leaves`, warning: `${P}/employees/${emp.id}/warnings`,
        termination: `${P}/employees/${emp.id}/terminate`, note: `${P}/employees/${emp.id}/notes`,
      }[kind];
      res = await api(url, { method: 'POST', body: clean, token });
      showToast(res.approval_id ? `申请已提交，等待审批（#${res.approval_id}）` : '已保存' + (res.ops ? `（已带入作业绩效：效率 ${res.ops.efficiency ?? '—'}%）` : '')
        + (res.employer_change_checklist?.length ? `。已生成换公司清单 ${res.employer_change_checklist.length} 项（人事管理 › 入职清单）` : '')
        + (res.warnings?.length ? `。请注意：${res.warnings.join('；')}` : ''), res.warnings?.length ? 'warn' : 'ok');
      onDone(kind, res, file, useTpl, prefillFor(kind, f, emp));
    } catch (e) {
      // F-P5: a contract of another company that already ended / was revised is part of employer_change_required now
      // (confirming corrects it too); old_contract_overlap is kept for an older server
      if (e.status === 409 && ['employer_change_required', 'placement_conflict', 'old_contract_overlap'].includes(e.detail?.code)) setConflict(e.detail);
      else showToast(e.message, 'err');
    }
    setBusy(false);
  };

  const F = (k, label, type = 'text', props = {}) => (
    <div className="mz-field"><label>{label}</label>
      {type === 'textarea'
        ? <textarea className="mz-input" style={{ height: 72, padding: 10 }} value={f[k]} onChange={e => set(k, e.target.value)} {...props} />
        : <input className="mz-input" type={type} step="any" value={f[k]} onChange={e => set(k, e.target.value)} {...props} />}
    </div>
  );
  const S = (k, label, options) => (
    <div className="mz-field"><label>{label}</label>
      <select className="mz-select" value={f[k]} onChange={e => set(k, e.target.value)}>
        {Object.entries(options).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
      </select></div>
  );
  const two = (a, b) => <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>{a}{b}</div>;

  return (
    <div className="mz-drawer-bg" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="mz-drawer">
        <div className="mz-drawer-h">
          <div><div style={{ fontSize: 15, fontWeight: 600 }}>{title}</div><div className="mz-muted" style={{ marginTop: 2 }}>{emp.name} · {emp.emp_no}</div></div>
          <button className="mz-link" style={{ fontSize: 18 }} onClick={onClose}>×</button>
        </div>
        <div className="mz-drawer-b">
          {kind === 'contract' && <>
            {activeEntities.length > 0 && <div className="mz-field"><label>雇主公司 *（签这份合同的公司 / Arbeitgeber）</label>
              <select className="mz-select" value={f.employer_entity_id || ''} onChange={e => set('employer_entity_id', e.target.value)}
                style={!f.employer_entity_id && activeEntities.length > 1 ? { borderColor: 'var(--rd)' } : undefined}>
                {activeEntities.length > 1 && <option value="">请选择哪家公司雇用</option>}
                {activeEntities.map(en => <option key={en.id} value={en.id}>{en.short_name || en.name}</option>)}
              </select></div>}
            {f.employer_entity_id && emp.entity_id && Number(f.employer_entity_id) !== emp.entity_id && <div className="mz-hint" style={{ color: 'var(--og)' }}>
              换到 {entityName(entities, Number(f.employer_entity_id))} 是新的劳动关系：现在 {entityName(entities, emp.entity_id)} 的合同到新合同开始的前一天结束；
              之前的天数进 {entityName(entities, emp.entity_id)} 的工资条和 LODAS，之后的进新公司的。旧公司要办离职申报、结清年假和 Zeitkonto，新公司办入职申报。
              集团内一人一天只有一个雇主：日期和现在的合同重叠时，保存时要确认「这是换公司」，确认后生成换公司清单；只是去另一家公司干活的，走 Rental 579 集团内派遣。</div>}
            {two(S('contract_type', '合同类型', CONTRACT), S('status', '状态', { active: '生效（替换当前合同）', draft: '草稿' }))}
            {two(<div className="mz-field"><label>岗位（职位表）</label><PositionSelect token={token} value={f.position} onChange={v => set('position', v)} /></div>, F('warehouse_code', '工作地点（仓库）'))}
            {two(F('start_date', '开始日期', 'date'), F('end_date', '结束日期（定期合同必填）', 'date'))}
            {f.contract_type === 'ausbildung' && <AusbildungFields f={f} setF={setF} token={token} emp={emp} />}
            {f.contract_type === 'ausbildung' ? F('weekly_hours', '每周培训时间（小时，含职业学校）', 'number') : two(F('hourly_rate', '时薪 €', 'number'), F('weekly_hours', '每周工时', 'number'))}
            {two(F('workdays_per_week', '每周工作天数', 'number'), F('vacation_days', '年假天数（五天周默认 20）', 'number'))}
            {F('probation_end', f.contract_type === 'ausbildung' ? '试用期至（1–4 个月，§ 20 BBiG）' : '试用期至（默认 6 个月）', 'date')}
            {F('notice_period', '解约期')}
            {contract && <div className="mz-hint">保存为「生效」后，当前合同 {contract.contract_no} 将标记为已结束（还没开始、而新合同不晚于它开始的，标记为已作废）。</div>}
          </>}
          {kind === 'amend' && <>
            {action.contract.employer_entity_id && <div className="mz-hint">雇主公司：{entityName(entities, action.contract.employer_entity_id)}（修订不能改雇主公司：换公司是新的劳动关系，请签一份新的劳动合同）</div>}
            {F('change_summary', '修订内容摘要 *')}
            {F('effective_date', '生效日期', 'date')}
            <div className="mz-section">只填写需要变更的项</div>
            {two(F('hourly_rate', `时薪 €（现 ${action.contract.hourly_rate}）`, 'number'), F('weekly_hours', `每周工时（现 ${action.contract.weekly_hours}）`, 'number'))}
            {two(F('workdays_per_week', `每周工作天数（现 ${action.contract.workdays_per_week || 5}）`, 'number'), F('vacation_days', `年假天数（现 ${action.contract.vacation_days}）`, 'number'))}
            {two(<div className="mz-field"><label>{`岗位（现 ${action.contract.position || '—'}）`}</label><PositionSelect token={token} value={f.position} emptyLabel="不改" onChange={v => set('position', v)} /></div>, F('warehouse_code', `地点（现 ${action.contract.warehouse_code || '—'}）`))}
            {F('end_date', `结束日期（现 ${action.contract.end_date || '无'}）`, 'date')}
          </>}
          {kind === 'salary' && <>
            {two(F('new_rate', `新时薪 €（现 ${emp.hourly_rate ?? '—'}）`, 'number'), F('effective_date', '生效日期', 'date'))}
            {F('reason', '调薪原因', 'textarea')}
          </>}
          {kind === 'performance' && <>
            {two(F('period_from', '评估期开始', 'date'), F('period_to', '评估期结束', 'date'))}
            <div className="mz-field"><label>评分</label>
              <div className="mz-seg">{[1, 2, 3, 4, 5].map(n => <button key={n} type="button" className={Number(f.rating) === n ? 'on' : ''} onClick={() => set('rating', n)}>{n}</button>)}</div>
              <span className="mz-hint">1 不合格 · 2 待改进 · 3 达标 · 4 良好 · 5 优秀</span></div>
            {F('summary', '总体评价', 'textarea')}
            {F('strengths', '优点', 'textarea')}
            {F('improvements', '待改进', 'textarea')}
            {F('goals', '下期目标', 'textarea')}
            <label className="mz-switch">自动带入该期间作业绩效（效率、质量、等级）<input type="checkbox" checked={f.include_ops} onChange={e => set('include_ops', e.target.checked)} /></label>
          </>}
          {kind === 'leave' && <>
            {S('leave_type', '请假类型', LEAVE)}
            {two(F('start_date', '开始', 'date'), F('end_date', '结束', 'date'))}
            {F('days', '工作日天数（留空按合同工作周计算）', 'number')}
            {F('notes', '备注', 'textarea')}
            {['krank', 'kind_krank'].includes(f.leave_type) &&             <div className="mz-hint">请假提交后进入待审批；病假超过 3 天需提交医生证明（AU-Bescheinigung），可在下方直接上传。</div>}
          </>}
          {kind === 'warning' && <>
            {F('incident_date', '违规日期', 'date')}
            {F('reason', '违规事由 *（如：无故缺勤、迟到、违反安全规定）')}
            {F('description', '具体经过（时间、地点、发生了什么）', 'textarea')}
            <div className="mz-hint">Abmahnung 须写明具体事实，并警示再犯将导致解雇。勾选下方选项可直接用模板生成正式信件。</div>
          </>}
          {kind === 'termination' && <>
            {S('termination_type', '离职类型', TERM)}
            {two(F('notice_date', '通知日期', 'date'), F('last_day', '最后工作日', 'date'))}
            {F('reason', '原因 / 备注', 'textarea')}
            <label className="mz-switch">最后工作日后停用打卡/登录账号<input type="checkbox" checked={f.deactivate_login} onChange={e => set('deactivate_login', e.target.checked)} /></label>
            <div className="mz-hint">解雇须书面原件并亲笔签名（§ 623 BGB），注意解约期与 Betriebsrat 听证。</div>
          </>}
          {kind === 'note' && <>{F('title', '标题 *')}{F('event_date', '日期', 'date')}{F('text', '内容', 'textarea')}</>}
          {kind === 'upload' && <>
            {S('category', '文件类别', DOC_CAT)}
            {F('title', '标题（默认用文件名）')}
            {F('valid_until', '有效期至（证件/签证，到期前 60 天提醒）', 'date')}
            {F('notes', '备注', 'textarea')}
          </>}

          {kind !== 'note' && (
            <div className="mz-field"><label>{kind === 'upload' ? '文件 *' : '附件（可选：签字扫描件、医生证明等）'}</label>
              <input className="mz-input" style={{ height: 'auto', padding: 8 }} type="file" onChange={e => setFile(e.target.files[0] || null)} />
              <span className="mz-hint">PDF、图片、Office 文档，单个最大 15 MB；审批申请的附件会与该申请关联并保留审计记录。</span></div>
          )}
          {ACTION_TEMPLATE[kind] && !['salary', 'termination'].includes(kind) && (
            <label className="mz-switch">保存后用模板生成正式文书<input type="checkbox" checked={useTpl} onChange={e => setUseTpl(e.target.checked)} /></label>
          )}
          {['salary', 'termination'].includes(kind) && <div className="mz-hint">申请获批并执行后，再从时间线或档案生成正式文书。</div>}
          {conflict && <div role="alert" className="mz-hint" style={{ color: 'var(--rd)', border: '1px solid var(--rd)', borderRadius: 8, padding: 10, marginTop: 10 }}>
            <div>{conflict.message}</div>
            {conflict.code === 'employer_change_required' && !conflict.placements && <div style={{ marginTop: 8 }}>
              <button className="mz-btn mz-btn-p" disabled={busy} onClick={() => submit({ employer_change: true })}>确认这是换公司并保存</button>
              <div style={{ marginTop: 6, color: 'var(--tx2)' }}>确认后原合同在新合同开始前一天结束，系统生成换公司清单（离职 / 入职申报、PNR、工作许可、年假和 Zeitkonto 结清等）。只是想在另一家公司多干几个小时的，不要确认：走 Rental 579 集团内派遣。</div>
              {(conflict.contracts || []).some(c => ['ended', 'amended'].includes(c.status)) && <ul style={{ margin: '6px 0 0', paddingLeft: 18, color: 'var(--tx2)' }}>
                {/* F-P5: a contract of the other company that already ended / was revised is corrected too (audited) */}
                {conflict.contracts.map(c => <li key={c.contract_id}>{c.employer} {c.contract_no}（{c.status === 'ended' ? '已经结束' : c.status === 'amended' ? '已被修订' : '生效中'}）：确认后{c.on_confirm === 'cancel' ? '作废（它不早于新合同开始）' : '结束日改成新合同开始前一天'}</li>)}
                <li>已经结束 / 已被修订的合同也一并更正，写入审计；会改动已发工资月份的，系统拒绝（409），按工资更正流程处理。</li>
              </ul>}
            </div>}
            {(conflict.placements?.assignment_ids || conflict.assignment_ids || []).length > 0 && <div style={{ marginTop: 6 }}>
              请先在「驻场编制」结束或改派驻场 #{(conflict.placements?.assignment_ids || conflict.assignment_ids).join('、#')}，再签合同。</div>}
          </div>}
        </div>
        <div className="mz-drawer-f">
          <button className="mz-btn" onClick={onClose}>取消</button>
          <button className="mz-btn mz-btn-p" disabled={busy} onClick={() => submit()}>{busy ? '保存中…' : '保存'}</button>
        </div>
      </div>
    </div>
  );
}

// ─────────────────────────────────────────────────────────────────────
export function GenerateDrawer({ init, emp, templates, token, canWrite, onClose, onSaved }) {
  const showToast = useToast();
  const navigate = useNavigate();
  const active = templates.filter(t => t.is_active);
  const first = active.find(t => t.code === init.templateCode) || active[0];
  const [tplId, setTplId] = useState(first?.id || '');
  const [values, setValues] = useState(init.values || {});
  const [preview, setPreview] = useState(null);
  const [busy, setBusy] = useState(false);
  const timer = useRef(null);
  const tpl = active.find(t => t.id === Number(tplId));

  const body = (mode) => ({ employee_id: emp.id, contract_id: init.contractId, values, mode, event_id: init.eventId });
  useEffect(() => {
    if (!tpl) return undefined;
    clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      api(`${P}/templates/${tpl.id}/render`, { method: 'POST', body: body('preview'), token }).then(setPreview).catch(e => showToast(e.message, 'err'));
    }, 300);
    return () => clearTimeout(timer.current);
  }, [tplId, JSON.stringify(values)]); // eslint-disable-line react-hooks/exhaustive-deps

  const manual = (preview?.fields || []).filter(x => !x.auto);
  const canFile = canWrite && preview?.can_file !== false;       // BEM 邀请信只下载，不进人事档案
  const autoMissing = (preview?.fields || []).filter(x => x.auto && !x.value);

  const save = async () => {
    setBusy(true);
    try {
      await api(`${P}/templates/${tpl.id}/render`, { method: 'POST', body: body('save'), token });
      showToast('文书已生成并存入档案'); onSaved();
    } catch (e) { showToast(e.message, 'err'); }
    setBusy(false);
  };
  const download = (fmt) => saveFile(`${P}/templates/${tpl.id}/render`, token, `${tpl.code}_${emp.emp_no}.${fmt}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body(fmt)),
  }).catch(e => showToast(e.message, 'err'));
  // 一键：生成 PDF 存入档案 → 跳到「邮件与信函」，附件 / 收件人 / 主题已带上；解约、警告默认要亲笔签名原件（只能自己寄 / 专人送）
  const oneClick = async (target) => {
    setBusy(true);
    try {
      const r = await api(`${P}/templates/${tpl.id}/render`, { method: 'POST', body: body('save_pdf'), token });
      const q = new URLSearchParams({ attach: `document:${r.document_id}`, attach_name: r.filename || '', subject: r.title || tpl.name, related_type: 'employee', related_id: String(emp.id), related_label: emp.name });
      if (target === 'mail') { q.set('tab', 'compose'); if (r.employee_email) q.set('to', r.employee_email); }
      else { q.set('tab', 'letters'); q.set('new', '1'); q.set('recipient_name', emp.name); q.set('recipient_address', r.employee_address || emp.address || ''); if (['termination', 'warning'].includes(tpl.category)) q.set('wet', '1'); }
      showToast(target === 'mail' ? 'PDF 已存入档案，请确认收件人后点「发送」' : 'PDF 已存入档案，请确认地址后点「创建」'); onSaved(); navigate(`/mail?${q}`);
    } catch (e) { showToast(e.message, 'err'); }
    setBusy(false);
  };

  return (
    <div className="mz-drawer-bg" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="mz-drawer" style={{ width: 980 }}>
        <div className="mz-drawer-h">
          <div><div style={{ fontSize: 15, fontWeight: 600 }}>生成文书</div><div className="mz-muted" style={{ marginTop: 2 }}>{emp.name} · {emp.emp_no}{init.eventId ? ' · 将关联到刚保存的记录' : ''}</div></div>
          <button className="mz-link" style={{ fontSize: 18 }} onClick={onClose}>×</button>
        </div>
        <div className="gen-grid" style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 320px) minmax(0, 1fr)', flex: 1, minHeight: 0 }}>
          <div className="mz-drawer-b" style={{ borderRight: '1px solid var(--bd)' }}>
            <div className="mz-field"><label>模板</label>
              <select className="mz-select" value={tplId} onChange={e => { setTplId(e.target.value); setValues({}); }}>
                {active.map(t => <option key={t.id} value={t.id}>{t.name}</option>)}
              </select>
              {tpl?.description && <span className="mz-hint">{tpl.description}</span>}
            </div>
            {manual.length > 0 && <div className="mz-section">需要填写</div>}
            {manual.map(x => (
              <div key={x.key} className="mz-field"><label>{x.label}{x.optional || (x.value && !values[x.key]) ? '' : ' *'}</label>
                <textarea className="mz-input" placeholder={values[x.key] ? '' : x.value || ''} style={{ height: 'auto', minHeight: 34, padding: '7px 10px' }} rows={x.label.length > 30 ? 3 : 1}
                  value={values[x.key] || ''} onChange={e => setValues({ ...values, [x.key]: e.target.value })} /></div>
            ))}
            {autoMissing.length > 0 && <>
              <div className="mz-section">档案中缺少（可在此补填，或先完善个人信息 / 系统设置）</div>
              {autoMissing.map(x => (
                <div key={x.key} className="mz-field"><label>{x.label}</label>
                  <input className="mz-input" value={values[x.key] || ''} onChange={e => setValues({ ...values, [x.key]: e.target.value })} /></div>
              ))}
            </>}
            {preview?.warnings?.map((w, i) => <div key={i} className="mz-hint" style={{ color: 'var(--rd)' }}>{w}</div>)}
            {preview && preview.missing.length === 0 && <div className="mz-hint" style={{ color: 'var(--gn)' }}>所有字段已填写，可以生成。</div>}
          </div>
          <div style={{ overflowY: 'auto', background: 'var(--bg3)', padding: 24 }}>
            <div className="doc-paper" dangerouslySetInnerHTML={{ __html: preview?.html || '' }} />
          </div>
        </div>
        <div className="mz-drawer-f">
          <span className="mz-muted" style={{ marginRight: 'auto' }}>{preview?.missing.length ? `还有 ${preview.missing.length} 个字段未填（预览中以 [方括号] 显示）` : ''}</span>
          <button className="mz-btn" onClick={() => download('docx')} disabled={!tpl}>下载 Word</button>
          <button className="mz-btn" onClick={() => download('pdf')} disabled={!tpl}>下载 PDF</button>
          {canFile && <button className="mz-btn" disabled={busy || !tpl || preview?.missing.length > 0} title="生成 PDF 存入档案，并跳到「发邮件」：附件、收件人、主题已带上" onClick={() => oneClick('mail')}>生成并发邮件</button>}
          {canFile && <button className="mz-btn" disabled={busy || !tpl || preview?.missing.length > 0} title="生成 PDF 存入档案，并跳到「信函 / 挂号信」新建表单：收件人地址已带上" onClick={() => oneClick('letter')}>生成并建信函</button>}
          {canFile && <button className="mz-btn mz-btn-p" disabled={busy || !tpl || preview?.missing.length > 0} onClick={save}>生成并存入档案</button>}
        </div>
      </div>
    </div>
  );
}
