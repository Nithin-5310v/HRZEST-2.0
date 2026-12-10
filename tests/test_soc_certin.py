"""CERT-In 6-hour reporting on cases (utils/soc_certin.py): marking a case
reportable, the clock, recording the report, taking the mark back, the
details export, the header count and the console API."""
import datetime
import re

import pytest

from extensions import app as flask_app
from tests import test_soc_console as _console
from tests.test_soc_console import PUBLIC_IP, add_event, audit_actions
from utils import soc_actions, soc_certin, soc_queries

_fresh_soc_state = _console._fresh_soc_state
soc = _console.soc

HOUR = 3600


def new_case(title="Suspicious sign-ins", event_id=None):
    ok, _, cid = soc_actions.create_case(title, "high", "event" if event_id else "manual", event_id,
                                         "Many failed sign-ins, then one success.", "ann", "1.1.1.1")
    assert ok
    return cid


def detail(cid):
    return soc_queries.case_detail(cid)


def notes(cid):
    return [n["body"] for n in detail(cid)["notes"]]


def actions(db, cid):
    return [a for _, a, t in audit_actions(db) if t == f"case:{cid}"]


class TestMark:
    def test_marking_starts_the_six_hour_clock_from_when_it_was_noticed(self, db_engine):
        cid = new_case()
        ok, _ = soc_certin.mark(cid, 3, 2 * HOUR, False, "ann", "1.1.1.1")
        assert ok
        cert = detail(cid)["certin"]
        assert (cert["type"], cert["code"], cert["state"]) == (3, "iii", "due")
        assert 4 * HOUR - 120 <= cert["left_s"] <= 4 * HOUR
        noticed = datetime.datetime.fromisoformat(cert["noticed_at"])
        assert datetime.datetime.fromisoformat(cert["due_at"]) - noticed == datetime.timedelta(hours=6)
        assert cert["reported_at"] is None and cert["personal_data"] is False
        assert any(n.startswith("Marked reportable to CERT-In: Annexure I iii. Unauthorised access") and
                   "2 h before this note" in n for n in notes(cid))
        assert "certin_marked" in actions(db_engine, cid)

    def test_past_six_hours_it_is_overdue(self):
        cid = new_case()
        soc_certin.mark(cid, 11, 7 * HOUR, True, "ann", "1.1.1.1")
        cert = detail(cid)["certin"]
        assert cert["state"] == "overdue" and cert["left_s"] <= -HOUR + 5
        assert detail(cid)["personal_data"] is True and "Personal data is involved." in notes(cid)[-1]

    def test_changing_the_details_is_recorded_as_a_change(self, db_engine):
        cid = new_case()
        soc_certin.mark(cid, 3, 0, False, "ann", "1.1.1.1")
        ok, msg = soc_certin.mark(cid, 12, 600, True, "bob", "1.1.1.1")
        assert ok and msg == "CERT-In details saved."
        assert detail(cid)["certin"]["code"] == "xii"
        assert notes(cid)[-1].startswith("CERT-In details changed: Annexure I xii. Data Leak")
        assert actions(db_engine, cid)[-1] == "certin_updated"

    def test_a_case_with_no_response_yet_is_answered_by_marking_it(self, db_engine):
        cur = db_engine.cursor()
        cur.execute("INSERT INTO att_master.soc_cases (title, severity, created_by) VALUES ('Auto', 'high', "
                    "'system:detections') RETURNING id")
        cid = cur.fetchone()[0]
        soc_certin.mark(cid, 1, 0, False, "ann", "1.1.1.1")
        cur.execute("SELECT first_response_at IS NOT NULL FROM att_master.soc_cases WHERE id=%s", (cid,))
        assert cur.fetchone()[0]
        cur.close()

    @pytest.mark.parametrize("type_no", [0, 21, None, "x", True, 3.5, "-1"])
    def test_the_type_must_be_one_of_annexure_i(self, type_no):
        cid = new_case()
        assert soc_certin.mark(cid, type_no, 0, False, "ann", "1.1.1.1") == (
            False, "Pick the incident type from CERT-In's Annexure I.")
        assert detail(cid)["certin"] is None

    @pytest.mark.parametrize("ago", [-60, 31 * 86400, "soon", None, True, [5]])
    def test_noticed_must_be_now_or_up_to_thirty_days_ago(self, ago):
        cid = new_case()
        ok, msg = soc_certin.mark(cid, 3, ago, False, "ann", "1.1.1.1")
        assert not ok and msg.startswith("Say when the incident was noticed")

    def test_a_string_type_number_is_accepted(self):
        cid = new_case()
        assert soc_certin.mark(cid, "8", "120", False, "ann", "1.1.1.1")[0]
        assert detail(cid)["certin"]["code"] == "viii"

    def test_no_such_case(self):
        assert soc_certin.mark(999999, 3, 0, False, "ann", "1.1.1.1") == (False, "No such case.")

    def test_every_annexure_i_type_is_offered_in_order(self):
        types = soc_certin.meta()["types"]
        assert len(types) == 20 and types[0]["code"] == "i" and types[-1]["code"] == "xx"
        assert [t["no"] for t in types] == list(range(1, 21))
        assert types[10]["label"] == "Data Breach" and types[11]["label"] == "Data Leak"


