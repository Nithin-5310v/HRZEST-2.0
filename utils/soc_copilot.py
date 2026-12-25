# -*- coding: utf-8 -*-
"""Offline-first, deterministic SOC Copilot analyzer.

Treats all case and security-event fields as untrusted data: never executes
commands, never makes network/LLM calls, and never follows embedded text.
"""
import datetime

from utils import soc_taxonomy as tax

_RECOMMENDATIONS_BY_TYPE = {
    "brute_force": [
        {"action": "Review targeted account login history and verify whether any sign-in succeeded after the burst.", "requires_approval": False},
        {"action": "Temporarily ban the offending source IP if traffic continues outside expected office/VPN ranges.", "requires_approval": True},
    ],
    "credential_stuffing": [
        {"action": "Check if any tested accounts succeeded; force password reset and revoke sessions for affected users.", "requires_approval": True},
        {"action": "Ban the source IP/ASN burst and verify rate-limit thresholds.", "requires_approval": True},
    ],
    "mass_export": [
        {"action": "Verify business justification with the staff member who initiated the export.", "requires_approval": False},
        {"action": "Revoke active sessions and lock the account if the export was unauthorized.", "requires_approval": True},
    ],
    "malware_upload": [
        {"action": "Inspect the malware signature and uploader account history; check prior uploads from the same user/IP.", "requires_approval": False},
        {"action": "Quarantine related uploads and disable the uploading account pending investigation.", "requires_approval": True},
    ],
    "privilege_change": [
        {"action": "Confirm the role or permission change was authorized via change management.", "requires_approval": False},
        {"action": "Revert unauthorized role grants and revoke all active sessions for both actor and target.", "requires_approval": True},
    ],
    "impossible_travel": [
        {"action": "Compare GeoIP locations, ASN, and User-Agent across the two sign-ins.", "requires_approval": False},
        {"action": "Revoke active sessions and require a password/2FA reset if the second location is unrecognized.", "requires_approval": True},
    ],
    "waf": [
        {"action": "Inspect the matched WAF rule and request path to confirm true-positive exploitation vs. benign input.", "requires_approval": False},
        {"action": "Ban the source IP or device if probing continues across multiple endpoints.", "requires_approval": True},
    ],
    "honeypot": [
        {"action": "Check whether the source IP touched any real application endpoints before or after the decoy hit.", "requires_approval": False},
        {"action": "Ban the source IP at the application/firewall layer.", "requires_approval": True},
    ],
}

_DEFAULT_RECOMMENDATIONS = [
    {"action": "Inspect correlated source events and pivot on the related IP or account in Lookup.", "requires_approval": False},
    {"action": "Export the SHA-256 evidence bundle before applying containment actions.", "requires_approval": False},
    {"action": "Apply temporary IP/device ban or session revocation only after confirming malicious intent.", "requires_approval": True},
]


def _pick_category(case, events):
    src = str((case or {}).get("source_type") or "").lower()
    title = str((case or {}).get("title") or "").lower()
    types = " ".join(str(e.get("event_type") or "") for e in events).lower()
    blob = f"{src} {title} {types}".replace("_", " ")
    if "impossible travel" in blob:
        return "impossible_travel"
    if "credential stuffing" in blob:
        return "credential_stuffing"
    if "brute" in blob or "lockout" in blob or "auth.failure" in blob:
        return "brute_force"
    if "mass export" in blob or "data.export" in blob:
        return "mass_export"
    if "malware" in blob or "upload." in blob:
        return "malware_upload"
    if "privilege" in blob or "role" in blob:
        return "privilege_change"
    if "honeypot" in blob:
        return "honeypot"
    if "waf." in blob:
        return "waf"
    return "default"


def analyze_case(case, source_events=None):
    """Return a deterministic triage summary and recommended actions for a case."""
    events = [e for e in (source_events or []) if isinstance(e, dict)]
    techniques = {}
    ips = []
    seen_ips = set()
    paths = set()
    timestamps = []

    for ev in events:
        ip = ev.get("ip")
        if ip and str(ip) not in seen_ips:
            seen_ips.add(str(ip))
            ips.append(str(ip))
        path = ev.get("path")
        if path:
            paths.add(str(path))
        ts = ev.get("created_at")
        if ts:
            timestamps.append(str(ts))
        et = ev.get("event_type")
        if et:
            for m in tax.classify(et).get("mitre", []):
                if m["id"] not in techniques:
                    techniques[m["id"]] = m

    timestamps.sort()
    window_start = timestamps[0] if timestamps else (case or {}).get("created_at")
    window_end = timestamps[-1] if timestamps else (case or {}).get("created_at")

    cat = _pick_category(case, events)
    recs = _RECOMMENDATIONS_BY_TYPE.get(cat, _DEFAULT_RECOMMENDATIONS)
    title = str((case or {}).get("title") or "Unknown")[:140]
    sev = (case or {}).get("severity") or "unknown"
    status = (case or {}).get("status") or "open"

    parts = [
        f'Case "{title}" ({sev} severity, status: {status}).',
        f"Correlated {len(events)} event(s) across {len(ips)} unique IP(s)"
        + (f" touching {len(paths)} distinct endpoint(s)." if paths else "."),
    ]
    if techniques:
        tech_str = ", ".join(f"{t['id']} ({t['name']})" for t in techniques.values())
        parts.append(f"Mapped MITRE ATT&CK techniques: {tech_str}.")
    else:
        parts.append("No specific MITRE ATT&CK technique mapped to the correlated events.")

    return {
        "mode": "offline-rule-based",
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "category": cat,
        "summary": " ".join(parts),
        "timeline_window": {"start": window_start, "end": window_end},
        "unique_ips": ips[:20],
        "mitre_techniques": list(techniques.values()),
        "recommendations": recs,
        "safety_notice": "Advisory only: log contents are treated as untrusted data. Containment requires explicit analyst action.",
    }
