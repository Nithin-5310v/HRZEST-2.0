// The admin home and More tab follow the website: pages show by Roles &
// Access, the search box finds pages, employees, tickets and leave, and the
// cards show the server's real figures (on leave, pending overtime, recent
// activity) instead of fields that never existed.
import React from 'react';
import { render, fireEvent, waitFor, act } from '@testing-library/react-native';

import { visibleMenu, visibleFooter, matchPages, searchTarget } from '../../../navigation/adminMenu';
import AdminDashboard from '../AdminDashboard';
import AdminMoreScreen from '../AdminMoreScreen';
import * as api from '../../../api/client';

let mockUser = null;
jest.mock('../../../store/AuthContext', () => ({
  useAuth: () => ({ user: mockUser, updateUser: jest.fn(), signOut: jest.fn(), switchToEmployeeView: jest.fn() }),
}));
jest.mock('../../../store/ThemeContext', () => ({
  useTheme: () => ({
    colors: new Proxy({}, { get: (_t, k) => (/gradient/i.test(String(k)) ? ['#1', '#2'] : '#2563EB') }),
  }),
}));
jest.mock('../../../components/admin/AdminHeader', () => () => null);
jest.mock('../../../components/AppTopBar', () => () => null);
jest.mock('../../../components/admin/RegistrationChecklistCard', () => () => null);
jest.mock('../../../components/admin/AnalyticsOverviewCard', () => () => null);
jest.mock('../../../components/admin/QuickActionGrid', () => () => null);
jest.mock('../../../components/AiChatModal', () => () => null);
jest.mock('../../../utils/crashReporting', () => ({ reportError: jest.fn() }));
jest.mock('../../../utils/useLiveRefresh', () => {
  const ReactActual = jest.requireActual('react');
  return {
    __esModule: true,
    formatUpdated: () => 'Updated just now',
    default: (load) => {
      ReactActual.useEffect(() => { load(); }, []);
      return { lastUpdated: null, refresh: load };
    },
  };
});
jest.mock('../../../api/client', () => ({
  fetchDashboard: jest.fn(), searchAdmin: jest.fn(), getCompanySlug: () => 'acme',
}));
jest.setTimeout(30000);

const OWNER = { role: 'admin', adminRole: 'admin', name: 'Owner', company: 'Acme' };
const HR = (access) => ({ role: 'admin', adminRole: 'hr', name: 'Hema', access });

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = OWNER;
});

describe('admin menu by Roles & Access', () => {
  it('shows the owner every page', () => {
    const routes = visibleMenu(OWNER).flatMap((g) => g.items.map((i) => i.route));
    expect(routes).toEqual(expect.arrayContaining(['OrgChart', 'SeatsBilling', 'Payroll', 'Tickets']));
    expect(visibleFooter(OWNER).map((i) => i.route)).toEqual(['Organization', 'Settings']);
  });

  it("shows HR only the pages its role opens on the website", () => {
    const user = HR({ payroll: 'view', tickets: 'none', attendance: 'view', organization: 'view' });
    const routes = visibleMenu(user).flatMap((g) => g.items.map((i) => i.route));
    expect(routes).toContain('Payroll');
    expect(routes).not.toContain('Tickets');
    expect(routes).not.toContain('MarkAttendance');   // needs attendance edit
    expect(routes).not.toContain('OrgChart');         // owner-only on the website
    expect(routes).not.toContain('SeatsBilling');
    expect(visibleFooter(user).map((i) => i.route)).toEqual(['Organization']);
  });

  it('keeps every page until the levels arrive', () => {
    const routes = visibleMenu(HR(undefined)).flatMap((g) => g.items.map((i) => i.route));
    expect(routes).toContain('Tickets');
    expect(routes).not.toContain('OrgChart');
  });

  it('matches pages by name and keywords, within what the role may open', () => {
    expect(matchPages('pay', OWNER).map((p) => p.route)).toContain('Payroll');
    expect(matchPages('salary', OWNER).map((p) => p.route)).toContain('Payroll');
    expect(matchPages('pay', HR({ payroll: 'none' })).map((p) => p.route)).not.toContain('Payroll');
    expect(matchPages('p', OWNER)).toEqual([]);
  });

  it('sends each kind of result to its screen', () => {
    expect(searchTarget({ type: 'employee', id: 'TST001' })).toEqual({ route: 'Employees', params: { search: 'TST001' } });
    expect(searchTarget({ type: 'ticket', id: 3 })).toEqual({ route: 'Tickets' });
    expect(searchTarget({ type: 'leave', id: 9 })).toEqual({ route: 'LeaveRequests' });
    expect(searchTarget({ type: 'page', route: 'Payroll' })).toEqual({ route: 'Payroll' });
    expect(searchTarget({ type: 'other' })).toBeNull();
  });
});

