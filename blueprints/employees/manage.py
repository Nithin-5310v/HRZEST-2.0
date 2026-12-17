# -*- coding: utf-8 -*-
"""employees: admin actions, edit/delete, employee profile, employee info API"""
import datetime
import os
from database import get_db_connection, transaction
from extensions import app_log, limiter, log_security_event
from flask import flash, jsonify, redirect, render_template, request, session
from utils.auth import (
    HR_ROLE, admin_required, generate_password_hash, record_password_change, require_access, role_required,
)
from utils import employee_delete
from utils.dlp import has_pii_clearance, mask_tail
from utils.face_utils import _face_recognition_available, face_recognition, detection_array
from utils.helpers import (
    _audit,
    _db,
    audit_changes,
    _validate_image_file,
    company_today,
    decrypt_pii,
    decrypt_pii_date,
    encrypt_amount,
    encrypt_contact,
    encrypt_pii,
    employee_email_change_refused,
    hr_scope_denied as _hr_scope_denied,
    notify_new_holiday,
    tpath,
)
from utils.storage import decrypted_stream, save_upload
from utils.tenant_files import face_photo_path
from . import employees_bp
from utils.tokens import waf_safe_token
from utils.data_cache import data_cache


# Which module's edit access each admin_action needs (Settings -> Roles &
# Access) -- the owner Administrator always has it.
_ADMIN_ACTION_MODULES = {"update_face": "employees", "reset_password": "employees",
                         "holiday": "leaves", "salary": "payroll"}


@employees_bp.route("/admin_action", methods=["POST"])
@admin_required
@limiter.limit("20 per minute")
def admin_action():
    action = request.form.get("action")
    from utils.helpers.rbac import can_access
    module = _ADMIN_ACTION_MODULES.get(action)
    if not module or not can_access(module, "edit"):
        flash("You don't have access to that section.", "error")
        return redirect(tpath("/admin"))
    # Security review 2026-11-20: a team-scoped role acts only on its own
    # team, and nobody below the owner changes their own salary, password or
    # face photo through here (the face photo is what check-in matches).
    _target = (request.form.get("emp_id") or "").strip()
    if _target and session.get("admin_role") != "admin":
        if _hr_scope_denied(_target):
            flash("Employee not found.", "error")
            return redirect(tpath("/admin"))
        if action in ("salary", "reset_password", "update_face") and _target == session.get("admin_username"):
            log_security_event("access.denied", "Role-holder tried to change their own record via admin_action",
                               level="WARNING", identifier=session.get("admin_username"), action=action)
            flash("You can't change your own record here. Ask the Administrator.", "error")
            return redirect(tpath("/admin"))
    db = get_db_connection()
    cursor = db.cursor(buffered=True)

    if action == "update_face":
        emp_id = request.form["emp_id"]
        file = request.files["face"]
        cursor.execute("SELECT name FROM employees WHERE employee_id=%s", (emp_id,))
        row = cursor.fetchone()
        if not row:
            flash(f"Employee ID '{emp_id}' not found.", "error")
            cursor.close()
            db.close()
            return redirect(tpath("/admin"))
        name = row[0]
        _img_ok, _img_err = _validate_image_file(file, person_photo=True)
        if not _img_ok:
            flash(_img_err, "error")
            cursor.close()
            db.close()
            return redirect(tpath("/admin"))
        filepath = face_photo_path(emp_id)
        save_upload(file, filepath)
        if _face_recognition_available:
            test_img = detection_array(decrypted_stream(filepath))
            if not face_recognition.face_encodings(test_img):
                os.remove(filepath)
                flash("No face detected in the uploaded photo. Please upload a clear, well-lit front-facing photo.", "error")
                cursor.close()
                db.close()
                return redirect(tpath("/admin"))
        cursor.execute("UPDATE employees SET face_image=%s WHERE employee_id=%s", (filepath, emp_id))
        db.commit()
        flash(f"Face photo updated successfully for '{name}' (ID: {emp_id}).", "success")

    elif action == "reset_password":
        emp_id = request.form.get("emp_id", "").strip()
        cursor.execute("SELECT name FROM employees WHERE employee_id=%s", (emp_id,))
        row = cursor.fetchone()
        if not row:
            flash(f"Employee ID '{emp_id}' not found.", "error")
        else:
            # Random one-time password, shown to this admin once (the flash
            # below) and never stored or emailed in plaintext.
            # must_change_password makes the employee replace it at their
            # next login: /force_change_pin on the web, and
            # /api/employee/login refuses to issue a token until then.
            temp_password = waf_safe_token(9)
            cursor.execute(
                "UPDATE employees SET password=%s, must_change_password=1 WHERE employee_id=%s",
                (generate_password_hash(temp_password), emp_id)
            )
            record_password_change(cursor, "employees", emp_id)
            db.commit()
            flash(
                f"Password reset for '{row[0]}' ({emp_id}). Temporary password: {temp_password} -- shown only "
                "once, so share it with the employee privately now. They must set a new password at their next "
                "sign-in.", "success")

    elif action == "holiday":
        cursor.execute(
            "INSERT INTO holidays (date, name) VALUES (%s,%s)",
            (request.form["date"], request.form["holiday_name"])
        )
        db.commit()
        notify_new_holiday(cursor, db, request.form["holiday_name"], request.form["date"])

    elif action == "salary":
        emp_id = request.form["emp_id"]
        salary = encrypt_amount(request.form["salary"])
        cursor.execute("SELECT 1 FROM salary_config WHERE employee_id=%s", (emp_id,))
        if cursor.fetchone():
            cursor.execute(
                "UPDATE salary_config SET salary_per_day=%s WHERE employee_id=%s",
                (salary, emp_id)
            )
        else:
            cursor.execute(
                "INSERT INTO salary_config (employee_id, salary_per_day) VALUES (%s,%s)",
                (emp_id, salary)
            )
        db.commit()

    cursor.close()
    db.close()
    if request.form.get("next") == "settings":
        return redirect(tpath("/settings?tab=email"))
    return redirect(tpath("/admin"))


