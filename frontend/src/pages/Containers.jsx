import { useState, useEffect } from 'react';
import { api } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import { StatusBadge } from '../components/StatusBadge.jsx';
import { useListTools, ListToolbar } from '../components/ListTools.jsx';
import CameraScanButton from '../components/CameraScanButton.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';

function parseWorkerCount(worker_ids) {
  if (!worker_ids) return 0;
  try { return JSON.parse(worker_ids).length; } catch { return 0; }
}

// 拆分方式：系统现在只能「平均」拆分（按工时拆柜要等计划 3.5），其他方式的柜记录拆分会被拒（409）
const SPLIT_LABELS = { equal: '平均', hours: '按工时', coefficient: '按系数' };
const splitLabel = m => SPLIT_LABELS[(m || 'equal').toLowerCase()] || m;

export default function Containers({ token, user }) {
  const [containers, setContainers] = useState([]);
  const [loading, setLoading] = useState(true);
  const [addModal, setAddModal] = useState(false);
  const [completeModal, setCompleteModal] = useState(null);
  const [splitResult, setSplitResult] = useState(null);
  const [form, setForm] = useState({
    container_no: '', container_type: '20GP', load_type: 'unload',
    work_date: new Date().toISOString().slice(0, 10),
    start_time: '08:00', seal_no: '', client_revenue: '',
    group_pay: '', notes: '', worker_ids: [],
    warehouse_code: '',
  });
  const [completeForm, setCompleteForm] = useState({ end_time: '', video_recorded: true });
  const [duplicates, setDuplicates] = useState([]);
  const [rejectModal, setRejectModal] = useState(null);
  const [rejectReason, setRejectReason] = useState('');
  // 改人员 / 组薪（没拆分的记录）：例如 WMS 推来的柜记录没认出组员，就在这条上补，不再建第二条
  const [crewModal, setCrewModal] = useState(null);
  const [crewForm, setCrewForm] = useState({ worker_ids: [], group_pay: '' });
  const [emps, setEmps] = useState([]);
  const { t } = useLang();
  const lt = useListTools(containers, { date: 'work_date', warehouse: 'warehouse_code' }, token);
  const COLS = [
    { label: '记录号', value: 'cn_no' }, { label: t('ct.col_no'), value: 'container_no' }, { label: t('ct.col_type'), value: 'container_type' },
    { label: '装/卸', value: r => (r.load_type === 'load' ? '装柜' : '卸柜') }, { label: t('ct.col_wh'), value: 'warehouse_code' },
    { label: t('ct.col_date'), value: 'work_date', type: 'date' }, { label: t('ct.col_start'), value: 'start_time' }, { label: t('ct.col_end'), value: 'end_time' },
    { label: t('ct.col_hrs'), value: 'total_hours', type: 'num', sum: true }, { label: t('ct.col_workers'), value: 'worker_count', type: 'int', sum: true },
    { label: '客收(€)', value: 'client_revenue', type: 'money', sum: true }, { label: '封条', value: 'seal_no' },
    { label: t('ct.col_video'), value: r => (r.video_recorded ? '是' : '否') }, { label: t('ct.col_status'), value: 'approval_status' },
  ];
  const showToast = useToast();

  const canEdit = ['admin', 'hr', 'wh', 'mgr'].includes(user?.role);
  const canReject = ['admin', 'wh', 'mgr'].includes(user?.role);

  const load = () => {
    setLoading(true);
    const range = `${lt.from ? `&date_from=${lt.from}` : ''}${lt.to ? `&date_to=${lt.to}` : ''}`;
    api(`/api/v1/containers?limit=5000${range}`, { token }).then(setContainers).catch(() => setContainers([])).finally(() => setLoading(false));
    // 只读检查：同一个柜、同一天、同一装卸方向有多条柜记录（录重了）
    api(`/api/v1/containers/duplicates?${range.slice(1)}`, { token }).then(r => setDuplicates(r.groups || [])).catch(() => setDuplicates([]));
  };

  const setEqualSplit = async (c) => {
    if (!window.confirm(`把柜 ${c.container_no} 的拆分方式从「${splitLabel(c.split_method)}」改成「平均」？改了以后这条记录要重新点「完成」审批，再拆分。`)) return;
    try {
      await api(`/api/v1/containers/${c.id}`, { method: 'PUT', body: { split_method: 'equal' }, token });
      load();
      showToast('拆分方式已改成「平均」，请重新点「完成」审批');
    } catch (e) { showToast(e.message, 'err'); }
  };

  const rejectContainer = async () => {
    if (rejectReason.trim().length < 3) { showToast('请写明驳回原因', 'err'); return; }
    try {
      await api(`/api/v1/containers/${rejectModal.id}/reject`, { method: 'PUT', body: { reason: rejectReason.trim() }, token });
      setRejectModal(null);
      load();
      showToast(rejectModal.is_split_to_timesheet ? '已驳回；这条记录已经拆分出的工时请到「工时」里驳回' : '已驳回');
    } catch (e) { showToast(e.message, 'err'); }
  };

  const openCrew = (c) => {
    let ids = [];
    try { ids = JSON.parse(c.worker_ids || '[]'); } catch { ids = []; }
    setCrewForm({ worker_ids: ids, group_pay: c.group_pay ?? '' });
    setCrewModal(c);
  };

  const saveCrew = async () => {
    if (!crewForm.worker_ids.length) { showToast('请至少选一个组员', 'err'); return; }
    try {
      await api(`/api/v1/containers/${crewModal.id}`, { method: 'PUT', token, body: {
        worker_ids: JSON.stringify(crewForm.worker_ids), group_size: crewForm.worker_ids.length,
        group_pay: parseFloat(crewForm.group_pay) || 0 } });
      const wasApproved = ['wh_approved', 'fin_approved'].includes(crewModal.approval_status);
      setCrewModal(null);
      load();
      showToast(wasApproved ? '已保存；这条记录回到待完成，请重新点「完成」审批' : '组员和组薪已保存');
    } catch (e) { showToast(e.message, 'err'); }
  };

  const toggleCrew = (id) => setCrewForm(f => ({ ...f, worker_ids: f.worker_ids.includes(id) ? f.worker_ids.filter(w => w !== id) : [...f.worker_ids, id] }));

  useEffect(() => { load(); }, [lt.from, lt.to]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    api('/api/v1/employees?status=active&limit=5000', { token }).then(setEmps).catch(() => {});
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const addContainer = async () => {
    if (!form.container_no) { showToast('请填写柜号', 'err'); return; }
    if (!form.warehouse_code) { showToast('请填写仓库', 'err'); return; }
    try {
      const payload = {
        ...form,
        worker_ids: JSON.stringify(form.worker_ids),
        client_revenue: parseFloat(form.client_revenue) || 0,
        group_pay: parseFloat(form.group_pay) || 0,
      };
      await api('/api/v1/containers', { method: 'POST', body: payload, token });
      setAddModal(false);
      load();
      showToast('卸柜记录已创建');
    } catch (e) { showToast(e.message, 'err'); }
  };

  const completeContainer = async () => {
    if (!completeForm.end_time) { showToast('请填写结束时间', 'err'); return; }
    try {
      await api(`/api/v1/containers/${completeModal}/approve`, {
        method: 'PUT', body: completeForm, token,
      });
      setCompleteModal(null);
      load();
      showToast('已标记完成');
    } catch (e) { showToast(e.message, 'err'); }
  };

  const splitContainer = async (id) => {
    try {
      const res = await api(`/api/v1/containers/${id}/split`, { method: 'POST', token });
      setSplitResult(res);
      load();
      showToast(`已拆分 ${res.created_timesheets} 条工时记录`);
    } catch (e) { showToast(e.message, 'err'); }
  };

  const toggleWorker = (id) => {
    const ids = form.worker_ids.includes(id)
      ? form.worker_ids.filter(w => w !== id)
      : [...form.worker_ids, id];
    setForm({ ...form, worker_ids: ids });
  };

  // 流程块：每一步的条数来自当前日期范围加载的记录（状态 + 作业日期 + 是否拆分）
  const todayStr = new Date().toISOString().slice(0, 10);
  const pending = containers.filter(c => c.approval_status === 'pending');
  const booked = pending.filter(c => c.work_date > todayStr).length;          // 预约了、柜子还没到
  const working = pending.length - booked;                                     // 到港 / 卸柜中，还没点「完成」
  const toCheck = containers.filter(c => c.approval_status === 'wh_approved' && !c.is_split_to_timesheet).length;
  const split = containers.filter(c => c.is_split_to_timesheet).length;
  const rejected = containers.filter(c => c.approval_status === 'rejected').length;
  const noVideo = containers.filter(c => c.approval_status !== 'pending' && !c.video_recorded).length;
  const steps = [
    { label: '预约', sub: containers.length ? `${containers.length} 条记录${booked ? ` · ${booked} 条待到港` : ''}` : '还没有记录', n: booked, state: containers.length ? (booked ? 'cur' : 'done') : 'cur', onClick: canEdit ? () => setAddModal(true) : undefined,
      help: '柜子约好了就点右上「+ 新建卸柜记录」：柜号（可点相机扫）、柜型、装 / 卸、仓库代码、作业日期、封条号、客收和组薪，勾上参加的工人。' },
    { label: '到港', sub: working ? `${working} 条已到作业日` : '', state: working ? 'cur' : containers.length ? 'done' : 'todo',
      help: '车到了先对柜号和封条号，和记录不一致的在备注里写清楚并拍照；开始时间按实际改。' },
    { label: '卸柜', sub: working ? `${working} 条进行中` : '', n: working, state: working ? 'cur' : containers.length ? 'done' : 'todo',
      help: '卸完点该行「完成」：填结束时间，确认已录像（没录像的要在备注说明原因）。完成后状态变「仓库已确认」。' },
    { label: '核对', sub: toCheck ? `${toCheck} 条待拆分` : rejected ? `${rejected} 条被拒` : '', n: toCheck, state: rejected ? 'bad' : toCheck ? 'cur' : containers.length ? 'done' : 'todo',
      help: '核对工人名单、总小时和组薪，没问题点该行「拆分」：组薪按人拆成工时记录，自动进「工时记录」走仓库 / 财务审批。名单或组薪不对（例如 WMS 推来的记录没认出组员），点该行「改人员 / 组薪」直接改，不要再建一条（同一个柜同一天只能有一条）；改了已确认的记录要重新点「完成」。被拒的先改记录再重新完成。' },
    { label: '结算', sub: split ? `${split} 条已拆分` : '', state: split ? 'done' : 'todo',
      help: '拆分出的工时在「工时记录」审批到「已过账」后进工资和员工结算；客收进「结算 › 项目」和「甲方账单」。' },
  ];

  return (
    <div>
      {!loading && (
        <ProcessGuide title="卸柜记录的流程" page="卸柜记录" path="/containers" token={token} steps={steps} jamAt={8}
          facts={{ 记录: containers.length, 待到港: booked, 进行中: working, 待拆分: toCheck, 已拆分: split, 未录像: noVideo }}
          warnings={[rejected ? `${rejected} 条被拒，改好后重新点「完成」` : '', noVideo ? `${noVideo} 条完成的卸柜没有录像，出争议时没有证据` : '',
            duplicates.length ? `${duplicates.length} 个柜同一天同一装卸方向有多条柜记录（录重了）：组薪不会自动发、只按第一条计费，核对后驳回多余的一条` : ''].filter(Boolean)} />
      )}
      {duplicates.length > 0 && (
        <div className="alert alert-og" style={{ marginBottom: 10 }}>
          <div className="fw6" style={{ marginBottom: 4 }}>重复的柜记录（只读检查）</div>
          <div style={{ fontSize: 11, marginBottom: 6 }}>同一个柜、同一天、同一装卸方向只能有一条柜记录。下面这些柜拆出来的卸柜工时不会自动放行工资，账单只按第一条计费。核对后驳回多余的那一条；已经拆分出的多余工时，到「工时」里驳回。</div>
          {duplicates.map(g => (
            <div key={`${g.warehouse_code}-${g.container_no}-${g.work_date}-${g.load_type}`} style={{ fontSize: 11, marginBottom: 4 }}>
              <span className="fw6">{g.container_no}</span> · {g.warehouse_code} · {g.work_date} · {g.load_type === 'load' ? '装柜' : '卸柜'}：
              {g.records.map(r => (
                <span key={r.id} style={{ marginLeft: 8 }}>
                  {r.cn_no}（<StatusBadge value={r.approval_status} />{r.is_split_to_timesheet ? ' · 已拆分' : ''} · {r.worker_count} 人 · 组薪 €{(r.group_pay || 0).toFixed(2)}）
                  {canReject && <button className="mz-link" style={{ marginLeft: 4 }} onClick={() => { setRejectModal(r); setRejectReason('重复录入的柜记录'); }}>驳回</button>}
                </span>
              ))}
            </div>
          ))}
        </div>
      )}
      <div className="ab">
        <div className="ml">
          {canEdit && <button className="b bga" onClick={() => setAddModal(true)}>{t('ct.add')}</button>}
        </div>
      </div>

      <ListToolbar lt={lt} title="装卸柜记录" columns={COLS} token={token} dateLabel="作业日期" />
      {loading ? <Loading /> : (
        <div className="tw"><div className="ts"><table>
          <thead><tr>
            <th>{t('ct.col_no')}</th><th>{t('ct.col_type')}</th><th>装/卸</th>
            <th>{t('ct.col_wh')}</th><th>{t('ct.col_date')}</th>
            <th>{t('ct.col_start')}</th><th>{t('ct.col_end')}</th>
            <th>{t('ct.col_hrs')}</th><th>{t('ct.col_workers')}</th>
            <th>客收(€)</th><th>{t('ct.col_video')}</th>
            <th>拆分方式</th><th>{t('ct.col_status')}</th><th></th>
          </tr></thead>
          <tbody>{lt.rows.map(c => (
            <tr key={c.id}>
              <td className="fw6">{c.container_no}</td>
              <td>{c.container_type}</td>
              <td style={{ fontSize: 10, color: c.load_type === 'load' ? 'var(--gn)' : 'var(--og)' }}>
                {c.load_type === 'load' ? '装' : '卸'}
              </td>
              <td>{c.warehouse_code}</td>
              <td>{c.work_date}</td>
              <td>{c.start_time || '—'}</td>
              <td>{c.end_time || '—'}</td>
              <td className="mn">{c.total_hours != null ? c.total_hours + 'h' : '—'}</td>
              <td className="mn">{c.worker_count ?? parseWorkerCount(c.worker_ids)}</td>
              <td className="mn">€{(c.client_revenue || 0).toFixed(0)}</td>
              <td>{c.video_recorded ? '✓' : '—'}</td>
              <td style={{ fontSize: 10, color: (c.split_method || 'equal') === 'equal' ? undefined : 'var(--og)' }}>
                {splitLabel(c.split_method)}
                {(c.split_method || 'equal') !== 'equal' && canEdit && !c.is_split_to_timesheet && (
                  <button className="mz-link" style={{ marginLeft: 4 }} title="系统现在只能平均拆分；按工时拆柜要等计划 3.5" onClick={() => setEqualSplit(c)}>改成平均</button>
                )}
              </td>
              <td><StatusBadge value={c.approval_status} /></td>
              <td>
                <div style={{ display: 'flex', gap: 4 }}>
                  {c.approval_status === 'pending' && canEdit && (
                    <button className="b bgn" style={{ fontSize: 9 }}
                      onClick={() => { setCompleteModal(c.id); setCompleteForm({ end_time: '', video_recorded: true }); }}>
                      {t('ct.complete')}
                    </button>
                  )}
                  {c.approval_status === 'wh_approved' && canEdit && !c.is_split_to_timesheet && (
                    <button className="b bga" style={{ fontSize: 9 }} onClick={() => splitContainer(c.id)}>
                      拆分
                    </button>
                  )}
                  {c.is_split_to_timesheet && (
                    <span style={{ fontSize: 9, color: 'var(--gn)' }}>✓ 已拆分</span>
                  )}
                  {canEdit && !c.is_split_to_timesheet && (
                    <button className="b bgh" style={{ fontSize: 9 }} title="改这条记录的组员、人数和组薪（拆分之前）" onClick={() => openCrew(c)}>改人员 / 组薪</button>
                  )}
                  {canReject && c.approval_status !== 'rejected' && (
                    <button className="b bgh" style={{ fontSize: 9 }} onClick={() => { setRejectModal(c); setRejectReason(''); }}>驳回</button>
                  )}
                </div>
              </td>
            </tr>
          ))}</tbody>
        </table></div></div>
      )}

      {/* Add modal */}
      {addModal && (
        <Modal title={t('ct.add_title')} onClose={() => setAddModal(false)}
          footer={<>
            <button className="b bgh" onClick={() => setAddModal(false)}>{t('c.cancel')}</button>
            <button className="b bga" onClick={addContainer}>{t('c.submit')}</button>
          </>}
        >
          <div className="fr">
            <div className="fg"><label className="fl">{t('ct.f_no')}</label>
              <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}><input className="fi" style={{ flex: 1, minWidth: 0 }} value={form.container_no} onChange={e => setForm({ ...form, container_no: e.target.value })} autoFocus /><CameraScanButton title="扫描柜号" onScan={value => setForm(current => ({ ...current, container_no: value }))} /></div>
            </div>
            <div className="fg"><label className="fl">{t('ct.f_type')}</label>
              <select className="fsl" value={form.container_type} onChange={e => setForm({ ...form, container_type: e.target.value })}>
                {['20GP', '40GP', '40HC', '45HC', 'LKW'].map(v => <option key={v}>{v}</option>)}
              </select>
            </div>
            <div className="fg"><label className="fl">装/卸</label>
              <select className="fsl" value={form.load_type} onChange={e => setForm({ ...form, load_type: e.target.value })}>
                <option value="load">装柜 (Load)</option>
                <option value="unload">卸柜 (Unload)</option>
              </select>
            </div>
            <div className="fg"><label className="fl">仓库代码</label>
              <input className="fi" value={form.warehouse_code} onChange={e => setForm({ ...form, warehouse_code: e.target.value })} placeholder="UNA / DHL / ..." />
            </div>
            <div className="fg"><label className="fl">{t('ct.f_date')}</label>
              <input className="fi" type="date" value={form.work_date} onChange={e => setForm({ ...form, work_date: e.target.value })} />
            </div>
            <div className="fg"><label className="fl">{t('ct.f_seal')}</label>
              <input className="fi" value={form.seal_no} onChange={e => setForm({ ...form, seal_no: e.target.value })} />
            </div>
            <div className="fg"><label className="fl">{t('ct.f_start')}</label>
              <input className="fi" type="time" value={form.start_time} onChange={e => setForm({ ...form, start_time: e.target.value })} />
            </div>
            <div className="fg"><label className="fl">{t('ct.f_revenue')}</label>
              <input className="fi" type="number" step="0.01" value={form.client_revenue}
                onChange={e => setForm({ ...form, client_revenue: e.target.value })} />
            </div>
            <div className="fg"><label className="fl">组薪(€)</label>
              <input className="fi" type="number" step="0.01" value={form.group_pay}
                onChange={e => setForm({ ...form, group_pay: e.target.value })} />
            </div>
            <div className="fg ful">
              <label className="fl">{t('ct.f_workers')}</label>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 4 }}>
                {emps.map(e => (
                  <label key={e.id} style={{
                    display: 'flex', alignItems: 'center', gap: 4, fontSize: 11, cursor: 'pointer',
                    padding: '3px 8px', borderRadius: 6, border: '1px solid var(--bd)',
                    background: form.worker_ids.includes(e.id) ? 'color-mix(in srgb, var(--ac) 13%, transparent)' : 'var(--bg3)',
                    color: form.worker_ids.includes(e.id) ? 'var(--ac2)' : 'var(--tx3)',
                  }}>
                    <input type="checkbox" style={{ display: 'none' }}
                      checked={form.worker_ids.includes(e.id)}
                      onChange={() => toggleWorker(e.id)} />
                    {e.name}
                  </label>
                ))}
              </div>
            </div>
            <div className="fg ful"><label className="fl">{t('ct.f_notes')}</label>
              <textarea className="fta" value={form.notes} onChange={e => setForm({ ...form, notes: e.target.value })} />
            </div>
          </div>
        </Modal>
      )}

      {/* Complete modal */}
      {completeModal && (
        <Modal title={t('ct.complete_title')} onClose={() => setCompleteModal(null)}
          footer={<>
            <button className="b bgh" onClick={() => setCompleteModal(null)}>{t('c.cancel')}</button>
            <button className="b bgn" onClick={completeContainer}>{t('ct.complete_btn')}</button>
          </>}
        >
          <div className="fg" style={{ marginBottom: 12 }}>
            <label className="fl">{t('ct.complete_end')}</label>
            <input className="fi" type="time" value={completeForm.end_time}
              onChange={e => setCompleteForm({ ...completeForm, end_time: e.target.value })} autoFocus />
          </div>
          <div className="alert alert-ac">{t('ct.complete_hint')}</div>
        </Modal>
      )}

      {/* Reject modal */}
      {rejectModal && (
        <Modal title={`驳回柜记录 ${rejectModal.cn_no}`} onClose={() => setRejectModal(null)}
          footer={<>
            <button className="b bgh" onClick={() => setRejectModal(null)}>{t('c.cancel')}</button>
            <button className="b bgr" onClick={rejectContainer}>驳回</button>
          </>}
        >
          <div className="fg" style={{ marginBottom: 12 }}>
            <label className="fl">驳回原因（留审计）</label>
            <textarea className="fta" value={rejectReason} onChange={e => setRejectReason(e.target.value)} autoFocus />
          </div>
          <div className="alert alert-ac">驳回后这条柜记录不再自动放行组薪，也不进账单。{rejectModal.is_split_to_timesheet ? '它已经拆分出工时，请到「工时」里把这些工时也驳回。' : '改好后可以重新点「完成」审批。'}</div>
        </Modal>
      )}

      {/* Crew modal: 改人员 / 组薪 */}
      {crewModal && (
        <Modal title={`改人员 / 组薪 · ${crewModal.cn_no} · ${crewModal.container_no}`} onClose={() => setCrewModal(null)}
          footer={<>
            <button className="b bgh" onClick={() => setCrewModal(null)}>{t('c.cancel')}</button>
            <button className="b bga" onClick={saveCrew}>保存</button>
          </>}
        >
          <div className="fg" style={{ marginBottom: 10 }}>
            <label className="fl">组员（{crewForm.worker_ids.length} 人）</label>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 4 }}>
              {emps.map(e => (
                <label key={e.id} style={{
                  display: 'flex', alignItems: 'center', gap: 4, fontSize: 11, cursor: 'pointer',
                  padding: '3px 8px', borderRadius: 6, border: '1px solid var(--bd)',
                  background: crewForm.worker_ids.includes(e.id) ? 'color-mix(in srgb, var(--ac) 13%, transparent)' : 'var(--bg3)',
                  color: crewForm.worker_ids.includes(e.id) ? 'var(--ac2)' : 'var(--tx3)',
                }}>
                  <input type="checkbox" style={{ display: 'none' }} checked={crewForm.worker_ids.includes(e.id)} onChange={() => toggleCrew(e.id)} />
                  {e.name}
                </label>
              ))}
            </div>
          </div>
          <div className="fg" style={{ marginBottom: 10 }}>
            <label className="fl">组薪(€)</label>
            <input className="fi" type="number" step="0.01" value={crewForm.group_pay} onChange={e => setCrewForm({ ...crewForm, group_pay: e.target.value })} />
          </div>
          <div className="alert alert-ac">同一个柜同一天同一装卸方向只能有一条柜记录：组员没认全、组薪不对，就在这条上改，不要再建一条。
            {['wh_approved', 'fin_approved'].includes(crewModal.approval_status) ? ' 这条记录已经确认，改了以后回到待完成，要重新点「完成」审批。' : ''}已经拆分成工时的记录不能改，只能驳回后重建。</div>
        </Modal>
      )}

      {/* Split result modal */}
      {splitResult && (
        <Modal title="拆分结果" onClose={() => setSplitResult(null)}
          footer={<button className="b bga" onClick={() => setSplitResult(null)}>{t('c.close')}</button>}
        >
          <div style={{ textAlign: 'center', padding: '16px 0' }}>
            <div style={{ fontSize: 28, marginBottom: 8, color: 'var(--gn)' }}>✓</div>
            <div style={{ fontWeight: 700, marginBottom: 8 }}>已成功拆分 {splitResult.created_timesheets} 条工时记录</div>
            {splitResult.ts_nos?.length > 0 && (
              <div style={{ fontSize: 11, color: 'var(--tx3)' }}>
                {splitResult.ts_nos.join(' · ')}
              </div>
            )}
          </div>
        </Modal>
      )}
    </div>
  );
}
