"""
Pytest configuration and fixtures.

Tests run against a real test PostgreSQL database (att_test) to avoid
mock/prod divergence. Requires DB_* env vars pointing to a local PostgreSQL
instance. Set them in .env.test or export before running:

    DB_HOST=localhost DB_USER=postgres DB_PASS=secret pytest tests/
"""
import datetime
import os
import time
import types
import psycopg2
import pytest
from dotenv import load_dotenv

load_dotenv()

# The suite runs at the PRODUCTION floor (12): main's tests assert the
# "at least 12 characters" wording verbatim through the routes, and
# running the suite at a different floor than what ships would make those
# assertions meaningless. The fixture passwords below are therefore all
# >= 12 chars and clear every policy layer (length, personal-context
# words, the offline corpus, and -- with PASSWORD_BREACH_CHECK off here --
# the HIBP lookup, whose HTTP call tests mock themselves).
# PASSWORD_COMMON_LIST stays "true": the whole point is that
# "password"/"qwerty" get refused everywhere.
os.environ.setdefault("PASSWORD_BREACH_CHECK", "false")

# The tests take "today" from the process clock (datetime.date.today()),
# while the app uses company_today() -- Asia/Kolkata unless a company sets
# another timezone. On a UTC machine (GitHub's runners) the two disagree
# from 18:30 to 24:00 UTC, and every test that inserts today's attendance
# row then fails. Run the test process on the companies' default timezone.
# POSIX only: Windows reads TZ in its own format and would fall back to UTC
# (the Windows machines here -- this PC, Jenkins -- are on IST anyway).
if hasattr(time, "tzset"):
    os.environ["TZ"] = "Asia/Kolkata"
    time.tzset()


def _test_db_name(environ):
    """Test database for this process: HRZEST_TEST_DB (default "att_test"),
    suffixed with the pytest-xdist worker id when running in parallel
    (att_test_gw0, att_test_gw1, ...). Each worker -- and any other checkout
    that sets its own HRZEST_TEST_DB -- then gets a database of its own
    instead of every run sharing (and resetting under each other) one att_test."""
    base = environ.get("HRZEST_TEST_DB", "att_test")
    worker = environ.get("PYTEST_XDIST_WORKER", "")
    name = f"{base}_{worker}" if worker else base
    if not name.replace("_", "").isalnum() or not name.islower():
        raise ValueError(f"Invalid test database name: {name!r}")
    return name


def _ensure_test_database(name):
    """Create the test database on the local server if it doesn't exist yet
    (each new xdist worker database starts empty; init_db() builds the schema)."""
    import psycopg2
    conn = psycopg2.connect(
        host=os.environ.get("DB_HOST", "localhost"), port=int(os.environ.get("DB_PORT", "5432")),
        user=os.environ.get("DB_USER", "postgres"), password=os.environ.get("DB_PASS", ""),
        dbname="postgres",
    )
    conn.autocommit = True
    try:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM pg_database WHERE datname=%s", (name,))
        if not cur.fetchone():
            cur.execute(f'CREATE DATABASE "{name}"')  # nosec B608 -- name validated by _test_db_name
        cur.close()
    finally:
        conn.close()


# Override values for testing
# HRZEST_TEST_DB lets two suites run side by side against separate databases: this harness
# TRUNCATEs every table after each test, so two runs sharing one database corrupt each other.
# The name must contain "test" (scripts/profile_requests.py and scripts/factory_reset.py refuse otherwise).
os.environ["DB_NAME"] = _test_db_name(os.environ)
assert "test" in os.environ["DB_NAME"], "HRZEST_TEST_DB must contain 'test'"


def _refuse_non_local_db_host(environ):
    """Roadmap 7.2 (21 Nov 2026): the harness deletes and rewrites every row
    after each test, so it must never point at a shared or production server.
    Only a local server is accepted; a container setup names its database
    host explicitly in HRZEST_TEST_ALLOWED_DB_HOSTS (comma-separated)."""
    host = (environ.get("DB_HOST") or "localhost").strip().lower()
    allowed = {"localhost", "127.0.0.1", "::1", ""}
    allowed |= {h.strip().lower() for h in environ.get("HRZEST_TEST_ALLOWED_DB_HOSTS", "").split(",") if h.strip()}
    if host not in allowed:
        raise RuntimeError(
            f"Refusing to run the test suite against database host {host!r}: tests wipe and rewrite every table. "
            "Use a local PostgreSQL, or list a disposable container host in HRZEST_TEST_ALLOWED_DB_HOSTS.")


_refuse_non_local_db_host(os.environ)
_ensure_test_database(os.environ["DB_NAME"])
os.environ["APP_ENV"] = "development"   # avoids HTTPS-only cookies
os.environ["SECRET_KEY"] = "test-secret-key-not-for-production"
# utils/helpers.py's PII-encryption bootstrap hard-fails at import time if
# this is missing, in every environment including tests — no dev/test
# exception, by design (see utils/helpers.py). Fixed test-only key, not a
# real secret.
os.environ["ENCRYPTION_KEY"] = "_jboJL8OrI9muPNyf0xCNrakSo_Iz5EbJSQ1KpDcAgY="

# No external services from tests (QA TEST-01): whatever the developer's .env
# holds, tests run with the same blank credentials as CI, so a local run can't
# send real email, push notifications, security alerts or AI requests, or
# share a Redis with the running app. Set to "" rather than removed so a later
# load_dotenv() (app.py calls it again) can't bring them back. Razorpay is
# handled per test by the razorpay_demo_mode fixture below.
_EXTERNAL_SERVICE_VARS = (
    "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "N8N_WEBHOOK_URL", "N8N_WEBHOOK_SECRET",
    "EXPO_ACCESS_TOKEN", "SECURITY_ALERT_WEBHOOK_URL", "SECURITY_ALERT_SIGNING_SECRET",
    "SECURITY_ALERT_EMAIL", "SMTP_HOST", "SMTP_USER", "SMTP_PASS",
    "EMAIL_PROVIDER", "MICROSOFT_TENANT_ID", "MICROSOFT_CLIENT_ID", "MICROSOFT_CLIENT_SECRET",
    "TURNSTILE_SITE_KEY", "TURNSTILE_SECRET_KEY", "REDIS_URL", "REDIS_HOST", "REDIS_PASSWORD",
    "GRAFANA_URL",
)
for _name in _EXTERNAL_SERVICE_VARS + tuple(k for k in os.environ if k.startswith("HEARTBEAT_URL_")):
    os.environ[_name] = ""
