"""Late-login salary deduction: exactly the percentage set in Settings.

Daily salary x (Settings -> Payroll Rules -> late deduction % / 100) is
deducted for each late day, and the rest is paid: with 10% and a Rs. 1,000
day, Rs. 100 is deducted and Rs. 900 paid. The salary report, payslip,
employee portal and the app all show the figures payroll works out here
(compute_salary_entry, via late_login_deduction).

Reported 2026-12-05: "deducts 90% although Settings say 10%". Production's
rate was 10% everywhere and the calculation deducted 10%; the Rs. 900 that
the report and portal showed for a late day is what was PAID. These tests
pin the calculation, the settings link and what each view shows.
"""
import calendar
import datetime

import pytest

import utils.config as cfg
from utils import payslip as payslip_doc
from utils.helpers import encrypt_amount as _pay  # pay columns only accept ciphertext
from utils.helpers import invalidate_settings_cache
from utils.salary_utils import compute_salary_entry, late_login_deduction

EMP = "LATE01"


def _settings(monkeypatch, late=10, half=50):
    """What Settings -> Payroll Rules holds (as get_company_settings returns it)."""
    values = {"late_deduction_pct": late, "half_day_deduction_pct": half,
              "holiday_pay": "paid", "leave_pay": "exclude"}
    monkeypatch.setattr(cfg, "_settings", lambda: values)
    return values


def _month(late_days=0, full_days=0, half_days=0, absent_days=0):
    """An attendance map and billable days in a made-up month."""
    days = [datetime.date(2026, 11, d) for d in range(2, 2 + late_days + full_days + half_days + absent_days)]
    rows, kinds = {}, ["Late - Full Day"] * late_days + ["Full Day"] * full_days + ["Half Day"] * half_days
    for day, kind in zip(days, kinds):
        rows[day] = (EMP, day, datetime.time(9, 40), datetime.time(18, 5), "Late Login", "Completed", kind)
    return {EMP: rows}, days


def _entry(spd, **days):
    att_map, billable = _month(**days)
    return compute_salary_entry(EMP, "Late Tester", spd, att_map, billable)


class TestTheDeduction:
    @pytest.mark.parametrize("pct, deducted", [(0, 0), (5, 50), (10, 100), (15, 150), (20, 200),
                                               (50, 500), (100, 1000)])
    def test_one_late_day_on_a_1000_day(self, monkeypatch, pct, deducted):
        _settings(monkeypatch, late=pct)
        e = _entry(1000, late_days=1)
        assert e["late_ded"] == deducted
        assert e["late_earn"] == 1000 - deducted
        assert e["net"] == 1000 - deducted and e["deduction"] == deducted
        assert e["late_pct"] == str(pct)
        assert late_login_deduction(1000, pct / 100) == deducted

    def test_ten_percent_deducts_100_and_pays_900(self, monkeypatch):
        _settings(monkeypatch, late=10)
        e = _entry(1000, late_days=1)
        assert (e["late_ded"], e["late_earn"]) == (100.0, 900.0)   # not 900 deducted

    def test_daily_salary_is_monthly_salary_over_salary_days(self, monkeypatch):
        _settings(monkeypatch, late=10)
        for monthly, days, deducted in ((30000, 30, 100.0), (26000, 26, 100.0), (45000, 30, 150.0),
                                        (31000, 31, 100.0)):
            daily = monthly / days
            assert late_login_deduction(daily, 0.10) == deducted
            e = _entry(daily, late_days=1)
            assert e["late_ded"] == deducted and e["late_earn"] == round(daily - deducted, 2)

    def test_several_late_days_in_a_month(self, monkeypatch):
        _settings(monkeypatch, late=10)
        e = _entry(1000, late_days=3, full_days=2)
        assert (e["late_days"], e["late_ded"], e["late_earn"]) == (3, 300.0, 2700.0)
        assert (e["gross"], e["net"], e["deduction"]) == (5000.0, 4700.0, 300.0)

    def test_deduction_and_pay_add_up_to_the_paisa(self, monkeypatch):
        _settings(monkeypatch, late=10)
        e = _entry(1333.33, late_days=3)
        assert e["late_ded"] == 400.0
        assert round(e["late_ded"] + e["late_earn"], 2) == round(3 * 1333.33, 2)

    def test_a_new_setting_applies_at_once(self, monkeypatch):
        values = _settings(monkeypatch, late=10)
        assert _entry(1000, late_days=1)["late_ded"] == 100.0
        values["late_deduction_pct"] = 15
        assert _entry(1000, late_days=1)["late_ded"] == 150.0

    def test_working_it_out_again_changes_nothing(self, monkeypatch):
        _settings(monkeypatch, late=10)
        att_map, billable = _month(late_days=2, full_days=3)
        first = compute_salary_entry(EMP, "Late Tester", 1000, att_map, billable)
        again = compute_salary_entry(EMP, "Late Tester", 1000, att_map, billable)
        assert first == again and first["late_ded"] == 200.0   # each late day deducted once