# _hr_scope_denied is utils/helpers.py's hr_scope_denied (imported above under
# this name so every existing call site below -- add_employee/edit_employee/
# employee_detail/etc. -- needed no change). One difference from the shared
# version's docstring worth noting here: an HR session viewing its OWN record
# (emp_id == admin_username) is always allowed even if that row isn't self-
# assigned -- this is what backs templates/admin_base.html's "My Profile"
# sidebar link, since an HR admin's own assigned_hr_username is usually NULL
# or set to a different HR, not themselves.


@employees_bp.route("/delete_employee/<emp_id>", methods=["POST"])
@admin_required
@require_access("employees", "edit")
@limiter.limit("10 per minute")
def delete_employee(emp_id):
    if session.get("admin_role") != "admin" and (_hr_scope_denied(emp_id) or emp_id == session.get("admin_username")):
        flash("Employee not found.", "error")
        return redirect(tpath("/employees"))
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        with transaction(db):
            result = employee_delete.delete_employee(cursor, emp_id, actor=session.get("admin_username", ""))
    except employee_delete.HasAdministratorLogin:
        flash(f"'{emp_id}' has an Administrator login. Remove their Administrator access first, "
              "then delete the employee.", "error")
        return redirect(tpath("/employees"))
    except Exception:
        app_log.warning("delete_employee failed mid-transaction for %s, rolled back", emp_id, exc_info=True)
        flash(f"Failed to delete employee '{emp_id}'; no changes were made.", "error")
        return redirect(tpath("/employees"))
    finally:
        cursor.close()
        db.close()
    if result is None:
        flash(f"Employee '{emp_id}' not found.", "error")
        return redirect(tpath("/employees"))
    files = employee_delete.remove_files(result["files"])
    _audit("delete_employee", "employees", emp_id,
           f"Employee {emp_id} permanently deleted ({result['rows']} rows, {files} files)")
    flash(f"Employee '{emp_id}' deleted successfully.", "success")
    return redirect(tpath("/employees"))


@employees_bp.route("/edit_employee/<emp_id>", methods=["GET"])
@admin_required
@require_access("employees", "edit")
def edit_employee_page(emp_id):
    if _hr_scope_denied(emp_id):
        return "Employee not found", 404
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(
        "SELECT employee_id, name, email, role FROM employees WHERE employee_id=%s", (emp_id,)
    )
    emp = cursor.fetchone()
    cursor.close()
    db.close()
    if not emp:
        return "Employee not found", 404
    return render_template("edit_employee.html", emp=emp, active_nav="employees")


