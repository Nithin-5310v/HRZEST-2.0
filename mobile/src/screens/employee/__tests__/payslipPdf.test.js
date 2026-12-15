// The employee's Payslips screen downloads the month's payslip as a PDF
// (/api/employee/payslip_pdf) and hands it to the phone's share sheet.
import React from 'react';
import { Alert } from 'react-native';
import { render, fireEvent, waitFor } from '@testing-library/react-native';

import PayslipsScreen from '../PayslipsScreen';
import * as api from '../../../api/client';
import { shareBase64File } from '../../../utils/fileShare';

jest.mock('../../../store/ThemeContext', () => ({
  useTheme: () => ({ colors: new Proxy({ screenGradient: ['#fff', '#fff'], brandGradient: ['#2563EB', '#2563EB'] }, {
    get: (target, key) => (key in target ? target[key] : '#2563EB'),
  }) }),
}));
jest.mock('../../../store/AuthContext', () => ({ useAuth: () => ({ user: { company: 'Acme' } }) }));
jest.mock('../../../components/AppTopBar', () => () => null);
jest.mock('../../../api/client', () => ({ fetchEmployeeSalary: jest.fn(), fetchMyPayslipPdf: jest.fn() }));
jest.mock('../../../utils/fileShare', () => ({ shareBase64File: jest.fn().mockResolvedValue('file://x.pdf') }));
jest.setTimeout(30000);

const SALARY = {
  ok: true, month_name: 'November 2026',
  salary: { name: 'Priya', emp_id: 'MAG007', net: 19740, billable: 22, full_days: 18, half_days: 1, late_days: 2,
            leave_days: 1, absent: 1, spd: 1000, gross: 22000, deduction: 2260 },
};

beforeEach(() => {
  jest.clearAllMocks();
  api.fetchEmployeeSalary.mockResolvedValue({ data: SALARY });
});

describe('PayslipsScreen Download PDF', () => {
  it('saves the PDF through the share sheet', async () => {
    api.fetchMyPayslipPdf.mockResolvedValue({ data: {
      ok: true, filename: 'HRZest_Payslip_Priya_November_2026.pdf', pdf_base64: 'JVBERi0xLjQ=' } });
    const screen = await render(<PayslipsScreen navigation={{ goBack: jest.fn() }} />);
    await waitFor(() => expect(screen.getByText('Download PDF')).toBeTruthy());
    await fireEvent.press(screen.getByText('Download PDF'));
    await waitFor(() => expect(shareBase64File).toHaveBeenCalledWith(
      'HRZest_Payslip_Priya_November_2026.pdf', 'JVBERi0xLjQ=', 'application/pdf'));
    const now = new Date();
    expect(api.fetchMyPayslipPdf).toHaveBeenCalledWith(now.getFullYear(), now.getMonth() + 1);
  });

  it('says why when there is no payslip', async () => {
    const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => {});
    api.fetchMyPayslipPdf.mockResolvedValue({ data: { ok: false, msg: "Payslip not found: there's no payslip for that month." } });
    const screen = await render(<PayslipsScreen navigation={{ goBack: jest.fn() }} />);
    await waitFor(() => expect(screen.getByText('Download PDF')).toBeTruthy());
    await fireEvent.press(screen.getByText('Download PDF'));
    await waitFor(() => expect(alert).toHaveBeenCalledWith('Download failed', "Payslip not found: there's no payslip for that month."));
    expect(shareBase64File).not.toHaveBeenCalled();
  });

  it('reports a network failure in plain words', async () => {
    const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => {});
    const err = new Error('Network Error');
    err.isAxiosError = true;
    api.fetchMyPayslipPdf.mockRejectedValue(err);
    const screen = await render(<PayslipsScreen navigation={{ goBack: jest.fn() }} />);
    await waitFor(() => expect(screen.getByText('Download PDF')).toBeTruthy());
    await fireEvent.press(screen.getByText('Download PDF'));
    await waitFor(() => expect(alert).toHaveBeenCalled());
    const [title, message] = alert.mock.calls[0];
    expect(title).toBe('Download failed');
    expect(message).toMatch(/^[A-Z][^:]+: /);           // "Type: reason", never a stack or HTML
    expect(message).not.toMatch(/<|Error:/);
  });
});
