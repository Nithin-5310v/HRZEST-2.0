"""The app's leave, ticket and holiday admin screens work like the website's:
Roles & Access decides who may see and decide (not a fixed admin/hr list),
approvals stay inside the caller's team and never touch their own record,
bulk approve/reject and the Leave Balance grid exist in the app, and the
employee gets the same emails."""
import datetime

import pytest


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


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


@pytest.fixture
def custom_lead(db_engine):
    """A company-made role ('parity_lead', whole-company scope) and one
    account holding it -- the old fixed role lists refused such roles."""
    from utils.auth import generate_password_hash
    cur = db_engine.cursor()
    cur.execute("INSERT INTO roles (role_key, display_name, base_type, is_system, data_scope) "
                "VALUES ('parity_lead','Parity Lead','hr',FALSE,'company') "
                "ON CONFLICT (role_key) DO UPDATE SET data_scope='company'")
    cur.execute(
        "INSERT INTO admin_users (username, password, role, email, is_active) VALUES (%s,%s,%s,%s,1) "
        "ON CONFLICT (username) DO UPDATE SET password=EXCLUDED.password, role=EXCLUDED.role, is_active=1",
        ("parity_lead_user", generate_password_hash("Kettle@Orbit-2026"), "parity_lead", "lead@test.local"))
    db_engine.commit()
    yield {"username": "parity_lead_user", "password": "Kettle@Orbit-2026"}
    cur.execute("DELETE FROM api_tokens WHERE identity='parity_lead_user'")
    cur.execute("DELETE FROM admin_users WHERE username='parity_lead_user'")
    cur.execute("DELETE FROM role_permissions WHERE role_key='parity_lead'")
    cur.execute("DELETE FROM roles WHERE role_key='parity_lead'")
    db_engine.commit()
    cur.close()


@pytest.fixture
def hr_self_employee(db_engine, seed_hr_admin):
    """The HR account's own employee record (a role-holder's admin username
    is their employee ID), in their own team."""
    cur = db_engine.cursor()
    cur.execute("INSERT INTO employees (employee_id, name, email, assigned_hr_username) "
                "VALUES ('TEST_HR_ADMIN', 'HR Self', 'hrself@test.local', %s) "
                "ON CONFLICT (employee_id) DO UPDATE SET assigned_hr_username=EXCLUDED.assigned_hr_username",
                (seed_hr_admin["username"],))
    db_engine.commit()
    yield {"employee_id": "TEST_HR_ADMIN"}
    cur.execute("DELETE FROM leave_requests WHERE employee_id='TEST_HR_ADMIN'")
    cur.execute("DELETE FROM leave_balances WHERE employee_id='TEST_HR_ADMIN'")
    cur.execute("DELETE FROM employees WHERE employee_id='TEST_HR_ADMIN'")
    db_engine.commit()
    cur.close()


@pytest.fixture
def pending_leave(db_engine):
    """make(emp_id) -> id of a new Pending leave request a few weeks out."""
    cur = db_engine.cursor()
    made = []

    def _make(emp_id, offset=30):
        day = datetime.date.today() + datetime.timedelta(days=offset + len(made))
        cur.execute("INSERT INTO leave_requests (employee_id, leave_date, reason, status) "
                    "VALUES (%s, %s, 'Parity test', 'Pending') RETURNING id", (emp_id, day))
        lid = cur.fetchone()[0]
        db_engine.commit()
        made.append(lid)
        return lid
    yield _make
    if made:
        cur.execute("DELETE FROM leave_requests WHERE id = ANY(%s)", (made,))
        db_engine.commit()
    cur.close()


def _status(db_engine, lid):
    cur = db_engine.cursor()
    cur.execute("SELECT status FROM leave_requests WHERE id=%s", (lid,))
    row = cur.fetchone()
    cur.close()
    return row[0] if row else None


