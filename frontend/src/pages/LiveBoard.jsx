import { useCallback, useEffect, useRef, useState } from 'react';
import { Maximize2, Users } from 'lucide-react';
import { api } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { BUSINESS_TIMEZONE, formatNumber, LOCALES } from '../i18n/locale.js';
import { JobBars } from './MyJobs.jsx';
import { Pulse } from '../components/viz/index.jsx';

const RISK = { overdue: ['已超时', 'bad'], risk: ['有风险', 'warn'], stalled: ['停滞', 'warn'], ok: ['进行中', 'ok'], waiting: ['待开工', ''], done: ['已完成', 'ok'], late: ['超时完成', 'bad'] };
const ORDER = ['overdue', 'risk', 'stalled', 'ok', 'waiting', 'late', 'done'];
const hhmm = (iso, lang) => (iso ? new Date(iso).toLocaleTimeString(LOCALES[lang], { hour: '2-digit', minute: '2-digit', timeZone: BUSINESS_TIMEZONE }) : '');

export default function LiveBoard({ token }) {
  const { ui } = useLang();
  const [d, setD] = useState(null);
  const [err, setErr] = useState('');
  const [wh, setWh] = useState('');
  const box = useRef(null);

  const load = useCallback(() => api('/api/v1/work-jobs/live', { token }).then(r => { setD(r); setErr(''); }).catch(e => setErr(e.message)), [token]);
  useEffect(() => { load(); const timer = setInterval(load, 15000); return () => clearInterval(timer); }, [load]);

  if (err && !d) return <div className="mz-empty" dir="auto">{ui(err)}</div>;
  if (!d) return <div className="tm">{ui('加载中…')}</div>;
  return <LiveBoardView data={d} warehouse={wh} setWarehouse={setWh} boxRef={box} />;
}

