# -*- coding: utf-8 -*-
"""Documents blueprint -- admin and employee document management."""
import uuid
from io import BytesIO
from flask import Blueprint, request, session, redirect, flash, send_file, jsonify, render_template, g as _g
from extensions import app, app_log, log_security_event
from database import get_db_connection, transaction
from werkzeug.utils import secure_filename
from utils.auth import (
    admin_required, enforce_ownership, api_required, api_require_access, employee_api_required,
    any_user_required, require_access, api_refuse_roles, MANAGER_ROLE,
)
from utils.helpers import (
    tpath, _audit, _validate_upload, _safe_referrer_redirect, hr_scope_denied, _create_notification, validate_emp_id,
    hr_scope_subquery, int_param,
    self_service_emp_id, self_service_return_path, audit_read, can_access,
)
from utils.storage import save_private, open_private, delete_private
from utils.data_cache import data_cache
from utils.document_expiry import expiry_report, parse_expiry

documents_bp = Blueprint("documents", __name__)

_DOC_ALLOWED_EXT = {'pdf', 'jpg', 'jpeg', 'png', 'doc', 'docx', 'xls', 'xlsx'}


@documents_bp.route("/upload_document", methods=["POST"])
@admin_required
@require_access("employees", "edit")
def upload_document():
    emp_id = request.form.get('employee_id', '').strip()
    doc_type = request.form.get('doc_type', '').strip()
    f = request.files.get('document')
    if not emp_id or not doc_type or not f or not f.filename:
        flash("All fields required.", "danger")
        return redirect(tpath(f"/employee_detail/{emp_id}" if emp_id else "/employees"))
    # emp_id is interpolated into the storage path below (local disk or S3
    # key), so it must pass the same allowlist registration uses -- otherwise
    # "../../static/x" walks the write out of private_uploads/.
    if not validate_emp_id(emp_id):
        flash("Invalid employee ID.", "danger")
        return redirect(tpath("/employees"))
    if hr_scope_denied(emp_id):  # team-scoped roles: own people only
        flash("Employee not found.", "danger")
        return redirect(tpath("/employees"))
    ok, err = _validate_upload(f, _DOC_ALLOWED_EXT)
    if not ok:
        flash(err, "danger")
        return redirect(tpath(f"/employee_detail/{emp_id}"))
    expiry_date, err = parse_expiry(request.form.get("expiry_date"))
    if err:
        flash(err, "danger")
        return redirect(tpath(f"/employee_detail/{emp_id}"))
    orig_name = f.filename
    rel_path = f"employee_documents/{emp_id}/{uuid.uuid4()}_{secure_filename(orig_name)}"
    stored_ref, err = save_private(app.root_path, f, rel_path)
    if err:
        flash(f"Upload failed: {err}", "danger")
        return redirect(tpath(f"/employee_detail/{emp_id}"))
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(
        "INSERT INTO employee_documents (employee_id, doc_type, original_name, stored_name, uploaded_by, expiry_date) "
        "VALUES (%s,%s,%s,%s,'admin',%s)",
        (emp_id, doc_type, orig_name, stored_ref, expiry_date)
    )
    db.commit()
    cursor.close()
    db.close()
    _audit("upload_document", "employee_documents", emp_id,
           f"doc_type={doc_type} file={orig_name} expiry={expiry_date or 'none'}")
    flash("Document uploaded successfully.", "success")
    raw_redirect = request.form.get('redirect_to') or f'/employee_detail/{emp_id}'
    # Reject any redirect that leaves this origin (open-redirect prevention).
    # Only allow relative URLs (no scheme, no netloc).
    from urllib.parse import urlparse as _urlparse
    _p = _urlparse(raw_redirect)
    safe_redirect = raw_redirect if (not _p.scheme and not _p.netloc) else f'/employee_detail/{emp_id}'
    return redirect(tpath(safe_redirect))


