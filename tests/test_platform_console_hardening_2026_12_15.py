"""Security review 2026-12-15, platform operator console (/super_admin):

* PLATFORM_ADMIN_ALLOWED_CIDRS: outside the list every console path is a
  404 and a platform.ip_denied event; an unparseable value refuses everyone;
* an authenticator app (TOTP) for operators: added only after a confirmed
  code, then asked for at every sign-in; single-use codes; 4 wrong codes
  lock it for 15 minutes; removing it needs the password and a code;
  PLATFORM_ADMIN_REQUIRE_TOTP sends an operator without one to add it;
* deleting or suspending a company and changing the rate need the password
  (and the code) confirmed in the last 15 minutes;
* scripts/seed_platform_admin.py --reset removes the authenticator app.
"""
import datetime
import io
import time

import pyotp
import pytest

from extensions import app as flask_app
from utils.auth import generate_password_hash

OPERATOR = "pa_hardening_operator"
PASSWORD = "Hd9#kPq2!vRt7wXz"
EMAIL = "pa-hardening@test.local"
INSIDE = "198.51.100.7"
OUTSIDE = "203.0.113.9"


def _run(db_engine, sql, params=()):
    cur = db_engine.cursor()
    cur.execute(sql, params)
    cur.close()
    db_engine.commit()


def _one(db_engine, sql, params=()):
    from database import raw_text
    cur = raw_text(db_engine.cursor())   # stored bytes, not transparently decrypted
    cur.execute(sql, params)
    row = cur.fetchone()
    cur.close()
    return row


def _totp_columns(db_engine):
    return _one(db_engine, "SELECT totp_secret, totp_last_step, totp_enabled_at FROM att_master.platform_admins "
                           "WHERE username=%s", (OPERATOR,))


@pytest.fixture
def operator(db_engine):
    _run(db_engine, "DELETE FROM att_master.platform_admins WHERE username=%s", (OPERATOR,))
    _run(db_engine, "DELETE FROM att_master.login_attempts WHERE identifier=%s", (OPERATOR,))
    _run(db_engine, "INSERT INTO att_master.platform_admins (username, password, email) VALUES (%s,%s,%s)",
         (OPERATOR, generate_password_hash(PASSWORD), EMAIL))
    yield OPERATOR
    _run(db_engine, "DELETE FROM att_master.platform_admins WHERE username=%s", (OPERATOR,))
    _run(db_engine, "DELETE FROM att_master.login_attempts WHERE identifier=%s", (OPERATOR,))


def _give_authenticator(db_engine):
    """The operator has added an authenticator app; returns its secret."""
    from utils.helpers import encrypt_pii
    secret = pyotp.random_base32()
    _run(db_engine, "UPDATE att_master.platform_admins SET totp_secret=%s, totp_last_step=NULL, "
                    "totp_enabled_at=NOW() WHERE username=%s", (encrypt_pii(secret), OPERATOR))
    return secret


def _wrong_code(secret):
    totp, now = pyotp.TOTP(secret), time.time()
    valid = {totp.at(now + offset * totp.interval) for offset in range(-3, 4)}
    return next(c for c in ("000000", "111111", "222222", "333333", "444444") if c not in valid)


def _password_step(client, **kw):
    """Username and password; MANDATORY_PLATFORM_ADMIN_MFA is off under
    tests/conftest.py, so this is the whole sign-in for an operator without
    an authenticator app."""
    return client.post("/super_admin/login", data={"username": OPERATOR, "password": PASSWORD}, **kw)


def _signed_in(client):
    with client.session_transaction() as sess:
        return bool(sess.get("platform_admin_logged_in"))


def _session_built_directly(client, totp=False):
    with client.session_transaction() as sess:
        sess.clear()
        sess.update({"platform_admin_logged_in": True, "platform_admin_username": OPERATOR,
                     "platform_admin_last_activity": time.time(), "platform_admin_totp": totp})


def _security_event_ids(db_engine):
    return _one(db_engine, "SELECT COALESCE(MAX(id), 0) FROM public.security_events")[0]


def _events(db_engine, after_id, event_type):
    from utils.async_writer import _write_queue
    _write_queue.join()
    cur = db_engine.cursor()
    cur.execute("SELECT ip, extra_json FROM public.security_events WHERE id > %s AND event_type=%s ORDER BY id",
                (after_id, event_type))
    rows = cur.fetchall()
    cur.close()
    return rows


