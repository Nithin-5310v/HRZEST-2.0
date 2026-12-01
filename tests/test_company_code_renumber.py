# -*- coding: utf-8 -*-
"""Changing the company code renumbers the employees (owner's request,
2026-12-01; utils/employee_ids.py).

MAG001, MAG002 ... become NEW001, NEW002 ... -- each keeps its number, and
the next employee added is NEW003. Attendance, salary, managers, a
role-holder's login, consent and the rest move with the ID; app sign-ins
are removed (sign in again); a clash with an existing ID refuses the whole
change with the reason.
"""
import datetime

import pytest

from blueprints.employees.registration import _max_emp_seq
from tests.test_admin_views_routes import _admin_session
from utils import employee_ids
from utils.helpers import encrypt_amount

ORG_FORM = {"company_code": "NEW", "display_name": "Owner", "job_title": "Director", "email": "owner@test.local",
            "mobile": "9876543210", "industry": "Information Technology", "company_size": "1-10",
            "address": "1 Main Road", "city": "", "state": "", "postal_code": "", "country": ""}


def _one(cur, sql, args=()):
    cur.execute(sql, args)
    row = cur.fetchone()
    return row[0] if row else None


@pytest.fixture
def mag(db_engine):
    """Company code MAG; MAG001 (with attendance, salary, consent, an app
    sign-in, a push token, punch evidence and a role-holder login) manages
    MAG002; plus MAGX01 and CUSTOM7, which don't follow the pattern."""
    cur = db_engine.cursor()
    cur.execute("UPDATE company_settings SET company_code='MAG'")
    for emp_id, manager in (("MAG001", None), ("MAG002", "MAG001"), ("MAGX01", None), ("CUSTOM7", None)):
        cur.execute("INSERT INTO employees (employee_id, name, email, password, manager_id) VALUES (%s,%s,%s,'x',%s)",
                    (emp_id, f"Person {emp_id}", f"{emp_id.lower()}@test.local", manager))
    day = datetime.date.today() - datetime.timedelta(days=3)
    cur.execute("INSERT INTO attendance (employee_id, date, attendance_type, status) "
                "VALUES ('MAG001', %s, 'Full Day', 'Manual')", (day,))
    cur.execute("INSERT INTO salary_config (employee_id, salary_per_day, monthly_ctc, basic_pct) "
                "VALUES ('MAG001', %s, %s, %s)", (encrypt_amount(1000), encrypt_amount(26000), encrypt_amount(50)))
    cur.execute("INSERT INTO consent_records (employee_id, purpose, policy_version, granted) "
                "VALUES ('MAG001', 'biometric_attendance', 'v1', TRUE)")
    cur.execute("INSERT INTO api_tokens (token, identity, expires_at) VALUES ('tok-mag001', 'MAG001', NOW() + "
                "INTERVAL '1 day')")
    cur.execute("INSERT INTO push_tokens (owner_type, owner_id, expo_push_token) "
                "VALUES ('employee', 'MAG001', 'ExponentPushToken[x]')")
    cur.execute("INSERT INTO punch_evidence (employee_id, channel) VALUES ('MAG001', 'web')")
    cur.execute("INSERT INTO admin_users (username, password, role, email, is_active) "
                "VALUES ('MAG001', 'x', 'hr', 'mag001@test.local', 1)")
    db_engine.commit()
    cur.close()
    return day


# ── the plan ────────────────────────────────────────────────────────────────

def test_only_ids_in_the_codes_pattern_are_renumbered_keeping_their_number(db_engine, mag):
    cur = db_engine.cursor()
    assert employee_ids.plan_code_change(cur, "MAG", "NEW") == [("MAG001", "NEW001"), ("MAG002", "NEW002")]
    assert employee_ids.plan_code_change(cur, "MAG", "mag") == []
    cur.close()


def test_a_clash_refuses_with_the_reason(db_engine, mag):
    cur = db_engine.cursor()
    cur.execute("INSERT INTO employees (employee_id, name, password) VALUES ('NEW002', 'Taken', 'x')")
    with pytest.raises(employee_ids.EmployeeIdClash, match=r"^Employee ID clash: NEW002 already exists"):
        employee_ids.plan_code_change(cur, "MAG", "NEW")
    cur.close()


@pytest.mark.parametrize("code", ["A", "TOO-LONG-CODE", "AB-1"])
def test_bad_codes_are_refused(code):
    with pytest.raises(ValueError, match="^Invalid company code:"):
        employee_ids.clean_code(code)


def test_foreign_keys_follow_a_renamed_id(db_engine):
    cur = db_engine.cursor()
    cur.execute("SELECT COUNT(*) FROM pg_constraint c JOIN pg_class r ON r.oid = c.confrelid "
                "WHERE c.contype='f' AND r.relname='employees' AND c.confupdtype <> 'c' "
                "AND c.connamespace = current_schema()::regnamespace")
    assert cur.fetchone()[0] == 0
    cur.close()


# ── through the Organization page ───────────────────────────────────────────

