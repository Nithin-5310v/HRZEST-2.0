"""Changing an admin's own email needs the password the session signed in with
(or an authenticator code), and the address it replaces is told
(utils/account_email.py; security review 2026-11-27, finding 3).

That email is where sign-in codes and password-reset links go: changing it
from a bare session -- a stolen cookie, a borrowed laptop -- handed the next
password reset to whoever did it, and nobody was told.
"""
import os

import pyotp
import pytest
from flask import g, session

from extensions import app as flask_app
from utils import email_utils
from utils.auth import check_own_password, generate_password_hash
from utils.helpers.crypto import encrypt_pii

TENANT_SCHEMA = os.environ["DB_NAME"]


def _sign_in(client, seed_admin):
    client.post("/login", data={"identifier": seed_admin["username"], "password": seed_admin["password"]})


def _email(db_engine, username):
    cur = db_engine.cursor()
    cur.execute("SELECT email FROM admin_users WHERE username=%s", (username,))
    row = cur.fetchone()
    cur.close()
    return row[0] if row else None


@pytest.fixture
def mail(monkeypatch):
    """Every email the change sends, instead of sending it."""
    sent = []
    monkeypatch.setattr(email_utils, "get_email_config", lambda: {"host": "smtp.test"})
    monkeypatch.setattr(email_utils, "send_email_async", lambda to, subject, body, cfg: sent.append((to, subject, body)))
    return sent


@pytest.fixture
def events(monkeypatch):
    import extensions
    seen = []
    real = extensions.log_security_event
    monkeypatch.setattr(extensions, "log_security_event",
                        lambda et, msg, **f: (seen.append(et), real(et, msg, **f))[-1])
    return seen


@pytest.fixture
def restore_email(db_engine, seed_admin):
    yield
    cur = db_engine.cursor()
    cur.execute("UPDATE admin_users SET email='admin@test.local', totp_secret=NULL, totp_enabled=0, oauth_provider=NULL "
                "WHERE username=%s", (seed_admin["username"],))
    db_engine.commit()
    cur.close()


@pytest.mark.usefixtures("restore_email")
class TestSettingsRecoveryEmail:
    def _post(self, client, email, password=None):
        data = {"recovery_email": email}
        if password is not None:
            data["current_password"] = password
        return client.post("/admin_set_recovery_email", data=data)

    @pytest.mark.parametrize("password", [None, "", "not-my-password", "123456"])
    def test_without_the_password_nothing_changes(self, client, seed_admin, db_engine, mail, events, password):
        _sign_in(client, seed_admin)
        r = self._post(client, "attacker@evil.example", password)
        assert r.status_code == 302 and "email_error=password" in r.headers["Location"]
        assert _email(db_engine, seed_admin["username"]) == "admin@test.local"
        assert mail == [] and "auth.recovery_email_change_refused" in events

    def test_with_the_password_it_changes_and_the_old_address_is_told(self, client, seed_admin, db_engine, mail, events):
        _sign_in(client, seed_admin)
        r = self._post(client, "new.admin@acme.example", seed_admin["password"])
        assert "email_ok=1" in r.headers["Location"]
        assert _email(db_engine, seed_admin["username"]) == "new.admin@acme.example"
        [(to, subject, body)] = mail
        assert to == "admin@test.local" and "changed" in subject.lower()
        assert "n***@acme.example" in body and "new.admin@acme.example" not in body
        assert "auth.recovery_email_changed" in events

    def _authenticator(self, db_engine, username, google):
        secret = pyotp.random_base32()
        cur = db_engine.cursor()
        cur.execute("UPDATE admin_users SET totp_secret=%s, totp_enabled=1, oauth_provider=%s WHERE username=%s",
                    (encrypt_pii(secret), "google" if google else None, username))
        db_engine.commit()
        cur.close()
        return pyotp.TOTP(secret)

    def test_an_account_that_signs_in_with_google_confirms_with_its_authenticator(self, client, seed_admin,
                                                                                  db_engine, mail):
        """Its stored password is random and unusable; admin sessions must enrol an authenticator."""
        totp = self._authenticator(db_engine, seed_admin["username"], google=True)
        _sign_in(client, seed_admin)
        r = self._post(client, "otp.admin@acme.example", totp.now())
        assert "email_ok=1" in r.headers["Location"]
        assert _email(db_engine, seed_admin["username"]) == "otp.admin@acme.example"

    def test_an_account_with_a_password_must_give_the_password(self, client, seed_admin, db_engine, mail):
        """A bare session can enrol an authenticator on an account that has none
        (/api/settings/2fa/setup): its code must not stand in for the password."""
        totp = self._authenticator(db_engine, seed_admin["username"], google=False)
        _sign_in(client, seed_admin)
        r = self._post(client, "otp.admin@acme.example", totp.now())
        assert "email_error=password" in r.headers["Location"]
        assert _email(db_engine, seed_admin["username"]) == "admin@test.local" and mail == []

    def test_saving_the_same_address_asks_for_nothing(self, client, seed_admin, db_engine, mail):
        _sign_in(client, seed_admin)
        r = self._post(client, "ADMIN@test.local")
        assert "email_ok=1" in r.headers["Location"] and mail == []
        assert _email(db_engine, seed_admin["username"]) == "admin@test.local"

    @pytest.mark.parametrize("email", ["not-an-email", "a@b", "x@y.z, other@evil.example", "a" * 150 + "@x.example"])
    def test_a_malformed_address_is_refused(self, client, seed_admin, db_engine, email):
        _sign_in(client, seed_admin)
        r = self._post(client, email, seed_admin["password"])
        assert "email_error=invalid" in r.headers["Location"]
        assert _email(db_engine, seed_admin["username"]) == "admin@test.local"


class TestWhichPassword:
    def test_a_role_holder_confirms_with_the_password_they_sign_in_with(self, seed_employee, db_engine):
        """HR and other role-holders sign in with their employee password; their
        admin_users row has a random one they never see."""
        cur = db_engine.cursor()
        cur.execute("INSERT INTO admin_users (username, password, role, email, is_active) VALUES (%s,%s,'hr',%s,1) "
                    "ON CONFLICT (username) DO UPDATE SET password=EXCLUDED.password",
                    ("TST001", generate_password_hash("random-never-shown-9f3a"), "emp@test.local"))
        db_engine.commit()
        try:
            with flask_app.test_request_context():
                g.tenant_db = TENANT_SCHEMA
                session["admin_username"] = "TST001"
                session["_pwv"] = ["employees", "TST001", ""]
                assert check_own_password(seed_employee["password"])
                assert not check_own_password("random-never-shown-9f3a")
                session["_pwv"] = ["admin_users", "TST001", ""]
                assert check_own_password("random-never-shown-9f3a")
                assert not check_own_password("")
        finally:
            cur.execute("DELETE FROM admin_users WHERE username='TST001'")
            db_engine.commit()
            cur.close()


class TestNotice:
    def test_everything_in_the_notice_is_escaped(self):
        body = email_utils.build_email_changed_email("<b>boss</b>", "a***@x.example", "<script>", "now")
        assert "<b>boss</b>" not in body and "&lt;b&gt;boss&lt;/b&gt;" in body and "<script>" not in body

    @pytest.mark.parametrize("old, new", [("", "new@x.example"), (None, "new@x.example"), ("Same@X.example", "same@x.example")])
    def test_no_notice_without_an_old_address_or_a_real_change(self, mail, old, new):
        email_utils.notify_email_changed(old, "boss", new, "203.0.113.5")
        assert mail == []
