# -*- coding: utf-8 -*-
"""Leave blueprint -- requests, types, holidays, resignation, overtime, comp-off.

Bandit B608 audit note: the nosec-marked queries below interpolate
`_co_sub`/`_co_join`, a company-scoping fragment that's always a hardcoded
literal chosen by a bool (`active_cid`) -- never user input. Actual values
are always %s-bound params.
"""
import datetime
import calendar
import html as _html
import psycopg2
from flask import (
    Blueprint, request, session, redirect, jsonify, render_template,
    flash, g,
)

from extensions import app_log, log_security_event
from database import get_db_connection, transaction
from utils.attendance_utils import is_company_working_day, scan_overtime
from utils import overtime as ot
from utils import overtime_requests as otr
from utils.auth import (
    admin_required, employee_required, any_user_required, api_required, employee_api_required,
    require_access, api_require_access, MANAGER_ROLE, role_required,
)
from utils.helpers import (
    tpath, _audit, _create_notification, get_company_settings, co_scope_subquery, co_scope_column,
    hr_scope_subquery, hr_scope_column, hr_scope_denied, admin_actor, get_pending_counts, company_today,
    get_employee_sidebar_info, coerce_datetime, invalidate_pending_counts_cache, int_param,
    notify_new_holiday, encrypt_amount, self_service_emp_id, self_service_return_path,
    manager_scope_subquery, manager_scope_column, manager_scope_denied, can_access,
    parse_finite_float, invalidate_settings_cache, own_record_denied,
)
from utils.email_utils import send_email_async, get_email_config, get_admin_emails
from utils.leave_utils import get_indian_holidays
import utils.config as cfg
from utils.data_cache import data_cache

leave_bp = Blueprint("leave", __name__)

# The app's approval routes (leave, resignations, overtime, holidays) follow
# Settings -> Roles & Access like their website pages (api_require_access), and
# the caller's team scope. They used to allow a fixed admin/hr/manager list --
# added so a soc_analyst token couldn't approve leave; a role with no access
# granted (soc_analyst included) is refused by api_require_access too.


@leave_bp.route("/add_holiday", methods=["POST"])
@admin_required
@require_access("leaves", "edit")
def add_holiday():
    date = request.form["date"]
    year = date[:4]
    entry_type = request.form.get("type", "Holiday")
    holiday_name = request.form["holiday_name"].strip()
    if entry_type == "Leave":
        holiday_name = "Leave:" + holiday_name
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        cursor.execute("INSERT INTO holidays (date, name) VALUES (%s,%s)", (date, holiday_name))
        db.commit()
        notify_new_holiday(cursor, db, holiday_name, date)
    except psycopg2.IntegrityError:
        pass  # duplicate date -- silently ignore
    cursor.close()
    db.close()
    return redirect(tpath(f"/leave_holidays?tab=holidays&year={year}"))


@leave_bp.route("/import_indian_holidays", methods=["POST"])
@admin_required
@require_access("leaves", "edit")
def import_indian_holidays():
    year = int_param(request.form.get("year", company_today().year))
    holidays_list = get_indian_holidays(year)
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    if holidays_list:
        try:
            cursor.executemany(
                "INSERT INTO holidays (date, name) VALUES (%s, %s) ON CONFLICT (date) DO NOTHING",
                holidays_list,
            )
        except Exception as exc:
            app_log.warning("Batch import Indian holidays failed, falling back per-row: %s", exc, exc_info=True)
            for date_obj, name in holidays_list:
                try:
                    cursor.execute(
                        "INSERT INTO holidays (date, name) VALUES (%s, %s) ON CONFLICT (date) DO NOTHING",
                        (date_obj, name)
                    )
                except Exception as row_exc:
                    app_log.warning("Import Indian holiday '%s' (%s) failed: %s", name, date_obj, row_exc, exc_info=True)
    db.commit()
    cursor.close()
    db.close()
    return redirect(tpath(f"/leave_holidays?tab=holidays&year={year}"))


@leave_bp.route("/delete_holiday/<int:hid>", methods=["POST"])
@admin_required
@require_access("leaves", "edit")
def delete_holiday(hid):
    year = int_param(request.form.get("year") or company_today().year)
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("DELETE FROM holidays WHERE id=%s", (hid,))
    db.commit()
    cursor.close()
    db.close()
    return redirect(tpath(f"/leave_holidays?tab=holidays&year={year}"))


@leave_bp.route("/api/holidays/<int:hid>", methods=["DELETE"])
@api_required
@api_require_access("leaves", "edit")
def api_delete_holiday(hid):
    """Bearer-token twin of delete_holiday() -- adding one already exists
    at POST /api/holidays (api_holidays() below), deleting one didn't."""
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("DELETE FROM holidays WHERE id=%s", (hid,))
    deleted = cursor.rowcount
    db.commit()
    cursor.close()
    db.close()
    if not deleted:
        return jsonify({"ok": False, "msg": "Holiday not found."}), 404
    return jsonify({"ok": True, "msg": "Holiday removed."})


def _leave_working_days(cursor, emp_id, days):
    """(working_days, error, http_status) for a leave request over `days`. Only
    working days (this company's configured working weekdays, not a holiday
    -- the same rule payroll uses) get a row, and a day the employee already
    has Pending or Approved is refused rather than requested twice (QA
    BUG-07)."""
    cursor.execute("SELECT date FROM holidays WHERE date BETWEEN %s AND %s", (days[0], days[-1]))
    holidays = {r[0] for r in cursor.fetchall()}
    working = [d for d in days if is_company_working_day(d) and d not in holidays]
    if not working:
        return [], "The selected dates are not working days or are holidays -- no leave is needed.", 400
    cursor.execute(
        "SELECT leave_date FROM leave_requests WHERE employee_id=%s AND leave_date = ANY(%s) "
        "AND status IN ('Pending', 'Approved') ORDER BY leave_date",
        (emp_id, working),
    )
    taken = [r[0] for r in cursor.fetchall()]
    if taken:
        shown = ", ".join(d.strftime("%d %b") for d in taken[:5]) + (" ..." if len(taken) > 5 else "")
        return [], f"You already have leave requested for {shown}.", 409
    return working, None, 200


# Longest single leave request, in calendar days.
_MAX_LEAVE_REQUEST_DAYS = 60


@leave_bp.route("/request_leave", methods=["POST"])
@any_user_required
def request_leave():
    emp_id = self_service_emp_id()
    if not emp_id:
        return redirect(tpath("/login"))
    leave_start = request.form.get("leave_date_start", "").strip()
    leave_end = request.form.get("leave_date_end", "").strip() or leave_start
    reason = request.form.get("reason", "").strip()
    leave_type_id_raw = request.form.get("leave_type_id", "").strip()
    leave_type_id = int(leave_type_id_raw) if leave_type_id_raw.isdigit() else None
    is_half_day = 1 if request.form.get("is_half_day") else 0
    half_day_session = request.form.get("half_day_session", "Morning") if is_half_day else None
    if not reason or not leave_start:
        return redirect(self_service_return_path())

    try:
        start_dt = datetime.date.fromisoformat(leave_start)
        end_dt = datetime.date.fromisoformat(leave_end) if leave_end else start_dt
    except ValueError:
        flash("Please choose valid leave dates.", "error")
        return redirect(self_service_return_path("#apply-leave"))
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    # employee_name: cached in session for a plain employee login; a
    # role-holder's admin session doesn't carry it, so look it up once here.
    emp_name = session.get("employee_name")
    if not emp_name:
        cursor.execute("SELECT name FROM employees WHERE employee_id=%s", (emp_id,))
        _name_row = cursor.fetchone()
        emp_name = _name_row[0] if _name_row else emp_id
    date_label, error, _status = _file_leave_request(cursor, emp_id, start_dt, end_dt, reason,
                                                     leave_type_id, is_half_day, half_day_session)
    if error:
        cursor.close()
        db.close()
        flash(error, "error")
        return redirect(self_service_return_path("#apply-leave"))
    db.commit()
    invalidate_pending_counts_cache()   # refresh the sidebar badges now (QA UX-01)
    cursor.close()
    db.close()
    _email_admins_leave_request(emp_id, emp_name, date_label, reason)
    return redirect(self_service_return_path("?leave_sent=1#apply-leave"))


def _file_leave_request(cursor, emp_id, start_dt, end_dt, reason, leave_type_id, is_half_day, half_day_session):
    """(date_label, error, http_status): files one row per working day from
    start_dt to end_dt -- the website's form and the app share this, so both
    follow the same rules. A half day is always one date; a range is at most
    _MAX_LEAVE_REQUEST_DAYS long (QA BUG-06); holidays, non-working days and
    days already requested are left out or refused (_leave_working_days).
    The caller commits."""
    if is_half_day or end_dt < start_dt:
        end_dt = start_dt
    num_days = (end_dt - start_dt).days + 1
    # One row per day, so an unbounded range (e.g. 2026-2099) inserted tens
    # of thousands of rows (QA BUG-06).
    if num_days > _MAX_LEAVE_REQUEST_DAYS:
        return None, f"A leave request can cover at most {_MAX_LEAVE_REQUEST_DAYS} days.", 400
    days, error, status = _leave_working_days(
        cursor, emp_id, [start_dt + datetime.timedelta(days=i) for i in range(num_days)])
    if error:
        return None, error, status
    if is_half_day:
        date_label = f"{start_dt.isoformat()} (Half Day – {half_day_session})"
    else:
        date_label = (start_dt.isoformat() if num_days == 1
                      else f"{start_dt.isoformat()} – {end_dt.isoformat()} ({len(days)} working days)")
    cursor.executemany(
        "INSERT INTO leave_requests (employee_id, leave_date, reason, leave_type_id, is_half_day, half_day_session) "
        "VALUES (%s,%s,%s,%s,%s,%s)",
        [(emp_id, d, reason, leave_type_id, is_half_day, half_day_session) for d in days]
    )
    return date_label, None, 200


def _email_admins_leave_request(emp_id, emp_name, date_label, reason):
    """The "Leave Request Received" email to the company's admins, for a
    request made on the website or in the app."""
    config = get_email_config()
    if config:
        # reason is free text straight from the employee's own request form --
        # escape everything user-supplied before it lands in an HTML email an
        # admin will open, or it's a stored-XSS/content-injection vector.
        _safe_name = _html.escape(str(emp_name))
        _safe_eid = _html.escape(str(emp_id))
        _safe_period = _html.escape(str(date_label))
        _safe_reason = _html.escape(str(reason))
        html_body = f"""
<div style="font-family:Arial,sans-serif;max-width:520px;margin:0 auto;background:#fff;border-radius:12px;
     overflow:hidden;box-shadow:0 4px 20px rgba(0,0,0,.1);">
  <div style="background:linear-gradient(135deg,#667eea,#764ba2);padding:24px;color:white;text-align:center;">
    <h2 style="margin:0;font-size:20px;">Leave Request Received</h2>
    <p style="margin:4px 0 0;opacity:.85;font-size:13px;">HRzest.com</p>
  </div>
  <div style="padding:24px;">
    <table style="width:100%;border-collapse:collapse;font-size:14px;">
      <tr style="background:#f8f9fc;"><td style="padding:10px 14px;color:#555;font-weight:600;width:130px;">Employee</td>
          <td style="padding:10px 14px;">{_safe_name}</td></tr>
      <tr><td style="padding:10px 14px;color:#555;font-weight:600;">Employee ID</td><td style="padding:10px 14px;">{_safe_eid}</td></tr>
      <tr style="background:#f8f9fc;"><td style="padding:10px 14px;color:#555;font-weight:600;">Leave Period</td>
          <td style="padding:10px 14px;">{_safe_period}</td></tr>
      <tr><td style="padding:10px 14px;color:#555;font-weight:600;">Reason</td><td style="padding:10px 14px;">{_safe_reason}</td></tr>
    </table>
    <p style="margin-top:20px;padding:12px 16px;background:#fef9c3;border-radius:8px;color:#854d0e;font-size:13px;">
      Please log in to the <strong>Admin Panel</strong> to approve or reject this leave request.
    </p>
  </div>
</div>"""
        try:
            admin_emails = get_admin_emails()
            for admin_email in admin_emails:
                send_email_async(
                    admin_email,
                    f"Leave Request -- {emp_name} ({date_label})",
                    html_body, config
                )
        except Exception as e:
            app_log.error("Leave request notification email failed: %s", e)


def _leave_balance_grid(cursor, db, year):
    """(leave_types, emp_balances) for one year: every active leave type and,
    per employee in the caller's team, each type's total / used / remaining.
    Shared by the website's /leave_balance page and the app's
    /api/leave_balances. Employees without a balance row get the type's
    annual quota first (commits)."""
    cursor.execute("SELECT id, name, annual_quota FROM leave_types WHERE is_active=1 ORDER BY id")
    leave_types = cursor.fetchall()

    # Auto-assign balances for employees who don't have them yet -- one
    # set-based upsert for every (employee, active leave type) pair instead
    # of a Python loop calling assign_leave_balances_for_employee() per
    # employee, which re-ran "SELECT ... FROM leave_types" and one INSERT
    # per leave type on every single page load (500 employees x 5 leave
    # types was ~3,000 round-trips for a single GET). Same net effect --
    # same ON CONFLICT semantics (only refresh total_days while the balance
    # is still untouched) -- just expressed as one statement.
    cursor.execute("""
        INSERT INTO leave_balances (employee_id, leave_type_id, year, total_days, used_days)
        SELECT e.employee_id, lt.id, %s, lt.annual_quota, 0
        FROM employees e CROSS JOIN leave_types lt
        WHERE lt.is_active = 1
        ON CONFLICT (employee_id, leave_type_id, year) DO UPDATE SET
            total_days = CASE WHEN leave_balances.used_days = 0
                              THEN EXCLUDED.total_days ELSE leave_balances.total_days END
    """, (year,))
    db.commit()

    # Fetch all balances
    _hr, _hr_args = hr_scope_column(alias="e")
    cursor.execute(f"""
        SELECT e.employee_id, e.name, e.department,
               lt.id, lt.name, lb.total_days, lb.used_days
        FROM employees e
        JOIN leave_types lt ON lt.is_active=1
        LEFT JOIN leave_balances lb ON lb.employee_id=e.employee_id
            AND lb.leave_type_id=lt.id AND lb.year=%s
        WHERE 1=1 {_hr}
        ORDER BY e.name, lt.id
    """, (year,) + _hr_args)  # nosec B608
    rows = cursor.fetchall()

    # Group by employee
    from collections import OrderedDict
    emp_balances = OrderedDict()
    for emp_id, emp_name, dept, lt_id, lt_name, total, used in rows:
        if emp_id not in emp_balances:
            emp_balances[emp_id] = {'name': emp_name, 'dept': dept or '--', 'leaves': []}
        used = float(used or 0)
        total = int(total or 0)
        remaining = max(0, total - used)
        emp_balances[emp_id]['leaves'].append({
            'lt_id': lt_id, 'lt_name': lt_name,
            'total': total, 'used': used, 'remaining': remaining
        })
    return leave_types, emp_balances