class TestRolesAndAccessDecide:
    def test_hr_without_leave_access_is_refused(self, client, seed_hr_admin, role_access):
        role_access("hr", "leaves", "none")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        assert client.get("/api/leave_requests", headers=_bearer(token)).status_code == 403
        assert client.get("/api/leave_balances", headers=_bearer(token)).status_code == 403

    def test_view_access_reads_but_cannot_decide(self, client, seed_hr_admin, seed_assigned_employee,
                                                 role_access, pending_leave, db_engine):
        role_access("hr", "leaves", "view")
        lid = pending_leave(seed_assigned_employee["employee_id"])
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        assert client.get("/api/leave_requests", headers=_bearer(token)).status_code == 200
        resp = client.post(f"/api/leave_requests/{lid}/action", json={"action": "approve"},
                           headers=_bearer(token))
        assert resp.status_code == 403
        resp = client.post("/api/leave_requests/bulk_action", json={"action": "approve", "ids": [lid]},
                           headers=_bearer(token))
        assert resp.status_code == 403
        assert _status(db_engine, lid) == "Pending"

    def test_a_company_made_role_with_access_can_decide(self, client, custom_lead, seed_employee,
                                                        role_access, pending_leave, db_engine):
        role_access("parity_lead", "leaves", "edit")
        lid = pending_leave(seed_employee["employee_id"])
        token = _admin_token(client, custom_lead["username"], custom_lead["password"])
        listed = client.get("/api/leave_requests", headers=_bearer(token))
        assert listed.status_code == 200
        assert lid in {r["id"] for r in listed.get_json()["leaves"]}
        resp = client.post(f"/api/leave_requests/{lid}/action", json={"action": "approve"},
                           headers=_bearer(token))
        assert resp.status_code == 200, resp.get_data(as_text=True)
        assert _status(db_engine, lid) == "Approved"

    def test_a_company_made_role_without_access_is_refused(self, client, custom_lead):
        token = _admin_token(client, custom_lead["username"], custom_lead["password"])
        for path in ("/api/leave_requests", "/api/resignation_requests", "/api/tickets"):
            assert client.get(path, headers=_bearer(token)).status_code == 403, path
        assert client.post("/api/overtime/1/action", json={"action": "approve"},
                           headers=_bearer(token)).status_code == 403
        assert client.post("/api/holidays", json={"date": "2099-12-25", "name": "X"},
                           headers=_bearer(token)).status_code == 403

    def test_list_rows_carry_type_half_day_and_department(self, client, seed_admin, seed_employee,
                                                          db_engine, pending_leave):
        lid = pending_leave(seed_employee["employee_id"])
        cur = db_engine.cursor()
        cur.execute("UPDATE leave_requests SET is_half_day=1, half_day_session='Morning' WHERE id=%s", (lid,))
        db_engine.commit()
        cur.close()
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        rows = client.get("/api/leave_requests", headers=_bearer(token)).get_json()["leaves"]
        row = next(r for r in rows if r["id"] == lid)
        assert row["is_half_day"] is True and row["half_day_session"] == "Morning"
        assert "leave_type" in row and "department" in row


class TestBulkAction:
    def test_owner_approves_several_at_once(self, client, seed_admin, seed_employee, seed_assigned_employee,
                                            pending_leave, db_engine, mocker):
        mocker.patch("blueprints.leave.get_email_config", return_value=None)
        a = pending_leave(seed_employee["employee_id"])
        b = pending_leave(seed_assigned_employee["employee_id"])
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        resp = client.post("/api/leave_requests/bulk_action", json={"action": "approve", "ids": [a, b, a]},
                           headers=_bearer(token))
        body = resp.get_json()
        assert resp.status_code == 200, body
        assert body["done"] == 2
        assert _status(db_engine, a) == "Approved" and _status(db_engine, b) == "Approved"

    def test_hr_bulk_skips_outside_its_team_and_its_own_record(self, client, seed_hr_admin, seed_employee,
                                                               seed_assigned_employee, hr_self_employee,
                                                               role_access, pending_leave, db_engine):
        role_access("hr", "leaves", "edit")
        outside = pending_leave(seed_employee["employee_id"])
        inside = pending_leave(seed_assigned_employee["employee_id"])
        own = pending_leave(hr_self_employee["employee_id"])
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        resp = client.post("/api/leave_requests/bulk_action",
                           json={"action": "reject", "ids": [outside, inside, own]}, headers=_bearer(token))
        body = resp.get_json()
        assert resp.status_code == 200, body
        assert body["done"] == 1 and body["skipped"] == 2
        assert _status(db_engine, inside) == "Rejected"
        assert _status(db_engine, outside) == "Pending"
        assert _status(db_engine, own) == "Pending"

    @pytest.mark.parametrize("payload", [
        {"action": "approve"},
        {"action": "approve", "ids": []},
        {"action": "maybe", "ids": [1]},
        {"action": "approve", "ids": ["x"]},
        {"action": "approve", "ids": list(range(1, 202))},
    ])
    def test_bad_requests_are_refused(self, client, seed_admin, payload):
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        resp = client.post("/api/leave_requests/bulk_action", json=payload, headers=_bearer(token))
        assert resp.status_code == 400
        assert resp.get_json()["msg"].startswith("Validation error:")

    def test_the_employee_gets_the_decision_email(self, client, seed_admin, seed_employee,
                                                  pending_leave, db_engine, mocker):
        cur = db_engine.cursor()
        cur.execute("UPDATE employees SET email='tst001@test.local', email_alerts_enabled=1 "
                    "WHERE employee_id=%s", (seed_employee["employee_id"],))
        db_engine.commit()
        cur.close()
        mocker.patch("blueprints.leave.get_email_config", return_value={"host": "smtp.test"})
        sent = mocker.patch("blueprints.leave.send_email_async")
        lid = pending_leave(seed_employee["employee_id"])
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        resp = client.post("/api/leave_requests/bulk_action", json={"action": "approve", "ids": [lid]},
                           headers=_bearer(token))
        assert resp.status_code == 200
        assert sent.call_count == 1
        to, subject = sent.call_args[0][0], sent.call_args[0][1]
        assert to == "tst001@test.local" and subject.startswith("Leave Approved")


