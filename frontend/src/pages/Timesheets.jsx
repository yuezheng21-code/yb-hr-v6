import { useState, useEffect } from 'react';
import DataModal from '../components/DataModal.jsx';
import WorkTimeEvidence from '../components/WorkTimeEvidence.jsx';
import Flow from '../components/Flow.jsx';
import { api } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import { StatusBadge } from '../components/StatusBadge.jsx';
import { useListTools, ListToolbar } from '../components/ListTools.jsx';

export default function Timesheets({ token, user }) {
  const [dm, setDm] = useState(null);  // 只读数据窗口：ArbZG 检查、修改历史
  const [ts, setTS] = useState([]);
  const [loading, setLoading] = useState(true);
  const [filterStatus, setFilterStatus] = useState('');
  const [addModal, setAddModal] = useState(false);
  const [rejectModal, setRejectModal] = useState(null); // ts_id
  const [rejectReason, setRejectReason] = useState('');
  const [form, setForm] = useState({
    work_date: new Date().toISOString().slice(0, 10),
    start_time: '08:00',
    end_time: '16:00',
    warehouse_code: '',
    employee_id: '',
    settlement_type: 'hourly',
    notes: '',
  });
  const [emps, setEmps] = useState([]);
  const { t } = useLang();
  const showToast = useToast();
  const lt = useListTools(ts, { date: 'work_date', warehouse: 'warehouse_code', supplier: 'supplier_id' }, token);
  const COLS = [
    { label: t('ts.col_id'), value: 'ts_no' }, { label: t('ts.col_emp'), value: 'emp_name' }, { label: '工号', value: 'emp_no' },
    { label: '供应商', value: r => (r.source_type === 'supplier' ? lt.supName(r.supplier_id) : '自有') },
    { label: t('ts.col_wh'), value: 'warehouse_code' }, { label: t('ts.col_date'), value: 'work_date', type: 'date' },
    { label: '开始', value: 'start_time' }, { label: '结束', value: 'end_time' },
    { label: t('ts.col_shift'), value: 'settlement_type' }, { label: t('ts.col_hrs'), value: 'hours', type: 'num', sum: true },
    { label: t('ts.col_base'), value: 'base_rate', type: 'money' }, { label: t('ts.col_shift_b'), value: 'amount_bonus', type: 'money', sum: true },
    { label: '扣款', value: 'amount_deduction', type: 'money', sum: true },
    { label: t('ts.col_brutto'), value: 'amount_total', type: 'money', sum: true },
    { label: t('ts.col_status'), value: r => t('ts.status_' + r.approval_status) },
  ];

  const canApproveWH = ['admin', 'wh', 'mgr'].includes(user?.role);
  const canApproveFin = ['admin', 'fin'].includes(user?.role);
  const canCreate = ['admin', 'hr', 'wh', 'mgr'].includes(user?.role);

  const [counts, setCounts] = useState(null);
  const load = () => {
    setLoading(true);
    const q = `${lt.from ? `&date_from=${lt.from}` : ''}${lt.to ? `&date_to=${lt.to}` : ''}`;
    api(`/api/v1/timesheets?status=${encodeURIComponent(filterStatus)}&limit=5000${q}`, { token })
      .then(rows => {
        setTS(rows);
        // Unfiltered loads also feed the approval flowchart counts.
        if (!filterStatus) setCounts(rows.reduce((c, r) => ({ ...c, [r.approval_status]: (c[r.approval_status] || 0) + 1 }), {}));
      })
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    load();
    api('/api/v1/employees?status=active', { token }).then(setEmps).catch(() => {});
  }, [filterStatus, lt.from, lt.to]); // eslint-disable-line react-hooks/exhaustive-deps

  const submit = async (id) => {
    try {
      await api(`/api/v1/timesheets/${id}/submit`, { method: 'PUT', token });
      load();
      showToast('已提交审批');
    } catch (e) { showToast(e.message, 'err'); }
  };

  const approve = async (id) => {
    try {
      await api(`/api/v1/timesheets/${id}/approve`, { method: 'PUT', token });
      load();
      showToast('审批成功');
    } catch (e) { showToast(e.message, 'err'); }
  };

  const reject = async () => {
    if (!rejectReason.trim()) { showToast('请填写拒绝原因', 'err'); return; }
    try {
      await api(`/api/v1/timesheets/${rejectModal}/reject`, { method: 'PUT', body: { reason: rejectReason }, token });
      setRejectModal(null);
      setRejectReason('');
      load();
      showToast('已拒绝');
    } catch (e) { showToast(e.message, 'err'); }
  };

  const addTS = async () => {
    if (!form.employee_id) { showToast('请选择员工', 'err'); return; }
    if (!form.warehouse_code) { showToast('请填写仓库', 'err'); return; }
    const post = (body) => api('/api/v1/timesheets', { method: 'POST', body, token });
    try {
      try { await post(form); }
      catch (e) {
        if (e.detail?.code !== 'arbzg') throw e;
        // ArbZG: the record must show what was really worked; saving it anyway needs a reason.
        const reason = window.prompt(`${e.message}\n\n原因：`);
        if (!reason || !reason.trim()) return;
        await post({ ...form, arbzg_ack_reason: reason.trim() });
      }
      setAddModal(false);
      load();
      showToast('工时已录入');
    } catch (e) { showToast(e.message, 'err'); }
  };

  const draftFromClock = async () => {
    const yesterday = new Date(Date.now() - 86400000).toISOString().slice(0, 10);
    const from = window.prompt('从哪天开始（YYYY-MM-DD，截至昨天）', new Date(Date.now() - 7 * 86400000).toISOString().slice(0, 10));
    if (!from) return;
    try {
      const r = await api('/api/v1/timesheets/from-clock', { method: 'POST', body: { date_from: from, date_to: yesterday }, token });
      showToast(`已生成 ${r.created} 条草稿${r.skipped_existing ? `，${r.skipped_existing} 天已有工时跳过` : ''}${r.incomplete_days ? `，${r.incomplete_days} 天打卡不完整需手工处理` : ''}`);
      load();
    } catch (e) { showToast(e.message, 'err'); }
  };

  const batchApprove = async () => {
    const pending = ts.filter(r =>
      (r.approval_status === 'wh_pending' && canApproveWH) ||
      (r.approval_status === 'fin_pending' && canApproveFin)
    );
    if (!pending.length) return;
    try {
      const result = await api('/api/v1/timesheets/batch-approve', { method: 'POST', body: { ids: pending.map(r => r.id) }, token });
      load();
      const blocked = result.blocked_unverified || 0;
      const fourEyes = result.blocked_four_eyes || 0;
      showToast(`已审批 ${result.approved} 条`
        + (blocked ? `；${blocked} 条须完成工人、甲方、公司三方核验` : '')
        + (fourEyes ? `；${fourEyes} 条为本人录入或本人已做上一级审批，须由其他人审批（四眼原则）` : ''));
    } catch (e) { showToast(e.message, 'err'); }
  };

  const pendingCount = ts.filter(r =>
    (r.approval_status === 'wh_pending' && canApproveWH) ||
    (r.approval_status === 'fin_pending' && canApproveFin)
  ).length;

  const statusFilters = [
    ['', 'c.all'], ['draft', 'ts.status_draft'], ['wh_pending', 'ts.status_wh_pending'],
    ['fin_pending', 'ts.status_fin_pending'], ['booked', 'ts.status_booked'], ['rejected', 'ts.status_rejected'],
  ];

  const node = (status, label) => ({
    label, n: counts ? counts[status] || 0 : undefined,
    state: filterStatus === status ? 'cur' : status === 'booked' ? 'done' : (counts?.[status] ? 'cur' : 'todo'),
    onClick: () => setFilterStatus(filterStatus === status ? '' : status),
  });
  return (
    <div>
      <div className="mz-card" style={{ padding: '10px 10px 4px', marginBottom: 10 }}>
        <Flow steps={[
          { ...node('draft', '录入 / 草稿'), sub: counts?.rejected ? `被拒 ${counts.rejected}` : '' },
          node('wh_pending', '仓库审批'), node('fin_pending', '财务审批'), { ...node('booked', '已入账'), state: 'done' },
        ]} />
      </div>
      <div className="ab">
        {statusFilters.map(([s, labelKey]) => (
          <button key={s} className={`fb ${filterStatus === s ? 'on' : ''}`} onClick={() => setFilterStatus(s)}>
            {t(labelKey)}
          </button>
        ))}
        <div className="ml" style={{ display: 'flex', gap: 6 }}>
          {pendingCount > 0 && (
            <button className="b bgn" onClick={batchApprove}>
              {t('ts.batch')} ({pendingCount})
            </button>
          )}
          <button className="b bgh" onClick={() => setDm({ title: 'ArbZG 合规检查', path: '/api/v1/timesheets/arbzg-findings',
            hint: '保存时违反《工作时间法》的工时记录（超 10 小时、休息不足 11 小时、超 6 天连续工作等），需要跟进处理。' })}>ArbZG 检查</button>
          {canCreate && (
            <button className="b bgh" onClick={draftFromClock} title="按已完成的打卡记录生成工时草稿（已有工时的日期跳过）">从打卡生成草稿</button>
          )}
          {canCreate && (
            <button className="b bga" onClick={() => setAddModal(true)}>{t('ts.add')}</button>
          )}
        </div>
      </div>

      <ListToolbar lt={lt} title="工时记录" columns={COLS} token={token} dateLabel="工作日期" />
      {loading ? <Loading /> : (
        <div className="tw"><div className="ts"><table>
          <thead><tr>
            <th>{t('ts.col_id')}</th><th>{t('ts.col_emp')}</th><th>{t('ts.col_grade')}</th>
            <th>{t('ts.col_wh')}</th><th>{t('ts.col_date')}</th><th>{t('ts.col_shift')}</th>
            <th>{t('ts.col_hrs')}</th><th>{t('ts.col_base')}</th><th>{t('ts.col_shift_b')}</th>
            <th>{t('ts.col_brutto')}</th><th>{t('ts.col_status')}</th><th>{t('ts.col_action')}</th>
          </tr></thead>
          <tbody>{lt.rows.map(row => (
            <tr key={row.id}>
              <td className="mn tm">{row.ts_no}{row.origin === 'clock' && <span title={row.notes || '由打卡记录生成'} style={{ marginLeft: 4, fontSize: 9, color: 'var(--ac2)' }}>打卡</span>}</td>
              <td className="fw6">{row.emp_name}</td>
              <td style={{ color: 'var(--pp)', fontWeight: 600 }}>{row.emp_grade || row.biz_line || '—'}</td>
              <td>{row.warehouse_code}</td>
              <td>{row.work_date}</td>
              <td>
                <span style={{ color: row.settlement_type === 'container' ? 'var(--pp)' : row.settlement_type === 'piece' ? 'var(--og)' : 'var(--tx3)', fontSize: 10 }}>
                  {row.settlement_type || 'hourly'}
                </span>
              </td>
              <td className="mn fw6">{row.hours}h{row.arbzg_flags && (() => {
                const flags = (() => { try { return JSON.parse(row.arbzg_flags); } catch { return []; } })();
                const err = flags.some(f => f.severity === 'error');
                return flags.length > 0 && <span title={flags.map(f => `${f.law}: ${f.message}`).join('\n') + (row.arbzg_ack_reason ? `\n原因：${row.arbzg_ack_reason}` : '')}
                  style={{ marginLeft: 4, color: err ? 'var(--rd)' : 'var(--og)', cursor: 'help' }}>⚠</span>;
              })()}</td>
              <td className="mn tm">€{(row.base_rate || 0).toFixed(2)}</td>
              <td className="mn" style={{ color: row.amount_bonus > 0 ? 'var(--og)' : 'var(--tx3)' }}>
                {row.amount_bonus > 0 ? `+€${row.amount_bonus.toFixed(2)}` : '—'}
              </td>
              <td className="mn fw6 gn">€{(row.amount_total || 0).toFixed(2)}</td>
              <td><StatusBadge value={row.approval_status} /></td>
              <td>
                <div style={{ display: 'flex', gap: 4, flexWrap: 'nowrap' }}>
                  <button className="b bgh" style={{ fontSize: 9 }} title="谁在什么时候改了什么" onClick={() => setDm({ title: `修改历史 · ${row.ts_id || row.id}`, path: `/api/v1/timesheets/${row.id}/history`,
                    labels: { id: null, entry_hash: null, action: '操作', actor: '操作人', actor_role: '角色', recorded_at: '时间', changes: '改动' } })}>历史</button>
                  {row.approval_status === 'draft' && canCreate && (
                    <button className="b bgn" style={{ fontSize: 9 }} onClick={() => submit(row.id)}>提交</button>
                  )}
                  {row.approval_status === 'wh_pending' && canApproveWH && (
                    <>
                      <button className="b bgn" style={{ fontSize: 9 }} onClick={() => approve(row.id)}>{t('ts.wh_approve')}</button>
                      <button className="b bgr" style={{ fontSize: 9 }} onClick={() => { setRejectModal(row.id); setRejectReason(''); }}>✗</button>
                    </>
                  )}
                  {row.approval_status === 'fin_pending' && canApproveFin && (
                    <>
                      <button className="b bga" style={{ fontSize: 9 }} onClick={() => approve(row.id)}>{t('ts.fin_approve')}</button>
                      <button className="b bgr" style={{ fontSize: 9 }} onClick={() => { setRejectModal(row.id); setRejectReason(''); }}>✗</button>
                    </>
                  )}
                  {!['draft', 'wh_pending', 'fin_pending'].includes(row.approval_status) && (
                    <span className="tm" style={{ fontSize: 9 }}>—</span>
                  )}
                </div>
              </td>
            </tr>
          ))}</tbody>
        </table></div></div>
      )}

      {/* Add modal */}
      {addModal && (
        <Modal title={t('ts.add_title')} onClose={() => setAddModal(false)}
          footer={<>
            <button className="b bgh" onClick={() => setAddModal(false)}>{t('c.cancel')}</button>
            <button className="b bga" onClick={addTS}>{t('c.submit')}</button>
          </>}
        >
          <div className="fr">
            <div className="fg"><label className="fl">{t('ts.f_emp')}</label>
              <select className="fsl" value={form.employee_id} onChange={e => setForm({ ...form, employee_id: e.target.value ? +e.target.value : '' })}>
                <option value="">—选择员工—</option>
                {emps.map(e => <option key={e.id} value={e.id}>{e.name}（{e.emp_no || e.id}）</option>)}
              </select>
            </div>
            <div className="fg"><label className="fl">{t('ts.f_date')}</label>
              <input className="fi" type="date" value={form.work_date}
                onChange={e => setForm({ ...form, work_date: e.target.value })} />
            </div>
            <div className="fg"><label className="fl">{t('ts.f_start')}</label>
              <input className="fi" type="time" value={form.start_time}
                onChange={e => setForm({ ...form, start_time: e.target.value })} />
            </div>
            <div className="fg"><label className="fl">{t('ts.f_end')}</label>
              <input className="fi" type="time" value={form.end_time}
                onChange={e => setForm({ ...form, end_time: e.target.value })} />
            </div>
            <div className="fg"><label className="fl">{t('ts.f_wh')}</label>
              <input className="fi" value={form.warehouse_code}
                onChange={e => setForm({ ...form, warehouse_code: e.target.value })} />
            </div>
            <div className="fg"><label className="fl">结算方式</label>
              <select className="fsl" value={form.settlement_type} onChange={e => setForm({ ...form, settlement_type: e.target.value })}>
                <option value="hourly">按小时 (Hourly)</option>
                <option value="piece">按件 (Piece)</option>
                <option value="hourly_kpi">小时+KPI</option>
                <option value="container">集装箱</option>
              </select>
            </div>
            <div className="fg"><label className="fl">{t('ts.f_notes')}</label>
              <input className="fi" value={form.notes}
                onChange={e => setForm({ ...form, notes: e.target.value })} />
            </div>
          </div>
          <div className="alert alert-ac" style={{ marginTop: 10 }}>{t('ts.auto_calc')}</div>
        </Modal>
      )}

      {/* Reject modal */}
      {rejectModal && (
        <Modal title="拒绝工时记录" onClose={() => setRejectModal(null)}
          footer={<>
            <button className="b bgh" onClick={() => setRejectModal(null)}>{t('c.cancel')}</button>
            <button className="b bgr" onClick={reject}>确认拒绝</button>
          </>}
        >
          <div className="fg">
            <label className="fl">拒绝原因 <span style={{ color: 'var(--rd)' }}>*</span></label>
            <textarea className="fta" rows={3} value={rejectReason}
              onChange={e => setRejectReason(e.target.value)}
              placeholder="请填写拒绝原因..." autoFocus />
          </div>
        </Modal>
      )}

      {['admin', 'hr', 'fin', 'mgr', 'wh'].includes(user?.role) && <WorkTimeEvidence token={token} user={user} />}
      {dm && <DataModal token={token} {...dm} onClose={() => setDm(null)} />}
    </div>
  );
}
