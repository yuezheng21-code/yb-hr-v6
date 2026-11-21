// Refusals the server words in English (for its own log and for other programs) in the words a person reads.
// The server has about a hundred places that answer "Forbidden"; a page then showed the bare English word in a toast
// whatever the language (patrol 2026-11-20). The Chinese text here is the source text: the page translates it.

const PLAIN = {
  'Forbidden': '你的账号没有这项权限',
  'Permission denied': '你的账号没有这项权限',
  'Admin only': '这项操作只有管理员能做',
  'admin or hr only': '这项操作只有管理员和人事能做',
  'Scoped account cannot access an unfiltered global endpoint': '你的账号限定了仓库或供应商范围，不能看全公司的这项数据',
  'Warehouse scope violation': '这个仓库不在你的账号范围内',
  "Warehouse is outside the account's scope": '这个仓库不在你的账号范围内',
  'Zone scope violation': '这个片区不在你的账号范围内',
  'Supplier scope violation': '这家供应商不在你的账号范围内',
  'Business-line scope violation': '这条业务线不在你的账号范围内',
  'Supplier account is not bound': '这个供应商账号还没有绑定供应商，请联系管理员',
  'Worker account is not linked to an employee': '这个账号还没有关联员工档案，请联系人事',
  'Authentication required': '请先登录',
  'Not authenticated': '请先登录',
  'Token expired': '登录已过期，请重新登录',
  'Session has been signed out': '这次登录已经退出，请重新登录',
  'Session ended after a password change': '密码已修改，请重新登录',
  'Not Found': '要找的内容不存在',
};

/** The server's detail text, or the plain sentence for one of its English refusals. */
export const plainRefusal = detail => (typeof detail === 'string' && Object.hasOwn(PLAIN, detail) ? PLAIN[detail] : detail);
export const PLAIN_REFUSALS = PLAIN;