@leave_bp.route("/leave_balance")
@admin_required
@require_access("leaves")
def leave_balance():
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    year = int_param(request.args.get("year", company_today().year))

    co = get_company_settings()
    pending_leaves, pending_resignations, pending_tickets = get_pending_counts()

    leave_types, emp_balances = _leave_balance_grid(cursor, db, year)

    cursor.close()
    db.close()
    return render_template("leave_balance.html",
                           co=co, year=year,
                           leave_types=leave_types,
                           emp_balances=emp_balances,
                           pending_leaves=pending_leaves,
                           pending_resignations=pending_resignations,
                           pending_tickets=pending_tickets,
                           shift_start="09:00 AM", shift_end="06:00 PM",
                           active_nav="leaves",
                           )


@leave_bp.route("/set_leave_balance", methods=["POST"])
@admin_required
@require_access("leaves", "edit")
def set_leave_balance():
    emp_id = request.form.get("employee_id")
    lt_id = int_param(request.form.get("leave_type_id"))
    total = int_param(request.form.get("total_days", 0))
    year = int_param(request.form.get("year", company_today().year))
    if hr_scope_denied(emp_id):
        flash("Employee not found.", "error")
        return redirect(tpath(f"/leave_balance?year={year}"))
    # Paid leave is pay: nobody below the owner sets their own balance.
    if own_record_denied(emp_id):
        log_security_event("access.denied", "Role-holder tried to set their own leave balance",
                           level="WARNING", identifier=emp_id)
        flash("You can't change your own leave balance. Ask the Administrator.", "error")
        return redirect(tpath(f"/leave_balance?year={year}"))
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("""
        INSERT INTO leave_balances (employee_id, leave_type_id, year, total_days, used_days)
        VALUES (%s, %s, %s, %s, 0)
        ON CONFLICT (employee_id, leave_type_id, year) DO UPDATE SET total_days=%s
    """, (emp_id, lt_id, year, total, total))
    db.commit()
    cursor.close()
    db.close()
    flash("Leave balance updated successfully.", "success")
    return redirect(tpath(f"/leave_balance?year={year}"))


@leave_bp.route("/leave_requests")
def leave_requests_redirect():
    return redirect(tpath("/leave_holidays?tab=leaves"))


@leave_bp.route("/resignation_requests")
def resignation_requests_redirect():
    # Resignations were consolidated into leave_holidays.html's own
    # "Resignations" tab (same page that already serves /api/resignation_requests'
    # data), same retirement pattern as leave_requests_redirect() above and
    # /tickets (blueprints/tickets.py) -- kept as a redirect (not deleted)
    # so old bookmarks/links still resolve, rather than duplicating a
    # second standalone page for data that already has a home.
    return redirect(tpath("/resignations"))


@leave_bp.route("/leave_holidays")
@admin_required
@require_access("leaves")
def leave_holidays():
    # Announcements / Tickets / Resignations are their own sidebar modules
    # now; old ?tab= links and bookmarks forward to the new routes.
    tab = request.args.get("tab", "leaves")
    if tab == "announcements":
        return redirect(tpath("/announcements"))
    if tab == "tickets":
        return redirect(tpath("/tickets"))
    if tab == "resignations":
        return redirect(tpath("/resignations"))
    return render_hr_hub(tab if tab in ("leaves", "holidays") else "leaves", "leaves")


@leave_bp.route("/resignations")
@admin_required
@require_access("resignations")
def resignations_page():
    return render_hr_hub("resignations", "resignations")


def render_hr_hub(tab, page):
    """Shared renderer for the Leaves & Holidays, Announcements, Tickets and
    Resignations pages (one template, one data load; `page` picks which
    module/sidebar item is shown)."""
    year = int_param(request.args.get("year", company_today().year))
    today = company_today()
    db = get_db_connection()
    cursor = db.cursor(buffered=True)

    # Leaves data
    active_cid = session.get("active_company_id")
    _co_join, _co_args = co_scope_column(active_cid, alias="e")
    _co_sub, _ = co_scope_subquery(active_cid)
    _hr_join, _hr_args = hr_scope_column(alias="e")
    _hr_sub, _ = hr_scope_subquery()
    _mgr_join, _mgr_args = manager_scope_column(alias="e")
    _mgr_sub, _ = manager_scope_subquery()
    _is_manager = session.get("admin_role") == MANAGER_ROLE

    cursor.execute(f"""
        SELECT lr.id, e.name, lr.employee_id, lr.leave_date, lr.reason, lr.status, lr.created_at,
               COALESCE(lt.name, 'Leave Request') AS leave_type_name,
               COALESCE(lr.is_half_day, 0) AS is_half_day,
               lr.half_day_session
        FROM leave_requests lr
        JOIN employees e ON lr.employee_id = e.employee_id {_co_join} {_hr_join} {_mgr_join}
        LEFT JOIN leave_types lt ON lr.leave_type_id = lt.id
        ORDER BY CASE WHEN lr.status='Pending' THEN 0 WHEN lr.status='Approved' THEN 1 WHEN lr.status='Rejected' THEN 2 ELSE 3 END, lr.created_at DESC
    """, _co_args + _hr_args + _mgr_args)  # nosec B608
    leaves = cursor.fetchall()
    cursor.execute(f"""
        SELECT employee_id, SUM(CASE WHEN COALESCE(is_half_day,0)=1 THEN 0.5 ELSE 1 END)
        FROM leave_requests WHERE EXTRACT(YEAR FROM leave_date)=%s AND status='Approved'
        {_co_sub} {_hr_sub} {_mgr_sub} GROUP BY employee_id
    """, (company_today().year,) + _co_args + _hr_args + _mgr_args)  # nosec B608
    leave_used = {row[0]: float(row[1]) for row in cursor.fetchall()}
    cursor.execute("SELECT id, name, annual_quota FROM leave_types WHERE is_active=1 ORDER BY id")
    leave_types_list = cursor.fetchall()
    # Tickets follow the role's Tickets access (Settings -> Roles & Access);
    # without it this tab gets no data at all. A manager-role session sees
    # its direct reports' tickets, like their leave and resignations above.
    if not can_access("tickets"):
        all_tickets = []
        pending_tickets = 0
    else:
        cursor.execute(f"""
            SELECT t.id, t.employee_id, e.name, t.category, t.subject, t.description,
                   t.priority, t.status, t.admin_response, t.created_at, t.updated_at
            FROM tickets t JOIN employees e ON t.employee_id = e.employee_id {_co_join} {_hr_join} {_mgr_join}
            ORDER BY CASE WHEN t.status='Open' THEN 0 WHEN t.status='In Progress' THEN 1
                          WHEN t.status='Resolved' THEN 2 WHEN t.status='Closed' THEN 3 ELSE 4 END, t.created_at DESC
        """, _co_args + _hr_args + _mgr_args)  # nosec B608
        all_tickets = cursor.fetchall()
        cursor.execute(f"SELECT COUNT(*) FROM tickets WHERE status='Open' {_co_sub} {_hr_sub} {_mgr_sub}",
                       _co_args + _hr_args + _mgr_args)  # nosec B608
        pending_tickets = cursor.fetchone()[0]
    cursor.execute(f"""
        SELECT rr.id, e.name, rr.employee_id, rr.last_working_day, rr.reason, rr.status, rr.created_at
        FROM resignation_requests rr JOIN employees e ON rr.employee_id = e.employee_id {_co_join} {_hr_join} {_mgr_join}
        ORDER BY CASE WHEN rr.status='Pending' THEN 0 WHEN rr.status='Accepted' THEN 1 WHEN rr.status='Declined' THEN 2 ELSE 3 END, rr.created_at DESC
    """, _co_args + _hr_args + _mgr_args)  # nosec B608
    resignations = cursor.fetchall()
    cursor.execute(f"SELECT COUNT(*) FROM leave_requests WHERE status='Pending' {_co_sub} {_hr_sub} {_mgr_sub}", _co_args + _hr_args + _mgr_args)  # nosec B608
    pending_leaves = cursor.fetchone()[0]
    cursor.execute(
        f"SELECT COUNT(*) FROM resignation_requests WHERE status='Pending' {_co_sub} {_hr_sub} {_mgr_sub}",  # nosec B608
        _co_args + _hr_args + _mgr_args)
    pending_resignations = cursor.fetchone()[0]

    # Holidays data
    cursor.execute("SELECT * FROM holidays ORDER BY date")
    holidays_data = cursor.fetchall()
    holiday_map = {}
    for row in holidays_data:
        date_val = row[1]
        if isinstance(date_val, datetime.date):
            holiday_map[date_val] = (row[0], row[2])
    sun_cal = calendar.Calendar(firstweekday=6)
    cal_data = []
    for month in range(1, 13):
        month_holidays = {}
        for date_obj, (hid, hname) in holiday_map.items():
            if date_obj.year == year and date_obj.month == month:
                month_holidays[date_obj.day] = (hid, hname)
        cal_data.append({'month_num': month, 'month_name': calendar.month_name[month],
                         'weeks': sun_cal.monthdayscalendar(year, month), 'holidays': month_holidays})

    co = get_company_settings()

    # Announcements (admin sees all) -- same shared table/route as
    # blueprints/performance.py's Announcements tab (blueprints/
    # admin_views.py's announcements_admin() handles create/delete for both).
    cursor.execute("""
        SELECT a.id, a.title, a.content, a.priority, a.created_at,
               COALESCE(a.visibility,'public'), COALESCE(a.target_employee_id,''), COALESCE(e.name,''),
               a.attachment_original_name
        FROM announcements a
        LEFT JOIN employees e ON e.employee_id = a.target_employee_id
        ORDER BY a.created_at DESC
    """)
    ann_list = [r[:4] + (coerce_datetime(r[4]),) + r[5:] for r in cursor.fetchall()]
    pub_anns = [r for r in ann_list if r[5] == 'public']
    priv_anns = [r for r in ann_list if r[5] == 'private']

    cursor.execute("SELECT employee_id, name FROM employees WHERE is_active=1 ORDER BY name")
    ann_emp_list = cursor.fetchall()

    cursor.close()
    db.close()
    return render_template("leave_holidays.html",
                           co=co, tab=tab,
                           leaves=leaves, leave_used=leave_used, leave_types_list=leave_types_list,
                           all_tickets=all_tickets, resignations=resignations,
                           pending_leaves=pending_leaves, pending_tickets=pending_tickets,
                           pending_resignations=pending_resignations,
                           holidays=holidays_data, cal_data=cal_data, year=year, today=today,
                           ann_list=ann_list, pub_anns=pub_anns, priv_anns=priv_anns,
                           ann_emp_list=ann_emp_list,
                           active_nav=page, page=page, is_manager=_is_manager,
                           )


class LeaveBalanceShort(Exception):
    """Approving would take the employee's leave (or comp-off) balance below
    zero. str() is the "Insufficient balance: ..." message to show."""


def _decide_leave(cursor, db, lid, action):
    """Approve or reject one Pending leave request -- the single path for the
    web, bulk and mobile approvals (QA BUG-31/32/33, BUG-36). The request
    leaves Pending in the same statement that checks it, so approving twice
    can't deduct the balance twice, and a decided request can't be flipped.
    On approval the day is marked 'Approved Leave' (or 'Half Day') and the
    leave balance -- and comp-off minutes for a Comp-off leave -- deducted.

    No overdraft (backend evaluation 2026-12-17): a paid leave type needs
    used + this request <= the year's total, and a Comp-off leave needs the
    earned minutes still available. Each check is a conditional UPDATE in
    one transaction with the status change, so two approvals at once can't
    both pass on the same last day. Unpaid types and requests without a
    type have no balance to protect. Raises LeaveBalanceShort (nothing
    changed) when the balance is short; returns (employee_id, leave_date),
    or None if the request isn't Pending."""
    with transaction(db):
        cursor.execute(
            "UPDATE leave_requests SET status=%s WHERE id=%s AND status='Pending' "
            "RETURNING employee_id, leave_date, COALESCE(is_half_day, 0), leave_type_id",
            (action, lid),
        )
        row = cursor.fetchone()
        if not row:
            return None
        emp_id, leave_date, is_half, leave_type_id = row
        if action != "Approved":
            return emp_id, leave_date
        att_type = 'Half Day' if is_half else 'Approved Leave'
        cursor.execute("""
            INSERT INTO attendance (employee_id, date, attendance_type)
            VALUES (%s, %s, %s)
            ON CONFLICT (employee_id, date) DO UPDATE SET attendance_type=%s
        """, (emp_id, leave_date, att_type, att_type))
        deduction = 0.5 if is_half else 1
        if not leave_type_id:
            return emp_id, leave_date
        year = leave_date.year if hasattr(leave_date, 'year') else company_today().year
        cursor.execute("SELECT name, COALESCE(is_paid, 1), COALESCE(annual_quota, 0) FROM leave_types "
                       "WHERE id=%s", (leave_type_id,))
        lt_name, lt_paid, lt_quota = cursor.fetchone() or ("", 1, 0)
        is_compoff = lt_name == 'Comp-off'
        # Comp-off days are counted in minutes (below); unpaid leave has no
        # balance. Every other type must fit in what's left this year.
        guarded = bool(lt_paid) and not is_compoff
        cursor.execute("""
            INSERT INTO leave_balances (employee_id, leave_type_id, year, total_days, used_days)
            VALUES (%s, %s, %s, %s, 0)
            ON CONFLICT (employee_id, leave_type_id, year) DO NOTHING
        """, (emp_id, leave_type_id, year, lt_quota))
        cursor.execute(
            "UPDATE leave_balances SET used_days = used_days + %s "
            "WHERE employee_id=%s AND leave_type_id=%s AND year=%s"
            + (" AND used_days + %s <= COALESCE(total_days, 0)" if guarded else "")
            + " RETURNING used_days",
            (deduction, emp_id, leave_type_id, year) + ((deduction,) if guarded else ()),
        )
        if cursor.fetchone() is None:
            raise LeaveBalanceShort(
                f"Insufficient balance: {emp_id} has less than {deduction:g} day(s) of {lt_name or 'this leave'} "
                f"left for {year}.")
        if is_compoff:
            cursor.execute("SELECT COALESCE(compoff_minutes_per_day,480) FROM company_settings LIMIT 1")
            mpd_row = cursor.fetchone()
            mpd = int(mpd_row[0]) if mpd_row else 480
            deduct_minutes = int(deduction * mpd)
            cursor.execute(
                "UPDATE compoff_balance SET used_minutes = used_minutes + %s "
                "WHERE employee_id=%s AND COALESCE(earned_minutes,0) - COALESCE(used_minutes,0) >= %s "
                "RETURNING used_minutes",
                (deduct_minutes, emp_id, deduct_minutes),
            )
            if cursor.fetchone() is None:
                raise LeaveBalanceShort(
                    f"Insufficient balance: {emp_id} has less than {deduction:g} comp-off day(s) earned and unused.")
    return emp_id, leave_date


