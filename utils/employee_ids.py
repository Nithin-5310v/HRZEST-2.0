# -*- coding: utf-8 -*-
"""Renaming employee IDs when the company code changes (owner's request,
2026-12-01).

Employee IDs are the company code plus a number (MAG001, MAG002 ...; EMP
when no code is set). Changing the code moves every employee of the company
onto the new code, keeping their number -- MAG007 becomes NEW007, and
EMP003 (made before a code was set) becomes NEW003 -- so the series carries
on: the next employee added is NEW + (highest + 1). "Every employee" means
every ID that is a code plus a number: letters, an optional - _ or /, and
digits (MAG-007 becomes NEW-007), or the old code (which may contain
digits) plus digits. An employee whose number is already taken under the
new code gets the next free one. IDs of another shape (a name typed in by
hand) and employees of a group company with its own code (Settings ->
Companies) are left alone. pending_ids() lists the employees still not on
the current code, so the Organization page can move them too.

One rename covers everything that stores an employee ID, in the caller's
transaction:
  - the employee row; the tables with a foreign key to it follow through
    ON UPDATE CASCADE (migrations/column_migrations.py,
    _run_employee_id_cascade_migration);
  - the other columns holding an employee ID (RENAMED_COLUMNS) -- managers,
    assigned HRs, a role-holder's admin login, documents, punch evidence,
    payments made, login history ...;
  - consent: consent_records is append-only, so each employee's latest
    consent per purpose is recorded again under the new ID;
  - sign-ins to the app and pending check-in or login challenges are
    removed: the app asks the employee to sign in again.
The QR badge (it signs the ID) is issued again, and after the commit the
reference face photo moves to the new ID's file.
audit_logs and security_events are append-only history and keep the old
IDs; the rename itself is audited with the old -> new list.
"""
import datetime
import os
import re
import shutil

from extensions import app_log
from utils.tenant_files import face_photo_path, legacy_face_photo_path

DEFAULT_PREFIX = "EMP"
CODE_RE = re.compile(r"[A-Z0-9]{2,10}")

# (table, column): other places an employee ID is kept. push_tokens and
# admin_ui_prefs / admin_users also hold a role-holder's admin login, whose
# username is their employee ID.
RENAMED_COLUMNS = (
    ("employees", "manager_id"),
    ("employees", "assigned_hr_username"),
    ("admin_users", "username"),
    ("admin_users", "linked_employee_id"),
    ("admin_ui_prefs", "username"),
    ("announcements", "target_employee_id"),
    ("attendance_lockouts", "employee_id"),
    ("employee_documents", "uploaded_by"),
    ("employee_onboarding_tasks", "employee_id"),
    ("known_login_ips", "identifier"),
    ("login_attempts", "identifier"),
    ("mobile_biometric_proofs", "employee_id"),
    ("offer_letters", "employee_id"),
    ("privacy_requests", "employee_id"),
    ("punch_evidence", "employee_id"),
    ("push_tokens", "owner_id"),
    ("salary_disbursement_items", "employee_id"),
)
# Sign-ins and short-lived challenges: removed rather than renamed.
REMOVED_FOR = (
    ("api_tokens", "identity"),
    ("mobile_bridge_tokens", "admin_username"),
    ("checkin_challenges", "employee_id"),
    ("login_otp_challenges", "username"),
)


class EmployeeIdClash(Exception):
    """The new IDs can't be used; str() is "Type: reason"."""


def prefix_for(code):
    return (code or "").strip().upper() or DEFAULT_PREFIX


def clean_code(code):
    """The company code as stored: upper case, or '' for none. Raises
    ValueError (as "Type: reason") when it isn't 2-10 letters or digits."""
    code = (code or "").strip().upper()
    if code and not CODE_RE.fullmatch(code):
        raise ValueError("Invalid company code: use 2 to 10 letters or numbers, e.g. MAG.")
    return code


_CODE_STYLE = re.compile(r"^([A-Za-z]+)([-_/]?)(\d+)$")


