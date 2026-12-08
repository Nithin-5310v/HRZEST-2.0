"""Rule suppressions (utils/soc_suppressions.py): one detection rule silenced
for one address, range, account or finding, the alerts it holds back, and
the console API that adds and removes them."""
import pytest

from extensions import app as flask_app
from tests import test_soc_console as _console
from tests.test_soc_console import PUBLIC_IP, audit_actions
from utils import detections as det
from utils import soc_suppressions as sup
from utils.auth import _account_key

_fresh_soc_state = _console._fresh_soc_state
soc = _console.soc

OTHER_IP = "45.33.32.157"
RANGE = "45.33.32.0/24"


class Sink:
    def __init__(self):
        self.events = []

    def __call__(self, event_type, message, level="WARNING", **fields):
        self.events.append({"event_type": event_type, "message": message, "level": level, **fields})


@pytest.fixture
def sink():
    return Sink()


def stuffing_from(cur, ip):
    """Enough failed sign-ins from `ip` against different accounts for credential_stuffing."""
    for i in range(6):
        for _ in range(2):
            cur.execute("INSERT INTO security_events (event_type, level, message, identifier, ip) "
                        "VALUES ('auth.failure','WARNING','t',%s,%s)", (f"user{i}@{ip}.example", ip))


def run_global(db_engine, sink):
    cur = db_engine.cursor()
    try:
        return det.run_global(cur, sink)
    finally:
        cur.close()


def run_tenant(db_engine, sink, label="acme"):
    cur = db_engine.cursor()
    try:
        return det.run_tenant(cur, label, sink)
    finally:
        cur.close()


def silence(rule, target=None, key=None, label=None, days=7, reason="customer office, checked by phone"):
    with flask_app.app_context():
        ok, msg, sid = sup.add(rule, reason, days, "ann", "198.51.100.9", target=target, key=key, label=label)
    assert ok, msg
    return sid


def row(db_engine, sid):
    cur = db_engine.cursor()
    cur.execute("SELECT held_back, last_held_at IS NOT NULL, last_detail FROM att_master.soc_suppressions WHERE id=%s",
                (sid,))
    out = cur.fetchone()
    cur.close()
    return out


