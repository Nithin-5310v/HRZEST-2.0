"""Correlation rules in utils/detections.py, driven with fixture rows.

Each test seeds exactly the telemetry that should (or should not) trip a
rule, runs the real SQL against the real tables, and inspects what would be
emitted. `emit` is injected so no alert is actually dispatched.
"""
import json

import pytest

from utils import detections as det
from utils.helpers import encrypt_amount


class Sink:
    def __init__(self):
        self.events = []

    def __call__(self, event_type, message, level="WARNING", **fields):
        self.events.append({"event_type": event_type, "message": message, "level": level, **fields})

    def types(self):
        return [e["event_type"] for e in self.events]


@pytest.fixture
def sink():
    return Sink()


def _event(cur, event_type, identifier=None, ip=None, level="WARNING", n=1):
    for _ in range(n):
        cur.execute(
            "INSERT INTO security_events (event_type, level, message, identifier, ip) VALUES (%s,%s,'t',%s,%s)",
            (event_type, level, identifier, ip))


def _punch(cur, emp, lat=None, lon=None, device=None, flags=None, liveness="passed",
           outcome="accepted", minutes_ago=0):
    cur.execute(
        "INSERT INTO punch_evidence (employee_id, channel, device_id, lat, lon, flags, liveness, outcome, created_at) "
        "VALUES (%s,'mobile',%s,%s,%s,%s,%s,%s, NOW() - (%s * INTERVAL '1 minute'))",
        (emp, device, lat, lon, flags, liveness, outcome, minutes_ago))


def _run(db_engine, sink, scope="global", label="public"):
    cur = db_engine.cursor()
    out = det.run_global(cur, sink) if scope == "global" else det.run_tenant(cur, label, sink)
    cur.close()
    return out


class TestGlobalRules:
    def test_credential_stuffing_fires(self, db_engine, sink):
        cur = db_engine.cursor()
        for i in range(6):
            _event(cur, "auth.failure", identifier=f"user{i}", ip="198.51.100.50", n=2)
        out = _run(db_engine, sink)
        assert [f["rule"] for f in out] == ["credential_stuffing"]
        assert sink.events[0]["level"] == "ERROR"          # ERROR pages via utils/alerts
        assert sink.events[0]["ip"] == "198.51.100.50"

    def test_one_user_mistyping_does_not_fire(self, db_engine, sink):
        _event(db_engine.cursor(), "auth.failure", identifier="alice", ip="198.51.100.51", n=15)
        assert _run(db_engine, sink) == []

    def test_cooldown_suppresses_repeat_alerts(self, db_engine, sink):
        cur = db_engine.cursor()
        for i in range(6):
            _event(cur, "auth.failure", identifier=f"u{i}", ip="198.51.100.52", n=2)
        assert len(_run(db_engine, sink)) == 1
        assert _run(db_engine, sink) == []                 # same key inside cooldown
        cur.execute("UPDATE detection_state SET last_fired = NOW() - INTERVAL '2 hours'")
        assert len(_run(db_engine, sink)) == 1             # cooldown elapsed

    def test_distributed_bruteforce_against_one_account(self, db_engine, sink):
        cur = db_engine.cursor()
        for i in range(6):
            _event(cur, "auth.failure", identifier="ceo", ip=f"198.51.100.{60 + i}")
        out = _run(db_engine, sink)
        assert "distributed_bruteforce" in [f["rule"] for f in out]

    def test_tenant_boundary_probe(self, db_engine, sink):
        _event(db_engine.cursor(), "tenant.session_mismatch", identifier="eve", n=3)
        assert [f["rule"] for f in _run(db_engine, sink)] == ["tenant_boundary_probe"]

    def test_privilege_probe_needs_error_level_denials(self, db_engine, sink):
        cur = db_engine.cursor()
        _event(cur, "access.denied", identifier="bob", level="INFO", n=10)
        assert _run(db_engine, sink) == []
        _event(cur, "access.denied", identifier="bob", level="ERROR", n=5)
        assert [f["rule"] for f in _run(db_engine, sink)] == ["privilege_probe"]

    def test_recon_then_probe_correlates_honeypot_with_app_activity(self, db_engine, sink):
        cur = db_engine.cursor()
        _event(cur, "honeypot.tcp_decoy_hit", identifier="198.51.100.77", ip="10.0.0.9")
        assert _run(db_engine, sink) == []                 # recon alone is just noise
        _event(cur, "waf.sqli_blocked", ip="198.51.100.77", level="ERROR", n=2)
        out = _run(db_engine, sink)
        assert [f["rule"] for f in out] == ["recon_then_probe"]
        assert out[0]["key"] == "198.51.100.77"

    def test_http_honeypot_hit_also_correlates(self, db_engine, sink):
        cur = db_engine.cursor()
        _event(cur, "secops.honeypot_triggered", ip="198.51.100.78", level="CRITICAL")
        _event(cur, "auth.failure", identifier="x", ip="198.51.100.78")
        assert "recon_then_probe" in [f["rule"] for f in _run(db_engine, sink)]

    def test_waf_burst_needs_many_sources(self, db_engine, sink):
        cur = db_engine.cursor()
        _event(cur, "waf.xss_blocked", ip="198.51.100.90", level="ERROR", n=60)
        assert _run(db_engine, sink) == []                 # one noisy scanner is the WAF's job
        for i in range(6):
            _event(cur, "waf.xss_blocked", ip=f"198.51.100.{100 + i}", level="ERROR", n=10)
        assert "waf_burst_distributed" in [f["rule"] for f in _run(db_engine, sink)]

    @staticmethod
    def _csp(cur, ip, page="/dashboard", blocked="https://evil.example/x.js", n=1):
        import json
        for _ in range(n):
            cur.execute(
                "INSERT INTO security_events (event_type, level, message, ip, path, extra_json) "
                "VALUES ('frontend.csp_violation','WARNING','Browser reported: csp violation',%s,'/csp-report',%s)",
                (ip, json.dumps({"directive": "script-src-elem", "blocked_uri": blocked, "page": page})))

    def test_csp_burst_fires_on_one_page_from_many_sources(self, db_engine, sink):
        cur = db_engine.cursor()
        for i in range(4):
            self._csp(cur, f"198.51.100.{20 + i}", n=6)
        out = _run(db_engine, sink)
        assert [f["rule"] for f in out] == ["csp_violation_burst"]
        ev = sink.events[0]
        assert ev["level"] == "ERROR" and ev["path"] == "/dashboard"   # ERROR pages; path reaches the alert
        assert "24 Content-Security-Policy violations on /dashboard from 4" in ev["message"]

    def test_csp_noise_does_not_fire(self, db_engine, sink):
        cur = db_engine.cursor()
        self._csp(cur, "198.51.100.30", n=60)                          # one browser repeating itself
        for i in range(5):                                             # an extension, everywhere
            self._csp(cur, f"198.51.100.{40 + i}", blocked="chrome-extension://abc/inject.js", n=8)
        for i in range(5):                                             # spread over many pages
            self._csp(cur, f"198.51.100.{50 + i}", page=f"/page{i}", n=3)
        cur.execute("INSERT INTO security_events (event_type, level, message, ip, extra_json) "
                    "VALUES ('frontend.csp_violation','WARNING','t','198.51.100.60','{\"page\": \"/dash')")  # truncated row
        assert _run(db_engine, sink) == []

    def test_pii_reveal_burst(self, db_engine, sink):
        _event(db_engine.cursor(), "data.reveal", identifier="hr1", n=25)
        assert [f["rule"] for f in _run(db_engine, sink)] == ["pii_reveal_burst"]
        assert sink.events[0]["level"] == "WARNING"


