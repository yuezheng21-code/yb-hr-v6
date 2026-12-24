import { Suspense, memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Routes, Route, Navigate, useNavigate, useLocation } from 'react-router-dom';
import { useAuth } from './context/AuthContext.jsx';
import { useLang } from './context/LangContext.jsx';
import { AppShell } from './components/layout/index.js';
import TabBar from './components/layout/TabBar.jsx';
import ErrorBoundary from './components/ErrorBoundary.jsx';
import { PageTabContext, PageTabsControl } from './context/PageTabContext.jsx';
import * as pageTabs from './services/pageTabs.js';
import { NAV_ITEMS } from './router/index.jsx';
import { uiText } from './i18n/uiText.js';
import { pollHealth } from './services/api.js';
import { logout } from './services/auth.js';
import { brandCompanyName, brandSystemName } from './brand.js';
import { entrancePath } from './services/entrances.js';
import { lazyPage, preloadPages } from './services/lazyPage.js';

const Login = lazyPage(() => import('./pages/Login.jsx'));
const PasswordRecovery = lazyPage(() => import('./pages/PasswordRecovery.jsx'));
const Dashboard = lazyPage(() => import('./pages/Dashboard.jsx'));
const ExecutiveDashboard = lazyPage(() => import('./pages/ExecutiveDashboard.jsx'));
const RelationshipScorecards = lazyPage(() => import('./pages/RelationshipScorecards.jsx'));
const Attendance = lazyPage(() => import('./pages/Attendance.jsx'));
const HRManagement = lazyPage(() => import('./pages/HRManagement.jsx'));
const OvertimeRewards = lazyPage(() => import('./pages/OvertimeRewards.jsx'));
const ManagementReports = lazyPage(() => import('./pages/ManagementReports.jsx'));
const Timesheets = lazyPage(() => import('./pages/Timesheets.jsx'));
const ClockCorrectionCases = lazyPage(() => import('./pages/ClockCorrectionCases.jsx'));
const ClockCorrectionDesk = lazyPage(() => import('./pages/ClockCorrectionDesk.jsx'));
const Verifications = lazyPage(() => import('./pages/Verifications.jsx'));
const Schedules = lazyPage(() => import('./pages/Schedules.jsx'));
const Clock = lazyPage(() => import('./pages/Clock.jsx'));
const Settlements = lazyPage(() => import('./pages/Settlements.jsx'));
const Containers = lazyPage(() => import('./pages/Containers.jsx'));
const Quotations = lazyPage(() => import('./pages/Quotations.jsx'));
const Referrals = lazyPage(() => import('./pages/Referrals.jsx'));
const Commissions = lazyPage(() => import('./pages/Commissions.jsx'));
const Suppliers = lazyPage(() => import('./pages/Suppliers.jsx'));
const WarehouseRates = lazyPage(() => import('./pages/WarehouseRates.jsx'));
const AuditLogs = lazyPage(() => import('./pages/AuditLogs.jsx'));
const Dispatch = lazyPage(() => import('./pages/Dispatch.jsx'));
const Talent = lazyPage(() => import('./pages/Talent.jsx'));
const Recruit = lazyPage(() => import('./pages/Recruit.jsx'));
const Messages = lazyPage(() => import('./pages/Messages.jsx'));
const AdminDashboard = lazyPage(() => import('./pages/admin/AdminDashboard.jsx'));
const AdminWorkspace = lazyPage(() => import('./pages/admin/AdminWorkspace.jsx'));
const AdminFlows = lazyPage(() => import('./pages/admin/AdminFlows.jsx'));
const AutomationCenter = lazyPage(() => import('./pages/AutomationCenter.jsx'));
const Users = lazyPage(() => import('./pages/admin/Users.jsx'));
const Settings = lazyPage(() => import('./pages/admin/Settings.jsx'));
const Integrations = lazyPage(() => import('./pages/Integrations.jsx'));
const Operations = lazyPage(() => import('./pages/Operations.jsx'));
const ClientBI = lazyPage(() => import('./pages/ClientBI.jsx'));
const Performance = lazyPage(() => import('./pages/Performance.jsx'));
const PersonnelFile = lazyPage(() => import('./pages/PersonnelFile.jsx'));
const Templates = lazyPage(() => import('./pages/Templates.jsx'));
const Sop = lazyPage(() => import('./pages/Sop.jsx'));
const TrainingGame = lazyPage(() => import('./pages/TrainingGame.jsx'));
const Landing = lazyPage(() => import('./pages/Landing.jsx'));
const Leads = lazyPage(() => import('./pages/Leads.jsx'));
const CustomerProjects = lazyPage(() => import('./pages/CustomerProjects.jsx'));
const Finance = lazyPage(() => import('./pages/Finance.jsx'));
const CashBook = lazyPage(() => import('./pages/CashBook.jsx'));
const WagePolicy = lazyPage(() => import('./pages/WagePolicy.jsx'));
const ShortTerm = lazyPage(() => import('./pages/ShortTerm.jsx'));
const ComplianceHub = lazyPage(() => import('./pages/ComplianceHub.jsx'));
const Research = lazyPage(() => import('./pages/Research.jsx'));
const UiTranslations = lazyPage(() => import('./pages/admin/UiTranslations.jsx'));
const Tickets = lazyPage(() => import('./pages/Tickets.jsx'));
const Inbox = lazyPage(() => import('./pages/Inbox.jsx'));
const SlaReports = lazyPage(() => import('./pages/SlaReports.jsx'));
const Ausbildung = lazyPage(() => import('./pages/Ausbildung.jsx'));
const Skills = lazyPage(() => import('./pages/Skills.jsx'));
const Mail = lazyPage(() => import('./pages/Mail.jsx'));
const Group = lazyPage(() => import('./pages/Group.jsx'));
const DeliverySetup = lazyPage(() => import('./pages/DeliverySetup.jsx'));
const CostModel = lazyPage(() => import('./pages/CostModel.jsx'));
const StaffingAssignments = lazyPage(() => import('./pages/StaffingAssignments.jsx'));
const MyPayslips = lazyPage(() => import('./pages/MyPayslips.jsx'));
const PersonnelChanges = lazyPage(() => import('./pages/PersonnelChanges.jsx'));
const WorkerMobilePortal = lazyPage(() => import('./pages/WorkerMobilePortal.jsx'));
const SiteTablet = lazyPage(() => import('./pages/SiteTablet.jsx'));
const PermissionDelegation = lazyPage(() => import('./pages/PermissionDelegation.jsx'));
const RoleConfirm = lazyPage(() => import('./pages/RoleConfirm.jsx'));
const Prestart = lazyPage(() => import('./pages/Prestart.jsx'));
const OnboardingDocs = lazyPage(() => import('./pages/OnboardingDocs.jsx'));
const AgentsCenter = lazyPage(() => import('./pages/AgentsCenter.jsx'));
const OfficeOnboarding = lazyPage(() => import('./components/OfficeOnboarding.jsx'));
const OvertimeAnalysis = lazyPage(() => import('./pages/OvertimeAnalysis.jsx'));
const AppCenter = lazyPage(() => import('./pages/AppCenter.jsx'));
const OrgChart = lazyPage(() => import('./pages/OrgChart.jsx'));
const LiveBoard = lazyPage(() => import('./pages/LiveBoard.jsx'));
const SiteDispatch = lazyPage(() => import('./pages/SiteDispatch.jsx'));
const RecordGaps = lazyPage(() => import('./pages/RecordGaps.jsx'));   // 0.14 零计件与待归属
const SiteAccess = lazyPage(() => import('./pages/SiteAccess.jsx'));   // 0.6 进场与待归属
const IssueMonitor = lazyPage(() => import('./pages/IssueMonitor.jsx'));
const WorkStats = lazyPage(() => import('./pages/WorkStats.jsx'));
const WmsLinks = lazyPage(() => import('./pages/WmsLinks.jsx'));
const WarehouseOps = lazyPage(() => import('./pages/WarehouseOps.jsx'));
const QrClock = lazyPage(() => import('./components/QrClock.jsx'));
const RelationNetwork = lazyPage(() => import('./pages/RelationNetwork.jsx'));

