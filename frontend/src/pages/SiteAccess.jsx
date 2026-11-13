import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';

const A = '/api/v1/clock';
const de = d => (d ? new Date(d).toLocaleDateString('de-DE') : '—');
const STATUS = { open: ['待归属', 'bad'], assigned: ['已归属', 'ok'], rejected: ['已驳回', ''] };
const MODEL = { aueg: '派遣', werkvertrag: '承揽', dienstvertrag: '服务' };
const METHOD = { gps: '手机定位', qr: '扫码', qr_gps: '扫码', leader: '组长代打卡', kiosk: '平板' };

/** 进场与待归属（实施总计划 0.6）：没有驻场的打卡照常记录、HR 归属或驳回；只靠家仓 / 副仓进场的人的清单；「只凭驻场进场」开关。 */
export default function SiteAccess({ token, user }) {
  const toast = useToast();
  const navigate = useNavigate();
  const role = user?.role;
  const isHR = ['admin', 'hr'].includes(role);
  const isAdmin = role === 'admin';
  const canSwitchRead = ['admin', 'hr', 'operations_director'].includes(role);
  const [status, setStatus] = useState('open');
  const [queue, setQueue] = useState(null);
  const [report, setReport] = useState(null);
  const [sw, setSw] = useState(null);
  const [assign, setAssign] = useState(null);   // the queue row being assigned
  const [switchForm, setSwitchForm] = useState(null);

  const loadQueue = useCallback(() => {
    api(`${A}/unassigned?status=${status}`, { token }).then(setQueue).catch(e => { setQueue({ rows: [], can_decide: false }); toast(e.message, 'err'); });
  }, [token, status]); // eslint-disable-line react-hooks/exhaustive-deps
  const loadReport = useCallback(() => {
    if (isHR) api(`${A}/site-access/report`, { token }).then(setReport).catch(e => toast(e.message, 'err'));
    if (canSwitchRead) api(`${A}/site-access`, { token }).then(setSw).catch(() => {});
  }, [token, isHR, canSwitchRead]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(loadQueue, [loadQueue]);
  useEffect(loadReport, [loadReport]);

  const reject = async (row) => {
    const reason = window.prompt(`驳回 ${row.name} ${row.work_date} 在 ${row.warehouse_code} 的这一班：写明原因（至少 3 个字）。\n驳回只说明这一班不归任何驻场：打卡不删，工时照常审批，工资不扣。`, '');
    if (reason === null) return;
    try {
      await api(`${A}/unassigned/${row.event_id}/reject`, { method: 'POST', token, body: { reason } });
      toast('已驳回', 'ok'); loadQueue();
    } catch (e) { toast(e.message, 'err'); }
  };

  const openCount = queue ? queue.rows.filter(r => r.status === 'open').length : 0;
  const steps = [
    { label: '打卡照常记录', sub: '平板 / 点名 / 扫码 / 定位', state: 'done',
      help: '当天有用工关系的人在任何启用的仓打卡都记下来，不拒绝。不在他当天驻场（开关关着时还有家仓、副仓）里的打卡标「待归属」；同一个仓当天有多个驻场（不同工作包）、打卡又没选工作包的，也标「待归属」，系统不替 HR 选；组长代打卡打到不是他工作包上的人，同样照常记录、标「待归属」。HR 和这个仓的驻仓经理收到一条红色提醒（每人每天每仓一次）。' },
    { label: 'HR 归属或驳回', sub: queue ? (openCount ? `${openCount} 班待处理` : '没有待处理') : '', state: openCount ? 'bad' : 'done',
      help: '「归属」= 把这一班挂到这个人在这个仓、覆盖这一天的驻场上；没有驻场就先去「驻场编制」补（派遣现场先发点名书）。违反派驻规则的驻场（例如派遣包上不是 Rental 579 雇用的人）不能归属，页面写明原因。同一天这个仓的班挂在不同工作包上时，草稿工时不挂工作包，请在「工时」里按班拆开。「驳回」要写原因：打卡不删，工时照常审批发工资。开票前请先归属。',
      onClick: () => navigate('/staffing') },
    { label: '清单：只靠家仓 / 副仓进场', sub: report ? `${report.blocking} 行会被开关挡住` : (isHR ? '' : '只有 HR 能看'),
      state: report ? (report.blocking ? 'cur' : 'done') : 'todo',
      help: '每个现场里只靠家仓或副仓进场、没有驻场的人。HR 给他们补驻场；派遣现场先发点名书；已经在派遣现场没驻场干过活的交律师。' },
    { label: '打开「只凭驻场进场」', sub: sw ? (sw.enabled ? `已打开（${de(sw.effective_from)} 起）` : '没打开') : '',
      state: sw?.enabled ? 'done' : report && !report.blocking ? 'cur' : 'todo',
      help: '清单清空后才能由管理员打开，不能强行打开：家仓不再放行；有派遣包的现场副仓也不放行。生效日之前的记录按旧规则。生效日起系统每小时重跑一次清单，开关之后新出现的挡住行（例如新入职只有家仓的人）发红色提醒给 HR。开关影响快照、名单、单点登录、没挂工作包的任务，打卡照样只记录不拦人。' },
  ];

  return (
    <div className="mz">
      <div className="mz-head">
        <div><div className="mz-title">进场与待归属</div>
          <div className="mz-sub">进现场只凭当天的驻场；在没分配的仓打卡也照常记录，由 HR 归属到驻场或写明原因驳回</div></div>
        <select className="mz-select" value={status} onChange={e => setStatus(e.target.value)}>
          <option value="open">待归属</option><option value="assigned">已归属</option><option value="rejected">已驳回</option><option value="all">全部</option>
        </select>
      </div>
      <ProcessGuide title="进场与待归属的流程" page="进场与待归属" path="/site-access" token={token} steps={steps}
        facts={{ 待归属班次: openCount, 清单行数: report?.total ?? '—', 挡住开关的行: report?.blocking ?? '—', 开关: sw?.enabled ? '开' : '关' }} />

      <div className="mz-card" style={{ marginTop: 14 }}>
        <b>待归属的打卡</b>
        {!queue ? <Loading /> : !queue.rows.length ? <div className="mz-empty">{status && STATUS[status] ? `没有${STATUS[status][0]}的打卡` : '没有打卡'}</div> : (
          <div className="mz-scroll"><table className="ws-t" style={{ width: '100%' }}>
            <thead><tr><th>员工</th><th>日期</th><th>仓库</th><th>打卡</th><th>原因</th><th>状态</th><th>处理</th><th /></tr></thead>
            <tbody>{queue.rows.map(r => (
              <tr key={r.event_id}>
                <td>{r.name} <span className="mz-muted">{r.emp_no}</span></td>
                <td>{de(r.work_date)}</td>
                <td>{r.warehouse_code}</td>
                <td className="mz-muted">{r.events.map(e => `${e.clock_type === 'in' ? '上班' : '下班'} ${e.clock_time}（${METHOD[e.clock_method] || e.clock_method || '—'}${e.recorded_by ? ' · ' + e.recorded_by : ''}）`).join('、')}</td>
                <td className="mz-muted">{r.status === 'open' ? (r.reason || '—') : ''}</td>
                <td><span className={`mj-tag ${STATUS[r.status][1]}`}>{r.status_label}</span></td>
                <td className="mz-muted">{r.status === 'assigned' ? `驻场 ${r.package_no || '#' + r.work_assignment_id}` : ''}{r.resolution_note ? ` ${r.resolution_note}` : ''}{r.resolved_by ? ` · ${r.resolved_by}` : ''}</td>
                <td>{queue.can_decide && r.status === 'open' && <>
                  <button className="mz-btn mz-btn-s mz-btn-p" onClick={() => setAssign(r)}>归属</button>{' '}
                  <button className="mz-btn mz-btn-s" onClick={() => reject(r)}>驳回</button></>}</td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
        {queue && !queue.can_decide && <p className="mz-muted" style={{ margin: '8px 0 0' }}>只有 HR 和管理员可以归属或驳回；你看到的是你负责的仓。</p>}
      </div>

      {isHR && (
        <div className="mz-card" style={{ marginTop: 14 }}>
          <b>只靠家仓 / 副仓进场、没有驻场的人</b>
          <p className="mz-muted" style={{ margin: '6px 0 10px' }}>只读。「挡开关」= 开关打开后他就进不了这个现场（家仓一律不放行，有派遣包的现场副仓也不放行）。没有派遣包的现场，副仓开关后照旧放行。</p>
          {!report ? <Loading /> : !report.rows.length ? <div className="mz-empty">清单是空的</div> : (
            <div className="mz-scroll"><table className="ws-t" style={{ width: '100%' }}>
              <thead><tr><th>员工</th><th>现场</th><th>靠</th><th>派遣包</th><th style={{ textAlign: 'right' }}>没驻场干过活</th><th>挡开关</th><th>要做的</th></tr></thead>
              <tbody>{report.rows.map(r => (
                <tr key={`${r.employee_id}-${r.warehouse_code}`}>
                  <td>{r.name} <span className="mz-muted">{r.emp_no}</span></td>
                  <td>{r.warehouse_code} <span className="mz-muted">{r.warehouse_name}</span></td>
                  <td>{r.via_label}</td>
                  <td>{r.site_has_aueg ? <span className="mj-tag bad">有（{r.aueg_packages.join('、')}）</span> : '—'}</td>
                  <td style={{ textAlign: 'right' }}>{r.worked_without_placement_days ? `${r.worked_without_placement_days} 天（最后 ${de(r.last_worked_without_placement)}）` : '—'}</td>
                  <td>{r.blocks_switch ? <span className="mj-tag warn">是</span> : '否'}</td>
                  <td className="mz-muted">{r.action}{r.next_placement_from ? `；已有驻场 ${de(r.next_placement_from)} 起` : ''}</td>
                </tr>
              ))}</tbody>
            </table></div>
          )}
        </div>
      )}

      {sw && (
        <div className="mz-card" style={{ marginTop: 14 }}>
          <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <div><b>只凭驻场进场</b> <span className={`mj-tag ${sw.enabled ? 'ok' : ''}`}>{sw.enabled ? `已打开 · ${de(sw.effective_from)} 起` : '没打开（默认）'}</span></div>
            {isAdmin && (sw.enabled
              ? <button className="mz-btn" onClick={async () => { if (!window.confirm('关掉后家仓、副仓又放行（和以前一样）。确定关掉？')) return; try { setSw(await api(`${A}/site-access`, { method: 'PUT', token, body: { enabled: false } })); toast('已关闭', 'ok'); } catch (e) { toast(e.message, 'err'); } }}>关闭</button>
              : <button className="mz-btn mz-btn-p" onClick={() => setSwitchForm({ placements_added: false, lawyer_cases_handed_over: false, effective_from: '' })}>打开…</button>)}
          </div>
          <p className="mz-muted" style={{ margin: '8px 0 0' }}>{sw.note}</p>
          {sw.changed_by && <p className="mz-muted" style={{ margin: '4px 0 0' }}>最后改动：{sw.changed_by}{sw.changed_at ? ` · ${new Date(sw.changed_at).toLocaleString('de-DE')}` : ''}</p>}
          {sw.override && <p className="mz-muted" style={{ margin: '4px 0 0' }}>强行打开：清单还有 {sw.override.blocking} 行，理由：{sw.override.reason}</p>}
        </div>
      )}

      {assign && <AssignModal row={assign} token={token} toast={toast} onClose={() => setAssign(null)} onDone={() => { setAssign(null); loadQueue(); }} navigate={navigate} />}
      {switchForm && <SwitchModal form={switchForm} setForm={setSwitchForm} sw={sw} report={report} token={token} toast={toast}
        onDone={s => { setSwitchForm(null); setSw(s); loadReport(); }} />}
    </div>
  );
}

function AssignModal({ row, token, toast, onClose, onDone, navigate }) {
  // B2-P1: a placement that breaks the dispatch rules on that day is shown with its reasons and cannot be picked
  const allowed = (row.placements || []).filter(p => !p.blocked?.length);
  const [pick, setPick] = useState(allowed[0]?.work_assignment_id || '');
  const [note, setNote] = useState('');
  const save = async () => {
    try {
      const r = await api(`${A}/unassigned/${row.event_id}/assign`, { method: 'POST', token, body: { work_assignment_id: Number(pick), note: note || null } });
      const extra = r.timesheets_to_correct?.length ? `；工时 ${r.timesheets_to_correct.join('、')} 请在「工时」里改工作包` : '';
      toast(`已归属${r.timesheets_linked?.length ? `，草稿工时 ${r.timesheets_linked.join('、')} 已挂上工作包` : ''}${extra}${r.day_note ? `。${r.day_note}` : ''}`, 'ok');
      onDone();
    } catch (e) { toast(e.message, 'err'); }
  };
  const blocked = (row.placements || []).filter(p => p.blocked?.length);
  return (
    <Modal title={`归属 · ${row.name} ${row.work_date} ${row.warehouse_code}`} onClose={onClose}
      footer={<><button className="mz-btn" onClick={onClose}>取消</button><button className="mz-btn mz-btn-p" disabled={!pick} onClick={save}>归属</button></>}>
      {row.reason && <p className="mz-muted">待归属原因：{row.reason}</p>}
      {blocked.length > 0 && (
        <div className="mz-muted" style={{ marginBottom: 8 }}>
          {blocked.map(p => <p key={p.work_assignment_id} style={{ margin: '4px 0' }}>
            <span className="mj-tag bad">不能归属</span> {p.package_no}（{MODEL[p.delivery_model] || p.delivery_model}）：{p.blocked.join('；')}</p>)}
          <p style={{ margin: '4px 0' }}>这样的驻场违反派驻规则：先在「驻场编制」改正或结束它，或者写明原因驳回这一班。</p>
        </div>
      )}
      {!allowed.length ? (
        <div>
          {!row.placements?.length && <p>这个人在 {row.warehouse_code} 没有覆盖 {row.work_date} 的驻场。先去「驻场编制」补一段驻场（派遣现场先发点名书），再回来归属；或者写明原因驳回。</p>}
          <button className="mz-btn" onClick={() => navigate('/staffing')}>去驻场编制</button>
        </div>
      ) : (
        <div className="cb-form">
          <label className="cb-wide">驻场
            <select className="mz-select" value={pick} onChange={e => setPick(e.target.value)}>
              {allowed.map(p => <option key={p.work_assignment_id} value={p.work_assignment_id}>
                {p.package_no} · {p.package_name}（{MODEL[p.delivery_model] || p.delivery_model}，{de(p.effective_from)} – {p.effective_until ? de(p.effective_until) : '不限'}）</option>)}
            </select></label>
          <label className="cb-wide">备注（可空）<input className="mz-input" value={note} maxLength={300} onChange={e => setNote(e.target.value)} /></label>
          <p className="mz-muted cb-wide">归属后这一班的打卡和当天的草稿工时挂上这段驻场的工作包；工资照常按工时审批。</p>
        </div>
      )}
    </Modal>
  );
}

function SwitchModal({ form, setForm, sw, report, token, toast, onDone }) {
  const set = (k, v) => setForm(f => ({ ...f, [k]: v }));
  const blocking = report?.blocking ?? sw?.report_blocking ?? 0;
  const save = async () => {
    try {
      const s = await api(`${A}/site-access`, { method: 'PUT', token, body: {
        enabled: true, effective_from: form.effective_from || null, placements_added: form.placements_added,
        lawyer_cases_handed_over: form.lawyer_cases_handed_over } });
      toast('「只凭驻场进场」已打开', 'ok'); onDone(s);
    } catch (e) { toast(e.message, 'err'); }
  };
  return (
    <Modal title="打开「只凭驻场进场」" onClose={() => setForm(null)}
      footer={<><button className="mz-btn" onClick={() => setForm(null)}>取消</button><button className="mz-btn mz-btn-p" onClick={save}>确认打开</button></>}>
      <div className="cb-form">
        <p className="cb-wide">打开后：家仓不再放行；有派遣包的现场副仓也不放行（快照、名单、单点登录、没挂工作包的任务）。打卡照样只记录不拦人，不在驻场里的打卡标「待归属」。生效日之前的记录按旧规则。</p>
        {(sw?.required_confirmations || []).map(c => (
          <label key={c.code} className="cb-wide" style={{ flexDirection: 'row', alignItems: 'center', gap: 8 }}>
            <input type="checkbox" checked={!!form[c.code]} onChange={e => set(c.code, e.target.checked)} /> {c.label}
          </label>
        ))}
        <label>生效日（空 = 今天）<input className="mz-input" type="date" value={form.effective_from} onChange={e => set('effective_from', e.target.value)} /></label>
        {blocking > 0 && (
          <p className="cb-wide mz-muted">今天的清单还有 {blocking} 行会被挡住：先给他们补驻场（派遣现场先发点名书）。清单清空后才能打开，不能强行打开；系统按生效日那天的清单检查。</p>
        )}
        <p className="cb-wide mz-muted">打开后从生效日起，系统每小时重跑一次清单：开关之后新出现的挡住行（例如新入职、只有家仓的人）发红色提醒给 HR。</p>
      </div>
    </Modal>
  );
}
