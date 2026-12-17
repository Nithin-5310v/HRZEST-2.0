# -*- coding: utf-8 -*-
"""Payroll blueprint -- salary, payslips, payroll settings, reports.

Migrated from app.py (25 routes: the 23 the manifest listed, plus two
companion POST handlers the original manifest comment collapsed into their
GET counterparts -- /api/salary_config POST and /api/email_config POST are
separate functions, not the same one handling both methods). Extracted
build_salary_slip_html/compute_salary_entry into utils/salary_utils.py as
part of this move rather than importing them back from app.py, which would
have created a real circular import between this blueprint and the module
that registers it.
"""
import datetime
import calendar
import io as _io
import openpyxl
from markupsafe import escape
from utils.csp import trusted_html
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from flask import (
    Blueprint, request, session, redirect, jsonify, render_template,
    flash, current_app, g,
)

from database import get_db_connection
from utils.csv_export import spreadsheet_safe
from extensions import app_log, limiter, log_security_event
from utils.auth import (
    admin_required, employee_required, api_required, enforce_ownership, role_required, api_role_required, require_access,
    email_settings_step_up_valid, any_user_required, api_require_access, employee_api_required,
)
from utils.helpers import (
    tpath, _audit, decrypt_pii, encrypt_pii, get_pending_counts, get_company_settings, company_today, coerce_datetime,
    hr_scope_column, int_param, parse_finite_float, encrypt_amount, amount, self_service_emp_id, csp_nonce, csp_nonce_attr,
    audit_changes, audit_read, hr_scope_denied, own_record_denied,
)
from utils.email_utils import get_email_config, send_email_smtp, _mask_email
from utils.attendance_utils import (
    get_working_days, fetch_holidays_set, get_billable_past_days, infer_type_legacy,
    standard_working_days_per_month,
)
# build_salary_slip_html stays importable from here for existing callers.
from utils.salary_utils import (  # noqa: F401
    build_salary_slip_html,
    compute_salary_entry, PAYROLL_CONFIG_SQL, payroll_config_from_row,
    apply_statutory_deductions, pct_label,
)
import utils.config as cfg
import utils.professional_tax as professional_tax
from utils import overtime as ot
from utils import payslip as payslip_doc
from utils.data_cache import data_cache

payroll_bp = Blueprint("payroll", __name__)


@payroll_bp.route("/view_salary")
@admin_required
@require_access("payroll", "view")
@limiter.limit("10 per minute")
def view_salary():
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    active_cid = session.get("active_company_id")
    if active_cid:
        cursor.execute("""
            SELECT e.employee_id, e.name, s.salary_per_day, e.role, s.last_revised,
                   COALESCE(e.phone,''), COALESCE(e.email,'')
            FROM employees e
            LEFT JOIN salary_config s ON e.employee_id = s.employee_id
            WHERE e.company_id = %s
            ORDER BY e.name
        """, (active_cid,))
    else:
        cursor.execute("""
            SELECT e.employee_id, e.name, s.salary_per_day, e.role, s.last_revised,
                   COALESCE(e.phone,''), COALESCE(e.email,'')
            FROM employees e
            LEFT JOIN salary_config s ON e.employee_id = s.employee_id
            ORDER BY e.name
        """)
    data = [(r[0], r[1], amount(r[2])) + tuple(r[3:]) for r in cursor.fetchall()]
    cursor.close()
    db.close()
    audit_read("view_salary_list", "salary_config", None, employees=len(data))
    return render_template("salary.html", salaries=data, active_nav="salary")


# The highest daily rate a save accepts: a typo guard (10,00,000 a day), not
# a pay policy.
_MAX_DAILY_SALARY = 1_000_000


def _check_salary_change(emp_id, salary, hike_date=None):
    """(daily_rate, None) or (None, "Validation error: ...") for a salary
    save -- the website's /update_salary and the app's POST
    /api/salary_config share it: the employee must exist, the daily rate be
    a number above 0 (up to _MAX_DAILY_SALARY), and a revision date, when
    given, a real date."""
    import math
    emp_id = str(emp_id or "").strip()
    if not emp_id:
        return None, "Validation error: choose an employee."
    try:
        value = float(str(salary).strip())
    except (TypeError, ValueError):
        return None, "Validation error: the daily salary must be a number."
    if not math.isfinite(value) or value <= 0:
        return None, "Validation error: the daily salary must be more than 0."
    if value > _MAX_DAILY_SALARY:
        return None, "Validation error: the daily salary looks too high -- check the amount."
    if hike_date:
        try:
            datetime.date.fromisoformat(str(hike_date))
        except ValueError:
            return None, "Validation error: the revision date must look like 2026-04-01."
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        cursor.execute("SELECT 1 FROM employees WHERE employee_id=%s", (emp_id,))
        if not cursor.fetchone():
            return None, "Not found: no such employee."
    finally:
        cursor.close()
        db.close()
    return round(value, 2), None


@payroll_bp.route("/update_salary", methods=["POST"])
@admin_required
@require_access("payroll", "edit")
@limiter.limit("20 per minute")
def update_salary():
    from decimal import Decimal, InvalidOperation
    emp_id = request.form.get("emp_id", "").strip()
    salary = request.form.get("salary", "").strip()
    hike_date = request.form.get("hike_date") or None
    if not emp_id:
        flash("Employee ID is required.", "error")
        return redirect(tpath("/settings?tab=salary"))
    try:
        salary_dec = Decimal(salary)
        if not salary_dec.is_finite() or salary_dec < 0:
            raise ValueError("negative or non-finite")
    except (InvalidOperation, ValueError):
        flash("Salary must be a valid non-negative number.", "error")
        return redirect(tpath("/settings?tab=salary"))
    # Team scope, and no self-raise for anyone below the owner (security
    # review 2026-11-20).
    if session.get("admin_role") not in ("admin", "superadmin") and (
            hr_scope_denied(emp_id) or emp_id == session.get("admin_username")):
        flash("You can't change this salary.", "error")
        return redirect(tpath("/settings?tab=salary"))
    salary, problem = _check_salary_change(emp_id, salary, hike_date)
    if problem:
        flash(problem.split(": ", 1)[-1], "error")
        return redirect(tpath("/settings?tab=salary"))
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT 1 FROM employees WHERE employee_id=%s", (emp_id,))
    if not cursor.fetchone():
        cursor.close()
        db.close()
        flash("Employee not found.", "error")
        return redirect(tpath("/settings?tab=salary"))
    cursor.execute("SELECT salary_per_day, last_revised FROM salary_config WHERE employee_id=%s", (emp_id,))
    prev = cursor.fetchone()
    before = {"salary_per_day": amount(prev[0]), "last_revised": prev[1]} if prev else {}
    if prev:
        cursor.execute(
            "UPDATE salary_config SET salary_per_day=%s, last_revised=%s WHERE employee_id=%s",
            (encrypt_amount(salary), hike_date or company_today(), emp_id)
        )
    else:
        cursor.execute(
            "INSERT INTO salary_config (employee_id, salary_per_day, last_revised) VALUES (%s,%s,%s)",
            (emp_id, encrypt_amount(salary), hike_date or company_today())
        )
    db.commit()
    cursor.close()
    db.close()
    # Pay is encrypted at rest: the log says it changed, never the amount.
    audit_changes("update_salary", "salary_config", emp_id, before,
                  {"salary_per_day": amount(salary), "last_revised": hike_date or company_today()},
                  hidden=("salary_per_day",))
    return redirect(tpath("/settings?tab=salary"))

# ---------------- MONTHLY ATTENDANCE REPORT ----------------


