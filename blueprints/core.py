# -*- coding: utf-8 -*-
"""Core blueprint -- home page, CSP reporting + browser error reporting, session-risk stream, security
lockout, and the simpler token-based REST API layer (/api/login,
/api/dashboard, /api/holidays and their /api/employee/* equivalents) -- the
last routes drained out of app.py, which now holds only shared setup
(init_db, error handlers, before/after_request hooks, template filters)."""
import time
import secrets
from datetime import date
from flask import Blueprint, request, session, jsonify, render_template, redirect, Response, g, current_app, flash
from extensions import limiter, app_log, log_security_event
from database import get_db_connection, transaction
from utils.auth import (
    admin_required,
    api_required, api_require_access, api_role_required, HR_ROLE, check_password_hash, generate_password_hash, password_needs_rehash, _hash_token,
    _check_login_lockout, _record_login_failure, _clear_login_failures,
    validate_new_password, own_company_name, dummy_password_check, _mask_identifier, stamp_password_version,
    turnstile_enabled, _TURNSTILE_SITE_KEY, employment_ended_on, access_ended_message,
)
from utils.login_otp import issue_challenge, verify_challenge
from utils.totp import send_mfa_login_email
from utils.helpers import (
    _db, get_auth_config, validate_employee_email_domain,
    get_pending_counts, tpath, add_employee_seat_cap_check,
    get_company_settings, _safe_app_url, company_today, encrypt_contact, csp_nonce_attr,
    admin_actor, can_access,
)
from utils.plan_limits import get_tenant_employee_count, calculate_price, format_price_inr, get_billing_snapshot
from utils.email_utils import public_contact_email
from utils.billing_notices import notify_employee_added
from utils.session_risk import is_session_compromised, ensure_session_id
from utils.session_cutoff import issued_before_cutoff_sql
from utils.data_cache import data_cache

core_bp = Blueprint("core", __name__)

# Web-only pages the mobile app is allowed to bridge a WebView into (see
# api_mobile_web_session_link()/mobile_bridge_login() below) -- deliberately
# a closed allowlist rather than an arbitrary caller-supplied path, since
# redeeming a bridge token creates a real admin session with no further
# authorization check of its own. Add a path here (and to the mobile app's
# own allowed targets) the next time a web-only feature needs this same
# WebView-bridge treatment; nothing else needs to change in this pair of
# routes.
_BRIDGE_DEFAULT_TARGET = "/settings/seats"
_BRIDGE_TARGET_ALLOWLIST = {"/settings/seats"}


# ── Frontend (browser-side) telemetry ────────────────────────────────────────
# Everything a browser tells us is attacker-controlled: any visitor can POST
# here. So it is size-capped, rate-limited, stripped of control characters,
# stored ONLY as structured fields (never in the event message), capped at
# WARNING (an ERROR would page the alert webhook, letting anyone spam it), and
# must be escaped by whatever displays it.
_FRONTEND_MAX_BODY = 8 * 1024
_CLIENT_LOG_TYPES = {
    "js_error": "WARNING",
    "unhandled_rejection": "WARNING",
    "resource_error": "INFO",
}


def _clip(value, limit):
    """str(value) with control characters removed and length capped."""
    text = "" if value is None else str(value)
    return "".join(ch for ch in text if ch >= " " and ch != chr(127))[:limit]


def _no_query(value, limit):
    """A URL/path with any query string or fragment removed (they can carry secrets)."""
    return _clip(value, limit).split("?", 1)[0].split("#", 1)[0]


def _page_path(value):
    """A same-origin page path only -- never a query string or fragment, which
    can carry reset tokens or other secrets."""
    path = _no_query(value, 300)
    if "://" in path:
        path = "/" + path.split("://", 1)[1].split("/", 1)[-1]
    return path if path.startswith("/") else "/" + path


def _record_frontend_event(subtype, level, **fields):
    who = session.get("platform_admin_username") or session.get("admin_username") or session.get("employee_id")
    log_security_event(f"frontend.{subtype}", f"Browser reported: {subtype.replace('_', ' ')}",
                       level=level, identifier=who, **fields)


def _csp_violations(payload):
    """Normalise both report formats browsers send: the legacy
    {"csp-report": {...}} object and the Reporting API's [{"type":
    "csp-violation", "body": {...}}] list."""
    if isinstance(payload, list):
        for item in payload[:5]:
            if isinstance(item, dict) and isinstance(item.get("body"), dict):
                yield item["body"], {"blocked-uri": "blockedURL", "violated-directive": "effectiveDirective",
                                     "document-uri": "documentURL", "source-file": "sourceFile",
                                     "line-number": "lineNumber"}
    elif isinstance(payload, dict):
        body = payload.get("csp-report", payload)
        if isinstance(body, dict):
            yield body, {}


@core_bp.route("/csp-report", methods=["POST"])
@limiter.limit("60 per minute")
def csp_report():
    """Receives Content-Security-Policy violation reports from browsers and
    records them as frontend.csp_violation security events."""
    if (request.content_length or 0) > _FRONTEND_MAX_BODY:
        return "", 204
    try:
        payload = request.get_json(force=True, silent=True)
        for body, alias in _csp_violations(payload):
            def get(key):
                return body.get(key) if key in body else body.get(alias.get(key, key))
            _record_frontend_event(
                "csp_violation", "WARNING",
                directive=_clip(get("violated-directive"), 80),
                blocked_uri=_no_query(get("blocked-uri"), 200),
                page=_page_path(get("document-uri")),
                source_file=_no_query(get("source-file"), 200),
                line=_clip(get("line-number"), 10),
            )
    except Exception as exc:
        app_log.debug("Malformed CSP violation report: %s", exc)
    return "", 204


@core_bp.route("/api/client-log", methods=["POST"])
@limiter.limit("30 per minute")
def client_log():
    """Sink for the small reporter injected into every page (app.py's
    _CLIENT_LOG_SCRIPT): uncaught JS errors, unhandled promise rejections
    and failed resource loads."""
    if (request.content_length or 0) > _FRONTEND_MAX_BODY:
        return "", 204
    data = request.get_json(force=True, silent=True)
    kind = data.get("type") if isinstance(data, dict) else None
    if isinstance(kind, str) and kind in _CLIENT_LOG_TYPES:
        _record_frontend_event(
            kind, _CLIENT_LOG_TYPES[kind],
            detail=_clip(data.get("message"), 300),
            page=_page_path(data.get("page")),
            source_file=_no_query(data.get("source"), 200),
            line=_clip(data.get("line"), 10),
            user_agent=_clip(request.headers.get("User-Agent"), 120),
        )
    return "", 204


