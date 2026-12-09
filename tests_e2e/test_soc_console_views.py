"""Every SOC console view in a real browser, at desktop and phone width.

tests/ checks the console's API and the frontend's code statically; nothing there
renders a view. This opens each one with realistic data and fails on anything a
person would hit: a JavaScript error, a console error, a failed /socperson/api
call, a page wider than the phone screen, or a view that never finishes loading.

SOC_AUDIT_SHOTS=<dir> also saves a screenshot of every view (for a human review).
Sign-in here is the emailed code, then setting the account's first password; the
password step has its own browser test (test_soc_password.py).
"""
import json
import os
import re
import threading
import urllib.parse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from playwright.sync_api import expect

from utils import ip_geo, soc_auth, soc_queries

EMAIL = "e2e-soc-admin@example.invalid"
LOCKED = "e2e_locked"           # a company admin the sign-in lockout is holding
GEOIP_FIXTURES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests", "fixtures", "geoip")
SHOTS = os.environ.get("SOC_AUDIT_SHOTS", "")

# (name, hash route) -- every registered view, plus the drill-downs people use most.
ROUTES = [
    ("overview", "#/overview"),
    ("alerts", "#/alerts"),
    ("events", "#/events"),
    ("events-filtered", "#/events?ip=185.220.101.1"),
    ("traffic", "#/traffic"),
    ("health", "#/health"),
    ("firewall", "#/firewall"),
    ("firewall-filtered", "#/firewall?hours=168&layer=proxy"),
    ("firewall-address", "#/firewall?ip=185.220.101.1"),
    ("brief-kpi", "#/explain?kind=kpi&value=failed_logins"),
    ("brief-family", "#/explain?kind=family&value=waf"),
    ("lookup-empty", "#/entity"),
    ("lookup-ip", "#/entity?ip=185.220.101.1"),
    ("lookup-account", "#/entity?identifier=asha%40acme.example"),
    ("analysis", "#/analysis"),
    ("cases", "#/cases"),
    ("cases-certin", "#/cases?status=certin"),
    ("response", "#/response"),
    ("response-signed-in", "#/response?tab=signedin"),
    ("response-locked", "#/response?tab=locked"),
    ("banreview", "#/banreview"),
    ("watchlist", "#/watchlist"),
    ("responsetimes", "#/responsetimes"),
    ("responsetimes-90", "#/responsetimes?days=90"),
    ("tenants", "#/tenants"),
    ("fraud", "#/fraud"),
    ("detections", "#/detections"),
    ("integrity", "#/integrity"),
    ("posture", "#/posture"),
    ("admin-users", "#/admin"),
    ("admin-audit", "#/admin?tab=audit"),
]
VIEWPORTS = {"desktop": {"width": 1366, "height": 900}, "phone": {"width": 390, "height": 844}}
WATCHED = ("185.220.101.1", "asha@acme.example", "185.220.101.0/24", "45.33.32.156")
SILENCED = ("185.220.101.1", "e2e-co:hr_bob")

SEED_TRAFFIC = [
    # (route pattern, method, status, hits, total ms, slowest ms, minutes ago)
    ("/login", "POST", 200, 40, 3200, 180, 30),
    ("/login", "POST", 401, 8, 400, 60, 29),
    ("/employees", "GET", 200, 25, 2500, 240, 20),
    ("/view_payslip/<emp_id>/<int:year>/<int:month>", "GET", 200, 5, 900, 310, 15),
    ("/api/attendance", "GET", 500, 2, 2600, 1900, 10),
]

SEED_EVENTS = [
    # (event_type, level, ip, identifier, path, tenant, minutes_ago, message)
    ("auth.failure", "WARNING", "45.33.32.156", "asha@acme.example", "/login", "e2e-co", 50, "Invalid password"),
    ("auth.failure", "WARNING", "45.33.32.156", "ravi@acme.example", "/login", "e2e-co", 48, "Invalid password"),
    ("auth.failure", "WARNING", "45.33.32.156", "meena@acme.example", "/login", "e2e-co", 47, "Invalid password"),
    ("auth.lockout", "WARNING", "45.33.32.156", "meena@acme.example", "/login", "e2e-co", 46, "Account locked"),
    ("detection.credential_stuffing", "ERROR", "45.33.32.156", "45.33.32.156", "/login", None, 45,
     "45.33.32.156 failed against 3 accounts in 10 minutes"),
    ("waf.sqli_blocked", "ERROR", "185.220.101.1", None, "/employees", "e2e-co", 30, "SQL injection blocked"),
    ("waf.xss_blocked", "ERROR", "185.220.101.1", None, "/search", "e2e-co", 29, "Cross-site scripting blocked"),
    ("secops.honeypot_triggered", "CRITICAL", "203.0.113.50", None, "/.env", None, 20, "Honeypot path requested"),
    ("access.denied", "WARNING", "198.51.100.23", "hr_bob", "/payroll", "e2e-co", 15, "Role cannot open payroll"),
    ("auth.admin_login_success", "INFO", "198.51.100.23", "hr_bob", "/login", "e2e-co", 14, "Admin signed in"),
    # a very long value, as attackers send: must wrap, never widen the page
    ("waf.path_traversal_blocked", "ERROR", "185.220.101.1", None,
     "/download?file=" + "..%2F" * 40 + "etc%2Fpasswd", "e2e-co", 10, "Path traversal blocked"),
]


SEED_FIREWALL = [
    # (layer, action, ip, port, protocol, method, path, rule, detail, country, hits, minutes ago) -- docs/FIREWALL.md
    ("edge", "block", "185.220.101.1", 443, "tcp", "GET", "/e2e-co/employees?id=1' OR 1=1--",
     "AWSManagedRulesSQLiRuleSet:SQLi_QUERYARGUMENTS", None, "DE", 6, 40),
    ("edge", "allow", None, None, None, None, None, "AllowedRequests", None, None, 1250, 35),
    ("network", "block", "45.33.32.156", 5432, "tcp", None, None, "vpc-reject", None, None, 3, 33),
    ("host", "block", "45.33.32.156", 3389, "tcp", None, None, "FW-DROP", None, None, 12, 30),
    # a very long attacker path: must wrap, never widen the page
    ("proxy", "block", "185.220.101.1", 443, "tcp", "GET", "/download?file=" + "..%2F" * 40 + "etc%2Fpasswd",
     "949110", "CRS rules 930100,930110,932160", None, 4, 25),
    ("fail2ban", "ban", "185.220.101.1", None, None, None, None, "hrzest-modsec", None, None, 1, 24),
    ("app", "block", "45.33.32.156", None, "tcp", "POST", "/e2e-co/api/login", "ip_ban", "Credential stuffing",
     None, 9, 20),
]
FIREWALL_STATUS = {"version": "1.0.0", "mode": "edge", "dropped_events": 0,
                   "layers": {"host": {"ok": True}, "proxy": {"ok": True}, "fail2ban": {"ok": True},
                              "edge": {"ok": False, "error": "AccessDeniedException"}},
                   "blocklist": {"entries": 2, "skipped": 0, "synced_at": "2026-11-21T10:00:00"}}