class TestTenantRules:
    def test_impossible_travel(self, db_engine, sink):
        cur = db_engine.cursor()
        _punch(cur, "E1", 12.9716, 77.5946, minutes_ago=30)     # Bengaluru
        _punch(cur, "E1", 19.0760, 72.8777, minutes_ago=5)      # Mumbai, ~845 km, 25 min later
        out = _run(db_engine, sink, "tenant", "acme")
        assert [f["rule"] for f in out] == ["impossible_travel"]
        assert out[0]["key"] == "acme:E1"

    def test_ordinary_movement_does_not_fire(self, db_engine, sink):
        cur = db_engine.cursor()
        _punch(cur, "E2", 12.9716, 77.5946, minutes_ago=30)
        _punch(cur, "E2", 12.9750, 77.6000, minutes_ago=5)
        assert _run(db_engine, sink, "tenant", "acme") == []

    def test_far_apart_but_hours_apart_is_fine(self, db_engine, sink):
        cur = db_engine.cursor()
        _punch(cur, "E3", 12.9716, 77.5946, minutes_ago=100)
        _punch(cur, "E3", 19.0760, 72.8777, minutes_ago=5)      # >60 min apart
        assert _run(db_engine, sink, "tenant", "acme") == []

    def test_rejected_punches_do_not_count(self, db_engine, sink):
        cur = db_engine.cursor()
        _punch(cur, "E4", 12.9716, 77.5946, minutes_ago=30)
        _punch(cur, "E4", 19.0760, 72.8777, minutes_ago=5, outcome="rejected")
        assert _run(db_engine, sink, "tenant", "acme") == []

    def test_shared_device(self, db_engine, sink):
        cur = db_engine.cursor()
        for e in ("A", "B", "C"):
            _punch(cur, e, device="dev-shared-0001")
        _punch(cur, "D", device="dev-solo-00002")
        out = _run(db_engine, sink, "tenant", "acme")
        assert [(f["rule"], f["key"]) for f in out] == [("shared_device", "acme:dev-shared-0001")]

    def test_repeat_mock_location_and_liveness_and_replay(self, db_engine, sink):
        cur = db_engine.cursor()
        for _ in range(3):
            _punch(cur, "M1", flags="mock_location", outcome="rejected", liveness="not_required")
        for _ in range(5):
            _punch(cur, "L1", liveness="failed", outcome="rejected")
        for _ in range(2):
            _punch(cur, "R1", flags="photo_exact_replay", outcome="rejected")
        rules = sorted(f["rule"] for f in _run(db_engine, sink, "tenant", "acme"))
        assert rules == ["photo_replay", "repeat_liveness_failure", "repeat_mock_location"]

    def test_mass_export_and_sensitive_change(self, db_engine, sink):
        cur = db_engine.cursor()
        for _ in range(5):
            cur.execute("INSERT INTO audit_logs (actor, action) VALUES ('hr2','export_monthly_report')")
        cur.execute("INSERT INTO audit_logs (actor, action) VALUES ('boss','update_employee_role')")
        cur.execute("INSERT INTO audit_logs (actor, action) VALUES ('boss','update_profile')")   # not sensitive
        out = _run(db_engine, sink, "tenant", "acme")
        assert sorted(f["rule"] for f in out) == ["mass_export", "sensitive_admin_change"]
        change = next(e for e in sink.events if e["event_type"] == "detection.sensitive_admin_change")
        assert "update_employee_role" in change["message"] and change["identifier"] == "boss"


