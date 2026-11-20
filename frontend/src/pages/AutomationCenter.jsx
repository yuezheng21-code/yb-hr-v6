import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { BellRing, Check, Clock3, Database, FileJson, GitCompareArrows, ListTodo, MessageSquareText, Pause, Play,
  ShieldCheck, Terminal, UserCheck, Workflow } from 'lucide-react';
import { useLang } from '../context/LangContext.jsx';
import { api } from '../services/api.js';
import { formatDateTime, formatNumber } from '../i18n/locale.js';
import { uiText as ui } from '../i18n/uiText.js';
import '../styles/workflow.css';

// T-20 流程画布：每个流程一张画布——上排是自动检查（定时触发 → 读取来源 → 权限复核 → 状态比对 → 生成跟进 → 站内提醒），
// 下排是原业务流程各阶段的件数（人工处理）。件数只来自本人有权查看的记录（/templates/{t}/flow），不显示原始读取数。
export const WORKFLOWS = {
  first_attendance: { title: '首次未到岗跟进', path: '/employees', source: '人事已登记的案件', description: '跟进人事已登记的案件；缺打卡不会自动判定未到岗。' },
  clock_cases: { title: '工时异常跟进', path: '/clock-cases', source: '已登记的工时案件', description: '跟进工时更正案件；结算与工资仍通过原业务入口处理。' },
  materials: { title: '物料申请跟进', path: '/admin-flows', source: '已提交的物料申请', description: '跟进物料申请及审批进度，保留区域运营与行政的处理职责。' },
  onboarding_docs: { title: '入职材料跟进', path: '/onboarding-docs', source: '已发出清单的入职材料', description: '跟进新人的入职材料：等本人提交、等人事核对；提醒本人由入职材料流程按日期自动发出。' },
};
export const STAGES = { verifying: '核实中', contacting: '联系中', awaiting_evidence: '等待补件', hr_review: '人事审核', resolved: '案件已结案', open: '待复核', waiting_policy: '待处理规则确认', rejected: '已拒绝', withdrawn: '已撤回', returned: '已退回', regional_review: '区域审批', operations_forward: '运营转交', admin_processing: '行政办理', completed: '流程已完成', collecting: '等本人提交', checking: '等人事核对', complete: '材料已齐', cancelled: '已取消' };

// the canvas data of one workflow did not load (its /flow request failed): say so instead of looking like "never run"
const LOAD_FAILED = '这个流程的运行数据没有加载出来，请点「刷新」再试。';

function status(rule) {
  if (rule.last_result === 'failed') return ['bad', '上次检查失败'];
  if (rule.last_result === 'access_revoked') return ['warn', '权限变化，流程已暂停'];
  return rule.enabled ? ['on', '已开启 · 每小时检查'] : ['off', '已暂停'];
}

function Node({ icon: Icon, label, sub, state = 'idle', count, terminal, index, to, lang }) {
  const body = <>
    <span className="wf-node-box" aria-hidden="true">
      <Icon size={24} strokeWidth={1.7} />
      {count != null && <span className="wf-count"><bdi>{formatNumber(count, lang)}</bdi></span>}
      {(state === 'done' || state === 'failed') && <span className="wf-mark">{state === 'done' ? <Check size={12} strokeWidth={3} /> : '!'}</span>}
    </span>
    <div><div className="wf-label">{label}</div>{sub && <div className="wf-sub"><bdi>{sub}</bdi></div>}</div>
  </>;
  const props = { className: 'wf-node', 'data-state': state, 'data-terminal': terminal ? 'true' : 'false', style: { '--i': index } };
  return to ? <Link {...props} to={to}>{body}</Link> : <div {...props}>{body}</div>;
}

function Edge({ chip, live }) {
  return <div className="wf-edge" data-live={live ? 'true' : 'false'} aria-hidden="true">{chip && <span className="wf-chip"><bdi>{chip}</bdi></span>}</div>;
}

function Lane({ nodes, live, className }) {
  const out = [];
  nodes.forEach((node, i) => {
    if (i) out.push(<Edge key={`e${i}`} chip={node.chip} live={live && !node.terminal} />);
    out.push(<Node key={node.key} index={i} {...node} />);
  });
  return <div className={`wf-lane ${className || ''}`} role="list">{out.map((x, i) => <div key={i} role={x.type === Node ? 'listitem' : undefined} style={{ display: 'contents' }}>{x}</div>)}</div>;
}

