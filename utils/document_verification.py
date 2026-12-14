# -*- coding: utf-8 -*-
"""Automated company-KYC document verification (Company Onboarding ->
Trial -> Document Verification -> Subscription Activation, automated-review
follow-up). Reads the 4 documents a self-serve applicant already uploaded
(blueprints/org.py's _save_application_documents()), extracts GST/PAN/CIN/
company name/address via a vision-capable Claude call, cross-checks the
extracted GST/company-name against what was typed at signup, and checks
extracted GST/PAN/CIN for an exact duplicate against every other
already-provisioned tenant.

Unlike utils/email_utils.py's email_queue (a per-tenant-schema table, one
per tenant, drained schema-by-schema), tenant_applications/tenants live
ONLY in the master schema -- there is exactly one queue here, no
per-tenant fan-out needed. Modeled on the same durable
pending/attempts/retry idiom regardless, since silently losing a
verification job would strand a real applicant behind the login gate
blueprints/auth.py's admin_login() now enforces.

Three possible outcomes per application, applied via the same
_approve_application_reviewed()/_reject_application_reviewed() helpers
blueprints/platform_admin.py's human-reviewer routes call:
  - Confident pass, no duplicate -> approved automatically. A pass means
    the documents confirm the company, not merely that nothing on them
    contradicts it: they must show its name and at least one well-formed
    GSTIN, PAN or CIN, plus the GSTIN the company gave if it gave one
    (_not_confirmed). A suspended company is never approved here, since
    approving reinstates it.
  - Confident duplicate (exact GST/PAN/CIN match against a DIFFERENT
    tenant) -> rejected automatically, same suspend+re-upload-link
    recovery path a human rejection already uses.
  - Anything inconclusive (illegible scan, low-confidence extraction, a
    typed-vs-extracted mismatch that isn't a hard duplicate) -> left at
    doc_review_status='pending_review' untouched, which is already
    exactly what blueprints/platform_admin.py's manual queue filters on --
    ambiguous cases fall back to human review with zero changes needed
    there.
"""
import base64
import datetime
import json
import os
import re
import time as _time

from extensions import app_log, log_security_event
from utils.storage import open_private

_POLL_INTERVAL_SEC = 15
_MAX_ATTEMPTS = 3

_DOC_KIND_COLUMNS = {
    "registration_cert": "doc_registration_cert",
    "address_proof": "doc_address_proof",
    "visiting_card": "doc_visiting_card",
    "name_board_photo": "doc_name_board_photo",
}
# Claude's vision input supports these -- notably NOT .bmp (a real allowed
# upload extension for visiting_card/name_board_photo per
# utils/helpers.py's _ALLOWED_IMG_EXT); a .bmp document is simply skipped
# below rather than sent, same effect as the model finding it illegible.
_CLAUDE_VISION_MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}

# The shapes the extracted identifiers must have. Anything else the model
# returns ("N/A", a number with a character missing) counts as not found.
_GSTIN_RE = re.compile(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]")
_PAN_RE = re.compile(r"[A-Z]{5}[0-9]{4}[A-Z]")
_CIN_RE = re.compile(r"[LU][0-9]{5}[A-Z]{2}[0-9]{4}[A-Z]{3}[0-9]{6}")

_EXTRACTION_PROMPT = """You are reviewing scanned business-registration documents submitted by a company during signup to an HR platform. \
You are given, in order: the Company Registration Certificate, Company Address Proof, Company Visiting Card, and Office Name-Board Photo \
(any of these may be missing from the images provided if that document could not be read).

Extract the following fields by reading the documents. If a field genuinely is not present/legible in any document, \
use null for it -- never guess or fabricate a value.

Respond with STRICT JSON ONLY (no markdown fences, no prose before or after), exactly this shape:
{
  "gst_number": "15-character GSTIN or null",
  "pan": "10-character PAN or null",
  "cin": "21-character CIN/company registration number or null",
  "company_name": "company legal name as printed on the documents, or null",
  "address": "registered business address as printed, or null",
  "legible": true or false (false if the scans are too blurry/dark/cropped to confidently read the key identifiers),
  "confidence": "high", "medium", or "low" (your overall confidence in the extracted identifiers),
  "notes": "one short sentence on anything a human reviewer should know, or empty string"
}"""