class TestReported:
    def test_reported_within_six_hours(self, db_engine):
        cid = new_case()
        soc_certin.mark(cid, 3, 5 * HOUR, False, "ann", "1.1.1.1")
        ok, _ = soc_certin.record_report(cid, HOUR, "email", "CERTIn-2026-0042", "bob", "1.1.1.1")
        assert ok
        cert = detail(cid)["certin"]
        assert cert["state"] == "on_time" and cert["left_s"] is None
        assert abs(cert["taken_s"] - 4 * HOUR) <= 5
        assert (cert["channel"], cert["reference"], cert["reported_by"]) == ("email", "CERTIn-2026-0042", "bob")
        assert notes(cid)[-1] == ("Reported to CERT-In by email (reference CERTIn-2026-0042), 4 h after it was "
                                  "noticed: within the 6 hours.")
        assert actions(db_engine, cid)[-1] == "certin_reported"

    def test_reported_late(self):
        cid = new_case()
        soc_certin.mark(cid, 5, 8 * HOUR, False, "ann", "1.1.1.1")
        soc_certin.record_report(cid, 0, "phone", "", "bob", "1.1.1.1")
        cert = detail(cid)["certin"]
        assert cert["state"] == "late" and cert["reference"] is None
        assert notes(cid)[-1].endswith(": 2 h past the 6 hours.")

    def test_a_correction_is_recorded_as_one(self, db_engine):
        cid = new_case()
        soc_certin.mark(cid, 3, HOUR, False, "ann", "1.1.1.1")
        soc_certin.record_report(cid, 0, "phone", None, "bob", "1.1.1.1")
        assert soc_certin.record_report(cid, 0, "email", "ref 7", "bob", "1.1.1.1")[0]
        assert detail(cid)["certin"]["channel"] == "email"
        assert notes(cid)[-1].startswith("Correction: reported to CERT-In by email")
        assert actions(db_engine, cid)[-1] == "certin_report_corrected"

    def test_only_a_case_marked_reportable(self):
        cid = new_case()
        ok, msg = soc_certin.record_report(cid, 0, "email", None, "bob", "1.1.1.1")
        assert not ok and msg.startswith("Mark the case reportable first")

    def test_not_before_it_was_noticed(self):
        cid = new_case()
        soc_certin.mark(cid, 3, HOUR, False, "ann", "1.1.1.1")
        assert soc_certin.record_report(cid, 2 * HOUR, "email", None, "bob", "1.1.1.1") == (
            False, "That is before the incident was noticed.")

    @pytest.mark.parametrize("channel", ["pigeon", None, "", 1])
    def test_how_it_was_reported(self, channel):
        cid = new_case()
        soc_certin.mark(cid, 3, HOUR, False, "ann", "1.1.1.1")
        ok, msg = soc_certin.record_report(cid, 0, channel, None, "bob", "1.1.1.1")
        assert not ok and msg.startswith("Say how it was reported")

    def test_noticed_cannot_move_after_the_report(self):
        cid = new_case()
        soc_certin.mark(cid, 3, 3 * HOUR, False, "ann", "1.1.1.1")
        soc_certin.record_report(cid, 2 * HOUR, "email", None, "bob", "1.1.1.1")
        ok, msg = soc_certin.mark(cid, 3, HOUR, False, "ann", "1.1.1.1")
        assert not ok and "must have been noticed earlier" in msg


