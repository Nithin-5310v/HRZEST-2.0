"""Response times (utils/soc_response.py): when alerts are acknowledged and
closed, when cases are first answered, the per-severity statistics against
their targets, and what is overdue now."""
import pytest

from extensions import app as flask_app
from tests import test_soc_console as _console
from tests.test_soc_console import PUBLIC_IP, add_event
from utils import soc_actions, soc_queries, soc_response

_fresh_soc_state = _console._fresh_soc_state
soc = _console.soc


def state(db, eid):
    cur = db.cursor()
    cur.execute("SELECT status, acknowledged_at IS NOT NULL, acknowledged_by, closed_at IS NOT NULL, closed_by "
                "FROM att_master.soc_alert_states WHERE event_id=%s", (eid,))
    row = cur.fetchone()
    cur.close()
    return row


def triaged(db, eid, ack_after=None, closed_after=None, by="ann"):
    """Record an alert as acknowledged / closed so many minutes after it was raised."""
    cur = db.cursor()
    cur.execute(
        "INSERT INTO att_master.soc_alert_states (event_id, status, actor, acknowledged_at, acknowledged_by, closed_at, "
        "closed_by, updated_at) SELECT e.id, %s, %s, e.created_at + (%s * INTERVAL '1 minute'), %s, "
        "e.created_at + (%s * INTERVAL '1 minute'), %s, NOW() FROM public.security_events e WHERE e.id = %s",
        ("closed" if closed_after is not None else "acknowledged", by, ack_after, by, closed_after,
         by if closed_after is not None else None, eid))
    cur.close()


def case(db, severity, minutes_ago, created_by="system:detections", responded_after=None, status="open",
         closed_after=None):
    cur = db.cursor()
    cur.execute(
        "INSERT INTO att_master.soc_cases (title, severity, status, created_by, created_at, updated_at, "
        "first_response_at, closed_at) VALUES (%s, %s, %s, %s, NOW() - (%s * INTERVAL '1 minute'), NOW(), "
        "NOW() - (%s * INTERVAL '1 minute') + (%s * INTERVAL '1 minute'), "
        "NOW() - (%s * INTERVAL '1 minute') + (%s * INTERVAL '1 minute')) RETURNING id",
        (f"{severity} case", severity, status, created_by, minutes_ago, minutes_ago, responded_after,
         minutes_ago, closed_after))
    cid = cur.fetchone()[0]
    cur.close()
    return cid


# ── what is recorded ─────────────────────────────────────────────────
class TestTimesRecorded:
    def test_acknowledging_then_closing_keeps_both_times(self, db_engine):
        eid = add_event(db_engine, "detection.credential_stuffing", "ERROR", ip=PUBLIC_IP)
        assert soc_actions.triage_alerts([eid], "acknowledged", None, "ann", "1.1.1.1")[0]
        assert state(db_engine, eid) == ("acknowledged", True, "ann", False, None)
        assert soc_actions.triage_alerts([eid], "closed", None, "bob", "1.1.1.1")[0]
        assert state(db_engine, eid) == ("closed", True, "ann", True, "bob")       # ann acknowledged it first
        assert soc_actions.triage_alerts([eid], "acknowledged", None, "cy", "1.1.1.1")[0]
        assert state(db_engine, eid) == ("acknowledged", True, "ann", False, None)  # reopened: no longer closed
        assert soc_actions.triage_alerts([eid], "new", None, "cy", "1.1.1.1")[0]
        assert state(db_engine, eid) is None

    def test_closing_a_new_alert_also_acknowledges_it(self, db_engine):
        eid = add_event(db_engine, "waf.sqli_blocked", "ERROR", ip=PUBLIC_IP)
        assert soc_actions.triage_alerts([eid], "closed", "false positive", "ann", "1.1.1.1")[0]
        assert state(db_engine, eid) == ("closed", True, "ann", True, "ann")

    def test_a_case_is_answered_by_the_first_thing_a_person_does(self, db_engine):
        cur = db_engine.cursor()
        ok, _, manual = soc_actions.create_case("Checked by hand", "high", "manual", None, "", "ann", "1.1.1.1")
        assert ok
        assert soc_actions.cases_for_detections([{"rule": "credential_stuffing", "key": PUBLIC_IP,
                                                  "description": "x", "level": "ERROR"}]) == 1
        cur.execute("SELECT id, first_response_at IS NOT NULL FROM att_master.soc_cases ORDER BY id")
        (m, m_answered), (auto, auto_answered) = cur.fetchall()
        assert (m, m_answered, auto_answered) == (manual, True, False)
        assert soc_actions.add_note(auto, "looking", "ann", "1.1.1.1")[0]
        cur.execute("SELECT first_response_at FROM att_master.soc_cases WHERE id=%s", (auto,))
        first = cur.fetchone()[0]
        assert first is not None
        assert soc_actions.update_case(auto, "bob", "1.1.1.1", status="investigating")[0]
        cur.execute("SELECT first_response_at FROM att_master.soc_cases WHERE id=%s", (auto,))
        assert cur.fetchone()[0] == first                       # the first response stays the first
        cur.close()


