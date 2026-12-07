"""Settings -> Roles & Access decides what a role-holder can do on every
admin route, not only on the ones that already checked it (security review
2026-11-27): a role without the module is refused, a role with it gets in,
and nobody below the owner changes their own pay-affecting records.
tests/test_route_module_access.py checks that every route has a check."""
import pytest

from extensions import app as flask_app

NONE_ROLE = "rbac_t_none"   # Announcements only
EDIT_ROLE = "rbac_t_edit"   # Attendance, Leaves, Performance, Employees: edit
ME = "RBT001"               # the EDIT_ROLE holder's own employee record
OTHER = "RBT002"
OUTSIDER = "RBT009"         # the NONE_ROLE holder
JSON = {"Accept": "application/json"}


def _role(cur, role_key, modules):
    cur.execute("INSERT INTO roles (role_key, display_name, base_type) VALUES (%s,%s,'custom') "
                "ON CONFLICT (role_key) DO NOTHING", (role_key, role_key))
    for module, access in modules.items():
        cur.execute("INSERT INTO role_permissions (role_key, module, access) VALUES (%s,%s,%s) "
                    "ON CONFLICT (role_key, module) DO UPDATE SET access=EXCLUDED.access",
                    (role_key, module, access))


@pytest.fixture
def people(db_engine):
    cur = db_engine.cursor()
    for emp_id in (ME, OTHER, OUTSIDER):
        cur.execute("INSERT INTO employees (employee_id, name, password, force_pin_change, is_active) "
                    "VALUES (%s,%s,'x',0,1)", (emp_id, f"Rbac Person {emp_id}"))
    _role(cur, NONE_ROLE, {"announcements": "edit"})
    _role(cur, EDIT_ROLE, {m: "edit" for m in ("attendance", "leaves", "performance", "employees")})
    for username, role in ((ME, EDIT_ROLE), (OUTSIDER, NONE_ROLE)):
        cur.execute("INSERT INTO admin_users (username, password, role, is_active) VALUES (%s,'x',%s,1)",
                    (username, role))
    db_engine.commit()
    yield cur
    cur.close()


def _sign_in(client, username, role):
    with client.session_transaction() as sess:
        sess.clear()
        sess["admin_logged_in"] = True
        sess["admin_username"] = username
        sess["admin_role"] = role
        sess["admin_base_type"] = "custom"


def _flashes(client):
    with client.session_transaction() as sess:
        return [msg for _cat, msg in sess.get("_flashes", [])]


# ── A role without the module is refused ─────────────────────────────────────

@pytest.mark.parametrize("method,path,data", [
    ("get", "/shifts", None),
    ("post", "/add_shift", {"shift_name": "Night", "start_time": "22:00", "end_time": "06:00"}),
    ("get", "/leave_balance", None),
    ("post", "/set_leave_balance", {"employee_id": OTHER, "leave_type_id": "1", "total_days": "99"}),
    ("get", "/bulk_mark_attendance", None),
    ("get", "/admin_payslips", None),
    ("get", f"/employee_detail/{OTHER}", None),
    ("get", f"/admin_view_id_card/{OTHER}", None),
    ("get", "/api/admin/expiring_documents", None),
    ("post", "/onboarding_template_save", {"name": "T"}),
    ("get", "/performance_export", None),
    ("post", "/performance_add_kpi", {"employee_id": OTHER, "quarter": "1", "year": "2026", "kpi_title": "K"}),
    # Owner-only settings and billing
    ("get", "/settings/seats", None),
    ("get", "/settings/company_details", None),
    ("post", "/compoff_settings", {"min_ot_minutes": "1", "minutes_per_day": "1"}),
    ("post", "/api/auto_debit/cancel", {}),
])
def test_role_without_the_module_is_refused(client, people, method, path, data):
    _sign_in(client, OUTSIDER, NONE_ROLE)
    resp = getattr(client, method)(path, data=data, headers=JSON)
    assert resp.status_code == 403, (path, resp.status_code)


def test_refused_leave_balance_writes_nothing(client, people):
    _sign_in(client, OUTSIDER, NONE_ROLE)
    people.execute("SELECT id FROM leave_types ORDER BY id LIMIT 1")
    lt_id = people.fetchone()[0]
    client.post("/set_leave_balance", data={"employee_id": OTHER, "leave_type_id": str(lt_id), "total_days": "99"})
    people.execute("SELECT 1 FROM leave_balances WHERE employee_id=%s AND total_days=99", (OTHER,))
    assert people.fetchone() is None


def test_role_with_the_module_gets_in(client, people):
    _sign_in(client, ME, EDIT_ROLE)
    for path in ("/leave_balance", "/bulk_mark_attendance", f"/employee_detail/{OTHER}", "/leave_calendar"):
        assert client.get(path).status_code == 200, path
    # /shifts only forwards to the Shifts tab once the module check passes.
    assert client.get("/shifts").headers["Location"].endswith("/settings?tab=shifts")


