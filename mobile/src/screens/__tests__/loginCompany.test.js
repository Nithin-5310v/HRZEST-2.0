// The sign-in page: one box for the email (an employee ID or username still
// works quietly; the server's /api/signin decides admin or employee, like the
// website). The server also finds the company from those details and answers
// which (company_slug); the Company box is hidden unless the person opens it
// or the details fit more than one company. A typed
// company is applied (api/client.js's setCompanySlug) before the call, and
// the session remembers the company (signIn's companySlug).
import React from 'react';
import { Alert } from 'react-native';
import { render, fireEvent, waitFor } from '@testing-library/react-native';

import LoginScreen from '../LoginScreen';
import * as api from '../../api/client';

const mockSignIn = jest.fn();
let mockSlug = '';

jest.mock('react-native-safe-area-context', () => ({
  useSafeAreaInsets: () => ({ top: 0, bottom: 0, left: 0, right: 0 }),
}));
jest.mock('../../store/AuthContext', () => ({ useAuth: () => ({ signIn: mockSignIn, user: null }) }));
jest.mock('../../utils/preferences', () => ({ getLastCompanySlug: jest.fn().mockResolvedValue('') }));
jest.mock('../../api/client', () => ({
  adminLogin: jest.fn(),
  verifyAdminLogin: jest.fn(),
  employeeLogin: jest.fn(),
  signInAccount: jest.fn(),
  requestPasswordReset: jest.fn(),
  setCompanySlug: jest.fn((slug) => { mockSlug = slug; }),
  getCompanySlug: jest.fn(() => mockSlug),
  parseCompanySlug: jest.requireActual('../../api/client').parseCompanySlug,
  // The server's lookup (/api/company/resolve); by default it agrees with the typed slug.
  resolveCompany: jest.fn(async (q) => ({
    data: { ok: true, slug: jest.requireActual('../../api/client').parseCompanySlug(q) },
  })),
}));
// The first render compiles the screen and Expo modules; give a cold run time.
jest.setTimeout(30000);

const COMPANY = "Company name or web address";
const SHOW_COMPANY = 'Sign in to a specific company';
const IDENT = 'you@company.com';
const PASS = 'Your password';

beforeEach(() => {
  jest.clearAllMocks();
  mockSlug = '';
  jest.spyOn(Alert, 'alert').mockImplementation(() => {});
});

async function openCompanyBox(screen) {
  await fireEvent.press(screen.getByText(SHOW_COMPANY));
}

async function signInWith(screen, { company, ident, password = 'password123' }) {
  if (company !== undefined) {
    await openCompanyBox(screen);
    await fireEvent.changeText(screen.getByPlaceholderText(COMPANY), company);
  }
  await fireEvent.changeText(screen.getByPlaceholderText(IDENT), ident);
  await fireEvent.changeText(screen.getByPlaceholderText(PASS), password);
  await fireEvent.press(screen.getAllByText('Sign in').at(-1)); // the button, not the page title
}

it('signs an admin in to the company typed in the Company box', async () => {
  api.signInAccount.mockImplementation(async () => {
    expect(mockSlug).toBe('acme'); // already applied when the request goes out
    return { data: { ok: true, account: 'admin', token: 'tok', username: 'owner@acme.test', role: 'admin' } };
  });
  const screen = await render(<LoginScreen navigation={{ navigate: jest.fn() }} />);
  await signInWith(screen, { company: 'https://203.0.113.10/acme/login', ident: 'owner@acme.test' });

  await waitFor(() => expect(mockSignIn).toHaveBeenCalled());
  expect(api.signInAccount).toHaveBeenCalledWith('owner@acme.test', 'password123');
  expect(mockSignIn).toHaveBeenCalledWith('tok', {
    role: 'admin', adminRole: 'admin', name: 'owner@acme.test', companySlug: 'acme',
  });
});

