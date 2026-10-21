const ROLE_PERMISSIONS = {
  admin: ['*'],
  hr: ['employees.read', 'employees.write', 'employees.export', 'personnel.read', 'personnel.request', 'personnel.approve', 'changes.read', 'changes.export',
    'hr.management.read', 'hr.roster.read', 'hr.setup.write', 'hr.onboarding.read', 'hr.onboarding.write',
    'hr.training.read', 'hr.training.write', 'hr.compensation.read', 'hr.vacation.read', 'hr.vacation.write',
    'hr.time.read', 'hr.time.write', 'hr.time.approve', 'hr.feed.operations.read', 'hr.feed.finance.read',
    'hr.aueg.read', 'hr.aueg.write', 'hr.minimum_wage.read', 'hr.minimum_wage.write'],
  mgr: ['employees.read', 'personnel.request', 'personnel.approve', 'changes.read', 'changes.export',
    'hr.roster.read', 'hr.onboarding.read', 'hr.onboarding.write', 'hr.training.read', 'hr.training.write',
    'hr.time.read', 'hr.time.write', 'hr.feed.operations.read'],
  wh: ['employees.read', 'changes.read', 'hr.roster.read', 'hr.onboarding.read', 'hr.onboarding.write',
    'hr.training.read', 'hr.training.write', 'hr.time.read', 'hr.feed.operations.read'],
  sup: ['employees.read', 'employees.export', 'changes.read', 'changes.export', 'hr.roster.read',
    'hr.onboarding.read', 'hr.training.read', 'hr.time.read', 'hr.feed.operations.read'],
  fin: ['employees.read', 'hr.roster.read', 'hr.compensation.read', 'hr.vacation.read',
    'hr.time.read', 'hr.feed.finance.read', 'hr.minimum_wage.read'],
  worker: [],
  client: [],
};

export function hasPermission(user, permission) {
  if (!user) return false;
  const permissions = Array.isArray(user.permissions) ? user.permissions : (ROLE_PERMISSIONS[user.role] || []);
  return permissions.includes('*') || permissions.includes(permission);
}

export function canApprove(user, approvalType) {
  return hasPermission(user, 'personnel.approve') || hasPermission(user, `personnel.approve.${approvalType}`);
}
