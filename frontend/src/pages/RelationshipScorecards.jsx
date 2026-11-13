import { useCallback, useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { Loading } from '../components/Spinner.jsx';
import { useToast } from '../context/ToastContext.jsx';

const BASE = '/api/v1/relationships';
const TYPES = [
  { key: 'customer', label: '甲方' },
  { key: 'supplier', label: '人员供应商 / 外包商' },
  { key: 'employee', label: '员工' },
];
const TYPE_LABEL = Object.fromEntries(TYPES.map(x => [x.key, x.label]));
const DIMENSION_LABEL = {
  profitability: '利润贡献', payment_timeliness: '支付及时率', sla_delivery: 'SLA履约',
  cooperation: '合作配合', growth_potential: '合作增长', staffing_reliability: '人员到岗稳定',
  productivity: '人员人效', quality: '作业质量', compliance: '合规完整',
  settlement_accuracy: '结算准确', efficiency: '工作效率', attendance: '出勤可靠',
  safety: '安全规范', teamwork: '团队协作',
};
const REASONS = {
  customer: [['payment_default','严重逾期未付款'],['contract_breach','合同违约'],['repeated_sla_failure','反复未达 SLA'],['fraud','欺诈或虚假材料'],['other','其他经核实事项']],
  supplier: [['license_expiry','派遣许可缺失或过期'],['insurance_expiry','保险缺失或过期'],['quality_repeated','反复质量问题'],['staffing_failure','多次无法履约供人'],['fraud','欺诈或虚假材料'],['safety','重大安全事件'],['data_protection','数据保护违规'],['other','其他经核实事项']],
  employee: [['identity_fraud','身份材料造假'],['repeated_no_show','反复无故缺勤'],['quality_repeated','反复重大质量问题'],['safety','重大安全事件'],['document_expiry','必要资格材料失效'],['policy_breach','严重制度违规'],['other','其他经核实事项']],
};
const RECOMMENDATIONS = {
  customer: [['renew','续约'],['expand','扩大合作'],['improve','改进计划'],['review','重新评估']],
  supplier: [['renew','继续合作'],['expand','增加供人'],['improve','限期整改'],['review','重新评估']],
  employee: [['recognize','认可表彰'],['coach','培训辅导'],['improve','设定改进目标'],['review','复核记录']],
};
const money = value => value == null ? '—' : '€' + Number(value).toLocaleString(undefined, { maximumFractionDigits: 2 });
const percent = value => value == null ? '—' : Number(value).toFixed(1) + '%';

function Kpi({ label, value }) {
  return <div style={{ padding: 10, borderRadius: 10, background: 'var(--bg2)', minWidth: 120 }}>
    <div className="tm">{label}</div><strong style={{ display: 'block', marginTop: 4 }}>{value ?? '—'}</strong>
  </div>;
}

function UploadCard({ item, token, user, documents, refresh, toast }) {
  const [file, setFile] = useState(null);
  const [category, setCategory] = useState('aueg_permit');
  const [title, setTitle] = useState('');
  const [validUntil, setValidUntil] = useState('');
  // must match backend relationship.documents.write
  const canUpload = ['admin', 'hr'].includes(user?.role);
  const canReview = ['admin', 'hr'].includes(user?.role);

  const upload = async event => {
    event.preventDefault();
    if (!file) return;
    const form = new FormData();
    form.append('entity_type', item.entity_type);
    form.append('entity_id', String(item.entity_id));
    form.append('category', category);
    form.append('title', title || file.name);
    if (validUntil) form.append('valid_until', validUntil);
    form.append('file', file);
    try {
      const response = await fetch(BASE + '/documents', {
        method: 'POST', headers: token ? { Authorization: 'Bearer ' + token } : {},
        credentials: 'same-origin', body: form,
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(payload.detail || '上传失败');
      setFile(null); setTitle(''); setValidUntil('');
      event.currentTarget.reset();
      toast('材料已归档，等待复核', 'ok'); refresh();
    } catch (error) { toast(error.message, 'err'); }
  };

  const download = async doc => {
    try {
      const response = await fetch(doc.download_url, {
        headers: token ? { Authorization: 'Bearer ' + token } : {}, credentials: 'same-origin',
      });
      if (!response.ok) throw new Error('文件调取失败');
      const objectUrl = URL.createObjectURL(await response.blob());
      const anchor = document.createElement('a');
      anchor.href = objectUrl; anchor.download = doc.filename || doc.title; anchor.click();
      URL.revokeObjectURL(objectUrl);
    } catch (error) { toast(error.message, 'err'); }
  };

  const verify = async (doc, status) => {
    const note = window.prompt(status === 'verified' ? '复核说明' : '请填写退回原因');
    if (note === null || !note.trim()) return;
    try {
      await api(BASE + '/documents/' + doc.id + '/verification', {
        method: 'POST', token, body: { status, note },
      });
      refresh();
    } catch (error) { toast(error.message, 'err'); }
  };

  const archive = async doc => {
    if (!window.confirm('归档这份材料？归档后保留记录，但不能继续调取内容。')) return;
    try {
      await api(BASE + '/documents/' + doc.id + '/archive', { method: 'POST', token });
      refresh();
    } catch (error) { toast(error.message, 'err'); }
  };

  return <section style={{ marginTop: 12, paddingTop: 12, borderTop: '1px solid var(--bd)' }}>
    <h4 style={{ margin: '0 0 8px' }}>合规与免责材料</h4>
    {canUpload && <form onSubmit={upload} className="ab" style={{ flexWrap: 'wrap', marginBottom: 10 }}>
      <select value={category} onChange={e => setCategory(e.target.value)}>
        <option value="aueg_permit">AÜG 派遣许可</option><option value="insurance">责任保险</option>
        <option value="company_register">公司登记</option><option value="safety">安全材料</option>
        <option value="gdpr">数据保护</option><option value="liability_waiver">免责 / 责任约定</option>
        <option value="contract">合同附件</option><option value="other">其他</option>
      </select>
      <input placeholder="材料名称" value={title} onChange={e => setTitle(e.target.value)} maxLength={180} />
      <label className="tm">有效期至 <input type="date" value={validUntil} onChange={e => setValidUntil(e.target.value)} /></label>
      <input type="file" accept=".pdf,.jpg,.jpeg,.png,.docx,.xlsx" onChange={e => setFile(e.target.files?.[0] || null)} required />
      <button className="mz-btn mz-btn-primary mz-btn-s" disabled={!file}>上传归档</button>
    </form>}
    <div style={{ display: 'grid', gap: 7 }}>
      {documents.map(doc => <div key={doc.id} className="ab" style={{ justifyContent: 'space-between', flexWrap: 'wrap', padding: '8px 0', borderTop: '1px solid var(--bd)' }}>
        <span><strong>{doc.title}</strong> · {doc.filename}<span className="tm"> · {doc.valid_until ? '有效期至 ' + doc.valid_until : '未设置有效期'}{doc.expired ? ' · 已过期' : ''} · {doc.verification_status === 'verified' ? '已复核' : doc.verification_status === 'rejected' ? '退回' : '待复核'}</span></span>
        <span className="ab">
          <button type="button" className="mz-btn mz-btn-s" onClick={() => download(doc)}>调取</button>
          {canReview && doc.verification_status === 'pending' && <>
            <button type="button" className="mz-btn mz-btn-s" onClick={() => verify(doc, 'verified')}>复核通过</button>
            <button type="button" className="mz-btn mz-btn-s" onClick={() => verify(doc, 'rejected')}>退回</button>
          </>}
          {['admin','hr'].includes(user?.role) && <button type="button" className="mz-btn mz-btn-s" onClick={() => archive(doc)}>归档</button>}
        </span>
      </div>)}
      {!documents.length && <span className="tm">暂无材料。</span>}
    </div>
  </section>;
}
export default function RelationshipScorecards({ token, user }) {
  const [entityType, setEntityType] = useState('customer');
  const [period, setPeriod] = useState(new Date().toISOString().slice(0, 7));
  const [items, setItems] = useState([]);
  const [dimensions, setDimensions] = useState([]);
  const [restrictions, setRestrictions] = useState([]);
  const [loading, setLoading] = useState(true);
  const [open, setOpen] = useState(null);
  const [docItems, setDocItems] = useState({});
  const [saving, setSaving] = useState(false);
  const [evaluationItem, setEvaluationItem] = useState(null);
  const [restrictionItem, setRestrictionItem] = useState(null);
  const [scores, setScores] = useState({});
  const [recommendation, setRecommendation] = useState('');
  const [comments, setComments] = useState('');
  const [evidence, setEvidence] = useState('');
  const [reasonCode, setReasonCode] = useState('other');
  const [reason, setReason] = useState('');
  const [evidenceReference, setEvidenceReference] = useState('');
  const [effectiveFrom, setEffectiveFrom] = useState(new Date().toISOString().slice(0, 10));
  const [expiresOn, setExpiresOn] = useState(() => {
    const date = new Date(); date.setFullYear(date.getFullYear() + 1); return date.toISOString().slice(0, 10);
  });
  const toast = useToast();
  const canAssess = ['admin','hr','mgr','wh','operations_director','regional_manager','warehouse_manager','team_leader'].includes(user?.role);
  const canRequestRestriction = ['admin','hr','operations_director','regional_manager','warehouse_manager'].includes(user?.role);
  const canReviewRestriction = ['admin','hr'].includes(user?.role);
  const canEditCustomerData = ['admin','hr','mgr','wh','operations_director','regional_manager','warehouse_manager'].includes(user?.role);
  const financeVisible = ['admin','fin','ceo','chair'].includes(user?.role);
  const documentsVisible = ['admin','hr','fin','ceo','chair','mgr','operations_director','regional_manager','warehouse_manager'].includes(user?.role);
  const keyFor = item => item.entity_type + ':' + item.entity_id;

  const loadDocuments = useCallback(async item => {
    try {
      const rows = await api(BASE + '/documents?entity_type=' + item.entity_type + '&entity_id=' + item.entity_id, { token });
      setDocItems(prev => ({ ...prev, [keyFor(item)]: rows }));
    } catch (error) { setDocItems(prev => ({ ...prev, [keyFor(item)]: [] })); }
  }, [token]);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const results = await Promise.all([
        api(BASE + '/scorecards?entity_type=' + entityType + '&period=' + period, { token }),
        api(BASE + '/restrictions?entity_type=' + entityType, { token }).catch(() => []),
      ]);
      setItems(results[0].items || []);
      setDimensions(results[0].dimensions?.[entityType] || []);
      setRestrictions(results[1]);
    } catch (error) {
      setItems([]); setDimensions([]); setRestrictions([]);
      toast(error.message, 'err');
    } finally { setLoading(false); }
  }, [token, entityType, period]);

  useEffect(() => { load(); }, [load]);

  const beginEvaluation = item => {
    setEvaluationItem(item);
    setScores(Object.fromEntries(dimensions.map(key => [key, 75])));
    setRecommendation(RECOMMENDATIONS[entityType]?.[0]?.[0] || 'review');
    setComments(''); setEvidence('');
  };
  const submitEvaluation = async event => {
    event.preventDefault();
    if (!evaluationItem) return;
    setSaving(true);
    try {
      await api(BASE + '/evaluations', { method: 'POST', token, body: {
        entity_type: entityType, entity_id: evaluationItem.entity_id, period, criteria: scores,
        recommendation, comments, evidence_reference: evidence || null,
      }});
      toast('评分已保存', 'ok'); setEvaluationItem(null); await load();
    } catch (error) { toast(error.message, 'err'); }
    finally { setSaving(false); }
  };

  const beginRestriction = item => {
    setRestrictionItem(item); setReasonCode(REASONS[entityType]?.[0]?.[0] || 'other');
    setReason(''); setEvidenceReference('');
  };
  const submitRestriction = async event => {
    event.preventDefault();
    if (!restrictionItem) return;
    setSaving(true);
    try {
      await api(BASE + '/restrictions', { method: 'POST', token, body: {
        entity_type: entityType, entity_id: restrictionItem.entity_id, reason_code: reasonCode,
        reason, evidence_reference: evidenceReference, effective_from: effectiveFrom, expires_on: expiresOn,
      }});
      toast('已提交双人复核，申请人不能审批自己的记录', 'ok');
      setRestrictionItem(null); await load();
    } catch (error) { toast(error.message, 'err'); }
    finally { setSaving(false); }
  };

  const decideRestriction = async (row, status) => {
    const note = window.prompt(status === 'active' ? '复核说明' : '请填写驳回原因');
    if (note === null || !note.trim()) return;
    try {
      await api(BASE + '/restrictions/' + row.id + '/decision', { method: 'POST', token, body: { status, review_note: note } });
      await load();
    } catch (error) { toast(error.message, 'err'); }
  };
  const clearRestriction = async row => {
    const note = window.prompt('请说明解除原因');
    if (note === null || note.trim().length < 5) return;
    try {
      await api(BASE + '/restrictions/' + row.id + '/clear', { method: 'POST', token, body: { reason: note } });
      await load();
    } catch (error) { toast(error.message, 'err'); }
  };

  const saveTerms = async (event, contract) => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(event.currentTarget).entries());
    for (const key of Object.keys(values)) values[key] = values[key].trim() || null;
    try {
      await api(BASE + '/contracts/' + contract.id + '/terms', { method: 'PUT', token, body: values });
      toast('CO / SLA 信息已保存', 'ok'); await load();
    } catch (error) { toast(error.message, 'err'); }
  };
  const saveSite = async (event, customerId, warehouseCode) => {
    event.preventDefault();
    const form = Object.fromEntries(new FormData(event.currentTarget).entries());
    const body = {};
    for (const key of ['area_sqm','dock_doors','daily_order_capacity','active_workers']) body[key] = form[key] === '' ? null : Number(form[key]);
    body.scale_notes = form.scale_notes || null;
    try {
      await api(BASE + '/customers/' + customerId + '/sites/' + warehouseCode, { method: 'PUT', token, body });
      toast('仓库规模信息已保存', 'ok'); await load();
    } catch (error) { toast(error.message, 'err'); }
  };

  const metricsFor = item => {
    const m = item.metrics;
    if (entityType === 'customer') return [
      ['本月开票', money(m.invoiced_gross)], ['本月已回款', money(m.paid_gross)],
      ['付款及时率', percent(m.payment_timeliness_pct)], ['本期毛利', money(m.profit_eur)],
      ['质量 / SLA 事件', m.sla_quality_issues], ['利润归因', m.profit_attribution_note],
    ];
    if (entityType === 'supplier') return [
      ['供应人员', m.employee_count], ['已批准工时', Number(m.approved_hours || 0).toLocaleString() + ' h'],
      ['确认作业量', Number(m.confirmed_units || 0).toLocaleString()], ['人效', m.units_per_hour == null ? '—' : m.units_per_hour + ' / h'],
      ['质量事件', m.quality_issues], ['已付结算比例', percent(m.paid_settlement_rate_pct)],
      ['材料过期 / 待复核', (m.compliance_documents?.expired ?? 0) + ' / ' + (m.compliance_documents?.pending_review ?? 0)],
    ];
    return [
      ['岗位 / 职级', [item.profile.position, item.profile.grade].filter(Boolean).join(' · ') || '—'],
      ['已批准工时', Number(m.approved_hours || 0).toLocaleString() + ' h'],
      ['确认作业量', Number(m.confirmed_units || 0).toLocaleString()],
      ['人效', m.units_per_hour == null ? '—' : m.units_per_hour + ' / h'],
      ['质量事件', m.quality_issues], ['业务线 / 仓库', [m.biz_line, m.warehouse].filter(Boolean).join(' · ') || '—'],
    ];
  };

  return <div className="mz">
    <div className="ab" style={{ justifyContent: 'space-between', flexWrap: 'wrap', alignItems: 'center', marginBottom: 14 }}>
      <div><h2 style={{ margin: 0 }}>甲方 / 供应商 / 员工评价</h2>
        <div className="tm" style={{ marginTop: 6 }}>按月比较经营、工时、人效和质量；限制名单需要证据、限期和第二人复核。</div></div>
      <div className="ab"><input type="month" value={period} onChange={e => setPeriod(e.target.value)} /><button className="mz-btn mz-btn-s" onClick={load}>刷新</button></div>
    </div>

    <div className="ab" style={{ marginBottom: 12, flexWrap: 'wrap' }}>
      {TYPES.map(type => <button key={type.key} className={'mz-btn mz-btn-s ' + (entityType === type.key ? 'mz-btn-primary' : '')}
        onClick={() => { if (type.key === entityType) return; setItems([]); setLoading(true); setEntityType(type.key); setOpen(null); setEvaluationItem(null); setRestrictionItem(null); }}>{type.label}</button>)}
      <span className="tm">限制记录：{restrictions.length} 条</span>
    </div>

    {restrictions.length > 0 && <section className="mz-card" style={{ padding: 14, marginBottom: 12 }}>
      <h3 style={{ marginTop: 0 }}>限制记录复核</h3>
      <div style={{ display: 'grid', gap: 7 }}>
        {restrictions.map(row => <div key={row.id} className="ab" style={{ justifyContent: 'space-between', flexWrap: 'wrap', borderTop: '1px solid var(--bd)', paddingTop: 8 }}>
          <span><strong>{TYPE_LABEL[row.entity_type]} #{row.entity_id}</strong> · {row.reason_code} · {row.status} · 到期 {row.expires_on}<div className="tm">{row.reason} · 证据：{row.evidence_reference}</div></span>
          {row.status === 'pending' && canReviewRestriction && row.requested_by !== (user?.display_name || user?.username) && <span className="ab">
            <button className="mz-btn mz-btn-s mz-btn-primary" onClick={() => decideRestriction(row,'active')}>复核生效</button>
            <button className="mz-btn mz-btn-s" onClick={() => decideRestriction(row,'rejected')}>驳回</button>
          </span>}
          {row.status === 'active' && canReviewRestriction && <button className="mz-btn mz-btn-s" onClick={() => clearRestriction(row)}>解除</button>}
        </div>)}
      </div>
    </section>}

    {loading ? <Loading /> : <div style={{ display: 'grid', gap: 10 }}>
      {items.map(item => {
        const key = keyFor(item);
        const expanded = open === key;
        const profile = item.profile;
        const latest = item.evaluation;
        return <article key={key} className="mz-card" style={{ padding: 14 }}>
          <div className="ab" style={{ justifyContent: 'space-between', flexWrap: 'wrap', alignItems: 'center' }}>
            <div><strong style={{ fontSize: 15 }}>{profile.name}</strong>
              <span className="mz-badge" style={{ marginLeft: 8 }}>{TYPE_LABEL[entityType]}</span>
              {latest && <span className="mz-badge" style={{ marginLeft: 6 }}>评分 {latest.score}/100</span>}
              {item.restriction && <span className="mz-badge" style={{ marginLeft: 6 }}>限制：{item.restriction.status} · {item.restriction.expires_on}</span>}
            </div>
            <span className="ab">
              {canAssess && <button className="mz-btn mz-btn-s" onClick={() => beginEvaluation(item)}>评分 / 策略</button>}
              {canRequestRestriction && <button className="mz-btn mz-btn-s" onClick={() => beginRestriction(item)}>限制申请</button>}
              {entityType !== 'employee' && <button className="mz-btn mz-btn-s" onClick={() => {
                const next = expanded ? null : key; setOpen(next);
                if (next && (entityType === 'customer' || entityType === 'supplier')) loadDocuments(item);
              }}>{expanded ? '收起' : '合同 / 仓库 / 材料'}</button>}
            </span>
          </div>
          <div className="tm" style={{ marginTop: 5 }}>
            {entityType === 'customer'
              ? [profile.legal_form, profile.company_number, profile.address, profile.contact, profile.phone].filter(Boolean).join(' · ') || profile.email
              : entityType === 'supplier'
                ? [profile.code, profile.biz_line, profile.contract_no, profile.contract_end ? '合同到期 ' + profile.contract_end : null].filter(Boolean).join(' · ')
                : [profile.emp_no, profile.department, profile.position].filter(Boolean).join(' · ')}
          </div>
          <div className="ab" style={{ flexWrap: 'wrap', gap: 7, marginTop: 10 }}>
            {metricsFor(item).map(([label, value]) => <Kpi key={label} label={label} value={value} />)}
          </div>
          {latest && <div className="tm" style={{ marginTop: 8 }}>策略：{RECOMMENDATIONS[entityType]?.find(x => x[0] === latest.recommendation)?.[1] || latest.recommendation} · {latest.reviewer} · {latest.comments}{latest.evidence_reference ? ' · 依据：' + latest.evidence_reference : ''}</div>}

          {expanded && entityType === 'customer' && <div style={{ display: 'grid', gap: 12, marginTop: 12 }}>
            <section style={{ borderTop: '1px solid var(--bd)', paddingTop: 10 }}>
              <h4 style={{ margin: '0 0 8px' }}>合同、CO、SLA 与报价信息</h4>
              {item.metrics.contracts.map(contract => <div key={contract.id} style={{ borderTop: '1px solid var(--bd)', padding: '8px 0' }}>
                <strong>{contract.contract_no} · {contract.title}</strong><span className="tm"> · {contract.status} · {contract.delivery_model} · {contract.settlement_cycle} · 付款 {contract.payment_terms_days ?? '—'} 天</span>
                {['admin','hr','mgr','operations_director','regional_manager'].includes(user?.role) && <form className="ab" style={{ flexWrap: 'wrap', marginTop: 8 }} onSubmit={event => saveTerms(event, contract)}>
                  <input name="co_reference" defaultValue={contract.co_reference || ''} placeholder="CO / 订单引用" />
                  <input name="sla_target" defaultValue={contract.sla_target || ''} placeholder="SLA目标" />
                  <input name="sla_measurement" defaultValue={contract.sla_measurement || ''} placeholder="SLA计算方式" />
                  <input name="service_window" defaultValue={contract.service_window || ''} placeholder="服务时段" />
                  <input name="penalty_terms" defaultValue={contract.penalty_terms || ''} placeholder="SLA补偿 / 扣罚" />
                  <input name="operating_notes" defaultValue={contract.operating_notes || ''} placeholder="运营约定" />
                  <button className="mz-btn mz-btn-s">保存 CO / SLA</button>
                </form>}
                {contract.rates?.length > 0 && <div className="tm" style={{ marginTop: 6 }}>有效报价：{contract.rates.map(r => r.kind + ' ' + r.amount + ' ' + r.currency + '/' + r.basis).join(' · ')}</div>}
              </div>)}
              {!item.metrics.contracts.length && <div className="tm">当前范围没有已绑定合同的工作包。</div>}
            </section>
            <section style={{ borderTop: '1px solid var(--bd)', paddingTop: 10 }}>
              <h4 style={{ margin: '0 0 8px' }}>仓库地址与规模</h4>
              {item.metrics.warehouses.map(site => <div key={site.code} style={{ borderTop: '1px solid var(--bd)', padding: '8px 0' }}>
                <strong>{site.name} ({site.code})</strong><span className="tm"> · {site.zone || '未分区'} · {site.address || '地址待补'}</span>
                <form className="ab" style={{ flexWrap: 'wrap', marginTop: 8 }} onSubmit={event => saveSite(event, item.entity_id, site.code)}>
                  <input name="area_sqm" type="number" min="0" step="0.1" defaultValue={site.profile.area_sqm ?? ''} placeholder="面积 m²" />
                  <input name="dock_doors" type="number" min="0" step="1" defaultValue={site.profile.dock_doors ?? ''} placeholder="月台数" />
                  <input name="daily_order_capacity" type="number" min="0" step="1" defaultValue={site.profile.daily_order_capacity ?? ''} placeholder="日处理量" />
                  <input name="active_workers" type="number" min="0" step="1" defaultValue={site.profile.active_workers ?? ''} placeholder="当前人数" />
                  <input name="scale_notes" defaultValue={site.profile.scale_notes || ''} placeholder="规模 / 设施说明" />
                  {canEditCustomerData && <button className="mz-btn mz-btn-s">保存仓库资料</button>}
                </form>
              </div>)}
              {!item.metrics.warehouses.length && <div className="tm">当前范围没有关联仓库。</div>}
            </section>
            {documentsVisible && <UploadCard item={item} token={token} user={user} documents={docItems[key] || []} refresh={() => loadDocuments(item)} toast={toast} />}
          </div>}
          {expanded && entityType === 'supplier' && <div style={{ marginTop: 12 }}>
            <div className="tm">供应商佣金沿用佣金与结算模块；此处汇总供人、工时、人效、质量与合规材料。</div>
            {documentsVisible && <UploadCard item={item} token={token} user={user} documents={docItems[key] || []} refresh={() => loadDocuments(item)} toast={toast} />}
          </div>}
        </article>;
      })}
      {!items.length && <div className="mz-card" style={{ padding: 18 }}>当前范围没有可评估记录。</div>}
    </div>}

    {evaluationItem && <section className="mz-card" style={{ padding: 14, marginTop: 12 }}>
      <form onSubmit={submitEvaluation}>
        <div className="ab" style={{ justifyContent: 'space-between' }}><h3 style={{ marginTop: 0 }}>月度评分：{evaluationItem.profile.name}</h3><button type="button" className="mz-btn mz-btn-s" onClick={() => setEvaluationItem(null)}>关闭</button></div>
        <div className="ab" style={{ flexWrap: 'wrap' }}>
          {dimensions.map(key => <label key={key} style={{ display: 'grid', gap: 4, fontSize: 12 }}>{DIMENSION_LABEL[key] || key}
            <input type="number" min="0" max="100" value={scores[key] ?? 75} onChange={e => setScores(prev => ({ ...prev, [key]: Number(e.target.value) }))} />
          </label>)}
          <label>运营建议<select value={recommendation} onChange={e => setRecommendation(e.target.value)}>{(RECOMMENDATIONS[entityType] || []).map(([key,label]) => <option key={key} value={key}>{label}</option>)}</select></label>
        </div>
        <textarea value={comments} onChange={e => setComments(e.target.value)} minLength={5} maxLength={5000} placeholder="说明评分依据和后续运营/合作策略" required style={{ width: '100%', minHeight: 82, marginTop: 8 }} />
        <input value={evidence} onChange={e => setEvidence(e.target.value)} maxLength={500} placeholder="证据、报表或工单引用（可选）" style={{ width: '100%', marginTop: 8 }} />
        <button className="mz-btn mz-btn-primary mz-btn-s" disabled={saving} style={{ marginTop: 8 }}>保存评分</button>
      </form>
    </section>}

    {restrictionItem && <section className="mz-card" style={{ padding: 14, marginTop: 12 }}>
      <form onSubmit={submitRestriction}>
        <div className="ab" style={{ justifyContent: 'space-between' }}><h3 style={{ marginTop: 0 }}>申请限期限制：{restrictionItem.profile.name}</h3><button type="button" className="mz-btn mz-btn-s" onClick={() => setRestrictionItem(null)}>关闭</button></div>
        <p className="tm">必须有事实依据、开始和失效日期；HR 或管理员复核后生效，申请人不能审批自己的记录。</p>
        <div className="ab" style={{ flexWrap: 'wrap' }}>
          <select value={reasonCode} onChange={e => setReasonCode(e.target.value)}>{(REASONS[entityType] || []).map(([key,label]) => <option key={key} value={key}>{label}</option>)}</select>
          <label>生效日 <input type="date" value={effectiveFrom} onChange={e => setEffectiveFrom(e.target.value)} required /></label>
          <label>失效日 <input type="date" value={expiresOn} onChange={e => setExpiresOn(e.target.value)} required /></label>
        </div>
        <textarea value={reason} onChange={e => setReason(e.target.value)} minLength={20} maxLength={5000} placeholder="事实经过、影响、已采取措施（至少 20 字）" required style={{ width: '100%', minHeight: 82, marginTop: 8 }} />
        <input value={evidenceReference} onChange={e => setEvidenceReference(e.target.value)} minLength={5} maxLength={500} placeholder="证据编号 / 工单 / 文件引用" required style={{ width: '100%', marginTop: 8 }} />
        <button className="mz-btn mz-btn-primary mz-btn-s" disabled={saving} style={{ marginTop: 8 }}>提交双人复核</button>
      </form>
    </section>}
  </div>;
}
