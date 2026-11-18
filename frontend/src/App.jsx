import { useState, useEffect } from 'react';
import { Routes, Route, Navigate, useNavigate, useLocation } from 'react-router-dom';
import { useAuth } from './context/AuthContext.jsx';
import { useLang } from './context/LangContext.jsx';
import { AppShell } from './components/layout/index.js';
import { pollHealth } from './services/api.js';
import { logout } from './services/auth.js';
import { brandCompanyName, brandSystemName } from './brand.js';
import Login from './pages/Login.jsx';
import PasswordRecovery from './pages/PasswordRecovery.jsx';
import Dashboard from './pages/Dashboard.jsx';
import ExecutiveDashboard from './pages/ExecutiveDashboard.jsx';
import RelationshipScorecards from './pages/RelationshipScorecards.jsx';
import Attendance from './pages/Attendance.jsx';
import HRManagement from './pages/HRManagement.jsx';
import OvertimeRewards from './pages/OvertimeRewards.jsx';
import ManagementReports from './pages/ManagementReports.jsx';
import Timesheets from './pages/Timesheets.jsx';
import ClockCorrectionCases from './pages/ClockCorrectionCases.jsx';
import ClockCorrectionDesk from './pages/ClockCorrectionDesk.jsx';
import Verifications from './pages/Verifications.jsx';
import Schedules from './pages/Schedules.jsx';
import Clock from './pages/Clock.jsx';
import Settlements from './pages/Settlements.jsx';
import Containers from './pages/Containers.jsx';
import Quotations from './pages/Quotations.jsx';
import Referrals from './pages/Referrals.jsx';
import Commissions from './pages/Commissions.jsx';
import Suppliers from './pages/Suppliers.jsx';
import WarehouseRates from './pages/WarehouseRates.jsx';
import AuditLogs from './pages/AuditLogs.jsx';
import Dispatch from './pages/Dispatch.jsx';
import Talent from './pages/Talent.jsx';
import Recruit from './pages/Recruit.jsx';
import Messages from './pages/Messages.jsx';
import AdminDashboard from './pages/admin/AdminDashboard.jsx';
import AdminWorkspace from './pages/admin/AdminWorkspace.jsx';
import AdminFlows from './pages/admin/AdminFlows.jsx';
import AutomationCenter from './pages/AutomationCenter.jsx';
import Users from './pages/admin/Users.jsx';
import Settings from './pages/admin/Settings.jsx';
import Integrations from './pages/Integrations.jsx';
import Operations from './pages/Operations.jsx';
import ClientBI from './pages/ClientBI.jsx';
import Performance from './pages/Performance.jsx';
import PersonnelFile from './pages/PersonnelFile.jsx';
import Templates from './pages/Templates.jsx';
import Sop from './pages/Sop.jsx';
import Landing from './pages/Landing.jsx';
import Leads from './pages/Leads.jsx';
import CustomerProjects from './pages/CustomerProjects.jsx';
import Finance from './pages/Finance.jsx';
import CashBook from './pages/CashBook.jsx';
import WagePolicy from './pages/WagePolicy.jsx';
import ShortTerm from './pages/ShortTerm.jsx';
import ComplianceHub from './pages/ComplianceHub.jsx';
import Research from './pages/Research.jsx';
import UiTranslations from './pages/admin/UiTranslations.jsx';
import Tickets from './pages/Tickets.jsx';
import Inbox from './pages/Inbox.jsx';
import SlaReports from './pages/SlaReports.jsx';
import Ausbildung from './pages/Ausbildung.jsx';
import Skills from './pages/Skills.jsx';
import Mail from './pages/Mail.jsx';
import Group from './pages/Group.jsx';
import DeliverySetup from './pages/DeliverySetup.jsx';
import CostModel from './pages/CostModel.jsx';
import StaffingAssignments from './pages/StaffingAssignments.jsx';
import MyPayslips from './pages/MyPayslips.jsx';
import PersonnelChanges from './pages/PersonnelChanges.jsx';
import WorkerMobilePortal from './pages/WorkerMobilePortal.jsx';
import SiteTablet from './pages/SiteTablet.jsx';
import PermissionDelegation from './pages/PermissionDelegation.jsx';
import RoleConfirm from './pages/RoleConfirm.jsx';
import Prestart from './pages/Prestart.jsx';
import AppCenter from './pages/AppCenter.jsx';
import OrgChart from './pages/OrgChart.jsx';
import LiveBoard from './pages/LiveBoard.jsx';
import SiteDispatch from './pages/SiteDispatch.jsx';
import RecordGaps from './pages/RecordGaps.jsx';   // 0.14 零计件与待归属
import SiteAccess from './pages/SiteAccess.jsx';   // 0.6 进场与待归属
import IssueMonitor from './pages/IssueMonitor.jsx';
import WorkStats from './pages/WorkStats.jsx';
import WmsLinks from './pages/WmsLinks.jsx';
import WarehouseOps from './pages/WarehouseOps.jsx';
import { entrancePath } from './services/entrances.js';
import QrClock from './components/QrClock.jsx';
import RelationNetwork from './pages/RelationNetwork.jsx';

