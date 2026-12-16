"""Device bans (utils/device_id.py): ban one device, not everyone behind an office's IP.

Ten people in an office reach HRZEST from one public address. When one of them
attacks, only that person's device is blocked; the others, on the same address,
keep working. A device is told apart by a signed id the server hands out (the
`hz_dev` cookie, or the X-HZ-Device header for the mobile app) -- a website can
never see a device's MAC address or its local Wi-Fi address.
"""
import importlib.machinery
import importlib.util
import json
import pathlib
import time

import pytest

from extensions import app as flask_app
from utils import device_id, firewall_events, soc_queries, waf
from tests import test_firewall_layers as _fw
from tests import test_soc_console as _console

soc = _console.soc
_fresh_soc_state = _console._fresh_soc_state

OFFICE = "203.0.113.60"        # one office's shared public address
HOME = "203.0.113.61"
ELSEWHERE = "203.0.113.62"
ADDRESSES = (OFFICE, HOME, ELSEWHERE, "203.0.113.63")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
SQLI = {"next": "' UNION SELECT 1--"}


def token(known=True, dev_id=None, issued=None):
    dev_id = dev_id or device_id.new_id()
    return device_id.make_token(dev_id, issued or int(time.time()), known, flask_app.secret_key), dev_id


def hdr(tok):
    return {device_id.HEADER: tok, "User-Agent": UA}


def at(ip):
    return {"REMOTE_ADDR": ip}


@pytest.fixture(autouse=True)
def _clean(db_engine, monkeypatch):
    monkeypatch.setenv("FIREWALL_AGENT_SECRET", _fw.SECRET)
    monkeypatch.delenv("SOC_AUTO_BAN", raising=False)
    monkeypatch.delenv("SHARED_IP_MIN_ACCOUNTS", raising=False)
    monkeypatch.delenv("SHARED_IP_DAYS", raising=False)

    def clear():
        cur = db_engine.cursor()
        cur.execute("DELETE FROM public.banned_devices")
        cur.execute("DELETE FROM public.device_sightings")
        cur.execute("DELETE FROM public.banned_cidrs")
        for ip in ADDRESSES + ("127.0.0.1",):
            cur.execute("DELETE FROM public.banned_ips WHERE ip=%s", (ip,))
            cur.execute("DELETE FROM att_master.soc_ban_reviews WHERE ip=%s", (ip,))
        db_engine.commit()
        cur.close()
        for key in list(waf._breach_log):
            if key.startswith("dev:") or key in ADDRESSES or key == "127.0.0.1":
                waf._breach_log.pop(key, None)
        device_id.forget_cached_sightings()

    firewall_events.flush()
    clear()
    yield
    firewall_events.flush()
    clear()


def one(db_engine, sql, params=()):
    cur = db_engine.cursor()
    cur.execute(sql, params)
    row = cur.fetchone()
    cur.close()
    return row


def sighting(db_engine, dev_id, ip, account, days_ago=0):
    cur = db_engine.cursor()
    cur.execute("INSERT INTO public.device_sightings (device_id, ip, account, user_agent, first_seen, last_seen) "
                "VALUES (%s,%s,%s,%s, NOW() - (%s * INTERVAL '1 day'), NOW() - (%s * INTERVAL '1 day')) "
                "ON CONFLICT (device_id, ip) DO UPDATE SET account=EXCLUDED.account, last_seen=EXCLUDED.last_seen",
                (dev_id, ip, account, UA, days_ago, days_ago))
    db_engine.commit()
    cur.close()


