import axios from 'axios';
import { Alert } from 'react-native';
import { API_BASE_URL } from '../config';
import { secureGetItem, secureSetItem } from '../utils/secureStorage';
import { normalizeApiError } from './errors';
import { EDITABLE_KEYS } from '../utils/employeeForm';

const client = axios.create({ baseURL: API_BASE_URL, timeout: 10000 });

// ── Company ──────────────────────────────────────────────────────────
// The server tells companies apart by the first segment of the URL path,
// as on the website (www.hrzest.com/<company>/...; utils/tenant_routing.py)
// -- a request without one runs as the server's default company. The app
// keeps the company's URL slug -- from sign-up, or the login screen's
// Company URL -- and sends every API call under it. Sign-up calls belong to
// no company yet, so they never get one.
let companySlug = '';
// /api/forgot_password searches every company for the email, so a company
// remembered from an earlier sign-in must not narrow it.
const COMPANYLESS_PATHS = ['/api/create_org', '/api/company/resolve', '/api/forgot_password'];

export const setCompanySlug = (slug) => {
  companySlug = slug || '';
};

export const getCompanySlug = () => companySlug;

export const withCompany = (url) => {
  if (!companySlug || typeof url !== 'string' || !url.startsWith('/')) return url;
  if (COMPANYLESS_PATHS.some((path) => url.startsWith(path))) return url;
  if (url.startsWith(`/${companySlug}/`)) return url;
  return `/${companySlug}${url}`;
};