# ── the engine ───────────────────────────────────────────────────────
class TestSuppressedRules:
    def test_an_address_is_silenced_for_one_rule_only(self, db_engine, sink):
        sid = silence("credential_stuffing", PUBLIC_IP)
        cur = db_engine.cursor()
        stuffing_from(cur, PUBLIC_IP)
        stuffing_from(cur, OTHER_IP)
        cur.close()
        out = [f for f in run_global(db_engine, sink) if f["rule"] == "credential_stuffing"]
        assert [f["key"] for f in out] == [OTHER_IP]
        held, seen, detail = row(db_engine, sid)
        assert held == 1 and seen and "12 attempts" in detail

    def test_a_range_is_silenced(self, db_engine, sink):
        silence("credential_stuffing", RANGE)
        cur = db_engine.cursor()
        stuffing_from(cur, PUBLIC_IP)
        stuffing_from(cur, "45.33.33.9")
        cur.close()
        assert [f["key"] for f in run_global(db_engine, sink) if f["rule"] == "credential_stuffing"] == ["45.33.33.9"]

    def test_other_rules_still_fire_for_a_silenced_address(self, db_engine, sink):
        silence("waf_burst_distributed", PUBLIC_IP)       # a different rule
        cur = db_engine.cursor()
        stuffing_from(cur, PUBLIC_IP)
        cur.close()
        assert [f["key"] for f in run_global(db_engine, sink) if f["rule"] == "credential_stuffing"] == [PUBLIC_IP]

    def test_an_account_is_silenced_in_a_company_rule(self, db_engine, sink):
        sid = silence("mass_export", "hr_weekly")
        cur = db_engine.cursor()
        for actor in ("hr_weekly", "hr_other"):
            for _ in range(5):
                cur.execute("INSERT INTO audit_logs (actor, action) VALUES (%s,'export_monthly_report')", (actor,))
        cur.close()
        assert [f["key"] for f in run_tenant(db_engine, sink) if f["rule"] == "mass_export"] == ["acme:hr_other"]
        assert row(db_engine, sid)[0] == 1

    def test_one_finding_is_silenced_by_the_key_its_alert_carries(self, db_engine, sink):
        cur = db_engine.cursor()
        stuffing_from(cur, PUBLIC_IP)
        assert len(run_global(db_engine, sink)) == 1
        alert = next(e for e in sink.events if e["event_type"] == "detection.credential_stuffing")
        assert alert["detection_key"] == PUBLIC_IP
        sid = silence("credential_stuffing", key=alert["detection_key"], label=PUBLIC_IP)
        cur.execute("UPDATE detection_state SET last_fired = NOW() - INTERVAL '2 hours'")
        cur.close()
        assert run_global(db_engine, sink) == []
        assert row(db_engine, sid)[0] == 1

    def test_expired_and_removed_suppressions_do_not_silence(self, db_engine, sink):
        expired = silence("credential_stuffing", PUBLIC_IP)
        removed = silence("credential_stuffing", OTHER_IP)
        cur = db_engine.cursor()
        cur.execute("UPDATE att_master.soc_suppressions SET expires_at = NOW() - INTERVAL '1 minute' WHERE id=%s",
                    (expired,))
        assert sup.remove(removed, "bob", "198.51.100.9") == (True, "The rule alerts for it again.")
        stuffing_from(cur, PUBLIC_IP)
        stuffing_from(cur, OTHER_IP)
        cur.close()
        assert sorted(f["key"] for f in run_global(db_engine, sink)) == [PUBLIC_IP, OTHER_IP]

    def test_an_account_matches_the_fingerprint_in_the_finding_key(self):
        with flask_app.app_context():
            key = _account_key("boss@acme.example")
        s = [sup.Silencer(1, "account", "boss@acme.example", key)]
        assert sup.match(s, f"acme:{key}", {"identifier": "b***@acme.example"}) is s[0]
        assert sup.match(s, "acme:" + "0" * 16, {"identifier": "b***@acme.example"}) is None
        assert sup.match(s, "x", {"identifier": "Boss@Acme.example"}) is s[0]

    def test_a_lookup_that_fails_silences_nothing(self):
        class Broken:
            def execute(self, *a):
                raise RuntimeError("relation does not exist")
        assert sup.active_for(Broken(), "credential_stuffing") == []

    def test_every_alert_carries_its_finding_key(self, db_engine, sink):
        cur = db_engine.cursor()
        for _ in range(5):
            cur.execute("INSERT INTO audit_logs (actor, action) VALUES ('hr2','export_monthly_report')")
        cur.close()
        run_tenant(db_engine, sink)
        assert next(e for e in sink.events if e["event_type"] == "detection.mass_export")["detection_key"] == "acme:hr2"


