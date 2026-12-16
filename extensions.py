"""Shared Flask extensions — imported by blueprints to avoid circular imports."""
import os
import json
import logging
import re
import sys
import secrets
import warnings
from flask import Flask
from flask_cors import CORS
from flask_limiter import Limiter
from utils.client_ip import rate_limit_key
from pythonjsonlogger import jsonlogger
import redis as _redis_lib
from urllib.parse import quote as _urlquote

# ── Logging ──────────────────────────────────────────────────────────────────
_log_handler = logging.StreamHandler(sys.stdout)
_log_handler.setFormatter(jsonlogger.JsonFormatter(
    fmt="%(asctime)s %(levelname)s %(module)s %(message)s",
    rename_fields={"asctime": "time", "levelname": "level"},
))
app_log = logging.getLogger("attendance")
if not app_log.handlers:
    app_log.addHandler(_log_handler)
app_log.setLevel(logging.INFO)
app_log.propagate = False

# ── Request IDs ──────────────────────────────────────────────────────────────
# Every request gets an ID (see _assign_request_id below). It is added to each
# JSON log line written while that request runs, to the security events it
# records (extra_json.request_id, shown in the SOC console's event detail) and
# to the X-Request-ID response header, so one request can be followed from a
# browser or support ticket to the logs and the SOC console.
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{8,64}$")


def current_request_id():
    """The ID of the request being handled, or None outside a request."""
    try:
        from flask import g as _g, has_request_context
        if has_request_context():
            return getattr(_g, "request_id", None)
    except Exception:
        return None  # a log call must never fail because of the request ID
    return None


class _RequestIdLogFilter(logging.Filter):
    def filter(self, record):
        rid = current_request_id()
        if rid and not hasattr(record, "request_id"):
            record.request_id = rid
        return True


_log_handler.addFilter(_RequestIdLogFilter())

# ── Structured security-event logging ──────────────────────────────────────
# Distinct from routine app_log.info/warning/error calls: every event logged
# here is tagged security_event=true with a short event_type slug (e.g.
# "auth.failure", "access.denied", "validation.failure"), so a log
# pipeline/SIEM can filter and alert on these without regex-parsing
# free-text messages.
#
# Log injection note: JsonFormatter renders each call as one JSON object —
# control characters (newlines, quotes) inside any field value are escaped
# by the JSON encoder, so attacker-controlled data can't split a line into
# a second forged record the way it could against a naive plain-text
# logger. Even so, always pass variable/attacker-controlled data as `extra`
# fields rather than interpolating it into `message` itself — keeping the
# message a fixed, code-controlled string means a hostile value can never
# be mistaken for log-formatting content by anything downstream that
# treats `message` as free text, independent of the JSON-encoding safety
# net.
_SECURITY_LOG_LEVELS = {
    "INFO": logging.INFO,
    "WARN": logging.WARNING,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
}

# Python's LogRecord already owns these attribute names — passing any of
# them through `extra=` raises KeyError("Attempt to overwrite ... in
# LogRecord") and crashes the *caller*, not just the log call. Discovered
# the hard way: utils/helpers.py's upload validators passed filename=...,
# which collided with LogRecord's own `filename` (the source .py file of
# the log call site) and turned every rejected upload into a 500 instead
# of a clean error message. Fixed at those call sites, but also guarded
# here so no future caller can reintroduce the same crash with a
# differently-named collision (module, process, thread, ...).
_LOGRECORD_RESERVED = frozenset({
    "name", "msg", "args", "levelname", "levelno", "pathname", "filename",
    "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName",
    "created", "msecs", "relativeCreated", "thread", "threadName",
    "processName", "process", "message", "asctime",
})


