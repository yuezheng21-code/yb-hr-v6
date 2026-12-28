import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import { useToast } from '../context/ToastContext.jsx';
import { hasPermission } from '../services/permissions.js';
import { downloadUrl } from '../components/ListTools.jsx';
import StaffChangeCenter from '../components/StaffChangeCenter.jsx';

const H = '/api/v1/hr';
const P = '/api/v1/personnel';
const today = () => new Date().toISOString().slice(0, 10);
const money = (v) => v == null ? '—' : '€' + Number(v).toFixed(2);
const number = (v, digits = 1) => v == null ? '—' : Number(v).toFixed(digits);
const leaveTypeLabel = (v) => ({ urlaub: '年假', krank: '病假', kind_krank: '儿童病假', unbezahlt: '无薪假', sonderurlaub: '特别假', elternzeit: '育儿假', sonstiges: '其他' }[v] || v || '—');
const statusLabel = (v) => ({
  valid: '有效', expired: '已过期', missing: '缺少记录', not_recorded: '未记录 / 待核对', review: '待核验', not_required: '无需许可', not_allowed: '不允许工作',
  no_contract: '无有效合同', incomplete_timesheets: '工时待补', review_below_contract: '低于合同工时',
  leave_in_week: '本周休假', ok: '正常',
}[v] || v || '—');

// 安全用品发放记录的状态 (hr_management.update_ppe_issue)
const PPE_STATUS = { issued: '已发放', returned: '已归还', damaged: '已损坏', lost: '已丢失', replaced: '已更换' };

// onboarding tasks whose "not applicable" needs a reason (services/hr_management.ENTRY_STEPS)
const NOTE_TASKS = ['work_authorization', 'sofortmeldung', 'id_notice', 'aueg_leaflet', 'faire_integration'];

