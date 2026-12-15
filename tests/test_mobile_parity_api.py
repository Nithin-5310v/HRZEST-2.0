"""The app's views of the employee portal show the website's own figures.

/api/employee/portal_summary serialises _build_portal_context(), the function
the website's portal renders from, and /api/employee/salary carries the same
payslip breakdown as /my_payslip_summary. These tests pin both to the website
so the app can't drift into working numbers out on its own again.
"""
import datetime

import pytest

from utils.helpers import encrypt_amount as _pay


def _emp_token(client, seed_employee):
    resp = client.post("/api/employee/login", json={
        "employee_id": seed_employee["employee_id"],
        "password": seed_employee["password"],
    })
    return resp.get_json()["token"]


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _emp_session(client, seed_employee):
    with client.session_transaction() as sess:
        sess["employee_id"] = seed_employee["employee_id"]
        sess["employee_name"] = seed_employee["name"]
    return client


@pytest.fixture
def paid_employee(db_engine, seed_employee):
    """TST001 with a daily rate, today's check-in and an approved overtime row."""
    emp_id = seed_employee["employee_id"]
    cur = db_engine.cursor()
    today = datetime.date.today()
    cur.execute(
        "INSERT INTO salary_config (employee_id, salary_per_day) VALUES (%s, %s) "
        "ON CONFLICT (employee_id) DO UPDATE SET salary_per_day=EXCLUDED.salary_per_day",
        (emp_id, _pay(1500)))
    cur.execute("DELETE FROM attendance WHERE employee_id=%s AND date=%s", (emp_id, today))
    cur.execute(
        "INSERT INTO attendance (employee_id, date, login_time, status, attendance_type) "
        "VALUES (%s, %s, '09:05:00', 'On Time', 'Full Day')", (emp_id, today))
    cur.execute("DELETE FROM overtime_records WHERE employee_id=%s", (emp_id,))
    cur.execute(
        "INSERT INTO overtime_records (employee_id, date, shift_end, actual_logout, ot_minutes, ot_pay, status) "
        "VALUES (%s, %s, '18:00:00', '19:30:00', 90, %s, 'Approved')", (emp_id, today, _pay(375)))
    yield seed_employee
    cur.execute("DELETE FROM overtime_records WHERE employee_id=%s", (emp_id,))
    cur.execute("DELETE FROM attendance WHERE employee_id=%s", (emp_id,))
    cur.execute("DELETE FROM salary_config WHERE employee_id=%s", (emp_id,))
    cur.close()


class TestPortalSummary:
    def test_needs_an_employee_sign_in(self, client):
        assert client.get("/api/employee/portal_summary").status_code == 401

    def test_matches_the_website_portal(self, client, paid_employee):
        app = client.application
        token = _emp_token(client, paid_employee)
        resp = client.get("/api/employee/portal_summary", headers=_bearer(token))
        assert resp.status_code == 200, resp.get_data(as_text=True)
        d = resp.get_json()
        assert d["ok"] is True

        from blueprints.employee_portal.portal import _build_portal_context
        with app.test_request_context("/employee_portal"):
            ctx = _build_portal_context(paid_employee["employee_id"])

        assert d["profile"]["employee_id"] == paid_employee["employee_id"]
        assert d["profile"]["salary_per_day"] == 1500.0
        assert d["today"]["login_time"] == "09:05:00"
        assert d["today"]["next_action"] == ctx["att_next"] == "out"
        m = d["month"]
        assert m["attendance_pct"] == ctx["att_pct"]
        assert m["working_days"] == ctx["billable"]
        assert (m["full_days"], m["late_days"], m["half_days"], m["absent_days"]) == (
            ctx["full_days"], ctx["late_days"], ctx["half_days"], ctx["absent_days"])
        assert m["calendar"][str(datetime.date.today().day)] in ("full", "holiday", "weekend")
        assert d["leave"]["balance"] == ctx["leave_balance"]
        assert len(d["leave"]["by_type"]) == len(ctx["leave_type_balances"])
        assert d["compoff"]["available_days"] == ctx["compoff_avail_days"]
        assert d["earnings"]["net"] == ctx["net_this_month"]
        assert d["earnings"]["ot_pay"] == 375.0

    def test_overtime_pay_is_readable_not_ciphertext(self, client, paid_employee):
        token = _emp_token(client, paid_employee)
        d = client.get("/api/employee/portal_summary", headers=_bearer(token)).get_json()
        rows = d["overtime"]["history"]
        assert rows and rows[0]["ot_pay"] == 375.0
        assert rows[0]["status"] == "Approved"

    def test_month_parameter_picks_the_calendar(self, client, paid_employee):
        token = _emp_token(client, paid_employee)
        d = client.get("/api/employee/portal_summary?year=2025&month=2",
                       headers=_bearer(token)).get_json()
        assert (d["month"]["year"], d["month"]["month"]) == (2025, 2)
        assert len(d["month"]["calendar"]) == 28

    def test_a_website_session_alone_is_not_enough(self, client, paid_employee):
        # App endpoint: the token guard, like the app's other employee APIs.
        _emp_session(client, paid_employee)
        assert client.get("/api/employee/portal_summary").status_code == 401


