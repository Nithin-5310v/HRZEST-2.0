"""Early logout paid by the hour (owner's decision, 2026-12-05).

A day checked out before the shift end -- past the company's grace minutes --
is paid by how it began (on-time login: a full day; late login: less the
late %; half-day login: less the half-day %) less each whole hour missed at
the hourly rate (day's pay / shift hours). Under the half-day minimum the day
stays Absent. Settings -> Payroll Rules -> Early Logout, on for every company;
a company switched on mid-way starts from the 1st of that month.
"""
import calendar
import datetime

import pytest

import utils.config as cfg
from utils import payslip as payslip_doc
from utils.attendance_utils import early_logout_hours, shift_hours
from utils.helpers import encrypt_amount as _pay  # pay columns only accept ciphertext
from utils.helpers import invalidate_settings_cache
from utils.salary_utils import apply_statutory_deductions, compute_salary_entry

EMP = "EARLY01"
T = datetime.time
NO_STATUTORY = {"pf_employee_pct": 0, "pf_employer_pct": 0, "professional_tax": 0, "tds_annual_pct": 0}


# ── whole hours missed ──────────────────────────────────────────────────────

class TestHoursMissed:
    @pytest.mark.parametrize("logout, hours", [
        (T(18, 0), 0),      # on time
        (T(18, 40), 0),     # stayed late
        (T(17, 50), 0),     # 10 min early: inside the 15 min grace
        (T(17, 45), 0),     # exactly the grace
        (T(17, 30), 0),     # 30 min early: under an hour, rounded down
        (T(17, 0), 1),
        (T(16, 40), 1),     # 1 h 20 m -> 1 h
        (T(16, 1), 1),
        (T(16, 0), 2),
        (T(15, 0), 3),
        (T(8, 30), 0),      # before the shift began: not an early logout
        (None, 0),          # no check-out
    ])
    def test_day_shift(self, logout, hours):
        assert early_logout_hours(logout, T(9, 0), T(18, 0), 15) == hours

    def test_grace_is_the_company_setting(self):
        assert early_logout_hours(T(16, 50), T(9, 0), T(18, 0), 15) == 1
        assert early_logout_hours(T(16, 50), T(9, 0), T(18, 0), 75) == 0

    def test_overnight_shift(self):
        assert early_logout_hours(T(3, 30), T(22, 0), T(6, 0), 15) == 2
        assert early_logout_hours(T(23, 0), T(22, 0), T(6, 0), 15) == 7
        assert early_logout_hours(T(6, 0), T(22, 0), T(6, 0), 15) == 0
        assert early_logout_hours(T(12, 0), T(22, 0), T(6, 0), 15) == 0

    def test_times_as_text(self):
        assert early_logout_hours("15:00:00", "09:00", "18:00", 15) == 3

    def test_shift_hours(self):
        assert shift_hours(T(9, 0), T(18, 0)) == 9.0
        assert shift_hours(T(22, 0), T(6, 0)) == 8.0
        assert shift_hours(None, T(6, 0)) == 0.0


# ── one employee's month ───────────────────────────────────────────────────

def _settings(monkeypatch, on=True, since=None, half=50, grace=15):
    """What Settings holds (as get_company_settings returns it): a 9:00-18:00 shift."""
    values = {"late_deduction_pct": 10, "half_day_deduction_pct": half, "grace_minutes": grace,
              "shift_start": "09:00", "shift_half": "13:00", "shift_end": "18:00",
              "holiday_pay": "paid", "leave_pay": "exclude",
              "early_logout_hourly": on, "early_logout_from": since}
    monkeypatch.setattr(cfg, "_settings", lambda: values)
    return values


def _row(day, login, logout, status, kind):
    return (EMP, day, login, logout, status, "Completed", kind)


def _entry(rows, spd=900, **kw):
    """rows: [(login, logout, login status, attendance_type)], one per day from 2 Nov 2026."""
    days = [datetime.date(2026, 11, 2 + i) for i in range(len(rows))]
    att = {EMP: {d: _row(d, *r) for d, r in zip(days, rows)}}
    return compute_salary_entry(EMP, "Early Tester", spd, att, days, **kw)


ON_TIME = "Full Day Login"
LATE = "Late Login"
HALF = "Half Day Login"


