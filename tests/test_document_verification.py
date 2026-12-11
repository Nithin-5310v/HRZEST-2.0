"""Tests for utils/document_verification.py's automated company-KYC
review pipeline, and blueprints/auth.py's new login gate that requires
doc_review_status='approved' before an admin session can complete.

extract_kyc_fields() (the actual Claude vision call) is always mocked here
-- these tests exercise run_automated_verification()'s branching (approve /
reject-on-duplicate / inconclusive-falls-back-to-manual-queue) and the
login gate, never make a real API call.
"""
import pytest
from extensions import app as flask_app
from utils.auth import generate_password_hash
from tests.conftest import patch_helpers  # noqa: E402


@pytest.fixture(autouse=True)
def _configured_app_url(monkeypatch):
    """provision_tenant() and _reject_application_reviewed() (both called by
    the automated worker with no HTTP request in flight) build portal/status
    links via utils/helpers.py's _safe_app_url(), which only falls back to
    request.host_url when APP_URL is unset -- a RuntimeError outside a
    request. Production always sets APP_URL; the tests must too, or they
    only pass on a machine whose .env happens to define it."""
    patch_helpers(monkeypatch, "_APP_URL", "http://localhost")


def _insert_tenant(db_engine, company_name, subdomain, admin_email="owner@test.local",
                   gst=None, pan=None, cin=None, status="active"):
    cur = db_engine.cursor()
    cur.execute(
        "INSERT INTO att_master.tenants (company_name, subdomain, db_name, admin_email, gst_number, pan, cin, status) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
        (company_name, subdomain, "att_" + subdomain.replace("-", "_"), admin_email, gst, pan, cin, status)
    )
    tenant_id = cur.fetchone()[0]
    cur.close()
    return tenant_id


def _insert_application(db_engine, tenant_id, company_name, admin_username, admin_email,
                        gst=None, doc_review_status="pending_review"):
    cur = db_engine.cursor()
    cur.execute(
        "INSERT INTO att_master.tenant_applications "
        "(company_name, subdomain, admin_username, admin_email, admin_password_hash, access_token_hash, "
        "gst_number, status, doc_review_status, tenant_id, "
        "doc_registration_cert, doc_address_proof, doc_visiting_card, doc_name_board_photo) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,'provisioned',%s,%s,'x','x','x','x') RETURNING id",
        (company_name, admin_username, admin_username, admin_email, generate_password_hash("x"), "tokhash",
         gst, doc_review_status, tenant_id)
    )
    app_id = cur.fetchone()[0]
    cur.close()
    return app_id


def _cleanup(db_engine, tenant_ids, application_ids):
    cur = db_engine.cursor()
    for aid in application_ids:
        cur.execute("DELETE FROM att_master.tenant_applications WHERE id=%s", (aid,))
    for tid in tenant_ids:
        cur.execute("DELETE FROM att_master.tenants WHERE id=%s", (tid,))
    cur.close()


