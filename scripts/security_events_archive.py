#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Security event retention by hand (utils/event_retention.py; the app runs it nightly).

    python scripts/security_events_archive.py status          # settings, chain start, archives
    python scripts/security_events_archive.py run             # archive + remove the oldest month due
    python scripts/security_events_archive.py run --all       # ... every month due, one at a time
    python scripts/security_events_archive.py verify [FILE..]  # re-check archives (default: all in the folder)

Reads SECURITY_EVENTS_RETENTION_DAYS and SECURITY_EVENTS_ARCHIVE_DIR like the app.
An archive is gzip JSON lines, one security_events row per line, with a
.manifest.json beside it: `zcat security_events-2026-01-*.jsonl.gz | head` reads it.

Exit status: 0 fine, 2 a problem (a run stopped, or an archive does not check out), 3 could not run.
"""
import argparse
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    run = sub.add_parser("run")
    run.add_argument("--all", action="store_true", help="every month that is due, not just the oldest")
    ver = sub.add_parser("verify")
    ver.add_argument("files", nargs="*")
    args = ap.parse_args(argv)

    from utils import event_retention as er
    cfg = er.config()

    if args.cmd == "verify":
        files = args.files or sorted(glob.glob(os.path.join(cfg["dir"] or ".", "security_events-*.jsonl.gz")))
        if not files:
            print("no archives found")
            return 0
        bad = 0
        for path in files:
            problems = er.verify_archive(path)
            print(("OK    " if not problems else "FAIL  ") + os.path.basename(path))
            for p in problems:
                print("      " + p)
            bad += bool(problems)
        return 2 if bad else 0

    if args.cmd == "status":
        print(json.dumps({"config": cfg}, indent=1, default=str))
        try:
            from database import get_db_connection, owner_privileges
            with owner_privileges():
                conn = get_db_connection()
                cur = conn.cursor()
                start = er.chain_start(cur)
                due = er.plan(cur, cfg["days"]) if cfg["on"] else None
                cur.close()
                conn.close()
            print(json.dumps({"chain_start": start[0], "start_after_id": start[1], "archived_rows": start[2],
                              "next_month_due": due and due["month"]}, indent=1, default=str))
        except Exception as exc:  # noqa: BLE001 -- CLI boundary
            print(f"database: {exc}", file=sys.stderr)
            return 3
        for m in er.list_archives(cfg["dir"]):
            print(f"{m['month']}  {m['rows']:>9,} rows  {m['file']}  archived {m['archived_at'][:19]}")
        return 0

    if not cfg["on"]:
        print(f"retention is off: {cfg['reason']}", file=sys.stderr)
        return 3
    while True:
        try:
            result = er.run_once(cfg=cfg)
        except er.RetentionError as exc:
            print(f"stopped: {exc}", file=sys.stderr)
            return 2
        except Exception as exc:  # noqa: BLE001 -- CLI boundary
            print(f"could not run: {exc}", file=sys.stderr)
            return 3
        if result["status"] != "archived":
            print("nothing (more) to archive")
            return 0
        print(f"archived {result['month']}: {result['rows']:,} rows -> {result['file']}")
        if not args.all:
            return 0


if __name__ == "__main__":
    sys.exit(main())
