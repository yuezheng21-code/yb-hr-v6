import { useEffect, useMemo, useState } from 'react';
import { api } from '../../services/api.js';
import { useToast } from '../../context/ToastContext.jsx';
import { Loading } from '../../components/Spinner.jsx';
import { openFile } from '../PersonnelFile.jsx';

const API = '/api/v1/admin-workspace';
// the same two roles as the server (routers/admin_workspace.py _admin_only): 行政 and the system administrator
const MAY_USE = ['admin', 'office_admin'];
const CATEGORIES = {
  tax: '税务沟通',
  legal: '法务事项',
  government: '政府往来',
  materials: '物料准备',
  worker_support: '员工支持文件',
  client_due_diligence: '潜在客户背调',
  strategy: '公司方向与决策',
};
const STATUSES = {
  open: '待处理', in_progress: '处理中', waiting_external: '等待外部',
  waiting_internal: '等待内部', completed: '已完成', archived: '已归档',
};
const PRIORITIES = { low: '低', normal: '普通', high: '高', urgent: '紧急' };
const OPEN = new Set(['open', 'in_progress', 'waiting_external', 'waiting_internal']);

const DETAILS = {
  tax: [
    { key: 'tax_period', label: '申报期间', placeholder: '例如 2026-10' },
    { key: 'filing_type', label: '申报事项', placeholder: '工资税 / UStVA / 年度申报' },
    { key: 'tax_advisor', label: '税务顾问', placeholder: '姓名、邮箱或电话' },
    { key: 'tax_payment_date', label: '缴款/回复日期', type: 'date' },
  ],
  legal: [
    { key: 'matter_type', label: '事项类别', placeholder: '合同、劳动法、争议等' },
    { key: 'legal_contact', label: '律师/法务联系人' },
    { key: 'contract_model', label: '关联合同模式', placeholder: 'AÜG / Werkvertrag / Dienstvertrag' },
    { key: 'risk_note', label: '风险与建议', type: 'textarea' },
  ],
  government: [
    { key: 'agency', label: '政府部门', placeholder: 'Finanzamt / Zoll / Agentur für Arbeit…' },
    { key: 'received_on', label: '来文日期', type: 'date' },
    { key: 'response_deadline', label: '回复期限', type: 'date' },
    { key: 'next_action', label: '下一步动作', type: 'textarea' },
  ],
  materials: [
    { key: 'material_name', label: '物料名称', placeholder: '工服、PPE、设备、耗材…' },
    { key: 'material_code', label: '型号/物料号' },
    { key: 'quantity_needed', label: '需求数量', type: 'number' },
    { key: 'quantity_ready', label: '已备数量', type: 'number' },
    { key: 'supplier', label: '供应商' },
    { key: 'arrival_date', label: '预计到货', type: 'date' },
  ],
  worker_support: [
    { key: 'document_type', label: '支持文件', placeholder: '雇主证明、工作证明、合同副本等' },
    { key: 'language', label: '文件语言', placeholder: 'Deutsch / English / 中文' },
    { key: 'needed_by', label: '员工需要日期', type: 'date' },
    { key: 'support_status', label: '办理状态', type: 'select', options: { requested: '已申请', preparing: '准备中', issued: '已出具', delivered: '已交付' } },
  ],
  client_due_diligence: [
    { key: 'company_number', label: '公司注册号' },
    { key: 'vat_id', label: '增值税号' },
    { key: 'legal_form', label: '法律形式', placeholder: 'GmbH / UG / AG…' },
    { key: 'check_source', label: '核查来源', placeholder: '登记簿、信用报告、公司官网等' },
    { key: 'checked_on', label: '核查日期', type: 'date' },
    { key: 'risk_level', label: '风险等级', type: 'select', options: { unassessed: '待核查', low: '低', medium: '中', high: '高' } },
    { key: 'decision', label: '合作建议', type: 'select', options: { pending: '待决定', proceed: '继续评估', conditional: '附条件合作', reject: '不合作' } },
  ],
  strategy: [
    { key: 'objective', label: '目标/方向', placeholder: '例如稳定合作仓毛利与现金流' },
    { key: 'kpi', label: '衡量指标', placeholder: '毛利率、人效、客户集中度、现金回款…' },
    { key: 'target', label: '目标值/阶段目标' },
    { key: 'review_date', label: '复盘日期', type: 'date' },
    { key: 'decision', label: '决策内容', type: 'textarea' },
    { key: 'rationale', label: '依据与待验证假设', type: 'textarea' },
  ],
};

