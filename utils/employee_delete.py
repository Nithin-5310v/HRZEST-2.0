# -*- coding: utf-8 -*-
"""Deleting an employee for good: Employees -> Delete
(blueprints/employees/manage.py), the mobile app's DELETE /api/employees/<id>
(blueprints/employees/api.py) and an outgoing Administrator's own profile on
handover (blueprints/admin_handover.py).

Before this, those three deleted the employee row, four tables (attendance,
salary_config, leave_requests, resignation_requests) and the photo and QR
files. The rest stayed under the old ID: the files of uploaded documents
(their rows went with the fk_constraints_v1 foreign keys, where those got
added), offer letters, onboarding task files, punch evidence, sign-in
history, app tokens, private announcements, an HR's or other role-holder's
admin login (named by the employee ID) and other employees' manager / HR
links. New employees get the highest ID + 1, so deleting the newest employee
handed their ID, and all of that, to the next person added -- including
their HR access.

delete_employee() removes every row under the ID, in the caller's
transaction, and returns the files to delete once it commits
(remove_files()). Kept on purpose:
  - audit_logs, security_events: append-only integrity records;
  - consent_records: append-only evidence of consent. A withdrawal is
    recorded for every purpose still granted, so an ID used again starts
    without consent (face check-in reads it: utils/punch_integrity.py);
  - salary_disbursement_items: salary that was paid (run totals, bank
    references);
  - privacy_requests: the request history; open requests are closed.
"""
import json
import os

from extensions import app_log
from utils.own_profile import OWNER_ROLE

# (table, column): rows that belong to the employee. Several also have a
# cascading foreign key (migrations/column_migrations.py, fk_constraints_v1),
# but that key was added NOT VALID and skipped wherever adding it failed, so
# every table is deleted from here. Children before parents.
OWN_ROWS = (
    ("attendance", "employee_id"),
    ("attendance_lockouts", "employee_id"),
    ("checkin_challenges", "employee_id"),
    ("compoff_balance", "employee_id"),
    ("employee_documents", "employee_id"),
    ("employee_education", "employee_id"),
    ("employee_experience", "employee_id"),
    ("employee_incentives", "employee_id"),
    ("employee_onboarding_tasks", "employee_id"),
    ("offer_letters", "employee_id"),
    ("employee_onboarding", "employee_id"),
    ("leave_balances", "employee_id"),
    ("leave_requests", "employee_id"),
    ("mobile_biometric_proofs", "employee_id"),
    ("notifications", "employee_id"),
    ("overtime_records", "employee_id"),
    ("payslip_emails", "employee_id"),
    ("performance_reviews", "employee_id"),
    ("punch_evidence", "employee_id"),
    ("resignation_requests", "employee_id"),
    ("salary_config", "employee_id"),
    ("tickets", "employee_id"),
    # Sign-ins, devices and pending challenges, by the employee ID (also the
    # username of a role-holder's admin login).
    ("api_tokens", "identity"),
    ("push_tokens", "owner_id"),
    ("known_login_ips", "identifier"),
    ("login_attempts", "identifier"),
    ("session_risk", "identifier"),
    ("login_otp_challenges", "username"),
    ("mobile_bridge_tokens", "admin_username"),
    ("admin_ui_prefs", "username"),
)
# (table, column) pointing at the employee from someone else's row: cleared.
LINKS = (
    ("employees", "manager_id"),
    ("employees", "assigned_hr_username"),
    ("admin_users", "linked_employee_id"),
)
# (table, key column, file column): stored files of the rows deleted above.
FILES = (
    ("employees", "employee_id", "face_image"),
    ("employees", "employee_id", "qr_code"),
    ("employee_documents", "employee_id", "stored_name"),
    ("employee_onboarding_tasks", "employee_id", "document_path"),
)


class HasAdministratorLogin(Exception):
    """The employee ID is also the username of an Administrator login, which
    deleting the employee must not remove (hand Administrator over first)."""


def _columns(cursor, table):
    cursor.execute("SELECT column_name FROM information_schema.columns "
                   "WHERE table_schema = current_schema() AND table_name = %s", (table,))
    return {r[0] for r in cursor.fetchall()}


def has_administrator_login(cursor, emp_id):
    cursor.execute("SELECT role FROM admin_users WHERE username=%s", (emp_id,))
    row = cursor.fetchone()
    return bool(row) and row[0] == OWNER_ROLE


