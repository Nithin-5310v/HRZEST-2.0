# -*- coding: utf-8 -*-
"""SOC console -- /socperson.

A standalone security-operations console for the platform operator. It is
deliberately not part of any other dashboard: nothing links to it, it has its
own accounts and session (utils/soc_auth.py), it is excluded from tenant URL
routing (utils/tenant_routing.RESERVED_PATH_SEGMENTS), and every response is
marked no-store / noindex.

  /socperson/login      email address -> 6-digit code emailed to it (SOC_LOGIN_EMAILS only)
                        -> password (set at the first sign-in, entered after that)
  /socperson            the console (single page; data over /socperson/api/*)
  /socperson/api/*      JSON, role-gated: viewer < analyst < admin

Data comes from what the product already records (see utils/soc_queries.py);
actions are in utils/soc_actions.py; log analysis is utils/soc_loganalysis.py.
"""
import datetime
import json
import os

from flask import Blueprint, jsonify, make_response, redirect, render_template, request, send_from_directory

from extensions import limiter
from utils import soc_actions, soc_auth, soc_queries
from utils import soc_loganalysis as loganalysis
from utils.soc_auth import soc_required
from utils.soc_util import clamp_int, to_csv

soc_bp = Blueprint("soc", __name__)

# The last audit-chain verification is read back from soc_audit_log (the row the
# verify route already writes), not kept in process memory: every worker sees the
# same result and it survives a restart.
_INTEGRITY_ACTION = "verify_audit_chain"
_DETAIL_MAX = 2000      # soc_auth.audit() caps detail at this length


def _integrity_detail(report):
    """Compact JSON of a verification report that fits the audit detail column.
    Long lists (e.g. violations) are trimmed, keeping their full length in
    `<name>_total`, so the stored JSON is never cut mid-way."""
    for keep in (None, 20, 5, 0):
        rec = {}
        for k, v in report.items():
            if isinstance(v, list) and keep is not None and len(v) > keep:
                rec[k], rec[k + "_total"] = v[:keep], len(v)
            else:
                rec[k] = v
        text = json.dumps(rec, default=str, separators=(",", ":"))
        if len(text) <= _DETAIL_MAX:
            return text
    return json.dumps({"ok": report.get("ok")})


def _latest_integrity():
    """-> (report, at, by) of the newest recorded verification, or (None, None, None)."""
    from utils.soc_db import read_cursor
    from utils.soc_util import iso
    with read_cursor("att_master") as cur:
        cur.execute("SELECT actor, detail, created_at FROM soc_audit_log WHERE action=%s ORDER BY id DESC LIMIT 1",
                    (_INTEGRITY_ACTION,))
        row = cur.fetchone()
    if not row:
        return None, None, None
    try:
        report = json.loads(row[1] or "")
    except ValueError:          # rows written before results were stored as JSON ("ok=True")
        report = None
    if not isinstance(report, dict):
        return None, None, None
    return report, iso(row[2]), row[0]


@soc_bp.after_request
def _headers(resp):
    # Cache-Control/Pragma/Expires: no-store comes from app_setup/cache_control.py
    # for every SOC response, like the rest of the site.
    resp.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


def _ok(**data):
    return jsonify({"ok": True, **data})


def _err(msg, status=400):
    return jsonify({"ok": False, "msg": msg}), status


def _body():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _actor():
    return soc_auth.current_user()["username"]


def _ip():
    return request.remote_addr


def _guard_network():
    """404 (not 403) for sources outside SOC_ALLOWED_CIDRS: the console does not
    admit it exists. Returns a response to send, or None."""
    if not soc_auth.reachable():
        soc_auth.event("soc.ip_denied", "SOC console request refused (outside allow-list or tenant-prefixed)", ip=request.remote_addr)
        return "Not found", 404
    return None


# ── login ────────────────────────────────────────────────────────────
# An email address, the 6-digit code sent to it, then the person's password --
# set right there at the first sign-in (and after an admin resets it). Whether
# the address is authorised never changes what the email and code steps say --
# an unlisted one simply never receives a code (utils/soc_auth.request_login_code).
_LOCKED_MSG = "Too many failed attempts. Try again in 15 minutes."
_STEP_EXPIRED = "Your sign-in expired. Start again."


def _render_login(step, email="", error=None, notice=None, status=200, mode=None):
    return render_template("soc/login.html", step=step, email=email, error=error, notice=notice, mode=mode,
                           minutes=soc_auth.LOGIN_CODE_TTL_SECONDS // 60,
                           min_password=soc_auth.MIN_PASSWORD_LENGTH,
                           max_password=soc_auth.MAX_PASSWORD_LENGTH), status


def _render_password_step(user, error=None, status=200):
    mode = "verify" if user["has_password"] else "set"
    return _render_login("password", user.get("email") or user["username"], error=error, status=status, mode=mode)


def _password_step(action, ip):
    """The step after a correct code: set a first password, or enter it."""
    user = soc_auth.password_step_user()
    if user is None:
        soc_auth.end_session()
        return _render_login("email", error=_STEP_EXPIRED, status=401)

    if action == "set_password":
        if user["has_password"]:            # set only ever fills an empty password, never replaces one
            return redirect("/socperson/login", 303)
        password = request.form.get("password", "")
        problem = soc_auth.password_problem(password, user.get("email") or "")
        if problem is None and password != request.form.get("confirm", ""):
            problem = "The two passwords do not match."
        if problem:
            return _render_password_step(user, error=problem, status=400)
        if not soc_auth.set_first_password(user["id"], password):
            return redirect("/socperson/login", 303)       # someone set it a moment ago: enter it instead
        soc_auth.audit(user["username"], "password_set", ip=ip)
        soc_auth.establish(soc_auth.get_user_by_id(user["id"]), ip)
        return redirect("/socperson", 303)

    if action == "password":
        if not user["has_password"]:
            return redirect("/socperson/login", 303)
        if soc_auth.check_password(user, request.form.get("password", "")):
            soc_auth.establish(soc_auth.get_user_by_id(user["id"]), ip)
            return redirect("/socperson", 303)
        if soc_auth.register_failure(user, ip, "wrong password"):
            soc_auth.end_session()
            return _render_login("email", error=_LOCKED_MSG, status=429)
        return _render_password_step(user, error="That password is not correct.", status=401)

    return redirect("/socperson/login", 303)


