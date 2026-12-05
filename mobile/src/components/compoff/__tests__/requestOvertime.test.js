// An employee asks for overtime from the Comp-Off screen: a day (a week back
// to two weeks ahead), the extra hours and a reason. Admin or HR approves it,
// and only approved overtime is paid (utils/overtime_requests.py).
import React from 'react';
import { Alert } from 'react-native';
import { render, fireEvent, waitFor } from '@testing-library/react-native';

import RequestOvertimeCard, { dateOptions } from '../RequestOvertimeCard';
import * as api from '../../../api/client';

jest.mock('../../../store/ThemeContext', () => ({
  useTheme: () => ({ colors: new Proxy({}, { get: () => '#2563EB' }) }),
}));
jest.mock('../../../api/client', () => ({ requestOvertime: jest.fn() }));
jest.setTimeout(30000);

beforeEach(() => {
  jest.clearAllMocks();
  jest.spyOn(Alert, 'alert').mockImplementation(() => {});
});

describe('dateOptions', () => {
  it('runs from a week back to two weeks ahead, with today marked', () => {
    const opts = dateOptions(new Date(2026, 11, 5));
    expect(opts).toHaveLength(22);
    expect(opts[0].iso).toBe('2026-11-28');
    expect(opts[7]).toMatchObject({ iso: '2026-12-05', day: 'Today', num: 5 });
    expect(opts[21].iso).toBe('2026-12-19');
  });
});

describe('RequestOvertimeCard', () => {
  it('sends the day, hours and reason, then refreshes the list', async () => {
    api.requestOvertime.mockResolvedValue({ data: { ok: true, msg: 'Overtime request sent.' } });
    const onSubmitted = jest.fn();
    const screen = await render(<RequestOvertimeCard onSubmitted={onSubmitted} />);
    await fireEvent.press(screen.getByLabelText('More hours'));            // 2 h -> 2 h 30 m
    expect(screen.getByTestId('ot-hours').props.children).toBe('2 h 30 m');
    await fireEvent.changeText(screen.getByTestId('ot-reason'), '  Release night  ');
    await fireEvent.press(screen.getByTestId('ot-submit'));
    await waitFor(() => expect(onSubmitted).toHaveBeenCalled());
    const [date, hours, reason] = api.requestOvertime.mock.calls[0];
    expect(date).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    expect(hours).toBe(2.5);
    expect(reason).toBe('Release night');
    expect(Alert.alert).toHaveBeenCalledWith('Request sent', 'Overtime request sent.');
  });

  it('asks for a reason before sending', async () => {
    const screen = await render(<RequestOvertimeCard />);
    await fireEvent.press(screen.getByTestId('ot-submit'));
    expect(api.requestOvertime).not.toHaveBeenCalled();
    expect(Alert.alert).toHaveBeenCalledWith('Missing reason', 'Missing reason: say what the overtime is for.');
  });

  it("shows the server's reason when the request is refused", async () => {
    api.requestOvertime.mockRejectedValue({
      response: { status: 400, data: { ok: false, msg: 'Already requested: you have an overtime request for 05 Dec 2026.' } },
    });
    const screen = await render(<RequestOvertimeCard />);
    await fireEvent.changeText(screen.getByTestId('ot-reason'), 'Audit');
    await fireEvent.press(screen.getByTestId('ot-submit'));
    await waitFor(() => expect(Alert.alert).toHaveBeenCalled());
    expect(Alert.alert.mock.calls[0][0]).toBe('Not sent');
    expect(Alert.alert.mock.calls[0][1]).toContain('Already requested');
  });

  it('keeps the hours between half an hour and twelve', async () => {
    const screen = await render(<RequestOvertimeCard />);
    for (let i = 0; i < 6; i += 1) await fireEvent.press(screen.getByLabelText('Fewer hours'));
    expect(screen.getByTestId('ot-hours').props.children).toBe('30 m');
  });
});
