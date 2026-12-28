import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { Loading } from '../components/Spinner.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';
import AssignmentNotices, { NOTICE_AFTER_SAVING } from '../components/AssignmentNotices.jsx';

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

// 0.3 / 0.6: why a placement was refused (422 派遣和雇主规则 / 409 驻场重叠), one line per reason with the date
function ReasonList({ items }) {
  if (!items?.length) return null;
  return <ul style={{ margin: '8px 0 0', paddingLeft: 18, fontSize: 12, lineHeight: 1.6 }}>
    {items.map((item, i) => <li key={i}>{item.text}{item.date ? `（${item.date} 起）` : ''}</li>)}
  </ul>;
}

const blankLease = () => ({ lender_entity_id: '', borrower_entity_id: '', valid_from: today(), valid_until: '', signed_on: today(), notes: '' });
const blankNomination = () => ({ agreement_id: '', employee_id: '', valid_from: today(), valid_until: '', named_on: today() });

// 集团内派遣合同（集团内 AÜV）：Rental 579 把自己的员工借给 Yuan Bo / CDW 的承揽、服务包时，先登记合同（Textform，第一天前签）
// 再点名这个人；没有合同和点名，驻场会被拒（雇主必须等于工作包的合同公司）
function IntraGroupLeasingPanel({ token, user, employees, onNominated }) {
  const [rows, setRows] = useState([]);
  const [entities, setEntities] = useState([]);
  const [lease, setLease] = useState(blankLease());
  const [nomination, setNomination] = useState(blankNomination());
  const [error, setError] = useState('');
  const [items, setItems] = useState([]);
  const [notice, setNotice] = useState('');
  const canWrite = ['admin', 'hr'].includes(user?.role);
  async function reload() {
    try { setRows(await api('/api/v1/staffing/intragroup-aueg', { token })); } catch (err) { setError(err.message || '读取集团内派遣合同失败'); }
  }
  useEffect(() => {
    reload();
    api('/api/v1/group/entities', { token }).then(list => setEntities((list || []).filter(e => e.status === 'active'))).catch(() => setEntities([]));
  }, [token]);
  const fail = err => { setError(err.message || '保存失败'); setItems(err.detail?.blockers || []); };
  const done = text => { setError(''); setItems([]); setNotice(text); window.setTimeout(() => setNotice(''), 8000); reload(); onNominated?.(); };
  async function addLease(event) {
    event.preventDefault();
    try {
      await api('/api/v1/staffing/intragroup-aueg', { method: 'POST', token, body: {
        ...lease, lender_entity_id: Number(lease.lender_entity_id), borrower_entity_id: Number(lease.borrower_entity_id),
        valid_until: lease.valid_until || null, notes: lease.notes || null } });
      setLease(blankLease());
      done('集团内派遣合同已登记，请再点名借出的人');
    } catch (err) { fail(err); }
  }
  async function addNomination(event) {
    event.preventDefault();
    try {
      const saved = await api('/api/v1/staffing/intragroup-aueg/' + nomination.agreement_id + '/nominations', { method: 'POST', token, body: {
        employee_id: Number(nomination.employee_id), valid_from: nomination.valid_from, valid_until: nomination.valid_until || null,
        named_on: nomination.named_on } });
      setNomination(blankNomination());
      const told = saved?.aueg_notice === 'no_address' ? NOTICE_AFTER_SAVING.no_entity_address : NOTICE_AFTER_SAVING[saved?.aueg_notice];
      done(<><span>已点名</span>{told && <> · <span>{told}</span></>}</>);
    } catch (err) { fail(err); }
  }
  async function endRow(path, body, text) {
    try { await api(path, { method: 'PUT', token, body }); done(text); } catch (err) { fail(err); }
  }
  const agencies = entities.filter(e => (e.roles || []).includes('aueg'));
  const own = employees.filter(e => e.source_type === 'own');
  return (
    <section style={cardStyle}>
      <h2 style={{ margin: '0 0 5px', color: 'var(--tx)', fontSize: 17 }}>集团内派遣合同（集团内 AÜV）</h2>
      <div style={{ color: 'var(--tx2)', fontSize: 12 }}>
        集团公司之间借人一律由 Rental 579 出借：先登记出借公司 → 借入公司的派遣合同（Textform，借出第一天之前签好），再点名借出的人（点名书在第一天之前发出）。
        这样借来的人才能上借入公司的承揽 / 服务工作包；派遣工作包只能派 Rental 579 自己雇用的人。还有驻场依赖时，合同和点名不能提前结束。
      </div>
      {error && <div role="alert" style={{ ...cardStyle, marginTop: 12, color: '#a43521', borderColor: '#d88873' }}>{error}<ReasonList items={items} /></div>}
      {notice && <div role="status" style={{ ...cardStyle, marginTop: 12, color: '#257044', borderColor: '#77b68c' }}>{notice}</div>}
      {canWrite && <form onSubmit={addLease} style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: 12, marginTop: 14 }}>
        <Field label="出借公司（派遣公司）"><Select value={lease.lender_entity_id} required onChange={e => setLease({ ...lease, lender_entity_id: e.target.value })} options={agencies.map(x => [String(x.id), x.short_name || x.name])} /></Field>
        <Field label="借入公司"><Select value={lease.borrower_entity_id} required onChange={e => setLease({ ...lease, borrower_entity_id: e.target.value })} options={entities.filter(x => String(x.id) !== lease.lender_entity_id).map(x => [String(x.id), x.short_name || x.name])} /></Field>
        <Field label="合同开始"><Input type="date" required value={lease.valid_from} onChange={e => setLease({ ...lease, valid_from: e.target.value })} /></Field>
        <Field label="合同结束（可空）"><Input type="date" value={lease.valid_until} onChange={e => setLease({ ...lease, valid_until: e.target.value })} /></Field>
        <Field label="Textform 签署日"><Input type="date" required value={lease.signed_on} onChange={e => setLease({ ...lease, signed_on: e.target.value })} /></Field>
        <div style={{ display: 'flex', alignItems: 'end' }}><button style={buttonStyle}>登记合同</button></div>
      </form>}
      {canWrite && rows.some(r => r.status === 'active') && <form onSubmit={addNomination} style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: 12, marginTop: 12 }}>
        <Field label="点名到合同"><Select value={nomination.agreement_id} required onChange={e => setNomination({ ...nomination, agreement_id: e.target.value })} options={rows.filter(r => r.status === 'active').map(r => [String(r.id), r.agreement_no + ' · ' + r.lender + ' → ' + r.borrower])} /></Field>
        <Field label="借出的人"><Select value={nomination.employee_id} required onChange={e => setNomination({ ...nomination, employee_id: e.target.value })} options={own.map(x => [String(x.id), x.name + ' · ' + x.emp_no])} /></Field>
        <Field label="借出开始"><Input type="date" required value={nomination.valid_from} onChange={e => setNomination({ ...nomination, valid_from: e.target.value })} /></Field>
        <Field label="借出结束（可空）"><Input type="date" value={nomination.valid_until} onChange={e => setNomination({ ...nomination, valid_until: e.target.value })} /></Field>
        <Field label="点名书发出日"><Input type="date" required value={nomination.named_on} onChange={e => setNomination({ ...nomination, named_on: e.target.value })} /></Field>
        <div style={{ display: 'flex', alignItems: 'end' }}><button style={buttonStyle}>点名</button></div>
      </form>}
      <div style={{ overflowX: 'auto', border: '1px solid var(--bd)', borderRadius: 12, marginTop: 14 }}>
        <table style={{ width: '100%', minWidth: 760, borderCollapse: 'collapse', fontSize: 13 }}>
          <thead><tr>{['合同', '出借 → 借入', '期间', '签署日', '状态', '点名'].map(h => <th key={h} style={{ textAlign: 'left', padding: '10px 12px', background: 'var(--bg)', color: 'var(--tx2)', borderBottom: '1px solid var(--bd)' }}>{h}</th>)}</tr></thead>
          <tbody>
            {rows.length === 0 ? <tr><td colSpan={6} style={{ padding: 16, textAlign: 'center', color: 'var(--tx3)' }}>还没有集团内派遣合同</td></tr>
              : rows.map(r => <tr key={r.id}>
                <td style={{ padding: '10px 12px', borderBottom: '1px solid var(--bd)' }}>{r.agreement_no}</td>
                <td style={{ padding: '10px 12px', borderBottom: '1px solid var(--bd)' }}>{r.lender} → {r.borrower}</td>
                <td style={{ padding: '10px 12px', borderBottom: '1px solid var(--bd)', whiteSpace: 'nowrap' }}>{dateText(r.valid_from)} — {dateText(r.valid_until) || '长期'}</td>
                <td style={{ padding: '10px 12px', borderBottom: '1px solid var(--bd)' }}>{dateText(r.signed_on)}</td>
                <td style={{ padding: '10px 12px', borderBottom: '1px solid var(--bd)' }}>{{ active: '有效', ended: '已结束', cancelled: '已作废' }[r.status] || r.status}
                  {canWrite && r.status === 'active' && <button style={{ ...secondaryStyle, marginLeft: 8 }} type="button" onClick={() => endRow('/api/v1/staffing/intragroup-aueg/' + r.id, { status: 'ended', valid_until: today() }, '合同已结束')}>结束</button>}</td>
                <td style={{ padding: '10px 12px', borderBottom: '1px solid var(--bd)' }}>{(r.nominations || []).map(n => <div key={n.id}>
                  {n.employee_name} · {dateText(n.valid_from)} — {dateText(n.valid_until) || '长期'}（点名书 {dateText(n.named_on)}）{n.status !== 'active' ? ' · 已取消' : ''}
                  {canWrite && n.status === 'active' && !n.valid_until && <button style={{ ...secondaryStyle, marginLeft: 6, minHeight: 28 }} type="button" onClick={() => endRow('/api/v1/staffing/intragroup-aueg/nominations/' + n.id, { status: 'active', valid_until: today() }, '点名已结束')}>结束点名</button>}
                </div>)}</td>
              </tr>)}
          </tbody>
        </table>
      </div>
    </section>
  );
}

