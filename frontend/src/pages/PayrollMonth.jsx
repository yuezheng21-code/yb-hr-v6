import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import ProcessGuide from '../components/ProcessGuide.jsx';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import DataModal from '../components/DataModal.jsx';

const F = '/api/v1/finance';
const eur = v => (v == null || v === '' ? '—' : `€${Number(v).toLocaleString('de-DE', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`);
const lastMonth = () => { const d = new Date(); d.setDate(0); return d.toISOString().slice(0, 7); };
const h = v => `${Number(v || 0).toLocaleString('de-DE', { maximumFractionDigits: 2 })} h`;

/** 工资月：每月固定一天一次出全部工资单。迟到的工时进下个月；固定月薪员工的工时进 Zeitkonto。 */
export default function PayrollMonth({ token, user }) {
  const toast = useToast();
  const [period, setPeriod] = useState(lastMonth());
  const [ov, setOv] = useState(null);
  const [tab, setTab] = useState('gate');
  const [busy, setBusy] = useState(false);
  const load = () => { setOv(null); api(`${F}/payroll/${period}/overview`, { token }).then(setOv).catch(e => toast(e.message, 'err')); };
  useEffect(load, [period]); // eslint-disable-line react-hooks/exhaustive-deps

  const run = async (path, ok, confirmText) => {
    if (confirmText && !window.confirm(confirmText)) return;
    setBusy(true);
    try {
      const r = await api(path, { method: 'POST', token, body: path.endsWith('generate') ? { period } : {} });
      toast(ok(r), 'ok');
      (r.notes || []).forEach(n => toast(n, 'err'));
      load();
    } catch (e) { toast(e.message, 'err'); } finally { setBusy(false); }
  };
  const closed = ov?.status === 'closed';
  const navigate = useNavigate();
  const missingOut = ov?.missing_clock_out || [];
  const missingHours = ov?.missing_hours_count || 0;   // 0.1b 工时缺失: quantity rows without hours, no floor until entered
  const issues = ov ? (ov.salary_missing?.length ? 1 : 0) + (ov.too_old_unpaid ? 1 : 0) + (missingOut.length ? 1 : 0) + (missingHours ? 1 : 0) : 0;
  const steps = ov ? [
    { label: '工时确认', sub: ov.not_yet_booked_this_month ? `本月在审 ${ov.not_yet_booked_this_month} 条` : '本月没有在审的', state: closed ? 'done' : ov.not_yet_booked_this_month ? 'cur' : 'done',
      help: '仓库和财务在「工时记录」里审批本月工时。不用等全部到齐：锁定后才确认的工时自动进下个月。', onClick: () => navigate('/timesheets') },
    { label: '截止日确认', sub: ov.quantity_unconfirmed ? `${ov.quantity_unconfirmed} 条计件 / 卸柜行待我方确认` : '没有待确认的数量',
      state: closed ? 'done' : ov.quantity_unconfirmed ? 'cur' : 'done',
      help: '工资只看工人和我们公司的确认，永远不等甲方。计件 / 卸柜行要有我方数量确认才全额发：现场负责人（驻仓经理、组长）做现场数量确认；财务不做现场确认，到工资截止日点「截止日确认」——来源完整的照发、标「事后复核」，来源不完整的（例如数量高于作业记录、金额高于柜记录分摊）列出缺什么，不全额发，也不丢。先发保底：数量还没确认的行这次先发保底（工时 × 合同保底时薪或当天最低工资），数量确认后超出部分在以后的工资里单独发；没有工时的行进「工时缺失」，补录后才发。做完再生成工资条。',
      onClick: () => setTab('gate') },
    { label: '生成工资条', sub: ov.payslips ? `${ov.payslips} 张` : '还没生成', state: ov.payslips ? 'done' : 'cur',
      help: '点「① 生成 / 重新生成工资条」。开放月可以反复生成，直到锁定。' },
    { label: '核对', sub: issues ? `${issues} 项要处理` : '没有异常', state: issues ? 'bad' : ov.payslips ? 'done' : 'todo',
      help: '处理下面的红色提示：固定月薪没填月薪的员工（在「薪资方式」补上）、超过补发期限的旧工时（在「工资闸门」看积压补发）、没有下班卡的班（请现场负责人更正，否则那天没有工时）、工时缺失的计件 / 卸柜行（在「工时」里点「更正工时」补录上下班时间才发保底，系统不估算）。没有下班卡、工时缺失都不挡锁定，但不补就发不了那部分工资。' },
    { label: '锁定本月', sub: closed ? `${ov.closed_by || ''}` : '', state: closed ? 'done' : ov.payslips && !issues ? 'cur' : 'todo',
      help: '点「② 锁定本月」。锁定后这些工时标记为已结算，固定月薪员工的 Zeitkonto 自动记账；要按月份顺序锁定。' },
    { label: '导出给税务师', state: closed ? (ov.issued ? 'done' : 'cur') : 'todo',
      help: '到「DATEV / 税务」页导出 LODAS 工资数据发给税务师（三家公司各自的 Mandant）。', onClick: () => navigate('/finance?tab=datev') },
    { label: '签发工资条', sub: ov.payslips ? `已签发 ${ov.issued} / ${ov.payslips}` : '', state: ov.payslips && ov.issued >= ov.payslips ? 'done' : closed ? 'cur' : 'todo',
      help: '税务师回传法定扣款后，在「工资条」页录入并签发；工人在手机端立刻看到。', onClick: () => navigate('/finance?tab=payslips') },
  ] : null;
  return (
    <div>
      {steps && <ProcessGuide title={`工资月 ${period}`} page="工资月" path="/finance?tab=payroll" token={token} steps={steps}
        facts={{ 工资条: ov.payslips, 已签发: ov.issued, 本次结算工时: ov.timesheets_in_run, 迟到工时: ov.late_from_earlier_months, 在审工时: ov.not_yet_booked_this_month, 固定月薪员工: ov.salaried_employees,
          待我方数量确认: ov.quantity_unconfirmed, 先发保底: ov.floor_parts, 超出部分: ov.excess_parts, 工时缺失: missingHours,
          工人有异议: ov.worker_disputed, 待事后复核: ov.cutoff_review_open, 没有下班卡的班: missingOut.length, 状态: closed ? '已锁定' : '开放' }}
        warnings={[ov.too_old_unpaid ? `有 ${ov.too_old_unpaid} 条超过 ${ov.carryover_months} 个月没结算的工时` : '', ov.salary_missing?.length ? `固定月薪未填月薪：${ov.salary_missing.map(e => e.name).join('、')}` : '',
          missingOut.length ? `有 ${missingOut.length} 个班没有下班卡，工时还没生成，请先更正` : '',
          missingHours ? `有 ${missingHours} 条计件 / 卸柜行工时缺失，保底发不了：请在「工时」里点「更正工时」补录` : '', !ov.previous_closed ? '上个月还没锁定' : ''].filter(Boolean)}
        note="每月固定一天出全部工资单，迟到的工时进下个月" />}
      <div className="mz-card">
        <div className="cb-actions">
          <span className="mz-muted">工资月</span>
          <input className="mz-input" type="month" value={period} onChange={e => setPeriod(e.target.value)} style={{ width: 160 }} />
          {ov && <span className={`mj-tag ${closed ? 'ok' : 'warn'}`}>{closed ? `已锁定 · ${ov.closed_by || ''}` : '开放中（可以反复生成）'}</span>}
          <span className="mz-grow" />
          {!closed && <button className="mz-btn" disabled={busy} onClick={() => run(`${F}/payslips/generate`, r => `已生成：新建 ${r.created}，更新 ${r.updated}${r.late_from_earlier_months ? `，含以前月份迟到工时 ${r.late_from_earlier_months} 条` : ''}${r.unverified_timesheets ? `；${r.unverified_timesheets} 条计件 / 卸柜行还没有我方数量确认，这次不全额发；可在本页做截止日确认` : ''}${r.floor_parts ? `；先发保底 ${r.floor_parts} 条 ${eur(r.floor_amount)}` : ''}${r.excess_parts ? `；超出部分 ${r.excess_parts} 条 ${eur(r.excess_amount)}` : ''}${r.missing_hours?.length ? `；工时缺失 ${r.missing_hours.length} 条，补录后才发保底` : ''}`)}>① 生成 / 重新生成工资条</button>}
          {!closed && <button className="mz-btn mz-btn-p" disabled={busy || !ov?.payslips} onClick={() => run(`${F}/payroll/${period}/close`, r => `已锁定：${r.payslips} 张工资条，${r.timesheets} 条工时，Zeitkonto ${r.zeitkonto_postings.length} 笔`,
            `锁定 ${period}？\n锁定后这个月的工资条不能再重新生成；之后才确认或更正的工时会自动进下个月，固定月薪员工的 Zeitkonto 同时记账。\n请在把数据交给税务师之前锁定。`
            + (missingOut.length ? `\n\n注意：有 ${missingOut.length} 个班没有下班卡，工时还没生成，请先更正；不更正也可以锁定，更正后的工时进下一个开放的工资月。` : ''))}>② 锁定本月</button>}
          {closed && user?.role === 'admin' && <button className="mz-btn" disabled={busy} onClick={() => run(`${F}/payroll/${period}/reopen`, () => '已解锁', '解锁？只能在工资条签发之前，且下个月还没锁定。')}>解锁</button>}
        </div>
        {!ov ? <Loading /> : <>
          <div className="mz-stats" style={{ margin: '14px 0' }}>
            <div className="mz-stat"><div className="mz-stat-v">{ov.payslips}</div><div className="mz-stat-l">工资条（已签发 {ov.issued}）</div></div>
            <div className="mz-stat"><div className="mz-stat-v">{ov.timesheets_in_run}</div><div className="mz-stat-l">本次结算的工时</div></div>
            <div className="mz-stat"><div className="mz-stat-v">{ov.late_from_earlier_months}</div><div className="mz-stat-l">其中以前月份迟到的</div></div>
            <div className="mz-stat"><div className="mz-stat-v">{ov.not_yet_booked_this_month}</div><div className="mz-stat-l">本月还在审批中的工时</div></div>
            <div className="mz-stat"><div className="mz-stat-v">{ov.salaried_employees}</div><div className="mz-stat-l">固定月薪员工</div></div>
            <div className="mz-stat"><div className="mz-stat-v">{ov.quantity_unconfirmed}</div><div className="mz-stat-l">计件 / 卸柜行待我方数量确认</div></div>
            <div className="mz-stat"><div className="mz-stat-v">{ov.floor_parts || 0}</div><div className="mz-stat-l">先发保底 {eur(ov.floor_amount || 0)}</div></div>
            <div className="mz-stat"><div className="mz-stat-v">{ov.excess_parts || 0}</div><div className="mz-stat-l">超出部分 {eur(ov.excess_amount || 0)}</div></div>
            <div className="mz-stat"><div className="mz-stat-v">{missingHours}</div><div className="mz-stat-l">工时缺失（保底发不了）</div></div>
            <div className="mz-stat"><div className="mz-stat-v">{ov.worker_disputed}</div><div className="mz-stat-l">工人有异议（按雇主记录照发）</div></div>
            <div className="mz-stat"><div className="mz-stat-v">{missingOut.length}</div><div className="mz-stat-l">没有下班卡的班</div></div>
          </div>
          <ul className="pm-checks">
            {!!ov.not_yet_booked_this_month && <li className="info">还有 {ov.not_yet_booked_this_month} 条本月工时在审批中——不用等：锁定后它们确认了会自动进下个月的工资（按小时计薪）或下个月的 Zeitkonto（固定月薪）。</li>}
            {!!missingOut.length && <li className="bad">有 {missingOut.length} 个班没有下班卡，工时还没生成，请先更正（现场负责人收到了「漏打下班卡」更正任务）。不挡锁定：更正后的工时进下一个开放的工资月。
              <div className="mz-muted" style={{ marginTop: 4 }}>{missingOut.slice(0, 30).map(r => `${r.name}（${r.emp_no || '—'}）${r.warehouse_code || ''} ${String(r.clock_in_at || '').replace('T', ' ')} 上班`).join('；')}{missingOut.length > 30 ? ` 等 ${missingOut.length} 个` : ''}</div></li>}
            {!!ov.unverified_timesheets && <li className="info">{ov.unverified_timesheets} 条计件 / 卸柜行还没有我方数量确认，这次不全额发；可在本页做截止日确认（下面「工资闸门」）。</li>}
            {!!ov.floor_parts && <li className="info">先发保底 {ov.floor_parts} 条，共 {eur(ov.floor_amount)}：数量还没确认的计件 / 卸柜行，这次先按工时 × 合同保底时薪或当天最低工资发；数量确认后，超出部分在以后的工资里单独发，计件低于保底也不扣回。</li>}
            {!!ov.excess_parts && <li className="info">超出部分 {ov.excess_parts} 条，共 {eur(ov.excess_amount)}：以前先发了保底、现在数量确认了的行，这次只发全额减去已发保底的部分（每行只发一次）。</li>}
            {!!missingHours && <li className="bad">工时缺失 {missingHours} 条：计件 / 卸柜行没有工时，保底发不了，系统也不估算。请现场负责人或 HR 到<a href="/timesheets" onClick={e => { e.preventDefault(); navigate('/timesheets'); }}>「工时」</a>里找到这一行，点「更正工时」填上下班时间和休息（写原因；件数和金额不变，本人可以提异议）。工资截止日前 5 天起每天自动提醒；「工资闸门」里可以马上提醒。</li>}
            {!!ov.floor_duplicates_count && <li className="info">同一份活只发一次保底：{ov.floor_duplicates_count} 条计件 / 卸柜行和别的行是同一份活（同一个柜录了两行，或时间和别的行重叠），这次不发保底，见「工资闸门」。重复的行请在「卸柜记录」或「工时」里核对。</li>}
            {!!ov.worker_disputed && <li className="info">{ov.worker_disputed} 条工时工人提了异议：按雇主记录照发，差额以后补发或更正，绝不从工资里扣（「工资闸门」里列出）。</li>}
            {!!ov.cutoff_review_open && <li className="info">{ov.cutoff_review_open} 条截止日确认还等事后复核（「工资闸门」）。</li>}
            {!!ov.too_old_unpaid && <li className="bad">有 {ov.too_old_unpaid} 条超过 {ov.carryover_months} 个月还没结算的工时，系统不会自动补发：请人工核对后处理（系统设置 payroll_carryover_months）。</li>}
            {!!ov.salary_missing.length && <li className="bad">这些员工设为固定月薪但没填月薪，不会出工资条：{ov.salary_missing.map(e => e.name).join('、')}——在下面「薪资方式」里补上。</li>}
            {!ov.previous_closed && <li className="info">上个月还没有在这里锁定。新流程开始的第一个月可以忽略；之后请按月顺序锁定。</li>}
            {closed && <li className="ok">本月已锁定：可以导出 DATEV（「DATEV / 税务」页）交给税务师；法定扣款回来后录入并签发工资条。</li>}
          </ul>
        </>}
      </div>
      <div className="tb" style={{ marginTop: 14 }}>
        <button className={`tbn ${tab === 'gate' ? 'on' : ''}`} onClick={() => setTab('gate')}>工资闸门{ov?.quantity_unconfirmed ? ` (${ov.quantity_unconfirmed})` : ''}</button>
        <button className={`tbn ${tab === 'zeitkonto' ? 'on' : ''}`} onClick={() => setTab('zeitkonto')}>Zeitkonto</button>
        <button className={`tbn ${tab === 'models' ? 'on' : ''}`} onClick={() => setTab('models')}>薪资方式</button>
      </div>
      {tab === 'gate' ? <PayGate token={token} period={period} closed={closed} reload={load} user={user} />
        : tab === 'zeitkonto' ? <Zeitkonto token={token} period={period} closed={closed} /> : <PayModels token={token} />}
    </div>
  );
}

