# -*- coding: utf-8 -*-
"""Per-device identity, so a ban can hit one device instead of a whole network.

Why this exists. Everyone in an office reaches HRZEST from the same public
address: the router translates every PC and phone behind it to one IP. A ban
on that IP locks out the whole office because of one person. A website can
never see a device's hardware (MAC) address or its local Wi-Fi address
(192.168.x.x): routers drop both before a request leaves the building, and
browsers and phones keep them from pages and apps on purpose. So the device
is identified the only way a web server can: by an ID the server gives it.

The token. On its first request a browser gets the cookie `hz_dev`, and the
mobile app gets the same value in the X-HZ-Device response header (it sends
it back in that request header). The value is

    1.<device id>.<issued, unix seconds>.<signed in: 0 or 1>.<signature>

signed with an HMAC of the app's SECRET_KEY, so it cannot be forged or edited.
The device id is random and says nothing about the device or the person. Id
and signature are lowercase hex, so the whole value is digits, a-f and dots:
it can never look like an attack to the app's WAF or to ModSecurity (no "--",
no "0x", no quotes or slashes), however the random draw falls.

Signed in ("known"). Anyone can get a fresh token by clearing cookies, so a
bare token proves nothing and gets no special treatment: a device without a
known token is handled by its IP address, exactly as before. A token is
re-issued with the signed-in flag once a request on that device is
authenticated (a website session or a mobile API token). Only known devices:

  * are let through an IP ban (app_setup/security.py) when they have signed
    in from that address before (or, under a range ban, from inside that
    range): the other people in an office keep working while the attacker's
    address is banned, and a token copied off to another address does not
    carry the pass with it;
  * get their own rate-limit bucket (utils/client_ip.rate_limit_key) and
    their own strike counter (utils/waf.record_breach_and_maybe_ban), so one
    device's flood is counted against that device, and crossing the
    threshold bans that device (public.banned_devices) instead of the IP.
    Sign-in, sign-up, password and MFA checks keep their per-address limits
    for every device (is_credential_path): a signed-in token is minted by
    each new sign-in, so a bucket per token there would let anyone with one
    account multiply their password guesses against other accounts.

A device ban applies to any token, known or not. Clearing cookies after a
device ban makes the device unknown, and unknown devices are still refused by
the address ban placed alongside it (see waf.ban_device_and_its_address).

Where each known device was seen (device, address, account, browser) is kept
in public.device_sightings, so the SOC console can show the network address
and the device side by side, and so an address that several signed-in
accounts share is never banned at the host firewall or Cloudflare, where no
device can be told apart (utils/firewall_events.blocklist).
"""
import hashlib
import hmac
import re
import secrets
import threading
import time
from dataclasses import dataclass

COOKIE = "hz_dev"
HEADER = "X-HZ-Device"
VERSION = "1"
# Browsers cap cookie lifetimes at 400 days.
COOKIE_MAX_AGE = 400 * 24 * 3600
# A token claiming to be issued in the future (clock skew aside) is not ours.
_FUTURE_SKEW = 300
_TOKEN_RE = re.compile(r"^1\.([0-9a-f]{32})\.(\d{1,12})\.([01])\.([0-9a-f]{32})$")
_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_MAX_TOKEN_LEN = 100
# One sighting row write per device, address and account per worker every
# ten minutes: enough to know who shares an address, cheap enough per request.
SIGHTING_INTERVAL = 600
_SIGHTING_CACHE_MAX = 50_000
_UNSET = object()


@dataclass(frozen=True)
class Device:
    id: str
    issued: int
    known: bool

    @property
    def short(self):
        return self.id[:8]


def valid_id(value):
    """True for a well-formed device id (what the SOC console accepts)."""
    return isinstance(value, str) and bool(_ID_RE.match(value))


def _key(secret):
    if isinstance(secret, str):
        secret = secret.encode("utf-8")
    return hmac.new(secret or b"", b"hrzest-device-id-v1", hashlib.sha256).digest()


def _sig(key, body):
    return hmac.new(key, body.encode("ascii"), hashlib.sha256).hexdigest()[:32]     # 128 bits


def make_token(device_id, issued, known, secret):
    body = f"{VERSION}.{device_id}.{int(issued)}.{1 if known else 0}"
    return f"{body}.{_sig(_key(secret), body)}"


def parse_token(token, secret, now=None):
    """-> Device, or None for anything malformed, forged or from the future."""
    if not isinstance(token, str) or not token or len(token) > _MAX_TOKEN_LEN or not secret:
        return None
    m = _TOKEN_RE.match(token.strip())
    if not m:
        return None
    device_id, issued, known, sig = m.groups()
    body = f"{VERSION}.{device_id}.{issued}.{known}"
    if not hmac.compare_digest(sig, _sig(_key(secret), body)):
        return None
    issued = int(issued)
    now = time.time() if now is None else now
    if issued <= 0 or issued > now + _FUTURE_SKEW:
        return None
    return Device(device_id, issued, known == "1")


