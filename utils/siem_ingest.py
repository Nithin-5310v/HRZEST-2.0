# -*- coding: utf-8 -*-
"""SIEM ingest: parse third-party log lines into normalized events.

The SOC console reads what HRZEST itself records (blueprints/soc.py) plus the
firewall agent's reports (utils/firewall_events.py). This module is the step
beyond both: a collector for logs HRZEST does not produce, so the console can
see the rest of the estate -- other hosts' auth logs, firewalls, VPNs,
Windows logons -- the defining capability of a SIEM.

Lines arrive at POST /webhooks/ingest/events (blueprints/siem_ingest_bp) from
collectors, signed like the firewall channel. Each line is classified
(_classify), parsed by the parser for its kind, and normalized to one row
shape; unrecognized lines are kept as "raw" rows, never dropped, so a new
source is still searchable before a parser exists.

Normal form (one row of att_master.siem_events):

  occurred_at  when the event happened, from the log line itself
  kind         syslog | auth | ssh | windows | firewall | vpn | web | raw
  category     auth_success | auth_failure | firewall | session | priv |
               account | web | other
  severity     info | low | medium | high | critical (from the parser, not
               the reporter)
  src_ip       source address when the line names one
  account      the account the line names, when any (never a full name: only
               what the log itself recorded)
  hostname     the machine the collector says the line came from
  process      the syslog process/tag (sshd, sshd[1234], Windows, ...)
  message      the line's own text, capped (MAX_MESSAGE_CHARS)
  rule         parser-assigned stable identifier, e.g. "ssh.failed_password"
  meta         small JSON dict of parser-extracted fields (port, method, ...)
  collector    which collector reported the batch
  hits         1 (one line = one event; aggregation happens at query time)

Everything here is strict about shapes but forgiving about content: a line
that parses partly is still stored, with what parsed. Nothing is looked up at
an outside service.
"""

import ipaddress
import json
import re
import time

MAX_BATCH = 2000
MAX_LINE_CHARS = 2000
MAX_MESSAGE_CHARS = 1000
MAX_META_CHARS = 1000
MAX_META = 12  # extracted fields kept per line
MAX_ACCOUNT_CHARS = 120
MAX_HOST_CHARS = 253
DEFAULT_SEVERITY = "info"

KINDS = ("syslog", "auth", "ssh", "windows", "firewall", "vpn", "web", "raw")
CATEGORIES = (
    "auth_success",
    "auth_failure",
    "firewall",
    "session",
    "priv",
    "account",
    "web",
    "other",
)
SEVERITIES = ("info", "low", "medium", "high", "critical")

_SOURCE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_IP_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
_SYSLOG_RE = re.compile(
    r"^(?:<(?P<pri>\d{1,3})>)?"  # optional PRI
    r"(?:(?P<rfc5424>\d{1,3}) )?"  # RFC 5424 version
    r"(?P<ts>[A-Z][a-z]{2} [ 0-9]\d \d{2}:\d{2}:\d{2}|"
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)\s+"
    r"(?P<host>\S+)\s+"
    r"(?P<proc>[A-Za-z0-9_.\-/]+)(?:\[(?P<pid>\d+)\])?:?\s*"
    r"(?P<msg>.*)$"
)
_MONTHS = {
    m: i + 1
    for i, m in enumerate(
        (
            "Jan",
            "Feb",
            "Mar",
            "Apr",
            "May",
            "Jun",
            "Jul",
            "Aug",
            "Sep",
            "Oct",
            "Nov",
            "Dec",
        )
    )
}

# ── signing (same scheme as utils/firewall_events.py) ────────────────
SIGNATURE_HEADER = "X-Ingest-Signature"
TIMESTAMP_HEADER = "X-Ingest-Timestamp"
MAX_SKEW_SECONDS = 300
MIN_SECRET_CHARS = 32
EVENTS_PATH = "/webhooks/ingest/events"
HEALTH_PATH = "/webhooks/ingest/health"


