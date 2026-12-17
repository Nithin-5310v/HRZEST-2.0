# -*- coding: utf-8 -*-
"""employees: JSON API for the mobile app: list/register/detail/edit/delete, org chart"""
import os
from database import get_db_connection, transaction
from extensions import app_log, limiter, log_security_event
from flask import g, jsonify, request
from qr_generator import generate_qr
from utils import employee_delete
from utils.auth import (
    api_required, api_require_access, generate_password_hash, validate_new_password,
)
from utils.billing_notices import notify_employee_added
from utils.face_utils import _face_recognition_available, face_recognition, detection_array
from utils.helpers import (
    _audit,
    _validate_image_file,
    add_employee_seat_cap_check,
    amount,
    can_access,
    decrypt_pii,
    encrypt_contact,
    employee_email_change_refused,
    hr_scope_column,
    hr_scope_denied,
    int_param,
    own_record_denied,
    validate_emp_id,
    validate_employee_email_domain,
)
from utils.storage import decrypted_stream, save_upload
from utils.tokens import waf_safe_token
from utils.tenant_files import face_photo_path
from utils.data_cache import data_cache
from . import employees_bp
from .registration import _send_welcome_credentials_email


def _token_role():
    from utils.helpers import admin_actor
    return admin_actor()[1]


@employees_bp.route("/api/employees", methods=["GET"])
@api_required
# Roles & Access, as the website's Employees page (require_access
# "employees"): HR and custom roles with Employees access get their list in
# the app too, limited to their team like the website (hr_scope_column).
@api_require_access("employees")
@limiter.limit("10 per minute")
@data_cache("employees")
def api_employees():
    page = max(1, int_param(request.args.get("page", 1)))
    # Up to 500 a page: the app loads the whole staff list (it used to get
    # only the first 50) and this route allows 10 calls a minute.
    per_page = min(500, max(1, int_param(request.args.get("per_page", 50))))
    offset = (page - 1) * per_page
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    _scope, _scope_args = hr_scope_column(alias="e")
    cursor.execute(f"SELECT COUNT(*) FROM employees e WHERE 1=1 {_scope}", _scope_args)  # nosec B608 -- fixed fragment
    total = cursor.fetchone()[0]
    # Daily pay only for roles that may see payroll.
    show_pay = can_access("payroll", "view", role=_token_role())
    # role and date_of_joining too: the app's edit form starts from this
    # list, and api_edit_employee() saves both as sent -- without them here
    # an edit made in the app blanked the employee's role and joining date.
    cursor.execute("""
        SELECT e.employee_id, e.name, e.email, s.salary_per_day,
               e.role, e.department, e.phone, e.date_of_joining, e.face_image IS NOT NULL
        FROM employees e
        LEFT JOIN salary_config s ON e.employee_id = s.employee_id
        WHERE 1=1 {_scope}
        ORDER BY e.name
        LIMIT %s OFFSET %s
    """.format(_scope=_scope), _scope_args + (per_page, offset))  # nosec B608 -- fixed fragment
    rows = cursor.fetchall()
    cursor.close()
    db.close()
    return jsonify({"ok": True, "total": total, "page": page, "per_page": per_page,
                    "employees": [
                        # email and phone are stored encrypted (encrypt_contact).
                        {"employee_id": r[0], "name": r[1], "email": decrypt_pii(r[2]) or "",
                         "salary_per_day": float(amount(r[3])) if show_pay else None,
                         "role": r[4] or "", "department": r[5] or "", "phone": decrypt_pii(r[6]) or "",
                         "date_of_joining": r[7].isoformat() if r[7] else "", "has_photo": bool(r[8])}
                        for r in rows
                    ]})


