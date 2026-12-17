"""The app's document admin works like the website's: Roles & Access
decides (Employees view lists and downloads, Employees edit uploads,
deletes and verifies), the caller's team only, downloads are recorded, the
expiring report and ID / address proof verification share the website's
code (documents._store_verification_document / _decide_verification)."""
import base64
import io

import pytest

from tests.test_documents_api import FAKE_PDF, private_root  # noqa: F401 -- fixture reuse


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
def docs_cleanup(db_engine):
    yield
    cur = db_engine.cursor()
    cur.execute("DELETE FROM employee_documents WHERE employee_id IN ('TST001', 'TST002')")
    cur.execute("UPDATE employees SET doc_verification_notified_at=NULL WHERE employee_id IN ('TST001', 'TST002')")
    db_engine.commit()
    cur.close()


def _upload_verification(client, token, emp_id, kind):
    return client.post("/api/documents/verification", headers=_bearer(token), content_type="multipart/form-data",
                       data={"employee_id": emp_id, "doc_kind": kind,
                             "document": (io.BytesIO(FAKE_PDF), f"{kind}.pdf")})


def _doc_ids(db_engine, emp_id, kind=None):
    cur = db_engine.cursor()
    if kind:
        cur.execute("SELECT id, verification_status FROM employee_documents WHERE employee_id=%s AND doc_kind=%s",
                    (emp_id, kind))
    else:
        cur.execute("SELECT id FROM employee_documents WHERE employee_id=%s", (emp_id,))
    rows = cur.fetchall()
    cur.close()
    return rows


class TestRolesAndAccess:
    def test_no_employees_access_is_refused(self, client, seed_hr_admin, role_access):
        role_access("hr", "employees", "none")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        for path in ("/api/documents", "/api/documents/expiring", "/api/documents/1/file"):
            assert client.get(path, headers=_bearer(token)).status_code == 403, path

    def test_view_access_lists_but_cannot_change(self, client, seed_hr_admin, seed_assigned_employee,
                                                 role_access, private_root, docs_cleanup):  # noqa: F811
        role_access("hr", "employees", "view")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        assert client.get("/api/documents", headers=_bearer(token)).status_code == 200
        assert _upload_verification(client, token, "TST002", "id_proof").status_code == 403
        assert client.delete("/api/documents/1", headers=_bearer(token)).status_code == 403
        assert client.post("/api/documents/1/verify", json={"action": "approve"},
                           headers=_bearer(token)).status_code == 403


class TestVerificationInTheApp:
    def test_upload_list_approve_and_reject(self, client, seed_admin, seed_employee, db_engine,
                                            private_root, docs_cleanup, mocker):  # noqa: F811
        told = mocker.patch("blueprints.documents._notify_admin_employee_verified")
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        assert _upload_verification(client, token, "TST001", "id_proof").status_code == 200
        assert _upload_verification(client, token, "TST001", "address_proof").status_code == 200
        listed = client.get("/api/documents?emp_id=TST001", headers=_bearer(token)).get_json()
        assert {d["doc_kind"] for d in listed["documents"]} == {"id_proof", "address_proof"}
        assert {d["verification_status"] for d in listed["documents"]} == {"pending"}
        assert [k["kind"] for k in listed["verification_kinds"]] == ["id_proof", "address_proof"]

        [(id_doc, _)] = _doc_ids(db_engine, "TST001", "id_proof")
        [(addr_doc, _)] = _doc_ids(db_engine, "TST001", "address_proof")
        no_reason = client.post(f"/api/documents/{addr_doc}/verify", json={"action": "reject"},
                                headers=_bearer(token))
        assert no_reason.status_code == 400 and no_reason.get_json()["msg"].startswith("Validation error:")
        assert client.post(f"/api/documents/{id_doc}/verify", json={"action": "approve"},
                           headers=_bearer(token)).status_code == 200
        assert told.call_count == 0               # one kind still pending
        assert client.post(f"/api/documents/{addr_doc}/verify", json={"action": "approve"},
                           headers=_bearer(token)).status_code == 200
        assert told.call_count == 1               # every required kind approved: the admins are told once
        assert _doc_ids(db_engine, "TST001", "address_proof")[0][1] == "approved"

    def test_bad_kind_and_outside_the_team(self, client, seed_hr_admin, seed_employee, seed_assigned_employee,
                                           role_access, private_root, docs_cleanup, db_engine):  # noqa: F811
        role_access("hr", "employees", "edit")
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        bad = _upload_verification(client, token, "TST002", "passport")
        assert bad.status_code == 400 and bad.get_json()["msg"].startswith("Validation error:")
        assert _upload_verification(client, token, "TST001", "id_proof").status_code == 404
        cur = db_engine.cursor()
        cur.execute("INSERT INTO employee_documents (employee_id, doc_type, original_name, stored_name, "
                    "uploaded_by, doc_kind, verification_status) VALUES ('TST001', 'ID Proof', 'id.pdf', "
                    "'/nonexistent', 'admin', 'id_proof', 'pending') RETURNING id")
        outside = cur.fetchone()[0]
        db_engine.commit()
        cur.close()
        assert client.post(f"/api/documents/{outside}/verify", json={"action": "approve"},
                           headers=_bearer(token)).status_code == 404