class TestEngine:
    def test_every_rule_sql_executes(self, db_engine):
        """Catches a typo'd column/escape in any rule even when no fixture
        data exercises it."""
        from utils.siem_correlations import SIEM_RULES
        cur = db_engine.cursor()
        for rule in det.RULES + SIEM_RULES:
            rule.rows(cur)

    def test_rules_have_unique_names_and_valid_levels(self):
        names = [r.name for r in det.RULES]
        assert len(names) == len(set(names))
        assert all(r.level in ("WARNING", "ERROR") and r.scope in ("global", "tenant") for r in det.RULES)

    def test_run_detections_isolates_failures(self, monkeypatch, sink):
        """One bad schema/rule must not stop the run or raise."""
        import database

        def boom(*a, **k):
            raise RuntimeError("db down")
        monkeypatch.setattr(database, "get_db_connection", boom)
        monkeypatch.setattr(database, "get_master_db", boom)
        assert det.run_detections(emit=sink) == []

    def test_env_threshold_override(self, monkeypatch):
        monkeypatch.setenv("DETECT_SHARED_DEVICE_EMPLOYEES", "2")
        rules = {r.name: r for r in det._rules()}
        assert rules["shared_device"].params() == (2,)


# ── review 2026-12-04 ──
def _failure(cur, masked, account_key, ip):
    cur.execute(
        "INSERT INTO security_events (event_type, level, message, identifier, ip, extra_json) "
        "VALUES ('auth.failure','WARNING','t',%s,%s,%s)",
        (masked, ip, json.dumps({"attempt_type": "admin", "account_key": account_key})))


class TestReviewFixes:
    def test_people_who_share_a_masked_name_are_not_one_account_under_attack(self, db_engine, sink):
        """auth.failure stores 'j***@gmail.com' for every j...@gmail.com. Five of them
        mistyping from home used to page as one account attacked from five addresses."""
        cur = db_engine.cursor()
        for i in range(5):
            _failure(cur, "j***@gmail.com", f"{i:016x}", f"198.51.100.{60 + i}")
        assert "distributed_bruteforce" not in [f["rule"] for f in _run(db_engine, sink)]

    def test_one_account_attacked_from_many_addresses_still_fires(self, db_engine, sink):
        cur = db_engine.cursor()
        for i in range(5):
            _failure(cur, "j***@gmail.com", "aaaaaaaaaaaaaaaa", f"198.51.100.{70 + i}")
        out = [f for f in _run(db_engine, sink) if f["rule"] == "distributed_bruteforce"]
        assert len(out) == 1 and "j***@gmail.com" in out[0]["description"]

    def test_stuffing_counts_accounts_by_fingerprint(self, db_engine, sink):
        cur = db_engine.cursor()
        for i in range(6):                     # six people, one masked name, one source
            _failure(cur, "j***@gmail.com", f"{i:016x}", "198.51.100.80")
            _failure(cur, "j***@gmail.com", f"{i:016x}", "198.51.100.80")
        assert "credential_stuffing" in [f["rule"] for f in _run(db_engine, sink)]

    def test_recon_then_probe_counts_each_follow_up_once(self, db_engine, sink):
        cur = db_engine.cursor()
        for _ in range(3):
            _event(cur, "secops.honeypot_triggered", ip="198.51.100.90")
        _event(cur, "waf.auto_ban", ip="198.51.100.90", level="ERROR")     # housekeeping, not a probe
        _event(cur, "waf.sqli_blocked", ip="198.51.100.90", level="ERROR", n=2)
        out = [f for f in _run(db_engine, sink) if f["rule"] == "recon_then_probe"]
        assert len(out) == 1 and "(2 follow-up events)" in out[0]["description"]

    def test_a_honeypot_hit_alone_does_not_count_as_a_probe(self, db_engine, sink):
        cur = db_engine.cursor()
        _event(cur, "secops.honeypot_triggered", ip="198.51.100.91")
        _event(cur, "waf.auto_ban", ip="198.51.100.91", level="ERROR")
        assert "recon_then_probe" not in [f["rule"] for f in _run(db_engine, sink)]

    def test_sensitive_change_cooldown_outlasts_its_window(self):
        rule = next(r for r in det.RULES if r.name == "sensitive_admin_change")
        assert rule.cooldown_minutes > 10


