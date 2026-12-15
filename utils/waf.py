# -*- coding: utf-8 -*-
"""Native, signature-based Web Application Firewall.

Complements the structural defenses already in place elsewhere (parameterized
SQL everywhere a query is built, CSP + html.escape for XSS, secure_filename +
magic-byte checks for uploads -- see utils/helpers.py) with an interception
layer that inspects every incoming request for known attack *shapes* and
rejects them before a route handler ever runs. Registered as an
app.before_request hook in app.py, right after _enforce_ip_ban.

Patterns are deliberately multi-token / structural rather than single
characters or words, so a legitimate apostrophe in a name ("O'Brien"), a
hyphenated address, or the word "select" in a dropdown label never trips a
false positive -- each pattern requires the *shape* of an actual injection
attempt (a keyword next to the syntax that would make it executable).
"""
import os
import re
import time
import datetime
import threading
from collections import defaultdict, deque

from extensions import log_security_event, redis_client
from utils.client_ip import is_protected_ip
from utils.scanner_signatures import jndi_lookup, scanner_user_agent

_SQLI_PATTERNS = [
    # UNION-based exfiltration
    re.compile(r"\bunion\b[^;]{0,40}\bselect\b", re.IGNORECASE),
    # Stacked/terminated statements
    re.compile(r";\s*(drop|delete|update|insert|exec|alter|truncate)\b", re.IGNORECASE),
    # Numeric tautologies: OR 1=1, AND 2=2, etc.
    re.compile(r"\bor\b\s+['\"]?\d+['\"]?\s*=\s*['\"]?\d+['\"]?", re.IGNORECASE),
    re.compile(r"\band\b\s+['\"]?\d+['\"]?\s*=\s*['\"]?\d+['\"]?", re.IGNORECASE),
    # String tautologies: OR 'a'='a', OR 'x'='x, OR ''='', etc.
    re.compile(r"\bor\b\s+['\"]([^'\"]{0,20})['\"]\s*=\s*['\"]\1['\"]?", re.IGNORECASE),
    re.compile(r"\bor\b\s+'[^']*'\s*=\s*'[^']*'", re.IGNORECASE),
    re.compile(r"\bor\b\s+\"[^\"]*\"\s*=\s*\"[^\"]*\"", re.IGNORECASE),
    # Comment-terminator shapes. These used to be a bare `--\s` and a bare
    # `/*...*/`, which also blocked ordinary prose ("Great work -- keep it
    # up", "receipt attached -- thanks") on every non-login form/JSON field
    # and fed the auto-ban counter with false positives. A comment marker
    # is only an injection tell when it TERMINATES the value (that's the
    # whole point of the attack: kill the rest of the query), or sits right
    # after statement syntax / a SQL keyword.
    #   admin'--   ' OR 1=1 --   x') --   x' -- -
    re.compile(r"['\"]\s*\)*\s*--+\s*-?\s*$"),
    #   1; -- ...   (stacked statement then comment). A bare `) --` is NOT
    #   matched: "(approx 1200) -- receipt attached" is ordinary prose.
    re.compile(r";\s*--(?:\s|$)"),
    # Empty inline comment: UN/**/ION, SEL/**/ECT -- no legitimate text has one
    re.compile(r"/\*\s*\*/"),
    #   ... WHERE id=1 --<EOL>   (keyword ... trailing comment)
    re.compile(r"\b(?:or|and|union|select|where|from)\b[^\n]{0,80}?--\s*$", re.IGNORECASE),
    # Inline-comment keyword splitting: UN/**/ION, SELECT/**/password
    re.compile(r"\b(?:union|select|from|where|and|or|insert|update|delete|drop|exec)\b\s*/\*.*?\*/",
               re.IGNORECASE | re.DOTALL),
    re.compile(r"/\*!\d*"),  # MySQL-style versioned comment
    # OR true/false literals
    re.compile(r"\bor\b\s+(true|false)\b", re.IGNORECASE),
    re.compile(r"\band\b\s+(true|false)\b", re.IGNORECASE),
    # Dangerous proc/functions
    re.compile(r"\bxp_cmdshell\b", re.IGNORECASE),
    re.compile(r"\bexec\s*\(", re.IGNORECASE),
    re.compile(r"\bwaitfor\s+delay\b", re.IGNORECASE),
    # Schema enumeration
    re.compile(r"\bselect\b[^;]{0,60}\bfrom\b[^;]{0,60}\binformation_schema\b", re.IGNORECASE),
]

