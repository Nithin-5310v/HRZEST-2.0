# -*- coding: utf-8 -*-
"""Tamper-evidence for the append-only audit tables (audit_logs,
security_events).

Why this exists on top of the existing UPDATE/DELETE-rejecting trigger
(core_tables.py): that trigger stops *application bugs* from rewriting
history, but anyone holding the application's own database credentials can
`DROP TRIGGER` (the app boots as the table owner/superuser by default) or,
until now, simply `SET audit.bypass = 'on'` and delete rows. Immutability
that the attacker can switch off is not evidence. Three layers fix that:

1. Hash chain (this module). Every inserted row stores
   `prev_hash` and `row_hash = SHA-256(prev_hash || the row's own columns)`,
   computed by a BEFORE INSERT trigger so no call site can forget or lie.
   Altering or deleting any historical row breaks every hash after it.
2. Off-box anchors (scripts/verify_audit_chain.py --emit-anchor). The
   current head hash is periodically written to stdout, which Promtail ships
   to Loki on another host. An attacker who recomputes the whole chain in the
   database still cannot rewrite the copy of the head they never touched.
3. Privilege separation (database.py's optional owner role +
   grant_runtime_privileges). With DB_OWNER_USER set, the runtime role can
   INSERT/SELECT the audit tables but holds no UPDATE/DELETE/TRUNCATE and no
   right to drop triggers or touch the chain head.

The `audit.bypass` escape hatch used by test-fixture cleanup is only
compiled into the trigger function when APP_ENV=development or
FLASK_ENV=testing; a production boot installs the strict variant, so the
GUC no longer does anything there.
"""
import logging
import os
import re

_log = logging.getLogger(__name__)

GENESIS_HASH = "0" * 64

# Letters, digits, underscore only -- every role/identifier embedded in the
# SECURITY DEFINER installer below is checked against this first.
_ROLE_IDENT_RE = re.compile(r"^[A-Za-z0-9_]+$")

# The owner-owned tenant-reclaim function (F01 stage 2). Fully qualified so it
# resolves regardless of the caller's search_path.
TENANT_RECLAIM_FN = "public._hrzest_reclaim_tenant"

# Column order is part of the hash -- change it only with a hash version bump.
# Explicit lists (not to_jsonb(NEW)) so a future ALTER TABLE ADD COLUMN does
# not retroactively change every historical row's hash and read as tampering.
CHAINED_TABLES = {
    "audit_logs": (
        "id", "actor", "actor_type", "action", "target_table", "target_id",
        "detail", "ip_address", "created_at",
    ),
    "security_events": (
        "id", "event_type", "level", "message", "identifier", "ip", "path",
        "method", "extra_json", "created_at",
    ),
    # Unlike the two above, soc_audit_log exists only in att_master (SOC
    # console actions). Its chain is set up there by migrations/soc_tables.py's
    # ensure_soc_tables(), not init_audit_integrity() below -- att_master has
    # no audit_logs/security_events and never runs init_audit_integrity(). It
    # is listed here so hash_sql_expr(), the verifier and the anchor emitter
    # know its column order; every one of those skips a schema that lacks the
    # table, so adding it is a no-op for public and the tenant schemas.
    "soc_audit_log": (
        "id", "actor", "action", "target", "detail", "ip", "created_at",
    ),
}

# Every append-only table. Their row triggers refuse UPDATE and DELETE, but a
# row trigger never sees TRUNCATE (it empties the table without visiting a
# row), so each one also gets a statement-level BEFORE TRUNCATE guard calling
# the same rejecting function. scripts/factory_reset.py is the one sanctioned
# truncate and switches the guard off inside its own transaction.
APPEND_ONLY_TABLES = ("audit_logs", "security_events", "consent_records", "soc_audit_log")


def no_truncate_trigger(table: str) -> str:
    return f"trg_{table}_no_truncate"


def no_truncate_trigger_sql(table: str, fn: str = "_reject_audit_mutation") -> list:
    """DROP + CREATE of `table`'s BEFORE TRUNCATE guard (idempotent). Only
    constant table and function names are ever passed in."""
    name = no_truncate_trigger(table)
    return [
        f"DROP TRIGGER IF EXISTS {name} ON {table}",
        f"CREATE TRIGGER {name} BEFORE TRUNCATE ON {table} FOR EACH STATEMENT EXECUTE FUNCTION {fn}()",
    ]


def bypass_allowed() -> bool:
    return (os.environ.get("APP_ENV", "production") == "development"
            or os.environ.get("FLASK_ENV", "") == "testing")


def hash_sql_expr(table: str, prev_expr: str, row_alias: str) -> str:
    """The one place the hashed byte string is defined -- used verbatim by
    both the INSERT trigger and the verifier so they cannot drift."""
    cols = ", ".join(f"{row_alias}.{c}" for c in CHAINED_TABLES[table])  # nosec B608
    return f"encode(sha256(convert_to(jsonb_build_array({prev_expr}, {cols})::text, 'UTF8')), 'hex')"  # nosec B608


