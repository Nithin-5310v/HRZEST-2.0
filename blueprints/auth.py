# -*- coding: utf-8 -*-
"""Auth blueprint -- login, logout, password reset, WebAuthn."""
import os
import re
import time
import base64
import secrets
import hashlib
import datetime
import html as _html
from flask import (
    Blueprint, request, session, redirect, jsonify, render_template, g, flash,
)

from extensions import app, limiter, app_log, log_security_event
from database import get_db_connection
from utils.auth import (
    generate_password_hash, check_password_hash, password_needs_rehash,
    _check_login_lockout, _record_login_failure, _clear_login_failures,
    admin_required, role_required, employee_required, any_user_required, employee_api_required,
    _get_failed_count, verify_turnstile, turnstile_enabled,
    CAPTCHA_AFTER_ATTEMPTS, _TURNSTILE_SITE_KEY, HR_ROLE, MANAGER_ROLE,
    api_required, validate_new_password, check_new_password, own_company_name,
    verify_and_update_password, _mask_identifier,
    dummy_password_check, record_password_change, stamp_password_version,
    session_or_bearer_required, employment_ended_on, access_ended_message,
    _count_failure, _forget_failures, _lock_ends, _lockout_key,
)
from utils.login_otp import (
    issue_challenge, verify_challenge, discard_challenge, challenge_owner, resend_wait, json_requested,
    MAX_RESENDS, RESEND_AFTER_SEC,
)
from utils.helpers import (
    tpath, get_company_settings, _audit, _db, company_url, _safe_redirect, contact_lookup_keys,
    self_service_emp_id, self_service_return_path, company_now,
)
from utils.email_utils import get_email_config, send_email_async, notify_if_new_login_ip
from utils.session_risk import end_session_server_side, ensure_session_id
from utils.totp import TOTP_LOCKED_MSG, mark_totp_enabled, send_mfa_login_email, totp_locked, verify_totp_code
from utils import face_utils as _face_utils
from utils.face_utils import verify_uploaded_face
from utils.data_cache import data_cache
from utils.webauthn_utils import (
    webauthn, _webauthn_available, _wa_rp_id, _wa_check_rp_id, _wa_origins,
    _wa_b64url_encode, _wa_b64url_decode, _wa_verify_and_store_registration,
    _mobile_biometric_issue_nonce, _mobile_biometric_attest,
)

UPLOAD_FOLDER = app.config["UPLOAD_FOLDER"]

# How long a successful kiosk identity check (face match + emailed code, see
# api_kiosk_enroll_code_verify) stays valid as proof of identity before it
# must be redone. Mirrors the window pattern used for
# wa_fp_verified_at/soc_2fa_verified_at elsewhere --
# short enough that a stolen session cookie right after enrollment can't
# reuse a stale face-match to enroll a second, different employee_id.
KIOSK_FACE_VERIFY_WINDOW_SEC = 5 * 60
# The face match has no liveness check: a printed or on-screen photo of a
# colleague passed it, and the passkey it let someone enrol then checked in
# as that colleague indefinitely (security review 2026-12-15). A match now
# only gets a one-time code emailed to the employee's address on file; the
# right code, typed in the same kiosk session, is what authorises
# enrolment. Codes are kept like the sign-in codes (utils/login_otp.py:
# hashed server-side, single use, 5 tries); only the opaque challenge id
# rides in the session cookie. Wrong codes also count, per employee, in the
# sign-in lockout table under this attempt_type (as utils/totp.py does):
# after 4, no new code for 15 minutes, so asking for code after code can't
# turn 5 tries each into unlimited guesses.
KIOSK_ENROLL_CODE_KIND = "kiosk_enroll"
KIOSK_ENROLL_CODE_TTL_SEC = 10 * 60
if _webauthn_available:
    from utils.webauthn_utils import (
        AuthenticatorSelectionCriteria, AuthenticatorAttachment,
        UserVerificationRequirement, ResidentKeyRequirement,
        PublicKeyCredentialDescriptor, AuthenticatorTransport,
        COSEAlgorithmIdentifier, AttestationConveyancePreference,
    )

auth_bp = Blueprint("auth", __name__)

# Detection only -- never a security control. Every query in this codebase
# is already parameterized (verified separately), so a payload matching
# this can't actually inject anything; it just tells us someone is
# probing rather than mistyping a username. Deliberately narrow (classic
_INJECTION_PATTERN_RE = re.compile(
    r"('|--|;|\bunion\b|\bor\b\s+['\"0-9]|<script\b)", re.IGNORECASE
)

_MFA_OTP_TTL_SEC = 300


def _login_asks_for_company():
    """LOGIN_ASKS_FOR_COMPANY: this server hosts many companies, so a bare
    /login never signs in to the default database."""
    return os.environ.get("LOGIN_ASKS_FOR_COMPANY", "").strip().lower() in ("1", "true", "yes")


def _login_needs_company():
    """True when /login has no company to sign in to: LOGIN_ASKS_FOR_COMPANY
    is on (a multi-company server) and neither the URL (/<company>/login)
    nor this session names one. Off, a bare /login keeps signing in to the
    default single-company database, as local dev and the tests use it.
    Either way a bare /login finds the company from the credentials
    (_bare_login_company); the company step is only for ?company= links
    and for an account that exists in more than one company."""
    if not _login_asks_for_company():
        return False
    return not (request.environ.get("hrz.tenant_slug") or session.get("tenant_slug"))


def _find_company_slug(typed):
    """The active company a person typed on /login's company step: its URL
    (acme-corp, hrzest.com/acme-corp/login, https://...) or its name
    (Acme Corp). None if nothing matches."""
    typed = (typed or "").strip()[:200]
    if not typed:
        return None
    parts = [p for p in re.sub(r"^[a-z]+://", "", typed, flags=re.I).split("/") if p]
    if parts and ("." in parts[0] or ":" in parts[0]):
        parts = parts[1:]  # the host part of a pasted address
    candidates = [re.sub(r"[^a-z0-9]+", "-", typed.lower()).strip("-")]
    if parts:
        candidates.insert(0, parts[0].lower())
    from database import get_master_db
    conn = get_master_db()
    cur = conn.cursor(buffered=True)
    try:
        cur.execute(
            "SELECT subdomain FROM tenants WHERE status='active' "
            "AND (subdomain = ANY(%s) OR LOWER(company_name) = LOWER(%s)) "
            "ORDER BY subdomain = %s DESC LIMIT 1",
            (candidates, typed, candidates[0])
        )
        row = cur.fetchone()
    finally:
        cur.close()
        conn.close()
    return row[0] if row else None


def _email_sign_in_names(cursor, email):
    """The sign-in names (admin/HR/manager usernames first, then employee
    IDs) of every account in this schema that has this email. Admins match on
    admin_users.email or on a username that is the email (sign-up admins);
    employees on the encrypted email's blind index."""
    email = (email or "").strip().lower()
    if "@" not in email:
        return []
    cursor.execute("SELECT username FROM admin_users WHERE LOWER(email)=%s OR username=%s ORDER BY username",
                   (email, email))
    names = [r[0] for r in cursor.fetchall()]
    cursor.execute("SELECT employee_id FROM employees WHERE email_bidx = ANY(%s) ORDER BY employee_id",
                   (contact_lookup_keys("email", email),))
    names += [r[0] for r in cursor.fetchall() if r[0] not in names]
    return names


def _sign_in_name(cursor, identifier, password):
    """The account name /login and the app's /api/signin go on with.

    People sign in with their email. An email is matched to its account --
    the one whose password it is, else the first, so lockout and failure
    records still count against a real account. An employee ID or username
    still works as typed (a quiet fallback, e.g. for an employee with no
    email on file), and so does an email no account has on file, since a
    sign-up admin's username is their email. An employee ID is matched
    ignoring case (_stored_employee_id)."""
    if "@" not in identifier:
        cursor.execute("SELECT 1 FROM admin_users WHERE username=%s", (identifier,))
        if cursor.fetchone():
            return identifier
        return _stored_employee_id(cursor, identifier) or identifier
    names = _email_sign_in_names(cursor, identifier)
    for name in names:
        if _accounts_matching_name(cursor, name, password)[1]:
            return name
    return names[0] if names else identifier


def _accounts_matching(cursor, identifier, password):
    """(exists, matches) for one schema: whether an account signs in with
    this email (or employee ID / username), and whether the password is its
    password. The same names /login itself accepts."""
    names = _email_sign_in_names(cursor, identifier) if "@" in identifier else []
    if not names:
        return _accounts_matching_name(cursor, identifier, password)
    results = [_accounts_matching_name(cursor, name, password) for name in names]
    return any(r[0] for r in results), any(r[1] for r in results)


def _accounts_matching_name(cursor, identifier, password):
    """_accounts_matching for one sign-in name: an admin/HR/manager username
    or the lowercased email sign-up admins use, or an employee ID."""
    names = [identifier] + ([identifier.lower()] if identifier != identifier.lower() else [])
    cursor.execute("SELECT password FROM admin_users WHERE username = ANY(%s)", (names,))
    hashes = [r[0] for r in cursor.fetchall()]
    emp_id = _stored_employee_id(cursor, identifier)
    if emp_id:
        cursor.execute("SELECT password FROM employees WHERE employee_id=%s", (emp_id,))
        hashes += [r[0] for r in cursor.fetchall()]
    return bool(hashes), any(h and check_password_hash(h, password) for h in hashes)


def _stored_employee_id(cursor, typed):
    """The employee ID as it is stored for one typed at sign-in, or None.

    IDs are saved exactly as the admin typed them (EMP001, Emp001, mz-01)
    and people type them in any case. The exact ID wins; otherwise the one
    ID that matches ignoring case. Two IDs that differ only in case (rare)
    then need the exact spelling. The landing page's company search used to
    look only for the UPPERCASE form, so an ID with a lowercase letter could
    only sign in on its company's own /<company>/login."""
    typed = (typed or "").strip()
    if not typed:
        return None
    cursor.execute("SELECT employee_id FROM employees WHERE employee_id=%s", (typed,))
    if cursor.fetchone():
        return typed
    cursor.execute("SELECT employee_id FROM employees WHERE UPPER(employee_id)=UPPER(%s) LIMIT 2", (typed,))
    rows = cursor.fetchall()
    return rows[0][0] if len(rows) == 1 else None


def _company_for_credentials(identifier, password):
    """For a /login with no company in its URL (the landing page's Sign in):
    which active company these credentials belong to.

    -> (slug, db_name) for exactly one company whose account has this
       password -- or, when none does, the one company that has this sign-in
       name at all, so its own lockout and failed-attempt records still run;
    -> "many" when the password matches in more than one company;
    -> None otherwise (no such account anywhere)."""
    from database import get_master_db, get_tenant_db
    conn = get_master_db()
    cur = conn.cursor(buffered=True)
    try:
        cur.execute("SELECT subdomain, db_name FROM tenants WHERE status='active' AND schema_missing_tables IS NULL")
        companies = cur.fetchall()
    finally:
        cur.close()
        conn.close()
    exists, matches = [], []
    for slug, db_name in companies:
        try:
            tconn = get_tenant_db(db_name)
            tcur = tconn.cursor(buffered=True)
            try:
                found, ok = _accounts_matching(tcur, identifier, password)
            finally:
                tcur.close()
                tconn.close()
        except Exception:
            app_log.warning("login: account lookup failed in '%s'", db_name, exc_info=True)
            continue
        if found:
            exists.append((slug, db_name))
        if ok:
            matches.append((slug, db_name))
    if len(matches) > 1:
        return "many"
    if matches:
        return matches[0]
    return exists[0] if len(exists) == 1 else None


def _sign_in_under_company(slug, db_name, bind_session=True):
    """Runs the rest of this request -- and, for the website, binds the
    session -- as this company, as if the person had opened /<slug>/login.
    The app's /api/signin passes bind_session=False: it's token-based."""
    from database import get_master_db
    from flask import g as _g
    conn = get_master_db()
    cur = conn.cursor(buffered=True)
    try:
        cur.execute("SELECT billing_state FROM tenants WHERE db_name=%s", (db_name,))
        row = cur.fetchone()
    finally:
        cur.close()
        conn.close()
    _g.tenant_db = db_name
    _g.tenant_slug = slug
    _g.billing_locked = bool(row) and row[0] == "locked"
    if not bind_session:
        return
    session["tenant_db"] = db_name
    session["tenant_slug"] = slug
    session["_tenant_status_checked_at"] = time.time()
    session["_billing_locked"] = _g.billing_locked