def secret():
    """SIEM_INGEST_SECRET, or "" when unset or too short (the channel is then
    closed: every report answers 404 like an unknown webhook)."""
    value = (
        ""
        if __import__("os").environ.get("SIEM_INGEST_SECRET") is None
        else __import__("os").environ["SIEM_INGEST_SECRET"].strip()
    )
    return value if len(value) >= MIN_SECRET_CHARS else ""


def sign(message: bytes, timestamp: str, key: str) -> str:
    import hashlib
    import hmac

    return hmac.new(
        key.encode(), timestamp.encode() + b"." + message, hashlib.sha256
    ).hexdigest()


def verify(message: bytes, timestamp: str, signature: str, key: str, now=None) -> bool:
    import hmac

    if not (key and timestamp and signature):
        return False
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    now = time.time() if now is None else now
    if abs(now - ts) > MAX_SKEW_SECONDS:
        return False
    sig = signature[7:] if signature.startswith("sha256=") else signature
    return hmac.compare_digest(sign(message, timestamp, key), sig)


def health_message():
    return ("GET " + HEALTH_PATH).encode()


# ── line classification ──────────────────────────────────────────────
def _classify(line):
    """-> (kind, text to parse, syslog process tag or None). Decided by
    content, since a collector may ship several logs to one channel."""
    low = line.lower()
    m = _SYSLOG_RE.match(line)
    if low.startswith("<") or m:
        body = m.group("msg") if m else line
        proc = (m.group("proc") or "").lower() if m else ""
        if "sshd" in proc:
            return "ssh", body, proc
        if proc in ("windows", "security", "winlogon", "powershell") or "eventid" in low:
            return "windows", body, proc
        if any(w in proc for w in ("fail2ban", "ufw", "nft", "firewall", "suricata")):
            return "firewall", body, proc
        if any(w in proc for w in ("vpn", "openvpn", "wireguard")):
            return "vpn", body, proc
        if proc in ("auth", "authpriv", "login", "sudo", "su", "useradd", "usermod", "passwd", "cron"):
            return "auth", body, proc
        if proc in ("nginx", "apache", "httpd", "haproxy", "traefik", "caddy"):
            return "web", body, proc
        # The process tag alone can miss it (kernel netfilter lines, a syslog
        # relay that rewrote the tag): let the body decide.
        bl = body.lower()
        if "[ufw" in bl or "block]" in bl or "src=" in bl or "drop " in bl[:20]:
            return "firewall", body, proc
        if "eventid" in bl:
            return "windows", body, proc
        return "syslog", body, proc
    if _WEB_RE.match(line):
        return "web", line, None
    if "failed password" in low or "accepted password" in low or "accepted publickey" in low \
            or "invalid user" in low or "sshd" in low and ("session" in low or "disconnect" in low):
        return "ssh", line, None
    if "eventid" in low or "log name" in low or "powershell" in low and "scriptblock" in low:
        return "windows", line, None
    if ("failed" in low or "invalid" in low) and ("password" in low or "user" in low or "login" in low):
        return "auth", line, None
    if "drop " in low or "deny " in low or "block " in low or "allow " in low or "rule " in low:
        return "firewall", line, None
    return "raw", line, None


# ── parsers ──────────────────────────────────────────────────────────
def _ip_in(line):
    """The first public-looking address in the line, or None."""
    m = _IP_RE.search(line)
    if not m:
        return None
    try:
        return str(ipaddress.ip_address(m.group(1)))
    except ValueError:
        return None


def _acc(text_after):
    """Account name out of '<account>' right after a prefix."""
    m = re.search(
        r"(?:user|for|from|by)\s+(?:invalid user\s+)?([A-Za-z0-9_.@\\-]{1,%d})"
        % MAX_ACCOUNT_CHARS,
        text_after,
    )
    return m.group(1) if m else None


