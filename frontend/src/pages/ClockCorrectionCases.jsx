import { useEffect, useState } from 'react';
import { api } from '../services/api.js';

const ROOT = '/api/v1/clock/cases';
const STATUS = { open: '待复核', waiting_policy: '待处理规则确认', rejected: '已拒绝', withdrawn: '已撤回' };
const ACTION = { create: '建案', note: '补充意见', waiting_policy: '转待规则确认', reject: '拒绝', withdraw: '撤回' };
const TS_STATUS = { draft: '草稿', wh_pending: '待现场审批', fin_pending: '待财务审批', booked: '已入账',
  rejected: '已拒绝', submitted: '已提交', approved: '已批准' };
const field = 'border border-slate-300 rounded-lg px-3 py-2 w-full bg-white text-slate-900';
const button = 'rounded-lg px-4 py-2 bg-blue-700 text-white disabled:opacity-50';
const today = () => new Intl.DateTimeFormat('en-CA', { timeZone: 'Europe/Berlin' }).format(new Date());

function Records({ data }) {
  if (!data) return null;
  return <div className="space-y-3">
    {(data.closed_periods?.length > 0 || data.accounting_restricted) && <p role="alert" className="bg-red-50 text-red-800 border border-red-200 p-3 rounded-lg">
      涉及已入账、已付或锁定期间{data.closed_periods?.length ? `（${data.closed_periods.join('、')}）` : ''}。
      此入口仅记录案件，不能重开期间或调整账务。</p>}
    <div className="overflow-x-auto"><table className="w-full text-sm"><caption className="text-left font-semibold">原打卡（含作废记录）</caption>
      <thead><tr><th>类型</th><th>时间</th><th>状态</th></tr></thead>
      <tbody>{data.punches.map(p => <tr key={p.id}><td>{p.clock_type === 'in' ? '上班／返岗' : p.reason === 'break' ? '开始休息' : '下班'}</td><td>{p.clock_time}</td><td>{p.voided_at ? '已作废' : '有效'}{p.break_declaration ? ` · 休息申报 ${p.declared_break_minutes ?? '—'} 分钟` : ''}</td></tr>)}</tbody>
    </table>{!data.punches.length && <p>无打卡记录</p>}</div>
    <div className="overflow-x-auto"><table className="w-full text-sm"><caption className="text-left font-semibold">工时记录</caption>
      <thead><tr><th>单号</th><th>起止</th><th>小时</th><th>状态</th><th>已付期间</th></tr></thead>
      <tbody>{data.timesheets.map(t => <tr key={t.id}><td>{t.ts_no}</td><td>{t.start_time}–{t.end_time}</td><td>{t.hours}</td><td>{TS_STATUS[t.approval_status] || t.approval_status}</td><td>{t.paid_period || '—'}</td></tr>)}</tbody>
    </table>{!data.timesheets.length && <p>无工时记录</p>}</div>
  </div>;
}