# ── ERROR-level detections open a case ──
class TestCasesForDetections:
    def _cases(self, db_engine):
        cur = db_engine.cursor()
        cur.execute("SELECT id, title, severity, status FROM att_master.soc_cases WHERE created_by='system:detections' ORDER BY id")
        rows = cur.fetchall()
        cur.close()
        return rows

    def _notes(self, db_engine, cid):
        cur = db_engine.cursor()
        cur.execute("SELECT author, body FROM att_master.soc_case_notes WHERE case_id=%s", (cid,))
        rows = cur.fetchall()
        cur.close()
        return rows

    def test_one_open_case_per_rule_and_a_note_when_it_fires_again(self, db_engine):
        from utils import soc_actions
        hit = {"rule": "credential_stuffing", "key": "198.51.100.50", "description": "One source failed ...", "level": "ERROR"}
        assert soc_actions.cases_for_detections([hit, dict(hit, key="198.51.100.51")]) == 1
        [(cid, title, severity, status)] = self._cases(db_engine)
        assert (title, severity, status) == ("Detection: " + det_label("credential_stuffing"), "high", "open")
        assert self._notes(db_engine, cid) == []                    # fired again within minutes: no note yet
        cur = db_engine.cursor()
        cur.execute("UPDATE att_master.soc_cases SET updated_at = NOW() - INTERVAL '1 hour' WHERE id=%s", (cid,))
        db_engine.commit()
        cur.close()
        assert soc_actions.cases_for_detections([dict(hit, key="198.51.100.52")]) == 0
        assert [a for a, _ in self._notes(db_engine, cid)] == ["system:detections"]
        # Closed: the next firing opens a new case.
        cur = db_engine.cursor()
        cur.execute("UPDATE att_master.soc_cases SET status='resolved' WHERE id=%s", (cid,))
        db_engine.commit()
        cur.close()
        assert soc_actions.cases_for_detections([hit]) == 1

    def test_warning_level_detections_do_not_open_cases(self, db_engine):
        from utils import soc_actions
        assert soc_actions.cases_for_detections(
            [{"rule": "mass_export", "key": "t:hr", "description": "x", "level": "WARNING"}]) == 0
        assert self._cases(db_engine) == []

    def test_the_scheduled_run_opens_them(self, db_engine, sink):
        cur = db_engine.cursor()
        for i in range(6):
            _event(cur, "auth.failure", identifier=f"user{i}", ip="198.51.100.53", n=2)
        cur.close()
        out = det.run_detections(emit=sink)
        assert [f["rule"] for f in out] == ["credential_stuffing"] and out[0]["level"] == "ERROR"
        assert [t for _, t, _, _ in self._cases(db_engine)] == ["Detection: " + det_label("credential_stuffing")]


def det_label(rule):
    from utils import soc_taxonomy as tax
    return tax.DETECTIONS[rule][0]


# ── new detections: admin from a new country, account takeover, mass deletion ──
def _sev(cur, event_type, identifier=None, ip=None, tenant=None, minutes_ago=0, level="INFO", **extra):
    cur.execute(
        "INSERT INTO security_events (event_type, level, message, identifier, ip, tenant, extra_json, created_at) "
        "VALUES (%s,%s,'t',%s,%s,%s,%s, NOW() - (%s * INTERVAL '1 minute'))",
        (event_type, level, identifier, ip, tenant, json.dumps(extra) if extra else None, minutes_ago))


def _rules_fired(db_engine, sink, rule, scope="global", label="public"):
    return [f for f in _run(db_engine, sink, scope, label) if f["rule"] == rule]


class TestAdminNewCountry:
    def test_an_admin_from_a_country_never_used_before(self, db_engine, sink):
        cur = db_engine.cursor()
        _sev(cur, "auth.new_login_ip", "boss", "45.33.32.200", "acme", attempt_type="admin", country="RU", new_country=True)
        [hit] = _rules_fired(db_engine, sink, "admin_new_country")
        event = next(e for e in sink.events if e["event_type"] == "detection.admin_new_country")
        assert "'boss' at acme signed in from RU (45.33.32.200)" in event["message"] and event["level"] == "WARNING"

    @pytest.mark.parametrize("attempt_type, new_country", [("employee", True), ("admin", False)])
    def test_employees_and_known_countries_do_not_alert(self, db_engine, sink, attempt_type, new_country):
        _sev(db_engine.cursor(), "auth.new_login_ip", "u1", "45.33.32.201", "acme",
             attempt_type=attempt_type, country="IN", new_country=new_country)
        assert _rules_fired(db_engine, sink, "admin_new_country") == []


