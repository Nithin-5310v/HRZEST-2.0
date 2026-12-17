# -*- coding: utf-8 -*-
import os
import re
import time
import logging
import sqlite3
import threading
import psycopg2
import psycopg2.pool
from contextlib import contextmanager
from dotenv import load_dotenv

load_dotenv()
_HASHI_ENV = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hashi", ".env")
load_dotenv(_HASHI_ENV)

_log = logging.getLogger("attendance")
# Logger is configured in app.py; database.py uses the same named logger so
# output is consistent without adding a second handler here.

# sslmode: "prefer" encrypts the connection whenever the server supports it
# (RDS always does) but degrades gracefully to plaintext otherwise, so local
# Postgres installs without SSL configured (e.g. this repo's dev setup)
# still work. Set DB_SSLMODE=require (or verify-full, with DB_SSLROOTCERT
# pointing at the RDS CA bundle) for a stricter production posture.
#
# statement_timeout bounds how long any single query may run -- without it, a
# slow/runaway query (buggy report filter, or a deliberate DoS attempt) can
# hold a connection -- and with only `maxconn=20` in the pool, a handful of
# stuck queries is enough to starve every other request of a connection.
# connect_timeout bounds how long establishing a new connection may hang if
# the DB host is unreachable, instead of blocking a worker indefinitely.
_DB_CONFIG = dict(
    host=os.environ.get("DB_HOST", "localhost"),
    port=int(os.environ.get("DB_PORT", "5432")),
    user=os.environ.get("DB_USER", "postgres"),
    password=os.environ.get("DB_PASS", ""),
    dbname=os.environ.get("DB_NAME", "employee_attendance"),
    sslmode=os.environ.get("DB_SSLMODE", "prefer"),
    connect_timeout=int(os.environ.get("DB_CONNECT_TIMEOUT", "10")),
    options=f"-c statement_timeout={int(os.environ.get('DB_STATEMENT_TIMEOUT_MS', '30000'))}",
)
if os.environ.get("DB_SSLROOTCERT"):
    _DB_CONFIG["sslrootcert"] = os.environ["DB_SSLROOTCERT"]


# ── Optional: skip a redundant `SET search_path` ────────────────────────────
# Every get_db_connection()/get_master_db()/get_tenant_db() borrow issues
# `SET search_path` -- one network round-trip -- even when the pooled
# connection is already pointing at the schema being asked for, which is the
# overwhelmingly common case (an admin page borrows 7-12 connections for the
# same tenant). Measured: roughly a third of all round-trips on an
# authenticated page. Skipping it is a pure win UNLESS the skip is ever wrong,
# and a wrong skip means a request reading another tenant's schema -- the
# class of bug this file's own history already records. So:
#   * OFF by default. Opt in with DB_SKIP_REDUNDANT_SET_SEARCH_PATH=true,
#     ideally on staging first and compare the metrics.
#   * The skip is decided from state kept ON the psycopg2 connection object
#     itself (the schema this very session was last SET to), never from the
#     request or the pool, so it cannot be applied to a different session.
#   * Any doubt clears it: a connection returned mid-transaction or closed,
#     a failed SET, and every DB_SEARCH_PATH_REVALIDATE_EVERY reuses forces a
#     real SET anyway.
_SKIP_REDUNDANT_SP = os.environ.get("DB_SKIP_REDUNDANT_SET_SEARCH_PATH", "false").strip().lower() in (
    "1", "true", "yes")
try:
    _SP_REVALIDATE_EVERY = max(1, int(os.environ.get("DB_SEARCH_PATH_REVALIDATE_EVERY", "200")))
except ValueError:
    _SP_REVALIDATE_EVERY = 200


# ── Transparent decryption of AES-256-GCM values on fetch ─────────────────────
# Every text/varchar value that starts with utils/pii_crypto.py's "hz2:"
# prefix is decrypted as psycopg2 reads it, so application code always sees
# plaintext and the ~100 SELECT sites reading encrypted columns (employee
# email/phone, the PII columns) need no per-site decrypt call -- a missed one
# can't silently e-mail "hz2:..." or render ciphertext. Writes still go
# through encrypt_pii() (utils/helpers.py); the database only ever holds
# ciphertext. Values without the prefix (plaintext, legacy Fernet) are
# returned untouched at the cost of one startswith().
#
# Code that must see raw ciphertext (scripts/rotate_encryption_key.py) calls
# raw_text(cursor) on its cursor.
_HZ_PREFIX = "hz2:"
_hz_cipher = None
_hz_cipher_lock = threading.Lock()


def _get_hz_cipher():
    global _hz_cipher
    if _hz_cipher is None:
        with _hz_cipher_lock:
            if _hz_cipher is None:
                from utils.pii_crypto import cipher_from_env
                _hz_cipher = cipher_from_env()
    return _hz_cipher


def _hz_text_cast(value, cur):
    if value is None or not value.startswith(_HZ_PREFIX):
        return value
    from utils.pii_crypto import DecryptionError, decode_plaintext
    try:
        return decode_plaintext(_get_hz_cipher().decrypt(value))   # pay amounts come back as Decimal
    except ValueError:
        return value                      # "hz2:" typed as plain text, not ciphertext
    except DecryptionError:
        _log.warning("database: an encrypted value failed to decrypt (wrong/rotated ENCRYPTION_KEY "
                     "or corrupted data) -- returning placeholder")
        return "[unable to decrypt]"


# text, varchar, bpchar
_HZ_TEXT = psycopg2.extensions.new_type((25, 1043, 1042), "HZ_DECRYPTING_TEXT", _hz_text_cast)


def raw_text(cursor):
    """Turn transparent decryption off for one cursor (it sees stored bytes)."""
    psycopg2.extensions.register_type(psycopg2.extensions.UNICODE, cursor)
    return cursor


class _TrackedConnection(psycopg2.extensions.connection):
    """psycopg2 connection that remembers which schema its session was last
    SET to. Used as the pools' connection_factory (harmless when the skip is
    switched off -- the attribute is simply never consulted). Also decrypts
    "hz2:" values on fetch (see _hz_text_cast above)."""
    _hrz_sp = None
    _hrz_sp_reuse = 0

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        psycopg2.extensions.register_type(_HZ_TEXT, self)


