# -*- coding: utf-8 -*-
"""admin_views: SMTP settings behind the email 2FA gate"""
from database import get_db_connection
from extensions import app_log, limiter, log_security_event
from flask import jsonify, request, session
from utils.auth import _account_key, _mask_identifier
from utils.auth import (
    EMAIL_2FA_WINDOW_SEC,
    admin_required,
    check_password_hash,
    email_settings_step_up_clear,
    email_settings_step_up_refresh,
    require_email_2fa,
    role_required,
    security_settings_step_up_clear,
)
from utils.email_utils import get_email_config, send_email_smtp
from utils.helpers import decrypt_pii, encrypt_pii
from utils.data_cache import data_cache
from utils.login_otp import RESEND_AFTER_SEC, issue_challenge, verify_challenge
from utils.totp import (
    TOTP_LOCKED_MSG,
    admin_totp_state,
    get_or_create_admin_totp_secret,
    mark_totp_enabled,
    note_totp_failure,
    reset_admin_totp_secret,
    send_totp_setup_email,
    totp_locked,
    totp_qr_data_uri,
    verify_totp_code,
)
from . import admin_views_bp


# ── Email Settings 2FA gate ────────────────────────────────────────────────────
# The SMTP form used to be rendered server-side with the (encrypted) password
# bound straight into a <input value="...">, which leaked ciphertext into the
# page source and would silently re-encrypt that ciphertext as the "new"
# password on every unrelated save (see fixed POST /email_config below). The
# whole Email tab is now API-driven and gated behind TOTP step-up instead.

# Linking an authenticator needs a code emailed to the account's own address
# first (security review 2026-11-27, item 4). Every emailed-code sign-in sets
# totp_enabled, so a secret this route creates works at every step-up gate
# at once: handed to whoever merely held the session (a stolen cookie, a
# borrowed laptop), it unlocked Email, Payout and Security settings, and the
# owner who enrolled later got the same secret. A password check wouldn't
# do: owners who signed up with Google have no usable password.
#
# Nothing about this step is kept in the session. Every response re-sends the
# session cookie as it was when that request began, so a font or favicon
# request that started before GET's reply finished after it and put back a
# cookie without the code. The pending code is found by account instead
# (issue_challenge keeps one per account), and the QR comes only in the reply
# to the right code.
_SETUP_CODE_KIND = "totp_setup"
_SETUP_CODE_TTL_SEC = 600


def _account_email(username):
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        cursor.execute("SELECT email FROM admin_users WHERE username=%s", (username,))
        row = cursor.fetchone()
    finally:
        cursor.close()
        db.close()
    return (row[0] or "").strip() if row else ""


_NO_EMAIL = ({"ok": False, "msg": "Your account has no email address to send a code to. "
                                  "Ask the Administrator to add one."}, 400)


def _send_setup_code(username, email):
    """Email a code to the account's own address. One code a minute: asking
    again inside that sends nothing new ("sent": false)."""
    answer = {"ok": True, "email_code_required": True, "sent_to": _mask_identifier(email), "sent": False}
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        cursor.execute("SELECT 1 FROM login_otp_challenges WHERE kind=%s AND username=%s "
                       "AND created_at > NOW() - make_interval(secs => %s)",
                       (_SETUP_CODE_KIND, username, RESEND_AFTER_SEC))
        if cursor.fetchone():
            return jsonify(answer)
        _challenge_id, code = issue_challenge(cursor, _SETUP_CODE_KIND, username, _SETUP_CODE_TTL_SEC)
        db.commit()
    finally:
        cursor.close()
        db.close()
    if not send_totp_setup_email(email, username, code):
        return jsonify({"ok": False, "msg": "We couldn't email you a code. Try again later."}), 503
    log_security_event("auth.2fa_setup_code_sent", "Emailed a code to link an authenticator app",
                       level="INFO", identifier=username)
    return jsonify(dict(answer, sent=True))