@leave_bp.route("/leave_action/<int:lid>", methods=["POST"])
@admin_required
@require_access("leaves", "edit")
def leave_action(lid):
    action = request.form.get("action", "")
    if action not in ("Approved", "Rejected"):
        return redirect(tpath("/leave_holidays?tab=leaves"))

    db = get_db_connection()
    cursor = db.cursor(buffered=True)

    # Fetch leave + employee details before updating
    cursor.execute("""
        SELECT lr.employee_id, lr.leave_date, lr.reason,
               e.name, e.email, COALESCE(lr.is_half_day, 0), COALESCE(e.email_alerts_enabled, 1)
        FROM leave_requests lr
        JOIN employees e ON e.employee_id = lr.employee_id
        WHERE lr.id = %s
    """, (lid,))
    leave_row = cursor.fetchone()
    if leave_row and (hr_scope_denied(leave_row[0]) or manager_scope_denied(leave_row[0])
                      or _approving_own_record(leave_row[0])):
        cursor.close()
        db.close()
        return "Forbidden", 403

    try:
        decided = _decide_leave(cursor, db, lid, action) if leave_row else None
    except LeaveBalanceShort as short:
        cursor.close()
        db.close()
        flash(str(short).split(": ", 1)[-1], "error")
        return redirect(tpath("/leave_holidays?tab=leaves"))
    if not decided:
        cursor.close()
        db.close()
        flash("This leave request was already processed." if leave_row else "Leave request not found.", "warning")
        return redirect(tpath("/leave_holidays?tab=leaves"))

    db.commit()
    invalidate_pending_counts_cache()   # refresh the sidebar badges now (QA UX-01)
    cursor.close()
    db.close()
    if leave_row:
        _audit(f"leave_{action.lower()}", "leave_requests", lid,
               f"Employee {leave_row[0]} leave on {leave_row[1]} -- {action}")

    # Send email + in-app notification to employee
    if leave_row:
        emp_id, leave_date, reason, emp_name, emp_email, _, email_alerts_enabled = leave_row
        icon = "✅" if action == "Approved" else "❌"
        _create_notification(
            'employee',
            f"{icon} Leave Request {action}",
            f"Your leave request for {leave_date} has been {action.lower()}.",
            emp_id
        )
        if not email_alerts_enabled:
            flash(f"Leave {action} -- email alerts are disabled for {emp_name}, only in-app notification sent.", "success")
        elif not emp_email:
            flash(f"Leave {action} but no email on record for {emp_name} -- notification not sent.", "warning")
        else:
            cfg_row = get_email_config()
            if not cfg_row:
                flash("Leave updated but SMTP not configured -- email not sent.", "warning")
            else:
                color = "#16a34a" if action == "Approved" else "#dc2626"
                icon = "✅" if action == "Approved" else "❌"
                date_str = leave_date.strftime('%d %b %Y') if hasattr(leave_date, 'strftime') else str(leave_date)
                _safe_name = _html.escape(str(emp_name))
                _safe_reason = _html.escape(str(reason)) if reason else '--'
                html_body = f"""
<div style="font-family:Arial,sans-serif;max-width:520px;margin:0 auto;background:#fff;border-radius:12px;
     overflow:hidden;box-shadow:0 4px 20px rgba(0,0,0,.1);">
  <div style="background:linear-gradient(135deg,{color},{color}cc);padding:24px;color:white;text-align:center;">
    <h2 style="margin:0;font-size:22px;">{icon} Leave {action}</h2>
    <p style="margin:4px 0 0;opacity:.85;font-size:13px;">HRzest.com</p>
  </div>
  <div style="padding:28px 32px;">
    <p style="font-size:15px;color:#1e293b;">Hi <strong>{_safe_name}</strong>,</p>
    <p style="font-size:14px;color:#475569;margin-top:10px;">
      Your leave request for <strong>{date_str}</strong> has been
      <strong style="color:{color};">{action.lower()}</strong>.
    </p>
    <div style="background:#f8fafc;border-left:4px solid {color};border-radius:8px;padding:14px 18px;margin:20px 0;">
      <p style="margin:0;font-size:13px;color:#64748b;">📅 <strong>Date:</strong> {date_str}</p>
      <p style="margin:6px 0 0;font-size:13px;color:#64748b;">📝 <strong>Reason:</strong> {_safe_reason}</p>
      <p style="margin:6px 0 0;font-size:13px;color:#64748b;">📌 <strong>Status:</strong> <span style="color:{color};font-weight:700;">{action}</span></p>
    </div>
    <p style="font-size:13px;color:#94a3b8;margin-top:20px;">For queries, contact your HR administrator.</p>
  </div>
  <div style="background:#f1f5f9;padding:14px;text-align:center;font-size:11px;color:#94a3b8;">
    HRzest.com &bull; Automated Notification
  </div>
</div>"""
                send_email_async(emp_email, f"Leave {action} -- {date_str}", html_body, cfg_row)
                flash(f"{icon} Leave {action} -- notification queued for {emp_email}", "success")

    return redirect(tpath("/leave_holidays?tab=leaves"))


@leave_bp.route("/leave_calendar")
@admin_required
@require_access("leaves")
def leave_calendar():
    import calendar as cal_mod
    from collections import defaultdict
    today = company_today()
    year = int_param(request.args.get("year", today.year))
    month = int_param(request.args.get("month", today.month))
    if month < 1:
        month = 12
        year -= 1
    if month > 12:
        month = 1
        year += 1

    _, last_day = cal_mod.monthrange(year, month)
    start_date = datetime.date(year, month, 1)
    end_date = datetime.date(year, month, last_day)

    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    _hr, _hr_args = hr_scope_column(alias="e")
    _mgr, _mgr_args = manager_scope_column(alias="e")
    cursor.execute(f"""
        SELECT lr.leave_date, e.name, lr.employee_id,
               COALESCE(lr.is_half_day,0),
               COALESCE(lt.name,'Leave') AS leave_type,
               lr.half_day_session
        FROM leave_requests lr
        JOIN employees e ON lr.employee_id = e.employee_id
        LEFT JOIN leave_types lt ON lr.leave_type_id = lt.id
        WHERE lr.status = 'Approved'
          AND lr.leave_date BETWEEN %s AND %s {_hr} {_mgr}
        ORDER BY lr.leave_date, e.name
    """, (start_date, end_date) + _hr_args + _mgr_args)  # nosec B608
    cal_data = defaultdict(list)
    for ld, name, eid, half, ltype, sess in cursor.fetchall():
        day = ld.day if hasattr(ld, 'day') else int(str(ld)[8:10])
        cal_data[day].append({"name": name, "emp_id": eid,
                              "is_half": bool(half), "leave_type": ltype,
                              "session": sess or "Morning"})

    pending_leaves, pending_resignations, pending_tickets = get_pending_counts()
    cursor.close()
    db.close()

    prev_m = month - 1 if month > 1 else 12
    prev_y = year if month > 1 else year - 1
    next_m = month + 1 if month < 12 else 1
    next_y = year if month < 12 else year + 1

    return render_template("leave_calendar.html",
                           cal_weeks=cal_mod.monthcalendar(year, month),
                           active_nav="leaves",
                           cal_data=dict(cal_data),
                           year=year, month=month,
                           month_name=cal_mod.month_name[month],
                           today=today,
                           prev_m=prev_m, prev_y=prev_y,
                           next_m=next_m, next_y=next_y,
                           pending_leaves=pending_leaves,
                           pending_resignations=pending_resignations,
                           pending_tickets=pending_tickets,
                           )


@leave_bp.route("/request_resignation", methods=["POST"])
@any_user_required
def request_resignation():
    emp_id = self_service_emp_id()
    if not emp_id:
        return redirect(tpath("/login"))
    last_working_day = request.form.get("last_working_day", "").strip()
    reason = request.form.get("resign_reason", "").strip()
    if not reason or not last_working_day:
        return redirect(self_service_return_path("#resign"))

    try:
        lwd = datetime.datetime.strptime(last_working_day, "%Y-%m-%d").date()
    except ValueError:
        return redirect(self_service_return_path("#resign"))

    min_lwd = company_today() + datetime.timedelta(days=30)
    if lwd < min_lwd:
        return redirect(self_service_return_path("#resign"))

    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    emp_name = session.get("employee_name")
    if not emp_name:
        cursor.execute("SELECT name FROM employees WHERE employee_id=%s", (emp_id,))
        _name_row = cursor.fetchone()
        emp_name = _name_row[0] if _name_row else emp_id
    cursor.execute(
        "INSERT INTO resignation_requests (employee_id, last_working_day, reason) VALUES (%s,%s,%s)",
        (emp_id, last_working_day, reason)
    )
    db.commit()
    invalidate_pending_counts_cache()   # refresh the sidebar badges now (QA UX-01)
    cursor.close()
    db.close()

    config = get_email_config()
    if config:
        _safe_name = _html.escape(str(emp_name))
        _safe_eid = _html.escape(str(emp_id))
        _safe_lwd = _html.escape(str(last_working_day))
        _safe_reason = _html.escape(str(reason))
        html_body = f"""
<div style="font-family:Arial,sans-serif;max-width:520px;margin:0 auto;background:#fff;border-radius:12px;
     overflow:hidden;box-shadow:0 4px 20px rgba(0,0,0,.1);">
  <div style="background:linear-gradient(135deg,#ef4444,#b91c1c);padding:24px;color:white;text-align:center;">
    <h2 style="margin:0;font-size:20px;">⚠️ Resignation Notice Received</h2>
    <p style="margin:4px 0 0;opacity:.85;font-size:13px;">HRzest.com</p>
  </div>
  <div style="padding:24px;">
    <table style="width:100%;border-collapse:collapse;font-size:14px;">
      <tr style="background:#f8f9fc;"><td style="padding:10px 14px;color:#555;font-weight:600;width:160px;">Employee</td>
          <td style="padding:10px 14px;">{_safe_name}</td></tr>
      <tr><td style="padding:10px 14px;color:#555;font-weight:600;">Employee ID</td><td style="padding:10px 14px;">{_safe_eid}</td></tr>
      <tr style="background:#f8f9fc;"><td style="padding:10px 14px;color:#555;font-weight:600;">Last Working Day</td>
          <td style="padding:10px 14px;">{_safe_lwd}</td></tr>
      <tr><td style="padding:10px 14px;color:#555;font-weight:600;">Reason</td><td style="padding:10px 14px;">{_safe_reason}</td></tr>
    </table>
    <p style="margin-top:20px;padding:12px 16px;background:#fee2e2;border-radius:8px;color:#991b1b;font-size:13px;">
      Please log in to the <strong>Admin Panel → Resignations</strong> to accept or decline this resignation request.
    </p>
  </div>
</div>"""
        for admin_email in get_admin_emails():
            send_email_async(
                admin_email,
                f"Resignation Notice -- {emp_name} (Last day: {last_working_day})",
                html_body, config
            )

    return redirect(self_service_return_path("?resigned=1#resign"))


@leave_bp.route("/resignation_action/<int:rid>", methods=["POST"])
@admin_required
@require_access("resignations", "edit")
def resignation_action(rid):
    action = request.form.get("action", "")
    if action not in ("Accepted", "Declined"):
        return redirect(tpath("/resignations"))

    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("""
        SELECT rr.employee_id, rr.last_working_day, rr.reason,
               e.name, e.email, COALESCE(e.email_alerts_enabled, 1)
        FROM resignation_requests rr
        JOIN employees e ON e.employee_id = rr.employee_id
        WHERE rr.id = %s
    """, (rid,))
    resign_row = cursor.fetchone()
    if resign_row and (hr_scope_denied(resign_row[0]) or manager_scope_denied(resign_row[0])
                       or _approving_own_record(resign_row[0])):
        cursor.close()
        db.close()
        return "Forbidden", 403
    cursor.execute("UPDATE resignation_requests SET status=%s WHERE id=%s", (action, rid))
    db.commit()
    invalidate_pending_counts_cache()   # refresh the sidebar badges now (QA UX-01)
    cursor.close()
    db.close()
    if resign_row:
        _audit(f"resignation_{action.lower()}", "resignation_requests", rid,
               f"Employee {resign_row[0]} resignation {action}")

    if resign_row:
        emp_id, lwd, reason, emp_name, emp_email, email_alerts_enabled = resign_row
        icon = "✅" if action == "Accepted" else "❌"
        _create_notification(
            'employee',
            f"{icon} Resignation {action}",
            f"Your resignation request has been {action.lower()}.",
            emp_id
        )
        if emp_email and email_alerts_enabled:
            cfg_row = get_email_config()
            if cfg_row:
                color = "#16a34a" if action == "Accepted" else "#dc2626"
                icon = "✅" if action == "Accepted" else "❌"
                lwd_str = lwd.strftime('%d %b %Y') if hasattr(lwd, 'strftime') else str(lwd)
                _safe_name = _html.escape(str(emp_name))
                _safe_reason = _html.escape(str(reason)) if reason else '--'
                html_body = f"""
<div style="font-family:Arial,sans-serif;max-width:520px;margin:0 auto;background:#fff;border-radius:12px;
     overflow:hidden;box-shadow:0 4px 20px rgba(0,0,0,.1);">
  <div style="background:linear-gradient(135deg,{color},{color}cc);padding:24px;color:white;text-align:center;">
    <h2 style="margin:0;font-size:22px;">{icon} Resignation {action}</h2>
    <p style="margin:4px 0 0;opacity:.85;font-size:13px;">HRzest.com</p>
  </div>
  <div style="padding:28px 32px;">
    <p style="font-size:15px;color:#1e293b;">Hi <strong>{_safe_name}</strong>,</p>
    <p style="font-size:14px;color:#475569;margin-top:10px;">
      Your resignation request has been <strong style="color:{color};">{action.lower()}</strong>.
    </p>
    <div style="background:#f8fafc;border-left:4px solid {color};border-radius:8px;padding:14px 18px;margin:20px 0;">
      <p style="margin:0;font-size:13px;color:#64748b;">📅 <strong>Last Working Day:</strong> {lwd_str}</p>
      <p style="margin:6px 0 0;font-size:13px;color:#64748b;">📝 <strong>Reason:</strong> {_safe_reason}</p>
      <p style="margin:6px 0 0;font-size:13px;color:#64748b;">📌 <strong>Status:</strong> <span style="color:{color};font-weight:700;">{action}</span></p>
    </div>
    <p style="font-size:13px;color:#94a3b8;margin-top:20px;">For queries, contact your HR administrator.</p>
  </div>
  <div style="background:#f1f5f9;padding:14px;text-align:center;font-size:11px;color:#94a3b8;">
    HRzest.com &bull; Automated Notification
  </div>
</div>"""
                send_email_async(emp_email, f"Resignation {action} -- {emp_name}", html_body, cfg_row)

    return redirect(tpath("/resignations"))


