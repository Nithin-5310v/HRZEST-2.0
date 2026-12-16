"""Security review 2026-12-15: re-uploading KYC documents swapped approved files.

Each document kind was written to one fixed path, one kind at a time, and the
save stopped at the first missing or invalid file. After approval, an owner
could send just a new registration certificate: it overwrote the approved
file on disk, the request then failed ("Please upload your address proof"),
and the database still said doc_review_status='approved' -- for a document
nobody had reviewed.

Now every document must be present before any is written, each is written
under a new name, the references switch in one UPDATE, and a failed attempt
removes what it wrote. A complete re-upload still restarts the review.
"""
import io
import os
import shutil

import pytest

from tests.signup_flow import FAKE_PDF, FAKE_PNG, company_slug, signup_company

_DOC_COLUMNS = ("doc_registration_cert", "doc_address_proof", "doc_visiting_card", "doc_name_board_photo")


def _drop_company(db_engine, slug):
    schema_name = "att_" + slug.replace("-", "_")
    cur = db_engine.cursor()
    cur.execute(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE')
    cur.execute("DELETE FROM att_master.tenants WHERE db_name=%s", (schema_name,))
    cur.close()


def _documents(db_engine, application_id):
    cur = db_engine.cursor()
    cur.execute(f"SELECT {', '.join(_DOC_COLUMNS)}, doc_review_status "  # nosec B608 -- fixed column names
                "FROM att_master.tenant_applications WHERE id=%s", (application_id,))
    row = cur.fetchone()
    cur.close()
    return list(row[:4]), row[4]


def _on_disk(paths):
    """Each file's stored bytes (encrypted with a fresh nonce on every write,
    so a rewrite of the same content still shows)."""
    out = {}
    for path in paths:
        with open(path, "rb") as fh:
            out[path] = fh.read()
    return out


def _approved_company(client, db_engine, monkeypatch, name):
    from app import init_master_db
    from blueprints.org.applications import _approve_application_reviewed, _fetch_application_row
    from extensions import app as flask_app
    init_master_db()
    slug = company_slug(name)
    _drop_company(db_engine, slug)
    application_id = signup_company(client, monkeypatch, f"{slug}@kyc.test", name)
    with flask_app.test_request_context():
        assert _approve_application_reviewed(_fetch_application_row(application_id), "test-reviewer")[0]
    paths, status = _documents(db_engine, application_id)
    assert status == "approved" and all(paths)
    return slug, application_id, paths


def _upload(client, slug, files):
    return client.post(f"/{slug}/settings/company_verification", data=files,
                       content_type="multipart/form-data", follow_redirects=False)


def _all_four():
    return {
        "registration_cert": (io.BytesIO(FAKE_PDF), "cert-new.pdf"),
        "address_proof": (io.BytesIO(FAKE_PDF), "address-new.pdf"),
        "visiting_card": (io.BytesIO(FAKE_PNG), "card-new.png"),
        "name_board_photo": (io.BytesIO(FAKE_PNG), "board-new.png"),
    }


@pytest.fixture
def cleanup(db_engine):
    made = []
    yield made
    for slug, folder in made:
        _drop_company(db_engine, slug)
        if folder and os.path.basename(os.path.dirname(folder)) == "tenant_applications":
            shutil.rmtree(folder, ignore_errors=True)


def test_a_failed_re_upload_leaves_the_approved_documents_untouched(client, db_engine, monkeypatch, cleanup):
    slug, application_id, paths = _approved_company(client, db_engine, monkeypatch, "Kyc Reupload Partial")
    folder = os.path.dirname(paths[0])
    cleanup.append((slug, folder))
    before = _on_disk(paths)
    listing = sorted(os.listdir(folder))

    # Only one document: refused before anything is written.
    _upload(client, slug, {"registration_cert": (io.BytesIO(FAKE_PDF), "cert-new.pdf")})
    assert _documents(db_engine, application_id) == (paths, "approved")
    assert _on_disk(paths) == before
    assert sorted(os.listdir(folder)) == listing

    # All four, the second one invalid: the first was already written -- and is removed again.
    files = _all_four()
    files["address_proof"] = (io.BytesIO(b"MZ\x90\x00 not a document"), "address.exe")
    _upload(client, slug, files)
    assert _documents(db_engine, application_id) == (paths, "approved")
    assert _on_disk(paths) == before
    assert sorted(os.listdir(folder)) == listing


def test_a_complete_re_upload_replaces_the_set_and_restarts_the_review(client, db_engine, monkeypatch, cleanup):
    import blueprints.org.applications as applications
    slug, application_id, old_paths = _approved_company(client, db_engine, monkeypatch, "Kyc Reupload Complete")
    folder = os.path.dirname(old_paths[0])
    cleanup.append((slug, folder))
    events = []
    monkeypatch.setattr(applications, "log_security_event",
                        lambda event_type, message, **fields: events.append((event_type, fields)))

    _upload(client, slug, _all_four())

    new_paths, status = _documents(db_engine, application_id)
    assert status == "pending_review"
    assert not set(new_paths) & set(old_paths)
    assert all(os.path.exists(p) for p in new_paths)
    assert not any(os.path.exists(p) for p in old_paths)          # nothing left behind unreferenced
    assert [e for e, _ in events] == ["org.kyc_documents_resubmitted"]
    assert events[0][1]["identifier"] == f"application:{application_id}"
