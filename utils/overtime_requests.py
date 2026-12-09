"""Overtime requests: an employee asks for overtime on a day (web portal or
mobile app), their assigned HR approves or rejects it -- an Administrator
can too, and decides for an employee with no assigned HR (owner's rule,
2026-12-05) -- and only approved overtime is paid.

A request names the time: From-To (e.g. 18:30-20:30). Once approved, the
employee can check in again after their working day for that window and is
paid for the time worked inside it (utils/workday.py,
utils/attendance_utils._requested_overtime_minutes).

Pay is for the time actually worked past the shift, and never more than the
hours asked for: utils/attendance_utils.py's _record_overtime() fills in the
minutes at check-out, capped at requested_minutes, also after an approval.
An overtime record the attendance scan found by itself (no request) still
needs an approval before payroll pays it (blueprints/payroll.py).

The hours are optional in the API: the mobile app before this change sends
only a date and a reason. Such a request has no cap -- it is paid for the
time worked past the shift, once approved -- and the website form and the
current app always send hours."""
import datetime
import html as _html
import math

from extensions import app_log
from utils import overtime as ot

PAST_DAYS = 7          # a request can be made for a day up to a week back ...
FUTURE_DAYS = 30       # ... or up to a month ahead
MIN_HOURS, MAX_HOURS = 0.5, 12.0
REASON_MAX = 500


class RequestError(ValueError):
    """A request that can't be accepted; str() is the "Type: reason" message."""


def parse_request(date_raw, hours_raw, reason_raw, today):
    """(date, requested minutes, reason) from the form or JSON values; the
    minutes are None when no hours were given (see the module docstring).
    Raises RequestError."""
    reason = " ".join(str(reason_raw or "").split())
    if not reason:
        raise RequestError("Missing reason: say what the overtime is for.")
    if len(reason) > REASON_MAX:
        raise RequestError(f"Reason too long: keep it under {REASON_MAX} characters.")
    try:
        day = datetime.date.fromisoformat(str(date_raw or today).strip()[:10])
    except ValueError:
        raise RequestError("Invalid date: pick the day from the calendar.") from None
    if day < today - datetime.timedelta(days=PAST_DAYS):
        raise RequestError(f"Date too far back: overtime can be asked for up to {PAST_DAYS} days back.")
    if day > today + datetime.timedelta(days=FUTURE_DAYS):
        raise RequestError(f"Date too far ahead: overtime can be asked for up to {FUTURE_DAYS} days ahead.")
    hours_txt = "" if hours_raw is None else str(hours_raw).strip()
    if not hours_txt:
        return day, None, reason
    try:
        hours = float(hours_txt)
    except ValueError:
        raise RequestError("Invalid hours: enter how many extra hours, e.g. 2.") from None
    if not math.isfinite(hours) or not MIN_HOURS <= hours <= MAX_HOURS:
        raise RequestError(f"Invalid hours: enter between {MIN_HOURS:g} and {MAX_HOURS:g} hours.")
    return day, int(round(hours * 60)), reason


def parse_window(start_raw, end_raw):
    """(start, end, minutes) of a From-To request; (None, None, None) when
    neither time is given (a request from the older app: hours only). An end
    before the start runs past midnight. Raises RequestError."""
    start_txt = str(start_raw or "").strip()
    end_txt = str(end_raw or "").strip()
    if not start_txt and not end_txt:
        return None, None, None
    if not start_txt or not end_txt:
        raise RequestError("Missing time: give both the From and the To time of the overtime.")
    try:
        start = datetime.datetime.strptime(start_txt[:5], "%H:%M").time()
        end = datetime.datetime.strptime(end_txt[:5], "%H:%M").time()
    except ValueError:
        raise RequestError("Invalid time: enter the From and To times as HH:MM, e.g. 18:30.") from None
    minutes = ((end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)) % (24 * 60)
    if not MIN_HOURS * 60 <= minutes <= MAX_HOURS * 60:
        raise RequestError(f"Invalid time: overtime must be between {MIN_HOURS:g} and {MAX_HOURS:g} hours long.")
    return start, end, minutes


def approver_for(cursor, emp_id):
    """(username, label) of who decides the employee's overtime: their
    assigned HR ("Name (ID)"), or (None, "your Administrator")."""
    cursor.execute("SELECT assigned_hr_username FROM employees WHERE employee_id=%s", (emp_id,))
    row = cursor.fetchone()
    hr = row[0] if row and row[0] else None
    if not hr:
        return None, "your Administrator"
    cursor.execute("SELECT name FROM employees WHERE employee_id=%s", (hr,))
    name_row = cursor.fetchone()
    return hr, (f"{name_row[0]} ({hr})" if name_row and name_row[0] else hr)