it('signs an employee in from the same box', async () => {
  api.signInAccount.mockResolvedValue({
    data: { ok: true, account: 'employee', token: 'tok', name: 'Asha', employee_id: 'EMP1', email: 'asha@acme.test' },
  });
  const screen = await render(<LoginScreen navigation={{ navigate: jest.fn() }} />);
  await signInWith(screen, { ident: 'emp1' });

  await waitFor(() => expect(mockSignIn).toHaveBeenCalled());
  expect(api.setCompanySlug).toHaveBeenCalledWith('');
  const [token, user] = mockSignIn.mock.calls[0];
  expect(token).toBe('tok');
  expect(user).toMatchObject({ role: 'employee', employeeId: 'EMP1', name: 'Asha', companySlug: '' });
});

it('asks for the emailed code when the admin account needs one', async () => {
  api.signInAccount.mockResolvedValue({ data: { ok: true, account: 'admin', mfa_required: true, challenge_id: 'ch1' } });
  api.verifyAdminLogin.mockResolvedValue({ data: { ok: true, token: 'tok', username: 'owner', role: 'hr' } });
  const screen = await render(<LoginScreen navigation={{ navigate: jest.fn() }} />);
  await signInWith(screen, { ident: 'owner' });

  await waitFor(() => expect(screen.getByText('VERIFICATION CODE')).toBeTruthy());
  await fireEvent.changeText(screen.getByPlaceholderText('000000'), '123456');
  await fireEvent.press(screen.getByText('Verify and continue'));
  await waitFor(() => expect(mockSignIn).toHaveBeenCalled());
  expect(api.verifyAdminLogin).toHaveBeenCalledWith('ch1', '123456');
  expect(mockSignIn.mock.calls[0][1]).toMatchObject({ role: 'admin', adminRole: 'hr' });
});

it('signs an employee in as an employee after the emailed code', async () => {
  api.signInAccount.mockResolvedValue({ data: { ok: true, account: 'employee', mfa_required: true, challenge_id: 'ch2' } });
  api.verifyAdminLogin.mockResolvedValue({
    data: { ok: true, account: 'employee', token: 'tok', employee_id: 'EMP1', name: 'Asha', email: 'asha@acme.test' },
  });
  const screen = await render(<LoginScreen navigation={{ navigate: jest.fn() }} />);
  await signInWith(screen, { ident: 'emp1' });

  await waitFor(() => expect(screen.getByText('VERIFICATION CODE')).toBeTruthy());
  await fireEvent.changeText(screen.getByPlaceholderText('000000'), '123456');
  await fireEvent.press(screen.getByText('Verify and continue'));
  await waitFor(() => expect(mockSignIn).toHaveBeenCalled());
  expect(api.verifyAdminLogin).toHaveBeenCalledWith('ch2', '123456');
  expect(mockSignIn.mock.calls[0][1]).toMatchObject({
    role: 'employee', employeeId: 'EMP1', name: 'Asha', email: 'asha@acme.test',
  });
});

it('still signs in against a server without /api/signin (admin, then employee)', async () => {
  api.signInAccount.mockRejectedValue({ response: { status: 404, data: { ok: false, msg: 'Page Not Found' } } });
  api.adminLogin.mockRejectedValue({ response: { status: 401, data: { ok: false, msg: 'Invalid credentials' } } });
  api.employeeLogin.mockResolvedValue({ data: { ok: true, token: 'tok', name: 'Asha', employee_id: 'EMP1' } });
  const screen = await render(<LoginScreen navigation={{ navigate: jest.fn() }} />);
  await signInWith(screen, { ident: 'emp1' });

  await waitFor(() => expect(mockSignIn).toHaveBeenCalled());
  expect(api.adminLogin).toHaveBeenCalledWith('emp1', 'password123');
  expect(api.employeeLogin).toHaveBeenCalledWith('EMP1', 'password123');
  expect(mockSignIn.mock.calls[0][1]).toMatchObject({ role: 'employee', employeeId: 'EMP1' });
});

