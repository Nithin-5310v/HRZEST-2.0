# -*- coding: utf-8 -*-
"""Detection rules over the telemetry the platform already collects.

The app records a lot -- security_events, audit_logs, punch_evidence -- but
until now nothing *correlated* it: a human had to notice that one IP failed
against twelve accounts, or that one phone punched for four employees. This
module is that correlation layer. It is deliberately plain SQL + thresholds:
auditable, tunable by env, and testable with fixture rows.

How it runs
-----------
run_detections() is called on a schedule (wsgi.py, every few minutes, in
every worker). Each rule is a query returning (key, count, detail). A hit is
emitted through log_security_event() at the rule's level -- so it persists to
security_events (visible on the SOC dashboard), is logged as JSON (ships to
Loki), and ERROR-level rules page via the existing webhook/email alerting.
Duplicate suppression is a per-(rule, key) cooldown row claimed with an
atomic upsert, so N gunicorn workers each running the job produce one alert.

Scope: security_events is written by a background thread with no tenant
context, so it lives in the `public` schema and its rules run once.
punch_evidence and audit_logs are per tenant; those rules run per tenant
schema and prefix the key with the tenant.

Source-address caveat: the IP-keyed rules need real client IPs. Behind a
gateway that collapses every visitor to one address they cannot fire (see
utils/client_ip.py) -- the app already logs that condition loudly.
"""
import os
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable, Optional


# Audit actions that read or change pay, payslips or bank details
# (blueprints/payroll.py, disbursement, self-service): what payroll_off_hours watches.
PAYROLL_ACTIONS = ("view_salary_list", "view_salary_report", "export_salary_report", "view_payslip",
                   "download_payslip", "download_tax_statement", "update_salary", "apply_hike",
                   "update_bank_details", "save_payout_bank_config", "unlock_payroll")


# The account a failed sign-in was against. auth.failure stores the name masked
# ("j***@gmail.com" -- utils/auth.py), which every j...@gmail.com shares, so the
# rules group by the keyed fingerprint stored with it (extra_json.account_key)
# and fall back to the masked name for rows written before it. Pulled out with a
# regex, not a JSON cast, for the same reason as csp_violation_burst below.
_ACCOUNT = "COALESCE(substring(extra_json from '\"account_key\": \"([0-9a-f]{16})\"'), identifier)"
_KEY_OF = "substring({t}.extra_json from '\"account_key\": \"([0-9a-f]{{16}})\"')"

# Wrong passwords, at every door that has one (company sign-in, the apps, the
# platform admin). Not the emailed-code failures: those come after the password.
PASSWORD_FAILURE_EVENTS = ("auth.failure", "auth.platform_admin_login_failed")
_PW_FAIL_IN = "('" + "', '".join(PASSWORD_FAILURE_EVENTS) + "')"

# Passwords that checked out in the last 10 minutes (auth.password_accepted, from
# utils/auth.log_password_accepted): one row per account, company and address.
_ACCEPTED = (
    "WITH ok AS (SELECT " + _KEY_OF.format(t="security_events") + " AS acct, COALESCE(tenant, '') AS t, ip, "
    "  MIN(created_at) AS at, MAX(identifier) AS who FROM security_events "
    "  WHERE event_type = 'auth.password_accepted' AND created_at > NOW() - INTERVAL '10 minutes' "
    "  GROUP BY 1, 2, 3) ")


def _int(name, default):
    try:
        return max(1, int(os.environ.get(name, str(default))))
    except ValueError:
        return default


def interval_minutes():
    """How often the scheduler runs the engine (wsgi.py, DETECTIONS_INTERVAL_MINUTES)."""
    return _int("DETECTIONS_INTERVAL_MINUTES", 5)


@dataclass
class Rule:
    name: str
    level: str                       # WARNING | ERROR (ERROR pages)
    cooldown_minutes: int
    scope: str                       # "global" (public schema) | "tenant"
    sql: str
    params: Callable[[], tuple]
    describe: Callable[[tuple], tuple]   # row -> (key, human description, extra fields)
    summary: str = ""
    # For a rule SQL alone cannot express (the watchlist matches address ranges in
    # Python): fetch(cursor) -> rows, used instead of `sql`.
    fetch: Optional[Callable] = None

    def rows(self, cursor):
        if self.fetch is not None:
            return self.fetch(cursor)
        cursor.execute(self.sql, self.params())
        return cursor.fetchall()


def _at(tenant):
    """' at <company>' for a message, or '' when the event had no company."""
    return f" at {tenant}" if tenant else ""


