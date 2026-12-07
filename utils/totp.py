# -*- coding: utf-8 -*-
"""TOTP (RFC 6238) two-factor auth for the admin Email Settings step-up gate.

The secret is stored encrypted at rest via the same Fernet-based encrypt_pii/
decrypt_pii used for PII fields (utils/helpers.py) -- reusing the codebase's
one established encryption idiom rather than introducing a second scheme.
"""
import html as _html
import base64
import hmac
import io
import time
import pyotp
import qrcode
from database import get_db_connection
from extensions import app_log, log_security_event
from utils.helpers import _db, encrypt_pii, decrypt_pii

_ISSUER = "HRzest.com"

# ── totp_enabled cache (60-second TTL) ──────────────────────────────────────
# app.py's _enforce_admin_mfa_enrollment() checks this on every single
# request from every admin/manager/hr session now that mandatory enrollment
# is on by default -- without a cache that's a DB round trip per request to
# answer a question ("has this admin finished enrolling MFA") that only
# ever changes twice in an admin's lifetime (enroll, or reset). Keyed by
# (tenant, username) so one tenant's cached value can't leak into another's
# session under concurrent multi-tenant traffic, matching the existing
# company-settings cache pattern (utils/helpers.py).
_totp_enabled_cache = {}
_TOTP_ENABLED_CACHE_TTL = 60


def _totp_cache_key(admin_username):
    try:
        from flask import g as _flask_g
        tenant = getattr(_flask_g, "tenant_db", None) or "__no_tenant__"
    except RuntimeError:
        tenant = "__no_tenant__"  # no active Flask request/app context
    return (tenant, admin_username)


def _redis():
    import extensions  # read per call: the client is configured at startup (and patched in tests)
    return extensions.redis_client


def _redis_key(key):
    return "totp_enabled:%s:%s" % key


def is_totp_enabled_cached(admin_username: str) -> bool:
    """Cached read of admin_users.totp_enabled for the mandatory-MFA-
    enrollment gate. mark_totp_enabled()/reset_admin_totp_secret() below
    invalidate it on write. With Redis configured the cache is shared, so
    that invalidation reaches every gunicorn worker; a per-worker cache let
    another worker keep "enabled" for up to the TTL after an MFA reset and
    skip the re-enrollment gate (QA SCALE-04). Without Redis (single
    process, tests) the in-process dict is used."""
    key = _totp_cache_key(admin_username)
    client = _redis()
    if client is not None:
        try:
            raw = client.get(_redis_key(key))
            if raw is not None:
                return raw in (b"1", "1")
        except Exception as exc:
            app_log.warning("totp cache: redis read failed, using in-memory fallback: %s", exc)
            client = None
    if client is None:
        entry = _totp_enabled_cache.get(key)
        if entry is not None and time.time() < entry[1]:
            return entry[0]
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT COALESCE(totp_enabled, 0) FROM admin_users WHERE username=%s", (admin_username,))
    row = cursor.fetchone()
    cursor.close()
    db.close()
    enabled = bool(row and row[0])
    if client is not None:
        try:
            client.setex(_redis_key(key), _TOTP_ENABLED_CACHE_TTL, "1" if enabled else "0")
            return enabled
        except Exception as exc:
            app_log.warning("totp cache: redis write failed, using in-memory fallback: %s", exc)
    _totp_enabled_cache[key] = (enabled, time.time() + _TOTP_ENABLED_CACHE_TTL)
    return enabled


def _invalidate_totp_cache(admin_username: str):
    key = _totp_cache_key(admin_username)
    _totp_enabled_cache.pop(key, None)
    client = _redis()
    if client is not None:
        try:
            client.delete(_redis_key(key))
        except Exception as exc:
            app_log.warning("totp cache: redis delete failed: %s", exc)


def clear_totp_cache_for_tests():
    """Test-only: wipes every cached entry outright, regardless of
    username/tenant. Production code should never need this -- the two
    mutators above invalidate their own key correctly -- but tests/
    conftest.py's per-test DB snapshot/restore fixture resets
    admin_users.totp_enabled out from under this cache via raw SQL
    (INSERT/DELETE, not through mark_totp_enabled()/
    reset_admin_totp_secret()), and several fixtures (seed_admin et al.)
    reuse the same fixed username across many tests, well within this
    cache's 60-second TTL. Called once per test in conftest.py's DB reset
    fixture so no test can ever read a cache entry left behind by a
    different test's admin_users row."""
    _totp_enabled_cache.clear()


def admin_totp_state(admin_username: str):
    """(has_secret, enabled) for this admin, without creating anything.

    enabled alone isn't "has an authenticator": every emailed-code sign-in
    sets it (blueprints/auth.py), so that the mandatory-MFA gate doesn't ask
    again. Only an account with both has a working authenticator."""
    db = get_db_connection()
    cursor = db.cursor()
    try:
        cursor.execute("SELECT totp_secret, totp_enabled FROM admin_users WHERE username=%s", (admin_username,))
        row = cursor.fetchone()
    finally:
        cursor.close()
        db.close()
    return (bool(row and row[0]), bool(row and row[1]))


