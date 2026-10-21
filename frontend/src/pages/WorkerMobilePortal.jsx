import { useLocation, useNavigate } from 'react-router-dom';
import { Clock3, ClipboardCheck, HardHat, Receipt, LogOut } from 'lucide-react';
import Clock from './Clock.jsx';
import Verifications from './Verifications.jsx';
import MyPayslips from './MyPayslips.jsx';

const TABS = [
  { path: '/clock', label: '打卡与报工', icon: Clock3 },
  { path: '/verifications', label: '工时/计件核验', icon: ClipboardCheck },
  { path: '/my-payslips', label: '工资条', icon: Receipt },
];

export default function WorkerMobilePortal({ token, user, onLogout }) {
  const location = useLocation();
  const navigate = useNavigate();
  const active = TABS.find(tab => tab.path === location.pathname) || TABS[0];
  const content = active.path === '/verifications'
    ? <Verifications token={token} user={user} />
    : active.path === '/my-payslips'
      ? <MyPayslips token={token} />
      : <Clock token={token} user={user} />;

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
        <button type="button" className="b bgh" onClick={onLogout} aria-label="退出登录" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          <LogOut size={15} />退出
        </button>
      </header>

      <main className="worker-content" style={{ maxWidth: 760, margin: '0 auto', padding: '0 14px 24px' }}>
        <div className="worker-tabs" style={{ display: 'flex', gap: 6, overflowX: 'auto', padding: '12px 0 6px' }}>
          {TABS.map(tab => {
            const Icon = tab.icon;
            const selected = tab.path === active.path;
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
        <div style={{ margin: '18px 2px 0', fontSize: 11, lineHeight: 1.6, color: 'var(--tx3)' }}>
          确认表示你已查看这条记录；如工时或数量不符，请选择“提出异议”并写明原因。
        </div>
      </main>

      <nav className="worker-nav" aria-label="工人手机端导航" style={{
        position: 'fixed', bottom: 0, left: 0, right: 0, zIndex: 30,
        display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', padding: '8px 8px max(8px, env(safe-area-inset-bottom))',
        background: 'var(--bg)', borderTop: '1px solid var(--bd)', boxShadow: '0 -8px 24px rgba(0,0,0,.06)',
      }}>
        {TABS.map(tab => {
          const Icon = tab.icon;
          const selected = tab.path === active.path;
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