@soc_bp.route("/socperson/login", methods=["GET", "POST"])
@limiter.limit("20 per 15 minutes", methods=["POST"])
def login():
    blocked = _guard_network()
    if blocked:
        return blocked
    if soc_auth.current_user():
        return redirect("/socperson")
    pending = soc_auth.pending_email()
    if request.method == "GET":
        pw_user = soc_auth.password_step_user()
        if pw_user:
            return _render_password_step(pw_user)
        return _render_login("code", pending) if pending else _render_login("email")

    action = request.form.get("action", "")
    ip = _ip()
    if action == "restart":
        soc_auth.end_session()
        return redirect("/socperson/login", 303)

    if action in ("password", "set_password"):
        return _password_step(action, ip)

    if action == "email":
        email = soc_auth.normalize_email(request.form.get("email", ""))
        if not soc_auth.looks_like_email(email):
            return _render_login("email", error="Enter a valid email address.", status=400)
        soc_auth.request_login_code(email, ip)
        soc_auth.start_pending(email)
        return redirect("/socperson/login", 303)

    if pending is None:             # no code requested in this browser, or the request expired
        return _render_login("email", error="That sign-in request expired. Enter your email again.", status=401)

    if action == "resend":
        soc_auth.request_login_code(pending, ip)
        soc_auth.start_pending(pending)
        return _render_login("code", pending, notice="If this address may sign in, a new code is on its way. "
                                                     "A code can be sent once a minute.")

    if action == "code":
        user, status = soc_auth.verify_login_code(pending, request.form.get("code", ""), ip)
        if status == "ok":
            soc_auth.start_password_step(user)              # the console stays closed until the password
            return redirect("/socperson/login", 303)
        if status == "locked":
            soc_auth.end_session()
            return _render_login("email", error=_LOCKED_MSG, status=429)
        return _render_login("code", pending, error="That code is not valid or has expired.", status=401)

    return redirect("/socperson/login", 303)


# ── passkey sign-in (utils/soc_passkeys.py) ──────────────────────────
# The sign-in page's "Sign in with a passkey": a challenge, then the browser's
# signed answer. Same network guard and rate limit as the form; a passkey sign-in
# is a whole sign-in (it replaces the emailed code and the password).
_PASSKEY_REFUSED = "That passkey could not sign you in."


@soc_bp.route("/socperson/login/passkey/options", methods=["POST"])
@limiter.limit("20 per 15 minutes")
def login_passkey_options():
    blocked = _guard_network()
    if blocked:
        return blocked
    from utils import soc_passkeys
    ok, msg, options = soc_passkeys.login_options()
    return _ok(options=options) if ok else _err(msg, 503)


@soc_bp.route("/socperson/login/passkey", methods=["POST"])
@limiter.limit("20 per 15 minutes")
def login_passkey():
    blocked = _guard_network()
    if blocked:
        return blocked
    from utils import soc_passkeys
    user, status = soc_passkeys.login(_body().get("credential"), _ip())
    if status == "ok":
        return _ok(redirect="/socperson")
    if status == "locked":
        return _err(_LOCKED_MSG, 429)
    if status == "expired":
        return _err("The passkey request expired. Try again.", 401)
    return _err(_PASSKEY_REFUSED, 401)


@soc_bp.route("/socperson/logout", methods=["POST"])
def logout():
    blocked = _guard_network()
    if blocked:
        return blocked
    who = soc_auth.end_session(revoke=True)
    if who:
        soc_auth.audit(who, "logout", ip=_ip())
    return redirect("/socperson/login", 303)


@soc_bp.route("/socperson/logout/everywhere", methods=["POST"])
@soc_required("viewer")
def logout_everywhere():
    """End this person's sessions in every browser (e.g. a device left signed in)."""
    me = soc_auth.current_user()
    soc_auth.end_all_sessions(me["id"])
    soc_auth.end_session()
    soc_auth.audit(me["username"], "logout_everywhere", ip=_ip())
    return redirect("/socperson/login", 303)


# ── assets ───────────────────────────────────────────────────────────
# The console's own JS/CSS live in soc_ui/ (not static/) and are served only to a
# signed-in session, so the page code -- which documents every API route -- is
# not downloadable by anonymous visitors. Only the sign-in page's own files are
# public: its stylesheet, and soc-login.js, the optional "Sign in with a passkey"
# button on the email step (it calls only the two /socperson/login/passkey routes).
_ASSET_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "soc_ui")
_PUBLIC_ASSETS = frozenset({"login.css", "soc-login.js"})
_PRIVATE_ASSETS = frozenset({"soc.css", "soc-core.js", "soc-views.js", "soc-analysis.js", "soc-banreview.js",
                             "soc-traffic.js", "soc-health.js",
                             "soc-firewall.js", "soc-siem.js", "soc-xdr.js", "soc-tools.js",
                             "soc-watchlist.js", "soc-suppressions.js", "soc-response.js",
                             "soc-certin.js", "soc-passkeys.js"})


@soc_bp.route("/socperson/assets/<name>")
def asset(name):
    blocked = _guard_network()
    if blocked:
        return blocked
    if name not in _PUBLIC_ASSETS and not (name in _PRIVATE_ASSETS and soc_auth.current_user()):
        return "Not found", 404
    return send_from_directory(_ASSET_DIR, name)


