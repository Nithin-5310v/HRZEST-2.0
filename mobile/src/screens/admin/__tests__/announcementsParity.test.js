// The app's Announcements, like the website's: priority badges and who it
// went to, posting with a priority to everyone or chosen employees, delete
// and attachment download for Announcements edit; read-only otherwise.
import React from 'react';
import { Alert } from 'react-native';
import { render, fireEvent, waitFor, act } from '@testing-library/react-native';

import * as api from '../../../api/client';
import { shareBase64File } from '../../../utils/fileShare';
import { priorityTone, audienceLabel, checkAnnouncement, matchEmployees } from '../../../utils/announcements';
import { ADMIN_MENU } from '../../../navigation/adminMenu';
import AnnouncementsScreen from '../AnnouncementsScreen';

let mockUser = { role: 'admin', adminRole: 'admin' };
jest.mock('../../../store/AuthContext', () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock('../../../store/ThemeContext', () => ({
  useTheme: () => ({
    colors: new Proxy({}, { get: (_t, k) => (/gradient/i.test(String(k)) ? ['#1', '#2'] : '#2563EB') }),
  }),
}));
jest.mock('../../../components/admin/AdminHeader', () => () => null);
jest.mock('../../../utils/fileShare', () => ({ shareBase64File: jest.fn(() => Promise.resolve()) }));
jest.mock('expo-document-picker', () => ({ getDocumentAsync: jest.fn() }));
jest.mock('../../../api/client', () => ({
  fetchAnnouncements: jest.fn(),
  postAnnouncement: jest.fn(),
  deleteAnnouncement: jest.fn(),
  fetchAnnouncementAttachment: jest.fn(),
  fetchEmployees: jest.fn(),
}));
jest.setTimeout(30000);

const LIST = [
  { id: 1, title: 'Office closed', content: 'Friday off', priority: 'Urgent', visibility: 'public',
    created_at: '2026-12-17T10:00:00', attachment_name: 'notice.pdf' },
  { id: 2, title: 'Your review', content: 'See me', priority: 'Normal', visibility: 'private',
    target_employee_id: 'E1', target_name: 'Asha', created_at: '2026-12-16T09:00:00' },
];

beforeEach(() => {
  jest.clearAllMocks();
  jest.spyOn(Alert, 'alert').mockImplementation(() => {});
  mockUser = { role: 'admin', adminRole: 'admin' };
  api.fetchAnnouncements.mockResolvedValue({ data: { ok: true, announcements: LIST } });
  api.fetchEmployees.mockResolvedValue({ data: { employees: [{ employee_id: 'E1', name: 'Asha' },
    { employee_id: 'E2', name: 'Ravi' }] } });
});

describe('announcement helpers', () => {
  it('words priority, audience and the checks', () => {
    expect(priorityTone('Urgent')).toBe('danger');
    expect(priorityTone('Important')).toBe('warning');
    expect(priorityTone('Normal')).toBeNull();
    expect(audienceLabel(LIST[0])).toBe('Everyone');
    expect(audienceLabel(LIST[1])).toBe('Private: Asha (E1)');
    expect(checkAnnouncement({ title: '', message: 'x' })).toMatch(/^Validation error:/);
    expect(checkAnnouncement({ title: 't', message: 'm', audience: 'chosen', employeeIds: [] }))
      .toMatch(/^Validation error:/);
    expect(checkAnnouncement({ title: 't', message: 'm', audience: 'all' })).toBeNull();
    expect(matchEmployees([{ employee_id: 'E1', name: 'Asha' }, { employee_id: 'E2', name: 'Ravi' }], 'rav'))
      .toEqual([{ employee_id: 'E2', name: 'Ravi' }]);
  });

  it('puts Announcements in the More menu', () => {
    const items = ADMIN_MENU.flatMap((s) => s.items);
    expect(items.find((i) => i.route === 'Announcements')).toMatchObject({ module: 'announcements' });
  });
});

describe('Announcements screen', () => {
  it('lists with priority and audience', async () => {
    const screen = await render(<AnnouncementsScreen />);
    expect(await screen.findByText('Office closed')).toBeTruthy();
    expect(screen.getByText('Urgent')).toBeTruthy();
    expect(screen.getByText(/Private: Asha \(E1\)/)).toBeTruthy();
  });

  it('posts an Important announcement to a chosen employee', async () => {
    api.postAnnouncement.mockResolvedValue({ data: { ok: true, msg: 'Announcement posted to 1 employee(s).' } });
    const screen = await render(<AnnouncementsScreen />);
    await screen.findByText('Office closed');
    await fireEvent.press(screen.getByText('New announcement'));
    await fireEvent.changeText(screen.getByLabelText('Title'), 'Shift change');
    await fireEvent.changeText(screen.getByLabelText('Message'), 'From Monday');
    await fireEvent.press(screen.getByText('Important'));
    await fireEvent.press(screen.getByText('Chosen employees'));
    await fireEvent.press(await screen.findByLabelText('Send to Ravi'));
    await fireEvent.press(screen.getByText('Post'));
    await waitFor(() => expect(api.postAnnouncement).toHaveBeenCalledWith({
      title: 'Shift change', message: 'From Monday', priority: 'Important', employeeIds: ['E2'], attachment: null,
    }));
    expect(Alert.alert).toHaveBeenLastCalledWith('Posted', 'Announcement posted to 1 employee(s).');
  });

  it('downloads an attachment and deletes', async () => {
    api.fetchAnnouncementAttachment.mockResolvedValue({ data: { ok: true, filename: 'notice.pdf',
      mime: 'application/pdf', data: 'QUJD' } });
    api.deleteAnnouncement.mockResolvedValue({ data: { ok: true } });
    const screen = await render(<AnnouncementsScreen />);
    await fireEvent.press(await screen.findByLabelText('Download notice.pdf'));
    await waitFor(() => expect(shareBase64File).toHaveBeenCalledWith('notice.pdf', 'QUJD', 'application/pdf'));
    await fireEvent.press(screen.getByLabelText('Delete Your review'));
    const buttons = Alert.alert.mock.calls.at(-1)[2];
    await act(async () => { await buttons.find((b) => b.text === 'Delete').onPress(); });
    expect(api.deleteAnnouncement).toHaveBeenCalledWith(2);
    expect(screen.queryByText('Your review')).toBeNull();
  });

  it('is read-only for a View-only role', async () => {
    mockUser = { role: 'admin', adminRole: 'hr', access: { announcements: 'view' } };
    const screen = await render(<AnnouncementsScreen />);
    expect(await screen.findByText('Office closed')).toBeTruthy();
    expect(screen.queryByText('New announcement')).toBeNull();
    expect(screen.queryByLabelText('Delete Office closed')).toBeNull();
    expect(screen.getByLabelText('Download notice.pdf')).toBeTruthy();
  });
});
