"""CONN-01: early returns don't leave a pooled connection checked out.

Two onboarding save routes borrowed a connection, then returned early on a
validation error without closing it. The pool only got it back through
_PooledConnection.__del__ -- a backstop that depends on garbage-collection
timing. The test turns that backstop off and checks the pool.

The count is read with _settle(): background DB writers share the base pool
-- notably async_writer's security-write-worker, which borrows a connection to
flush queued security events -- so an unrelated write in flight would otherwise
inflate the count for a few milliseconds and fail the test at random. _settle()
waits for the pool to return to empty. A connection a route genuinely leaked
never comes back (the backstop is off), so it never settles and the test still
catches it.
"""
import time

import pytest

import database


@pytest.fixture
def no_gc_backstop(monkeypatch):
    monkeypatch.setattr(database._PooledConnection, "__del__", lambda self: None)


@pytest.fixture
def admin(client, seed_admin):
    with client.session_transaction() as sess:
        sess["admin_logged_in"] = True
        sess["admin_username"] = seed_admin["username"]
        sess["admin_role"] = "admin"
    return client


def _checked_out():
    return len(getattr(database._pool, "_used", {}))


def _settle(timeout=3.0):
    """The base pool's checked-out count once transient background borrows have
    been returned. Polls until it reaches 0 or the timeout elapses, then returns
    it -- so a real leak (which never comes back) is reported as still > 0."""
    deadline = time.monotonic() + timeout
    count = _checked_out()
    while count > 0 and time.monotonic() < deadline:
        time.sleep(0.02)
        count = _checked_out()
    return count


@pytest.mark.parametrize("path, form", [
    ("/onboarding_template_save", {"name": ""}),
    ("/onboarding_task_save", {"template_id": "1", "task_title": ""}),
])
def test_validation_errors_return_the_connection(admin, no_gc_backstop, path, form):
    admin.get("/login")      # warm the pool / session
    _settle()                # drain any background write the warm-up queued first
    resp = admin.post(path, data=form)
    assert resp.status_code == 302
    # The early return must not leave a pooled connection checked out: once
    # background writers have handed theirs back, the pool is empty again.
    assert _settle() == 0