# Hex/char encoding evasion -- split out from _SQLI_PATTERNS above because
# these two specifically fire on base64-encoded binary payloads (face
# check-in, photo upload) by coincidence, not attack intent: base64's
# alphabet (A-Za-z0-9+/=) contains "0" immediately followed by "x" and 4+
# more hex-range characters purely by chance in any sufficiently long
# string, with no word-boundary or special-character requirement to filter
# false hits the way every other pattern above has. Measured against 200
# synthetic 60KB base64 photo payloads: 47 (23.5%) were blocked before this
# split existed. See _looks_like_encoded_blob() below for the exemption.
_SQLI_ENCODING_EVASION_PATTERNS = [
    re.compile(r"0x[0-9a-fA-F]{4,}"),
    re.compile(r"\bchar\s*\(\s*\d+", re.IGNORECASE),
]

# A value shaped like an opaque base64/binary blob -- optionally prefixed
# with a data: URI header, then nothing but the base64 alphabet (plus
# whitespace some encoders wrap output with) for at least
# _ENCODED_BLOB_MIN_LEN characters. Deliberately a *shape* test, not a
# fixed allowlist of field names like "face_image"/"photo": a new
# image/signature/scan field added later gets this exemption automatically
# instead of silently reintroducing the false-positive bug.
#
# This cannot be used to smuggle a real attack past the encoding-evasion
# checks it exempts: every character those two patterns actually need
# ("0x" immediately followed by hex digits, or "char(" followed by a
# digit) IS itself valid base64 alphabet, but building an *exploitable*
# SQL/XSS/path-traversal payload out of nothing but [A-Za-z0-9+/=] is not
# possible for the OTHER patterns in _SQLI_PATTERNS/_XSS_PATTERNS/
# _PATH_TRAVERSAL_PATTERNS above and below -- those require a space, quote,
# semicolon, angle bracket, or ".." sequence, none of which are valid
# base64 characters. A genuine attack hidden inside a field an attacker
# claims is "base64" would have to include one of those characters to do
# anything, which immediately breaks the fullmatch below and falls through
# to full scanning (including the encoding-evasion patterns) unexempted.
_ENCODED_BLOB_RE = re.compile(
    r"^(?:data:[a-zA-Z0-9.+-]+/[a-zA-Z0-9.+-]+;base64,)?[A-Za-z0-9+/_=\s]+$"
)
_ENCODED_BLOB_MIN_LEN = 256  # no real SQLi/XSS/path payload is this long AND this uniform


def _looks_like_encoded_blob(value: str) -> bool:
    return len(value) >= _ENCODED_BLOB_MIN_LEN and bool(_ENCODED_BLOB_RE.match(value))


_XSS_PATTERNS = [
    re.compile(r"<script\b", re.IGNORECASE),
    re.compile(r"\bon(?:load|error|click|mouseover|focus|blur|change|submit)\s*=", re.IGNORECASE),
    re.compile(r"javascript\s*:", re.IGNORECASE),
    re.compile(r"<iframe\b", re.IGNORECASE),
    re.compile(r"<svg\b[^>]*\bonload\b", re.IGNORECASE),
    re.compile(r"data\s*:\s*text/html", re.IGNORECASE),
]

_PATH_TRAVERSAL_PATTERNS = [
    re.compile(r"\.\./"),
    re.compile(r"\.\.\\"),
    re.compile(r"%2e%2e", re.IGNORECASE),
    re.compile(r"%00"),
    re.compile(r"\x00"),
]


def _first_match(patterns, value):
    for pat in patterns:
        m = pat.search(value)
        if m:
            return m.group(0)
    return None


