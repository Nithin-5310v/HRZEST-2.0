// Roles & Access in the app: the same levels the website's menus follow.
// GET /api/admin/me sends { access: {module: 'none'|'view'|'edit'},
// team_scope } for the signed-in admin-side account; AdminBottomNavigator
// keeps them on the user as user.access / user.teamScope. The server checks
// every request anyway -- this only hides buttons that would be refused.

const RANK = { none: 0, view: 1, edit: 2 };

// True for the company owner (and the platform superadmin): full access,
// never restrictable, same as can_access() on the server.
export function isOwnerAdmin(user) {
  const role = user?.adminRole;
  return !role || role === 'admin' || role === 'superadmin';
}

// canAccess(user, 'payroll', 'edit'). Before the levels arrive (first launch
// offline, or an older server) `fallback` decides, so each screen keeps its
// old behaviour until then.
export function canAccess(user, module, action = 'view', fallback = false) {
  if (!user || user.role !== 'admin') return false;
  if (isOwnerAdmin(user)) return true;
  const levels = user.access;
  if (!levels || typeof levels !== 'object') return fallback;
  return (RANK[levels[module]] || 0) >= (RANK[action] || 1);
}
