# -*- coding: utf-8 -*-
"""Notifications blueprint -- in-app notification feeds.

Migrated from app.py (lines 13255–13354). Routes:
  GET  /api/notifications                    → api_get_notifications         (admin, Bearer)
  POST /api/notifications/mark_read          → api_mark_notifications_read   (admin, Bearer)
  POST /api/notifications/broadcast          → api_broadcast_notification    (admin, Bearer)
  POST /api/push_token                       → api_register_push_token       (admin, Bearer)
  GET  /api/employee/notifications           → api_employee_get_notifications (employee, Bearer)
  POST /api/employee/notifications/mark_read → api_employee_mark_notifications_read (employee, Bearer)
  POST /api/employee/push_token              → api_employee_register_push_token (employee, Bearer)
  POST /web/notifications/mark_read          → web_employee_mark_notifications_read (employee, session)
  GET  /web/notifications/list               → web_employee_notifications_list      (employee, session)
"""
from flask import Blueprint, jsonify, session, request, g as _g
from database import get_db_connection
from utils.auth import (
    admin_required, any_user_required, api_required, api_require_access,
    employee_api_required, employee_required,
)
from utils.push_utils import register_push_token
from utils.data_cache import data_cache

notifications_bp = Blueprint("notifications", __name__)


def _fmt(row):
    return {
        "id": row[0],
        "title": row[1],
        "message": row[2],
        "is_read": bool(row[3]),
        "created_at": row[4].strftime("%d %b %Y, %I:%M %p") if row[4] else "",
    }


# ── Admin notifications (Bearer-token API) ────────────────────────────────────

@notifications_bp.route("/api/notifications", methods=["GET"])
@api_required
@data_cache("notifications")
def api_get_notifications():
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(
        "SELECT id, title, message, is_read, created_at FROM notifications "
        "WHERE recipient_type='admin' ORDER BY created_at DESC LIMIT 50"
    )
    rows = cursor.fetchall()
    cursor.close()
    db.close()
    return jsonify({"ok": True, "notifications": [_fmt(r) for r in rows]})


@notifications_bp.route("/api/notifications/mark_read", methods=["POST"])
@api_required
def api_mark_notifications_read():
    db = get_db_connection()
    cursor = db.cursor()
    cursor.execute("UPDATE notifications SET is_read=TRUE WHERE recipient_type='admin'")
    db.commit()
    cursor.close()
    db.close()
    return jsonify({"ok": True})


@notifications_bp.route("/api/notifications/clear", methods=["POST"])
@api_required
def api_clear_notifications():
    """The app's "Clear all" on the admin bell: the twin of the website's
    /web/admin/notifications/clear (same shared admin/HR feed, same rule:
    any admin-side sign-in)."""
    db = get_db_connection()
    cursor = db.cursor()
    try:
        cursor.execute("DELETE FROM notifications WHERE recipient_type='admin'")
        db.commit()
    finally:
        cursor.close()
        db.close()
    return jsonify({"ok": True})


@notifications_bp.route("/api/notifications/broadcast", methods=["POST"])
@api_required
@api_require_access("announcements", "edit")   # as the website's Announcements page
def api_broadcast_notification():
    """The website's Announcements form for the app, through the same
    create_announcements() (blueprints/admin_views/announcements.py): an
    `announcements` row per recipient plus notifications and emails, so a
    post from the app is the same as one from the website.

    JSON, or multipart/form-data when it carries an `attachment` file:
    title, message, priority (Normal / Important / Urgent, default Normal),
    and either audience='all' (default; public) or employee_ids (a list, or
    several form fields) / audience=<one employee id> for a private one --
    the caller's team only."""
    from blueprints.admin_views.announcements import create_announcements
    if request.files or (request.content_type or "").startswith("multipart/"):
        data = request.form
        ids = data.getlist("employee_ids") or data.getlist("employee_ids[]")
        f = request.files.get("attachment")
    else:
        data = request.get_json(silent=True) or {}
        ids = data.get("employee_ids") or []
        if not isinstance(ids, list):
            ids = [ids]
        f = None
    title = str(data.get("title") or "").strip()
    message = str(data.get("message") or "").strip()
    audience = str(data.get("audience") or "all").strip()
    if not title or not message:
        return jsonify({"ok": False, "msg": "Validation error: a title and message are required."}), 400
    targets = [str(i) for i in ids if str(i).strip()]
    if not targets and audience != "all":
        targets = [audience]
    status, msg, count = create_announcements(
        title, message, str(data.get("priority") or "Normal"), "private" if targets else "public", targets, f)
    return jsonify({"ok": status == 200, "msg": msg, "posted": count}), status