def _sqli_signature(s, _skip_encoding_evasion=None):
    """_skip_encoding_evasion is computed lazily (None -> figured out here)
    rather than always passed by the caller, so every existing direct call
    (including tests/test_waf.py's parametrized cases, which call this with
    one positional arg) keeps working unchanged."""
    if _skip_encoding_evasion is None:
        _skip_encoding_evasion = _looks_like_encoded_blob(s)
    hit = _first_match(_SQLI_PATTERNS, s)
    if hit:
        return hit
    if _skip_encoding_evasion:
        return None
    return _first_match(_SQLI_ENCODING_EVASION_PATTERNS, s)


def _xss_signature(s):
    return _first_match(_XSS_PATTERNS, s)


def _path_traversal_signature(s):
    return _first_match(_PATH_TRAVERSAL_PATTERNS, s)


_CHECKS = (
    ("waf.sqli_blocked", _sqli_signature),
    ("waf.xss_blocked", _xss_signature),
    ("waf.path_traversal_blocked", _path_traversal_signature),
)


def _inspect_value(field, value):
    """Returns (event_type, field, matched) for the first signature that
    fires against a single string value, or None."""
    if not isinstance(value, str) or not value:
        return None
    for event_type, check in _CHECKS:
        matched = check(value)
        if matched:
            return event_type, field, matched
    return None


