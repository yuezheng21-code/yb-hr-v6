import { useCallback, useEffect, useState } from 'react';
import { Pause, Play, Plus, CheckCheck, Flag, ScanLine, IdCard, X } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import CameraScanButton from '../components/CameraScanButton.jsx';
import QrClock, { qrTokenFrom } from '../components/QrClock.jsx';

const RISK = { overdue: ['已超时', 'bad'], risk: ['有超时风险', 'warn'], stalled: ['停滞', 'warn'], late: ['超时完成', 'bad'], done: ['完成', 'ok'] };
const pct = v => `${Math.round(Math.min(1, v || 0) * 100)}%`;
const clockText = iso => (iso ? new Date(iso).toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' }) : '');
const parts = (...xs) => xs.filter(Boolean).join(' · ');
const minutesSince = iso => Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 60000));

/** Worker phone: clock in with the site QR, pick a job, start / pause / report / finish. */
export default function MyJobs({ token }) {
  const toast = useToast();
  const navigate = useNavigate();
  const [d, setD] = useState(null);
  const [qr, setQr] = useState(null);
  const [badge, setBadge] = useState(null);
  const showBadge = () => api('/api/v1/badges/me', { token }).then(setBadge).catch(e => toast(e.message, 'err'));
  const [pauseFor, setPauseFor] = useState(null);
  const [, tick] = useState(0);

  const load = useCallback(() => api('/api/v1/work-jobs/mine', { token }).then(setD).catch(e => toast(e.message, 'err')), [token]);
  useEffect(() => { load(); const t = setInterval(load, 20000); const s = setInterval(() => tick(x => x + 1), 30000); return () => { clearInterval(t); clearInterval(s); }; }, [load]);

  const act = async (job, action, body) => {
    try {
      await api(`/api/v1/work-jobs/${job.id}/${action}`, { method: 'POST', token, body: body || {} });
      await load();
    } catch (e) { toast(e.message, 'err'); }
  };
  const askQty = (label) => {
    const v = window.prompt(label, '');
    if (v === null) return undefined;
    const n = Number(String(v).replace(',', '.'));
    return Number.isFinite(n) && n >= 0 ? n : undefined;
  };

  if (qr) return <QrClock token={token} qr={qr} onCancel={() => setQr(null)} onDone={() => { setQr(null); load(); }} />;
  if (!d) return <div className="tm">加载中…</div>;
  const active = d.jobs.find(j => j.id === d.active_job_id);
  const others = d.jobs.filter(j => j.id !== d.active_job_id);

  return (
    <div className="myjobs">
      <div className={`mj-site${d.on_site ? ' on' : ''}`}>
        <div>
          <b>{d.on_site ? `已在 ${d.on_site.warehouse_code} 上班` : '还没有上班打卡'}</b>
          <span>{d.on_site ? `自 ${d.on_site.since.slice(0, 5)}` : '扫仓库门口的二维码上班'}</span>
        </div>
        <CameraScanButton big label={d.on_site ? '扫码下班' : '扫码上班'} title={d.on_site ? '扫码下班' : '扫码上班'} onScan={v => setQr(qrTokenFrom(v))} />
      </div>
      <div className="mj-alt">门口没有二维码？<button type="button" className="mj-link" onClick={() => navigate('/clock')}>用定位打卡</button>
        <span> · </span><button type="button" className="mj-link" onClick={showBadge}><IdCard size={13} /> 我的工牌</button></div>
      {badge && <div className="mj-badge" onClick={() => setBadge(null)}>
        <div className="mj-badge-card" onClick={e => e.stopPropagation()}>
          <button type="button" className="mj-badge-x" onClick={() => setBadge(null)} aria-label="关闭"><X size={20} /></button>
          <b>{badge.name}</b><span>工号 {badge.emp_no}</span>
          <div className="mj-badge-qr" dangerouslySetInnerHTML={{ __html: badge.qr_svg.replace(/<\?xml[^>]*>/, '') }} />
          <code>{badge.badge_code}</code>
          <p>在现场平板上把屏幕对准摄像头，或让组长扫。屏幕调亮一点更好扫。和纸质工牌是同一张，补发后旧码一起失效。</p>
        </div>
      </div>}

      {active && (
        <div className="mj-active">
          <div className="mj-k">正在做 · 已 {minutesSince(d.active_since)} 分钟</div>
          <div className="mj-title">{active.title}</div>
          <div className="mj-sub">{parts(active.op_label, active.reference_no, active.due_at && `截止 ${clockText(active.due_at)}`)}</div>
          <JobBars job={active} />
          <div className="mj-actions">
            <button className="mj-btn" onClick={() => { const q = askQty(`本次增加多少${active.unit || '件'}？`); if (q) act(active, 'progress', { qty: q }); }}><Plus size={20} />报数量</button>
            <button className="mj-btn" onClick={() => setPauseFor(active)}><Pause size={20} />暂停</button>
            <button className="mj-btn" onClick={() => { const q = askQty(`你这段完成了多少${active.unit || '件'}？（没有可留空）`); if (q !== undefined) act(active, 'finish', { qty: q || null }); }}><Flag size={20} />我的部分完成</button>
            <button className="mj-btn dark" onClick={() => { const q = askQty('整个任务已全部完成。你这段完成了多少？（没有可留空）'); if (q !== undefined && window.confirm('确认整个任务已完成？')) act(active, 'finish', { qty: q || null, finish_job: true }); }}><CheckCheck size={20} />整个任务完成</button>
          </div>
        </div>
      )}

      {pauseFor && (
        <div className="mj-pause">
          <b>为什么暂停？</b>
          <div className="mj-reasons">{Object.entries(d.pause_reasons).map(([k, label]) => (
            <button key={k} className="mj-btn" onClick={() => { const job = pauseFor; setPauseFor(null); act(job, 'pause', { reason: k }); }}>{label}</button>
          ))}</div>
          <button className="mz-btn mz-btn-s" onClick={() => setPauseFor(null)}>取消</button>
        </div>
      )}

      <div className="mj-h">{d.on_site ? '可以做的作业' : '分配给我的作业'}</div>
      {!others.length && <div className="mz-empty">{d.on_site ? '暂时没有作业，等驻仓经理派工' : '上班打卡后会显示本仓的作业'}</div>}
      {others.map(job => (
        <div key={job.id} className="mj-job">
          <div className="mj-job-main">
            <div className="mj-title">{job.title}{job.assigned && <span className="mj-tag">派给我</span>}{RISK[job.risk] && <span className={`mj-tag ${RISK[job.risk][1]}`}>{RISK[job.risk][0]}</span>}</div>
            <div className="mj-sub">{parts(job.op_label, job.reference_no, `${job.crew_working} 人在做`, job.due_at && `截止 ${clockText(job.due_at)}`)}</div>
            <JobBars job={job} />
          </div>
          <button className="mj-start" disabled={!d.on_site} onClick={() => act(job, 'start')}><Play size={22} />{job.started_at ? '加入 / 继续' : '开工'}</button>
        </div>
      ))}
      {!d.on_site && <div className="tm" style={{ marginTop: 10, display: 'flex', gap: 6, alignItems: 'center' }}><ScanLine size={14} />手机相机直接扫门口二维码也可以。</div>}
    </div>
  );
}

export function JobBars({ job }) {
  return (
    <div className="mj-bars">
      <div className="mj-bar"><span>进度</span><i><b style={{ width: pct(job.progress) }} /></i><em>{job.planned_qty ? `${job.done_qty}/${job.planned_qty} ${job.unit || ''}` : `${job.done_qty} ${job.unit || ''}`}</em></div>
      {job.time_used != null && <div className={`mj-bar time ${job.time_used > 1 ? 'bad' : job.risk === 'risk' ? 'warn' : ''}`}><span>时间</span><i><b style={{ width: pct(job.time_used) }} /></i><em>{pct(job.time_used)}</em></div>}
    </div>
  );
}
