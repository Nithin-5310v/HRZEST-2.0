# -*- coding: utf-8 -*-
"""The working day's end, automatic check-out and overtime check-in
(owner's rules, 2026-12-05).

- A day ends at the shift end. After a late login (status "Late Login") it
  ends when the whole shift length has been worked from the check-in:
  9:40 in on a 9:00-18:00 shift -> 18:40. Working that long makes the day a
  Full Day with no late deduction (attendance_utils.classify_by_worked_minutes).
- Nobody stays checked in past the day's end: 15 minutes after it the
  employee is checked out (run_auto_logout(), and any later punch), and the
  day's end is what is saved -- no overtime builds up without approval.
- Checking in again after the day's end needs an approved overtime request
  (utils/overtime_requests.py). A From-To request opens check-in 15 minutes
  before its start and is checked out 15 minutes after its end (saved as the
  end); the overtime paid is the time worked inside the window. A request
  from the older app gives hours only: its window starts at the day's end.
- Checking in again during the day (back from a break) is allowed, as before.

Pure helpers plus small readers; close_session() writes on the caller's
cursor and the caller commits.
"""
import datetime

from extensions import app_log

AUTO_LOGOUT_AFTER_MIN = 15     # checked out this long after the day's (or overtime's) end
OT_EARLY_CHECKIN_MIN = 15      # overtime check-in opens this long before its start
NO_HOURS_WINDOW_MIN = 12 * 60  # an approved request with no hours (oldest app): at most this long


def _time(value):
    """A stored time (TIME, interval, or text -- possibly with fractions of
    a second) as a datetime.time, or None."""
    from utils.attendance_utils import _as_time
    if isinstance(value, str):
        value = value.split(".")[0]
    return _as_time(value)


def _fmt(dt):
    return dt.strftime("%H:%M")


def shift_span(day, s_start, s_end):
    """(start, end) datetimes of the shift on `day`; an overnight shift ends the next day."""
    start = datetime.datetime.combine(day, _time(s_start))
    end = datetime.datetime.combine(day, _time(s_end))
    if end <= start:
        end += datetime.timedelta(days=1)
    return start, end


def day_end(day, login_time, login_status, s_start, s_end):
    """When the working day ends: the shift end, or after a late login the
    check-in plus the shift's length (when that is later)."""
    start, end = shift_span(day, s_start, s_end)
    login = _time(login_time)
    if login is None or login_status != "Late Login":
        return end
    return max(end, datetime.datetime.combine(day, login) + (end - start))


def request_window(day, req_start, req_end, req_minutes, by_employee, end_of_day, s_start, s_end):
    """(start, end) datetimes an approved request covers, or None.
    From-To: those times (an overnight shift's window after midnight is the
    next day; an end before the start is the next day). Hours only: from the
    day's end for that long. No hours (oldest app): from the day's end."""
    start_t, end_t = _time(req_start), _time(req_end)
    if start_t is not None and end_t is not None:
        shift_start, shift_end = shift_span(day, s_start, s_end)
        start = datetime.datetime.combine(day, start_t)
        if shift_end.date() > day and start < shift_start:
            start += datetime.timedelta(days=1)
        end = datetime.datetime.combine(start.date(), end_t)
        if end <= start:
            end += datetime.timedelta(days=1)
        return start, end
    if req_minutes:
        return end_of_day, end_of_day + datetime.timedelta(minutes=int(req_minutes))
    if by_employee:
        return end_of_day, end_of_day + datetime.timedelta(minutes=NO_HOURS_WINDOW_MIN)
    return None


def approved_window(cursor, emp_id, day, end_of_day, s_start, s_end):
    """The window of the employee's approved overtime request for `day`, or None."""
    cursor.execute(
        "SELECT requested_start, requested_end, requested_minutes, COALESCE(requested_by_employee, 0) "
        "FROM overtime_records WHERE employee_id=%s AND date=%s AND status='Approved'", (emp_id, day))
    row = cursor.fetchone()
    if not row or not row[3]:
        return None     # no request, or overtime an admin approved after it was worked
    return request_window(day, row[0], row[1], row[2], row[3], end_of_day, s_start, s_end)