# ── PLATFORM_ADMIN_ALLOWED_CIDRS ─────────────────────────────────────────────

class TestNetworkAllowList:
    CONSOLE_GETS = ("/super_admin/login", "/super_admin", "/super_admin/audit-log", "/superadmin",
                    "/super_admin/authenticator")

    @staticmethod
    def _from(ip):
        return {"environ_base": {"REMOTE_ADDR": ip}}

    def test_unset_leaves_the_console_as_it_was(self, client, monkeypatch):
        monkeypatch.delenv("PLATFORM_ADMIN_ALLOWED_CIDRS", raising=False)
        assert client.get("/super_admin/login", **self._from(OUTSIDE)).status_code == 200
        _session_built_directly(client)
        assert client.get("/super_admin", **self._from(OUTSIDE)).status_code == 200

    def test_inside_the_list_works_normally(self, client, operator, monkeypatch):
        monkeypatch.setenv("PLATFORM_ADMIN_ALLOWED_CIDRS", "192.0.2.0/24, 198.51.100.0/24")
        assert client.get("/super_admin/login", **self._from(INSIDE)).status_code == 200
        resp = _password_step(client, **self._from(INSIDE))
        assert resp.status_code == 302 and resp.headers["Location"] == "/super_admin"
        assert client.get("/super_admin", **self._from(INSIDE)).status_code == 200

    def test_outside_the_list_every_console_path_is_a_404_and_logged(
            self, client, db_engine, operator, monkeypatch):
        monkeypatch.setenv("PLATFORM_ADMIN_ALLOWED_CIDRS", "198.51.100.0/24")
        first = _security_event_ids(db_engine)
        for path in self.CONSOLE_GETS:
            assert client.get(path, **self._from(OUTSIDE)).status_code == 404, path
        # Sign-in and the code resend too: the password is never even checked.
        assert _password_step(client, **self._from(OUTSIDE)).status_code == 404
        assert not _signed_in(client)
        assert client.post("/super_admin/login/resend", **self._from(OUTSIDE)).status_code == 404
        # A signed-in operator's session is no use from there either.
        _session_built_directly(client)
        assert client.get("/super_admin", **self._from(OUTSIDE)).status_code == 404
        assert client.post("/super_admin/tenants/1/delete", data={"confirm_subdomain": "x"},
                           **self._from(OUTSIDE)).status_code == 404
        denied = _events(db_engine, first, "platform.ip_denied")
        assert len(denied) == len(self.CONSOLE_GETS) + 4
        assert {ip for ip, _extra in denied} == {OUTSIDE}

    def test_outside_the_list_the_session_cannot_register_free_companies(self, client, monkeypatch):
        _session_built_directly(client)
        free_plan = 'name="signup_plan" value="free"'
        assert free_plan in client.get("/signup?free=1", **self._from(INSIDE)).get_data(as_text=True)
        monkeypatch.setenv("PLATFORM_ADMIN_ALLOWED_CIDRS", "198.51.100.0/24")
        assert free_plan in client.get("/signup?free=1", **self._from(INSIDE)).get_data(as_text=True)
        assert free_plan not in client.get("/signup?free=1", **self._from(OUTSIDE)).get_data(as_text=True)

    def test_the_rest_of_the_site_is_not_affected(self, client, monkeypatch):
        monkeypatch.setenv("PLATFORM_ADMIN_ALLOWED_CIDRS", "198.51.100.0/24")
        assert client.get("/login", **self._from(OUTSIDE)).status_code == 200

    @pytest.mark.parametrize("value", ["not-a-network", "198.51.100.0/24,bogus", " , "])
    def test_an_unparseable_value_refuses_everyone_including_sign_in(
            self, client, db_engine, operator, monkeypatch, value):
        from utils import platform_access
        monkeypatch.setenv("PLATFORM_ADMIN_ALLOWED_CIDRS", value)
        assert platform_access.allow_list_state() == "invalid"
        first = _security_event_ids(db_engine)
        for ip in (INSIDE, OUTSIDE, "127.0.0.1"):
            assert client.get("/super_admin/login", **self._from(ip)).status_code == 404
            assert _password_step(client, **self._from(ip)).status_code == 404
        assert not _signed_in(client)
        assert len(_events(db_engine, first, "platform.ip_denied")) == 6

    def test_ipv6_ranges_and_single_addresses(self, client, monkeypatch):
        monkeypatch.setenv("PLATFORM_ADMIN_ALLOWED_CIDRS", "2001:db8::/32,192.0.2.10")
        assert client.get("/super_admin/login", **self._from("2001:db8::5")).status_code == 200
        assert client.get("/super_admin/login", **self._from("192.0.2.10")).status_code == 200
        assert client.get("/super_admin/login", **self._from("192.0.2.11")).status_code == 404