# ── rule definitions ────────────────────────────────────────────────────────
def _rules():
    stuff_ids = _int("DETECT_STUFFING_IDENTIFIERS", 5)
    stuff_n = _int("DETECT_STUFFING_ATTEMPTS", 8)
    spray_ips = _int("DETECT_SPRAY_IPS", 5)
    mass_n = _int("DETECT_MASS_EXPORT_COUNT", 5)
    spike_n = _int("DETECT_HTTP_ERROR_SPIKE_COUNT", 100)
    session_nets = _int("DETECT_SESSION_NETWORKS", 4)
    try:
        grace = max(0, int(os.environ.get("DETECT_OFF_HOURS_GRACE_MINUTES", "120")))
    except ValueError:
        grace = 120
    spike_x = _int("DETECT_HTTP_ERROR_SPIKE_FACTOR", 5)
    reveal_n = _int("DETECT_PII_REVEAL_COUNT", 20)
    travel_km = _int("DETECT_TRAVEL_KM", 200)
    travel_min = _int("DETECT_TRAVEL_MINUTES", 60)
    device_emps = _int("DETECT_SHARED_DEVICE_EMPLOYEES", 3)
    mock_n = _int("DETECT_MOCK_LOCATION_COUNT", 3)
    live_n = _int("DETECT_LIVENESS_FAIL_COUNT", 5)
    waf_n = _int("DETECT_WAF_BURST_COUNT", 50)
    waf_ips = _int("DETECT_WAF_BURST_IPS", 5)
    csp_n = _int("DETECT_CSP_BURST_COUNT", 20)
    csp_sources = _int("DETECT_CSP_BURST_SOURCES", 3)
    delete_n = _int("DETECT_MASS_DELETE_COUNT", 5)
    guessed_n = _int("DETECT_PASSWORD_GUESSED_FAILURES", 8)
    stuffed_accounts = _int("DETECT_STUFFING_SUCCESS_ACCOUNTS", 5)
    bank_days = _int("DETECT_BANK_CHANGE_DAYS", 7)
    from utils import soc_watchlist

    return [
        Rule(
            "credential_stuffing", "ERROR", 30, "global",
            "SELECT ip, COUNT(DISTINCT " + _ACCOUNT + "), COUNT(*) FROM security_events "
            "WHERE event_type='auth.failure' AND created_at > NOW() - INTERVAL '10 minutes' AND ip IS NOT NULL "
            "GROUP BY ip HAVING COUNT(DISTINCT " + _ACCOUNT + ") >= %s AND COUNT(*) >= %s",
            lambda: (stuff_ids, stuff_n),
            lambda r: (r[0], f"One source failed authentication against {r[1]} different accounts "
                       f"({r[2]} attempts in 10 minutes)", {"ip": r[0], "failed_count": r[2]}),
        ),
        Rule(
            "distributed_bruteforce", "ERROR", 30, "global",
            "SELECT " + _ACCOUNT + " AS account, MIN(identifier), COUNT(DISTINCT ip), COUNT(*) FROM security_events "
            "WHERE event_type='auth.failure' AND created_at > NOW() - INTERVAL '10 minutes' "
            "AND identifier IS NOT NULL AND ip IS NOT NULL "
            "GROUP BY account HAVING COUNT(DISTINCT ip) >= %s",
            lambda: (spray_ips,),
            lambda r: (r[0], f"Account '{r[1]}' is being attacked from {r[2]} different addresses "
                       f"({r[3]} failures in 10 minutes)", {"identifier": r[1], "failed_count": r[3]}),
        ),
        Rule(
            "tenant_boundary_probe", "ERROR", 30, "global",
            "SELECT COALESCE(identifier, ip), COUNT(*) FROM security_events "
            "WHERE event_type='tenant.session_mismatch' AND created_at > NOW() - INTERVAL '15 minutes' "
            "GROUP BY COALESCE(identifier, ip) HAVING COUNT(*) >= 3",
            lambda: (),
            lambda r: (r[0], f"{r[1]} requests presented one tenant's session against another tenant's URL "
                       f"in 15 minutes", {"identifier": r[0]}),
        ),
        Rule(
            "privilege_probe", "ERROR", 30, "global",
            "SELECT identifier, COUNT(*) FROM security_events "
            "WHERE event_type='access.denied' AND level='ERROR' AND identifier IS NOT NULL "
            "AND created_at > NOW() - INTERVAL '15 minutes' GROUP BY identifier HAVING COUNT(*) >= 5",
            lambda: (),
            lambda r: (r[0], f"'{r[0]}' hit {r[1]} role-restricted routes without the required role "
                       f"in 15 minutes", {"identifier": r[0]}),
        ),
        Rule(
            "recon_then_probe", "ERROR", 60, "global",
            # Each follow-up event once (it counted honeypot-hit x follow-up pairs), real
            # blocks only (not WAF housekeeping such as waf.auto_ban, which the honeypot
            # hit itself writes under SOC_AUTO_BAN), and never the hit itself.
            "SELECT COALESCE(h.identifier, h.ip) AS src, COUNT(DISTINCT e.id) FROM security_events h "
            "JOIN security_events e ON e.ip = COALESCE(h.identifier, h.ip) AND e.created_at >= h.created_at "
            "AND e.id <> h.id "
            "WHERE h.event_type IN ('honeypot.tcp_decoy_hit','secops.honeypot_triggered') "
            "AND h.created_at > NOW() - INTERVAL '60 minutes' "
            "AND (e.event_type LIKE 'waf.%%\\_blocked' ESCAPE '\\' "
            "OR e.event_type IN ('auth.failure','access.denied','auth.injection_attempt')) "
            "GROUP BY COALESCE(h.identifier, h.ip)",
            lambda: (),
            lambda r: (r[0], f"{r[0]} touched a honeypot and then probed the application "
                       f"({r[1]} follow-up events)", {"ip": r[0]}),
        ),
        Rule(
            "pii_reveal_burst", "WARNING", 60, "global",
            "SELECT identifier, COUNT(*) FROM security_events "
            "WHERE event_type='data.reveal' AND identifier IS NOT NULL "
            "AND created_at > NOW() - INTERVAL '10 minutes' GROUP BY identifier HAVING COUNT(*) >= %s",
            lambda: (reveal_n,),
            lambda r: (r[0], f"'{r[0]}' revealed masked personal data {r[1]} times in 10 minutes",
                       {"identifier": r[0]}),
        ),
        Rule(
            "waf_burst_distributed", "ERROR", 30, "global",
            "SELECT 'waf', COUNT(*), COUNT(DISTINCT ip) FROM security_events "
            "WHERE event_type LIKE 'waf.%%_blocked' AND created_at > NOW() - INTERVAL '5 minutes' "
            "HAVING COUNT(*) >= %s AND COUNT(DISTINCT ip) >= %s",
            lambda: (waf_n, waf_ips),
            lambda r: ("waf", f"{r[1]} WAF blocks from {r[2]} addresses in 5 minutes (coordinated scan)", {}),
        ),
        # Many browsers reporting CSP violations on the same page at once is how
        # an injected script or a hijacked third-party resource first shows up
        # (the CSP blocks it, every visitor's browser reports it). The page is
        # pulled from extra_json with a regex, not a JSON cast: the column is
        # truncated at 4000 characters, and one malformed row must not break
        # the whole detection run. Two kinds of noise are kept out: violations
        # caused by browser extensions, and a single visitor's browser
        # repeating itself (several distinct sources are required).
        Rule(
            "csp_violation_burst", "ERROR", 60, "global",
            "SELECT page, COUNT(*), COUNT(DISTINCT src) FROM ("
            "  SELECT substring(extra_json from '\"page\": \"((?:[^\"\\\\]|\\\\.)*)\"') AS page, "
            "         COALESCE(ip, identifier) AS src FROM security_events "
            "  WHERE event_type='frontend.csp_violation' AND created_at > NOW() - INTERVAL '10 minutes' "
            "  AND COALESCE(extra_json, '') !~ '\"blocked_uri\": \"(chrome|moz|safari-web|ms-browser)-extension:') v "
            "WHERE page IS NOT NULL GROUP BY page HAVING COUNT(*) >= %s AND COUNT(DISTINCT src) >= %s",
            lambda: (csp_n, csp_sources),
            lambda r: (r[0], f"{r[1]} Content-Security-Policy violations on {r[0]} from {r[2]} different "
                       f"sources in 10 minutes (possible script injection)", {"path": r[0]}),
        ),
        # Request telemetry (utils/http_telemetry.py): one status code (or all 5xx)
        # answered far more often in the last 10 minutes than in an average 10
        # minutes of the day before, and at least DETECT_HTTP_ERROR_SPIKE_COUNT times.
        Rule(
            "http_error_spike", "WARNING", 60, "global",
            "WITH coded AS (SELECT CASE WHEN status >= 500 THEN '5xx' ELSE status::text END AS code, minute, hits "
            "  FROM att_master.http_minute_stats WHERE (status IN (401, 403, 404, 429) OR status >= 500) "
            "  AND minute >= NOW() - INTERVAL '24 hours 10 minutes'), "
            "recent AS (SELECT code, SUM(hits) AS n FROM coded WHERE minute >= NOW() - INTERVAL '10 minutes' GROUP BY code), "
            "usual AS (SELECT code, SUM(hits) / 144.0 AS per10 FROM coded "
            "  WHERE minute < NOW() - INTERVAL '10 minutes' GROUP BY code) "
            "SELECT r.code, r.n, COALESCE(u.per10, 0) FROM recent r LEFT JOIN usual u ON u.code = r.code "
            "WHERE r.n >= %s AND r.n >= %s * GREATEST(COALESCE(u.per10, 0), 1) ORDER BY r.n DESC",
            lambda: (spike_n, spike_x),
            lambda r: (f"http_{r[0]}", f"{int(r[1])} HTTP {r[0]} responses in 10 minutes "
                       f"(usually about {round(float(r[2]))})", {"reason": f"http_{r[0]}", "count": int(r[1])}),
        ),
        # utils/session_context.py: a signed-in session used from another browser
        # family (a copied session cookie; DevTools device emulation is the usual
        # harmless cause) ...
        Rule(
            "session_browser_switch", "WARNING", 60, "global",
            # Per company (EMP001 is an ID in every company), and the newest address,
            # not the alphabetically largest one.
            "SELECT CASE WHEN COALESCE(tenant, '') = '' THEN identifier ELSE tenant || ':' || identifier END, identifier, COUNT(*), "
            "(array_agg(ip ORDER BY created_at DESC, id DESC))[1], MAX(tenant) FROM security_events "
            "WHERE event_type = 'session.browser_changed' AND identifier IS NOT NULL "
            "AND created_at > NOW() - INTERVAL '10 minutes' GROUP BY tenant, identifier",
            lambda: (),
            lambda r: (r[0], f"A session of '{r[1]}'{_at(r[4])} switched to another browser ({r[2]} change(s) in "
                       f"10 minutes, latest from {r[3]}): a copied session cookie, or DevTools device emulation",
                       {"identifier": r[1], "ip": r[3]}),
        ),
        # ... or one account's session hopping across several networks.
        Rule(
            "session_network_hopping", "WARNING", 60, "global",
            "SELECT CASE WHEN COALESCE(tenant, '') = '' THEN identifier ELSE tenant || ':' || identifier END, identifier, COUNT(DISTINCT ip), MAX(tenant) "
            "FROM security_events WHERE event_type = 'session.network_changed' AND identifier IS NOT NULL "
            "AND created_at > NOW() - INTERVAL '30 minutes' GROUP BY tenant, identifier "
            "HAVING COUNT(DISTINCT ip) >= %s",
            lambda: (session_nets,),
            lambda r: (r[0], f"A session of '{r[1]}'{_at(r[3])} moved across {r[2]} networks in 30 minutes",
                       {"identifier": r[1], "count": int(r[2])}),
        ),
        # A company admin (the admin sign-in: admins, HR, managers) signing in from a
        # country the account has never signed in from: auth.new_login_ip, written by
        # utils/email_utils.notify_if_new_login_ip, which also emails the account's
        # owner. Needs the GeoIP files (utils/ip_geo.py); without them it never fires.
        Rule(
            "admin_new_country", "WARNING", 720, "global",
            "SELECT COALESCE(tenant, '') || ':' || identifier || ':' || COALESCE(substring(extra_json from '\"country\": \"([A-Z]{2})\"'), '?'), "
            "identifier, substring(extra_json from '\"country\": \"([A-Z]{2})\"'), MAX(tenant), (array_agg(ip ORDER BY created_at DESC))[1] "
            "FROM security_events WHERE event_type = 'auth.new_login_ip' AND created_at > NOW() - INTERVAL '10 minutes' "
            "AND extra_json LIKE '%%\"attempt_type\": \"admin\"%%' AND extra_json LIKE '%%\"new_country\": true%%' "
            "GROUP BY 1, 2, 3",
            lambda: (),
            lambda r: (r[0], f"Admin '{r[1]}'{_at(r[3])} signed in from {r[2] or 'another country'} ({r[4]}), "
                       f"a country this account has not signed in from before", {"identifier": r[1], "ip": r[4], "reason": r[2]}),
        ),
        # The usual steps of an account takeover: a sign-in from an address the account
        # never used, then -- from that same address and company, within the hour --
        # that same account's password, MFA or recovery email changed. The account is
        # matched on its keyed fingerprint (extra_json.account_key, utils/auth.py), as
        # some of these events store the name masked: an admin who signs in from a new
        # place and resets an employee's password is not a takeover of the admin.
        Rule(
            "account_takeover_pattern", "ERROR", 60, "global",
            "SELECT n.ip || ':' || COALESCE(n.tenant, ''), n.ip, MAX(n.tenant), MIN(n.identifier), "
            "string_agg(DISTINCT c.event_type, ', ') FROM security_events n "
            "JOIN security_events c ON c.ip = n.ip AND COALESCE(c.tenant, '') = COALESCE(n.tenant, '') "
            "AND c.created_at >= n.created_at AND c.created_at <= n.created_at + INTERVAL '60 minutes' "
            "AND substring(c.extra_json from '\"account_key\": \"([0-9a-f]{16})\"') = substring(n.extra_json from '\"account_key\": \"([0-9a-f]{16})\"') "
            "WHERE n.event_type = 'auth.new_login_ip' AND n.created_at > NOW() - INTERVAL '70 minutes' AND n.ip IS NOT NULL "
            "AND c.event_type IN ('auth.password_changed', 'auth.2fa_reset', 'auth.recovery_email_changed') "
            "AND c.created_at > NOW() - INTERVAL '10 minutes' "
            "GROUP BY n.ip, COALESCE(n.tenant, '')",
            lambda: (),
            lambda r: (r[0], f"A sign-in from a new address ({r[1]}{_at(r[2])}, account '{r[3]}') was followed by "
                       f"{r[4]} from the same address: the usual steps of an account takeover",
                       {"identifier": r[3], "ip": r[1], "reason": r[4]}),
        ),
        # The other rules see attacks being tried; these two see one that worked.
        # A password accepted after a run of wrong ones for the same account (in
        # the same company): it was probably guessed. With the emailed login code
        # on, the attacker still needs the mailbox, but the password is known and
        # every other place it is reused is open. The default (8) is two lockouts'
        # worth: someone who forgot their password stops long before that.
        Rule(
            "password_guessed", "ERROR", 120, "global",
            _ACCEPTED +
            "SELECT ok.t || ':' || ok.acct, MAX(ok.who), (array_agg(ok.ip ORDER BY ok.at DESC))[1], ok.t, "
            "COUNT(DISTINCT f.id), COUNT(DISTINCT f.ip) FROM ok JOIN security_events f "
            "ON f.event_type IN " + _PW_FAIL_IN + " AND COALESCE(f.tenant, '') = ok.t "
            "AND " + _KEY_OF.format(t="f") + " = ok.acct "
            "AND f.created_at >= ok.at - INTERVAL '2 hours' AND f.created_at < ok.at "
            "WHERE ok.acct IS NOT NULL GROUP BY ok.t, ok.acct HAVING COUNT(DISTINCT f.id) >= %s",
            lambda: (guessed_n,),
            lambda r: (r[0], f"The password of '{r[1]}'{_at(r[3])} was accepted from {r[2]} after {r[4]} wrong "
                       f"attempts from {r[5]} address(es) in the 2 hours before: treat it as guessed",
                       {"identifier": r[1], "ip": r[2], "failed_count": int(r[4])}),
        ),
        # A password accepted from an address that, in the hour before, failed
        # against many OTHER accounts: one line of a credential-stuffing list worked.
        # An office behind one shared address also sees several people mistype,
        # but they sign in too: so only an address with no password accepted in
        # that hour counts (a stuffing source has none before its first hit).
        Rule(
            "stuffing_success", "ERROR", 120, "global",
            _ACCEPTED +
            "SELECT ok.ip || ':' || ok.t || ':' || ok.acct, ok.ip, MAX(ok.who), ok.t, "
            "COUNT(DISTINCT COALESCE(f.tenant, '') || ':' || COALESCE(" + _KEY_OF.format(t="f") + ", f.identifier, '')), "
            "COUNT(DISTINCT f.id) FROM ok JOIN security_events f "
            "ON f.ip = ok.ip AND f.event_type IN " + _PW_FAIL_IN + " "
            "AND f.created_at >= ok.at - INTERVAL '60 minutes' AND f.created_at < ok.at "
            "AND NOT (COALESCE(f.tenant, '') = ok.t AND " + _KEY_OF.format(t="f") + " IS NOT DISTINCT FROM ok.acct) "
            "WHERE ok.ip IS NOT NULL AND ok.acct IS NOT NULL AND NOT EXISTS (SELECT 1 FROM security_events o "
            "  WHERE o.event_type = 'auth.password_accepted' AND o.ip = ok.ip "
            "  AND o.created_at >= ok.at - INTERVAL '60 minutes' AND o.created_at < ok.at) "
            "GROUP BY ok.ip, ok.t, ok.acct "
            "HAVING COUNT(DISTINCT COALESCE(f.tenant, '') || ':' || COALESCE(" + _KEY_OF.format(t="f") +
            ", f.identifier, '')) >= %s",
            lambda: (stuffed_accounts,),
            lambda r: (r[0], f"A password for '{r[2]}'{_at(r[3])} was accepted from {r[1]}, an address that failed "
                       f"against {r[4]} other accounts in the hour before ({r[5]} attempts): a credential-stuffing "
                       f"list found a working password", {"identifier": r[2], "ip": r[1], "failed_count": int(r[5])}),
        ),
        # Anything an analyst put on the watchlist showing up again: an address, a
        # range or an account (utils/soc_watchlist.py). Each entry says whether it
        # pages (ERROR) or only shows as an alert; WARNING is the default.
        Rule(
            "watchlist_hit", "WARNING", soc_watchlist.alert_minutes(), "global", "",
            lambda: (),
            soc_watchlist.describe,
            fetch=soc_watchlist.fetch_hits,
        ),
        # ── tenant-scoped ──
        Rule(
            "mass_export", "WARNING", 60, "tenant",
            "SELECT actor, COUNT(*) FROM audit_logs "
            "WHERE (action ILIKE '%%export%%' OR action ILIKE '%%download%%') "
            "AND created_at > NOW() - INTERVAL '10 minutes' GROUP BY actor HAVING COUNT(*) >= %s",
            lambda: (mass_n,),
            lambda r: (r[0], f"'{r[0]}' performed {r[1]} export/download actions in 10 minutes",
                       {"identifier": r[0]}),
        ),
        # Many deletes by one person in a short time (employees -- everything under the
        # ID since utils/employee_delete.py --, overtime, privacy erasures): a
        # mass_export for destruction. Each delete_employee is also a sensitive change.
        Rule(
            "mass_delete", "WARNING", 60, "tenant",
            "SELECT actor, COUNT(*), string_agg(DISTINCT action, ', ') FROM audit_logs "
            "WHERE (action LIKE 'delete%%' OR action = 'privacy.erase') "
            "AND created_at > NOW() - INTERVAL '10 minutes' GROUP BY actor HAVING COUNT(*) >= %s",
            lambda: (delete_n,),
            lambda r: (r[0], f"'{r[0]}' deleted {r[1]} records in 10 minutes ({r[2]})",
                       {"identifier": r[0], "reason": r[2]}),
        ),
        # Pay, payslip or bank data used outside the company's working hours
        # (company_settings: shift_start / shift_end in its time zone, working
        # days, holidays), with DETECT_OFF_HOURS_GRACE_MINUTES either side.
        # Night shifts (end before start) wrap past midnight. One alert per
        # actor per hour, listing what was done.
        Rule(
            "payroll_off_hours", "WARNING", 60, "tenant",
            "WITH cfg AS (SELECT CASE WHEN EXISTS (SELECT 1 FROM pg_timezone_names WHERE name = c.timezone) "
            "    THEN c.timezone ELSE 'Asia/Kolkata' END AS tz, "
            "  EXTRACT(HOUR FROM COALESCE(c.shift_start, TIME '09:00')) * 60 "
            "    + EXTRACT(MINUTE FROM COALESCE(c.shift_start, TIME '09:00')) AS s, "
            "  EXTRACT(HOUR FROM COALESCE(c.shift_end, TIME '18:00')) * 60 "
            "    + EXTRACT(MINUTE FROM COALESCE(c.shift_end, TIME '18:00')) AS e, "
            "  lower(COALESCE(NULLIF(c.working_days, ''), 'Mon,Tue,Wed,Thu,Fri')) AS days "
            "  FROM (SELECT 1) one LEFT JOIN (SELECT * FROM company_settings ORDER BY id LIMIT 1) c ON TRUE), "
            "acc AS (SELECT a.actor, a.action, "
            "  (a.created_at AT TIME ZONE current_setting('TimeZone')) AT TIME ZONE cfg.tz AS local, cfg.s, cfg.e, cfg.days "
            "  FROM audit_logs a CROSS JOIN cfg WHERE a.created_at > NOW() - INTERVAL '10 minutes' "
            "  AND a.action = ANY(%s) AND COALESCE(a.actor_type, '') <> 'system'), "
            "off AS (SELECT *, EXTRACT(HOUR FROM local) * 60 + EXTRACT(MINUTE FROM local) AS m FROM acc) "
            "SELECT actor, COUNT(*), string_agg(DISTINCT action, ', '), to_char(MIN(local), 'Dy DD Mon HH24:MI'), "
            "to_char(MAX(local), 'HH24:MI') FROM off "
            "WHERE position(lower(to_char(local, 'Dy')) IN days) = 0 "
            "OR local::date IN (SELECT date FROM holidays) "
            "OR (CASE WHEN s <= e THEN m < s - %s OR m > e + %s ELSE m < s - %s AND m > e + %s END) "
            "GROUP BY actor",
            lambda: (list(PAYROLL_ACTIONS), grace, grace, grace, grace),
            lambda r: (r[0], f"'{r[0]}' used payroll or bank data {r[1]} time(s) outside working hours "
                       f"({r[3]} to {r[4]}, company time): {r[2]}", {"identifier": r[0], "reason": r[2]}),
        ),
        # Payroll diversion: the bank account salary goes to was changed shortly
        # before a salary disbursement run that pays that employee (or while the
        # run waits for approval). Whoever holds the employee's sign-in -- a
        # phished password, a shared phone -- changes the account a few days
        # before payday. Only the employee's own portal and app change bank details
        # (audit action update_bank_details). One alert per run and employee: for
        # a run still waiting for approval whenever it is seen, otherwise while
        # the run was approved or the change made in the last day.
        Rule(
            "payroll_diversion_risk", "ERROR", 45 * 24 * 60, "tenant",
            "SELECT r.id::text || ':' || i.employee_id, i.employee_id, r.year, r.month, r.status, "
            "to_char(MAX(a.created_at), 'DD Mon HH24:MI'), COUNT(DISTINCT a.id), "
            "string_agg(DISTINCT COALESCE(NULLIF(a.ip_address, ''), 'unknown address'), ', '), "
            "bool_or(a.actor <> i.employee_id) "
            "FROM salary_disbursement_runs r JOIN salary_disbursement_items i ON i.run_id = r.id "
            "JOIN audit_logs a ON a.action = 'update_bank_details' AND a.target_id = i.employee_id "
            "AND a.created_at >= r.prepared_at - (%s * INTERVAL '1 day') "
            "AND a.created_at <= COALESCE(r.approved_at, NOW()) "
            "WHERE r.status IN ('pending_approval', 'approved', 'processing', 'completed') "
            "AND (r.status = 'pending_approval' "
            "  OR GREATEST(COALESCE(r.approved_at, r.prepared_at), a.created_at) > NOW() - INTERVAL '24 hours') "
            "GROUP BY r.id, i.employee_id, r.year, r.month, r.status",
            lambda: (bank_days,),
            lambda r: (r[0], f"Employee {r[1]}'s salary bank account was changed {r[6]} time(s) (last {r[5]}, from "
                       f"{r[7]}{'; not by the employee themselves' if r[8] else ''}) shortly before salary run "
                       f"{r[2]}-{int(r[3]):02d} ({r[4].replace('_', ' ')}) that pays them: "
                       + ("confirm the new account with the employee by phone before the run is approved"
                          if r[4] == "pending_approval" else
                          "the salary may already have gone to it; confirm with the employee by phone at once"),
                       {"identifier": r[1], "reason": f"run {r[0].split(':', 1)[0]}"}),
        ),
        Rule(
            # Cooldown longer than the 10-minute window: with 5, a row still in the
            # window on the next 5-minute run alerted a second time.
            "sensitive_admin_change", "WARNING", 15, "tenant",
            "SELECT id::text, actor, action FROM audit_logs "
            "WHERE created_at > NOW() - INTERVAL '10 minutes' "
            "AND action IN ('update_employee_role','reassign_employee_hr','admin_reset_fingerprint',"
            "'employee_password_reset','update_bank_details','save_payout_bank_config','delete_employee',"
            "'privacy.erase','unlock_payroll','update_recovery_email')",
            lambda: (),
            lambda r: (r[0], f"Sensitive change '{r[2]}' by '{r[1]}'", {"identifier": r[1], "reason": r[2]}),
        ),
        Rule(
            "impossible_travel", "ERROR", 12 * 60, "tenant",
            "SELECT a.employee_id, ROUND(d.km::numeric), a.id, b.id FROM punch_evidence a "
            "JOIN punch_evidence b ON b.employee_id = a.employee_id AND b.id > a.id "
            "AND b.created_at BETWEEN a.created_at AND a.created_at + (%s * INTERVAL '1 minute') "
            "CROSS JOIN LATERAL (SELECT 6371 * 2 * ASIN(SQRT("
            "  POWER(SIN(RADIANS(b.lat - a.lat) / 2), 2) + COS(RADIANS(a.lat)) * COS(RADIANS(b.lat)) * "
            "  POWER(SIN(RADIANS(b.lon - a.lon) / 2), 2))) AS km) d "
            "WHERE a.outcome='accepted' AND b.outcome='accepted' AND a.lat IS NOT NULL AND b.lat IS NOT NULL "
            "AND a.lon IS NOT NULL AND b.lon IS NOT NULL AND a.created_at > NOW() - INTERVAL '2 hours' "
            "AND d.km >= %s",
            lambda: (travel_min, travel_km),
            lambda r: (r[0], f"Employee {r[0]} punched {int(r[1])} km apart within {travel_min} minutes "
                       f"(evidence rows {r[2]} and {r[3]})", {"identifier": r[0]}),
        ),
        Rule(
            "shared_device", "ERROR", 24 * 60, "tenant",
            "SELECT device_id, COUNT(DISTINCT employee_id) FROM punch_evidence "
            "WHERE device_id IS NOT NULL AND outcome='accepted' AND created_at > NOW() - INTERVAL '24 hours' "
            "GROUP BY device_id HAVING COUNT(DISTINCT employee_id) >= %s",
            lambda: (device_emps,),
            lambda r: (r[0], f"One device punched for {r[1]} different employees in 24 hours "
                       f"(buddy punching)", {"identifier": r[0]}),
        ),
        Rule(
            "repeat_mock_location", "ERROR", 6 * 60, "tenant",
            "SELECT employee_id, COUNT(*) FROM punch_evidence "
            "WHERE flags LIKE '%%mock_location%%' AND created_at > NOW() - INTERVAL '24 hours' "
            "GROUP BY employee_id HAVING COUNT(*) >= %s",
            lambda: (mock_n,),
            lambda r: (r[0], f"Employee {r[0]} reported a mocked location {r[1]} times in 24 hours",
                       {"identifier": r[0]}),
        ),
        Rule(
            "repeat_liveness_failure", "ERROR", 60, "tenant",
            "SELECT employee_id, COUNT(*) FROM punch_evidence "
            "WHERE liveness IN ('failed','challenge_invalid') AND created_at > NOW() - INTERVAL '30 minutes' "
            "GROUP BY employee_id HAVING COUNT(*) >= %s",
            lambda: (live_n,),
            lambda r: (r[0], f"{r[1]} failed liveness checks for employee {r[0]} in 30 minutes "
                       f"(spoofing attempt?)", {"identifier": r[0]}),
        ),
        Rule(
            "photo_replay", "ERROR", 6 * 60, "tenant",
            "SELECT employee_id, COUNT(*) FROM punch_evidence "
            "WHERE flags LIKE '%%photo_exact_replay%%' AND created_at > NOW() - INTERVAL '24 hours' "
            "GROUP BY employee_id HAVING COUNT(*) >= 2",
            lambda: (),
            lambda r: (r[0], f"Employee {r[0]} resubmitted a previously used check-in photo {r[1]} times",
                       {"identifier": r[0]}),
        ),
    ]


