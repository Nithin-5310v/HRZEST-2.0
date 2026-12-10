# -*- coding: utf-8 -*-
"""Retention for security_events: old months go to archive files, are checked,
and only then leave the database -- without breaking the audit hash chain
(migrations/audit_integrity.py, utils/audit_chain.py).

Off until both are set (an unset or invalid setting deletes nothing):

  SECURITY_EVENTS_RETENTION_DAYS  days kept in the database; at least MIN_RETENTION_DAYS
  SECURITY_EVENTS_ARCHIVE_DIR     where the archive files go. Keep it on a disk that is
                                  backed up or shipped off the server (docs/SECURITY_HARDENING.md)

One run (daily at 03:15 in one worker, wsgi.py; or scripts/security_events_archive.py)
archives at most one calendar month, the oldest one that ended before the
retention cut-off:

1. walk that month's rows in chain order from the chain's current start, checking
   that the database still hashes each one to its stored row_hash (the verifier's
   own SQL). A row that doesn't stops the run: nothing is archived or deleted, and
   the nightly verification reports it as tampering.
2. write them to <dir>/security_events-<YYYY-MM>-<first id>-<last id>.jsonl.gz and a
   .manifest.json beside it (counts, id range, the chain hash before and after,
   the file's SHA-256), through temporary files and a rename;
3. read the file back: same SHA-256, same row count, every row linking to the one
   before;
4. in ONE transaction, as the owner role: switch the append-only trigger off for
   this transaction only, delete exactly those rows, record the chain's new start
   (audit_chain_head.start_hash / start_id / archived_rows), switch it back on.

The append-only trigger is unchanged. Deleting needs the table's owner (ALTER
TABLE ... DISABLE TRIGGER), which the runtime role is not when DB_OWNER_USER is
set, and nothing younger than MIN_RETENTION_DAYS is ever deleted, whatever the
setting: the CERT-In directions (2022) ask for 180 days of logs kept in India.

The chain walk stops at the first row (in chain order) created on or after the
cut-off: a row written earlier but chained later stays, so what is deleted is
always the chain's unbroken beginning.
"""
import array
import datetime
import gzip
import hashlib
import json
import os
import re

from migrations.audit_integrity import CHAINED_TABLES, GENESIS_HASH, hash_sql_expr

TABLE = "security_events"
MIN_RETENTION_DAYS = 180
TRIGGER = "trg_security_events_immutable"
COLUMNS = CHAINED_TABLES[TABLE] + ("tenant", "prev_hash", "row_hash")
PENDING_LIMIT = 50_000
DELETE_CHUNK = 10_000
LOCK_TIMEOUT_MS = 15_000
_IDENT = re.compile(r"^[A-Za-z0-9_]+$")
_FILE = re.compile(r"^security_events-(\d{4}-\d{2})-(\d+)-(\d+)\.jsonl\.gz$")


class RetentionError(RuntimeError):
    """The run stopped before deleting anything (or rolled the delete back)."""


# ── configuration ────────────────────────────────────────────────────
def config():
    """-> {"on": bool, "days", "dir", "reason"}. Never raises."""
    raw_days = os.environ.get("SECURITY_EVENTS_RETENTION_DAYS", "").strip()
    folder = os.environ.get("SECURITY_EVENTS_ARCHIVE_DIR", "").strip()
    out = {"on": False, "days": None, "dir": folder or None, "reason": None}
    if not raw_days and not folder:
        out["reason"] = "not configured (SECURITY_EVENTS_RETENTION_DAYS, SECURITY_EVENTS_ARCHIVE_DIR)"
        return out
    try:
        days = int(raw_days)
    except ValueError:
        out["reason"] = "SECURITY_EVENTS_RETENTION_DAYS is not a whole number of days"
        return out
    out["days"] = days
    if days < MIN_RETENTION_DAYS:
        out["reason"] = f"SECURITY_EVENTS_RETENTION_DAYS must be at least {MIN_RETENTION_DAYS}"
        return out
    if not folder:
        out["reason"] = "SECURITY_EVENTS_ARCHIVE_DIR is not set: nothing is deleted without an archive"
        return out
    out["on"] = True
    return out


