"""The working day's end, automatic check-out and overtime check-in
(utils/workday.py; owner's rules, 2026-12-05):

- a late login that works the whole shift length is a Full Day;
- nobody stays checked in past the day's end: 15 minutes after it they are
  checked out and the day's end is saved;
- checking in again after the day needs an overtime request approved by the
  employee's assigned HR (or an Administrator), for a From-To time; the time
  worked inside that window is what is paid.
"""
import datetime

import pytest
import pytz

from tests.conftest import TEST_OFFICE, mock_package

EMP = "TST001"
HR = "TSTHR9"
TZ = pytz.timezone("Asia/Kolkata")
T = datetime.time


def _t(hh, mm=0):
    return T(hh, mm)


# ── pure helpers ────────────────────────────────────────────────────────────

class TestDayEnd:
    DAY = datetime.date(2026, 12, 7)

    def _end(self, login, status, start=_t(9), end=_t(18)):
        from utils.workday import day_end
        return day_end(self.DAY, login, status, start, end)

    def test_on_time_ends_at_the_shift_end(self):
        assert self._end(_t(9, 5), "Full Day Login").time() == _t(18)

    def test_late_login_ends_a_shift_length_after_check_in(self):
        assert self._end(_t(9, 40), "Late Login").time() == _t(18, 40)

    def test_half_day_login_keeps_the_shift_end(self):
        assert self._end(_t(13, 30), "Half Day Login").time() == _t(18)

    def test_overnight_shift_ends_the_next_morning(self):
        end = self._end(_t(22), "Full Day Login", start=_t(22), end=_t(6))
        assert end == datetime.datetime(2026, 12, 8, 6, 0)

    def test_stored_text_times_with_fractions_are_read(self):
        assert self._end("09:40:12.345678", "Late Login").time() == T(18, 40, 12)


class TestRequestWindow:
    DAY = datetime.date(2026, 12, 7)
    END = datetime.datetime(2026, 12, 7, 18, 0)

    def _window(self, start, end, minutes=None, by_employee=1):
        from utils.workday import request_window
        return request_window(self.DAY, start, end, minutes, by_employee, self.END, _t(9), _t(18))

    def test_from_to(self):
        start, end = self._window(_t(18, 30), _t(20, 30))
        assert (start.time(), end.time()) == (_t(18, 30), _t(20, 30))

    def test_end_before_start_runs_past_midnight(self):
        start, end = self._window(_t(22), _t(1))
        assert end - start == datetime.timedelta(hours=3) and end.date() == datetime.date(2026, 12, 8)

    def test_hours_only_from_the_older_app_starts_at_the_day_end(self):
        start, end = self._window(None, None, 120)
        assert (start, end) == (self.END, self.END + datetime.timedelta(hours=2))

    def test_overtime_the_scan_found_has_no_window(self):
        assert self._window(None, None, None, by_employee=0) is None


class TestSessionEnd:
    DAY = datetime.date(2026, 12, 7)
    END = datetime.datetime(2026, 12, 7, 18, 0)

    def _win(self, a, b):
        return (datetime.datetime.combine(self.DAY, a), datetime.datetime.combine(self.DAY, b))

    def test_without_overtime_the_day_end(self):
        from utils.workday import session_end
        assert session_end(self.DAY, None, self.END, None) == self.END

    def test_window_straight_after_the_day_runs_on(self):
        from utils.workday import session_end
        win = self._win(_t(18, 10), _t(20))
        assert session_end(self.DAY, None, self.END, win) == win[1]

    def test_later_window_needs_a_new_check_in(self):
        from utils.workday import is_overtime_session, session_end
        win = self._win(_t(19), _t(21))
        assert session_end(self.DAY, None, self.END, win) == self.END
        assert is_overtime_session(self.DAY, _t(18, 45), self.END, win)            # 15 min before 19:00
        assert session_end(self.DAY, _t(18, 45), self.END, win) == win[1]
        assert not is_overtime_session(self.DAY, _t(14), self.END, win)            # back from a break