def _bare_login_company(identifier, password, bind_session=True):
    """/login with no company in its URL: switches this request to the
    company these credentials belong to. Returns "many" when they fit more
    than one company (the person then names theirs), else None.

    Without LOGIN_ASKS_FOR_COMPANY (local dev, the tests) an account in the
    default database still signs in there, as before; with it (a multi-
    company server) only the companies are searched."""
    if request.environ.get("hrz.tenant_slug") or not identifier or not password:
        return None
    if not _login_asks_for_company():
        try:
            with _db() as (cursor, _conn):
                if _accounts_matching(cursor, identifier, password)[1]:
                    return None
        except Exception:
            app_log.warning("login: default-database account check failed", exc_info=True)
    found = _company_for_credentials(identifier, password)
    if found == "many":
        return "many"
    if found:
        _sign_in_under_company(*found, bind_session=bind_session)
    return None


@auth_bp.route("/api/company/resolve", methods=["GET"])
@limiter.limit("30 per minute")
def api_company_resolve():
    """The app's sign-in screen: which company did the person type -- its URL
    (acme-corp, hrzest.com/acme-corp/login, https://...) or its name? The same
    lookup as /login's company step (_find_company_slug), so the app can tell
    "no such company" apart from a wrong password: an unknown /<slug>/ prefix
    never reaches a login route at all. Public like every company's own
    /<slug>/login page, and rate-limited."""
    slug = _find_company_slug(request.args.get("q", ""))
    if not slug:
        return jsonify({"ok": False, "msg": "We couldn't find that company. Check the company URL in your welcome email."}), 404
    return jsonify({"ok": True, "slug": slug})


def _kyc_verification_blocks_login():
    """True if this tenant's company-KYC review (blueprints/org.py's
    automated/manual document-verification pipeline) REJECTED its
    documents. Blocks ADMIN login entirely for the whole tenant, regardless
    of which admin_users account is used or whether MFA is configured --
    it's the company that failed review, not any one account, so gating a
    single login path would leave others (e.g. an auto-provisioned HR
    account) able to slip through. Never applies to employee logins
    (blueprints/auth.py's employee branch never calls this).

    Documents not yet uploaded ('pending_documents') or awaiting review
    ('pending_review') do NOT block: a new company's admin lands in the
    dashboard straight after registering and uploads the documents from
    its registration checklist (app.py's inject_registration_checklist).
    Login used to stay blocked until approval, when documents were part of
    signup itself.

    No tenant_applications row at all -- a legacy pre-KYC tenant, or one
    created via Platform Admin's own always-free direct-create tool,
    which never collects KYC documents -- is NOT blocked, same
    "nothing to show/block" reasoning app.py's
    inject_company_verification_status() context processor already uses
    for its advisory banner (this function's query is the same join
    shape). Fails OPEN on any DB error: a transient master-schema blip
    must not lock every already-verified tenant's admin out of the whole
    platform, same posture inject_company_verification_status() already
    takes for the same reason."""
    try:
        from database import get_master_db
        db = get_master_db()
        cur = db.cursor(buffered=True)
        cur.execute(
            "SELECT ta.doc_review_status FROM tenant_applications ta JOIN tenants t ON ta.tenant_id=t.id "
            "WHERE t.db_name=%s ORDER BY ta.id DESC LIMIT 1",
            (g.tenant_db,)
        )
        row = cur.fetchone()
        cur.close()
        db.close()
        return bool(row) and row[0] == "rejected"
    except Exception as exc:
        app_log.warning("_kyc_verification_blocks_login: check failed, failing open: %s", exc)
        return False


_KYC_REJECTED_LOGIN_MSG = (
    "Your company's documents were not approved. Check the email we sent for the reason and a "
    "link to upload corrected documents, or contact support."
)


def _mfa_role_label(role):
    """How the login-code email names an admin-side account's role."""
    return "Executive Administrator" if role == "admin" else (role or "admin").title()


def _start_login_mfa(co, login_template, kind, identifier, email, role_label):
    """Common second step once a password has already checked out (called
    from admin_login()'s admin/employee branches): email a one-time code
    instead of completing the session immediately, and redirect to
    /mfa_verify to finish."""
    if not email:
        log_security_event(
            "auth.mfa_email_missing", "Account has no email on file for login MFA delivery",
            level="ERROR", identifier=identifier,
        )
        _record_login_failure(identifier)
        return render_template(login_template, co=co, error="Invalid credentials. Check your email or employee ID and password.")

    # Only the opaque challenge id goes into the (client-readable) session
    # cookie -- the code itself is kept server-side as an HMAC.
    with _db() as (cursor, conn):
        challenge_id, otp_code = issue_challenge(cursor, kind, identifier, _MFA_OTP_TTL_SEC)
        conn.commit()
    send_mfa_login_email(email, identifier, role_label, "", otp_code)
    session.clear()
    session["mfa_pending"] = True
    session["mfa_user"] = identifier  # display only -- never trusted for auth
    session["mfa_challenge_id"] = challenge_id
    session["mfa_issued_at"] = time.time()
    return redirect(tpath("/mfa_verify"))


def _ensure_role_admin_account(employee_id, email, role_key):
    """Upsert the admin_users row that backs an employee who holds a custom
    admin-side role defined in Settings -> Roles & Access, keeping its role
    column in sync with the employee's currently-assigned role (so changing an
    employee's role in the Employees screen takes effect on their next login).
    The password is random and never shown to or typed by the employee:
    admin_login() checks admin_users by username first, so an unguessable,
    never-typed password keeps a coincidental identifier collision from
    authenticating the wrong account; the employee keeps signing in with
    their own employee password and only reaches this account through
    _finish_employee_login()."""
    with _db() as (cursor, db):
        cursor.execute("SELECT role FROM admin_users WHERE username=%s", (employee_id,))
        row = cursor.fetchone()
        if row is None:
            cursor.execute(
                "INSERT INTO admin_users (username, password, role, email, is_active) VALUES (%s,%s,%s,%s,1)",
                (employee_id, generate_password_hash(secrets.token_urlsafe(32)), role_key, email),
            )
        elif row[0] != role_key:
            cursor.execute("UPDATE admin_users SET role=%s WHERE username=%s", (role_key, employee_id))
        db.commit()
    log_security_event(
        "auth.role_admin_provisioned",
        f"admin_users account for employee '{employee_id}' set to custom role '{role_key}'",
        level="INFO", identifier=employee_id,
    )


def _get_employee_access_role(employee_id):
    """The RBAC access role assigned to this employee (a role_key from the roles
    table), or '' -- read separately from their free-text job title
    (employees.role). Login routing uses this, not the job title."""
    with _db() as (cursor, _conn):
        cursor.execute("SELECT COALESCE(access_role,'') FROM employees WHERE employee_id=%s", (employee_id,))
        row = cursor.fetchone()
        return row[0] if row else ""


def _finish_employee_login(employee_id, name, role, force_pin_change, email):
    """Completes an employee login -- called from both the direct
    password-verified branch below and mfa_verify()'s employee branch, so
    the two paths (MANDATORY_LOGIN_MFA off vs. on) can't drift apart.

    A pending forced PIN change always wins, regardless of role -- an
    employee who hasn't changed their initial PIN yet must not be able to
    skip straight into a role dashboard; they get the normal employee
    session and /force_change_pin exactly as before this existed, and the
    role check only applies on a later login once that's done.

    An employee past the last working day of an accepted resignation gets
    no session at all -- checked here too, not just at the password step,
    because a code emailed before that day can be entered after it.

    Otherwise: an employee assigned an admin-side role in Settings -> Roles
    & Access lands on that role's dashboard; everyone else gets the normal
    employee session and /employee_portal.
    """
    ended_on = employment_ended_on(employee_id)
    if ended_on:
        session.clear()
        return render_template("admin_login.html", co=get_company_settings(), error=access_ended_message(ended_on))

    if force_pin_change:
        session.clear()
        session["employee_id"] = employee_id
        session["employee_name"] = name
        session["employee_role"] = role or ""
        session["_session_created"] = time.time()
        session["_fpc"] = True
        session.permanent = True
        ensure_session_id(session)
        stamp_password_version("employees", employee_id)
        if email:
            notify_if_new_login_ip(employee_id, "employee", request.remote_addr, name, email)
        return redirect(tpath("/force_change_pin"))

    # A role defined in Settings -> Roles & Access, assigned to this employee,
    # on an admin-side base type (admin/hr/manager) routes them to the admin
    # dashboard carrying their exact role -- the sidebar and route guards then
    # expose only the modules that role was granted (utils.helpers.rbac). This
    # is the ONLY way an employee gets a role dashboard: a job title, even
    # "HR" or "Manager", is just a label, and no assigned role (or the
    # 'employee' base type) falls through to the normal employee portal below.
    from utils.helpers.rbac import defined_role_base_type
    _access_role = _get_employee_access_role(employee_id)
    _role_base = defined_role_base_type(_access_role)
    if _role_base in ("admin", "hr", "manager", "custom"):
        _ensure_role_admin_account(employee_id, email, _access_role)
        if app.config["MANDATORY_LOGIN_MFA"]:
            mark_totp_enabled(employee_id)
        session.clear()
        session["admin_logged_in"] = True
        session["admin_username"] = employee_id
        session["admin_role"] = _access_role
        session["admin_base_type"] = _role_base
        session["_session_created"] = time.time()
        session.permanent = True
        ensure_session_id(session)
        stamp_password_version("employees", employee_id)
        log_security_event(
            "auth.admin_login_success",
            f"Employee '{employee_id}' logged in and routed to the admin dashboard for "
            f"role '{_access_role}' (base={_role_base})",
            level="INFO", identifier=employee_id,
        )
        if email:
            notify_if_new_login_ip(employee_id, "admin", request.remote_addr, employee_id, email)
        return redirect(tpath("/admin"))

    session.clear()
    session["employee_id"] = employee_id
    session["employee_name"] = name
    session["employee_role"] = role or ""
    session["_session_created"] = time.time()
    # No session["_fpc"] here -- session.clear() above already leaves it
    # absent, matching employee_required()'s `session.get("_fpc")` check
    # (falsy either way) and force_change_pin()'s original
    # session.pop("_fpc", None) semantics precisely, not just a falsy value.
    session.permanent = True
    ensure_session_id(session)
    stamp_password_version("employees", employee_id)
    if email:
        notify_if_new_login_ip(employee_id, "employee", request.remote_addr, name, email)
    return redirect(tpath("/employee_portal"))


@auth_bp.route("/switch_to_my_employee_portal", methods=["POST"])
@admin_required
def switch_to_my_employee_portal():
    """Lets an HR-role admin session (templates/admin_base.html's "My
    Profile" button) hop over to the normal employee self-service portal
    for that SAME person's own employee record -- the same
    profile/leave/payslip/attendance view a regular employee sees.

    This is a view-mode toggle for one already-authenticated identity,
    not a second login or a way to view anyone else's portal, so it swaps
    the session in place (no session.clear(), no re-auth) rather than
    routing back through the real login flow. session["admin_username"]
    is stashed under _hr_return_username so switch_back_to_hr_panel()
    below can restore the HR session later without asking for credentials
    or MFA again -- nothing more privileged than what this request
    already held is being granted back.

    404s harmlessly back to /employees if this HR account isn't actually
    backed by an employees row (e.g. a standalone admin_users role='hr'
    account created via /hr_accounts, not an employee auto-routed here) --
    see the hr_has_own_employee context var that hides the button for
    that case in the first place."""
    from utils.own_profile import OWNER_ROLE, session_linked_employee_id
    admin_username = session.get("admin_username")
    employee_id = admin_username
    if session.get("admin_role") == OWNER_ROLE:
        # The company admin isn't an employee by login: their own record is
        # the profile linked to it (utils/own_profile.py), made on the
        # Organization page's "My employee profile" card.
        employee_id = session_linked_employee_id()
        if not employee_id:
            flash("Create your employee profile first; then this button takes you to your employee dashboard.",
                  "info")
            return redirect(tpath("/profile") + "#my-employee-profile")
    with _db() as (cursor, _conn):
        cursor.execute("SELECT name, role FROM employees WHERE employee_id=%s", (employee_id,))
        row = cursor.fetchone()
    if not row:
        flash("No personal employee profile is linked to this account.", "error")
        return redirect(tpath("/admin"))
    # Remember the exact admin login, role + base type so switch_back restores
    # THIS one (e.g. "senior_manager"), not a generic HR session -- and which
    # employee record it opened, which switch_back checks it's still on.
    session["_hr_return_username"] = admin_username
    session["_hr_return_employee_id"] = employee_id
    session["_hr_return_role"] = session.get("admin_role")
    session["_hr_return_base_type"] = session.get("admin_base_type")
    session.pop("admin_logged_in", None)
    session.pop("admin_role", None)
    session.pop("admin_base_type", None)
    session.pop("admin_username", None)
    session["employee_id"] = employee_id
    session["employee_name"] = row[0]
    session["employee_role"] = row[1] or ""
    session.permanent = True
    log_security_event(
        "auth.hr_switched_to_own_portal",
        f"Account '{admin_username}' switched to its own employee portal ({employee_id})",
        level="INFO", identifier=admin_username,
    )
    return redirect(tpath("/employee_portal"))