def log_security_event(event_type: str, message: str, level: str = "WARNING", **fields):
    """Emit a structured security-relevant log event.

    event_type: short dotted slug identifying the event class — the thing a
    SIEM rule filters on (e.g. "auth.failure", "access.denied").
    fields: structured context (identifier, reason, ...) merged into the
    JSON record. Never put attacker-controlled values into `message` —
    pass them as fields instead. Field names colliding with a reserved
    LogRecord attribute (see _LOGRECORD_RESERVED) are auto-prefixed with
    `field_` rather than raising — pick a different name at the call site
    when you see one show up prefixed like that in the logs.
    """
    try:
        from flask import request as _req
        ip, path, method = _req.remote_addr, _req.path, _req.method
    except Exception:
        ip = path = method = None
    # An event raised on a reset / app sign-in / offer-letter page would
    # otherwise store that link's one-time token with it (security review
    # 2026-12-15); same rules as the access logs.
    from utils.log_redaction import redact_url
    path = redact_url(path)
    safe_fields = {
        (f"field_{k}" if k in _LOGRECORD_RESERVED else k): v
        for k, v in fields.items()
    }
    app_log.log(
        _SECURITY_LOG_LEVELS.get(level.upper(), logging.WARNING),
        message,
        extra={"security_event": True, "event_type": event_type,
               "ip": ip, "path": path, "method": method, **safe_fields},
    )
    # ERROR/CRITICAL security events get a real-time webhook alert on top
    # of the log line — lockouts, malware detections, injection-shaped
    # input, privilege-escalation attempts, and honeypot trap hits
    # (blueprints/honeypot_routes.py logs those at CRITICAL specifically
    # so they're never mistaken for a routine application error). INFO/
    # WARNING stay log-only; paging a human for every anonymous 401 would
    # make the channel worth ignoring. Lazy import: utils/alerts.py
    # imports app_log from this module, so importing it at module load
    # time here would be circular.
    upper_level = level.upper()
    if upper_level in ("ERROR", "CRITICAL"):
        from utils.alerts import send_security_alert
        # Merge rather than pass ip=/path=/method= alongside **fields: a
        # caller that supplies its own ip/path/method (the HTTP honeypot
        # does) used to hit "got multiple values for keyword argument 'ip'"
        # here -- an exception raised from the logging call itself, which
        # turned every honeypot trap hit into a 500 before it could ban or
        # alert. An explicit caller value wins over the request-derived one.
        send_security_alert(event_type, message, level=upper_level,
                            **{"ip": ip, "path": path, "method": method, **fields})

    # Every event (not just ERROR) also lands in the security_events table,
    # queryable by the SOC dashboard — the log stream above is for
    # tail/grep/SIEM ingestion, this is for "a SOC analyst opens a page and
    # sees recent events" without needing log-file access. Async via the
    # same background-writer queue as session-risk/lockout writes, so a
    # burst of events (e.g. a brute-force flood) can't add DB-write latency
    # to the request thread that's already under load. Lazy import for the
    # same circularity reason as utils.alerts above: utils/async_writer.py
    # imports app_log from this module.
    from utils.async_writer import enqueue_write
    tenant = _request_tenant()
    extra = {k: v for k, v in fields.items() if k != "identifier"}
    if tenant and "tenant" not in extra:
        extra["tenant"] = tenant        # in extra_json too: that column is hash-chained
    request_id = current_request_id()
    if request_id and "request_id" not in extra:
        extra["request_id"] = request_id
    if "device" not in extra:
        # The device next to the network address (utils/device_id.py), so the
        # SOC can tell apart the people behind one office IP.
        from utils.device_id import current as _current_device
        _dev = _current_device()
        if _dev is not None:
            extra["device"] = _dev.id
            extra["device_signed_in"] = _dev.known
    enqueue_write(_persist_security_event, event_type, level.upper(), message,
                  fields.get("identifier"), ip, path, method, extra, tenant)


def _request_tenant():
    """The company this request ran as, by URL slug, or None. The recorded path
    cannot say: utils/tenant_routing.py moves the /<company>/ prefix into
    SCRIPT_NAME before the app sees it. Taken from what the app itself resolved
    -- the middleware's slug, or app_setup/tenant.py's / the sign-in's g.tenant_slug
    -- never straight from the session, which a platform page (the SOC console)
    may share with a company login."""
    try:
        from flask import g as _g, has_request_context, request as _req
        if not has_request_context():
            return None
        slug = _req.environ.get("hrz.tenant_slug") or getattr(_g, "tenant_slug", None)
    except Exception:
        return None
    slug = str(slug).strip().lower()[:100] if slug else ""
    return slug or None


def _persist_security_event(event_type, level, message, identifier, ip, path, method, extra_fields, tenant=None):
    """Runs on the background writer thread only — see utils/async_writer.py.
    Never let a persistence failure here affect the caller; log_security_event
    has already done its real job (the log line + any webhook) by the time
    this runs.

    Always public.security_events, whichever company the request belonged to
    (the `tenant` column says which): the SOC console and utils/detections.py
    read it there. Opened explicitly because utils/async_writer.py now runs
    queued writes with the queuing request's company schema."""
    from database import get_tenant_db
    try:
        db = get_tenant_db("public")
        cur = db.cursor()
        try:
            cur.execute(
                "INSERT INTO security_events (event_type, level, message, identifier, ip, path, method, extra_json, tenant) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (event_type[:80], level[:10], message[:500], identifier, ip, path, method,
                 json.dumps(extra_fields, default=str)[:4000] if extra_fields else None, tenant),
            )
            db.commit()
        finally:
            cur.close()
            db.close()
    except Exception as e:
        app_log.error("Failed to persist security event to DB: %s", e)


