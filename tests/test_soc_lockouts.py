"""SOC console, Response -> Locked accounts: a company account locked by wrong
passwords (utils/auth.py), the evidence an analyst checks, and the unlock.

The lockout itself is produced by the real sign-in route (/api/login), so these
tests prove the console reads and lifts the same lock the app enforces.
"""
import datetime

import pytest

from tests import test_soc_console as _console
from tests.test_soc_console import PUBLIC_IP, add_event
from utils.auth import _LOGIN_MAX_ATTEMPTS, _mask_identifier, generate_password_hash
from utils.soc_db import list_tenants

# The console tests' autouse reset (SOC env vars, captured sign-in codes, caches).
_fresh_soc_state = _console._fresh_soc_state
soc = _console.soc

COMPANY = "att-test-suite"              # the suite's own company (tests/conftest.py)
VICTIM, PASSWORD = "lock_victim", "Victim@Pass1"
OTHER_IP = "45.33.32.157"


@pytest.fixture
def victim(db_engine):
    """An admin account of the suite's company with no failures on record."""
    cur = db_engine.cursor()
    names = (VICTIM, "Lock_Victim", "lo_other__m", "ghost_name", "stale_name")

    def clean():
        cur.execute("DELETE FROM login_attempts WHERE identifier = ANY(%s)", (list(names),))
        cur.execute("DELETE FROM known_login_ips WHERE identifier = ANY(%s)", (list(names),))
        cur.execute("DELETE FROM admin_users WHERE username=%s", (VICTIM,))
    clean()
    cur.execute("INSERT INTO admin_users (username, password, email, is_active) VALUES (%s,%s,%s,1)",
                (VICTIM, generate_password_hash(PASSWORD), "victim@test.local"))
    yield cur
    clean()
    cur.close()


@pytest.fixture
def app_client(client):
    """A plain test client for the company sign-ins. Not `client` itself: that one
    keeps its last request context open (a `with` block), and the console's own
    client then shares that request's `g`, so the console's session check can see
    the company request's state instead of its own. Depends on `client` for the
    suite's TESTING config (CSRF and rate limits off)."""
    return _console.flask_app.test_client()


def sign_in(client, password, ip=PUBLIC_IP, name=VICTIM):
    return client.post(f"/{COMPANY}/api/login", json={"username": name, "password": password},
                       environ_base={"REMOTE_ADDR": ip})


def company_id():
    return next(t for t in list_tenants() if t["slug"] == COMPANY)["id"]


def listed(c):
    d = c.get("/socperson/api/lockouts").get_json()
    assert "accounts" in d, d
    return {a["identifier"]: a for a in d["accounts"]}


def evidence(c, tenant_id, identifier=VICTIM):
    r = c.get("/socperson/api/lockouts/evidence", query_string={"tenant_id": tenant_id, "identifier": identifier})
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()["evidence"]


def unlock(c, tenant_id, reason="Called them: their own typos", identifier=VICTIM):
    return c.post("/socperson/api/lockouts/unlock", json={"tenant_id": tenant_id, "identifier": identifier, "reason": reason})


def last_unlock_audit(db):
    cur = db.cursor()
    cur.execute("SELECT actor, target, detail FROM att_master.soc_audit_log WHERE action='unlock_account' "
                "ORDER BY id DESC LIMIT 1")
    row = cur.fetchone()
    cur.close()
    return row