def delete_employee(cursor, emp_id, actor="", handover=False):
    """Delete `emp_id` and everything under that ID, in the caller's
    transaction. -> {"rows": n, "files": [paths]} with the files to pass to
    remove_files() after the commit, or None when there is no such employee.
    Raises HasAdministratorLogin when the ID is an Administrator's login,
    unless `handover` (that Administrator is handing over and leaving)."""
    cursor.execute("SELECT 1 FROM employees WHERE employee_id=%s", (emp_id,))
    if not cursor.fetchone():
        return None
    if not handover and has_administrator_login(cursor, emp_id):
        raise HasAdministratorLogin(emp_id)
    cols = {}

    def have(table, column):
        if table not in cols:
            cols[table] = _columns(cursor, table)
        return column in cols[table]

    files, rows = [], 0
    for table, key, col in FILES:
        if have(table, key) and have(table, col):
            cursor.execute(f'SELECT "{col}" FROM "{table}" WHERE "{key}"=%s', (emp_id,))  # nosec B608 -- constants
            files += [r[0] for r in cursor.fetchall() if r[0]]
    if have("announcements", "target_employee_id") and have("announcements", "attachment_stored_ref"):
        cursor.execute("SELECT attachment_stored_ref FROM announcements "
                       "WHERE visibility='private' AND target_employee_id=%s", (emp_id,))
        files += [r[0] for r in cursor.fetchall() if r[0]]
    files += _photo_files(cursor, emp_id)

    for table, col in OWN_ROWS:
        if have(table, col):
            cursor.execute(f'DELETE FROM "{table}" WHERE "{col}"=%s', (emp_id,))  # nosec B608 -- constants
            rows += cursor.rowcount
    if have("announcements", "target_employee_id") and have("announcements", "visibility"):
        cursor.execute("DELETE FROM announcements WHERE visibility='private' AND target_employee_id=%s", (emp_id,))
        rows += cursor.rowcount
    for table, col in LINKS:
        if have(table, col):
            cursor.execute(f'UPDATE "{table}" SET "{col}"=NULL WHERE "{col}"=%s', (emp_id,))  # nosec B608 -- constants
    # A role-holder's admin login (HR, custom roles) is named by the employee
    # ID: left behind, the next employee given this ID would sign in with it.
    cursor.execute("DELETE FROM admin_users WHERE username=%s", (emp_id,))
    rows += cursor.rowcount

    if have("consent_records", "granted"):
        _withdraw_consent(cursor, emp_id)
    if have("privacy_requests", "status"):
        cursor.execute(
            "UPDATE privacy_requests SET status='completed', handled_by=%s, handled_at=NOW(), result_json=%s "
            "WHERE employee_id=%s AND status='open'",
            ((actor or "")[:100], json.dumps({"employee_deleted": True}), emp_id))
    cursor.execute("DELETE FROM employees WHERE employee_id=%s", (emp_id,))
    rows += cursor.rowcount
    return {"rows": rows, "files": files}


def _withdraw_consent(cursor, emp_id):
    """consent_records can't be deleted (append-only), so record a withdrawal
    of each purpose still granted under this ID."""
    from utils import privacy
    for purpose in privacy.CONSENT_PURPOSES:
        state = privacy.consent_state(cursor, emp_id, purpose)
        if state["granted"] and state["policy_version"]:
            privacy.record_consent(cursor, emp_id, purpose, state["policy_version"], False)


def _photo_files(cursor, emp_id):
    """This company's reference photo and check-in photos for the ID. The old
    shared flat files (<upload folder>/<id>.jpg) are not touched by ID: another
    company's employee with the same ID may own them (utils/privacy.py)."""
    from utils.tenant_files import cursor_tenant, face_photo_path
    try:
        photo = face_photo_path(emp_id, cursor_tenant(cursor))
    except ValueError:      # an ID that can't be a file name (MAG/007) has no photo file of its own
        return []
    out = [photo]
    logs = os.path.join(os.path.dirname(photo), "face_logs")
    if os.path.isdir(logs):
        prefix = f"{emp_id}_"
        with os.scandir(logs) as it:
            out += [e.path for e in it if e.is_file(follow_symlinks=False) and e.name.startswith(prefix)]
    return out


def _allowed_roots():
    from utils import storage
    from utils.tenant_files import upload_root
    return [os.path.realpath(os.path.join(storage._APP_ROOT, "private_uploads")), os.path.realpath(upload_root())]


def remove_files(paths):
    """Delete the files delete_employee() listed, after the commit. The paths
    come from database columns, so only files inside private_uploads/ or the
    photo folder are removed. -> number of files removed."""
    roots, removed = _allowed_roots(), 0
    for path in dict.fromkeys(p for p in paths if p):
        try:
            real = os.path.realpath(path)
            if not any(real != root and os.path.commonpath([root, real]) == root for root in roots):
                app_log.warning("Employee delete: %r is outside the upload folders, not removed", path)
                continue
            if os.path.isfile(real):
                os.remove(real)
                removed += 1
        except (OSError, ValueError) as exc:
            app_log.warning("Employee delete: could not remove %r: %s", path, exc)
    return removed
