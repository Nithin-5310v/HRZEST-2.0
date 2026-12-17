"""Security review 2026-12-16: two account-takeover paths.

1. /force_change_pin set a new password without the current one for ANY
   employee session, not just one that had to change its password, so a
   stolen session could take the account (and pass the bank-detail check
   that asks for the password).
2. The app's PUT /api/employees/<id> (opened to Employees:edit in the mobile
   parity work) changed anyone's sign-in email with none of the website's
   guards, so HR could point a role-holder's or the owner's own profile's
   email at itself and reset the password from there. The app's DELETE also
   let a role-holder delete their own record.
"""
import pytest

from utils.auth import check_password_hash
from tests import test_mobile_parity_api as _parity

_admin_token, _bearer = _parity._admin_token, _parity._bearer
role_access = _parity.role_access   # the fixture, shared


def _employee_session(client, employee_id, forced=False):
    with client.session_transaction() as sess:
        sess["employee_id"] = employee_id
        sess["employee_name"] = "Test"
        if forced:
            sess["_fpc"] = True


def _password_hash(db_engine, employee_id):
    cur = db_engine.cursor()
    cur.execute("SELECT password FROM employees WHERE employee_id=%s", (employee_id,))
    value = cur.fetchone()[0]
    cur.close()
    return value


def _email_of(db_engine, employee_id):
    from utils.helpers import decrypt_pii
    cur = db_engine.cursor()
    cur.execute("SELECT email FROM employees WHERE employee_id=%s", (employee_id,))
    value = decrypt_pii(cur.fetchone()[0])
    cur.close()
    return value


# ── 1. /force_change_pin ─────────────────────────────────────────────
class TestForceChangeOnlyWhenForced:
    def test_plain_session_cannot_set_a_password_there(self, client, seed_employee, db_engine):
        _employee_session(client, seed_employee["employee_id"])
        before = _password_hash(db_engine, seed_employee["employee_id"])
        resp = client.post("/force_change_pin", data={
            "new_password": "Takeover@Pass-2026", "confirm_password": "Takeover@Pass-2026",
        })
        assert resp.status_code == 302
        assert "my-profile" in resp.headers["Location"]
        assert _password_hash(db_engine, seed_employee["employee_id"]) == before
        assert client.get("/force_change_pin").status_code == 302

    def test_a_forced_sign_in_still_sets_it(self, client, seed_employee, db_engine):
        _employee_session(client, seed_employee["employee_id"], forced=True)
        resp = client.post("/force_change_pin", data={
            "new_password": "Forced@Change-2026", "confirm_password": "Forced@Change-2026",
        })
        assert resp.status_code == 302
        assert check_password_hash(_password_hash(db_engine, seed_employee["employee_id"]),
                                   "Forced@Change-2026")

    def test_a_reset_flagged_on_the_record_is_honoured(self, client, seed_employee, db_engine):
        # HR reset the password while the employee was signed in: no _fpc in
        # the session, but the record asks for a new one.
        cur = db_engine.cursor()
        cur.execute("UPDATE employees SET force_pin_change=1 WHERE employee_id=%s",
                    (seed_employee["employee_id"],))
        cur.close()
        _employee_session(client, seed_employee["employee_id"])
        assert client.get("/force_change_pin").status_code == 200


# ── 2. the app's employee edit and delete ────────────────────────────
@pytest.fixture
def role_holder(db_engine, seed_hr_admin):
    """TST003: in test_hr_admin's team and holding an access role."""
    from utils.auth import generate_password_hash
    from utils.helpers import encrypt_contact
    enc, bidx = encrypt_contact("email", "holder@test.local")
    cur = db_engine.cursor()
    cur.execute(
        "INSERT INTO employees (employee_id, name, email, email_bidx, password, force_pin_change, "
        "assigned_hr_username, access_role) VALUES (%s,%s,%s,%s,%s,0,%s,%s) "
        "ON CONFLICT (employee_id) DO UPDATE SET email=EXCLUDED.email, email_bidx=EXCLUDED.email_bidx, "
        "assigned_hr_username=EXCLUDED.assigned_hr_username, access_role=EXCLUDED.access_role",
        ("TST003", "Role Holder", enc, bidx, generate_password_hash("Holder@Pass-2026"),
         seed_hr_admin["username"], "hr"),
    )
    yield "TST003"
    cur.execute("DELETE FROM employees WHERE employee_id='TST003'")
    cur.close()