export default function ClockCorrectionCases({ token }) {
  const [sites, setSites] = useState([]), [people, setPeople] = useState([]), [rows, setRows] = useState([]);
  const [form, setForm] = useState({ work_date: today(), warehouse_code: '', employee_id: '', proposed_start: '08:00',
    proposed_end: '16:00', end_day_offset: 0, reason: '', evidence: '' });
  const [preview, setPreview] = useState(null), [detail, setDetail] = useState(null), [selected, setSelected] = useState(null);
  const [busy, setBusy] = useState(false), [loadingDetail, setLoadingDetail] = useState(false);
  const [error, setError] = useState(''), [notice, setNotice] = useState(''), [note, setNote] = useState('');
  const update = (key, value) => setForm(f => ({ ...f, [key]: value }));
  const refreshList = () => api(ROOT, { token }).then(setRows);
  const refreshAfterSave = () => refreshList().catch(() => setError('操作已保存，但列表刷新失败。请刷新页面核对。'));
  useEffect(() => {
    let live = true;
    Promise.all([api(`${ROOT}/sites`, { token }), api(ROOT, { token })])
      .then(([s, r]) => { if (live) { setSites(s); setRows(r); } }).catch(e => { if (live) setError(e.message); });
    return () => { live = false; };
  }, [token]);
  useEffect(() => {
    let live = true;
    setPeople([]); setPreview(null); setForm(f => ({ ...f, employee_id: '' }));
    if (form.warehouse_code && form.work_date) {
      const q = new URLSearchParams({ warehouse_code: form.warehouse_code, work_date: form.work_date });
      api(`${ROOT}/people?${q}`, { token }).then(p => { if (live) setPeople(p); }).catch(e => { if (live) setError(e.message); });
    }
    return () => { live = false; };
  }, [form.warehouse_code, form.work_date, token]);
  useEffect(() => {
    let live = true;
    setPreview(null);
    if (form.employee_id) {
      const q = new URLSearchParams({ employee_id: form.employee_id, work_date: form.work_date,
        warehouse_code: form.warehouse_code, end_day_offset: form.end_day_offset });
      api(`${ROOT}/context?${q}`, { token }).then(p => { if (live) setPreview(p); }).catch(e => { if (live) setError(e.message); });
    }
    return () => { live = false; };
  }, [form.employee_id, form.work_date, form.warehouse_code, form.end_day_offset, token]);
  useEffect(() => {
    let live = true;
    setDetail(null); setNote('');
    if (selected) {
      setLoadingDetail(true);
      api(`${ROOT}/${selected}`, { token }).then(d => { if (live) setDetail(d); })
        .catch(e => { if (live) setError(e.message); }).finally(() => { if (live) setLoadingDetail(false); });
    }
    return () => { live = false; };
  }, [selected, token]);
  const create = async e => {
    e.preventDefault(); setBusy(true); setError(''); setNotice('');
    try {
      const d = await api(ROOT, { method: 'POST', token, body: { ...form, employee_id: Number(form.employee_id) } });
      setSelected(d.id); setDetail(d); setNotice('案件已保存，原工时与账务未修改。');
      await refreshAfterSave();
    } catch (e) { setError(e.message); } finally { setBusy(false); }
  };
  const act = async action => {
    if (note.trim().length < 5) { setError('请填写至少 5 个字的处理意见'); return; }
    setBusy(true); setError(''); setNotice('');
    try {
      const d = await api(`${ROOT}/${detail.id}/actions`, { method: 'POST', token,
        body: { action, note, expected_version: detail.version, expected_fingerprint: detail.fingerprint } });
      setDetail(d); setNote(''); setNotice('处理意见已保存并发送状态反馈。');
      await refreshAfterSave();
    } catch (e) {
      setError(e.message);
      if (e.status === 409) {
        try { setDetail(await api(`${ROOT}/${detail.id}`, { token })); }
        catch { setDetail(null); }
      }
    } finally { setBusy(false); }
  };
  return <main className="space-y-5">
    <header><h1 className="text-2xl font-bold">运营工时更正案件</h1>
      <p className="text-slate-600 mt-2">由驻仓经理及以上核对原记录、保存证据并反馈处理状态。未结案件期间，普通更正暂停写入；缺卡催办仍按原流程进行。</p></header>
    {error && <p role="alert" className="bg-red-50 text-red-800 p-3 rounded-lg">{error}</p>}
    {notice && <p role="status" className="bg-green-50 text-green-800 p-3 rounded-lg">{notice}</p>}
    <div className="grid xl:grid-cols-2 gap-5">
      <section className="bg-white rounded-xl border p-5 space-y-4"><h2 className="font-bold text-lg">新建案件</h2>
        <form onSubmit={create}><fieldset disabled={busy} className="space-y-4">
          <div className="grid sm:grid-cols-2 gap-3">
            <label>工作日期<input className={field} type="date" required max={today()} value={form.work_date} onChange={e => update('work_date', e.target.value)} /></label>
            <label>现场<select className={field} required value={form.warehouse_code} onChange={e => update('warehouse_code', e.target.value)}><option value="">请选择现场</option>{sites.map(s => <option key={s.code} value={s.code}>{s.name}（{s.code}）</option>)}</select></label>
          </div>
          <label className="block">员工<select className={field} required value={form.employee_id} onChange={e => update('employee_id', e.target.value)}><option value="">请选择有记录的员工</option>{people.map(p => <option key={p.id} value={p.id}>{p.name} · {p.emp_no}</option>)}</select></label>
          {form.warehouse_code && !people.length && <p className="text-sm text-slate-600">请选择有打卡或工时记录的日期；没有记录时不能建案。</p>}
          <Records data={preview} />
          <div className="grid sm:grid-cols-2 gap-3"><label>建议上班时间<input className={field} type="time" required value={form.proposed_start} onChange={e => update('proposed_start', e.target.value)} /></label>
            <label>建议下班时间<input className={field} type="time" required value={form.proposed_end} onChange={e => update('proposed_end', e.target.value)} /></label></div>
          <label className="flex gap-2"><input type="checkbox" checked={!!form.end_day_offset} onChange={e => update('end_day_offset', e.target.checked ? 1 : 0)} />次日结束（跨夜）</label>
          <p className="text-sm text-slate-600">建议时间仅供核对；保存案件不会生成新工时或调整工资。</p>
          <label className="block">更正理由<textarea className={field} required minLength={5} maxLength={500} value={form.reason} onChange={e => update('reason', e.target.value)} /></label>
          <label className="block">证据说明<textarea className={field} required minLength={5} maxLength={2000} placeholder="记录签到表、主管核对结果或相关凭证编号" value={form.evidence} onChange={e => update('evidence', e.target.value)} /></label>
          <button className={button} disabled={busy || !preview}>保存案件</button>
        </fieldset></form>
      </section>
      <section className="bg-white rounded-xl border p-5 space-y-4"><h2 className="font-bold text-lg">现场案件（最近 500 条）</h2>
        {!rows.length && <p>暂无可见案件</p>}
        <ul className="space-y-2">{rows.map(r => <li key={r.id}><button disabled={busy} onClick={() => { setSelected(r.id); setError(''); }} className={`w-full border rounded-lg p-3 text-left ${selected === r.id ? 'border-blue-600 bg-blue-50' : ''}`}>
          {r.emp_name} · {r.work_date} · {r.warehouse_code}<span className="block text-sm">#{r.id} · {STATUS[r.status]}</span></button></li>)}</ul>
        {loadingDetail && <p role="status">正在读取案件…</p>}
        {detail && <article className="border-t pt-4 space-y-4">
          <h3 className="font-bold">案件 #{detail.id} · {STATUS[detail.status]}</h3>
          <p>{detail.reason}</p><p className="whitespace-pre-wrap">证据说明：{detail.evidence}</p>
          <p>建议：{detail.proposal.start}–{detail.proposal.end}{detail.proposal.end_day_offset ? '（次日）' : ''}；仅供核对</p>
          {detail.source_changed && <p role="alert" className="text-amber-800">原记录已变化，请对照建案快照重新核对。</p>}
          <Records data={detail.current} />
          <details><summary>查看建案时快照</summary><Records data={detail.original} /></details>
          <ol className="space-y-2 text-sm">{detail.events.map((e, i) => <li key={i} className="border-l-2 pl-3"><strong>{ACTION[e.action] || e.action}</strong> · {e.actor} · {new Date(e.at).toLocaleString()}<p className="whitespace-pre-wrap">{e.note}</p></li>)}</ol>
          {['open', 'waiting_policy'].includes(detail.status) && <div className="space-y-3">
            <label className="block">处理意见（会通知建案人和员工）<textarea className={field} minLength={5} maxLength={2000} value={note} onChange={e => setNote(e.target.value)} /></label>
            <div className="flex flex-wrap gap-2"><button className={button} disabled={busy || !detail.can_note} onClick={() => act('note')}>补充意见</button>
              {detail.can_review && <><button className={button} disabled={busy} onClick={() => act('waiting_policy')}>转待规则确认</button><button className={button} disabled={busy} onClick={() => act('reject')}>拒绝案件</button></>}
              {detail.can_withdraw && <button className={button} disabled={busy} onClick={() => act('withdraw')}>撤回案件</button>}</div>
            {!detail.can_review && <p className="text-sm text-slate-600">需另一位具现场权限的负责人复核。撤回仅结束本案件，不撤回工时单。</p>}
          </div>}
          <p className="text-sm text-slate-600">工时执行方式尚待确认；此页不能将案件标记为已执行完成。</p>
        </article>}
      </section>
    </div>
  </main>;
}