# Online payments on (blank = on), whatever the developer's .env says;
# tests/test_payments_switch.py switches them off per test.
os.environ["PAYMENTS_ENABLED"] = ""

# The mobile/API check-in routes now refuse a punch that omits coordinates when
# the company's location setting is on (MOBILE_REQUIRE_LOCATION, default true in
# production). Several dozen older tests exercise those routes' punch logic
# (login/logout/relogin, shifts, offline sync) with bodies like `json={}`, so --
# like the rate limiter and the MFA gates below -- the suite relaxes the rule by
# default. tests/test_punch_integrity.py::TestMobileCheckin turns it back on
# explicitly to cover the rule itself.
os.environ.setdefault("MOBILE_REQUIRE_LOCATION", "false")
# No network calls from the suite: the Have I Been Pwned lookup on new
# passwords (utils/pwned_passwords.py) stays off unless a test turns it on.
# tests/test_password_policy.py covers it with the HTTP call mocked.
os.environ.setdefault("PASSWORD_BREACH_CHECK", "false")

# Windows can refuse face_recognition's dlib DLL (Smart App Control blocks
# unsigned DLLs -- it does on the Jenkins PC), leaving the app without face
# features and the tests that only mock the library with nothing to mock.
# There, stand in a placeholder before the app imports it: tests that mock
# it run as usual, and a test that reaches the real library is skipped.
# Windows only, so a broken install on GitHub's Linux CI still fails.
import utils.face_utils as _face_utils  # noqa: E402
if not _face_utils._face_recognition_available and os.name == "nt":
    import types as _types

    def _needs_real_face_library(*_args, **_kwargs):
        pytest.skip("face_recognition can't load on this machine (its dlib DLL is blocked)")

    _face_utils.face_recognition = _types.SimpleNamespace(PLACEHOLDER=True, **{
        name: _needs_real_face_library
        for name in ("load_image_file", "face_encodings", "face_locations", "compare_faces", "face_landmarks")
    })
    _face_utils._face_recognition_available = True

# Cheap password hashing for the test run. Production hashes with Argon2id at
# 19 MiB, t=2 (utils/auth.py), and so did every test: the seed fixtures alone
# hash for most tests. On the 7.7 GB Jenkins PC, a hash that couldn't get its
# 19 MiB failed test setup with "argon2 ... Memory allocation error" (main #192,
# 2026-12-08). Tests use 1 MiB, t=1: still real Argon2id hashes, so verify and
# needs-rehash behave the same. Swapped before `import app`, because the seed
# migration hashes passwords at start-up. A test that checks production's own
# parameters uses the production_password_hasher fixture below.
import utils.auth as _auth  # noqa: E402
PRODUCTION_ARGON2 = _auth._argon2
_auth._argon2 = type(PRODUCTION_ARGON2)(time_cost=1, memory_cost=1024, parallelism=1, hash_len=32, salt_len=16)

# wsgi.py (the real production entrypoint) registers the migrated
# blueprints on the shared `app` instance from extensions.py BEFORE
# importing app.py — mirror that exact order here. app.py's
# _register_api_v1_aliases() runs at import time and mirrors whatever
# routes are already in app.url_map, so blueprints registered AFTER
# `import app` would silently lose their /api/v1/* aliases (a real gap
# this order previously had: /api/v1/employees 404'd in tests while
# working in production, because wsgi.py's order is already correct).
from extensions import app as flask_app
# One shared list (blueprints/__init__.py) -- same set and order as production.
from blueprints import register_all  # noqa: E402
register_all(flask_app)

# Mirror wsgi.py's WSGI-level tenant-prefix stripping so tests exercise the
# real path-based tenant resolution (www.hrzest.com/<slug>/...), not just
# the pre-migration subdomain/session-cache branches.
from utils.tenant_routing import TenantPrefixMiddleware
flask_app.wsgi_app = TenantPrefixMiddleware(flask_app.wsgi_app)
# ...and wsgi.py's outermost www -> canonical-host redirect (OBS-09). It only
# acts when APP_URL names a real domain, so it's a no-op unless a test sets one.
from utils.canonical_host import CanonicalHostMiddleware  # noqa: E402
flask_app.wsgi_app = CanonicalHostMiddleware(flask_app.wsgi_app)

# Import app AFTER blueprints are registered so all module-level reads pick
# up test values AND _register_api_v1_aliases() sees the full route set.
import app as _app_module  # noqa: F401 — triggers route registration + init_db

# Fall back to typical local-Postgres defaults ONLY if .env (already loaded
# by database.py's load_dotenv() above) didn't provide them — setting these
# before the imports would permanently lock out the real .env values, since
# load_dotenv() never overrides an already-set env var.
os.environ.setdefault("DB_PORT", "5432")
os.environ.setdefault("DB_USER", os.getenv("DB_USER", "postgres"))
os.environ.setdefault("DB_PASS", os.getenv("DB_PASS", ""))

# Disable Flask-Limiter for all tests — its .enabled attribute is set at init
# time (not dynamically from config), so we patch the instance directly.
_app_module.limiter.enabled = False

# Disable the mandatory-admin-MFA-enrollment gate (app.py's
# _enforce_admin_mfa_enrollment) for the suite by default — most tests log in
# admin sessions directly via session_transaction without an enrolled TOTP
# secret, same reasoning as disabling the rate limiter above. Tests for the
# gate itself (tests/test_mandatory_admin_mfa.py) re-enable it locally.
flask_app.config["MANDATORY_ADMIN_MFA"] = False

# Disable the mandatory-emailed-OTP-at-login gate (blueprints/auth.py's
# MANDATORY_LOGIN_MFA) for the same reason: nearly the entire suite uses a
# plain POST /login as its "get an authenticated session" setup and
# expects it to complete immediately. Tests for the gate itself
# (tests/test_login_mfa.py) re-enable it locally.
flask_app.config["MANDATORY_LOGIN_MFA"] = False

# Same for the new-company Organization profile gate (app.py's
# _enforce_org_profile): tests for it (tests/test_company_profile_routes.py)
# re-enable it locally.
flask_app.config["MANDATORY_ORG_PROFILE"] = False

# Disable the platform (super-admin) console's mandatory-MFA gate and the
# Email Settings TOTP step-up gate for the same reason as the two flags
# above -- both now default on (app.py), and most of the suite logs a
# platform-admin/admin session in directly without walking through
# enrollment or a step-up code. Tests for these gates specifically
# (tests/test_platform_admin.py's TestLoginFlow, tests/test_email_2fa.py)
# re-enable them locally via their own fixture/per-test overrides.
flask_app.config["MANDATORY_PLATFORM_ADMIN_MFA"] = False
flask_app.config["REQUIRE_EMAIL_2FA"] = False

