import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { roleLabel } from '../i18n/uiText.js';

const STATUS = { pending: '待确认', approved: '已确认', rejected: '已驳回', superseded: '已作废' };

/** 账号角色确认 (docs/花名册主数据与出入口.md, decision B): the roster (a position) or the org chart (a head appointment)
 *  would move an account into or out of an office role — 管理员 or 董事长 confirms here; 人事 and CEO see what waits. */
export default function RoleConfirm({ token }) {
  const toast = useToast();
  const navigate = useNavigate();
  const [data, setData] = useState(null);
  const [showDone, setShowDone] = useState(false);
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => api(`/api/v1/org/role-requests?include_done=${showDone ? 1 : 0}`, { token })
    .then(setData).catch(e => { setData({ requests: [], can_confirm: false }); toast(e.message, 'err'); }), [token, showDone]);
  useEffect(() => { load(); }, [load]);

  const decide = async (row, decision) => {
    setBusy(true);
    try {
      await api(`/api/v1/org/role-requests/${row.id}/${decision}`, { method: 'POST', token });
      toast(decision === 'approve' ? '已确认，账号角色已改' : '已驳回，账号角色不变', 'ok');
    } catch (e) { toast(e.message, 'err'); }
    finally { setBusy(false); load(); }
  };

  if (data === null) return <Loading />;
  return (
    <div className="mz">
      <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'center', marginBottom: 14, flexWrap: 'wrap', gap: 10 }}>
        <div>
          <h2 style={{ margin: 0 }}>账号角色确认</h2>
          <div className="tm" style={{ marginTop: 6 }}>花名册改了职位、或组织架构图指定了负责人，账号要改成办公室角色（人事、财务、行政、董事长、CEO、运营总监）或从办公室角色改走时，由管理员或董事长在这里确认。仓库和片区之间的角色变动直接生效，不用确认。</div>
        </div>
        <label className="mz-muted"><input type="checkbox" checked={showDone} onChange={e => setShowDone(e.target.checked)} /> 显示已处理的</label>
      </div>
      {data.requests.length === 0 ? <div className="mz-empty">没有待确认的角色变更。</div> : (
        <div style={{ overflowX: 'auto' }}><table className="mz-table" style={{ width: '100%' }}>
          <thead><tr><th>账号</th><th>角色变更</th><th>原因</th><th>提出</th><th>状态</th><th /></tr></thead>
          <tbody>{data.requests.map(row => (
            <tr key={row.id}>
              <td style={{ whiteSpace: 'nowrap' }}>
                {row.employee_id ? <button className="mz-link" onClick={() => navigate(`/employees/${row.employee_id}`)}><b>{row.user}</b></button> : <b>{row.user}</b>}
                <div className="mz-muted">{row.username}</div></td>
              <td style={{ whiteSpace: 'nowrap' }}>{roleLabel(row.from_role)} → <b>{roleLabel(row.to_role)}</b></td>
              <td>{row.reason}</td>
              <td><span>{row.requested_by}</span><div className="mz-muted">{row.created_at?.slice(0, 16).replace('T', ' ')}</div></td>
              <td><span>{STATUS[row.status] || row.status}</span>{row.decided_by && <div className="mz-muted">{row.decided_by}</div>}</td>
              <td style={{ whiteSpace: 'nowrap' }}>{data.can_confirm && row.status === 'pending' && <>
                <button className="mz-btn mz-btn-s mz-btn-p" disabled={busy} onClick={() => decide(row, 'approve')}>确认</button>{' '}
                <button className="mz-btn mz-btn-s" disabled={busy} onClick={() => decide(row, 'reject')}>驳回</button></>}</td>
            </tr>
          ))}</tbody>
        </table></div>
      )}
    </div>
  );
}
