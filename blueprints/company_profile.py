# -*- coding: utf-8 -*-
"""Company Admin "Organization" page (sidebar label; routes stay at /profile) -- tabs for
Organization Details, Policies, Payment History and Support Tickets. Anything
Settings already manages (work schedule, office location, billing, admin
email) lives there only, not duplicated here.

Every route is @role_required("admin") (same gate as /settings) and every
query resolves the tenant server-side from g.tenant_db -- never from a
client-supplied id -- via _resolve_own_tenant_id() below, mirroring the
existing reverse-direction pattern in blueprints/platform_admin.py's
_tenant_schema_for_id() and blueprints/org.py's _load_own_tenant_application().
"""
import datetime
import hashlib
import os
import re
import time
from urllib.parse import urlsplit

from flask import (
    Blueprint, request, session, redirect, render_template, flash, g, Response, current_app, jsonify,
)
from PIL import Image, UnidentifiedImageError

import secrets

import psycopg2

from database import get_db_connection, get_master_db, transaction
from qr_generator import generate_qr
from utils.auth import generate_password_hash
from utils.helpers.crypto import encrypt_contact
from utils.helpers.db import _audit, _db
from utils.leave_utils import assign_leave_balances_for_employee
from utils.own_profile import OWNER_ROLE, linked_employee_id
from utils import account_email, employee_ids
from extensions import app_log
from utils.storage import save_upload
from utils.tenant_files import face_photo_path
from utils.auth import role_required, api_required, api_require_access, api_role_required, admin_required, require_access
from utils.helpers import (
    tpath, get_company_settings, company_today,
    TRIAL_EMPLOYEE_CAP, _tenant_is_trialing, invalidate_settings_cache,
    _validate_image_file, save_uploaded_logo,
)
from utils.payment_history import get_payment_history, get_payment_row, get_plan_details
from utils.tax_invoice import build_tax_invoice_pdf, invoice_filename, issue_invoice, tenant_invoices
from utils.ticket_constants import TICKET_STATUSES, TICKET_PRIORITIES
from utils import support_tickets
from utils.csv_export import csv_response
from utils.data_cache import data_cache
from blueprints.org import _MOBILE_RE, _clean_mobile, _load_own_tenant_application
from migrations.column_migrations import _POLICY_SEED_CONTENT

company_profile_bp = Blueprint("company_profile", __name__)

_PAYMENTS_PAGE_SIZE = 20


def _resolve_own_tenant_id():
    """The logged-in admin's own tenant_id, resolved server-side from
    g.tenant_db -- never trust a client-supplied tenant/company id. Returns
    None if not found (shouldn't happen for a real logged-in admin, but
    every caller must handle it rather than assume)."""
    conn = get_master_db()
    cur = conn.cursor(buffered=True)
    cur.execute("SELECT id FROM tenants WHERE db_name=%s", (g.tenant_db,))
    row = cur.fetchone()
    cur.close()
    conn.close()
    return row[0] if row else None


# ── Admin profile photo (top-banner avatar) ─────────────────────────────────
# Choices for the Organization profile form; the form and the save both use them.
INDUSTRIES = (
    "Information Technology", "Manufacturing", "Healthcare", "Education", "Finance & Banking", "Retail & E-commerce",
    "Construction & Real Estate", "Hospitality", "Logistics & Transport", "Media & Marketing",
    "Professional Services", "Government & Non-profit", "Other",
)
COMPANY_SIZES = ("1-10", "11-50", "51-200", "201-500", "501-1000", "1000+")
_POSTAL_RE = re.compile(r"[A-Za-z0-9 -]{3,12}")


def admin_photo_path(username=None):
    """Where the logged-in admin's own profile photo lives: one JPEG per
    company + admin username, under UPLOAD_FOLDER/admin_photos. The name is
    a hash, so an email username never ends up in a file path. Also read by
    app.py's inject_admin_avatar() for the banner avatar."""
    username = username or session.get("admin_username") or ""
    key = hashlib.sha256(f"{g.tenant_db}:{username}".encode()).hexdigest()[:40]
    return os.path.join(current_app.config["UPLOAD_FOLDER"], "admin_photos", key + ".jpg")


@company_profile_bp.route("/profile/photo", methods=["GET"])
@role_required("admin")
def profile_photo():
    path = admin_photo_path()
    if not os.path.exists(path):
        return "", 404
    from utils.storage import send_image
    return send_image(path, max_age=0)


@company_profile_bp.route("/welcome", methods=["GET"])
@role_required("admin")
def company_welcome():
    """The loader a new company's admin sees right after registering, on the
    way to the Organization page."""
    return render_template("company_welcome.html", next_url=tpath("/profile"))


@company_profile_bp.route("/profile/logo", methods=["POST"])
@role_required("admin")
def profile_logo_upload():
    """The Change logo button in the Organization page's header."""
    logo_file = request.files.get("logo")
    if not logo_file or not logo_file.filename:
        flash("Please choose a logo file.", "error")
        return redirect(tpath("/profile"))
    err = save_org_logo(logo_file)
    if err:
        flash(err, "error")
        return redirect(tpath("/profile"))
    flash("Company logo updated.", "success")
    return redirect(tpath("/profile"))


