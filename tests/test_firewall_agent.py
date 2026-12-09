"""The host firewall agent (scripts/firewall_agent/hrzest_fw_agent.py):
log parsing for every layer, ban-list planning, and -- end to end against the
real app -- that what it sends is accepted, stored and shown, and that the
ban list it enforces is the one the SOC console manages.
"""
import base64
import datetime
import importlib.util
import ipaddress
import json
import os
import pathlib
import time

import pytest

from extensions import app as flask_app
from utils import firewall_events, waf

_PATH = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "firewall_agent" / "hrzest_fw_agent.py"
_spec = importlib.util.spec_from_file_location("hrzest_fw_agent", _PATH)
agent = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(agent)

SECRET = "a" * 40
NOW = time.time()
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def unb64(s):
    return base64.b64decode(s).decode() if s else None


# Log lines with the current time, for the end-to-end tests. The app drops
# firewall events more than 7 days old (utils/firewall_events._epoch), so a line
# with a fixed date stops reaching the database a week later: the 21 Nov 2026
# lines failed main #147 on 28 Nov. The parser tests below keep their fixed
# dates; they check the parsing, not the app.
def kern_line_now():
    stamp = datetime.datetime.fromtimestamp(time.time() - 60, IST).strftime("%Y-%m-%dT%H:%M:%S.%f+05:30")
    return TestHostFirewallLines.LINE_AT.format(stamp)


def fail2ban_ban_now():
    # fail2ban and ModSecurity write the server's local time (the agent reads them with time.mktime)
    return TestFail2banLines.BAN_AT.format(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 60)))


def modsec_stamp_now():
    return time.strftime("%a %b %d %H:%M:%S %Y", time.localtime(time.time() - 60))


class TestHostFirewallLines:
    LINE_AT = ("{} ip-10-0-1-5 kernel: [FW-DROP] IN=ens5 OUT= MAC=0a:1b SRC=45.33.32.156 "
               "DST=10.0.1.5 LEN=60 TOS=0x00 PREC=0x00 TTL=50 ID=1 DF PROTO=TCP SPT=51515 DPT=3389 WINDOW=64240 SYN URGP=0")
    LINE = LINE_AT.format("2026-11-21T06:31:51.601234+05:30")

    def test_inbound_drop(self):
        e = agent.parse_kern_line(self.LINE, NOW)
        assert (e["layer"], e["action"], e["src_ip"], e["dst_port"], e["protocol"], e["rule"]) == \
            ("host", "block", "45.33.32.156", 3389, "tcp", "FW-DROP")
        import calendar
        assert e["ts"] == calendar.timegm((2026, 11, 21, 6, 31, 51, 0, 0, 0)) - 5.5 * 3600   # the line's own time

    def test_offset_is_applied(self):
        utc = agent.parse_kern_line(self.LINE.replace("+05:30", "Z"), NOW)["ts"]
        ist = agent.parse_kern_line(self.LINE, NOW)["ts"]
        assert utc - ist == 5.5 * 3600

    def test_outbound_drop_names_the_remote_address(self):
        line = self.LINE.replace("[FW-DROP]", "[FW-DROP-OUT]")
        line = line.replace("SRC=45.33.32.156 DST=10.0.1.5", "SRC=10.0.1.5 DST=198.51.100.66")
        e = agent.parse_kern_line(line, NOW)
        assert (e["src_ip"], e["rule"]) == ("198.51.100.66", "FW-DROP-OUT")
        assert unb64(e["detail_b64"]) == "outbound to this address"

    def test_ban_list_and_old_syslog_format(self):
        line = "Nov 21 06:31:51 web kernel: [12.34] [FW-DROP-BL] IN=ens5 SRC=2001:db8::5 DST=2001:db8::1 PROTO=UDP DPT=53"
        e = agent.parse_kern_line(line, NOW)
        assert (e["src_ip"], e["protocol"], e["rule"], e["dst_port"]) == ("2001:db8::5", "udp", "FW-DROP-BL", 53)

    @pytest.mark.parametrize("line", ["kernel: [UFW BLOCK] SRC=1.2.3.4", "[FW-DROP] SRC=not-an-ip DPT=1", ""])
    def test_other_lines_are_ignored(self, line):
        assert agent.parse_kern_line(line, NOW) is None