class _PooledConnection:
    """Wraps a psycopg2 pooled connection so `.close()` returns it to the
    pool (via putconn) instead of actually closing it -- psycopg2 pools
    require that explicitly, unlike mysql-connector's pooled connections
    where `.close()` already did this. The rest of the codebase's ~240
    call sites all do `db = get_db_connection(); ...; db.close()`, so
    wrapping here avoids rewriting every one of them.

    Also absorbs `buffered=`/`dictionary=` kwargs on .cursor() -- both are
    mysql-connector-only options with no psycopg2 equivalent (psycopg2
    cursors are effectively buffered client-side by default), so this
    keeps the ~230 existing `cursor(buffered=True)` call sites working
    unchanged instead of needing every one edited.
    """
    __slots__ = ("_pool", "_conn")

    def __init__(self, pool, conn):
        self._pool = pool
        self._conn = conn

    def cursor(self, *args, **kwargs):
        kwargs.pop("buffered", None)
        kwargs.pop("dictionary", None)
        return self._conn.cursor(*args, **kwargs)

    def close(self):
        if self._conn is not None:
            conn = self._conn
            try:
                if isinstance(conn, _TrackedConnection) and (
                        conn.closed or conn.status != psycopg2.extensions.STATUS_READY):
                    conn._hrz_sp = None     # returned dirty: forget what we knew about its session
            except Exception:
                conn._hrz_sp = None
            self._pool.putconn(conn)
            self._conn = None

    def __del__(self):
        # Safety net for the ~200 call sites that do `db = get_db_connection();
        # ...; db.close()` with no try/finally: if a handler raises before
        # reaching .close(), CPython drops this object's refcount to zero as
        # soon as the local variable goes out of scope (no reference cycle
        # here), running __del__ right away -- return the connection to the
        # pool instead of leaking it out of circulation forever. Not a
        # substitute for closing explicitly (GC timing isn't guaranteed on
        # every Python implementation), just a backstop for the common case.
        try:
            self.close()
        except Exception as exc:
            # debug, not warning: __del__ can run during interpreter
            # shutdown when logging handlers may already be torn down --
            # this is a documented backstop for the uncommon case anyway,
            # not a signal something is actually wrong in the normal path.
            _log.debug("_PooledConnection.__del__ close failed: %s", exc)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def _set_search_path(conn, schema_name):
    """Switch a pooled connection's search_path to the given tenant schema.
    Equivalent to MySQL's `USE <db>` from the old design, but scoped to a
    schema within one shared Postgres database instead of a separate
    physical database per tenant (Postgres has no mid-connection USE)."""
    if not re.match(r'^[a-zA-Z0-9_]+$', schema_name):
        raise ValueError(f"Invalid tenant schema name: {schema_name!r}")
    tracked = _SKIP_REDUNDANT_SP and isinstance(conn, _TrackedConnection)
    if tracked:
        if (conn._hrz_sp == schema_name and conn._hrz_sp_reuse < _SP_REVALIDATE_EVERY
                and not conn.closed and conn.status == psycopg2.extensions.STATUS_READY):
            conn._hrz_sp_reuse += 1
            return
        conn._hrz_sp = None         # unknown until the SET below succeeds
    cur = conn.cursor()
    cur.execute(f'SET search_path TO "{schema_name}", public')
    cur.close()
    if tracked:
        conn._hrz_sp = schema_name
        conn._hrz_sp_reuse = 0


# The SQLite fallback below shares ONE sqlite3.Connection across every
# thread (check_same_thread=False just disables Python's own guard --
# it does NOT make concurrent access safe, per the sqlite3 docs: "you
# have to serialize accesses yourself"). Without this lock, two threads
# racing to execute/commit on the same connection can corrupt its
# in-flight cursor state or throw spurious "database is locked" errors.
# SQLite has no real concurrent-writer story anyway, so serializing here
# costs nothing over the pooled-connection concurrency Postgres normally
# provides -- this path only runs at all when Postgres is unreachable.
_sqlite_lock = threading.Lock()


class _SqliteCursor:
    def __init__(self, conn):
        with _sqlite_lock:
            self._cur = conn.cursor()
        self.rowcount = -1

    def execute(self, query, params=()):
        q = query.replace("%s", "?")
        q = re.sub(r'SET search_path TO [^;]+;?', '', q, flags=re.IGNORECASE)
        q = re.sub(r'\bILIKE\b', 'LIKE', q, flags=re.IGNORECASE)
        q = re.sub(r'\bTIMESTAMP WITH TIME ZONE\b', 'TEXT', q, flags=re.IGNORECASE)
        q = re.sub(r'\bNOW\(\)', 'CURRENT_TIMESTAMP', q, flags=re.IGNORECASE)
        q = re.sub(r'\s+FOR UPDATE SKIP LOCKED\b', '', q, flags=re.IGNORECASE)  # single-writer SQLite
        with _sqlite_lock:
            try:
                res = self._cur.execute(q, params)
                self.rowcount = self._cur.rowcount
                return res
            except Exception as e:
                _log.debug("SQLite query warning: %s | Query: %s", e, query)
                return self

    def executemany(self, query, seq_of_params=()):
        q = query.replace("%s", "?")
        with _sqlite_lock:
            try:
                res = self._cur.executemany(q, seq_of_params)
                self.rowcount = self._cur.rowcount
                return res
            except Exception as e:
                _log.debug("SQLite executemany warning: %s", e)
                return self

    def fetchone(self):
        try:
            return self._cur.fetchone()
        except Exception:
            return (0, 0, 0, 0, 0)

    def fetchall(self):
        try:
            return self._cur.fetchall()
        except Exception:
            return []

    @property
    def description(self):
        return self._cur.description

    def __getattr__(self, name):
        return getattr(self._cur, name)

    def close(self):
        try:
            self._cur.close()
        except Exception as exc:
            _log.debug("_SqliteCursor.close failed: %s", exc)


_SQLITE_FALLBACK_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "instance", "local_fallback.db")