def is_overtime_session(day, last_relogin, end_of_day, window):
    """True when the open session is overtime: checked in again at or after
    the day's end, or within the 15 minutes before an approved window."""
    relogin = _time(last_relogin)
    if relogin is None:
        return False
    relogin_dt = datetime.datetime.combine(day, relogin)
    if relogin_dt >= end_of_day:
        return True
    return bool(window) and relogin_dt >= window[0] - datetime.timedelta(minutes=OT_EARLY_CHECKIN_MIN)


def session_end(day, last_relogin, end_of_day, window):
    """When the open session ends: an approved window's end when the session
    is overtime or the window starts within 15 minutes of the day's end (the
    employee works straight on), else the day's end."""
    if window and (window[0] <= end_of_day + datetime.timedelta(minutes=AUTO_LOGOUT_AFTER_MIN)
                   or is_overtime_session(day, last_relogin, end_of_day, window)):
        return window[1]
    return end_of_day


def approver_label(cursor, emp_id):
    from utils.overtime_requests import approver_for
    return approver_for(cursor, emp_id)[1]


def relogin_refusal(cursor, emp_id, day, now_dt, login_time, login_status, s_start, s_end):
    """None when the employee may check in again now, else the "Type: reason"
    to show. During the day: always allowed. After it: only inside an
    approved overtime window (from 15 minutes before its start)."""
    end = day_end(day, login_time, login_status, s_start, s_end)
    now_dt = now_dt.replace(tzinfo=None)
    if now_dt < end:
        return None
    window = approved_window(cursor, emp_id, day, end, s_start, s_end)
    if not window:
        return (f"Overtime not approved: your working day ended at {_fmt(end)}. Ask "
                f"{approver_label(cursor, emp_id)} to approve an overtime request for today before checking in again.")
    opens = window[0] - datetime.timedelta(minutes=OT_EARLY_CHECKIN_MIN)
    if now_dt < opens:
        return (f"Too early for overtime: your approved overtime starts at {_fmt(window[0])}. "
                f"You can check in from {_fmt(opens)}.")
    if now_dt >= window[1]:
        return f"Overtime over: your approved overtime ended at {_fmt(window[1])}."
    return None


