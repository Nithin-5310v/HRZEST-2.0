# -*- coding: utf-8 -*-
"""The attendance button says what it will do (30 Nov 2026): "Check In" for a
login (and the re-login after checking out), "Check Out" for a logout.

The server still decides the action (first punch = login, second = logout,
a punch after that = re-login); the button only names it, from
portal.py's att_next. The shared kiosk keeps its "Start Scanner" button --
it doesn't know who is scanning -- but its result now reads "Check-In
Recorded" / "Check-Out Recorded", and a re-login is no longer shown as a
logout there or in the portal.
"""
import datetime
import os
import re

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _employee_session(client, emp_id):
    with client.session_transaction() as sess:
        sess["employee_logged_in"] = True
        sess["employee_id"] = emp_id


def _set_today(db_engine, emp_id, login=None, logout=None):
    cur = db_engine.cursor()
    cur.execute("DELETE FROM attendance WHERE employee_id=%s AND date=%s", (emp_id, datetime.date.today()))
    if login:
        cur.execute("INSERT INTO attendance (employee_id, date, login_time, logout_time, status) "
                    "VALUES (%s,%s,%s,%s,%s)", (emp_id, datetime.date.today(), login, logout, "Full Day Login"))
    cur.close()


def _portal(client):
    resp = client.get("/employee_portal")
    assert resp.status_code == 200
    return resp.get_data(as_text=True)


def _next_action(html):
    match = re.search(r'id="wfhScanModal" data-att-next="(in|out)"', html)
    assert match, "the check-in window carries data-att-next"
    return match.group(1)


@pytest.mark.parametrize("login, logout, expected, label", [
    (None, None, "in", "Check In"),                                   # not checked in yet
    (datetime.time(9, 2), None, "out", "Check Out"),                  # checked in
    (datetime.time(9, 2), datetime.time(18, 5), "in", "Check In"),    # checked out: next is a re-login
])
def test_portal_button_names_the_next_action(client, db_engine, seed_employee, login, logout, expected, label):
    emp_id = seed_employee["employee_id"]
    _set_today(db_engine, emp_id, login, logout)
    _employee_session(client, emp_id)
    html = _portal(client)
    assert _next_action(html) == expected
    assert f"<span data-att-label>{label}</span>" in html
    assert "Mark Attendance" not in html and "Start Attendance Check-In" not in html


def test_portal_script_flips_the_buttons_after_each_punch():
    src = open(os.path.join(ROOT, "static", "js", "employee-portal.js"), encoding="utf-8").read()
    assert "function setAttNext(next)" in src
    assert 'setAttNext(checkedOut ? "in" : "out")' in src
    assert '"📍 Checked In Again ✅"' in src and "Logout Recorded" not in src


def test_kiosk_result_uses_check_in_out_and_handles_relogin():
    src = open(os.path.join(ROOT, "templates", "index.html"), encoding="utf-8").read()
    assert 'result.type === "login" || result.type === "relogin"' in src
    assert "Check-In Recorded ✅" in src and "Check-Out Recorded ✅" in src
    assert "Login Recorded" not in src and "Logout Recorded" not in src
    assert "Start Scanner" in src   # the shared kiosk keeps one start button


@pytest.mark.parametrize("path", [
    "mobile/src/components/employee/EmployeeAttendanceCard.js",
    "mobile/src/components/attendance/AttendanceStatusCard.js",
    "mobile/src/components/employee/EmployeeHeroCard.js",
])
def test_mobile_buttons_say_check_in_or_check_out(path):
    src = open(os.path.join(ROOT, *path.split("/")), encoding="utf-8").read()
    assert '"Check Out"' in src and '"Check In"' in src
    for old in ("Re-Login / Punch In", "Re-Login / Start Session", "Mark Attendance / Check In",
                "Check Out Shift", "Tap to Check In", "Currently Checked In"):
        assert old not in src, old
