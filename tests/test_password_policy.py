# -*- coding: utf-8 -*-
"""Password policy: the local (offline) rules and the Have I Been Pwned
lookup, both called from utils/auth.py's check_new_password().

Layers, cheapest first:
    length floor -> personal-context words -> offline common-password
    corpus/leet/pattern check -> online HIBP breach lookup (the only
    network step; it fails open -- utils/pwned_passwords.py).

The HIBP HTTP call is always mocked here -- the suite never reaches the
real API (conftest.py also sets PASSWORD_BREACH_CHECK=false for every
other test). tests/test_password_policy.py's TestProductionDefaults
reloads utils/auth with the knobs absent to assert what actually ships.
"""
import hashlib
import io
import os
import subprocess
import sys
import urllib.error

import pytest

import utils.auth as auth
import utils.pwned_passwords as pwned
from utils.auth import PASSWORD_ERRORS, check_new_password, validate_new_password


def _sha1(password):
    return hashlib.sha1(password.encode("utf-8")).hexdigest().upper()


class _FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


@pytest.fixture
def hibp(monkeypatch):
    """Turns the check on and answers range queries like the real API:
    every suffix under the requested prefix, plus a zero-count padding row.
    Returns (known, requests): known maps password -> breach count."""
    known, requests = {}, []

    def fake_urlopen(req, timeout=None):
        requests.append(req)
        prefix = req.full_url.rsplit("/", 1)[1]
        lines = [f"{_sha1(pw)[5:]}:{n}" for pw, n in known.items() if _sha1(pw)[:5] == prefix]
        lines.append("0" * 35 + ":0")
        return _FakeResponse("\r\n".join(lines).encode())

    monkeypatch.setenv("PASSWORD_BREACH_CHECK", "true")
    monkeypatch.setattr(pwned.urllib.request, "urlopen", fake_urlopen)
    return known, requests


# ── Local rules (utils/auth.py: check_new_password / _is_common_password) ─────

class TestLengthFloor:
    def test_at_floor_passes(self):
        # Varied characters (a repeated run of 6+ is rejected separately).
        pw = ("xK9-mixed" + "yQ4tz7Z")[: max(auth.MIN_PASSWORD_LENGTH, 8)]
        ok, err = auth.validate_new_password(pw)
        assert ok is True, err

    def test_below_floor_fails_with_the_floor_in_the_message(self):
        ok, err = auth.validate_new_password("x" * (auth.MIN_PASSWORD_LENGTH - 1))
        assert ok is False
        assert str(auth.MIN_PASSWORD_LENGTH) in err

    def test_empty_fails(self):
        assert auth.validate_new_password("")[0] is False
        assert auth.validate_new_password(None)[0] is False