class TestRunAutomatedVerification:
    def test_confident_pass_approves_and_backfills_pan_cin(self, db_engine, monkeypatch):
        import utils.document_verification as dv
        tenant_id = _insert_tenant(db_engine, "Auto Pass Co", "auto-pass-co", gst="27AAAAA0000A1Z5")
        app_id = _insert_application(db_engine, tenant_id, "Auto Pass Co", "auto_pass_admin",
                                     "autopass@test.local", gst="27AAAAA0000A1Z5")
        try:
            monkeypatch.setattr(dv, "extract_kyc_fields", lambda application: (
                {"gst_number": "27AAAAA0000A1Z5", "pan": "AAAAA0000A", "cin": "U12345MH2020PTC123456",
                 "company_name": "Auto Pass Co", "address": "123 Test St", "legible": True,
                 "confidence": "high", "notes": ""},
                None,
            ))
            outcome = dv.run_automated_verification(app_id)
            assert "auto-approved" in outcome

            cur = db_engine.cursor()
            cur.execute("SELECT doc_review_status, reviewed_by FROM att_master.tenant_applications WHERE id=%s", (app_id,))
            row = cur.fetchone()
            assert row[0] == "approved"
            assert row[1] == "system:automated_verification"
            cur.execute("SELECT status, pan, cin FROM att_master.tenants WHERE id=%s", (tenant_id,))
            trow = cur.fetchone()
            assert trow[0] == "active"
            assert trow[1] == "AAAAA0000A"
            assert trow[2] == "U12345MH2020PTC123456"
            cur.close()
        finally:
            _cleanup(db_engine, [tenant_id], [app_id])

    def test_confident_gst_duplicate_rejects_and_suspends(self, db_engine, monkeypatch):
        import utils.document_verification as dv
        existing_tenant_id = _insert_tenant(db_engine, "Original Owner Co", "original-owner-co", gst="27BBBBB0000B1Z5")
        new_tenant_id = _insert_tenant(db_engine, "Copycat Co", "copycat-co")
        app_id = _insert_application(db_engine, new_tenant_id, "Copycat Co", "copycat_admin", "copycat@test.local")
        try:
            monkeypatch.setattr(dv, "extract_kyc_fields", lambda application: (
                {"gst_number": "27BBBBB0000B1Z5", "pan": None, "cin": None,
                 "company_name": "Copycat Co", "address": "456 Test Ave", "legible": True,
                 "confidence": "high", "notes": ""},
                None,
            ))
            outcome = dv.run_automated_verification(app_id)
            assert "auto-rejected" in outcome
            assert "duplicate gst" in outcome

            cur = db_engine.cursor()
            cur.execute("SELECT doc_review_status, rejection_reason FROM att_master.tenant_applications WHERE id=%s", (app_id,))
            row = cur.fetchone()
            assert row[0] == "rejected"
            assert "duplicate" in row[1].lower()
            cur.execute("SELECT status FROM att_master.tenants WHERE id=%s", (new_tenant_id,))
            assert cur.fetchone()[0] == "suspended"
            # The ORIGINAL tenant (the real owner of that GST) must be untouched.
            cur.execute("SELECT status FROM att_master.tenants WHERE id=%s", (existing_tenant_id,))
            assert cur.fetchone()[0] == "active"
            cur.close()
        finally:
            _cleanup(db_engine, [existing_tenant_id, new_tenant_id], [app_id])

    def test_own_tenants_gst_is_not_treated_as_a_duplicate_of_itself(self, db_engine, monkeypatch):
        """Once approved once, gst_number is already on this SAME tenant's
        own row -- a re-run (e.g. a retried job) must not treat that as a
        conflict against itself."""
        import utils.document_verification as dv
        tenant_id = _insert_tenant(db_engine, "Self Match Co", "self-match-co", gst="27CCCCC0000C1Z5")
        app_id = _insert_application(db_engine, tenant_id, "Self Match Co", "selfmatch_admin",
                                     "selfmatch@test.local", gst="27CCCCC0000C1Z5")
        try:
            monkeypatch.setattr(dv, "extract_kyc_fields", lambda application: (
                {"gst_number": "27CCCCC0000C1Z5", "pan": None, "cin": None,
                 "company_name": "Self Match Co", "address": "789 Test Rd", "legible": True,
                 "confidence": "high", "notes": ""},
                None,
            ))
            outcome = dv.run_automated_verification(app_id)
            assert "auto-approved" in outcome
            cur = db_engine.cursor()
            cur.execute("SELECT status FROM att_master.tenants WHERE id=%s", (tenant_id,))
            assert cur.fetchone()[0] == "active"
            cur.close()
        finally:
            _cleanup(db_engine, [tenant_id], [app_id])

    def test_illegible_extraction_leaves_pending_review_for_manual_queue(self, db_engine, monkeypatch):
        import utils.document_verification as dv
        tenant_id = _insert_tenant(db_engine, "Blurry Scan Co", "blurry-scan-co")
        app_id = _insert_application(db_engine, tenant_id, "Blurry Scan Co", "blurry_admin", "blurry@test.local")
        try:
            monkeypatch.setattr(dv, "extract_kyc_fields", lambda application: (
                {"gst_number": None, "pan": None, "cin": None, "company_name": None, "address": None,
                 "legible": False, "confidence": "low", "notes": "scans too dark to read"},
                None,
            ))
            outcome = dv.run_automated_verification(app_id)
            assert "inconclusive" in outcome
            cur = db_engine.cursor()
            cur.execute("SELECT doc_review_status FROM att_master.tenant_applications WHERE id=%s", (app_id,))
            # Untouched -- still exactly what the existing manual queue
            # (blueprints/platform_admin.py's platform_admin_applications_queue())
            # already filters on, zero changes needed there.
            assert cur.fetchone()[0] == "pending_review"
            cur.close()
        finally:
            _cleanup(db_engine, [tenant_id], [app_id])

    def test_extraction_failure_leaves_pending_review(self, db_engine, monkeypatch):
        import utils.document_verification as dv
        tenant_id = _insert_tenant(db_engine, "Api Down Co", "api-down-co")
        app_id = _insert_application(db_engine, tenant_id, "Api Down Co", "apidown_admin", "apidown@test.local")
        try:
            monkeypatch.setattr(dv, "extract_kyc_fields", lambda application: (None, "network timeout"))
            outcome = dv.run_automated_verification(app_id)
            assert "inconclusive" in outcome
            cur = db_engine.cursor()
            cur.execute("SELECT doc_review_status FROM att_master.tenant_applications WHERE id=%s", (app_id,))
            assert cur.fetchone()[0] == "pending_review"
            cur.close()
        finally:
            _cleanup(db_engine, [tenant_id], [app_id])

    def test_typed_vs_extracted_gst_mismatch_is_inconclusive_not_autoreject(self, db_engine, monkeypatch):
        """A typed-vs-document mismatch is a signal for a human, never an
        auto-reject -- a real applicant's own typo shouldn't be treated
        the same as a confirmed duplicate."""
        import utils.document_verification as dv
        tenant_id = _insert_tenant(db_engine, "Typo Co", "typo-co")
        app_id = _insert_application(db_engine, tenant_id, "Typo Co", "typo_admin", "typo@test.local",
                                     gst="27DDDDD0000D1Z5")
        try:
            monkeypatch.setattr(dv, "extract_kyc_fields", lambda application: (
                {"gst_number": "27EEEEE0000E1Z5", "pan": None, "cin": None,  # different from typed
                 "company_name": "Typo Co", "address": "1 Test Ln", "legible": True,
                 "confidence": "high", "notes": ""},
                None,
            ))
            outcome = dv.run_automated_verification(app_id)
            assert "inconclusive" in outcome
            cur = db_engine.cursor()
            cur.execute("SELECT doc_review_status FROM att_master.tenant_applications WHERE id=%s", (app_id,))
            assert cur.fetchone()[0] == "pending_review"
            cur.close()
        finally:
            _cleanup(db_engine, [tenant_id], [app_id])

    def test_not_awaiting_review_is_skipped(self, db_engine, monkeypatch):
        import utils.document_verification as dv
        tenant_id = _insert_tenant(db_engine, "Already Approved Co", "already-approved-co")
        app_id = _insert_application(db_engine, tenant_id, "Already Approved Co", "aa_admin", "aa@test.local",
                                     doc_review_status="approved")
        try:
            called = []
            monkeypatch.setattr(dv, "extract_kyc_fields", lambda application: called.append(1) or (None, "should not be called"))
            outcome = dv.run_automated_verification(app_id)
            assert outcome == "not awaiting review, skipped"
            assert not called
        finally:
            _cleanup(db_engine, [tenant_id], [app_id])