def _q(schema, name):
    if not (_IDENT.match(schema) and _IDENT.match(name)):
        raise ValueError(f"unsafe identifier {schema!r}.{name!r}")
    return f'"{schema}"."{name}"'


def _iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


# ── chain start ──────────────────────────────────────────────────────
def chain_start(cur, schema="public"):
    """-> (start_hash, start_id, archived_rows) for security_events; the genesis
    value while nothing has been archived."""
    cur.execute(f"SELECT * FROM {_q(schema, 'audit_chain_head')} WHERE tbl = %s", (TABLE,))  # nosec B608
    row = cur.fetchone()
    if not row:
        return GENESIS_HASH, None, 0
    rec = dict(zip([d[0] for d in cur.description], row))
    return rec.get("start_hash") or GENESIS_HASH, rec.get("start_id"), rec.get("archived_rows") or 0


# ── planning ─────────────────────────────────────────────────────────
def _month_start(dt):
    return dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _next_month(dt):
    return (_month_start(dt) + datetime.timedelta(days=32)).replace(day=1)


def plan(cur, days, schema="public"):
    """-> {"month", "cutoff"} for the month to archive now, or None. The oldest
    month in the table, when it ended before NOW() - days (database clock)."""
    qt = _q(schema, TABLE)
    cur.execute(f"SELECT MIN(created_at), LOCALTIMESTAMP - (%s * INTERVAL '1 day') FROM {qt}", (days,))  # nosec B608
    oldest, limit = cur.fetchone()
    if oldest is None:
        return None
    cutoff = _next_month(oldest)            # archive rows created before the next month began
    if cutoff > limit:
        return None
    return {"month": oldest.strftime("%Y-%m"), "cutoff": cutoff}


# ── archiving ────────────────────────────────────────────────────────
def _walk(cur, schema, cutoff, start_hash, write):
    """Stream the chain from start_hash in chain order, calling write(row) for each
    row created before `cutoff`, until the first one created on or after it.
    -> (ids, end_hash, chained_count). Raises RetentionError on a row whose
    stored hash the database no longer reproduces."""
    from utils.audit_chain import _stream
    qt = _q(schema, TABLE)
    expected = hash_sql_expr(TABLE, "t.prev_hash", "t")
    cols = ", ".join(f"t.{c}" for c in COLUMNS)
    # Rows past the cut-off by more than the pending window can't be in the prefix.
    sql = (f"SELECT {cols}, {expected} AS expected FROM {qt} t WHERE t.row_hash IS NOT NULL "  # nosec B608
           f"AND t.id <= COALESCE((SELECT MIN(id) FROM {qt} WHERE created_at >= %s) + {PENDING_LIMIT}, 9223372036854775807) "
           "ORDER BY t.id")
    sql = cur.mogrify(sql, (cutoff,)).decode()
    ids = array.array("q")
    cur_hash, pending, chained = start_hash, {}, 0
    idx_prev, idx_hash, idx_created = COLUMNS.index("prev_hash"), COLUMNS.index("row_hash"), COLUMNS.index("created_at")
    for row in _stream(cur, sql):
        rec, exp = row[:len(COLUMNS)], row[len(COLUMNS)]
        if rec[idx_hash] != exp:
            raise RetentionError(f"row {rec[0]} no longer matches its stored hash: nothing was archived "
                                 "(the nightly verification reports it)")
        pending.setdefault(rec[idx_prev], []).append(rec)
        while cur_hash in pending:
            nxt = sorted(pending.pop(cur_hash), key=lambda r: r[0])[0]
            if nxt[idx_created] >= cutoff:
                return ids, cur_hash, chained       # the chain reached the kept part
            write(nxt)
            ids.append(nxt[0])
            chained += 1
            cur_hash = nxt[idx_hash]
        if sum(len(v) for v in pending.values()) > PENDING_LIMIT:
            break
    return ids, cur_hash, chained