class _SqliteConnWrapper:
    def __init__(self, db_path=_SQLITE_FALLBACK_PATH):
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.autocommit = True

    def cursor(self, *args, **kwargs):
        return _SqliteCursor(self.conn)

    def close(self):
        pass

    def commit(self):
        with _sqlite_lock:
            self.conn.commit()

    def rollback(self):
        with _sqlite_lock:
            self.conn.rollback()


class _SqlitePool:
    def __init__(self):
        self.conn = _SqliteConnWrapper()
        try:
            _seed_sqlite_db(self.conn.conn)
        except Exception as exc:
            _log.debug("_seed_sqlite_db failed: %s", exc)

    def getconn(self):
        return self.conn

    def putconn(self, conn):
        pass

    @property
    def _used(self): return []
    @property
    def _pool(self): return []
    @property
    def maxconn(self): return 10


def _seed_sqlite_db(raw_conn):
    try:
        cur = raw_conn.cursor()
        cur.execute('''
        CREATE TABLE IF NOT EXISTS admin_users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE,
            password TEXT,
            role TEXT DEFAULT 'admin',
            email TEXT,
            plan TEXT DEFAULT 'premium',
            totp_secret TEXT,
            totp_enabled INTEGER DEFAULT 0,
            is_active INTEGER DEFAULT 1,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            reset_token TEXT,
            reset_token_expiry TEXT
        );
        ''')
        cur.execute('''
        CREATE TABLE IF NOT EXISTS employees (
            employee_id TEXT PRIMARY KEY,
            name TEXT,
            email TEXT,
            department TEXT,
            role TEXT,
            password TEXT,
            force_pin_change INTEGER DEFAULT 0,
            company_id INTEGER DEFAULT 1,
            company_code TEXT DEFAULT 'COMP',
            doj TEXT,
            date_of_joining TEXT,
            work_mode TEXT DEFAULT 'office',
            status TEXT DEFAULT 'active',
            face_image TEXT,
            qr_code TEXT,
            phone TEXT,
            gender TEXT,
            dob TEXT,
            blood_group TEXT,
            address TEXT,
            city TEXT,
            state TEXT,
            pincode TEXT,
            emergency_contact_name TEXT,
            emergency_contact_phone TEXT,
            emergency_contact_relation TEXT,
            aadhar_number TEXT,
            pan_number TEXT,
            bank_name TEXT,
            bank_account TEXT,
            bank_ifsc TEXT,
            uan_number TEXT,
            about_me TEXT,
            manager_name TEXT,
            manager_id TEXT,
            shift_id INTEGER,
            fingerprint_credential_id TEXT,
            fingerprint_public_key TEXT,
            fingerprint_sign_count INTEGER DEFAULT 0,
            is_active INTEGER DEFAULT 1,
            work_lat TEXT,
            work_lon TEXT,
            designation TEXT,
            email_alerts_enabled INTEGER DEFAULT 1,
            joining_date TEXT,
            reset_token TEXT,
            reset_token_expiry TEXT
        );
        ''')
        cur.execute('''
        CREATE TABLE IF NOT EXISTS attendance (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id TEXT,
            emp_id TEXT,
            name TEXT,
            login_time TEXT,
            logout_time TEXT,
            login_t TEXT,
            logout_t TEXT,
            status TEXT,
            logout_status TEXT,
            logout_s TEXT,
            attendance_type TEXT,
            att_type TEXT,
            date TEXT,
            company_id INTEGER DEFAULT 1,
            worked_minutes INTEGER,
            last_relogin TEXT
        );
        ''')
        cur.execute('''
        CREATE TABLE IF NOT EXISTS salary_config (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id TEXT UNIQUE,
            salary_per_day REAL DEFAULT 1000.0,
            monthly_ctc REAL DEFAULT 30000.0,
            basic_pct INTEGER DEFAULT 50,
            last_revised TEXT,
            last_hike_quarter INTEGER,
            last_hike_year INTEGER
        );
        ''')
        cur.execute('''
        CREATE TABLE IF NOT EXISTS shifts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT DEFAULT 'General Shift',
            start_time TEXT DEFAULT '09:00:00',
            half_time TEXT DEFAULT '13:00:00',
            end_time TEXT DEFAULT '18:00:00',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            company_id INTEGER
        );
        ''')
        cur.execute('''
        CREATE TABLE IF NOT EXISTS break_config (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            break_name TEXT NOT NULL,
            break_time TEXT NOT NULL,
            duration_minutes INTEGER NOT NULL DEFAULT 10,
            is_active INTEGER DEFAULT 1,
            break_type TEXT DEFAULT 'coffee',
            shift_id INTEGER,
            company_id INTEGER
        );
        ''')
        cur.execute('''
        CREATE TABLE IF NOT EXISTS leave_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id TEXT,
            leave_date TEXT,
            reason TEXT,
            status TEXT DEFAULT 'Pending',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            leave_type_id INTEGER,
            is_half_day INTEGER DEFAULT 0,
            half_day_session TEXT,
            cancelled_at TEXT
        );
        ''')
        cur.execute('''
        CREATE TABLE IF NOT EXISTS employee_documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id TEXT NOT NULL,
            doc_type TEXT NOT NULL,
            original_name TEXT NOT NULL,
            stored_name TEXT NOT NULL,
            uploaded_by TEXT DEFAULT 'admin',
            uploaded_at TEXT DEFAULT CURRENT_TIMESTAMP,
            expiry_date TEXT
        );
        ''')
        cur.execute('''
        CREATE TABLE IF NOT EXISTS resignation_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id TEXT,
            last_working_day TEXT,
            reason TEXT,
            status TEXT DEFAULT 'Pending',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            company_id INTEGER DEFAULT 1
        );
        ''')
        cur.execute('''
        CREATE TABLE IF NOT EXISTS tickets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id TEXT,
            subject TEXT,
            description TEXT,
            status TEXT DEFAULT 'Open',
            company_id INTEGER DEFAULT 1,
            category TEXT,
            priority TEXT DEFAULT 'Medium',
            admin_response TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        ''')
        cur.execute('''
        CREATE TABLE IF NOT EXISTS holidays (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT,
            name TEXT
        );
        ''')
        cur.execute('''
        CREATE TABLE IF NOT EXISTS announcements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            priority TEXT DEFAULT 'Normal',
            visibility TEXT DEFAULT 'public',
            target_employee_id TEXT,
            attachment_original_name TEXT,
            attachment_stored_ref TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        ''')
        cur.execute('''
        CREATE TABLE IF NOT EXISTS email_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            to_email TEXT NOT NULL,
            subject TEXT NOT NULL,
            html_body TEXT NOT NULL,
            attachment_b64 TEXT,
            attachment_filename TEXT,
            status TEXT DEFAULT 'pending',
            attempts INTEGER DEFAULT 0,
            last_error TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            sent_at TEXT,
            claimed_at TEXT
        );
        ''')
        try:
            cur.execute("ALTER TABLE email_queue ADD COLUMN claimed_at TEXT")  # dev files created before SCALE-06
        except sqlite3.OperationalError:
            pass
        cur.execute('''
        CREATE TABLE IF NOT EXISTS companies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT,
            code TEXT,
            pin TEXT,
            logo_path TEXT,
            address TEXT,
            website TEXT,
            email TEXT,
            phone TEXT,
            working_days TEXT DEFAULT 'Mon,Tue,Wed,Thu,Fri',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        ''')
        cur.execute('''
        CREATE TABLE IF NOT EXISTS company_settings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_name TEXT DEFAULT 'My Company',
            company_code TEXT DEFAULT 'COMP',
            company_tagline TEXT DEFAULT 'HRzest.com',
            currency_symbol TEXT DEFAULT '₹',
            logo_url TEXT DEFAULT '',
            plan TEXT DEFAULT 'basic',
            work_start TEXT DEFAULT '09:00',
            work_end TEXT DEFAULT '18:00',
            setup_done INTEGER DEFAULT 0,
            compoff_minutes_per_day INTEGER DEFAULT 480,
            shift_start TEXT DEFAULT '09:00:00',
            shift_half TEXT DEFAULT '13:00:00',
            shift_end TEXT DEFAULT '18:00:00',
            email_domain TEXT,
            paid_employee_slots INTEGER,
            compoff_min_ot_minutes INTEGER DEFAULT 120,
            late_deduction_pct REAL DEFAULT 10.00,
            half_day_deduction_pct REAL DEFAULT 50.00,
            half_day_min_hours REAL DEFAULT 3.00,
            early_logout_hourly INTEGER DEFAULT 1,
            early_logout_from DATE,
            grace_minutes INTEGER DEFAULT 15,
            holiday_pay TEXT DEFAULT 'paid',
            leave_pay TEXT DEFAULT 'exclude',
            default_onboarding_template_id INTEGER,
            fingerprint_enabled INTEGER DEFAULT 0,
            qr_enabled INTEGER DEFAULT 1,
            face_enabled INTEGER DEFAULT 1,
            location_enabled INTEGER DEFAULT 1,
            employee_password_auth INTEGER DEFAULT 1,
            face_auth_enabled INTEGER DEFAULT 0,
            geo_enabled INTEGER DEFAULT 0,
            geo_radius INTEGER DEFAULT 100,
            office_lat REAL,
            office_lon REAL,
            pin_enabled INTEGER DEFAULT 1,
            biometric_enabled INTEGER DEFAULT 0,
            notify_leave INTEGER DEFAULT 1,
            notify_payslip INTEGER DEFAULT 1,
            notify_resignation INTEGER DEFAULT 1,
            notify_doc_expiry INTEGER DEFAULT 1,
            session_timeout INTEGER DEFAULT 30,
            working_days TEXT DEFAULT 'Mon,Tue,Wed,Thu,Fri',
            company_logo TEXT,
            timezone TEXT DEFAULT 'Asia/Kolkata',
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        ''')

        cur.execute('INSERT OR IGNORE INTO company_settings (id, company_name, setup_done) VALUES (1, "My Company", 0)')
        raw_conn.commit()
    except Exception as e:
        _log.warning("SQLite schema creation error: %s", e)


