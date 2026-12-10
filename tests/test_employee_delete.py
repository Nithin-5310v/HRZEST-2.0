# -*- coding: utf-8 -*-
"""Deleting an employee leaves nothing under the ID (utils/employee_delete.py),
and scripts/report_employee_leftovers.py finds what older deletes left.

Before, Employees -> Delete removed the employee row, four tables and the
photo / QR files. Uploaded document files, offer letters, onboarding files,
punch evidence, sign-ins, an HR's admin login and other employees' manager
links stayed under the old ID, and new employees get the highest ID + 1, so
the next person added could be given that ID -- and all of it."""
import datetime
import os

import pytest

from tests.test_employees_coverage import _admin_session, _make_admin_token
from utils import employee_delete, privacy

EMP = "DELALL001"
OTHER = "DELALL002"


def _value(dtype, maxlen):
    if dtype in ("integer", "bigint", "smallint"):
        return 1
    if dtype in ("numeric", "double precision", "real"):
        return 1
    if dtype == "boolean":
        return False
    if dtype == "date":
        return datetime.date(2026, 1, 1)
    if dtype.startswith("timestamp"):
        return datetime.datetime(2026, 1, 1, 9, 0)
    if dtype.startswith("time"):
        return datetime.time(9, 0)
    if dtype == "text":
        return "hz2:x"          # encrypted-amount columns are text and must look encrypted
    return "x"[: maxlen or 1]


# Required columns whose CHECK takes only certain values.
_CHOICES = {"recipient_type": "employee", "owner_type": "employee", "priority": "Normal"}


def _fill(cur, table, key_col, emp_id, **values):
    """One row in `table` with key_col = emp_id; every other required column
    gets `values[col]`, an allowed choice, or a plain value of its type."""
    cur.execute("""
        SELECT column_name, data_type, character_maximum_length FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name = %s
          AND is_nullable = 'NO' AND column_default IS NULL AND column_name <> %s
    """, (table, key_col))
    row = {key_col: emp_id}
    for name, dtype, maxlen in cur.fetchall():
        row[name] = _CHOICES.get(name, _value(dtype, maxlen))
    row.update(values)
    cols = ", ".join(f'"{c}"' for c in row)
    cur.execute(f'INSERT INTO "{table}" ({cols}) VALUES ({", ".join(["%s"] * len(row))}) RETURNING *',  # nosec B608
                list(row.values()))


def _has(cur, table, col):
    cur.execute("SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() "
                "AND table_name = %s AND column_name = %s", (table, col))
    return cur.fetchone() is not None


def _count(cur, table, col, value):
    cur.execute(f'SELECT COUNT(*) FROM "{table}" WHERE "{col}"=%s', (value,))  # nosec B608 -- test constants
    return cur.fetchone()[0]


def _file(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"x")
    return str(path)


@pytest.fixture
def folders(tmp_path, monkeypatch):
    """private_uploads/ and the photo folder (UPLOAD_FOLDER) inside tmp_path."""
    from extensions import app
    from utils import storage
    monkeypatch.setattr(storage, "_APP_ROOT", str(tmp_path))
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER", str(tmp_path / "dataset"))
    return tmp_path


