import ManagementReviews from '../components/ManagementReviews.jsx';
import { useLang, LangSwitcher } from '../context/LangContext.jsx';
import { roleLabel } from '../i18n/uiText.js';
import { useState, useEffect, useCallback, useRef } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { Bell, CalendarCheck, HardHat, Receipt, LogOut, ListChecks, MessageSquare } from 'lucide-react';
import Clock from './Clock.jsx';
import MyPayslips from './MyPayslips.jsx';
import MyWorkTime from './MyWorkTime.jsx';
import MyJobs from './MyJobs.jsx';
import InstallApp from '../components/InstallApp.jsx';
import WorkerMessages, { useUnreadCount } from '../components/WorkerMessages.jsx';
import MyOnboarding, { OnboardingBanner, useMyOnboarding } from '../components/MyOnboarding.jsx';
import MyPpe from '../components/MyPpe.jsx';
import WorkerChecks from '../components/WorkerChecks.jsx';
import '../styles/viz.css';   // .vz-switch (工时单 / 逐条核对); it came with the office three-party page before

// Five doors for a worker: what to do today, my hours, my pay, talk to the leader, what the system has told me (F-17).
const TABS = [
  { path: '/my-jobs', label: '我的作业', icon: ListChecks, also: ['/clock'] },
  { path: '/my-work-time', label: '我的工时', icon: CalendarCheck, also: ['/verifications'] },
  { path: '/my-payslips', label: '工资条', icon: Receipt },
  { path: '/worker-feedback', label: '反馈组长', icon: MessageSquare },
  { path: '/messages', label: '消息', icon: Bell },
];

/** 我的工时: the monthly time statement and the per-record checks in one place. */
function MyHours({ token, user }) {
  const { ui } = useLang();
  const location = useLocation();
  const navigate = useNavigate();
  const checks = location.pathname === '/verifications';
  return <>
    <div data-no-i18n className="vz-switch" style={{ marginBottom: 12 }}>
      <button className={!checks ? 'on' : ''} onClick={() => navigate('/my-work-time')}>{ui("工时单")}</button>
      <button className={checks ? 'on' : ''} onClick={() => navigate('/verifications')}>{ui("逐条核对")}</button>
    </div>
    {/* 逐条核对: the phone page of the worker's own records (owner 2026-11-21), not the office three-party page */}
    {checks ? <WorkerChecks token={token} /> : <MyWorkTime token={token} />}
  </>;
}


const TYPE_STATUS = { unread: '未读', read: '已读', acknowledged: '已确认' };
const RECIPIENT_KIND = { supervisor: '现场主管', leadership: '管理层', broadcast: '公告接收人' };

export function feedbackPayload(recipientId, title, content) {
  return { report_type: 'feedback', title: title.trim(), content: content.trim(),
    priority: 'normal', recipient_user_ids: [Number(recipientId)] };
}

export function WorkerFeedback({ token }) {
  const [recipients, setRecipients] = useState([]);
  const [recipientId, setRecipientId] = useState('');
  const [title, setTitle] = useState('');
  const [content, setContent] = useState('');
  const [sent, setSent] = useState([]);
  const [busy, setBusy] = useState(false);
  const sending = useRef(false);
  const generation = useRef(0);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [sendError, setSendError] = useState(null);
  const [notice, setNotice] = useState('');

  const load = useCallback(async () => {
    const request = ++generation.current;
    setLoading(true);
    try {
      const [options, outbox] = await Promise.all([
        api('/api/v1/management/report-recipients?report_type=feedback', { token }),
        api('/api/v1/management/reports?folder=outbox', { token }),
      ]);
      if (request !== generation.current) return;
      setRecipients(options);
      setRecipientId(current => options.some(row => String(row.id) === current) ? current : String(options[0]?.id || ''));
      setSent(outbox);
      setLoadError(false);
      return true;
    } catch {
      if (request === generation.current) setLoadError(true);
      return false;
    } finally {
      if (request === generation.current) setLoading(false);
    }
  }, [token]);
  useEffect(() => { load(); return () => { generation.current++; }; }, [load]);

  const submit = async (event) => {
    event.preventDefault();
    if (sending.current || loading || loadError || !recipientId || title.trim().length < 2 || content.trim().length < 5) return;
    sending.current = true;
    setBusy(true); setSendError(null); setNotice('');
    try {
      await api('/api/v1/management/reports', { method: 'POST', token, body: feedbackPayload(recipientId, title, content) });
      setTitle(''); setContent('');
      setNotice("反馈已发送。");
      // Refresh has its own error state: a saved report must never look like a failed POST.
      await load();
    } catch (error) {
      setSendError(error.sourceMessage || error.message || "请求失败，请稍后重试。");
    } finally {
      sending.current = false; setBusy(false);
    }
  };
  return <FeedbackView recipients={recipients} recipientId={recipientId} setRecipientId={setRecipientId}
    title={title} setTitle={setTitle} content={content} setContent={setContent} sent={sent}
    busy={busy} loading={loading} loadError={loadError} sendError={sendError} notice={notice} submit={submit} load={load} />;
}