_MIN_SECRET_KEY_LENGTH = 32
# Lower-cased, separators stripped: catches your_secret_key_here,
# your-super-secret-key-here, CHANGE-ME, etc. however they're punctuated.
_PLACEHOLDER_SECRET_KEY_MARKERS = ("yoursecret", "yoursuper", "secretkeyhere", "changeme", "replaceme", "placeholder")


def _weak_secret_key_reason(key):
    """None if `key` looks like a real secret, else a short reason phrase."""
    squashed = "".join(ch for ch in key.lower() if ch.isalnum())
    if any(marker in squashed for marker in _PLACEHOLDER_SECRET_KEY_MARKERS):
        return "is a placeholder value"
    if len(key) < _MIN_SECRET_KEY_LENGTH:
        return f"is shorter than {_MIN_SECRET_KEY_LENGTH} characters"
    return None


def check_secret_key_configured(app_env, secret_key_env_value, logger=None):
    """Pure-ish (env values passed in, not read internally) so this can be
    unit-tested directly without reloading this module or its side effects
    -- see tests/test_production_safety_checks.py, and
    check_production_safety() below for the same pattern.

    The persisted-local-file fallback below (env var → persisted local file
    → generated once) is fine for local dev (same box, same disk, across
    restarts) but actively dangerous outside it: a container
    redeploy/replacement normally gets a fresh filesystem, so every deploy
    would silently generate a NEW secret key -- invalidating every session
    and CSRF token in flight with no error, no warning, just a wave of
    logged-out users. Worse, if two app processes ever start with different
    filesystems (e.g. mid-rollout on two hosts) before either writes the
    file, they'd sign with two different keys and reject each other's
    sessions. Fail hard instead -- same fail-secure posture as
    utils/razorpay_utils.py's module-level checks.

    "Set" also has to mean "set to a real secret": a value copied from
    .env.example (your_secret_key_here) or a deploy write-up, or anything
    too short to resist offline guessing against a captured session
    cookie, would let anyone forge sessions and CSRF tokens. Those are
    refused too, outside development."""
    logger = logger or app_log
    if app_env == "development":
        return
    key = (secret_key_env_value or "").strip()
    if key:
        weak_reason = _weak_secret_key_reason(key)
        if weak_reason is None:
            return
        logger.critical(
            "FATAL: APP_ENV=%s but SECRET_KEY %s -- refusing to start. Generate one with: "
            "python -c \"import secrets; print(secrets.token_hex(32))\"",
            app_env, weak_reason,
        )
        raise RuntimeError(
            f"SECRET_KEY {weak_reason} -- refusing to start outside APP_ENV=development (fail-secure)."
        )
    logger.critical(
        "FATAL: APP_ENV=%s but SECRET_KEY is not set -- refusing to start rather than "
        "silently falling back to a locally-generated key that won't survive a "
        "redeploy. Set SECRET_KEY (see .env.example).",
        app_env,
    )
    raise RuntimeError(
        "SECRET_KEY is not set outside of APP_ENV=development -- refusing to start (fail-secure)."
    )


check_secret_key_configured(os.environ.get("APP_ENV", "production"), os.environ.get("SECRET_KEY", ""))


# Hosts that never leave the machine / compose network: TLS is optional there.
_LOCAL_DB_HOSTS = {"", "localhost", "127.0.0.1", "::1", "db"}
_SECURE_DB_SSLMODES = {"require", "verify-ca", "verify-full"}


