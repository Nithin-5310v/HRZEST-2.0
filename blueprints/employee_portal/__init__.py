# -*- coding: utf-8 -*-
"""Employee portal blueprint -- self-service profile, photos, QR/ID card, check-in APIs.

Package layout (split from one module; routes register in this order):
  profile        self-service profile, bank details, experience, education, photo (web)
  qr_id_card     my QR code and ID card
  portal         employee portal page, my_* shortcuts, change password, portal API
  checkin        mobile check-in, offline punch sync, auth config, QR+face check-in
  self_service_api mobile self-service API: salary, attendance, profile, preferences, history, photo, ID card
  assistant      HR chat assistant and device-risk reporting
"""
from extensions import app
from flask import Blueprint

employee_portal_bp = Blueprint("employee_portal", __name__)

UPLOAD_FOLDER = app.config["UPLOAD_FOLDER"]


def _fmt_t(t):
    if t is None:
        return None
    if hasattr(t, 'strftime'):
        return t.strftime("%H:%M:%S")
    total = int(t.total_seconds())
    return "{:02d}:{:02d}:{:02d}".format(total // 3600, (total % 3600) // 60, total % 60)


# Route modules -- importing them registers their routes on the blueprint above.
from . import profile, qr_id_card, portal, checkin, self_service_api, assistant  # noqa: E402,F401

# Re-exported so `blueprints.employee_portal.<name>` keeps resolving for existing callers.
from .portal import (  # noqa: E402,F401
    employee_portal,
)