@company_profile_bp.route("/profile/logo/remove", methods=["POST"])
@role_required("admin")
def profile_logo_remove():
    db = get_db_connection()
    cursor = db.cursor()
    cursor.execute("UPDATE company_settings SET logo_url=NULL")
    db.commit()
    cursor.close()
    db.close()
    invalidate_settings_cache()
    flash("Company logo removed.", "success")
    return redirect(tpath("/profile"))


@company_profile_bp.route("/profile/photo/remove", methods=["POST"])
@role_required("admin")
def profile_photo_remove():
    try:
        os.remove(admin_photo_path())
    except FileNotFoundError:
        pass
    flash("Profile photo removed.", "success")
    return redirect(tpath("/profile"))


# ── Organization details (web Overview + Contact panels, and the app) ───────
# What an admin can change about their company. Legal identifiers (GSTIN,
# PAN, CIN) stay out: they go through document verification instead.
ORG_FIELDS = ("company_name", "company_tagline", "contact_phone", "contact_email", "website", "address")
_ORG_MAX = {"company_name": 200, "company_tagline": 300, "contact_phone": 30,
            "contact_email": 255, "website": 255, "address": 500}
_ORG_LABELS = {"company_name": "Company name", "company_tagline": "Tagline", "contact_phone": "Phone",
               "contact_email": "Email", "website": "Website", "address": "Address"}
_PHONE_RE = re.compile(r"^\+?[0-9][0-9 ()-]{5,29}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_HOST_RE = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$")


def _clean_website(value):
    """'acme.com' -> 'https://acme.com'. Only http(s) links with a real
    host name -- the value is rendered as a link, so no javascript: etc.
    Returns (url, error)."""
    url = value if "://" in value else "https://" + value
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        host = ""
    if url.split("://", 1)[0].lower() not in ("http", "https") or not _HOST_RE.match(host):
        return None, "Enter a valid website, e.g. www.yourcompany.com."
    return url, None


def clean_org_fields(data):
    """Validate whichever ORG_FIELDS appear in `data` (a form or JSON dict).
    Fields left out are not touched; a blank value clears the field (except
    the company name, which is required). Returns (updates, error)."""
    updates = {}
    for field in ORG_FIELDS:
        if field not in data:
            continue
        value = str(data.get(field) or "").strip()
        if len(value) > _ORG_MAX[field]:
            return None, f"{_ORG_LABELS[field]} must be at most {_ORG_MAX[field]} characters."
        if field == "company_name" and len(value) < 2:
            return None, "Company name is required."
        if value and field == "contact_phone" and not _PHONE_RE.match(value):
            return None, "Enter a valid phone number, e.g. +91 98765 43210."
        if value and field == "contact_email" and not _EMAIL_RE.match(value):
            return None, "Enter a valid email address."
        if value and field == "website":
            value, error = _clean_website(value)
            if error:
                return None, error
        updates[field] = value or None
    return updates, None


def save_org_fields(updates):
    if not updates:
        return
    db = get_db_connection()
    cursor = db.cursor()
    # Column names come from ORG_FIELDS only, never from the request.
    cursor.execute(
        "UPDATE company_settings SET " + ", ".join(f"{col}=%s" for col in updates),
        tuple(updates.values()),
    )
    db.commit()
    cursor.close()
    db.close()
    invalidate_settings_cache()


def _resolve_own_tenant_slug():
    conn = get_master_db()
    cur = conn.cursor(buffered=True)
    cur.execute("SELECT subdomain FROM tenants WHERE db_name=%s", (g.tenant_db,))
    row = cur.fetchone()
    cur.close()
    conn.close()
    return row[0] if row else None


def save_org_logo(logo_file):
    """Store a new company logo; returns an error message or None. Each
    upload gets a fresh file name so browsers don't keep showing the old
    logo from cache (logo_url is also read as a file path, so it can't
    carry a ?v= query)."""
    slug = _resolve_own_tenant_slug() or g.tenant_db
    logo_path, error = save_uploaded_logo(logo_file, f"{slug}-{int(time.time())}")
    if error:
        return f"Company logo: {error}"
    db = get_db_connection()
    cursor = db.cursor()
    cursor.execute("UPDATE company_settings SET logo_url=%s", (f"/static/{logo_path}",))
    db.commit()
    cursor.close()
    db.close()
    invalidate_settings_cache()
    return None


def org_details():
    """The company's editable details, as the app's Organization screen shows them."""
    co = get_company_settings()
    details = {field: co.get(field) or "" for field in ORG_FIELDS}
    details["company_code"] = co.get("company_code") or ""
    details["logo_url"] = co.get("logo_url") or ""
    return details