@documents_bp.route("/delete_document/<int:did>", methods=["POST"])
@admin_required
@require_access("employees", "edit")
def delete_document(did):
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT employee_id, stored_name FROM employee_documents WHERE id=%s", (did,))
    row = cursor.fetchone()
    fallback = "/employees"
    if row and hr_scope_denied(row[0]):  # team-scoped roles: own people only
        cursor.close()
        db.close()
        flash("Document not found.", "danger")
        return redirect(tpath(fallback))
    if row:
        _emp_id, stored_ref = row
        fallback = f"/employee_detail/{_emp_id}"
        try:
            delete_private(stored_ref)
        except Exception as exc:
            # DB row still gets deleted below -- an orphaned file left on
            # disk is a minor leak, not worth blocking the delete over, but
            # worth knowing about since these silently accumulate.
            app_log.warning("Could not remove document file %s: %s", stored_ref, exc)
        cursor.execute("DELETE FROM employee_documents WHERE id=%s", (did,))
        db.commit()
    cursor.close()
    db.close()
    flash("Document deleted.", "success")
    target = _safe_referrer_redirect(request.referrer or "", fallback)  # same-site referrers only
    return redirect(target)


@documents_bp.route("/documents/expiring")
@admin_required
@require_access("employees")
def expiring_documents():
    """Documents already expired and those expiring within ?days= (default
    30), for a whole-company role or a team-scoped role's own people. The
    analytics dashboard's document-expiry alerts link here."""
    days = max(1, min(int_param(request.args.get("days", 30)), 366))
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        report = expiry_report(cursor, days)
    finally:
        cursor.close()
        db.close()
    return render_template("expiring_documents.html", active_nav="employees",
                           day_choices=(7, 30, 60, 90), **report)


@documents_bp.route("/download_document/<int:did>")
@any_user_required
def download_document(did):
    is_admin = session.get("admin_logged_in")
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT employee_id, original_name, stored_name FROM employee_documents WHERE id=%s", (did,))
    row = cursor.fetchone()
    cursor.close()
    db.close()
    if not row:
        flash("Document not found.", "danger")
        return redirect(tpath("/employees"))
    doc_emp_id, original_name, stored_ref = row
    # This check existed before but never logged a denial -- a real IDOR
    # probe against someone else's payslip/ID-document upload would have
    # been invisible. enforce_ownership() logs it at ERROR, which feeds the
    # same alerting webhook the payslip endpoint already uses.
    if not enforce_ownership(doc_emp_id, "document", did):
        flash("Access denied.", "danger")
        return redirect(tpath("/employee_portal"))
    # enforce_ownership lets every admin session through: someone else's
    # document needs the Employees module (these are ID scans and
    # certificates), and a team-scoped role may only download its own
    # people's. A role-holder's own documents (My workspace) stay theirs.
    _others = doc_emp_id != session.get("admin_username")
    if is_admin and ((_others and not can_access("employees")) or hr_scope_denied(doc_emp_id)):
        flash("Document not found.", "danger")
        return redirect(tpath("/employees"))
    try:
        data = open_private(stored_ref)
    except Exception:
        flash("Document file is missing or unreadable.", "danger")
        return redirect(tpath(f"/employee_detail/{doc_emp_id}") if is_admin else tpath("/employee_portal"))
    if is_admin:
        audit_read("download_employee_document", "employee_documents", did, employee=doc_emp_id)
    return send_file(BytesIO(data), as_attachment=True, download_name=original_name)


