import { useState, useEffect, useMemo } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';
import { useToast } from '../context/ToastContext.jsx';

/**
 * 仓库 — the HR warehouse is the master record (docs/HR与WMS仓库打通方案.md 3.a, 3.f): name, 片区 (zone), 公司线
 * (biz_line), status and WMS mode are edited here; the customers linked to it are read-only (they live in
 * 「客户合同与工作包 › ① 甲方 × 仓库」); 开通 / 同步 / 停用 WMS calls the WMS platform API through HR. The legacy
 * per-warehouse prices stay as a fallback block until they move to contract prices (phase 3).
 */

const CAPTURE_DEFAULT = {
  recording_mode: 'mixed',
  source_priority: ['client_wms', 'warehouse_terminal', 'worker', 'subcontractor', 'manual'],
  time_rounding_minutes: 1,
  piece_unit_mapping: {},
  required_fields: {
    time: ['work_date', 'shift_id', 'start_at', 'end_at', 'break_minutes'],
    piece: ['work_date', 'task_ref', 'operation_code', 'quantity', 'unit'],
  },
  required_confirmations: ['worker', 'client', 'employer'],
  correction_requires_reason: true,
  subcontractor_scope: 'delivery_evidence_only',
};
const EXPORT_DEFAULT = {
  allowed_granularities: ['summary', 'operation', 'daily_operation'],
  default_granularity: 'daily_operation',
  visible_fields: ['date', 'warehouse', 'operation', 'unit', 'qty', 'hours', 'uph', 'efficiency', 'error_qty'],
  formats: ['xlsx', 'pdf', 'csv'],
};
const SETTLEMENT_DEFAULT = {
  detail_mode: 'summary',
  visible_fields: ['date', 'warehouse', 'operation', 'unit', 'qty', 'hours', 'client_amount'],
  formats: ['xlsx', 'pdf', 'csv'],
};
const GRANULARITIES = [
  ['summary', '仓库周期汇总'],
  ['operation', '按作业类型'],
  ['daily_operation', '按日 × 作业类型'],
];
const EXPORT_FIELDS = [
  ['date', '日期/期间'], ['warehouse', '仓库'], ['operation', '作业'], ['unit', '单位'],
  ['qty', '作业量'], ['hours', '统计工时'], ['uph', '时产'], ['efficiency', '效率'], ['error_qty', '差错量'],
];
const SETTLEMENT_FIELDS = [
  ['date', '日期/期间'], ['warehouse', '仓库'], ['operation', '结算项目'], ['unit', '单位'],
  ['qty', '结算数量'], ['hours', '统计工时'], ['client_amount', '估算金额'],
];
const profileSettings = (value, fallback) => ({ ...fallback, ...(value?.settings || {}) });

const RATE_FIELDS = [
  ['rate_hourly', '时薪'],
  ['rate_load_20gp', '装柜 20GP'],
  ['rate_unload_20gp', '卸柜 20GP'],
  ['rate_load_40gp', '装柜 40GP'],
  ['rate_unload_40gp', '卸柜 40GP'],
  ['rate_45hc', '45HC'],
];
const RATE_ROLES = ['admin', 'fin', 'mgr']; // backend RATE_READ_ROLES: everyone else gets the rates as null

// backend/models/warehouse.py WMS_MODES / WMS_MODE_LABELS
export const WMS_MODES = [
  ['none', '不用 WMS', '甲方用自己的系统，我们只派人'],
  ['labour', '只记作业', '卸柜场、项目现场：PDA 接任务、计件、拍照，不管库存'],
  ['hub', '作业中枢', '甲方或它的仓库方系统给我们发工单，库存在对方系统里'],
  // 0.10 (docs/实施总计划_打卡人员与WMS.md, K14): we have no warehouse of our own — stock is greyed out as 「自营仓（暂不开放）」
  // for a new or changed mode (the backend answers 422); a warehouse that already is stock keeps it and keeps syncing
  ['stock', '自营仓（暂不开放）', '我们没有自己的仓；已有的自营仓照常同步，按模式切换报告转成作业中枢'],
];
const STOCK_CLOSED = '自营仓（暂不开放）';
const MODE_LABEL = Object.fromEntries(WMS_MODES.map(([key, label]) => [key, label]));
const STATUS_OPTIONS = [['active', '启用'], ['inactive', '停用']];
const STATUS_LABEL = Object.fromEntries(STATUS_OPTIONS);
const WMS_STATUS = { not_opened: '未开通', active: '已开通', inactive: '已停用' };
const WMS_ROLE = { admin: '管理员', worker: '作业员', client: '客户' }; // account roles inside the WMS
// the fields of the basic-info form (WarehouseUpdate); code never changes once created (it is the join key everywhere)
const BASIC_FIELDS = ['name', 'zone', 'biz_line', 'status', 'manager', 'phone', 'address', 'latitude', 'longitude', 'clock_radius_m', 'wms_mode'];
const TEXT_FIELDS = new Set(['name', 'zone', 'biz_line', 'manager', 'phone', 'address']);
const EMPTY_NEW = { code: '', name: '', site_type: 'warehouse', zone: '', biz_line: '', status: 'active', wms_mode: 'none', manager: '', phone: '', address: '' };
export const CODE_RE = /^[A-Z0-9-]{2,10}$/; // also the WMS warehouse code once lower-cased (contract P1: [a-z0-9-]{2,40})
const CODE_RULE = '仓库代码只能用英文字母、数字和横线（-），2 到 10 位，例如 DO1 或 ESN-2'; // backend/schemas/warehouse.py
// a 422 from the backend reads「code: Value error, 仓库代码只能…」: show the rule, not the validator's wording
const plainError = message => String(message || '').replace(/(^|；)[\w.]*:? ?Value error, /g, '$1');

// timestamps from the backend are naive UTC
const when = value => {
  if (!value) return '—';
  const text = String(value);
  const date = new Date(/[zZ]$|[+-]\d\d:?\d\d$/.test(text) ? text : text + 'Z');
  return Number.isNaN(date.getTime()) ? text : date.toLocaleString('de-DE', { dateStyle: 'short', timeStyle: 'short' });
};
const clean = (key, value) => {
  if (TEXT_FIELDS.has(key)) { const text = String(value ?? '').trim(); return text || null; }
  if (key === 'latitude' || key === 'longitude') return value === '' || value == null ? null : Number(value);
  if (key === 'clock_radius_m') return value === '' || value == null ? 1000 : Number(value);
  return value ?? null;
};
const sameValue = (a, b) => (a ?? null) === (b ?? null);
const customersText = list => (list == null ? '—' : !list.length ? '未关联'
  : list.slice(0, 2).map(c => c.name).join('、') + (list.length > 2 ? ` 等 ${list.length} 个` : ''));
const okUrl = url => /^https:\/\/|^http:\/\/localhost(:\d+)?\//.test(String(url || ''));
const isAdoptConflict = err => err?.status === 409 && /手工建/.test(err.message || '') && /adopt|接管/.test(err.message || '');

function Field({ label, children, wide }) {
  return <div className="fg" style={wide ? { gridColumn: '1 / -1' } : undefined}><label className="fl">{label}</label>{children}</div>;
}

/** A warehouse's WMS status, as the list and the detail show it (warnings in the tooltip). */
function WmsBadge({ wms }) {
  if (!wms) return <span className="mz-muted">—</span>;
  const color = wms.warnings?.length ? 'var(--og)' : wms.status === 'active' ? 'var(--gn)' : 'var(--tx3)';
  const kind = wms.status === 'active' ? (wms.managed ? ' · HR 托管' : ' · 手工对接') : '';
  return <span style={{ color, whiteSpace: 'nowrap' }} title={(wms.warnings || []).join('\n')}>
    {WMS_STATUS[wms.status] || wms.status}{kind}{wms.warnings?.length ? ` · ${wms.warnings.length} 条提醒` : ''}
  </span>;
}

