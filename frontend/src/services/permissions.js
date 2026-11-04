const ROLE_PERMISSIONS = {
  admin: ['*'],
  hr: ['employees.read','employees.write','employees.export','personnel.read','personnel.request','personnel.approve','changes.read','changes.export',
    'hr.management.read','hr.roster.read','hr.setup.write','hr.onboarding.read','hr.onboarding.write','hr.training.read','hr.training.write',
    'hr.compensation.read','hr.vacation.read','hr.vacation.write','hr.time.read','hr.time.write','hr.time.approve',
    'hr.feed.operations.read','hr.feed.finance.read','hr.aueg.read','hr.aueg.write','hr.minimum_wage.read','hr.minimum_wage.write',
    'hr.overtime.read','hr.overtime.configure','hr.overtime.calculate','hr.overtime.approve','management.report.read','management.report.write',
    'relationship.scorecard.read','relationship.scorecard.write','relationship.restriction.read','relationship.restriction.write','relationship.restriction.review',
    'relationship.documents.read','relationship.documents.write','relationship.documents.verify','relationship.documents.archive'],
  mgr: ['employees.read','personnel.request','personnel.approve','changes.read','changes.export','hr.roster.read','hr.onboarding.read','hr.onboarding.write',
    'hr.training.read','hr.training.write','hr.time.read','hr.time.write','hr.feed.operations.read','hr.overtime.read','management.report.read','management.report.write',
    'relationship.scorecard.read','relationship.scorecard.write','relationship.restriction.read','relationship.restriction.write','relationship.documents.read'],
  wh: ['employees.read','changes.read','hr.roster.read','hr.onboarding.read','hr.onboarding.write','hr.training.read','hr.training.write','hr.time.read','hr.feed.operations.read',
    'hr.overtime.read','relationship.scorecard.read','relationship.scorecard.write','relationship.restriction.read'],
  sup: ['employees.read','employees.export','changes.read','changes.export','hr.roster.read','hr.onboarding.read','hr.training.read','hr.time.read',
    'hr.feed.operations.read','management.report.read','management.report.write','relationship.documents.read','relationship.documents.write'],
  fin: ['employees.read','hr.roster.read','hr.compensation.read','hr.vacation.read','hr.time.read','hr.feed.finance.read','hr.minimum_wage.read',
    'management.report.read','management.report.write','relationship.scorecard.read','relationship.restriction.read','relationship.documents.read','relationship.documents.verify'],
  ceo: ['dashboard.read','dashboard.finance.read','management.report.read','management.report.write','executive.briefing.read','executive.briefing.write',
    'relationship.scorecard.read','relationship.restriction.read','relationship.documents.read'],
  chair: ['dashboard.read','dashboard.finance.read','management.report.read','management.report.write','executive.briefing.read','executive.briefing.write',
    'relationship.scorecard.read','relationship.restriction.read','relationship.documents.read'],
  operations_director: ['dashboard.read','employees.read','hr.roster.read','hr.time.read','management.report.read','management.report.write','executive.briefing.read',
    'relationship.scorecard.read','relationship.scorecard.write','relationship.restriction.read','relationship.restriction.write','relationship.documents.read'],
  regional_manager: ['dashboard.read','employees.read','hr.roster.read','hr.time.read','management.report.read','management.report.write',
    'relationship.scorecard.read','relationship.scorecard.write','relationship.restriction.read','relationship.restriction.write','relationship.documents.read'],
  warehouse_manager: ['dashboard.read','employees.read','hr.roster.read','hr.time.read','management.report.read','management.report.write','hr.overtime.read',
    'relationship.scorecard.read','relationship.scorecard.write','relationship.restriction.read','relationship.restriction.write','relationship.documents.read'],
  team_leader: ['dashboard.read','employees.read','hr.roster.read','hr.time.read','management.report.read','management.report.write','hr.overtime.read',
    'relationship.scorecard.read','relationship.scorecard.write','relationship.restriction.read'],
  office_admin: ['dashboard.read','management.report.read','management.report.write','relationship.scorecard.read',
    'relationship.restriction.read','relationship.documents.read'],
  worker: ['management.report.read','management.report.feedback'],
  client: [],
}

export function hasPermission(user, permission) {
  if (!user) return false;
  const permissions = Array.isArray(user.permissions) ? user.permissions : (ROLE_PERMISSIONS[user.role] || []);
  return permissions.includes('*') || permissions.includes(permission);
}

export function canApprove(user, approvalType) {
  return hasPermission(user, 'personnel.approve') || hasPermission(user, `personnel.approve.${approvalType}`);
}