class TestSalaryBreakdown:
    def test_app_salary_has_the_website_payslip_lines(self, client, paid_employee):
        token = _emp_token(client, paid_employee)
        today = datetime.date.today()
        app_d = client.get(f"/api/employee/salary?year={today.year}&month={today.month}",
                           headers=_bearer(token)).get_json()["salary"]
        _emp_session(client, paid_employee)
        web_d = client.get(f"/my_payslip_summary/{today.year}/{today.month}").get_json()
        for key in ("late_ded", "early_ded", "early_days", "incentive", "pf", "pt", "tds",
                    "statutory", "ot_pay", "full_earn", "late_earn", "half_earn", "net"):
            assert app_d[key] == web_d[key], key
        assert app_d["incentive_details"] == web_d["incentive_details"]
        assert app_d["ot_pay"] == 375.0


class TestAppQrOnlyCheckin:
    """The app sends auth_combo=qr_only when the company has QR on and face
    recognition off. The endpoint used to refuse that combo outright (400
    "Invalid auth_combo"), so QR-only companies couldn't check in from the
    app at all."""

    _QR_ONLY = {"fingerprint_enabled": False, "qr_enabled": True, "face_enabled": False,
                "location_enabled": False, "employee_password_auth": True,
                "geo_radius": 200, "office_lat": None, "office_lon": None, "app_gps_checkin": None}

    def test_qr_only_checks_in_when_the_company_allows_it(self, client, seed_employee, signed_qr,
                                                          mocker, db_engine):
        mocker.patch("blueprints.employee_portal.checkin.get_auth_config", return_value=dict(self._QR_ONLY))
        token = _emp_token(client, seed_employee)
        rv = client.post("/api/employee/qr-face-checkin", data={
            "employee_id": signed_qr(seed_employee["employee_id"]),
            "auth_combo": "qr_only",
        }, headers=_bearer(token))
        assert rv.status_code == 200, rv.get_data(as_text=True)
        assert rv.get_json()["ok"] is True
        cur = db_engine.cursor()
        cur.execute("SELECT COUNT(*) FROM attendance WHERE employee_id=%s AND date=CURRENT_DATE",
                    (seed_employee["employee_id"],))
        assert cur.fetchone()[0] == 1
        cur.execute("DELETE FROM attendance WHERE employee_id=%s", (seed_employee["employee_id"],))
        cur.close()

    def test_qr_only_is_refused_while_face_recognition_is_on(self, client, seed_employee, signed_qr, mocker):
        cfg = dict(self._QR_ONLY, face_enabled=True)
        mocker.patch("blueprints.employee_portal.checkin.get_auth_config", return_value=cfg)
        token = _emp_token(client, seed_employee)
        rv = client.post("/api/employee/qr-face-checkin", data={
            "employee_id": signed_qr(seed_employee["employee_id"]),
            "auth_combo": "qr_only",
        }, headers=_bearer(token))
        assert rv.status_code == 403

    def test_qr_only_needs_this_employees_signed_qr(self, client, seed_employee, signed_qr, mocker):
        mocker.patch("blueprints.employee_portal.checkin.get_auth_config", return_value=dict(self._QR_ONLY))
        token = _emp_token(client, seed_employee)
        unsigned = client.post("/api/employee/qr-face-checkin", data={
            "employee_id": seed_employee["employee_id"], "auth_combo": "qr_only",
        }, headers=_bearer(token))
        assert unsigned.status_code == 400
        someone_else = client.post("/api/employee/qr-face-checkin", data={
            "employee_id": signed_qr("OTHER9"), "auth_combo": "qr_only",
        }, headers=_bearer(token))
        assert someone_else.status_code == 403