function PageFallback() {
  return (
    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', minHeight: 220 }}>
      <div style={{ width: 26, height: 26, border: '3px solid var(--bd)', borderTopColor: 'var(--ac)', borderRadius: '50%', animation: 'spin 1s linear infinite' }} />
    </div>
  );
}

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
  '/templates': 'templates', '/sop': 'sop', '/training-game': 'training_game', '/leads': 'leads', '/customer-projects': 'customer_projects', '/finance': 'finance', '/cash-book': 'cash_book', '/wage-policy': 'wage_policy', '/short-term': 'short_term', '/compliance-hub': 'compliance_hub', '/research': 'research', '/ui-translations': 'ui_translations', '/tickets': 'tickets', '/inbox': 'inbox', '/sla-reports': 'sla_reports', '/ausbildung': 'ausbildung', '/skills': 'skills','/mail': 'mail', '/group': 'group', '/my-payslips': 'my_payslips',
  '/users': 'users', '/settings': 'settings',
  '/permission-delegation': 'permission_delegation',
  '/role-confirm': 'role_confirm',
  '/prestart': 'prestart',
  '/onboarding-docs': 'onboarding_docs',
  '/agents': 'agents',
  '/overtime-analysis': 'overtime_analysis',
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

/** Every page of the office app, for one location: the page on screen, or a page kept in a background tab
 *  (services/pageTabs.js). Memoised, so a background tab does not render again while other tabs are used. */
