"""The app's leave form files leave like the website's (/request_leave):
leave type, a date range, half days (Morning / Afternoon), the same
working-day and duplicate rules, and the history shows type and half day.
Both forms go through leave._file_leave_request."""
import datetime

import pytest

from utils.attendance_utils import is_company_working_day


def _emp_token(client, seed_employee):
    resp = client.post("/api/employee/login", json={
        "employee_id": seed_employee["employee_id"],
        "password": seed_employee["password"],
    })
    return resp.get_json()["token"]


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _next_working_days(n, start_offset=7):
    """n consecutive calendar days starting a week out, plus how many of them
    are working days (no holidays are seeded in the test DB's future)."""
    first = datetime.date.today() + datetime.timedelta(days=start_offset)
    days = [first + datetime.timedelta(days=i) for i in range(n)]
    return days, [d for d in days if is_company_working_day(d)]


def _first_working_day(start_offset=7):
    d = datetime.date.today() + datetime.timedelta(days=start_offset)
    while not is_company_working_day(d):
        d += datetime.timedelta(days=1)
    return d


@pytest.fixture
def leave_type(db_engine):
    cur = db_engine.cursor()
    cur.execute("INSERT INTO leave_types (name, annual_quota, is_paid, is_active) "
                "VALUES ('Parity Casual', 12, 1, 1) RETURNING id")
    lt_id = cur.fetchone()[0]
    cur.execute("INSERT INTO leave_types (name, annual_quota, is_paid, is_active) "
                "VALUES ('Parity Retired', 5, 1, 0) RETURNING id")
    retired_id = cur.fetchone()[0]
    yield {"id": lt_id, "retired_id": retired_id}
    cur.execute("DELETE FROM leave_requests WHERE leave_type_id IN (%s, %s)", (lt_id, retired_id))
    cur.execute("DELETE FROM leave_balances WHERE leave_type_id IN (%s, %s)", (lt_id, retired_id))
    cur.execute("DELETE FROM leave_types WHERE id IN (%s, %s)", (lt_id, retired_id))
    cur.close()


@pytest.fixture
def clean_leave(db_engine, seed_employee):
    cur = db_engine.cursor()
    cur.execute("DELETE FROM leave_requests WHERE employee_id=%s", (seed_employee["employee_id"],))
    yield
    cur.execute("DELETE FROM leave_requests WHERE employee_id=%s", (seed_employee["employee_id"],))
    cur.close()


def _rows(db_engine, emp_id):
    cur = db_engine.cursor()
    cur.execute("SELECT leave_date, leave_type_id, COALESCE(is_half_day,0), half_day_session, reason "
                "FROM leave_requests WHERE employee_id=%s ORDER BY leave_date", (emp_id,))
    rows = cur.fetchall()
    cur.close()
    return rows


class TestAppLeaveForm:
    def test_a_range_files_one_row_per_working_day_with_the_type(self, client, db_engine, seed_employee,
                                                                 leave_type, clean_leave):
        days, working = _next_working_days(7)
        token = _emp_token(client, seed_employee)
        resp = client.post("/api/employee/leave_request", headers=_bearer(token), json={
            "leave_date_start": days[0].isoformat(), "leave_date_end": days[-1].isoformat(),
            "leave_type_id": leave_type["id"], "reason": "Family trip",
        })
        assert resp.status_code == 200, resp.get_json()
        rows = _rows(db_engine, seed_employee["employee_id"])
        assert [r[0] for r in rows] == working
        assert {r[1] for r in rows} == {leave_type["id"]}
        assert all(r[2] == 0 and r[3] is None and r[4] == "Family trip" for r in rows)

    def test_a_half_day_is_one_date_with_its_session(self, client, db_engine, seed_employee, clean_leave):
        day = _first_working_day()
        token = _emp_token(client, seed_employee)
        resp = client.post("/api/employee/leave_request", headers=_bearer(token), json={
            "leave_date_start": day.isoformat(),
            "leave_date_end": (day + datetime.timedelta(days=5)).isoformat(),   # ignored for a half day
            "is_half_day": True, "half_day_session": "Afternoon", "reason": "Doctor",
        })
        assert resp.status_code == 200, resp.get_json()
        rows = _rows(db_engine, seed_employee["employee_id"])
        assert len(rows) == 1 and rows[0][0] == day and rows[0][2] == 1 and rows[0][3] == "Afternoon"

    def test_history_shows_type_and_half_day(self, client, seed_employee, leave_type, clean_leave):
        day = _first_working_day()
        token = _emp_token(client, seed_employee)
        client.post("/api/employee/leave_request", headers=_bearer(token), json={
            "leave_date_start": day.isoformat(), "leave_type_id": leave_type["id"],
            "is_half_day": 1, "half_day_session": "Morning", "reason": "Errand",
        })
        leaves = client.get("/api/employee/leaves", headers=_bearer(token)).get_json()["leaves"]
        mine = [x for x in leaves if x["leave_date"] == day.isoformat()]
        assert mine and mine[0]["leave_type"] == "Parity Casual"
        assert mine[0]["is_half_day"] is True and mine[0]["half_day_session"] == "Morning"

    def test_the_older_app_single_date_still_works(self, client, db_engine, seed_employee, clean_leave):
        day = _first_working_day()
        token = _emp_token(client, seed_employee)
        resp = client.post("/api/employee/leave_request", headers=_bearer(token),
                           json={"leave_date": day.isoformat(), "reason": "Old app"})
        assert resp.status_code == 200
        assert [r[0] for r in _rows(db_engine, seed_employee["employee_id"])] == [day]

    def test_refusals_say_why(self, client, seed_employee, leave_type, clean_leave):
        day = _first_working_day().isoformat()
        token = _emp_token(client, seed_employee)

        def post(body):
            return client.post("/api/employee/leave_request", headers=_bearer(token), json=body)

        missing = post({"leave_date_start": day})
        assert missing.status_code == 400 and missing.get_json()["msg"].startswith("Validation error:")
        retired = post({"leave_date_start": day, "reason": "x", "leave_type_id": leave_type["retired_id"]})
        assert retired.status_code == 400 and "leave type" in retired.get_json()["msg"]
        bad_session = post({"leave_date_start": day, "reason": "x", "is_half_day": True,
                            "half_day_session": "Evening"})
        assert bad_session.status_code == 400
        too_long = post({"leave_date_start": day, "reason": "x" * 501})
        assert too_long.status_code == 400
        start = datetime.date.today() + datetime.timedelta(days=7)
        huge = post({"leave_date_start": start.isoformat(),
                     "leave_date_end": (start + datetime.timedelta(days=90)).isoformat(), "reason": "x"})
        assert huge.status_code == 400 and "at most" in huge.get_json()["msg"]
        assert post({"leave_date_start": day, "reason": "first"}).status_code == 200
        twice = post({"leave_date_start": day, "reason": "again"})
        assert twice.status_code == 409 and "already have leave" in twice.get_json()["msg"]


