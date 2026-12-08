"""Failed sign-ins lock an account however its name is typed, on the
company sign-ins and on the platform console (security review 2026-11-27,
item 2).

/api/login checked the lock on the email as typed but counted the failure
under the lowercase email, so a different capital letter on each guess
never reached the lock. /super_admin/login had only a per-IP rate limit."""
import pytest

from utils.async_writer import _write_queue
from utils.auth import (
    _LOGIN_MAX_ATTEMPTS, _check_login_lockout, _clear_login_failures, _lockout_key, _record_login_failure,
    generate_password_hash,
)

EMAIL = "lockcase.owner@example.com"   # a sign-up admin: the username is the email, lowercase
PASSWORD = "LockCase@Right123"
# One spelling per guess, then another for the right password.
SPELLINGS = ["LockCase.Owner@example.com", "LOCKCASE.OWNER@EXAMPLE.COM", "lockcase.Owner@Example.com",
             "Lockcase.owner@example.COM", "lOckcase.owner@example.com"]


def test_the_key():
    assert _lockout_key(" Owner@Example.COM ") == "owner@example.com"
    # Usernames and employee IDs only match exactly, so they stay as typed.
    assert _lockout_key(" EMP001 ") == "EMP001"
    assert _lockout_key("Bob") == "Bob"
    assert _lockout_key(None) == ""


def test_every_spelling_counts_towards_one_lock():
    try:
        for name in SPELLINGS[:_LOGIN_MAX_ATTEMPTS]:
            _record_login_failure(name)
        _write_queue.join()
        assert all(_check_login_lockout(name)[0] for name in SPELLINGS)
        _clear_login_failures(SPELLINGS[-1])
        _write_queue.join()
        assert not _check_login_lockout(EMAIL)[0]
    finally:
        _clear_login_failures(EMAIL)
        _write_queue.join()


@pytest.fixture
def signup_admin(db_engine):
    cur = db_engine.cursor()
    cur.execute("INSERT INTO admin_users (username, password, role, email, is_active) VALUES (%s,%s,'admin',%s,1)",
                (EMAIL, generate_password_hash(PASSWORD), EMAIL))
    db_engine.commit()
    yield
    cur.execute("DELETE FROM login_attempts WHERE LOWER(identifier)=%s", (EMAIL,))
    db_engine.commit()
    cur.close()


def test_app_login_locks_whatever_the_capitals(client, signup_admin):
    for name in SPELLINGS[:_LOGIN_MAX_ATTEMPTS]:
        resp = client.post("/api/login", json={"username": name, "password": "wrong-password"})
        assert resp.status_code == 401
    _write_queue.join()
    # Before the fix this spelling had no lock of its own and got a token.
    resp = client.post("/api/login", json={"username": SPELLINGS[-1], "password": PASSWORD})
    assert resp.status_code == 429 and "token" not in resp.get_json()


def test_app_login_still_signs_in_with_capitals(client, signup_admin):
    resp = client.post("/api/login", json={"username": SPELLINGS[0], "password": PASSWORD})
    assert resp.status_code == 200 and resp.get_json()["ok"]


# ── The platform console ────────────────────────────────────────────────────

PA_USER = "pa_lockout_admin"
PA_PASSWORD = "PaLockout@Right123"


@pytest.fixture
def console(client, db_engine, monkeypatch):
    import blueprints.platform_admin.auth as pa_auth
    from extensions import app as flask_app
    monkeypatch.setitem(flask_app.config, "MANDATORY_PLATFORM_ADMIN_MFA", True)
    sent = []
    monkeypatch.setattr(pa_auth, "send_mfa_login_email", lambda *a, **k: sent.append(a) or True)
    cur = db_engine.cursor()
    cur.execute("INSERT INTO att_master.platform_admins (username, password, email) VALUES (%s,%s,%s)",
                (PA_USER, generate_password_hash(PA_PASSWORD), "pa_lockout@test.local"))
    db_engine.commit()
    yield sent
    cur.close()


def _console_login(client, username, password):
    with client.session_transaction() as sess:
        sess.clear()
    return client.post("/super_admin/login", data={"username": username, "password": password})


def test_console_locks_after_repeated_wrong_passwords(client, console):
    for _ in range(_LOGIN_MAX_ATTEMPTS):
        assert b"Invalid credentials." in _console_login(client, PA_USER, "wrong-password").data
    resp = _console_login(client, PA_USER, PA_PASSWORD)
    assert b"Too many failed attempts." in resp.data
    assert console == []  # no sign-in code was sent
    with client.session_transaction() as sess:
        assert not sess.get("platform_mfa_pending")


def test_console_locks_unknown_names_the_same_way(client, console):
    # So a lock doesn't tell anyone which names exist.
    for _ in range(_LOGIN_MAX_ATTEMPTS):
        _console_login(client, "pa_nobody_here", "wrong-password")
    assert b"Too many failed attempts." in _console_login(client, "pa_nobody_here", "anything").data


def test_console_right_password_clears_the_count(client, console):
    for _ in range(_LOGIN_MAX_ATTEMPTS - 1):
        _console_login(client, PA_USER, "wrong-password")
    resp = _console_login(client, PA_USER, PA_PASSWORD)
    assert b'name="otp_code"' in resp.data and len(console) == 1
    for _ in range(_LOGIN_MAX_ATTEMPTS - 1):
        _console_login(client, PA_USER, "wrong-password")
    assert b'name="otp_code"' in _console_login(client, PA_USER, PA_PASSWORD).data


def test_password_reset_lifts_the_console_lock(client, console):
    from scripts import seed_platform_admin as seed_script
    for _ in range(_LOGIN_MAX_ATTEMPTS):
        _console_login(client, PA_USER, "wrong-password")
    assert b"Too many failed attempts." in _console_login(client, PA_USER, PA_PASSWORD).data
    seed_script.seed(PA_USER, "PaLockout@NewPass456", reset=True)
    assert b'name="otp_code"' in _console_login(client, PA_USER, "PaLockout@NewPass456").data


def test_console_tells_the_soc_which_account_failed_and_when_the_password_worked(client, console, monkeypatch):
    """Wrong and right passwords carry the same keyed account fingerprint, so the
    password_guessed / stuffing_success detections can match them."""
    import blueprints.platform_admin.auth as pa_auth
    import utils.auth as auth_module
    seen = []
    monkeypatch.setattr(pa_auth, "log_security_event", lambda et, msg, **f: seen.append((et, f)))
    monkeypatch.setattr(auth_module, "log_security_event", lambda et, msg, **f: seen.append((et, f)))
    _console_login(client, PA_USER, "wrong-password")
    _console_login(client, PA_USER, PA_PASSWORD)
    [(_, failed)] = [(t, f) for t, f in seen if t == "auth.platform_admin_login_failed"]
    [(_, accepted)] = [(t, f) for t, f in seen if t == "auth.password_accepted"]
    assert accepted["attempt_type"] == "platform_admin"
    assert failed["account_key"] == accepted["account_key"] and len(accepted["account_key"]) == 16
