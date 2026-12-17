// The admin attendance screen downloads the website's monthly Excel for the
// month on screen, through the share sheet.
import React from 'react';
import { Alert } from 'react-native';
import { render, fireEvent, waitFor } from '@testing-library/react-native';

import * as api from '../../../api/client';
import { shareBase64File } from '../../../utils/fileShare';
import AttendanceScreen from '../AttendanceScreen';

jest.mock('../../../store/ThemeContext', () => ({
  useTheme: () => ({
    colors: new Proxy({}, { get: (_t, k) => (/gradient/i.test(String(k)) ? ['#1', '#2'] : '#2563EB') }),
  }),
}));
jest.mock('../../../components/admin/AdminHeader', () => () => null);
jest.mock('../../../components/admin/TodayAttendance', () => () => null);
jest.mock('../../../components/common/SaasFilterSheet', () => () => null);
jest.mock('../../../utils/fileShare', () => ({ shareBase64File: jest.fn(() => Promise.resolve()) }));
jest.mock('../../../utils/useLiveRefresh', () => ({
  __esModule: true,
  default: () => ({ lastUpdated: null, refresh: jest.fn() }),
  formatUpdated: () => '',
}));
jest.mock('@react-navigation/native', () => ({ DrawerActions: { openDrawer: jest.fn() } }));
jest.mock('../../../api/client', () => ({
  fetchDashboard: jest.fn(() => Promise.resolve({ data: {} })),
  fetchMonthlyReport: jest.fn(() => Promise.resolve({ data: {} })),
  fetchMonthlyReportExport: jest.fn(),
}));
jest.setTimeout(30000);

beforeEach(() => {
  jest.clearAllMocks();
  jest.spyOn(Alert, 'alert').mockImplementation(() => {});
});

it('downloads the month as Excel', async () => {
  api.fetchMonthlyReportExport.mockResolvedValue({ data: { ok: true, filename: 'attendance_2026_12.xlsx',
    mime: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', data: 'UEsD' } });
  const now = new Date();
  const screen = await render(<AttendanceScreen navigation={{ navigate: jest.fn(), dispatch: jest.fn() }} />);
  await fireEvent.press(screen.getByText('Excel'));
  await waitFor(() => expect(api.fetchMonthlyReportExport).toHaveBeenCalledWith(now.getFullYear(), now.getMonth() + 1));
  expect(shareBase64File).toHaveBeenCalledWith('attendance_2026_12.xlsx', 'UEsD',
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet');
});

it('shows the server error', async () => {
  api.fetchMonthlyReportExport.mockResolvedValue({ data: { ok: false, msg: 'Access denied: no Attendance access.' } });
  const screen = await render(<AttendanceScreen navigation={{ navigate: jest.fn(), dispatch: jest.fn() }} />);
  await fireEvent.press(screen.getByText('Excel'));
  await waitFor(() => expect(Alert.alert).toHaveBeenCalledWith('Export failed', 'Access denied: no Attendance access.'));
  expect(shareBase64File).not.toHaveBeenCalled();
});
