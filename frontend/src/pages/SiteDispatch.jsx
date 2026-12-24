import { useCallback, useEffect, useRef, useState } from 'react';
import { usePolling } from '../context/PageTabContext.jsx';
import { useLocation, useNavigate } from 'react-router-dom';
import { IdCard, Printer, QrCode, UserPlus, X } from 'lucide-react';
import { api, fetchBlob } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { JobBars } from './MyJobs.jsx';
import { Parallel } from '../components/viz/index.jsx';
import JobCorrection from '../components/JobCorrection.jsx';
import BadgeCards from '../components/BadgeCards.jsx';
import CameraScanButton from '../components/CameraScanButton.jsx';
import ReliefPanel from '../components/ReliefPanel.jsx';

const RISK = { overdue: ['已超时', 'bad'], risk: ['有风险', 'warn'], stalled: ['停滞', 'warn'], waiting: ['待开工', ''], ok: ['进行中', 'ok'], done: ['完成', 'ok'], late: ['超时完成', 'bad'], cancelled: ['已取消', ''] };
const EMPTY = { operation_type_id: '', title: '', reference_no: '', client: '', planned_qty: '', unit: '', sla_minutes: '', due_at: '', self_pick: true, work_package_id: '', employee_ids: [] };

/** 现场派工: the site manager creates jobs, assigns workers and watches each crew; also prints the clock-in QR. */
// 到点必须下班: what the dispatcher sees on a person near the daily limit (GET /work-jobs/people)
const limitNote = p => (p.rest_ok_at ? `休息不足，${p.rest_ok_at} 后才能派工`
  : p.shift_level === 'limit' ? '已到上限，必须下班'
    : p.shift_level && p.must_leave_at ? `最晚 ${p.must_leave_at} 下班` : '');

// Use the site's operation taxonomy, never infer freight details from free-form job titles.
const STAGES = { container:'卸柜', inbound:'入库', putaway:'上架', inventory:'库存', picking:'拣货',
  packing:'打包', outbound:'出库', returns:'退货', labeling:'贴标', project:'项目', other:'其他' };
const NO_FILTER = { stage:'', operation:'', source:'', mode:'', alert:'' };
const sourceText = { wms:'甲方 / WMS 推单', manual:'HR 手工建单' };