# ── Roles & Access in the app (HR and custom roles) ─────────────────────────

def _admin_token(client, username, password):
    resp = client.post("/api/login", json={"username": username, "password": password})
    data = resp.get_json() or {}
    assert data.get("token"), data
    return data["token"]


@pytest.fixture
def role_access(db_engine):
    """set(role, module, access) for this test; the old values come back after."""
    cur = db_engine.cursor()
    saved = []

    def _set(role, module, access):
        cur.execute("SELECT access FROM role_permissions WHERE role_key=%s AND module=%s", (role, module))
        row = cur.fetchone()
        saved.append((role, module, row[0] if row else None))
        cur.execute(
            "INSERT INTO role_permissions (role_key, module, access) VALUES (%s,%s,%s) "
            "ON CONFLICT (role_key, module) DO UPDATE SET access=EXCLUDED.access", (role, module, access))
    yield _set
    for role, module, old in reversed(saved):
        if old is None:
            cur.execute("DELETE FROM role_permissions WHERE role_key=%s AND module=%s", (role, module))
        else:
            cur.execute("UPDATE role_permissions SET access=%s WHERE role_key=%s AND module=%s", (old, role, module))
    cur.close()


class TestHrInTheApp:
    """The app's admin screens used to accept only the owner's 'admin' role,
    so HR got 403 on Staff, Payroll and Organization. They now follow
    Roles & Access like the website, with HR limited to its own team."""

    def test_hr_sees_only_its_own_team(self, client, seed_hr_admin, seed_employee,
                                       seed_assigned_employee, role_access):
        role_access("hr", "employees", "view")
        role_access("hr", "payroll", "none")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        resp = client.get("/api/employees?per_page=500", headers=_bearer(token))
        assert resp.status_code == 200, resp.get_data(as_text=True)
        ids = {e["employee_id"] for e in resp.get_json()["employees"]}
        assert seed_assigned_employee["employee_id"] in ids
        assert seed_employee["employee_id"] not in ids          # not assigned to this HR
        assert resp.get_json()["total"] == len(ids)
        # No payroll access: no daily pay in the list.
        assert all(e["salary_per_day"] is None for e in resp.get_json()["employees"])

    def test_hr_cannot_edit_someone_outside_its_team(self, client, seed_hr_admin, seed_employee,
                                                     seed_assigned_employee, role_access):
        role_access("hr", "employees", "edit")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        outside = client.put(f"/api/employees/{seed_employee['employee_id']}",
                             json={"name": "Renamed"}, headers=_bearer(token))
        assert outside.status_code == 403
        delete = client.delete(f"/api/employees/{seed_employee['employee_id']}", headers=_bearer(token))
        assert delete.status_code == 403
        inside = client.put(f"/api/employees/{seed_assigned_employee['employee_id']}",
                            json={"name": "Assigned Renamed"}, headers=_bearer(token))
        assert inside.status_code == 200, inside.get_data(as_text=True)

    def test_view_access_cannot_edit(self, client, seed_hr_admin, seed_assigned_employee, role_access):
        role_access("hr", "employees", "view")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        resp = client.put(f"/api/employees/{seed_assigned_employee['employee_id']}",
                          json={"name": "Nope"}, headers=_bearer(token))
        assert resp.status_code == 403

    def test_no_employees_access_is_refused(self, client, seed_hr_admin, role_access):
        role_access("hr", "employees", "none")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        assert client.get("/api/employees", headers=_bearer(token)).status_code == 403

    def test_hr_salary_report_covers_its_team_only(self, client, seed_hr_admin, seed_employee,
                                                   seed_assigned_employee, role_access):
        role_access("hr", "payroll", "view")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        resp = client.get("/api/salary_report", headers=_bearer(token))
        assert resp.status_code == 200, resp.get_data(as_text=True)
        ids = {r["emp_id"] if "emp_id" in r else r.get("employee_id") for r in resp.get_json()["salary_data"]}
        assert seed_assigned_employee["employee_id"] in ids
        assert seed_employee["employee_id"] not in ids
        # The whole-company workbook stays with whole-company roles.
        assert client.get("/api/payroll/salary_report_export", headers=_bearer(token)).status_code == 403

    def test_hr_cannot_email_a_payslip_outside_its_team(self, client, seed_hr_admin, seed_employee, role_access):
        role_access("hr", "payroll", "edit")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        resp = client.post("/api/send_salary_email", json={"emp_id": seed_employee["employee_id"]},
                           headers=_bearer(token))
        assert resp.status_code == 403

    def test_organization_view_follows_roles_and_editing_stays_owner_only(
            self, client, seed_hr_admin, role_access):
        role_access("hr", "organization", "edit")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        assert client.get("/api/admin/organization", headers=_bearer(token)).status_code == 200
        # The website keeps company details owner-only (role_required("admin")).
        assert client.post("/api/admin/organization", json={"company_name": "X"},
                           headers=_bearer(token)).status_code == 403

    def test_announcements_need_edit_access(self, client, seed_hr_admin, role_access):
        role_access("hr", "announcements", "view")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        resp = client.post("/api/notifications/broadcast", json={"title": "Hi", "message": "x"},
                           headers=_bearer(token))
        assert resp.status_code == 403

    def test_owner_still_sees_everyone_with_pay(self, client, seed_admin, seed_employee, seed_assigned_employee):
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        resp = client.get("/api/employees?per_page=500", headers=_bearer(token))
        assert resp.status_code == 200
        emps = {e["employee_id"]: e for e in resp.get_json()["employees"]}
        assert {seed_employee["employee_id"], seed_assigned_employee["employee_id"]} <= set(emps)
        assert emps[seed_employee["employee_id"]]["salary_per_day"] is not None