# Make utils/async_writer.py's background-thread write queue run
# synchronously for the whole suite -- see set_synchronous_mode()'s
# docstring. Existing tests that call _write_queue.join() to wait for a
# drain (test_auth.py, test_auth_routes.py, test_comprehensive.py,
# test_leave_routes.py) keep working unchanged: with nothing ever queued,
# that join() returns immediately.
from utils.async_writer import set_synchronous_mode
set_synchronous_mode(True)


_TEST_RUN_LOCK_KEY = 0x48525A54   # "HRZT": advisory-lock id held for a whole test run


def with_local_scripts(html):
    """A rendered page plus the source of every local /static/*.js it loads, so
    source-text guards keep covering JavaScript a page moved out of inline
    <script> blocks into static files."""
    import pathlib
    import re as _re
    static = pathlib.Path(__file__).resolve().parents[1] / "static"
    parts = [html]
    for src in _re.findall(r'<script\b[^>]*\bsrc="/static/([^"?]+\.js)(?:\?[^"]*)?"', html):
        f = static / src
        if f.is_file():
            parts.append(f.read_text(encoding="utf-8"))
    return "\n".join(parts)


def _package_modules(package):
    import importlib
    import pkgutil
    pkg = importlib.import_module(package)
    return pkg, [importlib.import_module(f"{package}.{info.name}") for info in pkgutil.iter_modules(pkg.__path__)]


def patch_package(monkeypatch, package, name, value, raising=True):
    """Monkeypatch `name` on a package AND on every submodule that holds it.
    Split modules (utils.helpers, blueprints.employees, ...) look names up in
    their own submodule, so patching only the package attribute would silently
    stop affecting the code under test."""
    pkg, mods = _package_modules(package)
    found = hasattr(pkg, name)
    monkeypatch.setattr(pkg, name, value, raising=False)
    for mod in mods:
        if hasattr(mod, name):
            monkeypatch.setattr(mod, name, value)
            found = True
    if raising and not found:
        raise AttributeError(f"no module in {package} holds {name!r}")


@pytest.fixture
def production_password_hasher(monkeypatch):
    """utils.auth hashing with production's Argon2id parameters, not the test
    run's cheap ones (see PRODUCTION_ARGON2 above)."""
    monkeypatch.setattr(_auth, "_argon2", PRODUCTION_ARGON2)
    return PRODUCTION_ARGON2


@pytest.fixture
def working_hours(mocker):
    """The punch routes' clock at 12:00 today (company time): checking in
    again after the working day needs approved overtime (utils/workday.py),
    so a test of the re-login itself must not depend on when the suite runs."""
    import pytz
    noon = datetime.datetime.now(pytz.timezone("Asia/Kolkata")).replace(hour=12, minute=0, second=0, microsecond=0)
    mocker.patch("blueprints.attendance.company_now", return_value=noon)
    mock_package(mocker, "blueprints.employee_portal", "company_now", return_value=noon)
    return noon


def mock_package(mocker, package, name, *args, **kwargs):
    """mocker.patch() counterpart of patch_package(): creates the mock once
    (same arguments as mocker.patch) and installs that same object on every
    submodule holding `name`, so assertions on the returned mock see every
    call. The package itself may not hold an imported name -- only its
    submodules do -- so the package attribute is created if missing."""
    pkg, mods = _package_modules(package)
    holders = [m for m in mods if hasattr(m, name)]
    if not hasattr(pkg, name) and not holders:
        raise AttributeError(f"no module in {package} holds {name!r}")
    kwargs.setdefault("create", not hasattr(pkg, name))
    mock = mocker.patch(f"{package}.{name}", *args, **kwargs)
    for mod in holders:
        mocker.patch.object(mod, name, mock)
    return mock


def patch_helpers(monkeypatch, name, value):
    """patch_package() for utils.helpers."""
    patch_package(monkeypatch, "utils.helpers", name, value)


@pytest.fixture(scope="session")
def db_engine():
    """Return a raw psycopg2 connection to the test database for fixture setup."""
    import psycopg2
    # Fixture setup/teardown (per-test TRUNCATE, seeding, audit.bypass
    # cleanup) is privileged work. When the DB_OWNER_USER split is configured
    # the application under test runs as the restricted runtime role (DB_USER)
    # -- that is the point -- so the harness itself connects as the owner.
    owner = os.environ.get("DB_OWNER_USER", "").strip()
    conn = psycopg2.connect(
        host=os.environ["DB_HOST"],
        port=int(os.environ.get("DB_PORT", "5432")),
        user=owner or os.environ["DB_USER"],
        password=(os.environ.get("DB_OWNER_PASS", "") if owner else os.environ.get("DB_PASS", "")),
        dbname=os.environ["DB_NAME"],
    )
    conn.autocommit = True
    # One test run per database. Every test ends by restoring the whole
    # database to the session's snapshot, so a second run on the same database
    # wipes and reinserts rows under the first one; both then fail with bogus
    # duplicate-key / foreign-key errors that look like flaky tests. Advisory
    # locks are per database and are released when this connection closes
    # (including when the process is killed), so separate HRZEST_TEST_DB
    # databases still run side by side.
    cur = conn.cursor()
    cur.execute("SELECT pg_try_advisory_lock(%s)", (_TEST_RUN_LOCK_KEY,))
    got_lock = cur.fetchone()[0]
    cur.close()
    if not got_lock:
        conn.close()
        pytest.exit(
            f"Another test run is already using database '{os.environ['DB_NAME']}'. Running two suites on one "
            "database corrupts both. Wait for it to finish, or give this run its own database: "
            "HRZEST_TEST_DB=att_test_<name> python -m pytest ...", returncode=3)
    _require_restore_privilege(conn)
    yield conn
    conn.close()


