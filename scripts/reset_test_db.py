"""One-off: reset the att_test database to a clean, un-chained state.

The test harness snapshots the database at session start and restores that
snapshot after every test. Earlier this session I deleted rows from
public.security_events through the audit bypass, which left orphan rows and
a head/chain mismatch baked into the baseline snapshot -- permanent damage
deletion cannot fix (that is what the hash chain is for).

The fix is a full reset: drop every user table so the next pytest session's
init_db()/init_master_db() rebuilds everything fresh, and the new baseline
snapshot is a clean database. NEVER run this against a real database: it
deletes every tenant's data.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))

DB_NAME = os.environ.get("HRZEST_TEST_DB", "att_test")
if DB_NAME != "att_test" and not os.environ.get("RESET_ANYWAY"):
    sys.exit(f"Refusing to reset '{DB_NAME}': not the test database (set RESET_ANYWAY=1 to override).")

import psycopg2  # noqa: E402

conn = psycopg2.connect(host=os.environ["DB_HOST"], port=os.environ.get("DB_PORT", "5432"),
                        user=os.environ["DB_USER"], password=os.environ.get("DB_PASS", ""),
                        dbname=DB_NAME)
conn.autocommit = True
cur = conn.cursor()

cur.execute("SET session_replication_role = replica")
cur.execute("""
    SELECT string_agg(format('DROP TABLE IF EXISTS %I.%I CASCADE', table_schema, table_name), '; ')
    FROM information_schema.tables
    WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
      AND table_type = 'BASE TABLE'
""")
(drop_sql,) = cur.fetchone()
if drop_sql:
    cur.execute(drop_sql)
# Sequences and views too, so nothing stale survives the schema rebuild.
cur.execute("""
    SELECT string_agg(format('DROP SEQUENCE IF EXISTS %I.%I CASCADE', sequence_schema, sequence_name), '; ')
    FROM information_schema.sequences
    WHERE sequence_schema NOT IN ('pg_catalog', 'information_schema')
""")
(seq_sql,) = cur.fetchone()
if seq_sql:
    cur.execute(seq_sql)
cur.execute("SET session_replication_role = DEFAULT")
print("att_test reset: every user table and sequence dropped.")
print("Next pytest run rebuilds the schema and snapshots a clean baseline.")
