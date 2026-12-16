"""The host and edge firewall configuration in the repository stays in step
with the app it protects (docs/FIREWALL.md). These run in CI without nginx,
ModSecurity, fail2ban or AWS: they catch drift -- a new sign-in route the
rate limits don't cover, a photo field the WAF would refuse, an audit log
that starts recording cookies -- before it reaches the server.

The configurations themselves were exercised on Ubuntu 24.04 (nginx 1.24,
libmodsecurity 3.0.12, OWASP CRS 4.30.0, fail2ban 1.0.2, ufw 0.36) and with
`terraform validate` (AWS provider 6.x); see the PR description.
"""
import importlib.util
import ipaddress
import os
import pathlib
import re
import shutil
import subprocess

import pytest

from extensions import app as flask_app

ROOT = pathlib.Path(__file__).resolve().parent.parent
HH = ROOT / "scripts" / "host-hardening"
MODSEC = HH / "modsecurity"


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _text(path):
    return path.read_bytes().decode()


def _login_paths():
    """Every route the app answers a sign-in POST on."""
    out = set()
    for rule in flask_app.url_map.iter_rules():
        r = rule.rule
        if "POST" in (rule.methods or ()) and re.search(r"(?:^|/)(?:[a-z_-]*login|signin)(?:/verify)?$", r) \
                and "<" not in r and "wp-login" not in r:
            out.add(r)
    return out


def _nginx_login_regex():
    m = re.search(r"location ~ (\^/\(\?:\[a-z0-9\]\[a-z0-9-\]\*/\)\?\(\?:[^ ]*login[^ ]*\)\$) \{", _text(HH / "nginx" / "hrzest-site.conf"))
    assert m, "login location not found in hrzest-site.conf"
    return re.compile(m.group(1))


def _terraform_regexes(local_name):
    body = _text(ROOT / "infra" / "terraform" / "edge" / "main.tf")
    # The closing bracket on its own line: the regexes themselves contain "]".
    block = re.search(local_name + r" = \[\n(.*?)\n\s*\]", body, re.S).group(1)
    return [re.compile(s.replace("\\\\", "\\")) for s in re.findall(r'"([^"]+)"', block)]


class TestSignInCoverage:
    def test_the_app_has_the_sign_in_routes_we_expect(self):
        paths = _login_paths()
        assert {"/login", "/admin_login", "/api/login", "/api/employee/login", "/socperson/login"} <= paths

    @pytest.mark.parametrize("prefix", ["", "/acme"])
    def test_every_sign_in_route_is_rate_limited_by_nginx_and_the_edge(self, prefix):
        nginx = _nginx_login_regex()
        edge = _terraform_regexes("login_path_regexes")
        for path in _login_paths():
            if path.startswith(("/super_admin", "/socperson")) and prefix:
                continue        # platform consoles have no company prefix
            full = prefix + path
            assert nginx.match(full), f"nginx login location misses {full}"
            assert any(r.match(full) for r in edge), f"edge rate-login misses {full}"

    def test_edge_patterns_fit_aws_limits(self):
        for name in ("login_path_regexes", "payroll_path_regexes"):
            for r in _terraform_regexes(name):
                assert len(r.pattern) <= 200, f"AWS WAF caps a regex at 200 characters: {r.pattern}"
                assert "(" not in r.pattern.replace("(?:", ""), "AWS WAF rejects capturing groups"

    def test_payroll_routes_are_covered(self):
        edge = _terraform_regexes("payroll_path_regexes")
        payroll = [r.rule for r in flask_app.url_map.iter_rules() if "payroll" in r.rule and "<" not in r.rule]
        assert payroll
        for path in payroll:
            assert any(r.match(path) for r in edge), path