def parse_ssh(line):
    """OpenSSH auth lines (the most common single source in practice)."""
    low = line.lower()
    src, account, rule, cat, sev, meta = (
        _ip_in(line),
        None,
        None,
        "other",
        DEFAULT_SEVERITY,
        {},
    )
    m = re.search(r"(?:invalid user\s+|for\s+(?:invalid user\s+)?)([A-Za-z0-9_.@\\-]+)", line)
    if m:
        account = m.group(1)[:MAX_ACCOUNT_CHARS]
    if account and account in ("from", "port"):
        account = None
    if "failed password" in low:
        cat, sev, rule = "auth_failure", "medium", "ssh.failed_password"
    elif "accepted password" in low:
        cat, sev, rule = "auth_success", "info", "ssh.accepted_password"
    elif "accepted publickey" in low:
        cat, sev, rule = "auth_success", "info", "ssh.accepted_publickey"
    elif "invalid user" in low:
        cat, sev, rule = "auth_failure", "medium", "ssh.invalid_user"
    elif "disconnect" in low or "session closed" in low:
        cat, rule = "session", "ssh.session_closed"
    elif "session opened" in low:
        cat, rule = "session", "ssh.session_opened"
    elif "connection closed" in low or "banner" in low:
        cat, rule = "other", "ssh.connection"
    pm = re.search(r"port (\d{1,5})", line)
    if pm:
        meta["port"] = int(pm.group(1))
    return {
        "category": cat,
        "severity": sev,
        "rule": rule,
        "src_ip": src,
        "account": account,
        "meta": meta,
    }


def parse_auth(line, proc=""):
    """Linux auth.log-ish lines that are not sshd. `proc` is the syslog tag
    when one was stripped from the front (the body after 'sudo:' no longer
    says sudo)."""
    low = (proc + " " + line).lower()
    rule, cat, sev, meta = None, "other", DEFAULT_SEVERITY, {}
    src, account = _ip_in(line), _acc(line)
    if "sudo" in low:
        cat, rule = "priv", "auth.sudo"
        # 'sudo: alice : TTY=pts/0 ; COMMAND=...' -- the name is before ' : '.
        # proc is the stripped syslog tag, so search the reconstructed prefix.
        sm = re.search(r"sudo(?:\[\d+\])?:\s+([A-Za-z0-9_.@\\-]{1,%d})\s*:" % MAX_ACCOUNT_CHARS,
                       (proc + ": " if proc and "sudo" in proc.lower() else "") + line)
        if sm:
            account = sm.group(1)
        m = re.search(r"COMMAND=(.*)$", line)
        if m:
            meta["command"] = m.group(1).strip()[:MAX_MESSAGE_CHARS]
        sev = "info" if "command=" in low else DEFAULT_SEVERITY
    elif "authentication failure" in low or "failed" in low and "password" in low:
        cat, sev, rule = "auth_failure", "medium", "auth.failed_password"
    elif "session opened" in low:
        cat, rule = "session", "auth.session_opened"
    elif "session closed" in low:
        cat, rule = "session", "auth.session_closed"
    elif "password accepted" in low or "accepted" in low:
        cat, rule = "auth_success", "auth.success"
    elif "useradd" in low or "new user" in low:
        cat, sev, rule = "account", "medium", "auth.user_added"
    elif "userdel" in low or "user removed" in low:
        cat, sev, rule = "account", "medium", "auth.user_removed"
    elif "usermod" in low or "user_to_subject" in low:
        cat, sev, rule = "account", "medium", "auth.user_modified"
    return {
        "category": cat,
        "severity": sev,
        "rule": rule,
        "src_ip": src,
        "account": account,
        "meta": meta,
    }