class TestAccountTakeoverPattern:
    KEY, OTHER = "0123456789abcdef", "fedcba9876543210"

    def _sign_in(self, cur, ip="45.33.32.210", tenant="acme", key=KEY, minutes_ago=20):
        _sev(cur, "auth.new_login_ip", "boss", ip, tenant, minutes_ago, attempt_type="admin", account_key=key)

    @pytest.mark.parametrize("change", ["auth.password_changed", "auth.2fa_reset", "auth.recovery_email_changed"])
    def test_a_new_address_then_a_security_change_of_that_account(self, db_engine, sink, change):
        cur = db_engine.cursor()
        self._sign_in(cur)
        _sev(cur, change, "bo**s", "45.33.32.210", "acme", account_key=self.KEY)
        [hit] = _rules_fired(db_engine, sink, "account_takeover_pattern")
        event = next(e for e in sink.events if e["event_type"] == "detection.account_takeover_pattern")
        assert event["level"] == "ERROR" and change in event["message"] and "45.33.32.210 at acme" in event["message"]

    @pytest.mark.parametrize("ip, tenant, key, change", [
        ("45.33.32.210", "acme", OTHER, "auth.password_changed"),     # the admin reset an employee's password
        ("45.33.32.99", "acme", KEY, "auth.password_changed"),        # changed from somewhere else
        ("45.33.32.210", "globex", KEY, "auth.password_changed"),     # another company
        ("45.33.32.210", "acme", KEY, "auth.2fa_enrolled"),           # turning MFA on protects the account
    ])
    def test_unrelated_changes_do_not_alert(self, db_engine, sink, ip, tenant, key, change):
        cur = db_engine.cursor()
        self._sign_in(cur)
        _sev(cur, change, "x", ip, tenant, account_key=key)
        assert _rules_fired(db_engine, sink, "account_takeover_pattern") == []

    def test_a_change_long_after_the_sign_in_does_not_alert(self, db_engine, sink):
        cur = db_engine.cursor()
        self._sign_in(cur, minutes_ago=69)
        _sev(cur, "auth.2fa_reset", "boss", "45.33.32.210", "acme", account_key=self.KEY, minutes_ago=0)
        assert _rules_fired(db_engine, sink, "account_takeover_pattern") == []


class TestMassDelete:
    def test_many_deletes_by_one_person(self, db_engine, sink):
        cur = db_engine.cursor()
        for _ in range(4):
            cur.execute("INSERT INTO audit_logs (actor, action) VALUES ('hr3','delete_employee')")
        cur.execute("INSERT INTO audit_logs (actor, action) VALUES ('hr3','privacy.erase')")
        cur.execute("INSERT INTO audit_logs (actor, action) VALUES ('hr4','delete_overtime')")
        [hit] = _rules_fired(db_engine, sink, "mass_delete", "tenant", "acme")
        event = next(e for e in sink.events if e["event_type"] == "detection.mass_delete")
        assert "'hr3' deleted 5 records" in event["message"]

    def test_a_few_deletes_are_not_mass_deletion(self, db_engine, sink):
        cur = db_engine.cursor()
        for _ in range(4):
            cur.execute("INSERT INTO audit_logs (actor, action) VALUES ('hr5','delete_overtime')")
        assert _rules_fired(db_engine, sink, "mass_delete", "tenant", "acme") == []


class TestNewSignInAddressEvent:
    """utils/email_utils.notify_if_new_login_ip already decided "this account is
    signing in from an address it never used" (it emails the owner); now the SOC
    hears it too, with the country when the GeoIP files are installed."""

    PLACES = {"45.33.40.1": "IN", "45.33.40.2": "IN", "45.33.40.3": "RU"}

    def test_first_sign_in_then_a_new_address_then_a_new_country(self, db_engine, monkeypatch):
        import extensions
        from utils import email_utils, ip_geo
        cur = db_engine.cursor()
        cur.execute("DELETE FROM known_login_ips WHERE identifier='geo-admin'")
        db_engine.commit()
        cur.close()
        seen = []
        monkeypatch.setattr(extensions, "log_security_event", lambda et, msg, **f: seen.append((et, f)))
        monkeypatch.setattr(ip_geo, "lookup", lambda ip: {"scope": "public", "country_code": self.PLACES.get(ip)})
        monkeypatch.setattr(email_utils, "get_email_config", lambda: None)
        with extensions.app.app_context():          # sign-ins run inside a request: the key needs the app secret
            for ip in ("45.33.40.1", "45.33.40.2", "45.33.40.2", "45.33.40.3"):
                email_utils.notify_if_new_login_ip("geo-admin", "admin", ip, "Geo Admin", "geo@example.invalid")
        assert [(f["country"], f["new_country"]) for et, f in seen if et == "auth.new_login_ip"] == \
            [("IN", False), ("RU", True)]                 # first-ever sign-in and a known address: nothing
        assert all(len(f["account_key"]) == 16 for _, f in seen)

    def test_without_geoip_it_still_says_the_address_is_new(self, db_engine, monkeypatch):
        import extensions
        from utils import email_utils, ip_geo
        cur = db_engine.cursor()
        cur.execute("DELETE FROM known_login_ips WHERE identifier='geo-admin2'")
        db_engine.commit()
        cur.close()
        seen = []
        monkeypatch.setattr(extensions, "log_security_event", lambda et, msg, **f: seen.append(f))
        monkeypatch.setattr(ip_geo, "lookup", lambda ip: None)
        monkeypatch.setattr(email_utils, "get_email_config", lambda: None)
        for ip in ("45.33.40.11", "45.33.40.12"):
            email_utils.notify_if_new_login_ip("geo-admin2", "admin", ip, "G", "g@example.invalid")
        assert [(f["country"], f["new_country"]) for f in seen] == [(None, False)]