@employees_bp.route("/api/employees", methods=["POST"])
@api_required
@api_require_access("employees", "edit")
def api_register_employee():
    name = request.form.get("name", "").strip()
    emp_id = request.form.get("emp_id", "").strip()
    email = request.form.get("email", "").strip() or None
    file = request.files.get("face")
    if not name or not emp_id or not file:
        return jsonify({"ok": False, "msg": "name, emp_id and face image required"}), 400
    if not validate_emp_id(emp_id):
        return jsonify({"ok": False, "msg": "emp_id may only contain letters, digits, hyphens and underscores"}), 400
    _domain_error = validate_employee_email_domain(email)
    if _domain_error:
        return jsonify({"ok": False, "msg": _domain_error}), 400
    # The starting password: the admin's choice must meet the same rule as
    # any password (security audit P4.2). With none given it is random, as on
    # the web form -- it used to default to the employee ID itself, which
    # anyone who knew the ID could use to sign in first and take the account.
    # force_pin_change=1 below makes the employee replace it either way.
    init_pass = request.form.get("password", "").strip()
    if init_pass:
        _pw_ok, _pw_err = validate_new_password(init_pass)
        if not _pw_ok:
            return jsonify({"ok": False, "msg": _pw_err}), 400
    else:
        init_pass = waf_safe_token(12)
    _seat_error = add_employee_seat_cap_check()
    if _seat_error:
        return jsonify({"ok": False, "msg": _seat_error}), 403
    # Cheap preflight, same non-authoritative role as add_employee_seat_cap_check()
    # above -- the INSERT's own UNIQUE constraint (caught below) is still what
    # actually prevents a race, but without this check first, file.save() a few
    # lines down would silently overwrite the EXISTING employee_id's photo on
    # disk with the rejected duplicate's upload before the INSERT ever ran,
    # even though the request still correctly 400s.
    _dup_check_db = get_db_connection()
    _dup_check_cursor = _dup_check_db.cursor(buffered=True)
    _dup_check_cursor.execute("SELECT 1 FROM employees WHERE employee_id=%s", (emp_id,))
    _dup_exists = _dup_check_cursor.fetchone() is not None
    _dup_check_cursor.close()
    _dup_check_db.close()
    if _dup_exists:
        return jsonify({"ok": False, "msg": "Failed to create employee. Check for duplicate ID."}), 400
    # Validate extension, MIME type, magic bytes and size before writing to disk.
    ok, err = _validate_image_file(file, person_photo=True)
    if not ok:
        return jsonify({"ok": False, "msg": err}), 400
    filepath = face_photo_path(emp_id)
    save_upload(file, filepath)
    if _face_recognition_available:
        test_img = detection_array(decrypted_stream(filepath))
        if not face_recognition.face_encodings(test_img):
            os.remove(filepath)
            return jsonify({"ok": False, "msg": "No face detected in uploaded photo."}), 400
    qr_path = generate_qr(emp_id)
    hashed_pwd = generate_password_hash(init_pass)
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        # Authoritative, lock-protected recheck immediately before the
        # INSERT, wrapped in an explicit transaction() -- the pooled
        # connection defaults to autocommit=True, so without an explicit
        # transaction the FOR UPDATE lock taken inside
        # add_employee_seat_cap_check() would release itself the instant
        # that one SELECT statement finished, before this INSERT ever
        # ran, and the race would still be wide open. The earlier
        # add_employee_seat_cap_check() call above (no cursor, own
        # connection) is only a cheap UX preflight -- see that function's
        # docstring.
        _seat_error = None
        with transaction(db):
            _seat_error = add_employee_seat_cap_check(cursor)
            if not _seat_error:
                _enc_email, _email_bidx = encrypt_contact("email", email)
                cursor.execute(
                    "INSERT INTO employees (name, employee_id, email, email_bidx, face_image, qr_code, password, "
                    "force_pin_change) VALUES (%s,%s,%s,%s,%s,%s,%s,1)",
                    (name, emp_id, _enc_email, _email_bidx, filepath, qr_path, hashed_pwd)
                )
        if _seat_error:
            cursor.close()
            db.close()
            if os.path.exists(filepath):
                os.remove(filepath)
            return jsonify({"ok": False, "msg": _seat_error}), 403
    except Exception:
        app_log.error("API employee register failed", exc_info=True)
        db.rollback()
        cursor.close()
        db.close()
        return jsonify({"ok": False, "msg": "Failed to create employee. Check for duplicate ID."}), 400
    cursor.close()
    db.close()
    notify_employee_added()
    if email:
        try:
            _send_welcome_credentials_email(emp_id, name, email, init_pass)
        except Exception:
            app_log.error("api_register_employee: welcome email failed", exc_info=True)
    return jsonify({"ok": True, "msg": f"Employee {name} registered."})


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else (str(v) if v is not None else None)


