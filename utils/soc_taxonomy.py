# -*- coding: utf-8 -*-
"""Classification of the product's security events for the SOC console.

The app emits ~150 distinct `event_type` strings through log_security_event().
The console needs to group them (family), explain them (label), rank them
(level) and tie the attack-shaped ones to MITRE ATT&CK so an analyst can pivot
on technique. This module is that single mapping.

Rules of the road
-----------------
* Map to ATT&CK only where the link is defensible. Events that are plain
  business audit (billing state changes, ticket updates, ...) or fraud /
  integrity signals that ATT&CK does not model (mock location, liveness
  failure) carry NO technique -- an empty list is the honest answer, and the
  UI shows the family instead.
* Unknown event types fall back to their dotted prefix, then to "other".
  A new `log_security_event("foo.bar", ...)` therefore shows up under the
  family "foo" immediately; it just has no technique until someone maps it.
* Pure functions, no I/O, so the whole table is unit-testable.
"""

LEVEL_RANK = {"DEBUG": 0, "INFO": 1, "WARNING": 2, "ERROR": 3, "CRITICAL": 4}
LEVELS = ("CRITICAL", "ERROR", "WARNING", "INFO")

# technique id -> (name). Only techniques referenced below.
MITRE = {
    "T1110": "Brute Force",
    "T1110.001": "Brute Force: Password Guessing",
    "T1110.003": "Brute Force: Password Spraying",
    "T1110.004": "Brute Force: Credential Stuffing",
    "T1078": "Valid Accounts",
    "T1190": "Exploit Public-Facing Application",
    "T1595": "Active Scanning",
    "T1595.002": "Active Scanning: Vulnerability Scanning",
    "T1595.003": "Active Scanning: Wordlist Scanning",
    "T1539": "Steal Web Session Cookie",
    "T1098": "Account Manipulation",
    "T1098.005": "Account Manipulation: Device Registration",
    "T1556.006": "Modify Authentication Process: Multi-Factor Authentication",
    "T1070": "Indicator Removal",
    "T1565.001": "Data Manipulation: Stored Data Manipulation",
    "T1213": "Data from Information Repositories",
    "T1567": "Exfiltration Over Web Service",
    "T1548": "Abuse Elevation Control Mechanism",
    "T1548.003": "Abuse Elevation Control Mechanism: Sudo and Sudo Caching",
    "T1136": "Create Account",
    "T1543.003": "Create or Modify System Process: Windows Service",
    "T1499": "Endpoint Denial of Service",
    "T1485": "Data Destruction",
    "T1059": "Command and Scripting Interpreter",
    "T1059.007": "Command and Scripting Interpreter: JavaScript",
    "T1083": "File and Directory Discovery",
    "T1657": "Financial Theft",
}

FAMILIES = {
    "auth": "Authentication",
    "access": "Access control",
    "waf": "Web application firewall",
    "honeypot": "Honeypot / deception",
    "ratelimit": "Rate limiting",
    "session": "Session security",
    "detection": "Correlation detections",
    "audit": "Audit integrity",
    "data": "Sensitive data access",
    "privacy": "Privacy & consent",
    "billing": "Payments & webhooks",
    "attendance": "Attendance integrity",
    "device": "Device posture",
    "admin": "Administrative activity",
    "validation": "Input validation",
    "app": "Application health",
    "frontend": "Browser telemetry",
    "soc": "SOC console",
    "other": "Other",
}