def _main_company_employees(cursor):
    """[(employee ID, date of joining)] of the main company: not of a group
    company that has its own code (Settings -> Companies)."""
    group = ""
    if _exists(cursor, "employees", "company_id") and _exists(cursor, "companies", "code"):
        group = (" AND (e.company_id IS NULL OR "
                 "e.company_id NOT IN (SELECT id FROM companies WHERE COALESCE(code,'') <> ''))")
    joined = "e.date_of_joining" if _exists(cursor, "employees", "date_of_joining") else "NULL"
    cursor.execute(f"SELECT e.employee_id, {joined} FROM employees e WHERE TRUE{group}")  # nosec B608 -- fixed SQL
    return [(emp_id, joined_on) for emp_id, joined_on in cursor.fetchall() if emp_id]


def _code_parts(emp_id, known_prefixes=()):
    """(prefix, separator, number) when emp_id is a code plus a number --
    one of known_prefixes plus digits (codes may contain digits), or
    letters, an optional - _ or /, and digits -- else None."""
    upper = emp_id.upper()
    for prefix in known_prefixes:
        if prefix and upper.startswith(prefix) and emp_id[len(prefix):].isdigit():
            return prefix, "", emp_id[len(prefix):]
    match = _CODE_STYLE.match(emp_id)
    return (match.group(1).upper(), match.group(2), match.group(3)) if match else None


def code_style_ids(cursor, code=""):
    """The main company's IDs that are a code plus a number: what a code
    change moves."""
    known = [prefix_for(code)]
    return sorted(e for e, _j in _main_company_employees(cursor) if _code_parts(e, known))


def plan_to_code(cursor, code, known_codes=()):
    """[(old ID, new ID)] moving every code-style ID of the main company
    that isn't on `code` yet onto it, keeping its number (and separator).
    Earliest joiners first: when a number is taken under the new code --
    EMP001 and MAG001 both becoming NEW001, or an existing NEW001 -- the
    later one gets the next free number in the series."""
    new_prefix = prefix_for(code)
    known = [prefix_for(c) for c in known_codes] + [new_prefix]
    moving = []
    for emp_id, joined_on in _main_company_employees(cursor):
        parts = _code_parts(emp_id, known)
        if parts and parts[0] != new_prefix:
            joined = joined_on if isinstance(joined_on, datetime.date) else datetime.date.max
            moving.append((joined, emp_id.upper(), emp_id, parts[1], parts[2]))
    if not moving:
        return []
    moving.sort()
    leaving = {m[1] for m in moving}
    cursor.execute("SELECT UPPER(employee_id) FROM employees")
    used = {r[0] for r in cursor.fetchall() if r[0]} - leaving
    cursor.execute("SELECT UPPER(username) FROM admin_users")
    used |= {r[0] for r in cursor.fetchall() if r[0]} - leaving

    def numbers_in_series():
        """The numbers already used in the series (code + digits, as new
        employees are numbered): NEW01 and NEW001 are the same number."""
        return {int(u[len(new_prefix):]) for u in used
                if u.startswith(new_prefix) and u[len(new_prefix):].isdigit()}

    mapping = []
    for _joined, _upper, emp_id, sep, number in moving:
        new_id = f"{new_prefix}{sep}{number}"
        taken = numbers_in_series()
        if new_id.upper() in used or (not sep and int(number) in taken):
            new_id = f"{new_prefix}{max(taken, default=0) + 1:0{max(3, len(number))}d}"
        used.add(new_id.upper())
        mapping.append((emp_id, new_id))
    check_clashes(cursor, mapping)
    return sorted(mapping)


def plan_code_change(cursor, old_code, new_code):
    """[(old ID, new ID)] for a company code change: everyone moves onto
    the new code (plan_to_code). Nothing when the code isn't changing."""
    if prefix_for(old_code) == prefix_for(new_code):
        return []
    return plan_to_code(cursor, new_code, known_codes=[old_code])


def pending_ids(cursor, code):
    """[(old ID, new ID)]: employees whose ID isn't on the current code yet
    -- made before the code was set or last changed."""
    return plan_to_code(cursor, code, known_codes=[code])