# ── the token ────────────────────────────────────────────────────────
class TestToken:
    SECRET = "s" * 40

    def test_round_trip(self):
        dev = device_id.parse_token(device_id.make_token("a" * 32, 1765700000, True, self.SECRET), self.SECRET)
        assert dev == device_id.Device("a" * 32, 1765700000, True)
        assert device_id.parse_token(device_id.make_token("a" * 32, 1765700000, False, self.SECRET), self.SECRET).known is False

    def test_edited_tokens_are_refused(self):
        good = device_id.make_token("a" * 32, 1765700000, False, self.SECRET)
        parts = good.split(".")
        promoted = ".".join(parts[:3] + ["1", parts[4]])                 # claims signed in
        other_device = ".".join([parts[0], "b" * 32] + parts[2:])
        older = ".".join(parts[:2] + ["1765600000"] + parts[3:])
        flipped = good[:-1] + ("0" if good[-1] != "0" else "1")
        for bad in (promoted, other_device, older, flipped, good.upper()):
            assert device_id.parse_token(bad, self.SECRET) is None, bad
        assert device_id.parse_token(good, "another-secret") is None

    def test_junk_and_future_tokens_are_refused(self):
        future = device_id.make_token("a" * 32, int(time.time()) + 3600, True, self.SECRET)
        for bad in (None, "", "1.abc", "x" * 200, "2." + "a" * 32 + ".1.0." + "a" * 32, future):
            assert device_id.parse_token(bad, self.SECRET) is None
        assert device_id.parse_token(device_id.make_token("a" * 32, 1, True, self.SECRET), "") is None

    def test_tokens_never_look_like_an_attack(self):
        """Digits, a-f and dots only: nothing the app's WAF or ModSecurity's
        SQL rules ("--", "0x" + hex, quotes) can match, whatever is drawn."""
        from utils.waf import _inspect_value
        for _ in range(2000):
            tok = device_id.make_token(device_id.new_id(), int(time.time()), True, self.SECRET)
            assert set(tok) <= set("0123456789abcdef.") and "--" not in tok and "0x" not in tok
            assert _inspect_value("cookie", tok) is None

    def test_ids_are_random_and_well_formed(self):
        ids = {device_id.new_id() for _ in range(200)}
        assert len(ids) == 200 and all(device_id.valid_id(i) for i in ids)
        assert not device_id.valid_id("short") and not device_id.valid_id("a" * 31 + "!")


# ── handing tokens out ──────────────────────────────────────────────
class TestHandOut:
    def test_a_first_visit_gets_an_unknown_token(self, client):
        r = client.get("/login", environ_overrides=at(OFFICE))
        tok = r.headers.get(device_id.HEADER)
        dev = device_id.parse_token(tok, flask_app.secret_key)
        assert dev is not None and dev.known is False
        cookie = [c for c in r.headers.getlist("Set-Cookie") if c.startswith(device_id.COOKIE + "=")]
        assert cookie and "HttpOnly" in cookie[0] and "SameSite=Lax" in cookie[0] and "Max-Age=" in cookie[0]

    def test_files_health_and_cacheable_pages_get_none(self, client):
        for path in ("/healthz", "/robots.txt", "/.well-known/security.txt", "/static/js/hz-errors.js"):
            r = client.get(path, environ_overrides=at(OFFICE))
            assert device_id.HEADER not in r.headers, path
            assert not any(c.startswith(device_id.COOKIE + "=") for c in r.headers.getlist("Set-Cookie")), path

    def test_a_valid_token_is_kept_and_a_forged_one_replaced(self, client):
        tok, dev_id = token(known=False)
        assert device_id.HEADER not in client.get("/login", headers=hdr(tok), environ_overrides=at(OFFICE)).headers
        forged = tok[:-2] + ("00" if not tok.endswith("00") else "11")
        new = client.get("/login", headers=hdr(forged), environ_overrides=at(OFFICE)).headers.get(device_id.HEADER)
        assert new and device_id.parse_token(new, flask_app.secret_key).id != dev_id

    def test_signing_in_marks_the_device_and_records_where(self, client, db_engine, seed_admin):
        first = client.get("/login", environ_overrides=at(OFFICE)).headers[device_id.HEADER]
        dev = device_id.parse_token(first, flask_app.secret_key)
        r = client.post("/login", data={"identifier": seed_admin["username"], "password": seed_admin["password"]},
                        headers={"User-Agent": UA}, environ_overrides=at(OFFICE))
        assert r.status_code in (200, 302, 303)
        upgraded = device_id.parse_token(r.headers.get(device_id.HEADER), flask_app.secret_key)
        assert upgraded is not None and upgraded.known and upgraded.id == dev.id and upgraded.issued == dev.issued
        row = one(db_engine, "SELECT ip, account, user_agent FROM public.device_sightings WHERE device_id=%s", (dev.id,))
        assert row[0] == OFFICE and row[1].endswith(":admin:test_admin") and row[2] == UA

    def test_a_failed_sign_in_marks_nothing(self, client, seed_admin):
        first = client.get("/login", environ_overrides=at(OFFICE)).headers[device_id.HEADER]
        r = client.post("/login", data={"identifier": seed_admin["username"], "password": "wrong-Password-1"},
                        environ_overrides=at(OFFICE))
        again = r.headers.get(device_id.HEADER)
        assert again is None or not device_id.parse_token(again, flask_app.secret_key).known
        assert not device_id.parse_token(first, flask_app.secret_key).known

    def test_a_mobile_api_token_marks_the_device(self, client, seed_admin):
        login = client.post("/api/login", json={"username": seed_admin["username"], "password": seed_admin["password"]},
                            environ_overrides=at(OFFICE))
        api_token = login.get_json().get("token")
        assert api_token, login.get_json()
        tok, dev_id = token(known=False)
        r = client.get("/api/dashboard", headers={"Authorization": f"Bearer {api_token}", device_id.HEADER: tok},
                       environ_overrides=at(OFFICE))
        assert r.status_code == 200
        upgraded = device_id.parse_token(r.headers.get(device_id.HEADER), flask_app.secret_key)
        assert upgraded is not None and upgraded.known and upgraded.id == dev_id

    def test_sightings_are_written_at_most_every_ten_minutes(self, monkeypatch):
        calls = []
        monkeypatch.setattr("utils.async_writer.enqueue_write", lambda fn, *a: calls.append(a))
        assert device_id.note_sighting("a" * 32, OFFICE, "acme:employee:E1", UA, now=1000)
        assert not device_id.note_sighting("a" * 32, OFFICE, "acme:employee:E1", UA, now=1500)
        assert device_id.note_sighting("a" * 32, OFFICE, "acme:employee:E1", UA, now=1000 + device_id.SIGHTING_INTERVAL)
        assert device_id.note_sighting("a" * 32, HOME, "acme:employee:E1", UA, now=1500)     # another address
        assert len(calls) == 3