const PATH_TO_KEY = {
  '/automation': 'automation',
  '/clock-cases': 'clock_cases',
  '/clock-corrections': 'clock_corrections',
  '/': 'dashboard', '/apps': 'apps', '/live-board': 'live_board', '/site-dispatch': 'site_dispatch', '/issue-monitor': 'issue_monitor', '/work-stats': 'work_stats', '/wms-links': 'wms_links', '/warehouse-ops': 'warehouse_ops', '/org-chart': 'org_chart', '/relation-network': 'relation_network', '/worker': 'worker_mobile', '/warehouse-terminal': 'warehouse_terminal', '/employees': 'employees', '/hr-management': 'hr_management', '/personnel-changes': 'personnel_changes', '/timesheets': 'timesheets', '/verifications': 'verifications',
  '/schedules': 'schedules', '/clock': 'clock', '/settlements': 'settlements',
  '/containers': 'containers', '/quotations': 'quotations', '/cost-calc': 'cost_calc',
  '/referrals': 'referrals',
  '/commissions': 'commissions', '/suppliers': 'suppliers', '/warehouses': 'warehouses',
  '/logs': 'logs', '/dispatch': 'dispatch', '/talent': 'talent',
  '/recruit': 'recruit', '/messages': 'messages', '/integrations': 'integrations', '/admin': 'admin', '/admin-workspace': 'admin_workspace', '/admin-flows': 'admin_flows',
  '/operations': 'operations', '/performance': 'performance', '/delivery-setup': 'delivery_setup', '/cost-model': 'cost_model', '/staffing': 'staffing',
  '/templates': 'templates', '/sop': 'sop', '/leads': 'leads', '/customer-projects': 'customer_projects', '/finance': 'finance', '/cash-book': 'cash_book', '/wage-policy': 'wage_policy', '/short-term': 'short_term', '/compliance-hub': 'compliance_hub', '/research': 'research', '/ui-translations': 'ui_translations', '/tickets': 'tickets', '/inbox': 'inbox', '/sla-reports': 'sla_reports', '/ausbildung': 'ausbildung', '/skills': 'skills','/mail': 'mail', '/group': 'group', '/my-payslips': 'my_payslips',
  '/users': 'users', '/settings': 'settings',
  '/permission-delegation': 'permission_delegation',
  '/role-confirm': 'role_confirm',
  '/prestart': 'prestart',
  '/record-gaps': 'record_gaps',   // 0.14 零计件与待归属
  '/site-access': 'site_access',   // 0.6 进场与待归属
  '/client-bi': 'client_bi', '/client-preview': 'client_preview',
  '/overtime-rewards': 'overtime_rewards', '/management-reports': 'management_reports', '/worker-feedback': 'worker_feedback', '/executive': 'executive', '/relationship-scorecards': 'relationship_scorecards',
};
const SITE_TABLET_ROLES = ['admin', 'hr', 'mgr', 'wh', 'warehouse_manager', 'team_leader', 'operations_director', 'regional_manager'];
const KEY_TO_PATH = Object.fromEntries(Object.entries(PATH_TO_KEY).map(([p, k]) => [k, p]));