def parse_windows(line):
    """Windows Security event-log exports (the IDs that matter to a SOC):
    4624 logon, 4625 failed logon, 4648 explicit-credential logon,
    4672 special logon, 4688 process creation, 4720 user created,
    4726 user deleted, 4732 added to a group, 7045 service installed."""
    m = re.search(
        r"(?:EventID|event_?id|Event ID)[^\d]{0,4}(4624|4625|4648|4672|4688|4720|4726|4732|7045)\b",
        line,
        re.IGNORECASE,
    )
    cat, sev, rule, account = "other", DEFAULT_SEVERITY, None, None
    meta = {}
    if m:
        eid = m.group(1)
        meta["event_id"] = eid
        rule = "win." + eid
        fm = re.search(
            r"Account Name:\s*([^\s][^\r\n]{0,20}?)(?:\s{2,}|$)", line
        )
        if fm and fm.group(1).strip() not in ("-", "", "SYSTEM"):
            account = fm.group(1).strip()[:MAX_ACCOUNT_CHARS]
        sm = re.search(r"Source Network Address:\s*([\d.]{1,45})", line)
        if sm:
            try:
                meta_wip = str(ipaddress.ip_address(sm.group(1)))
                meta["src_network_address"] = meta_wip
            except ValueError:
                pass
        if eid == "4625":
            cat, sev = "auth_failure", "medium"
        elif eid == "4624":
            cat = "auth_success"
            lm = re.search(r"Logon Type:\s*(\d+)", line)
            if lm:
                meta["logon_type"] = lm.group(1)
                if lm.group(1) == "10":  # remote desktop
                    sev = "low"
        elif eid == "4648":
            cat, sev = "auth_success", "low"
        elif eid == "4672":
            cat, sev = "priv", "high"
        elif eid == "4688":
            cat = "priv"
            pm = re.search(r"New Process Name:\s*(\S{1,200})", line)
            if pm:
                meta["process"] = pm.group(1)
        elif eid in ("4720", "4726"):
            cat, sev = "account", "medium"
        elif eid == "4732":
            cat, sev = "priv", "high"
        elif eid == "7045":
            cat, sev = "priv", "high"
    src = _ip_in(line)
    hm = re.search(
        r"(?:Source Network Address|SourceAddress|Workstation Name):\s*([\w.:-]{1,%d})"
        % MAX_HOST_CHARS,
        line,
    )
    if hm and hm.group(1) not in ("-"):
        maybe = hm.group(1)
        if _IP_RE.fullmatch(maybe):
            src = src or None
    return {
        "category": cat,
        "severity": sev,
        "rule": rule,
        "src_ip": src,
        "account": account,
        "meta": meta,
    }


def parse_firewall(line):
    """Firewall deny/drop/allow lines: ufw, nftables, pfSense, FortiGate-ish,
    fail2ban bans."""
    low = line.lower()
    src, meta = _ip_in(line), {}
    action = (
        "allow"
        if ("allow" in low or "accept" in low or "pass " in low)
        else (
            "block"
            if any(w in low for w in ("drop", "deny", "block", "reject", "ban"))
            else "other"
        )
    )
    rule, sev, cat = (
        "fw." + action,
        ("low" if action == "allow" else "medium"),
        "firewall",
    )
    if "fail2ban" in low:
        rule, cat, sev = "fw.fail2ban", "firewall", "medium"
        am = re.search(r"[Bb]an\s+(?:the\s+IP\s+)?([\d.]+)", line)
        src = am.group(1) if am else src
    pm = re.search(r"(?:DPT|dpt|dst_port|dest_port)[=:](\d{1,5})", line)
    if pm:
        meta["dst_port"] = int(pm.group(1))
    pm = re.search(r"PROTO[=:\s]+(TCP|UDP|ICMP)", line, re.IGNORECASE)
    if pm:
        meta["protocol"] = pm.group(1).lower()
    return {
        "category": cat,
        "severity": sev,
        "rule": rule,
        "src_ip": src,
        "account": None,
        "meta": meta,
    }


def parse_vpn(line):
    """VPN session lines: OpenVPN, WireGuard-ish."""
    low = line.lower()
    src = _ip_in(line)
    cn = re.search(r"CN=([A-Za-z0-9_.@\\-]{1,%d})" % MAX_ACCOUNT_CHARS, line)
    um = re.search(r"(?:^|\s)(?:user|for)\s+([A-Za-z0-9_.@\\-]{1,%d})" % MAX_ACCOUNT_CHARS, line)
    account = cn.group(1) if cn else (um.group(1) if um and um.group(1) not in (
        "connected", "from", "peer", "authentication", "the") else None)
    if "authentication" in low and ("failed" in low or "denied" in low):
        cat, sev, rule = "auth_failure", "medium", "vpn.auth_failed"
    elif (
        "peer connection initiated" in low or "connected" in low or "initialized" in low
    ):
        cat, sev, rule = "session", "info", "vpn.connected"
    elif "disconnected" in low or "exit" in low or "closing" in low:
        cat, sev, rule = "session", "info", "vpn.disconnected"
    else:
        cat, sev, rule = "other", DEFAULT_SEVERITY, None
    return {
        "category": cat,
        "severity": sev,
        "rule": rule,
        "src_ip": src,
        "account": account,
        "meta": {},
    }


