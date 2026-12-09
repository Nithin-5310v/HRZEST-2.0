# -*- coding: utf-8 -*-
"""Salary calculation and payslip rendering -- pure functions, no DB access.

Extracted from app.py as part of migrating the payroll routes into
blueprints/payroll.py -- payroll.py's manifest comment already flagged this
as the eventual plan ("stays in app.py until extracted to
utils/salary_utils.py"). Doing it now rather than having the blueprint
import back from app.py, which would create a real circular-import
dependency: wsgi.py needs to import the blueprint before or during
app.py's own import, and app.py importing utils.helpers/utils.auth/etc.
already happens at its own module top level.
"""
import utils.config as cfg
import utils.professional_tax as pt
from utils.attendance_utils import early_logout_hours, infer_type_legacy, shift_hours

PAYROLL_CONFIG_SQL = ("SELECT pf_employee_pct, pf_employer_pct, professional_tax, tds_annual_pct, pf_basic_cap, "
                      "pt_exempt_upto, pt_mid_upto, pt_mid_amount, "
                      "pf_enabled, pt_state, pt_slabs, pt_slabs_women, pt_feb_amount FROM payroll_config LIMIT 1")
# Professional Tax is by slab on the month's gross pay (owner's request,
# 2026-12-01). The three-slab columns -- nothing up to pt_exempt_upto,
# pt_mid_amount up to pt_mid_upto, professional_tax above (Telangana's
# slabs by default) -- apply until a company saves its state's slabs
# (pt_slabs, see utils/professional_tax.py).
PAYROLL_CONFIG_DEFAULTS = {"pf_employee_pct": 12.0, "pf_employer_pct": 12.0, "professional_tax": 200.0,
                           "tds_annual_pct": 0.0, "pf_basic_cap": 15000.0,
                           "pt_exempt_upto": 15000.0, "pt_mid_upto": 20000.0, "pt_mid_amount": 150.0}


def payroll_config_from_row(row):
    """The payroll_config row (PAYROLL_CONFIG_SQL) as a dict. Only a NULL
    column falls back to its default: a configured 0 stays 0 -- a company
    not registered for PF, or in a state without professional tax, sets
    them to 0, and `float(value or 12)` used to turn that back into 12% PF
    and Rs.200 PT on every payslip (QA BUG-40).

    A missing or NULL middle PT slab never exceeds the top one, so a
    company whose PT is 0 pays none in any slab (as the migration sets it).

    Besides the PAYROLL_CONFIG_DEFAULTS keys: pf_enabled (PF switched off
    makes both PF rates 0; the rates the company typed stay in
    pf_employee_pct_saved / pf_employer_pct_saved for the settings page),
    pt_slabs, pt_slabs_women, pt_feb_amount and pt_state."""
    row = tuple(row or ())
    values = dict(zip(PAYROLL_CONFIG_DEFAULTS, row))
    cfg = {key: float(default if values.get(key) is None else values[key])
           for key, default in PAYROLL_CONFIG_DEFAULTS.items()}
    if values.get("pt_mid_amount") is None:
        cfg["pt_mid_amount"] = min(PAYROLL_CONFIG_DEFAULTS["pt_mid_amount"], cfg["professional_tax"])
    pf_enabled, pt_state, pt_slabs, pt_slabs_women, pt_feb = (row[8:] + (None,) * 5)[:5]
    cfg["pf_enabled"] = pf_enabled is None or int(pf_enabled) != 0
    cfg["pf_employee_pct_saved"], cfg["pf_employer_pct_saved"] = cfg["pf_employee_pct"], cfg["pf_employer_pct"]
    if not cfg["pf_enabled"]:
        cfg["pf_employee_pct"] = cfg["pf_employer_pct"] = 0.0
    slabs = pt.slabs_from_json(pt_slabs) or pt.legacy_slabs(
        cfg["pt_exempt_upto"], cfg["pt_mid_upto"], cfg["pt_mid_amount"], cfg["professional_tax"])
    women = pt.slabs_from_json(pt_slabs_women)
    feb = None if pt_feb is None else float(pt_feb)
    cfg.update(pt_slabs=slabs, pt_slabs_women=women, pt_feb_amount=feb,
               pt_state=pt.matching_preset(slabs, women, feb, preferred=pt_state))
    return cfg


