# -*- coding: utf-8 -*-
"""Changing the bank account an employee's salary is paid into
(security review 2026-12-15).

Before, a signed-in session alone -- the website's cookie or the app's Bearer
token, stolen or left open on a shared machine -- could point the next salary
payment at another account, and nobody was told. Now, at both self-service
routes (blueprints/employee_portal: /update_my_bank_details on the web,
POST /api/employee/bank_details in the app):

  * a change of the bank name, account number or IFSC needs the current
    password of whoever is signed in. Saving the same form with only
    Aadhaar/PAN/UAN edits asks for nothing;
  * a refusal is a security event (employee.bank_change_refused);
  * a change that goes through is emailed to the employee's address on file.

HR and admins have no screen that edits an existing employee's bank details
(the Add Employee form sets them once, for a new hire), so these two routes
are the only place they change.
"""
import html
from collections import namedtuple

BANK_FIELDS = ("bank_name", "bank_account", "bank_ifsc")

# The app's refusal. Versions of the app without the password field get this
# too, so it tells them what to do.
APP_PASSWORD_MSG = ("Enter your current password to change bank details. "
                    "If your app has no password field, update the app.")
NO_PASSWORD_MSG = ("Your account has no password to confirm this change with. "
                   "Ask HR to update your bank details.")

Current = namedtuple("Current", "bank name email")


def submitted(get):
    """The bank values sent, cleaned the way they are stored: trimmed, IFSC
    in capitals, blank as None. `get(key)` reads the form or JSON body."""
    values = {}
    for field in BANK_FIELDS:
        raw = get(field)
        value = (raw if isinstance(raw, str) else "" if raw is None else str(raw)).strip()
        if field == "bank_ifsc":
            value = value.upper()
        values[field] = value or None
    return values


def current(emp_id):
    """The employee's bank values now (decrypted), name and email; None when
    there is no such employee."""
    from utils.helpers import _db, decrypt_pii
    with _db() as (cur, _conn):
        cur.execute("SELECT bank_name, bank_account, bank_ifsc, name, email FROM employees "
                    "WHERE employee_id=%s", (emp_id,))
        row = cur.fetchone()
    if not row:
        return None
    bank = submitted(dict(zip(BANK_FIELDS, (decrypt_pii(v) for v in row[:3]))).get)
    return Current(bank, row[3], decrypt_pii(row[4]))


def is_change(before, after):
    return any((before.get(f) or None) != (after.get(f) or None) for f in BANK_FIELDS)


def web_account():
    """(table, id) of the login this browser session was opened with: the
    credential stamped at sign-in (session['_pwv']). An HR employee or the
    owner admin using their own employee record therefore confirms with the
    password they actually sign in with (utils/auth.check_own_password reads
    the same stamp)."""
    from flask import session
    from utils.auth import _PASSWORD_TABLES
    pwv = session.get("_pwv") or []
    if len(pwv) >= 2 and pwv[0] in _PASSWORD_TABLES and pwv[1]:
        return pwv[0], pwv[1]
    if session.get("admin_logged_in"):
        return "admin_users", session.get("admin_username")
    return "employees", session.get("employee_id")


def _password_verdict(account, password):
    """'ok', 'missing' (nothing typed), 'wrong', or 'none' (the account has no
    password to check against)."""
    from utils.auth import _PASSWORD_TABLES, check_password_hash
    from utils.helpers import _db
    table, ident = account if account else (None, None)
    if table not in _PASSWORD_TABLES or not ident:
        return "none"
    google = "oauth_provider" if table == "admin_users" else "NULL"
    with _db() as (cur, _conn):
        cur.execute(f"SELECT password, {google} FROM {table} WHERE {_PASSWORD_TABLES[table]}=%s",  # nosec B608 -- whitelisted literals
                    (ident,))
        row = cur.fetchone()
    if not row or not row[0]:
        return "none"
    if not isinstance(password, str) or not password:
        return "missing"
    if check_password_hash(row[0], password):
        return "ok"
    # An admin account made through Google sign-in has a random, unusable
    # stored password: it confirms with its authenticator code instead, as
    # for its own email change (utils/account_email.confirm_password).
    code = password.strip()
    if row[1] and len(code) == 6 and code.isdigit():
        from utils.totp import verify_totp_code
        try:
            if verify_totp_code(ident, code, require_enabled=True):
                return "ok"
        except Exception:       # an unreadable secret is a wrong code, not a 500
            pass
    return "wrong"