_WEB_RE = re.compile(
    r'^(\S+) \S+ \S+ \[[^\]]+\] "([A-Z]{1,10}) ([^ "]{1,512})[^"]*" (\d{3})'
)
_SQLI_RE = re.compile(
    r"(union\s+select|or\s+1=1|'<\s*script|etc/passwd|\.\./\.\.)", re.IGNORECASE
)


def parse_web(line):
    """Access-log lines (nginx/apache combined format)."""
    m = _WEB_RE.match(line)
    if not m:
        return {
            "category": "web",
            "severity": DEFAULT_SEVERITY,
            "rule": "web.request",
            "src_ip": _ip_in(line),
            "account": None,
            "meta": {},
        }
    ip, method, path, status = m.group(1), m.group(2), m.group(3), int(m.group(4))
    try:
        src = str(ipaddress.ip_address(ip))
    except ValueError:
        src = None
    meta = {"method": method, "path": path[:512], "status": status}
    sev, rule = "info", "web.request"
    if status in (401, 403):
        sev, rule = "low", "web.denied"
    if _SQLI_RE.search(path):
        sev, rule = "high", "web.attack_sqli"
    elif (
        path.startswith("/.")
        or "wp-login" in path
        or "phpmyadmin" in path
        or ".env" in path
    ):
        sev, rule = "medium", "web.probe"
    elif status == 404:
        sev = "info"
    return {
        "category": "web",
        "severity": sev,
        "rule": rule,
        "src_ip": src,
        "account": None,
        "meta": meta,
    }


PARSERS = {
    "ssh": parse_ssh,
    "auth": parse_auth,
    "windows": parse_windows,
    "firewall": parse_firewall,
    "vpn": parse_vpn,
    "web": parse_web,
}


# ── syslog timestamp ─────────────────────────────────────────────────
def _syslog_epoch(line, now=None):
    """The RFC 3164/5424 timestamp at the line's start, as epoch seconds, or
    None. RFC 3164 has no year: the one at `now` is assumed (like rsyslog),
    and last year's when that would put the line more than a day ahead (a
    Dec 31 line read on Jan 1)."""
    m = _SYSLOG_RE.match(line)
    if not m:
        return None
    ts = m.group("ts")
    try:
        import datetime

        if "-" in ts:  # RFC 5424
            if ts.endswith("Z"):
                ts = ts[:-1] + "+00:00"
            dt = datetime.datetime.fromisoformat(ts)
            return dt.timestamp()
        parts = ts.split()
        day, clock = parts[1], parts[2]
        hh, mm, ss = clock.split(":")
        now = time.time() if now is None else now
        year = datetime.datetime.fromtimestamp(now).year
        fields = (_MONTHS[parts[0]], int(day), int(hh), int(mm), int(ss))
        epoch = datetime.datetime(year, *fields).timestamp()
        if epoch > now + 86400:
            epoch = datetime.datetime(year - 1, *fields).timestamp()
        return epoch
    except (ValueError, KeyError, IndexError, OverflowError):
        return None


# ── normalize ────────────────────────────────────────────────────────
def _clean(value, cap):
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value[:cap] or None


