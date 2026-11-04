import { useState, useEffect } from 'react';
import DataModal from '../components/DataModal.jsx';
import { api } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';
import { StatusBadge, fmtE } from '../components/StatusBadge.jsx';
import { useListTools, ListToolbar } from '../components/ListTools.jsx';

const GRADES = ['P1','P2','P3','P4','P5','P6','P7','P8','P9'];

const STATUS_ORDER = ['submitted','verified','onboarded','day14_confirmed','month1','month3','month6','month12','completed','cancelled'];
const daysSince = d => (d ? Math.floor((Date.now() - new Date(d).getTime()) / 86400000) : 0);

const TIER_COLORS = {
  submitted: '#6a7498', verified: '#4f6ef7', onboarded: '#f5a623',
  day14_confirmed: '#f97316', month1: '#2dd4a0', month3: '#2dd4a0',
  month6: '#2dd4a0', month12: '#2dd4a0', completed: '#10b981', cancelled: '#f0526c',
};

function RefBadge({ status }) {
  const color = TIER_COLORS[status] || '#6a7498';
  const labels = {
    submitted:'已提交', verified:'已审核', onboarded:'已入职', day14_confirmed:'14天确认',
    month1:'满1月', month3:'满3月', month6:'满6月', month12:'满12月',
    completed:'已完成', cancelled:'已取消',
  };
  return (
    <span style={{ background: color + '1a', color, border: `1px solid ${color}33`,
      padding:'2px 8px', borderRadius:4, fontSize:11, fontWeight:600 }}>
      {labels[status] || status}
    </span>
  );
}