const STYPE = { piece: '计件', container: '卸柜', hourly_kpi: '计时 + KPI', hourly: '计时' };
const rowLabel = r => `${r.ts_no} ${r.emp_name || ''}（${r.emp_no || '—'}）${r.work_date || ''}`;
// who may confirm a quantity on site (backend: pay_gate.SITE_QTY_ROLES); finance uses the cutoff confirmation instead
const SITE_QTY_ROLES = ['admin', 'wh', 'mgr', 'warehouse_manager', 'team_leader', 'regional_manager'];

/** 工资闸门（0.1）：工资 = 工人确认 + 我方确认，永远不等甲方。计件 / 卸柜行的我方数量确认（现场确认、截止日确认、事后复核）、
 * 工人有异议的行（按雇主记录照发）、一次性积压补发（先看清单，再确认补发）。 */
function PayGate({ token, period, closed, reload, user }) {
  const toast = useToast();
  const canSite = SITE_QTY_ROLES.includes(user?.role);
  const [g, setG] = useState(null);
  const [sel, setSel] = useState({});
  const [cut, setCut] = useState(null);
  const [backlog, setBacklog] = useState(null);
  const [busy, setBusy] = useState(false);
  const load = () => { setG(null); api(`${F}/payroll/${period}/pay-gate`, { token }).then(setG).catch(e => toast(e.message, 'err')); };
  useEffect(() => { load(); setSel({}); setCut(null); setBacklog(null); }, [period]); // eslint-disable-line react-hooks/exhaustive-deps
  const post = async (path, body) => {
    setBusy(true);
    try { return await api(path, { method: 'POST', token, body }); } finally { setBusy(false); }
  };
  const after = () => { load(); reload(); };
  const picked = Object.keys(sel).filter(k => sel[k]).map(Number);

  const siteConfirm = async () => {
    if (!picked.length) return;
    const office = user?.role === 'admin';
    const note = window.prompt(`现场数量确认 ${picked.length} 条：按现在的数量和金额记下，之后数量或金额改了要重新确认。自己的行不能自己确认（四眼）。`
      + (office ? '\n你不在现场：数量高于作业记录、金额高于柜记录分摊、或不在柜记录名单上的行不能由你确认；你的确认标「事后复核」。' : '')
      + '\n备注（可不填，例如「组长点数」）：', '');
    if (note === null) return;
    try {
      const r = await post(`${F}/payroll/quantity-confirm`, { timesheet_ids: picked, note: note || null });
      toast(`现场数量确认：${r.confirmed.length} 条`, 'ok');
      (r.skipped || []).forEach(s => toast(`${s.ts_no || `#${s.id}`}：${s.reason}`, 'err'));
      setSel({}); after();
    } catch (e) { toast(e.message, 'err'); }
  };
  const cutoff = async () => {
    if (!window.confirm(`工资截止日确认 ${period}？\n到月底还没有我方数量确认、但来源完整的计件 / 卸柜行：按记录照发，标「事后复核」。\n来源不完整的行（例如挂不上作业单、数量高于作业记录）列出缺什么，不发，也不丢。\n你自己的行不由你确认（四眼）。`)) return;
    try {
      const r = await post(`${F}/payroll/${period}/cutoff-confirm`, {});
      setCut(r);
      toast(`截止日确认 ${r.confirmed.length} 条（照发、事后复核）；来源不完整、这次不发 ${r.incomplete.length} 条`, r.incomplete.length ? 'err' : 'ok');
      after();
    } catch (e) { toast(e.message, 'err'); }
  };
  const review = async (r, result) => {
    let note = '';
    if (result === 'difference') {
      note = window.prompt(`${rowLabel(r)}：差多少、为什么？\n差额走更正：下个月补发或冲正，绝不从工资里直接扣。`, '');
      if (!note) return;
    }
    try {
      await post(`${F}/payroll/cutoff-confirmations/${r.confirmation_id}/review`, { result, note: note || null });
      toast(result === 'ok' ? `${r.ts_no}：数量对` : `${r.ts_no}：有差额，已记下，走更正`, 'ok');
      after();
    } catch (e) { toast(e.message, 'err'); }
  };
  const loadBacklog = () => api(`${F}/payroll/backlog?period=${period}`, { token }).then(setBacklog).catch(e => toast(e.message, 'err'));
  const release = async () => {
    if (!backlog) return;
    if (!window.confirm(`一次性积压补发进 ${period}？\n${backlog.rows} 条 / ${backlog.employees} 人 / ${eur(backlog.amount)}（税前），其中 ${backlog.outside_window} 条超出 ${backlog.carryover_months} 个月的补发窗口，只这一次放宽（记审计）。\n工资条上写「Nachzahlung MM/JJJJ」；这个月没发出去的会顺延到之后的工资月，直到发掉。\n每个受影响、有账号的工人收到站内消息。积压补发只能做一次，做了不能撤回。`)) return;
    try {
      const r = await post(`${F}/payroll/backlog/release`, { period });
      toast(`已补发进 ${period}：${r.rows} 条 / ${r.employees} 人 / ${eur(r.amount)}；已通知 ${r.notified} 人${r.not_notified.length ? `，没有账号要另行通知：${r.not_notified.join('、')}` : ''}${r.waiting?.length ? `；${r.waiting.length} 条计件行等我方数量确认后补发` : ''}${r.own_waiting?.length ? `（其中 ${r.own_waiting.length} 条是你自己的行，要由另一位财务或现场负责人确认：${r.own_waiting.map(x => x.ts_no).join('、')}）` : ''}`, 'ok');
      loadBacklog(); after();
    } catch (e) {
      toast(e.message, 'err');
      if (e.detail?.code === 'cutoff_confirm_first') loadBacklog();
    }
  };

  if (!g) return <Loading />;
  const pending = g.quantity_pending || [];
  // select-all takes only rows whose source is complete; an incomplete row is ticked one by one, on purpose
  const selectable = pending.filter(r => r.complete);
  const done = backlog?.release;
  return (
    <div>
      <div className="mz-card">
        <p className="mz-muted" style={{ marginTop: 0, lineHeight: 1.7 }}>{g.rule}</p>
        <div className="cb-actions">
          <b>现场数量确认 / 截止日确认</b>
          <span className="mz-muted">还缺我方数量确认的计件 / 卸柜行（到本月底，含以前月份）：{pending.length} 条，来源完整 {pending.filter(r => r.complete).length} 条</span>
          <span className="mz-grow" />
          {canSite && <button className="mz-btn" disabled={busy || closed || !picked.length} onClick={siteConfirm}
            title="驻仓经理 / 组长（Vorarbeiter）对选中的行确认数量">现场数量确认（{picked.length}）</button>}
          <button className="mz-btn mz-btn-p" disabled={busy || closed || !pending.length} onClick={cutoff}
            title="财务在工资截止日：来源完整的照发、标「事后复核」；来源不完整的列出来，不发也不丢">截止日确认</button>
        </div>
        {!canSite && <div className="mz-muted" style={{ margin: '6px 0' }}>现场数量确认由驻仓经理、组长（Vorarbeiter）做；财务用「截止日确认」，系统会先核对来源（作业记录、柜记录分摊）。</div>}
        {closed && <div className="mz-muted" style={{ margin: '6px 0' }}>本月已锁定：之后的确认在下一个开放的工资月做。</div>}
        {!pending.length ? <div className="mz-empty">没有缺我方数量确认的计件 / 卸柜行</div> : (
          <div className="mz-scroll"><table className="ws-t" style={{ width: '100%' }}>
            <thead><tr>{canSite && <th><input type="checkbox" title="全选只选来源完整的行" checked={selectable.length > 0 && selectable.every(r => sel[r.id])}
              onChange={e => setSel(e.target.checked ? Object.fromEntries(selectable.map(r => [r.id, true])) : {})} /></th>}
              <th>工时号</th><th>员工</th><th>日期</th><th>仓库</th><th>类型</th><th style={{ textAlign: 'right' }}>数量</th><th style={{ textAlign: 'right' }}>金额</th><th>来源</th></tr></thead>
            <tbody>{pending.map(r => <tr key={r.id}>
              {canSite && <td><input type="checkbox" checked={!!sel[r.id]} onChange={e => setSel(p => ({ ...p, [r.id]: e.target.checked }))} /></td>}
              <td>{r.ts_no}</td><td>{r.emp_name} <span className="mz-muted">{r.emp_no}</span></td><td>{r.work_date}</td><td>{r.warehouse_code}</td>
              <td>{STYPE[r.settlement_type] || r.settlement_type}{r.container_no ? ` · ${r.container_no}` : ''}</td>
              <td style={{ textAlign: 'right' }}>{r.settlement_type === 'container' ? '1 柜' : r.pieces}</td><td style={{ textAlign: 'right' }}>{eur(r.amount)}</td>
              <td>{r.complete ? <span className="mj-tag ok">来源完整，截止日可确认</span>
                : r.gaps.map((x, i) => <div key={i} className="mj-tag bad" style={{ whiteSpace: 'normal', marginBottom: 3 }}>{x}</div>)}
                {r.outside_window && <span className="mj-tag warn">超出补发窗口，看积压补发</span>}
                {r.floor_now && <span className="mj-tag">本月先发保底</span>}
                {r.missing_hours && <span className="mj-tag bad">工时缺失：保底发不了</span>}
                {r.floor_duplicate_of && <span className="mj-tag">与 {r.floor_duplicate_of} 是同一份活，保底只发一次</span>}</td>
            </tr>)}</tbody>
          </table></div>
        )}
        {cut && <ul className="pm-checks" style={{ marginTop: 10 }}>
          <li className="ok">截止日确认 {cut.confirmed.length} 条：照发，标「事后复核」{cut.confirmed.length ? `（${cut.confirmed.slice(0, 20).map(r => r.ts_no).join('、')}${cut.confirmed.length > 20 ? ' 等' : ''}）` : ''}。</li>
          {!!cut.incomplete.length && <li className="bad">来源不完整、这次不发 {cut.incomplete.length} 条（不丢，补齐后再确认）：
            {cut.incomplete.map(r => <div key={r.id}>{rowLabel(r)}：{r.gaps.join('；')}</div>)}</li>}
          {!!cut.own_rows?.length && <li className="info">你自己的行不由你确认（四眼），请另一位财务或现场负责人处理：{cut.own_rows.map(r => r.ts_no).join('、')}</li>}
        </ul>}
      </div>

      <FloorParts g={g} busy={busy} closed={closed} period={period} post={post} after={after} />

      <div className="mz-card" style={{ marginTop: 14 }}>
        <b>事后复核</b> <span className="mz-muted">截止日确认过、照发了的行：核对数量。差额走更正，下个月补发或冲正，绝不从工资里直接扣。</span>
        {!g.cutoff_review?.length ? <div className="mz-empty">没有等待复核的截止日确认</div> : (
          <div className="mz-scroll"><table className="ws-t" style={{ width: '100%', marginTop: 8 }}>
            <thead><tr><th>工时号</th><th>员工</th><th>日期</th><th>类型</th><th style={{ textAlign: 'right' }}>数量</th><th style={{ textAlign: 'right' }}>金额</th><th>截止日确认</th><th /></tr></thead>
            <tbody>{g.cutoff_review.map(r => <tr key={r.confirmation_id}>
              <td>{r.ts_no}</td><td>{r.emp_name} <span className="mz-muted">{r.emp_no}</span></td><td>{r.work_date}</td><td>{STYPE[r.settlement_type] || r.settlement_type}</td>
              <td style={{ textAlign: 'right' }}>{r.pieces}</td><td style={{ textAlign: 'right' }}>{eur(r.amount)}</td>
              <td className="mz-muted">{r.period} · {r.confirmed_by}{r.paid_period ? ` · 已在 ${r.paid_period} 发` : ''}</td>
              <td style={{ whiteSpace: 'nowrap' }}><button className="mz-btn mz-btn-s" disabled={busy} onClick={() => review(r, 'ok')}>数量对</button>{' '}
                <button className="mz-btn mz-btn-s" disabled={busy} onClick={() => review(r, 'difference')}>有差额</button></td>
            </tr>)}</tbody>
          </table></div>
        )}
      </div>

      <div className="mz-card" style={{ marginTop: 14 }}>
        <b>工人有异议</b> <span className="mz-muted">本月工资里工人提了异议的行：按雇主记录照发，不扣着；差额在以后的月份补发或更正，绝不从工资里扣。</span>
        {!g.worker_disputed?.length ? <div className="mz-empty">本月工资里没有工人异议</div> : (
          <div className="mz-scroll"><table className="ws-t" style={{ width: '100%', marginTop: 8 }}>
            <thead><tr><th>工时号</th><th>员工</th><th>日期</th><th style={{ textAlign: 'right' }}>工时</th><th style={{ textAlign: 'right' }}>数量</th><th style={{ textAlign: 'right' }}>照发金额</th><th>工人说</th></tr></thead>
            <tbody>{g.worker_disputed.map(r => <tr key={r.id}>
              <td>{r.ts_no}</td><td>{r.emp_name} <span className="mz-muted">{r.emp_no}</span></td><td>{r.work_date}</td>
              <td style={{ textAlign: 'right' }}>{h(r.hours)}</td><td style={{ textAlign: 'right' }}>{r.pieces}</td><td style={{ textAlign: 'right' }}>{eur(r.amount)}</td>
              <td>{r.comment || ''}{Object.keys(r.claimed || {}).length ? <span className="mz-muted">（{Object.entries(r.claimed).map(([k, v]) => `${k}: ${v}`).join('，')}）</span> : ''}</td>
            </tr>)}</tbody>
          </table></div>
        )}
      </div>

      <div className="mz-card" style={{ marginTop: 14 }}>
        <div className="cb-actions">
          <b>积压补发（一次性）</b>
          <span className="mz-muted">以前月份已入账、因为等甲方一直没发的工时，一次补发进 {period}（Nachzahlung）。先看清单，再补发。</span>
          <span className="mz-grow" />
          <button className="mz-btn" disabled={busy} onClick={loadBacklog}>{backlog ? '刷新清单' : '查看补发清单'}</button>
          {backlog && !done && <button className="mz-btn mz-btn-p" disabled={busy || closed || !backlog.rows || backlog.quantity_unconfirmed_complete > 0} onClick={release}
            title={backlog.quantity_unconfirmed_complete > 0 ? '还有来源完整、只差我方数量确认的旧计件行：先做截止日确认' : ''}>补发进 {period}</button>}
        </div>
        {backlog && <>
          {done ? <ul className="pm-checks" style={{ marginTop: 8 }}><li className="ok">积压补发已经做过：{done.period}，{done.rows} 条 / {done.employees} 人 / {eur(done.amount)}，{done.created_by}{done.created_at ? ` · ${done.created_at.slice(0, 10)}` : ''}；已通知 {done.notified} 人{done.not_notified?.length ? `，没有账号要另行通知：${done.not_notified.join('、')}` : ''}{done.waiting ? `；${done.waiting} 条计件行等我方数量确认后补发` : ''}。没发出去的行自动顺延到之后的工资月。</li></ul> : null}
          <div className="mz-stats" style={{ margin: '10px 0' }}>
            <div className="mz-stat"><div className="mz-stat-v">{backlog.rows}</div><div className="mz-stat-l">可补发的工时</div></div>
            <div className="mz-stat"><div className="mz-stat-v">{backlog.employees}</div><div className="mz-stat-l">员工</div></div>
            <div className="mz-stat"><div className="mz-stat-v">{eur(backlog.amount)}</div><div className="mz-stat-l">税前合计</div></div>
            <div className="mz-stat"><div className="mz-stat-v">{backlog.outside_window}</div><div className="mz-stat-l">超出 {backlog.carryover_months} 个月补发窗口</div></div>
          </div>
          {backlog.rows_before && <div className="mz-muted" style={{ marginBottom: 6 }}>只含 {backlog.rows_before} 之前的行：还没锁定的工资月里的行是那个月的正常工时，按正常流程发（迟到的作为 Nachberechnung 进下一个开放月），不算积压补发。</div>}
          {backlog.quantity_unconfirmed_complete > 0 && <ul className="pm-checks"><li className="bad">还有 {backlog.quantity_unconfirmed_complete} 条以前月份的计件 / 卸柜行来源完整、只差我方数量确认：先在上面做「截止日确认」，它们就一起补发；然后再补发。</li></ul>}
          {!backlog.groups.length ? <div className="mz-empty">没有需要补发的积压工时</div> : (
            <div className="mz-scroll"><table className="ws-t" style={{ width: '100%' }}>
              <thead><tr><th>员工</th><th>雇主公司</th><th style={{ textAlign: 'right' }}>条数</th><th style={{ textAlign: 'right' }}>工时</th><th style={{ textAlign: 'right' }}>金额</th><th>最早</th><th style={{ textAlign: 'right' }}>超出窗口</th></tr></thead>
              <tbody>{backlog.groups.map(x => <tr key={`${x.employee_id}-${x.entity_id}`}>
                <td>{x.emp_name} <span className="mz-muted">{x.emp_no}</span></td><td>{x.entity}</td><td style={{ textAlign: 'right' }}>{x.rows}</td>
                <td style={{ textAlign: 'right' }}>{h(x.hours)}</td><td style={{ textAlign: 'right' }}>{eur(x.amount)}</td><td>{x.earliest}</td><td style={{ textAlign: 'right' }}>{x.outside_window}</td>
              </tr>)}</tbody>
            </table></div>
          )}
          {!!backlog.quantity_unconfirmed?.length && <ul className="pm-checks" style={{ marginTop: 8 }}>
            <li className="info">还缺我方数量确认的旧计件 / 卸柜行 {backlog.quantity_unconfirmed.length} 条（不在这次的金额里）：来源完整的先做截止日确认；来源不完整的跟着补发等着，补齐、确认后在之后的工资里补发，不会作废。
              {backlog.quantity_unconfirmed.map(r => <div key={r.id}>{rowLabel(r)}：{r.own ? '你自己的行：不由你确认（四眼），不挡补发，跟着补发等另一位财务或现场负责人确认' : r.complete ? '来源完整，做截止日确认' : r.gaps.join('；')}</div>)}</li>
          </ul>}
        </>}
      </div>
    </div>
  );
}

/** 0.1b 先发保底：数量还没确认的计件 / 卸柜行这次先发保底（工时 × max(合同保底时薪, 当天最低工资)），数量确认后超出部分单独发；
 * 没有工时的行列为「工时缺失」，不估算，补录后才发。每行的保底和超出部分各只发一次（锁定时记进付款记录）。 */
function FloorParts({ g, busy, closed, period, post, after }) {
  const toast = useToast();
  const floor = g.floor_parts || [];
  const excess = g.excess_parts || [];
  const missing = g.missing_hours || [];
  const dupes = g.floor_duplicates || [];   // R3-M1: same work as another row, one floor
  const remind = async () => {
    try {
      const r = await post(`${F}/payroll/${period}/missing-hours/remind`, {});
      toast(r.sent ? `已提醒 ${r.sent} 人（现场负责人和 HR），${r.rows} 条工时缺失` : '今天已经提醒过了，或者没有工时缺失的行', r.sent ? 'ok' : 'err');
      after();
    } catch (e) { toast(e.message, 'err'); }
  };
  const sum = rows => eur(rows.reduce((s, r) => s + Number(r.amount || 0), 0));
  return (
    <div className="mz-card" style={{ marginTop: 14 }}>
      <b>先发保底 / 超出部分 / 工时缺失</b>
      <p className="mz-muted" style={{ margin: '6px 0', lineHeight: 1.7 }}>{g.floor_rule}</p>
      <div className="mz-stats" style={{ margin: '10px 0' }}>
        <div className="mz-stat"><div className="mz-stat-v">{floor.length}</div><div className="mz-stat-l">本月先发保底 {sum(floor)}</div></div>
        <div className="mz-stat"><div className="mz-stat-v">{excess.length}</div><div className="mz-stat-l">本月发超出部分 {sum(excess)}</div></div>
        <div className="mz-stat"><div className="mz-stat-v">{missing.length}</div><div className="mz-stat-l">工时缺失（不估算、不发）</div></div>
      </div>
      {!!floor.length && <div className="mz-scroll"><table className="ws-t" style={{ width: '100%' }}>
        <thead><tr><th colSpan={8}>先发保底（数量还没确认，按工时发）</th></tr>
          <tr><th>工时号</th><th>员工</th><th>日期</th><th>仓库</th><th style={{ textAlign: 'right' }}>工时</th><th style={{ textAlign: 'right' }}>保底时薪</th><th style={{ textAlign: 'right' }}>保底</th><th style={{ textAlign: 'right' }}>全额（确认后）</th></tr></thead>
        <tbody>{floor.map(r => <tr key={`f${r.id}`}>
          <td>{r.ts_no}</td><td>{r.emp_name} <span className="mz-muted">{r.emp_no}</span></td><td>{r.work_date}</td><td>{r.warehouse_code}</td>
          <td style={{ textAlign: 'right' }}>{h(r.hours)}{r.overlap ? <div className="mz-muted">{r.overlap}</div> : ''}</td>
          <td style={{ textAlign: 'right' }}>{eur(r.rate)}{r.guaranteed ? <span className="mz-muted">（合同保底）</span> : <span className="mz-muted">（最低工资）</span>}</td>
          <td style={{ textAlign: 'right' }}>{eur(r.amount)}</td><td style={{ textAlign: 'right' }}>{eur(r.full)}</td>
        </tr>)}</tbody>
      </table></div>}
      {!!excess.length && <div className="mz-scroll" style={{ marginTop: 10 }}><table className="ws-t" style={{ width: '100%' }}>
        <thead><tr><th colSpan={7}>超出部分（数量确认了，减去已发的保底）</th></tr>
          <tr><th>工时号</th><th>员工</th><th>日期</th><th>仓库</th><th style={{ textAlign: 'right' }}>全额</th><th style={{ textAlign: 'right' }}>已发保底</th><th style={{ textAlign: 'right' }}>这次发</th></tr></thead>
        <tbody>{excess.map(r => <tr key={`x${r.id}`}>
          <td>{r.ts_no}</td><td>{r.emp_name} <span className="mz-muted">{r.emp_no}</span></td><td>{r.work_date}</td><td>{r.warehouse_code}</td>
          <td style={{ textAlign: 'right' }}>{eur(r.full)}</td><td style={{ textAlign: 'right' }}>{eur(r.floor_paid)}{r.floor_period ? <span className="mz-muted">（{r.floor_period}）</span> : ''}</td>
          <td style={{ textAlign: 'right' }}>{eur(r.amount)}{Number(r.amount) === 0 ? <span className="mz-muted">（计件低于保底，不扣回）</span> : ''}</td>
        </tr>)}</tbody>
      </table></div>}
      {!!dupes.length && <div className="mz-scroll" style={{ marginTop: 10 }}><table className="ws-t" style={{ width: '100%' }}>
        <thead><tr><th colSpan={6}>同一份活只发一次保底（这些行这次不发保底）</th></tr>
          <tr><th>工时号</th><th>员工</th><th>日期</th><th>仓库</th><th>类型</th><th>原因</th></tr></thead>
        <tbody>{dupes.map(r => <tr key={`d${r.id}`}>
          <td>{r.ts_no}</td><td>{r.emp_name} <span className="mz-muted">{r.emp_no}</span></td><td>{r.work_date}</td><td>{r.warehouse_code}</td>
          <td>{STYPE[r.settlement_type] || r.settlement_type}{r.container_no ? ` · ${r.container_no}` : ''}</td><td>{r.reason}</td>
        </tr>)}</tbody>
      </table></div>}
      <div className="cb-actions" style={{ marginTop: 10 }}>
        <b>工时缺失</b>
        <span className="mz-muted">计件 / 卸柜行没有工时：保底发不了，系统不估算。工资截止日（工资月最后一天）前 {g.remind_days || 5} 天起，每天自动提醒现场负责人和 HR。补录：{g.correct_hours_action || '在「工时」里找到这一行，点「更正工时」'}。</span>
        <a className="mz-btn" href="/timesheets">去「工时」更正</a>
        <span className="mz-grow" />
        <button className="mz-btn" disabled={busy || closed || !missing.length} onClick={remind}>现在提醒现场和 HR</button>
      </div>
      {!missing.length ? <div className="mz-empty">没有工时缺失的计件 / 卸柜行</div> : (
        <div className="mz-scroll"><table className="ws-t" style={{ width: '100%' }}>
          <thead><tr><th>工时号</th><th>员工</th><th>日期</th><th>仓库</th><th>类型</th><th style={{ textAlign: 'right' }}>数量</th><th style={{ textAlign: 'right' }}>金额（确认后）</th></tr></thead>
          <tbody>{missing.map(r => <tr key={`m${r.id}`}>
            <td>{r.ts_no}</td><td>{r.emp_name} <span className="mz-muted">{r.emp_no}</span></td><td>{r.work_date}</td><td>{r.warehouse_code}</td>
            <td>{STYPE[r.settlement_type] || r.settlement_type}{r.container_no ? ` · ${r.container_no}` : ''}</td>
            <td style={{ textAlign: 'right' }}>{r.settlement_type === 'container' ? '1 柜' : r.pieces}</td><td style={{ textAlign: 'right' }}>{eur(r.amount)}</td>
          </tr>)}</tbody>
        </table></div>
      )}
    </div>
  );
}

function Zeitkonto({ token, period, closed }) {
  const toast = useToast();
  const [rows, setRows] = useState(null);
  const [show, setShow] = useState(null);
  useEffect(() => { setRows(null); api(`${F}/zeitkonto/${period}`, { token }).then(setRows).catch(e => toast(e.message, 'err')); }, [period]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!rows) return <Loading />;
  return (
    <div className="mz-card">
      <p className="mz-muted" style={{ marginTop: 0, lineHeight: 1.7 }}>
        固定月薪员工：记入 = 实际工时 + 带薪假/病假抵扣 − 应工作时数。{closed ? '本月已记账。' : '锁定前是预估，锁定时正式记账。'}
        以前月份迟到的工时在下次锁定时按差额补记（Nachtrag）。MiLoG 要求：每月记入不超过合同工时的 50 %，加班小时 12 个月内结清。
      </p>
      {!rows.length ? <div className="mz-empty">没有固定月薪员工（在「薪资方式」里设置）</div> : (
        <table className="ws-t" style={{ width: '100%' }}>
          <thead><tr><th>员工</th><th style={{ textAlign: 'right' }}>应工作</th><th style={{ textAlign: 'right' }}>假期抵扣</th><th style={{ textAlign: 'right' }}>实际</th>
            <th style={{ textAlign: 'right' }}>本月记入</th><th style={{ textAlign: 'right' }}>余额</th><th>提醒</th><th /></tr></thead>
          <tbody>{rows.map(r => <tr key={r.employee_id}>
            <td>{r.name} <span className="mz-muted">{r.emp_no}</span></td>
            <td style={{ textAlign: 'right' }}>{h(r.soll)}</td><td style={{ textAlign: 'right' }}>{h(r.absence_credit)}</td><td style={{ textAlign: 'right' }}>{h(r.ist)}</td>
            <td style={{ textAlign: 'right', color: r.delta < 0 ? 'var(--rd)' : 'var(--gn)' }}>{r.delta > 0 ? '+' : ''}{h(r.delta)}{!r.posted && <span className="mz-muted">（预估）</span>}</td>
            <td style={{ textAlign: 'right', fontWeight: 600 }}>{h(r.balance)}</td>
            <td>{r.warnings.map((w, i) => <div key={i} className="mj-tag bad" style={{ whiteSpace: 'normal', marginBottom: 3 }}>{w}</div>)}</td>
            <td><button className="mz-btn mz-btn-s" onClick={() => setShow(r)}>对账单</button></td>
          </tr>)}</tbody>
        </table>
      )}
      {show && <DataModal token={token} title={`Zeitkonto 对账单 · ${show.name}`} path={`${F}/zeitkonto/${show.employee_id}/statement`}
        labels={{ date: '日期', type: '类型', hours: '小时', reason: '说明', balance: '余额' }} onClose={() => setShow(null)} />}
    </div>
  );
}

// same rule as PUT /pay-models (finance._pay_model_employer_lock): any employment contract, also a draft, future or ended one
const EMPLOYER_LOCK = {
  contract: '雇主公司跟着劳动合同走：换公司请在人事档案签一份新的劳动合同（选新的雇主公司）',
  role: '这位员工的劳动合同还没写雇主公司：第一次记录会写进劳动合同，请人事 / 管理员设置',
};

function PayModels({ token }) {
  const toast = useToast();
  const [rows, setRows] = useState(null);
  const [edit, setEdit] = useState({});
  const [entities, setEntities] = useState([]);
  const load = () => api(`${F}/pay-models`, { token }).then(setRows).catch(e => toast(e.message, 'err'));
  useEffect(() => { load(); api('/api/v1/group/entities', { token }).then(setEntities).catch(() => {}); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const save = async r => {
    const v = { ...r, ...edit[r.id] };
    try {
      await api(`${F}/pay-models/${r.id}`, { method: 'PUT', token, body: { pay_type: v.pay_type, monthly_salary: v.monthly_salary ? Number(v.monthly_salary) : null,
        weekly_hours: Number(v.weekly_hours) || 40, workdays_per_week: Number(v.workdays_per_week) || 5, entity_id: v.entity_id ? Number(v.entity_id) : null } });
      toast(`${r.name} 已保存`, 'ok'); setEdit(p => ({ ...p, [r.id]: undefined })); load();
    } catch (e) { toast(e.message, 'err'); }
  };
  if (!rows) return <Loading />;
  const set = (id, k, x) => setEdit(p => ({ ...p, [id]: { ...(p[id] || {}), [k]: x } }));
  return (
    <div className="mz-card">
      <p className="mz-muted" style={{ marginTop: 0, lineHeight: 1.7 }}>
        按小时计薪：工资 = 已确认工时 × 时薪（派遣、计时工）。固定月薪：每月固定工资，工时只进 Zeitkonto；夜班/周日/节假日补贴、计件、KPI 下个月另发。
        改了以后从下一次生成工资条起生效；DATEV 里的月薪请税务师同步改（固定工资在 DATEV 人员主数据里）。
        {entities.length > 0 && ' 雇主公司跟着劳动合同走：有劳动合同的员工换公司，要在「人事档案 › 签订合同」签一份新合同并选新的雇主公司（新的劳动关系），那天之前的工资照旧归原公司；这里只能给还没有合同的老员工设置。'}
      </p>
      <div className="mz-scroll"><table className="ws-t" style={{ width: '100%' }}>
        <thead><tr><th>员工</th>{entities.length > 0 && <th>雇主公司</th>}<th>薪资方式</th><th>月薪 €</th><th>周工时</th><th>每周工作日</th><th>时薪</th><th /></tr></thead>
        <tbody>{rows.map(r => { const v = { ...r, ...(edit[r.id] || {}) }; return (
          <tr key={r.id}>
            <td>{r.name} <span className="mz-muted">{r.emp_no}</span></td>
            {entities.length > 0 && <td><select className="mz-select" value={v.entity_id || ''} onChange={e => set(r.id, 'entity_id', e.target.value)}
              disabled={!!r.employer_lock} title={EMPLOYER_LOCK[r.employer_lock] || ''}>
              <option value="">未设置</option>{entities.filter(e => e.status === 'active' || e.id === r.entity_id).map(e => <option key={e.id} value={e.id}>{e.short_name || e.name}</option>)}</select>
              {!!r.employer_lock && <span className="mz-muted"> 合同</span>}</td>}
            <td><select className="mz-select" value={v.pay_type} onChange={e => set(r.id, 'pay_type', e.target.value)}><option value="hourly">按小时</option><option value="salary">固定月薪</option></select></td>
            <td><input className="mz-input" style={{ width: 100 }} disabled={v.pay_type !== 'salary'} value={v.monthly_salary ?? ''} onChange={e => set(r.id, 'monthly_salary', e.target.value)} /></td>
            <td><input className="mz-input" style={{ width: 70 }} disabled={r.from_contract} title={r.from_contract ? '来自劳动合同，在人事档案的合同里修改' : ''} value={v.weekly_hours} onChange={e => set(r.id, 'weekly_hours', e.target.value)} /></td>
            <td><input className="mz-input" style={{ width: 60 }} disabled={r.from_contract} value={v.workdays_per_week} onChange={e => set(r.id, 'workdays_per_week', e.target.value)} />{r.from_contract && <span className="mz-muted"> 合同</span>}</td>
            <td className="mz-muted">{eur(r.hourly_rate)}</td>
            <td>{edit[r.id] && <button className="mz-btn mz-btn-s mz-btn-p" onClick={() => save(r)}>保存</button>}</td>
          </tr>); })}</tbody>
      </table></div>
    </div>
  );
}