function ProtectedRoute({ children }) {
  const { token, user } = useAuth();
  const location = useLocation();
  // Remember the requested URL (incl. query string) so onLogin can return there after sign-in.
  if (!token || !user) return <Navigate to="/login" replace state={{ from: location.pathname + location.search }} />;
  return children;
}

export default function App() {
  const { token, user, setAuth, clearAuth } = useAuth();
  const { t, lang } = useLang();
  const navigate = useNavigate();
  const location = useLocation();
  const [srvReady, setSrvReady] = useState(false);
  const [srvStatus, setSrvStatus] = useState('');
  const [srvErrDetail, setSrvErrDetail] = useState('');

  useEffect(() => {
    document.title = `${brandCompanyName(lang)} · ${brandSystemName(lang)}`;
  }, [lang]);

  const currentPage = PATH_TO_KEY[location.pathname]
    || PATH_TO_KEY['/' + location.pathname.split('/')[1]] || 'dashboard';
  const props = { token, user };

  useEffect(() => {
    return pollHealth(
      () => setSrvReady(true),
      (status, detail) => { setSrvStatus(status); if (detail) setSrvErrDetail(detail); }
    );
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const qrParam = new URLSearchParams(location.search).get('qr');
  useEffect(() => {
    if (qrParam) { try { sessionStorage.setItem('pending_qr', qrParam); } catch { /* storage unavailable */ } }
  }, [qrParam]);

  const onLogin = (tk, u, entrance) => {
    setAuth(tk, u);
    let pendingQr = null;
    try { pendingQr = sessionStorage.getItem('pending_qr'); } catch { /* storage unavailable */ }
    if (pendingQr) { navigate('/clock?qr=' + encodeURIComponent(pendingQr)); return; }
    // Deep link opened while signed out (WMS「转 HR 工单」→ /tickets?from=wms&new=1, 待办中心 ?open=<id>, …):
    // the login form is shown at that URL (or ProtectedRoute passed it in state) — go back there instead of the entrance default.
    const from = location.state?.from
      || (!['/login', '/', '/site'].includes(location.pathname) ? location.pathname + location.search : null);
    if (from && !from.startsWith('/login')) { navigate(from, { replace: true }); return; }
    const door = entrance && entrancePath(entrance, u);
    if (door) { navigate(door); return; }
    navigate(u.role === 'worker' ? '/worker' : u.role === 'wh' ? '/warehouse-terminal' : u.role === 'client' ? '/client-bi' : ['ceo','chair','operations_director'].includes(u.role) ? '/executive' : '/apps');
  };

  const onLogout = async () => {
    await logout(token);
    clearAuth();
    navigate('/login');
  };

  // Public website: '/' for visitors, '/site' always
  const isPublicPath = location.pathname === '/site' || (location.pathname === '/' && (!token || !user));
  if (isPublicPath) {
    return <Landing onLogin={(entrance) => navigate(token && user ? (entrancePath(entrance, user) || '/') : `/login${entrance ? `?entry=${entrance}` : ''}`)} />;
  }

  if (location.pathname === '/forgot-password' || location.pathname === '/reset-password') {
    return <PasswordRecovery />;
  }

  if (!token || !user) {
    return <Login onLogin={onLogin} srvReady={srvReady} srvStatus={srvStatus} srvErrDetail={srvErrDetail} />;
  }

  if (!srvReady) {
    const isErr = srvStatus === 'error' || srvStatus === 'timeout';
    return (
      <div style={{ position:'fixed',inset:0,display:'flex',flexDirection:'column',alignItems:'center',justifyContent:'center',background:'var(--bg)',gap:16 }}>
        {isErr
          ? <div style={{ fontSize:24 }}>⚠</div>
          : <div style={{ width:32,height:32,border:'3px solid var(--bd)',borderTopColor:'var(--ac)',borderRadius:'50%',animation:'spin 1s linear infinite' }}/>
        }
        <div style={{ fontSize:12,color:'var(--tx3)' }}>{isErr ? t('c.srv_error') : t('c.starting')}</div>
        {srvStatus && !isErr && <div style={{ fontSize:10,color:'var(--tx3)',opacity:.6 }}>{srvStatus}</div>}
        {isErr && <button className="b bga" style={{ marginTop:8,fontSize:11 }} onClick={() => window.location.reload()}>{t('c.retry')}</button>}
      </div>
    );
  }

  // Site QR scanned with the phone camera: confirm clock-in / clock-out, then go to the worker's jobs.
  if (location.pathname === '/clock' && qrParam) {
    const done = () => { try { sessionStorage.removeItem('pending_qr'); } catch { /* ignore */ } navigate(user.role === 'worker' ? '/my-jobs' : '/'); };
    return <div style={{ minHeight: '100dvh', background: 'var(--bg)', padding: 16 }}><QrClock token={token} qr={qrParam} onDone={done} onCancel={done} /></div>;
  }

  if (user.role === 'worker' && location.pathname !== '/clock') {
    return <WorkerMobilePortal token={token} user={user} onLogout={onLogout} />;
  }

  if (location.pathname === '/warehouse-terminal' || location.pathname === '/site-tablet') {
    if (!SITE_TABLET_ROLES.includes(user.role)) return <Navigate to="/" replace />;
    return <SiteTablet token={token} user={user} onLogout={onLogout} onBack={() => navigate(user.role === 'wh' ? '/site-dispatch' : '/apps')} />;
  }

  // External client accounts only have the warehouse dashboard and scoped verification page.
  if (user.role === 'client' && !['/client-bi', '/verifications'].includes(location.pathname)) {
    return <Navigate to="/client-bi" replace />;
  }

  return (
    <AppShell
      user={user}
      currentPage={currentPage}
      onNavigate={(key) => navigate(KEY_TO_PATH[key] || '/')}
      onLogout={onLogout}
    >
      <Routes>
        <Route path="/worker" element={<Navigate to="/" replace />} />
        <Route path="/" element={<ProtectedRoute><Dashboard {...props} /></ProtectedRoute>} />
        <Route path="/executive" element={<ProtectedRoute><ExecutiveDashboard {...props} /></ProtectedRoute>} />
        <Route path="/relationship-scorecards" element={<ProtectedRoute><RelationshipScorecards {...props} /></ProtectedRoute>} />
        <Route path="/employees" element={<ProtectedRoute><Attendance {...props} /></ProtectedRoute>} />
        <Route path="/hr-management" element={<ProtectedRoute><HRManagement {...props} /></ProtectedRoute>} />
        <Route path="/overtime-rewards" element={<ProtectedRoute><OvertimeRewards {...props} /></ProtectedRoute>} />
        <Route path="/management-reports" element={<ProtectedRoute><ManagementReports {...props} /></ProtectedRoute>} />
        <Route path="/employees/:id" element={<ProtectedRoute><PersonnelFile {...props} /></ProtectedRoute>} />
        <Route path="/personnel-changes" element={<ProtectedRoute><PersonnelChanges {...props} /></ProtectedRoute>} />
        <Route path="/finance" element={<ProtectedRoute><Finance {...props} /></ProtectedRoute>} />
        <Route path="/cash-book" element={<ProtectedRoute><CashBook {...props} /></ProtectedRoute>} />
        <Route path="/wage-policy" element={<ProtectedRoute><WagePolicy {...props} /></ProtectedRoute>} />
        <Route path="/short-term" element={<ProtectedRoute><ShortTerm {...props} /></ProtectedRoute>} />
        <Route path="/compliance-hub" element={<ProtectedRoute><ComplianceHub {...props} /></ProtectedRoute>} />
        <Route path="/research" element={<ProtectedRoute><Research {...props} /></ProtectedRoute>} />
        <Route path="/ui-translations" element={<ProtectedRoute><UiTranslations {...props} /></ProtectedRoute>} />
        <Route path="/tickets" element={<ProtectedRoute><Tickets {...props} /></ProtectedRoute>} />
        <Route path="/inbox" element={<ProtectedRoute><Inbox {...props} /></ProtectedRoute>} />
        <Route path="/sla-reports" element={<ProtectedRoute><SlaReports {...props} /></ProtectedRoute>} />
        <Route path="/ausbildung" element={<ProtectedRoute><Ausbildung {...props} /></ProtectedRoute>} />
        <Route path="/skills" element={<ProtectedRoute><Skills {...props} /></ProtectedRoute>} />
        <Route path="/mail" element={<ProtectedRoute><Mail {...props} /></ProtectedRoute>} />
        <Route path="/group" element={<ProtectedRoute><Group {...props} /></ProtectedRoute>} />
        <Route path="/delivery-setup" element={<ProtectedRoute><DeliverySetup {...props} /></ProtectedRoute>} />
        <Route path="/cost-model" element={<ProtectedRoute><CostModel {...props} /></ProtectedRoute>} />
        <Route path="/staffing" element={<ProtectedRoute><StaffingAssignments {...props} /></ProtectedRoute>} />
        <Route path="/relation-network" element={<ProtectedRoute><RelationNetwork {...props} /></ProtectedRoute>} />
        <Route path="/live-board" element={<ProtectedRoute><LiveBoard {...props} /></ProtectedRoute>} />
        <Route path="/issue-monitor" element={<ProtectedRoute><IssueMonitor {...props} /></ProtectedRoute>} />
        <Route path="/wms-links" element={<ProtectedRoute><WmsLinks {...props} /></ProtectedRoute>} />
        <Route path="/warehouse-ops" element={<ProtectedRoute><WarehouseOps {...props} /></ProtectedRoute>} />
        <Route path="/work-stats" element={<ProtectedRoute><WorkStats {...props} /></ProtectedRoute>} />
        <Route path="/site-dispatch" element={<ProtectedRoute><SiteDispatch {...props} /></ProtectedRoute>} />
        <Route path="/record-gaps" element={<ProtectedRoute><RecordGaps {...props} /></ProtectedRoute>} />
        <Route path="/site-access" element={<ProtectedRoute><SiteAccess {...props} /></ProtectedRoute>} />
        <Route path="/org-chart" element={<ProtectedRoute><OrgChart {...props} /></ProtectedRoute>} />
        <Route path="/apps" element={<ProtectedRoute><AppCenter {...props} keyToPath={KEY_TO_PATH} /></ProtectedRoute>} />
        <Route path="/my-payslips" element={<ProtectedRoute><MyPayslips {...props} /></ProtectedRoute>} />
        <Route path="/leads" element={<ProtectedRoute><Leads {...props} /></ProtectedRoute>} />
        <Route path="/customer-projects" element={<ProtectedRoute><CustomerProjects {...props} /></ProtectedRoute>} />
        <Route path="/templates" element={<ProtectedRoute><Templates {...props} /></ProtectedRoute>} />
        <Route path="/sop" element={<ProtectedRoute><Sop {...props} /></ProtectedRoute>} />
        <Route path="/timesheets" element={<ProtectedRoute><Timesheets {...props} /></ProtectedRoute>} />
        <Route path="/clock-cases" element={<ProtectedRoute><ClockCorrectionCases {...props} /></ProtectedRoute>} />
        <Route path="/clock-corrections" element={<ProtectedRoute><ClockCorrectionDesk {...props} /></ProtectedRoute>} />
        <Route path="/verifications" element={<ProtectedRoute><Verifications {...props} /></ProtectedRoute>} />
        <Route path="/schedules" element={<ProtectedRoute><Schedules {...props} /></ProtectedRoute>} />
        <Route path="/clock" element={<ProtectedRoute><Clock {...props} /></ProtectedRoute>} />
        <Route path="/permission-delegation" element={<ProtectedRoute><PermissionDelegation {...props} /></ProtectedRoute>} />
        <Route path="/role-confirm" element={<ProtectedRoute><RoleConfirm {...props} /></ProtectedRoute>} />
        <Route path="/prestart" element={<ProtectedRoute><Prestart {...props} /></ProtectedRoute>} />
        <Route path="/settlements" element={<ProtectedRoute><Settlements {...props} /></ProtectedRoute>} />
        <Route path="/containers" element={<ProtectedRoute><Containers {...props} /></ProtectedRoute>} />
        <Route path="/quotations" element={<ProtectedRoute><Quotations {...props} /></ProtectedRoute>} />
        <Route path="/cost-calc" element={<ProtectedRoute><Quotations {...props} /></ProtectedRoute>} />
        <Route path="/referrals" element={<ProtectedRoute><Referrals {...props} /></ProtectedRoute>} />
        <Route path="/commissions" element={<ProtectedRoute><Commissions {...props} /></ProtectedRoute>} />
        <Route path="/suppliers" element={<ProtectedRoute><Suppliers {...props} /></ProtectedRoute>} />
        <Route path="/warehouses" element={<ProtectedRoute><WarehouseRates {...props} /></ProtectedRoute>} />
        <Route path="/logs" element={<ProtectedRoute><AuditLogs {...props} /></ProtectedRoute>} />
        <Route path="/dispatch" element={<ProtectedRoute><Dispatch {...props} /></ProtectedRoute>} />
        <Route path="/talent" element={<ProtectedRoute><Talent {...props} /></ProtectedRoute>} />
        <Route path="/recruit" element={<ProtectedRoute><Recruit {...props} /></ProtectedRoute>} />
        <Route path="/messages" element={<ProtectedRoute><Messages {...props} /></ProtectedRoute>} />
        <Route path="/integrations" element={<ProtectedRoute><Integrations {...props} /></ProtectedRoute>} />
        <Route path="/client-bi" element={<ProtectedRoute><ClientBI {...props} /></ProtectedRoute>} />
        <Route path="/client-preview" element={<ProtectedRoute><ClientBI {...props} /></ProtectedRoute>} />
        <Route path="/operations" element={<ProtectedRoute><Operations {...props} /></ProtectedRoute>} />
        <Route path="/performance" element={<ProtectedRoute><Performance {...props} /></ProtectedRoute>} />
        <Route path="/admin" element={<ProtectedRoute><AdminDashboard {...props} /></ProtectedRoute>} />
        <Route path="/admin-workspace" element={<ProtectedRoute><AdminWorkspace {...props} /></ProtectedRoute>} />
        <Route path="/automation" element={<ProtectedRoute><AutomationCenter {...props} /></ProtectedRoute>} />
        <Route path="/admin-flows" element={<ProtectedRoute><AdminFlows {...props} /></ProtectedRoute>} />
        <Route path="/users" element={<ProtectedRoute><Users {...props} /></ProtectedRoute>} />
        <Route path="/settings" element={<ProtectedRoute><Settings {...props} /></ProtectedRoute>} />
        <Route path="/login" element={<Navigate to={entrancePath(new URLSearchParams(location.search).get('entry'), user) || '/'} replace />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </AppShell>
  );
}