# ── enforcement ──────────────────────────────────────────────────────
class TestEnforcement:
    def test_a_banned_device_is_refused_on_every_address(self, client, db_engine):
        tok, dev_id = token(known=True)
        assert waf.ban_device(dev_id, "test", minutes=60)
        for ip in (OFFICE, ELSEWHERE, "127.0.0.1"):
            r = client.get("/login", headers=hdr(tok), environ_overrides=at(ip))
            assert r.status_code == 403, ip
            assert r.get_json()["msg"].startswith("Access denied:")
        firewall_events.flush()
        assert ("app", "block", OFFICE, "device_ban") in [r[:4] for r in _fw.rows(db_engine)]

    def test_others_at_the_same_address_are_not(self, client):
        bad, bad_id = token(known=True)
        good, _ = token(known=True)
        new_visitor, _ = token(known=False)
        assert waf.ban_device(bad_id, "test", minutes=60)
        assert client.get("/login", headers=hdr(bad), environ_overrides=at(OFFICE)).status_code == 403
        assert client.get("/login", headers=hdr(good), environ_overrides=at(OFFICE)).status_code == 200
        assert client.get("/login", headers=hdr(new_visitor), environ_overrides=at(OFFICE)).status_code == 200

    def test_an_ended_device_ban_is_not_enforced(self, client, db_engine):
        tok, dev_id = token(known=True)
        cur = db_engine.cursor()
        cur.execute("INSERT INTO public.banned_devices (device_id, reason, expires_at) VALUES (%s,'old', NOW() - INTERVAL '1 minute')",
                    (dev_id,))
        db_engine.commit()
        cur.close()
        assert client.get("/login", headers=hdr(tok), environ_overrides=at(OFFICE)).status_code == 200

    def test_an_address_ban_lets_devices_signed_in_there_through_only(self, client, db_engine):
        assert waf.ban_ip(OFFICE, "test", minutes=60)
        known, known_id = token(known=True)
        sighting(db_engine, known_id, OFFICE, "acme:employee:E1")
        unknown, _ = token(known=False)
        assert client.get("/login", headers=hdr(known), environ_overrides=at(OFFICE)).status_code == 200
        r = client.get("/login", headers=hdr(unknown), environ_overrides=at(OFFICE))
        assert r.status_code == 403 and r.get_json()["msg"] == "Access denied."
        fresh = client.application.test_client()             # no cookie, no header: a script
        assert fresh.get("/login", environ_overrides=at(OFFICE)).status_code == 403

    def test_a_signed_in_token_carried_to_another_address_gets_no_pass(self, client, db_engine):
        """Signed in at home, then used from a banned address it was never
        signed in from (a token copied off to an attacker's machine): refused."""
        assert waf.ban_ip(ELSEWHERE, "test", minutes=60)
        known, known_id = token(known=True)
        sighting(db_engine, known_id, HOME, "acme:employee:E1")
        assert client.get("/login", headers=hdr(known), environ_overrides=at(ELSEWHERE)).status_code == 403
        assert client.get("/login", headers=hdr(known), environ_overrides=at(HOME)).status_code == 200

    def test_under_a_range_ban_a_sighting_inside_the_range_counts(self, client, db_engine):
        assert waf.ban_cidr("203.0.113.56/29", "test", minutes=60)       # holds OFFICE, HOME and ELSEWHERE
        roaming, roaming_id = token(known=True)
        sighting(db_engine, roaming_id, HOME, "acme:employee:E1")
        outsider, outsider_id = token(known=True)
        sighting(db_engine, outsider_id, "198.51.100.7", "acme:employee:E2")
        assert client.get("/login", headers=hdr(roaming), environ_overrides=at(OFFICE)).status_code == 200
        assert client.get("/login", headers=hdr(outsider), environ_overrides=at(OFFICE)).status_code == 403

    def test_the_cookie_works_like_the_header(self, client, db_engine):
        assert waf.ban_ip(OFFICE, "test", minutes=60)
        known, known_id = token(known=True)
        sighting(db_engine, known_id, OFFICE, "acme:employee:E1")
        c = client.application.test_client()
        c.set_cookie(device_id.COOKIE, known)
        assert c.get("/login", environ_overrides=at(OFFICE)).status_code == 200


