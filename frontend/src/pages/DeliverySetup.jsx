import { useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../services/api.js';
import { Loading } from '../components/Spinner.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';
import { useNavigate } from 'react-router-dom';
import { CostCheckPanel } from './CostModel.jsx';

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
  payment_terms_days: '', currency: 'EUR', status: 'draft', notes: '', deemed_acceptance_werktage: 5,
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
function TextInput({ value, onChange, type = 'text', required = false, placeholder = '', step, min, max, title }) {
  return <input style={fieldStyle} type={type} value={value ?? ''} onChange={onChange} required={required} placeholder={placeholder} step={step} min={min} max={max} title={title} />;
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

// ── 价格：工作包的分版本价格（客户单价 / 员工工资 / 分包价 / 推荐佣金），每一版「从某日起」生效 ──
const RATE_KINDS = [
  ['customer_receivable', '客户单价（应收）'],
  ['employee_payable', '员工工资'],
  ['subcontractor_payable', '分包价'],
  ['referral_commission', '推荐佣金'],
];
const RATE_BASES = [['hour', '每小时'], ['piece', '每件'], ['container', '每柜'], ['shift', '每班'], ['day', '每天'], ['fixed', '固定']];
const WAGE_MODELS = [['hourly', '按小时'], ['piece', '计件'], ['guaranteed_piece', '计件 + 保底时薪'], ['hourly_plus_piece', '小时 + 计件奖励']];
const RATE_STATE_TAG = { current: 'ok', upcoming: 'warn' };
// 计费取整（分钟）：每条工时 / 每单按这个分钟数向上取整再计价（15 = Abrechnung im 15-Minuten-Takt），只用于每小时的客户价 / 分包价
// only increments whose hours are a finite decimal (backend delivery._billing_increment): 5 / 10 / 20 minutes are 0,0833… / 0,1666… /
// 0,3333… hours, so hours × price on the invoice could be one cent off
const BILLING_INCREMENTS = [['6', '每 6 分钟（0,1 小时）'], ['12', '每 12 分钟（0,2 小时）'], ['15', '每 15 分钟（服务合同常用）'], ['30', '每 30 分钟'], ['60', '每整小时']];
const eur = v => (v == null || v === '' ? '—' : Number(v).toLocaleString('de-DE', { minimumFractionDigits: 2, maximumFractionDigits: 4 }) + ' €');
const basisText = r => r.basis_label + (r.rate_basis === 'piece' && r.unit_code ? `（${r.unit_code}）` : '');
const blankRate = info => ({
  rate_kind: 'customer_receivable', rate_basis: info?.shortfall_price?.basis || 'hour', rate_amount: '',
  effective_from: today(), effective_until: '', unit_code: info?.package?.min_volume_unit || '',
  wage_model: '', guaranteed_hourly_floor: '', currency: 'EUR', operation_code: '', billing_increment_minutes: '',
});
const canRound = form => form.rate_basis === 'hour' && form.rate_kind !== 'employee_payable';
// 例：437 分钟（7 小时 17 分）按每 15 分钟向上取整 → 450 分钟 = 7,5 小时
const roundingExample = minutes => {
  const step = Number(minutes);
  if (!step) return '';
  const billed = Math.ceil(437 / step) * step;
  return `例：一条工时实际 437 分钟（7 小时 17 分），每 ${step} 分钟向上取整计 ${billed} 分钟 = ${(billed / 60).toLocaleString('de-DE', { maximumFractionDigits: 4 })} 小时。账单行和附件里同时显示实际分钟数和计费分钟数。`;
};

function EndRateControl({ rate, ending, setEnding, onEnd, saving }) {
  if (ending?.id === rate.id) {
    return (
      <span style={{ display: 'inline-flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
        <span style={{ fontSize: 12, color: 'var(--tx2)' }}>最后有效日</span>
        <input type="date" style={{ ...fieldStyle, minHeight: 32, width: 150, padding: '4px 8px' }} value={ending.date}
          onChange={e => setEnding({ id: rate.id, date: e.target.value })} />
        <button type="button" style={{ ...secondaryStyle, minHeight: 30 }} disabled={saving || !ending.date} onClick={() => onEnd(rate, ending.date)}>确认结束</button>
        <button type="button" style={{ ...secondaryStyle, minHeight: 30 }} onClick={() => setEnding(null)}>取消</button>
      </span>
    );
  }
  const start = dateText(rate.effective_from);
  const suggestion = dateText(rate.effective_until) || (today() > start ? today() : start);
  return <button type="button" style={{ ...secondaryStyle, minHeight: 30 }} onClick={() => setEnding({ id: rate.id, date: suggestion })}>结束这一版</button>;
}

// 议题 3：承揽工作包的客户价按小时 →「承揽按工时计价：像派遣不像承揽，请律师确认」（只读，不挡任何操作）
function ComplianceNotes({ items }) {
  if (!(items || []).length) return <span style={{ color: 'var(--tx3)' }}>—</span>;
  return <span style={{ color: '#a43521', fontSize: 12 }}>{items.map(w => <div key={w.work_package_id} title={w.text}>⚖ {w.package_no}：承揽按工时计价，请律师确认</div>)}</span>;
}

function PackageRates({ token, packageId, onClose }) {
  const [info, setInfo] = useState(null);
  const [form, setForm] = useState(blankRate(null));
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [saving, setSaving] = useState(false);
  const [showHistory, setShowHistory] = useState(false);
  const [ending, setEnding] = useState(null);

  async function load(resetForm = false) {
    try {
      const result = await api(`/api/v1/delivery/packages/${packageId}/rates`, { token });
      setInfo(result);
      if (resetForm) setForm(blankRate(result));
      setError('');
    } catch (err) {
      setError(err.message || '读取价格失败');
    }
  }
  useEffect(() => { setInfo(null); setNotice(''); setEnding(null); load(true); }, [packageId, token]); // eslint-disable-line react-hooks/exhaustive-deps

  async function submit(event) {
    event.preventDefault();
    if (form.rate_amount === '' || Number.isNaN(Number(form.rate_amount))) { setError('请填金额（数字，例如 28.50）'); return; }
    const isWage = form.rate_kind === 'employee_payable';
    const body = {
      rate_kind: form.rate_kind, rate_basis: form.rate_basis, rate_amount: Number(form.rate_amount),
      effective_from: form.effective_from, effective_until: form.effective_until || null,
      unit_code: form.rate_basis === 'piece' ? (form.unit_code.trim() || null) : null,
      operation_code: (form.operation_code || '').trim() || null,
      currency: form.currency || 'EUR',
      wage_model: isWage ? (form.wage_model || null) : null,
      guaranteed_hourly_floor: isWage && form.guaranteed_hourly_floor !== '' ? Number(form.guaranteed_hourly_floor) : null,
      billing_increment_minutes: canRound(form) && form.billing_increment_minutes ? Number(form.billing_increment_minutes) : null,
    };
    setSaving(true);
    setError('');
    setNotice('');
    try {
      const out = await api(`/api/v1/delivery/packages/${packageId}/rates`, { method: 'POST', token, body });
      const closed = (out.closed || []).map(c => dateText(c.effective_until));
      setNotice('新价格已保存，从 ' + dateText(out.rate.effective_from) + ' 起生效'
        + (closed.length ? `；上一版已自动结束到 ${closed.join('、')}` : '')
        + ((out.warnings || []).length ? '。注意：' + out.warnings.join('；') : ''));
      await load(true);
    } catch (err) {
      setError(err.message || '价格保存失败');
    } finally {
      setSaving(false);
    }
  }

  async function endRate(rate, until) {
    setSaving(true);
    setError('');
    setNotice('');
    try {
      await api(`/api/v1/delivery/rates/${rate.id}/end`, { method: 'POST', token, body: { effective_until: until } });
      setEnding(null);
      setNotice(`「${rate.kind_label} · ${basisText(rate)}」${eur(rate.rate_amount)} 最后有效到 ${until}`);
      await load();
    } catch (err) {
      setError(err.message || '结束价格失败');
    } finally {
      setSaving(false);
    }
  }

  const boxStyle = { border: '1px solid var(--bd)', borderRadius: 14, padding: 16, margin: '0 0 16px', background: 'var(--bg)' };
  if (!info) return <div style={boxStyle}>{error ? <span role="alert" style={{ color: '#a43521' }}>{error}</span> : '读取价格…'}</div>;
  const rates = info.rates || [];
  const live = rates.filter(r => r.state === 'current' || r.state === 'upcoming');
  const m = info.margin || {};
  const factor = Number(info.employer_cost_factor || 0).toLocaleString('de-DE', { maximumFractionDigits: 4 });
  const isWage = form.rate_kind === 'employee_payable';
  const pkgUnit = info.package.min_volume_unit || '';
  const canEnd = r => info.can_write && r.status === 'active' && (r.state === 'current' || r.state === 'upcoming');
  const endProps = { ending, setEnding, onEnd: endRate, saving };

  return (
    <div style={boxStyle}>
      <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap', alignItems: 'flex-start' }}>
        <div>
          <h3 style={{ margin: '0 0 4px', fontSize: 16, color: 'var(--tx)' }}>价格 · {info.package.package_no} {info.package.name}</h3>
          <p style={{ margin: 0, color: 'var(--tx2)', fontSize: 12 }}>每种价格按「从某日起」分版本保存：录新价格时，同一种价格的上一版自动结束到前一天，历史价格不会被改写。</p>
        </div>
        <button type="button" style={secondaryStyle} onClick={onClose}>关闭价格</button>
      </div>
      {error && <div role="alert" style={{ color: '#a43521', margin: '10px 0 0', fontSize: 13 }}>{error}</div>}
      {notice && <div role="status" style={{ color: '#257044', margin: '10px 0 0', fontSize: 13 }}>{notice}</div>}
      {/* 议题 3（只读提示，不挡操作）：承揽工作包的客户价按小时 */}
      {(info.compliance_warnings || []).map(w => <div key={w.work_package_id} role="note" style={{ color: '#a43521', border: '1px solid #d88873', borderRadius: 10, padding: '8px 10px', margin: '10px 0 0', fontSize: 13 }}>⚖ {w.text}</div>)}

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10, margin: '14px 0' }}>
        {RATE_KINDS.map(([kind, label]) => {
          const rows = live.filter(r => r.rate_kind === kind);
          return (
            <div key={kind} style={{ border: '1px solid var(--bd)', borderRadius: 12, padding: 12, background: 'var(--bg2)' }}>
              <div style={{ fontSize: 12, color: 'var(--tx2)', fontWeight: 700, marginBottom: 6 }}>{label}</div>
              {rows.length === 0 ? <div style={{ color: 'var(--tx3)', fontSize: 13 }}>还没有</div> : rows.map(r => (
                <div key={r.id} style={{ padding: '6px 0', borderTop: '1px dashed var(--bd)' }}>
                  <div><b style={{ fontSize: 16, color: 'var(--tx)' }}>{eur(r.rate_amount)}</b> <span style={{ color: 'var(--tx2)', fontSize: 13 }}>{basisText(r)}</span>{' '}
                    <span className={'mj-tag ' + (RATE_STATE_TAG[r.state] || '')}>{r.state_label}</span></div>
                  <div style={{ fontSize: 12, color: 'var(--tx2)' }}>
                    {dateText(r.effective_from)} 起{r.effective_until ? `，到 ${dateText(r.effective_until)}` : '，长期'}
                    {r.wage_model_label ? ' · ' + r.wage_model_label : ''}
                    {r.guaranteed_hourly_floor != null ? ` · 保底 ${eur(r.guaranteed_hourly_floor)} / 小时` : ''}
                    {r.operation_code ? ' · 作业 ' + r.operation_code : ''}
                    {r.increment_label ? ' · ' + r.increment_label : ''}
                  </div>
                  {r.warning && <div style={{ fontSize: 12, color: '#a43521', marginTop: 3 }}>{r.warning}</div>}
                  {canEnd(r) && <div style={{ marginTop: 5 }}><EndRateControl rate={r} {...endProps} /></div>}
                </div>
              ))}
            </div>
          );
        })}
      </div>

      <div style={{ border: '1px solid var(--bd)', borderRadius: 12, padding: 12, background: 'var(--bg2)', marginBottom: 10 }}>
        {m.available ? (
          <div style={{ fontSize: 14, color: 'var(--tx)' }}>
            每小时毛利：客户价 {eur(m.customer_rate)} − 员工时薪 {eur(m.hourly_wage)} × 雇主成本系数 {factor} = <b>{eur(m.margin_per_hour)}</b> 毛利 / 小时{' '}
            {m.loss ? <span className="mj-tag bad">亏本：客户价不够付工资和雇主成本</span>
              : <span className="mj-tag ok">毛利率 {m.margin_pct == null ? '—' : (m.margin_pct * 100).toLocaleString('de-DE', { maximumFractionDigits: 1 }) + ' %'}</span>}
          </div>
        ) : <div style={{ fontSize: 13, color: 'var(--tx2)' }}>每小时毛利：{m.text || '—'}</div>}
        <div style={{ fontSize: 12, color: 'var(--tx3)', marginTop: 4 }}>
          雇主成本系数 {factor} = 1 + 社保率 + 年假准备金率 + 病假准备金率（管理员在「系统设置」里改）；按今天（{dateText(info.as_of)}）生效的每小时价格计算。今天的法定最低工资 {eur(info.minimum_wage)} / 小时。
        </div>
        {info.shortfall_price && <div style={{ fontSize: 12, color: info.shortfall_price.rate_id ? 'var(--tx2)' : '#a43521', marginTop: 4 }}>{info.shortfall_price.text}</div>}
      </div>

      {/* 成本测算：每条客户价和最低报价比、每条员工工资和工资假设比（只给管理员 / 财务 / 经理，别人看不到这一块） */}
      <CostCheckPanel token={token} packageId={packageId} refreshKey={live.map(r => `${r.id}:${r.state}`).join(',')} />

      {info.can_write && (
        <form onSubmit={submit} style={{ border: '1px solid var(--bd)', borderRadius: 12, padding: 12, background: 'var(--bg2)', marginBottom: 10 }}>
          <div style={{ fontWeight: 800, color: 'var(--tx)', marginBottom: 4 }}>新价格（从某日起）</div>
          <div style={{ fontSize: 12, color: 'var(--tx2)', marginBottom: 10 }}>
            价格涨了 / 降了：在这里录新的一版，填从哪天起生效。旧的一版会自动结束到前一天，以前月份的月报和账单仍按旧价格算。新价格的开始日必须晚于这种价格最近一版的开始日。
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 12, alignItems: 'end' }}>
            <Field label="价格类型"><SelectInput value={form.rate_kind} required onChange={e => setForm({ ...form, rate_kind: e.target.value, wage_model: '', guaranteed_hourly_floor: '', rate_basis: e.target.value === 'employee_payable' ? 'hour' : form.rate_basis })} options={RATE_KINDS} placeholder="选择价格类型" /></Field>
            <Field label="计价方式"><SelectInput value={form.rate_basis} required onChange={e => setForm({ ...form, rate_basis: e.target.value })} options={RATE_BASES} placeholder="选择计价方式" /></Field>
            <Field label={`金额（${form.currency || 'EUR'}）`}><TextInput type="number" step="0.01" value={form.rate_amount} required onChange={e => setForm({ ...form, rate_amount: e.target.value })} placeholder="例如 28.50" /></Field>
            {form.rate_basis === 'piece' && <Field label="计件单位"><TextInput value={form.unit_code} onChange={e => setForm({ ...form, unit_code: e.target.value })} placeholder={pkgUnit || '件 / 箱 / 托'} /></Field>}
            <Field label="作业代码（可空 = 整个工作包）">
              <input style={fieldStyle} list={`rate-ops-${packageId}`} value={form.operation_code} maxLength={50}
                onChange={e => setForm({ ...form, operation_code: e.target.value.toUpperCase() })} placeholder="例如 REP_LABOR、RET_INSPECT、CNT_U40" />
              <datalist id={`rate-ops-${packageId}`}>
                {(info.operation_options || []).map(o => <option key={o.code} value={o.code}>{o.name}（{o.unit}）</option>)}
              </datalist>
            </Field>
            {canRound(form) && <Field label="计费取整（分钟）"><SelectInput value={form.billing_increment_minutes} onChange={e => setForm({ ...form, billing_increment_minutes: e.target.value })} options={BILLING_INCREMENTS} placeholder="不取整（按实际时间）" /></Field>}
            {isWage && <Field label="工资方式"><SelectInput value={form.wage_model} onChange={e => setForm({ ...form, wage_model: e.target.value })} options={WAGE_MODELS} placeholder="自动（按计价方式）" /></Field>}
            {isWage && form.rate_basis !== 'hour' && <Field label="保底时薪（€ / 小时，可空）"><TextInput type="number" step="0.01" value={form.guaranteed_hourly_floor} onChange={e => setForm({ ...form, guaranteed_hourly_floor: e.target.value })} placeholder={'至少 ' + eur(info.minimum_wage)} /></Field>}
            <Field label="从哪天起生效"><TextInput type="date" value={form.effective_from} required onChange={e => setForm({ ...form, effective_from: e.target.value })} /></Field>
            <Field label="到哪天（可空 = 长期）"><TextInput type="date" value={form.effective_until} onChange={e => setForm({ ...form, effective_until: e.target.value })} /></Field>
            <button style={primaryStyle} disabled={saving}>{saving ? '保存中…' : '保存新价格'}</button>
          </div>
          {form.rate_basis === 'piece' && pkgUnit && form.unit_code.trim() && form.unit_code.trim() !== pkgUnit && form.rate_kind === 'customer_receivable' && (
            <div style={{ fontSize: 12, color: '#a43521', marginTop: 8 }}>注意：计件单位「{form.unit_code.trim()}」和工作包的承诺量单位「{pkgUnit}」不一样，月报的最低承诺量补差不会用这条价格。</div>
          )}
          {isWage && form.rate_basis === 'hour' && <div style={{ fontSize: 12, color: 'var(--tx2)', marginTop: 8 }}>员工时薪不能低于生效当天的法定最低工资（MiLoG，今天是 {eur(info.minimum_wage)} / 小时），否则系统拒绝保存。</div>}
          {canRound(form) && form.billing_increment_minutes && <div style={{ fontSize: 12, color: 'var(--tx2)', marginTop: 8 }}>{roundingExample(form.billing_increment_minutes)}</div>}
          {form.rate_kind === 'customer_receivable' && (
            <div style={{ fontSize: 12, color: 'var(--tx3)', marginTop: 8 }}>
              账单只认这里的客户价：工时表按「每小时」（不限作业的那条）、柜按「每柜」（先找柜型作业代码如 CNT_U40，再找不限作业的）、作业记录按作业代码的「每件」或「每小时」价，没有时用同单位的不限作业「每件」价。
              {info.package.delivery_model === 'werkvertrag' && form.rate_basis === 'hour' && <span style={{ color: '#a43521' }}> 注意：这是承揽合同（Werkvertrag），承揽应按结果计价（每件 / 每柜）；按小时结算是隐性派遣的迹象，开票时会提醒。</span>}
            </div>
          )}
        </form>
      )}

      <button type="button" style={secondaryStyle} onClick={() => setShowHistory(!showHistory)}>{showHistory ? '收起历史' : `历史价格（全部 ${rates.length} 版）`}</button>
      {showHistory && (
        <div style={{ marginTop: 10 }}>
          <DataTable
            columns={[
              { key: 'kind_label', label: '类型' },
              { key: 'basis', label: '计价方式', render: basisText },
              { key: 'rate_amount', label: '金额', render: r => eur(r.rate_amount) },
              { key: 'operation_code', label: '作业代码', render: r => r.operation_code || '整个工作包' },
              { key: 'billing_increment_minutes', label: '计费取整', render: r => (r.billing_increment_minutes ? `${r.billing_increment_minutes} 分钟` : '—') },
              { key: 'period', label: '有效期', render: r => dateText(r.effective_from) + ' — ' + (dateText(r.effective_until) || '长期') },
              { key: 'state', label: '状态', render: r => <span className={'mj-tag ' + (RATE_STATE_TAG[r.state] || '')}>{r.state_label}</span> },
              { key: 'created_by', label: '录入人', render: r => (r.created_by || '—') + ' · ' + dateText(r.created_at) },
              { key: 'actions', label: '操作', render: r => (canEnd(r) ? <EndRateControl rate={r} {...endProps} /> : '—') },
            ]}
            rows={rates}
            empty="还没有价格"
          />
        </div>
      )}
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
  const [pricePackageId, setPricePackageId] = useState(null);   // 工作包的「价格」面板
  const priceRef = useRef(null);
  const canWrite = ['admin', 'hr', 'mgr'].includes(user?.role);
  function openPrices(packageId) {
    setPricePackageId(packageId);
    window.setTimeout(() => priceRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 60);
  }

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
      deemed_acceptance_werktage: contract.deemed_acceptance_werktage ?? 5,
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
      deemed_acceptance_werktage: contractForm.deemed_acceptance_werktage === '' ? null : Number(contractForm.deemed_acceptance_werktage),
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
    setPricePackageId(workPackage.id);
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
  // deep link from 关系网 / 仓库作业 (#customer-warehouse-links): scroll to ① 甲方 × 仓库 once the data is there
  const loaded = !!data;
  useEffect(() => {
    if (loaded && window.location.hash === '#customer-warehouse-links') document.getElementById('customer-warehouse-links')?.scrollIntoView({ block: 'start' });
  }, [loaded]);
  if (loading && !data) return <Loading />;
  const customers = data?.customers || [];
  const warehouses = data?.warehouses || [];
  const links = data?.customer_warehouse_links || [];
  const contracts = data?.contracts || [];
  const workPackages = data?.work_packages || [];
  const liveContracts = contracts.filter(c => !['expired', 'cancelled'].includes(c.status));
  const noEntity = entities.length ? liveContracts.filter(c => !c.entity_id).length : 0;
  const livePackages = workPackages.filter(p => ['draft', 'active', 'paused'].includes(p.status));
  // 议题 3（只读提示）：承揽工作包按小时计价
  const werkHourly = livePackages.filter(p => (p.compliance_warnings || []).length).length;
  const steps = [
    { label: '甲方 × 仓库', sub: links.length ? `${links.length} 个关联` : '还没有', state: links.length ? 'done' : 'cur', help: '先在「财务中心 › 客户」建甲方，再在这里把甲方和它的仓库关联起来。只有关联后才能建工作包。' },
    { label: '客户合同', sub: noEntity ? `${noEntity} 份没选签约公司` : liveContracts.length ? `${liveContracts.length} 份有效` : '还没有', state: noEntity ? 'bad' : liveContracts.length ? 'done' : links.length ? 'cur' : 'todo',
      help: '每份合同选交付模式（派遣 / 承揽 / 服务）和签约的集团公司：客户要自己指挥工人 → Rental 579 派遣；客户只要结果 → Yuan Bo 承揽。系统拒绝不匹配的组合。承揽 / 服务合同还要填「视为认可期限」（Werktage，默认 5）：甲方收到交付证明后这么多个 Werktage 没有异议就可以开票。' },
    { label: '工作包', sub: livePackages.length ? `${livePackages.length} 个在执行` : '还没有', state: livePackages.length ? 'done' : liveContracts.length ? 'cur' : 'todo', help: '合同下按仓库建工作包：计价方式（小时 / 柜 / 件）、结算周期、交付模式——工时、结算和内部结算都按它算。' },
    { label: '驻场派工', state: 'todo', help: '在「驻场编制」把员工派到工作包；派到派遣工作包的员工自动按 GVP 工资底线和 9 / 18 个月规则检查。', onClick: () => navigate('/staffing') },
    { label: '工时 → 结算 → 账单', state: 'todo', help: '工时记录按工作包入账 → 工资月 / 供应商结算 → 甲方账单按合同计价生成。', onClick: () => navigate('/timesheets') },
  ];

  return (
    <div style={{ maxWidth: 1320, margin: '0 auto', padding: '8px 0 28px' }}>
      <ProcessGuide title="客户合同与工作包的流程" page="客户合同与工作包" path="/delivery-setup" token={token} steps={steps}
        facts={{ 甲方: customers.length, 仓库: warehouses.length, 关联: links.length, 有效合同: liveContracts.length, 执行中工作包: livePackages.length }}
        warnings={[...(noEntity ? [`${noEntity} 份有效合同还没选签约公司`] : []),
          ...(werkHourly ? [`${werkHourly} 个承揽工作包按工时计价：像派遣不像承揽，请律师确认`] : [])]} />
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

      <section id="customer-warehouse-links" style={cardStyle}>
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
          {contractForm.delivery_model !== 'aueg' && <Field label="视为认可期限（Werktage，1–30）"><TextInput type="number" min="1" max="30" step="1" value={contractForm.deemed_acceptance_werktage} required onChange={e => setContractForm({ ...contractForm, deemed_acceptance_werktage: e.target.value })} title="甲方收到交付证明 / SLA 月报后多少个 Werktage（周一到周六，不含法定节假日）内没有异议就视为认可；SLA 月报的期限句和承揽 / 服务的开票都按它，已登记的交付证明保留登记时的天数" /></Field>}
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
            { key: 'deemed_acceptance_werktage', label: '视为认可', render: row => row.delivery_model === 'aueg' ? '—' : `${row.deemed_acceptance_werktage ?? 5} 个 Werktage` },
            { key: 'status', label: '状态', render: row => CONTRACT_STATUS.find(x => x[0] === row.status)?.[1] || row.status },
            // 议题 3（只读提示）：合同下有承揽工作包按小时计价
            { key: 'compliance', label: '合规提示', render: row => <ComplianceNotes items={row.compliance_warnings} /> },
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
        <div ref={priceRef}>
          {pricePackageId && <PackageRates token={token} packageId={pricePackageId} onClose={() => setPricePackageId(null)} />}
        </div>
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
            { key: 'compliance', label: '合规提示', render: row => <ComplianceNotes items={row.compliance_warnings} /> },
            { key: 'prices', label: '价格', render: row => <button type="button" style={{ ...secondaryStyle, minHeight: 30 }} onClick={event => { event.stopPropagation(); openPrices(row.id); }}>{pricePackageId === row.id ? '价格（已打开）' : '价格'}</button> },
          ]}
          rows={workPackages}
          onSelect={canWrite ? editPackage : row => openPrices(row.id)}
          empty="还没有工作包"
        />
      </section>
      {!canWrite && <div style={{ color: 'var(--tx3)', textAlign: 'center', fontSize: 12 }}>财务角色：合同和工作包只读（新增和维护开放给管理员、人事和经理账号）；工作包的价格可以录入和结束——在「③ 仓库工作包」那一行点「价格」。</div>}
    </div>
  );
}