@company_profile_bp.route("/profile/convert_employee_ids", methods=["POST"])
@role_required("admin")
def profile_convert_employee_ids():
    """Move the employees still on an earlier code onto the current one,
    keeping their numbers (utils/employee_ids.py). The Organization page
    offers it when some IDs don't carry the code yet -- made before the code
    was set, or before a code change renumbered them."""
    db = get_db_connection()
    cursor = db.cursor()
    try:
        with transaction(db):
            code = employee_ids.current_code(cursor)
            renames = employee_ids.pending_ids(cursor, code)
            employee_ids.rename_employees(cursor, renames)
        emailed = employee_ids.after_rename(cursor, renames, "", code)
    except employee_ids.EmployeeIdClash as exc:
        flash(f"Employee IDs not changed. {exc}", "error")
        return redirect(tpath("/profile"))
    except Exception:
        app_log.error("Converting employee IDs failed", exc_info=True)
        flash("Employee IDs not changed. Save failed: nothing was changed. Please try again.", "error")
        return redirect(tpath("/profile"))
    finally:
        cursor.close()
        db.close()
    if renames:
        flash(f"Employee IDs moved to {employee_ids.prefix_for(code)}." + employee_ids.renamed_message(renames, emailed),
              "success")
    else:
        flash(f"Every employee ID already uses {employee_ids.prefix_for(code)}.", "success")
    return redirect(tpath("/profile"))


@company_profile_bp.route("/profile/details", methods=["POST"])
@role_required("admin")
def profile_details_save():
    """The Organization page's one form: company details, office address and
    the admin's own details. The address's city, state, PIN and country, the
    organization code, website, logo and photo are optional; everything else
    is mandatory. All of it stays editable: a
    file field left empty keeps what's already saved. The code prefixes
    employee IDs: changing it renumbers the employees whose ID is the old code
    plus a number, keeping the number (utils/employee_ids.py). Everything is
    checked before anything is written, so a bad file can't leave the form
    half saved."""
    code = (request.form.get("company_code") or "").strip().upper()
    name = " ".join((request.form.get("display_name") or "").split())[:100]
    text = {key: " ".join((request.form.get(key) or "").split())[:limit] for key, limit in (
        ("job_title", 100), ("address", 500), ("city", 100), ("state", 100), ("postal_code", 12), ("country", 100),
        ("email", 150),
    )}
    mobile = _clean_mobile(request.form.get("mobile"))
    industry = request.form.get("industry")
    company_size = request.form.get("company_size")
    logo_file = request.files.get("logo")
    photo_file = request.files.get("photo")
    was_pending = get_company_settings().get("org_profile_pending")
    has_logo = logo_file and logo_file.filename
    has_photo = photo_file and photo_file.filename
    if code and not re.fullmatch(r"[A-Z0-9]{2,10}", code):
        flash("Organization code must be 2 to 10 letters or numbers.", "error")
        return redirect(tpath("/profile"))
    if not name:
        flash("Please enter your name.", "error")
        return redirect(tpath("/profile"))
    org_updates, error = clean_org_fields({key: request.form[key] for key in ("company_name", "company_tagline", "website")
                                           if key in request.form})
    if error:
        pass
    elif industry not in INDUSTRIES:
        error = "Please select your industry."
    elif company_size not in COMPANY_SIZES:
        error = "Please select your company size."
    elif not text["address"]:
        error = "Please enter your office address."
    elif text["postal_code"] and not _POSTAL_RE.fullmatch(text["postal_code"]):
        error = "Please enter a valid PIN or postal code."
    elif not text["job_title"]:
        error = "Please enter your job title."
    elif not _EMAIL_RE.match(text["email"]):
        error = "Please enter a valid work email."
    elif not _MOBILE_RE.match(mobile):
        error = "Please enter a valid mobile number."
    if error:
        flash(error, "error")
        return redirect(tpath("/profile"))
    # A new code renumbers the employees: refuse before anything is saved if
    # their new IDs would clash with existing ones.
    with _db() as (cursor, _conn):
        try:
            employee_ids.plan_code_change(cursor, employee_ids.current_code(cursor), code)
        except employee_ids.EmployeeIdClash as exc:
            flash(f"Organization profile not saved. {exc}", "error")
            return redirect(tpath("/profile"))
        old_email = account_email.current(cursor, session.get("admin_username"))
    # Your work email is where sign-in codes and password resets go: changing it
    # needs your password, and the old address is told (utils/account_email.py).
    email_changed = account_email.is_change(old_email, text["email"])
    if email_changed and not account_email.confirm_password(session.get("admin_username"),
                                                            request.form.get("current_password", "")):
        flash("Organization profile not saved. To change your work email, also enter your current password or "
              "a code from your authenticator app (it is where sign-in codes and password resets go).", "error")
        return redirect(tpath("/profile"))
    photo_path = admin_photo_path()

    img = None
    if has_photo:
        ok, err = _validate_image_file(photo_file, person_photo=True)
        if not ok:
            flash(f"Profile photo not saved. {err}", "error")
            return redirect(tpath("/profile"))
        try:
            img = Image.open(photo_file.stream)
            img.thumbnail((400, 400))
            img = img.convert("RGB")
        except (UnidentifiedImageError, OSError):
            flash("Profile photo not saved. Unreadable photo: the file is damaged or isn't a complete image. "
                  "Please choose a different photo.", "error")
            return redirect(tpath("/profile"))

    if has_logo:
        err = save_org_logo(logo_file)
        if err:
            flash(err, "error")
            return redirect(tpath("/profile"))

    if img:
        os.makedirs(os.path.dirname(photo_path), exist_ok=True)
        from utils.storage import save_image
        save_image(img, photo_path, "JPEG", quality=88)
    db = get_db_connection()
    cursor = db.cursor()
    renames, emailed, old_code = [], 0, ""
    try:
        with transaction(db):
            old_code = employee_ids.current_code(cursor)
            renames = employee_ids.plan_code_change(cursor, old_code, code)
            cursor.execute("UPDATE admin_users SET display_name=%s, job_title=%s, email=%s, mobile=%s "
                           "WHERE username=%s",
                           (name, text["job_title"], text["email"], mobile, session.get("admin_username")))
            # Every mandatory field is in place by here, so this unlocks the
            # dashboard for a new company (app.py's _enforce_org_profile).
            cursor.execute(
                "UPDATE company_settings SET company_code=%s, industry=%s, company_size=%s, address=%s, city=%s, "
                "state=%s, postal_code=%s, country=%s, org_profile_pending=0",
                (code or None, industry, company_size, text["address"], text["city"] or None,
                 text["state"] or None, text["postal_code"] or None, text["country"] or None),
            )
            employee_ids.rename_employees(cursor, renames)
        emailed = employee_ids.after_rename(cursor, renames, old_code, code)
    except employee_ids.EmployeeIdClash as exc:
        flash(f"Organization profile not saved. {exc}", "error")
        return redirect(tpath("/profile"))
    except Exception:
        app_log.error("Organization profile save failed", exc_info=True)
        flash("Organization profile not saved. Save failed: nothing was changed. Please try again.", "error")
        return redirect(tpath("/profile"))
    finally:
        cursor.close()
        db.close()
    if email_changed:
        account_email.after_change(session.get("admin_username"), old_email, text["email"])
    save_org_fields(org_updates)
    invalidate_settings_cache()
    flash("Organization profile saved." + employee_ids.renamed_message(renames, emailed), "success")
    return redirect(tpath("/admin" if was_pending else "/profile"))