def employee_profile_context(cursor, emp_id, clearance):
    """Everything the employee profile shows, for the website's
    /employee_profile page and the app's GET /api/employees/<id>: the
    profile (PII decrypted; Aadhaar/PAN/bank account/UAN masked without
    clearance), this month's attendance, the last 5 days, leave used this
    year, pending leave, daily pay (hidden without clearance), open
    tickets, shift and assigned HR. None if there's no such employee.
    `clearance` is the owner Administrator's PII tier (utils.dlp)."""
    today = company_today()
    cursor.execute("""
        SELECT employee_id, name, email, role, phone, gender, dob, blood_group,
               date_of_joining, department, manager_name, work_mode,
               address, city, state, pincode,
               emergency_contact_name, emergency_contact_phone, emergency_contact_relation,
               aadhar_number, pan_number, bank_name, bank_account, bank_ifsc, uan_number,
               about_me, face_image, shift_id
        FROM employees WHERE employee_id=%s
    """, (emp_id,))
    emp = cursor.fetchone()
    if not emp:
        return None
    # Decrypt PII: [5]=gender [7]=blood_group [12]=address [13]=city
    # [14]=state [15]=pincode [16]=ec_name [17]=ec_phone [18]=ec_relation
    # [19]=aadhar_number [20]=pan_number [21]=bank_name [22]=bank_account
    # [23]=bank_ifsc [24]=uan_number. [6]=dob is handled separately since
    # the template calls .strftime() on it (see decrypt_pii_date).
    emp = list(emp)
    for _pii_idx in (5, 7, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24):
        if _pii_idx < len(emp):
            emp[_pii_idx] = decrypt_pii(emp[_pii_idx])
    emp[6] = decrypt_pii_date(emp[6])

    # DLP: aadhar/pan/bank_account/uan are only shown unmasked to the
    # finance/HR-clearance tier (admin_role=="admin") -- mirrors the
    # restriction payroll.py's view_payslip already enforces for
    # payslips. manager/soc_analyst still get the rest of the profile.
    if not clearance:
        emp[19] = mask_tail(emp[19])  # aadhar_number
        emp[20] = mask_tail(emp[20])  # pan_number
        emp[22] = mask_tail(emp[22])  # bank_account
        emp[24] = mask_tail(emp[24])  # uan_number

    # Attendance this month
    cursor.execute("""
        SELECT
            COUNT(*) AS total,
            SUM(CASE WHEN status IN ('Present','Late Login') THEN 1 ELSE 0 END) AS present,
            SUM(CASE WHEN status='Absent' THEN 1 ELSE 0 END) AS absent,
            SUM(CASE WHEN status='Late Login' THEN 1 ELSE 0 END) AS late,
            SUM(CASE WHEN attendance_type='Half Day' THEN 1 ELSE 0 END) AS halfday
        FROM attendance
        WHERE employee_id=%s AND EXTRACT(MONTH FROM date)=%s AND EXTRACT(YEAR FROM date)=%s
    """, (emp_id, today.month, today.year))
    att = cursor.fetchone()

    # Last 5 attendance records
    cursor.execute("""
        SELECT date, login_time, logout_time, status, attendance_type
        FROM attendance WHERE employee_id=%s
        ORDER BY date DESC LIMIT 5
    """, (emp_id,))
    recent_att = cursor.fetchall()

    # Leave summary this year
    cursor.execute("""
        SELECT lt.name, COUNT(*) as cnt
        FROM leave_requests lr
        LEFT JOIN leave_types lt ON lr.leave_type_id = lt.id
        WHERE lr.employee_id=%s AND lr.status='Approved'
          AND EXTRACT(YEAR FROM lr.leave_date)=%s
        GROUP BY lt.name
    """, (emp_id, today.year))
    leave_used = cursor.fetchall()

    # Pending leaves
    cursor.execute("""
        SELECT COUNT(*) FROM leave_requests
        WHERE employee_id=%s AND status='Pending'
    """, (emp_id,))
    pending_leaves = cursor.fetchone()[0]

    # Salary config
    cursor.execute("SELECT salary_per_day FROM salary_config WHERE employee_id=%s", (emp_id,))
    sal_row = cursor.fetchone()
    salary_per_day = sal_row[0] if sal_row else None
    salary_hidden = bool(salary_per_day) and not clearance
    if salary_hidden:
        salary_per_day = None

    # Open tickets
    cursor.execute("""
        SELECT COUNT(*) FROM tickets WHERE employee_id=%s AND status IN ('Open','In Progress')
    """, (emp_id,))
    open_tickets = cursor.fetchone()[0]

    # Shift info
    shift_name = None
    if emp[27]:
        cursor.execute("SELECT name, start_time, end_time FROM shifts WHERE id=%s", (emp[27],))
        sh = cursor.fetchone()
        if sh:
            shift_name = f"{sh[0]} ({sh[1]} – {sh[2]})"

    # Which HR manages this employee.
    from blueprints.hr_team import hr_label
    cursor.execute("SELECT assigned_hr_username FROM employees WHERE employee_id=%s", (emp_id,))
    assigned_hr = cursor.fetchone()[0]
    assigned_hr_label = hr_label(cursor, assigned_hr)
    return {
        "emp": emp, "att": att, "recent_att": recent_att, "leave_used": leave_used,
        "pending_leaves": pending_leaves, "salary_per_day": salary_per_day, "salary_hidden": salary_hidden,
        "open_tickets": open_tickets, "shift_name": shift_name, "today": today,
        "assigned_hr": assigned_hr, "assigned_hr_label": assigned_hr_label,
    }


