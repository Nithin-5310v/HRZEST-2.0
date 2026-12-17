"""The app's announcements are the website's: create_announcements() and
delete_announcement() (blueprints/admin_views/announcements.py) serve both.
Priority, several private recipients (the caller's team only), an optional
attachment, the list (private ones only for the caller's team), delete and
attachment download."""
import base64
import io

import pytest

FAKE_PDF = b"%PDF-1.4\n" + b"x" * 40


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _admin_token(client, username, password):
    resp = client.post("/api/login", json={"username": username, "password": password})
    data = resp.get_json() or {}
    assert data.get("token"), data
    return data["token"]


@pytest.fixture
def role_access(db_engine):
    cur = db_engine.cursor()
    saved = []

    def _set(role, module, access):
        cur.execute("SELECT access FROM role_permissions WHERE role_key=%s AND module=%s", (role, module))
        row = cur.fetchone()
        saved.append((role, module, row[0] if row else None))
        cur.execute(
            "INSERT INTO role_permissions (role_key, module, access) VALUES (%s,%s,%s) "
            "ON CONFLICT (role_key, module) DO UPDATE SET access=EXCLUDED.access", (role, module, access))
    yield _set
    for role, module, old in reversed(saved):
        if old is None:
            cur.execute("DELETE FROM role_permissions WHERE role_key=%s AND module=%s", (role, module))
        else:
            cur.execute("UPDATE role_permissions SET access=%s WHERE role_key=%s AND module=%s", (old, role, module))
    cur.close()


@pytest.fixture
def private_root(tmp_path, monkeypatch):
    import blueprints.admin_views.announcements as ann
    from utils import storage
    monkeypatch.setattr(storage, "_APP_ROOT", str(tmp_path))
    real_save = storage.save_private
    monkeypatch.setattr(ann, "save_private", lambda _root, f, rel: real_save(str(tmp_path), f, rel))
    return tmp_path


@pytest.fixture
def cleanup(db_engine):
    yield
    cur = db_engine.cursor()
    cur.execute("DELETE FROM notifications WHERE title LIKE %s", ("%Parity ann%",))
    cur.execute("DELETE FROM announcements WHERE title LIKE %s", ("Parity ann%",))
    db_engine.commit()
    cur.close()


def _rows(db_engine, title):
    cur = db_engine.cursor()
    cur.execute("SELECT priority, COALESCE(visibility,'public'), target_employee_id, attachment_original_name "
                "FROM announcements WHERE title=%s ORDER BY target_employee_id NULLS FIRST", (title,))
    rows = cur.fetchall()
    cur.close()
    return rows


class TestPost:
    def test_priority_and_several_people(self, client, seed_admin, seed_employee, seed_assigned_employee,
                                         db_engine, cleanup):
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        resp = client.post("/api/notifications/broadcast", headers=_bearer(token), json={
            "title": "Parity ann two", "message": "Hello both", "priority": "Urgent",
            "employee_ids": ["TST001", "TST002", "TST001"]})
        body = resp.get_json()
        assert resp.status_code == 200, body
        assert body["posted"] == 2
        assert _rows(db_engine, "Parity ann two") == [("Urgent", "private", "TST001", None),
                                                      ("Urgent", "private", "TST002", None)]

    def test_an_attachment_goes_with_it(self, client, seed_admin, seed_employee, db_engine, private_root,
                                        cleanup):
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        resp = client.post("/api/notifications/broadcast", headers=_bearer(token),
                           content_type="multipart/form-data", data={
                               "title": "Parity ann file", "message": "See attached", "priority": "Important",
                               "attachment": (io.BytesIO(FAKE_PDF), "policy.pdf")})
        assert resp.status_code == 200, resp.get_json()
        [(prio, vis, target, name)] = _rows(db_engine, "Parity ann file")
        assert (prio, vis, target, name) == ("Important", "public", None, "policy.pdf")
        listed = client.get("/api/announcements", headers=_bearer(token)).get_json()["announcements"]
        mine = next(a for a in listed if a["title"] == "Parity ann file")
        assert mine["attachment_name"] == "policy.pdf"
        got = client.get(f"/api/announcements/{mine['id']}/attachment", headers=_bearer(token)).get_json()
        assert base64.b64decode(got["data"]) == FAKE_PDF and got["mime"] == "application/pdf"

    @pytest.mark.parametrize("body", [
        {"title": "Parity ann bad", "message": "x", "priority": "Whenever"},
        {"title": "Parity ann bad", "message": "x", "employee_ids": ["NOPE404"]},
        {"title": "x" * 256, "message": "x"},
        {"title": "Parity ann bad", "message": ""},
    ])
    def test_bad_posts_post_nothing(self, client, seed_admin, db_engine, body, cleanup):
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        resp = client.post("/api/notifications/broadcast", headers=_bearer(token), json=body)
        assert resp.status_code == 400
        assert resp.get_json()["msg"].startswith("Validation error:")
        assert _rows(db_engine, "Parity ann bad") == []

    def test_hr_writes_privately_only_to_its_team(self, client, seed_hr_admin, seed_employee,
                                                  seed_assigned_employee, role_access, db_engine, cleanup):
        role_access("hr", "announcements", "edit")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        resp = client.post("/api/notifications/broadcast", headers=_bearer(token), json={
            "title": "Parity ann team", "message": "x", "employee_ids": ["TST002", "TST001"]})
        assert resp.status_code == 403
        assert _rows(db_engine, "Parity ann team") == []

    def test_view_access_cannot_post(self, client, seed_hr_admin, role_access):
        role_access("hr", "announcements", "view")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        assert client.post("/api/notifications/broadcast", headers=_bearer(token),
                           json={"title": "Parity ann v", "message": "x"}).status_code == 403
        assert client.get("/api/announcements", headers=_bearer(token)).status_code == 200


