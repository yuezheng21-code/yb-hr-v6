import { useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';

// 0.12 待确认的人：接入时认不出的人（只有姓名、工号认不出），系统不再按姓名自动认人，只给候选人建议
// （同名、作业日有用工关系、当天在这个现场）。HR 确认只把这一条记录挂上，不建姓名别名；
// 选不在候选人里的人、或改绑，必须填理由（后端 409）。
export default function OpsCandidateQueue({ token, emps, onChanged }) {
  const showToast = useToast();
  const [data, setData] = useState(null);
  const [other, setOther] = useState({});   // log id → { employee_id, reason }

  const load = () => api('/api/v1/ops/unmatched-people', { token }).then(setData).catch(() => setData({ total: 0, items: [] }));
  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const assign = async (log, employeeId, reason) => {
    try {
      const r = await api(`/api/v1/ops/logs/${log.id}/assign-employee`, {
        method: 'POST', token, body: { employee_id: parseInt(employeeId, 10), reason: reason || null },
      });
      showToast(r.status === 'unmatched' ? `已挂上员工，作业类型仍未识别：${r.match_issue || ''}` : '已挂上这一条记录（没有建别名）');
      setOther(o => ({ ...o, [log.id]: undefined }));
      load();
      onChanged && onChanged();
    } catch (e) { showToast(e.message, 'err'); }
  };

  if (!data) return null;
  return (
    <div className="cd" style={{ padding: 14, marginBottom: 14 }}>
      <div className="fw6" style={{ marginBottom: 6 }}>待确认的人（{data.total}）</div>
      <div className="tm" style={{ fontSize: 11, lineHeight: 1.7, marginBottom: 8 }}>
        接入的作业记录认不出是谁时（只有姓名、工号写错或校验位不对），系统不会按姓名猜人。下面给出候选人：
        同名、作业日有用工关系、当天在这个现场。点「确认」只把这一条记录挂到这个人名下，不建别名，下次同名的记录还会出现在这里。
        选不在候选人里的人，要填理由。
      </div>
      {data.items.length === 0 ? <div className="tm" style={{ fontSize: 12 }}>没有待确认的记录。</div> : (
        <div className="tw"><div className="ts"><table>
          <thead><tr><th>日期</th><th>仓库</th><th>操作员 / 收到的工号</th><th>作业</th><th>数量</th><th>原因</th><th>候选人</th><th>其他员工（填理由）</th></tr></thead>
          <tbody>{data.items.map(l => {
            const o = other[l.id] || {};
            return (
              <tr key={l.id}>
                <td>{l.work_date}</td><td>{l.warehouse_code || '—'}</td>
                <td className="mn">{l.operator || '—'}{l.emp_no_raw && l.emp_no_raw !== l.operator ? <div className="tm">{l.emp_no_raw}</div> : null}</td>
                <td>{l.op_label}</td><td className="mn">{l.qty}</td>
                <td style={{ fontSize: 10, color: 'var(--rd)', maxWidth: 220 }}>{l.match_issue}</td>
                <td style={{ whiteSpace: 'nowrap' }}>
                  {l.candidates.length === 0 ? <span className="tm">无候选人</span> : l.candidates.map(c => (
                    <button key={c.employee_id} className="b bga xs" style={{ marginRight: 4 }} onClick={() => assign(l, c.employee_id)}>
                      确认是 {c.emp_no} {c.name}
                    </button>
                  ))}
                </td>
                <td style={{ whiteSpace: 'nowrap' }}>
                  <select className="fsl" style={{ width: 150 }} value={o.employee_id || ''}
                    onChange={e => setOther({ ...other, [l.id]: { ...o, employee_id: e.target.value } })}>
                    <option value="">选择员工</option>
                    {(emps || []).map(e => <option key={e.id} value={e.id}>{e.emp_no} {e.name}</option>)}
                  </select>
                  <input className="fi" style={{ width: 120, marginLeft: 4 }} placeholder="理由（必填）" value={o.reason || ''}
                    onChange={e => setOther({ ...other, [l.id]: { ...o, reason: e.target.value } })} />
                  <button className="b bgh xs" style={{ marginLeft: 4 }} disabled={!o.employee_id || !(o.reason || '').trim()}
                    onClick={() => assign(l, o.employee_id, o.reason)}>挂上</button>
                </td>
              </tr>
            );
          })}</tbody>
        </table></div></div>
      )}
    </div>
  );
}

// 0.12 工号写法清单（只读）：employees.emp_no 和规范化写法不一样的号。人事逐条只改写法、不换号；
// 清单清空以后，由运维执行命令加 CHECK 约束（大写、不含空白），系统不会自动加。
export function EmpNoSpellingList({ token }) {
  const showToast = useToast();
  const [data, setData] = useState(null);
  const load = () => api('/api/v1/employees/emp-no-spelling', { token }).then(setData).catch(() => setData(null));
  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const fix = async (item) => {
    if (!window.confirm(`把工号 ${item.emp_no} 的写法改成 ${item.normalized}？（同一个号，只改写法。客户仓 WMS 里这个人的账号要按新写法核对）`)) return;
    try {
      await api(`/api/v1/employees/${item.employee_id}/emp-no-spelling`, { method: 'POST', token });
      showToast('已改成规范写法'); load();
    } catch (e) { showToast(e.message, 'err'); }
  };
  if (!data) return null;
  const ck = data.check_constraint || {};
  return (
    <div className="cd" style={{ padding: 14, marginBottom: 14 }}>
      <div className="fw6" style={{ marginBottom: 6 }}>工号写法清单（{data.count}）</div>
      <div className="tm" style={{ fontSize: 11, lineHeight: 1.7, marginBottom: 8 }}>
        员工档案里写法不规范的工号（小写、全角、带空格或别的横线）。接入时已经按规范写法认人；这里只改写法、不换号。
        清单清空以后，由运维执行 <code>{ck.command}</code> 加约束（大写、不含空白），之后再存不规范的写法会被拒绝。
        约束：{ck.installed ? '已加上' : (ck.can_add ? '可以加了' : '清单清空后才能加')}
      </div>
      {data.items.length > 0 && (
        <div className="tw"><div className="ts"><table>
          <thead><tr><th>现在的写法</th><th>规范写法</th><th>姓名</th><th>状态</th><th>处理</th></tr></thead>
          <tbody>{data.items.map(i => (
            <tr key={i.employee_id}>
              <td className="mn">{JSON.stringify(i.emp_no)}</td><td className="mn">{i.normalized}</td><td>{i.name}</td><td>{i.status}</td>
              <td>{i.conflict_employee_ids.length
                ? <span style={{ fontSize: 11, color: 'var(--rd)' }}>{i.action}</span>
                : <button className="b bgh xs" onClick={() => fix(i)}>改成 {i.normalized}</button>}</td>
            </tr>
          ))}</tbody>
        </table></div></div>
      )}
    </div>
  );
}