def _email_leave_decision(emp_email, emp_name, leave_date, action, cfg_row):
    """The short "your leave was approved / rejected" email (bulk approvals
    on the website, and the app's approvals). The caller checks that the
    employee has an email, alerts on and SMTP set up."""
    color = "#16a34a" if action == "Approved" else "#dc2626"
    icon = "✅" if action == "Approved" else "❌"
    date_str = leave_date.strftime('%d %b %Y') if hasattr(leave_date, 'strftime') else str(leave_date)
    _safe_name = _html.escape(str(emp_name))
    html_body = f"""
<div style="font-family:Arial,sans-serif;max-width:520px;margin:0 auto;background:#fff;border-radius:12px;overflow:hidden;">
  <div style="background:{color};padding:20px;color:white;text-align:center;">
    <h2 style="margin:0;">{icon} Leave {action}</h2>
  </div>
  <div style="padding:24px;">
    <p>Hi <strong>{_safe_name}</strong>, your leave request for <strong>{date_str}</strong> has been
    <strong style="color:{color};">{action.lower()}</strong>.</p>
    <p style="font-size:12px;color:#94a3b8;margin-top:16px;">HRzest.com &bull; Automated Notification</p>
  </div>
</div>"""
    send_email_async(emp_email, f"Leave {action} -- {date_str}", html_body, cfg_row)


def _api_email_leave_decisions(decided, action):
    """Email each decided request's employee (rows of employee_id,
    leave_date) the same note the website's bulk approval sends."""
    if not decided:
        return
    cfg_row = get_email_config()
    if not cfg_row:
        return
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        for emp_id, leave_date in decided:
            cursor.execute("SELECT name, email, COALESCE(email_alerts_enabled, 1) FROM employees "
                           "WHERE employee_id=%s", (emp_id,))
            emp = cursor.fetchone()
            if emp and emp[1] and emp[2]:
                _email_leave_decision(emp[1], emp[0], leave_date, action, cfg_row)
    finally:
        cursor.close()
        db.close()


@leave_bp.route("/bulk_leave_action", methods=["POST"])
@admin_required
@require_access("leaves", "edit")
def bulk_leave_action():
    action = request.form.get("action", "")
    raw_ids = request.form.getlist("leave_ids")
    if action not in ("Approved", "Rejected") or not raw_ids:
        return redirect(tpath("/leave_holidays?tab=leaves"))
    try:
        ids = [int(i) for i in raw_ids]
    except ValueError:
        return redirect(tpath("/leave_holidays?tab=leaves"))

    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    done = 0
    short = 0
    cfg_row = get_email_config()

    for lid in ids:
        cursor.execute("""
            SELECT lr.employee_id, lr.leave_date, lr.reason, e.name, e.email, COALESCE(e.email_alerts_enabled, 1)
            FROM leave_requests lr
            JOIN employees e ON e.employee_id = lr.employee_id
            WHERE lr.id = %s AND lr.status = 'Pending'
        """, (lid,))
        row = cursor.fetchone()
        if not row:
            continue
        emp_id, leave_date, _reason, emp_name, emp_email, email_alerts_enabled = row
        # Same guards as a single approval, including no self-approval for
        # HR/manager sessions, which the bulk path used to skip (QA SEC-11).
        if hr_scope_denied(emp_id) or manager_scope_denied(emp_id) or _approving_own_record(emp_id):
            continue
        # Same decision path as a single approval: deducts the balance and
        # handles half days, which the bulk path used to skip (QA BUG-36).
        try:
            if not _decide_leave(cursor, db, lid, action):
                continue
        except LeaveBalanceShort:
            short += 1
            continue
        done += 1
        if emp_email and cfg_row and email_alerts_enabled:
            _email_leave_decision(emp_email, emp_name, leave_date, action, cfg_row)

    db.commit()
    invalidate_pending_counts_cache()   # refresh the sidebar badges now (QA UX-01)
    cursor.close()
    db.close()
    flash(f"Bulk action: {action} applied to {done} leave request(s)."
          + (f" {short} not approved: not enough leave balance left." if short else ""),
          "success" if not short else "warning")
    return redirect(tpath("/leave_holidays?tab=leaves"))


@leave_bp.route("/api/holidays", methods=["POST"])
@api_required
@api_require_access("leaves", "edit")
def api_add_holiday():
    """Adding a company holiday changes payroll working days, so it needs
    Leaves edit access in Roles & Access -- like the website's /add_holiday
    and DELETE /api/holidays/<id> (security review route audit, 2026-11).
    Listing stays open to every admin-side token (GET below)."""
    data = request.get_json(silent=True) or {}
    date = str(data.get("date") or "").strip()
    name = str(data.get("name") or "").strip()
    if not date or not name:
        return jsonify({"ok": False, "msg": "Validation error: a date and a name are required."}), 400
    try:
        datetime.date.fromisoformat(date)
    except ValueError:
        return jsonify({"ok": False, "msg": "Validation error: the date must look like 2026-12-25."}), 400
    if len(name) > 100:
        return jsonify({"ok": False, "msg": "Validation error: the name must be 100 characters or fewer."}), 400
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        cursor.execute("INSERT INTO holidays (date, name) VALUES (%s,%s)", (date, name))
        db.commit()
    except Exception:
        app_log.error("API holiday insert failed", exc_info=True)
        db.rollback()
        cursor.close()
        db.close()
        return jsonify({"ok": False, "msg": "Save failed: that date may already be a holiday."}), 400
    cursor.close()
    db.close()
    return jsonify({"ok": True})


@leave_bp.route("/api/holidays", methods=["GET"])
@api_required
@data_cache("leave")
def api_holidays():
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT id, date, name FROM holidays ORDER BY date")
    rows = cursor.fetchall()
    cursor.close()
    db.close()
    return jsonify({"ok": True, "holidays": [{"id": r[0], "date": str(r[1]), "name": r[2]} for r in rows]})


# Bearer-token twins of utils.helpers.manager_scope_subquery/_denied --
# api_role_required's identity lives in g.api_user (an admin_users
# username set by @api_required), not session, so the session-based
# helpers would silently no-op on every mobile request. Scoped to just
# manager (not also HR) since these API routes have no HR-scoping of
# their own either -- adding manager-only scoping here keeps mobile
# manager consistent with the web manager scope just added to
# leave_holidays()/leave_action()/etc, without changing existing HR
# mobile behavior, which is a separate, pre-existing gap.
def _api_manager_scope_subquery(alias=""):
    """The token caller's team scope (security review 2026-11-20): any
    team-scoped role (Settings -> Roles & Access), HR included, through the
    shared token-aware helper; plus the legacy built-in manager's direct
    reports. Before, only the built-in manager was scoped, so a team-scoped
    HR's token saw and acted on the whole company."""
    frag, params = hr_scope_subquery(alias)
    if frag:
        return frag, params
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT role FROM admin_users WHERE username=%s", (g.api_user,))
    role_row = cursor.fetchone()
    cursor.close()
    db.close()
    if not role_row or role_row[0] != MANAGER_ROLE:
        return "", ()
    col = f"{alias}.employee_id" if alias else "employee_id"
    return f"AND {col} IN (SELECT employee_id FROM employees WHERE manager_id=%s)", (g.api_user,)  # nosec B608


def _api_manager_scope_denied(emp_id):
    if hr_scope_denied(emp_id):
        return True
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT role FROM admin_users WHERE username=%s", (g.api_user,))
    role_row = cursor.fetchone()
    if not role_row or role_row[0] != MANAGER_ROLE:
        cursor.close()
        db.close()
        return False
    if emp_id == g.api_user:
        cursor.close()
        db.close()
        return False
    cursor.execute("SELECT manager_id FROM employees WHERE employee_id=%s", (emp_id,))
    row = cursor.fetchone()
    cursor.close()
    db.close()
    return not row or row[0] != g.api_user


def _approving_own_record(emp_id):
    """Block self-approval: the scope helpers deliberately let a role-holder
    see their own request in a shared list, but nobody may approve/reject
    their own leave, resignation or overtime. Applies to every role except
    the owner Administrator (security review 2026-11-20: it used to cover only
    the built-in hr/manager keys, so any custom role such as a "Team Lead"
    with leaves:edit could approve its own leave or credit its own comp-off).
    The rule lives in utils.helpers.own_record_denied, shared with the other
    pay-affecting write routes.
    """
    return own_record_denied(emp_id)


def _api_approving_own_record(emp_id):
    """Bearer-token twin of _approving_own_record() -- see its docstring."""
    return own_record_denied(emp_id)


@leave_bp.route("/api/leave_requests", methods=["GET"])
@api_required
@api_require_access("leaves")
@data_cache("leave")
def api_leave_requests():
    _mgr_join, _mgr_args = _api_manager_scope_subquery(alias="lr")
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(f"""
        SELECT lr.id, lr.employee_id, e.name, lr.leave_date, lr.reason, lr.status, lr.created_at AS requested_at,
               lt.name, COALESCE(lr.is_half_day, 0), lr.half_day_session, e.department
        FROM leave_requests lr
        JOIN employees e ON lr.employee_id = e.employee_id
        LEFT JOIN leave_types lt ON lt.id = lr.leave_type_id
        WHERE 1=1 {_mgr_join}
        ORDER BY lr.created_at DESC
    """, _mgr_args)  # nosec B608
    rows = cursor.fetchall()
    cursor.close()
    db.close()
    return jsonify({"ok": True, "leaves": [
        {"id": r[0], "employee_id": r[1], "name": r[2],
         "leave_date": str(r[3]) if r[3] else None,
         "reason": r[4], "status": r[5],
         "requested_at": str(r[6]) if r[6] else None,
         "leave_type": r[7], "is_half_day": bool(r[8]), "half_day_session": r[9] if r[8] else None,
         "department": r[10]}
        for r in rows
    ]})


@leave_bp.route("/api/leave_requests/<int:lid>/action", methods=["POST"])
@api_required
@api_require_access("leaves", "edit")
def api_leave_action(lid):
    data = request.get_json(silent=True) or {}
    raw_action = data.get("action", "").strip().lower()
    if raw_action in ("approved", "approve"):
        action = "Approved"
    elif raw_action in ("declined", "decline", "rejected", "reject"):
        # Leaves use 'Rejected' everywhere ('Declined' is the resignation
        # vocabulary); the app's "Decline" maps to it (QA BUG-33).
        action = "Rejected"
    else:
        return jsonify({"ok": False, "msg": "Validation error: action must be Approved or Declined."}), 400
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT employee_id, leave_date FROM leave_requests WHERE id=%s", (lid,))
    row = cursor.fetchone()
    if row and (_api_manager_scope_denied(row[0]) or _api_approving_own_record(row[0])):
        cursor.close()
        db.close()
        return jsonify({"ok": False, "msg": "Leave request not found."}), 404
    # Same decision path as the web approval (QA BUG-32): only from Pending,
    # and approving deducts the balance and marks the day.
    try:
        decided = _decide_leave(cursor, db, lid, action) if row else None
    except LeaveBalanceShort as short:
        cursor.close()
        db.close()
        return jsonify({"ok": False, "msg": str(short)}), 409
    db.commit()
    invalidate_pending_counts_cache()   # refresh the sidebar badges now (QA UX-01)
    cursor.close()
    db.close()
    if not row:
        return jsonify({"ok": False, "msg": "Leave request not found."}), 404
    if not decided:
        return jsonify({"ok": False, "msg": "This leave request was already processed."}), 409
    icon = "✅" if action == "Approved" else "❌"
    _create_notification(
        'employee',
        f"{icon} Leave Request {action}",
        f"Your leave request for {row[1]} has been {action.lower()}.",
        row[0]
    )
    _api_email_leave_decisions([row], action)
    return jsonify({"ok": True, "status": action})


@leave_bp.route("/api/leave_requests/bulk_action", methods=["POST"])
@api_required
@api_require_access("leaves", "edit")
def api_bulk_leave_action():
    """The app's twin of the website's /bulk_leave_action: approve or reject
    several pending requests at once, each through the single decision path
    (_decide_leave) with the same guards -- the caller's team only, never
    their own record. Body: {"action": "approve"|"reject", "ids": [...]}."""
    data = request.get_json(silent=True) or {}
    raw_action = str(data.get("action") or "").strip().lower()
    action = {"approve": "Approved", "approved": "Approved",
              "reject": "Rejected", "rejected": "Rejected", "decline": "Rejected"}.get(raw_action)
    ids = data.get("ids")
    if not action or not isinstance(ids, list) or not ids or len(ids) > 200 \
            or not all(isinstance(i, int) or (isinstance(i, str) and i.isdigit()) for i in ids):
        return jsonify({"ok": False, "msg": "Validation error: send an action and up to 200 request ids."}), 400
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    decided = []
    short = 0
    for lid in dict.fromkeys(int(i) for i in ids):
        cursor.execute("SELECT employee_id, leave_date FROM leave_requests WHERE id=%s AND status='Pending'", (lid,))
        row = cursor.fetchone()
        if not row or _api_manager_scope_denied(row[0]) or _api_approving_own_record(row[0]):
            continue
        try:
            if _decide_leave(cursor, db, lid, action):
                decided.append(row)
        except LeaveBalanceShort:
            short += 1
    db.commit()
    invalidate_pending_counts_cache()
    cursor.close()
    db.close()
    icon = "✅" if action == "Approved" else "❌"
    for emp_id, leave_date in decided:
        _create_notification('employee', f"{icon} Leave Request {action}",
                             f"Your leave request for {leave_date} has been {action.lower()}.", emp_id)
    _api_email_leave_decisions(decided, action)
    return jsonify({"ok": True, "status": action, "done": len(decided), "skipped": len(ids) - len(decided),
                    "short_balance": short})


