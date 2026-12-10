"""security_events retention (utils/event_retention.py): old months are archived
to files, checked, and only then removed -- and the audit hash chain still
verifies afterwards, from its recorded new start.

Runs against a fresh schema with a real security_events table and the real
chain migration (like tests/test_audit_integrity.py), so nothing touches the
suite's own events.
"""
import datetime
import gzip
import json
import os

import psycopg2
import pytest

from migrations import audit_integrity as ai
from utils import audit_chain
from utils import event_retention as er

SCHEMA = "retention_it"


@pytest.fixture
def table(db_engine):
    cur = db_engine.cursor()
    cur.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    cur.execute(f"CREATE SCHEMA {SCHEMA}")
    cur.execute(f"SET search_path TO {SCHEMA}, public")
    cur.execute(f"CREATE TABLE {SCHEMA}.security_events (LIKE public.security_events INCLUDING DEFAULTS)")
    cur.execute(f"ALTER TABLE {SCHEMA}.security_events ADD PRIMARY KEY (id)")
    ai.init_audit_integrity(cur, db_engine)
    yield cur
    cur.execute("SET search_path TO public")
    cur.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    cur.close()


def _months_ago(cur, months, day=10):
    """A timestamp `months` calendar months before the database's today."""
    cur.execute("SELECT LOCALTIMESTAMP")
    now = cur.fetchone()[0]
    y, m = now.year, now.month - months
    while m <= 0:
        y, m = y - 1, m + 12
    return datetime.datetime(y, m, day, 12, 0, 0)


def _ev(cur, created_at, msg="event", n=1):
    for i in range(n):
        cur.execute("INSERT INTO security_events (event_type, level, message, identifier, ip, created_at) "
                    "VALUES ('auth.failure','WARNING',%s,'bob','203.0.113.9',%s)", (f"{msg} {i}", created_at))


def _count(cur):
    cur.execute(f"SELECT COUNT(*) FROM {SCHEMA}.security_events")
    return cur.fetchone()[0]


def _cfg(tmp_path, days=200):
    return {"on": True, "days": days, "dir": str(tmp_path / "archive"), "reason": None}


def _verify(cur, **kw):
    return audit_chain.verify_table(cur, SCHEMA, "security_events", **kw)


class TestArchiveAndRemove:
    def test_the_oldest_month_goes_first_and_the_chain_still_verifies(self, table, tmp_path):
        _ev(table, _months_ago(table, 14), "jan", 3)
        _ev(table, _months_ago(table, 13), "feb", 2)
        _ev(table, _months_ago(table, 0, day=1), "now", 2)
        cfg = _cfg(tmp_path)

        first = er.run_once(SCHEMA, cfg)
        assert (first["status"], first["rows"]) == ("archived", 3)
        assert _count(table) == 4
        report = _verify(table)
        assert report["ok"], report["violations"]
        assert report["chain_start"]["archived_rows"] == 3

        path = os.path.join(cfg["dir"], first["file"])
        assert er.verify_archive(path) == []
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            rows = [json.loads(line) for line in fh]
        assert [r["message"] for r in rows] == ["jan 0", "jan 1", "jan 2"]

        assert er.run_once(SCHEMA, cfg)["rows"] == 2              # next night: the next month
        assert er.run_once(SCHEMA, cfg)["status"] == "nothing"    # the rest is too recent
        assert _count(table) == 2 and _verify(table)["ok"]
        months = [m["month"] for m in er.list_archives(cfg["dir"])]
        assert len(months) == 2 and months[0] == first["month"] and months[1] > months[0]

    def test_the_append_only_trigger_is_back_on_afterwards(self, table, tmp_path):
        _ev(table, _months_ago(table, 14), "old")
        _ev(table, _months_ago(table, 0, day=1), "new")
        er.run_once(SCHEMA, _cfg(tmp_path))
        with pytest.raises(psycopg2.Error):
            table.execute(f"DELETE FROM {SCHEMA}.security_events")
        assert _count(table) == 1

    def test_new_rows_keep_chaining_after_an_archive(self, table, tmp_path):
        _ev(table, _months_ago(table, 14), "old", 2)
        _ev(table, _months_ago(table, 0, day=1), "new")
        er.run_once(SCHEMA, _cfg(tmp_path))
        _ev(table, _months_ago(table, 0, day=2), "later", 3)
        assert _verify(table)["ok"] and _count(table) == 4

    def test_rows_the_chain_never_covered_go_with_their_month(self, table, tmp_path):
        table.execute(f"ALTER TABLE {SCHEMA}.security_events DISABLE TRIGGER trg_security_events_chain")
        _ev(table, _months_ago(table, 15), "legacy", 2)                  # written before the chain existed
        table.execute(f"ALTER TABLE {SCHEMA}.security_events ENABLE TRIGGER trg_security_events_chain")
        _ev(table, _months_ago(table, 0, day=1), "new")
        result = er.run_once(SCHEMA, _cfg(tmp_path))
        assert result["rows"] == 2 and _count(table) == 1
        [manifest] = er.list_archives(str(tmp_path / "archive"))
        assert (manifest["chained_rows"], manifest["unchained_rows"]) == (0, 2)
        assert _verify(table)["ok"]