class TestModSecurityExclusions:
    def test_photo_block_is_what_the_generator_writes(self):
        gen = _load(MODSEC / "gen_photo_exclusions.py", "gen_photo_exclusions")
        current = _text(MODSEC / "hrzest-before-crs.conf")
        assert gen.render(current) == current, "run scripts/host-hardening/modsecurity/gen_photo_exclusions.py"

    def test_every_liveness_frame_the_app_reads_is_covered(self):
        from utils import liveness
        gen = _load(MODSEC / "gen_photo_exclusions.py", "gen_photo_exclusions")
        assert gen.FRAMES == liveness.MAX_FRAMES

    def test_photo_fields_are_the_ones_the_app_reads(self):
        gen = _load(MODSEC / "gen_photo_exclusions.py", "gen_photo_exclusions")
        src = "".join(_text(p) for p in (ROOT / "blueprints").rglob("*.py"))
        for field in gen.FIELDS:
            assert re.search(r'\.get\(\s*"' + field + '"', src), f"no route reads {field!r} any more"

    def test_check_in_photos_never_trip_the_os_file_rule(self):
        # 930120 matched inside a kiosk check-in photo's base64 (2026-11-30)
        # and blocked it; the photo and liveness-frame fields are excluded.
        before = _text(MODSEC / "hrzest-before-crs.conf")
        gen = _load(MODSEC / "gen_photo_exclusions.py", "gen_photo_exclusions")
        assert "930120" in gen.RULES
        for target in ("ARGS:json.face_image", "ARGS:face_image", "ARGS:json.liveness.frames.array_0",
                       f"ARGS:json.liveness.frames.array_{gen.FRAMES - 1}"):
            assert f"ruleRemoveTargetById=930120;{target}" in before, target

    def test_browser_reports_are_logged_never_blocked(self):
        # Browser-sent CSP reports tripped 934110 + 941170 every minute or
        # two; five blocks got the office's address banned by fail2ban
        # (2026-11-30). Both report endpoints run in DetectionOnly.
        before = _text(MODSEC / "hrzest-before-crs.conf")
        m = re.search(r'SecRule REQUEST_FILENAME "@rx ([^"]+)" \\\n\s+"id:1001002,phase:1,pass,nolog,'
                      r'ctl:ruleEngine=DetectionOnly"', before)
        assert m, "the browser-report exclusion is missing"
        rx = re.compile(m.group(1))
        for path in ("/csp-report", "/api/client-log", "/gradzest/csp-report"):
            assert rx.match(path), path
        for path in ("/attendance", "/csp-report/x", "/api/client-logs", "/x/y/csp-report", "/login"):
            assert not rx.match(path), path

    def test_rule_ids_are_unique_and_in_this_apps_range(self):
        ids = []
        for f in ("modsecurity.conf", "hrzest-before-crs.conf", "hrzest-after-crs.conf"):
            ids += re.findall(r'"id:(\d+)', _text(MODSEC / f))
        assert len(ids) == len(set(ids))
        assert all(i.startswith(("2000", "1001", "1002")) for i in ids)

    def test_credential_fields_are_never_inspected(self):
        before = _text(MODSEC / "hrzest-before-crs.conf")
        for field in ("password", "new_password", "confirm_password", "current_password", "admin_password", "pin",
                      "otp_code", "totp_code"):
            assert f"OWASP_CRS;ARGS:{field}," in before or f"OWASP_CRS;ARGS:{field}\"" in before, field
            assert f"OWASP_CRS;ARGS:json.{field}" in before, field

    def test_the_audit_log_never_records_headers_or_bodies(self):
        conf = _text(MODSEC / "modsecurity.conf")
        parts = re.search(r"^SecAuditLogParts (\S+)$", conf, re.M).group(1)
        assert not set(parts) & set("BCIEFJK"), parts
        assert "SecResponseBodyAccess Off" in conf
        assert re.search(r"^SecRuleEngine __ENGINE__$", conf, re.M)

    def test_crs_pin(self):
        script = _text(HH / "install_nginx_waf.sh")
        version = re.search(r"^CRS_VERSION=(\S+)$", script, re.M).group(1)
        assert re.fullmatch(r"[0-9a-f]{64}", re.search(r"^CRS_SHA256=(\S+)$", script, re.M).group(1))
        assert f"ver:'OWASP_CRS/{version}'" in _text(MODSEC / "crs-setup.conf")


class TestNginx:
    def test_no_name_collides_with_an_existing_config(self):
        http = _text(HH / "nginx" / "hrzest-waf-http.conf")
        for zone in re.findall(r"zone=(\w+):", http):
            assert zone.startswith("hzwaf_"), zone
        # Ubuntu's nginx.conf sets these in http{}; a second one there fails to load.
        for directive in ("keepalive_timeout", "ssl_protocols", "ssl_prefer_server_ciphers", "server_tokens",
                          "limit_req_status", "sendfile"):
            assert not re.search(rf"^\s*{directive}\b", http, re.M), directive

    def test_the_auth_filter_matches_the_access_log_format(self):
        http = _text(HH / "nginx" / "hrzest-waf-http.conf")
        fmt = "".join(re.findall(r"'([^']*)'", re.search(r"log_format hzwaf_json escape=json(.*?);", http, re.S).group(1)))
        values = {"time_iso8601": "2026-11-21T06:21:24+00:00", "remote_addr": "203.0.113.7", "request_method": "POST",
                  "hzwaf_log_uri": "/acme/api/login", "status": "401", "body_bytes_sent": "40", "request_time": "0.012",
                  "host": "hrzest.com", "http_user_agent": "okhttp/4.12", "hzwaf_log_referer": "", "request_id": "abc",
                  "upstream_status": "401"}
        line = re.sub(r"\$(\w+)", lambda m: values[m.group(1)], fmt)
        failregex = re.search(r"^failregex = (.*)$", _text(HH / "fail2ban" / "filter-hrzest-nginx-auth.conf"), re.M).group(1)
        rx = re.compile(failregex.replace("<HOST>", r"(?P<host>[0-9a-fA-F.:]+)"))
        m = rx.search(line)
        assert m and m.group("host") == "203.0.113.7"
        assert not rx.search(line.replace('"status":401', '"status":200'))