_RESTORE_PRIVILEGE_HELP = (
    "The test harness restores the database after every test with triggers off "
    "(SET session_replication_role = replica), and the role it connects as ({role!r}) may not do that.\n"
    "Fix it once, on the TEST server only -- never give the app's runtime role superuser:\n"
    "  1. Create the split roles:  PG_ADMIN_USER=postgres PG_ADMIN_PASS=... HRZEST_OWNER_ROLE=hrzest_owner "
    "HRZEST_OWNER_PASS=... HRZEST_APP_ROLE=hrzest_app HRZEST_APP_PASS=... python scripts/provision_db_roles.py\n"
    "  2. As postgres (PostgreSQL 15+):  GRANT SET ON PARAMETER session_replication_role TO hrzest_owner;\n"
    "  3. Run pytest with DB_USER=hrzest_app DB_OWNER_USER=hrzest_owner DB_OWNER_PASS=...\n"
    "  python scripts/test_db_doctor.py shows which server, database and role this run uses.\n"
    "(PostgreSQL {version}: before 15 only a superuser can set this parameter -- use a disposable local instance.)"
)


def _require_restore_privilege(conn):
    """Roadmap HR-07: without this check every single test failed at teardown
    with "permission denied to set parameter session_replication_role" (59
    teardown errors in one onboarding run). Stop once, up front, with the fix."""
    import psycopg2
    cur = conn.cursor()
    try:
        cur.execute("SET session_replication_role = replica")
        cur.execute("SET session_replication_role = DEFAULT")
    except psycopg2.errors.InsufficientPrivilege:
        cur.execute("SELECT current_user, current_setting('server_version')")
        role, version = cur.fetchone()
        cur.close()
        conn.close()
        pytest.exit(_RESTORE_PRIVILEGE_HELP.format(role=role, version=version), returncode=3)
    cur.close()


@pytest.fixture(scope="session", autouse=True)
def _init_test_db(db_engine):
    """Run init_db() once per test session to set up schema in att_test."""
    with flask_app.app_context():
        from app import init_db
        init_db()
    # Clear transient state tables so stale data from prior runs doesn't bleed in
    cur = db_engine.cursor()
    cur.execute("DELETE FROM login_attempts WHERE 1=1")
    # init_db() only marks setup_done=1 when ADMIN_PASSWORD is set in the
    # environment (it seeds an admin from env, then marks setup complete
    # since one now exists) -- CI's pytest job doesn't set that var, so on
    # a fresh database setup_done stays 0 and every test that logs in via
    # the real /login POST route (rather than the session_transaction
    # bypass some test files use) gets redirected to /setup before its
    # credentials are even checked. Tests assume setup is already done
    # (see test_auth_blueprint.py's test_get_when_setup_done_redirects_to_login),
    # so make that true directly instead of depending on env-var seeding.
    cur.execute("UPDATE company_settings SET setup_done=1 WHERE setup_done=0")
    cur.close()
    # Register the test schema as an unlimited/all-features tenant so the
    # rest of the suite (which knows nothing about pricing tiers) isn't
    # affected by utils/plan_limits.py's employee-count/feature enforcement
    # -- same reasoning as MANDATORY_LOGIN_MFA being force-disabled above.
    # tests/test_plan_limits.py exercises the actual tier behavior directly.
    from app import init_master_db
    init_master_db()
    cur = db_engine.cursor()
    cur.execute("SELECT 1 FROM att_master.tenants WHERE db_name=%s", (os.environ["DB_NAME"],))
    if not cur.fetchone():
        cur.execute(
            "INSERT INTO att_master.tenants (company_name, subdomain, db_name, plan, status) "
            "VALUES (%s, %s, %s, 'enterprise', 'active')",
            ("Test Co", "att-test-suite", os.environ["DB_NAME"]),
        )
    # A new company only gets Administrator and Employee; the suite's
    # company stands in for one made before that, which keeps the old HR
    # and Manager roles as custom roles -- the suite's "hr"/"manager"
    # sessions rely on them.
    from migrations.column_migrations import LEGACY_ROLE_KEYS, ensure_legacy_role
    for role_key in LEGACY_ROLE_KEYS:
        ensure_legacy_role(cur, role_key)
    cur.close()


@pytest.fixture(scope="session", autouse=True)
def _reset_login_attempts(db_engine, _init_test_db):
    """Clear login_attempts before the session starts.

    att_test is a persistent database, not recreated per run — tests that
    intentionally trigger failed logins (wrong password, unknown user)
    accumulate failed_count across every past run. Once a hardcoded test
    identifier crosses _LOGIN_MAX_ATTEMPTS, locked_until gets set and never
    clears (only a *successful* login clears it, which these tests never
    do), so a run days later can spuriously fail on an unrelated assertion
    because the login page renders "Account locked" instead of "Invalid
    credentials". Depends on _init_test_db so the table already exists.
    """
    cur = db_engine.cursor()
    cur.execute("DELETE FROM login_attempts")
    cur.close()


@pytest.fixture(scope="session", autouse=True)
def _reset_attendance_lockouts(db_engine, _init_test_db):
    """Clear attendance_lockouts before the session starts -- same
    persistent-database problem _reset_login_attempts (above) solves, for a
    different table. utils/attendance_utils.py's record_attendance_failure()
    accumulates failed_count per (employee_id, date) with no per-test
    cleanup anywhere in this suite; tests/test_attendance_checkin.py's kiosk
    fingerprint/face-mismatch tests call it against the shared TST001
    identifier for *today's real calendar date*, so failed_count keeps
    climbing across every run made on the same day until it crosses
    ATTENDANCE_LOCKOUT_MAX_ATTEMPTS -- at which point every other test that
    checks TST001 in for today (anything hitting /api/attendance/checkin or
    the web /attendance route) starts failing with a stale lockout message
    instead of exercising the behavior it's actually testing.
    """
    cur = db_engine.cursor()
    cur.execute("DELETE FROM attendance_lockouts")
    cur.close()


# Rows the seed_* fixtures below create, keyed by the identities they use.
_FIXTURE_EMPLOYEES = ("TST001", "TST002")
_FIXTURE_ADMINS = ("test_admin", "test_hr_admin", "test_manager_admin")


