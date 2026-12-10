"""Passkeys for the SOC console: sign in with the device instead of the emailed
code and password.

A passkey is a WebAuthn credential bound to this site. The browser only offers
it on the console's own address, so a look-alike page cannot collect it, and
every use needs the device's screen lock or biometrics (user verification is
required, here and in the browser request). That makes one passkey sign-in at
least as strong as the code and password together, and it cannot be phished.

* Adding one: from the console (Passkeys, under the account name), within
  FRESH_SIGN_IN_SECONDS of signing in, so a session left open cannot quietly
  enrol someone else's device. At most MAX_PER_USER per person.
* Signing in with one still needs everything any sign-in needs: an active
  account whose address is in SOC_LOGIN_EMAILS with that role, not locked, from
  an allowed network. A passkey that fails verification counts toward the same
  lockout as a wrong code or password.
* Removing: the person removes their own; an admin can remove anyone's (a lost
  or stolen device). Adding, using and removing are in the SOC audit log.

Challenges last CHALLENGE_SECONDS and are used once. The sign-in one lives in
the session. The one for adding a passkey lives in soc_passkey_challenges, for
the account and this session id: every console request rewrites the session
cookie as it finishes (the activity time), so one that was in flight when the
challenge was issued would put the older cookie back and lose it. The relying
party is the console's host (utils.webauthn_utils: the pinned ALLOWED_ORIGINS
host, or the loopback name in development), and only this request's own origin
is accepted.
"""
import base64
import hashlib
import hmac
import json
import time

from flask import current_app, session

from utils import soc_auth
from utils.soc_db import read_cursor, write_cursor

MAX_PER_USER = 10
FRESH_SIGN_IN_SECONDS = 10 * 60
CHALLENGE_SECONDS = 5 * 60
NAME_MAX = 60
RP_NAME = "HRZEST Security Operations"
_AUTH_KEY = "soc_pk_auth"


def available():
    from utils.webauthn_utils import _webauthn_available
    return _webauthn_available


def _b64e(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _user_handle(uid):
    """The WebAuthn user id: opaque (no email or number in it), stable per account."""
    key = current_app.secret_key
    key = key.encode() if isinstance(key, str) else (key or b"")
    return hmac.new(key, f"soc-passkey-user:{uid}".encode(), hashlib.sha256).digest()


def _relying_party():
    """-> (rp_id, origins, problem)."""
    from utils.webauthn_utils import _wa_check_rp_id, _wa_origins, _wa_rp_id
    rp_id = _wa_rp_id()
    return rp_id, _wa_origins(), _wa_check_rp_id(rp_id)


def _algs():
    from webauthn.helpers.cose import COSEAlgorithmIdentifier as A
    return [A.ECDSA_SHA_256, A.EDDSA, A.RSASSA_PKCS1_v1_5_SHA_256]


def _fresh_sign_in_challenge():
    st = session.pop(_AUTH_KEY, None)
    if not isinstance(st, dict) or time.time() - st.get("at", 0) > CHALLENGE_SECONDS:
        return None
    return _b64d(st["c"])


def _issue_add_challenge(uid, challenge):
    """One outstanding challenge per account; asking again replaces it."""
    with write_cursor("att_master") as cur:
        cur.execute("INSERT INTO soc_passkey_challenges (user_id, challenge, sid, issued_at) VALUES (%s,%s,%s,%s) "
                    "ON CONFLICT (user_id) DO UPDATE SET challenge=EXCLUDED.challenge, sid=EXCLUDED.sid, "
                    "issued_at=EXCLUDED.issued_at",
                    (uid, _b64e(challenge), session.get("_sid"), time.time()))


def _take_add_challenge(uid):
    """The account's challenge, gone once read; None unless this session asked
    for it within CHALLENGE_SECONDS."""
    with write_cursor("att_master") as cur:
        cur.execute("DELETE FROM soc_passkey_challenges WHERE user_id=%s RETURNING challenge, sid, issued_at", (uid,))
        row = cur.fetchone()
    if not row or not row[1] or row[1] != session.get("_sid") or time.time() - row[2] > CHALLENGE_SECONDS:
        return None
    return _b64d(row[0])


# ── the person's own passkeys ────────────────────────────────────────
def mine(uid):
    with read_cursor("att_master") as cur:
        cur.execute("SELECT id, name, created_at, last_used_at, last_used_ip, backed_up FROM soc_passkeys "
                    "WHERE user_id=%s AND removed_at IS NULL ORDER BY id", (uid,))
        return [{"id": i, "name": n, "created_at": _iso(c), "last_used_at": _iso(u), "last_used_ip": ip,
                 "synced": bool(b)} for i, n, c, u, ip, b in cur.fetchall()]


def counts():
    """{user id: live passkeys}, for Users & audit."""
    with read_cursor("att_master") as cur:
        cur.execute("SELECT user_id, COUNT(*) FROM soc_passkeys WHERE removed_at IS NULL GROUP BY user_id")
        return dict(cur.fetchall())


def fresh_seconds_left():
    return max(0, int(FRESH_SIGN_IN_SECONDS - (time.time() - session.get("soc_at", 0))))


def _iso(v):
    return v.isoformat(sep=" ", timespec="seconds") if v else None


def registration_options(user):
    """-> (ok, message, options for navigator.credentials.create)."""
    if not available():
        return False, "Passkeys are not available on this server.", None
    if not fresh_seconds_left():
        return False, ("For safety, a passkey can be added only within 10 minutes of signing in. "
                       "Sign out, sign in again, then add it."), None
    rp_id, _, problem = _relying_party()
    if problem:
        return False, problem, None
    import webauthn
    from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
                                          ResidentKeyRequirement, UserVerificationRequirement)
    with read_cursor("att_master") as cur:
        cur.execute("SELECT credential_id FROM soc_passkeys WHERE user_id=%s AND removed_at IS NULL", (user["id"],))
        existing = [c for (c,) in cur.fetchall()]
    if len(existing) >= MAX_PER_USER:
        return False, f"At most {MAX_PER_USER} passkeys per person. Remove one first.", None
    who = user.get("email") or user["username"]
    opts = webauthn.generate_registration_options(
        rp_id=rp_id, rp_name=RP_NAME, user_name=who, user_display_name=who, user_id=_user_handle(user["id"]),
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED, user_verification=UserVerificationRequirement.REQUIRED),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=_b64d(c)) for c in existing],
        supported_pub_key_algs=_algs())
    _issue_add_challenge(user["id"], opts.challenge)
    return True, "ok", json.loads(webauthn.options_to_json(opts))