# ── strikes: a signed-in device is banned alone ─────────────────────
class TestStrikes:
    def strike(self, ip, dev, times=None):
        with flask_app.test_request_context("/x", headers={"User-Agent": UA}, environ_base=at(ip)):
            for _ in range(times or waf._BREACH_THRESHOLD):
                waf.record_breach_and_maybe_ban(ip, "Repeated WAF blocks (test)", device=dev)

    def test_a_signed_in_device_crossing_the_threshold_is_banned_with_its_address(self, db_engine):
        dev = device_id.Device(device_id.new_id(), int(time.time()), True)
        self.strike(OFFICE, dev)
        ban = one(db_engine, "SELECT banned_by, last_ip, user_agent, expires_at > NOW() FROM public.banned_devices "
                             "WHERE device_id=%s", (dev.id,))
        assert ban == ("system:auto", OFFICE, UA, True)
        addr = one(db_engine, "SELECT banned_by, reason FROM public.banned_ips WHERE ip=%s", (OFFICE,))
        assert addr[0] == waf.DEVICE_ADDRESS_BANNER and dev.short in addr[1]
        assert one(db_engine, "SELECT 1 FROM att_master.soc_ban_reviews WHERE ip=%s", (OFFICE,)) is None

    def test_below_the_threshold_nothing_is_banned(self, db_engine):
        dev = device_id.Device(device_id.new_id(), int(time.time()), True)
        self.strike(OFFICE, dev, times=waf._BREACH_THRESHOLD - 1)
        assert one(db_engine, "SELECT 1 FROM public.banned_devices WHERE device_id=%s", (dev.id,)) is None
        assert one(db_engine, "SELECT 1 FROM public.banned_ips WHERE ip=%s", (OFFICE,)) is None

    def test_an_unknown_device_is_counted_by_its_address_as_before(self, db_engine):
        dev = device_id.Device(device_id.new_id(), int(time.time()), False)
        self.strike(OFFICE, dev)
        assert one(db_engine, "SELECT 1 FROM public.banned_devices WHERE device_id=%s", (dev.id,)) is None
        assert one(db_engine, "SELECT status FROM att_master.soc_ban_reviews WHERE ip=%s", (OFFICE,)) == ("pending",)

    def test_an_analyst_ban_on_the_address_is_left_as_it_was(self, db_engine):
        assert waf.ban_ip(OFFICE, "SOC: scanner", banned_by="soc:alice", minutes=None)
        dev = device_id.Device(device_id.new_id(), int(time.time()), True)
        self.strike(OFFICE, dev)
        assert one(db_engine, "SELECT banned_by, expires_at FROM public.banned_ips WHERE ip=%s", (OFFICE,)) == ("soc:alice", None)
        assert one(db_engine, "SELECT 1 FROM public.banned_devices WHERE device_id=%s", (dev.id,)) is not None

    def test_behind_a_private_address_the_device_is_still_banned(self, db_engine):
        dev = device_id.Device(device_id.new_id(), int(time.time()), True)
        self.strike("10.1.2.3", dev)
        assert one(db_engine, "SELECT 1 FROM public.banned_devices WHERE device_id=%s", (dev.id,)) is not None
        assert one(db_engine, "SELECT 1 FROM public.banned_ips WHERE ip='10.1.2.3'") is None

    def test_the_office_story_end_to_end(self, client, db_engine):
        """One of ten people in an office sends attack requests: only their
        device is blocked; a colleague who works from that office keeps
        working; a cookie-less script from that address is refused."""
        attacker, attacker_id = token(known=True)
        colleague, colleague_id = token(known=True)
        sighting(db_engine, attacker_id, OFFICE, "acme:employee:E1")
        sighting(db_engine, colleague_id, OFFICE, "acme:employee:E2")
        for _ in range(waf._BREACH_THRESHOLD):
            assert client.get("/employee_forgot_password", query_string=SQLI, headers=hdr(attacker),
                              environ_overrides=at(OFFICE)).status_code == 403
        r = client.get("/login", headers=hdr(attacker), environ_overrides=at(OFFICE))
        assert r.status_code == 403 and "device" in r.get_json()["msg"]
        assert client.get("/login", headers=hdr(colleague), environ_overrides=at(OFFICE)).status_code == 200
        script = client.application.test_client()
        assert script.get("/login", environ_overrides=at(OFFICE)).status_code == 403
        assert client.get("/login", headers=hdr(attacker), environ_overrides=at(HOME)).status_code == 403

    def test_the_security_event_names_the_device(self, client, db_engine):
        attacker, dev_id = token(known=True)
        client.get("/employee_forgot_password", query_string=SQLI, headers=hdr(attacker), environ_overrides=at(OFFICE))
        row = one(db_engine, "SELECT extra_json FROM public.security_events WHERE ip=%s AND event_type LIKE 'waf.%%' "
                             "ORDER BY id DESC LIMIT 1", (OFFICE,))
        extra = json.loads(row[0])
        assert extra["device"] == dev_id and extra["device_signed_in"] is True