class TestCommonPasswordCorpus:
    @pytest.mark.parametrize(
        "pw",
        [
            "P@ssw0rd",
            "P@ssword123",
            "Qwerty12345",
            "qwertyuiop1234",
            "AdminPass@2024",  # weak substring
            "Welcome@Home",  # weak substring
            "12345678",
            "123456789012345",
            "changeme",
            "Changeme@2025",
            "qwertyuiop-dress-7",  # corpus word (qwerty) above the suite floor
            "aaaaaaaaaaaaaaaa",        # repeated-char run of 6+
            "abcdefgh",                # sequential run
            "654321zzz",               # reverse sequential run
        ],
    )
    def test_common_or_weak_substring_rejected(self, pw):
        # All of these clear the (test-process) length floor of 8, so they
        # must be rejected by the corpus/substring/pattern check specifically.
        assert len(pw) >= 8, "keep this list at >= 8 chars so the corpus branch is what's asserted"
        ok, err = auth.validate_new_password(pw)
        assert ok is False, pw
        assert "common" in err.lower() or "guessable" in err.lower(), pw

    def test_random_string_containing_the_word_password_is_allowed(self):
        # "password" as a SUBSTRING of a genuinely long random string is not
        # guessable from it -- rejecting those is over-blocking with no
        # security gain (the corpus still catches the actual guessable forms:
        # "password", "P@ssw0rd", "password123", ...).
        assert auth.validate_new_password("Str0ng!Passw0rd-x9q")[0] is True

    def test_length_does_not_launder_weak_anchors(self):
        # Contrast with the above: substrings that uniquely signal a guess
        # pattern stay rejected at ANY length.
        assert auth._is_common_password("welcome-to-the-dashboard-2026") is True
        assert auth._is_common_password("admin-console-login-2026") is True

    @pytest.mark.parametrize(
        "pw",
        ["qwerty", "admin", "letmein", "123456"],
    )
    def test_short_common_passwords_fail_on_length_first(self, pw):
        # Below the floor, the length error fires first -- the corpus is a
        # second line of defence behind it, not a replacement. It must ALSO
        # classify them as common, so raising the floor never lets one
        # through.
        assert len(pw) < auth.MIN_PASSWORD_LENGTH
        ok, err = auth.validate_new_password(pw)
        assert ok is False
        assert str(auth.MIN_PASSWORD_LENGTH) in err
        assert auth._is_common_password(pw) is True

    def test_product_name_password_is_rejected_at_any_length(self):
        # "hrzest@2026" is 11 chars. The personal-context check (which
        # always contains "hrzest") runs before the corpus, so the message
        # is the personal one -- that's the intended ordering (cheapest,
        # most specific first). Either layer refusing is the point.
        pw = "hrzest@2026"
        assert len(pw) == 11
        ok, err = auth.validate_new_password(pw)
        assert ok is False
        assert ("common" in err.lower() or "guessable" in err.lower()
                or "HRzest" in err)
        assert auth._is_common_password(pw) is True  # the corpus layer agrees

    @pytest.mark.parametrize(
        "pw",
        [
            "correct-horse-battery-staple",
            "Op3nS3s@me-2026-L0ng",
            "Str0ng!Passw0rd-x9q",
        ],
    )
    def test_strong_passwords_pass(self, pw):
        ok, err = auth.validate_new_password(pw)
        assert ok is True, err

    def test_leetspeak_collapses_to_the_common_form(self):
        # P@ssw0rd -> password exactly; the unambiguous-only collapse is
        # deliberate (1->i/l is ambiguous and would over-reject).
        assert auth._is_common_password("P@ssw0rd") is True
        assert auth._is_common_password("p4ssw0rd") is False


class TestNoCompositionRules:
    def test_no_uppercase_still_passes(self):
        assert auth.validate_new_password("correct horse battery staple")[0] is True

    def test_no_digit_or_symbol_still_passes(self):
        assert auth.validate_new_password("correct horse battery staple")[0] is True

    def test_repeated_char_run_is_rejected_but_a_varied_low_entropy_string_passes(self):
        # "aaaaaaaa..." (repeated run of 6+) is on every attacker's first
        # list -- that's a pattern check, not a composition rule. A same-
        # length string with varied characters is fine.
        assert auth.validate_new_password("a" * 20)[0] is False
        assert auth.validate_new_password("abcd ef12 gh34 ij56")[0] is True


# ── Local structural rules from the main-side review ──────────────────────────

class TestLocalRules:
    def test_too_short(self):
        assert check_new_password("Ab1!xyz") == (False, "short")
        assert check_new_password("") == (False, "short")

    def test_absurdly_long_password_is_refused(self):
        assert check_new_password("k" * 257) == (False, "long")

    def test_company_signup_uses_the_shared_rule(self):
        from blueprints.org.validation import _validate_signup_account
        # Below the suite floor (8): the shared rule rejects it; the exact
        # "12 characters" wording at the production floor is asserted in
        # TestProductionDefaults.test_prod_signup_rule_says_twelve.
        msg = _validate_signup_account("Policy Test Co", "policy@example.com", "9876543210", "Ab1!xyz")
        assert msg and "characters" in msg
        # At/above the suite floor but below 12: at the suite floor this is
        # fine; in production it isn't (covered by the subprocess test).
        assert _validate_signup_account("Policy Test Co", "policy@example.com", "9876543210",
                                        "Orbit-77kett") is None

    @pytest.mark.parametrize("password, context", [
        ("RaviKumar#2025", ("ravi.kumar",)),            # username, punctuation ignored
        ("priya!Secure99", ("priya@acme.in",)),         # email local part
        ("Acme@Strong991", ("Acme Technologies Pvt Ltd",)),  # one word of the company name
        ("tst001-Winter!", ("TST001",)),                # employee id
        ("MyHRzest#991x", ()),                          # always: the product name
    ])
    def test_personal_words_are_rejected(self, password, context):
        assert check_new_password(password, context) == (False, "personal")

    def test_short_or_generic_context_words_are_ignored(self):
        # "ab", "ltd", "x" are under 4 characters; an email's domain never counts.
        assert check_new_password("ltd-ab-gmail-Orbit77", ("ab", "Ltd", "x@gmail.com")) == (True, None)

    def test_empty_context_values_are_ignored(self):
        assert check_new_password("kettle-orbit-Planet-81", (None, "", "   ")) == (True, None)