def compute_salary_data_for_month(year, month, active_cid=None, employee_ids=None):
    """Assemble the full per-employee salary_data list for one month --
    shared by salary_report() below and blueprints/disbursement.py's
    payout preparation, so disbursement amounts are guaranteed identical
    to what the salary report shows rather than a second, potentially
    drifting reimplementation. Returns a list of compute_salary_entry()
    dicts with apply_statutory_deductions() applied -- the one net-pay
    calculation (QA BUG-05): 'net' is what is paid and what every payslip
    and screen shows -- each additionally carrying 'email'/'role'/'phone'/
    'department'.

    employee_ids (optional): restrict to just this list of employee_ids --
    added for blueprints/hr_dashboard.py's HR-scoped payroll report, which
    needs the exact same computation as the company-wide report but only
    for an HR session's assigned employees. None (the default) keeps every
    existing call site's behavior unchanged."""
    db = get_db_connection()
    cursor = db.cursor(buffered=True)

    _where = "WHERE 1=1"
    _params = []
    if active_cid:
        _where += " AND e.company_id = %s"
        _params.append(active_cid)
    if employee_ids is not None:
        _where += " AND e.employee_id = ANY(%s)"
        _params.append(list(employee_ids))
    cursor.execute(f"""
        SELECT e.employee_id, e.name, e.email, s.salary_per_day,
               COALESCE(e.role,''), COALESCE(e.phone,''),
               s.monthly_ctc, s.basic_pct, COALESCE(e.department,''), e.gender,
               sh.start_time, sh.end_time
        FROM employees e
        LEFT JOIN salary_config s ON e.employee_id = s.employee_id
        LEFT JOIN shifts sh ON sh.id = e.shift_id
        {_where}
        ORDER BY e.name
    """, _params)  # nosec B608 -- _where is built from fixed literals gated by active_cid/employee_ids booleans, never user input
    employees = cursor.fetchall()

    _, last_day = calendar.monthrange(year, month)
    # One employee's payslip or portal card calls this too (QA BUG-05), so
    # read only the requested employees' rows rather than the whole company's.
    _only = " AND employee_id = ANY(%s)" if employee_ids is not None else ""
    _only_args = (list(employee_ids),) if employee_ids is not None else ()
    cursor.execute(f"""
        SELECT employee_id, date, login_time, logout_time, status, logout_status, attendance_type
        FROM attendance
        WHERE date BETWEEN %s AND %s{_only}
    """, (datetime.date(year, month, 1), datetime.date(year, month, last_day)) + _only_args)  # nosec B608 -- _only is a fixed literal

    att_map = {}
    for row in cursor.fetchall():
        att_map.setdefault(row[0], {})[row[1]] = row

    cursor.execute(f"""
        SELECT employee_id, leave_date FROM leave_requests
        WHERE status = 'Approved' AND leave_date BETWEEN %s AND %s{_only}
    """, (datetime.date(year, month, 1), datetime.date(year, month, last_day)) + _only_args)  # nosec B608 -- fixed literal
    leave_map = {}
    for eid, ld in cursor.fetchall():
        leave_map.setdefault(eid, set()).add(ld)

    cursor.execute(PAYROLL_CONFIG_SQL)
    payroll_cfg = payroll_config_from_row(cursor.fetchone())
    cursor.close()
    db.close()

    holidays_set = fetch_holidays_set(year, month)
    billable_past = get_billable_past_days(year, month)
    _standard_days = standard_working_days_per_month()

    # Fetch all incentives for this month in one query
    try:
        db2 = get_db_connection()
        cursor2 = db2.cursor(buffered=True)
        # amount is encrypted (encrypt_amount), so it is summed here, not in SQL.
        cursor2.execute(
            "SELECT employee_id, amount FROM employee_incentives "
            f"WHERE year=%s AND month=%s{_only}",  # nosec B608 -- fixed literal
            (year, month) + _only_args
        )
        incentive_map = {}
        for _eid, _amt in cursor2.fetchall():
            incentive_map[_eid] = incentive_map.get(_eid, 0.0) + float(amount(_amt))
        cursor2.close()
        db2.close()
    except Exception:
        incentive_map = {}

    # Approved overtime pay for the month (utils/overtime.py), unless the
    # company keeps overtime out of salary.
    overtime_map = {}
    try:
        db3 = get_db_connection()
        cursor3 = db3.cursor(buffered=True)
        if ot.settings(cursor3)["pay_in_salary"]:
            cursor3.execute(
                "SELECT employee_id, ot_minutes, ot_pay FROM overtime_records "
                f"WHERE status='Approved' AND date BETWEEN %s AND %s{_only}",  # nosec B608 -- fixed literal
                (datetime.date(year, month, 1), datetime.date(year, month, last_day)) + _only_args)
            for _eid, _mins, _pay in cursor3.fetchall():
                total_m, total_pay = overtime_map.get(_eid, (0, 0.0))
                overtime_map[_eid] = (total_m + int(_mins or 0), total_pay + float(amount(_pay)))
        cursor3.close()
        db3.close()
    except Exception:
        app_log.warning("Overtime pay couldn't be read for %s-%02d", year, month, exc_info=True)
        overtime_map = {}

    # Early logout pay (utils/config.py): read once; each employee's own
    # shift (none assigned = the company's default) sets the hourly rate.
    early_rule = cfg.early_logout_rule()
    salary_data = []
    for (emp_id, name, email, spd, role, phone, monthly_ctc, basic_pct, dept, gender,
         sh_start, sh_end) in employees:
        spd, monthly_ctc, basic_pct = amount(spd), amount(monthly_ctc), amount(basic_pct, 50)
        entry = compute_salary_entry(emp_id, name, spd, att_map, billable_past,
                                     holidays_set=holidays_set,
                                     leave_dates=leave_map.get(emp_id, set()),
                                     shift=(sh_start, sh_end), early_rule=early_rule)
        entry["incentive"] = incentive_map.get(emp_id, 0.0)
        entry["ot_minutes"], entry["overtime"] = overtime_map.get(emp_id, (0, 0.0))
        entry["overtime"] = round(entry["overtime"], 2)
        entry["monthly_ctc"] = float(monthly_ctc)
        entry["basic_pct"] = float(basic_pct)
        # Professional Tax: February's rate, and the women's slabs in a
        # state that has them (Maharashtra). Gender is decrypted only then.
        entry["pay_month"] = month
        if payroll_cfg.get("pt_slabs_women"):
            entry["pt_women_slab"] = professional_tax.is_woman(decrypt_pii(gender))
        apply_statutory_deductions(entry, payroll_cfg, _standard_days)
        entry["email"] = email
        entry["role"] = role
        entry["phone"] = phone
        entry["department"] = dept
        salary_data.append(entry)
    return salary_data


@payroll_bp.route("/salary_report")
@admin_required
@require_access("payroll")
@limiter.limit("10 per minute")
def salary_report():
    year = int_param(request.args.get("year", company_today().year))
    month = int_param(request.args.get("month", company_today().month))

    active_cid = session.get("active_company_id")
    salary_data = compute_salary_data_for_month(year, month, active_cid)

    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(
        "SELECT processed_at, processed_by, email_count FROM payroll_runs WHERE year=%s AND month=%s",
        (year, month)
    )
    lock_row = cursor.fetchone()
    is_locked = lock_row is not None
    lock_info = {"at": coerce_datetime(lock_row[0]), "by": lock_row[1], "count": lock_row[2]} if lock_row else None
    cursor.close()
    db.close()

    months = [(i, datetime.date(year, i, 1).strftime("%B")) for i in range(1, 13)]
    years = list(range(company_today().year - 2, company_today().year + 1))

    email_cfg = get_email_config()
    rules = cfg.salary_rules()
    early = cfg.early_logout_rule()
    # The early-logout rule only counts from the day it was switched on.
    early_since = (early.since.strftime("%d %b %Y")
                   if early.since and early.since > datetime.date(year, month, 1) else "")

    audit_read("view_salary_report", "payroll", f"{year}-{month:02d}", employees=len(salary_data))
    return render_template("salary_report.html",
                           salary_data=salary_data,
                           month_name=datetime.date(year, month, 1).strftime("%B %Y"),
                           year=year, month=month,
                           months=months, years=years,
                           late_rate=pct_label(rules.late_deduction_rate),
                           half_rate=pct_label(rules.half_day_rate),
                           half_min_hours="%g" % (cfg.half_day_min_minutes() / 60),
                           early_on=early.enabled,
                           early_since=early_since,
                           grace_minutes=early.grace_minutes,
                           email_configured=email_cfg is not None,
                           is_locked=is_locked,
                           lock_info=lock_info,
                           active_nav="salary",
                           )