# ── rate limits ──────────────────────────────────────────────────────
SIGN_IN_PATHS = (
    "/login", "/admin_login", "/admin-login", "/employee_login", "/mfa_verify", "/mfa_resend",
    "/forgot_password", "/employee_forgot_password", "/api/forgot_password", "/admin_reset_password/abc",
    "/employee_reset_password/abc", "/change_password", "/api/admin/password", "/admin_set_recovery_email",
    "/api/employee/change-password", "/admin/step-up-mfa", "/webauthn/authentication-options",
    "/api/employee/webauthn-verify-challenge", "/api/employee/mobile-biometric-attest",
    "/api/employee/kiosk-enroll-face-verify", "/api/employee/kiosk-enroll-code-verify",
    "/api/company/resolve", "/api/login", "/api/login/verify",
    "/api/employee/login", "/api/signin", "/api/employee/signup", "/api/v1/login", "/api/v1/employee/login",
    "/api/v1/signin", "/api/v1/login/verify", "/api/mobile/web_session_link", "/mobile_bridge_login/abc",
    "/signup", "/create_org/verify_otp", "/api/create_org/resend_otp", "/oauth_login/google",
    "/oauth/callback/google", "/super_admin/login", "/super_admin/login/resend", "/socperson/login",
    "/socperson/login/passkey", "/api/settings/verify-2fa", "/api/payout/verify-2fa",
)


