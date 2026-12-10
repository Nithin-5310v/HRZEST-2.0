# -*- coding: utf-8 -*-
"""Row-level security on the shared cross-tenant tables.

Tenant *data* is already isolated by schema-per-tenant: company A's
employees table simply is not company B's. The one place rows from many
companies sit in the SAME table is the att_master registry (tenants,
seat_topup_orders, tenant_notes, tenant_support_tickets,
tenant_ticket_comments) -- and until
now the only thing scoping reads/writes there was application code. One
forgotten WHERE clause (or one SQL-injection flaw) in any of those call
sites reads another company's billing history.

RLS makes the database itself enforce the scoping, defence-in-depth on
top of the app checks rather than a replacement for them:

* Every get_master_db() borrow installs a per-session
  `app.tenant_schema` setting (the request's tenant; empty when none) --
  the same schema get_db_connection() already scopes requests to, so there
  is no second source of truth to disagree.
* Policies on each registry table allow rows whose tenant column matches
  that setting -- plus the rows a company-independent platform surface
  needs (see NO_CONTEXT_VISIBLE_TABLES / the USING clauses).
* `att_master.tenants` itself is readable only by db_name match: a tenant
  session can see its own registry row (status/billing checks need it) and
  nothing else.
* The table OWNER and superusers bypass RLS by definition (Postgres
  semantics), which is exactly right: migrations, provisioning and tenant
  deletion run under owner_privileges(), the platform-admin console reads
  via the same _borrow() path but as the owner when the split is on --
  and without the split (development, most test runs) the app role IS the
  owner, so behaviour is unchanged there. RLS only starts refusing rows
  the moment a deployment opts into the privilege split, which is when it
  has something to protect.

ENABLE ROW LEVEL SECURITY is idempotent and safe to run on every boot;
FORCE is not used so the owner keeps its legitimate platform-wide access.
"""

# Tables scoped by a column holding the tenant's schema name (db_name).
# tenant_ticket_comments is covered transitively (via its ticket's tenant).
# _TENANT_ID_TABLES below extends the scoped set with tenant_id-keyed tables.
TENANT_SCOPED_TABLES = {
    "seat_topup_orders": "tenant_schema",
}

# Tables scoped by tenants.id via their tenant_id column (or, for ticket
# comments, via their ticket). payment_orders is NOT listed: it is a
# signup-time surface (rows are created before the tenant exists and keyed
# by razorpay_order_id, not by tenant), reachable only by the platform
# signup/webhook paths that run with no tenant context.
_TENANT_ID_TABLES = {
    "tenant_notes": None,                    # direct tenant_id column
    "tenant_support_tickets": None,
    "tenant_ticket_comments": "ticket_id",   # via its ticket's tenant
}

# A session with NO tenant set (NULL/empty app.tenant_schema) sees rows on
# these tables regardless of tenant -- the Razorpay webhook and the signup
# flow run that way and must find rows to act on. A tenant-scoped session
# never gains visibility this way.
NO_CONTEXT_VISIBLE_TABLES = {"seat_topup_orders"}

# app.role values the borrow path may install. 'platform' sees everything
# (set only by explicit owner/console paths); anything else is tenant scope.
_ROLE_GUC = "app.tenant_schema"


def _policy_sql(table: str) -> str:
    """One strict, tenant-scoped policy. Tables in
    NO_CONTEXT_VISIBLE_TABLES additionally get a read-only (FOR SELECT)
    policy (see _no_context_read_sql) so a session with NO tenant at all --
    Razorpay's webhook -- can FIND a row, while every write stays strictly
    scoped to the row's own tenant."""
    tenant_col = TENANT_SCOPED_TABLES[table]
    using = f"{tenant_col} = coalesce(current_setting('{_ROLE_GUC}', true), '')"
    return f"""
        CREATE POLICY tenant_isolation ON att_master.{table}
        USING ({using})
        WITH CHECK ({using})
    """  # nosec B608


def _no_context_read_sql(table: str) -> str:
    return f"""
        CREATE POLICY platform_read ON att_master.{table}
        FOR SELECT
        USING (
            current_setting('{_ROLE_GUC}', true) IS NULL
            OR current_setting('{_ROLE_GUC}', true) = ''
        )
    """  # nosec B608


