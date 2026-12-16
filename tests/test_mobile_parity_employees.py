"""The app's employee add, edit and profile go through the website's own
functions (registration.create_employee, manage.save_employee_edit,
manage.employee_profile_context), so the same fields and rules apply:
team scope, masked ID/bank numbers below the owner, only the owner changes a
role-holder's sign-in email, only non-HR callers reassign the HR, an HR's new
hire is theirs, a QR code and leave balances for every new employee."""
import os

import pytest

from extensions import app as flask_app

QR_FOLDER = os.path.join(flask_app.root_path, "private_uploads", "qrcodes")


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
def made_ids(db_engine):
    """Employee IDs a test creates; removed afterwards with their rows and files."""
    ids = []
    yield ids
    cur = db_engine.cursor()
    for emp_id in ids:
        for table in ("leave_balances", "salary_config", "employee_education"):
            cur.execute(f"DELETE FROM {table} WHERE employee_id=%s", (emp_id,))  # nosec B608 -- fixed names
        cur.execute("DELETE FROM employee_onboarding_tasks WHERE onboarding_id IN "
                    "(SELECT id FROM employee_onboarding WHERE employee_id=%s)", (emp_id,))
        cur.execute("DELETE FROM employee_onboarding WHERE employee_id=%s", (emp_id,))
        cur.execute("DELETE FROM employees WHERE employee_id=%s", (emp_id,))
        qr = os.path.join(QR_FOLDER, emp_id + ".png")
        if os.path.exists(qr):
            os.remove(qr)
    db_engine.commit()
    cur.close()


def _row(db_engine, emp_id, cols):
    cur = db_engine.cursor()
    cur.execute(f"SELECT {cols} FROM employees WHERE employee_id=%s", (emp_id,))  # nosec B608 -- test-only
    row = cur.fetchone()
    cur.close()
    return row


class TestProfileInTheApp:
    @pytest.fixture
    def pii_employee(self, db_engine, seed_assigned_employee):
        from utils.helpers import encrypt_pii
        cur = db_engine.cursor()
        cur.execute("UPDATE employees SET aadhar_number=%s, bank_account=%s, city=%s, department='Ops' "
                    "WHERE employee_id=%s",
                    (encrypt_pii("123412341234"), encrypt_pii("9988776655"), encrypt_pii("Pune"),
                     seed_assigned_employee["employee_id"]))
        cur.execute("INSERT INTO salary_config (employee_id, salary_per_day) VALUES (%s, %s) "
                    "ON CONFLICT (employee_id) DO NOTHING", (seed_assigned_employee["employee_id"], None))
        db_engine.commit()
        cur.close()
        yield seed_assigned_employee
        cur = db_engine.cursor()
        cur.execute("DELETE FROM salary_config WHERE employee_id=%s", (seed_assigned_employee["employee_id"],))
        db_engine.commit()
        cur.close()

    def test_owner_sees_the_full_profile(self, client, seed_admin, pii_employee):
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        resp = client.get(f"/api/employees/{pii_employee['employee_id']}", headers=_bearer(token))
        body = resp.get_json()
        assert resp.status_code == 200, body
        emp = body["employee"]
        assert emp["aadhar_number"] == "123412341234" and emp["bank_account"] == "9988776655"
        assert emp["city"] == "Pune" and emp["department"] == "Ops"
        assert body["pii_masked"] is False
        assert {"month", "recent_attendance", "leave_used", "pending_leaves", "open_tickets"} <= set(body)

    def test_hr_sees_its_team_with_numbers_masked(self, client, seed_hr_admin, pii_employee, seed_employee,
                                                  role_access):
        role_access("hr", "employees", "view")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        resp = client.get(f"/api/employees/{pii_employee['employee_id']}", headers=_bearer(token))
        emp = resp.get_json()["employee"]
        assert resp.status_code == 200
        assert emp["aadhar_number"] == "********1234" and emp["bank_account"] == "******6655"
        assert emp["city"] == "Pune"          # the rest of the profile, as on the website
        outside = client.get(f"/api/employees/{seed_employee['employee_id']}", headers=_bearer(token))
        assert outside.status_code == 404

    def test_no_employees_access_is_refused(self, client, seed_hr_admin, pii_employee, role_access):
        role_access("hr", "employees", "none")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        assert client.get(f"/api/employees/{pii_employee['employee_id']}",
                          headers=_bearer(token)).status_code == 403


