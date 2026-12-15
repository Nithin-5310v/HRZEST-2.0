# -*- coding: utf-8 -*-
"""attendance: a whole month of attendance from an Excel sheet (owner's
request, 2026-12-01).

  GET  /attendance/import                   the page
  GET  /attendance/import/template?month=YYYY-MM
                                            that month's sheet: one row per
                                            employee, one column per day, with
                                            the attendance already on file
  POST /api/attendance/import/preview       check an uploaded sheet: what will
                                            be saved, and every problem (why)
  POST /api/attendance/import               save it

Each day holds a code: P (Full Day), L (Late - Full Day), HD (Half Day),
A (Absent), LV (Leave), H (Holiday), WO (Week Off) -- or is left blank to
keep that day as it is. Days that already have attendance are kept unless
"replace" is ticked. Cells with problems are skipped and listed, not
blocking: the rest is saved. Nothing is stored between the preview and the
import -- the browser sends the same file again and it's checked again.

Same rules as marking by hand (blueprints/attendance.bulk_mark_attendance /
correct_attendance): Attendance edit access, a team-scoped role only for
its own team, nobody below the owner marks their own attendance, and a
manual mark clears that day's failed-check-in lockout. A future day can
only be Leave, Holiday or Week Off.
"""
import calendar
import datetime
import io
import re

from flask import jsonify, render_template, request, send_file, session

from blueprints.attendance import attendance_bp
from database import get_db_connection
from extensions import app_log, limiter
from utils.attendance_utils import clear_attendance_lockout, fetch_holidays_set, is_company_working_day
from utils.auth import admin_required, require_access
from utils.csv_export import spreadsheet_safe
from utils.helpers import _audit, co_scope_column, company_today, hr_scope_column
from utils.xlsx_upload import WorkbookTooLarge, open_uploaded_xlsx, sheet_rows

MAX_BYTES = 5 * 1024 * 1024
MAX_EMPLOYEES = 5000
# Blank rows between employees are fine; past this row the sheet is refused.
MAX_SHEET_ROWS = 4 * MAX_EMPLOYEES
MAX_PROBLEMS = 200
_INSERT_CHUNK = 500

CODES = {
    "P": "Full Day", "L": "Late - Full Day", "HD": "Half Day", "A": "Absent",
    "LV": "Leave", "H": "Holiday", "WO": "Week Off",
}
CODE_FOR_TYPE = {t: c for c, t in CODES.items()}
# The type names themselves work too (any case).
_NAMES = {t.upper(): t for t in CODES.values()}
_NAMES.update({"PRESENT": "Full Day", "LATE": "Late - Full Day", "WEEKOFF": "Week Off", "HALFDAY": "Half Day"})
FUTURE_OK = frozenset({"Leave", "Holiday", "Week Off"})
NO_TIME_TYPES = ("Absent", "Leave", "Holiday", "Week Off")
CODE_LIST = ", ".join(CODES)

_MONTH_RE = re.compile(r"^(\d{4})-(\d{1,2})$")
_SHEET_MONTH_RE = re.compile(r"(\d{4})-(\d{2})")


def _err(kind, reason, status=400):
    """Every error is "Type: reason" (docs: error messages rule)."""
    return jsonify({"ok": False, "msg": f"{kind}: {reason}"}), status


