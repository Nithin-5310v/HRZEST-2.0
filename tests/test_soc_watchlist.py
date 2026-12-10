"""SOC watchlist (utils/soc_watchlist.py): what an analyst can put on it, and
the detection rule that raises an alert for any activity of a watched address,
range or account (utils/detections.py, rule watchlist_hit)."""
import json

import pytest

from extensions import app as flask_app
from tests import test_soc_console as _console
from tests.test_soc_console import PUBLIC_IP, add_event, audit_actions
from utils import detections as det
from utils import soc_watchlist as wl
from utils.auth import _account_key

_fresh_soc_state = _console._fresh_soc_state
soc = _console.soc

COMPANY = "att-test-suite"          # the suite's own company (tests/conftest.py)
RANGE = "45.33.32.0/24"
IN_RANGE, OUT_OF_RANGE = "45.33.32.200", "45.33.33.1"


class Sink:
    def __init__(self):
        self.events = []

    def __call__(self, event_type, message, level="WARNING", **fields):
        self.events.append({"event_type": event_type, "message": message, "level": level, **fields})


@pytest.fixture
def sink():
    return Sink()


def run(db_engine, sink):
    cur = db_engine.cursor()
    try:
        return [f for f in det.run_global(cur, sink) if f["rule"] == "watchlist_hit"]
    finally:
        cur.close()


def watch(target, level="WARNING", days=7, company=None, reason="source of case 42"):
    with flask_app.app_context():
        ok, msg, entry_id = wl.add(target, reason, days, level, "ann", "198.51.100.9", company=company)
    assert ok, msg
    return entry_id


def hits(sink):
    return [e for e in sink.events if e["event_type"] == "detection.watchlist_hit"]