class TestFullHoursAfterLateLogin:
    def test_late_login_with_the_whole_shift_is_a_full_day(self):
        from utils.attendance_utils import classify_by_worked_minutes
        assert classify_by_worked_minutes("Late Login", 540, _t(9), _t(18)) == "Full Day"
        assert classify_by_worked_minutes("Late Login", 520, _t(9), _t(18)) == "Late - Full Day"
        assert classify_by_worked_minutes("Full Day Login", 520, _t(9), _t(18)) == "Full Day"


class TestParseWindow:
    def _parse(self, start, end):
        from utils.overtime_requests import parse_window
        return parse_window(start, end)

    def test_valid_and_overnight(self):
        assert self._parse("18:30", "20:30") == (_t(18, 30), _t(20, 30), 120)
        assert self._parse("22:00", "01:00")[2] == 180

    def test_none_given_is_the_older_app(self):
        assert self._parse("", None) == (None, None, None)

    def test_refusals_are_type_colon_reason(self):
        from utils.overtime_requests import RequestError
        for start, end, prefix in (("18:30", "", "Missing time"), ("6.30pm", "20:00", "Invalid time"),
                                   ("18:00", "18:15", "Invalid time"), ("08:00", "21:00", "Invalid time")):
            with pytest.raises(RequestError, match=f"^{prefix}: "):
                self._parse(start, end)


# ── the database side ───────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def _no_mail(monkeypatch):
    import utils.email_utils as eu
    monkeypatch.setattr(eu, "get_email_config", lambda: None)


@pytest.fixture
def day_shift(db_engine, seed_employee):
    """seed_employee on a 09:00-13:00-18:00 shift; everything this file
    writes is removed afterwards."""
    cur = db_engine.cursor()
    cur.execute("INSERT INTO shifts (name, start_time, half_time, end_time) "
                "VALUES ('OTW Day Shift', '09:00', '13:00', '18:00') RETURNING id")
    shift_id = cur.fetchone()[0]
    cur.execute("UPDATE employees SET shift_id=%s, assigned_hr_username=NULL WHERE employee_id=%s",
                (shift_id, EMP))
    yield shift_id
    cur.execute("UPDATE employees SET shift_id=NULL, assigned_hr_username=NULL WHERE employee_id=%s", (EMP,))
    for table in ("overtime_records", "attendance", "compoff_balance"):
        cur.execute(f"DELETE FROM {table} WHERE employee_id=%s", (EMP,))  # nosec B608 -- fixed names
    cur.execute("DELETE FROM notifications WHERE title='Overtime request'")
    cur.execute("DELETE FROM employees WHERE employee_id=%s", (HR,))
    cur.execute("DELETE FROM admin_users WHERE username=%s", (HR,))
    cur.execute("DELETE FROM shifts WHERE id=%s", (shift_id,))
    cur.close()


@pytest.fixture
def clock(mocker):
    """The employee check-in routes' clock: set clock["now"] = (hh, mm)."""
    today = datetime.datetime.now(TZ).date()
    state = {"today": today, "now": (12, 0)}

    def _now():
        hh, mm = state["now"]
        return TZ.localize(datetime.datetime.combine(today, T(hh, mm)))
    mock_package(mocker, "blueprints.employee_portal", "company_now", side_effect=_now)
    return state


def _token(client, seed_employee):
    return client.post("/api/employee/login", json={
        "employee_id": seed_employee["employee_id"], "password": seed_employee["password"]}).get_json()["token"]


def _punch(client, token):
    return client.post("/api/employee/checkin", json=TEST_OFFICE, headers={"Authorization": f"Bearer {token}"})


def _day_row(db_engine, day, login, logout, status="Full Day Login", worked=540, att_type="Full Day",
             relogin=None):
    cur = db_engine.cursor()
    cur.execute("DELETE FROM attendance WHERE employee_id=%s AND date=%s", (EMP, day))
    cur.execute("INSERT INTO attendance (employee_id, date, login_time, logout_time, status, logout_status, "
                "attendance_type, worked_minutes, last_relogin) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (EMP, day, login, logout, status, "Completed" if logout else None,
                 att_type if logout else None, worked, relogin))
    cur.close()


