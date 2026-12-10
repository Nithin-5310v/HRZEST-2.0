# -*- coding: utf-8 -*-
"""Read-only report: what deleted employees left behind.

Until utils/employee_delete.py, deleting an employee removed the employee
row, a few tables and the photo / QR files. The rest stayed under the old
ID, and the next new employee could be given that ID again. This script
changes nothing (its database session is read-only). For every company it
reports:

  1. leftover rows: rows whose employee ID is no longer an employee;
  2. IDs deleted and used again: IDs with a delete_employee entry in the
     audit log that are employees again now, and how many of their rows are
     older than that deletion (they belong to the previous person);
  3. leftover role logins: non-Administrator admin logins named like an
     employee ID (letters, then digits) that is no longer an employee -- the
     next employee given that ID would sign in with that role;
  4. missing foreign keys: the fk_constraints_v1 keys that delete rows
     together with their employee, where they were never added;
and across all companies:
  5. leftover files: uploaded documents, onboarding files and QR codes that
     no row points to, and face photos of IDs that are gone.

Only counts, company schema names and (with --ids) employee IDs are printed:
no names, contents or file names.

Run on the app server from the repo root, with the app's .env:

    python scripts/report_employee_leftovers.py [--ids]
"""
import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Rows keyed by an employee ID that deleting an employee keeps on purpose.
KEPT = (("salary_disbursement_items", "employee_id"), ("consent_records", "employee_id"),
        ("privacy_requests", "employee_id"))
# Keyed by a login name or address, not only by employee IDs: an unknown
# value there is not a leftover, so these are not counted.
SIGN_IN_TABLES = {"api_tokens", "push_tokens", "known_login_ips", "login_attempts", "session_risk",
                  "login_otp_challenges", "mobile_bridge_tokens", "admin_ui_prefs"}
# migrations/column_migrations.py, _run_fk_backstop_migration.
FK_TABLES = ("attendance", "salary_config", "leave_requests", "resignation_requests", "notifications", "tickets",
             "employee_incentives", "employee_experience", "employee_education", "leave_balances",
             "employee_documents", "performance_reviews", "overtime_records", "compoff_balance",
             "employee_onboarding")
TIME_COLUMNS = ("created_at", "uploaded_at", "generated_at", "requested_at", "assigned_date", "date")
ROLE_LOGIN = re.compile(r"^[A-Za-z]+[-_/]?\d+$")
PRIVATE_FOLDERS = ("employee_documents", "onboarding_docs", "qrcodes")


def employee_tables():
    from utils.employee_delete import OWN_ROWS
    return [(t, c) for t, c in OWN_ROWS if t not in SIGN_IN_TABLES] + list(KEPT)


def _columns(cur, table):
    cur.execute("SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = %s", (table,))
    return {r[0] for r in cur.fetchall()}


def private_key(ref):
    """A stored file reference as its path under private_uploads/, so refs
    saved with a different absolute root still match the file."""
    p = str(ref or "").replace("\\", "/")
    i = p.rfind("/private_uploads/")
    return p[i + len("/private_uploads/"):] if i >= 0 else None


def scan_company(cur):
    """One company's report (the cursor's schema). -> dict, see main()."""
    out = {"rows": {}, "reused": {}, "role_logins": [], "missing_fks": [], "refs": set(), "employees": set()}
    if not _columns(cur, "employees"):
        return None
    cur.execute("SELECT employee_id, face_image, qr_code FROM employees")
    for emp_id, face, qr in cur.fetchall():
        out["employees"].add(emp_id)
        out["refs"].update(k for k in (private_key(face), private_key(qr)) if k)

    targets = employee_tables() + [("employees", "manager_id"), ("admin_users", "linked_employee_id")]
    for table, col in targets:
        if col not in _columns(cur, table):
            continue
        cur.execute(f'SELECT t."{col}", COUNT(*) FROM "{table}" t WHERE t."{col}" IS NOT NULL '  # nosec B608
                    f'AND NOT EXISTS (SELECT 1 FROM employees e WHERE e.employee_id = t."{col}") GROUP BY 1')
        found = dict(cur.fetchall())
        if found:
            out["rows"][f"{table}.{col}"] = found
    have_ann = _columns(cur, "announcements")
    if {"target_employee_id", "visibility"} <= have_ann:
        cur.execute("SELECT a.target_employee_id, COUNT(*) FROM announcements a WHERE a.visibility='private' "
                    "AND a.target_employee_id IS NOT NULL AND NOT EXISTS "
                    "(SELECT 1 FROM employees e WHERE e.employee_id = a.target_employee_id) GROUP BY 1")
        found = dict(cur.fetchall())
        if found:
            out["rows"]["announcements.target_employee_id (private)"] = found

    for table, col in (("employee_documents", "stored_name"), ("employee_onboarding_tasks", "document_path")):
        if col in _columns(cur, table):
            cur.execute(f'SELECT "{col}" FROM "{table}" WHERE "{col}" IS NOT NULL')  # nosec B608 -- constants
            out["refs"].update(k for (ref,) in cur.fetchall() if (k := private_key(ref)))

    if {"action", "target_id", "created_at"} <= _columns(cur, "audit_logs"):
        cur.execute("SELECT a.target_id, MAX(a.created_at) FROM audit_logs a "
                    "WHERE a.action='delete_employee' AND a.target_table='employees' "
                    "AND EXISTS (SELECT 1 FROM employees e WHERE e.employee_id = a.target_id) GROUP BY 1")
        for emp_id, deleted_at in cur.fetchall():
            older = {}
            for table, col in employee_tables():
                cols = _columns(cur, table)
                when = next((c for c in TIME_COLUMNS if c in cols), None)
                if col in cols and when:
                    cur.execute(f'SELECT COUNT(*) FROM "{table}" WHERE "{col}"=%s AND "{when}" < %s',  # nosec B608
                                (emp_id, deleted_at))
                    n = cur.fetchone()[0]
                    if n:
                        older[table] = n
            out["reused"][emp_id] = (deleted_at, older)

    if {"username", "role"} <= _columns(cur, "admin_users"):
        cur.execute("SELECT u.username FROM admin_users u WHERE u.role <> 'admin' AND NOT EXISTS "
                    "(SELECT 1 FROM employees e WHERE e.employee_id = u.username)")
        out["role_logins"] = sorted(u for (u,) in cur.fetchall() if u and ROLE_LOGIN.match(u))

    cur.execute("""
        SELECT cl.relname FROM pg_constraint c
        JOIN pg_class cl ON cl.oid = c.conrelid JOIN pg_class ref ON ref.oid = c.confrelid
        JOIN pg_namespace n ON n.oid = c.connamespace
        WHERE c.contype = 'f' AND ref.relname = 'employees' AND n.nspname = current_schema()
          AND c.confdeltype = 'c'
    """)
    cascading = {r[0] for r in cur.fetchall()}
    out["missing_fks"] = [t for t in FK_TABLES if t not in cascading and _columns(cur, t)]
    return out


