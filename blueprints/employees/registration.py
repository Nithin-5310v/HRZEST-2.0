# -*- coding: utf-8 -*-
"""employees: add employee (web), welcome credentials email, employee-ID generation"""
import datetime
import hashlib
import psycopg2
import re
import secrets
from database import get_db_connection, transaction
from extensions import app_log
from flask import flash, jsonify, redirect, request, session
from html import escape as _html_escape
from qr_generator import generate_qr
from urllib.parse import urlencode
from utils.attendance_utils import standard_working_days_per_month
from utils.auth import HR_ROLE, admin_required, generate_password_hash, require_access, session_or_bearer_required
from utils.billing_notices import notify_employee_added
from utils.email_utils import _mask_email, get_email_config, send_email_smtp
from utils.helpers import (
    _validate_image_file,
    add_employee_seat_cap_check,
    company_today,
    company_url,
    encrypt_amount,
    encrypt_contact,
    encrypt_pii,
    get_company_settings,
    tpath,
    validate_emp_id,
    validate_employee_email_domain,
)
from utils.leave_utils import assign_leave_balances_for_employee
from utils.storage import save_upload
from utils.tenant_files import face_photo_path
from utils.webauthn_utils import _enroll_fingerprint_from_form
from . import employees_bp
from utils.tokens import waf_safe_token
from utils.data_cache import data_cache


def _send_welcome_credentials_email(emp_id, name, email, password=None, must_change=True):
    """The new employee's welcome email: where to sign in, their Employee
    ID and -- as the owner asked -- the temporary password the account was
    created with, plus a one-time 'set your password' link (24h, the same
    reset_token as auth.py's employee_reset_password) for anyone who'd
    rather choose their own straight away. must_change says whether the
    account makes them pick a new password at first sign-in
    (employees.force_pin_change), so the email says so only when it does.

    Returns True if the email was sent, False if no email is configured
    (the callers' silent-skip behaviour)."""
    _ecfg = get_email_config()
    if not _ecfg:
        return False
    token = secrets.token_hex(32)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    expiry = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) + datetime.timedelta(hours=24)
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("UPDATE employees SET reset_token=%s, reset_token_expiry=%s WHERE employee_id=%s",
                   (token_hash, expiry, emp_id))
    db.commit()
    cursor.close()
    db.close()
    set_url = company_url('/employee_reset_password/' + token)
    login_url = company_url('/login')
    company = _html_escape(get_company_settings().get("company_name") or "your company")
    safe_name, safe_id = _html_escape(name or ""), _html_escape(emp_id)
    password_rows = ""
    if password:
        password_rows = (
            f"<tr><td style=\"padding:4px 12px 4px 0;color:#475467;\">Temporary password</td>"
            f"<td style=\"padding:4px 0;\"><strong style=\"font-family:monospace;font-size:15px;\">"
            f"{_html_escape(password)}</strong></td></tr>"
        )
    change_note = ("You'll be asked to choose your own password the first time you sign in."
                   if password and must_change else
                   "You can change your password any time after signing in.")
    html_body = (
        f"<p>Hi <strong>{safe_name}</strong>,</p>"
        f"<p>Your HRzest account at <strong>{company}</strong> is ready.</p>"
        f"<table style=\"border-collapse:collapse;margin:12px 0;\">"
        f"<tr><td style=\"padding:4px 12px 4px 0;color:#475467;\">Sign in at</td>"
        f"<td style=\"padding:4px 0;\"><a href=\"{login_url}\">{login_url}</a></td></tr>"
        f"<tr><td style=\"padding:4px 12px 4px 0;color:#475467;\">Employee ID</td>"
        f"<td style=\"padding:4px 0;\"><strong>{safe_id}</strong></td></tr>"
        f"{password_rows}</table>"
        f"<p>{change_note} The same details work in the HRzest mobile app.</p>"
        f"<p>Prefer to set your own password now? <a href=\"{set_url}\">Set your password</a> "
        f"(link valid for 24 hours).</p>"
        f"<p style=\"color:#667085;font-size:13px;\">Keep this email private. If you weren't expecting it, "
        f"tell your HR team.</p>"
    )
    send_email_smtp(email, f"Welcome to HRzest, {name} -- your sign-in details", html_body, _ecfg)
    return True


