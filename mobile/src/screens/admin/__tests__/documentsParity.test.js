// The admin Documents screen, like the website's employee documents:
// ID / address proofs show their review state and can be approved or
// rejected with a reason, any document downloads through the share sheet,
// the expiring report has its own tab, and View-only roles only read.
import React from 'react';
import { Alert } from 'react-native';
import { render, fireEvent, waitFor } from '@testing-library/react-native';

import * as api from '../../../api/client';
import { shareBase64File } from '../../../utils/fileShare';
import { verificationBadge, needsReview, expiryText } from '../../../utils/documentsAdmin';
import DocumentsScreen from '../DocumentsScreen';

let mockUser = { role: 'admin', adminRole: 'admin' };
jest.mock('../../../store/AuthContext', () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock('../../../store/ThemeContext', () => ({
  useTheme: () => ({
    colors: new Proxy({}, { get: (_t, k) => (/gradient/i.test(String(k)) ? ['#1', '#2'] : '#2563EB') }),
  }),
}));
jest.mock('../../../components/admin/AdminHeader', () => () => null);
jest.mock('../../../utils/fileShare', () => ({ shareBase64File: jest.fn(() => Promise.resolve()) }));
jest.mock('@react-navigation/native', () => ({ DrawerActions: { openDrawer: jest.fn() } }));
jest.mock('expo-image-picker', () => ({
  requestMediaLibraryPermissionsAsync: jest.fn(), launchImageLibraryAsync: jest.fn(), MediaTypeOptions: { Images: 'Images' },
}));
jest.mock('../../../api/client', () => ({
  fetchDocuments: jest.fn(),
  fetchEmployees: jest.fn(),
  uploadDocumentForEmployee: jest.fn(),
  deleteDocument: jest.fn(),
  fetchDocumentFile: jest.fn(),
  fetchExpiringDocuments: jest.fn(),
  uploadVerificationDocument: jest.fn(),
  verifyDocument: jest.fn(),
}));
jest.setTimeout(30000);

const PROOF = { id: 11, employee_id: 'E1', employee_name: 'Asha', doc_type: 'ID Proof', original_name: 'id.jpg',
  uploaded_by: 'admin', uploaded_at: '2026-12-10 10:00:00', doc_kind: 'id_proof', verification_status: 'pending' };
const OFFER = { id: 12, employee_id: 'E1', employee_name: 'Asha', doc_type: 'Offer Letter', original_name: 'offer.pdf',
  uploaded_by: 'admin', uploaded_at: '2026-12-01 10:00:00', expiry_date: null, doc_kind: null };

beforeEach(() => {
  jest.clearAllMocks();
  jest.spyOn(Alert, 'alert').mockImplementation(() => {});
  mockUser = { role: 'admin', adminRole: 'admin' };
  api.fetchDocuments.mockResolvedValue({ data: { ok: true, documents: [PROOF, OFFER],
    verification_kinds: [{ kind: 'id_proof', label: 'ID Proof' }, { kind: 'address_proof', label: 'Address Proof' }] } });
  api.fetchEmployees.mockResolvedValue({ data: { employees: [{ employee_id: 'E1', name: 'Asha' }] } });
});

const nav = { dispatch: jest.fn(), navigate: jest.fn() };

describe('documentsAdmin helpers', () => {
  it('words the review state and the expiry', () => {
    expect(verificationBadge(OFFER)).toBeNull();
    expect(verificationBadge(PROOF)).toEqual({ label: 'Waiting for review', tone: 'warning' });
    expect(verificationBadge({ ...PROOF, verification_status: 'rejected', rejection_reason: 'Blurred' }).label)
      .toBe('Rejected: Blurred');
    expect(needsReview(PROOF)).toBe(true);
    expect(needsReview({ ...PROOF, verification_status: 'approved' })).toBe(false);
    expect(expiryText({ days_left: -1 })).toBe('Expired 1 day ago');
    expect(expiryText({ days_left: 0 })).toBe('Expires today');
    expect(expiryText({ days_left: 5 })).toBe('Expires in 5 days');
  });
});

describe('Documents screen', () => {
  it('approves a proof', async () => {
    api.verifyDocument.mockResolvedValue({ data: { ok: true } });
    const screen = await render(<DocumentsScreen navigation={nav} />);
    expect(await screen.findByText('Waiting for review')).toBeTruthy();
    await fireEvent.press(screen.getByLabelText('Approve ID Proof'));
    await waitFor(() => expect(api.verifyDocument).toHaveBeenCalledWith(11, 'approve', ''));
    expect(await screen.findByText('Verified')).toBeTruthy();
  });

  it('rejects only with a reason', async () => {
    api.verifyDocument.mockResolvedValue({ data: { ok: true } });
    const screen = await render(<DocumentsScreen navigation={nav} />);
    await fireEvent.press(await screen.findByLabelText('Reject ID Proof'));
    await fireEvent.press(screen.getAllByText('Reject').at(-1));
    expect(api.verifyDocument).not.toHaveBeenCalled();
    expect(Alert.alert.mock.calls.at(-1)[1]).toMatch(/^Validation error:/);
    await fireEvent.changeText(screen.getByLabelText('Reason'), 'Blurred');
    await fireEvent.press(screen.getAllByText('Reject').at(-1));
    await waitFor(() => expect(api.verifyDocument).toHaveBeenCalledWith(11, 'reject', 'Blurred'));
  });

  it('downloads through the share sheet', async () => {
    api.fetchDocumentFile.mockResolvedValue({ data: { ok: true, filename: 'offer.pdf', mime: 'application/pdf', data: 'QUJD' } });
    const screen = await render(<DocumentsScreen navigation={nav} />);
    await fireEvent.press(await screen.findByLabelText('Download offer.pdf'));
    await waitFor(() => expect(shareBase64File).toHaveBeenCalledWith('offer.pdf', 'QUJD', 'application/pdf'));
  });

  it('shows the expiring report', async () => {
    api.fetchExpiringDocuments.mockResolvedValue({ data: { ok: true, days: 30, expired: [],
      expiring: [{ id: 5, employee_name: 'Asha', doc_type: 'Visa', filename: 'v.pdf', expiry_date: '2026-12-22', days_left: 5 }] } });
    const screen = await render(<DocumentsScreen navigation={nav} />);
    await screen.findByText('Waiting for review');
    await fireEvent.press(screen.getByText('Expiring'));
    expect(await screen.findByText('Expires in 5 days (2026-12-22)')).toBeTruthy();
    expect(api.fetchExpiringDocuments).toHaveBeenCalledWith(30);
  });

  it('only reads for a View-only role', async () => {
    mockUser = { role: 'admin', adminRole: 'hr', access: { employees: 'view' } };
    const screen = await render(<DocumentsScreen navigation={nav} />);
    expect(await screen.findByText('Waiting for review')).toBeTruthy();
    expect(screen.queryByLabelText('Approve ID Proof')).toBeNull();
    expect(screen.queryByText('Upload')).toBeNull();
    expect(screen.queryByLabelText('Delete')).toBeNull();
    expect(screen.getByLabelText('Download offer.pdf')).toBeTruthy();
  });
});