def _build_salary_report_workbook(year, month, active_cid=None):
    """Shared by the session-only /salary_report_export (web, per-company
    when a company is active) and the Bearer /api/payroll/salary_report_export
    (mobile, always schema-wide -- no company switcher there). Returns
    (BytesIO positioned at 0, filename)."""
    # Same figures as the salary report, the payslips and the disbursement
    # (QA BUG-05) -- this used to be its own copy of the calculation.
    salary_data = compute_salary_data_for_month(year, month, active_cid)

    wb = openpyxl.Workbook()
    ws = wb.active
    month_name = datetime.date(year, month, 1).strftime("%B %Y")
    ws.title = f"Salary {month_name}"

    hdr_fill = PatternFill("solid", fgColor="1E3A8A")
    hdr_font = Font(bold=True, color="FFFFFF", size=11)
    alt_fill = PatternFill("solid", fgColor="EFF6FF")
    center = Alignment(horizontal="center", vertical="center")
    thin_side = Side(style="thin", color="CCCCCC")
    thin_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    headers = ["#", "Employee ID", "Name", "Role", "Department",
               "Salary/Day", "Billable Days", "Present", "Absent",
               "Deduction", "Early Logout", "Incentive", "OT Pay", "PF/PT/TDS", "Net Salary"]
    for col, h in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col, value=h)
        cell.fill = hdr_fill
        cell.font = hdr_font
        cell.alignment = center
        cell.border = thin_border

    col_widths = [5, 16, 22, 16, 16, 12, 14, 10, 10, 12, 13, 12, 12, 12, 14]
    for i, w in enumerate(col_widths, 1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w

    for idx, entry in enumerate(salary_data, 1):
        present_days = entry["full_days"] + entry["half_days"] + entry["late_days"]
        row_data = [
            idx, entry["emp_id"], entry["name"], entry["role"], entry["department"],
            entry["spd"], entry["billable"], present_days,
            # Deduction already includes the early-logout pay; its own
            # column shows how much of it that was.
            entry["absent"], entry["attendance_ded"], entry.get("early_ded", 0.0),
            entry["incentive"], entry.get("overtime", 0.0),
            entry["statutory"], entry["net"]
        ]
        fill = alt_fill if idx % 2 == 0 else None
        for col, val in enumerate(row_data, 1):
            cell = ws.cell(row=idx + 1, column=col, value=spreadsheet_safe(val))
            cell.border = thin_border
            cell.alignment = center
            if fill:
                cell.fill = fill

    buf = _io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    filename = f"Salary_Report_{month_name.replace(' ', '_')}.xlsx"
    return buf, filename


_SALARY_XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@payroll_bp.route("/salary_report_export")
@admin_required
@require_access("payroll", "view")
@limiter.limit("10 per minute")
def salary_report_export():
    from flask import send_file
    year = int_param(request.args.get("year", company_today().year))
    month = int_param(request.args.get("month", company_today().month))
    buf, filename = _build_salary_report_workbook(year, month, session.get("active_company_id"))
    audit_read("export_salary_report", "payroll", f"{year}-{month:02d}", format="xlsx")
    return send_file(buf, as_attachment=True, download_name=filename, mimetype=_SALARY_XLSX_MIME)


@payroll_bp.route("/api/payroll/salary_report_export", methods=["GET"])
@api_required
@api_require_access("payroll", "view")   # as the website's salary_report_export
@limiter.limit("10 per minute")
def api_salary_report_export():
    import base64 as _base64
    if _team_ids_for_token() is not None:
        # The workbook covers the whole company; a team-scoped role sees
        # only its own people in the app's report instead.
        return jsonify({"ok": False, "msg": "Access denied: the salary export covers the whole company. "
                        "Ask the company owner for it."}), 403
    year = int_param(request.args.get("year", company_today().year))
    month = int_param(request.args.get("month", company_today().month))
    buf, filename = _build_salary_report_workbook(year, month)
    content_b64 = _base64.b64encode(buf.read()).decode("ascii")
    audit_read("export_salary_report", "payroll", f"{year}-{month:02d}", format="xlsx", via="api")
    return jsonify({"ok": True, "filename": filename, "mime_type": _SALARY_XLSX_MIME,
                    "content_base64": content_b64})


# ---------------- EMAIL CONFIG ----------------

@payroll_bp.route("/email_config", methods=["GET", "POST"])
@role_required("admin")
@limiter.limit("10 per minute")
def email_config():
    # GET used to render this standalone page with the SMTP password
    # decrypted straight into the form's HTML and no step-up gate at all --
    # worse than the ciphertext-leak bug on the /settings copy of this form,
    # since here it was the real plaintext. Retired in favor of the
    # 2FA-gated Email tab; redirecting (rather than deleting the route)
    # keeps the "Setup Email First" link on the salary report page working.
    if request.method == "GET":
        return redirect(tpath("/settings?tab=email"))

    # This POST branch writes the exact same smtp_pass column as the newer,
    # step-up-gated /api/settings/email (blueprints/admin_views.py) -- a
    # security audit found it had been left completely unguarded when the
    # GET side was retired above, letting anyone with a plain admin session
    # bypass the 2FA step-up gate entirely by posting here directly instead
    # (no template links to this POST target anymore -- see templates/
    # salary_report.html, which only GETs it -- so this closes a live but
    # UI-unreachable bypass, not a used flow). Same on-by-default flag
    # (current_app.config["REQUIRE_EMAIL_2FA"]) as every other step-up gate
    # in this codebase.
    if current_app.config["REQUIRE_EMAIL_2FA"] and not email_settings_step_up_valid():
        log_security_event(
            "access.denied", "Email Settings (legacy /email_config) accessed without a valid 2FA step-up",
            level="WARNING", identifier=session.get("admin_username"),
        )
        return jsonify({"ok": False, "msg": "2FA verification required"}), 403

    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    host = request.form["smtp_host"].strip()
    port = int_param(request.form["smtp_port"])
    user = request.form["smtp_user"].strip()
    password = request.form.get("smtp_pass", "").strip()
    from_name = request.form.get("from_name", "HRzest.com").strip()
    from_email = request.form.get("from_email", "").strip() or user

    # A blank or masked password means "leave the stored one unchanged" --
    # previously any save re-encrypted whatever was in the field, and since
    # GET used to prefill that field with ciphertext, an untouched save
    # would silently corrupt the real password into unusable garbage.
    if password and password != "********":
        encrypted_password = encrypt_pii(password)
    else:
        cursor.execute("SELECT smtp_pass FROM email_config ORDER BY id DESC LIMIT 1")
        prev = cursor.fetchone()
        # re-encrypt, not copy: the fetch already decrypted it (database.py)
        encrypted_password = encrypt_pii(decrypt_pii(prev[0])) if prev and prev[0] else ""

    cursor.execute("DELETE FROM email_config")
    cursor.execute(
        "INSERT INTO email_config (smtp_host, smtp_port, smtp_user, smtp_pass, from_name, from_email) VALUES (%s,%s,%s,%s,%s,%s)",
        (host, port, user, encrypted_password, from_name, from_email)
    )
    db.commit()
    cursor.close()
    db.close()
    return redirect(tpath("/settings?tab=email&saved=1"))

# ---------------- SEND SALARY EMAIL (single) ----------------


PAYSLIP_RESEND_MINUTES = 10
_EMP_DETAIL_SQL = """
    SELECT e.employee_id, e.name, e.email, COALESCE(e.role,''), COALESCE(e.department,''), e.date_of_joining,
           COALESCE(e.pan_number,''), COALESCE(e.uan_number,''), COALESCE(e.bank_account,''),
           COALESCE(e.bank_name,'')
    FROM employees e WHERE e.employee_id = ANY(%s)
"""


def _employee_details(cursor, emp_ids):
    """{employee_id: details for the payslip}, PII decrypted."""
    cursor.execute(_EMP_DETAIL_SQL, (list(emp_ids),))
    out = {}
    for eid, name, email, role, dept, joined, pan, uan, acct, bank in cursor.fetchall():
        out[eid] = {"employee_id": eid, "name": name, "email": (decrypt_pii(email) or "").strip(),
                    "designation": role, "department": dept, "joined": joined, "pan": decrypt_pii(pan),
                    "uan": decrypt_pii(uan), "bank_account": decrypt_pii(acct), "bank_name": decrypt_pii(bank)}
    return out


def _payments(cursor, year, month):
    """{employee_id: payment details} from the month's salary disbursement:
    Paid (with date, mode and reference) once the transfer went out,
    Processing while the run is approved, else nothing (not paid yet)."""
    try:
        cursor.execute("""
            SELECT i.employee_id, r.status, COALESCE(r.approved_at, r.prepared_at), i.status, i.payout_reference,
                   i.bank_last4
            FROM salary_disbursement_runs r JOIN salary_disbursement_items i ON i.run_id = r.id
            WHERE r.year=%s AND r.month=%s
        """, (year, month))
        rows = cursor.fetchall()
    except Exception:
        app_log.warning("payslip: disbursement status unavailable", exc_info=True)
        return {}
    out = {}
    for eid, run_status, when, item_status, reference, last4 in rows:
        if item_status == "sent":
            out[eid] = {"status": "Paid", "date": when.strftime("%d %b %Y") if when else "",
                        "mode": "Bank transfer" + (f" (A/c ending {last4})" if last4 else ""),
                        "reference": reference or ""}
        elif run_status in ("approved", "processing", "completed"):
            out[eid] = {"status": "Processing", "date": "", "mode": "Bank transfer", "reference": ""}
    return out


def _payslip_models(year, month, employee_ids=None):
    """{employee_id: payslip model} -- the month's entries from the one
    net-pay calculation (QA BUG-05), with the company's branding, each
    employee's details and the payment status."""
    entries = {e["emp_id"]: e for e in compute_salary_data_for_month(year, month, employee_ids=employee_ids)}
    if not entries:
        return {}
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        details = _employee_details(cursor, entries)
        cursor.execute(PAYROLL_CONFIG_SQL)
        payroll_cfg = payroll_config_from_row(cursor.fetchone())
        payments = _payments(cursor, year, month)
    finally:
        cursor.close()
        db.close()
    company = get_company_settings()
    today = company_today()
    from flask import has_app_context
    app_root = current_app.root_path if has_app_context() else None   # no logo outside a request
    return {eid: payslip_doc.build_model(entry, details.get(eid, {"employee_id": eid, "name": entry.get("name")}),
                                         company, year, month, payroll_cfg=payroll_cfg, payment=payments.get(eid),
                                         app_root=app_root, generated_on=today)
            for eid, entry in entries.items()}


def _payslip_model(emp_id, year, month):
    """(error, model) for one employee's payslip."""
    if not emp_id or not 1 <= int(month) <= 12 or not 2000 <= int(year) <= 2100:
        return "Invalid payslip: choose an employee and a month.", None
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT 1 FROM employees WHERE employee_id=%s", (emp_id,))
    found = cursor.fetchone()
    cursor.close()
    db.close()
    if not found:
        return "Employee not found.", None
    model = _payslip_models(year, month, employee_ids=[emp_id]).get(emp_id)
    return (None, model) if model else ("Employee not found.", None)


def _payslip_email(emp_id, year, month):
    """(error, None) or (None, (email, subject, html body, PDF bytes, file
    name, model)) for one employee's payslip email: the payment message,
    with the payslip attached as a PDF. Shared by the web and mobile-API
    send routes (QA BUG-34)."""
    error, model = _payslip_model(emp_id, year, month)
    if error:
        return error, None
    email = model["employee"]["email"]
    if not email:
        return f"No email address: {model['employee']['name']} has no email on file.", None
    subject, html_body = payslip_doc.payment_email(model)
    return None, (email, subject, html_body, payslip_doc.render_pdf(model), payslip_doc.filename(model), model)


def _log_payslip_email(cursor, emp_id, year, month, status, email="", error=None):
    try:
        cursor.execute("INSERT INTO payslip_emails (employee_id, year, month, status, sent_to, error, sent_by) "
                       "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                       (emp_id, year, month, status, _mask_email(email) if email else None, (error or "")[:300] or None,
                        session.get("admin_username") or getattr(g, "api_user", None)))
    except Exception:
        app_log.warning("payslip: couldn't record the email status", exc_info=True)


def _recently_sent(cursor, emp_id, year, month):
    """When this payslip was emailed in the last few minutes, else None."""
    cursor.execute("SELECT MAX(created_at) FROM payslip_emails WHERE employee_id=%s AND year=%s AND month=%s "
                   "AND status='sent' AND created_at > NOW() - make_interval(mins => %s)",
                   (emp_id, year, month, PAYSLIP_RESEND_MINUTES))
    row = cursor.fetchone()
    return row[0] if row else None


def _send_payslip(emp_id, year, month, config, force=False):
    """Email one payslip -- the payment message with the PDF attached -- and
    record the outcome. Sent only when the mail server accepted it.
    -> (ok, message as "Type: reason" on failure)."""
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        if not force:
            when = _recently_sent(cursor, emp_id, year, month)
            if when:
                return False, (f"Already sent: this payslip was emailed at {when.strftime('%H:%M')}. "
                               f"Wait {PAYSLIP_RESEND_MINUTES} minutes to send it again.")
        error, slip = _payslip_email(emp_id, year, month)
        if error:
            _log_payslip_email(cursor, emp_id, year, month, "failed", error=error)
            db.commit()
            return False, error
        email, subject, html_body, pdf, name, _model = slip
        try:
            send_email_smtp(email, subject, html_body, config, attachment_bytes=pdf, attachment_filename=name)
        except Exception:
            app_log.error("Payslip email failed for %s (%s)", emp_id, _mask_email(email), exc_info=True)
            _log_payslip_email(cursor, emp_id, year, month, "failed", email, "The mail server didn't accept it.")
            db.commit()
            return False, "Email not sent: the mail server didn't accept it. Check Settings -> Email and try again."
        _log_payslip_email(cursor, emp_id, year, month, "sent", email)
        db.commit()
        return True, f"Payslip sent to {_mask_email(email)} as a PDF."
    finally:
        cursor.close()
        db.close()


@payroll_bp.route("/send_salary_email", methods=["POST"])
@admin_required
@require_access("payroll", "edit")   # admin only, like the salary report it belongs to (QA SEC-10)
def send_salary_email():
    emp_id = request.form["emp_id"]
    year = int_param(request.form["year"])
    month = int_param(request.form["month"])

    config = get_email_config()
    if not config:
        return jsonify({"ok": False, "msg": "Email isn't set up: go to Settings -> Email first."})
    if hr_scope_denied(emp_id):
        return jsonify({"ok": False, "msg": "Employee not found."}), 404
    ok, msg = _send_payslip(emp_id, year, month, config, force=request.form.get("force") == "1")
    if ok:
        _audit("send_payslip", "payroll", emp_id, f"{year}-{month:02d} payslip emailed (PDF)")
    return jsonify({"ok": ok, "msg": msg})