# ── Default tenant pool ──────────────────────────────────────────────────────
_pool = None
# Guards every _pool creation/replacement below -- without it, concurrent
# requests hitting a cold start (or a caught getconn() failure resetting
# _pool to None) can each construct their own ThreadedConnectionPool and
# stomp the shared global reference; whichever pool object loses that race
# is simply dropped, leaking its connections (never .closeall()'d) until
# Postgres's own idle-connection reaping kicks in.
_pool_lock = threading.Lock()
# How long a request waits for a connection when every pooled connection is
# in use, before giving up with a 503 (see _wait_for_free_connection).
_POOL_WAIT_SECONDS = float(os.environ.get("DB_POOL_WAIT_SECONDS", "5"))

# ── Optional privileged "owner" role ────────────────────────────────────────
# By default the app connects as ONE role that owns every table (and, in the
# shipped .env.example / compose.yaml, is the Postgres superuser). That makes
# every other database control advisory: whoever holds the web tier's
# credentials -- via SQL injection, a leaked .env, a compromised container --
# can DROP TRIGGER on the audit tables, ALTER anything, DROP SCHEMA.
#
# Setting DB_OWNER_USER / DB_OWNER_PASS splits that in two:
#   * DB_USER (runtime)  -- DML only; no DDL, no ownership, no UPDATE/DELETE
#                           on the audit tables, no access to the chain head.
#   * DB_OWNER_USER      -- used ONLY inside `owner_privileges()` blocks:
#                           boot-time migrations, tenant provisioning, tenant
#                           deletion, and the audit-chain verifier.
# Unset (the default) keeps today's single-role behaviour exactly, so the
# split is opt-in and reversible. See scripts/provision_db_roles.py.
#
# A third, narrower role is scaffolded below but NOT yet wired into the boot
# or borrow paths (audit finding F01, scoped provisioner):
#   * DB_PROVISION_USER  -- a would-be tenant provisioner: CREATE schema and
#                           CREATE/own tables in its own schemas, full DML for
#                           backfills, but -- once the audit tables are owned
#                           by DB_OWNER_USER (migrations/audit_integrity.py,
#                           installed SECURITY DEFINER) -- no way to DROP their
#                           triggers or UPDATE/DELETE/TRUNCATE their rows.
# The helpers here are dormant: provision_role_configured() stays False unless
# DB_PROVISION_USER is set, and nothing calls provision_privileges() yet, so
# this stage changes no behaviour. Runtime cutover is a later, separate stage.
_OWNER_USER = os.environ.get("DB_OWNER_USER", "").strip()
_OWNER_PASS = os.environ.get("DB_OWNER_PASS", "")
_owner_pool = None
_owner_pool_lock = threading.Lock()
_owner_ctx = threading.local()


