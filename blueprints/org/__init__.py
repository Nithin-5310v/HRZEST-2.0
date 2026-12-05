# -*- coding: utf-8 -*-
"""Org blueprint -- multi-tenant org self-registration.

Package layout (split from one module; routes register in this order):
  validation     signup field validation: slugs, company/admin fields, mobile, GST
  provisioning   tenant provisioning and portal-ready / payment-confirmation emails
  duplicates     duplicate company / GST / PAN / CIN / admin-email detection and alerts
  applications   signup application lifecycle: OTP, access tokens, approve/reject, documents
  signup_web     web signup routes: get-started, create_org, OTP, profile, documents, status
  company        company verification, registration checklist, company details
  payment        signup payment and trial setup (Razorpay subscription)
  signup_api     mobile/JSON signup API
  leads          public leads and product feedback
"""
from flask import Blueprint

org_bp = Blueprint("org", __name__)


# Route modules -- importing them registers their routes on the blueprint above.
from . import validation, provisioning, duplicates, applications, signup_web, company, payment, signup_api, leads  # noqa: E402,F401

# Re-exported so `blueprints.org.<name>` keeps resolving for existing callers.
from .validation import (  # noqa: E402,F401
    _MOBILE_RE,
    _RESERVED_SUBDOMAINS,
    _clean_mobile,
    _clean_subdomain_slug,
    _slug_for_company,
    _validate_new_tenant_fields,
)
from .provisioning import (  # noqa: E402,F401
    provision_tenant,
    send_payment_confirmation_email,
    send_portal_ready_email,
)
from .duplicates import (  # noqa: E402,F401
    SIGNUP_BLOCKED_MSG,
    signup_block_for,
    _normalize_company_name,
    _record_duplicate_alert,
    check_duplicate_admin_email,
    check_duplicate_cin,
    check_duplicate_gst,
    check_duplicate_name,
    check_duplicate_pan,
)
from .applications import (  # noqa: E402,F401
    _GENERIC_DUPLICATE_MSG,
    _OTP_MAX_ATTEMPTS,
    _OTP_TTL_MINUTES,
    _approve_application_reviewed,
    _generate_otp,
    _reject_application_reviewed,
    _verify_application_access,
    send_application_rejected_email,
    send_org_signup_otp_email,
)
from .signup_web import (  # noqa: E402,F401
    create_org,
)
from .company import (  # noqa: E402,F401
    _load_own_tenant_application,
    registration_checklist,
)
from .leads import (  # noqa: E402,F401
    _enquiry_email,
    _first_name,
)
