"""Security review 2026-12-15: billing and alerts.

  - Auto-Debit confirm activates only a set-up waiting for it: a cancelled
    mandate keeps its subscription id, and replaying that set-up's signed
    confirmation switched it back on and took a locked company back to
    "current" with no mandate behind it.
  - REQUIRE_PAYOUT_2FA is loaded (it never was, so the payout step-up was
    always off) and is on when unset; the Approve & Send form post goes back
    to Settings with a message instead of a JSON 403.
  - Unhandled-error tracebacks go to the operators (ERROR_ALERT_EMAIL, else
    SECURITY_ALERT_EMAIL), never to a company's admin-panel accounts.
"""
import secrets

import pytest

import app_setup.errors as errors
from extensions import app as flask_app
from tests.test_auto_debit import (  # noqa: F401 -- clean_mandate is a fixture
    TENANT_SCHEMA, _admin_session, _get_mandate_row, _insert_mandate, clean_mandate,
)

pytestmark = pytest.mark.usefixtures("razorpay_demo_mode")


def _confirm(client, sub_id):
    return client.post("/api/auto_debit/confirm", json={
        "razorpay_subscription_id": sub_id, "razorpay_payment_id": "pay_x", "razorpay_signature": "sig_x"})


@pytest.fixture
def locked_company(db_engine):
    """The suite's company, past due and locked, put back afterwards."""
    cur = db_engine.cursor()
    cur.execute("SELECT subscription_status, billing_state FROM att_master.tenants WHERE db_name=%s",
                (TENANT_SCHEMA,))
    before = cur.fetchone()
    cur.execute("UPDATE att_master.tenants SET subscription_status='past_due', billing_state='locked' "
                "WHERE db_name=%s", (TENANT_SCHEMA,))
    yield cur
    cur.execute("UPDATE att_master.tenants SET subscription_status=%s, billing_state=%s WHERE db_name=%s",
                (*before, TENANT_SCHEMA))
    cur.close()


def _company_state(cur):
    cur.execute("SELECT subscription_status, billing_state FROM att_master.tenants WHERE db_name=%s",
                (TENANT_SCHEMA,))
    return cur.fetchone()


@pytest.mark.usefixtures("clean_mandate")
class TestAutoDebitConfirm:
    def test_a_cancelled_set_up_cannot_be_confirmed_again(self, client, db_engine, seed_admin, locked_company):
        sub_id = "demo_sub_" + secrets.token_hex(4)
        _insert_mandate(db_engine, subscription_id=sub_id, status="cancelled")
        _admin_session(client, seed_admin["username"])
        resp = _confirm(client, sub_id)
        assert resp.status_code == 409 and resp.get_json()["ok"] is False
        assert _get_mandate_row(db_engine)[0] == "cancelled"
        assert _company_state(locked_company) == ("past_due", "locked")

    def test_a_second_confirm_changes_nothing(self, client, db_engine, seed_admin, locked_company):
        sub_id = "demo_sub_" + secrets.token_hex(4)
        _insert_mandate(db_engine, subscription_id=sub_id, status="pending")
        _admin_session(client, seed_admin["username"])
        assert _confirm(client, sub_id).get_json() == {"ok": True}
        assert _company_state(locked_company) == ("active", "current")
        # Billing moves on (a later lock); the browser re-sends the old confirmation.
        locked_company.execute("UPDATE att_master.tenants SET subscription_status='past_due', "
                               "billing_state='locked' WHERE db_name=%s", (TENANT_SCHEMA,))
        assert _confirm(client, sub_id).get_json() == {"ok": True, "already_active": True}
        assert _company_state(locked_company) == ("past_due", "locked")


class TestPayoutStepUp:
    def test_it_is_on_when_the_setting_is_missing(self, client, seed_admin):
        _admin_session(client, seed_admin["username"])
        saved = flask_app.config.pop("REQUIRE_PAYOUT_2FA")
        try:
            assert client.get("/api/payout/bank_config").status_code == 403
        finally:
            flask_app.config["REQUIRE_PAYOUT_2FA"] = saved

    def test_approve_without_it_goes_back_to_settings_with_a_reason(self, client, seed_admin):
        _admin_session(client, seed_admin["username"])
        flask_app.config["REQUIRE_PAYOUT_2FA"] = True
        try:
            resp = client.post("/disbursement/1/approve")
        finally:
            flask_app.config["REQUIRE_PAYOUT_2FA"] = False
        assert resp.status_code == 302 and "/settings?tab=payroll" in resp.headers["Location"]
        with client.session_transaction() as sess:
            assert any("authenticator code" in msg for _cat, msg in sess.get("_flashes", []))


class TestErrorAlerts:
    @pytest.fixture
    def sent(self, monkeypatch):
        outbox = []
        errors._error_alert_cache.clear()
        monkeypatch.setattr(errors, "send_email_async", lambda to, subject, body, cfg: outbox.append((to, cfg)))
        monkeypatch.setattr(errors, "env_email_config", lambda: {"host": "server-smtp"})
        monkeypatch.setattr(errors, "get_email_config", lambda: {"host": "company-smtp"})
        monkeypatch.delenv("ERROR_ALERT_EMAIL", raising=False)
        monkeypatch.delenv("SECURITY_ALERT_EMAIL", raising=False)
        yield outbox
        errors._error_alert_cache.clear()

    def _fail(self, line):
        with flask_app.test_request_context("/somewhere"):
            errors._alert_on_error(f"Traceback (most recent call last):\n  ...\n{line}", context="/somewhere")

    def test_tracebacks_go_to_the_operators_through_the_servers_mail(self, sent, monkeypatch, seed_admin):
        monkeypatch.setenv("ERROR_ALERT_EMAIL", "oncall@platform.test, second@platform.test")
        self._fail("ValueError: one")
        assert sent == [("oncall@platform.test", {"host": "server-smtp"}),
                        ("second@platform.test", {"host": "server-smtp"})]

    def test_security_alert_recipients_are_the_fallback(self, sent, monkeypatch):
        monkeypatch.setenv("SECURITY_ALERT_EMAIL", "secops@platform.test")
        self._fail("ValueError: two")
        assert [to for to, _cfg in sent] == ["secops@platform.test"]

    def test_with_no_operator_list_nobody_is_emailed(self, sent, seed_admin):
        # seed_admin has an email on file: before, it (and any HR or manager
        # login) received the traceback.
        self._fail("ValueError: three")
        assert sent == []
