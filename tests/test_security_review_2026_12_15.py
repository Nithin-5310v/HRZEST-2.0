"""Security review 2026-12-15, sign-in and sessions: a reset link already
sent stops working once the password or the recovery email changes; the
free-registration check honours logout and password resets the way the
platform console does; a deleted company's open sessions end."""
import secrets

import pytest

from extensions import app as flask_app
from tests.test_auth_hardening import _make_tenant
from tests.test_platform_admin import PA_USERNAME, _login_platform_admin

_FREE_PLAN_INPUT = 'name="signup_plan" value="free"'


def _one(db_engine, sql, params):
    cur = db_engine.cursor()
    cur.execute(sql, params)
    row = cur.fetchone()
    cur.close()
    return row


def _run(db_engine, sql, params=()):
    cur = db_engine.cursor()
    cur.execute(sql, params)
    cur.close()
    db_engine.commit()


class TestResetLinks:
    def test_a_password_change_ends_an_outstanding_reset_link(self, db_engine, seed_admin, seed_employee):
        from utils.auth import record_password_change
        from utils.helpers import _db
        _run(db_engine, "UPDATE admin_users SET reset_token='pending-a', reset_token_expiry=NOW() + INTERVAL '1 hour' "
                        "WHERE username=%s", (seed_admin["username"],))
        _run(db_engine, "UPDATE employees SET reset_token='pending-e', reset_token_expiry=NOW() + INTERVAL '1 hour' "
                        "WHERE employee_id=%s", (seed_employee["employee_id"],))
        with flask_app.test_request_context():
            with _db() as (cur, conn):
                record_password_change(cur, "admin_users", seed_admin["username"])
                record_password_change(cur, "employees", seed_employee["employee_id"])
                conn.commit()
        assert _one(db_engine, "SELECT reset_token, reset_token_expiry FROM admin_users WHERE username=%s",
                    (seed_admin["username"],)) == (None, None)
        assert _one(db_engine, "SELECT reset_token, reset_token_expiry FROM employees WHERE employee_id=%s",
                    (seed_employee["employee_id"],)) == (None, None)

    def test_a_recovery_email_change_ends_an_outstanding_reset_link(self, client, db_engine, seed_admin):
        client.post("/login", data={"identifier": seed_admin["username"], "password": seed_admin["password"]})
        _run(db_engine, "UPDATE admin_users SET reset_token='pending-a', reset_token_expiry=NOW() + INTERVAL '1 hour' "
                        "WHERE username=%s", (seed_admin["username"],))
        client.post("/admin_set_recovery_email", data={"recovery_email": "moved-recovery@test.local",
                                                       "current_password": seed_admin["password"]})
        assert _one(db_engine, "SELECT email, reset_token FROM admin_users WHERE username=%s",
                    (seed_admin["username"],)) == ("moved-recovery@test.local", None)


class TestFreeRegistrationNeedsALiveOperatorSession:
    """platform_admin_session_active() runs the console's own checks."""

    @staticmethod
    def _free(client):
        return _FREE_PLAN_INPUT in client.get("/signup?free=1").get_data(as_text=True)

    def test_a_signed_out_copy_of_the_cookie_does_not_unlock_it(self, client):
        from utils.session_risk import revoke_session_id
        _login_platform_admin(client)
        sid = secrets.token_hex(16)
        with client.session_transaction() as sess:
            sess["_sid"] = sid
        assert self._free(client)
        with flask_app.test_request_context():
            revoke_session_id(sid, PA_USERNAME, "logout")
        assert not self._free(client)

    @pytest.mark.real_platform_admin_check
    def test_a_session_from_before_a_password_reset_does_not_unlock_it(self, client, db_engine):
        operator = "operator-free-reg-check"
        _run(db_engine, "INSERT INTO att_master.platform_admins (username, password, email) VALUES (%s,'x',%s)",
             (operator, "operator@free-reg.test"))
        try:
            _login_platform_admin(client, username=operator)
            with client.session_transaction() as sess:
                sess["platform_admin_pwv"] = ""          # signed in before any reset
            assert self._free(client)
            _run(db_engine, "UPDATE att_master.platform_admins SET password_changed_at=NOW() WHERE username=%s",
                 (operator,))
            assert not self._free(client)
        finally:
            _run(db_engine, "DELETE FROM att_master.platform_admins WHERE username=%s", (operator,))

    @pytest.mark.real_platform_admin_check
    def test_a_deleted_operators_session_does_not_unlock_it(self, client):
        _login_platform_admin(client, username="operator-who-was-deleted")
        assert not self._free(client)


class TestDeletedCompany:
    def test_its_open_sessions_end_instead_of_reaching_the_default_company(self, client, db_engine):
        slug, schema = _make_tenant(db_engine, "gonecorev")
        with client.session_transaction() as sess:
            sess.update({"tenant_db": schema, "tenant_slug": slug, "_tenant_status_checked_at": 0,
                         "admin_logged_in": True, "admin_username": "iso_admin", "admin_role": "admin"})
        assert client.get("/api/my/sessions").status_code != 403   # the company still exists
        with client.session_transaction() as sess:
            sess["_tenant_status_checked_at"] = 0
        _run(db_engine, "DELETE FROM att_master.tenants WHERE db_name=%s", (schema,))
        resp = client.get("/api/my/sessions")
        assert resp.status_code == 403
        with client.session_transaction() as sess:
            assert not sess.get("tenant_db") and not sess.get("admin_logged_in")
