# -*- coding: utf-8 -*-
"""Pages other roles open don't offer buttons to Administrator-only pages.

An HR with payroll access saw "Payroll Settings" on the salary report; the
page itself is the Administrator's (role_required("admin")), so the click
ended in "access denied", raised an ERROR security alert and counted
against the HR's session risk (production alert, 2026-12-02). The same for
"Setup Email First" there and the onboarding default-template form; and
the dashboard search offered Administrator-only pages to custom roles.
"""
import pytest

from tests.test_admin_views_routes import _admin_session


def _role_session(client, username, role, base):
    with client.session_transaction() as sess:
        sess["admin_logged_in"] = True
        sess["admin_username"] = username
        sess["admin_role"] = role
        sess["admin_base_type"] = base


@pytest.fixture
def hr_with_payroll(db_engine, seed_admin):
    """The built-in hr role, given payroll and onboarding access in Roles &
    Access, as a company can."""
    cur = db_engine.cursor()
    cur.execute("UPDATE admin_users SET role='hr' WHERE username=%s", (seed_admin["username"],))
    for module in ("payroll", "onboarding"):
        cur.execute("INSERT INTO role_permissions (role_key, module, access) VALUES ('hr', %s, 'edit') "
                    "ON CONFLICT (role_key, module) DO UPDATE SET access=EXCLUDED.access", (module,))
    db_engine.commit()
    cur.close()
    return seed_admin["username"]


@pytest.fixture
def no_email(monkeypatch):
    import blueprints.payroll as payroll
    monkeypatch.setattr(payroll, "get_email_config", lambda: None)


def test_hr_sees_no_payroll_settings_or_email_setup_buttons(client, hr_with_payroll, no_email):
    _role_session(client, hr_with_payroll, "hr", "hr")
    page = client.get("/salary_report")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "/payroll_settings" not in html.replace('a[href*="payroll_settings"]', "")
    assert "/email_config" not in html
    assert "Email isn't set up" in html


def test_the_administrator_still_sees_them(client, seed_admin, no_email):
    _admin_session(client, seed_admin["username"])
    html = client.get("/salary_report").get_data(as_text=True)
    assert "/payroll_settings" in html and "/email_config" in html


def test_onboarding_default_template_form_is_the_administrators(client, hr_with_payroll, seed_admin, db_engine):
    _role_session(client, hr_with_payroll, "hr", "hr")
    html = client.get("/onboarding").get_data(as_text=True)
    assert "/save_default_onboarding_template" not in html
    assert "Only the Administrator can change the default template." in html
    cur = db_engine.cursor()
    cur.execute("UPDATE admin_users SET role='admin' WHERE username=%s", (seed_admin["username"],))
    db_engine.commit()
    cur.close()
    _admin_session(client, seed_admin["username"])
    assert "/save_default_onboarding_template" in client.get("/onboarding").get_data(as_text=True)


@pytest.mark.parametrize("role, base, expected", [
    ("admin", None, "admin"),
    ("ops_lead", "admin", "admin"),        # a custom role built on the Administrator
    ("leave_desk", "manager", "manager"),
    ("senior_hr", "hr", "hr"),
    ("auditor", "custom", "hr"),           # used to be offered every Administrator-only page
])
def test_dashboard_search_role(client, seed_admin, role, base, expected):
    with client.application.test_request_context():
        from flask import session

        from app_setup.templating import _is_administrator
        session["admin_role"], session["admin_base_type"] = role, base
        assert _is_administrator() is (expected == "admin")
    _role_session(client, seed_admin["username"], role, base)
    resp = client.get("/admin")
    if resp.status_code == 200:
        assert f'data-role="{expected}"' in resp.get_data(as_text=True)
