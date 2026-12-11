# -*- coding: utf-8 -*-
"""Changing the company code moves every employee onto it (owner's
requests, 2026-12-01 and 12-02; utils/employee_ids.py).

MAG001, MAG002 and EMP003 (made before a code was set) become NEW001,
NEW002 and NEW003 -- each keeps its number, and the next employee added is
NEW004. A number already taken under the new code goes to the next free
one. Attendance, salary, managers, a role-holder's login, consent and the
rest move with the ID; app sign-ins are removed (sign in again). Employees
still on an earlier code can be moved from the Organization page. The QR
download is a badge: the same check-in code with the employee's name, ID,
role, email and mobile under it.
"""
import datetime
import io

import pytest
from PIL import Image

from blueprints.employees.registration import _max_emp_seq
from qr_generator import verify_qr_value
from tests.test_admin_views_routes import _admin_session
from utils import employee_ids
from utils.helpers import encrypt_amount

ORG_FORM = {"company_code": "NEW", "display_name": "Owner", "job_title": "Director", "email": "owner@test.local",
            "mobile": "9876543210", "industry": "Information Technology", "company_size": "1-10",
            "address": "1 Main Road", "city": "", "state": "", "postal_code": "", "country": "",
            "current_password": "Kettle@Orbit-2026"}        # the email changes: seed_admin's password confirms it


def _one(cur, sql, args=()):
    cur.execute(sql, args)
    row = cur.fetchone()
    return row[0] if row else None


def _ids(cur):
    cur.execute("SELECT employee_id FROM employees WHERE employee_id NOT IN ('TST001') ORDER BY 1")
    return [r[0] for r in cur.fetchall()]


def _flashes(client):
    with client.session_transaction() as sess:
        return [m for _, m in sess.get("_flashes", [])]


def _add(cur, emp_id, **cols):
    cols = {"name": f"Person {emp_id}", "email": f"{emp_id.lower()}@test.local", "password": "x", **cols}
    names = ", ".join(["employee_id"] + list(cols))
    cur.execute(f"INSERT INTO employees ({names}) VALUES ({', '.join(['%s'] * (len(cols) + 1))})",  # nosec B608
                [emp_id] + list(cols.values()))


@pytest.fixture
def mag(db_engine):
    """Company code MAG. MAG001 (with attendance, salary, consent, an app
    sign-in, a push token, punch evidence and a role-holder login) manages
    MAG002; EMP003 was added before the code was set; RAVI and TEAM-LEAD
    were typed in by hand (no number)."""
    cur = db_engine.cursor()
    cur.execute("UPDATE company_settings SET company_code='MAG'")
    _add(cur, "MAG001", role="Accountant", phone="9000000001")
    _add(cur, "MAG002", manager_id="MAG001")
    for emp_id in ("EMP003", "RAVI", "TEAM-LEAD"):
        _add(cur, emp_id)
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


# â”€â”€ the plan â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def test_every_code_style_id_moves_keeping_its_number(db_engine, mag):
    cur = db_engine.cursor()
    assert employee_ids.plan_code_change(cur, "MAG", "NEW") == [
        ("EMP003", "NEW003"), ("MAG001", "NEW001"), ("MAG002", "NEW002")]      # RAVI, TEAM-LEAD stay
    assert employee_ids.plan_code_change(cur, "MAG", "mag") == []
    cur.close()


def test_a_separator_is_kept(db_engine, mag):
    cur = db_engine.cursor()
    _add(cur, "MAG-010")
    assert ("MAG-010", "NEW-010") in employee_ids.plan_code_change(cur, "MAG", "NEW")
    cur.close()


def test_a_taken_number_goes_to_the_next_free_one_earliest_joiner_first(db_engine, mag):
    cur = db_engine.cursor()
    _add(cur, "NEW002")                                                     # already on the new code
    _add(cur, "EMP001", date_of_joining=datetime.date(2025, 6, 1))
    cur.execute("UPDATE employees SET date_of_joining='2025-01-01' WHERE employee_id='MAG001'")
    assert employee_ids.plan_code_change(cur, "MAG", "NEW") == [
        ("EMP001", "NEW003"),      # MAG001 joined first and keeps 001
        ("EMP003", "NEW004"),      # 003 went to EMP001
        ("MAG001", "NEW001"),
        ("MAG002", "NEW005"),      # NEW002 exists
    ]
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


# â”€â”€ through the Organization page â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def test_organization_page_moves_everyone_onto_the_new_code(client, seed_admin, db_engine, mag):
    _admin_session(client, seed_admin["username"])
    page = client.get("/profile").get_data(as_text=True)
    assert 'data-id-count="3"' in page and "moves all 3 employee ID(s) onto the new code" in page
    assert client.post("/profile/details", data=ORG_FORM).status_code == 302
    messages = _flashes(client)
    assert any("3 employee ID(s) renumbered: EMP003 \u2192 NEW003, MAG001 \u2192 NEW001, MAG002 \u2192 NEW002" in m
               for m in messages), messages

    cur = db_engine.cursor()
    assert _one(cur, "SELECT company_code FROM company_settings") == "NEW"
    assert _ids(cur) == ["NEW001", "NEW002", "NEW003", "RAVI", "TEAM-LEAD"]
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
    assert _max_emp_seq(cur, "NEW") + 1 == 4                         # the next employee is NEW004
    cur.close()