def _max_emp_seq(cursor, prefix):
    """Highest numeric suffix among ALL employee IDs of the form <prefix><digits>
    (case-insensitive, global -- employee_id is unique across tenants). The
    prefix is LIKE-escaped so '_' / '%' in a company code can't over-match, and
    only an all-digit remainder counts (so prefix 'AB' ignores 'ABC001')."""
    like = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    cursor.execute("SELECT employee_id FROM employees WHERE employee_id ILIKE %s", (like,))
    max_seq = 0
    for (eid,) in cursor.fetchall():
        eid = eid or ""
        sfx = eid[len(prefix):]
        if eid.upper().startswith(prefix.upper()) and sfx.isdigit():
            max_seq = max(max_seq, int(sfx))
    return max_seq


def _split_emp_id(emp_id):
    """'PADW009' -> ('PADW', '009'); 'AB2-007' -> ('AB2-', '007'); 'X' -> ('X', '')."""
    m = re.match(r"^(.*?)(\d*)$", emp_id or "")
    return (m.group(1), m.group(2)) if m else (emp_id, "")


def _next_emp_id(prefix, max_seq, requested_id):
    """Next free ID after `max_seq`, zero-padded to the width of the numeric
    suffix the admin typed (PADW9 -> PADW10, EMP007 -> EMP008); 3 digits when
    the requested ID has no numeric suffix."""
    m = re.search(r"(\d+)$", requested_id or "")
    width = len(m.group(1)) if m else 3
    return f"{prefix}{max_seq + 1:0{width}d}"


def assign_default_onboarding(cursor, db, emp_id):
    """Give a new employee the company's default onboarding checklist, if
    one is set and they don't have it yet. Shared by Add Employee and the
    Excel import (bulk_import.py). Returns whether one was assigned."""
    cursor.execute("SELECT default_onboarding_template_id FROM company_settings LIMIT 1")
    _cs = cursor.fetchone()
    _default_tpl = _cs[0] if _cs and _cs[0] else None
    if not _default_tpl:
        return False
    cursor.execute("SELECT id FROM onboarding_templates WHERE id=%s AND is_active=1", (_default_tpl,))
    if not cursor.fetchone():
        return False
    cursor.execute("""
        SELECT id FROM employee_onboarding
        WHERE employee_id=%s AND template_id=%s
    """, (emp_id, _default_tpl))
    if cursor.fetchone():
        return False
    _due = (company_today() + datetime.timedelta(days=30)).isoformat()
    cursor.execute("""
        INSERT INTO employee_onboarding (employee_id, template_id, assigned_date, due_date, status)
        VALUES (%s, %s, %s, %s, 'In Progress') RETURNING id
    """, (emp_id, _default_tpl, company_today().isoformat(), _due))
    _ob_id = cursor.fetchone()[0]
    db.commit()
    cursor.execute("""
        SELECT id, task_title, task_description, requires_document, due_days, sort_order
        FROM onboarding_template_tasks WHERE template_id=%s ORDER BY sort_order, id
    """, (_default_tpl,))
    for _tt in cursor.fetchall():
        cursor.execute("""
            INSERT INTO employee_onboarding_tasks
            (onboarding_id, template_task_id, employee_id, task_title,
             task_description, requires_document, due_days, status)
            VALUES (%s,%s,%s,%s,%s,%s,%s,'Pending')
        """, (_ob_id, _tt[0], emp_id, _tt[1], _tt[2], _tt[3], _tt[4]))
    db.commit()
    return True


