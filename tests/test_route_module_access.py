"""CI guard for Settings -> Roles & Access: every admin-side route checks
the caller's module access (require_access / api_require_access), is
limited to named roles (role_required / api_role_required), or is listed
below with the reason any admin-side role may use it.

admin_required and api_required alone only prove that someone is signed in
on the admin side: the owner, HR, a manager or any custom role alike. Before
this guard, 155 routes had only that, so a role with no Leave, Attendance or
Payroll access could still set leave balances, bulk-mark attendance or open
every payslip by calling the address directly (security review 2026-11-27).

Adding an admin route? Give it require_access(module, action) under
admin_required (api_require_access under api_required), or role_required
("admin") for owner-only settings. List it here only if every admin-side
role really should reach it, and say why.
"""
from extensions import app as flask_app

# endpoint (without the v1_ prefix) -> why any admin-side role may use it
ANY_ADMIN_ROLE = {
    # ── the caller's own account, device and inbox ──
    "admin_views.admin_mfa_required_page": "the 'set up two-step sign-in' notice",
    "admin_views.api_email_2fa_setup": "the caller's own authenticator",
    "admin_views.api_email_2fa_enable": "the caller's own authenticator",
    "admin_views.api_email_2fa_reset": "the caller's own authenticator (asks for their password)",
    "admin_views.api_settings_verify_2fa": "the caller's own step-up code",
    "admin_views.api_settings_lock": "ends the caller's own step-up window",
    "admin_views.save_sidebar_pins": "the caller's own sidebar pins",
    "auth.change_admin_password": "the caller's own password",
    "auth.api_change_admin_password": "the caller's own password",
    "auth.admin_set_recovery_email": "the caller's own recovery email (asks for their password)",
    "auth.switch_to_my_employee_portal": "the caller's own employee view",
    "core.api_hr_my_employee_session": "the caller's own employee view (the app's twin of the line above)",
    "core.my_workspace": "the caller's own self-service",
    "core.api_admin_me": "the caller's own account",
    "core.api_admin_profile": "the caller's own account",
    "core.api_mobile_web_session_link": "opens the caller's own web session",
    "notifications.web_admin_notifications_list": "the admin-side notification inbox",
    "notifications.web_admin_notifications_mark_read": "the admin-side notification inbox",
    "notifications.web_admin_notifications_clear": "the admin-side notification inbox",
    "notifications.api_get_notifications": "the admin-side notification inbox",
    "notifications.api_mark_notifications_read": "the admin-side notification inbox",
    "notifications.api_clear_notifications": "the admin-side notification inbox",
    "notifications.api_register_push_token": "the caller's own device",

    # ── shared by every role; module-sensitive parts are filtered inside ──
    "admin_views.admin": "the dashboard; each widget checks can_access() in admin.html",
    "admin_views.api_admin_search": "dashboard search; each kind of result is filtered by module and team",
    "admin_views.api_app_search": "the app's twin of api_admin_search, same filtering",
    "core.api_dashboard": "app dashboard; attendance figures only with Attendance access",
    "employees.admin_action": "checks the module for each action inline (_ADMIN_ACTION_MODULES)",

    # ── company-wide, nothing private ──
    "admin_views.api_settings_get": "company name, currency, timezone and check-in options the app needs; no secrets",
    "employees.api_departments": "department names and headcounts for the app's filters",
    "leave.api_holidays": "the company holiday list every employee also sees",
    "core.api_billing_status": "the billing-lock banner",
    "admin_views.api_admin_chat_messages": "the company's support chat with HRZEST",
    "admin_views.api_admin_chat_send": "the company's support chat with HRZEST",
    # While the bill is overdue every admin-side page redirects here, so an
    # owner-only page would send everyone else round in a loop.
    "billing_dunning.pay_overdue_bill_page": "the overdue-bill page every admin-side session is sent to",
    "billing_dunning.create_overdue_order": "paying the overdue bill unlocks the company",
    "billing_dunning.verify_overdue_payment": "paying the overdue bill unlocks the company",
}

# Guards that only prove an admin-side sign-in, and guards that restrict it.
_ANY_ADMIN = {"admin", "admin_api"}
_RESTRICTING = {"module", "admin_api_module", "role", "admin_api_role", "admin_session_or_api_role"}


def _guards(fn):
    """Every _hrz_auth_guard tag on the decorator chain. Each decorator's
    functools.wraps copies the inner tag outward and then sets its own, so
    the outermost tag alone hides require_access under admin_required;
    __wrapped__ reaches each layer."""
    kinds = set()
    while fn is not None:
        kind = fn.__dict__.get("_hrz_auth_guard")
        if kind:
            kinds.add(kind)
        fn = getattr(fn, "__wrapped__", None)
    return kinds


def _unrestricted_admin_routes():
    out = set()
    for endpoint, fn in flask_app.view_functions.items():
        kinds = _guards(fn)
        if kinds & _ANY_ADMIN and not kinds & _RESTRICTING:
            out.add(endpoint.removeprefix("v1_"))
    return out


def test_every_admin_route_checks_module_access_or_says_why_not():
    missing = sorted(_unrestricted_admin_routes() - set(ANY_ADMIN_ROLE))
    assert not missing, (
        "These admin routes let every admin-side role in -- add require_access(module, action) "
        "(api_require_access for API routes) or role_required('admin'), or list them in "
        "ANY_ADMIN_ROLE with the reason:\n  " + "\n  ".join(missing))


def test_allow_list_has_no_stale_entries():
    stale = sorted(set(ANY_ADMIN_ROLE) - _unrestricted_admin_routes())
    assert not stale, "No longer open to every admin-side role -- remove from ANY_ADMIN_ROLE: " + ", ".join(stale)


def test_chain_walk_sees_require_access_under_admin_required():
    # performance.performance_rate_kpi is @admin_required over
    # @require_access("performance", "edit"): its outermost tag is "admin".
    fn = flask_app.view_functions["performance.performance_rate_kpi"]
    assert fn._hrz_auth_guard == "admin"
    assert "module" in _guards(fn)