@auth_bp.route("/switch_back_to_hr_panel", methods=["POST"])
@employee_required
def switch_back_to_hr_panel():
    """Reverses switch_to_my_employee_portal() -- templates/
    _employee_sidebar.html's "Back to HR Dashboard" button, shown only
    when _hr_return_username is present in session (i.e. this employee
    session was reached via the switch above, not a normal employee
    login). Restores the HR admin session for the same identity without
    re-authenticating."""
    return_username = session.pop("_hr_return_username", None)
    # Sessions switched before _hr_return_employee_id existed opened the
    # record whose ID is the login's own username.
    return_employee_id = session.pop("_hr_return_employee_id", None) or return_username
    return_role = session.pop("_hr_return_role", None) or HR_ROLE
    return_base_type = session.pop("_hr_return_base_type", None)
    if not return_username or return_employee_id != session.get("employee_id"):
        return redirect(tpath("/employee_portal"))
    session.pop("employee_id", None)
    session.pop("employee_name", None)
    session.pop("employee_role", None)
    session["admin_logged_in"] = True
    session["admin_username"] = return_username
    # Restore the exact role (and its base type) the admin held before the
    # switch, so a custom role-holder returns to their own filtered dashboard.
    session["admin_role"] = return_role
    if return_base_type:
        session["admin_base_type"] = return_base_type
    session.permanent = True
    log_security_event(
        "auth.hr_switched_back_to_panel",
        f"Account '{return_username}' switched back to the admin panel (role={return_role})",
        level="INFO", identifier=return_username,
    )
    return redirect(tpath("/admin"))


def begin_admin_session(username, role):
    """Starts a fresh logged-in admin session for admin_users `username` in
    the current company (g.tenant_db) -- shared by the password login, the
    emailed-code login (mfa_verify) and a new company's admin landing in
    its dashboard right after registering (org._log_in_new_company_admin).
    Clears the session first, so a pre-login session can't be fixed onto
    the logged-in one."""
    from utils.helpers.rbac import defined_role_base_type
    session.clear()
    session["admin_logged_in"] = True
    session["admin_username"] = username
    session["admin_role"] = role
    # Record the role's base type (admin/hr/manager/employee) so the sidebar,
    # role_required() base-type matching and "My Profile" work the same whether
    # a role-holder logs in through this admin_users path or the employee path
    # (_finish_employee_login). A defined role maps to its base type; the owner
    # 'admin' maps to 'admin'. Unknown/legacy roles leave it unset.
    _bt = defined_role_base_type(role)
    if _bt:
        session["admin_base_type"] = _bt
    session["_session_created"] = time.time()
    session.permanent = True
    ensure_session_id(session)
    stamp_password_version("admin_users", username)


@auth_bp.route("/login", methods=["GET", "POST"])
@auth_bp.route("/admin_login", methods=["GET", "POST"])
@auth_bp.route("/admin-login", methods=["GET", "POST"])
@limiter.limit("60 per 15 minutes")
@limiter.limit("20 per minute")
@limiter.limit("150 per hour")
def admin_login():
    co = get_company_settings()
    if session.get("admin_logged_in"):
        return redirect(tpath("/admin"))
    if session.get("employee_id"):
        return redirect(tpath("/employee_portal"))
    if _login_needs_company() and request.method == "GET" and request.args.get("company") is not None:
        # The company step (?company=, or after an account that's in more
        # than one company): sends the person to that company's own
        # /<company>/login. A plain bare /login is the sign-in form -- the
        # credentials themselves name the company (_bare_login_company).
        typed = request.args.get("company")
        slug = _find_company_slug(typed)
        if slug:
            return redirect(f"/{slug}/login")
        return render_template("admin_login.html", co=co, pick_company=True, company=typed or "",
                               error="We couldn't find that company. Check the company URL in your welcome email.")
    if request.method == "POST":
        identifier = request.form.get("identifier", "").strip()
        password = request.form.get("password", "").strip()
        if _bare_login_company(identifier, password) == "many":
            return render_template("admin_login.html", co=co, pick_company=True, company="",
                                   error="This account is in more than one company. Enter your company's "
                                         "name or URL to continue.")
        co = get_company_settings()  # the company the credentials named, if they named one
        with _db() as (cursor, _conn):
            identifier = _sign_in_name(cursor, identifier, password)
        # Password is intentionally never inspected or logged here -- only
        # the identifier field is checked, and only its shape (matched
        # pattern name), never the raw value, goes into the alert.
        _inj_match = _INJECTION_PATTERN_RE.search(identifier)
        if _inj_match:
            log_security_event(
                "auth.injection_attempt",
                "Login identifier matched a SQL-injection/XSS-shaped pattern",
                level="ERROR", pattern=_inj_match.group(1)[:20],
            )
        # Check lockout before attempting any credential check
        locked, until = _check_login_lockout(identifier)
        if locked:
            return render_template("admin_login.html", co=co,
                                   error=f"Account locked until {until} due to too many failed attempts.")

        # CAPTCHA gate: once this identifier has CAPTCHA_AFTER_ATTEMPTS (2)
        # failures already on record, every further attempt must carry a
        # verified Turnstile token before the password is even checked.
        # No-op entirely when Turnstile isn't configured (turnstile_enabled()
        # is False) -- see utils/auth.py's fail-open rationale.
        current_failed_count = _get_failed_count(identifier)
        needs_captcha = turnstile_enabled() and current_failed_count >= CAPTCHA_AFTER_ATTEMPTS
        if needs_captcha:
            token = request.form.get("cf-turnstile-response", "")
            if not verify_turnstile(token, request.remote_addr):
                return render_template("admin_login.html", co=co,
                                       error="Please complete the verification challenge.",
                                       show_captcha=True, turnstile_site_key=_TURNSTILE_SITE_KEY)

        # Whether the failure paths below should show the widget on the
        # NEXT attempt -- computed from current_failed_count rather than a
        # fresh DB read, since _record_login_failure's write is async and
        # may not have landed by the time this response is built.
        will_need_captcha = turnstile_enabled() and (current_failed_count + 1) >= CAPTCHA_AFTER_ATTEMPTS

        # Try admin credentials first
        with _db() as (cursor, _conn):
            cursor.execute(
                "SELECT password, COALESCE(role,'admin'), email, COALESCE(is_active,1) FROM admin_users WHERE username=%s",
                (identifier,)
            )
            admin_row = cursor.fetchone()
            # A company's sign-up admin logs in with their email, stored
            # lowercase (org.create_org) -- still match it when a phone
            # keyboard capitalised the first letter.
            if not admin_row and "@" in identifier and identifier != identifier.lower():
                cursor.execute(
                    "SELECT password, COALESCE(role,'admin'), email, COALESCE(is_active,1) FROM admin_users "
                    "WHERE username=%s", (identifier.lower(),)
                )
                admin_row = cursor.fetchone()
                if admin_row:
                    identifier = identifier.lower()
        # Every account -- top-level admins included -- needs its password
        # first; the emailed code is only ever a SECOND factor. (Admins used
        # to skip the password entirely, which made a readable/guessable
        # code the sole credential.) Unknown identifiers, wrong passwords
        # and terminated accounts all get the same generic error below.
        if admin_row and check_password_hash(admin_row[0], password):
            if not admin_row[3]:
                # Terminated account -- same generic error as a wrong
                # password, so a probe can't distinguish "deactivated" from
                # "doesn't exist"/"wrong password".
                _record_login_failure(identifier)
                log_security_event(
                    "access.denied", "Login attempt against a terminated admin account",
                    level="WARNING", identifier=identifier,
                )
                return render_template(
                    "admin_login.html", co=co,
                    error="Invalid credentials. Check your email or employee ID and password.",
                    show_captcha=will_need_captcha, turnstile_site_key=_TURNSTILE_SITE_KEY,
                )
            _clear_login_failures(identifier)
            # An HR/manager employee's admin account is named after their
            # employee ID: it ends with their employment too.
            ended_on = employment_ended_on(identifier)
            if ended_on:
                return render_template("admin_login.html", co=co, error=access_ended_message(ended_on))
            if _kyc_verification_blocks_login():
                return render_template("admin_login.html", co=co, error=_KYC_REJECTED_LOGIN_MSG)
            # Upgrade bcrypt/pbkdf2 (or weaker Argon2) hashes to Argon2id on successful login
            if password_needs_rehash(admin_row[0]):
                with _db() as (_uc, _ud):
                    _uc.execute("UPDATE admin_users SET password=%s WHERE username=%s",
                                (generate_password_hash(password), identifier))
                    _ud.commit()
            if app.config["MANDATORY_LOGIN_MFA"]:
                return _start_login_mfa(co, "admin_login.html", "admin_users", identifier, admin_row[2],
                                        _mfa_role_label(admin_row[1]))
            begin_admin_session(identifier, admin_row[1])
            log_security_event(
                "auth.admin_login_success", f"Admin login for '{identifier}' (role={admin_row[1]})",
                level="INFO", identifier=identifier,
            )
            if admin_row[2]:
                notify_if_new_login_ip(identifier, "admin", request.remote_addr, identifier, admin_row[2])
            if admin_row[1] == HR_ROLE:
                dest = redirect(tpath("/hr_dashboard"))
            elif admin_row[1] == MANAGER_ROLE:
                dest = redirect(tpath("/leave_holidays"))
            else:
                dest = redirect(tpath("/admin"))
            return dest
        # Try employee credentials
        with _db() as (cursor, _conn):
            cursor.execute(
                "SELECT employee_id, name, role, password, COALESCE(force_pin_change,0), email, "
                "COALESCE(must_change_password,0), COALESCE(is_active,1) FROM employees WHERE employee_id=%s",
                (identifier,)
            )
            emp_row = cursor.fetchone()
        if emp_row:
            stored_pwd = emp_row[3]
            if not stored_pwd or not check_password_hash(stored_pwd, password) or not emp_row[7]:
                _record_login_failure(identifier)
                return render_template("admin_login.html", co=co, error="Invalid credentials. Check your email or employee ID and password.",
                                       show_captcha=will_need_captcha, turnstile_site_key=_TURNSTILE_SITE_KEY)
            _clear_login_failures(identifier)
            # Past the last working day of an accepted resignation: the right
            # password, but no access (and no emailed code). Records are kept.
            ended_on = employment_ended_on(emp_row[0])
            if ended_on:
                return render_template("admin_login.html", co=co, error=access_ended_message(ended_on))
            # Upgrade bcrypt/pbkdf2 (or weaker Argon2) hashes to Argon2id on successful login
            if password_needs_rehash(stored_pwd):
                with _db() as (_uc, _ud):
                    _uc.execute("UPDATE employees SET password=%s WHERE employee_id=%s",
                                (generate_password_hash(password), emp_row[0]))
                    _ud.commit()
            if app.config["MANDATORY_LOGIN_MFA"]:
                return _start_login_mfa(co, "admin_login.html", "employee", emp_row[0], emp_row[5], "Employee")
            return _finish_employee_login(emp_row[0], emp_row[1], emp_row[2], bool(emp_row[4] or emp_row[6]),
                                          emp_row[5])
        if not admin_row:
            # Unknown identifier: spend the same bcrypt time a real
            # wrong-password check would, so response timing can't reveal
            # whether the account exists.
            dummy_password_check(password)
        _record_login_failure(identifier)
        return render_template("admin_login.html", error="Invalid credentials. Check your email or employee ID and password.",
                               show_captcha=will_need_captcha, turnstile_site_key=_TURNSTILE_SITE_KEY)
    return render_template("admin_login.html", co=co)


# The code page's messages ("Type: reason", never markup).
_MFA_WRONG_MSG = "Invalid code: that is not the latest code we emailed. Check your inbox and try again."
_MFA_USED_UP_MSG = "Invalid code: too many wrong tries, or the code has expired. Sign in again to get a new code."
_MFA_EXPIRED_MSG = "Code expired: codes last 5 minutes. Sign in again to get a new one."
_MFA_NO_SESSION_MSG = "Session expired: sign in again to get a code."


def _mfa_page(error=None):
    """The glass code page (templates/mfa_verify.html) for the sign-in
    waiting in this session; with no sign-in waiting, just the message and
    "Sign in again"."""
    pending = session.get("mfa_pending") and session.get("mfa_challenge_id")
    return render_template(
        "mfa_verify.html", username=session.get("mfa_user") if pending else None, error=error,
        resend_wait=resend_wait(session.get("mfa_issued_at")) if pending else 0,
    )


def _mfa_reply(ok, msg=None, dest=None, wait=None):
    """The code page's fetch() answer: {ok, msg?, redirect?, wait?}."""
    body = {"ok": bool(ok)}
    if msg:
        body["msg"] = msg
    if dest:
        body["redirect"] = dest
    if wait:
        body["wait"] = wait
    return jsonify(body)