def _fetch_application_for_verification(application_id):
    from database import get_master_db
    conn = get_master_db()
    cur = conn.cursor(buffered=True)
    cur.execute(
        "SELECT id, company_name, admin_email, gst_number, doc_registration_cert, doc_address_proof, "
        "doc_visiting_card, doc_name_board_photo, doc_review_status, tenant_id, verification_attempts, "
        "(SELECT status FROM tenants WHERE tenants.id=tenant_applications.tenant_id) "
        "FROM tenant_applications WHERE id=%s",
        (application_id,)
    )
    row = cur.fetchone()
    cur.close()
    conn.close()
    if not row:
        return None
    cols = ["id", "company_name", "admin_email", "gst_number", "doc_registration_cert", "doc_address_proof",
            "doc_visiting_card", "doc_name_board_photo", "doc_review_status", "tenant_id", "verification_attempts",
            "tenant_status"]
    return dict(zip(cols, row))


def extract_kyc_fields(application):
    """Reads all 4 stored documents (whichever are present and in a
    Claude-vision-supported format) and returns (result_dict_or_None,
    error_or_None). result_dict matches _EXTRACTION_PROMPT's schema.
    Raises nothing -- callers get a clean (None, error_message) instead,
    same contract shape as utils/storage.py's save_*() functions."""
    from utils.ai_client import call_claude_vision

    images = []
    any_document = False
    for doc_kind, column in _DOC_KIND_COLUMNS.items():
        stored_ref = application.get(column)
        if not stored_ref:
            continue
        ext = os.path.splitext(stored_ref)[1].lower()
        media_type = _CLAUDE_VISION_MEDIA_TYPES.get(ext)
        if not media_type:
            continue  # e.g. a .bmp visiting_card -- not vision-API-supported, skipped
        try:
            data = open_private(stored_ref)
        except Exception as exc:
            app_log.warning("extract_kyc_fields: could not read %s (%s) for application %s: %s",
                            doc_kind, stored_ref, application["id"], exc)
            continue
        b64 = base64.b64encode(data).decode("ascii")
        images.append((media_type, b64))
        any_document = True

    if not any_document:
        return None, "No readable documents to extract from."

    try:
        text_out = call_claude_vision(_EXTRACTION_PROMPT, images, max_tokens=1024, timeout=45)
    except Exception as exc:
        return None, f"Extraction request failed: {exc}"

    json_match = re.search(r"\{.*\}", text_out, re.DOTALL)
    if not json_match:
        return None, "Extraction response was not valid JSON."
    try:
        result = json.loads(json_match.group(0))
    except Exception as exc:
        return None, f"Extraction response JSON parse failed: {exc}"
    return result, None


def _names_roughly_match(typed_name, extracted_name):
    """Same normalize-then-compare idiom blueprints/org.py's
    check_duplicate_name() already uses for legal-suffix-insensitive
    company-name comparison -- reused here rather than reimplemented, to
    keep "does this look like the same company" defined in exactly one
    place. A name missing on either side isn't a mismatch here; approving
    still needs the documents to show one (_not_confirmed)."""
    from blueprints.org import _normalize_company_name
    import difflib
    a, b = _normalize_company_name(typed_name or ""), _normalize_company_name(extracted_name or "")
    if not a or not b:
        return True  # nothing to compare -- don't treat missing data as a mismatch
    if a == b:
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.85


def _identifier(value, pattern):
    """An extracted GSTIN/PAN/CIN without spaces and in capitals, or None
    unless it has exactly that identifier's shape."""
    if not isinstance(value, str):
        return None
    value = re.sub(r"\s+", "", value).upper()
    return value if pattern.fullmatch(value) else None


def extracted_identifiers(result):
    """(GSTIN, PAN, CIN) read off the documents, each None unless well formed."""
    return (_identifier(result.get("gst_number"), _GSTIN_RE), _identifier(result.get("pan"), _PAN_RE),
            _identifier(result.get("cin"), _CIN_RE))


def _contradiction(application, result, gst, pan):
    """(why, log level) when the read isn't confident or contradicts the
    application, else None. A contradiction is a signal for a person, not
    a rejection: a real applicant's own typo, or a slightly different
    rendering of their own company's name, isn't a duplicate."""
    # Exactly true / a known level: a model answering "false" as a string,
    # or leaving confidence out, is not a confident read.
    if result.get("legible") is not True or result.get("confidence") not in ("high", "medium"):
        return "low confidence / illegible", "INFO"
    if application["gst_number"] and gst and application["gst_number"] != gst:
        return "typed vs. extracted GST mismatch", "WARNING"
    # A GSTIN carries its holder's PAN (characters 3-12), so a GSTIN and a
    # different PAN didn't come from one business's documents.
    if gst and pan and gst[2:12] != pan:
        return "extracted PAN is not the one in the extracted GSTIN", "WARNING"
    if not _names_roughly_match(application["company_name"], result.get("company_name")):
        return "typed vs. extracted company name mismatch", "WARNING"
    return None