def decision_refusal(cursor, emp_id, requested):
    """None when the caller may decide this overtime, else the "Type: reason".
    An employee's own request is decided by their assigned HR or an
    Administrator; with no assigned HR, by an Administrator. Overtime the
    attendance scan found by itself (no request) keeps the old rule."""
    if not requested:
        return None
    from utils.helpers.scoping import admin_actor
    actor, role = admin_actor()
    if role in ("admin", "superadmin"):
        return None
    hr, label = approver_for(cursor, emp_id)
    if hr and hr == actor:
        return None
    if hr:
        return f"Not your employee: only {label}, their HR, or an Administrator can decide this overtime request."
    return "Administrator only: this employee has no assigned HR, so an Administrator decides their overtime."


def submit(cursor, emp_id, day, minutes, reason, encrypt_amount, default_shift_end, window=None):
    """Save the request on the caller's cursor (caller commits). A Pending
    record the attendance scan already found for that day gets the reason
    and the cap; a day already decided or already requested is refused.
    window: (start, end) of a From-To request, else None. -> the overtime
    record's id. Raises RequestError."""
    req_start, req_end = window if window else (None, None)
    cursor.execute(
        "SELECT id, status, COALESCE(requested_by_employee, 0), edited_by, ot_minutes "
        "FROM overtime_records WHERE employee_id=%s AND date=%s FOR UPDATE",
        (emp_id, day))
    row = cursor.fetchone()
    when = day.strftime("%d %b %Y")
    if row:
        oid, status, by_employee, edited_by, found = row
        if by_employee:
            raise RequestError(f"Already requested: you have an overtime request for {when}.")
        if status != "Pending":
            raise RequestError(f"Already decided: the overtime for {when} is already {str(status).lower()}.")
        found = int(found or 0)
        if minutes is not None and edited_by is None and found > minutes:
            # Paid up to the hours asked for (see the module docstring).
            cursor.execute(
                "UPDATE overtime_records SET requested_by_employee=1, employee_reason=%s, requested_minutes=%s, "
                "requested_start=%s, requested_end=%s, ot_minutes=%s, ot_pay=%s WHERE id=%s",
                (reason, minutes, req_start, req_end, minutes, encrypt_amount(ot.pay_for(cursor, emp_id, minutes)),
                 oid))
        else:
            cursor.execute(
                "UPDATE overtime_records SET requested_by_employee=1, employee_reason=%s, requested_minutes=%s, "
                "requested_start=%s, requested_end=%s WHERE id=%s", (reason, minutes, req_start, req_end, oid))
        return oid
    _start, shift_end = ot.employee_shift(cursor, emp_id)
    shift_end = shift_end or default_shift_end
    # actual_logout is NOT NULL; until the day is worked it holds the shift end.
    cursor.execute("""
        INSERT INTO overtime_records (employee_id, date, shift_end, actual_logout, ot_minutes, ot_pay,
                                      status, requested_by_employee, employee_reason, requested_minutes,
                                      requested_start, requested_end)
        VALUES (%s, %s, %s, %s, 0, %s, 'Pending', 1, %s, %s, %s, %s) RETURNING id
    """, (emp_id, day, shift_end, shift_end, encrypt_amount(0), reason, minutes, req_start, req_end))
    return cursor.fetchone()[0]


def check_window_after_shift(cursor, emp_id, window):
    """A From-To request starts at or after the shift's end (a day shift;
    an overnight shift isn't checked). Raises RequestError."""
    if not window:
        return
    shift_start, shift_end = ot.employee_shift(cursor, emp_id)
    if not shift_start or not shift_end or shift_end <= shift_start:
        return
    if window[0] < shift_end:
        raise RequestError(f"Invalid time: overtime starts at or after your shift ends at {shift_end:%H:%M}.")


def default_window(cursor, emp_id, hours=2):
    """("HH:MM", "HH:MM") the request form starts at: the shift's end and
    two hours after it."""
    _start, shift_end = ot.employee_shift(cursor, emp_id)
    start = datetime.datetime.combine(datetime.date(2000, 1, 1), shift_end)
    return start.strftime("%H:%M"), (start + datetime.timedelta(hours=hours)).strftime("%H:%M")


def window_label(start, end):
    """'18:30-20:30', or '' without a window."""
    from utils.workday import _time
    start, end = _time(start), _time(end)
    return f"{start:%H:%M}-{end:%H:%M}" if start and end else ""


def email_html(title, color, greeting, lines, footer):
    """A small notification email; every value is escaped here."""
    rows = "".join(
        f'<p style="margin:6px 0 0;font-size:13px;color:#475569;"><strong>{_html.escape(k)}:</strong> '
        f'{_html.escape(str(v))}</p>' for k, v in lines)
    return f"""
<div style="font-family:Arial,sans-serif;max-width:520px;margin:0 auto;background:#fff;border-radius:12px;
     overflow:hidden;border:1px solid #e2e8f0;">
  <div style="background:{color};padding:20px;color:#fff;text-align:center;">
    <h2 style="margin:0;font-size:20px;">{_html.escape(title)}</h2>
  </div>
  <div style="padding:24px 28px;">
    <p style="font-size:14px;color:#1e293b;margin:0 0 12px;">{_html.escape(greeting)}</p>
    <div style="background:#f8fafc;border-left:4px solid {color};border-radius:8px;padding:12px 16px;">{rows}</div>
    <p style="font-size:12px;color:#94a3b8;margin-top:18px;">{_html.escape(footer)}</p>
  </div>
</div>"""


