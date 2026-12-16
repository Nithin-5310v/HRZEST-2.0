"""Least-privilege database roles (database.owner_privileges /
grant_runtime_privileges / scripts/provision_db_roles.py).

These only mean something when the suite is run with the split configured --
DB_USER = restricted runtime role, DB_OWNER_USER = owner role (see
docs/SECURITY_HARDENING.md, "Database roles") -- so they skip otherwise. CI runs
them in a dedicated job (.github/workflows/deploy.yml, `test-role-split`), which
fails if any of them is skipped.
"""
import os

import psycopg2
import pytest

import database

requires_split = pytest.mark.skipif(
    not database.owner_role_configured(),
    reason="DB_OWNER_USER split not configured",
)


@pytest.fixture
def runtime():
    """A raw connection as the restricted runtime role (what request
    handlers use), autocommit like the app's pool."""
    conn = psycopg2.connect(
        host=os.environ["DB_HOST"], port=int(os.environ.get("DB_PORT", "5432")),
        user=os.environ["DB_USER"], password=os.environ.get("DB_PASS", ""), dbname=os.environ["DB_NAME"])
    conn.autocommit = True
    yield conn.cursor()
    conn.close()


def _denied(cur, sql, *params):
    with pytest.raises(psycopg2.errors.InsufficientPrivilege):
        cur.execute(sql, params)


@requires_split
class TestRuntimeRoleIsNotAnOwner:
    def test_not_superuser_and_cannot_create_roles(self, runtime):
        runtime.execute("SELECT rolsuper, rolcreaterole, rolcreatedb FROM pg_roles WHERE rolname=current_user")
        assert runtime.fetchone() == (False, False, False)

    def test_cannot_run_ddl(self, runtime):
        _denied(runtime, "CREATE TABLE should_not_exist (id int)")
        _denied(runtime, "ALTER TABLE employees ADD COLUMN sneaky text")
        _denied(runtime, "DROP TABLE employees")
        _denied(runtime, "CREATE SCHEMA sneaky")

    def test_cannot_drop_the_audit_triggers(self, runtime):
        _denied(runtime, "DROP TRIGGER trg_audit_logs_immutable ON audit_logs")
        _denied(runtime, "ALTER TABLE audit_logs DISABLE TRIGGER ALL")

    def test_normal_dml_works(self, runtime):
        runtime.execute("SELECT COUNT(*) FROM employees")
        runtime.fetchone()
        runtime.execute("INSERT INTO login_attempts (identifier, attempt_type, failed_count) "
                        "VALUES ('rolesplit','admin',1) ON CONFLICT DO NOTHING")


@requires_split
class TestAuditTablesAreAppendOnlyForRuntime:
    def test_can_insert_and_the_chain_still_works(self, runtime):
        runtime.execute("INSERT INTO audit_logs (actor, action) VALUES ('rolesplit','probe') RETURNING row_hash")
        row_hash = runtime.fetchone()[0]
        assert row_hash and len(row_hash) == 64, \
            "SECURITY DEFINER chain trigger must work for a role with no access to the head table"
        runtime.execute("INSERT INTO security_events (event_type, level, message) "
                        "VALUES ('rolesplit.probe','INFO','x') RETURNING row_hash")
        assert len(runtime.fetchone()[0]) == 64

    def test_no_update_delete_truncate_even_with_the_bypass_guc(self, runtime):
        runtime.execute("SET audit.bypass = 'on'")
        for sql in ("UPDATE audit_logs SET detail='x'", "DELETE FROM audit_logs",
                    "TRUNCATE audit_logs", "UPDATE security_events SET message='x'",
                    "DELETE FROM security_events"):
            _denied(runtime, sql)

    def test_cannot_touch_the_chain_head(self, runtime):
        _denied(runtime, "SELECT * FROM audit_chain_head")
        _denied(runtime, "UPDATE audit_chain_head SET head = repeat('0', 64)")
        _denied(runtime, "DELETE FROM audit_chain_head")

    def test_soc_audit_trail_is_append_only_by_grant(self, runtime):
        """Not only by its trigger: the runtime role holds no UPDATE/DELETE/TRUNCATE at all."""
        runtime.execute("INSERT INTO att_master.soc_audit_log (actor, action) VALUES ('rolesplit','probe')")
        for sql in ("UPDATE att_master.soc_audit_log SET detail='x'", "DELETE FROM att_master.soc_audit_log",
                    "TRUNCATE att_master.soc_audit_log"):
            _denied(runtime, sql)