class TestRateLimitKey:
    def key(self, ip, headers=None, path="/api/dashboard"):
        from utils.client_ip import rate_limit_key
        with flask_app.test_request_context(path, headers=headers or {}, environ_base=at(ip)):
            return rate_limit_key()

    def test_signed_in_devices_get_their_own_bucket(self):
        known, dev_id = token(known=True)
        assert self.key(OFFICE, hdr(known)) == f"dev:{dev_id}"
        other, other_id = token(known=True)
        assert self.key(OFFICE, hdr(other)) == f"dev:{other_id}"

    def test_unknown_devices_and_scripts_share_the_address_bucket(self):
        unknown, _ = token(known=False)
        assert self.key(OFFICE, hdr(unknown)) == OFFICE
        assert self.key(OFFICE) == OFFICE

    def test_sign_in_and_password_checks_keep_the_address_bucket(self):
        """Every sign-in mints a new signed-in token: a bucket per token on
        these paths would multiply anyone's password guesses."""
        known, _ = token(known=True)
        for path in SIGN_IN_PATHS:
            assert self.key(OFFICE, hdr(known), path=path) == OFFICE, path

    def test_ordinary_pages_are_not_mistaken_for_sign_in(self):
        for path in ("/api/dashboard", "/admin/dashboard", "/employee_portal", "/api/employee/attendance",
                     "/api/employee/qr-face-checkin", "/api/employee/photo", "/api/notifications", "/payroll",
                     "/api/leave/apply", "/employees", "/socperson/api/events"):
            assert not device_id.is_credential_path(path), path


class TestRateLimitStrikes:
    """The strike a 429 earns follows the bucket that overflowed."""
    FLOOD = "203.0.113.63"

    @pytest.fixture
    def limits_on(self, client, db_engine):
        import app as app_module
        client.application.config["RATELIMIT_ENABLED"] = True
        app_module.limiter.enabled = True
        yield
        client.application.config["RATELIMIT_ENABLED"] = False
        app_module.limiter.enabled = False
        waf._breach_log.pop(self.FLOOD, None)
        cur = db_engine.cursor()
        cur.execute("DELETE FROM public.banned_ips WHERE ip=%s", (self.FLOOD,))
        cur.execute("DELETE FROM att_master.soc_ban_reviews WHERE ip=%s", (self.FLOOD,))
        db_engine.commit()
        cur.close()

    def test_a_colleague_throttled_on_the_shared_sign_in_limit_is_not_banned(self, client, db_engine, limits_on):
        """Someone floods the office's sign-in form; a colleague signing in at
        the same time is throttled with them (one sign-in limit per address,
        as before) -- and that never gets the colleague's own device banned."""
        colleague, colleague_id = token(known=True)
        statuses = [client.post("/login", data={"username": "nobody", "password": "wrong"}, headers=hdr(colleague),
                                environ_overrides=at(self.FLOOD)).status_code
                    for _ in range((waf._BREACH_THRESHOLD + 2) * 6)]
        assert 429 in statuses
        assert one(db_engine, "SELECT 1 FROM public.banned_devices WHERE device_id=%s", (colleague_id,)) is None
        assert one(db_engine, "SELECT status FROM att_master.soc_ban_reviews WHERE ip=%s", (self.FLOOD,)) == ("pending",)

    def test_on_its_own_bucket_a_device_earns_its_own_strikes(self):
        known, dev_id = token(known=True)
        with flask_app.test_request_context("/api/dashboard", headers=hdr(known), environ_base=at(self.FLOOD)):
            assert device_id.rate_limit_device().id == dev_id
        with flask_app.test_request_context("/login", headers=hdr(known), environ_base=at(self.FLOOD)):
            assert device_id.rate_limit_device() is None


