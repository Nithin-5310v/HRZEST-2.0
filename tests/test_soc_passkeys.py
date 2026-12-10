"""Passkeys for the SOC console (utils/soc_passkeys.py): adding one from a fresh
session, signing in with it instead of the emailed code and password, and
every way that sign-in is refused. A software authenticator below makes real
WebAuthn responses (P-256 keys, "none" attestation), checked by py_webauthn."""
import base64
import hashlib
import json
import os
import struct
import time

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from extensions import app as flask_app
from tests import test_soc_console as _console
from tests.test_soc_console import audit_actions, disallow, enter_code, make_user
from utils import soc_auth, soc_passkeys
from utils.soc_db import read_cursor, write_cursor

_fresh_soc_state = _console._fresh_soc_state
soc = _console.soc

ORIGIN = "http://localhost"            # the Flask test client's host; a loopback RP ID is the host itself


def b64e(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


class SoftKey:
    """A platform authenticator in software: one discoverable P-256 credential."""

    def __init__(self, rp_id="localhost"):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cred_id = os.urandom(32)
        self.rp_id = rp_id
        self.count = 0
        self.user_handle = None

    def _cose(self):
        n = self.key.public_key().public_numbers()
        return cbor2.dumps({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})

    def _client(self, kind, challenge, origin):
        return json.dumps({"type": kind, "challenge": challenge, "origin": origin, "crossOrigin": False}).encode()

    def create(self, options, origin=ORIGIN, uv=True):
        self.user_handle = options["user"]["id"]
        flags = 0x01 | (0x04 if uv else 0) | 0x40              # user present, verified, attested data
        auth = (hashlib.sha256(self.rp_id.encode()).digest() + bytes([flags]) + struct.pack(">I", self.count)
                + bytes(16) + struct.pack(">H", len(self.cred_id)) + self.cred_id + self._cose())
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth})
        return {"id": b64e(self.cred_id), "rawId": b64e(self.cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64e(self._client("webauthn.create", options["challenge"], origin)),
                             "attestationObject": b64e(att), "transports": ["internal"]}}

    def get(self, options, origin=ORIGIN, uv=True, count=None, rp_id=None):
        self.count = self.count + 1 if count is None else count
        flags = 0x01 | (0x04 if uv else 0)
        auth = (hashlib.sha256((rp_id or self.rp_id).encode()).digest() + bytes([flags])
                + struct.pack(">I", self.count))
        client = self._client("webauthn.get", options["challenge"], origin)
        sig = self.key.sign(auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": b64e(self.cred_id), "rawId": b64e(self.cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64e(client), "authenticatorData": b64e(auth),
                             "signature": b64e(sig), "userHandle": self.user_handle}}


def add_passkey(c, key, name="Work laptop"):
    r = c.post("/socperson/api/passkeys/options")
    assert r.status_code == 200, r.get_json()
    options = r.get_json()["options"]
    return c.post("/socperson/api/passkeys", json={"credential": key.create(options), "name": name})


def passkey_sign_in(key, client=None, **kw):
    c = client or flask_app.test_client()
    r = c.post("/socperson/login/passkey/options")
    assert r.status_code == 200, r.get_json()
    return c, c.post("/socperson/login/passkey", json={"credential": key.get(r.get_json()["options"], **kw)})


@pytest.fixture
def enrolled(soc):
    """ann (analyst) with one passkey. -> (her signed-in client, the key)."""
    c, _ = soc("ann", "analyst")
    key = SoftKey()
    r = add_passkey(c, key)
    assert r.status_code == 200, r.get_json()
    return c, key


def failures(username):
    return soc_auth.get_user(username)["failed_count"]