@core_bp.route("/")
def home():
    # Always show the marketing landing page at "/", regardless of tenant
    # or session state -- logged-in admins/employees and tenant-slug
    # visits used to be auto-redirected straight to their portal/login;
    # now everyone lands here first and clicks through themselves.
    from utils.plan_limits import get_per_employee_paise
    # Page views are counted by blueprints/seo.py for every public page.
    # The page's company-registration form (POST /create_org) comes back
    # here with ?registration=failed when its submission is rejected. Only
    # then does this page show flashes, and only "error" ones -- same rule
    # as org.py's create_org_page(): every other flash queued in this
    # cookie belongs to some other page and is left for it.
    registration_failed = request.args.get("registration") == "failed"
    if registration_failed and session.get("_flashes"):
        session["_flashes"] = [f for f in session["_flashes"] if f[0] == "error"]
    return render_template(
        "landing.html",
        per_employee_paise=get_per_employee_paise(),
        registration_failed=registration_failed,
        show_captcha=turnstile_enabled(),
        turnstile_site_key=_TURNSTILE_SITE_KEY,
        support_email=public_contact_email(),
    )


@core_bp.route("/checkin")
def checkin_page():
    """The QR/PIN/face/fingerprint check-in kiosk -- previously served at
    site root ("/") before that was handed over to the platform admin
    login. No auth required: this is the public kiosk screen a company's
    own employees check in from."""
    return render_template("index.html", auth_cfg=get_auth_config())


# How long an open tab waits before asking /api/session/risk-stream again.
_RISK_STREAM_RETRY_MS = 15000


@core_bp.route("/api/session/risk-stream")
def session_risk_stream():
    """Server-Sent Events endpoint that tells an already-open browser tab its
    session was marked compromised, instead of it waiting for its next click.

    This is enforcement's UX layer, not enforcement itself -- the actual
    kill switch is _reject_if_compromised() in utils/auth.py, checked on
    every authenticated request regardless of whether this stream is even
    connected. A client that never opens this connection, or ignores every
    message it sends, still gets rejected on its very next request.

    Answers immediately with the current state and closes; the `retry:`
    field makes the browser's EventSource reconnect after
    _RISK_STREAM_RETRY_MS. It used to hold the request for ~20 s of 2 s
    checks, and since every authenticated page opens this stream, each
    open tab permanently occupied one of the server's few gthread worker
    threads (QA SCALE-08).
    """
    if not session.get("admin_logged_in") and not session.get("employee_id"):
        return jsonify({"ok": False, "msg": "Not authenticated"}), 401
    sid = session.get("_sid")
    if not sid:
        return jsonify({"ok": False, "msg": "No active session to monitor"}), 400
    event = "compromised" if is_session_compromised(sid) else "ping"
    return Response(
        f"retry: {_RISK_STREAM_RETRY_MS}\nevent: {event}\ndata: {{}}\n\n",
        mimetype="text/event-stream",
        # Cache-Control: no-store comes from app_setup/cache_control.py.
        headers={"X-Accel-Buffering": "no"},
    )


@core_bp.route("/security_lockout")
def security_lockout():
    """Hard-locked landing page for a force-terminated session. Not behind
    any auth decorator on purpose -- the session that lands here has
    already been session.clear()'d by _reject_if_compromised()."""
    return render_template("security_lockout.html"), 403


@core_bp.route("/api/login", methods=["POST"])
@limiter.limit("5 per minute")
@limiter.limit("20 per hour")
def api_login():
    """Step 1 of the mobile admin login. Same rules as the web /login:
    per-account lockout, generic errors, and -- when MANDATORY_LOGIN_MFA is
    on -- no token at all until the emailed code is verified at
    /api/login/verify. The response then carries only an opaque
    challenge_id; the code itself goes to the account's email."""
    data = request.get_json(silent=True) or {}
    return _api_admin_login(str(data.get("username") or ""), str(data.get("password") or ""))


def _api_admin_login(username, password):
    """The body of /api/login, shared with /api/signin."""
    if "\x00" in username or "\x00" in password or not username or not password:
        return jsonify({"ok": False, "msg": "Invalid credentials"}), 401
    locked, _until = _check_login_lockout(username)
    if locked:
        return jsonify({"ok": False, "msg": "Too many failed attempts. Try again later."}), 429
    with _db() as (cursor, _conn):
        # role + is_active added: this never checked either before, so a
        # terminated HR account (blueprints/admin_views.py's
        # api_hr_accounts_set_status_bearer -- the very deactivate action
        # the mobile HR Accounts screen now exposes) could still log in on
        # mobile after being deactivated, and the client had no way to
        # know it was talking to an HR account rather than an admin one
        # (mobile/src/store/AuthContext.js's user.role has always been a
        # hardcoded 'admin' for any successful admin-panel login).
        cursor.execute(
            "SELECT password, COALESCE(role,'admin'), COALESCE(is_active,1), email FROM admin_users WHERE username=%s",
            (username,)
        )
        row = cursor.fetchone()
        # A company's sign-up admin logs in with their email, stored
        # lowercase -- same fallback as the web login (auth.admin_login).
        if not row and "@" in username and username != username.lower():
            cursor.execute(
                "SELECT password, COALESCE(role,'admin'), COALESCE(is_active,1), email FROM admin_users "
                "WHERE username=%s", (username.lower(),)
            )
            row = cursor.fetchone()
            if row:
                username = username.lower()
    if not row:
        dummy_password_check(password)  # equal timing for unknown usernames
    if not row or not check_password_hash(row[0], password) or not row[2]:
        # Deactivated accounts get the same generic answer as a wrong
        # password, so this endpoint can't be used to probe account state.
        _record_login_failure(username)
        return jsonify({"ok": False, "msg": "Invalid credentials"}), 401
    _clear_login_failures(username)
    # An HR/manager employee's admin account is named after their employee
    # ID: it ends with their employment too.
    ended_on = employment_ended_on(username)
    if ended_on:
        return jsonify({"ok": False, "access_ended": True, "msg": access_ended_message(ended_on)}), 403
    return _admin_token_or_challenge(username, row[1], row[3])


def _admin_token_or_challenge(username, role, email):
    """An admin-tier account whose password just checked out: its token,
    or -- with MANDATORY_LOGIN_MFA -- an emailed-code challenge that
    /api/login/verify exchanges for the token."""
    if not current_app.config["MANDATORY_LOGIN_MFA"]:
        token = _issue_admin_api_token(username, mfa_verified=False)
        return jsonify({"ok": True, "token": token, "username": username, "role": role})

    if not email:
        log_security_event("auth.mfa_email_missing", "Account has no email on file for login MFA delivery",
                           level="ERROR", identifier=_mask_identifier(username))
        _record_login_failure(username)
        return jsonify({"ok": False, "msg": "Invalid credentials"}), 401
    with _db() as (cursor, conn):
        challenge_id, otp_code = issue_challenge(cursor, "admin_api", username, _API_MFA_TTL_SEC)
        conn.commit()
    send_mfa_login_email(email, username, "Administrator", "", otp_code)
    return jsonify({"ok": True, "mfa_required": True, "challenge_id": challenge_id})


_API_MFA_TTL_SEC = 300


def _issue_admin_api_token(username, mfa_verified):
    token = secrets.token_hex(32)
    with _db() as (cursor, conn):
        cursor.execute(
            "INSERT INTO api_tokens (token, token_type, identity, expires_at, mfa_verified) "
            "VALUES (%s, 'admin', %s, NOW() + INTERVAL '24 hours', %s)",
            (_hash_token(token), username, 1 if mfa_verified else 0)
        )
        conn.commit()
    return token


