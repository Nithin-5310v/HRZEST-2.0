# -*- coding: utf-8 -*-
"""SIEM correlation rules (utils/siem_correlations.py).

The detection engine (utils/detections.py) watches what HRZEST itself
records, in security_events and the tenant tables. This module adds the same
engine's rules over what the SIEM collectors ship (att_master.siem_events,
utils/siem_ingest.py) -- the rest of the estate: other hosts' SSH logs,
Windows logons, VPNs, firewalls. Same Rule dataclass, same cooldown claim,
same suppressions, same emit, so findings land in the console's Events and
Detections views beside the platform's own.

Rules (all scoped "global": siem_events lives in att_master, not a tenant):

  siem_bruteforce          one source, many SSH/auth failures, one host
  siem_password_spray      one source, many failures across accounts
  siem_sudo_escalation     unusual burst of privilege commands from one host
  siem_win_account_probe   one source failing logons against many accounts (4625)
  siem_win_priv_assign     4672/4732 special-privilege or group-change burst
  siem_web_attack_burst    many high-severity web attack lines from one source
  siem_account_created     new-account events (4720 / useradd) burst
  siem_failed_then_success authentication failed then succeeded from one
                           source (the classic brute-force-then-in)

Each keeps its own threshold env knob (SIEM_DETECT_*), like the platform's
DETECT_* knobs.
"""

import os

from .detections import Rule, evaluate


def _int(name, default):
    try:
        return max(1, int(os.environ.get(name, str(default))))
    except (TypeError, ValueError):
        return default


def _minutes(name, default):
    try:
        return max(1, int(os.environ.get(name, str(default))))
    except (TypeError, ValueError):
        return default