# ── the report ───────────────────────────────────────────────────────
@pytest.fixture
def alerts(db_engine):
    """Four alerts with known timings (targets: critical 15 min / 4 h, high 60 min / 24 h, medium 4 h / 72 h)."""
    ids = {
        # critical (a paging detection): acknowledged after 10 min, closed after 30
        "crit_done": add_event(db_engine, "detection.credential_stuffing", "ERROR", ip=PUBLIC_IP, minutes_ago=60),
        # critical (CRITICAL): nobody, 50 minutes on
        "crit_new": add_event(db_engine, "honeypot.tcp_decoy_hit", "CRITICAL", ip=PUBLIC_IP, minutes_ago=50),
        # high: acknowledged after 90 minutes, still open
        "high_late": add_event(db_engine, "waf.sqli_blocked", "ERROR", ip=PUBLIC_IP, minutes_ago=120),
        # medium: nobody yet, but within its 4 hours
        "medium_pending": add_event(db_engine, "detection.mass_export", "WARNING", identifier="hr2", minutes_ago=30),
    }
    add_event(db_engine, "auth.failure", "WARNING", ip=PUBLIC_IP, minutes_ago=30)      # not an alert
    triaged(db_engine, ids["crit_done"], ack_after=10, closed_after=30)
    triaged(db_engine, ids["high_late"], ack_after=90, by="bob")
    soc_queries.clear_cache()
    return ids


