# -*- coding: utf-8 -*-
"""platform_admin: login (password + emailed MFA code, then an authenticator
code for an operator who has added one) and logout"""
import time
from database import get_master_db
from extensions import app_log, limiter, log_security_event
from flask import current_app, flash, jsonify, redirect, render_template, request, session
from utils import platform_totp
from utils.auth import (
    _LOGIN_LOCKOUT_MINUTES, _account_key, _count_failure, _forget_failures, _lock_ends, _lockout_key,
    _mask_identifier, check_password_hash, dummy_password_check, log_password_accepted,
)
from utils.login_otp import (
    MAX_RESENDS, RESEND_AFTER_SEC, challenge_owner, discard_challenge, issue_challenge, json_requested,
    resend_wait, verify_challenge,
)
from utils.session_risk import end_session_server_side, ensure_session_id
from utils.totp import send_mfa_login_email
from . import _MFA_OTP_TTL_SEC, platform_admin_bp, platform_admin_password_version


def _complete_platform_admin_login(username, totp=False):
    """Build the real session once credentials (and MFA, when required)
    have checked out -- shared by the authenticator step, the emailed-code
    completion below and the direct-login path taken when
    MANDATORY_PLATFORM_ADMIN_MFA is off. `totp`: the sign-in passed an
    authenticator code (read by PLATFORM_ADMIN_REQUIRE_TOTP's gate)."""
    session.clear()
    session["platform_admin_logged_in"] = True
    session["platform_admin_username"] = username
    session["platform_admin_last_activity"] = time.time()
    session["platform_admin_totp"] = bool(totp)
    # Signing in is a fresh confirmation of the password (and authenticator):
    # destructive actions don't ask again for the next 15 minutes
    # (authenticator.py's _recent_confirmation_required).
    session["platform_admin_confirmed_at"] = time.time()
    # Picked up by app.py's _enforce_session_lifetime before_request hook
    # (not gated on admin_logged_in -- it checks this key on every
    # request), giving this identity the same 8-hour absolute session cap
    # as every other login flow, for free.
    session["_session_created"] = time.time()
    session.permanent = True
    # Which password this session was opened with: a later reset
    # (scripts/seed_platform_admin.py --reset) moves it, and
    # _platform_admin_required then ends this session.
    try:
        session["platform_admin_pwv"] = platform_admin_password_version(username) or ""
    except Exception as exc:
        app_log.warning("Platform admin password version lookup failed: %s", type(exc).__name__)
        session["platform_admin_pwv"] = ""
    # Server-side session id, so logout can revoke this session
    # (security review Section 9; checked by _platform_admin_required).
    ensure_session_id(session)
    log_security_event(
        "auth.platform_admin_login_success",
        f"Platform admin session established for '{username}'",
        level="INFO", identifier=username, totp=bool(totp),
    )
    return redirect("/super_admin")


# The authenticator step (security review 2026-12-15): after the password
# and the emailed code, an operator who has added an authenticator app types
# its current code before the session is signed in, so the password plus the
# operator's mailbox no longer open the console. The waiting sign-in lives in
# the session for _MFA_OTP_TTL_SEC; the code is checked against att_master
# (utils/platform_totp.py: single-use, 4 wrong codes lock it for 15 minutes).
_TOTP_WRONG_MSG = "Invalid code: that is not the current code in your authenticator app. Try again."
_TOTP_REUSED_MSG = "Invalid code: that code was already used. Wait for the next one in your authenticator app."
_TOTP_EXPIRED_MSG = "Sign-in expired: sign in again."


def _after_first_factors(username):
    """The password (and emailed code, when required) checked out: sign in,
    or first ask for the authenticator code if the operator has one."""
    if not platform_totp.enrolled(username):
        return _complete_platform_admin_login(username)
    session.clear()
    session["platform_totp_pending"] = True
    session["platform_totp_user"] = username
    session["platform_totp_started"] = time.time()
    return redirect("/super_admin/login")


def _totp_step(error=None):
    return render_template("super_admin_login.html", totp_step=True, error=error,
                           totp_user=session.get("platform_totp_user"))