class TestEditInTheApp:
    def test_only_the_fields_sent_change(self, client, seed_admin, seed_employee, db_engine):
        before = _row(db_engine, seed_employee["employee_id"], "name, email, date_of_joining")
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        resp = client.put(f"/api/employees/{seed_employee['employee_id']}", headers=_bearer(token),
                          json={"department": "Finance", "city": "Mysuru", "work_mode": "wfh"})
        assert resp.status_code == 200, resp.get_data(as_text=True)
        after = _row(db_engine, seed_employee["employee_id"], "name, email, date_of_joining, department, work_mode")
        assert after[:3] == before            # untouched: older app versions send only some fields
        assert after[3:] == ("Finance", "wfh")
        detail = client.get(f"/api/employees/{seed_employee['employee_id']}", headers=_bearer(token)).get_json()
        assert detail["employee"]["city"] == "Mysuru"

    def test_access_role_never_changes(self, client, seed_admin, seed_employee, db_engine):
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        client.put(f"/api/employees/{seed_employee['employee_id']}", headers=_bearer(token),
                   json={"name": "Test Employee", "access_role": "admin"})
        assert _row(db_engine, seed_employee["employee_id"], "access_role")[0] is None

    @pytest.mark.parametrize("change", [
        {"name": ""}, {"date_of_joining": "01-04-2026"}, {"dob": "yesterday"}, {"work_mode": "moon"},
        {"shift_id": "night"}, {"work_lat": "north"}, {"role": "x" * 101},
    ])
    def test_bad_values_are_refused(self, client, seed_admin, seed_employee, change):
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        resp = client.put(f"/api/employees/{seed_employee['employee_id']}", headers=_bearer(token), json=change)
        assert resp.status_code == 400
        assert resp.get_json()["msg"].startswith("Validation error:")

    def test_hr_cannot_change_a_role_holders_email_but_the_owner_can(
            self, client, seed_admin, seed_hr_admin, seed_assigned_employee, role_access, db_engine):
        role_access("hr", "employees", "edit")
        emp_id = seed_assigned_employee["employee_id"]
        cur = db_engine.cursor()
        cur.execute("UPDATE employees SET access_role='manager' WHERE employee_id=%s", (emp_id,))
        db_engine.commit()
        try:
            hr = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
            resp = client.put(f"/api/employees/{emp_id}", headers=_bearer(hr),
                              json={"email": "taken-over@test.local"})
            assert resp.status_code == 403
            assert resp.get_json()["msg"].startswith("Access denied:")
            owner = _admin_token(client, seed_admin["username"], seed_admin["password"])
            resp = client.put(f"/api/employees/{emp_id}", headers=_bearer(owner),
                              json={"email": "new-address@test.local"})
            assert resp.status_code == 200, resp.get_data(as_text=True)
        finally:
            cur.execute("UPDATE employees SET access_role=NULL WHERE employee_id=%s", (emp_id,))
            db_engine.commit()
            cur.close()

    def test_hr_cannot_reassign_the_hr(self, client, seed_hr_admin, seed_assigned_employee, role_access,
                                       db_engine):
        role_access("hr", "employees", "edit")
        hr = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        resp = client.put(f"/api/employees/{seed_assigned_employee['employee_id']}", headers=_bearer(hr),
                          json={"assigned_hr_username": ""})
        assert resp.status_code == 200
        assert _row(db_engine, seed_assigned_employee["employee_id"], "assigned_hr_username")[0] == \
            seed_hr_admin["username"]

    def test_owner_reassigns_only_to_a_real_hr(self, client, seed_admin, seed_hr_admin, seed_employee,
                                               db_engine):
        owner = _admin_token(client, seed_admin["username"], seed_admin["password"])
        emp_id = seed_employee["employee_id"]
        try:
            client.put(f"/api/employees/{emp_id}", headers=_bearer(owner),
                       json={"assigned_hr_username": "nobody-at-all"})
            assert _row(db_engine, emp_id, "assigned_hr_username")[0] is None
            client.put(f"/api/employees/{emp_id}", headers=_bearer(owner),
                       json={"assigned_hr_username": seed_hr_admin["username"]})
            assert _row(db_engine, emp_id, "assigned_hr_username")[0] == seed_hr_admin["username"]
        finally:
            cur = db_engine.cursor()
            cur.execute("UPDATE employees SET assigned_hr_username=NULL WHERE employee_id=%s", (emp_id,))
            db_engine.commit()
            cur.close()