// What someone types as their company's address -- "acme",
// "203.0.113.10/acme" or the full "https://203.0.113.10/acme/login" --
// as the slug ("acme"). '' for nothing usable, i.e. the default company.
export const parseCompanySlug = (input) => {
  const parts = String(input || '').trim().toLowerCase().replace(/^https?:\/\//, '').split('/').filter(Boolean);
  if (parts.length && /[.:]/.test(parts[0])) parts.shift(); // the server's host (name, IP, or with :port)
  return (parts[0] || '').replace(/[^a-z0-9-]/g, '');
};

// ── Device token ─────────────────────────────────────────────────────
// The server gives each app install a signed device id (X-HZ-Device; the
// server's utils/device_id.py) and the app sends it back on every call. When
// one person on a shared office Wi-Fi is blocked, only their device is: the
// others on the same network address keep working. It is not a credential and
// survives sign-out on purpose (it identifies the phone, not the person).
const DEVICE_TOKEN_KEY = 'hrz_device_token';
const DEVICE_HEADER = 'X-HZ-Device';
const DEVICE_TOKEN_RE = /^1\.[0-9a-f]{32}\.\d{1,12}\.[01]\.[0-9a-f]{32}$/;
let deviceToken = null;
let deviceTokenLoaded = false;

const loadDeviceToken = async () => {
  if (!deviceTokenLoaded) {
    deviceTokenLoaded = true;
    try {
      const stored = await secureGetItem(DEVICE_TOKEN_KEY);
      deviceToken = DEVICE_TOKEN_RE.test(stored || '') ? stored : null;
    } catch (_) {
      deviceToken = null;
    }
  }
  return deviceToken;
};

// Keep the token a response hands out (a new install, or one the server just
// marked signed in).
export const rememberDeviceToken = (response) => {
  const value = response?.headers?.[DEVICE_HEADER.toLowerCase()];
  if (typeof value === 'string' && DEVICE_TOKEN_RE.test(value) && value !== deviceToken) {
    deviceToken = value;
    deviceTokenLoaded = true;
    try {
      Promise.resolve(secureSetItem(DEVICE_TOKEN_KEY, value)).catch(() => {});
    } catch (_) {
      // storage unavailable: the token is still sent for this run of the app
    }
  }
  return response;
};

client.interceptors.request.use(async (config) => {
  config.url = withCompany(config.url);
  // A release build whose API URL is not https (EXPO_PUBLIC_API_BASE_URL
  // missing -> config.js falls back to a plain-http dev host) would send the
  // Bearer token in clear text. Refuse to make the request at all rather than
  // leak it; development builds (__DEV__) are unaffected.
  if (!__DEV__ && !/^https:\/\//i.test(String(config.baseURL || API_BASE_URL))) {
    throw new Error('Refusing to call an insecure (non-https) API URL in a release build');
  }
  const token = await secureGetItem('token');
  if (token) config.headers.Authorization = `Bearer ${token}`;
  const device = await loadDeviceToken();
  if (device) config.headers[DEVICE_HEADER] = device;
  return config;
});

// AuthContext registers a handler here so a genuinely dead session (the
// Bearer token expired/was revoked) clears storage and bounces the user
// back to login instead of leaving them stuck.
//
// Deliberately NOT wired to every 401 in the app: several endpoints 401 for
// reasons that have nothing to do with the session being dead -- wrong
// token type for that route, a feature endpoint that still expects a
// session cookie, etc. Auto-logging out on any of those would silently
// kill a perfectly valid session over an unrelated background call, which
// is exactly why we don't do that here. Instead, only 401s from the calls
// that establish "is my session even alive" (the dashboards' own initial
// load) are treated as fatal.
const SESSION_CRITICAL_PATHS = ['/api/dashboard', '/api/employee/portal'];

let unauthorizedHandler = null;
export const setUnauthorizedHandler = (handler) => {
  unauthorizedHandler = handler;
};

// A company whose plan has run out (402 billing_locked -- the server's
// utils/auth.py billing lock): its admins and HR can't use the admin
// screens until it's paid; employees aren't affected. Every admin screen's
// calls fail at once, so say why just once a minute, not per call.
const BILLING_ALERT_EVERY_MS = 60000;
let lastBillingAlertAt = 0;
export const explainBillingLock = (data, now = Date.now()) => {
  if (now - lastBillingAlertAt < BILLING_ALERT_EVERY_MS) return false;
  lastBillingAlertAt = now;
  Alert.alert(
    'Plan expired',
    `${data?.msg || "Your company's HRzest plan has expired."}

An admin can renew it at hrzest.com (sign in, then pay the outstanding bill).`,
  );
  return true;
};

client.interceptors.response.use(
  (response) => rememberDeviceToken(response),
  async (error) => {
    if (error?.response) rememberDeviceToken(error.response);
    // Every failure gets a readable reason (api/errors.js): an HTML error
    // page or empty body becomes { ok: false, msg: "Server unreachable: ..." },
    // a dropped connection "Network error: ...".
    normalizeApiError(error);
    const status = error?.response?.status;
    if (status === 402 && error?.response?.data?.billing_locked) {
      explainBillingLock(error.response.data);
    }
    if (status === 401) {
      const url = error?.config?.url || '';
      const isSessionCritical = SESSION_CRITICAL_PATHS.some((p) => url.includes(p));
      if (isSessionCritical && unauthorizedHandler) {
        unauthorizedHandler();
      }
    }
    return Promise.reject(error);
  }
);

// ── Admin API ──────────────────────────────────────────────────────
// Step 1: password. When the server requires login MFA this returns
// { ok, mfa_required: true, challenge_id } instead of a token, and the
// one-time code is emailed to the account.
// The company someone typed on the sign-in screen -- its URL or its name --
// as { ok, slug }; 404 { ok: false, msg } when there's no such company.
export const resolveCompany = (q) => client.get('/api/company/resolve', { params: { q } });

// The one sign-in box (blueprints/core.py's /api/signin): the server decides
// admin or employee, like the website's /login. Answers like adminLogin or
// employeeLogin, plus account: 'admin' | 'employee'.
export const signInAccount = (identifier, password) =>
  client.post('/api/signin', { identifier, password });

// "Forgot password?" (blueprints/auth.py's /api/forgot_password): emails a
// reset link to the account with this email. 200 { ok, msg } when sent;
// 404 when no account has this email.
export const requestPasswordReset = (email) =>
  client.post('/api/forgot_password', { email });

export const adminLogin = (username, password) =>
  client.post('/api/login', { username, password });

// Step 2: exchange the challenge_id + emailed code for the Bearer token --
// admin and employee sign-ins alike; the answer says which ("account").
export const verifyAdminLogin = (challenge_id, otp_code) =>
  client.post('/api/login/verify', { challenge_id, otp_code });

// With the device's push token, the server also stops this account's
// notifications to this device.
export const adminLogout = (expoPushToken) => (expoPushToken
  ? client.post('/api/logout', { expo_push_token: expoPushToken })
  : client.post('/api/logout'));

export const fetchDashboard = () => client.get('/api/dashboard');

// The whole staff list. The server pages it (it used to send only the
// first 50, so bigger companies saw part of their staff and search missed
// the rest); this asks for 500 a page and follows the pages to the end.
// Answers like a single response: { data: { ok, total, employees } }.
const EMPLOYEES_PAGE = 500;
export const fetchEmployees = async () => {
  const first = await client.get('/api/employees', { params: { page: 1, per_page: EMPLOYEES_PAGE } });
  const data = first?.data || {};
  if (!data.ok) return first;
  const employees = [...(data.employees || [])];
  const total = Number(data.total) || employees.length;
  const pageSize = Number(data.per_page) || EMPLOYEES_PAGE;
  for (let page = 2; employees.length < total && page <= Math.ceil(total / pageSize); page += 1) {
    const next = await client.get('/api/employees', { params: { page, per_page: EMPLOYEES_PAGE } });
    const more = next?.data?.employees || [];
    if (!more.length) break;
    employees.push(...more);
  }
  return { ...first, data: { ...data, employees, total } };
};

// ── Admin: Mark Attendance ──────────────────────────────────────────
export const fetchAttendanceEmployees = (date) =>
  client.get('/api/bulk_mark_attendance', { params: { date } });

export const markAttendance = (date, records) =>
  client.post('/api/bulk_mark_attendance', { date, records });

export const fetchHolidays = () => client.get('/api/holidays');

export const addHoliday = (date, name) => client.post('/api/holidays', { date, name });

export const deleteHoliday = (holidayId) => client.delete(`/api/holidays/${holidayId}`);

// Daily rate per employee (as the website's Settings -> Salary).
export const updateSalaryConfig = (employeeId, salaryPerDay) =>
  client.post('/api/salary_config', { employee_id: employeeId, salary_per_day: salaryPerDay });

export const fetchShifts = () => client.get('/api/shifts');
export const deleteShift = (shiftId) => client.delete(`/api/shifts/${shiftId}`);
// shiftId null = back to the company's default shift.
export const assignShift = (empId, shiftId) =>
  client.post('/api/shifts/assign', { emp_id: empId, shift_id: shiftId });

export const createShift = (name, start_time, half_time, end_time) =>
  client.post('/api/shifts', { name, start_time, half_time, end_time });

export const fetchMonthlyReport = (year, month) =>
  client.get('/api/monthly_report', { params: { year, month } });

// The website's monthly attendance Excel (base64 for the share sheet).
export const fetchMonthlyReportExport = (year, month) =>
  client.get('/api/attendance/monthly_report_export', { params: { year, month }, timeout: 30000 });

export const fetchSalaryReport = (year, month) =>
  client.get('/api/salary_report', { params: { year, month } });

export const fetchLeaveRequests = () => client.get('/api/leave_requests');

export const leaveAction = (lid, action) =>
  client.post(`/api/leave_requests/${lid}/action`, { action });

// The website's bulk approve / reject: { action: 'approve'|'reject', ids }.
// Answers { done, skipped } -- requests outside your team, your own, or
// already decided are skipped.
export const bulkLeaveAction = (action, ids) =>
  client.post('/api/leave_requests/bulk_action', { action, ids });

// The website's Leave Balance page: every active leave type and each
// employee's total / used / remaining for a year (your team only).
export const fetchLeaveBalances = (year) =>
  client.get('/api/leave_balances', { params: { year } });

// Set one employee's yearly total for one leave type (Leaves edit access).
export const setLeaveBalance = (employeeId, leaveTypeId, totalDays, year) =>
  client.post('/api/leave_balances', {
    employee_id: employeeId, leave_type_id: leaveTypeId, total_days: totalDays, year,
  });

export const fetchResignations = () => client.get('/api/resignation_requests');

export const resignationAction = (rid, action) =>
  client.post(`/api/resignation_requests/${rid}/action`, { action });

export const fetchOvertime = () => client.get('/api/overtime');

export const overtimeAction = (oid, action, notes = '') =>
  client.post(`/api/overtime/${oid}/action`, { action, notes });

export const fetchCompOff = () => client.get('/api/compoff');

export const fetchPerformance = () => client.get('/api/performance');

export const fetchOnboarding = () => client.get('/api/onboarding');

export const fetchDepartments = () => client.get('/api/departments');

// ── Employee API ───────────────────────────────────────────────────
export const employeeLogin = (employee_id, password) =>
  client.post('/api/employee/login', { employee_id, password });

export const changePassword = (current_password, new_password) =>
  client.post('/api/employee/change-password', { current_password, new_password });

// ── Company Signup ─────────────────────────────────────────────────
// One step, like the website: the company name and the admin's account,
// then the emailed code -- which creates the company and answers with a
// Bearer token for it and its URL slug (step "done").
export const startCompanySignup = (payload) => client.post('/api/create_org', payload);

export const verifyCompanySignupOtp = (application_id, access_token, otp_code) =>
  client.post('/api/create_org/verify_otp', { application_id, access_token, otp_code });

export const resendCompanySignupOtp = (application_id, access_token) =>
  client.post('/api/create_org/resend_otp', { application_id, access_token });

// ── Registration checklist (finished from the dashboard) ───────────
// { steps: [{ key: 'company'|'documents'|'payment', status }] } -- empty
// once nothing is left. Payment is done on the website (SeatsBilling).
export const getRegistrationChecklist = () => client.get('/api/admin/registration');

// GSTIN, plus the optional logo (multipart).
export const saveCompanyDetails = (formData) =>
  client.post('/api/admin/registration/company', formData, { headers: { 'Content-Type': 'multipart/form-data' }, timeout: 30000 });

export const uploadRegistrationDocuments = (formData) =>
  client.post('/api/admin/registration/documents', formData, { headers: { 'Content-Type': 'multipart/form-data' }, timeout: 30000 });

// ── Organization (Admin > More > Organization) ─────────────────────────
// The company's details as on the website's Organization page: name,
// tagline, phone, email, website, address. A logo goes as multipart.
export const fetchOrganization = () => client.get('/api/admin/organization');

export const saveOrganization = (fields) => client.post('/api/admin/organization', fields);

export const uploadOrganizationLogo = (formData) =>
  client.post('/api/admin/organization', formData, { headers: { 'Content-Type': 'multipart/form-data' }, timeout: 30000 });

// The company's own terms and policies. Admin and HR tokens manage them;
// employees read the published ones.
export const fetchAdminPolicies = () => client.get('/api/admin/policies');

export const addPolicy = (policy) => client.post('/api/admin/policies', policy);

export const updatePolicy = (policyId, policy) => client.post(`/api/admin/policies/${policyId}`, policy);

export const setPolicyPublished = (policyId, published) =>
  client.post(`/api/admin/policies/${policyId}/${published ? 'publish' : 'unpublish'}`);

export const deletePolicy = (policyId) => client.delete(`/api/admin/policies/${policyId}`);

export const fetchCompanyPolicies = () => client.get('/api/employee/company_policies');

// An HR account's own employee record, like the website's "My Profile"
// switch: an employee token for the same person (the HR token is kept to
// switch back).
export const fetchMyEmployeeSession = () => client.post('/api/hr/my_employee_session');

// The owner admin's own employee profile, if made: { linked_employee_id, name }
// (both null otherwise). Its admin token then works on the employee check-in
// and attendance endpoints, which is all the Me tab needs.
export const fetchAdminMe = () => client.get('/api/admin/me');
// The website's search bar for the app (employees, tickets, leave; by role).
export const searchAdmin = (q) => client.get('/api/app/search', { params: { q } });

// The signed-in employee's OWN photo (Profile screen).
export const uploadEmployeePhoto = (formData) =>
  client.post('/api/employee/photo', formData, { headers: { 'Content-Type': 'multipart/form-data' }, timeout: 30000 });

// An admin setting another employee's photo (Staff screen). Not the route
// above: that one always changes the token's own record.
export const uploadPhotoForEmployee = (empId, formData) =>
  client.post(`/api/employees/${encodeURIComponent(empId)}/photo`, formData,
    { headers: { 'Content-Type': 'multipart/form-data' }, timeout: 30000 });

export const getAuthConfig = () =>
  client.get('/api/employee/auth-config');

export const getMobileBiometricNonce = () =>
  client.post('/api/employee/mobile-biometric-nonce');

export const attestMobileBiometric = (nonce) =>
  client.post('/api/employee/mobile-biometric-attest', { nonce });

export const attendanceCheckin = (formData) =>
  client.post('/api/employee/qr-face-checkin', formData, { headers: { 'Content-Type': 'multipart/form-data' }, timeout: 30000 });

export const getPhotoUrl = (empId) => `${API_BASE_URL}${withCompany(`/dataset/${empId}.jpg`)}`;

export const employeeLogout = (expoPushToken) => (expoPushToken
  ? client.post('/api/employee/logout', { expo_push_token: expoPushToken })
  : client.post('/api/employee/logout'));

export const fetchEmployeePortal = () => client.get('/api/employee/portal');

// The website portal's own figures (blueprints/employee_portal/portal.py
// api_employee_portal_summary): month stats + calendar, leave balances by
// type, comp-off, overtime, incentives, documents, upcoming holidays.
export const fetchEmployeePortalSummary = (year, month) =>
  client.get('/api/employee/portal_summary', { params: year && month ? { year, month } : {} });

// Single-use liveness challenge for a face check-in (server picks the action).
export const getAttendanceChallenge = (employeeId) =>
  client.post('/api/attendance/challenge', { employee_id: employeeId });

export const syncOfflinePunches = (punches, device_id = null) =>
  client.post('/api/employee/sync_punches', { punches, device_id });

// payload: utils/leaveForm.js buildLeavePayload() -- leave_date_start/_end,
// leave_type_id, is_half_day + half_day_session, reason (the website's form).
export const submitLeaveRequest = (payload) =>
  client.post('/api/employee/leave_request', payload);

export const submitResignation = (last_working_day, reason) =>
  client.post('/api/employee/resign', { last_working_day, reason });

export const fetchEmployeeTickets = () => client.get('/api/employee/tickets');

export const raiseTicket = (category, subject, description, priority) =>
  client.post('/api/employee/raise_ticket', { category, subject, description, priority });

// ── Admin: Tickets ─────────────────────────────────────────────────
export const fetchAllTickets = () => client.get('/api/tickets');

export const ticketAction = (tid, status, admin_response) =>
  client.post(`/api/tickets/${tid}/action`, { status, admin_response });

export const fetchEmployeeSalary = (year, month) =>
  client.get('/api/employee/salary', { params: { year, month } });

export const fetchEmployeeAttendance = (year, month) =>
  client.get('/api/employee/attendance', { params: { year, month } });

export const fetchEmployeeLeaves = () => client.get('/api/employee/leaves');

export const cancelLeaveRequest = (lid) =>
  client.post(`/api/employee/cancel_leave/${lid}`);

// start / end: the overtime's From-To time ("18:30", "20:30"). It goes to the
// employee's assigned HR; once approved they can check in again for it, and
// the time worked inside it is paid (utils/overtime_requests.py).
export const requestOvertime = (date, start, end, reason) =>
  client.post('/api/employee/request_overtime', { date, start, end, reason });

export const fetchMyOvertime = () => client.get('/api/employee/my_overtime');
// Comp-off balance, rules and comp-off leave, as the website's comp-off page.
export const fetchEmployeeCompOff = () => client.get('/api/employee/compoff');

// Both return { ok, image_base64 } rather than a raw image stream -- same
// reason as fetchSalaryReportExport above (axios in React Native has no
// reliable blob/arraybuffer download path). Employee gets their own card
// only; the admin/HR variant is HR-scoped server-side to that HR's
// assigned employees (blueprints/employees.py's api_employee_id_card()).
export const fetchMyIdCard = () => client.get('/api/employee/my_id_card');

export const fetchEmployeeIdCard = (empId) => client.get(`/api/employees/${empId}/id_card`);

export const fetchEmployeeHolidays = () => client.get('/api/employee/holidays');

export const fetchEmployeeProfile = () => client.get('/api/employee/profile');

export const updateMyProfile = (fields) => client.post('/api/employee/profile', fields);

// Bank and ID details. A change of bank name, account number or IFSC needs
// fields.current_password, the signed-in login's password: without it (or
// with a wrong one) the server saves nothing and answers 403 { ok: false, msg }.
export const updateMyBankDetails = (fields) => client.post('/api/employee/bank_details', fields);

export const updateNotificationPreferences = (emailAlertsEnabled) =>
  client.post('/api/employee/notification_preferences', { email_alerts_enabled: emailAlertsEnabled });

export const fetchMyExperience = () => client.get('/api/employee/experience');

export const addMyExperience = (entry) => client.post('/api/employee/experience', entry);

export const deleteMyExperience = (entryId) => client.delete(`/api/employee/experience/${entryId}`);

export const fetchMyEducation = () => client.get('/api/employee/education');

export const addMyEducation = (entry) => client.post('/api/employee/education', entry);

export const deleteMyEducation = (entryId) => client.delete(`/api/employee/education/${entryId}`);

export const fetchMyOnboarding = (obId) =>
  client.get('/api/employee/onboarding', { params: obId ? { ob_id: obId } : {} });

export const completeMyOnboardingTask = (taskId, obId, employeeNote = '') => {
  const form = new FormData();
  form.append('ob_id', obId);
  form.append('employee_note', employeeNote);
  return client.post(`/api/employee/onboarding/task/${taskId}/done`, form, {
    headers: { 'Content-Type': 'multipart/form-data' },
  });
};

export const fetchMyPerformance = () => client.get('/api/employee/performance');

export const submitMyPerformanceComment = (reviewId, comment) =>
  client.post('/api/employee/performance/comment', { review_id: reviewId, comment });

// ── Notifications ──────────────────────────────────────────────────
export const fetchNotifications = () => client.get('/api/notifications');
export const markNotificationsRead = () => client.post('/api/notifications/mark_read');
export const fetchEmployeeNotifications = () => client.get('/api/employee/notifications');
export const markEmployeeNotificationsRead = () => client.post('/api/employee/notifications/mark_read');
export const clearNotifications = () => client.post('/api/notifications/clear');
export const clearEmployeeNotifications = () => client.post('/api/employee/notifications/clear');

// ── Admin: Staff & Settings & AI ──────────────────────────────────
// The website's Add Employee: the basics, plus `extra` -- the rest of the
// form in the server's names (utils/employeeForm.addExtras). A blank
// password gets a random one, sent back once as initial_password.
export const addEmployee = (employeeData) =>
  client.post('/api/employee/signup', {
    employee_id: (employeeData.employee_id || employeeData.emp_id || '').toUpperCase(),
    name: employeeData.name,
    password: employeeData.password,
    email: employeeData.email || '',
    role: employeeData.role || 'Employee',
    department: employeeData.department || '',
    phone: employeeData.phone || '',
    date_of_joining: employeeData.date_of_joining || '',
    ...(employeeData.extra || {}),
  });

// The website's employee profile: details (ID and bank numbers masked below
// the owner), this month's attendance, leave, tickets, shift and HR.
export const fetchEmployeeDetail = (empId) => client.get(`/api/employees/${encodeURIComponent(empId)}`);

// The Add / Edit form's pickers: departments, shifts, managers, HRs, and
// whether salary can be set.
export const fetchEmployeeFormOptions = () => client.get('/api/employees/form_options');
// forgotPassword, resetPassword, addHoliday, deleteHoliday stay removed --
// their routes (/api/forgot-password, /api/reset-password,
// /api/holidays/add, /api/holidays/<id>/delete) don't exist anywhere in
// the backend, Bearer or session-based, and none had a mobile caller left
// after removing the broken UI that used them.
//
// editEmployee/deleteEmployee DO have real Bearer-token backends --
// blueprints/employees.py's api_edit_employee (PUT) and
// api_delete_employee (DELETE), both at /api/employees/<emp_id> (RESTful
// method dispatch on one path, not a /edit or /delete suffix, which is
// why an earlier pass here concluded they didn't exist).
// Only the website's edit-form fields are sent (EDITABLE_KEYS), and only
// those on the object: the server changes just the fields it gets.
export const editEmployee = (empId, employeeData) => {
  const body = {};
  EDITABLE_KEYS.forEach((k) => {
    if (employeeData && employeeData[k] !== undefined) body[k] = employeeData[k];
  });
  return client.put(`/api/employees/${empId}`, body);
};

export const deleteEmployee = (empId) => client.delete(`/api/employees/${empId}`);

// Real manager_id-based reporting hierarchy -- Bearer twin of
// blueprints/admin_views.py's session-only /api/org_chart_data.
export const fetchOrgChart = () => client.get('/api/org_chart');

// Bearer twin of blueprints/email_blast.py's api_email_blast -- targetType
// is 'all' | 'department' | 'individual', targetValue is the department
// name or employee_id (ignored for 'all').
export const sendEmailBlast = (targetType, targetValue, subject, body) =>
  client.post('/api/admin/email-blast', { target_type: targetType, target_value: targetValue, subject, body });
export const fetchAiHelpdeskResponse = (query) => client.post('/api/ai/hr-helpdesk', { query });

// compoffAction/api_compoff_action removed together -- the backend route
// referenced a compoff_balances (plural) table that is never created
// anywhere in this codebase's schema, so it silently 500'd/no-op'd on
// every call, and there is no real "approve a comp-off request" concept
// to wire up anyway (comp-off is credited automatically from approved
// overtime -- see blueprints/leave.py's overtime_action()). See
// api_compoff()'s docstring for the read-side fix.

// ── Additional Parity APIs ──────────────────────────────────────────
export const sendPayslipEmail = (empId, year, month) =>
  client.post('/api/send_salary_email', { emp_id: empId, year, month });

export const fetchPayrollStatus = (year, month) =>
  client.get('/api/payroll/status', { params: { year, month } });

export const lockPayroll = (year, month) => client.post('/api/payroll/lock', { year, month });

export const unlockPayroll = (year, month) => client.post('/api/payroll/unlock', { year, month });

// Returns the .xlsx as base64 JSON rather than a binary stream -- axios in
// React Native has no reliable blob/arraybuffer download path, but a plain
// JSON response decodes cleanly with expo-file-system's base64 file write
// (see src/utils/fileShare.js's shareBase64File).
// The signed-in employee's own payslip as a PDF (base64 JSON, same reason as
// fetchSalaryReportExport below); saved with shareBase64File.
export const fetchMyPayslipPdf = (year, month) =>
  client.get('/api/employee/payslip_pdf', { params: { year, month } });
// The month's attendance report PDF (the website's attendance report), base64.
export const fetchMyAttendancePdf = (year, month) =>
  client.get('/api/employee/attendance_pdf', { params: { year, month } });

export const fetchSalaryReportExport = (year, month) =>
  client.get('/api/payroll/salary_report_export', { params: { year, month } });

// Field names match what blueprints/performance.py's api_submit_performance_review()
// (and the web's performance_save_review()) actually store -- quarter/year
// upsert with reviewer feedback, not the rating/comments/hike/bonus shape
// this used to send (which had no matching backend route or table columns
// at all).
export const submitPerformanceReview = (employeeId, quarter, year, reviewerFeedback, status = 'Draft') =>
  client.post('/api/performance/review', {
    employee_id: employeeId, quarter, year,
    reviewer_feedback: reviewerFeedback, status,
  });

// createOnboardingTask (template creation) stays removed -- that's a
// bigger admin-config feature (multi-task templates), not the per-employee
// task-completion flow below, and still has no Bearer or session route.
//
// fetchOnboardingTasks/updateOnboardingTaskStatus DO have real backends now
// -- blueprints/onboarding.py's api_onboarding_tasks() (GET) and
// api_onboarding_task_update() (POST), Bearer twins of the session-only
// onboarding_detail()/onboarding_admin_task_update().
export const fetchOnboardingTasks = (obId) => client.get(`/api/onboarding/${obId}/tasks`);

export const updateOnboardingTaskStatus = (taskId, status, adminNotes = '') =>
  client.post(`/api/onboarding/task/${taskId}/update`, { status, admin_notes: adminNotes });

// blueprints/documents.py's Bearer twins of the session-only document
// routes -- both admin (manage any employee's documents) and the
// employee's own upload/list/delete of their own documents.
export const uploadDocument = (formData) =>
  client.post('/api/employee/documents/upload', formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 30000,
  });

