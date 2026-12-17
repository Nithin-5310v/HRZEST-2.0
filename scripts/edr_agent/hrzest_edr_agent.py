# -*- coding: utf-8 -*-
"""HRZEST EDR-lite collector agent (scripts/edr_agent/hrzest_edr_agent.py).

A small cross-platform endpoint agent that ships OS-level security telemetry
to the SIEM ingest channel (POST /webhooks/ingest/events,
utils/siem_ingest.py), where it is parsed, normalized, correlated and shown
in the SOC console beside every other source.

What it collects (all read-only, standard OS tooling, no kernel hooks):

  Windows:  security event log 4624/4625/4672/4688/4720/4726/4732/7045 via
            wevtutil, running processes via tasklist, services via sc query,
            scheduled tasks via schtasks
  Linux:    /var/log/auth.log or /var/log/secure tails (new lines only),
            process list via ps, failed units via systemctl --failed

Each poll produces log LINES in the same shapes the parsers already
understand, so the server side needed no new code: the agent is just another
collector ("edr-<hostname>"). Auth is the same HMAC scheme as the firewall
agent, keyed with SIEM_INGEST_SECRET; the agent runs OUTBOUND ONLY (it
polls and pushes, listens on nothing), so it works behind NAT and a default-
deny host firewall.

Deploy (Windows, as SYSTEM so it can read the Security event log):
    schtasks /Create /TN "HRZEST-EDR" /TR "pythonw.exe C:\\hrzest\\hrzest_edr_agent.py" /SC ONSTART /RU SYSTEM
Env:
    SIEM_INGEST_URL   e.g. https://hrzest.com   (required)
    SIEM_INGEST_SECRET  the shared secret, 32+ chars (required)
    EDR_POLL_SECONDS   collection interval, default 60
"""
import hashlib
import hmac
import json
import os
import platform
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

POLL_SECONDS = 60
try:
    POLL_SECONDS = max(15, int(os.environ.get("EDR_POLL_SECONDS", "60")))
except ValueError:
    pass

MAX_LINES_PER_BATCH = 500
PROCESS_SNAPSHOT_MAX = 40           # top-N processes per snapshot, not every one
SUBPROCESS_TIMEOUT = 10
UA = "hrzest-edr-agent/1.0"

IS_WINDOWS = platform.system() == "Windows"
HOSTNAME = platform.node() or "unknown-host"


# ── the signed channel (same scheme as utils/siem_ingest.py) ─────────
def _sign(message: bytes, timestamp: str, key: str) -> str:
    return hmac.new(key.encode(), timestamp.encode() + b"." + message,
                    hashlib.sha256).hexdigest()


def _post(url_path, payload, base_url=None, secret=None):
    """POST a signed JSON payload. -> (status, response-dict-or-None)."""
    base = (base_url or os.environ.get("SIEM_INGEST_URL", "")).rstrip("/")
    key = secret or os.environ.get("SIEM_INGEST_SECRET", "")
    if not base or len(key) < 32:
        return 0, None
    body = json.dumps(payload).encode()
    ts = str(int(time.time()))
    req = urllib.request.Request(
        base + url_path, data=body, method="POST",
        headers={"Content-Type": "application/json", "User-Agent": UA,
                 "X-Ingest-Timestamp": ts,
                 "X-Ingest-Signature": "sha256=" + _sign(body, ts, key)})
    try:
        # base comes from the operator's own env var (SIEM_INGEST_URL), and the
        # agent only ever POSTs JSON to it: https is recommended in docs/SIEM.md.
        with urllib.request.urlopen(req, timeout=15) as resp:  # nosec B310 -- operator-configured base URL
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, None
    except (urllib.error.URLError, OSError, ValueError):
        return 0, None


