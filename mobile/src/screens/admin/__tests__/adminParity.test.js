// Admin screens that now match the website: Roles & Access levels decide
// which buttons show, the bell's "Clear all", a new shift's half-day time,
// and one employee's month with the daily rate editable.
import React from 'react';
import { Alert } from 'react-native';
import { render, fireEvent, waitFor } from '@testing-library/react-native';

import { canAccess, isOwnerAdmin } from '../../../utils/access';
import { shiftMidpoint } from '../../../utils/shifts';
import EmployeeSalaryDetailSheet from '../../../components/admin/salary/EmployeeSalaryDetailSheet';
import NotificationsScreen from '../../NotificationsScreen';
import * as api from '../../../api/client';

let mockUser = null;
jest.mock('../../../store/AuthContext', () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock('../../../store/ThemeContext', () => ({
  useTheme: () => ({
    colors: new Proxy({}, { get: (_t, k) => (/gradient/i.test(String(k)) ? ['#1', '#2'] : '#2563EB') }),
  }),
}));
jest.mock('../../../components/profile/ProfileHeader', () => () => null);
jest.mock('../../../utils/crashReporting', () => ({ reportError: jest.fn() }));
jest.mock('../../../api/client', () => ({
  fetchNotifications: jest.fn(),
  fetchEmployeeNotifications: jest.fn(),
  markNotificationsRead: jest.fn(),
  markEmployeeNotificationsRead: jest.fn(),
  clearNotifications: jest.fn(),
  clearEmployeeNotifications: jest.fn(),
  broadcastNotification: jest.fn(),
}));
jest.setTimeout(30000);

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = null;
});

describe('canAccess', () => {
  const hr = (access) => ({ role: 'admin', adminRole: 'hr', access });

  it('gives the owner admin everything', () => {
    expect(isOwnerAdmin({ role: 'admin', adminRole: 'admin' })).toBe(true);
    expect(canAccess({ role: 'admin', adminRole: 'admin' }, 'payroll', 'edit')).toBe(true);
    expect(canAccess({ role: 'admin' }, 'payroll', 'edit')).toBe(true);
  });

  it('follows the role levels the server sent', () => {
    const user = hr({ payroll: 'view', announcements: 'edit', organization: 'none' });
    expect(canAccess(user, 'payroll', 'view')).toBe(true);
    expect(canAccess(user, 'payroll', 'edit')).toBe(false);
    expect(canAccess(user, 'announcements', 'edit')).toBe(true);
    expect(canAccess(user, 'organization')).toBe(false);
    expect(canAccess(user, 'unknown_module')).toBe(false);
  });

  it('uses the fallback until the levels arrive', () => {
    expect(canAccess(hr(undefined), 'payroll', 'edit', true)).toBe(true);
    expect(canAccess(hr(undefined), 'payroll', 'edit', false)).toBe(false);
  });

  it('never lets an employee sign-in in', () => {
    expect(canAccess({ role: 'employee' }, 'payroll')).toBe(false);
    expect(canAccess(null, 'payroll')).toBe(false);
  });
});

describe('shiftMidpoint', () => {
  it('is the middle of a day shift', () => {
    expect(shiftMidpoint('09:00', '18:00')).toBe('13:30');
    expect(shiftMidpoint('10:00', '19:00')).toBe('14:30');
  });

  it('wraps an overnight shift past midnight', () => {
    expect(shiftMidpoint('22:00', '06:00')).toBe('02:00');
    expect(shiftMidpoint('20:00', '04:30')).toBe('00:15');
  });
});