class TestSalaryRulesSaveKeepsWhatWasNotSent:
    """The app's payroll-rules form had no half-day hours field, and the save
    wrote the 3.0 default whenever it was missing: every save from the app
    reset the company's half_day_min_hours."""

    def _rules(self, db_engine):
        cur = db_engine.cursor()
        cur.execute("SELECT half_day_min_hours, late_deduction_pct, grace_minutes FROM company_settings LIMIT 1")
        row = cur.fetchone()
        cur.close()
        return row

    def test_a_save_without_half_day_hours_keeps_them(self, client, seed_admin, db_engine):
        cur = db_engine.cursor()
        cur.execute("UPDATE company_settings SET half_day_min_hours=4.5")
        cur.close()
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        resp = client.post("/api/settings/salary_rules", headers=_bearer(token), json={
            "late_deduction_pct": 12, "half_day_deduction_pct": 50, "grace_minutes": 20,
            "holiday_pay": "paid", "leave_pay": "exclude",
        })
        assert resp.status_code == 200, resp.get_data(as_text=True)
        half, late, grace = self._rules(db_engine)
        assert float(half) == 4.5
        assert float(late) == 12.0 and int(grace) == 20

    def test_half_day_hours_save_when_sent(self, client, seed_admin, db_engine):
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        resp = client.post("/api/settings/salary_rules", headers=_bearer(token),
                           json={"half_day_min_hours": 5})
        assert resp.status_code == 200
        assert float(self._rules(db_engine)[0]) == 5.0

    def test_bad_numbers_are_refused(self, client, seed_admin):
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        resp = client.post("/api/settings/salary_rules", headers=_bearer(token),
                           json={"late_deduction_pct": "NaN"})
        assert resp.status_code == 400


class TestOvertimeListWithPay:
    """ot_pay is stored encrypted; the app's overtime list used float() on it,
    so the list failed once any overtime row carried pay."""

    def test_admin_overtime_list_reads_encrypted_pay(self, client, seed_admin, paid_employee):
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        resp = client.get("/api/overtime", headers=_bearer(token))
        assert resp.status_code == 200, resp.get_data(as_text=True)[:300]
        rows = [r for r in resp.get_json()["overtime"] if r["employee_id"] == paid_employee["employee_id"]]
        assert rows and rows[0]["ot_pay"] == 375.0