def create_employee(form, face_file=None, password=None, allow_salary=True):
    """Add an employee: the website's Add Employee form and the app's
    /api/employee/signup share this. `form` needs .get() and .getlist()
    (request.form, or a MultiDict built from the app's JSON).

    Same rules for both: the caller's Employees edit access is checked by
    the route; the paid-seat cap (with a locked recheck at insert time); a
    taken ID with a number steps to the next free one; no access role (that
    is set only in Settings -> Roles & Access); an HR adding someone manages
    them unless they pick another real HR; a QR code, leave balances,
    education rows, the monthly salary (when `allow_salary`), the default
    onboarding checklist, the photo (any valid image; optional) and the
    welcome email. With no `password` a random one is made and must be
    changed at first sign-in; an admin-typed one must meet the password rule.

    Returns {"ok", "status", "msg", "emp_id", "name", "password" (the
    random one, else None), "notes": [(message, "success"|"error"), ...]}."""
    from utils.helpers import admin_actor
    actor, actor_role = admin_actor()
    notes = []

    def text(key, default=""):
        v = form.get(key)
        return str(v).strip() if v is not None else default

    def fail(msg, status=400, flash_text=None):
        # `msg` is the app's "Type: reason"; the website flashes flash_text
        # (its long-standing wording) or the reason part.
        return {"ok": False, "status": status, "msg": msg, "emp_id": None, "name": None,
                "password": None, "notes": [(flash_text or msg.split(": ", 1)[-1], "error")]}

    name = text("name")
    emp_id = text("emp_id")
    email = text("email") or None
    role = text("role") or None
    phone = text("phone") or None
    date_of_joining = text("date_of_joining") or None
    work_mode = (text("work_mode") or "office").lower()

    if not name or not emp_id:
        return fail("Validation error: name and Employee ID are required.",
                    flash_text="Name and Employee ID are required.")
    if not validate_emp_id(emp_id):
        return fail("Validation error: the Employee ID may only contain letters, digits, hyphens and underscores.",
                    flash_text="Employee ID may only contain letters, digits, hyphens and underscores.")
    # Bounded employees.* column widths -- an over-long value would otherwise
    # reach PostgreSQL and surface as an unhandled psycopg2.DataError (HTTP 500).
    for _label, _value, _max_len in (
        ("Name", name, 100), ("Employee ID", emp_id, 50), ("Email", email, 150),
        ("Role", role, 100), ("Work mode", work_mode, 20), ("Phone", phone, 30),
    ):
        if _value and len(_value) > _max_len:
            return fail(f"Validation error: {_label} is too long (max {_max_len} characters).",
                        flash_text=f"{_label} is too long (max {_max_len} characters).")
    if work_mode not in ("office", "wfh"):
        return fail("Validation error: work mode must be office or wfh (work from home).")
    for _label, _value in (("date of joining", date_of_joining), ("date of birth", text("dob"))):
        if _value:
            try:
                datetime.date.fromisoformat(_value)
            except ValueError:
                return fail(f"Validation error: the {_label} must look like 2026-04-01.")
    try:
        work_lat = float(text("work_lat")) if text("work_lat") else None
        work_lon = float(text("work_lon")) if text("work_lon") else None
    except ValueError:
        return fail("Validation error: the work location must be numbers (latitude, longitude).")
    if text("shift_id") and not text("shift_id").isdigit():
        return fail("Validation error: choose a shift from the list.")
    shift_id = int(text("shift_id")) if text("shift_id") else None
    company_id = int(text("company_id")) if text("company_id").isdigit() else None
    # The form collects a monthly figure (how pay is quoted) and converts it
    # to salary_per_day with the same standard-working-days divisor payroll
    # uses (utils/attendance_utils.standard_working_days_per_month).
    monthly_salary = None
    if allow_salary and text("monthly_salary"):
        try:
            monthly_salary = float(text("monthly_salary"))
        except ValueError:
            return fail("Validation error: the monthly salary must be a number.")
        if not 0 <= monthly_salary <= 100000000:
            return fail("Validation error: the monthly salary is out of range.")
    salary_per_day = (round(monthly_salary / standard_working_days_per_month(), 2)
                      if monthly_salary is not None else None)

    gender = encrypt_pii(text("gender") or None)
    dob = encrypt_pii(text("dob") or None)
    blood_group = encrypt_pii(text("blood_group") or None)
    address = encrypt_pii(text("address") or None)
    city = encrypt_pii(text("city") or None)
    state = encrypt_pii(text("state") or None)
    pincode = encrypt_pii(text("pincode") or None)
    ec_name = encrypt_pii(text("emergency_contact_name") or None)
    ec_phone = encrypt_pii(text("emergency_contact_phone") or None)
    ec_relation = encrypt_pii(text("emergency_contact_relation") or None)
    aadhar = encrypt_pii(text("aadhar_number") or None)
    pan = encrypt_pii(text("pan_number").upper() or None)
    bank_name = encrypt_pii(text("bank_name") or None)
    bank_account = encrypt_pii(text("bank_account") or None)
    bank_ifsc = encrypt_pii(text("bank_ifsc").upper() or None)
    uan = encrypt_pii(text("uan_number") or None)
    edu_degrees = form.getlist("degree[]")
    edu_institutions = form.getlist("institution[]")
    edu_years = form.getlist("year_of_passing[]")
    edu_pcts = form.getlist("percentage[]")

    _domain_error = validate_employee_email_domain(email)
    if _domain_error:
        return fail(f"Validation error: {_domain_error}", flash_text=_domain_error)
    if password is not None:
        from utils.auth import validate_new_password
        from utils.auth import own_company_name
        _pw_ok, _pw_err = validate_new_password(password, (emp_id, name, email, own_company_name()))
        if not _pw_ok:
            return fail(f"Validation error: {_pw_err}", flash_text=_pw_err)
    _seat_error = add_employee_seat_cap_check()
    if _seat_error:
        return fail(f"Seat limit: {_seat_error}", 403, flash_text=_seat_error)

    # Photo is optional, and any valid image is accepted (no face-detection
    # requirement); face attendance needs a clear face photo, which can be
    # uploaded later. It is checked now but written only once the employee
    # row exists: the photo path is named by the employee ID, and an ID that
    # is already taken used to have its owner's check-in photo replaced
    # before the insert failed.
    # A plain check, not bool(): Semgrep's nan-injection gate in CI flags
    # any bool()/float() of request data, and blocks the pipeline.
    has_photo = face_file is not None and face_file.filename not in (None, "")
    if has_photo:
        _img_ok, _img_err = _validate_image_file(face_file, person_photo=True)
        if not _img_ok:
            return fail(_img_err if ": " in str(_img_err) else f"Validation error: {_img_err}", flash_text=_img_err)

    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        # Which HR manages this employee: any HR with dashboard access
        # (blueprints/hr_team.hr_choices), checked rather than trusted. An HR
        # adding someone is the default (an unknown choice falls back to
        # themselves); an admin may leave it unset. Changing it later is
        # admin-only.
        from blueprints.hr_team import is_assignable_hr
        assigned_hr_username = text("assigned_hr_username") or None
        if assigned_hr_username and not is_assignable_hr(cursor, assigned_hr_username):
            assigned_hr_username = None
        if actor_role == HR_ROLE and not assigned_hr_username:
            assigned_hr_username = actor

        # A taken ID with a number steps to the next free one.
        cursor.execute("SELECT employee_id FROM employees WHERE employee_id=%s", (emp_id,))
        if cursor.fetchone():
            prefix, _digits = _split_emp_id(emp_id)
            if prefix and _digits:
                emp_id = _next_emp_id(prefix, _max_emp_seq(cursor, prefix), emp_id)

        auto_pass = None
        if password is None:
            auto_pass = waf_safe_token(8)
        hashed_pwd = generate_password_hash(password if password is not None else auto_pass)
        force_change = 1 if password is None else 0

        prefix, _digits = _split_emp_id(emp_id)
        if not prefix:
            prefix = emp_id
        registered = False
        for _attempt in range(5):
            qr_path = generate_qr(emp_id)
            try:
                # Authoritative, lock-protected seat recheck immediately
                # before the INSERT, inside an explicit transaction() -- the
                # pooled connection autocommits, so without it the FOR UPDATE
                # lock in add_employee_seat_cap_check() would release before
                # the INSERT ran. The earlier check is only a UX preflight.
                _seat_error = None
                with transaction(db):
                    _seat_error = add_employee_seat_cap_check(cursor)
                    if not _seat_error:
                        _enc_email, _email_bidx = encrypt_contact("email", email)
                        _enc_phone, _phone_bidx = encrypt_contact("phone", phone)
                        cursor.execute(
                            "INSERT INTO employees (name, employee_id, email, email_bidx, role, phone, phone_bidx, "
                            "face_image, qr_code, password, "
                            "date_of_joining, work_mode, work_lat, work_lon, company_id, manager_id, manager_name, "
                            "department, shift_id, gender, dob, blood_group, address, city, state, pincode, "
                            "emergency_contact_name, emergency_contact_phone, emergency_contact_relation, "
                            "aadhar_number, pan_number, bank_name, bank_account, bank_ifsc, uan_number, "
                            "assigned_hr_username, access_role, force_pin_change) "
                            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,"
                            "%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NULL,%s)",
                            (name, emp_id, _enc_email, _email_bidx, role, _enc_phone, _phone_bidx,
                             None, qr_path, hashed_pwd,
                             date_of_joining, work_mode, work_lat, work_lon, company_id,
                             text("manager_id") or None, text("manager_name") or None,
                             text("department") or None, shift_id,
                             gender, dob, blood_group, address, city, state, pincode,
                             ec_name, ec_phone, ec_relation,
                             aadhar, pan, bank_name, bank_account, bank_ifsc, uan, assigned_hr_username,
                             force_change)
                        )
                if _seat_error:
                    return fail(f"Seat limit: {_seat_error}", 403, flash_text=_seat_error)
                _enroll_fingerprint_from_form(emp_id, cursor, db)
                assign_leave_balances_for_employee(cursor, emp_id)
                for _deg, _inst, _yr, _pct in zip(edu_degrees, edu_institutions, edu_years, edu_pcts):
                    _deg, _inst = _deg.strip(), _inst.strip()
                    if _deg and _inst:
                        cursor.execute(
                            "INSERT INTO employee_education (employee_id, degree, institution, year_of_passing, "
                            "percentage) VALUES (%s,%s,%s,%s,%s)",
                            (emp_id, _deg, _inst, _yr.strip() or None, _pct.strip() or None)
                        )
                if salary_per_day is not None:
                    cursor.execute(
                        "INSERT INTO salary_config (employee_id, salary_per_day, monthly_ctc) VALUES (%s,%s,%s) "
                        "ON CONFLICT (employee_id) DO UPDATE SET salary_per_day=%s, monthly_ctc=%s",
                        (emp_id, encrypt_amount(salary_per_day), encrypt_amount(monthly_salary),
                         encrypt_amount(salary_per_day), encrypt_amount(monthly_salary))
                    )
                db.commit()
                registered = True
                break
            except psycopg2.IntegrityError:
                db.rollback()
                # Find the next available ID and retry.
                emp_id = _next_emp_id(prefix, _max_emp_seq(cursor, prefix), emp_id)

        if not registered:
            return fail("Save failed: registration failed. Please try again.", 500,
                        flash_text="Registration failed. Please try again.")

        if has_photo:
            try:
                filepath = face_photo_path(emp_id)
                face_file.stream.seek(0)
                save_upload(face_file, filepath)
                cursor.execute("UPDATE employees SET face_image=%s WHERE employee_id=%s", (filepath, emp_id))
                db.commit()
            except Exception as exc:
                app_log.warning("Photo for new employee %s couldn't be saved: %s", emp_id, exc, exc_info=True)
                notes.append(("The photo couldn't be saved: upload it again from the employee's page.", "error"))
        if auto_pass:
            notes.append((f"Employee '{name}' registered! ID: {emp_id} | Password: {auto_pass}", "success"))
        else:
            notes.append((f"Employee '{name}' registered! ID: {emp_id}", "success"))
        if actor_role == HR_ROLE and assigned_hr_username != actor:
            from blueprints.hr_team import hr_label
            notes.append((f"{name} is assigned to {hr_label(cursor, assigned_hr_username)}, "
                          "who manages them from now on.", "success"))
        # Auto-assign the default onboarding template if configured.
        if assign_default_onboarding(cursor, db, emp_id):
            notes.append(("Onboarding checklist auto-assigned.", "success"))
    finally:
        cursor.close()
        db.close()

    if email:
        try:
            if _send_welcome_credentials_email(emp_id, name, email, password if password is not None else auto_pass,
                                               must_change=password is None):
                notes.append((f"Credentials email sent to {email}", "success"))
        except Exception as exc:
            app_log.warning("Welcome-credentials email failed for %s (%s): %s", emp_id, _mask_email(email), exc,
                            exc_info=True)
    notify_employee_added()
    return {"ok": True, "status": 200, "msg": f"Employee '{name}' registered. ID: {emp_id}", "emp_id": emp_id,
            "name": name, "password": auto_pass, "notes": notes}