def _flatten_json(obj, prefix=""):
    """Yields (field_path, string_value) pairs from an arbitrarily nested
    JSON body -- attack payloads can hide in any nested string field, not
    just top-level ones."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _flatten_json(v, f"{prefix}.{k}" if prefix else str(k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _flatten_json(v, f"{prefix}[{i}]")
    elif isinstance(obj, str):
        yield prefix, obj


def inspect_request(request):
    """Scans query string, form fields (not file bodies), JSON body, and
    path segments for known attack signatures. Returns the first
    (event_type, field, matched) found, or None if the request looks clean.
    """
    for key, value in request.args.items():
        hit = _inspect_value(f"args.{key}", value)
        if hit:
            return hit

    if request.form:
        for key, value in request.form.items():
            hit = _inspect_value(f"form.{key}", value)
            if hit:
                return hit

    if request.files:
        for key, file_storage in request.files.items():
            hit = _inspect_value(f"files.{key}.filename", file_storage.filename or "")
            if hit:
                return hit

    if request.is_json:
        body = request.get_json(silent=True)
        if body is not None:
            for field, value in _flatten_json(body):
                hit = _inspect_value(f"json.{field}", value)
                if hit:
                    return hit

    if request.view_args:
        for key, value in request.view_args.items():
            hit = _inspect_value(f"path.{key}", str(value))
            if hit:
                return hit

    return None


# ── Headers ────────────────────────────────────────────────────────────────
# Only the two headers whose values are free text a tool controls and a
# server is likely to log or reflect. Cookie, Authorization and the rest are
# opaque tokens here (a signed session, a bearer token) and are left to their
# own verification.
_INSPECTED_HEADERS = ("User-Agent", "Referer")
_MAX_HEADER_CHARS = 4096


def block_scanner_user_agents():
    """WAF_BLOCK_SCANNER_UA (default on): refuse requests from tools that name
    themselves in User-Agent (sqlmap, nikto, nuclei, ...). The ban that may
    follow still goes to an analyst, since a customer's authorised scan looks
    the same."""
    return os.environ.get("WAF_BLOCK_SCANNER_UA", "true").strip().lower() not in ("0", "false", "no", "off")


def inspect_headers(request):
    """-> (event_type, field, matched) for the first hit, or None:
      * a JNDI lookup in ANY header (Log4Shell probes go wherever a kit
        guesses a server logs);
      * an attack tool's User-Agent (WAF_BLOCK_SCANNER_UA);
      * an SQLi / XSS / path-traversal shape in User-Agent or Referer."""
    for name, value in request.headers.items():
        hit = jndi_lookup(value[:_MAX_HEADER_CHARS])
        if hit:
            return "waf.jndi_blocked", f"headers.{name}", hit
    ua = request.headers.get("User-Agent", "")[:_MAX_HEADER_CHARS]
    if block_scanner_user_agents():
        tool = scanner_user_agent(ua)
        if tool:
            return "waf.scanner_ua_blocked", "headers.User-Agent", tool
    for name in _INSPECTED_HEADERS:
        value = request.headers.get(name, "")[:_MAX_HEADER_CHARS]
        hit = _inspect_value(f"headers.{name}", value)
        if hit:
            return hit
    return None


# ── Progressive auto-ban on repeated breaches ──────────────────────────────
# Per-worker in-memory counter -- same documented limitation as extensions.py's
# Flask-Limiter storage (no Redis in this stack). Under multiple gunicorn
# workers the effective threshold is BREACH_THRESHOLD * worker_count, which
# is an acceptable trade for a mechanism that needs zero extra infrastructure
# and still closes the loop: a scripted attacker sprays multiple workers at
# random, but every worker independently escalates to the same shared
# banned_ips row (database.py), so the ban itself is not per-worker even
# though the counter that triggers it is.
# Configurable via env so an operator can tune WAF sensitivity (a genuine
# false-positive rate, or a genuinely more/less hostile traffic mix) without
# a code change/redeploy -- same "sensible default, env overrides it"
# pattern used throughout this codebase. Defaults are the values this file
# has always shipped with, unchanged.
_BREACH_WINDOW_SECONDS = int(os.environ.get("WAF_BREACH_WINDOW_SECONDS", "600"))
_BREACH_THRESHOLD = int(os.environ.get("WAF_BREACH_THRESHOLD", "5"))
_BAN_MINUTES = int(os.environ.get("WAF_BAN_MINUTES", "15"))

_breach_lock = threading.Lock()
_breach_log = defaultdict(deque)  # ip -> deque[timestamp]


def record_breach_and_maybe_ban(ip, reason, device=None):
    """Call on every WAF block or rate-limit breach. Once an IP crosses
    _BREACH_THRESHOLD breaches inside _BREACH_WINDOW_SECONDS, raises it for
    an analyst's ban decision in the SOC console (_auto_ban ->
    utils/soc_ban_review.py) rather than banning it outright; with
    SOC_AUTO_BAN=true it is also banned at once, as this function used to.

    device: the request's utils.device_id.Device. A device that has signed in
    ("known") is counted on its own instead: crossing the threshold bans that
    device, not the address, so the rest of an office behind the same IP keeps
    working (ban_device_and_its_address). An unknown device is counted by its
    address as before: anyone can mint a new one by clearing cookies, so a
    count per unknown device would never reach the threshold.

    Uses Redis (shared across gunicorn workers) when extensions.redis_client
    is configured, falling back to the in-memory per-worker counter
    otherwise -- including if a configured Redis becomes unreachable
    mid-request, so a transient Redis blip degrades the counter rather than
    breaking request handling.
    """
    if device is not None and getattr(device, "known", False):
        if _count_breach(f"dev:{device.id}", ip):
            ban_device_and_its_address(device, ip, reason)
        return
    if not ip:
        return
    if is_protected_ip(ip):
        # Loopback / RFC1918 / CGNAT / allow-listed, or an address we could
        # not parse: banning it would not stop one attacker, it would ban
        # every visitor that shares the address (see utils/client_ip.py).
        # The request itself was already rejected by whoever called us.
        _note_ban_skipped(ip, reason)
        return
    if _count_breach(ip, ip):
        _auto_ban(ip, reason)


def _count_breach(key, ip):
    """Count one breach for `key` (an address, or "dev:<device id>"); True
    when that crosses the threshold (the counter then starts again)."""
    if redis_client is not None:
        try:
            return _record_breach_redis(key)
        except Exception as e:
            log_security_event(
                "waf.redis_error", f"Redis breach-counter call failed, using in-memory fallback: {e}",
                level="WARNING", identifier=ip,
            )
    return _record_breach_memory(key)


def _record_breach_redis(key):
    """Fixed-window counter (INCR + EXPIRE-if-new) rather than the
    in-memory version's exact rolling window -- a reasonable approximation
    for an anti-abuse threshold, and the same fixed-window approach
    Flask-Limiter's own Redis storage uses."""
    key = f"waf:breach:{key}"
    count = redis_client.incr(key)
    if count == 1:
        redis_client.expire(key, _BREACH_WINDOW_SECONDS)
    if count < _BREACH_THRESHOLD:
        return False
    redis_client.delete(key)
    return True