def _mfa_session_over(msg):
    """End the waiting sign-in: drop its challenge and the session, then
    tell the page (JSON) or show the message with "Sign in again"."""
    challenge_id = session.get("mfa_challenge_id")
    if challenge_id:
        with _db() as (cursor, conn):
            discard_challenge(cursor, challenge_id)
            conn.commit()
    session.clear()
    if json_requested():
        return _mfa_reply(False, msg, dest=tpath("/login"))
    return _mfa_page(error=msg)


def _complete_mfa_login(kind, username):
    """Open the session for a verified login code; returns the redirect to
    the account's landing page (or the leaver page _finish_employee_login
    renders)."""
    if kind == "employee":
        with _db() as (cursor, _conn):
            cursor.execute(
                "SELECT employee_id, name, role, COALESCE(force_pin_change,0), email, "
                "COALESCE(must_change_password,0) FROM employees WHERE employee_id=%s", (username,)
            )
            row = cursor.fetchone()
        if not row:
            session.clear()
            return redirect(tpath("/login"))
        return _finish_employee_login(row[0], row[1], row[2], bool(row[3] or row[5]), row[4])
    with _db() as (cursor, _conn):
        cursor.execute("SELECT role, email FROM admin_users WHERE username=%s", (username,))
        row = cursor.fetchone()
    if not row:
        session.clear()
        return redirect(tpath("/login"))
    role = row[0] or "admin"
    # This emailed code IS this login's MFA -- mark enrolled so
    # app.py's _enforce_admin_mfa_enrollment (which still applies
    # to admin/manager/hr sessions) doesn't also demand a
    # separate authenticator-app enrollment right after.
    mark_totp_enabled(username)
    begin_admin_session(username, role)
    if row[1]:
        notify_if_new_login_ip(username, "admin", request.remote_addr, username, row[1])
    if role == HR_ROLE:
        return redirect(tpath("/hr_dashboard"))
    if role == MANAGER_ROLE:
        return redirect(tpath("/leave_holidays"))
    return redirect(tpath("/admin"))


@auth_bp.route("/mfa_verify", methods=["GET", "POST"])
# Raised from 8/15min for the same reason as admin_login above -- all
# visitors share one apparent IP under rootless Podman's port-forwarding.
# The OTP itself is still the real defense (short TTL, compare_digest).
@limiter.limit("40 per 15 minutes")
def mfa_verify():
    """Completion step for _start_login_mfa(): checks the emailed one-time
    code, then builds the real admin/HR/employee session.

    The glass code page posts here with fetch() (Accept: application/json)
    and gets {ok, redirect} / {ok: false, msg[, redirect]} back, so it can
    play the check; a plain form post gets the redirect or the page."""
    display_user = session.get("mfa_user")
    challenge_id = session.get("mfa_challenge_id")
    if not display_user or not challenge_id or not session.get("mfa_pending"):
        if request.method == "POST" and json_requested():
            return _mfa_reply(False, _MFA_NO_SESSION_MSG, dest=tpath("/login"))
        return redirect(tpath("/login"))

    issued_at = session.get("mfa_issued_at") or 0
    if (time.time() - issued_at) > _MFA_OTP_TTL_SEC:
        return _mfa_session_over(_MFA_EXPIRED_MSG)

    if request.method == "POST":
        submitted = (request.form.get("otp_code") or "").strip()
        # Who is logging in comes from the server-side challenge row, never
        # from the session -- the session only carries the opaque id.
        with _db() as (cursor, conn):
            verified = verify_challenge(cursor, challenge_id, submitted, ("admin_users", "employee"))
            conn.commit()
            used_up = not verified and challenge_owner(cursor, challenge_id) is None
        if verified:
            resp = _complete_mfa_login(*verified)
            if not json_requested():
                return resp
            if resp.status_code in (301, 302, 303):
                return _mfa_reply(True, dest=resp.location)
            # Not a redirect: the account can't open a session (a leaver,
            # see _finish_employee_login) -- the sign-in page says why.
            return _mfa_reply(False, "Sign-in stopped: this account can't open a session. "
                                     "Sign in again to see why.", dest=tpath("/login"))

        log_security_event("auth.mfa_failure", "Invalid login MFA code", level="WARNING",
                           identifier=_mask_identifier(display_user))
        if used_up:
            # The 5th wrong try burned the code (or it expired in the
            # database): this sign-in can only start over.
            return _mfa_session_over(_MFA_USED_UP_MSG)
        if json_requested():
            return _mfa_reply(False, _MFA_WRONG_MSG)
        return _mfa_page(error=_MFA_WRONG_MSG)

    return _mfa_page()


@auth_bp.route("/mfa_resend", methods=["POST"])
@limiter.limit("6 per 15 minutes")
def mfa_resend():
    """"Resend code" on the code page: emails a new code for the sign-in
    waiting in this session, at most every RESEND_AFTER_SEC and MAX_RESENDS
    times. The account and its email come from the challenge row and the
    account table, never from the session; the new code replaces the old."""
    json_mode = json_requested()

    def answer(ok, msg, dest=None, wait=None):
        if json_mode:
            return _mfa_reply(ok, msg, dest=dest, wait=wait)
        if dest:
            return redirect(dest)
        flash(msg, "notice" if ok else "error")
        return redirect(tpath("/mfa_verify"))

    challenge_id = session.get("mfa_challenge_id")
    if not session.get("mfa_pending") or not challenge_id:
        return answer(False, _MFA_NO_SESSION_MSG, dest=tpath("/login"))
    wait = resend_wait(session.get("mfa_issued_at"))
    if wait:
        return answer(False, f"Too soon: you can ask for a new code in {wait} seconds.", wait=wait)
    if int(session.get("mfa_resends") or 0) >= MAX_RESENDS:
        return answer(False, "Too many codes: sign in again to get another one.")

    with _db() as (cursor, conn):
        owner = challenge_owner(cursor, challenge_id)
        email = role_label = None
        if owner:
            kind, username = owner
            if kind == "employee":
                cursor.execute("SELECT email FROM employees WHERE employee_id=%s", (username,))
                row = cursor.fetchone()
                email, role_label = (row[0] if row else None), "Employee"
            elif kind == "admin_users":
                cursor.execute("SELECT role, email FROM admin_users WHERE username=%s", (username,))
                row = cursor.fetchone()
                if row:
                    email, role_label = row[1], _mfa_role_label(row[0])
        if owner and email:
            new_id, otp_code = issue_challenge(cursor, owner[0], owner[1], _MFA_OTP_TTL_SEC)
            conn.commit()
    if not owner:
        session.clear()
        return answer(False, _MFA_USED_UP_MSG, dest=tpath("/login"))
    if not email:
        return answer(False, "No email on file: ask your administrator to add one, then sign in again.")

    send_mfa_login_email(email, owner[1], role_label, "", otp_code)
    session["mfa_challenge_id"] = new_id
    session["mfa_issued_at"] = time.time()
    session["mfa_resends"] = int(session.get("mfa_resends") or 0) + 1
    log_security_event("auth.mfa_code_resent", "Login MFA code sent again", level="INFO",
                       identifier=_mask_identifier(owner[1]))
    return answer(True, "New code sent: check your email. It replaces the earlier code.", wait=RESEND_AFTER_SEC)


@auth_bp.route("/logout", methods=["POST"])
def logout():
    # POST-only (CSRF-protected form) so another site can't log users out
    # with an <img src="/logout">. Revokes the session id server-side too, so
    # a copy of this cookie stops working at once (security review Section 9).
    end_session_server_side(session, session.get("admin_username") or session.get("employee_id"))
    # "/" is the platform operator's own login (see blueprints/core.py's
    # home()), not somewhere a tenant admin logging out should land --
    # send them back to the check-in kiosk instead, same as before "/"
    # was repurposed.
    return redirect(tpath("/checkin"))


@auth_bp.route("/change_admin_password", methods=["POST"])
@admin_required
@limiter.limit("5 per minute")   # each try checks the current password: not a free
@limiter.limit("20 per hour")    # guessing oracle for a stolen session (review 2026-12-15)
def change_admin_password():
    current_pw = request.form.get("current_password", "")
    new_pw = request.form.get("new_password", "")
    confirm_pw = request.form.get("confirm_password", "")
    # Use the logged-in admin's username, not a hardcoded 'admin' string.
    # A hardcoded value lets any admin account change the 'admin' password
    # if they know its current value -- a cross-account privilege escalation.
    logged_in_as = session.get("admin_username", "admin")
    if not new_pw or new_pw != confirm_pw:
        return redirect(tpath("/settings?tab=email&pwd_error=mismatch"))
    _pw_ok, _pw_code = check_new_password(new_pw, (logged_in_as, own_company_name()))
    if not _pw_ok:
        # 'weak' is this page's long-standing code for too short.
        _pw_code = "weak" if _pw_code == "short" else _pw_code
        return redirect(tpath(f"/settings?tab=email&pwd_error={_pw_code}"))
    if not verify_and_update_password("admin_users", "username", logged_in_as, current_pw, new_pw):
        return redirect(tpath("/settings?tab=email&pwd_error=wrong"))
    return redirect(tpath("/settings?tab=email&pwd_ok=1"))


@auth_bp.route("/api/admin/password", methods=["POST"])
@api_required
@limiter.limit("5 per minute")
@limiter.limit("20 per hour")
def api_change_admin_password():
    """Bearer-token twin of change_admin_password() above -- same
    own-account-only scoping (the Bearer token's identity, not a
    caller-supplied username, so this can't be used to change a different
    account's password) and no role restriction, matching @admin_required
    above (any admin-panel role, not just Admin, can change their own
    password on web)."""
    from flask import g as _g
    data = request.get_json(silent=True) or {}
    current_pw = data.get("current_password") or ""
    new_pw = data.get("new_password") or ""
    confirm_pw = data.get("confirm_password") or ""
    username = _g.api_user

    if not new_pw or new_pw != confirm_pw:
        return jsonify({"ok": False, "msg": "New password and confirmation must match."}), 400
    _pw_ok, _pw_err = validate_new_password(new_pw, (username, own_company_name()))
    if not _pw_ok:
        return jsonify({"ok": False, "msg": _pw_err}), 400

    if not verify_and_update_password("admin_users", "username", username, current_pw, new_pw):
        return jsonify({"ok": False, "msg": "Current password is incorrect."}), 400
    log_security_event("auth.password_changed", f"Password changed for '{username}' via mobile app",
                       level="INFO", identifier=username)
    return jsonify({"ok": True, "msg": "Password updated."})


@auth_bp.route("/admin_set_recovery_email", methods=["POST"])
@admin_required
@limiter.limit("10 per 15 minutes", methods=["POST"])
def admin_set_recovery_email():
    """Where sign-in codes and password resets go: changing it needs the password
    this session signed in with, and the replaced address is told
    (utils/account_email.py)."""
    from utils import account_email
    email = request.form.get("recovery_email", "").strip()
    username = session.get("admin_username", "admin")
    # return_to lets the Profile page's Company Info tab reuse this same
    # route for its own admin-contact-email field instead of re-implementing
    # it -- defaults to the original hardcoded redirect so every existing
    # caller (templates/settings.html's form has no such field) is unaffected.
    on_profile = request.form.get("return_to", "").strip() == "profile"

    def back(arg):
        return redirect(tpath(f"/profile?tab=company&{arg}" if on_profile
                              else f"/settings?tab=email&{arg}#password-management"))
    if not email:
        return back("email_ok=1")
    if not account_email.valid(email):
        return back("email_error=invalid")
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        old = account_email.current(cursor, username)
        if not account_email.is_change(old, email):
            return back("email_ok=1")
        if not account_email.confirm_password(username, request.form.get("current_password", "")):
            return back("email_error=password")
        cursor.execute("UPDATE admin_users SET email=%s WHERE username=%s", (email, username))
        db.commit()
    finally:
        cursor.close()
        db.close()
    account_email.after_change(username, old, email)
    return back("email_ok=1")


# Was 1 hour -- widened after reports of links "expiring" almost
# immediately, which traced back to slow/queued SMTP delivery on the
# hosted deployment eating most or all of a short window before the email
# even arrived, not an actual bug in the expiry check itself. 3 hours
# gives real-world delivery delays room without matching the 24h welcome-
# email window (_send_welcome_credentials_email in blueprints/employees.py),
# which intentionally stays longer since that link may sit unread further
# out than an active forgot-password request.
RESET_TOKEN_VALID_HOURS = 3


def _new_reset_token():
    """(token, token_hash, expiry) for a password-reset link (forgot_password)."""
    token = secrets.token_hex(32)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    expiry = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) + datetime.timedelta(hours=RESET_TOKEN_VALID_HOURS)
    return token, token_hash, expiry


def _find_by_reset_token(cursor, table, id_column, token):
    """Look up a still-valid (unexpired) reset token. Shared by
    admin_reset_password and employee_reset_password. table/id_column are
    always call-site literals ("admin_users"/"id" or "employees"/
    "employee_id"), never request-controlled."""
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    cursor.execute(
        f"SELECT {id_column} FROM {table} WHERE reset_token=%s AND reset_token_expiry > %s",  # nosec B608 -- call-site literals
        (token_hash, datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None))
    )
    return cursor.fetchone()


