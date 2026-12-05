# -*- coding: utf-8 -*-
"""Changing an admin's own email -- where sign-in codes, password-reset links and
security notices go -- needs the password the person signed in with, and the
address it replaces is told (security review 2026-11-27, finding 3).

Before, anyone holding an admin session (a stolen cookie, a borrowed laptop)
could point the account's email at themselves without a password and nobody was
told; the next password reset then went to them.

Both places that change it use this module:
  Settings -> Admin Recovery Email   (blueprints/auth.admin_set_recovery_email)
  Organization -> your work email     (blueprints/company_profile.profile_details_save)
Saving the same address again (in any letter case) asks for nothing.
"""
import re

EMAIL_RE = re.compile(r"^[^@\s,;:<>]+@[^@\s,;:<>]+\.[^@\s,;:<>]+$")
MAX_LEN = 150


def valid(email):
    return isinstance(email, str) and len(email) <= MAX_LEN and bool(EMAIL_RE.match(email))


def current(cursor, username):
    """The admin's email now ("" when none)."""
    cursor.execute("SELECT email FROM admin_users WHERE username=%s", (username,))
    row = cursor.fetchone()
    return (row[0] or "").strip() if row else ""


def is_change(old, new):
    return (old or "").strip().lower() != (new or "").strip().lower()


def confirm_password(username, password):
    """True when `password` is the one this session signed in with
    (utils/auth.check_own_password) or a current code from the account's
    authenticator app. The code is the way in for an admin whose company was
    created with Google sign-in: that account's stored password is random and
    never known, but admin sessions must enrol an authenticator
    (MANDATORY_ADMIN_MFA). A session alone has neither. A wrong value is a
    security event: someone holding the session tried to take over where the
    account's resets go."""
    from extensions import log_security_event
    from utils.auth import _account_key, check_own_password
    if check_own_password(password):
        return True
    value = (password or "").strip() if isinstance(password, str) else ""
    if re.fullmatch(r"\d{6}", value):
        from utils.totp import verify_totp_code
        try:
            if verify_totp_code(username, value, require_enabled=True):
                return True
        except Exception:       # an unreadable secret is a wrong code, not a 500
            pass
    log_security_event("auth.recovery_email_change_refused",
                       "Admin email change refused: the current password was not given or not correct",
                       level="WARNING", identifier=username, account_key=_account_key(username))
    return False


def after_change(username, old, new):
    """Audit row, SOC event (sensitive_admin_change, account_takeover_pattern) and
    a notice to the address that was replaced. Neither address is logged."""
    from flask import request
    from extensions import log_security_event
    from utils.auth import _account_key
    from utils.email_utils import notify_email_changed
    from utils.helpers import _audit
    _audit("update_recovery_email", "admin_users", username, "recovery email changed")
    log_security_event("auth.recovery_email_changed", "Admin recovery email changed",
                       level="WARNING", identifier=username, account_key=_account_key(username))
    notify_email_changed(old, username, new, request.remote_addr if request else None)
