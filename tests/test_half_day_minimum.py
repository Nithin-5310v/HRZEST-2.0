"""Half day needs a minimum of hours worked (company setting
half_day_min_hours, default 3 h); under it a checked-out day is Absent."""
import pytest


def _admin_session(client, username):
    with client.session_transaction() as sess:
        sess["admin_logged_in"] = True
        sess["admin_username"] = username
        sess["admin_role"] = "admin"


@pytest.fixture
def restore(db_engine):
    yield
    from utils.helpers import invalidate_settings_cache
    cur = db_engine.cursor()
    cur.execute("UPDATE company_settings SET half_day_min_hours=3, late_deduction_pct=10, "
                "half_day_deduction_pct=50, grace_minutes=15, holiday_pay='paid', leave_pay='exclude'")
    cur.close()
    invalidate_settings_cache()


def test_web_save_and_page(client, seed_admin, db_engine, restore):
    import utils.config as cfg
    _admin_session(client, seed_admin["username"])
    resp = client.post("/save_salary_rules", data={
        "late_deduction_pct": "10", "half_day_deduction_pct": "50", "grace_minutes": "15",
        "holiday_pay": "paid", "leave_pay": "exclude", "half_day_min_hours": "4"})
    assert resp.status_code == 302
    cur = db_engine.cursor()
    cur.execute("SELECT half_day_min_hours FROM company_settings LIMIT 1")
    assert float(cur.fetchone()[0]) == 4.0
    cur.close()
    with client.application.test_request_context():
        assert cfg.half_day_min_minutes() == 240
    html = client.get("/settings?tab=payroll").get_data(as_text=True)
    assert 'name="half_day_min_hours"' in html and 'value="4"' in html
    assert "Minimum for Half Day" in html


def test_web_save_clamps(client, seed_admin, db_engine, restore):
    _admin_session(client, seed_admin["username"])
    client.post("/save_salary_rules", data={"late_deduction_pct": "10", "half_day_deduction_pct": "50",
                                            "grace_minutes": "15", "half_day_min_hours": "30"})
    cur = db_engine.cursor()
    cur.execute("SELECT half_day_min_hours FROM company_settings LIMIT 1")
    assert float(cur.fetchone()[0]) == 8.0
    cur.close()


def test_api_save(client, seed_admin, db_engine, restore):
    login = client.post("/api/login", json={"username": seed_admin["username"], "password": seed_admin["password"]})
    headers = {"Authorization": f"Bearer {login.get_json()['token']}"}
    resp = client.post("/api/settings/salary_rules", json={"half_day_min_hours": 2.5}, headers=headers)
    assert resp.status_code == 200, resp.get_json()
    cur = db_engine.cursor()
    cur.execute("SELECT half_day_min_hours FROM company_settings LIMIT 1")
    assert float(cur.fetchone()[0]) == 2.5
    cur.close()
    bad = client.post("/api/settings/salary_rules", json={"half_day_min_hours": "nan"}, headers=headers)
    assert bad.status_code == 400 and bad.get_json()["msg"].startswith("Validation error:")
