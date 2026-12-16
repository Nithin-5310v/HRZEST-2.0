# -*- coding: utf-8 -*-
"""platform_admin: the operator's authenticator app, and confirming it's
still them before a destructive action (security review 2026-12-15).

Adding one: the signed-in operator re-enters their password, scans the QR
(or types the secret), and confirms with a code from the app; only then is
the secret saved (encrypted) to att_master.platform_admins. Until then it
lives in this session only, encrypted with the same key. From the next
sign-in, the console asks for the app's code after the emailed code
(auth.py). Removing it needs the password and a current code. Adding or
removing one signs out the operator's other console sessions (the session
version in __init__.py's platform_admin_password_version).

PLATFORM_ADMIN_REQUIRE_TOTP: an operator without one is sent to this page
after sign-in and can use nothing else until they have added one
(__init__.py's must_add_authenticator).

Recovery for an operator who lost the phone, on the server:
    python scripts/seed_platform_admin.py --username <name> --reset
sets a new password and removes the authenticator app.
"""
import functools
import time

from extensions import limiter, log_security_event
from flask import current_app, flash, redirect, render_template, request, session
from utils import platform_totp
from utils.auth import _account_key, _lockout_key, _mask_identifier
from utils.helpers import decrypt_pii, encrypt_pii
from . import (
    AUTHENTICATOR_URL, _platform_admin_required, must_add_authenticator, platform_admin_bp,
    platform_admin_password_version,
)
from .auth import operator_password_ok

_PENDING_KEY = "platform_totp_enrol"
_PENDING_TTL_SEC = 10 * 60
CONFIRM_WINDOW_SEC = 15 * 60

_WRONG_CODE_MSG = "Wrong code: type the 6-digit code your authenticator app shows now."
_REUSED_CODE_MSG = "That code was already used: wait for the next one in your authenticator app."


def _username():
    return session.get("platform_admin_username") or ""


def _refresh_session_version():
    """Adding or removing the authenticator moved the operator's session
    version (ending their other sessions); keep this one signed in."""
    try:
        session["platform_admin_pwv"] = platform_admin_password_version(_username()) or ""
    except Exception:
        pass  # the per-request check fails open on a DB error too


def _pending_secret(username):
    """The secret this session is in the middle of adding, or None."""
    pending = session.get(_PENDING_KEY)
    if not isinstance(pending, dict) or pending.get("user") != username:
        return None
    if (time.time() - (pending.get("at") or 0)) > _PENDING_TTL_SEC:
        session.pop(_PENDING_KEY, None)
        return None
    return decrypt_pii(pending.get("secret") or "") or None


def _code_problem(username, field):
    """None when request.form[field] is a right, unused code from the
    operator's authenticator app; otherwise what to tell them. Wrong codes
    count towards the authenticator lock and are logged like a wrong code
    at sign-in."""
    result = platform_totp.check(username, request.form.get(field))
    if result == "ok":
        return None
    if result != "locked":
        log_security_event(
            "auth.platform_admin_mfa_failure", "Invalid platform admin authenticator code",
            level="WARNING", identifier=_mask_identifier(username), factor="totp", result=result,
            purpose=request.endpoint, account_key=_account_key(_lockout_key(username)),
        )
    if result == "locked" or platform_totp.locked(username):
        return platform_totp.LOCKED_MSG
    return _REUSED_CODE_MSG if result == "reused" else _WRONG_CODE_MSG


def _secret_groups(secret):
    return " ".join(secret[i:i + 4] for i in range(0, len(secret), 4))


@platform_admin_bp.route(AUTHENTICATOR_URL)
@_platform_admin_required
def platform_admin_authenticator():
    username = _username()
    since = platform_totp.enrolled_since(username)
    secret = None if since else _pending_secret(username)
    return render_template(
        "super_admin_authenticator.html", since=since, required=must_add_authenticator(),
        secret=_secret_groups(secret) if secret else None,
        qr=platform_totp.qr_data_uri(username, secret) if secret else None,
        require_all=bool(current_app.config.get("PLATFORM_ADMIN_REQUIRE_TOTP")),
    )


@platform_admin_bp.route(AUTHENTICATOR_URL + "/start", methods=["POST"])
@limiter.limit("10 per 15 minutes")
@_platform_admin_required
def platform_admin_authenticator_start():
    """Step 1 of adding one: the password again, then a new secret to scan."""
    username = _username()
    if platform_totp.enrolled(username):
        flash("An authenticator app is already on for this account.", "error")
        return redirect(AUTHENTICATOR_URL)
    ok, msg = operator_password_ok(username, request.form.get("password"))
    if not ok:
        flash(msg, "error")
        return redirect(AUTHENTICATOR_URL)
    session[_PENDING_KEY] = {"user": username, "secret": encrypt_pii(platform_totp.new_secret()),
                             "at": time.time()}
    return redirect(AUTHENTICATOR_URL)