@employees_bp.route("/api/employees/<emp_id>", methods=["GET"])
@api_required
@api_require_access("employees")   # as the website's /employee_profile
@limiter.limit("30 per minute")
def api_employee_detail(emp_id):
    """The website's employee profile for the app (manage.employee_profile_context):
    the caller's team only; Aadhaar/PAN/bank account/UAN masked and daily
    pay hidden unless the caller is the owner Administrator. Not cached
    (data_cache): an unmasked view is logged every time, like the website's
    profile page, and a cached answer would skip the log."""
    if hr_scope_denied(emp_id):
        return jsonify({"ok": False, "msg": "Not found: that employee isn't in your team."}), 404
    from .manage import employee_profile_context
    clearance = _token_role() in ("admin", "superadmin")
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        ctx = employee_profile_context(cursor, emp_id, clearance)
        if ctx is None:
            return jsonify({"ok": False, "msg": "Not found: no such employee."}), 404
        cursor.execute("SELECT manager_id, work_lat, work_lon, COALESCE(access_role, '') "
                       "FROM employees WHERE employee_id=%s", (emp_id,))
        extra = cursor.fetchone() or (None, None, None, "")
    finally:
        cursor.close()
        db.close()
    if clearance:
        from flask import g as _g
        log_security_event("data.reveal", "Admin viewed unmasked PII on employee profile (app)",
                           level="WARNING", identifier=getattr(_g, "api_user", None),
                           resource_type="employee_profile", resource_id=emp_id)
    e = ctx["emp"]
    att = ctx["att"] or (0, 0, 0, 0, 0)
    payroll_view = clearance or can_access("payroll", "view", role=_token_role())
    return jsonify({"ok": True, "employee": {
        "employee_id": e[0], "name": e[1], "email": decrypt_pii(e[2]), "role": e[3],
        "phone": decrypt_pii(e[4]), "gender": e[5], "dob": _iso(e[6]), "blood_group": e[7],
        "date_of_joining": _iso(e[8]), "department": e[9], "manager_name": e[10], "manager_id": extra[0],
        "work_mode": e[11] or "office", "work_lat": extra[1], "work_lon": extra[2],
        "address": e[12], "city": e[13], "state": e[14], "pincode": e[15],
        "ec_name": e[16], "ec_phone": e[17], "ec_rel": e[18],
        "aadhar_number": e[19], "pan_number": e[20], "bank_name": e[21], "bank_account": e[22],
        "bank_ifsc": e[23], "uan_number": e[24], "about_me": e[25], "has_photo": bool(e[26]),
        "shift_id": e[27], "shift_name": ctx["shift_name"], "has_access_role": bool(extra[3]),
        "assigned_hr": ctx["assigned_hr"], "assigned_hr_label": ctx["assigned_hr_label"],
        "salary_per_day": (float(amount(ctx["salary_per_day"])) if ctx["salary_per_day"] is not None
                           and payroll_view else None),
        "salary_hidden": bool(ctx["salary_hidden"]) or (ctx["salary_per_day"] is not None and not payroll_view),
    }, "month": {
        "days": int(att[0] or 0), "present": int(att[1] or 0), "absent": int(att[2] or 0),
        "late": int(att[3] or 0), "half_days": int(att[4] or 0),
    }, "recent_attendance": [
        {"date": _iso(r[0]), "login_time": _iso(r[1]), "logout_time": _iso(r[2]), "status": r[3],
         "attendance_type": r[4]} for r in ctx["recent_att"]
    ], "leave_used": [{"type": r[0] or "Leave", "days": int(r[1] or 0)} for r in ctx["leave_used"]],
        "pending_leaves": int(ctx["pending_leaves"] or 0), "open_tickets": int(ctx["open_tickets"] or 0),
        "pii_masked": not clearance})