FAMILY_MCCUMBER = {
    "auth": {"state": "transmission", "property": "confidentiality", "countermeasure": "technology"},
    "access": {"state": "processing", "property": "confidentiality", "countermeasure": "policy"},
    "waf": {"state": "transmission", "property": "integrity", "countermeasure": "technology"},
    "honeypot": {"state": "transmission", "property": "availability", "countermeasure": "technology"},
    "ratelimit": {"state": "transmission", "property": "availability", "countermeasure": "technology"},
    "session": {"state": "transmission", "property": "confidentiality", "countermeasure": "technology"},
    "detection": {"state": "processing", "property": "integrity", "countermeasure": "technology"},
    "audit": {"state": "storage", "property": "integrity", "countermeasure": "policy"},
    "data": {"state": "storage", "property": "confidentiality", "countermeasure": "policy"},
    "privacy": {"state": "storage", "property": "confidentiality", "countermeasure": "human"},
    "billing": {"state": "processing", "property": "integrity", "countermeasure": "policy"},
    "attendance": {"state": "processing", "property": "integrity", "countermeasure": "human"},
    "device": {"state": "processing", "property": "integrity", "countermeasure": "technology"},
    "admin": {"state": "processing", "property": "confidentiality", "countermeasure": "human"},
    "validation": {"state": "transmission", "property": "integrity", "countermeasure": "technology"},
    "app": {"state": "processing", "property": "availability", "countermeasure": "technology"},
    "frontend": {"state": "transmission", "property": "integrity", "countermeasure": "technology"},
    "soc": {"state": "processing", "property": "integrity", "countermeasure": "human"},
    "other": {"state": "processing", "property": "integrity", "countermeasure": "technology"},
}

# Refused sign-ins to the product, at every door (company users, their MFA code,
# platform admins and theirs). The Overview "Failed logins" tile, its brief, the
# live strip and the log analyser's brute-force / stuffing rules all count these.
LOGIN_FAILURE_EVENTS = ("auth.failure", "auth.platform_admin_login_failed", "auth.mfa_failure",
                        "auth.platform_admin_mfa_failure")
# Completed sign-ins. Never an attempt at guessing: the log analyser counts them
# only to spot a success that follows many failures from the same address.
LOGIN_SUCCESS_EVENTS = ("auth.admin_login_success", "auth.platform_admin_login_success", "auth.oauth_login_success",
                        "auth.mobile_bridge_login", "auth.employee_login_success", "soc.login_success")