def check_db_tls(app_env, db_host, sslmode, allow_plaintext=False, logger=None):
    """Outside development, a database reached over the network (RDS or any
    remote host) must use TLS: sslmode require / verify-ca / verify-full.
    The default "prefer" silently falls back to plaintext if TLS can't be
    negotiated, which would send every query -- and every decrypted-on-read
    value's ciphertext plus all plaintext columns -- over the wire in the
    clear. Local hosts (localhost, a unix socket path, the compose "db"
    service) are exempt. DB_ALLOW_PLAINTEXT=1 overrides, loudly."""
    logger = logger or app_log
    if app_env == "development":
        return
    host = (db_host or "").strip().lower()
    if host in _LOCAL_DB_HOSTS or host.startswith("/"):
        return
    mode = (sslmode or "prefer").strip().lower()
    if mode in _SECURE_DB_SSLMODES:
        if mode == "require":
            logger.warning("DB_SSLMODE=require encrypts the database connection but does not verify the "
                           "server certificate -- prefer verify-full with DB_SSLROOTCERT set to the RDS CA bundle.")
        return
    if allow_plaintext:
        logger.critical("DB_ALLOW_PLAINTEXT=1: connecting to remote database %s with DB_SSLMODE=%s -- "
                        "traffic may be unencrypted.", host, mode)
        return
    logger.critical(
        "FATAL: APP_ENV=%s, remote database %s, DB_SSLMODE=%s -- refusing to start without TLS to the "
        "database. Set DB_SSLMODE=verify-full and DB_SSLROOTCERT=<path to the RDS CA bundle> "
        "(or DB_SSLMODE=require).", app_env, host, mode)
    raise RuntimeError(
        f"DB_SSLMODE={mode} for remote database host -- refusing to start without TLS (fail-secure).")


check_db_tls(os.environ.get("APP_ENV", "production"), os.environ.get("DB_HOST", "localhost"),
             os.environ.get("DB_SSLMODE", "prefer"),
             os.environ.get("DB_ALLOW_PLAINTEXT", "").strip() == "1")


def check_app_url_configured(app_env, app_url_env_value, logger=None):
    """Pure-ish, same pattern as check_secret_key_configured() above.

    Password-reset, welcome and OAuth links in emails are built from APP_URL
    (utils/helpers.py's _safe_app_url()). Without it they fall back to the
    request's Host header, which the client controls: a forgot-password
    request sent with `Host: attacker.example` would mail the victim a
    genuine reset token on a link to the attacker's server. A boot-time
    warning was the only guard, so refuse to start instead, outside
    development."""
    logger = logger or app_log
    if app_env == "development":
        return
    url = (app_url_env_value or "").strip()
    if url.startswith(("https://", "http://")) and len(url.split("://", 1)[1].strip("/")) > 0:
        return
    logger.critical(
        "FATAL: APP_ENV=%s but APP_URL is %s -- refusing to start: emailed links (password "
        "reset, welcome, OAuth) would be built from the client-controlled Host header. "
        "Set APP_URL=https://yourdomain.com (see .env.example).",
        app_env, "not set" if not url else "not an absolute http(s) URL",
    )
    raise RuntimeError(
        "APP_URL is not set to an absolute http(s) URL outside APP_ENV=development -- refusing to start (fail-secure)."
    )


check_app_url_configured(os.environ.get("APP_ENV", "production"), os.environ.get("APP_URL", ""))


def check_redis_requirement(app_env, redis_configured, require_redis=None, logger=None):
    """Pure-ish (env values passed in, not read internally), same pattern as
    check_secret_key_configured() above -- unit-tested directly without
    reloading this module, see tests/test_production_safety_checks.py.

    Without REDIS_HOST, utils/waf.py's auto-ban breach counter and Flask-
    Limiter's rate limiter both fall back to their own per-worker in-memory
    storage -- a complete, working fallback, not a stub, but under N
    gunicorn workers each enforces independently, so the effective ban/rate
    threshold an attacker actually has to clear is N times the configured
    one. That used to be a boot-time warning only, regardless of intent --
    this makes it an explicit choice instead: REQUIRE_REDIS defaults to
    true in production (refuse to start without Redis, same fail-secure
    posture as check_secret_key_configured's SECRET_KEY check) and false
    everywhere else, but can be set either way to override the default --
    e.g. REQUIRE_REDIS=false for a deployment that deliberately runs a
    single gunicorn worker and has no need for a shared backend.

    require_redis: None (env var unset -- use the app_env-based default),
    or a "true"/"false"-shaped string (as read straight from os.environ),
    or an actual bool (for callers/tests that already parsed it).
    """
    logger = logger or app_log
    if isinstance(require_redis, str):
        effective_require = require_redis.strip().lower() not in ("false", "0", "no")
    elif require_redis is None:
        effective_require = (app_env == "production")
    else:
        effective_require = bool(require_redis)

    if redis_configured:
        return

    if effective_require:
        logger.critical(
            "FATAL: REDIS_HOST is not set -- refusing to start. Without a shared "
            "Redis backend, the WAF auto-ban breach counter and Flask-Limiter's "
            "rate limiter both fall back to per-worker in-memory storage, "
            "silently multiplying the effective ban/rate threshold by the "
            "gunicorn worker count. Set REDIS_HOST (and REDIS_PORT/REDIS_PASSWORD "
            "if needed), or set REQUIRE_REDIS=false to intentionally boot "
            "without Redis (e.g. a deliberate single-worker deployment)."
        )
        raise RuntimeError(
            "REDIS_HOST is not set and REQUIRE_REDIS is not false -- refusing to "
            "start (fail-secure). Set REDIS_HOST, or set REQUIRE_REDIS=false to "
            "opt out."
        )
    logger.warning(
        "REDIS_HOST is not set (REQUIRE_REDIS=false) -- booting anyway. The WAF "
        "auto-ban breach counter and the rate limiter will both run in "
        "per-worker, in-memory-only mode: fine for a single gunicorn worker, but "
        "under multiple workers each enforces independently, multiplying the "
        "effective ban/rate threshold by the worker count."
    )


