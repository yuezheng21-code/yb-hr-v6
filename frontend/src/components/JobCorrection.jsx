import { useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { useAuth } from '../context/AuthContext.jsx';
import { Modal } from './Modal.jsx';

const UNLINK = 'none';   // select value: take the job off its package (sent as work_package_id null)

/**
 * 更正: anything recorded on a job can be put right later — quantity, plan, name, each person's
 * work period and quantity, or a period that should not be there. A reason is required and goes to
 * the audit log with the before / after. Finished jobs get their pay records updated.
 */
export default function JobCorrection({ token, job, onClose, onDone }) {
  const toast = useToast();
  const { user } = useAuth();
  const canUnlink = !!job.work_package_id && user?.role !== 'team_leader';   // a team leader's jobs stay on their packages
  const [rows, setRows] = useState(null);
  const [form, setForm] = useState({ title: job.title, planned_qty: job.planned_qty ?? '', done_qty: job.done_qty ?? '', reason: '',
    work_package_id: job.work_package_id ? String(job.work_package_id) : '' });
  const [edits, setEdits] = useState({});
  const [busy, setBusy] = useState(false);
  const [packages, setPackages] = useState([]);

  useEffect(() => {
    api(`/api/v1/work-jobs/${job.id}/sessions`, { token }).then(setRows).catch(e => { toast(e.message, 'err'); setRows([]); });
  }, [job.id, token]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {   // the site's packages, to link the job to its client contract (the SLA minimum volume counts per package)
    if (job.warehouse_code) api(`/api/v1/work-jobs/packages?warehouse_code=${encodeURIComponent(job.warehouse_code)}`, { token }).then(setPackages).catch(() => setPackages([]));
  }, [job.warehouse_code, token]);
  const packageOptions = job.work_package_id && !packages.some(p => p.id === job.work_package_id)
    ? [{ id: job.work_package_id, package_no: job.package_no || `#${job.work_package_id}`, name: '' }, ...packages] : packages;

  const edit = (id, patch) => setEdits(x => ({ ...x, [id]: { ...x[id], ...patch } }));
  const save = async () => {
    const sessions = Object.entries(edits).map(([id, e]) => ({ id: Number(id), ...e, qty: e.qty === undefined || e.qty === '' ? undefined : Number(e.qty) }));
    const body = { reason: form.reason, sessions };
    if (form.title !== job.title) body.title = form.title;
    if (String(form.planned_qty) !== String(job.planned_qty ?? '') && form.planned_qty !== '') body.planned_qty = Number(form.planned_qty);
    if (String(form.done_qty) !== String(job.done_qty ?? '') && form.done_qty !== '') body.done_qty = Number(form.done_qty);
    if (form.work_package_id === UNLINK) { if (job.work_package_id) body.work_package_id = null; }
    else if (form.work_package_id && Number(form.work_package_id) !== (job.work_package_id || null)) body.work_package_id = Number(form.work_package_id);
    setBusy(true);
    try {
      const r = await api(`/api/v1/work-jobs/${job.id}/correct`, { method: 'POST', token, body });
      toast(`已更正：${r.changes.join('；')}`, 'ok');
      onDone?.(r.job);
      onClose();
    } catch (e) { toast(e.message, 'err'); } finally { setBusy(false); }
  };

  return (
    <Modal wide title={`更正 · ${job.title}`} onClose={onClose}
      footer={<><button className="mz-btn" onClick={onClose}>取消</button>
        <button className="mz-btn mz-btn-primary" disabled={busy || form.reason.trim().length < 2} onClick={save}>保存更正</button></>}>
      <div className="jc">
        <div className="jc-row">
          <label>名称<input className="mz-input" value={form.title} onChange={e => setForm(f => ({ ...f, title: e.target.value }))} /></label>
          <label>计划数量<input className="mz-input" type="number" min="0" value={form.planned_qty} onChange={e => setForm(f => ({ ...f, planned_qty: e.target.value }))} /></label>
          <label>完成数量<input className="mz-input" type="number" min="0" value={form.done_qty} onChange={e => setForm(f => ({ ...f, done_qty: e.target.value }))} /></label>
        </div>
        {packageOptions.length > 0 && <div className="jc-row">
          <label>工作包（客户合同）<select className="mz-select" value={form.work_package_id} onChange={e => setForm(f => ({ ...f, work_package_id: e.target.value }))}>
            {!job.work_package_id && <option value="">— 没挂工作包 —</option>}
            {packageOptions.map(p => <option key={p.id} value={String(p.id)}>{p.package_no}{p.name ? ` · ${p.name}` : ''}</option>)}
            {canUnlink && <option value={UNLINK}>— 取消挂接（按客户和日期自动归属）—</option>}</select></label>
          {!job.work_package_id && <div className="mz-hint">仓库有几个工作包时，没挂工作包的已完成任务不知道算哪个客户的作业量，SLA 月报的最低承诺量补差会被挡住：选这个任务属于的工作包（要在任务那天有效）。</div>}
          {form.work_package_id === UNLINK && <div className="mz-hint">取消挂接后任务仍算这个工作包的客户（任务没写客户时写上客户名）；SLA 月报按客户和作业那天归到当天有效的工作包，跨合同年的工时任务两边都能算。不再要求派驻在这个工作包上。</div>}
        </div>}
        <h4>每个人的作业时段</h4>
        {!rows ? <div className="tm">加载中…</div> : !rows.length ? <div className="tm">还没有人做过这个任务</div> : (
          <table className="ws-t jc-t"><thead><tr><th>姓名</th><th>开始</th><th>结束</th><th>数量</th><th /></tr></thead>
            <tbody>{rows.map(r => {
              const e = edits[r.id] || {};
              return (
                <tr key={r.id} className={e.delete ? 'jc-del' : ''}>
                  <td>{r.name}{r.pause_reason ? <span className="tm"> · 暂停</span> : ''}</td>
                  <td><input className="mz-input" type="time" value={e.start ?? r.start ?? ''} disabled={e.delete} onChange={x => edit(r.id, { start: x.target.value })} /></td>
                  <td><input className="mz-input" type="time" value={e.end ?? r.end ?? ''} disabled={e.delete} onChange={x => edit(r.id, { end: x.target.value })} /></td>
                  <td><input className="mz-input" type="number" min="0" value={e.qty ?? r.qty} disabled={e.delete} onChange={x => edit(r.id, { qty: x.target.value })} /></td>
                  <td><button type="button" className="mz-btn mz-btn-s" onClick={() => edit(r.id, { delete: !e.delete })}>{e.delete ? '恢复' : '删除'}</button></td>
                </tr>
              );
            })}</tbody></table>
        )}
        <label className="jc-reason">更正原因（必填，会记入日志）<input className="mz-input" value={form.reason} placeholder="如：Ben 实际只做了 10 箱 / 忘记暂停" onChange={e => setForm(f => ({ ...f, reason: e.target.value }))} /></label>
        <div className="mz-hint">已完结的任务会同步更新每人的作业记录；已确认的记录请在「作业记录」里更正。</div>
      </div>
    </Modal>
  );
}