class TestTheMonth:
    def test_on_time_login_early_logout_loses_the_hours(self, monkeypatch):
        _settings(monkeypatch)   # Rs. 900 a day over 9 hours: Rs. 100 an hour
        e = _entry([(T(9, 0), T(15, 0), ON_TIME, "Half Day")])
        assert (e["full_days"], e["half_days"]) == (1, 0)   # paid by its login, not as a half day
        assert (e["early_days"], e["early_hours"], e["early_ded"], e["hourly_rate"]) == (1, 3, 300.0, 100.0)
        assert e["net"] == 600.0

    def test_it_replaces_a_full_day(self, monkeypatch):
        _settings(monkeypatch)
        e = _entry([(T(9, 0), T(16, 45), ON_TIME, "Full Day")])   # 86% of the shift: a Full Day
        assert e["early_ded"] == 100.0 and e["net"] == 800.0

    def test_inside_the_grace_costs_nothing(self, monkeypatch):
        _settings(monkeypatch)
        e = _entry([(T(9, 0), T(17, 50), ON_TIME, "Full Day")])
        assert (e["early_days"], e["early_ded"], e["net"]) == (0, 0.0, 900.0)

    def test_under_an_hour_costs_nothing(self, monkeypatch):
        _settings(monkeypatch)
        assert _entry([(T(9, 0), T(17, 15), ON_TIME, "Full Day")])["net"] == 900.0

    def test_late_login_keeps_its_late_deduction(self, monkeypatch):
        _settings(monkeypatch)
        e = _entry([(T(9, 40), T(16, 10), LATE, "Late - Full Day")])
        assert (e["late_days"], e["late_ded"]) == (1, 90.0)
        assert (e["early_hours"], e["early_ded"]) == (1, 100.0)
        assert e["net"] == 710.0   # 900 - 10% late - 1 h

    def test_late_login_worked_as_half_day_is_a_late_day(self, monkeypatch):
        _settings(monkeypatch)
        e = _entry([(T(9, 40), T(14, 0), LATE, "Half Day")])
        assert (e["late_days"], e["half_days"], e["early_hours"]) == (1, 0, 4)
        assert e["net"] == 410.0   # 810 - 4 h

    def test_half_day_login(self, monkeypatch):
        _settings(monkeypatch)
        e = _entry([(T(13, 10), T(17, 0), HALF, "Half Day")])
        assert (e["half_days"], e["early_hours"], e["early_ded"]) == (1, 1, 100.0)
        assert e["net"] == 350.0   # 450 - 1 h

    def test_under_the_half_day_minimum_is_still_absent(self, monkeypatch):
        _settings(monkeypatch)
        e = _entry([(T(9, 0), T(11, 0), ON_TIME, "Absent")])
        assert (e["absent"], e["early_days"], e["early_ded"], e["net"]) == (1, 0, 0.0, 0.0)

    def test_no_checkout_is_left_alone(self, monkeypatch):
        _settings(monkeypatch)
        e = _entry([(T(9, 0), None, ON_TIME, "Present")])
        assert e["early_days"] == 0 and e["early_ded"] == 0.0

    def test_never_more_than_the_days_pay(self, monkeypatch):
        _settings(monkeypatch, half=90)   # a half day pays Rs. 90; one hour is Rs. 100
        e = _entry([(T(13, 10), T(16, 10), HALF, "Half Day")])
        assert e["early_ded"] == 90.0 and e["net"] == 0.0

    def test_switched_off_pays_as_before(self, monkeypatch):
        _settings(monkeypatch, on=False)
        e = _entry([(T(9, 0), T(16, 45), ON_TIME, "Full Day"), (T(9, 0), T(15, 0), ON_TIME, "Half Day")])
        assert (e["full_days"], e["half_days"], e["early_ded"], e["net"]) == (1, 1, 0.0, 1350.0)

    def test_only_from_the_day_it_was_switched_on(self, monkeypatch):
        _settings(monkeypatch, since="2026-11-03")
        e = _entry([(T(9, 0), T(16, 45), ON_TIME, "Full Day"), (T(9, 0), T(16, 45), ON_TIME, "Full Day")])
        assert (e["early_days"], e["early_ded"], e["net"]) == (1, 100.0, 1700.0)   # 2 Nov as before

    def test_the_employees_own_shift_sets_the_rate(self, monkeypatch):
        _settings(monkeypatch)
        e = _entry([(T(10, 0), T(14, 0), ON_TIME, "Half Day")], shift=(T(10, 0), T(16, 0)))
        assert (e["hourly_rate"], e["early_hours"], e["early_ded"], e["net"]) == (150.0, 2, 300.0, 600.0)

    def test_no_shift_assigned_uses_the_company_default(self, monkeypatch):
        _settings(monkeypatch)
        e = _entry([(T(9, 0), T(15, 0), ON_TIME, "Half Day")], shift=(None, None))
        assert e["early_ded"] == 300.0

    def test_several_days_add_up(self, monkeypatch):
        _settings(monkeypatch)
        e = _entry([(T(9, 0), T(15, 0), ON_TIME, "Half Day"), (T(9, 0), T(18, 0), ON_TIME, "Full Day"),
                    (T(9, 40), T(16, 10), LATE, "Late - Full Day")])
        assert (e["early_days"], e["early_hours"], e["early_ded"]) == (2, 4, 400.0)
        assert e["net"] == 600.0 + 900.0 + 710.0

    def test_net_pay_and_pay_lost_include_it(self, monkeypatch):
        _settings(monkeypatch)
        e = _entry([(T(9, 0), T(15, 0), ON_TIME, "Half Day"), (T(9, 0), T(18, 0), ON_TIME, "Full Day")])
        apply_statutory_deductions(e, NO_STATUTORY)
        assert e["attendance_earned"] == 1500.0
        assert e["attendance_ded"] == 300.0
        assert e["net"] == 1500.0

    def test_the_payslip_says_so(self, monkeypatch):
        _settings(monkeypatch)
        e = _entry([(T(9, 40), T(16, 10), LATE, "Late - Full Day"), (T(9, 0), T(15, 0), ON_TIME, "Half Day")])
        apply_statutory_deductions(e, NO_STATUTORY)
        model = payslip_doc.build_model(e, {"name": "Early Tester", "employee_id": EMP}, {}, 2026, 11)
        assert model["late_note"] == (", including 1 late login at 10% of the day's pay: ₹90.00, "
                                      "and 4 h of early logouts at ₹100.00 an hour: ₹400.00")
        html = payslip_doc.render_html(model)
        assert "Pay lost to absences, late and half days, early logouts" in html
        assert "4 h of early logouts at Rs. 100.00 an hour: Rs. 400.00" in html

    def test_payslip_note_with_early_logouts_only(self, monkeypatch):
        _settings(monkeypatch)
        e = _entry([(T(9, 0), T(15, 0), ON_TIME, "Half Day")])
        apply_statutory_deductions(e, NO_STATUTORY)
        assert payslip_doc.build_model(e, {}, {}, 2026, 11)["late_note"] == (
            ", including 3 h of early logouts at ₹100.00 an hour: ₹300.00")


