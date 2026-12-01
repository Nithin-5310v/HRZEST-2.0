# -*- coding: utf-8 -*-
"""admin_views: company switching, company PIN, company CRUD and images"""
import os
import re
import secrets
from database import get_db_connection, transaction
from extensions import app, app_log
from flask import flash, redirect, request, session
from utils.auth import role_required
from utils.helpers import _safe_redirect, _validate_image_file, invalidate_companies_cache, tpath
from utils.tenant_files import tenant_key
from utils import employee_ids
from . import admin_views_bp


@admin_views_bp.route("/switch_company", methods=["POST"])
@role_required("admin")
def switch_company():
    cid = request.form.get("company_id", "").strip()
    pin = request.form.get("pin", "").strip()
    dest = _safe_redirect(request.form.get("next", ""), "/admin")
    if not cid:
        session.pop("active_company_id", None)
        flash("Switched to: All Companies", "success")
        return redirect(dest)
    try:
        cid = int(cid)
    except ValueError:
        return redirect(dest)
    db = get_db_connection()
    cur = db.cursor(buffered=True)
    cur.execute("SELECT name, COALESCE(pin,'') FROM companies WHERE id=%s", (cid,))
    row = cur.fetchone()
    cur.close()
    db.close()
    if not row:
        flash("Company not found.", "error")
        return redirect(dest)
    cname, stored_pin = row
    if stored_pin and not secrets.compare_digest(stored_pin, pin):
        flash(f"Incorrect PIN for {cname}.", "error")
        return redirect(dest + ("&" if "?" in dest else "?") + "pin_error=1&pin_cid=" + str(cid))
    session["active_company_id"] = cid
    flash(f"Switched to: {cname}", "success")
    return redirect(dest)


@admin_views_bp.route("/clear_company", methods=["POST"])
@role_required("admin")
def clear_company():
    session.pop("active_company_id", None)
    flash("Viewing all companies.", "success")
    target = _safe_redirect(request.form.get("next", ""), "/admin")  # same-site paths only
    return redirect(target)


@admin_views_bp.route("/set_company_pin", methods=["POST"])
@role_required("admin")
def set_company_pin():
    cid = request.form.get("company_id", "").strip()
    pin = request.form.get("pin", "").strip()
    if not cid:
        flash("Invalid request.", "error")
        return redirect(tpath("/settings?tab=company"))
    db = get_db_connection()
    cur = db.cursor(buffered=True)
    cur.execute("UPDATE companies SET pin=%s WHERE id=%s", (pin or None, int(cid)))
    db.commit()
    cur.close()
    db.close()
    invalidate_companies_cache()
    flash("PIN " + ("set." if pin else "removed."), "success")
    return redirect(tpath("/settings?tab=company"))


@admin_views_bp.route("/companies")
@role_required("admin")
def view_companies():
    return redirect(tpath("/settings?tab=company"))


def _image_prefix():
    """File-name prefix for THIS organisation's company images. Company ids
    start at 1 in every organisation's schema, so the old co_<id>_<kind>
    names were shared: one organisation's upload overwrote another's logo /
    ID-card template, and deleting a company deleted the other's file."""
    return "co_" + re.sub(r"[^A-Za-z0-9_-]", "_", tenant_key()) + "_"


def _save_company_image(file_storage, cid, kind):
    """Save an uploaded company logo / ID-card-template image under static/
    as co_<organisation>_<company id>_<kind>_<random><ext>. `kind` is 'logo',
    'front' or 'back'. Every upload gets a new name (browsers never show a
    cached old image); callers delete the previous file. Returns the
    relative path (under static/) to store in the DB."""
    ext = os.path.splitext(file_storage.filename)[1].lower()
    folder_name = "company_logos" if kind == "logo" else "id_card_templates"
    folder = os.path.join(app.root_path, "static", folder_name)
    os.makedirs(folder, exist_ok=True)
    filename = f"{_image_prefix()}{cid}_{kind}_{secrets.token_hex(4)}{ext}"
    file_storage.save(os.path.join(folder, filename))
    return f"{folder_name}/{filename}"


