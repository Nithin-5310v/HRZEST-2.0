# -*- coding: utf-8 -*-
"""Attendance calculation helpers."""
import datetime
import calendar
from database import get_db_connection
from extensions import app_log
from utils.helpers import company_today, encrypt_amount, get_company_settings
from utils.geo import haversine_km
import utils.config as cfg


def is_within_range(user_lat, user_lon, office_lat, office_lon, radius_m=None):
    if radius_m is None:
        radius_m = cfg.OFFICE_RADIUS_M
    return haversine_km(user_lat, user_lon, office_lat, office_lon) * 1000 <= radius_m


def is_within_office_range(user_lat, user_lon):
    """Per-tenant office geofence check for office-mode (non-WFH)
    check-ins, replacing the old always-on check against the single
    process-wide cfg.OFFICE_LAT/LON/RADIUS_M constants (which geofenced
    every tenant against whichever office the original deploying company
    configured in .env). Returns True (no enforcement) whenever the
    tenant hasn't turned location verification on, or hasn't set an
    office location yet -- geofencing is opt-in per company, not a
    default every new signup is silently held to."""
    from utils.helpers import get_auth_config
    auth_cfg = get_auth_config()
    if not auth_cfg["location_enabled"]:
        return True
    if auth_cfg["office_lat"] is None or auth_cfg["office_lon"] is None:
        return True
    return is_within_range(
        user_lat, user_lon, auth_cfg["office_lat"], auth_cfg["office_lon"],
        radius_m=auth_cfg["geo_radius"],
    )


def geofence_check_error(work_mode, work_lat, work_lon, lat, lon):
    """Validate a check-in's reported lat/lon against the employee's work
    mode. Returns an error message string to send back to the client, or
    None when the location is fine (or wasn't provided -- callers only
    call this when lat/lon are present).

    Shared by the admin-triggered kiosk check-in (blueprints/attendance.py)
    and the employee self-checkin (blueprints/employee_portal.py), which
    otherwise hand-repeated this exact WFH-vs-office branch."""
    if work_mode == 'wfh':
        if work_lat and work_lon and not is_within_range(float(lat), float(lon), float(work_lat), float(work_lon)):
            return "You are outside your registered home location."
    elif not is_within_office_range(float(lat), float(lon)):
        return "You are outside the office premises."
    return None


def fetch_employee_work_location(cursor, emp_id, include_face=False):
    """Run the "name, work_mode, work_lat, work_lon [, face_image]" lookup
    that every check-in route needs before calling geofence_check_error()
    above -- previously copy-pasted at each call site in blueprints/
    attendance.py and blueprints/employee_portal.py. Uses the caller's own
    cursor/connection (lifecycle -- close/rollback on miss -- stays with
    the caller, since each route handles that differently). Returns the row
    tuple, or None if emp_id doesn't exist."""
    cols = "name, work_mode, work_lat, work_lon, face_image" if include_face else "name, work_mode, work_lat, work_lon"
    cursor.execute(f"SELECT {cols} FROM employees WHERE employee_id=%s", (emp_id,))  # nosec B608 -- cols is one of two literals
    return cursor.fetchone()


def compute_session_worked_minutes(current_time, today, login_time, last_relogin_stored, worked_mins_stored):
    """Minutes worked in the current login/relogin session, added to
    worked_mins_stored from any prior session(s) earlier the same day.
    Shared by the same two check-in call sites as geofence_check_error --
    both compute "total minutes worked today" identically at logout time."""
    session_start = last_relogin_stored if last_relogin_stored else login_time
    if not isinstance(session_start, datetime.time):
        session_start = _td_to_time(session_start)
    cur_dt = datetime.datetime.combine(today, current_time)
    start_dt = datetime.datetime.combine(today, session_start)
    session_m = max(0, int((cur_dt - start_dt).total_seconds() / 60))
    return worked_mins_stored + session_m


def _td_to_time(val):
    if val is None:
        return None
    if isinstance(val, datetime.time):
        return val
    total = int(val.total_seconds())
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return datetime.time(h % 24, m, s)