def _not_confirmed(application, result, gst, pan, cin):
    """Why the documents don't confirm this application well enough to
    approve it without a person, or None when they do.

    Every check before this one only looks for a contradiction, and skips
    anything not read off the documents. So with nothing read off them,
    any legible picture used to pass, and approving it also reinstated a
    suspended company."""
    from blueprints.org import _normalize_company_name
    if application.get("tenant_status") == "suspended":
        # Approving reinstates a suspended company
        # (_approve_application_reviewed). It was suspended by a rejected
        # review or by a platform admin; either way a person decides
        # whether it comes back.
        return "company is suspended"
    if not _normalize_company_name(result.get("company_name") or ""):
        return "documents don't show the company name"
    if not (gst or pan or cin):
        return "no GSTIN, PAN or CIN found on the documents"
    if application["gst_number"] and not gst:
        return "documents don't show the GSTIN the company gave"
    return None


def _left_for_review(application_id, why, level="INFO"):
    """Leaves the application at 'pending_review', which is the platform
    admin's queue, and records why. Returns the worker's outcome."""
    log_security_event(
        "org.automated_verification_inconclusive",
        f"Automated document verification left application {application_id} for a person: {why}",
        level=level, application_id=application_id,
    )
    return f"inconclusive ({why})"


def run_automated_verification(application_id):
    """Orchestrates one application's automated review: extraction ->
    typed-vs-extracted comparison -> duplicate checks -> applies one of
    the three outcomes described in this module's docstring. Returns a
    short human-readable outcome string for logging; never raises (the
    worker's caller already wraps this, but every internal step is also
    defensively try/except'd so a partial failure degrades to "leave for
    manual review" rather than crashing the whole job)."""
    from blueprints.org import (
        check_duplicate_gst, check_duplicate_pan, check_duplicate_cin,
        _approve_application_reviewed, _reject_application_reviewed, _record_duplicate_alert,
    )
    from database import get_master_db

    application = _fetch_application_for_verification(application_id)
    if not application:
        return "application not found"
    if application["doc_review_status"] != "pending_review":
        return "not awaiting review, skipped"

    result, error = extract_kyc_fields(application)

    conn = get_master_db()
    cur = conn.cursor(buffered=True)
    cur.execute(
        "UPDATE tenant_applications SET ocr_extraction=%s WHERE id=%s",
        (json.dumps(result) if result else None, application_id)
    )
    conn.commit()
    cur.close()
    conn.close()

    if error or not result:
        return _left_for_review(application_id, f"extraction failed: {error}")

    extracted_gst, extracted_pan, extracted_cin = extracted_identifiers(result)
    contradiction = _contradiction(application, result, extracted_gst, extracted_pan)
    if contradiction:
        return _left_for_review(application_id, contradiction[0], level=contradiction[1])

    # Hard duplicate detection -- exact match only, against a DIFFERENT
    # tenant than the one this application already provisioned (comparing
    # against itself would always "match" once gst_number/pan/cin get
    # backfilled onto its own tenant row by the approve path below).
    for identifier, checker, match_type in (
        (extracted_gst, check_duplicate_gst, "gst"),
        (extracted_pan, check_duplicate_pan, "pan"),
        (extracted_cin, check_duplicate_cin, "cin"),
    ):
        if not identifier:
            continue
        conflicting = checker(identifier)
        if conflicting and conflicting[0] != application["tenant_id"]:
            _record_duplicate_alert(
                application_id, application["company_name"], application["admin_email"],
                conflicting, match_type=match_type,
            )
            ok, msg = _reject_application_reviewed(
                application, "system:automated_verification",
                f"Automated verification found a duplicate {match_type.upper()} already registered to another company.",
            )
            return f"auto-rejected (duplicate {match_type}): {msg}" if ok else f"auto-reject failed: {msg}"

    # No contradiction and no duplicate; approve only if the documents
    # also confirm the company.
    why = _not_confirmed(application, result, extracted_gst, extracted_pan, extracted_cin)
    if why:
        return _left_for_review(application_id, why)

    ok, msg = _approve_application_reviewed(application, "system:automated_verification")
    if ok and application["tenant_id"]:
        conn = get_master_db()
        cur = conn.cursor(buffered=True)
        cur.execute(
            "UPDATE tenants SET pan=COALESCE(pan, %s), cin=COALESCE(cin, %s) WHERE id=%s",
            (extracted_pan, extracted_cin, application["tenant_id"])
        )
        conn.commit()
        cur.close()
        conn.close()
    return f"auto-approved: {msg}" if ok else f"auto-approve failed: {msg}"


