"""Each dashboard card counts exactly what the page it opens lists
(blueprints/admin_views/dashboard.py today_counts)."""
import datetime
import re

import pytest

EMPS = ("DCC001", "DCC002", "DCC003", "DCC004")


def _admin_session(client, username):
    with client.session_transaction() as sess:
        sess["admin_logged_in"] = True
        sess["admin_username"] = username
        sess["admin_role"] = "admin"


@pytest.fixture
def day(db_engine):
    """An on-time, a late, a half-day login, and one on approved leave (a
    day row with no check-in)."""
    today = datetime.date.today()
    cur = db_engine.cursor()
    for emp in EMPS:
        cur.execute("INSERT INTO employees (employee_id, name) VALUES (%s,%s) ON CONFLICT (employee_id) DO NOTHING",
                    (emp, f"Card {emp}"))
    for emp, login, status, att_type in (
            ("DCC001", "09:00", "Full Day Login", None),
            ("DCC002", "09:40", "Late Login", None),
            ("DCC003", "13:30", "Half Day Login", None),
            ("DCC004", None, None, "Approved Leave")):
        cur.execute("INSERT INTO attendance (employee_id, date, login_time, status, attendance_type) "
                    "VALUES (%s,%s,%s,%s,%s) ON CONFLICT (employee_id, date) DO UPDATE SET "
                    "login_time=EXCLUDED.login_time, status=EXCLUDED.status, attendance_type=EXCLUDED.attendance_type",
                    (emp, today, login, status, att_type))
    yield today
    for emp in EMPS:
        cur.execute("DELETE FROM attendance WHERE employee_id=%s", (emp,))
        cur.execute("DELETE FROM employees WHERE employee_id=%s", (emp,))
    cur.close()


def _page_count(client, path):
    html = client.get(path).get_data(as_text=True)
    return int(re.search(r'<strong data-live-count="\w+">(\d+)</strong>', html).group(1)), html


def test_cards_match_pages(client, seed_admin, day):
    _admin_session(client, seed_admin["username"])
    live = client.get("/api/dashboard_live").get_json()
    present, _ = _page_count(client, "/today_present")
    late, late_html = _page_count(client, "/today_late")
    absent, absent_html = _page_count(client, "/today_absent")
    assert live["present"] == present
    assert live["late"] == late
    assert live["absent"] == absent == live["total"] - live["present"]
    assert "Card DCC003" in late_html                      # a half-day login is late too
    assert "Card DCC004" in absent_html and "Approved Leave" in absent_html


def test_today_counts_helper(client, seed_admin, day):
    from database import get_db_connection
    from blueprints.admin_views.dashboard import today_counts
    with client.application.test_request_context():
        db = get_db_connection()
        cur = db.cursor()
        total, present, late = today_counts(cur, day, None)
        cur.close()
        db.close()
    assert present >= 3 and late >= 2 and total >= 4


def test_cards_open_their_pages_with_live_counts(client, seed_admin):
    _admin_session(client, seed_admin["username"])
    html = client.get("/admin").get_data(as_text=True)
    for key in ("total", "present", "absent", "late", "ot"):
        assert f'data-card-nav="{key}"' in html
    assert html.count("data-live-stat") == 5 and 'id="statOt"' in html
    assert "live-counts.js" in html and "live-counts.css" in html
    page = client.get("/today_present").get_data(as_text=True)
    assert 'data-live-page="20"' in page and "data-live-rows" in page and "lc-vt-target" in page


def test_ot_card_matches_page_across_months(client, seed_admin, seed_employee, db_engine):
    """A request for next month is pending too: the card counts it and the
    OT page lists it on the current month."""
    from utils.helpers import encrypt_amount
    nxt = datetime.date.today().replace(day=1) + datetime.timedelta(days=40)
    cur = db_engine.cursor()
    cur.execute("INSERT INTO overtime_records (employee_id, date, shift_end, actual_logout, ot_minutes, ot_pay, "
                "status, requested_by_employee, employee_reason, requested_minutes) "
                "VALUES ('TST001',%s,'18:00','18:00',0,%s,'Pending',1,'Next month launch',120) RETURNING id",
                (nxt, encrypt_amount(0)))
    oid = cur.fetchone()[0]
    try:
        _admin_session(client, seed_admin["username"])
        live = client.get("/api/dashboard_live").get_json()
        page = client.get("/overtime").get_data(as_text=True)
        shown = int(re.search(r'data-live-count="ot">(\d+)<', page).group(1))
        assert live["pending_ot"] == shown >= 1
        assert "Next month launch" in page and f'data-row-key="{oid}|Pending|0"' in page
    finally:
        cur.execute("DELETE FROM overtime_records WHERE id=%s", (oid,))
        cur.close()