def _setup_code_right(username, code):
    """Checks the account's pending code; each try counts (5 per code)."""
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        cursor.execute("SELECT id FROM login_otp_challenges WHERE kind=%s AND username=%s",
                       (_SETUP_CODE_KIND, username))
        row = cursor.fetchone()
        verified = verify_challenge(cursor, row[0], code, (_SETUP_CODE_KIND,)) if row else None
        db.commit()
    finally:
        cursor.close()
        db.close()
    return bool(verified and verified[1] == username)


@admin_views_bp.route("/api/settings/2fa/setup", methods=["GET", "POST"])
@admin_required
@limiter.limit("20 per hour", methods=["POST"])
def api_email_2fa_setup():
    """Linking an authenticator app, for an admin who has none linked yet.

    GET  -> {already_enabled: true}, or {email_code_required: true, sent_to}.
            Changes nothing and sends nothing: Settings asks on every load.
    POST {send: true}        -> emails the code (static/js/totp-setup.js
                                does this when the person asks for it).
    POST {email_code: "..."} -> the QR code to scan, once the code is right.

    Wrong codes count towards the authenticator lock (utils/totp.py), so
    guessing stops at 4 tries per 15 minutes whatever the address. The
    secret is kept (not rotated) until enrollment is confirmed via
    /2fa/enable."""
    username = session.get("admin_username")
    has_secret, enabled = admin_totp_state(username)
    if has_secret and enabled:
        return jsonify({"ok": True, "already_enabled": True})
    email = _account_email(username)
    if not email:
        return jsonify(_NO_EMAIL[0]), _NO_EMAIL[1]
    if request.method == "GET":
        return jsonify({"ok": True, "email_code_required": True, "sent_to": _mask_identifier(email)})
    body = request.get_json(silent=True) or {}
    if body.get("send"):
        return _send_setup_code(username, email)
    if totp_locked(username):
        return jsonify({"ok": False, "msg": TOTP_LOCKED_MSG}), 429
    if not _setup_code_right(username, str(body.get("email_code") or "")):
        note_totp_failure(username)
        log_security_event("auth.2fa_setup_code_failed", "Wrong or expired code to link an authenticator app",
                           level="WARNING", identifier=username, account_key=_account_key(username))
        return jsonify({"ok": False, "msg": "That code isn't right, or it has expired."}), 400
    secret, _enabled = get_or_create_admin_totp_secret(username)
    return jsonify({
        "ok": True, "already_enabled": False,
        "qr_code": totp_qr_data_uri(username, secret),
        "secret": secret,  # shown once, for manual entry if the QR can't be scanned
    })


@admin_views_bp.route("/api/settings/2fa/enable", methods=["POST"])
@admin_required
def api_email_2fa_enable():
    """Confirms enrollment: the admin must prove they actually captured the
    secret by entering one live code before totp_enabled flips on."""
    username = session.get("admin_username")
    code = (request.get_json(silent=True) or {}).get("code", "")
    if totp_locked(username):
        return jsonify({"ok": False, "msg": TOTP_LOCKED_MSG}), 429
    if not verify_totp_code(username, code, require_enabled=False):
        log_security_event("auth.2fa_enroll_failed", "TOTP enrollment confirmation failed",
                           level="WARNING", identifier=username)
        return jsonify({"ok": False, "msg": "Invalid code"}), 400
    mark_totp_enabled(username)
    # Confirming enrollment with a live code IS proof of possession -- as good
    # as verify-2fa. Without this, the frontend's "unlock immediately after
    # enabling" step would hit the require_email_2fa gate with no session
    # flag set yet, get a 403, and fall back to re-showing the enrollment
    # screen -- which looks exactly like "my code keeps getting rejected"
    # even though every code was valid the whole time.
    email_settings_step_up_refresh()
    log_security_event("auth.2fa_enrolled", "Admin enabled TOTP 2FA for Email Settings",
                       level="INFO", identifier=username)
    return jsonify({"ok": True})