class TestReport:
    def test_alert_statistics_per_class(self, alerts):
        r = soc_response.report(7)
        by = {x["severity"]: x for x in r["alerts"]["by_severity"]}
        crit, high, med = by["critical"], by["high"], by["medium"]
        assert (crit["count"], crit["acknowledged"], crit["ack_met"], crit["ack_breached"]) == (2, 1, 1, 1)
        assert crit["ack_within_pct"] == 50 and abs(crit["ack_median_s"] - 600) <= 2
        assert (crit["resolved"], crit["resolve_met"], crit["resolve_breached"]) == (1, 1, 0)
        assert abs(crit["resolve_median_s"] - 1800) <= 2 and crit["ack_target_s"] == 900
        assert (high["count"], high["ack_met"], high["ack_breached"], high["ack_within_pct"]) == (1, 0, 1, 0)
        assert med["count"] == 1 and med["ack_within_pct"] is None            # still within its target
        assert r["alerts"]["total"]["count"] == 4 and r["alerts"]["total"]["ack_within_pct"] == 33

    def test_who_acknowledges(self, alerts):
        people = {p["analyst"]: p for p in soc_response.report(7)["alerts"]["by_analyst"]}
        assert (people["ann"]["acknowledged"], people["ann"]["closed"]) == (1, 1)
        assert abs(people["bob"]["ack_median_s"] - 5400) <= 2

    def test_overdue_alerts_most_urgent_first(self, alerts):
        r = soc_response.report(7)
        assert [(a["id"], a["late_for"]) for a in r["overdue"]["alerts"]] == [(alerts["crit_new"], "acknowledge")]
        late = r["overdue"]["alerts"][0]
        assert late["status"] == "new" and abs(late["late_by_s"] - 35 * 60) <= 5
        assert r["overdue"]["alert_counts"] == {"critical": 1, "high": 0, "medium": 0}

    def test_an_acknowledged_alert_still_open_past_its_resolve_target_is_overdue(self, db_engine):
        eid = add_event(db_engine, "waf.xss_blocked", "ERROR", ip=PUBLIC_IP, minutes_ago=25 * 60)
        triaged(db_engine, eid, ack_after=5)
        (late,) = soc_response.report(7)["overdue"]["alerts"]
        assert (late["id"], late["late_for"], late["status"]) == (eid, "resolve", "acknowledged")

    def test_case_statistics_and_overdue_cases(self, db_engine):
        unanswered = case(db_engine, "critical", 60)                                     # 45 min past 15
        case(db_engine, "high", 180, responded_after=30, status="resolved", closed_after=120)
        stale = case(db_engine, "medium", 80 * 60, responded_after=10, status="investigating")   # past 72 h
        case(db_engine, "low", 10)                                                        # within its day
        r = soc_response.report(7)
        by = {x["severity"]: x for x in r["cases"]["by_severity"]}
        assert (by["critical"]["ack_breached"], by["high"]["ack_met"], by["high"]["resolve_met"]) == (1, 1, 1)
        assert abs(by["high"]["resolve_median_s"] - 7200) <= 2
        assert [(c["id"], c["late_for"]) for c in r["overdue"]["cases"]] == [(unanswered, "respond"), (stale, "resolve")]

    def test_the_header_counts_critical_alerts_and_urgent_cases(self, db_engine, alerts):
        case(db_engine, "high", 90)              # nobody, past 60 minutes
        case(db_engine, "medium", 600)           # medium cases are not in the header
        soc_queries.clear_cache()
        assert soc_response.overdue_now() == {"alerts": 1, "cases": 1, "ack_minutes": 15}
        with flask_app.test_request_context():
            assert soc_queries.pulse()["overdue"]["alerts"] == 1

    def test_targets_come_from_the_environment(self, monkeypatch, alerts):
        monkeypatch.setenv("SOC_SLA_ACK_MINUTES", "critical=120, high=oops, nonsense=3")
        monkeypatch.setenv("SOC_SLA_RESOLVE_HOURS", "critical=1")
        t = soc_response.targets()
        assert t["critical"] == {"ack_minutes": 120, "resolve_hours": 1} and t["high"]["ack_minutes"] == 60
        r = soc_response.report(7)
        crit = next(x for x in r["alerts"]["by_severity"] if x["severity"] == "critical")
        assert (crit["ack_met"], crit["ack_breached"]) == (1, 0)      # the 50-minute one is within 2 hours
        assert r["overdue"]["alerts"] == []

    @pytest.mark.parametrize("asked, used", [(None, 30), ("7", 7), ("90", 90), ("45", 30), ("x", 30)])
    def test_the_window(self, asked, used):
        assert soc_response.report(asked)["days"] == used


class TestResponseApi:
    def test_a_viewer_reads_the_report(self, soc, alerts):
        c, _ = soc("val", "viewer")
        r = c.get("/socperson/api/response-times", query_string={"days": "7"})
        assert r.status_code == 200
        d = r.get_json()
        assert d["days"] == 7 and d["overdue"]["alert_counts"]["critical"] == 1
        assert c.get("/socperson/api/pulse").get_json()["overdue"]["alerts"] == 1

    def test_the_script_is_served_only_to_a_session(self, soc):
        assert flask_app.test_client().get("/socperson/assets/soc-response.js").status_code == 404
        c, _ = soc("val", "viewer")
        assert c.get("/socperson/assets/soc-response.js").status_code == 200