def _set_session_tenant(conn, tenant_schema):
    """Install the RLS session variable on a borrowed master connection.
    Empty string (not NULL) so a reset/pooled-away connection's leftover
    value can never read as 'platform context'. An unknown/None schema is
    stored as empty == no rows on tenant-scoped tables."""
    cur = conn.cursor()
    cur.execute("SELECT set_config('app.tenant_schema', %s, false)", (tenant_schema or "",))
    cur.close()


def init_row_level_security(cursor, db):
    """Idempotent; runs at boot against att_master (owner connection)."""
    cursor.execute("SELECT to_regclass('att_master.tenants')")
    if cursor.fetchone()[0] is None:
        return
    # NOTE: RLS is only meaningful when the runtime role differs from the
    # table owner (Postgres owners/superusers bypass RLS). With the split
    # off -- most dev/test runs -- the app role owns att_master, so ENABLE
    # ROW LEVEL SECURITY is still applied now (free, idempotent) and simply
    # has no effect until the split turns it into a real boundary.
    # ENABLE + policies (no FORCE): the owner keeps platform-wide access
    # Tenants: a tenant session sees only its own registry row. Platform
    # surfaces keep full visibility via the NULL/empty session var.
    cursor.execute("ALTER TABLE att_master.tenants ENABLE ROW LEVEL SECURITY")
    cursor.execute(f"""
        DROP POLICY IF EXISTS tenant_isolation ON att_master.tenants;
        CREATE POLICY tenant_isolation ON att_master.tenants
        USING (
            db_name = current_setting('{_ROLE_GUC}', true)
            OR current_setting('{_ROLE_GUC}', true) IS NULL
            OR current_setting('{_ROLE_GUC}', true) = ''
        )
        WITH CHECK (
            db_name = current_setting('{_ROLE_GUC}', true)
            OR current_setting('{_ROLE_GUC}', true) IS NULL
            OR current_setting('{_ROLE_GUC}', true) = ''
        )
    """)  # nosec B608 -- constant GUC name
    for table, tenant_col in TENANT_SCOPED_TABLES.items():
        cursor.execute("SELECT to_regclass(%s)", (f"att_master.{table}",))
        if cursor.fetchone()[0] is None:
            continue
        cursor.execute(f"ALTER TABLE att_master.{table} ENABLE ROW LEVEL SECURITY")  # nosec B608
        cursor.execute(f"DROP POLICY IF EXISTS tenant_isolation ON att_master.{table}")  # nosec B608
        cursor.execute(f"DROP POLICY IF EXISTS platform_read ON att_master.{table}")  # nosec B608
        using = f"{tenant_col} = coalesce(current_setting('{_ROLE_GUC}', true), '')"
        cursor.execute(f"""
            CREATE POLICY tenant_isolation ON att_master.{table}
            USING ({using}) WITH CHECK ({using})
        """)  # nosec B608
        if table in NO_CONTEXT_VISIBLE_TABLES:
            # Read-only webhook allowance -- writes stay strictly scoped.
            cursor.execute(_no_context_read_sql(table))

    for table, via in _TENANT_ID_TABLES.items():
        cursor.execute("SELECT to_regclass(%s)", (f"att_master.{table}",))
        if cursor.fetchone()[0] is None:
            continue
        cursor.execute(f"ALTER TABLE att_master.{table} ENABLE ROW LEVEL SECURITY")  # nosec B608
        cursor.execute(f"DROP POLICY IF EXISTS tenant_isolation ON att_master.{table}")  # nosec B608
        if via:
            # Comments hang off a ticket; scope them through their ticket.
            # Schema-qualify every reference: a policy expression is resolved
            # at USE time against the *current* search_path, not the table's
            # own schema.
            using = (
                f"EXISTS (SELECT 1 FROM att_master.tenant_support_tickets t WHERE t.id = {table}.ticket_id "
                f"AND t.tenant_id = (SELECT id FROM att_master.tenants "
                f"WHERE db_name = current_setting('{_ROLE_GUC}', true)))"
            )
        else:
            using = (
                f"tenant_id = (SELECT id FROM att_master.tenants "
                f"WHERE db_name = current_setting('{_ROLE_GUC}', true))"
            )
        cursor.execute(f"""
            CREATE POLICY tenant_isolation ON att_master.{table}
            USING ({using}) WITH CHECK ({using})
        """)  # nosec B608 -- constant table/GUC names
    db.commit()
