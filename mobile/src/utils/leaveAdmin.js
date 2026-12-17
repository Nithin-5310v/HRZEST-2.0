// The admin side of leave in the app, like the website's Leaves page:
// request rows with type, half day and department, sorting, the bulk
// approve / reject result, and the Leave Balance grid.
import { leaveKindLabel } from './leaveForm';

// One /api/leave_requests row for the Approvals screen. Old requests kept the
// type inside the reason as "[Sick Leave] ..."; newer ones send leave_type.
export function formatLeaveRequest(item) {
  let type = item?.leave_type || '';
  let reason = item?.reason || '';
  const old = reason.match(/^\[(.*?)\]\s*(.*)$/);
  if (old) {
    if (!type) type = old[1];
    reason = old[2];
  }
  const status = item?.status === 'Declined' ? 'Rejected' : item?.status || 'Pending';
  return {
    id: item?.id,
    employee_id: item?.employee_id,
    employee_name: item?.name || item?.employee_name || `Employee #${item?.employee_id}`,
    department: item?.department || '',
    leave_type: type || 'Leave',
    kind: leaveKindLabel({ leave_type: type || 'Leave', is_half_day: item?.is_half_day,
      half_day_session: item?.half_day_session }),
    leave_date: item?.leave_date || 'Date not set',
    reason: reason || 'Leave request submitted',
    status,
    requested_at: item?.requested_at || '',
  };
}

// The type filter's choices: "All" plus the types in the list.
export function leaveTypeOptions(rows) {
  const seen = [];
  (rows || []).forEach((r) => {
    if (r.leave_type && !seen.includes(r.leave_type)) seen.push(r.leave_type);
  });
  return ['All', ...seen.sort()];
}

// Ids are numbers: newest (highest id) first by default.
export function sortLeaveRows(rows, sort) {
  const list = [...(rows || [])];
  if (sort === 'Oldest First') return list.sort((a, b) => Number(a.id) - Number(b.id));
  if (sort === 'Name (A-Z)') return list.sort((a, b) => a.employee_name.localeCompare(b.employee_name));
  return list.sort((a, b) => Number(b.id) - Number(a.id));
}

// "3 approved. 1 not approved: not enough leave balance. 1 skipped (...)."
// The server counts short balances (short_balance) inside `skipped`.
export function bulkResultText(action, data) {
  const done = Number(data?.done) || 0;
  const short = Number(data?.short_balance) || 0;
  const skipped = Math.max(0, (Number(data?.skipped) || 0) - short);
  const verb = action === 'approve' ? 'approved' : 'rejected';
  let text = `${done} ${verb}.`;
  if (short) text += ` ${short} not approved: not enough leave balance.`;
  if (skipped) text += ` ${skipped} skipped (outside your team, your own, or already decided).`;
  return text;
}

// "8 of 12 left · 4 used" for one balance cell.
export function balanceCellText(cell) {
  const fmt = (n) => (Number.isInteger(Number(n)) ? String(Number(n)) : Number(n).toFixed(1));
  return `${fmt(cell?.remaining ?? 0)} of ${fmt(cell?.total ?? 0)} left · ${fmt(cell?.used ?? 0)} used`;
}

// A whole number of days 0-366 typed into the edit box, or null.
export function parseTotalDays(text) {
  const t = String(text ?? '').trim();
  if (!/^\d{1,3}$/.test(t)) return null;
  const n = Number(t);
  return n <= 366 ? n : null;
}

// Employees whose name, ID or department has the search text.
export function filterBalanceRows(employees, search) {
  const q = String(search || '').trim().toLowerCase();
  if (!q) return employees || [];
  return (employees || []).filter((e) =>
    [e.name, e.employee_id, e.department].some((v) => String(v || '').toLowerCase().includes(q)));
}
