import { useCallback, useEffect, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { useLang } from '../context/LangContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import { formatDate, formatDateTime } from '../i18n/locale.js';

/** 智能体 (F-48, owner 2026-11-20/21: 「整几个智能体，自己去沟通安排有些事他们内部解决一下，不要等我们一个个去发现」 — 「在这个系统
 *  内部整」). A few agents look at the system every hour (services/agents.py): what they find goes to the agent it
 *  belongs to and to the person who has to act, up the line when nobody does, and closes itself when the situation is
 *  gone. People see here what waits for them and say 我来处理 / 处理好了 / 暂不处理. */

const A = '/api/v1/agents';
const VIEWS = [['mine', '交给我的'], ['decisions', '要决定的'], ['open', '全部进行中'], ['closed', '已结束']];
const SEVERITY = { high: ['紧急', 'var(--rd, #c0392b)'], medium: ['一般', 'var(--og, #ea580c)'], low: ['不急', 'var(--tx3)'] };
const EVENT = {
  found: '发现', handed: '交接', asked: '交给', skipped: '没人可找', reminded: '提醒', escalated: '往上交', claimed: '认领',
  done: '说办好了', recorded: '登记', still_there: '复查：还在', dismissed: '暂不处理', reopened: '重新打开', resolved: '结束', changed: '情况有变',
};
const STATUS = { open: '进行中', resolved: '已结束', dismissed: '暂不处理' };

function Dot({ color }) {
  return <span aria-hidden="true" style={{ display: 'inline-block', width: 9, height: 9, borderRadius: 9, background: color, flex: '0 0 auto' }} />;
}

function AgentCard({ agent, canManage, onPause, lang }) {
  return (
    <section className="mz-card" style={{ padding: 14, display: 'grid', gap: 8, borderTop: `3px solid ${agent.color}`, opacity: agent.paused ? 0.6 : 1 }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
        <b style={{ display: 'flex', alignItems: 'center', gap: 6 }}><Dot color={agent.color} />{agent.name}</b>
        {agent.paused && <span className="mz-tag">已暂停</span>}
      </div>
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
        <span className="mz-tag">{`进行中 ${agent.open}`}</span>
        {agent.decisions > 0 && <span className="mz-tag" style={{ color: 'var(--ac)' }}>{`要决定 ${agent.decisions}`}</span>}
        {agent.overdue > 0 && <span className="mz-tag" style={{ color: 'var(--rd, #c0392b)' }}>{`已到期 ${agent.overdue}`}</span>}
      </div>
      {/* what it watches, folded: the list of things below is what people come here for */}
      <details style={{ fontSize: 12 }}>
        <summary className="mz-muted" style={{ cursor: 'pointer' }}>盯着：</summary>
        <ul style={{ margin: '2px 0 0', paddingInlineStart: 18 }}>{agent.watches.map(w => <li key={w}>{w}</li>)}</ul>
        <div style={{ marginTop: 4 }}><span className="mz-muted">找谁：</span>{agent.asks}</div>
      </details>
      <div className="mz-muted" style={{ fontSize: 11 }}>
        {agent.last_run ? <>上次巡查 <bdi>{formatDateTime(agent.last_run, lang)}</bdi></> : '还没巡查过'}
        {agent.failed_checks.length > 0 && <div style={{ color: 'var(--rd, #c0392b)' }}>{`有 ${agent.failed_checks.length} 项检查出错，系统自检智能体已交给管理员`}</div>}
      </div>
      {canManage && <button type="button" className="mz-btn mz-btn-s" onClick={() => onPause(agent)}>{agent.paused ? '恢复' : '暂停'}</button>}
    </section>
  );
}

/** 登记已办: the statutory step behind an item (reported, offered, not needed because …), kept in the register so the agent
 *  knows (services/statutory.py). Only HR and the administrator get `record` from the server. */
function RecordForm({ form, busy, onSave }) {
  const today = new Date().toLocaleDateString('sv-SE');
  const [day, setDay] = useState(today);
  const [outcome, setOutcome] = useState(form.outcomes[0].key);
  const [note, setNote] = useState('');
  const [chosen, setChosen] = useState([]);
  const needsNote = form.outcomes.find(o => o.key === outcome)?.note_required;
  const ready = day && day <= today && (!needsNote || note.trim().length >= 5) && (!form.people || chosen.length > 0);
  return (
    <div className="mz-card" style={{ padding: 10, display: 'grid', gap: 8 }}>
      <div className="mz-muted" style={{ fontSize: 12 }}>办好的手续记在这里，以后检查时拿得出来。不要写病情、诊断或体检结果。</div>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
        <label className="mz-muted" style={{ fontSize: 12 }}>办理日期<input className="mz-input" style={{ marginInlineStart: 6 }} type="date" max={today} value={day} onChange={e => setDay(e.target.value)} /></label>
        <label className="mz-muted" style={{ fontSize: 12 }}>办理结果<select className="mz-select" style={{ marginInlineStart: 6 }} value={outcome} onChange={e => setOutcome(e.target.value)}>
          {form.outcomes.map(o => <option key={o.key} value={o.key}>{o.label}</option>)}
        </select></label>
      </div>
      {form.people && <div style={{ display: 'grid', gap: 4, maxHeight: 220, overflowY: 'auto', fontSize: 13 }}>
        <label style={{ display: 'flex', gap: 6 }}><input type="checkbox" checked={chosen.length === form.people.length}
          onChange={e => setChosen(e.target.checked ? form.people.map(p => p.id) : [])} />全选</label>
        {form.people.map(p => <label key={p.id} style={{ display: 'flex', gap: 6 }}><input type="checkbox" checked={chosen.includes(p.id)}
          onChange={e => setChosen(e.target.checked ? [...chosen, p.id] : chosen.filter(i => i !== p.id))} /><bdi>{p.name}</bdi></label>)}
      </div>}
      <input className="mz-input" maxLength={500} placeholder={needsNote ? '说明（必填：为什么不用报）' : '说明（可不填）'} value={note} onChange={e => setNote(e.target.value)} />
      <div><button type="button" className="mz-btn mz-btn-primary mz-btn-s" disabled={busy || !ready}
        onClick={() => onSave({ done_on: day, outcome, note: note.trim(), employee_ids: chosen })}>登记</button></div>
    </div>
  );
}

function ItemModal({ id, token, toast, onClose, lang }) {
  const navigate = useNavigate();
  const [d, setD] = useState(null);
  const [mode, setMode] = useState(null);           // 'record' | 'done' | 'dismiss'
  const [note, setNote] = useState('');
  const [days, setDays] = useState(14);
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => api(`${A}/items/${id}`, { token }).then(setD).catch(e => { toast(e.message, 'err'); onClose(); }), [id, token]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { load(); }, [load]);
  const act = async (path, body, message) => {
    setBusy(true);
    try {
      const out = await api(`${A}/items/${id}/${path}`, { method: 'POST', token, body });
      toast(path === 'done' ? (out.status === 'open' ? '智能体复查了：情况还在' : '智能体复查了：已经结束') : message, path === 'done' && out.status === 'open' ? 'err' : 'ok');
      setMode(null); setNote('');
      await load();
    } catch (e) { toast(e.message, 'err'); } finally { setBusy(false); }
  };
  if (d === null) return <Modal title="智能体" onClose={onClose} wide><Loading /></Modal>;
  const [sev, sevColor] = SEVERITY[d.severity] || SEVERITY.medium;
  const open = d.status === 'open';
  return (
    <Modal title={d.kind === 'decision' ? '要你决定' : '要办的事'} onClose={onClose} wide>
      <div style={{ display: 'grid', gap: 12 }}>
        <div>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 6 }}>
            <span className="mz-tag" style={{ color: sevColor }}>{sev}</span>
            <span className="mz-tag">{d.found_by !== d.agent ? <>{d.found_by_name} → {d.agent_name}</> : d.agent_name}</span>
            <span className="mz-tag">{STATUS[d.status] || d.status}</span>
            {d.warehouse_code && <span className="mz-tag"><bdi>{d.warehouse_code}</bdi></span>}
          </div>
          <b style={{ fontSize: 15 }}>{d.title}</b>
          {d.detail && <div style={{ whiteSpace: 'pre-wrap', fontSize: 13, marginTop: 6 }}>{d.detail}</div>}
        </div>
        {open && <div className="mz-hint">
          现在等：<bdi>{d.waits_for || '—'}</bdi>{d.due_at && <>{' · '}<span style={d.overdue ? { color: 'var(--rd, #c0392b)' } : null}>{`期限 ${formatDate(d.due_at, lang)}`}</span></>}
          {d.claimed_by && <>{' · '}<bdi>{d.claimed_by}</bdi> 在处理</>}
        </div>}
        {!open && d.resolution && <div className="mz-hint">{d.resolution}</div>}
        {open && <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          {d.href && <button type="button" className="mz-btn mz-btn-primary mz-btn-s" onClick={() => navigate(d.href)}>去处理</button>}
          {!d.claimed_by && <button type="button" className="mz-btn mz-btn-s" disabled={busy} onClick={() => act('claim', undefined, '好的，这件事暂时不往上交')}>我来处理</button>}
          {d.record ? <button type="button" className="mz-btn mz-btn-s" disabled={busy} onClick={() => setMode(mode === 'record' ? null : 'record')}>登记已办</button>
            : <button type="button" className="mz-btn mz-btn-s" disabled={busy} onClick={() => setMode(mode === 'done' ? null : 'done')}>处理好了</button>}
          <button type="button" className="mz-btn mz-btn-s" disabled={busy} onClick={() => setMode(mode === 'dismiss' ? null : 'dismiss')}>{d.kind === 'decision' ? '已决定' : '暂不处理'}</button>
        </div>}
        {open && d.record && mode === 'record' && <RecordForm form={d.record} busy={busy} onSave={body => act('record', body, '已登记')} />}
        {open && mode === 'done' && <div className="mz-card" style={{ padding: 10, display: 'grid', gap: 8 }}>
          <div className="mz-muted" style={{ fontSize: 12 }}>智能体会马上复查：情况不在了就结束这件事，还在的话会告诉你。</div>
          <input className="mz-input" maxLength={500} placeholder="说明（可不填）" value={note} onChange={e => setNote(e.target.value)} />
          <div><button type="button" className="mz-btn mz-btn-primary mz-btn-s" disabled={busy} onClick={() => act('done', { note })}>让智能体复查</button></div>
        </div>}
        {open && mode === 'dismiss' && <div className="mz-card" style={{ padding: 10, display: 'grid', gap: 8 }}>
          <div className="mz-muted" style={{ fontSize: 12 }}>{d.kind === 'decision' ? '写下你的决定。到期后情况还在，智能体会重新打开并把你的决定附上。' : '写下为什么现在不处理。到期后情况还在，智能体会重新打开。'}</div>
          <input className="mz-input" maxLength={300} placeholder={d.kind === 'decision' ? '决定（必填）' : '原因（必填）'} value={note} onChange={e => setNote(e.target.value)} />
          <label className="mz-muted" style={{ fontSize: 12 }}>{'几天内不再提：'}<input className="mz-input" type="number" min={1} max={90} style={{ width: 80, marginInlineStart: 6 }} value={days} onChange={e => setDays(e.target.value)} /></label>
          <div><button type="button" className="mz-btn mz-btn-primary mz-btn-s" disabled={busy || note.trim().length < 2} onClick={() => act('dismiss', { reason: note.trim(), days: Number(days) || 14 }, '已记下')}>记下</button></div>
        </div>}
        <div>
          <b style={{ fontSize: 13 }}>来龙去脉</b>
          <ol style={{ margin: '6px 0 0', paddingInlineStart: 18, display: 'grid', gap: 4, fontSize: 12 }}>
            {d.events.map((e, i) => (
              <li key={i}><span className="mz-muted"><bdi>{formatDateTime(e.at, lang)}</bdi> · {EVENT[e.kind] || e.kind}</span> — {e.text}</li>
            ))}
          </ol>
        </div>
      </div>
    </Modal>
  );
}