# ── the detection ────────────────────────────────────────────────────
class TestWatchlistDetection:
    def test_a_watched_address_raises_an_alert_for_any_activity(self, db_engine, sink):
        entry = watch(PUBLIC_IP)
        add_event(db_engine, "auth.login_success", "INFO", ip=PUBLIC_IP, minutes_ago=0)
        add_event(db_engine, "auth.failure", ip=PUBLIC_IP, minutes_ago=0)
        add_event(db_engine, "auth.failure", ip=OUT_OF_RANGE, minutes_ago=0)
        assert [f["key"] for f in run(db_engine, sink)] == [str(entry)]
        (e,) = hits(sink)
        assert e["level"] == "WARNING" and e["ip"] == PUBLIC_IP and e["identifier"] == PUBLIC_IP and e["count"] == 2
        assert f"(#{entry})" in e["message"] and "source of case 42" in e["message"]
        assert "auth.login_success x1" in e["message"] and "auth.failure x1" in e["message"]

    def test_one_alert_per_cooldown_then_only_what_is_new(self, db_engine, sink):
        watch(PUBLIC_IP)
        cur = db_engine.cursor()            # security_events is append-only: the entry goes back in time instead
        cur.execute("UPDATE att_master.soc_watchlist SET created_at = NOW() - INTERVAL '3 hours'")
        add_event(db_engine, "auth.failure", ip=PUBLIC_IP, minutes_ago=150)
        assert len(run(db_engine, sink)) == 1
        add_event(db_engine, "auth.failure", ip=PUBLIC_IP, minutes_ago=0)
        assert run(db_engine, sink) == []                  # inside the cooldown
        # Say that first alert went out two hours ago; since then: one event 100 minutes ago, and the one above.
        cur.execute("UPDATE detection_state SET last_fired = NOW() - INTERVAL '2 hours' WHERE rule='watchlist_hit'")
        cur.close()
        add_event(db_engine, "waf.sqli_blocked", ip=PUBLIC_IP, minutes_ago=100)
        assert len(run(db_engine, sink)) == 1
        last = hits(sink)[-1]
        assert last["count"] == 2 and "auth.failure x1" in last["message"] and "waf.sqli_blocked x1" in last["message"]

    def test_activity_before_the_entry_was_added_is_not_counted(self, db_engine, sink):
        add_event(db_engine, "auth.failure", ip=PUBLIC_IP, minutes_ago=5)
        watch(PUBLIC_IP)
        assert run(db_engine, sink) == []

    def test_detections_and_console_use_are_not_activity(self, db_engine, sink):
        watch(PUBLIC_IP)
        add_event(db_engine, "detection.credential_stuffing", "ERROR", identifier=PUBLIC_IP, minutes_ago=0)
        add_event(db_engine, "soc.ip_denied", ip=PUBLIC_IP, minutes_ago=0)
        assert run(db_engine, sink) == []

    def test_an_event_about_the_address_counts_whoever_reported_it(self, db_engine, sink):
        """A decoy hit is reported by the honeypot container; it is about the address in `identifier`."""
        watch(PUBLIC_IP)
        add_event(db_engine, "honeypot.tcp_decoy_hit", "ERROR", ip="172.18.0.5", identifier=PUBLIC_IP, minutes_ago=0)
        assert len(run(db_engine, sink)) == 1

    def test_a_watched_range_matches_its_addresses_only(self, db_engine, sink):
        watch(RANGE)
        add_event(db_engine, "auth.failure", ip=OUT_OF_RANGE, minutes_ago=0)
        assert run(db_engine, sink) == []
        add_event(db_engine, "auth.failure", ip=IN_RANGE, minutes_ago=0)
        assert len(run(db_engine, sink)) == 1
        e = hits(sink)[0]
        assert e["ip"] == IN_RANGE and "watched range " + RANGE in e["message"] and f"latest from {IN_RANGE}" in e["message"]

    def test_firewall_blocks_of_a_watched_range_count(self, db_engine, sink):
        watch(RANGE)
        cur = db_engine.cursor()
        cur.execute("INSERT INTO att_master.firewall_events (occurred_at, layer, action, src_ip, hits, source) "
                    "VALUES (NOW(), 'edge', 'block', %s, 7, 'test'), (NOW(), 'edge', 'block', %s, 3, 'test')",
                    (IN_RANGE, OUT_OF_RANGE))
        cur.close()
        assert len(run(db_engine, sink)) == 1
        e = hits(sink)[0]
        assert e["count"] == 7 and "7 firewall block(s) (edge)" in e["message"] and e["ip"] == IN_RANGE

    def test_a_watched_account_matches_masked_sign_ins_by_fingerprint(self, db_engine, sink):
        entry = watch("Victim@Acme.example", level="ERROR")
        with flask_app.app_context():
            key = _account_key("victim@acme.example")
        add_event(db_engine, "auth.failure", ip=PUBLIC_IP, identifier="v***@acme.example",
                  extra={"account_key": key}, minutes_ago=0, tenant=COMPANY)
        add_event(db_engine, "access.denied", ip=PUBLIC_IP, identifier="victim@acme.example", minutes_ago=0)
        add_event(db_engine, "auth.failure", ip=PUBLIC_IP, identifier="v***@acme.example",
                  extra={"account_key": "0" * 16}, minutes_ago=0)       # another v...@acme.example
        assert [f["key"] for f in run(db_engine, sink)] == [str(entry)]
        e = hits(sink)[0]
        assert e["level"] == "ERROR" and e["count"] == 2
        assert e["identifier"] == "v***@acme.example"                   # the alert never carries the full email
        assert "victim@acme.example" not in e["message"] and e["ip"] == PUBLIC_IP

    def test_an_account_watched_in_one_company_ignores_the_others(self, db_engine, sink):
        watch("EMP001", company=COMPANY)
        add_event(db_engine, "access.denied", ip=PUBLIC_IP, identifier="EMP001", minutes_ago=0, tenant="othercompany")
        assert run(db_engine, sink) == []
        add_event(db_engine, "access.denied", ip=PUBLIC_IP, identifier="EMP001", minutes_ago=0, tenant=COMPANY)
        assert len(run(db_engine, sink)) == 1

    def test_expired_and_removed_entries_are_not_watched(self, db_engine, sink):
        first = watch(PUBLIC_IP)
        second = watch(RANGE)
        cur = db_engine.cursor()
        cur.execute("UPDATE att_master.soc_watchlist SET expires_at = NOW() - INTERVAL '1 minute' WHERE id=%s", (first,))
        cur.close()
        assert wl.remove(second, "ann", "198.51.100.9") == (True, "Removed from the watchlist.")
        add_event(db_engine, "auth.failure", ip=PUBLIC_IP, minutes_ago=0)
        add_event(db_engine, "auth.failure", ip=IN_RANGE, minutes_ago=0)
        assert run(db_engine, sink) == []

    def test_a_paging_entry_opens_a_case_through_the_engine(self, db_engine, monkeypatch, sink):
        watch(PUBLIC_IP, level="ERROR")
        add_event(db_engine, "auth.failure", ip=PUBLIC_IP, minutes_ago=0)
        cases = []
        from utils import soc_actions
        monkeypatch.setattr(soc_actions, "cases_for_detections", lambda findings: cases.extend(findings) or 0)
        det.run_detections(emit=sink)
        assert [(f["rule"], f["level"]) for f in cases] == [("watchlist_hit", "ERROR")]