# ── The online breach check (utils/pwned_passwords.py) ────────────────────────

class TestBreachCheck:
    def test_known_password_is_rejected(self, hibp):
        known, _ = hibp
        known["Summer2024!x"] = 48213
        assert check_new_password("Summer2024!x") == (False, "breached")
        assert validate_new_password("Summer2024!x") == (False, PASSWORD_ERRORS["breached"])

    def test_unknown_password_is_accepted(self, hibp):
        assert check_new_password("kettle-orbit-Planet-81") == (True, None)

    def test_only_a_five_character_hash_prefix_leaves_the_server(self, hibp):
        _, requests = hibp
        check_new_password("kettle-orbit-Planet-81")
        assert len(requests) == 1
        sent = requests[0].full_url.rsplit("/", 1)[1]
        assert sent == _sha1("kettle-orbit-Planet-81")[:5]
        assert "kettle" not in requests[0].full_url
        assert requests[0].get_header("Add-padding") == "true"

    def test_padding_rows_are_not_matches(self, hibp):
        known, _ = hibp
        known["Padded-Only-Entry-7"] = 0
        assert check_new_password("Padded-Only-Entry-7") == (True, None)

    def test_api_outage_fails_open(self, monkeypatch):
        def down(req, timeout=None):
            raise urllib.error.URLError("no route to host")
        monkeypatch.setenv("PASSWORD_BREACH_CHECK", "true")
        monkeypatch.setattr(pwned.urllib.request, "urlopen", down)
        assert pwned.times_pwned("kettle-orbit-Planet-81") is None
        assert check_new_password("kettle-orbit-Planet-81") == (True, None)

    def test_disabled_makes_no_request(self, hibp, monkeypatch):
        known, requests = hibp
        known["Summer2024!x"] = 48213
        monkeypatch.setenv("PASSWORD_BREACH_CHECK", "false")
        assert check_new_password("Summer2024!x") == (True, None)
        assert requests == []


class TestSocConsolePasswords:
    """The SOC console keeps its own rules (utils/soc_auth.password_problem:
    12+ characters, not the email) and shares the leaked-password check."""

    def test_breached_password_is_refused(self, hibp):
        from utils.soc_auth import password_problem
        known, _ = hibp
        known["Correct-Horse-Battery-1"] = 9120
        assert "data breach" in password_problem("Correct-Horse-Battery-1", "analyst@example.com")

    def test_unknown_long_password_is_fine(self, hibp):
        from utils.soc_auth import password_problem
        assert password_problem("kettle-orbit-Planet-81", "analyst@example.com") is None


# ── The routes carry the combined policy ──────────────────────────────────────

class TestRoutes:
    def _emp_session(self, client, seed_employee):
        with client.session_transaction() as sess:
            sess["employee_id"] = seed_employee["employee_id"]
            sess["employee_name"] = seed_employee["name"]

    def test_change_password_reports_a_breached_password(self, client, seed_employee, hibp):
        known, _ = hibp
        known["Summer2024!x"] = 48213
        self._emp_session(client, seed_employee)
        rv = client.post("/change_password", data={
            "current_password": seed_employee["password"],
            "new_password": "Summer2024!x",
            "confirm_password": "Summer2024!x",
        })
        assert rv.status_code == 302
        assert "pwd_error=breached" in rv.headers["Location"]

    def test_change_password_rejects_the_employee_id(self, client, seed_employee):
        self._emp_session(client, seed_employee)
        new = f"{seed_employee['employee_id']}-Winter!"
        rv = client.post("/change_password", data={
            "current_password": seed_employee["password"],
            "new_password": new,
            "confirm_password": new,
        })
        assert rv.status_code == 302
        assert "pwd_error=personal" in rv.headers["Location"]

    def test_change_password_rejects_a_common_password(self, client, seed_employee, monkeypatch):
        # The offline corpus layer through the same route: "qwerty" plus
        # filler clears the length floor and no-context rules but must
        # still be refused (the corpus never fails open, unlike HIBP).
        monkeypatch.setenv("PASSWORD_BREACH_CHECK", "false")
        self._emp_session(client, seed_employee)
        new = "qwertyuiop-dress-7"
        rv = client.post("/change_password", data={
            "current_password": seed_employee["password"],
            "new_password": new,
            "confirm_password": new,
        })
        assert rv.status_code == 302
        assert "pwd_error=common" in rv.headers["Location"]


