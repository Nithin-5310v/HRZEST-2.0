"""A locked employee is told that check-in is locked and who can unlock it.

Production, 2026-12-04: after four failed face matches the lock answered every
further check-in with just "Face does not match", so one employee retried 14
times in seven minutes without learning they were locked for the day.
"""
from utils.attendance_utils import ATTENDANCE_LOCKOUT_MAX_ATTEMPTS, lockout_message
from utils.helpers.settings import company_today

HELP = "Ask your admin to mark today's attendance."


class TestLockoutMessage:
    def test_names_the_lock_the_cause_and_who_can_help(self):
        assert lockout_message(4, "Face does not match") == (
            "Check-in locked: 4 failed attempts today (Face does not match). " + HELP)

    def test_keeps_only_the_first_sentence_of_the_cause(self):
        msg = lockout_message(5, "Face did not match. Please try again.")
        assert msg == "Check-in locked: 5 failed attempts today (Face did not match). " + HELP
        assert "try again" not in msg

    def test_without_a_cause_or_a_count(self):
        expected = f"Check-in locked: {ATTENDANCE_LOCKOUT_MAX_ATTEMPTS} failed attempts today. " + HELP
        assert lockout_message(None, None) == expected
        assert lockout_message(0, "  ") == expected


class TestLockedCheckIn:
    def test_kiosk_check_in_gets_the_lock_message(self, client, seed_employee, db_engine, mocker, signed_qr):
        mocker.patch("blueprints.attendance.get_auth_config", return_value={
            "fingerprint_enabled": False, "qr_enabled": True,
            "face_enabled": False, "location_enabled": False,
        })
        emp, today = seed_employee["employee_id"], company_today()
        cur = db_engine.cursor()
        cur.execute("DELETE FROM attendance_lockouts WHERE employee_id=%s AND date=%s", (emp, today))
        cur.execute(
            "INSERT INTO attendance_lockouts (employee_id, date, failed_count, locked, lock_reason, locked_at) "
            "VALUES (%s, %s, 4, 1, 'Face does not match', NOW())", (emp, today))
        cur.close()
        try:
            rv = client.post("/attendance", json={"employee_id": signed_qr(emp), "auth_combo": "qr_only"})
            assert rv.status_code == 403
            assert rv.get_json()["msg"] == (
                "Check-in locked: 4 failed attempts today (Face does not match). " + HELP)
        finally:
            cur = db_engine.cursor()
            cur.execute("DELETE FROM attendance_lockouts WHERE employee_id=%s AND date=%s", (emp, today))
            cur.close()
