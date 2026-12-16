"""Security review 2026-12-15: changing the bank account salary is paid into
needs the current password, and the employee is emailed (utils/bank_change.py).

Before, a signed-in session alone -- the website's cookie or the app's Bearer
token -- could point the next salary payment at another account, and nobody
was told. Saving the same form with only Aadhaar/PAN/UAN changes still asks
for nothing.
"""
import datetime
import hashlib
import json
import secrets

import pytest

from extensions import app as flask_app, limiter
from utils import email_utils
from utils.helpers import decrypt_pii, encrypt_pii

OLD = {"bank_name": "Old Bank", "bank_account": "111122223333", "bank_ifsc": "SBIN0000001"}
NEW = {"bank_name": "New Bank", "bank_account": "999988887777", "bank_ifsc": "hdfc0000002"}
APP_REFUSAL = ("Enter your current password to change bank details. "
               "If your app has no password field, update the app.")
SUBJECT = "Your salary bank account was changed"


@pytest.fixture
def mail(monkeypatch):
    """Every email queued, instead of queueing it."""
    sent = []
    monkeypatch.setattr(email_utils, "get_email_config", lambda: {"host": "smtp.test"})
    monkeypatch.setattr(email_utils, "send_email_async",
                        lambda to, subject, body, cfg, **_: sent.append((to, subject, body)))
    return sent


@pytest.fixture
def employee(db_engine, seed_employee):
    """seed_employee with bank details and IDs on file."""
    cur = db_engine.cursor()
    cur.execute("UPDATE employees SET bank_name=%s, bank_account=%s, bank_ifsc=%s, aadhar_number=%s, "
                "pan_number=%s, uan_number=%s WHERE employee_id=%s",
                (encrypt_pii(OLD["bank_name"]), encrypt_pii(OLD["bank_account"]), encrypt_pii(OLD["bank_ifsc"]),
                 encrypt_pii("123412341234"), encrypt_pii("ABCDE1234F"), encrypt_pii("100200300400"),
                 seed_employee["employee_id"]))
    cur.close()
    return seed_employee


def _row(db_engine, emp_id):
    cur = db_engine.cursor()
    cur.execute("SELECT bank_name, bank_account, bank_ifsc, aadhar_number FROM employees WHERE employee_id=%s",
                (emp_id,))
    row = cur.fetchone()
    cur.close()
    return dict(zip(("bank_name", "bank_account", "bank_ifsc", "aadhar_number"), (decrypt_pii(v) for v in row)))


def _bank(db_engine, emp_id):
    row = _row(db_engine, emp_id)
    return {k: row[k] for k in OLD}


def _last_event_id(db_engine):
    cur = db_engine.cursor()
    cur.execute("SELECT COALESCE(MAX(id), 0) FROM public.security_events")
    value = cur.fetchone()[0]
    cur.close()
    return value


def _refusals(db_engine, since):
    cur = db_engine.cursor()
    cur.execute("SELECT identifier, extra_json FROM public.security_events "
                "WHERE id > %s AND event_type='employee.bank_change_refused'", (since,))
    rows = cur.fetchall()
    cur.close()
    return [(ident, json.loads(extra) if extra else {}) for ident, extra in rows]


def _web_form(bank, password=None, aadhar="123412341234"):
    data = {**bank, "aadhar_number": aadhar, "pan_number": "ABCDE1234F", "uan_number": "100200300400"}
    if password is not None:
        data["current_password"] = password
    return data


def _sign_in_employee(client, employee):
    """A real sign-in, so the session carries the credential it was opened with."""
    r = client.post("/login", data={"identifier": employee["employee_id"], "password": employee["password"]})
    assert r.status_code == 302 and "employee_portal" in r.headers["Location"]


def _employee_token(db_engine, emp_id):
    raw = secrets.token_hex(32)
    cur = db_engine.cursor()
    cur.execute("INSERT INTO api_tokens (identity, token, token_type, expires_at) VALUES (%s,%s,'employee',%s)",
                (emp_id, hashlib.sha256(raw.encode()).hexdigest(),
                 datetime.datetime.now() + datetime.timedelta(hours=1)))
    cur.close()
    return {"Authorization": f"Bearer {raw}"}


def _app_body(bank, password=None, aadhar="123412341234"):
    body = {**bank, "aadhar_number": aadhar, "pan_number": "ABCDE1234F", "uan_number": "100200300400"}
    if password is not None:
        body["current_password"] = password
    return body


def _assert_notice(mail, how):
    [(to, subject, body)] = mail
    assert to == "emp@test.local" and subject == SUBJECT
    assert "New Bank" in body and "XXXX7777" in body and NEW["bank_account"] not in body
    assert how in body and "If this wasn't you, tell HR immediately." in body


# ── web: /update_my_bank_details ─────────────────────────────────────────────

