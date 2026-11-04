import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Boxes, ChevronDown, ChevronRight, ListChecks, MonitorSmartphone, PanelRightOpen, RefreshCw, Settings2, Warehouse } from 'lucide-react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';
import { NAV_ITEMS } from '../router/index.jsx';
import { canSee } from '../services/navLayout.js';

/**
 * 仓库作业 (docs/HR与WMS仓库打通方案.md 4.6 / 4.7): one tree 甲方 → 片区 → 仓 within the account's site scope
 * (GET /api/v1/warehouses/tree), per warehouse the WMS mode and status light, people today, open jobs, and the doors:
 * 进入 WMS 后台 / PDA (one-time sign-on), 现场派工 (with the warehouse filter) and 总览 (GET …/{code}/overview).
 * A site shared by two customers appears under each; the last group is 「自营 / 未挂甲方」.
 */

// backend/routers/warehouses.py SITE_OPS_ROLES — everyone else gets 403 from the tree and the overview
export const OPS_ROLES = ['admin', 'operations_director', 'regional_manager', 'warehouse_manager', 'mgr', 'wh', 'team_leader'];
// backend WMS_LIGHTS: green = pulled within 10 min, yellow = stale, grey = no WMS, red = sync error
export const LIGHTS = {
  green: ['正常', 'var(--gn)'],
  yellow: ['快照过期', 'var(--og)'],
  red: ['同步出错', 'var(--rd)'],
  grey: ['没开通', 'var(--tx3)'],
};
const LIGHT_ORDER = ['red', 'yellow', 'green', 'grey'];
const FILTERS = [['all', '全部'], ['attention', '需要处理'], ['opened', '已开通'], ['closed', '没开通']];
const JOB_STATUS = { open: '待开工', in_progress: '进行中', paused: '暂停' };
const WMS_ROLE = { admin: 'WMS 管理员', worker: '作业员' };
const POLICY_READERS = ['admin', 'operations_director']; // GET /api/v1/wms/roster-name-policy and /api/v1/wms/roster-sync
export const ROSTER_OFF = '人员名单同步未开启';
const nav = key => NAV_ITEMS.find(n => n.key === key);

// "…Z" timestamps from the backend → local date and time; a bare HH:MM:SS (clock_time) stays as it is
export const when = value => {
  if (!value) return '—';
  const text = String(value);
  if (/^\d\d:\d\d/.test(text)) return text.slice(0, 5);
  const date = new Date(/[zZ]$|[+-]\d\d:?\d\d$/.test(text) ? text : text + 'Z');
  return Number.isNaN(date.getTime()) ? text : date.toLocaleString('de-DE', { dateStyle: 'short', timeStyle: 'short' });
};
const ago = value => {
  if (!value) return '从没拉过';
  const minutes = Math.round((Date.now() - new Date(value).getTime()) / 60000);
  if (!Number.isFinite(minutes)) return when(value);
  if (minutes < 1) return '刚刚';
  if (minutes < 60) return `${minutes} 分钟前`;
  if (minutes < 48 * 60) return `${Math.round(minutes / 60)} 小时前`;
  return when(value);
};

export function Light({ light, label }) {
  const [text, color] = LIGHTS[light] || LIGHTS.grey;
  return <span className="mz-tag" title={label || text}><span className="wo-light" style={{ background: color }} />{text}</span>;
}

/** Every warehouse of the tree once (a shared site sits under each of its customers). */
export function uniqueRows(groups) {
  const out = {};
  for (const g of groups || []) for (const z of g.zones) for (const r of z.warehouses) out[r.code] = r;
  return Object.values(out);
}

function matches(row, q, filter) {
  if (filter === 'attention' && !['red', 'yellow'].includes(row.wms.light)) return false;
  if (filter === 'opened' && !row.wms.opened) return false;
  if (filter === 'closed' && row.wms.opened) return false;
  if (!q) return true;
  const hay = [row.code, row.name, row.zone, row.wms_mode_label, ...(row.customers || [])].join(' ').toLowerCase();
  return hay.includes(q.toLowerCase());
}

