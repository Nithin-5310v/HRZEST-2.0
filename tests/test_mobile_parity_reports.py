"""The app's attendance report PDF carries the website's /my_attendance_pdf
figures: both come from payroll._attendance_report()."""
import base64
import datetime

import pytest


def _emp_token(client, seed_employee):
    resp = client.post("/api/employee/login", json={
        "employee_id": seed_employee["employee_id"], "password": seed_employee["password"]})
    return resp.get_json()["token"]


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def worked_today(db_engine, seed_employee):
    emp_id = seed_employee["employee_id"]
    cur = db_engine.cursor()
    today = datetime.date.today()
    cur.execute("DELETE FROM attendance WHERE employee_id=%s AND date=%s", (emp_id, today))
    cur.execute("INSERT INTO attendance (employee_id, date, login_time, logout_time, status, attendance_type) "
                "VALUES (%s, %s, '09:00:00', '18:00:00', 'On Time', 'Full Day')", (emp_id, today))
    yield today
    cur.execute("DELETE FROM attendance WHERE employee_id=%s AND date=%s", (emp_id, today))
    cur.close()


class TestAttendancePdfForTheApp:
    def test_returns_a_pdf_of_the_month(self, client, seed_employee, worked_today):
        token = _emp_token(client, seed_employee)
        resp = client.get(f"/api/employee/attendance_pdf?year={worked_today.year}&month={worked_today.month}",
                          headers=_bearer(token))
        assert resp.status_code == 200, resp.get_data(as_text=True)[:300]
        d = resp.get_json()
        assert d["filename"] == f"attendance-{seed_employee['employee_id']}-{worked_today.year}-{worked_today.month:02d}.pdf"
        assert base64.b64decode(d["pdf_base64"]).startswith(b"%PDF")

    def test_same_figures_as_the_website_page(self, client, seed_employee, worked_today):
        from blueprints.payroll import _attendance_report
        with client.application.test_request_context("/"):
            rep = _attendance_report(seed_employee["employee_id"], worked_today.year, worked_today.month)
        assert rep["rows"][-1]["date"] == worked_today and rep["rows"][-1]["status"] == "Full Day"
        assert rep["rows"][-1]["login"] == "09:00" and rep["rows"][-1]["logout"] == "18:00"
        with client.session_transaction() as sess:
            sess["employee_id"] = seed_employee["employee_id"]
            sess["employee_name"] = seed_employee["name"]
        page = client.get(f"/my_attendance_pdf?year={worked_today.year}&month={worked_today.month}")
        assert page.status_code == 200
        html = page.get_data(as_text=True)
        assert worked_today.strftime("%d %b %Y") in html and f"{rep['pct']}%" in html

    def test_refuses_a_future_month_and_needs_a_sign_in(self, client, seed_employee):
        token = _emp_token(client, seed_employee)
        nxt = datetime.date.today().replace(day=1) + datetime.timedelta(days=40)
        resp = client.get(f"/api/employee/attendance_pdf?year={nxt.year}&month={nxt.month}", headers=_bearer(token))
        assert resp.status_code == 400 and resp.get_json()["msg"].startswith("Invalid month:")
        assert client.get("/api/employee/attendance_pdf").status_code == 401