def owner_role_configured() -> bool:
    return bool(_OWNER_USER) and _OWNER_USER != _DB_CONFIG["user"]


@contextmanager
def owner_privileges():
    """Every connection this thread borrows inside the block comes from the
    owner pool (when one is configured; otherwise a no-op). Re-entrant. Use
    for DDL/provisioning only -- never wrap request handling in it."""
    depth = getattr(_owner_ctx, "depth", 0)
    _owner_ctx.depth = depth + 1
    try:
        yield
    finally:
        _owner_ctx.depth = depth


def _in_owner_context() -> bool:
    return getattr(_owner_ctx, "depth", 0) > 0 and owner_role_configured()


def _get_owner_pool():
    global _owner_pool
    if _owner_pool is None:
        with _owner_pool_lock:
            if _owner_pool is None:
                cfg = dict(_DB_CONFIG, user=_OWNER_USER, password=_OWNER_PASS)
                _owner_pool = psycopg2.pool.ThreadedConnectionPool(
                    minconn=1, maxconn=int(os.environ.get("DB_OWNER_POOL_MAX_CONN", "4")),
                    connection_factory=_TrackedConnection, **cfg)
    return _owner_pool


# ── Optional scoped "provisioner" role (F01 — see header above) ─────────────
# Mirrors the owner machinery. When DB_PROVISION_USER is set, tenant
# provisioning (create_tenant_schema + init_tenant_db) runs as this role
# instead of the owner, and each new tenant's audit tables are handed back to
# the owner afterwards (secure_tenant_schema). Unset keeps the owner doing it.
_PROVISION_USER = os.environ.get("DB_PROVISION_USER", "").strip()
_PROVISION_PASS = os.environ.get("DB_PROVISION_PASS", "")
_provision_pool = None
_provision_pool_lock = threading.Lock()
_provision_ctx = threading.local()


def provision_role_configured() -> bool:
    return bool(_PROVISION_USER) and _PROVISION_USER != _DB_CONFIG["user"]


@contextmanager
def provision_privileges():
    """Every connection this thread borrows inside the block comes from the
    provisioner pool (when one is configured; otherwise a no-op). Re-entrant.
    For tenant provisioning only -- never wrap request handling in it."""
    depth = getattr(_provision_ctx, "depth", 0)
    _provision_ctx.depth = depth + 1
    try:
        yield
    finally:
        _provision_ctx.depth = depth


def _in_provision_context() -> bool:
    return getattr(_provision_ctx, "depth", 0) > 0 and provision_role_configured()


def _get_provision_pool():
    global _provision_pool
    if _provision_pool is None:
        with _provision_pool_lock:
            if _provision_pool is None:
                cfg = dict(_DB_CONFIG, user=_PROVISION_USER, password=_PROVISION_PASS)
                _provision_pool = psycopg2.pool.ThreadedConnectionPool(
                    minconn=1, maxconn=int(os.environ.get("DB_PROVISION_POOL_MAX_CONN", "4")),
                    connection_factory=_TrackedConnection, **cfg)
    return _provision_pool


@contextmanager
def provisioning_privileges():
    """The DDL role for standing up a tenant: the scoped provisioner when one
    is configured (F01), otherwise the owner. create_tenant_schema and the
    tenant migrations run inside this so the web tier can drop its owner
    credentials once a provisioner exists, with no change where it has none."""
    cm = provision_privileges if provision_role_configured() else owner_privileges
    with cm():
        yield


_PG_IDENT_RE = re.compile(r"^[A-Za-z0-9_]+$")


def runtime_grant_statements(schema, app_role):
    """Pure: the GRANT/REVOKE statements that give `app_role` what request
    handling needs in `schema` and withhold what it must never have.
    Returns [] for an unsafe identifier. Shared by grant_runtime_privileges()
    (boot) and scripts/provision_db_roles.py (one-time provisioning)."""
    if not (schema and app_role and _PG_IDENT_RE.match(schema) and _PG_IDENT_RE.match(app_role)):
        return []
    s, r = f'"{schema}"', f'"{app_role}"'
    stmts = [
        f"GRANT USAGE ON SCHEMA {s} TO {r}",
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {s} TO {r}",
        f"GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA {s} TO {r}",
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {s} GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {r}",
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {s} GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO {r}",
    ]
    # Append-only for the runtime role no matter what triggers say, and no
    # access at all to the hash-chain head pointer (the chain trigger is
    # SECURITY DEFINER, so it still works). soc_audit_log lives in att_master
    # only; to_regclass makes this a no-op in every other schema.
    for tbl in ("audit_logs", "security_events", "soc_audit_log"):
        stmts.append(
            f"DO $$ BEGIN IF to_regclass('{schema}.{tbl}') IS NOT NULL THEN "
            f"REVOKE UPDATE, DELETE, TRUNCATE ON {s}.{tbl} FROM {r}; END IF; END $$")
    stmts.append(
        f"DO $$ BEGIN IF to_regclass('{schema}.audit_chain_head') IS NOT NULL THEN "
        f"REVOKE ALL ON {s}.audit_chain_head FROM {r}; END IF; END $$")
    return stmts


