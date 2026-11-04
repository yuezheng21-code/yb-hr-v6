import { Fragment, useEffect, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';

/**
 * 费用标准与毛利测算（专项方案 4.3）：参数 → 标准工时 → 成本 → 最低报价 → 对比客户价 → 调价 / 接受。
 * 只给管理员、财务、经理。这里只算和提示，不改任何价格、工资或账单。
 */
const C = '/api/v1/cost-model';
const isoToday = () => { const n = new Date(); return [n.getFullYear(), String(n.getMonth() + 1).padStart(2, '0'), String(n.getDate()).padStart(2, '0')].join('-'); };
export const eur = v => (v == null || v === '' ? '—' : Number(v).toLocaleString('de-DE', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + ' €');
const pct = v => (v == null || v === '' ? '—' : (Number(v) * 100).toLocaleString('de-DE', { maximumFractionDigits: 2 }) + ' %');
const num = v => (v == null || v === '' ? '—' : Number(v).toLocaleString('de-DE', { maximumFractionDigits: 2 }));
const de = d => (d ? new Date(d + 'T00:00:00').toLocaleDateString('de-DE') : '—');
const KIND = { customer_receivable: '客户价', employee_payable: '员工工资' };
const BASIS = { hour: '每小时', piece: '每件', container: '每柜', shift: '每班', day: '每天', fixed: '固定价' };
const RATE_STATE = { current: '当前', upcoming: '将生效' };
const VERSION_STATE = { current: ['当前', 'ok'], upcoming: ['将生效', 'warn'], past: ['历史', ''] };
export const CHECK = {
  below_minimum: ['低于最低报价', 'bad'], ok: ['正常', 'ok'], no_standard: ['没有标准工时', 'warn'], not_comparable: ['不比较', ''],
  no_parameters: ['没有参数', 'warn'], below_level_wage: ['低于工资假设', 'warn'], below_minimum_wage: ['低于最低工资', 'bad'],
};

/** 「客户合同与工作包 › 价格」旁边的小面板：这个工作包的每条价格和成本测算比一比。没有权限的人不显示。 */
export function CostCheckPanel({ token, packageId, refreshKey }) {
  const [data, setData] = useState(null);
  const [hidden, setHidden] = useState(false);
  const navigate = useNavigate();
  useEffect(() => {
    let alive = true;
    api(`${C}/packages/${packageId}`, { token }).then(d => { if (alive) { setData(d); setHidden(false); } })
      .catch(() => { if (alive) setHidden(true); });
    return () => { alive = false; };
  }, [packageId, refreshKey, token]);
  if (hidden || !data) return null;
  const rows = data.rows || [];
  return (
    <div style={{ border: '1px solid var(--bd)', borderRadius: 12, padding: 12, background: 'var(--bg2)', marginBottom: 10 }}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
        <b style={{ color: 'var(--tx)' }}>成本测算</b>
        <span className={`mj-tag ${data.below_minimum ? 'bad' : 'ok'}`}>{data.summary}</span>
        <span style={{ flex: 1 }} />
        <button type="button" className="mz-btn mz-btn-s" onClick={() => navigate(`/cost-model?package=${packageId}`)}>费用标准与毛利测算 →</button>
      </div>
      <div style={{ fontSize: 12, color: 'var(--tx3)', margin: '4px 0 6px' }}>
        按{data.entity_name || '默认'}的参数（{data.parameters ? `${de(data.parameters.effective_from)} 起，目标毛利 ${pct(data.parameters.target_margin)}` : '没有参数'}）
        {data.parameters_note ? `：${data.parameters_note}` : ''}。只提示，不改价格。
      </div>
      {!rows.length ? <div style={{ fontSize: 12, color: 'var(--tx2)' }}>还没有当前或将生效的客户价 / 员工工资。</div> : (
        <div style={{ display: 'grid', gap: 4 }}>
          {rows.map(r => (
            <div key={r.rate_id} style={{ fontSize: 12, color: 'var(--tx2)', display: 'flex', gap: 6, alignItems: 'baseline', flexWrap: 'wrap' }}>
              <span className={`mj-tag ${CHECK[r.status]?.[1] || ''}`}>{CHECK[r.status]?.[0] || r.status}</span>
              <b style={{ color: 'var(--tx)' }}>{KIND[r.rate_kind]} · {r.operation_code || '不限作业'} · {BASIS[r.rate_basis] || r.rate_basis}</b>
              {r.state === 'upcoming' && <span>（{de(r.effective_from)} 起）</span>}
              <span style={{ color: r.status === 'below_minimum' || r.status === 'below_minimum_wage' ? '#a43521' : 'var(--tx2)' }}>{r.text}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function ParametersForm({ token, meta, entityId, current, onSaved }) {
  const toast = useToast();
  const blank = () => ({
    effective_from: isoToday(),
    wage_l1: current?.wage_l1 ?? '', wage_l2: current?.wage_l2 ?? 15.5, wage_l3: current?.wage_l3 ?? 17.5, wage_efk: current?.wage_efk ?? 19.5,
    allowance_l1: current?.allowance_l1 ?? 0, allowance_l2: current?.allowance_l2 ?? 0, allowance_l3: current?.allowance_l3 ?? 0, allowance_efk: current?.allowance_efk ?? 0,
    employer_pct: current ? Math.round(current.employer_rate * 10000) / 100 : 23, idle_pct: current ? Math.round(current.non_productive_share * 10000) / 100 : 15,
    overhead_per_hour: current?.overhead_per_hour ?? 4, margin_pct: current ? Math.round(current.target_margin * 10000) / 100 : 25, note: '',
  });
  const [f, setF] = useState(blank);
  const [saving, setSaving] = useState(false);
  useEffect(() => { setF(blank()); }, [entityId, current?.id]); // eslint-disable-line react-hooks/exhaustive-deps
  const set = (k, v) => setF(x => ({ ...x, [k]: v }));
  const n = v => (v === '' || v == null ? null : Number(v));
  const submit = async (e) => {
    e.preventDefault();
    setSaving(true);
    try {
      await api(`${C}/parameters`, { method: 'POST', token, body: {
        entity_id: entityId || null, effective_from: f.effective_from,
        wage_l1: n(f.wage_l1), wage_l2: n(f.wage_l2), wage_l3: n(f.wage_l3), wage_efk: n(f.wage_efk),
        allowance_l1: n(f.allowance_l1) || 0, allowance_l2: n(f.allowance_l2) || 0, allowance_l3: n(f.allowance_l3) || 0, allowance_efk: n(f.allowance_efk) || 0,
        employer_rate: n(f.employer_pct) / 100, non_productive_share: n(f.idle_pct) / 100, overhead_per_hour: n(f.overhead_per_hour),
        target_margin: n(f.margin_pct) / 100, note: f.note,
      } });
      toast('新一版参数已保存：从生效日起用，之前的测算不变', 'ok');
      onSaved();
    } catch (err) { toast(err.message, 'err'); } finally { setSaving(false); }
  };
  const field = (k, label, extra = {}) => (
    <label style={{ display: 'grid', gap: 3, fontSize: 12, color: 'var(--tx2)' }}>{label}
      <input className="mz-input" type="number" step="0.01" min="0" value={f[k]} onChange={e => set(k, e.target.value)} {...extra} /></label>
  );
  return (
    <form onSubmit={submit} className="mz-card" style={{ marginTop: 10 }}>
      <b>录新一版参数（{entityId ? (meta.entities.find(x => x.id === entityId)?.name || '') : '默认（所有公司）'}）</b>
      <div className="mz-muted" style={{ margin: '4px 0 10px' }}>只能从今天或以后生效；已有的版本不能改，过去的测算保持原样。工资假设不能低于生效日的法定最低工资（今天 {eur(meta.minimum_wage)} / 小时）。{meta.suggested_label}。</div>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 10 }}>
        <label style={{ display: 'grid', gap: 3, fontSize: 12, color: 'var(--tx2)' }}>生效日
          <input className="mz-input" type="date" value={f.effective_from} onChange={e => set('effective_from', e.target.value)} required /></label>
        {field('wage_l1', 'L1 时薪 €（空 = 当天最低工资）', { placeholder: '最低工资' })}
        {field('wage_l2', 'L2 时薪 €', { required: true })}
        {field('wage_l3', 'L3 时薪 €', { required: true })}
        {field('wage_efk', 'EFK 时薪 €', { required: true })}
        {field('allowance_l1', 'L1 资质津贴 € / 小时')}
        {field('allowance_l2', 'L2 资质津贴 € / 小时')}
        {field('allowance_l3', 'L3 资质津贴 € / 小时')}
        {field('allowance_efk', 'EFK 资质津贴 € / 小时')}
        {field('employer_pct', '雇主附加成本率 %', { required: true })}
        {field('idle_pct', '非生产时间比例 %', { required: true })}
        {field('overhead_per_hour', '管理费 € / 生产小时', { required: true })}
        {field('margin_pct', '目标毛利率 %', { required: true })}
      </div>
      <label style={{ display: 'grid', gap: 3, fontSize: 12, color: 'var(--tx2)', marginTop: 10 }}>说明（为什么改）
        <input className="mz-input" value={f.note} maxLength={500} onChange={e => set('note', e.target.value)} placeholder="例如：2027 年社保费率调整" /></label>
      <div style={{ marginTop: 10 }}><button className="mz-btn mz-btn-p" disabled={saving}>{saving ? '保存中…' : '保存新版本'}</button></div>
    </form>
  );
}

function StandardForm({ token, meta, preset, onSaved, onCancel }) {
  const toast = useToast();
  const [f, setF] = useState({ operation_code: preset?.operation_code || '', effective_from: isoToday(), basis: preset?.basis || 'unit',
    minutes: preset?.minutes ?? '', level: preset?.level || 'L1', unit_label: preset?.unit_label || '', materials: preset?.materials ?? 0, note: '' });
  const [saving, setSaving] = useState(false);
  const set = (k, v) => setF(x => ({ ...x, [k]: v }));
  const submit = async (e) => {
    e.preventDefault();
    setSaving(true);
    try {
      await api(`${C}/standards`, { method: 'POST', token, body: { ...f, minutes: f.minutes === '' ? null : Number(f.minutes), materials: Number(f.materials || 0) } });
      toast(`${f.operation_code} 的新标准工时已保存`, 'ok');
      onSaved();
    } catch (err) { toast(err.message, 'err'); } finally { setSaving(false); }
  };
  const lbl = { display: 'grid', gap: 3, fontSize: 12, color: 'var(--tx2)' };
  return (
    <form onSubmit={submit} className="mz-card" style={{ marginTop: 10 }}>
      <b>{preset ? `改 ${preset.operation_code} 的标准工时（录新一版）` : '给一个作业代码录标准工时'}</b>
      <div className="mz-muted" style={{ margin: '4px 0 10px' }}>只能从今天或以后生效，旧版本保留。按客户分档的代码（例如 REP_TEST_PHONE、REP_FLAT_SCREEN）先在「作业记录 › 作业类型」里建代码，再来这里录。安全测试（REP_SAFETY、BATT）的标准工时只用来算成本，不用来计件。</div>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 10 }}>
        <label style={lbl}>作业代码
          <select className="mz-select" value={f.operation_code} onChange={e => set('operation_code', e.target.value)} disabled={!!preset} required>
            <option value="">选择…</option>{meta.operation_options.map(o => <option key={o.code} value={o.code}>{o.code} {o.name}</option>)}
          </select></label>
        <label style={lbl}>生效日<input className="mz-input" type="date" value={f.effective_from} onChange={e => set('effective_from', e.target.value)} required /></label>
        <label style={lbl}>计量方式<select className="mz-select" value={f.basis} onChange={e => set('basis', e.target.value)}>
          {meta.bases.map(b => <option key={b.basis} value={b.basis}>{b.label}</option>)}</select></label>
        <label style={lbl}>{f.basis === 'hour' ? '每个时间块的分钟数' : '标准分钟 / 单位'}<input className="mz-input" type="number" step="0.1" min="0.1" value={f.minutes} onChange={e => set('minutes', e.target.value)} required /></label>
        <label style={lbl}>资质等级<select className="mz-select" value={f.level} onChange={e => set('level', e.target.value)}>
          {meta.levels.map(l => <option key={l.level} value={l.level}>{l.label}</option>)}</select></label>
        <label style={lbl}>单位<input className="mz-input" value={f.unit_label} maxLength={20} onChange={e => set('unit_label', e.target.value)} placeholder={f.basis === 'hour' ? '15 分钟' : '件 / 包裹 / 托'} /></label>
        <label style={lbl}>材料 € / 单位<input className="mz-input" type="number" step="0.01" min="0" value={f.materials} onChange={e => set('materials', e.target.value)} /></label>
      </div>
      <label style={{ ...lbl, marginTop: 10 }}>说明<input className="mz-input" value={f.note} maxLength={500} onChange={e => set('note', e.target.value)} placeholder="例如：现场测时 30 件的中位数" /></label>
      <div style={{ marginTop: 10, display: 'flex', gap: 8 }}>
        <button className="mz-btn mz-btn-p" disabled={saving}>{saving ? '保存中…' : '保存新版本'}</button>
        <button type="button" className="mz-btn" onClick={onCancel}>取消</button>
      </div>
    </form>
  );
}

export default function CostModel({ token }) {
  const toast = useToast();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const [tab, setTab] = useState(params.get('package') ? 'packages' : 'calc');
  const [on, setOn] = useState(isoToday());
  const [entityId, setEntityId] = useState(null);
  const [meta, setMeta] = useState(null);       // parameters listing (entities, versions)
  const [stds, setStds] = useState(null);
  const [calc, setCalc] = useState(null);
  const [pkgs, setPkgs] = useState(null);
  const [pkgId, setPkgId] = useState(params.get('package') ? Number(params.get('package')) : null);
  const [pkg, setPkg] = useState(null);
  const [stdEdit, setStdEdit] = useState(null);  // null | {} (new) | standard (edit)
  const [open, setOpen] = useState(null);        // formula row
  const [error, setError] = useState('');

  const loadMeta = () => Promise.all([api(`${C}/parameters`, { token }), api(`${C}/standards`, { token })])
    .then(([p, s]) => { setMeta(p); setStds(s); }).catch(e => setError(e.message));
  const loadCalc = () => api(`${C}/calc?on=${on}${entityId ? `&entity_id=${entityId}` : ''}`, { token }).then(setCalc).catch(e => { setCalc(null); toast(e.message, 'err'); });
  const loadPkgs = () => api(`${C}/packages?on=${on}`, { token }).then(setPkgs).catch(e => toast(e.message, 'err'));
  useEffect(() => { loadMeta(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (meta) { loadCalc(); loadPkgs(); } }, [meta, on, entityId]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!pkgId) { setPkg(null); return; }
    api(`${C}/packages/${pkgId}?on=${on}`, { token }).then(setPkg).catch(e => toast(e.message, 'err'));
  }, [pkgId, on]); // eslint-disable-line react-hooks/exhaustive-deps

  if (error) return <div className="mz"><div className="mz-card" role="alert">{error}</div></div>;
  if (!meta || !stds) return <Loading />;
  const reload = () => { loadMeta(); };
  const versionsOf = id => meta.versions.filter(v => (v.entity_id || null) === (id || null));
  const currentOf = id => versionsOf(id).filter(v => v.state === 'current').slice(-1)[0] || null;
  const ownEntities = new Set(meta.versions.filter(v => v.entity_id).map(v => v.entity_id));
  const byCode = {};
  stds.versions.forEach(v => { byCode[v.operation_code] = [...(byCode[v.operation_code] || []), v]; });
  // per code the version valid today, else the next one
  const currentStds = Object.values(byCode).map(vs => vs.find(v => v.state === 'current') || vs.find(v => v.state === 'upcoming')).filter(Boolean);
  const upcomingStd = code => stds.versions.find(v => v.operation_code === code && v.state === 'upcoming');
  const below = (pkgs?.packages || []).filter(p => p.below_minimum).length;
  const wageWarn = (pkgs?.packages || []).filter(p => p.wage_warnings).length;
  const l1 = calc?.levels?.find(l => l.level === 'L1');

  const steps = [
    { label: '参数', sub: `默认${ownEntities.size ? ` + ${ownEntities.size} 家公司` : ''}`, state: 'done', onClick: () => setTab('params'),
      help: '工资（L1 = 当天最低工资，L2 / L3 / EFK）、资质津贴、雇主附加成本、非生产时间、管理费、目标毛利。按集团公司分（Yuan Bo / CDW / Rental 579），没有自己参数的公司用默认。都是建议值，财务按实际改。' },
    { label: '标准工时', sub: `${currentStds.length} 个作业代码`, state: currentStds.length ? 'done' : 'cur', onClick: () => setTab('standards'),
      help: '每个作业代码：标准分钟、要几级资质、材料。先用建议值，拿到现场测时（或客户历史数据的中位数）后录新一版。' },
    { label: '成本', sub: l1 ? `L1 ${eur(l1.loaded_hourly)} / 生产小时` : '', state: calc ? 'done' : 'todo', onClick: () => setTab('calc'),
      help: '满负荷小时成本 = (时薪 + 津贴) × (1 + 雇主附加成本率) ÷ (1 − 非生产时间比例) + 管理费；单件成本 = 标准分钟 ÷ 60 × 满负荷小时成本 + 材料。每一步向上取整到分。' },
    { label: '最低报价', sub: calc ? `${calc.rows.length} 个代码` : '', state: calc ? 'done' : 'todo', onClick: () => setTab('calc'),
      help: '最低报价 = 单件成本 ÷ (1 − 目标毛利率)。按小时计费的代码（REP_LABOR）按每小时比较。' },
    { label: '对比客户价', sub: below ? `${below} 个工作包有价格低于最低报价` : wageWarn ? `${wageWarn} 个工作包的工资要核对` : '都不低于最低报价',
      state: below ? 'bad' : wageWarn ? 'jam' : 'done', onClick: () => setTab('packages'),
      help: '每个工作包的客户价（应收）和最低报价比，低于的标红；员工工资（应付）和这项作业的工资假设、法定最低工资比，低于的提示。只提示，不拦截。' },
    { label: '调价 / 接受', state: below ? 'cur' : 'todo', onClick: () => navigate('/delivery-setup'),
      help: '低于最低报价的价格：和客户谈调价，谈成后在「客户合同与工作包 › 价格」录新一版价格；或者由总经理决定接受（例如为了拿下项目），把理由写进合同备注。系统不会自己改价格，也不会改任何人的工资。' },
  ];

  const entitySelect = (
    <select className="mz-select" value={entityId || ''} onChange={e => setEntityId(e.target.value ? Number(e.target.value) : null)}>
      <option value="">默认参数（所有公司）</option>
      {meta.entities.map(x => <option key={x.id} value={x.id}>{x.name}{ownEntities.has(x.id) ? '' : '（用默认）'}</option>)}
    </select>
  );

  return (
    <div className="mz">
      <div className="mz-head">
        <div><div className="mz-title">费用标准与毛利测算</div>
          <div className="mz-sub">每个作业代码算出成本和最低报价，再和工作包的客户价、员工工资比一比。数字都是建议值，财务按实际改；这里不改任何价格和工资。</div></div>
        <div className="mz-actions">
          <button className="mz-btn" onClick={() => navigate('/delivery-setup')}>客户合同与工作包</button>
          <button className="mz-btn" onClick={() => navigate('/research?doc=reverse_repair')}>专项方案</button>
        </div>
      </div>
      <ProcessGuide title="测算流程" page="费用标准与毛利测算" path="/cost-model" token={token} steps={steps}
        facts={{ 测算日: on, 作业代码: currentStds.length, 低于最低报价的工作包: below, 工资要核对的工作包: wageWarn, L1满负荷小时成本: l1 ? eur(l1.loaded_hourly) : '—' }}
        warnings={(pkgs?.packages || []).filter(p => p.below_minimum || p.wage_warnings).slice(0, 10).map(p => `${p.package_no}：${p.summary}`)} />

      <div className="mz-actions" style={{ marginTop: 12, flexWrap: 'wrap' }}>
        <div className="mz-seg">
          {[['calc', '成本与最低报价'], ['packages', `对比客户价${below ? `（${below}）` : ''}`], ['standards', '标准工时'], ['params', '参数']].map(([k, l]) =>
            <button key={k} className={tab === k ? 'on' : ''} onClick={() => setTab(k)}>{l}</button>)}
        </div>
        <span className="mz-grow" />
        <label className="mz-muted">测算日 <input className="mz-input" type="date" value={on} onChange={e => setOn(e.target.value || isoToday())} /></label>
        {(tab === 'calc' || tab === 'params') && entitySelect}
      </div>

      {tab === 'calc' && <div className="mz-card" style={{ marginTop: 10 }}>
        {!calc ? <div className="mz-empty">这一天还没有成本参数。</div> : <>
          <div className="mz-muted" style={{ marginBottom: 8 }}>
            {calc.entity_name}：参数 {de(calc.parameters.effective_from)} 起{calc.parameters_note ? `（${calc.parameters_note}）` : ''} · 雇主附加成本 {pct(calc.parameters.employer_rate)} ·
            非生产时间 {pct(calc.parameters.non_productive_share)} · 管理费 {eur(calc.parameters.overhead_per_hour)} / 生产小时 · 目标毛利 {pct(calc.parameters.target_margin)} ·
            法定最低工资 {calc.minimum_wage_text} / 小时。{calc.rounding}。
          </div>
          <table className="ws-t" style={{ width: '100%', marginBottom: 12 }}>
            <thead><tr><th>等级</th><th>时薪</th><th>津贴</th><th>满负荷小时成本</th><th>说明</th></tr></thead>
            <tbody>{calc.levels.map(l => <tr key={l.level} title={l.formula}>
              <td>{l.label}</td><td>{eur(l.wage)}</td><td>{eur(l.allowance)}</td><td><b>{eur(l.loaded_hourly)}</b></td><td className="mz-muted">{l.note || ''}</td></tr>)}</tbody>
          </table>
          <div className="mz-scroll"><table className="ws-t" style={{ width: '100%' }}>
            <thead><tr><th>作业代码</th><th>名称</th><th>等级</th><th>标准</th><th>材料</th><th>单件成本</th><th>最低报价</th><th>最低报价 / 小时</th><th /></tr></thead>
            <tbody>{calc.rows.map(r => <Fragment key={r.operation_code}>
              <tr>
                <td><b>{r.operation_code}</b></td><td>{r.name || <span className="mz-muted">（作业类型里没有这个代码）</span>}</td><td>{r.level}</td>
                <td>{num(r.standard.minutes)} 分钟 / {r.unit}</td><td>{eur(r.standard.materials)}</td><td>{eur(r.unit_cost)}</td>
                <td><b>{r.compare_per === 'hour' ? `${eur(r.minimum_price)} / ${r.unit}` : eur(r.minimum_price)}</b></td>
                <td>{r.compare_per === 'hour' ? <b>{eur(r.minimum_price_per_hour)}</b> : eur(r.minimum_price_per_hour)}</td>
                <td><button className="mz-btn mz-btn-s" onClick={() => setOpen(open === r.operation_code ? null : r.operation_code)}>{open === r.operation_code ? '收起' : '算式'}</button></td>
              </tr>
              {open === r.operation_code && <tr><td colSpan={9} className="mz-muted" style={{ whiteSpace: 'normal' }}>{r.formula}{r.standard.note ? ` · ${r.standard.note}` : ''}</td></tr>}
            </Fragment>)}</tbody>
          </table></div>
          <p className="mz-muted" style={{ margin: '8px 0 0' }}>维修只做换模块（REP_LABOR、REP_TEST 是 R05a 范围）：不做元件级维修、焊接和电子故障诊断。备件（REP_PARTS）按采购价加成另算，不在这张表里。</p>
        </>}
      </div>}

      {tab === 'packages' && <div className="mz-card" style={{ marginTop: 10 }}>
        {!pkgs ? <Loading /> : !pkgs.packages.length ? <div className="mz-empty">你的范围里没有草稿、执行中或暂停的工作包。</div> : (
          <table className="ws-t" style={{ width: '100%' }}>
            <thead><tr><th>工作包</th><th>仓库</th><th>签约公司</th><th>价格条数</th><th>结果</th><th /></tr></thead>
            <tbody>{pkgs.packages.map(p => <tr key={p.id} style={pkgId === p.id ? { background: 'var(--bg2)' } : undefined}>
              <td><b>{p.package_no}</b> {p.name}</td><td>{p.warehouse_code}</td><td>{p.entity_name || <span className="mz-muted">没选（用默认）</span>}</td><td>{p.prices}</td>
              <td><span className={`mj-tag ${p.below_minimum ? 'bad' : p.wage_warnings ? 'warn' : 'ok'}`}>{p.summary}</span></td>
              <td><button className="mz-btn mz-btn-s" onClick={() => setPkgId(pkgId === p.id ? null : p.id)}>{pkgId === p.id ? '收起' : '逐条看'}</button></td>
            </tr>)}</tbody>
          </table>
        )}
        {pkg && <div style={{ marginTop: 12 }}>
          <b>{pkg.package.package_no} {pkg.package.name}</b>
          <span className="mz-muted"> · 按{pkg.entity_name || '默认'}的参数{pkg.parameters_note ? `（${pkg.parameters_note}）` : ''}；将生效的价格按它自己生效那天的参数和最低工资算</span>
          {!pkg.rows.length ? <div className="mz-empty">这个工作包没有当前或将生效的客户价 / 员工工资。</div> : (
            <table className="ws-t" style={{ width: '100%', marginTop: 6 }}>
              <thead><tr><th>类型</th><th>作业代码</th><th>计价</th><th>金额</th><th>状态</th><th>结果</th><th>说明</th></tr></thead>
              <tbody>{pkg.rows.map(r => <tr key={r.rate_id}>
                <td>{KIND[r.rate_kind]}</td><td>{r.operation_code || '不限作业'}</td><td>{BASIS[r.rate_basis] || r.rate_basis}</td><td>{r.amount_text}</td>
                <td>{RATE_STATE[r.state] || r.state}{r.state === 'upcoming' ? `（${de(r.effective_from)} 起）` : ''}</td>
                <td><span className={`mj-tag ${CHECK[r.status]?.[1] || ''}`}>{CHECK[r.status]?.[0] || r.status}</span></td>
                <td style={{ whiteSpace: 'normal', color: ['below_minimum', 'below_minimum_wage'].includes(r.status) ? '#a43521' : undefined }}>{r.text}</td>
              </tr>)}</tbody>
            </table>
          )}
          <p className="mz-muted" style={{ margin: '8px 0 0' }}>低于最低报价：和客户谈调价后在「客户合同与工作包 › 价格」录新一版；或者由总经理决定接受并写明理由。员工工资低于工资假设：请 HR 核对等级和工资。这里只提示，不改价格，也不改工资。</p>
        </div>}
      </div>}

      {tab === 'standards' && <div className="mz-card" style={{ marginTop: 10 }}>
        <div className="mz-actions" style={{ marginBottom: 8 }}><b>标准工时（{stds.suggested_label}）</b><span className="mz-grow" />
          <button className="mz-btn mz-btn-s" onClick={() => setStdEdit({})}>＋ 给新代码录标准工时</button></div>
        <table className="ws-t" style={{ width: '100%' }}>
          <thead><tr><th>作业代码</th><th>名称</th><th>计量</th><th>标准分钟</th><th>等级</th><th>材料</th><th>生效</th><th>说明</th><th /></tr></thead>
          <tbody>{currentStds.map(s => {
            const next = s.state === 'current' ? upcomingStd(s.operation_code) : null;
            return <tr key={s.id}>
              <td><b>{s.operation_code}</b></td><td>{s.name || '—'}</td><td>{s.basis_label}</td><td>{num(s.minutes)} / {s.unit_label}</td><td>{s.level}</td><td>{eur(s.materials)}</td>
              <td><span className={`mj-tag ${VERSION_STATE[s.state]?.[1] || ''}`}>{VERSION_STATE[s.state]?.[0]}</span> {de(s.effective_from)}{next ? ` · ${de(next.effective_from)} 起 ${num(next.minutes)} 分钟` : ''}</td>
              <td className="mz-muted" style={{ whiteSpace: 'normal' }}>{s.note || ''}</td>
              <td><button className="mz-btn mz-btn-s" onClick={() => setStdEdit(s)}>录新一版</button></td>
            </tr>;
          })}</tbody>
        </table>
        {stdEdit && <StandardForm key={stdEdit.id || 'new'} token={token} meta={stds} preset={stdEdit.id ? stdEdit : null}
          onSaved={() => { setStdEdit(null); reload(); }} onCancel={() => setStdEdit(null)} />}
      </div>}

      {tab === 'params' && <>
        <div className="mz-card" style={{ marginTop: 10 }}>
          <b>参数版本</b>
          <table className="ws-t" style={{ width: '100%', marginTop: 6 }}>
            <thead><tr><th>适用</th><th>生效</th><th>L1</th><th>L2</th><th>L3</th><th>EFK</th><th>津贴 L1 / L2 / L3 / EFK</th><th>雇主附加</th><th>非生产</th><th>管理费</th><th>目标毛利</th><th>说明</th></tr></thead>
            <tbody>{meta.versions.map(v => <tr key={v.id}>
              <td>{v.entity_name}</td>
              <td><span className={`mj-tag ${VERSION_STATE[v.state]?.[1] || ''}`}>{VERSION_STATE[v.state]?.[0]}</span> {de(v.effective_from)}</td>
              <td>{v.wage_l1 == null ? '最低工资' : eur(v.wage_l1)}</td><td>{eur(v.wage_l2)}</td><td>{eur(v.wage_l3)}</td><td>{eur(v.wage_efk)}</td>
              <td>{[v.allowance_l1, v.allowance_l2, v.allowance_l3, v.allowance_efk].map(eur).join(' / ')}</td>
              <td>{pct(v.employer_rate)}</td><td>{pct(v.non_productive_share)}</td><td>{eur(v.overhead_per_hour)}</td><td>{pct(v.target_margin)}</td>
              <td className="mz-muted" style={{ whiteSpace: 'normal' }}>{v.note || ''}{v.created_by ? ` · ${v.created_by}` : ''}</td>
            </tr>)}</tbody>
          </table>
          <p className="mz-muted" style={{ margin: '8px 0 0' }}>L1 不填就按当天法定最低工资（2026 年 13,90 €，2027 年起 14,60 €）；任何等级都不会低于当天的最低工资。一家公司没有自己的参数时用默认参数。</p>
        </div>
        <ParametersForm token={token} meta={meta} entityId={entityId} current={currentOf(entityId) || currentOf(null)} onSaved={reload} />
      </>}
    </div>
  );
}
