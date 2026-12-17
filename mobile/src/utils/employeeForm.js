// The app's Add / Edit Employee form, field for field like the website's
// (blueprints/employees: create_employee and save_employee_edit). Keys are
// the server's: the edit form names the emergency contact ec_name / ec_phone /
// ec_rel, the add form emergency_contact_*. ID and bank numbers and the
// monthly salary are set when adding only (as on the website); the employee
// changes bank details from their own profile.

export const GENDERS = ['Male', 'Female', 'Other'];
export const BLOOD_GROUPS = ['A+', 'A-', 'B+', 'B-', 'AB+', 'AB-', 'O+', 'O-'];

// [key, label, kind, where]: where = 'both' | 'add' (add form only).
export const EXTRA_SECTIONS = [
  {
    title: 'Work',
    fields: [
      ['department', 'Department', 'department', 'both'],
      ['manager_id', 'Reports to', 'manager', 'both'],
      ['shift_id', 'Shift', 'shift', 'both'],
      ['work_mode', 'Work mode', 'work_mode', 'both'],
      ['assigned_hr_username', 'Managed by (HR)', 'hr', 'both'],
      ['monthly_salary', 'Monthly salary (₹)', 'number', 'add'],
    ],
  },
  {
    title: 'Personal',
    fields: [
      ['gender', 'Gender', 'gender', 'both'],
      ['dob', 'Date of birth (YYYY-MM-DD)', 'date', 'both'],
      ['blood_group', 'Blood group', 'blood', 'both'],
      ['address', 'Address', 'text', 'both'],
      ['city', 'City', 'text', 'both'],
      ['state', 'State', 'text', 'both'],
      ['pincode', 'PIN code', 'digits', 'both'],
    ],
  },
  {
    title: 'Emergency contact',
    fields: [
      ['ec_name', 'Name', 'text', 'both'],
      ['ec_phone', 'Phone', 'phone', 'both'],
      ['ec_rel', 'Relation', 'text', 'both'],
    ],
  },
  {
    title: 'ID & bank',
    fields: [
      ['aadhar_number', 'Aadhaar number', 'digits', 'add'],
      ['pan_number', 'PAN', 'upper', 'add'],
      ['uan_number', 'UAN', 'digits', 'add'],
      ['bank_name', 'Bank name', 'text', 'add'],
      ['bank_account', 'Account number', 'digits', 'add'],
      ['bank_ifsc', 'IFSC', 'upper', 'add'],
    ],
  },
];

const ADD_KEY = { ec_name: 'emergency_contact_name', ec_phone: 'emergency_contact_phone',
  ec_rel: 'emergency_contact_relation' };

export function fieldsFor(mode) {
  return EXTRA_SECTIONS
    .map((s) => ({ ...s, fields: s.fields.filter((f) => mode === 'add' || f[3] === 'both') }))
    .filter((s) => s.fields.length);
}

// Every editable key the server's PUT /api/employees/<id> takes.
export const EDITABLE_KEYS = ['name', 'email', 'role', 'date_of_joining', 'phone', 'manager_name',
  ...fieldsFor('edit').flatMap((s) => s.fields.map((f) => f[0]))];

export function blankExtra() {
  const out = {};
  EXTRA_SECTIONS.forEach((s) => s.fields.forEach(([k]) => { out[k] = ''; }));
  out.work_mode = 'office';
  return out;
}

// The edit form's starting values from GET /api/employees/<id>.
export function extraFromDetail(emp) {
  const out = blankExtra();
  if (!emp) return out;
  Object.keys(out).forEach((k) => {
    const v = emp[k === 'assigned_hr_username' ? 'assigned_hr' : k];
    if (v !== undefined && v !== null) out[k] = String(v);
  });
  out.work_mode = emp.work_mode || 'office';
  return out;
}

// Only what the admin changed: older records keep what the form never showed.
export function changedFields(original, current) {
  const out = {};
  Object.keys(current || {}).forEach((k) => {
    const a = original?.[k] ?? '';
    const b = current[k] ?? '';
    if (String(a).trim() !== String(b).trim()) out[k] = typeof b === 'string' ? b.trim() : b;
  });
  return out;
}

// The add form's extras in /api/employee/signup's names; blanks left out.
export function addExtras(extra, { canSetSalary = false, canReassignHr = false } = {}) {
  const out = {};
  Object.entries(extra || {}).forEach(([k, v]) => {
    const val = String(v ?? '').trim();
    if (!val) return;
    if (k === 'monthly_salary' && !canSetSalary) return;
    if (k === 'assigned_hr_username' && !canReassignHr) return;
    out[ADD_KEY[k] || k] = val;
  });
  return out;
}

// "Validation error: ..." for what the phone can check before sending.
export function checkExtra(extra) {
  const dateOk = (v) => !v || /^\d{4}-\d{2}-\d{2}$/.test(v);
  if (!dateOk(String(extra?.dob || '').trim())) {
    return 'Validation error: the date of birth must look like 1995-04-01.';
  }
  if (extra?.pincode && !/^\d{6}$/.test(String(extra.pincode).trim())) {
    return 'Validation error: the PIN code must be 6 digits.';
  }
  if (extra?.monthly_salary && !/^\d+(\.\d{1,2})?$/.test(String(extra.monthly_salary).trim())) {
    return 'Validation error: the monthly salary must be a number.';
  }
  if (extra?.pan_number && !/^[A-Z]{5}\d{4}[A-Z]$/i.test(String(extra.pan_number).trim())) {
    return 'Validation error: the PAN must look like ABCDE1234F.';
  }
  return null;
}

// The manager's name goes with the ID, as the website's form saves both.
export function withManagerName(fields, managers) {
  if (!('manager_id' in fields)) return fields;
  const m = (managers || []).find((x) => x.employee_id === fields.manager_id);
  return { ...fields, manager_name: m ? m.name : '' };
}