export const fetchEmployeeDocuments = () => client.get('/api/employee/documents');

export const deleteMyDocument = (docId) => client.delete(`/api/employee/documents/${docId}`);

// ── Documents (admin) ──────────────────────────────────────────────
export const fetchDocuments = (empId) =>
  client.get('/api/documents', empId ? { params: { emp_id: empId } } : undefined);

export const uploadDocumentForEmployee = (formData) =>
  client.post('/api/documents/upload', formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 30000,
  });

export const deleteDocument = (docId) => client.delete(`/api/documents/${docId}`);

// A document as base64 for the share sheet (your team only; recorded like
// the website's download).
export const fetchDocumentFile = (docId) => client.get(`/api/documents/${docId}/file`, { timeout: 30000 });

// The website's expiring-documents report: expired, and expiring within `days`.
export const fetchExpiringDocuments = (days = 30) => client.get('/api/documents/expiring', { params: { days } });

// An ID / address proof for review: form fields employee_id, doc_kind, document.
export const uploadVerificationDocument = (formData) =>
  client.post('/api/documents/verification', formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 30000,
  });

// Approve or reject a verification document (a rejection needs a reason).
export const verifyDocument = (docId, action, reason = '') =>
  client.post(`/api/documents/${docId}/verify`, { action, reason });