def confirm(emp_id, account, password, channel):
    """The verdict on `password` for `account` (see _password_verdict). Any
    answer but 'ok' is logged as a refused bank change."""
    verdict = _password_verdict(account, password)
    if verdict != "ok":
        from extensions import log_security_event
        log_security_event("employee.bank_change_refused",
                           "Bank account change refused: the current password was not given or not correct",
                           level="WARNING", identifier=emp_id, channel=channel, reason=verdict,
                           signed_in_as=(account or (None, None))[1])
    return verdict


def _masked(account_number):
    if not account_number:
        return "removed"
    return "XXXX" + account_number[-4:] if len(account_number) > 4 else "XXXX"


def notify(emp_id, before, after, how):
    """Email the employee that their salary account changed. `how` says who
    and through what ("You, in the HRZEST app"). Best effort: no address or
    no mail setup is logged and skipped, and a failure never undoes the
    change."""
    from extensions import app_log
    try:
        to = (before.email or "").strip()
        if not to:
            app_log.info("Bank-change notice for %s not sent: no email address on file", emp_id)
            return
        from utils.email_utils import get_email_config, send_email_async
        cfg = get_email_config()
        if not cfg:
            app_log.warning("Bank-change notice for %s not sent: email is not configured", emp_id)
            return
        from utils.helpers import company_now
        when = company_now().strftime("%d %b %Y, %I:%M %p %Z").strip()
        send_email_async(to, "Your salary bank account was changed",
                         _notice_html(before.name, after, when, how), cfg)
    except Exception:
        app_log.warning("Bank-change notice for %s could not be queued", emp_id, exc_info=True)


def _notice_html(name, after, when, how):
    e = html.escape
    rows = (("Bank", after.get("bank_name") or "Not given"),
            ("Account", _masked(after.get("bank_account"))),
            ("When", when),
            ("Changed by", how))
    table = "".join(
        f'<tr><td style="padding:10px 14px;color:#555;font-weight:600;width:120px;">{e(label)}</td>'
        f'<td style="padding:10px 14px;">{e(str(value))}</td></tr>' for label, value in rows)
    return f"""
<div style="font-family:Segoe UI,sans-serif;max-width:540px;margin:auto;background:#f8fafc;border-radius:16px;overflow:hidden;border:1px solid #fecaca;">
  <div style="background:#991b1b;padding:24px 28px;color:white;">
    <div style="font-size:20px;font-weight:700;">Your salary bank account was changed</div>
    <div style="font-size:13px;opacity:0.8;margin-top:4px;">HRzest.com</div>
  </div>
  <div style="padding:28px;">
    <p style="color:#475569;font-size:14px;">Hello {e(name or "")},</p>
    <p style="color:#475569;font-size:14px;">The bank account your salary is paid into was changed. Your next salary goes to this account:</p>
    <table style="width:100%;border-collapse:collapse;font-size:14px;margin:16px 0;">{table}</table>
    <div style="background:#fee2e2;border-left:4px solid #dc2626;border-radius:8px;padding:16px 18px;margin:20px 0;">
      <p style="margin:0;font-size:13px;color:#991b1b;font-weight:700;">If this wasn't you, tell HR immediately.</p>
      <p style="margin:8px 0 0;font-size:13px;color:#7f1d1d;">Then change your password: someone may be signed in as you.</p>
    </div>
    <p style="font-size:12px;color:#94a3b8;margin-top:20px;">This is an automated security notification -- replies aren't monitored.</p>
  </div>
</div>"""