# (family, human label, techniques)
_EXACT = {
    # --- authentication ---
    "auth.failure": ("auth", "Failed login", ["T1110"]),
    "auth.lockout": ("auth", "Account locked after repeated failures", ["T1110"]),
    "auth.mfa_failure": ("auth", "MFA code rejected", ["T1110"]),
    "auth.platform_admin_login_failed": ("auth", "Platform-admin login failed", ["T1110"]),
    "auth.platform_admin_mfa_failure": ("auth", "Platform-admin MFA rejected", ["T1110"]),
    "auth.injection_attempt": ("auth", "Injection-shaped login input", ["T1190"]),
    "auth.2fa_reset": ("auth", "MFA reset", ["T1556.006"]),
    "auth.2fa_reset_denied": ("auth", "MFA reset denied", ["T1556.006"]),
    "auth.2fa_enrolled": ("auth", "MFA enrolled", []),
    "auth.2fa_enroll_failed": ("auth", "MFA enrolment failed", []),
    "auth.password_changed": ("auth", "Password changed", ["T1098"]),
    "auth.recovery_email_changed": ("auth", "Recovery email changed", ["T1098"]),
    "auth.recovery_email_change_refused": ("auth", "Recovery email change refused (wrong password)", ["T1098"]),
    # utils/bank_change.py: someone holding a session tried to move where salary is paid.
    "employee.bank_change_refused": ("auth", "Salary bank account change refused (password missing or wrong)",
                                     ["T1657"]),
    "auth.new_login_ip": ("auth", "Sign-in from a new address", ["T1078"]),
    "auth.password_accepted": ("auth", "Password accepted", ["T1078"]),
    "auth.admin_login_success": ("auth", "Admin login", ["T1078"]),
    "auth.employee_login_success": ("auth", "Employee app login", ["T1078"]),
    "auth.platform_admin_login_success": ("auth", "Platform-admin login", ["T1078"]),
    "auth.oauth_login_success": ("auth", "OAuth login", ["T1078"]),
    "auth.mobile_bridge_login": ("auth", "Mobile-to-web bridge login", ["T1078"]),
    "auth.step_up_verified": ("auth", "Step-up MFA passed", []),
    "auth.mfa_email_missing": ("auth", "MFA email missing", []),
    # Platform operator console (blueprints/platform_admin/authenticator.py)
    "auth.platform_admin_reauth_failed": ("auth", "Platform-admin password re-check failed", ["T1110"]),
    "auth.platform_admin_totp_enrolled": ("auth", "Platform-admin authenticator app added", []),
    "auth.platform_admin_totp_removed": ("auth", "Platform-admin authenticator app removed", ["T1556.006"]),
    "auth.platform_admin_step_up": ("auth", "Platform-admin confirmed before a destructive action", []),
    # --- access ---
    "access.denied": ("access", "Access denied", []),
    # PLATFORM_ADMIN_ALLOWED_CIDRS (app_setup/security.py)
    "platform.ip_denied": ("access", "Platform console request from outside its allow-list", []),
    "access.private_file_refused": ("access", "Stored file path outside private uploads refused", []),
    "tenant.session_mismatch": ("access", "Session used on another tenant's URL", ["T1078"]),
    # --- session ---
    "session.compromised": ("session", "Session flagged compromised", ["T1539"]),
    "session.browser_changed": ("session", "Session changed browser", ["T1539"]),
    "session.network_changed": ("session", "Session changed network", []),
    "session.rejected": ("session", "Session rejected", ["T1539"]),
    # --- WAF / rate limit ---
    "waf.sqli_blocked": ("waf", "SQL injection blocked", ["T1190"]),
    "waf.xss_blocked": ("waf", "Cross-site scripting blocked", ["T1190"]),
    "waf.path_traversal_blocked": ("waf", "Path traversal blocked", ["T1190", "T1083"]),
    "waf.jndi_blocked": ("waf", "JNDI / Log4Shell probe blocked", ["T1190"]),
    "waf.scanner_ua_blocked": ("waf", "Attack tool blocked (User-Agent)", ["T1595.002"]),
    "waf.auto_ban": ("waf", "IP auto-banned after repeated blocks", ["T1190"]),
    # The other firewall layers (docs/FIREWALL.md). Named firewall.* so the
    # Overview's "WAF blocks" counter (event_type LIKE 'waf.%') stays the app's own.
    "firewall.fail2ban_ban": ("waf", "fail2ban banned an address on the host", ["T1110", "T1190"]),
    "firewall.agent_signature_invalid": ("waf", "Firewall agent request with a bad signature", []),
    "siem.ingest_signature_invalid": ("waf", "SIEM collector request with a bad signature", []),
    # Named secops.* rather than waf.* so soc_queries' "WAF blocks" counter
    # (event_type LIKE 'waf.%') doesn't count them as blocks.
    "secops.ban_review_raised": ("waf", "Address awaiting a SOC ban decision", ["T1190"]),
    "secops.ban_review_failed": ("waf", "Ban review could not be recorded", []),
    "waf.ban_skipped_shared_ip": ("waf", "Ban withheld (shared address)", []),
    "waf.ban_write_failed": ("waf", "Ban could not be written", []),
    "waf.redis_error": ("waf", "WAF counter store error", []),
    "ratelimit.exceeded": ("ratelimit", "Rate limit exceeded", ["T1499", "T1110"]),
    # --- deception ---
    "secops.honeypot_triggered": ("honeypot", "Honeypot path requested", ["T1595"]),
    "honeypot.tcp_decoy_hit": ("honeypot", "TCP decoy port probed", ["T1595"]),
    "honeypot.tcp_report_invalid": ("honeypot", "Forged honeypot report", ["T1190"]),
    "secops.honeypot_ban_withheld": ("honeypot", "Honeypot ban withheld (shared address)", []),
    # --- audit integrity ---
    "audit.chain_violation": ("audit", "Audit hash-chain violation", ["T1070", "T1565.001"]),
    # --- data ---
    "data.reveal": ("data", "Sensitive field revealed", ["T1213"]),
    "data.update": ("data", "Sensitive data updated", []),
    "privacy.export": ("privacy", "Personal-data export", ["T1213"]),
    "privacy.erased": ("privacy", "Personal data erased", []),
    "privacy.request_opened": ("privacy", "Privacy request opened", []),
    "privacy.consent": ("privacy", "Consent recorded", []),
    # --- forged / replayed provider callbacks ---
    "billing.signature_invalid": ("billing", "Payment signature invalid", ["T1190"]),
    "billing.overdue_signature_invalid": ("billing", "Overdue-payment signature invalid", ["T1190"]),
    "billing.overdue_order_tenant_mismatch": ("billing", "Payment order / tenant mismatch", ["T1190"]),
    "seats.signature_invalid": ("billing", "Seat-purchase signature invalid", ["T1190"]),
    "employees.imported": ("admin", "Employees registered from an Excel sheet", []),
    "auto_debit.signature_invalid": ("billing", "Auto-debit signature invalid", ["T1190"]),
    "org.trial_signature_invalid": ("billing", "Trial signature invalid", ["T1190"]),
    "org.trial_subscription_mismatch": ("billing", "Trial subscription mismatch", ["T1190"]),
    "org.duplicate_company_blocked": ("admin", "Duplicate company signup blocked", []),
    # --- integrity / fraud (no ATT&CK equivalent) ---
    "attendance.combo_rejected": ("attendance", "Punch rejected: factor policy", []),
    "attendance.office_networks_changed": ("attendance", "Office network list changed", ["T1098"]),
    "employee.photo_change_refused": ("attendance", "Employee's own check-in photo change refused", []),
    "device.wifi_risk_reported": ("device", "Risky Wi-Fi reported by device", []),
    # --- app health ---
    "app.server_error": ("app", "Unhandled server error", []),
    # utils/detections._record_run: a rule that cannot run is a blind spot.
    "soc.detection_rule_failed": ("soc", "Detection rule failed to run", []),
    "validation.failure": ("validation", "Input validation failure", []),
    # --- browser telemetry (blueprints/core.py: /csp-report, /api/client-log) ---
    # A CSP violation is how an injected script or a hijacked third-party
    # resource first shows up, so it gets the XSS technique.
    "frontend.csp_violation": ("frontend", "Content-Security-Policy violation", ["T1059.007"]),
    "frontend.js_error": ("frontend", "Browser JavaScript error", []),
    "frontend.unhandled_rejection": ("frontend", "Browser unhandled promise rejection", []),
    "frontend.resource_error": ("frontend", "Browser resource failed to load", []),
}