# A job still 'processing' this long after its claim belongs to a worker that died.
_STALE_CLAIM = datetime.timedelta(minutes=30)


def _claim_verification_jobs():
    """Claim up to 5 pending jobs for this worker and return their ids.

    Every gunicorn worker runs this queue, so the claim is one atomic
    statement (SKIP LOCKED: a job another worker is claiming is left to
    it) -- selecting first and marking jobs in later statements let two
    workers verify the same application, with duplicate AI/OCR calls and
    applicant emails (QA SCALE-07). Jobs a crashed worker left in
    'processing' go back to pending first; attempts still cap retries."""
    from database import get_master_db
    now_utc = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    stale_before = now_utc - _STALE_CLAIM
    conn = get_master_db()
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE tenant_applications SET verification_job_status='pending' "
            "WHERE verification_job_status='processing' AND (verification_claimed_at < %s "
            "OR (verification_claimed_at IS NULL AND documents_submitted_at < %s))",
            (stale_before, stale_before),
        )
        cur.execute(
            "UPDATE tenant_applications SET verification_job_status='processing', "
            "verification_attempts=verification_attempts+1, verification_claimed_at=%s "
            "WHERE id IN (SELECT id FROM tenant_applications WHERE verification_job_status='pending' "
            "AND verification_attempts < %s ORDER BY documents_submitted_at LIMIT 5 FOR UPDATE SKIP LOCKED) "
            "RETURNING id",
            (now_utc, _MAX_ATTEMPTS),
        )
        job_ids = [r[0] for r in cur.fetchall()]
        conn.commit()
        cur.close()
        return job_ids
    finally:
        conn.close()


def _document_verification_worker():
    """Background thread, started once in wsgi.py alongside the existing
    email-queue-worker thread -- polls tenant_applications for jobs
    _save_application_documents() enqueued, processes up to 5 per cycle.
    tenant_applications is master-schema-only (unlike email_queue, which
    is per-tenant), so no g.tenant_db switching/schema fan-out is needed
    here -- just a single global queue."""
    from extensions import app
    from database import get_master_db
    while True:
        try:
            with app.app_context():
                job_ids = _claim_verification_jobs()

                for app_id in job_ids:
                    try:
                        outcome = run_automated_verification(app_id)
                        app_log.info("Automated document verification for application %s: %s", app_id, outcome)
                        conn2 = get_master_db()
                        cur2 = conn2.cursor(buffered=True)
                        cur2.execute(
                            "UPDATE tenant_applications SET verification_job_status='done' WHERE id=%s",
                            (app_id,)
                        )
                        conn2.commit()
                        cur2.close()
                        conn2.close()
                    except Exception as exc:
                        app_log.error("Automated document verification failed for application %s: %s", app_id, exc)
                        conn3 = get_master_db()
                        cur3 = conn3.cursor(buffered=True)
                        cur3.execute(
                            "UPDATE tenant_applications SET verification_job_status=%s, verification_error=%s "
                            "WHERE id=%s",
                            ("pending", str(exc)[:500], app_id)
                        )
                        conn3.commit()
                        cur3.close()
                        conn3.close()

                # Attempts exhausted -- give up automating this one,
                # leaves doc_review_status='pending_review' exactly as it
                # already was, so it's already sitting in the existing
                # manual queue with no further action needed here.
                conn4 = get_master_db()
                cur4 = conn4.cursor(buffered=True)
                cur4.execute(
                    "UPDATE tenant_applications SET verification_job_status='failed' "
                    "WHERE verification_job_status='pending' AND verification_attempts >= %s",
                    (_MAX_ATTEMPTS,)
                )
                conn4.commit()
                cur4.close()
                conn4.close()
        except Exception as exc:
            app_log.error("Document verification worker error: %s", exc)
        _time.sleep(_POLL_INTERVAL_SEC)
