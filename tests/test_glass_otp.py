"""The glass login-code page (templates/_glass_otp.html, static/glass-otp.*):
the JSON answers /mfa_verify and the /super_admin/login code step give its
script, "Resend code" (/mfa_resend, /super_admin/login/resend), and the page
itself (CSP-safe, still a plain form without JS)."""
import re
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
JSON = {"Accept": "application/json"}


@pytest.fixture
def mfa_on(client):
    client.application.config["MANDATORY_LOGIN_MFA"] = True
    yield
    client.application.config["MANDATORY_LOGIN_MFA"] = False


@pytest.fixture
def sent(monkeypatch):
    """Every login-code email: (to, username, role label, code)."""
    import blueprints.auth as auth_module
    mails = []
    monkeypatch.setattr(auth_module, "send_mfa_login_email",
                        lambda to, user, role, secret, code: mails.append((to, user, role, code)))
    return mails


def _start(client, identifier, password):
    resp = client.post("/login", data={"identifier": identifier, "password": password}, follow_redirects=False)
    assert resp.headers.get("Location") == "/mfa_verify"


def _age_code(client, seconds, key="mfa_issued_at"):
    with client.session_transaction() as s:
        s[key] = time.time() - seconds


def _wrong(code):
    return "000000" if code != "000000" else "111111"