# ---------------- SEND ALL SALARY EMAILS ----------------
@payroll_bp.route("/send_all_salary_emails", methods=["POST"])
@admin_required
@require_access("payroll", "edit")
@limiter.limit("5 per minute")
def send_all_salary_emails():
    year = int_param(request.form["year"])
    month = int_param(request.form["month"])

    config = get_email_config()
    if not config:
        return jsonify({"ok": False, "msg": "Email not configured. Go to Email Settings first."})

    # Each employee's own payslip, from the one net-pay calculation (the
    # same figures as the payslip page -- this used to work out its own,
    # without incentives or overtime), attached as a PDF.
    models = _payslip_models(year, month)
    sent = skipped = failed = already = 0
    errors = []
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        for emp_id, model in sorted(models.items(), key=lambda kv: kv[1]["employee"]["name"].lower()):
            name, email = model["employee"]["name"], model["employee"]["email"]
            if not email:
                skipped += 1
                continue
            if _recently_sent(cursor, emp_id, year, month):
                already += 1
                continue
            subject, html_body = payslip_doc.payment_email(model)
            try:
                send_email_smtp(email, subject, html_body, config, attachment_bytes=payslip_doc.render_pdf(model),
                                attachment_filename=payslip_doc.filename(model))
                _log_payslip_email(cursor, emp_id, year, month, "sent", email)
                sent += 1
            except Exception:
                app_log.error("Payslip email failed for %s", emp_id, exc_info=True)
                _log_payslip_email(cursor, emp_id, year, month, "failed", email, "The mail server didn't accept it.")
                failed += 1
                errors.append(f"{name}: the mail server didn't accept it")
            db.commit()
    finally:
        cursor.close()
        db.close()

    if sent > 0:
        try:
            db2 = get_db_connection()
            cur2 = db2.cursor()
            actor = session.get("admin_username", "admin")
            cur2.execute("""
                INSERT INTO payroll_runs (year, month, processed_by, email_count)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (year, month) DO UPDATE SET processed_at=NOW(), processed_by=%s, email_count=%s
            """, (year, month, actor, sent, actor, sent))
            db2.commit()
            cur2.close()
            db2.close()
            _audit("lock_payroll", "payroll_runs", f"{year}-{month:02d}",
                   f"Payroll locked for {year}-{month:02d} after sending {sent} payslips")
        except Exception as _le:
            app_log.warning("Could not record payroll lock for %d-%02d: %s", year, month, _le)

    msg = f"Sent: {sent}, Skipped (no email): {skipped}, Failed: {failed}" + (
        f", Already sent in the last {PAYSLIP_RESEND_MINUTES} minutes: {already}" if already else "")
    if errors:
        msg += " | " + "; ".join(errors[:3])
    return jsonify({"ok": failed == 0, "msg": msg, "locked": sent > 0})

# ---------------- PAYROLL LOCK / UNLOCK ----------------


@payroll_bp.route("/lock_payroll", methods=["POST"])
@admin_required
@require_access("payroll", "edit")
def lock_payroll():
    year = int_param(request.form["year"])
    month = int_param(request.form["month"])
    actor = session.get("admin_username", "admin")
    db = get_db_connection()
    cursor = db.cursor()
    cursor.execute("""
        INSERT INTO payroll_runs (year, month, processed_by, email_count)
        VALUES (%s, %s, %s, 0)
        ON CONFLICT (year, month) DO UPDATE SET processed_at=NOW(), processed_by=%s
    """, (year, month, actor, actor))
    db.commit()
    cursor.close()
    db.close()
    _audit("lock_payroll", "payroll_runs", f"{year}-{month:02d}", f"Manually locked by {actor}")
    return jsonify({"ok": True, "msg": f"Payroll for {year}-{month:02d} locked."})


@payroll_bp.route("/unlock_payroll", methods=["POST"])
@admin_required
@require_access("payroll", "edit")
def unlock_payroll():
    year = int_param(request.form["year"])
    month = int_param(request.form["month"])
    actor = session.get("admin_username", "admin")
    db = get_db_connection()
    cursor = db.cursor()
    cursor.execute("DELETE FROM payroll_runs WHERE year=%s AND month=%s", (year, month))
    db.commit()
    cursor.close()
    db.close()
    _audit("unlock_payroll", "payroll_runs", f"{year}-{month:02d}", f"Unlocked by {actor}")
    return jsonify({"ok": True, "msg": f"Payroll for {year}-{month:02d} unlocked."})


@payroll_bp.route("/api/payroll/lock", methods=["POST"])
@api_required
@api_role_required("admin", "hr")
def api_lock_payroll():
    """Bearer-token twin of lock_payroll()."""
    from flask import g as _g
    data = request.get_json(silent=True) or {}
    try:
        year = int(data.get("year"))
        month = int(data.get("month"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "msg": "year and month are required."}), 400
    actor = _g.api_user
    db = get_db_connection()
    cursor = db.cursor()
    cursor.execute("""
        INSERT INTO payroll_runs (year, month, processed_by, email_count)
        VALUES (%s, %s, %s, 0)
        ON CONFLICT (year, month) DO UPDATE SET processed_at=NOW(), processed_by=%s
    """, (year, month, actor, actor))
    db.commit()
    cursor.close()
    db.close()
    _audit("lock_payroll", "payroll_runs", f"{year}-{month:02d}", f"Locked by {actor} (via mobile)")
    return jsonify({"ok": True, "msg": f"Payroll for {year}-{month:02d} locked."})


@payroll_bp.route("/api/payroll/unlock", methods=["POST"])
@api_required
@api_role_required("admin", "hr")
def api_unlock_payroll():
    """Bearer-token twin of unlock_payroll()."""
    from flask import g as _g
    data = request.get_json(silent=True) or {}
    try:
        year = int(data.get("year"))
        month = int(data.get("month"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "msg": "year and month are required."}), 400
    actor = _g.api_user
    db = get_db_connection()
    cursor = db.cursor()
    cursor.execute("DELETE FROM payroll_runs WHERE year=%s AND month=%s", (year, month))
    db.commit()
    cursor.close()
    db.close()
    _audit("unlock_payroll", "payroll_runs", f"{year}-{month:02d}", f"Unlocked by {actor} (via mobile)")
    return jsonify({"ok": True, "msg": f"Payroll for {year}-{month:02d} unlocked."})


@payroll_bp.route("/api/payroll/status", methods=["GET"])
@api_required
@api_role_required("admin", "hr")
@data_cache("payroll")
def api_payroll_status():
    """Whether a given year/month's payroll run is locked -- lets mobile
    show the same locked/unlocked state the web page's own query drives."""
    try:
        year = int(request.args.get("year"))
        month = int(request.args.get("month"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "msg": "year and month are required."}), 400
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT processed_at, processed_by FROM payroll_runs WHERE year=%s AND month=%s", (year, month))
    row = cursor.fetchone()
    cursor.close()
    db.close()
    return jsonify({
        "ok": True,
        "locked": bool(row),
        "processed_at": row[0].isoformat() if row and row[0] else None,
        "processed_by": row[1] if row else None,
    })


# ---------------- TEST EMAIL ----------------

def payslip_extras(emp_id, year, month):
    """Incentive lines and approved overtime pay for one employee's month:
    the parts of the payslip breakdown compute_salary_data_for_month()
    doesn't itemise. Shared by the website (/my_payslip_summary) and the
    app (/api/employee/salary), so both show the same figures."""
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        try:
            cursor.execute("""
                SELECT ig.title, ei.amount, ei.notes
                FROM employee_incentives ei
                JOIN incentive_goals ig ON ei.goal_id = ig.id
                WHERE ei.employee_id=%s AND ei.year=%s AND ei.month=%s
            """, (emp_id, year, month))
            incentive_details = [{"title": r[0], "amount": float(amount(r[1])), "notes": r[2] or ""}
                                 for r in cursor.fetchall()]
        except Exception:
            db.rollback()
            incentive_details = []
        try:
            cursor.execute(   # ot_pay is encrypted: summed here, not in SQL
                "SELECT ot_pay FROM overtime_records WHERE employee_id=%s "
                "AND EXTRACT(MONTH FROM date)=%s AND EXTRACT(YEAR FROM date)=%s AND status='Approved'",
                (emp_id, month, year)
            )
            ot_pay = round(sum(float(amount(r[0])) for r in cursor.fetchall()), 2)
        except Exception:
            db.rollback()
            ot_pay = 0.0
    finally:
        cursor.close()
        db.close()
    return incentive_details, ot_pay


@payroll_bp.route("/my_payslip_summary/<int:year>/<int:month>")
@any_user_required
def my_payslip_summary(year, month):
    import json as _json
    emp_id = self_service_emp_id()
    if not emp_id:
        return jsonify({"ok": False, "msg": "Not logged in"}), 401
    incentive_details, ot_pay = payslip_extras(emp_id, year, month)

    # The one net-pay calculation, as paid (QA BUG-05). This used to pay
    # late days in full, fix half days at 50%, ignore holidays and leave,
    # deduct a flat 12% "PF" and add overtime. Approved overtime is still
    # reported (ot_pay) but, like the disbursement, not added to net (NV-20).
    rows = compute_salary_data_for_month(year, month, employee_ids=[emp_id])
    e = rows[0] if rows else apply_statutory_deductions({"spd": 0})

    return _json.dumps({
        "salary_per_day": e.get("spd", 0.0),
        "full_days": e.get("full_days", 0), "late_days": e.get("late_days", 0), "half_days": e.get("half_days", 0),
        "full_earn": e.get("full_earn", 0.0), "late_earn": e.get("late_earn", 0.0),
        "late_ded": e.get("late_ded", 0.0), "late_pct": e.get("late_pct", ""),
        "half_earn": e.get("half_earn", 0.0),
        "early_days": e.get("early_days", 0), "early_hours": e.get("early_hours", 0),
        "early_ded": e.get("early_ded", 0.0), "hourly_rate": e.get("hourly_rate", 0.0),
        "gross": e["attendance_earned"], "pf": e["pf"], "pt": e["pt"], "tds": e["tds"],
        "statutory": e["statutory"], "incentive": e.get("incentive", 0.0),
        "incentive_details": incentive_details, "ot_pay": ot_pay, "net": e["net"]
    }), 200, {"Content-Type": "application/json"}


def _attendance_report(emp_id, year, month):
    """One employee's month for the attendance report: the website's
    printable /my_attendance_pdf page and the app's PDF both use it, so the
    two always agree. None if the employee doesn't exist."""
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT employee_id, name, role, email FROM employees WHERE employee_id=%s", (emp_id,))
    emp = cursor.fetchone()

    _, last_day = calendar.monthrange(year, month)
    cursor.execute("""
        SELECT date, login_time, logout_time, status, logout_status, attendance_type
        FROM attendance WHERE employee_id=%s AND date BETWEEN %s AND %s ORDER BY date
    """, (emp_id, datetime.date(year, month, 1), datetime.date(year, month, last_day)))
    monthly_att = cursor.fetchall()
    cursor.close()
    db.close()
    if not emp:
        return None

    billable_past = get_billable_past_days(year, month)
    att_by_date = {r[0]: r for r in monthly_att}
    full_days = half_days = late_days = absent_days = total_sec = 0
    for d in billable_past:
        row = att_by_date.get(d)
        if row:
            _, login_t, logout_t, status, _ls, att_type = row
            final = att_type if att_type else infer_type_legacy(status, login_t, logout_t)
            if final == "Full Day":
                full_days += 1
            elif final == "Late - Full Day":
                late_days += 1
            elif final in ("Half Day", "Present"):
                half_days += 1
            else:
                absent_days += 1
            if login_t and logout_t:
                li = login_t.total_seconds() if hasattr(login_t, "total_seconds") else login_t.hour * \
                    3600 + login_t.minute * 60 + login_t.second
                lo = logout_t.total_seconds() if hasattr(logout_t, "total_seconds") else logout_t.hour * \
                    3600 + logout_t.minute * 60 + logout_t.second
                if lo > li:
                    total_sec += int(lo - li)
        else:
            absent_days += 1

    def fmt(t):
        if t is None:
            return "--"
        if hasattr(t, "strftime"):
            return t.strftime("%H:%M")
        s = int(t.total_seconds())
        return f"{s//3600:02d}:{(s % 3600)//60:02d}"

    rows = []
    for d in sorted(att_by_date.keys()):
        _, lt, lot, ls, _lo, at = att_by_date[d]
        final = at if at else infer_type_legacy(ls, lt, lot)
        rows.append({"date": d, "login": fmt(lt), "logout": fmt(lot), "status": final or "Absent"})

    billable = len(billable_past)
    return {
        "employee_id": emp[0], "name": emp[1], "role": emp[2] or "Employee",
        "month_name": datetime.date(year, month, 1).strftime("%B %Y"), "year": year, "month": month,
        "full_days": full_days, "late_days": late_days, "half_days": half_days, "absent_days": absent_days,
        "pct": round((full_days + late_days + half_days * 0.5) / billable * 100, 1) if billable else 0,
        "total_hours": f"{total_sec//3600}h {(total_sec % 3600)//60}m",
        "rows": rows, "generated": company_today().strftime("%d %b %Y"),
    }