def provision_grant_statements(schema, provision_role):
    """Pure: the GRANT/REVOKE statements for the scoped provisioner role in
    `schema` (F01). Returns [] for an unsafe identifier.

    A superset of the runtime grants: the provisioner may additionally CREATE
    objects in the schema (that is its whole job -- standing up tenant
    schemas), but it must never be able to weaken the audit trail. The audit
    REVOKEs below only bite once audit_logs / security_events / soc_audit_log
    are owned by the OWNER role and their triggers were installed SECURITY
    DEFINER (migrations/audit_integrity.py): a table's owner bypasses GRANTs on
    it, so if the provisioner still owned these the REVOKEs would be advisory.
    That ownership hand-off is the later stage this helper is built for; here
    it only pins down and tests the exact matrix."""
    if not (schema and provision_role
            and _PG_IDENT_RE.match(schema) and _PG_IDENT_RE.match(provision_role)):
        return []
    s, r = f'"{schema}"', f'"{provision_role}"'
    stmts = [
        f"GRANT USAGE, CREATE ON SCHEMA {s} TO {r}",
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {s} TO {r}",
        f"GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA {s} TO {r}",
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {s} GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {r}",
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {s} GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO {r}",
    ]
    # Same audit guard as the runtime role: never rewrite or truncate the
    # append-only tables, never touch the hash-chain head pointer. Effective
    # once the OWNER role owns them (see docstring).
    for tbl in ("audit_logs", "security_events", "soc_audit_log"):
        stmts.append(
            f"DO $$ BEGIN IF to_regclass('{schema}.{tbl}') IS NOT NULL THEN "
            f"REVOKE UPDATE, DELETE, TRUNCATE ON {s}.{tbl} FROM {r}; END IF; END $$")
    stmts.append(
        f"DO $$ BEGIN IF to_regclass('{schema}.audit_chain_head') IS NOT NULL THEN "
        f"REVOKE ALL ON {s}.audit_chain_head FROM {r}; END IF; END $$")
    return stmts


def grant_runtime_privileges(cursor):
    """Idempotent. Run on an OWNER connection after DDL, for the schema that
    connection's search_path currently points at (public, att_master, or a
    tenant schema). No-op without a configured owner role."""
    if not owner_role_configured():
        return
    cursor.execute("SELECT current_schema()")
    schema = cursor.fetchone()[0]
    stmts = runtime_grant_statements(schema, _DB_CONFIG["user"])
    if not stmts:
        _log.warning("grant_runtime_privileges: skipping unsafe identifier schema=%r role=%r",
                     schema, _DB_CONFIG["user"])
        return
    for stmt in stmts:
        cursor.execute(stmt)


def _ensure_pg_schema(raw_conn):
    try:
        cur = raw_conn.cursor()
        cur.execute("ALTER TABLE company_settings ADD COLUMN IF NOT EXISTS logo_url TEXT DEFAULT '';")
        cur.execute("ALTER TABLE company_settings ADD COLUMN IF NOT EXISTS plan TEXT DEFAULT 'basic';")
        cur.execute("ALTER TABLE company_settings ADD COLUMN IF NOT EXISTS company_code TEXT DEFAULT 'COMP';")
        cur.execute("ALTER TABLE company_settings ADD COLUMN IF NOT EXISTS setup_done INTEGER DEFAULT 0;")
        cur.execute("ALTER TABLE admin_users ADD COLUMN IF NOT EXISTS plan TEXT DEFAULT 'basic';")
        cur.execute("ALTER TABLE admin_users ADD COLUMN IF NOT EXISTS email TEXT DEFAULT '';")
        raw_conn.commit()
        cur.close()
    except Exception as e:
        _log.warning("PostgreSQL schema migration note: %s", e)


class DatabaseUnavailable(RuntimeError):
    """PostgreSQL can't be reached. Raised instead of switching to the local
    SQLite fallback anywhere but APP_ENV=development; app.py turns it into a
    503 so the outage is loud, and the next request retries Postgres."""


def _sqlite_fallback_allowed():
    """Local/demo convenience only: allowed in APP_ENV=development (exact
    match, read per call), or when an operator opts in explicitly with
    ALLOW_SQLITE_FALLBACK. Never implicit in staging or production."""
    return (os.environ.get("APP_ENV", "production") == "development"
            or os.environ.get("ALLOW_SQLITE_FALLBACK", "").strip().lower() in ("1", "true", "yes"))


def _create_pool(retries=1, delay=0.1):
    global _pool
    for attempt in range(1, retries + 1):
        candidate = None
        try:
            candidate = psycopg2.pool.ThreadedConnectionPool(
                # psycopg2's pool only *keeps* up to `minconn` idle connections on
                # putconn() -- anything returned past that count is closed outright
                # (see psycopg2.pool.AbstractConnectionPool._putconn), so minconn
                # isn't just a startup warm-up size, it's the ongoing retention
                # floor. At minconn=1, any request that legitimately needs 2+
                # simultaneous connections (a route holding its own connection
                # open while calling a helper like fetch_holidays_set()/
                # get_co_features() that borrows another) was constantly
                # thrashing the pool back down to 1 idle connection, forcing a
                # brand-new TCP+auth handshake to Postgres (tens of ms) on the
                # next such request instead of reusing an idle one -- this is
                # what made admin pages intermittently feel slow to load.
                minconn=int(os.environ.get("DB_POOL_MIN_CONN", "5")),
                maxconn=int(os.environ.get("DB_POOL_MAX_CONN", "20")),
                connection_factory=_TrackedConnection,
                **_DB_CONFIG,
            )
            _log.info('"Connected to PostgreSQL (attempt %d)"', attempt)
            if owner_role_configured():
                # The runtime role can't ALTER tables it doesn't own (that
                # is the point of the split), so the column top-ups run on
                # the owner role instead, then the runtime role is granted
                # what it needs on `public`. A failure here must not tip the
                # app into the SQLite fallback below -- the runtime pool
                # itself connected fine.
                try:
                    opool = _get_owner_pool()
                    oconn = opool.getconn()
                    try:
                        _ensure_pg_schema(oconn)
                        ocur = oconn.cursor()
                        ocur.execute("SET search_path TO public")
                        grant_runtime_privileges(ocur)
                        oconn.commit()
                        ocur.close()
                    finally:
                        opool.putconn(oconn)
                except Exception as _owner_exc:
                    _log.warning("owner-role schema bootstrap failed: %s", _owner_exc)
                _pool = candidate  # the runtime pool itself connected fine
                return
            conn = candidate.getconn()
            _ensure_pg_schema(conn)
            candidate.putconn(conn)
            _pool = candidate  # only a pool that actually works is ever installed
            return
        except (psycopg2.Error, Exception) as e:
            _log.warning('"PostgreSQL not ready (attempt %d/%d): %s"', attempt, retries, e)
            if candidate is not None:
                try:
                    candidate.closeall()
                except Exception as close_exc:
                    _log.debug("closeall() on a failed pool failed: %s", close_exc)
            if attempt < retries:
                time.sleep(delay)
    if not _sqlite_fallback_allowed():
        # Fail closed. Never serve traffic from a per-process SQLite file:
        # writes would be lost (split-brain data no other worker or the real
        # database ever sees) and every tenant would look empty. Leaving
        # _pool unset means the NEXT request retries Postgres.
        _pool = None
        _log.critical(
            "PostgreSQL unavailable after %d attempt(s) -- refusing to fall back to SQLite outside "
            "APP_ENV=development (set ALLOW_SQLITE_FALLBACK=true to override)", retries,
        )
        raise DatabaseUnavailable("PostgreSQL is unavailable")
    _log.error(
        "PostgreSQL unavailable -- falling back to local SQLite (%s). "
        "This is fine for local/demo use, but if this happens in production, "
        "writes are going to a per-instance SQLite file instead of the shared "
        "database and WILL be lost/inconsistent across restarts or workers.",
        _SQLITE_FALLBACK_PATH,
    )
    _pool = _SqlitePool()


