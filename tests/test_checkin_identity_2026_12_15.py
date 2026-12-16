"""Security review 2026-12-15: whose face and passkey a check-in trusts.

  - Kiosk passkey enrolment. The face match has no liveness check, so a
    printed or on-screen photo of a colleague passed it, and the passkey it
    let someone enrol then checked in as that colleague indefinitely. A face
    match now only emails a one-time code to the employee's address on file
    (hashed server-side, 10 minutes, single use, 5 tries); face match + that
    code, in the same session, authorise enrolment options once. No email
    on file: HR enrols. The employee is emailed when a kiosk enrolment
    completes.
  - Check-in photo. employees.face_image is the reference face check-in
    matches against. An employee may set it only when none is on file;
    replacing it goes through HR, on the web and in the app.
"""
import io
import json
import os
import re

import pytest
from PIL import Image

import blueprints.auth as auth_module
import utils.face_utils as face_utils
from extensions import app as flask_app, limiter
from tests.conftest import patch_package  # noqa: E402
from tests.test_admin_views_routes import _admin_session
from utils.async_writer import _write_queue
from utils.storage import save_image
from utils.tenant_files import face_photo_path

FACE_VERIFY = "/api/employee/kiosk-enroll-face-verify"
CODE_VERIFY = "/api/employee/kiosk-enroll-code-verify"