check_redis_requirement(os.environ.get("APP_ENV", "production"),
                        bool(os.environ.get("REDIS_HOST", "").strip()),
                        require_redis=os.environ.get("REQUIRE_REDIS"))


# ── Flask app ─────────────────────────────────────────────────────────────────
app = Flask(__name__, template_folder="templates", static_folder="static")


# Registered here, before every other hook, so even the earliest log line of a
# request carries the ID; the after_request below runs last for the same reason.
@app.before_request
def _assign_request_id():
    """nginx sets X-Request-ID from its own $request_id (overwriting anything
    the client sent), so the access log and the app agree. A request that
    reaches the app without one, or with a malformed one, gets a new ID."""
    from flask import g as _g, request as _req
    incoming = _req.headers.get("X-Request-ID", "")
    _g.request_id = incoming if _REQUEST_ID_RE.match(incoming) else secrets.token_hex(16)


@app.after_request
def _send_request_id(response):
    request_id = current_request_id()
    if request_id:
        response.headers["X-Request-ID"] = request_id
    return response


# Without this, Werkzeug's send_file() defaults max_age to None, which makes
# it emit "Cache-Control: no-cache" on every static asset -- forcing the
# browser to round-trip a revalidation request to the server for every CSS/
# JS/font file (tabler-icons.min.css alone is ~200KB) on every single page
# navigation, even though nothing changed. This was the actual cause behind
# "clicking between sidebar modules feels slow": each full-page nav was
# re-fetching ~5-8 static assets from the server instead of the browser's
# own cache. 1 hour balances that against static/*.min.* having no
# cache-busting (hashed filenames or ?v= query params) -- a deploy that
# changes them takes up to this long to reach an already-open browser tab.
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 3600

# Secret key: env var → persisted local file (dev-only, see
# check_secret_key_configured() above) → generated once
_env_key = os.environ.get("SECRET_KEY", "").strip()
if _env_key:
    app.secret_key = _env_key
else:
    _key_file = os.path.join(os.path.dirname(__file__), "hashi", ".secret_key")
    if os.path.exists(_key_file):
        with open(_key_file) as _f:
            app.secret_key = _f.read().strip()
    else:
        app.secret_key = secrets.token_hex(32)
        os.makedirs(os.path.dirname(_key_file), exist_ok=True)
        with open(_key_file, "w") as _f:
            _f.write(app.secret_key)
        try:
            os.chmod(_key_file, 0o600)
        except Exception as exc:
            # Leaves the freshly-written secret-key file at whatever the
            # default umask permissions are (potentially group/world
            # readable) -- security-relevant enough to always report, not
            # just a cosmetic failure (Windows filesystems commonly hit
            # this since chmod's bit semantics don't map cleanly there).
            app_log.warning("Could not chmod %s to 0600: %s", _key_file, exc, exc_info=True)

