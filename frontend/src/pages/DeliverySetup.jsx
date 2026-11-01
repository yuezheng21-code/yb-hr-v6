import { useEffect, useMemo, useState } from 'react';
import { api } from '../services/api.js';
import { Loading } from '../components/Spinner.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';
import { useNavigate } from 'react-router-dom';

const DELIVERY_OPTIONS = [
  ['aueg', 'AÜG 派遣'],
  ['werkvertrag', 'Werkvertrag 承揽'],
  ['dienstvertrag', 'Dienstvertrag 服务'],
];
const CYCLE_OPTIONS = [
  ['weekly', '每周'],
  ['biweekly', '每两周'],
  ['monthly', '每月'],
  ['custom', '自定义周期'],
];
const CONTRACT_STATUS = [
  ['draft', '草稿'],
  ['active', '生效中'],
  ['expired', '已到期'],
  ['cancelled', '已取消'],
];
const PACKAGE_STATUS = [
  ['draft', '草稿'],
  ['active', '执行中'],
  ['paused', '暂停'],
  ['completed', '已完成'],
  ['cancelled', '已取消'],
];
const dateText = value => value ? String(value).slice(0, 10) : '';
const today = () => { const now = new Date(); return [now.getFullYear(), String(now.getMonth() + 1).padStart(2, '0'), String(now.getDate()).padStart(2, '0')].join('-'); };
const newContract = () => ({
  contract_no: '', entity_id: '', customer_id: '', title: '', delivery_model: 'aueg',
  effective_from: today(), effective_until: '', settlement_cycle: 'monthly',
  payment_terms_days: '', currency: 'EUR', status: 'draft', notes: '',
});
const newPackage = () => ({
  package_no: '', customer_contract_id: '', warehouse_code: '', name: '',
  service_line: 'warehouse_ops', delivery_model: 'aueg',
  effective_from: today(), effective_until: '', status: 'draft',
  external_project_key: '', notes: '',
  // SLA 附件目标（表单里按 % 填，接口存比例）、最低承诺量、取消费
  sla_on_time_target: '', sla_error_target: '', min_monthly_volume: '', min_volume_unit: '', cancel_notice_days: '', cancel_fee_pct: '',
  // WMS 仓内指标目标（对接了 WMS 的仓库，月报自动比对）：前三个按 % 填，货损按每万件
  wms_receiving_accuracy: '', wms_same_day_rate: '', wms_inventory_accuracy: '', wms_damage_per_10k: '',
});
const pctText = v => (v == null || v === '' ? '' : String(Math.round(Number(v) * 10000) / 100));
const numOrNull = v => (v === '' || v == null ? null : Number(v));
const pctOrNull = v => (v === '' || v == null ? null : Number(v) / 100);
const WMS_TARGETS = [
  ['wms_receiving_accuracy', 'receiving_accuracy', 'WMS 收货准确率目标（%，如 99.5）', true],
  ['wms_same_day_rate', 'same_day_rate', 'WMS 当日发出率目标（%，如 98）', true],
  ['wms_inventory_accuracy', 'inventory_accuracy', 'WMS 账实相符率目标（%，如 99.5）', true],
  ['wms_damage_per_10k', 'damage_per_10k', 'WMS 货损上限（每万件，如 2）', false],
];

const cardStyle = {
  background: 'var(--bg2)', border: '1px solid var(--bd)', borderRadius: 16,
  boxShadow: '0 8px 24px rgba(40, 55, 66, .06)', padding: 18, marginBottom: 16,
};
const labelStyle = { display: 'grid', gap: 6, color: 'var(--tx2)', fontSize: 12, fontWeight: 700 };
const fieldStyle = {
  width: '100%', minHeight: 42, boxSizing: 'border-box', borderRadius: 10,
  border: '1px solid var(--bd)', background: 'var(--bg)', color: 'var(--tx)',
  padding: '9px 11px', font: 'inherit',
};
const primaryStyle = {
  border: 0, borderRadius: 11, background: 'var(--ac)', color: 'var(--accent-ink, #263846)',
  minHeight: 42, padding: '0 16px', fontWeight: 800, cursor: 'pointer',
};
const secondaryStyle = {
  border: '1px solid var(--bd)', borderRadius: 10, background: 'var(--bg2)',
  color: 'var(--tx)', minHeight: 38, padding: '0 12px', fontWeight: 700, cursor: 'pointer',
};