class TestWebBankChange:
    @pytest.mark.parametrize("password", [None, "", "not-my-password"])
    def test_without_the_right_password_nothing_changes(self, client, db_engine, employee, mail, password):
        _sign_in_employee(client, employee)
        since = _last_event_id(db_engine)
        r = client.post("/update_my_bank_details", data=_web_form(NEW, password, aadhar="999999999999"))
        assert r.status_code == 302 and r.headers["Location"].endswith("?bank_error=password#my-profile")
        assert _row(db_engine, employee["employee_id"]) == {**OLD, "aadhar_number": "123412341234"}
        assert mail == []
        [(ident, extra)] = _refusals(db_engine, since)
        assert ident == employee["employee_id"] and extra.get("channel") == "web"

    def test_with_the_password_it_changes_and_the_employee_is_told(self, client, db_engine, employee, mail):
        _sign_in_employee(client, employee)
        r = client.post("/update_my_bank_details", data=_web_form(NEW, employee["password"]))
        assert r.headers["Location"].endswith("?bank_saved=1#my-profile")
        assert _bank(db_engine, employee["employee_id"]) == {**NEW, "bank_ifsc": "HDFC0000002"}
        _assert_notice(mail, "You, on the HRZEST website")
        cur = db_engine.cursor()
        cur.execute("SELECT COUNT(*) FROM audit_logs WHERE action='update_bank_details' AND target_id=%s",
                    (employee["employee_id"],))
        assert cur.fetchone()[0] == 1
        cur.close()

    def test_aadhaar_only_needs_no_password_and_sends_nothing(self, client, db_engine, employee, mail):
        _sign_in_employee(client, employee)
        # The form posts the bank values back as shown (the IFSC in any case).
        r = client.post("/update_my_bank_details",
                        data=_web_form({**OLD, "bank_ifsc": "sbin0000001"}, aadhar="999999999999"))
        assert r.headers["Location"].endswith("?bank_saved=1#my-profile")
        assert _row(db_engine, employee["employee_id"]) == {**OLD, "aadhar_number": "999999999999"}
        assert mail == []

    def test_an_account_without_a_password_is_sent_to_hr(self, client, db_engine, employee, mail):
        with client.session_transaction() as sess:       # e.g. never given one; no sign-in stamp
            sess["employee_id"] = employee["employee_id"]
        cur = db_engine.cursor()
        cur.execute("UPDATE employees SET password=NULL WHERE employee_id=%s", (employee["employee_id"],))
        cur.close()
        r = client.post("/update_my_bank_details", data=_web_form(NEW, "anything"))
        assert r.headers["Location"].endswith("?bank_error=no_password#my-profile")
        assert _bank(db_engine, employee["employee_id"]) == OLD and mail == []

    def test_the_profile_page_says_why_and_asks_for_the_password(self, client, employee):
        _sign_in_employee(client, employee)
        page = client.get("/employee_portal?bank_error=password").get_data(as_text=True)
        assert "Bank details not changed: enter your current password" in page
        assert 'name="current_password" autocomplete="current-password"' in " ".join(page.split())
        page = client.get("/employee_portal?bank_error=no_password").get_data(as_text=True)
        assert "Ask HR to update your bank details." in page


class TestOwnerAdminsOwnProfile:
    """The owner admin using their own linked employee record confirms with
    the admin password they signed in with, not the employee row's."""

    @pytest.fixture
    def owner(self, client, db_engine, seed_admin, employee):
        cur = db_engine.cursor()
        cur.execute("UPDATE admin_users SET linked_employee_id=%s, role=NULL WHERE username=%s",
                    (employee["employee_id"], seed_admin["username"]))
        cur.close()
        r = client.post("/login", data={"identifier": seed_admin["username"], "password": seed_admin["password"]})
        assert r.status_code == 302
        return seed_admin

    def test_the_employee_rows_password_is_not_enough(self, client, db_engine, owner, employee, mail):
        r = client.post("/update_my_bank_details", data=_web_form(NEW, employee["password"]))
        assert "bank_error=password" in r.headers["Location"]
        assert _bank(db_engine, employee["employee_id"]) == OLD and mail == []

    def test_the_admin_password_changes_it(self, client, db_engine, owner, employee, mail):
        r = client.post("/update_my_bank_details", data=_web_form(NEW, owner["password"]))
        assert "bank_saved=1" in r.headers["Location"]
        assert _bank(db_engine, employee["employee_id"])["bank_account"] == NEW["bank_account"]
        assert len(mail) == 1


# ── app: POST /api/employee/bank_details ─────────────────────────────────────