app.config["SESSION_COOKIE_HTTPONLY"] = True   # blocks document.cookie read via injected/XSS'd JS
# Secure flag is always True — browsers exempt 127.0.0.1/localhost from the
# Secure requirement (RFC 6265bis §5.2.7), so local dev still works over
# plain HTTP while the flag is present for every environment. Leaving it
# False in dev caused scanners (including our own security_scan.py) to flag
# it as a gap because the Set-Cookie header never contains Secure locally.
app.config["SESSION_COOKIE_SECURE"] = True
# never attached to a cross-site request — closes CSRF via cookie-riding
app.config["SESSION_COOKIE_SAMESITE"] = "Strict"
app.config["SESSION_COOKIE_PATH"] = "/"    # explicit for clarity; Flask's own default, stated rather than implied
# "__Host-" prefix: browsers only accept this cookie if it is Secure, has
# Path=/ and NO Domain attribute, and only from this exact host. Host-only
# alone (below) stops the cookie being SENT to other subdomains, but a page
# on any other *.hrzest.com subdomain could still SET a Domain=hrzest.com
# cookie named "session" that the browser sends here (cookie tossing /
# session fixation). A subdomain cannot set a __Host- cookie at all.
# Renaming it logs every user out once, on the deploy that ships it.
app.config["SESSION_COOKIE_NAME"] = "__Host-session"
# SESSION_COOKIE_DOMAIN deliberately left unset: omitting it makes the
# cookie host-only (RFC 6265) — it's sent ONLY to this exact hostname, not
# to sibling subdomains. Setting an explicit Domain here would WIDEN scope
# (e.g. exposing it to every *.example.com subdomain), the opposite of a
# security "limit" despite Domain sounding like a restriction.
app.config["PERMANENT_SESSION_LIFETIME"] = 28800  # 8 hours absolute ceiling — utils/session_risk.py's kill switch and
# app.py's _enforce_idle_timeout handle inactivity separately

UPLOAD_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dataset")
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024  # 20 MB — guards direct access without nginx
if not os.path.exists(UPLOAD_FOLDER):
    os.makedirs(UPLOAD_FOLDER)

# ── CORS ──────────────────────────────────────────────────────────────────────
_raw_origins = os.environ.get("ALLOWED_ORIGINS", "").strip()
_app_env = os.environ.get("APP_ENV", "production")
if not _raw_origins:
    if _app_env != "development":
        app_log.critical(
            "ALLOWED_ORIGINS is not configured — CORS set to deny-all for /api/*. "
            "Set ALLOWED_ORIGINS=https://yourdomain.com in .env."
        )
        warnings.warn(
            "ALLOWED_ORIGINS is unset in production — CORS set to deny-all for /api/*.",
            stacklevel=1,
        )
    _allowed_origins = "*" if _app_env == "development" else []
elif _raw_origins == "*":
    if _app_env != "development":
        # CRITICAL (not just WARNING): the wildcard is ignored for CORS (see
        # _cors_origins below -- /api/* becomes same-origin only), but
        # WebAuthn still falls back to the request's Host for its RP ID, so
        # this needs fixing in .env rather than filtering out of the logs.
        app_log.critical(
            "ALLOWED_ORIGINS='*' is ignored for CORS in production (/api/* is "
            "same-origin only). Set it to your domain(s), e.g. https://hrzest.com."
        )
        warnings.warn("ALLOWED_ORIGINS='*' in production — ignored for CORS.", stacklevel=1)
    _allowed_origins = "*"
else:
    _allowed_origins = [o.strip() for o in _raw_origins.split(",") if o.strip()]


def _cors_origins(allowed_origins, app_env):
    """Origins /api/* may be read from cross-site, derived from ALLOWED_ORIGINS.

    Outside development, wildcards are dropped instead of honored: with
    origins="*" flask-cors answers every request with
    Access-Control-Allow-Origin: * -- or echoes back whatever Origin was sent
    -- so any website could read this API's unauthenticated responses
    (ZAP 10098, Cross-Domain Misconfiguration). Nothing legitimate needs
    that: the web UI calls /api/ from its own origin (CORS doesn't apply),
    and the mobile app is native React Native, which sends no browser
    Origin. Only explicitly listed https?:// origins survive.

    Kept separate from _allowed_origins, which utils/webauthn_utils.py also
    reads to pick the passkey RP ID -- changing that would invalidate
    already-registered passkeys."""
    if app_env == "development":
        return allowed_origins
    if allowed_origins == "*":
        return []
    return [o for o in allowed_origins
            if "*" not in o and o.lower().startswith(("https://", "http://"))]


_cors_allowed = _cors_origins(_allowed_origins, _app_env)
CORS(app, resources={r"/api/*": {"origins": _cors_allowed}})


