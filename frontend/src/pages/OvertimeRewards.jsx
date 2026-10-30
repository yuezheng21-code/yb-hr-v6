import { useCallback, useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { Loading } from '../components/Spinner.jsx';
import { useToast } from '../context/ToastContext.jsx';

const H = '/api/v1/hr';
const currentPeriod = () => new Date().toISOString().slice(0, 7);
const actorName = (user) => user?.display_name || user?.username || '';
const SETTLEMENT_LABELS = { zeitkonto: '计入 Zeitkonto', points: '奖励积分' };

export default function OvertimeRewards({ token, user }) {
  const [period, setPeriod] = useState(currentPeriod());
  const [rows, setRows] = useState([]);
  const [forms, setForms] = useState({});
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const toast = useToast();
  const canConfigure = ['admin', 'hr'].includes(user?.role);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const data = await api(H + '/overtime-rewards?period=' + encodeURIComponent(period), { token });
      setRows(data);
      setForms(Object.fromEntries(data.map(row => [row.employee_id, {
        contracted_hours: row.contracted_hours ?? row.default_contracted_hours ?? '',
        settlement: row.settlement ?? row.default_settlement ?? 'zeitkonto',
        conversion_base: row.conversion_base ?? row.default_conversion_base ?? '',
        notes: row.rule_notes ?? '',
      }])));
    } catch (e) {
      setRows([]);
      toast(e.message, 'err');
    } finally {
      setLoading(false);
    }
  }, [token, period]);

  useEffect(() => { load(); }, [load]);

  const updateForm = (id, key, value) => setForms(prev => ({ ...prev, [id]: { ...prev[id], [key]: value } }));
  const saveRule = async (row) => {
    const f = forms[row.employee_id] || {};
    const points = f.settlement === 'points';
    if (f.contracted_hours === '' || (points && f.conversion_base === '')) {
      toast(points ? '请填写该员工本月合同工时和积分转化系数' : '请填写该员工本月合同工时', 'err');
      return;
    }
    setBusy(true);
    try {
      await api(H + '/overtime-reward-rules', { method: 'PUT', token, body: {
        employee_id: row.employee_id, period,
        contracted_hours: Number(f.contracted_hours),
        settlement: f.settlement,
        conversion_base: points ? Number(f.conversion_base) : null,
        notes: f.notes || null,
      }});
      toast('本月规则已保存', 'ok');
      await load();
    } catch (e) { toast(e.message, 'err'); }
    finally { setBusy(false); }
  };

  const calculate = async () => {
    setBusy(true);
    try {
      const result = await api(H + '/overtime-rewards/calculate?period=' + encodeURIComponent(period), { method: 'POST', token });
      toast('已生成 ' + result.calculated + ' 条待审批积分记录', 'ok');
      await load();
    } catch (e) { toast(e.message, 'err'); }
    finally { setBusy(false); }
  };

  const decide = async (row, status) => {
    const reason = status === 'rejected' ? window.prompt('请填写驳回原因') : null;
    if (status === 'rejected' && !reason?.trim()) return;
    setBusy(true);
    try {
      await api(H + '/overtime-rewards/' + row.employee_id + '/' + period + '/decision', {
        method: 'POST', token, body: { status, reason },
      });
      toast(status === 'approved' ? '积分已确认并进入奖励账户，对应工时已从 Zeitkonto 扣出' : '积分计算已驳回', 'ok');
      await load();
    } catch (e) { toast(e.message, 'err'); }
    finally { setBusy(false); }
  };

  const pendingPoints = rows.filter(row => row.status === 'pending').reduce((sum, row) => sum + Number(row.reward_points || 0), 0);
  const approvedPoints = rows.filter(row => row.status === 'approved').reduce((sum, row) => sum + Number(row.reward_points || 0), 0);
  const lifetimePoints = rows.reduce((sum, row) => sum + Number(row.lifetime_reward_points || 0), 0);
  const actor = actorName(user);

  return (
    <div className="mz">
      <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'center', marginBottom: 14, flexWrap: 'wrap' }}>
        <div>
          <h2 style={{ margin: 0 }}>奖励积分</h2>
          <div className="tm" style={{ marginTop: 6 }}>超出合同月工时的已批准工时（合同外工时）由员工每月二选一：计入 Zeitkonto 累计，或按积分转化系数换成奖励积分。选积分的，积分批准时这部分工时自动从 Zeitkonto 扣出，同一小时不会重复计算。积分是公司内部奖励，不计入工资。</div>
        </div>
        <div className="ab">
          <input type="month" value={period} onChange={e => setPeriod(e.target.value)} />
          <button className="mz-btn mz-btn-s" onClick={load}>刷新</button>
          {canConfigure && <button className="mz-btn mz-btn-primary mz-btn-s" disabled={busy} onClick={calculate}>按已批准工时计算</button>}
        </div>
      </div>

      <div className="mz-grid" style={{ gridTemplateColumns: 'repeat(auto-fit,minmax(180px,1fr))', marginBottom: 14 }}>
        <div className="mz-card" style={{ padding: 14 }}><div className="tm">待审批积分</div><div className="pt">{pendingPoints.toLocaleString()}</div></div>
        <div className="mz-card" style={{ padding: 14 }}><div className="tm">已确认积分（本月）</div><div className="pt">{approvedPoints.toLocaleString()}</div></div>
        <div className="mz-card" style={{ padding: 14 }}><div className="tm">奖励账户累计积分</div><div className="pt">{lifetimePoints.toLocaleString()}</div></div>
        <div className="mz-card" style={{ padding: 14 }}><div className="tm">计算口径</div><div style={{ marginTop: 5, fontSize: 13 }}>合同外工时 = max(0, 已批准工时 − 合同月工时)；选奖励积分：积分 = 合同外工时 × 积分转化系数，并从 Zeitkonto 扣出同等工时；选 Zeitkonto：不发积分</div></div>
      </div>

      <section className="mz-card" style={{ padding: 14 }}>
        {loading ? <Loading /> : (
          <div className="tw"><div className="ts"><table>
            <thead><tr><th>员工 / 仓库</th><th>合同月工时</th><th>结算方式</th><th>积分转化系数<br /><span className="tm">积分/小时</span></th><th>已批准工时</th><th>合同外工时</th><th>本月积分</th><th>累计积分</th><th>状态</th><th>操作</th></tr></thead>
            <tbody>{rows.map(row => {
              const f = forms[row.employee_id] || {};
              const frozen = row.status === 'approved';
              const canDecision = row.status === 'pending' && canConfigure && row.calculated_by !== actor;
              return <tr key={row.employee_id}>
                <td><strong>{row.emp_no}</strong><br />{row.employee_name}<br /><span className="tm">{row.warehouse || '—'}</span></td>
                <td>{canConfigure && !frozen
                  ? <input type="number" min="0" max="400" step="0.01" value={f.contracted_hours} onChange={e => updateForm(row.employee_id, 'contracted_hours', e.target.value)} style={{ width: 100 }} />
                  : row.contracted_hours ?? '未设置'}</td>
                <td>{canConfigure && !frozen
                  ? <select value={f.settlement} onChange={e => updateForm(row.employee_id, 'settlement', e.target.value)}>
                      <option value="zeitkonto">计入 Zeitkonto</option>
                      <option value="points">换成奖励积分</option>
                    </select>
                  : SETTLEMENT_LABELS[row.settlement] || '未设置'}</td>
                <td>{canConfigure && !frozen
                  ? (f.settlement === 'points'
                    ? <input type="number" min="0" max="1000" step="0.01" value={f.conversion_base} onChange={e => updateForm(row.employee_id, 'conversion_base', e.target.value)} style={{ width: 90 }} />
                    : <span className="tm">—</span>)
                  : row.conversion_base ?? '—'}</td>
                <td>{Number(row.actual_hours || 0).toFixed(2)}h</td>
                <td>{row.overtime_hours == null ? '—' : Number(row.overtime_hours).toFixed(2) + 'h'}</td>
                <td><strong>{row.reward_points == null ? '—' : Number(row.reward_points).toLocaleString()}</strong></td>
                <td>{Number(row.lifetime_reward_points || 0).toLocaleString()}</td>
                <td>{({ not_configured: '待设置', configured: '待计算', pending: '待审批', approved: '已确认', rejected: '已驳回', stale: '规则变更待重算', zeitkonto: '计入 Zeitkonto' })[row.status] || row.status}</td>
                <td style={{ whiteSpace: 'nowrap' }}>
                  {canConfigure && !frozen && <button className="mz-btn mz-btn-s" disabled={busy} onClick={() => saveRule(row)}>保存规则</button>}
                  {canDecision && <button className="mz-btn mz-btn-s mz-btn-primary" disabled={busy} onClick={() => decide(row, 'approved')}>批准</button>}
                  {canDecision && <button className="mz-btn mz-btn-s" disabled={busy} onClick={() => decide(row, 'rejected')}>驳回</button>}
                </td>
              </tr>;
            })}</tbody>
          </table></div></div>
        )}
      </section>
    </div>
  );
}