@pytest.fixture(scope="session", autouse=True)
def _purge_stale_fixture_rows(db_engine, _init_test_db):
    """Remove rows a previous, interrupted run left behind, BEFORE the
    baseline snapshot is taken.

    _reset_db_after_test restores every test to _db_baseline_snapshot, which
    is whatever the database held when this session started. A run killed
    mid-test (Ctrl+C, a crash, a timeout) skips fixture teardown, so its
    seed rows stay in att_test, the next session snapshots them as
    "baseline", and every test restores them. Seen twice: a TST001 left with
    force_pin_change=1 failed 175 employee-login tests with KeyError 'token',
    and SOC users left behind failed every SOC console test with "That
    username already exists". Delete exactly those fixture identities, and
    nothing a real seed (init_db, the tenant registry) creates.
    """
    cur = db_engine.cursor()
    ids = list(_FIXTURE_EMPLOYEES + _FIXTURE_ADMINS)
    cur.execute("DELETE FROM api_tokens WHERE identity = ANY(%s)", (ids,))
    cur.execute("DELETE FROM employees WHERE employee_id = ANY(%s)", (list(_FIXTURE_EMPLOYEES),))
    cur.execute("DELETE FROM admin_users WHERE username = ANY(%s)", (list(_FIXTURE_ADMINS),))
    # tests/test_soc_console.py's make_user() passes created_by="test".
    cur.execute("SELECT to_regclass('att_master.soc_users')")
    if cur.fetchone()[0] is not None:
        cur.execute("DELETE FROM att_master.soc_users WHERE created_by = 'test'")
    # Nothing seeds notifications (only runtime code in utils/helpers.py
    # inserts them), so the baseline holds none. Admin notifications carry no
    # employee_id, so they can't be matched to fixture identities -- clear the
    # table. Seen: two "New Support Ticket" rows left by an interrupted
    # test_tickets_coverage run made test_notifications_flow count 3 admin
    # notifications instead of 1 in every later session on that database.
    cur.execute("DELETE FROM notifications")
    # tests/test_siem_ingest.py seeds att_master.siem_events directly and its
    # ERROR findings emit into public.security_events (an append-only chain);
    # an interrupted run would leave both behind and shift every later SIEM
    # count. Detection cooldowns (detection_state) expire on their own, but a
    # claim written moments before a kill makes the next run's rules silent.
    for stmt in ("DELETE FROM public.security_events WHERE event_type LIKE 'detection.siem%'",
                 "DELETE FROM att_master.siem_events",
                 "DELETE FROM att_master.siem_collectors",
                 "DELETE FROM public.detection_state WHERE rule LIKE 'siem%'"):
        try:
            cur.execute(stmt)
        except Exception as _e:
            print(f"_purge_stale_fixture_rows: {_e}")
    cur.close()


# ── Per-test database isolation ──────────────────────────────────────────────
# The suite previously shared one persistent att_test database across every
# test with no reset between tests -- rows (and mutated config: several
# tests POST to /settings and never revert it) leaked from one test into the
# next, making the *number* of failures depend on run order: 256 failures
# running the whole suite in one process vs. 124 running the same tests
# split into two, with individual failures passing when run alone (see the
# audit). Fixed below by snapshotting every table's full row contents right
# after one-time baseline setup finishes, then restoring that exact
# snapshot after every single test, pass or fail.
#
# Deliberately NOT done by wrapping each test in one shared connection/
# transaction that rolls back at teardown (the other standard approach for
# this kind of problem): this app has both a real background writer thread
# (utils/async_writer.py, started unconditionally at import -- neutralized
# for tests above via set_synchronous_mode, which was needed for this
# reason regardless of which approach was used) AND a genuine multi-thread
# concurrency test (test_seats.py's
# test_concurrent_signups_at_cap_only_one_succeeds, which spawns two real
# threads racing two independent real connections against a row lock to
# prove only one wins). Forcing every get_db_connection() call during a
# test onto one shared connection would break that test outright and would
# need permanent special-casing for every future concurrency test. Snapshot/
# restore instead leaves the app's normal connection pooling completely
# untouched -- every test still gets real, independent, autocommit
# connections exactly as production does; only the *starting data* is reset.
_BASELINE_SCHEMAS = ("public", "att_master")


def _list_tables(cur, schema):
    cur.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema=%s AND table_type='BASE TABLE'",
        (schema,),
    )
    return [r[0] for r in cur.fetchall()]


def _list_user_schemas(cur):
    """Every non-system schema currently in the database -- used to detect
    a schema created mid-test (e.g. blueprints/org.py's
    create_tenant_schema(), exercised by the org/platform-admin
    provisioning tests) so it can be dropped at teardown instead of
    accumulating for the rest of the run."""
    cur.execute(
        "SELECT schema_name FROM information_schema.schemata "
        r"WHERE schema_name NOT LIKE 'pg\_%' ESCAPE '\' AND schema_name != 'information_schema'"
    )
    return set(r[0] for r in cur.fetchall())


def _serial_columns(cur, schema, table):
    """[(column_name, sequence_name), ...] for every column in schema.table
    backed by a sequence (SERIAL/BIGSERIAL/IDENTITY) -- needed because
    TRUNCATE ... RESTART IDENTITY resets the sequence to its start, but
    _restore_snapshot() below then re-inserts baseline rows WITH their
    original id values (bypassing nextval() entirely). Left unfixed, the
    sequence and the actual max id in the table fall out of sync -- the
    very next auto-increment insert in the NEXT test would collide with a
    baseline row's id and fail with a duplicate-key error. See
    _target_setvals() below."""
    cur.execute(
        "SELECT column_name, pg_get_serial_sequence(%s, column_name) "
        "FROM information_schema.columns WHERE table_schema=%s AND table_name=%s",
        (f"{schema}.{table}", schema, table),
    )
    return [(col, seq) for col, seq in cur.fetchall() if seq]


def _target_setvals(cols, rows, serial_cols):
    """[(sequence_name, value, is_called), ...] -- the exact setval() args
    each serial column needs after this table is truncated and its baseline
    rows re-inserted. Computed once in Python from the already-fetched
    baseline snapshot (max of the captured column, or 1/not-called for an
    empty table) instead of a round-trip SELECT MAX(...) per column per
    restore -- restoring the same frozen snapshot every time means this
    value can never change between calls."""
    out = []
    for col, seq in serial_cols:
        idx = cols.index(col)
        values = [row[idx] for row in rows if row[idx] is not None]
        if values:
            out.append((seq, max(values), True))
        else:
            out.append((seq, 1, False))
    return out


def _snapshot_schema(cur, schema):
    """{table_name: (column_names, [row_tuples], serial_columns)} for every
    base table in `schema`, captured in the table's natural column order.
    schema/table names come from information_schema, never request/test
    input."""
    snap = {}
    for table in _list_tables(cur, schema):
        cur.execute(f'SELECT * FROM "{schema}"."{table}"')  # nosec B608 -- identifiers sourced from information_schema, not external input
        cols = [d[0] for d in cur.description]
        snap[table] = (cols, cur.fetchall(), _serial_columns(cur, schema, table))
    return snap