def _clean_name(name):
    name = " ".join(name.split())[:NAME_MAX] if isinstance(name, str) else ""
    return name or "Passkey"


def register(user, credential, name, ip):
    """Verify the browser's new credential and keep it. -> (ok, message)."""
    challenge = _take_add_challenge(user["id"])
    if challenge is None:
        return False, "That request expired. Try again."
    if not isinstance(credential, (dict, str)):
        return False, "The passkey could not be verified. Try again."
    rp_id, origins, problem = _relying_party()
    if problem:
        return False, problem
    import webauthn
    try:
        v = webauthn.verify_registration_response(
            credential=credential, expected_challenge=challenge, expected_rp_id=rp_id, expected_origin=origins,
            require_user_verification=True, supported_pub_key_algs=_algs())
    except Exception as exc:
        soc_auth.audit(user["username"], "passkey_add_failed", detail=str(exc)[:200], ip=ip)
        return False, "The passkey could not be verified. Try again."
    name = _clean_name(name)
    with write_cursor("att_master") as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"soc-passkeys:{user['id']}",))
        cur.execute("SELECT COUNT(*) FROM soc_passkeys WHERE user_id=%s AND removed_at IS NULL", (user["id"],))
        if cur.fetchone()[0] >= MAX_PER_USER:
            return False, f"At most {MAX_PER_USER} passkeys per person. Remove one first."
        cur.execute(
            "INSERT INTO soc_passkeys (user_id, credential_id, public_key, sign_count, user_handle, name, backed_up) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (credential_id) DO NOTHING RETURNING id",
            (user["id"], _b64e(v.credential_id), base64.b64encode(v.credential_public_key).decode(), v.sign_count,
             _b64e(_user_handle(user["id"])), name, bool(getattr(v, "credential_backed_up", False))))
        row = cur.fetchone()
    if not row:
        return False, "This passkey is already registered."
    soc_auth.audit(user["username"], "passkey_added", target=f"passkey:{row[0]}", detail=name, ip=ip)
    soc_auth.event("soc.passkey_added", "SOC passkey added", level="INFO", identifier=user["username"])
    return True, f"Passkey “{name}” added. Next time, choose “Sign in with a passkey”."


