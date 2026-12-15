// The app's leave form files leave like the website's: the company's own
// leave types with this year's balance, From/To dates, and half days
// (Morning / Afternoon) on one date.
import React from 'react';
import { Alert } from 'react-native';
import { render, fireEvent, waitFor, act } from '@testing-library/react-native';

import LeaveScreen from '../LeaveScreen';
import {
  balanceText, buildLeavePayload, leaveDateOptions, leaveKindLabel, rangeDays,
} from '../../../utils/leaveForm';
import * as api from '../../../api/client';

jest.mock('../../../store/AuthContext', () => ({ useAuth: () => ({ signOut: jest.fn() }) }));
jest.mock('../../../store/ThemeContext', () => ({
  useTheme: () => ({
    colors: new Proxy({}, { get: (_t, k) => (/gradient/i.test(String(k)) ? ['#1', '#2'] : '#2563EB') }),
  }),
}));
jest.mock('../../../components/profile/ProfileHeader', () => () => null);
jest.mock('../../../utils/crashReporting', () => ({ reportError: jest.fn() }));
jest.mock('@react-navigation/native', () => {
  const ReactActual = jest.requireActual('react');
  return { useFocusEffect: (cb) => ReactActual.useEffect(cb, []) };
});
jest.mock('../../../api/client', () => ({
  submitLeaveRequest: jest.fn(),
  fetchEmployeeLeaves: jest.fn(),
  cancelLeaveRequest: jest.fn(),
  fetchEmployeePortalSummary: jest.fn(),
}));
jest.setTimeout(30000);

describe('leave form helpers', () => {
  it('builds the website form fields', () => {
    expect(buildLeavePayload({ startISO: '2026-12-21', endISO: '2026-12-23', slot: 'full', typeId: 3, reason: 'Trip' }))
      .toEqual({ leave_date_start: '2026-12-21', leave_date_end: '2026-12-23', leave_type_id: 3, reason: 'Trip' });
  });

  it('keeps a half day to one date with its session', () => {
    expect(buildLeavePayload({ startISO: '2026-12-21', endISO: '2026-12-25', slot: 'Afternoon', typeId: null, reason: 'Dr' }))
      .toEqual({ leave_date_start: '2026-12-21', leave_date_end: '2026-12-21', reason: 'Dr',
        is_half_day: true, half_day_session: 'Afternoon' });
  });

  it('never sends an end before the start', () => {
    expect(buildLeavePayload({ startISO: '2026-12-21', endISO: '2026-12-20', slot: 'full', reason: 'x' }).leave_date_end)
      .toBe('2026-12-21');
  });

  it('counts days and labels rows', () => {
    expect(rangeDays('2026-12-21', '2026-12-21')).toBe(1);
    expect(rangeDays('2026-12-28', '2027-01-03')).toBe(7);
    expect(leaveKindLabel({ leave_type: 'Casual', is_half_day: true, half_day_session: 'Morning' }))
      .toBe('Casual · Half day (Morning)');
    expect(leaveKindLabel({})).toBe('');
    expect(balanceText({ balance: 8, quota: 12 })).toBe('8 of 12 left');
    expect(balanceText({ balance: 7.5, quota: 12 })).toBe('7.5 of 12 left');
  });

  it('offers today and the next 60 days', () => {
    const opts = leaveDateOptions(60, new Date(2026, 11, 15));
    expect(opts).toHaveLength(61);
    expect(opts[0].iso).toBe('2026-12-15');
    expect(opts[60].iso).toBe('2027-02-13');
  });
});

describe('LeaveScreen', () => {
  const SUMMARY = {
    data: {
      ok: true,
      leave: {
        types: [{ id: 1, name: 'Casual Leave' }, { id: 2, name: 'Sick Leave' }],
        by_type: [
          { id: 1, name: 'Casual Leave', quota: 12, used: 4, balance: 8, is_paid: 1 },
          { id: 2, name: 'Sick Leave', quota: 6, used: 0.5, balance: 5.5, is_paid: 1 },
        ],
      },
    },
  };
  const HISTORY = {
    data: {
      ok: true, summary: { approved: 1, pending: 0, rejected: 0, total: 1 },
      leaves: [{ id: 5, leave_date: '2026-11-03', reason: 'Fever', status: 'Approved', created_at: '2026-11-02',
        leave_type: 'Sick Leave', is_half_day: true, half_day_session: 'Morning' }],
    },
  };

  beforeEach(() => {
    jest.clearAllMocks();
    api.fetchEmployeePortalSummary.mockResolvedValue(SUMMARY);
    api.fetchEmployeeLeaves.mockResolvedValue(HISTORY);
    api.submitLeaveRequest.mockResolvedValue({ data: { ok: true } });
  });

  it("shows the company's leave types with their balances", async () => {
    const screen = await render(<LeaveScreen />);
    await waitFor(() => expect(screen.getByTestId('leave-balance-1')).toBeTruthy());
    expect(screen.getByText('Casual Leave (8 of 12 left)')).toBeTruthy();
    expect(screen.getByText('Sick Leave (5.5 of 6 left)')).toBeTruthy();
  });

  it('files a half day of the chosen type', async () => {
    const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => {});
    const screen = await render(<LeaveScreen />);
    await waitFor(() => expect(screen.getByText('Sick Leave (5.5 of 6 left)')).toBeTruthy());
    await fireEvent.press(screen.getByText('Sick Leave (5.5 of 6 left)'));
    await fireEvent.press(screen.getByText('Half day - Afternoon'));
    expect(screen.queryByText('TO')).toBeNull();           // a half day is one date
    await fireEvent.press(screen.getByText('Submit Leave Application'));
    const submit = alert.mock.calls[0][2].find((b) => b.text === 'Submit');
    await act(async () => { await submit.onPress(); });
    const payload = api.submitLeaveRequest.mock.calls[0][0];
    expect(payload).toMatchObject({ leave_type_id: 2, is_half_day: true, half_day_session: 'Afternoon',
      reason: 'Health / Medical' });
    expect(payload.leave_date_end).toBe(payload.leave_date_start);
  });

  it('files a date range for full days', async () => {
    const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => {});
    const screen = await render(<LeaveScreen />);
    await waitFor(() => expect(screen.getByText('TO')).toBeTruthy());
    const opts = leaveDateOptions();
    await fireEvent.press(screen.getByTestId(`leave-from-${opts[3].iso}`));
    await fireEvent.press(screen.getByTestId(`leave-to-${opts[6].iso}`));
    await fireEvent.press(screen.getByText('Submit Leave Application'));
    await act(async () => { await alert.mock.calls[0][2].find((b) => b.text === 'Submit').onPress(); });
    expect(api.submitLeaveRequest.mock.calls[0][0]).toMatchObject({
      leave_date_start: opts[3].iso, leave_date_end: opts[6].iso, leave_type_id: 1,
    });
  });

  it('shows type and half day in the history', async () => {
    const screen = await render(<LeaveScreen />);
    await fireEvent.press(screen.getByText('Leave History'));
    await waitFor(() => expect(screen.getByText('Sick Leave · Half day (Morning)')).toBeTruthy());
  });
});