def _restore_snapshot(cur, schema_snapshots, extra_schemas):
    """Empty every table across the snapshotted schemas, re-insert exactly
    the rows captured in schema_snapshots, then re-sync every serial
    column's sequence in one combined round trip (see _target_setvals()
    above -- one setval() per column was the dominant per-test cost; a
    single statement chaining all of them cut this fixture's per-test
    overhead by roughly 3x). Drops any schema created mid-test that wasn't
    part of the baseline.

    Tables are emptied with DELETE, not TRUNCATE (QA TEST-05): TRUNCATE
    gives every table and index a brand-new data file and deletes the old
    one, which across ~2,700 tests meant over a million file creates and
    deletes per run -- checkpoints spent an hour fsyncing them, and on
    Windows one such fsync racing a delete PANICked the local Postgres into
    a recovery lasting many hours. DELETE keeps the files. FK checks and
    triggers are off (session_replication_role=replica) only while the
    tables are emptied and refilled, so the order doesn't matter; the
    setval() calls below take the place of RESTART IDENTITY.

    When the test process itself runs as the RESTRICTED runtime role (the
    DB-role-split verification -- tests/test_db_role_split.py, run with
    DB_USER=<runtime>), SET session_replication_role needs superuser and
    snapshot restore cannot work at all. In that mode the restore is
    skipped: that suite seeds and cleans up its own rows and does not rely
    on the baseline restore (its own docstring says so)."""
    for schema in extra_schemas:
        cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')  # nosec B608 -- schema name sourced from information_schema, not external input

    try:
        cur.execute("SET session_replication_role = replica")
    except psycopg2.errors.InsufficientPrivilege:
        return  # restricted-role mode: restore unsupported, see docstring
    try:
        deletes = "; ".join(
            f'DELETE FROM "{schema}"."{table}"'
            for schema, snap in schema_snapshots.items()
            for table in snap
        )
        if deletes:
            cur.execute(deletes)  # nosec B608 -- table list built entirely from information_schema, never external input
        for schema, snap in schema_snapshots.items():
            for table, (cols, rows, _serial_cols) in snap.items():
                if rows:
                    col_list = ", ".join(f'"{c}"' for c in cols)
                    placeholders = ", ".join(["%s"] * len(cols))
                    insert_sql = (
                        f'INSERT INTO "{schema}"."{table}" ({col_list}) VALUES ({placeholders})'
                    )  # nosec B608 -- schema/table/columns sourced from information_schema; row values are fully parameterized
                    cur.executemany(insert_sql, rows)
    finally:
        cur.execute("SET session_replication_role = DEFAULT")

    setval_args = []
    for schema, snap in schema_snapshots.items():
        for table, (cols, rows, serial_cols) in snap.items():
            setval_args.extend(_target_setvals(cols, rows, serial_cols))

    if setval_args:
        select_list = ", ".join(["setval(%s, %s, %s)"] * len(setval_args))
        flat_params = [v for triple in setval_args for v in triple]
        cur.execute(f"SELECT {select_list}", flat_params)  # nosec B608 -- fixed setval(...) template repeated N times; every value is a bound param


@pytest.fixture(scope="session")
def _db_baseline_snapshot(db_engine, _init_test_db, _reset_login_attempts, _reset_attendance_lockouts,
                          _purge_stale_fixture_rows):
    """Captured once, after every one-time baseline fixture above has run
    (schema/table creation, seeded company_settings/admin/tenant-registry
    rows, and the one-time login_attempts/attendance_lockouts clears) --
    this is the exact state every single test should start from, and the
    exact state every single test's teardown restores.
    """
    cur = db_engine.cursor()
    snap = {schema: _snapshot_schema(cur, schema) for schema in _BASELINE_SCHEMAS}
    baseline_schemas = _list_user_schemas(cur)
    cur.close()
    return snap, baseline_schemas


@pytest.fixture(autouse=True)
def _reset_db_after_test(db_engine, _db_baseline_snapshot):
    """Restore the exact baseline snapshot after every test, pass or fail --
    teardown-only; no setup step is needed since the previous test's own
    teardown (or, for the very first test, _db_baseline_snapshot itself)
    already leaves the database in the correct starting state.
    """
    yield
    snap, baseline_schemas = _db_baseline_snapshot
    cur = db_engine.cursor()
    try:
        extra_schemas = _list_user_schemas(cur) - baseline_schemas
        _restore_snapshot(cur, snap, extra_schemas)
    finally:
        # Always closed and caches always cleared, even when the restore fails,
        # so one broken teardown can't leave state behind for the next test.
        cur.close()
        _clear_process_caches()


def _clear_process_caches():
    """The restore above (and fixtures that write with raw SQL) changes rows
    behind the app's back, so anything the app cached in-process from those
    rows is stale afterwards -- e.g. a test turning face check-in off would
    leave `face_enabled` cached for whichever test pytest-randomly runs next
    (QA TEST-03). Same reason for the TOTP cache: seed_admin reuses one
    username across the suite, so a stale "MFA enabled" entry would leak."""
    import blueprints.platform_admin as platform_admin
    from utils import helpers, plan_limits
    from utils.totp import clear_totp_cache_for_tests
    from utils.ai_assistant import reset_backend_health
    reset_backend_health()
    helpers.invalidate_settings_cache()
    helpers.invalidate_pending_counts_cache()
    helpers.invalidate_companies_cache()
    helpers._onboarding_cache.clear()
    plan_limits.invalidate_rate_paise_cache()
    plan_limits.invalidate_extra_cost_cache()
    platform_admin._employee_count_cache.clear()
    clear_totp_cache_for_tests()


# A fixed "at the office" coordinate for check-in tests. Offices are per
# company (company_settings.office_lat/lon); tests that enforce the geofence
# set the company's office to this point.
TEST_OFFICE = {"lat": 17.494664737165042, "lon": 78.40496618113566}


@pytest.fixture(autouse=True)
def _platform_admin_rows_not_required(request, monkeypatch):
    """Most tests build a super-admin session for a username that has no
    platform_admins row. The per-request "operator still exists and the
    password hasn't been reset since sign-in" check is stubbed for them;
    tests marked real_platform_admin_check exercise the real one."""
    if request.node.get_closest_marker("real_platform_admin_check"):
        return
    import blueprints.platform_admin as _pa
    monkeypatch.setattr(_pa, "_platform_admin_session_current", lambda _u, _v: True)


def bind_oauth_state(client, state):
    """Give the test client the browser-binding cookie that /oauth_login and
    /create_org/<provider> set at the start of a real flow (security review
    2026-11-20: the callback refuses a state its browser didn't start)."""
    from utils.oauth_client import BIND_COOKIE, state_binding
    with flask_app.app_context():
        value = state_binding(state)
    client.set_cookie(BIND_COOKIE, value)


