"""Backend evaluation 2026-12-17, items 1 and 2.

1. /update_salary (and the app's POST /api/salary_config) took the posted
   salary as is: text answered 500, a negative or zero rate was saved, and a
   salary_config row could be made for an employee that doesn't exist.
2. /compoff_settings saved any number: 0 minutes per comp-off day made a
   comp-off day deduct nothing, a negative value added minutes.
"""
import pytest


def _admin_session(client, username, role="admin"):
    with client.session_transaction() as sess:
        sess["admin_logged_in"] = True
        sess["admin_username"] = username
        sess["admin_role"] = role


def _salary_row(db_engine, emp_id):
    cur = db_engine.cursor()
    cur.execute("SELECT salary_per_day FROM salary_config WHERE employee_id=%s", (emp_id,))
    row = cur.fetchone()
    cur.close()
    return row


@pytest.fixture
def no_salary(db_engine, seed_employee):
    cur = db_engine.cursor()
    cur.execute("DELETE FROM salary_config WHERE employee_id IN (%s, 'NOPE404')", (seed_employee["employee_id"],))
    db_engine.commit()
    yield seed_employee
    cur.execute("DELETE FROM salary_config WHERE employee_id IN (%s, 'NOPE404')", (seed_employee["employee_id"],))
    db_engine.commit()
    cur.close()


class TestWebSalary:
    @pytest.mark.parametrize("salary,hike", [("abc", ""), ("-500", ""), ("0", ""), ("nan", ""),
                                             ("99999999", ""), ("800", "15-04-2026")])
    def test_bad_values_save_nothing(self, client, seed_admin, no_salary, db_engine, salary, hike):
        _admin_session(client, seed_admin["username"])
        resp = client.post("/update_salary", data={"emp_id": no_salary["employee_id"], "salary": salary,
                                                   "hike_date": hike})
        assert resp.status_code == 302
        assert _salary_row(db_engine, no_salary["employee_id"]) is None

    def test_unknown_employee_gets_no_row(self, client, seed_admin, no_salary, db_engine):
        _admin_session(client, seed_admin["username"])
        resp = client.post("/update_salary", data={"emp_id": "NOPE404", "salary": "800"})
        assert resp.status_code == 302
        assert _salary_row(db_engine, "NOPE404") is None

    def test_missing_fields_are_not_a_500(self, client, seed_admin):
        _admin_session(client, seed_admin["username"])
        assert client.post("/update_salary", data={}).status_code == 302

    def test_a_good_rate_saves(self, client, seed_admin, no_salary, db_engine):
        _admin_session(client, seed_admin["username"])
        client.post("/update_salary", data={"emp_id": no_salary["employee_id"], "salary": "812.50",
                                            "hike_date": "2026-04-01"})
        # db_engine is a plain psycopg2 connection: pay columns come back
        # encrypted (the app's own connections decrypt them on read).
        from utils.helpers import decrypt_pii
        assert float(decrypt_pii(_salary_row(db_engine, no_salary["employee_id"])[0])) == 812.5


class TestAppSalary:
    def _token(self, client, seed_admin):
        return client.post("/api/login", json={"username": seed_admin["username"],
                                               "password": seed_admin["password"]}).get_json()["token"]

    @pytest.mark.parametrize("salary", ["abc", -5, 0, "1e309"])
    def test_bad_values_are_refused(self, client, seed_admin, no_salary, db_engine, salary):
        token = self._token(client, seed_admin)
        resp = client.post("/api/salary_config", headers={"Authorization": f"Bearer {token}"},
                           json={"employee_id": no_salary["employee_id"], "salary_per_day": salary})
        assert resp.status_code == 400
        assert resp.get_json()["msg"].startswith("Validation error:")
        assert _salary_row(db_engine, no_salary["employee_id"]) is None

    def test_unknown_employee(self, client, seed_admin, no_salary, db_engine):
        token = self._token(client, seed_admin)
        resp = client.post("/api/salary_config", headers={"Authorization": f"Bearer {token}"},
                           json={"employee_id": "NOPE404", "salary_per_day": 800})
        assert resp.status_code == 404
        assert _salary_row(db_engine, "NOPE404") is None


class TestCompoffSettings:
    @pytest.fixture
    def defaults(self, db_engine):
        yield
        cur = db_engine.cursor()
        cur.execute("UPDATE company_settings SET compoff_min_ot_minutes=120, compoff_minutes_per_day=480")
        db_engine.commit()
        cur.close()

    def _saved(self, db_engine):
        cur = db_engine.cursor()
        cur.execute("SELECT compoff_min_ot_minutes, compoff_minutes_per_day FROM company_settings LIMIT 1")
        row = cur.fetchone()
        cur.close()
        return row

    @pytest.mark.parametrize("min_ot,mpd", [("120", "0"), ("120", "-480"), ("-1", "480"), ("abc", "480"),
                                            ("120", "1.5"), ("1441", "480"), ("120", "2000")])
    def test_out_of_range_saves_nothing(self, client, seed_admin, db_engine, defaults, min_ot, mpd):
        _admin_session(client, seed_admin["username"])
        before = self._saved(db_engine)
        resp = client.post("/compoff_settings", data={"min_ot_minutes": min_ot, "minutes_per_day": mpd})
        assert resp.status_code == 302
        assert self._saved(db_engine) == before

    def test_in_range_saves(self, client, seed_admin, db_engine, defaults):
        _admin_session(client, seed_admin["username"])
        client.post("/compoff_settings", data={"min_ot_minutes": "0", "minutes_per_day": "1"})
        assert tuple(self._saved(db_engine)) == (0, 1)
        client.post("/compoff_settings", data={"min_ot_minutes": "1440", "minutes_per_day": "1440"})
        assert tuple(self._saved(db_engine)) == (1440, 1440)