@employees_bp.route("/api/employees/form_options", methods=["GET"])
@api_required
@api_require_access("employees", "edit")
def api_employee_form_options():
    """The pickers on the app's Add / Edit Employee form, as the website's
    form fills them: departments, shifts, possible managers (the caller's
    team), the HRs an employee can be assigned to (not offered to an HR,
    who can't reassign), and whether the monthly salary can be set (Payroll
    edit access)."""
    from blueprints.hr_team import hr_choices
    from utils.auth import HR_ROLE
    role = _token_role()
    _scope, _scope_args = hr_scope_column(alias="e")
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        cursor.execute("SELECT DISTINCT department FROM employees WHERE department IS NOT NULL "
                       "AND department <> '' ORDER BY department")
        departments = [r[0] for r in cursor.fetchall()]
        cursor.execute("SELECT id, name, start_time, end_time FROM shifts ORDER BY name")
        shifts = [{"id": r[0], "name": r[1], "start_time": _iso(r[2]), "end_time": _iso(r[3])}
                  for r in cursor.fetchall()]
        cursor.execute(f"SELECT e.employee_id, e.name FROM employees e "  # nosec B608 -- fixed fragment
                       f"WHERE COALESCE(e.is_active, 1) = 1 {_scope} ORDER BY e.name", _scope_args)
        managers = [{"employee_id": r[0], "name": r[1]} for r in cursor.fetchall()]
        can_reassign = role != HR_ROLE
        hrs = [{"username": u, "label": lbl} for u, lbl in hr_choices(cursor)] if can_reassign else []
    finally:
        cursor.close()
        db.close()
    return jsonify({"ok": True, "departments": departments, "shifts": shifts, "managers": managers,
                    "hr_options": hrs, "can_reassign_hr": can_reassign,
                    "can_set_salary": can_access("payroll", "edit", role=role),
                    "work_modes": [{"value": "office", "label": "Office"},
                                   {"value": "wfh", "label": "Work from home"}]})