def _submit_documents(application_id):
    """Documents through _save_application_documents(), the function every
    upload route (signup web/API, dashboard, app) calls."""
    from io import BytesIO
    from werkzeug.datastructures import FileStorage, MultiDict
    from blueprints.org.applications import _fetch_application_row, _save_application_documents
    from tests.signup_flow import FAKE_PDF, FAKE_PNG
    files = MultiDict({
        "registration_cert": FileStorage(BytesIO(FAKE_PDF), filename="cert.pdf"),
        "address_proof": FileStorage(BytesIO(FAKE_PDF), filename="address.pdf"),
        "visiting_card": FileStorage(BytesIO(FAKE_PNG), filename="card.png"),
        "name_board_photo": FileStorage(BytesIO(FAKE_PNG), filename="board.png"),
    })
    with flask_app.test_request_context():
        return _save_application_documents(_fetch_application_row(application_id), files)


def _review_state(db_engine, app_id, tenant_id):
    cur = db_engine.cursor()
    cur.execute("SELECT doc_review_status FROM att_master.tenant_applications WHERE id=%s", (app_id,))
    doc_status = cur.fetchone()[0]
    cur.execute("SELECT status FROM att_master.tenants WHERE id=%s", (tenant_id,))
    tenant_status = cur.fetchone()[0]
    cur.close()
    return doc_status, tenant_status


