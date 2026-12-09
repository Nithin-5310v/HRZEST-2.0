# -*- coding: utf-8 -*-
"""Professional Tax by slab, and rate-limit headers (2026-12-01).

PT (owner's request; Telangana's slabs by default): no PT when the month's
gross pay is up to Rs.15,000, Rs.150 up to Rs.20,000, Rs.200 above. Each
company can change the slabs in Payroll Settings; a company with PT set to
0 keeps paying none.

Rate limits: every rate-limited response states its limit and a 429 says
when to retry, so clients and scanners (e.g. ubserve.com) can see it.
"""
import pytest

from extensions import app as flask_app, limiter
from migrations.column_migrations import _run_pt_slabs_migration
from tests.test_admin_views_routes import _admin_session
from utils.salary_utils import apply_statutory_deductions, payroll_config_from_row, professional_tax_for


# ── the slab rule ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("gross, pt", [
    (0, 0.0), (9000, 0.0), (14999.99, 0.0), (15000, 0.0),        # up to 15,000: none
    (15000.01, 150.0), (17500, 150.0), (20000, 150.0),           # 15,001 - 20,000: 150
    (20000.01, 200.0), (26000, 200.0), (150000, 200.0),          # above 20,000: 200
])
def test_default_slabs(gross, pt):
    assert professional_tax_for(gross) == pt
    assert professional_tax_for(gross, payroll_config_from_row(None)) == pt


def test_company_without_pt_pays_none_in_any_slab():
    cfg = payroll_config_from_row((12, 12, 0, 0, 15000, None, None, None))   # PT 0, slabs not set yet
    assert [professional_tax_for(g, cfg) for g in (10000, 18000, 50000)] == [0.0, 0.0, 0.0]


def test_custom_slabs():
    cfg = payroll_config_from_row((12, 12, 300, 0, 15000, 10000, 25000, 175))
    assert [professional_tax_for(g, cfg) for g in (10000, 10001, 25000, 25001)] == [0.0, 175.0, 175.0, 300.0]


def _entry(full_earn, incentive=0):
    return {"spd": 0, "monthly_ctc": 30000, "basic_pct": 50, "full_earn": full_earn, "late_earn": 0,
            "half_earn": 0, "incentive": incentive}


@pytest.mark.parametrize("earned, pt", [(12000, 0.0), (18000, 150.0), (25000, 200.0)])
def test_payslip_uses_the_months_gross_pay(earned, pt):
    e = apply_statutory_deductions(_entry(earned), {"pf_employee_pct": 0, "pf_employer_pct": 0, "tds_annual_pct": 0})
    assert e["pt"] == pt and e["net"] == earned - pt


def test_incentives_count_towards_the_slab():
    e = apply_statutory_deductions(_entry(14000, incentive=2000),
                                   {"pf_employee_pct": 0, "pf_employer_pct": 0, "tds_annual_pct": 0})
    assert e["earned"] == 16000 and e["pt"] == 150.0


# ── migration and settings ──────────────────────────────────────────────────

def test_migration_keeps_a_zero_pt_company_at_zero(db_engine):
    cur = db_engine.cursor()
    cur.execute("DELETE FROM payroll_config")
    cur.execute("INSERT INTO payroll_config (pf_employee_pct, pf_employer_pct, professional_tax, tds_annual_pct, "
                "pf_basic_cap, pt_exempt_upto, pt_mid_upto, pt_mid_amount) VALUES (12, 12, 0, 0, 15000, NULL, NULL, NULL)")
    db_engine.commit()
    _run_pt_slabs_migration(cur, db_engine)
    cur.execute("SELECT pt_exempt_upto, pt_mid_upto, pt_mid_amount FROM payroll_config")
    assert tuple(float(v) for v in cur.fetchone()) == (15000.0, 20000.0, 0.0)
    cur.execute("UPDATE payroll_config SET professional_tax=200, pt_mid_amount=NULL")
    db_engine.commit()
    _run_pt_slabs_migration(cur, db_engine)
    cur.execute("SELECT pt_mid_amount FROM payroll_config")
    assert float(cur.fetchone()[0]) == 150.0
    cur.close()


# The settings form sends the slabs as rows since PT by state (2026-12-01,
# tests/test_pf_switch_and_state_pt.py); the old three-slab columns are
# still kept up to date from them.
FORM = {"pf_enabled": "1", "pf_employee_pct": "12", "pf_employer_pct": "12", "pf_basic_cap": "15000",
        "tds_annual_pct": "0", "pt_state": "custom",
        "pt_upto": ["15000", "20000", ""], "pt_amount": ["0", "150", "200"]}


def test_settings_page_shows_and_saves_the_slabs(client, seed_admin, db_engine):
    _admin_session(client, seed_admin["username"])
    html = client.get("/payroll_settings").get_data(as_text=True)
    for name in ("pt_state", "pt_upto", "pt_amount", "pt_feb_amount"):
        assert f'name="{name}"' in html, name
    client.post("/payroll_settings", data={**FORM, "pt_upto": ["10000", "25000", ""],
                                           "pt_amount": ["0", "175", "300"]})
    cur = db_engine.cursor()
    cur.execute("SELECT pt_exempt_upto, pt_mid_upto, pt_mid_amount, professional_tax FROM payroll_config")
    assert tuple(float(v) for v in cur.fetchone()) == (10000.0, 25000.0, 175.0, 300.0)
    cur.close()


@pytest.mark.parametrize("change, reason", [
    ({"pt_upto": ["15000", "12000", ""]}, "must be more than the slab before it"),
    ({"pt_amount": ["0", "150", "2600"]}, "must be between Rs.0 and Rs.2,500"),
    ({"pt_upto": ["-1", "20000", ""]}, "must be more than Rs.0"),
])
def test_settings_refuses_bad_slabs_with_the_reason(client, seed_admin, db_engine, change, reason):
    _admin_session(client, seed_admin["username"])
    client.post("/payroll_settings", data={**FORM, **change})
    with client.session_transaction() as sess:
        messages = [m for _, m in sess.get("_flashes", [])]
    assert any(m.startswith("Payroll settings not saved. Invalid Professional Tax slabs:") and reason in m
               for m in messages), messages


# ── rate-limit headers ──────────────────────────────────────────────────────

@pytest.fixture
def limits_on():
    flask_app.config["RATELIMIT_ENABLED"] = True
    limiter.enabled = True
    limiter.reset()
    yield
    limiter.reset()
    limiter.enabled = False
    flask_app.config["RATELIMIT_ENABLED"] = False


def test_rate_limited_routes_state_their_limit_and_when_to_retry(client, limits_on):
    first = client.get("/admin_forgot_password")
    assert first.status_code == 200
    assert first.headers.get("X-RateLimit-Limit") and first.headers.get("X-RateLimit-Remaining") is not None
    for _ in range(10):
        resp = client.get("/admin_forgot_password")
        if resp.status_code == 429:
            break
    assert resp.status_code == 429                  # 5 per minute on forgot-password
    assert int(resp.headers["Retry-After"]) > 0
