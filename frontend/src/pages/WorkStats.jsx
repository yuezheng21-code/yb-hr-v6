import { useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { useToast } from '../context/ToastContext.jsx';
import { formatDate, formatNumber } from '../i18n/locale.js';
import { Mosaic, Ring } from '../components/viz/index.jsx';

const iso = date => date.toISOString().slice(0, 10);
const RANGES = {
  today: ['今天', () => [new Date(), new Date()]],
  week: ['本周', () => { const today = new Date(); const start = new Date(today); start.setDate(today.getDate() - ((today.getDay() + 6) % 7)); return [start, today]; }],
  month: ['本月', () => { const today = new Date(); return [new Date(today.getFullYear(), today.getMonth(), 1), today]; }],
  d30: ['近 30 天', () => { const today = new Date(); const start = new Date(today); start.setDate(today.getDate() - 29); return [start, today]; }],
};
const isolate = value => `\u2068${value}\u2069`;

export default function WorkStats({ token }) {
  const { ui } = useLang();
  const toast = useToast();
  const [range, setRange] = useState('week');
  const [wh, setWh] = useState('');
  const [d, setD] = useState(null);

  useEffect(() => {
    const [from, to] = RANGES[range][1]();
    api(`/api/v1/work-jobs/stats?date_from=${iso(from)}&date_to=${iso(to)}${wh ? `&warehouse_code=${wh}` : ''}`, { token })
      .then(setD).catch(error => toast(error.message, 'err'));
  }, [range, wh, token]);

  if (!d) return <div className="tm">{ui('加载中…')}</div>;
  return <WorkStatsView data={d} range={range} warehouse={wh} setRange={setRange} setWarehouse={setWh} />;
}

export function WorkStatsView({ data: d, range = 'week', warehouse: wh = '', setRange = () => {}, setWarehouse = () => {} }) {
  const { ui, lang } = useLang();
  const number = value => value == null ? '—' : formatNumber(value, lang, { maximumFractionDigits: 1 });
  const percent = value => value == null ? '—' : formatNumber(value, lang, { style: 'percent', maximumFractionDigits: 0 });
  const cssPercent = value => `${Math.round(Math.max(0, Math.min(1, value || 0)) * 100)}%`;
  const total = d.total;
  const maxDay = Math.max(1, ...d.days.map(item => item.job_hours), ...d.days.map(item => item.clock_hours));
  return (
    <div className="mz ws">
      <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'center', marginBottom: 14, flexWrap: 'wrap', gap: 10 }}>
        <div><h2 style={{ margin: 0 }}>{ui('统计看板')}</h2><div className="tm" style={{ marginTop: 6 }}><bdi>{formatDate(d.date_from, lang)} — {formatDate(d.date_to, lang)}</bdi> · {ui('按仓库和作业类型统计，不做个人排名。')}</div></div>
        <div className="ab" style={{ gap: 8 }}>
          {Object.entries(RANGES).map(([key, [label]]) => <button key={key} className={`mz-btn mz-btn-s${range === key ? ' mz-btn-p' : ''}`} onClick={() => setRange(key)}>{ui(label)}</button>)}
          <select className="mz-select" value={wh} onChange={event => setWarehouse(event.target.value)}><option value="">{ui('全部仓库')}</option>{d.warehouses.map(item => <option key={item.warehouse_code} value={item.warehouse_code}>{item.warehouse_code}</option>)}</select>
        </div>
      </div>

      <div className="lb-kpis ws-kpis">
        <div><span>{ui('完成任务')}</span><b><bdi>{number(total.jobs_done)}</bdi></b></div>
        <div className={total.on_time_rate != null && total.on_time_rate < 0.9 ? 'warn' : ''}><span>{ui('准时率')}</span><b><bdi>{percent(total.on_time_rate)}</bdi></b></div>
        <div><span>{ui('完成量')}</span><b><bdi>{number(total.qty)}</bdi></b></div>
        <div><span>{ui('作业工时 / 打卡工时')}</span><b><bdi>{number(total.job_hours)} / {number(total.clock_hours)} h</bdi></b></div>
        <div className={total.utilization != null && total.utilization < 0.75 ? 'warn' : ''}><span>{ui('工时利用率')}</span><b><bdi>{percent(total.utilization)}</bdi></b></div>
      </div>

      <div className="ws-grid">
        <section className="vz-card">
          <h3>{ui('拼接图 · 各仓库作业工时')}</h3>
          <div className="vz-note">{ui('面积 = 作业工时；红 = 工时利用率低于 60%，黄 = 低于 75%。点一块只看该仓。')}</div>
          <Mosaic unit=" h" height={220} items={d.warehouses.map(item => ({ label: item.warehouse_code, value: item.job_hours, sub: ui('使用率 {rate}', { rate: percent(item.utilization) }),
            tone: item.utilization == null ? '' : item.utilization < 0.6 ? 'bad' : item.utilization < 0.75 ? 'warn' : '', onClick: () => setWarehouse(wh === item.warehouse_code ? '' : item.warehouse_code) }))} />
        </section>

        <section className="vz-card">
          <h3>{ui('环形分配图 · 工时花在哪类作业')}</h3>
          <Ring unit=" h" center={number(total.job_hours)} centerSub={ui('作业工时')} parts={d.operations.map(item => ({ label: item.operation, value: item.job_hours }))} />
        </section>

        <section className="mz-card ws-card">
          <h3>{ui('各仓库')}</h3>
          <table className="ws-t"><thead><tr><th>{ui('仓库')}</th><th>{ui('完成')}</th><th>{ui('准时率')}</th><th>{ui('完成量')}</th><th>{ui('工时利用率')}</th></tr></thead>
            <tbody>{d.warehouses.map(item => <tr key={item.warehouse_code}><td><bdi>{item.warehouse_code}</bdi></td><td><bdi>{number(item.jobs_done)}</bdi></td><td><bdi>{percent(item.on_time_rate)}</bdi></td><td><bdi>{number(item.qty)}</bdi></td>
              <td><span className="ws-bar"><i style={{ width: cssPercent(item.utilization) }} /></span><bdi>{percent(item.utilization)}</bdi></td></tr>)}</tbody></table>
          {!d.warehouses.length && <div className="tm">{ui('没有数据')}</div>}
        </section>

        <section className="mz-card ws-card">
          <h3>{ui('作业类型 · 实际人效 vs 标准')}</h3>
          <table className="ws-t"><thead><tr><th>{ui('作业')}</th><th>{ui('完成')}</th><th>{ui('完成量')}</th><th>{ui('工时')}</th><th>{ui('人效 / 标准')}</th></tr></thead>
            <tbody>{d.operations.map(item => {
              const ratio = item.uph && item.standard_uph ? item.uph / item.standard_uph : null;
              return <tr key={item.operation}><td dir="auto">{item.operation}</td><td><bdi>{number(item.jobs_done)}</bdi></td><td><bdi>{number(item.qty)}</bdi></td><td><bdi>{number(item.job_hours)} h</bdi></td>
                <td><span className={`ws-bar${ratio != null && ratio < 0.8 ? ' warn' : ''}`}><i style={{ width: cssPercent(ratio) }} /></span><bdi>{number(item.uph)}{item.standard_uph ? ` / ${number(item.standard_uph)}` : ''}</bdi></td></tr>;
            })}</tbody></table>
          {!d.operations.length && <div className="tm">{ui('没有数据')}</div>}
        </section>

        <section className="mz-card ws-card">
          <h3>{ui('每日 · 作业工时与打卡工时')}</h3>
          <div className="ws-days">{d.days.map(item => (
            <div key={item.day} className="ws-day" title={`${isolate(formatDate(item.day, lang))}: ${ui('作业')} ${isolate(number(item.job_hours))} h / ${ui('打卡工时')} ${isolate(number(item.clock_hours))} h · ${ui('完成')} ${isolate(number(item.jobs_done))}`}>
              <div className="ws-cols"><i className="clock" style={{ height: `${item.clock_hours / maxDay * 100}%` }} /><i className="job" style={{ height: `${item.job_hours / maxDay * 100}%` }} /></div>
              <span><bdi>{item.day.slice(5)}</bdi></span>
            </div>
          ))}</div>
          <div className="tm"><i className="ws-lg clock" />{ui('打卡工时')} <i className="ws-lg job" />{ui('作业工时')} · {ui('两者差距 = 在岗未作业')}</div>
        </section>

        <section className="mz-card ws-card">
          <h3>{ui('暂停原因（堵在哪里）')}</h3>
          {d.pauses.length > 0 && <div style={{ marginBottom: 12 }}><Ring size={128} unit={` ${ui('分钟')}`} center={number(d.pauses.reduce((sum, item) => sum + item.minutes, 0))} centerSub={ui('暂停分钟')}
            parts={d.pauses.map((item, index) => ({ label: item.reason, value: item.minutes, color: index === 0 ? '#b4432f' : undefined }))} /></div>}
          {!d.pauses.length && <div className="tm">{ui('这段时间没有暂停')}</div>}
        </section>
      </div>
    </div>
  );
}