class TestSubmittedDocumentsAreReviewed:
    """Regression: _save_application_documents() used to approve the row in
    the same call, so run_automated_verification() skipped every real
    submission ("not awaiting review") -- the duplicate GST/PAN/CIN check
    never ran, and the platform-admin queue never listed anything."""

    def test_upload_waits_for_review_and_the_duplicate_check_runs(self, db_engine, monkeypatch):
        import utils.document_verification as dv
        owner_id = _insert_tenant(db_engine, "Real Owner Co", "real-owner-co", gst="27CCCCC0000C1Z5")
        tenant_id = _insert_tenant(db_engine, "Fresh Upload Co", "fresh-upload-co")
        app_id = _insert_application(db_engine, tenant_id, "Fresh Upload Co", "fresh_admin", "fresh@test.local",
                                     doc_review_status="pending_documents")
        try:
            assert _submit_documents(app_id) == (True, None)
            # Live while it waits: pending review doesn't block anything.
            assert _review_state(db_engine, app_id, tenant_id) == ("pending_review", "active")

            monkeypatch.setattr(dv, "extract_kyc_fields", lambda application: (
                {"gst_number": "27CCCCC0000C1Z5", "pan": None, "cin": None,
                 "company_name": "Fresh Upload Co", "address": "1 Copy Rd", "legible": True,
                 "confidence": "high", "notes": ""},
                None,
            ))
            assert "auto-rejected" in dv.run_automated_verification(app_id)
            assert _review_state(db_engine, app_id, tenant_id) == ("rejected", "suspended")
        finally:
            _cleanup(db_engine, [owner_id, tenant_id], [app_id])

    def test_reupload_after_rejection_stays_suspended_until_approved(self, db_engine, monkeypatch):
        import utils.document_verification as dv
        tenant_id = _insert_tenant(db_engine, "Second Try Co", "second-try-co", status="suspended")
        app_id = _insert_application(db_engine, tenant_id, "Second Try Co", "second_admin", "second@test.local",
                                     doc_review_status="rejected")
        try:
            assert _submit_documents(app_id) == (True, None)
            assert _review_state(db_engine, app_id, tenant_id) == ("pending_review", "suspended")

            monkeypatch.setattr(dv, "extract_kyc_fields", lambda application: (
                {"gst_number": "27FFFFF0000F1Z5", "pan": None, "cin": None,
                 "company_name": "Second Try Co", "address": "2 Fixed St", "legible": True,
                 "confidence": "high", "notes": ""},
                None,
            ))
            # Even clean documents don't reinstate a suspended company by
            # themselves: approving reinstates it, so a person decides.
            assert dv.run_automated_verification(app_id) == "inconclusive (company is suspended)"
            assert _review_state(db_engine, app_id, tenant_id) == ("pending_review", "suspended")
            from blueprints.org.applications import _approve_application_reviewed
            application = dv._fetch_application_for_verification(app_id)
            assert _approve_application_reviewed(application, "platform_reviewer")[0] is True
            assert _review_state(db_engine, app_id, tenant_id) == ("approved", "active")
        finally:
            _cleanup(db_engine, [tenant_id], [app_id])


_READ_WELL = {"address": "1 Proof Rd", "legible": True, "confidence": "high", "notes": ""}


