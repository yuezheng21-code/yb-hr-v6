import { useCallback, useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { roleLabel } from '../i18n/uiText.js';

const TIERS = [['office', '办公室序列'], ['region', '片区序列'], ['site', '现场序列']];

/** 职位设置 (docs/花名册主数据与出入口.md, decision A): the positions the roster picks from. Each gives an account role
 *  (set by 管理员 / 董事长 / CEO only; never 管理员) and a 组织层级. Old spellings on records are merged here. */
export default function PositionSettings({ token, onClose }) {
  const toast = useToast();
  const [data, setData] = useState(null);
  const [edit, setEdit] = useState(null);
  const [merge, setMerge] = useState({});
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => api('/api/v1/org/positions', { token }).then(setData).catch(e => toast(e.message, 'err')), [token]);
  useEffect(() => { load(); }, [load]);

  const run = async (fn, ok) => {
    setBusy(true);
    try { const out = await fn(); toast(ok(out), 'ok'); setEdit(null); await load(); }
    catch (e) { toast(e.message, 'err'); }
    finally { setBusy(false); }
  };
  const save = () => {
    const body = { name: edit.name, name_de: edit.name_de || '', tier: edit.tier, sort_order: Number(edit.sort_order) || 0, ...(data.can_set_roles ? { role: edit.role || '' } : {}) };
    run(() => api(edit.id ? `/api/v1/org/positions/${edit.id}` : '/api/v1/org/positions', { method: edit.id ? 'PUT' : 'POST', token, body }),
      out => out.employees_renamed ? `已保存，${out.employees_renamed} 名员工的职位已改为新名称` : '已保存');
  };
  const remove = row => {
    if (!window.confirm(`删除这个职位？\n${row.name}`)) return;
    run(() => api(`/api/v1/org/positions/${row.id}`, { method: 'DELETE', token }), () => '已删除');
  };
  const doMerge = item => {
    const to = data.positions.find(p => String(p.id) === String(merge[item.name]));
    if (!to) return;
    if (!window.confirm(`归并这个旧写法？\n${item.name} → ${to.name}\n${item.count} 名员工的职位会改成所选的职位。`)) return;
    run(() => api('/api/v1/org/positions/merge', { method: 'POST', token, body: { from: item.name, to_id: to.id } }), out => `已归并 ${out.employees} 名员工`);
  };

  return (
    <div className="mz-drawer-bg" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="mz-drawer" style={{ width: 720 }}>
        <div className="mz-drawer-h">
          <div>
            <div style={{ fontSize: 15, fontWeight: 600 }}>职位设置</div>
            <div className="mz-muted" style={{ marginTop: 2 }}>花名册的职位只能选这里的职位。每个职位定好账号角色和层级：管理员新建员工时按职位给账号角色，用户管理里角色和职位对不上会提示。</div>
          </div>
          <button className="mz-link" style={{ fontSize: 18 }} onClick={onClose}>×</button>
        </div>
        <div className="mz-drawer-b">
          {!data ? <div className="mz-muted">…</div> : <>
            {data.can_edit && <div className="mz-actions" style={{ marginBottom: 10 }}>
              <button className="mz-btn mz-btn-p" disabled={busy} onClick={() => setEdit({ name: '', name_de: '', tier: 'site', role: '', sort_order: 0 })}>新建职位</button>
            </div>}
            <div style={{ overflowX: 'auto', flexShrink: 0 }}><table className="mz-table" style={{ width: '100%' }}>
              <thead><tr><th>职位</th><th>德语名称</th><th>层级</th><th>账号角色</th><th>在职</th><th /></tr></thead>
              <tbody>{data.positions.map(row => (
                <tr key={row.id}>
                  <td style={{ whiteSpace: 'nowrap' }}><b>{row.name}</b></td>
                  <td data-no-i18n>{row.name_de || <span className="mz-muted">—</span>}</td>
                  <td>{TIERS.find(([t]) => t === row.tier)?.[1]}</td>
                  <td>{row.role ? roleLabel(row.role) : <span className="mz-muted">—</span>}</td>
                  <td>{row.members}</td>
                  <td style={{ whiteSpace: 'nowrap' }}>{data.can_edit && <>
                    <button className="mz-link" disabled={busy} onClick={() => setEdit({ ...row })}>编辑</button>{' '}
                    <button className="mz-link" disabled={busy} onClick={() => remove(row)}>删除</button></>}</td>
                </tr>
              ))}</tbody>
            </table></div>

            {edit && (
              <div className="mz-card" style={{ marginTop: 14, padding: 14 }}>
                <div className="mz-section" style={{ marginTop: 0 }}>{edit.id ? '编辑职位' : '新建职位'}</div>
                <div className="mz-field"><label>名称</label>
                  <input className="mz-input" value={edit.name} maxLength={30} onChange={e => setEdit({ ...edit, name: e.target.value })} />
                  {edit.id && <span className="mz-hint">改名后，花名册里这个职位的员工会一起改成新名称。</span>}</div>
                <div className="mz-field"><label>德语名称（合同、工资条上用）</label>
                  <input className="mz-input" value={edit.name_de || ''} maxLength={60} placeholder="z. B. Lagerhelfer" onChange={e => setEdit({ ...edit, name_de: e.target.value })} /></div>
                <div className="mz-field"><label>层级</label>
                  <select className="mz-select" value={edit.tier} onChange={e => setEdit({ ...edit, tier: e.target.value })}>
                    {TIERS.map(([t, label]) => <option key={t} value={t}>{label}</option>)}
                  </select></div>
                <div className="mz-field"><label>账号角色</label>
                  <select className="mz-select" value={edit.role || ''} disabled={!data.can_set_roles} onChange={e => setEdit({ ...edit, role: e.target.value })}>
                    {data.roles.map(r => <option key={r || '_'} value={r}>{r ? roleLabel(r) : '不指定（工人）'}</option>)}
                  </select>
                  <span className="mz-hint">{data.can_set_roles ? '职位从不给管理员角色。改了角色只影响以后新建的账号；已有账号在用户管理里会提示，一键改。'
                    : '职位对应的角色只能由管理员、董事长或 CEO 设定。'}</span></div>
                <div className="mz-field"><label>排序</label>
                  <input className="mz-input" type="number" min={0} max={9999} value={edit.sort_order || 0}
                    onChange={e => setEdit({ ...edit, sort_order: e.target.value })} style={{ width: 100 }} /></div>
                <div className="mz-actions" style={{ justifyContent: 'flex-end' }}>
                  <button className="mz-btn" onClick={() => setEdit(null)}>取消</button>
                  <button className="mz-btn mz-btn-p" disabled={busy || !edit.name.trim()} onClick={save}>保存</button>
                </div>
              </div>
            )}

            {(data.unlisted || []).length > 0 && <>
              <div className="mz-section">不在职位表里的旧写法</div>
              <span className="mz-hint">这些职位是职位表建立之前在花名册里手写的。归并后，这些员工的职位改成所选的职位。</span>
              <div style={{ overflowX: 'auto', flexShrink: 0 }}><table className="mz-table" style={{ width: '100%', marginTop: 8 }}>
                <tbody>{data.unlisted.map(item => (
                  <tr key={item.name}>
                    <td><b>{item.name}</b></td>
                    <td>{item.count} 人</td>
                    <td><select className="mz-select" value={merge[item.name] || ''} onChange={e => setMerge({ ...merge, [item.name]: e.target.value })}>
                      <option value="">归并到…</option>
                      {data.positions.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
                    </select></td>
                    <td><button className="mz-btn mz-btn-s" disabled={busy || !merge[item.name]} onClick={() => doMerge(item)}>归并</button></td>
                  </tr>
                ))}</tbody>
              </table></div>
            </>}
          </>}
        </div>
      </div>
    </div>
  );
}