function Field({ label, children }) {
  return <label style={labelStyle}><span>{label}</span>{children}</label>;
}
function TextInput({ value, onChange, type = 'text', required = false, placeholder = '', step }) {
  return <input style={fieldStyle} type={type} value={value ?? ''} onChange={onChange} required={required} placeholder={placeholder} step={step} />;
}
function SelectInput({ value, onChange, options, required = false, disabled = false, placeholder = '请选择' }) {
  return (
    <select style={fieldStyle} value={value ?? ''} onChange={onChange} required={required} disabled={disabled}>
      <option value="">{placeholder}</option>
      {options.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
    </select>
  );
}
function DataTable({ columns, rows, onSelect, empty }) {
  return (
    <div style={{ overflowX: 'auto', border: '1px solid var(--bd)', borderRadius: 12 }}>
      <table style={{ width: '100%', borderCollapse: 'collapse', minWidth: 650, fontSize: 13 }}>
        <thead>
          <tr>{columns.map(col => <th key={col.key} style={{ textAlign: 'left', padding: '10px 12px', color: 'var(--tx2)', background: 'var(--bg)', borderBottom: '1px solid var(--bd)', whiteSpace: 'nowrap' }}>{col.label}</th>)}</tr>
        </thead>
        <tbody>
          {rows.length === 0
            ? <tr><td colSpan={columns.length} style={{ padding: 18, textAlign: 'center', color: 'var(--tx3)' }}>{empty}</td></tr>
            : rows.map(row => (
              <tr key={row.id} onClick={() => onSelect?.(row)} style={{ cursor: onSelect ? 'pointer' : 'default' }}>
                {columns.map(col => <td key={col.key} style={{ padding: '10px 12px', borderBottom: '1px solid var(--bd)', color: 'var(--tx)', whiteSpace: 'nowrap' }}>{col.render ? col.render(row) : row[col.key] || '—'}</td>)}
              </tr>
            ))}
        </tbody>
      </table>
    </div>
  );
}

export default function DeliverySetup({ token, user }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [linkForm, setLinkForm] = useState({ customer_id: '', warehouse_code: '' });
  const [contractForm, setContractForm] = useState(newContract());
  const [entities, setEntities] = useState([]);
  useEffect(() => { api('/api/v1/group/entities', { token }).then(setEntities).catch(() => {}); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const [packageForm, setPackageForm] = useState(newPackage());
  const [editingContractId, setEditingContractId] = useState(null);
  const [editingPackageId, setEditingPackageId] = useState(null);
  const canWrite = ['admin', 'hr', 'mgr'].includes(user?.role);

  async function reload() {
    setLoading(true);
    setError('');
    try {
      const result = await api('/api/v1/delivery/master-data', { token });
      setData(result);
      setLinkForm(current => ({
        ...current,
        customer_id: current.customer_id || String(result.customers.find(c => c.is_active)?.id || ''),
        warehouse_code: current.warehouse_code || result.warehouses[0]?.code || '',
      }));
    } catch (err) {
      setError(err.message || '读取项目数据失败');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { reload(); }, [token]);

  const customerNames = useMemo(
    () => Object.fromEntries((data?.customers || []).map(customer => [customer.id, customer.name])),
    [data],
  );
  const warehouseNames = useMemo(
    () => Object.fromEntries((data?.warehouses || []).map(warehouse => [warehouse.code, warehouse.name])),
    [data],
  );
  const contractById = useMemo(
    () => Object.fromEntries((data?.contracts || []).map(contract => [contract.id, contract])),
    [data],
  );
  const packageWarehouses = useMemo(() => {
    const contract = contractById[Number(packageForm.customer_contract_id)];
    if (!contract) return [];
    const linkedCodes = new Set((data?.customer_warehouse_links || [])
      .filter(link => link.customer_id === contract.customer_id)
      .map(link => link.warehouse_code));
    return (data?.warehouses || []).filter(warehouse => linkedCodes.has(warehouse.code));
  }, [data, contractById, packageForm.customer_contract_id]);

  function resetContract() {
    setContractForm(newContract());
    setEditingContractId(null);
  }
  function resetPackage() {
    setPackageForm(newPackage());
    setEditingPackageId(null);
  }
  function reportSuccess(message) {
    setError('');
    setNotice(message);
    window.setTimeout(() => setNotice(''), 3500);
  }

  async function submitLink(event) {
    event.preventDefault();
    setSaving(true);
    setError('');
    try {
      await api('/api/v1/delivery/customer-warehouse-links', {
        method: 'POST',
        token,
        body: { customer_id: Number(linkForm.customer_id), warehouse_code: linkForm.warehouse_code },
      });
      reportSuccess('甲方与仓库已关联');
      await reload();
    } catch (err) {
      setError(err.message || '关联保存失败');
    } finally {
      setSaving(false);
    }
  }

  async function removeLink(link) {
    if (!window.confirm('确认解除这个甲方与仓库的关联？已有工作包会阻止解除。')) return;
    setSaving(true);
    setError('');
    try {
      await api('/api/v1/delivery/customer-warehouse-links/' + link.id, { method: 'DELETE', token });
      reportSuccess('关联已解除');
      await reload();
    } catch (err) {
      setError(err.message || '解除关联失败');
    } finally {
      setSaving(false);
    }
  }

  function editContract(contract) {
    setContractForm({
      ...contract,
      customer_id: String(contract.customer_id),
      effective_from: dateText(contract.effective_from),
      effective_until: dateText(contract.effective_until),
      payment_terms_days: contract.payment_terms_days ?? '',
      notes: contract.notes || '',
    });
    setEditingContractId(contract.id);
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  async function submitContract(event) {
    event.preventDefault();
    setSaving(true);
    setError('');
    const body = {
      ...contractForm,
      customer_id: Number(contractForm.customer_id),
      entity_id: contractForm.entity_id ? Number(contractForm.entity_id) : null,
      payment_terms_days: contractForm.payment_terms_days === '' ? null : Number(contractForm.payment_terms_days),
      effective_until: contractForm.effective_until || null,
      notes: contractForm.notes || null,
    };
    try {
      await api('/api/v1/delivery/contracts' + (editingContractId ? '/' + editingContractId : ''), {
        method: editingContractId ? 'PUT' : 'POST', token, body,
      });
      reportSuccess(editingContractId ? '合同已更新' : '合同已建立');
      resetContract();
      await reload();
    } catch (err) {
      setError(err.message || '合同保存失败');
    } finally {
      setSaving(false);
    }
  }

  function editPackage(workPackage) {
    setPackageForm({
      ...workPackage,
      customer_contract_id: String(workPackage.customer_contract_id),
      effective_from: dateText(workPackage.effective_from),
      effective_until: dateText(workPackage.effective_until),
      external_project_key: workPackage.external_project_key || '',
      notes: workPackage.notes || '',
      sla_on_time_target: pctText(workPackage.sla_on_time_target),
      sla_error_target: pctText(workPackage.sla_error_target),
      min_monthly_volume: workPackage.min_monthly_volume ?? '',
      min_volume_unit: workPackage.min_volume_unit || '',
      cancel_notice_days: workPackage.cancel_notice_days ?? '',
      cancel_fee_pct: workPackage.cancel_fee_pct ?? '',
      ...Object.fromEntries(WMS_TARGETS.map(([field, key, , isPct]) => {
        const v = (workPackage.sla_targets || {})[key];
        return [field, isPct ? pctText(v) : (v ?? '')];
      })),
    });
    setEditingPackageId(workPackage.id);
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  async function submitPackage(event) {
    event.preventDefault();
    setSaving(true);
    setError('');
    const body = {
      ...packageForm,
      customer_contract_id: Number(packageForm.customer_contract_id),
      effective_until: packageForm.effective_until || null,
      external_project_key: packageForm.external_project_key || null,
      notes: packageForm.notes || null,
      sla_on_time_target: packageForm.sla_on_time_target === '' ? null : Number(packageForm.sla_on_time_target) / 100,
      sla_error_target: packageForm.sla_error_target === '' ? null : Number(packageForm.sla_error_target) / 100,
      min_monthly_volume: numOrNull(packageForm.min_monthly_volume),
      min_volume_unit: packageForm.min_volume_unit || null,
      cancel_notice_days: numOrNull(packageForm.cancel_notice_days),
      cancel_fee_pct: numOrNull(packageForm.cancel_fee_pct),
      sla_targets: Object.fromEntries(WMS_TARGETS.map(([field, key, , isPct]) => [key, isPct ? pctOrNull(packageForm[field]) : numOrNull(packageForm[field])])),
    };
    WMS_TARGETS.forEach(([field]) => { delete body[field]; });
    delete body.sla_targets_json;
    try {
      await api('/api/v1/delivery/work-packages' + (editingPackageId ? '/' + editingPackageId : ''), {
        method: editingPackageId ? 'PUT' : 'POST', token, body,
      });
      reportSuccess(editingPackageId ? '工作包已更新' : '工作包已建立');
      resetPackage();
      await reload();
    } catch (err) {
      setError(err.message || '工作包保存失败');
    } finally {
      setSaving(false);
    }
  }

  const navigate = useNavigate();
  if (loading && !data) return <Loading />;
  const customers = data?.customers || [];
  const warehouses = data?.warehouses || [];
  const links = data?.customer_warehouse_links || [];
  const contracts = data?.contracts || [];
  const workPackages = data?.work_packages || [];
  const liveContracts = contracts.filter(c => !['expired', 'cancelled'].includes(c.status));
  const noEntity = entities.length ? liveContracts.filter(c => !c.entity_id).length : 0;
  const livePackages = workPackages.filter(p => ['draft', 'active', 'paused'].includes(p.status));
  const steps = [
    { label: '甲方 × 仓库', sub: links.length ? `${links.length} 个关联` : '还没有', state: links.length ? 'done' : 'cur', help: '先在「财务中心 › 客户」建甲方，再在这里把甲方和它的仓库关联起来。只有关联后才能建工作包。' },
    { label: '客户合同', sub: noEntity ? `${noEntity} 份没选签约公司` : liveContracts.length ? `${liveContracts.length} 份有效` : '还没有', state: noEntity ? 'bad' : liveContracts.length ? 'done' : links.length ? 'cur' : 'todo',
      help: '每份合同选交付模式（派遣 / 承揽 / 服务）和签约的集团公司：客户要自己指挥工人 → Rental 579 派遣；客户只要结果 → Yuan Bo 承揽。系统拒绝不匹配的组合。' },
    { label: '工作包', sub: livePackages.length ? `${livePackages.length} 个在执行` : '还没有', state: livePackages.length ? 'done' : liveContracts.length ? 'cur' : 'todo', help: '合同下按仓库建工作包：计价方式（小时 / 柜 / 件）、结算周期、交付模式——工时、结算和内部结算都按它算。' },
    { label: '驻场派工', state: 'todo', help: '在「驻场编制」把员工派到工作包；派到派遣工作包的员工自动按 GVP 工资底线和 9 / 18 个月规则检查。', onClick: () => navigate('/staffing') },
    { label: '工时 → 结算 → 账单', state: 'todo', help: '工时记录按工作包入账 → 工资月 / 供应商结算 → 甲方账单按合同计价生成。', onClick: () => navigate('/timesheets') },
  ];

  return (
    <div style={{ maxWidth: 1320, margin: '0 auto', padding: '8px 0 28px' }}>
      <ProcessGuide title="客户合同与工作包的流程" page="客户合同与工作包" path="/delivery-setup" token={token} steps={steps}
        facts={{ 甲方: customers.length, 仓库: warehouses.length, 关联: links.length, 有效合同: liveContracts.length, 执行中工作包: livePackages.length }}
        warnings={noEntity ? [`${noEntity} 份有效合同还没选签约公司`] : []} />
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 16, flexWrap: 'wrap', marginBottom: 18 }}>
        <div>
          <div style={{ color: 'var(--ac)', fontSize: 11, fontWeight: 900, letterSpacing: 1.5 }}>CUSTOMER · SITE · DELIVERY</div>
          <h1 style={{ margin: '6px 0', fontSize: 25, color: 'var(--tx)' }}>客户合同与工作包</h1>
          <div style={{ color: 'var(--tx2)', fontSize: 13 }}>先关联甲方和仓库，再建立服务合同及具体仓库工作包。</div>
        </div>
        <button style={secondaryStyle} onClick={reload} disabled={loading}>刷新数据</button>
      </div>

      {error && <div role="alert" style={{ ...cardStyle, color: '#a43521', borderColor: '#d88873', marginBottom: 12 }}>{error}</div>}
      {notice && <div role="status" style={{ ...cardStyle, color: '#257044', borderColor: '#77b68c', marginBottom: 12 }}>{notice}</div>}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 12, marginBottom: 16 }}>
        {[
          ['可见甲方', customers.length],
          ['可见仓库', warehouses.length],
          ['甲方仓库关系', links.length],
          ['客户合同', contracts.length],
          ['工作包', workPackages.length],
        ].map(([label, count]) => (
          <div key={label} style={{ ...cardStyle, marginBottom: 0, padding: 14 }}>
            <div style={{ fontSize: 12, color: 'var(--tx2)' }}>{label}</div>
            <div style={{ fontSize: 24, fontWeight: 900, color: 'var(--tx)', marginTop: 5 }}>{count}</div>
          </div>
        ))}
      </div>

      <section style={cardStyle}>
        <h2 style={{ margin: '0 0 5px', fontSize: 17, color: 'var(--tx)' }}>① 甲方 × 仓库</h2>
        <p style={{ margin: '0 0 14px', color: 'var(--tx2)', fontSize: 12 }}>同一甲方可以关联多个仓库。只有建立关联后，才能为该仓库创建工作包。</p>
        {canWrite && <form onSubmit={submitLink} style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))', gap: 12, alignItems: 'end', marginBottom: 15 }}>
          <Field label="甲方">
            <SelectInput value={linkForm.customer_id} onChange={e => setLinkForm({ ...linkForm, customer_id: e.target.value })} required options={customers.filter(c => c.is_active).map(c => [String(c.id), c.name])} />
          </Field>
          <Field label="仓库">
            <SelectInput value={linkForm.warehouse_code} onChange={e => setLinkForm({ ...linkForm, warehouse_code: e.target.value })} required options={warehouses.map(w => [w.code, w.name + ' · ' + w.code])} />
          </Field>
          <button style={primaryStyle} disabled={saving}>建立关联</button>
        </form>}
        <DataTable
          columns={[
            { key: 'customer', label: '甲方', render: row => customerNames[row.customer_id] || ('客户 #' + row.customer_id) },
            { key: 'warehouse', label: '仓库', render: row => warehouseNames[row.warehouse_code] || row.warehouse_code },
            { key: 'warehouse_code', label: '仓库代码' },
            { key: 'actions', label: '操作', render: row => canWrite
              ? <button type="button" style={{ ...secondaryStyle, minHeight: 30, color: '#9a3f2f' }} disabled={saving} onClick={event => { event.stopPropagation(); removeLink(row); }}>解除关联</button>
              : '只读' },
          ]}
          rows={links}
          empty="还没有甲方仓库关联"
        />
      </section>

      <section style={cardStyle}>
        <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap', alignItems: 'center' }}>
          <div>
            <h2 style={{ margin: '0 0 5px', fontSize: 17, color: 'var(--tx)' }}>② 客户合同</h2>
            <p style={{ margin: 0, color: 'var(--tx2)', fontSize: 12 }}>记录业务模式、合同期限、结算周期与付款条件，不在这里存储个人雇佣合同。</p>
          </div>
          {canWrite && editingContractId && <button type="button" style={secondaryStyle} onClick={resetContract}>退出编辑</button>}
        </div>
        {canWrite && <form onSubmit={submitContract} style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))', gap: 12, margin: '16px 0' }}>
          <Field label="合同编号"><TextInput value={contractForm.contract_no} required onChange={e => setContractForm({ ...contractForm, contract_no: e.target.value })} placeholder="例如 K-2026-001" /></Field>
          {entities.length > 0 && <Field label="签约的集团公司"><SelectInput value={contractForm.entity_id} required onChange={e => setContractForm({ ...contractForm, entity_id: e.target.value })} options={entities.filter(e => e.status === 'active').map(e => [String(e.id), `${e.name}（${e.role_labels.join('、')}）`])} /></Field>}
          <Field label="甲方"><SelectInput value={contractForm.customer_id} required onChange={e => setContractForm({ ...contractForm, customer_id: e.target.value })} options={customers.filter(c => c.is_active || Number(contractForm.customer_id) === c.id).map(c => [String(c.id), c.name])} /></Field>
          <Field label="合同标题"><TextInput value={contractForm.title} required onChange={e => setContractForm({ ...contractForm, title: e.target.value })} /></Field>
          <Field label="合同模式"><SelectInput value={contractForm.delivery_model} required onChange={e => setContractForm({ ...contractForm, delivery_model: e.target.value })} options={DELIVERY_OPTIONS} placeholder="选择履约模式" /></Field>
          <Field label="生效日期"><TextInput type="date" value={contractForm.effective_from} required onChange={e => setContractForm({ ...contractForm, effective_from: e.target.value })} /></Field>
          <Field label="结束日期（可空）"><TextInput type="date" value={contractForm.effective_until} onChange={e => setContractForm({ ...contractForm, effective_until: e.target.value })} /></Field>
          <Field label="结算周期"><SelectInput value={contractForm.settlement_cycle} required onChange={e => setContractForm({ ...contractForm, settlement_cycle: e.target.value })} options={CYCLE_OPTIONS} placeholder="选择结算周期" /></Field>
          <Field label="付款期限（天）"><TextInput type="number" value={contractForm.payment_terms_days} onChange={e => setContractForm({ ...contractForm, payment_terms_days: e.target.value })} placeholder="沿用客户默认期限" /></Field>
          <Field label="币种"><TextInput value={contractForm.currency} required onChange={e => setContractForm({ ...contractForm, currency: e.target.value.toUpperCase() })} /></Field>
          <Field label="状态"><SelectInput value={contractForm.status} required onChange={e => setContractForm({ ...contractForm, status: e.target.value })} options={CONTRACT_STATUS} placeholder="选择状态" /></Field>
          <Field label="备注"><TextInput value={contractForm.notes} onChange={e => setContractForm({ ...contractForm, notes: e.target.value })} /></Field>
          <div style={{ display: 'flex', gap: 8, alignItems: 'end' }}>
            <button style={primaryStyle} disabled={saving}>{saving ? '保存中…' : editingContractId ? '保存合同' : '建立合同'}</button>
            {editingContractId && <button type="button" style={secondaryStyle} onClick={resetContract}>取消</button>}
          </div>
        </form>}
        <DataTable
          columns={[
            { key: 'contract_no', label: '合同编号' },
            { key: 'title', label: '标题' },
            { key: 'customer', label: '甲方', render: row => customerNames[row.customer_id] || ('客户 #' + row.customer_id) },
            { key: 'delivery_model', label: '模式', render: row => DELIVERY_OPTIONS.find(x => x[0] === row.delivery_model)?.[1] || row.delivery_model },
            { key: 'period', label: '有效期', render: row => dateText(row.effective_from) + ' — ' + (dateText(row.effective_until) || '长期') },
            { key: 'settlement_cycle', label: '结算周期', render: row => CYCLE_OPTIONS.find(x => x[0] === row.settlement_cycle)?.[1] || row.settlement_cycle },
            { key: 'status', label: '状态', render: row => CONTRACT_STATUS.find(x => x[0] === row.status)?.[1] || row.status },
          ]}
          rows={contracts}
          onSelect={canWrite ? editContract : undefined}
          empty="还没有客户合同"
        />
      </section>

      <section style={cardStyle}>
        <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap', alignItems: 'center' }}>
          <div>
            <h2 style={{ margin: '0 0 5px', fontSize: 17, color: 'var(--tx)' }}>③ 仓库工作包</h2>
            <p style={{ margin: 0, color: 'var(--tx2)', fontSize: 12 }}>将合同拆到仓库与具体服务范围；后续派工、工时、计件和三方核验以工作包为归属。</p>
          </div>
          {canWrite && editingPackageId && <button type="button" style={secondaryStyle} onClick={resetPackage}>退出编辑</button>}
        </div>
        {canWrite && <form onSubmit={submitPackage} style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))', gap: 12, margin: '16px 0' }}>
          <Field label="工作包编号"><TextInput value={packageForm.package_no} required onChange={e => setPackageForm({ ...packageForm, package_no: e.target.value })} placeholder="例如 UNA-IN-2026" /></Field>
          <Field label="所属合同"><SelectInput value={packageForm.customer_contract_id} required onChange={e => {
            const value = e.target.value;
            const contract = contractById[Number(value)];
            const linked = (data?.customer_warehouse_links || []).filter(link => link.customer_id === contract?.customer_id);
            const nextWarehouse = linked.some(link => link.warehouse_code === packageForm.warehouse_code)
              ? packageForm.warehouse_code
              : linked[0]?.warehouse_code || '';
            setPackageForm({ ...packageForm, customer_contract_id: value, warehouse_code: nextWarehouse,
              delivery_model: contract?.delivery_model || packageForm.delivery_model });
          }} options={contracts.filter(c => !['expired', 'cancelled'].includes(c.status)).map(c => [String(c.id), c.contract_no + ' · ' + c.title])} /></Field>
          <Field label="仓库"><SelectInput value={packageForm.warehouse_code} required onChange={e => setPackageForm({ ...packageForm, warehouse_code: e.target.value })} options={packageWarehouses.map(w => [w.code, w.name + ' · ' + w.code])} placeholder="先选择合同" /></Field>
          <Field label="工作包名称"><TextInput value={packageForm.name} required onChange={e => setPackageForm({ ...packageForm, name: e.target.value })} /></Field>
          <Field label="服务线"><TextInput value={packageForm.service_line} required onChange={e => setPackageForm({ ...packageForm, service_line: e.target.value })} placeholder="如 inbound / container / returns" /></Field>
          <Field label="履约模式（随合同）"><SelectInput value={packageForm.delivery_model} required disabled={!!packageForm.customer_contract_id} onChange={e => setPackageForm({ ...packageForm, delivery_model: e.target.value })} options={DELIVERY_OPTIONS} placeholder="选择履约模式" /></Field>
          <Field label="开始日期"><TextInput type="date" value={packageForm.effective_from} required onChange={e => setPackageForm({ ...packageForm, effective_from: e.target.value })} /></Field>
          <Field label="结束日期（可空）"><TextInput type="date" value={packageForm.effective_until} onChange={e => setPackageForm({ ...packageForm, effective_until: e.target.value })} /></Field>
          <Field label="状态"><SelectInput value={packageForm.status} required onChange={e => setPackageForm({ ...packageForm, status: e.target.value })} options={PACKAGE_STATUS} placeholder="选择状态" /></Field>
          <Field label="甲方 WMS / ERP 项目键"><TextInput value={packageForm.external_project_key} onChange={e => setPackageForm({ ...packageForm, external_project_key: e.target.value })} /></Field>
          <Field label="备注"><TextInput value={packageForm.notes} onChange={e => setPackageForm({ ...packageForm, notes: e.target.value })} /></Field>
          <Field label="SLA 准时率目标（%，如 95）"><TextInput type="number" step="any" value={packageForm.sla_on_time_target} onChange={e => setPackageForm({ ...packageForm, sla_on_time_target: e.target.value })} placeholder="空 = 不考核" /></Field>
          <Field label="SLA 错误率上限（%，如 0.5）"><TextInput type="number" step="any" value={packageForm.sla_error_target} onChange={e => setPackageForm({ ...packageForm, sla_error_target: e.target.value })} placeholder="空 = 不考核" /></Field>
          <Field label="最低承诺量 / 月（不足时月报算补差）"><TextInput type="number" step="any" value={packageForm.min_monthly_volume} onChange={e => setPackageForm({ ...packageForm, min_monthly_volume: e.target.value })} placeholder="如 1000" /></Field>
          <Field label="承诺量单位"><TextInput value={packageForm.min_volume_unit} onChange={e => setPackageForm({ ...packageForm, min_volume_unit: e.target.value })} placeholder="箱 / 柜 / 小时 / 单" /></Field>
          <Field label="取消需提前（天）"><TextInput type="number" value={packageForm.cancel_notice_days} onChange={e => setPackageForm({ ...packageForm, cancel_notice_days: e.target.value })} placeholder="如 1" /></Field>
          <Field label="取消费（承诺量的 %，只作合同记录，系统不自动收）"><TextInput type="number" step="any" value={packageForm.cancel_fee_pct} onChange={e => setPackageForm({ ...packageForm, cancel_fee_pct: e.target.value })} placeholder="如 50" /></Field>
          {WMS_TARGETS.map(([field, , label]) => (
            <Field key={field} label={label}><TextInput type="number" step="any" value={packageForm[field]} onChange={e => setPackageForm({ ...packageForm, [field]: e.target.value })} placeholder="空 = 不考核（需对接 WMS）" /></Field>
          ))}
          <div style={{ display: 'flex', gap: 8, alignItems: 'end' }}>
            <button style={primaryStyle} disabled={saving}>{saving ? '保存中…' : editingPackageId ? '保存工作包' : '建立工作包'}</button>
            {editingPackageId && <button type="button" style={secondaryStyle} onClick={resetPackage}>取消</button>}
          </div>
        </form>}
        <DataTable
          columns={[
            { key: 'package_no', label: '工作包编号' },
            { key: 'name', label: '工作包' },
            { key: 'customer', label: '甲方', render: row => customerNames[row.customer_id] || ('客户 #' + row.customer_id) },
            { key: 'warehouse_code', label: '仓库', render: row => warehouseNames[row.warehouse_code] || row.warehouse_code },
            { key: 'delivery_model', label: '模式', render: row => DELIVERY_OPTIONS.find(x => x[0] === row.delivery_model)?.[1] || row.delivery_model },
            { key: 'service_line', label: '服务线' },
            { key: 'period', label: '有效期', render: row => dateText(row.effective_from) + ' — ' + (dateText(row.effective_until) || '长期') },
            { key: 'status', label: '状态', render: row => PACKAGE_STATUS.find(x => x[0] === row.status)?.[1] || row.status },
          ]}
          rows={workPackages}
          onSelect={canWrite ? editPackage : undefined}
          empty="还没有工作包"
        />
      </section>
      {!canWrite && <div style={{ color: 'var(--tx3)', textAlign: 'center', fontSize: 12 }}>财务角色只读；新增和维护权限开放给管理员、人事和经理账号。</div>}
    </div>
  );
}
