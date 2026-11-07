import { useEffect, useRef, useState } from 'react';
import { api } from '../services/api.js';
import { hasPermission } from '../services/permissions.js';
import { useLang } from '../context/LangContext.jsx';
import { formatDateTime, formatNumber } from '../i18n/locale.js';

const API = '/api/v1/first-attendance';
export const CASE_STATES = { verifying: '待核实', contacting: '联系核实中', awaiting_evidence: '待补证', hr_review: '待HR处理', resolved: '案件已处理' };
const OUTCOMES = { attended: '已实际到岗', later_attendance_agreed: '已同意后续到岗安排', evidence_referred: '材料转独立审核', absence_recorded: '已记录缺勤事实', termination_referred: '转独立终止流程' };
const NOTES = { contact_attempt: '联系记录', employee_explanation: '员工说明', evidence_received: '材料收件' };
const TARGETS = { verifying: ['contacting', 'awaiting_evidence', 'hr_review'], contacting: ['awaiting_evidence', 'hr_review'], awaiting_evidence: ['contacting', 'hr_review'], hr_review: ['contacting', 'awaiting_evidence', 'resolved'], resolved: [] };
export const canReadCases = user => ['admin', 'hr'].includes(user?.role) && hasPermission(user, 'personnel.read') && hasPermission(user, 'employees.read');
const required = value => { if (!String(value || '').trim()) throw Error('请填写必填内容'); return String(value).trim(); };
const instant = value => {
  const text = required(value);
  if (!/T.*(?:Z|[+-]\d{2}:\d{2})$/.test(text) || !Number.isFinite(Date.parse(text))) throw Error('请输入含时区的ISO时间');
  return text;
};

export function intakeBody(employeeId, fields) {
  const contractId = Number(fields.contract_id);
  if (!Number.isSafeInteger(contractId) || contractId <= 0) throw Error('请选择合同');
  return { employee_id: Number(employeeId), contract_id: contractId, scheduled_at: instant(fields.scheduled_at),
    location: required(fields.location), verification_basis: required(fields.verification_basis), instruction_reference: required(fields.instruction_reference) };
}

export function commandBody(item, action, fields) {
  const body = { expected_version: item.version };
  if (action === 'notes') return { ...body, kind: fields.kind, note: required(fields.text), document_ids: (fields.document_ids || []).map(Number) };
  body.reason = required(fields.text);
  if (action === 'reopen') return body;
  body.target = fields.target;
  if (fields.target === 'resolved') {
    body.outcome = fields.outcome;
    if (body.outcome === 'attended') body.actual_attendance_at = instant(fields.actual_attendance_at);
    if (body.outcome === 'later_attendance_agreed') body.agreement_reference = required(fields.agreement_reference);
  }
  return body;
}

// One synchronous gate for all writes; failure does not call the draft-reset callback.
export function caseWriteGate() {
  let busy = false;
  return async (request, onSaved) => {
    if (busy) return false;
    busy = true;
    try { const result = await request(); if (result === null) return false; await onSaved(result); return true; }
    finally { busy = false; }
  };
}

export default function FirstAttendanceCases({ token, user, employeeId, contracts = [], documents = [] }) {
  const { ui } = useLang();
  const allowed = canReadCases(user);
  const [rows, setRows] = useState([]), [loading, setLoading] = useState(true), [busy, setBusy] = useState(false);
  const [error, setError] = useState(''), [notice, setNotice] = useState('');
  const sequence = useRef(0), gate = useRef(caseWriteGate());
  const load = () => {
    const seq = ++sequence.current;
    setLoading(true); setError('');
    return api(`${API}/employees/${employeeId}`, { token }).then(data => { if (seq === sequence.current) setRows(data); })
      .catch(() => { if (seq === sequence.current) setError('案件加载失败，请重试'); })
      .finally(() => { if (seq === sequence.current) setLoading(false); });
  };
  useEffect(() => {
    setRows([]); setNotice(''); setError(''); setBusy(false);
    if (allowed) load(); else setLoading(false);
    return () => { sequence.current++; };
  }, [employeeId, token, allowed]); // eslint-disable-line react-hooks/exhaustive-deps
  const write = (path, body) => loading || !allowed ? Promise.resolve(false) : gate.current(async () => {
    const seq = sequence.current;
    setBusy(true); setError(''); setNotice('');
    try {
      const result = await api(path, { method: 'POST', token, body });
      if (seq !== sequence.current) return null;
      return result;
    } catch (err) {
      if (seq === sequence.current) setError(err.status === 409 ? '案件或合同状态已变化，请刷新核对后再提交；输入已保留' : '提交失败，输入已保留，请核对权限和内容后重试');
      throw err;
    } finally { if (seq === sequence.current) setBusy(false); }
  }, result => {
    if (!result) return;
    setRows(previous => [...previous.filter(row => row.id !== result.id), result]);
    setNotice('案件已保存');
  }).catch(() => false);
  if (!allowed) return null;
  return <section data-ui-translated="true">
    <h3>{ui('首次未到岗案件')}</h3>
    <p className="mz-muted">{ui('案件处理不自动解约、改薪或恢复权限；缺打卡不能直接认定未到岗。')}</p>
    <button type="button" className="mz-btn" disabled={busy || loading} onClick={load}>{ui('刷新案件')}</button>
    {loading && <p>{ui('正在加载案件')}</p>}{error && <p role="alert">{ui(error)}</p>}{notice && <p role="status">{ui(notice)}</p>}
    {!loading && !error && !rows.length && <p>{ui('暂无首次未到岗案件')}</p>}
    {hasPermission(user, 'employees.write') && <IntakeForm contracts={contracts} busy={busy || loading} onCreate={fields => {
      try { return write(API, intakeBody(employeeId, fields)); } catch (err) { setError(err.message); return Promise.resolve(false); }
    }} />}
    <CaseList rows={rows} user={user} documents={documents} busy={busy || loading} onCommand={(item, action, fields) => {
      try { return write(`${API}/${item.id}/${action}`, commandBody(item, action, fields)); } catch (err) { setError(err.message); return Promise.resolve(false); }
    }} />
  </section>;
}