@pytest.fixture
def soc(monkeypatch, db_conn, base_url):
    codes = []
    monkeypatch.setenv("SOC_LOGIN_EMAILS", EMAIL)
    monkeypatch.delenv("SOC_ALLOWED_CIDRS", raising=False)
    monkeypatch.setattr(soc_auth, "deliver_login_code", lambda email, code: codes.append(code) or True)
    # IP locations from the test GeoIP files (made by tests/fixtures/geoip/make_fixtures.py),
    # so every view below is also checked with a location beside each address.
    monkeypatch.setenv("GEOIP_DIR", GEOIP_FIXTURES)
    monkeypatch.delenv("GEOIP_CITY_DB", raising=False)
    monkeypatch.delenv("GEOIP_ASN_DB", raising=False)
    ip_geo.reset()
    cur = db_conn.cursor()

    def clean():
        cur.execute("DELETE FROM att_master.soc_passkeys WHERE user_id IN "
                    "(SELECT id FROM att_master.soc_users WHERE email=%s)", (EMAIL,))
        cur.execute("DELETE FROM att_master.soc_users WHERE email=%s", (EMAIL,))
        cur.execute("DELETE FROM att_master.tenants WHERE subdomain='e2e-co'")
        cur.execute("DELETE FROM att_master.soc_cases WHERE created_by='e2e'")
        cur.execute("DELETE FROM att_master.soc_alert_states WHERE actor=%s", (EMAIL,))
        cur.execute("DELETE FROM att_master.soc_ban_reviews WHERE ip IN ('185.220.101.1', '45.33.32.156')")
        cur.execute("DELETE FROM public.banned_ips WHERE ip='45.33.32.156'")
        cur.execute("DELETE FROM att_master.http_minute_stats WHERE tenant='e2e-co'")
        cur.execute("DELETE FROM att_master.http_telemetry_flushes WHERE host='e2e-seed'")
        cur.execute("DELETE FROM att_master.health_snapshots WHERE host='e2e-seed'")
        cur.execute("DELETE FROM att_master.firewall_events WHERE source='e2e-host'")
        cur.execute("DELETE FROM att_master.firewall_sources WHERE source IN ('e2e-host', 'e2e-quiet-host')")
        cur.execute("DELETE FROM public.login_attempts WHERE identifier=%s", (LOCKED,))
        cur.execute("DELETE FROM public.known_login_ips WHERE identifier=%s", (LOCKED,))
        cur.execute("DELETE FROM public.admin_users WHERE username=%s", (LOCKED,))
        cur.execute("DELETE FROM att_master.soc_watchlist WHERE value = ANY(%s)", (list(WATCHED),))
        cur.execute("DELETE FROM att_master.soc_suppressions WHERE value = ANY(%s)", (list(SILENCED),))
    clean()
    # A company admin locked by wrong passwords (Response -> Locked accounts).
    # locked_until is on the app's clock, as utils/auth.py writes it.
    cur.execute("INSERT INTO public.admin_users (username, password, email) VALUES (%s, '!e2e', 'locked@e2e.invalid')", (LOCKED,))
    cur.execute("INSERT INTO public.login_attempts (identifier, attempt_type, failed_count, last_attempt, locked_until) "
                "VALUES (%s, 'admin', 4, NOW(), %s)", (LOCKED, datetime.now() + timedelta(minutes=12)))
    cur.execute("INSERT INTO att_master.tenants (company_name, subdomain, db_name, status) "
                "VALUES ('E2E Co', 'e2e-co', %s, 'active')", (os.environ["DB_NAME"],))
    for et, level, ip, ident, path, tenant, ago, msg in SEED_EVENTS:
        cur.execute("INSERT INTO public.security_events (event_type, level, message, identifier, ip, path, method, "
                    "tenant, created_at) VALUES (%s,%s,%s,%s,%s,%s,'GET',%s, NOW() - (%s * INTERVAL '1 minute'))",
                    (et, level, msg, ident, ip, path, tenant, ago))
    for ep, method, status, hits, total_ms, max_ms, ago in SEED_TRAFFIC:
        buckets = [0] * 10
        buckets[5 if max_ms <= 250 else 6 if max_ms <= 500 else 8] = hits
        cur.execute("INSERT INTO att_master.http_minute_stats (minute, endpoint, method, status, tenant, hits, total_ms, "
                    "max_ms, buckets) VALUES (date_trunc('minute', NOW() - (%s * INTERVAL '1 minute')), %s, %s, %s, "
                    "'e2e-co', %s, %s, %s, %s)", (ago, ep, method, status, hits, total_ms, max_ms, buckets))
    cur.execute("INSERT INTO att_master.http_telemetry_flushes (host, pid, flushed_at) VALUES ('e2e-seed', 1, NOW())")
    for ago in range(30, -1, -1):          # half an hour of one-a-minute readings
        host = {"cpu_percent": 20 + ago % 7 * 5, "cpu_count": 4, "load1": 0.8, "load5": 0.6, "load15": 0.5,
                "mem_total": 8 << 30, "mem_available": 3 << 30, "mem_used_percent": 62.5, "uptime_seconds": 864000,
                "disks": [{"path": "/", "total": 100 << 30, "used": 61 << 30, "free": 39 << 30, "used_percent": 61.0},
                          {"path": "/home/ubuntu/apps/HRZEST/private_uploads/a/very/long/path/to/show/wrapping",
                           "total": 500 << 30, "used": 100 << 30, "free": 400 << 30, "used_percent": 20.0}]}
        pg = {"latency_ms": 1.2 + ago % 3, "max_connections": 100, "connections": 12 + ago % 4, "active": 2,
              "idle_in_transaction": 0, "longest_query_seconds": 0.4, "longest_transaction_seconds": 1.5,
              "waiting_locks": 0, "db_size_bytes": 750 << 20, "in_recovery": False, "server_uptime_seconds": 1209600,
              "sees_all_sessions": True, "xact_commit": 100000 + (30 - ago) * 420, "xact_rollback": 50 + (30 - ago),
              "deadlocks": 0, "blks_hit": 990000, "blks_read": 10000, "temp_bytes": 0}
        app = {"pid": 4242, "threads": 9, "python": "3.14.0", "rss_bytes": 210 << 20, "worker_uptime_seconds": 3600,
               "server": "gunicorn", "service_uptime_seconds": 86400}
        for source, metrics in (("host", host), ("postgres", pg), ("app", app)):
            cur.execute("INSERT INTO att_master.health_snapshots (taken_at, host, source, ok, metrics) VALUES "
                        "(NOW() - (%s * INTERVAL '1 minute'), 'e2e-seed', %s, TRUE, %s)", (ago, source, json.dumps(metrics)))
    for layer, action, ip, port, proto, method, path, rule, detail, country, hits, ago in SEED_FIREWALL:
        cur.execute("INSERT INTO att_master.firewall_events (occurred_at, layer, action, src_ip, dst_port, protocol, "
                    "method, path, rule, detail, country, hits, source) VALUES (NOW() - (%s * INTERVAL '1 minute'), "
                    "%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'e2e-host')",
                    (ago, layer, action, ip, port, proto, method, path, rule, detail, country, hits))
    cur.execute("INSERT INTO att_master.firewall_sources (source, last_seen, last_ip, events_total, status_json) VALUES "
                "('e2e-host', NOW(), '127.0.0.1', 1290, %s), "
                "('e2e-quiet-host', NOW() - INTERVAL '2 hours', '127.0.0.1', 10, NULL)", (json.dumps(FIREWALL_STATUS),))
    cur.execute("INSERT INTO att_master.soc_cases (title, severity, status, created_by, summary) "
                "VALUES ('Credential stuffing against Acme', 'high', 'investigating', 'e2e', 'Three accounts tried')")
    # Reportable to CERT-In (Annexure I xi, Data Breach), noticed 2 hours ago, personal data involved.
    cur.execute("INSERT INTO att_master.soc_cases (title, severity, status, created_by, summary, certin_type, "
                "certin_noticed_at, personal_data) VALUES ('Payslips exported by a former employee', 'critical', "
                "'investigating', 'e2e', 'Bulk payslip download after the account was meant to be closed', 11, "
                "NOW() - INTERVAL '2 hours', TRUE)")
    cur.execute("INSERT INTO att_master.soc_ban_reviews (ip, source, reason, hits) VALUES "
                "('185.220.101.1', 'waf', 'Repeated SQL injection payloads', 3)")
    cur.execute("INSERT INTO att_master.soc_watchlist (kind, value, reason, level, created_by, expires_at, removed_by, "
                "removed_at) VALUES "
                "('ip', '185.220.101.1', 'Came back after the SQL injection case; ban it on sight', 'ERROR', 'e2e', "
                " NOW() + INTERVAL '7 days', NULL, NULL), "
                "('account', 'asha@acme.example', 'Password reset after the takeover', 'WARNING', 'e2e', "
                " NOW() + INTERVAL '30 days', NULL, NULL), "
                "('cidr', '185.220.101.0/24', 'Tor exit range during the incident', 'WARNING', 'e2e', "
                " NOW() + INTERVAL '1 day', 'e2e', NOW() - INTERVAL '2 hours')")
    cur.execute("INSERT INTO att_master.soc_suppressions (rule, kind, value, label, reason, created_by, expires_at, "
                "held_back, last_held_at, last_detail) VALUES ('credential_stuffing', 'ip', '185.220.101.1', "
                "'185.220.101.1', 'Partner pen test this week, authorised by the CTO', 'e2e', NOW() + INTERVAL '5 days', "
                "4, NOW() - INTERVAL '10 minutes', 'One source failed authentication against 6 different accounts')")
    cur.execute("INSERT INTO public.banned_ips (ip, reason, banned_by, expires_at) VALUES "
                "('45.33.32.156', 'Credential stuffing', 'e2e', NOW() + INTERVAL '1 day')")
    # The live server runs in this process. Counts the previous test cached (for up
    # to 10 s, e.g. "0 overdue" before anything was seeded on a fresh CI database)
    # must not hide what was just seeded.
    soc_queries.clear_cache()
    yield {"codes": codes, "url": base_url.replace("127.0.0.1", "localhost")}
    clean()
    cur.close()
    ip_geo.reset()