class TestUnmark:
    def test_not_reportable_after_all(self, db_engine):
        cid = new_case()
        soc_certin.mark(cid, 1, 0, True, "ann", "1.1.1.1")
        assert soc_certin.unmark(cid, "blocked scan, no Annexure I incident", "bob", "1.1.1.1")[0]
        c = detail(cid)
        assert c["certin"] is None and c["personal_data"] is True          # still a fact about the incident
        assert notes(cid)[-1] == "Not reportable to CERT-In after all: blocked scan, no Annexure I incident"
        assert actions(db_engine, cid)[-1] == "certin_unmarked"

    def test_needs_a_reason(self):
        cid = new_case()
        soc_certin.mark(cid, 1, 0, False, "ann", "1.1.1.1")
        assert not soc_certin.unmark(cid, " x ", "bob", "1.1.1.1")[0]
        assert detail(cid)["certin"] is not None

    def test_a_report_already_sent_stays(self):
        cid = new_case()
        soc_certin.mark(cid, 1, HOUR, False, "ann", "1.1.1.1")
        soc_certin.record_report(cid, 0, "email", None, "bob", "1.1.1.1")
        assert soc_certin.unmark(cid, "changed my mind", "bob", "1.1.1.1") == (
            False, "It was already reported to CERT-In; that record stays.")

    def test_not_marked(self):
        assert soc_certin.unmark(new_case(), "nothing to undo", "bob", "1.1.1.1") == (
            False, "This case is not marked reportable.")


class TestClockAndList:
    def test_the_header_counts_reports_still_owed(self):
        assert soc_certin.clock() == {"pending": 0, "overdue": 0, "next_left_s": None, "case_id": None}
        late, soon, sent = new_case("late"), new_case("soon"), new_case("sent")
        soc_certin.mark(late, 3, 7 * HOUR, False, "ann", "1.1.1.1")
        soc_certin.mark(soon, 3, HOUR, False, "ann", "1.1.1.1")
        soc_certin.mark(sent, 3, 2 * HOUR, False, "ann", "1.1.1.1")
        soc_certin.record_report(sent, 0, "email", None, "bob", "1.1.1.1")
        clock = soc_certin.clock()
        assert (clock["pending"], clock["overdue"], clock["case_id"]) == (2, 1, late)
        assert -HOUR - 5 <= clock["next_left_s"] <= -HOUR + 5
        with flask_app.test_request_context():
            assert soc_queries.pulse()["certin"]["pending"] == 2

    def test_the_certin_list_puts_reports_owed_first(self):
        plain, sent, soon, late = new_case("plain"), new_case("sent"), new_case("soon"), new_case("late")
        soc_certin.mark(sent, 3, 9 * HOUR, False, "ann", "1.1.1.1")
        soc_certin.record_report(sent, 0, "email", None, "bob", "1.1.1.1")
        soc_certin.mark(soon, 3, HOUR, False, "ann", "1.1.1.1")
        soc_certin.mark(late, 3, 7 * HOUR, False, "ann", "1.1.1.1")
        listed = [c["id"] for c in soc_queries.cases("certin")]
        assert listed == [late, soon, sent] and plain not in listed
        everything = {c["id"]: c for c in soc_queries.cases()}
        assert everything[plain]["certin"] is None and everything[soon]["certin"]["state"] == "due"


class TestReport:
    def test_the_details_to_send(self, db_engine):
        eid = add_event(db_engine, "auth.login_success_after_failures", "ERROR", ip=PUBLIC_IP,
                        identifier="jane.doe@acme.com", path="/login", method="POST", message="Signed in after 9 failures",
                        tenant="acme")
        cid = new_case("Account takeover at acme", event_id=eid)
        soc_actions.add_note(cid, "Reset the password and ended every session.", "ann", "1.1.1.1")
        soc_certin.mark(cid, 3, HOUR, True, "ann", "1.1.1.1")
        ok, _, rep = soc_certin.report(cid, "bob", "1.1.1.1")
        assert ok and rep["filename"] == f"certin-case-{cid}.txt"
        text = rep["text"]
        assert text.startswith(f"CERT-In incident report: details from HRZEST SOC case #{cid}\n")
        for line in ("incident@cert-in.org.in", "1800-11-4949", "1800-11-6969", soc_certin.FORM_URL,
                     "  Type (Annexure I): iii. Unauthorised access of IT systems/data",
                     "  Title:             Account takeover at acme",
                     "  Reported:          not yet",
                     "  Personal data:     yes (see PERSONAL DATA below)",
                     "Many failed sign-ins, then one success.",
                     f"  Source event #{eid}:", f"  Source:   {PUBLIC_IP}", "  Request:  POST /login",
                     "  Company:  acme", "  Account:  j***@acme.com",
                     "ann: Reset the password and ended every session.",
                     "PERSONAL DATA", "not verified", "Annexure II"):
            assert line in text, line
        assert "jane.doe@acme.com" not in text
        assert "(4 h 59 min left)" in text or "(5 h left)" in text
        assert "certin_report_exported" in actions(db_engine, cid)

    def test_times_are_given_in_ist_and_utc(self):
        cid = new_case()
        soc_certin.mark(cid, 3, HOUR, False, "ann", "1.1.1.1")
        text = soc_certin.report(cid, "bob", "1.1.1.1")[2]["text"]
        m = re.search(r"  Noticed:           (\S+ \S+) IST \((\S+ \S+) UTC\)", text)
        ist, utc = (datetime.datetime.strptime(x, "%Y-%m-%d %H:%M") for x in m.groups())
        assert ist - utc == datetime.timedelta(hours=5, minutes=30)

    def test_after_reporting_it_says_when_and_how(self):
        cid = new_case()
        soc_certin.mark(cid, 8, 2 * HOUR, False, "ann", "1.1.1.1")
        soc_certin.record_report(cid, 0, "fax", "F-1", "bob", "1.1.1.1")
        text = soc_certin.report(cid, "bob", "1.1.1.1")[2]["text"]
        assert re.search(r"  Reported:          .* UTC\) by fax, reference F-1, recorded by bob: 2 h after noticing, "
                         r"within the 6 hours", text)
        assert "PERSONAL DATA" not in text and "  Personal data:     not marked" in text

    def test_only_for_a_case_marked_reportable(self):
        ok, msg, rep = soc_certin.report(new_case(), "bob", "1.1.1.1")
        assert not ok and rep is None and msg.startswith("Mark the case reportable first")
        assert soc_certin.report(999999, "bob", "1.1.1.1") == (False, "No such case.", None)


