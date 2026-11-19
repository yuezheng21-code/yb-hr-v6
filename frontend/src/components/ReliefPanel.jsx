import { useCallback, useEffect, useState } from 'react';
import { UserPlus, Users } from 'lucide-react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { usePolling } from '../context/PageTabContext.jsx';
import { Modal } from './Modal.jsx';
import { BUSINESS_TIMEZONE } from '../i18n/locale.js';

const pad = n => String(n).padStart(2, '0');
const siteTime = iso => new Date(iso).toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit', timeZone: BUSINESS_TIMEZONE });
const siteDay = date => new Intl.DateTimeFormat('sv-SE', { timeZone: BUSINESS_TIMEZONE }).format(date);   // YYYY-MM-DD at the site
const STATUS = { open: ['还在找人', 'var(--og, #b26a00)'], filled: ['人已找齐', 'var(--ok, #2e7d32)'], cancelled: ['已取消', 'var(--tx3)'], expired: ['时间已过，没找齐', 'var(--rd, #c0392b)'] };
const ANSWER = { offered: '等回复', accepted: '已接', declined: '不来', withdrawn: '接了又取消', closed: '已结束' };

/** The next quarter of an hour from now and four hours on, in site time; `tomorrow` when that start is past midnight
 *  (an end at or before the start is the next day: services/relief.window). */
export function defaultWindow(now = new Date(), until = null) {
  const [h, m] = siteTime(now.toISOString()).split(':').map(Number);
  const minutes = Math.ceil((h * 60 + m + 1) / 15) * 15;
  const text = value => `${pad(Math.floor((value % 1440) / 60))}:${pad(value % 60)}`;
  return { start: text(minutes), end: until || text(minutes + 240), tomorrow: minutes >= 1440 };
}

/** 替岗 (owner, 2026-11-18): the staffing gap forecast of this site, 「要人」 (the shift is offered to our own staff who
 *  take such shifts; first come, first served), the answers, and who is in the pool. services/staffing_gap, services/relief. */