def _announcement_row(r):
    return {"id": r[0], "title": r[1], "content": r[2], "priority": r[3],
            "created_at": r[4].isoformat() if hasattr(r[4], "isoformat") else (str(r[4]) if r[4] else None),
            "visibility": r[5], "target_employee_id": r[6] or None, "target_name": r[7] or None,
            "attachment_name": r[8] or None}


@notifications_bp.route("/api/announcements", methods=["GET"])
@api_required
@api_require_access("announcements")   # as the website's Announcements page
@data_cache("announcements")
def api_announcements_list():
    """The website's announcement list for the app: public ones, and private
    ones addressed to the caller's team (a team-scoped role doesn't see what
    was sent privately to other teams), newest first, up to 200."""
    from utils.helpers import hr_scope_subquery
    # hr_scope_subquery("a") is "AND a.employee_id IN (<team>)"; announcements
    # address an employee through target_employee_id instead.
    scope_sql, scope_args = hr_scope_subquery("a")
    priv_filter = ""
    if scope_sql:
        team_in = scope_sql.strip()[len("AND "):].replace("a.employee_id", "a.target_employee_id", 1)
        priv_filter = f"AND (COALESCE(a.visibility,'public') = 'public' OR {team_in})"
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(f"""
        SELECT a.id, a.title, a.content, a.priority, a.created_at,
               COALESCE(a.visibility,'public'), COALESCE(a.target_employee_id,''), COALESCE(e.name,''),
               a.attachment_original_name
        FROM announcements a
        LEFT JOIN employees e ON e.employee_id = a.target_employee_id
        WHERE 1=1 {priv_filter}
        ORDER BY a.created_at DESC LIMIT 200
    """, scope_args)  # nosec B608 -- fixed fragments
    rows = cursor.fetchall()
    cursor.close()
    db.close()
    return jsonify({"ok": True, "announcements": [_announcement_row(r) for r in rows],
                    "priorities": ["Normal", "Important", "Urgent"]})


@notifications_bp.route("/api/announcements/<int:aid>", methods=["DELETE"])
@api_required
@api_require_access("announcements", "edit")   # as the website's delete
def api_announcement_delete(aid):
    from blueprints.admin_views.announcements import delete_announcement
    status, msg = delete_announcement(aid)
    return jsonify({"ok": status == 200, "msg": msg}), status


@notifications_bp.route("/api/announcements/<int:aid>/attachment", methods=["GET"])
@api_required
@api_require_access("announcements")   # as the website's /download_announcement for admins
def api_announcement_attachment(aid):
    """An announcement's attachment as base64 for the app's share sheet. A
    private one addressed outside the caller's team is not theirs."""
    import base64
    import mimetypes
    from utils.helpers import hr_scope_denied
    from utils.storage import open_private
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute("SELECT COALESCE(visibility,'public'), target_employee_id, attachment_original_name, "
                   "attachment_stored_ref FROM announcements WHERE id=%s", (aid,))
    row = cursor.fetchone()
    cursor.close()
    db.close()
    if not row or not row[3] or (row[0] == "private" and row[1] and hr_scope_denied(row[1])):
        return jsonify({"ok": False, "msg": "Not found: no such attachment."}), 404
    try:
        data = open_private(row[3])
    except Exception:
        return jsonify({"ok": False, "msg": "Not found: the attachment file is missing or unreadable."}), 404
    return jsonify({"ok": True, "filename": row[2],
                    "mime": mimetypes.guess_type(row[2] or "")[0] or "application/octet-stream",
                    "data": base64.b64encode(data).decode("ascii")})


