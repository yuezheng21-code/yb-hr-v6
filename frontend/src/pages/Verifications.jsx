import { useEffect, useMemo, useState } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';

const localDate = () => {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
};
const firstOfMonth = () => `${localDate().slice(0, 7)}-01`;
const CASE_LABEL = { pending: '待三方确认', disputed: '存在争议', awaiting_employer: '待公司复核', closed: '公司已处理' };
const SIDE_LABEL = { worker: '工人', client: '甲方', employer: '雇主/公司' };
const PARTY_LABEL = { pending: '待确认', confirmed: '已确认', disputed: '有异议', resolved: '已处理', not_applicable: '不适用（承揽 / 服务）' };
const KIND_LABEL = { time: '工时', piece: '计件' };
const VALUE_LABEL = {
  source_no: '来源单号', source_system: '来源系统', source_event_id: '来源事件号', task_ref: '任务/订单',
  operation: '作业', reported_start_time: '记录上班时间', reported_end_time: '记录下班时间',
  reported_hours: '记录工时', break_minutes: '休息分钟', reported_qty: '记录数量', unit: '单位', error_qty: '错误数量',
};
const statusColor = (value) => value === 'confirmed' || value === 'closed' ? 'var(--gn)' : value === 'disputed' ? 'var(--rd)' : value === 'awaiting_employer' ? 'var(--og)' : 'var(--tx3)';

function Status({ value }) {
  return <span style={{ color: statusColor(value), fontSize: 11, fontWeight: 650 }}>{PARTY_LABEL[value] || CASE_LABEL[value] || value || '—'}</span>;
}

function sourceSummary(item) {
  const s = item.source_snapshot || {};
  if (item.kind === 'time') return `${s.reported_hours ?? 0} h · ${s.reported_start_time || '—'}–${s.reported_end_time || '—'}`;
  return `${s.reported_qty ?? 0} ${s.unit || ''}${s.task_ref ? ` · ${s.task_ref}` : ''}`;
}