export function FeedbackView({ recipients, recipientId, setRecipientId, title, setTitle, content, setContent,
  sent, busy, loading, loadError, sendError, notice, submit, load }) {
  const { ui } = useLang();
  return <section data-no-i18n style={{ display: 'grid', gap: 12 }}>
    {notice && <div role="status" className="tm">{ui(notice)}</div>}
    {loadError && <div role="alert">{ui('反馈列表暂时无法加载；已填写内容保留，请刷新重试。')}</div>}
    {sendError && <div role="alert">{ui('发送未确认；请先刷新列表核对，避免重复提交。')} <bdi>{ui(sendError)}</bdi></div>}
    <form className="mz-card" style={{ padding: 14 }} onSubmit={submit}>
      <h3 style={{ marginTop: 0 }}>{ui('向组长反馈')}</h3>
      <p className="tm">{ui('反馈只发送给当前岗位链中的组长或现场管理人员。')}</p>
      <label style={{ display: 'grid', gap: 6, minWidth: 0 }}>{ui('反馈接收人')}<select aria-label={ui('反馈接收人')} value={recipientId} onChange={event => setRecipientId(event.target.value)} required disabled={busy || loading || loadError} style={{ width: '100%', maxWidth: '100%', minWidth: 0, boxSizing: 'border-box', textOverflow: 'ellipsis' }}>
        {!recipients.length && <option value="">{ui(loading ? '加载中…' : '暂无可用接收人，请联系驻仓经理。')}</option>}
        {recipients.map(item => <option key={item.id} value={item.id}>{'\u2068' + item.display_name + '\u2069'} · {RECIPIENT_KIND[item.kind] ? ui(RECIPIENT_KIND[item.kind]) : item.kind}</option>)}
      </select></label>
      <input aria-label={ui('反馈主题')} dir="auto" value={title} disabled={busy} onChange={event => setTitle(event.target.value)} placeholder={ui('反馈主题')} minLength={2} maxLength={180} required style={{ width: '100%', marginTop: 8 }} />
      <textarea aria-label={ui('反馈内容')} dir="auto" value={content} disabled={busy} onChange={event => setContent(event.target.value)} placeholder={ui('请写下工时、工作条件、建议或需要协助的事项')} minLength={5} maxLength={10000} required style={{ width: '100%', minHeight: 110, marginTop: 8 }} />
      <button className="mz-btn mz-btn-primary mz-btn-s" disabled={busy || loading || loadError || !recipientId} style={{ marginTop: 8 }}>{ui(busy ? '发送中…' : '提交反馈')}</button>
    </form>
    <div className="mz-card" style={{ padding: 14 }}>
      <h3 style={{ marginTop: 0 }}>{ui('我的反馈')}</h3>
      {loading && <div role="status">{ui('加载中…')}</div>}
      {sent.map(item => <article key={item.id} style={{ borderTop: '1px solid var(--bd)', padding: '10px 0' }}>
        <strong><bdi>{item.title}</bdi></strong><span className="mz-badge" style={{ marginInlineStart: 8 }}>{ui(TYPE_STATUS[item.status] || item.status)}</span>
        <p dir="auto" style={{ whiteSpace: 'pre-wrap', marginBottom: 4 }}>{item.content}</p>
        {item.recipients?.map(row => <div className="tm" key={row.user_id}><bdi>{row.display_name}</bdi> · {ui(TYPE_STATUS[row.status] || row.status)}{row.response && <> · <bdi>{row.response}</bdi></>}</div>)}
      </article>)}
      {!loading && !loadError && !sent.length && <div className="tm">{ui('还没有提交反馈。')}</div>}
      <button type="button" className="mz-btn mz-btn-s" disabled={busy || loading} onClick={load}>{ui('刷新')}</button>
    </div>
  </section>;
}