@admin_views_bp.route("/api/settings/2fa/reset", methods=["POST"])
@admin_required
@limiter.limit("5 per hour")
def api_email_2fa_reset():
    """Re-enrollment for an admin who deleted the entry from their
    authenticator app: without this they can never produce a valid code
    again for any TOTP-gated area (Security hub, SOC, Email Settings), since
    the old secret is gone from their device but still enabled server-side.
    Requires the account password again -- an active session alone isn't
    enough proof to strip an existing MFA factor.

    Logged at ERROR (not WARNING) specifically so it fires the real-time
    security webhook alert alongside a best-effort email to the admin's own
    registered address -- stripping an MFA factor is exactly the kind of rare,
    high-consequence action that deserves an out-of-band notice, so the
    legitimate owner finds out even if a stolen session + phished password
    did this, not them."""
    username = session.get("admin_username")
    password = (request.get_json(silent=True) or {}).get("password", "")
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT password, email FROM admin_users WHERE username=%s", (username,))
    row = cursor.fetchone()
    cursor.close()
    db.close()
    if not row or not check_password_hash(row[0], password):
        log_security_event("auth.2fa_reset_denied", "TOTP reset attempt failed password check",
                           level="WARNING", identifier=username)
        return jsonify({"ok": False, "msg": "Incorrect password"}), 401
    admin_email = row[1]
    reset_admin_totp_secret(username)
    email_settings_step_up_clear()
    security_settings_step_up_clear()
    log_security_event("auth.2fa_reset", "Admin reset their TOTP secret for re-enrollment",
                       level="ERROR", identifier=username, account_key=_account_key(username))
    if admin_email:
        config = get_email_config()
        if config:
            try:
                send_email_smtp(
                    admin_email, "Your two-factor authentication was reset",
                    "<p>The two-factor authentication (TOTP) on your admin account "
                    f"(<b>{username}</b>) was just reset, and the old authenticator "
                    "entry no longer works.</p>"
                    "<p>If you just did this yourself to re-enroll, no action is needed.</p>"
                    "<p><b>If you did not do this</b>, someone may have your password -- "
                    "change it immediately and review the security event log.</p>",
                    config,
                )
            except Exception:
                app_log.error("Failed to send 2FA-reset notification to admin %s", username, exc_info=True)
    return jsonify({"ok": True})


@admin_views_bp.route("/api/settings/verify-2fa", methods=["POST"])
@admin_required
def api_settings_verify_2fa():
    """The step-up gate itself. On a correct code, opens a rolling 15-minute
    window (utils/auth.py:email_settings_step_up_refresh) that /api/settings/
    email and friends require. Session-based, not a separate cookie -- the
    admin session is already HTTP-only/secure per extensions.py's cookie
    config, so a second cookie would add no isolation, just complexity."""
    username = session.get("admin_username")
    code = (request.get_json(silent=True) or {}).get("code", "")
    if totp_locked(username):
        return jsonify({"ok": False, "msg": TOTP_LOCKED_MSG}), 429
    if not verify_totp_code(username, code, require_enabled=True):
        log_security_event("access.denied", "Invalid 2FA code for Email Settings step-up",
                           level="WARNING", identifier=username)
        return jsonify({"ok": False, "msg": "Invalid verification code"}), 401
    email_settings_step_up_refresh()
    log_security_event("auth.step_up_verified", "Admin completed 2FA step-up for Email Settings",
                       level="INFO", identifier=username)
    return jsonify({"ok": True, "expires_in": EMAIL_2FA_WINDOW_SEC})


@admin_views_bp.route("/api/settings/2fa/lock", methods=["POST"])
@admin_required
def api_settings_lock():
    """Explicit re-lock -- called by the frontend's inactivity timer, and
    available for a manual 'Lock' button. Idempotent."""
    email_settings_step_up_clear()
    return jsonify({"ok": True})


