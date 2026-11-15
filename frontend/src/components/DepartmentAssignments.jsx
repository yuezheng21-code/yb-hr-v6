import { useCallback, useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { roleLabel } from '../i18n/uiText.js';
import UserPicker from './UserPicker.jsx';

// The department functions an appointment can give (services/acting.ACTING_ROLES)
const FUNCTIONS = ['hr', 'fin', 'office_admin', 'mgr'];
const INTERNAL = ['admin', 'hr', 'fin', 'office_admin', 'chair', 'ceo', 'operations_director', 'regional_manager', 'mgr',
  'warehouse_manager', 'wh', 'team_leader', 'worker'];
const iso = d => d.toISOString().slice(0, 10);

/** 部门兼任 (docs/组织架构与权限分级决策.md 5): appoint someone to also work for a department in one function for a
 *  period; they switch to it in the sidebar. Appointed by 管理员 / 董事长 / CEO or the department's head; 人事 + 财务
 *  on one person only by 管理员 / 董事长 / CEO, with a reason. */
export default function DepartmentAssignments({ token, departments, canAppoint, onChanged, onClose }) {
  const toast = useToast();
  const [rows, setRows] = useState(null);
  const [showEnded, setShowEnded] = useState(false);
  const [busy, setBusy] = useState(false);
  const today = new Date();
  const [form, setForm] = useState(null);
  const appointable = departments.filter(d => canAppoint.includes(d.id));

  const load = useCallback(() => api(`/api/v1/org/assignments?include_ended=${showEnded ? 1 : 0}`, { token })
    .then(setRows).catch(e => { setRows([]); toast(e.message, 'err'); }), [token, showEnded]);
  useEffect(() => { load(); }, [load]);

  const run = async (fn, ok) => {
    setBusy(true);
    try { await fn(); toast(ok, 'ok'); setForm(null); await load(); await onChanged(); }
    catch (e) { toast(e.message, 'err'); }
    finally { setBusy(false); }
  };
  const create = () => run(() => api('/api/v1/org/assignments', { method: 'POST', token, body: form }), '已任命');
  const end = row => {
    const reason = window.prompt('结束这项兼任？可以写一句原因（可不填）：', '');
    if (reason === null) return;
    run(() => api(`/api/v1/org/assignments/${row.id}/end`, { method: 'POST', token, body: { reason } }), '已结束');
  };
  const start = () => setForm({ username: '', department_id: appointable[0]?.id || '', role: 'hr', start_date: iso(today),
    end_date: iso(new Date(today.getTime() + 89 * 864e5)), reason: '' });

  return (
    <div className="mz-drawer-bg" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="mz-drawer" style={{ width: 860 }}>
        <div className="mz-drawer-h">
          <div>
            <div style={{ fontSize: 15, fontWeight: 600 }}>部门兼任</div>
            <div className="mz-muted" style={{ marginTop: 2 }}>兼任的人在左下角切换身份；切换后，系统完全按兼任的职能判断权限，随时可以切回主身份。最长 365 天，到期可以续。</div>
          </div>
          <button className="mz-link" style={{ fontSize: 18 }} onClick={onClose}>×</button>
        </div>
        <div className="mz-drawer-b">
          <div className="mz-actions" style={{ marginBottom: 10, justifyContent: 'space-between' }}>
            {appointable.length > 0 ? <button className="mz-btn mz-btn-p" disabled={busy} onClick={start}>任命兼任</button> : <span />}
            <label className="mz-muted"><input type="checkbox" checked={showEnded} onChange={e => setShowEnded(e.target.checked)} /> 显示已结束的</label>
          </div>

          {form && (
            <div className="mz-card" style={{ marginBottom: 14, padding: 14 }}>
              <div className="mz-section" style={{ marginTop: 0 }}>任命兼任</div>
              <div className="mz-field"><label>兼任人</label>
                <UserPicker token={token} single roles={INTERNAL} value={form.username ? [form.username] : []}
                  onChange={v => setForm({ ...form, username: v[0] || '' })} placeholder="选择账号" /></div>
              <div className="mz-field"><label>兼任的部门</label>
                <select className="mz-select" value={form.department_id} onChange={e => setForm({ ...form, department_id: Number(e.target.value) })}>
                  {appointable.map(d => <option key={d.id} value={d.id}>{'　'.repeat(d.depth || 0)}{d.name}</option>)}
                </select></div>
              <div className="mz-field"><label>职能</label>
                <select className="mz-select" value={form.role} onChange={e => setForm({ ...form, role: e.target.value })}>
                  {FUNCTIONS.map(r => <option key={r} value={r}>{roleLabel(r)}</option>)}
                </select>
                <span className="mz-hint">人事和财务落在同一个人身上是不相容职能：只有管理员、董事长或 CEO 可以任命，要写明理由。</span></div>
              <div className="mz-field"><label>从</label>
                <input className="mz-input" type="date" value={form.start_date} min={iso(today)} onChange={e => setForm({ ...form, start_date: e.target.value })} /></div>
              <div className="mz-field"><label>到</label>
                <input className="mz-input" type="date" value={form.end_date} min={form.start_date} onChange={e => setForm({ ...form, end_date: e.target.value })} /></div>
              <div className="mz-field"><label>理由</label>
                <textarea className="mz-input" rows={2} maxLength={300} value={form.reason} onChange={e => setForm({ ...form, reason: e.target.value })}
                  placeholder="为什么要兼任、做哪些事" /></div>
              <div className="mz-actions" style={{ justifyContent: 'flex-end' }}>
                <button className="mz-btn" onClick={() => setForm(null)}>取消</button>
                <button className="mz-btn mz-btn-p" disabled={busy || !form.username || !form.reason.trim()} onClick={create}>任命</button>
              </div>
            </div>
          )}

          {rows === null ? <div className="mz-muted">…</div> : rows.length === 0 ? <div className="mz-empty">没有兼任。</div> : (
            <div style={{ overflowX: 'auto', flexShrink: 0 }}><table className="mz-table" style={{ width: '100%' }}>
              <thead><tr><th>兼任人</th><th>部门</th><th>职能</th><th>起止日期</th><th>理由</th><th /></tr></thead>
              <tbody>{rows.map(row => (
                <tr key={row.id}>
                  <td style={{ whiteSpace: 'nowrap' }}><b>{row.display_name}</b><div className="mz-muted">{roleLabel(row.primary_role)}</div></td>
                  <td style={{ whiteSpace: 'nowrap' }}>{row.department}</td>
                  <td>{roleLabel(row.role)}{row.incompatible && <div><span className="mz-tag" style={{ color: "var(--bad, #c0392b)" }}>不相容职能</span></div>}</td>
                  <td style={{ whiteSpace: 'nowrap' }}>{row.start_date} – {row.end_date}
                    {row.ended_at && <div className="mz-muted">已结束 {row.ended_at.slice(0, 10)}</div>}</td>
                  <td style={{ minWidth: 200 }}>{row.reason}<div className="mz-muted"><span>任命人</span> · {row.created_by}</div></td>
                  <td>{!row.ended_at && <button className="mz-link" disabled={busy} onClick={() => end(row)}>结束兼任</button>}</td>
                </tr>
              ))}</tbody>
            </table></div>
          )}
        </div>
      </div>
    </div>
  );
}