def _row_json(rec):
    return json.dumps({c: _iso(v) for c, v in zip(COLUMNS, rec)}, default=str, separators=(",", ":"))


def archive_month(cur, cfg, schema="public", now=None):
    """Steps 1-3 for the planned month. -> manifest dict (with "ids"), or None
    when there is nothing to archive."""
    p = plan(cur, cfg["days"], schema)
    if p is None:
        return None
    start_hash, _start_id, _ = chain_start(cur, schema)
    os.makedirs(cfg["dir"], exist_ok=True)
    tmp = os.path.join(cfg["dir"], f".security_events-{p['month']}.tmp")
    count = 0
    try:
        with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=6) as fh:
            def write(rec):
                nonlocal count
                fh.write(_row_json(rec) + "\n")
                count += 1
            ids, end_hash, chained = _walk(cur, schema, p["cutoff"], start_hash, write)
            # Rows the chain never covered (written before it existed, or whose chaining
            # failed) have no place in it: the month's ones go with the month.
            qt = _q(schema, TABLE)
            cur.execute(f"SELECT {', '.join(COLUMNS)} FROM {qt} WHERE row_hash IS NULL AND created_at < %s ORDER BY id",  # nosec B608
                        (p["cutoff"],))
            for rec in cur.fetchall():
                write(rec)
                ids.append(rec[0])
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    if not ids:
        os.remove(tmp)
        return None
    digest = _sha256(tmp)
    name = f"security_events-{p['month']}-{min(ids)}-{max(ids)}.jsonl.gz"
    path = os.path.join(cfg["dir"], name)
    manifest = {
        "table": TABLE, "schema": schema, "month": p["month"], "cutoff": _iso(p["cutoff"]),
        "rows": count, "chained_rows": chained, "unchained_rows": count - chained,
        "first_id": min(ids), "last_id": max(ids), "chain_start_before": start_hash, "chain_start_after": end_hash,
        "file": name, "sha256": digest, "retention_days": cfg["days"],
        "archived_at": _iso(now or datetime.datetime.now(datetime.timezone.utc)),
    }
    os.replace(tmp, path)
    _write_json(path[:-len(".jsonl.gz")] + ".manifest.json", manifest)
    problems = verify_archive(path)
    if problems:
        raise RetentionError(f"{name} did not read back cleanly ({problems[0]}): nothing was deleted")
    manifest["ids"] = ids
    return manifest


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=1)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def verify_archive(path):
    """-> list of problems with one archive file (empty when it is intact): its
    SHA-256 and row count against the manifest, and its chained rows linking one
    to the next from chain_start_before to chain_start_after."""
    manifest_path = path[:-len(".jsonl.gz")] + ".manifest.json"
    try:
        with open(manifest_path, encoding="utf-8") as fh:
            m = json.load(fh)
    except (OSError, ValueError) as exc:
        return [f"manifest unreadable: {exc}"]
    problems = []
    if _sha256(path) != m.get("sha256"):
        problems.append("SHA-256 differs from the manifest: the file was changed")
    rows, link = 0, m.get("chain_start_before")
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            for line in fh:
                rec = json.loads(line)
                rows += 1
                if rec.get("row_hash") is None:
                    continue
                if rec.get("prev_hash") != link:
                    problems.append(f"row {rec.get('id')} does not link to the row before it")
                    break
                link = rec["row_hash"]
    except (OSError, ValueError, EOFError) as exc:
        return problems + [f"file unreadable: {exc}"]
    if rows != m.get("rows"):
        problems.append(f"{rows} rows in the file, {m.get('rows')} in the manifest")
    if link != m.get("chain_start_after"):
        problems.append("the last chained row is not the chain start the manifest records")
    return problems