RULES = _rules()


# ── engine ──────────────────────────────────────────────────────────────────
def _claim(cursor, rule_name, key, cooldown_minutes):
    """True if this caller should emit: either first time, or the cooldown
    has elapsed. One atomic statement, so concurrent workers can't both win."""
    cursor.execute(
        "INSERT INTO detection_state (rule, key, last_fired, fired) VALUES (%s,%s,NOW(),1) "
        "ON CONFLICT (rule, key) DO UPDATE SET last_fired = NOW(), fired = detection_state.fired + 1 "
        "WHERE detection_state.last_fired < NOW() - (%s * INTERVAL '1 minute') "
        "RETURNING 1",
        (rule_name, str(key)[:200], cooldown_minutes))
    return cursor.fetchone() is not None


def evaluate(cursor, rule: Rule, scope_label: Optional[str] = None, emit=None):
    """-> list of findings fired for this rule (after cooldown). `emit` is
    log_security_event-compatible; defaults to the real one."""
    if emit is None:
        from extensions import log_security_event as emit
    from utils import soc_suppressions
    fired = []
    silencers = None
    for row in rule.rows(cursor):
        key, description, fields = rule.describe(row)
        full_key = f"{scope_label}:{key}" if scope_label else str(key)
        if not _claim(cursor, rule.name, full_key, rule.cooldown_minutes):
            continue
        extra = dict(fields)
        # A rule may set the level per finding (a watchlist entry pages or not).
        level = extra.pop("level", None)
        if level not in ("WARNING", "ERROR"):
            level = rule.level
        # An analyst silenced this rule for this address, account or finding
        # (utils/soc_suppressions.py): counted there, not raised.
        if silencers is None:
            silencers = soc_suppressions.active_for(cursor, rule.name)
        held = soc_suppressions.match(silencers, full_key, extra)
        if held is not None:
            soc_suppressions.held_back(cursor, held, description)
            continue
        # The finding's own key, so an analyst can silence exactly this one.
        extra["detection_key"] = full_key[:200]
        if scope_label:
            extra["pattern"] = f"tenant={scope_label}"
        # `identifier` is the pivot the SOC dashboard shows; keep whatever the
        # rule supplied, falling back to the correlation key.
        extra.setdefault("identifier", str(key))
        emit(f"detection.{rule.name}", description, level=level, **extra)
        fired.append({"rule": rule.name, "key": full_key, "description": description, "level": level})
    return fired