it('signs in to the company the server finds for a typed company name', async () => {
  api.resolveCompany.mockResolvedValueOnce({ data: { ok: true, slug: 'acme-foods' } });
  api.signInAccount.mockImplementation(async () => {
    expect(mockSlug).toBe('acme-foods');
    return { data: { ok: true, account: 'admin', token: 'tok', username: 'owner@acme.test', role: 'admin' } };
  });
  const screen = await render(<LoginScreen navigation={{ navigate: jest.fn() }} />);
  await signInWith(screen, { company: 'Acme Foods', ident: 'owner@acme.test' });

  await waitFor(() => expect(mockSignIn).toHaveBeenCalled());
  expect(api.resolveCompany).toHaveBeenCalledWith('Acme Foods');
  expect(mockSignIn.mock.calls[0][1].companySlug).toBe('acme-foods');
});

it('says the company is not found -- and sends no password -- for an unknown company', async () => {
  api.resolveCompany.mockRejectedValueOnce({
    response: { status: 404, data: { ok: false, msg: 'No such company.' } },
  });
  const screen = await render(<LoginScreen navigation={{ navigate: jest.fn() }} />);
  await signInWith(screen, { company: 'no-such-co', ident: 'owner@acme.test' });

  await waitFor(() => expect(Alert.alert).toHaveBeenCalledWith('Company Not Found', 'No such company.'));
  expect(api.signInAccount).not.toHaveBeenCalled();
});

it('tells a wrong password apart from a network ban', async () => {
  api.signInAccount.mockRejectedValueOnce({ response: { status: 401, data: { ok: false, msg: 'Invalid credentials' } } });
  const screen = await render(<LoginScreen navigation={{ navigate: jest.fn() }} />);
  await signInWith(screen, { company: 'acme', ident: 'owner@acme.test', password: 'wrong-pass' });
  await waitFor(() => expect(Alert.alert).toHaveBeenCalled());
  expect(Alert.alert.mock.calls[0][1]).toMatch(/Wrong email, username, employee ID or password/);

  api.signInAccount.mockRejectedValueOnce({ response: { status: 403, data: { ok: false, msg: 'Access denied.' } } });
  await fireEvent.press(screen.getAllByText('Sign in').at(-1)); // the button, not the page title
  await waitFor(() => expect(Alert.alert).toHaveBeenCalledTimes(2));
  expect(Alert.alert.mock.calls[1][1]).toMatch(/paused sign-ins from this network/);
});

it('shows the server message when an admin reset the password', async () => {
  const msg = 'Your password was reset by your administrator. Sign in on the web portal to set a new password.';
  api.signInAccount.mockRejectedValueOnce({
    response: { status: 403, data: { ok: false, password_change_required: true, msg } },
  });
  const screen = await render(<LoginScreen navigation={{ navigate: jest.fn() }} />);
  await signInWith(screen, { ident: 'EMP1' });
  await waitFor(() => expect(Alert.alert).toHaveBeenCalled());
  expect(Alert.alert.mock.calls[0][1]).toBe(msg);
});