# ── Company Info tab ─────────────────────────────────────────────────────────
@company_profile_bp.route("/profile", methods=["GET"])
@admin_required
@require_access("organization")
def profile_company_info():
    co = get_company_settings()
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(
        "SELECT COUNT(DISTINCT department) FROM employees "
        "WHERE department IS NOT NULL AND department <> ''"
    )
    department_count = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM company_policies WHERE is_published=1")
    published_policy_count = cursor.fetchone()[0]
    # The code as saved -- get_company_settings() shows "COMP" when none is
    # set, and the form must not save that back: a new code renumbers the
    # employees (utils/employee_ids.py), so the form says how many.
    company_code = employee_ids.current_code(cursor)
    code_id_count = len(employee_ids.code_style_ids(cursor, company_code))
    # Employees still on an earlier code (made before the code was set or
    # last changed): the page offers to move them onto the current one.
    pending_ids = employee_ids.pending_ids(cursor, company_code)
    cursor.execute("SELECT job_title, email, mobile FROM admin_users WHERE username=%s",
                   (session.get("admin_username"),))
    job_title, admin_email, admin_mobile = cursor.fetchone() or (None, None, None)
    own_profile = None
    departments = []
    if session.get("admin_role") == OWNER_ROLE:
        own_id = linked_employee_id(cursor, session.get("admin_username"))
        if own_id:
            cursor.execute("SELECT employee_id, department, role, date_of_joining, face_image "
                           "FROM employees WHERE employee_id=%s", (own_id,))
            row = cursor.fetchone()
            if row:
                own_profile = {"employee_id": row[0], "department": row[1] or "", "designation": row[2] or "",
                               "date_of_joining": row[3], "has_photo": bool(row[4])}
        else:
            cursor.execute("SELECT DISTINCT department FROM employees "
                           "WHERE department IS NOT NULL AND department <> '' ORDER BY department")
            departments = [r[0] for r in cursor.fetchall()]
    cursor.close()
    db.close()

    application = _load_own_tenant_application()
    seat_cap = TRIAL_EMPLOYEE_CAP if _tenant_is_trialing() else co.get("paid_employee_slots")

    return render_template(
        "profile.html", active_nav="profile",
        # Overview / Legal / Contact share this route; the side menu picks one.
        active_tab=request.args.get("section") if request.args.get("section") in ("legal", "contact") else "company",
        co=co, application=application, seat_cap=seat_cap,
        department_count=department_count, published_policy_count=published_policy_count,
        industries=INDUSTRIES, company_sizes=COMPANY_SIZES,
        # Signup already asked for the email and mobile, so a new admin
        # starts with them filled in.
        admin_job_title=job_title or "", admin_email=admin_email or "",
        admin_mobile=admin_mobile or co.get("contact_phone") or "",
        is_owner_admin=session.get("admin_role") == OWNER_ROLE, own_profile=own_profile,
        company_code=company_code, code_prefix=employee_ids.prefix_for(company_code), code_id_count=code_id_count,
        pending_ids=pending_ids,
        own_departments=departments, today_iso=company_today().isoformat(),
    )