@leave_bp.route("/api/leave_balances", methods=["GET"])
@api_required
@api_require_access("leaves")
def api_leave_balances():
    """The website's Leave Balance page for the app: every active leave type
    and each employee's total / used / remaining for the year (the caller's
    team only)."""
    year = int_param(request.args.get("year") or company_today().year)
    if not 2000 <= year <= 2100:
        return jsonify({"ok": False, "msg": "Validation error: choose a year between 2000 and 2100."}), 400
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        leave_types, emp_balances = _leave_balance_grid(cursor, db, year)
    finally:
        cursor.close()
        db.close()
    return jsonify({
        "ok": True, "year": year,
        "types": [{"id": t[0], "name": t[1], "annual_quota": t[2]} for t in leave_types],
        "employees": [
            {"employee_id": eid, "name": e["name"], "department": e["dept"],
             "leaves": [{"leave_type_id": x["lt_id"], "name": x["lt_name"], "total": x["total"],
                         "used": x["used"], "remaining": x["remaining"]} for x in e["leaves"]]}
            for eid, e in emp_balances.items()
        ],
    })


@leave_bp.route("/api/leave_balances", methods=["POST"])
@api_required
@api_require_access("leaves", "edit")
def api_set_leave_balance():
    """The app's twin of /set_leave_balance: one employee's yearly total for
    one leave type, with the same rules (the caller's team only; nobody below
    the owner sets their own balance)."""
    data = request.get_json(silent=True) or {}
    emp_id = str(data.get("employee_id") or "").strip()
    lt_id, total, year = data.get("leave_type_id"), data.get("total_days"), data.get("year") or company_today().year

    def whole(v):
        return isinstance(v, int) and not isinstance(v, bool) or (isinstance(v, str) and v.isdigit())

    if not emp_id or not all(whole(v) for v in (lt_id, total, year)):
        return jsonify({"ok": False,
                        "msg": "Validation error: send employee_id, leave_type_id, total_days and year."}), 400
    lt_id, total, year = int(lt_id), int(total), int(year)
    if not 0 <= total <= 366:
        return jsonify({"ok": False, "msg": "Validation error: total days must be 0-366."}), 400
    if not 2000 <= year <= 2100:
        return jsonify({"ok": False, "msg": "Validation error: choose a year between 2000 and 2100."}), 400
    if hr_scope_denied(emp_id):
        return jsonify({"ok": False, "msg": "Not found: that employee isn't in your team."}), 404
    if own_record_denied(emp_id):
        log_security_event("access.denied", "Role-holder tried to set their own leave balance (app)",
                           level="WARNING", identifier=emp_id, channel="mobile_api")
        return jsonify({"ok": False, "msg": "Access denied: you can't change your own leave balance. "
                                            "Ask the Administrator."}), 403
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        cursor.execute("SELECT 1 FROM employees WHERE employee_id=%s", (emp_id,))
        if not cursor.fetchone():
            return jsonify({"ok": False, "msg": "Not found: no such employee."}), 404
        cursor.execute("SELECT 1 FROM leave_types WHERE id=%s", (lt_id,))
        if not cursor.fetchone():
            return jsonify({"ok": False, "msg": "Validation error: no such leave type."}), 400
        cursor.execute("""
            INSERT INTO leave_balances (employee_id, leave_type_id, year, total_days, used_days)
            VALUES (%s, %s, %s, %s, 0)
            ON CONFLICT (employee_id, leave_type_id, year) DO UPDATE SET total_days=%s
        """, (emp_id, lt_id, year, total, total))
        db.commit()
    finally:
        cursor.close()
        db.close()
    return jsonify({"ok": True})


@leave_bp.route("/api/resignation_requests", methods=["GET"])
@api_required
@api_require_access("resignations")
@data_cache("leave")
def api_resignation_requests():
    _mgr_join, _mgr_args = _api_manager_scope_subquery(alias="rr")
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(f"""
        SELECT rr.id, rr.employee_id, e.name, rr.last_working_day, rr.reason, rr.status, rr.created_at AS requested_at
        FROM resignation_requests rr
        JOIN employees e ON rr.employee_id = e.employee_id
        WHERE 1=1 {_mgr_join}
        ORDER BY rr.created_at DESC
    """, _mgr_args)  # nosec B608
    rows = cursor.fetchall()
    cursor.close()
    db.close()
    return jsonify({"ok": True, "resignations": [
        {"id": r[0], "employee_id": r[1], "name": r[2],
         "last_working_day": str(r[3]) if r[3] else None,
         "reason": r[4], "status": r[5],
         "requested_at": str(r[6]) if r[6] else None}
        for r in rows
    ]})


@leave_bp.route("/api/resignation_requests/<int:rid>/action", methods=["POST"])
@api_required
@api_require_access("resignations", "edit")
def api_resignation_action(rid):
    data = request.get_json(silent=True) or {}
    action = data.get("action", "").strip()
    if action not in ("Accepted", "Declined"):
        return jsonify({"ok": False, "msg": "action must be Accepted or Declined"}), 400
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("""
        SELECT rr.employee_id, rr.last_working_day, rr.reason,
               e.name, e.email, COALESCE(e.email_alerts_enabled, 1)
        FROM resignation_requests rr
        JOIN employees e ON e.employee_id = rr.employee_id
        WHERE rr.id = %s
    """, (rid,))
    resign_row = cursor.fetchone()
    if resign_row and (_api_manager_scope_denied(resign_row[0]) or _api_approving_own_record(resign_row[0])):
        cursor.close()
        db.close()
        return jsonify({"ok": False, "msg": "Resignation request not found."}), 404
    cursor.execute("UPDATE resignation_requests SET status=%s WHERE id=%s", (action, rid))
    db.commit()
    invalidate_pending_counts_cache()   # refresh the sidebar badges now (QA UX-01)
    cursor.close()
    db.close()
    if not resign_row:
        return jsonify({"ok": True, "status": action})

    emp_id, lwd, reason, emp_name, emp_email, email_alerts_enabled = resign_row
    _audit(f"resignation_{action.lower()}", "resignation_requests", rid,
           f"Employee {emp_id} resignation {action}")
    icon = "✅" if action == "Accepted" else "❌"
    _create_notification(
        'employee',
        f"{icon} Resignation {action}",
        f"Your resignation request has been {action.lower()}.",
        emp_id
    )
    if emp_email and email_alerts_enabled:
        cfg_row = get_email_config()
        if cfg_row:
            color = "#16a34a" if action == "Accepted" else "#dc2626"
            lwd_str = lwd.strftime('%d %b %Y') if hasattr(lwd, 'strftime') else str(lwd)
            _safe_name = _html.escape(str(emp_name))
            _safe_reason = _html.escape(str(reason)) if reason else '--'
            html_body = f"""
<div style="font-family:Arial,sans-serif;max-width:520px;margin:0 auto;background:#fff;border-radius:12px;
     overflow:hidden;box-shadow:0 4px 20px rgba(0,0,0,.1);">
  <div style="background:linear-gradient(135deg,{color},{color}cc);padding:24px;color:white;text-align:center;">
    <h2 style="margin:0;font-size:22px;">{icon} Resignation {action}</h2>
    <p style="margin:4px 0 0;opacity:.85;font-size:13px;">HRzest.com</p>
  </div>
  <div style="padding:28px 32px;">
    <p style="font-size:15px;color:#1e293b;">Hi <strong>{_safe_name}</strong>,</p>
    <p style="font-size:14px;color:#475569;margin-top:10px;">
      Your resignation request has been <strong style="color:{color};">{action.lower()}</strong>.
    </p>
    <div style="background:#f8fafc;border-left:4px solid {color};border-radius:8px;padding:14px 18px;margin:20px 0;">
      <p style="margin:0;font-size:13px;color:#64748b;">📅 <strong>Last Working Day:</strong> {lwd_str}</p>
      <p style="margin:6px 0 0;font-size:13px;color:#64748b;">📝 <strong>Reason:</strong> {_safe_reason}</p>
      <p style="margin:6px 0 0;font-size:13px;color:#64748b;">📌 <strong>Status:</strong> <span style="color:{color};font-weight:700;">{action}</span></p>
    </div>
    <p style="font-size:13px;color:#94a3b8;margin-top:20px;">For queries, contact your HR administrator.</p>
  </div>
  <div style="background:#f1f5f9;padding:14px;text-align:center;font-size:11px;color:#94a3b8;">
    HRzest.com &bull; Automated Notification
  </div>
</div>"""
            send_email_async(emp_email, f"Resignation {action} -- {emp_name}", html_body, cfg_row)

    return jsonify({"ok": True, "status": action})


@leave_bp.route("/api/employee/leave_request", methods=["POST"])
@employee_api_required
def api_employee_leave_request():
    """The app's leave form, with the website's fields and rules
    (_file_leave_request): leave_date_start / leave_date_end (or the older
    app's single leave_date), leave_type_id, is_half_day + half_day_session
    (Morning / Afternoon)."""
    emp_id = g.api_emp_id
    data = request.get_json(silent=True) or {}
    leave_start = str(data.get("leave_date_start") or data.get("leave_date") or "").strip()
    leave_end = str(data.get("leave_date_end") or "").strip() or leave_start
    reason = str(data.get("reason") or "").strip()
    if not leave_start or not reason:
        return jsonify({"ok": False, "msg": "Validation error: choose a date and give a reason."}), 400
    if len(reason) > 500:
        return jsonify({"ok": False, "msg": "Validation error: keep the reason under 500 characters."}), 400
    try:
        start_dt = datetime.date.fromisoformat(leave_start)
        end_dt = datetime.date.fromisoformat(leave_end)
    except ValueError:
        return jsonify({"ok": False, "msg": "Validation error: dates must be YYYY-MM-DD."}), 400
    is_half_day = 1 if data.get("is_half_day") in (True, 1, "1", "true", "on") else 0
    half_day_session = None
    if is_half_day:
        half_day_session = str(data.get("half_day_session") or "Morning")
        if half_day_session not in ("Morning", "Afternoon"):
            return jsonify({"ok": False, "msg": "Validation error: a half day is Morning or Afternoon."}), 400
    raw_type = data.get("leave_type_id")
    leave_type_id = None
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        if raw_type not in (None, ""):
            leave_type_id = int(raw_type) if str(raw_type).isdigit() else -1
            cursor.execute("SELECT 1 FROM leave_types WHERE id=%s AND is_active=1", (leave_type_id,))
            if not cursor.fetchone():
                return jsonify({"ok": False, "msg": "Validation error: that leave type isn't available."}), 400
        cursor.execute("SELECT name FROM employees WHERE employee_id=%s", (emp_id,))
        name_row = cursor.fetchone()
        emp_name = name_row[0] if name_row else emp_id
        date_label, error, status = _file_leave_request(cursor, emp_id, start_dt, end_dt, reason,
                                                        leave_type_id, is_half_day, half_day_session)
        if error:
            return jsonify({"ok": False, "msg": error}), status
        db.commit()
    finally:
        cursor.close()
        db.close()
    invalidate_pending_counts_cache()   # refresh the sidebar badges now (QA UX-01)
    _create_notification(
        'admin',
        "📋 New Leave Request",
        f"Employee {emp_id} has submitted a leave request for {date_label}. Reason: {reason}"
    )
    _email_admins_leave_request(emp_id, emp_name, date_label, reason)
    return jsonify({"ok": True, "msg": "Leave request submitted."})


@leave_bp.route("/api/employee/resign", methods=["POST"])
@employee_api_required
def api_employee_resign():
    emp_id = g.api_emp_id
    data = request.get_json() or {}
    last_working_day = data.get("last_working_day", "").strip()
    reason = data.get("reason", "").strip()
    if not last_working_day or not reason:
        return jsonify({"ok": False, "msg": "last_working_day and reason required"}), 400
    try:
        lwd = datetime.datetime.strptime(last_working_day, "%Y-%m-%d").date()
    except ValueError:
        return jsonify({"ok": False, "msg": "Invalid date format. Use YYYY-MM-DD"}), 400
    min_lwd = company_today() + datetime.timedelta(days=30)
    if lwd < min_lwd:
        return jsonify({"ok": False, "msg": "Last working day must be at least 30 days from today"}), 400
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT name FROM employees WHERE employee_id=%s", (emp_id,))
    emp = cursor.fetchone()
    emp_name = _html.escape(emp[0] if emp else emp_id)
    cursor.execute(
        "INSERT INTO resignation_requests (employee_id, last_working_day, reason) VALUES (%s,%s,%s)",
        (emp_id, last_working_day, reason)
    )
    db.commit()
    invalidate_pending_counts_cache()   # refresh the sidebar badges now (QA UX-01)
    _create_notification(
        'admin',
        "📤 New Resignation Request",
        f"Employee {emp_name} ({emp_id}) has submitted a resignation. Last working day: {last_working_day}."
    )
    config = get_email_config()
    if config:
        _safe_eid = _html.escape(str(emp_id))
        _safe_lwd = _html.escape(str(last_working_day))
        _safe_reason = _html.escape(str(reason))
        html_body = (
            f'<div style="font-family:Arial,sans-serif;max-width:520px;margin:0 auto;background:#fff;'
            f'border-radius:12px;overflow:hidden;">'
            f'<div style="background:linear-gradient(135deg,#ef4444,#b91c1c);padding:24px;color:white;text-align:center;">'
            f'<h2 style="margin:0;">⚠️ Resignation Notice Received</h2></div>'
            f'<div style="padding:24px;"><table style="width:100%;border-collapse:collapse;font-size:14px;">'
            f'<tr><td style="padding:10px;color:#555;font-weight:600;">Employee</td><td style="padding:10px;">{emp_name}</td></tr>'
            f'<tr><td style="padding:10px;color:#555;font-weight:600;">ID</td><td style="padding:10px;">{_safe_eid}</td></tr>'
            f'<tr><td style="padding:10px;color:#555;font-weight:600;">Last Working Day</td><td style="padding:10px;">{_safe_lwd}</td></tr>'
            f'<tr><td style="padding:10px;color:#555;font-weight:600;">Reason</td><td style="padding:10px;">{_safe_reason}</td></tr>'
            f'</table></div></div>'
        )
        for admin_email in get_admin_emails():
            send_email_async(
                admin_email,
                f"Resignation Notice -- {emp_name} (Last day: {last_working_day})",
                html_body, config
            )
    cursor.close()
    db.close()
    return jsonify({"ok": True, "msg": "Resignation submitted successfully."})


