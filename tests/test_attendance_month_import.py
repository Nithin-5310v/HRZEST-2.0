# -*- coding: utf-8 -*-
"""Manual attendance in bulk (owner's request, 2026-12-01).

  - Attendance -> Import from Excel: download a month's sheet (one row per
    employee, one column per day, the attendance on file filled in), fill
    in codes, check it, import it. Problems are listed with their reason
    and skipped; days already on file are kept unless "replace" is ticked.
  - Mark Attendance: the same marks for every working day up to a date.
"""
import calendar
import datetime
import io

import openpyxl
import pytest

from tests.test_admin_views_routes import _admin_session
from utils.attendance_utils import fetch_holidays_set, is_company_working_day

EMP = "TST001"


def _last_month():
    first = datetime.date.today().replace(day=1)
    last = first - datetime.timedelta(days=1)
    return last.year, last.month


def _next_month():
    today = datetime.date.today()
    return (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)


def _sheet(year, month, rows, title=None, days=None):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = title or f"Attendance {year}-{month:02d}"
    days = calendar.monthrange(year, month)[1] if days is None else days
    ws.append(["Employee ID", "Name"] + [f"{d} x" for d in range(1, days + 1)])
    for emp_id, cells in rows:
        ws.append([emp_id, "someone"] + [cells.get(d, "") for d in range(1, days + 1)])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def _post(client, url, year, month, rows, replace=False, **kw):
    data = {"month": f"{year}-{month:02d}", "file": (_sheet(year, month, rows, **kw), "att.xlsx")}
    if replace:
        data["replace"] = "1"
    return client.post(url, data=data, content_type="multipart/form-data")


def _att(db_engine, day):
    cur = db_engine.cursor()
    cur.execute("SELECT attendance_type, status, login_time FROM attendance WHERE employee_id=%s AND date=%s",
                (EMP, day))
    row = cur.fetchone()
    cur.close()
    return row


@pytest.fixture
def admin(client, seed_admin, seed_employee):
    _admin_session(client, seed_admin["username"])
    return client


@pytest.fixture
def on_file(db_engine, seed_employee):
    """Day 1 of last month already has a full day with times."""
    year, month = _last_month()
    day = datetime.date(year, month, 1)
    cur = db_engine.cursor()
    cur.execute("INSERT INTO attendance (employee_id, date, login_time, logout_time, status, attendance_type) "
                "VALUES (%s,%s,'09:00','18:00','Login','Full Day') ON CONFLICT DO NOTHING", (EMP, day))
    db_engine.commit()
    cur.close()
    return day


# ── the sheet ───────────────────────────────────────────────────────────────

def test_page_and_sheet(admin, on_file):
    html = admin.get("/attendance/import").get_data(as_text=True)
    assert "Import Attendance from Excel" in html and "js/attendance-import.js" in html
    year, month = _last_month()
    resp = admin.get(f"/attendance/import/template?month={year}-{month:02d}")
    assert resp.status_code == 200
    ws = openpyxl.load_workbook(io.BytesIO(resp.data)).worksheets[0]
    assert ws.title == f"Attendance {year}-{month:02d}"
    header = [c.value for c in ws[1]]
    assert header[:3] == ["Employee ID", "Name", f"1 {on_file.strftime('%a')}"]
    assert len(header) == 2 + calendar.monthrange(year, month)[1]
    row = next(r for r in ws.iter_rows(min_row=2, values_only=True) if r[0] == EMP)
    assert row[2] == "P"                                    # the full day on file


def test_sheet_refuses_a_bad_month(admin):
    resp = admin.get("/attendance/import/template?month=2026-13")
    assert resp.status_code == 400 and resp.get_json()["msg"].startswith("Invalid month:")


# ── check and import ────────────────────────────────────────────────────────

def test_preview_counts_and_lists_problems_with_reasons(admin, on_file):
    year, month = _last_month()
    res = _post(admin, "/api/attendance/import/preview", year, month, [
        (EMP, {1: "A", 2: "P", 3: "hd", 4: "Leave", 5: "XX"}),
        ("NOPE01", {1: "P"}),
        (EMP, {6: "P"}),
    ]).get_json()
    assert res["ok"] is True
    s = res["summary"]
    assert (s["new"], s["kept"], s["replace"], s["marks"], s["employees"]) == (3, 1, 0, 3, 1)
    reasons = [p["msg"] for p in res["problems"]]
    assert any(m.startswith("Unknown code 'XX':") for m in reasons), reasons
    assert any(m.startswith("Unknown employee:") for m in reasons), reasons
    assert any(m.startswith("Repeated employee:") for m in reasons), reasons