def _sign_in(page, soc):
    page.goto(soc["url"] + "/socperson/login")
    page.fill('input[name="email"]', EMAIL)
    page.click("button:has-text('Send sign-in code')")
    page.fill('input[name="code"]', soc["codes"][-1])
    page.click("button:has-text('Continue')")
    page.fill('input[name="password"]', "e2e long passphrase 4 soc")     # each test starts with a new account
    page.fill('input[name="confirm"]', "e2e long passphrase 4 soc")
    page.click("button:has-text('Set password and sign in')")
    expect(page).to_have_url(soc["url"] + "/socperson")


def _watch(page, where):
    """Collect what a person would hit, labelled with the view it happened on."""
    problems = []

    def add(msg):
        problems.append(f"[{where['view']}] {msg}")
    page.on("pageerror", lambda exc: add(f"page error: {exc}"))
    page.on("console", lambda m: m.type == "error" and add(f"console error: {m.text}"))
    page.on("response", lambda r: "/socperson/" in r.url and r.status >= 400
            and add(f"HTTP {r.status} {r.request.method} {r.url.split('/socperson', 1)[1]}"))
    return problems, add


@pytest.mark.parametrize("viewport", list(VIEWPORTS))
def test_every_view_renders_cleanly(browser, soc, viewport):
    ctx = browser.new_context(viewport=VIEWPORTS[viewport])
    page = ctx.new_page()
    try:
        where = {"view": "sign-in"}
        problems, add = _watch(page, where)
        _sign_in(page, soc)
        for name, route in ROUTES:
            where["view"] = name
            page.goto(soc["url"] + "/socperson" + route)
            page.wait_for_load_state("networkidle")
            # Each view replaces the "loading" state with its content; wait for that.
            expect(page.locator("#view")).not_to_be_empty(timeout=10_000)
            page.wait_for_timeout(250)
            wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            if wide > 1:
                add(f"page is {wide}px wider than the screen")
            if SHOTS:
                os.makedirs(SHOTS, exist_ok=True)
                page.screenshot(path=os.path.join(SHOTS, f"{viewport}-{name}.png"), full_page=True)
        # The event drawer: open the first event from the list.
        where["view"] = "event-drawer"
        page.goto(soc["url"] + "/socperson#/events")
        page.wait_for_load_state("networkidle")
        page.locator("#view tbody tr").first.locator("td").first.click()     # the row, not its IP link
        expect(page.locator("#drawer")).to_be_visible()
        expect(page.locator("#drawer")).to_contain_text("Event type")         # its details, not the placeholder
        if SHOTS:
            page.screenshot(path=os.path.join(SHOTS, f"{viewport}-event-drawer.png"), full_page=True)
        # A firewall decision: the last table on the Firewall view is "Recent decisions".
        where["view"] = "firewall-drawer"
        page.goto(soc["url"] + "/socperson#/firewall?layer=proxy")
        page.wait_for_load_state("networkidle")
        page.locator("#view table").last.locator("tbody tr").first.locator("td").first.click()
        expect(page.locator("#drawer")).to_be_visible()
        expect(page.locator("#drawer")).to_contain_text("949110")
        if page.evaluate("document.documentElement.scrollWidth - window.innerWidth") > 1:
            add("firewall decision drawer widens the page")
        if SHOTS:
            page.screenshot(path=os.path.join(SHOTS, f"{viewport}-firewall-drawer.png"), full_page=True)
        assert problems == [], "\n".join(problems)
    finally:
        ctx.close()


