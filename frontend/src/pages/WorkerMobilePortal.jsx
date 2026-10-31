import { useState, useEffect } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { CalendarCheck, HardHat, Receipt, LogOut, ListChecks, MessageSquare } from 'lucide-react';
import Clock from './Clock.jsx';
import Verifications from './Verifications.jsx';
import MyPayslips from './MyPayslips.jsx';
import MyWorkTime from './MyWorkTime.jsx';
import MyJobs from './MyJobs.jsx';
import InstallApp from '../components/InstallApp.jsx';

// Four doors for a worker: what to do today, my hours, my pay, talk to the leader.
const TABS = [
  { path: '/my-jobs', label: '我的作业', icon: ListChecks, also: ['/clock'] },
  { path: '/my-work-time', label: '我的工时', icon: CalendarCheck, also: ['/verifications'] },
  { path: '/my-payslips', label: '工资条', icon: Receipt },
  { path: '/worker-feedback', label: '反馈组长', icon: MessageSquare },
];

/** 我的工时: the monthly time statement and the per-record checks in one place. */
function MyHours({ token, user }) {
  const location = useLocation();
  const navigate = useNavigate();
  const checks = location.pathname === '/verifications';
  return <>
    <div className="vz-switch" style={{ marginBottom: 12 }}>
      <button className={!checks ? 'on' : ''} onClick={() => navigate('/my-work-time')}>工时单</button>
      <button className={checks ? 'on' : ''} onClick={() => navigate('/verifications')}>逐条核对</button>
    </div>
    {checks ? <Verifications token={token} user={user} /> : <MyWorkTime token={token} />}
  </>;
}


function WorkerFeedback({ token, user }) {
  const [recipients, setRecipients] = useState([]);
  const [recipientId, setRecipientId] = useState('');
  const [title, setTitle] = useState('');
  const [content, setContent] = useState('');
  const [sent, setSent] = useState([]);
  const [busy, setBusy] = useState(false);

  const load = async () => {
    try {
      const [options, outbox] = await Promise.all([
        api('/api/v1/management/report-recipients?report_type=feedback', { token }),
        api('/api/v1/management/reports?folder=outbox', { token }),
      ]);
      setRecipients(options);
      setRecipientId(current => current || String(options[0]?.id || ''));
      setSent(outbox);
    } catch (error) {
      setRecipients([]);
      setSent([]);
    }
  };

  useEffect(() => { load(); }, [token]);

  const submit = async (event) => {
    event.preventDefault();
    if (!recipientId || title.trim().length < 2 || content.trim().length < 5) return;
    setBusy(true);
    try {
      await api('/api/v1/management/reports', { method: 'POST', token, body: {
        report_type: 'feedback', title: title.trim(), content: content.trim(),
        priority: 'normal', recipient_user_ids: [Number(recipientId)],
      }});
      setTitle('');
      setContent('');
      await load();
    } catch (error) {
      window.alert(error.message);
    } finally {
      setBusy(false);
    }
  };

  const TYPE_STATUS = { unread: '未读', read: '已读', acknowledged: '已确认' };
  return (
    <section style={{ display: 'grid', gap: 12 }}>
      <form className="mz-card" style={{ padding: 14 }} onSubmit={submit}>
        <h3 style={{ marginTop: 0 }}>向组长反馈</h3>
        <p className="tm">反馈只发送给当前岗位链中的组长或现场管理人员。</p>
        <select value={recipientId} onChange={event => setRecipientId(event.target.value)} required>
          {recipients.map(item => <option key={item.id} value={item.id}>{item.display_name} · {item.kind}</option>)}
        </select>
        <input value={title} onChange={event => setTitle(event.target.value)} placeholder="反馈主题" minLength={2} maxLength={180} required style={{ width: '100%', marginTop: 8 }} />
        <textarea value={content} onChange={event => setContent(event.target.value)} placeholder="请写下工时、工作条件、建议或需要协助的事项" minLength={5} maxLength={10000} required style={{ width: '100%', minHeight: 110, marginTop: 8 }} />
        <button className="mz-btn mz-btn-primary mz-btn-s" disabled={busy || !recipientId} style={{ marginTop: 8 }}>{busy ? '发送中…' : '提交反馈'}</button>
      </form>
      <div className="mz-card" style={{ padding: 14 }}>
        <h3 style={{ marginTop: 0 }}>我的反馈</h3>
        {sent.map(item => <article key={item.id} style={{ borderTop: '1px solid var(--bd)', padding: '10px 0' }}>
          <strong>{item.title}</strong><span className="mz-badge" style={{ marginLeft: 8 }}>{TYPE_STATUS[item.status] || item.status}</span>
          <p style={{ whiteSpace: 'pre-wrap', marginBottom: 4 }}>{item.content}</p>
          {item.recipients?.map(row => <div className="tm" key={row.user_id}>{row.display_name} · {TYPE_STATUS[row.status] || row.status}{row.response ? ' · ' + row.response : ''}</div>)}
        </article>)}
        {!sent.length && <div className="tm">还没有提交反馈。</div>}
        <button type="button" className="mz-btn mz-btn-s" onClick={load}>刷新</button>
      </div>
    </section>
  );
}

