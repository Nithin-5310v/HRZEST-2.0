"""SIEM ingest (utils/siem_ingest.py, blueprints/siem_ingest.py):

* the signed collector channel: POST /webhooks/ingest/events,
  GET /webhooks/ingest/health, closed without SIEM_INGEST_SECRET
* line parsing and normalization (utils/siem_ingest.py's own smoke tests
  cover the parsers without a database; these prove it against the real
  tables and through HTTP)
* the SOC console's SIEM endpoints (/socperson/api/siem*)
"""

import json
import time

import pytest

from utils import siem_ingest

from tests import test_soc_console as _console

soc = _console.soc
_fresh_soc_state = _console._fresh_soc_state

SECRET = "g" * 40
COLLECTOR = "host-collector-1"


@pytest.fixture(autouse=True)
def _clean(db_engine, monkeypatch):
    monkeypatch.setenv("SIEM_INGEST_SECRET", SECRET)

    def clear():
        cur = db_engine.cursor()
        cur.execute("DELETE FROM att_master.siem_events")
        cur.execute("DELETE FROM att_master.siem_collectors")
        db_engine.commit()
        cur.close()

    clear()
    yield
    clear()


def signed(payload=None, *, secret=SECRET, ts=None, message=None):
    body = json.dumps(payload).encode() if payload is not None else b""
    ts = str(int(time.time())) if ts is None else ts
    sig = siem_ingest.sign(message if message is not None else body, ts, secret)
    return body, {
        siem_ingest.TIMESTAMP_HEADER: ts,
        siem_ingest.SIGNATURE_HEADER: "sha256=" + sig,
    }


_MON = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
        "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def stamp(seconds_ago=300):
    """An RFC 3164 timestamp a few minutes back. The console's views read the
    last 24 hours, so a fixed date would age out of them a day later."""
    t = time.localtime(time.time() - seconds_ago)
    return "%s %2d %s" % (_MON[t.tm_mon - 1], t.tm_mday, time.strftime("%H:%M:%S", t))


def post_lines(client, lines, collector=COLLECTOR, hostname="web01", **kw):
    payload = {"collector": collector, "hostname": hostname, "lines": lines}
    body, headers = signed(payload, **kw)
    return client.post(
        siem_ingest.EVENTS_PATH,
        data=body,
        content_type="application/json",
        headers=headers,
        environ_overrides={"REMOTE_ADDR": "127.0.0.1"},
    )


def db_rows(db_engine, where="TRUE", params=()):
    cur = db_engine.cursor()
    cur.execute(
        "SELECT kind, category, severity, src_ip::text, account, message, rule, collector "
        "FROM att_master.siem_events WHERE " + where + " ORDER BY id",
        params,
    )
    out = cur.fetchall()
    cur.close()
    return out


# ── the channel ──────────────────────────────────────────────────────
def test_channel_closed_without_secret(client, monkeypatch):
    monkeypatch.delenv("SIEM_INGEST_SECRET", raising=False)
    body, headers = signed({"collector": "x", "lines": []})
    assert (
        client.post(
            siem_ingest.EVENTS_PATH,
            data=body,
            content_type="application/json",
            headers=headers,
            environ_overrides={"REMOTE_ADDR": "127.0.0.1"},
        ).status_code
        == 404
    )
    assert (
        client.get(
            siem_ingest.HEALTH_PATH,
            headers=headers,
            environ_overrides={"REMOTE_ADDR": "127.0.0.1"},
        ).status_code
        == 404
    )