@employees_bp.route("/api/employees/<emp_id>", methods=["PUT"])
@api_required
@api_require_access("employees", "edit")   # as the website's edit_employee
def api_edit_employee(emp_id):
    """The website's Edit Employee for the app, through the same
    save_employee_edit(): only the fields sent change (older app versions
    send name, email, role and date_of_joining), with the same rules on
    team, sign-in email and assigned HR."""
    if hr_scope_denied(emp_id):
        return jsonify({"ok": False, "msg": "Access denied: that employee isn't in your team."}), 403
    data = request.get_json() or {}
    name = data.get("name", "").strip()
    email = data.get("email", "").strip() or None
    role = data.get("role", "").strip() or None
    date_of_joining = data.get("date_of_joining", "").strip() or None
    if not name:
        return jsonify({"ok": False, "msg": "name required"}), 400
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT name, email, role, date_of_joining FROM employees WHERE employee_id=%s", (emp_id,))
    _prev_row = cursor.fetchone()
    _before = dict(zip(("name", "email", "role", "date_of_joining"), _prev_row)) if _prev_row else {}
    _before["email"] = decrypt_pii(_before.get("email"))
    _enc_email, _email_bidx = encrypt_contact("email", email)
    # As the website's edit_employee: the email decides who receives reset
    # links and login codes, so a protected one stays put and every change
    # is audited and told to the old address (security review 2026-12-16).
    cursor.execute("SELECT email, email_bidx FROM employees WHERE employee_id=%s", (emp_id,))
    _old_email_row = cursor.fetchone()
    _email_changed = bool(_old_email_row) and (_old_email_row[1] or None) != (_email_bidx or None)
    _email_refused = employee_email_change_refused(emp_id) if _email_changed else None
    if _email_refused:
        cursor.close()
        db.close()
        log_security_event("access.denied", "Non-owner tried to change a protected sign-in email",
                           level="WARNING", identifier=g.get("api_user"), target=emp_id,
                           reason=_email_refused)
        return jsonify({"ok": False, "msg": "Only the Administrator can change this person's email."}), 403
    cursor.execute(
        "UPDATE employees SET name=%s, email=%s, email_bidx=%s, role=%s, date_of_joining=%s WHERE employee_id=%s",
        (name, _enc_email, _email_bidx, role, date_of_joining, emp_id)
    )
    db.commit()
    if _email_changed:
        _audit("change_employee_email", "employees", emp_id, "sign-in email changed")
    cursor.close()
    db.close()
    if _email_changed:
        from .manage import _notify_old_email
        _notify_old_email(_old_email_row[0], name)
    if _prev_row:
        audit_changes("update_employee", "employees", emp_id, _before,
                      {"name": name, "email": email, "date_of_joining": date_of_joining}, hidden=("email",))
        audit_changes("update_employee_role", "employees", emp_id, _before, {"role": role})
    return jsonify({"ok": True, "msg": "Employee updated."})


@employees_bp.route("/api/employees/<emp_id>/photo", methods=["POST"])
@api_required
@api_require_access("employees", "edit")   # as the website's update_employee_photo
@limiter.limit("20 per minute")
def api_update_employee_photo(emp_id):
    if hr_scope_denied(emp_id) or own_record_denied(emp_id):
        return jsonify({"ok": False, "msg": "Access denied: you can't change this employee's photo."}), 403
    """The app's Staff screen setting an employee's face photo. It used to
    post to /api/employee/photo, which changes the photo of the token's OWN
    employee record and ignores which employee was meant: for an owner admin
    with a linked profile that replaced the admin's photo. The face is
    checked before anything is written, so a rejected photo never replaces
    the one on file."""
    file = request.files.get("photo") or request.files.get("face")
    if not file or not file.filename:
        return jsonify({"ok": False, "msg": "No photo provided."}), 400
    ok, err = _validate_image_file(file, person_photo=True)
    if not ok:
        return jsonify({"ok": False, "msg": err}), 400
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        cursor.execute("SELECT 1 FROM employees WHERE employee_id=%s", (emp_id,))
        if not cursor.fetchone():
            return jsonify({"ok": False, "msg": "Employee not found."}), 404
        if _face_recognition_available:
            file.stream.seek(0)
            if not face_recognition.face_locations(detection_array(file.stream)):
                return jsonify({"ok": False, "msg": "No face found in the photo. Use a clear, front-facing photo."}), 400
            file.stream.seek(0)
        filepath = face_photo_path(emp_id)
        save_upload(file, filepath)
        cursor.execute("UPDATE employees SET face_image=%s WHERE employee_id=%s", (filepath, emp_id))
        db.commit()
    finally:
        cursor.close()
        db.close()
    _audit("update_employee_photo", "employees", emp_id, "photo updated from the mobile app")
    return jsonify({"ok": True, "msg": "Photo updated."})