# ── console shell ────────────────────────────────────────────────────
@soc_bp.route("/socperson", strict_slashes=False)
@soc_required("viewer")
def console():
    u = soc_auth.current_user()
    return render_template("soc/console.html", username=u["username"], role=u["role"],
                           idle_seconds=soc_auth.idle_seconds(), loki=soc_queries.loki_status()["configured"])


# ── API: session ─────────────────────────────────────────────────────
@soc_bp.route("/socperson/api/me")
@soc_required("viewer")
def api_me():
    u = soc_auth.current_user()
    return _ok(user=soc_auth.public_user(u), idle_seconds=soc_auth.idle_seconds(), loki=soc_queries.loki_status()["configured"])


# ── API: read ────────────────────────────────────────────────────────
@soc_bp.route("/socperson/api/pulse")
@soc_required("viewer")
def api_pulse():
    from utils import live_feed
    return _ok(**soc_queries.pulse(), kpis=live_feed.kpis())


@soc_bp.route("/socperson/api/stream")
@soc_required("viewer")
def api_stream():
    """The live feed (utils/live_feed.py): one short Server-Sent Events response;
    the browser reconnects after `retry` and sends Last-Event-ID."""
    from utils import live_feed
    last = live_feed.parse_last_id(request.headers.get("Last-Event-ID") or request.args.get("since"))
    resp = make_response(live_feed.stream_body(last))
    resp.mimetype = "text/event-stream"
    resp.headers["X-Accel-Buffering"] = "no"
    return resp


@soc_bp.route("/socperson/api/traffic")
@soc_required("viewer")
def api_traffic():
    """Request counts, status codes and response times (utils/http_telemetry.py)."""
    from utils import http_telemetry
    return _ok(**http_telemetry.traffic(request.args.get("hours")))


@soc_bp.route("/socperson/api/health")
@soc_required("viewer")
def api_system_health():
    """Server, database and app-service readings (utils/health_telemetry.py)."""
    from utils import health_telemetry
    return _ok(**health_telemetry.health(request.args.get("hours")))


@soc_bp.route("/socperson/api/overview")
@soc_required("viewer")
def api_overview():
    return _ok(**soc_queries.overview(request.args.get("hours")))


def _event_filters():
    a = request.args
    return dict(q=a.get("q") or None, levels=[x for x in (a.get("level") or "").split(",") if x] or None,
                family=a.get("family") or None, event_type=a.get("event_type") or None, ip=a.get("ip") or None,
                identifier=a.get("identifier") or None, tenant=a.get("tenant") or None,
                alerts_only=a.get("alerts") == "1", hours=a.get("hours"), triage=a.get("triage") or None)


@soc_bp.route("/socperson/api/events")
@soc_required("viewer")
def api_events():
    return _ok(**soc_queries.search_events(cursor=request.args.get("cursor"), limit=request.args.get("limit", 100),
                                           since=request.args.get("since"), **_event_filters()))


@soc_bp.route("/socperson/api/events/<int:event_id>")
@soc_required("viewer")
def api_event(event_id):
    ev = soc_queries.event_detail(event_id)
    return _ok(event=ev) if ev else _err("No such event.", 404)


@soc_bp.route("/socperson/api/events.csv")
@soc_required("analyst")
@limiter.limit("10 per hour")
def api_events_csv():
    rows, cursor = [], None
    while len(rows) < 5000:
        page = soc_queries.search_events(cursor=cursor, limit=200, **_event_filters())
        rows += page["events"]
        cursor = page["next_cursor"]
        if not cursor:
            break
    csv_text = to_csv(
        ["id", "time", "level", "event_type", "family", "mitre", "identifier", "ip", "method", "path", "message"],
        [[e["id"], e["created_at"], e["level"], e["event_type"], e["family"], " ".join(e["mitre"]), e["identifier"],
          e["ip"], e["method"], e["path"], e["message"]] for e in rows[:5000]])
    soc_auth.audit(_actor(), "export_events", detail=f"{min(len(rows), 5000)} rows", ip=_ip())
    resp = make_response(csv_text)
    resp.headers["Content-Type"] = "text/csv; charset=utf-8"
    resp.headers["Content-Disposition"] = "attachment; filename=soc-events-%s.csv" % datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M")
    return resp


@soc_bp.route("/socperson/api/detections")
@soc_required("viewer")
def api_detections():
    return _ok(**soc_queries.detections(request.args.get("hours")))


# ── SIEM collector events (utils/siem_ingest.py) ────────────────────────
@soc_bp.route("/socperson/api/siem")
@soc_required("viewer")
def api_siem_counts():
    """Per-kind/severity totals, top rules and collector heartbeats."""
    from utils import siem_ingest
    return _ok(**siem_ingest.counts(request.args.get("hours")))


@soc_bp.route("/socperson/api/siem/events")
@soc_required("viewer")
def api_siem_events():
    """Normalized collector events, filtered. `q` is a free-text hunt over
    the message text."""
    from utils import siem_ingest
    return _ok(events=siem_ingest.events(
        hours=request.args.get("hours"), kind=request.args.get("kind"),
        category=request.args.get("category"), severity=request.args.get("severity"),
        ip=request.args.get("ip"), account=request.args.get("account"),
        collector=request.args.get("collector"), query=request.args.get("q"),
        before_id=request.args.get("cursor"), limit=request.args.get("limit", 200)))


