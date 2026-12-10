# -*- coding: utf-8 -*-
"""Overtime rules and pay (owner's request, 2026-12-02).

An employee is on overtime when they work past their shift's end by at
least the company's minimum (1 hour by default, OT page -> Settings). Late
arrival doesn't turn into overtime: the minutes counted are the time after
the shift end, but never more than the day's work beyond the shift's length.

Pay is hourly: the hourly rate is the employee's daily salary divided by
their shift's hours (8 when the shift is unknown), times the company's
overtime multiplier (1x by default; 1.5x or 2x where the company pays more),
pro rata for the minutes worked. Approved overtime is added to that month's
salary (utils/salary_utils.apply_statutory_deductions), unless the company
switches that off.

Pure helpers plus small readers; the writes stay in their blueprints.
"""
import datetime

DEFAULT_MIN_MINUTES = 60
DEFAULT_MULTIPLIER = 1.0
DEFAULT_SHIFT_MINUTES = 8 * 60
MAX_OT_MINUTES = 16 * 60          # a day's overtime can't be more than this
MULTIPLIER_RANGE = (0.5, 4.0)

SETTINGS_SQL = ("SELECT COALESCE(ot_min_minutes, %s), COALESCE(ot_rate_multiplier, %s), "
                "COALESCE(ot_pay_in_salary, 1) FROM company_settings LIMIT 1")


def settings(cursor):
    """{'min_minutes', 'multiplier', 'pay_in_salary'} from company_settings."""
    try:
        cursor.execute(SETTINGS_SQL, (DEFAULT_MIN_MINUTES, DEFAULT_MULTIPLIER))
        row = cursor.fetchone()
    except Exception:
        row = None
    if not row:
        return {"min_minutes": DEFAULT_MIN_MINUTES, "multiplier": DEFAULT_MULTIPLIER, "pay_in_salary": True}
    return {"min_minutes": int(row[0]), "multiplier": float(row[1]), "pay_in_salary": bool(int(row[2]))}


def _minutes(t):
    return t.hour * 60 + t.minute


def shift_minutes(start, end):
    """The shift's length in minutes (an overnight shift wraps past midnight)."""
    if not start or not end:
        return DEFAULT_SHIFT_MINUTES
    length = (_minutes(end) - _minutes(start)) % (24 * 60)
    return length or DEFAULT_SHIFT_MINUTES


def overtime_minutes(logout, shift_start, shift_end, worked_minutes=None, min_minutes=DEFAULT_MIN_MINUTES):
    """Minutes of overtime for a day, or 0 below the company's minimum.

    The time after the shift end, capped at the work beyond the shift's
    length when the day's worked minutes are known -- so arriving two hours
    late and leaving an hour late isn't overtime."""
    if not logout or not shift_end:
        return 0
    after_end = _minutes(logout) - _minutes(shift_end)
    if after_end <= 0:
        return 0
    ot = after_end
    if worked_minutes is not None:
        ot = min(ot, max(0, int(worked_minutes) - shift_minutes(shift_start, shift_end)))
    ot = min(ot, MAX_OT_MINUTES)
    return ot if ot >= min_minutes else 0


def hourly_rate(salary_per_day, shift_mins=DEFAULT_SHIFT_MINUTES):
    return float(salary_per_day or 0) / ((shift_mins or DEFAULT_SHIFT_MINUTES) / 60)


def overtime_pay(salary_per_day, shift_mins, ot_minutes, multiplier=DEFAULT_MULTIPLIER):
    """Hourly rate x multiplier x the overtime hours, rounded to paise."""
    return round(hourly_rate(salary_per_day, shift_mins) * float(multiplier) * int(ot_minutes or 0) / 60, 2)


def employee_shift(cursor, employee_id):
    """(start, end) of the employee's shift, else the company's shift rules."""
    import utils.config as cfg
    from utils.attendance_utils import _td_to_time
    cursor.execute("SELECT s.start_time, s.end_time FROM employees e JOIN shifts s ON e.shift_id=s.id "
                   "WHERE e.employee_id=%s", (employee_id,))
    row = cursor.fetchone()
    if row and row[0] is not None and row[1] is not None:
        return _td_to_time(row[0]), _td_to_time(row[1])
    rules = cfg.shift_rules()
    return rules.start, rules.end


def salary_per_day(cursor, employee_id):
    from utils.helpers import amount
    cursor.execute("SELECT salary_per_day FROM salary_config WHERE employee_id=%s", (employee_id,))
    row = cursor.fetchone()
    return float(amount(row[0])) if row and row[0] is not None else 0.0


def pay_for(cursor, employee_id, ot_minutes, ot_settings=None):
    """The rule's pay for this employee's overtime minutes."""
    ot_settings = ot_settings or settings(cursor)
    start, end = employee_shift(cursor, employee_id)
    return overtime_pay(salary_per_day(cursor, employee_id), shift_minutes(start, end), ot_minutes,
                        ot_settings["multiplier"])


def parse_duration(hours, minutes):
    """OT minutes from the form's hours and minutes boxes. Raises ValueError
    with the reason."""
    try:
        h = int(str(hours or "0").strip() or 0)
        m = int(str(minutes or "0").strip() or 0)
    except ValueError:
        raise ValueError("Invalid overtime: hours and minutes must be whole numbers.") from None
    if h < 0 or m < 0 or m > 59:
        raise ValueError("Invalid overtime: minutes must be between 0 and 59, and nothing can be negative.")
    total = h * 60 + m
    if total <= 0:
        raise ValueError("Invalid overtime: enter how long the overtime was.")
    if total > MAX_OT_MINUTES:
        raise ValueError(f"Invalid overtime: a day's overtime can't be more than {MAX_OT_MINUTES // 60} hours.")
    return total


def describe(minutes):
    """'1h 30m', '45m'."""
    minutes = int(minutes or 0)
    h, m = divmod(minutes, 60)
    return (f"{h}h " if h else "") + f"{m}m"


def end_plus(shift_end, minutes):
    """The clock time `minutes` after the shift end (for a hand-added record)."""
    day = datetime.datetime.combine(datetime.date(2000, 1, 3), shift_end)
    return (day + datetime.timedelta(minutes=int(minutes))).time()