@core_bp.route("/api/login/verify", methods=["POST"])
@limiter.limit("10 per minute")
@limiter.limit("40 per hour")
def api_login_verify():
    """Step 2 of the mobile login, admin and employee alike: exchanges the
    challenge_id from /api/login, /api/employee/login or /api/signin plus
    the emailed code for a Bearer token. The challenge is single-use,
    expires after 5 minutes and is burned after 5 wrong codes
    (utils/login_otp.py). Tokens minted here are marked mfa_verified, which
    is what /api/mobile/web_session_link requires. The answer says which
    account it signed in to ("account": "admin" | "employee"), as
    /api/signin's does."""
    data = request.get_json(silent=True) or {}
    challenge_id = str(data.get("challenge_id") or "")
    submitted = str(data.get("otp_code") or "")
    with _db() as (cursor, conn):
        verified = verify_challenge(cursor, challenge_id, submitted, ("admin_api", _EMPLOYEE_API_MFA_KIND))
        conn.commit()
    if not verified:
        log_security_event("auth.mfa_failure", "Invalid mobile login MFA code", level="WARNING")
        return jsonify({"ok": False, "msg": "Invalid or expired code"}), 401
    kind, username = verified
    if kind == _EMPLOYEE_API_MFA_KIND:
        return _finish_employee_api_login(username)
    with _db() as (cursor, _conn):
        cursor.execute(
            "SELECT COALESCE(role,'admin'), COALESCE(is_active,1) FROM admin_users WHERE username=%s",
            (username,)
        )
        row = cursor.fetchone()
    if not row or not row[1]:
        return jsonify({"ok": False, "msg": "Invalid or expired code"}), 401
    token = _issue_admin_api_token(username, mfa_verified=True)
    log_security_event("auth.admin_login_success", "Admin mobile login completed with emailed code",
                       level="INFO", identifier=_mask_identifier(username), channel="mobile_api")
    return jsonify({"ok": True, "token": token, "username": username, "role": row[0], "account": "admin"})


@core_bp.route("/api/admin/me", methods=["GET"])
@api_required
@data_cache("core")
def api_admin_me():
    """The signed-in admin's own employee profile, if any: what the app's
    "Me" tab needs (utils/own_profile.py). Asked on each app focus rather
    than carried in the login answer, so a profile made on the website
    shows up without signing in again. Only the owner admin has one; HR
    and manager logins already are employees and get null here.

    Also carries the sign-in's Roles & Access levels ({module: none|view|
    edit}) and whether it is limited to its own team, so the app shows the
    same buttons the website's menus do for that role. The server still
    checks every request; this only hides what would be refused."""
    from utils.own_profile import OWNER_ROLE, linked_employee_id
    from utils.helpers.rbac import RBAC_MODULES, can_access
    from utils.helpers.scoping import team_scope_active
    with _db() as (cursor, _conn):
        cursor.execute("SELECT COALESCE(role,'admin') FROM admin_users WHERE username=%s", (g.api_user,))
        row = cursor.fetchone()
        role = row[0] if row else None
        emp_id = linked_employee_id(cursor, g.api_user) if role == OWNER_ROLE else None
        name = None
        if emp_id:
            cursor.execute("SELECT name FROM employees WHERE employee_id=%s", (emp_id,))
            name_row = cursor.fetchone()
            name = name_row[0] if name_row else None
    access = {}
    if role:
        for module in RBAC_MODULES:
            if can_access(module, "edit", role=role):
                access[module] = "edit"
            elif can_access(module, "view", role=role):
                access[module] = "view"
            else:
                access[module] = "none"
    return jsonify({"ok": True, "linked_employee_id": emp_id, "name": name,
                    "role": role, "access": access, "team_scope": bool(role) and team_scope_active()})


def _end_app_sign_in():
    """Ends the app sign-in whose Bearer token came with this request. When
    the app also sends its device's push token, that device stops getting
    the signed-out account's notifications (payslips, leave decisions, HR
    alerts): before, the push_tokens row outlived the sign-out (security
    review 2026-12-15). Only a row the signed-out account owns is removed,
    so a token can't be used to unregister someone else's phone."""
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return
    push_token = str((request.get_json(silent=True) or {}).get("expo_push_token") or "").strip()
    with _db() as (cursor, conn):
        cursor.execute("DELETE FROM api_tokens WHERE token=%s RETURNING identity, token_type",
                       (_hash_token(auth[7:]),))
        row = cursor.fetchone()
        if row and push_token:
            owner_type = "employee" if row[1] == "employee" else "admin"
            cursor.execute("DELETE FROM push_tokens WHERE expo_push_token=%s AND owner_type=%s AND owner_id=%s",
                           (push_token, owner_type, row[0]))
        conn.commit()


@core_bp.route("/api/logout", methods=["POST"])
def api_logout():
    _end_app_sign_in()
    return jsonify({"ok": True})