@payroll_bp.route("/my_attendance_pdf")
@employee_required
def my_attendance_pdf():
    emp_id = session["employee_id"]
    year = int_param(request.args.get("year", company_today().year))
    month = int_param(request.args.get("month", company_today().month))
    from utils import attendance_report
    rep = _attendance_report(emp_id, year, month)
    if rep is None:
        return jsonify({"ok": False, "msg": "Not found: no employee record."}), 404
    emp = (rep["employee_id"], rep["name"], rep["role"])
    full_days, late_days, half_days, absent_days = (rep["full_days"], rep["late_days"], rep["half_days"],
                                                    rep["absent_days"])
    pct, total_h, month_name = rep["pct"], rep["total_hours"], rep["month_name"]
    rows_html = ""
    for r in rep["rows"]:
        d, final = r["date"], r["status"]
        color = attendance_report.STATUS_COLOURS.get(final, "#6b7280")
        rows_html += (
            f"<tr><td>{d.strftime('%d %b %Y')}</td><td>{d.strftime('%A')}</td><td>{r['login']}</td>"
            f"<td>{r['logout']}</td><td style='color:{color};font-weight:600;'>{escape(final)}</td></tr>"
        )

    html = f"""<!doctype html><html><head><meta charset="UTF-8">
<title>Attendance Report -- {escape(emp[1])} -- {month_name}</title>
<style{csp_nonce_attr()}>
  body {{ font-family: "Segoe UI", sans-serif; margin: 0; padding: 32px; color: #1e293b; background: white; }}
  .header {{ display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 28px;
             border-bottom: 2px solid #1e3a8a; padding-bottom: 18px; }}
  .title {{ font-size: 22px; font-weight: 700; color: #1e3a8a; }}
  .sub {{ font-size: 13px; color: #64748b; margin-top: 4px; }}
  .meta {{ text-align: right; font-size: 13px; color: #64748b; }}
  .stats {{ display: grid; grid-template-columns: repeat(6, 1fr); gap: 12px; margin-bottom: 24px; }}
  .stat {{ background: #f8fafc; border: 1px solid #dbeafe; border-radius: 10px; padding: 12px; text-align: center; }}
  .stat .n {{ font-size: 24px; font-weight: 700; }}
  .stat .l {{ font-size: 11px; color: #64748b; margin-top: 3px; }}
  .c-green {{ color: #16a34a; }} .c-yellow {{ color: #d97706; }} .c-red {{ color: #dc2626; }} .c-blue {{ color: #2563eb; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th {{ background: #1e3a8a; color: white; padding: 10px 12px; text-align: left; }}
  td {{ padding: 9px 12px; border-bottom: 1px solid #e2e8f0; }}
  tr:last-child td {{ border-bottom: none; }}
  .footer {{ margin-top: 24px; font-size: 11px; color: #94a3b8; text-align: center; }}
  @media print {{ body {{ padding: 16px; }} button {{ display: none; }} }}
</style></head><body>
<div class="header">
  <div><div class="title">Attendance Report</div>
    <div class="sub">{escape(emp[1])} &nbsp;·&nbsp; {escape(emp[0])} &nbsp;·&nbsp; {escape(emp[2] or 'Employee')}</div>
    <div class="sub">{month_name}</div></div>
  <div class="meta">Generated: {company_today().strftime('%d %b %Y')}<br>
    <button type="button" data-on-click="print()" style="margin-top:8px;padding:8px 16px;background:#1e3a8a;color:white;
      border:none;border-radius:8px;cursor:pointer;font-size:13px;">🖨️ Print / Save PDF</button>
  </div>
</div>
<div class="stats">
  <div class="stat"><div class="n c-green">{full_days}</div><div class="l">Full Days</div></div>
  <div class="stat"><div class="n c-yellow">{late_days}</div><div class="l">Late Days</div></div>
  <div class="stat"><div class="n c-yellow">{half_days}</div><div class="l">Half Days</div></div>
  <div class="stat"><div class="n c-red">{absent_days}</div><div class="l">Absent</div></div>
  <div class="stat"><div class="n c-blue">{pct}%</div><div class="l">Attendance</div></div>
  <div class="stat"><div class="n c-blue">{total_h}</div><div class="l">Total Hours</div></div>
</div>
<table><thead><tr><th>Date</th><th>Day</th><th>Login</th><th>Logout</th><th>Status</th></tr></thead>
<tbody>{rows_html}</tbody></table>
<div class="footer">HRzest.com &nbsp;·&nbsp; {escape(emp[1])} &nbsp;·&nbsp; {month_name}</div>
</body></html>"""
    # Built here with every DB value escaped, so its own <style> and style=""
    # attributes are allowed explicitly (security audit P1).
    return trusted_html(html)


def _pay_change_targets(cursor, emp_ids, action):
    """The selected employees a hike or bonus may go to: the session's team,
    and never the caller's own record below the owner -- the rules
    update_salary already has. Without them a payroll role could raise its
    own pay, or pay people outside its team, by posting their IDs."""
    _hr, _hr_args = hr_scope_column()
    cursor.execute(f"SELECT employee_id FROM employees WHERE employee_id = ANY(%s) {_hr}",  # nosec B608 -- fixed fragment
                   (list(emp_ids),) + tuple(_hr_args))
    in_scope = {row[0] for row in cursor.fetchall()}
    allowed = [e for e in dict.fromkeys(emp_ids) if e in in_scope and not own_record_denied(e)]
    refused = len(set(emp_ids)) - len(allowed)
    if refused:
        log_security_event("access.denied", f"{action}: skipped {refused} employee(s) outside this account's reach "
                           "(its own pay, or outside its team)", level="WARNING",
                           identifier=session.get("admin_username"))
        flash(f"{refused} employee(s) skipped: you can't change your own pay or pay outside your team.", "warning")
    return allowed


@payroll_bp.route("/apply_hike", methods=["POST"])
@admin_required
@require_access("payroll", "edit")
@limiter.limit("10 per minute")
def apply_hike():
    q = int_param(request.form.get("quarter", 1))
    yr = int_param(request.form.get("year", company_today().year))
    emp_ids = request.form.getlist("emp_ids")
    if not emp_ids:
        flash("No employees selected.", "error")
        return redirect(tpath(f"/performance?tab=hike&quarter={q}&year={yr}"))

    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    emp_ids = _pay_change_targets(cursor, emp_ids, "apply_hike")
    cursor.execute("SELECT min_rating, max_rating, hike_pct FROM hike_config ORDER BY min_rating DESC")
    bands = cursor.fetchall()

    # Batch-fetch instead of 2 SELECTs per employee -- this is frequently a
    # whole-company action (dozens to hundreds of employees selected at
    # once), so the per-employee round-trips were the dominant cost here.
    cursor.execute(
        "SELECT employee_id, COALESCE(overall_rating,0) FROM performance_reviews "
        "WHERE employee_id = ANY(%s) AND quarter=%s AND year=%s",
        (emp_ids, q, yr)
    )
    ratings = {row[0]: float(row[1]) for row in cursor.fetchall()}

    cursor.execute(
        "SELECT employee_id, monthly_ctc, last_hike_quarter, last_hike_year "
        "FROM salary_config WHERE employee_id = ANY(%s)",
        (emp_ids,)
    )
    salaries = {row[0]: (float(amount(row[1])), row[2], row[3]) for row in cursor.fetchall()}

    today = company_today()
    updated = 0
    hiked = []
    for emp_id in emp_ids:
        rating = ratings.get(emp_id, 0.0)
        if rating == 0:
            continue
        hike_pct = 0.0
        for (mn, mx, hp) in bands:
            if float(mn) <= rating <= float(mx):
                hike_pct = float(hp)
                break
        if hike_pct <= 0:
            continue
        sc = salaries.get(emp_id)
        if not sc or sc[0] == 0:
            continue
        current_ctc, last_hike_q, last_hike_yr = sc
        # Idempotency: skip if this quarter's hike was already applied
        if last_hike_q == q and last_hike_yr == yr:
            continue
        new_ctc = round(current_ctc * (1 + hike_pct / 100), 2)
        new_spd = round(new_ctc / standard_working_days_per_month(), 2)
        # The idempotency guard is repeated in this UPDATE's WHERE clause
        # (not just the Python-level skip above) so it's checked-and-set
        # atomically in one statement -- closes the race where two concurrent
        # apply_hike submissions both read last_hike_quarter != q before
        # either had committed, which would otherwise double-apply the hike.
        cursor.execute(
            "UPDATE salary_config SET monthly_ctc=%s, salary_per_day=%s, last_revised=%s, "
            "last_hike_quarter=%s, last_hike_year=%s "
            "WHERE employee_id=%s AND (last_hike_quarter IS DISTINCT FROM %s OR last_hike_year IS DISTINCT FROM %s)",
            (encrypt_amount(new_ctc), encrypt_amount(new_spd), today, q, yr, emp_id, q, yr)
        )
        if cursor.rowcount:
            updated += 1
            hiked.append((emp_id, current_ctc, new_ctc, hike_pct))

    db.commit()
    cursor.close()
    db.close()
    for emp_id, old_ctc, new_ctc, hike_pct in hiked:
        audit_changes("apply_hike", "salary_config", emp_id, {"monthly_ctc": old_ctc}, {"monthly_ctc": new_ctc},
                      hidden=("monthly_ctc",), hike_pct=hike_pct, quarter=f"Q{q} {yr}")
    flash(f"Hike applied to {updated} employee(s) successfully.", "success")
    return redirect(tpath(f"/performance?tab=hike&quarter={q}&year={yr}"))