def _totp_step_post():
    username = session.get("platform_totp_user") or ""
    result = platform_totp.check(username, request.form.get("totp_code"))
    if result == "ok":
        return _complete_platform_admin_login(username, totp=True)
    if result != "locked":
        log_security_event(
            "auth.platform_admin_mfa_failure", "Invalid platform admin authenticator code",
            level="WARNING", identifier=_mask_identifier(username), factor="totp", result=result,
            account_key=_account_key(_lockout_key(username)),
        )
    if result in ("locked", "none") or platform_totp.locked(username):
        # Locked: this sign-in is over; the next one meets the same lock.
        session.clear()
        msg = _TOTP_EXPIRED_MSG if result == "none" else platform_totp.LOCKED_MSG
        return render_template("super_admin_login.html", error=msg)
    return _totp_step(_TOTP_REUSED_MSG if result == "reused" else _TOTP_WRONG_MSG)


# The code step's messages ("Type: reason", never markup).
_WRONG_MSG = "Invalid code: that is not the latest code we emailed. Check your inbox and try again."
_USED_UP_MSG = "Invalid code: too many wrong tries, or the code has expired. Sign in again to get a new code."
_EXPIRED_MSG = "Code expired: codes last 5 minutes. Sign in again to get a new one."
_NO_SESSION_MSG = "Session expired: sign in again to get a code."


def _code_step(error=None):
    """The glass code step of super_admin_login.html."""
    return render_template("super_admin_login.html", mfa_step=True, error=error,
                           resend_wait=resend_wait(session.get("platform_mfa_issued_at")))


def _reply(ok, msg=None, dest=None, wait=None):
    """The code page's fetch() answer: {ok, msg?, redirect?, wait?}."""
    body = {"ok": bool(ok)}
    if msg:
        body["msg"] = msg
    if dest:
        body["redirect"] = dest
    if wait:
        body["wait"] = wait
    return jsonify(body)


def _code_step_over(msg):
    """End the waiting sign-in and go back to the password step."""
    _discard_platform_challenge(session.get("platform_mfa_challenge_id"))
    session.clear()
    if json_requested():
        return _reply(False, msg, dest="/super_admin/login")
    return render_template("super_admin_login.html", error=msg)


# Per-name lockout, the rule a company's own sign-ins follow (utils/auth.py):
# 4 wrong passwords lock the name for 15 minutes. The per-IP rate limit alone
# let a password be guessed for ever from enough addresses (security review
# 2026-11-27). Counted for unknown names too, so a lock doesn't tell anyone a
# name exists. Kept in att_master.login_attempts (migrations/master.py), as
# the console has no company schema, and written synchronously: one or two
# accounts behind a per-IP limit is no flood to keep off the request thread.
# A password reset (scripts/seed_platform_admin.py --reset) lifts the lock.
PLATFORM_ATTEMPT_TYPE = "platform_admin"
_LOCKED_MSG = f"Too many failed attempts. Try again in {_LOGIN_LOCKOUT_MINUTES} minutes."


def _platform_attempts(step, username):
    """One login_attempts step for this name in att_master: "locked" (is it
    locked now?), "failed" (count a wrong password) or "cleared" (a right
    one). A step that can't run is logged and treated as no lock, the same
    choice a company's _check_login_lockout makes, so a database hiccup
    can't keep the owner out."""
    try:
        conn = get_master_db()
        cur = conn.cursor()
        try:
            key = _lockout_key(username)
            if step == "locked":
                return _lock_ends(cur, key, PLATFORM_ATTEMPT_TYPE) is not None
            if step == "failed":
                _count_failure(cur, conn, key, PLATFORM_ATTEMPT_TYPE)
            else:
                _forget_failures(cur, conn, key, PLATFORM_ATTEMPT_TYPE)
        finally:
            cur.close()
            conn.close()
    except Exception as exc:
        app_log.warning("Platform admin lockout step '%s' failed: %s", step, type(exc).__name__)
    return False


def _discard_platform_challenge(challenge_id):
    if not challenge_id:
        return
    try:
        conn = get_master_db()
        cur = conn.cursor()
        try:
            discard_challenge(cur, challenge_id)
            conn.commit()
        finally:
            cur.close()
            conn.close()
    except Exception as exc:
        app_log.warning("Could not discard platform admin login challenge: %s", type(exc).__name__)