class TestAdding:
    def test_options_ask_for_a_discoverable_verified_passkey_for_this_site(self, soc):
        c, email = soc("ann", "analyst")
        o = c.post("/socperson/api/passkeys/options").get_json()["options"]
        assert o["rp"]["id"] == "localhost" and o["user"]["name"] == email
        assert o["authenticatorSelection"]["residentKey"] == "required"
        assert o["authenticatorSelection"]["userVerification"] == "required"
        assert email not in base64.urlsafe_b64decode(o["user"]["id"] + "==").decode("latin-1")   # opaque handle

    def test_a_passkey_is_added_listed_and_audited(self, enrolled, db_engine):
        c, _ = enrolled
        keys = c.get("/socperson/api/passkeys").get_json()["passkeys"]
        assert [k["name"] for k in keys] == ["Work laptop"] and keys[0]["last_used_at"] is None
        assert ("ann", "passkey_added", f"passkey:{keys[0]['id']}") in audit_actions(db_engine)

    def test_the_same_passkey_twice_is_refused_and_excluded(self, enrolled):
        c, key = enrolled
        o = c.post("/socperson/api/passkeys/options").get_json()["options"]
        assert [x["id"] for x in o["excludeCredentials"]] == [b64e(key.cred_id)]
        r = c.post("/socperson/api/passkeys", json={"credential": key.create(o), "name": "again"})
        assert r.status_code == 400 and r.get_json()["msg"] == "This passkey is already registered."

    def test_only_soon_after_signing_in(self, soc):
        c, _ = soc("ann", "analyst")
        with c.session_transaction() as s:
            s["soc_at"] = time.time() - soc_passkeys.FRESH_SIGN_IN_SECONDS - 5
            s["soc_last"] = time.time()
        r = c.post("/socperson/api/passkeys/options")
        assert r.status_code == 400 and "within 10 minutes of signing in" in r.get_json()["msg"]

    def test_a_challenge_is_used_once(self, soc):
        c, _ = soc("ann", "analyst")
        key = SoftKey()
        o = c.post("/socperson/api/passkeys/options").get_json()["options"]
        cred = key.create(o)
        assert c.post("/socperson/api/passkeys", json={"credential": cred, "name": "a"}).status_code == 200
        r = c.post("/socperson/api/passkeys", json={"credential": cred, "name": "b"})
        assert r.status_code == 400 and r.get_json()["msg"] == "That request expired. Try again."

    def test_an_older_session_cookie_does_not_lose_the_challenge(self, soc):
        """Every console request puts back the session cookie as it was when that
        request began (with a new activity time), so one in flight when the options
        came back, e.g. the console's first render right after sign-in, used to
        drop the challenge: "That request expired"."""
        c, _ = soc("ann", "analyst")
        cookie = flask_app.config["SESSION_COOKIE_NAME"]
        before = c.get_cookie(cookie).value
        o = c.post("/socperson/api/passkeys/options").get_json()["options"]
        c.set_cookie(cookie, before)
        r = c.post("/socperson/api/passkeys", json={"credential": SoftKey().create(o), "name": "Laptop"})
        assert r.status_code == 200, r.get_json()

    def test_the_challenge_is_for_the_session_that_asked(self, soc):
        """Another session of the same account (another browser) cannot use it."""
        c, _ = soc("ann", "analyst")
        o = c.post("/socperson/api/passkeys/options").get_json()["options"]
        with c.session_transaction() as s:
            s["_sid"] = os.urandom(16).hex()
        r = c.post("/socperson/api/passkeys", json={"credential": SoftKey().create(o), "name": "x"})
        assert r.status_code == 400 and r.get_json()["msg"] == "That request expired. Try again."

    @pytest.mark.parametrize("how", ["no user verification", "another site"])
    def test_a_response_that_does_not_verify_is_refused(self, soc, db_engine, how):
        c, _ = soc("ann", "analyst")
        o = c.post("/socperson/api/passkeys/options").get_json()["options"]
        cred = SoftKey().create(o, uv=False) if how == "no user verification" else \
            SoftKey().create(o, origin="https://evil.example")
        r = c.post("/socperson/api/passkeys", json={"credential": cred, "name": "x"})
        assert r.status_code == 400 and r.get_json()["msg"] == "The passkey could not be verified. Try again."
        assert c.get("/socperson/api/passkeys").get_json()["passkeys"] == []
        assert "passkey_add_failed" in [a for _, a, _ in audit_actions(db_engine)]

    def test_at_most_so_many_per_person(self, soc, monkeypatch):
        monkeypatch.setattr(soc_passkeys, "MAX_PER_USER", 1)
        c, _ = soc("ann", "analyst")
        assert add_passkey(c, SoftKey()).status_code == 200
        r = c.post("/socperson/api/passkeys/options")
        assert r.status_code == 400 and "At most 1 passkeys" in r.get_json()["msg"]

    def test_the_name_is_tidied(self, soc):
        c, _ = soc("ann", "analyst")
        add_passkey(c, SoftKey(), name="  Phone \n\t key " + "x" * 80)
        add_passkey(c, SoftKey(), name=None)
        names = [k["name"] for k in c.get("/socperson/api/passkeys").get_json()["passkeys"]]
        assert names[0].startswith("Phone key xxx") and len(names[0]) == soc_passkeys.NAME_MAX
        assert names[1] == "Passkey"

    def test_a_signed_out_browser_cannot_add_one(self):
        c = flask_app.test_client()
        assert c.post("/socperson/api/passkeys/options").status_code == 401


