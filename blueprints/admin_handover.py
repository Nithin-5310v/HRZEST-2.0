# -*- coding: utf-8 -*-
"""Organization -> Delete my admin account (owner's request, 2026-12-01).

A company always has an Administrator, so the Administrator can only
delete their admin account after choosing who takes over:

  GET  /profile/delete_account   the page: who can take over, what happens
  POST /profile/delete_account   hand over, then delete the account

The new Administrator is either an active employee with an email address
-- they get an Administrator login of their own (signing in with that
email) and an emailed link to set its password; their employee profile
becomes the Administrator's own profile (free, not a paid seat) -- or an
existing admin-panel login that isn't an employee (e.g. an HR login),
which is promoted and keeps its password.

The outgoing Administrator confirms with their password and by typing
DELETE. Their admin login, sign-in tokens and app notifications are
removed and their session ends at once. Their own employee profile, if
they had one, is kept as a regular employee (a paid seat from then on) or
deleted with its attendance, leave and salary records -- their choice.
The company's contact email on the platform moves to the new Administrator.
"""
import html as _html
import os
import secrets

from flask import flash, g, redirect, render_template, request, session

from blueprints.company_profile import admin_photo_path, company_profile_bp
from database import get_db_connection, get_master_db, transaction
from extensions import app_log, limiter, log_security_event
from utils.auth import check_password_hash, generate_password_hash, role_required
from utils.email_utils import get_email_config, send_email_smtp
from utils.helpers import company_url, decrypt_pii, get_company_settings, tpath
from utils.helpers.db import _audit
from utils.own_profile import OWNER_ROLE, linked_employee_id
from utils.session_risk import end_session_server_side

CONFIRM_WORD = "DELETE"


class HandoverRefused(Exception):
    """A reason, as "Type: reason", to show on the page."""


def _candidates(cursor, me):
    """Who can take over: [{value, label, name, email, kind, key}].
    Active employees with an email (not the outgoing Administrator's own
    profile), then active admin-panel logins with an email that aren't
    employees. A role-holder's own admin login is their employee ID, so they
    are listed once, as an employee."""
    own_id = linked_employee_id(cursor, me)
    out = []
    cursor.execute("SELECT employee_id, name, email, COALESCE(role,''), COALESCE(department,'') "
                   "FROM employees WHERE COALESCE(is_active,1)=1 ORDER BY name")
    for emp_id, name, email, role, dept in cursor.fetchall():
        email = (decrypt_pii(email) or "").strip()
        if emp_id == own_id or "@" not in email:
            continue
        detail = " - ".join(x for x in (role, dept) if x)
        out.append({"value": f"emp:{emp_id}", "kind": "emp", "key": emp_id, "name": name or emp_id, "email": email,
                    "label": f"{name} ({emp_id})" + (f" - {detail}" if detail else "")})
    cursor.execute("SELECT a.username, COALESCE(NULLIF(a.display_name,''), a.username), a.email, COALESCE(a.role,'') "
                   "FROM admin_users a WHERE a.username <> %s AND COALESCE(a.is_active,1)=1 "
                   "AND COALESCE(a.email,'') LIKE %s "
                   "AND NOT EXISTS (SELECT 1 FROM employees e WHERE e.employee_id = a.username) "
                   "ORDER BY 2", (me, "%@%"))
    for username, name, email, role in cursor.fetchall():
        what = "Administrator" if role == OWNER_ROLE else f"{role.upper() if len(role) <= 3 else role.title()} login"
        out.append({"value": f"admin:{username}", "kind": "admin", "key": username, "name": name, "email": email,
                    "label": f"{name} - {what} ({email})"})
    return out


def _new_admin_username(cursor, email, emp_id):
    """A free username for a new Administrator login: their email (sign-up
    Administrators sign in with theirs), else admin-<employee id>."""
    options = [email.lower()] if len(email) <= 50 else []
    options += [f"admin-{emp_id.lower()}"[:50], f"admin-{secrets.token_hex(4)}"]
    for name in options:
        cursor.execute("SELECT 1 FROM admin_users WHERE LOWER(username)=%s", (name.lower(),))
        if not cursor.fetchone():
            return name
    raise HandoverRefused("Couldn't create the login: please try again.")


def _delete_employee_records(cursor, emp_id):
    """The outgoing Administrator's own employee profile, removed the way
    Employees -> Delete removes one (blueprints/employees/manage.py)."""
    cursor.execute("SELECT face_image, qr_code FROM employees WHERE employee_id=%s", (emp_id,))
    files = [p for p in (cursor.fetchone() or ()) if p]
    for table in ("attendance", "salary_config", "leave_requests", "resignation_requests"):
        cursor.execute(f"DELETE FROM {table} WHERE employee_id=%s", (emp_id,))  # nosec B608 -- fixed table names
    cursor.execute("DELETE FROM employees WHERE employee_id=%s", (emp_id,))
    return files


