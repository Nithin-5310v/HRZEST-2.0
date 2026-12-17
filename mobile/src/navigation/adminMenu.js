// The admin app's pages beyond the bottom tabs (More tab + dashboard search),
// each with the Roles & Access module the website's page checks:
//   module  -> can_access(module, access) on the website (require_access)
//   owner   -> role_required("admin") on the website: the company owner only
// utils/access.js decides; before the levels arrive everything shows, as
// before (the server refuses what a role can't open).
import { canAccess, isOwnerAdmin } from '../utils/access';

export const ADMIN_MENU = [
  {
    title: 'People',
    items: [
      { label: 'Onboarding', icon: 'flag', route: 'Onboarding', module: 'onboarding' },
      { label: 'Performance', icon: 'star', route: 'Performance', module: 'performance' },
      { label: 'Resignations', icon: 'exit', route: 'Resignations', module: 'resignations' },
      { label: 'Org chart', icon: 'git-network', route: 'OrgChart', owner: true },
    ],
  },
  {
    title: 'Time',
    items: [
      { label: 'Leave & holidays', icon: 'calendar', route: 'LeavesHolidays', module: 'leaves' },
      { label: 'Leave balances', icon: 'pie-chart', route: 'LeaveBalances', module: 'leaves',
        keywords: 'leave quota total remaining' },
      { label: 'Overtime', icon: 'timer', route: 'CompOff', module: 'overtime', keywords: 'comp off compoff' },
      { label: 'Mark attendance', icon: 'create', route: 'MarkAttendance', module: 'attendance', access: 'edit' },
      { label: 'Departments', icon: 'business', route: 'Departments', module: 'employees' },
    ],
  },
  {
    title: 'Money',
    items: [
      { label: 'Payroll', icon: 'wallet', route: 'Payroll', module: 'payroll', keywords: 'salary payslip' },
      { label: 'Seats & billing', icon: 'card', route: 'SeatsBilling', owner: true, keywords: 'plan subscription' },
    ],
  },
  {
    title: 'Company',
    items: [
      { label: 'Analytics', icon: 'bar-chart', route: 'Analytics', module: 'reports', keywords: 'reports' },
      { label: 'Announcements', icon: 'megaphone', route: 'Announcements', module: 'announcements',
        keywords: 'broadcast notice priority attachment' },
      { label: 'Documents', icon: 'document-text', route: 'Documents', module: 'employees' },
      { label: 'Tickets', icon: 'help-buoy', route: 'Tickets', module: 'tickets', keywords: 'support helpdesk' },
    ],
  },
];

export const ADMIN_FOOTER = [
  { label: 'Organization', detail: 'Company details, terms & policies', route: 'Organization', module: 'organization' },
  { label: 'Company settings', detail: 'Shifts, geofence, billing', route: 'Settings', owner: true,
    keywords: 'shifts geofence check-in salary rules' },
];

// The bottom tabs, searchable too.
const TABS = [
  { label: 'Staff', route: 'Employees', module: 'employees', icon: 'people', keywords: 'employees' },
  { label: 'Approvals', route: 'LeaveRequests', module: 'leaves', icon: 'checkmark-done', keywords: 'leave requests' },
  { label: 'Attendance', route: 'Attendance', module: 'attendance', icon: 'time' },
];

export function allowed(user, item) {
  if (item.owner) return isOwnerAdmin(user);
  if (!item.module) return true;
  return canAccess(user, item.module, item.access || 'view', true);
}

export function visibleMenu(user) {
  return ADMIN_MENU
    .map((group) => ({ ...group, items: group.items.filter((item) => allowed(user, item)) }))
    .filter((group) => group.items.length > 0);
}

export function visibleFooter(user) {
  return ADMIN_FOOTER.filter((item) => allowed(user, item));
}

// Pages whose name (or keywords) contain the search text -- the website's
// search bar matches its pages the same way, client-side.
export function matchPages(query, user) {
  const q = String(query || '').trim().toLowerCase();
  if (q.length < 2) return [];
  const pages = [...TABS, ...ADMIN_MENU.flatMap((g) => g.items), ...ADMIN_FOOTER];
  return pages
    .filter((p) => allowed(user, p))
    .filter((p) => `${p.label} ${p.keywords || ''}`.toLowerCase().includes(q))
    .slice(0, 5)
    .map((p) => ({ type: 'page', id: p.route, label: p.label, sub: 'Open page', icon: p.icon || 'open', route: p.route }));
}

// Where a search result goes in the app.
export function searchTarget(result) {
  switch (result?.type) {
    case 'page': return { route: result.route };
    case 'employee': return { route: 'Employees', params: { search: result.id } };
    case 'ticket': return { route: 'Tickets' };
    case 'leave': return { route: 'LeaveRequests' };
    default: return null;
  }
}