@pytest.fixture
def razorpay_demo_mode(monkeypatch):
    """No Razorpay keys for this test, whatever the developer's local .env
    holds. CI has none, and the billing/seats/auto-debit/dunning tests are
    written for that demo branch -- with a real rzp_test_ key loaded they
    stop taking it (and would call the Razorpay sandbox). utils/
    razorpay_utils.py reads its keys once at import, so its module copies
    are what get blanked; tests that need the live branch still monkeypatch
    razorpay_configured on top of this. Production code is untouched."""
    import utils.razorpay_utils as rz
    monkeypatch.setattr(rz, "_KEY_ID", "")
    monkeypatch.setattr(rz, "_KEY_SECRET", "")
    monkeypatch.setattr(rz, "_WEBHOOK_SECRET", "")


@pytest.fixture
def app_gps_checkin_on(db_engine):
    """Turns on the mobile app's location-only check-in
    (company_settings.app_gps_checkin). The default test company has QR
    and face enabled, so /api/employee/checkin refuses it otherwise (QA
    NV-18). For tests that exercise that endpoint itself; the per-test
    snapshot restore puts the setting back."""
    from utils.helpers import invalidate_settings_cache
    cur = db_engine.cursor()
    cur.execute("UPDATE company_settings SET app_gps_checkin=1")
    cur.close()
    invalidate_settings_cache()


@pytest.fixture
def client():
    flask_app.config["TESTING"] = True   # disables CSRF check + rate limits
    flask_app.config["WTF_CSRF_ENABLED"] = False
    flask_app.config["SESSION_COOKIE_SECURE"] = False
    flask_app.config["RATELIMIT_ENABLED"] = False  # Flask-Limiter 3.x flag
    with flask_app.test_client() as c:
        yield c


@pytest.fixture
def signed_qr():
    """Returns a signed_qr(emp_id) callable that signs an employee_id the
    same way qr_generator.generate_qr() does, for tests that POST a QR
    check-in payload (auth_combo in qr_only/qr_face/qr_fingerprint) --
    blueprints/attendance.py now runs every such employee_id through
    qr_generator.verify_qr_value(), which requires the "{emp_id}.{signature}"
    format, not a bare employee_id. Reuses the real signing function (not a
    reimplementation) so this can never drift from production behavior.
    Works even for an employee_id that doesn't exist in the DB -- signing is
    a pure HMAC over the string, independent of whether the employee is
    real, which is exactly what a negative-case test (e.g. an unknown
    employee ID) needs to reach the app's own "employee not found" check
    instead of failing at signature verification."""
    from qr_generator import _qr_signature

    def _sign(emp_id):
        return f"{emp_id}.{_qr_signature(emp_id)}"
    return _sign


@pytest.fixture
def seed_admin(db_engine):
    """Insert a test admin user; clean up after the test.

    Also clears any login_attempts row for "test_admin" on every use, not
    just once per session (see _reset_login_attempts above) -- this
    identifier is shared across the whole suite, and _LOGIN_MAX_ATTEMPTS=3
    is low enough that a handful of legitimate wrong-password tests
    elsewhere in a 1900+-test run can accumulate a real 15-minute lockout
    partway through, silently breaking every subsequent test that expects
    a plain POST /login to succeed (assertions failing with a 302
    back to the login page instead of the expected 200/redirect-to-admin).
    A session-scoped one-time reset only guards against stale state from a
    *previous* run; it does nothing once a run's own tests start
    accumulating failures again during that same run.
    """
    from utils.auth import generate_password_hash
    cur = db_engine.cursor()
    cur.execute("DELETE FROM login_attempts WHERE identifier='test_admin'")
    cur.execute(
        "INSERT INTO admin_users (username, password, email) VALUES (%s,%s,%s) "
        "ON CONFLICT (username) DO UPDATE SET password=EXCLUDED.password, email=EXCLUDED.email",
        ("test_admin", generate_password_hash("Kettle@Orbit-2026"), "admin@test.local"),
    )
    yield {"username": "test_admin", "password": "Kettle@Orbit-2026"}
    cur.execute("DELETE FROM admin_users WHERE username='test_admin'")
    cur.close()


@pytest.fixture
def seed_employee(db_engine):
    """Insert a test employee; clean up after the test.

    Also clears any login_attempts row for "TST001" on every use -- same
    shared-identifier lockout risk as seed_admin above."""
    from utils.auth import generate_password_hash
    cur = db_engine.cursor()
    cur.execute("DELETE FROM login_attempts WHERE identifier='TST001'")
    cur.execute(
        "INSERT INTO employees (employee_id, name, email, password, force_pin_change) "
        "VALUES (%s,%s,%s,%s,0) ON CONFLICT (employee_id) DO UPDATE SET name=EXCLUDED.name, "
        "email=EXCLUDED.email, password=EXCLUDED.password, force_pin_change=0",
        ("TST001", "Test Employee", "emp@test.local", generate_password_hash("Wobble@Lantern-9")),
    )
    yield {"employee_id": "TST001", "password": "Wobble@Lantern-9", "name": "Test Employee"}
    cur.execute("DELETE FROM employees WHERE employee_id='TST001'")
    cur.execute("DELETE FROM api_tokens WHERE identity='TST001'")
    cur.close()


@pytest.fixture
def seed_hr_admin(db_engine):
    """Insert a test HR-role admin_users account; clean up after the test.
    Mirrors seed_admin above but role='hr' -- for tests of the
    assigned_hr_username scoping added to attendance/leave/tickets/
    performance/onboarding/payroll (see utils/helpers.py's
    hr_scope_column/hr_scope_subquery/hr_scope_denied)."""
    from utils.auth import generate_password_hash, HR_ROLE
    cur = db_engine.cursor()
    cur.execute("DELETE FROM login_attempts WHERE identifier='test_hr_admin'")
    cur.execute(
        "INSERT INTO admin_users (username, password, role, email, is_active) VALUES (%s,%s,%s,%s,1) "
        "ON CONFLICT (username) DO UPDATE SET password=EXCLUDED.password, role=EXCLUDED.role, "
        "email=EXCLUDED.email, is_active=1",
        ("test_hr_admin", generate_password_hash("Kettle@Orbit-2026"), HR_ROLE, "hr@test.local"),
    )
    yield {"username": "test_hr_admin", "password": "Kettle@Orbit-2026"}
    cur.execute("DELETE FROM admin_users WHERE username='test_hr_admin'")
    cur.close()