class TestAppBankChange:
    @pytest.mark.parametrize("password", [None, "", "not-my-password", 123456])
    def test_without_the_right_password_nothing_changes(self, client, db_engine, employee, mail, password):
        since = _last_event_id(db_engine)
        r = client.post("/api/employee/bank_details", json=_app_body(NEW, password, aadhar="999999999999"),
                        headers=_employee_token(db_engine, employee["employee_id"]))
        assert r.status_code == 403
        assert r.get_json() == {"ok": False, "msg": APP_REFUSAL}
        assert _row(db_engine, employee["employee_id"]) == {**OLD, "aadhar_number": "123412341234"}
        assert mail == []
        [(ident, extra)] = _refusals(db_engine, since)
        assert ident == employee["employee_id"] and extra.get("channel") == "app"

    def test_with_the_password_it_changes_and_the_employee_is_told(self, client, db_engine, employee, mail):
        r = client.post("/api/employee/bank_details", json=_app_body(NEW, employee["password"]),
                        headers=_employee_token(db_engine, employee["employee_id"]))
        assert r.status_code == 200 and r.get_json()["ok"] is True
        assert _bank(db_engine, employee["employee_id"]) == {**NEW, "bank_ifsc": "HDFC0000002"}
        _assert_notice(mail, "You, in the HRZEST app")

    def test_aadhaar_only_needs_no_password_and_sends_nothing(self, client, db_engine, employee, mail):
        r = client.post("/api/employee/bank_details", json=_app_body(OLD, aadhar="999999999999"),
                        headers=_employee_token(db_engine, employee["employee_id"]))
        assert r.status_code == 200
        assert _row(db_engine, employee["employee_id"]) == {**OLD, "aadhar_number": "999999999999"}
        assert mail == []

    def test_no_email_on_file_still_saves(self, client, db_engine, employee, mail):
        cur = db_engine.cursor()
        cur.execute("UPDATE employees SET email=NULL WHERE employee_id=%s", (employee["employee_id"],))
        cur.close()
        r = client.post("/api/employee/bank_details", json=_app_body(NEW, employee["password"]),
                        headers=_employee_token(db_engine, employee["employee_id"]))
        assert r.status_code == 200 and mail == []
        assert _bank(db_engine, employee["employee_id"])["bank_account"] == NEW["bank_account"]

    def test_the_owner_admins_token_confirms_with_the_admin_password(self, client, db_engine, seed_admin,
                                                                     employee, mail):
        from tests.test_owner_admin_token_as_employee import _link, _token
        _link(db_engine, seed_admin["username"], employee["employee_id"])
        headers = {"Authorization": f"Bearer {_token(db_engine, seed_admin['username'])}"}
        r = client.post("/api/employee/bank_details", json=_app_body(NEW, employee["password"]), headers=headers)
        assert r.status_code == 403 and _bank(db_engine, employee["employee_id"]) == OLD
        r = client.post("/api/employee/bank_details", json=_app_body(NEW, seed_admin["password"]), headers=headers)
        assert r.status_code == 200 and len(mail) == 1
        cur = db_engine.cursor()
        cur.execute("DELETE FROM api_tokens WHERE identity=%s", (seed_admin["username"],))
        cur.close()


# ── password guessing through these routes ──────────────────────────────────

@pytest.fixture
def limits_on(db_engine):
    import utils.waf as waf
    ip = "203.0.113.215"
    flask_app.config["RATELIMIT_ENABLED"] = True
    limiter.enabled = True
    limiter.reset()
    yield ip
    limiter.reset()
    limiter.enabled = False
    flask_app.config["RATELIMIT_ENABLED"] = False
    waf._breach_log.pop(ip, None)
    cur = db_engine.cursor()
    cur.execute("DELETE FROM banned_ips WHERE ip=%s", (ip,))
    cur.execute("DELETE FROM att_master.soc_ban_reviews WHERE ip=%s", (ip,))
    cur.close()


def test_the_app_route_is_rate_limited(client, db_engine, employee, mail, limits_on):
    headers = _employee_token(db_engine, employee["employee_id"])
    codes = [client.post("/api/employee/bank_details", json=_app_body(NEW, f"guess-{i}"), headers=headers,
                         environ_overrides={"REMOTE_ADDR": limits_on}).status_code for i in range(6)]
    assert codes == [403] * 5 + [429]


def test_both_routes_count_guesses_by_address_not_by_device():
    """Each request on a stolen session mints a signed-in device token: a
    bucket per token would multiply the guesses (utils/device_id.py)."""
    from utils import device_id
    for path in ("/update_my_bank_details", "/api/employee/bank_details", "/api/v1/employee/bank_details"):
        assert device_id.is_credential_path(path), path


def test_the_web_route_is_rate_limited(client, db_engine, employee, mail, limits_on):
    with client.session_transaction() as sess:
        sess["employee_id"] = employee["employee_id"]
    codes = [client.post("/update_my_bank_details", data=_web_form(NEW, f"guess-{i}"),
                         environ_overrides={"REMOTE_ADDR": limits_on}).status_code for i in range(6)]
    assert codes == [302] * 5 + [429]


# ── HR / admin ───────────────────────────────────────────────────────────────

def test_the_admin_edit_form_does_not_touch_bank_details(client, db_engine, seed_admin, employee, mail):
    """HR and admins have no screen that edits an existing employee's bank
    details, so a self-service change is the only kind there is to tell the
    employee about. Bank fields slipped into the edit form are ignored."""
    client.post("/login", data={"identifier": seed_admin["username"], "password": seed_admin["password"]})
    r = client.post("/edit_employee", data={"emp_id": employee["employee_id"], "name": employee["name"],
                                            "email": "emp@test.local", **NEW})
    assert r.status_code == 302
    assert _bank(db_engine, employee["employee_id"]) == OLD
    assert [m for m in mail if m[1] == SUBJECT] == []
