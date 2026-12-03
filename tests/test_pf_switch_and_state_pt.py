# -*- coding: utf-8 -*-
"""PF on/off and Professional Tax by state (owner's request, 2026-12-01).

PF: a company that provides PF sets its own employee and employer rates; one
that doesn't switches PF off -- no PF is deducted and payslips show no PF
lines, and the rates it had typed are kept for when it switches back on.

PT: Professional Tax differs by state. Payroll Settings has the slabs of the
states whose monthly slabs are settled (Telangana, Andhra Pradesh, Karnataka,
Maharashtra, Gujarat), "No Professional Tax", and Custom slabs for any other
state; every slab stays editable. February's amount (Karnataka, Maharashtra:
Rs.300) and separate slabs for women (Maharashtra) are supported.
"""
import datetime
import json

import pytest

from migrations.column_migrations import _run_pf_switch_and_state_pt_migration
from tests.test_admin_views_routes import _admin_session
from tests.test_qa_net_pay import _entry, pay_month  # noqa: F401 -- pay_month is a fixture
from utils import professional_tax as pt
from utils.helpers import encrypt_pii
from utils.salary_utils import apply_statutory_deductions, build_salary_slip_html, payroll_config_from_row

NO_PF = {"pf_employee_pct": 0, "pf_employer_pct": 0, "tds_annual_pct": 0}


def _cfg(state):
    p = pt.PT_PRESETS[state]
    return {**NO_PF, "pt_slabs": p["slabs"], "pt_slabs_women": p["women"], "pt_feb_amount": p["feb"]}


def _pt(state, gross, month=6, woman=False):
    e = apply_statutory_deductions({"spd": 0, "monthly_ctc": 30000, "basic_pct": 50, "full_earn": gross,
                                    "pay_month": month, "pt_women_slab": woman}, _cfg(state))
    return e["pt"]


# ── the state slabs ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("state, gross, month, woman, expected", [
    ("telangana", 15000, 6, False, 0), ("telangana", 18000, 6, False, 150), ("telangana", 25000, 2, False, 200),
    ("andhra_pradesh", 20000, 6, False, 150), ("andhra_pradesh", 20001, 6, False, 200),
    ("karnataka", 24999, 6, False, 0), ("karnataka", 25000, 6, False, 200), ("karnataka", 40000, 2, False, 300),
    ("karnataka", 24999, 2, False, 0),
    ("maharashtra", 7500, 6, False, 0), ("maharashtra", 9000, 6, False, 175), ("maharashtra", 9000, 2, False, 175),
    ("maharashtra", 12000, 6, False, 200), ("maharashtra", 12000, 2, False, 300),
    ("maharashtra", 24000, 6, True, 0), ("maharashtra", 25001, 6, True, 200), ("maharashtra", 30000, 2, True, 300),
    ("gujarat", 12000, 6, False, 0), ("gujarat", 12001, 6, False, 200),
    ("none", 90000, 2, False, 0),
])
def test_state_slabs(state, gross, month, woman, expected):
    assert _pt(state, gross, month, woman) == expected


def test_womens_slabs_only_where_the_state_has_them():
    assert _pt("karnataka", 30000, woman=True) == 200


def test_presets_are_recognised_and_edits_become_custom():
    k = pt.PT_PRESETS["karnataka"]
    assert pt.matching_preset(k["slabs"], None, 300.0) == "karnataka"
    assert pt.matching_preset(k["slabs"], None, None) == "custom"        # February amount removed
    assert pt.matching_preset(pt.TELANGANA_SLABS, None, None) == "telangana"
    assert pt.matching_preset(pt.TELANGANA_SLABS, None, None, preferred="andhra_pradesh") == "andhra_pradesh"


@pytest.mark.parametrize("uptos, amounts, reason", [
    ([], [], "enter at least one slab"),
    (["15000", "12000", ""], ["0", "150", "200"], "must be more than the slab before it"),
    (["abc", ""], ["0", "200"], "must be a number"),
    (["15000", ""], ["0", "2501"], "must be between Rs.0 and Rs.2,500"),
    (["15000", ""], ["-5", "200"], "must be between Rs.0 and Rs.2,500"),
])
def test_bad_slabs_are_refused_with_the_reason(uptos, amounts, reason):
    with pytest.raises(ValueError, match=reason):
        pt.parse_slab_rows(uptos, amounts)


def test_the_last_row_is_and_above_and_empty_rows_are_skipped():
    assert pt.parse_slab_rows(["10000", "", "20000", "99999"], ["0", "", "100", "250"]) == \
        [(10000.0, 0.0), (20000.0, 100.0), (None, 250.0)]