class TestLeaveBalances:
    @pytest.fixture
    def leave_type(self, db_engine):
        cur = db_engine.cursor()
        cur.execute("INSERT INTO leave_types (name, annual_quota, is_paid, is_active) "
                    "VALUES ('Parity Balance', 10, 1, 1) RETURNING id")
        lt_id = cur.fetchone()[0]
        db_engine.commit()
        yield lt_id
        cur.execute("DELETE FROM leave_balances WHERE leave_type_id=%s", (lt_id,))
        cur.execute("DELETE FROM leave_types WHERE id=%s", (lt_id,))
        db_engine.commit()
        cur.close()

    def test_owner_sees_every_employee_and_type(self, client, seed_admin, seed_employee, leave_type):
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        resp = client.get("/api/leave_balances", headers=_bearer(token))
        body = resp.get_json()
        assert resp.status_code == 200, body
        assert leave_type in {t["id"] for t in body["types"]}
        me = next(e for e in body["employees"] if e["employee_id"] == seed_employee["employee_id"])
        cell = next(x for x in me["leaves"] if x["leave_type_id"] == leave_type)
        assert cell["total"] == 10 and cell["used"] == 0 and cell["remaining"] == 10

    def test_hr_sees_only_its_team(self, client, seed_hr_admin, seed_employee, seed_assigned_employee,
                                   role_access, leave_type):
        role_access("hr", "leaves", "view")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        body = client.get("/api/leave_balances", headers=_bearer(token)).get_json()
        ids = {e["employee_id"] for e in body["employees"]}
        assert seed_assigned_employee["employee_id"] in ids
        assert seed_employee["employee_id"] not in ids

    def test_owner_sets_a_total(self, client, seed_admin, seed_employee, leave_type, db_engine):
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        year = datetime.date.today().year
        resp = client.post("/api/leave_balances", headers=_bearer(token), json={
            "employee_id": seed_employee["employee_id"], "leave_type_id": leave_type,
            "total_days": 15, "year": year})
        assert resp.status_code == 200, resp.get_data(as_text=True)
        cur = db_engine.cursor()
        cur.execute("SELECT total_days FROM leave_balances WHERE employee_id=%s AND leave_type_id=%s AND year=%s",
                    (seed_employee["employee_id"], leave_type, year))
        assert cur.fetchone()[0] == 15
        cur.close()

    def test_hr_cannot_set_outside_its_team_or_its_own(self, client, seed_hr_admin, seed_employee,
                                                       hr_self_employee, role_access, leave_type):
        role_access("hr", "leaves", "edit")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        outside = client.post("/api/leave_balances", headers=_bearer(token), json={
            "employee_id": seed_employee["employee_id"], "leave_type_id": leave_type, "total_days": 30})
        assert outside.status_code == 404
        own = client.post("/api/leave_balances", headers=_bearer(token), json={
            "employee_id": hr_self_employee["employee_id"], "leave_type_id": leave_type, "total_days": 30})
        assert own.status_code == 403
        assert own.get_json()["msg"].startswith("Access denied:")

    def test_view_access_cannot_set(self, client, seed_hr_admin, seed_assigned_employee, role_access,
                                    leave_type):
        role_access("hr", "leaves", "view")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        resp = client.post("/api/leave_balances", headers=_bearer(token), json={
            "employee_id": seed_assigned_employee["employee_id"], "leave_type_id": leave_type, "total_days": 5})
        assert resp.status_code == 403

    @pytest.mark.parametrize("change", [
        {"total_days": -1}, {"total_days": 400}, {"total_days": "lots"}, {"year": 1990},
        {"employee_id": ""}, {"leave_type_id": None},
    ])
    def test_bad_values_are_refused(self, client, seed_admin, seed_employee, leave_type, change):
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        payload = {"employee_id": seed_employee["employee_id"], "leave_type_id": leave_type,
                   "total_days": 5, "year": datetime.date.today().year}
        payload.update(change)
        resp = client.post("/api/leave_balances", headers=_bearer(token), json=payload)
        assert resp.status_code == 400
        assert resp.get_json()["msg"].startswith("Validation error:")

    def test_unknown_employee_or_type(self, client, seed_admin, seed_employee, leave_type):
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        resp = client.post("/api/leave_balances", headers=_bearer(token), json={
            "employee_id": "NOPE999", "leave_type_id": leave_type, "total_days": 5})
        assert resp.status_code == 404
        resp = client.post("/api/leave_balances", headers=_bearer(token), json={
            "employee_id": seed_employee["employee_id"], "leave_type_id": 987654, "total_days": 5})
        assert resp.status_code == 400


