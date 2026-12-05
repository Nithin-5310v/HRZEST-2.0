# -*- coding: utf-8 -*-
"""Payslips: one document, as a page and as a PDF (owner's request, 2026-12-02).

build_model() gathers everything a payslip shows from the month's salary
entry -- the one net-pay calculation (utils/salary_utils, QA BUG-05), which
this module never changes -- and the company's and employee's details:

  - the company's own logo, name, address and contacts (Organization page),
    so every company's payslips carry its branding;
  - the employee's details, the pay period and the month's attendance;
  - earnings: the monthly CTC split the way Payroll Settings shows it --
    Basic (basic %), HRA 20%, Conveyance Rs.1,600, Special allowance (the
    rest) -- each earned in the ratio the month's attendance earned, plus
    incentives and approved overtime. They add up to the gross pay;
  - deductions: PF (when the company has it), Professional Tax, TDS;
  - the net pay, in figures and in words, and the payment status from the
    salary disbursement (paid, processing, or not paid yet).

render_html() draws it as a page (the payslip view and the preview before
sending); render_pdf() as a real A4 PDF with reportlab (already used for
tax invoices) -- for downloads and the email attachment. payment_email()
is the message that goes with the PDF.

Every value from the database is escaped before it reaches HTML or a PDF
paragraph. Pure functions apart from reading the logo file.
"""
import datetime
import html as _html
import io
import os
import re

from utils.salary_utils import PAYROLL_CONFIG_DEFAULTS, apply_statutory_deductions

HRA_PCT = 20
CONVEYANCE = 1600.0
_LOGO_DIR = os.path.join("static", "company_logos")
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9]+")


# ── numbers ─────────────────────────────────────────────────────────────────

def inr(value):
    """12345678.5 -> '1,23,45,678.50' (Indian grouping)."""
    value = round(float(value or 0), 2)
    sign = "-" if value < 0 else ""
    whole, frac = f"{abs(value):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        head = ",".join(re.findall(r"\d{1,2}", head[::-1]))[::-1]
        whole = f"{head},{tail}"
    return f"{sign}{whole}.{frac}"


def in_words(value):
    """Rupees in words: 'Twenty Five Thousand Rupees Only'."""
    from utils.tax_invoice import amount_in_words
    return amount_in_words(int(round(float(value or 0) * 100)))


# ── the model ───────────────────────────────────────────────────────────────

def logo_file(logo_url, app_root):
    """The company logo's file on this server, or None. Only a file inside
    static/company_logos is read (the Organization page saves logos there);
    anything else -- a missing file, another folder, a URL -- gives None,
    and the payslip shows the company's initials instead."""
    if not logo_url or not app_root:
        return None
    rel = str(logo_url).split("?", 1)[0].lstrip("/")
    if not rel.startswith("static/company_logos/"):
        return None
    root = os.path.realpath(os.path.join(app_root, _LOGO_DIR))
    path = os.path.realpath(os.path.join(app_root, *rel.split("/")))
    if os.path.commonpath([root, path]) != root or not os.path.isfile(path):
        return None
    return path


def _company_today():
    """Today by the company's own clock (not the server's)."""
    from utils.helpers import company_today
    return company_today()


def _initials(name):
    words = [w for w in re.split(r"\s+", name or "") if w[:1].isalnum()]
    return ("".join(w[0] for w in words[:2]) or "HR").upper()


def _structure(e):
    """The month's attendance earnings split as the CTC is (see the module
    docstring); the rows always add up to those earnings."""
    earned = round(float(e.get("attendance_earned") or 0), 2)
    ctc = float(e.get("monthly_ctc") or 0)
    if ctc <= 0 or earned <= 0:
        return [("Salary for days worked", earned)] if earned else []
    basic = ctc * float(e.get("basic_pct") or 50) / 100
    hra = ctc * HRA_PCT / 100
    conveyance = min(CONVEYANCE, max(0.0, ctc - basic - hra))
    special = max(0.0, ctc - basic - hra - conveyance)
    ratio = earned / ctc
    rows = [["Basic Salary", basic * ratio], ["House Rent Allowance (HRA)", hra * ratio],
            ["Conveyance Allowance", conveyance * ratio], ["Special Allowance", special * ratio]]
    rows = [[label, round(amount, 2)] for label, amount in rows if amount > 0.004]
    drift = round(earned - sum(a for _l, a in rows), 2)
    rows[-1][1] = round(rows[-1][1] + drift, 2)
    return [tuple(r) for r in rows]