def test_health_and_bad_signature(client):
    assert (
        client.get(
            siem_ingest.HEALTH_PATH,
            headers=signed(None, message=siem_ingest.health_message())[1],
            environ_overrides={"REMOTE_ADDR": "127.0.0.1"},
        ).get_json()["ok"]
        is True
    )
    body, headers = signed(
        {"collector": COLLECTOR, "lines": ["hello"]}, ts=str(int(time.time()) - 4000)
    )
    resp = client.post(
        siem_ingest.EVENTS_PATH,
        data=body,
        content_type="application/json",
        headers=headers,
        environ_overrides={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert resp.status_code == 401  # outside the 5-minute skew window


def test_batch_ingest_end_to_end(client, db_engine):
    lines = [
        "Dec 15 09:12:01 web01 sshd[4321]: Failed password for invalid user admin from 203.0.113.7 port 40222 ssh2",
        "Dec 15 09:15:00 web01 sudo: alice : TTY=pts/0 ; COMMAND=/bin/systemctl restart nginx",
        "<134>Dec 15 09:14:00 fw01 kernel: [UFW BLOCK] SRC=203.0.113.99 DPT=22 PROTO=TCP",
    ]
    resp = post_lines(client, lines)
    assert resp.get_json() == {"ok": True, "accepted": 3, "rejected": 0}
    rows = db_rows(db_engine)
    assert [r[0] for r in rows] == ["ssh", "auth", "firewall"]
    assert rows[0][3] in ("203.0.113.7", "203.0.113.7/32") and rows[0][4] == "admin"
    assert rows[1][4] == "alice" and rows[1][6] == "auth.sudo"
    # the collector's heartbeat went up
    cur = db_engine.cursor()
    cur.execute(
        "SELECT events_total FROM att_master.siem_collectors WHERE collector=%s",
        (COLLECTOR,),
    )
    assert cur.fetchone()[0] == 3
    cur.close()


def test_unknown_lines_kept_as_raw(client, db_engine):
    resp = post_lines(client, ["totally unfamiliar line format 2026"])
    assert resp.get_json()["accepted"] == 1
    rows = db_rows(db_engine)
    assert rows[0][0] == "raw" and "unfamiliar" in rows[0][5]


def test_invalid_batches_refused(client, db_engine):
    assert post_lines(client, [], collector="BAD NAME!").status_code == 400
    body, headers = signed({"collector": COLLECTOR, "lines": "nope"})
    assert (
        client.post(
            siem_ingest.EVENTS_PATH,
            data=body,
            content_type="application/json",
            headers=headers,
            environ_overrides={"REMOTE_ADDR": "127.0.0.1"},
        ).status_code
        == 400
    )
    assert db_rows(db_engine) == []


# ── syslog timestamps (utils/siem_ingest._syslog_epoch) ──────────────
def test_iso_and_rfc5424_timestamps_are_read():
    """ISO 8601 stamps (rsyslog's high-precision file format, the default
    for /var/log/auth.log on current Ubuntu) and RFC 5424 headers keep the
    line's own time and its process tag."""
    import datetime as _dt

    want = _dt.datetime(2026, 12, 16, 9, 12, 1, tzinfo=_dt.timezone.utc).timestamp()
    for line in (
        "2026-12-16T09:12:01Z web01 sshd[4321]: Failed password for root from 203.0.113.7 port 22 ssh2",
        "2026-12-16T14:42:01.250000+05:30 web01 sshd[4321]: Failed password for root from 203.0.113.7 port 22 ssh2",
        "<38>1 2026-12-16T09:12:01Z web01 sshd 4321 - - Failed password for root from 203.0.113.7 port 22 ssh2",
    ):
        assert int(siem_ingest._syslog_epoch(line)) == int(want), line
        row = siem_ingest.normalize_line(line, COLLECTOR, "web01", now=want + 3600)
        assert row["kind"] == "ssh", line
        assert int(row["occurred_at"]) == int(want), line


def test_rfc3164_year_comes_from_the_reading_clock():
    import datetime as _dt

    def read(line, at):
        return _dt.datetime.fromtimestamp(siem_ingest._syslog_epoch(line, at))

    jan1 = _dt.datetime(2027, 1, 1, 0, 5).timestamp()
    # a Dec 31 line read just after midnight is last year's, not 12 months ahead
    assert read("Dec 31 23:59:00 web01 sshd[1]: x", jan1) == _dt.datetime(2026, 12, 31, 23, 59)
    assert read("Jan  1 00:01:00 web01 sshd[1]: x", jan1) == _dt.datetime(2027, 1, 1, 0, 1)
    # a little clock skew ahead is not a year back
    assert read("Jan  1 03:00:00 web01 sshd[1]: x", jan1) == _dt.datetime(2027, 1, 1, 3, 0)
    # the year is the reading clock's, not the wall clock's
    mid = _dt.datetime(2025, 6, 1, 12, 0).timestamp()
    assert read("Jun  1 11:00:00 web01 sshd[1]: x", mid) == _dt.datetime(2025, 6, 1, 11, 0)


# ── the console's SIEM view ──────────────────────────────────────────
def test_console_siem_endpoints(db_engine, soc):
    siem_ingest.ingest(
        {
            "collector": COLLECTOR,
            "hostname": "web01",
            "lines": [
                stamp(600) + " web01 sshd[4321]: Failed password for root from 203.0.113.7 port 40222 ssh2",
                stamp(300) + " dc01 Windows: EventID 4625: Logon failed. Account Name: bob",
                "noise line that stays raw",
            ],
        }
    )
    c, _ = soc("viewer1", "viewer")
    counts = c.get("/socperson/api/siem").get_json()
    assert counts["ok"] and counts["total"] == 3
    assert counts["by_kind"]["ssh"] == 1 and counts["by_kind"]["windows"] == 1
    assert counts["collectors"][0]["collector"] == COLLECTOR
    events = c.get("/socperson/api/siem/events", query_string={"kind": "ssh"}).get_json()
    assert events["ok"] and len(events["events"]) == 1
    assert events["events"][0]["rule"] == "ssh.failed_password"
    hunt = c.get("/socperson/api/siem/events", query_string={"q": "4625"}).get_json()
    assert hunt["ok"] and len(hunt["events"]) == 1 and hunt["events"][0]["kind"] == "windows"


def test_csv_export_is_analyst_only(db_engine, soc):
    import csv as _csv
    import io as _io

    siem_ingest.ingest(
        {"collector": COLLECTOR, "hostname": "web01", "lines": [
            stamp() + " web01 sshd[4321]: Failed password for root from 203.0.113.7 port 40222 ssh2"]})
    viewer, _ = soc("vic", "viewer")
    assert viewer.get("/socperson/api/siem/events.csv").status_code == 403
    ann, _ = soc("ann", "analyst")
    resp = ann.get("/socperson/api/siem/events.csv")
    assert resp.status_code == 200
    rows = list(_csv.reader(_io.StringIO(resp.get_data(as_text=True))))
    assert rows[0][0] == "id" and len(rows) == 2


# ── correlation rules (utils/siem_correlations.py) ───────────────────
def _run_siem_rules(emit_box, record=False):
    """Evaluate the SIEM rules on the test database; findings into emit_box.
    record=True also hands each finding to the real log_security_event, as
    the detection scheduler does (utils/detections.evaluate's default emit),
    so it lands in public.security_events."""
    import json as _json
    from database import get_db_connection
    from utils.siem_correlations import run_siem_rules
    from utils.detections import RunReport

    def emit(event_type, message, **extra):
        emit_box.append({"event_type": event_type, "message": message, **extra})
        if record:
            from extensions import log_security_event
            log_security_event(event_type, message, **extra)

    db = get_db_connection()
    cur = db.cursor()
    try:
        report = RunReport()
        findings = run_siem_rules(cur, emit, report)
        db.commit()
        assert not report.errors, _json.dumps(report.errors)
        return findings
    finally:
        cur.close()
        db.close()


def test_siem_bruteforce_fires_and_cooldowns(client, db_engine):
    # a clean run finds nothing
    box: list = []
    findings = _run_siem_rules(box)
    assert findings == [] and box == []
    # one source hammers auth failures against one host
    cur = db_engine.cursor()
    for i in range(12):
        cur.execute("INSERT INTO att_master.siem_events (occurred_at, kind, category, severity, src_ip, "
                    "account, hostname, message, rule, collector) "
                    "VALUES (NOW(), 'ssh', 'auth_failure', 'medium', %s, %s, 'web01', 'failed', "
                    "'ssh.failed_password', %s)", ("203.0.113.7", f"u{i}", COLLECTOR))
    db_engine.commit()
    cur.close()
    box: list = []
    findings = _run_siem_rules(box)
    names = [f["rule"] for f in findings]
    assert "siem_bruteforce" in names
    # the cooldown claim means an immediate second run fires nothing new
    box2: list = []
    findings2 = _run_siem_rules(box2)
    assert "siem_bruteforce" not in [f["rule"] for f in findings2]


def test_failed_then_success_fires(client, db_engine):
    cur = db_engine.cursor()
    for i in range(4):
        cur.execute("INSERT INTO att_master.siem_events (occurred_at, kind, category, severity, src_ip, "
                    "account, hostname, message, rule, collector) "
                    "VALUES (NOW(), 'ssh', 'auth_failure', 'medium', %s, %s, 'web01', 'failed', "
                    "'ssh.failed_password', %s)", ("198.51.100.9", f"svc{i}", COLLECTOR))
    cur.execute("INSERT INTO att_master.siem_events (occurred_at, kind, category, severity, src_ip, "
                "account, hostname, message, rule, collector) "
                "VALUES (NOW(), 'ssh', 'auth_success', 'info', '198.51.100.9', 'deploy', 'web01', "
                "'accepted', 'ssh.accepted_password', %s)", (COLLECTOR,))
    db_engine.commit()
    cur.close()
    box: list = []
    findings = _run_siem_rules(box)
    assert "siem_failed_then_success" in [f["rule"] for f in findings]


def test_siem_rules_open_cases_like_platform_rules(client, db_engine):
    """An ERROR SIEM finding is recorded as a security event and, like the
    platform's own detections, can be worked as a case."""
    from utils.async_writer import _write_queue
    _write_queue.join()          # previous tests' emits drained first
    cur = db_engine.cursor()
    for i in range(12):
        cur.execute("INSERT INTO att_master.siem_events (occurred_at, kind, category, severity, src_ip, "
                    "account, hostname, message, rule, collector) "
                    "VALUES (NOW(), 'ssh', 'auth_failure', 'medium', %s, %s, 'web01', 'failed', "
                    "'ssh.failed_password', %s)", ("203.0.113.7", f"a{i}", COLLECTOR))
    db_engine.commit()
    cur.close()
    box: list = []
    findings = _run_siem_rules(box, record=True)
    assert "siem_bruteforce" in [f["rule"] for f in findings], findings
    assert any(e["event_type"] == "detection.siem_bruteforce" for e in box)
    # the emit went through the real logger; drain the queue, then the row is
    # in public.security_events beside the platform's own detections
    from utils.async_writer import _write_queue
    _write_queue.join()
    cur = db_engine.cursor()
    cur.execute("SELECT COUNT(*) FROM public.security_events WHERE event_type='detection.siem_bruteforce' "
                "AND identifier LIKE '203.0.113.7%'")
    assert cur.fetchone()[0] >= 1
    cur.close()