export default function SiteDispatch({ token }) {
  const toast = useToast();
  const location = useLocation();
  const navigate = useNavigate();
  // deep link from SLA 月报 (?warehouse=…, state.fixJob): a job without a package that blocks the shortfall opens in 更正
  const linkJob = location.state?.fixJob || null;
  const [warehouses, setWarehouses] = useState([]);
  const [wh, setWh] = useState(linkJob?.warehouse_code || new URLSearchParams(location.search).get('warehouse') || '');
  const [types, setTypes] = useState([]);
  const [packages, setPackages] = useState([]);
  const [people, setPeople] = useState([]);
  const [queue, setQueue] = useState(null);
  const [filters, setFilters] = useState(NO_FILTER);
  const request = useRef(0);
  const [form, setForm] = useState(EMPTY);
  const [qrs, setQrs] = useState([]);
  const [showQr, setShowQr] = useState(false);
  const [picked, setPicked] = useState([]);
  const [rollAt, setRollAt] = useState('');
  const [fixJob, setFixJob] = useState(linkJob);
  const [showDone, setShowDone] = useState(false);
  const [showBadges, setShowBadges] = useState(false);
  useEffect(() => { if (linkJob) navigate(location.pathname + location.search, { replace: true, state: null }); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    api('/api/v1/warehouses?status=active', { token }).then(list => { setWarehouses(list); if (list[0]) setWh(w => w || list[0].code); }).catch(e => toast(e.message, 'err'));
    api('/api/v1/ops/types?active_only=true', { token }).then(setTypes).catch(() => {});
  }, [token]);
  useEffect(() => { setFilters(NO_FILTER); }, [wh, showDone]);
  const load = useCallback(() => {
    const id = ++request.current;
    if (!wh) return;
    api(`/api/v1/work-jobs?warehouse_code=${encodeURIComponent(wh)}${showDone ? '&status=done&days=14' : ''}`, { token }).then(rows => {
      if (request.current === id) setQueue({ wh, showDone, rows });
    }).catch(e => toast(e.message, 'err'));
  }, [wh, token, showDone]);
  usePolling(load, 20000);
  useEffect(() => {
    if (wh) api(`/api/v1/work-jobs/packages?warehouse_code=${encodeURIComponent(wh)}`, { token }).then(setPackages).catch(() => setPackages([]));
  }, [wh, token]);
  const loadPeople = useCallback(() => { if (wh) api(`/api/v1/work-jobs/people?warehouse_code=${encodeURIComponent(wh)}`, { token }).then(setPeople).catch(() => setPeople([])); }, [wh, token]);
  useEffect(() => { loadPeople(); setPicked([]); }, [loadPeople]);
  const loadQr = useCallback(() => wh && api(`/api/v1/clock/qr-codes?warehouse_code=${encodeURIComponent(wh)}`, { token }).then(setQrs).catch(() => {}), [wh, token]);
  useEffect(() => { if (showQr) loadQr(); }, [showQr, loadQr]);

  const sitePeople = people;
  const siteTypes = types.filter(t => !t.warehouse_code || t.warehouse_code.toUpperCase() === wh);
  const set = (k, v) => setForm(f => ({ ...f, [k]: v }));
  const create = async () => {
    try {
      await api('/api/v1/work-jobs', { method: 'POST', token, body: {
        warehouse_code: wh, operation_type_id: form.operation_type_id ? Number(form.operation_type_id) : null, title: form.title,
        reference_no: form.reference_no || null, client: form.client || null, planned_qty: form.planned_qty ? Number(form.planned_qty) : null,
        unit: selectedType?.unit || form.unit, sla_minutes: form.sla_minutes ? Number(form.sla_minutes) : null, due_at: form.due_at || null,
        self_pick: form.self_pick, employee_ids: form.employee_ids.map(Number),
        work_package_id: form.work_package_id ? Number(form.work_package_id) : null,
      } });
      setForm(EMPTY);
      toast('任务已创建，工人手机上可以看到', 'ok');
      load();
    } catch (e) { toast(e.message, 'err'); }
  };
  // Results that list who worked and who was refused (roll call, crew actions).
  const report = (r, verb) => {
    const ok = (r.done || []).map(d => d.name).join('、');
    const bad = (r.failed || []).map(f => `${f.name || f.employee_id}：${f.error}`).join('\n');
    if (ok) toast(`${verb}：${ok}`, 'ok');
    if (bad) window.alert(`未完成：\n${bad}`);
  };
  const rollCall = async (clockType) => {
    if (!picked.length) { toast('先勾选人员', 'err'); return; }
    try {
      report(await api('/api/v1/clock/roll-call', { method: 'POST', token, body: { warehouse_code: wh, employee_ids: picked, clock_type: clockType, at: rollAt || null } }),
        clockType === 'in' ? '已代为上班打卡' : '已代为下班打卡');
      setPicked([]); loadPeople(); load();
    } catch (e) { toast(e.message, 'err'); }
  };
  const crew = async (job, action) => {
    const ids = (job.members || []).map(m => m.employee_id);
    if (!ids.length) { toast('先给任务加人', 'err'); return; }
    const body = { action, employee_ids: ids };
    if (action === 'pause') {
      // 0.14: the job's own list (job.pause_reasons): AÜG 「等指令」, Werk / Dienst and jobs without a package 「等甲方放行 / 工单」
      const reasons = Object.fromEntries(job.pause_reasons || [['wait_goods', '等货'], ['wait_truck', '等车 / 等柜'], ['equipment', '设备故障'], ['break', '休息'], ['other_job', '调去别的任务'], ['waiting_release', '等甲方放行 / 工单'], ['other', '其他']]);
      const pick = window.prompt(`暂停原因（输入编号）：\n${Object.values(reasons).map((r, i) => `${i + 1}. ${r}`).join('\n')}`, '1');
      const key = Object.keys(reasons)[Number(pick) - 1];
      if (!key) return;
      body.reason = key;
      const q = window.prompt(`这段全组完成了多少${job.unit || ''}？（没有可留空）`, '');
      if (q) body.qty = Number(q);
    }
    if (action === 'record') {
      const start = window.prompt('补录：开始时间（HH:MM，今天）', ''); if (!start) return;
      const end = window.prompt('补录：结束时间（HH:MM）', ''); if (!end) return;
      const q = window.prompt(`这段全组完成了多少${job.unit || ''}？（没有可留空）`, '');
      Object.assign(body, { start_at: start, end_at: end, qty: q ? Number(q) : null });
    }
    try { report(await api(`/api/v1/work-jobs/${job.id}/crew`, { method: 'POST', token, body }), { start: '已开工', pause: '已暂停', record: '已补录' }[action]); load(); }
    catch (e) { toast(e.message, 'err'); }
  };
  const call = async (path, body, msg) => {
    try { await api(path, { method: 'POST', token, body: body || {} }); if (msg) toast(msg, 'ok'); load(); } catch (e) { toast(e.message, 'err'); }
  };
  const printQr = async (q) => {
    const w = window.open('', '_blank');  // open on the tap: after the download the browser would block it
    if (!w) { toast('浏览器拦截了打印窗口，请允许本站弹出窗口后重试', 'err'); return; }
    try {
      const blob = await fetchBlob(`/api/v1/clock/qr-codes/${q.id}/png`, token);
      const url = URL.createObjectURL(blob);
      w.document.write(`<title>打卡二维码 ${wh}</title><div style="font-family:sans-serif;text-align:center;padding:40px"><h1 style="letter-spacing:.2em">${wh} · 上下班打卡</h1><img src="${url}" style="width:360px"><p style="font-size:20px">用手机扫码 → 登录自己的账号 → 确认上班 / 下班</p><p style="color:#888">${q.label}</p></div>`);
      w.document.close();
      setTimeout(() => w.print(), 400);
    } catch (e) { w.close(); toast(e.message, 'err'); }
  };

  const allJobs = queue?.wh === wh && queue.showDone === showDone ? queue.rows : [];
  const category = new Map(siteTypes.map(t => [t.id, t.category]));
  const stageOf = j => category.get(j.operation_type_id) || 'unmapped';
  const jobs = allJobs.filter(j =>
    (!filters.stage || stageOf(j) === filters.stage) &&
    (!filters.operation || j.op_label === filters.operation) &&
    (!filters.source || j.source === filters.source) &&
    (!filters.mode || (j.self_pick ? 'self' : 'assigned') === filters.mode) &&
    (!filters.alert || (filters.alert === 'freight' ? j.ingest_note?.includes('【物流提示】')
      : ['overdue', 'risk', 'stalled', 'late'].includes(j.risk))));
  const field = (key, label, options) => (
    <label className="tm">{label}
      <select className="mz-select" value={filters[key]} style={{ maxWidth:'100%' }}
        onChange={e => setFilters({ ...filters, [key]:e.target.value, ...(key === 'stage' ? { operation:'' } : {}) })}>
        <option value="">全部</option>
        {options.map(([k, title]) => <option key={k} value={k}>{title}</option>)}
      </select>
    </label>
  );
  const stages = new Set(allJobs.map(stageOf));
  const orderedStages = [...new Set([...Object.keys(STAGES), ...stages])].filter(k => stages.has(k));
  const selectedType = types.find(t => String(t.id) === String(form.operation_type_id));
  return (
    <div className="mz">
      <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'center', marginBottom: 14, flexWrap: 'wrap', gap: 10 }}>
        <div><h2 style={{ margin: 0 }}>现场派工</h2><div className="tm" style={{ marginTop: 6 }}>建任务 → 分配工人（或允许本仓工人自己领）→ 工人在手机上开工 / 暂停 / 完成，进度和时效实时更新。</div></div>
        <div className="ab" style={{ gap: 8 }}>
          <select className="mz-select" value={wh} onChange={e => setWh(e.target.value)}>{warehouses.map(w => <option key={w.code} value={w.code}>{w.code} · {w.name}</option>)}</select>
          <button className="mz-btn" onClick={() => setShowQr(s => !s)}><QrCode size={16} /> 打卡二维码</button>
          <button className="mz-btn" disabled={!wh} onClick={() => setShowBadges(true)}><IdCard size={16} /> 工牌</button>
        </div>
      </div>

      {/* 替岗 (F-45 / F-46): the staffing gap forecast, 要人, the answers, the pool */}
      <ReliefPanel token={token} warehouse={wh} packages={packages} types={siteTypes} />

      {showQr && (
        <div className="mz-card" style={{ padding: 14, marginBottom: 14 }}>
          <div className="ab" style={{ justifyContent: 'space-between' }}><b>{wh} 打卡二维码</b>
            <button className="mz-btn mz-btn-s" onClick={async () => { const label = window.prompt('贴在哪里？（如 正门 / 2 号门）', '正门'); if (label !== null) { await call('/api/v1/clock/qr-codes', { warehouse_code: wh, label }, '已生成新二维码'); loadQr(); } }}>+ 生成二维码</button></div>
          <div className="tm" style={{ margin: '6px 0 10px' }}>打印贴在仓库入口。手机扫码后用自己的账号确认上班 / 下班；手机给出位置时，人不在仓库范围内会被拒绝。二维码外流就停用，再打印一张新的。</div>
          {qrs.map(q => (
            <div key={q.id} className="ab" style={{ gap: 8, padding: '6px 0', borderTop: '1px solid var(--bd)' }}>
              <span style={{ flex: 1 }}>{q.label} {!q.active && <span className="tm">（已停用）</span>}</span>
              {q.active && <button className="mz-btn mz-btn-s" onClick={() => printQr(q)}><Printer size={14} /> 打印</button>}
              {q.active && <button className="mz-btn mz-btn-s" onClick={async () => { if (window.confirm('停用后这张二维码立即失效')) { await call(`/api/v1/clock/qr-codes/${q.id}/deactivate`, {}, '已停用'); loadQr(); } }}>停用</button>}
            </div>
          ))}
          {!qrs.length && <div className="tm">还没有二维码</div>}
        </div>
      )}

      <div className="mz-card" style={{ padding: 14, marginBottom: 14 }}>
        <div className="ab" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
          <div><b>今日点名</b><div className="tm">没有手机的工人由组长代为上下班打卡；记录会写明是谁代打的，工人在工时单里能看到并可以提出异议。</div></div>
          <div className="ab" style={{ gap: 6 }}>
            <input className="mz-input" type="time" value={rollAt} onChange={e => setRollAt(e.target.value)} title="留空 = 现在；最多补 3 小时内" style={{ width: 120 }} />
            <button className="mz-btn mz-btn-s" onClick={() => rollCall('in')}>勾选的人 上班</button>
            <button className="mz-btn mz-btn-s" onClick={() => rollCall('out')}>勾选的人 下班</button>
          </div>
        </div>
        <div className="sd-people" style={{ marginTop: 10 }}>{sitePeople.map(p => (
          <button key={p.id} type="button" className={`sd-person roll${picked.includes(p.id) ? ' on' : ''}${p.on_site ? ' here' : ''}`}
                  onClick={() => setPicked(x => x.includes(p.id) ? x.filter(i => i !== p.id) : [...x, p.id])}
                  title={p.on_site ? `${p.since} 上班${p.recorded_by ? `（${p.recorded_by} 代打）` : ''}` : p.on_site_elsewhere ? `在 ${p.on_site_elsewhere} 上班` : '今天未上班'}>
            <i className="sd-dot" />{p.name}{p.on_site ? ` · ${p.since}` : p.on_site_elsewhere ? ` · 在${p.on_site_elsewhere}` : ''}
            {/* 到点必须下班: near or at the daily limit, or the 11 h rest not over (services/shift_limits) */}
            {p.on_site && limitNote(p) && <em className={`sd-limit ${p.shift_level === 'limit' || p.rest_ok_at ? 'bad' : 'warn'}`}>{limitNote(p)}</em>}
          </button>
        ))}</div>
        <div className="tm" style={{ marginTop: 6 }}>绿点 = 今天已在本仓上班 · 已上班 {sitePeople.filter(p => p.on_site).length} / {sitePeople.length}</div>
      </div>

      <div className="mz-card" style={{ padding: 14, marginBottom: 14 }}>
        <b>新任务</b>
        <div className="sd-form">
          <label>作业类型<select className="mz-select" value={form.operation_type_id} onChange={e => { const t = types.find(x => String(x.id) === e.target.value); setForm(f => ({ ...f, operation_type_id: e.target.value, unit: t ? (t.unit || f.unit) : f.unit })); }}>
            <option value="">— 不选（只记时间）—</option>{siteTypes.map(t => <option key={t.id} value={t.id}>{t.name}{t.sla_minutes ? ` · 时效 ${t.sla_minutes} 分` : ''}</option>)}</select></label>
          <label>任务名称<input className="mz-input" value={form.title} placeholder={selectedType ? `默认：${selectedType.name} + 单号` : '如 TEMU 出库打包'} onChange={e => set('title', e.target.value)} /></label>
          <label>柜号 / 单号<span className="sd-scan"><input className="mz-input" value={form.reference_no} onChange={e => set('reference_no', e.target.value)} /><CameraScanButton title="扫柜号 / 单号" onScan={v => set('reference_no', v)} /></span></label>
          <label>工作包（客户合同）<select className="mz-select" value={form.work_package_id} onChange={e => set('work_package_id', e.target.value)}>
            <option value="">{packages.length === 1 ? '— 只有一个，自动选 —' : '— 不属于某个合同 —'}</option>
            {packages.map(p => <option key={p.id} value={p.id}>{p.package_no} · {p.name}</option>)}</select></label>
          <label>客户<input className="mz-input" value={form.client} onChange={e => set('client', e.target.value)} /></label>
          <label>计划数量<input className="mz-input" type="number" min="0" value={form.planned_qty} onChange={e => set('planned_qty', e.target.value)} /></label>
          {/* a job with an operation type is counted (and paid) in the unit of that type: the unit is not free then */}
          <label>单位{selectedType?.unit
            ? <input className="mz-input" value={selectedType.unit} readOnly aria-readonly="true" title="按作业类型的单位报数量" style={{ background: 'var(--bg2)', color: 'var(--tx2)' }} />
            : <input className="mz-input" value={form.unit} placeholder="箱 / 托 / 件" onChange={e => set('unit', e.target.value)} />}
            {selectedType?.unit && <span style={{ fontSize: 11, color: 'var(--tx3)', fontWeight: 400 }}>按作业类型的单位报数量</span>}</label>
          <label>时效（分钟，开工起算）<input className="mz-input" type="number" min="1" value={form.sla_minutes} placeholder={selectedType?.sla_minutes ? `默认 ${selectedType.sla_minutes}` : '不限'} onChange={e => set('sla_minutes', e.target.value)} /></label>
          <label>或截止时间<input className="mz-input" type="datetime-local" value={form.due_at} onChange={e => set('due_at', e.target.value)} /></label>
        </div>
        <div className="sd-people">{sitePeople.map(p => (
          <button key={p.id} type="button" className={`sd-person${form.employee_ids.includes(p.id) ? ' on' : ''}`}
                  disabled={p.shift_level === 'limit' || !!p.rest_ok_at} title={limitNote(p) || undefined}
                  onClick={() => set('employee_ids', form.employee_ids.includes(p.id) ? form.employee_ids.filter(x => x !== p.id) : [...form.employee_ids, p.id])}>{p.name}
            {limitNote(p) && <em className={`sd-limit ${p.shift_level === 'limit' || p.rest_ok_at ? 'bad' : 'warn'}`}>{limitNote(p)}</em>}</button>
        ))}{!sitePeople.length && <span className="tm">该仓库还没有分配员工</span>}</div>
        <div className="ab" style={{ gap: 10, marginTop: 10 }}>
          <label className="ab" style={{ gap: 6 }}><input type="checkbox" checked={form.self_pick} onChange={e => set('self_pick', e.target.checked)} />本仓已上班的工人可以自己领</label>
          <button className="mz-btn mz-btn-p" onClick={create}>创建任务</button>
        </div>
      </div>

      <div className="vz-switch" style={{ marginBottom: 10 }}>
        <button className={!showDone ? 'on' : ''} onClick={() => setShowDone(false)}>进行中</button>
        <button className={showDone ? 'on' : ''} onClick={() => setShowDone(true)}>已完成（近 14 天，可更正）</button>
      </div>
      <section className="mz-card" aria-label="按作业流程筛选" style={{marginBottom:14}}>
        <div className="ab" style={{flexWrap:'wrap',gap:8}}>
          <b>作业流程</b>
          {orderedStages.map(k => <button key={k} className={filters.stage === k ? 'mz-btn mz-btn-p' : 'mz-btn'}
            aria-pressed={filters.stage === k}
            onClick={() => setFilters({ ...filters, operation:'', stage:filters.stage === k ? '' : k })}>
            {k === 'unmapped' ? '未归类' : STAGES[k] || k} · {allJobs.filter(j => stageOf(j) === k).length}
          </button>)}
        </div>
        <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(min(150px,100%),1fr))',gap:10,margin:'12px 0'}}>
          {field('operation', '作业类型', [...new Set(allJobs.filter(j => !filters.stage || filters.stage === stageOf(j))
            .map(j => j.op_label).filter(Boolean))].map(k => [k,k]))}
          {field('source', '接单渠道', Object.entries(sourceText))}
          {field('mode', '派工模式', [['self','允许自领'],['assigned','指定派工']])}
          {field('alert', '风险提示', [['freight','物流提示'],['time','超时 / 停滞风险']])}
        </div>
        <button className="mz-btn mz-btn-s" onClick={() => setFilters(NO_FILTER)}>清空筛选</button>
        <span className="tm"> 显示 {jobs.length} / {allJobs.length} 条{allJobs.length === 300 ? '（仅筛选最近 300 条）' : ''} · 物流提示不影响派工</span>
      </section>

      {jobs.length > 0 && !showDone && <section className="vz-card" style={{ marginBottom: 14 }}>
        <h3>并联图 · 今天的人分在哪些任务上</h3>
        <div className="vz-note">左边是今天到岗的人，中间同时进行的任务（条 = 完成进度，红 = 超时，黄 = 有风险 / 停滞，虚线 = 没开工），右边是已完成。点任务跳到它的卡片。</div>
        <Parallel from={{ label: `到岗 ${sitePeople.filter(p => p.on_site).length} 人`, sub: wh }}
          to={{ label: `完成 ${jobs.filter(j => ['done', 'late'].includes(j.risk)).length}`, sub: `共 ${jobs.length} 个任务` }}
          branches={jobs.map(j => ({ key: j.id, label: j.title, sub: `${j.crew_working || 0} 人在做${j.planned_qty ? ` · ${Math.round((j.done_qty || 0) / j.planned_qty * 100)}%` : ''}`,
            progress: j.planned_qty ? (j.done_qty || 0) / j.planned_qty : (['done', 'late'].includes(j.risk) ? 1 : null),
            state: { overdue: 'bad', late: 'bad', risk: 'warn', stalled: 'warn', waiting: 'wait', done: 'done' }[j.risk] || '' }))}
          onPick={b => document.getElementById(`sd-job-${b.key}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' })} />
      </section>}

      <div className="sd-jobs">
        {jobs.map(j => (
          <div key={j.id} id={`sd-job-${j.id}`} className={`mz-card sd-job risk-${j.risk}`}>
            <div className="ab" style={{ justifyContent: 'space-between', gap: 8 }}>
              <div><b>{j.title}</b><div className="tm">{[sourceText[j.source], j.package_no, j.op_label, j.reference_no, j.client, j.job_no].filter(Boolean).join(' · ')}</div>
                {j.sop_revision && <div className="tm" title={`内容哈希 ${j.sop_revision.sha256 || '—'}`}>
                  {`SOP：${j.sop_revision.code || 'SOP'} · 第 ${j.sop_revision.no ?? '?'} 版 · ${j.sop_revision.matched === false ? '派工时冻结；HR 里对不上，只记了 WMS 的引用' : '派工时冻结'}`}</div>}
                {j.ingest_note && <div className="tm" style={{ color: 'var(--og)' }}>⚠ {j.ingest_note}</div>}</div>
              <span className={`mj-tag ${RISK[j.risk]?.[1] || ''}`}>{RISK[j.risk]?.[0] || j.status}</span>
            </div>
            <JobBars job={j} />
            <div className="sd-crew">
              {(j.members || []).map(m => (
                <span key={m.employee_id} className={`sd-member${m.working ? ' working' : ''}`} title={`${m.minutes} 分钟`}>
                  {m.name} · {m.minutes}′
                  <button onClick={() => window.confirm(`把 ${m.name} 从任务中移出？`) && call(`/api/v1/work-jobs/${j.id}/unassign/${m.employee_id}`)}><X size={12} /></button>
                </span>
              ))}
              <select className="mz-select sd-add" value="" onChange={e => e.target.value && call(`/api/v1/work-jobs/${j.id}/assign`, { employee_ids: [Number(e.target.value)] }, '已分配')}>
                <option value="">+ 加人</option>{sitePeople.filter(p => !(j.members || []).some(m => m.employee_id === p.id)).map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
              </select>
              <UserPlus size={14} className="tm" />
            </div>
            <div className="ab" style={{ gap: 6, marginTop: 8 }}>
              {!showDone && <>
              <button className="mz-btn mz-btn-s" onClick={() => crew(j, 'start')}>全组开工</button>
              <button className="mz-btn mz-btn-s" onClick={() => crew(j, 'pause')}>全组暂停</button>
              <button className="mz-btn mz-btn-s" onClick={() => crew(j, 'record')}>补录</button>
              <button className="mz-btn mz-btn-s" onClick={() => window.confirm('确认这个任务已完成？会给参与的工人生成作业记录') && call(`/api/v1/work-jobs/${j.id}/close`, {}, '任务已完结')}>完结</button>
              <button className="mz-btn mz-btn-s" onClick={() => { const r = window.prompt('取消原因'); if (r) call(`/api/v1/work-jobs/${j.id}/cancel`, { reason: r }, '已取消'); }}>取消</button>
              </>}
              <button className="mz-btn mz-btn-s" onClick={() => setFixJob(j)}>更正</button>
            </div>
          </div>
        ))}
        {!jobs.length && <div className="mz-empty">{allJobs.length ? '没有符合筛选条件的任务' : showDone ? '近 14 天没有完成的任务' : '该仓库没有进行中的任务'}</div>}
      </div>
      {showBadges && <BadgeCards token={token} warehouse={wh} onClose={() => setShowBadges(false)} />}
      {fixJob && <JobCorrection token={token} job={fixJob} onClose={() => setFixJob(null)} onDone={load} />}
    </div>
  );
}