export default function HRManagement({ token, user }) {
  const navigate = useNavigate();
  const toast = useToast();
  const [tab, setTab] = useState(hasPermission(user, 'hr.roster.read') ? 'roster' : 'overview');
  const [year, setYear] = useState(new Date().getFullYear());
  const [busy, setBusy] = useState(true);
  const [overview, setOverview] = useState(null);
  const [roster, setRoster] = useState([]);
  const [grades, setGrades] = useState([]);
  const [structures, setStructures] = useState([]);
  const [vacations, setVacations] = useState([]);
  const [leaveApprovals, setLeaveApprovals] = useState([]);
  const [zeitkonto, setZeitkonto] = useState([]);
  const [timeEntries, setTimeEntries] = useState([]);
  const [auegEpisodes, setAuegEpisodes] = useState([]);
  const [auegRules, setAuegRules] = useState([]);
  const [minimumWages, setMinimumWages] = useState([]);
  const [accessLogs, setAccessLogs] = useState([]);
  const [archive, setArchive] = useState([]);
  const [feedDepartment, setFeedDepartment] = useState('');
  const [feed, setFeed] = useState(null);
  const [selectedEmployee, setSelectedEmployee] = useState(null);
  const [employeeDocs, setEmployeeDocs] = useState([]);
  const [showArchive, setShowArchive] = useState(false);
  const [modal, setModal] = useState('');
  const [saving, setSaving] = useState(false);
  const [gradeForm, setGradeForm] = useState({ code: '', title: '', career_track: '物流现场', level: 1, competencies: '', hourly_min: '', hourly_max: '', notes: '' });
  const [structureForm, setStructureForm] = useState({ code: '', name: '', grade_code: '', employment_type: 'hourly', base_hourly_rate: '', effective_from: today(), tariff_reference: '', components_json: '[]', notes: '' });
  const [vacationForm, setVacationForm] = useState({ employee_id: '', year: new Date().getFullYear(), days_delta: '', reason: '', adjustment_type: 'correction' });
  const [timeForm, setTimeForm] = useState({ employee_id: '', entry_date: today(), entry_type: 'adjustment', hours_delta: '', reason: '' });
  const [trainingForm, setTrainingForm] = useState({ employee_id: '', title: '', category: 'onboarding', completed_on: today(), valid_until: '', trainer: '', result: 'completed' });
  const [auegForm, setAuegForm] = useState({ customer_contract_id: '', max_assignment_months: 18, equal_pay_months: 9, extended_equal_pay_months: '', tariff_reference: '', reviewed_on: '', notes: '' });
  const [wageForm, setWageForm] = useState({ scope: 'DE_GENERAL', applies_to: 'all', hourly_rate: '', effective_from: today(), effective_until: '', source_url: '', verified_on: today(), notes: '' });

  const canRoster = hasPermission(user, 'hr.roster.read');
  const canHR = ['admin', 'hr'].includes(user?.role);
  const canSetup = hasPermission(user, 'hr.setup.write');
  const canVacation = hasPermission(user, 'hr.vacation.read');
  const canAdjustVacation = hasPermission(user, 'hr.vacation.write');
  const canApproveLeave = hasPermission(user, 'personnel.approve');
  const canTime = hasPermission(user, 'hr.time.read');
  const canAdjustTime = hasPermission(user, 'hr.time.write');
  const canApproveTime = hasPermission(user, 'hr.time.approve');
  const canComp = hasPermission(user, 'hr.compensation.read');
  const canOpsFeed = hasPermission(user, 'hr.feed.operations.read');
  const canFinanceFeed = hasPermission(user, 'hr.feed.finance.read');
  const canAueg = hasPermission(user, 'hr.aueg.read');
  const canEditAueg = hasPermission(user, 'hr.aueg.write');
  const canMinimum = hasPermission(user, 'hr.minimum_wage.read');
  const canEditMinimum = hasPermission(user, 'hr.minimum_wage.write');

  const load = useCallback(async () => {
    setBusy(true);
    const requests = [];
    if (hasPermission(user, 'hr.management.read')) requests.push(api(H + '/overview', { token }).then(setOverview).catch(() => {}));
    if (canRoster) requests.push(api(H + '/roster?status=active&year=' + year, { token }).then(setRoster).catch(() => setRoster([])));
    if (canSetup || canComp) requests.push(api(H + '/position-grades', { token }).then(setGrades).catch(() => setGrades([])));
    if (canComp) requests.push(api(H + '/compensation-structures', { token }).then(setStructures).catch(() => setStructures([])));
    if (canVacation) requests.push(api(H + '/vacation-balances?year=' + year, { token }).then(setVacations).catch(() => setVacations([])));
    if (canApproveLeave) requests.push(api(P + '/approvals?status=pending', { token }).then(rows => setLeaveApprovals(rows.filter(row => row.approval_type === 'leave'))).catch(() => setLeaveApprovals([])));
    if (canTime) {
      requests.push(api('/api/v1/timesheets/zeitkonto-summary?year=' + year, { token }).then(setZeitkonto).catch(() => setZeitkonto([])));
      requests.push(api(H + '/time-account-entries', { token }).then(setTimeEntries).catch(() => setTimeEntries([])));
    }
    if (canAueg) {
      requests.push(api(H + '/compliance/aueg', { token }).then(setAuegEpisodes).catch(() => setAuegEpisodes([])));
      requests.push(api(H + '/compliance/aueg-rules', { token }).then(setAuegRules).catch(() => setAuegRules([])));
    }
    if (canMinimum) requests.push(api(H + '/minimum-wages', { token }).then(setMinimumWages).catch(() => setMinimumWages([])));
    if (canHR) {
      requests.push(api(H + '/documents/archive', { token }).then(setArchive).catch(() => setArchive([])));
      requests.push(api(H + '/access-logs', { token }).then(setAccessLogs).catch(() => setAccessLogs([])));
    }
    await Promise.all(requests);
    setBusy(false);
  }, [token, user, year, canRoster, canSetup, canComp, canVacation, canApproveLeave, canTime, canAueg, canMinimum, canHR]);

  useEffect(() => { load(); }, [load]);

  const tabs = useMemo(() => [
    { id: 'overview', label: '总览', show: hasPermission(user, 'hr.management.read') },
    { id: 'roster', label: '花名册', show: canRoster },
    { id: 'lifecycle', label: '入职与培训', show: hasPermission(user, 'hr.onboarding.read') || hasPermission(user, 'hr.training.read') },
    { id: 'leave_time', label: '假期与 Zeitkonto', show: canVacation || canTime },
    { id: 'pay', label: '职级与薪酬', show: canComp || canSetup },
    { id: 'compliance', label: 'AÜG / 合规', show: canAueg || canMinimum },
    { id: 'feeds', label: '部门读取与档案', show: canOpsFeed || canFinanceFeed || canHR },
    { id: 'staff_changes', label: '运营调动确认', show: canHR },
  ].filter(x => x.show), [user, canRoster, canVacation, canTime, canComp, canSetup, canAueg, canMinimum, canOpsFeed, canFinanceFeed, canHR]);

  const openEmployee = (person) => { setSelectedEmployee(person); setTab('lifecycle'); };
  const loadDocs = async (person, department) => {
    try {
      const rows = await api(H + '/employees/' + person.id + '/documents?department=' + department, { token });
      setSelectedEmployee(person);
      setEmployeeDocs(rows);
      setFeedDepartment(department);
    } catch (e) { toast(e.message, 'err'); }
  };
  const loadFeed = async (department) => {
    setFeedDepartment(department);
    try { setFeed(await api(H + '/feeds/' + department, { token })); }
    catch (e) { setFeed(null); toast(e.message, 'err'); }
  };
  const submit = async (url, body, close = true) => {
    setSaving(true);
    try {
      await api(url, { method: 'POST', body, token });
      toast('已保存', 'ok');
      if (close) setModal('');
      await load();
    } catch (e) { toast(e.message, 'err'); }
    finally { setSaving(false); }
  };
  const decideTime = async (entry, status) => {
    try {
      await api(H + '/time-account-entries/' + entry.id + '/decision', { method: 'POST', body: { status }, token });
      toast(status === 'approved' ? 'Zeitkonto 调整已批准' : 'Zeitkonto 调整已驳回', 'ok');
      await load();
    } catch (e) { toast(e.message, 'err'); }
  };
  const decideLeave = async (approval, status) => {
    let note = null;
    if (status === 'rejected') {
      note = window.prompt('请填写请假申请的驳回意见');
      if (note == null) return;
      if (!note.trim()) { toast('驳回时必须填写审批意见', 'err'); return; }
    }
    try {
      await api(P + '/approvals/' + approval.id + '/decision', { method: 'POST', body: { status, note }, token });
      toast(status === 'approved' ? '请假申请已批准' : '请假申请已驳回', 'ok');
      await load();
    } catch (e) { toast(e.message, 'err'); }
  };
  const restoreDocument = async (document) => {
    try {
      await api(H + '/documents/' + document.id + '/restore', { method: 'POST', token });
      toast('文件已恢复到员工档案', 'ok');
      await load();
    } catch (e) { toast(e.message, 'err'); }
  };
  const downloadDocument = (document) => {
    downloadUrl(document.download_url, token, document.title || 'employee-document').catch(e => toast(e.message, 'err'));
  };
  const saveGrade = () => {
    const body = { ...gradeForm, level: Number(gradeForm.level), hourly_min: gradeForm.hourly_min === '' ? null : Number(gradeForm.hourly_min), hourly_max: gradeForm.hourly_max === '' ? null : Number(gradeForm.hourly_max), is_active: true };
    submit(H + '/position-grades', body);
  };
  const saveStructure = () => {
    let components;
    try { components = JSON.parse(structureForm.components_json || '[]'); if (!Array.isArray(components)) throw new Error(); }
    catch { toast('薪酬组成必须是 JSON 数组', 'err'); return; }
    const body = { ...structureForm, base_hourly_rate: Number(structureForm.base_hourly_rate), components, effective_until: structureForm.effective_until || null };
    delete body.components_json;
    submit(H + '/compensation-structures', body);
  };
  const saveVacation = () => submit(H + '/vacation-adjustments', { ...vacationForm, employee_id: Number(vacationForm.employee_id), year: Number(vacationForm.year), days_delta: Number(vacationForm.days_delta) });
  const saveTime = () => submit(H + '/time-account-entries', { ...timeForm, employee_id: Number(timeForm.employee_id), hours_delta: Number(timeForm.hours_delta) });
  const saveTraining = () => {
    const body = { ...trainingForm, valid_until: trainingForm.valid_until || null };
    submit(H + '/employees/' + trainingForm.employee_id + '/training', body);
  };
  const saveAueg = () => submit(H + '/compliance/aueg-rules', { ...auegForm, customer_contract_id: Number(auegForm.customer_contract_id), max_assignment_months: Number(auegForm.max_assignment_months), equal_pay_months: Number(auegForm.equal_pay_months), extended_equal_pay_months: auegForm.extended_equal_pay_months ? Number(auegForm.extended_equal_pay_months) : null, reviewed_on: auegForm.reviewed_on || null });
  const saveWage = () => submit(H + '/minimum-wages', { ...wageForm, hourly_rate: Number(wageForm.hourly_rate), effective_until: wageForm.effective_until || null, verified_on: wageForm.verified_on || null });

  const activeEmployees = roster.filter(row => row.status === 'active');
  const [search, setSearch] = useState('');
  const visibleRoster = useMemo(() => roster.filter(row => !search || [row.emp_no, row.name, row.warehouse, row.position, row.grade].some(v => String(v || '').toLowerCase().includes(search.toLowerCase()))), [roster, search]);

  if (!canRoster && !canVacation && !canTime && !canSetup && !canAueg && !canOpsFeed && !canFinanceFeed) {
    return <div className="mz-empty">您没有查看人事管理数据的权限</div>;
  }

  const field = (label, value, setter, type = 'text', options = {}) => (
    <label className="fg" key={label}>
      <span className="fl">{label}</span>
      <input className="fi" type={type} value={value ?? ''} onChange={e => setter(e.target.value)} {...options} />
    </label>
  );
  const employeeSelect = (value, setter) => (
    <label className="fg">
      <span className="fl">员工</span>
      <select className="fi" value={value} onChange={e => setter(e.target.value)}>
        <option value="">选择员工</option>
        {activeEmployees.map(row => <option key={row.id} value={row.id}>{row.emp_no} · {row.name}</option>)}
      </select>
    </label>
  );

  return (
    <div>
      <div className="ph">
        <div><div className="pt">人事管理</div><div className="ps">招聘、合同、入职、工时与文件通过花名册串联；部门读取按权限和用途留痕。</div></div>
        <div className="ab">
          <select className="si" value={year} onChange={e => setYear(Number(e.target.value))}>
            {[year - 1, year, year + 1].map(y => <option key={y} value={y}>{y}</option>)}
          </select>
          <button className="mz-btn mz-btn-s" onClick={load}>刷新</button>
        </div>
      </div>
      <div className="ab" style={{ marginBottom: 14, flexWrap: 'wrap' }}>
        {tabs.map(item => <button key={item.id} className={'mz-btn mz-btn-s ' + (tab === item.id ? 'mz-btn-primary' : '')} onClick={() => setTab(item.id)}>{item.label}</button>)}
        {canHR && <button className="mz-btn mz-btn-s" onClick={() => setShowArchive(v => !v)}>{showArchive ? '收起归档' : '查看文件归档'}</button>}
      </div>

      {busy && !roster.length ? <Loading /> : <>
        {tab === 'overview' && <section>
          <div className="stat-grid" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit,minmax(145px,1fr))', gap: 10, marginBottom: 16 }}>
            {[
              ['在职员工', overview?.active_employees],
              ['开放需求', overview?.open_demands],
              ['储备候选人', overview?.available_candidates],
              ['待审批事项', overview?.pending_approvals],
              ['入职待办', overview?.incomplete_onboarding],
              ['合同/证件将到期', (overview?.expiring_contracts || 0) + (overview?.expiring_documents || 0)],
              ['AÜG 需复核', overview?.aueg_reviews],
            ].map(([label, value]) => <div key={label} className="mz-card" style={{ padding: 14 }}>
              <div className="tm">{label}</div><div className="pt" style={{ marginTop: 5 }}>{value ?? '—'}</div>
            </div>)}
          </div>
          <div className="ab" style={{ flexWrap: 'wrap' }}>
            {[
              ['招聘 / 人才池', '/recruit'], ['需求与派工', '/dispatch'], ['劳动合同模板', '/templates'],
              ['人员变更记录', '/personnel-changes'], ['员工文件档案', '/employees'],
            ].map(([label, path]) => <button key={path} className="mz-btn mz-btn-s" onClick={() => navigate(path)}>{label} →</button>)}
          </div>
        </section>}

        {tab === 'roster' && <section className="mz-card" style={{ padding: 14 }}>
          <div className="ab" style={{ justifyContent: 'space-between', marginBottom: 10, flexWrap: 'wrap' }}>
            <strong>在职花名册 · {activeEmployees.length} 人</strong>
            <input className="si" placeholder="按姓名、工号、仓库筛选" value={search} onChange={e => setSearch(e.target.value)} />
          </div>
          <div className="tw"><div className="ts"><table><thead><tr>
            <th>员工</th><th>仓库 / 岗位</th><th>职级</th><th>合同到期</th><th>工作许可</th>
            <th>年假余量</th>{canHR && <th>病假（今年）</th>}<th>入职待办</th><th>培训</th><th>合同工时检查</th><th>文件</th>
          </tr></thead><tbody>{visibleRoster.map(row => <tr key={row.id}>
            <td><strong>{row.emp_no}</strong><br />{row.name}</td>
            <td>{row.warehouse || '—'}<br /><span className="tm">{row.position || '—'}</span></td>
            <td>{row.grade || '—'}</td><td>{row.contract_end || '无到期日'}</td>
            <td><span className="mz-badge">{statusLabel(row.work_authorization_status)}</span></td>
            <td>{row.vacation_remaining == null ? '—' : number(row.vacation_remaining) + ' 天'}</td>
            {/* 0.15 / R-P2: sick days are health data — the column exists only for HR; other accounts get no figure */}
            {canHR && <td>{row.sick_days == null ? '—' : number(row.sick_days) + ' 天'}</td>}
            <td>{row.onboarding_pending == null ? '—' : row.onboarding_pending + ' 项'}</td>
            <td>{row.training_records == null ? '—' : row.training_records + ' 条' + (row.training_expired ? ' · ' + row.training_expired + ' 已过期' : '')}</td>
            <td>{statusLabel(row.contract_hours_review)}{row.last_complete_week_hours != null ? ' · ' + number(row.last_complete_week_hours) + 'h' : ''}</td>
            <td style={{ whiteSpace: 'nowrap' }}>
              {hasPermission(user, 'hr.onboarding.read') && <button className="mz-btn mz-btn-s" onClick={() => openEmployee(row)}>入职</button>}{' '}
              {canOpsFeed && <button className="mz-btn mz-btn-s" onClick={() => loadDocs(row, 'operations')}>运营文件</button>}{' '}
              {canFinanceFeed && <button className="mz-btn mz-btn-s" onClick={() => loadDocs(row, 'finance')}>财务文件</button>}
            </td>
          </tr>)}{visibleRoster.length === 0 && <tr><td colSpan={canHR ? 11 : 10} className="tm" style={{ textAlign: 'center', padding: 20 }}>当前筛选条件下没有在职员工。请检查筛选词、账号权限或测试数据初始化状态。</td></tr>}</tbody></table></div></div>
        </section>}

        {tab === 'lifecycle' && <section>
          <div className="mz-card" style={{ padding: 14, marginBottom: 12 }}>
            <div className="ab" style={{ justifyContent: 'space-between' }}>
              <strong>入职与培训</strong>
              <div className="ab">
                {selectedEmployee && hasPermission(user, 'hr.onboarding.write') && <button className="mz-btn mz-btn-s" onClick={async () => {
                  try { await api(H + '/employees/' + selectedEmployee.id + '/onboarding/initialize', { method: 'POST', token }); toast('入职清单已就绪', 'ok'); await load(); }
                  catch (e) { toast(e.message, 'err'); }
                }}>初始化入职清单</button>}
                {selectedEmployee && hasPermission(user, 'hr.training.write') && <button className="mz-btn mz-btn-s mz-btn-primary" onClick={() => { setTrainingForm({ ...trainingForm, employee_id: String(selectedEmployee.id) }); setModal('training'); }}>新增培训记录</button>}
              </div>
            </div>
            {selectedEmployee ? <div style={{ marginTop: 10 }}>
              <div style={{ marginBottom: 8 }}>{selectedEmployee.emp_no} · {selectedEmployee.name}</div>
              <OnboardingPanel employee={selectedEmployee} token={token} toast={toast} />
            </div> : <div className="mz-empty">从花名册选择一位员工查看入职任务；培训记录与文件保存在独立档案中。</div>}
          </div>
          <div className="mz-card" style={{ padding: 14 }}>
            <strong>相关工作流</strong>
            <div className="ab" style={{ marginTop: 10 }}>
              <button className="mz-btn mz-btn-s" onClick={() => navigate('/recruit')}>招聘来源与人才池 →</button>
              <button className="mz-btn mz-btn-s" onClick={() => navigate('/dispatch')}>需求匹配 →</button>
              <button className="mz-btn mz-btn-s" onClick={() => navigate('/templates')}>入职 / 合同模板 →</button>
            </div>
          </div>
        </section>}

        {tab === 'leave_time' && <section>
          <div className="ab" style={{ justifyContent: 'space-between', marginBottom: 10, flexWrap: 'wrap' }}>
            <strong>假期账户与 Zeitkonto · {year}</strong>
            <div className="ab">
              {canAdjustVacation && <button className="mz-btn mz-btn-s" onClick={() => { setVacationForm({ ...vacationForm, year, employee_id: '' }); setModal('vacation'); }}>调整年假账户</button>}
              {canAdjustTime && <button className="mz-btn mz-btn-s" onClick={() => setModal('time')}>提交 Zeitkonto 调整</button>}
              <button className="mz-btn mz-btn-s" onClick={() => navigate('/personnel-changes')}>人员变更记录 →</button>
            </div>
          </div>
          {canApproveLeave && <div className="mz-card" style={{ padding: 14, marginBottom: 12 }}>
            <strong>待处理请假申请</strong>
            {leaveApprovals.length === 0 ? <div className="tm" style={{ marginTop: 8 }}>目前没有待审批的请假申请。</div> :
              <div className="tw"><div className="ts"><table><thead><tr><th>员工</th><th>类型</th><th>期间</th><th>天数</th><th>申请说明</th><th>提交时间</th><th>审批</th></tr></thead>
                <tbody>{leaveApprovals.map(row => {
                  const p = row.payload || {};
                  return <tr key={row.id}>
                    <td>{row.emp_no} · {row.employee_name}</td><td>{leaveTypeLabel(p.leave_type)}</td>
                    <td>{p.start_date || '—'} – {p.end_date || '—'}</td><td>{number(p.days)} 天</td>
                    <td>{p.notes || '—'}</td><td>{row.requested_at?.slice(0, 16).replace('T', ' ') || '—'}</td>
                    {/* people-6: only what this account may decide (managers: ordinary leave; sick and other leave → HR) */}
                    <td>{row.can_decide ? <><button className="mz-btn mz-btn-s mz-btn-primary" onClick={() => decideLeave(row, 'approved')}>批准</button>{' '}
                      <button className="mz-btn mz-btn-s" onClick={() => decideLeave(row, 'rejected')}>驳回</button></>
                      : <span className="tm" style={{ fontSize: 11 }}>{row.requested_by === (user?.display_name || user?.username) ? '本人提交，由他人审批' : 'HR 审批'}</span>}</td>
                  </tr>;
                })}</tbody>
              </table></div></div>}
          </div>}
          {canVacation && <div className="mz-card" style={{ padding: 14, marginBottom: 12 }}>
            <strong>年假余额</strong>
            <div className="tw"><div className="ts"><table><thead><tr><th>员工</th><th>合同年额</th><th>调整</th><th>已批准</th><th>待审批</th><th>剩余</th></tr></thead>
              <tbody>{vacations.map(row => <tr key={row.employee_id}><td>{row.emp_no} · {row.name}</td><td>{number(row.entitlement)} 天</td><td>{number(row.adjustments)} 天</td><td>{number(row.used)} 天</td><td>{number(row.pending)} 天</td><td>{number(row.remaining)} 天</td></tr>)}</tbody>
            </table></div></div>
          </div>}
          {canTime && <div className="mz-card" style={{ padding: 14, marginBottom: 12 }}>
            <strong>Zeitkonto（公司核准工时）</strong><div className="tm" style={{ margin: '5px 0 10px' }}>每个已入账工作日按合同平均日工时计算余额；缺失日期由花名册的完整工作周核查单独提示。客户核验只影响客户结算，不阻挡本公司工资入账。</div>
            <div className="tw"><div className="ts"><table><thead><tr><th>员工</th><th>已核准</th><th>已入账天数</th><th>合同目标</th><th>调整</th><th>余额</th><th>日最高</th><th>&gt;10h 检查</th><th>合同状态</th></tr></thead>
              <tbody>{zeitkonto.map(row => <tr key={row.employee_id}><td>{row.employee_name}</td><td>{number(row.total_hours)}h</td><td>{row.booked_days || 0}</td><td>{number(row.contract_target_hours)}h</td><td>{number(row.approved_adjustment_hours)}h</td><td><strong>{number(row.time_account_balance)}h</strong></td><td>{number(row.daily_max)}h</td><td>{row.over10_days || 0}</td><td>{row.needs_contract_review ? '待核合同' : row.balance_source}</td></tr>)}</tbody>
            </table></div></div>
          </div>}
          {canTime && <div className="mz-card" style={{ padding: 14 }}>
            <strong>手工调整审批</strong>
            <div className="tw"><div className="ts"><table><thead><tr><th>日期</th><th>员工</th><th>小时</th><th>原因</th><th>状态</th>{canApproveTime && <th>处理</th>}</tr></thead>
              <tbody>{timeEntries.map(row => <tr key={row.id}><td>{row.entry_date}</td><td>{row.emp_no} · {row.employee_name}</td><td>{number(row.hours_delta)}h</td><td>{row.reason}</td><td>{row.status}</td>
                {canApproveTime && <td>{row.status === 'pending' && <><button className="mz-btn mz-btn-s" onClick={() => decideTime(row, 'approved')}>批准</button>{' '}<button className="mz-btn mz-btn-s" onClick={() => decideTime(row, 'rejected')}>驳回</button></>}</td>}</tr>)}</tbody>
            </table></div></div>
          </div>}
        </section>}

        {tab === 'pay' && <section>
          <div className="ab" style={{ justifyContent: 'space-between', marginBottom: 10, flexWrap: 'wrap' }}>
            <strong>职称职级与薪酬结构</strong>
            <div className="ab">
              {canSetup && <button className="mz-btn mz-btn-s" onClick={() => setModal('grade')}>新增职级</button>}
              {canSetup && <button className="mz-btn mz-btn-s mz-btn-primary" onClick={() => setModal('structure')}>新增薪酬结构</button>}
              <button className="mz-btn mz-btn-s" onClick={() => navigate('/templates')}>合同模板 →</button>
            </div>
          </div>
          <div className="mz-card" style={{ padding: 14, marginBottom: 12 }}>
            <strong>岗位职级</strong><div className="tw"><div className="ts"><table><thead><tr><th>编码</th><th>职级</th><th>通道</th><th>能力要求</th><th>薪酬范围</th></tr></thead>
              <tbody>{grades.map(row => <tr key={row.id || row.code}><td>{row.code}</td><td>{row.title}</td><td>{row.career_track}</td><td>{row.competencies || '—'}</td><td>{row.hourly_min == null ? '—' : money(row.hourly_min) + '–' + money(row.hourly_max)}</td></tr>)}</tbody>
            </table></div></div>
          </div>
          <div className="mz-card" style={{ padding: 14 }}>
            <strong>薪酬结构（含有效日期与 Tarif 引用）</strong><div className="tw"><div className="ts"><table><thead><tr><th>编码</th><th>名称</th><th>职级</th><th>基础时薪</th><th>组成</th><th>生效期</th><th>Tarif</th></tr></thead>
              <tbody>{structures.map(row => <tr key={row.id}><td>{row.code}</td><td>{row.name}</td><td>{row.grade_code || '—'}</td><td>{money(row.base_hourly_rate)}</td><td>{Array.isArray(row.components) ? row.components.map(x => x.name || x.code || '项').join('、') : '—'}</td><td>{row.effective_from} – {row.effective_until || '持续'}</td><td>{row.tariff_reference || '—'}</td></tr>)}</tbody>
            </table></div></div>
          </div>
        </section>}

        {tab === 'compliance' && <section>
          <div className="mz-card" style={{ padding: 14, marginBottom: 12 }}>
            <div className="ab" style={{ justifyContent: 'space-between' }}><strong>AÜG 派遣期限 / Equal Pay 提醒</strong>
              {canEditAueg && <button className="mz-btn mz-btn-s" onClick={() => setModal('aueg')}>配置合同规则</button>}</div>
            <div className="tw"><div className="ts"><table><thead><tr><th>员工</th><th>客户</th><th>派遣区间</th><th>期限</th><th>Equal Pay</th><th>提示</th></tr></thead>
              <tbody>{auegEpisodes.map((row, i) => <tr key={i}><td>{row.employee_name}</td><td>{row.customer_name || row.customer_id}</td><td>{row.period_start} – {row.period_end}</td><td>{row.assignment_months} / {row.max_assignment_months} 月</td><td>{row.equal_pay_months_elapsed} / {row.equal_pay_limit_months} 月</td><td>{(row.flags || []).join('；') || '正常'}</td></tr>)}</tbody>
            </table></div></div>
            <div className="tm" style={{ marginTop: 8 }}>延长 equal pay 必须填写 Tarifvertrag、复核日期和适用说明；按实际客户合同记录规则。</div>
            {auegRules.length > 0 && <div className="tm" style={{ marginTop: 8 }}>已配置规则：{auegRules.map(x => '合同 ' + x.customer_contract_id + ' (' + x.max_assignment_months + ' 月' + (x.effective_max_assignment_months != null && x.effective_max_assignment_months < x.max_assignment_months ? '，缺协议文件，按 ' + x.effective_max_assignment_months + ' 月算' : '') + ')').join('、')}</div>}
          </div>
          <div className="mz-card" style={{ padding: 14 }}>
            <div className="ab" style={{ justifyContent: 'space-between' }}><strong>工资底线（按生效日）：法定最低工资适用全部员工；GVP 等集体合同工资只适用派遣期间</strong>
              {canEditMinimum && <button className="mz-btn mz-btn-s" onClick={() => setModal('wage')}>新增规则</button>}</div>
            <div className="tw"><div className="ts"><table><thead><tr><th>范围</th><th>€/h</th><th>生效日期</th><th>来源</th><th>核验日期</th><th>说明</th></tr></thead>
              <tbody>{minimumWages.map(row => <tr key={row.id}><td>{row.scope}{row.applies_to === 'aueg' && <span className="mj-tag" style={{ marginLeft: 6 }}>仅派遣</span>}</td><td>{money(row.hourly_rate)}</td><td>{row.effective_from} – {row.effective_until || '持续'}</td><td>{row.source_url ? <a href={row.source_url} target="_blank" rel="noreferrer">官方来源</a> : '—'}</td><td>{row.verified_on || '—'}</td><td>{row.notes}</td></tr>)}</tbody>
            </table></div></div>
          </div>
        </section>}

        {tab === 'staff_changes' && <StaffChangeCenter token={token} user={user} />}

        {tab === 'feeds' && <section>
          <div className="ab" style={{ marginBottom: 12, flexWrap: 'wrap' }}>
            {canOpsFeed && <button className="mz-btn mz-btn-s" onClick={() => loadFeed('operations')}>运营读取通道</button>}
            {canFinanceFeed && <button className="mz-btn mz-btn-s" onClick={() => loadFeed('finance')}>财务读取通道</button>}
            {canHR && <button className="mz-btn mz-btn-s" onClick={() => setShowArchive(v => !v)}>文件归档 / 恢复</button>}
          </div>
          {feed && <div className="mz-card" style={{ padding: 14, marginBottom: 12 }}>
            <strong>{feed.department === 'operations' ? '运营' : '财务'} · {feed.count} 人</strong>
            <div className="tm" style={{ margin: '4px 0 8px' }}>读取字段：{feed.fields.join('、')}。访问已写入审计日志。</div>
            <div className="tw"><div className="ts"><table><thead><tr>{feed.fields.map(key => <th key={key}>{key}</th>)}</tr></thead>
              <tbody>{feed.items.map(row => <tr key={row.id}>{feed.fields.map(key => <td key={key}>{row[key] == null ? '—' : String(row[key])}</td>)}</tr>)}</tbody>
            </table></div></div>
          </div>}
          {selectedEmployee && employeeDocs.length > 0 && <div className="mz-card" style={{ padding: 14, marginBottom: 12 }}>
            <strong>{selectedEmployee.name} · {feedDepartment === 'operations' ? '运营' : '财务'}可取文件</strong>
            <div className="tw"><div className="ts"><table><thead><tr><th>文件</th><th>类别</th><th>有效期</th><th></th></tr></thead>
              <tbody>{employeeDocs.map(doc => <tr key={doc.id}><td>{doc.title}</td><td>{doc.category}</td><td>{doc.valid_until || '—'}</td><td><button className="mz-btn mz-btn-s" onClick={() => downloadDocument(doc)}>调取</button></td></tr>)}</tbody>
            </table></div></div>
          </div>}
          {canHR && <div className="mz-card" style={{ padding: 14 }}>
            <strong>最近部门数据读取记录</strong><div className="tw"><div className="ts"><table><thead><tr><th>时间</th><th>部门</th><th>用途</th><th>操作者</th><th>记录数</th><th>字段</th></tr></thead>
              <tbody>{accessLogs.slice(0, 30).map(row => <tr key={row.id}><td>{row.created_at?.slice(0, 16).replace('T', ' ')}</td><td>{row.department}</td><td>{row.purpose}</td><td>{row.actor}</td><td>{row.record_count}</td><td>{(row.fields || []).join('、')}</td></tr>)}</tbody>
            </table></div></div>
          </div>}
          {canHR && showArchive && <div className="mz-card" style={{ padding: 14, marginTop: 12 }}>
            <strong>软归档文件（文件内容保留）</strong><div className="tw"><div className="ts"><table><thead><tr><th>员工</th><th>文件</th><th>类别</th><th>归档时间</th><th>操作</th></tr></thead>
              <tbody>{archive.map(doc => <tr key={doc.id}><td>{doc.emp_no} · {doc.employee_name}</td><td>{doc.title}</td><td>{doc.category}</td><td>{doc.deleted_at?.slice(0, 10)}</td><td><button className="mz-btn mz-btn-s" onClick={() => restoreDocument(doc)}>恢复</button></td></tr>)}</tbody>
            </table></div></div>
          </div>}
        </section>}
      </>}

      {modal === 'grade' && <Modal title="新增职称职级" onClose={() => setModal('')}>
        <div className="fr">
          {field('编码', gradeForm.code, v => setGradeForm({ ...gradeForm, code: v }))}
          {field('职级名称', gradeForm.title, v => setGradeForm({ ...gradeForm, title: v }))}
          {field('职业通道', gradeForm.career_track, v => setGradeForm({ ...gradeForm, career_track: v }))}
          {field('级别数字', gradeForm.level, v => setGradeForm({ ...gradeForm, level: v }), 'number')}
          {field('时薪下限 €', gradeForm.hourly_min, v => setGradeForm({ ...gradeForm, hourly_min: v }), 'number')}
          {field('时薪上限 €', gradeForm.hourly_max, v => setGradeForm({ ...gradeForm, hourly_max: v }), 'number')}
          {field('能力标准', gradeForm.competencies, v => setGradeForm({ ...gradeForm, competencies: v }))}
        </div>
        <button className="mz-btn mz-btn-primary" disabled={saving} onClick={saveGrade}>保存职级</button>
      </Modal>}
      {modal === 'structure' && <Modal title="新增薪酬结构" onClose={() => setModal('')}>
        <div className="fr">
          {field('编码', structureForm.code, v => setStructureForm({ ...structureForm, code: v }))}
          {field('名称', structureForm.name, v => setStructureForm({ ...structureForm, name: v }))}
          {field('对应职级', structureForm.grade_code, v => setStructureForm({ ...structureForm, grade_code: v }))}
          {field('基础时薪 €', structureForm.base_hourly_rate, v => setStructureForm({ ...structureForm, base_hourly_rate: v }), 'number')}
          {field('生效日', structureForm.effective_from, v => setStructureForm({ ...structureForm, effective_from: v }), 'date')}
          {field('Tarifvertrag 引用', structureForm.tariff_reference, v => setStructureForm({ ...structureForm, tariff_reference: v }))}
        </div>
        <label className="fg"><span className="fl">薪酬组成 JSON 数组（例如津贴或奖金项目）</span>
          <textarea className="fi" rows={3} value={structureForm.components_json} onChange={e => setStructureForm({ ...structureForm, components_json: e.target.value })} /></label>
        <button className="mz-btn mz-btn-primary" disabled={saving} onClick={saveStructure}>保存结构</button>
      </Modal>}
      {modal === 'vacation' && <Modal title="年假账户调整" onClose={() => setModal('')}>
        <div className="fr">
          {employeeSelect(vacationForm.employee_id, v => setVacationForm({ ...vacationForm, employee_id: v }))}
          {field('年度', vacationForm.year, v => setVacationForm({ ...vacationForm, year: v }), 'number')}
          {field('天数调整（可正可负）', vacationForm.days_delta, v => setVacationForm({ ...vacationForm, days_delta: v }), 'number')}
          {field('原因', vacationForm.reason, v => setVacationForm({ ...vacationForm, reason: v }))}
        </div>
        <button className="mz-btn mz-btn-primary" disabled={saving} onClick={saveVacation}>保存调整并留痕</button>
      </Modal>}
      {modal === 'time' && <Modal title="提交 Zeitkonto 手工调整" onClose={() => setModal('')}>
        <div className="fr">
          {employeeSelect(timeForm.employee_id, v => setTimeForm({ ...timeForm, employee_id: v }))}
          {field('日期', timeForm.entry_date, v => setTimeForm({ ...timeForm, entry_date: v }), 'date')}
          {field('小时数（可正可负）', timeForm.hours_delta, v => setTimeForm({ ...timeForm, hours_delta: v }), 'number')}
          {field('原因', timeForm.reason, v => setTimeForm({ ...timeForm, reason: v }))}
        </div>
        <button className="mz-btn mz-btn-primary" disabled={saving} onClick={saveTime}>提交审批</button>
      </Modal>}
      {modal === 'training' && <Modal title="新增培训记录" onClose={() => setModal('')}>
        <div className="fr">
          {employeeSelect(trainingForm.employee_id, v => setTrainingForm({ ...trainingForm, employee_id: v }))}
          {field('培训名称', trainingForm.title, v => setTrainingForm({ ...trainingForm, title: v }))}
          {field('类别', trainingForm.category, v => setTrainingForm({ ...trainingForm, category: v }))}
          {field('完成日期', trainingForm.completed_on, v => setTrainingForm({ ...trainingForm, completed_on: v }), 'date')}
          {field('有效至', trainingForm.valid_until, v => setTrainingForm({ ...trainingForm, valid_until: v }), 'date')}
          {field('培训人', trainingForm.trainer, v => setTrainingForm({ ...trainingForm, trainer: v }))}
        </div>
        <button className="mz-btn mz-btn-primary" disabled={saving} onClick={saveTraining}>保存培训记录</button>
      </Modal>}
      {modal === 'aueg' && <Modal title="配置客户合同 AÜG 提醒" onClose={() => setModal('')}>
        <div className="fr">
          {field('客户合同 ID', auegForm.customer_contract_id, v => setAuegForm({ ...auegForm, customer_contract_id: v }), 'number')}
          {field('最长派遣月数', auegForm.max_assignment_months, v => setAuegForm({ ...auegForm, max_assignment_months: v }), 'number')}
          {field('Equal Pay 月数', auegForm.equal_pay_months, v => setAuegForm({ ...auegForm, equal_pay_months: v }), 'number')}
          {field('Tarif 延长月数', auegForm.extended_equal_pay_months, v => setAuegForm({ ...auegForm, extended_equal_pay_months: v }), 'number')}
          {field('Tarifvertrag', auegForm.tariff_reference, v => setAuegForm({ ...auegForm, tariff_reference: v }))}
          {field('复核日', auegForm.reviewed_on, v => setAuegForm({ ...auegForm, reviewed_on: v }), 'date')}
          {field('适用说明', auegForm.notes, v => setAuegForm({ ...auegForm, notes: v }))}
        </div>
        <AuegExtensionDocument token={token} contractId={auegForm.customer_contract_id} months={Number(auegForm.max_assignment_months)}
          rule={auegRules.find(x => String(x.customer_contract_id) === String(auegForm.customer_contract_id))} onDone={load} toast={toast} />
        <button className="mz-btn mz-btn-primary" disabled={saving} onClick={saveAueg}>保存规则</button>
      </Modal>}
      {modal === 'wage' && <Modal title="新增最低工资规则" onClose={() => setModal('')}>
        <div className="fr">
          {field('范围名称（法定：DE_GENERAL；集体合同：例如 GVP_EG1）', wageForm.scope, v => setWageForm({ ...wageForm, scope: v.toUpperCase(), applies_to: v.toUpperCase().startsWith('GVP') ? 'aueg' : wageForm.applies_to }))}
          <label className="fg"><span className="fl">适用对象</span>
            <select className="fi" value={wageForm.applies_to} onChange={e => setWageForm({ ...wageForm, applies_to: e.target.value })}>
              <option value="all">全部员工（法定最低工资）</option>
              <option value="aueg">仅派遣员工（派到 AÜG 工作包期间，例如 GVP 工资等级）</option>
            </select></label>
          {field('时薪 €/h', wageForm.hourly_rate, v => setWageForm({ ...wageForm, hourly_rate: v }), 'number')}
          {field('生效日期', wageForm.effective_from, v => setWageForm({ ...wageForm, effective_from: v }), 'date')}
          {field('结束日期', wageForm.effective_until, v => setWageForm({ ...wageForm, effective_until: v }), 'date')}
          {field('官方来源 URL', wageForm.source_url, v => setWageForm({ ...wageForm, source_url: v }))}
          {field('核验日期', wageForm.verified_on, v => setWageForm({ ...wageForm, verified_on: v }), 'date')}
        </div>
        <button className="mz-btn mz-btn-primary" disabled={saving} onClick={saveWage}>保存规则</button>
      </Modal>}
      {selectedEmployee && employeeDocs.length > 0 && tab !== 'feeds' && <Modal title={selectedEmployee.name + ' · 文件'} onClose={() => { setEmployeeDocs([]); }}>
        {employeeDocs.map(doc => <div key={doc.id} className="ab" style={{ justifyContent: 'space-between', padding: 8, borderBottom: '1px solid var(--bd)' }}>
          <span>{doc.title} · {doc.category} · {doc.valid_until || '—'}</span><button className="mz-btn mz-btn-s" onClick={() => downloadDocument(doc)}>调取</button>
        </div>)}
      </Modal>}
    </div>
  );
}

