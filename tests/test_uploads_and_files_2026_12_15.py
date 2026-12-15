"""Security review 2026-12-15: uploads and files.

  - An .xlsx upload is a zip: one that unpacks into far more than an import
    sheet holds is refused before openpyxl reads it, and a sheet is read in a
    bounded rectangle (attendance, employee and performance imports).
  - A ClamAV answer other than OK (ERROR: too big, couldn't unpack) is not a
    clean file.
  - Face photos sent for matching are scaled down before face detection.
  - An HR or manager login can't swap its own check-in photo from the
    self-service profile, as on the admin-side photo routes.
  - Announcements: posting and deleting need edit access; a private
    attachment opens for the employee it is addressed to or a role with
    Announcements access, not for any admin-side login.
  - Adding an employee under an ID that is taken leaves that employee's
    check-in photo alone.
"""
import io
import os
import zipfile

import openpyxl
import pytest
from PIL import Image
from werkzeug.datastructures import FileStorage

import utils.face_utils as face_utils
import utils.helpers as helpers
from tests.conftest import patch_helpers  # noqa: E402
from tests.test_admin_views_routes import _admin_session
from utils import xlsx_upload


def _xlsx(rows, title="Sheet"):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = title
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _padded(xlsx_bytes, unpacked_size, part="xl/padding.xml"):
    """The workbook with one more part of `unpacked_size` zero bytes -- a few
    kilobytes zipped, the shape of a zip bomb."""
    src = zipfile.ZipFile(io.BytesIO(xlsx_bytes))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            if item.filename != part:
                dst.writestr(item, src.read(item.filename))
        dst.writestr(part, b"\0" * unpacked_size)
    return out.getvalue()