def _approved(db_engine, day, start, end, status="Approved"):
    from utils.helpers import encrypt_amount
    cur = db_engine.cursor()
    minutes = ((end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)) % 1440
    cur.execute("INSERT INTO overtime_records (employee_id, date, shift_end, actual_logout, ot_minutes, ot_pay, "
                "status, requested_by_employee, employee_reason, requested_minutes, requested_start, requested_end) "
                "VALUES (%s,%s,'18:00','18:00',0,%s,%s,1,'Release',%s,%s,%s) RETURNING id",
                (EMP, day, encrypt_amount(0), status, minutes, start, end))
    oid = cur.fetchone()[0]
    cur.close()
    return oid


def _att(db_engine, day):
    cur = db_engine.cursor()
    cur.execute("SELECT logout_time, attendance_type, worked_minutes, COALESCE(auto_logout, 0), logout_status "
                "FROM attendance WHERE employee_id=%s AND date=%s", (EMP, day))
    row = cur.fetchone()
    cur.close()
    return row


@pytest.mark.usefixtures("app_gps_checkin_on")     # the location-only app check-in
class TestCheckInAgain:
    def test_during_the_day_it_is_allowed(self, client, seed_employee, db_engine, day_shift, clock):
        _day_row(db_engine, clock["today"], "09:00", "13:00", worked=240)
        clock["now"] = (14, 0)
        resp = _punch(client, _token(client, seed_employee))
        assert resp.status_code == 200 and resp.get_json()["action"] == "relogin"

    def test_after_the_day_without_approval_it_is_refused(
            self, client, seed_employee, db_engine, day_shift, clock):
        _day_row(db_engine, clock["today"], "09:00", "18:00")
        clock["now"] = (18, 30)
        resp = _punch(client, _token(client, seed_employee))
        assert resp.status_code == 403
        body = resp.get_json()
        assert body["code"] == "ot_not_approved"
        assert body["msg"] == ("Overtime not approved: your working day ended at 18:00. Ask your Administrator "
                               "to approve an overtime request for today before checking in again.")
        assert _att(db_engine, clock["today"])[0] is not None           # still checked out

    def test_a_pending_request_is_not_enough(self, client, seed_employee, db_engine, day_shift, clock):
        _day_row(db_engine, clock["today"], "09:00", "18:00")
        _approved(db_engine, clock["today"], _t(18, 30), _t(20, 30), status="Pending")
        clock["now"] = (18, 30)
        assert _punch(client, _token(client, seed_employee)).status_code == 403

    def test_late_comer_day_ends_later(self, client, seed_employee, db_engine, day_shift, clock):
        _day_row(db_engine, clock["today"], "09:40", "18:00", status="Late Login", worked=500,
                 att_type="Late - Full Day")
        clock["now"] = (18, 20)                                        # before 18:40: still the day
        assert _punch(client, _token(client, seed_employee)).get_json()["action"] == "relogin"

    def test_approved_window_opens_15_minutes_early_and_closes_at_its_end(
            self, client, seed_employee, db_engine, day_shift, clock):
        _day_row(db_engine, clock["today"], "09:00", "18:00")
        _approved(db_engine, clock["today"], _t(18, 30), _t(20, 30))
        token = _token(client, seed_employee)
        clock["now"] = (18, 10)
        resp = _punch(client, token)
        assert resp.status_code == 403
        assert resp.get_json()["msg"] == ("Too early for overtime: your approved overtime starts at 18:30. "
                                          "You can check in from 18:15.")
        clock["now"] = (20, 40)
        assert _punch(client, token).get_json()["msg"] == "Overtime over: your approved overtime ended at 20:30."
        clock["now"] = (18, 20)
        assert _punch(client, token).get_json()["action"] == "relogin"

    def test_overtime_checkout_late_saves_the_window_end_and_pays_the_window(
            self, client, seed_employee, db_engine, day_shift, clock):
        day = clock["today"]
        _day_row(db_engine, day, "09:00", "18:00")
        oid = _approved(db_engine, day, _t(18, 30), _t(20, 30))
        token = _token(client, seed_employee)
        clock["now"] = (18, 20)
        assert _punch(client, token).get_json()["action"] == "relogin"
        clock["now"] = (21, 5)                                         # forgot: 35 min past 20:30
        body = _punch(client, token).get_json()
        assert body["action"] == "logout" and body["time"] == "20:30:00"
        assert body["msg"] == "Checked out at 20:30: your working day (or approved overtime) ended then."
        logout, att_type, worked, auto, _status = _att(db_engine, day)
        assert logout == T(20, 30) and att_type == "Full Day" and auto == 1
        assert worked == 540 + 130                                     # 18:20 -> 20:30 on top of the day
        cur = db_engine.cursor()
        cur.execute("SELECT ot_minutes, status FROM overtime_records WHERE id=%s", (oid,))
        assert cur.fetchone() == (120, "Approved")                     # 18:30 -> 20:30, inside the window
        cur.close()