@leave_bp.route("/api/employee/leaves", methods=["GET"])
@employee_api_required
@data_cache("leave")
def api_employee_leaves():
    emp_id = g.api_emp_id
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("""
        SELECT lr.id, lr.leave_date, lr.reason, lr.status, lr.created_at,
               lt.name, COALESCE(lr.is_half_day, 0), lr.half_day_session
        FROM leave_requests lr LEFT JOIN leave_types lt ON lt.id = lr.leave_type_id
        WHERE lr.employee_id=%s
        ORDER BY lr.created_at DESC LIMIT 50
    """, (emp_id,))
    leaves = cursor.fetchall()
    approved = sum(1 for r in leaves if r[3] == "Approved")
    pending = sum(1 for r in leaves if r[3] == "Pending")
    rejected = sum(1 for r in leaves if r[3] == "Rejected")
    cursor.close()
    db.close()
    return jsonify({
        "ok": True,
        "summary": {"approved": approved, "pending": pending, "rejected": rejected, "total": len(leaves)},
        "leaves": [
            {"id": r[0], "leave_date": str(r[1]), "reason": r[2], "status": r[3], "created_at": str(r[4]),
             "leave_type": r[5], "is_half_day": bool(r[6]), "half_day_session": r[7] if r[6] else None}
            for r in leaves
        ],
    })


@leave_bp.route("/api/employee/cancel_leave/<int:lid>", methods=["POST"])
@employee_api_required
def api_employee_cancel_leave(lid):
    emp_id = g.api_emp_id
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    # Ownership enforced in SQL itself (id + employee_id), not just in Python --
    # a mismatched id/employee_id pair simply doesn't match any row, so this
    # can't be bypassed by refactoring the check out from under the query.
    cursor.execute("SELECT status, leave_date FROM leave_requests WHERE id=%s AND employee_id=%s", (lid, emp_id))
    row = cursor.fetchone()
    if not row:
        cursor.close()
        db.close()
        return jsonify({"ok": False, "msg": "Leave request not found."}), 404
    if row[0] != "Pending":
        cursor.close()
        db.close()
        return jsonify({"ok": False, "msg": f"Cannot cancel a leave that is already {row[0]}."}), 400
    if row[1] <= company_today():
        cursor.close()
        db.close()
        return jsonify({"ok": False, "msg": "Cannot cancel a leave for today or a past date."}), 400
    cursor.execute(
        "UPDATE leave_requests SET status='Cancelled', cancelled_at=NOW() WHERE id=%s",
        (lid,)
    )
    db.commit()
    invalidate_pending_counts_cache()   # refresh the sidebar badges now (QA UX-01)
    cursor.close()
    db.close()
    _audit("cancel_leave", "leave_requests", str(lid), f"Employee {emp_id} cancelled leave for {row[1]}")
    return jsonify({"ok": True, "msg": "Leave request cancelled."})


@leave_bp.route("/cancel_leave/<int:lid>", methods=["POST"])
@employee_required
def cancel_leave_web(lid):
    emp_id = session["employee_id"]
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT status, leave_date FROM leave_requests WHERE id=%s AND employee_id=%s", (lid, emp_id))
    row = cursor.fetchone()
    if not row:
        flash("Leave request not found.", "error")
    elif row[0] != "Pending":
        flash(f"Cannot cancel a leave that is already {row[0]}.", "error")
    elif row[1] <= company_today():
        flash("Cannot cancel a leave for today or a past date.", "error")
    else:
        cursor.execute(
            "UPDATE leave_requests SET status='Cancelled', cancelled_at=NOW() WHERE id=%s", (lid,)
        )
        db.commit()
        invalidate_pending_counts_cache()   # refresh the sidebar badges now (QA UX-01)
        flash("Leave request cancelled successfully.", "success")
        _audit("cancel_leave", "leave_requests", str(lid), f"Employee {emp_id} cancelled leave for {row[1]}")
    cursor.close()
    db.close()
    return redirect(tpath("/employee_portal?tab=leave#leave-history"))


def _submit_ot_request(emp_id, date_raw, hours_raw, reason_raw, start_raw=None, end_raw=None):
    """One overtime request from the web portal or the mobile app (see
    utils/overtime_requests.py): a From-To time, or (the older app) hours.
    -> (record id, approver's label, None) or (None, None, "Type: reason")."""
    try:
        start, end, window_minutes = otr.parse_window(start_raw, end_raw)
        day, minutes, reason = otr.parse_request(date_raw, None if start else hours_raw, reason_raw,
                                                 company_today())
    except otr.RequestError as exc:
        return None, None, str(exc)
    window = (start, end) if start else None
    if window:
        minutes = window_minutes
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        otr.check_window_after_shift(cursor, emp_id, window)
        oid = otr.submit(cursor, emp_id, day, minutes, reason, encrypt_amount, cfg.shift_rules().end, window)
        cursor.execute("SELECT name FROM employees WHERE employee_id=%s", (emp_id,))
        name_row = cursor.fetchone()
        approver = otr.approver_for(cursor, emp_id)
        db.commit()
    except otr.RequestError as exc:
        db.rollback()
        return None, None, str(exc)
    finally:
        cursor.close()
        db.close()
    invalidate_pending_counts_cache()
    _audit("request_overtime", "overtime_records", str(oid),
           f"Employee {emp_id} asked for {otr.asked(minutes, window)} on {day}; sent to {approver[1]}")
    otr.notify_approvers(emp_id, name_row[0] if name_row else "", day, minutes, reason, window, approver)
    return oid, approver[1], None


@leave_bp.route("/api/employee/request_overtime", methods=["POST"])
@employee_api_required
def api_employee_request_overtime():
    """JSON: date, start + end (HH:MM; the older app sends hours), reason."""
    data = request.get_json(silent=True) or {}
    oid, approver, err = _submit_ot_request(g.api_emp_id, data.get("date"), data.get("hours"), data.get("reason"),
                                            data.get("start"), data.get("end"))
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    return jsonify({"ok": True, "id": oid, "approver": approver,
                    "msg": f"Overtime request sent to {approver}. Only approved overtime is paid."})


@leave_bp.route("/request_overtime", methods=["POST"])
@any_user_required
def request_overtime():
    """The web portal's Earnings -> Overtime form."""
    emp_id = self_service_emp_id()
    if not emp_id:
        return redirect(tpath("/login"))
    _oid, approver, err = _submit_ot_request(emp_id, request.form.get("ot_date"), request.form.get("ot_hours"),
                                             request.form.get("ot_reason"), request.form.get("ot_start"),
                                             request.form.get("ot_end"))
    session["ot_form_msg"] = ["error", err] if err else [
        "ok", f"Overtime request sent to {approver}. Only approved overtime is paid."]
    return redirect(self_service_return_path("#earnings"))


@leave_bp.route("/api/employee/my_overtime", methods=["GET"])
@employee_api_required
@data_cache("leave")
def api_employee_my_overtime():
    emp_id = g.api_emp_id
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("""
        SELECT id, date, ot_minutes, ot_pay, status, notes, requested_by_employee, employee_reason,
               requested_minutes, requested_start, requested_end
        FROM overtime_records WHERE employee_id=%s ORDER BY date DESC LIMIT 30
    """, (emp_id,))
    rows = cursor.fetchall()
    approver = otr.approver_for(cursor, emp_id)[1]
    default_start, default_end = otr.default_window(cursor, emp_id)
    cursor.close()
    db.close()
    return jsonify({
        "ok": True,
        "approver": approver,       # whom a new request goes to
        "default_start": default_start, "default_end": default_end,     # the form's From-To to start at
        "records": [
            {"id": r[0], "date": str(r[1]), "ot_minutes": r[2], "ot_pay": float(r[3] or 0),
             "status": r[4], "notes": r[5], "self_requested": bool(r[6]), "reason": r[7],
             "requested_minutes": r[8],
             "start": otr.window_label(r[9], r[10])[:5] or None,
             "end": otr.window_label(r[9], r[10])[-5:] or None}
            for r in rows
        ]
    })


@leave_bp.route("/api/employee/holidays", methods=["GET"])
@employee_api_required
@data_cache("leave")
def api_employee_holidays():
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT date, name FROM holidays ORDER BY date")
    rows = cursor.fetchall()
    cursor.close()
    db.close()
    today = company_today()
    return jsonify({
        "ok": True,
        "holidays": [
            {"date": str(r[0]), "name": r[1], "passed": r[0] < today}
            for r in rows
        ],
    })


@leave_bp.route("/api/overtime", methods=["GET"])
@api_required
@api_require_access("overtime")
@data_cache("leave")
def api_overtime():
    """API endpoint for fetching real overtime records from database.

    Was querying a nonexistent `overtime_requests` table with columns
    (`ot_date`, `hours`, `reason`) that don't exist on the real table
    either -- every call unconditionally raised. The real table is
    `overtime_records` (app.py's init_db, columns: date, shift_end,
    actual_logout, ot_minutes, ot_pay, status, notes), the same one
    overtime_action() below and the session-only /overtime page
    (blueprints/leave.py's overtime()) both use. Fixed to match."""
    _mgr_join, _mgr_args = _api_manager_scope_subquery(alias="o")
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(f"""
        SELECT o.id, o.employee_id, e.name, e.department, o.date, o.shift_end,
               o.actual_logout, o.ot_minutes, o.ot_pay, o.status, o.notes, o.created_at,
               COALESCE(o.requested_by_employee, 0), o.employee_reason, o.requested_minutes,
               o.requested_start, o.requested_end
        FROM overtime_records o
        LEFT JOIN employees e ON o.employee_id = e.employee_id
        WHERE 1=1 {_mgr_join}
        ORDER BY o.created_at DESC
        LIMIT 200
    """, _mgr_args)  # nosec B608
    rows = cursor.fetchall()
    approvers = {r[1]: otr.approver_for(cursor, r[1])[1] for r in rows if r[12]}
    cursor.close()
    db.close()
    records = []
    for r in rows:
        window = otr.window_label(r[15], r[16])
        records.append({
            "id": r[0],
            "employee_id": r[1],
            "name": r[2] or r[1],
            "department": r[3] or "General",
            "date": str(r[4]) if r[4] else "",
            "shift_end": str(r[5]) if r[5] else "",
            "actual_logout": str(r[6]) if r[6] else "",
            "ot_minutes": r[7] or 0,
            "hours": round((r[7] or 0) / 60, 2),
            "ot_pay": float(r[8]) if r[8] else 0.0,
            "status": r[9] or "Pending",
            "notes": r[10] or "",
            "created_at": str(r[11]) if r[11] else "",
            "self_requested": bool(r[12]),
            "reason": r[13] or "",
            "requested_minutes": r[14],
            "start": window[:5] or None,
            "end": window[-5:] or None,
            "approver": approvers.get(r[1]) if r[12] else None,
        })
    return jsonify({"ok": True, "overtime": records})


@leave_bp.route("/api/overtime/<int:oid>/action", methods=["POST"])
@api_required
@api_require_access("overtime", "edit")
def api_overtime_action(oid):
    """Bearer-token twin of overtime_action() below -- same two effects
    (set the record's status, and credit compoff_balance when approving
    for the first time) so an OT request approved from mobile is
    indistinguishable from one approved on web, not a second, lesser
    approval path."""
    data = request.get_json(silent=True) or {}
    action = (data.get("action") or "").strip().lower()
    notes = (data.get("notes") or "").strip()
    if action not in ("approve", "reject"):
        return jsonify({"ok": False, "msg": "action must be 'approve' or 'reject'."}), 400
    status = "Approved" if action == "approve" else "Rejected"

    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    result, row = _decide_overtime(
        cursor, oid, status, notes,
        lambda emp: _api_manager_scope_denied(emp) or _api_approving_own_record(emp))
    if result != "ok":
        db.rollback()
        cursor.close()
        db.close()
        if result == "same":
            return jsonify({"ok": False, "msg": f"Already {status.lower()}: this overtime was decided before."}), 409
        if result == "not_approver":
            return jsonify({"ok": False, "msg": row["refusal"]}), 403
        return jsonify({"ok": False, "msg": "Not found: that overtime record doesn't exist."}), 404
    db.commit()
    cursor.close()
    db.close()
    _after_ot_decision(oid, row, status, notes)
    return jsonify({"ok": True, "status": status, "compoff_minutes_credited": max(0, row["compoff_delta"])})


@leave_bp.route("/api/compoff", methods=["GET"])
@api_required
@api_require_access("overtime")
@data_cache("leave")
def api_compoff():
    """API endpoint for fetching real comp-off balances from the database.

    Was querying a `compoff_balances` (plural) table that is never created
    anywhere in this codebase's schema (only the real, actively-credited
    `compoff_balance` singular table exists -- see overtime_action() above,
    which is what actually writes to it on OT approval) -- every call to
    this route unconditionally raised (relation does not exist). Fixed to
    query the real table and apply the same minutes -> days conversion the
    session-only /overtime page uses (company_settings.compoff_minutes_per_day),
    so mobile and web show identical numbers for the same employee."""
    _scope_sql, _scope_args = hr_scope_column("e")   # team-scoped token: its team only
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(
        "SELECT COALESCE(compoff_minutes_per_day,480) FROM company_settings LIMIT 1")
    cfg_row = cursor.fetchone()
    minutes_per_day = int(cfg_row[0]) if cfg_row else 480

    cursor.execute("""
        SELECT e.employee_id, e.name, COALESCE(e.department,''),
               COALESCE(cb.earned_minutes,0), COALESCE(cb.used_minutes,0)
        FROM employees e
        LEFT JOIN compoff_balance cb ON cb.employee_id = e.employee_id
        WHERE e.is_active=1 {_scope_sql}
        ORDER BY e.name ASC
    """.format(_scope_sql=_scope_sql), _scope_args)  # nosec B608 -- fixed fragment
    rows = cursor.fetchall()
    cursor.close()
    db.close()
    balances = []
    for employee_id, name, department, earned_minutes, used_minutes in rows:
        earned_days = round(earned_minutes / minutes_per_day, 2) if minutes_per_day else 0.0
        used_days = round(used_minutes / minutes_per_day, 2) if minutes_per_day else 0.0
        balances.append({
            "employee_id": employee_id,
            "name": name or employee_id,
            "department": department or "General",
            "earned_days": earned_days,
            "used_days": used_days,
            "balance_days": max(0.0, round(earned_days - used_days, 2)),
        })
    return jsonify({"ok": True, "balances": balances})


