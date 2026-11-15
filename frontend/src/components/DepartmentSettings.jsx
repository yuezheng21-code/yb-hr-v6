import { useState } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import UserPicker from './UserPicker.jsx';
import { roleLabel } from '../i18n/uiText.js';

// Accounts that can head a department (services/departments.NOT_LEADERS: not workers, clients or suppliers)
const LEADER_ROLES = ['admin', 'hr', 'fin', 'office_admin', 'chair', 'ceo', 'operations_director', 'regional_manager', 'mgr',
  'warehouse_manager', 'wh', 'team_leader'];

/** 部门设置 (docs/组织架构与权限分级决策.md 4): the department tree with name, parent, head and co-head; old spellings on
 *  employee records are merged into a department here. Kept by 管理员 / 董事长 / CEO / 人事 (the server checks). */
export default function DepartmentSettings({ token, data, onChanged, onClose }) {
  const toast = useToast();
  const [edit, setEdit] = useState(null);          // { id?, name, parent_id, head_username, co_head_username, sort_order }
  const [merge, setMerge] = useState({});
  const [busy, setBusy] = useState(false);
  const rows = data.departments || [];
  const below = id => {                            // the department and every one below it (not a valid parent)
    const out = new Set([id]);
    let grew = true;
    while (grew) { grew = false; for (const r of rows) if (r.parent_id && out.has(r.parent_id) && !out.has(r.id)) { out.add(r.id); grew = true; } }
    return out;
  };

  const run = async (fn, ok) => {
    setBusy(true);
    try {
      const out = await fn(); toast(ok(out), 'ok');
      // 角色跟着组织架构走 (services/departments.sync_head_roles): what the head appointment did to the account's role
      for (const n of out?.role_changes || []) toast(n.changed ? `角色已同步 · ${n.user} · ${roleLabel(n.to)}`
        : n.pending ? `账号角色待确认 · ${n.user} · ${roleLabel(n.to)}`
        : `角色没有自动改 · ${n.user} · ${roleLabel(n.from)} ≠ ${roleLabel(n.to)}`, n.changed || n.pending ? 'ok' : 'err');
      setEdit(null); await onChanged();
    }
    catch (e) { toast(e.message, 'err'); }
    finally { setBusy(false); }
  };
  const save = () => {
    const body = { name: edit.name, parent_id: edit.parent_id ? Number(edit.parent_id) : null, sort_order: Number(edit.sort_order) || 0,
      head_username: edit.head_username || '', co_head_username: edit.co_head_username || '',
      ...(data.can_set_heads ? { head_role: edit.head_role || '', co_head_role: edit.co_head_role || '' } : {}) };
    run(() => api(edit.id ? `/api/v1/org/departments/${edit.id}` : '/api/v1/org/departments', { method: edit.id ? 'PUT' : 'POST', token, body }),
      out => out.employees_renamed ? `已保存，${out.employees_renamed} 名员工的部门已改为新名称` : '已保存');
  };
  const remove = row => {
    if (!window.confirm(`删除这个部门？\n${row.name}`)) return;
    run(() => api(`/api/v1/org/departments/${row.id}`, { method: 'DELETE', token }), () => '已删除');
  };
  const doMerge = item => {
    const to = rows.find(r => String(r.id) === String(merge[item.name]));
    if (!to) return;
    if (!window.confirm(`归并这个旧写法？\n${item.name} → ${to.name}\n${item.count} 名员工的部门会改成所选的部门。`)) return;
    run(() => api('/api/v1/org/departments/merge', { method: 'POST', token, body: { from: item.name, to_id: to.id } }),
      out => `已归并 ${out.employees} 名员工`);
  };
  const open = row => setEdit(row ? { id: row.id, name: row.name, parent_id: row.parent_id || '', sort_order: row.sort_order || 0,
    head_username: row.head?.username || '', co_head_username: row.co_head?.username || '',
    head_role: row.head_role || '', co_head_role: row.co_head_role || '' }
    : { name: '', parent_id: rows[0]?.id || '', sort_order: 0, head_username: '', co_head_username: '', head_role: '', co_head_role: '' });
  // the head's account role differs from the role the department expects (shown in the table)
  const off = (person, role) => person && role && person.role !== role;
  const blocked = edit?.id ? below(edit.id) : new Set();

  return (
    <div className="mz-drawer-bg" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="mz-drawer" style={{ width: 720 }}>
        <div className="mz-drawer-h">
          <div>
            <div style={{ fontSize: 15, fontWeight: 600 }}>部门设置</div>
            <div className="mz-muted" style={{ marginTop: 2 }}>员工的部门只能选这里的部门。没有负责人的部门由上级部门的负责人统筹。</div>
          </div>
          <button className="mz-link" style={{ fontSize: 18 }} onClick={onClose}>×</button>
        </div>
        <div className="mz-drawer-b">
          <div className="mz-actions" style={{ marginBottom: 10 }}>
            <button className="mz-btn mz-btn-p" disabled={busy} onClick={() => open(null)}>新建部门</button>
          </div>
          <div style={{ overflowX: 'auto', flexShrink: 0 }}><table className="mz-table" style={{ width: '100%' }}>
            <thead><tr><th>部门</th><th>部门负责人</th><th>共同负责人</th><th>在职</th><th /></tr></thead>
            <tbody>{rows.map(row => (
              <tr key={row.id}>
                <td style={{ paddingInlineStart: 8 + (row.depth || 0) * 18, whiteSpace: 'nowrap' }}><b>{row.name}</b></td>
                <td>{row.head?.name || <span className="mz-muted">—</span>}
                  {row.head_role && <div className="mz-muted">{roleLabel(row.head_role)}</div>}
                  {off(row.head, row.head_role) && <div style={{ color: 'var(--rd, #c0392b)', fontSize: 11 }}>角色不一致</div>}</td>
                <td>{row.co_head?.name || <span className="mz-muted">—</span>}
                  {row.co_head_role && <div className="mz-muted">{roleLabel(row.co_head_role)}</div>}
                  {off(row.co_head, row.co_head_role) && <div style={{ color: 'var(--rd, #c0392b)', fontSize: 11 }}>角色不一致</div>}</td>
                <td>{row.members}</td>
                <td style={{ whiteSpace: 'nowrap' }}>
                  <button className="mz-link" disabled={busy} onClick={() => open(row)}>编辑</button>{' '}
                  <button className="mz-link" disabled={busy} onClick={() => remove(row)}>删除</button>
                </td>
              </tr>
            ))}</tbody>
          </table></div>

          {edit && (
            <div className="mz-card" style={{ marginTop: 14, padding: 14 }}>
              <div className="mz-section" style={{ marginTop: 0 }}>{edit.id ? '编辑部门' : '新建部门'}</div>
              <div className="mz-field"><label>名称</label>
                <input className="mz-input" value={edit.name} maxLength={30} onChange={e => setEdit({ ...edit, name: e.target.value })} />
                {edit.id && <span className="mz-hint">改名后，这个部门里所有员工的部门会一起改成新名称。</span>}
              </div>
              <div className="mz-field"><label>上级部门</label>
                <select className="mz-select" value={edit.parent_id || ''} onChange={e => setEdit({ ...edit, parent_id: e.target.value })}>
                  <option value="">无（最上层）</option>
                  {rows.filter(r => !blocked.has(r.id)).map(r => <option key={r.id} value={r.id}>{'　'.repeat(r.depth || 0)}{r.name}</option>)}
                </select></div>
              <div className="mz-field"><label>部门负责人</label>
                <UserPicker token={token} single roles={LEADER_ROLES} value={edit.head_username ? [edit.head_username] : []} disabled={!data.can_set_heads}
                  onChange={v => setEdit({ ...edit, head_username: v[0] || '' })} placeholder="选择账号（可不填）" />
                {!data.can_set_heads && <span className="mz-hint">部门负责人只能由管理员、董事长或 CEO 指定。</span>}</div>
              <div className="mz-field"><label>共同负责人 / 副职</label>
                <UserPicker token={token} single roles={LEADER_ROLES} value={edit.co_head_username ? [edit.co_head_username] : []} disabled={!data.can_set_heads}
                  onChange={v => setEdit({ ...edit, co_head_username: v[0] || '' })} placeholder="选择账号（可不填）" /></div>
              <div className="mz-field"><label>负责人角色</label>
                <div style={{ display: 'flex', gap: 8 }}>
                  {['head_role', 'co_head_role'].map(k => (
                    <select key={k} className="mz-select" value={edit[k] || ''} disabled={!data.can_set_heads} onChange={e => setEdit({ ...edit, [k]: e.target.value })}>
                      <option value="">{k === 'head_role' ? '负责人：不设' : '共同负责人：不设'}</option>
                      {(data.head_roles || []).map(r => <option key={r} value={r}>{roleLabel(r)}</option>)}
                    </select>
                  ))}
                </div>
                <span className="mz-hint">这个部门的负责人应有的账号角色。把仓库或片区账号设为负责人时，账号会自动改成这个角色；已经是办公室角色（人事、财务等）的不改，只提示。从不自动给管理员。</span></div>
              <div className="mz-field"><label>排序</label>
                <input className="mz-input" type="number" min={0} max={9999} value={edit.sort_order}
                  onChange={e => setEdit({ ...edit, sort_order: e.target.value })} style={{ width: 100 }} />
                <span className="mz-hint">同一上级下按数字从小到大排列。</span></div>
              <div className="mz-actions" style={{ justifyContent: 'flex-end' }}>
                <button className="mz-btn" onClick={() => setEdit(null)}>取消</button>
                <button className="mz-btn mz-btn-p" disabled={busy || !edit.name.trim()} onClick={save}>保存</button>
              </div>
            </div>
          )}

          {(data.unlisted || []).length > 0 && <>
            <div className="mz-section">不在部门表里的旧写法</div>
            <span className="mz-hint">这些部门名称是部门表建立之前写在员工档案上的。归并后，这些员工的部门改成所选的部门。</span>
            <div style={{ overflowX: 'auto', flexShrink: 0 }}><table className="mz-table" style={{ width: '100%', marginTop: 8 }}>
              <tbody>{data.unlisted.map(item => (
                <tr key={item.name}>
                  <td><b>{item.name}</b></td>
                  <td>{item.count} 人</td>
                  <td>
                    <select className="mz-select" value={merge[item.name] || ''} onChange={e => setMerge({ ...merge, [item.name]: e.target.value })}>
                      <option value="">归并到…</option>
                      {rows.map(r => <option key={r.id} value={r.id}>{'　'.repeat(r.depth || 0)}{r.name}</option>)}
                    </select>
                  </td>
                  <td><button className="mz-btn mz-btn-s" disabled={busy || !merge[item.name]} onClick={() => doMerge(item)}>归并</button></td>
                </tr>
              ))}</tbody>
            </table></div>
          </>}
        </div>
      </div>
    </div>
  );
}