const AppRoutes = memo(function AppRoutes({ loc, token, user }) {
  const props = { token, user };
  return (
    <ErrorBoundary>
    <Suspense fallback={<PageFallback />}>
    <Routes location={loc}>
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
    <Route path="/training-game" element={<ProtectedRoute><TrainingGame {...props} /></ProtectedRoute>} />
    <Route path="/timesheets" element={<ProtectedRoute><Timesheets {...props} /></ProtectedRoute>} />
    <Route path="/clock-cases" element={<ProtectedRoute><ClockCorrectionCases {...props} /></ProtectedRoute>} />
    <Route path="/clock-corrections" element={<ProtectedRoute><ClockCorrectionDesk {...props} /></ProtectedRoute>} />
    <Route path="/verifications" element={<ProtectedRoute><Verifications {...props} /></ProtectedRoute>} />
    <Route path="/schedules" element={<ProtectedRoute><Schedules {...props} /></ProtectedRoute>} />
    <Route path="/clock" element={<ProtectedRoute><Clock {...props} /></ProtectedRoute>} />
    <Route path="/permission-delegation" element={<ProtectedRoute><PermissionDelegation {...props} /></ProtectedRoute>} />
    <Route path="/role-confirm" element={<ProtectedRoute><RoleConfirm {...props} /></ProtectedRoute>} />
    <Route path="/prestart" element={<ProtectedRoute><Prestart {...props} /></ProtectedRoute>} />
    <Route path="/onboarding-docs" element={<ProtectedRoute><OnboardingDocs {...props} /></ProtectedRoute>} />
    <Route path="/agents" element={<ProtectedRoute><AgentsCenter {...props} /></ProtectedRoute>} />
    <Route path="/overtime-analysis" element={<ProtectedRoute><OvertimeAnalysis {...props} /></ProtectedRoute>} />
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
    <Route path="/login" element={<Navigate to={entrancePath(new URLSearchParams(loc.search).get('entry'), user) || '/'} replace />} />
    <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
    </Suspense>
    </ErrorBoundary>
  );
});