@soc_bp.route("/socperson/api/siem/events.csv")
@soc_required("analyst")
@limiter.limit("10 per hour")
def api_siem_events_csv():
    """CSV export of the current SIEM event filter (up to 5000 rows)."""
    from utils import siem_ingest
    rows = siem_ingest.events(
        hours=request.args.get("hours"), kind=request.args.get("kind"),
        category=request.args.get("category"), severity=request.args.get("severity"),
        ip=request.args.get("ip"), account=request.args.get("account"),
        collector=request.args.get("collector"), query=request.args.get("q"), limit=5000)
    cols = ["id", "occurred_at", "kind", "category", "severity", "src_ip", "account", "hostname",
            "process", "message", "rule", "collector"]
    csv_text = to_csv(cols, [[r.get(c) for c in cols] for r in rows])
    soc_auth.audit(_actor(), "export_siem_events", detail=f"{len(rows)} rows", ip=_ip())
    resp = make_response(csv_text)
    resp.headers["Content-Type"] = "text/csv; charset=utf-8"
    resp.headers["Content-Disposition"] = "attachment; filename=siem-events-%s.csv" % \
        datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M")
    return resp


@soc_bp.route("/socperson/api/response-times")
@soc_required("viewer")
def api_response_times():
    """Time to acknowledge and resolve alerts and cases against their targets,
    and what is overdue now (utils/soc_response.py)."""
    from utils import soc_response
    return _ok(**soc_response.report(request.args.get("days")))


@soc_bp.route("/socperson/api/entity/ip/<path:ip>")
@soc_required("viewer")
def api_entity_ip(ip):
    from utils import ip_geo
    from utils.soc_util import looks_like_ip
    if not looks_like_ip(ip):
        return _err("That is not a valid IP address.")
    from utils import soc_watchlist
    return _ok(entity=soc_queries.entity_ip(ip, request.args.get("days")),
               geo=ip_geo.lookup(ip), geo_status=ip_geo.status(), watch=soc_watchlist.watching(ip))


@soc_bp.route("/socperson/api/geo")
@soc_required("viewer")
def api_geo():
    """Approximate locations for up to 100 addresses (?ips=a,b,c), read from the
    GeoIP files on this server (utils/ip_geo.py); nothing is looked up outside."""
    from utils import ip_geo
    ips = [p.strip() for p in (request.args.get("ips") or "").split(",") if p.strip()]
    st = ip_geo.status()
    return _ok(available=st["available"], attribution=st["attribution"],
               results=ip_geo.lookup_many(ips) if st["available"] else {})


@soc_bp.route("/socperson/api/brief")
@soc_required("viewer")
def api_brief():
    kind = request.args.get("kind", "")
    if kind not in soc_queries.BRIEF_KINDS:
        return _err("Unknown selection.")
    try:
        return _ok(brief=soc_queries.brief(kind, (request.args.get("value") or "")[:80], request.args.get("hours")))
    except ValueError as exc:
        return _err(str(exc))


@soc_bp.route("/socperson/api/entity/identifier")
@soc_required("viewer")
def api_entity_identifier():
    value = (request.args.get("value") or "").strip()
    if not value or len(value) > 150:
        return _err("Give an account identifier.")
    from utils import soc_watchlist
    return _ok(entity=soc_queries.entity_identifier(value, request.args.get("days")),
               watch=soc_watchlist.watching(value))


@soc_bp.route("/socperson/api/bans")
@soc_required("viewer")
def api_bans():
    return _ok(**soc_queries.bans())


@soc_bp.route("/socperson/api/sessions")
@soc_required("viewer")
def api_sessions():
    data = soc_queries.risky_sessions()
    # The raw session id is only needed to revoke; analysts get it only with the
    # role that can act on it.
    if soc_auth.ROLE_RANK[soc_auth.current_user()["role"]] < soc_auth.ROLE_RANK["analyst"]:
        data = {**data, "sessions": [{k: v for k, v in s.items() if k != "sid"} for s in data["sessions"]]}
    return _ok(**data)


@soc_bp.route("/socperson/api/tenants")
@soc_required("viewer")
def api_tenants():
    return _ok(**soc_queries.tenants_overview(request.args.get("hours")))


@soc_bp.route("/socperson/api/attendance")
@soc_required("viewer")
def api_attendance():
    return _ok(**soc_queries.attendance_integrity(request.args.get("days")))


@soc_bp.route("/socperson/api/posture")
@soc_required("viewer")
def api_posture():
    return _ok(**soc_queries.posture())


@soc_bp.route("/socperson/api/integrity")
@soc_required("viewer")
def api_integrity_last():
    report, at, by = _latest_integrity()
    return _ok(report=report, at=at, by=by)


@soc_bp.route("/socperson/api/integrity/verify", methods=["POST"])
@soc_required("analyst")
@limiter.limit("6 per hour")
def api_integrity_verify():
    try:
        report = soc_queries.audit_integrity()
    except ValueError as exc:
        return _err(str(exc))
    except Exception as exc:
        return _err(f"Verification could not complete ({type(exc).__name__}). Try a quieter moment.", 503)
    stored_at = soc_auth.audit(_actor(), _INTEGRITY_ACTION, detail=_integrity_detail(report), ip=_ip())
    # `at` is THIS run's stored row time (same clock as GET /integrity). Reading
    # back "the newest row" could return an older or a concurrent run's result.
    # stored=False tells the UI the result was not saved and won't show on reload.
    from utils.soc_util import iso
    at = iso(stored_at) if stored_at else datetime.datetime.now().isoformat(sep=" ", timespec="seconds")
    return _ok(report=report, at=at, by=_actor(), stored=stored_at is not None)