describe('EmployeeSalaryDetailSheet', () => {
  const EMP = {
    name: 'Asha Rao', employeeId: 'TST001', role: 'Engineer', spd: 1500,
    raw: { billable: 22, full_days: 20, late_days: 1, half_days: 1, absent: 0, leave_days: 0,
      gross: 31500, late_ded: 150, early_ded: 0, incentive: 1000, pf: 1800, pt: 200, tds: 0, net: 30350 },
  };

  it('shows the month and saves a new daily rate', async () => {
    const onSaveRate = jest.fn().mockResolvedValue(null);
    const screen = await render(
      <EmployeeSalaryDetailSheet employee={EMP} visible onClose={jest.fn()} onSaveRate={onSaveRate} />,
    );
    expect(screen.getByText('Asha Rao')).toBeTruthy();
    expect(screen.getByText('₹30,350')).toBeTruthy();
    await fireEvent.changeText(screen.getByLabelText('Daily rate'), '1600');
    await fireEvent.press(screen.getByText('Save daily rate'));
    await waitFor(() => expect(onSaveRate).toHaveBeenCalledWith(EMP, 1600));
  });

  it('refuses a rate that is not a number', async () => {
    const onSaveRate = jest.fn();
    const screen = await render(
      <EmployeeSalaryDetailSheet employee={EMP} visible onClose={jest.fn()} onSaveRate={onSaveRate} />,
    );
    await fireEvent.changeText(screen.getByLabelText('Daily rate'), 'abc');
    await fireEvent.press(screen.getByText('Save daily rate'));
    expect(await screen.findByText('Validation error: enter the daily rate as a number.')).toBeTruthy();
    expect(onSaveRate).not.toHaveBeenCalled();
  });

  it('hides the rate editor without payroll edit access', async () => {
    const screen = await render(
      <EmployeeSalaryDetailSheet employee={EMP} visible onClose={jest.fn()} onSaveRate={jest.fn()} canEditRate={false} />,
    );
    expect(screen.queryByText('Save daily rate')).toBeNull();
    expect(screen.getByText('₹30,350')).toBeTruthy();
  });
});

describe('NotificationsScreen', () => {
  const NOTES = [
    { id: 1, title: 'Leave request', message: 'Asha asked for leave', unread: true, type: 'Leave' },
    { id: 2, title: 'Payroll locked', message: 'November is locked', unread: false, type: 'HR' },
  ];

  it('clears the admin bell after confirming', async () => {
    mockUser = { role: 'admin', adminRole: 'admin' };
    api.fetchNotifications.mockResolvedValue({ data: { notifications: NOTES } });
    api.clearNotifications.mockResolvedValue({ data: { ok: true } });
    const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => {});
    const screen = await render(<NotificationsScreen />);
    await waitFor(() => expect(screen.getByText('Leave request')).toBeTruthy());

    await fireEvent.press(screen.getByTestId('notifications-clear-all'));
    const buttons = alert.mock.calls[0][2];
    expect(api.clearNotifications).not.toHaveBeenCalled();
    await buttons.find((b) => b.text === 'Clear all').onPress();

    expect(api.clearNotifications).toHaveBeenCalled();
    expect(api.clearEmployeeNotifications).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByText('Leave request')).toBeNull());
  });

  it("clears only the employee's own bell", async () => {
    mockUser = { role: 'employee', employeeId: 'TST001' };
    api.fetchEmployeeNotifications.mockResolvedValue({ data: { notifications: NOTES } });
    api.clearEmployeeNotifications.mockResolvedValue({ data: { ok: true } });
    const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => {});
    const screen = await render(<NotificationsScreen />);
    await waitFor(() => expect(screen.getByText('Payroll locked')).toBeTruthy());

    await fireEvent.press(screen.getByTestId('notifications-clear-all'));
    await alert.mock.calls[0][2].find((b) => b.text === 'Clear all').onPress();
    expect(api.clearEmployeeNotifications).toHaveBeenCalled();
    expect(api.clearNotifications).not.toHaveBeenCalled();
  });

  it('shows Send Broadcast to HR only with announcements edit access', async () => {
    api.fetchNotifications.mockResolvedValue({ data: { notifications: [] } });
    mockUser = { role: 'admin', adminRole: 'hr', access: { announcements: 'view' } };
    const viewOnly = await render(<NotificationsScreen />);
    await waitFor(() => expect(api.fetchNotifications).toHaveBeenCalled());
    expect(viewOnly.queryByText('Send Broadcast')).toBeNull();
    viewOnly.unmount();

    mockUser = { role: 'admin', adminRole: 'hr', access: { announcements: 'edit' } };
    const editor = await render(<NotificationsScreen />);
    expect(await editor.findByText('Send Broadcast')).toBeTruthy();
  });
});
