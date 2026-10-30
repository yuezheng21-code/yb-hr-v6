import { useEffect, useState } from 'react';
import { Boxes, MonitorSmartphone, Store, Settings2, Users } from 'lucide-react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Modal } from '../components/Modal.jsx';

// The three WMS entrances: back office, handheld, client portal.
const TARGETS = { console: ['后台', Boxes], pda: ['PDA', MonitorSmartphone], oms: ['客户门户', Store] };
const ROLE_LABEL = { admin: 'WMS 管理员', worker: '作业员', client: '客户', none: '禁止进入' };
const EMPTY = { name: '', warehouse_code: '', base_url: 'https://', tenant_slug: '', secret: '', active: true, notes: '' };

/** 客户仓 WMS: every client-warehouse WMS this person may enter, one click in with the HR account (no second password). */
export default function WmsLinks({ token, user }) {
  const toast = useToast();
  const isAdmin = user?.role === 'admin';
  const [list, setList] = useState(null);
  const [form, setForm] = useState(null);
  const [people, setPeople] = useState(null);

  const load = () => api('/api/v1/wms/instances', { token }).then(setList).catch(e => toast(e.message, 'err'));
  useEffect(() => { load(); }, [token]); // eslint-disable-line react-hooks/exhaustive-deps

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

  return (
    <div className="mz app-center wl">
      <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'center', marginBottom: 16, flexWrap: 'wrap', gap: 10 }}>
        <div>
          <h2 style={{ margin: 0 }}>客户仓 WMS</h2>
          <div className="tm" style={{ marginTop: 6 }}>用本系统账号一键进入各客户仓的 WMS，不用第二套密码。离职或调岗后，进入权限自动收回。</div>
        </div>
        {isAdmin && <button className="mz-btn mz-btn-primary" onClick={() => setForm({ ...EMPTY })}>+ 接入 WMS</button>}
      </div>

      {!list.length && <div className="mz-card tm">{isAdmin ? '还没有接入任何 WMS。点「接入 WMS」填写地址和单点登录密钥。' : '你目前没有可进入的客户仓 WMS。'}</div>}

      <div className="wl-grid">
        {list.map(inst => (
          <section key={inst.id} className={`wl-card${inst.active ? '' : ' off'}`}>
            <div className="wl-h">
              <div><b>{inst.name}</b><span className="tm">{inst.warehouse_code || '全部仓库'}{inst.my_role ? ` · ${ROLE_LABEL[inst.my_role]}` : ''}{inst.active ? '' : ' · 已停用'}</span></div>
              {isAdmin && <div className="wl-tools">
                <button className="mz-btn mz-btn-s" title="谁能进入" onClick={() => openPeople(inst)}><Users size={14} /></button>
                <button className="mz-btn mz-btn-s" title="设置" onClick={() => setForm({ ...EMPTY, ...inst, warehouse_code: inst.warehouse_code || '', notes: inst.notes || '', secret: '' })}><Settings2 size={14} /></button>
              </div>}
            </div>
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

      {form && <Modal title={form.id ? `设置 · ${form.name}` : '接入客户仓 WMS'} onClose={() => setForm(null)}
        footer={<><button className="mz-btn" onClick={() => setForm(null)}>取消</button><button className="mz-btn mz-btn-primary" onClick={save}>保存</button></>}>
        <div style={{ display: 'grid', gap: 12 }}>
          {f('name', '名称（例：客户 A · Essen）')}
          {f('base_url', 'WMS 地址')}
          {f('tenant_slug', '租户代码（WMS 里的仓库代码）')}
          {f('warehouse_code', '对应的本系统仓库代码（空 = 不限仓库）')}
          {f('secret', form.id ? '单点登录密钥（留空 = 不修改）' : '单点登录密钥（与 WMS 的 WMS_SSO_SECRET 相同，至少 32 位）', { type: 'password', autoComplete: 'new-password' })}
          {f('notes', '备注')}
          <label className="ab" style={{ gap: 8, alignItems: 'center' }}>
            <input type="checkbox" checked={form.active} onChange={e => setForm(v => ({ ...v, active: e.target.checked }))} /> 启用
          </label>
          <div className="mz-hint">默认规则：管理员、仓库经理、运营总监、区域经理 → WMS 管理员；组长、工人 → 作业员（只限该仓库）。客户账号需要在「谁能进入」里单独开通并填写客户代码。</div>
        </div>
      </Modal>}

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