def test_ids_left_on_an_earlier_code_can_be_moved(client, seed_admin, db_engine, mag):
    """The code was changed before renumbering existed: the page offers to
    move the employees still on MAG and EMP."""
    cur = db_engine.cursor()
    cur.execute("UPDATE company_settings SET company_code='NEW'")
    db_engine.commit()
    _admin_session(client, seed_admin["username"])
    page = client.get("/profile").get_data(as_text=True)
    assert "3 employee ID(s) don&#39;t use your code NEW yet" in page or "3 employee ID(s) don't use your code NEW yet" in page
    assert "Move them to NEW" in page
    client.post("/profile/convert_employee_ids")
    assert any(m.startswith("Employee IDs moved to NEW. 3 employee ID(s) renumbered") for m in _flashes(client))
    assert _ids(cur) == ["NEW001", "NEW002", "NEW003", "RAVI", "TEAM-LEAD"]
    assert "Move them to NEW" not in client.get("/profile").get_data(as_text=True)
    cur.close()


def test_no_code_shows_blank_not_comp(client, seed_admin, db_engine, seed_employee):
    """get_company_settings() reports "COMP" when no code is set; saving that
    back would renumber every employee."""
    cur = db_engine.cursor()
    cur.execute("UPDATE company_settings SET company_code=NULL")
    db_engine.commit()
    cur.close()
    _admin_session(client, seed_admin["username"])
    page = client.get("/profile").get_data(as_text=True)
    assert 'name="company_code" value=""' in page and 'data-prefix="EMP"' in page


# â”€â”€ Settings and group companies â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def test_settings_code_change_renumbers_and_bad_codes_are_refused(client, seed_admin, db_engine, mag):
    _admin_session(client, seed_admin["username"])
    client.post("/save_company_code", data={"company_code": "AB-1"})
    assert any(m.startswith("Company code not changed. Invalid company code:") for m in _flashes(client))
    client.post("/save_company_code", data={"company_code": "zed"})
    cur = db_engine.cursor()
    assert _one(cur, "SELECT company_code FROM company_settings") == "ZED"
    assert _one(cur, "SELECT COUNT(*) FROM employees WHERE employee_id IN ('ZED001','ZED002','ZED003')") == 3
    cur.close()


def test_group_company_code_change_renames_employees_with_attendance(client, seed_admin, db_engine):
    """It used to fail for any employee with attendance: the related rows were
    changed before the employee row, and the foreign keys refused."""
    cur = db_engine.cursor()
    cur.execute("INSERT INTO companies (name, code) VALUES ('Group Co', 'GRP') RETURNING id")
    cid = cur.fetchone()[0]
    _add(cur, "GRP001", company_id=cid)
    cur.execute("INSERT INTO attendance (employee_id, date, attendance_type, status) "
                "VALUES ('GRP001', CURRENT_DATE - 2, 'Full Day', 'Manual')")
    db_engine.commit()
    _admin_session(client, seed_admin["username"])
    client.post(f"/companies/{cid}/edit", data={"name": "Group Co", "code": "GRQ"})
    assert _one(cur, "SELECT COUNT(*) FROM attendance WHERE employee_id='GRQ001'") == 1
    assert _one(cur, "SELECT COUNT(*) FROM employees WHERE employee_id='GRP001'") == 0
    cur.close()


# â”€â”€ the QR badge â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def _decode(png):
    cv2 = pytest.importorskip("cv2")
    import numpy as np
    value, _pts, _ = cv2.QRCodeDetector().detectAndDecode(cv2.imdecode(np.frombuffer(png, np.uint8),
                                                                       cv2.IMREAD_COLOR))
    return value


def test_qr_download_is_a_badge_with_the_same_check_in_code(client, seed_admin, db_engine, mag):
    _admin_session(client, seed_admin["username"])
    badge = client.get("/employees/MAG001/qr")
    assert badge.status_code == 200 and badge.mimetype == "image/png"
    width, height = Image.open(io.BytesIO(badge.data)).size
    plain = Image.open(io.BytesIO(client.get("/employees/MAG001/qr?plain=1").data)).size
    assert plain[0] == plain[1]                                          # the page preview is the bare code
    assert width != height and height > 400                             # the details are under the code
    value = _decode(badge.data)
    assert value.startswith("MAG001.")
    with client.application.test_request_context():
        assert verify_qr_value(value) == ("MAG001", True)


def test_badge_details_and_the_new_id_after_a_code_change(client, seed_admin, db_engine, mag):
    from qr_generator import badge_details
    with client.application.test_request_context():
        details = badge_details("MAG001")
    assert {k: details[k] for k in ("employee_id", "name", "role", "email", "mobile")} == {
        "employee_id": "MAG001", "name": "Person MAG001", "role": "Accountant", "email": "mag001@test.local",
        "mobile": "9000000001"}
    _admin_session(client, seed_admin["username"])
    client.post("/profile/details", data=ORG_FORM)
    _admin_session(client, seed_admin["username"])
    assert client.get("/employees/MAG001/qr").status_code == 404
    assert _decode(client.get("/employees/NEW001/qr").data).startswith("NEW001.")


def test_an_employee_downloads_their_own_badge(client, seed_employee):
    with client.session_transaction() as sess:
        sess["employee_id"] = seed_employee["employee_id"]
    resp = client.get("/my_qr")
    assert resp.status_code == 200
    width, height = Image.open(io.BytesIO(resp.data)).size
    assert width != height and height > 400                             # a badge, not the bare code