def remove(passkey_id, actor, ip):
    """Remove one of `actor`'s own passkeys, or anyone's when actor is an admin."""
    with write_cursor("att_master") as cur:
        cur.execute("SELECT p.user_id, u.username, p.name FROM soc_passkeys p JOIN soc_users u ON u.id = p.user_id "
                    "WHERE p.id=%s AND p.removed_at IS NULL FOR UPDATE OF p", (passkey_id,))
        row = cur.fetchone()
        if not row or (row[0] != actor["id"] and actor["role"] != "admin"):
            return False, "No such passkey."
        cur.execute("UPDATE soc_passkeys SET removed_at=NOW(), removed_by=%s WHERE id=%s",
                    (actor["username"], passkey_id))
    soc_auth.audit(actor["username"], "passkey_removed", target=f"passkey:{passkey_id}",
                   detail=f"{row[2]} of {row[1]}", ip=ip)
    return True, "Passkey removed. It can no longer sign in."


def remove_all(user, actor, ip):
    """An admin's switch for a lost or stolen device. -> how many were removed."""
    with write_cursor("att_master") as cur:
        cur.execute("UPDATE soc_passkeys SET removed_at=NOW(), removed_by=%s WHERE user_id=%s AND removed_at IS NULL",
                    (actor["username"], user["id"]))
        n = cur.rowcount
    soc_auth.audit(actor["username"], "user_passkeys_removed", target=user["username"], detail=f"{n} removed", ip=ip)
    return n


# ── signing in ───────────────────────────────────────────────────────
def login_options():
    """-> (ok, message, options for navigator.credentials.get). Any passkey of
    this site may answer (discoverable credentials): the account is the one the
    passkey belongs to, so nothing here says which addresses have one."""
    if not available():
        return False, "Passkeys are not available on this server.", None
    rp_id, _, problem = _relying_party()
    if problem:
        return False, problem, None
    import webauthn
    from webauthn.helpers.structs import UserVerificationRequirement
    opts = webauthn.generate_authentication_options(rp_id=rp_id,
                                                    user_verification=UserVerificationRequirement.REQUIRED)
    session[_AUTH_KEY] = {"c": _b64e(opts.challenge), "at": time.time()}
    return True, "ok", json.loads(webauthn.options_to_json(opts))


def login(credential, ip):
    """Verify a passkey sign-in and start the session. -> (user or None, status):
    ok | expired | unknown | refused | locked | invalid."""
    challenge = _fresh_sign_in_challenge()
    if challenge is None:
        return None, "expired"
    raw = (credential.get("rawId") or credential.get("id")) if isinstance(credential, dict) else None
    if not isinstance(raw, str) or not 16 <= len(raw) <= 1400:
        return None, "unknown"
    with read_cursor("att_master") as cur:
        cur.execute("SELECT id, user_id, public_key, sign_count, user_handle FROM soc_passkeys "
                    "WHERE credential_id=%s AND removed_at IS NULL", (raw.rstrip("="),))
        row = cur.fetchone()
    if not row:
        soc_auth.event("soc.login_failed", "SOC passkey sign-in with an unknown passkey", ip=ip)
        return None, "unknown"
    pid, uid, public_key, sign_count, handle = row
    user = soc_auth.get_user_by_id(uid)
    if not user or not user["active"] or soc_auth.login_role(user.get("email")) is None:
        soc_auth.audit(user["username"] if user else f"user:{uid}", "login_refused",
                       detail="passkey of an account that may not sign in", ip=ip)
        return None, "refused"
    if user["is_locked"]:
        return None, "locked"
    returned = (credential.get("response") or {}).get("userHandle") if isinstance(credential, dict) else None
    rp_id, origins, problem = _relying_party()
    try:
        if problem:
            raise ValueError(problem)
        if returned and handle and returned.rstrip("=") != handle:
            raise ValueError("user handle does not match the passkey")
        import webauthn
        v = webauthn.verify_authentication_response(
            credential=credential, expected_challenge=challenge, expected_rp_id=rp_id, expected_origin=origins,
            credential_public_key=base64.b64decode(public_key), credential_current_sign_count=sign_count or 0,
            require_user_verification=True)
    except Exception as exc:
        locked = soc_auth.register_failure(user, ip, f"passkey not verified: {str(exc)[:120]}")
        return None, "locked" if locked else "invalid"
    with write_cursor("att_master") as cur:
        cur.execute("UPDATE soc_passkeys SET sign_count=%s, last_used_at=NOW(), last_used_ip=%s WHERE id=%s",
                    (v.new_sign_count, ip, pid))
    soc_auth.establish(soc_auth.get_user_by_id(uid), ip, how=f"passkey:{pid}")
    return user, "ok"