def professional_tax_for(monthly_gross, payroll_cfg=None, month=None, woman=False):
    """Monthly Professional Tax for a month's gross pay, by the company's
    slabs (defaults: 0 up to Rs.15,000, Rs.150 up to Rs.20,000, Rs.200
    above). month (1-12): February's top-slab amount where the state takes
    more in February. woman: use the women's slabs where the state has them."""
    pc = dict(PAYROLL_CONFIG_DEFAULTS)
    pc.update(payroll_cfg or {})
    slabs = pc.get("pt_slabs")
    if not slabs:
        if "pt_mid_amount" not in (payroll_cfg or {}):
            pc["pt_mid_amount"] = min(pc["pt_mid_amount"], float(pc["professional_tax"]))
        slabs = pt.legacy_slabs(pc["pt_exempt_upto"], pc["pt_mid_upto"], pc["pt_mid_amount"],
                                pc["professional_tax"])
    if woman and pc.get("pt_slabs_women"):
        slabs = pc["pt_slabs_women"]
    return pt.pt_for_slabs(monthly_gross, slabs, pc.get("pt_feb_amount"), month)


def apply_statutory_deductions(entry, payroll_cfg=None, standard_days=26):
    """The one net-pay calculation (owner decision NV-19, 2026-10-14; QA BUG-05).

    Earnings are what the month's attendance earns under the company's late
    and half-day rules (compute_salary_entry's full_earn + late_earn +
    half_earn) plus incentives -- the amount disbursed until now. The PF, PT
    and TDS from Payroll settings are deducted from that, computed as the
    payslip always did: PF on min(Basic, cap) with Basic = monthly CTC x
    basic % (none when the company has PF switched off), PT by slab on the month's gross earnings (professional_tax_for),
    TDS = annual CTC x rate / 12. If they
    would exceed the earnings they are scaled down together, so net pay is
    never negative. The disbursement, the payslip and every screen use the
    resulting `net`, so a payslip shows exactly what is paid.

    standard_days: the "days in a standard month" used only to back out an
    assumed monthly_ctc when an employee has just a salary_per_day on file
    (no monthly_ctc). This module is pure (no DB access -- see its own
    docstring), so it can't read the company's actual Settings -> Working
    Days configuration itself; real callers (blueprints/payroll.py) pass
    utils.attendance_utils.standard_working_days_per_month() explicitly.
    Defaults to 26 (the old hardcoded assumption, a 6-day week) so callers
    that don't pass it -- including this module's own unit tests -- are
    unaffected.

    Adds to `entry` (and returns it): monthly_ctc, basic_pct, basic,
    attendance_earned, earned, pf, pf_employer, pt, tds, statutory,
    attendance_ded (pay lost to absences, late and half days, early logouts),
    deduction (attendance_ded + statutory) and net."""
    pc = dict(PAYROLL_CONFIG_DEFAULTS)
    pc.update(payroll_cfg or {})
    spd = float(entry.get("spd") or 0)
    monthly_ctc = float(entry.get("monthly_ctc") or 0)
    if monthly_ctc <= 0:
        monthly_ctc = round(spd * standard_days, 2)
    basic_pct = float(entry["basic_pct"]) if entry.get("basic_pct") is not None else 50.0
    basic = round(monthly_ctc * basic_pct / 100, 2)

    attendance_earned = round(float(entry.get("full_earn") or 0) + float(entry.get("late_earn") or 0)
                              + float(entry.get("half_earn") or 0) - float(entry.get("early_ded") or 0), 2)
    # Approved overtime pay (utils/overtime.py) counts like an incentive.
    earned = round(attendance_earned + float(entry.get("incentive") or 0) + float(entry.get("overtime") or 0), 2)

    pf_base = min(basic, float(pc["pf_basic_cap"])) if pc.get("pf_enabled", True) else 0.0
    pf = round(pf_base * float(pc["pf_employee_pct"]) / 100, 2)
    pf_employer = round(pf_base * float(pc["pf_employer_pct"]) / 100, 2)
    # entry["pay_month"] (February rates) and entry["pt_women_slab"] (a
    # woman, where the state's slabs differ) come from the payroll query.
    ptax = professional_tax_for(earned, payroll_cfg, month=entry.get("pay_month"),
                                woman=bool(entry.get("pt_women_slab")))
    tds = round(monthly_ctc * 12 * float(pc["tds_annual_pct"]) / 100 / 12, 2)
    statutory = pf + ptax + tds
    if statutory > earned:
        ratio = earned / statutory if statutory > 0 else 0
        pf, ptax, tds = (round(v * ratio, 2) for v in (pf, ptax, tds))
    statutory = round(pf + ptax + tds, 2)
    net = max(0.0, round(earned - statutory, 2))

    gross = float(entry.get("gross") if entry.get("gross") is not None else attendance_earned)
    attendance_ded = round(max(0.0, gross - attendance_earned), 2)
    entry.update({
        "monthly_ctc": monthly_ctc, "basic_pct": basic_pct, "basic": basic,
        "attendance_earned": attendance_earned, "earned": earned,
        "pf": pf, "pf_employer": pf_employer, "pt": ptax, "tds": tds, "statutory": statutory,
        "attendance_ded": attendance_ded, "deduction": round(attendance_ded + statutory, 2),
        "net": net,
    })
    return entry