# ── Production-safety startup checks ───────────────────────────────────────────
# Deliberately warn-loudly rather than refuse to boot: a hard crash on an
# already-running production deployment (e.g. this check shipping in a
# routine deploy) is a worse outage than a misconfigured-but-running app,
# and app_log.critical() above already writes to stdout unconditionally
# (see the StreamHandler setup at the top of this file), so it can't be
# silently swallowed the way a log line at a filtered level could.
def check_production_safety(app_env, clamav_host, malware_scan_enabled=True,
                            ai_assistant_configured=True,
                            db_sslmode="require", logger=None):
    """Pure-ish (env values passed in, not read internally) so this can be
    unit-tested directly without reloading this module or its side effects
    (CORS registration, rate limiter, etc.) against the shared Flask app
    instance -- see tests/test_production_safety_checks.py. Called once
    below with the real environment at import time."""
    logger = logger or app_log
    if app_env == "development":
        return
    # CLAMAV_HOST defaults to "clamav" (the compose.yaml service name) --
    # in a non-containerized production deploy that was never overridden,
    # every single document/photo upload silently fails closed (rejected)
    # the moment the first admin or employee tries one (utils/helpers.py's
    # _scan_for_malware(), which fails closed whenever APP_ENV != "development"
    # and the scanner is unreachable) -- but nothing says so until then. This
    # surfaces that risk at boot instead of leaving it to be discovered as a
    # confusing support ticket. Skipped entirely if malware scanning was
    # deliberately turned off (MALWARE_SCAN_ENABLED=false) -- that's a clean,
    # intentional choice, not a misconfiguration to warn about.
    if malware_scan_enabled and not clamav_host:
        logger.critical(
            "APP_ENV=production but CLAMAV_HOST is not set (defaulting to 'clamav', the "
            "compose.yaml service name). If no ClamAV instance is actually reachable at "
            "that host, EVERY document/photo upload will be rejected (utils/helpers.py's "
            "_scan_for_malware() fails closed outside development). Set CLAMAV_HOST to a "
            "reachable ClamAV instance, or set MALWARE_SCAN_ENABLED=false if this "
            "deployment intentionally runs without malware scanning."
        )
    # Unlike the ClamAV check above, an unconfigured AI assistant fails OPEN,
    # not closed: utils/ai_assistant.py's ask_assistant() just returns a
    # friendly "isn't configured yet" message forever -- nothing crashes,
    # nothing 500s, no upload gets rejected. That's exactly why it needs a
    # boot-time warning instead of relying on someone noticing: there's no
    # error to trip an alert on, just a chat feature that quietly never
    # works for any employee, indefinitely, until an admin happens to try it
    # themselves. Not a fail-secure case like Razorpay's test-key-in-
    # production check (utils/razorpay_utils.py) -- there's no unsafe
    # fallback behavior to refuse here, just a missing feature -- so this
    # warns rather than raising/refusing to start.
    if not ai_assistant_configured:
        logger.critical(
            "APP_ENV=production but no AI assistant backend is configured (none of "
            "N8N_WEBHOOK_URL, GEMINI_API_KEY, ANTHROPIC_API_KEY is set). The HR "
            "Assistant chat on the employee portal will silently show every employee "
            "the same \"isn't configured yet\" message instead of answering. Set one "
            "of those three env vars, or ignore this if the assistant is "
            "intentionally disabled for this deployment."
        )
    # database.py's DB_SSLMODE defaults to "prefer" -- it encrypts the
    # connection whenever the server supports TLS but silently degrades to
    # plaintext otherwise, with nothing here able to tell which happened
    # from an env var alone. RDS always supports TLS, so a production
    # deployment left on the default gets encryption today but has no
    # actual guarantee of it -- a misconfigured security group, a
    # non-RDS Postgres, or a downgrade attack would all fail open to
    # plaintext instead of failing the connection. "require" (or stricter:
    # verify-ca/verify-full with DB_SSLROOTCERT) makes that a hard
    # connection failure instead of a silent downgrade. Warns rather than
    # refusing to start, same as the Redis check above -- an operator who
    # already made this tradeoff deliberately (e.g. a private-network-only
    # Postgres with no TLS configured at all) shouldn't be blocked from
    # booting over it.
    if db_sslmode not in ("require", "verify-ca", "verify-full"):
        logger.critical(
            "APP_ENV=production but DB_SSLMODE=%s (default is 'prefer', which "
            "silently falls back to a plaintext DB connection if TLS isn't "
            "available, instead of failing). Set DB_SSLMODE=require (or "
            "verify-full with DB_SSLROOTCERT pointing at the RDS CA bundle) "
            "for a production Postgres connection, or ignore this if this "
            "deployment intentionally has no TLS between app and database "
            "(e.g. both on the same private network with no other option).",
            db_sslmode,
        )


