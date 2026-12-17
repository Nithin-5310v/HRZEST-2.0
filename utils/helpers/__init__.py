# -*- coding: utf-8 -*-
"""Shared utility helpers used across multiple blueprints.

Package layout (split out of one 1,900-line module; every name is still
importable as utils.helpers.<name>):
  validation     input validation and coercion (employee IDs, datetimes, ints, floats)
  urls           tenant-aware paths, static asset cache-busting, safe redirects
  http           response helpers: JSON-vs-HTML negotiation, the error page renderer
  crypto         field encryption at rest (PII, pay amounts, email/phone) -- fail-secure key bootstrap
  db             DB context manager, audit log, in-app notifications
  settings       company settings, auth config and feature flags (with TTL caches), company time zone
  uploads        upload validation, malware scanning (ClamAV), logo / application-document storage
  scoping        company / HR / manager scoping WHERE fragments and ownership checks
  notifications  holiday/announcement fan-out, employee sidebar info, pending-approval counts
  gates          employee-registration gates: email domain, trial cap, paid seat cap
"""


# Submodules in dependency order. crypto runs the ENCRYPTION_KEY fail-secure check on import.
from . import validation, urls, http, crypto, db, settings, uploads, scoping, notifications, gates, rbac  # noqa: E402,F401,E501

# Re-exported so `utils.helpers.<name>` keeps resolving for existing callers.
from .validation import (  # noqa: E402,F401
    coerce_datetime,
    emp_id_param,
    int_param,
    parse_finite_float,
    validate_emp_id,
)
from .urls import (  # noqa: E402,F401
    _safe_app_url,
    _safe_redirect,
    _safe_referrer_redirect,
    company_url,
    self_service_emp_id,
    self_service_return_path,
    static_url,
    tpath,
)
from .http import (  # noqa: E402,F401
    _error_page,
    csp_nonce,
    csp_nonce_attr,
    wants_json_response,
)
from .crypto import (  # noqa: E402,F401
    amount,
    contact_lookup_keys,
    decrypt_pii,
    decrypt_pii_date,
    encrypt_amount,
    encrypt_contact,
    encrypt_pii,
)
from .db import (  # noqa: E402,F401
    _audit,
    _create_notification,
    _db,
    audit_changes,
    audit_read,
    describe_audit_detail,
)
from .settings import (  # noqa: E402,F401
    _AUTH_CONFIG_DEFAULTS,
    _CACHE_MISS,
    _auth_cache,
    _cache_get,
    _cache_set,
    _co_cache,
    _companies_cache,
    _onboarding_cache,
    _read_global_features,
    _redis_clear_prefix,
    _tenant_cache_key,
    _upsert_co_feature,
    _upsert_co_features,
    allowed_checkin_combos,
    app_gps_checkin_allowed,
    company_now,
    company_today,
    get_auth_config,
    get_co_features,
    get_companies_list,
    get_company_settings,
    get_overdue_onboarding_count,
    invalidate_companies_cache,
    invalidate_settings_cache,
    platform_today,
)
from .uploads import (  # noqa: E402,F401
    _MALWARE_SCAN_ENABLED,
    _MAX_PHOTO_SIZE_MB,
    PHOTO_MIN_PX,
    PHOTO_RULES_HINT,
    _clamav_available,
    _clamd_lib,
    _scan_for_malware,
    _validate_image_file,
    _validate_upload,
    save_application_document,
    save_uploaded_logo,
)
from .scoping import (  # noqa: E402,F401
    admin_actor,
    co_scope_column,
    co_scope_subquery,
    employee_email_change_refused,
    get_pending_action_counts,
    hr_scope_column,
    hr_scope_denied,
    hr_scope_subquery,
    manager_scope_column,
    manager_scope_denied,
    manager_scope_subquery,
    own_record_denied,
)
from .notifications import (  # noqa: E402,F401
    _pending_counts_cache,
    get_employee_sidebar_info,
    get_pending_counts,
    get_pending_overtime_count,
    invalidate_pending_counts_cache,
    notify_new_holiday,
    post_announcement,
)
from .gates import (  # noqa: E402,F401
    TRIAL_EMPLOYEE_CAP,
    _tenant_is_trialing,
    add_employee_seat_cap_check,
    clean_email_domain,
    validate_email_domain_format,
    validate_employee_email_domain,
)
from .rbac import (  # noqa: E402,F401
    can_access,
)
