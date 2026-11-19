import { uiText } from '../i18n/uiText.js';
import { useLang } from '../context/LangContext.jsx';
import { formatNumber, LOCALES, BUSINESS_TIMEZONE } from '../i18n/locale.js';
import { parseWorkQuantity, quantityPrompt, pauseLabel, unitLabel } from '../i18n/worker.js';
import { useCallback, useEffect, useState } from 'react';
import { Pause, Play, Plus, CheckCheck, Flag, ScanLine, IdCard, X, MonitorSmartphone } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import CameraScanButton from '../components/CameraScanButton.jsx';
import QrClock, { qrTokenFrom } from '../components/QrClock.jsx';

const RISK = { overdue: ['已超时', 'bad'], risk: ['有超时风险', 'warn'], stalled: ['停滞', 'warn'], late: ['超时完成', 'bad'], done: ['完成', 'ok'] };
const pct = v => `${Math.round(Math.min(1, v || 0) * 100)}%`;
const clockText = (iso, lang) => (iso ? new Date(iso).toLocaleTimeString(LOCALES[lang], { hour: '2-digit', minute: '2-digit', timeZone: BUSINESS_TIMEZONE }) : '');
const parts = (...xs) => xs.filter(Boolean).join(' · ');
const minutesSince = iso => Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 60000));

/** Worker phone: clock in with the site QR, pick a job, start / pause / report / finish. */
export default function MyJobs({ token }) {
  const { ui } = useLang();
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
  // 仓库扫码作业 (GET /api/v1/wms-links/mine): the client-warehouse WMS this person may enter today. No card when there is none.
  // The list carries no sign-on link (it may sit in a cache or the service worker): the one-time link (valid 60 s) is asked
  // with POST /api/v1/wms/instances/{id}/launch on the click, never kept (both answers: Cache-Control no-store).
  const [wms, setWms] = useState([]);
  const [opening, setOpening] = useState(null);
  // 替岗 (GET /api/v1/relief/mine): am I in the pool, and the extra shifts offered to me or accepted by me
  const [relief, setRelief] = useState(null);
  const loadRelief = useCallback(() => api('/api/v1/relief/mine', { token }).then(setRelief).catch(() => setRelief(null)), [token]);
  useEffect(() => { loadRelief(); const t = setInterval(loadRelief, 60000); return () => clearInterval(t); }, [loadRelief]);
  const onRelief = async (offer, action) => {
    try { await api(`/api/v1/relief/offers/${offer.offer_id}/${action}`, { method: 'POST', token }); } catch (e) { toast(e.message, 'err'); }
    loadRelief();
  };
  const onReliefPool = async available => {
    try { await api('/api/v1/relief/mine', { method: 'PUT', token, body: { available } }); } catch (e) { toast(e.message, 'err'); }
    loadRelief();
  };
  const loadWms = useCallback(() => api('/api/v1/wms-links/mine', { token }).then(rows => setWms(Array.isArray(rows) ? rows : [])).catch(() => setWms([])), [token]);
  useEffect(() => { loadWms(); }, [loadWms]);
  const openPda = async (site) => {
    setOpening(site.instance_id);
    try {
      const { url } = await api(`/api/v1/wms/instances/${site.instance_id}/launch`, { method: 'POST', token, body: { target: 'pda' } });
      if (!url) { toast(ui("这个仓的 WMS 暂时连不上，请找驻仓经理"), 'err'); return; }
      window.location.assign(url);
    } catch (e) {
      // 403 / 404: no longer allowed here today (placement ended, home warehouse changed, WMS stopped) → the list is re-read
      if (e.status === 403 || e.status === 404) loadWms();
      toast(e.status === 404 ? ui("这个仓的 WMS 已停用：请找驻仓经理") : e.message || ui("这个仓的 WMS 暂时进不去，请找驻仓经理"), 'err');
    } finally { setOpening(null); }
  };

  const act = async (job, action, body) => {
    try {
      await api(`/api/v1/work-jobs/${job.id}/${action}`, { method: 'POST', token, body: body || {} });
      await load();
    } catch (e) { toast(e.message, 'err'); }
  };
  const askQty = (label) => {
    const v = window.prompt(label, '');
    if (v === null) return undefined;
    const n = parseWorkQuantity(v);
    if (n === undefined) toast(ui('请输入非负数量，不要使用千位分隔符。'), 'err');
    return n;
  };

  if (qr) return <QrClock token={token} qr={qr} onCancel={() => setQr(null)} onDone={() => { setQr(null); load(); }} />;
  if (!d) return <div className="tm">{ui("加载中…")}</div>;
  return <JobsView d={d} wms={wms} opening={opening} badge={badge} pauseFor={pauseFor}
    openPda={openPda} setQr={setQr} navigate={navigate} showBadge={showBadge} setBadge={setBadge}
    askQty={askQty} act={act} setPauseFor={setPauseFor} relief={relief} onRelief={onRelief} onReliefPool={onReliefPool} />;
}