export const broadcastNotification = (title, message, audience = 'all') =>
  client.post('/api/notifications/broadcast', { title, message, audience });

// The website's Announcements: post with a priority to everyone or to chosen
// employees (`employee_ids`), optionally with an attachment (then FormData).
export const postAnnouncement = ({ title, message, priority = 'Normal', employeeIds = [], attachment = null }) => {
  if (!attachment) {
    return client.post('/api/notifications/broadcast', {
      title, message, priority, ...(employeeIds.length ? { employee_ids: employeeIds } : { audience: 'all' }),
    });
  }
  const form = new FormData();
  form.append('title', title);
  form.append('message', message);
  form.append('priority', priority);
  employeeIds.forEach((id) => form.append('employee_ids', id));
  form.append('attachment', attachment);
  return client.post('/api/notifications/broadcast', form, {
    headers: { 'Content-Type': 'multipart/form-data' }, timeout: 30000,
  });
};

// Posted announcements (public, and private ones to your team), newest first.
export const fetchAnnouncements = () => client.get('/api/announcements');

export const deleteAnnouncement = (id) => client.delete(`/api/announcements/${id}`);

// An announcement's attachment as base64 for the share sheet.
export const fetchAnnouncementAttachment = (id) =>
  client.get(`/api/announcements/${id}/attachment`, { timeout: 30000 });

