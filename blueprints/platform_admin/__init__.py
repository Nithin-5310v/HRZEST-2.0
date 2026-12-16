# -*- coding: utf-8 -*-
"""Platform admin blueprint -- cross-tenant SaaS operator panel.

/super_admin/* is deliberately in app.py's _resolve_tenant() skip list, so
g.tenant_db is never set here: every DB access below must go through
get_master_db() (for platform_admins/tenants) or get_tenant_db(schema)
(for one specific tenant's employee count) -- never the bare
get_db_connection(), which would silently operate on the "public" schema.

This identity is deliberately NOT admin_logged_in/admin_role (the
tenant-admin session shape) -- those flags are what app.py's tenant-
oriented before_request hooks (_enforce_admin_mfa_enrollment,
_enforce_idle_timeout) key off of, and this identity has no matching
admin_users row in any schema for them to look up. Using a separate
session key means those hooks simply no-op here, and this blueprint
enforces its own (lighter) idle timeout below.

Who can reach it at all: PLATFORM_ADMIN_ALLOWED_CIDRS (utils/platform_access.py,
enforced for every console path by app_setup/security.py).

Package layout (split from one module; routes register in this order):
  auth           login (password + emailed MFA code + authenticator code once
                 added) and logout
  authenticator  adding/removing the operator's authenticator app, and the
                 recent-confirmation step before destructive actions
  dashboard      dashboard, tenant list/status/delete, costs, rate, leads, CSV exports
  applications   gated company-signup review queue (approve/reject, documents)
  alerts         duplicate-signup alerts
  audit          audit log over security_events
  crm            mini-CRM: company profile, notes, ticket creation
  tickets        support ticket queue, detail, updates, comments
  chat           internal chat with a company's admin/HR
"""
import functools
import time
from database import get_master_db
from flask import Blueprint, abort, current_app, flash, redirect, request, session
from utils import platform_access

platform_admin_bp = Blueprint("platform_admin", __name__)

# The authenticator-app page: the one place an operator who must add one
# (PLATFORM_ADMIN_REQUIRE_TOTP) can still go. Logout has no session guard.
AUTHENTICATOR_URL = "/super_admin/authenticator"
_ENROLMENT_ENDPOINTS = frozenset({
    "platform_admin.platform_admin_authenticator",
    "platform_admin.platform_admin_authenticator_start",
    "platform_admin.platform_admin_authenticator_confirm",
    "platform_admin.platform_admin_authenticator_cancel",
    "platform_admin.platform_admin_authenticator_remove",
})


_MFA_OTP_TTL_SEC = 300  # 5 minutes, same window every other emailed-OTP login uses
_IDLE_TIMEOUT_SEC = 30 * 60  # 30 minutes of inactivity
# Short-TTL cache for the dashboard's per-tenant employee counts -- each
# one opens a real connection to that tenant's schema (database.py's pool
# caps at maxconn=20), so a bare page refresh shouldn't re-open N of them
# every time. Same 60s-cache idea as utils/helpers.py's _co_expired pattern.
_COUNT_CACHE_TTL_SEC = 60
_employee_count_cache = {}
_TENANTS_PER_PAGE = 20
_AUDIT_LOG_PER_PAGE = 50
# Same prefixes _recent_platform_activity() scopes its dashboard preview
# to -- every event_type a platform admin action or org-signup security
# check can emit. security_events is one global table (see that
# function's docstring), so this filter is what keeps the audit log
# platform-admin-relevant instead of showing every tenant's routine
# admin/employee logins too.
_AUDIT_LOG_PREFIXES = ("platform_admin.", "auth.platform_admin_", "billing.", "org.", "secops.")