it('tells a leaver their access ended after the last working day', async () => {
  const msg = 'Your access ended after your last working day (31 Oct 2026). Your records are kept.';
  api.signInAccount.mockRejectedValueOnce({
    response: { status: 403, data: { ok: false, access_ended: true, msg } },
  });
  const screen = await render(<LoginScreen navigation={{ navigate: jest.fn() }} />);
  await signInWith(screen, { ident: 'EMP1' });
  await waitFor(() => expect(Alert.alert).toHaveBeenCalled());
  expect(Alert.alert.mock.calls[0]).toEqual(['Access Ended', msg]);
  expect(mockSignIn).not.toHaveBeenCalled();
});
describe('Forgot password', () => {
  // Emails a reset link to the address in the box; the server searches every
  // company, so no company is asked for, and it says when the email is unknown.
  async function forgot(ident) {
    const screen = await render(<LoginScreen navigation={{ navigate: jest.fn() }} />);
    if (ident !== undefined) await fireEvent.changeText(screen.getByPlaceholderText(IDENT), ident);
    await fireEvent.press(screen.getByText('Forgot password?'));
    return screen;
  }

  it('sends the reset email and says so, without asking for a company', async () => {
    api.requestPasswordReset.mockResolvedValueOnce({ data: { ok: true, msg: 'A password reset link has been sent to a@acme.test.' } });
    const screen = await forgot(' a@acme.test ');
    await waitFor(() => expect(Alert.alert).toHaveBeenCalledWith(
      'Reset email sent', 'A password reset link has been sent to a@acme.test.'));
    expect(api.requestPasswordReset).toHaveBeenCalledWith('a@acme.test');
    expect(screen.queryByPlaceholderText(COMPANY)).toBeNull();
  });

  it("says when no account has that email", async () => {
    api.requestPasswordReset.mockRejectedValueOnce({
      response: { status: 404, data: { ok: false, msg: 'No account found with this email address.' } },
    });
    await forgot('ghost@acme.test');
    await waitFor(() => expect(Alert.alert).toHaveBeenCalledWith(
      'Email not found', 'No account found with this email address.'));
  });

  it('asks for the email first when the box is empty or not an email', async () => {
    await forgot();
    await waitFor(() => expect(Alert.alert).toHaveBeenCalledWith('Forgot password', expect.stringMatching(/email/i)));
    await forgot('EMP-1001');
    expect(Alert.alert).toHaveBeenLastCalledWith('Forgot password', expect.stringMatching(/email/i));
    expect(api.requestPasswordReset).not.toHaveBeenCalled();
  });
});

describe('No company box', () => {
  it('is hidden at first', async () => {
    const screen = await render(<LoginScreen navigation={{ navigate: jest.fn() }} />);
    expect(screen.queryByPlaceholderText(COMPANY)).toBeNull();
    expect(screen.getByText(SHOW_COMPANY)).toBeTruthy();
  });

  it('signs in to the company the server found from the details', async () => {
    api.signInAccount.mockImplementation(async () => {
      expect(mockSlug).toBe(''); // no company sent: the server finds it
      return { data: { ok: true, account: 'employee', token: 'tok', name: 'Asha', employee_id: 'EMP1',
                       company_slug: 'acme-foods' } };
    });
    const screen = await render(<LoginScreen navigation={{ navigate: jest.fn() }} />);
    await signInWith(screen, { ident: 'emp1' });
    await waitFor(() => expect(mockSignIn).toHaveBeenCalled());
    expect(mockSignIn.mock.calls[0][1]).toMatchObject({ role: 'employee', companySlug: 'acme-foods' });
  });

  it('sends the emailed-code step to the company the server found', async () => {
    api.signInAccount.mockResolvedValue({
      data: { ok: true, account: 'admin', mfa_required: true, challenge_id: 'ch1', company_slug: 'acme' },
    });
    api.verifyAdminLogin.mockImplementation(async () => {
      expect(mockSlug).toBe('acme');
      return { data: { ok: true, token: 'tok', username: 'owner', role: 'admin' } };
    });
    const screen = await render(<LoginScreen navigation={{ navigate: jest.fn() }} />);
    await signInWith(screen, { ident: 'owner' });
    await waitFor(() => expect(screen.getByText('VERIFICATION CODE')).toBeTruthy());
    await fireEvent.changeText(screen.getByPlaceholderText('000000'), '123456');
    await fireEvent.press(screen.getByText('Verify and continue'));
    await waitFor(() => expect(mockSignIn).toHaveBeenCalled());
    expect(mockSignIn.mock.calls[0][1]).toMatchObject({ companySlug: 'acme' });
  });

  it('asks which company when the details fit more than one', async () => {
    api.signInAccount.mockRejectedValueOnce({
      response: { status: 409, data: { ok: false, company_required: true, msg: 'This account is in more than one company.' } },
    });
    const screen = await render(<LoginScreen navigation={{ navigate: jest.fn() }} />);
    await signInWith(screen, { ident: 'EMP1' });
    await waitFor(() => expect(Alert.alert).toHaveBeenCalledWith('Which company?', 'This account is in more than one company.'));
    expect(screen.getByPlaceholderText(COMPANY)).toBeTruthy();
    expect(mockSignIn).not.toHaveBeenCalled();
  });
});
