# -*- coding: utf-8 -*-
"""The centralized password policy (utils/auth.py: validate_new_password /
_is_common_password) and the production defaults behind it.

Every set/change/reset path calls validate_new_password(); these tests pin
its contract -- length floor, common-password corpus (incl. trivial
leetspeak), NIST-style no-composition-rules -- plus the env knobs
(PASSWORD_MIN_LENGTH / PASSWORD_COMMON_LIST) and that the PRODUCTION
defaults are what ships (the test process itself runs with
PASSWORD_MIN_LENGTH=8, set in conftest.py; this module reloads the module
with the production environment for those assertions).
"""

import os
import subprocess
import sys

import pytest

import utils.auth as auth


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
            "hrzest@2026",  # product-name password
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
        ["qwerty", "admin", "letmein", "123456", "hrzest"],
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


class TestProductionDefaults:
    """Reload utils/auth with the knobs absent: what ships must be the
    12-char floor with the corpus on, regardless of what conftest.py set
    for the rest of the suite."""

    @staticmethod
    def _fresh_module(env_overrides):
        code = (
            "import json, os\n"
            "for k, v in json.loads(os.environ['OVR']).items():\n"
            "    if v is None:\n"
            "        os.environ.pop(k, None)\n"
            "    else:\n"
            "        os.environ[k] = v\n"
            "from utils import auth as a\n"
            "print(json.dumps({'min': a.MIN_PASSWORD_LENGTH, 'common': a._COMMON_LIST_ENABLED}))\n"
        )
        env = dict(os.environ)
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
        import json

        return json.loads(out.stdout.strip().splitlines()[-1])

    def test_defaults_are_12_and_corpus_on(self):
        got = self._fresh_module(
            {"PASSWORD_MIN_LENGTH": None, "PASSWORD_COMMON_LIST": None}
        )
        assert got == {"min": 12, "common": True}

    def test_floor_never_below_8_even_if_misconfigured(self):
        got = self._fresh_module({"PASSWORD_MIN_LENGTH": "3"})
        assert got["min"] == 8

    def test_corpus_can_be_switched_off_deliberately(self):
        got = self._fresh_module({"PASSWORD_COMMON_LIST": "false"})
        assert got["common"] is False