export default function Referrals({ token, user }) {
  const [dm, setDm] = useState(null);  // 只读数据窗口：里程碑、防作弊、发放汇总
  const [referrals, setReferrals] = useState([]);
  const [stats, setStats] = useState(null);
  const [loading, setLoading] = useState(true);
  const [addModal, setAddModal] = useState(false);
  const [actionModal, setActionModal] = useState(null); // {type, record}
  const [statusFilter, setStatusFilter] = useState('');
  const [onboardDate, setOnboardDate] = useState(new Date().toISOString().slice(0,10));
  const [milestoneTarget, setMilestoneTarget] = useState('month1');
  const showToast = useToast();
  const rows = statusFilter ? referrals.filter(r => r.status === statusFilter) : referrals;
  const lt = useListTools(rows, { date: 'submitted_at' }, token);
  const COLS = [
    { label: '推荐编号', value: 'referral_no' }, { label: '推荐人', value: 'referrer_name' }, { label: '推荐人职级', value: 'referrer_grade' },
    { label: '被推荐人', value: 'referee_name' }, { label: '电话', value: 'referee_phone' }, { label: '目标职级', value: 'referee_target_grade' },
    { label: '奖励层级', value: 'reward_tier' }, { label: '入职奖', value: 'reward_onboard', type: 'money', sum: true },
    { label: '待发', value: 'reward_total_pending', type: 'money', sum: true }, { label: '已发', value: 'reward_total_paid', type: 'money', sum: true },
    { label: '提交日期', value: 'submitted_at', type: 'date' }, { label: '入职日期', value: 'onboard_date', type: 'date' }, { label: '状态', value: 'status' },
  ];

  const isHR = ['admin','hr'].includes(user?.role);
  const isFin = ['admin','fin'].includes(user?.role);
  const isWorker = !isHR && !isFin;
  const canOnBehalf = ['admin','hr','mgr'].includes(user?.role);
  const [emps, setEmps] = useState([]);
  useEffect(() => {
    if (canOnBehalf) api('/api/v1/employees?status=active&limit=1000', { token }).then(setEmps).catch(() => {});
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const [form, setForm] = useState({
    referee_name: '', referee_phone: '', referee_target_grade: 'P1',
    is_scarce_position: false, is_off_season: false, is_cross_region: false, notes: '',
  });

  const load = () => {
    setLoading(true);
    Promise.all([
      // Full set (the server defaults to the 200 newest): the status filter, the 流程块 counts and the 待发 / 已发 sums are all computed client-side from this list.
      api('/api/v1/referrals?limit=5000', { token }),
      api('/api/v1/referrals/my-stats', { token }),
    ]).then(([list, s]) => { setReferrals(list); setStats(s); })
      .catch(e => showToast(e.message, 'err'))
      .finally(() => setLoading(false));
  };

  useEffect(() => { load(); }, []); // eslint-disable-line

  const submitReferral = async () => {
    if (!form.referee_name.trim()) { showToast('请填写被推荐人姓名', 'err'); return; }
    if (canOnBehalf && !form.referrer_emp_id) { showToast('请选择推荐人', 'err'); return; }
    try {
      const body = { ...form, referrer_emp_id: form.referrer_emp_id ? parseInt(form.referrer_emp_id) : null };
      await api('/api/v1/referrals', { method: 'POST', body, token });
      setAddModal(false);
      setForm({ referee_name:'', referee_phone:'', referee_target_grade:'P1',
        is_scarce_position:false, is_off_season:false, is_cross_region:false, notes:'' });
      load(); showToast('推荐已提交');
    } catch (e) { showToast(e.message, 'err'); }
  };

  const doVerify = async (id) => {
    try {
      await api(`/api/v1/referrals/${id}/verify`, { method: 'PUT', token });
      load(); showToast('已审核');
    } catch (e) { showToast(e.message, 'err'); }
  };

  const doConfirmOnboard = async (id) => {
    try {
      await api(`/api/v1/referrals/${id}/confirm-onboard`, {
        method: 'PUT', body: { onboard_date: onboardDate }, token,
      });
      setActionModal(null); load(); showToast('入职已确认');
    } catch (e) { showToast(e.message, 'err'); }
  };

  const doDay14 = async (id) => {
    try {
      await api(`/api/v1/referrals/${id}/confirm-day14`, { method: 'PUT', token });
      load(); showToast('14天确认完成，入职奖励已解锁');
    } catch (e) { showToast(e.message, 'err'); }
  };

  const doMilestone = async (id) => {
    try {
      await api(`/api/v1/referrals/${id}/confirm-milestone`, {
        method: 'PUT', body: { milestone: milestoneTarget }, token,
      });
      setActionModal(null); load(); showToast(`${milestoneTarget} 里程碑已确认`);
    } catch (e) { showToast(e.message, 'err'); }
  };

  const MILESTONES = ['month1','month3','month6','month12'];
  const MILESTONE_LABELS = { month1:'满1个月', month3:'满3个月', month6:'满6个月', month12:'满12个月' };

  // 流程块：从加载的推荐列表（人事看全部，员工看自己的）按状态数；提交超过 7 天没审核的是断点
  const cnt = st => referrals.filter(r => r.status === st).length;
  const staleSubmitted = referrals.filter(r => r.status === 'submitted' && daysSince(r.submitted_at) > 7);
  const inMilestones = ['day14_confirmed', 'month1', 'month3', 'month6'].reduce((sum, k) => sum + cnt(k), 0);
  const pending = referrals.reduce((sum, r) => sum + (r.reward_total_pending || 0), 0);
  const paid = referrals.reduce((sum, r) => sum + (r.reward_total_paid || 0), 0);
  const flagged = referrals.filter(r => r.fraud_flag && !['completed', 'cancelled'].includes(r.status));
  const firstOf = keys => keys.find(k => cnt(k) > 0) || keys[0];
  const steps = [
    { label: '推荐', sub: cnt('submitted') ? `${cnt('submitted')} 条待审核` : referrals.length ? '' : '还没有推荐', n: cnt('submitted'),
      state: staleSubmitted.length ? 'bad' : cnt('submitted') || !referrals.length ? 'cur' : 'done', onClick: isHR ? () => setStatusFilter('submitted') : () => setAddModal(true),
      help: '员工点「+ 提交推荐」填被推荐人姓名、电话、目标职级（紧缺岗位 / 淡季 / 跨区勾上）；人事在列表点「审核」——推荐人要在职且过了试用期，被推荐人不能已经在池子里。7 天内审完。' },
    { label: '入职', sub: cnt('verified') + cnt('onboarded') ? `待确认入职 ${cnt('verified')} · 待 14 天确认 ${cnt('onboarded')}` : '', n: cnt('verified') + cnt('onboarded'),
      state: cnt('verified') + cnt('onboarded') ? 'cur' : 'done', onClick: () => setStatusFilter(firstOf(['verified', 'onboarded'])),
      help: '被推荐人入职当天点「确认入职」填入职日期；干满 14 天点「14天确认」，入职奖解锁进「待发」。14 天内走人的不发。' },
    { label: '满试用期', sub: inMilestones ? `${inMilestones} 条在等下一个里程碑` : '', n: inMilestones, state: inMilestones ? 'cur' : 'done',
      onClick: () => setStatusFilter(firstOf(['day14_confirmed', 'month1', 'month3', 'month6'])),
      help: '每到满 1 / 3 / 6 / 12 个月点「确认里程碑」→「确认发放」；点上方「待确认里程碑」看哪些已经到期，系统每天也会在消息里提醒人事。' },
    { label: '发放', sub: `待发 €${fmtE(pending)} · 已发 €${fmtE(paid)}`, state: cnt('completed') || paid > 0 ? 'done' : 'todo', onClick: () => setStatusFilter('completed'),
      help: '每月点「本月发放汇总」交给财务，随工资一起发；12 个月都发完状态自动变「已完成」。发之前点「防作弊检查」看同 IP / 自荐 / 短期离职。' },
  ];

  return (
    <div>
      {(stats || !loading) && (
        <ProcessGuide title="推荐奖励的流程" page="推荐奖励" path="/referrals" token={token} steps={steps} jamAt={5}
          facts={{ 待审核: cnt('submitted'), 待确认入职: cnt('verified'), 里程碑进行中: inMilestones, 已完成: cnt('completed'), 待发奖励: `€${fmtE(pending)}` }}
          warnings={[
            ...staleSubmitted.map(r => `${r.referral_no} 推荐 ${r.referee_name} 提交 ${daysSince(r.submitted_at)} 天未审核`),
            ...flagged.map(r => `${r.referral_no} 被标记可疑，先看「防作弊检查」`),
          ].slice(0, 8)} />
      )}
      {/* Stats bar */}
      {stats && (
        <div className="sr" style={{ marginBottom: 12 }}>
          {[
            [stats.total, '累计推荐', 'var(--cy)'],
            [stats.active, '进行中', 'var(--og)'],
            [stats.completed, '已完成', 'var(--gn)'],
            [`€${fmtE(stats.total_paid)}`, '已发奖励', 'var(--ac)'],
            [`€${fmtE(stats.total_pending)}`, '待发奖励', 'var(--pp)'],
            [`×${stats.rank_multiplier}`, '当前倍率', 'var(--rd)'],
          ].map(([val, label, color], i) => (
            <div key={i} className="sc">
              <div className="sl">{label}</div>
              <div className="sv" style={{ color }}>{val}</div>
            </div>
          ))}
        </div>
      )}

      {/* Toolbar */}
      <div className="ab">
        <div style={{ display:'flex', gap:6, alignItems:'center' }}>
          <select className="fsl" style={{ width:140 }} value={statusFilter}
            onChange={e => setStatusFilter(e.target.value)}>
            <option value="">全部状态</option>
            {STATUS_ORDER.map(s => <option key={s} value={s}>{s}</option>)}
          </select>
        </div>
        <div className="ml" style={{ display: 'flex', gap: 6 }}>
          <button className="b bgh" onClick={() => setDm({ title: '待确认的里程碑', path: '/api/v1/referrals/check-milestones-due',
            labels: { id: null, referral_no: '推荐编号', next_milestone: '下一个里程碑' }, hint: '这些推荐已达到下一个里程碑，确认后才会发放奖励。系统每天也会在消息里提醒人事。' })}>待确认里程碑</button>
          <button className="b bgh" onClick={() => setDm({ title: '本月防作弊检查', path: '/api/v1/referrals/anomaly-report', hint: '同一 IP / 设备、自荐、短期离职等可疑推荐。' })}>防作弊检查</button>
          <button className="b bgh" onClick={() => { const p = new Date().toISOString().slice(0, 7); setDm({ title: `发放汇总 · ${p}`, path: `/api/v1/referrals/payout-summary/${p}`, hint: '给财务的本月推荐奖励发放汇总。' }); }}>本月发放汇总</button>
          <button className="b bga" onClick={() => setAddModal(true)}>+ 提交推荐</button>
        </div>
      </div>

      <ListToolbar lt={lt} title="推荐奖励" columns={COLS} token={token} dateLabel="提交日期" />
      {loading ? <Loading /> : (
        rows.length === 0
          ? <div style={{ textAlign:'center', padding:40, color:'var(--tx3)' }}>暂无推荐记录</div>
          : (
            <div className="tw"><div className="ts"><table>
              <thead><tr>
                <th>推荐编号</th><th>推荐人</th><th>职级</th>
                <th>被推荐人</th><th>目标职级</th><th>奖励层级</th>
                <th>入职奖(€)</th><th>总待发(€)</th><th>总已发(€)</th>
                <th>提交日期</th><th>状态</th><th>操作</th>
              </tr></thead>
              <tbody>{lt.rows.map(r => (
                <tr key={r.id}>
                  <td className="mn tm">{r.referral_no}</td>
                  <td className="fw6">{r.referrer_name}</td>
                  <td>{r.referrer_grade}</td>
                  <td>{r.referee_name}</td>
                  <td>{r.referee_target_grade}</td>
                  <td>{r.reward_tier}</td>
                  <td>{fmtE(r.reward_onboard)}{r.is_scarce_position ? ' ★' : ''}</td>
                  <td style={{ color:'var(--og)' }}>{fmtE(r.reward_total_pending)}</td>
                  <td style={{ color:'var(--gn)' }}>{fmtE(r.reward_total_paid)}</td>
                  <td style={{ fontSize:11 }}>{r.submitted_at?.slice(0,10)}</td>
                  <td><RefBadge status={r.status} /></td>
                  <td style={{ display:'flex', gap:3, flexWrap:'wrap' }}>
                    {isHR && r.status === 'submitted' && (
                      <button className="b bga xs" onClick={() => doVerify(r.id)}>审核</button>
                    )}
                    {isHR && r.status === 'verified' && (
                      <button className="b bga xs" onClick={() => setActionModal({ type:'onboard', record:r })}>确认入职</button>
                    )}
                    {isHR && r.status === 'onboarded' && (
                      <button className="b bga xs" onClick={() => doDay14(r.id)}>14天确认</button>
                    )}
                    {(isHR || isFin) && ['day14_confirmed','month1','month3','month6','month12'].includes(r.status) && (
                      <button className="b bga xs" onClick={() => {
                        const next = { day14_confirmed:'month1', month1:'month3', month3:'month6', month6:'month12' }[r.status];
                        setMilestoneTarget(next);
                        setActionModal({ type:'milestone', record:r });
                      }}>确认里程碑</button>
                    )}
                  </td>
                </tr>
              ))}</tbody>
            </table></div></div>
          )
      )}

      {/* Submit referral modal */}
      {addModal && (
        <Modal title="提交员工推荐" onClose={() => setAddModal(false)}
          footer={<>
            <button className="b bgh" onClick={() => setAddModal(false)}>取消</button>
            <button className="b bga" onClick={submitReferral}>提交推荐</button>
          </>}
        >
          <div className="alert alert-ac" style={{ fontSize:11 }}>
            推荐奖励按被推荐人入职留存里程碑分期发放。推荐人须在职且试用期满3个月（P1-P5）。
          </div>
          <div className="fr">
            {canOnBehalf && (
              <div className="fg ful"><label className="fl">推荐人（员工）*</label>
                <select className="fsl" value={form.referrer_emp_id || ''} onChange={e => setForm({...form, referrer_emp_id:e.target.value})}>
                  <option value="">请选择</option>
                  {emps.map(e => <option key={e.id} value={e.id}>{e.emp_no} {e.name} · {e.grade}</option>)}
                </select></div>
            )}
            <div className="fg"><label className="fl">被推荐人姓名 *</label>
              <input className="fi" value={form.referee_name}
                onChange={e => setForm({...form, referee_name:e.target.value})} placeholder="全名" /></div>
            <div className="fg"><label className="fl">联系电话</label>
              <input className="fi" value={form.referee_phone}
                onChange={e => setForm({...form, referee_phone:e.target.value})} placeholder="+49..." /></div>
            <div className="fg"><label className="fl">目标职级 *</label>
              <select className="fsl" value={form.referee_target_grade}
                onChange={e => setForm({...form, referee_target_grade:e.target.value})}>
                {GRADES.map(g => <option key={g}>{g}</option>)}
              </select></div>
            <div className="fg"><label className="fl">特殊标志</label>
              <div style={{ display:'flex', gap:12, marginTop:4 }}>
                {[
                  ['is_scarce_position','紧缺岗位 (×1.5)'],
                  ['is_off_season','淡季推荐 (+€50)'],
                  ['is_cross_region','跨区推荐 (+€80)'],
                ].map(([k, label]) => (
                  <label key={k} style={{ display:'flex', gap:4, alignItems:'center', fontSize:12 }}>
                    <input type="checkbox" checked={form[k]}
                      onChange={e => setForm({...form, [k]:e.target.checked})} />
                    {label}
                  </label>
                ))}
              </div>
            </div>
            <div className="fg ful"><label className="fl">备注</label>
              <textarea className="fta" rows={2} value={form.notes}
                onChange={e => setForm({...form, notes:e.target.value})} /></div>
          </div>
        </Modal>
      )}

      {/* Confirm onboard modal */}
      {actionModal?.type === 'onboard' && (
        <Modal title={`确认入职 — ${actionModal.record.referee_name}`}
          onClose={() => setActionModal(null)}
          footer={<>
            <button className="b bgh" onClick={() => setActionModal(null)}>取消</button>
            <button className="b bga" onClick={() => doConfirmOnboard(actionModal.record.id)}>确认入职</button>
          </>}
        >
          <div className="fg"><label className="fl">入职日期</label>
            <input className="fi" type="date" value={onboardDate}
              onChange={e => setOnboardDate(e.target.value)} /></div>
        </Modal>
      )}

      {/* Confirm milestone modal */}
      {actionModal?.type === 'milestone' && (
        <Modal title={`确认里程碑 — ${actionModal.record.referee_name}`}
          onClose={() => setActionModal(null)}
          footer={<>
            <button className="b bgh" onClick={() => setActionModal(null)}>取消</button>
            <button className="b bga" onClick={() => doMilestone(actionModal.record.id)}>确认发放</button>
          </>}
        >
          <div className="fg"><label className="fl">里程碑</label>
            <select className="fsl" value={milestoneTarget}
              onChange={e => setMilestoneTarget(e.target.value)}>
              {MILESTONES.map(m => <option key={m} value={m}>{MILESTONE_LABELS[m]}</option>)}
            </select></div>
          <div style={{ marginTop:8, fontSize:12, color:'var(--tx3)' }}>
            入职日期：{actionModal.record.onboard_date || '—'}
          </div>
        </Modal>
      )}
      {dm && <DataModal token={token} {...dm} onClose={() => setDm(null)} />}
    </div>
  );
}

