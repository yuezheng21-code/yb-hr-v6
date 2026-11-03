import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { Loading } from '../components/Spinner.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';

const today = () => {
  const now = new Date();
  return [now.getFullYear(), String(now.getMonth() + 1).padStart(2, '0'), String(now.getDate()).padStart(2, '0')].join('-');
};
const freshForm = () => ({
  employee_id: '', work_package_id: '', employer_type: 'our_company', supplier_id: '',
  project_duration: 'ongoing', effective_from: today(), effective_until: '',
  planned_weekly_hours: '0', status: 'planned', notes: '',
});
const dateText = value => value ? String(value).slice(0, 10) : '';
const fieldStyle = {
  width: '100%', minHeight: 42, boxSizing: 'border-box', borderRadius: 10,
  border: '1px solid var(--bd)', background: 'var(--bg)', color: 'var(--tx)',
  padding: '9px 11px', font: 'inherit',
};
const labelStyle = { display: 'grid', gap: 6, color: 'var(--tx2)', fontSize: 12, fontWeight: 700 };
const cardStyle = {
  background: 'var(--bg2)', border: '1px solid var(--bd)', borderRadius: 16,
  boxShadow: '0 8px 24px rgba(40, 55, 66, .06)', padding: 18, marginBottom: 16,
};
const buttonStyle = {
  border: 0, borderRadius: 11, background: 'var(--ac)', color: 'var(--accent-ink, #263846)',
  minHeight: 42, padding: '0 16px', fontWeight: 800, cursor: 'pointer',
};
const secondaryStyle = {
  border: '1px solid var(--bd)', borderRadius: 10, background: 'var(--bg2)',
  color: 'var(--tx)', minHeight: 38, padding: '0 12px', fontWeight: 700, cursor: 'pointer',
};
const statusOptions = [
  ['planned', '待开始'], ['active', '执行中'], ['completed', '已完成'], ['cancelled', '已取消'],
];
const employerLabel = value => value === 'subcontractor' ? '分包商雇主' : '我方雇主';
const durationLabel = value => value === 'short_term' ? '短期项目派工' : '长期项目';
const statusLabel = value => statusOptions.find(item => item[0] === value)?.[1] || value;

