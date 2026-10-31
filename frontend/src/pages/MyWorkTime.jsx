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
const METHOD = { gps: '定位打卡', qr: '扫码', qr_gps: '扫码 + 定位', leader: '组长代打', kiosk: '平板刷工牌' };

export default function MyWorkTime({ token }) {
  const showToast = useToast();
  const [statements, setStatements] = useState(null);
  const [month, setMonth] = useState(() => new Date().toISOString().slice(0, 7));
  const [records, setRecords] = useState(null);
  const [error, setError] = useState('');

  const loadStatements = useCallback(() => api(`${W}/my/statements`, { token }).then(setStatements)
    .catch(e => setError(e.message)), [token]);
  useEffect(() => { loadStatements(); }, [loadStatements]);
  useEffect(() => {
    const [from, to] = monthRange(month);
    setRecords(null);
    api(`${W}/my/records?date_from=${from}&date_to=${to}`, { token }).then(setRecords).catch(e => setError(e.message));
  }, [month, token]);

  const confirm = async (s) => {
    if (!window.confirm(`确认 ${s.period} 工时单（${s.total_hours} 小时，${s.work_days} 天）完整无误？\nBestätigen Sie, dass die Aufstellung vollständig und richtig ist?`)) return;
    try { await api(`${W}/statements/${s.id}/confirm`, { method: 'POST', token }); showToast('已确认'); loadStatements(); }
    catch (e) { showToast(e.message, 'err'); }
  };
  const dispute = async (s) => {
    const note = window.prompt('请写明哪一天、哪里不对（例如：10 月 5 日实际 17:30 下班）');
    if (!note || note.trim().length < 3) return;
    try { await api(`${W}/statements/${s.id}/dispute`, { method: 'POST', token, body: { note: note.trim() } }); showToast('异议已提交，人事会核实'); loadStatements(); }
    catch (e) { showToast(e.message, 'err'); }
  };
  const exportCsv = () => {
    const [from, to] = monthRange(month);
    downloadBlob(`${W}/my/records.csv?date_from=${from}&date_to=${to}`, token, `Arbeitszeiten_${month}.csv`).catch(e => showToast(e.message, 'err'));
  };

  if (error) return <div className="mz-empty">{error}</div>;
  if (!statements) return <Loading />;
  const open = statements.filter(s => s.status !== 'superseded');
  return (
    <div className="mz">
      <div className="mz-head"><div><div className="mz-title">我的工时</div>
        <div className="mz-sub">Arbeitszeitnachweis · 每月核对工时单；所有打卡和工时记录随时可查、可导出</div></div></div>

      <div className="mz-card">
        <div className="mz-card-t">月度工时单</div>
        {!open.length ? <div className="mz-empty">还没有工时单（每月初自动生成上个月的工时单）</div> : open.map(s => (
          <div key={s.id} className="mz-row" style={{ flexWrap: 'wrap', gap: 8, borderBottom: '1px solid var(--bd)', padding: '10px 0' }}>
            <div className="mz-grow">
              <div style={{ fontWeight: 650 }}>{s.period} · {s.total_hours} 小时 · {s.work_days} 天{s.revision > 1 ? ` · 第 ${s.revision} 版` : ''}</div>
              <div className="mz-muted">{STATEMENT_STATUS[s.status] || s.status}{s.worker_action_at ? ` · ${s.worker_action_at.slice(0, 16).replace('T', ' ')}` : ''}</div>
              {s.worker_note && <div className="mz-hint">我的异议：{s.worker_note}</div>}
              {s.resolution_note && <div className="mz-hint">人事答复（{s.resolved_by}）：{s.resolution_note}</div>}
            </div>
            <button className="mz-btn mz-btn-s" onClick={() => openFile(`${W}/statements/${s.id}/pdf`, token).catch(e => showToast(e.message, 'err'))}>查看 PDF</button>
            {s.status === 'issued' && <>
              <button className="mz-btn mz-btn-p mz-btn-s" onClick={() => confirm(s)}>确认无误</button>
              <button className="mz-btn mz-btn-d mz-btn-s" onClick={() => dispute(s)}>提出异议</button>
            </>}
          </div>
        ))}
      </div>

      <div className="mz-card">
        <div className="mz-row" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
          <div className="mz-card-t">我的全部记录</div>
          <div className="mz-actions">
            <input className="mz-input" type="month" value={month} onChange={e => setMonth(e.target.value)} style={{ width: 150 }} />
            <button className="mz-btn mz-btn-s" onClick={exportCsv}>导出 CSV</button>
          </div>
        </div>
        {!records ? <Loading /> : <>
          <div className="mz-muted" style={{ margin: '6px 0' }}>合计 {records.total_hours} 小时（不含已驳回）</div>
          {!records.timesheets.length ? <div className="mz-empty">本月没有工时记录</div> : (
            <div className="mz-scroll"><table className="mz-table">
              <thead><tr><th>日期</th><th>仓库</th><th>开始</th><th>结束</th><th>休息</th><th>小时</th><th>状态</th></tr></thead>
              <tbody>{records.timesheets.map(t => (
                <tr key={t.id}><td>{t.work_date}</td><td>{t.warehouse_code}</td><td>{t.start_time || '—'}</td><td>{t.end_time || '—'}</td>
                  <td>{t.break_minutes ? `${t.break_minutes} 分` : '—'}</td><td className="mn">{t.hours}</td>
                  <td title={t.reject_reason || ''}>{TS_STATUS[t.approval_status] || t.approval_status}</td></tr>
              ))}</tbody>
            </table></div>
          )}
          <div className="mz-card-t" style={{ marginTop: 12 }}>打卡记录</div>
          {!records.clock_events.length ? <div className="mz-empty">本月没有打卡记录</div> : (
            <div className="mz-scroll"><table className="mz-table">
              <thead><tr><th>日期</th><th>类型</th><th>时间</th><th>仓库</th><th>方式</th></tr></thead>
              <tbody>{records.clock_events.map(e => (
                <tr key={e.id}><td>{e.work_date}</td><td>{e.clock_type === 'in' ? '上班' : '下班'}</td><td className="mn">{e.clock_time}</td><td>{e.warehouse_code || '—'}</td>
                  <td>{METHOD[e.clock_method] || '自己打卡'}{e.recorded_by ? <span className="tm"> · {e.recorded_by}</span> : ''}</td></tr>
              ))}</tbody>
            </table></div>
          )}
        </>}
      </div>
    </div>
  );
}
