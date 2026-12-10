# -*- coding: utf-8 -*-
"""Overtime (owner's request, 2026-12-02; utils/overtime.py).

Working at least an hour (the company's minimum) past the shift end is
overtime -- arriving late doesn't count -- paid hourly: daily salary / shift
hours x the company's multiplier. Records come from check-out, offline
punches, check-out times typed in by hand, and "Find overtime in
attendance" for days already on file. An admin edits, adds and deletes
records by hand; the Administrator sets the rules. Approved overtime is
added to the month's salary and payslip.
"""
import datetime

import pytest

import utils.attendance_utils as au
from database import get_db_connection
from tests.test_admin_views_routes import _admin_session
from tests.test_qa_net_pay import _entry, _last_month_working_days, pay_month  # noqa: F401 -- fixture
from utils import overtime as ot
from utils.helpers import encrypt_amount

EMP = "TST001"
T = datetime.time


# ── the rule ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("logout, worked, minimum, expected", [
    (T(19, 0), None, 60, 60),        # an hour past the end
    (T(18, 59), None, 60, 0),        # 59 minutes: below the minimum
    (T(20, 30), None, 60, 150),
    (T(19, 30), 510, 60, 0),         # came 2h late: worked less than the shift
    (T(19, 30), 600, 60, 60),        # capped at the work beyond the 9h shift
    (T(18, 45), None, 30, 45),       # a company with a 30-minute minimum
    (T(17, 0), None, 60, 0),
])
def test_overtime_minutes(logout, worked, minimum, expected):
    assert ot.overtime_minutes(logout, T(9, 0), T(18, 0), worked, minimum) == expected


def test_hourly_pay():
    assert ot.hourly_rate(900, 9 * 60) == 100.0
    assert ot.overtime_pay(900, 9 * 60, 90) == 150.0
    assert ot.overtime_pay(900, 9 * 60, 90, multiplier=2) == 300.0
    assert ot.overtime_pay(800, None, 60) == 100.0          # no shift: 8 hours


@pytest.mark.parametrize("hours, mins, reason", [
    ("0", "0", "enter how long"), ("1", "75", "between 0 and 59"), ("x", "0", "whole numbers"),
    ("17", "0", "can't be more than 16 hours"),
])
def test_bad_durations_are_refused(hours, mins, reason):
    with pytest.raises(ValueError, match=reason):
        ot.parse_duration(hours, mins)


# ── recording it ────────────────────────────────────────────────────────────

@pytest.fixture
def staff(db_engine, seed_employee):
    """TST001 on a 09:00-18:00 shift at Rs.900 a day; overtime at 1.5x."""
    cur = db_engine.cursor()
    cur.execute("INSERT INTO shifts (name, start_time, half_time, end_time) VALUES ('OT Shift', '09:00', '13:00', "
                "'18:00') RETURNING id")
    cur.execute("UPDATE employees SET shift_id=%s WHERE employee_id=%s", (cur.fetchone()[0], EMP))
    cur.execute("INSERT INTO salary_config (employee_id, salary_per_day) VALUES (%s,%s) ON CONFLICT (employee_id) "
                "DO UPDATE SET salary_per_day=EXCLUDED.salary_per_day", (EMP, encrypt_amount(900)))
    cur.execute("UPDATE company_settings SET ot_min_minutes=60, ot_rate_multiplier=1.5, ot_pay_in_salary=1, "
                "compoff_min_ot_minutes=120")
    db_engine.commit()
    cur.close()
    return EMP


def _record(db_engine, day):
    # Through the app's connection, which decrypts the pay column.
    db = get_db_connection()
    cur = db.cursor()
    cur.execute("SELECT ot_minutes, ot_pay, status, edited_by, pay_manual FROM overtime_records "
                "WHERE employee_id=%s AND date=%s", (EMP, day))
    row = cur.fetchone()
    cur.close()
    db.close()
    return (row[0], float(row[1]), row[2], row[3], row[4]) if row else None


def _compoff(db_engine):
    cur = db_engine.cursor()
    cur.execute("SELECT earned_minutes FROM compoff_balance WHERE employee_id=%s", (EMP,))
    row = cur.fetchone()
    cur.close()
    return row[0] if row else 0


def test_check_out_records_overtime_by_the_rules(db_engine, staff):
    day = datetime.date.today() - datetime.timedelta(days=1)
    au.detect_overtime(EMP, day, T(19, 30))
    assert _record(db_engine, day)[:3] == (90, 225.0, "Pending")       # 100/h x 1.5 x 1.5h
    au.detect_overtime(EMP, day - datetime.timedelta(days=1), T(18, 40))
    assert _record(db_engine, day - datetime.timedelta(days=1)) is None   # 40 min: below the hour