def _rules():
    brute_n = _int("SIEM_DETECT_BRUTE_COUNT", 10)
    spray_accounts = _int("SIEM_DETECT_SPRAY_ACCOUNTS", 5)
    sudo_n = _int("SIEM_DETECT_SUDO_COUNT", 20)
    win_probe_accounts = _int("SIEM_DETECT_WIN_PROBE_ACCOUNTS", 5)
    priv_n = _int("SIEM_DETECT_PRIV_COUNT", 5)
    web_n = _int("SIEM_DETECT_WEB_ATTACK_COUNT", 20)
    accounts_n = _int("SIEM_DETECT_ACCOUNT_COUNT", 3)

    return [
        Rule(
            "siem_bruteforce",
            "ERROR",
            30,
            "global",
            "SELECT src_ip::text, hostname, COUNT(*) FROM att_master.siem_events "
            "WHERE category='auth_failure' AND src_ip IS NOT NULL "
            "AND occurred_at > NOW() - INTERVAL '10 minutes' "
            "GROUP BY src_ip, hostname HAVING COUNT(*) >= %s",
            lambda: (brute_n,),
            lambda r: (
                f"{r[0]}->{r[1]}",
                f"{r[0]} made {r[2]} failed authentication attempts "
                f"against {r[1]} in 10 minutes (SIEM collectors)",
                {"identifier": r[0].split("/")[0], "ip": r[0], "hostname": r[1], "failed_count": r[2]},
            ),
        ),
        Rule(
            "siem_password_spray",
            "ERROR",
            30,
            "global",
            "SELECT src_ip::text, COUNT(DISTINCT account), COUNT(*) FROM att_master.siem_events "
            "WHERE category='auth_failure' AND src_ip IS NOT NULL AND account IS NOT NULL "
            "AND occurred_at > NOW() - INTERVAL '15 minutes' "
            "GROUP BY src_ip HAVING COUNT(DISTINCT account) >= %s",
            lambda: (spray_accounts,),
            lambda r: (
                r[0],
                f"{r[0]} failed authentication against {r[1]} different accounts "
                f"({r[2]} attempts in 15 minutes) -- password spraying",
                {"identifier": r[0].split("/")[0], "ip": r[0], "failed_count": r[2]},
            ),
        ),
        Rule(
            "siem_sudo_escalation",
            "WARNING",
            60,
            "global",
            "SELECT hostname, COUNT(*) FROM att_master.siem_events "
            "WHERE rule='auth.sudo' AND occurred_at > NOW() - INTERVAL '10 minutes' "
            "AND hostname IS NOT NULL GROUP BY hostname HAVING COUNT(*) >= %s",
            lambda: (sudo_n,),
            lambda r: (
                r[0],
                f"{r[1]} sudo commands ran on {r[0]} in 10 minutes",
                {"hostname": r[0], "count": r[1]},
            ),
        ),
        Rule(
            "siem_win_account_probe",
            "ERROR",
            30,
            "global",
            "SELECT src_ip::text, COUNT(DISTINCT account), COUNT(*) FROM att_master.siem_events "
            "WHERE rule='win.4625' AND src_ip IS NOT NULL AND account IS NOT NULL "
            "AND occurred_at > NOW() - INTERVAL '15 minutes' "
            "GROUP BY src_ip HAVING COUNT(DISTINCT account) >= %s",
            lambda: (win_probe_accounts,),
            lambda r: (
                r[0],
                f"{r[0]} failed Windows logons against {r[1]} different accounts "
                f"({r[2]} attempts in 15 minutes)",
                {"identifier": r[0].split("/")[0], "ip": r[0], "failed_count": r[2]},
            ),
        ),
        Rule(
            "siem_win_priv_assign",
            "WARNING",
            60,
            "global",
            "SELECT hostname, COUNT(*) FROM att_master.siem_events "
            "WHERE rule IN ('win.4672','win.4732','win.7045') "
            "AND occurred_at > NOW() - INTERVAL '30 minutes' AND hostname IS NOT NULL "
            "GROUP BY hostname HAVING COUNT(*) >= %s",
            lambda: (priv_n,),
            lambda r: (
                r[0],
                f"{r[1]} special-privilege / group-change / service-install events "
                f"on {r[0]} in 30 minutes",
                {"hostname": r[0], "count": r[1]},
            ),
        ),
        Rule(
            "siem_web_attack_burst",
            "ERROR",
            30,
            "global",
            "SELECT src_ip::text, array_agg(DISTINCT rule), COUNT(*) FROM att_master.siem_events "
            "WHERE severity IN ('high','medium') AND kind='web' AND src_ip IS NOT NULL "
            "AND occurred_at > NOW() - INTERVAL '15 minutes' "
            "GROUP BY src_ip HAVING COUNT(*) >= %s",
            lambda: (web_n,),
            lambda r: (
                r[0],
                f"{r[0]} sent {r[2]} flagged web requests in 15 minutes "
                f"(rules: {', '.join(sorted(set(r[1] or []))) or 'various'})",
                {"identifier": r[0].split("/")[0], "ip": r[0], "count": r[2]},
            ),
        ),
        Rule(
            "siem_account_created",
            "WARNING",
            _minutes("SIEM_DETECT_ACCOUNT_COOLDOWN", 240),
            "global",
            "SELECT hostname, array_agg(DISTINCT account), COUNT(*) FROM att_master.siem_events "
            "WHERE rule IN ('win.4720','auth.user_added') "
            "AND occurred_at > NOW() - INTERVAL '30 minutes' AND hostname IS NOT NULL "
            "GROUP BY hostname HAVING COUNT(*) >= %s",
            lambda: (accounts_n,),
            lambda r: (
                r[0],
                f"{r[2]} new accounts created on {r[0]} in 30 minutes "
                f"({', '.join(a for a in (r[1] or []) if a) or 'names unknown'})",
                {"hostname": r[0], "count": r[2]},
            ),
        ),
        Rule(
            # The classic kill chain: failures from a source, then a success from
            # the SAME source within the same window. Self-join, both halves.
            "siem_failed_then_success",
            "ERROR",
            60,
            "global",
            "SELECT f.src_ip::text, f.hostname, COUNT(DISTINCT f.account), MAX(s.occurred_at)::text "
            "FROM att_master.siem_events f JOIN att_master.siem_events s ON s.src_ip = f.src_ip AND s.category='auth_success' "
            "AND s.occurred_at >= f.occurred_at "
            "WHERE f.category='auth_failure' AND f.src_ip IS NOT NULL "
            "AND f.occurred_at > NOW() - INTERVAL '30 minutes' "
            "GROUP BY f.src_ip, f.hostname",
            lambda: (),
            lambda r: (
                f"{r[0]}->{r[1]}",
                f"{r[0]} failed authentication "
                f"({r[2]} accounts) and then succeeded on {r[1]} -- possible "
                f"brute-force success",
                {"ip": r[0], "hostname": r[1]},
            ),
        ),
    ]


SIEM_RULES = _rules()


def run_siem_rules(cursor, emit=None, report=None):
    """Evaluate every SIEM correlation rule on `cursor` (att_master
    search_path). Same contract as detections.run_global: findings out,
    failures into the report when one is given."""
    out = []
    for rule in SIEM_RULES:
        if report is None:
            out.extend(evaluate(cursor, rule, None, emit))
            continue
        report.rules_run += 1
        try:
            out.extend(evaluate(cursor, rule, None, emit))
        except Exception as exc:
            report.failed(rule.name, "platform", exc)
    return out