# A pooled connection outlives the PostgreSQL server process it was opened
# to: when PostgreSQL restarts (automatic security updates do that) every
# idle connection in the pool is dead, and the next request to borrow one
# failed with "SSL connection has been closed unexpectedly". Borrowers now
# close such a connection and take another (a fresh one once the dead ones
# are used up). The cap is only a backstop: a pool never holds more than
# minconn idle connections, so a real outage ends the loop much sooner
# (opening a fresh connection raises).
_DEAD_CONNECTION_ERRORS = (psycopg2.OperationalError, psycopg2.InterfaceError)
_DEAD_CONNECTION_RETRIES = 25


def _alive(conn):
    """False when a pooled connection's server end is known to be gone.
    No round trip: poll() only reads what the server already sent (an idle
    connection normally has nothing waiting), so this costs a healthy
    connection nothing. A death poll() can't see yet is caught when the
    borrower's first statement fails (see _borrow_for)."""
    if not isinstance(conn, psycopg2.extensions.connection):
        return True                     # the SQLite stand-in, test doubles
    if conn.closed:
        return False
    try:
        conn.poll()
    except psycopg2.Error:
        return False
    return not conn.closed


def _discard(pool, conn):
    """Close a dead connection and give its slot back to the pool."""
    try:
        pool.putconn(conn, close=True)
    except Exception as exc:
        _log.debug("discarding a dead pooled connection failed: %s", exc)
        try:
            conn.close()
        except Exception:
            pass


def _borrow():
    """-> (pool, conn). Honours owner_privileges() / provision_privileges():
    inside either block the connection (and the pool it must be returned to)
    is that role's. Connections whose server end is gone are closed and
    skipped. The two blocks are never nested (provisioning_privileges enters
    exactly one), so the order of these checks does not matter in practice;
    provision is tried first only for determinism."""
    discarded = 0
    for _ in range(_DEAD_CONNECTION_RETRIES):
        if _in_provision_context() and not isinstance(_pool, _SqlitePool):
            pool = _get_provision_pool()
            conn = pool.getconn()
            if _alive(conn):
                conn.autocommit = True
                return pool, conn
        elif _in_owner_context() and not isinstance(_pool, _SqlitePool):
            pool = _get_owner_pool()
            conn = pool.getconn()
            if _alive(conn):
                conn.autocommit = True
                return pool, conn
        else:
            conn = _borrow_connection()
            pool = _pool
            if _alive(conn):
                return pool, conn
        _discard(pool, conn)
        discarded += 1
        if discarded == 1:
            _log.warning("Database connection lost (PostgreSQL restarted?) -- replacing pooled connections")
    raise DatabaseUnavailable("no live database connection")


def _borrow_for(schema_name):
    """_borrow() with the connection's search_path set to schema_name.

    The SET is the connection's first round trip, so it is also where a
    death _alive() couldn't see shows up: that connection is closed and the
    borrow retried. Whatever else goes wrong (an invalid schema name), the
    connection goes back to the pool -- it used to be left out of it, and
    every such failure shrank the pool by one until the process restarted."""
    error = None
    for _ in range(_DEAD_CONNECTION_RETRIES):
        pool, conn = _borrow()
        try:
            _set_search_path(conn, schema_name)
            return pool, conn
        except _DEAD_CONNECTION_ERRORS as exc:
            if not getattr(conn, "closed", False):  # the server answered: not a dead connection
                pool.putconn(conn)
                raise
            _discard(pool, conn)
            error = exc
        except BaseException:
            pool.putconn(conn)
            raise
    raise error


def _borrow_connection():
    """Get a connection from the pool (building/rebuilding it as needed) with
    autocommit on. MySQL sessions default to autocommit (this app relies on
    that -- most writes never call .commit()). psycopg2 connections default to
    autocommit=False, where a single failed statement aborts the whole
    transaction and poisons the connection for every future borrower once
    it's returned to the pool, so autocommit is set explicitly here to match
    MySQL's behavior."""
    if _pool is None:
        with _pool_lock:
            if _pool is None:  # re-check: another thread may have built it while we waited
                _create_pool()
    pool = _pool
    try:
        conn = pool.getconn()
    except Exception as exc:
        if isinstance(exc, psycopg2.pool.PoolError) and not getattr(pool, "closed", False):
            # Every connection is in use: the pool is busy, not broken.
            # Building a second pool next to it (the old behaviour) only
            # multiplied the connection count under load until Postgres
            # refused new clients (QA SCALE-09).
            conn = _wait_for_free_connection(pool)
        else:
            if not isinstance(pool, _SqlitePool):
                with _pool_lock:
                    # Only rebuild if _pool is still the same broken object we
                    # just failed against -- another thread may have already
                    # replaced it while we waited for the lock.
                    if _pool is pool:
                        _create_pool(retries=1, delay=0.1)
            conn = _pool.getconn()
    conn.autocommit = True
    return conn