def operator_password_ok(username, password):
    """Re-check a signed-in operator's password (adding or removing the
    authenticator, confirming a destructive action) under the sign-in's own
    lock: refused unchecked while the name is locked, and a wrong one counts
    towards it, so a copied session cookie can't be used to guess the
    password. -> (ok, message for the page or None)."""
    password = (password or "").strip()  # as the sign-in form does
    if _platform_attempts("locked", username):
        return False, _LOCKED_MSG
    conn = get_master_db()
    cur = conn.cursor()
    try:
        cur.execute("SELECT password FROM platform_admins WHERE username=%s", (username,))
        row = cur.fetchone()
    finally:
        cur.close()
        conn.close()
    if row and check_password_hash(row[0], password):
        _platform_attempts("cleared", username)
        return True, None
    if not row:
        dummy_password_check(password)
    _platform_attempts("failed", username)
    log_security_event(
        "auth.platform_admin_reauth_failed", "Wrong password when a platform admin confirmed it in the console",
        level="WARNING", identifier=_mask_identifier(username), account_key=_account_key(_lockout_key(username)),
    )
    return False, "Wrong password."


@platform_admin_bp.route("/super_admin/login", methods=["GET", "POST"])
@limiter.limit("10 per 15 minutes")
def platform_admin_login():
    """Single-page credentials + emailed-OTP MFA login -- one URL, one
    template. Which of the two steps renders is driven entirely by session
    state (platform_mfa_pending), not by a second page: submitting
    username/password here starts the OTP step in place (re-renders this
    same route); submitting otp_code here while that session state is set
    completes it via _complete_platform_admin_login. An operator with an
    authenticator app then gets a third step the same way
    (platform_totp_pending, field totp_code)."""
    if session.get("platform_admin_logged_in"):
        return redirect("/super_admin")

    if request.args.get("restart"):
        _discard_platform_challenge(session.get("platform_mfa_challenge_id"))
        session.pop("platform_mfa_pending", None)
        session.pop("platform_mfa_user", None)
        session.pop("platform_mfa_challenge_id", None)
        session.pop("platform_mfa_issued_at", None)
        session.pop("platform_mfa_resends", None)
        session.pop("platform_totp_pending", None)
        session.pop("platform_totp_user", None)
        session.pop("platform_totp_started", None)
        return redirect("/super_admin/login")

    if session.get("platform_totp_pending"):
        if (time.time() - (session.get("platform_totp_started") or 0)) > _MFA_OTP_TTL_SEC:
            session.clear()
            return render_template("super_admin_login.html", error=_TOTP_EXPIRED_MSG)
        if request.method == "POST" and "totp_code" in request.form:
            return _totp_step_post()
        return _totp_step()

    mfa_pending = bool(session.get("platform_mfa_pending"))
    if mfa_pending:
        issued_at = session.get("platform_mfa_issued_at") or 0
        if (time.time() - issued_at) > _MFA_OTP_TTL_SEC:
            return _code_step_over(_EXPIRED_MSG)

    if request.method == "POST" and mfa_pending and "otp_code" in request.form:
        display_user = session.get("platform_mfa_user")
        submitted = (request.form.get("otp_code") or "").strip()
        # The code is checked against the att_master challenge row; the
        # session only ever held the opaque challenge id.
        conn = get_master_db()
        cur = conn.cursor()
        try:
            verified = verify_challenge(cur, session.get("platform_mfa_challenge_id", ""), submitted,
                                        ("platform_admin",))
            conn.commit()
            used_up = not verified and challenge_owner(cur, session.get("platform_mfa_challenge_id", "")) is None
        finally:
            cur.close()
            conn.close()
        if verified:
            resp = _after_first_factors(verified[1])
            # The glass code page verifies with fetch() and opens the
            # console -- or the authenticator step -- itself (static/glass-otp.js).
            return _reply(True, dest=resp.location) if json_requested() else resp

        log_security_event(
            "auth.platform_admin_mfa_failure", "Invalid platform admin login MFA code",
            level="WARNING", identifier=_mask_identifier(display_user),
        )
        if used_up:
            return _code_step_over(_USED_UP_MSG)
        return _reply(False, _WRONG_MSG) if json_requested() else _code_step(_WRONG_MSG)

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()

        # Before the password is looked at, so a locked name can't be
        # guessed at all.
        if username and _platform_attempts("locked", username):
            log_security_event(
                "auth.platform_admin_login_failed", "Platform admin login refused: name locked after failed attempts",
                level="WARNING", identifier=_mask_identifier(username), locked=True,
                account_key=_account_key(_lockout_key(username)),
            )
            return render_template("super_admin_login.html", error=_LOCKED_MSG)

        row = None
        if username:
            conn = get_master_db()
            cur = conn.cursor(buffered=True)
            cur.execute("SELECT password, email FROM platform_admins WHERE username=%s", (username,))
            row = cur.fetchone()
            cur.close()
            conn.close()

        if row and check_password_hash(row[0], password):
            _platform_attempts("cleared", username)
            log_password_accepted(username, PLATFORM_ATTEMPT_TYPE)
            # Local-dev escape hatch, same convention as blueprints/auth.py's
            # MANDATORY_LOGIN_MFA -- defaults True (secure by default), only
            # off when explicitly set in .env. Password is still checked
            # above either way; this only skips the emailed-OTP step, never
            # the authenticator step.
            if not current_app.config["MANDATORY_PLATFORM_ADMIN_MFA"]:
                return _after_first_factors(username)

            email = row[1]
            conn = get_master_db()
            cur = conn.cursor()
            try:
                challenge_id, otp_code = issue_challenge(cur, "platform_admin", username, _MFA_OTP_TTL_SEC)
                conn.commit()
            finally:
                cur.close()
                conn.close()
            try:
                send_mfa_login_email(email, username, "Platform Administrator", "", otp_code)
            except Exception as exc:
                app_log.warning("Platform admin MFA email send error: %s", type(exc).__name__)

            session.clear()
            session["platform_mfa_pending"] = True
            session["platform_mfa_user"] = username  # display only
            session["platform_mfa_challenge_id"] = challenge_id
            session["platform_mfa_issued_at"] = time.time()
            return _code_step()

        if not row:
            dummy_password_check(password)
        log_security_event(
            "auth.platform_admin_login_failed",
            "Failed platform admin login attempt",
            level="WARNING", identifier=_mask_identifier(username),
            account_key=_account_key(_lockout_key(username)),
        )
        if username:
            _platform_attempts("failed", username)
        return render_template("super_admin_login.html", error="Invalid credentials.")

    return _code_step() if mfa_pending else render_template("super_admin_login.html")