/** One open page. A page in a background tab stays mounted (its filters, inputs and scroll survive) but is hidden. */
function PageTab({ tabKey, active, onTitle, children }) {
  const setTitle = useCallback(title => onTitle(tabKey, title), [tabKey, onTitle]);
  const value = useMemo(() => ({ active, setTitle }), [active, setTitle]);
  return (
    <PageTabContext.Provider value={value}>
      <div className="ptab-panel" style={active ? undefined : { display: 'none' }}>{children}</div>
    </PageTabContext.Provider>
  );
}

// Paths that never become a tab: the sign-in redirect and the full-screen terminals.
const NO_TAB = new Set(['/login', '/worker', '/warehouse-terminal', '/site-tablet']);
function tabbable(pathname) {
  const parts = pathname.split('/').filter(Boolean);
  const top = '/' + (parts[0] || '');
  if (!PATH_TO_KEY[top] || NO_TAB.has(top)) return false;
  return parts.length <= 1 || (parts.length === 2 && pageTabs.DETAIL_PAGES.includes(top));
}
const knownTabPath = path => tabbable(path) && pageTabs.tabKeyOf(path) === path;
function readStored(key) { try { return localStorage.getItem(key); } catch { return null; } }
function writeStored(key, value) { try { localStorage.setItem(key, value); } catch { /* storage unavailable */ } }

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

  // ── 标签页 (services/pageTabs.js): every office screen, phones too (the worker app and the site tablet are apps of
  // their own; a client account has two pages) ──
  const tabsOn = !!user && !['client', 'worker'].includes(user.role);
  // Office screens stay open all day and across releases: the pages not opened yet are fetched in the background once
  // the app has settled (services/lazyPage.js). The worker app and the client pages are one page each: nothing to fetch.
  useEffect(() => {
    if (!tabsOn || !srvReady) return undefined;
    const timer = setTimeout(() => { preloadPages(); }, 4000);
    return () => clearTimeout(timer);
  }, [tabsOn, srvReady]);
  const userKey = user ? pageTabs.storageKey(user) : null;
  const [tabs, setTabs] = useState([]);
  const restoredFor = useRef(null);
  const mounted = useRef(new Set());
  // Which tab this location is shown in, decided once per navigation (pageTabs.resolveTab): the tab it names, the tab
  // on screen when a page navigates within itself, else an open tab of that page or a new one.
  const resolved = useRef({ locKey: null, key: null });
  const lastActive = useRef(null);
  let activeKey = null;
  if (tabsOn && tabbable(location.pathname)) {
    if (resolved.current.locKey !== location.key) {
      resolved.current = { locKey: location.key, key: pageTabs.resolveTab(tabs, location, lastActive.current, k => mounted.current.has(k)) };
    }
    activeKey = resolved.current.key;
    lastActive.current = activeKey;
  } else if (!tabsOn && tabbable(location.pathname)) {
    activeKey = pageTabs.tabKeyOf(location.pathname);
  }
  useEffect(() => {
    if (!tabsOn || !userKey) return;
    const saved = restoredFor.current !== userKey ? pageTabs.parseTabs(readStored(userKey), knownTabPath) : null;
    restoredFor.current = userKey;
    setTabs(prev => {
      const base = saved || prev;
      return activeKey ? pageTabs.upsertTab(base, location, { key: activeKey, now: Date.now() }) : base;
    });
  }, [location, activeKey, tabsOn, userKey]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (tabsOn && userKey && restoredFor.current === userKey && tabs.length) writeStored(userKey, pageTabs.serializeTabs(tabs));
  }, [tabs, tabsOn, userKey]);
  // The tab of a page just opened shows at once, before the effect above has stored it.
  const shownTabs = activeKey && !tabs.some(tab => tab.key === activeKey) ? pageTabs.upsertTab(tabs, location, { key: activeKey }) : tabs;
  const tabsRef = useRef(shownTabs);
  tabsRef.current = shownTabs;
  const activeRef = useRef(activeKey);
  activeRef.current = activeKey;
  if (activeKey) mounted.current.add(activeKey);

  // a navigation that names its tab, so the right one of several tabs of a page is shown
  const showTab = useCallback(tab => navigate(pageTabs.hrefOf(tab), { state: { ptab: tab.key } }), [navigate]);
  const goTab = useCallback(tab => { if (tab.key !== activeRef.current) showTab(tab); }, [showTab]);
  const dropTab = useCallback((key, goTo = null) => {
    const result = pageTabs.closeTab(tabsRef.current, key, activeRef.current, goTo);
    mounted.current.delete(key);
    setTabs(result.tabs);
    if (typeof result.go === 'string') navigate(result.go);
    else if (result.go) showTab(result.go);
  }, [navigate, showTab]);
  const copyTab = useCallback(tab => {
    const result = pageTabs.duplicateTab(tabsRef.current, tab.key);
    if (!result.key) return;
    setTabs(result.tabs);
    showTab(result.tabs.find(t => t.key === result.key));
  }, [showTab]);
  const keepOnly = useCallback(next => {
    const keys = new Set(next.map(tab => tab.key));
    for (const key of [...mounted.current]) if (!keys.has(key)) mounted.current.delete(key);
    setTabs(next);
  }, []);
  const tabTitle = useCallback((key, title) => setTabs(prev => pageTabs.setTitle(prev, key, title)), []);
  const tabsControl = useMemo(() => ({ enabled: tabsOn, closeActive: goTo => activeRef.current && dropTab(activeRef.current, goTo) }), [tabsOn, dropTab]);
  const labelOf = useCallback(tab => {
    const item = NAV_ITEMS.find(n => n.key === PATH_TO_KEY[pageTabs.parentOf(tab.key)]);
    const page = item?.label ? uiText(item.label) : item?.labelKey ? t(item.labelKey) : tab.key;
    const label = pageTabs.isDetailKey(tab.key) ? (tab.title || `${page} · ${uiText('详情')}`) : page;
    const n = pageTabs.instanceOf(tab.key);
    return n > 1 ? `${label} (${n})` : label;
  }, [t, lang]); // eslint-disable-line react-hooks/exhaustive-deps

  // Each tab keeps its own scroll position in the shared content area.
  const ctRef = useRef(null);
  const scrolls = useRef({});
  const onCtScroll = useCallback(e => { if (activeRef.current) scrolls.current[activeRef.current] = e.currentTarget.scrollTop; }, []);
  useLayoutEffect(() => {
    if (tabsOn && activeKey && ctRef.current) ctRef.current.scrollTop = scrolls.current[activeKey] || 0;
  }, [activeKey, tabsOn]);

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
    return (
      <ErrorBoundary><Suspense fallback={<PageFallback />}>
        <Landing onLogin={(entrance) => navigate(token && user ? (entrancePath(entrance, user) || '/') : `/login${entrance ? `?entry=${entrance}` : ''}`)} />
      </Suspense></ErrorBoundary>
    );
  }

  if (location.pathname === '/forgot-password' || location.pathname === '/reset-password') {
    return <ErrorBoundary><Suspense fallback={<PageFallback />}><PasswordRecovery /></Suspense></ErrorBoundary>;
  }

  if (!token || !user) {
    return <ErrorBoundary><Suspense fallback={<PageFallback />}><Login onLogin={onLogin} srvReady={srvReady} srvStatus={srvStatus} srvErrDetail={srvErrDetail} /></Suspense></ErrorBoundary>;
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
    return (
      <div style={{ minHeight: '100dvh', background: 'var(--bg)', padding: 16 }}>
        <ErrorBoundary><Suspense fallback={<PageFallback />}><QrClock token={token} qr={qrParam} onDone={done} onCancel={done} /></Suspense></ErrorBoundary>
      </div>
    );
  }

  if (user.role === 'worker' && location.pathname !== '/clock') {
    return <ErrorBoundary><Suspense fallback={<PageFallback />}><WorkerMobilePortal token={token} user={user} onLogout={onLogout} /></Suspense></ErrorBoundary>;
  }

  if (location.pathname === '/warehouse-terminal' || location.pathname === '/site-tablet') {
    if (!SITE_TABLET_ROLES.includes(user.role)) return <Navigate to="/" replace />;
    return (
      <ErrorBoundary><Suspense fallback={<PageFallback />}>
        <SiteTablet token={token} user={user} onLogout={onLogout} onBack={() => navigate(user.role === 'wh' ? '/site-dispatch' : '/apps')} />
      </Suspense></ErrorBoundary>
    );
  }

  // External client accounts only have the warehouse dashboard and scoped verification page.
  if (user.role === 'client' && !['/client-bi', '/verifications'].includes(location.pathname)) {
    return <Navigate to="/client-bi" replace />;
  }

  // The page on screen, plus every tab opened before that is still open (mounted once shown, then kept).
  const panels = (
    <>
      {!activeKey && <AppRoutes loc={location} token={token} user={user} />}
      {shownTabs.filter(tab => tab.key === activeKey || mounted.current.has(tab.key)).map(tab => {
        const on = tab.key === activeKey;
        return (
          <PageTab key={`${tab.key}#${tab.nonce || 0}`} tabKey={tab.key} active={on} onTitle={tabTitle}>
            <AppRoutes loc={on ? location : (tab.loc || { pathname: tab.path, search: tab.search, hash: '', state: null, key: tab.key })} token={token} user={user} />
          </PageTab>
        );
      })}
    </>
  );

  return (
    <PageTabsControl.Provider value={tabsControl}>
    <AppShell
      user={user}
      currentPage={currentPage}
      onNavigate={(key) => {
        // A page already open in a tab comes back as it was left (its query too).
        const path = KEY_TO_PATH[key] || '/';
        const open = tabsOn && tabsRef.current.filter(tab => pageTabs.baseOf(tab.key) === path).sort((a, b) => (b.used || 0) - (a.used || 0))[0];
        if (open) showTab(open); else navigate(path);
      }}
      onLogout={onLogout}
      ctRef={ctRef}
      onCtScroll={tabsOn ? onCtScroll : undefined}
      tabBar={tabsOn ? (
        <TabBar
          tabs={shownTabs} activeKey={activeKey} labelOf={labelOf}
          onSelect={goTab} onClose={tab => dropTab(tab.key)} onDuplicate={copyTab}
          onRefresh={tab => setTabs(prev => pageTabs.refreshTab(prev, tab.key))}
          onCloseOthers={tab => { keepOnly(pageTabs.closeOthers(tabsRef.current, tab.key)); if (tab.key !== activeKey) showTab(tab); }}
          onCloseRight={tab => {
            const next = pageTabs.closeRight(tabsRef.current, tab.key);
            keepOnly(next);
            if (activeKey && !next.some(t => t.key === activeKey)) showTab(tab);
          }}
          onCloseAll={() => { keepOnly(pageTabs.closeAll(tabsRef.current)); if (activeKey !== pageTabs.HOME_PATH) navigate(pageTabs.HOME_PATH); }}
        />
      ) : null}
    >
      {/* 入职材料 (F-47): an office hire hands the documents in here; shown only while something is owed */}
      {tabsOn && <ErrorBoundary><Suspense fallback={null}><OfficeOnboarding token={token} /></Suspense></ErrorBoundary>}
      {tabsOn ? panels : <AppRoutes loc={location} token={token} user={user} />}
    </AppShell>
    </PageTabsControl.Provider>
  );
}