const NEW = { contract_id: '', scheduled_at: '', location: '', verification_basis: '', instruction_reference: '' };
function IntakeForm({ contracts, busy, onCreate }) {
  const { ui } = useLang();
  const [form, setForm] = useState(NEW);
  const field = (key, label, placeholder = '') => <label style={{ display: 'block', margin: '8px 0' }}>{ui(label)}<input className="mz-input" required dir="auto" value={form[key]} placeholder={placeholder} maxLength={key === 'verification_basis' ? 2000 : key === 'location' ? 200 : 500} onChange={event => setForm({ ...form, [key]: event.target.value })} /></label>;
  return <details><summary>{ui('人工登记未到岗')}</summary><form onSubmit={async event => { event.preventDefault(); if (await onCreate(form)) setForm(NEW); }}>
    <fieldset disabled={busy} style={{ border: 0, padding: 0 }}>
    <label>{ui('关联劳动合同')}<select className="mz-select" required value={form.contract_id} onChange={event => setForm({ ...form, contract_id: event.target.value })}>
      <option value="">{ui('请选择合同')}</option>{contracts.filter(c => ['active', 'amended', 'ended'].includes(c.status)).map(c => <option key={c.id} value={c.id}>{`\u2068${c.contract_no} · ${c.start_date} — ${c.end_date || '∞'}\u2069`}</option>)}
    </select></label>
    {field('scheduled_at', '约定首班时间（ISO，含时区）', '2026-11-06T08:00:00+01:00')}
    <p className="mz-muted">{ui('请填写安排通知中的准确时间与时区，勿用实际到岗时间替代。')}</p>
    {field('location', '约定到岗地点')}{field('verification_basis', '人工核实依据')}{field('instruction_reference', '工作安排通知引用')}
    <button className="mz-btn" disabled={busy}>{ui('保存人工核实案件')}</button>
    </fieldset>
  </form></details>;
}

export function CaseList({ rows, user, documents = [], busy = false, onCommand = async () => false }) {
  if (!canReadCases(user)) return null;
  return <div>{rows.map(item => <CaseCard key={item.id} {...{ item, user, documents, busy, onCommand }} />)}</div>;
}