class RunReport:
    """What one run of the engine did: how many rules ran and which failed
    where. Stored in att_master.detection_runs, so the console can tell a
    quiet day from an engine that stopped or a rule that breaks every run."""

    def __init__(self):
        self.started = time.monotonic()
        self.scopes = 0
        self.rules_run = 0
        self.errors = []            # [{rule, scope, error}]; rule "*" = the whole scope

    def failed(self, rule, scope, exc):
        self.errors.append({"rule": rule, "scope": scope, "error": _error_text(exc)})

    @property
    def duration_ms(self):
        return int((time.monotonic() - self.started) * 1000)


def _error_text(exc):
    """The exception class and the first line of its message (Postgres names
    the column or table it could not find), cut short: enough to fix a rule."""
    lines = str(exc).strip().splitlines()
    return (type(exc).__name__ + (": " + lines[0] if lines else ""))[:200]


def _run_scope(cursor, scope, label, emit, report):
    """Every rule of one scope. Without a report a failing rule raises (tests
    and direct calls see it); with one it is recorded and the next rule still
    runs. Before, one broken rule ended the loop, so every rule after it in
    that company stopped detecting, with only a log line to show for it."""
    out = []
    for rule in RULES:
        if rule.scope != scope:
            continue
        if report is None:
            out.extend(evaluate(cursor, rule, label, emit))
            continue
        report.rules_run += 1
        try:
            out.extend(evaluate(cursor, rule, label, emit))
        except Exception as exc:
            report.failed(rule.name, label or "platform", exc)
    return out