const freshForm = (category = 'government') => ({
  category, title: '', organization: '', reference_no: '', owner: '', status: 'open', priority: 'normal',
  due_date: '', related_employee_id: '', related_lead_id: '', summary: '', details: {},
});
const dateLabel = value => value ? String(value).slice(0, 10) : '—';

export default function AdminWorkspace({ token, user }) {
  const toast = useToast();
  const [rows, setRows] = useState(null);
  const [summary, setSummary] = useState(null);
  const [options, setOptions] = useState({ employees: [], leads: [] });
  const [category, setCategory] = useState('all');
  const [status, setStatus] = useState('active');
  const [query, setQuery] = useState('');
  const [form, setForm] = useState(null);
  const [commDraft, setCommDraft] = useState({ direction: 'outbound', channel: 'email', subject: '', summary: '', next_action: '' });
  const [saving, setSaving] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState('');

  const load = async () => {
    setError('');
    try {
      const [items, totals, choices] = await Promise.all([
        api(`${API}/items?limit=500`, { token }),
        api(`${API}/summary`, { token }),
        api(`${API}/options`, { token }),
      ]);
      setRows(items);
      setSummary(totals);
      setOptions(choices);
    } catch (e) {
      setError(e.message || '行政工作台加载失败');
    }
  };

  useEffect(() => { if (MAY_USE.includes(user?.role)) load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const shown = useMemo(() => (rows || []).filter(row =>
    (category === 'all' || row.category === category)
    && (status === 'all' || (status === 'active' ? OPEN.has(row.status) : row.status === status))
    && (!query.trim() || [row.title, row.organization, row.reference_no, row.owner, row.summary]
      .some(value => String(value || '').toLowerCase().includes(query.trim().toLowerCase())))
  ), [rows, category, status, query]);

  if (!MAY_USE.includes(user?.role)) return <div className="mz-empty">仅行政和管理员可访问行政工作台</div>;
  if (!rows && !error) return <Loading />;

  const openNew = () => setForm(freshForm(category === 'all' ? 'government' : category));
  const openEdit = async row => {
    setForm({ ...row, communications: [], related_employee_id: row.related_employee_id || '', related_lead_id: row.related_lead_id || '' });
    setCommDraft({ direction: 'outbound', channel: 'email', subject: '', summary: '', next_action: '' });
    try {
      const [item, communications] = await Promise.all([
        api(`${API}/items/${row.id}`, { token }),
        api(`${API}/items/${row.id}/communications`, { token }),
      ]);
      setForm({ ...item, communications, related_employee_id: item.related_employee_id || '', related_lead_id: item.related_lead_id || '' });
    } catch (e) { toast(e.message, 'err'); }
  };
  const setField = (key, value) => setForm(current => ({ ...current, [key]: value }));
  const setDetail = (key, value) => setForm(current => ({ ...current, details: { ...current.details, [key]: value } }));

  const save = async () => {
    if (!form?.title?.trim()) return toast('请填写事项标题', 'err');
    setSaving(true);
    const body = {
      ...form,
      due_date: form.due_date || null,
      related_employee_id: form.related_employee_id ? Number(form.related_employee_id) : null,
      related_lead_id: form.related_lead_id ? Number(form.related_lead_id) : null,
    };
    try {
      if (form.id) await api(`${API}/items/${form.id}`, { method: 'PUT', token, body });
      else await api(`${API}/items`, { method: 'POST', token, body });
      toast(form.id ? '事项已更新' : '事项已建立');
      setForm(null);
      await load();
    } catch (e) { toast(e.message, 'err'); }
    finally { setSaving(false); }
  };

  const upload = async event => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file || !form?.id) return;
    setUploading(true);
    try {
      const data = new FormData();
      data.append('file', file);
      const response = await fetch(`${API}/items/${form.id}/attachments`, {
        method: 'POST', body: data, credentials: 'same-origin',
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(body.detail || '附件上传失败');
      }
      const attachment = await response.json();
      setForm(current => ({ ...current, attachments: [attachment, ...(current.attachments || [])] }));
      toast('附件已保存');
      load();
    } catch (e) { toast(e.message, 'err'); }
    finally { setUploading(false); }
  };

  const removeAttachment = async attachment => {
    if (!window.confirm(`移除附件“${attachment.filename}”？`)) return;
    try {
      await api(`${API}/items/${form.id}/attachments/${attachment.id}`, { method: 'DELETE', token });
      setForm(current => ({ ...current, attachments: current.attachments.filter(x => x.id !== attachment.id) }));
      toast('附件已移除');
      load();
    } catch (e) { toast(e.message, 'err'); }
  };

  const addCommunication = async () => {
    if (!commDraft.summary.trim()) return toast('请填写沟通摘要', 'err');
    try {
      const row = await api(`${API}/items/${form.id}/communications`, { method: 'POST', token, body: commDraft });
      setForm(current => ({ ...current, communications: [row, ...(current.communications || [])] }));
      setCommDraft({ direction: 'outbound', channel: 'email', subject: '', summary: '', next_action: '' });
      toast('沟通记录已保存');
    } catch (e) { toast(e.message, 'err'); }
  };

  const today = summary?.today || new Date().toISOString().slice(0, 10);

  return (
    <div className="mz">
      <div className="mz-head">
        <div>
          <div className="mz-title">行政工作台</div>
          <div className="mz-sub">税务、法务、政府往来、公司材料、客户核查与经营方向统一跟进</div>
        </div>
        <div className="mz-actions">
          <button className="mz-btn" onClick={load}>刷新</button>
          <button className="mz-btn mz-btn-p" onClick={openNew}>新建事项</button>
        </div>
      </div>

      {summary && <div className="mz-grid mz-g4">
        <Kpi label="待办事项" value={summary.open_total} note="尚未完成或归档" />
        <Kpi label="已逾期" value={summary.overdue} note="需要马上确认负责人和下一步" color={summary.overdue ? 'var(--rd)' : undefined} />
        <Kpi label="7 天内到期" value={summary.due_7_days} note={`按德国当地日期 ${today}`} color={summary.due_7_days ? 'var(--og)' : undefined} />
        <Kpi label="等待外部回复" value={summary.waiting_external} note="税务师、律师、政府部门或客户" />
      </div>}

      <div className="mz-card">
        <div className="mz-actions" style={{ justifyContent: 'space-between' }}>
          <div className="mz-seg" role="tablist" aria-label="行政事项分类">
            <Tab active={category === 'all'} onClick={() => setCategory('all')} label="全部" count={summary?.open_total} />
            {Object.entries(CATEGORIES).map(([key, label]) => (
              <Tab key={key} active={category === key} onClick={() => setCategory(key)} label={label} count={summary?.by_category?.[key]} />
            ))}
          </div>
          <div className="mz-actions">
            <input className="mz-input" value={query} onChange={e => setQuery(e.target.value)} placeholder="搜索公司、事项、编号…" aria-label="搜索行政事项" />
            <select className="mz-select" value={status} onChange={e => setStatus(e.target.value)} aria-label="事项状态">
              <option value="active">未完成</option><option value="all">全部状态</option>
              {Object.entries(STATUSES).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
            </select>
          </div>
        </div>
      </div>

      {error && <div className="mz-card" style={{ color: 'var(--rd)' }}>{error} <button className="mz-link" onClick={load}>重试</button></div>}
      <div className="mz-card" style={{ padding: 0 }}>
        {!shown.length ? <div className="mz-empty">没有符合条件的事项。可以从税务申报、政府来文、物料清单、员工文件或客户核查建立第一条记录。</div> : (
          <div className="mz-scroll"><table className="mz-table">
            <thead><tr><th>事项</th><th>类别</th><th>对方/公司</th><th>负责人</th><th>截止日期</th><th>状态</th><th>优先级</th><th /></tr></thead>
            <tbody>{shown.map(row => {
              const late = OPEN.has(row.status) && row.due_date && row.due_date < today;
              return <tr key={row.id} onClick={() => openEdit(row)} style={{ cursor: 'pointer' }}>
                <td><div style={{ fontWeight: 600 }}>{row.title}</div><div className="mz-muted">{row.reference_no || row.summary || '—'}{row.attachments?.length ? ` · ${row.attachments.length} 个附件` : ''}</div></td>
                <td><span className="mz-tag">{CATEGORIES[row.category] || row.category}</span></td>
                <td>{row.organization || '—'}{row.related_employee_id ? <div className="mz-muted">员工档案 #{row.related_employee_id}</div> : null}</td>
                <td>{row.owner || '未分配'}</td>
                <td style={{ color: late ? 'var(--rd)' : undefined, fontWeight: late ? 600 : undefined }}>{dateLabel(row.due_date)}{late ? <div className="mz-muted" style={{ color: 'var(--rd)' }}>已逾期</div> : null}</td>
                <td><span className="mz-tag"><span className="mz-dot" style={{ background: row.status === 'completed' ? 'var(--gn)' : row.status.startsWith('waiting') ? 'var(--og)' : 'var(--ac)' }} />{STATUSES[row.status] || row.status}</span></td>
                <td>{PRIORITIES[row.priority] || row.priority}</td>
                <td><button className="mz-btn mz-btn-s" onClick={e => { e.stopPropagation(); openEdit(row); }}>打开</button></td>
              </tr>;
            })}</tbody>
          </table></div>
        )}
      </div>

      {form && <div className="mz-drawer-bg" onMouseDown={e => { if (e.target === e.currentTarget) setForm(null); }}>
        <section className="mz-drawer" role="dialog" aria-modal="true" aria-label="行政事项">
          <div className="mz-drawer-h"><div><div className="mz-title">{form.id ? '事项详情与跟进' : '新建行政事项'}</div><div className="mz-sub">填写负责人、期限和下一步；附件仅管理员可查看</div></div><button className="mz-btn" onClick={() => setForm(null)}>关闭</button></div>
          <div className="mz-drawer-b">
            <label className="mz-field"><span>事项类别</span><select className="mz-select" value={form.category} onChange={e => { setField('category', e.target.value); setField('details', {}); }}>
              {Object.entries(CATEGORIES).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
            </select></label>
            <label className="mz-field"><span>标题 *</span><input className="mz-input" maxLength={200} value={form.title} onChange={e => setField('title', e.target.value)} placeholder="简明描述需要完成的事情" /></label>
            <div className="mz-grid mz-g2">
              <label className="mz-field"><span>公司/对方</span><input className="mz-input" value={form.organization || ''} onChange={e => setField('organization', e.target.value)} placeholder="公司、税务师、政府部门、供应商" /></label>
              <label className="mz-field"><span>档案号/参考编号</span><input className="mz-input" value={form.reference_no || ''} onChange={e => setField('reference_no', e.target.value)} /></label>
            </div>
            <div className="mz-grid mz-g2">
              <label className="mz-field"><span>负责人</span><input className="mz-input" value={form.owner || ''} onChange={e => setField('owner', e.target.value)} placeholder="姓名或岗位" /></label>
              <label className="mz-field"><span>截止日期</span><input className="mz-input" type="date" value={form.due_date || ''} onChange={e => setField('due_date', e.target.value)} /></label>
            </div>
            <div className="mz-grid mz-g2">
              <label className="mz-field"><span>状态</span><select className="mz-select" value={form.status} onChange={e => setField('status', e.target.value)}>{Object.entries(STATUSES).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
              <label className="mz-field"><span>优先级</span><select className="mz-select" value={form.priority} onChange={e => setField('priority', e.target.value)}>{Object.entries(PRIORITIES).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
            </div>

            {form.category === 'worker_support' && <label className="mz-field"><span>关联员工</span><select className="mz-select" value={form.related_employee_id || ''} onChange={e => setField('related_employee_id', e.target.value)}><option value="">选择员工档案</option>{options.employees.map(emp => <option key={emp.id} value={emp.id}>{emp.name} · {emp.emp_no || `#${emp.id}`}{emp.status !== 'active' ? ' · 已离职' : ''}</option>)}</select></label>}
            {form.category === 'client_due_diligence' && <label className="mz-field"><span>关联客户线索</span><select className="mz-select" value={form.related_lead_id || ''} onChange={e => setField('related_lead_id', e.target.value)}><option value="">不关联/手工建立</option>{options.leads.map(lead => <option key={lead.id} value={lead.id}>{lead.company} · {lead.lead_no}</option>)}</select></label>}

            <div className="mz-section">分类信息 · {CATEGORIES[form.category]}</div>
            <div className="mz-grid mz-g2">
              {(DETAILS[form.category] || []).map(field => <DetailField key={field.key} field={field} value={form.details?.[field.key]} onChange={value => setDetail(field.key, value)} />)}
            </div>
            {form.id && <div className="mz-card" style={{ padding: 14 }}>
              <div className="mz-card-h"><div className="mz-card-t">沟通与办理记录</div></div>
              <div className="mz-grid mz-g2">
                <label className="mz-field"><span>方向</span><select className="mz-select" value={commDraft.direction} onChange={e => setCommDraft(current => ({ ...current, direction: e.target.value }))}><option value="outbound">发出</option><option value="inbound">收到</option><option value="internal">内部讨论</option></select></label>
                <label className="mz-field"><span>渠道</span><select className="mz-select" value={commDraft.channel} onChange={e => setCommDraft(current => ({ ...current, channel: e.target.value }))}><option value="email">邮件</option><option value="phone">电话</option><option value="post">信件</option><option value="portal">政府/客户门户</option><option value="meeting">会议</option><option value="other">其他</option></select></label>
              </div>
              <label className="mz-field"><span>主题</span><input className="mz-input" value={commDraft.subject} onChange={e => setCommDraft(current => ({ ...current, subject: e.target.value }))} placeholder="来文标题、邮件主题或通话主题" /></label>
              <label className="mz-field" style={{ marginTop: 10 }}><span>沟通摘要 *</span><textarea className="mz-input" rows={3} value={commDraft.summary} onChange={e => setCommDraft(current => ({ ...current, summary: e.target.value }))} style={{ height: 'auto', padding: 10, resize: 'vertical' }} placeholder="记录对方回复、提交内容、承诺事项或决定" /></label>
              <label className="mz-field" style={{ marginTop: 10 }}><span>下一步</span><input className="mz-input" value={commDraft.next_action} onChange={e => setCommDraft(current => ({ ...current, next_action: e.target.value }))} placeholder="负责人、动作和日期" /></label>
              <div className="mz-actions" style={{ justifyContent: 'flex-end', marginTop: 10 }}><button className="mz-btn mz-btn-p" onClick={addCommunication}>记录沟通</button></div>
              {!form.communications?.length ? <div className="mz-muted" style={{ paddingTop: 12 }}>暂无沟通记录</div> : form.communications.map(note => <div className="mz-row" key={note.id}>
                <span className="mz-tag">{note.direction === 'inbound' ? '收到' : note.direction === 'internal' ? '内部' : '发出'} · {({ email: '邮件', phone: '电话', post: '信件', portal: '门户', meeting: '会议', other: '其他' })[note.channel] || note.channel}</span>
                <div className="mz-grow"><div style={{ fontSize: 12, fontWeight: 600 }}>{note.subject || '沟通记录'}</div><div className="mz-muted" style={{ whiteSpace: 'pre-wrap', marginTop: 4 }}>{note.summary}</div>{note.next_action && <div className="mz-muted" style={{ marginTop: 4 }}>下一步：{note.next_action}</div>}</div>
                <div className="mz-muted">{new Date(note.occurred_at).toLocaleDateString('de-DE')}</div>
              </div>)}
            </div>}
            <label className="mz-field"><span>摘要与下一步</span><textarea className="mz-input" rows={4} maxLength={8000} value={form.summary || ''} onChange={e => setField('summary', e.target.value)} placeholder="沟通内容、当前状态、下一步动作和需要老板决定的问题" style={{ height: 'auto', padding: 10, resize: 'vertical' }} /></label>

            {form.id && <div className="mz-card" style={{ padding: 14 }}>
              <div className="mz-card-h"><div className="mz-card-t">资料附件</div><label className="mz-btn mz-btn-s" style={{ display: 'inline-flex', alignItems: 'center', cursor: uploading ? 'wait' : 'pointer' }}>{uploading ? '上传中…' : '添加文件'}<input type="file" hidden disabled={uploading} onChange={upload} /></label></div>
              <div className="mz-hint">支持 PDF、图片、Office、CSV/TXT；单个文件最大 15 MB。员工支持文件应按最小必要原则上传。</div>
              {!form.attachments?.length ? <div className="mz-muted" style={{ paddingTop: 12 }}>暂无附件</div> : form.attachments.map(att => <div className="mz-row" key={att.id}>
                <div className="mz-grow"><div className="mz-ellipsis" style={{ fontSize: 12 }}>{att.filename}</div><div className="mz-muted">{Math.ceil((att.size || 0) / 1024)} KB · {dateLabel(att.created_at)}</div></div>
                <button className="mz-btn mz-btn-s" onClick={() => openFile(`${API}/items/${form.id}/attachments/${att.id}/file`, token).catch(e => toast(e.message, 'err'))}>查看</button>
                <button className="mz-btn mz-btn-s mz-btn-d" onClick={() => removeAttachment(att)}>移除</button>
              </div>)}
            </div>}
            {!form.id && <div className="mz-hint">先保存事项，再上传往来函件、物料清单、客户核查材料或员工支持文件。</div>}
          </div>
          <div className="mz-drawer-f"><button className="mz-btn" onClick={() => setForm(null)}>取消</button><button className="mz-btn mz-btn-p" disabled={saving} onClick={save}>{saving ? '保存中…' : '保存事项'}</button></div>
        </section>
      </div>}
    </div>
  );
}

function DetailField({ field, value, onChange }) {
  const current = value ?? '';
  if (field.type === 'select') return <label className="mz-field"><span>{field.label}</span><select className="mz-select" value={current} onChange={e => onChange(e.target.value)}><option value="">请选择</option>{Object.entries(field.options || {}).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>;
  if (field.type === 'textarea') return <label className="mz-field"><span>{field.label}</span><textarea className="mz-input" rows={3} value={current} onChange={e => onChange(e.target.value)} style={{ height: 'auto', padding: 10, resize: 'vertical' }} /></label>;
  return <label className="mz-field"><span>{field.label}</span><input className="mz-input" type={field.type || 'text'} min={field.type === 'number' ? 0 : undefined} step={field.type === 'number' ? 'any' : undefined} value={current} onChange={e => onChange(e.target.value)} placeholder={field.placeholder || ''} /></label>;
}

function Kpi({ label, value, note, color }) {
  return <div className="mz-card"><div className="mz-kpi-l">{label}</div><div className="mz-kpi-v" style={color ? { color } : undefined}>{value}</div><div className="mz-kpi-n">{note}</div></div>;
}

function Tab({ active, onClick, label, count }) {
  return <button className={active ? 'on' : ''} onClick={onClick}>{label}{count ? <em>{count}</em> : null}</button>;
}
