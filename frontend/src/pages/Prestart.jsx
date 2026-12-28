import { useCallback, useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import { OnboardingPanel } from './HRManagement.jsx';
import HandInFor from '../components/HandInFor.jsx';

/** 入职材料 (F-47): how far the person's documents are — counts only (the papers themselves are HR's). */
function Documents({ info, onHandIn }) {
  if (!info) return <span className="mz-muted">—</span>;
  if (info.status === 'complete') return <span className="mz-tag" style={{ color: 'var(--ok, #2e7d32)' }}>已齐</span>;
  if (info.status === 'cancelled') return <span className="mz-muted">已取消</span>;
  return <span className="mz-tag" style={{ color: info.overdue_days > 0 ? 'var(--rd, #c0392b)' : 'var(--tx2)' }}>
    <span>{`已核对 ${info.done}/${info.required}`}</span>{info.waiting > 0 && <> · <span>{`等核对 ${info.waiting} 项`}</span></>}{info.overdue_days > 0 && <> · <span>{`已过期 ${info.overdue_days} 天`}</span></>}
    {info.can_hand_in && <button type="button" className="mz-btn mz-btn-s" style={{ marginInlineStart: 8 }} onClick={onHandIn}>代交</button>}</span>;
}

/** 岗前准备 (owner, 2026-11-18): before a worker's first shift, 人事专员 or 驻仓经理 make sure the onboarding papers, trainings
 *  and PPE are done in the system. A new own site worker cannot clock in before (services/prestart). */
export default function Prestart({ token }) {
  const toast = useToast();
  const [data, setData] = useState(null);
  const [all, setAll] = useState(false);
  const [person, setPerson] = useState(null);
  const [handIn, setHandIn] = useState(null);       // 入职材料: handed in for this person
  const load = useCallback(() => api(`/api/v1/hr/prestart?include_started=${all ? 1 : 0}`, { token })
    .then(setData).catch(e => { setData({ items: [], open: 0, gate_enabled: true }); toast(e.message, 'err'); }), [token, all]);
  useEffect(() => { load(); }, [load]);
  if (data === null) return <Loading />;
  return (
    <div className="mz">
      <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'center', marginBottom: 14, flexWrap: 'wrap', gap: 10 }}>
        <div>
          <h2 style={{ margin: 0 }}>岗前准备</h2>
          <div className="tm" style={{ marginTop: 6 }}>工人第一次上班前，人事专员或驻仓经理要在系统里办完：签好的劳动合同、入职任务、培训记录（职业安全、现场 SOP、工时记录）、安全用品发放并由本人签收。没办完的新工人不能上班打卡。</div>
          <div className="mz-hint" style={{ marginTop: 6 }}>即时申报和证件告知没登记的，不管哪个岗位，第一次上班都打不了卡。即时申报由人事办；证件告知本人签收后，人事或驻仓经理都能登记：点「办理」，在「入职任务」里选「已完成」。</div>
          <div className="mz-hint" style={{ marginTop: 6 }}>入职材料本人没交的，可以点「代交」替他录入和拍照。</div>
          {!data.gate_enabled && <div className="mz-hint" style={{ color: 'var(--rd, #c0392b)', marginTop: 6 }}>上班打卡检查已在系统设置里关闭：没办完的新工人现在也能打卡。</div>}
          {data.statutory_gate_enabled === false && <div className="mz-hint" style={{ color: 'var(--rd, #c0392b)', marginTop: 6 }}>入职法定手续的打卡检查已在系统设置里关闭：没登记即时申报或证件告知的新员工现在也能打卡。</div>}
        </div>
        <label className="mz-muted"><input type="checkbox" checked={all} onChange={e => setAll(e.target.checked)} /> 也看已经上岗的人</label>
      </div>
      {data.items.length === 0 ? <div className="mz-empty">{all ? '没有人。' : '没有等待上岗的新工人。'}</div> : (
        <div style={{ overflowX: 'auto' }}><table className="mz-table" style={{ width: '100%' }}>
          <thead><tr><th>工人</th><th>仓库</th><th>职位</th><th>入职</th><th>入职材料</th><th>状态</th><th>还缺</th><th /></tr></thead>
          <tbody>{data.items.map(row => (
            <tr key={row.employee_id}>
              <td style={{ whiteSpace: 'nowrap' }}><b>{row.name}</b><div className="mz-muted">{row.emp_no}</div></td>
              <td>{row.warehouse || '—'}</td>
              <td>{row.position || '—'}</td>
              <td style={{ whiteSpace: 'nowrap' }}>{row.join_date || '—'}</td>
              <td style={{ whiteSpace: 'nowrap' }}><Documents info={row.documents} onHandIn={() => setHandIn({ id: row.employee_id, name: row.name })} /></td>
              <td style={{ whiteSpace: 'nowrap' }}>{row.ready ? <span className="mz-tag" style={{ color: 'var(--ok, #2e7d32)' }}>可以上岗</span>
                : <span className="mz-tag" style={{ color: 'var(--rd, #c0392b)' }}>{row.started ? '已上岗，有缺项' : '不能上岗'}</span>}</td>
              <td style={{ minWidth: 220 }}>{row.blockers.length ? <ul style={{ margin: 0, paddingInlineStart: 16 }}>{row.blockers.map(b => <li key={b}>{b}</li>)}</ul> : '—'}</td>
              <td><button className="mz-btn mz-btn-s" onClick={() => setPerson({ id: row.employee_id, name: row.name, warehouse: row.warehouse })}>办理</button></td>
            </tr>
          ))}</tbody>
        </table></div>
      )}
      {handIn && <HandInFor employee={handIn} token={token} toast={toast} onClose={() => { setHandIn(null); load(); }} />}
      {person && <Modal title={`岗前准备 · ${person.name}`} onClose={() => { setPerson(null); load(); }}>
        <OnboardingPanel employee={person} token={token} toast={toast} />
      </Modal>}
    </div>
  );
}
