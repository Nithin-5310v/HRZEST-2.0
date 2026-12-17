# -*- coding: utf-8 -*-
"""admin_views: announcements, attachments, test email, expiring documents"""
import uuid
from database import get_db_connection
from extensions import app, app_log, limiter, log_security_event
from flask import abort, flash, jsonify, redirect, request, send_file, session
from io import BytesIO
from utils.auth import admin_required, any_user_required, role_required, require_access
from utils.email_utils import get_email_config, send_email_smtp
from utils.helpers import (
    _validate_upload, can_access, hr_scope_denied, int_param, post_announcement, self_service_emp_id, tpath,
)
from utils.storage import delete_private, open_private, save_private
from utils.data_cache import data_cache
from utils.document_expiry import expiry_report
from werkzeug.utils import secure_filename
from . import _ANN_ALLOWED_EXT, admin_views_bp


ANNOUNCEMENT_PRIORITIES = ("Normal", "Important", "Urgent")


def create_announcements(title, content, priority, visibility, target_emps, f=None):
    """Post an announcement: the website's Announcements form and the app's
    POST /api/notifications/broadcast share this. Public goes to everyone;
    private to each chosen employee (the caller's team only), one row each
    with its own copy of the attachment so deleting one never removes a file
    another still uses. post_announcement() adds the notifications and
    emails. Returns (status, message, rows_posted)."""
    title = (title or "").strip()
    content = (content or "").strip()
    priority = (priority or "Normal").strip() or "Normal"
    visibility = (visibility or "public").strip() or "public"
    target_emps = list(dict.fromkeys(e.strip() for e in (target_emps or []) if e and e.strip()))
    if not title:
        return 400, "Validation error: a title is required.", 0
    if len(title) > 255:
        return 400, "Validation error: the title must be 255 characters or fewer.", 0
    if len(content) > 10000:
        return 400, "Validation error: the message must be 10,000 characters or fewer.", 0
    if priority not in ANNOUNCEMENT_PRIORITIES:
        return 400, "Validation error: priority must be Normal, Important or Urgent.", 0
    if visibility not in ("public", "private"):
        return 400, "Validation error: send it to everyone or to chosen employees.", 0
    if visibility == "private" and not target_emps:
        return 400, "Validation error: select at least one employee for a private announcement.", 0
    if visibility == "private" and any(hr_scope_denied(e) for e in target_emps):
        # A team-scoped role writes privately only to its own people.
        return 403, "Access denied: a private announcement can only go to employees in your team.", 0
    attachment_name = None
    if f is not None and f.filename:
        ok, err = _validate_upload(f, _ANN_ALLOWED_EXT)
        if not ok:
            return 400, err if ": " in str(err) else f"Validation error: {err}", 0
        attachment_name = f.filename

    def _save_attachment_copy():
        if not attachment_name:
            return None, None
        f.stream.seek(0)
        rel_path = f"announcements/{uuid.uuid4()}_{secure_filename(attachment_name)}"
        ref, err = save_private(app.root_path, f, rel_path)
        if err:
            app_log.warning("Announcement attachment save failed: %s", err)
        return ref, err

    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        if visibility == "private":
            cursor.execute("SELECT employee_id FROM employees WHERE employee_id = ANY(%s)", (target_emps,))
            known = {r[0] for r in cursor.fetchall()}
            missing = [e for e in target_emps if e not in known]
            if missing:
                return 400, f"Validation error: Unknown employee_id '{missing[0]}'.", 0
        posted = 0
        for target in ([None] if visibility == "public" else target_emps):
            attachment_ref, err = _save_attachment_copy()
            if attachment_name and err:
                return 500, f"Upload failed: {err}", posted
            post_announcement(cursor, db, title, content, priority, visibility, target,
                              attachment_original_name=attachment_name, attachment_stored_ref=attachment_ref)
            posted += 1
    finally:
        cursor.close()
        db.close()
    if visibility == "public":
        return 200, "Announcement posted.", posted
    return 200, f"Announcement posted to {posted} employee(s).", posted


def delete_announcement(ann_id):
    """Delete one announcement and its attachment file (the website's
    Announcements page and the app's DELETE /api/announcements/<id>). A
    private one addressed outside the caller's team is not theirs to
    delete. Returns (status, message)."""
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        cursor.execute("SELECT attachment_stored_ref, COALESCE(visibility,'public'), target_employee_id "
                       "FROM announcements WHERE id=%s", (ann_id,))
        row = cursor.fetchone()
        if not row or (row[1] == "private" and row[2] and hr_scope_denied(row[2])):
            return 404, "Not found: no such announcement."
        cursor.execute("DELETE FROM announcements WHERE id=%s", (ann_id,))
        db.commit()
    finally:
        cursor.close()
        db.close()
    if row[0]:
        try:
            delete_private(row[0])
        except Exception as exc:
            app_log.warning("Could not remove announcement attachment %s: %s", row[0], exc)
    return 200, "Announcement deleted."


