# -*- coding: utf-8 -*-
"""How fast the SOC responds: time to acknowledge and to resolve alerts and
cases, against targets per severity, and what is overdue right now.

  MTTA  mean (we show the median and the 90th percentile, which say more than a
        mean skewed by one weekend) time from an alert being raised to someone
        acknowledging or closing it; for a case, from its opening to the first
        thing a person did on it.
  MTTR  time from raised / opened to closed (alerts) or resolved / false
        positive (cases).

Alerts are the console's (soc_queries.ALERT_SQL over the genuine events of
soc_scope.events_cte), in three classes:

  critical  CRITICAL events, and detections at ERROR (the rules that page)
  high      other ERROR events (WAF blocks, injection attempts, ...)
  medium    detections at WARNING

Targets are minutes to acknowledge and hours to resolve, per class (cases use
their own severity), from SOC_SLA_ACK_MINUTES and SOC_SLA_RESOLVE_HOURS, e.g.
"critical=15,high=60". An alert or case past its target with nothing done is
overdue; one still within it is pending and left out of the percentages.

Read-only; the times are written by soc_actions.triage_alerts, update_case
and add_note (att_master.soc_alert_states.acknowledged_at / closed_at,
soc_cases.first_response_at).
"""
import os

from utils import soc_scope
from utils.soc_db import read_cursor
from utils.soc_util import clamp_int, iso

WINDOWS = (7, 30, 90)
OVERDUE_DAYS = 7              # how far back "overdue now" looks (the alert badge's window)
OVERDUE_LIMIT = 50
CLASSES = ("critical", "high", "medium")
CASE_SEVERITIES = ("critical", "high", "medium", "low")
ACK_MINUTES = {"critical": 15, "high": 60, "medium": 240, "low": 1440}
RESOLVE_HOURS = {"critical": 4, "high": 24, "medium": 72, "low": 168}


def _class_sql(t=""):
    """The alert class of a row of ev (soc_scope.events_cte); `t` is its alias."""
    p = t + "." if t else ""
    return (f"CASE WHEN {p}level = 'CRITICAL' OR ({p}event_type LIKE 'detection.%%' AND {p}level = 'ERROR') "
            f"THEN 'critical' WHEN {p}level = 'ERROR' THEN 'high' ELSE 'medium' END")


def _targets(env, defaults):
    """{severity: number} from 'critical=15,high=60', falling back per severity."""
    out = dict(defaults)
    for part in os.environ.get(env, "").split(","):
        name, _, value = part.partition("=")
        name = name.strip().lower()
        if name in out:
            try:
                out[name] = max(1, int(value))
            except ValueError:
                pass
    return out


def targets():
    """-> {severity: {"ack_minutes": n, "resolve_hours": n}}."""
    ack, res = _targets("SOC_SLA_ACK_MINUTES", ACK_MINUTES), _targets("SOC_SLA_RESOLVE_HOURS", RESOLVE_HOURS)
    return {s: {"ack_minutes": ack[s], "resolve_hours": res[s]} for s in ack}


def _target_rows(sevs):
    """VALUES rows (severity, ack seconds, resolve seconds) and their parameters."""
    t = targets()
    sql = "(VALUES " + ", ".join(["(%s, %s, %s)"] * len(sevs)) + ") t(sev, ack_s, res_s)"
    params = []
    for s in sevs:
        params += [s, t[s]["ack_minutes"] * 60, t[s]["resolve_hours"] * 3600]
    return sql, params


def _since(later, earlier):
    """Seconds from `earlier` to `later`, never negative, NULL while `later` is
    NULL (not done yet). GREATEST alone ignores a NULL and would turn "not
    acknowledged" into "acknowledged at once"."""
    return f"CASE WHEN {later} IS NOT NULL THEN GREATEST(0, EXTRACT(EPOCH FROM {later} - {earlier}))::float8 END"


def _seconds(v):
    return None if v is None else int(round(float(v)))


