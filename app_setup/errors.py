# -*- coding: utf-8 -*-
"""Error handlers and admin alerting on unhandled errors.

Split out of app.py; registered on the shared Flask app at import time.
app.py imports the app_setup modules in a fixed order because Flask runs
before_request hooks in registration order (after_request in reverse).
"""
import datetime
import hashlib
import html as _html
import os
import threading
import time
import traceback as _traceback
import utils.waf as waf
from database import DatabaseUnavailable
from extensions import app, app_log, log_security_event
from flask import flash, jsonify, make_response, redirect, request, session
from utils.email_utils import env_email_config, get_email_config, send_email_async
from utils.helpers import _error_page, _safe_referrer_redirect, wants_json_response
from werkzeug.exceptions import HTTPException


# ---------------- ERROR ALERTING (malfunction detection) ----------------
# The catch-all exception handler below tells users "the team has been
# notified" -- this is what actually makes that true. Emails the platform's
# operators on unhandled errors, deduped by error signature so one hot failing
# endpoint can't flood inboxes or the email_queue table.
_error_alert_cache = {}
_error_alert_lock = threading.Lock()
_ERROR_ALERT_COOLDOWN = 900  # 15 min -- same error signature won't re-alert sooner


def _error_alert_recipients():
    """Who is emailed a traceback: ERROR_ALERT_EMAIL, else
    SECURITY_ALERT_EMAIL (comma-separated); with neither set, nobody (the
    error is still logged and counted in the SOC). Never a company's own
    accounts: a traceback shows the platform's code, paths and queries, and
    an error in one company's request used to go to every admin-panel login
    of that company -- HR and managers included -- through that company's
    own mail settings (security review 2026-12-15)."""
    raw = os.environ.get("ERROR_ALERT_EMAIL", "").strip() or os.environ.get("SECURITY_ALERT_EMAIL", "")
    return [a.strip() for a in raw.split(",") if "@" in a]


def _alert_on_error(tb_text, context=""):
    """Best-effort: any failure here is swallowed so alerting can never
    mask or crash on top of the original error being reported."""
    try:
        # Dedup key = exception type + the line that actually raised it, not
        # the full traceback (which varies request-to-request -- different
        # IDs, line numbers in called code, etc. would defeat deduping).
        last_line = tb_text.strip().splitlines()[-1] if tb_text.strip() else "unknown"
        sig = hashlib.sha256(last_line.encode()).hexdigest()[:16]
        now = time.time()
        with _error_alert_lock:
            last_sent = _error_alert_cache.get(sig)
            if last_sent and now - last_sent < _ERROR_ALERT_COOLDOWN:
                return
            _error_alert_cache[sig] = now
            if len(_error_alert_cache) > 500:  # cap unbounded growth
                _error_alert_cache.clear()

        admins = _error_alert_recipients()
        if not admins:
            return
        # The server's own mail settings; a company's only when the server has none.
        cfg = env_email_config() or get_email_config()
        if not cfg:
            return

        body = (
            "<pre style='white-space:pre-wrap;font-family:monospace;font-size:13px'>"
            f"Time: {datetime.datetime.now().isoformat()}\n"
            f"Route: {_html.escape(context or 'unknown')}\n"
            f"Method: {_html.escape(request.method if request else 'n/a')}\n"
            f"Remote IP: {_html.escape(request.remote_addr or '') if request else 'n/a'}\n\n"
            f"{_html.escape(tb_text)}</pre>"
        )
        subject = f"⚠️ Application error -- {context or 'unknown route'}"
        for admin_email in admins:
            send_email_async(admin_email, subject, body, cfg)
    except Exception as _alert_err:
        app_log.error("Failed to send error alert email: %s", _alert_err)


@app.errorhandler(429)
def rate_limit_exceeded(e):
    """Flask-Limiter raises this (a werkzeug HTTPException) whenever any
    @limiter.limit(...) threshold is crossed. Distinct from _check_login_lockout's
    DB-backed account lockout (utils/auth.py) -- this is the generic per-route
    rate ceiling. Logs every breach (feeds the same auto-ban counter WAF
    blocks use -- see utils/waf.py) instead of letting it pass through as a
    silent, unlogged 429."""
    # A signed-in SOC analyst hitting the console's own limits (exports, Loki
    # queries, log analysis) is not an attack: counting those toward a ban put the
    # analyst's address in Ban review -- or, with SOC_AUTO_BAN, banned it and shut
    # them out of the console. Same exemption as the WAF's (app_setup/security.py).
    if not (request.path.startswith("/socperson/api/") and session.get("soc_uid")):
        # The strike follows the bucket that overflowed: a device's own bucket
        # counts against that device; a shared address bucket (sign-in pages,
        # devices that never signed in) against the address, so a colleague
        # throttled by an attacker's flood of the office's sign-in limit
        # doesn't get their own device banned for it.
        from utils import device_id
        waf.record_breach_and_maybe_ban(request.remote_addr, "Repeated rate-limit breaches",
                                        device=device_id.rate_limit_device())
    log_security_event("ratelimit.exceeded", f"Rate limit exceeded: {getattr(e, 'description', '')}",
                       level="WARNING")
    from utils.firewall_events import record_app_block
    record_app_block("rate_limit", ip=request.remote_addr, method=request.method, host=request.host,
                     path=(request.script_root or "") + request.path,
                     detail=str(getattr(e, "description", "") or "")[:200])
    if wants_json_response():
        return jsonify({"ok": False, "error": "too_many_requests",
                        "msg": "Too many requests: you've made too many requests in a short time. "
                               "Please wait a moment and try again."}), 429
    return _error_page(429, "⏳", "Too Many Requests",
                       "You've made too many requests in a short period.",
                       "Please wait a moment before trying again.")