def new_id():
    return secrets.token_hex(16)              # 16 random bytes -> 32 hex characters


def _secret():
    from flask import current_app
    return current_app.secret_key


# Cached on the request itself (its WSGI environ), never on flask.g: an app
# context can outlive one request (a test client's preserved context, a job
# that makes requests inside its own context), and a device read for one
# request must never be seen by another.
_ENV_KEY = "hrzest.device"


def current():
    """This request's verified device, or None. Read once per request (the
    header first: the mobile app sends it; then the cookie)."""
    try:
        from flask import request
        env = request.environ
        cached = env.get(_ENV_KEY, _UNSET)
        if cached is not _UNSET:
            return cached
        secret = _secret()
        dev = parse_token(request.headers.get(HEADER), secret) or parse_token(request.cookies.get(COOKIE), secret)
        env[_ENV_KEY] = dev
        return dev
    except Exception:
        return None


def known_device():
    """This request's device when it has signed in before, else None."""
    dev = current()
    return dev if dev is not None and dev.known else None


# Paths where a password, code, passkey or sign-in link is checked, or an
# account or organisation is created or looked up before sign-in. Broad on
# purpose (every /api/x also answers as /api/v1/x): a path matched here by
# mistake only keeps the per-address limit every path had before device ids.
# bank_details: a salary-account change checks the current password
# (utils/bank_change.py), and a stolen session mints a signed-in token per
# request, so a bucket per token there would multiply the guesses.
_CREDENTIAL_PATH_RE = re.compile(
    r"login|sign[-_]?in|sign[-_]?up|password|mfa|2fa|otp|passkey|webauthn|oauth|"
    r"biometric|bridge|session_link|recovery|create_org|company/resolve|kiosk|reset|verify|bank_details",
    re.IGNORECASE)


def is_credential_path(path):
    return bool(path) and bool(_CREDENTIAL_PATH_RE.search(path))


def rate_limit_device():
    """The device this request's rate limits -- and the strike a 429 earns --
    are counted on: its signed-in device, except on a credential check
    (is_credential_path), where every device shares its address's limits as
    before. None means "count by address"."""
    dev = known_device()
    if dev is None:
        return None
    try:
        from flask import request
        if is_credential_path(request.path):
            return None
    except Exception:
        return None
    return dev


def signed_in_here(cursor, device_id, ip):
    """True when this device has signed in from this address before, or --
    under a range ban -- from an address inside a banned range that covers
    this one (public.device_sightings). False when unsure (no table, SQLite)."""
    if not device_id or not ip:
        return False
    try:
        cursor.execute(
            "SELECT 1 FROM public.device_sightings s WHERE s.device_id=%s AND (s.ip=%s OR EXISTS ("
            "SELECT 1 FROM public.banned_cidrs c WHERE c.cidr >>= %s::inet AND c.cidr >>= s.ip::inet "
            "AND (c.expires_at IS NULL OR c.expires_at > NOW()))) LIMIT 1",
            (device_id, ip, ip),
        )
        return cursor.fetchone() is not None
    except Exception:
        pass                    # autocommit: nothing half-done; try the exact address alone
    try:
        cursor.execute("SELECT 1 FROM public.device_sightings WHERE device_id=%s AND ip=%s LIMIT 1",
                       (device_id, ip))
        return cursor.fetchone() is not None
    except Exception:
        return False


def signed_in_account():
    """Who this request is authenticated as, as '<company>:<kind>:<id>', or
    None. Authenticated means a website session the sign-in set, or a mobile
    API token one of the auth decorators accepted (they set g.api_user /
    g.api_emp_id)."""
    try:
        from flask import g, session
    except Exception:
        return None
    try:
        from extensions import _request_tenant
        company = _request_tenant() or "-"
    except Exception:
        company = "-"
    if getattr(g, "api_user", None):
        return f"{company}:admin:{g.api_user}"[:150]
    if getattr(g, "api_emp_id", None):
        return f"{company}:employee:{g.api_emp_id}"[:150]
    try:
        if session.get("admin_logged_in"):
            return f"{company}:admin:{session.get('admin_username') or '?'}"[:150]
        if session.get("employee_id"):
            return f"{company}:employee:{session.get('employee_id')}"[:150]
        if session.get("platform_admin_logged_in"):
            return "platform:admin"
        if session.get("soc_uid"):
            return f"soc:{session.get('soc_uid')}"[:150]
    except Exception:
        return None
    return None


