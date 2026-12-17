# -*- coding: utf-8 -*-
"""Authentication decorators, login lockout, and password hashing."""
import os
import json
import re
import time
import threading
import datetime
import hashlib
import urllib.request  # noqa: F401 -- module-level so tests can monkeypatch auth_module.urllib.request.urlopen
import bcrypt as _bcrypt
from argon2 import PasswordHasher as _Argon2Hasher
from argon2.exceptions import Argon2Error as _Argon2Error, InvalidHashError as _Argon2InvalidHash
from functools import wraps
from flask import session, request, jsonify, redirect, url_for, g as _flask_g, current_app
from werkzeug.security import check_password_hash as _wz_check_pw
from extensions import app_log, log_security_event
from utils.session_risk import is_session_compromised, evaluate_session_risk
from utils.async_writer import enqueue_write
from utils.helpers import _db, company_today, platform_today
from utils.session_cutoff import issued_before_cutoff_sql

# ── Password hashing (Argon2id; bcrypt + pbkdf2 still verify) ────────────────
# Argon2id (RFC 9106, winner of the Password Hashing Competition) is
# memory-hard, so GPU/ASIC cracking costs far more than against bcrypt.
# Parameters: OWASP's Argon2id baseline (19 MiB, t=2, p=1) -- chosen over
# RFC 9106's 64 MiB profile so concurrent logins stay safe on the
# compose.lowmem.yaml deployment. Raising them later is safe:
# password_needs_rehash() upgrades each stored hash on its next login.
# Existing bcrypt ($2b$) and werkzeug pbkdf2 hashes keep verifying and are
# upgraded to Argon2id the same way.
_argon2 = _Argon2Hasher(time_cost=2, memory_cost=19456, parallelism=1, hash_len=32, salt_len=16)


def generate_password_hash(pw: str, **_) -> str:
    return _argon2.hash(pw)


def check_password_hash(pw_hash: str, pw: str) -> bool:
    if not pw_hash:
        return False
    if pw_hash.startswith("$argon2"):
        try:
            return _argon2.verify(pw_hash, pw)
        except (_Argon2Error, _Argon2InvalidHash):
            return False
    if pw_hash.startswith("$2b$") or pw_hash.startswith("$2a$"):
        try:
            return _bcrypt.checkpw(pw.encode(), pw_hash.encode())
        except Exception:
            return False
    return _wz_check_pw(pw_hash, pw)


def password_needs_rehash(pw_hash: str) -> bool:
    """True when a stored hash (that just verified) should be replaced with
    a fresh Argon2id hash: any bcrypt/pbkdf2 hash, or Argon2 with weaker
    parameters than the current ones."""
    if not pw_hash:
        return False
    if not pw_hash.startswith("$argon2id$"):
        return True
    try:
        return _argon2.check_needs_rehash(pw_hash)
    except Exception:
        return True


_DUMMY_PASSWORD_HASH = None


def dummy_password_check(pw: str) -> None:
    """Spend one real Argon2id check on a throwaway hash -- call this when a
    login identifier matches no account, so it costs the same time as a
    real wrong-password check and response timing can't reveal whether
    the account exists. The hash is of a random value built once per
    process, so it can never match."""
    global _DUMMY_PASSWORD_HASH
    if _DUMMY_PASSWORD_HASH is None:
        import secrets as _secrets
        _DUMMY_PASSWORD_HASH = generate_password_hash(_secrets.token_urlsafe(32))
    check_password_hash(_DUMMY_PASSWORD_HASH, pw or "")


# Single source of truth for the "new password" minimum -- every set/change/
# reset endpoint (admin, employee, platform admin seed script) must call
# this instead of its own inline `len(pw) < N` check, so the floor can't
# silently drift to something weaker on one path.
# 12 since the 2026-11-20 security review (was 8), in line with NIST SP
# 800-63B for passwords guarding payroll and identity data. New passwords
# only. PASSWORD_MIN_LENGTH may override it per deployment (never below 8).
MIN_PASSWORD_LENGTH = max(8, int(os.environ.get("PASSWORD_MIN_LENGTH", "12")))
# Argon2 hashes any length; this only stops absurd inputs.
MAX_PASSWORD_LENGTH = 256
# Shorter context words ("ltd", "pvt", a 3-letter name) are too generic to block.
_MIN_CONTEXT_WORD_LEN = 4

# check_new_password()'s codes -> what the user is told. Pages that redirect
# with ?pwd_error=<code> show the same text (templates/settings/_panel_system
# .html, templates/employee_portal/_view_my_profile.html).
PASSWORD_ERRORS = {
    "short": f"Password must be at least {MIN_PASSWORD_LENGTH} characters.",
    "long": f"Password must be at most {MAX_PASSWORD_LENGTH} characters.",
    "personal": "Password must not contain your name, username, email, company name or 'HRzest'.",
    "breached": ("This password has appeared in a known data breach, so attackers try it first. "
                 "Please choose a different one."),
    "common": "That password is too common or guessable. Choose a longer, less predictable one.",
}

# ── Offline common-password layer (complements the online HIBP check) ────────
# check_new_password() also consults HIBP's Pwned Passwords API (k-anonymity,
# utils/pwned_passwords.py) -- but that is an ONLINE check that fails open on
# a network outage, and it costs a round-trip. This offline corpus is the
# always-available, never-fails-open layer beneath it: the passwords at the
# top of every published breach corpus, normalised lowercase. A few obvious
# variants are listed explicitly rather than trying to be clever with
# mangling rules -- anything a real attacker tries first is in this list.
_COMMON_PASSWORDS = frozenset({
    "password", "password1", "password123", "passw0rd", "p@ssw0rd",
    "123456", "1234567", "12345678", "123456789", "1234567890",
    "1234", "12345", "0987654321", "qwerty", "qwerty123", "qwertyuiop",
    "letmein", "welcome", "welcome1", "welcome123", "admin", "admin123",
    "admin@123", "administrator", "root", "toor", "login", "abc123",
    "iloveyou", "monkey", "dragon", "sunshine", "princess", "football",
    "baseball", "master", "shadow", "superman", "batman", "trustno1",
    "changeme", "default", "guest", "test", "test123", "temp", "temp123",
    "hrzest", "attendance", "employee", "helloworld", "freedom", "ninja",
    "azerty", "1q2w3e4r", "1qaz2wsx", "qazwsx", "zaq12wsx", "starwars",
    "summer", "winter", "spring", "ashley", "michael", "jennifer",
    "jordan", "hunter", "buster", "soccer", "harley", "ranger",
    "andrew", "thomas", "robert", "access", "mustang", "flower",
    "hello", "hello123", "india", "india123", "pass123", "pass@123",
    "pass1234", "abcd1234", "a123456", "123qwe", "qwe123", "zxcvbnm",
    "asdfgh", "asdf1234", "computer", "whatever", "secret", "loveme",
})

# Substrings that make a password trivially guessable regardless of length
# ("Company2024!" is 12 chars and still among the first things tried).
# "password" itself is deliberately NOT here: the whole-password corpus
# catches "password", "password123", "P@ssw0rd" etc., but a genuinely long
# random string that merely happens to contain the word ("Str0ng!Passw0rd#9x")
# is not guessable from it -- rejecting those is over-blocking with no
# security gain, and trains users to hide the blocklist rather than pick
# better passwords. Substrings that DO uniquely signal a guessable pattern:
_WEAK_SUBSTRINGS = ("qwerty", "letmein", "welcome", "admin",
                    "iloveyou", "changeme", "hrzest", "login123")

_COMMON_LIST_ENABLED = os.environ.get("PASSWORD_COMMON_LIST", "true").strip().lower() not in ("false", "0", "no")


def _is_common_password(pw: str) -> bool:
    if not _COMMON_LIST_ENABLED:
        return False
    lowered = (pw or "").strip().lower()
    if not lowered:
        return False
    if lowered in _COMMON_PASSWORDS:
        return True
    # Collapse the obvious leetspeak variants once: @->a, 0->o, 1->i/l is
    # ambiguous, so only the unambiguous ones. "P@ssw0rd" -> "password".
    unleet = lowered.replace("@", "a").replace("0", "o").replace("$", "s")
    if unleet in _COMMON_PASSWORDS:
        return True
    # A single repeated digit/letter run of 6+ ("123456789012345",
    # "aaaaaaaa...") is on every attacker's first list regardless of length.
    if re.search(r"(.)\1{5,}", unleet):
        return True
    # Strictly sequential runs of 6+ either direction ("abcdef", "654321"):
    runs = "abcdefghijklmnopqrstuvwxyz0123456789"
    for i in range(len(unleet) - 5):
        chunk = unleet[i:i + 6]
        if chunk in runs or chunk in runs[::-1]:
            return True
    return any(sub in unleet for sub in _WEAK_SUBSTRINGS)