@requires_split
class TestOwnerContext:
    def test_owner_connections_can_do_ddl_and_runtime_ones_cannot(self):
        with database.owner_privileges():
            conn = database.get_db_connection()
        try:
            cur = conn.cursor()
            cur.execute("SELECT current_user")
            assert cur.fetchone()[0] == os.environ["DB_OWNER_USER"]
            cur.execute("CREATE TABLE _owner_probe (id int)")
            cur.execute("DROP TABLE _owner_probe")
            cur.close()
        finally:
            conn.close()
        rt = database.get_db_connection()
        try:
            cur = rt.cursor()
            cur.execute("SELECT current_user")
            assert cur.fetchone()[0] == os.environ["DB_USER"]
        finally:
            rt.close()

    def test_context_is_reentrant_and_thread_local(self):
        import threading
        seen = {}

        def other():
            seen["in_context"] = database._in_owner_context()

        with database.owner_privileges():
            with database.owner_privileges():
                assert database._in_owner_context()
            assert database._in_owner_context()
            t = threading.Thread(target=other)
            t.start()
            t.join()
        assert not database._in_owner_context()
        assert seen["in_context"] is False


def test_startup_migration_gate_runs_on_the_owner_role(monkeypatch):
    """The gate creates att_master.schema_migrations (DDL), so its connection
    must come from the owner pool too. On the runtime role every boot failed
    with "permission denied for schema att_master" and skipped migrations."""
    from migrations import runner
    gate_depth, migrate_depth = [], []

    def no_gate():
        gate_depth.append(getattr(database._owner_ctx, "depth", 0))
        raise RuntimeError("no advisory locks")  # takes the ungated path

    monkeypatch.setattr(runner, "get_db_connection", no_gate)
    runner.run_startup_migrations(
        lambda: migrate_depth.append(getattr(database._owner_ctx, "depth", 0)),
        lambda: None, lambda: None)
    assert gate_depth == [1]
    assert migrate_depth == [1]
    assert getattr(database._owner_ctx, "depth", 0) == 0


def test_grant_statements_are_pure_and_reject_unsafe_identifiers():
    ok = database.runtime_grant_statements("tenant_acme", "hrzest_app")
    assert any("GRANT USAGE ON SCHEMA \"tenant_acme\"" in s for s in ok)
    assert any("REVOKE UPDATE, DELETE, TRUNCATE" in s and "audit_logs" in s for s in ok)
    assert any("REVOKE UPDATE, DELETE, TRUNCATE" in s and "soc_audit_log" in s for s in ok)
    assert any("audit_chain_head" in s and "REVOKE ALL" in s for s in ok)
    assert database.runtime_grant_statements('x"; DROP SCHEMA public;--', "hrzest_app") == []
    assert database.runtime_grant_statements("public", "bad role") == []


def test_provision_grant_statements_are_pure_and_reject_unsafe_identifiers():
    ok = database.provision_grant_statements("tenant_acme", "hrzest_provision")
    # The provisioner may CREATE in the schema (runtime role may not)...
    assert any('GRANT USAGE, CREATE ON SCHEMA "tenant_acme"' in s for s in ok)
    assert any("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES" in s for s in ok)
    # ...but is still fenced off from the audit trail, exactly like runtime.
    assert any("REVOKE UPDATE, DELETE, TRUNCATE" in s and "audit_logs" in s for s in ok)
    assert any("REVOKE UPDATE, DELETE, TRUNCATE" in s and "security_events" in s for s in ok)
    assert any("REVOKE UPDATE, DELETE, TRUNCATE" in s and "soc_audit_log" in s for s in ok)
    assert any("audit_chain_head" in s and "REVOKE ALL" in s for s in ok)
    # No statement ever grants it write access over the chain head.
    assert not any("audit_chain_head" in s and "GRANT" in s for s in ok)
    assert database.provision_grant_statements('x"; DROP SCHEMA public;--', "hrzest_provision") == []
    assert database.provision_grant_statements("public", "bad role") == []