export function LiveBoardView({ data: d, warehouse: wh = '', setWarehouse = () => {}, boxRef }) {
  const { ui, lang } = useLang();
  const count = value => formatNumber(value ?? 0, lang);
  const shown = d.warehouses.filter(w => !wh || w.warehouse_code === wh);
  const jobs = shown.flatMap(w => w.jobs.map(j => ({ ...j, wh: w.warehouse_code })));
  const lanes = {};
  for (const job of jobs.filter(item => item.status !== 'cancelled')) (lanes[job.op_label || '__other__'] ||= []).push(job);
  const totals = shown.reduce((total, warehouse) => ({
    on: total.on + warehouse.on_site,
    work: total.work + warehouse.working,
    idle: total.idle + (warehouse.idle ?? 0),
    over: total.over + warehouse.risk.overdue,
    risk: total.risk + warehouse.risk.risk + warehouse.risk.stalled,
  }), { on: 0, work: 0, idle: 0, over: 0, risk: 0 });

  return (
    <div className="mz lb" ref={boxRef}>
      <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'center', marginBottom: 14, flexWrap: 'wrap', gap: 10 }}>
        <div><h2 style={{ margin: 0 }}>{ui('实时作业看板')}</h2><div className="tm" style={{ marginTop: 6 }}>
          {ui('每 {seconds} 秒刷新', { seconds: count(15) })} · <bdi>{hhmm(d.generated_at, lang)}</bdi> · {ui('只显示任务进度，不显示个人。进度条在时间条后面 = 会超时。')}
        </div></div>
        <button className="mz-btn" onClick={() => (document.fullscreenElement ? document.exitFullscreen() : boxRef?.current?.requestFullscreen?.())}><Maximize2 size={16} /> {ui('大屏')}</button>
      </div>

      <div className="lb-kpis">
        <div><span>{ui('在岗')}</span><b><bdi>{count(totals.on)}</bdi></b></div><div><span>{ui('作业中')}</span><b><bdi>{count(totals.work)}</bdi></b></div>
        <div title={ui('到了、还没派活的人数（实时，不留个人记录；在 WMS 里干活的仓不统计）')}><span>{ui('到岗未派活')}</span><b><bdi>{count(totals.idle)}</bdi></b></div>
        <div className={totals.over ? 'bad' : ''}><span>{ui('已超时')}</span><b><bdi>{count(totals.over)}</bdi></b></div>
        <div className={totals.risk ? 'warn' : ''}><span>{ui('有风险 / 停滞')}</span><b><bdi>{count(totals.risk)}</bdi></b></div>
      </div>

      <div className="lb-whs">
        <button className={`lb-wh${!wh ? ' on' : ''}`} onClick={() => setWarehouse('')}><b>{ui('全部仓库')}</b><span><bdi>{ui('{count} 个', { count: count(d.warehouses.length) })}</bdi></span></button>
        {d.warehouses.map(warehouse => (
          <button key={warehouse.warehouse_code} className={`lb-wh${wh === warehouse.warehouse_code ? ' on' : ''}${warehouse.risk.overdue ? ' bad' : warehouse.risk.risk + warehouse.risk.stalled ? ' warn' : ''}`} onClick={() => setWarehouse(warehouse.warehouse_code === wh ? '' : warehouse.warehouse_code)}>
            <b><bdi>{warehouse.warehouse_code}</bdi></b><span dir="auto">{warehouse.name}</span>
            <em><Users size={12} /> <bdi>{count(warehouse.working)}/{count(warehouse.on_site)}</bdi> · {ui('任务')} <bdi>{count(warehouse.jobs_active)}</bdi>{warehouse.risk.overdue ? <> · {ui('超时')} <bdi>{count(warehouse.risk.overdue)}</bdi></> : null}</em>
          </button>
        ))}
      </div>

      <section className="vz-card" style={{ marginBottom: 16 }}>
        <h3>{ui('心电图 · 近 3 小时在作业人数')}</h3>
        <div className="vz-note">{ui('每 10 分钟一个点。线变平 = 现场停了，红色标出；点仓库只看该仓。')}</div>
        <Pulse unit={ui('人')} labels={[-180, -120, -60, 0].map(minutes => hhmm(new Date(new Date(d.generated_at).getTime() + minutes * 60000).toISOString(), lang))}
          series={d.warehouses.filter(warehouse => (!wh || warehouse.warehouse_code === wh) && ((warehouse.pulse || []).some(value => value) || warehouse.on_site)).map(warehouse => ({ label: warehouse.warehouse_code, sub: warehouse.name, points: warehouse.pulse || [], onClick: () => setWarehouse(warehouse.warehouse_code === wh ? '' : warehouse.warehouse_code) }))} />
        {!d.warehouses.some(warehouse => (!wh || warehouse.warehouse_code === wh) && ((warehouse.pulse || []).some(value => value) || warehouse.on_site)) && <div className="vz-empty">{ui('近 3 小时没有作业，也没有人在岗')}</div>}
      </section>

      {!Object.keys(lanes).length && <div className="mz-empty">{ui('现在没有作业任务')}</div>}
      <div className="lb-lanes">
        {Object.entries(lanes).map(([lane, list]) => (
          <section key={lane} className="lb-lane">
            <div className="lb-lane-h"><span dir="auto">{lane === '__other__' ? ui('其他作业') : lane}</span><span>{ui('{count} 进行中', { count: count(list.filter(job => !['done', 'late'].includes(job.risk)).length) })}</span></div>
            {list.sort((a, b) => ORDER.indexOf(a.risk) - ORDER.indexOf(b.risk)).map(job => (
              <div key={job.id} className={`lb-job r-${job.risk}`}>
                <div className="lb-job-h"><b dir="auto">{job.title}</b><span className={`mj-tag ${RISK[job.risk]?.[1] || ''}`}>{ui(RISK[job.risk]?.[0] || job.status)}</span></div>
                <div className="tm"><bdi>{job.wh}</bdi>{job.client ? <> · <span dir="auto">{job.client}</span></> : null}{job.reference_no ? <> · <bdi>{job.reference_no}</bdi></> : null}</div>
                <JobBars job={job} />
                <div className="lb-job-f"><span><Users size={12} /> {ui('{count} 人在做', { count: count(job.crew_working) })}{job.crew_total > job.crew_working ? <> {' '}{ui('/ 共 {count}', { count: count(job.crew_total) })}</> : ''}</span>
                  <span>{job.due_at ? <>{ui('截止')} <bdi>{hhmm(job.due_at, lang)}</bdi></> : job.expected_minutes ? <>{ui('标准')} <bdi>{count(job.expected_minutes)}</bdi> {ui('分钟')}</> : null}{job.projected_finish && job.risk !== 'done' ? <> · {ui('预计')} <bdi>{hhmm(job.projected_finish, lang)}</bdi></> : null}</span></div>
              </div>
            ))}
          </section>
        ))}
      </div>
    </div>
  );
}