export default function WorkerMobilePortal({ token, user, onLogout }) {
  const { ui, lang } = useLang();
  const location = useLocation();
  const navigate = useNavigate();
  const [messagesVersion, setMessagesVersion] = useState(0);
  const unread = useUnreadCount(token, `${location.pathname}:${messagesVersion}`);
  // 入职材料 (F-47): what a new hire still has to hand in before the first day
  const [onboarding, , setOnboarding] = useMyOnboarding(token);
  const handingIn = location.pathname === '/my-onboarding';
  const active = TABS.find(tab => tab.path === location.pathname || (tab.also || []).includes(location.pathname)) || TABS[0];
  const content = handingIn
    ? <MyOnboarding token={token} data={onboarding} onChange={setOnboarding} />
    : location.pathname === '/clock'
    ? <Clock token={token} user={user} />
    : active.path === '/my-jobs'
    ? <MyJobs token={token} user={user} />
    : active.path === '/my-work-time'
    ? <MyHours token={token} user={user} />
    : active.path === '/my-payslips'
      ? <MyPayslips token={token} />
      : active.path === '/messages'
        ? <WorkerMessages token={token} onChange={() => setMessagesVersion(v => v + 1)} />
        : <WorkerFeedback token={token} user={user} />;

  return (
    <div className="worker-shell" style={{ minHeight: '100dvh', background: 'var(--bg)', color: 'var(--tx)', paddingBottom: 84 }}>
      <header data-no-i18n className="worker-header" style={{
        position: 'sticky', top: 0, zIndex: 20, display: 'flex', alignItems: 'center',
        justifyContent: 'space-between', flexWrap: 'wrap', gap: 12, padding: '12px 16px',
        background: 'var(--bg)', borderBottom: '1px solid var(--bd)',
      }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <div className="worker-logo" style={{ width: 34, height: 34, borderRadius: 11, display: 'grid', placeItems: 'center', background: 'var(--ac)', color: '#fff', fontWeight: 750 }}><HardHat size={19} strokeWidth={2.4} /></div>
          <div>
            <div style={{ fontSize: 14, fontWeight: 700 }}>{ui("工人工作台")}</div>
            <div style={{ fontSize: 11, color: 'var(--tx3)' }}><bdi>{user?.display_name || ui('员工')}</bdi> · {roleLabel(user?.role, lang)}</div>
          </div>
        </div>
        <LangSwitcher />
        <InstallApp compact />
        <button type="button" className="b bgh" onClick={onLogout} aria-label={ui("退出登录")} style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          <LogOut size={15} />{ui("退出")}</button>
      </header>

      <main className="worker-content" style={{ maxWidth: 760, margin: '0 auto', padding: '0 14px 24px' }}>
        <div data-no-i18n className="worker-tabs" style={{ display: 'flex', gap: 6, overflowX: 'auto', padding: '12px 0 6px' }}>
          {TABS.map(tab => {
            const Icon = tab.icon;
            const selected = tab === active && !handingIn;
            return (
              <button key={tab.path} className="worker-tab" type="button" aria-current={selected ? "page" : undefined} onClick={() => navigate(tab.path)}
                style={{
                  flex: '0 0 auto', minHeight: 42, display: 'flex', alignItems: 'center', gap: 7,
                  border: '1px solid ' + (selected ? 'var(--ac)' : 'var(--bd)'),
                  borderRadius: 12, padding: '0 13px', background: selected ? 'color-mix(in srgb, var(--ac) 10%, var(--bg))' : 'var(--bg2)',
                  color: selected ? 'var(--ac)' : 'var(--tx2)', font: 'inherit', fontSize: 12, fontWeight: 650,
                }}>
                <Icon size={16} />{ui(tab.label)}{tab.path === '/messages' && unread > 0 && <span className="cx-badge" style={{ marginInlineStart: 2 }}>{unread}</span>}
              </button>
            );
          })}
        </div>
        {!handingIn && <OnboardingBanner data={onboarding} onOpen={() => navigate('/my-onboarding')} />}
        {!handingIn && active.path === '/my-jobs' && <ManagementReviews key={user.id} token={token} user={user} compact />}
        {!handingIn && <MyPpe token={token} />}
        <div style={{ paddingTop: 8 }}>{content}</div>
        {active.path === '/my-work-time' && <div data-no-i18n style={{ margin: '18px 2px 0', fontSize: 11, lineHeight: 1.6, color: 'var(--tx3)' }}>{ui("确认表示你已查看这条记录；如工时或数量不符，请选择“提出异议”并写明原因。")}</div>}
      </main>

      <nav data-no-i18n className="worker-nav" aria-label={ui("工人手机端导航")} style={{
        position: 'fixed', bottom: 0, left: 0, right: 0, zIndex: 30,
        display: 'grid', gridTemplateColumns: `repeat(${TABS.length}, minmax(0, 1fr))`, padding: '8px 8px max(8px, env(safe-area-inset-bottom))',
        background: 'var(--bg)', borderTop: '1px solid var(--bd)', boxShadow: '0 -8px 24px rgba(0,0,0,.06)',
      }}>
        {TABS.map(tab => {
          const Icon = tab.icon;
          const selected = tab === active && !handingIn;
          return (
            <button key={tab.path} type="button" aria-current={selected ? "page" : undefined} onClick={() => navigate(tab.path)}
              style={{ border: 0, background: 'transparent', color: selected ? 'var(--ac)' : 'var(--tx3)', display: 'grid', justifyItems: 'center', gap: 3, padding: '4px 2px', font: 'inherit', fontSize: 10, fontWeight: selected ? 700 : 500 }}>
              <span style={{ position: 'relative', display: 'grid', justifyItems: 'center' }}><Icon size={19} strokeWidth={selected ? 2.3 : 1.8} />{tab.path === '/messages' && unread > 0 && <span aria-label={String(unread)} style={{ position: 'absolute', insetBlockStart: -4, insetInlineEnd: -8, minWidth: 15, height: 15, padding: '0 4px', borderRadius: 999, background: 'var(--rd)', color: '#fff', fontSize: 10, lineHeight: '15px', textAlign: 'center' }}>{unread}</span>}</span><span>{ui(tab.label)}</span>
            </button>
          );
        })}
      </nav>
    </div>
  );
}
