import { useCallback, useEffect, useRef, useState } from 'react';
import { ArrowLeft, Check, LogOut, Pause, Play, QrCode, ScanLine, Square, Users, Wifi, WifiOff, X } from 'lucide-react';
import { api, apiClient } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import CameraScanButton from '../components/CameraScanButton.jsx';
import JobCorrection from '../components/JobCorrection.jsx';
import { scanFeedback } from '../services/scanner.js';
import { JobBars } from './MyJobs.jsx';
import LiveBoard from './LiveBoard.jsx';
import InstallApp from '../components/InstallApp.jsx';

// 0.14: the job's own list from the backend (job.pause_reasons): AÜG 「等指令」, Werk / Dienst 「等甲方放行 / 工单」;
// switching to another job is done by starting it, so 「调去别的任务」 is not offered here
const PAUSES = [['wait_goods', '等货'], ['wait_truck', '等车 / 等柜'], ['equipment', '设备故障'], ['break', '休息'], ['waiting_release', '等甲方放行 / 工单'], ['other', '其他']];
const pausesFor = job => (job?.pause_reasons || PAUSES).filter(([k]) => k !== 'other_job');
const RISK = { overdue: ['已超时', 'bad'], risk: ['有风险', 'warn'], stalled: ['停滞', 'warn'], waiting: ['待开工', ''], ok: ['进行中', 'ok'] };
const hhmm = () => new Date().toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' });

/**
 * 现场平板: one tablet at the warehouse, three screens.
 *   打卡   — a code that changes every 30 s for phones; a badge scan for workers without a phone
 *   作业台 — scan the badges of the people, tap the job, tap what they do (start / quantity / pause / stop)
 *   看板   — the site's live board (tasks only, no names)
 * Runs under a site account (warehouse / team leader / site manager). A scanner gun works anywhere:
 * the badge field keeps the focus.
 */
export default function SiteTablet({ token, user, onLogout, onBack }) {
  const toast = useToast();
  const [tab, setTab] = useState('clock');
  const [warehouses, setWarehouses] = useState([]);
  const [wh, setWh] = useState(user?.bound_warehouse || '');
  const [online, setOnline] = useState(navigator.onLine);
  const [now, setNow] = useState(hhmm());

  useEffect(() => {
    api('/api/v1/warehouses?status=active', { token }).then(list => { setWarehouses(list); setWh(w => w || list[0]?.code || ''); }).catch(e => toast(e.message, 'err'));
    const t = setInterval(() => setNow(hhmm()), 15000);
    const on = () => setOnline(true), off = () => setOnline(false);
    window.addEventListener('online', on); window.addEventListener('offline', off);
    return () => { clearInterval(t); window.removeEventListener('online', on); window.removeEventListener('offline', off); };
  }, [token]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="st">
      <header className="st-top">
        <button className="st-icon" onClick={onBack} title="返回"><ArrowLeft size={20} /></button>
        <b className="st-title">现场平板</b>
        {user?.bound_warehouse ? <span className="st-wh">{wh}</span>
          : <select className="st-wh" value={wh} onChange={e => setWh(e.target.value)}>{warehouses.map(w => <option key={w.code} value={w.code}>{w.code} · {w.name}</option>)}</select>}
        <nav className="st-tabs">
          {[['clock', '打卡', QrCode], ['jobs', '作业台', ScanLine], ['board', '看板', Users]].map(([k, l, I]) => (
            <button key={k} className={tab === k ? 'on' : ''} onClick={() => setTab(k)}><I size={18} /> {l}</button>
          ))}
        </nav>
        <span className={`st-net${online ? '' : ' off'}`}>{online ? <Wifi size={16} /> : <WifiOff size={16} />} {now}</span>
        <InstallApp compact />
        <button className="st-icon" onClick={onLogout} title="退出"><LogOut size={18} /></button>
      </header>
      {!online && <div className="st-offline">网络断开：打卡和作业操作要等网络恢复后再做（之前已提交的记录不受影响）。</div>}
      <main className="st-main">
        {!wh ? <div className="mz-empty">请选择仓库</div>
          : tab === 'clock' ? <ClockWall token={token} wh={wh} />
          : tab === 'jobs' ? <JobDesk token={token} wh={wh} />
          : <LiveBoard token={token} />}
      </main>
    </div>
  );
}

/** Badge field that keeps the focus, so a scanner gun works without touching the screen. */
function BadgeInput({ onBadge, placeholder }) {
  const [v, setV] = useState('');
  const ref = useRef(null);
  useEffect(() => {
    const keep = setInterval(() => { if (document.activeElement === document.body) ref.current?.focus(); }, 1500);
    return () => clearInterval(keep);
  }, []);
  const go = () => { const x = v.trim(); if (x) { onBadge(x); setV(''); } };
  return (
    <div className="st-badge">
      <input ref={ref} autoFocus value={v} placeholder={placeholder} onChange={e => setV(e.target.value)} onKeyDown={e => e.key === 'Enter' && go()} inputMode="text" autoComplete="off" />
      <button className="st-btn" onClick={go} disabled={!v.trim()}>确认</button>
      <CameraScanButton big continuous label="摄像头扫工牌" title="扫工牌" onScan={x => onBadge(x)} />
    </div>
  );
}