@pytest.mark.parametrize("leave", ["escape", "navigate"])
def test_details_that_arrive_after_you_left_do_not_reopen_the_drawer(browser, soc, leave):
    """The event drawer opens with a placeholder and fills in when its request
    returns. Closing it (Esc) or going to another view first must win: the late
    reply used to reopen the drawer over whatever was on screen."""
    ctx = browser.new_context(viewport=VIEWPORTS["desktop"])
    page = ctx.new_page()
    try:
        _sign_in(page, soc)
        page.goto(soc["url"] + "/socperson#/events")
        page.wait_for_load_state("networkidle")
        held = []
        page.route(re.compile(r"/socperson/api/events/\d+$"), lambda route: held.append(route))   # hold the detail request
        page.locator("#view tbody tr").first.locator("td").first.click()
        expect(page.locator("#drawer")).to_be_visible()
        for _ in range(100):                           # the handler runs while Playwright waits
            if held:
                break
            page.wait_for_timeout(50)
        assert len(held) == 1, "the event detail request never went out"
        if leave == "escape":
            page.keyboard.press("Escape")
        else:
            page.goto(soc["url"] + "/socperson#/traffic")
        expect(page.locator("#drawer")).to_be_hidden()
        with page.expect_response(re.compile(r"/socperson/api/events/\d+$")):
            held.pop().continue_()
        page.wait_for_timeout(300)                     # let the reply's handler run
        expect(page.locator("#drawer")).to_be_hidden()
        expect(page.locator("#scrim")).to_be_hidden()
    finally:
        ctx.close()


def test_a_view_that_finishes_loading_after_you_left_does_not_paint_over_the_next(browser, soc):
    """Sign-in lands on Overview, which waits on /api/overview. Moving to Events
    before that reply arrives must keep Events on screen: the late Overview render
    used to wipe #view and draw itself over the Events list (CI then clicked
    Overview's top-IP link instead of an event row and landed on the IP profile)."""
    ctx = browser.new_context(viewport=VIEWPORTS["desktop"])
    page = ctx.new_page()
    try:
        problems, _ = _watch(page, {"view": "overview -> events"})
        held = []

        def hold_first(route):                         # hold the landing request, pass any later one
            if held:
                route.continue_()
            else:
                held.append(route)
        page.route(re.compile(r"/socperson/api/overview\b"), hold_first)
        _sign_in(page, soc)
        for _ in range(100):                           # Overview's request goes out on landing
            if held:
                break
            page.wait_for_timeout(50)
        assert held, "the Overview request never went out"
        page.goto(soc["url"] + "/socperson#/events")
        expect(page.locator("#view")).to_contain_text("Export CSV", timeout=10_000)
        with page.expect_response(re.compile(r"/socperson/api/overview\b")):
            held[0].continue_()
        page.wait_for_timeout(500)                     # let Overview's late render run
        expect(page.locator("#title")).to_have_text("Events")
        expect(page.locator("#view")).to_contain_text("Export CSV")
        expect(page.locator("#view")).not_to_contain_text("Right now")
        page.locator("#view tbody tr").first.locator("td").first.click()
        expect(page.locator("#drawer")).to_be_visible()
        expect(page.locator("#drawer")).to_contain_text("Event type")
        assert problems == [], "\n".join(problems)
    finally:
        ctx.close()


def test_long_attacker_values_wrap_instead_of_widening_the_page(browser, soc):
    ctx = browser.new_context(viewport=VIEWPORTS["phone"])
    page = ctx.new_page()
    try:
        _sign_in(page, soc)
        page.goto(soc["url"] + "/socperson#/events?ip=185.220.101.1")
        page.wait_for_load_state("networkidle")
        expect(page.locator("#view")).to_contain_text(re.compile("Path traversal|traversal", re.I))
        assert page.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 1
    finally:
        ctx.close()


def test_every_address_shows_where_it_is(browser, soc):
    """Each IP on screen gets its place from the server's GeoIP files, asked for in
    batches and only once per session; the Lookup page has the full record."""
    ctx = browser.new_context(viewport=VIEWPORTS["desktop"])
    page = ctx.new_page()
    try:
        problems, _ = _watch(page, {"view": "ip locations"})
        geo_calls = []
        page.on("request", lambda r: "/socperson/api/geo" in r.url and geo_calls.append(r.url))
        _sign_in(page, soc)                          # lands on the Overview: its addresses are looked up
        page.wait_for_load_state("networkidle")
        page.goto(soc["url"] + "/socperson#/events")
        rows = page.locator("#view tbody tr")
        expect(rows.first).to_be_visible(timeout=10_000)
        # 45.33.32.156 is in Fremont in the test files; 185.220.101.1 isn't in them;
        # 203.0.113.50 is a documentation address.
        for ip, place in (("45.33.32.156", "Fremont, US"), ("185.220.101.1", "location unknown"),
                          ("203.0.113.50", "reserved range")):
            cell = page.locator("#view td .ip", has=page.locator(f"a:text-is('{ip}')")).first
            expect(cell.locator(".geo")).to_have_text(place, timeout=10_000)
        expect(page.locator("#view td .ip .geo", has_text="Fremont, US").first).to_have_attribute(
            "title", re.compile(r"Fremont, California, United States\nNetwork: AS64503 Example Cloud Hosting"))
        page.wait_for_load_state("networkidle")
        # The Overview asked for its addresses in one go; the Events list, showing the
        # same ones, asked again for none of them.
        asked = [ip for url in geo_calls
                 for ip in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["ips"][0].split(",")]
        assert "45.33.32.156" in asked and len(asked) == len(set(asked)), geo_calls
        assert len(geo_calls) <= 2, geo_calls

        page.goto(soc["url"] + "/socperson#/entity?ip=45.33.32.156")
        card = page.locator("#view section.card", has=page.locator("h3:text-is('Location')"))
        expect(card).to_contain_text("Fremont, California, United States", timeout=10_000)
        expect(card).to_contain_text("AS64503 Example Cloud Hosting")
        expect(card).to_contain_text("45.33.32.0/20")
        expect(card).to_contain_text("DBIP-City-Lite (built ")
        expect(card.locator("a", has_text="IP geolocation by DB-IP")).to_have_attribute("href", "https://db-ip.com")
        assert problems == [], "\n".join(problems)
    finally:
        ctx.close()


def test_without_geoip_files_the_console_shows_no_locations(browser, soc, monkeypatch):
    monkeypatch.setenv("GEOIP_DIR", os.path.join(GEOIP_FIXTURES, "not-installed"))
    ip_geo.reset()
    ctx = browser.new_context(viewport=VIEWPORTS["desktop"])
    page = ctx.new_page()
    try:
        problems, _ = _watch(page, {"view": "no geoip"})
        _sign_in(page, soc)
        page.goto(soc["url"] + "/socperson#/events")
        expect(page.locator("#view tbody tr").first).to_be_visible(timeout=10_000)
        page.wait_for_load_state("networkidle")
        expect(page.locator("#view .geo:visible")).to_have_count(0)
        page.goto(soc["url"] + "/socperson#/entity?ip=45.33.32.156")
        expect(page.locator("#view")).to_contain_text("No GeoIP database is installed on the server", timeout=10_000)
        assert problems == [], "\n".join(problems)
    finally:
        ctx.close()