@leave_bp.route("/overtime")
@admin_required
@require_access("overtime")
def overtime():
    db = get_db_connection()
    cursor = db.cursor(buffered=True)

    co = get_company_settings()
    pending_leaves, pending_resignations, pending_tickets = get_pending_counts()

    today = company_today()
    month = int_param(request.args.get('month', today.month))
    year = int_param(request.args.get('year', today.year))
    active_tab = request.args.get('tab', 'ot')

    # OT records
    _hr, _hr_args = hr_scope_column(alias="e")
    _mgr, _mgr_args = manager_scope_column(alias="e")
    cursor.execute(f"""
        SELECT o.id, o.employee_id, e.name, o.date, o.shift_end, o.actual_logout,
               o.ot_minutes, o.ot_pay, o.status, o.notes,
               COALESCE(o.requested_by_employee, 0), o.employee_reason, o.requested_minutes,
               o.requested_start, o.requested_end
        FROM overtime_records o JOIN employees e ON e.employee_id=o.employee_id
        WHERE ((EXTRACT(MONTH FROM o.date)=%s AND EXTRACT(YEAR FROM o.date)=%s) OR o.status='Pending')
              {_hr} {_mgr}
        ORDER BY (o.status = 'Pending') DESC, o.date DESC
    """, (month, year) + _hr_args + _mgr_args)  # nosec B608
    # Every pending record is listed whatever its month -- a request can be
    # for next month -- so nothing waits unseen; the totals are the month's.
    records = cursor.fetchall()
    in_month = [r for r in records if r[3] and r[3].month == month and r[3].year == year]
    # An employee's own request: the time asked for, whom it went to, and
    # whether this viewer may decide it (their assigned HR or an Administrator).
    ot_req_info = {}
    for r in records:
        if r[10]:
            ot_req_info[r[0]] = {"window": otr.window_label(r[13], r[14]),
                                 "approver": otr.approver_for(cursor, r[1])[1],
                                 "can_decide": otr.decision_refusal(cursor, r[1], True) is None}

    total_ot_minutes = sum(r[6] for r in in_month)
    total_ot_hours = round(total_ot_minutes / 60, 1)
    total_ot_pay = sum(float(r[7] or 0) for r in in_month)
    pending_count = sum(1 for r in records if r[8] == 'Pending')
    approved_count = sum(1 for r in in_month if r[8] == 'Approved')

    # Comp-off settings
    cursor.execute(
        "SELECT COALESCE(compoff_min_ot_minutes,120), COALESCE(compoff_minutes_per_day,480) FROM company_settings LIMIT 1")
    cfg_row = cursor.fetchone() or (120, 480)
    min_ot_minutes = int(cfg_row[0])
    minutes_per_day = int(cfg_row[1])

    # Comp-off balances per employee
    cursor.execute(f"""
        SELECT e.employee_id, e.name, COALESCE(e.role,''), COALESCE(e.department,''),
               COALESCE(cb.earned_minutes,0), COALESCE(cb.used_minutes,0)
        FROM employees e
        LEFT JOIN compoff_balance cb ON cb.employee_id=e.employee_id
        WHERE 1=1 {_hr} {_mgr}
        ORDER BY e.name
    """, _hr_args + _mgr_args)  # nosec B608
    compoff_balances = []
    for emp_id, name, role, dept, earned, used in cursor.fetchall():
        earned_days = round(earned / minutes_per_day, 2) if minutes_per_day else 0
        used_days = round(used / minutes_per_day, 2) if minutes_per_day else 0
        avail_days = max(0, round((earned - used) / minutes_per_day, 2)) if minutes_per_day else 0
        compoff_balances.append({
            "emp_id": emp_id, "name": name, "role": role, "dept": dept,
            "earned_min": earned, "used_min": used,
            "earned_days": earned_days, "used_days": used_days, "avail_days": avail_days
        })

    ot_rules = ot.settings(cursor)
    cursor.execute(f"SELECT e.employee_id, e.name FROM employees e WHERE COALESCE(e.is_active,1)=1 {_hr} {_mgr} "
                   "ORDER BY e.name", _hr_args + _mgr_args)  # nosec B608
    ot_employees = cursor.fetchall()
    cursor.close()
    db.close()

    return render_template("overtime.html",
                           co=co, ot_rules=ot_rules, ot_employees=ot_employees,
                           can_edit_ot=can_access("overtime", "edit"),
                           can_set_ot_rules=session.get("admin_role") in ("admin", "superadmin")
                           or session.get("admin_base_type") == "admin",
                           today_iso=today.isoformat(), describe_ot=ot.describe,
                           pending_leaves=pending_leaves,
                           pending_resignations=pending_resignations,
                           pending_tickets=pending_tickets,
                           records=records, ot_req_info=ot_req_info,
                           month=month, year=year,
                           month_name=datetime.date(year, month, 1).strftime("%B %Y"),
                           active_nav="overtime",
                           total_ot_hours=total_ot_hours,
                           total_ot_pay=total_ot_pay,
                           pending_count=pending_count,
                           approved_count=approved_count,
                           active_tab=active_tab,
                           min_ot_minutes=min_ot_minutes,
                           minutes_per_day=minutes_per_day,
                           compoff_balances=compoff_balances,
                           )


def _decide_overtime(cursor, oid, status, notes, denied):
    """Approve or reject one overtime record -- the single path for the web
    and mobile decisions. The row is locked first, so approving twice can't
    credit comp-off twice. -> (result, row): result is "ok", "missing",
    "denied" (denied(employee_id) said so), "not_approver" (an employee's own
    request is decided by their assigned HR or an Administrator; the reason is
    row["refusal"]) or "same" (already that status). The caller commits."""
    cursor.execute("""
        SELECT o.employee_id, o.ot_minutes, o.status, o.date, o.requested_minutes,
               e.name, e.email, COALESCE(e.email_alerts_enabled, 1), COALESCE(o.requested_by_employee, 0),
               o.requested_start, o.requested_end
        FROM overtime_records o LEFT JOIN employees e ON e.employee_id = o.employee_id
        WHERE o.id=%s FOR UPDATE OF o
    """, (oid,))
    found = cursor.fetchone()
    if not found:
        return "missing", None
    row = dict(zip(("emp_id", "minutes", "old_status", "date", "requested", "name", "email", "alerts",
                    "by_employee", "req_start", "req_end"), found))
    row["window"] = (row["req_start"], row["req_end"]) if row["req_start"] and row["req_end"] else None
    if denied(row["emp_id"]):
        return "denied", row
    row["refusal"] = otr.decision_refusal(cursor, row["emp_id"], row["by_employee"])
    if row["refusal"]:
        return "not_approver", row
    if row["old_status"] == status:
        return "same", row
    cursor.execute(
        "UPDATE overtime_records SET status=%s, notes=%s, decided_by=%s, decided_at=NOW() WHERE id=%s",
        (status, notes or None, admin_actor()[0], oid))
    min_ot = _compoff_min_minutes(cursor)
    minutes = int(row["minutes"] or 0)
    row["compoff_delta"] = (_compoff_credit(minutes, status, min_ot)
                            - _compoff_credit(minutes, row["old_status"], min_ot))
    row["min_ot"] = min_ot
    _adjust_compoff(cursor, row["emp_id"], row["compoff_delta"])
    return "ok", row


def _after_ot_decision(oid, row, status, notes):
    """Badges, audit trail and the employee's notice after a decision.
    -> True when an email to the employee was queued."""
    invalidate_pending_counts_cache()
    _audit(f"overtime_{status.lower()}", "overtime_records", str(oid),
           f"Employee {row['emp_id']} overtime on {row['date']} -- {status}")
    return otr.notify_employee(row["emp_id"], row["name"], row["email"], row["alerts"], row["date"],
                               status, int(row["minutes"] or 0), row["requested"], notes, row["window"])


@leave_bp.route("/overtime_action/<int:oid>", methods=["POST"])
@admin_required
@require_access("overtime", "edit")
def overtime_action(oid):
    action = request.form.get('action', '').strip()
    notes = request.form.get('notes', '').strip()
    if action not in ('approve', 'reject'):
        flash("Invalid action.", "danger")
        return redirect(tpath("/overtime?tab=ot"))
    status = 'Approved' if action == 'approve' else 'Rejected'
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    result, row = _decide_overtime(
        cursor, oid, status, notes,
        lambda emp: hr_scope_denied(emp) or manager_scope_denied(emp) or _approving_own_record(emp))
    if result != "ok":
        db.rollback()
        cursor.close()
        db.close()
        if result == "denied":
            return "Forbidden", 403
        if result == "not_approver":
            flash(row["refusal"], "danger")
            return redirect(tpath("/overtime?tab=ot"))
        flash(f"Already {status.lower()}: this overtime was decided before." if result == "same"
              else "Not found: that overtime record doesn't exist.", "warning")
        return redirect(tpath("/overtime?tab=ot"))
    db.commit()
    cursor.close()
    db.close()
    emailed = _after_ot_decision(oid, row, status, notes)
    delta, minutes = row["compoff_delta"], int(row["minutes"] or 0)
    if status == "Approved" and delta > 0:
        msg = f"Overtime approved. {minutes} OT minutes credited to comp-off balance."
    elif status == "Approved" and minutes == 0:
        msg = ("Overtime approved. It is paid once the employee works it: the time past the shift, "
               "up to the hours asked for, is filled in at check-out.")
    elif status == "Approved":
        msg = f"Overtime approved. OT below threshold ({row['min_ot']} min) -- no comp-off credited."
    elif delta < 0:
        msg = "Overtime rejected and comp-off balance reversed."
    else:
        msg = "Overtime record rejected."
    flash(msg + (" The employee has been notified." if emailed else " The employee sees it in their notifications."),
          "success")
    return redirect(tpath("/overtime?tab=ot"))


def _ot_back(form=None):
    """Back to the OT records tab, on the month the form came from."""
    form = form or request.form
    month, year = int_param(form.get("month") or 0), int_param(form.get("year") or 0)
    if 1 <= month <= 12 and year:
        return redirect(tpath(f"/overtime?tab=ot&month={month}&year={year}"))
    return redirect(tpath("/overtime?tab=ot"))


def _compoff_min_minutes(cursor):
    cursor.execute("SELECT COALESCE(compoff_min_ot_minutes,120) FROM company_settings LIMIT 1")
    row = cursor.fetchone()
    return int(row[0]) if row else 120


def _compoff_credit(minutes, status, min_ot):
    """Comp-off minutes an overtime record earns (approved, at the minimum)."""
    return int(minutes) if status == "Approved" and int(minutes) >= min_ot else 0


def _adjust_compoff(cursor, emp_id, delta):
    if delta:
        cursor.execute("""
            INSERT INTO compoff_balance (employee_id, earned_minutes, used_minutes) VALUES (%s, %s, 0)
            ON CONFLICT (employee_id) DO UPDATE SET
                earned_minutes = GREATEST(0, compoff_balance.earned_minutes + %s)
        """, (emp_id, max(0, delta), delta))


def _ot_not_allowed(emp_id):
    """Why this session can't change this employee's overtime, or None."""
    if hr_scope_denied(emp_id) or manager_scope_denied(emp_id):
        return "Not allowed: that employee isn't in your team."
    if _approving_own_record(emp_id):
        return "Not allowed: you can't change your own overtime. Ask the Administrator."
    return None


def _ot_pay_from_form(cursor, emp_id, minutes):
    """(pay, set by hand?) -- the rule's pay, or the amount typed in.
    Raises ValueError with the reason."""
    if request.form.get("pay_mode") != "manual":
        return ot.pay_for(cursor, emp_id, minutes), False
    try:
        pay = round(parse_finite_float(request.form.get("ot_pay")), 2)
    except (TypeError, ValueError):
        raise ValueError("Invalid OT pay: enter an amount in rupees, e.g. 450.") from None
    if pay < 0 or pay > 1_000_000:
        raise ValueError("Invalid OT pay: it must be between Rs.0 and Rs.10,00,000.")
    return pay, True


@leave_bp.route("/overtime/<int:oid>/edit", methods=["POST"])
@admin_required
@require_access("overtime", "edit")
def overtime_edit(oid):
    """Edit an overtime record by hand: its duration, pay (the rule's, or an
    amount typed in), status and note. Check-out leaves an edited record
    alone; an approved record's comp-off credit follows the change."""
    status = request.form.get("status", "")
    if status not in ("Pending", "Approved", "Rejected"):
        flash("Overtime not saved. Invalid status: choose Pending, Approved or Rejected.", "error")
        return _ot_back()
    try:
        minutes = ot.parse_duration(request.form.get("ot_hours"), request.form.get("ot_mins"))
    except ValueError as exc:
        flash(f"Overtime not saved. {exc}", "error")
        return _ot_back()
    notes = (request.form.get("notes") or "").strip()[:500] or None
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        cursor.execute("SELECT employee_id, date, ot_minutes, status FROM overtime_records WHERE id=%s", (oid,))
        row = cursor.fetchone()
        if not row:
            flash("Overtime not saved. Not found: that overtime record no longer exists.", "error")
            return _ot_back()
        emp_id, day, old_minutes, old_status = row
        problem = _ot_not_allowed(emp_id)
        if problem:
            flash(f"Overtime not saved. {problem}", "error")
            return _ot_back()
        try:
            pay, manual = _ot_pay_from_form(cursor, emp_id, minutes)
        except ValueError as exc:
            flash(f"Overtime not saved. {exc}", "error")
            return _ot_back()
        min_ot = _compoff_min_minutes(cursor)
        cursor.execute(
            "UPDATE overtime_records SET ot_minutes=%s, ot_pay=%s, status=%s, notes=%s, pay_manual=%s, "
            "edited_by=%s, edited_at=NOW() WHERE id=%s",
            (minutes, encrypt_amount(pay), status, notes, 1 if manual else 0, session.get("admin_username"), oid))
        _adjust_compoff(cursor, emp_id,
                        _compoff_credit(minutes, status, min_ot) - _compoff_credit(old_minutes, old_status, min_ot))
        db.commit()
    finally:
        cursor.close()
        db.close()
    _audit("edit_overtime", "overtime_records", emp_id,
           f"{day}: {ot.describe(old_minutes)} {old_status} -> {ot.describe(minutes)} {status}, Rs.{pay:,.2f}"
           + (" (pay set by hand)" if manual else ""))
    invalidate_pending_counts_cache()
    flash(f"Overtime saved: {emp_id} on {day.strftime('%d %b %Y')}, {ot.describe(minutes)}, Rs.{pay:,.2f}, "
          f"{status}.", "success")
    return _ot_back()