@platform_admin_bp.route("/super_admin/login/resend", methods=["POST"])
@limiter.limit("6 per 15 minutes")
def platform_admin_resend_code():
    """"Resend code" on the code step: a new code for the sign-in waiting
    in this session, at most every RESEND_AFTER_SEC and MAX_RESENDS times.
    The account comes from the att_master challenge row, never the session;
    the new code replaces the old."""
    json_mode = json_requested()

    def answer(ok, msg, dest=None, wait=None):
        if json_mode:
            return _reply(ok, msg, dest=dest, wait=wait)
        if dest:
            return redirect(dest)
        flash(msg, "notice" if ok else "error")
        return redirect("/super_admin/login")

    challenge_id = session.get("platform_mfa_challenge_id")
    if not session.get("platform_mfa_pending") or not challenge_id:
        return answer(False, _NO_SESSION_MSG, dest="/super_admin/login")
    wait = resend_wait(session.get("platform_mfa_issued_at"))
    if wait:
        return answer(False, f"Too soon: you can ask for a new code in {wait} seconds.", wait=wait)
    if int(session.get("platform_mfa_resends") or 0) >= MAX_RESENDS:
        return answer(False, "Too many codes: sign in again to get another one.")

    conn = get_master_db()
    cur = conn.cursor()
    try:
        owner = challenge_owner(cur, challenge_id)
        email = None
        if owner and owner[0] == "platform_admin":
            cur.execute("SELECT email FROM platform_admins WHERE username=%s", (owner[1],))
            row = cur.fetchone()
            email = row[0] if row else None
        if email:
            new_id, otp_code = issue_challenge(cur, "platform_admin", owner[1], _MFA_OTP_TTL_SEC)
            conn.commit()
    finally:
        cur.close()
        conn.close()
    if not owner:
        session.clear()
        return answer(False, _USED_UP_MSG, dest="/super_admin/login")
    if not email:
        return answer(False, "No email on file: add one to this platform admin account, then sign in again.")

    try:
        send_mfa_login_email(email, owner[1], "Platform Administrator", "", otp_code)
    except Exception as exc:
        app_log.warning("Platform admin MFA email send error: %s", type(exc).__name__)
    session["platform_mfa_challenge_id"] = new_id
    session["platform_mfa_issued_at"] = time.time()
    session["platform_mfa_resends"] = int(session.get("platform_mfa_resends") or 0) + 1
    log_security_event("auth.platform_admin_mfa_resent", "Platform admin login code sent again",
                       level="INFO", identifier=_mask_identifier(owner[1]))
    return answer(True, "New code sent: check your email. It replaces the earlier code.", wait=RESEND_AFTER_SEC)


@platform_admin_bp.route("/super_admin/logout", methods=["POST"])
def platform_admin_logout():
    end_session_server_side(session, session.get("platform_admin_username"))
    return redirect("/super_admin/login")