@pytest.fixture
def everything(db_engine, folders):
    """EMP with a row in every table delete_employee() clears, its files on
    disk, an HR login named by its ID, consent, an open privacy request, a
    salary payment, and OTHER reporting to it."""
    from utils.tenant_files import cursor_tenant
    cur = db_engine.cursor()
    tenant = cursor_tenant(cur)
    photos = folders / "dataset" / "tenants" / tenant
    files = {
        "face": _file(photos / f"{EMP}.jpg"),
        "checkin": _file(photos / "face_logs" / f"{EMP}_20260101_090000.jpg"),
        "qr": _file(folders / "private_uploads" / "qrcodes" / tenant / f"{EMP}.png"),
        "doc": _file(folders / "private_uploads" / "employee_documents" / EMP / "a_pan.pdf"),
        "task": _file(folders / "private_uploads" / "onboarding_docs" / EMP / "1" / "a_form.pdf"),
        "notice": _file(folders / "private_uploads" / "announcements" / "a_letter.pdf"),
    }
    cur.execute("INSERT INTO employees (employee_id, name, email, password, face_image, qr_code) "
                "VALUES (%s,'Old Person','old@test.local','x',%s,%s)", (EMP, files["face"], files["qr"]))
    cur.execute("INSERT INTO employees (employee_id, name, email, password, manager_id, assigned_hr_username) "
                "VALUES (%s,'Colleague','colleague@test.local','x',%s,%s)", (OTHER, EMP, EMP))
    for table, col in employee_delete.OWN_ROWS:
        if _has(cur, table, col):
            _fill(cur, table, col, EMP)
    cur.execute("UPDATE employee_documents SET stored_name=%s WHERE employee_id=%s", (files["doc"], EMP))
    cur.execute("UPDATE employee_onboarding_tasks SET document_path=%s WHERE employee_id=%s", (files["task"], EMP))
    cur.execute("INSERT INTO admin_users (username, password, role, is_active) VALUES (%s,'x','hr',1)", (EMP,))
    _fill(cur, "announcements", "target_employee_id", EMP, visibility="private",
          attachment_stored_ref=files["notice"])
    privacy.record_consent(cur, EMP, "biometric_attendance", "v1", True)
    cur.execute("INSERT INTO privacy_requests (employee_id, kind) VALUES (%s,'erasure')", (EMP,))
    _fill(cur, "salary_disbursement_runs", "status", "approved")
    cur.execute("SELECT MAX(id) FROM salary_disbursement_runs")
    _fill(cur, "salary_disbursement_items", "employee_id", EMP, run_id=cur.fetchone()[0], status="sent")
    cur.close()
    return files


def _assert_nothing_left(db_engine, files):
    cur = db_engine.cursor()
    for table, col in employee_delete.OWN_ROWS:
        if _has(cur, table, col):
            assert _count(cur, table, col, EMP) == 0, f"{table}.{col} still has a row under the deleted ID"
    assert _count(cur, "employees", "employee_id", EMP) == 0
    assert _count(cur, "admin_users", "username", EMP) == 0, "the HR login would pass to the next owner of the ID"
    assert _count(cur, "announcements", "target_employee_id", EMP) == 0
    cur.execute("SELECT manager_id, assigned_hr_username FROM employees WHERE employee_id=%s", (OTHER,))
    assert cur.fetchone() == (None, None)
    assert privacy.consent_state(cur, EMP, "biometric_attendance")["granted"] is False
    cur.execute("SELECT status FROM privacy_requests WHERE employee_id=%s", (EMP,))
    assert cur.fetchone()[0] == "completed"
    assert _count(cur, "salary_disbursement_items", "employee_id", EMP) == 1, "a salary payment is a record to keep"
    cur.close()
    left = [name for name, path in files.items() if os.path.exists(path)]
    assert left == [], f"files left on disk: {left}"