@leave_bp.route("/overtime/add", methods=["POST"])
@admin_required
@require_access("overtime", "edit")
def overtime_add():
    """Record overtime by hand -- a day the check-in system didn't see, or
    work done off the clock. Approved unless set otherwise."""
    emp_id = (request.form.get("employee_id") or "").strip()
    status = request.form.get("status") or "Approved"
    if status not in ("Pending", "Approved", "Rejected"):
        status = "Approved"
    try:
        day = datetime.date.fromisoformat((request.form.get("date") or "").strip())
    except ValueError:
        flash("Overtime not added. Invalid date: choose the day the overtime was worked.", "error")
        return _ot_back()
    if day > company_today():
        flash("Overtime not added. Future date: overtime can only be recorded once it's worked.", "error")
        return _ot_back()
    try:
        minutes = ot.parse_duration(request.form.get("ot_hours"), request.form.get("ot_mins"))
    except ValueError as exc:
        flash(f"Overtime not added. {exc}", "error")
        return _ot_back()
    notes = (request.form.get("notes") or "").strip()[:500] or None
    problem = _ot_not_allowed(emp_id) if emp_id else "Choose the employee: pick who worked the overtime."
    if problem:
        flash(f"Overtime not added. {problem}", "error")
        return _ot_back()
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        cursor.execute("SELECT 1 FROM employees WHERE employee_id=%s", (emp_id,))
        if not cursor.fetchone():
            flash("Overtime not added. Unknown employee: no employee has that ID.", "error")
            return _ot_back()
        cursor.execute("SELECT 1 FROM overtime_records WHERE employee_id=%s AND date=%s", (emp_id, day))
        if cursor.fetchone():
            flash(f"Overtime not added. Already recorded: {emp_id} has an overtime record on "
                  f"{day.strftime('%d %b %Y')} -- edit that one instead.", "error")
            return _ot_back()
        try:
            pay, manual = _ot_pay_from_form(cursor, emp_id, minutes)
        except ValueError as exc:
            flash(f"Overtime not added. {exc}", "error")
            return _ot_back()
        _start, shift_end = ot.employee_shift(cursor, emp_id)
        cursor.execute("SELECT logout_time FROM attendance WHERE employee_id=%s AND date=%s", (emp_id, day))
        att = cursor.fetchone()
        logout = att[0] if att and att[0] is not None else ot.end_plus(shift_end, minutes)
        cursor.execute(
            "INSERT INTO overtime_records (employee_id, date, shift_end, actual_logout, ot_minutes, ot_pay, status, "
            "notes, pay_manual, edited_by, edited_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW())",
            (emp_id, day, shift_end, logout, minutes, encrypt_amount(pay), status, notes, 1 if manual else 0,
             session.get("admin_username")))
        _adjust_compoff(cursor, emp_id, _compoff_credit(minutes, status, _compoff_min_minutes(cursor)))
        db.commit()
    finally:
        cursor.close()
        db.close()
    _audit("add_overtime", "overtime_records", emp_id,
           f"{day}: {ot.describe(minutes)} {status}, Rs.{pay:,.2f}" + (" (pay set by hand)" if manual else ""))
    invalidate_pending_counts_cache()
    flash(f"Overtime added: {emp_id} on {day.strftime('%d %b %Y')}, {ot.describe(minutes)}, Rs.{pay:,.2f}, "
          f"{status}.", "success")
    return _ot_back()


@leave_bp.route("/overtime/<int:oid>/delete", methods=["POST"])
@admin_required
@require_access("overtime", "edit")
def overtime_delete(oid):
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        cursor.execute("SELECT employee_id, date, ot_minutes, status FROM overtime_records WHERE id=%s", (oid,))
        row = cursor.fetchone()
        if not row:
            flash("Overtime not deleted. Not found: that overtime record no longer exists.", "error")
            return _ot_back()
        emp_id, day, minutes, status = row
        problem = _ot_not_allowed(emp_id)
        if problem:
            flash(f"Overtime not deleted. {problem}", "error")
            return _ot_back()
        _adjust_compoff(cursor, emp_id, -_compoff_credit(minutes, status, _compoff_min_minutes(cursor)))
        cursor.execute("DELETE FROM overtime_records WHERE id=%s", (oid,))
        db.commit()
    finally:
        cursor.close()
        db.close()
    _audit("delete_overtime", "overtime_records", emp_id, f"{day}: {ot.describe(minutes)} {status} deleted")
    invalidate_pending_counts_cache()
    flash(f"Overtime deleted: {emp_id} on {day.strftime('%d %b %Y')}.", "success")
    return _ot_back()


@leave_bp.route("/overtime/scan", methods=["POST"])
@admin_required
@require_access("overtime", "edit")
def overtime_scan():
    """Find the overtime in a month's attendance already on file and record
    it (check-outs from before these rules, offline punches, typed times)."""
    month, year = int_param(request.form.get("month") or 0), int_param(request.form.get("year") or 0)
    if not (1 <= month <= 12 and 2000 <= year <= 2100):
        flash("Overtime not checked. Invalid month: choose the month to check.", "error")
        return _ot_back()
    team = None
    _hr, _hr_args = hr_scope_column(alias="e")
    if _hr:
        db = get_db_connection()
        cursor = db.cursor(buffered=True)
        cursor.execute(f"SELECT e.employee_id FROM employees e WHERE 1=1 {_hr}", _hr_args)  # nosec B608
        team = [r[0] for r in cursor.fetchall()]
        cursor.close()
        db.close()
    found = scan_overtime(year, month, team)
    _audit("scan_overtime", "overtime_records", f"{year}-{month:02d}", f"{found} day(s) with overtime found")
    invalidate_pending_counts_cache()
    label = datetime.date(year, month, 1).strftime("%B %Y")
    flash(f"Overtime checked for {label}: {found} day(s) with overtime found in attendance. New ones are Pending "
          "approval." if found else f"Overtime checked for {label}: no day in attendance reaches the overtime "
          "minimum.", "success")
    return _ot_back()


@leave_bp.route("/overtime_settings", methods=["POST"])
@role_required("admin")
def overtime_settings():
    """The overtime rules (utils/overtime.py): the minimum that counts, the
    pay multiplier, and whether approved overtime is added to salary."""
    try:
        min_minutes = int(request.form.get("ot_min_minutes", ot.DEFAULT_MIN_MINUTES))
        multiplier = round(parse_finite_float(request.form.get("ot_rate_multiplier", ot.DEFAULT_MULTIPLIER)), 2)
    except (TypeError, ValueError):
        flash("Overtime rules not saved. Invalid number: the minimum and the multiplier must be numbers.", "error")
        return redirect(tpath("/overtime?tab=settings"))
    low, high = ot.MULTIPLIER_RANGE
    if not 15 <= min_minutes <= 480:
        problem = "Invalid minimum: overtime must start after 15 minutes to 8 hours past the shift."
    elif not low <= multiplier <= high:
        problem = f"Invalid multiplier: use {low:g}x to {high:g}x the hourly rate."
    else:
        problem = None
    if problem:
        flash(f"Overtime rules not saved. {problem}", "error")
        return redirect(tpath("/overtime?tab=settings"))
    pay_in_salary = request.form.get("ot_pay_in_salary") == "1"
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("UPDATE company_settings SET ot_min_minutes=%s, ot_rate_multiplier=%s, ot_pay_in_salary=%s",
                   (min_minutes, multiplier, 1 if pay_in_salary else 0))
    repriced = 0
    if request.form.get("reprice_pending") == "1":
        # Pending records the rule priced: priced again at the new rate.
        rules = {"min_minutes": min_minutes, "multiplier": multiplier, "pay_in_salary": pay_in_salary}
        cursor.execute("SELECT id, employee_id, ot_minutes FROM overtime_records "
                       "WHERE status='Pending' AND COALESCE(pay_manual,0)=0")
        for oid, emp_id, minutes in cursor.fetchall():
            cursor.execute("UPDATE overtime_records SET ot_pay=%s WHERE id=%s",
                           (encrypt_amount(ot.pay_for(cursor, emp_id, minutes, rules)), oid))
            repriced += 1
    db.commit()
    cursor.close()
    db.close()
    invalidate_settings_cache()
    _audit("overtime_settings", "company_settings", None,
           f"OT from {ot.describe(min_minutes)} past the shift, {multiplier:g}x hourly, "
           f"{'added to' if pay_in_salary else 'not added to'} salary; {repriced} pending record(s) repriced")
    flash(f"Overtime rules saved: overtime counts from {ot.describe(min_minutes)} past the shift end, paid at "
          f"{multiplier:g}x the hourly rate, {'added to' if pay_in_salary else 'not added to'} salary."
          + (f" {repriced} pending record(s) priced again." if repriced else ""), "success")
    return redirect(tpath("/overtime?tab=settings"))


@leave_bp.route("/compoff")
@admin_required
@require_access("overtime")
def compoff():
    return redirect(tpath("/overtime?tab=compoff"))


@leave_bp.route("/compoff_settings", methods=["POST"])
@role_required("admin")
def compoff_settings():
    # Parse without int_param (which answers 400 Bad Request on junk): a bad
    # value in this settings form should flash and redirect, not 400. Bounds: a
    # comp-off day is 60..1440 minutes (an hour up to a full day) and the OT a
    # comp-off needs is 0..1440 minutes; anything outside those saves nothing.
    try:
        min_ot = int(str(request.form.get("min_ot_minutes", "")).strip())
        mpd = int(str(request.form.get("minutes_per_day", "")).strip())
    except (TypeError, ValueError):
        flash("Comp-off settings must be whole numbers of minutes.", "danger")
        return redirect(tpath("/overtime?tab=settings"))
    if not (0 <= min_ot <= 1440) or not (60 <= mpd <= 1440):
        flash("Minimum OT must be 0-1440 minutes, and minutes per comp-off day 60-1440.", "danger")
        return redirect(tpath("/overtime?tab=settings"))
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("""
        UPDATE company_settings SET compoff_min_ot_minutes=%s, compoff_minutes_per_day=%s
    """, (min_ot, mpd))
    db.commit()
    cursor.close()
    db.close()
    flash("Comp-off settings saved.", "success")
    return redirect(tpath("/overtime?tab=settings"))


def _build_compoff_context(emp_id):
    """Builds the my_compoff.html template context for emp_id. Shared by the
    plain-employee /my_compoff route below AND my_workspace.html's
    "OT & Comp-off" tab (a role-holder viewing their own balance inside the
    admin shell) -- same query path, two shells."""
    db = get_db_connection()
    cursor = db.cursor(buffered=True)

    cursor.execute(
        "SELECT COALESCE(compoff_min_ot_minutes,120), COALESCE(compoff_minutes_per_day,480) FROM company_settings LIMIT 1")
    cfg_row = cursor.fetchone() or (120, 480)
    min_ot_minutes = int(cfg_row[0])
    minutes_per_day = int(cfg_row[1])

    cursor.execute(
        "SELECT COALESCE(earned_minutes,0), COALESCE(used_minutes,0) FROM compoff_balance WHERE employee_id=%s", (emp_id,))
    bal = cursor.fetchone() or (0, 0)
    earned_min, used_min = bal
    avail_min = max(0, earned_min - used_min)
    earned_days = round(earned_min / minutes_per_day, 2) if minutes_per_day else 0
    used_days = round(used_min / minutes_per_day, 2) if minutes_per_day else 0
    avail_days = round(avail_min / minutes_per_day, 2) if minutes_per_day else 0

    # My OT records
    cursor.execute("""
        SELECT date, ot_minutes, ot_pay, status, notes
        FROM overtime_records WHERE employee_id=%s ORDER BY date DESC LIMIT 30
    """, (emp_id,))
    ot_records = cursor.fetchall()

    # My comp-off leave applications
    cursor.execute("""
        SELECT lr.leave_date, lr.status, lr.reason, lr.created_at
        FROM leave_requests lr JOIN leave_types lt ON lt.id=lr.leave_type_id
        WHERE lr.employee_id=%s AND lt.name='Comp-off'
        ORDER BY lr.created_at DESC LIMIT 20
    """, (emp_id,))
    compoff_leaves = cursor.fetchall()

    cursor.execute("SELECT id FROM leave_types WHERE name='Comp-off' LIMIT 1")
    lt_row = cursor.fetchone()
    compoff_lt_id = lt_row[0] if lt_row else None

    emp_info = get_employee_sidebar_info(cursor, emp_id)
    cursor.close()
    db.close()

    return {
        "emp_id": emp_id, "emp_info": emp_info,
        "earned_days": earned_days, "used_days": used_days, "avail_days": avail_days,
        "earned_min": earned_min, "used_min": used_min, "avail_min": avail_min,
        "minutes_per_day": minutes_per_day, "min_ot_minutes": min_ot_minutes,
        "ot_records": ot_records, "compoff_leaves": compoff_leaves,
        "compoff_lt_id": compoff_lt_id,
        # NOT "today" -- the shared employee-portal context my_workspace.html
        # also passes already uses that key for a formatted display string
        # ("10 Nov 2026"); this one is an ISO date for a <input type=date min>.
        "today_iso": company_today().isoformat(),
    }


@leave_bp.route("/api/employee/compoff", methods=["GET"])
@employee_api_required
@data_cache("leave")
def api_employee_compoff():
    """The app's comp-off page: the website's /my_compoff figures
    (_build_compoff_context) -- earned / used / available days, the company's
    comp-off rules, the Comp-off leave type to apply with, and this
    employee's comp-off leave requests. Overtime rows come from
    /api/employee/my_overtime."""
    ctx = _build_compoff_context(g.api_emp_id)
    return jsonify({
        "ok": True,
        "earned_days": ctx["earned_days"], "used_days": ctx["used_days"], "available_days": ctx["avail_days"],
        "minutes_per_day": ctx["minutes_per_day"], "min_ot_minutes": ctx["min_ot_minutes"],
        "compoff_leave_type_id": ctx["compoff_lt_id"],
        "leaves": [
            {"leave_date": str(r[0]), "status": r[1], "reason": r[2], "created_at": str(r[3]) if r[3] else None}
            for r in ctx["compoff_leaves"]
        ],
    })


@leave_bp.route("/my_compoff")
@employee_required
def my_compoff():
    """Plain-employee entry point: builds the shared context and renders the
    standalone comp-off page (own header/sidebar)."""
    ctx = _build_compoff_context(session["employee_id"])
    return render_template("my_compoff.html", **ctx)