class TestWebsiteFormStillFilesTheSame:
    def test_website_range_and_half_day(self, client, db_engine, seed_employee, leave_type, clean_leave):
        with client.session_transaction() as sess:
            sess["employee_id"] = seed_employee["employee_id"]
            sess["employee_name"] = seed_employee["name"]
        days, working = _next_working_days(5)
        client.post("/request_leave", data={
            "leave_date_start": days[0].isoformat(), "leave_date_end": days[-1].isoformat(),
            "leave_type_id": str(leave_type["id"]), "reason": "Web range",
        })
        rows = _rows(db_engine, seed_employee["employee_id"])
        assert [r[0] for r in rows] == working and {r[1] for r in rows} == {leave_type["id"]}


@pytest.fixture
def compoff_balance(db_engine, seed_employee):
    emp_id = seed_employee["employee_id"]
    cur = db_engine.cursor()
    cur.execute("SELECT COALESCE(compoff_minutes_per_day,480) FROM company_settings LIMIT 1")
    row = cur.fetchone()
    mpd = int(row[0]) if row else 480
    cur.execute("INSERT INTO compoff_balance (employee_id, earned_minutes, used_minutes) VALUES (%s,%s,%s) "
                "ON CONFLICT (employee_id) DO UPDATE SET earned_minutes=EXCLUDED.earned_minutes, "
                "used_minutes=EXCLUDED.used_minutes", (emp_id, 3 * mpd, mpd))
    yield mpd
    cur.execute("DELETE FROM compoff_balance WHERE employee_id=%s", (emp_id,))
    cur.close()


class TestAppCompOff:
    """/api/employee/compoff carries the website's /my_compoff figures."""

    def test_balance_rules_and_type_match_the_website(self, client, seed_employee, compoff_balance, clean_leave):
        token = _emp_token(client, seed_employee)
        d = client.get("/api/employee/compoff", headers=_bearer(token)).get_json()
        assert d["ok"] is True
        assert (d["earned_days"], d["used_days"], d["available_days"]) == (3.0, 1.0, 2.0)
        assert d["minutes_per_day"] == compoff_balance

        from blueprints.leave import _build_compoff_context
        with client.application.test_request_context("/my_compoff"):
            ctx = _build_compoff_context(seed_employee["employee_id"])
        assert d["min_ot_minutes"] == ctx["min_ot_minutes"]
        assert d["compoff_leave_type_id"] == ctx["compoff_lt_id"]

    def test_applying_with_the_comp_off_type_shows_in_its_list(self, client, seed_employee, compoff_balance,
                                                               clean_leave):
        token = _emp_token(client, seed_employee)
        lt_id = client.get("/api/employee/compoff", headers=_bearer(token)).get_json()["compoff_leave_type_id"]
        assert lt_id
        day = _first_working_day()
        resp = client.post("/api/employee/leave_request", headers=_bearer(token), json={
            "leave_date_start": day.isoformat(), "leave_type_id": lt_id, "reason": "Comp-off day",
        })
        assert resp.status_code == 200, resp.get_json()
        leaves = client.get("/api/employee/compoff", headers=_bearer(token)).get_json()["leaves"]
        assert [x["leave_date"] for x in leaves] == [day.isoformat()]
        assert leaves[0]["status"] == "Pending"

    def test_needs_an_employee_sign_in(self, client):
        assert client.get("/api/employee/compoff").status_code == 401