def _handover(cursor, me, choice, profile_action):
    """Make the chosen person Administrator and delete `me`'s admin login,
    in the caller's transaction. -> (successor dict, new username, reset
    token or None, own profile id or None, files to remove)."""
    successor = next((c for c in _candidates(cursor, me) if c["value"] == choice), None)
    if not successor:
        raise HandoverRefused("Choose the new Administrator: pick someone from the list. Only active employees "
                              "and logins with an email address can take over.")
    token = None
    if successor["kind"] == "admin":
        new_username = successor["key"]
        cursor.execute("UPDATE admin_users SET role=%s, is_active=1 WHERE username=%s", (OWNER_ROLE, new_username))
    else:
        from blueprints.auth import _new_reset_token
        new_username = _new_admin_username(cursor, successor["email"], successor["key"])
        token, token_hash, expiry = _new_reset_token()
        cursor.execute(
            "INSERT INTO admin_users (username, password, role, email, is_active, display_name, linked_employee_id, "
            "reset_token, reset_token_expiry) VALUES (%s,%s,%s,%s,1,%s,%s,%s,%s)",
            (new_username, generate_password_hash(secrets.token_urlsafe(32)), OWNER_ROLE, successor["email"],
             successor["name"][:100], successor["key"], token_hash, expiry))
    own_id = linked_employee_id(cursor, me)
    files = []
    if own_id and profile_action == "delete":
        files = _delete_employee_records(cursor, own_id)
    cursor.execute("DELETE FROM admin_users WHERE username=%s", (me,))
    cursor.execute("DELETE FROM api_tokens WHERE identity=%s", (me,))
    cursor.execute("DELETE FROM mobile_bridge_tokens WHERE admin_username=%s", (me,))
    cursor.execute("DELETE FROM push_tokens WHERE owner_type='admin' AND owner_id=%s", (me,))
    cursor.execute("UPDATE employees SET assigned_hr_username=NULL WHERE assigned_hr_username=%s", (me,))
    return successor, new_username, token, own_id, files


def _move_platform_contact(email):
    """The platform's record of who to contact for this company."""
    try:
        conn = get_master_db()
        cur = conn.cursor(buffered=True)
        cur.execute("UPDATE tenants SET admin_email=%s WHERE db_name=%s", (email, g.tenant_db))
        conn.commit()
        cur.close()
        conn.close()
    except Exception:
        app_log.warning("admin handover: couldn't update the tenant's admin_email", exc_info=True)


def _email_html(title, lines, button_url=None, button_text=None):
    body = "".join(f'<p style="font-size:15px;color:#1e293b;margin:0 0 14px;">{line}</p>' for line in lines)
    button = (f'<a href="{button_url}" style="display:block;text-align:center;padding:14px 28px;background:#1e3a8a;'
              f'color:white;border-radius:10px;text-decoration:none;font-size:15px;font-weight:700;margin:6px 0 18px;">'
              f'{button_text}</a><p style="font-size:12px;color:#94a3b8;">Or copy this link: {button_url}</p>'
              if button_url else "")
    return (f'<div style="font-family:Segoe UI,sans-serif;max-width:520px;margin:auto;background:#f8fafc;'
            f'border-radius:16px;overflow:hidden;border:1px solid #dbeafe;"><div style="background:#1e3a8a;'
            f'padding:24px 28px;color:white;"><div style="font-size:20px;font-weight:700;">{title}</div>'
            f'<div style="font-size:13px;opacity:0.75;margin-top:4px;">HRzest.com</div></div>'
            f'<div style="padding:28px;">{body}{button}</div></div>')