@documents_bp.route("/upload_my_document", methods=["POST"])
@any_user_required
def upload_my_document():
    emp_id = self_service_emp_id()
    if not emp_id:
        return redirect(tpath("/login"))
    doc_type = request.form.get('doc_type', '').strip()
    f = request.files.get('document')
    if not doc_type or not f or not f.filename:
        flash("All fields required.", "danger")
        return redirect(self_service_return_path())
    ok, err = _validate_upload(f, _DOC_ALLOWED_EXT)
    if not ok:
        flash(err, "danger")
        return redirect(self_service_return_path())
    expiry_date, err = parse_expiry(request.form.get("expiry_date"))
    if err:
        flash(err, "danger")
        return redirect(self_service_return_path("#documents"))
    orig_name = f.filename
    rel_path = f"employee_documents/{emp_id}/{uuid.uuid4()}_{secure_filename(orig_name)}"
    stored_ref, err = save_private(app.root_path, f, rel_path)
    if err:
        flash(f"Upload failed: {err}", "danger")
        return redirect(self_service_return_path())
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(
        "INSERT INTO employee_documents (employee_id, doc_type, original_name, stored_name, uploaded_by, expiry_date) "
        "VALUES (%s,%s,%s,%s,'employee',%s)",
        (emp_id, doc_type, orig_name, stored_ref, expiry_date)
    )
    db.commit()
    cursor.close()
    db.close()
    flash("Document uploaded successfully.", "success")
    return redirect(self_service_return_path("#documents"))


_HR_ADDED_DOC_MSG = "HR added this document, so only HR can remove it."


def _delete_own_upload(emp_id, did):
    """An employee deletes one of their own documents: "deleted",
    "hr_added" (HR's copy of a contract, an ID proof under verification --
    the employee can see it but not remove it) or "not_found"."""
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        cursor.execute("SELECT stored_name, uploaded_by, doc_kind, doc_type, original_name FROM employee_documents "
                       "WHERE id=%s AND employee_id=%s", (did, emp_id))
        row = cursor.fetchone()
        if not row:
            return "not_found"
        stored_ref, uploaded_by, doc_kind, doc_type, original_name = row
        if uploaded_by != "employee" or doc_kind is not None:
            log_security_event("access.denied", "Employee tried to delete a document HR added",
                               level="WARNING", identifier=emp_id, document_id=did)
            return "hr_added"
        cursor.execute("DELETE FROM employee_documents WHERE id=%s AND employee_id=%s "
                       "AND uploaded_by='employee' AND doc_kind IS NULL", (did, emp_id))
        db.commit()
    finally:
        cursor.close()
        db.close()
    try:
        delete_private(stored_ref)
    except Exception as exc:
        app_log.warning("Could not remove document file %s: %s", stored_ref, exc)
    _audit("delete_my_document", "employee_documents", emp_id, f"doc_type={doc_type} file={original_name}")
    return "deleted"


@documents_bp.route("/delete_my_document/<int:did>", methods=["POST"])
@any_user_required
def delete_my_document(did):
    emp_id = self_service_emp_id()
    if not emp_id:
        return redirect(tpath("/login"))
    outcome = _delete_own_upload(emp_id, did)
    if outcome == "deleted":
        flash("Document deleted.", "success")
    elif outcome == "hr_added":
        flash(_HR_ADDED_DOC_MSG, "danger")
    else:
        flash("Document not found.", "danger")
    return redirect(self_service_return_path("#documents"))


def _fmt_doc(row):
    doc_id, employee_id, name, doc_type, original_name, uploaded_by, uploaded_at, expiry_date = row[:8]
    out = {
        "id": doc_id, "employee_id": employee_id, "employee_name": name,
        "doc_type": doc_type, "original_name": original_name, "uploaded_by": uploaded_by,
        "uploaded_at": str(uploaded_at) if uploaded_at else None,
        "expiry_date": str(expiry_date) if expiry_date else None,
    }
    if len(row) > 8:   # the admin list adds the verification columns
        out.update({"doc_kind": row[8], "verification_status": row[9], "rejection_reason": row[10]})
    return out


# ── Documents (Bearer-token API) ─────────────────────────────────────────────
# Bearer twins of the session-only routes above. Real download (streaming
# a file back through axios/react-native) isn't wired on mobile yet --
# these cover list/upload/delete, the actions mobile/src/screens/employee/
# DocumentsScreen.js's own comments already flagged as missing entirely.

