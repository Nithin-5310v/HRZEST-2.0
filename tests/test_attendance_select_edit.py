# -*- coding: utf-8 -*-
"""Editing attendance by selection (owner's request, 2026-12-02).

An employee's month page: tick days (or Working days / Absent days / All)
and set them all at once -- one type, and times when given. Mark
Attendance: tick employees, apply a status and times to them, and Save
sends only their rows.
"""
import datetime

import pytest

from tests.test_admin_views_routes import _admin_session

EMP = "TST001"


def _days(n):
    today = datetime.date.today()
    return [today - datetime.timedelta(days=i) for i in range(1, n + 1)]


def _row(db_engine, day):
    cur = db_engine.cursor()
    cur.execute("SELECT attendance_type, status, login_time, logout_time FROM attendance "
                "WHERE employee_id=%s AND date=%s", (EMP, day))
    row = cur.fetchone()
    cur.close()
    return row


def _flashes(client):
    with client.session_transaction() as sess:
        return [m for _, m in sess.get("_flashes", [])]


def _post(client, days, att_type, **extra):
    today = datetime.date.today()
    return client.post("/correct_attendance_bulk", data={
        "emp_id": EMP, "year": today.year, "month": today.month, "attendance_type": att_type,
        "dates": [d.isoformat() for d in days], **extra})


@pytest.fixture
def admin(client, seed_admin, seed_employee):
    _admin_session(client, seed_admin["username"])
    return client


def test_selected_days_are_set_at_once(admin, db_engine):
    days = _days(3)
    resp = _post(admin, days, "Full Day", login_time="09:00", logout_time="18:00")
    assert resp.status_code == 302 and f"/employee_attendance_detail/{EMP}/" in resp.headers["Location"]
    for day in days:
        att_type, status, login, logout = _row(db_engine, day)
        assert (att_type, status, login, logout) == ("Full Day", "Manual", datetime.time(9, 0), datetime.time(18, 0))
    assert any(m.startswith("Attendance updated: 3 day(s) set to Full Day") for m in _flashes(admin))


def test_absence_clears_times_and_a_working_day_keeps_them(admin, db_engine):
    keep, clear = _days(2)
    cur = db_engine.cursor()
    for day in (keep, clear):
        cur.execute("INSERT INTO attendance (employee_id, date, login_time, logout_time, status, attendance_type) "
                    "VALUES (%s,%s,'09:10','18:20','Login','Full Day')", (EMP, day))
    db_engine.commit()
    cur.close()
    _post(admin, [keep], "Half Day")
    assert _row(db_engine, keep)[0] == "Half Day" and _row(db_engine, keep)[2] == datetime.time(9, 10)
    _post(admin, [clear], "Absent", login_time="09:00", logout_time="18:00")
    assert _row(db_engine, clear) == ("Absent", "Manual", None, None)


def test_future_days_are_ignored(admin, db_engine):
    future = datetime.date.today() + datetime.timedelta(days=2)
    _post(admin, [future], "Full Day")
    assert _row(db_engine, future) is None
    assert any(m.startswith("Attendance not changed. No days selected:") for m in _flashes(admin))


@pytest.mark.parametrize("att_type, reason", [("", "Choose the type:"), ("Party", "Choose the type:")])
def test_a_type_is_required(admin, att_type, reason):
    _post(admin, _days(1), att_type)
    assert any(m.startswith(f"Attendance not changed. {reason}") for m in _flashes(admin))


def test_nobody_below_the_owner_edits_their_own(client, seed_admin, seed_employee, db_engine):
    with client.session_transaction() as sess:
        sess["admin_logged_in"], sess["admin_username"], sess["admin_role"] = True, EMP, "admin_assistant"
        sess["admin_base_type"] = "admin"
    day = _days(1)[0]
    _post(client, [day], "Full Day")
    assert _row(db_engine, day) is None


def test_the_pages_offer_selection(admin):
    today = datetime.date.today()
    html = admin.get(f"/employee_attendance_detail/{EMP}/{today.year}/{today.month}").get_data(as_text=True)
    assert 'id="bulkDayForm"' in html and 'class="day-pick"' in html and "Apply to selected" in html
    html = admin.get("/bulk_mark_attendance").get_data(as_text=True)
    assert 'class="emp-pick"' in html and 'id="pickBar"' in html


def test_mark_attendance_saves_only_the_rows_sent(admin, db_engine, seed_admin):
    """With employees selected the page sends only their rows; the server
    saves exactly the rows it receives."""
    day = _days(1)[0]
    cur = db_engine.cursor()
    cur.execute("INSERT INTO employees (employee_id, name, password) VALUES ('OTHER1', 'Other', 'x')")
    db_engine.commit()
    admin.post("/bulk_mark_attendance", data={"date": day.isoformat(), f"att_{EMP}": "Half Day",
                                              f"login_{EMP}": "10:00", f"logout_{EMP}": "14:00"})
    cur.execute("SELECT employee_id, attendance_type FROM attendance WHERE date=%s ORDER BY 1", (day,))
    assert cur.fetchall() == [(EMP, "Half Day")]
    cur.close()
