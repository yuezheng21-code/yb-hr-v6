import { useCallback, useEffect, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { api, fetchBlob } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import { ITEM_STATUS, PERMIT_TYPES } from '../components/MyOnboarding.jsx';

/** 入职材料 (F-47, owner 2026-11-20: 「入职前文件提交阶段也要有个自动工作流一步一步跟着走」). One row per new hire: the list
 *  went out, the items are handed in — by the person on the phone, or for the person by the site manager (岗前准备 › 代交)
 *  or HR —, HR checks each one here (→ roster and personnel file) or sends
 *  it back, and the system reminds by the dates (services/onboarding_docs). Only HR opens this page. */

const A = '/api/v1/onboarding-docs';
const STATUS = { collecting: '等提交', checking: '等人事核对', complete: '已齐', cancelled: '已取消' };
const EVENTS = {
  opened: '发出清单', reopened: '重新发起', invited: '通知本人', no_login: '没有登录账号', submitted: '本人提交', handed_in: '代交', accepted: '核对通过',
  returned: '退回本人', told: '通知本人', not_applicable: '标为不适用', task_done: '入职任务', complete: '完成', cancelled: '收集已取消',
  reminded: '提醒本人', hr_reminded: '提醒人事', escalated: '逾期告知',
};
const WORK = { yes: '允许工作', restricted: '有限制', no: '不允许工作' };
// the date as the rest of the page writes dates; a German-style 24.11. inside a Chinese sentence read as a mistake (patrol 2026-11-20)
const short = iso => (iso ? iso.slice(0, 10) : '—');
const CLOCK = new Intl.DateTimeFormat('de-DE', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', timeZone: 'Europe/Berlin' });
const when = iso => {       // 20.11. 15:56 in site time
  if (!iso) return '';
  const part = Object.fromEntries(CLOCK.formatToParts(new Date(iso)).map(x => [x.type, x.value]));
  return `${part.day}.${part.month}. ${part.hour}:${part.minute}`;
};
const Optional = () => <span className="mz-muted"> · <span>可选</span></span>;
// "what：about what" as the server wrote it: the two halves are separate texts, so each can be shown in the reader's language
function Detail({ text }) {
  const at = text.indexOf('：');
  return at < 0 ? <span>{text}</span> : <><span>{text.slice(0, at)}</span>: <span>{text.slice(at + 1)}</span></>;
}

function nextStep(row) {
  if (row.status === 'complete') return '材料齐了，接着办岗前准备';
  if (row.status === 'cancelled') return row.closed_reason ? `已取消：${row.closed_reason}` : '已取消';
  if (row.progress.waiting > 0) return `等人事核对 ${row.progress.waiting} 项`;
  if (!row.has_login) return '本人没有登录账号：请驻仓经理或人事代交';
  return row.next_reminder ? `还差 ${row.progress.missing} 项没交，系统 ${short(row.next_reminder)} 再提醒本人`
    : `还差 ${row.progress.missing} 项没交，提醒已发完：请联系本人或代交`;
}

/** The four steps of a case with where it stands: list sent → handed in → checked → done. */
export function Steps({ row }) {
  const p = row.progress;
  const closed = row.status === 'cancelled';
  const steps = [
    { label: '清单已发', done: true },
    { label: `提交 ${p.handed_in}/${p.required}`, done: p.missing === 0, now: !closed && p.missing > 0 },
    { label: `人事核对 ${p.done}/${p.required}`, done: p.done === p.required, now: !closed && p.waiting > 0 },
    { label: '完成', done: row.status === 'complete' },
  ];
  return (
    <ol className="ob-steps" style={{ display: 'flex', gap: 4, listStyle: 'none', margin: 0, padding: 0, minWidth: 330 }}>
      {steps.map((step, i) => (
        <li key={step.label} data-done={step.done} data-now={!!step.now} style={{
          flex: 1, padding: '5px 6px', borderRadius: 7, fontSize: 11, textAlign: 'center', whiteSpace: 'nowrap',
          border: '1px solid ' + (step.now ? 'var(--ac)' : 'var(--bd)'), fontWeight: step.now ? 650 : 400,
          background: step.done ? 'color-mix(in srgb, var(--ok, #2e7d32) 14%, var(--bg))' : step.now ? 'color-mix(in srgb, var(--ac) 10%, var(--bg))' : 'var(--bg2)',
          color: step.done ? 'var(--ok, #2e7d32)' : step.now ? 'var(--ac)' : 'var(--tx3)', opacity: closed ? 0.55 : 1,
        }}><bdi>{i + 1}</bdi> <span>{step.label}</span></li>
      ))}
    </ol>
  );
}

function ItemCard({ item, caseId, employeeId, token, toast, onChange, permitOnFile }) {
  const [values, setValues] = useState(item.values || {});
  const [work, setWork] = useState('yes');
  const [restriction, setRestriction] = useState('');
  const [mode, setMode] = useState(null);          // 'return' | 'na'
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const picker = useRef(null);
  useEffect(() => { setValues(item.values || {}); setMode(null); setNote(''); }, [item.status, item.submitted_at]); // eslint-disable-line react-hooks/exhaustive-deps
  const done = item.status === 'accepted' || item.status === 'not_applicable';
  const noPermit = item.code === 'permit' && values.permit_type === 'not_required';
  const run = async work_ => { setBusy(true); try { onChange(await work_()); } catch (e) { toast(e.message, 'err'); } finally { setBusy(false); } };
  const post = (action, body) => run(() => api(`${A}/cases/${caseId}/items/${item.code}/${action}`, { method: 'POST', token, body }));
  const upload = file => run(async () => {
    const form = new FormData(); form.append('file', file);
    const r = await fetch(`${A}/cases/${caseId}/items/${item.code}/files`, { method: 'POST', body: form, credentials: 'same-origin', headers: token ? { Authorization: 'Bearer ' + token } : {} });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || '上传失败，请再试一次');
    return r.json();
  });
  const view = file => fetchBlob(`${A}/cases/${caseId}/files/${file.id}`, token).then(blob => window.open(URL.createObjectURL(blob), '_blank')).catch(e => toast(e.message, 'err'));
  const color = { accepted: 'var(--ok, #2e7d32)', not_applicable: 'var(--tx3)', returned: 'var(--rd, #c0392b)', submitted: 'var(--ac)' }[item.status] || 'var(--tx2)';
  return (
    <section className="mz-card ob-check" data-code={item.code} data-status={item.status} style={{ padding: 14, display: 'grid', gap: 8 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <b>{item.label}{!item.required && <Optional />}</b>
        <span className="mz-tag" style={{ color }}>{ITEM_STATUS[item.status] || item.status}
          {item.checked_by && done && <span className="mz-muted"> · <bdi>{item.checked_by}</bdi></span>}</span>
      </div>
      {item.status === 'submitted' && <div className="mz-muted">{`${when(item.submitted_at)} 提交`}{item.submitted_by && <> · <bdi>{item.submitted_by}</bdi></>}</div>}
      {item.remark && <div style={{ fontSize: 12 }}>本人的备注：<bdi>{item.remark}</bdi></div>}
      {(item.status === 'returned' || item.status === 'not_applicable') && item.return_reason && <div style={{ fontSize: 12 }}>{item.status === 'returned' ? '退回原因' : '不适用的说明'}：<bdi>{item.return_reason}</bdi></div>}
      {item.status === 'accepted' && <div className="mz-muted">资料已经写进花名册，文件在人事档案里。</div>}
      {!done && <>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 8 }}>
          {item.fields.filter(field => !(noPermit && field.name !== 'permit_type')).map(field => (
            <label key={field.name} style={{ display: 'grid', gap: 3, fontSize: 12 }}><span>{field.label}{!field.required && <Optional />}</span>
              {field.kind === 'choice' ? (
                <select className="fi" value={values[field.name] ?? ''} disabled={busy} onChange={e => setValues(v => ({ ...v, [field.name]: e.target.value }))}>
                  <option value="">—</option>
                  {field.options.map(option => <option key={option} value={option}>{field.name === 'permit_type' ? PERMIT_TYPES[option] || option : option}</option>)}
                </select>
              ) : <input className="fi" type={field.kind === 'date' ? 'date' : 'text'} dir="auto" value={values[field.name] ?? ''} disabled={busy}
                    onChange={e => setValues(v => ({ ...v, [field.name]: e.target.value }))} />}
            </label>
          ))}
          {item.code === 'permit' && !noPermit && <>
            <label style={{ display: 'grid', gap: 3, fontSize: 12 }}>是否允许工作（人事核对后填）
              <select className="fi" value={work} disabled={busy} onChange={e => setWork(e.target.value)}>{Object.entries(WORK).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
            {work === 'restricted' && <label style={{ display: 'grid', gap: 3, fontSize: 12 }}>许可上的附加条件
              <input className="fi" dir="auto" value={restriction} disabled={busy} maxLength={300} onChange={e => setRestriction(e.target.value)} /></label>}
          </>}
        </div>
        {item.files_mode && !noPermit && (
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', fontSize: 12 }}>
            {(item.files || []).map((file, i) => <button key={file.id} type="button" className="mz-btn mz-btn-s" onClick={() => view(file)}>{`查看文件 ${i + 1}`}</button>)}
            {(item.files || []).length === 0 && <span className="mz-muted">{item.code === 'permit' ? (permitOnFile ? '本人没有上传；人事档案里已有工作许可文件' : '还没有复印件：必须有一份才能通过') : '没有上传文件'}</span>}
            {(item.files || []).length < item.max_files && <>
              <input ref={picker} type="file" accept="image/*,application/pdf" hidden onChange={e => { const file = e.target.files?.[0]; e.target.value = ''; if (file) upload(file); }} />
              <button type="button" className="mz-btn mz-btn-s" disabled={busy} onClick={() => picker.current?.click()}>代传文件</button>
            </>}
          </div>
        )}
        {mode ? (
          <div style={{ display: 'grid', gap: 6 }}>
            <textarea className="fi" dir="auto" value={note} maxLength={500} autoFocus placeholder={mode === 'return' ? '哪里不对？本人会看到这句话' : '为什么这一项不适用？'}
              onChange={e => setNote(e.target.value)} style={{ width: '100%', minHeight: 52, boxSizing: 'border-box' }} />
            <div style={{ display: 'flex', gap: 8 }}>
              <button type="button" className="mz-btn mz-btn-primary mz-btn-s" disabled={busy || note.trim().length < 3}
                onClick={() => post(mode === 'return' ? 'return' : 'not-applicable', { note })}>{mode === 'return' ? '确认退回' : '确认不适用'}</button>
              <button type="button" className="mz-btn mz-btn-s" disabled={busy} onClick={() => { setMode(null); setNote(''); }}>不改了</button>
            </div>
          </div>
        ) : (
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <button type="button" className="mz-btn mz-btn-primary mz-btn-s" disabled={busy}
              onClick={() => post('accept', { values, ...(item.code === 'permit' && !noPermit ? { work_allowed: work, restriction } : {}) })}>
              {item.status === 'submitted' ? '核对通过' : '代填并通过'}</button>
            {item.status === 'submitted' && <button type="button" className="mz-btn mz-btn-s" disabled={busy} onClick={() => setMode('return')}>退回给本人</button>}
            {item.status !== 'submitted' && <button type="button" className="mz-btn mz-btn-s" disabled={busy} title="先交上来，由另一位人事核对"
              onClick={() => run(async () => { await api(`${A}/for/${employeeId}/items/${item.code}`, { method: 'PUT', token, body: { values } }); return api(`${A}/cases/${caseId}`, { token }); })}>只代交，留给同事核对</button>}
            <button type="button" className="mz-btn mz-btn-s" disabled={busy} onClick={() => setMode('na')}>这一项不适用</button>
          </div>
        )}
      </>}
      {item.status === 'not_applicable' && !mode && <button type="button" className="mz-btn mz-btn-s" style={{ justifySelf: 'start' }} disabled={busy} onClick={() => setMode('return')}>还是要交：退回给本人</button>}
      {item.status === 'not_applicable' && mode === 'return' && (
        <div style={{ display: 'grid', gap: 6 }}>
          <textarea className="fi" dir="auto" value={note} maxLength={500} autoFocus placeholder="要交什么？本人会看到这句话" onChange={e => setNote(e.target.value)} style={{ width: '100%', minHeight: 52, boxSizing: 'border-box' }} />
          <div style={{ display: 'flex', gap: 8 }}>
            <button type="button" className="mz-btn mz-btn-primary mz-btn-s" disabled={busy || note.trim().length < 3} onClick={() => post('return', { note })}>确认退回</button>
            <button type="button" className="mz-btn mz-btn-s" disabled={busy} onClick={() => { setMode(null); setNote(''); }}>不改了</button>
          </div>
        </div>
      )}
    </section>
  );
}

function CaseModal({ id, token, toast, onClose }) {
  const [d, setD] = useState(null);
  const [stopping, setStopping] = useState(false);
  const [reason, setReason] = useState('');
  useEffect(() => { api(`${A}/cases/${id}`, { token }).then(setD).catch(e => { toast(e.message, 'err'); onClose(); }); }, [id, token]); // eslint-disable-line react-hooks/exhaustive-deps
  if (d === null) return <Modal title="入职材料" onClose={onClose} wide><Loading /></Modal>;
  const open = d.status === 'collecting' || d.status === 'checking';
  const act = (path, body) => api(`${A}/cases/${id}/${path}`, { method: 'POST', token, body }).then(setD).catch(e => toast(e.message, 'err'));
  return (
    <Modal title={`入职材料 · ${d.name}`} onClose={onClose} wide>
      <div style={{ display: 'grid', gap: 12 }}>
        <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between' }}>
          <div style={{ overflowX: 'auto' }}><Steps row={d} /></div>
          <div className="mz-muted" style={{ fontSize: 12 }}>
            <bdi>{d.emp_no}</bdi> · {d.warehouse || '—'} · {d.join_date ? `入职 ${d.join_date}` : '入职日期未填'} · {`截止日 ${d.due_date}`}
            {d.overdue_days > 0 && <> · <b style={{ color: 'var(--rd, #c0392b)' }}>{`已过期 ${d.overdue_days} 天`}</b></>}
          </div>
        </div>
        <div style={{ fontSize: 13 }}><b>下一步：</b>{nextStep(d)}{d.reminders_sent > 0 && <span className="mz-muted"> · <span>{`已提醒本人 ${d.reminders_sent} 次`}</span></span>}</div>
        {d.items.map(item => <ItemCard key={item.code} item={item} caseId={id} employeeId={d.employee_id} token={token} toast={toast} onChange={setD} permitOnFile={d.permit_on_file} />)}
        {open && (stopping ? (
          <div style={{ display: 'grid', gap: 6 }}>
            <textarea className="fi" dir="auto" value={reason} maxLength={300} autoFocus placeholder="为什么取消？没核对过的资料和文件会一并删除" onChange={e => setReason(e.target.value)} style={{ width: '100%', minHeight: 52, boxSizing: 'border-box' }} />
            <div style={{ display: 'flex', gap: 8 }}>
              <button type="button" className="mz-btn mz-btn-s" disabled={reason.trim().length < 3} onClick={() => act('cancel', { note: reason }).then(() => setStopping(false))}>确认取消收集</button>
              <button type="button" className="mz-btn mz-btn-s" onClick={() => setStopping(false)}>不取消</button>
            </div>
          </div>
        ) : (
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            {d.progress.missing > 0 && d.has_login && <button type="button" className="mz-btn mz-btn-s" onClick={() => act('remind').then(() => toast('已提醒本人', 'ok'))}>现在再提醒本人一次</button>}
            <button type="button" className="mz-btn mz-btn-s" onClick={() => setStopping(true)}>取消收集</button>
          </div>
        ))}
        <details>
          <summary style={{ cursor: 'pointer', fontSize: 13 }}>{`经过（${d.events.length}）`}</summary>
          <ul style={{ listStyle: 'none', margin: '8px 0 0', padding: 0, display: 'grid', gap: 4, fontSize: 12 }}>
            {d.events.map((event, i) => (
              <li key={i} style={{ display: 'flex', gap: 8 }}>
                <bdi className="mz-muted" style={{ flex: '0 0 92px' }}>{when(event.at)}</bdi>
                <span style={{ flex: '0 0 76px' }}>{EVENTS[event.kind] || event.kind}</span>
                <span style={{ flex: 1, minWidth: 0 }}>{event.actor === '系统' ? <span>系统</span> : <bdi>{event.actor}</bdi>}{event.detail && <> · <Detail text={event.detail} /></>}</span>
              </li>
            ))}
          </ul>
        </details>
      </div>
    </Modal>
  );
}

function StartModal({ token, toast, onClose, onStarted }) {
  const [q, setQ] = useState('');
  const [rows, setRows] = useState(null);
  useEffect(() => {
    const timer = setTimeout(() => api(`${A}/candidates?q=${encodeURIComponent(q)}`, { token }).then(setRows).catch(e => { setRows([]); toast(e.message, 'err'); }), 250);
    return () => clearTimeout(timer);
  }, [q, token]); // eslint-disable-line react-hooks/exhaustive-deps
  const start = person => api(`${A}/cases`, { method: 'POST', token, body: { employee_id: person.employee_id } })
    .then(made => { toast('清单已发出', 'ok'); onStarted(made.id); }).catch(e => toast(e.message, 'err'));
  return (
    <Modal title="发起材料收集" onClose={onClose}>
      <div className="mz-hint" style={{ marginBottom: 8 }}>新录用的人系统会自动发清单。这里给以前入职、花名册资料还不全的人补发：只问还缺的。</div>
      <input className="fi" dir="auto" value={q} placeholder="姓名或工号" onChange={e => setQ(e.target.value)} style={{ width: '100%', boxSizing: 'border-box', marginBottom: 10 }} />
      {rows === null ? <Loading /> : rows.length === 0 ? <div className="mz-empty">没有可以发起的人。</div> : (
        <ul style={{ listStyle: 'none', margin: 0, padding: 0, display: 'grid', gap: 6 }}>
          {rows.map(person => (
            <li key={person.employee_id} style={{ display: 'flex', gap: 10, alignItems: 'center', justifyContent: 'space-between', borderTop: '1px solid var(--bd)', paddingTop: 6 }}>
              <span style={{ minWidth: 0 }}><b>{person.name}</b> <bdi className="mz-muted">{person.emp_no}</bdi>
                <div className="mz-muted">{person.missing.length ? <>花名册还缺：{person.missing.map((name, i) => <span key={name}>{i > 0 && '、'}<span>{name}</span></span>)}</> : '花名册资料齐全'}</div></span>
              <button type="button" className="mz-btn mz-btn-s" onClick={() => start(person)}>发清单</button>
            </li>
          ))}
        </ul>
      )}
    </Modal>
  );
}

export default function OnboardingDocs({ token }) {
  const toast = useToast();
  const location = useLocation();
  const navigate = useNavigate();
  const [data, setData] = useState(null);
  const [closed, setClosed] = useState(false);
  const [starting, setStarting] = useState(false);
  const opened = Number(new URLSearchParams(location.search).get('open')) || null;      // 自动化中心 links here
  const load = useCallback(() => api(`${A}/cases?closed=${closed ? 1 : 0}`, { token }).then(setData)
    .catch(e => { setData({ items: [], summary: { open: 0, to_check: 0, overdue: 0 }, rules: null }); toast(e.message, 'err'); }), [token, closed]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { load(); }, [load]);
  const show = id => navigate(id ? `/onboarding-docs?open=${id}` : '/onboarding-docs', { replace: true });
  if (data === null) return <Loading />;
  const rules = data.rules;
  return (
    <div className="mz">
      <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: 14, flexWrap: 'wrap', gap: 10 }}>
        <div style={{ maxWidth: 760 }}>
          <h2 style={{ margin: 0 }}>入职材料</h2>
          <div className="tm" style={{ marginTop: 6 }}>录用后系统自动把清单发给新人：证件、居留许可、税号、社保号、医保、工资账户。材料由新人在手机上逐项提交，也可以由驻仓经理或人事代交；人事在这里逐项核对：通过的资料直接写进花名册，文件归入人事档案；有问题就退回并写明原因。</div>
          {rules && <div className="mz-hint" style={{ marginTop: 6 }}>{`系统自动跟进：截止日是入职前 ${rules.due_before_start} 天；截止前 ${rules.remind_before.filter(n => n > 0).join(' 天、')} 天和当天提醒本人，过期后每 ${rules.remind_after_every} 天再提醒，共 ${rules.remind_after_times} 次；材料等核对超过 2 天提醒人事；过期第二天和入职前一天告知人事和驻仓经理。`}</div>}
        </div>
        <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
          <label className="mz-muted"><input type="checkbox" checked={closed} onChange={e => setClosed(e.target.checked)} /> 也看已结束的</label>
          <button type="button" className="mz-btn mz-btn-primary mz-btn-s" onClick={() => setStarting(true)}>发起材料收集</button>
        </div>
      </div>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 12 }}>
        <span className="mz-tag">{`进行中 ${data.summary.open} 人`}</span>
        <span className="mz-tag" style={data.summary.to_check ? { color: 'var(--ac)' } : null}>{`等人事核对 ${data.summary.to_check} 人`}</span>
        <span className="mz-tag" style={data.summary.overdue ? { color: 'var(--rd, #c0392b)' } : null}>{`已过期 ${data.summary.overdue} 人`}</span>
      </div>
      {data.items.length === 0 ? <div className="mz-empty">{closed ? '还没有人收过入职材料。' : '现在没有在收入职材料的人。'}</div> : (
        <div style={{ overflowX: 'auto' }}><table className="mz-table" style={{ width: '100%' }}>
          <thead><tr><th>新人</th><th>仓库</th><th>入职</th><th>截止</th><th>走到哪一步</th><th>接下来</th><th /></tr></thead>
          <tbody>{data.items.map(row => (
            <tr key={row.id} data-status={row.status}>
              <td style={{ whiteSpace: 'nowrap' }}><b>{row.name}</b><div className="mz-muted"><bdi>{row.emp_no}</bdi></div></td>
              <td>{row.warehouse || '—'}</td>
              <td style={{ whiteSpace: 'nowrap' }}><bdi>{row.join_date || '—'}</bdi></td>
              <td style={{ whiteSpace: 'nowrap' }}><bdi>{row.due_date}</bdi>{row.overdue_days > 0 && <div style={{ color: 'var(--rd, #c0392b)', fontSize: 11 }}>{`已过期 ${row.overdue_days} 天`}</div>}</td>
              <td><Steps row={row} /></td>
              <td style={{ minWidth: 200, fontSize: 12 }}>{nextStep(row)}</td>
              <td><button type="button" className="mz-btn mz-btn-s" onClick={() => show(row.id)}>{row.status === 'collecting' || row.status === 'checking' ? '办理' : '查看'}</button></td>
            </tr>
          ))}</tbody>
        </table></div>
      )}
      {opened && <CaseModal id={opened} token={token} toast={toast} onClose={() => { show(null); load(); }} />}
      {starting && <StartModal token={token} toast={toast} onClose={() => setStarting(false)} onStarted={id => { setStarting(false); load(); show(id); }} />}
    </div>
  );
}

export { STATUS as ONBOARDING_STATUS };
