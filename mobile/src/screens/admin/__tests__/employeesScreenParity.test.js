// The Employees screen with the website's full form: editing loads the
// employee's current profile and saves only what changed; adding sends the
// extra fields and shows the ID and starting password the server gave.
import React from 'react';
import { Alert } from 'react-native';
import { render, fireEvent, waitFor } from '@testing-library/react-native';

import * as api from '../../../api/client';
import EmployeesScreen from '../EmployeesScreen';

let mockUser = { role: 'admin', adminRole: 'admin' };
jest.mock('../../../store/AuthContext', () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock('../../../store/ThemeContext', () => ({
  useTheme: () => ({
    colors: new Proxy({}, { get: (_t, k) => (/gradient/i.test(String(k)) ? ['#1', '#2'] : '#2563EB') }),
  }),
}));
jest.mock('../../../components/admin/AdminHeader', () => () => null);
jest.mock('../../../components/common/SaasFilterSheet', () => () => null);
jest.mock('../../../utils/crashReporting', () => ({ reportError: jest.fn() }));
jest.mock('@react-navigation/native', () => ({ DrawerActions: { openDrawer: jest.fn() } }));
jest.mock('../../../api/client', () => ({
  fetchEmployees: jest.fn(),
  addEmployee: jest.fn(),
  uploadPhotoForEmployee: jest.fn(),
  getPhotoUrl: jest.fn(() => 'https://example.test/photo.jpg'),
  fetchBillingStatus: jest.fn(),
  editEmployee: jest.fn(),
  deleteEmployee: jest.fn(),
  sendEmailBlast: jest.fn(),
  fetchEmployeeDetail: jest.fn(),
  fetchEmployeeFormOptions: jest.fn(),
}));
jest.setTimeout(30000);

const DETAIL = {
  ok: true, pii_masked: false, pending_leaves: 0, open_tickets: 0, month: {}, leave_used: [],
  employee: { employee_id: 'E1', name: 'Asha', email: 'asha@test.local', role: 'Analyst',
    date_of_joining: '2026-01-05', phone: '98765', city: 'Pune', work_mode: 'office', shift_id: null,
    assigned_hr: null, department: 'Ops' },
};
const OPTIONS = { ok: true, departments: ['Ops'], shifts: [], managers: [], hr_options: [],
  can_reassign_hr: true, can_set_salary: true,
  work_modes: [{ value: 'office', label: 'Office' }, { value: 'wfh', label: 'Work from home' }] };

beforeEach(() => {
  jest.clearAllMocks();
  jest.spyOn(Alert, 'alert').mockImplementation(() => {});
  mockUser = { role: 'admin', adminRole: 'admin' };
  api.fetchEmployees.mockResolvedValue({ data: { employees: [
    { employee_id: 'E1', name: 'Asha', email: 'asha@test.local', role: 'Analyst', department: 'Ops' },
  ] } });
  api.fetchBillingStatus.mockResolvedValue({ data: { ok: false } });
  api.fetchEmployeeDetail.mockResolvedValue({ data: DETAIL });
  api.fetchEmployeeFormOptions.mockResolvedValue({ data: OPTIONS });
});

const nav = { navigate: jest.fn(), dispatch: jest.fn() };

it('edits only the changed field after loading the profile', async () => {
  api.editEmployee.mockResolvedValue({ data: { ok: true, msg: 'saved' } });
  const screen = await render(<EmployeesScreen navigation={nav} route={{}} />);
  await fireEvent.press(await screen.findByText('Asha'));
  await fireEvent.press(await screen.findByText('Edit'));
  await fireEvent.press(await screen.findByText('PERSONAL'));   // sections start folded
  const city = await screen.findByLabelText('City');
  await fireEvent.changeText(city, 'Mysuru');
  await fireEvent.press(screen.getByText('Save Changes'));
  await waitFor(() => expect(api.editEmployee).toHaveBeenCalledWith('E1', { city: 'Mysuru' }));
});

it('hides Edit from a View-only role', async () => {
  mockUser = { role: 'admin', adminRole: 'hr', access: { employees: 'view' } };
  const screen = await render(<EmployeesScreen navigation={nav} route={{}} />);
  await fireEvent.press(await screen.findByText('Asha'));
  await screen.findByText('THIS MONTH');
  expect(screen.queryByText('Edit')).toBeNull();
});

it('adds with a blank password and shows the ID and starting password the server gave', async () => {
  api.addEmployee.mockResolvedValue({ data: { ok: true, employee_id: 'EMP-1007', initial_password: 'Xy7-kettle' } });
  const screen = await render(<EmployeesScreen navigation={nav} route={{}} />);
  await screen.findByText('Asha');
  await fireEvent.press(screen.getByLabelText('Add employee'));
  await fireEvent.changeText(screen.getByPlaceholderText('Ravi Kumar'), 'Kiran');
  await fireEvent.changeText(screen.getByPlaceholderText('EMP-1006'), 'emp-1006');
  await fireEvent.press(await screen.findByText('PERSONAL'));
  await fireEvent.changeText(await screen.findByLabelText('City'), 'Pune');
  await fireEvent.press(screen.getByText('Create Staff Profile'));
  await waitFor(() => expect(api.addEmployee).toHaveBeenCalled());
  const sent = api.addEmployee.mock.calls[0][0];
  expect(sent).toMatchObject({ employee_id: 'EMP-1006', name: 'Kiran', password: '' });
  expect(sent.extra).toMatchObject({ city: 'Pune', work_mode: 'office' });
  expect(sent.extra.department).toBeUndefined();
  const [, body] = Alert.alert.mock.calls.at(-1);
  expect(body).toContain('EMP-1007');
  expect(body).toContain('Xy7-kettle');
});
