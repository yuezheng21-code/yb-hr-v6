/**
 * Application routes definition.
 * NAV_ITEMS is the master list for both the sidebar and route rendering.
 * `{ group }` entries start a sidebar section: 公司 / 运营 / 人事 / 财务 / 行政 / 客户 / 前端 (front-line self-service).
 */

import {
  BadgeCheck, BadgePercent, Bot, Boxes, CalendarClock, Coins, GraduationCap,Languages, Library, LifeBuoy, MailOpen, Scale, ShieldCheck, LayoutGrid, Network, Share2, MonitorPlay, ListChecks, Siren, ChartColumn, FileChartColumn, BarChart3, Banknote, Receipt, BookOpen, FileSignature, Building2, Calculator, ClipboardList, Clock3, Container, FileText, Gauge, Gift, Hourglass, Inbox, LayoutDashboard, Link2, Mail, QrCode, ScrollText, Send, Settings, Star, Target, Timer, Trophy, UserCog, Users, Wallet, Warehouse, Gamepad2
} from 'lucide-react';

// A role is listed for an entry only if the server lets it use the page. The patrol's page sweep (scripts/patrol/
// sweep.cjs) opens every entry as every role; on 2026-11-20 it found these, now taken out: 仪表盘 / 周报月报 / 企业研究
// for 行政 (the interfaces refuse the role), 集团公司 for 运营经理 (a warehouse-scoped role is refused every
// company-wide interface), 财务中心 for 运营经理 (no tab of it is for the role), 组织架构图 for a supplier account
// (the departments are refused to outside accounts). 企业研究 / 知识库 is closed to supplier accounts on the server too.
export const NAV_ITEMS = [
  // 菜单分组 (2026-11-16, owner: 「细分类一下，拉出来太杂」): by department, the bigger departments split by kind of work
  { group: '我的工作' },
  { key: 'inbox',           icon: Inbox, label: '待办中心',          roles: ['admin','office_admin','hr','fin','mgr','wh','sup','operations_director','regional_manager','warehouse_manager','team_leader','ceo','chair'] },
  // F-48 智能体: what the agents found and hand to this person (routers/agents.READ_ROLES)
  { key: 'agents',          icon: Bot, label: '智能体',            roles: ['admin','ceo','chair','hr','fin','office_admin','mgr','wh','operations_director','regional_manager','warehouse_manager','team_leader'] },
  { key: 'apps',           icon: LayoutGrid, label: '应用中心',        roles: ['admin','office_admin','hr','wh','fin','mgr','sup','worker','client','chair','ceo','operations_director','regional_manager','warehouse_manager','team_leader'] },
  { key: 'dashboard',       icon: LayoutDashboard, labelKey: 'nav.dashboard',       roles: ['admin','hr','wh','fin','mgr','sup','operations_director','regional_manager','warehouse_manager','team_leader','ceo','chair'] },
  { key: 'messages',        icon: Mail, labelKey: 'nav.messages',         roles: ['admin','office_admin','hr','wh','fin','mgr','sup','worker'] },
  { key: 'clock',           icon: Timer, labelKey: 'nav.clock',            roles: ['admin','hr','wh','fin','mgr','worker','sup','chair','ceo','operations_director','regional_manager','warehouse_manager','team_leader'] },
  { key: 'my_payslips',     icon: Receipt, labelKey: 'nav.my_payslips',     roles: ['worker'] },
  { group: '管理层' },
  { key: 'executive', icon: Gauge, label: '集团董事长 / CEO', roles: ['admin','ceo','chair','operations_director'] },
  { key: 'group',           icon: Building2, label: '集团公司与内部结算', roles: ['admin','office_admin','fin','hr','ceo','chair','operations_director'] },
  { key: 'management_reports', icon: ScrollText, label: '周报 / 月报 / 通告', roles: ['admin','hr','wh','fin','mgr','sup','operations_director','regional_manager','warehouse_manager','team_leader','ceo','chair'] },
  { key: 'relation_network', icon: Share2, label: '关系网',          roles: ['admin','hr','fin','mgr','wh','operations_director','regional_manager','warehouse_manager','team_leader','ceo','chair'] },
  { key: 'relationship_scorecards', icon: Star, label: '合作方 / 人员评分', roles: ['admin','hr','fin','mgr','wh','operations_director','regional_manager','warehouse_manager','team_leader','ceo','chair'] },
  { group: '运营 · 现场' },
  { key: 'live_board',      icon: MonitorPlay, label: '实时作业看板',     roles: ['admin','hr','mgr','wh','fin','warehouse_manager','team_leader','operations_director','regional_manager','ceo','chair'] },
  { key: 'site_dispatch',   icon: ListChecks, label: '现场派工',         roles: ['admin','hr','mgr','wh','warehouse_manager','team_leader','operations_director','regional_manager'] },
  // 仓库作业 (docs/HR与WMS仓库打通方案.md 4.7): 甲方 → 片区 → 仓, WMS status, people today, open jobs; backend SITE_OPS_ROLES
  { key: 'warehouse_ops',   icon: Warehouse, label: '仓库作业',      roles: ['admin','operations_director','regional_manager','warehouse_manager','mgr','wh','team_leader'] },
  { key: 'warehouse_terminal', icon: QrCode, label: '现场平板', roles: ['admin','hr','wh','mgr','warehouse_manager','team_leader','operations_director','regional_manager'] },
  { key: 'issue_monitor',   icon: Siren, label: '问题监控',           roles: ['admin','hr','mgr','wh','fin','warehouse_manager','team_leader','operations_director','regional_manager','ceo','chair'] },
  // 0.6 进场与待归属: the 待归属 queue (site leads read their sites'), the home / secondary report and the switch (HR / admin)
  { key: 'site_access',     icon: ListChecks, label: '进场与待归属', roles: ['admin','hr','mgr','wh','warehouse_manager','operations_director','regional_manager'] },
  { group: '运营 · 工时考勤' },
  { key: 'schedules',       icon: Hourglass, labelKey: 'nav.schedules',        roles: ['admin','hr','mgr'] },
  { key: 'timesheets',      icon: Clock3, labelKey: 'nav.timesheets',       roles: ['admin','hr','wh','fin','mgr','sup'] },
  // 超时分析 (F-43): long days by site / weekday / customer / person; backend OVERTIME_ANALYSIS_ROLES
  { key: 'overtime_analysis', icon: BarChart3, label: '超时分析', roles: ['admin','hr','fin','mgr','wh','operations_director','regional_manager','warehouse_manager','ceo','chair'] },
  { key: 'clock_corrections', icon: Clock3, label: '打卡更正', roles: ['admin','hr','mgr','wh','warehouse_manager','team_leader','operations_director','regional_manager'] },
  { key: 'clock_cases', icon: ClipboardList, label: '工时更正案件', roles: ['admin','chair','ceo','operations_director','regional_manager','warehouse_manager','mgr','wh'] },
  { key: 'verifications',   icon: ClipboardList, label: '三方核验', roles: ['admin','hr','wh','fin','mgr','sup','worker','client'] },
  // 0.14 零计件与待归属: WMS jobs closed without pieces, unmatched WMS actions (read-only) and unlinked records to assign
  { key: 'record_gaps',     icon: ClipboardList, label: '零计件与待归属', roles: ['admin','hr','mgr','fin','wh','operations_director','regional_manager','warehouse_manager','team_leader','ceo','chair'] },
  { group: '运营 · 数据报表' },
  { key: 'work_stats',      icon: ChartColumn, label: '统计看板',     roles: ['admin','hr','mgr','wh','fin','warehouse_manager','team_leader','operations_director','regional_manager','ceo','chair'] },
  { key: 'performance',     icon: Trophy, labelKey: 'nav.performance',      roles: ['admin','wh','fin','mgr','sup','worker','operations_director','regional_manager','warehouse_manager','team_leader','ceo','chair'] },
  { key: 'sla_reports',     icon: FileChartColumn, label: 'SLA 月报',   roles: ['admin','hr','mgr','wh','fin','warehouse_manager','team_leader','operations_director','regional_manager','ceo','chair'] },
  { key: 'operations',      icon: ClipboardList, labelKey: 'nav.operations',       roles: ['admin','hr','wh','fin','mgr','sup','operations_director','regional_manager','warehouse_manager','team_leader'] },
  { key: 'containers',      icon: Container, labelKey: 'nav.containers',       roles: ['admin','hr','wh','mgr'] },
  { group: '运营 · 编制与仓库' },
  { key: 'staffing',        icon: Users, label: '驻场编制', roles: ['admin','hr','mgr','wh','sup'] },
  { key: 'dispatch',        icon: Send, label: '用工需求',         roles: ['admin','hr','mgr'] },
  { key: 'warehouses',      icon: Warehouse, label: '仓库',  roles: ['admin','hr','mgr','wh'] }, // was 仓库价格配置 (nav.warehouse_rates); route and key unchanged
  // 客户仓 WMS is admin's 高级设置 now (deployments, hand-made pairing, overrides); managers enter the WMS from 仓库作业,
  // workers from 我的作业 (仓库扫码作业), clients from /client-bi. operations_director stays for 工单映射 (backend MAPPING_ROLES).
  { key: 'wms_links',       icon: Boxes, label: '客户仓 WMS（高级设置）', roles: ['admin','operations_director'] },
  { group: '人事 · 员工与组织' },
  { key: 'employees',       icon: Users, labelKey: 'nav.employees',       roles: ['admin','hr','wh','fin','mgr','sup'] },
  { key: 'org_chart',       icon: Network, label: '组织架构图',      roles: ['admin','office_admin','hr','wh','fin','mgr'] },
  { key: 'hr_management',   icon: UserCog, label: '人事管理', roles: ['admin','hr','wh','fin','mgr','sup'] },
  { key: 'personnel_changes', icon: ClipboardList, label: '工人变更汇总', roles: ['admin','hr','wh','fin','mgr','sup'] },
  { key: 'onboarding_docs', icon: FileText, label: '入职材料',         roles: ['admin','hr'] },
  { key: 'prestart',        icon: BadgeCheck, label: '岗前准备',         roles: ['admin','hr','wh','warehouse_manager','mgr'] },
  { key: 'skills',          icon: BadgeCheck, label: '技能与资质', roles: ['admin','hr','mgr','wh','sup','warehouse_manager','team_leader','operations_director','regional_manager'] },
  { group: '人事 · 招聘与用工' },
  { key: 'recruit',         icon: Target, labelKey: 'nav.recruit',          roles: ['admin','hr','mgr'] },
  { key: 'talent',          icon: Star, labelKey: 'nav.talent',           roles: ['admin','hr','mgr'] },
  { key: 'referrals',       icon: Gift, labelKey: 'nav.referrals',        roles: ['admin','hr','mgr'] },
  { key: 'short_term',      icon: CalendarClock, label: '临时用工 70 天',   roles: ['admin','hr','fin'] },
  { key: 'ausbildung',      icon: GraduationCap, label: '学徒 / Ausbildung', roles: ['admin','hr','fin','ceo','chair'] },
  { group: '人事 · 薪酬与政策' },
  { key: 'overtime_rewards', icon: Trophy, label: '奖励积分', roles: ['admin','hr','wh','mgr','warehouse_manager','team_leader'] },
  { key: 'wage_policy',     icon: Scale, label: '政策变更',         roles: ['admin','hr','fin'] },
  { key: 'templates',       icon: FileSignature, labelKey: 'nav.templates',  roles: ['admin','hr'] },
  { group: '财务' },
  { key: 'settlements',     icon: Wallet, labelKey: 'nav.settlement',       roles: ['admin','hr','fin','sup','mgr'] },
  { key: 'finance',         icon: Banknote, labelKey: 'nav.finance',        roles: ['admin','hr','fin','sup'] },
  { key: 'cost_model',      icon: Calculator, label: '费用标准与毛利测算', roles: ['admin','fin','mgr'] },
  { key: 'cash_book',       icon: Coins, label: '现金账',           roles: ['admin','fin','hr','mgr','wh','warehouse_manager','operations_director','regional_manager'] },
  { key: 'commissions',     icon: BadgePercent, labelKey: 'nav.commissions',      roles: ['admin','fin'] },
  { key: 'suppliers',       icon: Building2, labelKey: 'nav.suppliers',        roles: ['admin','hr','mgr'] },
  { group: '商务 · 客户' },
  { key: 'leads',           icon: Inbox, labelKey: 'nav.leads',            roles: ['admin','hr','mgr','fin'] },
  { key: 'customer_projects', icon: ClipboardList, label: '客户项目全流程', roles: ['admin','hr','mgr','fin'] },
  { key: 'delivery_setup',  icon: FileSignature, label: '客户合同与工作包', roles: ['admin','hr','mgr','fin'] },
  { key: 'quotations',      icon: FileText, labelKey: 'nav.quotations',       roles: ['admin','hr','mgr','fin'] },
  { key: 'client_preview',  icon: BarChart3, labelKey: 'nav.client_preview', roles: ['admin','hr','mgr'] },
  { key: 'client_bi',       icon: BarChart3, labelKey: 'nav.client_bi',      roles: ['client'] },
  { group: '行政' },
  { key: 'admin_workspace', icon: ClipboardList, label: '行政工作台',        roles: ['admin','office_admin'] },
  { key: 'admin_flows', icon: FileText, label: '部门流转 / 行政协调', roles: ['admin','office_admin','hr','fin','mgr','wh'] },
  { key: 'mail',            icon: MailOpen, label: '邮件与信函', roles: ['admin','office_admin','fin','hr','mgr','operations_director','regional_manager','ceo','chair'] },
  { key: 'compliance_hub', icon: ShieldCheck, label: '外部顾问与合规', roles: ['admin','office_admin','hr','fin','mgr','wh','operations_director','regional_manager','warehouse_manager','ceo','chair'] },
  { key: 'research',       icon: Library, label: '企业研究 / 知识库', roles: ['admin','hr','fin','mgr','wh','operations_director','regional_manager','warehouse_manager','team_leader','ceo','chair'] },
  { key: 'sop',             icon: BookOpen, labelKey: 'nav.sop',            roles: ['admin','hr','wh','fin','mgr','sup','worker'] },
  // 培训游戏 莱茵渡 (frontend/public/lrd, a static copy of repo ird-app/www): onboarding, practice shifts, the P4 / P5
  // assessment and the field handbook; progress stays on the device, nothing is written to HR records
  { key: 'training_game',   icon: Gamepad2, label: '培训游戏 · 莱茵渡', roles: ['admin','hr','wh','fin','mgr','sup','worker','team_leader','warehouse_manager','operations_director','regional_manager','ceo','chair'] },
  { key: 'tickets',         icon: LifeBuoy, label: '工单 / 改进建议', roles: ['admin','office_admin','hr','fin','mgr','wh','sup','operations_director','regional_manager','warehouse_manager','team_leader','ceo','chair'] },
  { group: '系统与权限' },
  { key: 'admin',           icon: Gauge, labelKey: 'nav.admin',            roles: ['admin'] },
  { key: 'users',           icon: UserCog, labelKey: 'nav.users',            roles: ['admin','hr'] },
  { key: 'permission_delegation', icon: UserCog, label: '部门员工权限', roles: ['hr','fin','operations_director'] },
  { key: 'role_confirm',    icon: UserCog, label: '账号角色确认',      roles: ['admin','chair','hr','ceo'] },
  { key: 'settings',        icon: Settings, labelKey: 'nav.settings',         roles: ['admin'] },
  { key: 'integrations',    icon: Link2, labelKey: 'nav.integrations',     roles: ['admin'] },
  { key: 'logs',            icon: ScrollText, labelKey: 'nav.logs',             roles: ['admin'] },
  { key: 'ui_translations', icon: Languages, label: '界面翻译', roles: ['admin','hr'] },
  { key: 'automation', icon: Share2, label: '自动化中心', roles: ['admin','hr','fin','mgr','wh','office_admin','chair','ceo','operations_director','regional_manager','warehouse_manager'] },
];

