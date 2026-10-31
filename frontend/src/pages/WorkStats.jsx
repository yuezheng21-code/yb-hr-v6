import { useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Mosaic, Ring } from '../components/viz/index.jsx';

const iso = d => d.toISOString().slice(0, 10);
const RANGES = {
  today: ['今天', () => [new Date(), new Date()]],
  week: ['本周', () => { const t = new Date(); const s = new Date(t); s.setDate(t.getDate() - ((t.getDay() + 6) % 7)); return [s, t]; }],
  month: ['本月', () => { const t = new Date(); return [new Date(t.getFullYear(), t.getMonth(), 1), t]; }],
  d30: ['近 30 天', () => { const t = new Date(); const s = new Date(t); s.setDate(t.getDate() - 29); return [s, t]; }],
};
const pct = v => (v == null ? '—' : `${Math.round(v * 100)}%`);
const num = v => (v == null ? '—' : Number(v).toLocaleString('de-DE', { maximumFractionDigits: 1 }));

/** 统计看板: team level only — jobs, on-time rate, quantity, units per hour against standard, utilization, pause reasons. */
export default function WorkStats({ token }) {
  const toast = useToast();
  const [range, setRange] = useState('week');
  const [wh, setWh] = useState('');
  const [d, setD] = useState(null);

  useEffect(() => {
    const [from, to] = RANGES[range][1]();
    api(`/api/v1/work-jobs/stats?date_from=${iso(from)}&date_to=${iso(to)}${wh ? `&warehouse_code=${wh}` : ''}`, { token })
      .then(setD).catch(e => toast(e.message, 'err'));
  }, [range, wh, token]);

  if (!d) return <div className="tm">加载中…</div>;
  const t = d.total;
  const maxDay = Math.max(1, ...d.days.map(x => x.job_hours), ...d.days.map(x => x.clock_hours));
  return (
    <div className="mz ws">
      <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'center', marginBottom: 14, flexWrap: 'wrap', gap: 10 }}>
        <div><h2 style={{ margin: 0 }}>统计看板</h2><div className="tm" style={{ marginTop: 6 }}>{d.date_from} — {d.date_to} · 按仓库和作业类型统计，不做个人排名。</div></div>
        <div className="ab" style={{ gap: 8 }}>
          {Object.entries(RANGES).map(([k, [label]]) => <button key={k} className={`mz-btn mz-btn-s${range === k ? ' mz-btn-p' : ''}`} onClick={() => setRange(k)}>{label}</button>)}
          <select className="mz-select" value={wh} onChange={e => setWh(e.target.value)}><option value="">全部仓库</option>{d.warehouses.map(w => <option key={w.warehouse_code} value={w.warehouse_code}>{w.warehouse_code}</option>)}</select>
        </div>
      </div>

      <div className="lb-kpis ws-kpis">
        <div><span>完成任务</span><b>{t.jobs_done}</b></div>
        <div className={t.on_time_rate != null && t.on_time_rate < 0.9 ? 'warn' : ''}><span>准时率</span><b>{pct(t.on_time_rate)}</b></div>
        <div><span>完成量</span><b>{num(t.qty)}</b></div>
        <div><span>作业工时 / 打卡工时</span><b>{num(t.job_hours)} / {num(t.clock_hours)} h</b></div>
        <div className={t.utilization != null && t.utilization < 0.75 ? 'warn' : ''}><span>工时利用率</span><b>{pct(t.utilization)}</b></div>
      </div>

      <div className="ws-grid">
        <section className="vz-card">
          <h3>拼接图 · 各仓库作业工时</h3>
          <div className="vz-note">面积 = 作业工时；红 = 工时利用率低于 60%，黄 = 低于 75%。点一块只看该仓。</div>
          <Mosaic unit=" h" height={220} items={d.warehouses.map(w => ({ label: w.warehouse_code, value: w.job_hours, sub: `利用率 ${pct(w.utilization)}`,
            tone: w.utilization == null ? '' : w.utilization < 0.6 ? 'bad' : w.utilization < 0.75 ? 'warn' : '', onClick: () => setWh(wh === w.warehouse_code ? '' : w.warehouse_code) }))} />
        </section>

        <section className="vz-card">
          <h3>环形分配图 · 工时花在哪类作业</h3>
          <Ring unit=" h" center={num(t.job_hours)} centerSub="作业工时" parts={d.operations.map(o => ({ label: o.operation, value: o.job_hours }))} />
        </section>

        <section className="mz-card ws-card">
          <h3>各仓库</h3>
          <table className="ws-t"><thead><tr><th>仓库</th><th>完成</th><th>准时率</th><th>完成量</th><th>利用率</th></tr></thead>
            <tbody>{d.warehouses.map(w => <tr key={w.warehouse_code}><td>{w.warehouse_code}</td><td>{w.jobs_done}</td><td>{pct(w.on_time_rate)}</td><td>{num(w.qty)}</td>
              <td><span className="ws-bar"><i style={{ width: pct(Math.min(1, w.utilization || 0)) }} /></span>{pct(w.utilization)}</td></tr>)}</tbody></table>
          {!d.warehouses.length && <div className="tm">没有数据</div>}
        </section>

        <section className="mz-card ws-card">
          <h3>作业类型 · 实际人效 vs 标准</h3>
          <table className="ws-t"><thead><tr><th>作业</th><th>完成</th><th>完成量</th><th>工时</th><th>人效 / 标准</th></tr></thead>
            <tbody>{d.operations.map(o => {
              const ratio = o.uph && o.standard_uph ? o.uph / o.standard_uph : null;
              return <tr key={o.operation}><td>{o.operation}</td><td>{o.jobs_done}</td><td>{num(o.qty)}</td><td>{num(o.job_hours)} h</td>
                <td><span className={`ws-bar${ratio != null && ratio < 0.8 ? ' warn' : ''}`}><i style={{ width: pct(Math.min(1, ratio || 0)) }} /></span>{num(o.uph)}{o.standard_uph ? ` / ${o.standard_uph}` : ''}</td></tr>;
            })}</tbody></table>
          {!d.operations.length && <div className="tm">没有数据</div>}
        </section>

        <section className="mz-card ws-card">
          <h3>每日 · 作业工时与打卡工时</h3>
          <div className="ws-days">{d.days.map(x => (
            <div key={x.day} className="ws-day" title={`${x.day}：作业 ${num(x.job_hours)} h / 打卡 ${num(x.clock_hours)} h · 完成 ${x.jobs_done}`}>
              <div className="ws-cols"><i className="clock" style={{ height: `${x.clock_hours / maxDay * 100}%` }} /><i className="job" style={{ height: `${x.job_hours / maxDay * 100}%` }} /></div>
              <span>{x.day.slice(5)}</span>
            </div>
          ))}</div>
          <div className="tm"><i className="ws-lg clock" />打卡工时 <i className="ws-lg job" />作业工时 · 两者差距 = 在岗未作业</div>
        </section>

        <section className="mz-card ws-card">
          <h3>暂停原因（堵在哪里）</h3>
          {d.pauses.length > 0 && <div style={{ marginBottom: 12 }}><Ring size={128} unit=" 分" center={d.pauses.reduce((n, p) => n + p.minutes, 0)} centerSub="暂停分钟"
            parts={d.pauses.map((p, i) => ({ label: p.reason, value: p.minutes, color: i === 0 ? '#b4432f' : undefined }))} /></div>}
          {!d.pauses.length && <div className="tm">这段时间没有暂停</div>}
        </section>
      </div>
    </div>
  );
}
