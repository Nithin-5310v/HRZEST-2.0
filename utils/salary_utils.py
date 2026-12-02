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
import html as _html
import utils.config as cfg
import utils.professional_tax as pt
from utils.attendance_utils import infer_type_legacy
from utils.dlp import mask_tail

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
    attendance_ded (pay lost to absences, late and half days),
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
                              + float(entry.get("half_earn") or 0), 2)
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
                           payroll_cfg=None, standard_days=26, style_nonce="", generated_on=None):
    # generated_on: the "Generated on" date. Default: today by the company's
    # own clock (company_today() reads the cached company settings and falls
    # back to IST), never the server's UTC date, which is yesterday until 05:30 IST.
    if generated_on is None:
        from utils.helpers import company_today  # lazy: see the import note at the top
        generated_on = company_today()
    # style_nonce: the response's CSP nonce, passed only when this HTML is
    # served as a page (payroll.py's payslip view). Emailed payslips get
    # none -- a nonce means nothing in an email and differs per request.
    style_attr = f' nonce="{style_nonce}"' if style_nonce else ""
    # Every figure comes from the one net-pay calculation (QA BUG-05):
    # callers pass an entry from compute_salary_data_for_month(), which has
    # already applied it; a bare dict (unit tests) gets it applied here.
    e = (salary_data if "statutory" in salary_data
         else apply_statutory_deductions(dict(salary_data), payroll_cfg, standard_days))
    pc = dict(PAYROLL_CONFIG_DEFAULTS)
    pc.update(payroll_cfg or {})
    pf_pct = float(pc["pf_employee_pct"])
    pf_er_pct = float(pc["pf_employer_pct"])
    tds_ann_pct = float(pc["tds_annual_pct"])

    spd = float(e.get("spd") or 0)
    monthly_ctc = float(e["monthly_ctc"])
    basic = float(e["basic"])
    full_d = int(e.get("full_days", 0))
    late_d = int(e.get("late_days", 0))
    half_d = int(e.get("half_days", 0))
    absent_d = int(e.get("absent", 0) or 0)
    paid_days_display = full_d + late_d + half_d
    billable = e.get("billable", paid_days_display + absent_d)
    full_earn = float(e.get("full_earn") or 0)
    late_earn = float(e.get("late_earn") or 0)
    half_earn = float(e.get("half_earn") or 0)
    earned = float(e["earned"])
    pf_ded, pf_er_ded, pt_monthly, tds_ded = float(e["pf"]), float(e["pf_employer"]), float(e["pt"]), float(e["tds"])
    # A company with PF switched off shows no PF lines at all.
    pf_row = pf_employer_box = ""
    if pc.get("pf_enabled", True):
        pf_row = (f'<tr><td>PF -- Employee Contribution ({pf_pct:.0f}% of Basic)</td>'
                  f'<td class="red">Rs. {pf_ded:,.2f}</td></tr>')
        pf_employer_box = (
            '<div style="margin-top:10px;background:#f0fdf4;border:1px solid #bbf7d0;border-radius:8px;'
            'padding:10px 12px;font-size:12px;color:#15803d;">'
            f'<b>PF -- Employer Contribution ({pf_er_pct:.0f}%)</b>: Rs. {pf_er_ded:,.2f}'
            '<div style="color:#64748b;margin-top:2px;font-size:11px;">'
            "Company's share -- not deducted from your pay</div></div>")
    total_ded = float(e["statutory"])
    attendance_ded = float(e["attendance_ded"])
    net_pay = float(e["net"])

    emp_row_extra = ""
    if emp_designation:
        emp_row_extra += f"<tr><td>Designation</td><td>{_html.escape(str(emp_designation))}</td></tr>"
    if emp_dept:
        emp_row_extra += f"<tr><td>Department</td><td>{_html.escape(str(emp_dept))}</td></tr>"
    if pan:
        emp_row_extra += f"<tr><td>PAN</td><td>{_html.escape(str(pan))}</td></tr>"
    if uan:
        emp_row_extra += f"<tr><td>UAN</td><td>{_html.escape(str(uan))}</td></tr>"
    if bank_account:
        masked = mask_tail(bank_account)
        emp_row_extra += f"<tr><td>Bank A/C</td><td>{_html.escape(masked)}</td></tr>"
    if bank_name:
        emp_row_extra += f"<tr><td>Bank</td><td>{_html.escape(str(bank_name))}</td></tr>"

    incentive_row = ""
    if e.get("incentive", 0) > 0:
        incentive_row = f'<tr><td>Incentive / Bonus</td><td class="green">+ Rs. {e["incentive"]:.2f}</td></tr>'
    if float(e.get("overtime") or 0) > 0:
        ot_h, ot_m = divmod(int(e.get("ot_minutes") or 0), 60)
        incentive_row += (f'<tr><td>Overtime ({ot_h}h {ot_m}m approved)</td>'
                          f'<td class="green">+ Rs. {float(e["overtime"]):,.2f}</td></tr>')

    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="UTF-8">