def _context_words(context):
    """Lower-cased words a password must not contain: each context value
    whole and with punctuation removed, its separate words, and 'hrzest'.
    Only an email's local part counts (blocking 'gmail' would help nobody)."""
    words = {"hrzest"}
    for item in context or ():
        value = str(item or "").strip().lower()
        if "@" in value:
            value = value.split("@", 1)[0]
        if not value:
            continue
        words.add(value)
        words.add(re.sub(r"[^a-z0-9]", "", value))
        words.update(re.split(r"[^a-z0-9]+", value))
    return {w for w in words if len(w) >= _MIN_CONTEXT_WORD_LEN}


def check_new_password(pw, context=()):
    """(True, None) if pw is acceptable as a new password, else (False, code)
    with code one of PASSWORD_ERRORS. `context` is the account's own words:
    username, email, employee id, name, company name.

    Ordered cheapest-first: length -> personal-context -> offline corpus/
    pattern check -> online HIBP lookup (the only network step, and it
    fails open -- see utils/pwned_passwords.py)."""
    if not pw or len(pw) < MIN_PASSWORD_LENGTH:
        return False, "short"
    if len(pw) > MAX_PASSWORD_LENGTH:
        return False, "long"
    lowered = pw.lower()
    squashed = re.sub(r"[^a-z0-9]", "", lowered)
    if any(w in lowered or w in squashed for w in _context_words(context)):
        return False, "personal"
    if _is_common_password(pw):
        return False, "common"
    from utils.pwned_passwords import is_pwned_password
    if is_pwned_password(pw):
        return False, "breached"
    return True, None


def validate_new_password(pw: str, context=()):
    """Return (True, None) if pw meets the bar, else (False, error_message).
    See check_new_password()."""
    ok, code = check_new_password(pw, context)
    return (True, None) if ok else (False, PASSWORD_ERRORS[code])


def own_company_name():
    """This request's company name, for a password context -- "" if unknown
    or still the 'My Company' placeholder every company starts with. Only
    meaningful where the tenant is already resolved (a signed-in session,
    a token, a company-named reset link); signup passes the typed name."""
    try:
        from utils.helpers import get_company_settings
        name = (get_company_settings().get("company_name") or "").strip()
    except Exception:
        return ""
    return "" if name.lower() == "my company" else name


def verify_and_update_password(table, id_column, id_value, current_pw, new_pw):
    """Verify current_pw against `table`.password for the row matching
    id_column=id_value, then overwrite it with new_pw. Returns True on
    success, False if current_pw was wrong or the row doesn't exist (no
    row is touched in that case). table/id_column are always call-site
    literals ("admin_users"/"username" or "employees"/"employee_id"),
    never request-controlled, so the f-string below carries no injection
    risk. Shared by the web-session and Bearer-API "change own password"
    routes for both admin_users and employees, which previously
    reimplemented this identical verify-then-update per channel."""
    from database import get_db_connection
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(f"SELECT password FROM {table} WHERE {id_column}=%s", (id_value,))  # nosec B608 -- call-site literals
    row = cursor.fetchone()
    if not row or not check_password_hash(row[0], current_pw):
        cursor.close()
        db.close()
        return False
    cursor.execute(
        f"UPDATE {table} SET password=%s WHERE {id_column}=%s",  # nosec B608 -- call-site literals
        (generate_password_hash(new_pw), id_value)
    )
    record_password_change(cursor, table, id_value)
    db.commit()
    cursor.close()
    db.close()
    refresh_own_password_version(table, id_value)
    return True


# ── Password-change revocation ────────────────────────────────────────────────
# Sessions are signed cookies with no server-side store, so "log out every
# other device" has to be done by comparison: each login stamps the
# account's password_changed_at into the session (_pwv), and every
# authenticated request re-reads it -- if it moved, the session predates a
# password change/reset and is rejected. Compared as an opaque value read
# from the same DB, never app-clock vs DB-clock, so clock skew between the
# app and database hosts can't wrongly log anyone out.
_PASSWORD_TABLES = {"admin_users": "username", "employees": "employee_id"}


def record_password_change(cursor, table: str, id_value) -> None:
    """Call in the SAME transaction as every password UPDATE (self-service
    change, reset link, forced PIN change, admin reset). Moves
    password_changed_at -- invalidating every older session -- and deletes
    every API token and pending web-bridge link for the identity, and any
    reset link still out: one sent to a mailbox the owner no longer trusts
    used to stay good for its 3 hours after they changed the password.
    Caller commits. `table` must be a key of _PASSWORD_TABLES (call-site
    literal)."""
    id_column = _PASSWORD_TABLES[table]
    cursor.execute(f"UPDATE {table} SET password_changed_at=NOW(), reset_token=NULL, reset_token_expiry=NULL "  # nosec B608 -- whitelisted literals
                   f"WHERE {id_column}=%s", (id_value,))
    cursor.execute("DELETE FROM api_tokens WHERE identity=%s", (id_value,))
    cursor.execute("DELETE FROM mobile_bridge_tokens WHERE admin_username=%s", (id_value,))
    log_security_event("auth.password_changed", "Password changed; older sessions and API tokens revoked",
                       level="INFO", identifier=_mask_identifier(str(id_value)), account_type=table,
                       account_key=_account_key(str(id_value)))


def _read_password_version(table: str, id_value, use_cache: bool = False):
    """'' when never changed (or no such row), the timestamp's isoformat
    otherwise, None if the lookup itself failed.

    use_cache=True is ONLY for the per-request "has the password changed
    since login" check, which wants the value as of the start of the request.
    Everything that STAMPS a version into a session (login, and the
    keep-this-session-alive step after a user changes their own password)
    must read the live row -- the cached value predates the very change being
    recorded."""
    id_column = _PASSWORD_TABLES.get(table)
    if not id_column:
        return None
    if use_cache:
        from utils import request_guard
        cached = request_guard.cached_password_version(table, id_value)
        if cached is not None:
            return cached
    try:
        with _db() as (cur, _conn):
            cur.execute(f"SELECT password_changed_at FROM {table} WHERE {id_column}=%s",  # nosec B608 -- whitelisted literals
                        (id_value,))
            row = cur.fetchone()
    except Exception as exc:
        app_log.warning("password version lookup failed (%s): %s", table, type(exc).__name__)
        return None
    return row[0].isoformat() if row and row[0] else ""


def check_own_password(password) -> bool:
    """True when `password` is the password this session signed in with: the
    admin's own for an admin login, the employee's for a role-holder routed
    into the admin panel (whose admin_users password is a random value they
    never see -- _ensure_role_admin_account). Read from the credential the
    session recorded at login (session['_pwv'], stamp_password_version),
    falling back to the admin login for a session that predates it. For
    confirming a sensitive change to one's own account."""
    if not isinstance(password, str) or not password:
        return False
    pwv = session.get("_pwv") or []
    if len(pwv) >= 2 and pwv[0] in _PASSWORD_TABLES and pwv[1]:
        table, ident = pwv[0], pwv[1]
    else:
        table, ident = "admin_users", session.get("admin_username")
    if not ident:
        return False
    from database import get_db_connection
    db = get_db_connection()
    cur = db.cursor()
    try:
        cur.execute(f"SELECT password FROM {table} WHERE {_PASSWORD_TABLES[table]}=%s", (ident,))  # nosec B608 -- whitelisted literals
        row = cur.fetchone()
    finally:
        cur.close()
        db.close()
    return bool(row and row[0] and check_password_hash(row[0], password))


def stamp_password_version(table: str, id_value) -> None:
    """Record, at login, which credential this session was established
    with and its current password version. `table` is the table whose
    password was actually checked -- e.g. "employees" for an HR employee
    routed into the admin panel, since that's the password a reset would
    change."""
    version = _read_password_version(table, id_value)
    session["_pwv"] = [table, id_value, version or ""]


def refresh_own_password_version(table: str, id_value) -> None:
    """After a user changes their OWN password, keep the session that did
    it alive (every other session for that account still dies)."""
    pwv = session.get("_pwv")
    if pwv and pwv[0] == table and pwv[1] == id_value:
        stamp_password_version(table, id_value)
        # New session id and CSRF token for the session that changed the
        # password; the old id is revoked (security review Section 9).
        from utils.session_risk import rotate_session_id
        rotate_session_id(session, str(id_value), "password changed")


def _password_changed_since_login() -> bool:
    """True if this session was stamped at login and the account's password
    has been changed/reset since. Sessions without a stamp (created before
    this check existed) pass -- rotating SECRET_KEY at deploy retires those.
    Fails open on a DB error, same posture as the other per-request checks."""
    pwv = session.get("_pwv")
    if not pwv:
        return False
    try:
        table, id_value, stamped = pwv
    except (TypeError, ValueError):
        return True
    current = _read_password_version(table, id_value, use_cache=True)
    if current is None:
        return table not in _PASSWORD_TABLES
    return current != stamped


def _reject_if_password_changed(login_endpoint: str):
    if _password_changed_since_login():
        log_security_event("session.rejected", "Session predates a password change/reset",
                           level="WARNING", identifier=_mask_identifier(
                               str(session.get("admin_username") or session.get("employee_id") or "")))
        session.clear()
        return _reject(url_for(login_endpoint, locked="1"), "Session expired. Please log in again.")
    return None