// ── Seats & Billing ───────────────────────────────────────────────
// Employee-count-vs-plan-limit + monthly auto-debit status -- same
// underlying data as the web app's Settings -> Billing section
// (templates/settings/_fin_billing.html), served here as JSON.
export const fetchBillingStatus = () => client.get('/api/billing_status');

// Buying seats / enabling auto-debit needs Razorpay Checkout, which this
// app doesn't embed natively -- instead we bridge the current Bearer
// session into a one-time web session-cookie login and open that URL in
// an in-app WebView (see SeatsBillingScreen). The link is single-use and
// expires in 5 minutes. `target` must match one of the paths in
// blueprints/core.py's _BRIDGE_TARGET_ALLOWLIST -- an unrecognized or
// omitted value falls back to the server's default (/settings/seats)
// rather than erroring.
export const getWebSessionLink = (target) => client.post('/api/mobile/web_session_link', target ? { target } : {});

// ── Settings (real data + saves) ─────────────────────────────────────
// blueprints/admin_views.py's Bearer twins of the session-only settings
// routes -- SettingsScreen used to show hardcoded fallback text with no
// fetch at all, and every Save button was a no-op alert.
export const fetchSettings = () => client.get('/api/settings');

export const saveCompanySettings = (companyName, companyCode, timezone, workingDays) =>
  client.post('/api/settings/company', {
    company_name: companyName, company_code: companyCode, timezone, working_days: workingDays,
  });