@documents_bp.route("/api/documents", methods=["GET"])
@api_required
@api_require_access("employees")   # as the website's employee pages
@api_refuse_roles(MANAGER_ROLE)    # HR/admin function; not manager-scoped (would list everyone's docs)
@data_cache("documents")
def api_documents_list():
    emp_id = request.args.get("emp_id", "").strip()
    # Team scope for a team-scoped token (security review 2026-11-20).
    _scope_sql, _scope_args = hr_scope_subquery("d")
    if emp_id and hr_scope_denied(emp_id):
        return jsonify({"ok": True, "documents": []})
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    if emp_id:
        cursor.execute("""
            SELECT d.id, d.employee_id, e.name, d.doc_type, d.original_name,
                   d.uploaded_by, d.uploaded_at, d.expiry_date,
                   d.doc_kind, d.verification_status, d.rejection_reason
            FROM employee_documents d JOIN employees e ON e.employee_id=d.employee_id
            WHERE d.employee_id=%s ORDER BY d.uploaded_at DESC
        """, (emp_id,))
    else:
        cursor.execute("""
            SELECT d.id, d.employee_id, e.name, d.doc_type, d.original_name,
                   d.uploaded_by, d.uploaded_at, d.expiry_date,
                   d.doc_kind, d.verification_status, d.rejection_reason
            FROM employee_documents d JOIN employees e ON e.employee_id=d.employee_id
            WHERE 1=1 {_scope_sql}
            ORDER BY d.uploaded_at DESC
        """.format(_scope_sql=_scope_sql), _scope_args)  # nosec B608 -- fixed fragment
    docs = [_fmt_doc(r) for r in cursor.fetchall()]
    cursor.close()
    db.close()
    return jsonify({"ok": True, "documents": docs, "verification_kinds": [
        {"kind": k, "label": _EMPLOYEE_VERIFICATION_DOC_LABELS[k]} for k in _EMPLOYEE_VERIFICATION_DOC_KINDS]})


@documents_bp.route("/api/documents/upload", methods=["POST"])
@api_required
@api_require_access("employees", "edit")   # as the website's /upload_document
@api_refuse_roles(MANAGER_ROLE)            # HR/admin function; not a manager's remit
def api_documents_upload():
    emp_id = (request.form.get("employee_id") or "").strip()
    doc_type = (request.form.get("doc_type") or "").strip()
    f = request.files.get("document")
    if not emp_id or not doc_type or not f or not f.filename:
        return jsonify({"ok": False, "msg": "employee_id, doc_type, and a file are all required."}), 400
    if hr_scope_denied(emp_id):
        return jsonify({"ok": False, "msg": "Unknown employee."}), 404
    ok, err = _validate_upload(f, _DOC_ALLOWED_EXT)
    if not ok:
        return jsonify({"ok": False, "msg": err}), 400
    expiry_date, err = parse_expiry(request.form.get("expiry_date"))
    if err:
        return jsonify({"ok": False, "msg": err}), 400

    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT 1 FROM employees WHERE employee_id=%s", (emp_id,))
    if not cursor.fetchone():
        cursor.close()
        db.close()
        return jsonify({"ok": False, "msg": f"Unknown employee_id '{emp_id}'."}), 400

    orig_name = f.filename
    rel_path = f"employee_documents/{emp_id}/{uuid.uuid4()}_{secure_filename(orig_name)}"
    stored_ref, err = save_private(app.root_path, f, rel_path)
    if err:
        cursor.close()
        db.close()
        return jsonify({"ok": False, "msg": f"Upload failed: {err}"}), 500
    cursor.execute(
        "INSERT INTO employee_documents (employee_id, doc_type, original_name, stored_name, uploaded_by, expiry_date) "
        "VALUES (%s,%s,%s,%s,'admin',%s)",
        (emp_id, doc_type, orig_name, stored_ref, expiry_date)
    )
    db.commit()
    cursor.close()
    db.close()
    _audit("upload_document", "employee_documents", emp_id,
           f"doc_type={doc_type} file={orig_name} expiry={expiry_date or 'none'} (via mobile)")
    return jsonify({"ok": True, "msg": "Document uploaded."})


