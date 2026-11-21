import { useState, useEffect, useCallback } from 'react';
import DataModal from '../components/DataModal.jsx';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { uiText, roleLabel } from '../i18n/uiText.js';
import { useLang } from '../context/LangContext.jsx';
import { LANG_OPTIONS } from '../i18n/index.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import { StatusBadge, fmt } from '../components/StatusBadge.jsx';
import { useListTools, ListToolbar, downloadUrl } from '../components/ListTools.jsx';
import { hasPermission } from '../services/permissions.js';

const GRADES = ['P1','P2','P3','P4','P5','P6','P7','P8','P9'];

// the work-permit status of a roster row (routers/hr_management._work_authorization_statuses)
const PERMIT_LABELS = { valid: '有效', expired: '已过期', review: '待核验', not_recorded: '未登记', missing: '未登记',
  not_required: '无需许可', not_allowed: '不允许工作' };
const permitLabel = v => (v ? PERMIT_LABELS[v] || v : '—');
// the contract-hours check of a roster row (the same words as on the HR page)
const HOURS_CHECK = { no_contract: '无有效合同', incomplete_timesheets: '工时待补', review_below_contract: '低于合同工时', leave_in_week: '本周休假', ok: '正常' };
const hoursCheck = v => (v ? HOURS_CHECK[v] || v : '—');
// F-29: which items of the personnel data are still empty (null: supplier staff, whose employer keeps them)
const profileText = missing => (missing == null ? '—' : missing.length ? `缺 ${missing.length} 项` : '齐全');
// the fields the roster card edits: only these are sent back (a list row carries masked and role-stripped values)
const CARD_FIELDS = ['name', 'phone', 'biz_line', 'org_tier', 'department', 'primary_warehouse', 'position', 'grade', 'source_type', 'settlement_type',
  'nationality', 'shoe_size', 'join_date', 'tax_mode', 'address', 'notes'];