export default function AgentsCenter({ token }) {
  const toast = useToast();
  const { lang } = useLang();
  const location = useLocation();
  const navigate = useNavigate();
  const params = new URLSearchParams(location.search);
  const opened = Number(params.get('open')) || null;          // 待办中心 and the messages link here
  const [view, setView] = useState(params.get('view') || 'mine');
  const [agent, setAgent] = useState('');
  const [board, setBoard] = useState(null);
  const [rows, setRows] = useState(null);
  const [running, setRunning] = useState(false);
  const loadBoard = useCallback(() => api(A, { token }).then(setBoard).catch(e => toast(e.message, 'err')), [token]); // eslint-disable-line react-hooks/exhaustive-deps
  const loadRows = useCallback(() => api(`${A}/items?view=${view}${agent ? `&agent=${agent}` : ''}`, { token }).then(setRows)
    .catch(e => { setRows([]); toast(e.message, 'err'); }), [token, view, agent]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { loadBoard(); }, [loadBoard]);
  useEffect(() => { loadRows(); }, [loadRows]);
  const show = id => navigate(id ? `/agents?open=${id}` : '/agents', { replace: true });
  const pause = async a => {
    try { await api(`${A}/${a.key}/pause`, { method: 'PUT', token, body: { paused: !a.paused } }); loadBoard(); } catch (e) { toast(e.message, 'err'); }
  };
  const runNow = async () => {
    setRunning(true);
    try {
      const out = await api(`${A}/run`, { method: 'POST', token });
      toast(`巡查完了：新发现 ${out.new} 件，自己结束 ${out.resolved} 件，往上交 ${out.escalated} 件`, out.failed.length ? 'err' : 'ok');
      loadBoard(); loadRows();
    } catch (e) { toast(e.message, 'err'); } finally { setRunning(false); }
  };
  if (board === null) return <Loading />;
  const counts = { mine: board.summary.mine, decisions: board.summary.decisions, open: board.summary.open };
  return (
    <div className="mz">
      <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: 14, flexWrap: 'wrap', gap: 10 }}>
        <div style={{ maxWidth: 780 }}>
          <h2 style={{ margin: 0 }}>智能体</h2>
          <div className="tm" style={{ marginTop: 6 }}>几个智能体每小时把系统看一遍，各管一块：发现的事交给管这件事的智能体和该办的人，到期没人办就往上一级交，情况不在了自己结束。需要决定的事只交给人，它们自己不改任何记录。</div>
        </div>
        {board.can_manage && <button type="button" className="mz-btn mz-btn-primary mz-btn-s" disabled={running} onClick={runNow}>{running ? '正在巡查…' : '马上巡一遍'}</button>}
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(200px, 1fr))', gap: 10, marginBottom: 12 }}>
        {board.agents.map(a => <AgentCard key={a.key} agent={a} canManage={board.can_manage} onPause={pause} lang={lang} />)}
      </div>
      <details className="mz-card" style={{ padding: '10px 14px', marginBottom: 14 }}>
        <summary style={{ cursor: 'pointer', fontSize: 13 }}>智能体自己能做什么、不能做什么</summary>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: 12, marginTop: 8, fontSize: 12 }}>
          <div><b>自己做</b><ul style={{ margin: '4px 0 0', paddingInlineStart: 18 }}>{board.may.map(t => <li key={t}>{t}</li>)}</ul></div>
          <div><b>从不做</b><ul style={{ margin: '4px 0 0', paddingInlineStart: 18 }}>{board.never.map(t => <li key={t}>{t}</li>)}</ul></div>
        </div>
      </details>
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center', marginBottom: 10 }}>
        {VIEWS.map(([key, label]) => (
          <button key={key} type="button" className={`fb ${view === key ? 'on' : ''}`} onClick={() => setView(key)}>
            {label}{counts[key] !== undefined && <span className="mz-muted">{` ${counts[key]}`}</span>}
          </button>
        ))}
        <select className="mz-select" style={{ marginInlineStart: 'auto', width: 'auto' }} value={agent} onChange={e => setAgent(e.target.value)}>
          <option value="">全部智能体</option>
          {board.agents.map(a => <option key={a.key} value={a.key}>{a.name}</option>)}
        </select>
      </div>
      {rows === null ? <Loading /> : rows.length === 0 ? (
        <div className="mz-empty">{view === 'mine' ? '现在没有交给你的事。' : view === 'decisions' ? '现在没有要决定的事。' : view === 'closed' ? '还没有结束的事。' : '现在没有进行中的事。'}</div>
      ) : (
        <div style={{ overflowX: 'auto' }}><table className="mz-table" style={{ width: '100%' }}>
          <thead><tr><th /><th>什么事</th><th>智能体</th><th>{view === 'closed' ? '结果' : '等谁'}</th><th>{view === 'closed' ? '结束' : '期限'}</th><th /></tr></thead>
          <tbody>{rows.map(row => {
            const [sev, color] = SEVERITY[row.severity] || SEVERITY.medium;
            return (
              <tr key={row.id} data-agent={row.agent}>
                <td title={sev}><Dot color={color} /></td>
                <td style={{ minWidth: 260 }}>{row.kind === 'decision' && <span className="mz-tag" style={{ color: 'var(--ac)', marginInlineEnd: 6 }}>要决定</span>}{row.title}</td>
                <td style={{ whiteSpace: 'nowrap', fontSize: 12 }}>{row.found_by !== row.agent ? <>{row.found_by_name} → {row.agent_name}</> : row.agent_name}</td>
                <td style={{ fontSize: 12 }}>{view === 'closed' ? (row.resolution || STATUS[row.status]) : <>{row.waits_for}{row.claimed_by && <div className="mz-muted"><bdi>{row.claimed_by}</bdi> 在处理</div>}</>}</td>
                <td style={{ whiteSpace: 'nowrap', fontSize: 12, color: row.overdue ? 'var(--rd, #c0392b)' : undefined }}>
                  <bdi>{formatDate(view === 'closed' ? row.resolved_at : row.due_at, lang)}</bdi>{row.overdue && <div>已到期</div>}</td>
                <td><button type="button" className="mz-btn mz-btn-s" onClick={() => show(row.id)}>{row.status === 'open' ? '办理' : '查看'}</button></td>
              </tr>
            );
          })}</tbody>
        </table></div>
      )}
      {opened && <ItemModal id={opened} token={token} toast={toast} lang={lang} onClose={() => { show(null); loadRows(); loadBoard(); }} />}
    </div>
  );
}
