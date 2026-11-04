import { useCallback, useEffect, useRef, useState } from 'react';
import { Maximize2, Users } from 'lucide-react';
import { api } from '../services/api.js';
import { JobBars } from './MyJobs.jsx';
import { Pulse } from '../components/viz/index.jsx';

const RISK = { overdue: ['已超时', 'bad'], risk: ['有风险', 'warn'], stalled: ['停滞', 'warn'], ok: ['进行中', 'ok'], waiting: ['待开工', ''], done: ['已完成', 'ok'], late: ['超时完成', 'bad'] };
const ORDER = ['overdue', 'risk', 'stalled', 'ok', 'waiting', 'late', 'done'];
const hhmm = iso => (iso ? new Date(iso).toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' }) : '');

/** 实时作业看板: every warehouse and every job's progress against its time limit. Task level only — no names. */
export default function LiveBoard({ token }) {
  const [d, setD] = useState(null);
  const [err, setErr] = useState('');
  const [wh, setWh] = useState('');
  const box = useRef(null);

  const load = useCallback(() => api('/api/v1/work-jobs/live', { token }).then(r => { setD(r); setErr(''); }).catch(e => setErr(e.message)), [token]);
  useEffect(() => { load(); const t = setInterval(load, 15000); return () => clearInterval(t); }, [load]);

  if (err && !d) return <div className="mz-empty">{err}</div>;
  if (!d) return <div className="tm">加载中…</div>;
  const shown = d.warehouses.filter(w => !wh || w.warehouse_code === wh);
  const jobs = shown.flatMap(w => w.jobs.map(j => ({ ...j, wh: w.warehouse_code })));
  const lanes = {};
  for (const j of jobs.filter(x => x.status !== 'cancelled')) (lanes[j.op_label || '其他作业'] ||= []).push(j);
  const totals = shown.reduce((t, w) => ({ on: t.on + w.on_site, work: t.work + w.working, idle: t.idle + (w.idle ?? 0),
    over: t.over + w.risk.overdue, risk: t.risk + w.risk.risk + w.risk.stalled }), { on: 0, work: 0, idle: 0, over: 0, risk: 0 });

  return (
    <div className="mz lb" ref={box}>
      <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'center', marginBottom: 14, flexWrap: 'wrap', gap: 10 }}>
        <div><h2 style={{ margin: 0 }}>实时作业看板</h2><div className="tm" style={{ marginTop: 6 }}>每 15 秒刷新 · {hhmm(d.generated_at)} · 只显示任务进度，不显示个人。进度条在时间条后面 = 会超时。</div></div>
        <button className="mz-btn" onClick={() => (document.fullscreenElement ? document.exitFullscreen() : box.current?.requestFullscreen?.())}><Maximize2 size={16} /> 大屏</button>
      </div>

      <div className="lb-kpis">
        <div><span>在岗</span><b>{totals.on}</b></div><div><span>作业中</span><b>{totals.work}</b></div>
        <div title="到了、还没派活的人数（实时，不留个人记录；在 WMS 里干活的仓不统计）"><span>到岗未派活</span><b>{totals.idle}</b></div>
        <div className={totals.over ? 'bad' : ''}><span>已超时</span><b>{totals.over}</b></div>
        <div className={totals.risk ? 'warn' : ''}><span>有风险 / 停滞</span><b>{totals.risk}</b></div>
      </div>

      <div className="lb-whs">
        <button className={`lb-wh${!wh ? ' on' : ''}`} onClick={() => setWh('')}><b>全部仓库</b><span>{d.warehouses.length} 个</span></button>
        {d.warehouses.map(w => (
          <button key={w.warehouse_code} className={`lb-wh${wh === w.warehouse_code ? ' on' : ''}${w.risk.overdue ? ' bad' : w.risk.risk + w.risk.stalled ? ' warn' : ''}`} onClick={() => setWh(w.warehouse_code === wh ? '' : w.warehouse_code)}>
            <b>{w.warehouse_code}</b><span>{w.name}</span>
            <em><Users size={12} /> {w.working}/{w.on_site} · 任务 {w.jobs_active}{w.risk.overdue ? ` · 超时 ${w.risk.overdue}` : ''}</em>
          </button>
        ))}
      </div>

      <section className="vz-card" style={{ marginBottom: 16 }}>
        <h3>心电图 · 近 3 小时在作业人数</h3>
        <div className="vz-note">每 10 分钟一个点。线变平 = 现场停了，红色标出；点仓库只看该仓。</div>
        <Pulse unit="人" labels={[-180, -120, -60, 0].map(m => hhmm(new Date(new Date(d.generated_at).getTime() + m * 60000).toISOString()))}
          series={d.warehouses.filter(w => (!wh || w.warehouse_code === wh) && ((w.pulse || []).some(v => v) || w.on_site)).map(w => ({ label: w.warehouse_code, sub: w.name, points: w.pulse || [], onClick: () => setWh(w.warehouse_code === wh ? '' : w.warehouse_code) }))} />
        {!d.warehouses.some(w => (!wh || w.warehouse_code === wh) && ((w.pulse || []).some(v => v) || w.on_site)) && <div className="vz-empty">近 3 小时没有作业，也没有人在岗</div>}
      </section>

      {!Object.keys(lanes).length && <div className="mz-empty">现在没有作业任务</div>}
      <div className="lb-lanes">
        {Object.entries(lanes).map(([lane, list]) => (
          <section key={lane} className="lb-lane">
            <div className="lb-lane-h">{lane}<span>{list.filter(j => !['done', 'late'].includes(j.risk)).length} 进行中</span></div>
            {list.sort((a, b) => ORDER.indexOf(a.risk) - ORDER.indexOf(b.risk)).map(j => (
              <div key={j.id} className={`lb-job r-${j.risk}`}>
                <div className="lb-job-h"><b>{j.title}</b><span className={`mj-tag ${RISK[j.risk]?.[1] || ''}`}>{RISK[j.risk]?.[0] || j.status}</span></div>
                <div className="tm">{j.wh}{j.client ? ` · ${j.client}` : ''}{j.reference_no ? ` · ${j.reference_no}` : ''}</div>
                <JobBars job={j} />
                <div className="lb-job-f"><span><Users size={12} /> {j.crew_working} 人在做{j.crew_total > j.crew_working ? ` / 共 ${j.crew_total}` : ''}</span>
                  <span>{j.due_at ? `截止 ${hhmm(j.due_at)}` : j.expected_minutes ? `标准 ${j.expected_minutes} 分` : ''}{j.projected_finish && j.risk !== 'done' ? ` · 预计 ${hhmm(j.projected_finish)}` : ''}</span></div>
              </div>
            ))}
          </section>
        ))}
      </div>
    </div>
  );
}