def test_provision_role_is_dormant_by_default(monkeypatch):
    # Unset (the default) => not configured, and the context manager is a
    # re-entrant no-op that leaves no depth behind.
    monkeypatch.setattr(database, "_PROVISION_USER", "")
    assert database.provision_role_configured() is False
    assert database._in_provision_context() is False
    with database.provision_privileges():
        with database.provision_privileges():
            assert getattr(database._provision_ctx, "depth", 0) == 2
            # still dormant: not configured => context reports False
            assert database._in_provision_context() is False
    assert getattr(database._provision_ctx, "depth", 0) == 0


def test_provision_role_configured_requires_a_distinct_role(monkeypatch):
    monkeypatch.setattr(database, "_PROVISION_USER", database._DB_CONFIG["user"])
    assert database.provision_role_configured() is False
    monkeypatch.setattr(database, "_PROVISION_USER", "hrzest_provision")
    assert database.provision_role_configured() is True


# ── F01 stage 2: the owner-owned SECURITY DEFINER reclaim primitive ──────────
requires_provision_split = pytest.mark.skipif(
    not (database.owner_role_configured() and database.provision_role_configured()),
    reason="DB_PROVISION_USER split not configured",
)


def _connect(user_env, pass_env):
    conn = psycopg2.connect(
        host=os.environ["DB_HOST"], port=int(os.environ.get("DB_PORT", "5432")),
        user=os.environ[user_env], password=os.environ.get(pass_env, ""),
        dbname=os.environ["DB_NAME"])
    conn.autocommit = True
    return conn


@pytest.fixture
def owner_cur():
    """A raw autocommit cursor as the owner role (installs DDL / primitives)."""
    conn = _connect("DB_OWNER_USER", "DB_OWNER_PASS")
    yield conn.cursor()
    conn.close()


@pytest.fixture
def provisioner():
    """A raw autocommit cursor as the scoped provisioner role."""
    conn = _connect("DB_PROVISION_USER", "DB_PROVISION_PASS")
    yield conn.cursor()
    conn.close()


@pytest.fixture
def tenant_reclaim_installed(owner_cur):
    """Install public._hrzest_reclaim_tenant as the owner and let the
    provisioner EXECUTE it -- exactly what migrations.audit_integrity does at
    boot (migrations.audit_integrity.ensure_tenant_reclaim_function)."""
    from migrations import audit_integrity as ai
    prov = os.environ["DB_PROVISION_USER"]
    owner_cur.execute(ai.tenant_reclaim_installer_sql(os.environ["DB_OWNER_USER"]))
    owner_cur.execute("REVOKE ALL ON FUNCTION public._hrzest_reclaim_tenant(text) FROM PUBLIC")
    owner_cur.execute(f'GRANT EXECUTE ON FUNCTION public._hrzest_reclaim_tenant(text) TO "{prov}"')
    return True


@requires_provision_split
def test_reclaim_hands_a_provisioner_made_schema_to_the_owner(
        owner_cur, provisioner, tenant_reclaim_installed):
    """The provisioner stands up a tenant schema, a data table and an audit
    table (owning all three), then calls public._hrzest_reclaim_tenant. After
    that the schema and every table are owner-owned, so the provisioner can
    neither drop the schema nor drop/rewrite the audit table -- even though it
    created them. This is the whole point of the F01 stage-2 cutover."""
    owner = os.environ["DB_OWNER_USER"]
    schema = "rolesplit_prov_it"
    owner_cur.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
    try:
        # Provisioner stands up a schema it owns, with a data table and an
        # audit table, and while it owns them it can mutate them.
        provisioner.execute(f"CREATE SCHEMA {schema}")
        provisioner.execute(f"CREATE TABLE {schema}.employees (id bigserial PRIMARY KEY, name text)")
        provisioner.execute(
            f"CREATE TABLE {schema}.audit_logs "
            "(id bigserial PRIMARY KEY, actor text, action text, created_at timestamptz DEFAULT now())")
        provisioner.execute(f"INSERT INTO {schema}.audit_logs (actor, action) VALUES ('p','x')")
        provisioner.execute(f"UPDATE {schema}.audit_logs SET action='y'")

        # Hand the whole schema to the owner via the SECURITY DEFINER function.
        provisioner.execute(f"SELECT public._hrzest_reclaim_tenant('{schema}')")

        # The schema and both tables now belong to the owner...
        provisioner.execute("SELECT nspowner::regrole::text FROM pg_namespace WHERE nspname=%s", (schema,))
        assert provisioner.fetchone()[0] == owner
        provisioner.execute(
            "SELECT tablename, tableowner FROM pg_tables WHERE schemaname=%s ORDER BY tablename", (schema,))
        assert dict(provisioner.fetchall()) == {"audit_logs": owner, "employees": owner}

        # ...so the provisioner can no longer rewrite the audit trail, drop the
        # audit table, or drop the schema out from under it.
        _denied(provisioner, f"UPDATE {schema}.audit_logs SET action='nope'")
        _denied(provisioner, f"DELETE FROM {schema}.audit_logs")
        _denied(provisioner, f"TRUNCATE {schema}.audit_logs")
        _denied(provisioner, f"DROP TABLE {schema}.audit_logs")
        _denied(provisioner, f"DROP SCHEMA {schema} CASCADE")

        # The reclaim is idempotent (re-running changes nothing, raises nothing).
        provisioner.execute(f"SELECT public._hrzest_reclaim_tenant('{schema}')")
    finally:
        owner_cur.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