def _month_from(value):
    """(year, month) from 'YYYY-MM', or None. Up to next month (leave,
    holidays and week offs can be entered ahead)."""
    m = _MONTH_RE.match((value or "").strip())
    if not m:
        return None
    year, month = int(m.group(1)), int(m.group(2))
    if not 1 <= month <= 12 or year < 2000:
        return None
    today = company_today()
    latest = (today.year + (today.month // 12), today.month % 12 + 1)
    if (year, month) > latest:
        return None
    return year, month


def _month_label(year, month):
    return datetime.date(year, month, 1).strftime("%B %Y")


def _scoped_employees(cursor):
    """{employee_id: name} of the active employees this session may mark."""
    _co, _co_args = co_scope_column(session.get("active_company_id"), alias="e")
    _hr, _hr_args = hr_scope_column(alias="e")
    cursor.execute(  # nosec B608 -- fixed SQL fragments from the scope helpers
        f"SELECT e.employee_id, e.name FROM employees e WHERE e.is_active=1 {_co} {_hr} ORDER BY e.name",
        _co_args + _hr_args)
    return {r[0]: r[1] for r in cursor.fetchall()}


def _own_id():
    """The signed-in role-holder's own employee ID (they can't mark their
    own attendance), or None for the owner."""
    if session.get("admin_role") in ("admin", "superadmin"):
        return None
    return session.get("admin_username")


def _month_days(year, month):
    return [datetime.date(year, month, d) for d in range(1, calendar.monthrange(year, month)[1] + 1)]


# ── the template ────────────────────────────────────────────────────────────

@attendance_bp.route("/attendance/import", methods=["GET"])
@admin_required
@require_access("attendance", "edit")
def attendance_import_page():
    today = company_today()
    return render_template("attendance_import.html", active_nav="attendance",
                           month_value=f"{today.year}-{today.month:02d}", codes=CODES,
                           max_month=f"{today.year + today.month // 12}-{today.month % 12 + 1:02d}")


@attendance_bp.route("/attendance/import/template", methods=["GET"])
@admin_required
@require_access("attendance", "edit")
@limiter.limit("30 per minute")
def attendance_import_template():
    ym = _month_from(request.args.get("month"))
    if not ym:
        return _err("Invalid month", "choose a month (up to next month).")
    year, month = ym
    days = _month_days(year, month)
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        employees = _scoped_employees(cursor)
        cursor.execute("SELECT employee_id, date, attendance_type FROM attendance "
                       "WHERE date BETWEEN %s AND %s AND employee_id = ANY(%s)",
                       (days[0], days[-1], list(employees)))
        on_file = {(r[0], r[1]): CODE_FOR_TYPE.get(r[2] or "", "") for r in cursor.fetchall()}
    finally:
        cursor.close()
        db.close()
    holidays = fetch_holidays_set(year, month)

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation
    wb = Workbook()
    ws = wb.active
    ws.title = f"Attendance {year}-{month:02d}"
    ws.append(["Employee ID", "Name"] + [f"{d.day} {d.strftime('%a')}" for d in days])
    head_fill = PatternFill("solid", fgColor="1E3A8A")
    off_fill = PatternFill("solid", fgColor="E2E8F0")
    holiday_fill = PatternFill("solid", fgColor="FEF3C7")
    for col in range(1, len(days) + 3):
        cell = ws.cell(row=1, column=col)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = head_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(col)].width = 7
    ws.column_dimensions["A"].width = 14
    ws.column_dimensions["B"].width = 26
    ws.row_dimensions[1].height = 30
    ws.freeze_panes = "C2"
    for emp_id, name in employees.items():
        # A name is typed by people; one starting with "=" would otherwise be
        # written as a live formula into the sheet HR opens.
        ws.append([spreadsheet_safe(emp_id), spreadsheet_safe(name)] + [on_file.get((emp_id, d), "") for d in days])
    last_row = max(2, len(employees) + 1)
    for i, d in enumerate(days, start=3):
        fill = holiday_fill if d in holidays else (None if is_company_working_day(d) else off_fill)
        if fill:
            for row in range(2, last_row + 1):
                ws.cell(row=row, column=i).fill = fill
    dv = DataValidation(type="list", formula1=f'"{",".join(CODES)}"', allow_blank=True,
                        showErrorMessage=True, errorTitle="Unknown code",
                        error=f"Use one of {CODE_LIST}, or leave the day blank.")
    dv.add(f"C2:{get_column_letter(len(days) + 2)}{max(last_row, 2) + 200}")
    ws.add_data_validation(dv)

    notes = wb.create_sheet("How to fill")
    for line in (
        f"Attendance for {_month_label(year, month)}: one row per employee, one column per day.",
        "Codes: P = Full Day, L = Late - Full Day, HD = Half Day, A = Absent, LV = Leave, H = Holiday, WO = Week Off.",
        "Leave a day blank to keep it as it is. The days already on file are filled in for you.",
        "Grey columns are the company's non-working days; yellow ones are holidays from Settings -> Holidays.",
        "Pay: LV counts as paid leave only when the employee has an approved leave request for that day, "
        "and H only for a holiday listed in Settings -> Holidays; otherwise the day is unpaid.",
        "Days in the future can only be LV, H or WO.",
        "Don't change the Employee ID column or the sheet's name (it says which month this is).",
        "Upload it on Attendance -> Import from Excel. Days that already have attendance are kept unless you "
        "tick 'Replace days that already have attendance'.",
    ):
        notes.append([line])
    notes.column_dimensions["A"].width = 120
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=f"hrzest-attendance-{year}-{month:02d}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# ── reading and checking an uploaded sheet ──────────────────────────────────

def _text(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def _day_of(header, days_in_month):
    """The day number a heading stands for ('5', '5 Fri', 5, a date), or None."""
    if isinstance(header, (datetime.date, datetime.datetime)):
        return header.day
    m = re.match(r"^(\d{1,2})(?:\D.*)?$", _text(header))
    if not m:
        return None
    day = int(m.group(1))
    return day if 1 <= day <= days_in_month else None


def _read_sheet(file_storage, year, month):
    """[(row number, employee ID, {day: raw value})], or (None, error)."""
    if not file_storage or not file_storage.filename:
        return None, "No file: choose the month's Excel sheet (.xlsx) to upload."
    if not file_storage.filename.lower().endswith(".xlsx"):
        return None, "Wrong file type: upload an Excel .xlsx file -- download the month's template to start from."
    data = file_storage.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        return None, "File too large: the sheet is over 5 MB. Split it into smaller sheets."
    days_in_month = calendar.monthrange(year, month)[1]
    try:
        wb = open_uploaded_xlsx(data)
    except WorkbookTooLarge as exc:
        app_log.info("attendance import: workbook refused: %s", exc)
        return None, WorkbookTooLarge.user_message
    except Exception:
        app_log.info("attendance import: unreadable workbook", exc_info=True)
        return None, "Unreadable file: it isn't a valid Excel .xlsx file. Save it as .xlsx and try again."
    try:
        ws = wb.worksheets[0]
        sheet_month = _SHEET_MONTH_RE.search(ws.title or "")
        if sheet_month and (int(sheet_month.group(1)), int(sheet_month.group(2))) != (year, month):
            other = _month_label(int(sheet_month.group(1)), int(sheet_month.group(2)))
            return None, (f"Wrong month: this sheet is for {other}, but you chose {_month_label(year, month)}. "
                          f"Choose {other}, or download the {_month_label(year, month)} template.")
        rows = sheet_rows(ws, MAX_SHEET_ROWS)
        header = next(rows, None) or ()
        id_col = next((i for i, h in enumerate(header)
                       if _text(h).lower() in ("employee id", "emp id", "employee_id", "id")), None)
        day_cols = {}
        for i, h in enumerate(header):
            if i == id_col:
                continue
            day = _day_of(h, days_in_month)
            if day is None:
                continue
            if day in day_cols.values():
                return None, f"Repeated day: day {day} has two columns. Keep one column per day."
            day_cols[i] = day
        if id_col is None or not day_cols:
            return None, ("Missing columns: the first row must have 'Employee ID' and the day numbers "
                          "(1, 2, 3 ...) from the template.")
        out = []
        for number, values in enumerate(rows, start=2):
            values = tuple(values or ())
            emp_id = _text(values[id_col] if id_col < len(values) else None).upper()
            cells = {day: values[i] for i, day in day_cols.items() if i < len(values) and _text(values[i])}
            if not emp_id and not cells:
                continue  # blank row
            if len(out) >= MAX_EMPLOYEES or number > MAX_SHEET_ROWS:
                return None, f"Too many rows: a sheet can have up to {MAX_EMPLOYEES} employees. Split it."
            out.append((number, emp_id, cells))
        if not out:
            return None, "Empty sheet: no employee rows were found under the headings."
        return out, None
    finally:
        wb.close()


def _check(cursor, rows, year, month, replace):
    """-> (marks [(employee ID, date, type)], problems [...], summary {...})."""
    employees = _scoped_employees(cursor)
    own = _own_id()
    today = company_today()
    ids = [emp_id for _n, emp_id, _c in rows if emp_id in employees]
    days = _month_days(year, month)
    cursor.execute("SELECT employee_id, date, attendance_type FROM attendance "
                   "WHERE date BETWEEN %s AND %s AND employee_id = ANY(%s)", (days[0], days[-1], ids))
    existing = {(r[0], r[1]): (r[2] or "") for r in cursor.fetchall()}

    marks, problems, seen = [], [], set()
    counts = {"new": 0, "replace": 0, "kept": 0, "same": 0}

    def problem(row, emp_id, msg, day=None):
        problems.append({"row": row, "emp_id": emp_id or None, "day": day, "msg": msg})

    for number, emp_id, cells in rows:
        if not emp_id:
            problem(number, None, "Missing Employee ID: this row has days filled in but no Employee ID.")
            continue
        if emp_id not in employees:
            problem(number, emp_id, "Unknown employee: no active employee with this ID that you can mark.")
            continue
        if emp_id in seen:
            problem(number, emp_id, "Repeated employee: this employee is on an earlier row too; only that row was used.")
            continue
        seen.add(emp_id)
        if own and emp_id == own:
            problem(number, emp_id, "Not allowed: you can't mark your own attendance. Ask the Administrator.")
            continue
        for day in sorted(cells):
            raw = _text(cells[day]).upper()
            att_type = CODES.get(raw) or _NAMES.get(re.sub(r"\s+", " ", raw)) or _NAMES.get(raw.replace(" ", ""))
            if not att_type:
                problem(number, emp_id, f"Unknown code '{_text(cells[day])[:20]}': use {CODE_LIST}, "
                                        "or leave the day blank.", day)
                continue
            date = datetime.date(year, month, day)
            if date > today and att_type not in FUTURE_OK:
                problem(number, emp_id, f"Future date: {date.strftime('%d %b')} hasn't happened yet; "
                                        "only LV, H or WO can be marked ahead.", day)
                continue
            before = existing.get((emp_id, date))
            if before is None:
                counts["new"] += 1
            elif before == att_type:
                counts["same"] += 1
                continue
            elif not replace:
                counts["kept"] += 1
                continue
            else:
                counts["replace"] += 1
            marks.append((emp_id, date, att_type))
    summary = dict(counts, employees=len({m[0] for m in marks}), marks=len(marks),
                   problems=len(problems), month=_month_label(year, month))
    return marks, problems[:MAX_PROBLEMS], summary


def _paid_run_warning(cursor, year, month):
    try:
        cursor.execute("SELECT status FROM salary_disbursement_runs WHERE year=%s AND month=%s", (year, month))
        row = cursor.fetchone()
    except Exception:
        app_log.debug("attendance import: no salary_disbursement_runs table", exc_info=True)
        return None
    if row and row[0] in ("approved", "processing", "completed"):
        return (f"Salary already paid: {_month_label(year, month)}'s salary run is {row[0]}. Changing attendance "
                "now changes the payslips, not what was paid.")
    return None


def _request_month():
    ym = _month_from(request.form.get("month"))
    if not ym:
        return None, _err("Invalid month", "choose the month this sheet is for (up to next month).")
    return ym, None


@attendance_bp.route("/api/attendance/import/preview", methods=["POST"])
@admin_required
@require_access("attendance", "edit")
@limiter.limit("30 per minute")
def attendance_import_preview():
    ym, error = _request_month()
    if error:
        return error
    rows, msg = _read_sheet(request.files.get("file"), *ym)
    if msg:
        return jsonify({"ok": False, "msg": msg}), 400
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        _marks, problems, summary = _check(cursor, rows, *ym, request.form.get("replace") == "1")
        warning = _paid_run_warning(cursor, *ym)
    finally:
        cursor.close()
        db.close()
    return jsonify({"ok": True, "summary": summary, "problems": problems, "warning": warning})


def _save(cursor, marks):
    """Upsert the marks as manual attendance. A day with no working hours
    (absent, leave, holiday, week off) has its times cleared; a working day
    keeps the check-in/out times already on file."""
    no_time = "('" + "','".join(NO_TIME_TYPES) + "')"
    for start in range(0, len(marks), _INSERT_CHUNK):
        chunk = marks[start:start + _INSERT_CHUNK]
        placeholders = ",".join(["(%s,%s,%s,'Manual','Manual')"] * len(chunk))
        cursor.execute(
            "INSERT INTO attendance (employee_id, date, attendance_type, status, logout_status) "  # nosec B608
            f"VALUES {placeholders} ON CONFLICT (employee_id, date) DO UPDATE SET "
            "attendance_type=EXCLUDED.attendance_type, status='Manual', logout_status='Manual', "
            f"login_time=CASE WHEN EXCLUDED.attendance_type IN {no_time} THEN NULL ELSE attendance.login_time END, "
            f"logout_time=CASE WHEN EXCLUDED.attendance_type IN {no_time} THEN NULL ELSE attendance.logout_time END",
            [v for mark in chunk for v in mark])


@attendance_bp.route("/api/attendance/import", methods=["POST"])
@admin_required
@require_access("attendance", "edit")
@limiter.limit("10 per minute")
def attendance_import():
    ym, error = _request_month()
    if error:
        return error
    upload = request.files.get("file")
    filename = (upload.filename if upload else "")[:120]
    rows, msg = _read_sheet(upload, *ym)
    if msg:
        return jsonify({"ok": False, "msg": msg}), 400
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        marks, problems, summary = _check(cursor, rows, *ym, request.form.get("replace") == "1")
        if marks:
            _save(cursor, marks)
            db.commit()
        days = _month_days(*ym)
        try:
            cursor.execute("SELECT employee_id, date FROM attendance_lockouts "
                           "WHERE date BETWEEN %s AND %s AND locked=1", (days[0], days[-1]))
            locked = {(r[0], r[1]) for r in cursor.fetchall()}
        except Exception:
            db.rollback()
            locked = set()
    except Exception:
        db.rollback()
        app_log.error("attendance import failed", exc_info=True)
        return _err("Import failed", "the attendance couldn't be saved. Nothing was changed; try again.", 500)
    finally:
        cursor.close()
        db.close()
    admin = session.get("admin_username")
    for emp_id, date, _t in marks:
        if (emp_id, date) in locked:
            clear_attendance_lockout(emp_id, date, admin)
    if marks:
        _audit("import_attendance", "attendance", f"{ym[0]}-{ym[1]:02d}",
               f"{len(marks)} day(s) for {summary['employees']} employee(s) from {filename or 'an Excel sheet'}"
               f" ({summary['new']} new, {summary['replace']} replaced)")
    saved = (f"Attendance imported: {len(marks)} day(s) for {summary['employees']} employee(s) in "
             f"{summary['month']}." if marks else f"Nothing to import: no changes for {summary['month']}.")
    return jsonify({"ok": True, "msg": saved, "summary": summary, "problems": problems})
