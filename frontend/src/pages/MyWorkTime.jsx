import { useLang } from '../context/LangContext.jsx';
import { businessToday, formatDate, formatNumber } from '../i18n/locale.js';
import { useState, useEffect, useCallback } from 'react';
import { api, downloadBlob } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { openFile } from './PersonnelFile.jsx';

const W = '/api/v1/work-time';
export const STATEMENT_STATUS = { issued: '待确认', confirmed: '已确认', disputed: '已提出异议', superseded: '已被新版本取代' };
const TS_STATUS = { draft: '草稿', wh_pending: '仓库审核', fin_pending: '财务审核', booked: '已入账', rejected: '已驳回' };

const monthRange = (month) => {
  const [y, m] = month.split('-').map(Number);
  const last = new Date(Date.UTC(y, m, 0)).getUTCDate();
  return [`${month}-01`, `${month}-${String(last).padStart(2, '0')}`];
};

// Employee self-service: monthly statements to confirm, plus every own record (view + CSV export).
// how a clock booking was made; bookings made for the worker show who made them (they can dispute the timesheet)
// every way the server records a punch (ClockEvent.clock_method); one it does not know reads 自己打卡
const METHOD = { gps: '定位打卡', qr: '扫码', qr_gps: '扫码 + 定位', leader: '组长代打', kiosk: '平板刷工牌', tablet: '现场平板', correction: '更正补卡', switch: '换工作包' };

export default function MyWorkTime({ token }) {
  const showToast = useToast();
  const { ui, lang } = useLang();
  const [statements, setStatements] = useState(null);
  const [month, setMonth] = useState(() => businessToday().slice(0, 7));
  const [records, setRecords] = useState(null);
  const [error, setError] = useState('');

  const loadStatements = useCallback(() => api(`${W}/my/statements`, { token }).then(setStatements)
    .catch(e => setError(e.sourceMessage || e.message)), [token]);
  useEffect(() => { loadStatements(); }, [loadStatements]);
  useEffect(() => {
    const [from, to] = monthRange(month);
    setRecords(null);
    api(`${W}/my/records?date_from=${from}&date_to=${to}`, { token }).then(setRecords).catch(e => setError(e.sourceMessage || e.message));
  }, [month, token]);

  const confirm = async (s) => {
    if (!window.confirm(ui('确认 {period} 工时单完整无误？小时数：{hours}；天数：{days}。', { period: s.period, hours: formatNumber(s.total_hours, lang), days: formatNumber(s.work_days, lang) }))) return;
    try { await api(`${W}/statements/${s.id}/confirm`, { method: 'POST', token }); showToast('已确认'); loadStatements(); }
    catch (e) { showToast(e.message, 'err'); }
  };
  const dispute = async (s) => {
    const note = window.prompt(ui('请写明哪一天、哪里不对（例如：10 月 5 日实际 17:30 下班）'));
    if (!note || note.trim().length < 3) return;
    try { await api(`${W}/statements/${s.id}/dispute`, { method: 'POST', token, body: { note: note.trim() } }); showToast('异议已提交，人事会核实'); loadStatements(); }
    catch (e) { showToast(e.message, 'err'); }
  };
  const exportCsv = () => {
    const [from, to] = monthRange(month);
    downloadBlob(`${W}/my/records.csv?date_from=${from}&date_to=${to}`, token, `Arbeitszeiten_${month}.csv`).catch(e => showToast(e.message, 'err'));
  };

  if (error) return <div className="mz-empty">{ui(error)}</div>;
  if (!statements) return <Loading />;
  return <WorkTimeView statements={statements} records={records} month={month} setMonth={setMonth} confirm={confirm} dispute={dispute} exportCsv={exportCsv}
    viewPdf={s => openFile(`${W}/statements/${s.id}/pdf`, token).catch(e => showToast(e.message, 'err'))} />;
}