def _pct(met, breached):
    done = (met or 0) + (breached or 0)
    return round(100.0 * (met or 0) / done) if done else None


# The same statistics for alerts and cases: x has sev, ack_s / res_s (seconds to
# acknowledge / resolve, NULL while not done), age_s, and the targets t.ack_s / t.res_s.
_STATS = (
    "SELECT x.sev, COUNT(*), "
    "COUNT(x.ack), percentile_cont(0.5) WITHIN GROUP (ORDER BY x.ack), "
    "percentile_cont(0.9) WITHIN GROUP (ORDER BY x.ack), "
    "COUNT(*) FILTER (WHERE x.ack <= t.ack_s), "
    "COUNT(*) FILTER (WHERE x.ack > t.ack_s OR (x.ack IS NULL AND x.age > t.ack_s)), "
    "COUNT(x.res), percentile_cont(0.5) WITHIN GROUP (ORDER BY x.res), "
    "percentile_cont(0.9) WITHIN GROUP (ORDER BY x.res), "
    "COUNT(*) FILTER (WHERE x.res <= t.res_s), "
    "COUNT(*) FILTER (WHERE x.res > t.res_s OR (x.res IS NULL AND x.age > t.res_s)), "
    "MAX(t.ack_s), MAX(t.res_s) "
)


def _shape(rows, order):
    by = {}
    for (sev, n, acked, ack_med, ack_p90, ack_met, ack_late, done, res_med, res_p90, res_met, res_late,
         ack_t, res_t) in rows:
        by[sev] = {"severity": sev, "count": n, "acknowledged": acked, "ack_median_s": _seconds(ack_med),
                   "ack_p90_s": _seconds(ack_p90), "ack_met": ack_met, "ack_breached": ack_late,
                   "ack_within_pct": _pct(ack_met, ack_late), "resolved": done, "resolve_median_s": _seconds(res_med),
                   "resolve_p90_s": _seconds(res_p90), "resolve_met": res_met, "resolve_breached": res_late,
                   "resolve_within_pct": _pct(res_met, res_late), "ack_target_s": int(ack_t), "resolve_target_s": int(res_t)}
    return [by[s] for s in order if s in by]


def _total(rows):
    """Everything together: counts and SLA percentages added up (medians are per severity)."""
    keys = ("count", "acknowledged", "ack_met", "ack_breached", "resolved", "resolve_met", "resolve_breached")
    out = {k: sum(r[k] for r in rows) for k in keys}
    out["ack_within_pct"] = _pct(out["ack_met"], out["ack_breached"])
    out["resolve_within_pct"] = _pct(out["resolve_met"], out["resolve_breached"])
    return out