# ── Adding an authenticator app ──────────────────────────────────────────────

class TestAddingAnAuthenticator:
    @staticmethod
    def _pending_secret(client):
        from utils.helpers import decrypt_pii
        with client.session_transaction() as sess:
            pending = sess.get("platform_totp_enrol")
        return decrypt_pii(pending["secret"]) if pending else None

    def test_the_page_needs_a_console_session(self, client):
        assert client.get("/super_admin/authenticator").status_code == 404
        assert client.post("/super_admin/authenticator/start", data={"password": PASSWORD}).status_code == 404

    def test_the_password_comes_first(self, client, db_engine, operator):
        _password_step(client)
        resp = client.post("/super_admin/authenticator/start", data={"password": "wrong-password"},
                           follow_redirects=True)
        assert b"Wrong password." in resp.data
        assert self._pending_secret(client) is None
        assert b"data:image/png;base64" not in resp.data
        assert _one(db_engine, "SELECT failed_count FROM att_master.login_attempts WHERE identifier=%s "
                               "AND attempt_type='platform_admin'", (OPERATOR,))[0] == 1

    def test_a_wrong_code_saves_nothing(self, client, db_engine, operator):
        _password_step(client)
        page = client.post("/super_admin/authenticator/start", data={"password": PASSWORD}, follow_redirects=True)
        secret = self._pending_secret(client)
        assert secret and b"data:image/png;base64" in page.data
        resp = client.post("/super_admin/authenticator/confirm", data={"totp_code": _wrong_code(secret)},
                           follow_redirects=True)
        assert b"Nothing was saved." in resp.data
        assert _totp_columns(db_engine) == (None, None, None)

    def test_the_right_code_saves_it_encrypted(self, client, db_engine, operator):
        _password_step(client)
        client.post("/super_admin/authenticator/start", data={"password": PASSWORD})
        secret = self._pending_secret(client)
        resp = client.post("/super_admin/authenticator/confirm", data={"totp_code": pyotp.TOTP(secret).now()})
        assert resp.status_code == 302
        stored, last_step, enabled_at = _totp_columns(db_engine)
        assert stored and secret not in stored and stored.startswith("hz2:")
        assert last_step is not None and enabled_at is not None
        with client.session_transaction() as sess:
            assert sess.get("platform_admin_totp") is True
            assert "platform_totp_enrol" not in sess
        assert client.get("/super_admin").status_code == 200

    @pytest.mark.real_platform_admin_check
    def test_adding_one_signs_out_the_operators_other_sessions(self, client, operator):
        other = flask_app.test_client()
        _password_step(other)
        _password_step(client)
        assert other.get("/super_admin").status_code == 200
        client.post("/super_admin/authenticator/start", data={"password": PASSWORD})
        secret = self._pending_secret(client)
        client.post("/super_admin/authenticator/confirm", data={"totp_code": pyotp.TOTP(secret).now()})
        assert other.get("/super_admin").status_code == 404
        assert client.get("/super_admin").status_code == 200


# ── Signing in once it is added ──────────────────────────────────────────────