# A company whose plan ran out (tenants.billing_state='locked': an unpaid
# bill or trial past its grace period -- blueprints/billing_dunning.py,
# trial_billing.py) keeps its employee side working, attendance included,
# but its admins, HR and managers see nothing on the admin side (attendance,
# payslips, reports, ...) until it's paid. Only these stay open to them.
_BILLING_LOCK_OPEN_PATHS = ("/pay_overdue_bill", "/api/billing/overdue/", "/api/auto_debit/", "/logout", "/api/logout")
BILLING_LOCKED_MSG = ("Your company's HRzest plan has expired. Pay the outstanding bill to see attendance, "
                      "payslips and reports again. Employees can still mark their attendance.")


def _reject_if_billing_locked(api: bool = False):
    """The admin-side guards' billing-lock check (see above): None to carry
    on, else the response -- the pay page, or 402 for an API/AJAX call."""
    if not getattr(_flask_g, "billing_locked", False):
        return None
    path = request.path
    if any(path == p or (p.endswith("/") and path.startswith(p)) for p in _BILLING_LOCK_OPEN_PATHS):
        return None
    from utils.helpers import tpath
    if api or _is_ajax_request():
        return jsonify({"ok": False, "billing_locked": True, "msg": BILLING_LOCKED_MSG,
                        "pay_url": tpath("/pay_overdue_bill")}), 402
    from flask import flash
    flash(BILLING_LOCKED_MSG, "error")
    return redirect(tpath("/pay_overdue_bill"))


def _is_ajax_request() -> bool:
    return (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or request.headers.get("Accept", "").startswith("application/json")
        or request.headers.get("Content-Type", "").startswith("application/json")
        or request.is_json
    )


def _reject(login_path: str, msg: str = "Your session has ended. Please sign in again.", status: int = 401):
    """How a guard turns a request away. A page gets a redirect to
    `login_path`; an /api/ or background (fetch/AJAX) request gets JSON with
    that path under "redirect" -- a redirect there is followed by the
    browser to an HTML page the caller can't parse, and the employee
    portal's HR Assistant showed that as "Couldn't reach the server"."""
    if request.path.startswith("/api/") or _is_ajax_request():
        return jsonify({"ok": False, "msg": msg, "redirect": login_path}), status
    return redirect(login_path)


# Expired-token cleanup used to be a DELETE on EVERY API request -- a write
# (and, via its own connection borrow, extra round-trips) on the hottest path
# in the mobile API. It is housekeeping only: every token lookup already
# filters `expires_at > NOW()`, so an expired row can never authenticate
# whether or not it has been deleted yet. Run it at most once per interval
# per tenant schema per process instead (TOKEN_PURGE_INTERVAL_SECONDS, 0 =
# every request, the previous behaviour).
_TOKEN_PURGE_INTERVAL = float(os.environ.get("TOKEN_PURGE_INTERVAL_SECONDS", "60"))
_last_token_purge = {}
_token_purge_lock = threading.Lock()


def _purge_expired_tokens(cursor, conn) -> bool:
    """-> True if the purge ran this call."""
    try:
        schema = getattr(_flask_g, "tenant_db", None) or "public"
    except RuntimeError:
        schema = "public"
    now = time.monotonic()
    with _token_purge_lock:
        if _TOKEN_PURGE_INTERVAL > 0 and now - _last_token_purge.get(schema, -1e12) < _TOKEN_PURGE_INTERVAL:
            return False
        _last_token_purge[schema] = now
    cursor.execute("DELETE FROM api_tokens WHERE expires_at < NOW()")
    conn.commit()
    return True


# ── Token hashing ─────────────────────────────────────────────────────────────
def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ── Account lockout ───────────────────────────────────────────────────────────
# 5 matches what app.py's now-removed duplicate decorators actually enforced
# in production -- adopted as canonical here rather than the 10 this module
# used before consolidation, to avoid silently loosening lockout as a side
# effect of removing the duplicate.
_LOGIN_MAX_ATTEMPTS = 4
_LOGIN_LOCKOUT_MINUTES = 15

# ── CAPTCHA gate (Cloudflare Turnstile) ────────────────────────────────────────
# Unconfigured (no TURNSTILE_SECRET_KEY) means the gate is simply never
# triggered -- deliberately fail-open on missing config, not fail-closed.
# Failing closed here would mean "every login past attempt 2 is permanently
# rejected until an admin sets the key," a self-inflicted denial of service
# on the login system itself, unlike e.g. the malware-scan fail-closed
# default in utils/helpers.py where the blast radius is one rejected upload.
_TURNSTILE_SITE_KEY = os.environ.get("TURNSTILE_SITE_KEY", "")
_TURNSTILE_SECRET_KEY = os.environ.get("TURNSTILE_SECRET_KEY", "")
_TURNSTILE_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
CAPTCHA_AFTER_ATTEMPTS = 2


def turnstile_enabled() -> bool:
    return bool(_TURNSTILE_SITE_KEY and _TURNSTILE_SECRET_KEY)


def _mask_identifier(identifier: str) -> str:
    """Obscure a username/employee-ID/email before it ever reaches a log
    line -- logs get shipped to less-trusted places (CloudWatch, a Slack
    webhook channel) than the DB itself, and there's no operational need
    for the full identifier to appear in either. The DB-side lockout logic
    (_check_login_lockout etc.) always uses the real, unmasked identifier --
    only what gets logged is obscured."""
    if not identifier:
        return "(empty)"
    if "@" in identifier:
        local, _, domain = identifier.partition("@")
        return f"{local[:1]}***@{domain}"
    if len(identifier) <= 3:
        return identifier[0] + "*" * (len(identifier) - 1)
    return identifier[:2] + "*" * (len(identifier) - 3) + identifier[-1]


def _account_key(identifier: str):
    """A keyed fingerprint of the account a sign-in was for, logged next to the
    masked name. The masked form is shared ("j***@gmail.com" is every
    j...@gmail.com), so the SOC's rules grouped different people as one account
    under attack (utils/detections.py). An HMAC with the app secret tells
    accounts apart without the name reaching the logs, and can't be reversed by
    hashing guesses without that secret. None outside an app context."""
    import hmac
    if not identifier:
        return None
    try:
        key = current_app.secret_key
    except RuntimeError:
        return None
    if not key:
        return None
    key = key.encode() if isinstance(key, str) else key
    return hmac.new(key, b"login-account:" + identifier.strip().lower().encode(), hashlib.sha256).hexdigest()[:16]


def _lockout_key(identifier: str) -> str:
    """The one name an account's failed sign-ins are counted, checked and
    cleared under. Emails reach their account whatever their case (a sign-up
    admin's username is their email, stored lowercase, and a login retries a
    miss in lowercase), so they're counted lowercase too. /api/login used to
    check the lock on the email as typed and count the failure under the
    lowercase one, so a different capital letter on each guess never reached
    the lock (security review 2026-11-27). Usernames and employee IDs only
    match exactly, so they stay as typed."""
    key = (identifier or "").strip()
    return key.lower() if "@" in key else key


def _get_failed_count(identifier: str, attempt_type: str = "admin") -> int:
    """Synchronous read of the current failed-attempt count -- used only to
    decide whether to render the CAPTCHA widget for the *next* attempt.
    Deliberately NOT read-after-write against _record_login_failure, which
    enqueues its DB write onto the background writer thread (see its own
    docstring) and may not have landed yet; callers instead compute
    "current + 1" against this value rather than re-querying post-write."""
    identifier = _lockout_key(identifier)
    try:
        with _db() as (cur, _):
            cur.execute(
                "SELECT failed_count FROM login_attempts WHERE identifier=%s AND attempt_type=%s",
                (identifier, attempt_type),
            )
            row = cur.fetchone()
        return row[0] if row else 0
    except Exception:
        return 0


def verify_turnstile(token: str, remote_ip: str) -> bool:
    """Server-side verification against Cloudflare's siteverify endpoint --
    the client-submitted token proves nothing on its own without this
    round trip. Same urllib.request pattern already used for webhook
    delivery (utils/alerts.py) and the AI assistant's API call
    (utils/ai_assistant.py) -- no new dependency."""
    if not _TURNSTILE_SECRET_KEY or not token:
        return False
    try:
        import urllib.parse
        body = urllib.parse.urlencode({
            "secret": _TURNSTILE_SECRET_KEY,
            "response": token,
            "remoteip": remote_ip or "",
        }).encode()
        req = urllib.request.Request(_TURNSTILE_VERIFY_URL, data=body, method="POST")
        with urllib.request.urlopen(req, timeout=10) as resp:  # nosec B310
            result = json.loads(resp.read().decode("utf-8"))
        return bool(result.get("success"))
    except Exception as e:
        app_log.warning("Turnstile verification request failed: %s", e)
        return False


# The login_attempts reads and writes, on a cursor the caller opens: a
# company's schema for its own sign-ins (below), att_master for the platform
# console's (blueprints/platform_admin/auth.py). `key` is a _lockout_key().

