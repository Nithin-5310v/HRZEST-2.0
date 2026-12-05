# -*- coding: utf-8 -*-
"""Employees blueprint -- CRUD, photos, QR codes, ID cards.

Package layout (split from one module; routes register in this order):
  manage         admin actions, edit/delete, employee profile, employee info API
  directory      employee list, departments, employee detail page
  registration   add employee (web), welcome credentials email, employee-ID generation
  photos         reference photo upload, QR codes, photo serving
  id_cards       ID card rendering (default and custom templates) and routes
  api            JSON API for the mobile app: list/register/detail/edit/delete, org chart
  bulk_import    register many employees from an Excel sheet (paying for extra seats first)
"""
from extensions import app
from flask import Blueprint

employees_bp = Blueprint("employees", __name__)

UPLOAD_FOLDER = app.config["UPLOAD_FOLDER"]


# Route modules -- importing them registers their routes on the blueprint above.
from . import manage, directory, registration, photos, id_cards, api, bulk_import  # noqa: E402,F401

# Re-exported so `blueprints.employees.<name>` keeps resolving for existing callers.
from .registration import (  # noqa: E402,F401
    _send_welcome_credentials_email,
)
from .id_cards import (  # noqa: E402,F401
    _IDC_DGRAY,
    _IDC_WHITE,
    _build_id_card_buf,
    _idc_contrast_color,
    _render_custom_side,
    _render_default_back,
    _render_default_front,
)