# ── adding and removing ──────────────────────────────────────────────
class TestSuppressionChanges:
    @pytest.mark.parametrize("rule, target, reason, days, message", [
        ("no_such_rule", PUBLIC_IP, "a good reason", 7, "Choose the detection rule"),
        ("watchlist_hit", PUBLIC_IP, "a good reason", 7, "Choose the detection rule"),
        ("credential_stuffing", PUBLIC_IP, "no", 7, "Say why"),
        ("credential_stuffing", PUBLIC_IP, "a good reason", 90, "1, 7 or 30 days"),
        ("credential_stuffing", "", "a good reason", 7, "Say what to silence"),
        ("credential_stuffing", "45.0.0.0/8", "a good reason", 7, "Silence a range of at most /16"),
        ("credential_stuffing", ["x"], "a good reason", 7, "Say what to silence"),
    ])
    def test_what_is_refused(self, rule, target, reason, days, message):
        with flask_app.app_context():
            ok, msg, _ = sup.add(rule, reason, days, "ann", "198.51.100.9", target=target)
        assert not ok and message in msg

    def test_a_key_that_is_too_long_is_refused(self):
        ok, msg, _ = sup.add("credential_stuffing", "a good reason", 7, "ann", "198.51.100.9", key="k" * 201)
        assert not ok and "silence its address or account" in msg

    def test_silencing_again_replaces_reason_and_expiry(self, db_engine):
        first = silence("credential_stuffing", PUBLIC_IP, reason="first reason", days=1)
        again = silence("credential_stuffing", PUBLIC_IP, reason="second reason", days=30)
        assert again == first
        (e,) = [x for x in sup.entries()["suppressions"] if x["id"] == first]
        assert e["reason"] == "second reason" and e["status"] == "active"
        acts = [a for _, a, t in audit_actions(db_engine) if t == f"suppression:{first}"]
        assert acts == ["suppression_add", "suppression_update"]

    def test_removed_stays_listed_and_cannot_be_removed_twice(self, db_engine):
        sid = silence("mass_export", "hr_weekly")
        assert sup.remove(sid, "bob", "198.51.100.9")[0]
        assert sup.remove(sid, "bob", "198.51.100.9") == (False, "That suppression is not active.")
        (e,) = sup.entries()["suppressions"]
        assert (e["status"], e["removed_by"], e["kind"], e["label"]) == ("removed", "bob", "account", "hr_weekly")
        assert [a for _, a, t in audit_actions(db_engine) if t == f"suppression:{sid}"] == \
            ["suppression_add", "suppression_remove"]

    def test_the_number_active_is_capped(self, monkeypatch):
        monkeypatch.setattr(sup, "MAX_ACTIVE", 1)
        silence("credential_stuffing", PUBLIC_IP)
        with flask_app.app_context():
            ok, msg, _ = sup.add("credential_stuffing", "a good reason", 7, "ann", "1.1.1.1", target=OTHER_IP)
        assert not ok and "blind spot" in msg


# ── the console API ──────────────────────────────────────────────────
class TestSuppressionApi:
    def test_an_analyst_silences_lists_and_removes(self, soc, db_engine):
        c, _ = soc("ann", "analyst")
        r = c.post("/socperson/api/suppressions", json={"rule": "credential_stuffing", "target": PUBLIC_IP,
                                                        "reason": "partner's load test", "days": 1})
        assert r.status_code == 200 and "silenced for " + PUBLIC_IP in r.get_json()["message"]
        sid = r.get_json()["id"]
        d = c.get("/socperson/api/suppressions").get_json()
        assert d["active"] == 1 and d["suppressions"][0]["rule_label"] == "Credential stuffing"
        assert "watchlist_hit" not in {x["name"] for x in d["rules"]} and d["days"] == [1, 7, 30]
        k = c.post("/socperson/api/suppressions", json={"rule": "mass_export", "key": "acme:hr2", "label": "hr2",
                                                        "reason": "weekly payroll export", "days": 7})
        assert k.status_code == 200
        assert c.post(f"/socperson/api/suppressions/{sid}/remove").status_code == 200
        listed = {x["id"]: x for x in c.get("/socperson/api/suppressions").get_json()["suppressions"]}
        assert listed[sid]["status"] == "removed" and listed[k.get_json()["id"]]["kind"] == "key"
        assert listed[k.get_json()["id"]]["label"] == "hr2"

    def test_a_viewer_can_read_but_not_change(self, soc):
        c, _ = soc("val", "viewer")
        assert c.get("/socperson/api/suppressions").status_code == 200
        assert c.post("/socperson/api/suppressions", json={"rule": "credential_stuffing", "target": PUBLIC_IP,
                                                           "reason": "a reason", "days": 1}).status_code == 403
        assert c.post("/socperson/api/suppressions/1/remove").status_code == 403

    def test_bad_input_is_a_message_not_an_error(self, soc):
        c, _ = soc("ann", "analyst")
        for body in ({}, {"rule": 5}, {"rule": "credential_stuffing", "target": {}, "reason": [], "days": None}):
            r = c.post("/socperson/api/suppressions", json=body)
            assert r.status_code == 400 and r.get_json()["msg"], body
        assert c.post("/socperson/api/suppressions/999/remove").status_code == 400

    def test_the_script_is_served_only_to_a_session(self, soc):
        assert flask_app.test_client().get("/socperson/assets/soc-suppressions.js").status_code == 404
        c, _ = soc("val", "viewer")
        assert c.get("/socperson/assets/soc-suppressions.js").status_code == 200