# ── a password that worked: guessed, or found by a stuffing list ──
KEY_A, KEY_B = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"


def _wrong(cur, key, ip, tenant="acme", minutes_ago=30, event_type="auth.failure"):
    _sev(cur, event_type, "bo**s", ip, tenant, minutes_ago, level="WARNING", attempt_type="admin", account_key=key)


def _accepted(cur, key, ip, tenant="acme", minutes_ago=0):
    _sev(cur, "auth.password_accepted", "bo**s", ip, tenant, minutes_ago, attempt_type="admin", account_key=key)


class TestPasswordGuessed:
    def test_a_password_accepted_after_a_run_of_wrong_ones(self, db_engine, sink):
        cur = db_engine.cursor()
        for i in range(8):
            _wrong(cur, KEY_A, f"198.51.100.{10 + i % 2}", minutes_ago=90 - i)
        _accepted(cur, KEY_A, "198.51.100.10")
        [hit] = _rules_fired(db_engine, sink, "password_guessed")
        event = next(e for e in sink.events if e["event_type"] == "detection.password_guessed")
        assert event["level"] == "ERROR" and hit["key"] == "acme:" + KEY_A
        assert "accepted from 198.51.100.10 after 8 wrong attempts from 2 address(es)" in event["message"]
        assert event["ip"] == "198.51.100.10" and event["failed_count"] == 8

    def test_the_platform_admin_door_counts_too(self, db_engine, sink):
        cur = db_engine.cursor()
        for i in range(8):
            _wrong(cur, KEY_A, "198.51.100.12", tenant=None, event_type="auth.platform_admin_login_failed")
        _accepted(cur, KEY_A, "198.51.100.12", tenant=None)
        assert len(_rules_fired(db_engine, sink, "password_guessed")) == 1

    @pytest.mark.parametrize("case", ["too_few", "other_account", "other_company", "too_long_ago", "after", "mfa_only"])
    def test_ordinary_sign_ins_do_not_alert(self, db_engine, sink, case):
        cur = db_engine.cursor()
        for i in range(7 if case == "too_few" else 8):
            _wrong(cur, KEY_B if case == "other_account" else KEY_A, "198.51.100.13",
                   tenant="globex" if case == "other_company" else "acme",
                   minutes_ago=130 if case == "too_long_ago" else 30,
                   event_type="auth.mfa_failure" if case == "mfa_only" else "auth.failure")
        _accepted(cur, KEY_A, "198.51.100.13", minutes_ago=40 if case == "after" else 0)
        assert _rules_fired(db_engine, sink, "password_guessed") == []


class TestStuffingSuccess:
    def _spray(self, cur, n, ip="203.0.113.20"):
        for i in range(n):
            _wrong(cur, f"{i:016x}", ip, minutes_ago=50 - i)

    def test_an_address_that_failed_against_many_accounts_gets_one_right(self, db_engine, sink):
        cur = db_engine.cursor()
        self._spray(cur, 5)
        _accepted(cur, KEY_A, "203.0.113.20")
        [hit] = _rules_fired(db_engine, sink, "stuffing_success")
        event = next(e for e in sink.events if e["event_type"] == "detection.stuffing_success")
        assert event["level"] == "ERROR" and event["ip"] == "203.0.113.20"
        assert "failed against 5 other accounts in the hour before (5 attempts)" in event["message"]

    def test_accounts_in_other_companies_count_as_other_accounts(self, db_engine, sink):
        cur = db_engine.cursor()
        for t in ("acme", "globex", "initech", "umbrella", "hooli"):
            _wrong(cur, KEY_A, "203.0.113.21", tenant=t)         # EMP001 exists in every company
        _accepted(cur, KEY_A, "203.0.113.21", tenant="wayne")
        assert len(_rules_fired(db_engine, sink, "stuffing_success")) == 1

    @pytest.mark.parametrize("case", ["too_few", "own_account_only", "other_address", "office"])
    def test_no_alert(self, db_engine, sink, case):
        cur = db_engine.cursor()
        if case == "own_account_only":
            for _ in range(6):
                _wrong(cur, KEY_A, "203.0.113.22")
        else:
            self._spray(cur, 4 if case == "too_few" else 5, ip="203.0.113.22")
        if case == "office":        # one shared address: people mistype, and people sign in
            _accepted(cur, "0000000000000001", "203.0.113.22", minutes_ago=20)
        _accepted(cur, KEY_A, "203.0.113.99" if case == "other_address" else "203.0.113.22")
        assert _rules_fired(db_engine, sink, "stuffing_success") == []