def test_new_events_arrive_live(browser, soc, db_conn):
    """The live feed (/socperson/api/stream): an event recorded while the Events
    list is open is announced within seconds, without reloading the page."""
    ctx = browser.new_context(viewport=VIEWPORTS["desktop"])
    page = ctx.new_page()
    try:
        problems, _ = _watch(page, {"view": "live feed"})
        _sign_in(page, soc)
        expect(page.locator("#view")).to_contain_text("Right now", timeout=10_000)
        expect(page.locator("#liveText")).to_contain_text("Live", timeout=10_000)
        page.goto(soc["url"] + "/socperson#/events")
        expect(page.locator("#view tbody tr").first).to_be_visible(timeout=10_000)
        page.wait_for_timeout(500)
        cur = db_conn.cursor()
        cur.execute("INSERT INTO public.security_events (event_type, level, message, identifier, ip, path, method, tenant) "
                    "VALUES ('auth.failure', 'WARNING', 'Invalid password', 'live@acme.example', '45.33.32.156', '/login', "
                    "'POST', 'e2e-co')")
        cur.close()
        # the stream reconnects every 5 s; well under the 30 s fallback poll
        expect(page.locator("#view")).to_contain_text("1 new event since this list loaded", timeout=12_000)
        assert problems == [], "\n".join(problems)
    finally:
        ctx.close()


# A stand-in for Loki's query_range API, answering the way Loki 3.4 does (checked
# against a real one): log lines as "streams", and a malformed query as HTTP 400
# with Loki's reason in plain text.
LOKI_LINE_AT = datetime(2026, 11, 23, 10, 0, 0, tzinfo=timezone.utc)
HOSTILE_LINE = '{"level": "WARNING", "security_event": "waf_block", "path": "/x?q=<img src=x onerror=window.__pwned=1>"}'


@pytest.fixture
def stand_in_loki(monkeypatch):
    queries = []

    class Loki(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            query = urllib.parse.parse_qs(url.query).get("query", [""])[0]
            queries.append(query)
            if query.count("{") != query.count("}"):
                body, status, kind = b"parse error at line 1, col 12: syntax error: unexpected $end, expecting } or ,", 400, "text/plain"
            else:
                ts = str(int(LOKI_LINE_AT.timestamp()) * 10**9)
                body = json.dumps({"status": "success", "data": {"resultType": "streams", "result": [
                    {"stream": {"app": "hrms", "env": "production", "level": "WARNING", "security_event": "waf_block"},
                     "values": [[ts, HOSTILE_LINE]]}]}}).encode()
                status, kind = 200, "application/json"
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Loki)
    threading.Thread(target=server.serve_forever, daemon=True, name="e2e-stand-in-loki").start()
    monkeypatch.setenv("LOKI_URL", f"http://127.0.0.1:{server.server_address[1]}")
    yield queries
    server.shutdown()


def test_log_search_with_loki_connected(browser, soc, stand_in_loki):
    """The Logs view with a Loki behind it: the default search matches what the log
    pipelines label (app="hrms"), lines are dated in the viewer's time zone and shown
    as text, and a query Loki rejects shows Loki's own reason."""
    ctx = browser.new_context(viewport=VIEWPORTS["desktop"], timezone_id="Asia/Kolkata")
    page = ctx.new_page()
    try:
        problems, _ = _watch(page, {"view": "logs"})
        _sign_in(page, soc)
        expect(page.locator("#nav a[data-view='logs']")).to_have_count(1)
        page.goto(soc["url"] + "/socperson#/logs")
        box = page.get_by_label("LogQL query")
        expect(box).to_have_value('{app="hrms"} |= "security_event"')
        page.click("#view button:has-text('Run')")
        out = page.locator("#view .pre")
        expect(out).to_contain_text("2026-11-23 15:30:00")                  # 10:00 UTC in Asia/Kolkata
        expect(out).to_contain_text("<img src=x onerror=window.__pwned=1>")  # as text, never markup
        assert page.evaluate("window.__pwned") is None
        assert stand_in_loki[-1] == '{app="hrms"} |= "security_event"'
        assert problems == [], "\n".join(problems)

        box.fill('{app="hrms"')
        page.click("#view button:has-text('Run')")
        expect(page.locator("#view")).to_contain_text(
            "Loki could not run this query: parse error at line 1, col 12: syntax error")
    finally:
        ctx.close()


def test_without_loki_the_logs_tab_is_hidden(browser, soc, monkeypatch):
    """No LOKI_URL, nothing to search: the menu has no Logs tab, and an old #/logs
    link opens Overview instead of a page about a log server that isn't there."""
    monkeypatch.delenv("LOKI_URL", raising=False)
    ctx = browser.new_context(viewport=VIEWPORTS["desktop"])
    page = ctx.new_page()
    try:
        problems, _ = _watch(page, {"view": "logs-hidden"})
        _sign_in(page, soc)
        expect(page.locator("#nav a[data-view='analysis']")).to_have_count(1)
        expect(page.locator("#nav a[data-view='logs']")).to_have_count(0)
        page.goto(soc["url"] + "/socperson#/logs")
        expect(page).to_have_url(soc["url"] + "/socperson#/overview")
        expect(page.locator("#view")).not_to_contain_text("Loki")
        assert problems == [], "\n".join(problems)
    finally:
        ctx.close()


def test_filters_and_repeated_clicks_respond(browser, soc):
    """Clicks that used to do nothing (found by clicking every control on every view):
    a filter dropdown waited for a separate button, a button pressed again with the
    same filters (or the tab you are on) changed nothing, an empty Look up said
    nothing, and an email looked up as "IP address" failed with a 400."""
    ctx = browser.new_context(viewport=VIEWPORTS["desktop"])
    page = ctx.new_page()
    try:
        problems, _ = _watch(page, {"view": "filters"})
        _sign_in(page, soc)

        def wait_loaded():
            page.wait_for_load_state("networkidle")
            expect(page.locator("#view .skel")).to_have_count(0, timeout=10_000)

        # Events: the Level dropdown applies on its own.
        page.goto(soc["url"] + "/socperson#/events")
        wait_loaded()
        with page.expect_request(lambda r: "/socperson/api/events?" in r.url and "level=CRITICAL" in r.url):
            page.get_by_label("Level", exact=True).select_option("CRITICAL")
        expect(page).to_have_url(re.compile(r"#/events\?.*level=CRITICAL"))

        # Firewall: Layer applies on its own, and Filter pressed again reloads.
        page.goto(soc["url"] + "/socperson#/firewall")
        wait_loaded()
        with page.expect_request(lambda r: "/socperson/api/firewall/events?" in r.url and "layer=proxy" in r.url):
            page.get_by_label("Layer", exact=True).select_option("proxy")
        wait_loaded()
        with page.expect_request(lambda r: "/socperson/api/firewall/events?" in r.url and "layer=proxy" in r.url):
            page.click("#view button:has-text('Filter')")
        wait_loaded()

        # The tab you are on reloads instead of ignoring the click.
        page.goto(soc["url"] + "/socperson#/response?tab=signedin")
        wait_loaded()
        with page.expect_request(lambda r: "/socperson/api/signed_in" in r.url):
            page.get_by_role("tab", name="Signed in", exact=True).click()
        wait_loaded()

        # Lookup: empty says what is missing; an email under "IP address" is looked up as an account.
        page.goto(soc["url"] + "/socperson#/entity")
        wait_loaded()
        box = page.get_by_label("Value", exact=True)
        page.click("#view button:has-text('Look up')")
        assert box.evaluate("e => !e.validity.valid && e.validationMessage !== ''")
        box.fill("asha@acme.example")
        with page.expect_response(lambda r: "/socperson/api/entity/" in r.url) as resp:
            page.click("#view button:has-text('Look up')")
        assert resp.value.status == 200 and "/entity/identifier" in resp.value.url
        expect(page).to_have_url(re.compile(r"#/entity\?identifier=asha%40acme\.example"))
        wait_loaded()

        # The event drawer's close button closes it.
        page.goto(soc["url"] + "/socperson#/events")
        wait_loaded()
        page.locator("#view tbody tr").first.locator("td").first.click()
        expect(page.locator("#drawer")).to_contain_text("Event type")
        page.click("#drawerClose")
        expect(page.locator("#drawer")).to_be_hidden()

        assert problems == [], "\n".join(problems)
    finally:
        ctx.close()


