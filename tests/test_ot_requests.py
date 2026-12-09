"""Overtime requests (utils/overtime_requests.py): an employee asks for
overtime, Admin or HR approves or rejects it, and only approved overtime is
paid -- the time worked past the shift, never more than the hours asked for."""
import datetime

import pytest

from utils.helpers import encrypt_amount as _pay

EMP = "TST001"


def _admin_session(client, username, role="admin", base="admin"):
    with client.session_transaction() as sess:
        sess["admin_logged_in"] = True
        sess["admin_username"] = username
        sess["admin_role"] = role
        sess["admin_base_type"] = base


def _employee_session(client, emp_id=EMP, name="Test Employee"):
    with client.session_transaction() as sess:
        sess["employee_id"] = emp_id
        sess["employee_name"] = name


def _token(client, seed_employee):
    resp = client.post("/api/employee/login", json={
        "employee_id": seed_employee["employee_id"], "password": seed_employee["password"]})
    return resp.get_json()["token"]


def _row(db_engine, emp_id, day):
    cur = db_engine.cursor()
    cur.execute("SELECT id, status, ot_minutes, requested_minutes, COALESCE(requested_by_employee,0), "
                "employee_reason, decided_by FROM overtime_records WHERE employee_id=%s AND date=%s",
                (emp_id, day))
    row = cur.fetchone()
    cur.close()
    return row


@pytest.fixture(autouse=True)
def _no_mail(monkeypatch):
    import utils.email_utils as eu
    monkeypatch.setattr(eu, "get_email_config", lambda: None)


@pytest.fixture
def clean(db_engine):
    yield
    cur = db_engine.cursor()
    for emp in (EMP, "TST002"):
        cur.execute("DELETE FROM overtime_records WHERE employee_id=%s", (emp,))
        cur.execute("DELETE FROM compoff_balance WHERE employee_id=%s", (emp,))
        cur.execute("DELETE FROM attendance WHERE employee_id=%s", (emp,))
        cur.execute("DELETE FROM notifications WHERE employee_id=%s", (emp,))
    cur.execute("DELETE FROM notifications WHERE recipient_type='admin' AND title='Overtime request'")
    cur.close()


# ── parse_request ───────────────────────────────────────────────────────────

class TestParseRequest:
    TODAY = datetime.date(2026, 12, 5)

    def _parse(self, date, hours="2", reason="Release night"):
        from utils.overtime_requests import parse_request
        return parse_request(date, hours, reason, self.TODAY)

    def test_valid(self):
        assert self._parse("2026-12-06", "2.5") == (datetime.date(2026, 12, 6), 150, "Release night")

    def test_window(self):
        from utils.overtime_requests import RequestError
        assert self._parse("2026-11-28")[0] == datetime.date(2026, 11, 28)        # 7 days back
        assert self._parse("2027-01-04")[0] == datetime.date(2027, 1, 4)          # 30 days ahead
        for bad in ("2026-11-27", "2027-01-05", "not-a-date"):
            with pytest.raises(RequestError):
                self._parse(bad)

    def test_hours_and_reason(self):
        from utils.overtime_requests import RequestError
        for hours in ("0", "0.25", "13", "nan", "inf", "two"):
            with pytest.raises(RequestError, match="Invalid hours"):
                self._parse("2026-12-06", hours)
        # no hours (the app before this change sends none): no cap
        for hours in ("", "  ", None):
            assert self._parse("2026-12-06", hours)[1] is None
        with pytest.raises(RequestError, match="Missing reason"):
            self._parse("2026-12-06", "2", "   ")
        with pytest.raises(RequestError, match="too long"):
            self._parse("2026-12-06", "2", "x" * 501)

    def test_messages_are_type_colon_reason(self):
        from utils.overtime_requests import RequestError
        with pytest.raises(RequestError) as exc:
            self._parse("2026-12-06", "99")
        assert ": " in str(exc.value) and "<" not in str(exc.value)


# ── the employee's request ─────────────────────────────────────────────────

def test_api_request_saves_hours_and_notifies_approvers(client, seed_employee, db_engine, clean):
    day = datetime.date.today() + datetime.timedelta(days=2)
    resp = client.post("/api/employee/request_overtime",
                       json={"date": str(day), "hours": 2, "reason": "Server migration"},
                       headers={"Authorization": f"Bearer {_token(client, seed_employee)}"})
    assert resp.status_code == 200, resp.get_json()
    row = _row(db_engine, EMP, day)
    assert row[1] == "Pending" and row[2] == 0 and row[3] == 120 and row[4] == 1
    assert row[5] == "Server migration"
    cur = db_engine.cursor()
    cur.execute("SELECT message FROM notifications WHERE recipient_type='admin' AND title='Overtime request' "
                "ORDER BY id DESC LIMIT 1")
    assert "2h 0m" in cur.fetchone()[0]
    cur.close()