def _next_own_employee_id(cursor):
    """The next ID in the company's series (Organization code, else EMP) --
    the same one Add Employee would suggest."""
    from blueprints.employees.registration import _max_emp_seq
    cursor.execute("SELECT COALESCE(company_code, '') FROM company_settings LIMIT 1")
    row = cursor.fetchone()
    prefix = ((row[0] if row else "") or "").strip().upper() or "EMP"
    return f"{prefix}{_max_emp_seq(cursor, prefix) + 1:03d}"


@company_profile_bp.route("/profile/my_employee", methods=["POST"])
@role_required("admin")
def my_employee_profile_create():
    """Organization -> Your details -> "Create my employee profile": an
    ordinary employees row for the owner admin, linked to their admin login
    (utils/own_profile.py), so My Workspace and the app's Me tab let them
    mark their own attendance with the same login and 2-step check. It is
    not a paid seat and doesn't count toward the trial's employee limit
    (BILLABLE_EMPLOYEES_SQL), so there's no seat check here. Its employee
    password is random and never shown: the admin login is the only way in."""
    # Posted from My Workspace's setup card (templates/my_workspace_setup.html)
    # or the Organization page's own card: answer back on the same page.
    from_workspace = request.form.get("next") == "workspace"
    back = tpath("/my_workspace") if from_workspace else tpath("/profile") + "#my-employee-profile"
    username = session.get("admin_username")
    if session.get("admin_role") != OWNER_ROLE:
        flash("Only the company's admin can create a profile here. HR and managers already have My Workspace.",
              "error")
        return redirect(back)

    department = " ".join((request.form.get("department") or "").split())[:100] or None
    designation = " ".join((request.form.get("designation") or "").split())[:100] or None
    work_mode = request.form.get("work_mode") if request.form.get("work_mode") in ("office", "wfh") else "office"
    doj_raw = (request.form.get("date_of_joining") or "").strip()
    try:
        date_of_joining = datetime.date.fromisoformat(doj_raw).isoformat() if doj_raw else None
    except ValueError:
        flash("Please enter a valid date of joining.", "error")
        return redirect(back)
    photo = request.files.get("face")
    if photo and photo.filename:
        ok, err = _validate_image_file(photo, person_photo=True)
        if not ok:
            flash(err, "error")
            return redirect(back)
    else:
        photo = None

    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        if linked_employee_id(cursor, username):
            flash("Your employee profile already exists.", "info")
            return redirect(back)
        cursor.execute("SELECT display_name, email, mobile, job_title FROM admin_users WHERE username=%s",
                       (username,))
        row = cursor.fetchone()
        if not row:
            flash("Your admin account wasn't found. Please sign in again.", "error")
            return redirect(back)
        name, email, mobile, job_title = row
        if not (name or "").strip():
            flash("Add your full name under Your details first; your employee profile uses it.", "error")
            return redirect(back)

        emp_id = None
        photo_path = None
        for _attempt in range(5):
            candidate = _next_own_employee_id(cursor)
            if photo is not None and photo_path is None:
                photo_path = face_photo_path(candidate)
                save_upload(photo, photo_path)
            elif photo_path is not None and photo_path != face_photo_path(candidate):
                new_path = face_photo_path(candidate)
                try:
                    os.replace(photo_path, new_path)
                    photo_path = new_path
                except OSError:
                    pass
            enc_email, email_bidx = encrypt_contact("email", email or None)
            enc_phone, phone_bidx = encrypt_contact("phone", mobile or None)
            try:
                with transaction(db):
                    cursor.execute(
                        "INSERT INTO employees (name, employee_id, email, email_bidx, phone, phone_bidx, role, "
                        "department, date_of_joining, work_mode, face_image, qr_code, password, force_pin_change) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,0)",
                        (name.strip(), candidate, enc_email, email_bidx, enc_phone, phone_bidx,
                         designation or job_title, department, date_of_joining, work_mode, photo_path,
                         generate_qr(candidate), generate_password_hash(secrets.token_urlsafe(32))))
                    cursor.execute("UPDATE admin_users SET linked_employee_id=%s WHERE username=%s",
                                   (candidate, username))
                emp_id = candidate
                break
            except psycopg2.IntegrityError:
                db.rollback()   # someone took that ID meanwhile: try the next one
        if not emp_id:
            if photo_path and os.path.exists(photo_path):
                os.remove(photo_path)
            flash("Your profile couldn't be created. Please try again.", "error")
            return redirect(back)
        assign_leave_balances_for_employee(cursor, emp_id)
        db.commit()
    finally:
        cursor.close()
        db.close()

    _audit("create_own_employee_profile", "employees", emp_id,
           f"Admin {username} created their own employee profile {emp_id}")
    if from_workspace:
        flash(f"Your workspace is ready (Employee ID {emp_id}). You can mark your attendance now.", "success")
    else:
        flash(f"Your employee profile is ready (Employee ID {emp_id}). Use 'Open my employee "
              "dashboard' below to mark your attendance.", "success")
    return redirect(back)