def _mask_account(number):
    digits = re.sub(r"\D", "", str(number or ""))
    return f"XXXX{digits[-4:]}" if len(digits) >= 4 else ""


def build_model(entry, employee, company, year, month, payroll_cfg=None, payment=None, app_root=None,
                generated_on=None, standard_days=26):
    """Everything a payslip shows (see the module docstring).

    entry: compute_salary_data_for_month()'s entry for the employee (a bare
    dict gets the statutory deductions applied, as before).
    employee: name, employee_id, email, designation, department, joined,
    pan, uan, bank_account, bank_name. company: get_company_settings().
    payment: {'status', 'date', 'mode', 'reference'} or None."""
    e = entry if "statutory" in entry else apply_statutory_deductions(dict(entry), payroll_cfg, standard_days)
    pc = dict(PAYROLL_CONFIG_DEFAULTS)
    pc.update(payroll_cfg or {})
    company = company or {}
    employee = employee or {}
    first = datetime.date(year, month, 1)
    last = (first.replace(day=28) + datetime.timedelta(days=4)).replace(day=1) - datetime.timedelta(days=1)

    earnings = _structure(e)
    if float(e.get("incentive") or 0) > 0:
        earnings.append(("Incentive / Bonus", round(float(e["incentive"]), 2)))
    if float(e.get("overtime") or 0) > 0:
        ot_h, ot_m = divmod(int(e.get("ot_minutes") or 0), 60)
        earnings.append((f"Overtime ({ot_h}h {ot_m}m approved)", round(float(e["overtime"]), 2)))

    deductions = []
    if pc.get("pf_enabled", True):
        deductions.append((f"Provident Fund ({float(pc['pf_employee_pct']):g}%)", round(float(e.get("pf") or 0), 2)))
    deductions.append(("Professional Tax", round(float(e.get("pt") or 0), 2)))
    if float(e.get("tds") or 0) > 0:
        deductions.append((f"Income Tax (TDS, {float(pc['tds_annual_pct']):g}% a year)", round(float(e["tds"]), 2)))

    paid_days = int(e.get("full_days") or 0) + int(e.get("late_days") or 0) + int(e.get("half_days") or 0)
    address = [company.get("address") or "",
               ", ".join(x for x in (company.get("city"), company.get("state"), company.get("postal_code")) if x),
               company.get("country") or ""]
    contacts = [x for x in (company.get("contact_phone"), company.get("contact_email"), company.get("website")) if x]
    name = company.get("company_name") or "Your Company"
    payment = dict(payment or {})
    payment.setdefault("status", "Not paid yet")
    return {
        "company": {
            "name": name, "tagline": company.get("company_tagline") or "",
            "address": [line for line in address if line.strip()], "contacts": contacts,
            "logo_path": logo_file(company.get("logo_url"), app_root), "logo_url": company.get("logo_url") or "",
            "initials": _initials(name),
        },
        "employee": {
            "name": employee.get("name") or "", "id": employee.get("employee_id") or "",
            "designation": employee.get("designation") or "", "department": employee.get("department") or "",
            "joined": employee.get("joined").strftime("%d %b %Y") if hasattr(employee.get("joined"), "strftime")
            else (employee.get("joined") or ""),
            "email": employee.get("email") or "", "pan": employee.get("pan") or "", "uan": employee.get("uan") or "",
            "bank_account": _mask_account(employee.get("bank_account")), "bank_name": employee.get("bank_name") or "",
            "monthly_ctc": round(float(e.get("monthly_ctc") or 0), 2),
        },
        "period": {
            "label": first.strftime("%B %Y"), "month": first.strftime("%B"), "year": year,
            "from": first.strftime("%d %b %Y"), "to": last.strftime("%d %b %Y"),
            "range": f"{first.day:02d}–{last.strftime('%d %b %Y')}",
            "paid_days": paid_days, "working_days": int(e.get("billable") or 0),
            "full_days": int(e.get("full_days") or 0), "late_days": int(e.get("late_days") or 0),
            "half_days": int(e.get("half_days") or 0), "absent": int(e.get("absent") or 0),
            "leave_days": int(e.get("leave_days") or 0), "holidays": int(e.get("holiday_days") or 0),
        },
        "earnings": earnings, "deductions": deductions,
        "gross": round(float(e.get("earned") or 0), 2),
        "total_deductions": round(float(e.get("statutory") or 0), 2),
        "net": round(float(e.get("net") or 0), 2),
        "net_words": in_words(e.get("net") or 0),
        "employer_pf": round(float(e.get("pf_employer") or 0), 2) if pc.get("pf_enabled", True) else None,
        "pay_lost": round(float(e.get("attendance_ded") or 0), 2),
        "late_note": _late_note(e),
        "payment": {"status": payment.get("status") or "Not paid yet", "date": payment.get("date") or "",
                    "mode": payment.get("mode") or "", "reference": payment.get("reference") or ""},
        "generated_on": (generated_on or _company_today()).strftime("%d %B %Y"),
    }


