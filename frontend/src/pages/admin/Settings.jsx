import { useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../../services/api.js';
import { useToast } from '../../context/ToastContext.jsx';
import { Loading } from '../../components/Spinner.jsx';
import AiProviderBox from '../../components/AiProviderBox.jsx';
import { timeAgo } from './shared.js';

const FINANCE_DATEV_TYPES = [
  ['cash_receipt', '关联正式账单的现金收据（应收核销）'],
  ['supplier_invoice', '供应商进项发票'], ['expense_voucher', '开支凭证'],
  ['reimbursement_voucher', '员工报销'], ['commission_invoice', '佣金账单'],
  ['commission_statement', '佣金结算'], ['customer_refund', '客户退款'],
];
const FINANCE_DATEV_TAXES = [
  ['standard', '常规'], ['reverse_charge', '反向征收'], ['no_vat', '无 VAT'], ['mixed', '混合'],
];

const GROUPS = [
  { title: '公司', items: [
    ['company_name', '公司名称', 'text'],
    ['company_address', '公司地址（用于合同抬头）', 'text'],
    ['company_representative', '公司代表 / 签字人', 'text'],
    ['company_timezone', '时区', 'text'],
    ['company_email', '公司邮箱（官网 / 发票）', 'text'],
    ['company_phone', '公司电话', 'text'],
  ] },
  { title: '开票信息（§ 14 UStG）', items: [
    ['company_tax_number', 'Steuernummer 税号', 'text'],
    ['company_vat_id', 'USt-IdNr. 增值税号', 'text'],
    ['company_register', '商业登记（如 Amtsgericht Dortmund HRB 12345）', 'text'],
    ['company_bank', '开户银行', 'text'],
    ['company_iban', 'IBAN', 'text'],
    ['company_bic', 'BIC', 'text'],
    ['vat_rate', '增值税率', '%'],
    ['invoice_payment_days', '默认付款期限', '天'],
  ] },
  { title: 'DATEV 对接（与税务师确认）', items: [
    ['datev_berater_nr', 'Beraternummer 税务师编号', 'text'],
    ['datev_mandant_nr', 'Mandantennummer 客户编号', 'text'],
    ['datev_skr', '科目表 SKR（03 / 04）', 'text'],
    ['datev_fiscal_year_start', '财年开始月份', '月'],
    ['datev_account_length', 'DATEV Sachkontenlänge（4–8）', '位'],
    ['datev_revenue_account', '账单默认收入科目（请按税务师确认）', 'text'],
    ['datev_revenue_rc_account', '§ 13b 收入科目（请按税务师确认）', 'text'],
    ['datev_revenue_reduced_account', '7% 收入科目（SKR03 8300 / SKR04 4300）', 'text'],
    ['datev_revenue_ic_account', '欧盟内免税收入科目（按税务师设置）', 'text'],
    ['datev_revenue_export_account', '出口免税收入科目（按税务师设置）', 'text'],
    ['datev_revenue_exempt_account', '免税收入科目（按税务师设置）', 'text'],
    ['datev_revenue_no_vat_account', '不征税收入科目（按税务师设置）', 'text'],
    ['datev_expense_account', '供应商结算费用科目（请按税务师确认）', 'text'],
    ['datev_expense_bu', '供应商结算 BU-Schlüssel（税务师提供）', 'text'],
    ['datev_debitor_start', '债务人编号起始', ''],
    ['datev_kreditor_start', '债权人编号起始', ''],
    ['lodas_la_hours', 'LODAS Lohnart：工时', 'text'],
    ['lodas_la_piece', 'LODAS Lohnart：计件/卸柜金额', 'text'],
    ['lodas_la_bonus', 'LODAS Lohnart：奖金/津贴', 'text'],
    ['lodas_la_deduction', 'LODAS Lohnart：扣款', 'text'],
    ['lodas_la_sfn_free', 'LODAS Lohnart：夜班/周日/节假日补贴 §3b 免税免社保（基数≤25€）', 'text'],
    ['lodas_la_sfn_sv', 'LODAS Lohnart：§3b 免税但交社保（基数25–50€）', 'text'],
  ] },
  { title: '薪资与成本', items: [
    ['p1_hourly_rate', 'P1 基础时薪', '€'],
    ['social_rate', '社保率', '%'],
    ['vacation_rate', '年假准备金率', '%'],
    ['sick_rate', '病假准备金率', '%'],
    ['mgmt_overhead', '管理费率', '%'],
    ['default_margin', '默认毛利率', '%'],
  ] },
  { title: '工时合规（ArbZG / Zeitkonto）', items: [
    ['arbzg_daily_limit', '每日工时上限', 'h'],
    ['arbzg_weekly_limit', '每周工时上限', 'h'],
    ['holiday_state', '法定节假日所在联邦州（如 NW、BY、HE）', 'text'],
    ['minimum_wage_scopes', '额外适用的最低工资范围（逗号分隔，如 ZEITARBEIT；DE_GENERAL 始终适用）', 'text'],
    ['timesheet_four_eyes', '工时审批四眼原则（录入人/上一级审批人不能审批）', 'bool'],
    ['clock_location_retention_days', '打卡定位坐标保存天数（0 = 不删除；打卡记录本身保留）', '天'],
    ['clock_auto_timesheets', '每天由打卡记录自动生成工时草稿', 'bool'],
    ['shift_limit_gate', '到点必须下班：工作满每日上限、或离上一班不足 11 小时的人不能再派工（只在紧急时临时关闭；提醒和记录照常）', 'bool'],
    ['prestart_gate', '岗前准备：新工人第一次上班打卡前必须办完岗前材料、培训和安全用品（只在紧急时临时关闭）', 'bool'],
    ['entry_steps_gate', '入职法定手续：即时申报或证件告知没登记，新员工第一次上班打不了卡（只在紧急时临时关闭）', 'bool'],
    ['sla_report_auto', '每月 2 日提醒运营生成上月 SLA 月报（只提醒，不自动发给甲方）', 'bool'],
    ['auto_break_policy', '打卡未记录休息时：statutory = 按法定最低休息计；recorded = 按实际打卡', 'text'],
    ['zeitkonto_max_positive', '时间账户上限', 'h'],
    ['zeitkonto_max_negative', '时间账户下限', 'h'],
    ['ausbildung_fulltime_hours', '学徒全日制每周培训时间（含职业学校；低于它算 Teilzeitausbildung，§ 7a BBiG，20–48）', 'h'],
  ] },
  { title: '组织层级', items: [
    ['regions', '片区（用「、」或逗号分隔；仓库、区域经理的绑定片区和片区任命只能用这里的名称）', 'list'],
  ] },
  { title: '安全', items: [
    ['session_timeout_minutes', '会话超时', '分钟'],
  ] },
];

export default function Settings({ token, user }) {
  const showToast = useToast();
  const [config, setConfig] = useState(null);
  const [dirty, setDirty] = useState({});

  const load = () => api('/api/v1/admin/system-config', { token }).then(c => { setConfig(c); setDirty({}); })
    .catch(e => showToast(e.message, 'err'));
  useEffect(() => { if (user?.role === 'admin') load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  if (user?.role !== 'admin') return <div className="mz-empty">仅管理员可访问</div>;
  if (!config) return <Loading />;

  const value = (k, unit) => {
    const v = dirty[k] !== undefined ? dirty[k] : config[k];
    if (unit === 'list') return Array.isArray(v) ? v.join('、') : (v ?? '');
    return unit === '%' && typeof v === 'number' ? +(v * 100).toFixed(2) : (v ?? '');
  };
  const change = (k, unit, raw) => {
    let v = raw;
    if (unit !== 'text' && unit !== 'list') v = raw === '' ? '' : parseFloat(raw);
    if (unit === '%' && v !== '') v = v / 100;
    setDirty({ ...dirty, [k]: v });
  };
  const financeMappings = dirty.datev_finance_mappings ?? config.datev_finance_mappings ?? [];
  const updateFinanceMapping = (index, key, value) => setDirty(prev => {
    const current = prev.datev_finance_mappings ?? config.datev_finance_mappings ?? [];
    return { ...prev, datev_finance_mappings: current.map((row, i) => i === index ? { ...row, [key]: value } : row) };
  });
  const addFinanceMapping = () => setDirty(prev => ({
    ...prev,
    datev_finance_mappings: [...(prev.datev_finance_mappings ?? config.datev_finance_mappings ?? []),
      { doc_type: 'expense_voucher', direction: 'payable', tax_treatment: 'standard', vat_rate: 19, category: '', payment_method: '', account: '', bu: '' }],
  }));
  const removeFinanceMapping = index => setDirty(prev => ({
    ...prev,
    datev_finance_mappings: (prev.datev_finance_mappings ?? config.datev_finance_mappings ?? []).filter((_, i) => i !== index),
  }));
  const save = async () => {
    const lists = new Set(GROUPS.flatMap(g => g.items.filter(([, , unit]) => unit === 'list').map(([key]) => key)));
    const body = Object.fromEntries(Object.entries(dirty).filter(([, v]) => v !== '' && !Number.isNaN(v))
      .map(([k, v]) => [k, lists.has(k) && typeof v === 'string' ? v.split(/[,，、;；\n]/).map(x => x.trim()).filter(Boolean) : v]));
    if (!Object.keys(body).length) return;
    try {
      await api('/api/v1/admin/system-config', { method: 'PUT', body, token });
      showToast('设置已保存'); load();
    } catch (e) { showToast(e.message, 'err'); }
  };
  const changed = Object.keys(dirty).length;

  return (
    <div className="mz" style={{ maxWidth: 760 }}>
      <div className="mz-head">
        <div>
          <div className="mz-sub">
            业务参数用于成本测算、报价、结算与合规预警，保存后立即生效
            {config._updated_at && <> · 上次修改：{config._updated_by} {timeAgo(config._updated_at)}</>}
          </div>
        </div>
        <div className="mz-actions">
          <button className="mz-btn" disabled={!changed} onClick={() => setDirty({})}>撤销</button>
          <button className="mz-btn mz-btn-p" disabled={!changed} onClick={save}>保存{changed ? `（${changed}）` : ''}</button>
        </div>
      </div>

      <AiProviderBox token={token} />

      <RosterSyncBox token={token} />

      <RosterNamePolicyBox token={token} />

      {GROUPS.map(g => (
        <div key={g.title} className="mz-card">
          <div className="mz-card-t" style={{ marginBottom: 8 }}>{g.title}</div>
          {g.items.map(([k, label, unit]) => (
            <div key={k} className="mz-row" style={{ justifyContent: 'space-between' }}>
              <div style={{ fontSize: 12 }}>
                {label}
                {dirty[k] !== undefined && <span className="mz-dot" style={{ background: 'var(--ac)', marginLeft: 8 }} />}
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                {unit === 'bool'
                  ? <input type="checkbox" checked={!!(dirty[k] !== undefined ? dirty[k] : config[k])}
                      onChange={e => setDirty({ ...dirty, [k]: e.target.checked })} />
                  : <input className="mz-input" style={{ width: ['text', 'list'].includes(unit) ? 240 : 120, textAlign: ['text', 'list'].includes(unit) ? 'left' : 'right' }}
                      type={['text', 'list'].includes(unit) ? 'text' : 'number'} step="any"
                      value={value(k, unit)} onChange={e => change(k, unit, e.target.value)} />}
                {!['text', 'bool', 'list'].includes(unit) && <span className="mz-muted" style={{ width: 32 }}>{unit}</span>}
              </div>
            </div>
          ))}
        </div>
      ))}
      <div className="mz-card">
        <div className="mz-row" style={{ justifyContent: 'space-between', marginBottom: 8 }}>
          <div className="mz-card-t">DATEV 费用、收付款与佣金映射</div>
          <button className="mz-btn mz-btn-s" onClick={addFinanceMapping}>添加规则</button>
        </div>
        <div className="mz-hint" style={{ marginBottom: 12 }}>
          科目和 BU-Schlüssel 请由税务师确认后填写。规则按凭证类型、方向、税务标记和 VAT 税率匹配；费用类别可用于细分科目，留空时作为该类凭证的通用规则。客户退款和现金收据还要按实际资金方式配置银行/现金科目。已关联正式账单的现金收据会冲销客户应收并借记该收款科目，不重复记收入或 VAT；未关联账单的收据会阻止整期导出，需先关联账单或另行设计经复核的直接销售规则。导出期间只要有一条凭证缺少规则，DATEV 导出会停止并显示缺项。
        </div>
        {!financeMappings.length && <div className="mz-empty">尚无映射。添加税务师提供的规则后，收付款、费用、进项发票、报销和佣金凭证才能导出。</div>}
        {financeMappings.map((row, index) => (
          <div key={index} className="mz-card" style={{ padding: 10, margin: '10px 0', background: 'var(--bg2, transparent)' }}>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(145px, 1fr))', gap: 8 }}>
              <label className="mz-field"><span>凭证类型</span><select className="mz-select" value={row.doc_type || 'expense_voucher'} onChange={e => {
                const docType = e.target.value;
                updateFinanceMapping(index, 'doc_type', docType);
                if (docType === 'cash_receipt') updateFinanceMapping(index, 'direction', 'receivable');
                else if (docType !== 'commission_statement') updateFinanceMapping(index, 'direction', 'payable');
                if (docType === 'customer_refund') { updateFinanceMapping(index, 'direction', 'payable'); updateFinanceMapping(index, 'tax_treatment', 'no_vat'); updateFinanceMapping(index, 'vat_rate', 0); updateFinanceMapping(index, 'category', ''); updateFinanceMapping(index, 'payment_method', 'bank_transfer'); }
                else if (docType === 'cash_receipt') { updateFinanceMapping(index, 'tax_treatment', 'no_vat'); updateFinanceMapping(index, 'vat_rate', 0); updateFinanceMapping(index, 'category', ''); updateFinanceMapping(index, 'payment_method', 'bank_transfer'); }
                else updateFinanceMapping(index, 'payment_method', '');
              }}>{FINANCE_DATEV_TYPES.map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
              <label className="mz-field"><span>收支方向</span><select className="mz-select" value={row.direction || 'payable'} disabled={row.doc_type !== 'commission_statement'} onChange={e => updateFinanceMapping(index, 'direction', e.target.value)}>
                <option value="payable">应付</option><option value="receivable">应收</option>
              </select></label>
              <label className="mz-field"><span>税务标记</span><select className="mz-select" value={row.tax_treatment || 'standard'} disabled={['customer_refund', 'cash_receipt'].includes(row.doc_type)} onChange={e => updateFinanceMapping(index, 'tax_treatment', e.target.value)}>
                {FINANCE_DATEV_TAXES.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
              </select></label>
              <label className="mz-field"><span>VAT %</span><input className="mz-input" type="number" step="0.01" min="0" max="27" value={row.vat_rate ?? 0} disabled={['customer_refund', 'cash_receipt'].includes(row.doc_type)} onChange={e => updateFinanceMapping(index, 'vat_rate', e.target.value === '' ? '' : Number(e.target.value))} /></label>
              <label className="mz-field"><span>费用类别（可选）</span><input className="mz-input" value={row.category || ''} disabled={['customer_refund', 'cash_receipt'].includes(row.doc_type)} placeholder="如：住宿" onChange={e => updateFinanceMapping(index, 'category', e.target.value)} /></label>
              <label className="mz-field"><span>{row.doc_type === 'cash_receipt' ? '收款方式' : '退款付款方式'}</span><select className="mz-select" value={row.payment_method || ''} disabled={!['customer_refund', 'cash_receipt'].includes(row.doc_type)} onChange={e => updateFinanceMapping(index, 'payment_method', e.target.value)}>
                <option value="">不适用</option><option value="bank_transfer">银行转账</option><option value="cash">现金</option><option value="card">银行卡</option><option value="other">其他</option>
              </select></label>
              <label className="mz-field"><span>{row.doc_type === 'cash_receipt' ? '收款账户（银行/现金）' : row.doc_type === 'customer_refund' ? '退款账户（银行/现金）' : '对方科目'}</span><input className="mz-input" inputMode="numeric" value={row.account || ''} placeholder="税务师提供" onChange={e => updateFinanceMapping(index, 'account', e.target.value)} /></label>
              <label className="mz-field"><span>BU-Schlüssel</span><input className="mz-input" inputMode="numeric" maxLength={4} value={row.bu || ''} disabled={['customer_refund', 'cash_receipt'].includes(row.doc_type)} placeholder="4 位；无则留空" onChange={e => updateFinanceMapping(index, 'bu', e.target.value)} /></label>
            </div>
            <div className="mz-actions" style={{ justifyContent: 'flex-end', marginTop: 8 }}><button className="mz-btn mz-btn-s" onClick={() => removeFinanceMapping(index)}>删除规则</button></div>
          </div>
        ))}
      </div>
      <div className="mz-hint">所有修改都会写入审计日志（修改前 → 修改后）。</div>
    </div>
  );
}

// 客户仓 WMS 人员名单同步 (docs/HR与WMS仓库打通方案.md 6.6 / 6.7; GET / PUT /api/v1/wms/roster-sync): the roster is a new
// data flow to the WMS (工号、短名、HR 账号号、工人 / 组长), off by default. An admin switches it on only after ticking both
// confirmations (the backend refuses with 422 otherwise); switching it off needs none. The codes come from the backend
// (required_confirmations), the box text is ours.
export const ROSTER_SYNC_CHECKS = { vvt_updated: '已更新处理活动记录（VVT）', employees_informed: '已告知员工' };
export const ROSTER_SYNC_DOC = '/research?doc=wms_roster_vvt'; // VVT draft + employee notice (zh / de)
function RosterSyncBox({ token }) {
  const showToast = useToast();
  const navigate = useNavigate();
  const [state, setState] = useState(null);
  const [err, setErr] = useState('');
  const [checks, setChecks] = useState({});
  const [saving, setSaving] = useState(false);
  useEffect(() => { api('/api/v1/wms/roster-sync', { token }).then(setState).catch(e => setErr(e.message)); }, [token]);
  const loaded = !!state;
  useEffect(() => { // deep link from 仓库作业 (#wms-roster-sync)
    if (loaded && window.location.hash === '#wms-roster-sync') document.getElementById('wms-roster-sync')?.scrollIntoView({ block: 'start' });
  }, [loaded]);
  const required = state?.required_confirmations || [];
  const ready = required.length > 0 && required.every(c => checks[c.code] === true);
  const save = async enabled => {
    if (!enabled && !window.confirm('关闭人员名单同步？\nWMS 下一轮同步（约 1 分钟）起不再按名单建号、停号；已经建的账号保留，工人照样从 HR 进入。')) return;
    setSaving(true);
    try {
      const body = enabled ? { enabled: true, ...Object.fromEntries(required.map(c => [c.code, checks[c.code] === true])) } : { enabled: false };
      setState(await api('/api/v1/wms/roster-sync', { method: 'PUT', token, body }));
      setChecks({});
      showToast(enabled ? '已打开：WMS 下一轮同步（约 1 分钟）起按名单建号、停号' : '已关闭：WMS 下一轮同步起不再按名单建号、停号，已建的账号保留');
    } catch (e) { showToast(e.message, 'err'); }
    finally { setSaving(false); }
  };
  return (
    <div id="wms-roster-sync" className="mz-card">
      <div className="mz-card-t" style={{ marginBottom: 8, display: 'flex', alignItems: 'center', gap: 8 }}>
        客户仓 WMS：人员名单同步
        {state && <span className={`mz-tag ${state.enabled ? 'mz-ok' : 'mz-warn'}`}>{state.enabled ? '已打开' : `没打开${state.default === false ? '（默认关）' : ''}`}</span>}
      </div>
      {err && <div className="mz-hint" style={{ color: 'var(--rd)' }}>{err}</div>}
      {!err && !state && <div className="mz-hint">加载中…</div>}
      {state && <>
        <div className="mz-hint" style={{ fontSize: 12, lineHeight: 1.6 }}>
          打开后，HR 每次给开通了 WMS 的仓下发快照时带上<b>今天能在这个仓干活的人</b>（家仓、第二仓库、当天驻场的人，和这个仓的组长），WMS 按名单预先建号；名单里没有了的人（驻场结束、改了家仓、离职），下一轮同步（约 1 分钟）就停用。
          每人只带四项：<b>工号、显示名（按下面「人员名单带的名字」）、HR 账号号、工人 / 组长</b>；没有地址、证件、工资、合同和健康信息。
          只在 WMS 里我们员工用的界面（后台、PDA）显示，<b>客户门户和甲方账号永远看不到</b>。
          没打开时快照里没有名单，WMS 照旧在工人第一次从 HR 进入时建号。
        </div>
        <div className="mz-hint" style={{ fontSize: 12, marginTop: 6 }}>
          这是一条新的员工数据流：打开前要先把它写进处理活动记录（VVT，Art. 30 DSGVO），并告知员工（Art. 13 DSGVO）。
          <button type="button" className="mz-link" style={{ textDecoration: 'underline', color: 'var(--ac2)' }} onClick={() => navigate(ROSTER_SYNC_DOC)}>处理活动记录草稿和员工告知（中文 / 德文）</button>
        </div>
        {!state.enabled && <div style={{ marginTop: 10 }}>
          {required.map(c => (
            <label key={c.code} className="mz-row" style={{ gap: 8, alignItems: 'flex-start', cursor: 'pointer', fontSize: 12 }}>
              <input type="checkbox" checked={checks[c.code] === true} disabled={saving} onChange={e => setChecks(prev => ({ ...prev, [c.code]: e.target.checked }))} />
              <span><b>{ROSTER_SYNC_CHECKS[c.code] || c.label}</b><small className="mz-hint" style={{ display: 'block' }}>{c.label}</small></span>
            </label>))}
          <div className="mz-actions" style={{ marginTop: 8 }}>
            <button type="button" className="mz-btn mz-btn-p" disabled={!ready || saving} onClick={() => save(true)}>打开人员名单同步</button>
            {!ready && <span className="mz-hint">两项都勾上才能打开</span>}
          </div>
        </div>}
        {state.enabled && <div style={{ marginTop: 10 }}>
          <div className="mz-hint">已确认：{required.map(c => `${ROSTER_SYNC_CHECKS[c.code] || c.label}${state.confirmations?.[c.code] ? ' ✓' : ''}`).join(' · ')}
            {state.confirmed_by && <> · {state.confirmed_by}{state.confirmed_at ? ` · ${timeAgo(state.confirmed_at)}` : ''}</>}</div>
          <div className="mz-actions" style={{ marginTop: 8 }}>
            <button type="button" className="mz-btn" disabled={saving} onClick={() => save(false)}>关闭人员名单同步</button>
            <span className="mz-hint">关闭后已建的账号保留，WMS 不再按名单建号、停号</span>
          </div>
        </div>}
        <div className="mz-hint" style={{ marginTop: 8 }}>{state.note}</div>
        {state.changed_by && <div className="mz-hint">上次修改：{state.changed_by}{state.changed_at ? ` · ${timeAgo(state.changed_at)}` : ''}</div>}
      </>}
    </div>
  );
}

// 客户仓 WMS 人员名单带的名字 (docs/HR与WMS仓库打通方案.md 1.4 第 5 条 / 2.6): the roster and single sign-on carry
// 「名 + 姓的首字母」 or only the emp_no into the WMS. Own audited endpoint (GET / PUT /api/v1/wms/roster-name-policy).
const ROSTER_NAME_EXAMPLE = { short: '例：Ahmed Khan → Ahmed K.', emp_no: '例：WMS 里只看到工号 E1024' };
function RosterNamePolicyBox({ token }) {
  const showToast = useToast();
  const [policy, setPolicy] = useState(null);
  const [err, setErr] = useState('');
  const [saving, setSaving] = useState(false);
  useEffect(() => { api('/api/v1/wms/roster-name-policy', { token }).then(setPolicy).catch(e => setErr(e.message)); }, [token]);
  const loaded = !!policy;
  useEffect(() => { // deep link from 仓库作业 (#wms-roster-name)
    if (loaded && window.location.hash === '#wms-roster-name') document.getElementById('wms-roster-name')?.scrollIntoView({ block: 'start' });
  }, [loaded]);
  const pick = async code => {
    if (!policy || code === policy.policy) return;
    setSaving(true);
    try {
      setPolicy(await api('/api/v1/wms/roster-name-policy', { method: 'PUT', token, body: { policy: code } }));
      showToast('已保存：WMS 下一轮同步（约 1 分钟）生效');
    } catch (e) { showToast(e.message, 'err'); }
    finally { setSaving(false); }
  };
  return (
    <div id="wms-roster-name" className="mz-card">
      <div className="mz-card-t" style={{ marginBottom: 8 }}>客户仓 WMS：人员名单带的名字</div>
      {err && <div className="mz-hint" style={{ color: 'var(--rd)' }}>{err}</div>}
      {!err && !policy && <div className="mz-hint">加载中…</div>}
      {policy && <>
        <div className="mz-roles">{policy.options.map(o => (
          <button key={o.code} type="button" className={`mz-role${policy.policy === o.code ? ' on' : ''}`} disabled={saving} aria-pressed={policy.policy === o.code} onClick={() => pick(o.code)}>
            {o.label}{o.code === policy.default ? '（默认）' : ''}<small>{ROSTER_NAME_EXAMPLE[o.code] || ''}</small>
          </button>))}</div>
        <div className="mz-hint" style={{ marginTop: 8 }}>{policy.note} 名单里永远没有地址、证件、工资和健康信息。</div>
        {policy.updated_by && <div className="mz-hint">上次修改：{policy.updated_by}{policy.updated_at ? ` · ${timeAgo(policy.updated_at)}` : ''}</div>}
      </>}
    </div>
  );
}