def _jpeg(size, color=(40, 90, 160)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG")
    return buf.getvalue()


@pytest.fixture
def admin_login(client, db_engine):
    """Signs the client in as an admin-side account with `role`; the account
    row is made for the test (the session guard checks it exists)."""
    made = []

    def _login(username, role):
        cur = db_engine.cursor()
        cur.execute("INSERT INTO admin_users (username, password, role, is_active) VALUES (%s,'x',%s,1) "
                    "ON CONFLICT (username) DO UPDATE SET role=EXCLUDED.role", (username, role))
        cur.close()
        made.append(username)
        with client.session_transaction() as sess:
            sess.clear()
        _admin_session(client, username, role=role)
    yield _login
    cur = db_engine.cursor()
    cur.execute("DELETE FROM admin_users WHERE username = ANY(%s)", (made,))
    cur.close()


@pytest.fixture
def small_limits(monkeypatch):
    monkeypatch.setattr(xlsx_upload, "MAX_UNZIPPED_BYTES", 1_000_000)
    monkeypatch.setattr(xlsx_upload, "MAX_SHARED_STRINGS_BYTES", 200_000)


# ── .xlsx uploads ────────────────────────────────────────────────────────────

class TestSpreadsheetUploads:
    def test_an_ordinary_sheet_opens(self):
        wb = xlsx_upload.open_uploaded_xlsx(_xlsx([["Employee ID", "Name"], ["E1", "Asha"]]))
        rows = list(xlsx_upload.sheet_rows(wb.worksheets[0], 10, max_columns=3))
        assert rows == [("Employee ID", "Name", None), ("E1", "Asha", None)]

    def test_a_sheet_that_unpacks_past_the_limit_is_refused_unopened(self, small_limits, monkeypatch):
        def _must_not_open(*a, **k):
            raise AssertionError("openpyxl was handed the file")
        monkeypatch.setattr("openpyxl.load_workbook", _must_not_open)
        data = _padded(_xlsx([["a"]]), 2_000_000)
        assert len(data) < 50_000
        with pytest.raises(xlsx_upload.WorkbookTooLarge):
            xlsx_upload.open_uploaded_xlsx(data)

    def test_shared_strings_have_their_own_limit(self, small_limits):
        data = _padded(_xlsx([["a"]]), 300_000, part="xl/sharedStrings.xml")
        with pytest.raises(xlsx_upload.WorkbookTooLarge):
            xlsx_upload.open_uploaded_xlsx(data)

    def test_a_sheet_is_read_no_wider_and_no_longer_than_asked(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.cell(row=1, column=1, value="Employee ID")
        ws.cell(row=1, column=16000, value="far right")
        ws.cell(row=900000, column=1, value="far down")
        buf = io.BytesIO()
        wb.save(buf)
        rows = list(xlsx_upload.sheet_rows(xlsx_upload.open_uploaded_xlsx(buf.getvalue()).worksheets[0], 5))
        assert len(rows) == 6 and {len(r) for r in rows} == {xlsx_upload.MAX_COLUMNS}

    def test_attendance_import_refuses_it(self, client, seed_admin, small_limits):
        _admin_session(client, seed_admin["username"])
        data = _padded(_xlsx([["Employee ID", "Name", "1"]]), 2_000_000)
        res = client.post("/api/attendance/import/preview", content_type="multipart/form-data",
                          data={"month": "2026-11", "file": (io.BytesIO(data), "att.xlsx")})
        assert res.status_code == 400 and res.get_json()["msg"].startswith("File too large once unpacked")

    def test_employee_import_refuses_it(self, client, seed_admin, small_limits):
        _admin_session(client, seed_admin["username"])
        data = _padded(_xlsx([["Full Name *"]]), 2_000_000)
        res = client.post("/api/employees/import/preview", content_type="multipart/form-data",
                          data={"file": (io.BytesIO(data), "people.xlsx")})
        assert "unpacked" in res.get_json()["msg"]

    def test_performance_import_refuses_it(self, client, seed_admin, small_limits):
        _admin_session(client, seed_admin["username"])
        data = _padded(_xlsx([["employee_id", "kpi_title"]]), 2_000_000)
        resp = client.post("/performance_import", content_type="multipart/form-data", data={
            "quarter": "1", "year": "2026", "excel_file": (io.BytesIO(data), "kpis.xlsx")})
        assert resp.status_code == 302
        with client.session_transaction() as sess:
            assert any("unpacked" in msg for _cat, msg in sess.get("_flashes", []))

    def test_performance_import_refuses_a_sheet_over_the_row_limit(self, client, seed_admin, monkeypatch):
        import blueprints.performance as performance
        monkeypatch.setattr(performance, "_PERF_IMPORT_MAX_ROWS", 3)
        _admin_session(client, seed_admin["username"])
        data = _xlsx([["employee_id", "kpi_title"]] + [[f"E{i}", "k"] for i in range(5)])
        client.post("/performance_import", content_type="multipart/form-data", data={
            "quarter": "1", "year": "2026", "excel_file": (io.BytesIO(data), "kpis.xlsx")})
        with client.session_transaction() as sess:
            assert any(msg.startswith("Too many rows") for _cat, msg in sess.get("_flashes", []))


# ── ClamAV ───────────────────────────────────────────────────────────────────

class TestMalwareScanAnswer:
    @pytest.mark.parametrize("answer", [("ERROR", "INSTREAM size limit exceeded"), None])
    def test_a_scan_that_did_not_finish_is_not_clean(self, monkeypatch, answer):
        patch_helpers(monkeypatch, "_MALWARE_SCAN_ENABLED", True)
        patch_helpers(monkeypatch, "_clamav_available", True)

        class _FakeSocket:
            def __init__(self, **kw):
                pass

            def instream(self, stream):
                return {"stream": answer} if answer else {}

        patch_helpers(monkeypatch, "_clamd_lib", type("m", (), {"ClamdNetworkSocket": _FakeSocket}))
        upload = FileStorage(stream=io.BytesIO(b"%PDF-1.4"), filename="x.pdf")
        monkeypatch.setenv("APP_ENV", "production")
        clean, err = helpers._scan_for_malware(upload)
        assert clean is False and "couldn't be checked" in err
        monkeypatch.setenv("APP_ENV", "development")
        assert helpers._scan_for_malware(upload)[0] is True


# ── face photos ──────────────────────────────────────────────────────────────

class TestFacePhotos:
    def test_a_large_photo_is_scaled_down_for_matching(self):
        img = face_utils.face_photo_image(_jpeg((3000, 2000)))
        assert max(img.size) <= face_utils.DETECTION_MAX_SIDE and img.mode == "RGB"
        assert face_utils.face_photo_image(io.BytesIO(_jpeg((300, 200)))).size == (300, 200)

    def test_a_photo_past_the_pixel_limit_is_refused_before_decoding(self, monkeypatch):
        monkeypatch.setattr(face_utils, "FACE_PHOTO_MAX_PIXELS", 10_000)
        with pytest.raises(ValueError):
            face_utils.face_photo_image(_jpeg((200, 200)))

    def test_the_kiosk_face_check_keeps_the_small_copy(self, tmp_path, monkeypatch):
        from utils.storage import open_image, save_image
        registered = str(tmp_path / "registered.jpg")
        save_image(Image.new("RGB", (240, 240)), registered)
        monkeypatch.setattr(face_utils, "_face_recognition_available", True)
        monkeypatch.setattr(face_utils, "_get_known_face_encoding", lambda *_a: "enc")
        monkeypatch.setattr(face_utils.face_recognition, "load_image_file", lambda f: "img")
        monkeypatch.setattr(face_utils.face_recognition, "face_encodings", lambda img: ["enc"])
        monkeypatch.setattr(face_utils.face_recognition, "compare_faces", lambda known, enc, tolerance: [True])
        photo = FileStorage(stream=io.BytesIO(_jpeg((4000, 3000))), filename="kiosk.jpg")
        ok, err = face_utils.verify_uploaded_face("E1", registered, photo, str(tmp_path / "logs"))
        assert ok, err
        [saved] = os.listdir(tmp_path / "logs")
        assert max(open_image(str(tmp_path / "logs" / saved)).size) <= face_utils.DETECTION_MAX_SIDE

    def test_a_role_holder_cannot_replace_their_own_check_in_photo_here(
            self, client, seed_employee, db_engine, admin_login):
        emp_id = seed_employee["employee_id"]
        cur = db_engine.cursor()
        cur.execute("UPDATE employees SET face_image='kept.jpg' WHERE employee_id=%s", (emp_id,))
        admin_login(emp_id, "hr")
        resp = client.post("/update_my_photo", content_type="multipart/form-data",
                           data={"photo": (io.BytesIO(_jpeg((240, 240))), "me.jpg", "image/jpeg")})
        assert resp.status_code == 302 and "photo_error=own_record" in resp.headers["Location"]
        cur.execute("SELECT face_image FROM employees WHERE employee_id=%s", (emp_id,))
        assert cur.fetchone()[0] == "kept.jpg"
        cur.close()


# ── announcements ────────────────────────────────────────────────────────────

def _role(db_engine, role_key, access):
    cur = db_engine.cursor()
    cur.execute("INSERT INTO roles (role_key, display_name, base_type, is_system) VALUES (%s,%s,'custom',FALSE) "
                "ON CONFLICT (role_key) DO NOTHING", (role_key, role_key.title()))
    cur.execute("INSERT INTO role_permissions (role_key, module, access) VALUES (%s,'announcements',%s) "
                "ON CONFLICT (role_key, module) DO UPDATE SET access=EXCLUDED.access", (role_key, access))
    cur.close()


def _announcement(db_engine, title, visibility="public", target=None, ref=None):
    cur = db_engine.cursor()
    cur.execute("INSERT INTO announcements (title, content, visibility, target_employee_id, "
                "attachment_original_name, attachment_stored_ref) VALUES (%s,'c',%s,%s,%s,%s) RETURNING id",
                (title, visibility, target, "letter.pdf" if ref else None, ref))
    aid = cur.fetchone()[0]
    cur.close()
    return aid


def _exists(db_engine, aid):
    cur = db_engine.cursor()
    cur.execute("SELECT 1 FROM announcements WHERE id=%s", (aid,))
    found = cur.fetchone() is not None
    cur.close()
    return found


class TestAnnouncements:
    @pytest.fixture(autouse=True)
    def _cleanup(self, db_engine):
        yield
        cur = db_engine.cursor()
        cur.execute("DELETE FROM announcements WHERE title LIKE 'rev1215 %%'")
        cur.execute("DELETE FROM notifications WHERE title LIKE '%%rev1215 %%'")
        cur.close()

    def test_a_view_only_role_reads_but_cannot_post_or_delete(self, client, db_engine, admin_login):
        _role(db_engine, "ann_reader", "view")
        admin_login("ANNR01", "ann_reader")
        assert client.get("/announcements").status_code == 200
        client.post("/announcements", data={"action": "add", "visibility": "public",
                                            "title": "rev1215 posted", "content": "x"})
        cur = db_engine.cursor()
        cur.execute("SELECT 1 FROM announcements WHERE title='rev1215 posted'")
        assert cur.fetchone() is None
        cur.close()
        aid = _announcement(db_engine, "rev1215 keep")
        client.post("/announcements", data={"action": "delete", "ann_id": str(aid)})
        assert _exists(db_engine, aid)

    def test_an_editor_role_still_posts(self, client, db_engine, admin_login):
        _role(db_engine, "ann_editor", "edit")
        admin_login("ANNE01", "ann_editor")
        client.post("/announcements", data={"action": "add", "visibility": "public",
                                            "title": "rev1215 by editor", "content": "x"})
        cur = db_engine.cursor()
        cur.execute("SELECT 1 FROM announcements WHERE title='rev1215 by editor'")
        assert cur.fetchone() is not None
        cur.close()

    def test_a_malformed_id_is_a_bad_request(self, client, seed_admin):
        _admin_session(client, seed_admin["username"])
        assert client.post("/announcements", data={"action": "delete", "ann_id": "x"}).status_code == 400

    def test_a_private_attachment_is_for_its_employee_or_announcements_roles(self, client, db_engine,
                                                                             seed_employee, seed_admin,
                                                                             admin_login):
        # The file isn't there, so an allowed request ends at "missing" (302), a refused one at 403.
        aid = _announcement(db_engine, "rev1215 private", "private", "TST002", ref="/nonexistent/letter.pdf")
        _role(db_engine, "no_ann", "none")

        admin_login("OTHER01", "no_ann")
        assert client.get(f"/download_announcement/{aid}").status_code == 403

        with client.session_transaction() as sess:
            sess.clear()
            sess["employee_id"] = seed_employee["employee_id"]
            sess["role"] = "employee"
        assert client.get(f"/download_announcement/{aid}").status_code == 403

        admin_login("TST002", "no_ann")      # the HR login it is addressed to
        assert client.get(f"/download_announcement/{aid}").status_code == 302

        with client.session_transaction() as sess:
            sess.clear()
        _admin_session(client, seed_admin["username"])
        assert client.get(f"/download_announcement/{aid}").status_code == 302


# ── adding an employee ───────────────────────────────────────────────────────

class TestAddEmployeePhoto:
    def test_an_id_that_is_taken_keeps_its_owners_photo(self, client, seed_admin, db_engine, monkeypatch):
        from extensions import app as flask_app
        from utils.storage import read_file, save_upload
        from utils.tenant_files import face_photo_path
        monkeypatch.setattr(face_utils.face_recognition, "load_image_file", lambda p: "img")
        monkeypatch.setattr(face_utils.face_recognition, "face_encodings", lambda img: ["enc"])
        owner_photo = _jpeg((240, 240), color=(200, 10, 10))
        with flask_app.test_request_context():
            path = face_photo_path("PHOTOKEEP", "public")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        save_upload(FileStorage(stream=io.BytesIO(owner_photo), filename="o.jpg"), path)
        cur = db_engine.cursor()
        cur.execute("INSERT INTO employees (employee_id, name, password, face_image) VALUES "
                    "('PHOTOKEEP','Photo Owner','x',%s)", (path,))
        new_ids = []
        try:
            _admin_session(client, seed_admin["username"])
            client.post("/add_employee_page", data={
                "name": "Second Person", "emp_id": "PHOTOKEEP",
                "face": (io.BytesIO(_jpeg((240, 240), color=(10, 200, 10))), "f.jpg"),
            })
            assert read_file(path) == owner_photo
            cur.execute("SELECT employee_id, face_image FROM employees WHERE name='Second Person'")
            rows = cur.fetchall()
            new_ids = [r[0] for r in rows]
            assert len(rows) == 1 and rows[0][0] != "PHOTOKEEP"
            assert rows[0][1] and rows[0][1] != path and os.path.exists(rows[0][1])
        finally:
            for emp_id in ["PHOTOKEEP"] + new_ids:
                with flask_app.test_request_context():
                    p = face_photo_path(emp_id, "public")
                if os.path.exists(p):
                    os.remove(p)
                cur.execute("DELETE FROM employees WHERE employee_id=%s", (emp_id,))
            cur.close()