@admin_views_bp.route("/api/settings/email")
@role_required("admin")
@require_email_2fa
@data_cache("admin_views")
def api_get_email_settings():
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    # smtp_pass is deliberately never selected here -- the password can only
    # reach the client via the separate, individually-logged reveal endpoint.
    cursor.execute(
        "SELECT smtp_host, smtp_port, smtp_user, from_name, from_email, "
        "(smtp_pass IS NOT NULL AND smtp_pass != '') AS has_password "
        "FROM email_config ORDER BY id DESC LIMIT 1"
    )
    row = cursor.fetchone()
    cursor.close()
    db.close()
    if not row:
        return jsonify({"ok": True, "config": None, "expires_in": EMAIL_2FA_WINDOW_SEC})
    return jsonify({
        "ok": True,
        "config": {
            "host": row[0], "port": row[1], "user": row[2],
            "password": "********" if row[5] else "",
            "from_name": row[3], "from_email": row[4] or row[2],
        },
        "expires_in": EMAIL_2FA_WINDOW_SEC,
    })


@admin_views_bp.route("/api/settings/email", methods=["POST"])
@role_required("admin")
@require_email_2fa
def api_save_email_settings():
    data = request.get_json(silent=True) or {}
    host = (data.get("host") or "").strip()
    port = data.get("port")
    user = (data.get("user") or "").strip()
    from_name = (data.get("from_name") or "HRzest.com").strip()
    from_email = (data.get("from_email") or "").strip() or user
    password = (data.get("password") or "").strip()
    if not host or not port or not user:
        return jsonify({"ok": False, "msg": "Host, port, and username are required"}), 400
    try:
        port = int(port)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "msg": "Port must be a number"}), 400
    from utils.email_utils import smtp_host_problem
    _host_err = smtp_host_problem(host, port)
    if _host_err:
        return jsonify({"ok": False, "msg": _host_err}), 400

    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    # A masked or blank password means "leave it unchanged" -- only a genuine
    # new value gets (re-)encrypted. This is the fix for the bug where the
    # server-rendered form used to re-save its own displayed ciphertext as
    # the "new" password on every unrelated edit, corrupting it.
    if password and password != "********":
        encrypted_password = encrypt_pii(password)
    else:
        cursor.execute("SELECT smtp_pass FROM email_config ORDER BY id DESC LIMIT 1")
        prev = cursor.fetchone()
        # re-encrypt, not copy: the fetch already decrypted it (database.py)
        encrypted_password = encrypt_pii(decrypt_pii(prev[0])) if prev and prev[0] else ""
    cursor.execute("DELETE FROM email_config")
    cursor.execute(
        "INSERT INTO email_config (smtp_host, smtp_port, smtp_user, smtp_pass, from_name, from_email) "
        "VALUES (%s,%s,%s,%s,%s,%s)",
        (host, port, user, encrypted_password, from_name, from_email),
    )
    db.commit()
    cursor.close()
    db.close()
    log_security_event("data.update", "Admin updated SMTP configuration",
                       level="INFO", identifier=session.get("admin_username"))
    return jsonify({"ok": True})


@admin_views_bp.route("/api/settings/email/reveal-password", methods=["POST"])
@role_required("admin")
@require_email_2fa
def api_reveal_email_password():
    """Separate from the GET above on purpose: viewing the masked settings
    and revealing the real password are different sensitivity levels, so
    each admin action to actually see the plaintext gets its own audit-log
    line rather than being indistinguishable from a routine page load."""
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT smtp_pass FROM email_config ORDER BY id DESC LIMIT 1")
    row = cursor.fetchone()
    cursor.close()
    db.close()
    if not row or not row[0]:
        return jsonify({"ok": False, "msg": "No SMTP password set"}), 404
    log_security_event("data.reveal", "Admin revealed SMTP password in Email Settings",
                       level="WARNING", identifier=session.get("admin_username"))
    return jsonify({"ok": True, "password": decrypt_pii(row[0])})
