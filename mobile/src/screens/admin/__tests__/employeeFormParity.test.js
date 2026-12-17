// The app's Add / Edit Employee form and profile, field for field like the
// website's: the extra fields, only changed fields sent on edit, the add
// form's server names, and the profile summary from GET /api/employees/<id>.
import React from 'react';
import { render, fireEvent } from '@testing-library/react-native';

import * as api from '../../../api/client';
import {
  fieldsFor, EDITABLE_KEYS, blankExtra, extraFromDetail, changedFields, addExtras, checkExtra,
  withManagerName,
} from '../../../utils/employeeForm';
import EmployeeExtraFields from '../../../components/admin/EmployeeExtraFields';
import EmployeeProfileSummary, { profileRows } from '../../../components/admin/EmployeeProfileSummary';

jest.mock('../../../store/ThemeContext', () => ({
  useTheme: () => ({
    colors: new Proxy({}, { get: (_t, k) => (/gradient/i.test(String(k)) ? ['#1', '#2'] : '#2563EB') }),
  }),
}));
jest.mock('../../../api/client', () => ({ fetchEmployeeDetail: jest.fn() }));
jest.setTimeout(30000);

const OPTIONS = {
  departments: ['Ops', 'Sales'],
  shifts: [{ id: 3, name: 'Morning' }],
  managers: [{ employee_id: 'M1', name: 'Meera' }, { employee_id: 'M2', name: 'Arjun' }],
  hr_options: [{ username: 'hr1', label: 'Hema (hr1)' }],
  can_reassign_hr: true,
  can_set_salary: false,
  work_modes: [{ value: 'office', label: 'Office' }, { value: 'wfh', label: 'Work from home' }],
};

describe('employeeForm helpers', () => {
  it('keeps ID, bank numbers and salary on the add form only, as the website does', () => {
    const addKeys = fieldsFor('add').flatMap((s) => s.fields.map((f) => f[0]));
    const editKeys = fieldsFor('edit').flatMap((s) => s.fields.map((f) => f[0]));
    expect(addKeys).toEqual(expect.arrayContaining(['aadhar_number', 'bank_account', 'monthly_salary']));
    expect(editKeys).not.toEqual(expect.arrayContaining(['aadhar_number']));
    expect(editKeys).not.toContain('monthly_salary');
    expect(EDITABLE_KEYS).toEqual(expect.arrayContaining(['name', 'phone', 'city', 'ec_name', 'shift_id']));
    expect(EDITABLE_KEYS).not.toContain('access_role');
  });

  it('fills the edit form from the profile and sends only what changed', () => {
    const start = extraFromDetail({ city: 'Pune', shift_id: 3, work_mode: 'wfh', assigned_hr: 'hr1', dob: null });
    expect(start).toMatchObject({ city: 'Pune', shift_id: '3', work_mode: 'wfh', assigned_hr_username: 'hr1', dob: '' });
    expect(changedFields(start, { ...start, city: ' Mysuru ' })).toEqual({ city: 'Mysuru' });
    expect(changedFields(start, { ...start })).toEqual({});
  });

  it('names the add form fields as the server does and leaves blanks out', () => {
    const extra = { ...blankExtra(), ec_name: 'Ravi', city: 'Pune', monthly_salary: '50000', assigned_hr_username: 'hr1' };
    expect(addExtras(extra)).toEqual({ emergency_contact_name: 'Ravi', city: 'Pune', work_mode: 'office' });
    expect(addExtras(extra, { canSetSalary: true, canReassignHr: true }))
      .toMatchObject({ monthly_salary: '50000', assigned_hr_username: 'hr1' });
  });

  it('checks what the phone can and adds the manager name', () => {
    expect(checkExtra({ dob: '1995-13' })).toMatch(/^Validation error:/);
    expect(checkExtra({ pincode: '5600' })).toMatch(/^Validation error:/);
    expect(checkExtra({ pan_number: 'abcde1234f' })).toBeNull();
    expect(checkExtra({ pan_number: 'ABC' })).toMatch(/^Validation error:/);
    expect(withManagerName({ manager_id: 'M2' }, OPTIONS.managers)).toEqual({ manager_id: 'M2', manager_name: 'Arjun' });
    expect(withManagerName({ city: 'x' }, OPTIONS.managers)).toEqual({ city: 'x' });
  });
});

describe('EmployeeExtraFields', () => {
  it('picks a shift and a manager and hides salary without Payroll edit', async () => {
    const onChange = jest.fn();
    const screen = await render(
      <EmployeeExtraFields mode="add" values={blankExtra()} onChange={onChange} options={OPTIONS} />);
    await fireEvent.press(screen.getByLabelText('Shift: Morning'));
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ shift_id: '3' }));
    await fireEvent.press(screen.getByLabelText('Reports to: Meera'));
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ manager_id: 'M1' }));
    expect(screen.queryByLabelText('Monthly salary (₹)')).toBeNull();
    expect(screen.getByLabelText('Managed by (HR): Hema (hr1)')).toBeTruthy();
  });

  it('offers no HR choice to an HR', async () => {
    const screen = await render(
      <EmployeeExtraFields mode="edit" values={blankExtra()} onChange={jest.fn()}
        options={{ ...OPTIONS, can_reassign_hr: false, hr_options: [] }} />);
    expect(screen.queryByLabelText('Managed by (HR): Hema (hr1)')).toBeNull();
  });
});

describe('EmployeeProfileSummary', () => {
  it('shows the month, leave and details, and says when numbers are masked', async () => {
    api.fetchEmployeeDetail.mockResolvedValue({ data: {
      ok: true, pii_masked: true, pending_leaves: 2, open_tickets: 1,
      month: { present: 18, absent: 1, late: 2, half_days: 0 },
      leave_used: [{ type: 'Casual', days: 3 }],
      employee: { phone: '98765', department: 'Ops', shift_name: 'Morning (09:00 – 18:00)',
        aadhar_number: '********1234', city: 'Pune', work_mode: 'office' },
    } });
    const screen = await render(<EmployeeProfileSummary empId="E1" />);
    expect(await screen.findByText('18')).toBeTruthy();
    expect(screen.getByText('Leave this year: Casual 3')).toBeTruthy();
    expect(screen.getByText('********1234')).toBeTruthy();
    expect(screen.getByText(/masked/)).toBeTruthy();
  });

  it('shows the server error in Type: reason form', async () => {
    api.fetchEmployeeDetail.mockResolvedValue({ data: { ok: false, msg: 'Not found: no such employee.' } });
    const screen = await render(<EmployeeProfileSummary empId="E9" />);
    expect(await screen.findByText('Not found: no such employee.')).toBeTruthy();
  });

  it('lists only the details that are filled in', () => {
    const rows = profileRows({ phone: '1', department: '', city: 'Pune', salary_per_day: null });
    expect(rows.map((r) => r[0])).toEqual(['Phone', 'Work mode', 'Address']);
  });
});