def run_global(cursor, emit=None, report=None):
    return _run_scope(cursor, "global", None, emit, report)


def run_tenant(cursor, tenant_label, emit=None, report=None):
    return _run_scope(cursor, "tenant", tenant_label, emit, report)


def rule_timeout_ms():
    try:
        return max(1000, int(float(os.environ.get("DETECT_RULE_TIMEOUT_SECONDS", "30")) * 1000))
    except ValueError:
        return 30000


@contextmanager
def _time_limited(cursor):
    """Each rule's query gets at most DETECT_RULE_TIMEOUT_SECONDS. The job runs
    with max_instances=1, so one slow query (a self-join over a busy day of
    security_events) used to hold back every later run; now it is cancelled
    and recorded as that rule's failure. Reset before the connection goes
    back to the pool."""
    cursor.execute("SET statement_timeout = %s", (rule_timeout_ms(),))
    try:
        yield
    finally:
        try:
            cursor.execute("RESET statement_timeout")
        except Exception as exc:
            from extensions import app_log
            app_log.warning("detections: could not reset statement_timeout: %s", type(exc).__name__)


def run_detections(emit=None):
    """Entry point for the scheduler. Never raises: a broken rule or schema
    must not be able to take the scheduler thread down, and one tenant's
    failure must not hide detections in the others. Every run is recorded
    (_record_run), failures included."""
    from extensions import app_log
    from database import get_db_connection, get_master_db, get_tenant_db
    findings = []
    report = RunReport()

    def _guard(label, fn):
        try:
            return fn()
        except Exception as exc:
            app_log.warning("detection run failed for %s", label, exc_info=True)
            report.failed("*", label, exc)
            return []

    def _public():
        db = get_db_connection()
        cur = db.cursor()
        try:
            with _time_limited(cur):
                return run_global(cur, emit, report) + run_tenant(cur, "public", emit, report)
        finally:
            cur.close()
            db.close()

    report.scopes += 1
    findings.extend(_guard("public", _public))

    def _siem():
        """The SIEM collectors' events (att_master.siem_events) get the same
        engine: correlation over the rest of the estate (utils/
        siem_correlations.py). Its findings emit and open cases exactly like
        the platform's own."""
        from utils.siem_correlations import run_siem_rules
        db = get_db_connection()
        cur = db.cursor()
        try:
            with _time_limited(cur):
                return run_siem_rules(cur, emit, report)
        finally:
            cur.close()
            db.close()

    findings.extend(_guard("siem", _siem))

    def _schemas():
        mdb = get_master_db()
        mcur = mdb.cursor()
        try:
            mcur.execute("SELECT db_name FROM tenants WHERE COALESCE(status,'active') <> 'deleted'")
            return [r[0] for r in mcur.fetchall()]
        finally:
            mcur.close()
            mdb.close()

    for schema in _guard("company list", _schemas):
        def _one(schema=schema):
            tdb = get_tenant_db(schema)
            tcur = tdb.cursor()
            try:
                with _time_limited(tcur):
                    return run_tenant(tcur, schema, emit, report)
            finally:
                tcur.close()
                tdb.close()
        report.scopes += 1
        findings.extend(_guard(schema, _one))
    # An ERROR-level detection pages on-call; it also opens a case, so it is worked
    # and closed rather than just seen (utils/soc_actions.cases_for_detections).
    if findings:
        from utils import soc_actions
        _guard("cases for detections", lambda: soc_actions.cases_for_detections(findings))
    try:
        _record_run(report, findings, emit)
    except Exception:
        app_log.warning("detections: could not record the run", exc_info=True)
    return findings


