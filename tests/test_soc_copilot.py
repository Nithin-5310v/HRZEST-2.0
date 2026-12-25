# -*- coding: utf-8 -*-
"""Unit tests for the offline deterministic SOC Copilot analyzer (no database)."""
import pytest

from utils import soc_copilot


@pytest.mark.parametrize("case_patch,events,expected_cat", [
    ({"title": "Brute force on admin"}, [{"event_type": "auth.failure"}], "brute_force"),
    ({"title": "Credential stuffing spike"}, [], "credential_stuffing"),
    ({"title": "Mass export detected"}, [{"event_type": "data.export"}], "mass_export"),
    ({"title": "Malware upload blocked"}, [], "malware_upload"),
    ({"title": "Privilege escalation"}, [], "privilege_change"),
    ({"title": "Impossible travel alert"}, [], "impossible_travel"),
    ({"title": "SQLi attempt"}, [{"event_type": "waf.sqli_blocked"}], "waf"),
    ({"title": "Decoy hit"}, [{"event_type": "honeypot.triggered"}], "honeypot"),
    ({"title": "Unusual activity"}, [], "default"),
])
def test_copilot_category_selection(case_patch, events, expected_cat):
    case = {"id": 1, "severity": "high", "status": "open", "source_type": "event", **case_patch}
    res = soc_copilot.analyze_case(case, events)
    assert res["mode"] == "offline-rule-based"
    assert res["category"] == expected_cat
    assert len(res["recommendations"]) >= 2
    assert "Advisory only" in res["safety_notice"]


def test_copilot_extracts_unique_ips_mitre_and_window():
    case = {
        "id": 42,
        "title": "Repeated login failures",
        "severity": "critical",
        "status": "investigating",
        "created_at": "2026-12-26T00:00:00Z",
    }
    events = [
        {"ip": "203.0.113.10", "path": "/login", "event_type": "auth.failure", "created_at": "2026-12-26T00:05:00Z"},
        {"ip": "203.0.113.10", "path": "/api/auth", "event_type": "auth.failure", "created_at": "2026-12-26T00:01:00Z"},
        {"ip": "198.51.100.7", "path": "/login", "event_type": "auth.lockout", "created_at": "2026-12-26T00:10:00Z"},
    ]
    res = soc_copilot.analyze_case(case, events)
    assert res["unique_ips"] == ["203.0.113.10", "198.51.100.7"]
    assert res["timeline_window"] == {"start": "2026-12-26T00:01:00Z", "end": "2026-12-26T00:10:00Z"}
    assert len(res["mitre_techniques"]) >= 1
    assert "2 unique IP(s)" in res["summary"]
    assert "2 distinct endpoint(s)" in res["summary"]


def test_copilot_handles_empty_or_malformed_inputs():
    res = soc_copilot.analyze_case(None, [None, "bad", {}])
    assert res["category"] == "default"
    assert res["unique_ips"] == []
    assert res["mitre_techniques"] == []
