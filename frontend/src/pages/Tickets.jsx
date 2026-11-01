import { useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';
import UserPicker from '../components/UserPicker.jsx';
import { openFeedback } from '../components/Feedback.jsx';
import { openFile } from './PersonnelFile.jsx';

const A = '/api/v1/tickets';
const de = d => (d ? new Date(d).toLocaleString('de-DE', { dateStyle: 'short', timeStyle: 'short' }) : '—');
const BOARD_COLS = [['accepted', 'IT 已接单'], ['in_progress', '处理中'], ['testing', '待验证'], ['done', '最近完成']];
const TAG = { new: '', accepted: 'ok', in_progress: 'warn', waiting: 'warn', testing: 'ok', done: 'ok', rejected: 'bad', duplicate: '' };

/** 工单 / 改进建议 — what people reported from the pages, what IT is doing about it, what shipped. */
export default function Tickets({ token, user }) {
  const toast = useToast();
  const [params, setParams] = useSearchParams();
  const [meta, setMeta] = useState(null);
  const [stats, setStats] = useState(null);
  const tab = params.get('tab') || 'mine';
  const [rows, setRows] = useState(null);
  const [q, setQ] = useState('');
  const [status, setStatus] = useState('');
  const [open, setOpen] = useState(null);
  const setTab = t => setParams(t === 'mine' ? {} : { tab: t });
  const load = () => { setRows(null); api(`${A}?scope=${tab}&${new URLSearchParams({ ...(q && { q }), ...(status && { status }) })}`, { token }).then(setRows).catch(e => toast(e.message, 'err')); };
  const loadStats = () => api(`${A}/stats`, { token }).then(setStats).catch(() => {});
  useEffect(() => { api(`${A}/meta`, { token }).then(setMeta).catch(e => toast(e.message, 'err')); loadStats(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  // deep links: ?open=<id> opens one ticket (from 待办中心); ?new=1&kind=&title=&body= opens the 反馈 / 工单 window prefilled (from 问题监控「转工单」)
  useEffect(() => {
    if (params.get('open')) setOpen(Number(params.get('open')));
    if (params.get('new') === '1') {
      const detail = { kind: params.get('kind') || 'bug', title: params.get('title') || '', body: params.get('body') || '' };
      const next = new URLSearchParams(params);
      ['new', 'kind', 'title', 'body'].forEach(k => next.delete(k));
      setParams(next, { replace: true });
      setTimeout(() => openFeedback(detail), 0);
    }
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { const t = setTimeout(load, q ? 300 : 0); return () => clearTimeout(t); }, [tab, q, status]); // eslint-disable-line react-hooks/exhaustive-deps
  const board = useMemo(() => Object.fromEntries(BOARD_COLS.map(([k]) => [k, (rows || []).filter(r => r.status === k)])), [rows]);
  if (!meta || !stats) return <Loading />;
  const isIT = meta.is_handler;
  const steps = [
    { label: '提出', sub: `我的进行中 ${stats.mine_open}`, state: 'done', help: '每个页面右下角「反馈 / 工单」：选类型、一句话 + 具体情况，系统自动带上页面、浏览器和最近的接口错误。截图拖进去。' },
    { label: 'IT 接单', sub: stats.new ? `${stats.new} 条待接${stats.stale_new ? `，${stats.stale_new} 条超过 3 天` : ''}` : '没有待接', state: stats.stale_new ? 'bad' : stats.new ? 'cur' : 'done', help: 'IT（管理员）在「全部」里打开 → 接单、定优先级和计划月份；重复的合并；不做的写明原因。3 天内必须有回应。' },
    { label: '处理中', sub: `${stats.by_status.in_progress || 0} 条`, n: stats.by_status.in_progress || 0, state: stats.by_status.in_progress ? 'cur' : 'done', help: 'IT 开发 / 修数据；需要补充时状态改为「等提出人补充」，提出人在评论里回答即可回到接单。「导出给开发」把待办变成 Markdown 交给开发会话。' },
    { label: '待验证', sub: `${stats.testing} 条`, n: stats.testing, state: stats.testing ? 'cur' : 'done', help: '改好后提出人收到消息，到自己的工单点「确认完成」或「退回」。' },
    { label: '完成 · 上看板', sub: stats.median_cycle_days != null ? `最近中位 ${stats.median_cycle_days} 天` : '', state: 'done', help: '完成的进「改进看板」，所有人都能看到做了什么；需求可以 👍 投票，票多的先做。' },
  ];
  const act = async (fn, ok) => { try { await fn(); if (ok) toast(ok, 'ok'); load(); loadStats(); } catch (e) { toast(e.message, 'err'); } };
  return (
    <div className="mz">
      <div className="mz-head"><div><div className="mz-title">工单 / 改进建议</div>
        <div className="mz-sub">用的时候发现问题就提——故障、优化、新功能、数据问题；IT 接单处理，提出人验证，改进看板人人可见。</div></div></div>
      <ProcessGuide title="工单的流程" page="工单 / 改进建议" path="/tickets" token={token} steps={steps} jamAt={8}
        facts={{ 进行中: stats.open, 待接单: stats.new, 处理中: stats.by_status.in_progress || 0, 待验证: stats.testing, 已完成: stats.by_status.done || 0 }} />
      <div className="tb">{[['mine', '我的工单'], ...(isIT ? [['all', '全部（IT）']] : []), ['board', '改进看板']].map(([k, l]) => <button key={k} className={`tbn ${tab === k ? 'on' : ''}`} onClick={() => setTab(k)}>{l}</button>)}</div>
      {tab !== 'board' && (
        <div className="mz-card">
          <div className="cb-actions">
            <input className="mz-input" placeholder="搜标题、内容、编号…" value={q} onChange={e => setQ(e.target.value)} style={{ width: 240 }} />
            <select className="mz-select" value={status} onChange={e => setStatus(e.target.value)}><option value="">全部状态</option><option value={meta.open_statuses.join(',')}>进行中</option>{Object.entries(meta.statuses).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select>
            <span className="mz-grow" />
            {isIT && <button className="mz-btn" onClick={() => openFile(`${A}/export.md?status=new,accepted,in_progress`, token).catch(e => toast(e.message, 'err'))}>导出给开发（Markdown）</button>}
          </div>
          {!rows ? <Loading /> : !rows.length ? <div className="mz-empty">{tab === 'mine' ? '你还没有提过工单——每个页面右下角「反馈 / 工单」' : '没有工单'}</div> : (
            <div className="mz-scroll" style={{ marginTop: 10 }}><table className="ws-t" style={{ width: '100%' }}>
              <thead><tr><th>编号</th><th>类型</th><th>标题</th><th>页面</th><th>提出人</th><th>优先级</th><th>状态</th><th>👍</th><th>提出</th><th /></tr></thead>
              <tbody>{rows.map(r => (
                <tr key={r.id} style={{ cursor: 'pointer' }} onClick={() => setOpen(r.id)}>
                  <td className="mz-muted">{r.ticket_no}</td><td>{r.kind_label}</td><td style={{ whiteSpace: 'normal', fontWeight: 500 }}>{r.title}</td>
                  <td className="mz-muted">{r.page_label || r.page_path || '—'}</td><td>{r.requester_display || r.requester}</td>
                  <td><span className={`mj-tag ${['urgent', 'high'].includes(r.priority) ? 'bad' : ''}`}>{r.priority_label}</span></td>
                  <td><span className={`mj-tag ${TAG[r.status] || ''}`}>{r.status_label}</span></td><td>{r.votes}</td>
                  <td className="mz-muted">{de(r.created_at)}{r.age_days >= 3 && r.status === 'new' ? <div className="mj-tag bad">{r.age_days} 天未接</div> : null}</td>
                  <td><button className="mz-btn mz-btn-s" onClick={e => { e.stopPropagation(); setOpen(r.id); }}>打开</button></td>
                </tr>
              ))}</tbody>
            </table></div>
          )}
        </div>
      )}
      {tab === 'board' && (!rows ? <Loading /> : (
        <div className="tk-kanban">
          {BOARD_COLS.map(([k, l]) => (
            <div key={k} className="tk-col"><h4><span>{l}</span><span>{board[k].length}</span></h4>
              {board[k].slice(0, 30).map(r => (
                <div key={r.id} className="tk-card" onClick={() => setOpen(r.id)}>
                  <b>{r.title}</b><span className="mz-muted">{r.kind_label} · {r.planned_for ? `计划 ${r.planned_for} · ` : ''}👍 {r.votes}</span>
                  <div style={{ marginTop: 4 }}><button type="button" className={`mz-btn mz-btn-s${r.voted ? ' mz-btn-p' : ''}`} onClick={e => { e.stopPropagation(); act(() => api(`${A}/${r.id}/vote`, { method: 'POST', token })); }}>{r.voted ? '已 +1' : '+1 我也要'}</button></div>
                </div>
              ))}
              {!board[k].length && <div className="mz-muted">—</div>}
            </div>
          ))}
        </div>
      ))}
      {open && <Detail id={open} token={token} user={user} meta={meta} toast={toast} onClose={() => setOpen(null)} onChanged={() => { load(); loadStats(); }} />}
    </div>
  );
}

function Detail({ id, token, user, meta, toast, onClose, onChanged }) {
  const [t, setT] = useState(null);
  const [text, setText] = useState('');
  const [edit, setEdit] = useState({});
  const load = () => api(`${A}/${id}`, { token }).then(x => { setT(x); setEdit({ priority: x.priority, assignees: x.assignees || [], planned_for: x.planned_for || '', resolution: x.resolution || '' }); }).catch(e => toast(e.message, 'err'));
  useEffect(() => { load(); }, [id]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!t) return <Modal title="工单" onClose={onClose}><Loading /></Modal>;
  const isIT = meta.is_handler, mine = t.requester === user?.username;
  const put = async (body, ok) => { try { await api(`${A}/${id}`, { method: 'PUT', token, body }); toast(ok || '已更新', 'ok'); load(); onChanged(); } catch (e) { toast(e.message, 'err'); } };
  const comment = async () => { if (text.trim().length < 1) return; try { await api(`${A}/${id}/comments`, { method: 'POST', token, body: { body: text } }); setText(''); load(); onChanged(); } catch (e) { toast(e.message, 'err'); } };
  const flow = ['new', 'accepted', 'in_progress', 'testing', 'done'];
  return (
    <Modal title={`${t.ticket_no} · ${t.kind_label}`} onClose={onClose} wide
      footer={<>
        {mine && t.status === 'testing' && <><button className="mz-btn mz-btn-p" onClick={() => put({ status: 'done', note: '提出人验证通过' }, '已确认完成')}>确认完成</button><button className="mz-btn" onClick={() => { const n = window.prompt('哪里还不对？'); if (n) put({ status: 'accepted', note: n }, '已退回 IT'); }}>退回</button></>}
        {isIT && t.status === 'new' && <button className="mz-btn mz-btn-p" onClick={() => put({ status: 'accepted' }, '已接单')}>接单</button>}
        {isIT && ['accepted', 'waiting'].includes(t.status) && <button className="mz-btn mz-btn-p" onClick={() => put({ status: 'in_progress' })}>开始处理</button>}
        {isIT && ['accepted', 'in_progress'].includes(t.status) && <button className="mz-btn" onClick={() => { const n = window.prompt('需要提出人补充什么？'); if (n) put({ status: 'waiting', note: n }); }}>要补充</button>}
        {isIT && t.status === 'in_progress' && <button className="mz-btn mz-btn-p" onClick={() => { const n = window.prompt('改了什么？（提出人会看到）', edit.resolution); if (n != null) put({ status: 'testing', resolution: n, note: n }, '已交提出人验证'); }}>交验证</button>}
        {isIT && !['done', 'rejected', 'duplicate'].includes(t.status) && <><button className="mz-btn" onClick={() => { const n = window.prompt('为什么不做？（提出人会看到）'); if (n) put({ status: 'rejected', resolution: n }); }}>不做</button><button className="mz-btn" onClick={() => { const n = window.prompt('和哪个工单重复？'); if (n) put({ status: 'duplicate', resolution: `重复：${n}` }); }}>重复</button></>}
        <span className="mz-grow" /><button className="mz-btn" onClick={onClose}>关闭</button></>}>
      <div className="cb-actions" style={{ marginBottom: 8 }}>
        {flow.map((s, i) => <span key={s} className={`mj-tag ${flow.indexOf(t.status) >= i && !['rejected', 'duplicate'].includes(t.status) ? 'ok' : ''}`}>{meta.statuses[s]}</span>)}
        {['waiting', 'rejected', 'duplicate'].includes(t.status) && <span className={`mj-tag ${t.status === 'waiting' ? 'warn' : 'bad'}`}>{t.status_label}</span>}
      </div>
      <h3 style={{ margin: '4px 0' }}>{t.title}</h3>
      <div className="mz-muted" style={{ marginBottom: 8 }}>{t.requester_display || t.requester}（{t.requester_role}）· {de(t.created_at)} · 页面 {t.page_label || '—'} <code>{t.page_path}</code> · 👍 {t.votes}{t.assignees?.length ? <span data-no-i18n> · 处理人 {t.assignees.join('、')}</span> : null}</div>
      <div style={{ whiteSpace: 'pre-wrap', fontSize: 13, lineHeight: 1.7 }} data-no-i18n>{t.description}</div>
      {!!t.attachments.length && <div className="cb-actions" style={{ marginTop: 6 }}>{t.attachments.map(a => <button key={a.file_id} className="mz-btn mz-btn-s" onClick={() => openFile(`${A}/files/${a.file_id}`, token).catch(e => toast(e.message, 'err'))}>📎 {a.filename}</button>)}</div>}
      {t.context && (t.context.browser || t.context.last_error) && <div className="fb-ctx" style={{ marginTop: 8 }} data-no-i18n>{t.context.browser}{t.context.screen ? ` · ${t.context.screen}` : ''}{t.context.last_error ? ` · 最近接口错误：${t.context.last_error}` : ''}</div>}
      {t.resolution && <div className="pm-checks" style={{ marginTop: 8 }}><li className={t.status === 'rejected' ? 'bad' : 'ok'}>IT：{t.resolution}</li></div>}
      {isIT && (
        <div className="cb-form" style={{ marginTop: 10 }}>
          <label>优先级<select className="mz-select" value={edit.priority} onChange={e => setEdit(p => ({ ...p, priority: e.target.value }))}>{Object.entries(meta.priorities).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
          <label>计划（月份 / 版本）<input className="mz-input" value={edit.planned_for} onChange={e => setEdit(p => ({ ...p, planned_for: e.target.value }))} placeholder="2026-11" /></label>
          <label className="cb-wide">处理人（IT 同事，可多选；交给谁，谁就收到消息并在「我的工单」里看到）
            <UserPicker token={token} value={edit.assignees} onChange={assignees => setEdit(p => ({ ...p, assignees }))} roles={['admin']} max={5} placeholder="输入姓名，从 IT 同事里选" /></label>
          <div style={{ alignSelf: 'end' }}><button className="mz-btn mz-btn-s" onClick={() => put({ priority: edit.priority, planned_for: edit.planned_for || null, assignees: edit.assignees }, '已保存')}>保存</button></div>
        </div>
      )}
      <h4 style={{ margin: '14px 0 6px' }}>讨论</h4>
      {t.comments.map(c => <div key={c.id} className={`tk-comment ${c.kind}`} data-no-i18n><b>{c.author_display || c.author}</b> <span className="mz-muted">{de(c.created_at)}</span><div>{c.body}</div></div>)}
      {(mine || isIT) && <div className="cb-actions"><input className="mz-input mz-grow" value={text} onChange={e => setText(e.target.value)} placeholder={t.status === 'waiting' && mine ? '回答 IT 的问题（会自动回到接单）' : '写评论…'} onKeyDown={e => e.key === 'Enter' && comment()} /><button className="mz-btn" onClick={comment}>发送</button></div>}
    </Modal>
  );
}
