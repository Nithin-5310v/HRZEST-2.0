"""The landing page's Log In (a bare /login, no company in the URL) signs a
person straight in to their own company -- admin, HR or employee -- with
their email or employee ID and password, exactly as the company's own
/<company>/login does, and lands them on their dashboard.

The suite's default tenant row points at the default schema, so
tests/test_login_company_step.py never crosses into a separate company
schema. This file provisions a real company (same pattern as
tests/test_tenant_path_isolation.py) and drives the whole flow there,
with the emailed login code on as in production.

Employee IDs keep the case the admin typed (the website's Add Employee
doesn't uppercase them). The company search used to look only for the
UPPERCASE form, so "Emp001" or "mz-01" could sign in on the company's own
/<company>/login but got "Invalid credentials" from the landing page (and
from the app, which uppercased every ID)."""
import pytest

from tests.signup_flow import PASSWORD as ADMIN_PASSWORD
from tests.test_tenant_path_isolation import _drop_schema, _provision

SLUG = "llc-acme"
SCHEMA = "att_llc_acme"
ADMIN_EMAIL = "llc_owner@test.local"
EMP_PASSWORD = "Pebble@Harbor-77"
# employee ID as stored -> its email
EMPLOYEES = {
    "LLC001": "llc_staff@test.local",
    "llc-two": "llc_two@test.local",     # stored in lowercase
    "Llc003": "llc_three@test.local",    # stored in mixed case
    "dup7": "llc_dup_lower@test.local",  # two IDs that differ only in case
    "DUP7": "llc_dup_upper@test.local",
}


@pytest.fixture
def company(client, db_engine, monkeypatch):
    from app import init_master_db
    from utils.auth import generate_password_hash
    from utils.helpers.crypto import encrypt_contact
    init_master_db()
    _drop_schema(db_engine, SCHEMA)
    try:
        _provision(client, monkeypatch, SLUG, ADMIN_EMAIL)
        cur = db_engine.cursor()
        pw_hash = generate_password_hash(EMP_PASSWORD)
        for emp_id, email in EMPLOYEES.items():
            enc_email, email_bidx = encrypt_contact("email", email)
            cur.execute(
                f'INSERT INTO "{SCHEMA}".employees (employee_id, name, email, email_bidx, password, '
                "force_pin_change) VALUES (%s,%s,%s,%s,%s,0)",
                (emp_id, "Staff " + emp_id, enc_email, email_bidx, pw_hash),
            )
        cur.close()
        with client.session_transaction() as sess:
            sess.clear()
        yield
    finally:
        _drop_schema(db_engine, SCHEMA)


@pytest.fixture
def production_login(monkeypatch):
    """A multi-company server with the emailed login code on; the code is
    captured instead of sent."""
    from flask import current_app
    import blueprints.auth as auth
    monkeypatch.setenv("LOGIN_ASKS_FOR_COMPANY", "true")
    monkeypatch.setitem(current_app.config, "MANDATORY_LOGIN_MFA", True)
    codes = []
    monkeypatch.setattr(auth, "send_mfa_login_email", lambda email, ident, role, _x, code: codes.append(code))
    return codes


def _sign_in(client, identifier, password, codes):
    """The landing page's form, then the emailed code; returns where the
    person lands."""
    resp = client.post("/login", data={"identifier": identifier, "password": password})
    assert resp.status_code == 302, "refused: " + identifier
    assert resp.headers["Location"].endswith("/mfa_verify")
    assert codes, "no login code was sent"
    resp = client.post(resp.headers["Location"], data={"otp_code": codes[-1]})
    assert resp.status_code == 302
    return resp.headers["Location"]


@pytest.mark.parametrize("identifier", [ADMIN_EMAIL, ADMIN_EMAIL.upper()])
def test_admin_email_lands_on_the_admin_dashboard(client, company, production_login, identifier):
    dest = _sign_in(client, identifier, ADMIN_PASSWORD, production_login)
    with client.session_transaction() as sess:
        assert sess.get("admin_logged_in") is True
        assert sess.get("tenant_slug") == SLUG
    assert dest.endswith("/admin")
    assert client.get(dest).status_code == 200


@pytest.mark.parametrize("typed,stored", [
    ("LLC001", "LLC001"), ("llc001", "LLC001"),
    ("llc-two", "llc-two"), ("LLC-TWO", "llc-two"),
    ("Llc003", "Llc003"), ("LLC003", "Llc003"), ("llc003", "Llc003"),
    ("llc_staff@test.local", "LLC001"), ("Llc_Two@Test.local", "llc-two"),
])
def test_employee_id_or_email_lands_on_the_employee_portal(client, company, production_login, typed, stored):
    dest = _sign_in(client, typed, EMP_PASSWORD, production_login)
    with client.session_transaction() as sess:
        assert sess.get("employee_id") == stored
        assert sess.get("tenant_slug") == SLUG
        assert not sess.get("admin_logged_in")
    assert "employee_portal" in dest


def test_ids_that_differ_only_in_case_need_the_exact_spelling(client, company, production_login):
    assert client.post("/login", data={"identifier": "Dup7", "password": EMP_PASSWORD}).status_code == 200
    with client.session_transaction() as sess:
        assert not sess.get("employee_id")
    _sign_in(client, "DUP7", EMP_PASSWORD, production_login)
    with client.session_transaction() as sess:
        assert sess.get("employee_id") == "DUP7"


def test_wrong_password_names_both_kinds_of_sign_in(client, company, production_login):
    resp = client.post("/login", data={"identifier": "llc-two", "password": "Not-The-Password-1"})
    assert resp.status_code == 200
    assert b"Invalid credentials. Check your email or employee ID and password." in resp.data
    assert not production_login


def test_company_login_page_still_takes_any_case(client, company, production_login):
    resp = client.post(f"/{SLUG}/login", data={"identifier": "llc003", "password": EMP_PASSWORD})
    assert resp.status_code == 302 and resp.headers["Location"] == f"/{SLUG}/mfa_verify"


def test_sign_in_page_asks_for_email_or_employee_id(client):
    html = client.get("/login").get_data(as_text=True)
    assert "Email or Employee ID" in html
    assert "leave this blank" not in html


@pytest.mark.parametrize("typed,stored", [("llc-two", "llc-two"), ("LLC003", "Llc003"), ("llc001", "LLC001")])
def test_app_sign_in_takes_an_id_in_any_case(client, company, monkeypatch, typed, stored):
    monkeypatch.setenv("LOGIN_ASKS_FOR_COMPANY", "true")
    resp = client.post("/api/signin", json={"identifier": typed, "password": EMP_PASSWORD})
    body = resp.get_json()
    assert resp.status_code == 200 and body["account"] == "employee"
    assert body["company_slug"] == SLUG and body["employee_id"] == stored