def plan_group_code_change(cursor, company_id, old_code, new_code):
    """Like plan_code_change, for a group company (Settings -> Companies)
    with its own code: its employees whose ID is the old code plus digits."""
    old_prefix, new_prefix = (old_code or "").strip().upper(), (new_code or "").strip().upper()
    if not old_prefix or not new_prefix or old_prefix == new_prefix:
        return []
    cursor.execute("SELECT employee_id FROM employees WHERE company_id=%s", (company_id,))
    mapping = [(emp_id, new_prefix + emp_id[len(old_prefix):]) for (emp_id,) in cursor.fetchall()
               if emp_id and emp_id.upper().startswith(old_prefix) and emp_id[len(old_prefix):].isdigit()]
    check_clashes(cursor, mapping)
    return sorted(mapping)


def check_clashes(cursor, mapping):
    if not mapping:
        return
    olds = {o.upper() for o, _n in mapping}
    news = [n for _o, n in mapping]
    if len({n.upper() for n in news}) != len(news):
        raise EmployeeIdClash("Employee ID clash: two employees would get the same new ID.")
    cursor.execute("SELECT employee_id FROM employees WHERE UPPER(employee_id) = ANY(%s)", ([n.upper() for n in news],))
    taken = sorted(r[0] for r in cursor.fetchall() if r[0].upper() not in olds)
    cursor.execute("SELECT username FROM admin_users WHERE UPPER(username) = ANY(%s)", ([n.upper() for n in news],))
    taken += sorted(r[0] for r in cursor.fetchall() if r[0].upper() not in olds)
    if taken:
        shown = ", ".join(taken[:5]) + (" ..." if len(taken) > 5 else "")
        raise EmployeeIdClash(f"Employee ID clash: {shown} already exist{'s' if len(taken) == 1 else ''}, so the "
                              "employees can't be renumbered to that code. Choose a different code, or change "
                              "those IDs first.")


def _exists(cursor, table, column):
    cursor.execute("SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() "
                   "AND table_name=%s AND column_name=%s", (table, column))
    return cursor.fetchone() is not None


def rename_employees(cursor, mapping):
    """Rename every employee in `mapping` [(old, new)] everywhere, in the
    caller's transaction (see the module docstring). Files are moved later,
    after the commit: move_files(mapping)."""
    if not mapping:
        return
    from qr_generator import generate_qr
    olds, news = [o for o, _n in mapping], [n for _o, n in mapping]
    pairs = "(SELECT * FROM UNNEST(%s::text[], %s::text[]) AS m(old_id, new_id)) AS m"

    # Latest consent per purpose, read before anything moves.
    consents = []
    if _exists(cursor, "consent_records", "employee_id"):
        cursor.execute(
            "SELECT DISTINCT ON (c.employee_id, c.purpose) m.new_id, c.purpose, c.policy_version, c.granted, c.ip, "
            f"c.created_at FROM consent_records c JOIN {pairs} ON c.employee_id = m.old_id "  # nosec B608 -- fixed SQL
            "ORDER BY c.employee_id, c.purpose, c.id DESC", (olds, news))
        consents = cursor.fetchall()

    # The employee rows themselves; foreign keys cascade to their tables.
    cursor.execute(f"UPDATE employees AS t SET employee_id = m.new_id FROM {pairs} "  # nosec B608 -- fixed SQL
                   "WHERE t.employee_id = m.old_id", (olds, news))
    for table, column in RENAMED_COLUMNS:
        if _exists(cursor, table, column):
            cursor.execute(f"UPDATE {table} AS t SET {column} = m.new_id FROM {pairs} "  # nosec B608 -- fixed names
                           f"WHERE t.{column} = m.old_id", (olds, news))
    for table, column in REMOVED_FOR:
        if _exists(cursor, table, column):
            cursor.execute(f"DELETE FROM {table} WHERE {column} = ANY(%s)", (olds,))  # nosec B608 -- fixed names
    for new_id, purpose, version, granted, ip, created_at in consents:
        cursor.execute("INSERT INTO consent_records (employee_id, purpose, policy_version, granted, ip, created_at) "
                       "VALUES (%s,%s,%s,%s,%s,%s)", (new_id, purpose, version, granted, ip, created_at))
    # A fresh QR badge (it signs the ID), and the photo's new home.
    for old_id, new_id in mapping:
        # The photo moves to the new ID's file after the commit (move_files),
        # so point the row there only when there's a file to move.
        has_file = os.path.exists(face_photo_path(old_id)) or os.path.exists(legacy_face_photo_path(old_id))
        photo = face_photo_path(new_id) if has_file else None
        cursor.execute("UPDATE employees SET qr_code=%s, face_image=COALESCE(%s, face_image) WHERE employee_id=%s",
                       (generate_qr(new_id), photo, new_id))