class TestCertinApi:
    def test_an_analyst_marks_records_and_exports(self, soc, db_engine):
        cid = new_case()
        c, _ = soc("ann", "analyst")
        r = c.post(f"/socperson/api/cases/{cid}/certin", json={"type": 11, "noticed_ago_s": 600, "personal_data": True})
        assert r.status_code == 200, r.get_json()
        d = c.get(f"/socperson/api/cases/{cid}").get_json()
        assert d["case"]["certin"]["code"] == "xi" and len(d["certin"]["types"]) == 20
        assert d["certin"]["deadline_hours"] == 6 and "not verified" in d["certin"]["dpdp_note"]
        assert c.get("/socperson/api/pulse").get_json()["certin"]["pending"] == 1
        assert [x["id"] for x in c.get("/socperson/api/cases", query_string={"status": "certin"}).get_json()["cases"]] \
            == [cid]
        rep = c.get(f"/socperson/api/cases/{cid}/certin/report").get_json()
        assert "xi. Data Breach" in rep["text"]
        r = c.post(f"/socperson/api/cases/{cid}/certin/reported", json={"reported_ago_s": 0, "channel": "email"})
        assert r.status_code == 200
        assert c.get("/socperson/api/pulse").get_json()["certin"]["pending"] == 0
        r = c.post(f"/socperson/api/cases/{cid}/certin/clear", json={"reason": "too late to take back"})
        assert r.status_code == 400 and "record stays" in r.get_json()["msg"]

    def test_bad_input_is_refused_with_its_reason(self, soc):
        cid = new_case()
        c, _ = soc("ann", "analyst")
        r = c.post(f"/socperson/api/cases/{cid}/certin", json={"type": 99, "noticed_ago_s": 0})
        assert r.status_code == 400 and "Annexure I" in r.get_json()["msg"]
        assert c.get(f"/socperson/api/cases/{cid}/certin/report").status_code == 400
        assert c.get("/socperson/api/cases/999999/certin/report").status_code == 404

    def test_a_viewer_sees_the_clock_but_cannot_change_or_export_it(self, soc):
        cid = new_case()
        soc_certin.mark(cid, 3, 0, False, "ann", "1.1.1.1")
        c, _ = soc("val", "viewer")
        assert c.get(f"/socperson/api/cases/{cid}").get_json()["case"]["certin"]["state"] == "due"
        assert c.post(f"/socperson/api/cases/{cid}/certin", json={"type": 1, "noticed_ago_s": 0}).status_code == 403
        assert c.post(f"/socperson/api/cases/{cid}/certin/reported",
                      json={"reported_ago_s": 0, "channel": "email"}).status_code == 403
        assert c.post(f"/socperson/api/cases/{cid}/certin/clear", json={"reason": "no"}).status_code == 403
        assert c.get(f"/socperson/api/cases/{cid}/certin/report").status_code == 403

    def test_the_script_is_served_only_to_a_session(self, soc):
        assert flask_app.test_client().get("/socperson/assets/soc-certin.js").status_code == 404
        c, _ = soc("val", "viewer")
        assert c.get("/socperson/assets/soc-certin.js").status_code == 200