def test_organization_page_renumbers_everything(client, seed_admin, db_engine, mag):
    _admin_session(client, seed_admin["username"])
    page = client.get("/profile").get_data(as_text=True)
    assert 'data-id-count="2"' in page and "renumbers the 2 employee(s) whose ID starts with MAG" in page
    resp = client.post("/profile/details", data=ORG_FORM)
    assert resp.status_code == 302
    with client.session_transaction() as sess:
        messages = [m for _, m in sess.get("_flashes", [])]
    assert any("2 employee ID(s) renumbered: MAG001 → NEW001, MAG002 → NEW002" in m for m in messages), messages

    cur = db_engine.cursor()
    assert _one(cur, "SELECT company_code FROM company_settings") == "NEW"
    cur.execute("SELECT employee_id FROM employees WHERE employee_id IN ('MAG001','MAG002','NEW001','NEW002',"
                "'MAGX01','CUSTOM7') ORDER BY 1")
    assert [r[0] for r in cur.fetchall()] == ["CUSTOM7", "MAGX01", "NEW001", "NEW002"]
    assert _one(cur, "SELECT attendance_type FROM attendance WHERE employee_id='NEW001' AND date=%s", (mag,)) == \
        "Full Day"
    assert _one(cur, "SELECT COUNT(*) FROM salary_config WHERE employee_id='NEW001'") == 1
    assert _one(cur, "SELECT manager_id FROM employees WHERE employee_id='NEW002'") == "NEW001"
    assert _one(cur, "SELECT role FROM admin_users WHERE username='NEW001'") == "hr"
    assert _one(cur, "SELECT COUNT(*) FROM punch_evidence WHERE employee_id='NEW001'") == 1
    assert _one(cur, "SELECT owner_id FROM push_tokens WHERE expo_push_token='ExponentPushToken[x]'") == "NEW001"
    assert _one(cur, "SELECT COUNT(*) FROM api_tokens WHERE identity IN ('MAG001','NEW001')") == 0   # sign in again
    assert _one(cur, "SELECT granted FROM consent_records WHERE employee_id='NEW001' "
                     "AND purpose='biometric_attendance' ORDER BY id DESC LIMIT 1") is True
    assert (_one(cur, "SELECT qr_code FROM employees WHERE employee_id='NEW001'") or "") != ""
    assert _one(cur, "SELECT COUNT(*) FROM audit_logs WHERE action='renumber_employees'") == 1
    assert _max_emp_seq(cur, "NEW") + 1 == 3                         # the next employee is NEW003
    cur.close()


def test_a_clash_leaves_everything_as_it_was(client, seed_admin, db_engine, mag):
    cur = db_engine.cursor()
    cur.execute("INSERT INTO employees (employee_id, name, password) VALUES ('NEW001', 'Taken', 'x')")
    db_engine.commit()
    _admin_session(client, seed_admin["username"])
    client.post("/profile/details", data=ORG_FORM)
    with client.session_transaction() as sess:
        messages = [m for _, m in sess.get("_flashes", [])]
    assert any(m.startswith("Organization profile not saved. Employee ID clash: NEW001 already exists")
               for m in messages), messages
    assert _one(cur, "SELECT company_code FROM company_settings") == "MAG"
    assert _one(cur, "SELECT COUNT(*) FROM employees WHERE employee_id IN ('MAG001','MAG002')") == 2
    cur.close()


def test_no_code_shows_blank_not_comp(client, seed_admin, db_engine, seed_employee):
    """get_company_settings() reports "COMP" when no code is set; saving that
    back would now renumber every EMP employee."""
    cur = db_engine.cursor()
    cur.execute("UPDATE company_settings SET company_code=NULL")
    db_engine.commit()
    cur.close()
    _admin_session(client, seed_admin["username"])
    page = client.get("/profile").get_data(as_text=True)
    assert 'name="company_code" value=""' in page and 'data-prefix="EMP"' in page


# ── Settings and group companies ────────────────────────────────────────────

def test_settings_code_change_renumbers_and_bad_codes_are_refused(client, seed_admin, db_engine, mag):
    _admin_session(client, seed_admin["username"])
    client.post("/save_company_code", data={"company_code": "AB-1"})
    with client.session_transaction() as sess:
        messages = [m for _, m in sess.get("_flashes", [])]
    assert any(m.startswith("Company code not changed. Invalid company code:") for m in messages), messages
    client.post("/save_company_code", data={"company_code": "zed"})
    cur = db_engine.cursor()
    assert _one(cur, "SELECT company_code FROM company_settings") == "ZED"
    assert _one(cur, "SELECT COUNT(*) FROM employees WHERE employee_id IN ('ZED001','ZED002')") == 2
    cur.close()


def test_group_company_code_change_renames_employees_with_attendance(client, seed_admin, db_engine):
    """It used to fail for any employee with attendance: the related rows were
    changed before the employee row, and the foreign keys refused."""
    cur = db_engine.cursor()
    cur.execute("INSERT INTO companies (name, code) VALUES ('Group Co', 'GRP') RETURNING id")
    cid = cur.fetchone()[0]
    cur.execute("INSERT INTO employees (employee_id, name, password, company_id) VALUES ('GRP001', 'G', 'x', %s)",
                (cid,))
    cur.execute("INSERT INTO attendance (employee_id, date, attendance_type, status) "
                "VALUES ('GRP001', CURRENT_DATE - 2, 'Full Day', 'Manual')")
    db_engine.commit()
    _admin_session(client, seed_admin["username"])
    client.post(f"/companies/{cid}/edit", data={"name": "Group Co", "code": "GRQ"})
    assert _one(cur, "SELECT COUNT(*) FROM attendance WHERE employee_id='GRQ001'") == 1
    assert _one(cur, "SELECT COUNT(*) FROM employees WHERE employee_id='GRP001'") == 0
    cur.close()