# ── API: log analysis ────────────────────────────────────────────────
@soc_bp.route("/socperson/api/loganalysis", methods=["POST"])
@soc_required("analyst")
@limiter.limit("20 per hour")
def api_loganalysis():
    """Log text arrives as a multipart FILE (the browser wraps pasted text in one).
    The WAF inspects form fields and JSON bodies but not file contents, so
    analysing a log full of attack strings does not trip the WAF and ban the
    analyst's own address."""
    f = request.files.get("log")
    if f is None:
        return _err("Attach a log file.")
    raw = f.stream.read(loganalysis.MAX_BYTES + 1)
    report = loganalysis.analyze(raw.decode("utf-8", errors="replace"))
    report["filename"] = (f.filename or "pasted.log")[:100]
    soc_auth.audit(_actor(), "log_analysis", target=report["filename"],
                   detail=f"{report['summary']['lines_read']} lines, {report['summary']['findings']} findings", ip=_ip())
    return _ok(report=report)


@soc_bp.route("/socperson/api/loganalysis/platform", methods=["POST"])
@soc_required("analyst")
@limiter.limit("30 per hour")
def api_loganalysis_platform():
    """Run the log analyser over the security events the platform itself
    recorded in the window -- no upload and no Loki needed."""
    text, src = soc_queries.platform_log_text(_body().get("hours"))
    report = loganalysis.analyze(text)
    report["filename"] = f"platform-activity-{src['hours']}h"
    report["source"] = {"kind": "platform", **src}
    soc_auth.audit(_actor(), "log_analysis", target=report["filename"],
                   detail=f"{src['events']} events, {report['summary']['findings']} findings", ip=_ip())
    return _ok(report=report)


@soc_bp.route("/socperson/api/loki/status")
@soc_required("viewer")
def api_loki_status():
    return _ok(**soc_queries.loki_status())


@soc_bp.route("/socperson/api/loki/query", methods=["POST"])
@soc_required("analyst")
@limiter.limit("30 per minute")
def api_loki_query():
    data = _body()
    try:
        result = soc_queries.loki_query(data.get("query"), data.get("minutes"), data.get("limit"))
    except ValueError as exc:
        return _err(str(exc))
    except Exception as exc:
        return _err(f"Loki could not be queried ({type(exc).__name__}).", 502)
    soc_auth.audit(_actor(), "loki_query", detail=str(data.get("query"))[:200], ip=_ip())
    return _ok(**result)


# ── API: response actions ────────────────────────────────────────────
@soc_bp.route("/socperson/api/bans", methods=["POST"])
@soc_required("analyst")
def api_ban():
    d = _body()
    ok, msg = soc_actions.ban_ip(d.get("ip"), d.get("reason"), d.get("minutes"), _actor(), _ip())
    return _ok(message=msg) if ok else _err(msg)


@soc_bp.route("/socperson/api/bans/remove", methods=["POST"])
@soc_required("analyst")
def api_unban():
    d = _body()
    tenant_id = d.get("tenant_id")
    tenant_id = None if tenant_id in (None, "") else clamp_int(tenant_id, 0, 0, 2 ** 31 - 1)
    ok, msg = soc_actions.unban_ip(d.get("ip"), _actor(), _ip(), tenant_id=tenant_id)
    return _ok(message=msg) if ok else _err(msg)


@soc_bp.route("/socperson/api/bans/device", methods=["POST"])
@soc_required("analyst")
def api_ban_device():
    d = _body()
    ok, msg = soc_actions.ban_device(d.get("device"), d.get("reason"), d.get("minutes"), _actor(), _ip())
    return _ok(message=msg) if ok else _err(msg)


@soc_bp.route("/socperson/api/bans/device/remove", methods=["POST"])
@soc_required("analyst")
def api_unban_device():
    d = _body()
    ok, msg = soc_actions.unban_device(d.get("device"), _actor(), _ip())
    return _ok(message=msg) if ok else _err(msg)


@soc_bp.route("/socperson/api/bans/bulk", methods=["POST"])
@soc_required("analyst")
def api_ban_bulk():
    d = _body()
    ips = d.get("ips")
    if not isinstance(ips, list) or not ips:
        return _err("Give a list of addresses.")
    return _ok(results=soc_actions.bulk_ban(ips, d.get("reason"), d.get("minutes"), _actor(), _ip()))


@soc_bp.route("/socperson/api/signed_in")
@soc_required("viewer")
def api_signed_in():
    """Every signed-in session across companies (utils/session_registry.py),
    and when everyone was last signed out. Raw session ids only for the role
    that can revoke them."""
    from utils import session_cutoff, session_registry
    from utils.soc_util import iso
    analyst = soc_auth.ROLE_RANK[soc_auth.current_user()["role"]] >= soc_auth.ROLE_RANK["analyst"]
    last = session_cutoff.last_cutoff()
    return _ok(**session_registry.signed_in_everywhere(include_sid=analyst),
               signed_out_everyone=({"at": iso(last["at"]), "by": last["by"]} if last else None))


@soc_bp.route("/socperson/api/sessions/revoke", methods=["POST"])
@soc_required("analyst")
def api_revoke_session():
    d = _body()
    ok, msg = soc_actions.revoke_session(clamp_int(d.get("tenant_id"), 0, 0, 2 ** 31 - 1), d.get("sid"), _actor(), _ip())
    return _ok(message=msg) if ok else _err(msg)


@soc_bp.route("/socperson/api/lockouts")
@soc_required("viewer")
def api_lockouts():
    """Company accounts the sign-in lockout is holding, across companies."""
    return _ok(**soc_queries.locked_accounts())


@soc_bp.route("/socperson/api/lockouts/evidence")
@soc_required("viewer")
def api_lockout_evidence():
    """One account's failed sign-ins by source address, for the analyst to check
    before unlocking it."""
    identifier = (request.args.get("identifier") or "").strip()
    if not identifier or len(identifier) > 150:
        return _err("Say which account.")
    try:
        return _ok(evidence=soc_queries.lockout_evidence(clamp_int(request.args.get("tenant_id"), 0, 0, 2 ** 31 - 1),
                                                         identifier, request.args.get("days")))
    except ValueError as exc:
        return _err(str(exc))