# ── the report ───────────────────────────────────────────────────────
def report(days=None):
    days = clamp_int(days, 30, 1, max(WINDOWS))
    days = days if days in WINDOWS else 30
    hours = max(days, OVERDUE_DAYS) * 24
    tsql, tparams = _target_rows(CLASSES)
    with read_cursor("public", timeout_ms=15000) as cur:
        ev, ep = soc_scope.events_cte(cur, hours)
        alerts = (
            "SELECT e.id, e.event_type, e.level, e.message, e.identifier, e.ip, e.created_at, e.tenant, "
            + _class_sql("e") + " AS sev, "
            "s.status, s.acknowledged_at, s.acknowledged_by, s.closed_at, "
            + _since("s.acknowledged_at", "e.created_at") + " AS ack, "
            + _since("s.closed_at", "e.created_at") + " AS res, "
            "EXTRACT(EPOCH FROM NOW() - e.created_at)::float8 AS age "
            "FROM ev e LEFT JOIN att_master.soc_alert_states s ON s.event_id = e.id "
            "WHERE (e.event_type LIKE 'detection.%%' OR e.level IN ('ERROR','CRITICAL')) ")
        cur.execute(ev + ", a AS (" + alerts + "AND e.created_at >= NOW() - (%s * INTERVAL '1 day')) "  # nosec B608
                    + _STATS + "FROM a x JOIN " + tsql + " ON t.sev = x.sev GROUP BY x.sev", ep + [days] + tparams)
        alert_rows = _shape(cur.fetchall(), CLASSES)
        # Who acknowledges, and how fast.
        cur.execute(ev + ", a AS (" + alerts + "AND e.created_at >= NOW() - (%s * INTERVAL '1 day')) "  # nosec B608
                    "SELECT acknowledged_by, COUNT(*), percentile_cont(0.5) WITHIN GROUP (ORDER BY ack), "
                    "COUNT(closed_at) FROM a WHERE acknowledged_by IS NOT NULL "
                    "GROUP BY acknowledged_by ORDER BY 2 DESC LIMIT 20", ep + [days])
        people = [{"analyst": who, "acknowledged": n, "ack_median_s": _seconds(med), "closed": closed}
                  for who, n, med, closed in cur.fetchall()]
        # Overdue now: not acknowledged past the target, or acknowledged and still
        # open past the resolve target. The most urgent class first, then oldest.
        cur.execute(ev + ", a AS (" + alerts + "AND e.created_at >= NOW() - (%s * INTERVAL '1 day')) "  # nosec B608
                    "SELECT x.id, x.event_type, x.level, x.message, x.identifier, x.ip, x.created_at, x.tenant, x.sev, "
                    "x.status, x.acknowledged_by, x.age, t.ack_s, t.res_s, "
                    "CASE WHEN x.ack IS NULL THEN 'acknowledge' ELSE 'resolve' END FROM a x JOIN " + tsql +
                    " ON t.sev = x.sev WHERE (x.ack IS NULL AND x.age > t.ack_s) "
                    "OR (x.ack IS NOT NULL AND x.res IS NULL AND x.age > t.res_s) "
                    "ORDER BY array_position(ARRAY['critical','high','medium'], x.sev), x.created_at LIMIT %s",
                    ep + [OVERDUE_DAYS] + tparams + [OVERDUE_LIMIT])
        overdue = [_overdue_alert(r) for r in cur.fetchall()]
        cur.execute(ev + ", a AS (" + alerts + "AND e.created_at >= NOW() - (%s * INTERVAL '1 day')) "  # nosec B608
                    "SELECT x.sev, COUNT(*) FROM a x JOIN " + tsql + " ON t.sev = x.sev "
                    "WHERE (x.ack IS NULL AND x.age > t.ack_s) OR (x.ack IS NOT NULL AND x.res IS NULL AND x.age > t.res_s) "
                    "GROUP BY x.sev", ep + [OVERDUE_DAYS] + tparams)
        overdue_counts = dict(cur.fetchall())
    cases = _cases(days)
    return {"days": days, "windows": list(WINDOWS), "targets": targets(), "overdue_days": OVERDUE_DAYS,
            "alerts": {"by_severity": alert_rows, "total": _total(alert_rows), "by_analyst": people},
            "cases": cases["stats"],
            "overdue": {"alerts": overdue, "alert_counts": {c: overdue_counts.get(c, 0) for c in CLASSES},
                        "cases": cases["overdue"]}}


def _overdue_alert(r):
    from utils import soc_taxonomy as tax
    (eid, et, level, msg, ident, ip, at, tenant, sev, status, by, age, ack_t, res_t, late) = r
    return {"id": eid, "event_type": et, "label": tax.classify(et, level)["label"], "level": level, "message": msg,
            "identifier": ident, "ip": ip, "created_at": iso(at), "company": tenant, "severity": sev,
            "status": status or "new", "acknowledged_by": by, "age_s": _seconds(age), "late_for": late,
            "late_by_s": _seconds(float(age) - float(ack_t if late == "acknowledge" else res_t))}