@employees_bp.route("/employee_profile/<emp_id>")
@admin_required
@require_access("employees")
def employee_profile(emp_id):
    if _hr_scope_denied(emp_id):
        return "Employee not found", 404
    clearance = has_pii_clearance()
    with _db() as (cursor, _conn):
        ctx = employee_profile_context(cursor, emp_id, clearance)
        if ctx is None:
            return "Employee not found", 404
        if clearance:
            log_security_event("data.reveal", "Admin viewed unmasked PII on employee profile",
                               level="WARNING", identifier=session.get("admin_username"),
                               resource_type="employee_profile", resource_id=emp_id)
        # The company admin can change the assigned HR here.
        from blueprints.hr_team import hr_choices
        can_reassign_hr = session.get("admin_role") == "admin"
        hr_options = hr_choices(cursor) if can_reassign_hr else []

    return render_template("employee_profile.html", **ctx,
                           active_nav="employees",
                           can_reassign_hr=can_reassign_hr, hr_options=hr_options,
                           )


@employees_bp.route("/employee_profile/<emp_id>/assigned_hr", methods=["POST"])
@role_required("admin")
def employee_profile_assign_hr(emp_id):
    """The company admin changes which HR manages this employee (or leaves
    them unassigned). Only an HR with dashboard access can be chosen."""
    from blueprints.hr_team import hr_label, is_assignable_hr
    new_hr = request.form.get("assigned_hr_username", "").strip() or None
    with _db() as (cursor, db):
        cursor.execute("SELECT assigned_hr_username, name FROM employees WHERE employee_id=%s", (emp_id,))
        row = cursor.fetchone()
        if not row:
            flash("Employee not found.", "error")
            return redirect(tpath("/employees"))
        prev_hr, name = row
        if new_hr and not is_assignable_hr(cursor, new_hr):
            flash("Choose an HR who has HR dashboard access.", "error")
            return redirect(tpath(f"/employee_profile/{emp_id}"))
        cursor.execute("UPDATE employees SET assigned_hr_username=%s WHERE employee_id=%s", (new_hr, emp_id))
        db.commit()
        label = hr_label(cursor, new_hr)
    audit_changes("reassign_employee_hr", "employees", emp_id,
                  {"assigned_hr_username": prev_hr}, {"assigned_hr_username": new_hr})
    flash(f"{name} is now managed by {label}." if new_hr else f"{name} no longer has an assigned HR.", "success")
    return redirect(tpath(f"/employee_profile/{emp_id}"))


# Fields edit_employee() records old -> new values for in the audit log. The
# job title and assigned HR get their own rows (update_employee_role /
# reassign_employee_hr: the sensitive-change detection watches those).
_EDIT_AUDIT_PLAIN = ("name", "date_of_joining", "department", "manager_name", "manager_id",
                     "shift_id", "work_mode", "work_lat", "work_lon")
# Encrypted at rest: the audit log says they changed, never their values.
_EDIT_AUDIT_HIDDEN = ("email", "phone", "gender", "dob", "blood_group", "address", "city", "state",
                      "pincode", "emergency_contact_name", "emergency_contact_phone",
                      "emergency_contact_relation")