class TestApprovalNeedsTheDocumentsToConfirmTheCompany:
    """Security review 2026-11-27, item 6. Every check used to look only for
    a contradiction and skip whatever wasn't read off the documents, so a
    legible picture with no GSTIN, PAN, CIN or name on it was approved --
    and approving reinstates a suspended company."""

    def _review(self, db_engine, monkeypatch, slug, extracted, typed_gst=None, tenant_status="active"):
        """Runs the automated review of `slug`'s application on `extracted`
        and returns (outcome, doc_review_status, tenant status, tenant pan, tenant cin)."""
        import utils.document_verification as dv
        tenant_id = _insert_tenant(db_engine, "Proof Co", slug, gst=typed_gst, status=tenant_status)
        app_id = _insert_application(db_engine, tenant_id, "Proof Co", slug.replace("-", "_"),
                                     f"{slug}@test.local", gst=typed_gst)
        try:
            monkeypatch.setattr(dv, "extract_kyc_fields", lambda application: (dict(_READ_WELL, **extracted), None))
            outcome = dv.run_automated_verification(app_id)
            doc_status, status = _review_state(db_engine, app_id, tenant_id)
            cur = db_engine.cursor()
            cur.execute("SELECT pan, cin FROM att_master.tenants WHERE id=%s", (tenant_id,))
            pan, cin = cur.fetchone()
            cur.close()
            return outcome, doc_status, status, pan, cin
        finally:
            _cleanup(db_engine, [tenant_id], [app_id])

    @pytest.mark.parametrize("extracted, why", [
        ({"gst_number": None, "pan": None, "cin": None, "company_name": None},
         "documents don't show the company name"),
        ({"gst_number": None, "pan": None, "cin": None, "company_name": "Proof Co"},
         "no GSTIN, PAN or CIN found on the documents"),
        ({"gst_number": "27NNNNN0000N1Z5", "pan": None, "cin": None, "company_name": None},
         "documents don't show the company name"),
        ({"gst_number": "N/A", "pan": "not visible", "cin": "U1234", "company_name": "Proof Co"},
         "no GSTIN, PAN or CIN found on the documents"),
    ], ids=["nothing", "name-only", "no-name", "not-identifiers"])
    def test_documents_that_dont_confirm_the_company_wait_for_a_person(self, db_engine, monkeypatch,
                                                                       extracted, why):
        outcome, doc_status, status, pan, cin = self._review(db_engine, monkeypatch, "proof-weak", extracted)
        assert outcome == f"inconclusive ({why})"
        assert (doc_status, status, pan, cin) == ("pending_review", "active", None, None)

    def test_the_gstin_the_company_gave_must_be_on_the_documents(self, db_engine, monkeypatch):
        outcome, doc_status, *_ = self._review(
            db_engine, monkeypatch, "proof-gst-missing",
            {"gst_number": None, "pan": None, "cin": "U12345MH2020PTC123456", "company_name": "Proof Co"},
            typed_gst="27GGGGG0000G1Z5")
        assert outcome == "inconclusive (documents don't show the GSTIN the company gave)"
        assert doc_status == "pending_review"

    def test_a_pan_that_isnt_the_one_in_the_gstin_waits_for_a_person(self, db_engine, monkeypatch):
        outcome, doc_status, *_ = self._review(
            db_engine, monkeypatch, "proof-pan-other",
            {"gst_number": "27HHHHH0000H1Z5", "pan": "JJJJJ1111J", "cin": None, "company_name": "Proof Co"},
            typed_gst="27HHHHH0000H1Z5")
        assert outcome == "inconclusive (extracted PAN is not the one in the extracted GSTIN)"
        assert doc_status == "pending_review"

    @pytest.mark.parametrize("read", [{"legible": "false"}, {"confidence": None}, {"confidence": "unsure"}],
                             ids=["legible-as-text", "no-confidence", "unknown-confidence"])
    def test_only_a_clearly_confident_read_counts(self, db_engine, monkeypatch, read):
        outcome, doc_status, *_ = self._review(
            db_engine, monkeypatch, "proof-unsure",
            dict({"gst_number": "27KKKKK0000K1Z5", "pan": None, "cin": None, "company_name": "Proof Co"}, **read))
        assert outcome == "inconclusive (low confidence / illegible)"
        assert doc_status == "pending_review"

    def test_a_suspended_company_is_never_reinstated_automatically(self, db_engine, monkeypatch):
        # e.g. suspended by a platform admin, then documents uploaded again
        outcome, doc_status, status, *_ = self._review(
            db_engine, monkeypatch, "proof-suspended",
            {"gst_number": "27LLLLL0000L1Z5", "pan": "LLLLL0000L", "cin": None, "company_name": "Proof Co"},
            typed_gst="27LLLLL0000L1Z5", tenant_status="suspended")
        assert outcome == "inconclusive (company is suspended)"
        assert (doc_status, status) == ("pending_review", "suspended")

    @pytest.mark.parametrize("extracted, typed_gst, pan, cin", [
        ({"gst_number": None, "pan": None, "cin": "u12345mh2020ptc123456", "company_name": "Proof Co Pvt Ltd"},
         None, None, "U12345MH2020PTC123456"),
        ({"gst_number": "27 MMMMM 0000 M1Z5", "pan": "MMMMM0000M", "cin": None, "company_name": "PROOF CO"},
         "27MMMMM0000M1Z5", "MMMMM0000M", None),
    ], ids=["cin-and-name", "gstin-with-spaces"])
    def test_documents_that_confirm_the_company_are_approved(self, db_engine, monkeypatch,
                                                             extracted, typed_gst, pan, cin):
        outcome, doc_status, status, saved_pan, saved_cin = self._review(
            db_engine, monkeypatch, "proof-good", extracted, typed_gst=typed_gst)
        assert outcome.startswith("auto-approved")
        assert (doc_status, status, saved_pan, saved_cin) == ("approved", "active", pan, cin)