@soc_bp.route("/socperson/api/lockouts/unlock", methods=["POST"])
@soc_required("analyst")
def api_unlock_account():
    d = _body()
    ok, msg = soc_actions.unlock_account(clamp_int(d.get("tenant_id"), 0, 0, 2 ** 31 - 1), d.get("identifier"),
                                         d.get("reason"), _actor(), _ip())
    return _ok(message=msg) if ok else _err(msg)


@soc_bp.route("/socperson/api/sessions/sign_out_everyone", methods=["POST"])
@soc_required("admin")
def api_sign_out_everyone():
    """Every company session and API token issued up to now is refused on its
    next request (utils/session_cutoff.py). Admin only: it signs out every
    person in every company at once."""
    ok, msg = soc_actions.sign_out_everyone(_actor(), _ip())
    return _ok(message=msg) if ok else _err(msg, 500)


# ── API: watchlist (utils/soc_watchlist.py; view: soc_ui/soc-watchlist.js) ──
@soc_bp.route("/socperson/api/watchlist")
@soc_required("viewer")
def api_watchlist():
    from utils import soc_watchlist
    return _ok(**soc_watchlist.entries())


@soc_bp.route("/socperson/api/watchlist", methods=["POST"])
@soc_required("analyst")
def api_watchlist_add():
    """Watch an address, range or account: {target, reason, days, level, company}."""
    from utils import soc_watchlist
    d = _body()
    ok, msg, entry_id = soc_watchlist.add(d.get("target"), d.get("reason"), d.get("days"), d.get("level"),
                                          _actor(), _ip(), company=d.get("company"))
    return _ok(message=msg, id=entry_id) if ok else _err(msg)


@soc_bp.route("/socperson/api/watchlist/<int:entry_id>/remove", methods=["POST"])
@soc_required("analyst")
def api_watchlist_remove(entry_id):
    from utils import soc_watchlist
    ok, msg = soc_watchlist.remove(entry_id, _actor(), _ip())
    return _ok(message=msg) if ok else _err(msg)


# ── API: rule suppressions (utils/soc_suppressions.py; view: soc_ui/soc-suppressions.js) ──
@soc_bp.route("/socperson/api/suppressions")
@soc_required("viewer")
def api_suppressions():
    from utils import soc_suppressions
    return _ok(**soc_suppressions.entries())


@soc_bp.route("/socperson/api/suppressions", methods=["POST"])
@soc_required("analyst")
def api_suppression_add():
    """Silence one rule for {target} (address, range, account) or for one
    finding {key, label} (an alert's detection_key): {rule, reason, days}."""
    from utils import soc_suppressions
    d = _body()
    ok, msg, sid = soc_suppressions.add(d.get("rule"), d.get("reason"), d.get("days"), _actor(), _ip(),
                                        target=d.get("target"), key=d.get("key"), label=d.get("label"))
    return _ok(message=msg, id=sid) if ok else _err(msg)


@soc_bp.route("/socperson/api/suppressions/<int:sid>/remove", methods=["POST"])
@soc_required("analyst")
def api_suppression_remove(sid):
    from utils import soc_suppressions
    ok, msg = soc_suppressions.remove(sid, _actor(), _ip())
    return _ok(message=msg) if ok else _err(msg)


# ── API: cases ───────────────────────────────────────────────────────
@soc_bp.route("/socperson/api/cases")
@soc_required("viewer")
def api_cases():
    return _ok(cases=soc_queries.cases(request.args.get("status") or None, assignee=request.args.get("assignee") or None))


@soc_bp.route("/socperson/api/assignees")
@soc_required("viewer")
def api_assignees():
    """Who a case can be assigned to (active analysts and admins)."""
    return _ok(assignees=soc_queries.assignees())


@soc_bp.route("/socperson/api/cases/<int:case_id>")
@soc_required("viewer")
def api_case(case_id):
    from utils import soc_certin
    c = soc_queries.case_detail(case_id)
    return _ok(case=c, certin=soc_certin.meta()) if c else _err("No such case.", 404)


@soc_bp.route("/socperson/api/cases", methods=["POST"])
@soc_required("analyst")
def api_case_create():
    d = _body()
    ok, msg, cid = soc_actions.create_case(d.get("title"), d.get("severity"), d.get("source_type"),
                                           d.get("source_event_id"), d.get("summary"), _actor(), _ip())
    return _ok(message=msg, id=cid) if ok else _err(msg)


@soc_bp.route("/socperson/api/cases/<int:case_id>", methods=["POST"])
@soc_required("analyst")
def api_case_update(case_id):
    d = _body()
    ok, msg = soc_actions.update_case(case_id, _actor(), _ip(), status=d.get("status"), assignee=d.get("assignee"),
                                      severity=d.get("severity"), resolution=d.get("resolution"))
    return _ok(message=msg) if ok else _err(msg)


@soc_bp.route("/socperson/api/cases/<int:case_id>/notes", methods=["POST"])
@soc_required("analyst")
def api_case_note(case_id):
    ok, msg = soc_actions.add_note(case_id, _body().get("body"), _actor(), _ip())
    return _ok(message=msg) if ok else _err(msg)


@soc_bp.route("/socperson/api/cases/<int:case_id>/copilot")
@soc_required("viewer")
def api_case_copilot(case_id):
    from utils import soc_copilot
    c = soc_queries.case_detail(case_id)
    if not c:
        return _err("No such case.", 404)
    events = []
    if c.get("source_event_id"):
        ev = soc_queries.event_detail(c["source_event_id"])
        if ev:
            events.append(ev)
    return _ok(analysis=soc_copilot.analyze_case(c, events))


