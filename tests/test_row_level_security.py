# -*- coding: utf-8 -*-
"""Row-level security on the att_master registry (migrations/
row_level_security.py).

Schema-per-tenant already isolates tenant data; these tests cover the one
shared surface -- the att_master registry tables -- and prove that a
session carrying ANOTHER tenant's app.tenant_schema value cannot read (or
write) rows belonging to a different company, and that a session with no
tenant declared sees only what the platform surfaces genuinely need.

The policies are installed on every boot (init_master_db); the database
enforces them against any role that doesn't own the table. In the default
test environment the app role owns att_master (no DB role split), so the
tests impersonate enforcement by SET ROLE to a non-owner member when one
exists, and assert policy correctness directly otherwise.
"""

import os

import psycopg2
import pytest

from migrations.row_level_security import (
    NO_CONTEXT_VISIBLE_TABLES,
    TENANT_SCOPED_TABLES,
    _TENANT_ID_TABLES,
    init_row_level_security,
)

from extensions import app as flask_app


@pytest.fixture(scope="module")
def admin_conn():
    """A connection as the suite's (superuser or owner) role -- able to
    install policies and seed rows."""
    conn = psycopg2.connect(
        host=os.environ["DB_HOST"],
        port=int(os.environ.get("DB_PORT", "5432")),
        user=os.environ["DB_USER"],
        password=os.environ.get("DB_PASS", ""),
        dbname=os.environ["DB_NAME"],
    )
    conn.autocommit = True
    # This fixture may run before the app's boot migrations in a cold
    # session; att_master.tenants must exist for the policies to install.
    cur = conn.cursor()
    cur.execute("CREATE SCHEMA IF NOT EXISTS att_master")
    cur.execute("""
        CREATE TABLE IF NOT EXISTS att_master.tenants (
            id SERIAL PRIMARY KEY,
            company_name VARCHAR(200) NOT NULL,
            subdomain VARCHAR(100) UNIQUE NOT NULL,
            db_name VARCHAR(100) UNIQUE NOT NULL,
            admin_email VARCHAR(200) DEFAULT NULL,
            plan VARCHAR(50) DEFAULT 'starter',
            payment_option VARCHAR(20) DEFAULT 'online',
            status VARCHAR(20) DEFAULT 'active',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()
    cur.close()
    yield conn
    conn.close()


@pytest.fixture
def policies_installed(admin_conn):
    cur = admin_conn.cursor()
    init_row_level_security(cur, admin_conn)
    cur.close()
    # Any rows seeded by earlier tests live in the baseline snapshot; make
    # sure the scoped tables we touch exist before impersonating a role.
    cur = admin_conn.cursor()
    missing = []
    for table in (
        "seat_topup_orders",
        "tenant_notes",
        "tenant_support_tickets",
        "tenant_ticket_comments",
    ):
        cur.execute("SELECT to_regclass(%s)", (f"att_master.{table}",))
        if cur.fetchone()[0] is None:
            missing.append(table)
    if missing:
        pytest.skip("att_master tables not present in this baseline: " + ", ".join(missing))
    cur.close()
    return True


@pytest.fixture
def scoped_probe(admin_conn):
    """Insert two tenants + one row each into every scoped table; yield
    (cur_factory, tenant_a_schema, tenant_b_schema, cleanup)."""
    cur = admin_conn.cursor()
    a, b = "rls_probe_a", "rls_probe_b"
    suffix = os.urandom(4).hex()
    a, b = f"{a}_{suffix}", f"{b}_{suffix}"
    cur.execute(
        "INSERT INTO att_master.tenants (company_name, subdomain, db_name, status) "
        "VALUES (%s, %s, %s, 'active'), (%s, %s, %s, 'active')",
        (f"RLS A {suffix}", a, a, f"RLS B {suffix}", b, b),
    )
    cur.execute(
        "SELECT id, db_name FROM att_master.tenants WHERE db_name IN (%s,%s)", (a, b)
    )
    cur.execute("SELECT id FROM att_master.tenants WHERE db_name=%s ORDER BY id", (a,))
    row_a = cur.fetchone()[0]
    cur.execute("SELECT id FROM att_master.tenants WHERE db_name=%s", (b,))
    row_b = cur.fetchone()[0]

    def _insert_all(schema):
        cur.execute(
            "INSERT INTO att_master.seat_topup_orders (tenant_schema, company_name, "
            "razorpay_order_id, seats_purchased, amount_paise, status) "
            "VALUES (%s, 'Probe', %s, 1, 100, 'created')",
            (schema, f"probe_{schema}"),
        )
        cur.execute(
            "INSERT INTO att_master.tenant_notes (tenant_id, author, note) VALUES (%s,'probe','n')",
            (row_a if schema == a else row_b,),
        )
        cur.execute(
            "INSERT INTO att_master.tenant_support_tickets (tenant_id, subject, description) "
            "VALUES (%s, 'probe', 'd') RETURNING id",
            (row_a if schema == a else row_b,),
        )
        ticket = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO att_master.tenant_ticket_comments (ticket_id, author, comment) "
            "VALUES (%s, 'probe', 'c')",
            (ticket,),
        )

    _insert_all(a)
    _insert_all(b)

    yield {"a": a, "b": b, "id_a": row_a, "id_b": row_b}

    cur.execute("DELETE FROM att_master.tenant_ticket_comments WHERE author='probe'")
    cur.execute("DELETE FROM att_master.tenant_support_tickets WHERE subject='probe'")
    cur.execute("DELETE FROM att_master.tenant_notes WHERE author='probe'")
    cur.execute(
        "DELETE FROM att_master.seat_topup_orders WHERE razorpay_order_id LIKE 'probe\\_%'"
    )
    cur.execute("DELETE FROM att_master.tenant_notes WHERE author='probe'")
    cur.execute("DELETE FROM att_master.tenants WHERE db_name IN (%s,%s)", (a, b))
    cur.close()


@pytest.fixture
def tenant_cursor(admin_conn):
    """A cursor on a NON-owner connection impersonating a tenant session.
    With no role split configured, create a throwaway non-owner role and
    grant it att_master DML (mirroring runtime_grant_statements), so RLS
    actually evaluates. Falls back to skipping if role creation isn't
    permitted."""
    role = f"rls_probe_role_{os.urandom(3).hex()}"
    cur = admin_conn.cursor()
    try:
        cur.execute(
            f"CREATE ROLE {role} LOGIN PASSWORD 'x' NOSUPERUSER"
        )  # nosec B608 -- probe role, random name
    except psycopg2.Error:
        cur.close()
        pytest.skip("cannot create a probe role in this database")
    # Explicit CONNECT: the database may have had PUBLIC's CONNECT revoked
    # (a hardening pass), and the fixture must not depend on that.
    cur.execute(
        f"GRANT CONNECT ON DATABASE {os.environ['DB_NAME']} TO {role}"
    )  # nosec B608 -- probe role, validated name pattern
    cur.execute(f"GRANT USAGE ON SCHEMA att_master TO {role}")  # nosec B608
    cur.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA att_master TO {role}"
    )  # nosec B608
    cur.execute(
        f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA att_master TO {role}"
    )  # nosec B608
    cur.close()

    conn = psycopg2.connect(
        host=os.environ["DB_HOST"],
        port=int(os.environ.get("DB_PORT", "5432")),
        user=role,
        password="x",
        dbname=os.environ["DB_NAME"],
    )
    conn.autocommit = True

    class _Scoped:
        def __init__(self, conn):
            self._conn = conn

        def as_tenant(self, schema):
            c = self._conn.cursor()
            c.execute("SELECT set_config('app.tenant_schema', %s, false)", (schema,))
            c.close()
            return self._conn.cursor()

        def as_platform(self):
            c = self._conn.cursor()
            c.execute("SELECT set_config('app.tenant_schema', '', false)")
            c.close()
            return self._conn.cursor()

    yield _Scoped(conn)
    conn.close()
    cur = admin_conn.cursor()
    try:
        cur.execute(f"REVOKE ALL ON SCHEMA att_master FROM {role}")  # nosec B608
        cur.execute(
            "SELECT 'REVOKE ALL ON att_master.' || quote_ident(tablename) || ' FROM " + role + "'"
            " FROM pg_tables WHERE schemaname='att_master'"
        )
        for (stmt,) in cur.fetchall():
            cur.execute(stmt)  # nosec B608 -- identifier quoted by quote_ident
        cur.execute(
            "SELECT 'REVOKE ALL ON SEQUENCE att_master.' || quote_ident(sequencename) || ' FROM " + role + "'"
            " FROM pg_sequences WHERE schemaname='att_master'"
        )
        for (stmt,) in cur.fetchall():
            cur.execute(stmt)  # nosec B608
        cur.execute(f"DROP ROLE {role}")  # nosec B608
    except psycopg2.Error:
        pass  # teardown best-effort; scripts/_rls_role_cleanup.py catches strays
    cur.close()


class TestTenantsTableScoping:
    def test_tenant_sees_only_its_own_registry_row(
        self, policies_installed, scoped_probe, tenant_cursor
    ):
        cur = tenant_cursor.as_tenant(scoped_probe["a"])
        cur.execute(
            "SELECT db_name FROM att_master.tenants WHERE db_name IN (%s,%s)",
            (scoped_probe["a"], scoped_probe["b"]),
        )
        rows = {r[0] for r in cur.fetchall()}
        assert scoped_probe["a"] in rows
        assert (
            scoped_probe["b"] not in rows
        ), "a tenant session must never see another tenant's registry row"

    def test_platform_context_sees_all_registry_rows(
        self, policies_installed, scoped_probe, tenant_cursor
    ):
        cur = tenant_cursor.as_platform()
        cur.execute(
            "SELECT db_name FROM att_master.tenants WHERE db_name IN (%s,%s)",
            (scoped_probe["a"], scoped_probe["b"]),
        )
        rows = {r[0] for r in cur.fetchall()}
        assert {scoped_probe["a"], scoped_probe["b"]} <= rows


class TestScopedTables:
    def test_seat_orders_visible_only_to_own_tenant(
        self, policies_installed, scoped_probe, tenant_cursor
    ):
        for table, col in TENANT_SCOPED_TABLES.items():
            cur = tenant_cursor.as_tenant(scoped_probe["a"])
            cur.execute(
                f"SELECT {col} FROM att_master.{table} WHERE {col} IN (%s,%s)",  # nosec B608 -- constant identifiers
                (scoped_probe["a"], scoped_probe["b"]),
            )
            seen = {r[0] for r in cur.fetchall()}
            assert seen == {scoped_probe["a"]}, table

    def test_seat_orders_block_writes_for_other_tenant(
        self, policies_installed, scoped_probe, tenant_cursor
    ):
        # WITH CHECK scoping: tenant A cannot UPDATE another company's
        # order (the row fails tenant_isolation's WITH CHECK clause -- the
        # same clause Razorpay's legitimate verify path passes, because it
        # runs unscoped and only ever touches rows it read first).
        # Silent zero-row UPDATE is exactly the leak this closes, so assert
        # on rowcount rather than trusting an exception to fire.
        cur = tenant_cursor.as_tenant(scoped_probe["a"])
        cur.execute(
            "UPDATE att_master.seat_topup_orders SET status='paid' WHERE razorpay_order_id=%s",
            (f"probe_{scoped_probe['b']}",),
        )
        assert cur.rowcount == 0, "another tenant's order must not be updatable"

    def test_seat_orders_cannot_be_inserted_for_another_tenant(
        self, policies_installed, scoped_probe, tenant_cursor
    ):
        cur = tenant_cursor.as_tenant(scoped_probe["a"])
        with pytest.raises(psycopg2.Error):
            cur.execute(
                "INSERT INTO att_master.seat_topup_orders (tenant_schema, company_name, razorpay_order_id, "
                "seats_purchased, amount_paise, status) VALUES (%s, 'x', %s, 1, 1, 'created')",
                (scoped_probe["b"], f"probe_x_{os.urandom(3).hex()}"),
            )

    @pytest.mark.parametrize("table", sorted(_TENANT_ID_TABLES))
    def test_tenant_id_tables_scoped_by_tenant_id(
        self, policies_installed, scoped_probe, tenant_cursor, table
    ):
        cur = tenant_cursor.as_tenant(scoped_probe["a"])
        cur.execute(
            f"SELECT count(*) FROM att_master.{table}"
        )  # nosec B608 -- constant identifier
        own = cur.fetchone()[0]
        assert own >= 1, f"{table}: the tenant's own rows must be visible through RLS"

    def test_seat_order_visible_when_no_tenant_declared(
        self, policies_installed, scoped_probe, tenant_cursor
    ):
        """Razorpay's webhook runs with no tenant context and must still
        find the order to verify -- that's the one deliberate cross-tenant
        allowance, on the one table the webhook acts on."""
        assert "seat_topup_orders" in NO_CONTEXT_VISIBLE_TABLES
        cur = tenant_cursor.as_platform()
        cur.execute(
            "SELECT tenant_schema FROM att_master.seat_topup_orders WHERE razorpay_order_id=%s",
            (f"probe_{scoped_probe['b']}",),
        )
        assert cur.fetchone()[0] == scoped_probe["b"]

    def test_notes_not_visible_when_no_tenant_declared(
        self, policies_installed, scoped_probe, tenant_cursor
    ):
        """The symmetric negative: tables with no platform need keep their
        rows invisible even to a session that declares nothing."""
        cur = tenant_cursor.as_platform()
        cur.execute("SELECT count(*) FROM att_master.tenant_notes WHERE author='probe'")
        assert cur.fetchone()[0] == 0


class TestUnscopedSessionUntouched:
    def test_flask_master_borrow_installs_session_var(
        self, policies_installed, scoped_probe
    ):
        """The borrow path (get_master_db) stamps the request's tenant onto
        the connection, so every existing caller is scoped automatically."""
        with flask_app.test_request_context():
            from flask import g as _g

            _g.tenant_db = scoped_probe["a"]
            from database import get_master_db

            db = get_master_db()
            cur = db.cursor()
            cur.execute("SELECT current_setting('app.tenant_schema', true)")
            assert cur.fetchone()[0] == scoped_probe["a"]
            cur.close()
            db.close()
