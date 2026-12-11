"""TRUNCATE guard on the append-only tables (migrations/audit_integrity.py).

A row-level trigger never fires for TRUNCATE, so until this guard anyone
holding the app's own database login could empty audit_logs, security_events,
consent_records or att_master.soc_audit_log in one statement even though
UPDATE and DELETE were refused. Each table now also has a statement-level
BEFORE TRUNCATE trigger calling the same rejecting function.

Every attempt runs inside an explicit transaction that is rolled back, so even
a missing guard cannot leave a table empty for the tests that follow.
"""
import importlib.util
import os

import psycopg2
import pytest

from migrations.audit_integrity import APPEND_ONLY_TABLES, no_truncate_trigger

# (schema-qualified table, text the table's rejecting function raises)
_GUARDED = [
    ("public.audit_logs", "audit tables are append-only: TRUNCATE on audit_logs"),
    ("public.security_events", "audit tables are append-only: TRUNCATE on security_events"),
    ("public.consent_records", "audit tables are append-only: TRUNCATE on consent_records"),
    ("att_master.soc_audit_log", "soc_audit_log is append-only"),
]

_TRIGGER_TYPE_ROW = 1
_TRIGGER_TYPE_BEFORE = 2
_TRIGGER_TYPE_TRUNCATE = 32


def _factory_reset():
    """scripts/factory_reset.py is a script, not a package module; load it by
    path. It chdirs to the repo root on import, so put the cwd back."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location(
        "factory_reset_under_test", os.path.join(root, "scripts", "factory_reset.py"))
    module = importlib.util.module_from_spec(spec)
    cwd = os.getcwd()
    try:
        spec.loader.exec_module(module)
    finally:
        os.chdir(cwd)
    return module


def _guard_row(cur, schema, table):
    cur.execute(
        "SELECT t.tgtype, t.tgenabled FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname=%s AND c.relname=%s AND t.tgname=%s",
        (schema, table, no_truncate_trigger(table)),
    )
    return cur.fetchone()


def test_every_append_only_table_is_checked_here():
    assert {qualified.split(".")[1] for qualified, _ in _GUARDED} == set(APPEND_ONLY_TABLES)


@pytest.mark.parametrize("qualified, message", _GUARDED)
def test_truncate_is_refused(db_engine, qualified, message):
    cur = db_engine.cursor()
    try:
        cur.execute("BEGIN")
        cur.execute("SET LOCAL audit.bypass = 'off'")
        with pytest.raises(psycopg2.errors.RaiseException) as exc:
            cur.execute(f"TRUNCATE {qualified}")
        assert message in str(exc.value)
    finally:
        cur.execute("ROLLBACK")
        cur.close()


@pytest.mark.parametrize("qualified", [qualified for qualified, _ in _GUARDED])
def test_guard_is_an_enabled_before_truncate_statement_trigger(db_engine, qualified):
    schema, table = qualified.split(".")
    cur = db_engine.cursor()
    row = _guard_row(cur, schema, table)
    cur.close()
    assert row is not None, f"{qualified} has no {no_truncate_trigger(table)}"
    tgtype, enabled = row
    assert tgtype & _TRIGGER_TYPE_TRUNCATE
    assert tgtype & _TRIGGER_TYPE_BEFORE
    assert not tgtype & _TRIGGER_TYPE_ROW, "must be FOR EACH STATEMENT: row triggers never see TRUNCATE"
    assert enabled == "O"


def test_setting_up_another_schema_leaves_public_guards_alone(db_engine):
    """Connections run with search_path '<schema>, public'. Setting up a schema
    that holds only security_events must not rebuild public.audit_logs's
    triggers around functions living in that schema: dropping the schema would
    then take public's guards with it (tests/test_event_retention.py's fixture
    did exactly this, so in a randomly ordered run the guard tests above failed)."""
    from migrations import audit_integrity as ai
    scratch = "truncate_guard_it"
    cur = db_engine.cursor()
    cur.execute(f"DROP SCHEMA IF EXISTS {scratch} CASCADE")
    cur.execute(f"CREATE SCHEMA {scratch}")
    try:
        cur.execute(f"SET search_path TO {scratch}, public")
        cur.execute(f"CREATE TABLE {scratch}.security_events (LIKE public.security_events INCLUDING DEFAULTS)")
        cur.execute(f"ALTER TABLE {scratch}.security_events ADD PRIMARY KEY (id)")
        ai.init_audit_integrity(cur, db_engine)
    finally:
        cur.execute("SET search_path TO public")
        cur.execute(f"DROP SCHEMA IF EXISTS {scratch} CASCADE")
    for trigger in ("trg_audit_logs_immutable", "trg_audit_logs_chain", no_truncate_trigger("audit_logs")):
        cur.execute("SELECT 1 FROM pg_trigger WHERE tgrelid = 'public.audit_logs'::regclass AND tgname = %s",
                    (trigger,))
        assert cur.fetchone(), f"public.audit_logs lost {trigger}"
    cur.close()


def test_factory_reset_knows_every_guarded_table():
    assert _factory_reset()._NO_TRUNCATE_GUARDED == set(APPEND_ONLY_TABLES)


def test_factory_reset_truncates_through_the_guard_and_turns_it_back_on(db_engine):
    factory_reset = _factory_reset()
    cur = db_engine.cursor()
    try:
        cur.execute("BEGIN")
        cur.execute(
            "INSERT INTO security_events (event_type, level, message, identifier) "
            "VALUES ('test.truncate_guard', 'INFO', 'probe', 'TRUNCATE_GUARD_PROBE')")
        factory_reset._truncate(cur, "public", "security_events")
        cur.execute("SELECT COUNT(*) FROM security_events")
        assert cur.fetchone()[0] == 0
        assert _guard_row(cur, "public", "security_events")[1] == "O", "guard must be back on before the commit"
        with pytest.raises(psycopg2.errors.RaiseException):
            cur.execute("TRUNCATE public.security_events")
    finally:
        cur.execute("ROLLBACK")
        cur.close()


def test_factory_reset_leaves_unguarded_tables_alone():
    """No ALTER TABLE for an ordinary table, and none for a guarded table on a
    database that predates the guard."""
    factory_reset = _factory_reset()
    seen = []

    class _Cursor:
        def execute(self, sql, params=None):
            seen.append(sql)

        def fetchone(self):
            return None  # _has_trigger: no such trigger

    factory_reset._truncate(_Cursor(), "public", "attendance")
    factory_reset._truncate(_Cursor(), "public", "audit_logs")
    assert not [sql for sql in seen if sql.startswith("ALTER TABLE")]
    assert 'TRUNCATE TABLE "public"."attendance" CASCADE' in seen
    assert 'TRUNCATE TABLE "public"."audit_logs" CASCADE' in seen
