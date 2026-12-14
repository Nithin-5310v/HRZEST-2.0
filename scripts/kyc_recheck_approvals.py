#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""List approved companies whose documents today's checks would not pass.

    python scripts/kyc_recheck_approvals.py

Two things went wrong before they were fixed, and approvals made then still
stand:

* Until PR #474 the automated document review approved a company whose
  documents showed no company name, or no GSTIN, PAN or CIN: its checks only
  looked for contradictions and skipped anything not read off the documents.
  For every automatic approval, this applies today's checks again to what was
  read off the documents at the time (tenant_applications.ocr_extraction).
  Nothing is sent to the AI again.
* Until the GSTIN was locked at approval, an approved company could change its
  GSTIN afterwards. For every approval, automatic or by a person, this lists a
  GSTIN on record that isn't the one read off the documents.

Read only: it changes nothing, and a person decides what to do about each
company, e.g. ask it for clearer documents. Exit code 0 when nothing is listed,
1 when something is, 2 on an error.
"""
import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

AUTOMATED = "system:automated_verification"


def findings(rows):
    """[(row, [why, ...])] for the approvals to look at again. Each row is a
    dict with application_id, company_name, typed_gst, reviewed_by, reviewed_at,
    ocr (dict or None), tenant_id, subdomain, tenant_status and tenant_gst."""
    from blueprints.org import check_duplicate_cin, check_duplicate_gst, check_duplicate_pan
    from utils.document_verification import _contradiction, _not_confirmed, extracted_identifiers

    out = []
    for row in rows:
        why = []
        ocr = row["ocr"]
        if isinstance(ocr, str):
            try:
                ocr = json.loads(ocr)
            except ValueError:
                ocr = None
        ocr = ocr if isinstance(ocr, dict) and ocr else None
        gst = pan = cin = None
        recorded_differs = False
        if ocr:
            gst, pan, cin = extracted_identifiers(ocr)
            recorded_differs = bool(row["tenant_gst"] and gst and row["tenant_gst"].strip().upper() != gst)
            if recorded_differs:
                why.append(f"GSTIN on record ({row['tenant_gst']}) isn't the one on the documents ({gst})")
        if row["reviewed_by"] == AUTOMATED:
            if not ocr:
                why.append("approved automatically, but nothing read off the documents is on record")
            else:
                # The company's suspension at the time isn't on record, so that rule is left out.
                application = {"company_name": row["company_name"], "gst_number": row["typed_gst"],
                               "tenant_status": None}
                contradiction = _contradiction(application, ocr, gst, pan)
                # Company details saves a new GSTIN on the application too, so after a change
                # both differ from the documents: that's already listed above, once.
                said = recorded_differs and (row["typed_gst"] or "").strip().upper() == row["tenant_gst"].strip().upper()
                if contradiction and not (contradiction[0] == "typed vs. extracted GST mismatch" and said):
                    why.append(contradiction[0])
                not_confirmed = _not_confirmed(application, ocr, gst, pan, cin)
                if not_confirmed:
                    why.append(not_confirmed)
                for value, checker, label in ((gst, check_duplicate_gst, "GSTIN"), (pan, check_duplicate_pan, "PAN"),
                                              (cin, check_duplicate_cin, "CIN")):
                    if not value:
                        continue
                    conflicting = checker(value)
                    if conflicting and conflicting[0] != row["tenant_id"]:
                        why.append(f"the {label} on its documents also belongs to another company")
        if why:
            out.append((row, why))
    return out


def approved_rows():
    from database import get_master_db
    conn = get_master_db()
    cur = conn.cursor(buffered=True)
    try:
        cur.execute(
            "SELECT ta.id, ta.company_name, ta.gst_number, ta.reviewed_by, ta.reviewed_at, ta.ocr_extraction, "
            "t.id, t.subdomain, t.status, t.gst_number "
            "FROM tenant_applications ta JOIN tenants t ON t.id = ta.tenant_id "
            "WHERE ta.doc_review_status = 'approved' ORDER BY ta.reviewed_at DESC NULLS LAST, ta.id DESC")
        cols = ("application_id", "company_name", "typed_gst", "reviewed_by", "reviewed_at", "ocr",
                "tenant_id", "subdomain", "tenant_status", "tenant_gst")
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        cur.close()
        conn.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.parse_args(argv)
    try:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(ROOT, ".env"))     # the app's own settings, wherever this is run from
    except Exception:       # nosec B110 -- without python-dotenv, the process environment is used as is
        pass
    try:
        rows = approved_rows()
        found = findings(rows)
    except Exception as exc:
        print(f"Could not check the approvals: {exc}", file=sys.stderr)
        return 2
    if not found:
        print(f"Checked {len(rows)} approved compan{'y' if len(rows) == 1 else 'ies'}: nothing to look at again.")
        return 0
    print(f"{len(found)} of {len(rows)} approved companies to look at again:\n")
    for row, why in found:
        when = row["reviewed_at"].strftime("%Y-%m-%d") if row["reviewed_at"] else "?"
        print(f"application {row['application_id']}  {row['company_name']}  "
              f"(/{row['subdomain']}, {row['tenant_status']})  approved {when} by {row['reviewed_by'] or '?'}")
        for reason in why:
            print(f"    - {reason}")
    print("\nRead only: nothing was changed.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
