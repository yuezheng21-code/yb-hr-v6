import { useLang } from '../context/LangContext.jsx';
import { formatDate, formatDateTime, formatNumber, businessToday } from '../i18n/locale.js';
import { uiText as ui } from '../i18n/uiText.js';
import { useEffect, useState } from 'react';
import { api } from '../services/api.js';
import '../styles/cases.css';

const ROOT = '/api/v1/clock/cases';
const STATUS = { open: '待复核', waiting_policy: '待处理规则确认', rejected: '已拒绝', withdrawn: '已撤回' };
const ACTION = { create: '建案', note: '补充意见', waiting_policy: '转待规则确认', reject: '拒绝', withdraw: '撤回', expired_request: '超期申请并入' };
const TS_STATUS = { draft: '草稿', wh_pending: '待现场审批', fin_pending: '待财务审批', booked: '已入账',
  rejected: '已拒绝', submitted: '已提交', approved: '已批准' };
/** A correction request the 7-day window overtook (F-24), worded in the reader's language from the structured fields the server
 *  keeps (the worker's own reason is the only free text). `site`: the case's warehouse — shown when the request came from another. */
export const parseRequest = note => { try { const r = JSON.parse(note); return r && typeof r === 'object' && r.id ? r : null; } catch { return null; } };
export function ExpiredRequest({ request: r, site, lead, lang }) {
  return <>{ui(lead)} <bdi>#{r.id}</bdi>: {ui(`${r.kind === 'add' ? '补' : '作废'}${r.clock_type === 'in' ? '上班卡' : '下班卡'}`)} <bdi dir="ltr">{r.clock_time}</bdi>{r.day_offset ? ui('（次日）') : ''}
    {r.requested_by && <> · <bdi>{r.requested_by}</bdi></>}{r.created_at && <> · {ui('提交于')} {formatDateTime(r.created_at, lang)}</>}
    {r.warehouse_code && r.warehouse_code !== site && <> · {ui('现场')} <bdi>{r.warehouse_code}</bdi></>}</>;
}
/** The words of a case: the reason (a worker's own, for an expired request) and the evidence note, each isolated — they are what a
 *  person typed, in any language, next to our label. */
export function CaseWords({ detail }) {
  return <><p>{detail.proposal?.request && <>{ui('申请人写的原因')}: </>}<bdi>{detail.reason}</bdi></p>{detail.evidence && <p className="cc-pre">{ui('证据说明')}: <bdi>{detail.evidence}</bdi></p>}</>;
}
const field = 'cc-field';
const button = 'cc-btn';
const today = businessToday;

export function Records({ data }) {
  const { lang } = useLang();
  if (!data) return null;
  return <div className="cc-s3">
    {(data.closed_periods?.length > 0 || data.accounting_restricted) && <p role="alert" className="cc-alert">{ui("涉及已入账、已付或锁定期间")}{data.closed_periods?.length ? `（${data.closed_periods.join('、')}）` : ''}. {ui('此入口仅记录案件，不能重开期间或调整账务。')}</p>}
    <div className="cc-scroll"><table className="cc-table"><caption className="cc-cap">{ui("原打卡（含作废记录）")}</caption>
      <thead><tr><th>{ui("类型")}</th><th>{ui("时间")}</th><th>{ui("状态")}</th></tr></thead>
      <tbody>{data.punches.map(p => <tr key={p.id}><td>{ui(p.clock_type === 'in' ? '上班／返岗' : p.reason === 'break' ? '开始休息' : '下班')}</td><td><bdi>{p.clock_time}</bdi></td><td>{ui(p.voided_at ? '已作废' : '有效')}{p.break_declaration && <> · {ui('休息申报')} {formatNumber(p.declared_break_minutes, lang)} {ui('分钟')}</>}</td></tr>)}</tbody>
    </table>{!data.punches.length && <p>{ui("无打卡记录")}</p>}</div>
    <div className="cc-scroll"><table className="cc-table"><caption className="cc-cap">{ui("工时记录")}</caption>
      <thead><tr><th>{ui("单号")}</th><th>{ui("起止")}</th><th>{ui("小时")}</th><th>{ui("状态")}</th><th>{ui("已付期间")}</th></tr></thead>
      <tbody>{data.timesheets.map(t => <tr key={t.id}><td><bdi>{t.ts_no}</bdi></td><td><bdi>{t.start_time}–{t.end_time}</bdi></td><td>{formatNumber(t.hours, lang)}</td><td>{ui(TS_STATUS[t.approval_status] || t.approval_status)}</td><td>{t.paid_period ? <bdi>{t.paid_period}</bdi> : '—'}</td></tr>)}</tbody>
    </table>{!data.timesheets.length && <p>{ui("无工时记录")}</p>}</div>
  </div>;
}

