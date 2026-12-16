# -*- coding: utf-8 -*-
"""employee_portal: self-service profile, bank details, experience, education, photo (web)"""
import os

from database import get_db_connection
from extensions import limiter, log_security_event
from flask import redirect, request
from utils import bank_change
from utils.auth import any_user_required
from utils.face_utils import _face_recognition_available, detection_array, face_recognition
from utils.helpers import (
    _audit, _validate_image_file, admin_actor, encrypt_contact, encrypt_pii, tpath,
    own_record_denied, self_service_emp_id, self_service_return_path,
)
from utils.storage import save_image
from utils.tenant_files import face_photo_path
from . import employee_portal_bp


@employee_portal_bp.route("/update_my_profile", methods=["POST"])
@any_user_required
def update_my_profile():
    emp_id = self_service_emp_id()
    if not emp_id:
        return redirect(tpath("/login"))
    _phone, _phone_bidx = encrypt_contact("phone", request.form.get("phone", "").strip() or None)
    fields = {
        "phone": _phone,
        "phone_bidx": _phone_bidx,
        "gender": encrypt_pii(request.form.get("gender", "").strip() or None),
        "dob": encrypt_pii(request.form.get("dob", "").strip() or None),
        "blood_group": encrypt_pii(request.form.get("blood_group", "").strip() or None),
        "address": encrypt_pii(request.form.get("address", "").strip() or None),
        "city": encrypt_pii(request.form.get("city", "").strip() or None),
        "state": encrypt_pii(request.form.get("state", "").strip() or None),
        "pincode": encrypt_pii(request.form.get("pincode", "").strip() or None),
        "emergency_contact_name": encrypt_pii(request.form.get("emergency_contact_name", "").strip() or None),
        "emergency_contact_phone": encrypt_pii(request.form.get("emergency_contact_phone", "").strip() or None),
        "emergency_contact_relation": encrypt_pii(request.form.get("emergency_contact_relation", "").strip() or None),
        "about_me": request.form.get("about_me", "").strip() or None,
    }
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("""
        UPDATE employees SET
            phone=%s, phone_bidx=%s, gender=%s, dob=%s, blood_group=%s,
            address=%s, city=%s, state=%s, pincode=%s,
            emergency_contact_name=%s, emergency_contact_phone=%s, emergency_contact_relation=%s,
            about_me=%s
        WHERE employee_id=%s
    """, (*fields.values(), emp_id))
    db.commit()
    cursor.close()
    db.close()
    _audit("update_profile", "employees", emp_id, "Updated via web portal")
    return redirect(self_service_return_path("?profile_saved=1#my-profile"))


@employee_portal_bp.route("/update_my_bank_details", methods=["POST"])
@any_user_required
@limiter.limit("5 per minute")   # a bank change checks the current password: not a
@limiter.limit("20 per hour")    # free guessing oracle for a stolen session (review 2026-12-15)
def update_my_bank_details():
    emp_id = self_service_emp_id()
    if not emp_id:
        return redirect(tpath("/login"))
    # Changing the account salary is paid into needs the password of whoever
    # is signed in, and the employee is emailed (utils/bank_change.py).
    bank = bank_change.submitted(request.form.get)
    before = bank_change.current(emp_id)
    changed = before is not None and bank_change.is_change(before.bank, bank)
    if changed:
        verdict = bank_change.confirm(emp_id, bank_change.web_account(),
                                      request.form.get("current_password"), "web")
        if verdict != "ok":
            code = "no_password" if verdict == "none" else "password"
            return redirect(self_service_return_path(f"?bank_error={code}#my-profile"))
    fields = {
        "aadhar_number": encrypt_pii(request.form.get("aadhar_number", "").strip() or None),
        "pan_number": encrypt_pii(request.form.get("pan_number", "").upper().strip() or None),
        "bank_name": encrypt_pii(bank["bank_name"]),
        "bank_account": encrypt_pii(bank["bank_account"]),
        "bank_ifsc": encrypt_pii(bank["bank_ifsc"]),
        "uan_number": encrypt_pii(request.form.get("uan_number", "").strip() or None),
    }
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("""
        UPDATE employees SET
            aadhar_number=%s, pan_number=%s, bank_name=%s,
            bank_account=%s, bank_ifsc=%s, uan_number=%s
        WHERE employee_id=%s
    """, (*fields.values(), emp_id))
    db.commit()
    cursor.close()
    db.close()
    # Same audit row as the app's twin (self_service_api.api_update_my_bank_details):
    # the SOC's sensitive_admin_change and payroll_off_hours rules watch
    # update_bank_details, and without it a web change of the account salary
    # is paid into never reached them (security review 2026-12-01).
    _audit("update_bank_details", "employees", emp_id, "Updated via web portal")
    if changed:
        bank_change.notify(emp_id, before, bank, "You, on the HRZEST website")
    return redirect(self_service_return_path("?bank_saved=1#my-profile"))


@employee_portal_bp.route("/add_experience", methods=["POST"])
@any_user_required
def add_experience():
    emp_id = self_service_emp_id()
    if not emp_id:
        return redirect(tpath("/login"))
    company = request.form.get("company", "").strip()
    designation = request.form.get("designation", "").strip()
    from_year = request.form.get("from_year", "").strip()
    to_year = request.form.get("to_year", "").strip() or None
    is_current = 1 if request.form.get("is_current") else 0
    description = request.form.get("description", "").strip() or None
    if not company or not designation or not from_year:
        return redirect(self_service_return_path("?exp_error=1#my-profile"))
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(
        "INSERT INTO employee_experience (employee_id, company, designation, from_year, to_year, is_current, description) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (emp_id, company, designation, from_year, to_year, is_current, description)
    )
    db.commit()
    cursor.close()
    db.close()
    return redirect(self_service_return_path("?exp_saved=1#my-profile"))