# ── adding and removing ──────────────────────────────────────────────
class TestWatchlistChanges:
    @pytest.mark.parametrize("target, message", [
        ("", "Say what to watch"),
        ("10.0.0.7", "server's own or private"),
        ("10.0.0.0/24", "range is private"),
        ("45.0.0.0/8", "at most /16"),
        ("2a00::/16", "at most /16"),
        ("45.33.32.0/33", "not a valid address range"),
        ("two words", "not an IP address"),
    ])
    def test_targets_that_are_refused(self, target, message):
        with flask_app.app_context():
            ok, msg, _ = wl.add(target, "a good reason", 7, "WARNING", "ann", "198.51.100.9")
        assert not ok and message in msg

    @pytest.mark.parametrize("reason, days, level, company, message", [
        ("no", 7, "WARNING", None, "Say why"),
        ("a good reason", 5, "WARNING", None, "Choose how long"),
        ("a good reason", 365, "WARNING", None, "Choose how long"),
        ("a good reason", "7", "CRITICAL", None, "pages on-call"),
        ("a good reason", 7, "WARNING", "no-such-company", "No company"),
    ])
    def test_details_that_are_refused(self, reason, days, level, company, message):
        with flask_app.app_context():
            ok, msg, _ = wl.add("someone@acme.example", reason, days, level, "ann", "198.51.100.9", company=company)
        assert not ok and message in msg

    def test_targets_are_stored_in_one_spelling(self, db_engine):
        watch("2A00:1450:0:0::1/128")
        watch("45.33.32.7/32")
        watch("45.33.32.77/24")
        watch("Boss@Acme.example")
        watch("Emp001")
        cur = db_engine.cursor()
        cur.execute("SELECT kind, value, account_key IS NOT NULL FROM att_master.soc_watchlist ORDER BY id")
        assert cur.fetchall() == [("ip", "2a00:1450::1", False), ("ip", "45.33.32.7", False),
                                  ("cidr", "45.33.32.0/24", False), ("account", "boss@acme.example", True),
                                  ("account", "Emp001", True)]
        cur.close()

    def test_watching_again_changes_the_entry(self, db_engine):
        first = watch(PUBLIC_IP, reason="first reason")
        again = watch(PUBLIC_IP, level="ERROR", days=30, reason="second reason")
        assert again == first
        e = next(x for x in wl.entries()["entries"] if x["id"] == first)
        assert (e["reason"], e["level"], e["updated_by"]) == ("second reason", "ERROR", "ann")
        assert [a for _, a, t in audit_actions(db_engine) if t == f"watch:{first}"] == ["watchlist_add", "watchlist_update"]

    def test_an_expired_entry_comes_back_when_watched_again(self, db_engine):
        first = watch(PUBLIC_IP)
        cur = db_engine.cursor()
        cur.execute("UPDATE att_master.soc_watchlist SET expires_at = NOW() - INTERVAL '1 minute'")
        cur.close()
        assert next(e for e in wl.entries()["entries"] if e["id"] == first)["status"] == "expired"
        assert watch(PUBLIC_IP) == first
        assert next(e for e in wl.entries()["entries"] if e["id"] == first)["status"] == "active"

    def test_a_removed_entry_stays_listed_and_a_new_one_starts_fresh(self, db_engine):
        first = watch(PUBLIC_IP)
        assert wl.remove(first, "bob", "198.51.100.9")[0]
        assert wl.remove(first, "bob", "198.51.100.9") == (False, "That entry is not on the watchlist.")
        second = watch(PUBLIC_IP)
        assert second != first
        listed = {e["id"]: e for e in wl.entries()["entries"]}
        assert listed[first]["status"] == "removed" and listed[first]["removed_by"] == "bob"
        assert listed[second]["status"] == "active"

    def test_the_list_is_capped(self, monkeypatch):
        monkeypatch.setattr(wl, "MAX_ACTIVE", 2)
        watch("45.33.32.1")
        watch("45.33.32.2")
        with flask_app.app_context():
            ok, msg, _ = wl.add("45.33.32.3", "a good reason", 7, "WARNING", "ann", "198.51.100.9")
            assert not ok and "full" in msg
            assert wl.add("45.33.32.2", "still allowed", 7, "WARNING", "ann", "198.51.100.9")[0]

    def test_lookup_finds_the_entries_covering_a_value(self):
        watch(PUBLIC_IP)
        watch("45.33.32.0/24")
        watch("Boss@Acme.example")
        assert sorted(w["kind"] for w in wl.watching(PUBLIC_IP)) == ["cidr", "ip"]
        assert [w["value"] for w in wl.watching("boss@ACME.example")] == ["boss@acme.example"]
        assert wl.watching(OUT_OF_RANGE) == [] and wl.watching("") == []


