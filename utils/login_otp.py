# -*- coding: utf-8 -*-
"""Server-side store for emailed login one-time codes.

The code itself used to live in the Flask session -- a signed but NOT
encrypted cookie -- so whoever triggered a login could base64-decode their
own cookie and read the code back without ever seeing the email. Now only
a random, opaque challenge id travels in the session; the code is kept
here as an HMAC, single-use, short-lived and attempt-capped.

Rows live in whichever schema the passed-in connection points at: the
current tenant's schema for tenant logins (utils.helpers._db), att_master
for platform-admin logins (database.get_master_db). A challenge id minted
in one tenant therefore simply doesn't exist in another tenant's schema,
and the schema name is also folded into the HMAC as a second binding.
"""
import hashlib
import hmac
import math
import secrets
import time

from flask import current_app, request
from utils.tokens import waf_safe_token

MAX_ATTEMPTS = 5

CREATE_TABLE_SQL = """
    CREATE TABLE IF NOT EXISTS login_otp_challenges (
        id VARCHAR(64) PRIMARY KEY,
        kind VARCHAR(30) NOT NULL,
        username VARCHAR(150) NOT NULL,
        code_hash VARCHAR(64) NOT NULL,
        expires_at TIMESTAMP NOT NULL,
        attempts INT NOT NULL DEFAULT 0,
        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
"""
CREATE_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_login_otp_challenges_user ON login_otp_challenges (kind, username)"
)
PURGE_EXPIRED_SQL = "DELETE FROM login_otp_challenges WHERE expires_at < NOW()"


def _current_schema(cursor) -> str:
    cursor.execute("SELECT current_schema()")
    row = cursor.fetchone()
    return (row[0] if row else "") or ""


def _digest(schema: str, kind: str, username: str, code: str) -> str:
    key = current_app.secret_key
    if isinstance(key, str):
        key = key.encode()
    msg = f"{schema}|{kind}|{username}|{code}".encode()
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def issue_challenge(cursor, kind: str, username: str, ttl_sec: int):
    """Create a fresh challenge (replacing any earlier one for the same
    account) and return (challenge_id, plaintext_code). The plaintext code
    must only ever be handed to the email sender -- never stored, logged,
    or returned to the client. Caller commits."""
    code = f"{secrets.randbelow(900000) + 100000}"
    challenge_id = waf_safe_token(32)
    schema = _current_schema(cursor)
    cursor.execute(PURGE_EXPIRED_SQL)
    cursor.execute("DELETE FROM login_otp_challenges WHERE kind=%s AND username=%s", (kind, username))
    cursor.execute(
        "INSERT INTO login_otp_challenges (id, kind, username, code_hash, expires_at) "
        "VALUES (%s, %s, %s, %s, NOW() + make_interval(secs => %s))",
        (challenge_id, kind, username, _digest(schema, kind, username, code), int(ttl_sec)),
    )
    return challenge_id, code


def verify_challenge(cursor, challenge_id: str, submitted: str, kinds):
    """Check `submitted` against challenge `challenge_id`. Returns
    (kind, username) on success, else None. Every call counts as an
    attempt; the challenge is deleted on success (single use) and once
    MAX_ATTEMPTS is reached. Caller commits -- including on failure, so
    the attempt counter persists."""
    submitted = (submitted or "").strip()
    if not challenge_id or not submitted:
        return None
    cursor.execute(
        "UPDATE login_otp_challenges SET attempts = attempts + 1 "
        "WHERE id=%s AND expires_at > NOW() RETURNING kind, username, code_hash, attempts",
        (challenge_id,),
    )
    row = cursor.fetchone()
    if not row:
        return None
    kind, username, code_hash, attempts = row
    if attempts > MAX_ATTEMPTS or kind not in kinds:
        cursor.execute("DELETE FROM login_otp_challenges WHERE id=%s", (challenge_id,))
        return None
    expected = _digest(_current_schema(cursor), kind, username, submitted)
    if not hmac.compare_digest(code_hash, expected):
        if attempts >= MAX_ATTEMPTS:
            cursor.execute("DELETE FROM login_otp_challenges WHERE id=%s", (challenge_id,))
        return None
    cursor.execute("DELETE FROM login_otp_challenges WHERE id=%s", (challenge_id,))
    return kind, username


def discard_challenge(cursor, challenge_id: str):
    if challenge_id:
        cursor.execute("DELETE FROM login_otp_challenges WHERE id=%s", (challenge_id,))


# "Resend code" on the code pages (templates/_glass_otp.html): a new code no
# sooner than this after the last one, and at most this many per sign-in --
# then the password again. Each resend replaces the code (issue_challenge),
# so the attempt cap above still applies per code.
RESEND_AFTER_SEC = 60
MAX_RESENDS = 3


def challenge_owner(cursor, challenge_id: str):
    """(kind, username) of a challenge that can still be answered -- not
    expired, attempts left -- else None. Lets "Resend code" find the account
    from the server-side row, never from the session, and tells a wrong code
    apart from one that is used up."""
    if not challenge_id:
        return None
    cursor.execute(
        "SELECT kind, username FROM login_otp_challenges "
        "WHERE id=%s AND expires_at > NOW() AND attempts < %s",
        (challenge_id, MAX_ATTEMPTS),
    )
    row = cursor.fetchone()
    return (row[0], row[1]) if row else None


def resend_wait(issued_at) -> int:
    """Whole seconds before another code may be sent (0 = now)."""
    try:
        since = time.time() - float(issued_at or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, int(math.ceil(RESEND_AFTER_SEC - since)))


def json_requested() -> bool:
    """The glass code page posts with Accept: application/json and wants
    {ok, ...} back instead of a page; a plain form post (no JS) does not."""
    return request.accept_mimetypes.best == "application/json"
