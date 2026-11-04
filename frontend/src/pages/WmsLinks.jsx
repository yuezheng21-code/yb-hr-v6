import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Boxes, Link2, MonitorSmartphone, PlugZap, Server, Store, Settings2, Trash2, Users, Warehouse, Workflow } from 'lucide-react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Modal } from '../components/Modal.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';
import WmsOrderMappings from '../components/WmsOrderMappings.jsx';

// The three WMS entrances: back office, handheld, client portal.
const TARGETS = { console: ['后台', Boxes], pda: ['PDA', MonitorSmartphone], oms: ['客户门户', Store] };
const ROLE_LABEL = { admin: 'WMS 管理员', worker: '作业员', client: '客户', none: '禁止进入' };
const EMPTY = { name: '', warehouse_code: '', base_url: 'https://', tenant_slug: '', secret: '', active: true, notes: '' };
// WMS 部署: one WMS service HR may open warehouses on (platform API, contract P1). The platform key is write-only.
const EMPTY_DEP = { name: '', base_url: 'https://', platform_key: '', active: true, is_default: false, notes: '' };
// where the instance came from: 开通 on the 仓库 page (HR 托管) or registered and paired by hand
export const sourceLabel = inst => (inst.managed ? '自动开通 · HR 托管' : '手工对接');
// 测试连接 as the backend stores it (last_check_result「通过：…」/「失败：…」): the verdict and the reason on their own
export const checkVerdict = text => {
  const value = String(text || '');
  const ok = value.startsWith('通过'), bad = value.startsWith('失败');
  return { ok, bad, label: ok ? '通过' : bad ? '失败' : '', reason: value.replace(/^(通过|失败)[：:]\s*/, '') };
};
// the deployment address, as the backend compares it (strip, trailing slashes off) and the rule it applies first
const normUrl = url => String(url || '').trim().replace(/\/+$/, '');
const httpsOk = url => /^https:\/\/[^\s/]+/.test(url) || /^http:\/\/localhost(:\d+)?(\/|$)/.test(url);
const URL_HINT = 'WMS 地址须为 https://…，而且不能直接写内网、本机或链路本地的 IP（如 10.x、192.168.x、127.x、169.254.x）：请填那套 WMS 的域名';
// timestamps from the backend are naive UTC
const when = value => {
  if (!value) return '—';
  const text = String(value);
  const date = new Date(/[zZ]$|[+-]\d\d:?\d\d$/.test(text) ? text : text + 'Z');
  return Number.isNaN(date.getTime()) ? text : date.toLocaleString('de-DE', { dateStyle: 'short', timeStyle: 'short' });
};

