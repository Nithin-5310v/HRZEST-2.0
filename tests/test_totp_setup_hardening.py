"""The step-up authenticator can't be taken over with a session alone
(security review 2026-11-27, item 4).

Every emailed-code sign-in sets totp_enabled, so a secret created by
/api/settings/2fa/setup passed every step-up gate at once (Email, Payout
and Security settings), and setup handed one to whoever held the session.
Now the QR needs a code emailed to the account first. Wrong codes lock
every authenticator check, and each code works once."""
import time

import pyotp
import pytest

from utils.totp import TOTP_LOCKED_MSG, get_or_create_admin_totp_secret, mark_totp_enabled, verify_totp_code


def _session(client, username):
    with client.session_transaction() as sess:
        sess["admin_logged_in"] = True
        sess["admin_username"] = username
        sess["admin_role"] = "admin"


def _secret_in_db(db_engine, username):
    cur = db_engine.cursor()
    cur.execute("SELECT totp_secret FROM admin_users WHERE username=%s", (username,))
    row = cur.fetchone()
    cur.close()
    return row[0]


@pytest.fixture
def signed_in_by_email_code(db_engine, seed_admin):
    """What every emailed-code sign-in leaves behind: totp_enabled set, no
    authenticator linked."""
    cur = db_engine.cursor()
    cur.execute("UPDATE admin_users SET totp_secret=NULL, totp_enabled=1 WHERE username=%s",
                (seed_admin["username"],))
    db_engine.commit()
    cur.close()
    return seed_admin


@pytest.fixture
def no_2fa_at_all(db_engine, seed_admin):
    """An account before any 2FA: the forced-enrollment page's case."""
    cur = db_engine.cursor()
    cur.execute("UPDATE admin_users SET totp_secret=NULL, totp_enabled=0 WHERE username=%s",
                (seed_admin["username"],))
    db_engine.commit()
    cur.close()
    return seed_admin


@pytest.fixture
def linked_admin(seed_admin):
    secret, _ = get_or_create_admin_totp_secret(seed_admin["username"])
    mark_totp_enabled(seed_admin["username"])
    return seed_admin["username"], secret


# ── Linking needs the emailed code ──────────────────────────────────────────

def test_a_session_alone_gets_no_secret(client, db_engine, signed_in_by_email_code, totp_setup):
    username = signed_in_by_email_code["username"]
    _session(client, username)
    data = client.get("/api/settings/2fa/setup").get_json()
    assert data["email_code_required"] is True and "secret" not in data and "qr_code" not in data
    assert _secret_in_db(db_engine, username) is None
    bad = client.post("/api/settings/2fa/setup", json={"email_code": "000000"})
    assert bad.status_code == 400 and "secret" not in bad.get_json()
    assert _secret_in_db(db_engine, username) is None
    # Before the fix: GET returned a secret whose code passed this at once.
    assert client.post("/api/settings/verify-2fa", json={"code": "123456"}).status_code == 401


def test_the_code_goes_to_the_accounts_own_email(client, db_engine, monkeypatch, signed_in_by_email_code):
    import blueprints.admin_views.email_settings as email_settings
    mails = []
    monkeypatch.setattr(email_settings, "send_totp_setup_email", lambda to, user, code: mails.append((to, code)) or True)
    cur = db_engine.cursor()
    cur.execute("SELECT email FROM admin_users WHERE username=%s", (signed_in_by_email_code["username"],))
    email = cur.fetchone()[0]
    cur.close()
    _session(client, signed_in_by_email_code["username"])
    # Opening Settings sends nothing: it asks on every load.
    assert client.get("/api/settings/2fa/setup").get_json()["email_code_required"] is True and mails == []
    data = client.post("/api/settings/2fa/setup", json={"send": True}).get_json()
    assert email and [to for to, _code in mails] == [email]
    assert data["sent"] is True and data["sent_to"] != email  # masked
    # Asking again inside a minute sends nothing new.
    assert client.post("/api/settings/2fa/setup", json={"send": True}).get_json()["sent"] is False
    assert len(mails) == 1
    ok = client.post("/api/settings/2fa/setup", json={"email_code": mails[0][1]}).get_json()
    assert ok["qr_code"].startswith("data:image/png;base64,") and ok["secret"]