@notifications_bp.route("/api/push_token", methods=["POST"])
@api_required
def api_register_push_token():
    """Registers this device's Expo push token for the current admin/hr/
    manager session (identified by _g.api_user, the same admin_users
    identity every other Bearer-token admin route uses) -- see
    utils/push_utils.py for delivery. Any admin-tier role may register
    (no api_role_required) since every one of them can receive
    notifications.recipient_type='admin' rows today."""
    data = request.get_json(silent=True) or {}
    token = (data.get("expo_push_token") or "").strip()
    platform = (data.get("platform") or "").strip() or None
    if not token:
        return jsonify({"ok": False, "msg": "expo_push_token is required."}), 400
    register_push_token("admin", _g.api_user, token, platform)
    return jsonify({"ok": True})


# ── Employee notifications (Bearer-token API) ─────────────────────────────────

@notifications_bp.route("/api/employee/notifications", methods=["GET"])
@employee_api_required
@data_cache("notifications")
def api_employee_get_notifications():
    emp_id = _g.api_emp_id
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(
        "SELECT id, title, message, is_read, created_at FROM notifications "
        "WHERE recipient_type='employee' AND employee_id=%s ORDER BY created_at DESC LIMIT 50",
        (emp_id,),
    )
    rows = cursor.fetchall()
    cursor.close()
    db.close()
    return jsonify({"ok": True, "notifications": [_fmt(r) for r in rows]})


@notifications_bp.route("/api/employee/notifications/mark_read", methods=["POST"])
@employee_api_required
def api_employee_mark_notifications_read():
    emp_id = _g.api_emp_id
    db = get_db_connection()
    cursor = db.cursor()
    cursor.execute(
        "UPDATE notifications SET is_read=TRUE WHERE recipient_type='employee' AND employee_id=%s",
        (emp_id,),
    )
    db.commit()
    cursor.close()
    db.close()
    return jsonify({"ok": True})


@notifications_bp.route("/api/employee/notifications/clear", methods=["POST"])
@employee_api_required
def api_employee_clear_notifications():
    """The app's "Clear all" on the employee bell: the twin of the website's
    /web/notifications/clear -- only this employee's own notifications."""
    db = get_db_connection()
    cursor = db.cursor()
    try:
        cursor.execute(
            "DELETE FROM notifications WHERE recipient_type='employee' AND employee_id=%s",
            (_g.api_emp_id,),
        )
        db.commit()
    finally:
        cursor.close()
        db.close()
    return jsonify({"ok": True})


@notifications_bp.route("/api/employee/push_token", methods=["POST"])
@employee_api_required
def api_employee_register_push_token():
    """Employee twin of api_register_push_token() above."""
    data = request.get_json(silent=True) or {}
    token = (data.get("expo_push_token") or "").strip()
    platform = (data.get("platform") or "").strip() or None
    if not token:
        return jsonify({"ok": False, "msg": "expo_push_token is required."}), 400
    register_push_token("employee", _g.api_emp_id, token, platform)
    return jsonify({"ok": True})


# ── Employee notifications (session-based web) ────────────────────────────────

@notifications_bp.route("/web/notifications/mark_read", methods=["POST"])
@employee_required
def web_employee_mark_notifications_read():
    emp_id = session["employee_id"]
    db = get_db_connection()
    cursor = db.cursor()
    cursor.execute(
        "UPDATE notifications SET is_read=TRUE WHERE recipient_type='employee' AND employee_id=%s",
        (emp_id,),
    )
    db.commit()
    cursor.close()
    db.close()
    return jsonify({"ok": True})


