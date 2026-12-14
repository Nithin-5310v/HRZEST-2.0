"""Pooled connections must survive a PostgreSQL restart.

Automatic security updates restart PostgreSQL. Every idle connection in the
pool then belongs to a server process that is gone, and the next requests
failed with "SSL connection has been closed unexpectedly" until the pool
had cycled through them. A borrower now closes such a connection and takes
another, and nothing that fails while borrowing leaves a connection out of
the pool (each one used to shrink it for good).

The restart is simulated with pg_terminate_backend() on the pool's idle
connections, sent from a separate connection outside the pool.
"""
import time

import psycopg2
import psycopg2.pool
import pytest

import database


@pytest.fixture
def pg_pool():
    database.get_db_connection().close()        # builds the pool if needed
    pool = database._pool
    if not isinstance(pool, psycopg2.pool.AbstractConnectionPool):
        pytest.skip("needs PostgreSQL")
    held = [database.get_db_connection() for _ in range(3)]
    for db in held:                             # leave idle connections to kill
        db.close()
    return pool


def _kill_idle_connections(pool):
    """Terminate every idle pooled connection's server process, the way a
    PostgreSQL restart does, and wait until they are gone."""
    pids = [c.info.backend_pid for c in list(pool._pool) if not c.closed]
    assert pids, "the pool has no idle connections to kill"
    admin = psycopg2.connect(**database._DB_CONFIG)
    try:
        admin.autocommit = True
        cur = admin.cursor()
        cur.execute("SELECT pg_terminate_backend(pid) FROM unnest(%s::int[]) AS pid", (pids,))
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            cur.execute("SELECT count(*) FROM pg_stat_activity WHERE pid = ANY(%s)", (pids,))
            if cur.fetchone()[0] == 0:
                break
            time.sleep(0.05)
        else:
            pytest.fail("the terminated server processes did not go away")
    finally:
        admin.close()
    return set(pids)


def _backend_pid(db):
    cur = db.cursor()
    cur.execute("SELECT pg_backend_pid()")
    pid = cur.fetchone()[0]
    cur.close()
    return pid


def _checked_out(pool):
    """The connections out of the pool now (kept, so none is mistaken for another)."""
    return list(pool._used.values())


def _assert_none_left_out(pool, before):
    """Nothing this test borrowed is still out of the pool: every connection
    out now was already out when it started. A count would also drop when
    some other borrower gives one back mid-test -- a background thread, or a
    connection an earlier test dropped that the garbage collector returns
    (_PooledConnection.__del__) -- and fail with "assert 0 == 1" (Jenkins
    main #206)."""
    left = [c for c in _checked_out(pool) if not any(c is b for b in before)]
    assert left == [], f"{len(left)} connection(s) left out of the pool"


def test_borrow_after_a_restart_gets_a_live_connection(pg_pool):
    out_before = _checked_out(pg_pool)
    killed = _kill_idle_connections(pg_pool)
    db = database.get_db_connection()
    try:
        assert _backend_pid(db) not in killed
    finally:
        db.close()
    _assert_none_left_out(pg_pool, out_before)


def test_every_dead_idle_connection_is_replaced(pg_pool):
    killed = _kill_idle_connections(pg_pool)
    held = [database.get_tenant_db("public") for _ in range(len(killed) + 1)]
    try:
        pids = {_backend_pid(db) for db in held}
    finally:
        for db in held:
            db.close()
    assert len(pids) == len(held) and not pids & killed


def test_a_death_only_the_first_statement_sees_is_retried(pg_pool, monkeypatch):
    # The no-round-trip check can miss a death the server hasn't reported
    # yet; the search_path SET then fails, and the borrow must still work.
    monkeypatch.setattr(database, "_alive", lambda conn: True)
    out_before = _checked_out(pg_pool)
    killed = _kill_idle_connections(pg_pool)
    db = database.get_master_db()
    try:
        assert _backend_pid(db) not in killed
    finally:
        db.close()
    _assert_none_left_out(pg_pool, out_before)


def test_a_failed_borrow_gives_the_connection_back(pg_pool):
    out_before = _checked_out(pg_pool)
    for _ in range(3):
        with pytest.raises(ValueError):
            database.get_tenant_db("no such; schema")
    _assert_none_left_out(pg_pool, out_before)


def test_the_owner_pool_skips_dead_connections_too(monkeypatch):
    class _Conn:
        autocommit = False

    dead, live = _Conn(), _Conn()

    class _OwnerPool:
        def __init__(self):
            self.idle = [live, dead]            # getconn() pops: dead first
            self.returned = []

        def getconn(self):
            return self.idle.pop()

        def putconn(self, conn, close=False):
            self.returned.append((conn, close))

    owner = _OwnerPool()
    monkeypatch.setattr(database, "_in_owner_context", lambda: True)
    monkeypatch.setattr(database, "_get_owner_pool", lambda: owner)
    monkeypatch.setattr(database, "_alive", lambda conn: conn is not dead)
    pool, conn = database._borrow()
    assert pool is owner and conn is live and live.autocommit is True
    assert owner.returned == [(dead, True)]     # closed, slot given back


def test_live_connections_are_not_thrown_away(pg_pool, monkeypatch):
    discarded = []
    monkeypatch.setattr(database, "_discard", lambda pool, conn: discarded.append(conn))
    for _ in range(5):
        database.get_db_connection().close()
    assert discarded == []
    assert all(database._alive(c) for c in list(pg_pool._pool))