# Every field the employee edit form (and the app's edit) can change:
# (form key, employees column, kind). Access Role is NOT here -- it is set
# only from Settings -> Roles & Access (assign_employee_role()), so editing a
# profile can never change someone's access. `role` is the job title.
_EDIT_FIELDS = (
    ("name", "name", "name"),
    ("email", "email", "email"),
    ("role", "role", "text100"),
    ("date_of_joining", "date_of_joining", "date"),
    ("department", "department", "text100"),
    ("manager_name", "manager_name", "text100"),
    ("manager_id", "manager_id", "text50"),
    ("phone", "phone", "phone"),
    ("gender", "gender", "pii"),
    ("dob", "dob", "pii_date"),
    ("blood_group", "blood_group", "pii"),
    ("shift_id", "shift_id", "int"),
    ("address", "address", "pii"),
    ("city", "city", "pii"),
    ("state", "state", "pii"),
    ("pincode", "pincode", "pii"),
    ("ec_name", "emergency_contact_name", "pii"),
    ("ec_phone", "emergency_contact_phone", "pii"),
    ("ec_rel", "emergency_contact_relation", "pii"),
    ("work_mode", "work_mode", "work_mode"),
    ("work_lat", "work_lat", "float"),
    ("work_lon", "work_lon", "float"),
)
_WORK_MODES = ("office", "wfh")   # the edit form's two choices; "wfh" = work from home