def test_a_locked_account_is_investigated_and_unlocked(browser, soc, db_conn):
    """Response -> Locked accounts: the drawer shows where the failed sign-ins came
    from and whether the account has signed in from there before; Unlock needs a
    reason, asks once more, and takes the account off the list."""
    from utils.auth import _mask_identifier
    cur = db_conn.cursor()
    for ip, times in (("45.33.32.156", 3), ("198.51.100.23", 1)):
        for i in range(times):
            cur.execute("INSERT INTO public.security_events (event_type, level, message, identifier, ip, path, method, "
                        "tenant, extra_json, created_at) VALUES ('auth.failure', 'WARNING', 'Failed login attempt', %s, %s, "
                        "'/api/login', 'POST', 'e2e-co', %s, NOW() - (%s * INTERVAL '1 minute'))",
                        (_mask_identifier(LOCKED), ip, json.dumps({"attempt_type": "admin", "tenant": "e2e-co"}), 5 + i))
    cur.execute("INSERT INTO public.known_login_ips (identifier, attempt_type, ip_address) VALUES (%s, 'admin', '198.51.100.23')",
                (LOCKED,))
    ctx = browser.new_context(viewport=VIEWPORTS["desktop"])
    page = ctx.new_page()
    try:
        problems, _ = _watch(page, {"view": "locked-accounts"})
        _sign_in(page, soc)
        page.goto(soc["url"] + "/socperson#/response?tab=locked")
        row = page.locator("#view tbody tr", has_text=LOCKED)
        expect(row).to_contain_text("min left")
        row.get_by_role("button", name="Investigate & unlock").click()

        drawer = page.locator("#drawer")
        expect(drawer).to_contain_text("Failed sign-ins in the last 7 days")
        expect(drawer.locator("tbody tr").first).to_contain_text("45.33.32.156")       # most failures first
        expect(drawer.locator("tbody tr", has_text="45.33.32.156")).to_contain_text("never")
        expect(drawer.locator("tbody tr", has_text="198.51.100.23")).to_contain_text("yes")
        if SHOTS:
            page.screenshot(path=os.path.join(SHOTS, "desktop-locked-account-drawer.png"), full_page=True)

        # No reason, no unlock: the form will not submit.
        drawer.get_by_role("button", name="Unlock account").click()
        assert drawer.locator("#unlockReason").evaluate("e => !e.validity.valid")
        drawer.locator("#unlockReason").fill("Called them; failures from their usual office")
        drawer.get_by_role("button", name="Unlock account").click()
        page.locator(".soc-dialog").get_by_role("button", name="Unlock", exact=True).click()

        expect(page.locator("#toasts")).to_contain_text(LOCKED + " unlocked")
        expect(drawer).to_be_hidden()
        expect(page.locator("#view")).not_to_contain_text(LOCKED)
        cur.execute("SELECT COUNT(*) FROM public.login_attempts WHERE identifier=%s", (LOCKED,))
        assert cur.fetchone()[0] == 0
        cur.execute("SELECT target, detail FROM att_master.soc_audit_log WHERE action='unlock_account' ORDER BY id DESC LIMIT 1")
        target, detail = cur.fetchone()
        assert target == "e2e-co:" + LOCKED and detail.startswith("Called them; failures from their usual office | ")
        assert problems == [], "\n".join(problems)
    finally:
        ctx.close()
        cur.close()


def test_a_view_whose_refresh_fails_stops_saying_live(browser, soc):
    """The header tag said "Live · updated just now" while the view's own refresh
    kept failing (a statement timeout during an attack): the pulse and the ban
    review badge kept succeeding, and any successful request counted. Now the tag
    follows the view on screen, and recovers when its refresh does."""
    ctx = browser.new_context(viewport=VIEWPORTS["desktop"])
    page = ctx.new_page()
    overview = re.compile(r"/socperson/api/overview\b")
    try:
        _sign_in(page, soc)
        expect(page.locator("#view")).to_contain_text("Right now", timeout=10_000)
        expect(page.locator("#liveText")).to_contain_text("Live", timeout=10_000)
        page.route(overview, lambda route: route.fulfill(
            status=503, content_type="application/json", body='{"ok": false, "msg": "statement timeout"}'))
        expect(page.locator("#liveText")).to_contain_text("Refresh failed", timeout=25_000)
        expect(page.locator("#view")).to_contain_text("Right now")          # last good data stays on screen
        page.unroute(overview)
        expect(page.locator("#liveText")).to_contain_text("Live", timeout=25_000)
    finally:
        ctx.close()


def test_an_alert_is_acknowledged_then_closed(browser, soc):
    """Alerts -> New: Acknowledge takes the alert off the badge's count and shows
    who has it; Close moves it out of "Not closed"."""
    ctx = browser.new_context(viewport=VIEWPORTS["desktop"])
    page = ctx.new_page()
    try:
        problems, _ = _watch(page, {"view": "alert-triage"})
        _sign_in(page, soc)
        # The badge count is cached for a few seconds in this (in-process) server, and
        # an earlier test may have filled the cache before this test's alerts were seeded.
        soc_queries.clear_cache()
        page.reload()
        badge = page.locator("#badge-alerts")
        expect(badge).to_be_visible(timeout=10_000)
        before = badge.inner_text()          # "99+" past 99: then only the list is checked
        page.goto(soc["url"] + "/socperson#/alerts?triage=new")
        row = page.locator("#view tbody tr").first
        expect(row).to_contain_text("new", timeout=10_000)
        label = row.locator("td").nth(3).inner_text().split("\n")[0]
        row.get_by_role("button", name="Acknowledge").click()
        expect(page.locator("#toasts")).to_contain_text("1 alert(s) acknowledged")
        if before.isdigit():
            expect(badge).to_have_text(str(int(before) - 1) if int(before) > 1 else "")
        page.goto(soc["url"] + "/socperson#/alerts?triage=acknowledged")
        mine = page.locator("#view tbody tr", has_text=label).first
        expect(mine).to_contain_text("acknowledged")
        expect(mine).to_contain_text(EMAIL)
        mine.get_by_role("button", name="Close").click()
        expect(page.locator("#toasts")).to_contain_text("closed")
        page.goto(soc["url"] + "/socperson#/alerts?triage=closed")
        expect(page.locator("#view tbody tr", has_text=label).first).to_contain_text("closed")
        assert problems == [], "\n".join(problems)
    finally:
        ctx.close()