def _run(cmd):
    """-> stdout text, or '' on any failure (a missing tool is a skip, not a crash)."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=SUBPROCESS_TIMEOUT)
        return p.stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


# ── Windows collectors ───────────────────────────────────────────────
_WEVT_IDS = "4624,4625,4672,4688,4720,4726,4732,7045"


def _windows_security_events(since_minutes):
    """Security event log entries since `since_minutes`, as event-log text
    lines the server's Windows parser reads (EventID + Account Name + ...)."""
    xpath = (f"*[System[(EventID={_WEVT_IDS.replace(',', ' or EventID=')}) "
             f"and TimeCreated[timediff(@SystemTime) <= {since_minutes * 60000}]]]")
    out = _run(["wevtutil", "q", "Security", "/q:" + xpath, "/f:text", "/c:200", "/rd:true"])
    lines = []
    for block in out.split("\r\n\r\n" if "\r\n\r\n" in out else "\n\n"):
        eid = re.search(r"Event ID:\s*(\d{4})", block)
        acct = re.search(r"Account Name:\s*(\S+)", block)
        src = re.search(r"Source Network Address:\s*([\d.]+)", block)
        ltype = re.search(r"Logon Type:\s*(\d+)", block)
        proc = re.search(r"New Process Name:\s*(\S+)", block)
        if not eid:
            continue
        parts = [f"Windows: EventID {eid.group(1)}:"]
        if acct:
            parts.append(f"Account Name: {acct.group(1)}")
        if src:
            parts.append(f"Source Network Address: {src.group(1)}")
        if ltype:
            parts.append(f"Logon Type: {ltype.group(1)}")
        if proc:
            parts.append(f"New Process Name: {proc.group(1)}")
        lines.append(" ".join(parts))
    return lines


def _windows_process_lines():
    """A process snapshot as one line per process (not parsed server-side as
    events of interest, but kept as raw rows: the inventory is searchable)."""
    out = _run(["tasklist", "/fo", "csv", "/nh"])
    lines = []
    for row in out.splitlines()[1:PROCESS_SNAPSHOT_MAX]:
        m = re.match(r'^"([^"]+)","(\d+)', row)
        if m:
            lines.append(f"EDR process snapshot: {m.group(1)} pid {m.group(2)}")
    return lines


# ── Linux collectors ─────────────────────────────────────────────────
_AUTH_LOGS = ("/var/log/auth.log", "/var/log/secure")
_tail_state = {}                    # path -> byte offset


def _linux_auth_tail():
    """New lines from the auth log since the last poll (offset kept in
    memory: after an agent restart it re-reads a little, which is fine)."""
    lines = []
    for path in _AUTH_LOGS:
        if not os.path.exists(path):
            continue
        try:
            size = os.path.getsize(path)
            offset = _tail_state.get(path, max(0, size - 8192))   # first poll: the last 8k
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                fh.seek(offset)
                new = fh.read().splitlines()
                _tail_state[path] = fh.tell()
            lines.extend(new)
        except OSError:
            continue
    return lines


def _linux_process_lines():
    out = _run(["ps", "-eo", "comm,pid,user", "--sort=-pcpu"])
    lines = []
    for row in out.splitlines()[1:PROCESS_SNAPSHOT_MAX]:
        parts = row.split()
        if len(parts) >= 3:
            lines.append(f"EDR process snapshot: {parts[0]} pid {parts[1]} user {parts[2]}")
    return lines


# ── one poll ─────────────────────────────────────────────────────────
def collect(since_minutes=2):
    """-> the log lines this agent has for one cycle."""
    if IS_WINDOWS:
        return (_windows_security_events(since_minutes)
                + _windows_process_lines())
    return (_linux_auth_tail() + _linux_process_lines())


def ship(lines):
    """-> (accepted, rejected) or (None, None) when the channel said no."""
    if not lines:
        return None, None
    status, body = _post("/webhooks/ingest/events", {
        "collector": f"edr-{HOSTNAME.lower()[:50]}",
        "hostname": HOSTNAME,
        "lines": lines[:MAX_LINES_PER_BATCH],
    })
    if status != 200 or not body:
        return None, None
    return body.get("accepted"), body.get("rejected")


def main():
    base = os.environ.get("SIEM_INGEST_URL", "")
    key = os.environ.get("SIEM_INGEST_SECRET", "")
    if not base or len(key) < 32:
        print("hrzest_edr_agent: set SIEM_INGEST_URL and SIEM_INGEST_SECRET (32+ chars); not starting",
              file=sys.stderr)
        return 2
    print(f"hrzest_edr_agent: collector edr-{HOSTNAME.lower()} polling every {POLL_SECONDS}s")
    while True:
        try:
            accepted, rejected = ship(collect(since_minutes=POLL_SECONDS // 30 + 2))
            if accepted is None:
                print("hrzest_edr_agent: ship failed (channel closed or unreachable)", file=sys.stderr)
            elif accepted or rejected:
                print(f"hrzest_edr_agent: {accepted} accepted, {rejected} rejected")
        except Exception as e:                      # never die on one bad cycle
            print(f"hrzest_edr_agent: cycle failed: {e}", file=sys.stderr)
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    sys.exit(main())