def normalize_line(line, collector, hostname, now=None):
    """One log line -> a row dict, or None when the line carries nothing."""
    if not isinstance(line, str):
        return None
    line = line.strip()
    if not line or len(line) > MAX_LINE_CHARS:
        return None
    now = time.time() if now is None else now
    occurred_at = _syslog_epoch(line, now) or now
    kind, text, proc = _classify(line)
    parser = PARSERS.get(kind)
    if parser:
        parsed = parser(text, proc) if parser is parse_auth else parser(text)
    else:
        parsed = {
            "category": "other",
            "severity": DEFAULT_SEVERITY,
            "rule": None,
            "src_ip": _ip_in(text),
            "account": None,
            "meta": {},
        }
    meta = parsed.get("meta") or {}
    meta_json = None
    if meta:
        meta_json = json.dumps(
            dict(list(meta.items())[:MAX_META]), default=str, separators=(",", ":")
        )[:MAX_META_CHARS]
    row = {
        "occurred_at": occurred_at,
        "kind": kind if kind in KINDS else "raw",
        "category": parsed["category"] if parsed["category"] in CATEGORIES else "other",
        "severity": (
            parsed["severity"] if parsed["severity"] in SEVERITIES else DEFAULT_SEVERITY
        ),
        "src_ip": parsed.get("src_ip"),
        "account": _clean(parsed.get("account"), MAX_ACCOUNT_CHARS),
        "hostname": (
            hostname
            if isinstance(hostname, str) and len(hostname) <= MAX_HOST_CHARS
            else None
        ),
        "process": proc[:120] if proc else None,
        "message": text[:MAX_MESSAGE_CHARS],
        "rule": _clean(parsed.get("rule"), 120),
        "meta": meta_json,
        "collector": collector,
        "hits": 1,
    }
    if not row["message"]:
        return None
    return row


def ingest(payload):
    """A signed batch: {"collector", "hostname"?, "lines": [...]} ->
    (ok, result-dict-or-message)."""
    if not isinstance(payload, dict):
        return False, "Expected a JSON object."
    collector = payload.get("collector")
    if not isinstance(collector, str) or not _SOURCE_RE.match(collector):
        return False, "Invalid collector."
    lines = payload.get("lines")
    if not isinstance(lines, list):
        return False, "lines must be a list."
    if len(lines) > MAX_BATCH:
        return False, "At most %d lines per report." % MAX_BATCH
    hostname = payload.get("hostname")
    now = time.time()
    rows, rejected = [], 0
    for line in lines:
        row = normalize_line(line, collector, hostname, now)
        if row is None:
            rejected += 1
        else:
            rows.append(row)
    if rows:
        _write_rows(rows)
    return True, {"accepted": len(rows), "rejected": rejected}


def _write_rows(rows):
    from utils.soc_db import write_cursor

    with write_cursor("att_master") as cur:
        cur.executemany(
            "INSERT INTO siem_events (occurred_at, kind, category, severity, src_ip, account, hostname, "
            "process, message, rule, meta, collector, hits) "
            "VALUES (to_timestamp(%s)::timestamp, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            [
                (
                    r["occurred_at"],
                    r["kind"],
                    r["category"],
                    r["severity"],
                    r["src_ip"],
                    r["account"],
                    r["hostname"],
                    r["process"],
                    r["message"],
                    r["rule"],
                    r["meta"],
                    r["collector"],
                    r["hits"],
                )
                for r in rows
            ],
        )
        cur.execute(
            "INSERT INTO siem_collectors (collector, last_seen, events_total) VALUES (%s, CURRENT_TIMESTAMP, %s) "
            "ON CONFLICT (collector) DO UPDATE SET last_seen = CURRENT_TIMESTAMP, "
            "events_total = siem_collectors.events_total + EXCLUDED.events_total",
            (rows[0]["collector"], len(rows)),
        )


# ── SOC console queries ──────────────────────────────────────────────
_QUERY_LIMIT = 500


def _hours(value):
    """-> the requested window in hours, clamped (None -> 24)."""
    from utils.soc_util import clamp_int
    return clamp_int(value, 24, 1, 24 * 30)