@payroll_bp.route("/award_performance_bonus", methods=["POST"])
@admin_required
@require_access("payroll", "edit")
@limiter.limit("10 per minute")
def award_performance_bonus():
    q = int_param(request.form.get("quarter", 1))
    yr = int_param(request.form.get("year", company_today().year))
    emp_ids = request.form.getlist("emp_ids")
    if not emp_ids:
        flash("No employees selected.", "error")
        return redirect(tpath(f"/performance?tab=hike&quarter={q}&year={yr}"))

    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    emp_ids = _pay_change_targets(cursor, emp_ids, "award_performance_bonus")

    cursor.execute("SELECT id FROM incentive_goals WHERE title='Performance Bonus' LIMIT 1")
    row = cursor.fetchone()
    if row:
        goal_id = row[0]
    else:
        cursor.execute(
            "INSERT INTO incentive_goals (title, description, incentive_amount, is_active) VALUES (%s,%s,%s,%s) RETURNING id",
            ("Performance Bonus", "Quarterly performance-based incentive", 0, 1)
        )
        goal_id = cursor.fetchone()[0]
        db.commit()

    cursor.execute("SELECT min_rating, max_rating, incentive_pct FROM hike_config ORDER BY min_rating DESC")
    bands = cursor.fetchall()

    bonus_month = {1: 3, 2: 6, 3: 9, 4: 12}.get(q, q * 3)

    # Same batching approach as apply_hike above -- 3 SELECTs per employee
    # collapsed into 3 SELECTs total, regardless of how many are selected.
    cursor.execute(
        "SELECT employee_id, COALESCE(overall_rating,0) FROM performance_reviews "
        "WHERE employee_id = ANY(%s) AND quarter=%s AND year=%s",
        (emp_ids, q, yr)
    )
    ratings = {row[0]: float(row[1]) for row in cursor.fetchall()}

    cursor.execute(
        "SELECT employee_id, monthly_ctc FROM salary_config WHERE employee_id = ANY(%s)",
        (emp_ids,)
    )
    ctcs = {row[0]: float(amount(row[1])) for row in cursor.fetchall()}

    cursor.execute(
        "SELECT DISTINCT employee_id FROM employee_incentives "
        "WHERE employee_id = ANY(%s) AND goal_id=%s AND month=%s AND year=%s",
        (emp_ids, goal_id, bonus_month, yr)
    )
    already_awarded = {row[0] for row in cursor.fetchall()}

    awarded = 0
    bonuses = []
    for emp_id in emp_ids:
        rating = ratings.get(emp_id, 0.0)
        if rating == 0:
            continue
        inc_pct = 0.0
        for (mn, mx, ip) in bands:
            if float(mn) <= rating <= float(mx):
                inc_pct = float(ip)
                break
        if inc_pct <= 0:
            continue
        ctc = ctcs.get(emp_id, 0.0)
        if ctc == 0:
            continue
        bonus_amount = round(ctc * inc_pct / 100, 2)
        if bonus_amount <= 0:
            continue
        # Skip if this bonus was already awarded for this employee/quarter/year
        # (Python-level fast path). ON CONFLICT DO NOTHING below is the real
        # guard against the race where two concurrent award requests both
        # read "not yet awarded" before either had committed -- it relies on
        # the unique index on (employee_id, goal_id, month, year) created by
        # the incentives_unique_v1 migration in app.py's init_db().
        if emp_id in already_awarded:
            continue
        cursor.execute(
            "INSERT INTO employee_incentives (employee_id, goal_id, month, year, amount, notes) "
            "VALUES (%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (employee_id, goal_id, month, year) DO NOTHING",
            (emp_id, goal_id, bonus_month, yr, encrypt_amount(bonus_amount),
             f"Performance bonus Q{q} {yr} -- Rating: {rating}/5")
        )
        if cursor.rowcount:
            awarded += 1
            bonuses.append((emp_id, bonus_amount, inc_pct, rating))

    db.commit()
    cursor.close()
    db.close()
    for emp_id, bonus_amount, inc_pct, rating in bonuses:
        audit_changes("award_performance_bonus", "employee_incentives", emp_id, {}, {"amount": bonus_amount},
                      hidden=("amount",), incentive_pct=inc_pct, rating=rating, quarter=f"Q{q} {yr}")
    flash(f"Performance bonus awarded to {awarded} employee(s).", "success")
    return redirect(tpath(f"/performance?tab=hike&quarter={q}&year={yr}"))


@payroll_bp.route("/save_hike_config", methods=["POST"])
@admin_required
@require_access("payroll", "edit")
def save_hike_config():
    q = int_param(request.form.get("quarter", 1))
    yr = int_param(request.form.get("year", company_today().year))
    ids = request.form.getlist("band_id")
    labels = request.form.getlist("band_label")
    min_rats = request.form.getlist("band_min")
    max_rats = request.form.getlist("band_max")
    hike_pcts = request.form.getlist("band_hike")
    inc_pcts = request.form.getlist("band_inc")

    n = min(len(ids), len(labels), len(min_rats), len(max_rats), len(hike_pcts), len(inc_pcts))
    if n == 0:
        flash("No band data received.", "error")
        return redirect(tpath(f"/performance?tab=hike&quarter={q}&year={yr}"))

    # The same limits as the form's inputs: ratings are out of 5, and no band
    # pays more than 100% of CTC. Unchecked, any value went straight into
    # every hike and bonus worked out from these bands.
    bands = []
    for i in range(n):
        try:
            band = (labels[i], float(min_rats[i]), float(max_rats[i]), float(hike_pcts[i]), float(inc_pcts[i]),
                    int(ids[i]))
        except (ValueError, TypeError):
            continue
        _label, mn, mx, hike, inc, _bid = band
        if not (0 <= mn <= mx <= 5 and 0 <= hike <= 100 and 0 <= inc <= 100):
            flash("Ratings must be between 0 and 5 (minimum not above maximum), and percentages between 0 and 100.",
                  "error")
            return redirect(tpath(f"/performance?tab=hike&quarter={q}&year={yr}"))
        bands.append(band)

    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT id, label, min_rating, max_rating, hike_pct, incentive_pct FROM hike_config")
    before = {row[0]: row[1:] for row in cursor.fetchall()}
    changed = []
    for label, mn, mx, hike, inc, bid in bands:
        cursor.execute(
            "UPDATE hike_config SET label=%s, min_rating=%s, max_rating=%s, hike_pct=%s, incentive_pct=%s WHERE id=%s",
            (label, mn, mx, hike, inc, bid)
        )
        if cursor.rowcount and bid in before:
            changed.append((bid, before[bid], (label, mn, mx, hike, inc)))
    db.commit()
    cursor.close()
    db.close()
    fields = ("label", "min_rating", "max_rating", "hike_pct", "incentive_pct")
    for bid, old, new in changed:
        old_vals = dict(zip(fields, (old[0],) + tuple(None if v is None else float(v) for v in old[1:])))
        audit_changes("save_hike_config", "hike_config", bid, old_vals, dict(zip(fields, new)))
    flash("Hike band configuration saved.", "success")
    return redirect(tpath(f"/performance?tab=hike&quarter={q}&year={yr}"))


@payroll_bp.route("/api/salary_config", methods=["GET"])
@api_required
@api_require_access("payroll", "view")   # as the website's /view_salary
@limiter.limit("10 per minute")
@data_cache("payroll")
def api_salary_config_get():
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    _hr, _hr_args = hr_scope_column(alias="e")   # a team-scoped role: its own people
    cursor.execute(f"""
        SELECT e.employee_id, e.name, s.salary_per_day
        FROM employees e
        LEFT JOIN salary_config s ON e.employee_id = s.employee_id
        WHERE 1=1 {_hr}
        ORDER BY e.name
    """, _hr_args)  # nosec B608 -- fixed fragment from hr_scope_column
    rows = cursor.fetchall()
    cursor.close()
    db.close()
    return jsonify({"ok": True, "salaries": [
        {"employee_id": r[0], "name": r[1], "salary_per_day": float(amount(r[2]))} for r in rows
    ]})


@payroll_bp.route("/api/salary_config", methods=["POST"])
@api_required
@api_require_access("payroll", "edit")   # as the website's /update_salary
def api_salary_config_post():
    data = request.get_json() or {}
    emp_id = data.get("employee_id")
    salary = data.get("salary_per_day")
    if not emp_id or salary is None:
        return jsonify({"ok": False, "msg": "employee_id and salary_per_day required"}), 400
    # Team scope, and no self-raise for anyone below the owner (as on the
    # website, security review 2026-11-20).
    from utils.helpers import admin_actor
    _me, _role = admin_actor()
    if _role not in ("admin", "superadmin") and (hr_scope_denied(emp_id) or emp_id == _me):
        return jsonify({"ok": False, "msg": "Access denied: you can't change this salary."}), 403
    salary, problem = _check_salary_change(emp_id, salary)
    if problem:
        return jsonify({"ok": False, "msg": problem}), 404 if problem.startswith("Not found") else 400
    enc_salary = encrypt_amount(salary)
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT salary_per_day FROM salary_config WHERE employee_id=%s", (emp_id,))
    prev = cursor.fetchone()
    if prev:
        cursor.execute("UPDATE salary_config SET salary_per_day=%s WHERE employee_id=%s", (enc_salary, emp_id))
    else:
        cursor.execute("INSERT INTO salary_config (employee_id, salary_per_day) VALUES (%s,%s)",
                       (emp_id, enc_salary))
    db.commit()
    cursor.close()
    db.close()
    audit_changes("update_salary", "salary_config", emp_id, {"salary_per_day": amount(prev[0])} if prev else {},
                  {"salary_per_day": amount(salary)}, hidden=("salary_per_day",), via="api")
    return jsonify({"ok": True})


@payroll_bp.route("/api/monthly_report", methods=["GET"])
@api_required
@api_require_access("attendance", "view")
@data_cache("payroll")
def api_monthly_report():
    year = int_param(request.args.get("year", company_today().year))
    month = int_param(request.args.get("month", company_today().month))
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    _scope_sql, _scope_args = hr_scope_column()   # a team-scoped token sees only its team
    cursor.execute(f"SELECT employee_id, name FROM employees WHERE 1=1 {_scope_sql} ORDER BY name",  # nosec B608
                   _scope_args)
    employees = cursor.fetchall()
    _, last_day = calendar.monthrange(year, month)
    cursor.execute("""
        SELECT employee_id, date, login_time, logout_time, status, logout_status, attendance_type
        FROM attendance WHERE date BETWEEN %s AND %s
    """, (datetime.date(year, month, 1), datetime.date(year, month, last_day)))
    att_map = {}
    for row in cursor.fetchall():
        att_map.setdefault(row[0], {})[row[1]] = row
    cursor.close()
    db.close()
    holidays = fetch_holidays_set(year, month)
    working_days = get_working_days(year, month)
    today = company_today()
    report = []
    for emp_id, name in employees:
        emp_att = att_map.get(emp_id, {})
        full_days = half_days = late_days = absent = 0
        for d in working_days:
            if d > today or d in holidays:
                continue
            row = emp_att.get(d)
            if row:
                _, _, login_t, logout_t, status, _logout_status, att_type = row
                final = att_type if att_type else infer_type_legacy(status, login_t, logout_t)
                if final in ("Full Day", "Approved Leave"):
                    full_days += 1
                elif final == "Late - Full Day":
                    late_days += 1
                elif final in ("Half Day", "Present"):
                    half_days += 1
                else:
                    absent += 1
            else:
                absent += 1
        billable = len([d for d in working_days if d <= today and d not in holidays])
        present_equiv = full_days + late_days + half_days * 0.5
        pct = round(present_equiv / billable * 100, 1) if billable > 0 else 0
        report.append({"employee_id": emp_id, "name": name, "full_days": full_days,
                       "half_days": half_days, "late_days": late_days, "absent": absent,
                       "billable": billable, "pct": pct})
    return jsonify({"ok": True, "report": report,
                    "month_name": datetime.date(year, month, 1).strftime("%B %Y"),
                    "year": year, "month": month,
                    "holiday_count": len(holidays),
                    "total_working": len([d for d in working_days if d <= today and d not in holidays])})


