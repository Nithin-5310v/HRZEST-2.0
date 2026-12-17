"""Smoke test for utils/siem_ingest.py parsers (run directly, no DB)."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils import siem_ingest as s  # noqa: E402  (path set above so this runs from anywhere)

tests = [
    "Dec 15 09:12:01 web01 sshd[4321]: Failed password for invalid user admin from 203.0.113.7 port 40222 ssh2",
    "Dec 15 09:12:05 web01 sshd[4321]: Accepted password for root from 203.0.113.7 port 40222 ssh2",
    "Dec 15 09:13:00 web01 sshd[4322]: Failed password for root from 198.51.100.9 port 51000 ssh2",
    "<134>2026-12-15T09:14:00Z fw01 kernel: [UFW BLOCK] IN=eth0 SRC=203.0.113.99 DPT=22 PROTO=TCP",
    "Dec 15 09:15:00 web01 sudo: alice : TTY=pts/0 ; COMMAND=/bin/systemctl restart nginx",
    "Dec 15 09:16:00 dc01 Windows: EventID 4625: Logon failed. Account Name: bob  Source Network Address: 203.0.113.50",
    '203.0.113.8 - - [15/Dec/2026:09:17:00 +0000] "GET /wp-login.php HTTP/1.1" 404 1234',
    '203.0.113.9 - - [15/Dec/2026:09:17:10 +0000] "GET /products?id=1 UNION SELECT * FROM users HTTP/1.1" 200 55',
    "Dec 15 09:18:00 vpn01 openvpn: peer CN=jane connected from 203.0.113.60",
    "Dec 15 09:19:00 web01 fail2ban.actions: Ban 203.0.113.70",
    "some random unknown line format here",
]

failures = []
expect = [
    ("ssh", "auth_failure", "ssh.failed_password", "203.0.113.7", "admin"),
    ("ssh", "auth_success", "ssh.accepted_password", "203.0.113.7", "root"),
    ("ssh", "auth_failure", "ssh.failed_password", "198.51.100.9", "root"),
    ("firewall", "firewall", None, "203.0.113.99", None),
    ("auth", "priv", "auth.sudo", None, "alice"),
    ("windows", "auth_failure", "win.4625", None, "bob"),
    ("web", "web", None, "203.0.113.8", None),
    ("web", "web", None, "203.0.113.9", None),
    ("vpn", None, None, "203.0.113.60", "jane"),
    ("firewall", None, None, "203.0.113.70", None),
    ("raw", None, None, None, None),
]

for t, (kind, cat, rule, ip, acct) in zip(tests, expect):
    row = s.normalize_line(t, "test-collector", "web01", now=1765000000.0)
    if row is None:
        failures.append("REJECTED: " + t[:50])
        continue
    got = (row["kind"], row["category"], row["rule"], row["src_ip"], row["account"])
    checks = [row["kind"] == kind]
    if cat is not None:
        checks.append(row["category"] == cat)
    if rule is not None:
        checks.append(row["rule"] == rule)
    if ip is not None:
        checks.append(row["src_ip"] == ip)
    if acct is not None:
        checks.append(row["account"] == acct)
    status = "OK " if all(checks) else "FAIL"
    if not all(checks):
        failures.append(t[:50] + " -> " + repr(got))
    print(
        status,
        row["kind"],
        "|",
        row["category"],
        "|",
        row["severity"],
        "|",
        row["rule"],
        "|",
        row["src_ip"],
        "|",
        row["account"],
        "|",
        row["meta"],
    )

# signing round-trip
key = "x" * 40
ts = str(int(time.time()))          # inside the skew window, unlike a fixed past ts
sig = s.sign(b"hello", ts, key)
assert s.verify(b"hello", ts, sig, key), "verify round-trip failed"
assert not s.verify(b"hello", str(int(ts) - 1000), sig, key), "changed timestamp should fail"
assert not s.verify(b"tampered", ts, sig, key), "tampered body should fail"

# ingest validation (no DB writes: only the refusal path, which never touches
# the database; the batch-write path is covered by the pytest suite against a
# live database)
ok, res = s.ingest({"collector": "BAD NAME", "lines": ["x"]})
assert not ok, "invalid collector name must be refused"
ok, res = s.ingest({"collector": "test-fw", "lines": "nope"})
assert not ok, "non-list lines must be refused"
ok, res = s.ingest({"collector": "test-fw", "lines": ["a"] * 3000})
assert not ok, "oversized batch must be refused"

print()
print("FAILURES:" if failures else "ALL SMOKE TESTS PASSED")
for f in failures:
    print(" -", f)