# ── Forgot password ──────────────────────────────────────────────────────────
# One form for everyone: the person types the email they sign in with (an
# employee ID or username still works as a fallback). Opened inside a company
# (/<company>/forgot_password, or after /login's company step) it looks there;
# opened from the landing page or the app with no company, it looks in every
# company -- it used to bounce to /login instead, so "Forgot password" from
# the landing page never worked. Rate-limited here and in nginx. Whatever
# happens, the person sees one uniform answer (_RESET_UNIFORM_MSG below); the
# specific outcomes, including the messages just below, go only to the server
# log (security review 2026-11-20, reversing the 2026-11-19 "say plainly").

_RESET_NOT_FOUND_EMAIL = "No account found with this email address."
_RESET_NOT_FOUND_ID = "No account found with this employee ID or username."
_RESET_NO_EMAIL = "There's no email address on file for this account. Please contact HR."
_RESET_NOT_CONFIGURED = "Email service not configured. Please contact HR or your administrator."
_RESET_SEND_FAILED = "Failed to send email. Please try again later or contact HR."


def _admin_reset_email_html(reset_url):
    return f"""
<div style="font-family:Segoe UI,sans-serif;max-width:520px;margin:auto;background:#f8fafc;border-radius:16px;overflow:hidden;border:1px solid #dbeafe;">
  <div style="background:#1e3a8a;padding:24px 28px;color:white;">
    <div style="font-size:20px;font-weight:700;">&#128272; Admin Password Reset</div>
    <div style="font-size:13px;opacity:0.75;margin-top:4px;">HRzest.com</div>
  </div>
  <div style="padding:28px;">
    <p style="font-size:15px;color:#1e293b;margin-bottom:20px;">You requested a password reset for the admin account.</p>
    <a href="{reset_url}" style="display:block;text-align:center;padding:14px 28px;background:#1e3a8a;color:white;
      border-radius:10px;text-decoration:none;font-size:15px;font-weight:700;margin-bottom:20px;">
      Reset My Password
    </a>
    <p style="font-size:13px;color:#64748b;">This link expires in <strong>{RESET_TOKEN_VALID_HOURS} hours</strong>.
      If you did not request this, ignore this email.</p>
    <p style="font-size:12px;color:#94a3b8;margin-top:12px;">Or copy this link: {reset_url}</p>
  </div>
</div>"""


def _employee_reset_email_html(reset_url, emp_name, emp_id):
    return f"""
<div style="font-family:Segoe UI,sans-serif;max-width:520px;margin:auto;background:#f8fafc;border-radius:16px;overflow:hidden;border:1px solid #dbeafe;">
  <div style="background:#1e3a8a;padding:24px 28px;color:white;">
    <div style="font-size:20px;font-weight:700;">&#128272; Password Reset</div>
    <div style="font-size:13px;opacity:0.75;margin-top:4px;">Employee Portal</div>
  </div>
  <div style="padding:28px;">
    <p style="font-size:15px;color:#1e293b;margin-bottom:20px;">Hi <strong>{emp_name}</strong>, you requested a
      password reset for Employee ID <strong>{emp_id}</strong>.</p>
    <a href="{reset_url}" style="display:block;text-align:center;padding:14px 28px;background:#1e3a8a;color:white;
      border-radius:10px;text-decoration:none;font-size:15px;font-weight:700;margin-bottom:20px;">
      Reset My Password
    </a>
    <p style="font-size:13px;color:#64748b;">This link expires in <strong>{RESET_TOKEN_VALID_HOURS} hours</strong>.
      If you did not request this, please ignore this email.</p>
    <p style="font-size:12px;color:#94a3b8;margin-top:12px;">Or copy this link: {reset_url}</p>
  </div>
</div>"""


def _reset_targets():
    """Where a forgot-password request looks: None = this request's own
    database, (slug, db_name) = that company. Only this company when the URL
    or the session names one; otherwise every active company -- after the
    default database on a single-company server (local dev, the tests)."""
    if request.environ.get("hrz.tenant_slug") or session.get("tenant_slug"):
        return [None]
    from database import get_master_db
    targets = [] if _login_asks_for_company() else [None]
    conn = get_master_db()
    cur = conn.cursor(buffered=True)
    try:
        cur.execute("SELECT subdomain, db_name FROM tenants WHERE status='active' "
                    "AND schema_missing_tables IS NULL ORDER BY subdomain")
        targets += cur.fetchall()
    finally:
        cur.close()
        conn.close()
    return targets


def _reset_accounts_here(login):
    """Accounts in the current database that sign in with `login`:
    [(kind, key, email, name)], kind "admin" or "employee"."""
    with _db() as (cursor, _conn):
        if "@" in login:
            email = login.lower()
            cursor.execute("SELECT username, email FROM admin_users "
                           "WHERE (LOWER(email)=%s OR username=%s) AND COALESCE(is_active,1)=1", (email, email))
            admins = cursor.fetchall()
            cursor.execute("SELECT employee_id, email, name FROM employees WHERE email_bidx = ANY(%s)",
                           (contact_lookup_keys("email", email),))
            employees = cursor.fetchall()
        else:
            cursor.execute("SELECT username, email FROM admin_users "
                           "WHERE username=%s AND COALESCE(is_active,1)=1", (login,))
            admins = cursor.fetchall()
            cursor.execute("SELECT employee_id, email, name FROM employees WHERE employee_id IN (%s, %s)",
                           (login, login.upper()))
            employees = cursor.fetchall()
    found = []
    for username, email in admins:
        found.append(("admin", username, email or (username if "@" in username else None), None))
    for emp_id, email, name in employees:
        found.append(("employee", emp_id, email or None, name))
    return found


def _send_reset_here(kind, key, to_email, name, cfg):
    """Store a fresh reset token for this account and queue its link (True).
    Both kinds go through the email queue: an admin's used to be sent while
    the request waited, so the answer took an SMTP round trip longer when an
    admin account matched than when nothing did -- the uniform message hid
    which logins exist, the response time didn't (security review 2026-12-15)."""
    token, token_hash, expiry = _new_reset_token()
    with _db() as (cursor, conn):
        if kind == "admin":
            cursor.execute("UPDATE admin_users SET reset_token=%s, reset_token_expiry=%s WHERE username=%s",
                           (token_hash, expiry, key))
        else:
            cursor.execute("UPDATE employees SET reset_token=%s, reset_token_expiry=%s WHERE employee_id=%s",
                           (token_hash, expiry, key))
        conn.commit()
    if kind == "admin":
        subject = "Admin Password Reset -- HRzest.com"
        html_body = _admin_reset_email_html(company_url("/admin_reset_password/" + token))
    else:
        subject = "Password Reset -- Employee Portal"
        html_body = _employee_reset_email_html(company_url("/employee_reset_password/" + token),
                                               _html.escape(name or key), _html.escape(key))
    try:
        send_email_async(to_email, subject, html_body, cfg)
    except Exception:
        app_log.error("Failed to queue a password reset email", exc_info=True)
        return False
    return True


def _request_password_reset(login):
    """Email a reset link to every account that signs in with `login`.
    -> (outcome, message): outcome "sent", "not_found", "no_email",
    "not_configured" or "send_failed"."""
    login = (login or "").strip()[:254]
    saved = {k: getattr(g, k) for k in ("tenant_db", "tenant_slug", "billing_locked") if hasattr(g, k)}
    found = sent = 0
    problems = set()
    try:
        for target in _reset_targets():
            if target is not None:
                _sign_in_under_company(*target, bind_session=False)
            try:
                accounts = _reset_accounts_here(login)
            except Exception:
                app_log.warning("forgot password: account lookup failed", exc_info=True)
                continue
            found += len(accounts)
            with_email = [a for a in accounts if a[2]]
            if accounts and not with_email:
                problems.add("no_email")
            if with_email:
                cfg = get_email_config()
                if not cfg:
                    problems.add("not_configured")
                else:
                    for kind, key, to_email, name in with_email:
                        if _send_reset_here(kind, key, to_email, name, cfg):
                            sent += 1
                        else:
                            problems.add("send_failed")
            if target is None and accounts:
                break  # on a single-company server the default database is the company
    finally:
        for k in ("tenant_db", "tenant_slug", "billing_locked"):
            if k in saved:
                setattr(g, k, saved[k])
            elif hasattr(g, k):
                delattr(g, k)
    if sent:
        where = login if "@" in login else "the email address on file"
        return "sent", (f"A password reset link has been sent to {where}. "
                        f"It expires in {RESET_TOKEN_VALID_HOURS} hours.")
    if not found:
        return "not_found", _RESET_NOT_FOUND_EMAIL if "@" in login else _RESET_NOT_FOUND_ID
    for outcome, msg in (("send_failed", _RESET_SEND_FAILED), ("not_configured", _RESET_NOT_CONFIGURED),
                         ("no_email", _RESET_NO_EMAIL)):
        if outcome in problems:
            return outcome, msg
    return "send_failed", _RESET_SEND_FAILED


# One answer whatever happened (security review 2026-11-20). The specific
# outcomes ("no account", "no email on file") told anyone which emails and
# employee IDs exist in every company on the platform; they now go only to
# the server log.
_RESET_UNIFORM_MSG = (f"If an account matches, a password reset link has been sent to the email address on file. "
                      f"It expires in {RESET_TOKEN_VALID_HOURS} hours. No email? Contact your HR or administrator.")


def _log_reset_outcome(outcome):
    if outcome in ("send_failed", "not_configured"):
        app_log.error("Password reset email not sent: %s", outcome)
    else:
        app_log.info("Password reset request: %s", outcome)


@auth_bp.route("/forgot_password", methods=["GET", "POST"])
@auth_bp.route("/admin_forgot_password", methods=["GET", "POST"])
@auth_bp.route("/employee_forgot_password", methods=["GET", "POST"])
@limiter.limit("5 per minute")
@limiter.limit("20 per hour")
def forgot_password():
    if request.method == "GET":
        return render_template("forgot_password.html", sent=False, message=None, error=None, email="")
    # "employee_id" is the old employee form's field; still accepted.
    login = (request.form.get("email") or request.form.get("employee_id") or "").strip()
    if not login:
        return render_template("forgot_password.html", sent=False, message=None, email="",
                               error="Please enter your email address.")
    outcome, _msg = _request_password_reset(login)
    _log_reset_outcome(outcome)
    return render_template("forgot_password.html", sent=True, message=_RESET_UNIFORM_MSG, error=None, email=login)


@auth_bp.route("/api/forgot_password", methods=["POST"])
@limiter.limit("5 per minute")
@limiter.limit("20 per hour")
def api_forgot_password():
    """The app's "Forgot password?": the same search and email as the web
    form. Always 200 with the same message (no account enumeration), 400 for
    an empty box."""
    data = request.get_json(silent=True) or {}
    login = str(data.get("email") or "").strip()
    if not login:
        return jsonify({"ok": False, "code": "empty", "msg": "Please enter your email address."}), 400
    outcome, _msg = _request_password_reset(login)
    _log_reset_outcome(outcome)
    return jsonify({"ok": True, "code": "sent", "msg": _RESET_UNIFORM_MSG}), 200


@auth_bp.route("/admin_reset_password/<token>", methods=["GET", "POST"])
@limiter.limit("5 per minute")
def admin_reset_password(token):
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    row = _find_by_reset_token(cursor, "admin_users", "id", token)
    if not row:
        cursor.close()
        db.close()
        return render_template("admin_reset_password.html", valid=False, done=False, token=token)
    if request.method == "GET":
        cursor.close()
        db.close()
        return render_template("admin_reset_password.html", valid=True, done=False, token=token, error=None)
    new_pw = request.form.get("new_password", "").strip()
    confirm_pw = request.form.get("confirm_password", "").strip()
    cursor.execute("SELECT username FROM admin_users WHERE id=%s", (row[0],))
    _reset_user = cursor.fetchone()
    _pw_ok, _pw_err = validate_new_password(new_pw, (_reset_user[0] if _reset_user else "", own_company_name()))
    if not _pw_ok:
        cursor.close()
        db.close()
        return render_template("admin_reset_password.html", valid=True, done=False,
                               token=token, error=_pw_err)
    if new_pw != confirm_pw:
        cursor.close()
        db.close()
        return render_template("admin_reset_password.html", valid=True, done=False,
                               token=token, error="Passwords do not match.")
    admin_id = row[0]
    cursor.execute(
        "UPDATE admin_users SET password=%s, reset_token=NULL, reset_token_expiry=NULL WHERE id=%s "
        "RETURNING username",
        (generate_password_hash(new_pw), admin_id)
    )
    _reset_row = cursor.fetchone()
    if _reset_row:
        record_password_change(cursor, "admin_users", _reset_row[0])
    db.commit()
    cursor.close()
    db.close()
    return render_template("admin_reset_password.html", valid=True, done=True, token=token, error=None)