class TestSignInWithAnAuthenticator:
    def test_password_and_emailed_code_alone_do_not_sign_in(self, client, db_engine, operator, monkeypatch):
        import blueprints.platform_admin.auth as pa_auth
        secret = _give_authenticator(db_engine)
        monkeypatch.setitem(flask_app.config, "MANDATORY_PLATFORM_ADMIN_MFA", True)
        sent = {}
        monkeypatch.setattr(pa_auth, "send_mfa_login_email",
                            lambda email, username, role, secret_, otp: sent.setdefault("otp", otp))
        _password_step(client)
        resp = client.post("/super_admin/login", data={"otp_code": sent["otp"]})
        assert resp.status_code == 302 and resp.headers["Location"] == "/super_admin/login"
        assert not _signed_in(client)
        assert client.get("/super_admin").status_code == 404
        page = client.get("/super_admin/login").get_data(as_text=True)
        assert 'name="totp_code"' in page and 'name="password"' not in page

        resp = client.post("/super_admin/login", data={"totp_code": pyotp.TOTP(secret).now()})
        assert resp.status_code == 302 and resp.headers["Location"] == "/super_admin"
        assert _signed_in(client)
        with client.session_transaction() as sess:
            assert sess.get("platform_admin_totp") is True
        assert client.get("/super_admin").status_code == 200

    def test_the_emailed_code_page_is_sent_on_to_the_authenticator_step(
            self, client, db_engine, operator, monkeypatch):
        """The glass code page posts with fetch() and follows `redirect`."""
        import blueprints.platform_admin.auth as pa_auth
        _give_authenticator(db_engine)
        monkeypatch.setitem(flask_app.config, "MANDATORY_PLATFORM_ADMIN_MFA", True)
        sent = {}
        monkeypatch.setattr(pa_auth, "send_mfa_login_email",
                            lambda email, username, role, secret_, otp: sent.setdefault("otp", otp))
        _password_step(client)
        resp = client.post("/super_admin/login", data={"otp_code": sent["otp"]},
                           headers={"Accept": "application/json"})
        assert resp.get_json() == {"ok": True, "redirect": "/super_admin/login"}
        assert not _signed_in(client)

    def test_a_wrong_code_does_not_sign_in(self, client, db_engine, operator):
        secret = _give_authenticator(db_engine)
        _password_step(client)
        resp = client.post("/super_admin/login", data={"totp_code": _wrong_code(secret)})
        assert resp.status_code == 200 and b"not the current code" in resp.data
        assert not _signed_in(client)

    def test_a_code_works_once(self, client, db_engine, operator):
        secret = _give_authenticator(db_engine)
        code = pyotp.TOTP(secret).now()
        _password_step(client)
        client.post("/super_admin/login", data={"totp_code": code})
        assert _signed_in(client)

        again = flask_app.test_client()
        _password_step(again)
        resp = again.post("/super_admin/login", data={"totp_code": code})
        assert resp.status_code == 200 and b"already used" in resp.data
        assert not _signed_in(again)

    def test_four_wrong_codes_lock_it_for_fifteen_minutes(self, client, db_engine, operator):
        secret = _give_authenticator(db_engine)
        _password_step(client)
        for _ in range(3):
            resp = client.post("/super_admin/login", data={"totp_code": _wrong_code(secret)})
            assert b"not the current code" in resp.data
        resp = client.post("/super_admin/login", data={"totp_code": _wrong_code(secret)})
        assert b"Too many wrong codes" in resp.data
        assert not _signed_in(client)
        locked_until = _one(db_engine, "SELECT locked_until FROM att_master.login_attempts "
                                       "WHERE identifier=%s AND attempt_type='platform_totp'", (OPERATOR,))[0]
        # Written from the app's clock (utils/auth.py), so read against it too.
        assert 14 * 60 < (locked_until - datetime.datetime.now()).total_seconds() <= 15 * 60
        # The password still works (its own lock is untouched) but the right
        # code is refused unchecked until the lock ends.
        resp = _password_step(client)
        assert resp.headers["Location"] == "/super_admin/login"
        resp = client.post("/super_admin/login", data={"totp_code": pyotp.TOTP(secret).now()})
        assert b"Too many wrong codes" in resp.data
        assert not _signed_in(client)

    def test_the_authenticator_step_expires(self, client, db_engine, operator):
        secret = _give_authenticator(db_engine)
        _password_step(client)
        with client.session_transaction() as sess:
            sess["platform_totp_started"] = time.time() - 301
        resp = client.post("/super_admin/login", data={"totp_code": pyotp.TOTP(secret).now()})
        assert b"Sign-in expired" in resp.data
        assert not _signed_in(client)

    def test_an_operator_without_one_signs_in_as_before(self, client, operator):
        resp = _password_step(client)
        assert resp.headers["Location"] == "/super_admin"
        assert _signed_in(client)


# ── PLATFORM_ADMIN_REQUIRE_TOTP ──────────────────────────────────────────────