class TestTheRule:
    def test_defaults_on(self, monkeypatch):
        monkeypatch.setattr(cfg, "_settings", lambda: {})
        rule = cfg.early_logout_rule()
        assert rule == cfg.EarlyLogoutRule(True, None, cfg.DEFAULT_GRACE_MINUTES)

    @pytest.mark.parametrize("stored, since", [
        ("2026-12-01", datetime.date(2026, 12, 1)),
        (datetime.date(2026, 12, 1), datetime.date(2026, 12, 1)),
        (datetime.datetime(2026, 12, 1, 5, 0), datetime.date(2026, 12, 1)),
        ("not a date", None),
        (None, None),
    ])
    def test_since(self, monkeypatch, stored, since):
        monkeypatch.setattr(cfg, "_settings", lambda: {"early_logout_hourly": 1, "early_logout_from": stored})
        assert cfg.early_logout_rule().since == since

    def test_off(self, monkeypatch):
        monkeypatch.setattr(cfg, "_settings", lambda: {"early_logout_hourly": False, "grace_minutes": 20})
        rule = cfg.early_logout_rule()
        assert (rule.enabled, rule.grace_minutes) == (False, 20)


# ── against the database: Settings -> payroll -> every view ─────────────────

@pytest.fixture
def restore(db_engine):
    yield
    cur = db_engine.cursor()
    cur.execute("UPDATE company_settings SET early_logout_hourly=1, early_logout_from=NULL")
    cur.close()
    invalidate_settings_cache()


def _admin(client, seed_admin):
    with client.session_transaction() as s:
        s["admin_logged_in"], s["admin_username"], s["admin_role"] = True, seed_admin["username"], "admin"


