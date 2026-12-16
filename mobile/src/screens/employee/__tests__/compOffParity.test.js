// The employee comp-off page shows the website's figures (earned / used /
// available days and the company's rules) and applies for comp-off leave
// with the Comp-off leave type, like the website's Apply form.
import React from 'react';
import { render, fireEvent, waitFor } from '@testing-library/react-native';

import CompOffScreen from '../CompOffScreen';
import ApplyCompOffCard from '../../../components/compoff/ApplyCompOffCard';
import * as api from '../../../api/client';

jest.mock('../../../store/AuthContext', () => ({ useAuth: () => ({ user: { name: 'Asha' } }) }));
jest.mock('../../../store/ThemeContext', () => ({
  useTheme: () => ({
    colors: new Proxy({}, { get: (_t, k) => (/gradient/i.test(String(k)) ? ['#1', '#2'] : '#2563EB') }),
  }),
}));
jest.mock('../../../components/profile/ProfileHeader', () => () => null);
jest.mock('../../../utils/crashReporting', () => ({ reportError: jest.fn() }));
jest.mock('../../../api/client', () => ({
  fetchMyOvertime: jest.fn(),
  fetchEmployeeProfile: jest.fn(),
  fetchEmployeeCompOff: jest.fn(),
  submitLeaveRequest: jest.fn(),
  requestOvertime: jest.fn(),
}));
jest.setTimeout(30000);

const COMPOFF = {
  ok: true, earned_days: 3, used_days: 1, available_days: 2, minutes_per_day: 540, min_ot_minutes: 90,
  compoff_leave_type_id: 7,
  leaves: [{ leave_date: '2026-11-20', status: 'Approved', reason: 'Rest day', created_at: '2026-11-18' }],
};

beforeEach(() => {
  jest.clearAllMocks();
  api.fetchMyOvertime.mockResolvedValue({ data: { ok: true, records: [] } });
  api.fetchEmployeeProfile.mockResolvedValue({ data: { ok: true, profile: { name: 'Asha' } } });
  api.fetchEmployeeCompOff.mockResolvedValue({ data: COMPOFF });
  api.submitLeaveRequest.mockResolvedValue({ data: { ok: true } });
});

describe('CompOffScreen', () => {
  it("shows the balance and the company's rules", async () => {
    const screen = await render(<CompOffScreen />);
    await waitFor(() => expect(screen.getByText('Available balance: 2.0 days')).toBeTruthy());
    expect(screen.getByText('3.0')).toBeTruthy();
    expect(screen.getByText('1.0')).toBeTruthy();
    expect(screen.getByText(/90 minutes/)).toBeTruthy();
    expect(screen.getByText(/540 OT minutes/)).toBeTruthy();
    expect(screen.getByText('Rest day')).toBeTruthy();
  });
});

describe('ApplyCompOffCard', () => {
  it('applies a half day with the Comp-off type', async () => {
    const onSubmitted = jest.fn();
    const screen = await render(<ApplyCompOffCard availableDays={2} leaveTypeId={7} onSubmitted={onSubmitted} />);
    await fireEvent.press(screen.getByText('Half day'));
    await fireEvent.changeText(screen.getByLabelText('Comp-off reason'), 'Extra Saturday');
    await fireEvent.press(screen.getByText('Apply'));
    await waitFor(() => expect(api.submitLeaveRequest).toHaveBeenCalled());
    const payload = api.submitLeaveRequest.mock.calls[0][0];
    expect(payload).toMatchObject({ leave_type_id: 7, is_half_day: true, half_day_session: 'Morning',
      reason: 'Extra Saturday' });
    expect(payload.leave_date_end).toBe(payload.leave_date_start);
    expect(onSubmitted).toHaveBeenCalled();
  });

  it('stays off with no balance, as on the website', async () => {
    const screen = await render(<ApplyCompOffCard availableDays={0} leaveTypeId={7} />);
    expect(screen.getByText(/don't have any comp-off balance/)).toBeTruthy();
    await fireEvent.changeText(screen.getByLabelText('Comp-off reason'), 'x');
    await fireEvent.press(screen.getByText('Apply'));
    expect(api.submitLeaveRequest).not.toHaveBeenCalled();
  });

  it('asks for a reason first', async () => {
    const screen = await render(<ApplyCompOffCard availableDays={1} leaveTypeId={7} />);
    await fireEvent.press(screen.getByText('Apply'));
    expect(screen.getByText('Validation error: give a reason for the comp-off leave.')).toBeTruthy();
    expect(api.submitLeaveRequest).not.toHaveBeenCalled();
  });
});