@requires_provision_split
def test_reclaim_rejects_an_unsafe_or_missing_schema_name(provisioner, tenant_reclaim_installed):
    with pytest.raises(psycopg2.errors.RaiseException):
        provisioner.execute("SELECT public._hrzest_reclaim_tenant('bad; drop schema public')")
    with pytest.raises(psycopg2.errors.RaiseException):
        provisioner.execute("SELECT public._hrzest_reclaim_tenant('definitely_not_a_schema')")


@requires_provision_split
def test_create_then_secure_tenant_schema(owner_cur, tenant_reclaim_installed):
    """The two database-layer helpers the cutover wires into signup:
    create_tenant_schema creates the schema as the provisioner (it owns it),
    and secure_tenant_schema hands it and its tables back to the owner."""
    prov = os.environ["DB_PROVISION_USER"]
    owner = os.environ["DB_OWNER_USER"]
    schema = "rolesplit_e2e_it"
    owner_cur.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
    try:
        database.create_tenant_schema(schema)
        owner_cur.execute("SELECT nspowner::regrole::text FROM pg_namespace WHERE nspname=%s", (schema,))
        assert owner_cur.fetchone()[0] == prov       # the provisioner made (and owns) it

        # Stand in for the tenant migrations: a provisioner-owned audit table.
        with database.provision_privileges():
            pool, conn = database._borrow()
            try:
                conn.cursor().execute(
                    f"CREATE TABLE {schema}.audit_logs (id bigserial PRIMARY KEY, actor text)")
            finally:
                pool.putconn(conn)

        database.secure_tenant_schema(schema)
        owner_cur.execute("SELECT nspowner::regrole::text FROM pg_namespace WHERE nspname=%s", (schema,))
        assert owner_cur.fetchone()[0] == owner       # schema now owner-owned
        owner_cur.execute(
            "SELECT tableowner FROM pg_tables WHERE schemaname=%s AND tablename='audit_logs'", (schema,))
        assert owner_cur.fetchone()[0] == owner       # and so is its audit table
    finally:
        owner_cur.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


@requires_provision_split
def test_provisioning_privileges_borrows_as_the_provisioner(provisioner):
    """database.provisioning_privileges() routes borrowed connections to the
    scoped provisioner when it is configured, and to the owner otherwise -- the
    wiring that makes the cutover run signup as the provisioner."""
    with database.provisioning_privileges():
        pool, conn = database._borrow()
        try:
            cur = conn.cursor()
            cur.execute("SELECT current_user")
            assert cur.fetchone()[0] == os.environ["DB_PROVISION_USER"]
        finally:
            pool.putconn(conn)
    with database.owner_privileges():
        pool, conn = database._borrow()
        try:
            cur = conn.cursor()
            cur.execute("SELECT current_user")
            assert cur.fetchone()[0] == os.environ["DB_OWNER_USER"]
        finally:
            pool.putconn(conn)