function ClockWall({ token, wh }) {
  const toast = useToast();
  const [img, setImg] = useState('');
  const [log, setLog] = useState([]);

  useEffect(() => {
    let alive = true, url = '';
    const load = async () => {
      try {
        const r = await apiClient.get(`/api/v1/clock/kiosk/qr.png?warehouse_code=${encodeURIComponent(wh)}`, { responseType: 'blob', headers: { Authorization: `Bearer ${token}` } });
        if (!alive) return;
        if (url) URL.revokeObjectURL(url);
        url = URL.createObjectURL(r.data);
        setImg(url);
      } catch { /* keep the last code; it stays valid for 90 s */ }
    };
    load();
    const t = setInterval(load, 30000);
    return () => { alive = false; clearInterval(t); if (url) URL.revokeObjectURL(url); };
  }, [token, wh]);

  // 0.13: an open shift of yesterday older than 10 h is not closed by the scan — the person picks one of two buttons
  const [choose, setChoose] = useState(null);  // { badge, name, open_shift, choices, message, at }
  useEffect(() => {
    if (!choose) return undefined;
    const t = setTimeout(() => setChoose(null), 60000);  // nobody answered: nothing recorded, scan again
    return () => clearTimeout(t);
  }, [choose]);

  const badge = async (raw, choice) => {
    try {
      const r = await api('/api/v1/clock/kiosk/badge', { method: 'POST', token, body: { warehouse_code: wh, badge: raw, ...(choice ? { choice } : {}) } });
      scanFeedback();
      if (r.needs_choice) { setChoose({ ...r, badge: raw }); return; }
      setChoose(null);
      const note = (r.missing_clock_out ? `；${r.missing_clock_out.work_date.slice(5)} ${r.missing_clock_out.clock_time} 那一班没有下班卡，已通知组长更正` : '')
        + (r.site_note ? '；这个仓今天没有他的驻场，已照常记录为「待归属」，HR 会核对' : '');   // 0.6: recorded, never refused
      setLog(l => [{ ...r, ok: true, note, at: hhmm() }, ...l].slice(0, 12));
    } catch (e) {
      setChoose(null);
      setLog(l => [{ name: raw, error: e.message, at: hhmm() }, ...l].slice(0, 12));
      toast(e.message, 'err');
    }
  };

  return (
    <div className="st-clock">
      <section className="st-qr">
        <h2>有手机：用手机扫这个码</h2>
        {img ? <img src={img} alt="打卡二维码" /> : <div className="st-qr-wait">二维码加载中…</div>}
        <p>每 30 秒自动更换，拍照转发给别人无效。扫码后在手机上确认上班 / 下班。</p>
      </section>
      <section className="st-side">
        <h2>没手机：扫工牌</h2>
        <BadgeInput onBadge={x => badge(x)} placeholder="扫工牌，回车" />
        {choose && (
          <div className="st-choice" role="dialog" aria-label="选择打卡类型">
            <b>{choose.name}</b>
            <p>{choose.message}</p>
            <div className="st-choice-btns">
              {(choose.choices || []).map(c => (
                <button key={c.value} className={`st-btn ${c.value === 'start_today' ? 'in' : 'out'}`} onClick={() => badge(choose.badge, c.value)}>
                  {c.value === 'start_today' ? <Play size={22} /> : <Square size={22} />} {c.label}
                </button>
              ))}
              <button className="st-btn" onClick={() => setChoose(null)}><X size={18} /> 取消</button>
            </div>
            <p className="tm">选「今天上班」：昨天那一班保留为没有下班时间，系统给组长发一条「漏打下班卡」更正任务。</p>
          </div>
        )}
        <p className="tm">第一次扫是上班，再扫是下班；记录标为「平板打卡」。上一班超过 10 小时还没下班时，会让本人选「昨天的班下班」或「今天上班」；超过 16 小时直接记今天上班，并给组长发更正任务。只认工牌，输入工号无效；没带工牌找组长点名。工牌在「现场派工 › 工牌」打印。</p>
        <ul className="st-log">
          {log.map((r, i) => (
            <li key={i} className={r.ok ? (r.clock_type === 'in' ? 'in' : 'out') : 'bad'}>
              <b>{r.name}</b><span>{r.ok ? `${r.clock_type === 'in' ? '上班' : '下班'}${r.note || ''}` : r.error}</span><em>{r.at}</em>
            </li>
          ))}
          {!log.length && <li className="st-empty">今天在这台平板上还没有人刷卡</li>}
        </ul>
      </section>
    </div>
  );
}