@auth_bp.route("/employee_reset_password/<token>", methods=["GET", "POST"])
@limiter.limit("5 per minute")
def employee_reset_password(token):
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    row = _find_by_reset_token(cursor, "employees", "employee_id", token)
    if not row:
        cursor.close()
        db.close()
        return render_template("employee_reset_password.html", valid=False, done=False, token=token)
    if request.method == "GET":
        cursor.close()
        db.close()
        return render_template("employee_reset_password.html", valid=True, done=False, token=token, error=None)
    new_pw = request.form.get("new_password", "").strip()
    confirm_pw = request.form.get("confirm_password", "").strip()
    _pw_ok, _pw_err = validate_new_password(new_pw, (row[0], own_company_name()))
    if not _pw_ok:
        cursor.close()
        db.close()
        return render_template("employee_reset_password.html", valid=True, done=False,
                               token=token, error=_pw_err)
    if new_pw != confirm_pw:
        cursor.close()
        db.close()
        return render_template("employee_reset_password.html", valid=True, done=False,
                               token=token, error="Passwords do not match.")
    emp_id = row[0]
    cursor.execute("UPDATE employees SET password=%s, reset_token=NULL, reset_token_expiry=NULL, "
                   "must_change_password=0, force_pin_change=0 WHERE employee_id=%s",
                   (generate_password_hash(new_pw), emp_id))
    record_password_change(cursor, "employees", emp_id)
    db.commit()
    cursor.close()
    db.close()
    _audit("employee_password_reset", "employees", emp_id, "Password reset via email link")
    return render_template("employee_reset_password.html", valid=True, done=True, token=token, error=None)


@auth_bp.route("/employee_logout", methods=["POST"])
def employee_logout():
    end_session_server_side(session, session.get("employee_id") or session.get("admin_username"))
    return redirect(tpath("/login"))


@auth_bp.route("/change_password", methods=["POST"])
@any_user_required
@limiter.limit("5 per minute")
@limiter.limit("20 per hour")
def change_password():
    emp_id = self_service_emp_id()
    if not emp_id:
        return redirect(tpath("/login"))
    current = request.form.get("current_password", "").strip()
    new_pwd = request.form.get("new_password", "").strip()
    confirm = request.form.get("confirm_password", "").strip()
    _pw_ok, _pw_code = check_new_password(new_pwd, (emp_id, own_company_name()))
    if not _pw_ok:
        return redirect(self_service_return_path(f"?pwd_error={_pw_code}#my-profile"))
    if new_pwd != confirm:
        return redirect(self_service_return_path("?pwd_error=mismatch#my-profile"))
    # Note: a role-holder's REAL credential is always employees.password --
    # admin_users.password is a random, never-shown value set by
    # _ensure_role_admin_account(), never what they actually log in with --
    # so updating the employees row here is correct for both session types.
    if not verify_and_update_password("employees", "employee_id", emp_id, current, new_pwd):
        return redirect(self_service_return_path("?pwd_error=wrong#my-profile"))
    return redirect(self_service_return_path("?pwd_ok=1#my-profile"))


def _forced_change_pending(emp_id):
    """True while this sign-in still has to set a new password: flagged when
    it signed in (session _fpc), or the record asks for one (an HR reset
    while signed in). This page sets a password without the current one, so
    any other session is sent to Change password, which asks for it -- else
    a stolen session could set its own password here and take the account,
    bank-detail check included (security review 2026-12-16)."""
    if session.get("_fpc"):
        return True
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        cursor.execute(
            "SELECT COALESCE(force_pin_change, 0), COALESCE(must_change_password, 0) "
            "FROM employees WHERE employee_id=%s",
            (emp_id,),
        )
        row = cursor.fetchone()
    finally:
        cursor.close()
        db.close()
    return bool(row) and (bool(row[0]) or bool(row[1]))


@auth_bp.route("/force_change_pin", methods=["GET", "POST"])
@employee_required
def force_change_pin():
    emp_id = session["employee_id"]
    if not _forced_change_pending(emp_id):
        if request.method == "POST":
            log_security_event("access.denied", "Password set without a forced change pending refused",
                               level="WARNING", identifier=emp_id, path="/force_change_pin")
        return redirect(self_service_return_path("#my-profile"))
    error = None
    if request.method == "POST":
        new_pwd = request.form.get("new_password", "").strip()
        confirm = request.form.get("confirm_password", "").strip()
        # Personal-context words (the employee's own id, the company name)
        # come from main's security review; the common-password/pattern
        # corpus lives inside validate_new_password (utils/auth.py) --
        # previously a 4-entry inline tuple only on this one route.
        # Single source of truth, same error text.
        _pw_ok, _pw_err = validate_new_password(new_pwd, (emp_id, own_company_name()))
        if not _pw_ok:
            error = _pw_err
        elif new_pwd != confirm:
            error = "Passwords do not match."
        else:
            db = get_db_connection()
            cursor = db.cursor(buffered=True)
            cursor.execute(
                "UPDATE employees SET password=%s, force_pin_change=0, must_change_password=0 WHERE employee_id=%s",
                (generate_password_hash(new_pwd), emp_id)
            )
            record_password_change(cursor, "employees", emp_id)
            db.commit()
            cursor.execute("SELECT employee_id, name, role, email FROM employees WHERE employee_id=%s", (emp_id,))
            row = cursor.fetchone()
            cursor.close()
            db.close()
            # Re-run the same login-completion logic used right after
            # password verification (_finish_employee_login), not just an
            # unconditional redirect to /employee_portal -- a newly created
            # employee always starts with force_pin_change=1 (see
            # blueprints/employees.py's add_employee_page()), so an HR-role
            # employee's FIRST login always lands here first. Without this,
            # completing the forced PIN change would silently send them to
            # the employee portal instead of the HR admin panel every time,
            # since force_pin_change is now 0 but nothing re-checked role.
            if row:
                return _finish_employee_login(row[0], row[1], row[2], False, row[3])
            session.pop("_fpc", None)  # clear forced-change flag so portal is accessible
            return redirect(tpath("/employee_portal"))
    return render_template("force_change_pin.html", error=error,
                           emp_name=session.get("employee_name", ""))


@auth_bp.route("/webauthn/status", methods=["GET"])
def webauthn_status():
    """Public capability probe: only whether fingerprint/passkey sign-in is
    available. The RP id, expected origins and the request's host/scheme
    are no longer returned -- internal configuration an outsider has no need
    for (security review 2026-11-20); they are in the server log at boot."""
    return jsonify({"webauthn_available": _webauthn_available})


def _wa_has_credential(emp_id):
    db = get_db_connection()
    try:
        cur = db.cursor()
        cur.execute("SELECT fingerprint_credential_id FROM employees WHERE employee_id=%s", (emp_id,))
        row = cur.fetchone()
        cur.close()
    finally:
        db.close()
    return bool(row and row[0])


def _wa_authorize_enrollment(emp_id):
    """Return None if this session is allowed to enroll a passkey for emp_id,
    else an error string. Three legitimate paths, none of which trust a bare
    client-supplied emp_id on its own:
      - an authenticated admin, enrolling on an employee's behalf
      - an authenticated employee, enrolling their own credential
      - a kiosk visitor who passed a real face match against emp_id's
        on-file photo (api_kiosk_enroll_face_verify) AND then typed the
        code it emailed to emp_id's own address (api_kiosk_enroll_code_verify),
        in this same session, within the last KIOSK_FACE_VERIFY_WINDOW_SEC
        seconds. A face match alone no longer counts (no liveness check).
    Without this, /webauthn/registration-options + webauthn-register(-kiosk)
    would let anyone enroll their own device's biometric against ANY
    employee_id and then check in as that employee indefinitely."""
    if session.get("admin_logged_in"):
        if session.get("admin_role") in ("admin", "superadmin"):
            return None  # owner admin: may enroll on any employee's behalf
        # A custom-role holder (HR/manager/etc, no session-swap involved --
        # see my_workspace.html) may only enroll their OWN credential, same
        # boundary as the plain-employee branch below.
        admin_user = (session.get("admin_username") or "").strip().upper()
        if admin_user and admin_user == emp_id:
            return None
        return "Not authorized to enroll a passkey for this employee."
    session_emp = session.get("employee_id")
    if session_emp:
        return None if session_emp.strip().upper() == emp_id else "Not authorized to enroll a passkey for this employee."
    face_emp = session.get("wa_face_verified_emp_id")
    face_at = session.get("wa_face_verified_at", 0)
    if face_emp and face_emp.upper() == emp_id and (time.time() - face_at) < KIOSK_FACE_VERIFY_WINDOW_SEC:
        return None
    return "Identity not verified. Please verify your face or log in first."


_WA_ALREADY_ENROLLED_MSG = ("A fingerprint/passkey is already enrolled for this employee. "
                            "Ask your admin to reset it first.")
# One answer for an unknown ID, an ID with no photo on file and a face that
# didn't match, so this unauthenticated endpoint can't test which IDs exist.
_KIOSK_FACE_FAIL_MSG = "Face not recognised. Please try again."
_KIOSK_ASK_HR_MSG = "Ask HR to enrol your fingerprint."


def _kiosk_clear_pending():
    session.pop("wa_kiosk_code_emp_id", None)
    session.pop("wa_kiosk_code_challenge", None)


def _kiosk_mail(to_email, subject, title, paragraphs, code=None):
    """Queue a kiosk-enrolment email to the employee. `paragraphs` are HTML:
    escape anything from the database that goes in them. True when queued;
    a mail problem is logged, never raised."""
    body = "".join(f'<p style="margin:0 0 12px;">{p}</p>' for p in paragraphs)
    if code:
        body += ('<div style="text-align:center;margin:18px 0;font-size:30px;font-weight:800;'
                 f'letter-spacing:6px;color:#1d4ed8;">{_html.escape(code)}</div>')
    html_body = (
        '<div style="font-family:Segoe UI,sans-serif;max-width:480px;margin:auto;border:1px solid #e2e8f0;'
        'border-radius:14px;overflow:hidden;">'
        f'<div style="background:#1d4ed8;padding:18px 24px;color:#fff;font-size:18px;font-weight:700;">{title}</div>'
        f'<div style="padding:24px;color:#334155;font-size:14px;line-height:1.5;">{body}</div></div>'
    )
    try:
        cfg = get_email_config()
        if not cfg:
            return False
        send_email_async(to_email, subject, html_body, cfg)
        return True
    except Exception:
        app_log.error("Kiosk enrolment email could not be queued", exc_info=True)
        return False


def _kiosk_send_code(employee_id, email, name):
    """Email a one-time enrolment code to the employee's address on file and
    note its challenge id in this session. At most one new code a minute per
    employee: each code is 5 more guesses, and each would mail the employee."""
    answer = {"ok": True, "code_sent": True, "email_hint": _mask_identifier(email)}
    challenge_id = code = None
    with _db() as (cursor, conn):
        if _lock_ends(cursor, _lockout_key(employee_id), KIOSK_ENROLL_CODE_KIND):
            return jsonify({"ok": False, "msg": "Too many wrong codes. Try again in 15 minutes, or ask HR "
                                                "to enrol your fingerprint."}), 429
        cursor.execute("SELECT id FROM login_otp_challenges WHERE kind=%s AND username=%s "
                       "AND created_at > NOW() - make_interval(secs => %s)",
                       (KIOSK_ENROLL_CODE_KIND, employee_id, RESEND_AFTER_SEC))
        recent = cursor.fetchone()
        if recent is None:
            challenge_id, code = issue_challenge(cursor, KIOSK_ENROLL_CODE_KIND, employee_id,
                                                 KIOSK_ENROLL_CODE_TTL_SEC)
            conn.commit()
    if recent is not None:
        if (recent[0] == session.get("wa_kiosk_code_challenge")
                and session.get("wa_kiosk_code_emp_id") == employee_id):
            return jsonify(answer)  # this kiosk session already has that code coming
        return jsonify({"ok": False, "msg": "A code was emailed for this employee less than a minute ago. "
                                            "Wait a minute, then try again."}), 429
    who = _html.escape(name or employee_id)
    sent = _kiosk_mail(
        email, "Your fingerprint enrolment code", "Fingerprint enrolment code",
        [f"Hi {who},",
         f"Someone at the attendance kiosk is enrolling a fingerprint/passkey for your account "
         f"({_html.escape(employee_id)}). If that is you, enter this code at the kiosk. It expires in "
         f"{KIOSK_ENROLL_CODE_TTL_SEC // 60} minutes and works once.",
         "If this wasn't you, don't share the code and tell HR: someone may be trying to check in as you."],
        code=code)
    if not sent:
        with _db() as (cursor, conn):
            discard_challenge(cursor, challenge_id)
            conn.commit()
        return jsonify({"ok": False, "msg": "We couldn't email you a code. " + _KIOSK_ASK_HR_MSG}), 503
    session.pop("wa_face_verified_emp_id", None)
    session.pop("wa_face_verified_at", None)
    session["wa_kiosk_code_emp_id"] = employee_id
    session["wa_kiosk_code_challenge"] = challenge_id
    log_security_event("webauthn.kiosk_code_sent", "Kiosk passkey enrolment: face matched, code emailed",
                       level="INFO", identifier=employee_id)
    return jsonify(answer)


