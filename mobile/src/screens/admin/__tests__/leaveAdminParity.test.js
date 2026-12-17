// The app's leave admin, like the website's Leaves page: request rows show
// type, half day and department; Edit access gets bulk approve / reject;
// the Leave Balance page lists and edits totals; View-only roles see no
// decision buttons (on leaves, holidays and tickets).
import React from 'react';
import { Alert } from 'react-native';
import { render, fireEvent, waitFor, act } from '@testing-library/react-native';

import * as api from '../../../api/client';
import {
  formatLeaveRequest, leaveTypeOptions, sortLeaveRows, bulkResultText, balanceCellText,
  parseTotalDays, filterBalanceRows,
} from '../../../utils/leaveAdmin';
import LeaveRequestsScreen from '../LeaveRequestsScreen';
import LeaveBalancesScreen from '../LeaveBalancesScreen';
import LeavesHolidaysScreen from '../LeavesHolidaysScreen';
import AdminTicketsScreen from '../AdminTicketsScreen';
import { ADMIN_MENU } from '../../../navigation/adminMenu';

let mockUser = null;
jest.mock('../../../store/AuthContext', () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock('../../../store/ThemeContext', () => ({
  useTheme: () => ({
    colors: new Proxy({}, { get: (_t, k) => (/gradient/i.test(String(k)) ? ['#1', '#2'] : '#2563EB') }),
  }),
}));
jest.mock('../../../components/admin/AdminHeader', () => () => null);
jest.mock('../../../components/common/SaasFilterSheet', () => () => null);
jest.mock('../../../utils/crashReporting', () => ({ reportError: jest.fn() }));
jest.mock('@react-navigation/native', () => {
  const mockReact = require('react');
  return {
    DrawerActions: { openDrawer: jest.fn() },
    useNavigation: () => ({ navigate: jest.fn() }),
    // Run the focus callback once, as when the screen opens.
    useFocusEffect: (cb) => mockReact.useEffect(() => cb(), []),
  };
});
jest.mock('../../../api/client', () => ({
  fetchLeaveRequests: jest.fn(),
  leaveAction: jest.fn(),
  bulkLeaveAction: jest.fn(),
  fetchLeaveBalances: jest.fn(),
  setLeaveBalance: jest.fn(),
  fetchCompOff: jest.fn(),
  fetchHolidays: jest.fn(),
  addHoliday: jest.fn(),
  deleteHoliday: jest.fn(),
  fetchAllTickets: jest.fn(),
  ticketAction: jest.fn(),
}));
jest.setTimeout(30000);

const owner = { role: 'admin', adminRole: 'admin' };
const hrView = { role: 'admin', adminRole: 'hr', access: { leaves: 'view', tickets: 'view' } };

const ROWS = [
  { id: 7, employee_id: 'E1', name: 'Asha', leave_date: '2027-01-05', reason: 'Trip', status: 'Pending',
    leave_type: 'Casual Leave', is_half_day: false, department: 'Sales' },
  { id: 9, employee_id: 'E2', name: 'Ravi', leave_date: '2027-01-06', reason: 'Clinic', status: 'Pending',
    leave_type: 'Sick Leave', is_half_day: true, half_day_session: 'Afternoon', department: 'Ops' },
  { id: 3, employee_id: 'E3', name: 'Old', leave_date: '2026-12-01', reason: '[Earned Leave] Wedding',
    status: 'Approved' },
];

function nav(routeNames = ['LeaveRequests', 'LeaveBalances']) {
  return { navigate: jest.fn(), dispatch: jest.fn(), getState: () => ({ routeNames }) };
}

function pressAlertButton(text) {
  const buttons = Alert.alert.mock.calls.at(-1)[2];
  return act(async () => { await buttons.find((b) => b.text === text).onPress(); });
}

beforeEach(() => {
  jest.clearAllMocks();
  jest.spyOn(Alert, 'alert').mockImplementation(() => {});
  mockUser = owner;
  api.fetchLeaveRequests.mockResolvedValue({ data: { ok: true, leaves: ROWS } });
});

describe('leaveAdmin helpers', () => {
  it('formats rows with type, half day and department, and reads old "[Type]" reasons', () => {
    const [a, b, c] = ROWS.map(formatLeaveRequest);
    expect(a.kind).toBe('Casual Leave');
    expect(a.department).toBe('Sales');
    expect(b.kind).toBe('Sick Leave · Half day (Afternoon)');
    expect(c.leave_type).toBe('Earned Leave');
    expect(c.reason).toBe('Wedding');
    expect(formatLeaveRequest({ id: 1, status: 'Declined' }).status).toBe('Rejected');
  });

  it('builds the type filter from the list and sorts numeric ids', () => {
    const rows = ROWS.map(formatLeaveRequest);
    expect(leaveTypeOptions(rows)).toEqual(['All', 'Casual Leave', 'Earned Leave', 'Sick Leave']);
    expect(sortLeaveRows(rows, 'Newest First').map((r) => r.id)).toEqual([9, 7, 3]);
    expect(sortLeaveRows(rows, 'Oldest First').map((r) => r.id)).toEqual([3, 7, 9]);
    expect(sortLeaveRows(rows, 'Name (A-Z)').map((r) => r.employee_name)).toEqual(['Asha', 'Old', 'Ravi']);
  });

  it('words the bulk result and balance cells', () => {
    expect(bulkResultText('approve', { done: 3, skipped: 0 })).toBe('3 approved.');
    expect(bulkResultText('reject', { done: 1, skipped: 2 })).toMatch(/^1 rejected\. 2 skipped/);
    expect(bulkResultText('approve', { done: 1, skipped: 3, short_balance: 2 }))
      .toBe('1 approved. 2 not approved: not enough leave balance. 1 skipped (outside your team, your own, or already decided).');
    expect(balanceCellText({ total: 12, used: 4, remaining: 8 })).toBe('8 of 12 left · 4 used');
    expect(balanceCellText({ total: 12, used: 1.5, remaining: 10.5 })).toBe('10.5 of 12 left · 1.5 used');
  });

  it('accepts whole days 0-366 only, and searches name, ID or department', () => {
    expect(parseTotalDays('15')).toBe(15);
    expect(parseTotalDays('0')).toBe(0);
    expect(parseTotalDays('367')).toBeNull();
    expect(parseTotalDays('1.5')).toBeNull();
    expect(parseTotalDays('')).toBeNull();
    const emps = [{ employee_id: 'E1', name: 'Asha', department: 'Sales' },
      { employee_id: 'E2', name: 'Ravi', department: 'Ops' }];
    expect(filterBalanceRows(emps, 'ops').map((e) => e.employee_id)).toEqual(['E2']);
    expect(filterBalanceRows(emps, 'e1').map((e) => e.employee_id)).toEqual(['E1']);
    expect(filterBalanceRows(emps, '')).toHaveLength(2);
  });

  it('lists Leave balances in the More menu under Leaves access', () => {
    const items = ADMIN_MENU.flatMap((s) => s.items);
    expect(items.find((i) => i.route === 'LeaveBalances')).toMatchObject({ module: 'leaves' });
  });
});

describe('Approvals screen', () => {
  it('shows type, half day and department on each request', async () => {
    const { findByText, getByText } = await render(<LeaveRequestsScreen navigation={nav()} />);
    expect(await findByText('Sick Leave · Half day (Afternoon)')).toBeTruthy();
    expect(getByText('Ops')).toBeTruthy();
    expect(getByText('Casual Leave')).toBeTruthy();
  });

  it('bulk approves the ticked requests', async () => {
    api.bulkLeaveAction.mockResolvedValue({ data: { ok: true, done: 2, skipped: 0 } });
    const screen = await render(<LeaveRequestsScreen navigation={nav()} />);
    await screen.findByText('Asha');
    await fireEvent.press(screen.getByText('Select'));
    await fireEvent.press(screen.getByText('All pending'));
    expect(screen.getByText('2 selected')).toBeTruthy();
    await fireEvent.press(screen.getByText('Approve'));
    await pressAlertButton('Approve');
    expect(api.bulkLeaveAction).toHaveBeenCalledWith('approve', expect.arrayContaining([7, 9]));
    expect(Alert.alert).toHaveBeenLastCalledWith('Done', '2 approved.');
  });

  it('opens Leave balances from the Approvals screen', async () => {
    const navigation = nav();
    const screen = await render(<LeaveRequestsScreen navigation={navigation} />);
    await screen.findByText('Asha');
    await fireEvent.press(screen.getByText('Leave balances'));
    expect(navigation.navigate).toHaveBeenCalledWith('LeaveBalances');
  });

  it('hides decisions from a View-only role, and Leave balances where it is not mounted', async () => {
    mockUser = hrView;
    const screen = await render(<LeaveRequestsScreen navigation={nav(['LeaveRequests'])} />);
    await screen.findByText('Asha');
    expect(screen.queryByText('Approve')).toBeNull();
    expect(screen.queryByText('Select')).toBeNull();
    expect(screen.queryByText('Leave balances')).toBeNull();
  });
});

describe('Leave balances screen', () => {
  const BAL = {
    ok: true, year: 2026,
    types: [{ id: 1, name: 'Casual', annual_quota: 12 }],
    employees: [{ employee_id: 'E1', name: 'Asha', department: 'Sales',
      leaves: [{ leave_type_id: 1, name: 'Casual', total: 12, used: 4, remaining: 8 }] }],
  };

  it('lists balances and saves a new total', async () => {
    api.fetchLeaveBalances.mockResolvedValue({ data: BAL });
    api.setLeaveBalance.mockResolvedValue({ data: { ok: true } });
    const screen = await render(<LeaveBalancesScreen />);
    await fireEvent.press(await screen.findByText('8 of 12 left · 4 used'));
    const box = screen.getByLabelText('Total days');
    await fireEvent.changeText(box, '15');
    await fireEvent.press(screen.getByText('Save'));
    const year = new Date().getFullYear();
    await waitFor(() => expect(api.setLeaveBalance).toHaveBeenCalledWith('E1', 1, 15, year));
    expect(api.fetchLeaveBalances).toHaveBeenCalledTimes(2);
  });

  it('refuses a bad number without calling the server', async () => {
    api.fetchLeaveBalances.mockResolvedValue({ data: BAL });
    const screen = await render(<LeaveBalancesScreen />);
    await fireEvent.press(await screen.findByText('8 of 12 left · 4 used'));
    await fireEvent.changeText(screen.getByLabelText('Total days'), '999');
    await fireEvent.press(screen.getByText('Save'));
    expect(api.setLeaveBalance).not.toHaveBeenCalled();
    expect(Alert.alert.mock.calls.at(-1)[1]).toMatch(/^Validation error:/);
  });

  it('shows the server error in Type: reason form', async () => {
    api.fetchLeaveBalances.mockResolvedValue({ data: { ok: false, msg: 'Access denied: no Leaves access.' } });
    const screen = await render(<LeaveBalancesScreen />);
    expect(await screen.findByText('Access denied: no Leaves access.')).toBeTruthy();
  });

  it('is read-only for a View-only role', async () => {
    mockUser = hrView;
    api.fetchLeaveBalances.mockResolvedValue({ data: BAL });
    const screen = await render(<LeaveBalancesScreen />);
    await fireEvent.press(await screen.findByText('8 of 12 left · 4 used'));
    expect(screen.queryByLabelText('Total days')).toBeNull();
  });
});

describe('Leaves & holidays tab', () => {
  it('lists the pending requests the server sends under "leaves"', async () => {
    const screen = await render(<LeavesHolidaysScreen navigation={nav()} />);
    expect(await screen.findByText('Pending Leave Approvals (2)')).toBeTruthy();
    expect(screen.getAllByText('Approve')).toHaveLength(2);
  });

  it('shows no decision buttons to a View-only role', async () => {
    mockUser = hrView;
    const screen = await render(<LeavesHolidaysScreen navigation={nav()} />);
    expect(await screen.findByText('Pending Leave Approvals (2)')).toBeTruthy();
    expect(screen.queryByText('Approve')).toBeNull();
  });
});

describe('Tickets screen', () => {
  const TICKET = { id: 5, employee_id: 'E1', name: 'Asha', category: 'IT', subject: 'Laptop',
    description: 'Broken', priority: 'High', status: 'Open', admin_response: null };

  it('saves a status change without a reply and shows the server message', async () => {
    api.fetchAllTickets.mockResolvedValue({ data: { ok: true, tickets: [TICKET] } });
    api.ticketAction.mockResolvedValue({ data: { ok: true, msg: '✅ Ticket status updated.' } });
    const screen = await render(<AdminTicketsScreen />);
    await fireEvent.press(await screen.findByText('Laptop'));
    // The last 'Resolved' is the open ticket's status chip (the first is the list filter).
    await fireEvent.press(screen.getAllByText('Resolved').at(-1));
    await fireEvent.press(screen.getByText('Save & Send Response'));
    await waitFor(() => expect(api.ticketAction).toHaveBeenCalledWith(5, 'Resolved', ''));
    expect(Alert.alert).toHaveBeenLastCalledWith('Updated', '✅ Ticket status updated.');
  });

  it('is read-only for a View-only role', async () => {
    mockUser = hrView;
    api.fetchAllTickets.mockResolvedValue({ data: { ok: true, tickets: [TICKET] } });
    const screen = await render(<AdminTicketsScreen />);
    await fireEvent.press(await screen.findByText('Laptop'));
    expect(screen.getByText('Broken')).toBeTruthy();
    expect(screen.queryByText('Save & Send Response')).toBeNull();
  });
});