@admin_views_bp.route("/announcements", methods=["GET", "POST"])
@admin_required
@require_access("announcements")
def announcements_admin():
    """Admins and HRs post and delete announcements; the sidebar shows the
    page to both (templates/admin_base.html)."""
    if request.method == "POST" and not can_access("announcements", "edit"):
        # The page itself needs only view access; posting and deleting need edit.
        log_security_event("access.denied", "Announcement change without edit access", level="WARNING",
                           identifier=session.get("admin_username"), required="announcements:edit")
        flash("You can read announcements here, but your role can't post or delete them.", "error")
        return redirect(tpath("/announcements"))
    if request.method == "POST":
        action = request.form.get("action")
        if action == "add":
            status, msg, _count = create_announcements(
                request.form.get("title"), request.form.get("content", ""), request.form.get("priority", "Normal"),
                request.form.get("visibility", "public"), request.form.getlist("target_employee_ids"),
                request.files.get("attachment"))
            flash(msg if status == 200 else msg.split(": ", 1)[-1], "success" if status == 200 else "error")
        elif action == "delete":
            # A malformed id answers 400 here.
            status, msg = delete_announcement(int_param(request.form.get("ann_id")))
            flash(msg if status == 200 else msg.split(": ", 1)[-1], "success" if status == 200 else "error")
        return redirect(tpath("/announcements"))
    from blueprints.leave import render_hr_hub
    return render_hr_hub("announcements", "announcements")


@admin_views_bp.route("/download_announcement/<int:aid>")
@any_user_required
def download_announcement(aid):
    # Who may open a private one: the employee it is addressed to (an HR or
    # manager login included -- their username is their employee ID), or an
    # admin-side role that can see the Announcements page. Before, any
    # admin-side login could, whatever its access.
    is_admin = bool(session.get("admin_logged_in")) and can_access("announcements", "view")
    emp_id = self_service_emp_id()
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(
        "SELECT COALESCE(visibility,'public'), target_employee_id, attachment_original_name, attachment_stored_ref "
        "FROM announcements WHERE id=%s", (aid,)
    )
    row = cursor.fetchone()
    cursor.close()
    db.close()
    fallback = tpath("/employee_portal") if session.get("employee_id") else tpath("/announcements")
    if not row or not row[3]:
        flash("Attachment not found.", "danger")
        return redirect(fallback)
    visibility, target_emp, orig_name, stored_ref = row
    if not is_admin and visibility == "private" and (not emp_id or target_emp != emp_id):
        log_security_event(
            "access.denied", "Attempt to download an announcement attachment not addressed to this employee",
            level="WARNING", identifier=emp_id,
        )
        abort(403)
    try:
        data = open_private(stored_ref)
    except Exception:
        flash("Attachment file is missing or unreadable.", "danger")
        return redirect(fallback)
    return send_file(BytesIO(data), as_attachment=True, download_name=orig_name)


@admin_views_bp.route("/test_email", methods=["POST"])
@role_required("admin")
@limiter.limit("5 per minute")
@limiter.limit("20 per hour")
def test_email():
    # Rate-limited: a company with no mail settings of its own sends through
    # the server's, so this would otherwise send any number of emails to any
    # address under the platform's name (security review 2026-12-15).
    to_email = request.form.get("test_to", "").strip()
    config = get_email_config()
    if not config:
        return jsonify({"ok": False, "msg": "Email not configured yet."})
    if not to_email:
        return jsonify({"ok": False, "msg": "Enter a test recipient email."})
    try:
        send_email_smtp(
            to_email,
            "Test Email - HRzest.com",
            "<h2>Test email from HRzest.com</h2><p>Email configuration is working correctly.</p>",
            config,
        )
        return jsonify({"ok": True, "msg": f"Test email sent to {to_email}"})
    except Exception:
        app_log.error("Test email send failed", exc_info=True)
        return jsonify({"ok": False, "msg": "Failed to send test email. Check email settings."})


@admin_views_bp.route("/api/admin/expiring_documents", methods=["GET"])
@admin_required
@require_access("employees")
@data_cache("admin_views")
def api_expiring_documents():
    """Documents expiring within ?days= (default 30), by the company's date and
    limited to a team-scoped role's own people (utils/document_expiry.py);
    already-expired ones are in "expired"."""
    days = int_param(request.args.get("days", 30))
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        report = expiry_report(cursor, days)
    finally:
        cursor.close()
        db.close()

    def _row(d):
        return {**d, "expiry_date": d["expiry_date"].isoformat()}
    return jsonify({
        "ok": True,
        "documents": [_row(d) for d in report["expiring"]],
        "expired": [_row(d) for d in report["expired"]],
    })
