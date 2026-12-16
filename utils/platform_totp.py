# -*- coding: utf-8 -*-
"""Authenticator-app (TOTP) second factor for platform operators.

The rules a company admin's authenticator follows (utils/totp.py), on
att_master.platform_admins instead of a company's admin_users:

* pyotp codes, 30-second steps, one step either side for clock drift
  (utils/totp._matching_step);
* the secret stored encrypted with encrypt_pii (AES-256-GCM under
  ENCRYPTION_KEY), and only once the operator has confirmed a code from it;
* each code works once: totp_last_step remembers the last step accepted;
* 4 wrong codes lock every authenticator check for the operator for 15
  minutes -- the sign-in lockout's helpers and att_master.login_attempts,
  under its own attempt_type, so a lock here never locks the password and
  the SOC sees it as auth.lockout.

utils/totp.py's own functions can't be reused as they are: they read the
company schema through get_db_connection(), and the console has none.
scripts/seed_platform_admin.py --reset removes the authenticator and lifts
the lock, for an operator who lost their phone.
"""
import contextlib

import pyotp

from database import get_master_db
from extensions import app_log
from utils.auth import _count_failure, _forget_failures, _lock_ends, _lockout_key
from utils.helpers import decrypt_pii, encrypt_pii
from utils.totp import TOTP_LOCKED_MSG, _matching_step, totp_qr_data_uri

ATTEMPT_TYPE = "platform_totp"
LOCKED_MSG = TOTP_LOCKED_MSG


@contextlib.contextmanager
def _master():
    conn = get_master_db()
    cur = conn.cursor()
    try:
        yield cur, conn
    finally:
        cur.close()
        conn.close()


def _clean(code):
    return (code or "").strip().replace(" ", "")


def enrolled(username):
    """True when this operator has an authenticator app. Raises on a DB
    error: a sign-in can't tell whether to ask for the code without it."""
    with _master() as (cur, _):
        cur.execute("SELECT totp_secret IS NOT NULL FROM platform_admins WHERE username=%s", (username,))
        row = cur.fetchone()
    return bool(row and row[0])


def enrolled_since(username):
    """When the authenticator was added, or None."""
    with _master() as (cur, _):
        cur.execute("SELECT totp_enabled_at FROM platform_admins WHERE username=%s AND totp_secret IS NOT NULL",
                    (username,))
        row = cur.fetchone()
    return row[0] if row else None


def new_secret():
    return pyotp.random_base32()


def qr_data_uri(username, secret):
    return totp_qr_data_uri(f"{username} (operator console)", secret)


def code_step(secret, code):
    """The time step `code` belongs to for `secret`, or None. For confirming
    a secret that isn't saved yet."""
    code = _clean(code)
    if len(code) != 6 or not code.isdigit():
        return None
    return _matching_step(secret, code)


def save(username, secret, step):
    """Store a confirmed secret, with the step just used spent. False when
    the operator already has one (another tab got there first): nothing is
    overwritten."""
    with _master() as (cur, conn):
        cur.execute("UPDATE platform_admins SET totp_secret=%s, totp_last_step=%s, totp_enabled_at=NOW() "
                    "WHERE username=%s AND totp_secret IS NULL", (encrypt_pii(secret), step, username))
        saved = cur.rowcount == 1
        _forget_failures(cur, conn, _lockout_key(username), ATTEMPT_TYPE)
        conn.commit()
    return saved


def remove(cur, username):
    """Remove the operator's authenticator and lift its lock, on the caller's
    cursor (the caller commits). Shared with scripts/seed_platform_admin.py."""
    cur.execute("UPDATE platform_admins SET totp_secret=NULL, totp_last_step=NULL, totp_enabled_at=NULL "
                "WHERE username=%s", (username,))
    cur.execute("DELETE FROM login_attempts WHERE identifier=%s AND attempt_type=%s",
                (_lockout_key(username), ATTEMPT_TYPE))


def remove_now(username):
    with _master() as (cur, conn):
        remove(cur, username)
        conn.commit()


def locked(username):
    """True while wrong codes have locked this operator's authenticator
    checks. A check that can't run counts as not locked, as the password
    lockout's does (blueprints/platform_admin/auth.py's _platform_attempts)."""
    try:
        with _master() as (cur, _):
            return _lock_ends(cur, _lockout_key(username), ATTEMPT_TYPE) is not None
    except Exception as exc:
        app_log.warning("Platform authenticator lock check failed: %s", type(exc).__name__)
        return False


def _count_wrong(username):
    try:
        with _master() as (cur, conn):
            _count_failure(cur, conn, _lockout_key(username), ATTEMPT_TYPE)
    except Exception as exc:
        app_log.warning("Recording a wrong platform authenticator code failed: %s", type(exc).__name__)


def check(username, code):
    """Check a code from the operator's authenticator app. Returns
      "ok"      right, and now spent
      "wrong"   not a current code (counted towards the lock)
      "reused"  a right code that was already accepted once (counted too:
                someone else has seen it)
      "locked"  refused unchecked: too many wrong codes lately
      "none"    the operator has no authenticator app
    """
    if locked(username):
        return "locked"
    with _master() as (cur, _):
        cur.execute("SELECT totp_secret FROM platform_admins WHERE username=%s", (username,))
        row = cur.fetchone()
    if not row or not row[0]:
        return "none"
    step = code_step(decrypt_pii(row[0]), code)
    if step is None:
        _count_wrong(username)
        return "wrong"
    with _master() as (cur, conn):
        # One UPDATE, so two requests racing with the same code can't both win.
        cur.execute("UPDATE platform_admins SET totp_last_step=%s WHERE username=%s "
                    "AND (totp_last_step IS NULL OR totp_last_step < %s)", (step, username, step))
        claimed = cur.rowcount == 1
        if claimed:
            _forget_failures(cur, conn, _lockout_key(username), ATTEMPT_TYPE)
        conn.commit()
    if not claimed:
        _count_wrong(username)
        return "reused"
    return "ok"