def _lock_ends(cur, key: str, attempt_type: str):
    """When this name's lock ends, or None if it isn't locked."""
    cur.execute("SELECT locked_until FROM login_attempts WHERE identifier=%s AND attempt_type=%s",
                (key, attempt_type))
    row = cur.fetchone()
    return row[0] if row and row[0] and row[0] > datetime.datetime.now() else None


def _count_failure(cur, conn, key: str, attempt_type: str):
    """One more failed sign-in; the _LOGIN_MAX_ATTEMPTS-th locks the name for
    _LOGIN_LOCKOUT_MINUTES."""
    cur.execute(
        "INSERT INTO login_attempts (identifier, attempt_type, failed_count, last_attempt) "
        "VALUES (%s, %s, 1, NOW()) "
        "ON CONFLICT (identifier, attempt_type) DO UPDATE SET "
        "failed_count=login_attempts.failed_count+1, last_attempt=NOW()",
        (key, attempt_type)
    )
    conn.commit()
    cur.execute("SELECT failed_count FROM login_attempts WHERE identifier=%s AND attempt_type=%s",
                (key, attempt_type))
    row = cur.fetchone()
    if row and row[0] >= _LOGIN_MAX_ATTEMPTS:
        lockout_until = datetime.datetime.now() + datetime.timedelta(minutes=_LOGIN_LOCKOUT_MINUTES)
        cur.execute("UPDATE login_attempts SET locked_until=%s WHERE identifier=%s AND attempt_type=%s",
                    (lockout_until, key, attempt_type))
        conn.commit()
        log_security_event(
            "auth.lockout", "Account locked after repeated failed logins", level="ERROR",
            identifier=_mask_identifier(key), attempt_type=attempt_type,
            failed_count=row[0], locked_until=lockout_until.isoformat(),
        )


def _forget_failures(cur, conn, key: str, attempt_type: str):
    cur.execute("DELETE FROM login_attempts WHERE identifier=%s AND attempt_type=%s", (key, attempt_type))
    conn.commit()


def _check_login_lockout(identifier: str, attempt_type: str = "admin"):
    identifier = _lockout_key(identifier)
    try:
        with _db() as (cur, _):
            until = _lock_ends(cur, identifier, attempt_type)
        if until:
            return True, until.strftime("%H:%M")
    except Exception as exc:
        # Fails open (treated as not-locked) -- a lockout check that can't
        # run is exactly the kind of failure that should never be silent.
        app_log.warning("_check_login_lockout failed for %s (%s): %s", _mask_identifier(identifier), attempt_type, exc, exc_info=True)
    return False, None


def _record_login_failure(identifier: str, attempt_type: str = "admin"):
    """Called from the request-handling thread on every failed login -- must
    stay fast unconditionally, including under a brute-force flood, which is
    exactly when this gets called the most. The actual DB write (measured:
    3s median / 5.8s max latency under 60 concurrent attempts against one
    identifier, from row-lock + connection-pool contention) is handed off to
    the single background writer thread instead of run here. See
    utils/async_writer.py for why this is an in-process queue, not Celery.

    Trade-off, stated plainly: lockout becomes eventually consistent rather
    than exact-on-the-5th-request -- the counter increment and lockout check
    happen slightly after the response for attempt N has already been sent.
    Bounded by queue throughput (a single writer processing sequentially,
    typically sub-millisecond per write once decoupled from contention), not
    unbounded. Acceptable for a defense-in-depth control; would not be
    acceptable for the password check itself, which stays fully synchronous.
    """
    identifier = _lockout_key(identifier)
    log_security_event(
        "auth.failure", "Failed login attempt", level="WARNING",
        identifier=_mask_identifier(identifier), attempt_type=attempt_type,
        account_key=_account_key(identifier),
    )
    enqueue_write(_record_login_failure_db, identifier, attempt_type)


def _record_login_failure_db(identifier: str, attempt_type: str = "admin"):
    """The actual DB write -- runs only on the background writer thread,
    never on a request thread. Do not call this directly from a route."""
    try:
        with _db() as (cur, conn):
            _count_failure(cur, conn, identifier, attempt_type)
    except Exception as exc:
        # This DB write is what actually enforces lockout -- a silent
        # failure here means brute-force protection isn't tracking
        # attempts at all for this identifier.
        app_log.warning("_record_login_failure_db failed for %s (%s): %s", _mask_identifier(identifier), attempt_type, exc, exc_info=True)


def _clear_login_failures(identifier: str, attempt_type: str = "admin"):
    """Enqueued onto the SAME writer queue as _record_login_failure_db, not
    written synchronously -- critical for correctness, not just speed. If
    this ran immediately while a burst of recent failures was still queued
    (e.g. a user's 5th failed attempt followed instantly by a correct 6th),
    a synchronous clear could run BEFORE those queued failure-writes land,
    and the failures would then land AFTER the clear -- undoing it, leaving
    a phantom failed_count despite the successful login. Routing both
    through one FIFO queue with a single consumer thread guarantees this
    clear always executes after every failure recorded before it, with no
    ordering race possible.

    Called exactly where a password has just checked out, so it also tells
    the SOC (log_password_accepted).
    """
    log_password_accepted(identifier, attempt_type)
    enqueue_write(_clear_login_failures_db, _lockout_key(identifier), attempt_type)


def log_password_accepted(identifier: str, attempt_type: str = "admin"):
    """The counterpart of auth.failure: this account's password was right.
    With the emailed login code on (MANDATORY_LOGIN_MFA) nothing else was
    logged at this point, so a password guessed after a run of failures, or
    one that worked for a credential-stuffing source, was invisible until the
    code was also beaten. The detection rules password_guessed and
    stuffing_success (utils/detections.py) match it to the failures through
    the same account_key."""
    identifier = _lockout_key(identifier)
    log_security_event(
        "auth.password_accepted", "Password accepted", level="INFO",
        identifier=_mask_identifier(identifier), attempt_type=attempt_type,
        account_key=_account_key(identifier),
    )


def _clear_login_failures_db(identifier: str, attempt_type: str = "admin"):
    try:
        with _db() as (cur, conn):
            _forget_failures(cur, conn, identifier, attempt_type)
    except Exception as exc:
        # Fails safe (stale failure count just stays, doesn't unlock
        # anything it shouldn't) but still worth knowing about.
        app_log.warning("_clear_login_failures_db failed for %s (%s): %s", _mask_identifier(identifier), attempt_type, exc, exc_info=True)


# ── Session kill-switch enforcement ───────────────────────────────────────────
def _reject_if_compromised(login_endpoint: str):
    """The actual kill switch. Checked on every authenticated request, not
    just at login -- a session flagged 'compromised' mid-lifetime (see
    utils/session_risk.py) is dead on its very next request regardless of
    whether the browser tab that owns it ever sees the SSE push telling it
    to log itself out. Returns a redirect Response if the session should be
    killed, or None if it's fine to proceed."""
    sid = session.get("_sid")
    if sid and is_session_compromised(sid):
        log_security_event("session.rejected", "Rejected a request from a compromised session",
                           level="WARNING", identifier=session.get("admin_username")
                           or session.get("employee_id"))
        session.clear()
        return _reject(url_for(login_endpoint, locked="1"))
    return None


# ── Employees whose employment has ended ──────────────────────────────────────
# A leaver's records all stay -- attendance, payroll, documents, the
# resignation itself -- but their access stops the day after the last
# working day of their accepted resignation, in the company's timezone. The
# resignation is the switch: nothing is deleted or flagged, and changing it
# back to Declined restores access. Checked at every sign-in (web and app)
# and on every request, like a deactivated account, so already-open
# sessions and app tokens stop too. HR and manager employees are covered in
# the admin panel as well: their admin_users username is their employee ID.
def _employment_ended_sql(id_sql: str) -> str:
    """SQL condition, true when the account id `id_sql` (a column
    expression or %s -- a call-site literal, never request input) has an
    accepted resignation whose last working day is before a bound %s date
    (access_cutoff_date()). Binds: the id if id_sql is %s, then the date."""
    return ("EXISTS (SELECT 1 FROM resignation_requests rr WHERE rr.employee_id=" + id_sql +
            " AND rr.status='Accepted' AND rr.last_working_day < %s)")


def access_cutoff_date():
    """Today in the company's timezone: a last working day before this has passed."""
    try:
        return company_today()
    except Exception:
        return platform_today()


def employment_ended_on(employee_id):
    """The last working day of this employee's accepted resignation if it
    has passed (so they may no longer sign in), else None. Fails open on a
    DB error, like _account_still_active()."""
    if not employee_id:
        return None
    try:
        with _db() as (cur, _conn):
            cur.execute(
                "SELECT MAX(last_working_day) FROM resignation_requests "
                "WHERE employee_id=%s AND status='Accepted' AND last_working_day < %s",
                (employee_id, access_cutoff_date()))
            row = cur.fetchone()
    except Exception as e:
        app_log.error("employment_ended_on check failed: %s", type(e).__name__)
        return None
    return row[0] if row and row[0] else None