def _late_note(e):
    """", including 2 late logins at 10% of the day's pay: ₹200.00" -- the
    late-login part of the pay lost, as payroll worked it out (late_ded) --
    and ", and 3 h of early logouts at ₹100.00 an hour: ₹300.00" (early_ded)."""
    days, ded = int(e.get("late_days") or 0), float(e.get("late_ded") or 0)
    note = ""
    if days and ded:
        logins = "late login" if days == 1 else "late logins"
        note = f", including {days} {logins} at {e.get('late_pct') or ''}% of the day's pay: ₹{inr(ded)}"
    early, hours = float(e.get("early_ded") or 0), int(e.get("early_hours") or 0)
    if early and hours:
        joiner = ", and" if note else ", including"
        note += (f"{joiner} {hours} h of early logouts at ₹{inr(e.get('hourly_rate') or 0)} an hour: "
                 f"₹{inr(early)}")
    return note


def filename(model):
    """HRZest_Payslip_Nithin_Kumar_November_2026.pdf"""
    person = _SAFE_NAME_RE.sub("_", model["employee"]["name"]).strip("_") or \
        _SAFE_NAME_RE.sub("_", model["employee"]["id"]).strip("_") or "Employee"
    return f"HRZest_Payslip_{person}_{model['period']['month']}_{model['period']['year']}.pdf"


# ── as a page ───────────────────────────────────────────────────────────────