def _notify(cfg, company, successor, token, old_email, old_name):
    """Tell the new Administrator (with the link to set their password when
    they're new) and the outgoing one. -> True if the new one was told."""
    from blueprints.auth import RESET_TOKEN_VALID_HOURS
    company_h, old_h = _html.escape(company or "your company"), _html.escape(old_name)
    if token:
        link = company_url("/admin_reset_password/" + token)
        html = _email_html("You're now the Administrator", [
            f"{old_h} has made you the Administrator of <b>{company_h}</b> on HRZEST.",
            f"Set your Administrator password with the button below, then sign in with "
            f"<b>{_html.escape(successor['email'])}</b> and that password.",
            f"The link works for {RESET_TOKEN_VALID_HOURS} hours. After that, use Forgot password on the sign-in "
            "page.",
        ], link, "Set my Administrator password")
    else:
        html = _email_html("You're now the Administrator", [
            f"{old_h} has made you the Administrator of <b>{company_h}</b> on HRZEST.",
            "Sign in as usual: your login now has full Administrator access.",
        ], company_url("/login"), "Sign in")
    told = False
    try:
        send_email_smtp(successor["email"], f"You're now the Administrator of {company or 'your company'} -- HRzest",
                        html, cfg)
        told = True
    except Exception:
        app_log.warning("admin handover: couldn't email the new Administrator", exc_info=True)
    if old_email and "@" in old_email:
        try:
            send_email_smtp(old_email, "Your Administrator account was deleted -- HRzest", _email_html(
                "Administrator account deleted", [
                    f"Your Administrator account for <b>{company_h}</b> was deleted, and "
                    f"{_html.escape(successor['name'])} is now the Administrator.",
                    "If you didn't do this, contact the new Administrator or HRZEST support at once.",
                ]), cfg)
        except Exception:
            app_log.warning("admin handover: couldn't email the outgoing Administrator", exc_info=True)
    return told


def _page(cursor, me, error=None, status=200):
    own_id = linked_employee_id(cursor, me)
    return render_template("admin_delete_account.html", active_nav="profile",
                           candidates=_candidates(cursor, me), own_id=own_id, error=error,
                           confirm_word=CONFIRM_WORD, form=request.form), status


@company_profile_bp.route("/profile/delete_account", methods=["GET", "POST"])
@role_required(OWNER_ROLE)
@limiter.limit("10 per minute", methods=["POST"])
def admin_delete_account():
    me = session.get("admin_username")
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        if request.method == "GET":
            return _page(cursor, me)
        cursor.execute("SELECT password, email, COALESCE(NULLIF(display_name,''), username) FROM admin_users "
                       "WHERE username=%s", (me,))
        row = cursor.fetchone()
        if not row:
            return _page(cursor, me, "Account not found: sign in again and retry.", 400)
        pw_hash, old_email, old_name = row
        choice = request.form.get("successor", "")
        profile_action = "delete" if request.form.get("own_profile") == "delete" else "keep"
        if not choice:
            return _page(cursor, me, "Choose the new Administrator: your admin account can only be deleted "
                                     "after someone takes over.", 400)
        if (request.form.get("confirm") or "").strip().upper() != CONFIRM_WORD:
            return _page(cursor, me, f"Not confirmed: type {CONFIRM_WORD} in the box to confirm.", 400)
        if not pw_hash or not check_password_hash(pw_hash, request.form.get("password") or ""):
            log_security_event("auth.admin_handover_denied", "Wrong password on Delete my admin account",
                               level="WARNING", identifier=me)
            return _page(cursor, me, "Wrong password: enter your current password to confirm.", 400)
        cfg = get_email_config()
        if choice.startswith("emp:") and not cfg:
            return _page(cursor, me, "Email isn't set up: the new Administrator sets their password from an "
                                     "emailed link. Set up email in Settings first, or choose someone who "
                                     "already has an admin login.", 400)
        try:
            with transaction(db):
                successor, new_username, token, own_id, files = _handover(cursor, me, choice, profile_action)
        except HandoverRefused as exc:
            return _page(cursor, me, str(exc), 400)
        except Exception:
            app_log.error("admin handover failed", exc_info=True)
            return _page(cursor, me, "Handover failed: nothing was changed. Please try again.", 500)
    finally:
        cursor.close()
        db.close()

    try:
        files.append(admin_photo_path(me))
    except Exception:
        app_log.warning("admin handover: no photo path", exc_info=True)
    for path in files:
        try:
            if path and os.path.exists(path):
                os.remove(path)
        except OSError:
            app_log.warning("admin handover: couldn't remove a file", exc_info=True)
    _move_platform_contact(successor["email"])
    company = (get_company_settings() or {}).get("company_name", "")
    told = _notify(cfg, company, successor, token, old_email, old_name) if cfg else False
    _audit("admin_handover", "admin_users", new_username,
           f"{me} made {successor['label']} the Administrator and deleted their own admin account"
           + (f"; own employee profile {own_id} {'deleted' if profile_action == 'delete' else 'kept'}"
              if own_id else ""))
    log_security_event("auth.admin_handover", "Administrator handed over and admin account deleted",
                       level="WARNING", identifier=me, new_admin=new_username)
    end_session_server_side(session, me, reason="account_deleted")
    if told:
        flash(f"Your admin account was deleted. {successor['name']} is now the Administrator; we've emailed them "
              f"at {successor['email']}.", "success")
    else:
        flash(f"Your admin account was deleted. {successor['name']} is now the Administrator. We couldn't email "
              f"them: ask them to use Forgot password on the sign-in page with {successor['email']}.", "warning")
    return redirect(tpath("/login"))