def move_files(mapping):
    """After the commit: each reference face photo to its new ID's file.
    A photo in the old shared folder is copied, never moved -- another
    company's employee with the same ID may still use it."""
    for old_id, new_id in mapping:
        own, shared, target = face_photo_path(old_id), legacy_face_photo_path(old_id), face_photo_path(new_id)
        try:
            if os.path.exists(own):
                os.replace(own, target)
            elif os.path.exists(shared):
                shutil.copy2(shared, target)
        except OSError:
            app_log.warning("employee ID rename: couldn't move the face photo for %s", new_id, exc_info=True)


def notify_employees(cursor, mapping, company_name=""):
    """Email each renamed employee their new ID (best effort)."""
    if not mapping:
        return 0
    import html as _html
    from utils.email_utils import get_email_config, send_email_async
    from utils.helpers import decrypt_pii
    cfg = get_email_config()
    if not cfg:
        return 0
    new_for = {n: o for o, n in mapping}
    cursor.execute("SELECT employee_id, name, email FROM employees WHERE employee_id = ANY(%s)", (list(new_for),))
    sent = 0
    for new_id, name, email in cursor.fetchall():
        email = (decrypt_pii(email) or "").strip()
        if "@" not in email:
            continue
        body = (
            '<div style="font-family:Segoe UI,sans-serif;max-width:520px;margin:auto;padding:24px;'
            'border:1px solid #dbeafe;border-radius:14px;">'
            f'<p style="font-size:15px;color:#1e293b;">Hi {_html.escape(name or "")},</p>'
            f'<p style="font-size:15px;color:#1e293b;">{_html.escape(company_name or "Your company")} has changed its '
            f'company code, so your employee ID is now <b>{_html.escape(new_id)}</b> '
            f'(it was {_html.escape(new_for[new_id])}).</p>'
            '<p style="font-size:14px;color:#475569;">Sign in with your email as before, or with the new ID. '
            'Your attendance, leave and payslips are unchanged. Sign in to the mobile app again, and use the new QR '
            'badge from your profile -- the old one no longer works.</p></div>')
        try:
            send_email_async(email, f"Your new employee ID: {new_id}", body, cfg)
            sent += 1
        except Exception:
            app_log.warning("employee ID rename: couldn't queue the email for %s", new_id, exc_info=True)
    return sent


def current_code(cursor):
    cursor.execute("SELECT COALESCE(company_code,'') FROM company_settings LIMIT 1")
    row = cursor.fetchone()
    return ((row[0] if row else "") or "").strip().upper()


def after_rename(cursor, mapping, old_code, new_code):
    """After the commit: move the photos, audit the rename with every old ->
    new ID, and email the employees. -> how many were emailed."""
    if not mapping:
        return 0
    from utils.helpers import get_company_settings
    from utils.helpers.db import _audit
    move_files(mapping)
    _audit("renumber_employees", "employees", f"{prefix_for(old_code)} -> {prefix_for(new_code)}",
           ("Company code changed: " + "; ".join(f"{o} -> {n}" for o, n in mapping))[:4000])
    try:
        return notify_employees(cursor, mapping, (get_company_settings() or {}).get("company_name", ""))
    except Exception:
        app_log.warning("employee ID rename: emailing the employees failed", exc_info=True)
        return 0


def renamed_message(mapping, emailed):
    """The admin's confirmation, listing the first few renames."""
    if not mapping:
        return ""
    told = f" {emailed} employee(s) were emailed their new ID." if emailed else ""
    return (f" {len(mapping)} employee ID(s) renumbered: {summary(mapping)}.{told} Employees sign in to the "
            "mobile app again, and old QR badges no longer work: print the new ones.")


def summary(mapping, limit=3):
    """'MAG001 -> NEW001, MAG002 -> NEW002 and 21 more'."""
    shown = ", ".join(f"{o} → {n}" for o, n in mapping[:limit])
    more = len(mapping) - limit
    return shown + (f" and {more} more" if more > 0 else "")
