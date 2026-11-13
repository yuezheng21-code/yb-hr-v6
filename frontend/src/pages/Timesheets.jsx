import { useState, useEffect } from 'react';
import DataModal from '../components/DataModal.jsx';
import WorkTimeEvidence from '../components/WorkTimeEvidence.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';
import { api } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { formatMoney } from '../i18n/locale.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import { StatusBadge } from '../components/StatusBadge.jsx';
import { useListTools, ListToolbar } from '../components/ListTools.jsx';

// 附加费核对 (F-28)：接口返回的列名 → 表头
const BONUS_LABELS = { ts_no: '单号', emp_no: null, emp_name: '姓名', warehouse_code: null, work_date: '工作日', start_time: '起止', end_time: null,
  hours: '小时', status: '状态', paid_period: null, stored_bonus: '现有附加费', correct_bonus: '按规则应为', difference: '差额', reason: '原因', action: '怎么办' };
const BONUS_WRAP = ['emp_name', 'reason', 'action'];   // 长句和姓名换行，不然「怎么办」被挤到窗口外面
const BONUS_ROLES = ['admin', 'hr', 'fin'];   // 接口只给这三个角色

export default function Timesheets({ token, user }) {
  const [dm, setDm] = useState(null);  // 只读数据窗口：ArbZG 检查、修改历史
  const [hoursFix, setHoursFix] = useState(null);  // R3-M4：更正已入账计件 / 卸柜行的上下班时间（工时缺失）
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
  const { t, lang } = useLang();
  // 起止 and 状态 each take two of the API's columns (the table is narrow): 22:00–06:00; 已入账 · 2026-06 (the period a booked row was paid in)
  const bonusFormats = { stored_bonus: v => formatMoney(v, lang), correct_bonus: v => formatMoney(v, lang), difference: v => formatMoney(v, lang),
    start_time: (v, r) => <bdi dir="ltr">{v}–{r.end_time}</bdi>, status: (v, r) => <>{v}{r.paid_period ? <> · <bdi>{r.paid_period}</bdi></> : null}</> };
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
  const [verif, setVerif] = useState(null);   // 三方核验 of the same date range: open / disputed / closed counts (null = not readable for this role)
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
    api(`/api/v1/verifications?${q.replace(/^&/, '')}`, { token })
      .then(d => { const it = d.items || []; setVerif({ open: it.filter(x => x.status !== 'closed').length, disputed: it.filter(x => x.status === 'disputed').length, company: it.filter(x => x.status === 'awaiting_employer').length, closed: it.filter(x => x.status === 'closed').length }); })
      .catch(() => setVerif(null));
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

  // 流程块：各状态条数来自不带状态筛选的加载（counts）；三方核验数来自同一日期范围的核验清单；点节点 = 按该状态筛选
  const c = counts || {};
  const nDraft = c.draft || 0, nWh = c.wh_pending || 0, nFin = c.fin_pending || 0, nBooked = c.booked || 0, nRejected = c.rejected || 0;
  const arbzgErrors = !filterStatus ? ts.filter(r => { try { return (JSON.parse(r.arbzg_flags || '[]') || []).some(f => f.severity === 'error'); } catch { return false; } }).length : 0;
  const pick = status => () => setFilterStatus(filterStatus === status ? '' : status);
  const steps = [
    { label: '录入 / 导入', sub: `草稿 ${nDraft}${nRejected ? ` · 被拒 ${nRejected}` : ''}`, n: nDraft, state: nRejected ? 'bad' : nDraft ? 'cur' : 'done', onClick: pick(nRejected ? 'rejected' : 'draft'),
      help: '三条来路：右上「+ 录入工时」手工录一条；「从打卡生成草稿」按打卡记录批量生成；「卸柜记录」拆分后自动进来。草稿点该行「提交」送仓库审批。被拒的先看拒绝原因，改好再提交。' },
    { label: '核验（三方）', sub: verif ? (verif.open ? `${verif.open} 条待确认${verif.disputed ? ` · ${verif.disputed} 条争议` : ''}` : '都已核验') : '到「三方核验」页查看', n: verif?.open,
      state: verif ? (verif.disputed ? 'bad' : verif.open ? 'cur' : 'done') : (nWh ? 'cur' : 'done'),
      help: '工人、甲方、公司三方各自确认同一天的工时：到「三方核验」点「按日期生成核验清单」，工人在手机「我的工时」确认，甲方登录确认，公司点「查看 / 处理」结案。没核验完的工时审批时会被拦下。' },
    { label: '审批', sub: nWh + nFin ? `仓库 ${nWh} · 财务 ${nFin}` : '没有待审', n: nWh + nFin, state: nWh + nFin ? 'cur' : 'done', onClick: pick(nWh ? 'wh_pending' : 'fin_pending'),
      help: '仓库 / 经理点上方「仓库待审」页签，逐条点「仓库通过」或「✗」拒绝（写原因）；财务点「财务待审」页签点「财务通过」。多条一起点右上「批量审批」。四眼原则：自己录的不能自己审。' },
    { label: '锁定 / 进工资', sub: nBooked ? `${nBooked} 条已入账` : '', state: nBooked ? 'done' : 'todo', onClick: pick('booked'),
      help: '财务通过后变「已过账」，进「结算」和「工资月」；工资月锁定后这里不能再改，要改用该行「历史」看记录并走更正流程。' },
  ];
  return (
    <div>
      {counts && (
        <ProcessGuide title="工时记录的流程" page="工时记录" path="/timesheets" token={token} steps={steps} jamAt={20}
          facts={{ 草稿: nDraft, 仓库待审: nWh, 财务待审: nFin, 已入账: nBooked, 被拒: nRejected, ...(verif ? { 核验待确认: verif.open, 核验争议: verif.disputed } : {}) }}
          warnings={[nRejected ? `${nRejected} 条被拒，改好后重新提交` : '', arbzgErrors ? `${arbzgErrors} 条违反《工作时间法》（ArbZG），点「ArbZG 检查」处理` : '', verif?.disputed ? `${verif.disputed} 条三方核验有争议，审批前先在「三方核验」处理` : ''].filter(Boolean)} />
      )}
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
          {BONUS_ROLES.includes(user?.role) && (
            <button className="b bgh" onClick={() => setDm({ title: '附加费核对', path: `/api/v1/timesheets/bonus-differences?${lt.from ? `date_from=${lt.from}&` : ''}${lt.to ? `date_to=${lt.to}` : ''}`, labels: BONUS_LABELS,
              formats: bonusFormats, wrap: BONUS_WRAP,
              hint: '按现在的规则（夜班 +25%，周六、周日 +50%，每一分钟按它所在的日子算）把打卡生成的工时重新算一遍，列出附加费对不上的。草稿和被拒绝的，提交时会自动按现在的规则重算；已提交或入账的不改原记录，在下一财务期另做修正。范围用页面上方的日期筛选，不选就查最近 92 天，一次最多 92 天。' })}>附加费核对</button>
          )}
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
                  {row.approval_status === 'booked' && ['piece', 'container'].includes(row.settlement_type) && HOURS_FIX_ROLES.includes(user?.role) && (
                    <button className="b bgh" style={{ fontSize: 9 }} title="已入账的计件 / 卸柜行：补录或更正上下班时间和休息（填原因；件数和金额不变，已发工资的行不能改）"
                      onClick={() => setHoursFix(row)}>更正工时</button>
                  )}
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

      {hoursFix && <HoursFix row={hoursFix} token={token} onClose={() => setHoursFix(null)} onDone={() => { setHoursFix(null); load(); }} />}
      {['admin', 'hr', 'fin', 'mgr', 'wh'].includes(user?.role) && <WorkTimeEvidence token={token} user={user} />}
      {dm && <DataModal token={token} {...dm} onClose={() => setDm(null)} />}
    </div>
  );
}