@platform_admin_bp.route(AUTHENTICATOR_URL + "/confirm", methods=["POST"])
@limiter.limit("10 per 15 minutes")
@_platform_admin_required
def platform_admin_authenticator_confirm():
    """Step 2: a code from the app proves it was scanned right; only now is
    the secret saved."""
    username = _username()
    secret = _pending_secret(username)
    if not secret:
        flash("That setup expired: start again.", "error")
        return redirect(AUTHENTICATOR_URL)
    step = platform_totp.code_step(secret, request.form.get("totp_code"))
    if step is None:
        flash(_WRONG_CODE_MSG + " Nothing was saved.", "error")
        return redirect(AUTHENTICATOR_URL)
    session.pop(_PENDING_KEY, None)
    if not platform_totp.save(username, secret, step):
        flash("An authenticator app is already on for this account.", "error")
        return redirect(AUTHENTICATOR_URL)
    session["platform_admin_totp"] = True
    _refresh_session_version()
    log_security_event("auth.platform_admin_totp_enrolled",
                       "Platform admin added an authenticator app; their other console sessions are signed out",
                       level="WARNING", identifier=username)
    flash("Authenticator app added. Sign-in now asks for its code after the emailed code.", "success")
    return redirect("/super_admin")


@platform_admin_bp.route(AUTHENTICATOR_URL + "/cancel", methods=["POST"])
@_platform_admin_required
def platform_admin_authenticator_cancel():
    session.pop(_PENDING_KEY, None)
    return redirect(AUTHENTICATOR_URL)


@platform_admin_bp.route(AUTHENTICATOR_URL + "/remove", methods=["POST"])
@limiter.limit("10 per 15 minutes")
@_platform_admin_required
def platform_admin_authenticator_remove():
    """Needs the password and a current code: a session cookie alone can't
    take the authenticator off the account."""
    username = _username()
    ok, msg = operator_password_ok(username, request.form.get("password"))
    if ok:
        msg = _code_problem(username, "totp_code")
    if msg:
        flash(msg, "error")
        return redirect(AUTHENTICATOR_URL)
    platform_totp.remove_now(username)
    session["platform_admin_totp"] = False
    _refresh_session_version()
    log_security_event("auth.platform_admin_totp_removed",
                       "Platform admin removed their authenticator app; their other console sessions are signed out",
                       level="WARNING", identifier=username)
    flash("Authenticator app removed. Sign-in no longer asks for its code.", "success")
    return redirect(AUTHENTICATOR_URL)


# ── Recent confirmation before destructive actions ───────────────────────────
# Deleting or suspending a company and changing the platform-wide billing
# rate need the password -- and the authenticator code, once one is added --
# confirmed within CONFIRM_WINDOW_SEC. Signing in counts (auth.py sets
# platform_admin_confirmed_at). Otherwise the action answers with a page that
# asks for them and posts the same form back to the same URL; the action
# runs once they check out. A stolen session cookie alone can't delete a
# company. Off for the test suite (tests/conftest.py), like the other gates.
_CONFIRM_FIELDS = ("confirm_password", "confirm_totp")


def _recently_confirmed():
    return (time.time() - (session.get("platform_admin_confirmed_at") or 0)) <= CONFIRM_WINDOW_SEC


def _confirmation_problem(username, needs_totp):
    ok, msg = operator_password_ok(username, request.form.get("confirm_password"))
    if not ok:
        return msg
    return _code_problem(username, "confirm_totp") if needs_totp else None


def _recent_confirmation_required(action):
    """`action`: what the confirmation page says is being done, e.g.
    "Delete a company". Goes under @_platform_admin_required."""
    def decorator(view):
        @functools.wraps(view)
        def wrapped(*args, **kwargs):
            if not current_app.config.get("PLATFORM_ADMIN_STEP_UP", True) or _recently_confirmed():
                return view(*args, **kwargs)
            username = _username()
            needs_totp = bool(session.get("platform_admin_totp")) or platform_totp.enrolled(username)
            error = None
            if "confirm_password" in request.form:
                error = _confirmation_problem(username, needs_totp)
                if error is None:
                    session["platform_admin_confirmed_at"] = time.time()
                    log_security_event("auth.platform_admin_step_up", f"Platform admin confirmed it's them: {action}",
                                       level="INFO", identifier=username, endpoint=request.endpoint)
                    return view(*args, **kwargs)
            fields = [(name, value) for name, values in request.form.lists()
                      if name != "_csrf_token" and name not in _CONFIRM_FIELDS for value in values]
            return render_template("super_admin_confirm.html", action=action, post_to=request.path,
                                   fields=fields, needs_totp=needs_totp, error=error,
                                   minutes=CONFIRM_WINDOW_SEC // 60)
        return wrapped
    return decorator