@pytest.fixture
def detection_job_paused(soc):
    """The live server runs the real detection engine on the clock (wsgi.py,
    every 5 minutes: :00, :05, ...). A run landing mid-test becomes the newest
    run, so the console rightly says "Running" instead of the failure the test
    planted (develop push, 2026-12-09: the engine ran at 05:40:00 mid-test).
    Pause that one job while a test plants its own runs."""
    import wsgi
    scheduler = getattr(wsgi, "_scheduler", None)
    job = scheduler.get_job("security_detections") if scheduler else None
    if job:
        scheduler.pause_job("security_detections")
        assert scheduler.get_job("security_detections").next_run_time is None
    yield
    if job:
        scheduler.resume_job("security_detections")


def test_the_header_and_detections_say_when_rules_fail(browser, soc, db_conn, detection_job_paused):
    """A quiet console must mean quiet activity, not detection rules that stopped:
    the header shows a tag only when the engine is unhealthy, and Detections says
    which rules failed, where and why. It goes away once a clean run lands."""
    cur = db_conn.cursor()

    def run(failed, errors=None):
        cur.execute("DELETE FROM att_master.detection_runs")
        cur.execute("INSERT INTO att_master.detection_runs (ran_at, duration_ms, scopes, rules_run, rules_failed, "
                    "findings, errors) VALUES (NOW() - INTERVAL '1 minute', 812, 4, 96, %s, 0, %s)",
                    (failed, json.dumps(errors) if errors else None))
    run(3, [{"rule": "payroll_off_hours", "scope": scope, "error": 'UndefinedTable: relation "holidays" does not exist'}
            for scope in ("acme", "globex", "initech")])
    ctx = browser.new_context(viewport=VIEWPORTS["phone"])
    page = ctx.new_page()
    try:
        problems, _ = _watch(page, {"view": "detection-engine"})
        _sign_in(page, soc)
        tag = page.locator("#engineTag")
        expect(tag).to_have_text("Detection rules failing", timeout=10_000)
        tag.click()
        expect(page).to_have_url(re.compile(r"#/detections$"))
        card = page.locator("#view section.card").first
        expect(card).to_contain_text("Rules failing", timeout=10_000)
        expect(card).to_contain_text("Payroll access out of hours")
        expect(card).to_contain_text("acme, globex, initech")
        expect(card).to_contain_text("UndefinedTable")
        assert page.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 1
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            page.screenshot(path=os.path.join(SHOTS, "phone-detection-engine-failing.png"), full_page=True)
        run(0)
        page.click("#refreshBtn")
        expect(card).to_contain_text("Running", timeout=10_000)
        expect(tag).to_have_text("")
        assert problems == [], "\n".join(problems)
    finally:
        ctx.close()
        cur.execute("DELETE FROM att_master.detection_runs")
        cur.close()


def test_watch_an_address_from_lookup_then_remove_it(browser, soc):
    """Lookup -> Watch: the form, the "watched" mark on the address, the entry in
    Watchlist, and removing it there."""
    ctx = browser.new_context(viewport=VIEWPORTS["phone"])
    page = ctx.new_page()
    try:
        problems, _ = _watch(page, {"view": "watchlist"})
        _sign_in(page, soc)
        page.goto(soc["url"] + "/socperson#/entity?ip=45.33.32.156")
        page.locator("#view button", has_text="Watch").click()
        drawer = page.locator("#drawer")
        expect(drawer.locator("#wTarget")).to_have_value("45.33.32.156")
        expect(drawer.locator("#wCompany")).to_be_hidden()          # only for accounts
        drawer.locator("#wReason").fill("Banned for credential stuffing; tell us if it is back")
        drawer.locator("button", has_text="Page on-call").click()
        expect(drawer).to_contain_text("pages on-call and opens a case")
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            page.screenshot(path=os.path.join(SHOTS, "phone-watch-form.png"), full_page=True)
        drawer.locator("button[type=submit]").click()
        expect(page.locator("#toasts")).to_contain_text("Watching address 45.33.32.156 for 7 days")
        expect(page.locator("#view a.chip", has_text="watched")).to_be_visible()
        expect(page.locator("#view button", has_text="Watch")).to_have_count(0)

        page.goto(soc["url"] + "/socperson#/watchlist")
        row = page.locator("#view tr", has_text="45.33.32.156")
        expect(row).to_contain_text("pages")
        expect(row).to_contain_text("Banned for credential stuffing")
        expect(page.locator("#view tr", has_text="185.220.101.0/24")).to_contain_text("removed")
        assert page.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 1
        if SHOTS:
            page.screenshot(path=os.path.join(SHOTS, "phone-watchlist-added.png"), full_page=True)
        row.locator("button", has_text="Remove").click()
        page.locator(".soc-dialog button", has_text="Remove").click()
        expect(page.locator("#toasts")).to_contain_text("Removed from the watchlist")
        expect(page.locator("#view tr", has_text="45.33.32.156")).to_contain_text("removed")
        assert problems == [], "\n".join(problems)
    finally:
        ctx.close()


def test_silence_a_noisy_alert_from_its_drawer(browser, soc, db_conn):
    """Event drawer -> Silence: the form keyed on the alert's own finding, the
    Suppressions card and the rule's "silenced" mark on Detections, then Remove."""
    cur = db_conn.cursor()
    cur.execute("INSERT INTO public.security_events (event_type, level, message, identifier, tenant, extra_json) "
                "VALUES ('detection.mass_export', 'WARNING', %s, 'hr_bob', 'e2e-co', %s)",
                ("'hr_bob' performed 6 export/download actions in 10 minutes",
                 json.dumps({"detection_key": "e2e-co:hr_bob", "pattern": "tenant=e2e-co"})))
    cur.close()
    ctx = browser.new_context(viewport=VIEWPORTS["desktop"])
    page = ctx.new_page()
    try:
        problems, _ = _watch(page, {"view": "silence"})
        _sign_in(page, soc)
        page.goto(soc["url"] + "/socperson#/events?event_type=detection.mass_export")
        page.wait_for_load_state("networkidle")
        page.locator("#view tbody tr").first.locator("td").first.click()
        drawer = page.locator("#drawer")
        expect(drawer).to_contain_text("Event type")
        drawer.locator("button", has_text="Silence").click()
        expect(drawer.locator("#sRule")).to_be_disabled()
        expect(drawer.locator("#sRule")).to_have_value("mass_export")
        expect(drawer).to_contain_text("This finding: hr_bob")
        drawer.locator("#sReason").fill("Weekly payroll export, confirmed with HR")
        drawer.locator("#sDays").select_option("30")
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            page.screenshot(path=os.path.join(SHOTS, "desktop-silence-form.png"), full_page=True)
        drawer.locator("button[type=submit]").click()
        expect(page.locator("#toasts")).to_contain_text("silenced for hr_bob for 30 days")

        page.goto(soc["url"] + "/socperson#/detections")
        card = page.locator("#view section.card", has_text="Suppressions (")
        row = card.locator("tr", has_text="Weekly payroll export")
        expect(row).to_contain_text("Mass data export")
        expect(row).to_contain_text("this finding")
        expect(card.locator("tr", has_text="Partner pen test")).to_contain_text("4")
        catalogue = page.locator("#view section.card", has_text="Rule catalogue")
        expect(catalogue.locator("tr", has_text="Mass data export")).to_contain_text("silenced for 1 target")
        if SHOTS:
            page.screenshot(path=os.path.join(SHOTS, "desktop-suppressions.png"), full_page=True)
        row.locator("button", has_text="Remove").click()
        page.locator(".soc-dialog button", has_text="Remove").click()
        expect(page.locator("#toasts")).to_contain_text("The rule alerts for it again")
        expect(page.locator("#view section.card", has_text="Suppressions (").locator(
            "tr", has_text="Weekly payroll export")).to_contain_text("removed")
        assert problems == [], "\n".join(problems)
    finally:
        ctx.close()