@core_bp.route("/api/dashboard", methods=["GET"])
@api_required
@data_cache("core")
def api_dashboard():
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    today = company_today()

    # The same counts as the website's dashboard cards (today_counts: team
    # scope, "late" = late or half-day login), so the two never disagree.
    from blueprints.admin_views.dashboard import pending_overtime, today_counts
    from utils.helpers import describe_audit_detail, hr_scope_column
    _username, _role = admin_actor()

    def _allowed(module):
        return bool(_role and can_access(module, role=_role))

    total, present, late = today_counts(cursor, today, None)
    _hr, _hr_args = hr_scope_column(alias="e")
    cursor.execute(f"""
        SELECT e.employee_id, e.name, a.login_time, a.logout_time, a.status,
               a.logout_status, a.attendance_type
        FROM employees e
        LEFT JOIN attendance a ON e.employee_id=a.employee_id AND a.date=%s
        WHERE 1=1 {_hr}
        ORDER BY e.name
    """, (today,) + _hr_args)  # nosec B608 -- fixed scope fragment, values bound
    rows = cursor.fetchall()
    # Who checked in today is Attendance data: a role without that module
    # gets the rest of the dashboard, and no attendance (the app shows 0).
    if not _allowed("attendance"):
        present = late = None
        rows = []
    today_rows = [
        {
            "employee_id": r[0], "name": r[1],
            "login_time": str(r[2]) if r[2] else None,
            "logout_time": str(r[3]) if r[3] else None,
            "login_status": r[4], "logout_status": r[5], "attendance_type": r[6],
        }
        for r in rows
    ]
    on_leave = None
    if _allowed("leaves"):
        cursor.execute(f"""
            SELECT COUNT(DISTINCT lr.employee_id) FROM leave_requests lr
            JOIN employees e ON e.employee_id = lr.employee_id
            WHERE lr.leave_date=%s AND lr.status='Approved' {_hr}
        """, (today,) + _hr_args)  # nosec B608 -- fixed scope fragment, values bound
        on_leave = int(cursor.fetchone()[0])
    pending_ot = pending_overtime(cursor) if _allowed("overtime") else None
    # The website's Activity Log (audit_logs) is the owner admin's page
    # (role_required("admin")); the app's Recent Activity follows suit.
    recent_activities = []
    if _role == "admin":
        try:
            cursor.execute("SELECT id, actor, action, target_id, detail, created_at FROM audit_logs "
                           "ORDER BY created_at DESC LIMIT 20")
            recent_activities = [
                {"id": str(r[0]), "title": (r[2] or "").replace("_", " ").replace(".", " ").strip().capitalize(),
                 "description": describe_audit_detail(r[4]) or (f"{r[1]} -> {r[3]}" if r[3] else r[1]),
                 "actor": r[1], "time": r[5].strftime("%d %b, %I:%M %p") if r[5] else ""}
                for r in cursor.fetchall()
            ]
        except Exception:
            db.rollback()
            recent_activities = []
    pending_leaves, pending_resignations, pending_tickets = get_pending_counts()
    cursor.execute("SELECT COUNT(*) FROM notifications WHERE recipient_type='admin' AND is_read=FALSE")
    unread_notifications = cursor.fetchone()[0]
    cursor.execute("SELECT COALESCE(company_name, '') FROM company_settings LIMIT 1")
    co_row = cursor.fetchone()
    company_name = co_row[0] if co_row else ""
    # The app dashboard's Announcements card: company-wide ones only -- this
    # endpoint also serves HR and manager accounts, and a private
    # announcement is meant for its one employee.
    cursor.execute(
        "SELECT id, title, content, priority, created_at FROM announcements "
        "WHERE COALESCE(visibility, 'public')='public' ORDER BY created_at DESC LIMIT 10"
    )
    announcements = [
        {"id": str(r[0]), "title": r[1], "message": r[2], "priority": r[3],
         "date": r[4].strftime("%d %b") if r[4] else ""}
        for r in cursor.fetchall()
    ]
    cursor.close()
    db.close()

    return jsonify({
        "ok": True, "total": total, "present": present,
        "absent": None if present is None else total - present, "late": late,
        "today": today.strftime("%d %b %Y"), "today_rows": today_rows,
        "pending_leaves": pending_leaves, "pending_resignations": pending_resignations,
        "pending_tickets": pending_tickets, "unread_notifications": unread_notifications,
        "company_name": company_name, "announcements": announcements,
        "on_leave": on_leave, "pending_ot": pending_ot, "recent_activities": recent_activities,
    })


@core_bp.route("/api/billing_status", methods=["GET"])
@api_required
@data_cache("core")
def api_billing_status():
    """Mobile equivalent of the web's employee-count/seat-limit banner
    (templates/employees.html) and Settings -> Billing
    (templates/settings/_fin_billing.html) -- same underlying data, same tables,
    just JSON instead of server-rendered HTML."""
    co = get_company_settings()
    employee_count = get_tenant_employee_count(g.tenant_db)

    snapshot = get_billing_snapshot(g.tenant_db)
    auto_debit_status = None
    if snapshot["auto_debit"]:
        ad = snapshot["auto_debit"]
        auto_debit_status = {
            "status": ad["status"], "quantity_synced": ad["quantity_synced"],
            "activated_at": ad["activated_at"].isoformat() if ad["activated_at"] else None,
        }
    invoices = [
        {
            "billing_period": inv["billing_period"].isoformat() if inv["billing_period"] else None,
            "employee_count": inv["employee_count"],
            "amount_display": format_price_inr(inv["amount_paise"]), "status": inv["status"],
            "created_at": inv["created_at"].isoformat() if inv["created_at"] else None,
        }
        for inv in snapshot["invoices"]
    ]

    return jsonify({
        "ok": True,
        "employee_count": employee_count,
        "paid_employee_slots": co.get("paid_employee_slots"),
        "monthly_bill_display": format_price_inr(calculate_price(employee_count)),
        "auto_debit": auto_debit_status,
        "invoices": invoices,
    })


@core_bp.route("/api/mobile/web_session_link", methods=["POST"])
@api_required
@limiter.limit("10 per minute")
def api_mobile_web_session_link():
    """Bridges the mobile app's Bearer-token session into a one-time,
    short-lived link that establishes a normal session-cookie admin login
    when opened -- lets the mobile app open a web-only page (currently just
    /settings/seats, for Razorpay Checkout on seat top-ups/auto-debit
    enrollment) in an in-app WebView without reimplementing that UI
    natively. Accepts an optional {"target": "/some/path"} body, checked
    against _BRIDGE_TARGET_ALLOWLIST below -- an unrecognized or omitted
    target silently falls back to the default rather than erroring, since
    this is a convenience parameter, not a caller-facing contract. See
    /mobile_bridge_login/<token> below for the redemption side.

    Tenant isolation here rides entirely on mobile_bridge_tokens being a
    TENANT-SCHEMA table, not a master one: this route and
    /mobile_bridge_login/<token> are both bare, unprefixed paths, so
    _resolve_tenant() resolves both to the exact same schema (today,
    always the single-tenant DB_NAME fallback -- see utils/tenant_routing.py
    module docstring on the mobile app carrying no tenant slug at all).
    Mint and redeem are therefore guaranteed to hit the same schema's
    mobile_bridge_tokens/admin_users tables, so a token minted for one
    tenant is structurally invisible to another regardless of what
    _resolve_tenant()'s fallback logic happens to pick. If /api/* routes
    ever become genuinely per-tenant (a URL-based slug, a tenant claim on
    the Bearer token, etc.), this invariant would need re-verifying rather
    than assumed."""
    # A bridge link becomes a full web admin session, so it must never be
    # mintable from a password-only token: when login MFA is mandatory, the
    # Bearer token must have come from /api/login/verify (emailed code).
    if current_app.config["MANDATORY_LOGIN_MFA"] and not getattr(g, "api_token_mfa_verified", False):
        log_security_event("access.denied", "Web-session bridge refused for a token issued without MFA",
                           level="WARNING", identifier=_mask_identifier(g.api_user))
        return jsonify({"ok": False, "msg": "Please sign in again to continue."}), 403

    data = request.get_json(silent=True) or {}
    target = data.get("target")
    if target not in _BRIDGE_TARGET_ALLOWLIST:
        target = _BRIDGE_DEFAULT_TARGET

    username = g.api_user
    raw_token = secrets.token_hex(32)
    token_hash = _hash_token(raw_token)
    # Bug fix: this used to compute expires_at in Python as
    # datetime.utcnow() + timedelta(minutes=5) and bind it as a plain
    # parameter into a TIMESTAMP (no time zone) column, then compare it
    # against SQL's NOW() at redemption time. Postgres interprets a naive
    # timestamp being compared to NOW() (timestamptz) in the *session's*
    # TimeZone setting, not UTC -- on any server where that setting isn't
    # UTC (e.g. Asia/Calcutta, +5:30 here), the naive UTC value silently
    # gets read back as local wall-clock time, landing hours in the past
    # and making every bridge token look already-expired the instant it's
    # minted, a total feature break rather than a rare edge case. The
    # token-minting code right above this in the same file
    # (api_login/api_employee_login's api_tokens.expires_at) never hits
    # this because it computes expiry with "NOW() + INTERVAL" directly in
    # SQL instead of mixing in a Python-side datetime -- doing the same
    # here keeps expiry computation and comparison in the same timezone
    # frame of reference no matter what the server's TimeZone GUC is.
    with _db() as (cursor, conn):
        cursor.execute("DELETE FROM mobile_bridge_tokens WHERE expires_at < NOW()")
        cursor.execute(
            "INSERT INTO mobile_bridge_tokens (token_hash, admin_username, target_path, expires_at) "
            "VALUES (%s, %s, %s, NOW() + INTERVAL '5 minutes')",
            (token_hash, username, target)
        )
        conn.commit()

    url = f"{_safe_app_url()}{tpath('/mobile_bridge_login/' + raw_token)}"
    return jsonify({"ok": True, "url": url})