def test_an_edited_record_is_left_alone(db_engine, staff):
    day = datetime.date.today() - datetime.timedelta(days=1)
    au.detect_overtime(EMP, day, T(19, 30))
    cur = db_engine.cursor()
    cur.execute("UPDATE overtime_records SET ot_minutes=30, edited_by='test_admin' WHERE employee_id=%s", (EMP,))
    db_engine.commit()
    cur.close()
    au.detect_overtime(EMP, day, T(21, 0))
    assert _record(db_engine, day)[0] == 30


def test_find_overtime_in_attendance_already_on_file(db_engine, staff):
    year, month, days = _last_month_working_days()
    cur = db_engine.cursor()
    cur.execute("INSERT INTO attendance (employee_id, date, login_time, logout_time, status, attendance_type) "
                "VALUES (%s,%s,'09:00','20:00','Login','Full Day'), (%s,%s,'09:00','18:30','Login','Full Day')",
                (EMP, days[0], EMP, days[1]))
    db_engine.commit()
    cur.close()
    assert au.scan_overtime(year, month) == 1
    assert _record(db_engine, days[0])[:3] == (120, 300.0, "Pending")
    assert _record(db_engine, days[1]) is None


def test_a_check_out_time_typed_in_by_hand_counts(client, seed_admin, db_engine, staff):
    _admin_session(client, seed_admin["username"])
    day = datetime.date.today() - datetime.timedelta(days=2)
    client.post("/correct_attendance", data={"emp_id": EMP, "date": day.isoformat(), "login_time": "09:00",
                                             "logout_time": "20:00", "attendance_type": "Full Day"})
    assert _record(db_engine, day)[0] == 120


# ── the OT page ─────────────────────────────────────────────────────────────

def _flashes(client):
    with client.session_transaction() as sess:
        return [m for _, m in sess.get("_flashes", [])]


@pytest.fixture
def a_record(db_engine, staff):
    day = datetime.date.today() - datetime.timedelta(days=1)
    au.detect_overtime(EMP, day, T(19, 30))
    cur = db_engine.cursor()
    cur.execute("SELECT id FROM overtime_records WHERE employee_id=%s AND date=%s", (EMP, day))
    oid = cur.fetchone()[0]
    cur.close()
    return oid, day


def test_the_page_shows_records_with_edit_and_the_rules(client, seed_admin, a_record):
    oid, day = a_record
    _admin_session(client, seed_admin["username"])
    html = client.get(f"/overtime?tab=ot&month={day.month}&year={day.year}").get_data(as_text=True)
    assert "Test Employee" in html and "1h 30m" in html and "₹225.00" in html
    assert f'data-id="{oid}"' in html and "Find overtime in attendance" in html and "Add overtime" in html
    assert "at least <b>1h 0m</b> past their shift end" in html and "Overtime Rules" in html


def test_editing_a_record_changes_it_and_its_comp_off(client, seed_admin, db_engine, a_record):
    oid, day = a_record
    _admin_session(client, seed_admin["username"])
    client.post(f"/overtime/{oid}/edit",
                data={"ot_hours": "3", "ot_mins": "0", "status": "Approved", "pay_mode": "rule", "notes": "stock count"})
    assert _record(db_engine, day) == (180, 450.0, "Approved", seed_admin["username"], 0)
    assert _compoff(db_engine) == 180                                        # >= the 120-minute minimum
    client.post(f"/overtime/{oid}/edit",
                data={"ot_hours": "1", "ot_mins": "0", "status": "Approved", "pay_mode": "manual", "ot_pay": "500"})
    assert _record(db_engine, day)[:2] == (60, 500.0) and _record(db_engine, day)[4] == 1
    assert _compoff(db_engine) == 0                                          # below the minimum now
    assert any(m.startswith("Overtime saved:") for m in _flashes(client))


@pytest.mark.parametrize("change, reason", [
    ({"ot_mins": "75"}, "Invalid overtime:"),
    ({"status": "Done"}, "Invalid status:"),
    ({"pay_mode": "manual", "ot_pay": "-5"}, "Invalid OT pay:"),
])
def test_bad_edits_are_refused_with_the_reason(client, seed_admin, a_record, change, reason):
    oid, _day = a_record
    _admin_session(client, seed_admin["username"])
    client.post(f"/overtime/{oid}/edit",
                data={"ot_hours": "1", "ot_mins": "0", "status": "Pending", "pay_mode": "rule", **change})
    assert any(m.startswith(f"Overtime not saved. {reason}") for m in _flashes(client)), _flashes(client)