def test_the_linked_secret_works_after_the_emailed_code(client, signed_in_by_email_code, totp_setup):
    _session(client, signed_in_by_email_code["username"])
    secret = totp_setup(client)["secret"]
    resp = client.post("/api/settings/2fa/enable", json={"code": pyotp.TOTP(secret).now()})
    assert resp.get_json()["ok"] is True


def test_a_setup_code_works_once_and_wrong_ones_lock(client, no_2fa_at_all, totp_setup):
    _session(client, no_2fa_at_all["username"])
    client.post("/api/settings/2fa/setup", json={"send": True})
    code = totp_setup.sent[-1]
    assert client.post("/api/settings/2fa/setup", json={"email_code": code}).get_json()["qr_code"]
    assert client.post("/api/settings/2fa/setup", json={"email_code": code}).status_code == 400  # used up
    for _ in range(3):
        client.post("/api/settings/2fa/setup", json={"email_code": "000000"})
    resp = client.post("/api/settings/2fa/setup", json={"email_code": "000000"})
    assert resp.status_code == 429 and resp.get_json()["msg"] == TOTP_LOCKED_MSG


def test_an_older_session_cookie_doesnt_lose_the_code(client, signed_in_by_email_code, totp_setup):
    # Every reply re-sends the session cookie as it was when that request
    # began, so a font request that started before GET's reply can finish
    # after it and put the older cookie back. The code must still work.
    _session(client, signed_in_by_email_code["username"])
    name = client.application.config["SESSION_COOKIE_NAME"]
    before = client.get_cookie(name).value
    client.post("/api/settings/2fa/setup", json={"send": True})
    client.set_cookie(name, before)
    assert client.post("/api/settings/2fa/setup", json={"email_code": totp_setup.sent[-1]}).get_json()["qr_code"]


# ── Wrong codes lock, right codes work once ─────────────────────────────────

def test_wrong_codes_lock_every_authenticator_check(client, db_engine, linked_admin):
    username, secret = linked_admin
    _session(client, username)
    for _ in range(4):
        assert client.post("/api/settings/verify-2fa", json={"code": "000000"}).status_code == 401
    resp = client.post("/api/settings/verify-2fa", json={"code": pyotp.TOTP(secret).now()})
    assert resp.status_code == 429 and resp.get_json()["msg"] == TOTP_LOCKED_MSG
    assert client.post("/api/payout/verify-2fa", json={"code": pyotp.TOTP(secret).now()}).status_code == 429
    assert verify_totp_code(username, pyotp.TOTP(secret).now()) is False
    cur = db_engine.cursor()
    cur.execute("SELECT failed_count FROM login_attempts WHERE identifier=%s AND attempt_type='totp'", (username,))
    assert cur.fetchone()[0] == 4  # the SOC's Locked accounts list shows it, and can lift it
    cur.close()


def test_a_right_code_clears_the_count(linked_admin):
    username, secret = linked_admin
    for _ in range(3):
        verify_totp_code(username, "000000")
    assert verify_totp_code(username, pyotp.TOTP(secret).now()) is True
    for _ in range(3):
        verify_totp_code(username, "000000")
    assert verify_totp_code(username, pyotp.TOTP(secret).at(int(time.time()) + 30)) is True


def test_each_code_works_once(client, linked_admin):
    username, secret = linked_admin
    code = pyotp.TOTP(secret).now()
    _session(client, username)
    assert client.post("/api/settings/verify-2fa", json={"code": code}).status_code == 200
    assert client.post("/api/settings/verify-2fa", json={"code": code}).status_code == 401
    # The next step's code still works.
    assert verify_totp_code(username, pyotp.TOTP(secret).at(int(time.time()) + 30)) is True