class TestSalaryAndShiftsForRoles:
    def test_hr_salary_list_is_its_team_and_no_self_raise(self, client, db_engine, seed_hr_admin, seed_employee,
                                                          seed_assigned_employee, role_access):
        role_access("hr", "payroll", "edit")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        lst = client.get("/api/salary_config", headers=_bearer(token))
        assert lst.status_code == 200, lst.get_data(as_text=True)
        ids = {r["employee_id"] for r in lst.get_json()["salaries"]}
        assert seed_assigned_employee["employee_id"] in ids and seed_employee["employee_id"] not in ids
        outside = client.post("/api/salary_config", headers=_bearer(token),
                              json={"employee_id": seed_employee["employee_id"], "salary_per_day": 9999})
        assert outside.status_code == 403
        own = client.post("/api/salary_config", headers=_bearer(token),
                          json={"employee_id": seed_hr_admin["username"], "salary_per_day": 9999})
        assert own.status_code == 403
        inside = client.post("/api/salary_config", headers=_bearer(token),
                             json={"employee_id": seed_assigned_employee["employee_id"], "salary_per_day": 1200})
        assert inside.status_code == 200, inside.get_data(as_text=True)
        cur = db_engine.cursor()
        cur.execute("DELETE FROM salary_config WHERE employee_id=%s", (seed_assigned_employee["employee_id"],))
        cur.close()

    def test_hr_shift_list_and_assign_are_team_scoped(self, client, seed_hr_admin, seed_employee,
                                                      seed_assigned_employee, role_access):
        role_access("hr", "attendance", "edit")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        resp = client.get("/api/shifts", headers=_bearer(token))
        assert resp.status_code == 200
        ids = {e["emp_id"] for e in resp.get_json()["employees"]}
        assert seed_assigned_employee["employee_id"] in ids and seed_employee["employee_id"] not in ids
        refused = client.post("/api/shifts/assign", headers=_bearer(token),
                              json={"emp_id": seed_employee["employee_id"], "shift_id": None})
        assert refused.status_code == 403
        ok = client.post("/api/shifts/assign", headers=_bearer(token),
                         json={"emp_id": seed_assigned_employee["employee_id"], "shift_id": None})
        assert ok.status_code == 200


class TestAccessLevelsForTheApp:
    """GET /api/admin/me tells the app the sign-in's Roles & Access levels, so
    it shows the same buttons the website's menus do."""

    def test_owner_has_full_access(self, client, seed_admin):
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        d = client.get("/api/admin/me", headers=_bearer(token)).get_json()
        assert d["role"] == "admin"
        assert d["team_scope"] is False
        assert d["access"] and set(d["access"].values()) == {"edit"}

    def test_hr_gets_its_role_levels(self, client, seed_hr_admin, role_access):
        role_access("hr", "announcements", "edit")
        role_access("hr", "payroll", "view")
        role_access("hr", "organization", "none")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        d = client.get("/api/admin/me", headers=_bearer(token)).get_json()
        assert d["role"] == "hr"
        assert d["access"]["announcements"] == "edit"
        assert d["access"]["payroll"] == "view"
        assert d["access"]["organization"] == "none"
        assert d["linked_employee_id"] is None


def _note(cur, recipient_type, employee_id, title):
    cur.execute(
        "INSERT INTO notifications (recipient_type, employee_id, title, message) "
        "VALUES (%s, %s, %s, 'parity test')", (recipient_type, employee_id, title))


class TestClearAllNotifications:
    """The app's "Clear all" matches the website's bell."""

    def test_admin_clear_removes_the_admin_feed_only(self, client, db_engine, seed_admin, seed_employee):
        cur = db_engine.cursor()
        _note(cur, "admin", None, "parity-admin")
        _note(cur, "employee", seed_employee["employee_id"], "parity-emp")
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        resp = client.post("/api/notifications/clear", headers=_bearer(token))
        assert resp.status_code == 200 and resp.get_json()["ok"] is True
        cur.execute("SELECT recipient_type FROM notifications WHERE title IN ('parity-admin','parity-emp')")
        assert [r[0] for r in cur.fetchall()] == ["employee"]
        cur.execute("DELETE FROM notifications WHERE title IN ('parity-admin','parity-emp')")
        cur.close()

    def test_employee_clear_removes_only_its_own(self, client, db_engine, seed_employee, seed_assigned_employee):
        cur = db_engine.cursor()
        _note(cur, "employee", seed_employee["employee_id"], "parity-mine")
        _note(cur, "employee", seed_assigned_employee["employee_id"], "parity-other")
        _note(cur, "admin", None, "parity-admin2")
        token = _emp_token(client, seed_employee)
        resp = client.post("/api/employee/notifications/clear", headers=_bearer(token))
        assert resp.status_code == 200
        cur.execute("SELECT title FROM notifications WHERE title LIKE 'parity-%%' ORDER BY title")
        assert [r[0] for r in cur.fetchall()] == ["parity-admin2", "parity-other"]
        cur.execute("DELETE FROM notifications WHERE title LIKE 'parity-%%'")
        cur.close()

    def test_needs_a_sign_in(self, client):
        assert client.post("/api/notifications/clear").status_code == 401
        assert client.post("/api/employee/notifications/clear").status_code == 401