def get_or_create_admin_totp_secret(admin_username: str):
    """Return (secret, already_enabled). Generates+stores a new secret the
    first time this admin goes through enrollment; reuses it after."""
    db = get_db_connection()
    cursor = db.cursor()
    try:
        cursor.execute("SELECT totp_secret, totp_enabled FROM admin_users WHERE username=%s", (admin_username,))
        row = cursor.fetchone()
        if row and row[0]:
            return decrypt_pii(row[0]), bool(row[1])
        secret = pyotp.random_base32()
        cursor.execute(
            "UPDATE admin_users SET totp_secret=%s WHERE username=%s",
            (encrypt_pii(secret), admin_username),
        )
        db.commit()
    finally:
        cursor.close()
        db.close()
    return secret, False


def mark_totp_enabled(admin_username: str):
    db = get_db_connection()
    cursor = db.cursor()
    try:
        cursor.execute("UPDATE admin_users SET totp_enabled=1 WHERE username=%s", (admin_username,))
        db.commit()
    finally:
        cursor.close()
        db.close()
    _invalidate_totp_cache(admin_username)


def reset_admin_totp_secret(admin_username: str):
    """Wipes the stored secret and disables 2FA so the next call to
    get_or_create_admin_totp_secret issues a brand-new secret/QR -- for an
    admin who deleted the entry from their authenticator app and can no
    longer produce a code for the old secret."""
    db = get_db_connection()
    cursor = db.cursor()
    try:
        cursor.execute(
            "UPDATE admin_users SET totp_secret=NULL, totp_enabled=0, totp_last_step=NULL WHERE username=%s",
            (admin_username,),
        )
        db.commit()
    finally:
        cursor.close()
        db.close()
    _invalidate_totp_cache(admin_username)


# ── Wrong codes and reused codes (security review 2026-11-27, item 4) ───────
# A 6-digit code is guessable at the global request limit, and a code seen
# over someone's shoulder worked again for its whole 90-second window. Now
# 4 wrong codes lock every authenticator check for the account for 15
# minutes -- the sign-in lockout's rule and table (utils/auth.py), under
# attempt_type "totp", so the SOC sees and can lift it -- and each code
# works once.
TOTP_ATTEMPT_TYPE = "totp"
TOTP_LOCKED_MSG = "Too many wrong codes. Try again in 15 minutes."


def totp_locked(admin_username: str) -> bool:
    """True while wrong codes have locked this account's authenticator
    checks. A check that can't run counts as not locked, as the sign-in
    lockout does."""
    from utils.auth import _lock_ends, _lockout_key
    try:
        with _db() as (cur, _):
            return _lock_ends(cur, _lockout_key(admin_username), TOTP_ATTEMPT_TYPE) is not None
    except Exception as exc:
        app_log.warning("totp_locked check failed: %s", type(exc).__name__)
        return False


def _note_totp_result(admin_username: str, right: bool):
    from utils.auth import _count_failure, _forget_failures, _lockout_key
    try:
        with _db() as (cur, conn):
            step = _forget_failures if right else _count_failure
            step(cur, conn, _lockout_key(admin_username), TOTP_ATTEMPT_TYPE)
    except Exception as exc:
        app_log.warning("Recording a TOTP check failed: %s", type(exc).__name__)


def note_totp_failure(admin_username: str):
    """Count a wrong code from another 2FA step (the emailed code that
    starts linking an authenticator) towards the same lock."""
    _note_totp_result(admin_username, right=False)


def _matching_step(secret: str, code: str):
    """The 30-second time step this code belongs to -- now, or one either
    side for clock drift (pyotp's valid_window=1) -- or None."""
    totp = pyotp.TOTP(secret)
    now = int(time.time())
    for offset in (0, -1, 1):
        at = now + offset * totp.interval
        if hmac.compare_digest(totp.at(at), code):
            return at // totp.interval
    return None


def _claim_step(admin_username: str, step: int) -> bool:
    """Spend this time step: False if this code (or a later one) was already
    accepted. One UPDATE, so two requests racing with the same code can't
    both win. If the column isn't there yet the code still counts -- the
    guard is extra to the code check, not part of it."""
    try:
        with _db() as (cur, conn):
            cur.execute("UPDATE admin_users SET totp_last_step=%s WHERE username=%s "
                        "AND (totp_last_step IS NULL OR totp_last_step < %s)", (step, admin_username, step))
            claimed = cur.rowcount == 1
            conn.commit()
        return claimed
    except Exception as exc:
        app_log.warning("TOTP reuse check failed: %s", type(exc).__name__)
        return True