def _bridge_link_expired_response():
    from utils.csp import trusted_html
    page = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1.0'>"
        "<title>Link Expired</title>"
        f"<style{csp_nonce_attr()}>"
        "body{font-family:'Segoe UI',sans-serif;background:#f1f5f9;display:flex;"
        "align-items:center;justify-content:center;min-height:100vh;margin:0;padding:24px;}"
        ".card{max-width:380px;text-align:center;background:#fff;border-radius:16px;"
        "padding:32px 24px;box-shadow:0 4px 20px rgba(0,0,0,0.08);}"
        "h1{font-size:17px;color:#0f172a;margin:0 0 8px;}"
        "p{font-size:13px;color:#64748b;margin:0;}</style></head><body>"
        "<div class='card'><h1>This link has expired</h1>"
        "<p>Go back to the app and try again.</p></div></body></html>"
    )
    # Fixed text only; its own <style> gets this response's nonce (security audit P1).
    return trusted_html(page), 403


@core_bp.route("/mobile_bridge_login/<token>", methods=["GET"])
@limiter.limit("30 per minute")
def mobile_bridge_login(token):
    """Redeems a one-time bridge token (see /api/mobile/web_session_link
    above) into a real admin session-cookie login, then sends the browser
    (an in-app WebView on mobile) into whichever page was requested at mint
    time (target_path, re-checked against _BRIDGE_TARGET_ALLOWLIST here too
    since a row is only ever trustworthy as far as what was validated when
    it was written). No @admin_required here on purpose: this route's whole
    job is to CREATE a session, not require one already existing.
    Single-use (deleted immediately on redemption) and expires in 5
    minutes, same hash-and-expire shape as admin_users.reset_token."""
    token_hash = _hash_token(token)
    with _db() as (cursor, conn):
        # Claim and consume in one statement: a SELECT followed by a
        # separate DELETE let two simultaneous requests both redeem the
        # same single-use token. One minted before "sign out everyone"
        # (utils/session_cutoff.py) is used up but refused.
        cursor.execute(
            "DELETE FROM mobile_bridge_tokens WHERE token_hash=%s AND expires_at > NOW() "
            f"RETURNING admin_username, target_path, {issued_before_cutoff_sql('created_at')}",  # nosec B608 -- fixed column name
            (token_hash,)
        )
        row = cursor.fetchone()
        if not row or row[2]:
            conn.commit()
            cursor.close()
            conn.close()
            return _bridge_link_expired_response()
        username, target_path, _cut_off = row
        if target_path not in _BRIDGE_TARGET_ALLOWLIST:
            target_path = _BRIDGE_DEFAULT_TARGET
        cursor.execute("SELECT COALESCE(role,'admin') FROM admin_users WHERE username=%s", (username,))
        role_row = cursor.fetchone()
        conn.commit()

    if not role_row:
        return _bridge_link_expired_response()

    # Same session state blueprints/auth.py's admin_login sets on success,
    # minus device-fingerprint capture/new-IP email (this is an ephemeral
    # WebView session bridging an already-authenticated mobile session, not
    # a fresh login worth alerting on).
    session.clear()
    session["admin_logged_in"] = True
    session["admin_username"] = username
    session["admin_role"] = role_row[0]
    session["_session_created"] = time.time()
    session.permanent = True
    ensure_session_id(session)
    stamp_password_version("admin_users", username)

    log_security_event(
        "auth.mobile_bridge_login", f"Mobile app bridged into a web session for '{username}' -> {target_path}",
        level="INFO", identifier=username,
    )
    return redirect(tpath(target_path))


@core_bp.route("/api/settings/update", methods=["POST"])
@api_required
@api_role_required("admin")
def api_settings_update():
    data = request.get_json() or {}
    return jsonify({"ok": True, "msg": "System settings updated successfully.", "settings": data})


@core_bp.route("/api/admin/profile", methods=["GET"])
@api_required
@data_cache("core")
def api_admin_profile():
    """The logged-in admin/HR account's own real username/email/role --
    mobile/src/screens/admin/SettingsScreen.js's Admin Profile tab used to
    hardcode "Administrator"/"admin@company.com" for every account
    regardless of who was actually logged in."""
    username = g.api_user
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT email, COALESCE(role,'admin'), created_at FROM admin_users WHERE username=%s", (username,))
    row = cursor.fetchone()
    cursor.close()
    db.close()
    if not row:
        return jsonify({"ok": False, "msg": "Account not found."}), 404
    return jsonify({
        "ok": True,
        "username": username,
        "email": row[0] or "",
        "role": row[1],
        "created_at": str(row[2]) if row[2] else "",
    })


@core_bp.route("/api/employee/login", methods=["POST"])
@limiter.limit("5 per minute")
@limiter.limit("20 per hour")
def api_employee_login():
    data = request.get_json(silent=True) or {}
    # Passwords are used exactly as typed (no strip) -- and both fields are
    # validated BEFORE any lookup, so a missing password can't produce a
    # different answer for a real employee ID than for a made-up one.
    return _api_employee_login(str(data.get("employee_id") or "").strip(), str(data.get("password") or ""))


def _api_employee_login(emp_id, password):
    """The body of /api/employee/login: the password, then the token or
    -- with MANDATORY_LOGIN_MFA -- the emailed-code challenge."""
    row, refusal = _employee_password_check(emp_id, password)
    if refusal is not None:
        return refusal
    return _employee_token_or_challenge(emp_id, row[0], row[1])