_PREFIX = {
    "auth": ("auth", []),
    "access": ("access", []),
    "waf": ("waf", ["T1190"]),
    "firewall": ("waf", []),
    "honeypot": ("honeypot", ["T1595"]),
    "secops": ("honeypot", []),
    "session": ("session", []),
    "audit": ("audit", []),
    "data": ("data", []),
    "privacy": ("privacy", []),
    "billing": ("billing", []),
    "seats": ("billing", []),
    "auto_debit": ("billing", []),
    "trial_billing": ("billing", []),
    "payout": ("billing", []),
    "org": ("admin", []),
    "platform_admin": ("admin", []),
    "admin": ("admin", []),
    "attendance": ("attendance", []),
    "device": ("device", []),
    "ratelimit": ("ratelimit", []),
    "validation": ("validation", []),
    "app": ("app", []),
    "frontend": ("frontend", []),
    "db": ("app", []),          # db.unavailable: PostgreSQL down, requests answered 503
    "tenant": ("access", []),
    "mfa": ("auth", []),
    "webauthn": ("auth", []),
    "soc": ("soc", []),
    "detection": ("detection", []),
}

# Correlation rules from utils/detections.py: name -> (label, techniques, what it means)
DETECTIONS = {
    "credential_stuffing": ("Credential stuffing", ["T1110.004"],
                            "One source address failing against many distinct accounts."),
    "distributed_bruteforce": ("Distributed brute force", ["T1110.001"],
                               "Many source addresses failing against one account."),
    "tenant_boundary_probe": ("Tenant boundary probe", ["T1190"],
                              "A session reaching for another company's data."),
    "privilege_probe": ("Privilege probe", ["T1548"],
                        "Repeated attempts at actions above the caller's role."),
    "recon_then_probe": ("Recon followed by attack", ["T1595", "T1190"],
                         "Honeypot / scanner activity then attack-shaped requests from the same source."),
    "pii_reveal_burst": ("PII reveal burst", ["T1213"],
                         "An account revealing masked personal fields at an unusual rate."),
    "waf_burst_distributed": ("Distributed WAF burst", ["T1190"],
                              "Many addresses hitting the WAF at once."),
    "csp_violation_burst": ("CSP violation burst", ["T1059.007"],
                            "Many browsers reporting blocked content on the same page at once: "
                            "a likely injected script or hijacked third-party resource."),
    "mass_export": ("Mass data export", ["T1213", "T1567"],
                    "Repeated bulk exports by one account."),
    "sensitive_admin_change": ("Sensitive admin change", ["T1098"],
                               "Privilege / payout / security-setting change."),
    "mass_delete": ("Mass deletion", ["T1485"],
                    "Many deletes by one account in a short time."),
    "admin_new_country": ("Admin sign-in from a new country", ["T1078"],
                          "An admin account signing in from a country it has never signed in from."),
    "account_takeover_pattern": ("Account takeover pattern", ["T1078", "T1098"],
                                 "A sign-in from a new address, then the password, MFA or recovery email "
                                 "changed from that address."),
    "password_guessed": ("Password guessed", ["T1110.001", "T1078"],
                         "A password accepted after a run of wrong ones for the same account: it was "
                         "probably guessed, and is now known to whoever guessed it."),
    "stuffing_success": ("Credential stuffing succeeded", ["T1110.004", "T1078"],
                         "A password accepted from an address that had just failed against many other "
                         "accounts: one entry of a leaked credential list worked here."),
    "payroll_diversion_risk": ("Payroll diversion risk", ["T1657", "T1565.001"],
                               "An employee's salary bank account changed shortly before a salary run that "
                               "pays them: the usual way stolen sign-ins are turned into money."),
    "watchlist_hit": ("Watchlist activity", [],
                      "Activity from an address, range or account an analyst put on the watchlist: the "
                      "next attempt by someone already seen."),
    "repeat_liveness_failure": ("Repeated liveness failure", [],
                                "Punch attempts failing the liveness check repeatedly (spoofing indicator)."),
    "impossible_travel": ("Impossible travel", ["T1078"],
                          "Punches too far apart in space for the elapsed time."),
    "shared_device": ("Shared device", [],
                      "One phone punching for several employees (buddy punching)."),
    "repeat_mock_location": ("Repeated mock location", [],
                             "Repeated punches flagged as GPS-spoofed."),
    "photo_replay": ("Photo replay", [],
                     "The same punch photo reused across punches or employees (replayed image)."),
    "payroll_off_hours": ("Payroll access out of hours", ["T1078", "T1213"],
                          "Salary, payslip or bank data opened or changed outside the company's "
                          "working hours, on a non-working day or on a holiday."),
    "session_browser_switch": ("Session moved to another browser", ["T1539"],
                               "A signed-in session used from a different browser family: a copied "
                               "session cookie, or DevTools device emulation."),
    "session_network_hopping": ("Session network hopping", ["T1539"],
                                "One account's session moving across several networks in a short time."),
    "http_error_spike": ("HTTP error spike", ["T1595", "T1190"],
                         "Far more 401 / 403 / 404 / 429 or server-error responses than usual: "
                         "scanning, a brute-force run, or a failing part of the app."),
    # ── SIEM collector correlations (utils/siem_correlations.py): the same
    # detections over the rest of the estate, from att_master.siem_events.
    "siem_bruteforce": ("Host brute force (SIEM)", ["T1110.001"],
                        "One source failing authentication many times against one host the "
                        "collectors watch."),
    "siem_password_spray": ("Password spraying (SIEM)", ["T1110.003"],
                            "One source failing authentication against many accounts across the "
                            "collectors' hosts."),
    "siem_sudo_escalation": ("Sudo escalation burst (SIEM)", ["T1548.003"],
                             "An unusual burst of privilege commands on one collector-covered host."),
    "siem_win_account_probe": ("Windows account probing (SIEM)", ["T1110.001"],
                               "One source failing Windows logons (4625) against many accounts."),
    "siem_win_priv_assign": ("Windows privilege events (SIEM)", ["T1136", "T1543.003"],
                             "A burst of special-privilege logons, group changes or new services "
                             "(4672 / 4732 / 7045) on one host."),
    "siem_web_attack_burst": ("Web attack burst (SIEM)", ["T1190"],
                              "Many flagged web requests (injection, probes, denied paths) from one "
                              "source on a collector-covered web server."),
    "siem_account_created": ("New accounts burst (SIEM)", ["T1136"],
                             "Several new accounts created at once on one host (4720 / useradd)."),
    "siem_failed_then_success": ("Brute force succeeded (SIEM)", ["T1110", "T1078"],
                                 "Authentication failed from a source and then succeeded from the same "
                                 "source: the run probably found a working password."),
}