def test_the_header_says_when_critical_alerts_are_overdue(browser, soc):
    """The seeded honeypot hit (CRITICAL, 20 minutes old, nobody on it) is past the
    15-minute target: the header says so and leads to Response times, which lists
    the most urgent overdue alerts (at most 10; the rest are triaged in Alerts)."""
    ctx = browser.new_context(viewport=VIEWPORTS["phone"])
    page = ctx.new_page()
    try:
        problems, _ = _watch(page, {"view": "response-times"})
        _sign_in(page, soc)
        tag = page.locator("#slaTag")
        expect(tag).to_contain_text("overdue", timeout=10_000)
        tag.click()
        expect(page).to_have_url(re.compile(r"#/responsetimes$"))
        card = page.locator("#view section.card", has_text="Alerts overdue now")
        rows = card.locator("tbody tr")
        expect(rows.first).to_contain_text("late")
        expect(rows.first).to_contain_text("critical")
        assert rows.count() <= 10
        expect(card.get_by_role("link", name="Triage in Alerts")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 1
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            page.screenshot(path=os.path.join(SHOTS, "phone-response-times.png"), full_page=True)
        assert problems == [], "\n".join(problems)
    finally:
        ctx.close()


def test_a_reportable_case_counts_down_then_is_reported(browser, soc):
    """The seeded data breach was noticed 2 hours ago: the header counts down to
    CERT-In's 6 hours and opens the case; its card exports the report details,
    then records the report, and the header tag goes away."""
    ctx = browser.new_context(viewport=VIEWPORTS["phone"], accept_downloads=True)
    page = ctx.new_page()
    try:
        problems, _ = _watch(page, {"view": "certin"})
        _sign_in(page, soc)
        tag = page.locator("#certinTag")
        expect(tag).to_contain_text("CERT-In due in 3h", timeout=10_000)
        tag.click()
        expect(page).to_have_url(re.compile(r"#/cases\?status=certin&open=\d+$"))
        card = page.locator("#drawer section.card", has_text="CERT-In report")
        expect(card.locator(".certin-clock")).to_contain_text("Report to CERT-In due in 3 h")
        expect(card).to_contain_text("xi. Data Breach")
        expect(card).to_contain_text("not verified")                 # the DPDP note: no guessed deadline
        expect(card.get_by_role("link", name="incident@cert-in.org.in")).to_be_visible()
        with page.expect_download() as dl:
            card.locator("button", has_text="Download .txt").click()
        assert re.fullmatch(r"certin-case-\d+\.txt", dl.value.suggested_filename)
        with open(dl.value.path(), encoding="utf-8") as f:
            text = f.read()
        assert "  Type (Annexure I): xi. Data Breach" in text and "PERSONAL DATA" in text
        assert "  Reported:          not yet" in text
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            page.screenshot(path=os.path.join(SHOTS, "phone-certin-due.png"), full_page=True)

        card.locator("button", has_text="Record as reported").click()
        card.locator("#crChannel").select_option("email")
        card.locator("#crRef").fill("CERTIn-E2E-1")
        card.locator("button[type=submit]", has_text="Record as reported").click()
        expect(page.locator("#toasts")).to_contain_text("Recorded as reported to CERT-In")
        card = page.locator("#drawer section.card", has_text="CERT-In report")
        expect(card.locator(".certin-clock")).to_contain_text("within the 6 hours")
        expect(card).to_contain_text("ref CERTIn-E2E-1")
        expect(page.locator("#drawer")).to_contain_text("Reported to CERT-In by email (reference CERTIn-E2E-1)")
        expect(tag).to_have_text("")
        assert page.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 1
        if SHOTS:
            page.screenshot(path=os.path.join(SHOTS, "phone-certin-reported.png"), full_page=True)
        assert problems == [], "\n".join(problems)
    finally:
        ctx.close()


def test_add_a_passkey_then_sign_in_with_it(browser, soc, db_conn):
    """Passkeys (under the account name) -> Add: Chrome's virtual authenticator
    answers as a laptop's fingerprint reader would. Then sign out, and "Sign in
    with a passkey" opens the console with no emailed code and no password."""
    ctx = browser.new_context(viewport=VIEWPORTS["desktop"])
    page = ctx.new_page()
    try:
        cdp = ctx.new_cdp_session(page)
        cdp.send("WebAuthn.enable")
        cdp.send("WebAuthn.addVirtualAuthenticator", {"options": {
            "protocol": "ctap2", "transport": "internal", "hasResidentKey": True, "hasUserVerification": True,
            "isUserVerified": True, "automaticPresenceSimulation": True}})
        problems, _ = _watch(page, {"view": "passkeys"})
        _sign_in(page, soc)
        # Once the console's scripts are in (SOC.start names the account), but
        # before its first render: that render used to close this drawer.
        expect(page.locator("#whoName")).not_to_be_empty()
        page.locator("#passkeysBtn").click()
        drawer = page.locator("#drawer")
        expect(drawer).to_contain_text("No passkeys yet.")
        drawer.locator("#pkName").fill("E2E laptop")
        drawer.locator("button[type=submit]", has_text="Add a passkey").click()
        expect(page.locator("#toasts")).to_contain_text("E2E laptop")
        expect(drawer.locator("tr", has_text="E2E laptop")).to_contain_text("never")
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            page.screenshot(path=os.path.join(SHOTS, "desktop-passkeys.png"), full_page=True)
        codes_sent = len(soc["codes"])

        page.locator("#drawerClose").click()
        page.locator("#logoutBtn").click()
        expect(page).to_have_url(re.compile(r"/socperson/login$"))
        expect(page.locator("#pkBtn")).to_be_visible()
        if SHOTS:
            page.screenshot(path=os.path.join(SHOTS, "desktop-login-passkey.png"), full_page=True)
        page.locator("#pkBtn").click()
        expect(page).to_have_url(soc["url"] + "/socperson")
        assert len(soc["codes"]) == codes_sent                            # no emailed code
        expect(page.locator("#whoName")).not_to_be_empty()
        page.locator("#passkeysBtn").click()
        expect(page.locator("#drawer tr", has_text="E2E laptop")).not_to_contain_text("never")
        cur = db_conn.cursor()
        cur.execute("SELECT detail FROM att_master.soc_audit_log WHERE actor=%s AND action='login' "
                    "ORDER BY id DESC LIMIT 1", (EMAIL,))
        assert cur.fetchone()[0].startswith("passkey:")
        cur.close()
        assert problems == [], "\n".join(problems)
    finally:
        ctx.close()