# ── payroll diversion: bank account changed just before a salary run ──
class TestPayrollDiversion:
    def _run(self, cur, status="pending_approval", prepared_days_ago=0, approved_days_ago=None, emps=("E7",)):
        cur.execute("INSERT INTO salary_disbursement_runs (year, month, status, prepared_at, approved_at) "
                    "VALUES (2026, 11, %s, NOW() - (%s * INTERVAL '1 day'), "
                    "CASE WHEN %s::int IS NULL THEN NULL ELSE NOW() - (%s * INTERVAL '1 day') END) RETURNING id",
                    (status, prepared_days_ago, approved_days_ago, approved_days_ago))
        run_id = cur.fetchone()[0]
        for e in emps:
            cur.execute("INSERT INTO salary_disbursement_items (run_id, employee_id, amount) VALUES (%s, %s, %s)",
                        (run_id, e, encrypt_amount(1000)))      # pay columns only accept ciphertext
        return run_id

    def _bank_change(self, cur, emp="E7", days_ago=2.0, actor=None, ip="49.36.10.20"):
        cur.execute("INSERT INTO audit_logs (actor, actor_type, action, target_table, target_id, detail, ip_address, "
                    "created_at) VALUES (%s, 'employee', 'update_bank_details', 'employees', %s, 'Updated via mobile', %s, "
                    "NOW() - (%s * INTERVAL '1 day'))", (actor or emp, emp, ip, days_ago))

    def _fired(self, db_engine, sink):
        return _rules_fired(db_engine, sink, "payroll_diversion_risk", "tenant", "acme")

    def test_a_bank_change_days_before_a_run_waiting_for_approval(self, db_engine, sink):
        cur = db_engine.cursor()
        self._bank_change(cur, days_ago=2)
        run_id = self._run(cur)
        [hit] = self._fired(db_engine, sink)
        event = next(e for e in sink.events if e["event_type"] == "detection.payroll_diversion_risk")
        assert hit["key"] == f"acme:{run_id}:E7" and event["level"] == "ERROR" and event["identifier"] == "E7"
        assert "from 49.36.10.20" in event["message"] and "salary run 2026-11 (pending approval)" in event["message"]
        assert "before the run is approved" in event["message"] and "not by the employee" not in event["message"]
        assert self._fired(db_engine, Sink()) == []           # once per run and employee

    def test_a_change_while_the_run_waits_and_by_someone_else(self, db_engine, sink):
        cur = db_engine.cursor()
        self._run(cur, prepared_days_ago=1)
        self._bank_change(cur, days_ago=0.1, actor="hr-intruder")
        self._fired(db_engine, sink)
        [event] = [e for e in sink.events if e["event_type"] == "detection.payroll_diversion_risk"]
        assert "not by the employee themselves" in event["message"]

    def test_a_run_waiting_for_days_is_still_checked(self, db_engine, sink):
        cur = db_engine.cursor()
        self._bank_change(cur, days_ago=8)
        self._run(cur, prepared_days_ago=5)
        assert len(self._fired(db_engine, sink)) == 1

    def test_an_approved_run_says_the_money_may_have_gone(self, db_engine, sink):
        cur = db_engine.cursor()
        self._bank_change(cur, days_ago=3)
        self._run(cur, status="completed", prepared_days_ago=1, approved_days_ago=0.5)
        self._fired(db_engine, sink)
        [event] = [e for e in sink.events if e["event_type"] == "detection.payroll_diversion_risk"]
        assert "may already have gone to it" in event["message"]

    @pytest.mark.parametrize("case", ["change_long_before", "not_in_the_run", "old_run", "after_approval", "cancelled"])
    def test_no_alert(self, db_engine, sink, case):
        cur = db_engine.cursor()
        if case == "old_run":                        # run and change both settled weeks ago
            self._bank_change(cur, days_ago=20)
            self._run(cur, status="completed", prepared_days_ago=18, approved_days_ago=18)
        elif case == "after_approval":               # changed after the run was paid: the next run's concern
            self._run(cur, status="completed", prepared_days_ago=2, approved_days_ago=1)
            self._bank_change(cur, days_ago=0.5)
        else:
            self._bank_change(cur, emp="E9" if case == "not_in_the_run" else "E7",
                              days_ago=10 if case == "change_long_before" else 2)
            self._run(cur, status="cancelled" if case == "cancelled" else "pending_approval")
        assert self._fired(db_engine, sink) == []