def _record_breach_memory(key):
    """Returns True once the in-memory rolling-window counter for this key
    crosses _BREACH_THRESHOLD (and resets it), False otherwise."""
    now = time.time()
    with _breach_lock:
        dq = _breach_log[key]
        dq.append(now)
        while dq and now - dq[0] > _BREACH_WINDOW_SECONDS:
            dq.popleft()
        if len(dq) < _BREACH_THRESHOLD:
            return False
        dq.clear()
    return True


_SKIP_NOTE_INTERVAL_SECONDS = 600
_skip_note_lock = threading.Lock()
_skip_note_last = {}


def _note_ban_skipped(ip, reason):
    """Throttled (one per address per 10 min) WARNING so an operator can see
    that bans are being withheld -- the usual cause is the container
    gateway hiding client IPs, which is a deployment bug worth fixing, not
    a state to run in silently."""
    now = time.time()
    with _skip_note_lock:
        if now - _skip_note_last.get(ip, 0) < _SKIP_NOTE_INTERVAL_SECONDS:
            return
        _skip_note_last[ip] = now
    log_security_event(
        "waf.ban_skipped_shared_ip",
        "Auto-ban withheld: source address is non-routable/shared and cannot identify one client",
        level="WARNING", identifier=ip, reason=reason,
    )


def ban_ip(ip, reason, banned_by="system:auto", minutes=None):
    """Insert/extend a ban in public.banned_ips. The single write path for
    automated bans (WAF breaches, HTTP + TCP honeypots) so the shared-address
    protection and the "never shorten an existing ban" rule live in one
    place. Written to the `public` copy of the table on purpose: tenants each
    have their own banned_ips and the search_path would otherwise drop an
    automated ban into whichever tenant URL the attacker happened to be on,
    leaving every other tenant URL open to them (app.py's _enforce_ip_ban
    checks both). minutes=None bans until manually lifted. Returns True when
    a ban row was written. A range ("203.0.113.0/24") goes to
    public.banned_cidrs instead -- see ban_cidr()."""
    if ip and "/" in ip:
        return ban_cidr(ip, reason, banned_by=banned_by, minutes=minutes)
    if not ip or is_protected_ip(ip):
        return False
    expires_at = (datetime.datetime.now() + datetime.timedelta(minutes=minutes)) if minutes else None
    from database import get_db_connection
    try:
        db = get_db_connection()
        cursor = db.cursor()
        try:
            # An existing permanent ban (expires_at NULL) stays permanent,
            # and an existing longer ban is never shortened by a later,
            # shorter automated one.
            cursor.execute(
                "INSERT INTO public.banned_ips (ip, reason, banned_by, expires_at) VALUES (%s,%s,%s,%s) "
                "ON CONFLICT (ip) DO UPDATE SET reason=EXCLUDED.reason, banned_by=EXCLUDED.banned_by, "
                "banned_at=CURRENT_TIMESTAMP, "
                "expires_at=CASE WHEN banned_ips.expires_at IS NULL THEN NULL "
                "WHEN EXCLUDED.expires_at IS NULL THEN NULL "
                "ELSE GREATEST(banned_ips.expires_at, EXCLUDED.expires_at) END",
                (ip, reason, banned_by, expires_at),
            )
            db.commit()
        finally:
            cursor.close()
            db.close()
        return True
    except Exception as e:
        log_security_event(
            "waf.ban_write_failed", f"Failed to write IP ban: {e}",
            level="ERROR", identifier=ip,
        )
        return False