// 0.3：上线前的现有驻场违规清单（只读，HR / 管理员）：逐条处理，系统不会自动改
function PlacementViolationsPanel({ token }) {
  const [report, setReport] = useState(null);
  const [error, setError] = useState('');
  const [withCompleted, setWithCompleted] = useState(false);
  async function load(completed = withCompleted) {
    setError('');
    try { setReport(await api('/api/v1/staffing/placement-violations' + (completed ? '?include_completed=true' : ''), { token })); }
    catch (err) { setError(err.message || '读取违规清单失败'); }
  }
  const rows = report?.placements || [];
  return (
    <section style={cardStyle}>
      <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap', alignItems: 'center' }}>
        <div>
          <h2 style={{ margin: '0 0 5px', color: 'var(--tx)', fontSize: 17 }}>现有驻场违规清单</h2>
          <div style={{ color: 'var(--tx2)', fontSize: 12 }}>按派遣和雇主硬规则、驻场重叠规则检查计划中和进行中的驻场。只读：现有记录不会被自动修改，请逐条结束或改派、补集团内派遣合同和点名、改合同公司。已经在派遣现场违规干过活的（勾选「含已完成」），交律师。</div>
        </div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
          <label style={{ fontSize: 12, color: 'var(--tx2)' }}><input type="checkbox" checked={withCompleted} onChange={e => { setWithCompleted(e.target.checked); if (report) load(e.target.checked); }} /> 含已完成</label>
          <button style={secondaryStyle} type="button" onClick={() => load()}>{report ? '重新检查' : '生成清单'}</button>
        </div>
      </div>
      {error && <div role="alert" style={{ ...cardStyle, marginTop: 12, color: '#a43521', borderColor: '#d88873' }}>{error}</div>}
      {report && <div style={{ marginTop: 12, fontSize: 12, color: 'var(--tx2)' }}>检查了 {report.checked} 段驻场，{rows.length} 段违规。</div>}
      {rows.length > 0 && <div style={{ overflowX: 'auto', border: '1px solid var(--bd)', borderRadius: 12, marginTop: 10 }}>
        <table style={{ width: '100%', minWidth: 820, borderCollapse: 'collapse', fontSize: 13 }}>
          <thead><tr>{['驻场', '人员', '工作包 / 甲方 / 仓库', '期间', '原因'].map(h => <th key={h} style={{ textAlign: 'left', padding: '10px 12px', background: 'var(--bg)', color: 'var(--tx2)', borderBottom: '1px solid var(--bd)' }}>{h}</th>)}</tr></thead>
          <tbody>{rows.map(r => <tr key={r.assignment_id}>
            <td style={{ padding: '10px 12px', borderBottom: '1px solid var(--bd)' }}>#{r.assignment_id} · {statusLabel(r.status)}</td>
            <td style={{ padding: '10px 12px', borderBottom: '1px solid var(--bd)' }}>{r.employee_name} · {r.emp_no}</td>
            <td style={{ padding: '10px 12px', borderBottom: '1px solid var(--bd)' }}>{r.package_no} · {r.customer_name || r.customer_id} · {r.warehouse_code}</td>
            <td style={{ padding: '10px 12px', borderBottom: '1px solid var(--bd)', whiteSpace: 'nowrap' }}>{dateText(r.effective_from)} — {dateText(r.effective_until) || '长期'}</td>
            <td style={{ padding: '10px 12px', borderBottom: '1px solid var(--bd)' }}><ReasonList items={r.reasons} /></td>
          </tr>)}</tbody>
        </table>
      </div>}
      {(report?.aueg_rules_without_document || []).length > 0 && <div style={{ marginTop: 12, fontSize: 12, color: '#a43521' }}>
        {report.aueg_rules_without_document.map(r => <div key={r.rule_id}>{r.text}</div>)}
      </div>}
      {/* 议题 3：合规提示（只读，不算违规、不挡操作）：承揽工作包的客户价按小时 */}
      {(report?.werk_hourly_packages || []).length > 0 && <div style={{ marginTop: 12, fontSize: 12, color: '#a43521', border: '1px solid #d88873', borderRadius: 10, padding: '8px 10px' }}>
        <div style={{ fontWeight: 700, marginBottom: 4 }}>⚖ 合规提示：承揽按工时计价（请律师确认）</div>
        {report.werk_hourly_packages.map(w => <div key={w.work_package_id}>{w.package_no} · {w.customer_name || w.customer_id} · {w.warehouse_code}（驻场 {w.placements} 段）：{w.text}</div>)}
      </div>}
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
  const [errorItems, setErrorItems] = useState([]);
  const [notice, setNotice] = useState('');
  const [saves, setSaves] = useState(0);          // the notices are read again after each placement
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
    setErrorItems([]);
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
      const saved = await api('/api/v1/staffing/assignments' + (editingId ? '/' + editingId : ''), {
        method: editingId ? 'PUT' : 'POST', token, body,
      });
      const told = NOTICE_AFTER_SAVING[saved?.aueg_notice];
      setNotice(<><span>{editingId ? '派工已更新' : '派工已建立'}</span>{told && <> · <span>{told}</span></>}</>);
      window.setTimeout(() => setNotice(''), told ? 8000 : 3500);
      setSaves(n => n + 1);
      reset();
      await reload();
    } catch (err) {
      // 422 派遣和雇主规则 / 409 驻场重叠: the reasons come as a list (err.detail.blockers), one per rule with its first day
      setError(err.detail?.blockers?.length ? (err.status === 409 ? '驻场日期重叠，不能保存：' : '不能这样派驻：') : (err.message || '派工保存失败'));
      setErrorItems(err.detail?.blockers || []);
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
      help: '选人员和工作包、起止日期和计划周工时。短期项目必须填结束日期。派工生效当天，这个人就能在工作包所在的仓打卡、进它的 WMS；结束、取消或缩短后，WMS 权限当天收回。'
        + '派遣工作包只能派 Rental 579 雇用的人（甲方合同由 Rental 579 签、许可在整段期间有效，不是供应商的人、不是培训生）；承揽 / 服务工作包只能派合同公司自己的人，或按「集团内派遣合同」点名借来的人。'
        + '承揽 / 服务驻场可以重叠（同一天不同现场）；派遣驻场不能和同一甲方的其他驻场、也不能和同一现场的承揽 / 服务驻场重叠。' },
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
      {error && <div role="alert" style={{ ...cardStyle, color: '#a43521', borderColor: '#d88873' }}>{error}<ReasonList items={errorItems} /></div>}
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
      {['admin', 'hr', 'operations_director'].includes(user?.role) && <IntraGroupLeasingPanel token={token} user={user} employees={employees} onNominated={() => setSaves(n => n + 1)} />}
      {['admin', 'hr'].includes(user?.role) && <AssignmentNotices token={token} version={saves} style={cardStyle} />}
      {['admin', 'hr'].includes(user?.role) && <PlacementViolationsPanel token={token} />}
      {['admin', 'hr', 'mgr', 'wh'].includes(user?.role) && <StaffScopeAssignmentsPanel token={token} user={user} />}
    </div>
  );
}