class TestAddInTheApp:
    def test_an_hr_hire_is_theirs_with_qr_and_leave(self, client, seed_hr_admin, role_access, made_ids,
                                                    db_engine):
        role_access("hr", "employees", "edit")
        made_ids.append("PARADD001")
        hr = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        resp = client.post("/api/employee/signup", headers=_bearer(hr), json={
            "employee_id": "paradd001", "name": "Parity Add", "password": "Lantern@Kettle-77",
            "department": "Ops", "shift_id": "", "city": "Pune", "work_mode": "office"})
        body = resp.get_json()
        assert resp.status_code == 200, body
        assert body["employee_id"] == "PARADD001"
        hr_user, qr, force = _row(db_engine, "PARADD001", "assigned_hr_username, qr_code, force_pin_change")
        assert hr_user == seed_hr_admin["username"]      # the HR can see and manage their hire
        assert qr                                         # a QR code, like the website
        assert force == 0                                 # the admin typed the password
        cur = db_engine.cursor()
        cur.execute("SELECT COUNT(*) FROM leave_balances WHERE employee_id='PARADD001'")
        active = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM leave_types WHERE is_active=1")
        assert active == cur.fetchone()[0]
        cur.close()

    def test_blank_password_makes_a_random_one_to_change(self, client, seed_admin, made_ids, db_engine):
        made_ids.append("PARADD002")
        owner = _admin_token(client, seed_admin["username"], seed_admin["password"])
        resp = client.post("/api/employee/signup", headers=_bearer(owner),
                           json={"employee_id": "PARADD002", "name": "Parity Random", "password": ""})
        body = resp.get_json()
        assert resp.status_code == 200, body
        assert body["initial_password"]
        assert _row(db_engine, "PARADD002", "force_pin_change")[0] == 1

    def test_a_taken_numbered_id_steps_to_the_next(self, client, seed_admin, made_ids):
        made_ids.extend(["PARSTEP1", "PARSTEP2"])
        owner = _admin_token(client, seed_admin["username"], seed_admin["password"])
        first = client.post("/api/employee/signup", headers=_bearer(owner),
                            json={"employee_id": "PARSTEP1", "name": "Step One", "password": ""})
        assert first.status_code == 200
        second = client.post("/api/employee/signup", headers=_bearer(owner),
                             json={"employee_id": "PARSTEP1", "name": "Step Two", "password": ""})
        assert second.status_code == 200
        assert second.get_json()["employee_id"] == "PARSTEP2"

    def test_salary_needs_payroll_edit(self, client, seed_hr_admin, role_access, made_ids, db_engine):
        role_access("hr", "employees", "edit")
        role_access("hr", "payroll", "view")
        made_ids.append("PARSAL01")
        hr = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        resp = client.post("/api/employee/signup", headers=_bearer(hr), json={
            "employee_id": "PARSAL01", "name": "Parity Salary", "password": "", "monthly_salary": "50000"})
        assert resp.status_code == 200
        cur = db_engine.cursor()
        cur.execute("SELECT COUNT(*) FROM salary_config WHERE employee_id='PARSAL01'")
        assert cur.fetchone()[0] == 0
        cur.close()

    @pytest.mark.parametrize("change", [
        {"name": ""}, {"employee_id": "bad id!"}, {"date_of_joining": "soon"}, {"work_mode": "moon"},
        {"monthly_salary": "lots"}, {"password": "short"},
    ])
    def test_bad_values_are_refused(self, client, seed_admin, change):
        owner = _admin_token(client, seed_admin["username"], seed_admin["password"])
        payload = {"employee_id": "PARBAD01", "name": "Parity Bad", "password": ""}
        payload.update(change)
        resp = client.post("/api/employee/signup", headers=_bearer(owner), json=payload)
        assert resp.status_code == 400
        assert resp.get_json()["msg"].startswith("Validation error:")


class TestFormOptions:
    def test_owner_can_reassign_and_set_salary(self, client, seed_admin, seed_hr_admin):
        owner = _admin_token(client, seed_admin["username"], seed_admin["password"])
        body = client.get("/api/employees/form_options", headers=_bearer(owner)).get_json()
        assert body["can_reassign_hr"] is True and body["can_set_salary"] is True
        assert seed_hr_admin["username"] in {h["username"] for h in body["hr_options"]}
        assert [m["value"] for m in body["work_modes"]] == ["office", "wfh"]

    def test_hr_gets_its_team_and_no_reassign(self, client, seed_hr_admin, seed_employee, seed_assigned_employee,
                                              role_access):
        role_access("hr", "employees", "edit")
        role_access("hr", "payroll", "none")
        hr = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        body = client.get("/api/employees/form_options", headers=_bearer(hr)).get_json()
        assert body["can_reassign_hr"] is False and body["hr_options"] == []
        assert body["can_set_salary"] is False
        ids = {m["employee_id"] for m in body["managers"]}
        assert seed_assigned_employee["employee_id"] in ids and seed_employee["employee_id"] not in ids