def _jpeg(size=(10, 10), color=(120, 120, 120)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG")
    return buf.getvalue()


def _security_event(db_engine, event_type):
    _write_queue.join()
    cur = db_engine.cursor()
    cur.execute("SELECT identifier, extra_json FROM public.security_events WHERE event_type=%s "
                "ORDER BY id DESC LIMIT 1", (event_type,))
    row = cur.fetchone()
    cur.close()
    return row


# ── kiosk passkey enrolment ──────────────────────────────────────────────────

@pytest.fixture
def kiosk(client, seed_employee, db_engine, tmp_path, monkeypatch):
    """TST001 with a photo on file and no passkey, a face matcher that says
    whatever `kiosk.match` says, and an outbox instead of a mail server."""
    registered = tmp_path / "face.jpg"
    registered.write_bytes(_jpeg())
    emp_id = seed_employee["employee_id"]
    cur = db_engine.cursor()
    cur.execute("UPDATE employees SET face_image=%s, fingerprint_credential_id=NULL WHERE employee_id=%s",
                (str(registered), emp_id))
    cur.execute("DELETE FROM login_otp_challenges WHERE kind='kiosk_enroll'")
    cur.close()

    class K:
        match = True
        outbox = []
        emp = emp_id

        def face(self, emp=None, c=None):
            return (c or client).post(FACE_VERIFY, data={
                "employee_id": emp or emp_id, "face_photo": (io.BytesIO(_jpeg()), "f.jpg")})

        def code(self):
            codes = [re.search(r">(\d{6})</div>", html).group(1) for _to, subj, html in self.outbox
                     if "code" in subj.lower()]
            return codes[-1]

        def verify(self, code, c=None, emp=None):
            return (c or client).post(CODE_VERIFY, json={"employee_id": emp or emp_id, "code": code})

        def options(self, c=None):
            return (c or client).get(f"/webauthn/registration-options?emp_id={emp_id}")

        def register(self):
            return client.post("/api/employee/webauthn-register-kiosk",
                               json={"emp_id": emp_id, "credential": {"id": "x"}})

    k = K()
    face_utils._face_enc_cache.clear()
    monkeypatch.setattr(face_utils, "_face_recognition_available", True)
    monkeypatch.setattr(face_utils.face_recognition, "load_image_file", lambda p: "img")
    monkeypatch.setattr(face_utils.face_recognition, "face_encodings", lambda img: ["enc"])
    monkeypatch.setattr(face_utils.face_recognition, "compare_faces",
                        lambda known, test, tolerance=0.5: [k.match])
    monkeypatch.setattr(auth_module, "get_email_config", lambda: {"host": "smtp.test"})
    monkeypatch.setattr(auth_module, "send_email_async",
                        lambda to, subject, html, cfg, **_: k.outbox.append((to, subject, html)))
    yield k
    face_utils._face_enc_cache.clear()
    cur = db_engine.cursor()
    cur.execute("DELETE FROM login_otp_challenges WHERE kind='kiosk_enroll'")
    cur.close()


def _wrong(code):
    return f"{(int(code) + 1) % 1000000:06d}"


class TestKioskEnrolmentCode:
    def test_a_face_match_alone_no_longer_authorises_enrolment(self, client, kiosk):
        resp = kiosk.face()
        assert resp.status_code == 200
        assert resp.get_json() == {"ok": True, "code_sent": True, "email_hint": "e***@test.local"}
        assert kiosk.options().status_code == 403

        [(to, subject, html)] = kiosk.outbox
        code = kiosk.code()
        assert to == "emp@test.local" and "10 minutes" in html
        # The code is only in the email: not in the answer, not in the (signed,
        # readable) session cookie, not stored in the clear.
        assert code not in resp.get_data(as_text=True)
        with client.session_transaction() as sess:
            assert code not in json.dumps(dict(sess), default=str)

    def test_the_code_is_stored_hashed_with_an_expiry(self, kiosk, db_engine):
        kiosk.face()
        cur = db_engine.cursor()
        cur.execute("SELECT code_hash, EXTRACT(EPOCH FROM expires_at - created_at) FROM login_otp_challenges "
                    "WHERE kind='kiosk_enroll' AND username=%s", (kiosk.emp,))
        code_hash, ttl = cur.fetchone()
        cur.close()
        assert kiosk.code() not in code_hash and len(code_hash) == 64
        assert 590 <= ttl <= 610

    def test_face_match_and_the_right_code_authorise_enrolment_once(self, kiosk):
        kiosk.face()
        code = kiosk.code()
        resp = kiosk.verify(code)
        assert resp.status_code == 200 and resp.get_json() == {"ok": True}
        assert kiosk.options().status_code == 200
        assert kiosk.options().status_code == 403           # single use
        assert kiosk.verify(code).status_code == 401         # and so is the code

    def test_the_right_code_without_a_face_match_does_nothing(self, client, kiosk):
        kiosk.face()
        code = kiosk.code()
        with client.session_transaction() as sess:
            sess.pop("wa_kiosk_code_challenge", None)
        resp = kiosk.verify(code)
        assert resp.status_code == 401 and resp.get_json()["restart"] is True
        assert kiosk.options().status_code == 403

    def test_the_code_only_works_in_the_session_that_passed_the_face_match(self, client, kiosk):
        kiosk.face()
        code = kiosk.code()
        other = flask_app.test_client()
        assert kiosk.verify(code, c=other).status_code == 401
        assert kiosk.options(c=other).status_code == 403
        # ... and the kiosk that did pass it still can.
        assert kiosk.verify(code).status_code == 200
        assert kiosk.options().status_code == 200

    def test_the_code_is_for_the_employee_it_was_sent_to(self, kiosk, seed_employee):
        kiosk.face()
        resp = kiosk.verify(kiosk.code(), emp="SOMEONE_ELSE")
        assert resp.status_code == 401
        assert kiosk.options().status_code == 403

    def test_five_wrong_codes_end_it(self, kiosk, db_engine):
        kiosk.face()
        code = kiosk.code()
        for _ in range(4):
            resp = kiosk.verify(_wrong(code))
            assert resp.status_code == 401 and not resp.get_json().get("restart")
        resp = kiosk.verify(_wrong(code))
        assert resp.status_code == 401 and resp.get_json()["restart"] is True
        assert kiosk.verify(code).status_code == 401
        assert kiosk.options().status_code == 403
        cur = db_engine.cursor()
        cur.execute("SELECT COUNT(*) FROM login_otp_challenges WHERE kind='kiosk_enroll'")
        assert cur.fetchone()[0] == 0
        cur.close()
        event = _security_event(db_engine, "webauthn.kiosk_code_failed")
        assert event and event[0] == kiosk.emp

    def test_wrong_codes_stop_new_codes_for_that_employee(self, kiosk, db_engine):
        """Asking for code after code would turn 5 tries each into unlimited
        guesses: wrong codes count per employee, in the sign-in lockout
        table, and 4 of them stop new codes for 15 minutes."""
        kiosk.face()
        code = kiosk.code()
        for _ in range(5):
            kiosk.verify(_wrong(code))
        again = kiosk.face(c=flask_app.test_client())
        assert again.status_code == 429 and "15 minutes" in again.get_json()["msg"]
        assert len(kiosk.outbox) == 1
        cur = db_engine.cursor()
        cur.execute("SELECT failed_count, locked_until > NOW() FROM login_attempts "
                    "WHERE identifier=%s AND attempt_type='kiosk_enroll'", (kiosk.emp,))
        assert cur.fetchone() == (5, True)
        cur.close()

    def test_the_right_code_clears_the_wrong_ones(self, kiosk, db_engine):
        kiosk.face()
        code = kiosk.code()
        kiosk.verify(_wrong(code))
        assert kiosk.verify(code).status_code == 200
        cur = db_engine.cursor()
        cur.execute("SELECT COUNT(*) FROM login_attempts WHERE identifier=%s AND attempt_type='kiosk_enroll'",
                    (kiosk.emp,))
        assert cur.fetchone()[0] == 0
        cur.close()

    def test_an_expired_code_is_refused(self, kiosk, db_engine):
        kiosk.face()
        code = kiosk.code()
        cur = db_engine.cursor()
        cur.execute("UPDATE login_otp_challenges SET expires_at = NOW() - INTERVAL '1 second' "
                    "WHERE kind='kiosk_enroll' AND username=%s", (kiosk.emp,))
        cur.close()
        resp = kiosk.verify(code)
        assert resp.status_code == 401 and resp.get_json()["restart"] is True
        assert kiosk.options().status_code == 403

    def test_the_authorisation_lapses_after_the_window(self, client, kiosk):
        kiosk.face()
        assert kiosk.verify(kiosk.code()).status_code == 200
        with client.session_transaction() as sess:
            sess["wa_face_verified_at"] -= auth_module.KIOSK_FACE_VERIFY_WINDOW_SEC + 1
        assert kiosk.options().status_code == 403

    def test_no_email_on_file_means_hr_enrols(self, kiosk, db_engine):
        cur = db_engine.cursor()
        cur.execute("UPDATE employees SET email=NULL WHERE employee_id=%s", (kiosk.emp,))
        resp = kiosk.face()
        assert resp.status_code == 403
        assert resp.get_json() == {"ok": False, "msg": "Ask HR to enrol your fingerprint."}
        assert kiosk.outbox == [] and kiosk.options().status_code == 403
        cur.execute("SELECT COUNT(*) FROM login_otp_challenges WHERE kind='kiosk_enroll'")
        assert cur.fetchone()[0] == 0
        cur.close()

    def test_an_unknown_id_gets_the_same_answer_as_a_failed_match(self, kiosk, db_engine):
        unknown = kiosk.face(emp="NOPE_NOT_REAL")
        kiosk.match = False
        mismatch = kiosk.face()
        cur = db_engine.cursor()
        cur.execute("UPDATE employees SET face_image=NULL WHERE employee_id=%s", (kiosk.emp,))
        cur.close()
        kiosk.match = True
        no_photo = kiosk.face()
        assert unknown.status_code == mismatch.status_code == no_photo.status_code == 401
        assert unknown.get_json() == mismatch.get_json() == no_photo.get_json()
        assert kiosk.outbox == []

    def test_one_new_code_a_minute_per_employee(self, kiosk):
        assert kiosk.face().status_code == 200
        # Same kiosk asking again: the code already sent still stands.
        again = kiosk.face()
        assert again.status_code == 200 and again.get_json()["code_sent"] is True
        # Another kiosk session: no second code (and no second email) yet.
        assert kiosk.face(c=flask_app.test_client()).status_code == 429
        assert len(kiosk.outbox) == 1

    def test_an_existing_passkey_is_refused_before_any_code_is_sent(self, kiosk, db_engine):
        cur = db_engine.cursor()
        cur.execute("UPDATE employees SET fingerprint_credential_id='existing' WHERE employee_id=%s", (kiosk.emp,))
        cur.close()
        assert kiosk.face().status_code == 409
        assert kiosk.outbox == []

    def test_a_kiosk_enrolment_emails_the_employee_and_is_logged(self, kiosk, db_engine, monkeypatch):
        monkeypatch.setattr(auth_module, "_wa_verify_and_store_registration", lambda *a, **k: (True, None))
        kiosk.face()
        assert kiosk.verify(kiosk.code()).status_code == 200
        assert kiosk.options().status_code == 200
        assert kiosk.register().status_code == 200
        notices = [m for m in kiosk.outbox if "code" not in m[1].lower()]
        [(to, subject, html)] = notices
        assert to == "emp@test.local"
        assert "at the attendance kiosk at" in html and "If this wasn't you, tell HR." in html
        event = _security_event(db_engine, "webauthn.kiosk_enrolled")
        assert event and event[0] == kiosk.emp

    def test_an_admin_enrolment_sends_no_kiosk_notice(self, client, kiosk, seed_admin, monkeypatch):
        monkeypatch.setattr(auth_module, "_wa_verify_and_store_registration", lambda *a, **k: (True, None))
        _admin_session(client, seed_admin["username"])
        assert kiosk.options().status_code == 200
        assert kiosk.register().status_code == 200
        assert kiosk.outbox == []

    def test_the_code_step_is_rate_limited(self, kiosk):
        flask_app.config["RATELIMIT_ENABLED"] = True
        limiter.enabled = True
        limiter.reset()
        try:
            codes = [kiosk.verify("123456").status_code for _ in range(11)]
        finally:
            limiter.reset()
            limiter.enabled = False
            flask_app.config["RATELIMIT_ENABLED"] = False
        assert codes[:10] == [401] * 10 and codes[10] == 429


# ── the check-in photo ───────────────────────────────────────────────────────

@pytest.fixture
def photo(seed_employee, db_engine, monkeypatch):
    """TST001's photo path in this company, kept clear of other tests' files;
    face detection off (the 240 px test image has no face in it)."""
    monkeypatch.setattr(face_utils, "_face_recognition_available", False, raising=False)
    patch_package(monkeypatch, "blueprints.employee_portal", "_face_recognition_available", False, raising=False)
    patch_package(monkeypatch, "blueprints.employees", "_face_recognition_available", False, raising=False)
    with flask_app.test_request_context():
        path = face_photo_path(seed_employee["employee_id"])
    if os.path.exists(path):
        os.remove(path)

    class P:
        emp = seed_employee["employee_id"]
        file = path

        def put_on_file(self):
            save_image(Image.new("RGB", (240, 240), (1, 2, 3)), path)
            cur = db_engine.cursor()
            cur.execute("UPDATE employees SET face_image=%s WHERE employee_id=%s", (path, self.emp))
            cur.close()
            with open(path, "rb") as fh:
                return fh.read()

        def on_file(self):
            cur = db_engine.cursor()
            cur.execute("SELECT face_image FROM employees WHERE employee_id=%s", (self.emp,))
            stored = cur.fetchone()[0]
            cur.close()
            return stored

    yield P()
    if os.path.exists(path):
        os.remove(path)


def _upload(client, url="/update_my_photo", headers=None):
    return client.post(url, content_type="multipart/form-data", headers=headers or {},
                       data={"photo": (io.BytesIO(_jpeg((240, 240), (9, 90, 200))), "me.jpg", "image/jpeg")})


def _employee_session(client, emp_id):
    with client.session_transaction() as sess:
        sess["employee_id"] = emp_id
        sess["role"] = "employee"


class TestOwnCheckInPhoto:
    def test_an_employee_sets_their_first_photo(self, client, photo):
        _employee_session(client, photo.emp)
        resp = _upload(client)
        assert resp.status_code == 302 and "photo_saved=1" in resp.headers["Location"]
        assert photo.on_file() == photo.file and os.path.exists(photo.file)

    def test_an_employee_cannot_replace_the_photo_on_file(self, client, photo, db_engine):
        before = photo.put_on_file()
        _employee_session(client, photo.emp)
        resp = _upload(client)
        assert resp.status_code == 302 and "photo_error=managed_by_hr" in resp.headers["Location"]
        with open(photo.file, "rb") as fh:
            assert fh.read() == before
        event = _security_event(db_engine, "employee.photo_change_refused")
        assert event and event[0] == photo.emp and json.loads(event[1])["channel"] == "web"

    def test_the_profile_page_says_why(self, client, photo):
        _employee_session(client, photo.emp)
        page = client.get("/employee_portal?photo_error=managed_by_hr").get_data(as_text=True)
        assert "Your check-in photo is managed by HR. Ask HR to update it." in page

    def test_the_app_sets_a_first_photo(self, client, photo, seed_employee):
        token = client.post("/api/employee/login", json={
            "employee_id": seed_employee["employee_id"], "password": seed_employee["password"]}).get_json()["token"]
        resp = _upload(client, "/api/employee/photo", {"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200 and resp.get_json()["ok"] is True
        assert photo.on_file() == photo.file

    def test_the_app_cannot_replace_the_photo_on_file(self, client, photo, seed_employee, db_engine):
        before = photo.put_on_file()
        token = client.post("/api/employee/login", json={
            "employee_id": seed_employee["employee_id"], "password": seed_employee["password"]}).get_json()["token"]
        resp = _upload(client, "/api/employee/photo", {"Authorization": f"Bearer {token}"})
        assert resp.status_code == 403
        assert resp.get_json() == {"ok": False, "msg": "Your check-in photo is managed by HR. Ask HR to update it."}
        with open(photo.file, "rb") as fh:
            assert fh.read() == before
        event = _security_event(db_engine, "employee.photo_change_refused")
        assert event and json.loads(event[1])["channel"] == "app"

    def test_hr_still_replaces_it_from_the_employee_page(self, client, photo, seed_admin):
        before = photo.put_on_file()
        _admin_session(client, seed_admin["username"])
        resp = client.post(f"/update_employee_photo/{photo.emp}", content_type="multipart/form-data",
                           data={"face": (io.BytesIO(_jpeg((240, 240), (9, 90, 200))), "f.jpg")},
                           follow_redirects=True)
        assert b"Photo updated" in resp.data
        with open(photo.file, "rb") as fh:
            assert fh.read() != before