def verify_totp_code(admin_username: str, code: str, require_enabled: bool = True) -> bool:
    """require_enabled=False is only for the one-time enrollment-confirmation
    step, where totp_enabled is still 0 by definition. Every other caller
    (the actual step-up gate) must use the default True.

    Refuses every code while the account is locked for wrong codes
    (totp_locked), counts a wrong code towards that lock, and accepts each
    code only once."""
    code = (code or "").strip()
    if not code or len(code) != 6 or not code.isdigit():
        return False
    if totp_locked(admin_username):
        return False
    db = get_db_connection()
    cursor = db.cursor()
    try:
        cursor.execute("SELECT totp_secret, totp_enabled FROM admin_users WHERE username=%s", (admin_username,))
        row = cursor.fetchone()
    finally:
        cursor.close()
        db.close()
    if not row or not row[0]:
        return False
    if require_enabled and not row[1]:
        return False
    step = _matching_step(decrypt_pii(row[0]), code)
    if step is None:
        _note_totp_result(admin_username, right=False)
        return False
    if not _claim_step(admin_username, step):
        log_security_event("auth.totp_code_reused", "An authenticator code was used a second time",
                           level="WARNING", identifier=admin_username)
        return False
    _note_totp_result(admin_username, right=True)
    return True


def send_totp_setup_email(to_email: str, username: str, code: str) -> bool:
    """The code that lets this account link an authenticator app
    (blueprints/admin_views/email_settings.py's api_email_2fa_setup): the QR
    is shown only to someone who can read the account's own mailbox, not to
    anyone who merely holds its session. False when no email is set up."""
    from utils.email_utils import get_email_config, send_email_async
    _user = _html.escape(str(username))
    _code = _html.escape(str(code))
    html_body = f"""
<div style="font-family:Segoe UI,sans-serif;max-width:480px;margin:auto;background:#0f172a;border-radius:16px;overflow:hidden;border:1px solid #1e293b;">
  <div style="background:#1d4ed8;padding:22px 26px;color:#fff;">
    <div style="font-size:18px;font-weight:700;">Link an authenticator app</div>
    <div style="font-size:12px;opacity:0.8;margin-top:4px;">{_user}</div>
  </div>
  <div style="padding:26px;">
    <p style="color:#cbd5e1;font-size:13px;">Enter this code to see the QR code for your authenticator app. It expires in 10 minutes and works once.</p>
    <div style="text-align:center;margin:22px 0;padding:16px;background:#090d16;border-radius:12px;">
      <span style="font-size:32px;font-weight:800;letter-spacing:6px;color:#60a5fa;">{_code}</span>
    </div>
    <p style="font-size:12px;color:#64748b;">If you didn't ask for this, someone may be signed in as you.
      Don't share the code: change your password and sign out everywhere.</p>
  </div>
</div>"""
    config = get_email_config()
    if not config:
        return False
    send_email_async(to_email, "Your code to link an authenticator app", html_body, config)
    return True


def send_mfa_login_email(to_email: str, username: str, role_label: str, secret: str, otp_code: str):
    """Email a one-time login code as an account's MFA step -- used by every
    login flow that requires one: blueprints/secops.py's sp_admin_login(),
    and blueprints/auth.py's _start_login_mfa() (admin, HR, and employee
    logins alike, via admin_login()/hr_portal.hr_login()). Deliberately does
    NOT include the TOTP secret in the email body -- only the single-use
    code -- since a raw secret in an inbox would let anyone with mailbox
    access mint valid codes indefinitely, not just for this one login.
    `secret` is accepted for signature compatibility with callers that also
    enroll TOTP but isn't otherwise used here."""
    from utils.email_utils import get_email_config, send_email_async
    _user = _html.escape(str(username))
    _role = _html.escape(str(role_label))
    _code = _html.escape(str(otp_code))
    html_body = f"""
<div style="font-family:Segoe UI,sans-serif;max-width:480px;margin:auto;background:#0f172a;border-radius:16px;overflow:hidden;border:1px solid #1e293b;">
  <div style="background:#1d4ed8;padding:22px 26px;color:#fff;">
    <div style="font-size:18px;font-weight:700;">Login Verification Code</div>
    <div style="font-size:12px;opacity:0.8;margin-top:4px;">{_role} &middot; {_user}</div>
  </div>
  <div style="padding:26px;">
    <p style="color:#cbd5e1;font-size:13px;">Use this code to finish signing in. It expires in 5 minutes and can only be used once.</p>
    <div style="text-align:center;margin:22px 0;padding:16px;background:#090d16;border-radius:12px;">
      <span style="font-size:32px;font-weight:800;letter-spacing:6px;color:#60a5fa;">{_code}</span>
    </div>
    <p style="font-size:12px;color:#64748b;">If you didn't request this, someone may have your password -- change it and contact your administrator.</p>
  </div>
</div>"""
    config = get_email_config()
    if not config:
        return False
    send_email_async(to_email, "Your login verification code", html_body, config)
    return True


def totp_qr_data_uri(admin_username: str, secret: str) -> str:
    """Base64 PNG data: URI of the provisioning QR code, for the admin to
    scan with Google Authenticator/Authy/etc during enrollment."""
    uri = pyotp.TOTP(secret).provisioning_uri(name=admin_username, issuer_name=_ISSUER)
    img = qrcode.make(uri)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
