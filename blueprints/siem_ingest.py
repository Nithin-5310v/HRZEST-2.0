# -*- coding: utf-8 -*-
"""Signed channel between SIEM collectors and the app.

  POST /webhooks/ingest/events    a collector ships a batch of raw log lines
                                  (syslog forwards, agents, file tails) for
                                  parsing and normalization
  GET  /webhooks/ingest/health    a collector checks the channel is open
                                  (cheap, and confirms the signature works
                                  before the first real batch)

Both are server-to-server: no session, no tenant. Authenticated by an
HMAC-SHA256 over `<timestamp>.<body>` (for the GET, `<timestamp>.GET <path>`)
keyed with SIEM_INGEST_SECRET, with a 5-minute skew window; the same scheme
as the firewall channel (utils/firewall_events.py). Without a secret of at
least 32 characters both answer 404, as an unknown webhook provider does, so
nothing is reachable until an operator opts in.

CSRF: exempt, like every /webhooks/ path (app_setup/csrf_csp.py).
"""
from flask import Blueprint, jsonify, request

from extensions import limiter, log_security_event
from utils import siem_ingest

siem_ingest_bp = Blueprint("siem_ingest", __name__)

MAX_BODY_BYTES = 4 * 1024 * 1024      # 2000 lines of 2000 chars each


def _signature_ok(message):
    key = siem_ingest.secret()
    if not key:
        return None             # channel closed
    return siem_ingest.verify(
        message,
        request.headers.get(siem_ingest.TIMESTAMP_HEADER, ""),
        request.headers.get(siem_ingest.SIGNATURE_HEADER, ""),
        key,
    )


def _refused():
    log_security_event("siem.ingest_signature_invalid", "SIEM collector request with a bad signature",
                       level="ERROR")
    return jsonify({"ok": False}), 401


@siem_ingest_bp.route(siem_ingest.EVENTS_PATH, methods=["POST"])
@limiter.limit("240 per minute")
def report_events():
    if request.content_length is not None and request.content_length > MAX_BODY_BYTES:
        return jsonify({"ok": False, "msg": "Report too large."}), 413
    raw = request.get_data(cache=True)
    if len(raw) > MAX_BODY_BYTES:
        return jsonify({"ok": False, "msg": "Report too large."}), 413
    ok = _signature_ok(raw)
    if ok is None:
        return jsonify({"ok": False}), 404
    if not ok:
        return _refused()
    payload = request.get_json(silent=True)
    accepted, result = siem_ingest.ingest(payload)
    if not accepted:
        return jsonify({"ok": False, "msg": result}), 400
    return jsonify({"ok": True, **result})


@siem_ingest_bp.route(siem_ingest.HEALTH_PATH, methods=["GET"])
@limiter.limit("60 per minute")
def health():
    ok = _signature_ok(siem_ingest.health_message())
    if ok is None:
        return jsonify({"ok": False}), 404
    if not ok:
        return _refused()
    return jsonify({"ok": True})