def build_salary_slip_html(emp_name, emp_id, emp_email, month_name, year, month, salary_data,
                           company_name="", emp_designation="", emp_dept="",
                           pan="", uan="", bank_account="", bank_name="",
                           payroll_cfg=None, standard_days=26, style_nonce="", generated_on=None,
                           company=None, employee=None, payment=None, app_root=None, download_url=None):
    """The payslip page, in utils/payslip.py's layout (2026-12-02) -- the
    same document the PDF prints. Keeps its old arguments for its callers;
    company / employee / payment / app_root add the company's branding,
    the employee's other details and the payment status.

    Every figure comes from the one net-pay calculation (QA BUG-05):
    callers pass an entry from compute_salary_data_for_month(), which has
    already applied it; a bare dict (unit tests) gets it applied here.

    generated_on: the "Generated on" date. Default: today by the company's
    own clock (company_today() reads the cached company settings and falls
    back to IST), never the server's UTC date, which is yesterday until
    05:30 IST. style_nonce: the response's CSP nonce, for a page."""
    from utils import payslip
    if generated_on is None:
        from utils.helpers import company_today  # lazy: see the import note at the top
        generated_on = company_today()
    company = dict(company or {})
    company.setdefault("company_name", company_name)
    employee = dict(employee or {})
    for key, value in (("name", emp_name), ("employee_id", emp_id), ("email", emp_email),
                       ("designation", emp_designation), ("department", emp_dept), ("pan", pan), ("uan", uan),
                       ("bank_account", bank_account), ("bank_name", bank_name)):
        employee.setdefault(key, value)
    model = payslip.build_model(salary_data, employee, company, year, month, payroll_cfg=payroll_cfg,
                                payment=payment, app_root=app_root, generated_on=generated_on,
                                standard_days=standard_days)
    return payslip.render_html(model, style_nonce=style_nonce, download_url=download_url)


def late_login_deduction(daily_salary, deduction_rate, days=1):
    """Pay deducted for `days` late logins: daily salary x the Settings
    percentage (deduction_rate is that percentage as a fraction: 0.10 for
    10%). With 10% and a Rs. 1,000 day this is Rs. 100 -- the employee keeps
    Rs. 900. The one place the late-login deduction is worked out:
    compute_salary_entry() uses it, and the salary report, payslip, employee
    portal and the app show its result."""
    return round(float(days) * float(daily_salary) * float(deduction_rate), 2)


def pct_label(rate):
    """A rate (0.1) as the percentage Settings shows ("10"; "12.5")."""
    return f"{round(float(rate) * 100, 2):g}"