class TestNeverDeletesWhatItShouldNot:
    def test_off_until_configured_and_never_under_180_days(self, monkeypatch):
        for k in ("SECURITY_EVENTS_RETENTION_DAYS", "SECURITY_EVENTS_ARCHIVE_DIR"):
            monkeypatch.delenv(k, raising=False)
        assert er.run_once()["status"] == "off"
        monkeypatch.setenv("SECURITY_EVENTS_ARCHIVE_DIR", "/tmp/x")
        monkeypatch.setenv("SECURITY_EVENTS_RETENTION_DAYS", "90")
        assert "at least 180" in er.config()["reason"]
        monkeypatch.setenv("SECURITY_EVENTS_RETENTION_DAYS", "365")
        monkeypatch.delenv("SECURITY_EVENTS_ARCHIVE_DIR")
        assert "nothing is deleted without an archive" in er.config()["reason"]
        monkeypatch.setenv("SECURITY_EVENTS_ARCHIVE_DIR", "/tmp/x")
        assert er.config()["on"]

    def test_a_month_inside_the_retention_period_stays(self, table, tmp_path):
        _ev(table, _months_ago(table, 3), "recent-ish", 2)
        assert er.run_once(SCHEMA, _cfg(tmp_path, days=180))["status"] == "nothing"
        assert _count(table) == 2

    def test_a_tampered_row_stops_the_run_and_nothing_is_deleted(self, table, tmp_path):
        _ev(table, _months_ago(table, 14), "old", 3)
        _ev(table, _months_ago(table, 0, day=1), "new")
        table.execute("SET audit.bypass = 'on'")
        table.execute(f"UPDATE {SCHEMA}.security_events SET message='rewritten' WHERE message='old 1'")
        table.execute("SET audit.bypass = 'off'")
        with pytest.raises(er.RetentionError, match="no longer matches its stored hash"):
            er.run_once(SCHEMA, _cfg(tmp_path))
        assert _count(table) == 4
        assert not os.listdir(tmp_path / "archive")                 # no half-written file left

    def test_it_never_deletes_past_the_first_newer_row_in_the_chain(self, table, tmp_path):
        _ev(table, _months_ago(table, 0, day=1), "new")             # chained first ...
        _ev(table, _months_ago(table, 14), "late-written old")      # ... this old-dated row after it
        assert er.run_once(SCHEMA, _cfg(tmp_path))["status"] == "nothing"
        assert _count(table) == 2 and _verify(table)["ok"]


class TestArchivesAndAnchors:
    def test_a_changed_archive_file_is_caught(self, table, tmp_path):
        _ev(table, _months_ago(table, 14), "old", 2)
        _ev(table, _months_ago(table, 0, day=1), "new")
        cfg = _cfg(tmp_path)
        path = os.path.join(cfg["dir"], er.run_once(SCHEMA, cfg)["file"])
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            lines = fh.read().replace("old 1", "edited")
        with gzip.open(path, "wt", encoding="utf-8") as fh:
            fh.write(lines)
        problems = er.verify_archive(path)
        assert any("SHA-256" in p for p in problems)
        from scripts import security_events_archive as cli
        assert cli.main(["verify", path]) == 2

    def test_an_anchor_on_an_archived_row_counts_once_the_archives_are_given(self, table, tmp_path):
        _ev(table, _months_ago(table, 14), "old", 2)
        table.execute(f"SELECT row_hash FROM {SCHEMA}.security_events ORDER BY id DESC LIMIT 1")
        anchor = table.fetchone()[0]                                 # the head when it was shipped off-box
        _ev(table, _months_ago(table, 0, day=1), "new")
        cfg = _cfg(tmp_path)
        er.run_once(SCHEMA, cfg)
        assert _verify(table, anchors=[anchor])["ok"]                # it is the new chain start
        _ev(table, _months_ago(table, 0, day=2), "later")
        older = er.list_archives(cfg["dir"])[0]["chain_start_before"]
        assert older == ai.GENESIS_HASH
        with gzip.open(os.path.join(cfg["dir"], er.list_archives(cfg["dir"])[0]["file"]), "rt") as fh:
            first_archived = json.loads(fh.readline())["row_hash"]
        assert not _verify(table, anchors=[first_archived])["ok"]    # gone, and nothing says where
        assert _verify(table, anchors=[first_archived], archived=er.archived_hashes(cfg["dir"]))["ok"]


class TestReporting:
    def test_posture_says_whether_it_is_on(self, monkeypatch, tmp_path):
        from utils import soc_queries
        got = []

        def add(cid, title, status, detail, fix=""):
            got.append((status, detail))
        monkeypatch.delenv("SECURITY_EVENTS_RETENTION_DAYS", raising=False)
        monkeypatch.delenv("SECURITY_EVENTS_ARCHIVE_DIR", raising=False)
        soc_queries._retention_check(add)
        monkeypatch.setenv("SECURITY_EVENTS_RETENTION_DAYS", "365")
        monkeypatch.setenv("SECURITY_EVENTS_ARCHIVE_DIR", str(tmp_path))
        soc_queries._retention_check(add)
        assert got[0][0] == "warn" and "The table only grows" in got[0][1]
        assert got[1] == ("pass", "Keeps 365 days; nothing old enough to archive yet.")

    def test_a_failed_night_reaches_the_soc(self, monkeypatch):
        import extensions
        seen = []
        monkeypatch.setattr(extensions, "log_security_event", lambda et, msg, **f: seen.append((et, f.get("level"))))

        def boom(*a, **k):
            raise er.RetentionError("row 7 no longer matches its stored hash")
        monkeypatch.setattr(er, "run_once", boom)
        assert er.run_scheduled()["status"] == "failed"
        assert seen == [("audit.retention_failed", "ERROR")]