def save_employee_edit(emp_id, form, partial=False):
    """Save an employee's profile edit: the website's Edit Employee form
    (every field, partial=False) and the app's PUT /api/employees/<id>
    (only the fields sent, partial=True). One set of rules for both:
    the caller's team only; only the owner Administrator changes the
    sign-in email of someone with an access role, or their own (the old
    address is told); only a non-HR caller reassigns the employee's HR, and
    only to a real HR; Access Role is never touched. `form` needs .get()
    (a dict or request.form). Returns (status, message): 200 saved, 400
    validation, 403 not allowed, 404 not found or not in the caller's team."""
    from utils.helpers import admin_actor
    actor, actor_role = admin_actor()
    if _hr_scope_denied(emp_id):
        return 404, "Not found: that employee isn't in your team."

    def given(key):
        return (not partial) or key in form

    def text(key):
        v = form.get(key)
        return str(v).strip() if v is not None else ""

    values = {}
    for key, col, kind in _EDIT_FIELDS:
        if not given(key):
            continue
        raw = text(key)
        if kind == "name":
            if not raw:
                return 400, "Validation error: the name is required."
            if len(raw) > 100:
                return 400, "Validation error: the name is too long (max 100 characters)."
            values[col] = raw
        elif kind in ("text100", "text50"):
            limit = 100 if kind == "text100" else 50
            if len(raw) > limit:
                return 400, f"Validation error: {key.replace('_', ' ')} is too long (max {limit} characters)."
            values[col] = raw or None
        elif kind == "date":
            if raw:
                try:
                    datetime.date.fromisoformat(raw)
                except ValueError:
                    return 400, "Validation error: the date of joining must look like 2026-04-01."
            values[col] = raw or None
        elif kind == "pii_date":
            if raw:
                try:
                    datetime.date.fromisoformat(raw)
                except ValueError:
                    return 400, "Validation error: the date of birth must look like 1995-04-01."
            values[col] = encrypt_pii(raw or None)
        elif kind == "pii":
            if len(raw) > 500:
                return 400, f"Validation error: {key.replace('_', ' ')} is too long (max 500 characters)."
            values[col] = encrypt_pii(raw or None)
        elif kind == "int":
            if raw and not raw.isdigit():
                return 400, "Validation error: choose a shift from the list."
            values[col] = int(raw) if raw else None
        elif kind == "float":
            try:
                values[col] = float(raw) if raw else None
            except ValueError:
                return 400, "Validation error: the work location must be numbers (latitude, longitude)."
        elif kind == "work_mode":
            mode = (raw or "office").lower()
            if mode not in _WORK_MODES:
                return 400, "Validation error: work mode must be office or wfh (work from home)."
            values[col] = mode
        elif kind in ("email", "phone"):
            if len(raw) > 150:
                return 400, f"Validation error: the {kind} is too long (max 150 characters)."
            values[col] = raw or None

    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        # Read before the UPDATE so the audit log can record what changed.
        _audit_cols = ("role", "assigned_hr_username", "access_role", "email", "email_bidx") \
            + _EDIT_AUDIT_PLAIN + tuple(c for c in _EDIT_AUDIT_HIDDEN if c != "email")
        cursor.execute(f"SELECT {', '.join(_audit_cols)} FROM employees WHERE employee_id=%s",  # nosec B608 -- fixed column names
                       (emp_id,))
        _prev_row = cursor.fetchone()
        if not _prev_row:
            return 404, "Not found: no such employee."
        _before = dict(zip(_audit_cols, _prev_row))
        _old_email_enc, _old_email_bidx = _before.pop("email"), _before.pop("email_bidx")
        access_role = _before.pop("access_role")
        for _col in _EDIT_AUDIT_HIDDEN:
            if _col != "email":
                _before[_col] = decrypt_pii(_before.get(_col))
        _before["email"] = decrypt_pii(_old_email_enc)
        _prev_hr = _before.get("assigned_hr_username")

        sets, params = [], []
        email_changed = False
        for col, val in values.items():
            if col == "email":
                enc, bidx = encrypt_contact("email", val)
                # The email is where password-reset links and login codes go,
                # so changing it changes who can sign in as this person
                # (security review 2026-11-20).
                email_changed = (_old_email_bidx or None) != (bidx or None)
                if email_changed and actor_role != "admin" and (access_role or emp_id == actor):
                    log_security_event("access.denied", "Non-owner tried to change a role-holder's email",
                                       level="WARNING", identifier=actor, target=emp_id)
                    return 403, ("Access denied: only the Administrator can change the email of someone "
                                 "with an access role.")
                sets += ["email=%s", "email_bidx=%s"]
                params += [enc, bidx]
            elif col == "phone":
                enc, bidx = encrypt_contact("phone", val)
                sets += ["phone=%s", "phone_bidx=%s"]
                params += [enc, bidx]
            else:
                sets.append(f"{col}=%s")
                params.append(val)

        # Reassigning which HR manages this employee: never by an HR (they
        # can't hand their own employee to someone else); others may pick
        # any real HR or clear it. An unknown choice is ignored, not trusted.
        _new_hr = _prev_hr
        reassigned = False
        if actor_role != HR_ROLE and given("assigned_hr_username"):
            _new_hr_raw = text("assigned_hr_username")
            if _new_hr_raw:
                from blueprints.hr_team import is_assignable_hr
                if is_assignable_hr(cursor, _new_hr_raw):
                    sets.append("assigned_hr_username=%s")
                    params.append(_new_hr_raw)
                    _new_hr, reassigned = _new_hr_raw, True
            else:
                sets.append("assigned_hr_username=NULL")
                _new_hr, reassigned = None, True

        if not sets:
            return 200, "Nothing to change."
        cursor.execute(f"UPDATE employees SET {', '.join(sets)} WHERE employee_id=%s",  # nosec B608 -- fixed column names
                       tuple(params) + (emp_id,))
        db.commit()
        if email_changed:
            _audit("change_employee_email", "employees", emp_id, "sign-in email changed")
            _notify_old_email(_old_email_enc, values.get("name") or _before.get("name"))
    finally:
        cursor.close()
        db.close()

    # The audit log compares plain values (decrypted old ones vs. the form's).
    _after = {}
    for key, col, kind in _EDIT_FIELDS:
        if col in values and col != "role":
            _after[col] = (text(key) or None) if kind in ("pii", "pii_date", "email", "phone") else values[col]
    audit_changes("update_employee", "employees", emp_id, _before, _after, hidden=_EDIT_AUDIT_HIDDEN)
    if "role" in values:
        audit_changes("update_employee_role", "employees", emp_id, _before, {"role": values["role"]})
    if reassigned:
        audit_changes("reassign_employee_hr", "employees", emp_id, _before, {"assigned_hr_username": _new_hr})
    return 200, f"Employee '{emp_id}' updated successfully."