class TestTenantCodePage:
    def test_page_is_the_glass_card(self, client, seed_admin, mfa_on, sent):
        _start(client, seed_admin["username"], seed_admin["password"])
        page = client.get("/mfa_verify").get_data(as_text=True)
        assert 'class="gotp' in page and 'name="otp_code"' in page
        assert 'action="/mfa_verify"' in page and 'action="/mfa_resend"' in page
        assert "/static/glass-otp.css" in page and "/static/glass-otp.js" in page
        assert "Signing in as <b>test_admin</b>" in page
        # The resend countdown starts from the code just sent.
        wait = int(re.search(r'data-wait="(\d+)"', page).group(1))
        assert 55 <= wait <= 60
        # Both forms carry the CSRF field (added server-side).
        assert page.count('name="_csrf_token"') >= 2

    def test_json_right_code_opens_the_dashboard(self, client, seed_admin, mfa_on, sent):
        _start(client, seed_admin["username"], seed_admin["password"])
        resp = client.post("/mfa_verify", data={"otp_code": sent[-1][3]}, headers=JSON)
        assert resp.status_code == 200
        assert resp.get_json() == {"ok": True, "redirect": "/admin"}
        with client.session_transaction() as s:
            assert s.get("admin_logged_in") is True
        # The dashboard's login loader still shows (app_setup/tenant.py).
        assert any(c.startswith("hrz_login_ok=1") for c in resp.headers.getlist("Set-Cookie"))

    def test_json_wrong_code(self, client, seed_admin, mfa_on, sent):
        _start(client, seed_admin["username"], seed_admin["password"])
        body = client.post("/mfa_verify", data={"otp_code": _wrong(sent[-1][3])}, headers=JSON).get_json()
        assert body == {"ok": False, "msg": "Invalid code: that is not the latest code we emailed. "
                                            "Check your inbox and try again."}
        with client.session_transaction() as s:
            assert not s.get("admin_logged_in") and s.get("mfa_pending")

    def test_fifth_wrong_try_ends_the_sign_in(self, client, seed_admin, mfa_on, sent):
        _start(client, seed_admin["username"], seed_admin["password"])
        wrong = _wrong(sent[-1][3])
        for _ in range(4):
            assert "redirect" not in client.post("/mfa_verify", data={"otp_code": wrong}, headers=JSON).get_json()
        body = client.post("/mfa_verify", data={"otp_code": wrong}, headers=JSON).get_json()
        assert body["ok"] is False and body["redirect"] == "/login"
        assert body["msg"].startswith("Invalid code: too many wrong tries")
        with client.session_transaction() as s:
            assert not s.get("mfa_pending")

    def test_fifth_wrong_try_without_js_shows_sign_in_again(self, client, seed_admin, mfa_on, sent):
        _start(client, seed_admin["username"], seed_admin["password"])
        wrong = _wrong(sent[-1][3])
        for _ in range(5):
            resp = client.post("/mfa_verify", data={"otp_code": wrong})
        page = resp.get_data(as_text=True)
        assert resp.status_code == 200 and "too many wrong tries" in page
        assert 'name="otp_code"' not in page and "Sign in again" in page

    def test_json_expired_code(self, client, seed_admin, mfa_on, sent):
        _start(client, seed_admin["username"], seed_admin["password"])
        _age_code(client, 301)
        body = client.post("/mfa_verify", data={"otp_code": sent[-1][3]}, headers=JSON).get_json()
        assert body["ok"] is False and body["redirect"] == "/login"
        assert body["msg"].startswith("Code expired:")

    def test_json_without_a_sign_in_waiting(self, client):
        body = client.post("/mfa_verify", data={"otp_code": "123456"}, headers=JSON).get_json()
        assert body == {"ok": False, "msg": "Session expired: sign in again to get a code.", "redirect": "/login"}

    def test_resend_too_soon(self, client, seed_admin, mfa_on, sent):
        _start(client, seed_admin["username"], seed_admin["password"])
        body = client.post("/mfa_resend", headers=JSON).get_json()
        assert body["ok"] is False and body["msg"].startswith("Too soon:") and 0 < body["wait"] <= 60
        assert len(sent) == 1

    def test_resend_replaces_the_code(self, client, seed_admin, mfa_on, sent):
        _start(client, seed_admin["username"], seed_admin["password"])
        old = sent[-1][3]
        _age_code(client, 61)
        body = client.post("/mfa_resend", headers=JSON).get_json()
        assert body == {"ok": True, "msg": "New code sent: check your email. It replaces the earlier code.",
                        "wait": 60}
        assert len(sent) == 2
        to, user, role, new = sent[-1]
        assert (to, user, role) == ("admin@test.local", "test_admin", "Executive Administrator")
        if new != old:
            assert client.post("/mfa_verify", data={"otp_code": old}, headers=JSON).get_json()["ok"] is False
        assert client.post("/mfa_verify", data={"otp_code": new}, headers=JSON).get_json()["ok"] is True

    def test_resend_for_an_employee(self, client, seed_employee, mfa_on, sent):
        _start(client, seed_employee["employee_id"], seed_employee["password"])
        _age_code(client, 61)
        assert client.post("/mfa_resend", headers=JSON).get_json()["ok"] is True
        assert sent[-1][:3] == ("emp@test.local", "TST001", "Employee")
        body = client.post("/mfa_verify", data={"otp_code": sent[-1][3]}, headers=JSON).get_json()
        assert body == {"ok": True, "redirect": "/employee_portal"}

    def test_resends_are_capped(self, client, seed_admin, mfa_on, sent):
        _start(client, seed_admin["username"], seed_admin["password"])
        for _ in range(3):
            _age_code(client, 61)
            assert client.post("/mfa_resend", headers=JSON).get_json()["ok"] is True
        _age_code(client, 61)
        body = client.post("/mfa_resend", headers=JSON).get_json()
        assert body["ok"] is False and body["msg"].startswith("Too many codes:")
        assert len(sent) == 4

    def test_resend_after_the_code_is_used_up(self, client, seed_admin, mfa_on, sent, db_engine):
        _start(client, seed_admin["username"], seed_admin["password"])
        cur = db_engine.cursor()
        cur.execute("UPDATE login_otp_challenges SET attempts = 5")
        cur.close()
        _age_code(client, 61)
        body = client.post("/mfa_resend", headers=JSON).get_json()
        assert body["ok"] is False and body["redirect"] == "/login"
        assert len(sent) == 1

    def test_resend_without_js(self, client, seed_admin, mfa_on, sent):
        _start(client, seed_admin["username"], seed_admin["password"])
        _age_code(client, 61)
        resp = client.post("/mfa_resend", follow_redirects=False)
        assert resp.status_code == 302 and resp.headers["Location"] == "/mfa_verify"
        page = client.get("/mfa_verify").get_data(as_text=True)
        assert "New code sent: check your email." in page
        assert len(sent) == 2

    def test_resend_without_a_sign_in_waiting(self, client):
        resp = client.post("/mfa_resend", follow_redirects=False)
        assert resp.status_code == 302 and resp.headers["Location"] == "/login"