export function OnboardingPanel({ employee, token, toast }) {
  const [tasks, setTasks] = useState([]);
  const [training, setTraining] = useState([]);
  const [ppe, setPpe] = useState([]);
  const [readiness, setReadiness] = useState({ ready: false, blockers: [] });
  const [loading, setLoading] = useState(true);
  const [trainingForm, setTrainingForm] = useState({ title: '', category: 'safety', completed_on: new Date().toISOString().slice(0, 10), valid_until: '', result: 'passed', trainer: '' });
  const [ppeForm, setPpeForm] = useState({ item_code: '', item_name: '', size: employee.shoe_size || '', quantity: 1, warehouse_code: employee.warehouse || '', issued_on: new Date().toISOString().slice(0, 10), required: true });
  const load = useCallback(async () => {
    setLoading(true);
    const [a, b, p, ready] = await Promise.all([
      api('/api/v1/hr/employees/' + employee.id + '/onboarding', { token }).catch(() => []),
      api('/api/v1/hr/employees/' + employee.id + '/training', { token }).catch(() => []),
      api('/api/v1/hr/employees/' + employee.id + '/ppe-issues', { token }).catch(() => []),
      api('/api/v1/hr/employees/' + employee.id + '/readiness', { token }).catch(() => ({ ready: false, blockers: [] })),
    ]);
    setTasks(a); setTraining(b); setPpe(p); setReadiness(ready); setLoading(false);
  }, [employee.id, token]);
  useEffect(() => { load(); }, [load]);
  if (loading) return <Loading />;
  const inputStyle = { marginRight: 8, marginBottom: 8 };
  return <div>
    <div className="ab" style={{ justifyContent: 'space-between', padding: 10, marginBottom: 12, background: readiness.ready ? '#e8f5e9' : '#fff3e0', borderRadius: 6 }}>
      <strong>{readiness.ready ? '上岗就绪' : '尚未达到上岗条件'}</strong>
      {!readiness.ready && <span>{(readiness.blockers || []).join('；')}</span>}
    </div>
    <strong>入职任务</strong>
    {tasks.length === 0 ? <div className="ab" style={{ gap: 8, alignItems: 'center' }}><span className="tm">尚未建立任务清单。</span>
      <button className="mz-btn mz-btn-s" onClick={async () => { try { await api('/api/v1/hr/employees/' + employee.id + '/onboarding/initialize', { method: 'POST', token }); await load(); } catch (err) { toast(err.message, 'err'); } }}>建立入职任务清单</button></div> : tasks.map(task => <div key={task.id} className="ab" style={{ justifyContent: 'space-between', padding: '6px 0', borderBottom: '1px solid var(--bd)' }}>
      <span>{task.title} {task.required ? '· 必需' : ''} {task.due_date ? '· 截止 ' + task.due_date : ''}</span>
      {NOTE_TASKS.includes(task.task_code) && <input className="si" placeholder={task.task_code === 'work_authorization' ? '工作资格核验说明（不适用时必填）' : '说明（不适用时必填）'} value={task.notes || ''} onChange={e => setTasks(rows => rows.map(row => row.id === task.id ? { ...row, notes: e.target.value } : row))} onBlur={async e => { try { await api('/api/v1/hr/onboarding-tasks/' + task.id, { method: 'PATCH', body: { status: task.status, notes: e.target.value }, token }); await load(); } catch (err) { toast(err.message, 'err'); } }} />}
      <select className="si" value={task.status} onChange={async e => {
        try { await api('/api/v1/hr/onboarding-tasks/' + task.id, { method: 'PATCH', body: { status: e.target.value, notes: task.notes || null }, token }); await load(); }
        catch (err) { toast(err.message, 'err'); }
      }}>
        <option value="pending">待完成</option><option value="completed">已完成</option><option value="not_applicable">不适用</option>
      </select>
    </div>)}
    <strong style={{ display: 'block', marginTop: 14 }}>培训记录</strong>
    <form className="ab" style={{ flexWrap: 'wrap', margin: '8px 0' }} onSubmit={async e => {
      e.preventDefault();
      try {
        await api('/api/v1/hr/employees/' + employee.id + '/training', { method: 'POST', body: { ...trainingForm, valid_until: trainingForm.valid_until || null }, token });
        setTrainingForm({ ...trainingForm, title: '', trainer: '' }); toast('培训记录已保存'); await load();
      } catch (err) { toast(err.message, 'err'); }
    }}>
      <input className="si" style={inputStyle} required placeholder="培训名称" value={trainingForm.title} onChange={e => setTrainingForm({ ...trainingForm, title: e.target.value })} />
      <select className="si" style={inputStyle} value={trainingForm.category} onChange={e => setTrainingForm({ ...trainingForm, category: e.target.value })}>
        <option value="safety">职业安全</option><option value="site_sop">现场 SOP</option><option value="clocking">工时记录</option>
      </select>
      <input className="si" style={inputStyle} type="date" required value={trainingForm.completed_on} onChange={e => setTrainingForm({ ...trainingForm, completed_on: e.target.value })} />
      <input className="si" style={inputStyle} type="date" aria-label="有效期至" value={trainingForm.valid_until} onChange={e => setTrainingForm({ ...trainingForm, valid_until: e.target.value })} />
      <input className="si" style={inputStyle} placeholder="培训人" value={trainingForm.trainer} onChange={e => setTrainingForm({ ...trainingForm, trainer: e.target.value })} />
      <select className="si" style={inputStyle} value={trainingForm.result} onChange={e => setTrainingForm({ ...trainingForm, result: e.target.value })}><option value="passed">通过</option><option value="failed">未通过</option></select>
      <button className="btn" type="submit">记录培训</button>
    </form>
    {training.length === 0 ? <div className="tm">暂无培训记录。</div> : training.map(row => <div key={row.id} className="ab" style={{ justifyContent: 'space-between', padding: '6px 0', borderBottom: '1px solid var(--bd)' }}>
      <span>{row.title} · {row.completed_on} {row.valid_until ? '· 有效至 ' + row.valid_until : ''}</span><span>{row.result}</span>
    </div>)}
    <strong style={{ display: 'block', marginTop: 14 }}>安全用品发放与签收</strong>
    <form className="ab" style={{ flexWrap: 'wrap', margin: '8px 0' }} onSubmit={async e => {
      e.preventDefault();
      try { await api('/api/v1/hr/employees/' + employee.id + '/ppe-issues', { method: 'POST', body: { ...ppeForm, quantity: Number(ppeForm.quantity), warehouse_code: ppeForm.warehouse_code || null, size: ppeForm.size || null }, token }); setPpeForm({ ...ppeForm, item_code: '', item_name: '' }); toast('安全用品已登记'); await load(); }
      catch (err) { toast(err.message, 'err'); }
    }}>
      <input className="si" style={inputStyle} required placeholder="用品编码" value={ppeForm.item_code} onChange={e => setPpeForm({ ...ppeForm, item_code: e.target.value })} />
      <input className="si" style={inputStyle} required placeholder="用品名称" value={ppeForm.item_name} onChange={e => setPpeForm({ ...ppeForm, item_name: e.target.value })} />
      <input className="si" style={inputStyle} placeholder="尺码" value={ppeForm.size} onChange={e => setPpeForm({ ...ppeForm, size: e.target.value })} />
      <input className="si" style={inputStyle} type="number" min="1" required value={ppeForm.quantity} onChange={e => setPpeForm({ ...ppeForm, quantity: e.target.value })} />
      <input className="si" style={inputStyle} type="date" required value={ppeForm.issued_on} onChange={e => setPpeForm({ ...ppeForm, issued_on: e.target.value })} />
      <label style={inputStyle}><input type="checkbox" checked={ppeForm.required} onChange={e => setPpeForm({ ...ppeForm, required: e.target.checked })} /> 必需</label>
      <button className="btn" type="submit">登记发放</button>
    </form>
    {ppe.length === 0 ? <div className="tm">暂无安全用品发放记录。</div> : ppe.map(row => <div key={row.id} className="ab" style={{ justifyContent: 'space-between', padding: '6px 0', borderBottom: '1px solid var(--bd)' }}>
      <span>{row.item_name} ({row.item_code}) · {row.size || '无尺码'} × {row.quantity} · {row.issued_on} · {PPE_STATUS[row.status] || row.status}{row.acknowledged_at ? <> · 已签收 <bdi>{row.acknowledged_by}</bdi></> : ' · 等本人签收'}</span>
      {/* the person confirms on the phone; whoever hands it over may confirm for them in person (owner, 2026-11-21) */}
      <span>{row.status === 'issued' && !row.acknowledged_at && <button className="btn" onClick={async () => {
        if (!window.confirm('这件用品已经当面交到本人手里了吗？确认后记为「当面交付，代本人确认」。本人会用手机的，也可以让他在手机上自己确认。')) return;
        try { await api('/api/v1/hr/ppe-issues/' + row.id + '/acknowledge', { method: 'POST', token, body: { in_person: true } }); await load(); } catch (err) { toast(err.message, 'err'); } }}>当面交付，代本人确认</button>}
      {row.status === 'issued' && <button className="btn" style={{ marginLeft: 6 }} onClick={async () => { try { await api('/api/v1/hr/ppe-issues/' + row.id, { method: 'PATCH', body: { status: 'returned' }, token }); await load(); } catch (err) { toast(err.message, 'err'); } }}>登记归还</button>}</span>
    </div>)}
  </div>;
}

