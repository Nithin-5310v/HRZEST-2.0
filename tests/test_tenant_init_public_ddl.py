"""The platform-wide `public.*` tables are created only during the base
(public) init -- never when a tenant schema is initialised.

Those tables (banned_cidrs, banned_devices, device_sightings, session_cutoff)
live in `public` and are written `public.<name>` explicitly. Under the F01 DB
role split a tenant's DDL runs as the scoped provisioner, which does not own
public's tables; issuing `CREATE INDEX ... ON public.banned_cidrs` there raised
"must be owner of table banned_cidrs" and broke signup. `_init_core_tables` now
gates that block on `current_schema() = 'public'`, so it runs for the base init
(owner, in public) and is skipped for every tenant init.

This drives the real `_init_core_tables` with a recording fake cursor, so it
needs no database -- it checks exactly which statements are issued.
"""
from migrations.core_tables import _init_core_tables


class _FakeCursor:
    """Records every statement; answers the handful of SELECTs the function
    runs. `current_schema()` returns whatever schema the test is simulating;
    the COUNT(*) probes return 0 so the seed branches run (more recorded
    statements, never fewer), exercising the whole function body."""

    def __init__(self, schema):
        self._schema = schema
        self.sql = []
        self._last = ""

    def execute(self, query, *args, **kwargs):
        self._last = query
        self.sql.append(query)

    def executemany(self, query, *args, **kwargs):
        # Seed rows (leave_types, break_config, ...) go through executemany;
        # record it the same way so the assertions see every statement.
        self._last = query
        self.sql.append(query)

    def fetchone(self):
        if "current_schema" in self._last:
            return (self._schema,)
        return (0,)

    def close(self):
        pass


class _FakeDB:
    def commit(self):
        pass

    def rollback(self):
        pass


# The statements that must appear only for the public init.
PUBLIC_ONLY = (
    "public.banned_cidrs",
    "idx_banned_cidrs_gist",
    "public.banned_devices",
    "public.device_sightings",
    "idx_device_sightings_ip",
    "public.session_cutoff",
)


def _run(schema):
    cur = _FakeCursor(schema)
    _init_core_tables(cur, _FakeDB())
    return "\n".join(cur.sql)


def test_public_init_creates_the_platform_wide_tables():
    sql = _run("public")
    for needle in PUBLIC_ONLY:
        assert needle in sql, f"public init should create {needle}"


def test_tenant_init_skips_the_platform_wide_tables():
    sql = _run("att_acme")
    for needle in PUBLIC_ONLY:
        assert needle not in sql, f"tenant init must not touch {needle}"
    # The exact statement the scoped provisioner could not run.
    assert "ON public.banned_cidrs" not in sql


def test_tenant_init_still_creates_the_per_tenant_tables():
    # The guard must skip only the public.* block, not the ordinary per-schema
    # tables, which a tenant very much needs.
    sql = _run("att_acme")
    assert "CREATE TABLE IF NOT EXISTS employees" in sql
    assert "CREATE TABLE IF NOT EXISTS attendance" in sql