def _stored(db_engine):
    cur = db_engine.cursor()
    cur.execute("SELECT early_logout_hourly, early_logout_from FROM company_settings LIMIT 1")
    row = cur.fetchone()
    cur.close()
    return row


RULES_FORM = {"late_deduction_pct": "10", "half_day_deduction_pct": "50", "grace_minutes": "15",
              "holiday_pay": "paid", "leave_pay": "exclude"}


class TestTheSetting:
    def test_settings_page_has_the_switch(self, client, seed_admin, restore):
        _admin(client, seed_admin)
        html = client.get("/settings?tab=payroll").get_data(as_text=True)
        assert 'name="early_logout_hourly"' in html and 'id="chk_early"' in html
        assert "Pay by the hour" in html

    def test_switch_off_and_on_again(self, client, seed_admin, db_engine, restore):
        from utils.helpers import company_today
        _admin(client, seed_admin)
        assert client.post("/save_salary_rules", data={**RULES_FORM, "early_logout_hourly": "0"}).status_code == 302
        assert _stored(db_engine)[0] == 0
        client.post("/save_salary_rules", data={**RULES_FORM, "early_logout_hourly": "1"})
        on, since = _stored(db_engine)
        assert on == 1 and since == company_today().replace(day=1)   # months already paid keep their pay

    def test_saving_again_keeps_the_start_date(self, client, seed_admin, db_engine, restore):
        _admin(client, seed_admin)
        cur = db_engine.cursor()
        cur.execute("UPDATE company_settings SET early_logout_hourly=1, early_logout_from='2026-01-01'")
        cur.close()
        client.post("/save_salary_rules", data={**RULES_FORM, "early_logout_hourly": "1"})
        assert _stored(db_engine) == (1, datetime.date(2026, 1, 1))

    def test_form_without_the_field_changes_nothing(self, client, seed_admin, db_engine, restore):
        _admin(client, seed_admin)
        client.post("/save_salary_rules", data={**RULES_FORM, "early_logout_hourly": "0"})
        client.post("/save_salary_rules", data=RULES_FORM)
        assert _stored(db_engine)[0] == 0

    def test_api_keeps_it_when_an_older_app_leaves_it_out(self, client, seed_admin, db_engine, restore):
        login = client.post("/api/login", json={"username": seed_admin["username"],
                                                "password": seed_admin["password"]})
        headers = {"Authorization": f"Bearer {login.get_json()['token']}"}
        resp = client.post("/api/settings/salary_rules", json={"late_deduction_pct": 10}, headers=headers)
        assert resp.status_code == 200, resp.get_json()
        assert _stored(db_engine)[0] == 1
        client.post("/api/settings/salary_rules", json={"early_logout_hourly": False}, headers=headers)
        assert _stored(db_engine)[0] == 0
        client.post("/api/settings/salary_rules", json={"early_logout_hourly": True}, headers=headers)
        assert _stored(db_engine)[0] == 1

    def test_migration_turns_it_on_from_this_month(self, db_engine, restore):
        from migrations.column_migrations import _run_early_logout_pay_migration
        cur = db_engine.cursor()
        cur.execute("UPDATE company_settings SET early_logout_hourly=NULL, early_logout_from=NULL")
        _run_early_logout_pay_migration(cur, db_engine)
        cur.execute("SELECT early_logout_hourly, early_logout_from FROM company_settings LIMIT 1")
        on, since = cur.fetchone()
        from utils.helpers import company_today
        assert (on, since) == (1, company_today().replace(day=1))
        # A company's own choice is kept when it runs again.
        cur.execute("UPDATE company_settings SET early_logout_hourly=0")
        _run_early_logout_pay_migration(cur, db_engine)
        cur.execute("SELECT early_logout_hourly FROM company_settings LIMIT 1")
        assert cur.fetchone()[0] == 0
        cur.close()


def _working_days_last_month():
    from utils.attendance_utils import is_company_working_day
    last = datetime.date.today().replace(day=1) - datetime.timedelta(days=1)
    days = [datetime.date(last.year, last.month, d)
            for d in range(1, calendar.monthrange(last.year, last.month)[1] + 1)]
    return last.year, last.month, [d for d in days if is_company_working_day(d)]