class TestSigningIn:
    def test_a_passkey_signs_in_without_the_code_or_password(self, enrolled, db_engine):
        _, key = enrolled
        c, r = passkey_sign_in(key)
        assert r.status_code == 200 and r.get_json()["redirect"] == "/socperson"
        assert c.get("/socperson/api/pulse").status_code == 200
        me = c.get("/socperson/api/passkeys").get_json()["passkeys"][0]
        assert me["last_used_at"] and me["last_used_ip"]
        assert ("ann", "login", None) in audit_actions(db_engine)

    def test_without_a_challenge_from_this_browser(self, enrolled):
        _, key = enrolled
        c = flask_app.test_client()
        cred = key.get({"challenge": b64e(os.urandom(32))})
        r = c.post("/socperson/login/passkey", json={"credential": cred})
        assert r.status_code == 401 and c.get("/socperson/api/pulse").status_code == 401

    def test_a_response_is_used_once(self, enrolled):
        _, key = enrolled
        c = flask_app.test_client()
        o = c.post("/socperson/login/passkey/options").get_json()["options"]
        cred = key.get(o)
        assert c.post("/socperson/login/passkey", json={"credential": cred}).status_code == 200
        other = flask_app.test_client()
        other.post("/socperson/login/passkey/options")
        assert other.post("/socperson/login/passkey", json={"credential": cred}).status_code == 401

    def test_a_cloned_authenticator_is_caught_by_its_counter(self, enrolled):
        _, key = enrolled
        assert passkey_sign_in(key)[1].status_code == 200                 # counter 1
        assert passkey_sign_in(key, count=1)[1].status_code == 401        # not above the last one
        assert failures("ann") == 1

    @pytest.mark.parametrize("kw", [{"uv": False}, {"origin": "https://evil.example"},
                                    {"rp_id": "evil.example"}])
    def test_a_response_that_does_not_verify_counts_as_a_failure(self, enrolled, kw):
        _, key = enrolled
        c, r = passkey_sign_in(key, **kw)
        assert r.status_code == 401 and r.get_json()["msg"] == "That passkey could not sign you in."
        assert failures("ann") == 1 and c.get("/socperson/api/pulse").status_code == 401

    def test_repeated_failures_lock_the_account(self, enrolled):
        _, key = enrolled
        for _ in range(soc_auth.MAX_FAILURES - 1):
            assert passkey_sign_in(key, uv=False)[1].status_code == 401
        assert passkey_sign_in(key, uv=False)[1].status_code == 429
        assert passkey_sign_in(key)[1].status_code == 429                 # even a good one, while locked

    def test_an_unknown_passkey(self, enrolled):
        c, r = passkey_sign_in(SoftKey())
        assert r.status_code == 401 and r.get_json()["msg"] == "That passkey could not sign you in."
        assert failures("ann") == 0

    def test_random_base64url_is_not_taken_for_an_attack(self, enrolled):
        """An assertion is random base64url, which now and then reads as "0x"
        + hex or "or ... --". The app's WAF must not 403 it (and count the
        analyst's address towards a ban); the passkey check answers instead."""
        c = flask_app.test_client()
        c.post("/socperson/login/passkey/options")
        odd = "0x1234abcd-or-AAAA--"
        cred = {"id": odd, "rawId": odd, "type": "public-key",
                "response": {"clientDataJSON": odd, "authenticatorData": odd, "signature": odd, "userHandle": odd}}
        r = c.post("/socperson/login/passkey", json={"credential": cred})
        assert r.status_code == 401 and r.get_json()["msg"] == "That passkey could not sign you in."

    def test_an_account_no_longer_listed_or_disabled_cannot(self, enrolled):
        _, key = enrolled
        disallow("ann@example.com")
        assert passkey_sign_in(key)[1].status_code == 401
        _console.allow("ann@example.com", "analyst")
        with write_cursor("att_master") as cur:
            cur.execute("UPDATE soc_users SET active=FALSE WHERE username='ann'")
        assert passkey_sign_in(key)[1].status_code == 401

    def test_options_say_nothing_about_who_has_a_passkey(self, enrolled):
        o = flask_app.test_client().post("/socperson/login/passkey/options").get_json()["options"]
        assert o.get("allowCredentials", []) == [] and o["userVerification"] == "required"

    def test_the_sign_in_page_offers_it(self):
        page = flask_app.test_client().get("/socperson/login").get_data(as_text=True)
        assert 'id="pkBtn"' in page and '/socperson/assets/soc-login.js' in page
        assert flask_app.test_client().get("/socperson/assets/soc-login.js").status_code == 200