// 0.3: the maximum leasing period above 18 months needs the collective agreement of the client's industry (or a works
// agreement based on it) stored for the contract — upload it here before saving more than 18 months
function AuegExtensionDocument({ token, contractId, months, rule, onDone, toast }) {
  const [basis, setBasis] = useState(rule?.extension_basis || 'tarifvertrag');
  const [file, setFile] = useState(null);
  const [busy, setBusy] = useState(false);
  const upload = async () => {
    if (!contractId || !file) { toast('请先填客户合同 ID，再选协议文件', 'err'); return; }
    setBusy(true);
    try {
      const form = new FormData();
      form.append('basis', basis);
      form.append('file', file);
      const headers = token ? { Authorization: 'Bearer ' + token } : {};
      const res = await fetch(H + '/compliance/aueg-rules/' + contractId + '/document', { method: 'POST', body: form, headers, credentials: 'same-origin' });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '上传失败');
      toast('协议文件已存档，现在可以把最长派遣月数设到 18 以上', 'ok');
      setFile(null);
      await onDone?.();
    } catch (e) { toast(e.message, 'err'); }
    finally { setBusy(false); }
  };
  return <div className="mz-hint" style={{ margin: '10px 0', padding: 10, border: '1px solid var(--bd)', borderRadius: 8 }}>
    <div>最长派遣期限法定 18 个月（§ 1 Abs. 1b AÜG）。超过 18 个月只能凭甲方行业的劳资协议或基于它的企业协议，并且要把协议文件存在这里；没有文件，保存 18 以上会被拒，提醒也按 18 个月算。</div>
    {rule?.has_extension_document && <div style={{ marginTop: 6 }}>已存档：{rule.extension_basis === 'betriebsvereinbarung' ? '企业协议' : '劳资协议'} · <a href={H + '/compliance/aueg-rules/' + rule.customer_contract_id + '/document'} target="_blank" rel="noreferrer">查看文件</a></div>}
    {(months > 18 || rule?.has_extension_document) && <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginTop: 8 }}>
      <select className="mz-select" value={basis} onChange={e => setBasis(e.target.value)}>
        <option value="tarifvertrag">甲方行业的劳资协议（Tarifvertrag）</option>
        <option value="betriebsvereinbarung">基于该协议的企业协议（Betriebsvereinbarung）</option>
      </select>
      <input type="file" onChange={e => setFile(e.target.files?.[0] || null)} />
      <button className="mz-btn mz-btn-s" type="button" disabled={busy} onClick={upload}>{busy ? '上传中…' : '存档协议文件'}</button>
    </div>}
  </div>;
}