def _delete_company_image(rel_path):
    """Best-effort cleanup of a previously-stored company logo/template file.
    Only files named for this organisation are removed: a pre-fix co_<id>_*
    file may be the one another organisation's company shows."""
    if not rel_path:
        return
    folder_name, _, filename = rel_path.replace("\\", "/").partition("/")
    if (folder_name not in ("company_logos", "id_card_templates") or "/" in filename
            or not filename.startswith(_image_prefix())):
        return
    try:
        os.remove(os.path.join(app.root_path, "static", rel_path))
    except OSError as exc:
        app_log.warning("Could not remove company image file %s: %s", rel_path, exc)


@admin_views_bp.route("/companies/add", methods=["POST"])
@role_required("admin")
def add_company():
    name = request.form.get("name", "").strip()
    code = request.form.get("code", "").strip().upper()[:20] or None
    address = request.form.get("address", "").strip() or None
    website = request.form.get("website", "").strip() or None
    email = request.form.get("email", "").strip() or None
    phone = request.form.get("phone", "").strip() or None
    redirect_to = request.form.get("redirect_to", "companies")
    dest = "/settings?tab=company" if redirect_to == "settings" else "/companies"
    if not name:
        flash("Company name is required.", "error")
        return redirect(dest)

    logo_file = request.files.get("logo")
    if logo_file and logo_file.filename:
        logo_ok, logo_err = _validate_image_file(logo_file)
        if not logo_ok:
            flash(f"Company logo: {logo_err}", "error")
            return redirect(dest)

    w_days = ",".join(request.form.getlist("working_days")) or "Mon,Tue,Wed,Thu,Fri"
    db = get_db_connection()
    cursor = db.cursor(buffered=True)

    shift_names = request.form.getlist("shift_name[]")
    shift_starts = request.form.getlist("shift_start[]")
    shift_halfs = request.form.getlist("shift_half[]")
    shift_ends = request.form.getlist("shift_end[]")
    break_names = request.form.getlist("break_name[]")
    break_times = request.form.getlist("break_time[]")
    break_durs = request.form.getlist("break_duration[]")

    try:
        with transaction(db):
            cursor.execute(
                "INSERT INTO companies (name, code, working_days, address, website, email, phone) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
                (name, code, w_days, address, website, email, phone)
            )
            new_cid = cursor.fetchone()[0]

            for sname, sstart, shalf, send in zip(shift_names, shift_starts, shift_halfs, shift_ends):
                sname = sname.strip()
                sstart = sstart.strip()
                shalf = shalf.strip()
                send = send.strip()
                if sname and sstart and shalf and send:
                    cursor.execute(
                        "INSERT INTO shifts (name, start_time, half_time, end_time, company_id) VALUES (%s,%s,%s,%s,%s)",
                        (sname,
                         sstart + ":00" if len(sstart) == 5 else sstart,
                         shalf + ":00" if len(shalf) == 5 else shalf,
                         send + ":00" if len(send) == 5 else send,
                         new_cid)
                    )

            for bname, btime, bdur in zip(break_names, break_times, break_durs):
                bname = bname.strip()
                btime = btime.strip()
                bdur = bdur.strip()
                if bname and btime and bdur.isdigit():
                    cursor.execute(
                        "INSERT INTO break_config (break_name, break_time, duration_minutes, company_id) VALUES (%s,%s,%s,%s)",
                        (bname, btime + ":00" if len(btime) == 5 else btime, int(bdur), new_cid)
                    )
    except Exception:
        cursor.close()
        db.close()
        app_log.warning("add_company failed mid-transaction for %r, rolled back", name)
        flash("Failed to add company; no changes were made.", "error")
        return redirect(dest)

    if logo_file and logo_file.filename:
        logo_path = _save_company_image(logo_file, new_cid, "logo")
        cursor.execute("UPDATE companies SET logo_path=%s WHERE id=%s", (logo_path, new_cid))
        db.commit()

    cursor.close()
    db.close()
    invalidate_companies_cache()
    flash(f"Company '{name}' added.", "success")
    return redirect(dest)