def events(
    hours=24,
    kind=None,
    category=None,
    severity=None,
    ip=None,
    account=None,
    collector=None,
    query=None,
    before_id=None,
    limit=_QUERY_LIMIT,
):
    """Normalized events, newest first, filtered. `query` is matched against
    the message text with LIKE (analyst free-text hunt)."""
    from utils.client_ip import parse_ip
    from utils.soc_db import read_cursor
    from utils.soc_util import iso

    hours = _hours(hours)
    where = ["occurred_at > NOW() - make_interval(hours => %s)"]
    params = [hours]
    if kind in KINDS:
        where.append("kind = %s")
        params.append(kind)
    if category in CATEGORIES:
        where.append("category = %s")
        params.append(category)
    if severity in SEVERITIES:
        where.append("severity = %s")
        params.append(severity)
    if collector:
        where.append("collector = %s")
        params.append(collector)
    if ip:
        addr = parse_ip(ip)
        if addr is None:
            return []
        where.append("src_ip = %s")
        params.append(str(addr))
    if account:
        where.append("account ILIKE %s")
        params.append(account[:MAX_ACCOUNT_CHARS])
    if query:
        where.append("message ILIKE %s")
        params.append("%" + query[:200] + "%")
    if before_id:
        where.append("id < %s")
        params.append(int(before_id))
    params.append(min(int(limit), _QUERY_LIMIT))
    cols = (
        "id",
        "occurred_at",
        "kind",
        "category",
        "severity",
        "src_ip",
        "account",
        "hostname",
        "process",
        "message",
        "rule",
        "meta",
        "collector",
    )
    # Fixed column list and bound-parameter where fragments only: nothing
    # attacker-controlled is ever interpolated.
    sql = ("SELECT " + ", ".join(cols) + " FROM siem_events WHERE "   # nosec B608 -- fixed fragments, bound values
           + " AND ".join(where) + " ORDER BY id DESC LIMIT %s")
    with read_cursor("att_master") as cur:
        cur.execute(sql, params)
        return [
            {c: iso(v) if hasattr(v, "isoformat") else v for c, v in zip(cols, row)}
            for row in cur.fetchall()
        ]


def counts(hours=24):
    """Per-kind and per-severity totals plus top rules, for the console's
    SIEM view."""
    from utils.soc_db import read_cursor

    hours = _hours(hours)
    since = "occurred_at > NOW() - make_interval(hours => %s)"
    with read_cursor("att_master") as cur:
        cur.execute(
            "SELECT kind, COUNT(*) FROM siem_events WHERE " + since + " GROUP BY kind",  # nosec B608 -- fixed fragment
            (hours,),
        )
        by_kind = {k: int(n) for k, n in cur.fetchall()}
        cur.execute(
            "SELECT severity, COUNT(*) FROM siem_events WHERE "  # nosec B608 -- fixed fragment
            + since
            + " GROUP BY severity",
            (hours,),
        )
        by_severity = {s: int(n) for s, n in cur.fetchall()}
        cur.execute(
            "SELECT rule, COUNT(*) FROM siem_events WHERE "  # nosec B608 -- fixed fragment
            + since
            + " AND rule IS NOT NULL GROUP BY rule ORDER BY COUNT(*) DESC LIMIT 10",
            (hours,),
        )
        top_rules = [{"rule": r, "hits": int(n)} for r, n in cur.fetchall()]
        cur.execute(
            "SELECT collector, last_seen, events_total FROM siem_collectors ORDER BY collector"
        )
        collectors = [
            {
                "collector": c,
                "last_seen": c_ls.isoformat(sep=" ") if c_ls else None,
                "events_total": int(t),
            }
            for c, c_ls, t in cur.fetchall()
        ]
        cur.execute("SELECT COUNT(*) FROM siem_events WHERE " + since, (hours,))  # nosec B608 -- fixed fragment
        total = int(cur.fetchone()[0])
    return {
        "hours": hours,
        "total": total,
        "by_kind": by_kind,
        "by_severity": by_severity,
        "top_rules": top_rules,
        "collectors": collectors,
    }


# ── retention ────────────────────────────────────────────────────────
def retention_days():
    import os

    try:
        return max(1, int(os.environ.get("SIEM_EVENT_RETENTION_DAYS", "180")))
    except ValueError:
        return 180


def purge_old_events():
    """Daily: drop normalized events older than SIEM_EVENT_RETENTION_DAYS
    (180 -- longer than firewall_events: these are the SIEM's memory), in
    batches so one run never holds a long lock. -> rows deleted."""
    from utils.soc_db import write_cursor

    total = 0
    while True:
        with write_cursor("att_master", timeout_ms=30000) as cur:
            cur.execute(
                "DELETE FROM siem_events WHERE id IN (SELECT id FROM siem_events "
                "WHERE occurred_at < NOW() - make_interval(days => %s) LIMIT 5000)",
                (retention_days(),),
            )
            n = cur.rowcount
        total += n
        if n < 5000:
            return total
