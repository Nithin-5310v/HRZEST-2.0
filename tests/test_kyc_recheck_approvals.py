"""scripts/kyc_recheck_approvals.py: lists approved companies that today's
document checks would not pass, and changes nothing."""
import importlib.util
import json
import os

import pytest

from tests.test_document_verification import _cleanup, _insert_application, _insert_tenant

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GST = "27AAAAA0000A1Z5"
PAN = "AAAAA0000A"
CIN = "U12345MH2020PTC123456"
AUTOMATED = "system:automated_verification"


@pytest.fixture
def recheck():
    spec = importlib.util.spec_from_file_location(
        "kyc_recheck_approvals", os.path.join(REPO_ROOT, "scripts", "kyc_recheck_approvals.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def made(db_engine):
    created = {"tenants": [], "applications": []}
    yield created
    _cleanup(db_engine, created["tenants"], created["applications"])


def _extraction(**overrides):
    result = {"gst_number": GST, "pan": PAN, "cin": CIN, "company_name": "Recheck Co",
              "address": "1 Test St", "legible": True, "confidence": "high"}
    result.update(overrides)
    return result


def _approved(db_engine, made, name, subdomain, ocr, reviewed_by=AUTOMATED, typed_gst=GST,
              tenant_gst=GST, pan=None, cin=None, admin_email=None):
    admin_email = admin_email or f"{subdomain}@test.local"
    tenant_id = _insert_tenant(db_engine, name, subdomain, admin_email=admin_email, gst=tenant_gst, pan=pan, cin=cin)
    made["tenants"].append(tenant_id)
    app_id = _insert_application(db_engine, tenant_id, name, subdomain.replace("-", "_"), admin_email,
                                 gst=typed_gst, doc_review_status="approved")
    made["applications"].append(app_id)
    cur = db_engine.cursor()
    cur.execute("UPDATE att_master.tenant_applications SET reviewed_by=%s, reviewed_at=NOW(), ocr_extraction=%s "
                "WHERE id=%s", (reviewed_by, json.dumps(ocr) if ocr is not None else None, app_id))
    cur.close()
    return app_id


def _reasons(recheck, app_id):
    found = {row["application_id"]: why for row, why in recheck.findings(recheck.approved_rows())}
    return found.get(app_id)


class TestWhatIsListed:
    def test_a_confirmed_automatic_approval_is_not_listed(self, recheck, db_engine, made):
        app_id = _approved(db_engine, made, "Recheck Co", "recheck-ok", _extraction())
        assert _reasons(recheck, app_id) is None

    def test_documents_without_a_company_name(self, recheck, db_engine, made):
        app_id = _approved(db_engine, made, "Recheck Co", "recheck-noname", _extraction(company_name=None))
        assert _reasons(recheck, app_id) == ["documents don't show the company name"]

    def test_documents_without_any_identifier(self, recheck, db_engine, made):
        app_id = _approved(db_engine, made, "Recheck Co", "recheck-noid",
                           _extraction(gst_number=None, pan=None, cin=None), typed_gst=None, tenant_gst=None)
        assert _reasons(recheck, app_id) == ["no GSTIN, PAN or CIN found on the documents"]

    def test_documents_without_the_gstin_the_company_gave(self, recheck, db_engine, made):
        app_id = _approved(db_engine, made, "Recheck Co", "recheck-nogst", _extraction(gst_number=None))
        assert _reasons(recheck, app_id) == ["documents don't show the GSTIN the company gave"]

    def test_an_automatic_approval_with_nothing_read_off_the_documents(self, recheck, db_engine, made):
        app_id = _approved(db_engine, made, "Recheck Co", "recheck-noocr", None)
        assert _reasons(recheck, app_id) == [
            "approved automatically, but nothing read off the documents is on record"]

    def test_a_name_that_is_not_the_one_on_the_documents(self, recheck, db_engine, made):
        app_id = _approved(db_engine, made, "Recheck Co", "recheck-name",
                           _extraction(company_name="Completely Different Traders"))
        assert _reasons(recheck, app_id) == ["typed vs. extracted company name mismatch"]

    def test_an_identifier_that_belongs_to_another_company(self, recheck, db_engine, made):
        other = _insert_tenant(db_engine, "Someone Else Ltd", "recheck-other", admin_email="other@test.local", pan=PAN)
        made["tenants"].append(other)
        app_id = _approved(db_engine, made, "Recheck Co", "recheck-dup", _extraction())
        assert _reasons(recheck, app_id) == ["the PAN on its documents also belongs to another company"]

    def test_a_gstin_changed_after_approval(self, recheck, db_engine, made):
        """Before the GSTIN was locked at approval, a company could change it afterwards. Company
        details saves it on both the company and its application, so it's listed once, not twice."""
        changed = "29AAAAA0000A1Z3"
        app_id = _approved(db_engine, made, "Recheck Co", "recheck-changed", _extraction(),
                           typed_gst=changed, tenant_gst=changed)
        assert _reasons(recheck, app_id) == [
            f"GSTIN on record ({changed}) isn't the one on the documents ({GST})"]

    def test_a_gstin_given_at_sign_up_that_was_never_on_the_documents(self, recheck, db_engine, made):
        """Both differences are listed when the GSTIN on record isn't the one given at sign-up either."""
        given, changed = "29AAAAA0000A1Z3", "07AAAAA0000A1Z9"
        app_id = _approved(db_engine, made, "Recheck Co", "recheck-given", _extraction(),
                           typed_gst=given, tenant_gst=changed)
        assert _reasons(recheck, app_id) == [
            f"GSTIN on record ({changed}) isn't the one on the documents ({GST})",
            "typed vs. extracted GST mismatch"]

    def test_a_gstin_changed_after_a_person_approved(self, recheck, db_engine, made):
        changed = "29AAAAA0000A1Z3"
        app_id = _approved(db_engine, made, "Recheck Co", "recheck-manual", _extraction(),
                           reviewed_by="platform_admin:1", typed_gst=changed, tenant_gst=changed)
        assert _reasons(recheck, app_id) == [
            f"GSTIN on record ({changed}) isn't the one on the documents ({GST})"]

    def test_what_a_person_approved_is_otherwise_theirs_to_judge(self, recheck, db_engine, made):
        """A person may approve on documents the automated review would leave for a person."""
        no_name = _approved(db_engine, made, "Recheck Co", "recheck-manual-noname",
                            _extraction(company_name=None), reviewed_by="platform_admin:1")
        no_ocr = _approved(db_engine, made, "Recheck Co", "recheck-manual-noocr", None,
                           reviewed_by="platform_admin:1")
        assert _reasons(recheck, no_name) is None
        assert _reasons(recheck, no_ocr) is None

    def test_an_application_not_approved_is_not_checked(self, recheck, db_engine, made):
        tenant_id = _insert_tenant(db_engine, "Recheck Co", "recheck-pending", gst=GST)
        made["tenants"].append(tenant_id)
        app_id = _insert_application(db_engine, tenant_id, "Recheck Co", "recheck_pending", "p@test.local", gst=GST)
        made["applications"].append(app_id)
        assert app_id not in {row["application_id"] for row in recheck.approved_rows()}


class TestRun:
    def test_lists_and_exits_1_without_changing_anything(self, recheck, db_engine, made, monkeypatch, capsys):
        app_id = _approved(db_engine, made, "Nameless Recheck Co", "recheck-run",
                           _extraction(company_name=None), admin_email="private-owner@test.local")
        rows = [row for row in recheck.approved_rows() if row["application_id"] == app_id]
        monkeypatch.setattr(recheck, "approved_rows", lambda: rows)
        cur = db_engine.cursor()
        cur.execute("SELECT ta.doc_review_status, ta.reviewed_by, t.status, t.gst_number, t.pan, t.cin "
                    "FROM att_master.tenant_applications ta JOIN att_master.tenants t ON t.id = ta.tenant_id "
                    "WHERE ta.id=%s", (app_id,))
        before = cur.fetchone()

        assert recheck.main([]) == 1

        cur.execute("SELECT ta.doc_review_status, ta.reviewed_by, t.status, t.gst_number, t.pan, t.cin "
                    "FROM att_master.tenant_applications ta JOIN att_master.tenants t ON t.id = ta.tenant_id "
                    "WHERE ta.id=%s", (app_id,))
        assert cur.fetchone() == before
        cur.close()
        out = capsys.readouterr().out
        assert f"application {app_id}  Nameless Recheck Co  (/recheck-run, active)" in out
        assert "documents don't show the company name" in out
        assert "private-owner@test.local" not in out   # names and ids only

    def test_exits_0_when_nothing_is_listed(self, recheck, db_engine, made, monkeypatch, capsys):
        app_id = _approved(db_engine, made, "Recheck Co", "recheck-clean", _extraction())
        rows = [row for row in recheck.approved_rows() if row["application_id"] == app_id]
        monkeypatch.setattr(recheck, "approved_rows", lambda: rows)
        assert recheck.main([]) == 0
        assert "nothing to look at again" in capsys.readouterr().out

    def test_exits_2_when_it_cannot_check(self, recheck, monkeypatch, capsys):
        def broken():
            raise RuntimeError("database unreachable")
        monkeypatch.setattr(recheck, "approved_rows", broken)
        assert recheck.main([]) == 2
        assert "database unreachable" in capsys.readouterr().err