@documents_bp.route("/api/documents/<int:did>", methods=["DELETE"])
@api_required
@api_require_access("employees", "edit")   # as the website's /delete_document
@api_refuse_roles(MANAGER_ROLE)            # HR/admin function; not a manager's remit
def api_documents_delete(did):
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT employee_id, stored_name FROM employee_documents WHERE id=%s", (did,))
    row = cursor.fetchone()
    if not row or hr_scope_denied(row[0]):
        cursor.close()
        db.close()
        return jsonify({"ok": False, "msg": "Document not found."}), 404
    _emp_id, stored_ref = row
    try:
        delete_private(stored_ref)
    except Exception as exc:
        app_log.warning("Could not remove document file %s: %s", stored_ref, exc)
    cursor.execute("DELETE FROM employee_documents WHERE id=%s", (did,))
    db.commit()
    cursor.close()
    db.close()
    return jsonify({"ok": True, "msg": "Document deleted."})


@documents_bp.route("/api/employee/documents", methods=["GET"])
@employee_api_required
@data_cache("documents")
def api_my_documents_list():
    emp_id = _g.api_emp_id
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("""
        SELECT d.id, d.employee_id, e.name, d.doc_type, d.original_name,
               d.uploaded_by, d.uploaded_at, d.expiry_date
        FROM employee_documents d JOIN employees e ON e.employee_id=d.employee_id
        WHERE d.employee_id=%s ORDER BY d.uploaded_at DESC
    """, (emp_id,))
    docs = [_fmt_doc(r) for r in cursor.fetchall()]
    cursor.close()
    db.close()
    return jsonify({"ok": True, "documents": docs})


@documents_bp.route("/api/employee/documents/upload", methods=["POST"])
@employee_api_required
def api_my_documents_upload():
    emp_id = _g.api_emp_id
    doc_type = (request.form.get("doc_type") or "").strip()
    f = request.files.get("document")
    if not doc_type or not f or not f.filename:
        return jsonify({"ok": False, "msg": "doc_type and a file are both required."}), 400
    ok, err = _validate_upload(f, _DOC_ALLOWED_EXT)
    if not ok:
        return jsonify({"ok": False, "msg": err}), 400
    expiry_date, err = parse_expiry(request.form.get("expiry_date"))
    if err:
        return jsonify({"ok": False, "msg": err}), 400

    orig_name = f.filename
    rel_path = f"employee_documents/{emp_id}/{uuid.uuid4()}_{secure_filename(orig_name)}"
    stored_ref, err = save_private(app.root_path, f, rel_path)
    if err:
        return jsonify({"ok": False, "msg": f"Upload failed: {err}"}), 500
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(
        "INSERT INTO employee_documents (employee_id, doc_type, original_name, stored_name, uploaded_by, expiry_date) "
        "VALUES (%s,%s,%s,%s,'employee',%s)",
        (emp_id, doc_type, orig_name, stored_ref, expiry_date)
    )
    db.commit()
    cursor.close()
    db.close()
    return jsonify({"ok": True, "msg": "Document uploaded."})


@documents_bp.route("/api/employee/documents/<int:did>", methods=["DELETE"])
@employee_api_required
def api_my_documents_delete(did):
    outcome = _delete_own_upload(_g.api_emp_id, did)
    if outcome == "hr_added":
        return jsonify({"ok": False, "msg": _HR_ADDED_DOC_MSG}), 403
    if outcome != "deleted":
        return jsonify({"ok": False, "msg": "Document not found."}), 404
    return jsonify({"ok": True, "msg": "Document deleted."})