class TestFail2banLines:
    BAN_AT = "{},601 fail2ban.actions        [125]: NOTICE  [hrzest-modsec] Ban 45.33.32.156"

    def test_ban_and_unban(self):
        e = agent.parse_fail2ban_line(self.BAN_AT.format("2026-11-21 06:31:51"))
        assert (e["layer"], e["action"], e["src_ip"], e["rule"]) == ("fail2ban", "ban", "45.33.32.156", "hrzest-modsec")
        e = agent.parse_fail2ban_line("2026-11-21 07:31:51,601 fail2ban.actions        [125]: NOTICE  [sshd] Unban 45.33.32.156")
        assert e["action"] == "unban"

    @pytest.mark.parametrize("line", [
        "2026-11-21 06:31:51,601 fail2ban.actions        [125]: NOTICE  [sshd] Restore Ban 45.33.32.156",
        "2026-11-21 06:31:51,601 fail2ban.filter         [125]: INFO    [sshd] Found 45.33.32.156",
        "2026-11-21 06:31:51,601 fail2ban.actions        [125]: NOTICE  [sshd] Ban not-an-ip",
    ])
    def test_not_decisions(self, line):
        assert agent.parse_fail2ban_line(line) is None


class TestModSecurityRecords:
    def record(self, code=403, rules=("941100", "941110", "949110"), ip="45.33.32.156",
               stamp="Sat Nov 21 06:21:24 2026"):
        return json.dumps({"transaction": {
            "client_ip": ip, "time_stamp": stamp,
            "request": {"method": "GET", "http_version": 2.0, "uri": "/acme/x?q=<script>alert(1)</script>"},
            "response": {"http_code": code},
            "messages": [{"message": "m", "details": {"ruleId": r}} for r in rules]}})

    def test_block(self):
        e = agent.parse_modsec_record(self.record(), NOW)
        assert (e["layer"], e["action"], e["src_ip"], e["rule"], e["method"]) == ("proxy", "block", "45.33.32.156", "949110", "GET")
        assert unb64(e["path_b64"]) == "/acme/x?q=<script>alert(1)</script>"
        assert unb64(e["detail_b64"]) == "CRS rules 941100,941110"

    def test_detection_only_is_a_count(self):
        assert agent.parse_modsec_record(self.record(code=200), NOW)["action"] == "count"

    def test_nginx_rate_limit(self):
        e = agent.parse_modsec_record(self.record(code=429, rules=()), NOW)
        assert (e["action"], e["rule"]) == ("block", "nginx_limit_req")

    @pytest.mark.parametrize("bad", ["not json", "{}", json.dumps({"transaction": {"client_ip": "x"}}),
                                     json.dumps({"transaction": {"client_ip": "1.2.3.4", "response": {"http_code": 500}}})])
    def test_ignored(self, bad):
        assert agent.parse_modsec_record(bad, NOW) is None