function story(rule, flow, lang) {
  const last = flow?.runs?.[0];
  const n = value => formatNumber(value ?? 0, lang);
  if (flow?.failed) return [ui(LOAD_FAILED, lang)];
  if (!last) return [ui('这个流程还没有运行记录。开启每小时检查，或点「执行流程」立即检查一次。', lang)];
  const lines = [ui('上次检查：{when}，{trigger}，用时约 {s} 秒。', lang, {
    when: formatDateTime(last.started_at, lang), trigger: ui(last.trigger === 'scheduled' ? '定时' : '手动', lang), s: n(last.seconds) })];
  if (last.result === 'failed') lines.push(ui('这次检查失败，没有保存任何部分结果；可以再执行一次。', lang));
  else if (last.result === 'access_revoked') lines.push(ui('账号权限变化，流程已自动暂停。', lang));
  else {
    lines.push(ui('在你的范围内看到 {visible} 条：新增 {new} 条，状态变化 {updated} 条，未变 {unchanged} 条。', lang,
      { visible: n(last.visible), new: n(last.new), updated: n(last.updated), unchanged: n(last.unchanged) }));
    if (last.closed_skipped) lines.push(ui('已结束的旧记录 {closed} 条，不再跟进。', lang, { closed: n(last.closed_skipped) }));
    lines.push(ui(last.notified ? '有变化，已发一条站内提醒。' : '没有变化，不发提醒。', lang));
  }
  lines.push(ui('原流程里还有 {open} 件等待处理，点下排的阶段进入办理。', lang, { open: n(flow?.open) }));
  return lines;
}