_CSS = """
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:'Segoe UI',Arial,sans-serif;background:#eef2f7;color:#0f172a;padding:24px 12px}
.slip{max-width:820px;margin:0 auto;background:#fff;border:1px solid #dbe3ee;border-radius:14px;overflow:hidden}
.bar{display:flex;justify-content:flex-end;gap:10px;max-width:820px;margin:0 auto 12px}
.btn{display:inline-flex;align-items:center;gap:6px;padding:9px 16px;border-radius:9px;font-size:14px;
font-weight:700;text-decoration:none;cursor:pointer;border:1.5px solid #1e3a8a}
.btn-pdf{background:#1e3a8a;color:#fff}.btn-print{background:#fff;color:#1e3a8a}
.head{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;padding:24px 28px;border-bottom:3px solid #1e3a8a}
.brand{display:flex;gap:14px;align-items:center}
.logo{width:64px;height:64px;object-fit:contain;border-radius:10px;border:1px solid #e2e8f0;background:#fff}
.initials{width:64px;height:64px;border-radius:12px;background:#1e3a8a;color:#fff;font-size:24px;font-weight:800;display:flex;align-items:center;justify-content:center}
.co-name{font-size:20px;font-weight:800;color:#0f172a}
.co-sub{font-size:12px;color:#64748b;line-height:1.5;margin-top:2px}
.title{text-align:right}
.title h1{font-size:13px;letter-spacing:3px;color:#1e3a8a;font-weight:800}
.title .period{font-size:18px;font-weight:800;margin-top:4px}
.title .gen{font-size:12px;color:#64748b;margin-top:2px}
.sec{padding:18px 28px}
.sec h2{font-size:11px;letter-spacing:1.5px;text-transform:uppercase;color:#64748b;font-weight:800;margin-bottom:10px}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:10px 18px}
.grid div span,.pay div span{display:block;font-size:11px;color:#64748b;text-transform:uppercase;letter-spacing:.5px}
.grid div b,.pay div b{font-size:14px;color:#0f172a}
.days{display:flex;flex-wrap:wrap;gap:8px}
.day{background:#f1f5f9;border-radius:8px;padding:6px 12px;font-size:13px}
.day b{color:#1e3a8a}
.money{display:grid;grid-template-columns:1fr 1fr;gap:18px;align-items:start}
table{width:100%;border-collapse:collapse;font-size:14px}
th{text-align:left;font-size:11px;text-transform:uppercase;letter-spacing:.6px;color:#fff;background:#1e3a8a;padding:8px 10px}
th.num,td.num{text-align:right}
td{padding:8px 10px;border-bottom:1px solid #eef2f7}
tr.total td{font-weight:800;background:#f8fafc;border-top:2px solid #cbd5e1}
.net{display:flex;justify-content:space-between;align-items:center;gap:16px;background:#1e3a8a;color:#fff;border-radius:12px;padding:16px 20px}
.net .lbl{font-size:12px;letter-spacing:1px;text-transform:uppercase;opacity:.85}
.net .amt{font-size:26px;font-weight:800}
.words{font-size:13px;color:#334155;margin-top:8px}
.note{font-size:12px;color:#64748b;margin-top:8px}
.pay{display:grid;grid-template-columns:repeat(4,1fr);gap:10px 18px}
.status{display:inline-block;padding:2px 10px;border-radius:999px;font-size:12px;font-weight:800}
.pay div span.status{display:inline-block;font-size:12px;text-transform:none;letter-spacing:0}
.st-paid{background:#dcfce7;color:#15803d}.st-processing{background:#fef3c7;color:#92400e}.st-unpaid{background:#e2e8f0;color:#334155}
.sign{display:flex;justify-content:space-between;align-items:flex-end;gap:16px;padding:22px 28px 10px}
.sign .line{font-size:12px;color:#475569;min-width:220px;text-align:center}
.sign .line b{display:block;font-weight:400;margin-top:34px;border-top:1px solid #94a3b8;padding-top:6px}
.foot{background:#f8fafc;border-top:1px solid #e2e8f0;padding:12px 28px;font-size:11px;color:#64748b;text-align:center;line-height:1.6}
@media (max-width:640px){.grid,.pay{grid-template-columns:1fr 1fr}.money{grid-template-columns:1fr}.head{flex-direction:column}.title{text-align:left}}
@media print{body{background:#fff;padding:0}.bar{display:none}.slip{border:none;border-radius:0}}
"""


def _status_class(status):
    s = (status or "").lower()
    return "st-paid" if s == "paid" else ("st-processing" if s == "processing" else "st-unpaid")