def compute_salary_entry(emp_id, name, spd, att_map, billable_past,
                         holidays_set=None, leave_dates=None, shift=None, early_rule=None):
    """One employee's month by the company's payroll rules.

    Early logout (utils/config.py's early_logout_rule, on unless switched
    off): a day checked out before the shift end -- past the grace minutes --
    is paid by how it began (an on-time login as a full day, a late login
    less the late %, a half-day login less the half-day %) less the whole
    hours missed at the end at the hourly rate (day's pay / shift hours).
    It replaces the minutes-worked Full / Half Day for that day; a day under
    the Half Day minimum stays Absent. shift: the employee's (start, end);
    None = the company's default shift."""
    if holidays_set is None:
        holidays_set = set()
    if leave_dates is None:
        leave_dates = set()

    rules = cfg.salary_rules()
    if early_rule is None:
        early_rule = cfg.early_logout_rule()
    if not shift or shift[0] is None or shift[1] is None:
        default_shift = cfg.shift_rules()
        shift = (default_shift.start, default_shift.end)
    emp_att = att_map.get(emp_id, {})
    full_days = half_days = late_days = absent_days = 0
    holiday_days = leave_days_count = 0
    spd_f = float(spd)
    hours_in_shift = shift_hours(*shift)
    hourly = spd_f / hours_in_shift if hours_in_shift > 0 else 0.0
    early_days = early_hours = 0
    early_ded = 0.0

    for d in billable_past:
        if d in holidays_set:
            if rules.holiday_pay == 'paid':
                full_days += 1
            else:
                absent_days += 1   # unpaid holiday = counts as absent deduction
            holiday_days += 1
        elif d in leave_dates:
            if rules.leave_pay == 'absent':
                absent_days += 1   # count approved leave as absent
            else:
                leave_days_count += 1  # exclude from working days, no pay/no deduction
        else:
            row = emp_att.get(d)
            if row:
                _, _, login_t, logout_t, status, _logout_status, att_type = row
                final = att_type if att_type else infer_type_legacy(status, login_t, logout_t)
                hrs = 0
                if (early_rule.enabled and final not in ("Absent", "Present")
                        and (early_rule.since is None or d >= early_rule.since)):
                    hrs = early_logout_hours(logout_t, shift[0], shift[1], early_rule.grace_minutes)
                if hrs:
                    # Paid by how the day began, less the hours missed at the end.
                    if status == "Late Login":
                        late_days += 1
                        day_pay = spd_f - late_login_deduction(spd_f, rules.late_deduction_rate)
                    elif status == "Half Day Login":
                        half_days += 1
                        day_pay = spd_f * (1 - rules.half_day_rate)
                    else:
                        full_days += 1
                        day_pay = spd_f
                    early_days += 1
                    early_hours += hrs
                    early_ded += min(round(hrs * hourly, 2), max(0.0, day_pay))
                elif final == "Full Day":
                    full_days += 1
                elif final == "Late - Full Day":
                    late_days += 1
                elif final in ("Half Day", "Present"):
                    half_days += 1
                else:
                    absent_days += 1
            else:
                absent_days += 1

    effective_billable = len(billable_past) - leave_days_count

    full_earn = round(full_days * spd_f, 2)
    # The deduction is worked out once and the pay is what remains, so the
    # two always add up to the late days' full pay, to the paisa.
    late_ded = late_login_deduction(spd_f, rules.late_deduction_rate, late_days)
    late_earn = round(late_days * spd_f - late_ded, 2)
    half_earn = round(half_days * spd_f * (1 - rules.half_day_rate), 2)
    early_ded = round(early_ded, 2)
    net = round(full_earn + late_earn + half_earn - early_ded, 2)
    gross = round(spd_f * effective_billable, 2)
    deduction = round(gross - net, 2)

    return {
        "emp_id": emp_id,
        "name": name,
        "spd": round(spd_f, 2),
        "billable": effective_billable,
        "holiday_days": holiday_days,
        "leave_days": leave_days_count,
        "full_days": full_days,
        "half_days": half_days,
        "late_days": late_days,
        "absent": absent_days,
        "full_earn": full_earn,
        "late_earn": late_earn,
        "half_earn": half_earn,
        "gross": gross,
        "absent_ded": round(absent_days * spd_f, 2),
        "half_ded": round(half_days * spd_f * rules.half_day_rate, 2),
        "late_ded": late_ded,
        "late_pct": pct_label(rules.late_deduction_rate),
        "half_pct": pct_label(rules.half_day_rate),
        # Early logouts (see the docstring): days, whole hours, pay taken off.
        "early_days": early_days,
        "early_hours": early_hours,
        "early_ded": early_ded,
        "hourly_rate": round(hourly, 2),
        "deduction": deduction,
        "net": net,
    }