/** The note of a case event: an attached expired request is stored as the structured request (see the server), anything else is free text. */
export const eventNote = (e, site, lang) => {
  const r = e.action === 'expired_request' ? parseRequest(e.note) : null;
  if (!r) return <p className="cc-pre"><bdi>{e.note}</bdi></p>;
  return <p className="cc-pre"><ExpiredRequest request={r} site={site} lead="并入的超期更正申请" lang={lang} />{r.reason && <><br />{ui('申请人写的原因')}: <bdi>{r.reason}</bdi></>}</p>;
};

export default function ClockCorrectionCases({ token }) {
  const { lang } = useLang();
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
      .then(([s, r]) => { if (live) { setSites(s); setRows(r); } }).catch(e => { if (live) setError(e.sourceMessage || e.message); });
    return () => { live = false; };
  }, [token]);
  useEffect(() => {
    let live = true;
    setPeople([]); setPreview(null); setForm(f => ({ ...f, employee_id: '' }));
    if (form.warehouse_code && form.work_date) {
      const q = new URLSearchParams({ warehouse_code: form.warehouse_code, work_date: form.work_date });
      api(`${ROOT}/people?${q}`, { token }).then(p => { if (live) setPeople(p); }).catch(e => { if (live) setError(e.sourceMessage || e.message); });
    }
    return () => { live = false; };
  }, [form.warehouse_code, form.work_date, token]);
  useEffect(() => {
    let live = true;
    setPreview(null);
    if (form.employee_id) {
      const q = new URLSearchParams({ employee_id: form.employee_id, work_date: form.work_date,
        warehouse_code: form.warehouse_code, end_day_offset: form.end_day_offset });
      api(`${ROOT}/context?${q}`, { token }).then(p => { if (live) setPreview(p); }).catch(e => { if (live) setError(e.sourceMessage || e.message); });
    }
    return () => { live = false; };
  }, [form.employee_id, form.work_date, form.warehouse_code, form.end_day_offset, token]);
  useEffect(() => {
    let live = true;
    setDetail(null); setNote('');
    if (selected) {
      setLoadingDetail(true);
      api(`${ROOT}/${selected}`, { token }).then(d => { if (live) setDetail(d); })
        .catch(e => { if (live) setError(e.sourceMessage || e.message); }).finally(() => { if (live) setLoadingDetail(false); });
    }
    return () => { live = false; };
  }, [selected, token]);
  const create = async e => {
    e.preventDefault(); setBusy(true); setError(''); setNotice('');
    try {
      const d = await api(ROOT, { method: 'POST', token, body: { ...form, employee_id: Number(form.employee_id) } });
      setSelected(d.id); setDetail(d); setNotice('案件已保存，原工时与账务未修改。');
      await refreshAfterSave();
    } catch (e) { setError(e.sourceMessage || e.message); } finally { setBusy(false); }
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
      setError(e.sourceMessage || e.message);
      if (e.status === 409) {
        try { setDetail(await api(`${ROOT}/${detail.id}`, { token })); }
        catch { setDetail(null); }
      }
    } finally { setBusy(false); }
  };
  return <main className="cc-s5" data-no-i18n>
    <header><h1 className="cc-h1">{ui("运营工时更正案件")}</h1>
      <p className="cc-lead">{ui("由驻仓经理及以上核对原记录、保存证据并反馈处理状态。未结案件期间，普通更正暂停写入；缺卡催办仍按原流程进行。")}</p></header>
    {error && <p role="alert" className="cc-alert">{ui(error)}</p>}
    {notice && <p role="status" className="cc-ok">{ui(notice)}</p>}
    <div className="cc-columns">
      <section className="cc-card"><h2 className="cc-h2">{ui("新建案件")}</h2>
        <form onSubmit={create}><fieldset disabled={busy} className="cc-s4">
          <div className="cc-grid2">
            <label>{ui("工作日期")}<input className={field} type="date" required max={today()} value={form.work_date} onChange={e => update('work_date', e.target.value)} /></label>
            <label>{ui("现场")}<select className={field} required value={form.warehouse_code} onChange={e => update('warehouse_code', e.target.value)}><option value="">{ui("请选择现场")}</option>{sites.map(s => <option key={s.code} value={s.code}>{s.name} ({s.code})</option>)}</select></label>
          </div>
          <label className="cc-block">{ui("员工")}<select className={field} required value={form.employee_id} onChange={e => update('employee_id', e.target.value)}><option value="">{ui("请选择有记录的员工")}</option>{people.map(p => <option key={p.id} value={p.id}>{p.name} · {p.emp_no}</option>)}</select></label>
          {form.warehouse_code && !people.length && <p className="cc-note">{ui("请选择有打卡或工时记录的日期；没有记录时不能建案。")}</p>}
          <Records data={preview} />
          <div className="cc-grid2"><label>{ui("建议上班时间")}<input className={field} type="time" required value={form.proposed_start} onChange={e => update('proposed_start', e.target.value)} /></label>
            <label>{ui("建议下班时间")}<input className={field} type="time" required value={form.proposed_end} onChange={e => update('proposed_end', e.target.value)} /></label></div>
          <label className="cc-check"><input type="checkbox" checked={!!form.end_day_offset} onChange={e => update('end_day_offset', e.target.checked ? 1 : 0)} />{ui("次日结束（跨夜）")}</label>
          <p className="cc-note">{ui("建议时间仅供核对；保存案件不会生成新工时或调整工资。")}</p>
          <label className="cc-block">{ui("更正理由")}<textarea className={field} required minLength={5} maxLength={500} value={form.reason} onChange={e => update('reason', e.target.value)} /></label>
          <label className="cc-block">{ui("证据说明")}<textarea className={field} required minLength={5} maxLength={2000} placeholder={ui("记录签到表、主管核对结果或相关凭证编号")} value={form.evidence} onChange={e => update('evidence', e.target.value)} /></label>
          <button className={button} disabled={busy || !preview}>{ui("保存案件")}</button>
        </fieldset></form>
      </section>
      <section className="cc-card"><h2 className="cc-h2">{ui("现场案件（最近 500 条）")}</h2>
        {!rows.length && <p>{ui("暂无可见案件")}</p>}
        <ul className="cc-s2">{rows.map(r => <li key={r.id}><button disabled={busy} onClick={() => { setSelected(r.id); setError(''); }} className="cc-pick" aria-current={selected === r.id ? 'true' : undefined}>
          <bdi>{r.emp_name}</bdi> · {formatDate(r.work_date, lang)} · <bdi>{r.warehouse_code}</bdi><span className="cc-block cc-small">#{r.id} · {ui(STATUS[r.status])}</span></button></li>)}</ul>
        {loadingDetail && <p role="status">{ui("正在读取案件…")}</p>}
        {detail && <article className="cc-detail">
          <h3 className="cc-h3">{ui('案件')} <bdi>#{detail.id}</bdi> · {ui(STATUS[detail.status])}{detail.created_by === 'system' && <> · {ui('系统转入')}</>}</h3>
          <CaseWords detail={detail} />
          {detail.proposal.request
            ? <p><ExpiredRequest request={detail.proposal.request} site={detail.warehouse_code} lead="来自超期的更正申请" lang={lang} /> · {ui('仅供核对')}</p>
            : <p>{ui('建议')}: <bdi>{detail.proposal.start}–{detail.proposal.end}</bdi>{detail.proposal.end_day_offset ? ui('（次日）') : ''} · {ui('仅供核对')}</p>}
          {detail.source_changed && <p role="alert" className="cc-warn">{ui("原记录已变化，请对照建案快照重新核对。")}</p>}
          <Records data={detail.current} />
          <details><summary>{ui("查看建案时快照")}</summary><Records data={detail.original} /></details>
          <ol className="cc-s2 cc-small">{detail.events.map((e, i) => <li key={i} className="cc-event"><strong>{ui(ACTION[e.action] || e.action)}</strong> · {e.actor === 'system' ? ui('系统') : <bdi>{e.actor}</bdi>} · {formatDateTime(e.at, lang)}{eventNote(e, detail.warehouse_code, lang)}</li>)}</ol>
          {['open', 'waiting_policy'].includes(detail.status) && <div className="cc-s3">
            <label className="cc-block">{ui("处理意见（会通知建案人和员工）")}<textarea className={field} minLength={5} maxLength={2000} value={note} onChange={e => setNote(e.target.value)} /></label>
            <div className="cc-actions"><button className={button} disabled={busy || !detail.can_note} onClick={() => act('note')}>{ui("补充意见")}</button>
              {detail.can_review && <><button className={button} disabled={busy} onClick={() => act('waiting_policy')}>{ui("转待规则确认")}</button><button className={button} disabled={busy} onClick={() => act('reject')}>{ui("拒绝案件")}</button></>}
              {detail.can_withdraw && <button className={button} disabled={busy} onClick={() => act('withdraw')}>{ui("撤回案件")}</button>}</div>
            {!detail.can_review && <p className="cc-note">{ui("需另一位具现场权限的负责人复核。撤回仅结束本案件，不撤回工时单。")}</p>}
          </div>}
          <p className="cc-note">{ui("工时执行方式尚待确认；此页不能将案件标记为已执行完成。")}</p>
        </article>}
      </section>
    </div>
  </main>;
}