@pytest.fixture
def seed_assigned_employee(db_engine, seed_hr_admin):
    """A second test employee whose assigned_hr_username is seed_hr_admin's
    username -- pairs with seed_employee (TST001, left unassigned) so an
    HR-scoping test can seed one employee IN scope and one OUT of scope."""
    from utils.auth import generate_password_hash
    cur = db_engine.cursor()
    cur.execute("DELETE FROM login_attempts WHERE identifier='TST002'")
    cur.execute(
        "INSERT INTO employees (employee_id, name, email, password, force_pin_change, assigned_hr_username) "
        "VALUES (%s,%s,%s,%s,0,%s) "
        "ON CONFLICT (employee_id) DO UPDATE SET assigned_hr_username=EXCLUDED.assigned_hr_username, "
        "name=EXCLUDED.name, email=EXCLUDED.email, password=EXCLUDED.password, force_pin_change=0",
        ("TST002", "Test Assigned Employee", "emp2@test.local",
         generate_password_hash("Wobble@Lantern-9"), seed_hr_admin["username"]),
    )
    yield {"employee_id": "TST002", "password": "Wobble@Lantern-9", "name": "Test Assigned Employee"}
    cur.execute("DELETE FROM employees WHERE employee_id='TST002'")
    cur.execute("DELETE FROM api_tokens WHERE identity='TST002'")
    cur.close()


@pytest.fixture
def seed_manager_admin(db_engine):
    """Insert a test manager-role admin_users account; clean up after the
    test. Mirrors seed_hr_admin above but role='manager' -- for tests of
    the employees.manager_id scoping added to leave/resignation/overtime
    (see utils/helpers.py's manager_scope_column/manager_scope_subquery/
    manager_scope_denied)."""
    from utils.auth import generate_password_hash, MANAGER_ROLE
    cur = db_engine.cursor()
    cur.execute("DELETE FROM login_attempts WHERE identifier='test_manager_admin'")
    cur.execute(
        "INSERT INTO admin_users (username, password, role, email, is_active) VALUES (%s,%s,%s,%s,1) "
        "ON CONFLICT (username) DO UPDATE SET password=EXCLUDED.password, role=EXCLUDED.role, "
        "email=EXCLUDED.email, is_active=1",
        ("test_manager_admin", generate_password_hash("Kettle@Orbit-2026"), MANAGER_ROLE, "manager@test.local"),
    )
    yield {"username": "test_manager_admin", "password": "Kettle@Orbit-2026"}
    cur.execute("DELETE FROM admin_users WHERE username='test_manager_admin'")
    cur.close()


@pytest.fixture
def seed_direct_report(db_engine, seed_manager_admin):
    """A third test employee whose manager_id is seed_manager_admin's
    username -- pairs with seed_employee (TST001) and seed_assigned_employee
    (TST002) so a manager-scoping test can seed one employee IN scope and
    one OUT of scope."""
    from utils.auth import generate_password_hash
    cur = db_engine.cursor()
    cur.execute("DELETE FROM login_attempts WHERE identifier='TST003'")
    cur.execute(
        "INSERT INTO employees (employee_id, name, email, password, force_pin_change, manager_id) "
        "VALUES (%s,%s,%s,%s,0,%s) "
        "ON CONFLICT (employee_id) DO UPDATE SET manager_id=EXCLUDED.manager_id",
        ("TST003", "Test Direct Report", "emp3@test.local",
         generate_password_hash("Wobble@Lantern-9"), seed_manager_admin["username"]),
    )
    yield {"employee_id": "TST003", "password": "Wobble@Lantern-9", "name": "Test Direct Report"}
    cur.execute("DELETE FROM employees WHERE employee_id='TST003'")
    cur.execute("DELETE FROM api_tokens WHERE identity='TST003'")
    cur.close()


# ── Environment shim: face_recognition may be uninstalled ───────────────────
# dlib (face_recognition's only hard dependency) has no prebuilt wheel for
# Windows/py3.12 and needs a working MSVC+CMake toolchain to build, so dev
# machines and CI runners without that toolchain cannot install it. The
# production Podman image has it; tests that touch face matching monkeypatch
# utils.face_utils.face_recognition anyway, so give those tests a stub object
# to patch when the real library is absent. Tests that assert the real
# library's presence (tests/test_face_utils.py::TestModuleAvailabilityFlag)
# skip themselves in that case.
def _install_face_stub_if_missing():
    import utils.face_utils as _fu
    if _fu.face_recognition is not None:
        return
    stub = types.SimpleNamespace(  # attrs patched per-test
        load_image_file=lambda *a, **k: None,
        face_encodings=lambda *a, **k: [],
        face_locations=lambda *a, **k: [],
        compare_faces=lambda *a, **k: [False],
        face_distance=lambda *a, **k: [1.0],
    )
    _fu.face_recognition = stub
    _fu._face_recognition_available = True
    # Split modules re-import the name from utils.face_utils; refresh those
    # module attributes too so monkeypatch/mocker.patch can patch them there.
    import sys as _sys
    for mod_name, mod in list(_sys.modules.items()):
        if mod_name.startswith(("blueprints.", "utils.")) and getattr(mod, "face_recognition", "missing") is None:
            mod.face_recognition = stub
            if getattr(mod, "_face_recognition_available", None) is False:
                mod._face_recognition_available = True


_install_face_stub_if_missing()


def _skip_if_no_face_recognition():
    import utils.face_utils as _fu
    if not _fu._face_recognition_available:
        pytest.skip("face_recognition (dlib) not installed in this environment")


@pytest.fixture
def totp_setup(monkeypatch):
    """Walks an admin session through linking an authenticator, which
    needs a code emailed to the account first (security review 2026-11-27,
    item 4): asks for the code, catches the email, sends the code back, and
    returns the setup answer with the QR and secret. The codes sent are in
    totp_setup.sent."""
    import blueprints.admin_views.email_settings as email_settings
    sent = []
    monkeypatch.setattr(email_settings, "send_totp_setup_email",
                        lambda to_email, username, code: sent.append(code) or True)

    def setup(client):
        data = client.get("/api/settings/2fa/setup").get_json()
        if data.get("email_code_required"):
            client.post("/api/settings/2fa/setup", json={"send": True})
            data = client.post("/api/settings/2fa/setup", json={"email_code": sent[-1]}).get_json()
        return data
    setup.sent = sent
    return setup