class TestListAndDelete:
    def test_hr_sees_public_and_its_teams_private_ones(self, client, seed_admin, seed_hr_admin, seed_employee,
                                                       seed_assigned_employee, role_access, cleanup):
        owner = _admin_token(client, seed_admin["username"], seed_admin["password"])
        for body in ({"title": "Parity ann pub", "message": "x"},
                     {"title": "Parity ann out", "message": "x", "employee_ids": ["TST001"]},
                     {"title": "Parity ann in", "message": "x", "employee_ids": ["TST002"]}):
            assert client.post("/api/notifications/broadcast", headers=_bearer(owner), json=body).status_code == 200
        role_access("hr", "announcements", "edit")
        hr = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        listed = client.get("/api/announcements", headers=_bearer(hr)).get_json()["announcements"]
        titles = {a["title"] for a in listed}
        assert {"Parity ann pub", "Parity ann in"} <= titles and "Parity ann out" not in titles
        out_id = next(a["id"] for a in client.get("/api/announcements", headers=_bearer(owner)).get_json()
                      ["announcements"] if a["title"] == "Parity ann out")
        assert client.delete(f"/api/announcements/{out_id}", headers=_bearer(hr)).status_code == 404
        in_id = next(a["id"] for a in listed if a["title"] == "Parity ann in")
        assert client.delete(f"/api/announcements/{in_id}", headers=_bearer(hr)).status_code == 200

    def test_website_rejects_an_unknown_priority(self, client, seed_admin, db_engine, cleanup):
        with client.session_transaction() as sess:
            sess["admin_logged_in"] = True
            sess["admin_username"] = seed_admin["username"]
            sess["admin_role"] = "admin"
        resp = client.post("/announcements", data={"action": "add", "title": "Parity ann web", "content": "x",
                                                   "priority": "Whenever"}, follow_redirects=True)
        assert resp.status_code == 200
        assert _rows(db_engine, "Parity ann web") == []


# ── The monthly attendance Excel in the app ─────────────────────────────────
class TestMonthlyExport:
    def test_owner_gets_the_websites_workbook(self, client, seed_admin, seed_employee, db_engine):
        import datetime
        from openpyxl import load_workbook
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        today = datetime.date.today()
        resp = client.get(f"/api/attendance/monthly_report_export?year={today.year}&month={today.month}",
                          headers=_bearer(token))
        body = resp.get_json()
        assert resp.status_code == 200, body
        assert body["filename"] == f"attendance_{today.year}_{today.month:02d}.xlsx"
        ws = load_workbook(io.BytesIO(base64.b64decode(body["data"]))).active
        assert ws["A3"].value == "Emp ID" and ws["H3"].value == "Attendance %"
        ids = [ws.cell(row=r, column=1).value for r in range(4, ws.max_row + 1)]
        assert seed_employee["employee_id"] in ids
        cur = db_engine.cursor()
        cur.execute("SELECT 1 FROM audit_logs WHERE action='export_attendance_report' AND target_id=%s",
                    (f"{today.year}-{today.month:02d}",))
        assert cur.fetchone() is not None
        cur.close()

    def test_hr_gets_only_its_team(self, client, seed_hr_admin, seed_employee, seed_assigned_employee,
                                   role_access):
        import datetime
        from openpyxl import load_workbook
        role_access("hr", "attendance", "view")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        today = datetime.date.today()
        body = client.get(f"/api/attendance/monthly_report_export?year={today.year}&month={today.month}",
                          headers=_bearer(token)).get_json()
        ws = load_workbook(io.BytesIO(base64.b64decode(body["data"]))).active
        ids = [ws.cell(row=r, column=1).value for r in range(4, ws.max_row + 1)]
        assert "TST002" in ids and "TST001" not in ids

    def test_refusals(self, client, seed_admin, seed_hr_admin, role_access):
        role_access("hr", "attendance", "none")
        hr = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        assert client.get("/api/attendance/monthly_report_export", headers=_bearer(hr)).status_code == 403
        owner = _admin_token(client, seed_admin["username"], seed_admin["password"])
        bad = client.get("/api/attendance/monthly_report_export?year=2026&month=13", headers=_bearer(owner))
        assert bad.status_code == 400 and bad.get_json()["msg"].startswith("Validation error:")