@app.errorhandler(DatabaseUnavailable)
def database_unavailable(e):
    """database.py raises DatabaseUnavailable instead of silently switching
    to a local SQLite file when PostgreSQL can't be reached (outside
    APP_ENV=development). Answer 503 so the outage is visible and retryable,
    and alert (CRITICAL security events go to the alert webhook)."""
    log_security_event("db.unavailable", "PostgreSQL unavailable -- request answered 503", level="CRITICAL")
    if wants_json_response():
        resp = jsonify({"ok": False, "error": "service_unavailable",
                        "msg": "Service temporarily unavailable: the server can't reach its database right now. "
                               "Please try again in a minute."})
    else:
        resp = _error_page(503, "🛠️", "Service Temporarily Unavailable",
                           "We can't reach the database right now.",
                           "Please try again in a minute.")
    resp = make_response(resp)
    resp.status_code = 503
    resp.headers["Retry-After"] = "30"
    return resp


@app.errorhandler(404)
def not_found(e):
    return _error_page(404, "🔍", "Page Not Found",
                       "The page you're looking for doesn't exist or has been moved.",
                       "Check the URL or use one of the links below to get back on track.")


@app.errorhandler(403)
def forbidden(e):
    return _error_page(403, "🔒", "Access Denied",
                       "You don't have permission to access this page.",
                       "Please log in with the right account or contact your administrator.")


@app.errorhandler(413)
def payload_too_large(e):
    """An upload over MAX_CONTENT_LENGTH: back to the page it came from with
    a message, instead of a bare "Request Entity Too Large" page."""
    max_mb = (app.config.get("MAX_CONTENT_LENGTH") or 0) // (1024 * 1024)
    msg = (f"File too large: that file is too large to upload (the limit is {max_mb} MB). "
           "Please choose a smaller file." if max_mb
           else "File too large: that file is too large to upload. Please choose a smaller file.")
    if wants_json_response():
        return jsonify({"ok": False, "error": "file_too_large", "msg": msg}), 413
    flash(msg, "error")
    return redirect(_safe_referrer_redirect(request.referrer or "", "/"))


@app.errorhandler(500)
def internal_error(e):
    tb = _traceback.format_exc()
    app_log.error("500 error: %s", tb.replace('\n', '\\n'))
    _alert_on_error(tb, context=request.path if request else "")
    # WARNING, not ERROR: _alert_on_error above already alerts. This row is for
    # log analysis (error type only -- never the traceback).
    log_security_event("app.server_error", "Unhandled server error", level="WARNING",
                       error_type=type(getattr(e, "original_exception", None) or e).__name__)
    return _error_page(500, "⚙️", "Internal Server Error",
                       "Something went wrong on our end. The error has been logged.",
                       "Please try again in a moment or contact your administrator.")


# Why each HTTP error happens, in words a person can act on. Every error
# reply -- page or JSON -- names the error type and gives one of these
# reasons; never a traceback, SQL or HTML.
_HTTP_REASONS = {
    400: "The request was incomplete or had invalid values.",
    401: "You need to sign in to do this.",
    405: "This action isn't allowed here. The page may be out of date; reload it and try again.",
    406: "The server can't answer in a format this page understands.",
    408: "The request took too long to arrive. Check your connection and try again.",
    409: "This conflicts with a change made meanwhile. Reload and try again.",
    410: "This page or item has been removed.",
    411: "The request was missing its size information.",
    412: "Something changed since this page was loaded. Reload and try again.",
    414: "The web address is too long.",
    415: "The file or data format isn't supported here.",
    416: "The requested part of the file isn't available.",
    422: "Some values couldn't be processed. Check them and try again.",
    431: "The request had too much header data. Clearing this site's cookies may help.",
    501: "This action isn't supported by the server.",
    502: "The server is restarting or unreachable. Please try again in a minute.",
    503: "The service is temporarily unavailable. Please try again in a minute.",
    504: "The server took too long to answer. Please try again in a minute.",
}


@app.errorhandler(Exception)
def unhandled_exception(e):
    if isinstance(e, HTTPException):
        return _error_page(e.code, "⚠️", e.name,
                           _HTTP_REASONS.get(e.code, "The request could not be processed."),
                           "Use the buttons below to navigate back.")
    tb = _traceback.format_exc()
    app_log.error("Unhandled exception: %s", tb.replace('\n', '\\n'))
    _alert_on_error(tb, context=request.path if request else "")
    log_security_event("app.server_error", "Unhandled server error", level="WARNING",
                       error_type=type(e).__name__)
    return _error_page(500, "⚙️", "Internal Server Error",
                       "An unexpected error occurred. The team has been notified.",
                       "Please try again or contact your administrator.")