def _skip_path(path):
    from app_setup.cache_control import is_cacheable_path
    # No device cookie on files and public, cacheable responses: a shared
    # cache could hand one stored Set-Cookie to many visitors, giving them all
    # the same device id. Nor on the health check and the server-to-server
    # webhooks, which no person's device calls.
    return path == "/healthz" or path.startswith("/webhooks/") or is_cacheable_path(path)


def apply(response):
    """after_request: hand out a token, upgrade it to known on a signed-in
    request, and note where known devices are seen."""
    from flask import current_app, request
    try:
        if _skip_path(request.path):
            return response
        dev = current()
        account = signed_in_account() if response.status_code < 400 else None
        token = None
        if dev is None:
            dev = Device(new_id(), int(time.time()), bool(account))
            token = make_token(dev.id, dev.issued, dev.known, _secret())
        elif account and not dev.known:
            dev = Device(dev.id, dev.issued, True)
            token = make_token(dev.id, dev.issued, True, _secret())
        if token:
            request.environ[_ENV_KEY] = dev
            response.set_cookie(COOKIE, token, max_age=COOKIE_MAX_AGE, path="/", httponly=True,
                                secure=bool(current_app.config.get("SESSION_COOKIE_SECURE")), samesite="Lax")
            response.headers[HEADER] = token
        if account and dev.known:
            note_sighting(dev.id, request.remote_addr, account, request.headers.get("User-Agent"))
    except Exception as e:                 # never break a response over this
        try:
            from extensions import app_log
            app_log.warning("device_id: could not apply the device token: %s", e)
        except Exception:
            pass
    return response


_sightings_lock = threading.Lock()
_sightings_last = {}


def note_sighting(device_id, ip, account, user_agent, now=None):
    """Record (throttled) that a signed-in device used this address. Returns
    True when a write was queued."""
    if not device_id or not ip:
        return False
    now = time.time() if now is None else now
    key = (device_id, ip, account)
    with _sightings_lock:
        if now - _sightings_last.get(key, 0) < SIGHTING_INTERVAL:
            return False
        if len(_sightings_last) >= _SIGHTING_CACHE_MAX:
            _sightings_last.clear()
        _sightings_last[key] = now
    from utils.async_writer import enqueue_write
    enqueue_write(_write_sighting, device_id, ip[:45], (account or "")[:150], (user_agent or "")[:200])
    return True


def _write_sighting(device_id, ip, account, user_agent):
    from database import get_db_connection
    db = get_db_connection()
    cur = db.cursor()
    try:
        cur.execute(
            "INSERT INTO public.device_sightings (device_id, ip, account, user_agent) VALUES (%s,%s,%s,%s) "
            "ON CONFLICT (device_id, ip) DO UPDATE SET account=EXCLUDED.account, "
            "user_agent=EXCLUDED.user_agent, last_seen=CURRENT_TIMESTAMP",
            (device_id, ip, account, user_agent),
        )
        db.commit()
    finally:
        cur.close()
        db.close()


def shared_min_accounts():
    """How many different signed-in accounts make an address "shared" (an
    office, a campus): SHARED_IP_MIN_ACCOUNTS, default 2. One account alone
    could be an attacker who signed up to protect their own address."""
    import os
    try:
        return max(1, int(os.environ.get("SHARED_IP_MIN_ACCOUNTS", "2")))
    except ValueError:
        return 2


def shared_days():
    """How far back a sighting counts: SHARED_IP_DAYS, default 30."""
    import os
    try:
        return max(1, min(365, int(os.environ.get("SHARED_IP_DAYS", "30"))))
    except ValueError:
        return 30


def shared_addresses(cur):
    """Addresses that at least shared_min_accounts() different signed-in
    accounts used in the last shared_days() days, normalised
    (ipaddress.ip_address text). An empty set when the table is missing."""
    import ipaddress
    cur.execute("SELECT to_regclass('public.device_sightings')")
    if cur.fetchone()[0] is None:
        return set()
    cur.execute("SELECT ip FROM public.device_sightings "
                "WHERE last_seen > NOW() - make_interval(days => %s) "
                "GROUP BY ip HAVING COUNT(DISTINCT account) >= %s",
                (shared_days(), shared_min_accounts()))
    out = set()
    for (ip,) in cur.fetchall():
        try:
            out.add(str(ipaddress.ip_address(ip)))
        except ValueError:
            continue
    return out


def forget_cached_sightings():
    """Tests: let the next sighting write go through at once."""
    with _sightings_lock:
        _sightings_last.clear()