@pytest.fixture
def owner_profile(db_engine, seed_admin, seed_hr_admin):
    """TST004: the owner's own employee profile (admin_users.linked_employee_id),
    in test_hr_admin's team, with no access role."""
    from utils.auth import generate_password_hash
    from utils.helpers import encrypt_contact
    enc, bidx = encrypt_contact("email", "owner.profile@test.local")
    cur = db_engine.cursor()
    cur.execute(
        "INSERT INTO employees (employee_id, name, email, email_bidx, password, force_pin_change, "
        "assigned_hr_username) VALUES (%s,%s,%s,%s,%s,0,%s) "
        "ON CONFLICT (employee_id) DO UPDATE SET email=EXCLUDED.email, email_bidx=EXCLUDED.email_bidx, "
        "assigned_hr_username=EXCLUDED.assigned_hr_username, access_role=NULL",
        ("TST004", "Owner Profile", enc, bidx, generate_password_hash("Owner@Profile-2026"),
         seed_hr_admin["username"]),
    )
    cur.execute("UPDATE admin_users SET linked_employee_id='TST004' WHERE username=%s",
                (seed_admin["username"],))
    yield "TST004"
    cur.execute("UPDATE admin_users SET linked_employee_id=NULL WHERE username=%s", (seed_admin["username"],))
    cur.execute("DELETE FROM employees WHERE employee_id='TST004'")
    cur.close()


@pytest.fixture
def hr_with_own_record(db_engine):
    """An HR login whose username is its own employee id (TST005)."""
    from utils.auth import HR_ROLE, generate_password_hash
    from utils.helpers import encrypt_contact
    enc, bidx = encrypt_contact("email", "self.hr@test.local")
    cur = db_engine.cursor()
    cur.execute("DELETE FROM login_attempts WHERE identifier IN ('TST005', 'tst005')")
    cur.execute(
        "INSERT INTO employees (employee_id, name, email, email_bidx, password, force_pin_change, access_role) "
        "VALUES (%s,%s,%s,%s,%s,0,%s) ON CONFLICT (employee_id) DO UPDATE SET email=EXCLUDED.email, "
        "email_bidx=EXCLUDED.email_bidx, access_role=EXCLUDED.access_role",
        ("TST005", "Self HR", enc, bidx, generate_password_hash("SelfHr@Pass-2026"), "hr"),
    )
    cur.execute(
        "INSERT INTO admin_users (username, password, role, email, is_active) VALUES (%s,%s,%s,%s,1) "
        "ON CONFLICT (username) DO UPDATE SET password=EXCLUDED.password, role=EXCLUDED.role, is_active=1",
        ("TST005", generate_password_hash("SelfHr@Pass-2026"), HR_ROLE, "self.hr@test.local"),
    )
    yield {"username": "TST005", "password": "SelfHr@Pass-2026"}
    cur.execute("DELETE FROM admin_users WHERE username='TST005'")
    cur.execute("DELETE FROM employees WHERE employee_id='TST005'")
    cur.close()


@pytest.fixture
def sent_mail(monkeypatch):
    sent = []
    import utils.email_utils as email_utils
    monkeypatch.setattr(email_utils, "send_email_async",
                        lambda to, subject, body, cfg=None, *a, **k: sent.append((to, subject)))
    return sent


def _edit(client, token, emp_id, email, name="Edited Name"):
    return client.put(f"/api/employees/{emp_id}", headers=_bearer(token),
                      json={"name": name, "email": email, "role": "", "date_of_joining": ""})


