// An employee asks for overtime from the Comp-Off screen: a day (a week back
// to two weeks ahead), a From-To time and a reason. It goes to their assigned
// HR; once approved they can check in again for it, and only the time worked
// inside it is paid (utils/overtime_requests.py, utils/workday.py).
import React from 'react';
import { Alert } from 'react-native';
import { render, fireEvent, waitFor } from '@testing-library/react-native';

import RequestOvertimeCard, { dateOptions, fromMinutes, lengthMinutes, toMinutes } from '../RequestOvertimeCard';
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

describe('time helpers', () => {
  it('steps through the day and wraps at midnight', () => {
    expect(toMinutes('18:30')).toBe(1110);
    expect(toMinutes('18:30:00')).toBe(1110);
    expect(toMinutes('')).toBeNull();
    expect(fromMinutes(1110)).toBe('18:30');
    expect(fromMinutes(1440 + 30)).toBe('00:30');
    expect(fromMinutes(-30)).toBe('23:30');
    expect(lengthMinutes('18:30', '20:30')).toBe(120);
    expect(lengthMinutes('22:00', '01:00')).toBe(180);
  });
});

describe('RequestOvertimeCard', () => {
  it('sends the day, From-To time and reason, then refreshes the list', async () => {
    api.requestOvertime.mockResolvedValue({ data: { ok: true, msg: 'Overtime request sent to Priya HR (HR01).' } });
    const onSubmitted = jest.fn();
    const screen = await render(
      <RequestOvertimeCard approver="Priya HR (HR01)" defaultStart="18:00" defaultEnd="20:00"
        onSubmitted={onSubmitted} />);
    expect(screen.getByTestId('ot-start').props.children).toBe('18:00');
    await fireEvent.press(screen.getByLabelText('To later'));               // 20:00 -> 20:30
    expect(screen.getByTestId('ot-end').props.children).toBe('20:30');
    expect(screen.getByTestId('ot-length').props.children.join('')).toBe('2 h 30 m of overtime');
    await fireEvent.changeText(screen.getByTestId('ot-reason'), '  Release night  ');
    await fireEvent.press(screen.getByTestId('ot-submit'));
    await waitFor(() => expect(onSubmitted).toHaveBeenCalled());
    const [date, start, end, reason] = api.requestOvertime.mock.calls[0];
    expect(date).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    expect([start, end]).toEqual(['18:00', '20:30']);
    expect(reason).toBe('Release night');
    expect(Alert.alert).toHaveBeenCalledWith('Request sent', 'Overtime request sent to Priya HR (HR01).');
  });

  it('shows whom the request goes to', async () => {
    const screen = await render(<RequestOvertimeCard approver="Priya HR (HR01)" />);
    expect(screen.getByTestId('ot-approver')).toHaveTextContent('Goes to: Priya HR (HR01)');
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

  it('refuses a time shorter than half an hour', async () => {
    const screen = await render(<RequestOvertimeCard defaultStart="18:00" defaultEnd="20:00" />);
    for (let i = 0; i < 4; i += 1) await fireEvent.press(screen.getByLabelText('To earlier'));   // 18:00-18:00
    await fireEvent.changeText(screen.getByTestId('ot-reason'), 'Audit');
    await fireEvent.press(screen.getByTestId('ot-submit'));
    expect(api.requestOvertime).not.toHaveBeenCalled();
    expect(Alert.alert).toHaveBeenCalledWith(
      'Invalid time', 'Invalid time: overtime must be between 0.5 and 12 hours long.');
  });
});