@employee_portal_bp.route("/delete_experience/<int:entry_id>", methods=["POST"])
@any_user_required
def delete_experience(entry_id):
    emp_id = self_service_emp_id()
    if not emp_id:
        return redirect(tpath("/login"))
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("DELETE FROM employee_experience WHERE id=%s AND employee_id=%s", (entry_id, emp_id))
    db.commit()
    cursor.close()
    db.close()
    return redirect(self_service_return_path("#my-profile"))


@employee_portal_bp.route("/add_education_entry", methods=["POST"])
@any_user_required
def add_education_entry():
    emp_id = self_service_emp_id()
    if not emp_id:
        return redirect(tpath("/login"))
    degree = request.form.get("degree", "").strip()
    institution = request.form.get("institution", "").strip()
    year_of_passing = request.form.get("year_of_passing", "").strip() or None
    percentage = request.form.get("percentage", "").strip() or None
    if not degree or not institution:
        return redirect(self_service_return_path("?edu_error=1#my-profile"))
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(
        "INSERT INTO employee_education (employee_id, degree, institution, year_of_passing, percentage) "
        "VALUES (%s,%s,%s,%s,%s)",
        (emp_id, degree, institution, year_of_passing, percentage)
    )
    db.commit()
    cursor.close()
    db.close()
    return redirect(self_service_return_path("?edu_saved=1#my-profile"))


@employee_portal_bp.route("/delete_education_entry/<int:entry_id>", methods=["POST"])
@any_user_required
def delete_education_entry(entry_id):
    emp_id = self_service_emp_id()
    if not emp_id:
        return redirect(tpath("/login"))
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("DELETE FROM employee_education WHERE id=%s AND employee_id=%s", (entry_id, emp_id))
    db.commit()
    cursor.close()
    db.close()
    return redirect(self_service_return_path("#my-profile"))


def _photo_error_code(err):
    """Which banner the portal shows for a rejected photo (the page says
    why: too large, too small, unreadable, ...); see _view_my_profile.html."""
    text = (err or "").lower()
    if text.startswith(("file too large", "photo too large")):
        return "too_large"
    if text.startswith("photo too small"):
        return "too_small"
    if text.startswith(("unreadable", "file type does not match", "empty file")):
        return "unreadable"
    if text.startswith("upload blocked"):
        return "blocked"
    if text.startswith("no photo selected"):
        return "no_file"
    return "bad_format"


PHOTO_MANAGED_BY_HR_MSG = "Your check-in photo is managed by HR. Ask HR to update it."


def own_photo_change_refused(emp_id, channel):
    """True (and logged) when emp_id already has a check-in photo on file and
    the caller isn't the owner Administrator. Face check-in matches against
    this photo (employees.face_image), so an employee swapping in a friend's
    face let the friend check in for them (security review 2026-12-15). An
    employee may set their own photo only when none is on file -- none
    recorded, or its file gone, which check-in can't match against either;
    after that HR changes it from the employee's page. Used by
    /update_my_photo and the app's /api/employee/photo."""
    if admin_actor()[1] in ("admin", "superadmin"):
        return False  # the owner changes any photo from the admin side anyway
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        cursor.execute("SELECT face_image FROM employees WHERE employee_id=%s", (emp_id,))
        row = cursor.fetchone()
    finally:
        cursor.close()
        db.close()
    if not (row and row[0] and os.path.exists(row[0])):
        return False
    log_security_event("employee.photo_change_refused", "Employee tried to replace their own check-in photo",
                       level="WARNING", identifier=emp_id, channel=channel)
    return True


@employee_portal_bp.route("/update_my_photo", methods=["POST"])
@any_user_required
def update_my_photo():
    from PIL import Image, ImageOps
    emp_id = self_service_emp_id()
    if not emp_id:
        return redirect(tpath("/login"))
    # An HR or manager login changes its own check-in reference photo through
    # the Administrator, as on the admin-side photo routes: a role-holder
    # swapping it could let someone else check in as them.
    if own_record_denied(emp_id):
        log_security_event("access.denied", "Role-holder tried to replace their own check-in photo",
                           level="WARNING", identifier=emp_id)
        return redirect(self_service_return_path("?photo_error=own_record#my-profile"))
    if own_photo_change_refused(emp_id, "web"):
        return redirect(self_service_return_path("?photo_error=managed_by_hr#my-profile"))
    file = request.files.get("photo")
    ok, err = _validate_image_file(file, person_photo=True)
    if not ok:
        return redirect(self_service_return_path(f"?photo_error={_photo_error_code(err)}#my-profile"))
    try:
        # Upright by its EXIF orientation: it is saved without EXIF, so a
        # phone photo would otherwise be stored sideways.
        img = ImageOps.exif_transpose(Image.open(file.stream)).convert("RGB")
        if _face_recognition_available:
            locs = face_recognition.face_locations(detection_array(img))
            if not locs:
                return redirect(self_service_return_path("?photo_error=no_face#my-profile"))
        save_path = face_photo_path(emp_id)
        save_image(img, save_path, "JPEG", quality=90)
        db = get_db_connection()
        cursor = db.cursor(buffered=True)
        cursor.execute("UPDATE employees SET face_image=%s WHERE employee_id=%s", (save_path, emp_id))
        db.commit()
        cursor.close()
        db.close()
        return redirect(self_service_return_path("?photo_saved=1#my-profile"))
    except Exception:
        return redirect(self_service_return_path("?photo_error=failed#my-profile"))