class TestAwsRecords:
    WAF = {
        "timestamp": 1795669311000, "action": "BLOCK", "terminatingRuleId": "AWS-AWSManagedRulesSQLiRuleSet",
        "terminatingRuleType": "MANAGED_RULE_GROUP",
        "ruleGroupList": [{"ruleGroupId": "AWS#AWSManagedRulesSQLiRuleSet",
                           "terminatingRule": {"ruleId": "SQLi_QUERYARGUMENTS", "action": "BLOCK"}}],
        "httpRequest": {"clientIp": "45.33.32.156", "country": "NL", "uri": "/acme/admin", "args": "id=1' OR 1=1--",
                        "httpMethod": "GET", "headers": [{"name": "Host", "value": "hrzest.com"},
                                                         {"name": "Cookie", "value": "secret"}]},
    }

    def test_waf_block(self):
        e = agent.parse_waf_log(json.dumps(self.WAF))
        assert (e["layer"], e["action"], e["src_ip"], e["country"], e["host"], e["rule"]) == \
            ("edge", "block", "45.33.32.156", "NL", "hrzest.com", "AWSManagedRulesSQLiRuleSet:SQLi_QUERYARGUMENTS")
        assert unb64(e["path_b64"]) == "/acme/admin?id=1' OR 1=1--"
        assert e["ts"] == 1795669311.0
        assert "secret" not in json.dumps(e)                    # headers are never forwarded

    def test_rate_rule_and_captcha(self):
        rec = dict(self.WAF, action="CAPTCHA", terminatingRuleId="rate-login", ruleGroupList=[])
        e = agent.parse_waf_log(json.dumps(rec))
        assert (e["action"], e["rule"]) == ("challenge", "rate-login")

    def test_managed_rules_in_count_mode_are_counts(self):
        rec = dict(self.WAF, action="ALLOW", terminatingRuleId="Default_Action",
                   ruleGroupList=[{"ruleGroupId": "AWS#AWSManagedRulesCommonRuleSet",
                                   "terminatingRule": {"ruleId": "CrossSiteScripting_QUERYARGUMENTS", "action": "BLOCK"}}])
        e = agent.parse_waf_log(json.dumps(rec))
        assert (e["action"], e["rule"]) == ("count", "AWSManagedRulesCommonRuleSet:CrossSiteScripting_QUERYARGUMENTS")
        rec = dict(self.WAF, action="ALLOW", terminatingRuleId="Default_Action",
                   ruleGroupList=[{"ruleGroupId": "AWS#AWSManagedRulesCommonRuleSet", "terminatingRule": None,
                                   "nonTerminatingMatchingRules": [{"ruleId": "SizeRestrictions_BODY", "action": "COUNT"}]}])
        assert agent.parse_waf_log(json.dumps(rec))["rule"] == "AWSManagedRulesCommonRuleSet:SizeRestrictions_BODY"

    def test_a_trusted_address_is_not_a_finding(self):
        rec = dict(self.WAF, action="ALLOW", terminatingRuleId="Default_Action", ruleGroupList=[],
                   nonTerminatingMatchingRules=[{"ruleId": "trusted", "action": "COUNT"}])
        assert agent.parse_waf_log(json.dumps(rec)) is None

    def test_flow_reject_only(self):
        rej = "2 123456789012 eni-0a1b 45.33.32.156 10.0.1.5 51515 5432 6 3 180 1795669300 1795669360 REJECT OK"
        e = agent.parse_flow_log(rej)
        assert (e["layer"], e["src_ip"], e["dst_port"], e["protocol"], e["hits"]) == ("network", "45.33.32.156", 5432, "tcp", 3)
        assert agent.parse_flow_log(rej.replace("REJECT", "ACCEPT")) is None
        assert agent.parse_flow_log("garbage") is None