def test_web_form_request(client, seed_employee, db_engine, clean):
    _employee_session(client)
    day = datetime.date.today()
    resp = client.post("/request_overtime", data={"ot_date": str(day), "ot_hours": "1.5",
                                                  "ot_reason": "Month-end close"})
    assert resp.status_code == 302 and resp.headers["Location"].endswith("#earnings")
    assert _row(db_engine, EMP, day)[3] == 90
    with client.session_transaction() as sess:
        assert sess["ot_form_msg"][0] == "ok"
    page = client.get("/employee_portal")
    html = page.get_data(as_text=True)
    assert "Request overtime" in html and "Month-end close" in html and "Overtime request sent" in html


def test_web_form_error_is_shown(client, seed_employee, db_engine, clean):
    _employee_session(client)
    client.post("/request_overtime", data={"ot_date": str(datetime.date.today()), "ot_hours": "40",
                                           "ot_reason": "x"})
    html = client.get("/employee_portal").get_data(as_text=True)
    assert "Invalid hours: enter between 0.5 and 12 hours." in html


def test_request_attaches_to_found_overtime_and_caps_it(client, seed_employee, db_engine, clean, mocker):
    mocker.patch("utils.overtime.pay_for", return_value=250.0)
    day = datetime.date.today() - datetime.timedelta(days=1)
    cur = db_engine.cursor()
    cur.execute("INSERT INTO overtime_records (employee_id, date, shift_end, actual_logout, ot_minutes, ot_pay, "
                "status) VALUES (%s,%s,'18:00','21:00',180,%s,'Pending')", (EMP, day, _pay(600)))
    cur.close()
    resp = client.post("/api/employee/request_overtime",
                       json={"date": str(day), "hours": 2, "reason": "Stayed for the audit"},
                       headers={"Authorization": f"Bearer {_token(client, seed_employee)}"})
    assert resp.status_code == 200
    row = _row(db_engine, EMP, day)
    assert row[2] == 120 and row[3] == 120 and row[4] == 1 and row[5] == "Stayed for the audit"


def test_request_without_hours_from_the_older_app(client, seed_employee, db_engine, clean):
    """The app before this change sends only a date and a reason: accepted,
    no cap, still Pending -- also on a day the attendance scan already found."""
    day = datetime.date.today() - datetime.timedelta(days=1)
    cur = db_engine.cursor()
    cur.execute("INSERT INTO overtime_records (employee_id, date, shift_end, actual_logout, ot_minutes, ot_pay, "
                "status) VALUES (%s,%s,'18:00','21:00',180,%s,'Pending')", (EMP, day, _pay(600)))
    cur.close()
    headers = {"Authorization": f"Bearer {_token(client, seed_employee)}"}
    resp = client.post("/api/employee/request_overtime", json={"date": str(day), "reason": "Old app"},
                       headers=headers)
    assert resp.status_code == 200, resp.get_json()
    row = _row(db_engine, EMP, day)
    assert row[1] == "Pending" and row[2] == 180 and row[3] is None and row[4] == 1
    ahead = datetime.date.today() + datetime.timedelta(days=3)
    assert client.post("/api/employee/request_overtime", json={"date": str(ahead), "reason": "Old app, ahead"},
                       headers=headers).status_code == 200
    assert _row(db_engine, EMP, ahead)[3] is None
    cur = db_engine.cursor()
    cur.execute("SELECT message FROM notifications WHERE recipient_type='admin' AND title='Overtime request' "
                "ORDER BY id DESC LIMIT 1")
    msg = cur.fetchone()[0]
    cur.close()
    assert "asked for overtime on" in msg and "0m" not in msg


