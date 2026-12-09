# -*- coding: utf-8 -*-
"""Shift timings and payroll rules -- per company.

Each company configures its own default shift (company_settings.shift_start/
shift_half/shift_end), grace minutes and payroll rules (late/half-day
deduction %, holiday pay, leave pay). Read them through shift_rules() /
salary_rules(), which go through get_company_settings() -- already scoped to
the current tenant (g.tenant_db) and cached per tenant, invalidated by
invalidate_settings_cache() when settings are saved.

These used to be module-level globals loaded once at startup from the
default schema and overwritten by whichever company last saved its settings,
so one company's rules were silently applied to another (QA BUG-01). Never
reintroduce process-wide mutable state here.
"""
import datetime
import math
from collections import namedtuple

# Default geofence radius. The office location itself is per company
# (company_settings.office_lat/office_lon, set in Settings); the old
# process-wide OFFICE_LAT/OFFICE_LON were no longer read (QA DEAD-02).
OFFICE_RADIUS_M = 300

# Defaults for a company that hasn't configured its own values (these match
# the company_settings column defaults).
DEFAULT_SHIFT_START = datetime.time(9, 0)
DEFAULT_SHIFT_HALF = datetime.time(13, 0)
DEFAULT_SHIFT_END = datetime.time(18, 0)
DEFAULT_GRACE_MINUTES = 15
DEFAULT_LATE_DEDUCTION_PCT = 10.0
DEFAULT_HALF_DAY_DEDUCTION_PCT = 50.0
# Fewest hours worked that still earn a Half Day; under it the day is Absent.
DEFAULT_HALF_DAY_MIN_HOURS = 3.0
# Early logout paid by the hour (owner's decision, 2026-12-05): on.
DEFAULT_EARLY_LOGOUT_HOURLY = True
DEFAULT_HOLIDAY_PAY = "paid"    # "paid" | "unpaid"
DEFAULT_LEAVE_PAY = "exclude"   # "exclude" | "absent"

ShiftRules = namedtuple("ShiftRules", "start half end grace_minutes")
SalaryRules = namedtuple("SalaryRules", "late_deduction_rate half_day_rate holiday_pay leave_pay")
EarlyLogoutRule = namedtuple("EarlyLogoutRule", "enabled since grace_minutes")


def as_time(value, default):
    """company_settings TIME values arrive as time, timedelta or "HH:MM[:SS]"."""
    if value is None or value == "":
        return default
    if isinstance(value, datetime.time):
        return value
    if isinstance(value, datetime.timedelta):
        total = int(value.total_seconds())
        return datetime.time((total // 3600) % 24, (total % 3600) // 60)
    try:
        parts = [int(p) for p in str(value).split(":")[:3]]
        return datetime.time(*parts)
    except (TypeError, ValueError):
        return default


def _settings():
    from utils.helpers import get_company_settings  # local import: helpers imports far more than config
    return get_company_settings()


def shift_rules():
    """The current company's default shift and grace minutes."""
    co = _settings()
    grace = co.get("grace_minutes")
    return ShiftRules(
        start=as_time(co.get("shift_start"), DEFAULT_SHIFT_START),
        half=as_time(co.get("shift_half"), DEFAULT_SHIFT_HALF),
        end=as_time(co.get("shift_end"), DEFAULT_SHIFT_END),
        grace_minutes=int(grace) if grace is not None else DEFAULT_GRACE_MINUTES,
    )


def deduction_pct(value, default, name):
    """A deduction percentage from Settings, as a number from 0 to 100.

    Unset -> the default (the column default, as before). A value that is not
    a percentage (text, NaN, below 0 or above 100 -- only possible by editing
    the database, since both settings forms clamp) is never applied: it falls
    back to the default and is logged as an error naming the stored value, so
    a bad value can't quietly take most of a day's pay."""
    if value is None or value == "":
        return default
    try:
        pct = float(value)
    except (TypeError, ValueError):
        pct = math.nan
    if not math.isfinite(pct) or not 0.0 <= pct <= 100.0:
        from extensions import app_log  # local import: extensions imports far more than config
        app_log.error("Settings: %s is %r, which is not a percentage from 0 to 100; using %s%% instead",
                      name, value, default)
        return default
    return pct


def half_day_min_minutes():
    """Minutes a checked-out day needs to count as Half Day (company setting
    half_day_min_hours, default 3 h). Below it the day is Absent."""
    hours = _settings().get("half_day_min_hours")
    try:
        hours = float(hours) if hours is not None else DEFAULT_HALF_DAY_MIN_HOURS
    except (TypeError, ValueError):
        hours = DEFAULT_HALF_DAY_MIN_HOURS
    return int(round(max(0.0, min(hours, 12.0)) * 60))


def salary_rules():
    """The current company's payroll rules (rates as fractions, e.g. 0.10).

    The one place payroll reads Settings -> Payroll Rules (company_settings,
    via get_company_settings(), which is cached and invalidated on save), so
    a change applies to the next report, payslip or payout."""
    co = _settings()
    late = deduction_pct(co.get("late_deduction_pct"), DEFAULT_LATE_DEDUCTION_PCT, "late_deduction_pct")
    half = deduction_pct(co.get("half_day_deduction_pct"), DEFAULT_HALF_DAY_DEDUCTION_PCT,
                         "half_day_deduction_pct")
    return SalaryRules(
        late_deduction_rate=late / 100.0,
        half_day_rate=half / 100.0,
        holiday_pay=co.get("holiday_pay") or DEFAULT_HOLIDAY_PAY,
        leave_pay=co.get("leave_pay") or DEFAULT_LEAVE_PAY,
    )


def early_logout_rule():
    """Settings -> Payroll Rules -> Early logout (owner's decision,
    2026-12-05): a day checked out before the shift end loses the whole
    hours missed (rounded down) at the hourly rate -- the day's pay / the
    shift's hours -- once the company's grace minutes have passed.

    since: the first day it applies (company_settings.early_logout_from:
    the 1st of the month it was switched on), so months already paid keep
    the pay they had. None = every day (a company created with it on)."""
    co = _settings()
    on = co.get("early_logout_hourly")
    since = co.get("early_logout_from")
    if isinstance(since, str):
        try:
            since = datetime.date.fromisoformat(since[:10])
        except ValueError:
            since = None
    elif isinstance(since, datetime.datetime):
        since = since.date()
    elif not isinstance(since, datetime.date):
        since = None
    return EarlyLogoutRule(
        enabled=DEFAULT_EARLY_LOGOUT_HOURLY if on is None else bool(on),
        since=since,
        grace_minutes=shift_rules().grace_minutes,
    )