class TestTheSetting:
    def test_unset_uses_the_default(self, monkeypatch):
        _settings(monkeypatch, late=None)
        assert cfg.salary_rules().late_deduction_rate == cfg.DEFAULT_LATE_DEDUCTION_PCT / 100

    def test_zero_is_a_setting_not_a_missing_value(self, monkeypatch):
        _settings(monkeypatch, late=0)
        assert cfg.salary_rules().late_deduction_rate == 0.0

    @pytest.mark.parametrize("stored", ["abc", "nan", "inf", 150, -5, 90.5e3])
    def test_a_value_that_is_not_a_percentage_is_never_applied(self, monkeypatch, mocker, stored):
        _settings(monkeypatch, late=stored)
        log = mocker.patch("extensions.app_log.error")
        assert cfg.salary_rules().late_deduction_rate == cfg.DEFAULT_LATE_DEDUCTION_PCT / 100
        assert log.called and "late_deduction_pct" in log.call_args.args

    def test_decimals_are_kept(self, monkeypatch):
        _settings(monkeypatch, late="12.5")
        assert _entry(1000, late_days=1)["late_ded"] == 125.0


class TestThePayslip:
    def test_note_names_the_late_login_deduction(self, monkeypatch):
        _settings(monkeypatch, late=10)
        e = _entry(1000, late_days=2, full_days=1)
        model = payslip_doc.build_model(e, {"name": "Late Tester", "employee_id": EMP}, {}, 2026, 11)
        assert model["pay_lost"] == 200.0   # (net pay vs payroll: TestFromSettingsToPayroll, with PF/PT)
        assert model["late_note"] == ", including 2 late logins at 10% of the day's pay: ₹200.00"
        html = payslip_doc.render_html(model)
        assert "including 2 late logins at 10% of the day&#x27;s pay: Rs. 200.00" in html

    def test_no_note_without_late_days(self, monkeypatch):
        _settings(monkeypatch, late=10)
        e = _entry(1000, full_days=2)
        assert payslip_doc.build_model(e, {}, {}, 2026, 11)["late_note"] == ""


# ── against the database: Settings -> payroll -> every view ─────────────────

def _working_days_last_month():
    from utils.attendance_utils import is_company_working_day
    last = datetime.date.today().replace(day=1) - datetime.timedelta(days=1)
    days = [datetime.date(last.year, last.month, d) for d in range(1, calendar.monthrange(last.year, last.month)[1] + 1)]
    return last.year, last.month, [d for d in days if is_company_working_day(d)]


@pytest.fixture
def late_month(db_engine, seed_employee):
    """Last month: two late days, full days otherwise, Rs. 1,000 a day."""
    year, month, working = _working_days_last_month()
    emp = seed_employee["employee_id"]
    cur = db_engine.cursor()
    cur.execute("INSERT INTO salary_config (employee_id, salary_per_day, monthly_ctc, basic_pct) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT (employee_id) DO UPDATE "
                "SET salary_per_day=EXCLUDED.salary_per_day, monthly_ctc=EXCLUDED.monthly_ctc, "
                "basic_pct=EXCLUDED.basic_pct", (emp, _pay(1000), _pay(26000), _pay(50)))
    cur.execute("DELETE FROM attendance WHERE employee_id=%s AND date BETWEEN %s AND %s",
                (emp, working[0], working[-1]))
    for i, day in enumerate(working):
        cur.execute("INSERT INTO attendance (employee_id, date, login_time, logout_time, status, attendance_type) "
                    "VALUES (%s,%s,'09:40','18:05','Late Login',%s)",
                    (emp, day, "Late - Full Day" if i < 2 else "Full Day"))
    cur.close()
    yield emp, year, month
    _set_late_pct(db_engine, 10)