export default function WarehouseRates({ token, user }) {
  const toast = useToast();
  const navigate = useNavigate();
  const [warehouses, setWarehouses] = useState([]);
  const [loading, setLoading] = useState(true);
  const [selWH, setSelWH] = useState(null);
  const [rates, setRates] = useState(null);          // the selected warehouse (GET /warehouses/{code})
  const [editing, setEditing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState({});
  const [captureText, setCaptureText] = useState(JSON.stringify(CAPTURE_DEFAULT, null, 2));
  const [exportProfile, setExportProfile] = useState(EXPORT_DEFAULT);
  const [settlementProfile, setSettlementProfile] = useState(SETTLEMENT_DEFAULT);
  const [profileBase, setProfileBase] = useState(null); // the three profiles as loaded, to send only the changed ones
  const [search, setSearch] = useState('');
  const [zoneFilter, setZoneFilter] = useState('');
  const [creating, setCreating] = useState(null);       // the 新建仓库 form
  const [regions, setRegions] = useState([]);           // 组织层级: the region list (系统设置 › 片区)
  const [deployments, setDeployments] = useState(null); // admin: WMS 部署 (null = not loaded / not visible)
  const [doors, setDoors] = useState([]);               // GET /wms/instances: the WMS this account may enter
  const [dialog, setDialog] = useState(null);           // 开通 / 同步 / 停用 WMS
  const [remote, setRemote] = useState(null);           // GET /warehouses/{code}/wms (admin)
  const isAdmin = user?.role === 'admin';
  const canEdit = isAdmin;
  const showRates = RATE_ROLES.includes(user?.role);

  // grouped by 片区 then code, so the order does not jump after a save
  const loadList = () => api('/api/v1/warehouses', { token }).then(rows => setWarehouses([...rows].sort((a, b) =>
    (a.zone || '\uffff').localeCompare(b.zone || '\uffff', 'zh') || a.code.localeCompare(b.code))));
  useEffect(() => {
    loadList().catch(e => toast(e.message, 'err')).finally(() => setLoading(false));
    api('/api/v1/wms/instances', { token }).then(setDoors).catch(() => setDoors([]));
    api('/api/v1/org/meta', { token }).then(m => setRegions(m.regions || [])).catch(() => {});
    if (isAdmin) api('/api/v1/wms/deployments', { token }).then(setDeployments).catch(() => setDeployments(null));
  }, [token]); // eslint-disable-line react-hooks/exhaustive-deps

  const fill = r => {
    setRates(r);
    setForm(r ? Object.fromEntries(BASIC_FIELDS.concat(RATE_FIELDS.map(([k]) => k)).map(k => [k, r[k] ?? (TEXT_FIELDS.has(k) ? '' : null)])) : {});
    const capture = JSON.stringify(profileSettings(r?.capture_profile, CAPTURE_DEFAULT), null, 2);
    const exported = profileSettings(r?.client_export_profile, EXPORT_DEFAULT);
    const settlement = profileSettings(r?.settlement_profile, SETTLEMENT_DEFAULT);
    setCaptureText(capture);
    setExportProfile(exported);
    setSettlementProfile(settlement);
    setProfileBase({ capture: JSON.stringify(JSON.parse(capture)), exported: JSON.stringify(exported), settlement: JSON.stringify(settlement) });
  };
  const refresh = async (code = selWH) => {
    const [, r] = await Promise.all([
      loadList().catch(() => null),
      code ? api(`/api/v1/warehouses/${code}`, { token }).catch(() => null) : Promise.resolve(null),
    ]);
    if (code) fill(r);
    api('/api/v1/wms/instances', { token }).then(setDoors).catch(() => {});
    return r;
  };
  const selectWH = async code => {
    setSelWH(code);
    setEditing(false);
    setRemote(null);
    fill(warehouses.find(w => w.code === code) || null);
    fill(await api(`/api/v1/warehouses/${code}`, { token }).catch(() => null));
  };

  const zones = useMemo(() => [...new Set(warehouses.map(w => w.zone).filter(Boolean))].sort(), [warehouses]);
  const bizLines = useMemo(() => [...new Set(warehouses.map(w => w.biz_line).filter(Boolean))].sort(), [warehouses]);
  const activeDeployments = (deployments || []).filter(d => d.active);
  const shown = warehouses.filter(w => (!zoneFilter || (zoneFilter === '__none' ? !w.zone : w.zone === zoneFilter))
    && (!search || [w.code, w.name, w.zone, w.biz_line, ...(w.linked_customers || []).map(c => c.name)]
      .some(v => String(v || '').toLowerCase().includes(search.trim().toLowerCase()))));

  // ── save the basic info, the legacy prices and the profiles: only what changed ──
  const saveRates = async () => {
    let capture;
    try { capture = JSON.parse(captureText); }
    catch { toast('采集档案必须是有效 JSON', 'err'); return; }
    if (!String(form.name || '').trim()) { toast('仓库名称不能为空', 'err'); return; }
    const body = {};
    for (const key of BASIC_FIELDS) {
      const value = clean(key, form[key]);
      if (!sameValue(value, key === 'wms_mode' ? (rates.wms_mode || 'none') : rates[key])) body[key] = value;
    }
    if (canEdit) {
      for (const [key] of RATE_FIELDS) {
        const value = form[key] === '' || form[key] == null ? null : Number(form[key]);
        if (!sameValue(value, rates[key])) body[key] = value;
      }
    }
    if (profileBase && JSON.stringify(capture) !== profileBase.capture) body.capture_profile = capture;
    if (profileBase && JSON.stringify(exportProfile) !== profileBase.exported) body.client_export_profile = exportProfile;
    if (profileBase && JSON.stringify(settlementProfile) !== profileBase.settlement) body.settlement_profile = settlementProfile;
    if (!Object.keys(body).length) { setEditing(false); toast('没有改动', 'ok'); return; }
    setSaving(true);
    try {
      await api(`/api/v1/warehouses/${selWH}`, { method: 'PUT', body, token });
      setEditing(false);
      const r = await refresh();
      const synced = ['name', 'wms_mode', 'status'].some(k => k in body);
      toast(synced && r?.wms?.managed ? '已保存。名称、模式或状态改了：点「同步到 WMS」让 WMS 那边也更新' : '已保存', 'ok');
    } catch (e) { toast(e.message, 'err'); }
    finally { setSaving(false); }
  };

  // ── 新建仓库 (admin; POST /warehouses) ──
  const create = async () => {
    const code = String(creating.code || '').trim().toUpperCase();
    if (!CODE_RE.test(code)) { toast(`${CODE_RULE}（开通 WMS 时，它的小写就是 WMS 仓代码）`, 'err'); return; }
    if (warehouses.some(w => w.code.toUpperCase() === code)) { toast(`仓库代码 ${code} 已经有了`, 'err'); return; }
    if (!String(creating.name || '').trim()) { toast('请填写仓库名称', 'err'); return; }
    const office = creating.site_type === 'office';   // 组织层级: an office clock point has no region and no WMS
    const body = { code, site_type: creating.site_type || 'warehouse', status: creating.status, wms_mode: office ? 'none' : creating.wms_mode, clock_radius_m: office ? 300 : 1000 };
    for (const key of ['name', 'zone', 'biz_line', 'manager', 'phone', 'address']) body[key] = clean(key, creating[key]);
    if (office) body.zone = null;
    try {
      await api('/api/v1/warehouses', { method: 'POST', body, token });
      setCreating(null);
      await loadList();
      await selectWH(code);
      toast(`已建仓库 ${code}。下一步：在「客户合同与工作包 › ① 甲方 × 仓库」关联甲方（自营仓跳过）`, 'ok');
    } catch (e) { toast(plainError(e.message), 'err'); }
  };

  // ── 开通 / 同步 / 停用 WMS ──
  const managedInst = rates?.wms?.instances?.find(i => i.active && i.managed);
  const manualActive = rates?.wms?.instances?.filter(i => i.active && !i.managed) || [];
  // 停用 earlier: 开通 again takes the same WMS warehouse on the same deployment back (backend: what = '重新开通')
  const reopenInst = !managedInst && rates?.wms?.status === 'inactive'
    ? (rates.wms.instances || []).filter(i => i.managed && !i.active).slice(-1)[0] || null : null;
  const openProvision = () => {
    const def = activeDeployments.find(d => d.is_default) || (activeDeployments.length === 1 ? activeDeployments[0] : null);
    setDialog({ kind: 'provision', step: 'confirm', rotate: false, deployment_id: managedInst?.deployment_id || reopenInst?.deployment_id || def?.id || '', busy: false, error: '',
      syncing: !!managedInst, reopening: !!reopenInst, slug: managedInst?.tenant_slug || reopenInst?.tenant_slug || rates.code.toLowerCase() });
  };
  const runProvision = async (adopt = false) => {
    const body = { rotate: !!dialog.rotate, adopt };
    if (!managedInst && dialog.deployment_id) body.deployment_id = Number(dialog.deployment_id);
    setDialog(d => ({ ...d, busy: true, error: '' }));
    try {
      const result = await api(`/api/v1/warehouses/${selWH}/wms/provision`, { method: 'POST', body, token });
      setDialog(d => ({ ...d, busy: false, step: 'result', result }));
      setRemote(null);
      await refresh();
    } catch (e) {
      if (!adopt && isAdoptConflict(e)) setDialog(d => ({ ...d, busy: false, step: 'adopt', error: e.message }));
      else setDialog(d => ({ ...d, busy: false, error: e.message }));
    }
  };
  const runDeactivate = async () => {
    setDialog(d => ({ ...d, busy: true, error: '' }));
    try {
      const result = await api(`/api/v1/warehouses/${selWH}/wms/deactivate`, { method: 'POST', body: { force: !!dialog.force }, token });
      setDialog(d => ({ ...d, busy: false, step: 'result', result }));
      setRemote(null);
      await refresh();
    } catch (e) { setDialog(d => ({ ...d, busy: false, error: e.message })); }
  };
  const checkRemote = async () => {
    setRemote({ loading: true });
    try { setRemote(await api(`/api/v1/warehouses/${selWH}/wms`, { token })); }
    catch (e) { setRemote({ error: e.message }); }
  };
  const enter = async (instId, target) => {
    const win = window.open('', '_blank'); // opened now so the popup blocker lets it through
    try {
      const { url } = await api(`/api/v1/wms/instances/${instId}/launch`, { method: 'POST', token, body: { target } });
      if (win) win.location.href = url; else window.location.href = url;
    } catch (e) { if (win) win.close(); toast(e.message, 'err'); }
  };

  if (loading) return <Loading />;

  // ── the flow block: for the selected warehouse, else across all ──
  const w = rates;
  const live = warehouses.filter(x => (x.status || 'active') === 'active');
  const steps = w ? [
    { label: '建仓库', sub: w.zone ? `${w.code} · ${w.zone}` : '还没填片区', state: w.zone ? 'done' : 'cur',
      help: '代码建好就不再改（打卡、派工、账单、WMS 都按它连）。片区决定按片区任命的经理能不能看到它，从已有片区里选，别写成两种写法。', onClick: canEdit && !w.zone ? () => setEditing(true) : undefined },
    { label: '关联甲方', sub: w.linked_customers?.length ? customersText(w.linked_customers) : w.wms_mode === 'stock' ? '自营仓，跳过' : '还没关联',
      state: w.linked_customers?.length || w.wms_mode === 'stock' ? 'done' : 'cur',
      help: '在「客户合同与工作包 › ① 甲方 × 仓库」把这个仓关联到甲方；共用现场可以关联几个甲方。这里只读，不另存一份。自营仓（不挂甲方）跳过这一步。', onClick: () => navigate('/delivery-setup') },
    { label: '设 WMS 模式', sub: MODE_LABEL[w.wms_mode || 'none'], state: 'done',
      help: '不用 WMS：甲方用自己的系统，我们只派人。只记作业：PDA 接任务、计件、拍照，不管库存。作业中枢：甲方或它的仓库方系统给我们发工单。自营仓（暂不开放）：我们没有自己的仓，新仓不能选。点「编辑」改。',
      onClick: canEdit ? () => setEditing(true) : undefined },
    (() => {
      const wms = w.wms || {};
      if ((w.wms_mode || 'none') === 'none' && wms.status !== 'active') return { label: '开通 WMS', sub: '不用 WMS，跳过', state: 'done', tag: '跳过', help: '模式是「不用 WMS」时不开通。要用 WMS，先把模式改成只记作业或作业中枢。' };
      if (wms.warnings?.length) return { label: '开通 WMS', sub: wms.warnings[0], state: 'bad', help: wms.warnings.join('；') };
      if (wms.status === 'active') return { label: '开通 WMS', sub: wms.managed ? `HR 托管 · ${when(managedInst?.last_sync_at)}` : '手工对接', state: 'done',
        help: '名称、模式、启用状态改过之后，点「同步到 WMS」；改甲方关联或片区不用同步，谁能进 WMS 下次进入时按新范围算。' };
      if (reopenInst) return { label: '开通 WMS', sub: '已停用 · 点「重新开通 WMS」', state: 'cur',
        help: 'WMS 停用过：点「重新开通 WMS」，同一个 WMS 仓（数据都在）重新启用，用原来的 WMS 登记和密钥；要换钥匙就勾选「同时更换密钥」。', onClick: isAdmin ? openProvision : undefined };
      return { label: '开通 WMS', sub: isAdmin && deployments && !activeDeployments.length ? '先登记 WMS 部署' : '点「开通 WMS」', state: 'cur',
        help: '点「开通 WMS」：本系统调用 WMS 平台接口，在 WMS 里建这个仓（仓代码 = 仓库代码小写），预置库位，单点登录密钥和推送密钥两边一次写好，不用复制粘贴对接码。',
        onClick: isAdmin ? (deployments && !activeDeployments.length ? () => navigate('/wms-links') : openProvision) : undefined };
    })(),
    { label: '派驻人员', sub: w.people_today ? `今天 ${w.people_today.total} 人可上岗 · 工作包 ${w.active_work_packages ?? 0}` : '—',
      state: w.people_today?.total ? 'done' : 'cur',
      help: '在「驻场编制」把人派到这个仓的工作包（家仓、第二仓库的人不用派）；没有工作包时先在「客户合同与工作包」建。进 WMS 的权限跟着走：今天能在这个仓上岗的人才能进它的 WMS，驻场结束当天收回。',
      onClick: () => navigate('/staffing') },
    { label: '现场作业', state: w.people_today?.total ? 'cur' : 'todo',
      help: '现场派工、打卡、PDA 计件和拍照；作业记录按工作包入账，进工资、结算和账单。', onClick: () => navigate('/site-dispatch') },
  ] : (() => {
    const unlinked = live.filter(x => x.linked_customers && !x.linked_customers.length && x.wms_mode !== 'stock').length;
    const usesWms = live.filter(x => (x.wms_mode || 'none') !== 'none').length;
    const toOpen = live.filter(x => (x.wms_mode || 'none') !== 'none' && x.wms && x.wms.status !== 'active').length;
    const broken = warehouses.filter(x => x.wms?.warnings?.length).length;
    const empty = live.filter(x => x.people_today && !x.people_today.total).length;
    return [
      { label: '建仓库', sub: `${warehouses.length} 个仓`, state: warehouses.length ? 'done' : 'cur', help: '点「新建仓库」：代码、名称、片区、公司线、WMS 模式。', onClick: canEdit ? () => setCreating({ ...EMPTY_NEW }) : undefined },
      { label: '关联甲方', n: unlinked || undefined, sub: unlinked ? `${unlinked} 个仓还没关联` : '都关联了', state: unlinked ? 'cur' : 'done', help: '在「客户合同与工作包 › ① 甲方 × 仓库」关联；自营仓跳过。', onClick: () => navigate('/delivery-setup') },
      { label: '设 WMS 模式', sub: `${usesWms} 个仓用 WMS`, state: 'done', help: '选一个仓，点「编辑」改模式。不用 WMS 的仓保持「不用 WMS」。' },
      { label: '开通 WMS', n: (broken || toOpen) || undefined, sub: broken ? `${broken} 个仓有提醒` : toOpen ? `${toOpen} 个仓待开通` : usesWms ? '都开通了' : '还没有仓用 WMS',
        state: broken ? 'bad' : toOpen ? 'cur' : usesWms ? 'done' : 'todo', help: '选一个仓，在「WMS」区块点「开通 WMS」。' },
      { label: '派驻人员', n: empty || undefined, sub: empty ? `${empty} 个仓今天没人` : '都有人', state: empty ? 'cur' : 'done', help: '在「驻场编制」把人派到工作包。', onClick: () => navigate('/staffing') },
      { label: '现场作业', state: 'todo', help: '现场派工、打卡、PDA 计件。', onClick: () => navigate('/site-dispatch') },
    ];
  })();
  const allWarnings = warehouses.flatMap(x => (x.wms?.warnings || []).map(t => `${x.code}：${t}`));

  const modeOptions = (current, wmsOpen) => WMS_MODES.map(([key, label, sub]) => (
    <option key={key} value={key} disabled={(key === 'none' && wmsOpen && current !== 'none') || (key === 'stock' && current !== 'stock')}>
      {key === 'stock' && current !== 'stock' ? STOCK_CLOSED : label}{key === 'none' && wmsOpen && current !== 'none' ? '（先停用 WMS）' : ''} · {sub}
    </option>));
  const wmsOpen = rates?.wms?.status === 'active';
  const myDoor = id => doors.find(d => d.id === id);
  const canOpen = isAdmin && rates && (rates.status || 'active') === 'active' && (rates.wms_mode || 'none') !== 'none' && !editing;
  const noPlatform = isAdmin && deployments && !activeDeployments.length && !managedInst;

  return (
    <div style={{ maxWidth: 1320, margin: '0 auto', padding: '8px 0 28px' }}>
      <ProcessGuide title="仓库的流程" page="仓库" path="/warehouses" token={token} steps={steps}
        note={w ? `${w.code} · ${w.name}` : '选一个仓，看它自己走到哪一步'}
        facts={{ 仓库: warehouses.length, 启用: live.length, 用WMS: live.filter(x => (x.wms_mode || 'none') !== 'none').length,
          已开通WMS: warehouses.filter(x => x.wms?.status === 'active').length }}
        warnings={allWarnings.slice(0, 8)} />

      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 16, flexWrap: 'wrap', margin: '4px 0 14px' }}>
        <div>
          <h1 style={{ margin: '0 0 6px', fontSize: 22, color: 'var(--tx)' }}>仓库</h1>
          <div style={{ color: 'var(--tx2)', fontSize: 12 }}>仓库是主数据：片区、公司线、WMS 模式都在这里改。甲方关联在「客户合同与工作包 › ① 甲方 × 仓库」，这里只读。</div>
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          <input className="mz-input" placeholder="搜代码、名称、片区、甲方" value={search} onChange={e => setSearch(e.target.value)} style={{ width: 200 }} />
          <select className="mz-select" value={zoneFilter} onChange={e => setZoneFilter(e.target.value)}>
            <option value="">全部片区</option>
            {zones.map(z => <option key={z} value={z}>{z}</option>)}
            <option value="__none">没填片区</option>
          </select>
          {canEdit && <button className="b bga" onClick={() => setCreating({ ...EMPTY_NEW })}>+ 新建仓库</button>}
        </div>
      </div>

      <div className="cd" style={{ padding: 0, overflowX: 'auto' }}>
        <table className="mz-table" style={{ minWidth: 1080 }}>
          <thead><tr>{['代码', '名称', '片区', '公司线', '状态', 'WMS 模式', '关联甲方', '工作包', '今天可上岗', 'WMS'].map((h, i) => <th key={h} style={{ paddingTop: 12, paddingLeft: i ? undefined : 14 }}>{h}</th>)}</tr></thead>
          <tbody>
            {!shown.length && <tr><td colSpan={10} style={{ textAlign: 'center', color: 'var(--tx3)' }}>{warehouses.length ? '没有符合筛选的仓库' : '还没有仓库'}</td></tr>}
            {shown.map(x => (
              <tr key={x.code} onClick={() => selectWH(x.code)} style={{ cursor: 'pointer', background: selWH === x.code ? 'color-mix(in srgb, var(--ac) 8%, transparent)' : undefined }}>
                <td style={{ paddingLeft: 14, fontWeight: 600 }}>{x.code}</td>
                <td>{x.name}{x.site_type === 'office' && <span className="mz-tag" style={{ marginLeft: 6 }}>办公室打卡点</span>}</td>
                <td>{x.zone || <span className="mz-muted">未填</span>}</td>
                <td>{x.biz_line || '—'}</td>
                <td style={{ color: (x.status || 'active') === 'active' ? undefined : 'var(--tx3)' }}>{STATUS_LABEL[x.status || 'active'] || x.status}</td>
                <td>{x.wms_mode_label || MODE_LABEL[x.wms_mode || 'none']}</td>
                <td style={{ maxWidth: 220, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={(x.linked_customers || []).map(c => c.name).join('、')}>{customersText(x.linked_customers)}</td>
                <td className="mn">{x.active_work_packages ?? '—'}</td>
                <td className="mn" title={x.people_today ? `家仓 / 第二仓库 ${x.people_today.home} 人，只靠驻场 ${x.people_today.placed_only} 人` : ''}>{x.people_today ? x.people_today.total : '—'}</td>
                <td><WmsBadge wms={x.wms} /></td>
              </tr>))}
          </tbody>
        </table>
      </div>

      {!selWH && <div style={{ textAlign: 'center', padding: 24, color: 'var(--tx3)' }}>点一行，看这个仓的详情、WMS 和旧价格</div>}
      {selWH && !rates && <div style={{ textAlign: 'center', padding: 24, color: 'var(--tx3)' }}>读不到这个仓库</div>}

      {selWH && rates && (<>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap', margin: '18px 0 10px' }}>
          <div style={{ fontSize: 16, fontWeight: 700 }}>{rates.code} · {rates.name}</div>
          {canEdit && (!editing
            ? <button className="b bgh" onClick={() => setEditing(true)}>编辑</button>
            : <div style={{ display: 'flex', gap: 6 }}>
                <button className="b bgh" onClick={() => { setEditing(false); fill(rates); }}>取消</button>
                <button className="b bga" onClick={saveRates} disabled={saving}>{saving ? '保存中…' : '保存'}</button>
              </div>)}
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(420px, 1fr))', gap: 12, alignItems: 'start' }}>
          {/* ── basic info ── */}
          <div className="cd" style={{ marginBottom: 0 }}>
            <div className="ct-t">基本信息</div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
              <Field label="仓库代码（建好不再改）"><div className="mn" style={{ fontWeight: 600 }}>{rates.code}</div></Field>
              <Field label="名称">{editing
                ? <input className="fi" value={form.name || ''} onChange={e => setForm({ ...form, name: e.target.value })} />
                : <div>{rates.name}</div>}</Field>
              <Field label={rates.site_type === 'office' ? '片区（办公室打卡点不属于片区）' : '片区（从片区列表里选）'}>{editing && rates.site_type !== 'office'
                ? <select className="fi" value={form.zone || ''} onChange={e => setForm({ ...form, zone: e.target.value })}>
                    <option value="">未填</option>
                    {(regions.length ? regions : zones).map(z => <option key={z} value={z}>{z}</option>)}
                    {form.zone && !(regions.length ? regions : zones).includes(form.zone) && <option value={form.zone}>{form.zone}（不在片区列表里，请改）</option>}
                  </select>
                : <div>{rates.site_type === 'office' ? '—' : (rates.zone || '未填写')}</div>}</Field>
              <Field label="公司线">{editing
                ? <input className="fi" list="wh-biz" value={form.biz_line || ''} onChange={e => setForm({ ...form, biz_line: e.target.value })} maxLength={10} />
                : <div>{rates.biz_line || '未填写'}</div>}</Field>
              <Field label="状态">{editing
                ? <select className="fi" value={form.status || 'active'} onChange={e => setForm({ ...form, status: e.target.value })}>
                    {STATUS_OPTIONS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                  </select>
                : <div>{STATUS_LABEL[rates.status || 'active'] || rates.status}</div>}</Field>
              <Field label="WMS 模式">{editing
                ? <select className="fi" value={form.wms_mode || 'none'} onChange={e => setForm({ ...form, wms_mode: e.target.value })}>
                    {modeOptions(rates.wms_mode || 'none', wmsOpen)}
                  </select>
                : <div>{rates.wms_mode_label || MODE_LABEL[rates.wms_mode || 'none']}</div>}</Field>
              {isAdmin && <>
                <Field label="负责人">{editing
                  ? <input className="fi" value={form.manager || ''} onChange={e => setForm({ ...form, manager: e.target.value })} maxLength={100} />
                  : <div>{rates.manager || '未填写'}</div>}</Field>
                <Field label="电话">{editing
                  ? <input className="fi" value={form.phone || ''} onChange={e => setForm({ ...form, phone: e.target.value })} maxLength={30} />
                  : <div>{rates.phone || '未填写'}</div>}</Field>
              </>}
              <Field label="仓库地址" wide>{editing
                ? <input className="fi" value={form.address || ''} onChange={e => setForm({ ...form, address: e.target.value })} maxLength={200} />
                : <div>{rates.address || '未填写'}</div>}</Field>
              <Field label="纬度 Latitude">{editing
                ? <input className="fi" type="number" step="any" value={form.latitude ?? ''} onChange={e => setForm({ ...form, latitude: e.target.value === '' ? null : Number(e.target.value) })} />
                : <div className="mn">{rates.latitude ?? '未配置'}</div>}</Field>
              <Field label="经度 Longitude">{editing
                ? <input className="fi" type="number" step="any" value={form.longitude ?? ''} onChange={e => setForm({ ...form, longitude: e.target.value === '' ? null : Number(e.target.value) })} />
                : <div className="mn">{rates.longitude ?? '未配置'}</div>}</Field>
              <Field label="打卡半径（米）">{editing
                ? <input className="fi" type="number" min="50" max="10000" value={form.clock_radius_m ?? 1000} onChange={e => setForm({ ...form, clock_radius_m: Number(e.target.value) })} />
                : <div className="mn">{rates.clock_radius_m ?? 1000} m</div>}</Field>
              <div className="fg" style={{ alignSelf: 'end', fontSize: 11, color: 'var(--tx3)', lineHeight: 1.5 }}>
                默认半径为 1000 米。员工打卡时将以此坐标和半径验证位置。
              </div>
            </div>
            <datalist id="wh-zones">{zones.map(z => <option key={z} value={z} />)}</datalist>
            <datalist id="wh-biz">{bizLines.map(b => <option key={b} value={b} />)}</datalist>
            {(rates.latitude == null || rates.longitude == null) && (
              <div style={{ marginTop: 12, padding: '8px 10px', fontSize: 12, color: 'var(--og)', background: 'color-mix(in srgb, var(--og) 8%, transparent)', borderRadius: 'var(--R2)' }}>
                请由管理员填写经纬度后启用该仓库的定位打卡。
              </div>
            )}
            <div style={{ borderTop: '1px solid var(--bd)', marginTop: 14, paddingTop: 12, display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 10 }}>
              <Field label="关联甲方（只读）">
                <div>{rates.linked_customers == null ? '—' : rates.linked_customers.length ? rates.linked_customers.map(c => c.name).join('、') : rates.wms_mode === 'stock' ? '没有（自营仓）' : '还没关联'}</div>
                <button type="button" className="mz-btn mz-btn-s" style={{ alignSelf: 'flex-start', marginTop: 4 }} onClick={() => navigate('/delivery-setup')}>去「① 甲方 × 仓库」改</button>
              </Field>
              <Field label="执行中的工作包"><div className="mn">{rates.active_work_packages ?? '—'}</div></Field>
              <Field label="今天可在这里上岗">
                <div className="mn">{rates.people_today ? rates.people_today.total : '—'}</div>
                {rates.people_today && <div className="mz-muted">家仓 / 第二仓库 {rates.people_today.home} · 只靠驻场 {rates.people_today.placed_only}</div>}
              </Field>
            </div>
          </div>

          {/* ── WMS ── */}
          <div className="cd" style={{ marginBottom: 0 }}>
            <div className="ct-t">WMS</div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10, marginBottom: 12 }}>
              <Field label="模式"><div>{rates.wms_mode_label || MODE_LABEL[rates.wms_mode || 'none']}</div></Field>
              <Field label="状态"><div><WmsBadge wms={rates.wms} /></div></Field>
            </div>
            {(rates.wms?.warnings || []).map(t => (
              <div key={t} className="alert alert-og" style={{ marginBottom: 8 }}>{t}</div>))}
            {(rates.wms?.instances || []).map(inst => {
              const door = myDoor(inst.id);
              return (
                <div key={inst.id} style={{ border: '1px solid var(--bd)', borderRadius: 'var(--R2)', padding: '10px 12px', marginBottom: 8, opacity: inst.active ? 1 : .6 }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                    <b style={{ fontSize: 12 }}>{inst.name}</b>
                    <span className="mz-tag">{inst.managed ? '自动开通 · HR 托管' : '手工对接'}{inst.active ? '' : ' · 已停用'}</span>
                  </div>
                  <div className="mz-muted" style={{ marginTop: 4, lineHeight: 1.6 }}>
                    {inst.tenant_slug && <>WMS 仓代码 <span className="mn">{inst.tenant_slug}</span> · </>}
                    {inst.wms_mode && <>WMS 里的模式 {MODE_LABEL[inst.wms_mode] || inst.wms_mode} · </>}
                    最近同步 {when(inst.last_sync_at)} · 最近拉取下发 {when(inst.downlink_pulled_at)}
                  </div>
                  {inst.last_sync_error && <div style={{ fontSize: 11, color: 'var(--rd)', marginTop: 4 }}>{inst.last_sync_error}</div>}
                  {inst.active && door?.targets?.length > 0 && <div style={{ display: 'flex', gap: 6, marginTop: 8 }}>
                    {door.targets.includes('console') && <button type="button" className="mz-btn mz-btn-s" onClick={() => enter(inst.id, 'console')}>进入 WMS 后台</button>}
                    {door.targets.includes('pda') && <button type="button" className="mz-btn mz-btn-s" onClick={() => enter(inst.id, 'pda')}>进入 PDA</button>}
                  </div>}
                </div>);
            })}
            {!rates.wms?.instances?.length && <div className="mz-muted" style={{ marginBottom: 10 }}>{(rates.wms_mode || 'none') === 'none' ? '这个仓不用 WMS。要用，先点「编辑」选一个模式。' : '还没开通 WMS。'}</div>}
            {manualActive.length > 0 && isAdmin && <div className="mz-hint" style={{ marginBottom: 10 }}>手工对接的 WMS 在「客户仓 WMS」里管理；在这里点「开通 WMS」会把同一套 WMS 上的手工登记改成 HR 托管（钥匙两边一次换好）。</div>}
            {noPlatform && (rates.wms_mode || 'none') !== 'none' && <div className="alert alert-og">
              未配置 WMS 平台：先在「客户仓 WMS › WMS 部署」登记那套 WMS 的地址和平台密钥，才能在这里开通。
              <div><button type="button" className="mz-btn mz-btn-s" style={{ marginTop: 6 }} onClick={() => navigate('/wms-links')}>去登记 WMS 部署</button></div>
            </div>}
            {isAdmin && <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              {canOpen && !noPlatform && <button className="b bga" onClick={openProvision}>{managedInst ? '同步到 WMS' : reopenInst ? '重新开通 WMS' : '开通 WMS'}</button>}
              {managedInst && <button className="b bgr" disabled={editing} onClick={() => setDialog({ kind: 'deactivate', step: 'confirm', force: false, busy: false, error: '', slug: managedInst.tenant_slug })}>停用 WMS</button>}
              {rates.wms?.instances?.some(i => i.managed) && <button className="b bgh" disabled={remote?.loading} onClick={checkRemote}>{remote?.loading ? '查询中…' : '查 WMS 那边的状态'}</button>}
            </div>}
            {editing && isAdmin && <div className="mz-hint" style={{ marginTop: 6 }}>先保存或取消编辑，再开通 / 同步 WMS。</div>}
            {isAdmin && (rates.status || 'active') !== 'active' && !managedInst && <div className="mz-hint" style={{ marginTop: 6 }}>仓库已停用，不能开通 WMS。</div>}
            {remote && !remote.loading && <div style={{ marginTop: 10, fontSize: 12 }}>
              {remote.error && <div style={{ color: 'var(--rd)' }}>{remote.error}</div>}
              {(remote.instances || []).filter(i => i.managed).map(i => (
                <div key={i.instance_id} style={{ border: '1px dashed var(--bd)', borderRadius: 'var(--R2)', padding: '8px 10px', marginBottom: 6, lineHeight: 1.7 }}>
                  <b>{i.tenant_slug}</b>
                  {i.remote_error && <div style={{ color: 'var(--rd)' }}>{i.remote_error}</div>}
                  {i.remote && <div className="mz-muted">
                    WMS 里：{i.remote.name} · 模式 {MODE_LABEL[i.remote.wms_mode] || i.remote.wms_mode || '—'} · {i.remote.active ? '启用' : '已停用'}
                    {' · '}{i.remote.managed_by === 'hr' ? 'HR 托管' : `管理方 ${i.remote.managed_by || '手工'}`} · {i.remote.hr_linked ? '已连上本系统' : '没连上本系统'}
                    <br />账号：{Object.entries(i.remote.users || {}).map(([role, n]) => `${WMS_ROLE[role] || role} ${n}`).join('，') || '没有'}
                    <br />最近推送 {when(i.remote.last_push_at)} · 最近拉取下发 {when(i.remote.last_downlink_at)}
                  </div>}
                </div>))}
            </div>}
          </div>
        </div>

        {/* ── legacy prices: unchanged this round, only labelled ── */}
        {showRates && <div className="cd" style={{ marginTop: 12 }}>
          <div className="ct-t" style={{ marginBottom: 4 }}>旧价格：只在没有工作包价时兜底，之后迁到合同价</div>
          <div className="mz-hint" style={{ marginBottom: 12, lineHeight: 1.6 }}>{rates.legacy_rates_hint || '这些是旧的仓库价：只在工作包没有价格时兜底，账单里会告警；以后改到客户合同价。'} 新的价格请在「客户合同与工作包 › ③ 工作包」录。</div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: 10 }}>
            {RATE_FIELDS.map(([key, label]) => (
              <div key={key} className="fg">
                <label className="fl">{label}</label>
                {editing && canEdit
                  ? <input className="fi" type="number" step="0.01" value={form[key] ?? ''}
                      onChange={e => setForm({ ...form, [key]: e.target.value === '' ? null : Number(e.target.value) })} />
                  : <div style={{ fontVariantNumeric: 'tabular-nums', fontWeight: 500 }}>{rates[key] == null ? '—' : `€${rates[key]}`}</div>}
              </div>
            ))}
          </div>
        </div>}

        <div className="cd" style={{ marginTop: 12 }}>
          <div className="ct-t" style={{ marginBottom: 12 }}>仓库记录与披露档案</div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: 16 }}>
            <section>
              <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 6 }}>
                终端采集规则 · v{rates.capture_profile?.version || 1}
              </div>
              <div style={{ fontSize: 11, color: 'var(--tx3)', lineHeight: 1.5, marginBottom: 6 }}>
                按仓配置来源优先级、工时取整、计件单位、必填证据和三方核验。分包项目范围固定为履约/验收证据，不管理分包商员工工资。
              </div>
              {editing
                ? <textarea className="fi" rows={14} value={captureText} onChange={e => setCaptureText(e.target.value)} style={{ fontFamily: 'monospace', fontSize: 11 }} />
                : <pre style={{ whiteSpace: 'pre-wrap', fontSize: 10, background: 'var(--bg)', padding: 10, borderRadius: 6, overflow: 'auto' }}>{captureText}</pre>}
              <div style={{ fontSize: 10, color: 'var(--tx3)', marginTop: 4 }}>
                配置变更自动保存版本历史；具体 WMS 字段映射须在对应适配器接入时启用。
              </div>
            </section>
            <section>
              <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 6 }}>
                甲方履约核对导出 · v{rates.client_export_profile?.version || 1}
              </div>
              <div style={{ fontSize: 11, color: 'var(--tx3)', marginBottom: 6 }}>允许的默认下载粒度</div>
              {GRANULARITIES.map(([key, label]) => (
                <label key={key} style={{ display: 'block', fontSize: 11, margin: '6px 0' }}>
                  <input type="checkbox" checked={exportProfile.allowed_granularities?.includes(key) || false}
                    disabled={!editing || (exportProfile.allowed_granularities?.length === 1 && exportProfile.allowed_granularities.includes(key))}
                    onChange={() => {
                      const current = exportProfile.allowed_granularities || [];
                      const next = current.includes(key) ? current.filter(x => x !== key) : [...current, key];
                      setExportProfile({ ...exportProfile, allowed_granularities: next,
                        default_granularity: next.includes(exportProfile.default_granularity) ? exportProfile.default_granularity : (next[0] || 'summary') });
                    }} /> {label}
                </label>
              ))}
              <label className="fl" style={{ marginTop: 8 }}>默认粒度</label>
              <select className="fi" disabled={!editing} value={exportProfile.default_granularity}
                onChange={e => setExportProfile({ ...exportProfile, default_granularity: e.target.value })}>
                {GRANULARITIES.filter(([key]) => exportProfile.allowed_granularities?.includes(key))
                  .map(([key, label]) => <option key={key} value={key}>{label}</option>)}
              </select>
              <div style={{ fontSize: 11, fontWeight: 600, marginTop: 10 }}>甲方核对字段</div>
              {EXPORT_FIELDS.map(([key, label]) => (
                <label key={key} style={{ display: 'inline-flex', alignItems: 'center', fontSize: 10, margin: '5px 12px 0 0' }}>
                  <input type="checkbox" checked={exportProfile.visible_fields?.includes(key) || false}
                    disabled={!editing || key === 'warehouse'}
                    onChange={() => {
                      const current = exportProfile.visible_fields || [];
                      const next = current.includes(key) ? current.filter(x => x !== key) : [...current, key];
                      setExportProfile({ ...exportProfile, visible_fields: next });
                    }} /> {label}
                </label>
              ))}
              <div style={{ fontSize: 10, color: 'var(--tx3)', marginTop: 5 }}>甲方核对导出支持 XLSX 和 PDF；不含员工工资、供应商成本或利润。</div>
              <div style={{ fontSize: 12, fontWeight: 600, margin: '18px 0 6px' }}>
                甲方结算披露 · v{rates.settlement_profile?.version || 1}
              </div>
              <label className="fl">金额粒度</label>
              <select className="fi" disabled={!editing} value={settlementProfile.detail_mode}
                onChange={e => setSettlementProfile({ ...settlementProfile, detail_mode: e.target.value })}>
                <option value="summary">仅周期汇总金额</option>
                <option value="line">逐日 × 作业项金额</option>
              </select>
              <div style={{ fontSize: 11, fontWeight: 600, marginTop: 10 }}>结算参考字段</div>
              {SETTLEMENT_FIELDS.map(([key, label]) => (
                <label key={key} style={{ display: 'inline-flex', alignItems: 'center', fontSize: 10, margin: '5px 12px 0 0' }}>
                  <input type="checkbox" checked={settlementProfile.visible_fields?.includes(key) || false}
                    disabled={!editing || key === 'warehouse' || key === 'client_amount'}
                    onChange={() => {
                      const current = settlementProfile.visible_fields || [];
                      const next = current.includes(key) ? current.filter(x => x !== key) : [...current, key];
                      setSettlementProfile({ ...settlementProfile, visible_fields: next });
                    }} /> {label}
                </label>
              ))}
              <div style={{ fontSize: 10, color: 'var(--tx3)', marginTop: 5 }}>该设置独立于员工工资、分包成本和内部毛利。</div>
            </section>
          </div>
        </div>
      </>)}

      {/* ── 新建仓库 ── */}
      {creating && <Modal title="新建仓库" onClose={() => setCreating(null)}
        footer={<><button className="mz-btn" onClick={() => setCreating(null)}>取消</button><button className="mz-btn mz-btn-p" onClick={create}>建仓库</button></>}>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
          <div className="mz-field"><label>仓库代码（2-10 位大写字母 / 数字 / 横线，建好不再改）</label>
            <input className="mz-input mn" value={creating.code} maxLength={10} autoCapitalize="characters" autoComplete="off" spellCheck={false}
              style={{ textTransform: 'uppercase' }} title={CODE_RULE}
              onChange={e => setCreating(v => ({ ...v, code: e.target.value.toUpperCase().replace(/\s/g, '') }))} placeholder="例：DTM9 或 ESN-2" /></div>
          <div className="mz-field"><label>名称</label>
            <input className="mz-input" value={creating.name} maxLength={100} onChange={e => setCreating(v => ({ ...v, name: e.target.value }))} placeholder="例：Amazon DTM9 Dortmund" /></div>
          <div className="mz-field"><label>地点类型</label>
            <select className="mz-select" value={creating.site_type} onChange={e => setCreating(v => ({ ...v, site_type: e.target.value, ...(e.target.value === 'office' ? { zone: '', wms_mode: 'none' } : {}) }))}>
              <option value="warehouse">仓库（客户现场）</option>
              <option value="office">办公室打卡点（办公室序列在这里打卡）</option>
            </select></div>
          {creating.site_type !== 'office' && <div className="mz-field"><label>片区（从片区列表里选）</label>
            <select className="mz-select" value={creating.zone} onChange={e => setCreating(v => ({ ...v, zone: e.target.value }))}>
              <option value="">未填</option>
              {(regions.length ? regions : zones).map(z => <option key={z} value={z}>{z}</option>)}
            </select></div>}
          <div className="mz-field"><label>公司线</label>
            <input className="mz-input" list="wh-biz-new" value={creating.biz_line} maxLength={10} onChange={e => setCreating(v => ({ ...v, biz_line: e.target.value }))} />
            <datalist id="wh-biz-new">{bizLines.map(b => <option key={b} value={b} />)}</datalist></div>
          <div className="mz-field"><label>状态</label>
            <select className="mz-select" value={creating.status} onChange={e => setCreating(v => ({ ...v, status: e.target.value }))}>
              {STATUS_OPTIONS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
            </select></div>
          {creating.site_type !== 'office' && <div className="mz-field"><label>WMS 模式</label>
            <select className="mz-select" value={creating.wms_mode} onChange={e => setCreating(v => ({ ...v, wms_mode: e.target.value }))}>
              {modeOptions('none', false)}
            </select></div>}
          <div className="mz-field"><label>负责人</label>
            <input className="mz-input" value={creating.manager} maxLength={100} onChange={e => setCreating(v => ({ ...v, manager: e.target.value }))} /></div>
          <div className="mz-field"><label>电话</label>
            <input className="mz-input" value={creating.phone} maxLength={30} onChange={e => setCreating(v => ({ ...v, phone: e.target.value }))} /></div>
          <div className="mz-field" style={{ gridColumn: '1 / -1' }}><label>仓库地址</label>
            <input className="mz-input" value={creating.address} maxLength={200} onChange={e => setCreating(v => ({ ...v, address: e.target.value }))} /></div>
        </div>
        <div className="mz-hint" style={{ marginTop: 12, lineHeight: 1.6 }}>
          建好之后：在「客户合同与工作包 › ① 甲方 × 仓库」关联甲方（自营仓跳过）→ 在这里点「开通 WMS」（模式不是「不用 WMS」时）→ 在「驻场编制」派人。打卡坐标在仓库详情里填。
        </div>
      </Modal>}

      {/* ── 开通 / 同步 WMS ── */}
      {dialog?.kind === 'provision' && rates && (() => {
        const dep = (deployments || []).find(d => d.id === Number(dialog.deployment_id));
        const { syncing, reopening, slug } = dialog; // as it was when the dialog opened (the refresh after success changes managedInst)
        const mode = MODE_LABEL[rates.wms_mode] || rates.wms_mode;
        const close = () => setDialog(null);
        if (dialog.step === 'result') {
          const r = dialog.result || {};
          const seeded = Array.isArray(r.locations_seeded) ? r.locations_seeded.length : r.locations_seeded;
          const what = r.what || (syncing ? '同步' : reopening ? '重新开通' : '开通'); // backend: 开通 / 重新开通 / 同步
          const linkStyle = { display: 'inline-flex', alignItems: 'center', textDecoration: 'none' };
          return <Modal title={`已${what} · ${rates.code}`} onClose={close}
            footer={<button className="mz-btn mz-btn-p" onClick={close}>好</button>}>
            <div style={{ display: 'grid', gap: 10, fontSize: 13, lineHeight: 1.7 }}>
              <div className="alert alert-gn" style={{ margin: 0 }}>{r.note || '完成'}</div>
              <div>WMS 仓 <b className="mn">{r.tenant_slug}</b>（部署「{r.deployment?.name || '—'}」）· 模式 {MODE_LABEL[r.wms_mode] || r.wms_mode}</div>
              <div>在 WMS 里：{r.reopened ? '重新启用了原来的仓（数据都在）' : r.created_in_wms ? '新建了这个仓' : '更新了已有的仓'}；在本系统：{r.created_in_hr ? '新建了 WMS 登记' : '用原来的 WMS 登记'}{r.adopted_manual_instance ? '（手工对接的登记已改为 HR 托管）' : ''}</div>
              <div>预置库位：{seeded == null ? '—' : seeded ? `${seeded} 个` : '没有新加（已经有库位）'}</div>
              <div>单点登录密钥：{r.rotated?.sso_secret ? '已换新的' : '不变'}；推送密钥：{r.rotated?.ingest_key ? '已换新的' : '不变'}（两边同时写好，不用复制粘贴）</div>
              {r.instance_id && <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <button className="mz-btn mz-btn-p" onClick={() => enter(r.instance_id, 'console')}>进入 WMS 后台</button>
                <button className="mz-btn mz-btn-p" onClick={() => enter(r.instance_id, 'pda')}>进入 PDA</button>
              </div>}
              <div className="mz-hint">推荐用「进入 WMS 后台 / 进入 PDA」：用本系统账号直接进这个仓，不用 WMS 密码，权限跟着派驻和任命走。以后在这里的 WMS 区块或「客户仓 WMS」也能一键进入。</div>
              {(okUrl(r.console_url) || okUrl(r.pda_url)) && <div style={{ display: 'grid', gap: 6 }}>
                <div className="mz-muted">下面两个是这个仓自己的 WMS 登录页（地址带 ?slug={r.tenant_slug}，打开就是这个仓）：要用 WMS 自己的账号和密码登录，只给没有本系统账号的人用，或存成书签。</div>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  {okUrl(r.console_url) && <a className="mz-btn" href={r.console_url} target="_blank" rel="noopener noreferrer" style={linkStyle}>WMS 登录页（后台）</a>}
                  {okUrl(r.pda_url) && <a className="mz-btn" href={r.pda_url} target="_blank" rel="noopener noreferrer" style={linkStyle}>WMS 登录页（PDA）</a>}
                </div>
              </div>}
              <div className="mz-hint">下一步：在「驻场编制」把人派到这个仓；今天能在这里上岗的人才能进这个 WMS。</div>
            </div>
          </Modal>;
        }
        if (dialog.step === 'adopt') {
          return <Modal title={`接管 WMS 里手工建的仓 · ${slug}`} onClose={close}
            footer={<><button className="mz-btn" onClick={close}>取消</button><button className="mz-btn mz-btn-p" disabled={dialog.busy} onClick={() => runProvision(true)}>{dialog.busy ? '接管中…' : '确认接管'}</button></>}>
            <div style={{ display: 'grid', gap: 10, fontSize: 13, lineHeight: 1.7 }}>
              <div className="alert alert-og" style={{ margin: 0 }}>{dialog.error}</div>
              <div>WMS 里已经有一个手工建的仓 <b className="mn">{slug}</b>。确认接管后：</div>
              <ul style={{ margin: 0, paddingLeft: 20 }}>
                <li>它改由 HR 管：名称、模式、启用状态以本系统为准；</li>
                <li>单点登录密钥和推送密钥由本系统一次写好，WMS 里原来粘贴的对接码作废；</li>
                <li>WMS 里原有的库存、单据、账号、库位都保留，不删任何数据。</li>
              </ul>
            </div>
          </Modal>;
        }
        const verb = syncing ? '同步' : reopening ? '重新开通' : '开通';
        return <Modal title={`${syncing ? '同步到 WMS' : `${verb} WMS`} · ${rates.code}`} onClose={close}
          footer={<><button className="mz-btn" onClick={close}>取消</button>
            <button className="mz-btn mz-btn-p" disabled={dialog.busy || (!syncing && !reopening && activeDeployments.length > 1 && !dialog.deployment_id)} onClick={() => runProvision(false)}>
              {dialog.busy ? `${verb}中…` : `确认${verb}${dialog.rotate ? '并更换密钥' : ''}`}</button></>}>
          <div style={{ display: 'grid', gap: 10, fontSize: 13, lineHeight: 1.7 }}>
            {!syncing && !reopening && activeDeployments.length > 1 && <div className="mz-field"><label>开在哪套 WMS 上</label>
              <select className="mz-select" value={dialog.deployment_id} onChange={e => setDialog(d => ({ ...d, deployment_id: e.target.value }))}>
                <option value="">选一套</option>
                {activeDeployments.map(d => <option key={d.id} value={d.id}>{d.name} · {d.base_url}{d.is_default ? '（默认）' : ''}</option>)}
              </select></div>}
            <div>会发生什么：</div>
            {syncing ? <ol style={{ margin: 0, paddingLeft: 20 }}>
              <li>把名称「{rates.name}」、模式「{mode}」和启用状态发给 WMS 仓 <b className="mn">{slug}</b>；</li>
              <li>{dialog.rotate ? '单点登录密钥和推送密钥两边同时换新的（旧的立刻作废）' : '密钥不变'}；</li>
              <li>不新建任何东西，也不删任何数据。</li>
            </ol> : reopening ? <ol style={{ margin: 0, paddingLeft: 20 }}>
              <li>WMS 仓 <b className="mn">{slug}</b> 之前停用了：重新启用它，名称「{rates.name}」、模式「{mode}」一起发给 WMS{dep ? `「${dep.name}」` : ''}；</li>
              <li>用原来的 WMS 登记和原来的密钥{dialog.rotate ? '，但单点登录密钥和推送密钥两边同时换新的（旧的立刻作废）' : '（要换钥匙就勾选下面的「同时更换密钥」）'}；</li>
              <li>库位、库存、单据、账号都还在：不新建，也不删任何数据；</li>
              <li>WMS 接受之后，本系统才改；WMS 拒绝或连不上，本系统什么都不改。</li>
            </ol> : <ol style={{ margin: 0, paddingLeft: 20 }}>
              <li>在 WMS{dep ? `「${dep.name}」（${dep.base_url}）` : ''}里建仓 <b className="mn">{slug}</b>，模式「{mode}」；WMS 里已有同名的仓就更新它；</li>
              <li>第一次开通按模式预置库位（收货、存储、隔离、电池隔离 BATT-Q01、月台、拣货；「只记作业」只建最少的），已有库位就不加；</li>
              <li>单点登录密钥和推送密钥自动生成，两边一次写好，不用生成和粘贴对接码；</li>
              <li>WMS 接受之后，本系统才保存这条 WMS 登记；WMS 拒绝或连不上，本系统什么都不改；</li>
              <li>之后谁能进这个 WMS，跟着这个仓的派驻和任命走。</li>
            </ol>}
            {!syncing && manualActive.length > 0 && <div className="alert alert-og" style={{ margin: 0 }}>这个仓已经手工对接了 WMS：开通会把同一套 WMS 上的手工登记改为 HR 托管。手工对接的是另一套 WMS 时，本系统会拒绝开通，请先在「客户仓 WMS」停用它。</div>}
            {(syncing || reopening) && <label style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
              <input type="checkbox" checked={!!dialog.rotate} onChange={e => setDialog(d => ({ ...d, rotate: e.target.checked }))} /> {syncing ? '同步并更换密钥（怀疑钥匙泄露时用；只点「同步」不换钥匙）' : '同时更换密钥（怀疑钥匙泄露时用；不勾就用原来的钥匙）'}
            </label>}
            {dialog.error && <div className="alert alert-rd" style={{ margin: 0 }}>{dialog.error}</div>}
          </div>
        </Modal>;
      })()}

      {/* ── 停用 WMS ── */}
      {dialog?.kind === 'deactivate' && rates && (() => {
        const close = () => setDialog(null);
        if (dialog.step === 'result') {
          const r = dialog.result || {};
          return <Modal title={`已停用 WMS · ${rates.code}`} onClose={close} footer={<button className="mz-btn mz-btn-p" onClick={close}>好</button>}>
            <div style={{ display: 'grid', gap: 10, fontSize: 13, lineHeight: 1.7 }}>
              <div className={`alert ${r.warnings?.length ? 'alert-og' : 'alert-gn'}`} style={{ margin: 0 }}>{r.note || '已停用'}</div>
              {(r.warnings || []).map(t => <div key={t} style={{ color: 'var(--og)' }}>{t}</div>)}
            </div>
          </Modal>;
        }
        return <Modal title={`停用 WMS · ${rates.code}`} onClose={close}
          footer={<><button className="mz-btn" onClick={close}>取消</button><button className="mz-btn mz-btn-d" disabled={dialog.busy} onClick={runDeactivate}>{dialog.busy ? '停用中…' : '确认停用'}</button></>}>
          <div style={{ display: 'grid', gap: 10, fontSize: 13, lineHeight: 1.7 }}>
            <div>停用 WMS 仓 <b className="mn">{dialog.slug}</b> 之后：</div>
            <ul style={{ margin: 0, paddingLeft: 20 }}>
              <li>WMS 拒绝这个仓的登录和单点登录，后台任务跳过它；</li>
              <li>本系统这边的 WMS 登记和推送密钥一起停用；</li>
              <li>WMS 里的数据都保留，以后点「重新开通 WMS」即可恢复（同一个 WMS 仓，原来的密钥）。</li>
            </ul>
            <label style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
              <input type="checkbox" checked={!!dialog.force} onChange={e => setDialog(d => ({ ...d, force: e.target.checked }))} /> WMS 连不上也停用（只在本系统停用，WMS 那边还要有人再停一次）
            </label>
            {dialog.error && <div className="alert alert-rd" style={{ margin: 0 }}>{dialog.error}</div>}
          </div>
        </Modal>;
      })()}
    </div>
  );
}
