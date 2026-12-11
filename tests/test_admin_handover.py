# -*- coding: utf-8 -*-
"""Delete my admin account -- only after choosing the new Administrator
(owner's request, 2026-12-01; blueprints/admin_handover.py)."""
import pytest

import blueprints.admin_handover as handover
from tests.test_admin_views_routes import _admin_session

URL = "/profile/delete_account"
GOOD = {"successor": "emp:TST001", "password": "Kettle@Orbit-2026", "confirm": "DELETE"}


@pytest.fixture
def owner(client, seed_admin, seed_employee):
    _admin_session(client, seed_admin["username"])
    return client


@pytest.fixture
def mail(monkeypatch):
    sent = []
    monkeypatch.setattr(handover, "get_email_config", lambda: {"smtp_host": "x"})
    monkeypatch.setattr(handover, "send_email_smtp", lambda to, subject, body, cfg: sent.append((to, subject, body)))
    return sent


def _admin(db_engine, username):
    cur = db_engine.cursor()
    cur.execute("SELECT role, email, linked_employee_id, reset_token IS NOT NULL FROM admin_users WHERE username=%s",
                (username,))
    row = cur.fetchone()
    cur.close()
    return row


def _flashes(client):
    with client.session_transaction() as sess:
        return [m for _, m in sess.get("_flashes", [])], bool(sess.get("admin_logged_in"))


def test_the_page_lists_who_can_take_over(owner):
    html = owner.get(URL).get_data(as_text=True)
    assert 'value="emp:TST001"' in html and "Test Employee (TST001)" in html
    assert 'name="password"' in html and "Type DELETE to confirm" in html
    assert "/profile/delete_account" in owner.get("/profile").get_data(as_text=True)


def test_only_the_administrator_can_use_it(client, seed_admin):
    _admin_session(client, seed_admin["username"], role="hr")
    assert client.get(URL).status_code in (302, 403)


@pytest.mark.parametrize("change, reason", [
    ({"successor": ""}, "Choose the new Administrator:"),
    ({"confirm": "delete me"}, "Not confirmed:"),
    ({"password": "wrong"}, "Wrong password:"),
    ({"successor": "emp:NOBODY"}, "Choose the new Administrator:"),
])
def test_refused_with_the_reason_and_nothing_changes(owner, db_engine, mail, change, reason):
    resp = owner.post(URL, data={**GOOD, **change})
    assert resp.status_code == 400 and reason in resp.get_data(as_text=True)
    assert _admin(db_engine, "test_admin")[0] == "admin"
    assert mail == []


def test_an_employee_takes_over_and_gets_a_link_to_set_their_password(owner, db_engine, mail):
    resp = owner.post(URL, data=GOOD)
    assert resp.status_code == 302 and "/login" in resp.headers["Location"]
    assert _admin(db_engine, "test_admin") is None                          # the old login is gone
    assert _admin(db_engine, "emp@test.local") == ("admin", "emp@test.local", "TST001", True)
    to_new = [m for m in mail if m[0] == "emp@test.local"]
    assert to_new and "/admin_reset_password/" in to_new[0][2]
    assert any(m[0] == "admin@test.local" for m in mail)                    # the outgoing one is told
    messages, signed_in = _flashes(owner)
    assert not signed_in
    assert any(m.startswith("Your admin account was deleted. Test Employee is now the Administrator")
               for m in messages), messages
    assert owner.get("/profile").status_code == 302                         # signed out
    cur = db_engine.cursor()
    cur.execute("SELECT 1 FROM audit_logs WHERE action='admin_handover' AND target_id='emp@test.local'")
    assert cur.fetchone()
    cur.close()


def test_without_email_an_employee_cant_be_made_administrator(owner, db_engine, monkeypatch):
    monkeypatch.setattr(handover, "get_email_config", lambda: None)
    resp = owner.post(URL, data=GOOD)
    assert resp.status_code == 400 and "Email isn&#39;t set up:" in resp.get_data(as_text=True)
    assert _admin(db_engine, "test_admin")[0] == "admin" and _admin(db_engine, "emp@test.local") is None


def test_an_existing_login_is_promoted_and_keeps_its_password(owner, db_engine, monkeypatch):
    monkeypatch.setattr(handover, "get_email_config", lambda: None)
    cur = db_engine.cursor()
    cur.execute("INSERT INTO admin_users (username, password, role, email, is_active) "
                "VALUES ('hr_login', 'hash', 'hr', 'hr@test.local', 1)")
    db_engine.commit()
    resp = owner.post(URL, data={**GOOD, "successor": "admin:hr_login"})
    assert resp.status_code == 302
    cur.execute("SELECT role, password FROM admin_users WHERE username='hr_login'")
    assert cur.fetchone() == ("admin", "hash")
    cur.close()
    assert _admin(db_engine, "test_admin") is None
    messages, _ = _flashes(owner)
    assert any("We couldn't email them" in m for m in messages), messages


@pytest.mark.parametrize("action, kept", [("keep", True), ("delete", False)])
def test_own_employee_profile_is_kept_or_deleted(owner, db_engine, mail, action, kept):
    cur = db_engine.cursor()
    cur.execute("INSERT INTO employees (employee_id, name, email, password) VALUES ('OWN01', 'Owner', "
                "'owner@test.local', 'x')")
    cur.execute("UPDATE admin_users SET linked_employee_id='OWN01' WHERE username='test_admin'")
    db_engine.commit()
    html = owner.get(URL).get_data(as_text=True)
    assert "My employee profile (OWN01)" in html and 'value="emp:OWN01"' not in html   # can't hand over to yourself
    assert owner.post(URL, data={**GOOD, "own_profile": action}).status_code == 302
    cur.execute("SELECT 1 FROM employees WHERE employee_id='OWN01'")
    assert bool(cur.fetchone()) is kept
    cur.close()