# ── Employee document verification (Company Onboarding -> Trial ->
# Document Verification -> Subscription Activation) ─────────────────────────
# A separate concept from the free-text doc_type uploads above: these rows
# are tagged with a normalized doc_kind and carry a real approve/reject
# workflow, ending in an admin notification once every required kind is
# approved for a given employee (the trigger that nudges the admin toward
# Settings -> Finances -> Billing). Web/admin-only for v1 -- no employee
# self-serve or mobile route for this specific flow yet.
_EMPLOYEE_VERIFICATION_DOC_KINDS = ("id_proof", "address_proof")
_EMPLOYEE_VERIFICATION_DOC_LABELS = {"id_proof": "ID Proof", "address_proof": "Address Proof"}


def _store_verification_document(emp_id, doc_kind, f):
    """Save an ID / address proof for review (status 'pending'): the
    website's employee page and the app's POST /api/documents/verification.
    Returns (status, message); the caller checked Employees edit access."""
    if not emp_id or not f or not f.filename:
        return 400, "Validation error: an employee and a file are both required."
    if doc_kind not in _EMPLOYEE_VERIFICATION_DOC_KINDS:
        return 400, "Validation error: choose ID proof or address proof."
    if hr_scope_denied(emp_id):
        return 404, "Not found: that employee isn't in your team."
    ok, err = _validate_upload(f, _DOC_ALLOWED_EXT)
    if not ok:
        return 400, err if ": " in str(err) else f"Validation error: {err}"
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        cursor.execute("SELECT 1 FROM employees WHERE employee_id=%s", (emp_id,))
        if not cursor.fetchone():
            return 404, "Not found: no such employee."
        orig_name = f.filename
        rel_path = f"employee_documents/{emp_id}/{uuid.uuid4()}_{secure_filename(orig_name)}"
        stored_ref, err = save_private(app.root_path, f, rel_path)
        if err:
            return 500, f"Upload failed: {err}"
        cursor.execute(
            "INSERT INTO employee_documents (employee_id, doc_type, original_name, stored_name, uploaded_by, "
            "doc_kind, verification_status) VALUES (%s,%s,%s,%s,'admin',%s,'pending')",
            (emp_id, _EMPLOYEE_VERIFICATION_DOC_LABELS[doc_kind], orig_name, stored_ref, doc_kind)
        )
        db.commit()
    finally:
        cursor.close()
        db.close()
    _audit("upload_verification_document", "employee_documents", emp_id,
           f"doc_kind={doc_kind} file={orig_name}")
    return 200, "Verification document uploaded."


def _decide_verification(emp_id, did, action, reason, reviewer):
    """Approve or reject an employee's ID / address proof: the website's
    /employees/<id>/documents/<did>/verify and the app's
    POST /api/documents/<did>/verify. A rejection needs a reason; when every
    required kind is approved the admins are told once (race-safe).
    Returns (status, message)."""
    reason = (reason or "").strip()[:500]
    if action not in ("approve", "reject"):
        return 400, "Validation error: the action must be approve or reject."
    if action == "reject" and not reason:
        return 400, "Validation error: a reason is required to reject a document."
    if hr_scope_denied(emp_id):
        return 404, "Not found: that employee isn't in your team."

    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(
        "SELECT doc_kind, employee_id FROM employee_documents WHERE id=%s", (did,)
    )
    row = cursor.fetchone()
    if not row or row[1] != emp_id or not row[0]:
        cursor.close()
        db.close()
        return 404, "Not found: no such verification document."

    new_status = "approved" if action == "approve" else "rejected"
    notified_now = False
    employee_name = emp_id
    with transaction(db):
        cursor.execute(
            "UPDATE employee_documents SET verification_status=%s, verified_by=%s, verified_at=NOW(), "
            "rejection_reason=%s WHERE id=%s",
            (new_status, reviewer, reason or None, did)
        )
        if action == "approve":
            # Race-safe: two concurrent approvals of the two different
            # required doc_kinds for the same employee must not both
            # observe "not yet complete" and both skip notifying, nor
            # both fire it -- the transaction (row lock implicit in the
            # guarded UPDATE below) plus the "only notify if rowcount==1"
            # check makes this exactly-once regardless of ordering.
            cursor.execute(
                "SELECT DISTINCT ON (doc_kind) doc_kind, verification_status FROM employee_documents "
                "WHERE employee_id=%s AND doc_kind IS NOT NULL ORDER BY doc_kind, uploaded_at DESC",
                (emp_id,)
            )
            latest_by_kind = dict(cursor.fetchall())
            all_approved = all(
                latest_by_kind.get(kind) == "approved" for kind in _EMPLOYEE_VERIFICATION_DOC_KINDS
            )
            if all_approved:
                cursor.execute(
                    "UPDATE employees SET doc_verification_notified_at=NOW() "
                    "WHERE employee_id=%s AND doc_verification_notified_at IS NULL",
                    (emp_id,)
                )
                notified_now = cursor.rowcount == 1
                if notified_now:
                    cursor.execute("SELECT name FROM employees WHERE employee_id=%s", (emp_id,))
                    name_row = cursor.fetchone()
                    employee_name = name_row[0] if name_row else emp_id
    cursor.close()
    db.close()

    _audit("verify_employee_document", "employee_documents", emp_id,
           f"doc_kind={row[0]} action={action} reason={reason or 'n/a'}")

    if notified_now:
        _notify_admin_employee_verified(emp_id, employee_name)
    return 200, f"Document {new_status}."