def _team_ids_for_token():
    """The employee_ids a team-scoped admin caller may see, or None for a
    whole-company role (owner, or a role whose data scope is 'company')."""
    from utils.helpers.scoping import team_scope_active
    if not team_scope_active():
        return None
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        _hr, _hr_args = hr_scope_column()
        cursor.execute(f"SELECT employee_id FROM employees WHERE 1=1 {_hr}", _hr_args)  # nosec B608
        return [r[0] for r in cursor.fetchall()]
    finally:
        cursor.close()
        db.close()


@payroll_bp.route("/api/salary_report", methods=["GET"])
@api_required
# Roles & Access, as the website's Salary Report (require_access "payroll"):
# HR and custom roles with Payroll access can open it in the app, a
# team-scoped role for its own people only (like the HR dashboard's report).
@api_require_access("payroll")
@limiter.limit("10 per minute")
def api_salary_report():
    year = int_param(request.args.get("year", company_today().year))
    month = int_param(request.args.get("month", company_today().month))
    # Same computation as the web salary report and disbursement (QA BUG-34).
    salary_data = compute_salary_data_for_month(year, month, employee_ids=_team_ids_for_token())
    audit_read("view_salary_report", "payroll", f"{year}-{month:02d}", employees=len(salary_data), via="api")
    return jsonify({"ok": True, "salary_data": salary_data,
                    "month_name": datetime.date(year, month, 1).strftime("%B %Y"),
                    "year": year, "month": month})


@payroll_bp.route("/api/send_salary_email", methods=["POST"])
@api_required
@api_require_access("payroll", "edit")   # as the website's send_salary_email (QA SEC-10)
def api_send_salary_email():
    data = request.get_json() or {}
    emp_id = data.get("emp_id")
    if hr_scope_denied(emp_id):
        return jsonify({"ok": False, "msg": "Access denied: that employee isn't in your team."}), 403
    year = int_param(data.get("year", company_today().year))
    month = int_param(data.get("month", company_today().month))
    config = get_email_config()
    if not config:
        return jsonify({"ok": False, "msg": "Email isn't set up: go to Settings -> Email first."})
    ok, msg = _send_payslip(emp_id, year, month, config, force=bool(data.get("force")))
    if ok:
        _audit("send_payslip", "payroll", emp_id, f"{year}-{month:02d} payslip emailed (PDF, app)")
    return jsonify({"ok": ok, "msg": msg})


@payroll_bp.route("/view_payslip/<emp_id>/<int:year>/<int:month>")
@any_user_required
def view_payslip(emp_id, year, month):
    # emp_id is a raw URL parameter -- this is exactly the BOLA/IDOR shape
    # (a valid session trying to view a DIFFERENT employee's salary data by
    # editing the URL). enforce_ownership() logs any denial at ERROR, which
    # feeds the alerting webhook (utils/alerts.py), not just the log stream.
    if not enforce_ownership(emp_id, "payslip", f"{year}-{month:02d}"):
        return redirect(tpath("/login"))
    # enforce_ownership() grants any admin-side session a bypass regardless
    # of role -- too broad for this route specifically, since it renders
    # plaintext PAN/UAN/bank account details. Restrict the non-owner
    # (i.e. admin) path to the "admin" role; the employee's own session
    # viewing their own payslip already passed the ownership check above
    # and is unaffected by this.
    if session.get("admin_logged_in") and session.get("admin_role", "admin") != "admin":
        log_security_event(
            "access.denied", "Non-admin role attempted to view an employee payslip",
            level="ERROR", identifier=session.get("admin_username"),
            resource_type="payslip", resource_id=f"{emp_id}:{year}-{month:02d}",
        )
        return redirect(tpath("/login"))
    html = _render_payslip_html(emp_id, year, month)
    if session.get("admin_logged_in") and isinstance(html, str):
        audit_read("view_payslip", "payroll", f"{emp_id}:{year}-{month:02d}")
    # build_salary_slip_html() escapes every employee value; its style=""
    # attributes are allowed explicitly (security review 2026-11-20).
    return trusted_html(html) if isinstance(html, str) else html


def _render_payslip_html(emp_id, year, month, download_url=None):
    """The payslip page (utils/payslip.py's layout) -- shared with
    blueprints/hr_dashboard.py's HR-only payslip route. Callers are
    responsible for their own ownership/role guard before calling this --
    it does none itself."""
    error, model = _payslip_model(emp_id, year, month)
    if error:
        return error, 404
    if download_url is None:
        download_url = tpath(f"/download_payslip/{emp_id}/{year}/{month}")
    return payslip_doc.render_html(model, style_nonce=csp_nonce(), download_url=download_url)


def payslip_pdf_response(emp_id, year, month):
    """The payslip as a PDF download (application/pdf, never cached)."""
    from flask import Response
    error, model = _payslip_model(emp_id, year, month)
    if error:
        return error, 404
    return Response(payslip_doc.render_pdf(model), mimetype="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="{payslip_doc.filename(model)}"',
        "Cache-Control": "no-store, private",
    })


@payroll_bp.route("/download_payslip/<emp_id>/<int:year>/<int:month>")
@any_user_required
def download_payslip(emp_id, year, month):
    # Same IDOR/role guard as view_payslip() above, checked here in full:
    # this route renders through _render_payslip_html(), which has none.
    if not enforce_ownership(emp_id, "payslip", f"{year}-{month:02d}"):
        return redirect(tpath("/login"))
    if session.get("admin_logged_in") and session.get("admin_role", "admin") != "admin":
        log_security_event(
            "access.denied", "Non-admin role attempted to download an employee payslip",
            level="ERROR", identifier=session.get("admin_username"),
            resource_type="payslip", resource_id=f"{emp_id}:{year}-{month:02d}",
        )
        return redirect(tpath("/login"))
    resp = payslip_pdf_response(emp_id, year, month)
    if session.get("admin_logged_in") and not isinstance(resp, tuple):
        audit_read("download_payslip", "payroll", f"{emp_id}:{year}-{month:02d}")
    return resp


@payroll_bp.route("/api/employee/payslip_pdf")
@employee_api_required
@limiter.limit("20 per minute")
def api_employee_payslip_pdf():
    """The signed-in employee's own payslip PDF, for the mobile app's
    Download PDF button. Always the token's own employee -- there's no
    employee parameter to change. Base64 JSON, like the app's other
    downloads: axios in React Native has no reliable binary download."""
    import base64
    emp_id = g.api_emp_id
    today = company_today()
    year = int_param(request.args.get("year") or today.year)
    month = int_param(request.args.get("month") or today.month)
    if not (1 <= month <= 12 and 2000 <= year <= 2100) or (year, month) > (today.year, today.month):
        return jsonify({"ok": False, "msg": "Invalid month: choose this month or an earlier one."}), 400
    error, model = _payslip_model(emp_id, year, month)
    if error:
        return jsonify({"ok": False, "msg": "Payslip not found: there's no payslip for that month."}), 404
    pdf = payslip_doc.render_pdf(model)
    audit_read("download_payslip", "payroll", f"{emp_id}:{year}-{month:02d}", via="app")
    return jsonify({"ok": True, "filename": payslip_doc.filename(model),
                    "pdf_base64": base64.b64encode(pdf).decode("ascii")})


@payroll_bp.route("/api/employee/attendance_pdf")
@employee_api_required
@limiter.limit("20 per minute")
def api_employee_attendance_pdf():
    """The signed-in employee's own monthly attendance report as a PDF, for
    the app (the website's /my_attendance_pdf page, same figures). Always the
    token's own employee; base64 JSON like /api/employee/payslip_pdf."""
    import base64
    from utils import attendance_report
    today = company_today()
    year = int_param(request.args.get("year") or today.year)
    month = int_param(request.args.get("month") or today.month)
    if not (1 <= month <= 12 and 2000 <= year <= 2100) or (year, month) > (today.year, today.month):
        return jsonify({"ok": False, "msg": "Invalid month: choose this month or an earlier one."}), 400
    rep = _attendance_report(g.api_emp_id, year, month)
    if rep is None:
        return jsonify({"ok": False, "msg": "Not found: no employee record."}), 404
    company = (get_company_settings() or {}).get("company_name") or ""
    pdf = attendance_report.render_pdf(rep, company)
    return jsonify({"ok": True, "filename": attendance_report.filename(rep),
                    "pdf_base64": base64.b64encode(pdf).decode("ascii")})


@payroll_bp.route("/api/payslip_emails")
@admin_required
@require_access("payroll")
def api_payslip_emails():
    """Each employee's last payslip email for a month: sent or failed, and
    when -- for the Payslips page's Email column."""
    year, month = int_param(request.args.get("year") or 0), int_param(request.args.get("month") or 0)
    if not (1 <= month <= 12 and 2000 <= year <= 2100):
        return jsonify({"ok": False, "msg": "Invalid month: choose a month and year."}), 400
    _hr, _hr_args = hr_scope_column(alias="e")
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(f"""
        SELECT DISTINCT ON (p.employee_id) p.employee_id, p.status, p.created_at, p.error
        FROM payslip_emails p JOIN employees e ON e.employee_id = p.employee_id
        WHERE p.year=%s AND p.month=%s {_hr}
        ORDER BY p.employee_id, p.id DESC
    """, (year, month) + _hr_args)  # nosec B608 -- fixed SQL fragments from hr_scope_column
    rows = cursor.fetchall()
    cursor.close()
    db.close()
    return jsonify({"ok": True, "emails": {
        eid: {"status": status, "at": when.strftime("%d %b, %H:%M") if when else "", "error": error or ""}
        for eid, status, when, error in rows}})