def archived_hashes(folder):
    """Every row_hash in the archives under `folder`: lets the verifier accept an
    off-box anchor that points at a row since archived (utils/audit_chain.py)."""
    out = set()
    for name in sorted(os.listdir(folder)) if folder and os.path.isdir(folder) else []:
        if _FILE.match(name):
            with gzip.open(os.path.join(folder, name), "rt", encoding="utf-8") as fh:
                for line in fh:
                    h = json.loads(line).get("row_hash")
                    if h:
                        out.add(h)
    return out


def list_archives(folder):
    """-> manifests of the archives under `folder`, oldest first."""
    out = []
    for name in sorted(os.listdir(folder)) if folder and os.path.isdir(folder) else []:
        if name.endswith(".manifest.json") and name.startswith("security_events-"):
            try:
                with open(os.path.join(folder, name), encoding="utf-8") as fh:
                    out.append(json.load(fh))
            except (OSError, ValueError):
                continue
    return out


# ── deleting ─────────────────────────────────────────────────────────
def delete_archived(cur, manifest, schema="public"):
    """Step 4, in the caller's transaction (the caller commits). The owner role
    switches the append-only trigger off for this transaction only."""
    qt = _q(schema, TABLE)
    cur.execute("SET LOCAL lock_timeout = %s", (f"{LOCK_TIMEOUT_MS}ms",))
    cur.execute("SET LOCAL statement_timeout = '600s'")
    cur.execute(f'ALTER TABLE {qt} DISABLE TRIGGER "{TRIGGER}"')  # nosec B608 -- validated identifiers
    ids = list(manifest["ids"])
    deleted = 0
    for i in range(0, len(ids), DELETE_CHUNK):
        cur.execute(f"DELETE FROM {qt} WHERE id = ANY(%s)", (ids[i:i + DELETE_CHUNK],))  # nosec B608
        deleted += cur.rowcount
    if deleted != len(ids):
        raise RetentionError(f"deleted {deleted} rows, expected {len(ids)}: rolled back")
    cur.execute(f"UPDATE {_q(schema, 'audit_chain_head')} SET start_hash = %s, start_id = %s, "  # nosec B608
                "archived_rows = COALESCE(archived_rows, 0) + %s WHERE tbl = %s",
                (manifest["chain_start_after"], manifest["last_id"], manifest["chained_rows"], TABLE))
    cur.execute(f'ALTER TABLE {qt} ENABLE TRIGGER "{TRIGGER}"')  # nosec B608
    return deleted


# ── one run ──────────────────────────────────────────────────────────
def run_once(schema="public", cfg=None):
    """Archive and delete the oldest month due. -> result dict:
    {"status": "off" | "nothing" | "archived", ...}. Raises RetentionError when
    it stopped (nothing deleted)."""
    from database import get_db_connection, owner_privileges, transaction
    cfg = cfg or config()
    if not cfg["on"]:
        return {"status": "off", "reason": cfg["reason"]}
    with owner_privileges():
        db = get_db_connection()
        try:
            with transaction(db):
                cur = db.cursor()
                cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                manifest = archive_month(cur, cfg, schema)
                cur.close()
            if manifest is None:
                return {"status": "nothing"}
            with transaction(db):
                cur = db.cursor()
                deleted = delete_archived(cur, manifest, schema)
                cur.close()
        finally:
            db.close()
    return {"status": "archived", "month": manifest["month"], "rows": deleted, "file": manifest["file"]}


def run_scheduled():
    """The nightly job: one month, and a security event either way so the SOC
    sees retention working (or failing)."""
    from extensions import app_log, log_security_event
    try:
        result = run_once()
    except Exception as exc:
        log_security_event("audit.retention_failed", f"Security event retention stopped: {exc}"[:300],
                           level="ERROR", identifier=TABLE)
        app_log.error("security_events retention failed: %s", exc)
        return {"status": "failed", "error": str(exc)}
    if result["status"] == "archived":
        log_security_event("audit.retention_archived",
                           f"Archived and removed {result['rows']} security events from {result['month']}",
                           level="INFO", identifier=TABLE, month=result["month"], file=result["file"])
    return result