@pytest.mark.parametrize("slabs, legacy", [
    (pt.TELANGANA_SLABS, (15000.0, 20000.0, 150.0, 200.0)),
    (pt.PT_PRESETS["karnataka"]["slabs"], (24999.0, 24999.0, 150.0, 200.0)),
    ([(None, 0.0)], (0.0, 0.0, 0.0, 0.0)),
])
def test_old_three_slab_columns_follow_the_new_slabs(slabs, legacy):
    assert pt.legacy_columns(slabs) == legacy
    exempt, mid_upto, mid, top = legacy
    for gross in (0, 9000, 15000, 18000, 24999, 25000, 60000):
        assert pt.pt_for_slabs(gross, pt.legacy_slabs(exempt, mid_upto, mid, top)) == pt.pt_for_slabs(gross, slabs)


# ── PF on/off ───────────────────────────────────────────────────────────────

ROW = (10, 8, 200, 0, 15000, 15000, 20000, 150)


def test_pf_off_deducts_nothing_and_keeps_the_rates():
    cfg = payroll_config_from_row(ROW + (0,))
    assert cfg["pf_enabled"] is False
    assert (cfg["pf_employee_pct"], cfg["pf_employer_pct"]) == (0.0, 0.0)
    assert (cfg["pf_employee_pct_saved"], cfg["pf_employer_pct_saved"]) == (10.0, 8.0)
    e = apply_statutory_deductions({"spd": 0, "monthly_ctc": 30000, "basic_pct": 50, "full_earn": 30000}, cfg)
    assert e["pf"] == 0.0 and e["pf_employer"] == 0.0


def test_pf_on_uses_the_companys_rates():
    cfg = payroll_config_from_row(ROW + (1,))
    e = apply_statutory_deductions({"spd": 0, "monthly_ctc": 30000, "basic_pct": 50, "full_earn": 30000}, cfg)
    assert e["pf"] == 1500.0 and e["pf_employer"] == 1200.0         # 10% / 8% of the 15,000 cap


def test_payslip_has_no_pf_lines_when_pf_is_off():
    entry = {"spd": 1000, "full_earn": 26000, "monthly_ctc": 26000, "basic_pct": 50, "full_days": 26}
    on = build_salary_slip_html("A", "E1", "a@x.in", "June", 2026, 6, dict(entry),
                                payroll_cfg=payroll_config_from_row(ROW + (1,)), generated_on=datetime.date(2026, 7, 1))
    off = build_salary_slip_html("A", "E1", "a@x.in", "June", 2026, 6, dict(entry),
                                 payroll_cfg=payroll_config_from_row(ROW + (0,)), generated_on=datetime.date(2026, 7, 1))
    assert "Provident Fund (" in on and "Employer PF contribution" in on
    assert "Provident Fund" not in off and "Employer PF" not in off and "Professional Tax" in off


def test_migration_switches_pf_off_only_where_both_rates_were_zero(db_engine):
    cur = db_engine.cursor()
    cur.execute("DELETE FROM payroll_config")
    cur.execute("INSERT INTO payroll_config (pf_employee_pct, pf_employer_pct, professional_tax, tds_annual_pct, "
                "pf_basic_cap, pf_enabled) VALUES (0, 0, 200, 0, 15000, NULL), (12, 0, 200, 0, 15000, NULL)")
    db_engine.commit()
    _run_pf_switch_and_state_pt_migration(cur, db_engine)
    cur.execute("SELECT pf_employee_pct, pf_enabled FROM payroll_config ORDER BY pf_employee_pct")
    assert [(float(a), b) for a, b in cur.fetchall()] == [(0.0, 0), (12.0, 1)]
    cur.execute("UPDATE payroll_config SET pf_enabled=1")           # switched back on later: kept
    db_engine.commit()
    _run_pf_switch_and_state_pt_migration(cur, db_engine)
    cur.execute("SELECT COUNT(*) FROM payroll_config WHERE pf_enabled=1")
    assert cur.fetchone()[0] == 2
    cur.close()


# ── the settings page ───────────────────────────────────────────────────────

FORM = {"pf_enabled": "1", "pf_employee_pct": "12", "pf_employer_pct": "12", "pf_basic_cap": "15000",
        "tds_annual_pct": "0"}


def _saved(db_engine):
    cur = db_engine.cursor()
    cur.execute("SELECT pf_enabled, pf_employee_pct, pf_employer_pct, pt_state, pt_slabs, pt_slabs_women, "
                "pt_feb_amount FROM payroll_config")
    row = cur.fetchone()
    cur.close()
    return row


def _flashes(client):
    with client.session_transaction() as sess:
        return [m for _, m in sess.get("_flashes", [])]