def test_second_request_and_decided_day_refused(client, seed_employee, db_engine, clean):
    token = _token(client, seed_employee)
    day = datetime.date.today()
    body = {"date": str(day), "hours": 1, "reason": "First"}
    assert client.post("/api/employee/request_overtime", json=body,
                       headers={"Authorization": f"Bearer {token}"}).status_code == 200
    again = client.post("/api/employee/request_overtime", json=body, headers={"Authorization": f"Bearer {token}"})
    assert again.status_code == 400 and again.get_json()["msg"].startswith("Already requested:")

    other = day - datetime.timedelta(days=2)
    cur = db_engine.cursor()
    cur.execute("INSERT INTO overtime_records (employee_id, date, shift_end, actual_logout, ot_minutes, ot_pay, "
                "status) VALUES (%s,%s,'18:00','20:00',120,%s,'Rejected')", (EMP, other, _pay(0)))
    cur.close()
    resp = client.post("/api/employee/request_overtime", json={**body, "date": str(other)},
                       headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 400 and resp.get_json()["msg"].startswith("Already decided:")


# ── the decision ────────────────────────────────────────────────────────────

def _pending_request(db_engine, emp_id=EMP, minutes=0, requested=120, day=None):
    day = day or datetime.date.today()
    cur = db_engine.cursor()
    cur.execute("INSERT INTO overtime_records (employee_id, date, shift_end, actual_logout, ot_minutes, ot_pay, "
                "status, requested_by_employee, employee_reason, requested_minutes) "
                "VALUES (%s,%s,'18:00','18:00',%s,%s,'Pending',1,'Launch',%s) RETURNING id",
                (emp_id, day, minutes, _pay(0), requested))
    oid = cur.fetchone()[0]
    cur.close()
    return oid


def test_approve_records_who_and_tells_the_employee(client, seed_admin, seed_employee, db_engine, clean):
    oid = _pending_request(db_engine, minutes=150)
    _admin_session(client, seed_admin["username"])
    resp = client.post(f"/overtime_action/{oid}", data={"action": "approve"})
    assert resp.status_code == 302
    row = _row(db_engine, EMP, datetime.date.today())
    assert row[1] == "Approved" and row[6] == seed_admin["username"]
    cur = db_engine.cursor()
    cur.execute("SELECT title, message FROM notifications WHERE recipient_type='employee' AND employee_id=%s "
                "ORDER BY id DESC LIMIT 1", (EMP,))
    title, message = cur.fetchone()
    assert title == "Overtime approved" and "2h 30m" in message
    cur.execute("SELECT earned_minutes FROM compoff_balance WHERE employee_id=%s", (EMP,))
    assert cur.fetchone()[0] == 150

    # Approving again changes nothing and credits nothing twice.
    resp = client.post(f"/overtime_action/{oid}", data={"action": "approve"}, follow_redirects=True)
    assert b"Already approved" in resp.data
    cur.execute("SELECT earned_minutes FROM compoff_balance WHERE employee_id=%s", (EMP,))
    assert cur.fetchone()[0] == 150
    cur.close()


def test_api_decision_twice_is_409(client, seed_admin, seed_employee, db_engine, clean):
    oid = _pending_request(db_engine)
    login = client.post("/api/login", json={"username": seed_admin["username"], "password": seed_admin["password"]})
    headers = {"Authorization": f"Bearer {login.get_json()['token']}"}
    first = client.post(f"/api/overtime/{oid}/action", json={"action": "reject", "notes": "Not needed"},
                        headers=headers)
    assert first.status_code == 200 and first.get_json()["status"] == "Rejected"
    again = client.post(f"/api/overtime/{oid}/action", json={"action": "reject"}, headers=headers)
    assert again.status_code == 409
    cur = db_engine.cursor()
    cur.execute("SELECT message FROM notifications WHERE recipient_type='employee' AND employee_id=%s "
                "ORDER BY id DESC LIMIT 1", (EMP,))
    assert "Not needed" in cur.fetchone()[0]
    cur.close()
    listing = client.get("/api/overtime", headers=headers).get_json()["overtime"]
    mine = [r for r in listing if r["id"] == oid][0]
    assert mine["self_requested"] is True and mine["reason"] == "Launch" and mine["requested_minutes"] == 120


def test_hr_with_overtime_access_can_approve(client, seed_hr_admin, seed_assigned_employee, db_engine, clean):
    cur = db_engine.cursor()
    cur.execute("INSERT INTO role_permissions (role_key, module, access) VALUES ('hr','overtime','edit') "
                "ON CONFLICT (role_key, module) DO UPDATE SET access=EXCLUDED.access")
    cur.close()
    oid = _pending_request(db_engine, emp_id="TST002")
    _admin_session(client, seed_hr_admin["username"], role="hr", base="hr")
    resp = client.post(f"/overtime_action/{oid}", data={"action": "approve"})
    assert resp.status_code == 302
    assert _row(db_engine, "TST002", datetime.date.today())[1] == "Approved"


def test_admin_page_shows_the_request(client, seed_admin, seed_employee, db_engine, clean):
    _pending_request(db_engine)
    _admin_session(client, seed_admin["username"])
    html = client.get("/overtime").get_data(as_text=True)
    assert "Requested by employee" in html and "Launch" in html and "asked 2h 0m" in html
    assert "Not worked yet" in html


def test_pending_badge_counts_and_refreshes(client, seed_admin, seed_employee, db_engine, clean):
    from utils.helpers import get_pending_overtime_count, invalidate_pending_counts_cache
    invalidate_pending_counts_cache()
    before = get_pending_overtime_count()
    _pending_request(db_engine)
    invalidate_pending_counts_cache()
    assert get_pending_overtime_count() == before + 1
    _admin_session(client, seed_admin["username"])
    html = client.get("/overtime").get_data(as_text=True)
    assert f'OT &amp; Comp-off<span class="badge-count">{before + 1}</span>' in html


# ── paid only when approved, up to the hours asked for ─────────────────────

def _worked_day(db_engine, day, worked):
    cur = db_engine.cursor()
    cur.execute("INSERT INTO attendance (employee_id, date, login_time, worked_minutes) VALUES (%s,%s,'09:00',%s) "
                "ON CONFLICT (employee_id, date) DO UPDATE SET worked_minutes=EXCLUDED.worked_minutes",
                (EMP, day, worked))
    cur.close()


@pytest.fixture
def day_shift(mocker):
    mocker.patch("utils.overtime.employee_shift", return_value=(datetime.time(9, 0), datetime.time(18, 0)))
    mocker.patch("utils.overtime.salary_per_day", return_value=900.0)


def test_approved_before_worked_is_filled_in_at_checkout_capped(seed_employee, db_engine, clean, day_shift):
    from database import get_db_connection
    from utils.attendance_utils import _record_overtime
    day = datetime.date.today()
    oid = _pending_request(db_engine, requested=120, day=day)
    cur = db_engine.cursor()
    cur.execute("UPDATE overtime_records SET status='Approved' WHERE id=%s", (oid,))
    _worked_day(db_engine, day, 540 + 180)                       # 3 h past the shift
    found = _record_overtime(cur, EMP, day, datetime.time(21, 0), {"min_minutes": 60, "multiplier": 1.0})
    assert found == 120             # a request is paid for the time inside its window: 18:00 + 2 h
    db = get_db_connection()                                    # the app's connection decrypts ot_pay
    app_cur = db.cursor()
    app_cur.execute("SELECT status, ot_minutes, ot_pay FROM overtime_records WHERE id=%s", (oid,))
    status, minutes, pay = app_cur.fetchone()
    app_cur.close()
    db.close()
    assert status == "Approved" and minutes == 120                # capped at the 2 h asked for
    assert float(pay) == 200.0                                   # Rs.100 an hour x 2 h
    cur.execute("SELECT earned_minutes FROM compoff_balance WHERE employee_id=%s", (EMP,))
    assert cur.fetchone()[0] == 120
    cur.close()


def test_rejected_request_is_not_filled_in(seed_employee, db_engine, clean, day_shift):
    from utils.attendance_utils import _record_overtime
    day = datetime.date.today()
    oid = _pending_request(db_engine, day=day)
    cur = db_engine.cursor()
    cur.execute("UPDATE overtime_records SET status='Rejected' WHERE id=%s", (oid,))
    _worked_day(db_engine, day, 540 + 180)
    _record_overtime(cur, EMP, day, datetime.time(21, 0), {"min_minutes": 60, "multiplier": 1.0})
    cur.execute("SELECT ot_minutes FROM overtime_records WHERE id=%s", (oid,))
    assert cur.fetchone()[0] == 0
    cur.close()


def test_found_overtime_without_request_stays_pending(seed_employee, db_engine, clean, day_shift):
    from utils.attendance_utils import _record_overtime
    day = datetime.date.today()
    _worked_day(db_engine, day, 540 + 90)
    cur = db_engine.cursor()
    assert _record_overtime(cur, EMP, day, datetime.time(19, 30), {"min_minutes": 60, "multiplier": 1.0}) == 90
    cur.close()
    row = _row(db_engine, EMP, day)
    assert row[1] == "Pending" and row[2] == 90 and row[3] is None


def test_earnings_tabs_can_show_the_overtime_form(client, seed_employee):
    """The Overtime and Incentives panels start hidden by the .u-d-none class,
    so the tab switch has to toggle that class -- clearing an inline style
    left them hidden (static/js/employee-portal.js switchEarningsTab)."""
    import pathlib
    with client.session_transaction() as sess:
        sess["employee_id"] = seed_employee["employee_id"]
        sess["employee_name"] = seed_employee["name"]
    html = client.get("/employee_portal").get_data(as_text=True)
    assert 'class="u-d-none" id="epanel-overtime"' in html and 'id="ot-request-form"' in html
    js = (pathlib.Path(__file__).resolve().parent.parent / "static/js/employee-portal.js").read_text(encoding="utf-8")
    body = js[js.index("function switchEarningsTab"):]
    body = body[:body.index("\n      }\n")]
    assert "classList.toggle('u-d-none'" in body