@documents_bp.route("/upload_verification_document", methods=["POST"])
@admin_required
@require_access("employees", "edit")
def upload_verification_document():
    emp_id = request.form.get('employee_id', '').strip()
    status, msg = _store_verification_document(emp_id, request.form.get('doc_kind', '').strip(),
                                               request.files.get('document'))
    if status == 404 and emp_id:
        flash("Employee not found.", "danger")
        return redirect(tpath("/employees"))
    flash(msg.split(": ", 1)[-1] if status != 200 else msg, "success" if status == 200 else "danger")
    return redirect(tpath(f"/employee_detail/{emp_id}" if emp_id else "/employees"))


@documents_bp.route("/employees/<emp_id>/documents/<int:did>/verify", methods=["POST"])
@admin_required
@require_access("employees", "edit")
def verify_employee_document(emp_id, did):
    status, msg = _decide_verification(emp_id, did, request.form.get("action", "").strip(),
                                       request.form.get("reason", ""), session.get("admin_username"))
    if status == 404 and "team" in msg:
        flash("Employee not found.", "danger")
        return redirect(tpath("/employees"))
    flash(msg if status == 200 else msg.split(": ", 1)[-1], "success" if status == 200 else "danger")
    return redirect(tpath(f"/employee_detail/{emp_id}"))


# ── The app's twins: download, expiring report, verification ────────────────
@documents_bp.route("/api/documents/<int:did>/file", methods=["GET"])
@api_required
@api_require_access("employees")   # as the website's /download_document for admins
@api_refuse_roles(MANAGER_ROLE)    # like the rest of the documents API (#574)
def api_document_file(did):
    """One employee document as base64 JSON for the app's share sheet: the
    caller's team only; every download is recorded (audit_read), like the
    website's /download_document."""
    import base64
    import mimetypes
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT employee_id, original_name, stored_name FROM employee_documents WHERE id=%s", (did,))
    row = cursor.fetchone()
    cursor.close()
    db.close()
    if not row or hr_scope_denied(row[0]):
        return jsonify({"ok": False, "msg": "Not found: no such document."}), 404
    doc_emp_id, original_name, stored_ref = row
    try:
        data = open_private(stored_ref)
    except Exception:
        return jsonify({"ok": False, "msg": "Not found: the document file is missing or unreadable."}), 404
    audit_read("download_employee_document", "employee_documents", did, employee=doc_emp_id)
    return jsonify({"ok": True, "filename": original_name,
                    "mime": mimetypes.guess_type(original_name or "")[0] or "application/octet-stream",
                    "data": base64.b64encode(data).decode("ascii")})