@pytest.mark.usefixtures("app_gps_checkin_on")
class TestCheckOut:
    def test_late_comer_who_works_the_whole_shift_gets_a_full_day(
            self, client, seed_employee, db_engine, day_shift, clock):
        token = _token(client, seed_employee)
        clock["now"] = (9, 40)
        assert _punch(client, token).get_json()["status"] == "Late Login"
        clock["now"] = (18, 40)
        body = _punch(client, token).get_json()
        assert body["att_type"] == "Full Day" and "msg" not in body

    def test_late_comer_who_leaves_at_the_shift_end_stays_late(
            self, client, seed_employee, db_engine, day_shift, clock):
        token = _token(client, seed_employee)
        clock["now"] = (9, 40)
        _punch(client, token)
        clock["now"] = (18, 0)
        assert _punch(client, token).get_json()["att_type"] == "Late - Full Day"

    def test_a_checkout_15_minutes_after_the_day_saves_the_day_end(
            self, client, seed_employee, db_engine, day_shift, clock):
        token = _token(client, seed_employee)
        clock["now"] = (9, 0)
        _punch(client, token)
        clock["now"] = (18, 14)                                        # inside the 15 minutes: as punched
        body = _punch(client, token).get_json()
        assert body["time"] == "18:14:00" and "msg" not in body
        _day_row(db_engine, clock["today"], "09:00", None, worked=0)
        clock["now"] = (19, 30)                                        # past them: the day's end
        body = _punch(client, token).get_json()
        assert body["time"] == "18:00:00" and body["msg"].startswith("Checked out at 18:00:")
        cur = db_engine.cursor()
        cur.execute("SELECT COUNT(*) FROM overtime_records WHERE employee_id=%s", (EMP,))
        assert cur.fetchone()[0] == 0                                  # no overtime without approval
        cur.close()


class TestAutoLogout:
    def _run(self, hh, mm, today):
        from database import get_db_connection
        from utils.workday import auto_logout_tenant
        db = get_db_connection()
        cur = db.cursor(buffered=True)
        try:
            return auto_logout_tenant(cur, db, TZ.localize(datetime.datetime.combine(today, T(hh, mm))))
        finally:
            cur.close()
            db.close()

    def test_on_time_closed_at_18_15_saving_18_00(self, db_engine, seed_employee, day_shift):
        today = datetime.datetime.now(TZ).date()
        _day_row(db_engine, today, "09:00", None, worked=0)
        assert EMP not in [c[0] for c in self._run(18, 10, today)]
        assert _att(db_engine, today)[0] is None
        assert (EMP, today, T(18, 0)) in self._run(18, 15, today)
        logout, att_type, worked, auto, status = _att(db_engine, today)
        assert (logout, att_type, worked, auto, status) == (T(18, 0), "Full Day", 540, 1, "Completed")

    def test_late_comer_closed_at_18_55_saving_18_40(self, db_engine, seed_employee, day_shift):
        today = datetime.datetime.now(TZ).date()
        _day_row(db_engine, today, "09:40", None, status="Late Login", worked=0)
        assert EMP not in [c[0] for c in self._run(18, 50, today)]
        assert (EMP, today, T(18, 40)) in self._run(18, 55, today)
        assert _att(db_engine, today)[1] == "Full Day"

    def test_approved_overtime_runs_to_its_end(self, db_engine, seed_employee, day_shift):
        today = datetime.datetime.now(TZ).date()
        _day_row(db_engine, today, "09:00", None, worked=0)
        _approved(db_engine, today, _t(18, 0), _t(20, 0))              # straight after the day
        assert EMP not in [c[0] for c in self._run(18, 30, today)]
        assert (EMP, today, T(20, 0)) in self._run(20, 15, today)
        cur = db_engine.cursor()
        cur.execute("SELECT ot_minutes FROM overtime_records WHERE employee_id=%s AND date=%s", (EMP, today))
        assert cur.fetchone()[0] == 120
        cur.close()

    def test_a_first_check_in_after_the_day_is_closed_at_that_time(self, db_engine, seed_employee, day_shift):
        today = datetime.datetime.now(TZ).date()
        _day_row(db_engine, today, "19:00", None, status="Half Day Login", worked=0)
        assert (EMP, today, T(19, 0)) in self._run(19, 5, today)
        assert _att(db_engine, today)[2] == 0                          # no time worked without approval

    def test_yesterdays_forgotten_checkout_is_closed_too(self, db_engine, seed_employee, day_shift):
        today = datetime.datetime.now(TZ).date()
        yesterday = today - datetime.timedelta(days=1)
        _day_row(db_engine, yesterday, "09:00", None, worked=0)
        assert (EMP, yesterday, T(18, 0)) in self._run(0, 5, today)