def test_other_peoples_documents_need_the_employees_module(client, people):
    people.execute("INSERT INTO employee_documents (employee_id, doc_type, original_name, stored_name) "
                   "VALUES (%s,'ID','id.pdf','missing-file') RETURNING id", (OTHER,))
    did = people.fetchone()[0]
    _sign_in(client, OUTSIDER, NONE_ROLE)
    client.get(f"/download_document/{did}")
    assert "Document not found." in _flashes(client)
    # With the module it gets as far as the (absent) file.
    _sign_in(client, ME, EDIT_ROLE)
    client.get(f"/download_document/{did}")
    assert "Document file is missing or unreadable." in _flashes(client)


def test_search_finds_only_what_the_role_may_see(client, people):
    _sign_in(client, OUTSIDER, NONE_ROLE)
    found = client.get("/api/admin/search?q=Rbac Person").get_json()["results"]
    assert [r for r in found if r["type"] == "employee"] == []
    _sign_in(client, ME, EDIT_ROLE)
    found = client.get("/api/admin/search?q=Rbac Person").get_json()["results"]
    assert {r["sub"].split(" ")[0] for r in found if r["type"] == "employee"} >= {ME, OTHER}


# ── Nobody below the owner changes their own pay-affecting records ───────────

def test_leave_balance_self_edit_refused(client, people):
    people.execute("SELECT id FROM leave_types ORDER BY id LIMIT 1")
    lt_id = people.fetchone()[0]
    _sign_in(client, ME, EDIT_ROLE)
    for emp_id in (ME, OTHER):
        client.post("/set_leave_balance", data={"employee_id": emp_id, "leave_type_id": str(lt_id),
                                                "total_days": "42", "year": "2026"})
    people.execute("SELECT employee_id FROM leave_balances WHERE total_days=42 AND employee_id IN (%s,%s)",
                   (ME, OTHER))
    assert [r[0] for r in people.fetchall()] == [OTHER]


def test_bulk_mark_skips_own_attendance(client, people):
    _sign_in(client, ME, EDIT_ROLE)
    client.post("/bulk_mark_attendance", data={"date": "2026-11-02", f"att_{ME}": "Full Day",
                                               f"att_{OTHER}": "Full Day"})
    people.execute("SELECT employee_id FROM attendance WHERE date='2026-11-02' AND employee_id IN (%s,%s)",
                   (ME, OTHER))
    assert [r[0] for r in people.fetchall()] == [OTHER]


def test_own_kpis_refused_for_custom_roles(client, people):
    _sign_in(client, ME, EDIT_ROLE)
    for emp_id in (ME, OTHER):
        client.post("/performance_add_kpi", data={"employee_id": emp_id, "quarter": "1", "year": "2026",
                                                  "kpi_title": "Self-rated"})
    people.execute("SELECT r.employee_id FROM performance_kpis k JOIN performance_reviews r ON r.id=k.review_id "
                   "WHERE k.kpi_title='Self-rated'")
    assert [r[0] for r in people.fetchall()] == [OTHER]


def test_own_record_rule():
    from flask import session, g
    from utils.helpers import own_record_denied
    with flask_app.test_request_context("/"):
        session.update(admin_logged_in=True, admin_username=ME, admin_role=EDIT_ROLE)
        assert own_record_denied(ME) and own_record_denied(ME.lower())
        assert not own_record_denied(OTHER)
        session["admin_role"] = "admin"
        assert not own_record_denied(ME)  # the owner may edit their linked profile
    with flask_app.test_request_context("/"):
        g.api_user, g._api_user_role = ME, "hr"  # an app token
        assert own_record_denied(ME) and not own_record_denied(OTHER)


# ── HR: the HR dashboard and the app follow the HR role's grid too ───────────

def test_hr_dashboard_follows_the_hr_grid(client, db_engine, seed_hr_admin):
    with client.session_transaction() as sess:
        sess.update(admin_logged_in=True, admin_username=seed_hr_admin["username"], admin_role="hr",
                    admin_base_type="hr")
    assert client.get("/api/hr_dashboard/onboarding", headers=JSON).status_code == 200
    cur = db_engine.cursor()
    _role(cur, "hr", {"onboarding": "none"})  # the owner takes Onboarding away from HR
    db_engine.commit()
    cur.close()
    assert client.get("/api/hr_dashboard/onboarding", headers=JSON).status_code == 403
    page = client.get("/hr_dashboard").data
    assert b'id="hrtab-onboarding"' not in page and b'id="hrtab-leave"' in page
    # Payroll and Reports stay: HR sees its own team's pay there by design
    # (tests/test_hr_dashboard.py's TestHrDashboardPayroll).
    assert b'id="hrtab-payroll"' in page and b'id="hrtab-reports"' in page


def test_app_token_follows_the_hr_grid(client, db_engine, seed_hr_admin, people):
    token = client.post("/api/login", json=seed_hr_admin).get_json()["token"]
    bearer = {"Authorization": f"Bearer {token}"}
    _role(people, "hr", {"attendance": "none"})
    db_engine.commit()
    resp = client.post("/api/bulk_mark_attendance", headers=bearer,
                       json={"date": "2026-11-03", "records": [{"emp_id": OTHER, "attendance_type": "Full Day"}]})
    assert resp.status_code == 403
    dash = client.get("/api/dashboard", headers=bearer).get_json()
    assert dash["ok"] and dash["today_rows"] == [] and dash["present"] is None