class TestPlatformCodeStep:
    USERNAME = "pa_glass_otp_admin"
    PASSWORD = "PaGlassOtp@123"

    @pytest.fixture(autouse=True)
    def _setup(self, client, db_engine, monkeypatch):
        from utils.auth import generate_password_hash
        import blueprints.platform_admin.auth as pa_module
        original = client.application.config.get("MANDATORY_PLATFORM_ADMIN_MFA")
        client.application.config["MANDATORY_PLATFORM_ADMIN_MFA"] = True
        cur = db_engine.cursor()
        cur.execute("DELETE FROM att_master.platform_admins WHERE username=%s", (self.USERNAME,))
        cur.execute("INSERT INTO att_master.platform_admins (username, password, email) VALUES (%s,%s,%s)",
                    (self.USERNAME, generate_password_hash(self.PASSWORD), "pa_glass@test.local"))
        self.sent = []
        monkeypatch.setattr(pa_module, "send_mfa_login_email",
                            lambda to, user, role, secret, code: self.sent.append((to, user, role, code)))
        yield
        cur.execute("DELETE FROM att_master.platform_admins WHERE username=%s", (self.USERNAME,))
        cur.execute("DELETE FROM att_master.login_otp_challenges WHERE username=%s", (self.USERNAME,))
        cur.close()
        client.application.config["MANDATORY_PLATFORM_ADMIN_MFA"] = original

    def _start(self, client):
        resp = client.post("/super_admin/login", data={"username": self.USERNAME, "password": self.PASSWORD})
        page = resp.get_data(as_text=True)
        assert 'class="gotp' in page and 'action="/super_admin/login/resend"' in page
        assert "Verify &amp; Enter Console" in page

    def test_json_right_code_opens_the_console(self, client):
        self._start(client)
        body = client.post("/super_admin/login", data={"otp_code": self.sent[-1][3]}, headers=JSON).get_json()
        assert body == {"ok": True, "redirect": "/super_admin"}
        with client.session_transaction() as s:
            assert s.get("platform_admin_logged_in") is True

    def test_json_wrong_code(self, client):
        self._start(client)
        body = client.post("/super_admin/login", data={"otp_code": _wrong(self.sent[-1][3])}, headers=JSON).get_json()
        assert body["ok"] is False and body["msg"].startswith("Invalid code: that is not the latest code")
        assert "redirect" not in body

    def test_resend(self, client):
        self._start(client)
        assert client.post("/super_admin/login/resend", headers=JSON).get_json()["msg"].startswith("Too soon:")
        _age_code(client, 61, key="platform_mfa_issued_at")
        body = client.post("/super_admin/login/resend", headers=JSON).get_json()
        assert body["ok"] is True and body["wait"] == 60
        assert self.sent[-1][:3] == ("pa_glass@test.local", self.USERNAME, "Platform Administrator")
        body = client.post("/super_admin/login", data={"otp_code": self.sent[-1][3]}, headers=JSON).get_json()
        assert body == {"ok": True, "redirect": "/super_admin"}

    def test_fifth_wrong_try_goes_back_to_the_password(self, client):
        self._start(client)
        wrong = _wrong(self.sent[-1][3])
        for _ in range(5):
            body = client.post("/super_admin/login", data={"otp_code": wrong}, headers=JSON).get_json()
        assert body["ok"] is False and body["redirect"] == "/super_admin/login"
        page = client.get("/super_admin/login").get_data(as_text=True)
        assert 'name="password"' in page and 'name="otp_code"' not in page


class TestPageSource:
    def test_no_inline_styles_or_handlers(self):
        """CSP: no style="" (hashed per template) or on*= handlers, and the
        script builds the boxes without innerHTML."""
        partial = (ROOT / "templates" / "_glass_otp.html").read_text(encoding="utf-8")
        script = (ROOT / "static" / "glass-otp.js").read_text(encoding="utf-8")
        assert "style=" not in partial
        assert not re.search(r"\son[a-z]+\s*=", partial)
        assert "innerHTML" not in script and "eval(" not in script

    def test_nginx_rate_limits_resend_like_login(self):
        conf = (ROOT / "scripts" / "host-hardening" / "nginx" / "hrzest-site.conf").read_text(encoding="utf-8")
        rx = re.search(r"location ~ (\^/\(\?:\[a-z0-9\]\S*\$) \{\n\s+limit_req zone=hzwaf_login", conf).group(1)
        for path in ("/mfa_resend", "/acme/mfa_resend", "/super_admin/login/resend", "/mfa_verify"):
            assert re.match(rx, path), path