def render_html(model, style_nonce="", download_url=None):
    """The payslip as a page: the view, the preview before sending, the
    HR dashboard's copy. download_url adds the Download PDF button (pages
    only, never inside the PDF)."""
    esc = _html.escape
    c, emp, p, pay = model["company"], model["employee"], model["period"], model["payment"]
    nonce = f' nonce="{esc(style_nonce)}"' if style_nonce else ""
    logo = (f'<img class="logo" src="{esc(c["logo_url"])}" alt="{esc(c["name"])} logo">' if c["logo_path"]
            else f'<div class="initials" aria-hidden="true">{esc(c["initials"])}</div>')
    company_lines = "<br>".join(esc(line) for line in c["address"] + [" · ".join(c["contacts"])] if line)
    details = [("Employee Name", emp["name"]), ("Employee ID", emp["id"]), ("Designation", emp["designation"]),
               ("Department", emp["department"]), ("Date of Joining", emp["joined"]),
               ("Pay Period", p["range"]), ("PAN", emp["pan"]), ("UAN", emp["uan"]),
               ("Monthly CTC", f"Rs. {inr(emp['monthly_ctc'])}" if emp["monthly_ctc"] else "")]
    if emp["bank_account"]:
        details.append(("Bank Account", f'{emp["bank_name"]} {emp["bank_account"]}'.strip()))
    detail_html = "".join(f"<div><span>{esc(k)}</span><b>{esc(str(v)) if v else '—'}</b></div>" for k, v in details)
    days = [("Paid days", p["paid_days"]), ("Working days", p["working_days"]), ("Full", p["full_days"]),
            ("Late", p["late_days"]), ("Half", p["half_days"]), ("Absent", p["absent"]),
            ("Leave", p["leave_days"]), ("Holidays", p["holidays"])]
    days_html = "".join(f'<span class="day">{esc(k)} <b>{v}</b></span>' for k, v in days)

    def rows(items):
        return "".join(f'<tr><td>{esc(label)}</td><td class="num">Rs. {inr(amount)}</td></tr>'
                       for label, amount in items) or '<tr><td colspan="2">—</td></tr>'

    employer = (f'<div class="note">Employer PF contribution: Rs. {inr(model["employer_pf"])} -- the company\'s '
                "share, not deducted from your pay.</div>") if model.get("employer_pf") else ""
    lost = (f'<div class="note">Pay lost to absences, late and half days, early logouts: Rs. {inr(model["pay_lost"])}'
            f'{esc(model.get("late_note", "").replace("₹", "Rs. "))} -- '
            "already reflected in the earnings.</div>") if model.get("pay_lost") else ""
    pay_items = [("Payment Status", f'<span class="status {_status_class(pay["status"])}">{esc(pay["status"])}</span>'),
                 ("Payment Date", esc(pay["date"]) or "—"), ("Payment Mode", esc(pay["mode"]) or "—"),
                 ("Transaction Reference", esc(pay["reference"]) or "—")]
    pay_html = "".join(f"<div><span>{k}</span><b>{v}</b></div>" for k, v in pay_items)
    foot = " · ".join(esc(x) for x in [c["name"], ", ".join(c["address"]), " · ".join(c["contacts"])] if x)
    bar = ""
    if download_url:
        bar = (f'<div class="bar"><a class="btn btn-pdf" href="{esc(download_url)}" download>&#8595; Download PDF</a>'
               '<button class="btn btn-print" type="button" data-on-click="window.print()">Print</button></div>')
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Payslip {esc(p["label"])} -- {esc(emp["name"])}</title>
<style{nonce}>{_CSS}</style></head>
<body>
{bar}
<div class="slip">
  <div class="head">
    <div class="brand">{logo}
      <div><div class="co-name">{esc(c["name"])}</div><div class="co-sub">{company_lines}</div></div>
    </div>
    <div class="title"><h1>PAYSLIP</h1><div class="period">{esc(p["label"])}</div>
      <div class="gen">Generated on {esc(model["generated_on"])}</div></div>
  </div>
  <div class="sec"><h2>Employee details</h2><div class="grid">{detail_html}</div></div>
  <div class="sec"><h2>Attendance</h2><div class="days">{days_html}</div></div>
  <div class="sec"><div class="money">
    <table><thead><tr><th>Earnings</th><th class="num">Amount</th></tr></thead>
      <tbody>{rows(model["earnings"])}
      <tr class="total"><td>Gross Earnings</td><td class="num">Rs. {inr(model["gross"])}</td></tr></tbody></table>
    <table><thead><tr><th>Deductions</th><th class="num">Amount</th></tr></thead>
      <tbody>{rows(model["deductions"])}
      <tr class="total"><td>Total Deductions</td><td class="num">Rs. {inr(model["total_deductions"])}</td></tr></tbody></table>
  </div>{employer}{lost}</div>
  <div class="sec">
    <div class="net"><div><div class="lbl">Net Salary Payable</div></div><div class="amt">Rs. {inr(model["net"])}</div></div>
    <div class="words"><b>In words:</b> {esc(model["net_words"])}</div>
  </div>
  <div class="sec"><h2>Payment</h2><div class="pay">{pay_html}</div></div>
  <div class="sign"><div class="note">This is a computer-generated payslip.</div>
    <div class="line">For {esc(c["name"])}<b>Authorised Signatory</b></div></div>
  <div class="foot">{foot}<br>Confidential: for {esc(emp["name"])} only.</div>
