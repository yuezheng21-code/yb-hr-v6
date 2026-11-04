import { useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { api } from '../../services/api.js';
import { useToast } from '../../context/ToastContext.jsx';
import { Loading } from '../../components/Spinner.jsx';
import ProcessGuide from '../../components/ProcessGuide.jsx';
import Flow from '../../components/Flow.jsx';
import UserPicker from '../../components/UserPicker.jsx';
import { ROLE_META } from './shared.js';

const API = '/api/v1/admin-workspace';
const TYPE_LABELS = {
  material_requisition: '仓库物料 / 服务申请', customer_collection: '客户催款通知',
  company_info_change: '公司信息变更通知', price_change_notice: '涨价通知',
  employee_warning: '员工书面警告', employee_termination: '员工解约 / 离职文书',
  other_external_letter: '其他对外文书', advisor_consultation: '外部顾问咨询（行政对接）',
};
const STAGE_LABELS = {
  regional_review: '大区运营经理审批', operations_forward: '运营转交行政',
  hr_review: '人事审核', finance_review: '财务确认', admin_draft: '行政起草并发出',
  admin_processing: '行政办理', sent: '已登记发出', completed: '已完成',
  rejected: '已驳回', returned: '已退回',
};
const ASSET_TYPES = {
  fuel_card: '油卡', vehicle: '车辆', internet: '网络', mobile: '手机 / 通讯',
  office: '办公物料', equipment: '设备', insurance: '保险', other: '其他',
};
const ACTION_LABELS = {
  approve: '审批通过', forward: '转交行政', return: '退回补充', reject: '驳回',
  save_draft: '保存文书', send: '登记已发出', complete: '完成办理',
};
const PRIORITY_LABELS = { low: '低', normal: '普通', high: '高', urgent: '紧急' };
const inputStyle = { width: '100%', padding: '9px 10px', borderRadius: 8, border: '1px solid var(--bd)', background: 'var(--bg2, var(--bg))', color: 'var(--tx)', boxSizing: 'border-box' };
const labelStyle = { display: 'grid', gap: 5, fontSize: 12, color: 'var(--tx2)' };
const boxStyle = { background: 'var(--bg2, var(--bg))', border: '1px solid var(--bd)', borderRadius: 12, padding: 16 };
const dateValue = value => value ? String(value).slice(0, 10) : '—';
const formatBytes = value => value == null ? '—' : `${(value / 1024 / 1024).toFixed(2)} MB`;

function Field({ label, children }) {
  return <label style={labelStyle}><span>{label}</span>{children}</label>;
}

function freshFlow(requestType = 'other_external_letter') {
  return {
    request_type: requestType, title: '', summary: '', priority: 'normal', due_date: '',
    warehouse_code: '', related_employee_id: '', lines: [{ name: '', quantity: 1, unit: '件', specification: '' }],
  };
}

const REVIEW_STAGES = ['regional_review', 'operations_forward', 'operations_review', 'hr_review', 'finance_review'];
const ADMIN_STAGES = ['admin_draft', 'admin_processing'];
const DONE_STAGES = ['sent', 'completed'];

/** The whole in-tray as one flow: how many items wait in each kind of stage. */
function flowSteps(rows) {
  const open = rows.filter(r => r.status === 'open' || !DONE_STAGES.includes(r.current_stage));
  const reviewing = open.filter(r => REVIEW_STAGES.includes(r.current_stage)).length;
  const adminWork = open.filter(r => ADMIN_STAGES.includes(r.current_stage)).length;
  const back = rows.filter(r => ['rejected', 'returned'].includes(r.current_stage)).length;
  const done = rows.filter(r => DONE_STAGES.includes(r.current_stage)).length;
  return [
    { label: '发起', sub: `${rows.length} 项${back ? ` · ${back} 项退回 / 驳回` : ''}`, state: rows.length ? 'done' : 'cur', help: '「＋ 新建流转事项」选类型（物料申请、催款、涨价通知、警告、解约、顾问咨询…），写清事实和要求，系统自动派给下一处理人并发消息。' },
    { label: '部门审核', sub: reviewing ? `${reviewing} 项在审` : '无', n: reviewing, state: reviewing ? 'cur' : 'done', help: '大区运营 / 人事 / 财务按类型依次审核：通过、退回补充或驳回。每一步谁做在事项里显示。' },
    { label: '行政起草 / 办理', sub: adminWork ? `${adminWork} 项在办` : '无', n: adminWork, state: adminWork ? 'cur' : 'done', help: '行政起草对外文书（用模板）、对接外部顾问或采购物料；顾问咨询把答复写在「完成」说明里。' },
    { label: '发出 / 完成', sub: done ? `${done} 项` : '', state: done ? 'done' : 'todo', help: '文书登记「已发出」并留存 PDF；申请人收到通知。所有记录可追溯。' },
  ];
}

/** One request's own stages, with the stage it is at now. */
function requestSteps(stages, current) {
  const idx = stages.indexOf(current);
  const stopped = ['rejected', 'returned'].includes(current);
  return stages.map((st, i) => ({ label: STAGE_LABELS[st] || st, state: stopped ? (i === 0 ? 'bad' : 'todo') : i < idx ? 'done' : i === idx ? 'cur' : 'todo', tag: stopped && i === 0 ? STAGE_LABELS[current] : undefined }));
}

function Status({ children, tone = 'normal' }) {
  const color = tone === 'urgent' ? '#b42318' : tone === 'done' ? '#16803c' : '#64748b';
  return <span style={{ color, background: `${color}14`, borderRadius: 99, padding: '4px 8px', whiteSpace: 'nowrap', fontSize: 11 }}>{children}</span>;
}

export default function AdminFlows({ token, user }) {
  const toast = useToast();
  // ?tab=assets (from 待办中心 › 资产到期) opens the asset register directly
  const [tab, setTab] = useState(() => {
    const wanted = new URLSearchParams(window.location.search).get('tab');
    return user?.role === 'admin' && ['assets', 'backups'].includes(wanted) ? wanted : 'flow';
  });
  const [meta, setMeta] = useState(null);
  const [rows, setRows] = useState(null);
  const [assets, setAssets] = useState([]);
  const [entities, setEntities] = useState([]);           // 集团公司 for 所属公司 / 使用公司
  const [assetFilter, setAssetFilter] = useState({ owner: '', user: '' });
  const [backup, setBackup] = useState(null);
  const [backupRuns, setBackupRuns] = useState([]);
  const [selected, setSelected] = useState(null);
  const [form, setForm] = useState(null);
  const [assetForm, setAssetForm] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  // the inline 处理 panel of the detail modal: a note and the people picked for the next step
  const [act, setAct] = useState({ note: '', handlers: [] });
  useEffect(() => { setAct({ note: '', handlers: [] }); }, [selected?.id]);

  const canManage = user?.role === 'admin';
  const loadFlows = async () => {
    const [choices, requests] = await Promise.all([
      api(`${API}/workflow/meta`, { token }),
      api(`${API}/workflow/requests?limit=500`, { token }),
    ]);
    setMeta(choices);
    setRows(requests);
  };
  const loadAssets = async () => {
    const [list, companies] = await Promise.all([
      api(`${API}/assets`, { token }), api('/api/v1/group/entities', { token }).catch(() => []),
    ]);
    setAssets(list);
    setEntities(companies || []);
  };
  const entityName = id => { const e = entities.find(x => x.id === id); return e ? (e.short_name || e.name) : id ? `#${id}` : '未指定'; };
  // a vehicle's owner defaults to the one rental company (only as the form default; the person can change it)
  const rentalOwner = () => { const r = entities.filter(e => e.status === 'active' && (e.roles || []).includes('rental')); return r.length === 1 ? r[0].id : null; };
  const rentsInternally = a => !!(a.owner_entity_id && a.user_entity_id && Number(a.owner_entity_id) !== Number(a.user_entity_id));
  const loadBackups = async () => {
    const [status, runs] = await Promise.all([
      api(`${API}/backups/status`, { token }), api(`${API}/backups?limit=30`, { token }),
    ]);
    setBackup(status);
    setBackupRuns(runs);
  };
  const load = async () => {
    setError('');
    try {
      await loadFlows();
      if (canManage) await Promise.all([loadAssets(), loadBackups()]);
    } catch (e) { setError(e.message || '行政协调中心加载失败'); }
  };

  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // deep link from 待办中心: ?open=<request id> opens that request's detail once the list has loaded (the id is dropped from the URL)
  const [params, setParams] = useSearchParams();
  useEffect(() => {
    const id = Number(params.get('open'));
    if (!id || !rows) return;
    const next = new URLSearchParams(params); next.delete('open'); setParams(next, { replace: true });
    openDetail(rows.find(r => r.id === id) || { id });
  }, [rows]); // eslint-disable-line react-hooks/exhaustive-deps

  const visibleRows = useMemo(() => rows || [], [rows]);
  const setFlowField = (key, value) => setForm(current => ({ ...current, [key]: value }));
  const openCreate = () => {
    const firstType = Object.keys(meta?.types || {})[0] || 'other_external_letter';
    setForm(freshFlow(firstType));
    setSelected(null);
  };
  const openDetail = async row => {
    try {
      const [item, attachments] = await Promise.all([
        api(`${API}/workflow/requests/${row.id}`, { token }),
        api(`${API}/workflow/requests/${row.id}/attachments`, { token }),
      ]);
      setSelected({ ...item, attachments });
    }
    catch (e) { toast(e.message, 'err'); }
  };
  const saveFlow = async event => {
    event.preventDefault();
    if (!form?.title.trim()) return toast('请填写申请标题', 'err');
    const isMaterial = form.request_type === 'material_requisition';
    const body = {
      request_type: form.request_type, title: form.title.trim(), summary: form.summary.trim() || null,
      priority: form.priority, due_date: form.due_date || null,
      warehouse_code: isMaterial ? form.warehouse_code || null : null,
      related_employee_id: ['employee_warning', 'employee_termination'].includes(form.request_type)
        ? Number(form.related_employee_id) || null : null,
      details: isMaterial ? { lines: form.lines.filter(line => line.name.trim()).map(line => ({
        name: line.name.trim(), quantity: Number(line.quantity), unit: line.unit || '件',
        specification: line.specification.trim(),
      })) } : {},
    };
    setBusy(true);
    try {
      await api(`${API}/workflow/requests`, {
        method: 'POST', token, body, idempotencyKey: crypto.randomUUID(),
      });
      toast('已提交，后续处理人会收到系统待办');
      setForm(null);
      await loadFlows();
    } catch (e) { toast(e.message, 'err'); }
    finally { setBusy(false); }
  };
  const transition = async (action, extra = {}) => {
    if (!selected) return;
    setBusy(true);
    try {
      await api(`${API}/workflow/requests/${selected.id}/transition`, {
        method: 'POST', token, body: { action, ...extra },
      });
      await openDetail(selected);
      toast(action === 'send' ? '已登记为发出；请按公司授权渠道实际发送' : '流转状态已更新');
      await loadFlows();
    } catch (e) { toast(e.message, 'err'); }
    finally { setBusy(false); }
  };
  const runBackup = async () => {
    setBusy(true);
    try {
      await api(`${API}/backups/run`, { method: 'POST', token, body: {} });
      toast('备份任务已排队');
      await loadBackups();
    } catch (e) { toast(e.message, 'err'); }
    finally { setBusy(false); }
  };
  const saveAsset = async event => {
    event.preventDefault();
    if (!assetForm?.name?.trim()) return toast('请填写资产名称', 'err');
    const internal = rentsInternally(assetForm);
    const rent = internal && assetForm.intercompany_rent_monthly !== '' && assetForm.intercompany_rent_monthly != null ? Number(assetForm.intercompany_rent_monthly) : null;
    if (internal && !rent && !window.confirm('所属公司和使用公司不同，但没填「月租（集团内部）」：集团内部无偿用车在税务上有风险。仍要保存吗？')) return;
    const body = {
      asset_type: assetForm.asset_type, asset_code: assetForm.asset_code || null,
      name: assetForm.name.trim(), provider: assetForm.provider || null,
      warehouse_code: assetForm.warehouse_code || null, assigned_to: assetForm.assigned_to || null,
      status: assetForm.status || 'active', monthly_cost: assetForm.monthly_cost ? Number(assetForm.monthly_cost) : null,
      start_date: assetForm.start_date || null, end_date: assetForm.end_date || null,
      next_action_date: assetForm.next_action_date || null, notes: assetForm.notes || null,
      owner_entity_id: assetForm.owner_entity_id ? Number(assetForm.owner_entity_id) : null,
      user_entity_id: assetForm.user_entity_id ? Number(assetForm.user_entity_id) : null,
      intercompany_rent_monthly: rent,
      details: assetForm.details || {},
    };
    setBusy(true);
    try {
      await api(assetForm.id ? `${API}/assets/${assetForm.id}` : `${API}/assets`, {
        method: assetForm.id ? 'PUT' : 'POST', token, body,
      });
      setAssetForm(null);
      await loadAssets();
      toast('公司资产台账已更新');
    } catch (e) { toast(e.message, 'err'); }
    finally { setBusy(false); }
  };
  const uploadAttachment = async event => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file || !selected) return;
    const data = new FormData();
    data.append('file', file);
    setBusy(true);
    try {
      const response = await fetch(`${API}/workflow/requests/${selected.id}/attachments`, {
        method: 'POST', body: data, credentials: 'same-origin',
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (!response.ok) {
        const payload = await response.json().catch(() => ({}));
        throw new Error(payload.detail || '附件上传失败');
      }
      await openDetail(selected);
      toast('附件已保存');
    } catch (e) { toast(e.message, 'err'); }
    finally { setBusy(false); }
  };
  const downloadAttachment = async attachment => {
    try {
      const response = await fetch(`${API}/workflow/requests/${selected.id}/attachments/${attachment.id}/file`, {
        credentials: 'same-origin', headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (!response.ok) throw new Error('附件下载失败');
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement('a');
      link.href = url;
      link.download = attachment.filename || attachment.label || 'attachment';
      link.click();
      URL.revokeObjectURL(url);
    } catch (e) { toast(e.message, 'err'); }
  };

  if (!rows && !error) return <Loading />;
  if (error) return <div style={{ ...boxStyle, color: '#b42318' }}>{error}<button className="b bga" onClick={load} style={{ marginLeft: 12 }}>重试</button></div>;

  return (
    <div style={{ display: 'grid', gap: 18, padding: '8px 0 24px' }}>
      <header style={{ display: 'flex', alignItems: 'start', justifyContent: 'space-between', gap: 16, flexWrap: 'wrap' }}>
        <div>
          <h1 style={{ margin: '0 0 6px', fontSize: 24 }}>行政协调中心</h1>
          <div style={{ color: 'var(--tx3)', fontSize: 13 }}>统一接收运营、人事、财务与仓库事项，保留审批、交接和对外文书记录。</div>
        </div>
        <button className="b bga" onClick={openCreate}>＋ 新建流转事项</button>
      </header>
      {canManage && <nav style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
        {[['flow', '部门流转'], ['assets', '车辆 / 油卡 / 网络'], ['backups', '数据备份']].map(([key, title]) =>
          <button key={key} className={tab === key ? 'b' : 'b bga'} onClick={() => setTab(key)}>{title}</button>)}
      </nav>}

      {tab === 'flow' && <>
        <ProcessGuide title="部门流转的流程" page="部门流转 / 行政协调" path="/admin-flows" token={token} steps={flowSteps(visibleRows)} jamAt={8}
          facts={{ 可见事项: visibleRows.length, 我的待办: visibleRows.filter(row => row.allowed_actions?.length).length }} />
        <div style={{ ...boxStyle, display: 'flex', justifyContent: 'space-between', gap: 16, flexWrap: 'wrap' }}>
          <div><b>协作规则</b><div style={{ marginTop: 5, fontSize: 12, color: 'var(--tx3)' }}>仓库物料申请 → 大区运营审批 → 运营转行政；员工警告 / 解约 → 人事落实 → 财务确认 → 行政起草并登记发出。</div></div>
          <div style={{ fontSize: 12, color: 'var(--tx3)' }}>当前待办 {visibleRows.filter(row => row.allowed_actions?.length).length} 项</div>
        </div>
        {visibleRows.length === 0 ? <div className="mz-empty">当前没有可见流转事项。新申请会按所属角色和仓库范围分发。</div> :
          <div style={{ display: 'grid', gap: 10 }}>
            {visibleRows.map(row => <article key={row.id} style={{ ...boxStyle, display: 'grid', gap: 10 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
                <button onClick={() => openDetail(row)} style={{ border: 0, background: 'none', color: 'var(--ac)', fontWeight: 700, cursor: 'pointer', padding: 0, textAlign: 'left' }}>{row.title}</button>
                <div style={{ display: 'flex', gap: 7, flexWrap: 'wrap' }}>
                  <Status tone={row.priority === 'urgent' || row.priority === 'high' ? 'urgent' : 'normal'}>{PRIORITY_LABELS[row.priority] || row.priority}</Status>
                  <Status tone={['completed', 'sent'].includes(row.current_stage) ? 'done' : 'normal'}>{STAGE_LABELS[row.current_stage] || row.current_stage}</Status>
                </div>
              </div>
              <div style={{ color: 'var(--tx3)', fontSize: 12 }}>{TYPE_LABELS[row.request_type] || row.request_type} · {row.request_no} · {row.warehouse_code || '公司事项'} · 截止 {dateValue(row.due_date)}</div>
              {row.handler_names?.length > 0 && <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center', fontSize: 12, color: 'var(--tx3)' }} data-no-i18n>处理人：{row.handler_names.map(n => <span key={n} className="up-chip">{n}</span>)}</div>}
              {row.summary && <div style={{ fontSize: 13, whiteSpace: 'pre-wrap' }}>{row.summary}</div>}
              {row.allowed_actions?.length > 0 && <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                {row.allowed_actions.map(action => <button key={action} className="b bga" disabled={busy} onClick={async () => { await openDetail(row); }}>{ACTION_LABELS[action] || action}</button>)}
              </div>}
            </article>)}
          </div>}
      </>}

      {tab === 'assets' && canManage && <>
        <div style={{ ...boxStyle, display: 'flex', justifyContent: 'space-between', gap: 12, alignItems: 'center' }}>
          <div><b>公司杂项资产和服务</b><div style={{ marginTop: 5, fontSize: 12, color: 'var(--tx3)' }}>记录车辆、油卡、通讯、网络、保险和设备的归属、费用与到期动作。不要录入 PIN、密码或完整卡号。</div></div>
          <button className="b bga" onClick={() => setAssetForm({ asset_type: 'vehicle', name: '', status: 'active', details: {}, owner_entity_id: rentalOwner() })}>＋ 新建资产</button>
        </div>
        {entities.length > 0 && <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', fontSize: 12, color: 'var(--tx3)' }}>
          <span>按公司筛选：</span>
          {[['owner', '所属公司'], ['user', '使用公司']].map(([key, title]) => <select key={key} style={{ ...inputStyle, width: 'auto' }} value={assetFilter[key]} onChange={e => setAssetFilter({ ...assetFilter, [key]: e.target.value })}>
            <option value="">{title}：全部</option>{entities.map(e => <option key={e.id} value={e.id}>{title}：{e.short_name || e.name}</option>)}</select>)}
          <span>车辆在一家公司名下、另一家在用时，月租自动进「集团 › 内部结算」。</span>
        </div>}
        <div style={{ display: 'grid', gap: 9 }}>
          {assets.filter(a => (!assetFilter.owner || String(a.owner_entity_id) === assetFilter.owner) && (!assetFilter.user || String(a.user_entity_id) === assetFilter.user)).map(asset => <button key={asset.id} onClick={() => setAssetForm({ ...asset })} style={{ ...boxStyle, textAlign: 'left', color: 'var(--tx)', cursor: 'pointer' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}><b>{asset.name}</b><Status>{ASSET_TYPES[asset.asset_type] || asset.asset_type} · {asset.status}</Status></div>
            <div style={{ marginTop: 6, color: 'var(--tx3)', fontSize: 12 }}>{asset.asset_code || '无编号'} · {asset.provider || '未登记供应商'} · 仓 {asset.warehouse_code || '公司'} · 月费 {asset.monthly_cost ?? '—'} · 下次处理 {dateValue(asset.next_action_date)}</div>
            {(asset.owner_entity_id || asset.user_entity_id) && <div style={{ marginTop: 4, fontSize: 12 }}>
              所属 {entityName(asset.owner_entity_id)}{rentsInternally(asset) ? <> → 使用 {entityName(asset.user_entity_id)} · {asset.intercompany_rent_monthly ? <span className="mj-tag ok">集团内部月租 €{asset.intercompany_rent_monthly}</span> : <span className="mj-tag bad">没填集团内部月租</span>}</> : ''}
            </div>}
          </button>)}
          {assets.length === 0 && <div className="mz-empty">暂无资产记录</div>}
        </div>
      </>}

      {tab === 'backups' && canManage && <>
        <div style={{ ...boxStyle, display: 'grid', gap: 12 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', gap: 16, alignItems: 'center', flexWrap: 'wrap' }}>
            <div><b>加密备份状态</b><div style={{ marginTop: 5, color: 'var(--tx3)', fontSize: 12 }}>自动任务按设定间隔运行；手动任务可用于升级前留档。</div></div>
            <button className="b bga" disabled={busy || !backup?.configuration?.enabled} onClick={runBackup}>立即备份</button>
          </div>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <Status tone={backup?.configuration?.enabled ? 'done' : 'urgent'}>备份 {backup?.configuration?.enabled ? '已启用' : '未配置'}</Status>
            <Status tone={backup?.configuration?.encryption_key_configured ? 'done' : 'urgent'}>加密密钥 {backup?.configuration?.encryption_key_configured ? '已配置' : '缺失'}</Status>
            <Status tone={backup?.configuration?.local_directory_configured || backup?.configuration?.s3_configured ? 'done' : 'urgent'}>持久目标 {backup?.configuration?.s3_configured ? '异地 S3' : backup?.configuration?.local_directory_configured ? '本地目录' : '缺失'}</Status>
            <Status>间隔 {backup?.configuration?.interval_hours ?? '—'} 小时</Status>
          </div>
          <div style={{ fontSize: 12, color: 'var(--tx3)' }}>最近成功：{backup?.last_success?.completed_at ? new Date(backup.last_success.completed_at).toLocaleString() : '尚无'} · 下一次：{backup?.next_scheduled_at ? new Date(backup.next_scheduled_at).toLocaleString() : '—'}</div>
          {!backup?.configuration?.enabled && <div style={{ fontSize: 12, color: '#b42318' }}>需要在运行环境配置 32 字节备份加密密钥，并设置持久目录或 S3 目标。正式运行建议启用异地 S3，再定期进行恢复演练。</div>}
        </div>
        <div style={{ ...boxStyle, overflowX: 'auto' }}><b>最近备份记录</b><table style={{ width: '100%', borderCollapse: 'collapse', marginTop: 10, fontSize: 12 }}><thead><tr>{['状态', '开始时间', '完成时间', '文件', '大小', '校验'].map(x => <th key={x} style={{ textAlign: 'left', padding: 8, borderBottom: '1px solid var(--bd)' }}>{x}</th>)}</tr></thead><tbody>
          {backupRuns.map(run => <tr key={run.id}><td style={{ padding: 8 }}>{run.status}</td><td style={{ padding: 8 }}>{run.started_at ? new Date(run.started_at).toLocaleString() : '—'}</td><td style={{ padding: 8 }}>{run.completed_at ? new Date(run.completed_at).toLocaleString() : '—'}</td><td style={{ padding: 8 }}>{run.filename || run.error_summary || '—'}</td><td style={{ padding: 8 }}>{formatBytes(run.size_bytes)}</td><td style={{ padding: 8 }}>{run.verified_at ? '已验证' : '—'}</td></tr>)}
          {backupRuns.length === 0 && <tr><td colSpan="6" style={{ padding: 10, color: 'var(--tx3)' }}>还没有备份记录</td></tr>}
        </tbody></table></div>
      </>}

      {form && <div role="dialog" aria-modal="true" style={{ position: 'fixed', inset: 0, zIndex: 100, background: '#0008', display: 'grid', placeItems: 'center', padding: 16 }}>
        <form onSubmit={saveFlow} style={{ ...boxStyle, width: 'min(720px, 96vw)', maxHeight: '90vh', overflow: 'auto', display: 'grid', gap: 12, background: 'var(--bg)' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}><h2 style={{ margin: 0, fontSize: 18 }}>新建跨部门事项</h2><button type="button" className="b bga" onClick={() => setForm(null)}>关闭</button></div>
          <Field label="事项类型"><select style={inputStyle} value={form.request_type} onChange={e => setFlowField('request_type', e.target.value)}>{Object.entries(meta?.types || {}).map(([key, title]) => <option key={key} value={key}>{title}</option>)}</select></Field>
          <Field label="标题"><input style={inputStyle} required maxLength={200} value={form.title} onChange={e => setFlowField('title', e.target.value)} /></Field>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit,minmax(180px,1fr))', gap: 10 }}>
            <Field label="优先级"><select style={inputStyle} value={form.priority} onChange={e => setFlowField('priority', e.target.value)}>{Object.entries(PRIORITY_LABELS).map(([key, title]) => <option key={key} value={key}>{title}</option>)}</select></Field>
            <Field label="期望完成日期"><input style={inputStyle} type="date" value={form.due_date} onChange={e => setFlowField('due_date', e.target.value)} /></Field>
          </div>
          {form.request_type === 'material_requisition' && <>
            <Field label="所属仓库"><select required style={inputStyle} value={form.warehouse_code} onChange={e => setFlowField('warehouse_code', e.target.value)}><option value="">请选择仓库</option>{(meta?.warehouses || []).map(wh => <option key={wh.code} value={wh.code}>{wh.code} · {wh.name} · {wh.zone || '未分区'}</option>)}</select></Field>
            <div style={{ display: 'grid', gap: 8 }}><b style={{ fontSize: 13 }}>物料明细</b>{form.lines.map((line, index) => <div key={index} style={{ ...boxStyle, display: 'grid', gridTemplateColumns: '2fr 1fr 1fr 2fr auto', gap: 7, padding: 9 }}>
              <input aria-label="物料名称" placeholder="名称" style={inputStyle} value={line.name} onChange={e => setFlowField('lines', form.lines.map((x, i) => i === index ? { ...x, name: e.target.value } : x))} />
              <input aria-label="数量" type="number" min="0.01" step="0.01" style={inputStyle} value={line.quantity} onChange={e => setFlowField('lines', form.lines.map((x, i) => i === index ? { ...x, quantity: e.target.value } : x))} />
              <input aria-label="单位" placeholder="单位" style={inputStyle} value={line.unit} onChange={e => setFlowField('lines', form.lines.map((x, i) => i === index ? { ...x, unit: e.target.value } : x))} />
              <input aria-label="规格" placeholder="规格 / 用途" style={inputStyle} value={line.specification} onChange={e => setFlowField('lines', form.lines.map((x, i) => i === index ? { ...x, specification: e.target.value } : x))} />
              <button type="button" className="b bga" onClick={() => setFlowField('lines', form.lines.filter((_, i) => i !== index))}>移除</button>
            </div>)}<button type="button" className="b bga" onClick={() => setFlowField('lines', [...form.lines, { name: '', quantity: 1, unit: '件', specification: '' }])}>＋ 添加物料</button></div>
          </>}
          {['employee_warning', 'employee_termination'].includes(form.request_type) && <Field label="关联员工档案 ID"><input style={inputStyle} type="number" min="1" required value={form.related_employee_id} onChange={e => setFlowField('related_employee_id', e.target.value)} placeholder="在人事档案地址栏或员工列表查看 ID" /></Field>}
          <Field label="背景、依据和处理要求"><textarea rows="5" maxLength={8000} style={{ ...inputStyle, resize: 'vertical' }} value={form.summary} onChange={e => setFlowField('summary', e.target.value)} placeholder="写明事实、原因、期望动作和相关时间；不要粘贴密码或完整卡号。" /></Field>
          <div style={{ display: 'flex', justifyContent: 'end', gap: 8 }}><button type="button" className="b bga" onClick={() => setForm(null)}>取消</button><button className="b" disabled={busy}>提交并通知下一处理人</button></div>
        </form>
      </div>}

      {selected && <div role="dialog" aria-modal="true" style={{ position: 'fixed', inset: 0, zIndex: 110, background: '#0008', display: 'grid', placeItems: 'center', padding: 16 }}>
        <div style={{ ...boxStyle, width: 'min(760px, 96vw)', maxHeight: '90vh', overflow: 'auto', display: 'grid', gap: 12, background: 'var(--bg)' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12 }}><div><h2 style={{ margin: 0, fontSize: 18 }}>{selected.title}</h2><div style={{ color: 'var(--tx3)', fontSize: 12, marginTop: 5 }}>{selected.request_no} · {TYPE_LABELS[selected.request_type]} · {STAGE_LABELS[selected.current_stage] || selected.current_stage}</div>
            {selected.handler_names?.length > 0 && <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center', fontSize: 12, color: 'var(--tx3)', marginTop: 6 }} data-no-i18n>处理人：{selected.handler_names.map(n => <span key={n} className="up-chip">{n}</span>)}</div>}
          </div><button className="b bga" onClick={() => setSelected(null)}>关闭</button></div>
          <div style={{ ...boxStyle, padding: '6px 10px 2px', overflowX: 'auto' }}><Flow steps={requestSteps(meta?.steps?.[selected.request_type] || [], selected.current_stage)} jamAt={Infinity} /></div>
          {selected.summary && <div style={{ ...boxStyle, whiteSpace: 'pre-wrap', fontSize: 13 }}>{selected.summary}</div>}
          {selected.request_type === 'advisor_consultation' && selected.details?.advisor && <div style={{ ...boxStyle, display: 'grid', gap: 4, fontSize: 13 }}>
            <b>对接：{selected.details.advisor.category_label || '外部顾问'}{selected.details.obligation ? ` · 必须项「${selected.details.obligation.title}」` : ''}</b>
            {selected.details.advisor.missing ? <span style={{ color: 'var(--rd)' }}>{selected.details.advisor.hint}</span> : <>
              <span>{selected.details.advisor.firm}{selected.details.advisor.contact_person ? ` · ${selected.details.advisor.contact_person}` : ''}</span>
              {selected.details.advisor.phone && <a href={`tel:${selected.details.advisor.phone}`}>{selected.details.advisor.phone}</a>}
              {selected.details.advisor.email && <a href={`mailto:${selected.details.advisor.email}?subject=${encodeURIComponent(selected.title)}&body=${encodeURIComponent(selected.summary || '')}`}>{selected.details.advisor.email}</a>}
              {selected.details.advisor.languages && <span style={{ color: 'var(--tx3)' }}>语言：{selected.details.advisor.languages}</span>}
            </>}
            <span style={{ color: 'var(--tx3)', fontSize: 12 }}>行政联系顾问后，把答复写在「完成」的说明里（或上传顾问的回复邮件），提问人会收到通知。</span>
          </div>}
          {selected.details?.lines?.length > 0 && <div style={{ ...boxStyle, display: 'grid', gap: 6 }}>{selected.details.lines.map((line, i) => <div key={i}>{line.name} · {line.quantity} {line.unit || ''} · {line.specification || ''}</div>)}</div>}
          <div style={{ ...boxStyle, display: 'grid', gap: 8 }}><div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, alignItems: 'center' }}><b style={{ fontSize: 13 }}>支撑文件</b><label className="b bga" style={{ cursor: 'pointer' }}>＋ 上传<input type="file" onChange={uploadAttachment} style={{ display: 'none' }} /></label></div>
            {(selected.attachments || []).map(file => <button type="button" key={file.id} onClick={() => downloadAttachment(file)} style={{ border: 0, background: 'none', color: 'var(--ac)', cursor: 'pointer', textAlign: 'left', padding: 3 }}>{file.label || file.filename || `附件 ${file.id}`} · {file.uploaded_by || ''}</button>)}
            {!selected.attachments?.length && <span style={{ color: 'var(--tx3)', fontSize: 12 }}>暂无附件</span>}
          </div>
          {selected.current_stage === 'admin_draft' && selected.allowed_actions?.includes('save_draft') && <div style={{ display: 'grid', gap: 8 }}>
            <Field label="文书主题"><input style={inputStyle} value={selected.document_subject || ''} onChange={e => setSelected({ ...selected, document_subject: e.target.value })} /></Field>
            <Field label="收件方"><input style={inputStyle} value={selected.recipient || ''} onChange={e => setSelected({ ...selected, recipient: e.target.value })} /></Field>
            <Field label="文书正文"><textarea rows="9" style={{ ...inputStyle, resize: 'vertical' }} value={selected.document_body || ''} onChange={e => setSelected({ ...selected, document_body: e.target.value })} /></Field>
          </div>}
          {selected.events?.length > 0 && <div style={{ ...boxStyle }}><b style={{ fontSize: 13 }}>流转记录</b><div style={{ display: 'grid', gap: 7, marginTop: 9 }}>{selected.events.map((event, i) => <div key={i} style={{ borderLeft: '2px solid var(--bd)', paddingLeft: 9, fontSize: 12 }}><b>{event.actor_display}</b> · {ACTION_LABELS[event.action] || event.action} · {STAGE_LABELS[event.stage_to] || event.stage_to}<div style={{ color: 'var(--tx3)' }}>{event.note || ''}</div></div>)}</div></div>}
          {selected.allowed_actions?.length > 0 && (() => {
            const actions = selected.allowed_actions;
            const answer = actions.includes('complete') && selected.request_type === 'advisor_consultation';
            const notes = answer || actions.some(a => ['approve', 'forward', 'return', 'reject', 'complete'].includes(a));
            const moves = actions.some(a => ['approve', 'forward'].includes(a)) && selected.next_stage_role;
            const nextRole = ROLE_META[selected.next_stage_role]?.label || selected.next_stage_role;
            return <div style={{ ...boxStyle, display: 'grid', gap: 10 }}>
              <b style={{ fontSize: 13 }}>处理</b>
              {notes && <Field label={answer ? '顾问的答复（必填，会发给提问人）' : '处理说明（选填；退回 / 驳回时写明原因）'}>
                <textarea rows="3" maxLength={8000} style={{ ...inputStyle, resize: 'vertical' }} value={act.note} onChange={e => setAct(p => ({ ...p, note: e.target.value }))}
                  placeholder={answer ? '把顾问怎么说的写在这里' : '写给下一步处理人看的话'} />
              </Field>}
              {moves && <Field label={`指定下一步处理人（可多选；不选 = ${nextRole}全体）`}>
                <UserPicker token={token} value={act.handlers} onChange={handlers => setAct(p => ({ ...p, handlers }))}
                  roles={[...new Set([selected.next_stage_role, 'admin'])]} max={10} placeholder={`输入姓名，从${nextRole}里选`} />
                <span style={{ fontSize: 11, color: 'var(--tx3)' }}>下一步「{STAGE_LABELS[selected.next_stage] || selected.next_stage}」：选了人就只通知这几个人并由他们处理；不选则通知{nextRole}全体，谁先看到谁处理。</span>
              </Field>}
              <div style={{ display: 'flex', justifyContent: 'end', flexWrap: 'wrap', gap: 8 }}>{actions.map(action => <button key={action} className={action === 'reject' ? 'b bga' : 'b'} disabled={busy} onClick={() => {
                if (action === 'save_draft') return transition(action, { document_subject: selected.document_subject || '', document_body: selected.document_body || '' });
                if (action === 'send') {
                  if (!window.confirm('请确认文书已由授权人员通过公司渠道实际发出。此操作只登记发出状态，不会自动发送邮件或信件。')) return;
                  return transition(action, { document_subject: selected.document_subject || '', document_body: selected.document_body || '', recipient: selected.recipient || '' });
                }
                if (action === 'complete' && answer && !act.note.trim()) return toast('请先填写顾问的答复，提问人要看', 'err');
                if (['approve', 'forward'].includes(action)) return transition(action, { note: act.note, handlers: act.handlers });
                transition(action, { note: act.note });
              }}>{ACTION_LABELS[action] || action}</button>)}</div>
            </div>;
          })()}
        </div>
      </div>}

      {assetForm && canManage && <div role="dialog" aria-modal="true" style={{ position: 'fixed', inset: 0, zIndex: 120, background: '#0008', display: 'grid', placeItems: 'center', padding: 16 }}><form onSubmit={saveAsset} style={{ ...boxStyle, width: 'min(620px, 96vw)', maxHeight: '90vh', overflow: 'auto', display: 'grid', gap: 10, background: 'var(--bg)' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between' }}><h2 style={{ margin: 0, fontSize: 18 }}>{assetForm.id ? '编辑资产' : '登记资产'}</h2><button type="button" className="b bga" onClick={() => setAssetForm(null)}>关闭</button></div>
        <Field label="类别"><select style={inputStyle} value={assetForm.asset_type} onChange={e => setAssetForm({ ...assetForm, asset_type: e.target.value, ...(e.target.value === 'vehicle' && !assetForm.id && !assetForm.owner_entity_id ? { owner_entity_id: rentalOwner() } : {}) })}>{Object.entries(ASSET_TYPES).map(([key, title]) => <option key={key} value={key}>{title}</option>)}</select></Field>
        <Field label="名称"><input required style={inputStyle} value={assetForm.name || ''} onChange={e => setAssetForm({ ...assetForm, name: e.target.value })} /></Field>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit,minmax(180px,1fr))', gap: 8 }}>
          {['asset_code', 'provider', 'warehouse_code', 'assigned_to', 'monthly_cost', 'start_date', 'end_date', 'next_action_date'].map(key => <Field key={key} label={{ asset_code: assetForm.asset_type === 'vehicle' ? '资产编号 / 车牌' : '资产编号', provider: '供应商', warehouse_code: '仓库代码', assigned_to: '保管 / 使用人', monthly_cost: '月度成本', start_date: '开始使用（起租）', end_date: '结束（退租）', next_action_date: assetForm.asset_type === 'vehicle' ? '下次 TÜV / 保险 / 续约' : '下次续约 / 检查' }[key]}><input style={inputStyle} type={key === 'monthly_cost' ? 'number' : ['start_date', 'end_date', 'next_action_date'].includes(key) ? 'date' : 'text'} min={key === 'monthly_cost' ? '0' : undefined} step={key === 'monthly_cost' ? '0.01' : undefined} value={assetForm[key] || ''} onChange={e => setAssetForm({ ...assetForm, [key]: e.target.value })} /></Field>)}
        </div>
        {entities.length > 0 && <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit,minmax(180px,1fr))', gap: 8 }}>
          {[['owner_entity_id', '所属公司（登记在哪家 GmbH 名下）'], ['user_entity_id', '使用公司（实际用它的公司）']].map(([key, title]) => <Field key={key} label={title}>
            <select style={inputStyle} value={assetForm[key] || ''} onChange={e => setAssetForm({ ...assetForm, [key]: e.target.value ? Number(e.target.value) : null })}>
              <option value="">未指定</option>{entities.map(e => <option key={e.id} value={e.id}>{e.name}</option>)}</select></Field>)}
          {rentsInternally(assetForm) && <Field label="月租（集团内部，净额 €）"><input style={inputStyle} type="number" min="0" step="0.01" placeholder="按市场价，例如外部租车报价" value={assetForm.intercompany_rent_monthly ?? ''} onChange={e => setAssetForm({ ...assetForm, intercompany_rent_monthly: e.target.value })} /></Field>}
        </div>}
        {rentsInternally(assetForm) && <div style={{ fontSize: 12, color: '#b54708' }}>集团内部用车要按市场价收租并开票，否则税务上有风险。月租会进「集团 › 内部结算」，按开始 / 结束日期折算天数，所以填了月租就必须填「开始使用（起租）」。</div>}
        {assetForm.id && (assetForm.owner_entity_id || assetForm.user_entity_id) && <div style={{ fontSize: 12, color: 'var(--tx3)' }}>车辆交给另一家公司用、或月租要调整：不要直接改这条的公司 / 月租（已经过去或已开票的月份会被改算，系统会拒绝）。先在这条把「结束（退租）」填成交接（调价）前一天、状态选「已结束」并保存，再点「＋ 新建资产」登记新的一条，「开始使用（起租）」填交接当天；交接那个月系统按天拆开，分别算给两家。</div>}
        {!assetForm.id && assetForm.asset_type === 'vehicle' && assetForm.owner_entity_id && assetForm.owner_entity_id === rentalOwner() && <div style={{ fontSize: 12, color: 'var(--tx3)' }}>车辆默认登记在租车公司 {entityName(assetForm.owner_entity_id)} 名下；不对就在「所属公司」里改。</div>}
        <Field label="状态"><select style={inputStyle} value={assetForm.status || 'active'} onChange={e => setAssetForm({ ...assetForm, status: e.target.value })}>{[['active', '使用中'], ['pending', '待启用'], ['maintenance', '维护中'], ['ended', '已结束']].map(([key, name]) => <option key={key} value={key}>{name}</option>)}</select></Field>
        <Field label="备注"><textarea rows="3" style={{ ...inputStyle, resize: 'vertical' }} value={assetForm.notes || ''} onChange={e => setAssetForm({ ...assetForm, notes: e.target.value })} /></Field>
        <div style={{ display: 'flex', justifyContent: 'end', gap: 8 }}><button type="button" className="b bga" onClick={() => setAssetForm(null)}>取消</button><button className="b" disabled={busy}>保存</button></div>
      </form></div>}
    </div>
  );
}