def leftover_private_files(private_root, refs):
    """{folder: n} files under private_uploads/<folder>/ that no row points to."""
    out = {}
    for folder in PRIVATE_FOLDERS:
        base = os.path.join(private_root, folder)
        n = 0
        for dirpath, _dirs, names in os.walk(base):
            for name in names:
                rel = os.path.relpath(os.path.join(dirpath, name), private_root).replace(os.sep, "/")
                n += rel not in refs
        if n:
            out[folder] = n
    return out


def leftover_photos(company_dir, employee_ids):
    """(reference photos, check-in photos) in a company's photo folder whose
    employee ID is gone. Check-in photos also age out on their own."""
    photos = logs = 0
    if os.path.isdir(company_dir):
        with os.scandir(company_dir) as it:
            for e in it:
                if e.is_file() and e.name.lower().endswith(".jpg") and e.name[:-4] not in employee_ids:
                    photos += 1
    face_logs = os.path.join(company_dir, "face_logs")
    if os.path.isdir(face_logs):
        with os.scandir(face_logs) as it:
            for e in it:
                if e.is_file() and not any(e.name.startswith(f"{i}_") for i in employee_ids):
                    logs += 1
    return photos, logs


def _companies(get_master_db):
    m = get_master_db()
    cur = m.cursor()
    cur.execute("SELECT db_name FROM tenants")
    names = [r[0] for r in cur.fetchall()]
    cur.close()
    m.close()
    return ["public"] + sorted({n for n in names if n and n != "public"})


def _ids(found, show):
    return f"  [{', '.join(sorted(found))}]" if show else ""


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--ids", action="store_true", help="also list the employee IDs involved")
    args = ap.parse_args()

    from database import get_master_db, get_tenant_db
    from extensions import app
    from utils import storage, tenant_files

    all_refs, problems = set(), 0
    with app.app_context():
        for company in _companies(get_master_db):
            db = get_tenant_db(company)
            cur = db.cursor()
            conn = cur.connection
            try:
                conn.commit()                       # only the search_path SET is open: keep it
                conn.set_session(readonly=True)     # every query below runs read-only
                cur.execute("SELECT current_schema()")
                # A registry entry without its schema would fall through to public: skip it.
                report = scan_company(cur) if cur.fetchone()[0] == company else None
            except Exception as exc:
                print(f"\n== {company}: could not be read ({type(exc).__name__})")
                problems += 1
                continue
            finally:
                conn.rollback()
                conn.set_session(readonly=False)
                cur.close()
                db.close()
            if report is None:
                continue
            all_refs |= report["refs"]
            try:
                photos, logs = leftover_photos(tenant_files.tenant_upload_dir(company, create=False),
                                               report["employees"])
            except ValueError:
                photos = logs = 0
            lines = []
            for where, found in sorted(report["rows"].items()):
                lines.append(f"  leftover rows   {where:48} {sum(found.values()):6} rows, "
                             f"{len(found)} IDs{_ids(found, args.ids)}")
            for emp_id, (deleted_at, older) in sorted(report["reused"].items()):
                detail = ", ".join(f"{t} {n}" for t, n in sorted(older.items())) or "no older rows"
                lines.append(f"  ID used again   {emp_id if args.ids else '(ID hidden, use --ids)':20} "
                             f"deleted {deleted_at:%Y-%m-%d}; older rows: {detail}")
            if report["role_logins"]:
                lines.append(f"  role logins     {len(report['role_logins'])} non-Administrator login(s) named "
                             f"after a deleted employee ID{_ids(report['role_logins'], args.ids)}")
            if report["missing_fks"]:
                lines.append(f"  missing keys    {', '.join(report['missing_fks'])}")
            if photos or logs:
                lines.append(f"  photo files     {photos} reference photo(s), {logs} check-in photo(s) of IDs "
                             "that are gone")
            if lines:
                problems += 1
                print(f"\n== {company}")
                print("\n".join(lines))
        files = leftover_private_files(os.path.join(storage._APP_ROOT, "private_uploads"), all_refs)
    if files:
        problems += 1
        print("\n== private_uploads (all companies)")
        for folder, n in sorted(files.items()):
            print(f"  leftover files  {folder:48} {n:6} files no row points to")
    print("\nNothing left behind." if not problems else "\nRead-only: nothing was changed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