export function JobsView(props) {
  const { lang } = useLang();
  return <JobsContent {...props} lang={lang} />;
}

export function JobsContent({ d, wms = [], opening, badge, pauseFor, openPda, setQr, navigate,
  showBadge, setBadge, askQty, act, setPauseFor, lang, relief = null, onRelief = () => {}, onReliefPool = () => {} }) {
  const ui = (source, values) => uiText(source, lang, values);
  const active = d.jobs.find(j => j.id === d.active_job_id);
  const others = d.jobs.filter(j => j.id !== d.active_job_id);
  // the warehouse clocked in at first, then today's sites, then the rest (a single grant)
  const here = (d.on_site?.warehouse_code || '').toUpperCase();
  const sites = [...wms].sort((a, b) => (b.warehouse_code === here) - (a.warehouse_code === here) || (b.here_today - a.here_today));

  return (
    <div className="myjobs" data-no-i18n>
      {sites.length > 0 && (
        <div className="mj-wms">
          <div className="mj-k">{ui("仓库扫码作业")}</div>
          {sites.map(site => (
            <button key={site.instance_id} type="button" className={`mj-wms-go${site.here_today ? '' : ' other'}`} disabled={opening === site.instance_id} onClick={() => openPda(site)}>
              <MonitorSmartphone size={24} />
              <span><b><bdi>{site.warehouse_name || site.warehouse_code}</bdi></b>
                <small><bdi>{site.warehouse_code}</bdi> · {ui(site.warehouse_code === here ? '已在这里上班' : site.here_today ? '今天在这个仓' : '单独开通')}</small></span>
              <em>{opening === site.instance_id ? ui("正在打开…") : ui("进入 PDA")}</em>
            </button>
          ))}
          <div className="mj-wms-note">{ui("点一下直接进这个仓的 PDA 扫码接任务、计件，用本系统账号，不用另外的密码。")}</div>
        </div>
      )}
      <div className={`mj-site${d.on_site ? ' on' : ''}`}>
        <div>
          <b>{d.on_site ? <>{ui('已在仓库上班')} · <bdi>{d.on_site.warehouse_code}</bdi></> : ui('还没有上班打卡')}</b>
          <span>{d.on_site ? <>{ui('开始时间')} · <bdi>{d.on_site.since.slice(0, 5)}</bdi></> : ui('扫仓库门口的二维码上班')}</span>
        </div>
        <CameraScanButton big label={d.on_site ? ui("扫码下班") : ui("扫码上班")} title={d.on_site ? ui("扫码下班") : ui("扫码上班")} onScan={v => setQr(qrTokenFrom(v))} />
      </div>
      {/* 到点必须下班 (services/shift_limits): hours worked today and by when to clock out */}
      {d.on_site && d.shift && (d.shift.rest_short || d.shift.level) && (
        <div className={`mj-limit${d.shift.level === 'relief' && !d.shift.rest_short ? '' : ' bad'}`} role="status">
          {d.shift.rest_short
            ? ui("离上一班下班不到 11 小时：{time} 以后才能开工，请找驻仓经理。", { time: clockText(d.shift.rest_ok_at, lang) })
            : d.shift.level === 'limit'
              ? ui("今天已经工作满 {limit} 小时：请交接后现在打下班卡。", { limit: formatNumber(d.shift.limit_hours, lang) })
              : ui("今天已经工作 {hours} 小时，最晚 {time} 必须下班。", { hours: formatNumber(d.shift.worked_hours, lang, { maximumFractionDigits: 1 }), time: clockText(d.shift.must_leave_at, lang) })}
        </div>
      )}
      {/* 替岗 (services/relief): extra shifts offered to me — voluntary, first come first served — and whether I want them */}
      {relief && (
        <div className="mj-relief">
          {relief.offers.map(offer => (
            <div key={offer.offer_id} className={`mj-offer${offer.status === 'accepted' ? ' accepted' : ''}`}>
              <small>{offer.status === 'accepted' ? ui("你已经接了这个临时班") : ui("临时班邀请")}</small>
              <b><bdi>{offer.warehouse_code}</bdi> · <bdi>{offer.work_date.slice(8)}.{offer.work_date.slice(5, 7)}.</bdi> <bdi>{offer.start}–{offer.end}</bdi></b>
              <small>{ui("{hours} 小时 · 需要 {n} 人，已有 {taken} 人接了", { hours: formatNumber(offer.hours, lang), n: offer.headcount, taken: offer.taken })}</small>
              {offer.note && <small dir="auto"><bdi>{offer.note}</bdi></small>}
              {offer.status === 'accepted'
                ? <><small>{ui("请按时到仓库门口扫码上班。")}</small>
                  <div className="mj-offer-actions"><button type="button" onClick={() => onRelief(offer, 'withdraw')}>{ui("来不了，取消")}</button></div></>
                : <div className="mj-offer-actions">
                  <button type="button" className="go" onClick={() => onRelief(offer, 'accept')}>{ui("接这个班")}</button>
                  <button type="button" onClick={() => onRelief(offer, 'decline')}>{ui("不接")}</button>
                </div>}
            </div>
          ))}
          <label className="mj-relief-opt"><input type="checkbox" checked={relief.available} onChange={e => onReliefPool(e.target.checked)} />{ui("有临时班时通知我")}</label>
          <div className="mj-relief-note">{ui("临时班是自愿的：可以随时关掉，不接也没有任何影响。")}</div>
        </div>
      )}
      <div className="mj-alt">{ui("门口没有二维码？")}<button type="button" className="mj-link" onClick={() => navigate('/clock')}>{ui("用定位打卡")}</button>
        <span> · </span><button type="button" className="mj-link" onClick={showBadge}><IdCard size={13} />{ui("我的工牌")}</button></div>
      {badge && <div className="mj-badge" onClick={() => setBadge(null)}>
        <div className="mj-badge-card" onClick={e => e.stopPropagation()}>
          <button type="button" className="mj-badge-x" onClick={() => setBadge(null)} aria-label={ui("关闭")}><X size={20} /></button>
          <b><bdi>{badge.name}</bdi></b><span>{ui("工号")} <bdi>{badge.emp_no}</bdi></span>
          <div className="mj-badge-qr" dangerouslySetInnerHTML={{ __html: badge.qr_svg.replace(/<\?xml[^>]*>/, '') }} />
          <code dir="ltr">{badge.badge_code}</code>
          <p>{ui("在现场平板上把屏幕对准摄像头，或让组长扫。屏幕调亮一点更好扫。和纸质工牌是同一张，补发后旧码一起失效。")}</p>
        </div>
      </div>}

      {active && (
        <div className="mj-active">
          <div className="mj-k">{ui("正在做")} · {ui("已用分钟")} <bdi>{formatNumber(minutesSince(d.active_since), lang)}</bdi></div>
          <div className="mj-title"><bdi>{active.title}</bdi></div>
          <div className="mj-sub"><bdi>{parts(active.op_label, active.reference_no)}</bdi>{active.due_at && <> · {ui("截止")} <bdi>{clockText(active.due_at, lang)}</bdi></>}</div>
          <JobBars job={active} />
          <div className="mj-actions">
            <button className="mj-btn" onClick={() => { const q = askQty(quantityPrompt('progress', active.unit, lang)); if (q) act(active, 'progress', { qty: q }); }}><Plus size={20} />{ui("报数量")}</button>
            <button className="mj-btn" onClick={() => setPauseFor(active)}><Pause size={20} />{ui("暂停")}</button>
            <button className="mj-btn" onClick={() => { const q = askQty(quantityPrompt('finish', active.unit, lang)); if (q !== undefined) act(active, 'finish', { qty: q || null }); }}><Flag size={20} />{ui("我的部分完成")}</button>
            <button className="mj-btn dark" onClick={() => { const q = askQty(quantityPrompt('finish', active.unit, lang)); if (q !== undefined && window.confirm(ui("确认整个任务已完成？"))) act(active, 'finish', { qty: q || null, finish_job: true }); }}><CheckCheck size={20} />{ui("整个任务完成")}</button>
          </div>
        </div>
      )}

      {pauseFor && (
        <div className="mj-pause">
          <b>{ui("为什么暂停？")}</b>
          <div className="mj-reasons">{Object.entries(d.pause_reasons).map(([k, label]) => (
            <button key={k} className="mj-btn" onClick={() => { const job = pauseFor; setPauseFor(null); act(job, 'pause', { reason: k }); }}>{pauseLabel(k, label, lang)}</button>
          ))}</div>
          <button className="mz-btn mz-btn-s" onClick={() => setPauseFor(null)}>{ui("取消")}</button>
        </div>
      )}

      <div className="mj-h">{d.on_site ? ui("可以做的作业") : ui("分配给我的作业")}</div>
      {!others.length && <div className="mz-empty">{d.on_site ? ui("暂时没有作业，等驻仓经理派工") : ui("上班打卡后会显示本仓的作业")}</div>}
      {others.map(job => (
        <div key={job.id} className="mj-job">
          <div className="mj-job-main">
            <div className="mj-title"><bdi>{job.title}</bdi>{job.assigned && <span className="mj-tag">{ui("派给我")}</span>}{RISK[job.risk] && <span className={`mj-tag ${RISK[job.risk][1]}`}>{ui(RISK[job.risk][0])}</span>}</div>
            <div className="mj-sub"><bdi>{parts(job.op_label, job.reference_no)}</bdi> · {ui("正在作业人数")} <bdi>{formatNumber(job.crew_working, lang)}</bdi>{job.due_at && <> · {ui("截止")} <bdi>{clockText(job.due_at, lang)}</bdi></>}</div>
            <JobBars job={job} />
          </div>
          <button className="mj-start" disabled={!d.on_site} onClick={() => act(job, 'start')}><Play size={22} />{job.started_at ? ui("加入 / 继续") : ui("开工")}</button>
        </div>
      ))}
      {!d.on_site && <div className="tm" style={{ marginTop: 10, display: 'flex', gap: 6, alignItems: 'center' }}><ScanLine size={14} />{ui("手机相机直接扫门口二维码也可以。")}</div>}
    </div>
  );
}

export function JobBars({ job }) {
  const { ui, lang } = useLang();
  return (
    <div className="mj-bars">
      <div className="mj-bar"><span>{ui("进度")}</span><i><b style={{ width: pct(job.progress) }} /></i><em><bdi>{formatNumber(job.done_qty, lang)}{job.planned_qty ? `/${formatNumber(job.planned_qty, lang)}` : ""} {unitLabel(job.unit, lang)}</bdi></em></div>
      {job.time_used != null && <div className={`mj-bar time ${job.time_used > 1 ? 'bad' : job.risk === 'risk' ? 'warn' : ''}`}><span>{ui("时间")}</span><i><b style={{ width: pct(job.time_used) }} /></i><em><bdi>{formatNumber(Math.min(1, job.time_used || 0), lang, { style: "percent" })}</bdi></em></div>}
    </div>
  );
}