@employees_bp.route("/api/employees/<emp_id>", methods=["DELETE"])
@api_required
@api_require_access("employees", "edit")   # as the website's delete_employee
def api_delete_employee(emp_id):
    if hr_scope_denied(emp_id):
        return jsonify({"ok": False, "msg": "Access denied: that employee isn't in your team."}), 403
    if own_record_denied(emp_id):   # as the website: nobody below the owner deletes their own record
        return jsonify({"ok": False, "msg": "You can't delete your own employee record."}), 403
    """Bearer-token twin of delete_employee() above -- same
    transaction-wrapped multi-table delete (all-or-nothing, and files are
    only removed AFTER the DB transaction actually commits, not before)
    and the same _audit() call, so a deletion made from the mobile app
    leaves an identical trail to one made from the web admin UI instead
    of a silent, unaudited, non-atomic one."""
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        with transaction(db):
            result = employee_delete.delete_employee(cursor, emp_id, actor=getattr(g, "api_user", "") or "")
    except employee_delete.HasAdministratorLogin:
        return jsonify({"ok": False, "msg": f"'{emp_id}' has an Administrator login. Remove their "
                                            "Administrator access first, then delete the employee."}), 409
    except Exception:
        app_log.warning("api_delete_employee failed mid-transaction for %s, rolled back", emp_id, exc_info=True)
        return jsonify({"ok": False, "msg": f"Failed to delete employee '{emp_id}'; no changes were made."}), 500
    finally:
        cursor.close()
        db.close()
    if result is None:
        return jsonify({"ok": False, "msg": "Employee not found"}), 404
    files = employee_delete.remove_files(result["files"])
    _audit("delete_employee", "employees", emp_id,
           f"Employee {emp_id} permanently deleted via API ({result['rows']} rows, {files} files)")
    return jsonify({"ok": True, "msg": f"Employee '{emp_id}' deleted."})


@employees_bp.route("/api/org_chart", methods=["GET"])
@api_required
@api_require_access("employees")
@data_cache("employees")
def api_org_chart():
    """Bearer-token twin of blueprints/admin_views.py's api_org_chart_data()
    -- same manager_id-based tree, same shape -- so mobile's Organization
    Chart screen can show real reporting lines instead of falling back to a
    flat department grouping (the only option before this existed). Kept
    as its own route/name (not a second decorator on api_org_chart_data
    itself) since that route is session-only (@admin_required) and already
    serves the web org-chart page at that exact path."""
    dept_filter = request.args.get("dept", "")
    company_id_raw = request.args.get("company_id", "").strip()
    db = get_db_connection()
    cursor = db.cursor()
    query = """
        SELECT e.employee_id, e.name, e.role, e.department,
               e.manager_id, e.face_image
        FROM employees e
        WHERE COALESCE(e.is_active, 1) = 1
    """
    params = []
    # Mobile has no company switcher yet, so this mirrors the web route's
    # own "no active company selected" case (session.get("active_company_id")
    # falsy -> unscoped) rather than guessing a company. Once mobile gains a
    # switcher it can pass ?company_id= to scope the tree the same way web does.
    if company_id_raw.isdigit():
        query += " AND e.company_id = %s"
        params.append(int(company_id_raw))
    if dept_filter:
        query += " AND e.department = %s"
        params.append(dept_filter)
    query += " ORDER BY e.name"
    cursor.execute(query, params)
    rows = cursor.fetchall()
    cursor.close()
    db.close()

    emp_map = {}
    for r in rows:
        emp_map[r[0]] = {
            "id": r[0],
            "name": r[1],
            "role": r[2] or "Employee",
            "department": r[3] or "",
            "manager_id": r[4],
            "has_photo": bool(r[5] and os.path.exists(r[5])),
            "children": [],
        }

    roots = []
    for emp in emp_map.values():
        mid = emp["manager_id"]
        if mid and mid in emp_map and mid != emp["id"]:
            emp_map[mid]["children"].append(emp)
        else:
            roots.append(emp)

    def sort_tree(node):
        node["children"].sort(key=lambda x: x["name"])
        for child in node["children"]:
            sort_tree(child)
        return node

    roots.sort(key=lambda x: x["name"])
    tree = [sort_tree(r) for r in roots]
    return jsonify({"ok": True, "tree": tree, "total": len(emp_map)})