export const saveGeoRadius = (geoRadius, officeLat, officeLon) =>
  client.post('/api/settings/geo_radius', { geo_radius: geoRadius, office_lat: officeLat, office_lon: officeLon });

export const toggleCompanyFeature = (feature, value) =>
  client.post('/api/settings/toggle_feature', { feature, value });

// extra: { half_day_min_hours, early_logout_hourly } -- the website's other
// two payroll rules. Left out, the server keeps their saved values.
export const saveSalaryRules = (lateDeductionPct, halfDayDeductionPct, graceMinutes, holidayPay, leavePay, extra = {}) =>
  client.post('/api/settings/salary_rules', {
    late_deduction_pct: lateDeductionPct, half_day_deduction_pct: halfDayDeductionPct,
    grace_minutes: graceMinutes, holiday_pay: holidayPay, leave_pay: leavePay,
    ...extra,
  });

export const fetchAdminProfile = () => client.get('/api/admin/profile');

export const changeAdminPassword = (currentPassword, newPassword, confirmPassword) =>
  client.post('/api/admin/password', {
    current_password: currentPassword, new_password: newPassword, confirm_password: confirmPassword,
  });

export const registerEmployeePushToken = (expoPushToken, platform) =>
  client.post('/api/employee/push_token', { expo_push_token: expoPushToken, platform });

export const registerAdminPushToken = (expoPushToken, platform) =>
  client.post('/api/push_token', { expo_push_token: expoPushToken, platform });

export const fetchMyQrCode = () => client.get('/api/employee/my_qr');