def _technique(tid):
    return {"id": tid, "name": MITRE.get(tid, tid),
            "url": "https://attack.mitre.org/techniques/" + tid.replace(".", "/") + "/"}


def classify(event_type, level=None):
    """-> {family, family_label, label, mitre:[{id,name,url}], known:bool}."""
    et = (event_type or "").strip()
    if et.startswith("detection."):
        name = et.split(".", 1)[1]
        label, tids, _ = DETECTIONS.get(name, (name.replace("_", " ").capitalize(), [], ""))
        return {"family": "detection", "family_label": FAMILIES["detection"], "label": label,
                "mitre": [_technique(t) for t in tids], "known": name in DETECTIONS}
    if et in _EXACT:
        fam, label, tids = _EXACT[et]
        return {"family": fam, "family_label": FAMILIES[fam], "label": label,
                "mitre": [_technique(t) for t in tids], "known": True,
                "mccumber": FAMILY_MCCUMBER.get(fam, FAMILY_MCCUMBER["other"])}
    prefix = et.split(".", 1)[0] if et else ""
    if prefix in _PREFIX:
        fam, tids = _PREFIX[prefix]
        label = et.split(".", 1)[1].replace("_", " ").capitalize() if "." in et else et
        return {"family": fam, "family_label": FAMILIES[fam], "label": label,
                "mitre": [_technique(t) for t in tids], "known": False,
                "mccumber": FAMILY_MCCUMBER.get(fam, FAMILY_MCCUMBER["other"])}
    return {"family": "other", "family_label": FAMILIES["other"], "label": et or "(blank)",
            "mitre": [], "known": False, "mccumber": FAMILY_MCCUMBER["other"]}