def _wait_for_free_connection(pool):
    deadline = time.monotonic() + _POOL_WAIT_SECONDS
    while time.monotonic() < deadline:
        time.sleep(0.05)
        try:
            return pool.getconn()
        except psycopg2.pool.PoolError:
            continue
    _log.error("Database connection pool exhausted for %.1fs -- returning 503", _POOL_WAIT_SECONDS)
    raise DatabaseUnavailable("connection pool exhausted")


def get_db_connection():
    """Return a connection for the current tenant (or the default "public" schema).

    Checks flask.g.tenant_db if Flask is active, then falls back to "public".
    Import of flask.g is done lazily to avoid circular imports.

    Always explicitly resets search_path on every borrow, even for the
    default (non-tenant) case -- a pooled connection can come back from any
    previous borrower, including ones (like init_master_db/get_tenant_db)
    that pointed it at a tenant schema. Skipping the reset "because it's
    already the default" assumes the connection's history, which isn't a
    safe assumption for a shared pool; that assumption previously caused
    tenant schema search_paths to leak onto unrelated borrows.
    """
    tenant_db = None
    try:
        from flask import g as _flask_g
        tenant_db = getattr(_flask_g, "tenant_db", None)
    except RuntimeError:
        # Outside of a Flask application context -- skip g lookup
        pass

    pool, conn = _borrow_for(tenant_db or "public")
    return _PooledConnection(pool, conn)


# ── Master DB (tenant registry) ──────────────────────────────────────────────
# Postgres has no mid-connection database switch, so the tenant registry now
# lives as its own schema in the same physical database as everything else,
# rather than a second physical MySQL database (att_master).
_MASTER_SCHEMA = "att_master"


def get_master_db():
    """Return a connection scoped to the att_master tenant-registry schema.

    Also installs the row-level-security session variable
    (migrations/row_level_security.py): with the DB role split configured,
    att_master's policies only show this tenant's registry rows. Platform
    surfaces (the SOC console, webhooks, signup) borrow with no tenant set
    and keep full visibility via the empty-session-var clause."""
    from migrations.row_level_security import _set_session_tenant
    tenant_db = None
    try:
        from flask import g as _flask_g
        tenant_db = getattr(_flask_g, "tenant_db", None)
    except RuntimeError:
        pass
    pool, conn = _borrow_for(_MASTER_SCHEMA)
    _set_session_tenant(conn, tenant_db)
    return _PooledConnection(pool, conn)


def get_owner_master_db():
    """get_master_db() on the owner role -- tenant deletion (DROP SCHEMA)."""
    with owner_privileges():
        return get_master_db()


# ── Tenant DB helper ─────────────────────────────────────────────────────────

def get_tenant_db(schema_name: str):
    """Return a pooled connection switched to the given tenant schema.

    schema_name is validated against ^[a-zA-Z0-9_]+$ before use (in
    _set_search_path) to prevent injection via the SET search_path statement.
    """
    pool, conn = _borrow_for(schema_name)
    return _PooledConnection(pool, conn)


# ── Tenant schema provisioning ────────────────────────────────────────────────

def create_tenant_schema(schema_name: str):
    """Create a new tenant schema in the shared Postgres database.

    Validates schema_name before use. Tenants are schemas within one
    database, not separate MySQL databases (Postgres can't switch databases mid-connection the way MySQL's
    USE did, so schema-per-tenant is the equivalent isolation model).
    """
    if not re.match(r'^[a-zA-Z0-9_]+$', schema_name):
        raise ValueError(f"Invalid tenant schema name: {schema_name!r}")
    with provisioning_privileges():
        pool, conn = _borrow()
        try:
            cur = conn.cursor()
            cur.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema_name}"')
            conn.commit()
            cur.close()
            _log.info('"Created tenant schema: %s"', schema_name)
        finally:
            pool.putconn(conn)


def secure_tenant_schema(schema_name: str):
    """Hand a freshly provisioned tenant schema back to the owner.

    The provisioner that stood up the schema owns it and everything in it, so
    it could still DROP the audit tables (a schema's owner may drop any table
    in it) or weaken them. This calls the owner-owned SECURITY DEFINER function
    (migrations/audit_integrity.tenant_reclaim_installer_sql ->
    public._hrzest_reclaim_tenant), which moves the schema, every table/
    sequence/view and every function to the owner. After it the provisioner
    owns nothing, so the tenant looks exactly like one the owner provisioned
    directly; the runtime role keeps the DML grants it was given.

    No-op unless the provisioner split is active -- without it, provisioning
    ran as the owner and the schema is already owner-owned."""
    if not provision_role_configured():
        return
    if not re.match(r'^[a-zA-Z0-9_]+$', schema_name):
        raise ValueError(f"Invalid tenant schema name: {schema_name!r}")
    with provision_privileges():
        pool, conn = _borrow()
        try:
            cur = conn.cursor()
            cur.execute("SELECT public._hrzest_reclaim_tenant(%s)", (schema_name,))
            conn.commit()
            cur.close()
            _log.info('"Reclaimed tenant schema to the owner: %s"', schema_name)
        finally:
            pool.putconn(conn)


@contextmanager
def transaction(conn):
    """Wrap a block of multi-statement writes in one explicit transaction
    instead of _borrow_connection()'s default per-statement autocommit.

    Needed wherever several related INSERT/UPDATE/DELETE statements must
    all succeed or all fail together (e.g. deleting an employee's rows
    across several tables) -- under autocommit, a failure partway through
    leaves the earlier statements permanently committed instead of rolled
    back. Accepts either a _PooledConnection wrapper or a raw psycopg2
    connection; always restores autocommit=True afterwards so the
    connection behaves as every other borrower of this pool expects.
    """
    raw = getattr(conn, "_conn", conn)
    raw.autocommit = False
    try:
        yield conn
        raw.commit()
    except Exception:
        raw.rollback()
        raise
    finally:
        raw.autocommit = True