@employees_bp.route("/edit_employee", methods=["POST"])
@admin_required
@require_access("employees", "edit")
def edit_employee():
    emp_id = request.form["emp_id"].strip()
    status, msg = save_employee_edit(emp_id, request.form)
    if status == 404:
        flash("Employee not found.", "error")
        return redirect(tpath("/employees"))
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip() or None
    role = request.form.get("role", "").strip() or None
    # Access Role is set ONLY from Settings -> Roles & Access now
    # (assign_employee_role(), which also keeps the admin_users shadow
    # account that login routing actually reads in sync -- see
    # utils/helpers/rbac.py). This route never touches it -- not even for
    # the owner Administrator -- so editing someone's name/phone/department
    # here can never silently clear or change their access role, and the two
    # screens can't drift apart on who the real assignment mechanism is.
    with _db() as (_arc, _ard):
        _arc.execute("SELECT access_role FROM employees WHERE employee_id=%s", (emp_id,))
        _arr = _arc.fetchone()
    access_role = _arr[0] if _arr else None
    date_of_joining = request.form.get("date_of_joining", "").strip() or None
    department = request.form.get("department", "").strip() or None
    manager_name = request.form.get("manager_name", "").strip() or None
    manager_id = request.form.get("manager_id", "").strip() or None
    # phone deliberately plaintext -- see the matching comment in add_employee().
    phone = request.form.get("phone", "").strip() or None
    gender = encrypt_pii(request.form.get("gender", "").strip() or None)
    dob = encrypt_pii(request.form.get("dob", "").strip() or None)
    blood_group = encrypt_pii(request.form.get("blood_group", "").strip() or None)
    shift_id_raw = request.form.get("shift_id", "").strip()
    shift_id = int(shift_id_raw) if shift_id_raw else None
    address = encrypt_pii(request.form.get("address", "").strip() or None)
    city = encrypt_pii(request.form.get("city", "").strip() or None)
    state = encrypt_pii(request.form.get("state", "").strip() or None)
    pincode = encrypt_pii(request.form.get("pincode", "").strip() or None)
    ec_name = encrypt_pii(request.form.get("ec_name", "").strip() or None)
    ec_phone = encrypt_pii(request.form.get("ec_phone", "").strip() or None)
    ec_rel = encrypt_pii(request.form.get("ec_rel", "").strip() or None)
    work_mode = request.form.get("work_mode", "office").strip() or "office"
    work_lat_raw = request.form.get("work_lat", "").strip()
    work_lon_raw = request.form.get("work_lon", "").strip()
    work_lat = float(work_lat_raw) if work_lat_raw else None
    work_lon = float(work_lon_raw) if work_lon_raw else None

    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    # Read before the UPDATE so the audit log can record what changed.
    # `role` is the job title -- HR display data, not admin_users.role (the
    # real privilege field, which has no write path outside account creation).
    _audit_cols = ("role", "assigned_hr_username") + _EDIT_AUDIT_PLAIN + _EDIT_AUDIT_HIDDEN
    cursor.execute(f"SELECT {', '.join(_audit_cols)} FROM employees WHERE employee_id=%s", (emp_id,))  # nosec B608 -- fixed column names
    _prev_row = cursor.fetchone()
    _before = dict(zip(_audit_cols, _prev_row)) if _prev_row else {}
    for _col in _EDIT_AUDIT_HIDDEN:
        _before[_col] = decrypt_pii(_before.get(_col))
    _prev_hr = _before.get("assigned_hr_username")

    # Reassigning which HR manages this employee is an admin-only action --
    # an HR-scoped editor (already confirmed above to own this employee)
    # never touches assigned_hr_username here, so they can't hand their
    # own employee off to a different HR account. An admin editor may
    # reassign to any real, active HR account, or clear it back to
    # unassigned; anything else in the form is silently ignored (not
    # trusted as free text) rather than erroring the whole save.
    _reassign_sql = ""
    _reassign_params = ()
    _new_hr = _prev_hr
    if session.get("admin_role") != HR_ROLE:
        _new_hr_raw = request.form.get("assigned_hr_username", "").strip()
        if _new_hr_raw:
            from blueprints.hr_team import is_assignable_hr
            if is_assignable_hr(cursor, _new_hr_raw):
                _reassign_sql = ", assigned_hr_username=%s"
                _reassign_params = (_new_hr_raw,)
                _new_hr = _new_hr_raw
        else:
            _reassign_sql = ", assigned_hr_username=NULL"
            _new_hr = None

    _enc_email, _email_bidx = encrypt_contact("email", email)
    _enc_phone, _phone_bidx = encrypt_contact("phone", phone)
    # The email is where password-reset links and login codes go, so changing
    # it is changing who can sign in as this person (security review
    # 2026-11-20). Only the owner Administrator may change the email of
    # someone holding an access role, or their own; every change is audited
    # and the old address is told.
    cursor.execute("SELECT email, email_bidx FROM employees WHERE employee_id=%s", (emp_id,))
    _old_email_row = cursor.fetchone()
    _email_changed = bool(_old_email_row) and (_old_email_row[1] or None) != (_email_bidx or None)
    _email_refused = employee_email_change_refused(emp_id) if _email_changed else None
    if _email_refused:
        cursor.close()
        db.close()
        log_security_event("access.denied", "Non-owner tried to change a protected sign-in email",
                           level="WARNING", identifier=session.get("admin_username"), target=emp_id,
                           reason=_email_refused)
        flash("Only the Administrator can change the email of someone with an access role.", "error")
        return redirect(tpath(f"/employee_profile/{emp_id}"))
    if status != 200:
        flash(msg.split(": ", 1)[-1], "error")
        return redirect(tpath(f"/employee_profile/{emp_id}"))
    flash(msg, "success")
    return redirect(tpath("/employees"))