def _wa_kiosk_enrolled(emp_id):
    """After a passkey enrolment that a kiosk face match + emailed code
    authorised: tell the employee by email and log it for the SOC, so an
    enrolment they didn't make is noticed. Never fails the request."""
    if not session.pop("wa_reg_kiosk", False):
        return
    log_security_event("webauthn.kiosk_enrolled", "Passkey enrolled at the attendance kiosk",
                       level="INFO", identifier=emp_id)
    try:
        with _db() as (cursor, _conn):
            cursor.execute("SELECT email, name FROM employees WHERE employee_id=%s", (emp_id,))
            row = cursor.fetchone()
        email = (row[0] or "").strip() if row else ""
        if "@" not in email:
            return
        when = company_now().strftime("%d %b %Y, %I:%M %p")
        _kiosk_mail(
            email, "A fingerprint was enrolled for your account", "Fingerprint enrolled",
            [f"Hi {_html.escape(row[1] or emp_id)},",
             f"A fingerprint/passkey was enrolled for your account ({_html.escape(emp_id)}) at the attendance "
             f"kiosk at {_html.escape(when)}.",
             "If this wasn't you, tell HR."])
    except Exception:
        app_log.error("Kiosk enrolment notice failed for %s", _mask_identifier(emp_id), exc_info=True)


@auth_bp.route("/api/employee/kiosk-enroll-face-verify", methods=["POST"])
@limiter.limit("10 per minute")
def api_kiosk_enroll_face_verify():
    """Public kiosk endpoint, step 1 of kiosk passkey enrolment: the face at
    the camera must match employee_id's photo on file. A QR scan or typed
    employee_id alone proves nothing about who is physically present -- and
    since there is no liveness check, neither does a face match on its own
    (a photo of a colleague passes). So a match only emails a one-time code
    to the employee's address on file; api_kiosk_enroll_code_verify takes
    that code and is what authorises /webauthn/registration-options."""
    employee_id = (request.form.get("employee_id") or "").strip().upper()
    face_photo = request.files.get("face_photo")
    if not employee_id:
        return jsonify({"ok": False, "msg": "employee_id required"}), 400
    if not face_photo:
        return jsonify({"ok": False, "msg": "Face photo required."}), 400
    if not _face_utils._face_recognition_available:
        # Checked before the lookup: the same for every ID.
        return jsonify({"ok": False, "msg": "Face recognition is currently unavailable on this server. "
                                            + _KIOSK_ASK_HR_MSG}), 503

    with _db() as (cursor, _conn):
        cursor.execute("SELECT face_image, email, name, fingerprint_credential_id FROM employees "
                       "WHERE employee_id=%s", (employee_id,))
        row = cursor.fetchone()
    if not row:
        return jsonify({"ok": False, "msg": _KIOSK_FACE_FAIL_MSG}), 401
    face_image, email, name, credential_id = row

    from utils.tenant_files import face_logs_dir
    ok, _why = verify_uploaded_face(employee_id, face_image, face_photo, face_logs_dir())
    if not ok:
        return jsonify({"ok": False, "msg": _KIOSK_FACE_FAIL_MSG}), 401
    # Past the face match only: who gets these answers already looks like
    # the employee, so they don't help anyone test which IDs exist.
    if credential_id:
        return jsonify({"ok": False, "msg": _WA_ALREADY_ENROLLED_MSG}), 409
    email = (email or "").strip()
    if "@" not in email:
        log_security_event("webauthn.kiosk_no_email", "Kiosk passkey enrolment refused: no email on file",
                           level="INFO", identifier=employee_id)
        return jsonify({"ok": False, "msg": _KIOSK_ASK_HR_MSG}), 403
    return _kiosk_send_code(employee_id, email, name)