RUN_HISTORY_DAYS = 14
FAILURE_ALERT_COOLDOWN_MINUTES = 6 * 60


def _failure_summary(errors):
    """'payroll_off_hours in 3 companies; whole run for acme' for the alert."""
    where = {}
    for e in errors:
        where.setdefault(e["rule"], []).append(e["scope"])
    parts = []
    for rule in sorted(where):
        scopes = sorted(set(where[rule]))
        place = scopes[0] if len(scopes) == 1 else f"{len(scopes)} places"
        parts.append(f"{'everything' if rule == '*' else rule} in {place}")
    return "; ".join(parts)


def _record_run(report, findings, emit=None):
    """Store the run in att_master.detection_runs (kept RUN_HISTORY_DAYS) and,
    when anything failed, raise one ERROR alert per set of failing rules every
    FAILURE_ALERT_COOLDOWN_MINUTES. A rule that cannot run is a blind spot,
    and until now nothing said so: the console showed the same calm as a day
    with no attacks."""
    import json
    from database import get_db_connection, get_master_db
    db = get_master_db()
    cur = db.cursor()
    try:
        cur.execute(
            "INSERT INTO detection_runs (duration_ms, scopes, rules_run, rules_failed, findings, errors) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (report.duration_ms, report.scopes, report.rules_run, len(report.errors), len(findings),
             json.dumps(report.errors[:200]) if report.errors else None))
        cur.execute("DELETE FROM detection_runs WHERE ran_at < NOW() - (%s * INTERVAL '1 day')", (RUN_HISTORY_DAYS,))
    finally:
        cur.close()
        db.close()
    if not report.errors:
        return
    failing = sorted({e["rule"] for e in report.errors})
    pdb = get_db_connection()
    pcur = pdb.cursor()
    try:
        alert = _claim(pcur, "_engine", ",".join(failing), FAILURE_ALERT_COOLDOWN_MINUTES)
    finally:
        pcur.close()
        pdb.close()
    if not alert:
        return
    if emit is None:
        from extensions import log_security_event as emit
    emit("soc.detection_rule_failed",
         f"Detection engine: {_failure_summary(report.errors)} failed to run. Those patterns are not being "
         f"watched until it is fixed; SOC console, Detections, shows the error.",
         level="ERROR", reason=",".join(failing)[:200])