def access_ended_message(last_day) -> str:
    """What a leaver sees when signing in with the right password."""
    when = last_day.strftime("%d %b %Y") if hasattr(last_day, "strftime") else str(last_day)
    return (f"Your access ended after your last working day ({when}). "
            "Your records are kept. Contact HR if you need a payslip or other document.")


def _account_still_active(table: str, id_column: str, id_value) -> bool:
    """Re-checks that the session's own account still exists and is
    active. api_required() (below) already gives every Bearer-token route
    this same guarantee on each request -- LEFT JOIN admin_users, check
    is_active -- specifically so deactivating/deleting an account revokes
    access immediately rather than just blocking future logins. Web
    sessions (admin_required/employee_required/role_required below) never
    had the equivalent: they only ever checked session flags, with no
    per-request DB re-check at all, so a deleted/deactivated account's
    already-open browser tab kept working until the session's own idle/
    absolute timeout. table/id_column are always call-site literals
    ("admin_users"/"username" or "employees"/"employee_id"), never
    request-controlled. Fails OPEN on a DB error (same posture as
    is_session_compromised() above) so a transient outage doesn't lock
    every legitimate session out of the whole app."""
    if not id_value:
        return True
    from utils import request_guard
    cached = request_guard.cached_account_active(table, id_column, id_value)
    if cached is not None:
        return cached
    try:
        from database import get_db_connection
        db = get_db_connection()
        cur = db.cursor()
        cur.execute(f"SELECT COALESCE(is_active,1), {_employment_ended_sql('%s')} "  # nosec B608 -- table/id_column are fixed call-site literals, never request input; id_value is %s-bound  # noqa: E501
                    f"FROM {table} WHERE {id_column}=%s", (id_value, access_cutoff_date(), id_value))
        row = cur.fetchone()
        cur.close()
        db.close()
        return bool(row) and bool(row[0]) and not row[1]
    except Exception as e:
        app_log.error("_account_still_active check failed for %s.%s: %s", table, id_column, e)
        return True


def _prime_guard_state(table: str, id_column: str, id_value) -> None:
    """Answer the three per-request guard questions (kill-switch flag, account
    still active, password changed since login) with ONE statement and cache
    the answers for this request only (utils/request_guard.py).

    Equivalent to the three separate reads it replaces, minus two connection
    borrows (2 queries + 2 `SET search_path` round-trips) on every
    authenticated request. Deliberately conservative:
      * table/id_column must be a known (table, column) pair -- never
        request-controlled;
      * the password-version part is only primed when the session's stamped
        credential table/id is this same account (the common case); an HR
        employee routed into the admin panel stamps `employees` while the
        account checked is `admin_users`, so that read stays separate;
      * on ANY error nothing is cached and the original per-check queries
        run (each still failing open exactly as before).
    """
    from utils import request_guard
    request_guard.clear()
    if not id_value or _PASSWORD_TABLES.get(table) != id_column:
        return
    sid = session.get("_sid")
    pwv = session.get("_pwv")
    same_pwv = bool(pwv) and len(pwv) == 3 and pwv[0] == table and pwv[1] == id_value
    try:
        with _db() as (cur, _conn):
            cur.execute(
                "SELECT (SELECT status FROM session_risk WHERE sid=%s), "  # nosec B608
                f"a.{id_column}, COALESCE(a.is_active, 1), a.password_changed_at, "
                f"{_employment_ended_sql('%s')} "
                f"FROM (SELECT 1) AS one LEFT JOIN {table} a ON a.{id_column}=%s",
                (sid, id_value, access_cutoff_date(), id_value))
            row = cur.fetchone()
    except Exception as exc:
        app_log.debug("guard-state prime failed (%s): %s", table, type(exc).__name__)
        return
    if not row:
        return
    risk, found, active, changed_at, ended = row
    state = {
        "sid": sid, "risk": risk,
        "acct": (table, id_column, id_value),
        "exists": found is not None, "active": bool(active) and not ended,
    }
    if same_pwv:
        state["pwv_key"] = (table, id_value)
        state["pwv"] = changed_at.isoformat() if (found is not None and changed_at) else ""
    request_guard.store(state)


def _reject_if_account_deactivated(table: str, id_column: str, id_value, login_endpoint: str):
    """Companion to _reject_if_compromised() above -- same return
    contract (a redirect Response to kill the request, or None to let it
    proceed). Kept as a separate function/DB round trip rather than
    folded into that one so a session-risk failure and an account-status
    failure stay independently diagnosable in the logs."""
    if not _account_still_active(table, id_column, id_value):
        log_security_event(
            "access.denied", "Session rejected: account deactivated or deleted since login",
            level="WARNING", identifier=id_value,
        )
        session.clear()
        return _reject(url_for(login_endpoint, locked="1"))
    return None


# Every guard below tags its wrapper with _hrz_auth_guard; functools.wraps
# copies it outward through limiter/other wrappers, so a test can verify
# every registered route is guarded (tests/test_route_auth_guards.py).
# ── Web session guards ────────────────────────────────────────────────────────
def admin_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if session.get("admin_logged_in") and session.get("employee_id"):
            session.pop("employee_id", None)
            session.pop("employee_name", None)
            session.pop("employee_role", None)
        if not session.get("admin_logged_in"):
            # employee_id present but no admin session = an authenticated
            # employee reaching for an admin-only route, not just an
            # anonymous visitor -- that's the signal worth a WARNING; a
            # plain anonymous hit is routine enough to log at INFO only.
            _level = "WARNING" if session.get("employee_id") else "INFO"
            log_security_event("access.denied", "Unauthenticated request to admin-only route",
                               level=_level, required="admin")
            return _reject(url_for("auth.admin_login"), "Session expired. Please log in again.")
        _prime_guard_state("admin_users", "username", session.get("admin_username"))
        _killed = _reject_if_compromised("auth.admin_login")
        if _killed:
            return _killed
        _killed = _reject_if_account_deactivated("admin_users", "username", session.get("admin_username"), "auth.admin_login")
        if _killed:
            return _killed
        _killed = _reject_if_password_changed("auth.admin_login")
        if _killed:
            return _killed
        _killed = _reject_if_billing_locked()
        if _killed:
            return _killed
        return f(*args, **kwargs)
    wrapper._hrz_auth_guard = "admin"  # read by tests/test_route_auth_guards.py
    return wrapper


def employee_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if session.get("admin_logged_in") and session.get("employee_id"):
            session.pop("employee_id", None)
            session.pop("employee_name", None)
            session.pop("employee_role", None)
            return _reject("/admin", "You're signed in as an admin in this browser. "
                                     "Sign out and sign in again as the employee to continue.", 409)
        if not session.get("employee_id"):
            log_security_event("access.denied", "Unauthenticated request to employee-only route",
                               level="INFO", required="employee")
            # There is no standalone "employee_login" endpoint anymore --
            # employee and admin credentials are both checked by the one
            # unified /login page. The literal "/employee_login" path this
            # used to redirect to 404s (dead route); auth.admin_login is
            # also what url_for(...) resolves to a build error for below.
            return _reject(url_for("auth.admin_login"))
        _prime_guard_state("employees", "employee_id", session.get("employee_id"))
        _killed = _reject_if_compromised("auth.admin_login")
        if _killed:
            return _killed
        _killed = _reject_if_account_deactivated("employees", "employee_id", session.get("employee_id"), "auth.admin_login")
        if _killed:
            return _killed
        _killed = _reject_if_password_changed("auth.admin_login")
        if _killed:
            return _killed
        # Prevent bypassing forced password change by navigating directly to portal
        from flask import request as _req
        if session.get("_fpc") and _req.endpoint not in ("auth.force_change_pin", "force_change_pin"):
            return _reject("/force_change_pin", "Please set a new password before continuing.", 403)
        return f(*args, **kwargs)
    wrapper._hrz_auth_guard = "employee"  # read by tests/test_route_auth_guards.py
    return wrapper