class TestDownloadAndExpiring:
    def test_download_is_the_file_and_is_recorded(self, client, seed_admin, seed_employee, db_engine,
                                                  private_root, docs_cleanup):  # noqa: F811
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        assert _upload_verification(client, token, "TST001", "id_proof").status_code == 200
        [(did, _)] = _doc_ids(db_engine, "TST001", "id_proof")
        resp = client.get(f"/api/documents/{did}/file", headers=_bearer(token))
        body = resp.get_json()
        assert resp.status_code == 200, body
        assert base64.b64decode(body["data"]) == FAKE_PDF
        assert body["filename"] == "id_proof.pdf" and body["mime"] == "application/pdf"
        cur = db_engine.cursor()
        cur.execute("SELECT 1 FROM audit_logs WHERE action='download_employee_document' AND target_id=%s",
                    (str(did),))
        assert cur.fetchone() is not None
        cur.close()

    def test_download_outside_the_team(self, client, seed_hr_admin, seed_employee, role_access, db_engine,
                                       docs_cleanup):
        role_access("hr", "employees", "view")
        cur = db_engine.cursor()
        cur.execute("INSERT INTO employee_documents (employee_id, doc_type, original_name, stored_name, uploaded_by) "
                    "VALUES ('TST001', 'Offer', 'o.pdf', '/nonexistent', 'admin') RETURNING id")
        did = cur.fetchone()[0]
        db_engine.commit()
        cur.close()
        token = _admin_token(client, seed_hr_admin["username"], seed_hr_admin["password"])
        assert client.get(f"/api/documents/{did}/file", headers=_bearer(token)).status_code == 404

    def test_expiring_report(self, client, seed_admin, seed_employee, db_engine, docs_cleanup):
        import datetime
        soon = datetime.date.today() + datetime.timedelta(days=5)
        cur = db_engine.cursor()
        cur.execute("INSERT INTO employee_documents (employee_id, doc_type, original_name, stored_name, uploaded_by, "
                    "expiry_date) VALUES ('TST001', 'Visa', 'v.pdf', '/nonexistent', 'admin', %s)", (soon,))
        db_engine.commit()
        cur.close()
        token = _admin_token(client, seed_admin["username"], seed_admin["password"])
        body = client.get("/api/documents/expiring?days=30", headers=_bearer(token)).get_json()
        assert body["ok"] and body["days"] == 30
        visa = next(d for d in body["expiring"] if d["doc_type"] == "Visa")
        assert visa["expiry_date"] == soon.isoformat() and visa["days_left"] == 5