class TestLockedAccounts:
    def test_a_real_lockout_is_listed_investigated_and_lifted(self, soc, app_client, victim, db_engine):
        for _ in range(_LOGIN_MAX_ATTEMPTS):
            assert sign_in(app_client, "wrong password").status_code == 401
        # Locked: even the right password is refused.
        assert sign_in(app_client, PASSWORD).status_code == 429

        c, _ = soc("ann", "analyst")
        a = listed(c)[VICTIM]
        assert (a["slug"], a["account"], a["active"], a["locked"], a["failed"]) == (COMPANY, "admin", True, True, _LOGIN_MAX_ATTEMPTS)
        assert 0 < a["seconds_left"] <= 15 * 60
        assert [(p["type"], p["label"], p["locked"]) for p in a["places"]] == [("admin", "Website / admin app", True)]

        e = evidence(c, a["tenant_id"])
        assert e["failures"] == _LOGIN_MAX_ATTEMPTS and e["masked"] == _mask_identifier(VICTIM)
        assert [(x["ip"], x["failures"], x["known_since"], x["places"]) for x in e["addresses"]] == \
            [(PUBLIC_IP, _LOGIN_MAX_ATTEMPTS, None, ["Website / admin app"])]

        # A reason is required.
        assert unlock(c, a["tenant_id"], reason="").status_code == 400
        assert listed(c)[VICTIM]["locked"]
        r = unlock(c, a["tenant_id"])
        assert r.status_code == 200, r.get_data(as_text=True)

        # The person signs in again, and the account is off the list.
        assert sign_in(app_client, PASSWORD).status_code == 200
        assert VICTIM not in listed(c)
        actor, target, detail = last_unlock_audit(db_engine)
        assert (actor, target) == ("ann", f"{COMPANY}:{VICTIM}")
        assert detail == f"Called them: their own typos | Website / admin app: {_LOGIN_MAX_ATTEMPTS} failed, locked"

    def test_unlocking_resets_the_count_so_one_typo_does_not_lock_again(self, soc, app_client, victim):
        for _ in range(_LOGIN_MAX_ATTEMPTS):
            sign_in(app_client, "wrong password")
        c, _ = soc("ann", "analyst")
        assert unlock(c, listed(c)[VICTIM]["tenant_id"]).status_code == 200
        assert sign_in(app_client, "one more typo").status_code == 401
        assert sign_in(app_client, PASSWORD).status_code == 200

    def test_an_expired_lock_still_over_the_limit_is_listed_until_it_goes_stale(self, soc, victim):
        cur = victim
        cur.execute("INSERT INTO login_attempts (identifier, attempt_type, failed_count, last_attempt, locked_until) "
                    "VALUES (%s,'employee',%s,NOW(),NOW() - INTERVAL '1 day')", (VICTIM, _LOGIN_MAX_ATTEMPTS + 1))
        cur.execute("INSERT INTO login_attempts (identifier, attempt_type, failed_count, last_attempt) "
                    "VALUES ('stale_name','admin',%s,NOW() - INTERVAL '8 days')", (_LOGIN_MAX_ATTEMPTS,))
        cur.execute("INSERT INTO login_attempts (identifier, attempt_type, failed_count, last_attempt) "
                    "VALUES ('ghost_name','admin',1,NOW())")              # under the limit, never locked
        c, _ = soc("vic", "viewer")
        accounts = listed(c)
        a = accounts[VICTIM]
        assert not a["locked"] and a["seconds_left"] == 0
        assert [(p["label"], p["locked"]) for p in a["places"]] == [("Employee app", False)]
        assert "stale_name" not in accounts and "ghost_name" not in accounts

    def test_locked_now_comes_first_and_case_variants_name_their_account(self, soc, app_client, victim):
        cur = victim
        cur.execute("INSERT INTO login_attempts (identifier, attempt_type, failed_count, last_attempt) "
                    "VALUES ('Lock_Victim','admin',%s,NOW())", (_LOGIN_MAX_ATTEMPTS,))     # newer, but not locked now
        # locked_until is on the app's clock, as utils/auth.py writes it.
        cur.execute("INSERT INTO login_attempts (identifier, attempt_type, failed_count, last_attempt, locked_until) "
                    "VALUES ('ghost_name','admin',%s,NOW() - INTERVAL '5 minutes',%s)",
                    (_LOGIN_MAX_ATTEMPTS, datetime.datetime.now() + datetime.timedelta(minutes=10)))
        c, _ = soc("vic", "viewer")
        rows = c.get("/socperson/api/lockouts").get_json()
        order = [a["identifier"] for a in rows["accounts"] if a["identifier"] in ("Lock_Victim", "ghost_name")]
        assert order == ["ghost_name", "Lock_Victim"] and rows["locked_now"] >= 1
        accounts = listed(c)
        # A phone keyboard's capital letter is still that admin's sign-in name ...
        assert accounts["Lock_Victim"]["account"] == "admin"
        # ... and a name no account has is said to be one.
        assert accounts["ghost_name"]["account"] is None and accounts["ghost_name"]["active"] is None

    def test_evidence_is_this_company_and_says_which_addresses_the_account_has_used(self, soc, app_client, victim, db_engine):
        cur = victim
        for _ in range(2):
            sign_in(app_client, "wrong password")
        sign_in(app_client, "wrong password", ip=OTHER_IP)
        cur.execute("INSERT INTO known_login_ips (identifier, attempt_type, ip_address) VALUES (%s,'admin',%s)",
                    (VICTIM, OTHER_IP))
        masked = _mask_identifier(VICTIM)
        add_event(db_engine, "auth.failure", ip="45.33.32.158", identifier=masked, path="/api/login", tenant="other-co")
        add_event(db_engine, "auth.failure", ip="45.33.32.158", identifier=masked, path="/api/login",
                  tenant=COMPANY, minutes_ago=60 * 24 * 8)            # outside the window
        c, _ = soc("vic", "viewer")
        tid = company_id()
        e = evidence(c, tid)
        assert e["account"] == "admin" and e["failures"] == 3 and e["known_addresses"] == 1
        assert [(x["ip"], x["failures"], x["known_since"] is not None) for x in e["addresses"]] == \
            [(PUBLIC_IP, 2, False), (OTHER_IP, 1, True)]
        assert e["look_alikes"] == 0
        # Another name in the company with the same mask: the page must say so.
        cur.execute("INSERT INTO login_attempts (identifier, attempt_type, failed_count) VALUES ('lo_other__m','admin',1)")
        assert _mask_identifier("lo_other__m") == masked
        assert evidence(c, tid)["look_alikes"] == 1

    def test_viewer_sees_but_cannot_unlock(self, soc, app_client, victim, db_engine):
        for _ in range(_LOGIN_MAX_ATTEMPTS):
            sign_in(app_client, "wrong password")
        c, _ = soc("vic", "viewer")
        tid = listed(c)[VICTIM]["tenant_id"]
        assert unlock(c, tid).status_code == 403
        assert listed(c)[VICTIM]["locked"]

    def test_bad_requests_are_refused_and_nothing_to_clear_is_said(self, soc, victim, db_engine):
        c, _ = soc("ann", "analyst")
        tid = company_id()
        for body in ({"tenant_id": tid, "identifier": 42, "reason": "fine reason"},
                     {"tenant_id": tid, "identifier": VICTIM, "reason": ["x"]},
                     {"tenant_id": tid, "identifier": "x" * 151, "reason": "fine reason"},
                     {"tenant_id": 999999, "identifier": VICTIM, "reason": "fine reason"},
                     {"tenant_id": "abc", "identifier": VICTIM, "reason": "fine reason"}):
            r = c.post("/socperson/api/lockouts/unlock", json=body)
            assert r.status_code == 400, (body, r.status_code)
        r = unlock(c, tid)
        assert r.status_code == 400 and "no lockout" in r.get_json()["msg"]
        assert last_unlock_audit(db_engine)[2].endswith("| nothing on record")
        for q in ({"tenant_id": tid}, {"tenant_id": 999999, "identifier": VICTIM}, {"tenant_id": tid, "identifier": "x" * 151}):
            assert c.get("/socperson/api/lockouts/evidence", query_string=q).status_code == 400, q

    def test_your_test_accounts_are_listed_and_marked(self, soc, app_client, victim, monkeypatch):
        monkeypatch.setenv("SOC_TEST_ACCOUNTS", VICTIM)
        for _ in range(_LOGIN_MAX_ATTEMPTS):
            sign_in(app_client, "wrong password")
        c, _ = soc("ann", "analyst")
        assert listed(c)[VICTIM]["testing"] is True
