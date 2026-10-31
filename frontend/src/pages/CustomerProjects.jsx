import { useCallback, useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import Flow from '../components/Flow.jsx';

// 串联图: the project's stages one after another (a pilot is optional)
const MAIN_STAGES = ['qualifying', 'surveying', 'pilot_planned', 'pilot_running', 'validated', 'quoting', 'contract_review', 'staffing_prep', 'launch_ready', 'live', 'closed_won'];
function stageSteps(stage, history = []) {  // history: stage events, newest first
  // paused / not won: the flow breaks after the last stage the project reached (断点)
  const reached = MAIN_STAGES.includes(stage) ? stage : history.find(e => e.to_stage === stage && MAIN_STAGES.includes(e.from_stage))?.from_stage;
  const at = MAIN_STAGES.indexOf(reached);
  const stopped = !MAIN_STAGES.includes(stage);
  return MAIN_STAGES.map((k, i) => ({
    label: STAGE_LABELS[k],
    state: i < at ? 'done' : i === at ? (k === 'closed_won' ? 'done' : stopped ? 'done' : 'cur') : stopped && i === at + 1 ? 'bad' : 'todo',
    tag: stopped && i === at + 1 ? STAGE_LABELS[stage] : undefined,
  }));
}

const STAGE_LABELS = {
  qualifying: '客户初筛', surveying: '现场勘察', pilot_planned: '试跑准备', pilot_running: '试跑执行',
  validated: '需求验证', quoting: '报价测算', contract_review: '合同审核', staffing_prep: '人员匹配',
  launch_ready: '落地检查', live: '正式运营', paused: '暂停', closed_won: '已交付', closed_lost: '未合作',
};
const NEXT = {
  qualifying: ['surveying'], surveying: ['pilot_planned', 'validated'], pilot_planned: ['pilot_running'],
  pilot_running: ['validated'], validated: ['quoting'], quoting: ['contract_review'],
  contract_review: ['staffing_prep'], staffing_prep: ['launch_ready'], launch_ready: ['live'],
  paused: ['qualifying', 'surveying', 'pilot_planned', 'pilot_running', 'validated', 'quoting', 'contract_review', 'staffing_prep', 'launch_ready', 'live'],
};
const SECTIONS = [
  { key: 'qualification', title: '客户初筛', fields: [
    ['fit_decision', '匹配判断', 'select', [['', '请选择'], ['proceed', '继续'], ['conditional', '有条件继续'], ['reject', '不匹配']]],
    ['decision_owner', '客户决策人', 'text'], ['need_summary', '客户需求摘要', 'area'], ['payment_risk', '付款风险判断', 'text'],
  ]},
  { key: 'survey', title: '现场勘察', fields: [
    ['process_steps', '作业流程与步骤', 'area'], ['volume_basis', '货量与测算口径', 'area'],
    ['control_boundary', '现场指挥与责任边界', 'area'], ['safety_checked', '安全条件已核查', 'check'],
    ['customer_confirmed', '客户已确认勘察数据', 'check'],
  ]},
  { key: 'pilot', title: '流程试跑', fields: [
    ['scope', '试跑范围', 'area'], ['success_metrics', '成功指标', 'area'], ['charge_method', '试跑费用口径', 'text'],
    ['owner', '试跑负责人', 'text'], ['result_summary', '试跑结果', 'area'], ['actual_hours', '实际工时', 'number'],
    ['actual_output', '实际产出', 'number'], ['customer_confirmed', '客户已确认试跑结果', 'check'],
    ['skip_reason', '跳过试跑的原因（填写后可直接通过勘察阶段）', 'area'],
  ]},
  { key: 'commercial', title: '报价框架', fields: [
    ['low_volume', '低位业务量', 'number'], ['base_volume', '基准业务量', 'number'],
    ['peak_volume', '峰值业务量', 'number'], ['break_even_volume', '盈亏平衡业务量', 'number'],
  ]},
  { key: 'legal', title: '合同模式', fields: [
    ['review_status', '审核状态', 'select', [['', '请选择'], ['pending', '待审核'], ['approved', '审核通过'], ['rejected', '需调整']]],
    ['notes', '合同及合规意见', 'area'],
  ]},
  { key: 'staffing', title: '人员匹配', fields: [
    ['planned_headcount', '计划人数', 'number'], ['team_leader', '现场组长', 'text'],
    ['matching_plan', '人员匹配方案', 'area'], ['training_complete', '岗前培训完成', 'check'],
  ]},
  { key: 'launch', title: '落地检查', fields: [
    ['sop_confirmed', 'SOP 已确认', 'check'], ['safety_confirmed', '安全要求已确认', 'check'],
    ['equipment_ready', '设备已就绪', 'check'], ['attendance_ready', '考勤已就绪', 'check'],
    ['scan_ready', '扫码流程已就绪', 'check'], ['billing_ready', '计费流程已就绪', 'check'],
    ['launch_notes', '上线说明', 'area'],
  ]},
  { key: 'review', title: '运营复盘', fields: [
    ['review_date', '复盘日期', 'date'], ['result_summary', '复盘结论', 'area'],
    ['improvements', '改进事项', 'area'], ['long_term_plan', '长期发展计划', 'area'],
  ]},
];

export default function CustomerProjects({ token, user }) {
  const toast = useToast();
  const [params, setParams] = useSearchParams();
  const [items, setItems] = useState([]);
  const [selectedId, setSelectedId] = useState(Number(params.get('projectId')) || null);
  const [project, setProject] = useState(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [section, setSection] = useState('qualification');
  const [form, setForm] = useState({});
  const [reason, setReason] = useState('');
  const [createForm, setCreateForm] = useState({ title: '', client_name: '', site_name: '', service_line: '', warehouse_code: '', target_start_date: '' });
  const canWrite = ['admin', 'hr', 'mgr'].includes(user?.role);
  const selectedSection = useMemo(() => SECTIONS.find(x => x.key === section) || SECTIONS[0], [section]);

  const loadList = useCallback(async () => {
    try {
      const data = await api('/api/v1/customer-projects', { token });
      setItems(data.items || []);
      if (!selectedId && data.items?.length) setSelectedId(data.items[0].id);
    } catch (e) { toast(e.message, 'err'); }
    finally { setLoading(false); }
  }, [token]); // eslint-disable-line react-hooks/exhaustive-deps

  const loadProject = useCallback(async (id) => {
    if (!id) { setProject(null); return; }
    try {
      const data = await api(`/api/v1/customer-projects/${id}`, { token });
      setProject(data);
      setForm(data[section] || {});
      setParams({ projectId: String(id) }, { replace: true });
    } catch (e) { toast(e.message, 'err'); setProject(null); }
  }, [token, section, setParams]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { loadList(); }, [loadList]);
  useEffect(() => { if (selectedId) loadProject(selectedId); else setProject(null); }, [selectedId, loadProject]);
  useEffect(() => { setForm(project?.[section] || {}); }, [project, section]);

  const saveSection = async () => {
    if (!project) return;
    setBusy(true);
    try {
      const data = await api(`/api/v1/customer-projects/${project.id}/sections/${section}`, { method: 'PUT', body: { data: form }, token });
      setProject(prev => ({ ...prev, ...data }));
      toast('阶段记录已保存');
      await loadList();
    } catch (e) { toast(e.message, 'err'); }
    finally { setBusy(false); }
  };
  const transition = async (to_stage) => {
    if (!project) return;
    setBusy(true);
    try {
      const data = await api(`/api/v1/customer-projects/${project.id}/transition`, { method: 'POST', body: { to_stage, reason: reason || undefined }, token });
      setProject(data); setReason(''); toast(`项目已进入：${STAGE_LABELS[to_stage] || to_stage}`); await loadList();
    } catch (e) { toast(e.message, 'err'); }
    finally { setBusy(false); }
  };
  const create = async (e) => {
    e.preventDefault(); setBusy(true);
    try {
      const body = { ...createForm, target_start_date: createForm.target_start_date || null };
      const data = await api('/api/v1/customer-projects', { method: 'POST', body, token });
      toast('客户项目已创建'); setCreateForm({ title: '', client_name: '', site_name: '', service_line: '', warehouse_code: '', target_start_date: '' });
      await loadList(); setSelectedId(data.id);
    } catch (err) { toast(err.message, 'err'); }
    finally { setBusy(false); }
  };
  const linkRecord = async (key, raw) => {
    if (!project) return;
    const id = raw ? Number(raw) : null;
    if (raw && (!Number.isInteger(id) || id < 1)) { toast('请输入有效的记录编号', 'err'); return; }
    setBusy(true);
    try {
      const data = await api(`/api/v1/customer-projects/${project.id}/links`, { method: 'PUT', body: { [key]: id }, token });
      setProject(prev => ({ ...prev, ...data })); toast('关联已更新'); await loadList();
    } catch (e) { toast(e.message, 'err'); }
    finally { setBusy(false); }
  };

  if (loading) return <Loading />;
  const inputStyle = { width: '100%', boxSizing: 'border-box' };
  const fieldControl = ([key, label, type, options]) => {
    const common = { className: 'mz-input', style: inputStyle };
    if (type === 'check') return <label key={key} className="mz-row" style={{ gap: 8 }}><input type="checkbox" checked={form[key] === true} onChange={e => setForm(v => ({ ...v, [key]: e.target.checked }))} /><span>{label}</span></label>;
    if (type === 'select') return <div className="mz-field" key={key}><label>{label}</label><select {...common} value={form[key] || ''} onChange={e => setForm(v => ({ ...v, [key]: e.target.value }))}>{options.map(([v, t]) => <option key={v} value={v}>{t}</option>)}</select></div>;
    const area = type === 'area';
    return <div className="mz-field" key={key}><label>{label}</label>{area
      ? <textarea {...common} rows={3} value={form[key] ?? ''} onChange={e => setForm(v => ({ ...v, [key]: e.target.value }))} />
      : <input {...common} type={type === 'number' ? 'number' : type} step={type === 'number' ? 'any' : undefined} value={form[key] ?? ''} onChange={e => setForm(v => ({ ...v, [key]: type === 'number' ? (e.target.value === '' ? null : Number(e.target.value)) : e.target.value }))} />}</div>;
  };

  return <div className="mz">
    <div className="mz-head">
      <div><div className="mz-title">客户项目全流程</div><div className="mz-sub">把客户接洽、现场勘察、试跑、报价、合同、派工、上线和复盘放在同一项目中留痕。</div></div>
    </div>
    <div className="mz-grid" style={{ gridTemplateColumns: 'minmax(260px, 340px) minmax(0, 1fr)', alignItems: 'start' }}>
      <div>
        {canWrite && <form className="mz-card" onSubmit={create} style={{ display: 'grid', gap: 10 }}>
          <div className="mz-section">新建客户项目</div>
          <input className="mz-input" required minLength={2} placeholder="项目名称" value={createForm.title} onChange={e => setCreateForm(v => ({ ...v, title: e.target.value }))} />
          <input className="mz-input" required minLength={2} placeholder="客户名称" value={createForm.client_name} onChange={e => setCreateForm(v => ({ ...v, client_name: e.target.value }))} />
          <input className="mz-input" placeholder="现场 / 网点名称" value={createForm.site_name} onChange={e => setCreateForm(v => ({ ...v, site_name: e.target.value }))} />
          <input className="mz-input" placeholder="业务线" value={createForm.service_line} onChange={e => setCreateForm(v => ({ ...v, service_line: e.target.value }))} />
          <input className="mz-input" placeholder="仓库代码（受限账号必填）" value={createForm.warehouse_code} onChange={e => setCreateForm(v => ({ ...v, warehouse_code: e.target.value.toUpperCase() }))} />
          <label className="mz-muted">目标启动日期</label><input className="mz-input" type="date" value={createForm.target_start_date} onChange={e => setCreateForm(v => ({ ...v, target_start_date: e.target.value }))} />
          <button className="mz-btn mz-btn-p" disabled={busy}>创建项目</button>
        </form>}
        <div className="mz-card" style={{ padding: 0, marginTop: 12 }}>
          <div className="mz-section" style={{ padding: 14 }}>项目列表 · {items.length}</div>
          {items.length === 0 ? <div className="mz-muted" style={{ padding: 14 }}>暂无项目。可从客户线索创建，或在上方手动新建。</div> : items.map(item =>
            <button key={item.id} className={selectedId === item.id ? 'mz-row on' : 'mz-row'} onClick={() => setSelectedId(item.id)} style={{ width: '100%', padding: 12, textAlign: 'left', border: 0, borderTop: '1px solid var(--bd)', background: selectedId === item.id ? 'var(--bg2)' : 'transparent', cursor: 'pointer' }}>
              <span style={{ flex: 1 }}><strong>{item.title}</strong><small className="mz-muted" style={{ display: 'block', marginTop: 4 }}>{item.project_no} · {item.client_name}</small></span>
              <span className="mz-pill">{STAGE_LABELS[item.stage] || item.stage}</span>
            </button>)}
        </div>
      </div>
      <div>
        {!project ? <div className="mz-card mz-muted">选择一个项目查看阶段记录，或从线索创建项目。</div> : <>
          <div className="mz-card">
            <div className="mz-head" style={{ margin: 0, padding: 0 }}>
              <div><div className="mz-title">{project.title}</div><div className="mz-sub">{project.project_no} · {project.client_name}{project.site_name ? ` · ${project.site_name}` : ''}</div></div>
              <span className="mz-pill">{STAGE_LABELS[project.stage] || project.stage}</span>
            </div>
            <div style={{ marginTop: 14, overflowX: 'auto' }}><Flow steps={stageSteps(project.stage, project.events || [])} jamAt={Infinity} /></div>
            <div className="mz-row" style={{ flexWrap: 'wrap', gap: 8, marginTop: 14 }}>
              {project.lead_id && <span className="mz-pill">线索 #{project.lead_id}</span>}
              {project.quotation_id && <span className="mz-pill">报价 #{project.quotation_id}</span>}
              {project.customer_contract_id && <span className="mz-pill">合同 #{project.customer_contract_id}</span>}
              {project.work_package_id && <span className="mz-pill">工作包 #{project.work_package_id}</span>}
              <a className="mz-btn" href="/quotations">工程报价</a><a className="mz-btn" href="/delivery-setup">合同与工作包</a><a className="mz-btn" href="/staffing">人员派工</a>
            </div>
          </div>
          {canWrite && <div className="mz-card" style={{ marginTop: 12 }}>
            <div className="mz-section">关联现有业务记录</div>
            <div className="mz-grid" style={{ gridTemplateColumns: 'repeat(auto-fit,minmax(190px,1fr))', gap: 10 }}>
              {[['quotation_id', '报价单记录编号'], ['customer_contract_id', '客户合同记录编号'], ['work_package_id', '工作包记录编号']].map(([key, label]) =>
                <form key={key} onSubmit={e => { e.preventDefault(); linkRecord(key, e.currentTarget.elements.linkid.value); }} className="mz-field">
                  <label>{label}</label><div className="mz-row"><input className="mz-input" name="linkid" type="number" min="1" required defaultValue={project[key] || ''} style={{ minWidth: 0 }} /><button className="mz-btn" disabled={busy}>关联</button></div>
                </form>)}
            </div>
          </div>}
          <div className="mz-card" style={{ marginTop: 12 }}>
            <div className="mz-row" style={{ gap: 8, flexWrap: 'wrap' }}>
              <select className="mz-input" style={{ width: 'auto' }} value={section} onChange={e => setSection(e.target.value)}>{SECTIONS.map(s => <option key={s.key} value={s.key}>{s.title}</option>)}</select>
              <span className="mz-muted">编辑阶段资料，保存后由服务端检查门槛。</span>
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit,minmax(220px,1fr))', gap: 12, marginTop: 16 }}>
              {selectedSection.fields.map(fieldControl)}
            </div>
            {canWrite && <button className="mz-btn mz-btn-p" style={{ marginTop: 14 }} disabled={busy} onClick={saveSection}>保存阶段资料</button>}
          </div>
          {canWrite && <div className="mz-card" style={{ marginTop: 12 }}>
            <div className="mz-section">阶段流转</div>
            {['paused', 'closed_lost'].includes(project.stage) || project.stage === 'live' ? <input className="mz-input" placeholder="填写原因 / 复盘结论" value={reason} onChange={e => setReason(e.target.value)} /> : null}
            <div className="mz-row" style={{ gap: 8, flexWrap: 'wrap', marginTop: 10 }}>
              {(NEXT[project.stage] || []).map(next => <button key={next} className="mz-btn mz-btn-p" disabled={busy} onClick={() => transition(next)}>{STAGE_LABELS[next]}</button>)}
              {!['paused', 'closed_won', 'closed_lost'].includes(project.stage) && <button className="mz-btn" disabled={busy || !reason.trim()} onClick={() => transition('paused')}>暂停项目</button>}
              {project.stage === 'live' && <button className="mz-btn" disabled={busy || !reason.trim()} onClick={() => transition('closed_won')}>完成交付</button>}
              {project.stage !== 'closed_lost' && <button className="mz-btn" disabled={busy || !reason.trim()} onClick={() => transition('closed_lost')}>标记未合作</button>}
            </div>
          </div>}
          <div className="mz-card" style={{ marginTop: 12 }}>
            <div className="mz-section">项目流转记录</div>
            {(project.events || []).length ? project.events.map(ev => <div key={ev.id} className="mz-row" style={{ padding: '8px 0', borderBottom: '1px solid var(--bd)', alignItems: 'flex-start' }}><span className="mz-muted" style={{ minWidth: 145 }}>{String(ev.created_at).slice(0, 16).replace('T', ' ')}</span><span><strong>{ev.actor_name}</strong> · {ev.event_type}{ev.to_stage ? `：${STAGE_LABELS[ev.to_stage] || ev.to_stage}` : ''}</span></div>) : <div className="mz-muted">暂无流转记录</div>}
          </div>
        </>}
      </div>
    </div>
  </div>;
}