class TestDeleteLeavesNothing:

    def test_web_delete(self, client, seed_admin, db_engine, everything):
        _admin_session(client, seed_admin)
        rv = client.post(f"/delete_employee/{EMP}")
        assert rv.status_code == 302
        _assert_nothing_left(db_engine, everything)
        cur = db_engine.cursor()
        cur.execute("SELECT detail FROM audit_logs WHERE action='delete_employee' AND target_id=%s", (EMP,))
        assert "files" in cur.fetchone()[0]
        cur.close()

    def test_mobile_app_delete(self, client, seed_admin, db_engine, everything):
        token, cleanup = _make_admin_token(db_engine, identity=seed_admin["username"])
        try:
            rv = client.delete(f"/api/employees/{EMP}", headers={"Authorization": f"Bearer {token}"})
            assert rv.status_code == 200, rv.get_json()
        finally:
            cleanup()
        _assert_nothing_left(db_engine, everything)

    def test_an_administrator_login_is_never_removed_this_way(self, client, seed_admin, db_engine):
        cur = db_engine.cursor()
        cur.execute("INSERT INTO employees (employee_id, name, email, password) VALUES (%s,'Boss','b@t.local','x')",
                    (EMP,))
        cur.execute("INSERT INTO admin_users (username, password, role, is_active) VALUES (%s,'x','admin',1)", (EMP,))
        _admin_session(client, seed_admin)
        rv = client.post(f"/delete_employee/{EMP}", follow_redirects=True)
        assert b"Administrator login" in rv.data
        token, cleanup = _make_admin_token(db_engine, identity=seed_admin["username"])
        try:
            rv = client.delete(f"/api/employees/{EMP}", headers={"Authorization": f"Bearer {token}"})
            assert rv.status_code == 409
        finally:
            cleanup()
        assert _count(cur, "employees", "employee_id", EMP) == 1
        assert _count(cur, "admin_users", "username", EMP) == 1
        cur.close()

    def test_an_id_that_is_not_a_file_name(self, db_engine, folders):
        """MAG/007 has no photo file of its own; deleting it must not fail."""
        cur = db_engine.cursor()
        cur.execute("INSERT INTO employees (employee_id, name, email, password) "
                    "VALUES ('MAG/007','Slash','s@t.local','x')")
        result = employee_delete.delete_employee(cur, "MAG/007")
        assert result is not None and _count(cur, "employees", "employee_id", "MAG/007") == 0
        cur.close()


def test_remove_files_stays_inside_the_upload_folders(folders):
    from extensions import app
    inside = _file(folders / "private_uploads" / "employee_documents" / "X1" / "a.pdf")
    photo = _file(folders / "dataset" / "tenants" / "public" / "X1.jpg")
    outside = _file(folders / "elsewhere" / "app.py")
    with app.app_context():
        assert employee_delete.remove_files([inside, photo, outside, outside, ""]) == 2
    assert os.path.exists(outside) and not os.path.exists(inside) and not os.path.exists(photo)


# ── scripts/report_employee_leftovers.py ─────────────────────────────────────

def test_report_finds_what_old_deletes_left(db_engine):
    from scripts import report_employee_leftovers as report
    cur = db_engine.cursor()
    # an old delete left this person's punch evidence behind (no foreign key there)
    _fill(cur, "punch_evidence", "employee_id", "GONE001")
    # a role login named after an employee that is gone
    cur.execute("INSERT INTO admin_users (username, password, role, is_active) VALUES ('ZQ9001','x','hr',1)")
    # an ID deleted and given to someone new: the older row is the previous person's
    cur.execute("INSERT INTO employees (employee_id, name, email, password) VALUES ('REUSE001','New','n@t.local','x')")
    _fill(cur, "punch_evidence", "employee_id", "REUSE001", created_at=datetime.datetime(2020, 1, 1))
    cur.execute("INSERT INTO audit_logs (actor, action, target_table, target_id, detail) "
                "VALUES ('admin','delete_employee','employees','REUSE001','Employee REUSE001 permanently deleted')")
    out = report.scan_company(cur)
    cur.close()
    assert out["rows"]["punch_evidence.employee_id"] == {"GONE001": 1}
    assert out["role_logins"] == ["ZQ9001"]
    assert out["reused"]["REUSE001"][1] == {"punch_evidence": 1}
    assert "REUSE001" in out["employees"]


def test_report_counts_files_no_row_points_to(tmp_path):
    from scripts import report_employee_leftovers as report
    root = tmp_path / "private_uploads"
    kept = _file(root / "employee_documents" / "E1" / "a.pdf")
    _file(root / "employee_documents" / "GONE" / "b.pdf")
    _file(root / "qrcodes" / "public" / "GONE.png")
    refs = {report.private_key(kept)}
    assert report.leftover_private_files(str(root), refs) == {"employee_documents": 1, "qrcodes": 1}
    photos = tmp_path / "dataset" / "tenants" / "public"
    _file(photos / "E1.jpg")
    _file(photos / "GONE.jpg")
    _file(photos / "face_logs" / "E1_1.jpg")
    _file(photos / "face_logs" / "GONE_1.jpg")
    assert report.leftover_photos(str(photos), {"E1"}) == (1, 1)