export function WorkTimeView({ statements, records, month, setMonth, confirm, dispute, exportCsv, viewPdf }) {
  const { ui, lang } = useLang();
  const open = statements.filter(s => s.status !== 'superseded');
  return (
    <div className="mz" data-no-i18n>
      <div className="mz-head"><div><div className="mz-title">{ui("我的工时")}</div>
        <div className="mz-sub">{ui("每月核对工时单；所有打卡和工时记录随时可查、可导出")}</div></div></div>

      <div className="mz-card">
        <div className="mz-card-t">{ui("月度工时单")}</div>
        {!open.length ? <div className="mz-empty">{ui("还没有工时单（每月初自动生成上个月的工时单）")}</div> : open.map(s => (
          <div key={s.id} className="mz-row" style={{ flexWrap: 'wrap', gap: 8, borderBottom: '1px solid var(--bd)', padding: '10px 0' }}>
            <div className="mz-grow">
              <div style={{ fontWeight: 650 }}><bdi>{s.period}</bdi> · {ui('小时数：{count}', { count: formatNumber(s.total_hours, lang) })} · {ui('天数：{count}', { count: formatNumber(s.work_days, lang) })}{s.revision > 1 ? ' · ' + ui('版本：{count}', { count: formatNumber(s.revision, lang) }) : ''}</div>
              <div className="mz-muted">{ui(STATEMENT_STATUS[s.status] || s.status)}{s.worker_action_at ? ` · ${s.worker_action_at.slice(0, 16).replace('T', ' ')}` : ''}</div>
              {s.worker_note && <div className="mz-hint">{ui('我的异议')}：<bdi>{s.worker_note}</bdi></div>}
              {s.resolution_note && <div className="mz-hint">{ui('人事答复')} (<bdi>{s.resolved_by}</bdi>)：<bdi>{s.resolution_note}</bdi></div>}
            </div>
            <button className="mz-btn mz-btn-s" onClick={() => viewPdf(s)}>{ui("查看 PDF")}</button>
            {s.status === 'issued' && <>
              <button className="mz-btn mz-btn-p mz-btn-s" onClick={() => confirm(s)}>{ui("确认无误")}</button>
              <button className="mz-btn mz-btn-d mz-btn-s" onClick={() => dispute(s)}>{ui("提出异议")}</button>
            </>}
          </div>
        ))}
      </div>

      <div className="mz-card">
        <div className="mz-row" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
          <div className="mz-card-t">{ui("我的全部记录")}</div>
          <div className="mz-actions">
            <input className="mz-input" type="month" aria-label={ui("月份")} value={month} onChange={e => { if (e.target.value) setMonth(e.target.value); }} style={{ width: 150 }} />
            <button className="mz-btn mz-btn-s" onClick={exportCsv}>{ui("导出 CSV")}</button>
          </div>
        </div>
        {!records ? <Loading /> : <>
          <div className="mz-muted" style={{ margin: '6px 0' }}>{ui('合计 {hours} 小时（不含已驳回）', { hours: formatNumber(records.total_hours, lang) })}</div>
          {!records.timesheets.length ? <div className="mz-empty">{ui("本月没有工时记录")}</div> : (
            <div className="mz-scroll wk-table"><table className="mz-table">
              <thead><tr><th>{ui("日期")}</th><th>{ui("仓库")}</th><th>{ui("开始")}</th><th>{ui("结束")}</th><th>{ui("休息")}</th><th>{ui("小时")}</th><th>{ui("状态")}</th></tr></thead>
              <tbody>{records.timesheets.map(t => (
                <tr key={t.id}><td><bdi>{formatDate(t.work_date, lang)}</bdi></td><td><bdi>{t.warehouse_code}</bdi></td><td><bdi>{t.start_time || '—'}</bdi></td><td><bdi>{t.end_time || '—'}</bdi></td>
                  <td>{t.break_minutes ? ui('分钟数：{count}', { count: formatNumber(t.break_minutes, lang) }) : '—'}</td><td className="mn">{formatNumber(t.hours, lang)}</td>
                  <td title={t.reject_reason || ''}>{ui(TS_STATUS[t.approval_status] || t.approval_status)}</td></tr>
              ))}</tbody>
            </table></div>
          )}
          <div className="mz-card-t" style={{ marginTop: 12 }}>{ui("打卡记录")}</div>
          {!records.clock_events.length ? <div className="mz-empty">{ui("本月没有打卡记录")}</div> : (
            <div className="mz-scroll wk-table"><table className="mz-table">
              <thead><tr><th>{ui("日期")}</th><th>{ui("类型")}</th><th>{ui("时间")}</th><th>{ui("仓库")}</th><th>{ui("方式")}</th></tr></thead>
              <tbody>{records.clock_events.map(e => (
                <tr key={e.id}><td><bdi>{formatDate(e.work_date, lang)}</bdi></td><td>{ui(e.clock_type === 'in' ? '上班' : '下班')}</td><td className="mn"><bdi>{e.clock_time}</bdi></td><td><bdi>{e.warehouse_code || '—'}</bdi></td>
                  <td>{ui(METHOD[e.clock_method] || '自己打卡')}{e.recorded_by ? <span className="tm"> · <bdi>{e.recorded_by}</bdi></span> : ''}</td></tr>
              ))}</tbody>
            </table></div>
          )}
        </>}
      </div>
    </div>
  );
}