@auth_bp.route("/api/employee/kiosk-enroll-code-verify", methods=["POST"])
@limiter.limit("10 per minute")
def api_kiosk_enroll_code_verify():
    """Public kiosk endpoint, step 2 of kiosk passkey enrolment: the code the
    face match emailed to the employee. Only the session that passed the
    face match can use it (its challenge id is in that session); every try
    counts, 5 wrong ones end the code, and it expires after
    KIOSK_ENROLL_CODE_TTL_SEC. The right code authorises one
    /webauthn/registration-options for that employee within
    KIOSK_FACE_VERIFY_WINDOW_SEC (_wa_authorize_enrollment)."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = request.form
    employee_id = str(data.get("employee_id") or "").strip().upper()
    code = str(data.get("code") or "").strip()
    if not employee_id or not code:
        return jsonify({"ok": False, "msg": "Employee ID and code required."}), 400
    challenge_id = session.get("wa_kiosk_code_challenge")
    if not challenge_id or session.get("wa_kiosk_code_emp_id") != employee_id:
        return jsonify({"ok": False, "restart": True, "msg": "Verify your face first to get a code."}), 401
    with _db() as (cursor, conn):
        verified = verify_challenge(cursor, challenge_id, code, (KIOSK_ENROLL_CODE_KIND,))
        still_open = verified is None and challenge_owner(cursor, challenge_id) is not None
        conn.commit()
        right = bool(verified) and verified[1] == employee_id
        (_forget_failures if right else _count_failure)(cursor, conn, _lockout_key(employee_id),
                                                        KIOSK_ENROLL_CODE_KIND)
    if not right:
        log_security_event("webauthn.kiosk_code_failed", "Kiosk passkey enrolment: wrong or expired code",
                           level="WARNING", identifier=employee_id)
        if still_open:
            return jsonify({"ok": False, "msg": "That code isn't right. Check the email and try again."}), 401
        _kiosk_clear_pending()
        return jsonify({"ok": False, "restart": True,
                        "msg": "This code has expired or had too many wrong tries. Start again for a new code."}), 401
    _kiosk_clear_pending()
    session["wa_face_verified_emp_id"] = employee_id
    session["wa_face_verified_at"] = time.time()
    return jsonify({"ok": True})


@auth_bp.route("/webauthn/registration-options", methods=["GET"])
def webauthn_registration_options():
    """Server-generated WebAuthn registration options with challenge stored in session."""
    if not _webauthn_available:
        return jsonify({"ok": False, "msg": "Fingerprint enrollment is not available on this server."}), 503
    try:
        emp_id = (request.args.get("emp_id") or session.get("employee_id") or "employee").strip().upper()
        emp_name = (request.args.get("name") or emp_id).strip()

        auth_err = _wa_authorize_enrollment(emp_id)
        if auth_err:
            return jsonify({"ok": False, "msg": auth_err}), 403
        # Authorized only by a kiosk face match + code (no admin or employee
        # login): that may enroll a first passkey, never replace one -- a
        # face match is weaker proof than the passkey it would overwrite,
        # and replacing it would silently lock the real employee out.
        is_admin = session.get("admin_logged_in") and session.get("admin_role") == "admin"
        if not is_admin and not session.get("employee_id") and _wa_has_credential(emp_id):
            return jsonify({"ok": False, "msg": _WA_ALREADY_ENROLLED_MSG}), 409
        # Single-use: a face match only ever authorizes the enrollment it was
        # taken for, never a second later request in the same session.
        session.pop("wa_face_verified_emp_id", None)
        session.pop("wa_face_verified_at", None)
        # The enrolment this starts was authorised at the kiosk: the
        # registration routes then tell the employee (_wa_kiosk_enrolled).
        via_kiosk = not session.get("admin_logged_in") and not session.get("employee_id")

        rp_id = _wa_rp_id()
        rp_err = _wa_check_rp_id(rp_id)
        if rp_err:
            return jsonify({"ok": False, "error": rp_err}), 422
        _reg_algs = [COSEAlgorithmIdentifier.ECDSA_SHA_256, COSEAlgorithmIdentifier.RSASSA_PKCS1_v1_5_SHA_256]
        options = webauthn.generate_registration_options(
            rp_id=rp_id,
            rp_name="Employee Attendance",
            user_id=emp_id.encode(),
            user_name=emp_id,
            user_display_name=emp_name,
            authenticator_selection=AuthenticatorSelectionCriteria(
                authenticator_attachment=AuthenticatorAttachment.PLATFORM,
                user_verification=UserVerificationRequirement.REQUIRED,
                resident_key=ResidentKeyRequirement.PREFERRED,
            ),
            supported_pub_key_algs=_reg_algs,
            attestation=AttestationConveyancePreference.NONE,
        )
        session["wa_reg_challenge"] = _wa_b64url_encode(options.challenge)
        session["wa_reg_emp_id"] = emp_id
        session["wa_reg_alg_ids"] = [a.value for a in _reg_algs]
        session["wa_reg_kiosk"] = via_kiosk
        return webauthn.options_to_json(options), 200, {"Content-Type": "application/json"}
    except Exception as exc:
        # Generic message to the client, full traceback server-side only --
        # matches every other route's error handling in this codebase;
        # this pair used to be the one place still echoing the raw
        # exception string (library-internal, but a verbose-error
        # inconsistency worth closing regardless).
        app_log.error("WebAuthn registration-options failed: %s", exc, exc_info=True)
        return jsonify({"ok": False, "error": "Could not start WebAuthn registration. Please try again."}), 500


def _wa_decoy_credential_id(emp_id):
    """A stable, fake credential id for an employee ID with no passkey (or
    no such employee), so the response looks the same either way and can't
    be used to enumerate employees (security review 2026-11-20)."""
    import hmac as _hmac
    import hashlib as _hashlib
    key = (app.secret_key or "").encode() if isinstance(app.secret_key, str) else (app.secret_key or b"")
    return _hmac.new(key, b"wa-decoy:" + emp_id.encode(), _hashlib.sha256).digest()[:32]


@auth_bp.route("/webauthn/authentication-options", methods=["GET"])
@limiter.limit("20 per minute")
def webauthn_authentication_options():
    """Server-generated WebAuthn authentication options with challenge stored in session."""
    if not _webauthn_available:
        return jsonify({"ok": False, "msg": "Fingerprint verification is not available on this server."}), 503
    try:
        emp_id = (request.args.get("emp_id") or "").strip().upper()
        rp_id = _wa_rp_id()
        rp_err = _wa_check_rp_id(rp_id)
        if rp_err:
            return jsonify({"ok": False, "error": rp_err}), 422

        allow_creds = []
        if emp_id:
            try:
                db = get_db_connection()
                cur = db.cursor(buffered=True)
                cur.execute("SELECT fingerprint_credential_id FROM employees WHERE employee_id=%s", (emp_id,))
                row = cur.fetchone()
                cur.close()
                db.close()
                if row and row[0]:
                    allow_creds = [PublicKeyCredentialDescriptor(
                        id=_wa_b64url_decode(row[0]), transports=[AuthenticatorTransport.INTERNAL]
                    )]
            except Exception as db_exc:
                app_log.warning("WebAuthn auth-options: DB lookup failed for emp=%s: %s", emp_id, db_exc)
            if not allow_creds:
                allow_creds = [PublicKeyCredentialDescriptor(
                    id=_wa_decoy_credential_id(emp_id), transports=[AuthenticatorTransport.INTERNAL]
                )]

        options = webauthn.generate_authentication_options(
            rp_id=rp_id, allow_credentials=allow_creds, user_verification=UserVerificationRequirement.REQUIRED,
        )
        session["wa_auth_challenge"] = _wa_b64url_encode(options.challenge)
        session["wa_auth_emp_id"] = emp_id
        return webauthn.options_to_json(options), 200, {"Content-Type": "application/json"}
    except Exception as exc:
        app_log.error("WebAuthn authentication-options failed: %s", exc, exc_info=True)
        return jsonify({"ok": False, "error": "Could not start WebAuthn authentication. Please try again."}), 500


@auth_bp.route("/api/employee/webauthn-verify-challenge", methods=["POST"])
def webauthn_verify_challenge():
    """
    Real server-side WebAuthn assertion verification: checks the ECDSA/RSA
    signature in the assertion against the employee's stored public key (not
    just the clientDataJSON fields, which are trivially forgeable on their
    own). On success, sets a short-lived, one-time, employee-bound session
    flag that /attendance and /api/employee/qr-face-checkin consume to allow
    the actual check-in -- this stops a verified fingerprint for employee A
    from being reused to check in as employee B.
    """
    if not _webauthn_available:
        return jsonify({"ok": False, "msg": "Fingerprint verification is not available on this server."}), 503
    data = request.get_json(force=True, silent=True) or {}
    emp_id = (data.get("emp_id") or session.get("wa_auth_emp_id") or "").strip().upper()
    credential = data.get("credential")
    challenge_b64 = session.get("wa_auth_challenge")

    if not credential or not challenge_b64:
        return jsonify({"ok": False, "msg": "Missing credential or challenge"}), 400

    try:
        db = get_db_connection()
        cur = db.cursor(buffered=True)

        if emp_id:
            # QR + Fingerprint mode: employee already identified by QR scan
            cur.execute(
                "SELECT employee_id, name, fingerprint_public_key, fingerprint_sign_count FROM employees WHERE employee_id=%s",
                (emp_id,)
            )
        else:
            # Passkey mode: employee is identified by the credential ID inside the assertion.
            # credential["id"] is the base64url credential ID the browser signed with.
            cred_id = (credential.get("id") or "") if isinstance(credential, dict) else ""
            if not cred_id:
                cur.close()
                db.close()
                return jsonify({"ok": False, "msg": "Missing credential ID"}), 400
            cur.execute(
                "SELECT employee_id, name, fingerprint_public_key, fingerprint_sign_count FROM employees WHERE fingerprint_credential_id=%s",
                (cred_id,)
            )

        row = cur.fetchone()
        if not row or not row[2]:
            cur.close()
            db.close()
            return jsonify({"ok": False, "msg": "No passkey enrolled. Please enrol from the employee portal."}), 401

        emp_id = row[0]
        emp_name = row[1] or emp_id
        stored_pubkey = base64.b64decode(row[2])
        stored_sign_count = int(row[3] or 0)

        verified = webauthn.verify_authentication_response(
            credential=credential,
            expected_challenge=_wa_b64url_decode(challenge_b64),
            expected_rp_id=_wa_rp_id(),
            expected_origin=_wa_origins(),
            credential_public_key=stored_pubkey,
            # Per W3C WebAuthn §7.2 step 21: pass the stored count so py_webauthn
            # can reject a cloned credential (new ≤ stored when stored > 0).
            # Authenticators that never increment (Windows Hello, Touch ID) always
            # return 0, so stored stays 0 and the check is skipped automatically.
            credential_current_sign_count=stored_sign_count,
        )
    except Exception as e:
        try:
            cur.close()
            db.close()
        except Exception as _close_exc:
            app_log.debug("WebAuthn auth failure cleanup (cursor/db close) also failed: %s", _close_exc)
        app_log.warning("WebAuthn authentication verification failed for emp_id=%s: %s",
                        emp_id or "(passkey mode)", e, exc_info=True)
        return jsonify({"ok": False, "msg": "Verification failed. Please try again."}), 401

    session.pop("wa_auth_challenge", None)
    session.pop("wa_auth_emp_id", None)

    # Persisting the new sign count is best-effort bookkeeping (anti-clone
    # detection) -- a failure here doesn't invalidate a verification that
    # already succeeded above, so it's swallowed rather than failing the
    # whole request. Reuses the connection from the SELECT above instead of
    # opening a second one.
    try:
        cur.execute(
            "UPDATE employees SET fingerprint_sign_count=%s WHERE employee_id=%s",
            (verified.new_sign_count, emp_id)
        )
        db.commit()
    except Exception as exc:
        app_log.warning("Persisting WebAuthn sign_count failed for %s (anti-clone bookkeeping degraded): %s",
                        emp_id, exc, exc_info=True)
    finally:
        cur.close()
        db.close()

    session["wa_fp_verified_emp_id"] = emp_id
    session["wa_fp_verified_at"] = time.time()
    return jsonify({"ok": True, "emp_id": emp_id, "name": emp_name})


@auth_bp.route("/api/employee/webauthn-register", methods=["POST"])
@limiter.limit("10 per minute")
def webauthn_register():
    """Save a WebAuthn credential after successful enrollment. Requires active employee session."""
    # Use session employee_id; fall back to wa_reg_emp_id stored when options were generated.
    # Both values live in the same signed session cookie, so this is equivalent security.
    emp_id = session.get("employee_id") or session.get("wa_reg_emp_id")
    if not emp_id:
        return jsonify({"ok": False, "msg": "Session expired -- please log in again"}), 401
    data = request.get_json(force=True, silent=True) or {}
    credential = data.get("credential")
    challenge_b64 = session.get("wa_reg_challenge")
    if not challenge_b64:
        return jsonify({"ok": False, "msg": "Enrollment session expired -- please start again"}), 401
    try:
        db = get_db_connection()
        cursor = db.cursor(buffered=True)
        ok, err = _wa_verify_and_store_registration(emp_id, credential, challenge_b64, cursor, db)
        cursor.close()
        db.close()
    except Exception:
        app_log.error("WebAuthn registration endpoint failed", exc_info=True)
        return jsonify({"ok": False, "msg": "WebAuthn registration failed. Please try again."}), 500
    session.pop("wa_reg_challenge", None)
    session.pop("wa_reg_emp_id", None)
    session.pop("wa_reg_alg_ids", None)
    if not ok:
        return jsonify({"ok": False, "msg": err}), 401
    _wa_kiosk_enrolled(emp_id)
    return jsonify({"ok": True})


@auth_bp.route("/api/employee/webauthn-unenroll", methods=["POST"])
@limiter.limit("10 per minute")
def webauthn_unenroll():
    """Remove the stored WebAuthn credential for the logged-in employee (or a
    role-holder's own credential, from my_workspace.html -- no session swap
    involved, see self_service_emp_id())."""
    emp_id = self_service_emp_id()
    if not emp_id:
        return jsonify({"ok": False, "msg": "Not logged in"}), 401
    try:
        db = get_db_connection()
        cursor = db.cursor(buffered=True)
        cursor.execute(
            "UPDATE employees SET fingerprint_credential_id=NULL, fingerprint_public_key=NULL, "
            "fingerprint_sign_count=0 WHERE employee_id=%s",
            (emp_id,)
        )
        db.commit()
        cursor.close()
        db.close()
        return jsonify({"ok": True})
    except Exception:
        app_log.error("WebAuthn unenroll failed", exc_info=True)
        return jsonify({"ok": False, "msg": "Failed to remove credential. Please try again."}), 500


@auth_bp.route("/api/employee/<emp_id>/webauthn-credential", methods=["GET"])
@limiter.limit("30 per minute")
@session_or_bearer_required()
@data_cache("auth")
def get_employee_webauthn_credential(emp_id):
    """Return the stored WebAuthn credential_id -- for a signed-in admin or
    employee (session or app token; the kiosk uses an admin token)."""
    from flask import g as _g
    emp_id = emp_id.strip().upper()
    # Employees (session- or token-based) may only retrieve their own
    # credential; admins and admin-type Bearer tokens can retrieve any.
    # The token path once skipped this binding and leaked other employees'
    # credential IDs; the guard is now the standard decorator (audit P2).
    if _g.auth_kind != "admin" and str(_g.auth_identity).upper() != emp_id:
        return jsonify({"ok": False, "msg": "Unauthorized"}), 403
    try:
        db = get_db_connection()
        cursor = db.cursor(buffered=True)
        cursor.execute(
            "SELECT fingerprint_credential_id FROM employees WHERE employee_id=%s LIMIT 1",
            (emp_id,)
        )
        row = cursor.fetchone()
        cursor.close()
        db.close()
        return jsonify({"ok": True, "credential_id": row[0] if row else None})
    except Exception:
        return jsonify({"ok": True, "credential_id": None})


@auth_bp.route("/api/employee/webauthn-register-kiosk", methods=["POST"])
@limiter.limit("5 per minute")
def webauthn_register_kiosk():
    """Enrol a passkey from the attendance kiosk. No employee session required."""
    if not _webauthn_available:
        return jsonify({"ok": False, "msg": "Fingerprint enrollment is not available on this server."}), 503
    data = request.get_json(force=True, silent=True) or {}
    emp_id = (data.get("emp_id") or "").strip().upper()
    credential = data.get("credential")
    challenge_b64 = session.get("wa_reg_challenge")
    if not emp_id:
        return jsonify({"ok": False, "msg": "Employee ID required"}), 400
    if not challenge_b64:
        app_log.warning("WebAuthn kiosk enrolment: no challenge in session for emp=%s", emp_id)
        return jsonify({"ok": False, "msg": "Session expired -- please refresh the page and try again"}), 400
    if session.get("wa_reg_emp_id", "").upper() != emp_id:
        app_log.warning("WebAuthn kiosk: emp_id mismatch -- session=%s post=%s",
                        session.get("wa_reg_emp_id"), emp_id)
        return jsonify({"ok": False, "msg": "Employee ID mismatch. Please restart enrollment."}), 403
    try:
        db = get_db_connection()
        cursor = db.cursor(buffered=True)
        cursor.execute("SELECT employee_id FROM employees WHERE employee_id=%s", (emp_id,))
        if not cursor.fetchone():
            cursor.close()
            db.close()
            return jsonify({"ok": False, "msg": "Employee ID not found"}), 404
        ok, err = _wa_verify_and_store_registration(emp_id, credential, challenge_b64, cursor, db)
        cursor.close()
        db.close()
    except Exception as exc:
        app_log.error("WebAuthn kiosk registration unexpected error: %s", exc, exc_info=True)
        return jsonify({"ok": False, "msg": "Registration failed. Please try again."}), 500
    session.pop("wa_reg_challenge", None)
    session.pop("wa_reg_alg_ids", None)
    if not ok:
        return jsonify({"ok": False, "msg": err}), 400
    app_log.info("WebAuthn kiosk enrolment: emp_id=%s", emp_id)
    _wa_kiosk_enrolled(emp_id)
    return jsonify({"ok": True})


@auth_bp.route("/api/admin/employee/<emp_id>/reset-fingerprint", methods=["POST"])
@role_required("admin")
def admin_reset_employee_fingerprint(emp_id):
    """Admin: clear a specific employee's WebAuthn credential so they can re-enroll on a new device."""
    emp_id = emp_id.strip().upper()
    try:
        db = get_db_connection()
        cursor = db.cursor(buffered=True)
        cursor.execute(
            "UPDATE employees SET fingerprint_credential_id=NULL, fingerprint_public_key=NULL, "
            "fingerprint_sign_count=0 WHERE employee_id=%s",
            (emp_id,)
        )
        db.commit()
        affected = cursor.rowcount
        cursor.close()
        db.close()
        if affected == 0:
            return jsonify({"ok": False, "msg": "Employee not found"}), 404
        _audit("admin_reset_fingerprint", "employees", emp_id)
        return jsonify({"ok": True})
    except Exception:
        app_log.error("Failed to reset employee fingerprint", exc_info=True)
        return jsonify({"ok": False, "msg": "Failed to reset fingerprint. Please try again."}), 500


@auth_bp.route("/api/employee/mobile-biometric-nonce", methods=["POST"])
@limiter.limit("10 per minute")
@employee_api_required
def api_mobile_biometric_nonce():
    """Mobile app calls this (with its employee Bearer token) right before
    prompting the device's local biometric/PIN check. The returned nonce
    must be echoed back to /mobile-biometric-attest within 60s."""
    nonce = _mobile_biometric_issue_nonce(g.api_emp_id)
    return jsonify({"ok": True, "nonce": nonce})


@auth_bp.route("/api/employee/mobile-biometric-attest", methods=["POST"])
@limiter.limit("10 per minute")
@employee_api_required
def api_mobile_biometric_attest():
    """Mobile app calls this immediately after a successful local
    LocalAuthentication.authenticateAsync(), turning that local-only signal
    into a server-side, employee-bound, single-use, time-boxed proof that
    /api/employee/qr-face-checkin will accept for fingerprint combos."""
    data = request.get_json(force=True, silent=True) or {}
    nonce = (data.get("nonce") or "").strip()
    ok, err = _mobile_biometric_attest(g.api_emp_id, nonce)
    if not ok:
        return jsonify({"ok": False, "msg": err}), 401
    return jsonify({"ok": True})


@auth_bp.route("/admin/step-up-mfa", methods=["GET", "POST"])
@limiter.limit("5 per minute", methods=["POST"])
def step_up_mfa():
    """Step-Up MFA challenge: a fresh TOTP re-check before a high-privilege
    action, on top of (not instead of) the admin session already
    established at login."""
    username = session.get("admin_username")
    if not username:
        return redirect(tpath("/login"))

    if request.method == "POST":
        totp_code = request.form.get("totp_code", "").strip()
        if totp_locked(username):
            return render_template("step_up_mfa.html", error=TOTP_LOCKED_MSG)
        # require_enabled=True: a secret that was generated but never
        # confirmed (enrollment abandoned) must not satisfy a step-up.
        valid = verify_totp_code(username, totp_code, require_enabled=True)

        if valid:
            session["_step_up_mfa_verified_at"] = time.time()
            target_url = _safe_redirect(session.pop("_step_up_target_url", "") or "", "/admin")
            log_security_event(
                "mfa.step_up_success",
                "Step-Up MFA verified successfully",
                level="INFO",
                identifier=username
            )
            return redirect(target_url)

        return render_template("step_up_mfa.html", error="Invalid MFA verification code.")

    return render_template("step_up_mfa.html")