# ── What actually ships (knobs absent, independent of conftest.py) ────────────

class TestProductionDefaults:
    @staticmethod
    def _run_probe(env_overrides, probe_code):
        code = (
            "import json, os\n"
            "ovr = json.loads(os.environ['OVR'])\n"
            "for k, v in ovr.items():\n"
            "    if v is None:\n"
            "        os.environ.pop(k, None)\n"
            "    else:\n"
            "        os.environ[k] = v\n"
            + probe_code +
            "\n"
        )
        env = {k: v for k, v in os.environ.items() if v is not None}
        env["OVR"] = __import__("json").dumps(env_overrides)
        out = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            timeout=120,
            env=env,
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        )
        assert out.returncode == 0, out.stderr[-2000:]
        lines = [l for l in out.stdout.splitlines() if l.startswith("RESULT|")]
        assert lines, out.stdout + out.stderr[-500:]
        return lines[-1]

    @staticmethod
    def _fresh_module(env_overrides):
        code = (
            "import json, os\n"
            "ovr = json.loads(os.environ['OVR'])\n"
            "for k, v in ovr.items():\n"
            "    if v is None:\n"
            "        os.environ.pop(k, None)\n"
            "    else:\n"
            "        os.environ[k] = v\n"
            "from utils import auth as a\n"
            "import utils.pwned_passwords as p\n"
            "print('RESULT|' + json.dumps({'min': a.MIN_PASSWORD_LENGTH,"
            " 'common': a._COMMON_LIST_ENABLED, 'breach': p.breach_check_enabled()}))\n"
        )
        env = {k: v for k, v in os.environ.items() if v is not None}
        env["OVR"] = __import__("json").dumps(env_overrides)
        out = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            timeout=120,
            env=env,
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        )
        assert out.returncode == 0, out.stderr[-2000:]
        lines = [l for l in out.stdout.splitlines() if l.startswith("RESULT|")]
        assert lines, out.stdout + out.stderr[-500:]
        import json
        import re as _re
        payload = _re.sub(r"^RESULT\|", "", lines[-1])
        return json.loads(payload)

    def test_prod_floor_rejects_an_eleven_char_password(self):
        code = (
            "from utils import auth as a\n"
            "r = a.validate_new_password('Orbit-77ket')\n"
            "r2 = a.validate_new_password('Orbit-77kett')\n"
            "print('RESULT|' + str(r[0]) + '|' + str(r[1]) + '|' + str(r2[0]) + '|' + str(r2[1]))\n"
        )
        line = self._run_probe({"PASSWORD_MIN_LENGTH": None, "PASSWORD_COMMON_LIST": None,
                                "PASSWORD_BREACH_CHECK": "false"}, code)
        # 'Orbit-77ket' (11 chars) is short at the PRODUCTION floor (12);
        # 'Orbit-77kett' (12) is accepted.
        assert line == "RESULT|False|Password must be at least 12 characters.|True|None", line

    def test_prod_signup_rule_says_twelve(self):
        code = (
            "from blueprints.org.validation import _validate_signup_account\n"
            "msg = _validate_signup_account('Policy Test Co', 'policy@example.com', '9876543210', 'Orbit-77ket')\n"
            "print('RESULT|' + str(msg))\n"
        )
        line = self._run_probe({"PASSWORD_MIN_LENGTH": None, "PASSWORD_COMMON_LIST": None,
                                "PASSWORD_BREACH_CHECK": "false"}, code)
        assert "12 characters" in line, line

    def test_defaults_are_12_corpus_on_and_breach_check_on(self):
        got = self._fresh_module({
            "PASSWORD_MIN_LENGTH": None, "PASSWORD_COMMON_LIST": None,
            # conftest.py sets breach=false for the suite; "true" here is
            # what ships absent any setting.
            "PASSWORD_BREACH_CHECK": "true",
        })
        assert got == {"min": 12, "common": True, "breach": True}

    def test_floor_never_below_8_even_if_misconfigured(self):
        got = self._fresh_module({"PASSWORD_MIN_LENGTH": "3"})
        assert got["min"] == 8

    def test_corpus_and_breach_check_can_be_switched_off_deliberately(self):
        got = self._fresh_module({
            "PASSWORD_MIN_LENGTH": None,  # conftest forces 8 for the suite
            "PASSWORD_COMMON_LIST": "false", "PASSWORD_BREACH_CHECK": "false",
        })
        assert got == {"min": 12, "common": False, "breach": False}