def _immutability_fn_sql() -> str:
    bypass = ""
    if bypass_allowed():
        bypass = """
            -- Test-fixture cleanup only. Compiled in solely when
            -- APP_ENV=development / FLASK_ENV=testing at migration time.
            IF current_setting('audit.bypass', true) = 'on' THEN
                RETURN COALESCE(NEW, OLD);
            END IF;"""
    return f"""
        CREATE OR REPLACE FUNCTION _reject_audit_mutation() RETURNS TRIGGER AS $$
        BEGIN{bypass}
            RAISE EXCEPTION 'audit tables are append-only: % on % is not permitted', TG_OP, TG_TABLE_NAME;
        END;
        $$ LANGUAGE plpgsql;
    """


def _chain_fn_sql(table: str) -> str:
    new_hash = hash_sql_expr(table, "prev", "NEW")
    # table is a CHAINED_TABLES key and new_hash is built from constant column names.
    return f"""
        CREATE OR REPLACE FUNCTION _audit_chain_{table}() RETURNS TRIGGER AS $fn$
        DECLARE
            prev TEXT;
        BEGIN
            -- The row lock on this table's head pointer is held until the
            -- inserting transaction ends, so concurrent inserts are
            -- serialised and the chain can never fork.
            EXECUTE format(
                'INSERT INTO %I.audit_chain_head (tbl, head) VALUES (%L, %L) ON CONFLICT (tbl) DO NOTHING',
                TG_TABLE_SCHEMA, TG_TABLE_NAME, '{GENESIS_HASH}');
            EXECUTE format(
                'SELECT head FROM %I.audit_chain_head WHERE tbl = %L FOR UPDATE',
                TG_TABLE_SCHEMA, TG_TABLE_NAME) INTO prev;
            NEW.prev_hash := prev;
            NEW.row_hash := {new_hash};
            EXECUTE format(
                'UPDATE %I.audit_chain_head SET head = %L, updated_at = CURRENT_TIMESTAMP WHERE tbl = %L',
                TG_TABLE_SCHEMA, NEW.row_hash, TG_TABLE_NAME);
            RETURN NEW;
        EXCEPTION WHEN OTHERS THEN
            -- Never lose the audit row itself because chaining failed (lock
            -- timeout, permissions). The row lands unchained; the verifier
            -- reports any unchained row sitting after the chain's start.
            NEW.prev_hash := NULL;
            NEW.row_hash := NULL;
            RETURN NEW;
        END;
        $fn$ LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp;
    """  # nosec B608


def tenant_reclaim_installer_sql(owner_role):
    """Pure: the CREATE OR REPLACE text for public._hrzest_reclaim_tenant(text),
    a SECURITY DEFINER function. Returns '' for an unsafe identifier.

    Install it on an OWNER connection so the function is owner-owned; then,
    because a SECURITY DEFINER function runs as its owner, anyone who may merely
    EXECUTE it can hand a whole tenant schema to the owner. That is the F01
    stage-2 cutover: the scoped provisioner creates a tenant schema and runs its
    migrations (owning everything it makes), then calls this for that schema and
    the schema, every table/sequence/view and every function become OWNER-owned.

    Reclaiming the SCHEMA too -- not only the audit tables -- matters: in
    PostgreSQL a schema's owner may DROP any table in it, so a provisioner that
    still owned the schema could drop the audit tables even once the tables
    themselves were owner-owned. After this runs the provisioner owns nothing,
    so it can neither DROP the audit tables, DROP their triggers, nor (the
    runtime REVOKEs from grant_runtime_privileges still standing) rewrite them.
    The runtime role keeps the DML grants it was given during provisioning;
    GRANTs survive an ownership change.

    `ALTER ... OWNER TO owner` needs the owner to be a member of the role that
    currently owns the object; scripts/provision_db_roles.py grants that. The
    end state is identical to a tenant the owner provisioned directly."""
    if not (owner_role and _ROLE_IDENT_RE.match(owner_role)):
        return ""
    # owner_role is validated above; it is passed to format() as a text literal
    # and re-quoted as an identifier with %I.
    return f"""
        CREATE OR REPLACE FUNCTION {TENANT_RECLAIM_FN}(target_schema text)
        RETURNS void AS $rt$
        DECLARE
            rec record;
            kind text;
        BEGIN
            IF target_schema !~ '^[A-Za-z0-9_]+$' THEN
                RAISE EXCEPTION 'unsafe schema name: %', target_schema;
            END IF;
            IF to_regnamespace(quote_ident(target_schema)) IS NULL THEN
                RAISE EXCEPTION 'no such schema: %', target_schema;
            END IF;
            EXECUTE format('ALTER SCHEMA %I OWNER TO %I', target_schema, '{owner_role}');
            -- tables, partitioned tables, sequences, views, matviews. A
            -- sequence owned by a column (serial) follows its table, so skip it.
            FOR rec IN
                SELECT c.relname, c.relkind
                FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = target_schema AND c.relkind IN ('r','p','S','v','m')
                  AND NOT EXISTS (
                      SELECT 1 FROM pg_depend d
                      WHERE d.objid = c.oid AND d.deptype IN ('a','i') AND c.relkind = 'S')
            LOOP
                kind := CASE rec.relkind
                            WHEN 'S' THEN 'SEQUENCE'
                            WHEN 'v' THEN 'VIEW'
                            WHEN 'm' THEN 'MATERIALIZED VIEW'
                            ELSE 'TABLE' END;
                EXECUTE format('ALTER %s %I.%I OWNER TO %I',
                               kind, target_schema, rec.relname, '{owner_role}');
            END LOOP;
            -- functions (includes the chain/immutability trigger functions, so
            -- the provisioner can no longer CREATE OR REPLACE them).
            FOR rec IN
                SELECT p.proname, pg_get_function_identity_arguments(p.oid) AS args
                FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                WHERE n.nspname = target_schema AND p.prokind = 'f'
            LOOP
                EXECUTE format('ALTER FUNCTION %I.%I(%s) OWNER TO %I',
                               target_schema, rec.proname, rec.args, '{owner_role}');
            END LOOP;
        END;
        $rt$ LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp;
    """


