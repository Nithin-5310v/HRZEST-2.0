// The attendance screen's "Download report (PDF)": the month the screen
// shows, handed to the share sheet; a refusal says why.
import React from 'react';
import { Alert } from 'react-native';
import { render, fireEvent, waitFor } from '@testing-library/react-native';

import AttendanceReportButton from '../AttendanceReportButton';
import * as api from '../../../api/client';
import { shareBase64File } from '../../../utils/fileShare';

jest.mock('../../../store/ThemeContext', () => ({
  useTheme: () => ({ colors: new Proxy({}, { get: () => '#2563EB' }) }),
}));
jest.mock('../../../api/client', () => ({ fetchMyAttendancePdf: jest.fn() }));
jest.mock('../../../utils/fileShare', () => ({ shareBase64File: jest.fn() }));
jest.setTimeout(30000);

beforeEach(() => jest.clearAllMocks());

it('shares the PDF for the month on screen', async () => {
  api.fetchMyAttendancePdf.mockResolvedValue({
    data: { ok: true, filename: 'attendance-TST001-2026-11.pdf', pdf_base64: 'JVBERi0=' },
  });
  const screen = await render(<AttendanceReportButton year={2026} month={11} />);
  await fireEvent.press(screen.getByTestId('attendance-report-pdf'));
  await waitFor(() => expect(shareBase64File).toHaveBeenCalledWith(
    'attendance-TST001-2026-11.pdf', 'JVBERi0=', 'application/pdf'));
  expect(api.fetchMyAttendancePdf).toHaveBeenCalledWith(2026, 11);
});

it("says why when the server refuses", async () => {
  const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => {});
  api.fetchMyAttendancePdf.mockRejectedValue({
    response: { status: 400, data: { ok: false, msg: 'Invalid month: choose this month or an earlier one.' } },
  });
  const screen = await render(<AttendanceReportButton year={2027} month={5} />);
  await fireEvent.press(screen.getByTestId('attendance-report-pdf'));
  await waitFor(() => expect(alert).toHaveBeenCalled());
  expect(alert.mock.calls[0][1]).toMatch(/Invalid month/);
  expect(shareBase64File).not.toHaveBeenCalled();
});