def _cases(days):
    tsql, tparams = _target_rows(CASE_SEVERITIES)
    base = ("SELECT c.id, c.title, c.severity AS sev, c.status, c.assignee, c.created_by, c.created_at, "
            + _since("c.first_response_at", "c.created_at") + " AS ack, "
            "CASE WHEN c.status IN ('resolved','false_positive') "
            "  THEN " + _since("COALESCE(c.closed_at, c.updated_at)", "c.created_at") + " END AS res, "
            "EXTRACT(EPOCH FROM NOW() - c.created_at)::float8 AS age FROM soc_cases c ")
    with read_cursor("att_master") as cur:
        cur.execute("WITH a AS (" + base + "WHERE c.created_at >= NOW() - (%s * INTERVAL '1 day')) "  # nosec B608
                    + _STATS + "FROM a x JOIN " + tsql + " ON t.sev = x.sev GROUP BY x.sev", [days] + tparams)
        rows = _shape(cur.fetchall(), CASE_SEVERITIES)
        # Every open case past a target, however old: a case does not age out.
        cur.execute("WITH a AS (" + base + "WHERE c.status IN ('open','investigating','contained')) "  # nosec B608
                    "SELECT x.id, x.title, x.sev, x.status, x.assignee, x.created_by, x.created_at, x.age, t.ack_s, "
                    "t.res_s, CASE WHEN x.ack IS NULL THEN 'respond' ELSE 'resolve' END FROM a x JOIN " + tsql +
                    " ON t.sev = x.sev WHERE (x.ack IS NULL AND x.age > t.ack_s) OR x.age > t.res_s "
                    "ORDER BY array_position(ARRAY['critical','high','medium','low'], x.sev), x.created_at LIMIT %s",
                    tparams + [OVERDUE_LIMIT])
        overdue = [{"id": i, "title": title, "severity": sev, "status": st, "assignee": who, "created_by": by,
                    "created_at": iso(at), "age_s": _seconds(age), "late_for": late,
                    "late_by_s": _seconds(float(age) - float(ack_t if late == "respond" else res_t))}
                   for i, title, sev, st, who, by, at, age, ack_t, res_t, late in cur.fetchall()]
    return {"stats": {"by_severity": rows, "total": _total(rows)}, "overdue": overdue}


# ── the header ───────────────────────────────────────────────────────
def overdue_now():
    """What the header shows: critical alerts nobody acknowledged within their
    target (last OVERDUE_DAYS), and critical or high cases nobody has responded
    to within theirs. Two counts, cached briefly like the alert badge; a triage
    or case change clears the cache (soc_actions._invalidate)."""
    from utils.soc_queries import ALERTS_NEW_TTL, _cached
    return _cached(("overdue_now",), _overdue_now, ALERTS_NEW_TTL)


def _overdue_now():
    t = targets()
    with read_cursor("public") as cur:
        ev, ep = soc_scope.events_cte(cur, OVERDUE_DAYS * 24)
        cur.execute(ev + "SELECT COUNT(*) FROM ev WHERE created_at >= NOW() - (%s * INTERVAL '1 day') "  # nosec B608
                    "AND " + _class_sql() + " = 'critical' "
                    "AND created_at < NOW() - (%s * INTERVAL '1 minute') "
                    "AND NOT EXISTS (SELECT 1 FROM att_master.soc_alert_states s WHERE s.event_id = ev.id "
                    "AND s.acknowledged_at IS NOT NULL)",
                    ep + [OVERDUE_DAYS, t["critical"]["ack_minutes"]])
        alerts = cur.fetchone()[0]
    with read_cursor("att_master") as cur:
        cur.execute("SELECT COUNT(*) FROM soc_cases WHERE status IN ('open','investigating','contained') "
                    "AND first_response_at IS NULL AND ((severity = 'critical' AND created_at < NOW() - (%s * INTERVAL "
                    "'1 minute')) OR (severity = 'high' AND created_at < NOW() - (%s * INTERVAL '1 minute')))",
                    (t["critical"]["ack_minutes"], t["high"]["ack_minutes"]))
        cases = cur.fetchone()[0]
    return {"alerts": alerts, "cases": cases, "ack_minutes": t["critical"]["ack_minutes"]}
