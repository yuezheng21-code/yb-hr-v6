import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';

const A = '/api/v1/ops/gaps';
const de = d => (d ? new Date(d).toLocaleDateString('de-DE') : '—');
const iso = d => d.toISOString().slice(0, 10);
const REPORT_ROLES = ['admin', 'hr', 'mgr', 'fin', 'wh', 'operations_director', 'regional_manager', 'warehouse_manager', 'team_leader', 'ceo', 'chair'];
const LIST_ROLES = ['admin', 'hr', 'fin', 'mgr', 'operations_director', 'ceo', 'chair'];

/** 零计件与待归属（实施总计划 0.14）：关闭时没有计件的 WMS 作业、未匹配的 WMS 动作（只读），没挂工作包的记录逐条人工归属。 */
export default function RecordGaps({ token, user }) {
  const toast = useToast();
  const navigate = useNavigate();
  const role = user?.role;
  const today = new Date();
  const [from, setFrom] = useState(iso(new Date(today.getTime() - 30 * 86400000)));
  const [to, setTo] = useState(iso(today));
  const [jobs, setJobs] = useState(null);
  const [unmatched, setUnmatched] = useState(null);
  const [unassigned, setUnassigned] = useState(null);
  const [assign, setAssign] = useState(null);

  const q = `date_from=${from}&date_to=${to}`;
  const load = useCallback(() => {
    if (REPORT_ROLES.includes(role)) {
      api(`${A}/zero-piece-jobs?${q}`, { token }).then(setJobs).catch(e => { setJobs({ rows: [] }); toast(e.message, 'err'); });
    }
    if (REPORT_ROLES.includes(role) && role !== 'team_leader') {
      api(`${A}/unmatched-wms?${q}`, { token }).then(setUnmatched).catch(e => { setUnmatched({ rows: [] }); toast(e.message, 'err'); });
    }
    if (LIST_ROLES.includes(role)) {
      api(`${A}/unassigned?${q}`, { token }).then(setUnassigned).catch(e => { setUnassigned({ rows: [] }); toast(e.message, 'err'); });
    }
  }, [token, role, q]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(load, [load]);

  const steps = [
    { label: 'WMS 推作业和动作', sub: 'HR 接入', state: 'done',
      help: 'WMS 把作业任务推到「现场派工」，把作业动作推到「作业记录」。HR 关闭 WMS 任务时不再写计件（件数应该来自 WMS 的动作）。' },
    { label: '零计件的 WMS 作业', sub: jobs ? `${jobs.rows.length} 个任务` : '', state: jobs?.rows.length ? 'bad' : 'done',
      help: '任务关了，但 HR 里找不到这个任务的任何计件记录（拣货、打包在 WMS 里还不写作业事件）。过渡期由 Vorarbeiter 按波次在「作业记录」补录件数（作业单号填任务号，写明原因，留审计），直到计划 3.1 上线。',
      onClick: () => navigate('/operations') },
    { label: '未匹配的 WMS 动作', sub: unmatched ? `${unmatched.records || 0} 条` : '', state: unmatched?.rows.length ? 'cur' : 'done',
      help: 'WMS 推来、HR 认不出人或作业类型的记录，不计工资、不进账单。认不出人：在「作业记录 › 操作员映射」映射后重新匹配；认不出作业类型：检查作业类型和映射。' },
    { label: '待归属的记录', sub: unassigned ? `${unassigned.count} 条` : (LIST_ROLES.includes(role) ? '' : '只有 HR / 财务能看'),
      state: unassigned?.count ? 'bad' : unassigned ? 'done' : 'todo',
      help: '没挂工作包的工时、柜记录、作业记录，账单不再自动算到甲方在这个仓唯一的工作包上，也就不进账单草稿。在这里逐条归到正确的工作包：只能选作业日生效、记录上的人当天派驻在上面的工作包（派遣和承揽不混用）。' },
    { label: '重新生成账单草稿', sub: '财务 › 账单', state: 'todo',
      help: '归属后核验生成新版本，公司一侧（派遣还有甲方）要重新确认；下一次生成草稿按工作包价格计。',
      onClick: () => navigate('/finance') },
  ];

  return (
    <div className="mz">
      <div className="mz-head">
        <div><div className="mz-title">零计件与待归属</div>
          <div className="mz-sub">关闭时没有计件的 WMS 作业、HR 接入里未匹配的 WMS 动作，以及账单不再自动挂工作包、要人工归属的记录</div></div>
        <div className="ab" style={{ gap: 8 }}>
          <input className="mz-input" type="date" value={from} onChange={e => setFrom(e.target.value)} />
          <input className="mz-input" type="date" value={to} onChange={e => setTo(e.target.value)} />
        </div>
      </div>
      <ProcessGuide title="零计件与待归属的流程" page="零计件与待归属" path="/record-gaps" token={token} steps={steps}
        facts={{ 零计件任务: jobs?.rows.length ?? '—', 未匹配动作: unmatched?.records ?? '—', 待归属记录: unassigned?.count ?? '—' }} />

      {LIST_ROLES.includes(role) && (
        <div className="mz-card" style={{ marginTop: 14 }}>
          <b>待归属的记录（没挂工作包，未计入账单）</b>
          <p className="mz-muted" style={{ margin: '6px 0 10px' }}>{unassigned?.hint}</p>
          {!unassigned ? <Loading /> : !unassigned.rows.length ? <div className="mz-empty">没有待归属的记录</div> : (
            <div className="mz-scroll"><table className="ws-t" style={{ width: '100%' }}>
              <thead><tr><th>类型</th><th>记录</th><th>日期</th><th>仓库</th><th>人</th><th>数量</th><th>可选工作包</th><th /></tr></thead>
              <tbody>{unassigned.rows.map(r => (
                <tr key={`${r.kind}-${r.id}`}>
                  <td>{r.kind_label}</td>
                  <td>{r.ref}{r.op_code ? <span className="mz-muted"> {r.op_code}</span> : null}</td>
                  <td>{de(r.work_date)}</td>
                  <td>{r.warehouse_code}</td>
                  <td className="mz-muted">{r.people.join('、') || '—'}</td>
                  <td>{r.amount}</td>
                  <td className="mz-muted">{r.candidates.map(c => `${c.package_no}（${c.model_label || c.delivery_model}${c.placed ? '' : '，没派驻'}）`).join('、')}</td>
                  <td>{r.via_job
                    ? <button className="mz-btn mz-btn-s" onClick={() => navigate('/site-dispatch')}>去现场派工更正</button>
                    : unassigned.can_assign && <button className="mz-btn mz-btn-s mz-btn-p" onClick={() => setAssign(r)}>归属</button>}</td>
                </tr>
              ))}</tbody>
            </table></div>
          )}
        </div>
      )}

      {jobs && (
        <div className="mz-card" style={{ marginTop: 14 }}>
          <b>关闭时没有计件记录的 WMS 作业</b>
          <p className="mz-muted" style={{ margin: '6px 0 10px' }}>{jobs.hint}</p>
          {!jobs.rows.length ? <div className="mz-empty">这段时间没有零计件的 WMS 作业</div> : (
            <div className="mz-scroll"><table className="ws-t" style={{ width: '100%' }}>
              <thead><tr><th>任务</th><th>作业</th><th>仓库</th><th>工作包</th><th>参考号</th><th style={{ textAlign: 'right' }}>WMS 完成量</th><th>日期</th><th>人员</th></tr></thead>
              <tbody>{jobs.rows.map(r => (
                <tr key={r.job_id}>
                  <td>{r.job_no} <span className="mz-muted">{r.title}</span></td>
                  <td>{r.op_label || '—'}</td>
                  <td>{r.warehouse_code}</td>
                  <td>{r.package_no || '—'}</td>
                  <td className="mz-muted">{r.reference_no || '—'}</td>
                  <td style={{ textAlign: 'right' }}>{r.done_qty} {r.unit}</td>
                  <td>{de(r.started_on)}{r.finished_on !== r.started_on ? ` – ${de(r.finished_on)}` : ''}</td>
                  <td className="mz-muted">{(r.people || []).join('、') || `${r.crew} 人`}</td>
                </tr>
              ))}</tbody>
            </table></div>
          )}
        </div>
      )}

      {unmatched && (
        <div className="mz-card" style={{ marginTop: 14 }}>
          <b>HR 接入里未匹配的 WMS 动作</b>
          <p className="mz-muted" style={{ margin: '6px 0 10px' }}>{unmatched.hint}</p>
          {!unmatched.rows.length ? <div className="mz-empty">这段时间没有未匹配的 WMS 动作</div> : (
            <div className="mz-scroll"><table className="ws-t" style={{ width: '100%' }}>
              <thead><tr><th>仓库</th><th>WMS 动作</th><th>原因</th><th style={{ textAlign: 'right' }}>条数</th><th style={{ textAlign: 'right' }}>数量</th><th>日期</th></tr></thead>
              <tbody>{unmatched.rows.map(r => (
                <tr key={`${r.warehouse_code}-${r.action}-${r.reason}-${r.issue}`}>
                  <td>{r.warehouse_code}</td>
                  <td>{r.action}</td>
                  <td>{r.reason_label}<div className="mz-muted">{r.issue}</div></td>
                  <td style={{ textAlign: 'right' }}>{r.records}</td>
                  <td style={{ textAlign: 'right' }}>{r.qty}</td>
                  <td>{de(r.first_date)}{r.last_date !== r.first_date ? ` – ${de(r.last_date)}` : ''}</td>
                </tr>
              ))}</tbody>
            </table></div>
          )}
        </div>
      )}

      {assign && <AssignRecord row={assign} token={token} toast={toast} navigate={navigate}
        onClose={() => setAssign(null)} onDone={() => { setAssign(null); load(); }} />}
    </div>
  );
}

function AssignRecord({ row, token, toast, navigate, onClose, onDone }) {
  const placed = row.candidates.filter(c => c.placed);
  const [pick, setPick] = useState(placed[0]?.work_package_id || '');
  const [reason, setReason] = useState('');
  const save = async () => {
    try {
      const r = await api(`${A}/unassigned/assign`, { method: 'POST', token,
        body: { kind: row.kind, id: row.id, work_package_id: Number(pick), reason } });
      toast(`已归到 ${r.package_no}${r.verification_revisions ? `，核验新版本 ${r.verification_revisions} 条，请重新确认` : ''}`, 'ok');
      onDone();
    } catch (e) { toast(e.message, 'err'); }
  };
  return (
    <Modal title={`归属 · ${row.kind_label} ${row.ref}`} onClose={onClose}
      footer={<><button className="mz-btn" onClick={onClose}>取消</button><button className="mz-btn mz-btn-p" disabled={!pick || reason.trim().length < 3} onClick={save}>归属</button></>}>
      {!placed.length ? (
        <div>
          <p>记录上的人（{row.people.join('、') || '—'}）在 {de(row.work_date)} 没有派驻到 {row.warehouse_code} 这一天生效的任何工作包，归属不了。先去「驻场编制」补驻场（派遣现场先发点名书），再回来归属。</p>
          <button className="mz-btn" onClick={() => navigate('/staffing')}>去驻场编制</button>
        </div>
      ) : (
        <div className="cb-form">
          <label className="cb-wide">工作包
            <select className="mz-select" value={pick} onChange={e => setPick(e.target.value)}>
              {placed.map(c => <option key={c.work_package_id} value={c.work_package_id}>
                {c.package_no} · {c.name}（{c.customer || '—'}，{c.model_label || c.delivery_model}）</option>)}
            </select></label>
          <label className="cb-wide">归属依据（至少 3 个字，留审计）<input className="mz-input" value={reason} maxLength={300} onChange={e => setReason(e.target.value)} /></label>
          <p className="mz-muted cb-wide">只列记录上的人当天派驻的工作包。归属后核验生成新版本：公司一侧（派遣还有甲方）要重新确认，下一次生成账单草稿才按这个工作包的价格计。计时工资不受影响；计件行要公司重新确认数量（或在工资截止日确认）后照发。</p>
        </div>
      )}
    </Modal>
  );
}