export default function WorkerMobilePortal({ token, user, onLogout }) {
  const location = useLocation();
  const navigate = useNavigate();
  const active = TABS.find(tab => tab.path === location.pathname || (tab.also || []).includes(location.pathname)) || TABS[0];
  const content = location.pathname === '/clock'
    ? <Clock token={token} user={user} />
    : active.path === '/my-jobs'
    ? <MyJobs token={token} user={user} />
    : active.path === '/my-work-time'
    ? <MyHours token={token} user={user} />
    : active.path === '/my-payslips'
      ? <MyPayslips token={token} />
      : <WorkerFeedback token={token} user={user} />;

  return (
    <div className="worker-shell" style={{ minHeight: '100dvh', background: 'var(--bg)', color: 'var(--tx)', paddingBottom: 84 }}>
      <header className="worker-header" style={{
        position: 'sticky', top: 0, zIndex: 20, display: 'flex', alignItems: 'center',
        justifyContent: 'space-between', gap: 12, padding: '12px 16px',
        background: 'var(--bg)', borderBottom: '1px solid var(--bd)',
      }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <div className="worker-logo" style={{ width: 34, height: 34, borderRadius: 11, display: 'grid', placeItems: 'center', background: 'var(--ac)', color: '#fff', fontWeight: 750 }}><HardHat size={19} strokeWidth={2.4} /></div>
          <div>
            <div style={{ fontSize: 14, fontWeight: 700 }}>工人工作台</div>
            <div style={{ fontSize: 11, color: 'var(--tx3)' }}>{user?.display_name || '员工'} · {user?.role}</div>
          </div>
        </div>
        <InstallApp compact />
        <button type="button" className="b bgh" onClick={onLogout} aria-label="退出登录" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          <LogOut size={15} />退出
        </button>
      </header>

      <main className="worker-content" style={{ maxWidth: 760, margin: '0 auto', padding: '0 14px 24px' }}>
        <div className="worker-tabs" style={{ display: 'flex', gap: 6, overflowX: 'auto', padding: '12px 0 6px' }}>
          {TABS.map(tab => {
            const Icon = tab.icon;
            const selected = tab === active;
            return (
              <button key={tab.path} className="worker-tab" type="button" onClick={() => navigate(tab.path)}
                style={{
                  flex: '0 0 auto', minHeight: 42, display: 'flex', alignItems: 'center', gap: 7,
                  border: '1px solid ' + (selected ? 'var(--ac)' : 'var(--bd)'),
                  borderRadius: 12, padding: '0 13px', background: selected ? 'color-mix(in srgb, var(--ac) 10%, var(--bg))' : 'var(--bg2)',
                  color: selected ? 'var(--ac)' : 'var(--tx2)', font: 'inherit', fontSize: 12, fontWeight: 650,
                }}>
                <Icon size={16} />{tab.label}
              </button>
            );
          })}
        </div>
        <div style={{ paddingTop: 8 }}>{content}</div>
        {active.path === '/my-work-time' && <div style={{ margin: '18px 2px 0', fontSize: 11, lineHeight: 1.6, color: 'var(--tx3)' }}>
          确认表示你已查看这条记录；如工时或数量不符，请选择“提出异议”并写明原因。
        </div>}
      </main>

      <nav className="worker-nav" aria-label="工人手机端导航" style={{
        position: 'fixed', bottom: 0, left: 0, right: 0, zIndex: 30,
        display: 'grid', gridTemplateColumns: `repeat(${TABS.length}, minmax(0, 1fr))`, padding: '8px 8px max(8px, env(safe-area-inset-bottom))',
        background: 'var(--bg)', borderTop: '1px solid var(--bd)', boxShadow: '0 -8px 24px rgba(0,0,0,.06)',
      }}>
        {TABS.map(tab => {
          const Icon = tab.icon;
          const selected = tab === active;
          return (
            <button key={tab.path} type="button" onClick={() => navigate(tab.path)}
              style={{ border: 0, background: 'transparent', color: selected ? 'var(--ac)' : 'var(--tx3)', display: 'grid', justifyItems: 'center', gap: 3, padding: '4px 2px', font: 'inherit', fontSize: 10, fontWeight: selected ? 700 : 500 }}>
              <Icon size={19} strokeWidth={selected ? 2.3 : 1.8} /><span>{tab.label}</span>
            </button>
          );
        })}
      </nav>
    </div>
  );
}