class TestAppEmailChangeGuard:
    def test_hr_cannot_repoint_a_role_holders_email(self, client, db_engine, seed_hr_admin,
                                                    role_holder, role_access, sent_mail):
        role_access("hr", "employees", "edit")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        resp = _edit(client, token, role_holder, "attacker@evil.test")
        assert resp.status_code == 403, resp.get_data(as_text=True)
        assert _email_of(db_engine, role_holder) == "holder@test.local"

    def test_hr_cannot_repoint_the_owners_own_profile(self, client, db_engine, seed_hr_admin,
                                                      owner_profile, role_access, sent_mail):
        role_access("hr", "employees", "edit")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        resp = _edit(client, token, owner_profile, "attacker@evil.test")
        assert resp.status_code == 403
        assert _email_of(db_engine, owner_profile) == "owner.profile@test.local"

    def test_hr_cannot_repoint_its_own_email(self, client, db_engine, hr_with_own_record,
                                             role_access, sent_mail):
        role_access("hr", "employees", "edit")
        token = _admin_token(client, hr_with_own_record["username"], hr_with_own_record["password"])
        resp = _edit(client, token, "TST005", "elsewhere@evil.test")
        assert resp.status_code == 403
        assert _email_of(db_engine, "TST005") == "self.hr@test.local"

    def test_other_fields_still_save_for_a_role_holder(self, client, db_engine, seed_hr_admin,
                                                       role_holder, role_access, sent_mail):
        role_access("hr", "employees", "edit")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        resp = _edit(client, token, role_holder, "holder@test.local", name="Holder Renamed")
        assert resp.status_code == 200, resp.get_data(as_text=True)
        assert sent_mail == []

    def test_ordinary_employee_change_is_audited_and_told(
            self, client, db_engine, seed_hr_admin, seed_assigned_employee, role_access, sent_mail):
        role_access("hr", "employees", "edit")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        emp = seed_assigned_employee["employee_id"]
        old = _email_of(db_engine, emp)
        resp = _edit(client, token, emp, "new.address@test.local")
        assert resp.status_code == 200, resp.get_data(as_text=True)
        assert _email_of(db_engine, emp) == "new.address@test.local"
        assert [to for to, _ in sent_mail] == [old]
        cur = db_engine.cursor()
        cur.execute("SELECT 1 FROM audit_logs WHERE action='change_employee_email' AND target_id=%s", (emp,))
        assert cur.fetchone() is not None
        cur.close()

    def test_the_owner_may_change_a_role_holders_email(self, client, db_engine, seed_admin,
                                                       role_holder, sent_mail):
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        resp = _edit(client, token, role_holder, "holder.new@test.local")
        assert resp.status_code == 200, resp.get_data(as_text=True)
        assert _email_of(db_engine, role_holder) == "holder.new@test.local"
        assert [to for to, _ in sent_mail] == ["holder@test.local"]


class TestAppDeleteOwnRecord:
    def test_hr_cannot_delete_its_own_record(self, client, db_engine, hr_with_own_record, role_access):
        role_access("hr", "employees", "edit")
        token = _admin_token(client, hr_with_own_record["username"], hr_with_own_record["password"])
        resp = client.delete("/api/employees/TST005", headers=_bearer(token))
        assert resp.status_code == 403
        cur = db_engine.cursor()
        cur.execute("SELECT 1 FROM employees WHERE employee_id='TST005'")
        assert cur.fetchone() is not None
        cur.close()


class TestWebGuardCoversTheOwnersProfile:
    def test_helper_refuses_a_linked_profile_for_hr_but_not_the_owner(
            self, client, owner_profile, seed_hr_admin, seed_admin):
        from utils.helpers import employee_email_change_refused
        app = client.application
        with app.test_request_context("/"):
            from flask import session
            session["admin_logged_in"] = True
            session["admin_username"] = seed_hr_admin["username"]
            session["admin_role"] = "hr"
            assert employee_email_change_refused(owner_profile) == "linked to an admin login"
        with app.test_request_context("/"):
            from flask import session
            session["admin_logged_in"] = True
            session["admin_username"] = seed_admin["username"]
            session["admin_role"] = "admin"
            assert employee_email_change_refused(owner_profile) is None