class TestHolidaysInTheApp:
    def test_leave_edit_access_adds_and_removes(self, client, custom_lead, role_access, db_engine):
        role_access("parity_lead", "leaves", "edit")
        token = _admin_token(client, custom_lead["username"], custom_lead["password"])
        cur = db_engine.cursor()
        cur.execute("DELETE FROM holidays WHERE date='2099-12-24'")
        db_engine.commit()
        resp = client.post("/api/holidays", json={"date": "2099-12-24", "name": "Parity Eve"},
                           headers=_bearer(token))
        assert resp.status_code == 200, resp.get_data(as_text=True)
        cur.execute("SELECT id FROM holidays WHERE date='2099-12-24'")
        hid = cur.fetchone()[0]
        assert client.delete(f"/api/holidays/{hid}", headers=_bearer(token)).status_code == 200
        cur.close()

    @pytest.mark.parametrize("payload", [{"date": "", "name": "X"}, {"date": "25-12-2099", "name": "X"},
                                         {"date": "2099-12-25", "name": "X" * 101}])
    def test_bad_holidays_are_refused(self, client, seed_admin, payload):
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        resp = client.post("/api/holidays", json=payload, headers=_bearer(token))
        assert resp.status_code == 400
        assert resp.get_json()["msg"].startswith("Validation error:")


class TestTicketsInTheApp:
    @pytest.fixture
    def ticket(self, db_engine, seed_employee):
        cur = db_engine.cursor()
        cur.execute("UPDATE employees SET email='tst001@test.local' WHERE employee_id=%s",
                    (seed_employee["employee_id"],))
        cur.execute("INSERT INTO tickets (employee_id, category, subject, description, priority) "
                    "VALUES (%s, 'IT', '<b>Laptop</b>', 'Broken', 'High') RETURNING id",
                    (seed_employee["employee_id"],))
        tid = cur.fetchone()[0]
        db_engine.commit()
        yield tid
        cur.execute("DELETE FROM tickets WHERE id=%s", (tid,))
        db_engine.commit()
        cur.close()

    def test_tickets_access_lets_a_company_made_role_reply(self, client, custom_lead, role_access, ticket,
                                                           mocker):
        role_access("parity_lead", "tickets", "edit")
        mocker.patch("blueprints.tickets.get_email_config", return_value={"host": "smtp.test"})
        sent = mocker.patch("blueprints.tickets.send_email_async")
        token = _admin_token(client, custom_lead["username"], custom_lead["password"])
        assert ticket in {t["id"] for t in client.get("/api/tickets", headers=_bearer(token)).get_json()["tickets"]}
        resp = client.post(f"/api/tickets/{ticket}/action", headers=_bearer(token),
                           json={"status": "Resolved", "admin_response": "Fixed <i>now</i> & done"})
        assert resp.status_code == 200, resp.get_data(as_text=True)
        # Same reply email as the website, with what people typed escaped.
        assert sent.call_count == 1
        html = sent.call_args[0][2]
        assert "Fixed &lt;i&gt;now&lt;/i&gt; &amp; done" in html and "<i>now" not in html
        assert "&lt;b&gt;Laptop&lt;/b&gt;" in html

    def test_view_access_cannot_reply(self, client, custom_lead, role_access, ticket):
        role_access("parity_lead", "tickets", "view")
        token = _admin_token(client, custom_lead["username"], custom_lead["password"])
        assert client.get("/api/tickets", headers=_bearer(token)).status_code == 200
        resp = client.post(f"/api/tickets/{ticket}/action", headers=_bearer(token), json={"status": "Closed"})
        assert resp.status_code == 403

    def test_hr_cannot_reply_outside_its_team(self, client, seed_hr_admin, role_access, ticket):
        role_access("hr", "tickets", "edit")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        resp = client.post(f"/api/tickets/{ticket}/action", headers=_bearer(token), json={"status": "Closed"})
        assert resp.status_code == 404

    def test_bad_status_is_refused(self, client, seed_admin, ticket):
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        resp = client.post(f"/api/tickets/{ticket}/action", headers=_bearer(token), json={"status": "Gone"})
        assert resp.status_code == 400
        assert resp.get_json()["msg"].startswith("Validation error:")