def any_user_required(f):
    """For routes open to BOTH an admin-side session and an employee
    session (shared downloads, own-photo, payslips, ...) that previously
    hand-rolled `if not admin and not employee: redirect` and so skipped
    every per-request check the real decorators do. Applies the same
    kill-switch, account-still-active and password-changed checks as
    admin_required/employee_required; per-resource ownership is still the
    route's job (enforce_ownership())."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        is_admin = bool(session.get("admin_logged_in"))
        if not is_admin and not session.get("employee_id"):
            log_security_event("access.denied", "Unauthenticated request to signed-in-only route",
                               level="INFO", required="any_user")
            if _is_ajax_request():
                return jsonify({"ok": False, "msg": "Session expired. Please log in again.",
                                "redirect": url_for("auth.admin_login")}), 401
            return redirect(url_for("auth.admin_login"))
        if is_admin:
            _prime_guard_state("admin_users", "username", session.get("admin_username"))
        else:
            _prime_guard_state("employees", "employee_id", session.get("employee_id"))
        _killed = _reject_if_compromised("auth.admin_login")
        if _killed:
            return _killed
        if is_admin:
            _killed = _reject_if_account_deactivated("admin_users", "username", session.get("admin_username"),
                                                     "auth.admin_login")
        else:
            _killed = _reject_if_account_deactivated("employees", "employee_id", session.get("employee_id"),
                                                     "auth.admin_login")
        if _killed:
            return _killed
        _killed = _reject_if_password_changed("auth.admin_login")
        if _killed:
            return _killed
        return f(*args, **kwargs)
    wrapper._hrz_auth_guard = "any_user"  # read by tests/test_route_auth_guards.py
    return wrapper


def session_account_ok() -> bool:
    """Non-redirecting form of any_user_required's checks, for JSON routes
    that accept a session OR a Bearer token and so can't use a decorator.
    True only for a signed-in session that isn't flagged compromised,
    whose account is still active, and whose password hasn't changed
    since login."""
    sid = session.get("_sid")
    if session.get("admin_logged_in"):
        _prime_guard_state("admin_users", "username", session.get("admin_username"))
    elif session.get("employee_id"):
        _prime_guard_state("employees", "employee_id", session.get("employee_id"))
    if sid and is_session_compromised(sid):
        return False
    if session.get("admin_logged_in"):
        if not _account_still_active("admin_users", "username", session.get("admin_username")):
            return False
    elif session.get("employee_id"):
        if not _account_still_active("employees", "employee_id", session.get("employee_id")):
            return False
    else:
        return False
    return not _password_changed_since_login()


def role_required(*allowed_roles):
    """Like admin_required, but also requires session['admin_role'] to be one
    of allowed_roles. admin_required alone only checks admin_logged_in, so it
    grants every admin-side role (admin/manager/soc_analyst) equally -- use
    this instead for routes that must stay admin-only (payroll mutation,
    employee deletion, credential resets, PII-bearing payslip views)."""
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            if not session.get("admin_logged_in"):
                log_security_event("access.denied", "Unauthenticated request to role-restricted route",
                                   level="INFO", required="|".join(allowed_roles))
                is_ajax = (
                    request.headers.get("X-Requested-With") == "XMLHttpRequest"
                    or request.headers.get("Accept", "").startswith("application/json")
                    or request.is_json
                )
                if is_ajax:
                    return jsonify({"ok": False, "msg": "Session expired. Please log in again.",
                                    "redirect": url_for("auth.admin_login")}), 401
                return redirect(url_for("auth.admin_login"))
            _prime_guard_state("admin_users", "username", session.get("admin_username"))
            _killed = _reject_if_compromised("auth.admin_login")
            if _killed:
                return _killed
            _killed = _reject_if_account_deactivated("admin_users", "username", session.get("admin_username"), "auth.admin_login")
            if _killed:
                return _killed
            _killed = _reject_if_password_changed("auth.admin_login")
            if _killed:
                return _killed
            user_role = session.get("admin_role", "admin")
            # A custom role (Settings -> Roles & Access) carries its base type
            # in admin_base_type; a gate for "hr"/"manager"/"admin" accepts a
            # custom role on that base type (e.g. "Senior HR" passes an "hr"
            # gate), while still honouring the exact role_key match and the
            # superadmin bypass.
            user_base = session.get("admin_base_type")
            if (user_role not in allowed_roles and user_base not in allowed_roles
                    and user_role != "superadmin"):
                log_security_event("access.denied", "Insufficient role for restricted route",
                                   level="ERROR", required="|".join(allowed_roles),
                                   actual_role=session.get("admin_role"),
                                   identifier=session.get("admin_username"))
                sid = session.get("_sid")
                if sid:
                    evaluate_session_risk(
                        sid, session.get("admin_username") or "unknown", "admin",
                        weight=25, event_type="access.denied",
                        reason="Repeated insufficient-role access attempts",
                    )
                is_ajax = (
                    request.headers.get("X-Requested-With") == "XMLHttpRequest"
                    or request.headers.get("Accept", "").startswith("application/json")
                    or request.is_json
                )
                if is_ajax:
                    return jsonify({"ok": False, "msg": "Insufficient permissions."}), 403
                # A normal page navigation: send them to their own dashboard with a
                # friendly notice rather than dumping raw JSON in the browser.
                from flask import flash as _flash
                from utils.helpers import tpath as _tpath
                _flash("You don't have access to that section.", "error")
                return redirect(_tpath("/admin"))
            _killed = _reject_if_billing_locked()
            if _killed:
                return _killed
            return f(*args, **kwargs)
        wrapper._hrz_auth_guard = "role"  # read by tests/test_route_auth_guards.py
        return wrapper
    return decorator


def require_access(module, action="view"):
    """Gate an admin-side route by the logged-in role's configured access to a
    feature `module` (Settings -> Roles & Access), at `action` level 'view' or
    'edit'. Layer it UNDER admin_required/role_required (which establish the
    admin session); this only adds the per-module check. The base admin role
    and superadmin always pass -- see utils.helpers.rbac.can_access()."""
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            if not session.get("admin_logged_in"):
                return redirect(url_for("auth.admin_login"))
            from utils.helpers.rbac import can_access  # lazy: avoids import cycle
            if not can_access(module, action):
                log_security_event("access.denied", "Insufficient module access for route",
                                   level="ERROR", required="%s:%s" % (module, action),
                                   actual_role=session.get("admin_role"),
                                   identifier=session.get("admin_username"))
                is_ajax = (
                    request.headers.get("X-Requested-With") == "XMLHttpRequest"
                    or request.headers.get("Accept", "").startswith("application/json")
                    or request.is_json
                )
                if is_ajax:
                    return jsonify({"ok": False, "msg": "Insufficient permissions."}), 403
                # A normal page request: send them back to their dashboard with a
                # friendly notice instead of raw JSON (the menu already hides what
                # they can't use; this only triggers on a typed/stale URL).
                from flask import flash as _flash
                from utils.helpers import tpath as _tpath
                _flash("You don't have access to that section.", "error")
                return redirect(_tpath("/admin"))
            return f(*args, **kwargs)
        wrapper._hrz_auth_guard = "module"
        return wrapper
    return decorator


# ── API Bearer token guards ───────────────────────────────────────────────────
# A token minted before the account's last password change/reset is dead,
# even if its row somehow survived the DELETE in record_password_change().
# Expects api_tokens aliased `t`. Checks both account tables because an
# HR/manager employee's admin-panel identity shares its id with the
# employees row whose password it actually logs in with. So is a token
# minted before the platform-wide "sign out everyone" cut-off
# (utils/session_cutoff.py).
_TOKEN_NOT_STALE_SQL = (
    "NOT EXISTS (SELECT 1 FROM admin_users pa WHERE pa.username=t.identity "
    "AND pa.password_changed_at > t.created_at) "
    "AND NOT EXISTS (SELECT 1 FROM employees pe WHERE pe.employee_id=t.identity "
    "AND pe.password_changed_at > t.created_at) "
    f"AND NOT {issued_before_cutoff_sql('t.created_at')}"  # nosec B608 -- fixed column name
)


def api_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            log_security_event("access.denied", "API request missing Bearer token",
                               level="INFO", required="admin_api")
            return jsonify({"ok": False, "msg": "Unauthorized"}), 401
        # Never log the token or its hash -- it's the literal credential /
        # DB lookup key, and logging it would hand anyone with log access
        # something they could use to fingerprint or replay-correlate it.
        token_hash = _hash_token(auth[7:])
        with _db() as (cursor, _conn):
            _purge_expired_tokens(cursor, _conn)
            cursor.execute(
                f"""
                SELECT t.identity, COALESCE(u.is_active, 1), COALESCE(t.mfa_verified, 0),
                       {_employment_ended_sql('t.identity')}
                FROM api_tokens t
                LEFT JOIN admin_users u ON u.username = t.identity
                WHERE t.token=%s AND t.token_type='admin' AND t.expires_at > NOW()
                  AND {_TOKEN_NOT_STALE_SQL}
                """,  # nosec B608 -- fixed module constants
                (access_cutoff_date(), token_hash)
            )
            row = cursor.fetchone()
        if not row:
            log_security_event("access.denied", "API request with invalid or expired admin token",
                               level="WARNING", required="admin_api")
            return jsonify({"ok": False, "msg": "Invalid or expired token"}), 401
        if row[3]:
            # An HR/manager employee past their last working day: signed
            # out (401), so the app drops the session.
            log_security_event("access.denied", "API request after the account's last working day",
                               level="WARNING", required="admin_api", identifier=row[0])
            return jsonify({"ok": False, "access_ended": True,
                            "msg": "Your access ended after your last working day."}), 401
        _flask_g.api_token_mfa_verified = bool(row[2])
        # Re-checked on every request (not just at login) so that
        # deactivating an account revokes its existing tokens immediately,
        # instead of leaving them valid until natural expiry.
        if not row[1]:
            log_security_event("access.denied", "API request from deactivated admin account",
                               level="WARNING", required="admin_api", identifier=row[0])
            return jsonify({"ok": False, "msg": "This account has been deactivated. Contact your administrator."}), 403
        _flask_g.api_user = row[0]
        _killed = _reject_if_billing_locked(api=True)
        if _killed:
            return _killed
        return f(*args, **kwargs)
    wrapper._hrz_auth_guard = "admin_api"  # read by tests/test_route_auth_guards.py
    return wrapper


def api_role_required(*allowed_roles):
    """Session-based role_required's counterpart for Bearer-token API routes.

    api_required alone only proves the token is valid -- every admin API
    token is treated as equally privileged regardless of the issuing
    admin's actual role, so a manager's or soc_analyst's token gets the
    same bulk salary/PII data an admin's token would. Must sit UNDER
    @api_required (i.e. @api_required above, this decorator below) so
    _flask_g.api_user is already set by the time this runs.
    """
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            username = getattr(_flask_g, "api_user", None)
            with _db() as (cursor, _conn):
                cursor.execute("SELECT COALESCE(role,'admin') FROM admin_users WHERE username=%s", (username,))
                row = cursor.fetchone()
            actual_role = row[0] if row else None
            if actual_role not in allowed_roles:
                log_security_event(
                    "access.denied", "API token's role insufficient for restricted endpoint",
                    level="ERROR", required="|".join(allowed_roles),
                    actual_role=actual_role, identifier=username,
                )
                return jsonify({"ok": False, "msg": "Insufficient permissions."}), 403
            return f(*args, **kwargs)
        wrapper._hrz_auth_guard = "admin_api_role"  # read by tests/test_route_auth_guards.py
        return wrapper
    return decorator


def api_require_access(module, action="view"):
    """require_access's counterpart for Bearer-token admin API routes: the
    token owner's role must have ``module`` at ``action`` level in Settings ->
    Roles & Access. Sits UNDER @api_required (which sets g.api_user).

    Security review 2026-11-20: the API twins of the web routes checked only
    that the token was valid, so any custom role's token (e.g. one with only
    announcements access) could add employees, approve leave or read pay."""
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            from utils.helpers import admin_actor
            from utils.helpers.rbac import can_access
            username, role = admin_actor()
            if not role or not can_access(module, action, role=role):
                log_security_event("access.denied", "API token's role lacks module access",
                                   level="ERROR", required="%s:%s" % (module, action),
                                   actual_role=role, identifier=username)
                return jsonify({"ok": False, "msg": "Insufficient permissions."}), 403
            return f(*args, **kwargs)
        wrapper._hrz_auth_guard = "admin_api_module"  # read by tests/test_route_auth_guards.py
        return wrapper
    return decorator


def api_refuse_roles(*roles):
    """Deny an admin API route to specific admin-side roles, even when the role
    would otherwise hold the module access the route requires. For a function
    that is not in a role's remit and a route that is not scoped for it: the
    documents API is an HR/admin function and is not manager-scoped, so a
    manager -- who does carry 'employees' access -- must not reach it (it would
    otherwise list every employee's documents). Layer this with
    api_require_access; sits UNDER @api_required (which sets g.api_user)."""
    refused = set(roles)

    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            from utils.helpers import admin_actor
            username, role = admin_actor()
            if role in refused:
                log_security_event("access.denied", "API token's role is not allowed on this route",
                                   level="ERROR", actual_role=role, identifier=username)
                return jsonify({"ok": False, "msg": "Insufficient permissions."}), 403
            return f(*args, **kwargs)
        wrapper._hrz_auth_guard = "admin_api_refuse_roles"  # read by tests/test_route_auth_guards.py
        return wrapper
    return decorator


def _owner_token_as_own_employee(cursor, token_hash):
    """The owner admin's Bearer token standing in for its own employee
    profile (utils/own_profile.py), which is how the app's "Me" tab checks
    in without a second login. Makes api_required's checks on the admin
    token (unexpired, not stale, account active); only the owner role maps,
    and only to an active linked employee. Returns (employee_id,
    employment_ended, owner username) -- employee_api_required's own query
    gives the first two -- or None."""
    from utils.own_profile import OWNER_ROLE, linked_employee_id
    cursor.execute(
        "SELECT t.identity FROM api_tokens t JOIN admin_users u ON u.username = t.identity "
        "WHERE t.token=%s AND t.token_type='admin' AND t.expires_at > NOW() "
        "AND COALESCE(u.is_active, 1) = 1 AND COALESCE(u.role, 'admin') = %s "
        f"AND {_TOKEN_NOT_STALE_SQL}",  # nosec B608 -- fixed module constant
        (token_hash, OWNER_ROLE)
    )
    row = cursor.fetchone()
    emp_id = linked_employee_id(cursor, row[0]) if row else None
    if not emp_id:
        return None
    cursor.execute(f"SELECT {_employment_ended_sql('%s')}", (emp_id, access_cutoff_date()))  # nosec B608
    return emp_id, cursor.fetchone()[0], row[0]


def employee_api_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            log_security_event("access.denied", "API request missing Bearer token",
                               level="INFO", required="employee_api")
            return jsonify({"ok": False, "msg": "Unauthorized"}), 401
        token_hash = _hash_token(auth[7:])
        with _db() as (cursor, _conn):
            _purge_expired_tokens(cursor, _conn)
            cursor.execute(
                f"SELECT t.identity, {_employment_ended_sql('t.identity')} FROM api_tokens t "
                "WHERE t.token=%s AND t.token_type='employee' "
                f"AND t.expires_at > NOW() AND {_TOKEN_NOT_STALE_SQL}",  # nosec B608 -- fixed module constants
                (access_cutoff_date(), token_hash)
            )
            row = cursor.fetchone()
            if not row:
                row = _owner_token_as_own_employee(cursor, token_hash)
        if not row:
            log_security_event("access.denied", "API request with invalid or expired employee token",
                               level="WARNING", required="employee_api")
            return jsonify({"ok": False, "msg": "Invalid or expired token"}), 401
        if row[1]:
            # Past the last working day: signed out (401), so the app drops the session.
            log_security_event("access.denied", "API request after the employee's last working day",
                               level="WARNING", required="employee_api", identifier=row[0])
            return jsonify({"ok": False, "access_ended": True,
                            "msg": "Your access ended after your last working day."}), 401
        _flask_g.api_emp_id = row[0]
        # The login the token was issued on, (table, id): the employee's own,
        # or the owner admin's for its linked profile. A bank change asks
        # for that login's password (utils/bank_change.py).
        _flask_g.api_signed_in_as = ("admin_users", row[2]) if len(row) > 2 else ("employees", row[0])
        return f(*args, **kwargs)
    wrapper._hrz_auth_guard = "employee_api"  # read by tests/test_route_auth_guards.py
    return wrapper


_BEARER_TOKEN_TYPES = ("admin", "employee")


def _live_bearer_identity(token_types):
    """(identity, token_type) for the request's Bearer token if it is live,
    else None.

    Live means what api_required/employee_api_required check on every
    request: the token exists with one of ``token_types``, is unexpired, was
    issued after the account's last password change, the account is still
    active (is_active, a missing account row counting as active exactly like
    api_required's LEFT JOIN), and the person's employment has not ended.
    The is_active part dates from security audit P2: before it, a
    deactivated admin's unexpired token still passed.
    """
    token_types = tuple(t for t in token_types if t in _BEARER_TOKEN_TYPES)
    auth = request.headers.get("Authorization", "")
    if not token_types or not auth.startswith("Bearer "):
        return None
    token_hash = _hash_token(auth[7:])
    type_placeholders = ",".join(["%s"] * len(token_types))
    with _db() as (cursor, _conn):
        cursor.execute(
            "SELECT t.identity, t.token_type FROM api_tokens t "
            "LEFT JOIN admin_users u ON t.token_type='admin' AND u.username=t.identity "
            "LEFT JOIN employees e ON t.token_type='employee' AND e.employee_id=t.identity "
            f"WHERE t.token=%s AND t.token_type IN ({type_placeholders}) "
            f"AND t.expires_at > NOW() AND {_TOKEN_NOT_STALE_SQL} "
            "AND COALESCE(CASE WHEN t.token_type='admin' THEN u.is_active ELSE e.is_active END, 1) = 1 "
            f"AND NOT {_employment_ended_sql('t.identity')}",  # nosec B608 -- fixed module constants and %s placeholders only
            (token_hash, *token_types, access_cutoff_date())
        )
        row = cursor.fetchone()
    return (row[0], row[1]) if row else None


def session_or_bearer_required(session_kinds=("admin", "employee"), token_types=("admin", "employee"),
                               msg="Unauthorized"):
    """The one guard for JSON routes that both the website (session cookie)
    and the mobile app (Bearer token) call.

    Security audit P2 (2026-11-20). These routes used to check auth inline,
    each in its own way, and the inline checks drifted: /api/breaks accepted
    any open session without the per-request account checks, so a session
    the kill switch had flagged, or whose account had been deactivated,
    kept working there.

    A session counts only if it is one of ``session_kinds`` ("admin" for an
    admin-side session, "employee" for an employee session) and passes
    session_account_ok(): not flagged by the kill switch, account still
    active, password unchanged since login. Otherwise a Bearer token of one
    of ``token_types`` must be live (_live_bearer_identity). Anything else
    gets a JSON 401 with ``msg``.

    On success the route can read
      g.auth_identity  employee_id or admin username,
      g.auth_kind      "admin" or "employee",
      g.auth_via       "session" or "bearer".
    For an admin-side session that also carries an employee_id (an HR
    employee using the admin panel), the admin side wins when "admin" is
    allowed, as the routes' inline checks did.
    """
    session_kinds = tuple(session_kinds)
    token_types = tuple(token_types)

    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            identity = kind = via = None
            is_admin = bool(session.get("admin_logged_in"))
            session_emp = session.get("employee_id")
            if is_admin and "admin" in session_kinds:
                candidate = ("admin", session.get("admin_username") or "admin")
            elif session_emp and "employee" in session_kinds:
                candidate = ("employee", session_emp)
            else:
                candidate = None
            if candidate:
                if session_account_ok():
                    kind, identity = candidate
                    via = "session"
                else:
                    log_security_event(
                        "access.denied", "Session refused: flagged, deactivated or password changed since login",
                        level="WARNING", identifier=candidate[1], required="session_or_bearer")
            if identity is None:
                hit = _live_bearer_identity(token_types)
                if hit:
                    identity, kind = hit
                    via = "bearer"
            if identity is None:
                log_security_event("access.denied", "Request without a valid session or Bearer token",
                                   level="INFO", required="session_or_bearer")
                return jsonify({"ok": False, "msg": msg}), 401
            _flask_g.auth_identity = identity
            _flask_g.auth_kind = kind
            _flask_g.auth_via = via
            if via == "bearer" and kind == "admin":
                # Same as api_required, so the role/team-scope helpers
                # (utils.helpers.admin_actor) see the token's owner.
                _flask_g.api_user = identity
            elif via == "bearer":
                _flask_g.api_emp_id = identity
            return f(*args, **kwargs)
        wrapper._hrz_auth_guard = "session_or_bearer"  # read by tests/test_route_auth_guards.py
        return wrapper
    return decorator


# ── Email Settings 2FA step-up gate ───────────────────────────────────────────
# Same time.time()-in-session idiom as the WebAuthn fingerprint window
# (utils/webauthn_utils.py:_WA_FP_VERIFY_WINDOW_SEC), but NOT single-use/popped
# -- this gate needs to stay valid across several requests (view, edit, reveal
# password) within the window, and the window is refreshed on every authorized
# request so it reads as "15 minutes of inactivity", matching the requirement,
# rather than a fixed 15 minutes from the moment the code was entered.
EMAIL_2FA_WINDOW_SEC = 15 * 60


def email_settings_step_up_valid() -> bool:
    ts = session.get("email_2fa_verified_at", 0)
    return bool(ts) and (time.time() - ts) <= EMAIL_2FA_WINDOW_SEC


def email_settings_step_up_refresh():
    session["email_2fa_verified_at"] = time.time()


def email_settings_step_up_clear():
    session.pop("email_2fa_verified_at", None)


# ── Payout Settings step-up gate ──────────────────────────────────────────────
# Deliberately a SEPARATE gate/session key from Email Settings above, not a
# reuse of it -- bank details are the company's own source-of-funds account
# and the approval step actually authorizes money movement, so completing
# step-up for one sensitive area must not silently unlock the other. Same
# time.time()-in-session window pattern otherwise.
PAYOUT_2FA_WINDOW_SEC = 15 * 60


def payout_settings_step_up_valid() -> bool:
    ts = session.get("payout_2fa_verified_at", 0)
    return bool(ts) and (time.time() - ts) <= PAYOUT_2FA_WINDOW_SEC


def payout_settings_step_up_refresh():
    session["payout_2fa_verified_at"] = time.time()


def payout_settings_step_up_clear():
    session.pop("payout_2fa_verified_at", None)


def require_payout_2fa(f):
    """Gate for Payout Settings routes (company bank details, and approving
    a disbursement run -- i.e. authorizing real money movement) behind a
    recent TOTP step-up. On by default, like REQUIRE_EMAIL_2FA: set
    REQUIRE_PAYOUT_2FA=false in .env only for a deliberate reason. The flag
    used to be read here but never loaded from .env (app_setup/security.py),
    so the gate was always off whatever .env said (security review
    2026-12-15). The Approve & Send form is a plain form post: without a
    step-up it goes back to Settings with a message instead of a JSON 403."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not current_app.config.get("REQUIRE_PAYOUT_2FA", True):
            return f(*args, **kwargs)
        if not payout_settings_step_up_valid():
            log_security_event(
                "access.denied", "Payout Settings accessed without a valid 2FA step-up",
                level="WARNING", identifier=session.get("admin_username"),
            )
            if "/api/" not in request.path:
                from flask import flash
                from utils.helpers import tpath
                flash("Unlock Payout Settings with your authenticator code first, then approve the run.", "error")
                return redirect(tpath("/settings?tab=payroll"))
            return jsonify({"ok": False, "msg": "2FA verification required"}), 403
        return f(*args, **kwargs)
    return wrapper


# HR accounts (created/managed via blueprints/admin_views.py's /hr_accounts
# page) log in through the same general /login as admin -- but
# role_required("admin") elsewhere still scopes them to employees/
# attendance/leave/onboarding/performance/tickets/documents, away from
# tenant/system settings, company management, and analytics that a full
# admin session carries.
HR_ROLE = "hr"

# Manager accounts have no standalone creation UI (unlike HR's /hr_accounts):
# one comes to exist only by assigning an employee a manager-based role in
# Settings -> Roles & Access (blueprints/auth.py's _finish_employee_login;
# utils/helpers/rbac.py's assign_employee_role). What a manager can reach is
# that role's Roles & Access grid -- the built-in 'manager' role is seeded by
# migrations/column_migrations.py's ensure_legacy_role -- limited to their own
# team (utils/helpers/scoping.py), and enforced per route by @require_access /
# @api_require_access through rbac.can_access(). There is no separate
# manager-only hook.
MANAGER_ROLE = "manager"


# ── Security Settings hub step-up gate ────────────────────────────────────────
# Same time.time()-in-session step-up pattern as Email Settings, guarding the
# consolidated "Security" tab in Settings (session timeout, audit log, MFA
# status, security posture -- all in one place, per the row-wise hub
# requirement).
#
# This one has NO role restriction -- every admin can open this hub with just
# their own TOTP code.


def security_settings_step_up_clear():
    session.pop("security_settings_2fa_verified_at", None)


def require_email_2fa(f):
    """Gate for Email Settings routes (SMTP config, including a
    reveal-plaintext-password action) behind a recent TOTP step-up --
    see email_settings_step_up_valid() above. On by default (same as the
    three MANDATORY_*_MFA flags in app.py) -- set REQUIRE_EMAIL_2FA=false in
    .env, or app.config["REQUIRE_EMAIL_2FA"]=False in tests, to turn this
    step-up off."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not current_app.config["REQUIRE_EMAIL_2FA"]:
            return f(*args, **kwargs)
        if not email_settings_step_up_valid():
            log_security_event(
                "access.denied", "Email Settings accessed without a valid 2FA step-up",
                level="WARNING", identifier=session.get("admin_username"),
            )
            return jsonify({"ok": False, "msg": "2FA verification required"}), 403
        return f(*args, **kwargs)
    return wrapper


# ── Object-level authorization (BOLA/IDOR guard) ──────────────────────────────
def enforce_ownership(resource_owner_id, resource_type, resource_id=None):
    """Check whether the current session may access a resource it doesn't own.

    Centralizes the ownership idiom that already existed hand-rolled in
    payroll.py (view_payslip) and documents.py (download_document): admin
    bypass, else the session's own employee_id must equal the resource's
    owning employee_id. Call this AFTER fetching the row (you need to know
    who owns it), not as a pre-request decorator -- most resources here are
    looked up by an opaque row id (document id, payslip period), not by an
    id that itself encodes the owner.

    Every denial logs at ERROR, which utils/alerts.py turns into a real-time
    webhook alert (extensions.py:log_security_event) -- a BOLA probe is never
    silently swallowed, regardless of which route calls this.

    Returns True if access is allowed, False if it should be denied (caller
    decides the response -- redirect, flash, 403 JSON, etc., to match its
    existing route style).
    """
    if session.get("admin_logged_in"):
        return True
    requester = session.get("employee_id")
    if requester and requester == resource_owner_id:
        return True
    log_security_event(
        "access.denied", f"Attempted cross-employee access to {resource_type}",
        level="ERROR", identifier=requester or "anonymous",
        resource_type=resource_type, resource_id=resource_id,
        requested_owner=resource_owner_id,
    )
    return False