export default function WarehouseOps({ token, user }) {
  const toast = useToast();
  const navigate = useNavigate();
  const allowed = OPS_ROLES.includes(user?.role);
  const [tree, setTree] = useState(null);
  const [err, setErr] = useState('');
  const [inactive, setInactive] = useState(false);
  const [q, setQ] = useState('');
  const [filter, setFilter] = useState('all');
  const [closed, setClosed] = useState(() => new Set());
  const [overview, setOverview] = useState(null); // the warehouse code whose 总览 is open
  const [policy, setPolicy] = useState(null);
  const [rosterSync, setRosterSync] = useState(null); // {enabled, …} for admin / operations director; null = not known

  const load = useCallback(() => {
    if (!allowed) return Promise.resolve();
    setErr('');
    return api(`/api/v1/warehouses/tree${inactive ? '?include_inactive=true' : ''}`, { token })
      .then(setTree).catch(e => setErr(e.message));
  }, [token, inactive, allowed]);
  useEffect(() => { load(); const t = setInterval(load, 60000); return () => clearInterval(t); }, [load]);
  useEffect(() => {
    if (POLICY_READERS.includes(user?.role)) api('/api/v1/wms/roster-name-policy', { token }).then(setPolicy).catch(() => setPolicy(null));
    if (POLICY_READERS.includes(user?.role)) api('/api/v1/wms/roster-sync', { token }).then(setRosterSync).catch(() => setRosterSync(null));
  }, [token, user?.role]);

  // opened at once so the popup blocker lets it through; the sign-on link is valid 60 s
  const enter = async (instanceId, target) => {
    const win = window.open('', '_blank');
    try {
      const { url } = await api(`/api/v1/wms/instances/${instanceId}/launch`, { method: 'POST', token, body: { target } });
      if (win) win.location.href = url; else window.location.href = url;
    } catch (e) { if (win) win.close(); toast(e.message, 'err'); }
  };
  const toggle = key => setClosed(prev => { const next = new Set(prev); if (next.has(key)) next.delete(key); else next.add(key); return next; });

  const rows = useMemo(() => uniqueRows(tree?.groups), [tree]);
  const shown = useMemo(() => (tree?.groups || []).map(g => ({
    ...g, zones: g.zones.map(z => ({ ...z, warehouses: z.warehouses.filter(r => matches(r, q.trim(), filter)) })).filter(z => z.warehouses.length),
  })).filter(g => g.zones.length), [tree, q, filter]);

  if (!allowed) return <div className="mz-empty">只有管理员、运营总监、区域经理、仓库经理、驻仓经理和组长可以看仓库作业</div>;
  if (err && !tree) return <div className="mz-card mz-empty">{err}</div>;
  if (!tree) return <Loading />;

  const canDelivery = canSee(user, nav('delivery_setup'));
  const canWarehouses = canSee(user, nav('warehouses'));
  const canDispatch = canSee(user, nav('site_dispatch'));
  const canAdvanced = canSee(user, nav('wms_links'));
  const customerGroups = tree.groups.filter(g => g.kind === 'customer');
  const own = tree.groups.find(g => g.kind === 'own');
  const withMode = rows.filter(r => r.wms_mode !== 'none');
  const opened = rows.filter(r => r.wms.opened);
  const waiting = withMode.filter(r => !r.wms.opened);
  const red = rows.filter(r => r.wms.light === 'red');
  const yellow = rows.filter(r => r.wms.light === 'yellow');
  const peopleToday = rows.reduce((t, r) => t + (r.people_today || 0), 0);
  const hrOpen = rows.reduce((t, r) => t + (r.open_jobs?.hr || 0), 0);
  const wmsOpen = rows.reduce((t, r) => t + (r.open_jobs?.wms || 0), 0);
  const policyLabel = policy ? (policy.options.find(o => o.code === policy.policy)?.label || policy.policy) : null;
  const rosterOff = !!rosterSync && rosterSync.enabled !== true;
  const steps = [
    { label: '甲方 × 仓库', sub: customerGroups.length ? `${customerGroups.length} 个甲方${own ? ` · ${own.totals.warehouses} 个仓未挂甲方` : ''}` : '还没有关联',
      state: customerGroups.length ? 'done' : 'cur',
      help: '在「客户合同与工作包 › ① 甲方 × 仓库」把甲方和它的仓关联起来。共用现场在每个甲方下面各出现一次；没挂甲方的仓放在最后一组「自营 / 未挂甲方」。',
      onClick: canDelivery ? () => navigate('/delivery-setup#customer-warehouse-links') : undefined },
    { label: '设 WMS 模式', sub: withMode.length ? `${withMode.length} 个仓用 WMS` : '都是「不用 WMS」',
      state: withMode.length ? 'done' : rows.length ? 'cur' : 'todo',
      help: '在「仓库」页给每个仓选模式：不用 WMS（甲方用自己的系统，我们只派人）、只记作业、作业中枢、自营仓（暂不开放）。只有「只记作业」和「作业中枢」会把 HR 建的作业下发成 WMS 任务。',
      onClick: canWarehouses ? () => navigate('/warehouses') : undefined },
    { label: '开通', n: waiting.length || undefined, sub: waiting.length ? `${waiting.length} 个仓待开通` : opened.length ? `${opened.length} 个仓已开通` : '还没有',
      state: waiting.length ? 'cur' : opened.length ? 'done' : 'todo',
      help: '管理员在「仓库」页点「开通 WMS」：WMS 里自动建仓、预置库位，两边的钥匙一次写好，不用对接码。',
      onClick: canWarehouses ? () => navigate('/warehouses') : undefined },
    { label: '人员名单自动同步', n: red.length || yellow.length || undefined,
      sub: red.length ? `${red.length} 个仓同步出错` : yellow.length ? `${yellow.length} 个仓快照过期` : rosterOff ? ROSTER_OFF : opened.length ? '都在 10 分钟内同步过' : '开通后自动',
      state: red.length ? 'bad' : yellow.length ? 'cur' : rosterOff ? (opened.length ? 'cur' : 'todo') : opened.length ? 'done' : 'todo',
      help: `开通后 WMS 每分钟从 HR 拉一次快照（派工、资质、HR 建的作业）。${rosterOff ? `${ROSTER_OFF}（默认关）：快照里没有人员名单，WMS 不预先建号、也不按名单停号，工人第一次从 HR 进入时才建号。管理员在「系统设置 › 人员名单同步」确认处理活动记录已更新、员工已告知后才能打开。` : rosterSync?.enabled ? '人员名单同步已打开：' : '管理员在「系统设置 › 人员名单同步」打开后：'}${rosterOff ? '' : `今天能在这个仓干活的人（家仓、第二仓库、当天驻场）和这个仓的组长自动建号；名单里没有了的人（驻场结束、改了家仓、离职）下一轮就停用。名单${policyLabel ? `带「${policyLabel}」` : '只带「名 + 姓的首字母」或只带工号'}，不带地址、证件、工资，客户门户看不到工人姓名。`}绿灯 = 10 分钟内拉过，黄灯 = 已过期，红灯 = 同步出错。`,
      onClick: rosterOff && user?.role === 'admin' ? () => navigate('/settings#wms-roster-sync') : undefined },
    { label: '派工', sub: hrOpen + wmsOpen ? `${hrOpen} 条 HR 作业 · ${wmsOpen} 条 WMS 作业未完成` : '没有未完成的作业',
      state: hrOpen + wmsOpen ? 'done' : rows.length ? 'cur' : 'todo',
      help: '在「现场派工」给这个仓建作业、派人。「只记作业」和「作业中枢」模式下，HR 建的作业会下发成 WMS 任务（引用 hr:作业号），PDA 上派给谁就只给谁看，标「HR 派工」。',
      onClick: canDispatch ? () => navigate('/site-dispatch') : undefined },
    { label: '现场作业', sub: `今天 ${peopleToday} 人`, state: peopleToday ? 'done' : 'todo',
      help: '工人在手机「我的作业」点「仓库扫码作业」，一键进今天所在仓的 PDA，扫码接任务、计件、拍照，不用另外的密码。' },
    { label: '回推计件', sub: opened.length ? '每 60 秒自动' : '开通后自动', state: opened.length ? 'done' : 'todo',
      help: 'WMS 每 60 秒把作业进度和计件回推给 HR：WMS 自己的作业在 HR 里建成作业；hr: 开头的任务更新原来那条 HR 作业，不会多出一条。' },
  ];
  const warnings = [...red.map(r => `${r.code}：${r.wms.sync_error || 'WMS 同步出错'}`), ...yellow.map(r => `${r.code}：WMS 快照已过期（最近一次 ${ago(r.wms.last_pull_at)}）`)];

  return (
    <div className="mz wo">
      <ProcessGuide title="仓库作业的流程" page="仓库作业" path="/warehouse-ops" token={token} steps={steps}
        facts={{ 仓: rows.length, 甲方: customerGroups.length, 共用现场: tree.shared_sites.length, 今天人数: peopleToday, 'HR 作业': hrOpen, 'WMS 作业': wmsOpen,
          绿灯: rows.filter(r => r.wms.light === 'green').length, 黄灯: yellow.length, 红灯: red.length, 没开通: rows.length - opened.length }}
        warnings={warnings} />

      <div className="mz-head">
        <div>
          <div className="mz-title">仓库作业</div>
          <div className="mz-sub" style={{ marginTop: 4 }}>
            甲方 → 片区 → 仓 · {tree.warehouse_count} 个仓{tree.shared_sites.length ? ` · ${tree.shared_sites.length} 个共用现场` : ''} · {tree.day}
            {policyLabel && <> · 名单显示名：{policyLabel}</>}
          </div>
        </div>
        <div className="mz-actions">
          {user?.role === 'admin' && <button className="mz-btn" onClick={() => navigate('/settings#wms-roster-name')}><Settings2 size={14} style={{ verticalAlign: -2 }} /> 名单显示名</button>}
          {canWarehouses && <button className="mz-btn" onClick={() => navigate('/warehouses')}><Warehouse size={14} style={{ verticalAlign: -2 }} /> 仓库</button>}
          {canAdvanced && <button className="mz-btn" title="WMS 部署、手工对接、单独授权、工单映射" onClick={() => navigate('/wms-links')}><Boxes size={14} style={{ verticalAlign: -2 }} /> 高级设置</button>}
          <button className="mz-btn" onClick={load} title="刷新"><RefreshCw size={14} style={{ verticalAlign: -2 }} /></button>
        </div>
      </div>

      {rosterOff && (
        <div className="mz-card wo-roster-off" role="status" data-hint="roster-off" style={{ borderLeft: '3px solid var(--og)', fontSize: 12, lineHeight: 1.6 }}>
          <b>{ROSTER_OFF}</b>
          <span className="mz-muted"> · WMS 不按名单预先建号，驻场结束也不会按名单停号；工人第一次从 HR 进入时才建号，HR 收回权限时停用。
            打开前要确认处理活动记录已更新、员工已告知。</span>
          {user?.role === 'admin'
            ? <button className="mz-btn mz-btn-s mz-btn-p" style={{ marginLeft: 8 }} onClick={() => navigate('/settings#wms-roster-sync')}><Settings2 size={13} style={{ verticalAlign: -2 }} /> 去系统设置打开</button>
            : <span className="mz-muted">请管理员在「系统设置 › 人员名单同步」打开。</span>}
        </div>
      )}

      <div className="wo-bar">
        <input className="mz-input" placeholder="搜仓库代码、名称、片区、甲方" value={q} onChange={e => setQ(e.target.value)} />
        <div className="mz-seg">{FILTERS.map(([k, l]) => <button key={k} className={filter === k ? 'on' : ''} onClick={() => setFilter(k)}>{l}</button>)}</div>
        <label className="mz-tag" style={{ cursor: 'pointer' }}><input type="checkbox" checked={inactive} onChange={e => setInactive(e.target.checked)} /> 含停用的仓</label>
        <span className="wo-legend">{LIGHT_ORDER.map(k => <span key={k} className="mz-tag" title={tree.legend?.[k]}><span className="wo-light" style={{ background: LIGHTS[k][1] }} />{LIGHTS[k][0]}</span>)}</span>
      </div>
      {err && <div className="mz-hint" style={{ color: 'var(--rd)' }}>{err}</div>}

      {!tree.groups.length && <div className="mz-card mz-empty">你的范围内还没有仓库。仓库经理、区域经理看的是任命范围里的仓；组长看的是自己工作包所在的仓。</div>}
      {tree.groups.length > 0 && !shown.length && <div className="mz-card mz-empty">没有符合条件的仓</div>}

      {shown.map(g => {
        const open = !closed.has(g.key);
        return (
          <section key={g.key} className={`mz-card wo-group${g.active ? '' : ' off'}`}>
            <button type="button" className="wo-gh" onClick={() => toggle(g.key)} aria-expanded={open}>
              {open ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
              <b>{g.name}</b>
              <span className="mz-muted">{g.kind === 'own' ? '没挂甲方的仓' : '甲方'}{g.active ? '' : ' · 已停用'}</span>
              <span className="mz-grow" />
              <span className="mz-tag">{g.totals.warehouses} 个仓</span>
              <span className="mz-tag">今天 {g.totals.people_today} 人</span>
              <span className="mz-tag">未完成 {g.totals.open_jobs}</span>
              {LIGHT_ORDER.filter(k => g.totals.lights[k]).map(k => (
                <span key={k} className="mz-tag" title={LIGHTS[k][0]}><span className="wo-light" style={{ background: LIGHTS[k][1] }} />{g.totals.lights[k]}</span>
              ))}
            </button>
            {open && g.zones.map(z => (
              <div key={z.label} className="wo-zone">
                <div className="wo-zh">{z.label}</div>
                {z.warehouses.map(r => <WarehouseRow key={r.code} row={r} canDispatch={canDispatch}
                  onEnter={enter} onDispatch={() => navigate(r.dispatch_path)} onOverview={() => setOverview(r.code)} />)}
              </div>
            ))}
          </section>
        );
      })}

      {overview && <OverviewDrawer code={overview} token={token} canDispatch={canDispatch} onEnter={enter}
        onDispatch={path => navigate(path)} onClose={() => setOverview(null)} />}
    </div>
  );
}

function WarehouseRow({ row, canDispatch, onEnter, onDispatch, onOverview }) {
  const r = row, inst = r.wms.opened ? r.wms.instance_id : null;
  return (
    <div className={`wo-row${r.status !== 'active' ? ' off' : ''}`} data-code={r.code}>
      <div className="wo-main">
        <div className="wo-name"><b>{r.code}</b><span>{r.name}</span></div>
        <div className="wo-tags">
          <span className="mz-tag wo-mode">{r.wms_mode_label}</span>
          <Light light={r.wms.light} label={r.wms.label} />
          {r.shared && <span className="mz-tag wo-shared" title={`这个现场同时服务：${r.customers.join('、')}`}>共用现场：{r.customers.join('、')}</span>}
          {r.status !== 'active' && <span className="mz-tag">已停用</span>}
          {r.my_wms_role && <span className="mz-muted">我在 WMS：{WMS_ROLE[r.my_wms_role] || r.my_wms_role}</span>}
        </div>
      </div>
      <div className="wo-nums">
        <span><b>{r.people_today}</b> 今天的人</span>
        <span title={`WMS 推来 ${r.open_jobs.wms} 条 · HR 建的 ${r.open_jobs.hr} 条`}><b>{r.open_jobs.total}</b> 未完成作业</span>
      </div>
      <div className="wo-acts">
        {r.can_console && <button className="mz-btn mz-btn-s" disabled={!inst} title={inst ? '用本系统账号进入 WMS 后台' : '这个仓还没开通 WMS'} onClick={() => onEnter(inst, 'console')}><Boxes size={13} /> 进入 WMS 后台</button>}
        {r.can_pda && <button className="mz-btn mz-btn-s" disabled={!inst} title={inst ? '用本系统账号进入 PDA' : '这个仓还没开通 WMS'} onClick={() => onEnter(inst, 'pda')}><MonitorSmartphone size={13} /> PDA</button>}
        {canDispatch && <button className="mz-btn mz-btn-s" onClick={onDispatch}><ListChecks size={13} /> 现场派工</button>}
        <button className="mz-btn mz-btn-s mz-btn-p" onClick={onOverview}><PanelRightOpen size={13} /> 总览</button>
      </div>
    </div>
  );
}

function OverviewDrawer({ code, token, canDispatch, onEnter, onDispatch, onClose }) {
  const [d, setD] = useState(null);
  const [err, setErr] = useState('');
  useEffect(() => {
    setD(null); setErr('');
    api(`/api/v1/warehouses/${encodeURIComponent(code)}/overview`, { token }).then(setD).catch(e => setErr(e.message));
  }, [code, token]);
  const w = d?.wms;
  const inst = w?.opened ? w.instance_id : null;
  return (
    <div className="mz-drawer-bg" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="mz-drawer wo-drawer" role="dialog" aria-label={`${code} 总览`}>
        <div className="mz-drawer-h">
          <div>
            <div style={{ fontSize: 15, fontWeight: 600 }}>{d ? `${d.warehouse.code} · ${d.warehouse.name}` : code} · 总览</div>
            {d && <div className="mz-muted" style={{ marginTop: 2 }}>{[d.warehouse.zone || '未分片区', d.warehouse.biz_line, d.warehouse.wms_mode_label, d.day].filter(Boolean).join(' · ')}</div>}
          </div>
          <button className="mz-link" style={{ fontSize: 18 }} onClick={onClose} aria-label="关闭">×</button>
        </div>
        <div className="mz-drawer-b">
          {err && <div className="mz-empty">{err}</div>}
          {!err && !d && <Loading />}
          {d && <>
            <section className="wo-sec">
              <h4>甲方</h4>
              <div>{d.customers.length ? d.customers.map(c => c.name).join('、') : '自营 / 未挂甲方'}</div>
            </section>

            <section className="wo-sec">
              <h4>WMS</h4>
              <div className="dm-kv">
                <div className="dm-row"><span>状态</span><b><Light light={w.light} label={w.label} /> <span className="mz-muted">{w.label}</span></b></div>
                <div className="dm-row"><span>模式</span><b>{w.mode_label}</b></div>
                <div className="dm-row"><span>开通方式</span><b>{!w.opened ? '没开通' : w.managed ? '自动开通 · HR 托管' : '手工对接'}{w.open_instances > 1 ? ` · ${w.open_instances} 套` : ''}</b></div>
                <div className="dm-row"><span>最近拉取快照</span><b>{w.opened ? `${ago(w.last_pull_at)}${w.last_pull_at ? `（${when(w.last_pull_at)}）` : ''}` : '—'}</b></div>
                <div className="dm-row"><span>快照版本</span><b className="mn" style={{ wordBreak: 'break-all' }}>{w.last_pull_version || '—'}</b></div>
                <div className="dm-row"><span>最近同步设置</span><b>{when(w.last_sync_at)}</b></div>
                {w.my_wms_role && <div className="dm-row"><span>我在 WMS</span><b>{WMS_ROLE[w.my_wms_role] || w.my_wms_role}</b></div>}
              </div>
              {w.sync_error && <div className="mz-hint" style={{ color: 'var(--rd)', marginTop: 6 }}>{w.sync_error}</div>}
              {w.opened && <div className="mz-hint" style={{ marginTop: 6 }}>{w.hr_jobs_sent
                ? 'HR 建的作业会下发成 WMS 任务（引用 hr:作业号）；WMS 里完成后更新的是同一条 HR 作业。'
                : '这个模式不下发 HR 建的作业；WMS 推来的作业照常进 HR。'}</div>}
            </section>

            <section className="wo-sec">
              <h4>未完成的作业 <span className="mz-muted">WMS 推来 {d.jobs.wms_open} · HR 建的 {d.jobs.hr_open}</span></h4>
              <JobList title="WMS 推来的" rows={d.jobs.wms} total={d.jobs.wms_open} />
              <JobList title="HR 建的" rows={d.jobs.hr} total={d.jobs.hr_open} />
            </section>

            <section className="wo-sec">
              <h4>人员 <span className="mz-muted">今天可上岗 {d.people.today} · 现在在场 {d.people.on_site_now}</span></h4>
              <PeopleList title="今天驻场" rows={d.people.placed_today} empty="今天没有驻场安排"
                extra={p => [p.packages?.filter(Boolean).join('、'), p.home ? '家仓也是这里' : ''].filter(Boolean).join(' · ')} />
              <PeopleList title="家仓人员" rows={d.people.home} empty="没有家仓是这里的人" extra={p => (p.secondary ? '第二仓库' : '')} />
              <PeopleList title="今天已打卡" rows={d.people.clocked_in_today} empty="今天还没有人打卡"
                extra={p => `${when(p.first_in)} 上班 · ${p.on_site ? '在场' : '已下班'}`} />
            </section>
          </>}
        </div>
        <div className="mz-drawer-f">
          {w?.my_wms_role === 'admin' && <button className="mz-btn" disabled={!inst} onClick={() => onEnter(inst, 'console')}><Boxes size={13} /> 进入 WMS 后台</button>}
          {['admin', 'worker'].includes(w?.my_wms_role) && <button className="mz-btn" disabled={!inst} onClick={() => onEnter(inst, 'pda')}><MonitorSmartphone size={13} /> PDA</button>}
          {canDispatch && d && <button className="mz-btn mz-btn-p" onClick={() => onDispatch(d.dispatch_path)}><ListChecks size={13} /> 现场派工</button>}
        </div>
      </div>
    </div>
  );
}

function JobList({ title, rows, total }) {
  return (
    <div className="dm-sub">
      <div className="mz-muted" style={{ marginBottom: 4 }}>{title}（{total}）{total > rows.length ? ` · 只显示最近 ${rows.length} 条` : ''}</div>
      {!rows.length ? <div className="mz-muted">没有</div> : <div className="wo-list">{rows.map(j => (
        <div key={j.id} className="wo-li">
          <div className="mz-grow"><b>{j.job_no}</b> {j.title}
            <div className="mz-muted">{[JOB_STATUS[j.status] || j.status, j.work_package_code, j.due_at && `截止 ${when(j.due_at)}`, `${j.people} 人`].filter(Boolean).join(' · ')}</div></div>
          {j.wms_ref && <span className="mz-tag wo-ref" title="已下发到 WMS 的引用">{j.wms_ref}</span>}
        </div>))}</div>}
    </div>
  );
}

function PeopleList({ title, rows, empty, extra }) {
  return (
    <div className="dm-sub">
      <div className="mz-muted" style={{ marginBottom: 4 }}>{title}（{rows.length}）</div>
      {!rows.length ? <div className="mz-muted">{empty}</div> : <div className="wo-list">{rows.map(p => (
        <div key={p.employee_id} className="wo-li"><span className="mn">{p.emp_no}</span><span className="mz-grow">{p.name}</span><span className="mz-muted">{extra(p)}</span></div>
      ))}</div>}
    </div>
  );
}