@employees_bp.route("/add_employee_page", methods=["POST"])
@admin_required
@require_access("employees", "edit")
def add_employee_page():
    result = create_employee(request.form, request.files.get("face"))
    for msg, category in result["notes"]:
        flash(msg, category)
    if result["ok"]:
        # ?new= lets templates/employees.html jump to (and highlight) the new
        # row -- the table is paged 20 at a time in name order, so a new
        # hire usually lands on a later page and looked like it was missing.
        return redirect(tpath("/employees") + "?" + urlencode({"new": result["emp_id"]}))
    return redirect(tpath("/employees"))


@employees_bp.route("/api/generate_emp_id")
@session_or_bearer_required(session_kinds=("admin",), token_types=(), msg="not logged in")
@data_cache("employees")
def generate_emp_id():
    company_id_raw = request.args.get("company_id", "").strip()
    if not company_id_raw.isdigit() and session.get("active_company_id"):
        company_id_raw = str(session.get("active_company_id"))
    db = get_db_connection()
    cursor = db.cursor(buffered=True)

    if company_id_raw.isdigit():
        cursor.execute("SELECT COALESCE(code,''), name FROM companies WHERE id=%s", (int(company_id_raw),))
        row = cursor.fetchone()
        code = (row[0] or "").strip().upper() if row else ""
        company_name = row[1] if row else ""
    else:
        cursor.execute("SELECT COALESCE(company_code,'') FROM company_settings LIMIT 1")
        row = cursor.fetchone()
        code = (row[0] or "").strip().upper() if row else ""
        company_name = ""

    prefix = code if code else "EMP"
    max_seq = _max_emp_seq(cursor, prefix)
    cursor.close()
    db.close()
    seq = max_seq + 1
    emp_id = f"{prefix}{seq:03d}"
    return jsonify({"emp_id": emp_id, "code": code, "seq": seq, "company_name": company_name})