def mccumber_of(event_type):
    return classify(event_type)["mccumber"]


def family_of(event_type):
    return classify(event_type)["family"]


def level_rank(level):
    return LEVEL_RANK.get((level or "").upper(), 1)


def is_alert(event_type, level):
    """What the console calls an *alert*: a correlation detection, or anything
    logged at ERROR / CRITICAL (the same bar utils/alerts.py uses to page)."""
    return (event_type or "").startswith("detection.") or level_rank(level) >= LEVEL_RANK["ERROR"]


def severity_of(event_type, level):
    """critical | high | medium | low | info, from the log level (what the code
    chose) with detections never below 'high' when they page."""
    r = level_rank(level)
    if r >= 4:
        return "critical"
    if r == 3:
        return "high"
    if r == 2:
        return "medium"
    return "info"


def tenant_hint(path):
    """Best-effort tenant slug from a request path ('/acme/admin' -> 'acme').
    Returns None for the platform's own top-level routes. Only the fallback for
    rows recorded before security_events.tenant existed; a hint, never an
    authorisation decision."""
    if not path or not path.startswith("/"):
        return None
    seg = path.split("/", 2)[1].lower() if len(path) > 1 else ""
    if not seg:
        return None
    try:
        from utils.tenant_routing import RESERVED_PATH_SEGMENTS
    except Exception:       # pragma: no cover - import-time safety only
        RESERVED_PATH_SEGMENTS = frozenset()
    if seg in RESERVED_PATH_SEGMENTS or "." in seg:
        return None
    return seg