@payroll_bp.route("/admin_payslips")
@admin_required
@require_access("payroll")
@limiter.limit("10 per minute")
def admin_payslips():
    db = get_db_connection()
    cursor = db.cursor(buffered=True)

    _hr, _hr_args = hr_scope_column()
    cursor.execute(
        f"SELECT employee_id, name, role, COALESCE(phone,''), COALESCE(email,'') FROM employees WHERE 1=1 {_hr} ORDER BY name",  # nosec B608
        _hr_args)
    employees = cursor.fetchall()

    pending_leaves, pending_resignations, pending_tickets = get_pending_counts()

    cursor.close()
    db.close()

    today = company_today()
    slip_months = []
    y, m = today.year, today.month
    for _ in range(12):
        slip_months.append((y, m, calendar.month_name[m]))
        m -= 1
        if m == 0:
            m = 12
            y -= 1

    return render_template("admin_payslips.html", active_nav="salary",
                           employees=employees,
                           slip_months=slip_months,
                           pending_leaves=pending_leaves,
                           pending_resignations=pending_resignations,
                           pending_tickets=pending_tickets
                           )


def _pt_number(value):
    """A slab figure for an input box: 15000, 208.33, or "" when unset."""
    if value is None:
        return ""
    return str(int(value)) if float(value).is_integer() else f"{float(value):.2f}"


def _pt_rows(slabs):
    """A slab table as the settings page's rows: (up to, amount, the last
    row's "Above Rs.X" label)."""
    rows = []
    for i, (upto, amt) in enumerate(slabs):
        above = ""
        if upto is None:
            above = f"Above Rs. {slabs[i - 1][0]:,.0f}" if i else "Any pay"
        rows.append((_pt_number(upto), _pt_number(amt), above))
    return rows


@payroll_bp.route("/payroll_settings", methods=["GET", "POST"])
@role_required("admin")
@limiter.limit("20 per minute")
def payroll_settings():
    db = get_db_connection()
    cursor = db.cursor(buffered=True)

    # Ensure at least one row exists
    cursor.execute("SELECT COUNT(*) FROM payroll_config")
    if cursor.fetchone()[0] == 0:
        cursor.execute(
            "INSERT INTO payroll_config (pf_employee_pct, pf_employer_pct, professional_tax, tds_annual_pct, pf_basic_cap) VALUES (12,12,200,0,15000)")
        db.commit()

    if request.method == "POST":
        try:
            # parse_finite_float() refuses "nan" and "inf" too: float()
            # accepts both, and either corrupts every payroll calculation
            # that uses the rate (QA SEC-13).
            cursor.execute(PAYROLL_CONFIG_SQL)
            saved = payroll_config_from_row(cursor.fetchone())
            # PF switched off: its rate boxes are disabled and not sent, so
            # the rates already saved are kept for when it's switched back on.
            pf_on = request.form.get("pf_enabled") == "1"
            pf_emp = parse_finite_float(request.form.get("pf_employee_pct", saved["pf_employee_pct_saved"]))
            pf_er = parse_finite_float(request.form.get("pf_employer_pct", saved["pf_employer_pct_saved"]))
            pf_cap = parse_finite_float(request.form.get("pf_basic_cap", saved["pf_basic_cap"]))
            tds = parse_finite_float(request.form.get("tds_annual_pct", 0))
        except (ValueError, TypeError):
            flash("Payroll settings not saved. Invalid number: every PF and TDS setting must be a number.", "error")
            cursor.close()
            db.close()
            return redirect(tpath("/payroll_settings"))
        problem = None
        if min(pf_emp, pf_er, pf_cap, tds) < 0 or max(pf_emp, pf_er) > 100:
            problem = "Invalid PF or TDS settings: rates must be between 0% and 100%, and the cap can't be negative."
        else:
            # Professional Tax by state (utils/professional_tax.py).
            try:
                slabs = professional_tax.parse_slab_rows(request.form.getlist("pt_upto"),
                                                         request.form.getlist("pt_amount"))
                women = (professional_tax.parse_slab_rows(request.form.getlist("ptw_upto"),
                                                          request.form.getlist("ptw_amount"),
                                                          table="Women's Professional Tax")
                         if request.form.get("pt_women_on") == "1" else None)
                feb = professional_tax.parse_feb_amount(request.form.get("pt_feb_amount"))
            except ValueError as exc:
                problem = f"Invalid Professional Tax slabs: {exc}"
        if problem:
            flash(f"Payroll settings not saved. {problem}", "error")
            cursor.close()
            db.close()
            return redirect(tpath("/payroll_settings"))
        # Slabs edited away from a state's preset are saved as Custom.
        pt_state = professional_tax.matching_preset(slabs, women, feb, preferred=request.form.get("pt_state"))
        pt_exempt, pt_mid_upto, pt_mid, pt_top = professional_tax.legacy_columns(slabs)
        cursor.execute("""
            UPDATE payroll_config SET pf_employee_pct=%s, pf_employer_pct=%s,
            professional_tax=%s, tds_annual_pct=%s, pf_basic_cap=%s,
            pt_exempt_upto=%s, pt_mid_upto=%s, pt_mid_amount=%s,
            pf_enabled=%s, pt_state=%s, pt_slabs=%s, pt_slabs_women=%s, pt_feb_amount=%s
        """, (pf_emp, pf_er, pt_top, tds, pf_cap, pt_exempt, pt_mid_upto, pt_mid,
              1 if pf_on else 0, pt_state, professional_tax.slabs_to_json(slabs),
              professional_tax.slabs_to_json(women), feb))
        db.commit()

        # Update per-employee monthly CTC / basic_pct if submitted -- batched
        # into a single multi-row upsert instead of one INSERT round trip
        # per employee; EXCLUDED.* lets Postgres reference each row's own
        # proposed values instead of repeating each param twice.
        emp_ids = request.form.getlist("emp_id")
        rows = []
        for eid in emp_ids:
            ctc = request.form.get(f"ctc_{eid}", "")
            bpct = request.form.get(f"bpct_{eid}", "50")
            if ctc:
                spd = round(float(ctc) / standard_working_days_per_month(), 2)
                rows.append((eid, encrypt_amount(spd), encrypt_amount(ctc), encrypt_amount(bpct or "50")))
        if rows:
            placeholders = ",".join(["(%s,%s,%s,%s)"] * len(rows))
            params = [v for row in rows for v in row]
            cursor.execute(
                "INSERT INTO salary_config (employee_id, salary_per_day, monthly_ctc, basic_pct) "  # nosec B608
                f"VALUES {placeholders} "
                "ON CONFLICT (employee_id) DO UPDATE SET "
                "salary_per_day=EXCLUDED.salary_per_day, monthly_ctc=EXCLUDED.monthly_ctc, "
                "basic_pct=EXCLUDED.basic_pct",
                params
            )
        db.commit()
        flash("Payroll settings saved.", "success")
        cursor.close()
        db.close()
        return redirect(tpath("/payroll_settings"))

    # The same row the payslips use (PT slab gaps filled the same way).
    cursor.execute(PAYROLL_CONFIG_SQL)
    pc = payroll_config_from_row(cursor.fetchone())
    pt_rows = _pt_rows(pc["pt_slabs"])
    ptw_rows = _pt_rows(pc["pt_slabs_women"] or pc["pt_slabs"])

    cursor.execute("""
        SELECT e.employee_id, e.name, e.role, e.department,
               s.monthly_ctc, s.salary_per_day, s.basic_pct
        FROM employees e
        LEFT JOIN salary_config s ON e.employee_id = s.employee_id
        ORDER BY e.name
    """)
    employees = [tuple(r[:4]) + (amount(r[4]), amount(r[5]), amount(r[6], 50)) for r in cursor.fetchall()]

    pending_leaves, pending_resignations, pending_tickets = get_pending_counts()
    co = get_company_settings()
    cursor.close()
    db.close()

    return render_template("payroll_settings.html", active_nav="salary",
                           pc=pc, pt_presets=professional_tax.presets_for_page(),
                           pt_rows=pt_rows, ptw_rows=ptw_rows, pt_feb=_pt_number(pc["pt_feb_amount"]),
                           pt_max_slabs=professional_tax.PT_MAX_SLABS, employees=employees,
                           pending_leaves=pending_leaves,
                           pending_resignations=pending_resignations,
                           pending_tickets=pending_tickets,
                           co=co
                           )


# ---------------- TAX & FORM 16 / W-2 GENERATOR ----------------
@payroll_bp.route("/download_tax_statement/<emp_id>/<int:year>")
@employee_required
def download_tax_statement(emp_id, year):
    """Generate executive Tax & Form 16 / W-2 annual statement."""
    session_emp = session.get("employee_id")
    if session_emp != emp_id and session.get("admin_role") != "admin":
        return jsonify({"ok": False, "msg": "Unauthorized access."}), 403
    if session_emp != emp_id:
        audit_read("download_tax_statement", "salary_config", f"{emp_id}:{year}")

    db = get_db_connection()
    cur = db.cursor()
    cur.execute("SELECT name, email, role, department FROM employees WHERE employee_id=%s", (emp_id,))
    emp = cur.fetchone()
    cur.execute("SELECT monthly_ctc FROM salary_config WHERE employee_id=%s", (emp_id,))
    row = cur.fetchone()
    ctc = float(amount(row[0])) if row else 0.0
    cur.close()
    db.close()

    annual_gross = ctc * 12
    tds = round(annual_gross * 0.05, 2)
    pf = round(annual_gross * 0.12, 2)
    net_taxable = round(annual_gross - pf, 2)

    html_content = f"""
    <!doctype html>
    <html>
    <head>
      <title>Form 16 / Tax Statement - {year}</title>
      <style{csp_nonce_attr()}>
        body {{ font-family: Arial, sans-serif; padding: 30px; color: #0f172a; }}
        .header {{ border-bottom: 2px solid #2563eb; padding-bottom: 12px; margin-bottom: 20px; }}
        .box {{ background: #f8fafc; border: 1px solid #e2e8f0; padding: 16px; border-radius: 8px; margin-bottom: 16px; }}
      </style>
    </head>
    <body>
      <div class="header">
        <h2>ANNUAL TAX & FORM 16 / W-2 STATEMENT ({year})</h2>
        <p>Employee: <strong>{escape(emp[0] if emp else emp_id)}</strong> ({escape(emp_id)})</p>
      </div>
      <div class="box">
        <h3>Earnings & Deductions Summary</h3>
        <p>• Annual Gross CTC: ${annual_gross:,.2f}</p>
        <p>• Provident Fund (PF) Contribution: ${pf:,.2f}</p>
        <p>• Net Taxable Income: ${net_taxable:,.2f}</p>
        <p>• Estimated Tax Deducted (TDS): ${tds:,.2f}</p>
      </div>
      <p style="font-size:12px; color:#64748b;">This statement is digitally generated for tax filing compliance.</p>
    </body>
    </html>
    """
    return trusted_html(html_content), 200, {"Content-Type": "text/html"}


# ---------------- API: SHIFTS (JSON) ----------------