# ── 3. No leave or comp-off overdraft on approval ───────────────────────────
class TestNoOverdraft:
    @pytest.fixture
    def setup(self, client, db_engine, seed_admin, seed_employee):
        import datetime
        cur = db_engine.cursor()
        cur.execute("INSERT INTO leave_types (name, annual_quota, is_paid, is_active) "
                    "VALUES ('Overdraft One', 1, 1, 1) RETURNING id")
        paid = cur.fetchone()[0]
        cur.execute("INSERT INTO leave_types (name, annual_quota, is_paid, is_active) "
                    "VALUES ('Overdraft Unpaid', 0, 0, 1) RETURNING id")
        unpaid = cur.fetchone()[0]
        cur.execute("SELECT id FROM leave_types WHERE name='Comp-off'")
        row = cur.fetchone()
        compoff = row[0] if row else None
        emp = seed_employee["employee_id"]
        cur.execute("DELETE FROM compoff_balance WHERE employee_id=%s", (emp,))
        db_engine.commit()
        made = []
        base = datetime.date.today() + datetime.timedelta(days=40)

        def request(type_id, half=False):
            day = base + datetime.timedelta(days=len(made))
            cur.execute("INSERT INTO leave_requests (employee_id, leave_date, reason, status, leave_type_id, "
                        "is_half_day, half_day_session) VALUES (%s,%s,'test','Pending',%s,%s,%s) RETURNING id",
                        (emp, day, type_id, 1 if half else 0, 'Morning' if half else None))
            lid = cur.fetchone()[0]
            db_engine.commit()
            made.append(lid)
            return lid

        token = client.post("/api/login", json={"username": seed_admin["username"],
                                                "password": seed_admin["password"]}).get_json()["token"]
        yield {"paid": paid, "unpaid": unpaid, "compoff": compoff, "request": request, "emp": emp,
               "headers": {"Authorization": f"Bearer {token}"}}
        cur.execute("DELETE FROM attendance WHERE employee_id=%s AND date >= %s", (emp, base))
        cur.execute("DELETE FROM leave_requests WHERE id = ANY(%s)", (made,))
        cur.execute("DELETE FROM leave_balances WHERE leave_type_id IN (%s, %s)", (paid, unpaid))
        if compoff:
            cur.execute("DELETE FROM leave_balances WHERE leave_type_id=%s AND employee_id=%s", (compoff, emp))
        cur.execute("DELETE FROM compoff_balance WHERE employee_id=%s", (emp,))
        cur.execute("DELETE FROM leave_types WHERE id IN (%s, %s)", (paid, unpaid))
        db_engine.commit()
        cur.close()

    def _approve(self, client, s, lid):
        return client.post(f"/api/leave_requests/{lid}/action", json={"action": "approve"}, headers=s["headers"])

    def _status(self, db_engine, lid):
        cur = db_engine.cursor()
        cur.execute("SELECT status FROM leave_requests WHERE id=%s", (lid,))
        row = cur.fetchone()
        cur.close()
        return row[0]

    def _used(self, db_engine, emp, type_id):
        cur = db_engine.cursor()
        cur.execute("SELECT used_days FROM leave_balances WHERE employee_id=%s AND leave_type_id=%s", (emp, type_id))
        row = cur.fetchone()
        cur.close()
        return float(row[0]) if row else None

    def test_a_paid_type_stops_at_its_quota(self, client, db_engine, setup):
        first, second = setup["request"](setup["paid"]), setup["request"](setup["paid"])
        assert self._approve(client, setup, first).status_code == 200
        resp = self._approve(client, setup, second)
        assert resp.status_code == 409
        assert resp.get_json()["msg"].startswith("Insufficient balance:")
        assert self._status(db_engine, second) == "Pending"          # nothing changed
        assert self._used(db_engine, setup["emp"], setup["paid"]) == 1.0

    def test_a_half_day_fits_the_last_half(self, client, db_engine, setup):
        a, b, c = (setup["request"](setup["paid"], half=True) for _ in range(3))
        assert self._approve(client, setup, a).status_code == 200
        assert self._approve(client, setup, b).status_code == 200
        assert self._approve(client, setup, c).status_code == 409
        assert self._used(db_engine, setup["emp"], setup["paid"]) == 1.0

    def test_unpaid_leave_has_no_balance_to_protect(self, client, db_engine, setup):
        lid = setup["request"](setup["unpaid"])
        assert self._approve(client, setup, lid).status_code == 200

    def test_comp_off_needs_earned_minutes(self, client, db_engine, setup):
        if not setup["compoff"]:
            pytest.skip("no Comp-off leave type in this database")
        first = setup["request"](setup["compoff"])
        assert self._approve(client, setup, first).status_code == 409
        cur = db_engine.cursor()
        cur.execute("INSERT INTO compoff_balance (employee_id, earned_minutes, used_minutes) VALUES (%s, 480, 0)",
                    (setup["emp"],))
        db_engine.commit()
        assert self._approve(client, setup, first).status_code == 200
        cur.execute("SELECT used_minutes FROM compoff_balance WHERE employee_id=%s", (setup["emp"],))
        assert cur.fetchone()[0] == 480
        cur.close()
        second = setup["request"](setup["compoff"])
        assert self._approve(client, setup, second).status_code == 409

    def test_bulk_counts_the_short_ones(self, client, db_engine, setup):
        ids = [setup["request"](setup["paid"]) for _ in range(3)]
        resp = client.post("/api/leave_requests/bulk_action", json={"action": "approve", "ids": ids},
                           headers=setup["headers"])
        body = resp.get_json()
        assert body["done"] == 1 and body["short_balance"] == 2
        assert self._used(db_engine, setup["emp"], setup["paid"]) == 1.0