function CaseCard({ item, user, documents, busy, onCommand }) {
  const { ui, lang } = useLang();
  const [form, setForm] = useState({ action: 'notes', kind: 'contact_attempt', text: '', target: '', outcome: 'absence_recorded', actual_attendance_at: '', agreement_reference: '', document_ids: [] });
  const write = hasPermission(user, 'employees.write'), approve = write && hasPermission(user, 'personnel.approve');
  const closed = item.state === 'resolved', targets = TARGETS[item.state] || [];
  const action = closed ? 'reopen' : approve ? form.action : 'notes';
  const target = targets.includes(form.target) ? form.target : targets[0];
  const change = (key, value) => setForm(previous => ({ ...previous, [key]: value }));
  return <details className="mz-card" style={{ padding: 12, marginTop: 12 }}>
    <summary><bdi>#{formatNumber(item.id, lang)}</bdi> · {ui(CASE_STATES[item.state] || item.state)} · <bdi>{formatDateTime(item.scheduled_at, lang)}</bdi></summary>
    <p>{ui('案件版本')} <bdi>{formatNumber(item.version, lang)}</bdi> · {ui('关联合同ID')} <bdi>{item.contract_id}</bdi></p>
    <p dir="auto">{item.location}</p><p dir="auto">{item.verification_basis}</p><p dir="auto">{item.instruction_reference}</p>
    {item.outcome && <p>{ui('处理结果')}：{ui(OUTCOMES[item.outcome] || item.outcome)}</p>}
    {item.actual_attendance_at && <p>{ui('实际到岗时间')}：<bdi>{formatDateTime(item.actual_attendance_at, lang)}</bdi></p>}
    {item.agreement_reference && <p dir="auto">{ui('后续到岗安排引用')}：{item.agreement_reference}</p>}
    <h4>{ui('案件处理历史')}</h4>
    {(item.events || []).map(event => <div key={event.version} style={{ borderTop: '1px solid var(--bd)', padding: 6 }}>
      <bdi>{formatDateTime(event.recorded_at, lang)}</bdi> · <bdi>{event.actor}</bdi> · {ui(NOTES[event.action] || CASE_STATES[event.action] || ({ opened: '人工建案', reopened: '重新打开案件' })[event.action] || event.action)}
      <p dir="auto">{event.note}</p>{event.outcome && <p>{ui(OUTCOMES[event.outcome] || event.outcome)}</p>}
      {event.actual_attendance_at && <p>{ui('实际到岗时间')}：<bdi>{formatDateTime(event.actual_attendance_at, lang)}</bdi></p>}
      {event.agreement_reference && <p dir="auto">{ui('后续到岗安排引用')}：{event.agreement_reference}</p>}
      {event.evidence_refs?.map(ref => <span key={ref}><bdi>{ref}</bdi>{' '}</span>)}
    </div>)}
    {write && (!closed || approve) && <form onSubmit={async event => { event.preventDefault(); if (await onCommand(item, action, { ...form, target })) setForm(previous => ({ ...previous, text: '', document_ids: [] })); }}>
      <fieldset disabled={busy} style={{ border: 0, padding: 0 }}>
      {!closed && <label>{ui('案件操作')}<select className="mz-select" value={action} onChange={event => change('action', event.target.value)}>
        <option value="notes">{ui('追加联系或材料记录')}</option>{approve && <option value="transition">{ui('变更案件状态')}</option>}
      </select></label>}
      {closed && <p>{ui('先填写理由重开案件，再补充材料。')}</p>}
      {!closed && action === 'notes' && <>
        <select aria-label={ui('记录类型')} value={form.kind} onChange={event => change('kind', event.target.value)}>{Object.entries(NOTES).map(([key, label]) => <option key={key} value={key}>{ui(label)}</option>)}</select>
        <label>{ui('关联已有档案材料（可多选）')}<select multiple value={form.document_ids} onChange={event => change('document_ids', [...event.target.selectedOptions].map(option => option.value))}>{documents.map(doc => <option key={doc.id} value={String(doc.id)}>{`\u2068${doc.title}\u2069`}</option>)}</select></label>
      </>}
      {!closed && action === 'transition' && approve && <>
        <select aria-label={ui('目标案件状态')} value={target} onChange={event => change('target', event.target.value)}>{targets.map(key => <option key={key} value={key}>{ui(CASE_STATES[key])}</option>)}</select>
        {target === 'resolved' && <>
          <select aria-label={ui('处理结果')} value={form.outcome} onChange={event => change('outcome', event.target.value)}>{Object.entries(OUTCOMES).map(([key, label]) => <option key={key} value={key}>{ui(label)}</option>)}</select>
          {form.outcome === 'attended' && <label>{ui('实际到岗时间（ISO，含时区）')}<input required value={form.actual_attendance_at} onChange={event => change('actual_attendance_at', event.target.value)} placeholder="2026-11-06T09:00:00+01:00" /></label>}
          {form.outcome === 'later_attendance_agreed' && <label>{ui('后续到岗安排引用')}<input required maxLength={500} dir="auto" value={form.agreement_reference} onChange={event => change('agreement_reference', event.target.value)} /></label>}
        </>}
      </>}
      <label style={{ display: 'block' }}>{ui('记录内容或处理理由')}<textarea required dir="auto" className="mz-input" maxLength={2000} value={form.text} onChange={event => change('text', event.target.value)} /></label>
      <button className="mz-btn" disabled={busy || (action !== 'notes' && !approve)}>{ui(closed ? '重开案件' : '提交案件记录')}</button>
      </fieldset>
    </form>}
  </details>;
}