# ── who the request goes to, and who may decide it ─────────────────────────

@pytest.fixture
def assigned_hr(db_engine, day_shift):
    cur = db_engine.cursor()
    cur.execute("INSERT INTO employees (employee_id, name, email, password, force_pin_change) "
                "VALUES (%s, 'Priya HR', '', 'x', 0) ON CONFLICT (employee_id) DO NOTHING", (HR,))
    cur.execute("UPDATE employees SET assigned_hr_username=%s WHERE employee_id=%s", (HR, EMP))
    cur.close()
    return HR


class TestApprover:
    def test_label_names_the_assigned_hr_or_the_administrator(self, db_engine, day_shift):
        from database import get_db_connection
        from utils.overtime_requests import approver_for
        db = get_db_connection()
        cur = db.cursor()
        assert approver_for(cur, EMP) == (None, "your Administrator")
        cur.execute("INSERT INTO employees (employee_id, name, email, password, force_pin_change) "
                    "VALUES (%s, 'Priya HR', '', 'x', 0)", (HR,))
        cur.execute("UPDATE employees SET assigned_hr_username=%s WHERE employee_id=%s", (HR, EMP))
        db.commit()
        assert approver_for(cur, EMP) == (HR, f"Priya HR ({HR})")
        cur.close()
        db.close()

    def test_request_goes_only_to_the_assigned_hr(self, client, seed_employee, db_engine, assigned_hr):
        day = datetime.date.today() + datetime.timedelta(days=1)
        resp = client.post("/api/employee/request_overtime",
                           json={"date": str(day), "start": "18:30", "end": "20:30", "reason": "Release"},
                           headers={"Authorization": f"Bearer {_token(client, seed_employee)}"})
        assert resp.status_code == 200, resp.get_json()
        body = resp.get_json()
        assert body["approver"] == f"Priya HR ({HR})"
        assert body["msg"] == f"Overtime request sent to Priya HR ({HR}). Only approved overtime is paid."
        cur = db_engine.cursor()
        cur.execute("SELECT requested_start, requested_end, requested_minutes, status FROM overtime_records "
                    "WHERE employee_id=%s AND date=%s", (EMP, day))
        assert cur.fetchone() == (T(18, 30), T(20, 30), 120, "Pending")
        cur.execute("SELECT recipient_type, employee_id, message FROM notifications WHERE title='Overtime request'")
        notes = cur.fetchall()
        cur.close()
        assert len(notes) == 1 and notes[0][:2] == ("employee", HR)
        assert "overtime 18:30-20:30" in notes[0][2]

    def test_without_hr_it_goes_to_the_administrators(self, client, seed_employee, db_engine, day_shift):
        day = datetime.date.today() + datetime.timedelta(days=1)
        resp = client.post("/api/employee/request_overtime",
                           json={"date": str(day), "start": "18:00", "end": "19:00", "reason": "Release"},
                           headers={"Authorization": f"Bearer {_token(client, seed_employee)}"})
        assert resp.get_json()["approver"] == "your Administrator"
        cur = db_engine.cursor()
        cur.execute("SELECT recipient_type FROM notifications WHERE title='Overtime request'")
        assert cur.fetchall() == [("admin",)]
        cur.close()

    def test_window_must_start_after_the_shift(self, client, seed_employee, db_engine, day_shift):
        resp = client.post("/api/employee/request_overtime",
                           json={"date": str(datetime.date.today()), "start": "17:00", "end": "19:00",
                                 "reason": "Release"},
                           headers={"Authorization": f"Bearer {_token(client, seed_employee)}"})
        assert resp.status_code == 400
        assert resp.get_json()["msg"] == "Invalid time: overtime starts at or after your shift ends at 18:00."

    def test_web_form_shows_whom_it_goes_to(self, client, seed_employee, db_engine, assigned_hr):
        with client.session_transaction() as sess:
            sess["employee_id"] = EMP
            sess["employee_name"] = "Test Employee"
        html = client.get("/employee_portal").get_data(as_text=True)
        assert f"Goes to: <strong>Priya HR ({HR})</strong>" in html
        assert 'name="ot_start" value="18:00"' in html and 'name="ot_end" value="20:00"' in html
        resp = client.post("/request_overtime", data={"ot_date": str(datetime.date.today()), "ot_start": "18:00",
                                                      "ot_end": "19:30", "ot_reason": "Month-end"})
        assert resp.status_code == 302
        html = client.get("/employee_portal").get_data(as_text=True)
        assert f"Overtime request sent to Priya HR ({HR})." in html and "asked 18:00-19:30" in html