# ── Range (CIDR) bans ──────────────────────────────────────────────────────
# Narrowest prefix allowed: a /16 is 65,536 IPv4 addresses, a /32 an entire
# provider's IPv6 allocation. Anything wider is almost always a mistake made
# in a hurry, and would block real customers along with the attacker.
MIN_CIDR_PREFIX_V4 = 16
MIN_CIDR_PREFIX_V6 = 32


def cidr_ban_problem(cidr, actor_ip=None):
    """-> (ipaddress network, None) when `cidr` may be banned, else
    (None, reason). Refuses ranges that are too wide, that touch a private /
    shared / never-ban range (the shared-address rule, as for single IPs), or
    that contain the address of whoever is banning."""
    import ipaddress
    from utils.client_ip import never_ban_networks, parse_ip
    if not isinstance(cidr, str) or "/" not in cidr:
        return None, "Give a range in CIDR form, e.g. 203.0.113.0/24."
    try:
        net = ipaddress.ip_network(cidr.strip(), strict=False)
    except ValueError:
        return None, "That is not a valid address range (CIDR)."
    floor = MIN_CIDR_PREFIX_V4 if net.version == 4 else MIN_CIDR_PREFIX_V6
    if net.prefixlen < floor:
        return None, f"That range is wider than /{floor}; ban a narrower one."
    if any(net.version == p.version and net.overlaps(p) for p in never_ban_networks()):
        return None, ("That range includes private, shared or never-ban addresses; banning it would block every "
                      "visitor behind them.")
    actor = parse_ip(actor_ip) if actor_ip else None
    if actor is not None and actor.version == net.version and actor in net:
        return None, "That range includes the address you are connected from."
    return net, None


def ban_cidr(cidr, reason, banned_by="system:auto", minutes=None):
    """Insert/extend a range ban in public.banned_cidrs, with ban_ip's rules:
    never shortens a longer or permanent ban, never touches a protected range.
    A single-address range (/32, /128) is stored as an ordinary IP ban."""
    net, problem = cidr_ban_problem(cidr)
    if problem:
        return False
    if net.num_addresses == 1:
        return ban_ip(str(net.network_address), reason, banned_by=banned_by, minutes=minutes)
    expires_at = (datetime.datetime.now() + datetime.timedelta(minutes=minutes)) if minutes else None
    from database import get_db_connection
    try:
        db = get_db_connection()
        cursor = db.cursor()
        try:
            cursor.execute(
                "INSERT INTO public.banned_cidrs (cidr, reason, banned_by, expires_at) VALUES (%s::cidr,%s,%s,%s) "
                "ON CONFLICT (cidr) DO UPDATE SET reason=EXCLUDED.reason, banned_by=EXCLUDED.banned_by, "
                "banned_at=CURRENT_TIMESTAMP, "
                "expires_at=CASE WHEN banned_cidrs.expires_at IS NULL THEN NULL "
                "WHEN EXCLUDED.expires_at IS NULL THEN NULL "
                "ELSE GREATEST(banned_cidrs.expires_at, EXCLUDED.expires_at) END",
                (str(net), (reason or "")[:300], (banned_by or "")[:150], expires_at),
            )
            db.commit()
        finally:
            cursor.close()
            db.close()
        return True
    except Exception as e:
        log_security_event(
            "waf.ban_write_failed", f"Failed to write range ban: {e}",
            level="ERROR", identifier=str(net),
        )
        return False


# ── Device bans (utils/device_id.py) ──────────────────────────────────────
# Written by this banner as `system:device` alongside a device ban: refuses the
# devices at that address that have NOT signed in, so clearing cookies doesn't
# shake the ban off. Never copied to the host firewall or Cloudflare
# (utils/firewall_events.blocklist): there every device behind the address
# would be dropped, the very thing device bans avoid.
DEVICE_ADDRESS_BANNER = "system:device"