# ── the console API ──────────────────────────────────────────────────
class TestWatchlistApi:
    def test_an_analyst_adds_lists_and_removes(self, soc, db_engine, sink):
        c, _ = soc("ann", "analyst")
        body = {"target": PUBLIC_IP, "reason": "came back after case 7", "days": 7, "level": "ERROR"}
        r = c.post("/socperson/api/watchlist", json=body)
        assert r.status_code == 200, r.get_json()
        entry = r.get_json()["id"]
        add_event(db_engine, "auth.failure", ip=PUBLIC_IP, minutes_ago=0)
        run(db_engine, sink)
        d = c.get("/socperson/api/watchlist").get_json()
        (e,) = d["entries"]
        assert (e["id"], e["kind"], e["value"], e["level"], e["added_by"], e["alerts"], e["status"]) == \
            (entry, "ip", PUBLIC_IP, "ERROR", "ann", 1, "active")
        assert d["active"] == 1 and e["last_alert"]
        assert c.get(f"/socperson/api/entity/ip/{PUBLIC_IP}").get_json()["watch"][0]["id"] == entry
        assert c.post(f"/socperson/api/watchlist/{entry}/remove").status_code == 200
        assert c.get("/socperson/api/watchlist").get_json()["entries"][0]["status"] == "removed"
        acts = [(a, t) for _, a, t in audit_actions(db_engine) if a.startswith("watchlist")]
        assert acts == [("watchlist_add", f"watch:{entry}"), ("watchlist_remove", f"watch:{entry}")]

    def test_a_viewer_can_read_but_not_change(self, soc):
        c, _ = soc("val", "viewer")
        assert c.get("/socperson/api/watchlist").status_code == 200
        assert c.post("/socperson/api/watchlist", json={"target": PUBLIC_IP, "reason": "x" * 5, "days": 7,
                                                        "level": "WARNING"}).status_code == 403
        assert c.post("/socperson/api/watchlist/1/remove").status_code == 403

    def test_bad_input_is_a_message_not_an_error(self, soc):
        c, _ = soc("ann", "analyst")
        for body in ({}, {"target": ["x"]}, {"target": PUBLIC_IP, "reason": 5, "days": "x", "level": None}):
            r = c.post("/socperson/api/watchlist", json=body)
            assert r.status_code == 400 and r.get_json()["msg"], body
        assert c.post("/socperson/api/watchlist/999/remove").status_code == 400

    def test_the_identifier_lookup_says_it_is_watched(self, soc):
        c, _ = soc("ann", "analyst")
        assert c.post("/socperson/api/watchlist", json={"target": "Boss@Acme.example", "reason": "taken over",
                                                        "days": 30, "level": "WARNING"}).status_code == 200
        r = c.get("/socperson/api/entity/identifier", query_string={"value": "boss@acme.example"}).get_json()
        assert [w["value"] for w in r["watch"]] == ["boss@acme.example"]

    def test_the_view_script_is_served_only_to_a_session(self, soc):
        assert flask_app.test_client().get("/socperson/assets/soc-watchlist.js").status_code == 404
        c, _ = soc("val", "viewer")
        assert c.get("/socperson/assets/soc-watchlist.js").status_code == 200


def test_the_alert_is_classified_and_has_a_playbook():
    from utils import soc_playbooks, soc_taxonomy
    assert soc_taxonomy.DETECTIONS["watchlist_hit"][0] == "Watchlist activity"
    assert soc_playbooks.brief_for("event_type", "detection.watchlist_hit")["what"].startswith("Something an analyst")
    assert json.dumps(soc_playbooks.DETECTION["watchlist_hit"])