def _employee_password_check(emp_id, password):
    """Every check an employee sign-in makes before anything is issued:
    lockout, password, employment ended, admin-reset password.
    Returns (row, None) with row = (name, email) when the person may
    sign in, else (None, the refusal to answer with)."""
    if not emp_id or not password:
        return None, (jsonify({"ok": False, "msg": "Employee ID and password are required."}), 400)
    # Check lockout before hitting the DB with credentials
    locked, _until = _check_login_lockout(emp_id, "employee")
    if locked:
        return None, (jsonify({"ok": False, "msg": "Too many failed attempts. Try again later."}), 429)
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT name, email, password, COALESCE(must_change_password,0), COALESCE(is_active,1) "
                   "FROM employees WHERE employee_id=%s", (emp_id,))
    row = cursor.fetchone()
    cursor.close()
    db.close()
    if not row:
        dummy_password_check(password)  # equal timing for unknown IDs
        _record_login_failure(emp_id, "employee")
        return None, (jsonify({"ok": False, "msg": "Invalid credentials"}), 401)
    if not row[2] or not check_password_hash(row[2], password) or not row[4]:
        _record_login_failure(emp_id, "employee")
        return None, (jsonify({"ok": False, "msg": "Invalid credentials"}), 401)
    _clear_login_failures(emp_id, "employee")
    refusal = _employee_cannot_sign_in(emp_id, row[3])
    if refusal is not None:
        return None, refusal
    # Upgrade bcrypt/pbkdf2 (or weaker Argon2) hashes to Argon2id transparently
    if password_needs_rehash(row[2]):
        with _db() as (_uc, _ud):
            _uc.execute("UPDATE employees SET password=%s WHERE employee_id=%s",
                        (generate_password_hash(password), emp_id))
            _ud.commit()
    return (row[0], row[1]), None


def _employee_cannot_sign_in(emp_id, must_change_password):
    """The refusal for a right password that still mustn't get a token, or
    None. Asked again when the emailed code comes back, since the account
    can change in the minutes between."""
    # Past the last working day of an accepted resignation: the right
    # password, but no token. Records are kept (utils/auth.py).
    ended_on = employment_ended_on(emp_id)
    if ended_on:
        return jsonify({"ok": False, "access_ended": True, "msg": access_ended_message(ended_on)}), 403
    # An admin-issued temporary password (blueprints/employees.py reset)
    # must be replaced before it can mint a 24h token; the app has no
    # change-password screen that works without one, so send them to the
    # web login, whose /force_change_pin step clears the flag.
    if must_change_password:
        return jsonify({"ok": False, "password_change_required": True,
                        "msg": "Your password was reset by your administrator. Sign in on the web portal "
                               "to set a new password, then sign in here again."}), 403
    return None


# The mobile employee login's challenge kind: never redeemable at the web's
# /mfa_verify, whose kinds are the web ones (utils/login_otp.py).
_EMPLOYEE_API_MFA_KIND = "employee_api"


def _employee_token_or_challenge(emp_id, name, email):
    """An employee whose password just checked out: their token, or -- with
    MANDATORY_LOGIN_MFA -- an emailed-code challenge that /api/login/verify
    exchanges for the token. The website's employee login has asked for
    this code all along (auth.admin_login); the app's handed out a 24h
    token on the password alone, so a phished password was enough to
    change the bank account salary is paid into (security review
    2026-11-27)."""
    if not current_app.config["MANDATORY_LOGIN_MFA"]:
        return jsonify({"ok": True, "token": _issue_employee_api_token(emp_id), "employee_id": emp_id,
                        "name": name, "email": email})
    if not email:
        # Same refusal as the website's login for an account with nowhere
        # to send the code (auth._start_login_mfa).
        log_security_event("auth.mfa_email_missing", "Account has no email on file for login MFA delivery",
                           level="ERROR", identifier=_mask_identifier(emp_id))
        _record_login_failure(emp_id, "employee")
        return jsonify({"ok": False, "msg": "Invalid credentials"}), 401
    with _db() as (cursor, conn):
        challenge_id, otp_code = issue_challenge(cursor, _EMPLOYEE_API_MFA_KIND, emp_id, _API_MFA_TTL_SEC)
        conn.commit()
    send_mfa_login_email(email, emp_id, "Employee", "", otp_code)
    return jsonify({"ok": True, "mfa_required": True, "challenge_id": challenge_id})


def _finish_employee_api_login(emp_id):
    """/api/login/verify for an employee challenge: the token, after the
    same account checks the password step made."""
    with _db() as (cursor, _conn):
        cursor.execute("SELECT name, email, COALESCE(must_change_password,0) FROM employees "
                       "WHERE employee_id=%s", (emp_id,))
        row = cursor.fetchone()
    if not row:
        return jsonify({"ok": False, "msg": "Invalid or expired code"}), 401
    refusal = _employee_cannot_sign_in(emp_id, row[2])
    if refusal is not None:
        return refusal
    token = _issue_employee_api_token(emp_id, mfa_verified=True)
    log_security_event("auth.employee_login_success", "Employee mobile login completed with emailed code",
                       level="INFO", identifier=_mask_identifier(emp_id), channel="mobile_api")
    return jsonify({"ok": True, "token": token, "employee_id": emp_id, "name": row[0], "email": row[1],
                    "account": "employee"})


def _issue_employee_api_token(emp_id, mfa_verified=False):
    token = secrets.token_hex(32)
    with _db() as (cursor, conn):
        cursor.execute(
            "INSERT INTO api_tokens (token, token_type, identity, expires_at, mfa_verified) "
            "VALUES (%s, 'employee', %s, NOW() + INTERVAL '24 hours', %s)",
            (_hash_token(token), emp_id, 1 if mfa_verified else 0)
        )
        conn.commit()
    return token


def _signs_in_to_hr_panel(emp_id):
    """Like the website's login (auth._finish_employee_login): an employee
    assigned the HR role in Settings -> Roles & Access signs in to the HR
    panel, through the same admin login -- emailed code included -- not as a
    plain employee. A job title of "HR" alone grants nothing. Their own
    employee view is one tap away (/api/hr/my_employee_session).
    Decided before anything is issued, so an HR sign-in never mints an
    employee token or sends a second code."""
    with _db() as (cursor, _conn):
        # The assignment (utils.helpers.rbac.assign_employee_role) keeps the
        # admin_users login on the role and active; clearing it deactivates it.
        cursor.execute(
            "SELECT COALESCE(e.access_role,''), COALESCE(a.is_active,0) FROM employees e "
            "LEFT JOIN admin_users a ON a.username = e.employee_id AND a.role = %s "
            "WHERE e.employee_id=%s",
            (HR_ROLE, emp_id),
        )
        row = cursor.fetchone()
    return bool(row) and row[0] == HR_ROLE and bool(row[1])


