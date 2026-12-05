"""Overtime requests: an employee asks for overtime on a day (web portal or
mobile app), Admin and HR -- anyone whose role can edit Overtime -- approve or
reject it, and only approved overtime is paid.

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


def submit(cursor, emp_id, day, minutes, reason, encrypt_amount, default_shift_end):
    """Save the request on the caller's cursor (caller commits). A Pending
    record the attendance scan already found for that day gets the reason
    and the cap; a day already decided or already requested is refused.
    -> the overtime record's id. Raises RequestError."""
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
                "ot_minutes=%s, ot_pay=%s WHERE id=%s",
                (reason, minutes, minutes, encrypt_amount(ot.pay_for(cursor, emp_id, minutes)), oid))
        else:
            cursor.execute(
                "UPDATE overtime_records SET requested_by_employee=1, employee_reason=%s, requested_minutes=%s "
                "WHERE id=%s", (reason, minutes, oid))
        return oid
    _start, shift_end = ot.employee_shift(cursor, emp_id)
    shift_end = shift_end or default_shift_end
    # actual_logout is NOT NULL; until the day is worked it holds the shift end.
    cursor.execute("""
        INSERT INTO overtime_records (employee_id, date, shift_end, actual_logout, ot_minutes, ot_pay,
                                      status, requested_by_employee, employee_reason, requested_minutes)
        VALUES (%s, %s, %s, %s, 0, %s, 'Pending', 1, %s, %s) RETURNING id
    """, (emp_id, day, shift_end, shift_end, encrypt_amount(0), reason, minutes))
    return cursor.fetchone()[0]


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


def asked(minutes):
    """'2h 0m of overtime', or just 'overtime' for a request without hours."""
    return f"{ot.describe(minutes)} of overtime" if minutes else "overtime"


def notify_approvers(emp_id, emp_name, day, minutes, reason):
    """In-app notice for the admin panel, and an email to the admin-panel
    accounts (Administrator, HR and managers) when mail is set up."""
    from utils.email_utils import get_admin_emails, get_email_config, send_email_async
    from utils.helpers import _create_notification
    who = f"{emp_name} ({emp_id})" if emp_name else emp_id
    when = day.strftime("%d %b %Y")
    short = reason if len(reason) <= 120 else reason[:117] + "..."
    _create_notification("admin", "Overtime request",
                         f"{who} asked for {asked(minutes)} on {when}: {short}")
    try:
        config = get_email_config()
        if not config:
            return
        body = email_html("Overtime request", "#2563eb", "An employee has asked for overtime.",
                          [("Employee", who), ("Date", when), ("Hours asked for", ot.describe(minutes) if minutes else "Not given"),
                           ("Reason", reason)],
                          "Open OT & Comp-off in the admin panel to approve or reject it. "
                          "Only approved overtime is paid.")
        for address in get_admin_emails():
            send_email_async(address, f"Overtime request -- {emp_name or emp_id} ({when})", body, config)
    except Exception as exc:
        app_log.warning("Overtime request email failed: %s", exc)


def notify_employee(emp_id, emp_name, emp_email, alerts_on, day, status, minutes, requested, notes):
    """Tell the employee the decision: in-app always, email when they have
    email alerts on and mail is set up. -> True when an email was queued."""
    from utils.email_utils import get_email_config, send_email_async
    from utils.helpers import _create_notification
    when = day.strftime("%d %b %Y") if hasattr(day, "strftime") else str(day)
    if status == "Approved":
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
