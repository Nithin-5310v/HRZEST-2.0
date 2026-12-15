"""Hikes, performance bonuses and the hike bands (security review 2026-12-15).

apply_hike and award_performance_bonus took whatever employee IDs were
posted, so a role-holder with Payroll edit could raise their own pay, or pay
people outside their team; save_hike_config took any percentage. Now they
follow update_salary's rules: the session's team only, never the caller's
own record below the owner, bands within the form's limits, and every band
change and bonus in the audit log."""
import pytest

from utils.helpers import decrypt_pii as _unpay
from utils.helpers import encrypt_amount as _pay

ME = "PSR001"         # holds the payroll role
REPORT = "PSR002"     # reports to ME
OUTSIDER = "PSR003"   # not in ME's team
COMPANY_ROLE = "psr_payroll_company"
TEAM_ROLE = "psr_payroll_team"
Q, YEAR = 1, 2026
CTC = 30000.0


def _role(cur, role_key, scope):
    cur.execute("INSERT INTO roles (role_key, display_name, base_type, is_system, data_scope) "
                "VALUES (%s,%s,'custom',FALSE,%s) ON CONFLICT (role_key) DO NOTHING", (role_key, role_key, scope))
    cur.execute("INSERT INTO role_permissions (role_key, module, access) VALUES (%s,'payroll','edit') "
                "ON CONFLICT (role_key, module) DO UPDATE SET access='edit'", (role_key,))


@pytest.fixture
def staff(db_engine):
    cur = db_engine.cursor()
    for emp_id, manager in ((ME, None), (REPORT, ME), (OUTSIDER, None)):
        cur.execute("INSERT INTO employees (employee_id, name, password, force_pin_change, is_active, manager_id) "
                    "VALUES (%s,%s,'x',0,1,%s)", (emp_id, f"Pay Person {emp_id}", manager))
        cur.execute("INSERT INTO performance_reviews (employee_id, quarter, year, overall_rating, status) "
                    "VALUES (%s,%s,%s,4.5,'Finalized')", (emp_id, Q, YEAR))
        cur.execute("INSERT INTO salary_config (employee_id, monthly_ctc) VALUES (%s,%s) "
                    "ON CONFLICT (employee_id) DO UPDATE SET monthly_ctc=EXCLUDED.monthly_ctc, "
                    "last_hike_quarter=NULL, last_hike_year=NULL", (emp_id, _pay(CTC)))
    _role(cur, COMPANY_ROLE, "company")
    _role(cur, TEAM_ROLE, "team")
    cur.execute("INSERT INTO admin_users (username, password, role, is_active) VALUES (%s,'x',%s,1)",
                (ME, COMPANY_ROLE))
    db_engine.commit()
    yield cur
    for emp_id in (ME, REPORT, OUTSIDER):
        cur.execute("DELETE FROM employee_incentives WHERE employee_id=%s", (emp_id,))
    cur.close()


def _sign_in(client, role):
    with client.session_transaction() as sess:
        sess.clear()
        sess["admin_logged_in"] = True
        sess["admin_username"] = ME
        sess["admin_role"] = role
        sess["admin_base_type"] = "custom"


def _ctc(cur, emp_id):
    cur.execute("SELECT monthly_ctc FROM salary_config WHERE employee_id=%s", (emp_id,))
    return float(_unpay(cur.fetchone()[0]))


def _bonused(cur):
    cur.execute("SELECT employee_id FROM employee_incentives WHERE employee_id = ANY(%s)", ([ME, REPORT, OUTSIDER],))
    return {row[0] for row in cur.fetchall()}


def _flashes(client):
    with client.session_transaction() as sess:
        return [msg for _cat, msg in sess.get("_flashes", [])]


def _bands(cur):
    cur.execute("SELECT id, label, min_rating, max_rating, hike_pct, incentive_pct FROM hike_config ORDER BY id")
    return cur.fetchall()


def _band_form(bands, **change):
    form = {"quarter": str(Q), "year": str(YEAR), "band_id": [], "band_label": [], "band_min": [], "band_max": [],
            "band_hike": [], "band_inc": []}
    for i, (bid, label, mn, mx, hike, inc) in enumerate(bands):
        form["band_id"].append(str(bid))
        form["band_label"].append(label)
        form["band_min"].append(str(mn))
        form["band_max"].append(str(mx))
        form["band_hike"].append(str(change.get("hike", hike) if i == 0 else hike))
        form["band_inc"].append(str(change.get("inc", inc) if i == 0 else inc))
    return form


class TestNoSelfRaise:
    def test_a_hike_skips_the_callers_own_pay(self, client, staff):
        _sign_in(client, COMPANY_ROLE)
        client.post("/apply_hike", data={"quarter": Q, "year": YEAR, "emp_ids": [ME, OUTSIDER]})
        assert _ctc(staff, ME) == CTC
        assert _ctc(staff, OUTSIDER) > CTC
        assert any("1 employee(s) skipped" in m for m in _flashes(client))

    def test_a_bonus_skips_the_callers_own_pay_and_is_audited(self, client, staff):
        _sign_in(client, COMPANY_ROLE)
        client.post("/award_performance_bonus", data={"quarter": Q, "year": YEAR, "emp_ids": [ME, OUTSIDER]})
        assert _bonused(staff) == {OUTSIDER}
        staff.execute("SELECT target_id, detail FROM audit_logs WHERE action='award_performance_bonus'")
        rows = staff.fetchall()
        assert [row[0] for row in rows] == [OUTSIDER]
        assert str(CTC) not in rows[0][1]   # the amount is pay: logged as changed, never its value


class TestTeamScope:
    def test_a_team_scoped_role_pays_only_its_team(self, client, staff):
        staff.execute("UPDATE admin_users SET role=%s WHERE username=%s", (TEAM_ROLE, ME))
        _sign_in(client, TEAM_ROLE)
        client.post("/apply_hike", data={"quarter": Q, "year": YEAR, "emp_ids": [REPORT, OUTSIDER]})
        assert _ctc(staff, REPORT) > CTC
        assert _ctc(staff, OUTSIDER) == CTC
        client.post("/award_performance_bonus", data={"quarter": Q, "year": YEAR, "emp_ids": [REPORT, OUTSIDER]})
        assert _bonused(staff) == {REPORT}


class TestHikeBands:
    def test_a_band_outside_the_forms_limits_is_refused(self, client, staff):
        _sign_in(client, COMPANY_ROLE)
        before = _bands(staff)
        for change in ({"hike": 300}, {"inc": 100.5}, {"hike": -5}):
            client.post("/save_hike_config", data=_band_form(before, **change))
            assert _bands(staff) == before
        assert any("percentages between 0 and 100" in m for m in _flashes(client))

    def test_a_band_change_is_saved_and_audited(self, client, staff):
        _sign_in(client, COMPANY_ROLE)
        before = _bands(staff)
        new_hike = 7.5 if float(before[0][4]) != 7.5 else 8.0
        client.post("/save_hike_config", data=_band_form(before, hike=new_hike))
        assert float(_bands(staff)[0][4]) == new_hike
        staff.execute("SELECT target_id, detail FROM audit_logs WHERE action='save_hike_config'")
        rows = staff.fetchall()
        assert [row[0] for row in rows] == [str(before[0][0])]
        assert "hike_pct" in rows[0][1]