def asked(minutes, window=None):
    """'overtime 18:30-20:30', '2h 0m of overtime', or just 'overtime' for a
    request without hours."""
    if window:
        return f"overtime {window_label(*window)}"
    return f"{ot.describe(minutes)} of overtime" if minutes else "overtime"


def _hr_contact(hr):
    """(is an employee, [email]) of an assigned HR: the email of their
    admin-panel account, else of their employee record. An HR login made
    before HRs had to be employees has no employee record."""
    from database import get_db_connection
    from utils.helpers import decrypt_pii
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        cursor.execute("SELECT email FROM employees WHERE employee_id=%s", (hr,))
        emp = cursor.fetchone()
        cursor.execute("SELECT email FROM admin_users WHERE username=%s AND email IS NOT NULL AND email != ''",
                       (hr,))
        row = cursor.fetchone()
        email = row[0] if row else (decrypt_pii(emp[0]) if emp and emp[0] else "")
        return bool(emp), ([email] if email else [])
    finally:
        cursor.close()
        db.close()


def notify_approvers(emp_id, emp_name, day, minutes, reason, window=None, approver=None):
    """Tell whoever decides it (approver_for): the assigned HR gets a notice
    in their app and an email; with no assigned HR, the admin panel gets the
    notice and the Administrators the email (when mail is set up)."""
    from utils.email_utils import get_billing_emails, get_email_config, send_email_async
    from utils.helpers import _create_notification
    hr, _label = approver or (None, "")
    who = f"{emp_name} ({emp_id})" if emp_name else emp_id
    when = day.strftime("%d %b %Y")
    short = reason if len(reason) <= 120 else reason[:117] + "..."
    text = f"{who} asked for {asked(minutes, window)} on {when}: {short}"
    hr_is_employee, emails = _hr_contact(hr) if hr else (False, [])
    if hr_is_employee:
        _create_notification("employee", "Overtime request", text, hr)     # their bell and phone
    else:
        _create_notification("admin", "Overtime request", text)
    try:
        config = get_email_config()
        if not config:
            return
        lines = [("Employee", who), ("Date", when)]
        if window:
            lines.append(("Time", window_label(*window)))
        lines += [("Hours asked for", ot.describe(minutes) if minutes else "Not given"), ("Reason", reason)]
        body = email_html("Overtime request", "#2563eb",
                          "An employee you are HR for has asked for overtime." if hr
                          else "An employee has asked for overtime.", lines,
                          "Open OT & Comp-off in the admin panel to approve or reject it. "
                          "Only approved overtime is paid.")
        for address in (emails if hr else get_billing_emails()):     # no HR: the Administrators
            send_email_async(address, f"Overtime request -- {emp_name or emp_id} ({when})", body, config)
    except Exception as exc:
        app_log.warning("Overtime request email failed: %s", exc)


def notify_employee(emp_id, emp_name, emp_email, alerts_on, day, status, minutes, requested, notes, window=None):
    """Tell the employee the decision: in-app always, email when they have
    email alerts on and mail is set up. -> True when an email was queued."""
    from utils.email_utils import get_email_config, send_email_async
    from utils.helpers import _create_notification
    when = day.strftime("%d %b %Y") if hasattr(day, "strftime") else str(day)
    if status == "Approved" and window:
        from utils.workday import OT_EARLY_CHECKIN_MIN, _time
        start = _time(window[0])
        # Clock arithmetic only: any date will do (not the server's today).
        opens = (datetime.datetime.combine(datetime.date(2000, 1, 1), start)
                 - datetime.timedelta(minutes=OT_EARLY_CHECKIN_MIN)).strftime("%H:%M")
        detail = (f"Time: {window_label(*window)}. Check in again from {opens}; you are checked out at "
                  f"{window_label(*window)[-5:]}. The time you work in that window is paid with your salary.")
    elif status == "Approved":
        if minutes:
            detail = f"{ot.describe(minutes)} of overtime will be paid with your salary."
        elif requested:
            detail = (f"The time you work past your shift, up to {ot.describe(requested)}, "
                      "will be paid with your salary.")
        else:
            detail = "It will be paid with your salary."
    else:
        detail = f"Note: {notes}" if notes else "Contact HR if you have questions."
    _create_notification("employee", f"Overtime {status.lower()}",
                         f"Your overtime for {when} was {status.lower()}. {detail}", emp_id)
    if not (alerts_on and emp_email):
        return False
    try:
        config = get_email_config()
        if not config:
            return False
        color = "#16a34a" if status == "Approved" else "#dc2626"
        body = email_html(f"Overtime {status.lower()}", color, f"Hi {emp_name or emp_id},",
                          [("Date", when), ("Status", status), ("Details", detail)],
                          "For questions, contact your HR administrator.")
        send_email_async(emp_email, f"Overtime {status.lower()} -- {when}", body, config)
        return True
    except Exception as exc:
        app_log.warning("Overtime decision email failed: %s", exc)
        return False