function Field({ label, children }) {
  return <label style={labelStyle}><span>{label}</span>{children}</label>;
}
function Input({ type = 'text', value, onChange, required = false, min, max, step, placeholder }) {
  return <input style={fieldStyle} type={type} value={value ?? ''} onChange={onChange} required={required} min={min} max={max} step={step} placeholder={placeholder} />;
}
function Select({ value, onChange, options, required = false, placeholder = '请选择' }) {
  return (
    <select style={fieldStyle} value={value ?? ''} onChange={onChange} required={required}>
      <option value="">{placeholder}</option>
      {options.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
    </select>
  );
}
function AssignmentsTable({ rows, onSelect, empty }) {
  const columns = [
    ['emp', '人员', row => row.employee_name + ' · ' + row.emp_no],
    ['package', '工作包 / 仓库', row => row.package_name + ' · ' + row.warehouse_code],
    ['service', '服务线', row => row.service_line || '—'],
    ['employer', '雇主', row => employerLabel(row.employer_type)],
    ['period', '派工期限', row => dateText(row.effective_from) + ' — ' + (dateText(row.effective_until) || '长期')],
    ['hours', '计划周工时', row => Number(row.planned_weekly_hours || 0).toFixed(2)],
    ['duration', '项目周期', row => durationLabel(row.project_duration)],
    ['status', '状态', row => statusLabel(row.status)],
  ];
  return (
    <div style={{ overflowX: 'auto', border: '1px solid var(--bd)', borderRadius: 12 }}>
      <table style={{ width: '100%', minWidth: 880, borderCollapse: 'collapse', fontSize: 13 }}>
        <thead><tr>{columns.map(([key, label]) => <th key={key} style={{ textAlign: 'left', padding: '10px 12px', background: 'var(--bg)', color: 'var(--tx2)', borderBottom: '1px solid var(--bd)', whiteSpace: 'nowrap' }}>{label}</th>)}</tr></thead>
        <tbody>
          {rows.length === 0
            ? <tr><td colSpan={columns.length} style={{ padding: 18, textAlign: 'center', color: 'var(--tx3)' }}>{empty}</td></tr>
            : rows.map(row => <tr key={row.id} onClick={() => onSelect?.(row)} style={{ cursor: onSelect ? 'pointer' : 'default' }}>
              {columns.map(([key, , render]) => <td key={key} style={{ padding: '10px 12px', color: 'var(--tx)', borderBottom: '1px solid var(--bd)', whiteSpace: 'nowrap' }}>{render(row)}</td>)}
            </tr>)}
        </tbody>
      </table>
    </div>
  );
}

// which scope types each appointment role may use (backend staffing.SCOPE_TARGET_TYPES)
export const SCOPE_TYPES_BY_ROLE = {
  regional_manager: [['region', '区域'], ['customer', '甲方客户']],
  warehouse_manager: [['customer', '甲方客户'], ['warehouse', '仓库']],
  team_leader: [['work_package', '工作包']],
};
const scopeTypeLabel = row => (row.scope_type === 'customer' && row.region_code ? '甲方 ∩ 片区'
  : { region: '区域', customer: '甲方', warehouse: '仓库', work_package: '工作包' }[row.scope_type] || row.scope_type);
const freshScopeForm = () => ({
  user_id: '', staff_role: 'regional_manager', scope_type: 'region', target: '', region_code: '',
  effective_from: today(), effective_until: '',
});

function StaffScopeAssignmentsPanel({ token, user }) {
  const [data, setData] = useState(null);
  const [form, setForm] = useState(freshScopeForm());
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const canManage = ['admin', 'hr'].includes(user?.role);

  async function reload() {
    setError('');
    setLoading(true);
    try {
      setData(await api('/api/v1/staffing/scope-master-data', { token }));
    } catch (err) {
      setError(err.message || '读取组织任命失败');
    } finally {
      setLoading(false);
    }
  }
  useEffect(() => { reload(); }, [token]);

  const scopeTypeOptions = SCOPE_TYPES_BY_ROLE[form.staff_role] || SCOPE_TYPES_BY_ROLE.team_leader;
  // 甲方 ∩ 片区: the regions this customer's linked warehouses are in (scope-master-data customers[].zones)
  const customerZones = form.scope_type === 'customer'
    ? ((data?.customers || []).find(item => String(item.id) === String(form.target))?.zones || [])
    : [];
  const targetOptions = form.scope_type === 'region'
    ? (data?.regions || []).map(item => [item.code, item.name])
    : form.scope_type === 'customer'
      ? (data?.customers || []).map(item => [String(item.id), item.name])
      : form.scope_type === 'warehouse'
        ? (data?.warehouses || []).map(item => [item.code, item.name + ' · ' + item.code])
        : (data?.work_packages || []).map(item => [
          String(item.id), item.package_no + ' · ' + item.name + ' · ' + item.warehouse_code,
        ]);

  async function submit(event) {
    event.preventDefault();
    setSaving(true);
    setError('');
    try {
      await api('/api/v1/staffing/scope-assignments', {
        method: 'POST', token,
        body: {
          ...form,
          user_id: Number(form.user_id),
          region_code: form.scope_type === 'customer' && form.region_code ? form.region_code : null,
          effective_until: form.effective_until || null,
        },
      });
      setNotice('组织任命已建立，生效范围会用于经理账号的数据过滤');
      window.setTimeout(() => setNotice(''), 4000);
      setForm(freshScopeForm());
      await reload();
    } catch (err) {
      setError(err.message || '保存组织任命失败');
    } finally {
      setSaving(false);
    }
  }

  async function closeAssignment(row) {
    const isFuture = dateText(row.effective_from) > today();
    try {
      setError('');
      await api('/api/v1/staffing/scope-assignments/' + row.id, {
        method: 'PUT', token,
        body: {
          status: isFuture ? 'cancelled' : 'ended',
          effective_until: isFuture ? dateText(row.effective_from) : today(),
        },
      });
      setNotice(isFuture ? '未开始的任命已取消' : '任命已结束');
      window.setTimeout(() => setNotice(''), 3500);
      await reload();
    } catch (err) {
      setError(err.message || '更新任命失败');
    }
  }

  const staffRoleLabel = value => ({
    regional_manager: '区域经理',
    warehouse_manager: '驻仓经理',
    team_leader: '驻仓组长',
  }[value] || value);
  const statusText = value => ({
    active: '有效',
    ended: '已结束',
    cancelled: '已取消',
  }[value] || value);

  return (
    <section style={cardStyle}>
      <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
        <div>
          <h2 style={{ margin: '0 0 5px', color: 'var(--tx)', fontSize: 17 }}>组织任命与数据范围</h2>
          <div style={{ color: 'var(--tx2)', fontSize: 12 }}>
            区域经理管区域或某个甲方（可限一个片区）、驻仓经理管客户或仓库、组长管工作包；按甲方任命时可以再限一个片区（甲方 ∩ 片区），只管这个甲方在该片区的仓，同一甲方分给几个人就任命几条。多个任命按范围合并，并与账号旧绑定取交集；没有有效任命时按账号绑定，两者都没有则看不到任何仓库。
            组长在工作包所在的仓库做现场操作（点名、派工、现场平板、工牌、看板），但只能操作派驻到自己工作包的人和这个工作包的任务。
            任命变化当天生效，结束后进入客户仓 WMS 的权限会一并收回。
          </div>
        </div>
        <button style={secondaryStyle} type="button" onClick={reload} disabled={loading}>刷新任命</button>
      </div>
      {error && <div role="alert" style={{ ...cardStyle, marginTop: 14, color: '#a43521', borderColor: '#d88873' }}>{error}</div>}
      {notice && <div role="status" style={{ ...cardStyle, marginTop: 14, color: '#257044', borderColor: '#77b68c' }}>{notice}</div>}
      {canManage && <form onSubmit={submit} style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 12, marginTop: 16 }}>
        <Field label="经理账号">
          <Select value={form.user_id} required onChange={event => setForm({ ...form, user_id: event.target.value })} options={(data?.staff_users || []).map(item => [String(item.id), item.display_name + ' · ' + ({ mgr: '运营经理', wh: '仓管', regional_manager: '区域经理', warehouse_manager: '驻仓经理', team_leader: '驻仓组长' }[item.role] || item.role)])} placeholder={data?.staff_users?.length ? '选择账号' : '暂无可任命账号'} />
        </Field>
        <Field label="组织职责">
          <Select value={form.staff_role} required onChange={event => {
            const role = event.target.value;
            const types = SCOPE_TYPES_BY_ROLE[role] || SCOPE_TYPES_BY_ROLE.team_leader;
            setForm({ ...form, staff_role: role, scope_type: types[0][0], target: '', region_code: '' });
          }} options={[
            ['regional_manager', '区域经理'],
            ['warehouse_manager', '驻仓经理'],
            ['team_leader', '驻仓组长'],
          ]} />
        </Field>
        <Field label="任命范围">
          <Select value={form.scope_type} required onChange={event => setForm({ ...form, scope_type: event.target.value, target: '', region_code: '' })} options={scopeTypeOptions} />
        </Field>
        <Field label="范围对象">
          <Select value={form.target} required onChange={event => setForm({ ...form, target: event.target.value, region_code: '' })} options={targetOptions} placeholder={targetOptions.length ? '选择范围' : '当前没有可选范围'} />
        </Field>
        {form.scope_type === 'customer' && <Field label="限片区（可选）">
          <Select value={form.region_code} onChange={event => setForm({ ...form, region_code: event.target.value })}
            options={customerZones.map(zone => [zone, zone])}
            placeholder={!form.target ? '先选甲方' : customerZones.length ? '不限片区（这个甲方的全部仓）' : '这个甲方的仓都没填片区'} />
          <span style={{ fontWeight: 400, color: 'var(--tx3)', fontSize: 11 }}>只管这个甲方在该片区的仓</span>
        </Field>}
        <Field label="生效日期"><Input type="date" required value={form.effective_from} onChange={event => setForm({ ...form, effective_from: event.target.value })} /></Field>
        <Field label="结束日期（可空）"><Input type="date" value={form.effective_until} onChange={event => setForm({ ...form, effective_until: event.target.value })} /></Field>
        <div style={{ display: 'flex', gap: 8, alignItems: 'end' }}>
          <button style={buttonStyle} disabled={saving || loading || !data?.staff_users?.length}>
            {saving ? '保存中…' : '建立任命'}
          </button>
        </div>
      </form>}
      {!canManage && <div style={{ marginTop: 14, color: 'var(--tx2)', fontSize: 12 }}>这里只显示分配给当前账号的组织范围，修改请联系人事或系统管理员。</div>}
      <div style={{ overflowX: 'auto', border: '1px solid var(--bd)', borderRadius: 12, marginTop: 16 }}>
        <table style={{ width: '100%', minWidth: 760, borderCollapse: 'collapse', fontSize: 13 }}>
          <thead><tr>{['账号', '职责', '范围', '生效期间', '状态', ...(canManage ? ['操作'] : [])].map(label => (
            <th key={label} style={{ textAlign: 'left', padding: '10px 12px', background: 'var(--bg)', color: 'var(--tx2)', borderBottom: '1px solid var(--bd)', whiteSpace: 'nowrap' }}>{label}</th>
          ))}</tr></thead>
          <tbody>
            {(data?.assignments || []).length === 0
              ? <tr><td colSpan={canManage ? 6 : 5} style={{ padding: 18, textAlign: 'center', color: 'var(--tx3)' }}>
                {loading ? '读取中…' : '当前没有组织任命记录'}
              </td></tr>
              : data.assignments.map(row => <tr key={row.id}>
                <td style={{ padding: '10px 12px', borderBottom: '1px solid var(--bd)', color: 'var(--tx)' }}>{row.user_name}</td>
                <td style={{ padding: '10px 12px', borderBottom: '1px solid var(--bd)', color: 'var(--tx)' }}>{staffRoleLabel(row.staff_role)}</td>
                <td style={{ padding: '10px 12px', borderBottom: '1px solid var(--bd)', color: 'var(--tx)' }}>{row.target_label} · {scopeTypeLabel(row)}</td>
                <td style={{ padding: '10px 12px', borderBottom: '1px solid var(--bd)', color: 'var(--tx)', whiteSpace: 'nowrap' }}>{dateText(row.effective_from)} — {dateText(row.effective_until) || '长期'}</td>
                <td style={{ padding: '10px 12px', borderBottom: '1px solid var(--bd)', color: 'var(--tx)' }}>{statusText(row.status)}</td>
                {canManage && <td style={{ padding: '10px 12px', borderBottom: '1px solid var(--bd)' }}>
                  {row.status === 'active' && <button style={secondaryStyle} type="button" onClick={() => closeAssignment(row)}>
                    {dateText(row.effective_from) > today() ? '取消任命' : '结束任命'}
                  </button>}
                </td>}
              </tr>)}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export default function StaffingAssignments({ token, user }) {
  const [data, setData] = useState(null);
  const [form, setForm] = useState(freshForm());
  const [editingId, setEditingId] = useState(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const canWrite = ['admin', 'hr', 'mgr'].includes(user?.role);
  const navigate = useNavigate();

  async function reload() {
    setLoading(true);
    setError('');
    try {
      setData(await api('/api/v1/staffing/master-data', { token }));
    } catch (err) {
      setError(err.message || '读取派工数据失败');
    } finally {
      setLoading(false);
    }
  }
  useEffect(() => { reload(); }, [token]);

  const employees = data?.employees || [];
  const packages = data?.work_packages || [];
  const suppliers = data?.suppliers || [];
  const assignments = data?.assignments || [];
  const employeeOptions = employees
    .filter(employee => (employee.status === 'active' || Number(form.employee_id) === employee.id)
      && (form.employer_type === 'our_company'
        ? employee.source_type === 'own' && !employee.supplier_id
        : employee.source_type === 'supplier' && Number(employee.supplier_id) === Number(form.supplier_id)))
    .map(employee => [String(employee.id), employee.name + ' · ' + employee.emp_no]);
  const packageOptions = packages.map(item => [String(item.id), item.package_no + ' · ' + item.name + ' · ' + item.warehouse_code]);

  function reset() {
    setForm(freshForm());
    setEditingId(null);
  }
  function edit(row) {
    setForm({
      employee_id: String(row.employee_id),
      work_package_id: String(row.work_package_id),
      employer_type: row.employer_type,
      supplier_id: row.supplier_id ? String(row.supplier_id) : '',
      project_duration: row.project_duration,
      effective_from: dateText(row.effective_from),
      effective_until: dateText(row.effective_until),
      planned_weekly_hours: String(row.planned_weekly_hours ?? 0),
      status: row.status,
      notes: row.notes || '',
    });
    setEditingId(row.id);
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  async function submit(event) {
    event.preventDefault();
    setSaving(true);
    setError('');
    const body = {
      ...form,
      employee_id: Number(form.employee_id),
      work_package_id: Number(form.work_package_id),
      supplier_id: form.employer_type === 'subcontractor' ? Number(form.supplier_id) : null,
      effective_until: form.effective_until || null,
      planned_weekly_hours: Number(form.planned_weekly_hours || 0),
      notes: form.notes || null,
    };
    try {
      await api('/api/v1/staffing/assignments' + (editingId ? '/' + editingId : ''), {
        method: editingId ? 'PUT' : 'POST', token, body,
      });
      setNotice(editingId ? '派工已更新' : '派工已建立');
      window.setTimeout(() => setNotice(''), 3500);
      reset();
      await reload();
    } catch (err) {
      setError(err.message || '派工保存失败');
    } finally {
      setSaving(false);
    }
  }

  if (loading && !data) return <Loading />;
  const live = assignments.filter(row => ['planned', 'active'].includes(row.status));
  const steps = [
    { label: '工作包', sub: packages.length ? `${packages.length} 个可派` : '还没有', state: packages.length ? 'done' : 'cur',
      help: '先在「客户合同与工作包」把甲方和仓库关联、建合同和工作包；派工只能挂在工作包上。', onClick: () => navigate('/delivery-setup') },
    { label: '建立派工', sub: live.length ? `${live.length} 条待开始 / 执行中` : '还没有', state: live.length ? 'done' : packages.length ? 'cur' : 'todo',
      help: '选人员和工作包、起止日期和计划周工时。短期项目必须填结束日期。派工生效当天，这个人就能在工作包所在的仓打卡、进它的 WMS；结束、取消或缩短后，WMS 权限当天收回。' },
    { label: '组织任命', state: 'todo',
      help: '在下面「组织任命与数据范围」给经理和组长定范围：区域、甲方（可限一个片区，甲方 ∩ 片区）、仓库或工作包。任命决定他们能看到、能管哪些仓，以及进 WMS 的权限。' },
    { label: '现场作业', state: live.length ? 'cur' : 'todo', help: '现场派工、打卡、计件；工时和作业记录按工作包入账。', onClick: () => navigate('/site-dispatch') },
  ];
  return (
    <div style={{ maxWidth: 1320, margin: '0 auto', padding: '8px 0 28px' }}>
      <ProcessGuide title="驻场编制的流程" page="驻场编制" path="/staffing" token={token} steps={steps}
        facts={{ 可派工作包: packages.length, 派工记录: assignments.length, 待开始或执行中: live.length }} />
      <div style={{ display: 'flex', justifyContent: 'space-between', gap: 16, alignItems: 'flex-start', flexWrap: 'wrap', marginBottom: 18 }}>
        <div>
          <div style={{ color: 'var(--ac)', fontSize: 11, fontWeight: 900, letterSpacing: 1.5 }}>PEOPLE · PACKAGE · SCOPE</div>
          <h1 style={{ margin: '6px 0', color: 'var(--tx)', fontSize: 25 }}>驻场编制</h1>
          <div style={{ color: 'var(--tx2)', fontSize: 13 }}>派工归属到合同工作包；短期项目派工与员工雇佣类别分开记录。</div>
        </div>
        <button style={secondaryStyle} onClick={reload} disabled={loading}>刷新数据</button>
      </div>
      {error && <div role="alert" style={{ ...cardStyle, color: '#a43521', borderColor: '#d88873' }}>{error}</div>}
      {notice && <div role="status" style={{ ...cardStyle, color: '#257044', borderColor: '#77b68c' }}>{notice}</div>}

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: 12, marginBottom: 16 }}>
        {[
          ['可见人员', employees.length],
          ['可派工作包', packages.length],
          ['当前派工记录', assignments.length],
          ['短期派工', assignments.filter(row => row.project_duration === 'short_term').length],
        ].map(([label, value]) => <div key={label} style={{ ...cardStyle, marginBottom: 0, padding: 14 }}>
          <div style={{ fontSize: 12, color: 'var(--tx2)' }}>{label}</div>
          <div style={{ marginTop: 5, color: 'var(--tx)', fontSize: 24, fontWeight: 900 }}>{value}</div>
        </div>)}
      </div>

      {canWrite && <section style={cardStyle}>
        <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
          <div>
            <h2 style={{ margin: '0 0 5px', color: 'var(--tx)', fontSize: 17 }}>{editingId ? '编辑派工' : '建立派工'}</h2>
            <div style={{ color: 'var(--tx2)', fontSize: 12 }}>不在本表采集工资单价、证件或家庭地址。分包人员只按所选供应商归属校验。</div>
          </div>
          {editingId && <button style={secondaryStyle} type="button" onClick={reset}>退出编辑</button>}
        </div>
        <form onSubmit={submit} style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))', gap: 12, marginTop: 16 }}>
          <Field label="雇主/人员来源">
            <Select value={form.employer_type} required onChange={event => setForm({
              ...form, employer_type: event.target.value, employee_id: '', supplier_id: '',
            })} options={[['our_company', '我方员工'], ['subcontractor', '分包商人员']]} />
          </Field>
          {form.employer_type === 'subcontractor' && <Field label="分包商">
            <Select value={form.supplier_id} required onChange={event => setForm({ ...form, supplier_id: event.target.value, employee_id: '' })} options={suppliers.map(item => [String(item.id), item.name])} />
          </Field>}
          <Field label="人员">
            <Select value={form.employee_id} required onChange={event => setForm({ ...form, employee_id: event.target.value })} options={employeeOptions} placeholder={employeeOptions.length ? '选择人员' : '当前范围没有可选人员'} />
          </Field>
          <Field label="工作包">
            <Select value={form.work_package_id} required onChange={event => setForm({ ...form, work_package_id: event.target.value })} options={packageOptions} placeholder={packageOptions.length ? '选择工作包' : '当前范围没有可派工作包'} />
          </Field>
          <Field label="项目周期">
            <Select value={form.project_duration} required onChange={event => setForm({ ...form, project_duration: event.target.value })} options={[['ongoing', '长期项目'], ['short_term', '短期项目派工']]} />
          </Field>
          <Field label="派工开始日期"><Input type="date" value={form.effective_from} required onChange={event => setForm({ ...form, effective_from: event.target.value })} /></Field>
          <Field label={form.project_duration === "short_term" ? '派工结束日期（短期必填）' : '派工结束日期（可空）'}><Input type="date" value={form.effective_until} required={form.project_duration === "short_term"} onChange={event => setForm({ ...form, effective_until: event.target.value })} /></Field>
          <Field label="计划每周工时"><Input type="number" value={form.planned_weekly_hours} min="0" max="168" step="0.25" onChange={event => setForm({ ...form, planned_weekly_hours: event.target.value })} /></Field>
          <Field label="状态">
            <Select value={form.status} required onChange={event => setForm({ ...form, status: event.target.value })} options={statusOptions} />
          </Field>
          <Field label="内部备注"><Input value={form.notes} onChange={event => setForm({ ...form, notes: event.target.value })} /></Field>
          <div style={{ display: 'flex', gap: 8, alignItems: 'end' }}>
            <button style={buttonStyle} disabled={saving}>{saving ? '保存中…' : editingId ? '保存派工' : '创建派工'}</button>
            {editingId && <button style={secondaryStyle} type="button" onClick={reset}>取消</button>}
          </div>
        </form>
      </section>}

      <section style={cardStyle}>
        <h2 style={{ margin: '0 0 5px', color: 'var(--tx)', fontSize: 17 }}>派工记录</h2>
        <p style={{ margin: '0 0 14px', color: 'var(--tx2)', fontSize: 12 }}>
          {canWrite ? '点击记录进入编辑；当工时或作业记录引用派工后，人员、工作包、雇主和日期将锁定。' : '只显示当前账号绑定范围内的派工，不展示员工工资或证件信息。'}
        </p>
        <AssignmentsTable
          rows={assignments}
          onSelect={canWrite ? edit : undefined}
          empty="当前范围没有派工记录"
        />
      </section>
      {['admin', 'hr', 'mgr', 'wh'].includes(user?.role) && <StaffScopeAssignmentsPanel token={token} user={user} />}
    </div>
  );
}