def close_session(cursor, emp_id, day, now_dt, record, shift, auto=False):
    """Check the employee out (UPDATE on the caller's cursor; the caller
    commits, then calls attendance_utils.detect_overtime with the time saved).

    record: (login_time, login_status, worked_minutes, last_relogin,
    attendance_type, logout_status) of the open attendance row. shift:
    (start, half, end). A punch 15 minutes or more after the session's end
    (or the auto check-out) saves the session's end instead of the punch.
    Closing an overtime session keeps the day's type from its first
    check-out, so overtime never turns a late day into a full one.
    -> dict(logout_time, out_status, att_type, worked, capped)."""
    from utils.attendance_utils import classify_by_worked_minutes, classify_logout
    login_time, login_status, worked_stored, last_relogin, type_stored, out_stored = record
    s_start, s_half, s_end = shift
    now_dt = now_dt.replace(tzinfo=None)
    end = day_end(day, login_time, login_status, s_start, s_end)
    window = approved_window(cursor, emp_id, day, end, s_start, s_end)
    until = session_end(day, last_relogin, end, window)
    capped = auto or now_dt >= until + datetime.timedelta(minutes=AUTO_LOGOUT_AFTER_MIN)
    started = _time(last_relogin) or _time(login_time)
    session_start = datetime.datetime.combine(day, started)
    # A first check-in after the day had ended is closed at that check-in:
    # never a check-out before it, and no time worked without approval.
    logout_dt = max(until, session_start) if capped else now_dt
    worked = int(worked_stored or 0) + max(0, int((logout_dt - session_start).total_seconds() // 60))
    logout_t = logout_dt.time().replace(microsecond=0)
    if is_overtime_session(day, last_relogin, end, window) and type_stored:
        out_status, att_type = out_stored or "Completed", type_stored
    else:
        out_status = classify_logout(logout_t, s_half, s_end)
        att_type = classify_by_worked_minutes(login_status, worked, s_start, s_end)
    cursor.execute(
        "UPDATE attendance SET logout_time=%s, logout_status=%s, attendance_type=%s, worked_minutes=%s, "
        "auto_logout=%s WHERE employee_id=%s AND date=%s",
        (logout_t, out_status, att_type, worked, 1 if capped else 0, emp_id, day))
    return {"logout_time": logout_t, "out_status": out_status, "att_type": att_type,
            "worked": worked, "capped": capped}


def capped_note(result):
    """The line a punch's answer adds when the session's end was saved, not the punch."""
    if not result.get("capped"):
        return ""
    return (f"Checked out at {result['logout_time'].strftime('%H:%M')}: your working day "
            "(or approved overtime) ended then.")


# ── the automatic check-out ─────────────────────────────────────────────────

def auto_logout_tenant(cursor, db, now_dt):
    """Check out everyone still checked in 15 minutes after their session's
    end (today's and yesterday's rows only). Commits per employee.
    -> [(employee_id, day, time saved)]."""
    from utils.attendance_utils import detect_overtime, get_employee_shift
    now_dt = now_dt.replace(tzinfo=None)
    cursor.execute(
        "SELECT employee_id, date, login_time, status, worked_minutes, last_relogin, attendance_type, "
        "logout_status FROM attendance WHERE logout_time IS NULL AND login_time IS NOT NULL "
        "AND date >= %s AND date <= %s", (now_dt.date() - datetime.timedelta(days=1), now_dt.date()))
    closed = []
    for emp_id, day, login_time, status, worked, relogin, att_type, out_status in cursor.fetchall():
        try:
            s_start, s_half, s_end, _name = get_employee_shift(emp_id, cursor)
            end = day_end(day, login_time, status, s_start, s_end)
            window = approved_window(cursor, emp_id, day, end, s_start, s_end)
            until = session_end(day, relogin, end, window)
            if now_dt < until + datetime.timedelta(minutes=AUTO_LOGOUT_AFTER_MIN):
                continue
            result = close_session(cursor, emp_id, day, now_dt,
                                   (login_time, status, worked, relogin, att_type, out_status),
                                   (s_start, s_half, s_end), auto=True)
            db.commit()
            detect_overtime(emp_id, day, result["logout_time"])
            closed.append((emp_id, day, result["logout_time"]))
        except Exception:
            db.rollback()
            app_log.warning("Auto check-out failed for %s on %s", emp_id, day, exc_info=True)
    return closed


def run_auto_logout():
    """Scheduler entry point (wsgi.py, every few minutes): every tenant, in
    its own company time zone."""
    from flask import g
    from database import get_master_db
    from extensions import app
    from utils.helpers import company_now

    def _one(schema):
        with app.app_context():
            g.tenant_db = schema
            from database import get_db_connection
            db = get_db_connection()
            cursor = db.cursor(buffered=True)
            try:
                closed = auto_logout_tenant(cursor, db, company_now())
            finally:
                cursor.close()
                db.close()
            if closed:
                from utils.helpers import _audit    # outside a request the actor is "system"
                for emp_id, day, saved in closed:
                    _audit("auto_logout", "attendance", emp_id,
                           f"{day}: checked out automatically, {saved.strftime('%H:%M')} saved")
            return len(closed)

    results = {}
    schemas = ["public"]
    try:
        mdb = get_master_db()
        mcur = mdb.cursor()
        mcur.execute("SELECT db_name FROM tenants")
        schemas += [r[0] for r in mcur.fetchall() if r[0]]
        mcur.close()
        mdb.close()
    except Exception:
        app_log.warning("auto check-out: could not list tenants", exc_info=True)
    for schema in schemas:
        try:
            results[schema] = _one(schema)
        except Exception:
            app_log.warning("auto check-out failed for %s", schema, exc_info=True)
    return results