# ── the engine: one broken rule no longer silences the rest; every run is recorded ──
def _broken(name="broken_rule", sql="SELECT nope FROM no_such_table", scope="global"):
    return det.Rule(name, "WARNING", 30, scope, sql, lambda: (), lambda r: (r[0], "x", {}))


def _stuffing_data(cur, ip="198.51.100.150"):
    for i in range(6):
        _event(cur, "auth.failure", identifier=f"user{i}", ip=ip, n=2)


class TestEngineResilience:
    def test_a_failing_rule_is_recorded_and_the_rules_after_it_still_run(self, db_engine, sink, monkeypatch):
        rules = list(det.RULES)
        monkeypatch.setattr(det, "RULES", [_broken()] + rules)
        cur = db_engine.cursor()
        _stuffing_data(cur)
        report = det.RunReport()
        out = det.run_global(cur, sink, report)
        assert "credential_stuffing" in [f["rule"] for f in out]
        assert report.rules_run == 1 + sum(r.scope == "global" for r in rules)
        [err] = report.errors
        assert err["rule"] == "broken_rule" and err["scope"] == "platform" and err["error"].startswith("UndefinedTable")

    def test_without_a_report_a_broken_rule_still_raises(self, db_engine, sink, monkeypatch):
        import psycopg2
        monkeypatch.setattr(det, "RULES", [_broken()])
        with pytest.raises(psycopg2.Error):
            det.run_global(db_engine.cursor(), sink)

    def _runs(self, db_engine):
        cur = db_engine.cursor()
        cur.execute("SELECT scopes, rules_run, rules_failed, findings, errors FROM att_master.detection_runs ORDER BY id")
        rows = cur.fetchall()
        cur.close()
        return rows

    def test_every_run_is_recorded(self, db_engine, sink):
        _stuffing_data(db_engine.cursor(), ip="198.51.100.151")
        out = det.run_detections(emit=sink)
        [(scopes, rules_run, failed, findings, errors)] = self._runs(db_engine)
        assert scopes >= 1 and rules_run >= len(det.RULES) and findings == len(out) >= 1
        assert (failed, errors) == (0, None), errors
        assert "soc.detection_rule_failed" not in sink.types()

    def test_failing_rules_raise_one_alert_until_the_cooldown(self, db_engine, sink, monkeypatch):
        monkeypatch.setattr(det, "RULES", [_broken(), _broken("broken_tenant_rule", scope="tenant")] + list(det.RULES))
        det.run_detections(emit=sink)
        det.run_detections(emit=sink)
        runs = self._runs(db_engine)
        assert len(runs) == 2 and all(r[2] >= 2 for r in runs)
        errors = json.loads(runs[0][4])
        assert {e["rule"] for e in errors} == {"broken_rule", "broken_tenant_rule"}
        assert "platform" in {e["scope"] for e in errors if e["rule"] == "broken_rule"}
        [alert] = [e for e in sink.events if e["event_type"] == "soc.detection_rule_failed"]
        assert alert["level"] == "ERROR" and alert["reason"] == "broken_rule,broken_tenant_rule"
        assert "broken_rule in platform" in alert["message"]

    def test_a_slow_rule_is_cut_off_and_recorded(self, db_engine, sink, monkeypatch):
        monkeypatch.setenv("DETECT_RULE_TIMEOUT_SECONDS", "1")
        monkeypatch.setattr(det, "RULES", [_broken("slow_rule", "SELECT 'k' FROM pg_sleep(3)")])
        det.run_detections(emit=sink)
        [(_, _, failed, _, errors)] = self._runs(db_engine)
        assert failed == 1 and json.loads(errors)[0]["error"].startswith("QueryCanceled")

    def test_old_runs_are_purged(self, db_engine, sink, monkeypatch):
        cur = db_engine.cursor()
        cur.execute("INSERT INTO att_master.detection_runs (ran_at, duration_ms, scopes, rules_run, rules_failed, findings) "
                    "VALUES (NOW() - INTERVAL '15 days', 1, 1, 1, 0, 0)")
        cur.close()
        monkeypatch.setattr(det, "RULES", [])
        det.run_detections(emit=sink)
        assert len(self._runs(db_engine)) == 1


class TestPasswordAcceptedEvent:
    """utils/auth.log_password_accepted: logged wherever a password checks out,
    under the same account_key as that account's failures."""

    def test_it_shares_the_failures_account_key(self, monkeypatch):
        import extensions
        from utils import auth
        seen = []
        monkeypatch.setattr(auth, "log_security_event", lambda et, msg, **f: seen.append((et, f)))
        monkeypatch.setattr(auth, "enqueue_write", lambda *a, **k: None)
        with extensions.app.app_context():
            auth._record_login_failure("Boss@Example.com")
            auth._clear_login_failures("boss@example.com")
        (fail_type, fail), (ok_type, ok) = seen
        assert (fail_type, ok_type) == ("auth.failure", "auth.password_accepted")
        assert ok["account_key"] == fail["account_key"] and len(ok["account_key"]) == 16
        assert ok["identifier"] == fail["identifier"] != "boss@example.com"     # masked, never the name
