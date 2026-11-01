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
  const [tab, setTab] = useState('zeitkonto');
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
  const issues = ov ? (ov.salary_missing?.length ? 1 : 0) + (ov.too_old_unpaid ? 1 : 0) : 0;
  const steps = ov ? [
    { label: '工时确认', sub: ov.not_yet_booked_this_month ? `本月在审 ${ov.not_yet_booked_this_month} 条` : '本月没有在审的', state: closed ? 'done' : ov.not_yet_booked_this_month ? 'cur' : 'done',
      help: '仓库和财务在「工时记录」里审批本月工时。不用等全部到齐：锁定后才确认的工时自动进下个月。', onClick: () => navigate('/timesheets') },
    { label: '生成工资条', sub: ov.payslips ? `${ov.payslips} 张` : '还没生成', state: ov.payslips ? 'done' : 'cur',
      help: '点「① 生成 / 重新生成工资条」。开放月可以反复生成，直到锁定。' },
    { label: '核对', sub: issues ? `${issues} 项要处理` : '没有异常', state: issues ? 'bad' : ov.payslips ? 'done' : 'todo',
      help: '处理下面的红色提示：固定月薪没填月薪的员工（在「薪资方式」补上）、超过补发期限的旧工时（人工核对）。处理完再锁定。' },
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
        facts={{ 工资条: ov.payslips, 已签发: ov.issued, 本次结算工时: ov.timesheets_in_run, 迟到工时: ov.late_from_earlier_months, 在审工时: ov.not_yet_booked_this_month, 固定月薪员工: ov.salaried_employees, 状态: closed ? '已锁定' : '开放' }}
        warnings={[ov.too_old_unpaid ? `有 ${ov.too_old_unpaid} 条超过 ${ov.carryover_months} 个月没结算的工时` : '', ov.salary_missing?.length ? `固定月薪未填月薪：${ov.salary_missing.map(e => e.name).join('、')}` : '', !ov.previous_closed ? '上个月还没锁定' : ''].filter(Boolean)}
        note="每月固定一天出全部工资单，迟到的工时进下个月" />}
      <div className="mz-card">
        <div className="cb-actions">
          <span className="mz-muted">工资月</span>
          <input className="mz-input" type="month" value={period} onChange={e => setPeriod(e.target.value)} style={{ width: 160 }} />
          {ov && <span className={`mj-tag ${closed ? 'ok' : 'warn'}`}>{closed ? `已锁定 · ${ov.closed_by || ''}` : '开放中（可以反复生成）'}</span>}
          <span className="mz-grow" />
          {!closed && <button className="mz-btn" disabled={busy} onClick={() => run(`${F}/payslips/generate`, r => `已生成：新建 ${r.created}，更新 ${r.updated}${r.late_from_earlier_months ? `，含以前月份迟到工时 ${r.late_from_earlier_months} 条` : ''}`)}>① 生成 / 重新生成工资条</button>}
          {!closed && <button className="mz-btn mz-btn-p" disabled={busy || !ov?.payslips} onClick={() => run(`${F}/payroll/${period}/close`, r => `已锁定：${r.payslips} 张工资条，${r.timesheets} 条工时，Zeitkonto ${r.zeitkonto_postings.length} 笔`,
            `锁定 ${period}？\n锁定后这个月的工资条不能再重新生成；之后才确认或更正的工时会自动进下个月，固定月薪员工的 Zeitkonto 同时记账。\n请在把数据交给税务师之前锁定。`)}>② 锁定本月</button>}
          {closed && user?.role === 'admin' && <button className="mz-btn" disabled={busy} onClick={() => run(`${F}/payroll/${period}/reopen`, () => '已解锁', '解锁？只能在工资条签发之前，且下个月还没锁定。')}>解锁</button>}
        </div>
        {!ov ? <Loading /> : <>
          <div className="mz-stats" style={{ margin: '14px 0' }}>
            <div className="mz-stat"><div className="mz-stat-v">{ov.payslips}</div><div className="mz-stat-l">工资条（已签发 {ov.issued}）</div></div>
            <div className="mz-stat"><div className="mz-stat-v">{ov.timesheets_in_run}</div><div className="mz-stat-l">本次结算的工时</div></div>
            <div className="mz-stat"><div className="mz-stat-v">{ov.late_from_earlier_months}</div><div className="mz-stat-l">其中以前月份迟到的</div></div>
            <div className="mz-stat"><div className="mz-stat-v">{ov.not_yet_booked_this_month}</div><div className="mz-stat-l">本月还在审批中的工时</div></div>
            <div className="mz-stat"><div className="mz-stat-v">{ov.salaried_employees}</div><div className="mz-stat-l">固定月薪员工</div></div>
          </div>
          <ul className="pm-checks">
            {!!ov.not_yet_booked_this_month && <li className="info">还有 {ov.not_yet_booked_this_month} 条本月工时在审批中——不用等：锁定后它们确认了会自动进下个月的工资（按小时计薪）或下个月的 Zeitkonto（固定月薪）。</li>}
            {!!ov.unverified_timesheets && <li className="info">{ov.unverified_timesheets} 条已入账工时还没完成三方核验，这次不结算，核验后自动进下个月。</li>}
            {!!ov.too_old_unpaid && <li className="bad">有 {ov.too_old_unpaid} 条超过 {ov.carryover_months} 个月还没结算的工时，系统不会自动补发：请人工核对后处理（系统设置 payroll_carryover_months）。</li>}
            {!!ov.salary_missing.length && <li className="bad">这些员工设为固定月薪但没填月薪，不会出工资条：{ov.salary_missing.map(e => e.name).join('、')}——在下面「薪资方式」里补上。</li>}
            {!ov.previous_closed && <li className="info">上个月还没有在这里锁定。新流程开始的第一个月可以忽略；之后请按月顺序锁定。</li>}
            {closed && <li className="ok">本月已锁定：可以导出 DATEV（「DATEV / 税务」页）交给税务师；法定扣款回来后录入并签发工资条。</li>}
          </ul>
        </>}
      </div>
      <div className="tb" style={{ marginTop: 14 }}>
        <button className={`tbn ${tab === 'zeitkonto' ? 'on' : ''}`} onClick={() => setTab('zeitkonto')}>Zeitkonto</button>
        <button className={`tbn ${tab === 'models' ? 'on' : ''}`} onClick={() => setTab('models')}>薪资方式</button>
      </div>
      {tab === 'zeitkonto' ? <Zeitkonto token={token} period={period} closed={closed} /> : <PayModels token={token} />}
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