@pytest.fixture
def early_month(db_engine, seed_employee, restore):
    """Last month at Rs. 900 a day on the company's 9:00-18:00 shift: one day
    checked out at 15:00 (3 h early), full days otherwise."""
    year, month, working = _working_days_last_month()
    emp = seed_employee["employee_id"]
    cur = db_engine.cursor()
    cur.execute("UPDATE company_settings SET shift_start='09:00', shift_half='13:00', shift_end='18:00', "
                "grace_minutes=15, early_logout_hourly=1, early_logout_from=NULL")
    cur.execute("UPDATE employees SET shift_id=NULL WHERE employee_id=%s", (emp,))
    cur.execute("INSERT INTO salary_config (employee_id, salary_per_day, monthly_ctc, basic_pct) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT (employee_id) DO UPDATE "
                "SET salary_per_day=EXCLUDED.salary_per_day, monthly_ctc=EXCLUDED.monthly_ctc, "
                "basic_pct=EXCLUDED.basic_pct", (emp, _pay(900), _pay(23400), _pay(50)))
    cur.execute("DELETE FROM attendance WHERE employee_id=%s AND date BETWEEN %s AND %s",
                (emp, working[0], working[-1]))
    for i, day in enumerate(working):
        cur.execute("INSERT INTO attendance (employee_id, date, login_time, logout_time, status, attendance_type) "
                    "VALUES (%s,%s,'09:00',%s,'Full Day Login',%s)",
                    (emp, day, "15:00" if i == 0 else "18:05", "Half Day" if i == 0 else "Full Day"))
    cur.close()
    invalidate_settings_cache()
    yield emp, year, month


class TestEveryView:
    def test_payroll(self, early_month):
        from blueprints.payroll import compute_salary_data_for_month
        emp, year, month = early_month
        e = compute_salary_data_for_month(year, month, employee_ids=[emp])[0]
        assert (e["early_days"], e["early_hours"], e["early_ded"], e["hourly_rate"]) == (1, 3, 300.0, 100.0)
        assert e["half_days"] == 0

    def test_switched_off_in_settings(self, client, seed_admin, early_month):
        from blueprints.payroll import compute_salary_data_for_month
        emp, year, month = early_month
        _admin(client, seed_admin)
        client.post("/save_salary_rules", data={**RULES_FORM, "early_logout_hourly": "0"})
        invalidate_settings_cache()
        e = compute_salary_data_for_month(year, month, employee_ids=[emp])[0]
        assert (e["early_ded"], e["half_days"]) == (0.0, 1)

    def test_salary_report(self, client, seed_admin, early_month):
        emp, year, month = early_month
        _admin(client, seed_admin)
        html = client.get(f"/salary_report?year={year}&month={month}").get_data(as_text=True)
        assert "−₹300.00 early logout (3 h)" in html
        assert "<strong>Early Logout</strong>" in html

    def test_salary_report_export(self, client, seed_admin, early_month):
        import io
        import openpyxl
        emp, year, month = early_month
        _admin(client, seed_admin)
        resp = client.get(f"/salary_report_export?year={year}&month={month}")
        ws = openpyxl.load_workbook(io.BytesIO(resp.data)).active
        headers = [c.value for c in ws[1]]
        row = next(r for r in ws.iter_rows(min_row=2, values_only=True) if r[headers.index("Employee ID")] == emp)
        assert row[headers.index("Early Logout")] == 300.0

    def test_employee_salary_card(self, client, early_month):
        emp, year, month = early_month
        with client.session_transaction() as s:
            s["employee_id"], s["employee_name"] = emp, "Test Employee"
        d = client.get(f"/my_payslip_summary/{year}/{month}").get_json()
        assert (d["early_days"], d["early_hours"], d["early_ded"], d["hourly_rate"]) == (1, 3, 300.0, 100.0)

    def test_payslip_matches_payroll(self, client, seed_admin, early_month):
        from blueprints.payroll import compute_salary_data_for_month
        emp, year, month = early_month
        _admin(client, seed_admin)
        html = client.get(f"/view_payslip/{emp}/{year}/{month}").get_data(as_text=True)
        e = compute_salary_data_for_month(year, month, employee_ids=[emp])[0]
        assert "3 h of early logouts at Rs. 100.00 an hour: Rs. 300.00" in html
        assert f"{e['net']:,.2f}" in html

    def test_assistant_knows_the_rule(self, client, early_month):
        from utils.ai_assistant import company_rules_lines
        with client.application.test_request_context():
            assert any("early logout" in line for line in company_rules_lines())