@core_bp.route("/api/hr/my_employee_session", methods=["POST"])
@api_required
def api_hr_my_employee_session():
    """The app's twin of the website's "My Profile" switch
    (auth.switch_to_my_employee_portal, @admin_required: any admin-side
    role): an HR, manager or custom-role account backed by an employee
    record gets an employee token for that same person, to see their own
    leave, payslips and attendance. The app keeps the admin-side token to
    switch back. Never anyone else's record: the identity is the token's
    own -- such a login's username is its employee_id, and the owner
    admin's is the profile linked to it (utils/own_profile.py)."""
    from utils.own_profile import OWNER_ROLE, linked_employee_id
    with _db() as (cursor, _conn):
        cursor.execute("SELECT COALESCE(role,'admin') FROM admin_users WHERE username=%s", (g.api_user,))
        is_owner = (cursor.fetchone() or ('',))[0] == OWNER_ROLE
        emp_id = linked_employee_id(cursor, g.api_user) if is_owner else g.api_user
        row = None
        if emp_id:
            cursor.execute("SELECT name, email, COALESCE(must_change_password,0) FROM employees "
                           "WHERE employee_id=%s", (emp_id,))
            row = cursor.fetchone()
    if not row:
        msg = ("Create your employee profile on the website's Organization page first." if is_owner
               else "No personal employee profile is linked to this account.")
        return jsonify({"ok": False, "msg": msg}), 404
    ended_on = employment_ended_on(emp_id)
    if ended_on:
        return jsonify({"ok": False, "access_ended": True, "msg": access_ended_message(ended_on)}), 403
    # The owner's profile has no password of its own (they sign in as the
    # admin), so there's nothing for them to change first.
    if row[2] and not is_owner:
        return jsonify({"ok": False, "password_change_required": True,
                        "msg": "Set a new password on the web portal first, then switch here again."}), 403
    log_security_event("auth.hr_switched_to_own_portal",
                       f"Account '{g.api_user}' switched to its own employee view '{emp_id}' in the app",
                       level="INFO", identifier=emp_id, channel="mobile_api")
    # The employee token is as verified as the HR token it was switched from.
    token = _issue_employee_api_token(emp_id, mfa_verified=getattr(g, "api_token_mfa_verified", False))
    return jsonify({"ok": True, "token": token, "employee_id": emp_id, "name": row[0], "email": row[1]})


@core_bp.route("/api/signin", methods=["POST"])
@limiter.limit("5 per minute")
@limiter.limit("20 per hour")
def api_signin():
    """The app's one sign-in box, with the website /login's rules
    (auth.admin_login): people sign in with their email (auth._sign_in_name
    finds its account; an employee ID or username still works as a
    fallback). An admin, HR or manager account whose password matches signs
    in as that; anything else is tried as an employee ID. The answer is /api/login's or
    /api/employee/login's, plus "account": "admin" | "employee" and
    "company_slug": the company signed in to.

    Called without a company in the URL (the app's sign-in has no company
    box), the credentials name the company, as on the website's bare /login
    (auth._bare_login_company); 409 company_required when they fit more
    than one, so the app asks which."""
    from blueprints.auth import _bare_login_company, _sign_in_name
    data = request.get_json(silent=True) or {}
    identifier = str(data.get("identifier") or "").strip()
    password = str(data.get("password") or "")
    if "\x00" in identifier or "\x00" in password or not identifier or not password:
        return jsonify({"ok": False, "msg": "Invalid credentials"}), 401
    if _bare_login_company(identifier, password, bind_session=False) == "many":
        return jsonify({"ok": False, "company_required": True,
                        "msg": "This account is in more than one company. Enter your company's name."}), 409
    with _db() as (cursor, _conn):
        identifier = _sign_in_name(cursor, identifier, password)
    # The lock /login and /api/login check before any password, on the name as
    # typed. Without it a wrong admin password here only counted as an
    # employee failure, and a right one still got through however many
    # guesses had locked the account (security review 2026-12-15).
    locked, _until = _check_login_lockout(identifier)
    if locked:
        return jsonify({"ok": False, "msg": "Too many failed attempts. Try again later."}), 429
    if _admin_password_matches(identifier, password):
        account, result = "admin", _api_admin_login(identifier, password)
    else:
        # _sign_in_name gave the ID as stored, matched ignoring case: IDs
        # keep the case the admin typed (the website's Add Employee doesn't
        # uppercase them), so uppercasing here locked out e.g. "Emp001".
        emp_id = identifier
        row, refusal = _employee_password_check(emp_id, password)
        if refusal is not None:
            if isinstance(refusal, tuple) and refusal[1] == 401:   # a wrong password, not a lock or ended job
                _record_login_failure(identifier)
            account, result = "employee", refusal
        else:
            _clear_login_failures(identifier)   # as /login does when the employee password is right
            if _signs_in_to_hr_panel(emp_id):
                account, result = "admin", _admin_token_or_challenge(emp_id, HR_ROLE, row[1])
            else:
                account, result = "employee", _employee_token_or_challenge(emp_id, row[0], row[1])
    resp, status = result if isinstance(result, tuple) else (result, 200)
    body = resp.get_json(silent=True)
    if isinstance(body, dict) and body.get("ok"):
        body["account"] = account
        body["company_slug"] = request.environ.get("hrz.tenant_slug") or getattr(g, "tenant_slug", None) or ""
        return jsonify(body), status
    return resp, status


def _admin_password_matches(identifier, password):
    """True when an active admin account (by username, or by the lowercased
    email sign-up admins use) has this password. Records nothing: the login
    that follows does its own lockout and failure bookkeeping."""
    candidates = [identifier]
    if "@" in identifier and identifier != identifier.lower():
        candidates.append(identifier.lower())
    with _db() as (cursor, _conn):
        for username in candidates:
            cursor.execute(
                "SELECT password, COALESCE(is_active,1) FROM admin_users WHERE username=%s", (username,)
            )
            row = cursor.fetchone()
            if row:
                return bool(row[0]) and bool(row[1]) and check_password_hash(row[0], password)
    return False


@core_bp.route("/api/employee/logout", methods=["POST"])
def api_employee_logout():
    _end_app_sign_in()
    return jsonify({"ok": True})