def get_employee_shift(emp_id, cursor):
    cursor.execute(
        "SELECT s.start_time, s.half_time, s.end_time, s.name "
        "FROM employees e JOIN shifts s ON e.shift_id = s.id "
        "WHERE e.employee_id = %s",
        (emp_id,)
    )
    row = cursor.fetchone()
    if row:
        return _td_to_time(row[0]), _td_to_time(row[1]), _td_to_time(row[2]), row[3]
    default = cfg.shift_rules()
    return default.start, default.half, default.end, "Default"


def classify_login(punch_time, s_start, s_half):
    """Status of the first punch of the day against the employee's shift
    (get_employee_shift) and the company's grace minutes. Shared by every
    check-in path so the same punch is classified the same way whichever
    device it came from (QA BUG-30)."""
    grace_end = (datetime.datetime.combine(datetime.date(2000, 1, 1), s_start) +
                 datetime.timedelta(minutes=cfg.shift_rules().grace_minutes)).time()
    if punch_time <= grace_end:
        return "Full Day Login"
    if punch_time <= s_half:
        return "Late Login"
    return "Half Day Login"


def classify_logout(punch_time, s_half, s_end):
    """Status of a logout punch against the employee's shift (see classify_login)."""
    if punch_time < s_half:
        return "Half Day Logout"
    if punch_time < s_end:
        return "Early Logout"
    return "Completed"


def classify_by_worked_minutes(login_status, total_minutes, s_start, s_end, min_half_minutes=None):
    """Day type at check-out, from the minutes worked:
    75% of the shift or more -> Full Day (Late - Full Day after a late login,
    unless the whole shift length was worked: owner's rule 2026-12-05, a
    late comer who stays the full hours is paid in full; utils/workday.py);
    at least min_half_minutes (company setting half_day_min_hours, default
    3 h) -> Half Day; less -> Absent."""
    # Any fixed day will do: only the clock times matter (IST has no DST).
    day = datetime.date(2000, 1, 3)
    start_dt = datetime.datetime.combine(day, s_start)
    end_dt = datetime.datetime.combine(day, s_end)
    if end_dt <= start_dt:      # overnight shift, e.g. 22:00-06:00
        end_dt += datetime.timedelta(days=1)
    shift_mins = max(1, int((end_dt - start_dt).total_seconds() / 60))
    if min_half_minutes is None:
        min_half_minutes = cfg.half_day_min_minutes()
    if total_minutes >= shift_mins * 0.75:
        if login_status == "Late Login" and total_minutes < shift_mins:
            return "Late - Full Day"
        return "Full Day"
    if total_minutes >= min_half_minutes:
        return "Half Day"
    return "Absent"


def early_logout_hours(logout_time, shift_start, shift_end, grace_minutes):
    """Whole hours (rounded down) a check-out came before the shift end, for
    the early-logout pay rule (utils/config.py's early_logout_rule): 0 at or
    after the end, within the grace minutes before it, or with no check-out.
    1h 20m early -> 1; 50 min early -> 0. Overnight shifts (22:00-06:00)
    count across midnight; a check-out before the shift even started is not
    an early logout (that day is Absent by the minutes worked)."""
    logout_t = _as_time(logout_time)
    start_t, end_t = _as_time(shift_start), _as_time(shift_end)
    if logout_t is None or start_t is None or end_t is None:
        return 0

    def _m(t):
        return t.hour * 60 + t.minute
    shift_len = (_m(end_t) - _m(start_t)) % 1440 or 1440
    pos = (_m(logout_t) - _m(start_t)) % 1440
    if pos >= shift_len:
        return 0
    missed = shift_len - pos
    if missed <= max(0, int(grace_minutes or 0)):
        return 0
    return missed // 60


def shift_hours(shift_start, shift_end):
    """The shift's length in hours (9:00-18:00 -> 9.0), for the hourly rate."""
    start_t, end_t = _as_time(shift_start), _as_time(shift_end)
    if start_t is None or end_t is None:
        return 0.0
    mins = ((end_t.hour * 60 + end_t.minute) - (start_t.hour * 60 + start_t.minute)) % 1440 or 1440
    return mins / 60.0


def infer_type_legacy(status, login_time, logout_time):
    if not login_time:
        return "Absent"
    if not logout_time:
        return "Half Day" if status == "Half Day Login" else "Present"
    if status in ("Half Day Logout", "Early Logout"):
        return "Half Day"
    return "Full Day"


