"""Security review 2026-12-15: URL secrets in logs, and the /healthz commit check.

- nginx's JSON access log (hzwaf_json, scripts/host-hardening/nginx/) wrote
  $request_uri and $http_referer whole: password-reset, app sign-in and
  offer-letter tokens, and signup / OAuth values in the query string, all
  landed in /var/log/nginx/hrzest-access.json. gunicorn's own access log was
  already redacted (utils/log_redaction.py, review 2026-11-20); nginx now
  maps both fields through the same routes and parameters.
- A security event raised while serving one of those pages stored the token
  in security_events.path.
- /healthz?commit=<sha> told anyone whether a commit is live. The repository
  is public, so that said which fixes were deployed yet. HEALTHZ_COMMIT_TOKEN
  now limits the answer to deploy tooling.
"""
import re
from pathlib import Path

import pytest

import blueprints.health as health
from utils import log_redaction

ROOT = Path(__file__).resolve().parent.parent
WAF_HTTP = ROOT / "scripts" / "host-hardening" / "nginx" / "hrzest-waf-http.conf"


# ── nginx access log ─────────────────────────────────────────────────
def _nginx_map(variable):
    """The map that defines $variable in hrzest-waf-http.conf, as a function
    that does what nginx does with it: the first regex that matches wins, and
    its value is built from the regex's named captures; otherwise the default."""
    text = WAF_HTTP.read_text(encoding="utf-8")
    m = re.search(r"map \$(\w+) \$" + variable + r" \{\n(.*?)\n\}", text, re.S)
    assert m, f"no map for ${variable}"
    source, body = m.group(1), m.group(2)
    entries = re.findall(r'"~(\*?)(.+?)"\s+"(.*?)";', body)
    assert entries, body
    default = re.search(r"^\s*default \$(\w+);", body, re.M).group(1)
    assert default == source, "the default must log the original value"
    compiled = [(re.compile(rx.replace("(?<", "(?P<"), re.I if star else 0), value)
                for star, rx, value in entries]

    def apply(value):
        for rx, out in compiled:
            hit = rx.search(value)
            if hit:
                return re.sub(r"\$\{(\w+)\}", lambda g: hit.group(g.group(1)) or "", out)
        return value
    return apply


def _log_format():
    text = WAF_HTTP.read_text(encoding="utf-8")
    block = re.search(r"log_format hzwaf_json escape=json(.*?);", text, re.S).group(1)
    return "".join(re.findall(r"'([^']*)'", block))


def test_the_access_log_writes_the_redacted_uri_and_referer():
    fmt = _log_format()
    assert '"uri":"$hzwaf_log_uri"' in fmt and '"referer":"$hzwaf_log_referer"' in fmt
    assert "$request_uri" not in fmt and "$http_referer" not in fmt


@pytest.mark.parametrize("uri, logged", [
    ("/employee_reset_password/Zq3kTOKENsecret99", "/employee_reset_password/[redacted]"),
    ("/acme/admin_reset_password/Zq3kTOKENsecret99?next=/x", "/acme/admin_reset_password/[redacted]"),
    ("/mobile_bridge_login/Zq3kTOKENsecret99", "/mobile_bridge_login/[redacted]"),
    ("/offer_letter_pdf/Zq3kTOKENsecret99", "/offer_letter_pdf/[redacted]"),
    ("/offer_letter_respond/Zq3kTOKENsecret99/accept", "/offer_letter_respond/[redacted]/accept"),
    ("/oauth/callback?code=Zq3kTOKENsecret99&state=Zq3kSTATE", "/oauth/callback?[redacted]"),
    ("/org/apply?step=2&token=Zq3kTOKENsecret99", "/org/apply?[redacted]"),
    ("/signup/payment?ACCESS_TOKEN=Zq3kTOKENsecret99", "/signup/payment?[redacted]"),
    # nothing secret: logged as it came
    ("/acme/api/login", "/acme/api/login"),
    ("/reports?month=5&barcode=1&encode=2", "/reports?month=5&barcode=1&encode=2"),
    ("/", "/"),
])
def test_the_uri_map(uri, logged):
    assert _nginx_map("hzwaf_log_uri")(uri) == logged


