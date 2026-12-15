"""The paid AI endpoints are limited per signed-in account as well as per
address (security review 2026-12-15): per address alone, one person on two
networks got two allowances."""
import pytest

from extensions import app as flask_app, limiter
from utils.client_ip import account_rate_key


@pytest.fixture
def limits_on():
    flask_app.config["RATELIMIT_ENABLED"] = True
    limiter.enabled = True
    limiter.reset()
    yield
    limiter.reset()
    limiter.enabled = False
    flask_app.config["RATELIMIT_ENABLED"] = False


def _as_employee(client, emp_id):
    with client.session_transaction() as sess:
        sess.clear()
        sess["employee_id"] = emp_id
        sess["role"] = "employee"


def _chat(client, address):
    return client.post("/api/employee/chat", json={"message": "How many leave days do I have?"},
                       environ_base={"REMOTE_ADDR": address})


def test_one_account_on_two_networks_shares_one_allowance(client, seed_employee, limits_on):
    _as_employee(client, seed_employee["employee_id"])
    for _ in range(6):                                    # 6 a minute
        assert _chat(client, "8.8.8.8").status_code == 200
    assert _chat(client, "1.1.1.1").status_code == 429


def test_another_account_on_the_same_network_has_its_own(client, seed_employee, seed_assigned_employee, limits_on):
    _as_employee(client, seed_employee["employee_id"])
    for _ in range(5):
        assert _chat(client, "9.9.9.9").status_code == 200
    _as_employee(client, seed_assigned_employee["employee_id"])
    assert _chat(client, "9.9.9.9").status_code == 200   # the address still has one left; this account has six


def test_the_key_names_the_company_and_the_account():
    from flask import g
    with flask_app.test_request_context(environ_base={"REMOTE_ADDR": "8.8.8.8"}):
        assert account_rate_key() == "8.8.8.8"           # nobody signed in: the address
        g.tenant_db = "acme_db"
        g.auth_identity = "EMP001"
        assert account_rate_key() == "account|acme_db|EMP001"