class TestRequireAnAuthenticator:
    @pytest.fixture(autouse=True)
    def _required(self, monkeypatch):
        monkeypatch.setitem(flask_app.config, "PLATFORM_ADMIN_REQUIRE_TOTP", True)

    def test_an_operator_without_one_can_only_add_it(self, client, operator):
        _password_step(client)
        assert _signed_in(client)
        for path in ("/super_admin", "/super_admin/audit-log", "/super_admin/tickets"):
            resp = client.get(path)
            assert resp.status_code == 302 and resp.headers["Location"] == "/super_admin/authenticator", path
        resp = client.post("/super_admin/tenants/1/status", data={"status": "suspended"})
        assert resp.status_code == 302 and resp.headers["Location"] == "/super_admin/authenticator"
        assert 'name="signup_plan" value="free"' not in client.get("/signup?free=1").get_data(as_text=True)
        page = client.get("/super_admin/authenticator")
        assert page.status_code == 200 and b"requires an authenticator app" in page.data

        client.post("/super_admin/authenticator/start", data={"password": PASSWORD})
        from utils.helpers import decrypt_pii
        with client.session_transaction() as sess:
            secret = decrypt_pii(sess["platform_totp_enrol"]["secret"])
        client.post("/super_admin/authenticator/confirm", data={"totp_code": pyotp.TOTP(secret).now()})
        assert client.get("/super_admin").status_code == 200

    def test_an_operator_with_one_goes_straight_in(self, client, db_engine, operator):
        secret = _give_authenticator(db_engine)
        _password_step(client)
        client.post("/super_admin/login", data={"totp_code": pyotp.TOTP(secret).now()})
        assert client.get("/super_admin").status_code == 200


# ── Removing it ──────────────────────────────────────────────────────────────

class TestRemovingTheAuthenticator:
    def _remove(self, client, password, code):
        return client.post("/super_admin/authenticator/remove", data={"password": password, "totp_code": code},
                           follow_redirects=True)

    def test_needs_the_password_and_a_current_code(self, client, db_engine, operator):
        secret = _give_authenticator(db_engine)
        _session_built_directly(client, totp=True)
        first = _security_event_ids(db_engine)

        resp = self._remove(client, "wrong-password", pyotp.TOTP(secret).now())
        assert b"Wrong password." in resp.data and _totp_columns(db_engine)[0]
        resp = self._remove(client, PASSWORD, _wrong_code(secret))
        assert b"Wrong code" in resp.data and _totp_columns(db_engine)[0]
        resp = self._remove(client, PASSWORD, "")
        assert b"Wrong code" in resp.data and _totp_columns(db_engine)[0]

        resp = self._remove(client, PASSWORD, pyotp.TOTP(secret).now())
        assert b"Authenticator app removed" in resp.data
        assert _totp_columns(db_engine) == (None, None, None)
        assert _events(db_engine, first, "auth.platform_admin_totp_removed")
        with client.session_transaction() as sess:
            assert sess.get("platform_admin_totp") is False
        # Signing in no longer asks for a code.
        client.post("/super_admin/logout")
        assert _password_step(client).headers["Location"] == "/super_admin"

    def test_seed_reset_removes_it_and_lifts_the_lock(self, client, db_engine, operator):
        from scripts import seed_platform_admin as seed_script
        secret = _give_authenticator(db_engine)
        _password_step(client)
        for _ in range(4):
            client.post("/super_admin/login", data={"totp_code": _wrong_code(secret)})
        assert _one(db_engine, "SELECT COUNT(*) FROM att_master.login_attempts WHERE identifier=%s "
                               "AND attempt_type='platform_totp'", (OPERATOR,))[0] == 1
        new_password = PASSWORD + "x"
        assert seed_script.main(["--username", OPERATOR, "--reset", "--password-stdin"],
                                stdin=io.StringIO(new_password + "\n")) == 0
        assert _totp_columns(db_engine) == (None, None, None)
        assert _one(db_engine, "SELECT COUNT(*) FROM att_master.login_attempts WHERE identifier=%s",
                    (OPERATOR,))[0] == 0
        resp = client.post("/super_admin/login", data={"username": OPERATOR, "password": new_password})
        assert resp.headers["Location"] == "/super_admin"


# ── Recent confirmation before destructive actions ───────────────────────────

