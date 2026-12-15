# SIEM collectors (utils/siem_ingest.py, utils/siem_correlations.py)

The SOC console reads what HRZEST itself records (`security_events`,
`firewall_events`) and what the firewall agent ships. This layer adds the
rest of the estate: **any host's logs, shipped by any collector**, parsed,
normalized, correlated, and shown in the console's **SIEM** view beside the
platform's own signals. That is what makes the console a SIEM rather than
only an application dashboard.

## The channel

    POST /webhooks/ingest/events    a collector ships a batch of log lines
    GET  /webhooks/ingest/health    a collector checks the channel is open

Both are server-to-server, no session, no tenant. Authentication is the same
HMAC-SHA256 scheme as the firewall channel (`utils/firewall_events.py`):
`X-Ingest-Timestamp` (epoch seconds) + `X-Ingest-Signature: sha256=<hex>`,
where hex is `HMAC_SHA256(SIEM_INGEST_SECRET, "<timestamp>.<body>")` and for
a GET the body is `GET /webhooks/ingest/health`. The timestamp must be within
5 minutes of the server's clock.

Without `SIEM_INGEST_SECRET` set to at least 32 characters both endpoints
answer 404, like an unknown webhook: **nothing is reachable until an operator
opts in.**

Batch shape:

```json
{"collector": "edr-lab01", "hostname": "lab01.corp", "lines": [
  "Dec 15 09:12:01 lab01 sshd[4321]: Failed password for root from 203.0.113.7 port 40222 ssh2",
  "..."
]}
```

Limits: at most 2000 lines per report, 2000 characters per line, 4 MB per
body, 240 requests/minute per address. Invalid batches are refused; malformed
**lines** are not dropped but rejected individually — the response says
`{"ok": true, "accepted": N, "rejected": M}`.

## What happens to a line

`utils/siem_ingest.normalize_line()`:

1. **Classify** — by content, not by port: a syslog header is stripped, the
   process tag decides (`sshd` → ssh, `sudo` → auth, `[UFW` → firewall,
   `EventID` → Windows, …), and content decides when there is no tag.
2. **Parse** — the parser for that kind extracts the source IP, account,
   category (`auth_failure`, `priv`, …), severity (`info`…`critical`) and a
   stable `rule` (`ssh.failed_password`, `win.4625`, `fw.fail2ban`, …).
3. **Normalize** — one row shape in `att_master.siem_events`:
   `occurred_at, kind, category, severity, src_ip, account, hostname,
   process, message, rule, meta (JSONB), collector`.

A line no parser understands is stored as `kind='raw'` with the message text
intact — **nothing is dropped**, so a new source is searchable before a
parser exists.

Parsers today: OpenSSH auth lines, Linux auth/sudo/useradd, Windows Security
events 4624/4625/4648/4672/4688/4720/4726/4732/7045, ufw/nftables/fail2ban
firewall lines, OpenVPN/WireGuard sessions, nginx/apache access logs
(includes SQLi / probe flagging, `web.attack_sqli`, `web.probe`).

## Correlation

`utils/siem_correlations.py` runs the same engine the platform's own
detections use (`utils/detections.py`) over `siem_events`: same cooldown
claims, same analyst suppressions, same emit → the same Events stream, case
auto-opening (`soc_actions.cases_for_detections`) and MITRE mapping
(`soc_taxonomy.DETECTIONS`). Rules:

| rule | fires when | MITRE |
|---|---|---|
| `siem_bruteforce` | ≥ `SIEM_DETECT_BRUTE_COUNT` (10) auth failures from one source against one host in 10 min | T1110.001 |
| `siem_password_spray` | one source failing against ≥ 5 accounts in 15 min | T1110.003 |
| `siem_sudo_escalation` | ≥ 20 sudo commands on one host in 10 min | T1548.003 |
| `siem_win_account_probe` | 4625s against ≥ 5 accounts from one source in 15 min | T1110.001 |
| `siem_win_priv_assign` | ≥ 5 special-privilege / group-change / new-service events on one host in 30 min | T1136, T1543.003 |
| `siem_web_attack_burst` | ≥ 20 flagged web requests from one source in 15 min | T1190 |
| `siem_account_created` | ≥ 3 new accounts on one host in 30 min | T1136 |
| `siem_failed_then_success` | failures then a success from the same source in the window | T1110, T1078 |

They run inside the scheduled detection run (`wsgi.py`'s detections job),
recorded in `att_master.detection_runs` like every other rule.

## Collectors

**`scripts/edr_agent/hrzest_edr_agent.py`** — the endpoint agent (EDR-lite).
Windows: Security event log (the IDs above) via `wevtutil` + a process
snapshot via `tasklist`. Linux: `/var/log/auth.log`/`/var/log/secure` tails +
`ps` snapshot. It polls, collects, and pushes — it listens on nothing, so it
works behind NAT and a default-deny host firewall. Deploy:

    schtasks /Create /TN "HRZEST-EDR" /TR "pythonw.exe C:\hrzest\hrzest_edr_agent.py" /SC ONSTART /RU SYSTEM

Any other collector works the same way — a syslog forwarder script, a file
tailer, anything that can HMAC and POST. The collector id
(`edr-lab01` above) is free-form `[a-z0-9._-]`; each one gets a heartbeat row
in `att_master.siem_collectors`, and the console flags one that has stopped.

## The console view

`soc_ui/soc-siem.js`, under Monitor → **SIEM**: totals by kind and severity,
busiest rules, collector heartbeats, and a hunt box (filter by kind /
category / severity / collector + free text over the message, `q=`), with a
CSV export for analysts. API:
`/socperson/api/siem`, `/socperson/api/siem/events`, `/socperson/api/siem/events.csv`.

## Operations

- **Retention**: nightly purge drops rows older than
  `SIEM_EVENT_RETENTION_DAYS` (default 180 — deliberately longer than
  `firewall_events`' 90: this is the SIEM's memory).
- **Quiet is not safe**: an empty SIEM view with no collectors means
  *nothing is watching the estate*. The view says so in a callout, like the
  firewall view's coverage states.
- **No outside lookups**: parsing and correlation are local; IP location and
  reputation stay as they are elsewhere in the console (local data only).