export default function Verifications({ token, user }) {
  const showToast = useToast();
  const canGenerate = ['admin', 'hr', 'mgr', 'wh'].includes(user?.role);
  const side = user?.role === 'worker' ? 'worker' : user?.role === 'client' ? 'client' : ['admin', 'hr', 'fin', 'mgr', 'sup'].includes(user?.role) ? 'employer' : null;
  const [filters, setFilters] = useState({ date_from: firstOfMonth(), date_to: localDate(), status: '', kind: '' });
  const [items, setItems] = useState([]);
  const [guideItems, setGuideItems] = useState([]);  // 本期全部状态的核验单（不受状态筛选影响），供流程块用
  const [loading, setLoading] = useState(true);
  const [selected, setSelected] = useState(null);
  const [reply, setReply] = useState({});
  const [comment, setComment] = useState('');
  const [generating, setGenerating] = useState(false);

  const query = useMemo(() => {
    const p = new URLSearchParams();
    Object.entries(filters).forEach(([k, v]) => { if (v) p.set(k, v); });
    return p.toString();
  }, [filters]);

  const load = () => {
    setLoading(true);
    api(`/api/v1/verifications?${query}`, { token })
      .then(d => { const it = d.items || []; setItems(it); if (!filters.status) setGuideItems(it); })
      .catch(e => showToast(e.message, 'err'))
      .finally(() => setLoading(false));
  };
  useEffect(() => { load(); }, [query]); // eslint-disable-line react-hooks/exhaustive-deps

  const open = async (id) => {
    try {
      const item = await api(`/api/v1/verifications/${id}`, { token });
      setSelected(item);
      const s = item.source_snapshot || {};
      const initial = item.kind === 'time'
        ? side === 'worker'
          ? { actual_hours: item.worker_payload?.actual_hours ?? s.reported_hours ?? 0, break_minutes: item.worker_payload?.break_minutes ?? s.break_minutes ?? 0 }
          : side === 'client'
            ? { billable_hours: item.client_payload?.billable_hours ?? s.reported_hours ?? 0 }
            : { payable_hours: item.employer_payload?.payable_hours ?? item.worker_payload?.actual_hours ?? s.reported_hours ?? 0,
                billable_hours: item.employer_payload?.billable_hours ?? item.client_payload?.billable_hours ?? s.reported_hours ?? 0 }
        : side === 'worker'
          ? { completed_qty: item.worker_payload?.completed_qty ?? s.reported_qty ?? 0 }
          : side === 'client'
            ? { accepted_qty: item.client_payload?.accepted_qty ?? s.reported_qty ?? 0,
                rejected_qty: item.client_payload?.rejected_qty ?? 0, rework_qty: item.client_payload?.rework_qty ?? 0 }
            : { payable_qty: item.employer_payload?.payable_qty ?? item.worker_payload?.completed_qty ?? s.reported_qty ?? 0 };
      setReply(initial);
      setComment('');
    } catch (e) { showToast(e.message, 'err'); }
  };

  const generate = async () => {
    if (!filters.date_from || !filters.date_to) return showToast('请选择起止日期', 'err');
    setGenerating(true);
    try {
      const result = await api('/api/v1/verifications/generate', {
        method: 'POST', token,
        body: { date_from: filters.date_from, date_to: filters.date_to, include_timesheets: true, include_operations: true },
      });
      showToast(`已生成 ${result.created} 条；重复 ${result.skipped_existing} 条；未匹配人员 ${result.skipped_unmatched} 条`);
      load();
    } catch (e) { showToast(e.message, 'err'); }
    finally { setGenerating(false); }
  };

  const submitParty = async (decision) => {
    if (!selected) return;
    if (decision === 'dispute' && !comment.trim()) return showToast('提出异议时请写明原因', 'err');
    try {
      const updated = await api(`/api/v1/verifications/${selected.id}/confirm`, {
        method: 'POST', token, body: { decision, payload: reply, comment: comment.trim() || null },
      });
      setSelected(updated); load(); showToast(decision === 'confirm' ? '确认已记录' : '异议已提交');
    } catch (e) { showToast(e.message, 'err'); }
  };

  const submitEmployer = async (decision) => {
    if (!selected) return;
    if (decision === 'resolve' && !comment.trim()) return showToast('人工处理时请记录依据', 'err');
    try {
      const updated = await api(`/api/v1/verifications/${selected.id}/employer-decision`, {
        method: 'POST', token, body: { decision, payload: reply, comment: comment.trim() || null },
      });
      setSelected(updated); load(); showToast(decision === 'confirm' ? '公司确认并结案' : '公司已记录处理结论');
    } catch (e) { showToast(e.message, 'err'); }
  };

  const reopen = async () => {
    if (!selected) return;
    try {
      const updated = await api(`/api/v1/verifications/${selected.id}/reopen`, { method: 'POST', token });
      setSelected(updated); load(); showToast(`已创建修订版本 ${updated.case_no}`);
    } catch (e) { showToast(e.message, 'err'); }
  };

  const updateValue = (key, value) => setReply(x => ({ ...x, [key]: value === '' ? '' : Number(value) }));
  const field = (key, label, min = 0, max = 1000000000, step = 0.1) => (
    <div className="fg" key={key}>
      <label className="fl">{label}</label>
      <input className="fi" type="number" min={min} max={max} step={step} value={reply[key] ?? ''}
        onChange={e => updateValue(key, e.target.value)} />
    </div>
  );

  // 列表小结：当前筛选出来的清单
  const openCount = items.filter(x => x.status !== 'closed').length;
  const listDisputed = items.filter(x => x.status === 'disputed').length;
  const listAwaiting = items.filter(x => x.status === 'awaiting_employer').length;
  // 流程块：每一步的条数来自当前日期范围的全部核验单（guideItems，不受状态筛选影响——否则点一个节点其它节点就归零）；点节点 = 按该状态筛选列表
  const openItems = guideItems.filter(x => x.status !== 'closed');
  const disputedCount = guideItems.filter(x => x.status === 'disputed').length;
  const awaitingCompany = guideItems.filter(x => x.status === 'awaiting_employer').length;
  const closedCount = guideItems.length - openItems.length;
  const waitWorker = openItems.filter(x => x.worker_status === 'pending' && x.status !== 'disputed').length;
  // 承揽 / 服务（0.8）：没有甲方一侧（not_applicable），甲方按单 / 按天确认数量，不逐人确认
  const waitClient = openItems.filter(x => x.client_status === 'pending' && x.client_side !== false && x.status !== 'disputed').length;
  const pickStatus = s => () => setFilters(x => ({ ...x, status: x.status === s ? '' : s }));
  const steps = [
    { label: '生成清单', sub: guideItems.length ? `本期 ${guideItems.length} 条` : '本期还没有', state: guideItems.length ? 'done' : 'cur', onClick: canGenerate ? generate : undefined,
      help: '上方选好「从 / 到」日期，点右上「按日期生成核验清单」：系统从已提交的工时记录和作业记录各生成一条核验单，已有的不重复，对不上员工的会提示数量。' },
    { label: '待工人确认', sub: waitWorker ? `${waitWorker} 条` : '工人都已确认', n: waitWorker, state: waitWorker ? 'cur' : guideItems.length ? 'done' : 'todo', onClick: pickStatus('pending'),
      help: '工人在手机「我的工时」逐条点「确认我的记录」或「提出异议」（必须写原因）。这里可以点该行「查看 / 处理」看他确认了没有；没确认的提醒组长催一下。' },
    { label: '待甲方确认', sub: waitClient ? `${waitClient} 条` : '甲方都已确认', n: waitClient, state: waitClient ? 'cur' : guideItems.length ? 'done' : 'todo', onClick: pickStatus('pending'),
      help: '只有派遣（AÜG）的记录要甲方逐人确认：甲方用客户账号登录本页，点「查看 / 处理」→ 填甲方可计费工时 / 验收数量 → 「确认我的记录」。承揽 / 服务的记录没有甲方这一步（显示「不适用」），甲方不看人名和工时，开票看「SLA 月报 › 交付证明」。' },
    { label: '待公司复核', sub: awaitingCompany ? `${awaitingCompany} 条` : '没有待复核', n: awaitingCompany, state: awaitingCompany ? 'cur' : guideItems.length ? 'done' : 'todo', onClick: pickStatus('awaiting_employer'),
      help: '公司（人事 / 经理 / 财务）点该行「查看 / 处理」：派遣的，工人和甲方都确认了就点「三方已确认，确认并结案」；承揽 / 服务的，工人没提异议就点「公司确认并结案」；一方不回复或有差异，按证据填应付 / 可计费工时后点「按证据人工处理」并写处理依据。' },
    { label: '已核验 / 争议', sub: `已核验 ${closedCount}${disputedCount ? ` · 争议 ${disputedCount}` : ''}`, n: disputedCount, state: disputedCount ? 'bad' : closedCount ? 'done' : 'todo', onClick: pickStatus(disputedCount ? 'disputed' : 'closed'),
      help: '争议的先处理：打开后看「Agent 差异提示」和各方说明，按证据人工处理并写依据。来源记录改过的，在已结案的单里点「创建新的核验版本」。结案的工时才进工资和甲方账单。' },
  ];

  return (
    <div>
      <div className="ph" style={{ marginBottom: 12 }}>
        <div>
          <h2 style={{ margin: 0 }}>工时与计件三方核验</h2>
          <div className="tm" style={{ marginTop: 5, fontSize: 11 }}>工人、甲方与雇主分开确认各自有证据的事实；工资核算和客户结算独立留痕。</div>
        </div>
        {canGenerate && <button className="b bga" onClick={generate} disabled={generating}>{generating ? '生成中…' : '按日期生成核验清单'}</button>}
      </div>
      {!loading && (
        <ProcessGuide title="三方核验的流程" page="三方核验" path="/verifications" token={token} steps={steps} jamAt={10}
          facts={{ 本期记录: guideItems.length, 待工人确认: waitWorker, 待甲方确认: waitClient, 待公司复核: awaitingCompany, 有异议: disputedCount, 已核验: closedCount }}
          warnings={guideItems.filter(x => x.status === 'disputed').slice(0, 8).map(x => `${x.case_no} ${x.work_date} ${x.emp_name || ''} 有异议`)} />
      )}

      <div className="crd" style={{ marginBottom: 12, display: 'flex', gap: 18, flexWrap: 'wrap', fontSize: 12 }}>
        <span>记录 <b>{items.length}</b></span><span>待处理 <b style={{ color: 'var(--og)' }}>{openCount}</b></span>
        <span>有异议 <b style={{ color: 'var(--rd)' }}>{listDisputed}</b></span><span>待公司复核 <b>{listAwaiting}</b></span>
      </div>

      <div className="ab" style={{ flexWrap: 'wrap', gap: 7, marginBottom: 10 }}>
        <label className="tm">从</label><input className="fi" type="date" value={filters.date_from} onChange={e => setFilters(x => ({ ...x, date_from: e.target.value }))} />
        <label className="tm">到</label><input className="fi" type="date" value={filters.date_to} onChange={e => setFilters(x => ({ ...x, date_to: e.target.value }))} />
        <select className="fsl" value={filters.kind} onChange={e => setFilters(x => ({ ...x, kind: e.target.value }))}>
          <option value="">工时 + 计件</option><option value="time">工时</option><option value="piece">计件</option>
        </select>
        <select className="fsl" value={filters.status} onChange={e => setFilters(x => ({ ...x, status: e.target.value }))}>
          <option value="">全部状态</option><option value="pending">待三方确认</option><option value="disputed">存在争议</option>
          <option value="awaiting_employer">待公司复核</option><option value="closed">公司已处理</option>
        </select>
        <button className="b bgh" onClick={load}>刷新</button>
      </div>

      {loading ? <Loading /> : (
        <div className="tw"><div className="ts"><table>
          <thead><tr><th>日期</th><th>核验单</th><th>类型</th><th>记录摘要</th>{user?.role !== 'client' && <th>工人姓名</th>}
            <th>工人确认</th><th>甲方确认</th><th>雇主/公司</th><th>流程</th><th></th></tr></thead>
          <tbody>{items.map(item => (
            <tr key={item.id}>
              <td className="mn">{item.work_date}</td><td className="mn tm">{item.case_no}</td>
              <td>{KIND_LABEL[item.kind]}</td><td>{sourceSummary(item)}</td>
              {user?.role !== 'client' && <td>{item.emp_name || item.emp_no || '—'}</td>}
              <td><Status value={item.worker_status} /></td><td><Status value={item.client_status} /></td><td><Status value={item.employer_status} /></td>
              <td><Status value={item.status} /></td><td><button className="b bgh xs" onClick={() => open(item.id)}>查看 / 处理</button></td>
            </tr>
          ))}</tbody>
        </table></div>{!items.length && <div className="tm" style={{ padding: 18 }}>当前日期范围暂无核验记录。内部人员可按日期生成清单。</div>}</div>
      )}

      {selected && (
        <Modal title={`${KIND_LABEL[selected.kind]}核验 · ${selected.case_no}`} onClose={() => setSelected(null)}
          footer={<button className="b bgh" onClick={() => setSelected(null)}>关闭</button>}>
          <div className="crd" style={{ marginBottom: 12 }}>
            <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', fontSize: 12 }}>
              <span>日期：{selected.work_date}</span><span>仓点：{selected.warehouse_code || '—'}</span>
              {user?.role !== 'client' && <span>工人：{selected.emp_name}（{selected.emp_no || '—'}）</span>}
              {user?.role === 'client' && selected.emp_name && <span>派遣员工：{selected.emp_name}</span>}
              {selected.client_side === false && <span className="tm">承揽 / 服务：没有甲方逐人确认</span>}
              <span>状态：<Status value={selected.status} /></span>
            </div>
            <div style={{ marginTop: 12, fontWeight: 650 }}>来源记录</div>
            <div className="fr" style={{ marginTop: 6 }}>
              {Object.entries(selected.source_snapshot || {}).map(([key, value]) => (
                <div key={key} className="tm" style={{ fontSize: 11 }}>{VALUE_LABEL[key] || key}：{value ?? '—'}</div>
              ))}
            </div>
          </div>

          {!!selected.signals?.length && <div className="crd" style={{ borderLeft: '3px solid var(--og)', marginBottom: 12 }}>
            <div style={{ fontWeight: 650, marginBottom: 5 }}>Agent 差异提示</div>
            {selected.signals.map((signal, i) => <div key={`${signal.code}-${i}`} style={{ fontSize: 11, marginTop: 3 }}>{signal.message}</div>)}
            <div className="tm" style={{ fontSize: 10, marginTop: 6 }}>提示只用于分流复核，不自动判断责任，也不会自动扣薪或改动客户账单。</div>
          </div>}

          <div className="fr" style={{ marginBottom: 12 }}>
            {['worker', 'client', 'employer'].map(key => (
              <div className="crd" key={key} style={{ minWidth: 145 }}>
                <div style={{ fontWeight: 650 }}>{SIDE_LABEL[key]}</div><div style={{ marginTop: 6 }}><Status value={selected[`${key}_status`]} /></div>
                {selected[`${key}_at`] && <div className="tm" style={{ fontSize: 10, marginTop: 5 }}>{new Date(selected[`${key}_at`]).toLocaleString()}</div>}
                {selected[`${key}_comment`] && <div style={{ fontSize: 11, marginTop: 7, whiteSpace: 'pre-wrap' }}>{selected[`${key}_comment`]}</div>}
                {selected[`${key}_payload`] && <div className="tm" style={{ fontSize: 10, marginTop: 6 }}>{Object.entries(selected[`${key}_payload`]).map(([k, v]) => `${k}: ${v}`).join(' · ')}</div>}
                {key === 'employer' && selected.employer_decision && <div className="tm" style={{ fontSize: 10 }}>决定：{selected.employer_decision === 'confirm' ? '确认' : '人工处理'}</div>}
                {key === 'employer' && selected.resolution_comment && <div style={{ fontSize: 11, marginTop: 6 }}>处理依据：{selected.resolution_comment}</div>}
              </div>
            ))}
          </div>

          {side && selected.status !== 'closed' && (
            <div className="crd" style={{ marginBottom: 12 }}>
              <div style={{ fontWeight: 650, marginBottom: 8 }}>你的确认：{SIDE_LABEL[side]}</div>
              <div className="fr">
                {selected.kind === 'time' && side === 'worker' && <>{field('actual_hours', '本人实际工时', 0, 24)}{field('break_minutes', '本人休息分钟', 0, 1440, 1)}</>}
                {selected.kind === 'time' && side === 'client' && field('billable_hours', '甲方可计费工时', 0, 24)}
                {selected.kind === 'piece' && side === 'worker' && field('completed_qty', '本人/班组完成数量')}
                {selected.kind === 'piece' && side === 'client' && <>{field('accepted_qty', '甲方验收合格数量')}{field('rejected_qty', '拒收数量')}{field('rework_qty', '返工数量')}</>}
                {selected.kind === 'time' && side === 'employer' && <>{field('payable_hours', '员工应付工时', 0, 24)}{field('billable_hours', '客户可计费工时', 0, 24)}</>}
                {selected.kind === 'piece' && side === 'employer' && field('payable_qty', '合同工资计件数量')}
              </div>
              <div className="fg" style={{ marginTop: 8 }}><label className="fl">说明 / 异议原因 / 处理依据</label>
                <textarea className="fta" rows={2} value={comment} onChange={e => setComment(e.target.value)} placeholder="有差异时填写依据；异议必须说明原因" /></div>
              <div style={{ display: 'flex', gap: 7, marginTop: 10 }}>
                {side !== 'employer' ? <>
                  <button className="b bgn" onClick={() => submitParty('confirm')}>确认我的记录</button>
                  <button className="b bgr" onClick={() => submitParty('dispute')}>提出异议</button>
                </> : <>
                  {selected.client_side === false
                    ? <button className="b bgn" disabled={selected.worker_status === 'disputed'} onClick={() => submitEmployer('confirm')}>公司确认并结案</button>
                    : <button className="b bgn" disabled={selected.worker_status !== 'confirmed' || selected.client_status !== 'confirmed'} onClick={() => submitEmployer('confirm')}>三方已确认，确认并结案</button>}
                  <button className="b bga" onClick={() => submitEmployer('resolve')}>按证据人工处理</button>
                </>}
              </div>
            </div>
          )}

          <div style={{ fontWeight: 650, marginBottom: 6 }}>核验历史</div>
          {(selected.history || []).length ? selected.history.map(event => (
            <div key={event.id} className="tm" style={{ fontSize: 10, borderTop: '1px solid var(--bd)', padding: '6px 0' }}>
              {new Date(event.created_at).toLocaleString()} · {SIDE_LABEL[event.side]} · {event.decision === 'confirm' ? '确认' : event.decision === 'dispute' ? '提出异议' : event.decision === 'resolve' ? '人工处理' : event.decision === 'reopen' ? '创建修订版本' : '公司确认'}
              {event.comment ? ` · ${event.comment}` : ''}
            </div>
          )) : <div className="tm" style={{ fontSize: 11 }}>尚无确认记录</div>}
          <div className="tm" style={{ fontSize: 10, marginTop: 8 }}>各方确认状态独立保存；“公司已处理”不代表未回复的一方已同意。核验结论不会改写原始工时或 WMS 作业记录。</div>
          {selected.status === 'closed' && side === 'employer' && user?.role !== 'sup' && <button className="b bgh" style={{ marginTop: 9 }} onClick={reopen}>来源记录更正后，创建新的核验版本</button>}
        </Modal>
      )}
    </div>
  );
}