@core_bp.route("/api/employee/signup", methods=["POST"])
@limiter.limit("5 per minute")
@api_required
@api_require_access("employees", "edit")
def api_employee_signup():
    """The app's admin Add Employee (mobile/src/api/client.js's addEmployee):
    creates an employee with the password the admin typed. Needs an admin
    token, like /api/employees and the web's /add_employee_page -- open, it
    let anyone who knew a company's URL create themselves an employee,
    including role "HR" or "Manager", which auth.py's
    _finish_employee_login() turns into admin-panel access."""
    data = request.get_json() or {}
    emp_id = data.get("employee_id", "").strip().upper()
    name = data.get("name", "").strip()
    email = data.get("email", "").strip() or None
    password = data.get("password", "").strip()
    role = data.get("role", "Employee").strip()
    department = data.get("department", "Engineering").strip()
    phone = (data.get("phone") or "").strip() or None
    date_of_joining = (data.get("date_of_joining") or "").strip() or None

    if not emp_id or not name or not password:
        return jsonify({"ok": False, "msg": "Employee ID, Full Name, and Password are required."}), 400
    if date_of_joining:
        try:
            date.fromisoformat(date_of_joining)
        except ValueError:
            return jsonify({"ok": False, "msg": "Date of joining must be in YYYY-MM-DD format."}), 400

    _pw_ok, _pw_err = validate_new_password(password, (emp_id, name, email, own_company_name()))
    if not _pw_ok:
        return jsonify({"ok": False, "msg": _pw_err}), 400

    _domain_error = validate_employee_email_domain(email)
    if _domain_error:
        return jsonify({"ok": False, "msg": _domain_error}), 400

    # Same paid-seat cap blueprints/employees.py's add_employee_page() and
    # api_register_employee() already enforce on the web/token-authenticated
    # admin-add-employee paths -- this is the endpoint the mobile app's own
    # admin "Add Employee" screen calls (see mobile/src/api/client.js's
    # addEmployee()), so without this check a tenant's plan-limit cap was
    # only ever real on the web, not on mobile.
    _seat_error = add_employee_seat_cap_check()
    if _seat_error:
        return jsonify({"ok": False, "msg": _seat_error}), 403

    db = None
    cursor = None
    try:
        db = get_db_connection()
        cursor = db.cursor(buffered=True)
        cursor.execute("SELECT 1 FROM employees WHERE employee_id=%s", (emp_id,))
        if cursor.fetchone():
            cursor.close()
            db.close()
            return jsonify({"ok": False, "msg": f"Employee ID '{emp_id}' is already registered."}), 400

        # Authoritative, lock-protected recheck immediately before the
        # INSERT, wrapped in an explicit transaction() -- the pooled
        # connection defaults to autocommit=True, so without an explicit
        # transaction the FOR UPDATE lock taken inside
        # add_employee_seat_cap_check() would release itself the instant
        # that one SELECT statement finished, before this INSERT ever
        # ran, and the race would still be wide open. The earlier
        # add_employee_seat_cap_check() call above (no cursor, own
        # connection) is only a cheap UX preflight -- see that function's
        # docstring.
        hashed_pw = generate_password_hash(password)
        _seat_error = None
        with transaction(db):
            _seat_error = add_employee_seat_cap_check(cursor)
            if not _seat_error:
                _enc_email, _email_bidx = encrypt_contact("email", email)
                _enc_phone, _phone_bidx = encrypt_contact("phone", phone)
                cursor.execute(
                    "INSERT INTO employees (employee_id, name, email, email_bidx, role, department, phone, "
                    "phone_bidx, password, date_of_joining) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s::date, NOW()))",
                    (emp_id, name, _enc_email, _email_bidx, role, department, _enc_phone, _phone_bidx,
                     hashed_pw, date_of_joining)
                )
        if _seat_error:
            cursor.close()
            db.close()
            return jsonify({"ok": False, "msg": _seat_error}), 403
        cursor.close()
        db.close()
        notify_employee_added()
        if email:
            # The same welcome as the website's Add Employee: sign-in link,
            # Employee ID, the password the admin typed, and a set-password
            # link. This account isn't made to change it at first sign-in.
            from blueprints.employees import _send_welcome_credentials_email
            try:
                _send_welcome_credentials_email(emp_id, name, email, password, must_change=False)
            except Exception:
                app_log.error("api_employee_signup: welcome email failed", exc_info=True)
        return jsonify({
            "ok": True,
            "msg": f"Employee account for {name} ({emp_id}) created successfully! You can now sign in.",
            "employee_id": emp_id
        })
    except Exception as exc:
        app_log.error("api_employee_signup failed: %s", exc)
        if cursor:
            try:
                cursor.close()
            except Exception as _close_exc:
                app_log.debug("api_employee_signup error-path cursor.close() failed: %s", _close_exc)
        if db:
            try:
                db.close()
            except Exception as _close_exc:
                app_log.debug("api_employee_signup error-path db.close() failed: %s", _close_exc)
        return jsonify({"ok": False, "msg": "Could not register employee. Please try again."}), 500


def _render_workspace_setup():
    """The company admin's My Workspace before they have an employee profile:
    the same header, and a card that creates it from Organization -> Your
    details (templates/my_workspace_setup.html) instead of sending them off
    to the Organization page."""
    with _db() as (cursor, _conn):
        cursor.execute("SELECT display_name, email, mobile, job_title FROM admin_users WHERE username=%s",
                       (session.get("admin_username"),))
        name, email, mobile, job_title = cursor.fetchone() or (None, None, None, None)
        cursor.execute("SELECT DISTINCT department FROM employees "
                       "WHERE department IS NOT NULL AND department <> '' ORDER BY department")
        departments = [r[0] for r in cursor.fetchall()]
    return render_template(
        "my_workspace_setup.html", active_nav="my_workspace", co=get_company_settings(),
        admin_name=(name or "").strip(), admin_email=email or "", admin_mobile=mobile or "",
        admin_job_title=job_title or "", own_departments=departments,
        today_iso=company_today().isoformat(),
    )


@core_bp.route("/my_workspace")
@admin_required
def my_workspace():
    """A role-holder's OWN self-service -- apply leave, attendance, payslips,
    tickets, holidays, profile -- rendered INSIDE the admin shell
    (templates/my_workspace.html extends admin_base), so a role-holder like
    an HR or manager never has to switch to a separate employee-portal app.

    Reuses blueprints.employee_portal.portal._build_portal_context(), the
    exact same context-builder the standalone employee portal uses, so this
    view and employee_portal() can never drift apart -- one query path, two
    shells. Scoped to session['admin_username'], which for a role-holder is
    their own employee_id. The owner Administrator has no employee row, so
    this just bounces them back to /admin.

    Distinct path from employee_portal.my_profile (an @employee_required
    deep-link redirect) so the two never collide on the same URL rule.

    Also pulls in _build_compoff_context() (leave.py), _build_performance_
    context() (performance.py) and _build_onboarding_context() (onboarding.py)
    -- same shared-context pattern, each feeding one more tab -- so every
    self-service page a plain employee has is also on this one dashboard.
    None of the four context dicts share a key (checked by hand; the one
    near-collision, "today", is why leave.py's is named "today_iso")."""
    from blueprints.employee_portal.portal import _build_portal_context
    from blueprints.leave import _build_compoff_context
    from blueprints.performance import _build_performance_context
    from blueprints.onboarding import _build_onboarding_context
    from utils.helpers.rbac import list_roles
    from utils.helpers.urls import self_service_emp_id
    # A role-holder's username is their employee_id; the owner admin's is
    # the profile they created from the Organization page, if any.
    emp_id = self_service_emp_id()
    ctx = _build_portal_context(emp_id) if emp_id else None
    if ctx is None and session.get("admin_role") == "admin":
        return _render_workspace_setup()
    if ctx is None:
        flash("No personal profile is linked to this account.", "error")
        return redirect(tpath("/admin"))
    ctx.update(_build_compoff_context(emp_id))
    ctx.update(_build_performance_context(emp_id))
    ctx.update(_build_onboarding_context(emp_id))
    # A human label for the Overview header ("Senior Manager", not the raw
    # role_key "senior_manager" stored in session/employees.role).
    _role_key = session.get("admin_role") or ""
    access_role_label = next(
        (r["display_name"] for r in list_roles() if r["role_key"] == _role_key),
        _role_key.replace("_", " ").title() or "Team Member"
    )
    return render_template(
        "my_workspace.html", active_nav="my_workspace",
        portal_base_path=tpath("/my_workspace"),
        access_role_label=access_role_label, **ctx
    )
