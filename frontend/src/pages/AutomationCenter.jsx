import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { useLang } from '../context/LangContext.jsx';
import { api } from '../services/api.js';
import { formatDateTime, formatNumber } from '../i18n/locale.js';
import { uiText as ui } from '../i18n/uiText.js';

export const WORKFLOWS = {
  first_attendance: { title: '首次未到岗跟进', path: '/employees', steps: ['已登记案件', '检查处理状态', '生成跟进待办', '人事核实处理'], description: '跟进人事已登记的案件；缺打卡不会自动判定未到岗。' },
  clock_cases: { title: '工时异常跟进', path: '/clock-cases', steps: ['已登记工时案件', '检查处理状态', '生成跟进待办', '运营复核处理'], description: '跟进工时更正案件；结算与工资仍通过原业务入口处理。' },
  materials: { title: '物料申请跟进', path: '/admin-flows', steps: ['已提交物料申请', '检查审批进度', '生成跟进待办', '原审批链处理'], description: '跟进物料申请及审批进度，保留区域运营与行政的处理职责。' },
};
export const STAGES = { verifying: '核实中', contacting: '联系中', awaiting_evidence: '等待补件', hr_review: '人事审核', resolved: '案件已结案', open: '待复核', waiting_policy: '待处理规则确认', rejected: '已拒绝', withdrawn: '已撤回', returned: '已退回', regional_review: '区域审批', operations_forward: '运营转交', admin_processing: '行政办理', completed: '流程已完成' };
const button = 'rounded-xl border border-slate-300 px-4 py-2 text-sm font-medium disabled:opacity-50';

export function WorkflowCard({ rule, busy, onToggle, onRun, lang }) {
  const template = WORKFLOWS[rule.template];
  if (!template) return null;
  return <article className="rounded-2xl border border-blue-200 bg-white p-5 text-slate-900 shadow-sm space-y-4">
    <div className="flex flex-wrap items-center justify-between gap-2"><h2 className="font-semibold text-lg">{ui(template.title, lang)}</h2><span className="text-sm">{ui(rule.enabled ? '定时检查已开启' : '定时检查已暂停', lang)}</span></div>
    <p className="text-sm text-slate-600">{ui(template.description, lang)}</p>
    <ol className="grid grid-cols-2 gap-2" aria-label={ui('流程步骤', lang)}>{template.steps.map((step, i) => <li key={step} className="rounded-xl bg-blue-50 p-3 text-sm"><span className="font-bold text-blue-700">{formatNumber(i + 1, lang)}. </span>{ui(step, lang)}</li>)}</ol>
    <dl className="grid grid-cols-2 gap-2 text-sm">
      <dt>{ui('最近检查', lang)}</dt><dd><bdi>{rule.last_run_at ? formatDateTime(rule.last_run_at, lang) : ui('尚未检查', lang)}</bdi></dd>
      <dt>{ui('下次检查', lang)}</dt><dd><bdi>{rule.next_run_at ? formatDateTime(rule.next_run_at, lang) : '—'}</bdi></dd>
      <dt>{ui('本批扫描 / 变化', lang)}</dt><dd><bdi>{formatNumber(rule.last_scanned, lang)} / {formatNumber(rule.last_changed, lang)}</bdi></dd>
    </dl>
    {rule.more_sources && <p className="text-sm text-amber-800">{ui('还有记录待检查，下次将继续扫描。', lang)}</p>}
    {rule.last_result === 'failed' && <p role="alert" className="text-red-700">{ui('检查失败，未保存部分结果；可重试。', lang)}</p>}
    {rule.last_result === 'access_revoked' && <p role="alert">{ui('权限变化，流程已暂停。', lang)}</p>}
    <div className="flex flex-wrap gap-2">
      <button className={`${button} bg-blue-700 text-white`} disabled={busy} onClick={() => onToggle(rule)}>{ui(rule.enabled ? '暂停检查' : '开启每小时检查', lang)}</button>
      <button className={button} disabled={busy || !rule.enabled} onClick={() => onRun(rule)}>{ui('立即检查', lang)}</button>
      <Link className={button} to={template.path}>{ui('进入业务办理', lang)}</Link>
    </div>
  </article>;
}