<style{style_attr}>
  *{{box-sizing:border-box;margin:0;padding:0}}
  body{{font-family:"Segoe UI",Arial,sans-serif;background:#f0f4ff;color:#1e293b}}
  .wrap{{max-width:800px;margin:20px auto;background:#fff;border-radius:16px;overflow:hidden;box-shadow:0 8px 40px rgba(0,0,0,.12)}}
  .hdr{{background:linear-gradient(135deg,#0f2460,#1e3a8a);padding:28px 32px;color:#fff;display:flex;justify-content:space-between;align-items:center}}
  .hdr-left h1{{font-size:20px;font-weight:800;margin-bottom:4px}}
  .hdr-left p{{font-size:13px;opacity:.75}}
  .hdr-right{{text-align:right}}
  .hdr-right .slip-num{{font-size:12px;opacity:.7;margin-bottom:4px}}
  .hdr-right .month{{font-size:18px;font-weight:700}}
  .emp-bar{{background:#dbeafe;padding:16px 32px;display:grid;grid-template-columns:1fr 1fr;gap:4px 40px;font-size:13px}}
  .emp-bar td:first-child{{font-weight:700;color:#1e3a8a;white-space:nowrap}}
  .emp-bar td{{padding:3px 6px;color:#1e293b}}
  .att-strip{{display:grid;grid-template-columns:repeat(6,1fr);gap:0;border-bottom:1px solid #e2e8f0}}
  .att-cell{{text-align:center;padding:14px 8px;border-right:1px solid #e2e8f0}}
  .att-cell:last-child{{border-right:none}}
  .att-cell .num{{font-size:22px;font-weight:800}}
  .att-cell .lbl{{font-size:10px;color:#64748b;margin-top:2px;text-transform:uppercase;letter-spacing:.3px}}
  .body{{padding:24px 32px}}
  .two-col{{display:grid;grid-template-columns:1fr 1fr;gap:24px;margin-bottom:16px}}
  .sec-title{{font-size:12px;font-weight:800;color:#1e3a8a;text-transform:uppercase;letter-spacing:.5px;
    padding-bottom:7px;border-bottom:2px solid #dbeafe;margin-bottom:10px}}
  table.pay-tbl{{width:100%;border-collapse:collapse;font-size:13px}}
  table.pay-tbl td{{padding:7px 10px;border-bottom:1px solid #f1f5f9;vertical-align:top}}
  table.pay-tbl td:last-child{{text-align:right;font-weight:600;white-space:nowrap}}
  table.pay-tbl tr.tot td{{background:#f8fafc;font-weight:800;border-top:2px solid #dbeafe;border-bottom:2px solid #dbeafe;font-size:14px}}
  .net-box{{background:linear-gradient(135deg,#0f2460,#1e3a8a);color:#fff;border-radius:12px;padding:18px 24px;
    display:flex;justify-content:space-between;align-items:center;margin-top:16px}}
  .net-box .lbl{{font-size:13px;opacity:.8}}
  .net-box .amt{{font-size:28px;font-weight:900}}
  .footer{{background:#f8fafc;padding:14px 32px;text-align:center;font-size:11px;color:#94a3b8;border-top:1px solid #e2e8f0;
    display:flex;justify-content:space-between;align-items:center}}
  .print-btn{{display:flex;gap:10px;margin:18px 32px 4px;justify-content:flex-end}}
  .btn{{padding:9px 20px;border:none;border-radius:9px;font-size:13px;font-weight:700;cursor:pointer}}
  .btn-print{{background:#0f2460;color:#fff}}
  .btn-back{{background:#f1f5f9;color:#64748b}}
  .green{{color:#16a34a}} .red{{color:#ef4444}} .yellow{{color:#f59e0b}}
  @media print{{
    body{{background:#fff}}
    .wrap{{box-shadow:none;margin:0;border-radius:0}}
    .print-btn{{display:none}}
    .btn{{display:none}}
  }}
</style>
</head>
<body>
<div class="wrap">
  <div class="print-btn">
    <button type="button" class="btn btn-back" data-on-click="history.back()">&#8592; Back</button>
    <button type="button" class="btn btn-print" data-on-click="print()">&#128438; Download / Print PDF</button>
  </div>

  <div class="hdr">
    <div class="hdr-left">
      <h1>{_html.escape(str(company_name)) if company_name else "Payslip"}</h1>
      <p>Salary Slip -- {month_name}</p>
    </div>
    <div class="hdr-right">
      <div class="slip-num">Slip ID: {_html.escape(str(emp_id))}-{year}{month:02d}</div>
      <div class="month">{month_name}</div>
    </div>
  </div>

  <div class="emp-bar">
    <table>
      <tr><td>Employee Name</td><td>{_html.escape(str(emp_name))}</td></tr>
      <tr><td>Employee ID</td><td>{_html.escape(str(emp_id))}</td></tr>
      <tr><td>Email</td><td>{_html.escape(str(emp_email)) if emp_email else 'N/A'}</td></tr>
      {emp_row_extra}
    </table>
    <table>
      <tr><td>Pay Period</td><td>{month_name}</td></tr>
      <tr><td>Working Days</td><td>{billable}</td></tr>
      <tr><td>Days Present</td><td>{paid_days_display}</td></tr>
      <tr><td>Absent Days</td><td>{absent_d}</td></tr>
      <tr><td>Monthly CTC</td><td>Rs. {monthly_ctc:,.2f}</td></tr>
      <tr><td>Basic (PF base)</td><td>Rs. {basic:,.2f}</td></tr>
    </table>
  </div>

  <div class="att-strip">
    <div class="att-cell"><div class="num green">{full_d}</div><div class="lbl">Full Days</div></div>
    <div class="att-cell"><div class="num yellow">{late_d}</div><div class="lbl">Late Days</div></div>
    <div class="att-cell"><div class="num yellow">{half_d}</div><div class="lbl">Half Days</div></div>
    <div class="att-cell"><div class="num red">{absent_d}</div><div class="lbl">Absent</div></div>
    <div class="att-cell"><div class="num" style="color:#3b82f6">{e.get('holiday_days', 0)}</div><div class="lbl">Holidays</div></div>
    <div class="att-cell"><div class="num" style="color:#9333ea">{e.get('leave_days', 0)}</div><div class="lbl">Leave (Paid)</div></div>
  </div>

  <div class="body">
    <div class="two-col">
      <div>
        <div class="sec-title">Earnings</div>
        <table class="pay-tbl">
          <tr><td>Full Days ({full_d} × Rs.{spd:,.2f})</td><td>Rs. {full_earn:,.2f}</td></tr>
          <tr><td>Late Days ({late_d}, after late deduction)</td><td>Rs. {late_earn:,.2f}</td></tr>
          <tr><td>Half Days ({half_d}, after half-day deduction)</td><td>Rs. {half_earn:,.2f}</td></tr>
          {incentive_row}
          <tr class="tot"><td>Gross Earned</td><td>Rs. {earned:,.2f}</td></tr>
        </table>
        {pf_employer_box}
      </div>
      <div>
        <div class="sec-title">Deductions</div>
        <table class="pay-tbl">
          {pf_row}
          <tr><td>Professional Tax</td><td class="red">Rs. {pt_monthly:,.2f}</td></tr>
          {"<tr><td>TDS -- Income Tax (annual " + f"{tds_ann_pct:.1f}%" + ")</td><td class='red'>Rs. " + f"{tds_ded:,.2f}</td></tr>" if tds_ded > 0 else ""}
          <tr class="tot"><td>Total Deductions</td><td>Rs. {total_ded:,.2f}</td></tr>
        </table>
        <div style="margin-top:10px;background:#fff7ed;border:1px solid #fed7aa;border-radius:8px;padding:10px 12px;font-size:12px;color:#92400e;">
          <b>Pay lost to absences, late and half days</b>: Rs. {attendance_ded:,.2f}
          <div style="color:#64748b;margin-top:2px;font-size:11px;">Already reflected in the earnings</div>
        </div>
      </div>
    </div>

    <div class="net-box">
      <div>
        <div class="lbl">Net Take-Home Pay</div>
        <div style="font-size:11px;opacity:.65;margin-top:4px;">
          Rs.{earned:,.2f} earned − PF Rs.{pf_ded:,.2f} − PT Rs.{pt_monthly:,.2f}{f" − TDS Rs.{tds_ded:,.2f}" if tds_ded > 0 else ""}
        </div>
      </div>
      <div class="amt">Rs. {net_pay:,.2f}</div>
    </div>
  </div>

  <div class="footer">
    <span>This is a system-generated payslip. Contact HR for any discrepancies.</span>
    <span>Generated on {generated_on.strftime('%d %B %Y')}</span>
  </div>
</div>
</body>
</html>"""


def compute_salary_entry(emp_id, name, spd, att_map, billable_past,
                         holidays_set=None, leave_dates=None):
    if holidays_set is None:
        holidays_set = set()
    if leave_dates is None:
        leave_dates = set()

    rules = cfg.salary_rules()
    emp_att = att_map.get(emp_id, {})
    full_days = half_days = late_days = absent_days = 0
    holiday_days = leave_days_count = 0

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
                if final == "Full Day":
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

    spd_f = float(spd)
    full_earn = round(full_days * spd_f, 2)
    late_earn = round(late_days * spd_f * (1 - rules.late_deduction_rate), 2)
    half_earn = round(half_days * spd_f * (1 - rules.half_day_rate), 2)
    net = round(full_earn + late_earn + half_earn, 2)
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
        "late_ded": round(late_days * spd_f * rules.late_deduction_rate, 2),
        "deduction": deduction,
        "net": net,
    }
