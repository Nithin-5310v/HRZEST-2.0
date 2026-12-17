// The website's Announcements in the app: priorities, who it went to, and
// the composer's checks.

export const PRIORITIES = ['Normal', 'Important', 'Urgent'];

// 'warning' | 'danger' | null for a priority badge.
export function priorityTone(priority) {
  if (priority === 'Urgent') return 'danger';
  if (priority === 'Important') return 'warning';
  return null;
}

// "Everyone" / "Private: Asha (E1)".
export function audienceLabel(a) {
  if (!a || a.visibility !== 'private') return 'Everyone';
  const who = a.target_name ? `${a.target_name} (${a.target_employee_id})` : a.target_employee_id;
  return `Private: ${who || 'one employee'}`;
}

// "Validation error: ..." or null for the composer.
export function checkAnnouncement({ title, message, audience, employeeIds }) {
  if (!String(title || '').trim() || !String(message || '').trim()) {
    return 'Validation error: a title and message are required.';
  }
  if (String(title).trim().length > 255) return 'Validation error: the title must be 255 characters or fewer.';
  if (String(message).trim().length > 10000) return 'Validation error: the message is too long.';
  if (audience === 'chosen' && !(employeeIds || []).length) {
    return 'Validation error: choose at least one employee, or send it to everyone.';
  }
  return null;
}

// Employees whose name or ID has the search text, at most `limit`.
export function matchEmployees(employees, search, limit = 8) {
  const q = String(search || '').trim().toLowerCase();
  const list = (employees || []).filter((e) => !q
    || String(e.name || '').toLowerCase().includes(q) || String(e.employee_id || '').toLowerCase().includes(q));
  return list.slice(0, limit);
}