@employees_bp.route("/api/employee_info/<emp_id>")
@admin_required
@require_access("employees")
@data_cache("employees")
def api_employee_info(emp_id):
    if _hr_scope_denied(emp_id):
        return jsonify({"error": "not found"}), 404
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(
        "SELECT employee_id, name, role, email, date_of_joining, "
        "work_mode, work_lat, work_lon, department, manager_name, face_image, qr_code, "
        "phone, gender, dob, blood_group, shift_id, "
        "address, city, state, pincode, "
        "emergency_contact_name, emergency_contact_phone, emergency_contact_relation, "
        "COALESCE(manager_id,''), assigned_hr_username, COALESCE(access_role,'') "
        "FROM employees WHERE employee_id=%s", (emp_id,)
    )
    row = cursor.fetchone()
    cursor.close()
    db.close()
    if not row:
        return jsonify({"error": "not found"}), 404
    (eid, name, role, email, doj, wm, wlat, wlon, dept, mgr, face_image, qr_code,
     phone, gender, dob, blood_group, shift_id,
     address, city, state, pincode,
     ec_name, ec_phone, ec_rel, mgr_id, assigned_hr_username, access_role) = row
    dob_date = decrypt_pii_date(dob)
    return jsonify({
        "emp_id": eid,
        "name": name or "",
        "role": role or "",
        "access_role": access_role or "",
        "email": email or "",
        "doj": doj.strftime("%Y-%m-%d") if doj else "",
        "work_mode": wm or "office",
        "work_lat": str(wlat) if wlat else "",
        "work_lon": str(wlon) if wlon else "",
        "department": dept or "",
        "manager_name": mgr or "",
        "manager_id": mgr_id or "",
        "assigned_hr_username": assigned_hr_username or "",
        "has_photo": bool(face_image and os.path.exists(face_image)),
        "has_qr": bool(qr_code and os.path.exists(qr_code)),
        "phone": phone or "",
        "gender": decrypt_pii(gender) or "",
        "dob": dob_date.strftime("%Y-%m-%d") if dob_date else "",
        "blood_group": decrypt_pii(blood_group) or "",
        "shift_id": shift_id or "",
        "address": decrypt_pii(address) or "",
        "city": decrypt_pii(city) or "",
        "state": decrypt_pii(state) or "",
        "pincode": decrypt_pii(pincode) or "",
        "ec_name": decrypt_pii(ec_name) or "",
        "ec_phone": decrypt_pii(ec_phone) or "",
        "ec_rel": decrypt_pii(ec_rel) or "",
    })


def _notify_old_email(old_encrypted_email, name):
    """Tell the previous address that the sign-in email was changed, so a
    takeover through an email change doesn't go unnoticed. Best effort."""
    try:
        from utils.email_utils import get_email_config, send_email_async
        from utils.helpers import decrypt_pii
        old = decrypt_pii(old_encrypted_email) if old_encrypted_email else None
        if not old:
            return
        body = ("<p>Hello,</p><p>The sign-in email address on your HRZEST account was just changed "
                "by your company's administrator. If you didn't expect this, contact your HR or "
                "administrator straight away.</p>")
        send_email_async(old, "Your HRZEST sign-in email was changed", body, get_email_config())
    except Exception:
        app_log.warning("Old-address notice for an email change could not be queued", exc_info=True)