@company_profile_bp.route("/profile/company_info", methods=["POST"])
@role_required("admin")
def profile_update_company_info():
    """The Contact panel: phone, email, website, address."""
    contact_keys = ("contact_phone", "contact_email", "website", "address")
    updates, error = clean_org_fields({k: request.form[k] for k in contact_keys if k in request.form})
    if error:
        flash(error, "error")
        return redirect(tpath("/profile?section=contact"))
    save_org_fields(updates)
    flash("Company contact details updated.", "success")
    return redirect(tpath("/profile?section=contact"))


@company_profile_bp.route("/profile/organization", methods=["POST"])
@role_required("admin")
def profile_update_organization():
    """The Overview's Organization details panel: name, tagline, logo."""
    updates, error = clean_org_fields(
        {k: request.form[k] for k in ("company_name", "company_tagline") if k in request.form})
    logo = request.files.get("logo")
    if not error and logo and logo.filename:
        error = save_org_logo(logo)
    if error:
        flash(error, "error")
        return redirect(tpath("/profile"))
    save_org_fields(updates)
    flash("Organization details updated.", "success")
    return redirect(tpath("/profile"))


@company_profile_bp.route("/api/admin/organization", methods=["GET"])
@api_required
@api_require_access("organization")   # viewing, as the website's /profile page
@data_cache("company_profile")
def api_admin_organization():
    application = _load_own_tenant_application()
    return jsonify({
        "ok": True, "organization": org_details(),
        "gst_number": (application or {}).get("gst_number") or "",
        "verification": (application or {}).get("doc_review_status") or "",
    })


@company_profile_bp.route("/api/admin/organization", methods=["POST"])
@api_required
@api_role_required("admin")
def api_admin_update_organization():
    """JSON (details only) or multipart (details plus an optional `logo` file)."""
    data = (request.get_json(silent=True) if request.is_json else request.form) or {}
    updates, error = clean_org_fields(data)
    logo = request.files.get("logo")
    if not error and logo and logo.filename:
        error = save_org_logo(logo)
    if error:
        return jsonify({"ok": False, "msg": error}), 400
    save_org_fields(updates)
    return jsonify({"ok": True, "msg": "Organization details saved.", "organization": org_details()})


# ── Policies tab ─────────────────────────────────────────────────────────────
# Add/edit/publish/delete post to blueprints/policies.py's routes, which
# redirect admin sessions back here.
POLICY_CATEGORIES = [
    ("terms", "Terms & Conditions"),
    ("rules", "Rules & Regulations"),
    ("limitations", "Limitations"),
    ("instructions", "Instructions"),
    ("posh", "POSH Policy"),
    ("resignation", "Resignation Policy"),
]


@company_profile_bp.route("/profile/policies", methods=["GET"])
@role_required("admin")
def profile_policies():
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(
        "SELECT id, category, title, body, is_published, updated_at FROM company_policies "
        "ORDER BY sort_order, id"
    )
    policies = [dict(zip(["id", "category", "title", "body", "is_published", "updated_at"], r))
                for r in cursor.fetchall()]
    cursor.close()
    db.close()
    return render_template(
        "profile.html", active_nav="profile", active_tab="policies",
        policies=policies, policy_categories=POLICY_CATEGORIES,
        # Ready-made starting points for the Add Policy form -- new companies
        # no longer get these seeded, so they're offered here instead.
        policy_templates=[{"category": c, "title": t, "body": b} for c, t, b in _POLICY_SEED_CONTENT],
    )


# ── Subscription & Billing ───────────────────────────────────────────────────
# Lives in Settings -> Billing; this old tab URL just forwards there so
# existing links and bookmarks keep working.
@company_profile_bp.route("/profile/billing", methods=["GET"])
@role_required("admin")
def profile_billing():
    return redirect(tpath("/settings?tab=billing"))


# ── Payment History tab ──────────────────────────────────────────────────────
def _parse_date(value):
    if not value:
        return None
    try:
        return datetime.datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


def _payments_filters():
    status = request.args.get("status") or None
    if status not in (None, "success", "pending", "failed"):
        status = None
    return {
        "status": status,
        "date_from": _parse_date(request.args.get("from")),
        "date_to": _parse_date(request.args.get("to")),
    }