</div>
</body></html>"""


# ── as a PDF ────────────────────────────────────────────────────────────────

def render_pdf(model):
    """The payslip as an A4 PDF (bytes). Same content as render_html; flows
    onto more pages when needed, with the company footer and page numbers on
    each. Built in memory -- no temporary files."""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    from utils.tax_invoice import _fonts
    regular, bold = _fonts()
    navy, slate, light, line = (colors.HexColor("#1e3a8a"), colors.HexColor("#64748b"),
                                colors.HexColor("#f1f5f9"), colors.HexColor("#e2e8f0"))
    esc = _html.escape
    c, emp, p, pay = model["company"], model["employee"], model["period"], model["payment"]

    def style(name, size=9, font=None, color=colors.HexColor("#0f172a"), **kw):
        return ParagraphStyle(name, fontName=font or regular, fontSize=size, leading=size * 1.35, textColor=color, **kw)

    s_body, s_small = style("b"), style("s", 8, color=slate)
    s_label = style("l", 7, bold, slate)
    s_co = style("co", 15, bold)
    s_title = style("t", 10, bold, navy, alignment=TA_RIGHT)
    s_period = style("p", 14, bold, alignment=TA_RIGHT)
    s_right = style("r", 8, color=slate, alignment=TA_RIGHT)
    s_num = style("n", 9, alignment=TA_RIGHT)
    s_num_b = style("nb", 9, bold, alignment=TA_RIGHT)
    s_b = style("bb", 9, bold)
    s_head = style("h", 8, bold, colors.white)
    s_head_r = style("hr", 8, bold, colors.white, alignment=TA_RIGHT)
    s_net_l = style("nl", 9, bold, colors.white)
    s_net = style("na", 16, bold, colors.white, alignment=TA_RIGHT)
    s_sec = style("sec", 8, bold, slate, spaceBefore=6, spaceAfter=4)

    def P(text, st=s_body):
        return Paragraph(text, st)

    width = A4[0] - 30 * mm - 12   # the frame keeps 6pt padding on each side
    story = []

    # Header: logo (or initials), company, title.
    if c["logo_path"]:
        try:
            logo = Image(c["logo_path"])
            ratio = min(22 * mm / logo.imageWidth, 18 * mm / logo.imageHeight)
            logo.drawWidth, logo.drawHeight = logo.imageWidth * ratio, logo.imageHeight * ratio
        except Exception:
            logo = None
    else:
        logo = None
    if logo is None:
        logo = Table([[P(esc(c["initials"]), style("i", 14, bold, colors.white, alignment=1))]],
                     colWidths=[18 * mm], rowHeights=[18 * mm])
        logo.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), navy), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    company_lines = "<br/>".join(esc(x) for x in c["address"] + [" · ".join(c["contacts"])] if x)
    brand = Table([[logo, [P(esc(c["name"]), s_co), P(company_lines, s_small)]]],
                  colWidths=[24 * mm, width * 0.62 - 24 * mm])
    brand.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    title = [P("PAYSLIP", s_title), P(esc(p["label"]), s_period),
             P(f"Generated on {esc(model['generated_on'])}", s_right)]
    head = Table([[brand, title]], colWidths=[width * 0.62, width * 0.38])
    head.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LINEBELOW", (0, 0), (-1, 0), 2, navy),
                              ("BOTTOMPADDING", (0, 0), (-1, -1), 8), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    story += [head, Spacer(1, 6 * mm)]

    # Employee details: a 4-column grid of label / value.
    details = [("EMPLOYEE NAME", emp["name"]), ("EMPLOYEE ID", emp["id"]), ("DESIGNATION", emp["designation"]),
               ("DEPARTMENT", emp["department"]), ("DATE OF JOINING", emp["joined"]),
               ("PAY PERIOD", p["range"]), ("PAN", emp["pan"]), ("UAN", emp["uan"]),
               ("MONTHLY CTC", f"₹{inr(emp['monthly_ctc'])}" if emp["monthly_ctc"] else "")]
    if emp["bank_account"]:
        details.append(("BANK ACCOUNT", f'{emp["bank_name"]} {emp["bank_account"]}'.strip()))
    cells = [[P(k, s_label), P(esc(str(v)) if v else "—", s_b)] for k, v in details]
    grid = [cells[i:i + 4] for i in range(0, len(cells), 4)]
    grid[-1] += [""] * (4 - len(grid[-1]))
    story += [P("EMPLOYEE DETAILS", s_sec),
              Table([[cell for cell in row] for row in grid], colWidths=[width / 4] * 4,
                    style=TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                      ("BOTTOMPADDING", (0, 0), (-1, -1), 6)])),
              Spacer(1, 2 * mm)]

    # Attendance strip.
    days = [("Paid days", p["paid_days"]), ("Working days", p["working_days"]), ("Full", p["full_days"]),
            ("Late", p["late_days"]), ("Half", p["half_days"]), ("Absent", p["absent"]),
            ("Leave", p["leave_days"]), ("Holidays", p["holidays"])]
    strip = Table([[P(f"{esc(k)}<br/><b>{v}</b>", style("d", 8, alignment=1)) for k, v in days]],
                  colWidths=[width / len(days)] * len(days))
    strip.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), light), ("BOX", (0, 0), (-1, -1), 0.5, line),
                               ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.white)]))
    story += [P("ATTENDANCE", s_sec), strip, Spacer(1, 5 * mm)]

    # Earnings | Deductions.
    def money_table(head_label, items, total_label, total):
        data = [[P(head_label, s_head), P("AMOUNT (₹)", s_head_r)]]
        data += [[P(esc(label)), P(inr(amount), s_num)] for label, amount in items] or [[P("—"), P("", s_num)]]
        data.append([P(total_label, s_b), P(inr(total), s_num_b)])
        t = Table(data, colWidths=[width * 0.49 * 0.62, width * 0.49 * 0.38], repeatRows=1)
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), navy),
                               ("LINEBELOW", (0, 1), (-1, -2), 0.4, line),
                               ("BACKGROUND", (0, -1), (-1, -1), light),
                               ("LINEABOVE", (0, -1), (-1, -1), 1, colors.HexColor("#cbd5e1")),
                               ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
        return t
    money = Table([[money_table("EARNINGS", model["earnings"], "Gross Earnings", model["gross"]),
                    money_table("DEDUCTIONS", model["deductions"], "Total Deductions", model["total_deductions"])]],
                  colWidths=[width * 0.51, width * 0.49])
    money.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                               ("RIGHTPADDING", (0, 0), (0, 0), 3 * mm)]))
    story.append(money)
    notes = []
    if model.get("employer_pf"):
        notes.append(f"Employer PF contribution: ₹{inr(model['employer_pf'])} (the company's share, not deducted).")
    if model.get("pay_lost"):
        notes.append(f"Pay lost to absences, late and half days, early logouts: ₹{inr(model['pay_lost'])}"
                     f"{model.get('late_note', '')} (already in the earnings).")
    if notes:
        story += [Spacer(1, 2 * mm), P("<br/>".join(esc(n) for n in notes), s_small)]

    # Net pay.
    net = Table([[P("NET SALARY PAYABLE", s_net_l), P(f"₹ {inr(model['net'])}", s_net)]],
                colWidths=[width * 0.5, width * 0.5])
    net.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), navy), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                             ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                             ("LEFTPADDING", (0, 0), (-1, -1), 10), ("RIGHTPADDING", (0, 0), (-1, -1), 10)]))
    story += [Spacer(1, 5 * mm), KeepTogether([net, Spacer(1, 2 * mm),
                                               P(f"<b>In words:</b> {esc(model['net_words'])}")])]

    # Payment.
    pay_cells = [[P("PAYMENT STATUS", s_label), P("PAYMENT DATE", s_label), P("PAYMENT MODE", s_label),
                  P("TRANSACTION REFERENCE", s_label)],
                 [P(esc(pay["status"]), s_b), P(esc(pay["date"]) or "—", s_b), P(esc(pay["mode"]) or "—", s_b),
                  P(esc(pay["reference"]) or "—", s_b)]]
    story += [Spacer(1, 4 * mm), P("PAYMENT", s_sec),
              Table(pay_cells, colWidths=[width / 4] * 4,
                    style=TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0)]))]

    # Signatory.
    s_sign = style("sg", 8, color=slate, alignment=1)
    # "For <company>", room to sign, the line, then "Authorised Signatory".
    sign = Table([[P("", s_small), P(f"For {esc(c['name'])}", s_sign)],
                  [P("This is a computer-generated payslip.", s_small), P("Authorised Signatory", s_sign)]],
                 colWidths=[width * 0.6, width * 0.4])
    sign.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "BOTTOM"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                              ("BOTTOMPADDING", (1, 0), (1, 0), 30),
                              ("LINEABOVE", (1, 1), (1, 1), 0.6, slate)]))
    story += [Spacer(1, 12 * mm), KeepTogether([sign])]

    footer = " · ".join(x for x in [c["name"], ", ".join(c["address"]), " · ".join(c["contacts"])] if x)

    def on_page(canvas, doc):
        canvas.saveState()
        canvas.setStrokeColor(line)
        canvas.line(15 * mm, 14 * mm, A4[0] - 15 * mm, 14 * mm)
        canvas.setFont(regular, 7)
        canvas.setFillColor(slate)
        right = f"Confidential · {emp['name'][:40]} · page {doc.page}"
        room = A4[0] - 30 * mm - canvas.stringWidth(right, regular, 7) - 8 * mm
        text = footer
        while text and canvas.stringWidth(text, regular, 7) > room:
            text = text[:-2]
        canvas.drawString(15 * mm, 10 * mm, text if text == footer else text.rstrip(" ·,") + "…")
        canvas.drawRightString(A4[0] - 15 * mm, 10 * mm, right)
        canvas.restoreState()

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=14 * mm,
                            bottomMargin=20 * mm, title=f"Payslip {p['label']} -- {emp['name']}",
                            author=c["name"], subject=f"{c['name']} payslip for {p['label']}",
                            creator="HRZest")
    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)
    return buf.getvalue()


# ── the email that carries it ───────────────────────────────────────────────

def payment_email(model):
    """(subject, html) for the payslip email: the payment details in the
    message, the payslip itself attached as a PDF."""
    esc = _html.escape
    c, emp, p, pay = model["company"], model["employee"], model["period"], model["payment"]
    status = pay["status"] if pay["status"] == "Paid" else "Processing"
    subject = f"Your Salary Payslip for {p['label']} – {c['name']}"
    rows = [("Employee ID", emp["id"]), ("Salary Period", p["label"]),
            ("Payment Date", pay["date"] or "Being processed"), ("Net Salary", f"₹{inr(model['net'])}"),
            ("Payment Status", status)]
    table = "".join(f'<tr><td style="padding:6px 14px 6px 0;color:#64748b;">{esc(k)}</td>'
                    f'<td style="padding:6px 0;font-weight:700;color:#0f172a;">{esc(v)}</td></tr>' for k, v in rows)
    html = f"""<div style="font-family:Segoe UI,Arial,sans-serif;max-width:560px;margin:auto;color:#0f172a;">
  <div style="background:#1e3a8a;color:#fff;padding:20px 24px;border-radius:12px 12px 0 0;">
    <div style="font-size:18px;font-weight:800;">{esc(c["name"])}</div>
    <div style="font-size:13px;opacity:.85;margin-top:2px;">Salary payslip · {esc(p["label"])}</div>
  </div>
  <div style="border:1px solid #dbe3ee;border-top:none;border-radius:0 0 12px 12px;padding:22px 24px;font-size:15px;line-height:1.6;">
    <p>Dear {esc(emp["name"])},</p>
    <p style="margin-top:12px;">We are pleased to inform you that your salary for {esc(p["label"])} has been processed.</p>
    <p style="margin-top:12px;">Your salary payment details are:</p>
    <table style="margin:8px 0 14px;border-collapse:collapse;font-size:15px;">{table}</table>
    <p>Please find your official salary payslip attached as a PDF document for your records.</p>
    <p style="margin-top:12px;">You can download and save the attached payslip for future reference.</p>
    <p style="margin-top:12px;">Thank you for your continued dedication and contribution to {esc(c["name"])}.</p>
    <p style="margin-top:18px;">Best Regards,<br>HR Department<br>{esc(c["name"])}</p>
  </div>
  <p style="font-size:12px;color:#94a3b8;text-align:center;margin-top:12px;">
    This email is meant only for {esc(emp["name"])}. If you received it by mistake, please delete it.</p>
</div>"""
    return subject, html