describe('AdminMoreScreen', () => {
  it('offers HR its own employee view and hides owner-only pages', async () => {
    mockUser = HR({ tickets: 'view' });
    const screen = await render(<AdminMoreScreen navigation={{ navigate: jest.fn() }} />);
    expect(screen.getByText('My employee view')).toBeTruthy();
    expect(screen.getByText('Tickets')).toBeTruthy();
    expect(screen.queryByText('Org chart')).toBeNull();
    expect(screen.queryByText('Company settings')).toBeNull();
  });

  it('offers a custom role its own employee view too', async () => {
    mockUser = { role: 'admin', adminRole: 'ops_lead', access: {} };
    const screen = await render(<AdminMoreScreen navigation={{ navigate: jest.fn() }} />);
    expect(screen.getByText('My employee view')).toBeTruthy();
  });
});

describe('AdminDashboard', () => {
  const DASH = {
    ok: true, total: 10, present: 7, absent: 3, late: 2, on_leave: 1,
    pending_leaves: 2, pending_ot: 4, pending_resignations: 1, pending_tickets: 0,
    announcements: [], today_rows: [], company_name: 'Acme',
    recent_activities: [{ id: '1', title: 'Salary update', description: 'Daily rate changed', time: '15 Dec, 10:00 AM' }],
  };

  it('shows the real pending figures and recent activity', async () => {
    api.fetchDashboard.mockResolvedValue({ data: DASH });
    const screen = await render(<AdminDashboard navigation={{ navigate: jest.fn() }} />);
    await waitFor(() => expect(screen.getByText('Overtime Requests')).toBeTruthy());
    expect(screen.getByText('Resignations')).toBeTruthy();
    expect(screen.queryByText('Open Tickets')).toBeNull();      // none open
    expect(screen.queryByText('Payroll Approval')).toBeNull();  // never existed on the server
    expect(screen.getByText('Salary update')).toBeTruthy();
    expect(screen.getAllByText('Late').length).toBeGreaterThanOrEqual(2);  // hero + attendance card
  });

  it('hides the overtime card for a role without Overtime access', async () => {
    api.fetchDashboard.mockResolvedValue({ data: { ...DASH, pending_ot: null } });
    const screen = await render(<AdminDashboard navigation={{ navigate: jest.fn() }} />);
    await waitFor(() => expect(screen.getByText('Resignations')).toBeTruthy());
    expect(screen.queryByText('Overtime Requests')).toBeNull();
  });

  it('searches and opens what it finds', async () => {
    jest.useFakeTimers();
    try {
      api.fetchDashboard.mockResolvedValue({ data: DASH });
      api.searchAdmin.mockResolvedValue({
        data: { ok: true, results: [{ type: 'employee', id: 'TST001', label: 'Test Employee', sub: 'TST001' }] },
      });
      const navigate = jest.fn();
      const screen = await render(<AdminDashboard navigation={{ navigate }} />);
      await fireEvent.changeText(screen.getByPlaceholderText('Search employees or features...'), 'Test');
      await act(async () => { jest.advanceTimersByTime(350); });
      await waitFor(() => expect(screen.getByText('Test Employee')).toBeTruthy());
      expect(api.searchAdmin).toHaveBeenCalledWith('Test');
      await fireEvent.press(screen.getByText('Test Employee'));
      expect(navigate).toHaveBeenCalledWith('Employees', { search: 'TST001' });
    } finally {
      jest.useRealTimers();
    }
  });
});