export function WorkflowCard({ rule, flow, busy, running, onToggle, onRun, lang }) {
  const template = WORKFLOWS[rule.template];
  if (!template) return null;
  const last = flow?.runs?.[0];
  const ok = last?.result === 'ok', failed = last && last.result !== 'ok';
  const n = value => formatNumber(value ?? 0, lang);
  const [tone, label] = status(rule);
  const doneOr = cond => (ok && cond ? 'done' : failed ? 'failed' : 'idle');
  const auto = [
    { key: 'trigger', icon: rule.enabled ? Clock3 : Pause, label: ui('定时触发', lang), state: rule.enabled ? 'done' : 'idle',
      sub: ui(rule.enabled ? '每小时一次，也可手动' : '已暂停，可手动执行', lang) },
    { key: 'read', icon: Database, label: ui('读取来源', lang), sub: ui(template.source, lang), state: ok ? 'done' : 'idle',
      chip: last ? ui(last.trigger === 'scheduled' ? '定时' : '手动', lang) : '' },
    { key: 'scope', icon: ShieldCheck, label: ui('权限复核', lang), sub: ui('只保留你有权查看的', lang), state: ok ? 'done' : 'idle',
      chip: ui('分批', lang) },
    { key: 'compare', icon: GitCompareArrows, label: ui('状态比对', lang), sub: ui('和上次检查对比', lang), state: doneOr(true),
      chip: last ? ui('{n} 条可见', lang, { n: n(last.visible) }) : '' },
    { key: 'followup', icon: ListTodo, label: ui('生成跟进', lang), state: doneOr(true),
      sub: last ? ui('新增 {a} · 变化 {b}', lang, { a: n(last.new), b: n(last.updated) }) : ui('只跟进未结束的', lang),
      chip: last ? ui('{n} 条有变化', lang, { n: n((last.new || 0) + (last.updated || 0)) }) : '' },
    { key: 'notify', icon: BellRing, label: ui('站内提醒', lang), state: doneOr(true),
      sub: ui(last ? (last.notified ? '已发一条提醒' : '无变化，不提醒') : '有变化才提醒', lang),
      chip: last ? ui('{n} 条提醒', lang, { n: n(last.notified ? 1 : 0) }) : '' },
  ];
  const stages = (flow?.stages || []).map(stage => ({
    key: stage.key, icon: stage.terminal ? Check : UserCheck, label: ui(STAGES[stage.key] || stage.key, lang),
    sub: ui(stage.terminal ? '已结束' : '人工处理', lang), count: stage.count, terminal: stage.terminal,
    state: stage.terminal ? 'idle' : stage.count ? 'waiting' : 'idle', to: template.path, lang,
  }));
  const live = rule.enabled || running;
  return <article className="wf-shell" data-running={running ? 'true' : 'false'} aria-label={ui(template.title, lang)}>
    <header className="wf-top">
      <div className="wf-title">
        <Workflow size={20} strokeWidth={1.8} aria-hidden="true" />
        <div><h2>{ui(template.title, lang)}</h2><div className="wf-sub">{ui(template.description, lang)}</div></div>
      </div>
      <div className="wf-actions">
        <span className="wf-pill"><span className="wf-dot" data-tone={tone} />{ui(label, lang)}</span>
        <span className="wf-pill">{ui('上次', lang)} <bdi>{rule.last_run_at ? formatDateTime(rule.last_run_at, lang) : ui('尚未检查', lang)}</bdi></span>
        {rule.enabled && rule.next_run_at && <span className="wf-pill">{ui('下次', lang)} <bdi>{formatDateTime(rule.next_run_at, lang)}</bdi></span>}
      </div>
    </header>
    <div className="wf-board">
      <p className="wf-lane-title"><Clock3 size={14} aria-hidden="true" />{ui('自动检查', lang)}</p>
      {/* keyed by the latest run: a new result replays the light-up sequence once */}
      <Lane key={last?.id || 'none'} className="wf-auto wf-replay" live={live} nodes={auto.map(x => ({ ...x, lang }))} />
      <div className="wf-turn" data-live={live ? 'true' : 'false'} aria-hidden="true"><span /></div>
      <p className="wf-lane-title"><UserCheck size={14} aria-hidden="true" />{ui('原业务流程 · 人工处理', lang)}</p>
      {flow?.failed ? <p role="alert" className="wf-sub" style={{ color: 'var(--rd)' }}>{ui(LOAD_FAILED, lang)}</p>
        : stages.length ? <Lane live={false} nodes={stages} /> : <p className="wf-sub">{ui('还没有跟进中的记录。', lang)}</p>}
      {flow?.more_tracked && <p className="wf-sub" style={{ marginTop: 8 }}>{ui('阶段件数只统计最近 300 条跟进。', lang)}</p>}
    </div>
    <div className="wf-actions" style={{ padding: '0 18px 16px' }}>
      <button className="wf-btn wf-btn-primary" disabled={busy || !rule.enabled} onClick={() => onRun(rule)}>
        <Play size={15} aria-hidden="true" />{ui(running ? '执行中…' : '执行流程', lang)}</button>
      <button className="wf-btn" disabled={busy} onClick={() => onToggle(rule)}>{ui(rule.enabled ? '暂停检查' : '开启每小时检查', lang)}</button>
      <Link className="wf-btn" to={template.path}>{ui('进入业务办理', lang)}</Link>
    </div>
    <div className="wf-panels">
      <section className="wf-panel" aria-label={ui('运行说明', lang)}>
        <h3><MessageSquareText size={15} aria-hidden="true" />{ui('运行说明', lang)}</h3>
        <div className="wf-say">{story(rule, flow, lang).map((line, i) => <p key={i}>{line}</p>)}</div>
      </section>
      <section className="wf-panel" aria-label={ui('运行记录', lang)}>
        <h3><Terminal size={15} aria-hidden="true" />{ui('运行记录', lang)}<span className="wf-pill">{ui('最近 {n} 次', lang, { n: n(flow?.runs?.length) })}</span></h3>
        {flow?.runs?.length ? <ol className="wf-log">{flow.runs.map(run => <li key={run.id}>
          <span className="wf-dot" data-tone={run.result === 'ok' ? 'on' : run.result === 'failed' ? 'bad' : 'warn'} />
          <span><b><bdi>#{run.id}</bdi></b> <bdi>{formatDateTime(run.started_at, lang)}</bdi> · {ui(run.trigger === 'scheduled' ? '定时' : '手动', lang)}</span>
          <small>{ui(run.result === 'ok' ? '成功' : run.result === 'failed' ? '失败' : '权限变化，流程已暂停', lang)} · {ui('可见 {v} · 新增 {a} · 变化 {b} · 约 {s} 秒', lang,
            { v: n(run.visible), a: n(run.new), b: n(run.updated), s: n(run.seconds) })}</small>
        </li>)}</ol> : <p className="wf-sub">{ui(flow?.failed ? LOAD_FAILED : '尚未运行', lang)}</p>}
      </section>
      <section className="wf-panel" aria-label={ui('输出', lang)}>
        <h3><FileJson size={15} aria-hidden="true" />{ui('输出', lang)}{last && <span className="wf-pill">{ui(last.result === 'ok' ? '成功' : '失败', lang)}</span>}</h3>
        <dl className="wf-out">
          {[['可见', last?.visible], ['新增', last?.new], ['状态变化', last?.updated], ['未变', last?.unchanged],
            ['已结束跳过', last?.closed_skipped], ['等待处理', flow?.open]].map(([key, value]) => <div key={key} style={{ display: 'contents' }}>
            <dt>{ui(key, lang)}</dt><dd><bdi>{value == null ? '—' : n(value)}</bdi></dd></div>)}
          <dt>{ui('已提醒', lang)}</dt><dd>{last ? ui(last.notified ? '是' : '否', lang) : '—'}</dd>
        </dl>
        <p className="wf-sub" style={{ marginTop: 8 }}>{ui('统计只含你有权查看的记录。', lang)}</p>
      </section>
    </div>
  </article>;
}