@soc_bp.route("/socperson/api/cases/<int:case_id>/evidence")
@soc_required("analyst")
def api_case_evidence(case_id):
    import hashlib
    from utils import soc_copilot
    c = soc_queries.case_detail(case_id)
    if not c:
        return _err("No such case.", 404)
    events = []
    if c.get("source_event_id"):
        ev = soc_queries.event_detail(c["source_event_id"])
        if ev:
            events.append(ev)
    payload = {
        "exported_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "exported_by": _actor(),
        "case": c,
        "source_events": events,
        "copilot": soc_copilot.analyze_case(c, events),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    digest = hashlib.sha256(canonical).hexdigest()
    bundle = json.dumps({"sha256": digest, **payload}, indent=2, default=str)
    soc_auth.audit(_actor(), "export_case_evidence", target=f"case:{case_id}", detail=f"sha256={digest}", ip=_ip())
    resp = make_response(bundle)
    resp.headers["Content-Type"] = "application/json; charset=utf-8"
    resp.headers["Content-Disposition"] = f'attachment; filename="case-{case_id}-evidence.json"'
    return resp


# ── API: CERT-In 6-hour reporting on a case (utils/soc_certin.py) ─────
@soc_bp.route("/socperson/api/cases/<int:case_id>/certin", methods=["POST"])
@soc_required("analyst")
def api_case_certin(case_id):
    from utils import soc_certin
    d = _body()
    ok, msg = soc_certin.mark(case_id, d.get("type"), d.get("noticed_ago_s"), d.get("personal_data"), _actor(), _ip())
    return _ok(message=msg) if ok else _err(msg)


@soc_bp.route("/socperson/api/cases/<int:case_id>/certin/clear", methods=["POST"])
@soc_required("analyst")
def api_case_certin_clear(case_id):
    from utils import soc_certin
    ok, msg = soc_certin.unmark(case_id, _body().get("reason"), _actor(), _ip())
    return _ok(message=msg) if ok else _err(msg)


@soc_bp.route("/socperson/api/cases/<int:case_id>/certin/reported", methods=["POST"])
@soc_required("analyst")
def api_case_certin_reported(case_id):
    from utils import soc_certin
    d = _body()
    ok, msg = soc_certin.record_report(case_id, d.get("reported_ago_s"), d.get("channel"), d.get("reference"),
                                       _actor(), _ip())
    return _ok(message=msg) if ok else _err(msg)


@soc_bp.route("/socperson/api/cases/<int:case_id>/certin/report")
@soc_required("analyst")
def api_case_certin_report(case_id):
    """The details to send CERT-In, as text (audited: it carries case evidence)."""
    from utils import soc_certin
    ok, msg, rep = soc_certin.report(case_id, _actor(), _ip())
    if ok:
        return _ok(**rep)
    return _err(msg, 404 if msg == "No such case." else 400)


# ── API: your passkeys (utils/soc_passkeys.py) ───────────────────────
@soc_bp.route("/socperson/api/passkeys")
@soc_required("viewer")
def api_passkeys():
    from utils import soc_passkeys
    me = soc_auth.current_user()
    return _ok(passkeys=soc_passkeys.mine(me["id"]), available=soc_passkeys.available(),
               fresh_seconds_left=soc_passkeys.fresh_seconds_left())


@soc_bp.route("/socperson/api/passkeys/options", methods=["POST"])
@soc_required("viewer")
def api_passkey_options():
    from utils import soc_passkeys
    ok, msg, options = soc_passkeys.registration_options(soc_auth.current_user())
    return _ok(options=options) if ok else _err(msg)


@soc_bp.route("/socperson/api/passkeys", methods=["POST"])
@soc_required("viewer")
def api_passkey_add():
    from utils import soc_passkeys
    d = _body()
    ok, msg = soc_passkeys.register(soc_auth.current_user(), d.get("credential"), d.get("name"), _ip())
    return _ok(message=msg) if ok else _err(msg)


@soc_bp.route("/socperson/api/passkeys/<int:passkey_id>/remove", methods=["POST"])
@soc_required("viewer")
def api_passkey_remove(passkey_id):
    from utils import soc_passkeys
    ok, msg = soc_passkeys.remove(passkey_id, soc_auth.current_user(), _ip())
    return _ok(message=msg) if ok else _err(msg)


# ── API: administration ──────────────────────────────────────────────
@soc_bp.route("/socperson/api/users")
@soc_required("admin")
def api_users():
    from utils import soc_passkeys
    users, counts = soc_auth.list_users(), soc_passkeys.counts()
    for u in users:
        u["passkeys"] = counts.get(u["id"], 0)
    return _ok(users=users)


# Who may sign in, and with which role, is SOC_LOGIN_EMAILS on the server -- not
# something the console can change. What stays here is the emergency switch
# (disable an account at once, without a deploy), clearing a lockout, and
# resetting a forgotten password.
@soc_bp.route("/socperson/api/users/<int:uid>", methods=["POST"])
@soc_required("admin")
def api_user_update(uid):
    d = _body()
    target = soc_auth.get_user_by_id(uid)
    if not target:
        return _err("No such user.", 404)
    me = soc_auth.current_user()
    action = d.get("action")
    if action in ("deactivate", "activate"):
        if action == "deactivate" and target["id"] == me["id"]:
            return _err("You cannot deactivate your own account.")
        if action == "deactivate" and target["role"] == "admin" and soc_auth.active_admin_count() <= 1:
            return _err("That is the last administrator.")
        soc_auth.update_user(uid, active=(action == "activate"))
        soc_auth.audit(me["username"], f"user_{action}d", target=target["username"], ip=_ip())
    elif action == "unlock":
        soc_auth.unlock(uid)
        soc_auth.audit(me["username"], "user_unlocked", target=target["username"], ip=_ip())
    elif action == "reset_password":
        # A forgotten (or leaked) password: the person sets a new one at their next
        # sign-in, after the emailed code. Not your own -- that is a second person's
        # decision (or scripts/soc_reset_password.py on the server). It also ends
        # every open session of theirs, in case the password was the leak.
        if target["id"] == me["id"]:
            return _err("Another admin has to reset your password.")
        soc_auth.reset_password(uid)
        soc_auth.audit(me["username"], "user_password_reset", target=target["username"],
                       detail="all sessions ended", ip=_ip())
    elif action == "remove_passkeys":
        # A lost or stolen device: none of the person's passkeys signs in any more.
        from utils import soc_passkeys
        soc_passkeys.remove_all(target, me, _ip())
    else:
        return _err("Unknown action.")
    return _ok()


@soc_bp.route("/socperson/api/audit")
@soc_required("admin")
def api_audit():
    from utils.soc_db import read_cursor
    from utils.soc_util import iso
    before = clamp_int(request.args.get("before"), 2 ** 31 - 1, 1, 2 ** 31 - 1)
    with read_cursor("att_master") as cur:
        cur.execute("SELECT id, actor, action, target, detail, ip, created_at FROM soc_audit_log WHERE id < %s "
                    "ORDER BY id DESC LIMIT 200", (before,))
        rows = [{"id": i, "actor": a, "action": ac, "target": t, "detail": d, "ip": ip, "at": iso(ts)}
                for i, a, ac, t, d, ip, ts in cur.fetchall()]
    return _ok(entries=rows, next_before=rows[-1]["id"] if len(rows) == 200 else None)


# ── ban review: automated detections waiting for an analyst ──────────
# (utils/soc_ban_review.py; the console view is soc_ui/soc-banreview.js)
@soc_bp.route("/socperson/api/alerts/triage", methods=["POST"])
@soc_required("analyst")
def api_alert_triage():
    """Acknowledge, close or reopen alerts: {ids: [event id, ...], status, note}."""
    d = _body()
    ok, msg, data = soc_actions.triage_alerts(d.get("ids"), d.get("status"), d.get("note"), _actor(), _ip())
    return _ok(message=msg, **data) if ok else _err(msg)


@soc_bp.route("/socperson/api/ban-reviews")
@soc_required("viewer")
def api_ban_reviews():
    from utils import soc_ban_review
    return _ok(**soc_ban_review.list_reviews(request.args.get("status", "pending")))


@soc_bp.route("/socperson/api/ban-reviews/decide", methods=["POST"])
@soc_required("analyst")
def api_ban_review_decide():
    from utils import soc_ban_review
    d = _body()
    ok, msg = soc_ban_review.decide(d.get("ip"), d.get("action"), _actor(), _ip(),
                                    minutes=d.get("minutes"), days=d.get("days"), note=d.get("note"))
    return _ok(message=msg) if ok else _err(msg)


# ── firewall layers (utils/firewall_events.py; view: soc_ui/soc-firewall.js) ──
_FIREWALL_HOURS = (1, 24, 168, 720)


def _firewall_hours():
    hours = clamp_int(request.args.get("hours"), 24, 1, 720)
    return hours if hours in _FIREWALL_HOURS else 24


@soc_bp.route("/socperson/api/firewall")
@soc_required("viewer")
def api_firewall():
    from utils import firewall_events
    return _ok(**firewall_events.overview(_firewall_hours()))


@soc_bp.route("/socperson/api/firewall/events")
@soc_required("viewer")
def api_firewall_events():
    from utils import firewall_events
    before = request.args.get("before")
    rows = firewall_events.events(
        _firewall_hours(), layer=request.args.get("layer") or None, action=request.args.get("action") or None,
        ip=(request.args.get("ip") or "").strip() or None,
        before_id=clamp_int(before, 0, 1, 2 ** 62) if before else None)
    return _ok(events=rows)


@soc_bp.route("/socperson/api/search")
@soc_required("viewer")
def api_search():
    q = (request.args.get("q") or "").strip()
    return _ok(**soc_queries.global_search(q))


@soc_bp.route("/socperson/api/xdr")
@soc_required("viewer")
def api_xdr():
    hours = clamp_int(request.args.get("hours"), 24, 1, 720)
    return _ok(**soc_queries.xdr_overview(hours))


@soc_bp.route("/socperson/api/alert-channels")
@soc_required("viewer")
def api_alert_channels():
    from utils import alerts as _alerts
    hook = _alerts._WEBHOOK_URL
    hook_ok = bool(hook and hook.startswith(("https://", "http://")))
    recipients = _alerts._alert_recipients()
    return _ok(
        webhook={"configured": hook_ok, "platform": _alerts._PLATFORM, "signed": bool(_alerts._SIGNING_SECRET)},
        email={"configured": bool(recipients), "recipients": len(recipients)},
    )


@soc_bp.route("/socperson/api/alert-channels/test", methods=["POST"])
@soc_required("admin")
def api_alert_channels_test():
    from utils import alerts as _alerts
    hook_ok = bool(_alerts._WEBHOOK_URL and _alerts._WEBHOOK_URL.startswith(("https://", "http://")))
    recipients = _alerts._alert_recipients()
    if not hook_ok and not recipients:
        return _err("No alert channel is configured (set SECURITY_ALERT_WEBHOOK_URL or SECURITY_ALERT_EMAIL).")
    _alerts.send_security_alert(
        "soc.test_alert",
        "INFO",
        f"Test alert triggered from SOC console by {_actor()}",
        ip=_ip(),
    )
    soc_auth.audit(_actor(), "test_alert_channels", detail="sent", ip=_ip())
    return _ok(message="Test alert queued for configured channels.")
