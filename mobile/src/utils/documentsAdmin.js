// The admin side of employee documents, like the website's employee page:
// verification badges for ID / address proofs, and the expiring report's
// wording.

// { label, tone } for a document's verification state, or null for an
// ordinary document. tone: 'warning' | 'success' | 'danger'.
export function verificationBadge(doc) {
  if (!doc?.doc_kind) return null;
  const status = doc.verification_status || 'pending';
  if (status === 'approved') return { label: 'Verified', tone: 'success' };
  if (status === 'rejected') {
    return { label: doc.rejection_reason ? `Rejected: ${doc.rejection_reason}` : 'Rejected', tone: 'danger' };
  }
  return { label: 'Waiting for review', tone: 'warning' };
}

export function needsReview(doc) {
  return !!doc?.doc_kind && (doc.verification_status || 'pending') === 'pending';
}

// "Expired 3 days ago" / "Expires today" / "Expires in 5 days".
export function expiryText(entry) {
  const n = Number(entry?.days_left);
  if (!Number.isFinite(n)) return '';
  if (n < 0) return `Expired ${-n} day${n === -1 ? '' : 's'} ago`;
  if (n === 0) return 'Expires today';
  return `Expires in ${n} day${n === 1 ? '' : 's'}`;
}

export const EXPIRY_WINDOWS = [7, 30, 60, 90];
