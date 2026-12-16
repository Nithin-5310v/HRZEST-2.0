// The employee's Bank Details screen: a change of the salary account needs
// the current password (security review 2026-12-15), so the edit form sends
// it as current_password, shows the server's reason when it is refused, and
// never keeps it once the form closes.
import React from 'react';
import { Alert } from 'react-native';
import { render, fireEvent, waitFor } from '@testing-library/react-native';

import BankDetailsScreen from '../BankDetailsScreen';
import * as api from '../../../api/client';

jest.mock('../../../store/ThemeContext', () => ({
  useTheme: () => ({ colors: new Proxy({}, { get: () => '#2563EB' }) }),
}));
jest.mock('../../../store/AuthContext', () => ({ useAuth: () => ({ user: { name: 'Asha Rao' } }) }));
jest.mock('../../../components/profile/ProfileHeader', () => () => null);
jest.mock('../../../api/client', () => ({
  fetchEmployeeProfile: jest.fn(),
  updateMyBankDetails: jest.fn(),
}));
jest.setTimeout(30000);

const PROFILE = {
  name: 'Asha Rao', bank_name: 'Old Bank', bank_account: '111122223333', bank_ifsc: 'SBIN0000001',
  pan_number: 'ABCDE1234F', aadhar_number: '123412341234', uan_number: '100200300400',
};
const REFUSAL = 'Enter your current password to change bank details. If your app has no password field, update the app.';

beforeEach(() => {
  jest.clearAllMocks();
  jest.spyOn(Alert, 'alert').mockImplementation(() => {});
});

const openForm = async (profile = PROFILE) => {
  api.fetchEmployeeProfile.mockResolvedValue({ data: { ok: true, profile } });
  const screen = await render(<BankDetailsScreen />);
  await waitFor(() => expect(screen.getByLabelText('Edit')).toBeTruthy());
  await fireEvent.press(screen.getByLabelText('Edit'));
  return screen;
};

describe('BankDetailsScreen', () => {
  it('sends the current password with a bank change and clears it after saving', async () => {
    api.updateMyBankDetails.mockResolvedValue({ data: { ok: true, msg: 'Bank details updated.' } });
    const screen = await openForm();
    await fireEvent.changeText(screen.getByDisplayValue('111122223333'), '999988887777');
    const password = screen.getByLabelText('Current password');
    expect(password.props.secureTextEntry).toBe(true);
    await fireEvent.changeText(password, 'Wobble@Lantern-9');
    await fireEvent.press(screen.getByText('Save Bank Details'));

    await waitFor(() => expect(Alert.alert).toHaveBeenCalledWith('Saved', 'Bank and identity details updated.'));
    expect(api.updateMyBankDetails).toHaveBeenCalledWith({
      aadhar_number: '123412341234', pan_number: 'ABCDE1234F', bank_name: 'Old Bank',
      bank_account: '999988887777', bank_ifsc: 'SBIN0000001', uan_number: '100200300400',
      current_password: 'Wobble@Lantern-9',
    });

    await fireEvent.press(screen.getByLabelText('Edit'));
    expect(screen.getByLabelText('Current password').props.value).toBe('');
  });

  it("shows the server's reason when the change is refused", async () => {
    api.updateMyBankDetails.mockRejectedValue({ response: { status: 403, data: { ok: false, msg: REFUSAL } } });
    const screen = await openForm();
    await fireEvent.changeText(screen.getByDisplayValue('111122223333'), '999988887777');
    await fireEvent.press(screen.getByText('Save Bank Details'));

    await waitFor(() => expect(Alert.alert).toHaveBeenCalledWith('Save Failed', REFUSAL));
    expect(api.updateMyBankDetails.mock.calls[0][0].current_password).toBe('');
    expect(screen.getByText('Save Bank Details')).toBeTruthy();   // the form stays open
  });

  it('does not save the "Not Provided" placeholder as a value', async () => {
    api.updateMyBankDetails.mockResolvedValue({ data: { ok: true } });
    const screen = await openForm({ name: 'Asha Rao', aadhar_number: '123412341234' });
    await fireEvent.press(screen.getByText('Save Bank Details'));

    await waitFor(() => expect(api.updateMyBankDetails).toHaveBeenCalled());
    expect(api.updateMyBankDetails.mock.calls[0][0]).toMatchObject({
      bank_name: '', bank_account: '', bank_ifsc: '', pan_number: '', aadhar_number: '123412341234',
    });
  });
});