def _set_late_pct(db_engine, pct):
    cur = db_engine.cursor()
    cur.execute("UPDATE company_settings SET late_deduction_pct=%s", (pct,))
    cur.close()
    invalidate_settings_cache()


def _admin(client, seed_admin):
    with client.session_transaction() as s:
        s["admin_logged_in"], s["admin_username"], s["admin_role"] = True, seed_admin["username"], "admin"


class TestFromSettingsToPayroll:
    def test_payroll_follows_the_setting_and_a_change(self, db_engine, late_month):
        from blueprints.payroll import compute_salary_data_for_month
        emp, year, month = late_month
        _set_late_pct(db_engine, 10)
        e = compute_salary_data_for_month(year, month, employee_ids=[emp])[0]
        assert (e["late_days"], e["late_ded"], e["late_earn"]) == (2, 200.0, 1800.0)
        _set_late_pct(db_engine, 15)
        again = compute_salary_data_for_month(year, month, employee_ids=[emp])[0]
        assert (again["late_ded"], again["late_earn"]) == (300.0, 1700.0)
        assert again["late_days"] == 2   # recalculating doesn't count a late day twice

    def test_saved_in_settings_with_a_company_selected(self, client, seed_admin, db_engine, late_month):
        """The case that could show one percentage and deduct another: with a
        company selected the rules used to go to company_feature_settings,
        which payroll never reads."""
        from blueprints.payroll import compute_salary_data_for_month
        emp, year, month = late_month
        _admin(client, seed_admin)
        cur = db_engine.cursor()
        cur.execute("INSERT INTO companies (name) VALUES ('Late Test Co') RETURNING id")
        cid = cur.fetchone()[0]
        cur.close()
        with client.session_transaction() as s:
            s["active_company_id"] = cid
        try:
            resp = client.post("/save_salary_rules", data={
                "late_deduction_pct": "10", "half_day_deduction_pct": "50", "grace_minutes": "15",
                "holiday_pay": "paid", "leave_pay": "exclude"})
            assert resp.status_code == 302
            invalidate_settings_cache()
            e = compute_salary_data_for_month(year, month, employee_ids=[emp])[0]
            assert e["late_ded"] == 200.0 and e["late_pct"] == "10"
        finally:
            cur = db_engine.cursor()
            cur.execute("DELETE FROM company_feature_settings WHERE company_id=%s", (cid,))
            cur.execute("DELETE FROM companies WHERE id=%s", (cid,))
            cur.close()

    def test_salary_report_shows_the_deduction(self, client, seed_admin, db_engine, late_month):
        emp, year, month = late_month
        _set_late_pct(db_engine, 10)
        _admin(client, seed_admin)
        html = client.get(f"/salary_report?year={year}&month={month}").get_data(as_text=True)
        assert "Late login deduction 10%" in html
        assert "−₹200.00 (10%)" in html
        assert "less the 10% late-login deduction (₹200.00)" in html

    def test_employee_salary_card_gets_the_deduction(self, client, db_engine, late_month):
        emp, year, month = late_month
        _set_late_pct(db_engine, 10)
        with client.session_transaction() as s:
            s["employee_id"], s["employee_name"] = emp, "Test Employee"
        resp = client.get(f"/my_payslip_summary/{year}/{month}")
        assert resp.status_code == 200
        d = resp.get_json()
        assert (d["late_days"], d["late_ded"], d["late_pct"], d["late_earn"]) == (2, 200.0, "10", 1800.0)

    def test_payslip_matches_payroll(self, client, seed_admin, db_engine, late_month):
        from blueprints.payroll import compute_salary_data_for_month
        emp, year, month = late_month
        _set_late_pct(db_engine, 10)
        _admin(client, seed_admin)
        html = client.get(f"/view_payslip/{emp}/{year}/{month}").get_data(as_text=True)
        e = compute_salary_data_for_month(year, month, employee_ids=[emp])[0]
        assert "including 2 late logins at 10% of the day&#x27;s pay: Rs. 200.00" in html
        assert f"{e['net']:,.2f}" in html