@documents_bp.route("/api/documents/expiring", methods=["GET"])
@api_required
@api_require_access("employees")   # as the website's /documents/expiring
@api_refuse_roles(MANAGER_ROLE)    # like the rest of the documents API (#574)
def api_documents_expiring():
    """The website's expiring-documents report: already expired, and
    expiring within ?days= (1-366, default 30), the caller's team only."""
    days = max(1, min(int_param(request.args.get("days", 30)), 366))
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        report = expiry_report(cursor, days)
    finally:
        cursor.close()
        db.close()

    def row(d):
        return {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in d.items()}
    return jsonify({"ok": True, "days": report["days"], "today": report["today"].isoformat(),
                    "expired": [row(d) for d in report["expired"]],
                    "expiring": [row(d) for d in report["expiring"]]})


@documents_bp.route("/api/documents/verification", methods=["POST"])
@api_required
@api_require_access("employees", "edit")   # as the website's /upload_verification_document
@api_refuse_roles(MANAGER_ROLE)            # like the rest of the documents API (#574)
def api_upload_verification_document():
    status, msg = _store_verification_document((request.form.get("employee_id") or "").strip(),
                                               (request.form.get("doc_kind") or "").strip(),
                                               request.files.get("document"))
    return jsonify({"ok": status == 200, "msg": msg}), status


@documents_bp.route("/api/documents/<int:did>/verify", methods=["POST"])
@api_required
@api_require_access("employees", "edit")   # as the website's verify_employee_document
@api_refuse_roles(MANAGER_ROLE)            # like the rest of the documents API (#574)
def api_verify_document(did):
    data = request.get_json(silent=True) or {}
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT employee_id FROM employee_documents WHERE id=%s", (did,))
    row = cursor.fetchone()
    cursor.close()
    db.close()
    if not row:
        return jsonify({"ok": False, "msg": "Not found: no such verification document."}), 404
    status, msg = _decide_verification(row[0], did, str(data.get("action") or "").strip(),
                                       str(data.get("reason") or ""), getattr(_g, "api_user", None))
    return jsonify({"ok": status == 200, "msg": msg}), status


def _notify_admin_employee_verified(emp_id, employee_name):
    """Fires once per employee, the moment every required verification
    document kind is approved -- paired with an email since there's no web
    notification-bell consumer today and mobile push is inert (no EAS
    project configured), same reasoning blueprints/trial_billing.py's own
    admin notices already rely on. Best-effort: a failure here must not
    undo the verification approval that already committed above."""
    title = "Employee verified — set up billing"
    message = (
        f"{employee_name} ({emp_id})'s documents are verified. Set up your subscription in "
        f"Settings → Finances → Billing to keep them active after your trial."
    )
    try:
        _create_notification("admin", title, message)
    except Exception as exc:
        app_log.warning("_notify_admin_employee_verified: notification row failed for %s: %s", emp_id, exc)
    try:
        from utils.email_utils import get_email_config, get_admin_emails, send_email_async
        config = get_email_config()
        if not config:
            return
        recipients = get_admin_emails()
        if not recipients:
            return
        html = f"""
<div style="font-family:Segoe UI,sans-serif;max-width:520px;margin:auto;background:#f8fafc;border-radius:16px;overflow:hidden;border:1px solid #dbeafe;">
  <div style="background:#1e3a8a;padding:24px 28px;color:white;">
    <div style="font-size:20px;font-weight:700;">HRzest.com</div>
    <div style="font-size:13px;opacity:0.75;margin-top:4px;">Employee verified</div>
  </div>
  <div style="padding:28px;font-size:14px;color:#1e293b;line-height:1.6;">
    <p><strong>{employee_name}</strong> ({emp_id})'s documents have been verified.</p>
    <p>Set up your subscription in <strong>Settings &rarr; Finances &rarr; Billing</strong> to keep them
       active after your trial ends.</p>
  </div>
</div>"""
        for email in recipients:
            send_email_async(email, title, html, config)
    except Exception as exc:
        app_log.warning("_notify_admin_employee_verified: email failed for %s: %s", emp_id, exc)