# ── the host firewall / Cloudflare list ─────────────────────────────
class TestBlocklist:
    def test_an_address_signed_in_accounts_share_stays_off_the_edge(self, client, db_engine):
        sighting(db_engine, "a" * 32, OFFICE, "acme:employee:E1")
        sighting(db_engine, "b" * 32, OFFICE, "acme:employee:E2")
        sighting(db_engine, "c" * 32, HOME, "acme:employee:E3")       # one account only
        assert waf.ban_ip(OFFICE, "test", minutes=60) and waf.ban_ip(HOME, "test", minutes=60)
        d = _fw.get_blocklist(client).get_json()
        cidrs = {b["cidr"] for b in d["block"]}
        assert f"{OFFICE}/32" not in cidrs and f"{HOME}/32" in cidrs
        assert OFFICE in d["shared"] and HOME not in d["shared"]

    def test_old_sightings_and_the_threshold_count(self, client, db_engine, monkeypatch):
        sighting(db_engine, "a" * 32, OFFICE, "acme:employee:E1", days_ago=40)
        sighting(db_engine, "b" * 32, OFFICE, "acme:employee:E2", days_ago=40)
        assert OFFICE not in _fw.get_blocklist(client).get_json()["shared"]
        monkeypatch.setenv("SHARED_IP_DAYS", "60")
        assert OFFICE in _fw.get_blocklist(client).get_json()["shared"]
        monkeypatch.setenv("SHARED_IP_MIN_ACCOUNTS", "3")
        assert OFFICE not in _fw.get_blocklist(client).get_json()["shared"]

    def test_the_address_ban_of_a_device_ban_never_goes_to_the_edge(self, client):
        assert waf.ban_ip(ELSEWHERE, "device", banned_by=waf.DEVICE_ADDRESS_BANNER, minutes=15)
        assert f"{ELSEWHERE}/32" not in {b["cidr"] for b in _fw.get_blocklist(client).get_json()["block"]}

    def test_a_range_holding_an_office_stays_off_the_edge(self, client, db_engine):
        sighting(db_engine, "a" * 32, OFFICE, "acme:employee:E1")
        sighting(db_engine, "b" * 32, OFFICE, "acme:admin:boss")
        assert waf.ban_cidr("203.0.113.0/24", "test range", minutes=60)
        assert "203.0.113.0/24" not in {b["cidr"] for b in _fw.get_blocklist(client).get_json()["block"]}


# ── the SOC console ─────────────────────────────────────────────────
class TestConsole:
    def test_bans_list_devices_with_their_address(self, soc, db_engine):
        c, _ = soc("alice", "analyst")
        assert waf.ban_device("d" * 32, "test", minutes=60, ip=OFFICE, user_agent=UA, account="acme:employee:E9")
        d = c.get("/socperson/api/bans").get_json()
        row = next(b for b in d["devices"] if b["device"] == "d" * 32)
        assert row["ip"] == OFFICE and row["account"] == "acme:employee:E9" and row["browser"] == "Chrome on Windows"
        assert row["active"] is True

    def test_lookup_shows_the_devices_at_an_address(self, soc, db_engine):
        c, _ = soc("alice", "viewer")
        sighting(db_engine, "a" * 32, OFFICE, "acme:employee:E1")
        sighting(db_engine, "b" * 32, OFFICE, "acme:employee:E2")
        assert waf.ban_device("b" * 32, "test", minutes=60)
        devices = c.get(f"/socperson/api/entity/ip/{OFFICE}").get_json()["entity"]["devices"]
        assert {(x["device"], x["banned"]) for x in devices} == {("a" * 32, False), ("b" * 32, True)}

    def test_an_analyst_blocks_and_lifts_one_device(self, soc, db_engine):
        c, _ = soc("alice", "analyst")
        sighting(db_engine, "a" * 32, OFFICE, "acme:employee:E1")
        r = c.post("/socperson/api/bans/device", json={"device": "a" * 32, "reason": "kept attacking", "minutes": 60})
        assert r.status_code == 200, r.get_json()
        row = one(db_engine, "SELECT banned_by, last_ip, account FROM public.banned_devices WHERE device_id=%s", ("a" * 32,))
        assert row == ("soc:alice", OFFICE, "acme:employee:E1")
        assert one(db_engine, "SELECT 1 FROM public.banned_ips WHERE ip=%s", (OFFICE,)) is None   # the office stays open
        assert c.post("/socperson/api/bans/device/remove", json={"device": "a" * 32}).status_code == 200
        assert one(db_engine, "SELECT 1 FROM public.banned_devices WHERE device_id=%s", ("a" * 32,)) is None

    def test_bad_input_and_roles(self, soc):
        analyst, _ = soc("alice", "analyst")
        assert analyst.post("/socperson/api/bans/device", json={"device": "nope", "reason": "x" * 5}).status_code == 400
        assert analyst.post("/socperson/api/bans/device", json={"device": "a" * 32, "reason": ""}).status_code == 400
        viewer, _ = soc("bob", "viewer")
        assert viewer.post("/socperson/api/bans/device", json={"device": "a" * 32, "reason": "x" * 5}).status_code == 403