@company_profile_bp.route("/profile/payments", methods=["GET"])
@role_required("admin")
def profile_payments():
    tenant_id = _resolve_own_tenant_id()
    filters = _payments_filters()
    page = max(1, request.args.get("page", 1, type=int))
    offset = (page - 1) * _PAYMENTS_PAGE_SIZE
    result = get_payment_history(
        tenant_id=tenant_id, tenant_schema=g.tenant_db,
        limit=_PAYMENTS_PAGE_SIZE, offset=offset, **filters,
    )
    total_pages = max(1, (result["total"] + _PAYMENTS_PAGE_SIZE - 1) // _PAYMENTS_PAGE_SIZE)
    return render_template(
        "profile.html", active_nav="profile", active_tab="payments",
        co=get_company_settings(), payments=result["payments"], total_payments=result["total"],
        page=page, total_pages=total_pages, filters=filters,
        plan=get_plan_details(g.tenant_db), invoice_nos=tenant_invoices(g.tenant_db),
    )


@company_profile_bp.route("/profile/payments/export.csv", methods=["GET"])
@role_required("admin")
def profile_payments_export_csv():
    tenant_id = _resolve_own_tenant_id()
    filters = _payments_filters()
    result = get_payment_history(tenant_id=tenant_id, tenant_schema=g.tenant_db, **filters)
    rows = [
        [p["kind"], p["order_id"] or p["payment_id"] or "—", p["employee_count"],
         p["amount_display"], p["status"],
         (p["paid_at"] or p["created_at"]).strftime("%Y-%m-%d %H:%M") if (p["paid_at"] or p["created_at"]) else ""]
        for p in result["payments"]
    ]
    return csv_response(
        "payment_history.csv",
        ["Type", "Reference ID", "Employees Billed", "Amount", "Status", "Date"],
        rows,
    )


@company_profile_bp.route("/profile/payments/<kind_key>/<int:row_id>/invoice.pdf", methods=["GET"])
@company_profile_bp.route("/profile/payments/<kind_key>/<int:row_id>/receipt.pdf", methods=["GET"])
@role_required("admin")
def profile_payment_receipt(kind_key, row_id):
    """The GST tax invoice for one of this company's successful payments
    (utils/tax_invoice.py), issued on first download for payments made
    before invoices existed. get_payment_row() scopes the lookup to this
    company first, so another company's row id is a plain 404."""
    tenant_id = _resolve_own_tenant_id()
    row = get_payment_row(kind_key, row_id, tenant_id=tenant_id, tenant_schema=g.tenant_db)
    if not row:
        return "Invoice not found.", 404
    inv = issue_invoice(kind_key, row_id)
    if not inv:  # pending or failed: nothing was paid, so there's no invoice
        return "Invoice not found.", 404
    resp = Response(build_tax_invoice_pdf(inv), mimetype="application/pdf")
    resp.headers["Content-Disposition"] = f'attachment; filename="{invoice_filename(inv)}"'
    return resp


# ── Support Tickets tab ──────────────────────────────────────────────────────
@company_profile_bp.route("/profile/tickets", methods=["GET"])
@role_required("admin")
def profile_tickets():
    tenant_id = _resolve_own_tenant_id()
    conn = get_master_db()
    cur = conn.cursor(buffered=True)
    tickets = []
    if tenant_id is not None:
        cur.execute(
            "SELECT id, subject, priority, status, created_at, updated_at, linked_ticket_id "
            "FROM tenant_support_tickets WHERE tenant_id=%s ORDER BY created_at DESC",
            (tenant_id,)
        )
        cols = ["id", "subject", "priority", "status", "created_at", "updated_at", "linked_ticket_id"]
        tickets = [dict(zip(cols, r)) for r in cur.fetchall()]
    cur.close()
    conn.close()
    return render_template(
        "profile.html", active_nav="profile", active_tab="tickets",
        co=get_company_settings(), tickets=tickets,
        ticket_statuses=TICKET_STATUSES, ticket_priorities=TICKET_PRIORITIES,
        ticket_file_accept=support_tickets.ACCEPT_ATTR, ticket_max_files=support_tickets.MAX_FILES,
    )


@company_profile_bp.route("/profile/tickets", methods=["POST"])
@role_required("admin")
def profile_create_ticket():
    tenant_id = _resolve_own_tenant_id()
    if tenant_id is None:
        flash("Could not resolve your company account.", "error")
        return redirect(tpath("/profile/tickets"))

    subject = (request.form.get("subject") or "").strip()[:200]
    description = (request.form.get("description") or "").strip()[:4000]
    priority = request.form.get("priority") or "normal"
    if priority not in TICKET_PRIORITIES:
        priority = "normal"
    if not subject or not description:
        flash("Subject and description are required.", "error")
        return redirect(tpath("/profile/tickets"))
    files = support_tickets.chosen_files(request)
    file_error = support_tickets.check_files(files)
    if file_error:
        flash(file_error, "error")
        return redirect(tpath("/profile/tickets"))

    linked_ticket_id = request.form.get("linked_ticket_id", type=int)
    conn = get_master_db()
    cur = conn.cursor(buffered=True)
    if linked_ticket_id is not None:
        # A linked ticket must belong to this same tenant -- never trust the
        # id alone, since a client could type any integer.
        cur.execute("SELECT 1 FROM tenant_support_tickets WHERE id=%s AND tenant_id=%s",
                    (linked_ticket_id, tenant_id))
        if not cur.fetchone():
            linked_ticket_id = None

    cur.execute(
        "INSERT INTO tenant_support_tickets (tenant_id, subject, description, priority, created_by, linked_ticket_id) "
        "VALUES (%s,%s,%s,%s,%s,%s) RETURNING id",
        (tenant_id, subject, description, priority, session.get("admin_username"), linked_ticket_id),
    )
    ticket_id = cur.fetchone()[0]
    conn.commit()
    cur.close()
    conn.close()
    saved = support_tickets.save_files(files, ticket_id, None, session.get("admin_username"), "company_admin")
    if saved < len(files):
        flash("Support ticket raised, but some files couldn't be attached. Try adding them in a reply.", "error")
    else:
        flash("Support ticket raised.", "success")
    return redirect(tpath("/profile/tickets"))


def _fetch_own_ticket(ticket_id, tenant_id):
    """Returns the ticket row + its comments, or None if it doesn't exist OR
    doesn't belong to this tenant -- both cases are treated identically by
    the caller (a 404, not a 403), so a guessed id doesn't even confirm it
    exists."""
    if tenant_id is None:
        return None
    conn = get_master_db()
    cur = conn.cursor(buffered=True)
    cur.execute(
        "SELECT id, subject, description, priority, status, created_at, updated_at, linked_ticket_id "
        "FROM tenant_support_tickets WHERE id=%s AND tenant_id=%s",
        (ticket_id, tenant_id)
    )
    row = cur.fetchone()
    if not row:
        cur.close()
        conn.close()
        return None
    ticket = dict(zip(
        ["id", "subject", "description", "priority", "status", "created_at", "updated_at", "linked_ticket_id"],
        row,
    ))
    cur.execute(
        "SELECT author, comment, author_kind, created_at, id FROM tenant_ticket_comments "
        "WHERE ticket_id=%s ORDER BY created_at ASC",
        (ticket_id,)
    )
    ticket["comments"] = [
        dict(zip(["author", "comment", "author_kind", "created_at", "id"], r)) for r in cur.fetchall()
    ]
    cur.close()
    conn.close()
    return ticket


@company_profile_bp.route("/profile/tickets/<int:ticket_id>", methods=["GET"])
@role_required("admin")
def profile_ticket_detail(ticket_id):
    tenant_id = _resolve_own_tenant_id()
    ticket = _fetch_own_ticket(ticket_id, tenant_id)
    if not ticket:
        return "Ticket not found.", 404
    return render_template("profile_ticket_detail.html", active_nav="profile", ticket=ticket,
                           co=get_company_settings(), attachments=support_tickets.attachments_for(ticket_id),
                           ticket_file_accept=support_tickets.ACCEPT_ATTR, ticket_max_files=support_tickets.MAX_FILES)


@company_profile_bp.route("/profile/tickets/<int:ticket_id>/files/<int:attachment_id>", methods=["GET"])
@role_required("admin")
def profile_ticket_file(ticket_id, attachment_id):
    """A file attached to one of this company's own tickets -- never another
    company's, whatever ids are typed."""
    if not _fetch_own_ticket(ticket_id, _resolve_own_tenant_id()):
        return "Not found.", 404
    resp = support_tickets.send_attachment(ticket_id, attachment_id, inline=request.args.get("view") == "1")
    return resp or ("Not found.", 404)


@company_profile_bp.route("/profile/tickets/<int:ticket_id>/reply", methods=["POST"])
@role_required("admin")
def profile_reply_ticket(ticket_id):
    tenant_id = _resolve_own_tenant_id()
    ticket = _fetch_own_ticket(ticket_id, tenant_id)
    if not ticket:
        return "Ticket not found.", 404

    comment = (request.form.get("comment") or "").strip()[:2000]
    files = support_tickets.chosen_files(request)
    if not comment and not files:
        flash("Write a reply or attach a file.", "error")
        return redirect(tpath(f"/profile/tickets/{ticket_id}"))
    if ticket["status"] == "closed":
        flash("This ticket is closed. Raise a new ticket linked to it instead.", "error")
        return redirect(tpath(f"/profile/tickets/{ticket_id}"))
    file_error = support_tickets.check_files(files)
    if file_error:
        flash(file_error, "error")
        return redirect(tpath(f"/profile/tickets/{ticket_id}"))

    conn = get_master_db()
    cur = conn.cursor(buffered=True)
    cur.execute(
        "INSERT INTO tenant_ticket_comments (ticket_id, author, comment, author_kind) "
        "VALUES (%s,%s,%s,'company_admin') RETURNING id",
        (ticket_id, session.get("admin_username"), comment or "Attached files."),
    )
    comment_id = cur.fetchone()[0]
    cur.execute("UPDATE tenant_support_tickets SET updated_at=NOW() WHERE id=%s", (ticket_id,))
    conn.commit()
    cur.close()
    conn.close()
    saved = support_tickets.save_files(files, ticket_id, comment_id, session.get("admin_username"), "company_admin")
    if saved < len(files):
        flash("Reply sent, but some files couldn't be attached.", "error")
    else:
        flash("Reply sent.", "success")
    return redirect(tpath(f"/profile/tickets/{ticket_id}"))


# Delete my admin account -- after handing over to a new Administrator --
# adds its routes to this blueprint (a module of its own).
from blueprints import admin_handover  # noqa: E402,F401