/** 客户仓 WMS: every client-warehouse WMS this person may enter, one click in with the HR account (no second password). */
export default function WmsLinks({ token, user }) {
  const toast = useToast();
  const navigate = useNavigate();
  const isAdmin = user?.role === 'admin';
  const canMap = isAdmin || user?.role === 'operations_director'; // 工单映射 editors (backend MAPPING_ROLES)
  const [mapFor, setMapFor] = useState(null); // the instance whose 工单映射 is open
  const [list, setList] = useState(null);
  const [form, setForm] = useState(null);
  const [people, setPeople] = useState(null);
  const [pair, setPair] = useState(null); // { inst, data } after 生成对接码 — shown once
  const [deps, setDeps] = useState(null);       // WMS 部署 (admin)
  const [depForm, setDepForm] = useState(null);
  const [testing, setTesting] = useState(null); // the deployment id whose connection test runs
  // editing a deployment: a changed address needs the platform key typed again
  const depOrig = depForm?.id ? (deps || []).find(d => d.id === depForm.id) : null;
  const depMoved = !!depOrig && normUrl(depForm.base_url) !== normUrl(depOrig.base_url);

  const genPair = async inst => {
    if (inst.managed) { toast('这个 WMS 由 HR 托管，不用对接码：请在「仓库」页点「同步到 WMS」', 'err'); return; }
    if (!inst.warehouse_code) { toast('请先点「设置」填写该 WMS 对应的本系统仓库代码，再生成对接码', 'err'); return; }
    if (!window.confirm(`给「${inst.name}」生成新的对接码？\n生成新码会让旧的密钥失效，WMS 那边要重新粘贴。`)) return;
    try {
      const data = await api(`/api/v1/wms/instances/${inst.id}/pairing-code`, { method: 'POST', token });
      setPair({ inst, data });
    } catch (e) { toast(e.message, 'err'); }
  };
  const copyPair = async () => {
    try { await navigator.clipboard.writeText(pair.data.code); toast('已复制，去 WMS 粘贴', 'ok'); }
    catch { toast('浏览器不允许自动复制：请在框里全选后按 Ctrl+C', 'err'); }
  };

  const load = () => api('/api/v1/wms/instances', { token }).then(setList).catch(e => toast(e.message, 'err'));
  const loadDeps = () => (isAdmin ? api('/api/v1/wms/deployments', { token }).then(setDeps).catch(e => toast(e.message, 'err')) : Promise.resolve());
  useEffect(() => { load(); loadDeps(); }, [token]); // eslint-disable-line react-hooks/exhaustive-deps

  const saveDep = async () => {
    const key = (depForm.platform_key || '').trim();
    if (!httpsOk(normUrl(depForm.base_url))) { toast(URL_HINT, 'err'); return; }
    if (!depForm.id && key.length < 32) { toast('请填写平台密钥（和那套 WMS 的环境变量 WMS_PLATFORM_KEY 相同，至少 32 位）', 'err'); return; }
    // the stored key goes with every call to the new address: whoever moves it must know the key (backend: 400, same text)
    if (depMoved && !key) { toast('改了 WMS 地址请重新填写平台密钥', 'err'); return; }
    if (key && key.length < 32) { toast('平台密钥至少 32 位', 'err'); return; }
    const body = { name: depForm.name, base_url: depForm.base_url, platform_key: key || null, active: depForm.active,
      is_default: depForm.is_default, notes: depForm.notes || null };
    try {
      await api(depForm.id ? `/api/v1/wms/deployments/${depForm.id}` : '/api/v1/wms/deployments', { method: depForm.id ? 'PUT' : 'POST', token, body });
      toast(depForm.id ? '已保存' : '已登记。点「测试连接」确认地址和平台密钥', 'ok'); setDepForm(null); loadDeps(); load();
    } catch (e) { toast(e.message, 'err'); }
  };
  const testDep = async dep => {
    setTesting(dep.id);
    try {
      const r = await api(`/api/v1/wms/deployments/${dep.id}/test`, { method: 'POST', token });
      toast(`${r.ok ? '通过' : '失败'}：${r.message}`, r.ok ? 'ok' : 'err');
    } catch (e) { toast(e.message, 'err'); }
    finally { setTesting(null); loadDeps(); }
  };
  const deleteDep = async dep => {
    if (!window.confirm(`删除 WMS 部署「${dep.name}」？\n只删本系统里的这条登记，不动那套 WMS。`)) return;
    try { await api(`/api/v1/wms/deployments/${dep.id}`, { method: 'DELETE', token }); toast('已删除', 'ok'); loadDeps(); }
    catch (e) { toast(e.message, 'err'); }
  };

  const enter = async (inst, target) => {
    const win = window.open('', '_blank'); // opened now so the popup blocker lets it through
    try {
      const { url } = await api(`/api/v1/wms/instances/${inst.id}/launch`, { method: 'POST', token, body: { target } });
      if (win) win.location.href = url; else window.location.href = url;
    } catch (e) { if (win) win.close(); toast(e.message, 'err'); }
  };

  const save = async () => {
    const body = { ...form, warehouse_code: form.warehouse_code || null, secret: form.secret || null, notes: form.notes || null };
    try {
      await api(form.id ? `/api/v1/wms/instances/${form.id}` : '/api/v1/wms/instances', { method: form.id ? 'PUT' : 'POST', token, body });
      toast('已保存', 'ok'); setForm(null); load();
    } catch (e) { toast(e.message, 'err'); }
  };

  const openPeople = inst => api(`/api/v1/wms/instances/${inst.id}/users`, { token })
    .then(rows => setPeople({ inst, rows })).catch(e => toast(e.message, 'err'));
  const setAccess = async (row, role) => {
    let client_code = null;
    if (role === 'client') {
      client_code = window.prompt('该客户在 WMS 里的客户代码', row.client_code || '');
      if (!client_code) return;
    }
    try {
      await api(`/api/v1/wms/instances/${people.inst.id}/users/${row.user_id}`, { method: 'PUT', token, body: { role: role || null, client_code } });
      openPeople(people.inst);
    } catch (e) { toast(e.message, 'err'); }
  };

  if (!list) return <div className="tm">加载中…</div>;
  const f = (key, label, extra = {}) => (
    <div className="mz-field"><label>{label}</label>
      <input className="mz-input" value={form[key] ?? ''} onChange={e => setForm(v => ({ ...v, [key]: e.target.value }))} {...extra} /></div>);
  const df = (key, label, extra = {}) => (
    <div className="mz-field"><label>{label}</label>
      <input className="mz-input" value={depForm[key] ?? ''} onChange={e => setDepForm(v => ({ ...v, [key]: e.target.value }))} {...extra} /></div>);

  // the flow block (admin): register a WMS service once, then every warehouse is opened from the 仓库 page
  const depList = deps || [];
  const managedCount = list.filter(i => i.managed).length;
  const checkedOk = depList.some(d => String(d.last_check_result || '').startsWith('通过'));
  const checkedBad = depList.length > 0 && !checkedOk && depList.some(d => String(d.last_check_result || '').startsWith('失败'));
  const noWarehouse = list.filter(i => i.no_warehouse);
  const steps = [
    { label: '登记 WMS 部署', sub: depList.length ? `${depList.length} 套` : '还没有', state: depList.length ? 'done' : 'cur',
      help: '每套 WMS 服务登记一次：地址 + 平台密钥（和那套 WMS 的环境变量 WMS_PLATFORM_KEY 相同）。密钥加密保存，界面上只显示末 4 位。',
      onClick: () => setDepForm({ ...EMPTY_DEP }) },
    { label: '测试连接', sub: checkedOk ? '通过' : checkedBad ? '失败' : '还没测', state: checkedOk ? 'done' : checkedBad ? 'bad' : depList.length ? 'cur' : 'todo',
      help: '点部署上的「测试连接」：能连上、那套 WMS 的平台接口已开启（设了 WMS_PLATFORM_KEY）、平台密钥正确，三样都对才算通过；失败会写明是哪一样。' },
    { label: '在仓库页开通', sub: managedCount ? `${managedCount} 个仓 HR 托管` : '还没有', state: managedCount ? 'done' : checkedOk ? 'cur' : 'todo',
      help: '在「仓库」页选仓、设好 WMS 模式，点「开通 WMS」：WMS 里自动建仓、预置库位、两边的钥匙一次写好，不用对接码。', onClick: () => navigate('/warehouses') },
    { label: '谁能进入', state: noWarehouse.length ? 'bad' : managedCount ? 'done' : 'todo', sub: noWarehouse.length ? `${noWarehouse.length} 个没对应仓库` : '跟着仓库走',
      help: '默认跟着仓库走：今天能在这个仓上岗的工人、这个仓工作包的组长、任命范围包含这个仓的经理。个别人在卡片的「谁能进入」里单独调整。没对应仓库的 WMS 只有管理员和单独授权的人能进。' },
    { label: '一键进入', state: 'todo', help: '用本系统账号点卡片上的「后台 / PDA / 客户门户」进入，不用第二套密码。' },
  ];
  const instForm = form && list.find(i => i.id === form.id);
  const lockedForm = !!instForm?.managed; // HR 托管: warehouse, address, slug and secret follow the warehouse

  return (
    <div className="mz app-center wl">
      {isAdmin && <ProcessGuide title="客户仓 WMS 的流程" page="客户仓 WMS" path="/wms-links" token={token} steps={steps}
        facts={{ WMS部署: depList.length, HR托管: managedCount, 手工对接: list.length - managedCount }}
        warnings={noWarehouse.map(i => `${i.name}：${i.warning || '没有对应的本系统仓库'}`)} />}
      <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'center', marginBottom: 16, flexWrap: 'wrap', gap: 10 }}>
        <div>
          <h2 style={{ margin: 0 }}>客户仓 WMS</h2>
          <div className="tm" style={{ marginTop: 6 }}>用本系统账号一键进入各客户仓的 WMS，不用第二套密码。离职或调岗后，进入权限自动收回。</div>
        </div>
        {isAdmin && <div className="ab" style={{ gap: 8, flexWrap: 'wrap' }}>
          <button className="mz-btn mz-btn-p" onClick={() => navigate('/warehouses')}><Warehouse size={14} style={{ verticalAlign: -2 }} /> 新仓去「仓库」页开通</button>
          <button className="mz-btn" title="老的手工对接方式：填地址和单点登录密钥，再用对接码连上" onClick={() => setForm({ ...EMPTY })}>+ 手工对接 WMS</button>
        </div>}
      </div>

      {isAdmin && <section className="mz-card" style={{ marginBottom: 16 }}>
        <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap', marginBottom: 10 }}>
          <div>
            <b><Server size={14} style={{ verticalAlign: -2 }} /> WMS 部署</b>
            <div className="tm" style={{ marginTop: 4 }}>本系统能在哪几套 WMS 上开仓。平台密钥只写不读：保存后只显示末 4 位。</div>
          </div>
          <button className="mz-btn" onClick={() => setDepForm({ ...EMPTY_DEP })}>+ 登记 WMS 部署</button>
        </div>
        {deps && !deps.length && <div className="tm">还没有登记 WMS 部署。服务器上设了 WMS_PLATFORM_URL 和 WMS_PLATFORM_KEY 时，会自动登记一套默认的。</div>}
        {depList.length > 0 && <div style={{ overflowX: 'auto' }}><table className="ws-t" style={{ width: '100%' }}>
          <thead><tr><th>名称</th><th>地址</th><th>平台密钥</th><th>HR 开通的仓</th><th>最近测试</th><th>操作</th></tr></thead>
          <tbody>{depList.map(d => (
            <tr key={d.id} style={{ opacity: d.active ? 1 : .55 }}>
              <td><b>{d.name}</b>{d.is_default ? <span className="tm"> · 默认</span> : ''}{d.active ? '' : <span className="tm"> · 已停用</span>}{d.notes ? <div className="tm">{d.notes}</div> : null}</td>
              <td style={{ wordBreak: 'break-all' }}>{d.base_url}</td>
              <td className="mn">{d.key_hint ? `…${d.key_hint}` : '—'}</td>
              <td>{d.instances}</td>
              <td style={{ maxWidth: 280, width: 280, minWidth: 160, boxSizing: 'border-box', whiteSpace: 'normal', overflowWrap: 'anywhere' }}>{d.last_check_at ? (() => {
                const v = checkVerdict(d.last_check_result);
                return <>
                  {v.label && <span className="mz-tag" style={{ color: v.ok ? 'var(--gn)' : 'var(--rd)', fontWeight: 600 }}>{v.label}</span>}
                  {v.reason && <div style={{ color: v.ok ? 'var(--tx2)' : 'var(--rd)', fontSize: 12, lineHeight: 1.5, marginTop: 4 }}>{v.reason}</div>}
                  <div className="tm">{when(d.last_check_at)}</div>
                </>;
              })() : <span className="tm">还没测</span>}</td>
              <td style={{ whiteSpace: 'nowrap' }}>
                <button className="mz-btn mz-btn-s" disabled={testing === d.id} onClick={() => testDep(d)}><PlugZap size={14} /> {testing === d.id ? '测试中…' : '测试连接'}</button>{' '}
                <button className="mz-btn mz-btn-s" title="设置" onClick={() => setDepForm({ ...EMPTY_DEP, ...d, notes: d.notes || '', platform_key: '' })}><Settings2 size={14} /></button>{' '}
                <button className="mz-btn mz-btn-s mz-btn-d" title={d.instances ? '这套 WMS 上还有 HR 开通的仓：不能删除，只能停用' : '删除这条登记'} disabled={d.instances > 0} onClick={() => deleteDep(d)}><Trash2 size={14} /></button>
              </td>
            </tr>))}</tbody>
        </table></div>}
      </section>}

      {!list.length && <div className="mz-card tm">{isAdmin ? '还没有任何 WMS。新仓请在「仓库」页点「开通 WMS」；老的单独部署可以点「手工对接 WMS」。' : '你目前没有可进入的客户仓 WMS。'}</div>}

      <div className="wl-grid">
        {list.map(inst => (
          <section key={inst.id} className={`wl-card${inst.active ? '' : ' off'}`}>
            <div className="wl-h">
              <div><b>{inst.name}</b><span className="tm">{inst.warehouse_code || '没有对应仓库'}{inst.my_role ? ` · ${ROLE_LABEL[inst.my_role]}` : ''}{inst.active ? '' : ' · 已停用'}</span>
                <div style={{ marginTop: 6 }}><span className="mz-tag">{sourceLabel(inst)}</span></div></div>
              {canMap && !isAdmin && <div className="wl-tools">
                <button className="mz-btn mz-btn-s" title="工单映射：仓库方单据 → 工作包（下发给这个 WMS）" onClick={() => setMapFor(inst)}><Workflow size={14} /> 工单映射</button>
              </div>}
              {isAdmin && <div className="wl-tools">
                <button className="mz-btn mz-btn-s" title="工单映射：仓库方单据 → 工作包（下发给这个 WMS）" onClick={() => setMapFor(inst)}><Workflow size={14} /> 工单映射</button>
                {inst.managed
                  ? <button className="mz-btn mz-btn-s" title="HR 托管：在「仓库」页同步、停用或更换密钥" onClick={() => navigate('/warehouses')}><Warehouse size={14} /> 仓库页</button>
                  : <button className="mz-btn mz-btn-s" title="生成对接码：让这个 WMS 一键连上本系统" onClick={() => genPair(inst)}><Link2 size={14} /> 生成对接码</button>}
                <button className="mz-btn mz-btn-s" title="谁能进入" onClick={() => openPeople(inst)}><Users size={14} /></button>
                <button className="mz-btn mz-btn-s" title="设置" onClick={() => setForm({ ...EMPTY, ...inst, warehouse_code: inst.warehouse_code || '', notes: inst.notes || '', secret: '' })}><Settings2 size={14} /></button>
              </div>}
            </div>
            {isAdmin && inst.warning && <div className="mz-hint" style={{ color: 'var(--og)', marginBottom: 10 }}>{inst.warning}</div>}
            {isAdmin && inst.managed && <div className="mz-hint" style={{ marginBottom: 10 }}>最近同步 {when(inst.last_sync_at)}{inst.last_sync_error ? <span style={{ color: 'var(--rd)' }}> · {inst.last_sync_error}</span> : ''}</div>}
            <div className="wl-doors">
              {Object.entries(TARGETS).map(([key, [label, Icon]]) => {
                const allowed = inst.active && inst.targets.includes(key);
                return (
                  <button key={key} className="ac-tile" disabled={!allowed} onClick={() => enter(inst, key)}>
                    <span className="ac-icon"><Icon size={24} strokeWidth={1.6} /></span>
                    <span className="ac-label">{label}</span>
                  </button>
                );
              })}
            </div>
          </section>
        ))}
      </div>

      {form && <Modal title={form.id ? `设置 · ${form.name}` : '手工对接客户仓 WMS'} onClose={() => setForm(null)}
        footer={<><button className="mz-btn" onClick={() => setForm(null)}>取消</button><button className="mz-btn mz-btn-p" onClick={save}>保存</button></>}>
        <div style={{ display: 'grid', gap: 12 }}>
          {lockedForm && <div className="mz-hint" style={{ color: 'var(--og)' }}>这个 WMS 是在「仓库」页自动开通的（HR 托管）：仓库、地址、WMS 仓代码和密钥跟着仓库走，这里只能改名称、备注和停用。要同步、换钥匙或重新开通，请去「仓库」页。</div>}
          {!form.id && <div className="mz-hint">新仓请在「仓库」页点「开通 WMS」，不用填密钥和对接码。这里只给老的单独部署用。</div>}
          {f('name', '名称（例：客户 A · Essen）')}
          {f('base_url', 'WMS 地址', { disabled: lockedForm })}
          {f('tenant_slug', '租户代码（WMS 里的仓库代码）', { disabled: lockedForm })}
          {f('warehouse_code', '对应的本系统仓库代码（空 = 只有管理员和单独授权的人能进）', { disabled: lockedForm })}
          {!lockedForm && f('secret', form.id ? '单点登录密钥（留空 = 不修改）' : '单点登录密钥（与 WMS 的 WMS_SSO_SECRET 相同，至少 32 位）', { type: 'password', autoComplete: 'new-password' })}
          {f('notes', '备注')}
          <label className="ab" style={{ gap: 8, alignItems: 'center' }}>
            <input type="checkbox" checked={form.active} disabled={lockedForm && !instForm?.active} onChange={e => setForm(v => ({ ...v, active: e.target.checked }))} /> 启用
            {lockedForm && !instForm?.active && <span className="tm">（停用后请在「仓库」页点「开通 WMS」重新开通）</span>}
          </label>
          <div className="mz-hint">默认规则：管理员、仓库经理、运营总监、区域经理 → WMS 管理员（任命范围包含这个仓）；组长 → 作业员（自己工作包所在的仓）；工人 → 作业员（今天能在这个仓上岗：家仓、第二仓库或当天有效的驻场）。客户账号需要在「谁能进入」里单独开通并填写客户代码。</div>
        </div>
      </Modal>}

      {depForm && <Modal title={depForm.id ? `WMS 部署 · ${depForm.name}` : '登记 WMS 部署'} onClose={() => setDepForm(null)}
        footer={<><button className="mz-btn" onClick={() => setDepForm(null)}>取消</button><button className="mz-btn mz-btn-p" onClick={saveDep}>保存</button></>}>
        <div style={{ display: 'grid', gap: 12 }}>
          {df('name', '名称（例：共享 WMS · 法兰克福）')}
          {df('base_url', 'WMS 地址（https:// 加那套 WMS 的域名；本机测试可用 http://localhost）')}
          {df('platform_key', depMoved ? '平台密钥（改了地址，必须重新填写：和那套 WMS 的 WMS_PLATFORM_KEY 相同，至少 32 位）'
            : depForm.id ? `平台密钥（留空 = 不修改${depForm.key_hint ? `，现在的末 4 位 …${depForm.key_hint}` : ''}）` : '平台密钥（和那套 WMS 的环境变量 WMS_PLATFORM_KEY 相同，至少 32 位）',
            { type: 'password', autoComplete: 'new-password' })}
          {depMoved && !(depForm.platform_key || '').trim() && <div className="mz-hint" style={{ color: 'var(--rd)', marginTop: -6 }}>改了 WMS 地址：请重新填写平台密钥，否则不能保存（原来的地址是 {depOrig.base_url}）。</div>}
          {df('notes', '备注')}
          <label className="ab" style={{ gap: 8, alignItems: 'center' }}>
            <input type="checkbox" checked={!!depForm.is_default} onChange={e => setDepForm(v => ({ ...v, is_default: e.target.checked }))} /> 默认（开通新仓时用这一套）
          </label>
          <label className="ab" style={{ gap: 8, alignItems: 'center' }}>
            <input type="checkbox" checked={!!depForm.active} onChange={e => setDepForm(v => ({ ...v, active: e.target.checked }))} /> 启用（停用后不能再在上面开通新仓，已开的照常用）
          </label>
          <div className="mz-hint">平台密钥加密保存，任何页面和接口都不会再显示原文，只显示末 4 位。改地址时要重新填平台密钥；改了之后，这套 WMS 上 HR 开通的仓会跟着用新地址登录。地址不能直接写内网、本机或链路本地的 IP，请填域名。</div>
        </div>
      </Modal>}

      {pair && <Modal title={`对接码 · ${pair.inst.name}`} onClose={() => setPair(null)}
        footer={<><button className="mz-btn" onClick={() => setPair(null)}>关闭</button><button className="mz-btn mz-btn-p" onClick={copyPair}>复制</button></>}>
        <div style={{ display: 'grid', gap: 12 }}>
          <div className="mz-hint">这串码里有：本系统地址 <b>{pair.data.hr_url}</b>、仓库 <b>{pair.data.warehouse_code}</b>、一把新的推送密钥和一把新的单点登录密钥。<b>只显示这一次</b>，关掉就看不到了。</div>
          <div className="mz-field"><label>对接码（点「复制」，或在框里全选后 Ctrl+C）</label>
            <textarea className="mz-input" readOnly rows={6} value={pair.data.code} onFocus={e => e.target.select()} style={{ fontFamily: 'monospace', fontSize: 12, wordBreak: 'break-all' }} /></div>
          <ol style={{ margin: 0, paddingLeft: 20, lineHeight: 1.8 }}>
            <li>打开该 WMS → 系统设置 → <b>对接 HR 系统</b></li>
            <li>把对接码粘贴进去，点「<b>连接</b>」（WMS 会立刻试连一次，成功会显示「已连接」）</li>
            <li>回到这里点「<b>谁能进入</b>」确认哪些人可以进这个 WMS</li>
          </ol>
          <div className="mz-hint" style={{ color: 'var(--warn)' }}>注意：生成新码会让旧的密钥失效（WMS 那边要重新粘贴）。</div>
        </div>
      </Modal>}

      {mapFor && <WmsOrderMappings inst={mapFor} token={token} onClose={() => setMapFor(null)} />}

      {people && <Modal wide title={`谁能进入 · ${people.inst.name}`} onClose={() => setPeople(null)}>
        <table className="ws-t" style={{ width: '100%' }}>
          <thead><tr><th>姓名</th><th>本系统角色</th><th>WMS 权限</th><th>调整</th></tr></thead>
          <tbody>{people.rows.map(r => (
            <tr key={r.user_id}>
              <td>{r.name || r.username}</td><td>{r.hr_role}</td>
              <td>{r.wms_role ? ROLE_LABEL[r.wms_role] : <span className="tm">无</span>}{r.client_code ? ` · ${r.client_code}` : ''}{r.override ? <span className="tm"> （手动）</span> : ''}</td>
              <td><select className="mz-select" value={r.override || ''} onChange={e => setAccess(r, e.target.value)}>
                <option value="">按角色默认</option>
                {Object.entries(ROLE_LABEL).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
              </select></td>
            </tr>))}</tbody>
        </table>
        {!people.rows.length && <div className="tm">没有人</div>}
      </Modal>}
    </div>
  );
}