class TestLoginGateBlocksOnlyRejectedDocuments:
    """A new company's admin logs straight into its dashboard and uploads
    the documents from its registration checklist, so documents not yet
    uploaded or still under review never block login -- only rejected
    ones do (auth._kyc_verification_blocks_login)."""

    def _admin_session_login(self, client, subdomain, username, password):
        return client.post(f"/{subdomain}/login", data={"identifier": username, "password": password},
                           follow_redirects=False)

    @pytest.mark.parametrize("doc_review_status", ["pending_documents", "pending_review"])
    def test_login_allowed_while_documents_are_outstanding(self, client, db_engine, monkeypatch, doc_review_status):
        from app import init_master_db
        init_master_db()
        subdomain = "kyc-gate-pending"
        schema = "att_" + subdomain.replace("-", "_")
        cur = db_engine.cursor()
        cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        cur.execute("DELETE FROM att_master.tenants WHERE subdomain=%s", (subdomain,))
        cur.close()
        try:
            from blueprints.org import provision_tenant
            from utils.auth import generate_password_hash as _gph
            with flask_app.app_context():
                ok, error, portal_url, checkin_url = provision_tenant(
                    "KYC Gate Pending Co", subdomain, "kycgate_admin",
                    _gph("Kettle@Orbit-2026"), "kycgate@test.local", subscription_status="trialing",
                )
            assert ok, error
            cur = db_engine.cursor()
            cur.execute("SELECT id FROM att_master.tenants WHERE subdomain=%s", (subdomain,))
            tenant_id = cur.fetchone()[0]
            cur.close()
            app_id = _insert_application(db_engine, tenant_id, "KYC Gate Pending Co", "kycgate_admin",
                                         "kycgate@test.local", doc_review_status=doc_review_status)

            resp = self._admin_session_login(client, subdomain, "kycgate_admin", "Kettle@Orbit-2026")
            assert resp.status_code in (301, 302)
            with client.session_transaction() as sess:
                assert sess.get("admin_logged_in") is True
            _cleanup(db_engine, [], [app_id])
        finally:
            cur = db_engine.cursor()
            cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            cur.execute("DELETE FROM att_master.tenants WHERE subdomain=%s", (subdomain,))
            cur.close()

    def test_login_blocked_once_documents_are_rejected(self, client, db_engine, monkeypatch):
        from app import init_master_db
        init_master_db()
        subdomain = "kyc-gate-rejected"
        schema = "att_" + subdomain.replace("-", "_")
        cur = db_engine.cursor()
        cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        cur.execute("DELETE FROM att_master.tenants WHERE subdomain=%s", (subdomain,))
        cur.close()
        try:
            from blueprints.org import provision_tenant
            from utils.auth import generate_password_hash as _gph
            with flask_app.app_context():
                ok, error, portal_url, checkin_url = provision_tenant(
                    "KYC Gate Rejected Co", subdomain, "kycgatebad_admin",
                    _gph("Kettle@Orbit-2026"), "kycgatebad@test.local", subscription_status="trialing",
                )
            assert ok, error
            cur = db_engine.cursor()
            cur.execute("SELECT id FROM att_master.tenants WHERE subdomain=%s", (subdomain,))
            tenant_id = cur.fetchone()[0]
            cur.close()
            app_id = _insert_application(db_engine, tenant_id, "KYC Gate Rejected Co", "kycgatebad_admin",
                                         "kycgatebad@test.local", doc_review_status="rejected")

            resp = self._admin_session_login(client, subdomain, "kycgatebad_admin", "Kettle@Orbit-2026")
            assert resp.status_code == 200
            assert b"were not approved" in resp.data
            with client.session_transaction() as sess:
                assert not sess.get("admin_logged_in")
            _cleanup(db_engine, [], [app_id])
        finally:
            cur = db_engine.cursor()
            cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            cur.execute("DELETE FROM att_master.tenants WHERE subdomain=%s", (subdomain,))
            cur.close()

    def test_login_succeeds_once_approved(self, client, db_engine, monkeypatch):
        from app import init_master_db
        init_master_db()
        subdomain = "kyc-gate-approved"
        schema = "att_" + subdomain.replace("-", "_")
        cur = db_engine.cursor()
        cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        cur.execute("DELETE FROM att_master.tenants WHERE subdomain=%s", (subdomain,))
        cur.close()
        try:
            from blueprints.org import provision_tenant
            from utils.auth import generate_password_hash as _gph
            with flask_app.app_context():
                ok, error, portal_url, checkin_url = provision_tenant(
                    "KYC Gate Approved Co", subdomain, "kycgateok_admin",
                    _gph("Kettle@Orbit-2026"), "kycgateok@test.local", subscription_status="trialing",
                )
            assert ok, error
            cur = db_engine.cursor()
            cur.execute("SELECT id FROM att_master.tenants WHERE subdomain=%s", (subdomain,))
            tenant_id = cur.fetchone()[0]
            cur.close()
            app_id = _insert_application(db_engine, tenant_id, "KYC Gate Approved Co", "kycgateok_admin",
                                         "kycgateok@test.local", doc_review_status="approved")

            resp = self._admin_session_login(client, subdomain, "kycgateok_admin", "Kettle@Orbit-2026")
            assert resp.status_code in (301, 302)
            with client.session_transaction() as sess:
                assert sess.get("admin_logged_in") is True
            _cleanup(db_engine, [], [app_id])
        finally:
            cur = db_engine.cursor()
            cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            cur.execute("DELETE FROM att_master.tenants WHERE subdomain=%s", (subdomain,))
            cur.close()

    def test_no_application_row_at_all_is_not_blocked(self, client, db_engine, monkeypatch):
        """Platform Admin's own always-free direct-create tenants (and any
        legacy pre-KYC tenant) never get a tenant_applications row at all
        -- must never be blocked by this gate."""
        from app import init_master_db
        init_master_db()
        subdomain = "kyc-gate-no-application"
        schema = "att_" + subdomain.replace("-", "_")
        cur = db_engine.cursor()
        cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        cur.execute("DELETE FROM att_master.tenants WHERE subdomain=%s", (subdomain,))
        cur.close()
        try:
            from blueprints.org import provision_tenant
            from utils.auth import generate_password_hash as _gph
            with flask_app.app_context():
                ok, error, portal_url, checkin_url = provision_tenant(
                    "No Application Co", subdomain, "noapp_admin",
                    _gph("Kettle@Orbit-2026"), "noapp@test.local",
                )
            assert ok, error
            resp = self._admin_session_login(client, subdomain, "noapp_admin", "Kettle@Orbit-2026")
            assert resp.status_code in (301, 302)
            with client.session_transaction() as sess:
                assert sess.get("admin_logged_in") is True
        finally:
            cur = db_engine.cursor()
            cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            cur.execute("DELETE FROM att_master.tenants WHERE subdomain=%s", (subdomain,))
            cur.close()