function JobDesk({ token, wh }) {
  const toast = useToast();
  const [jobs, setJobs] = useState([]);
  const [crew, setCrew] = useState([]);  // employees scanned for the next action
  const [job, setJob] = useState(null);
  const [qty, setQty] = useState('');
  const [fix, setFix] = useState(null);

  const load = useCallback(() => {
    api(`/api/v1/work-jobs?warehouse_code=${encodeURIComponent(wh)}`, { token }).then(setJobs).catch(e => toast(e.message, 'err'));
  }, [token, wh]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { load(); const t = setInterval(load, 20000); return () => clearInterval(t); }, [load]);

  const addBadge = async raw => {
    try {
      const p = await api(`/api/v1/badges/resolve?warehouse_code=${encodeURIComponent(wh)}&badge=${encodeURIComponent(raw)}`, { token });
      if (!p.on_site) toast(`${p.name} 今天还没在本仓打卡，开工会被拒绝`, 'err');
      scanFeedback();
      setCrew(c => (c.some(x => x.id === p.id) ? c : [...c, p]));
    } catch (e) { toast(e.message, 'err'); }
  };

  const act = async (action, extra = {}) => {
    if (!job || !crew.length) return;
    try {
      const r = await api(`/api/v1/work-jobs/${job.id}/crew`, { method: 'POST', token, body: { action, employee_ids: crew.map(p => p.id), ...extra } });
      const ok = r.done.map(d => d.name).join('、');
      if (ok) toast(`${{ start: '开工', pause: '暂停', qty: '已报数量', finish: '已下工' }[action]}：${ok}`, 'ok');
      if (r.failed.length) window.alert(r.failed.map(f => `${f.name || f.employee_id}：${f.error}`).join('\n'));
      setQty(''); setCrew([]); setJob(null); load();
    } catch (e) { toast(e.message, 'err'); }
  };
  const open = jobs.filter(j => !['done', 'cancelled'].includes(j.status));

  return (
    <div className="st-desk">
      <section className="st-crew">
        <h2>① 扫工牌（可以扫几个人一起）</h2>
        <BadgeInput onBadge={addBadge} placeholder="扫工牌，回车" />
        <div className="st-chips">
          {crew.map(p => <button key={p.id} className="st-chip" onClick={() => setCrew(c => c.filter(x => x.id !== p.id))}>{p.name} <X size={14} /></button>)}
          {!crew.length && <span className="tm">还没扫人</span>}
        </div>
      </section>
      <section>
        <h2>② 点任务</h2>
        <div className="st-jobs">
          {open.map(j => (
            <button key={j.id} className={`st-job r-${j.risk}${job?.id === j.id ? ' on' : ''}`} onClick={() => setJob(job?.id === j.id ? null : j)}>
              <div className="st-job-h"><b>{j.title}</b><span className={`mj-tag ${RISK[j.risk]?.[1] || ''}`}>{RISK[j.risk]?.[0] || j.status}</span></div>
              <div className="tm">{[j.package_no, j.reference_no, j.client].filter(Boolean).join(' · ')}</div>
              <JobBars job={j} />
              <div className="tm"><Users size={12} /> {j.crew_working || 0} 人在做</div>
            </button>
          ))}
          {!open.length && <div className="mz-empty">本仓现在没有进行中的任务（在「现场派工」建任务）</div>}
        </div>
      </section>
      {job && <section className="st-actions">
        <h2>③ {job.title} · {crew.length ? `${crew.length} 人` : '先扫工牌'}</h2>
        <div className="st-act-row">
          <button className="st-act go" disabled={!crew.length} onClick={() => act('start')}><Play size={22} /> 开工</button>
          <div className="st-qty"><input type="number" min="0" inputMode="decimal" placeholder={`数量${job.unit ? `（${job.unit}）` : ''}`} value={qty} onChange={e => setQty(e.target.value)} />
            <button className="st-act" disabled={!crew.length || !qty} onClick={() => act('qty', { qty: Number(qty) })}><Check size={22} /> 报数量</button></div>
          <button className="st-act stop" disabled={!crew.length} onClick={() => act('finish', qty ? { qty: Number(qty) } : {})}><Square size={20} /> 下工</button>
        </div>
        <div className="st-pause">{pausesFor(job).map(([k, l]) => <button key={k} disabled={!crew.length} onClick={() => act('pause', { reason: k, ...(qty ? { qty: Number(qty) } : {}) })}><Pause size={14} /> {l}</button>)}</div>
        <button className="mz-btn mz-btn-s" onClick={() => setFix(job)}>记错了？更正</button>
      </section>}
      {fix && <JobCorrection token={token} job={fix} onClose={() => setFix(null)} onDone={load} />}
    </div>
  );
}
