// The app's leave form, built like the website's (/request_leave): a leave
// type, From and To dates (a half day is one date, Morning or Afternoon),
// at most 60 days per request.
import { localISODate, parseISODate } from './dates';

export const MAX_LEAVE_DAYS = 60;

export const LEAVE_SLOTS = [
  { label: 'Full day', value: 'full', icon: 'sunny-outline' },
  { label: 'Half day - Morning', value: 'Morning', icon: 'partly-sunny-outline' },
  { label: 'Half day - Afternoon', value: 'Afternoon', icon: 'moon-outline' },
];

// Date chips: today and the next `count` days.
export function leaveDateOptions(count = MAX_LEAVE_DAYS, from = new Date()) {
  return Array.from({ length: count + 1 }, (_, i) => {
    const d = new Date(from.getFullYear(), from.getMonth(), from.getDate() + i);
    return {
      iso: localISODate(d),
      num: d.getDate(),
      mon: d.toLocaleString('default', { month: 'short' }),
      day: d.toLocaleString('default', { weekday: 'short' }),
    };
  });
}

// Calendar days from start to end, inclusive (1 for the same day).
export function rangeDays(startISO, endISO) {
  const a = parseISODate(startISO);
  const b = parseISODate(endISO || startISO);
  return Math.round((b - a) / 86400000) + 1;
}

// What /api/employee/leave_request takes.
export function buildLeavePayload({ startISO, endISO, slot, typeId, reason }) {
  const half = slot === 'Morning' || slot === 'Afternoon';
  const end = half || !endISO || endISO < startISO ? startISO : endISO;
  const payload = { leave_date_start: startISO, leave_date_end: end, reason };
  if (typeId != null) payload.leave_type_id = typeId;
  if (half) {
    payload.is_half_day = true;
    payload.half_day_session = slot;
  }
  return payload;
}

// "Casual Leave · Half day (Morning)" for a history row.
export function leaveKindLabel(leave) {
  const parts = [];
  if (leave?.leave_type) parts.push(leave.leave_type);
  if (leave?.is_half_day) parts.push(`Half day (${leave.half_day_session || 'Morning'})`);
  return parts.join(' · ');
}

// "8 of 12 left" from a portal_summary leave.by_type entry.
export function balanceText(b) {
  if (!b) return '';
  const fmt = (n) => (Number.isInteger(Number(n)) ? String(Number(n)) : Number(n).toFixed(1));
  return `${fmt(b.balance)} of ${fmt(b.quota)} left`;
}