export default function Attendance({ token, user }) {
  const [dm, setDm] = useState(null);  // 只读数据窗口：出勤成本、晋升标准
  const [emps, setEmps] = useState([]);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState('');
  const [filterStatus, setFilterStatus] = useState('active');
  const [editModal, setEditModal] = useState(null);
  const [form, setForm] = useState({});
  const [departments, setDepartments] = useState([]);
  const { t } = useLang();
  const showToast = useToast();

  const canEdit = hasPermission(user, 'employees.write');
  const canComp = hasPermission(user, 'hr.compensation.read');
  const canVacation = hasPermission(user, 'hr.vacation.read');
  const canLifecycle = hasPermission(user, 'hr.onboarding.read');
  const canTime = hasPermission(user, 'hr.time.read');
  const lt = useListTools(emps, { date: 'join_date', warehouse: 'primary_warehouse', supplier: 'supplier_id' }, token);
  const isHR = hasPermission(user, 'personnel.read');
  const isHRList = isHR;
  const COLS = [
    { label: '工号', value: 'emp_no' }, { label: '姓名', value: 'name' }, { label: '业务线', value: 'biz_line' },
    { label: '仓库', value: 'primary_warehouse' }, { label: '部门', value: 'department' }, { label: '岗位', value: 'position' }, { label: '等级', value: 'grade' },
    { label: '来源', value: r => (r.source_type === 'supplier' ? lt.supName(r.supplier_id) || '供应商' : '自有') },
    ...(canComp ? [{ label: '时薪', value: 'hourly_rate', type: 'money' }] : []),
    { label: '状态', value: r => (r.status === 'active' ? '在职' : '离职') },
    { label: '入职', value: 'join_date', type: 'date' }, { label: '离职', value: 'leave_date', type: 'date' },
    ...(canLifecycle ? [{ label: '入职待办', value: r => r.onboarding_pending ?? '—' }, { label: '培训过期', value: r => r.training_expired ?? '—' }] : []),
    ...(canVacation ? [{ label: '年假余额', value: r => r.vacation_remaining == null ? '—' : r.vacation_remaining + ' 天' }] : []),
    ...(canTime ? [{ label: '工时检查', value: r => hoursCheck(r.contract_hours_review) }] : []),
    { label: '许可状态', value: r => permitLabel(r.work_authorization_status) },
    ...(isHRList ? [{ label: '资料', value: r => profileText(r.profile_missing) }] : []),
  ];
  const navigate = useNavigate();
  const [reminders, setReminders] = useState([]);
  useEffect(() => {
    if (isHR) api('/api/v1/personnel/reminders?days=45', { token }).then(setReminders).catch(() => {});
  }, [token, isHR]);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const rows = await api(`/api/v1/employees?q=${encodeURIComponent(search)}&status=${encodeURIComponent(filterStatus)}&limit=5000`, { token });
      if (hasPermission(user, 'hr.roster.read')) {
        const hrRows = await api(`/api/v1/hr/roster?status=${encodeURIComponent(filterStatus)}`, { token }).catch(() => []);
        const extra = new Map(hrRows.map(row => [row.id, row]));
        setEmps(rows.map(row => ({ ...row, ...(extra.get(row.id) || {}) })));
      } else {
        setEmps(rows);
      }
    } finally {
      setLoading(false);
    }
  }, [token, search, filterStatus, user]);

  useEffect(() => { load(); }, [load]);
  const [positions, setPositions] = useState([]);   // 职位表 (docs/花名册主数据与出入口.md): the roster picks from it
  useEffect(() => { api('/api/v1/org/meta', { token }).then(m => { setDepartments(m.department_tree || []); setPositions(m.positions || []); }).catch(() => {}); }, [token]);
  // The warehouses a person can belong to come from the warehouse list. Until 2026-11-20 this form offered ten codes
  // written into the page, so a site opened later could not be chosen here (found by the patrol).
  const [sites, setSites] = useState([]);
  useEffect(() => { api('/api/v1/warehouses?limit=1000', { token }).then(rows => setSites((rows || []).filter(w => w.site_type !== 'office' && w.status !== 'inactive'))).catch(() => {}); }, [token]);

  const openNew = async () => {
    // Default to the statutory minimum wage that applies today (MiLoG); never hard-code it.
    const floor = await api('/api/v1/employees/minimum-wage', { token }).then(r => r.hourly_rate).catch(() => 13.9);
    setForm({ biz_line:'渊博',source_type:'own',grade:'P1',settlement_type:'hourly',hourly_rate:floor,min_wage:floor,status:'active',account_username:'',account_password:'',account_lang:'zh' });
    setEditModal('new');
  };
  const openEdit = (e) => { setForm({ ...e }); setEditModal(e.id); };

  const save = async () => {
    if (editModal === 'new') {
      if (form.account_username?.trim() && !/^[a-z0-9]{3,30}$/i.test(form.account_username.trim())) { showToast('用户名只能用字母和数字（3–30 位）', 'err'); return; }
      if (!form.account_password || form.account_password.length < 8) { showToast('初始密码至少 8 位', 'err'); return; }
    }
    let created = null;
    try {
      if (editModal === 'new') {
        created = await api('/api/v1/employees', { method:'POST', body:form, token });
      } else {
        const body = Object.fromEntries(CARD_FIELDS.filter(key => key in form).map(key => [key, form[key] === '' ? null : form[key]]));
        created = await api(`/api/v1/employees/${editModal}`, { method:'PUT', body, token });
      }

      setEditModal(null);
      if (editModal === 'new' && created?.id && isHR) navigate(`/employees/${created.id}?tab=basic`);   // F-29: go on with the personnel data
      load();
      // 账号角色跟着职位走 (decision B): applied, or waiting for 管理员 / 董事长 to confirm an office role (one toast)
      const change = created?.role_change;
      showToast(editModal === 'new'
        ? `员工档案和工人登录账号已创建${created?.account_username ? `：用户名 ${created.account_username}（也可以用工号 ${created.emp_no || ''} 登录）` : ''}`
          + (change?.status === 'pending' ? ` · 账号角色待确认 · ${roleLabel(change.to)}` : change?.status === 'applied' ? ` · 账号角色已改为 · ${roleLabel(change.to)}` : '')
        : change?.status === 'pending' ? `员工已更新 · 账号角色待确认 · ${roleLabel(change.to)}`
        : change?.status === 'applied' ? `员工已更新 · 账号角色已改为 · ${roleLabel(change.to)}` : '员工已更新');
    } catch (e) {
      showToast(e.message, 'err');
    }
  };

  return (
    <div>
      <div className="ab">
        <input className="si" placeholder={t('emp.search')} value={search}
          onChange={e => setSearch(e.target.value)} />
        {[['','c.all'],['active','emp.status_active'],['inactive','emp.status_left']].map(([s, tk]) => (
          <button key={s} className={`fb ${filterStatus===s?'on':''}`} onClick={() => setFilterStatus(s)}>
            {t(tk)}
          </button>
        ))}
        <div className="ml" style={{ display: 'flex', gap: 6 }}>
          <button className="b bgh" onClick={() => { const m = new Date().toISOString().slice(0, 7); setDm({ title: `出勤与缺勤成本 · ${m}`, path: `/api/v1/personnel/attendance-cost?month=${m}`,
            labels: { month: '月份', counted_until: '统计到', employees: '每个人', summary: '合计', employee_id: null, employee: '姓名', emp_no: '工号', warehouse: '仓库', grade: '等级', scheduled_days: '应出勤', attended_days: '出勤', no_show_days: '缺勤', attendance_rate: '出勤率 %', paid_absence_cost: '缺勤成本 €', late_paperwork_days: '漏工时单天数' },
            hint: '本月到今天为止：应出勤天数、实际打卡、无请假缺勤及按时薪估算的成本；漏工时单 = 打了卡但没有工时记录。' }); }}>出勤成本</button>
          <button className="b bgh" onClick={() => setDm({ title: '晋升标准 P1–P9', path: '/api/v1/personnel/promotion-standards', keyLabel: '等级',
            labels: { title: '岗位', minimum_months: '最短任职（月）', requirements: '条件' } })}>晋升标准</button>
          {canEdit && <button className="b bga" onClick={openNew}>{t('emp.new')}</button>}
        </div>
      </div>

      {reminders.length > 0 && (
        <div className="mz-card" style={{ marginBottom: 12, padding: '10px 14px' }}>
          <div className="mz-hint" style={{ marginBottom: 6, color: 'var(--og)' }}>45 天内到期提醒（{reminders.length}）</div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px 16px' }}>
            {reminders.slice(0, 12).map((r, i) => (
              <button key={i} className="mz-link" style={{ fontSize: 12, color: 'var(--tx2)' }} onClick={() => navigate(`/employees/${r.employee_id}`)}>
                <span className="mz-num">{r.date}</span> · {r.employee} · {{ contract_end: '合同到期', probation_end: '试用期结束', document_expiry: '证件到期' }[r.kind]}{r.kind === 'document_expiry' ? `（${r.ref}）` : ''}
              </button>
            ))}
            {reminders.length > 12 && <span className="mz-muted">…还有 {reminders.length - 12} 条</span>}
          </div>
        </div>
      )}

      <ListToolbar
        lt={lt}
        title="员工花名册"
        columns={COLS}
        token={token}
        dateLabel="入职日期"
        hideExport
        extra={hasPermission(user, 'employees.export') && (
          <button className="mz-btn mz-btn-s" onClick={() => downloadUrl(`/api/v1/employees/export?status=${encodeURIComponent(filterStatus)}`, token, 'employees.csv')}>导出 CSV</button>
        )}
      />
      {loading ? <Loading /> : (
        <div className="tw"><div className="ts"><table>
          <thead><tr>
            <th>{t('emp.col_id')}</th><th>{t('emp.col_name')}</th><th>{t('emp.col_biz')}</th>
            <th>{t('emp.col_wh')}</th><th>部门</th><th>{t('emp.col_pos')}</th><th>{t('emp.col_grade')}</th>
            <th>{t('emp.col_src')}</th>{canComp && <th>{t('emp.col_rate')}</th>}
            <th>{t('emp.col_status')}</th><th>{t('emp.col_join')}</th>
            {canLifecycle && <><th>入职待办</th><th>培训</th></>}
            {canVacation && <th>年假余额</th>}
            {canTime && <th>工时检查</th>}
            <th>许可状态</th>
            {isHR && <th>资料</th>}
            {canEdit && <th></th>}
          </tr></thead>
          <tbody>{lt.rows.map(e => (
            <tr key={e.id}>
              <td className="mn gn">{e.id}</td>
              <td className="fw6">{isHR ? <button className="mz-link" style={{ fontWeight: 600, color: 'var(--ac2)' }} onClick={() => navigate(`/employees/${e.id}`)}>{e.name}</button> : e.name}</td>
              <td><StatusBadge value={e.biz_line} /></td>
              <td>{e.primary_warehouse}</td>
              <td>{e.department || '—'}</td>
              <td>{e.position}</td>
              <td><span style={{ color:'var(--pp)',fontWeight:600 }}>{e.grade}</span></td>
              <td><StatusBadge value={e.source_type} /></td>
              {canComp && <td className="mn">€{fmt(e.hourly_rate)}/h</td>}
              <td><StatusBadge value={e.status} /></td>
              <td className="tm">{e.join_date}</td>
              {canLifecycle && <><td>{e.onboarding_pending == null ? '—' : e.onboarding_pending + ' 项'}</td><td>{e.training_expired == null ? '—' : e.training_expired + ' 过期'}</td></>}
              {canVacation && <td>{e.vacation_remaining == null ? '—' : e.vacation_remaining + ' 天'}</td>}
              {canTime && <td>{hoursCheck(e.contract_hours_review)}</td>}
              <td>{permitLabel(e.work_authorization_status)}</td>
              {isHR && <td title={(e.profile_missing || []).join('、')}>{profileText(e.profile_missing)}</td>}
              {canEdit && <td style={{ whiteSpace:'nowrap' }}>
                {isHR && <button className="b bgh" onClick={() => navigate(`/employees/${e.id}`)}>档案</button>}{' '}
                <button className="b bgh" onClick={() => openEdit(e)}>{t('c.edit')}</button></td>}
            </tr>
          ))}</tbody>
        </table></div></div>
      )}

      {editModal && (
        <Modal
          title={editModal === 'new' ? t('emp.add_title') : t('emp.edit_title')}
          onClose={() => setEditModal(null)}
          footer={<>
            <button className="b bgh" onClick={() => setEditModal(null)}>{t('c.cancel')}</button>
            <button className="b bga" onClick={save}>{t('c.save')}</button>
          </>}
        >
          <div className="fr">
            <div className="fg"><label className="fl">{t('emp.f_name')}</label>
              <input className="fi" value={form.name||''} onChange={e => setForm({...form,name:e.target.value})} /></div>
            <div className="fg"><label className="fl">{t('emp.f_phone')}</label>
              <input className="fi" value={form.phone||''} onChange={e => setForm({...form,phone:e.target.value})} /></div>
            {editModal === 'new' && <>
              <div className="fg"><label className="fl">工人登录用户名（可不填）</label>
                <input className="fi" value={form.account_username||''} placeholder="不填就用姓名拼写（如 annamueller）" maxLength={30}
                  autoCapitalize="none" autoCorrect="off" spellCheck={false}
                  onChange={e => setForm({...form,account_username:e.target.value.trim().toLowerCase()})} /></div>
              <div className="fg"><label className="fl">工人初始登录密码 *</label>
                <input className="fi" type="password" value={form.account_password||''} placeholder="至少 8 位" required minLength={8} maxLength={72}
                  onChange={e => setForm({...form,account_password:e.target.value})} /></div>
              <div className="fg"><label className="fl">本人看的语言</label>
                <select className="fsl" value={form.account_lang||'zh'} onChange={e => setForm({...form,account_lang:e.target.value})}>
                  {LANG_OPTIONS.map(([code, label]) => <option key={code} value={code}>{label}</option>)}
                </select></div>
              <div className="fg ful mz-hint">用户名只用字母和数字（3–30 位），不要符号；不填就用姓名拼写（Anna Müller → annamueller）。工人登录时填用户名、工号（横线可以不打）或邮箱（档案里填了邮箱以后）都可以，不分大小写。系统只保存密码哈希，员工账号会自动绑定到工号。</div>
            </>}
            <div className="fg"><label className="fl">{t('emp.f_biz')}</label>
              <select className="fsl" value={form.biz_line||'渊博'} onChange={e => setForm({...form,biz_line:e.target.value})}>
                <option>渊博</option><option>579</option>
              </select></div>
            <div className="fg"><label className="fl">层级</label>
              <select className="fsl" value={form.org_tier||''} onChange={e => setForm({...form, org_tier: e.target.value,
                  ...(['office', 'region'].includes(e.target.value) ? { primary_warehouse: '' } : {})})}>
                <option value="">按登录帐号的角色</option>
                <option value="office">办公室序列（无片区、无仓库）</option>
                <option value="region">片区序列（区域经理，归属片区）</option>
                <option value="site">现场序列（归属仓库）</option>
              </select></div>
            <div className="fg"><label className="fl">部门</label>
              <select className="fsl" value={form.department||''} onChange={e => setForm({...form, department: e.target.value})}>
                <option value="">未分配</option>
                {departments.map(d => <option key={d.id} value={d.name}>{'\u3000'.repeat(d.depth || 0)}{d.name}</option>)}
                {form.department && !departments.some(d => d.name === form.department) && <option value={form.department}>{form.department}</option>}
              </select></div>
            {!['office', 'region'].includes(form.org_tier) && <div className="fg"><label className="fl">{t('emp.f_wh')}</label>
              <select className="fsl" value={form.primary_warehouse||''} onChange={e => setForm({...form,primary_warehouse:e.target.value})}>
                <option value="">-</option>{sites.map(w => <option key={w.code} value={w.code}>{w.code} · {w.name}</option>)}
                {form.primary_warehouse && !sites.some(w => w.code === form.primary_warehouse) && <option value={form.primary_warehouse}>{form.primary_warehouse}</option>}
              </select></div>}
            <div className="fg"><label className="fl">{t('emp.f_pos')}</label>
              <select className="fsl" value={form.position||''} onChange={e => {
                  // the position brings its 组织层级; office / region records have no warehouse
                  const tier = positions.find(p => p.name === e.target.value)?.tier;
                  setForm({ ...form, position: e.target.value, ...(tier ? { org_tier: tier } : {}),
                    ...(['office', 'region'].includes(tier) ? { primary_warehouse: '' } : {}) });
                }}>
                <option value="">未填</option>
                {[['office', '办公室序列'], ['region', '片区序列'], ['site', '现场序列']].map(([tier, label]) => {
                  const list = positions.filter(p => p.tier === tier);
                  return list.length ? <optgroup key={tier} label={uiText(label)}>{list.map(p => <option key={p.id} value={p.name}>{p.name}</option>)}</optgroup> : null;
                })}
                {form.position && !positions.some(p => p.name === form.position) && <option value={form.position}>{form.position}</option>}
              </select></div>
            <div className="fg"><label className="fl">{t('emp.f_grade')}</label>
              <select className="fsl" value={form.grade||'P1'} onChange={e => setForm({...form,grade:e.target.value})}>
                {GRADES.map(g => <option key={g}>{g}</option>)}
              </select></div>
            <div className="fg"><label className="fl">{t('emp.f_src')}</label>
              <select className="fsl" value={form.source_type||'own'} onChange={e => setForm({...form,source_type:e.target.value})}>
                <option value="own">{t('emp.src_own')}</option>
                <option value="supplier">{t('emp.src_sup')}</option>
              </select></div>
            <div className="fg"><label className="fl">{t('emp.f_rate')}</label>
              {editModal === 'new'
                ? <input className="fi" type="number" step="0.5" value={form.hourly_rate||''} min={form.min_wage||0}
                  onChange={e => setForm({...form,hourly_rate:+e.target.value})} />
                : <div className="mz-hint" style={{ paddingTop: 9 }}>€{fmt(form.hourly_rate)}/h（请通过人事档案中的调薪审批变更）</div>}
            </div>
            <div className="fg"><label className="fl">{t('emp.f_settle')}</label>
              <select className="fsl" value={form.settlement_type||'hourly'} onChange={e => setForm({...form,settlement_type:e.target.value})}>
                <option value="hourly">按小时 (Hourly)</option>
                <option value="piece">按件 (Piece)</option>
                <option value="container">按柜 (Container)</option>
              </select></div>
            <div className="fg ful mz-hint">合同工时请在员工档案的正式劳动合同中维护；此处员工卡片不保存合同工时。</div>
            <div className="fg"><label className="fl">{t('emp.f_nationality')}</label>
              <input className="fi" value={form.nationality||''} onChange={e => setForm({...form,nationality:e.target.value})} /></div>
            <div className="fg"><label className="fl">安全鞋码 Schuhgröße（如 EU 42）</label>
              <input className="fi" maxLength="12" value={form.shoe_size||''} onChange={e => setForm({...form,shoe_size:e.target.value})} /></div>
            <div className="fg"><label className="fl">{t('emp.f_join')}</label>
              <input className="fi" type="date" value={form.join_date||''} onChange={e => setForm({...form,join_date:e.target.value})} /></div>
            <div className="fg"><label className="fl">{t('emp.f_tax')}</label>
              <select className="fsl" value={form.tax_mode||'我方报税'} onChange={e => setForm({...form,tax_mode:e.target.value})}>
                <option>我方报税</option><option>供应商报税</option>
              </select></div>
            <div className="fg ful"><label className="fl">住址 Anschrift（用于合同）</label>
              <input className="fi" value={form.address||''} onChange={e => setForm({...form,address:e.target.value})} /></div>
            <div className="fg ful"><label className="fl">{t('emp.f_notes')}</label>
              <textarea className="fta" value={form.notes||''} onChange={e => setForm({...form,notes:e.target.value})} /></div>
          </div>
        </Modal>
      )}
      {dm && <DataModal token={token} {...dm} onClose={() => setDm(null)} />}
    </div>
  );
}