class TestRecentConfirmation:
    @pytest.fixture(autouse=True)
    def _gate_on(self, monkeypatch):
        monkeypatch.setitem(flask_app.config, "PLATFORM_ADMIN_STEP_UP", True)

    @pytest.fixture
    def tenant_id(self, db_engine):
        cur = db_engine.cursor()
        cur.execute("INSERT INTO att_master.tenants (company_name, subdomain, db_name, status) "
                    "VALUES ('Step Up Co', 'stepupco', 'att_stepupco', 'active') RETURNING id")
        tid = cur.fetchone()[0]
        db_engine.commit()
        yield tid
        cur.execute("DELETE FROM att_master.tenants WHERE id=%s", (tid,))
        db_engine.commit()
        cur.close()

    @staticmethod
    def _status(db_engine, tid):
        return _one(db_engine, "SELECT status FROM att_master.tenants WHERE id=%s", (tid,))[0]

    def _suspend(self, client, tid, **extra):
        return client.post(f"/super_admin/tenants/{tid}/status", data={"status": "suspended", **extra})

    def test_without_a_recent_confirmation_nothing_happens(self, client, db_engine, operator, tenant_id):
        _session_built_directly(client)
        resp = self._suspend(client, tenant_id)
        page = resp.get_data(as_text=True)
        assert resp.status_code == 200 and "Confirm it's you" in page
        assert 'name="status" value="suspended"' in page and 'name="confirm_password"' in page
        assert 'name="confirm_totp"' not in page
        assert self._status(db_engine, tenant_id) == "active"

    def test_the_password_confirms_it_for_fifteen_minutes(self, client, db_engine, operator, tenant_id):
        _session_built_directly(client)
        resp = self._suspend(client, tenant_id, confirm_password="wrong-password")
        assert b"Wrong password." in resp.data and self._status(db_engine, tenant_id) == "active"
        resp = self._suspend(client, tenant_id, confirm_password=PASSWORD)
        assert resp.status_code == 302 and self._status(db_engine, tenant_id) == "suspended"
        resp = client.post(f"/super_admin/tenants/{tenant_id}/status", data={"status": "active"})
        assert resp.status_code == 302 and self._status(db_engine, tenant_id) == "active"
        with client.session_transaction() as sess:
            sess["platform_admin_confirmed_at"] = time.time() - 15 * 60 - 1
        assert self._suspend(client, tenant_id).status_code == 200
        assert self._status(db_engine, tenant_id) == "active"

    def test_an_operator_with_an_authenticator_also_needs_its_code(self, client, db_engine, operator, tenant_id):
        secret = _give_authenticator(db_engine)
        _session_built_directly(client, totp=True)
        resp = self._suspend(client, tenant_id, confirm_password=PASSWORD)
        assert b"Wrong code" in resp.data and self._status(db_engine, tenant_id) == "active"
        resp = self._suspend(client, tenant_id, confirm_password=PASSWORD, confirm_totp=pyotp.TOTP(secret).now())
        assert resp.status_code == 302 and self._status(db_engine, tenant_id) == "suspended"

    def test_signing_in_counts_as_a_recent_confirmation(self, client, db_engine, operator, tenant_id):
        _password_step(client)
        assert self._suspend(client, tenant_id).status_code == 302
        assert self._status(db_engine, tenant_id) == "suspended"

    def test_deleting_a_company_asks_too_and_keeps_the_typed_name(self, client, db_engine, operator, tenant_id):
        _session_built_directly(client)
        resp = client.post(f"/super_admin/tenants/{tenant_id}/delete", data={"confirm_subdomain": "stepupco"})
        page = resp.get_data(as_text=True)
        assert resp.status_code == 200 and 'name="confirm_subdomain" value="stepupco"' in page
        assert self._status(db_engine, tenant_id) == "active"

    def test_the_rate_and_bulk_status_ask_too(self, client, db_engine, operator, tenant_id):
        _session_built_directly(client)
        resp = client.post("/super_admin/tenants/bulk-status",
                           data={"status": "suspended", "tenant_ids": [str(tenant_id)]})
        assert resp.status_code == 200 and f'name="tenant_ids" value="{tenant_id}"' in resp.get_data(as_text=True)
        assert self._status(db_engine, tenant_id) == "active"
        resp = client.post("/super_admin/rate", data={"per_employee_rupees": "1"})
        assert resp.status_code == 200 and b"Confirm it's you" in resp.data


def test_new_events_are_in_the_soc_taxonomy():
    from utils import soc_taxonomy as tax
    for event in ("platform.ip_denied", "auth.platform_admin_totp_enrolled", "auth.platform_admin_totp_removed",
                  "auth.platform_admin_reauth_failed", "auth.platform_admin_step_up"):
        assert tax.classify(event)["known"], event