class TestAggregationAndTail:
    def test_repeats_collapse(self):
        e = {"layer": "host", "action": "block", "src_ip": "45.33.32.156", "rule": "FW-DROP", "dst_port": 22}
        out = agent.aggregate([dict(e), dict(e), dict(e, dst_port=23), dict(e, hits=5)])
        assert sorted(x["hits"] for x in out) == [1, 7]

    def test_tail_starts_at_the_end_follows_appends_and_rotation(self, tmp_path):
        log = tmp_path / "x.log"
        log.write_text("old 1\nold 2\n")
        state = {}
        t = agent.FileTail(str(log), state, "k")
        assert t.read() == []                       # history is not replayed
        with open(log, "a") as fh:
            fh.write("new 1\nnew 2\nhalf")
        assert t.read() == ["new 1", "new 2"]       # the half-written line waits
        with open(log, "a") as fh:
            fh.write(" done\n")
        assert t.read() == ["half done"]
        log.write_text("after truncate\n")          # copytruncate: smaller than the offset
        assert t.read() == ["after truncate"]
        os.replace(log, tmp_path / "x.log.1")
        log.write_text("rotated 1\n")               # new inode
        assert t.read() == ["rotated 1"]

    def test_missing_file_is_reported(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            agent.FileTail(str(tmp_path / "nope"), {}, "k").read()


class TestBanListPlanning:
    def test_never_block_and_live_ssh_peers_are_kept_out(self):
        bl = {"block": [{"cidr": "45.33.32.156/32"}, {"cidr": "198.51.100.0/24"}, {"cidr": "203.0.113.5/32"},
                        {"cidr": "2001:db8::/48"}, {"cidr": "garbage"}]}
        v4, v6, skipped = agent.plan_blocks(bl, agent._networks("203.0.113.0/28"), [ipaddress.ip_address("198.51.100.7")])
        assert v4 == ["45.33.32.156/32"] and v6 == ["2001:db8::/48"]
        assert sorted(skipped) == ["198.51.100.0/24", "203.0.113.5/32"]

    def test_nft_script_replaces_both_sets_atomically(self):
        s = agent.nft_script(["45.33.32.156/32"], [])
        assert s.splitlines()[:2] == ["flush set inet hrzest_fw block4", "flush set inet hrzest_fw block6"]
        assert "add element inet hrzest_fw block4 { 45.33.32.156/32 }" in s
        big = agent.nft_script([f"10.0.{i // 256}.{i % 256}/32" for i in range(1200)], [])
        assert big.count("add element") == 3                     # chunked

    def test_config_validation(self, monkeypatch):
        for k in list(os.environ):
            if k.startswith("HRZEST_FW_"):
                monkeypatch.delenv(k)
        problems = agent.Config().problems()
        assert any("SECRET" in p for p in problems) and any("APP_HOST" in p for p in problems)
        monkeypatch.setenv("HRZEST_FW_SECRET", SECRET)
        monkeypatch.setenv("HRZEST_FW_APP_HOST", "hrzest.com")
        monkeypatch.setenv("HRZEST_FW_WAF_BLOCK_V4", "not-a-ref")
        assert [p for p in agent.Config().problems()] == ["HRZEST_FW_WAF_BLOCK_V4 must be <name>/<id> (terraform output)"]


# ── end to end, against the app ──────────────────────────────────────────────
class _FlaskAppClient(agent.AppClient):
    """agent.AppClient with the HTTP hop replaced by Flask's test client: the
    body, headers and signature are built by the agent's own code."""

    def __init__(self, cfg, client):
        super().__init__(cfg)
        self.flask = client

    def request(self, method, path, body=b"", signed_message=None):
        headers = agent.signed_headers(signed_message if signed_message is not None else body, self.cfg.secret)
        headers["User-Agent"] = f"hrzest-fw-agent/{agent.VERSION}"
        kw = {"headers": headers, "environ_overrides": {"REMOTE_ADDR": "127.0.0.1"}}
        if body:
            r = self.flask.open(path, method=method, data=body, content_type="application/json", **kw)
        else:
            r = self.flask.open(path, method=method, **kw)
        return r.status_code, r.get_data()


@pytest.fixture
def wired(tmp_path, monkeypatch, db_engine, client):
    monkeypatch.setenv("FIREWALL_AGENT_SECRET", SECRET)
    for k in list(os.environ):
        if k.startswith("HRZEST_FW_"):
            monkeypatch.delenv(k)
    env = {"HRZEST_FW_SECRET": SECRET, "HRZEST_FW_APP_URL": "http://127.0.0.1", "HRZEST_FW_SOURCE": "host-test",
           "HRZEST_FW_STATE_DIR": str(tmp_path / "state"), "HRZEST_FW_HOST_ENFORCE": "false",
           "HRZEST_FW_KERNLOG": str(tmp_path / "ufw.log"), "HRZEST_FW_FAIL2BAN_LOG": str(tmp_path / "fail2ban.log"),
           "HRZEST_FW_MODSEC_LOG": str(tmp_path / "audit.json")}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    for name in ("ufw.log", "fail2ban.log", "audit.json"):
        (tmp_path / name).write_text("")

    def clear():
        cur = db_engine.cursor()
        cur.execute("DELETE FROM att_master.firewall_events")
        cur.execute("DELETE FROM att_master.firewall_sources")
        cur.execute("DELETE FROM att_master.soc_ban_reviews WHERE ip='45.33.32.156'")
        cur.execute("DELETE FROM public.banned_ips WHERE ip='45.33.32.156'")
        cur.execute("DELETE FROM public.banned_cidrs")
        db_engine.commit()
        cur.close()
    clear()
    cfg = agent.Config()
    a = agent.Agent(cfg, client=_FlaskAppClient(cfg, flask_app.test_client()))
    yield a, tmp_path
    clear()


class TestEndToEnd:
    def test_every_host_layer_reaches_the_soc(self, wired, db_engine):
        a, d = wired
        a.cycle()                                   # first sight of the logs: start at their end
        line = kern_line_now()
        with open(d / "ufw.log", "a") as fh:
            fh.write(line + "\n" + line + "\n")
        with open(d / "fail2ban.log", "a") as fh:
            fh.write(fail2ban_ban_now() + "\n")
        with open(d / "audit.json", "a") as fh:
            fh.write(TestModSecurityRecords().record(stamp=modsec_stamp_now()) + "\n")
        a.cycle()
        assert all(v.get("ok") for k, v in a.layers.items() if k in ("host", "fail2ban", "proxy", "app_report", "app_blocklist")), a.layers
        cur = db_engine.cursor()
        cur.execute("SELECT layer, action, src_ip, rule, hits, path FROM att_master.firewall_events ORDER BY layer")
        got = {r[0]: r[1:] for r in cur.fetchall()}
        assert got["host"] == ("block", "45.33.32.156", "FW-DROP", 2, None)
        assert got["fail2ban"][:3] == ("ban", "45.33.32.156", "hrzest-modsec")
        assert got["proxy"] == ("block", "45.33.32.156", "949110", 1, "/acme/x?q=<script>alert(1)</script>")
        cur.execute("SELECT source, events_total, status_json FROM att_master.firewall_sources WHERE source='host-test'")
        source, total, status = cur.fetchone()
        assert total == 4 and json.loads(status)["version"] == agent.VERSION
        cur.execute("SELECT status, source FROM att_master.soc_ban_reviews WHERE ip='45.33.32.156'")
        assert cur.fetchone() == ("pending", "fail2ban")       # the host ban waits for an analyst
        cur.close()

    def test_a_console_ban_is_what_the_agent_enforces(self, wired):
        a, _ = wired
        assert waf.ban_ip("45.33.32.156", "SOC: test", banned_by="soc:ana", minutes=60)
        assert waf.ban_cidr("198.51.100.0/24", "SOC: range", banned_by="soc:ana")
        applied = {}

        class FakeHost:
            def apply(self, v4, v6):
                applied["v4"], applied["v6"] = v4, v6
                return True
        a.host = FakeHost()
        status = a.enforce()
        assert applied["v4"] == ["198.51.100.0/24", "45.33.32.156/32"]
        assert status["entries"] == 2

    def test_a_wrong_secret_is_refused_and_reported(self, wired, monkeypatch):
        a, _ = wired
        a.cfg.secret = "b" * 40
        a.cycle()
        assert a.layers["app_report"]["ok"] is False and "401" in a.layers["app_report"]["error"]

    def test_unsent_events_are_kept_for_the_next_cycle(self, wired):
        a, d = wired
        a.cycle()
        a.cfg.secret, real = "b" * 40, a.cfg.secret
        with open(d / "ufw.log", "a") as fh:
            fh.write(kern_line_now() + "\n")
        a.cycle()
        assert len(a.pending) == 1
        a.cfg.secret = real
        a.cycle()
        assert a.pending == []

    def test_signing_matches_the_app(self):
        msg, ts = b'{"x":1}', str(int(time.time()))
        assert agent.sign(msg, ts, SECRET) == firewall_events.sign(msg, ts, SECRET)
        assert ("GET " + agent.BLOCKLIST_PATH).encode() == firewall_events.blocklist_message()
        assert agent.EVENTS_PATH == "/webhooks/firewall/events"


# ── Cloudflare in front (docs/CLOUDFLARE.md) ─────────────────────────────────
ZONE = "0123456789abcdef0123456789abcdef"
TOKEN = "cf-test-token-0123456789abcdefghijklmnop"


class FakeCloudflare:
    """Stands in for agent.CloudflareAPI: the zone's IP Access Rules in memory,
    and canned firewall events for the GraphQL query."""

    def __init__(self, rules=(), events=(), hidden=()):
        self.rules = {r["id"]: r for r in rules}
        self.hidden = list(hidden)          # rules the listing doesn't show (a creation then reports a duplicate)
        self.events = list(events)
        self.calls, self.queries, self.n = [], [], 0

    def rest(self, method, path, body=None, query=None):
        self.calls.append(method)
        if method == "GET":
            return {"success": True, "result": list(self.rules.values()), "result_info": {"total_pages": 1}}
        if method == "POST":
            if any(r["configuration"] == body["configuration"] for r in list(self.rules.values()) + self.hidden):
                raise agent.CloudflareError("Cloudflare refused: 10009 firewallaccessrules.api.duplicate_of_existing")
            self.n += 1
            rid = f"new{self.n}"
            self.rules[rid] = {"id": rid, "mode": "block", "configuration": body["configuration"],
                               "notes": body["notes"], "scope": {"type": "zone"}}
            return {"success": True, "result": self.rules[rid]}
        if method == "DELETE":
            del self.rules[path.rsplit("/", 1)[1]]
            return {"success": True}
        raise AssertionError(method)

    def graphql(self, query, variables):
        self.queries.append(variables)
        f = variables["filter"]
        rows = [r for r in self.events if f["datetime_geq"] <= r["datetime"] < f["datetime_lt"]]
        return {"viewer": {"zones": [{"firewallEventsAdaptive": rows[:agent.CF_EVENTS_LIMIT]}]}}

    def ours(self):
        return sorted(r["configuration"]["value"] for r in self.rules.values() if r["notes"].startswith(agent.CF_NOTE))


def _rule(rid, value, notes, target="ip"):
    return {"id": rid, "mode": "block", "configuration": {"target": target, "value": value}, "notes": notes,
            "scope": {"type": "zone"}}


def _cf_cfg(monkeypatch, **extra):
    for k in list(os.environ):
        if k.startswith("HRZEST_FW_"):
            monkeypatch.delenv(k)
    for k, v in {"HRZEST_FW_SECRET": SECRET, "HRZEST_FW_APP_HOST": "hrzest.com", "HRZEST_FW_CF_ZONE_ID": ZONE,
                 "HRZEST_FW_CF_API_TOKEN": TOKEN, **extra}.items():
        monkeypatch.setenv(k, v)
    return agent.Config()


def _cf_event(ago, ray, action="block", source="firewallCustom", ip="45.33.32.156", rule="9f1e2d", now=None):
    t = (now or time.time()) - ago
    return {"action": action, "source": source, "ruleId": rule, "datetime": agent._iso(t), "rayName": ray,
            "clientIP": ip, "clientCountryName": "US", "clientRequestHTTPHost": "hrzest.com",
            "clientRequestHTTPMethodName": "POST", "clientRequestPath": "/acme/login", "clientRequestQuery": "?x=1"}


class TestCloudflare:
    @pytest.mark.parametrize("cidr, n, first", [
        ("45.33.32.156/32", 1, ("ip", "45.33.32.156")),
        ("198.51.100.0/24", 1, ("ip_range", "198.51.100.0/24")),
        ("198.51.0.0/16", 1, ("ip_range", "198.51.0.0/16")),
        ("198.51.96.0/20", 16, ("ip_range", "198.51.96.0/24")),       # not a size Cloudflare takes: as /24s
        ("198.51.100.248/29", 8, ("ip", "198.51.100.248")),
        ("2001:db8::7/128", 1, ("ip6", "2001:db8::7")),
        ("2001:db8:1::/48", 1, ("ip_range", "2001:db8:1::/48")),
        ("2001:db8:ab00::/40", 256, ("ip_range", "2001:db8:ab00::/48")),
    ])
    def test_a_ban_becomes_rules_cloudflare_can_hold(self, cidr, n, first):
        got = agent.cf_targets(ipaddress.ip_network(cidr))
        assert len(got) == n and got[0] == first

    @pytest.mark.parametrize("cidr", ["10.0.0.0/8", "2001:db8::/80", "2001:db8::/36"])
    def test_a_ban_cloudflare_cannot_hold_exactly_is_never_widened(self, cidr):
        assert agent.cf_targets(ipaddress.ip_network(cidr)) is None

    def test_the_sync_adds_and_removes_only_its_own_rules(self, monkeypatch):
        cfg = _cf_cfg(monkeypatch)
        cf = FakeCloudflare(rules=[
            _rule("f2b", "45.33.32.157", "fail2ban-hrzest-modsec"),          # fail2ban's: already blocks .157
            _rule("old", "203.0.113.9", "hrzest-soc: lifted since"),         # ours, no longer banned
            _rule("cc", "KP", "country rule by hand", target="country"),
        ])
        enforcer = agent.CloudflareEnforcer(cfg, cf)
        bans = [("45.33.32.156/32", "SOC: stuffing <script>"), ("45.33.32.157/32", "SOC: also"), ("198.51.96.0/20", "SOC: range")]
        status = enforcer.apply(bans)
        assert cf.ours() == ["198.51.100.0/24", "198.51.101.0/24", "198.51.102.0/24", "198.51.103.0/24",
                             "198.51.104.0/24", "198.51.105.0/24", "198.51.106.0/24", "198.51.107.0/24",
                             "198.51.108.0/24", "198.51.109.0/24", "198.51.110.0/24", "198.51.111.0/24",
                             "198.51.96.0/24", "198.51.97.0/24", "198.51.98.0/24", "198.51.99.0/24", "45.33.32.156"]
        assert {"f2b", "cc"} <= set(cf.rules) and "old" not in cf.rules
        assert (status["added"], status["removed"], status["pending"]) == (17, 1, 0)
        note = next(r["notes"] for r in cf.rules.values() if r["configuration"]["value"] == "45.33.32.156")
        assert note.startswith("hrzest-soc: SOC: stuffing") and "<" not in note
        cf.calls.clear()
        assert enforcer.apply(bans)["added"] == 0 and cf.calls == []      # unchanged list: no calls at all

    def test_a_big_change_is_spread_over_several_syncs(self, monkeypatch):
        monkeypatch.setattr(agent, "CF_MAX_CHANGES", 5)
        cf = FakeCloudflare()
        enforcer = agent.CloudflareEnforcer(_cf_cfg(monkeypatch), cf)
        bans = [(f"45.33.40.{i}/32", "SOC") for i in range(12)]
        assert [enforcer.apply(bans)["pending"] for _ in range(3)] == [7, 2, 0]
        assert len(cf.ours()) == 12

    def test_an_address_another_rule_already_blocks_is_not_an_error(self, monkeypatch):
        cf = FakeCloudflare(hidden=[_rule("acct", "45.33.32.156", "account-level rule")])
        status = agent.CloudflareEnforcer(_cf_cfg(monkeypatch), cf).apply([("45.33.32.156/32", "SOC")])
        assert status["pending"] == 0

    def test_what_cloudflare_cannot_hold_or_the_cap_leaves_out_is_reported(self, monkeypatch):
        cfg = _cf_cfg(monkeypatch, HRZEST_FW_CF_MAX_RULES="2")
        status = agent.CloudflareEnforcer(cfg, FakeCloudflare()).apply(
            [("2001:db8::/80", "too narrow"), ("45.33.32.1/32", "a"), ("45.33.32.2/32", "b"), ("45.33.32.3/32", "c")])
        assert (status["rules"], status["unexpressible"], status["over_limit"]) == (2, 1, 1)

    @pytest.mark.parametrize("action, want", [("block", "block"), ("managed_challenge", "challenge"),
                                              ("jschallenge", "challenge"), ("log", "count"), ("allow", None), ("skip", None)])
    def test_cloudflare_decisions_map_to_the_consoles(self, action, want):
        e = agent.parse_cloudflare_event(_cf_event(400, "r1", action=action))
        assert (e or {}).get("action") == want
        if e:
            assert (e["layer"], e["src_ip"], e["rule"], e["country"], e["method"]) == \
                ("edge", "45.33.32.156", "cloudflare:firewallCustom:9f1e2d", "US", "POST")
            assert unb64(e["path_b64"]) == "/acme/login?x=1"

    def test_events_without_an_address_are_dropped(self):
        assert agent.parse_cloudflare_event(_cf_event(400, "r1", ip="not-an-ip")) is None

    def test_events_are_read_once_and_only_after_they_have_settled(self, monkeypatch):
        now = 1_800_000_000
        cf = FakeCloudflare(events=[_cf_event(400, "old", now=now), _cf_event(60, "fresh", now=now)])
        src = agent.CloudflareEventsSource(_cf_cfg(monkeypatch), cf, {})
        assert [unb64(e["path_b64"]) for e in src.events(now=now)] == ["/acme/login?x=1"]       # "fresh" waits
        assert len(src.events(now=now + 60)) == 0
        assert len(src.events(now=now + 200)) == 1                                              # now it is read
        assert cf.queries[-1]["zoneTag"] == ZONE

    def test_a_full_answer_carries_on_without_repeats(self, monkeypatch):
        """More events than one answer holds: the next read starts at the last
        second read and skips the events it already sent (only more than
        CF_EVENTS_LIMIT events inside one second could lose some)."""
        monkeypatch.setattr(agent, "CF_EVENTS_LIMIT", 2)
        now = 1_800_000_000
        rows = [_cf_event(400, "a", now=now), _cf_event(399, "b", now=now), _cf_event(399, "c", now=now),
                _cf_event(300, "d", now=now)]
        src = agent.CloudflareEventsSource(_cf_cfg(monkeypatch), FakeCloudflare(events=rows), {})
        got = [len(src.events(now=now + i)) for i in range(4)]
        assert sum(got) == 4

    def test_a_long_outage_reads_back_at_most_a_day(self, monkeypatch):
        now = 1_800_000_000
        cf = FakeCloudflare()
        agent.CloudflareEventsSource(_cf_cfg(monkeypatch), cf, {"cf_events": now - 10 * 86400}).events(now=now)
        assert cf.queries[0]["filter"]["datetime_geq"] == agent._iso(now - agent.CF_EVENTS_MAX_BACKFILL)

    def test_a_refusal_carries_cloudflares_reason_and_never_the_token(self, monkeypatch):
        import io
        import urllib.error

        def opener(req, timeout):
            assert req.get_header("Authorization") == "Bearer " + TOKEN
            body = b'{"success": false, "errors": [{"code": 10000, "message": "Authentication error"}]}'
            raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, io.BytesIO(body))
        api = agent.CloudflareAPI(_cf_cfg(monkeypatch), opener=opener)
        with pytest.raises(agent.CloudflareError) as exc:
            api.rest("GET", f"/zones/{ZONE}/firewall/access_rules/rules")
        assert "Authentication error" in str(exc.value) and TOKEN not in str(exc.value)

    def test_settings_are_checked(self, monkeypatch):
        assert _cf_cfg(monkeypatch).problems() == []
        assert any("ZONE_ID" in p for p in _cf_cfg(monkeypatch, HRZEST_FW_CF_ZONE_ID="hrzest.com").problems())
        assert any("API_TOKEN" in p for p in _cf_cfg(monkeypatch, HRZEST_FW_CF_API_TOKEN="Bearer x y").problems())
        assert not _cf_cfg(monkeypatch, HRZEST_FW_CF_ZONE_ID="", HRZEST_FW_CF_API_TOKEN="").cf_enabled()

    def test_end_to_end_a_console_ban_reaches_cloudflare_and_its_blocks_reach_the_console(self, wired, monkeypatch, db_engine):
        _, tmp = wired
        monkeypatch.setenv("HRZEST_FW_CF_ZONE_ID", ZONE)
        monkeypatch.setenv("HRZEST_FW_CF_API_TOKEN", TOKEN)
        cfg = agent.Config()
        cf = FakeCloudflare(events=[_cf_event(400, "ray-1"), _cf_event(390, "ray-2", action="managed_challenge",
                                                                       source="ratelimit", rule="")])
        a = agent.Agent(cfg, client=_FlaskAppClient(cfg, flask_app.test_client()), cf_api=cf)
        assert waf.ban_ip("45.33.32.156", "SOC: test", banned_by="soc:ana", minutes=60)
        a.cycle()
        assert a.layers["cloudflare_blocklist"]["ok"] and a.layers["edge"]["ok"], a.layers
        assert cf.ours() == ["45.33.32.156"]
        cur = db_engine.cursor()
        cur.execute("SELECT action, src_ip, rule FROM att_master.firewall_events WHERE layer='edge' ORDER BY action")
        assert cur.fetchall() == [("block", "45.33.32.156", "cloudflare:firewallCustom:9f1e2d"),
                                  ("challenge", "45.33.32.156", "cloudflare:ratelimit")]
        cur.close()
        edge = next(x for x in firewall_events.overview(24)["layers"] if x["layer"] == "edge")
        assert edge["coverage"]["state"] == "ok" and edge["block"] == 1
        assert a.status()["mode"] == "cloudflare"
        # The ban is lifted: the rule goes at the next sync.
        cur = db_engine.cursor()
        cur.execute("DELETE FROM public.banned_ips WHERE ip='45.33.32.156'")
        db_engine.commit()
        cur.close()
        a.cf_edge.reconciled = 0
        a.enforce()
        assert cf.ours() == []