_malware_scan_enabled_at_boot = os.environ.get("MALWARE_SCAN_ENABLED", "true").strip().lower() not in ("false", "0", "no")
_ai_assistant_configured_at_boot = bool(
    os.environ.get("N8N_WEBHOOK_URL", "").strip()
    or os.environ.get("GEMINI_API_KEY", "").strip()
    or os.environ.get("ANTHROPIC_API_KEY", "").strip()
)
check_production_safety(_app_env, os.environ.get("CLAMAV_HOST"), _malware_scan_enabled_at_boot,
                        _ai_assistant_configured_at_boot,
                        db_sslmode=os.environ.get("DB_SSLMODE", "prefer").strip())


# ── Redis (optional shared cache — rate limiter + WAF auto-ban counters) ──────
# PostgreSQL remains the only durable datastore this app runs; Redis here is
# a pure cache with no persistence configured (compose.yaml disables RDB/AOF
# for it) — losing its contents on restart just resets counters, not data.
#
# Opt-in via REDIS_HOST. Unset (the default for local dev, tests, and the
# low-memory compose profile) keeps the previous behavior exactly: the rate
# limiter falls back to Flask-Limiter's in-memory storage and utils/waf.py's
# auto-ban counter falls back to its own in-memory dict — both per-worker,
# not shared across gunicorn workers, which is a real limitation under
# multiple workers (each worker enforces independently, so the effective
# ceiling is limit * worker_count) but a complete, working fallback, not a
# stub. Set REDIS_HOST (docker-compose's `redis` service, or any reachable
# Redis) to make both shared and persistent-across-restarts-of-a-single-
# worker instead. A short ping at startup decides which mode wins — a
# misconfigured/unreachable REDIS_HOST degrades to the in-memory fallback
# with a logged warning rather than failing app startup.
def _init_redis_backend():
    """Returns (redis_client_or_None, limiter_storage_uri). Split out from
    module scope so tests can exercise the fallback logic directly instead
    of needing to reload this whole module with different env vars."""
    host = os.environ.get("REDIS_HOST", "").strip()
    if not host:
        return None, "memory://"
    port = int(os.environ.get("REDIS_PORT", "6379"))
    password = os.environ.get("REDIS_PASSWORD", "").strip() or None
    try:
        client = _redis_lib.Redis(
            host=host, port=port, password=password,
            socket_connect_timeout=2, socket_timeout=2,
        )
        client.ping()
    except Exception as e:
        app_log.warning(
            "REDIS_HOST=%s set but unreachable (%s) — rate limiter and WAF "
            "auto-ban counter falling back to per-worker in-memory storage.",
            host, e,
        )
        return None, "memory://"
    # Percent-encode: a password containing @ / : # ? would otherwise be
    # misparsed as part of the URL's host/path by the limiter's storage URI.
    auth = f":{_urlquote(password, safe='')}@" if password else ""
    return client, f"redis://{auth}{host}:{port}/0"


redis_client, _limiter_storage_uri = _init_redis_backend()

# ── Rate limiter ──────────────────────────────────────────────────────────────
# rate_limit_key == get_remote_address for routable clients; for shared/non-routable
# source addresses it adds the signed-session identity so authenticated users don't
# share one bucket with every visitor (utils/client_ip.py).
limiter = Limiter(
    rate_limit_key,
    app=app,
    storage_uri=_limiter_storage_uri,
    default_limits=["300 per minute"],
    # Every rate-limited response says its limit (X-RateLimit-Limit,
    # -Remaining, -Reset) and a 429 says when to retry (Retry-After), as
    # clients and security scanners expect (2026-12-01). The limits are not
    # secret: stating them changes nothing about enforcing them.
    headers_enabled=True,
)


# ── Per-request guard cache lifecycle (utils/request_guard.py) ───────────────
# The authenticated-session guard caches its account-state read for ONE
# request. Drop it the moment the request is over -- on the normal path
# (after_request) and when a handler raised (teardown_request) -- so the next
# request, or any code running in a preserved context, can never be served a
# stale "not compromised / still active / password unchanged".
from utils import request_guard as _request_guard  # noqa: E402


@app.after_request
def _drop_guard_cache(response):
    _request_guard.clear()
    return response


@app.teardown_request
def _drop_guard_cache_on_teardown(_exc):
    _request_guard.clear()