@pytest.mark.parametrize("referer, logged", [
    ("https://hrzest.com/employee_reset_password/Zq3kTOKENsecret99",
     "https://hrzest.com/employee_reset_password/[redacted]"),
    ("https://hrzest.com/acme/offer_letter_respond/Zq3kTOKENsecret99/decline",
     "https://hrzest.com/acme/offer_letter_respond/[redacted]/decline"),
    ("https://hrzest.com/org/status?token=Zq3kTOKENsecret99", "https://hrzest.com/org/status?[redacted]"),
    ("https://hrzest.com/dashboard", "https://hrzest.com/dashboard"),
    ("", ""),
])
def test_the_referer_map(referer, logged):
    assert _nginx_map("hzwaf_log_referer")(referer) == logged


def test_nginx_covers_what_the_app_log_covers():
    """One list of secret-bearing routes and parameters: a route added to
    utils/log_redaction.py without nginx (or the reverse) fails here."""
    def alternatives(pattern):
        return set(re.search(r"\(\?:([a-z_|]+)\)", pattern).group(1).split("|"))
    app_routes = alternatives(log_redaction._PATH_TOKEN_RE.pattern.replace('"', ""))
    app_params = alternatives(log_redaction._QUERY_TOKEN_RE.pattern)
    text = WAF_HTTP.read_text(encoding="utf-8")
    for variable in ("hzwaf_log_uri", "hzwaf_log_referer"):
        body = re.search(r"map \$\w+ \$" + variable + r" \{\n(.*?)\n\}", text, re.S).group(1)
        path_rx, query_rx = re.findall(r'"~\*(.+?)"\s+"', body)
        assert alternatives(path_rx) == app_routes, variable
        assert alternatives(query_rx) == app_params, variable


# ── security events ──────────────────────────────────────────────────
def test_a_security_event_on_a_reset_page_stores_no_token(client, db_engine):
    from extensions import log_security_event
    from utils.async_writer import _write_queue
    cur = db_engine.cursor()
    cur.execute("SELECT COALESCE(MAX(id), 0) FROM security_events")
    mark = cur.fetchone()[0]
    with client.application.test_request_context("/employee_reset_password/Zq3kTOKENsecret99"):
        log_security_event("test.url_secret_path", "event on a reset page", level="WARNING")
    _write_queue.join()
    cur.execute("SELECT path FROM security_events WHERE id > %s AND event_type='test.url_secret_path'", (mark,))
    [(path,)] = cur.fetchall()
    cur.close()
    assert path == "/employee_reset_password/[redacted]"


# ── /healthz?commit= ─────────────────────────────────────────────────
def _head():
    health._running_commit.cache_clear()
    return health._running_commit()


def test_without_a_token_configured_the_commit_check_answers_as_before(client, monkeypatch):
    monkeypatch.delenv("HEALTHZ_COMMIT_TOKEN", raising=False)
    assert client.get(f"/healthz?commit={_head()}").get_json()["commit_match"] is True


def test_with_a_token_configured_only_its_holder_gets_the_commit_answer(client, monkeypatch):
    monkeypatch.setenv("HEALTHZ_COMMIT_TOKEN", "deploy-check-7f3a9c1e5b2d4f60")
    head = _head()
    for headers in ({}, {health.COMMIT_CHECK_HEADER: "wrong"}, {health.COMMIT_CHECK_HEADER: ""}):
        body = client.get(f"/healthz?commit={head}", headers=headers).get_json()
        assert body == {"status": "ok", "db": "connected"}, headers
    body = client.get(f"/healthz?commit={head}",
                      headers={health.COMMIT_CHECK_HEADER: "deploy-check-7f3a9c1e5b2d4f60"}).get_json()
    assert body["commit_match"] is True
    # The health answer itself stays open: load balancers and monitors use it.
    assert client.get("/healthz").get_json() == {"status": "ok", "db": "connected"}


def test_the_deploy_script_sends_the_token():
    script = (ROOT / "ci" / "jenkins" / "deploy_prod.ps1").read_text(encoding="utf-8")
    assert f"$checkHeaders['{health.COMMIT_CHECK_HEADER}'] = $env:HEALTHZ_COMMIT_TOKEN" in script
    assert re.search(r'Invoke-RestMethod -Uri "\$ProdUrl/healthz\?commit=\$Commit" -Headers \$checkHeaders', script)