class TestAppDashboardMatchesTheWebsite:
    """/api/dashboard counts like the website's dashboard cards (team scope,
    late = late or half-day login) and fills the cards that were empty."""

    def test_hr_counts_only_its_team(self, client, db_engine, seed_hr_admin, seed_employee,
                                     seed_assigned_employee, role_access):
        role_access("hr", "attendance", "view")
        role_access("hr", "leaves", "view")
        role_access("hr", "overtime", "view")
        today = datetime.date.today()
        cur = db_engine.cursor()
        for emp in (seed_employee, seed_assigned_employee):
            cur.execute("DELETE FROM leave_requests WHERE employee_id=%s", (emp["employee_id"],))
            cur.execute("INSERT INTO leave_requests (employee_id, leave_date, reason, status) "
                        "VALUES (%s, %s, 'parity', 'Approved')", (emp["employee_id"], today))
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        try:
            d = client.get("/api/dashboard", headers=_bearer(token)).get_json()
            assert d["total"] == 1                      # only TST002 is assigned to this HR
            assert [r["employee_id"] for r in d["today_rows"]] == [seed_assigned_employee["employee_id"]]
            assert d["on_leave"] == 1
            assert isinstance(d["pending_ot"], int)
            assert d["recent_activities"] == []         # the Activity Log is the owner's page
        finally:
            cur.execute("DELETE FROM leave_requests WHERE reason='parity'")
            cur.close()

    def test_without_leave_or_overtime_access_those_cards_are_empty(self, client, seed_hr_admin, role_access):
        role_access("hr", "leaves", "none")
        role_access("hr", "overtime", "none")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        d = client.get("/api/dashboard", headers=_bearer(token)).get_json()
        assert d["on_leave"] is None and d["pending_ot"] is None

    def test_owner_sees_recent_activity(self, client, db_engine, seed_admin):
        # audit_logs is append-only (a trigger refuses DELETE), so the row
        # stays; a unique marker keeps reruns apart.
        import secrets
        marker = f"parity activity {secrets.token_hex(4)}"
        cur = db_engine.cursor()
        cur.execute("INSERT INTO audit_logs (actor, action, target_id, detail) "
                    "VALUES ('test_admin', 'salary_update', 'TST001', %s)", (marker,))
        cur.close()
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        d = client.get("/api/dashboard", headers=_bearer(token)).get_json()
        mine = [a for a in d["recent_activities"] if a["description"] == marker]
        assert mine and mine[0]["title"] == "Salary update" and mine[0]["time"]


class TestAppSearch:
    """/api/app/search: the website's search bar for an app sign-in."""

    def test_owner_finds_an_employee(self, client, seed_admin, seed_employee):
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        d = client.get("/api/app/search?q=Test Employee", headers=_bearer(token)).get_json()
        ids = [r["id"] for r in d["results"] if r["type"] == "employee"]
        assert seed_employee["employee_id"] in ids

    def test_team_scoped_hr_finds_only_its_team(self, client, seed_hr_admin, seed_employee,
                                                seed_assigned_employee, role_access):
        role_access("hr", "employees", "view")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        d = client.get("/api/app/search?q=Test", headers=_bearer(token)).get_json()
        ids = {r["id"] for r in d["results"] if r["type"] == "employee"}
        assert seed_assigned_employee["employee_id"] in ids
        assert seed_employee["employee_id"] not in ids

    def test_no_employees_access_no_employee_results(self, client, seed_hr_admin, seed_assigned_employee,
                                                     role_access):
        role_access("hr", "employees", "none")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        d = client.get("/api/app/search?q=Test", headers=_bearer(token)).get_json()
        assert not [r for r in d["results"] if r["type"] == "employee"]

    def test_short_query_and_sign_in(self, client, seed_admin, seed_employee):
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        assert client.get("/api/app/search?q=T", headers=_bearer(token)).get_json()["results"] == []
        assert client.get("/api/app/search?q=Test").status_code == 401
        emp = _emp_token(client, seed_employee)
        assert client.get("/api/app/search?q=Test", headers=_bearer(emp)).status_code == 401