def test_import_saves_manual_marks_and_keeps_days_on_file(admin, db_engine, on_file):
    year, month = _last_month()
    res = _post(admin, "/api/attendance/import", year, month, [(EMP, {1: "A", 2: "P", 3: "HD", 4: "WO"})]).get_json()
    assert res["ok"] is True and res["msg"].startswith("Attendance imported: 3 day(s) for 1 employee(s)")
    assert _att(db_engine, on_file)[0] == "Full Day"                     # kept: not replaced
    assert _att(db_engine, on_file.replace(day=2))[:2] == ("Full Day", "Manual")
    assert _att(db_engine, on_file.replace(day=3))[0] == "Half Day"
    assert _att(db_engine, on_file.replace(day=4))[0] == "Week Off"


def test_replace_overwrites_and_clears_the_times_of_an_absence(admin, db_engine, on_file):
    year, month = _last_month()
    res = _post(admin, "/api/attendance/import", year, month, [(EMP, {1: "A"})], replace=True).get_json()
    assert res["summary"]["replace"] == 1
    assert _att(db_engine, on_file) == ("Absent", "Manual", None)


def test_a_working_day_keeps_its_check_in_times(admin, db_engine, on_file):
    year, month = _last_month()
    _post(admin, "/api/attendance/import", year, month, [(EMP, {1: "L"})], replace=True)
    att_type, status, login = _att(db_engine, on_file)
    assert (att_type, status) == ("Late - Full Day", "Manual") and login is not None


def test_future_days_only_take_leave_holiday_or_week_off(admin, db_engine):
    year, month = _next_month()
    res = _post(admin, "/api/attendance/import", year, month, [(EMP, {10: "P", 11: "LV", 12: "H"})]).get_json()
    assert res["summary"]["marks"] == 2
    assert any(p["msg"].startswith("Future date:") and p["day"] == 10 for p in res["problems"])
    assert _att(db_engine, datetime.date(year, month, 11))[0] == "Leave"


@pytest.mark.parametrize("kw, start", [
    ({"title": "Attendance 2020-01"}, "Wrong month:"),
    ({"days": 0}, "Missing columns:"),
])
def test_bad_sheets_are_refused_with_the_reason(admin, kw, start):
    year, month = _last_month()
    res = _post(admin, "/api/attendance/import/preview", year, month, [(EMP, {})], **kw)
    assert res.status_code == 400 and res.get_json()["msg"].startswith(start)


def test_a_file_that_isnt_xlsx_is_refused(admin):
    year, month = _last_month()
    res = admin.post("/api/attendance/import/preview", content_type="multipart/form-data",
                     data={"month": f"{year}-{month:02d}", "file": (io.BytesIO(b"a,b"), "att.csv")})
    assert res.status_code == 400 and res.get_json()["msg"].startswith("Wrong file type:")


def test_import_needs_an_admin(client, seed_employee):
    year, month = _last_month()
    res = _post(client, "/api/attendance/import", year, month, [(EMP, {1: "P"})])
    assert res.status_code in (302, 401, 403)


# ── Mark Attendance over several days ───────────────────────────────────────

def _expected_days(first, last):
    holidays = set(fetch_holidays_set(first.year, first.month)) | set(fetch_holidays_set(last.year, last.month))
    days = [first]
    d = first + datetime.timedelta(days=1)
    while d <= last:
        if is_company_working_day(d) and d not in holidays:
            days.append(d)
        d += datetime.timedelta(days=1)
    return days


def test_marks_every_working_day_up_to_a_date(admin, db_engine):
    year, month = _last_month()
    first, last = datetime.date(year, month, 1), datetime.date(year, month, 10)
    admin.post("/bulk_mark_attendance", data={"date": first.isoformat(), "date_to": last.isoformat(),
                                              f"att_{EMP}": "Full Day"})
    cur = db_engine.cursor()
    cur.execute("SELECT date FROM attendance WHERE employee_id=%s AND date BETWEEN %s AND %s ORDER BY date",
                (EMP, first, last))
    assert [r[0] for r in cur.fetchall()] == _expected_days(first, last)
    cur.close()


@pytest.mark.parametrize("date_to, reason", [
    ("2000-01-01", "Invalid date range:"),
    ("not-a-date", "Invalid date:"),
])
def test_bad_ranges_are_refused_with_the_reason(admin, date_to, reason):
    year, month = _last_month()
    admin.post("/bulk_mark_attendance", data={"date": datetime.date(year, month, 1).isoformat(),
                                              "date_to": date_to, f"att_{EMP}": "Full Day"})
    with admin.session_transaction() as sess:
        messages = [m for _, m in sess.get("_flashes", [])]
    assert any(m.startswith(reason) for m in messages), messages