@notifications_bp.route("/web/notifications/clear", methods=["POST"])
@employee_required
def web_employee_notifications_clear():
    """Delete this employee's notifications (the bell's "Clear all")."""
    db = get_db_connection()
    cursor = db.cursor()
    try:
        cursor.execute(
            "DELETE FROM notifications WHERE recipient_type='employee' AND employee_id=%s",
            (session["employee_id"],),
        )
        db.commit()
    finally:
        cursor.close()
        db.close()
    return jsonify({"ok": True})


@notifications_bp.route("/web/notifications/list")
@employee_required
def web_employee_notifications_list():
    emp_id = session["employee_id"]
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    cursor.execute(
        "SELECT id, title, message, is_read, created_at FROM notifications "
        "WHERE recipient_type='employee' AND employee_id=%s ORDER BY created_at DESC LIMIT 30",
        (emp_id,),
    )
    rows = cursor.fetchall()
    cursor.close()
    db.close()
    return jsonify({"ok": True, "notifications": [_fmt(r) for r in rows]})


# ── Announcement ribbon (session; admin + employee dashboards) ────────────────

@notifications_bp.route("/web/ribbon", methods=["GET"])
@any_user_required
def web_announcement_ribbon():
    """Latest announcement (last 14 days) for the slim ribbon at the top of
    every dashboard. Admin sessions see public announcements; an employee
    also sees private ones addressed to them."""
    emp_id = None if session.get("admin_logged_in") else session.get("employee_id")
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        cursor.execute("""
            SELECT id, title, content, priority, created_at FROM announcements
            WHERE (COALESCE(visibility,'public') = 'public'
                   OR (visibility = 'private' AND target_employee_id = %s))
              AND created_at >= NOW() - INTERVAL '14 days'
            ORDER BY created_at DESC LIMIT 1
        """, (emp_id,))
        row = cursor.fetchone()
    finally:
        cursor.close()
        db.close()
    if not row:
        return jsonify({"ok": True, "ribbon": None})
    text = (row[2] or "").strip().replace("\n", " ")
    return jsonify({"ok": True, "ribbon": {
        "id": row[0], "title": row[1], "text": text[:160],
        "priority": row[3] or "Normal",
    }})


# ── Admin notifications (session; the admin top bar's bell) ──────────────────

@notifications_bp.route("/web/admin/notifications/list")
@admin_required
def web_admin_notifications_list():
    """Same admin feed as GET /api/notifications, for the web session -- the
    bell in templates/admin_base.html's top bar."""
    db = get_db_connection()
    cursor = db.cursor(buffered=True)
    try:
        cursor.execute(
            "SELECT id, title, message, is_read, created_at FROM notifications "
            "WHERE recipient_type='admin' ORDER BY created_at DESC LIMIT 20"
        )
        rows = cursor.fetchall()
        cursor.execute("SELECT COUNT(*) FROM notifications WHERE recipient_type='admin' AND NOT COALESCE(is_read, FALSE)")
        unread = cursor.fetchone()[0]
    finally:
        cursor.close()
        db.close()
    return jsonify({"ok": True, "unread": unread, "notifications": [_fmt(r) for r in rows]})


@notifications_bp.route("/web/admin/notifications/mark_read", methods=["POST"])
@admin_required
def web_admin_notifications_mark_read():
    db = get_db_connection()
    cursor = db.cursor()
    try:
        cursor.execute("UPDATE notifications SET is_read=TRUE WHERE recipient_type='admin' AND NOT COALESCE(is_read, FALSE)")
        db.commit()
    finally:
        cursor.close()
        db.close()
    return jsonify({"ok": True})


@notifications_bp.route("/web/admin/notifications/clear", methods=["POST"])
@admin_required
def web_admin_notifications_clear():
    """Delete the admin/HR bell feed (the bell's "Clear all"). The admin
    feed is one shared inbox, same as mark_read above."""
    db = get_db_connection()
    cursor = db.cursor()
    try:
        cursor.execute("DELETE FROM notifications WHERE recipient_type='admin'")
        db.commit()
    finally:
        cursor.close()
        db.close()
    return jsonify({"ok": True})