class TestRemoving:
    def test_the_owner_removes_one_and_it_no_longer_signs_in(self, enrolled, db_engine):
        c, key = enrolled
        pid = c.get("/socperson/api/passkeys").get_json()["passkeys"][0]["id"]
        assert c.post(f"/socperson/api/passkeys/{pid}/remove").status_code == 200
        assert c.get("/socperson/api/passkeys").get_json()["passkeys"] == []
        assert passkey_sign_in(key)[1].status_code == 401
        assert ("ann", "passkey_removed", f"passkey:{pid}") in audit_actions(db_engine)

    def test_not_someone_elses_unless_admin(self, enrolled, soc):
        c, _ = enrolled
        pid = c.get("/socperson/api/passkeys").get_json()["passkeys"][0]["id"]
        bob, _ = soc("bob", "analyst")
        r = bob.post(f"/socperson/api/passkeys/{pid}/remove")
        assert r.status_code == 400 and r.get_json()["msg"] == "No such passkey."
        admin, _ = soc("ada", "admin")
        assert admin.post(f"/socperson/api/passkeys/{pid}/remove").status_code == 200

    def test_an_admin_removes_all_of_a_persons_passkeys(self, enrolled, soc, db_engine):
        c, key = enrolled
        add_passkey(c, SoftKey(), name="Phone")
        admin, _ = soc("ada", "admin")
        users = {u["username"]: u for u in admin.get("/socperson/api/users").get_json()["users"]}
        assert users["ann"]["passkeys"] == 2 and users["ada"]["passkeys"] == 0
        r = admin.post(f"/socperson/api/users/{users['ann']['id']}", json={"action": "remove_passkeys"})
        assert r.status_code == 200
        assert passkey_sign_in(key)[1].status_code == 401
        assert ("ada", "user_passkeys_removed", "ann") in audit_actions(db_engine)

    def test_the_script_is_served_only_to_a_session(self, soc):
        assert flask_app.test_client().get("/socperson/assets/soc-passkeys.js").status_code == 404
        c, _ = soc("val", "viewer")
        assert c.get("/socperson/assets/soc-passkeys.js").status_code == 200


class TestSignInPage:
    def test_the_passkey_button_is_on_the_email_step_only(self, client):
        """Not beside the code or the password field. (The app's own page-wide
        scripts -- the CSRF fetch wrapper, error reporting -- are on every page.)"""
        email = make_user("cora", "analyst")
        c = flask_app.test_client()
        assert "soc-login.js" in c.get("/socperson/login").get_data(as_text=True)    # the email step
        c.post("/socperson/login", data={"action": "email", "email": email})
        assert "soc-login.js" not in c.get("/socperson/login").get_data(as_text=True)  # the code step
        assert enter_code(c, email).status_code == 303
        page = c.get("/socperson/login").get_data(as_text=True)
        assert "Set your password" in page and "soc-login.js" not in page            # the password step


def _upgrade_statements():
    """The migration's passkey data statement only. Not the whole
    ensure_soc_tables(), which also recreates the audit-log trigger other tests are
    writing through, and not its DDL: CI also runs this file as the runtime role,
    which may not ALTER the table (that is the point of the role)."""
    from migrations.soc_tables import STATEMENTS
    stmts = [s for s in STATEMENTS if s.lstrip().startswith("UPDATE soc_passkeys")]
    assert len(stmts) == 1
    with write_cursor("att_master") as cur:
        cur.execute(stmts[0])


class TestUpgrade:
    def test_a_passkey_left_from_the_old_second_step_is_retired(self, enrolled):
        """Before f1e4d600 a passkey was the step after the emailed code; those rows
        have no name. Start-up retires them, so none becomes a whole sign-in."""
        c, key = enrolled
        with write_cursor("att_master") as cur:
            cur.execute("UPDATE soc_passkeys SET name=NULL")
        _upgrade_statements()
        with read_cursor("att_master") as cur:
            cur.execute("SELECT removed_by FROM soc_passkeys")
            assert [r for (r,) in cur.fetchall()] == ["system:old-passkey-step"]
        assert passkey_sign_in(key)[1].status_code == 401
        add_passkey(c, SoftKey(), name="New phone")
        _upgrade_statements()                                   # every start-up: a named one stays
        assert [k["name"] for k in c.get("/socperson/api/passkeys").get_json()["passkeys"]] == ["New phone"]
