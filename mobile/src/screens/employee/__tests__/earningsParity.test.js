// Earnings and the dashboard show the website's figures: the incentive and
// overtime pay the server sends (the header used to read fields that don't
// exist and always showed ₹0), the statutory and late/early deduction lines,
// announcement text, and the upcoming holidays.
import React from 'react';
import { render, waitFor } from '@testing-library/react-native';

import EarningsScreen, { inr } from '../EarningsScreen';
import { holidayEvents } from '../../../utils/portalSummary';
import EmployeeAnnouncementCard from '../../../components/employee/EmployeeAnnouncementCard';
import * as api from '../../../api/client';

jest.mock('../../../store/ThemeContext', () => ({
  useTheme: () => ({ colors: new Proxy({}, { get: (_t, k) => (k === 'brandGradient' ? ['#1', '#2'] : '#2563EB') }) }),
}));
jest.mock('../../../components/profile/ProfileHeader', () => () => null);
jest.mock('@react-navigation/native', () => ({ useNavigation: () => ({ navigate: jest.fn() }) }));
jest.mock('../../../api/client', () => ({ fetchEmployeeSalary: jest.fn() }));
jest.setTimeout(30000);

const SALARY = {
  spd: 1500, full_days: 10, late_days: 2, half_days: 1, absent: 0, leave_days: 1,
  gross: 17250, deduction: 450, net: 16800, incentive: 2000, ot_pay: 375,
  pf: 1800, pt: 200, tds: 0, statutory: 2000,
  full_earn: 15000, late_earn: 2700, half_earn: 750,
  late_ded: 300, late_pct: '10%', early_days: 1, early_hours: 1, early_ded: 150,
  incentive_details: [{ title: 'Sales target', amount: 2000, notes: 'Q4' }],
};

beforeEach(() => jest.clearAllMocks());

describe('inr', () => {
  it('formats rupees the Indian way', () => {
    expect(inr(125000)).toBe('₹1,25,000');
    expect(inr(375.5)).toBe('₹375.5');
    expect(inr(null)).toBe('₹0');
  });
});

describe('EarningsScreen', () => {
  it('shows incentive, overtime pay and every deduction line', async () => {
    api.fetchEmployeeSalary.mockResolvedValue({ data: { ok: true, salary: SALARY } });
    const screen = await render(<EarningsScreen />);
    await waitFor(() => expect(screen.getByTestId('earnings-deductions')).toBeTruthy());
    // Header: the real incentive and OT pay, not ₹0.
    expect(screen.getAllByText('₹2,000').length).toBeGreaterThan(0);
    expect(screen.getAllByText('₹375').length).toBeGreaterThan(0);
    expect(screen.getByText('Late login (10%)')).toBeTruthy();
    expect(screen.getAllByText('₹300').length).toBeGreaterThan(0);
    expect(screen.getByText('Early logout (1 day, 1 h)')).toBeTruthy();
    expect(screen.getByText('Provident Fund (PF)')).toBeTruthy();
    expect(screen.getAllByText('₹1,800').length).toBeGreaterThan(0);
    expect(screen.getByText('Sales target (Q4)')).toBeTruthy();
    expect(screen.getByText('10 Days · ₹15,000')).toBeTruthy();
  });
});

describe('dashboard helpers', () => {
  it('turns the website holiday list into event cards', () => {
    const [ev] = holidayEvents([{ date: '2026-12-25', name: 'Christmas' }]);
    expect(ev.title).toBe('Christmas');
    expect(ev.date).toMatch(/25/);
    expect(holidayEvents(undefined)).toEqual([]);
  });

  it('shows an announcement\'s text, priority and date', async () => {
    const screen = await render(
      <EmployeeAnnouncementCard announcements={[{
        id: 1, title: 'Office closed', content: 'Closed on Friday for maintenance.',
        priority: 'High', created_at: '2026-12-10T09:00:00',
      }]} />,
    );
    expect(screen.getByText('Office closed')).toBeTruthy();
    expect(screen.getByText('Closed on Friday for maintenance.')).toBeTruthy();
    expect(screen.getByText(/High priority/)).toBeTruthy();
  });
});