export function FollowupCard({ item, lang }) {
  const template = WORKFLOWS[item.template];
  return <article className="wf-item">
    <div><h3>{ui(template?.title || item.template, lang)} · <bdi>{item.ref || `#${item.source_id}`}</bdi></h3>
      <p className="wf-sub" style={{ fontSize: 13, color: 'var(--tx)' }}>{ui(STAGES[item.stage] || item.stage, lang)}</p>
      <p className="wf-sub">{ui(item.terminal ? '原流程已结束' : '等待原流程处理', lang)} · {ui('最近检查', lang)} <bdi>{formatDateTime(item.checked_at, lang)}</bdi></p>
      {item.changed_since_check && <p className="wf-sub" style={{ color: 'var(--cy)' }}>{ui('显示最新业务状态，等待下次检查记录。', lang)}</p>}
    </div>
    <Link className="wf-btn" to={item.href}>{ui('进入业务办理', lang)}</Link>
  </article>;
}

export default function AutomationCenter({ token, user }) {
  const { lang } = useLang();
  const account = useRef({ token, userId: user?.id });
  if (account.current.token !== token || account.current.userId !== user?.id) {
    account.current = { token, userId: user?.id };
  }
  const owner = account.current;
  const [stateOwner, setStateOwner] = useState(owner);
  const [rules, setRules] = useState([]), [items, setItems] = useState([]), [cursor, setCursor] = useState(null);
  const [flows, setFlows] = useState({}), [selected, setSelected] = useState(''), [running, setRunning] = useState('');
  const [loading, setLoading] = useState(true), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const generation = useRef(0), active = useRef(true);
  const isCurrent = useCallback(request => active.current && account.current === owner && request === generation.current, [owner]);
  const refresh = useCallback(async request => {
    if (!isCurrent(request)) return;
    const nextRules = await api('/api/v1/automation/templates', { token });
    if (!isCurrent(request)) return;
    const [data, nextFlows] = await Promise.all([
      nextRules.length ? api('/api/v1/automation/followups', { token }) : { items: [], next_cursor: null },
      Promise.all(nextRules.map(rule => api(`/api/v1/automation/templates/${rule.template}/flow`, { token }).catch(() => ({ failed: true })))),
    ]);
    if (isCurrent(request)) {
      setRules(nextRules); setItems(data.items); setCursor(data.next_cursor);
      setFlows(Object.fromEntries(nextRules.map((rule, i) => [rule.template, nextFlows[i]])));
    }
  }, [token, isCurrent]);
  useEffect(() => {
    active.current = true; setStateOwner(owner); setRules([]); setItems([]); setCursor(null); setFlows({}); setSelected(''); setRunning('');
    setError(''); setLoading(true); setBusy(false);
    const request = ++generation.current;
    refresh(request).catch(() => { if (isCurrent(request)) setError('加载失败，请刷新重试。'); }).finally(() => { if (isCurrent(request)) setLoading(false); });
    return () => { active.current = false; generation.current++; };
  }, [refresh, isCurrent, owner]);
  async function change(rule, run) {
    if (busy || !active.current || account.current !== owner) return;
    const request = ++generation.current;
    setBusy(true); setError(''); if (run) setRunning(rule.template);
    try {
      await api(`/api/v1/automation/templates/${rule.template}${run ? '/run' : ''}`, { token,
        method: run ? 'POST' : 'PUT', body: run ? { expected_version: rule.version } : { enabled: !rule.enabled, expected_version: rule.version } });
      if (isCurrent(request)) await refresh(request);
    } catch (err) {
      if (!isCurrent(request)) return;
      // 409: the hourly scheduler (or another tab) just checked or changed this workflow — reload, then ask again
      if (err?.status === 409) {
        try { await refresh(request); } catch { /* the message below still applies */ }
        if (isCurrent(request)) setError('流程刚在后台更新过，已刷新，请再操作一次。');
      } else setError('操作未确认，请刷新核对状态后重试。');
    }
    finally { if (isCurrent(request)) { setBusy(false); setRunning(''); } }
  }
  async function more() {
    if (busy || cursor == null || !active.current || account.current !== owner) return;
    const request = ++generation.current;
    setBusy(true); setError('');
    try {
      const data = await api(`/api/v1/automation/followups?after=${cursor}`, { token });
      if (isCurrent(request)) { setItems(old => [...old, ...data.items]); setCursor(data.next_cursor); }
    } catch { if (isCurrent(request)) setError('加载失败，请刷新重试。'); }
    finally { if (isCurrent(request)) setBusy(false); }
  }
  async function reload() {
    if (busy || loading || !active.current || account.current !== owner) return;
    const request = ++generation.current;
    setBusy(true); setError('');
    try { await refresh(request); }
    catch { if (isCurrent(request)) setError('加载失败，请刷新重试。'); }
    finally { if (isCurrent(request)) setBusy(false); }
  }
  const visible = stateOwner === owner;
  const current = rules.find(rule => rule.template === selected) || rules[0];
  return <main className="wf-page" data-no-i18n>
    <header className="wf-head"><div><h1 className="wf-h1">{ui('自动化中心', lang)}</h1><p className="wf-muted">{ui('定时检查、跟进待办、人工处理、状态追踪', lang)}</p></div>
      <button disabled={busy || loading || !visible} className="wf-btn" onClick={reload}>{ui('刷新', lang)}</button></header>
    <p className="wf-note">{ui('第一阶段：跟进已有案件和申请。每小时分批检查，仅发送站内更新；不自动审批、改薪、开票或对外发送。', lang)}</p>
    {visible && error && <p role="alert" style={{ color: 'var(--rd)' }}>{ui(error, lang)}</p>}
    {loading || !visible ? <p role="status">{ui('正在加载', lang)}</p> : <>
      {!rules.length && !error && <p>{ui('当前账号没有可用流程。', lang)}</p>}
      {rules.length > 1 && <div className="wf-tabs" role="tablist" aria-label={ui('流程', lang)}>{rules.map(rule => {
        const [tone] = status(rule);
        return <button key={rule.template} role="tab" className="wf-tab" aria-selected={rule === current ? 'true' : 'false'} onClick={() => setSelected(rule.template)}>
          <span className="wf-dot" data-tone={tone} />{ui(WORKFLOWS[rule.template]?.title || rule.template, lang)}</button>;
      })}</div>}
      {current && <WorkflowCard key={current.template} rule={current} flow={flows[current.template]} busy={busy}
        running={running === current.template} onToggle={r => change(r, false)} onRun={r => change(r, true)} lang={lang} />}
      <h2 className="wf-h2">{ui('跟进记录', lang)}</h2><p className="wf-muted wf-small">{ui('按单号进入原业务页面处理；结束状态不代表工资或结算已执行。', lang)}</p>
      <section className="wf-list">{items.map(item => <FollowupCard key={item.id} item={item} lang={lang} />)}{!items.length && <p>{ui('暂无可见跟进记录。', lang)}</p>}</section>
      {cursor != null && <button className="wf-btn" disabled={busy} onClick={more}>{ui('加载更多', lang)}</button>}
    </>}
  </main>;
}