def test_page_offers_the_states_and_the_pf_switch(client, seed_admin):
    _admin_session(client, seed_admin["username"])
    html = client.get("/payroll_settings").get_data(as_text=True)
    assert 'name="pf_enabled"' in html and 'name="pt_state"' in html
    for label in ("Telangana", "Andhra Pradesh", "Karnataka", "Maharashtra", "Gujarat", "No Professional Tax",
                  "Custom slabs"):
        assert label in html, label


def test_saving_a_state_stores_its_slabs(client, seed_admin, db_engine):
    _admin_session(client, seed_admin["username"])
    client.post("/payroll_settings", data={**FORM, "pt_state": "maharashtra",
                                           "pt_upto": ["7500", "10000", ""], "pt_amount": ["0", "175", "200"],
                                           "pt_women_on": "1", "ptw_upto": ["25000", ""], "ptw_amount": ["0", "200"],
                                           "pt_feb_amount": "300"})
    assert "Payroll settings saved." in _flashes(client)
    pf_on, _e, _r, state, slabs, women, feb = _saved(db_engine)
    assert (pf_on, state, float(feb)) == (1, "maharashtra", 300.0)
    assert json.loads(slabs) == [[7500.0, 0.0], [10000.0, 175.0], [None, 200.0]]
    assert json.loads(women) == [[25000.0, 0.0], [None, 200.0]]
    html = client.get("/payroll_settings").get_data(as_text=True)
    assert '<option value="maharashtra" selected>' in html


def test_edited_state_slabs_are_saved_as_custom(client, seed_admin, db_engine):
    _admin_session(client, seed_admin["username"])
    client.post("/payroll_settings", data={**FORM, "pt_state": "karnataka", "pt_upto": ["30000", ""],
                                           "pt_amount": ["0", "200"], "pt_feb_amount": "300"})
    assert _saved(db_engine)[3] == "custom"


def test_switching_pf_off_keeps_the_rates(client, seed_admin, db_engine):
    _admin_session(client, seed_admin["username"])
    client.post("/payroll_settings", data={**FORM, "pf_employee_pct": "10", "pf_employer_pct": "10",
                                           "pt_state": "none", "pt_upto": [""], "pt_amount": ["0"]})
    # Switched off, the browser doesn't send the disabled rate boxes.
    client.post("/payroll_settings", data={"tds_annual_pct": "0", "pt_state": "none",
                                           "pt_upto": [""], "pt_amount": ["0"]})
    pf_on, emp_pct, er_pct = _saved(db_engine)[:3]
    assert (pf_on, float(emp_pct), float(er_pct)) == (0, 10.0, 10.0)
    html = client.get("/payroll_settings").get_data(as_text=True)
    assert 'id="pf_enabled" checked' not in html


@pytest.mark.parametrize("change, reason", [
    ({"pt_upto": ["20000", "15000", ""], "pt_amount": ["0", "150", "200"]}, "must be more than the slab before it"),
    ({"pt_women_on": "1", "ptw_upto": ["x", ""], "ptw_amount": ["0", "200"]}, "Women's Professional Tax"),
    ({"pt_feb_amount": "3000"}, "The February amount must be between"),
    ({"pf_employee_pct": "120"}, "Invalid PF or TDS settings"),
])
def test_bad_settings_are_refused_with_the_reason(client, seed_admin, db_engine, change, reason):
    _admin_session(client, seed_admin["username"])
    data = {**FORM, "pt_state": "custom", "pt_upto": ["15000", ""], "pt_amount": ["0", "200"], **change}
    client.post("/payroll_settings", data=data)
    messages = _flashes(client)
    assert any(m.startswith("Payroll settings not saved.") and reason in m for m in messages), messages


# ── the month's payroll ─────────────────────────────────────────────────────

def test_payroll_uses_the_womens_slabs(db_engine, pay_month):  # noqa: F811 -- the fixture
    emp, year, month = pay_month
    cur = db_engine.cursor()
    p = pt.PT_PRESETS["maharashtra"]
    cur.execute("UPDATE payroll_config SET pt_state='maharashtra', pt_slabs=%s, pt_slabs_women=%s, pt_feb_amount=300",
                (pt.slabs_to_json(p["slabs"]), pt.slabs_to_json(p["women"])))
    cur.execute("UPDATE employees SET gender=%s WHERE employee_id=%s", (encrypt_pii("Male"), emp))
    db_engine.commit()
    man = _entry(emp, year, month)
    assert 10000 < man["earned"] <= 25000
    assert man["pt"] == (300.0 if month == 2 else 200.0)
    cur.execute("UPDATE employees SET gender=%s WHERE employee_id=%s", (encrypt_pii("Female"), emp))
    db_engine.commit()
    cur.close()
    assert _entry(emp, year, month)["pt"] == 0.0