# ── the firewall agent and fail2ban ─────────────────────────────────
class TestAgentAndFail2ban:
    def test_the_agent_lists_shared_and_trusted_addresses(self):
        from tests.test_firewall_agent import agent
        assert agent.shared_lines({"shared": [OFFICE, "junk"], "trusted": ["198.51.100.0/24", OFFICE]}) == \
            ["198.51.100.0/24", f"{OFFICE}/32"]

    def test_the_agent_replaces_the_file_only_on_change(self, tmp_path):
        from tests.test_firewall_agent import agent
        path = str(tmp_path / "fw" / "shared.txt")
        assert agent.write_shared_file(path, [f"{OFFICE}/32"]) is True
        assert agent.write_shared_file(path, [f"{OFFICE}/32"]) is False
        assert pathlib.Path(path).read_text(encoding="utf-8") == f"{OFFICE}/32\n"

    def test_the_jail_helper_ignores_only_listed_addresses(self, tmp_path):
        script = pathlib.Path(__file__).resolve().parent.parent / "scripts/host-hardening/fail2ban/hrzest-shared-ip"
        loader = importlib.machinery.SourceFileLoader("hrzest_shared_ip", str(script))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("hrzest_shared_ip", loader))
        loader.exec_module(mod)
        listed = tmp_path / "shared.txt"
        listed.write_text(f"{OFFICE}/32\n198.51.100.0/24\nnot-an-address\n", encoding="utf-8")
        assert mod.ignored(OFFICE, str(listed)) and mod.ignored("198.51.100.9", str(listed))
        assert not mod.ignored(HOME, str(listed)) and not mod.ignored("garbage", str(listed))
        assert not mod.ignored(OFFICE, str(tmp_path / "missing.txt"))       # no list: may ban, as before

    def test_every_web_jail_uses_it(self):
        jail = (pathlib.Path(__file__).resolve().parent.parent
                / "scripts/host-hardening/fail2ban/jail-hrzest-web.local").read_text(encoding="utf-8")
        assert jail.count("ignorecommand = /usr/local/sbin/hrzest-shared-ip <ip>") == jail.count("\n[hrzest-")


# ── retention ────────────────────────────────────────────────────────
class TestRetention:
    def test_old_device_records_are_purged(self, db_engine):
        sighting(db_engine, "a" * 32, OFFICE, "acme:employee:E1", days_ago=100)
        sighting(db_engine, "b" * 32, OFFICE, "acme:employee:E2", days_ago=1)
        cur = db_engine.cursor()
        cur.execute("INSERT INTO public.banned_devices (device_id, reason, expires_at) VALUES "
                    "(%s,'old', NOW() - INTERVAL '100 days'), (%s,'recent', NOW() - INTERVAL '1 day'), (%s,'forever', NULL)",
                    ("c" * 32, "d" * 32, "e" * 32))
        db_engine.commit()
        cur.close()
        assert firewall_events.purge_old_device_records() == (1, 1)
        cur = db_engine.cursor()
        cur.execute("SELECT device_id FROM public.device_sightings ORDER BY 1")
        assert [r[0] for r in cur.fetchall()] == ["b" * 32]
        cur.execute("SELECT device_id FROM public.banned_devices ORDER BY 1")
        assert [r[0] for r in cur.fetchall()] == ["d" * 32, "e" * 32]
        cur.close()


def test_soc_queries_cope_without_the_tables(monkeypatch):
    """A database that predates the tables (to_regclass NULL) shows no devices."""
    class Cur:
        def execute(self, *a):
            pass

        def fetchone(self):
            return (None,)
    assert device_id.shared_addresses(Cur()) == set()
    assert callable(soc_queries.device_bans)