def test_adding_and_deleting_by_hand(client, seed_admin, db_engine, staff):
    _admin_session(client, seed_admin["username"])
    day = datetime.date.today() - datetime.timedelta(days=3)
    form = {"employee_id": EMP, "date": day.isoformat(), "ot_hours": "2", "ot_mins": "30", "status": "Approved",
            "pay_mode": "rule"}
    client.post("/overtime/add", data=form)
    assert _record(db_engine, day)[:3] == (150, 375.0, "Approved") and _compoff(db_engine) == 150
    client.post("/overtime/add", data=form)
    assert any("Already recorded" in m for m in _flashes(client))
    future = dict(form, date=(datetime.date.today() + datetime.timedelta(days=2)).isoformat())
    client.post("/overtime/add", data=future)
    assert any(m.startswith("Overtime not added. Future date:") for m in _flashes(client))
    cur = db_engine.cursor()
    cur.execute("SELECT id FROM overtime_records WHERE employee_id=%s AND date=%s", (EMP, day))
    oid = cur.fetchone()[0]
    cur.close()
    client.post(f"/overtime/{oid}/delete")
    assert _record(db_engine, day) is None and _compoff(db_engine) == 0


def test_the_find_button(client, seed_admin, db_engine, staff):
    year, month, days = _last_month_working_days()
    cur = db_engine.cursor()
    cur.execute("INSERT INTO attendance (employee_id, date, login_time, logout_time, status, attendance_type) "
                "VALUES (%s,%s,'09:00','19:15','Login','Full Day')", (EMP, days[2]))
    db_engine.commit()
    cur.close()
    _admin_session(client, seed_admin["username"])
    client.post("/overtime/scan", data={"month": month, "year": year})
    assert any("1 day(s) with overtime found" in m for m in _flashes(client)), _flashes(client)
    assert _record(db_engine, days[2])[0] == 75


def test_the_administrator_sets_the_rules_and_others_cant(client, seed_admin, db_engine, a_record):
    oid, day = a_record
    _admin_session(client, seed_admin["username"], role="hr")
    assert client.post("/overtime_settings", data={"ot_min_minutes": "30"}).status_code in (302, 403)
    cur = db_engine.cursor()
    cur.execute("SELECT ot_min_minutes FROM company_settings")
    assert cur.fetchone()[0] == 60
    _admin_session(client, seed_admin["username"])
    client.post("/overtime_settings", data={"ot_min_minutes": "30", "ot_rate_multiplier": "2",
                                            "ot_pay_in_salary": "1", "reprice_pending": "1"})
    cur.execute("SELECT ot_min_minutes, ot_rate_multiplier, ot_pay_in_salary FROM company_settings")
    assert tuple(float(v) for v in cur.fetchone()) == (30.0, 2.0, 1.0)
    cur.close()
    assert _record(db_engine, day)[1] == 300.0                               # 90 min at 2x, priced again
    client.post("/overtime_settings", data={"ot_min_minutes": "5", "ot_rate_multiplier": "2"})
    assert any(m.startswith("Overtime rules not saved. Invalid minimum:") for m in _flashes(client))


# ── payroll ─────────────────────────────────────────────────────────────────

def _add_ot(db_engine, emp, day, minutes, pay, status):
    cur = db_engine.cursor()
    cur.execute("INSERT INTO overtime_records (employee_id, date, shift_end, actual_logout, ot_minutes, ot_pay, "
                "status) VALUES (%s,%s,'18:00','20:00',%s,%s,%s)", (emp, day, minutes, encrypt_amount(pay), status))
    db_engine.commit()
    cur.close()


def test_approved_overtime_is_added_to_salary_and_payslip(client, seed_admin, db_engine, pay_month):  # noqa: F811
    emp, year, month = pay_month
    before = _entry(emp, year, month)
    _, _, days = _last_month_working_days()
    _add_ot(db_engine, emp, days[-1], 120, 400, "Approved")
    _add_ot(db_engine, emp, days[-2], 60, 999, "Pending")                    # not approved: not paid
    after = _entry(emp, year, month)
    assert (after["ot_minutes"], after["overtime"]) == (120, 400.0)
    assert after["earned"] == round(before["earned"] + 400, 2)
    _admin_session(client, seed_admin["username"])
    slip = client.get(f"/view_payslip/{emp}/{year}/{month}").get_data(as_text=True)
    assert "Overtime (2h 0m approved)</td><td class=\"num\">Rs. 400.00" in slip
    cur = db_engine.cursor()
    cur.execute("UPDATE company_settings SET ot_pay_in_salary=0")
    db_engine.commit()
    cur.close()
    assert _entry(emp, year, month)["overtime"] == 0.0