export function FollowupCard({ item, lang }) {
  const template = WORKFLOWS[item.template];
  return <article className="rounded-xl border border-slate-200 bg-white p-4 text-slate-900 flex flex-wrap justify-between gap-3">
    <div><h3 className="font-semibold">{ui(template?.title || item.template, lang)} · <bdi>#{item.source_id}</bdi></h3>
      <p>{ui(STAGES[item.stage] || item.stage, lang)}</p>
      <p className="text-xs text-slate-500">{ui(item.terminal ? '原流程已结束' : '等待原流程处理', lang)} · {ui('最近检查', lang)} <bdi>{formatDateTime(item.checked_at, lang)}</bdi></p>
      {item.changed_since_check && <p className="text-xs text-blue-700">{ui('显示最新业务状态，等待下次检查记录。', lang)}</p>}
    </div>
    <Link className={button} to={item.href}>{ui('进入业务办理', lang)}</Link>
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
  const [loading, setLoading] = useState(true), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const generation = useRef(0), active = useRef(true);
  const isCurrent = useCallback(request => active.current && account.current === owner && request === generation.current, [owner]);
  const refresh = useCallback(async request => {
    if (!isCurrent(request)) return;
    const nextRules = await api('/api/v1/automation/templates', { token });
    if (!isCurrent(request)) return;
    const data = nextRules.length ? await api('/api/v1/automation/followups', { token }) : { items: [], next_cursor: null };
    if (isCurrent(request)) { setRules(nextRules); setItems(data.items); setCursor(data.next_cursor); }
  }, [token, isCurrent]);
  useEffect(() => {
    active.current = true; setStateOwner(owner); setRules([]); setItems([]); setCursor(null); setError(''); setLoading(true); setBusy(false);
    const request = ++generation.current;
    refresh(request).catch(() => { if (isCurrent(request)) setError('加载失败，请刷新重试。'); }).finally(() => { if (isCurrent(request)) setLoading(false); });
    return () => { active.current = false; generation.current++; };
  }, [refresh, isCurrent, owner]);
  async function change(rule, run) {
    if (busy || !active.current || account.current !== owner) return;
    const request = ++generation.current;
    setBusy(true); setError('');
    try {
      await api(`/api/v1/automation/templates/${rule.template}${run ? '/run' : ''}`, { token,
        method: run ? 'POST' : 'PUT', body: run ? { expected_version: rule.version } : { enabled: !rule.enabled, expected_version: rule.version } });
      if (isCurrent(request)) await refresh(request);
    } catch { if (isCurrent(request)) setError('操作未确认，请刷新核对状态后重试。'); }
    finally { if (isCurrent(request)) setBusy(false); }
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
  return <main className="p-4 md:p-6 space-y-5 max-w-7xl mx-auto" data-no-i18n>
    <header className="flex flex-wrap justify-between gap-3"><div><h1 className="text-2xl font-bold">{ui('自动化中心', lang)}</h1><p>{ui('定时检查、跟进待办、人工处理、状态追踪', lang)}</p></div>
      <button disabled={busy || loading || !visible} className={button} onClick={reload}>{ui('刷新', lang)}</button></header>
    <p className="rounded-xl bg-blue-50 text-blue-900 p-4 text-sm">{ui('第一阶段：跟进已有案件和申请。每小时分批检查，仅发送站内更新；不自动审批、改薪、开票或对外发送。', lang)}</p>
    {visible && error && <p role="alert" className="text-red-700">{ui(error, lang)}</p>}
    {loading || !visible ? <p role="status">{ui('正在加载', lang)}</p> : <>
      {!rules.length && <p>{ui('当前账号没有可用流程。', lang)}</p>}
      <section className="grid grid-cols-1 lg:grid-cols-3 gap-4">{rules.map(rule => <WorkflowCard key={rule.template} rule={rule} busy={busy} onToggle={r => change(r, false)} onRun={r => change(r, true)} lang={lang} />)}</section>
      <h2 className="text-xl font-semibold">{ui('跟进记录', lang)}</h2><p className="text-sm">{ui('按单号进入原业务页面处理；结束状态不代表工资或结算已执行。', lang)}</p>
      <section className="space-y-3">{items.map(item => <FollowupCard key={item.id} item={item} lang={lang} />)}{!items.length && <p>{ui('暂无可见跟进记录。', lang)}</p>}</section>
      {cursor != null && <button className={button} disabled={busy} onClick={more}>{ui('加载更多', lang)}</button>}
    </>}
  </main>;
}