class TestWhoDecides:
    def _refusal(self, mocker, actor, role, requested=True):
        from database import get_db_connection
        from utils.overtime_requests import decision_refusal
        mocker.patch("utils.helpers.scoping.admin_actor", return_value=(actor, role))
        db = get_db_connection()
        cur = db.cursor()
        try:
            return decision_refusal(cur, EMP, requested)
        finally:
            cur.close()
            db.close()

    def test_assigned_hr_and_administrator_may_decide(self, mocker, assigned_hr):
        assert self._refusal(mocker, HR, "hr") is None
        assert self._refusal(mocker, "owner", "admin") is None

    def test_another_hr_may_not(self, mocker, assigned_hr):
        assert self._refusal(mocker, "OTHERHR", "hr") == (
            f"Not your employee: only Priya HR ({HR}), their HR, or an Administrator can decide "
            "this overtime request.")

    def test_no_hr_assigned_means_administrator_only(self, mocker, day_shift):
        assert self._refusal(mocker, "SOMEHR", "hr").startswith("Administrator only: ")

    def test_overtime_found_without_a_request_keeps_the_old_rule(self, mocker, assigned_hr):
        assert self._refusal(mocker, "OTHERHR", "hr", requested=False) is None

    def test_web_decision_by_another_hr_is_refused(self, client, db_engine, mocker, seed_admin, assigned_hr):
        oid = _approved(db_engine, datetime.date.today(), _t(18, 30), _t(20, 30), status="Pending")
        mocker.patch("blueprints.leave.hr_scope_denied", return_value=False)
        mocker.patch("blueprints.leave.manager_scope_denied", return_value=False)
        mocker.patch("blueprints.leave._approving_own_record", return_value=False)
        mocker.patch("utils.helpers.scoping.admin_actor", return_value=("OTHERHR", "hr"))
        with client.session_transaction() as sess:
            sess["admin_logged_in"] = True
            sess["admin_username"] = seed_admin["username"]
            sess["admin_role"] = "admin"
            sess["admin_base_type"] = "admin"
        resp = client.post(f"/overtime_action/{oid}", data={"action": "approve"})
        assert resp.status_code == 302
        cur = db_engine.cursor()
        cur.execute("SELECT status FROM overtime_records WHERE id=%s", (oid,))
        assert cur.fetchone()[0] == "Pending"
        cur.close()
        mocker.patch("utils.helpers.scoping.admin_actor", return_value=(HR, "hr"))
        client.post(f"/overtime_action/{oid}", data={"action": "approve"})
        cur = db_engine.cursor()
        cur.execute("SELECT status FROM overtime_records WHERE id=%s", (oid,))
        assert cur.fetchone()[0] == "Approved"
        cur.close()