def ensure_tenant_reclaim_function(cursor):
    """Install TENANT_RECLAIM_FN and let the scoped provisioner EXECUTE it.
    Call on an OWNER connection. No-op unless the owner-role split is
    configured (nothing to reclaim to without a distinct owner)."""
    import database
    if not database.owner_role_configured():
        return
    sql = tenant_reclaim_installer_sql(database._OWNER_USER)
    if not sql:
        return
    cursor.execute(sql)
    # Only the owner (definer) and the scoped provisioner may run it.
    cursor.execute(f"REVOKE ALL ON FUNCTION {TENANT_RECLAIM_FN}(text) FROM PUBLIC")
    if database.provision_role_configured() and _ROLE_IDENT_RE.match(database._PROVISION_USER):
        cursor.execute(f'GRANT EXECUTE ON FUNCTION {TENANT_RECLAIM_FN}(text) TO "{database._PROVISION_USER}"')


def init_audit_integrity(cursor, db):
    """Idempotent; runs on every boot for every schema (public + tenants).

    Only the current schema's own tables count. Connections run with
    `search_path = <schema>, public`, so a bare to_regclass('audit_logs') in a
    schema without that table finds public's: its triggers would be rebuilt
    around functions created in this schema, and a later DROP SCHEMA ...
    CASCADE of this schema would take public's guards with it."""
    present = []
    for tbl in CHAINED_TABLES:
        cursor.execute("SELECT to_regclass(format('%%I.%%I', current_schema(), %s::text))", (tbl,))
        if cursor.fetchone()[0] is not None:
            present.append(tbl)
    if not present:
        return
    cursor.execute(_immutability_fn_sql())
    for tbl in present:
        cursor.execute(f'DROP TRIGGER IF EXISTS trg_{tbl}_immutable ON {tbl}')
        cursor.execute(f"""
            CREATE TRIGGER trg_{tbl}_immutable
            BEFORE UPDATE OR DELETE ON {tbl}
            FOR EACH ROW EXECUTE FUNCTION _reject_audit_mutation()
        """)
        for stmt in no_truncate_trigger_sql(tbl):
            cursor.execute(stmt)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS audit_chain_head (
            tbl        VARCHAR(64) PRIMARY KEY,
            head       VARCHAR(64) NOT NULL,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    # Retention (utils/event_retention.py): once old rows are archived and removed,
    # the chain starts at the last archived row's hash instead of the genesis value.
    # NULL = nothing archived. Owner-only, like the head (grant_runtime_privileges).
    cursor.execute("ALTER TABLE audit_chain_head ADD COLUMN IF NOT EXISTS start_hash VARCHAR(64)")
    cursor.execute("ALTER TABLE audit_chain_head ADD COLUMN IF NOT EXISTS start_id BIGINT")
    cursor.execute("ALTER TABLE audit_chain_head ADD COLUMN IF NOT EXISTS archived_rows BIGINT NOT NULL DEFAULT 0")
    for tbl in present:
        cursor.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS prev_hash VARCHAR(64)")
        cursor.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS row_hash VARCHAR(64)")
        cursor.execute(_chain_fn_sql(tbl))
        cursor.execute(f'DROP TRIGGER IF EXISTS trg_{tbl}_chain ON {tbl}')
        cursor.execute(f"""
            CREATE TRIGGER trg_{tbl}_chain
            BEFORE INSERT ON {tbl}
            FOR EACH ROW EXECUTE FUNCTION _audit_chain_{tbl}()
        """)
    db.commit()

    # Install the owner-owned tenant-reclaim function (F01 stage 2) once,
    # centrally, in public. Runs in its own transaction after the commit above
    # so a problem here can never roll back the trigger setup that just
    # succeeded, and is best-effort: a tenant provisioned without it is simply
    # left owner-owned the old way, so its absence must not keep an app booting.
    cursor.execute("SELECT current_schema()")
    if cursor.fetchone()[0] == "public":
        try:
            ensure_tenant_reclaim_function(cursor)
            db.commit()
        except Exception as e:  # pragma: no cover - defensive
            db.rollback()
            _log.warning("tenant-reclaim installer not applied: %s", e)