export default function ReliefPanel({ token, warehouse, packages = [], types = [] }) {
  const toast = useToast();
  const [gap, setGap] = useState(null);
  const [requests, setRequests] = useState([]);
  const [pool, setPool] = useState(null);          // null = closed
  const [poolCount, setPoolCount] = useState(null);
  const [form, setForm] = useState(null);          // null = closed
  const [preview, setPreview] = useState(null);
  const [busy, setBusy] = useState(false);
  const code = encodeURIComponent(warehouse || '');

  const load = useCallback(() => {
    if (!warehouse) return;
    api(`/api/v1/work-jobs/gaps?warehouse_code=${code}`, { token }).then(rows => setGap(rows[0] || null)).catch(() => setGap(null));
    api(`/api/v1/relief/requests?warehouse_code=${code}&days=2`, { token }).then(setRequests).catch(() => setRequests([]));
  }, [warehouse, code, token]);
  usePolling(load, 30000);
  // the pool changes rarely: read with the site and after a change here, not with every poll
  const loadPoolCount = useCallback(() => {
    if (!warehouse) return;
    api(`/api/v1/relief/pool?warehouse_code=${code}`, { token })
      .then(rows => setPoolCount([rows.filter(p => p.available).length, rows.length])).catch(() => setPoolCount(null));
  }, [warehouse, code, token]);
  useEffect(() => { setForm(null); setPool(null); setPreview(null); loadPoolCount(); }, [warehouse, loadPoolCount]);

  const openForm = fromGap => {
    const { tomorrow, ...win } = defaultWindow(new Date(), fromGap ? siteTime(fromGap.until) : null);
    const day = new Date(Date.now() + (tomorrow ? 86400000 : 0));
    setPreview(null);
    setForm({ work_date: siteDay(day), ...win, headcount: fromGap ? fromGap.people_short : 1, work_package_id: '', operation_type_id: '',
      note: '', source: fromGap ? 'forecast' : 'manual' });
  };
  const body = () => ({ warehouse_code: warehouse, work_date: form.work_date, start: form.start, end: form.end, headcount: Number(form.headcount) || 1,
    work_package_id: form.work_package_id ? Number(form.work_package_id) : null, operation_type_id: form.operation_type_id ? Number(form.operation_type_id) : null,
    note: form.note || null, source: form.source });
  const set = (key, value) => { setPreview(null); setForm(f => ({ ...f, [key]: value })); };
  const run = async fn => { setBusy(true); try { await fn(); } catch (e) { toast(e.message, 'err'); } finally { setBusy(false); } };
  const check = () => run(async () => setPreview(await api('/api/v1/relief/preview', { method: 'POST', token, body: body() })));
  const send = () => run(async () => {
    const made = await api('/api/v1/relief/requests', { method: 'POST', token, body: body() });
    toast(made.offered ? `已发给 ${made.offered} 人，等他们在手机上回复` : '已记下，但现在没有可以问的人', made.offered ? 'ok' : 'err');
    setForm(null); setPreview(null); load();
  });
  const cancel = request => {
    if (!window.confirm(`取消这个要人需求？\n${request.start}–${request.end}\n已经接了的人会收到取消通知。`)) return;
    run(async () => { await api(`/api/v1/relief/requests/${request.id}/cancel`, { method: 'POST', token }); load(); });
  };
  const openPool = () => run(async () => setPool(await api(`/api/v1/relief/pool?warehouse_code=${code}`, { token })));
  const togglePool = person => run(async () => {
    await api(`/api/v1/relief/pool/${person.employee_id}`, { method: 'PUT', token, body: { available: !person.available } });
    setPool(rows => rows.map(p => (p.employee_id === person.employee_id ? { ...p, available: !p.available } : p)));
    loadPoolCount();
  });

  const reasons = preview ? Object.entries(preview.excluded.reduce((all, x) => ({ ...all, [x.reason]: [...(all[x.reason] || []), x.name] }), {})) : [];
  if (!warehouse) return null;
  return (
    <div className="mz-card" style={{ padding: 14, marginBottom: 14 }}>
      <div className="ab" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
        <div>
          <b>替岗 · 要人</b>
          <div className="tm">人手不够时点「要人」：系统把这个班发到愿意接临时班的自有员工手机上，谁先接谁上。休息不够、工时会超的人不会被问。</div>
        </div>
        <div className="ab" style={{ gap: 8 }}>
          <button className="mz-btn mz-btn-s" disabled={busy} onClick={openPool}><Users size={14} /> {poolCount ? `人员池 ${poolCount[0]} / ${poolCount[1]}` : '人员池'}</button>
          <button className="mz-btn mz-btn-s mz-btn-p" onClick={() => openForm(null)}><UserPlus size={14} /> 要人</button>
        </div>
      </div>

      {gap && (
        <div className="rp-gap" role="status">
          <div className="ab" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
            <b>{`人手缺口：还缺 ${gap.people_short} 人`}</b>
            <button className="mz-btn mz-btn-s mz-btn-p" onClick={() => openForm(gap)}>按这个缺口要人</button>
          </div>
          <div style={{ marginTop: 4 }}>{`照现在的进度，${gap.jobs.length} 个任务到 ${siteTime(gap.until)} 干不完，还差 ${gap.short_hours} 个工时。现在叫人还来得及。`}</div>
          <ul>{gap.jobs.map(job => (
            <li key={job.job_id}><bdi>{job.title}</bdi>{job.unit ? <span className="tm">（<bdi>{job.unit}</bdi>）</span> : null}{' · '}
              <span className="tm">{`还剩 ${job.remaining_qty}，每人每小时 ${job.pace}，要 ${job.needed_hours} 个工时，现有的人只够 ${job.available_hours} 个工时`}</span>
              {job.leaving.map(p => <span key={p.name} className="tm">{' · '}<bdi>{p.name}</bdi> <span>{`最晚 ${p.at} 下班`}</span></span>)}
            </li>
          ))}</ul>
        </div>
      )}

      {requests.length === 0 ? <div className="tm" style={{ marginTop: 10 }}>这两天还没有要过人。</div> : (
        <div style={{ marginTop: 10 }}>{requests.map(r => (
          <div key={r.id} className="rp-req">
            <div className="ab" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
              <span><b><bdi>{r.work_date.slice(5)} {r.start}–{r.end}</bdi></b>
                <span className="mz-tag" style={{ marginInlineStart: 8, color: STATUS[r.status]?.[1] }}>{STATUS[r.status]?.[0] || r.status}</span>
                <span className="tm" style={{ marginInlineStart: 8 }}>{`要 ${r.headcount} 人 · 问了 ${r.offered} 人 · 已接 ${r.accepted} · 到岗 ${r.arrived}`}</span>
                {r.missing > 0 && ['open', 'expired'].includes(r.status) && <span style={{ marginInlineStart: 8, color: 'var(--rd, #c0392b)', fontWeight: 600 }}>{`还差 ${r.missing} 人`}</span>}</span>
              {['open', 'filled'].includes(r.status) && <button className="mz-link" disabled={busy} onClick={() => cancel(r)}>取消</button>}
            </div>
            {r.note && <div className="tm"><bdi>{r.note}</bdi></div>}
            {r.people.length > 0 && <div className="rp-people">{r.people.map(p => (
              <span key={p.offer_id} className={`rp-person ${p.status}${p.arrived ? ' here' : ''}`}><bdi>{p.name}</bdi> · {p.status === 'accepted' ? (p.arrived ? '已到岗' : '已接，还没到') : ANSWER[p.status] || p.status}</span>
            ))}</div>}
            {r.missing > 0 && r.status === 'open' && r.offered === r.declined + r.accepted && <div className="tm" style={{ color: 'var(--rd, #c0392b)' }}>自有员工里没有人可以问了：请联系供应商。</div>}
          </div>
        ))}</div>
      )}

      {form && <Modal title={`要人 · ${warehouse}`} onClose={() => setForm(null)}>
        <div className="rp-form">
          <label>日期<input className="mz-input" type="date" value={form.work_date} onChange={e => set('work_date', e.target.value)} /></label>
          <label>从<input className="mz-input" type="time" value={form.start} onChange={e => set('start', e.target.value)} /></label>
          <label>到<input className="mz-input" type="time" value={form.end} onChange={e => set('end', e.target.value)} /></label>
          <label>人数<input className="mz-input" type="number" min="1" max="50" value={form.headcount} onChange={e => set('headcount', e.target.value)} /></label>
          {packages.length > 0 && <label>工作包（可不选）<select className="mz-select" value={form.work_package_id} onChange={e => set('work_package_id', e.target.value)}>
            <option value="">不限</option>{packages.map(p => <option key={p.id} value={p.id}>{p.package_no} · {p.name}</option>)}</select></label>}
          {types.length > 0 && <label>作业类型（可不选）<select className="mz-select" value={form.operation_type_id} onChange={e => set('operation_type_id', e.target.value)}>
            <option value="">不限</option>{types.map(t => <option key={t.id} value={t.id}>{t.name}</option>)}</select></label>}
          <label style={{ gridColumn: '1 / -1' }}>说明（工人会看到，可不填）<input className="mz-input" maxLength={300} value={form.note} placeholder="如：卸 TEMU 的柜子" onChange={e => set('note', e.target.value)} /></label>
        </div>
        <div className="tm" style={{ marginTop: 8 }}>选了工作包，只问派驻在这个工作包上的人；选了作业类型，只问有这项资质的人。临时班是自愿的：工人可以不接。</div>
        {preview && (
          <div className="rp-preview">
            <b>{preview.eligible.length ? `会问 ${preview.eligible.length} 人（${preview.hours} 小时的班）` : '现在没有可以问的人'}</b>
            {preview.eligible.length > 0 && <div><bdi>{preview.eligible.map(p => p.name).join('、')}</bdi></div>}
            {reasons.length > 0 && <div className="tm" style={{ marginTop: 6 }}>不会问的人：</div>}
            {reasons.map(([reason, names]) => <div key={reason} className="tm">{reason}：<bdi>{names.join('、')}</bdi></div>)}
            {!preview.eligible.length && <div className="tm" style={{ marginTop: 6 }}>可以先在「人员池」里登记愿意接临时班的人，或者联系供应商。发出后这个需求会记下来。</div>}
          </div>
        )}
        <div className="mz-actions" style={{ justifyContent: 'flex-end', marginTop: 12 }}>
          <button className="mz-btn" disabled={busy} onClick={check}>先看会问谁</button>
          <button className="mz-btn mz-btn-p" disabled={busy || !form.start || !form.end} onClick={send}>发出邀请</button>
        </div>
      </Modal>}

      {pool && <Modal title={`人员池 · ${warehouse}`} onClose={() => setPool(null)}>
        <div className="tm" style={{ marginBottom: 10 }}>勾上的人，有临时班时会收到邀请。要本人同意才勾；本人也可以在手机「我的任务」里自己开关。</div>
        {pool.length === 0 ? <div className="mz-empty">这个仓库还没有自有的现场员工。</div> : (
          <div className="rp-pool">{pool.map(p => (
            <label key={p.employee_id}><input type="checkbox" checked={p.available} disabled={busy} onChange={() => togglePool(p)} />
              <span><bdi>{p.name}</bdi> <small className="tm"><bdi>{p.emp_no}</bdi></small>{!p.has_login && <small style={{ color: 'var(--rd, #c0392b)' }}> · 没有登录账号，收不到邀请</small>}</span></label>
          ))}</div>
        )}
      </Modal>}
    </div>
  );
}