@admin_views_bp.route("/companies/<int:cid>/edit", methods=["POST"])
@role_required("admin")
def edit_company(cid):
    name = request.form.get("name", "").strip()
    new_code = (request.form.get("code", "").strip().upper()[:20]) or None
    address = request.form.get("address", "").strip() or None
    website = request.form.get("website", "").strip() or None
    email = request.form.get("email", "").strip() or None
    phone = request.form.get("phone", "").strip() or None
    redirect_to = request.form.get("redirect_to", "companies")
    dest = "/settings?tab=company" if redirect_to == "settings" else "/companies"

    if not name:
        flash("Company name is required.", "error")
        return redirect(dest)

    logo_file = request.files.get("logo")
    if logo_file and logo_file.filename:
        logo_ok, logo_err = _validate_image_file(logo_file)
        if not logo_ok:
            flash(f"Company logo: {logo_err}", "error")
            return redirect(dest)

    db = get_db_connection()
    cursor = db.cursor(buffered=True)

    w_days = ",".join(request.form.getlist("working_days")) or "Mon,Tue,Wed,Thu,Fri"

    cursor.execute("SELECT COALESCE(code,''), COALESCE(logo_path,'') FROM companies WHERE id=%s", (cid,))
    row = cursor.fetchone()
    old_code = (row[0] or "").strip().upper() if row else ""
    old_logo_path = row[1] if row and row[1] else None

    to_rename = []
    try:
        with transaction(db):
            cursor.execute(
                "UPDATE companies SET name=%s, code=%s, working_days=%s, address=%s, "
                "website=%s, email=%s, phone=%s WHERE id=%s",
                (name, new_code, w_days, address, website, email, phone, cid)
            )
            # A new code renumbers this company's employees whose ID is the
            # old code plus a number, everywhere an ID is kept
            # (utils/employee_ids.py, which also issues new QR badges).
            to_rename = employee_ids.plan_group_code_change(cursor, cid, old_code, new_code)
            employee_ids.rename_employees(cursor, to_rename)
    except employee_ids.EmployeeIdClash as exc:
        cursor.close()
        db.close()
        flash(f"Company not updated. {exc}", "error")
        return redirect(dest)
    except Exception:
        cursor.close()
        db.close()
        app_log.warning("edit_company failed mid-transaction for company %s, rolled back", cid, exc_info=True)
        flash("Failed to update company; no changes were made.", "error")
        return redirect(dest)

    # Photos move only after the commit (employee_ids.after_rename), so a
    # rollback above never leaves files renamed out from under DB rows.
    emailed = employee_ids.after_rename(cursor, to_rename, old_code, new_code)

    if logo_file and logo_file.filename:
        new_logo_path = _save_company_image(logo_file, cid, "logo")
        cursor.execute("UPDATE companies SET logo_path=%s WHERE id=%s", (new_logo_path, cid))
        db.commit()
        if old_logo_path and old_logo_path != new_logo_path:
            _delete_company_image(old_logo_path)

    flash("Company updated." + employee_ids.renamed_message(to_rename, emailed), "success")

    cursor.close()
    db.close()
    invalidate_companies_cache()
    return redirect(dest)


@admin_views_bp.route("/companies/<int:cid>/delete", methods=["POST"])
@role_required("admin")
def delete_company(cid):
    redirect_to = request.form.get("redirect_to", "companies")
    dest = "/settings?tab=company" if redirect_to == "settings" else "/companies"
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT COUNT(*) FROM employees WHERE company_id=%s", (cid,))
    count = cursor.fetchone()[0]
    if count > 0:
        cursor.close()
        db.close()
        flash(f"Cannot delete: {count} employee(s) are assigned to this company.", "error")
        return redirect(dest)
    cursor.execute("SELECT COALESCE(logo_path,'') FROM companies WHERE id=%s", (cid,))
    logo_row = cursor.fetchone()
    cursor.execute("SELECT COALESCE(front_image,''), COALESCE(back_image,'') FROM id_card_templates WHERE company_id=%s", (cid,))
    tpl_row = cursor.fetchone()
    cursor.execute("DELETE FROM companies WHERE id=%s", (cid,))
    db.commit()
    cursor.close()
    db.close()
    invalidate_companies_cache()
    _delete_company_image(logo_row[0] if logo_row else None)
    if tpl_row:
        _delete_company_image(tpl_row[0])
        _delete_company_image(tpl_row[1])
    flash("Company deleted.", "success")
    return redirect(dest)