def _as_time(value):
    """A logout time as stored or typed -- time, timedelta, 'HH:MM[:SS]' --
    as a datetime.time, or None."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        for fmt in ("%H:%M:%S", "%H:%M"):
            try:
                return datetime.datetime.strptime(value.strip(), fmt).time()
            except ValueError:
                continue
        return None
    return _td_to_time(value)


def _record_overtime(cursor, employee_id, date, logout_time, rules):
    """The day's overtime, saved on the caller's cursor (caller commits).

    An employee's own request (utils/overtime_requests.py) is paid for the
    time worked inside the window it asked for -- From-To, or from the day's
    end for the hours asked (utils/workday.py) -- with no company minimum:
    the approver agreed to that time. Without a request, the company's rules
    (utils/overtime.py) find it, and it waits for an approval as before. A
    record an admin has edited, or any other decided record, is left as it
    is; an approved request still gets the minutes worked filled in.
    -> OT minutes found (0 when the day has none)."""
    from utils import overtime as ot
    logout_t = _as_time(logout_time)
    if logout_t is None:
        return 0
    shift_start, shift_end = ot.employee_shift(cursor, employee_id)
    if shift_end is None:
        return 0
    cursor.execute("SELECT worked_minutes, login_time, status, last_relogin FROM attendance "
                   "WHERE employee_id=%s AND date=%s", (employee_id, date))
    row = cursor.fetchone()
    cursor.execute(
        "SELECT id, status, edited_by, COALESCE(requested_by_employee, 0), requested_minutes, ot_minutes, "
        "requested_start, requested_end "
        "FROM overtime_records WHERE employee_id=%s AND date=%s FOR UPDATE", (employee_id, date))
    existing = cursor.fetchone()
    if existing and existing[3]:
        paid_mins = _requested_overtime_minutes(date, logout_t, row, existing, shift_start, shift_end)
        ot_mins = paid_mins
    else:
        worked = row[0] if row and row[0] else None
        if worked is None and row and row[1] is not None:
            # No worked minutes kept (a time typed in by hand, an older row,
            # stored as 0): the span from check-in to this check-out.
            login_t = _as_time(row[1])
            span = (logout_t.hour * 60 + logout_t.minute) - (login_t.hour * 60 + login_t.minute) if login_t else 0
            worked = span if span > 0 else None
        ot_mins = ot.overtime_minutes(logout_t, shift_start, shift_end, worked, rules["min_minutes"])
        if not ot_mins:
            return 0
        paid_mins = ot_mins
    ot_pay = ot.overtime_pay(ot.salary_per_day(cursor, employee_id), ot.shift_minutes(shift_start, shift_end),
                             paid_mins, rules["multiplier"])
    if not existing:
        cursor.execute("""
            INSERT INTO overtime_records
                (employee_id, date, shift_end, actual_logout, ot_minutes, ot_pay, status)
            VALUES (%s,%s,%s,%s,%s,%s,'Pending')
            ON CONFLICT (employee_id, date) DO NOTHING
        """, (employee_id, date, shift_end, logout_t, ot_mins, encrypt_amount(ot_pay)))
        return ot_mins
    oid, status, edited_by, by_employee, _requested, old_mins = existing[:6]
    if edited_by is not None or not (status == "Pending" or (status == "Approved" and by_employee)):
        return ot_mins
    cursor.execute("UPDATE overtime_records SET actual_logout=%s, ot_minutes=%s, ot_pay=%s WHERE id=%s",
                   (logout_t, paid_mins, encrypt_amount(ot_pay), oid))
    if status == "Approved":
        # Approved before it was worked: comp-off follows the minutes now known,
        # as blueprints/leave.py's approval would have credited them.
        cursor.execute("SELECT COALESCE(compoff_min_ot_minutes,120) FROM company_settings LIMIT 1")
        min_row = cursor.fetchone()
        min_ot = int(min_row[0]) if min_row else 120
        delta = ((paid_mins if paid_mins >= min_ot else 0)
                 - (int(old_mins or 0) if int(old_mins or 0) >= min_ot else 0))
        if delta:
            cursor.execute("""
                INSERT INTO compoff_balance (employee_id, earned_minutes, used_minutes) VALUES (%s, %s, 0)
                ON CONFLICT (employee_id) DO UPDATE SET
                    earned_minutes = GREATEST(0, compoff_balance.earned_minutes + %s)
            """, (employee_id, max(0, delta), delta))
    return ot_mins


def _requested_overtime_minutes(date, logout_t, att_row, ot_row, shift_start, shift_end):
    """Minutes worked inside a requested window (utils/workday.py): from the
    day's end -- or the overtime check-in, when there was one -- to the
    check-out, clipped to the window."""
    from utils import overtime as ot
    from utils import workday
    login_t = workday._time(att_row[1]) if att_row else None
    login_status = att_row[2] if att_row else None
    end = workday.day_end(date, login_t, login_status, shift_start, shift_end)
    window = workday.request_window(date, ot_row[6], ot_row[7], ot_row[4], ot_row[3], end, shift_start, shift_end)
    if not window:
        return 0
    logout_dt = datetime.datetime.combine(date, logout_t)
    if login_t is not None and logout_dt < datetime.datetime.combine(date, login_t):
        logout_dt += datetime.timedelta(days=1)       # an overnight shift's check-out
    worked_from = end
    relogin = workday._time(att_row[3]) if att_row else None
    if relogin is not None:
        relogin_dt = datetime.datetime.combine(date, relogin)
        if relogin_dt >= end or relogin_dt >= window[0] - datetime.timedelta(minutes=workday.OT_EARLY_CHECKIN_MIN):
            worked_from = relogin_dt
    start, finish = max(worked_from, window[0]), min(logout_dt, window[1])
    return min(max(0, int((finish - start).total_seconds() // 60)), ot.MAX_OT_MINUTES)


def detect_overtime(employee_id, date, logout_time):
    """Record the day's overtime at check-out (or when a check-out time is
    entered by hand): time past the shift end -- never more than the day's
    work beyond the shift's length -- once it reaches the company's minimum
    (1 hour by default), paid hourly. Never raises: a failure is logged and
    the check-out itself goes on."""
    try:
        from utils import overtime as ot
        if _as_time(logout_time) is None:
            return
        db = get_db_connection()
        cursor = db.cursor(buffered=True)
        try:
            _record_overtime(cursor, employee_id, date, logout_time, ot.settings(cursor))
            db.commit()
        finally:
            cursor.close()
            db.close()
    except Exception as exc:
        app_log.warning("Overtime record failed for %s on %s: %s", employee_id, date, exc, exc_info=True)


def scan_overtime(year, month, employee_ids=None):
    """Find the overtime in a month's attendance already on file -- check-outs
    from before these rules, offline punches synced from the app, times
    typed in by hand -- and record it (OT page -> Find overtime in
    attendance). Edited, approved and rejected records are kept.
    employee_ids: limit to these (a team-scoped session). -> days with
    overtime found."""
    from utils import overtime as ot
    first = datetime.date(year, month, 1)
    last = datetime.date(year, month, calendar.monthrange(year, month)[1])
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        rules = ot.settings(cursor)
        only = " AND employee_id = ANY(%s)" if employee_ids is not None else ""
        cursor.execute("SELECT employee_id, date, logout_time FROM attendance "
                       f"WHERE date BETWEEN %s AND %s AND logout_time IS NOT NULL{only}",  # nosec B608 -- fixed SQL
                       (first, last) + ((list(employee_ids),) if employee_ids is not None else ()))
        found = 0
        for emp_id, day, logout in cursor.fetchall():
            if _record_overtime(cursor, emp_id, day, logout, rules):
                found += 1
        db.commit()
        return found
    finally:
        cursor.close()
        db.close()


_WEEKDAY_ABBR_TO_IDX = {"Mon": 0, "Tue": 1, "Wed": 2, "Thu": 3, "Fri": 4, "Sat": 5, "Sun": 6}


def company_working_weekdays():
    """The set of Python weekday() indices (Mon=0 .. Sun=6) this company
    treats as working days -- Settings -> Company Profile -> Working Days
    (company_settings.working_days, a comma-separated day-abbreviation list,
    default "Mon,Tue,Wed,Thu,Fri"). Every working-day/attendance/payroll
    calculation in the app used to hardcode "every day except Sunday" here
    instead of reading this setting at all, so a company configured for a
    5-day week (the DB's own default) still had Saturdays silently counted
    as a working day everywhere -- wrong "absent" marks, wrong attendance %,
    and a wrong days-per-month denominator for salary-per-day math. Falls
    back to Mon-Fri (matching the column's own default) if unset, blank, or
    unparseable; never returns empty (a 0-working-day month is almost
    certainly bad data, not a real company)."""
    days = get_company_settings().get("working_days") or ["Mon", "Tue", "Wed", "Thu", "Fri"]
    idxs = {_WEEKDAY_ABBR_TO_IDX[d] for d in days if d in _WEEKDAY_ABBR_TO_IDX}
    return idxs or {0, 1, 2, 3, 4}


def is_company_working_day(d):
    """True if date `d` falls on one of this company's configured working
    weekdays (see company_working_weekdays()) -- does NOT check holidays;
    callers that need "a real billable day" already check a holidays set
    separately alongside this, same as they used to check weekday() != 6."""
    return d.weekday() in company_working_weekdays()


def standard_working_days_per_month():
    """A fixed "days in a standard month" figure for converting between a
    flat Monthly CTC and a per-day salary rate (see utils/salary_utils.py's
    apply_statutory_deductions and the Add Employee form), with no specific
    calendar month to count real working days in. Derived from this
    company's configured working-weekday count via the standard
    52-weeks-per-year/12-months approximation -- a 6-day week (the old
    hardcoded assumption everywhere this was used) rounds to exactly 26, so
    a company that has explicitly configured a 6-day week sees no change;
    a 5-day week (the working_days column's own DB default) rounds to 22."""
    return round(len(company_working_weekdays()) * 52 / 12)


def attendance_pct_series(month_bounds, present_by_day, holidays, today, headcount):
    """Monthly attendance % for the analytics charts: employee-days present
    divided by (working days so far x headcount). present_by_day maps a date
    to the number of distinct employees who logged in that day. Only working
    days (this company's configured working weekdays, not a holiday) up to
    `today` count, on both sides, so a non-working-day check-in can't push
    the figure past 100%. It used to divide the number of distinct employees
    seen in the whole month, which put a fully present team at ~4% (QA
    BUG-03/BUG-04)."""
    series = []
    wd = company_working_weekdays()
    for y, m, month_start, _month_end in month_bounds:
        _, last_day = calendar.monthrange(y, m)
        days = [datetime.date(y, m, d) for d in range(1, last_day + 1)]
        working = [d for d in days if d.weekday() in wd and d not in holidays and d <= today]
        expected = len(working) * (headcount or 1)
        present = min(sum(present_by_day.get(d, 0) for d in working), expected)
        series.append({
            "month_label": month_start.strftime("%b %Y"),
            "total_days": len(working),
            "present_days": present,
            "absent_days": max(0, expected - present),
            "att_pct": round(present / expected * 100, 1) if expected else 0,
        })
    return series


def get_working_days(year, month):
    _, last_day = calendar.monthrange(year, month)
    wd = company_working_weekdays()
    return [
        datetime.date(year, month, d)
        for d in range(1, last_day + 1)
        if datetime.date(year, month, d).weekday() in wd
    ]


def fetch_holidays_set(year, month):
    _, last_day = calendar.monthrange(year, month)
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(
        "SELECT date FROM holidays WHERE date BETWEEN %s AND %s",
        (datetime.date(year, month, 1), datetime.date(year, month, last_day))
    )
    holidays = {row[0] for row in cursor.fetchall()}
    cursor.close()
    db.close()
    return holidays


def get_billable_past_days(year, month):
    # company_today() (not the server's own local date) -- this feeds every
    # payroll/attendance-report "days counted so far this month" calculation
    # (blueprints/payroll.py, blueprints/attendance.py, blueprints/
    # employee_portal.py), so a server clock in a different timezone than
    # the tenant's configured one must not shift which days are billable.
    today = company_today()
    return [d for d in get_working_days(year, month) if d <= today]


# ── Attendance lockout (Medium/Prime plans only) ────────────────────────────
# Mirrors utils/auth.py's _check_login_lockout/_record_login_failure/
# _clear_login_failures pattern, keyed by (employee_id, date) instead of
# (identifier, attempt_type) and backed by its own attendance_lockouts
# table rather than the attendance table itself -- a row in `attendance`
# for a given (employee_id, date) doesn't exist until the FIRST SUCCESSFUL
# check-in (see blueprints/attendance.py's attendance() route), so a failed
# attempt has nowhere to persist on that table. Written synchronously (no
# async_writer queue like the login-lockout path) since attendance check-in
# isn't brute-forced at login-brute-force scale and this already runs
# inside the check-in request handler.
ATTENDANCE_LOCKOUT_MAX_ATTEMPTS = 4


def lockout_message(failed_count, reason):
    """What a locked employee is shown: that check-in is locked for today, why,
    and who can help. The cause on its own ("Face does not match") reads as
    "try again": on 2026-12-04 one employee retried 14 times in seven minutes
    without being told they were locked. Only the cause's first sentence is
    kept, so "Face did not match. Please try again." doesn't invite a retry."""
    cause = (reason or "").strip().split(". ")[0].strip().rstrip(".")
    try:
        attempts = int(failed_count)
    except (TypeError, ValueError):
        attempts = 0
    if attempts < 1:
        attempts = ATTENDANCE_LOCKOUT_MAX_ATTEMPTS
    msg = f"Check-in locked: {attempts} failed attempts today"
    if cause:
        msg += f" ({cause})"
    return msg + ". Ask your admin to mark today's attendance."


def check_attendance_lockout(employee_id, date):
    """Returns (locked: bool, message: str); the message is lockout_message()."""
    try:
        db = get_db_connection()
        cursor = db.cursor(buffered=True)
        cursor.execute(
            "SELECT locked, lock_reason, failed_count FROM attendance_lockouts "
            "WHERE employee_id=%s AND date=%s",
            (employee_id, date)
        )
        row = cursor.fetchone()
        cursor.close()
        db.close()
        if row and row[0]:
            return True, lockout_message(row[2], row[1])
    except Exception as exc:
        # Fails open (treated as not-locked) -- acceptable since this is a
        # UX guard against repeated failed check-ins, not the actual
        # authentication check itself, but still worth logging since a
        # lockout silently not being enforced is worth knowing about.
        app_log.warning("check_attendance_lockout failed for %s on %s: %s", employee_id, date, exc, exc_info=True)
    return False, ""


def record_attendance_failure(employee_id, date, reason):
    """Called on every failed kiosk check-in attempt (face mismatch,
    fingerprint verify failure) -- available to every tenant. At
    ATTENDANCE_LOCKOUT_MAX_ATTEMPTS, locks online attendance for that
    employee/date -- only an admin can mark it after that (correct_attendance/
    bulk_mark_attendance, which also clear the lock on a successful write)."""
    try:
        db = get_db_connection()
        cursor = db.cursor(buffered=True)
        cursor.execute(
            "INSERT INTO attendance_lockouts (employee_id, date, failed_count) "
            "VALUES (%s, %s, 1) "
            "ON CONFLICT (employee_id, date) DO UPDATE SET "
            "failed_count=attendance_lockouts.failed_count+1",
            (employee_id, date)
        )
        db.commit()
        cursor.execute(
            "SELECT failed_count FROM attendance_lockouts WHERE employee_id=%s AND date=%s",
            (employee_id, date)
        )
        row = cursor.fetchone()
        if row and row[0] >= ATTENDANCE_LOCKOUT_MAX_ATTEMPTS:
            cursor.execute(
                "UPDATE attendance_lockouts SET locked=1, lock_reason=%s, locked_at=NOW() "
                "WHERE employee_id=%s AND date=%s",
                (reason, employee_id, date)
            )
            db.commit()
        cursor.close()
        db.close()
    except Exception as exc:
        app_log.warning("record_attendance_failure failed for %s on %s: %s", employee_id, date, exc, exc_info=True)


def clear_attendance_lockout(employee_id, date, admin_username=None):
    """Called after an admin manually marks attendance for that day
    (correct_attendance/bulk_mark_attendance) -- marking attendance IS the
    unlock action, no separate unlock UI needed."""
    try:
        db = get_db_connection()
        cursor = db.cursor(buffered=True)
        cursor.execute(
            "UPDATE attendance_lockouts SET locked=0, unlocked_by=%s "
            "WHERE employee_id=%s AND date=%s",
            (admin_username, employee_id, date)
        )
        db.commit()
        cursor.close()
        db.close()
    except Exception as exc:
        app_log.warning("clear_attendance_lockout failed for %s on %s: %s", employee_id, date, exc, exc_info=True)