class TestScripts:
    SCRIPTS = [ROOT / "scripts" / "harden_host_firewall.sh", HH / "install_nginx_waf.sh",
               HH / "install_fail2ban_web.sh", ROOT / "scripts" / "firewall_agent" / "install_firewall_agent.sh",
               HH / "cloudflare" / "update_cloudflare_ips.sh", HH / "cloudflare" / "aws_sg_cloudflare.sh"]

    @pytest.mark.parametrize("path", SCRIPTS, ids=lambda p: p.name)
    def test_strict_mode_and_lf_endings(self, path):
        raw = path.read_bytes()
        assert b"\r\n" not in raw
        text = raw.decode()
        assert text.startswith("#!/usr/bin/env bash\n")
        assert "\nset -euo pipefail\n" in text
        assert "--dry-run" in text

    def test_the_bare_metal_script_never_carries_the_container_nat_redirects(self):
        text = _text(ROOT / "scripts" / "harden_host_firewall.sh")
        assert "REDIRECT --to-port" not in text and "8443" in text      # it refuses them, it never adds them

    def test_agent_layers_are_ones_the_app_accepts(self):
        from utils import firewall_events
        agent = _text(ROOT / "scripts" / "firewall_agent" / "hrzest_fw_agent.py")
        layers = set(re.findall(r'"layer": "(\w+)"', agent))
        assert layers and layers <= set(firewall_events.REPORTER_LAYERS)


CF = HH / "cloudflare"


def _cf_ranges(name):
    lines = (CF / name).read_text(encoding="utf-8").splitlines()
    return [ipaddress.ip_network(x.strip()) for x in lines if x.strip() and not x.startswith("#")]


class TestCloudflareEdge:
    """docs/CLOUDFLARE.md: the pinned ranges and the --cloudflare wiring."""

    @pytest.mark.parametrize("name,family,least", [("ips-v4.txt", 4, 10), ("ips-v6.txt", 6, 3)])
    def test_pinned_ranges_are_public_networks_of_one_family(self, name, family, least):
        nets = _cf_ranges(name)
        assert len(nets) >= least and len(set(nets)) == len(nets)
        assert all(n.version == family and n.is_global and n.prefixlen >= 8 for n in nets)
        assert b"\r\n" not in (CF / name).read_bytes()

    def test_nginx_trusts_cf_connecting_ip_only_in_cloudflare_mode(self):
        text = _text(HH / "install_nginx_waf.sh")
        assert "--cloudflare) CLOUDFLARE=1" in text
        assert "--cloudflare and --real-ip-from exclude each other" in text
        updater = _text(CF / "update_cloudflare_ips.sh")
        assert 'echo "real_ip_header CF-Connecting-IP;"' in updater
        assert "real_ip_recursive" not in updater       # one hop: Cloudflare's peer address decides
        site = _text(HH / "nginx" / "hrzest-site.conf")
        # every server block that logs (the two redirects too) takes the visitor's address
        assert site.count("include /etc/nginx/snippets/hrzest-realip.conf;") == site.count("access_log /var/log/nginx/hrzest-access.json")

    def test_firewall_and_fail2ban_have_a_cloudflare_mode(self):
        fw = _text(ROOT / "scripts" / "harden_host_firewall.sh")
        assert "direct|edge|cloudflare)" in fw and 'WEB_LABEL="web from cloudflare"' in fw
        f2b = _text(HH / "install_fail2ban_web.sh")
        assert "cloudflare-token[cfzone=" in f2b
        assert 'install -D -m 0600 "$TMP/cf" "$CF_JAIL"' in f2b    # the file holds the API token
        assert "umask 077" in f2b
        assert 'notes="fail2ban-%s"' in f2b        # the stock label "Fail2Ban <name>" breaks its unban URL
        assert "systemctl restart fail2ban" in f2b and "systemctl reload fail2ban" not in f2b
        assert "curl -s -m 20 -H @-" in f2b         # the token is checked first, and never on a command line

    def test_security_group_script_refuses_to_apply_before_dns_moves(self):
        text = _text(CF / "aws_sg_cloudflare.sh")
        assert "cf-ray" in text and 'DRY="${DRY:-1}"' in text

    def test_security_group_prefix_lists_hold_every_range(self):
        text = _text(CF / "aws_sg_cloudflare.sh")
        max4 = int(re.search(r"PL_MAX4=(\d+)", text).group(1))
        max6 = int(re.search(r"PL_MAX6=(\d+)", text).group(1))
        assert len(_cf_ranges("ips-v4.txt")) <= max4
        assert len(_cf_ranges("ips-v6.txt")) <= max6
        # Each list is used by two rules (80, 443) and counts as its maximum size
        # towards the security group's 60 rules per address family.
        assert 2 * max4 < 60 and 2 * max6 < 60
        assert "modify-managed-prefix-list" in text and "--current-version" in text

    @pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="needs a POSIX bash")
    def test_printed_realip_snippet_lists_every_range(self):
        out = subprocess.run(["bash", str(CF / "update_cloudflare_ips.sh"), "--print-realip", str(CF)],
                             capture_output=True, text=True, check=True).stdout
        trusted = re.findall(r"^set_real_ip_from (\S+);$", out, re.M)
        assert trusted == [str(n) for n in _cf_ranges("ips-v4.txt") + _cf_ranges("ips-v6.txt")]
        assert out.rstrip().endswith("real_ip_header CF-Connecting-IP;")