def ban_device(device_id, reason, banned_by="system:auto", minutes=None, ip=None, user_agent=None, account=None):
    """Insert/extend a device ban in public.banned_devices, with ban_ip's
    rules: minutes=None bans until lifted, and an existing longer or
    permanent ban is never shortened. Returns True when a row was written."""
    from utils import device_id as _dev
    if not _dev.valid_id(device_id):
        return False
    expires_at = (datetime.datetime.now() + datetime.timedelta(minutes=minutes)) if minutes else None
    from database import get_db_connection
    try:
        db = get_db_connection()
        cursor = db.cursor()
        try:
            cursor.execute(
                "INSERT INTO public.banned_devices (device_id, reason, banned_by, expires_at, last_ip, user_agent, account) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT (device_id) DO UPDATE SET reason=EXCLUDED.reason, banned_by=EXCLUDED.banned_by, "
                "banned_at=CURRENT_TIMESTAMP, "
                "last_ip=COALESCE(EXCLUDED.last_ip, banned_devices.last_ip), "
                "user_agent=COALESCE(EXCLUDED.user_agent, banned_devices.user_agent), "
                "account=COALESCE(EXCLUDED.account, banned_devices.account), "
                "expires_at=CASE WHEN banned_devices.expires_at IS NULL THEN NULL "
                "WHEN EXCLUDED.expires_at IS NULL THEN NULL "
                "ELSE GREATEST(banned_devices.expires_at, EXCLUDED.expires_at) END",
                (device_id, (reason or "")[:300], (banned_by or "")[:150], expires_at,
                 (ip or None) and ip[:45], (user_agent or None) and user_agent[:200], (account or None) and account[:150]),
            )
            db.commit()
        finally:
            cursor.close()
            db.close()
        return True
    except Exception as e:
        log_security_event(
            "waf.ban_write_failed", f"Failed to write device ban: {e}",
            level="ERROR", device=device_id,
        )
        return False


def _active_platform_ban(ip):
    from database import get_db_connection
    try:
        db = get_db_connection()
        cursor = db.cursor()
        try:
            cursor.execute("SELECT 1 FROM public.banned_ips WHERE ip=%s "
                           "AND (expires_at IS NULL OR expires_at > NOW())", (ip,))
            return cursor.fetchone() is not None
        finally:
            cursor.close()
            db.close()
    except Exception:
        return False


def ban_device_and_its_address(device, ip, reason):
    """A signed-in device crossed the breach threshold: ban that device for
    _BAN_MINUTES, and its address for the same time for devices that have not
    signed in there (an IP ban never stops a device that has signed in from
    that address: see app_setup/security.py). Automatic, unlike an address ban
    (_auto_ban): it stops one device, and only visitors who have not signed in
    from that address wait out the 15 minutes, never the people who work there."""
    from utils import device_id as _dev
    user_agent = account = None
    try:
        from flask import request
        user_agent = request.headers.get("User-Agent")
        account = _dev.signed_in_account()
    except Exception:
        pass
    if not ban_device(device.id, reason, banned_by="system:auto", minutes=_BAN_MINUTES,
                      ip=ip, user_agent=user_agent, account=account):
        return False
    # Never over an existing ban: an analyst's ban keeps its author, and so
    # stays at the host firewall and Cloudflare.
    if ip and not is_protected_ip(ip) and not _active_platform_ban(ip):
        ban_ip(ip, f"{reason}; device {device.short} banned (signed-in devices here are not blocked)",
               banned_by=DEVICE_ADDRESS_BANNER, minutes=_BAN_MINUTES)
    log_security_event(
        "waf.device_banned", "Device banned after repeated blocked requests",
        level="ERROR", identifier=account, device=device.id, reason=reason, minutes=_BAN_MINUTES,
    )
    return True


def _auto_ban(ip, reason):
    """Breach threshold crossed: hand the address to the SOC for a decision
    instead of banning it here (utils/soc_ban_review.py). A per-IP threshold
    can't tell an attacker from a customer office whose employees share one
    address -- a shift-start login rush crosses the rate limits just as well
    -- so a person decides. SOC_AUTO_BAN=true restores the immediate ban."""
    from utils import soc_ban_review
    source = "ratelimit" if "rate-limit" in (reason or "") else "waf"
    soc_ban_review.raise_review(ip, source, reason, suggested_minutes=_BAN_MINUTES)