// R3-M4：HR 和现场负责人更正已入账计件 / 卸柜行的上下班时间和休息（0.1b「工时缺失」的行先发不了保底）。
// 必须写原因；件数和金额不变；已发工资的行后台拒绝；改动留审计，本人可以在「我的工时」对新工时提异议。
const HOURS_FIX_ROLES = ['admin', 'hr', 'warehouse_manager', 'team_leader', 'wh', 'mgr'];

function HoursFix({ row, token, onClose, onDone }) {
  const showToast = useToast();
  const [f, setF] = useState({ start_time: row.start_time || '', end_time: row.end_time || '', break_minutes: row.break_minutes || 0, reason: '' });
  const [busy, setBusy] = useState(false);
  const save = async () => {
    if (!f.start_time || !f.end_time) { showToast('请填写上班和下班时间', 'err'); return; }
    if (f.reason.trim().length < 2) { showToast('请写更正原因', 'err'); return; }
    setBusy(true);
    try {
      const r = await api(`/api/v1/timesheets/${row.id}/correct-hours`, { method: 'POST', token,
        body: { start_time: f.start_time, end_time: f.end_time, break_minutes: Number(f.break_minutes) || 0, reason: f.reason.trim() } });
      showToast(`${row.ts_no} 工时已更正为 ${r.hours} h（件数和金额不变，本人可以提异议）`);
      onDone();
    } catch (e) { showToast(e.message, 'err'); } finally { setBusy(false); }
  };
  return (
    <Modal title={`更正工时 · ${row.ts_no} ${row.emp_name} ${row.work_date}`} onClose={onClose}
      footer={<>
        <button className="b bgh" onClick={onClose}>取消</button>
        <button className="b bga" disabled={busy} onClick={save}>保存更正</button>
      </>}>
      <div className="alert alert-ac" style={{ marginBottom: 10 }}>
        已入账的{row.settlement_type === 'container' ? '卸柜' : '计件'}行：只改上下班时间和休息，工时按它们重算，件数和金额不变。
        数量还没确认时，保底按这个工时发（工时 × 合同保底时薪或当天最低工资）。已经发过工资的行不能改。改动留审计，本人可以在「我的工时」提异议。
      </div>
      <div className="fr">
        <div className="fg"><label className="fl">上班</label>
          <input className="fi" type="time" value={f.start_time} onChange={e => setF({ ...f, start_time: e.target.value })} /></div>
        <div className="fg"><label className="fl">下班</label>
          <input className="fi" type="time" value={f.end_time} onChange={e => setF({ ...f, end_time: e.target.value })} /></div>
        <div className="fg"><label className="fl">休息（分钟）</label>
          <input className="fi" type="number" min={0} max={720} value={f.break_minutes} onChange={e => setF({ ...f, break_minutes: e.target.value })} /></div>
      </div>
      <div className="fg">
        <label className="fl">更正原因 <span style={{ color: 'var(--rd)' }}>*</span></label>
        <textarea className="fta" rows={2} value={f.reason} onChange={e => setF({ ...f, reason: e.target.value })}
          placeholder="例如：和本人核对了打卡记录 / 现场签到表" autoFocus />
      </div>
    </Modal>
  );
}