def _paginate(items, page, per_page):
    """Slices an already-fetched list for display -- used where the
    filtering happens in Python (see platform_admin_dashboard()) rather
    than in SQL. Returns (page_items, total_pages), clamping page into
    range so an out-of-bounds ?page= value degrades to the nearest valid
    page instead of a blank result."""
    total = len(items)
    total_pages = max(1, -(-total // per_page))  # ceil
    page = max(1, min(page, total_pages))
    start = (page - 1) * per_page
    return items[start:start + per_page], page, total_pages


def platform_admin_password_version(username):
    """The operator's sign-in credentials as an opaque string: '' if the
    password was never reset and no authenticator app was ever added, None
    if there is no such operator. Raises on a DB error. Moves when the
    password is reset and when an authenticator app is added or removed
    (totp_enabled_at), so each of those ends the operator's other console
    sessions -- one signed in by someone who had the password and the
    mailbox doesn't outlive the authenticator the owner then adds. Compared
    as a value read from the same columns, never against the app's clock,
    so clock skew can't sign anyone out."""
    conn = get_master_db()
    try:
        cur = conn.cursor()
        cur.execute("SELECT password_changed_at, totp_enabled_at FROM platform_admins WHERE username=%s",
                    (username,))
        row = cur.fetchone()
        cur.close()
    finally:
        conn.close()
    if row is None:
        return None
    version = row[0].isoformat() if row[0] else ""
    if row[1]:
        version += "|totp:" + row[1].isoformat()
    return version


def _platform_admin_session_current(username, session_version):
    """False once the operator is deleted or their password was reset after
    this session signed in. Fails open on a DB error, like the other
    per-request account checks, so an outage doesn't lock the console."""
    if not username:
        return False
    try:
        current = platform_admin_password_version(username)
    except Exception:
        return True
    return current is not None and current == (session_version or "")


def _platform_admin_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("platform_admin_logged_in"):
            # 404, not a login redirect (security review OBS-07): to anyone
            # without a super-admin session -- anonymous visitors, tenant
            # admins, employees -- the console's pages don't exist. The
            # operator signs in at /super_admin/login directly.
            abort(404)
        # A session ended at logout (or flagged by the SOC) is dead even if
        # someone kept a copy of its cookie (security review Section 9).
        from utils.session_risk import is_session_compromised
        if is_session_compromised(session.get("_sid")):
            session.clear()
            abort(404)
        # A deleted operator's session ends on its next request, not at the
        # 30-minute idle / 8-hour absolute timeout (security review
        # 2026-11-20). So does one signed in before a password reset.
        if not _platform_admin_session_current(session.get("platform_admin_username"),
                                               session.get("platform_admin_pwv")):
            session.clear()
            abort(404)
        last_activity = session.get("platform_admin_last_activity", 0)
        if (time.time() - last_activity) > _IDLE_TIMEOUT_SEC:
            session.clear()
            flash("Your session expired due to inactivity. Please log in again.", "error")
            return redirect("/super_admin/login")
        session["platform_admin_last_activity"] = time.time()
        if must_add_authenticator() and request.endpoint not in _ENROLMENT_ENDPOINTS:
            return redirect(AUTHENTICATOR_URL)
        return view(*args, **kwargs)
    wrapped._hrz_auth_guard = "platform_admin"  # read by tests/test_route_auth_guards.py
    return wrapped


def must_add_authenticator():
    """PLATFORM_ADMIN_REQUIRE_TOTP is on and this session has no authenticator
    behind it. platform_admin_totp is set when the sign-in passed an
    authenticator code or the operator added one in this session; adding or
    removing one moves the session version, which ends every other session
    of that operator, so a live session's flag can't go stale."""
    return bool(current_app.config.get("PLATFORM_ADMIN_REQUIRE_TOTP")) and not session.get("platform_admin_totp")


def platform_admin_session_active():
    """Whether this browser holds a live platform-admin session (logged in
    and not idle past _IDLE_TIMEOUT_SEC) -- for pages outside /super_admin
    that offer a platform-admin-only option, like org.py's free company
    registration. No side effects, unlike _platform_admin_required, but the
    same checks: a session ended at logout or flagged by the SOC, or one
    from before the operator's password reset or deletion, isn't live
    (security review 2026-12-15 -- a copied cookie could still register
    companies without paying after the operator signed out). Nor is one used
    from outside PLATFORM_ADMIN_ALLOWED_CIDRS, or before the operator has
    added the authenticator app PLATFORM_ADMIN_REQUIRE_TOTP asks for."""
    if not session.get("platform_admin_logged_in"):
        return False
    if not platform_access.reachable() or must_add_authenticator():
        return False
    if (time.time() - session.get("platform_admin_last_activity", 0)) > _IDLE_TIMEOUT_SEC:
        return False
    from utils.session_risk import is_session_compromised
    if is_session_compromised(session.get("_sid")):
        return False
    return _platform_admin_session_current(session.get("platform_admin_username"),
                                           session.get("platform_admin_pwv"))


def _tenant_schema_for_id(tenant_id):
    conn = get_master_db()
    cur = conn.cursor(buffered=True)
    cur.execute("SELECT db_name, company_name FROM tenants WHERE id=%s", (tenant_id,))
    row = cur.fetchone()
    cur.close()
    conn.close()
    return row


# Route modules -- importing them registers their routes on the blueprint above.
from . import auth, authenticator, dashboard, applications, alerts, audit, crm, tickets, chat  # noqa: E402,F401

# Re-exported so `blueprints.platform_admin.<name>` keeps resolving for existing callers.
from .dashboard import (  # noqa: E402,F401
    _recent_platform_activity,
    platform_admin_dashboard,
)
from .applications import (  # noqa: E402,F401
    _APPLICATION_DOC_KINDS,
    _APPLICATION_DOC_SQL,
)
