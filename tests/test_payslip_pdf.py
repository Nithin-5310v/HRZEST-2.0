# -*- coding: utf-8 -*-
"""Payslips as PDFs, emailed as attachments (owner's request, 2026-12-02;
utils/payslip.py).

The payslip carries the company's own logo and details; it's a real A4 PDF
for downloads (admin, HR dashboard, the employee's portal) and the email
attachment; the email is a payment message with the PDF attached as
application/pdf. Each employee only ever gets their own.
"""
import datetime
import email
import os
import secrets
import smtplib

import pytest
from PIL import Image

import blueprints.payroll as payroll
import utils.email_utils as email_utils
from tests.test_admin_views_routes import _admin_session
from utils import payslip as payslip_doc
from utils.helpers import invalidate_settings_cache

EMP = "TST001"
SMTP = {"host": "smtp.example.com", "port": 587, "user": "u", "password": "p", "from_name": "HR",
        "from_email": "hr@test.local"}
LAST_MONTH = (datetime.date.today().replace(day=1) - datetime.timedelta(days=1))
Y, M = LAST_MONTH.year, LAST_MONTH.month


def _company(db_engine, name="Acme Payroll Pvt Ltd", logo_url=None):
    cur = db_engine.cursor()
    cur.execute("UPDATE company_settings SET company_name=%s, logo_url=%s, address=%s, contact_email=%s",
                (name, logo_url, "1 Main Road", "hr@acme.test"))
    db_engine.commit()
    cur.close()
    invalidate_settings_cache()


@pytest.fixture
def logo(client):
    """A real logo file where the Organization page saves logos."""
    root = client.application.root_path
    rel = f"static/company_logos/test-{secrets.token_hex(4)}.png"
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    Image.new("RGB", (120, 120), (30, 58, 138)).save(path)
    yield "/" + rel
    os.remove(path)


@pytest.fixture
def staff(db_engine, seed_employee):
    cur = db_engine.cursor()
    cur.execute("UPDATE employees SET role='Accountant', department='Finance', date_of_joining='2024-04-15' "
                "WHERE employee_id=%s", (EMP,))
    db_engine.commit()
    cur.close()
    _company(db_engine)
    return EMP


@pytest.fixture
def mail(monkeypatch):
    sent = []
    monkeypatch.setattr(payroll, "get_email_config", lambda: SMTP)
    monkeypatch.setattr(payroll, "send_email_smtp",
                        lambda to, subject, html, cfg, **k: sent.append({"to": to, "subject": subject, "html": html,
                                                                         **k}))
    return sent


# ── the document ────────────────────────────────────────────────────────────

def test_payslip_carries_the_company_logo_and_details(client, db_engine, staff, logo):
    _company(db_engine, logo_url=logo)
    with client.application.test_request_context():
        err, model = payroll._payslip_model(EMP, Y, M)
    assert err is None and model["company"]["logo_path"] and model["company"]["name"] == "Acme Payroll Pvt Ltd"
    html = payslip_doc.render_html(model)
    assert f'src="{logo}"' in html and "Acme Payroll Pvt Ltd" in html and "1 Main Road" in html
    pdf = payslip_doc.render_pdf(model)
    assert pdf.startswith(b"%PDF-") and b"/Subtype /Image" in pdf


def test_without_a_logo_the_initials_stand_in(client, db_engine, staff):
    with client.application.test_request_context():
        _err, model = payroll._payslip_model(EMP, Y, M)
    assert model["company"]["logo_path"] is None and model["company"]["initials"] == "AP"
    assert '<div class="initials"' in payslip_doc.render_html(model)
    assert b"/Subtype /Image" not in payslip_doc.render_pdf(model)


def test_a_logo_outside_the_logo_folder_is_never_read(tmp_path):
    outside = tmp_path / "x.png"
    Image.new("RGB", (4, 4)).save(outside)
    assert payslip_doc.logo_file("/static/company_logos/../../x.png", str(tmp_path)) is None
    assert payslip_doc.logo_file("https://evil.example/x.png", str(tmp_path)) is None


def test_each_company_gets_its_own_branding(client, db_engine, staff, logo):
    with client.application.test_request_context():
        _company(db_engine, name="First Co", logo_url=logo)
        first = payroll._payslip_model(EMP, Y, M)[1]
        _company(db_engine, name="Second Co")
        second = payroll._payslip_model(EMP, Y, M)[1]
    assert first["company"]["name"] == "First Co" and first["company"]["logo_path"]
    assert second["company"]["name"] == "Second Co" and second["company"]["logo_path"] is None


def test_employee_and_salary_details_match_the_payroll(client, db_engine, staff):
    with client.application.test_request_context():
        _err, model = payroll._payslip_model(EMP, Y, M)
        entry = payroll.compute_salary_data_for_month(Y, M, employee_ids=[EMP])[0]
    emp = model["employee"]
    assert (emp["name"], emp["id"], emp["designation"], emp["department"], emp["joined"]) == \
        ("Test Employee", EMP, "Accountant", "Finance", "15 Apr 2024")
    assert (model["net"], model["gross"], model["total_deductions"]) == \
        (entry["net"], entry["earned"], entry["statutory"])
    assert round(sum(a for _l, a in model["earnings"]), 2) == model["gross"]
    assert model["period"]["label"] == LAST_MONTH.strftime("%B %Y") and model["net_words"].endswith("Only")


def test_user_data_is_escaped(client, db_engine, staff):
    cur = db_engine.cursor()
    cur.execute("UPDATE employees SET role=%s WHERE employee_id=%s", ("<script>x</script>", EMP))
    db_engine.commit()
    cur.close()
    with client.application.test_request_context():
        _err, model = payroll._payslip_model(EMP, Y, M)
    html = payslip_doc.render_html(model)
    assert "<script>x</script>" not in html and "&lt;script&gt;" in html
    assert payslip_doc.render_pdf(model).startswith(b"%PDF-")


def test_amounts_and_file_name():
    assert payslip_doc.inr(1234567.5) == "12,34,567.50" and payslip_doc.inr(999) == "999.00"
    model = {"employee": {"name": "Nithin Kumar", "id": "MAG001"}, "period": {"month": "November", "year": 2026}}
    assert payslip_doc.filename(model) == "HRZest_Payslip_Nithin_Kumar_November_2026.pdf"


# ── downloads ───────────────────────────────────────────────────────────────

def test_admin_downloads_the_pdf(client, seed_admin, staff):
    _admin_session(client, seed_admin["username"])
    resp = client.get(f"/download_payslip/{EMP}/{Y}/{M}")
    assert resp.status_code == 200 and resp.mimetype == "application/pdf" and resp.data.startswith(b"%PDF-")
    assert "attachment" in resp.headers["Content-Disposition"] and ".pdf" in resp.headers["Content-Disposition"]
    assert "no-store" in resp.headers["Cache-Control"]
    page = client.get(f"/view_payslip/{EMP}/{Y}/{M}").get_data(as_text=True)
    assert f"/download_payslip/{EMP}/{Y}/{M}" in page and "Download PDF" in page


def test_an_employee_downloads_their_own_and_nobody_elses(client, db_engine, staff):
    cur = db_engine.cursor()
    cur.execute("INSERT INTO employees (employee_id, name, password) VALUES ('OTHER1', 'Other', 'x')")
    db_engine.commit()
    cur.close()
    with client.session_transaction() as sess:
        sess["employee_id"] = EMP
    own = client.get(f"/download_payslip/{EMP}/{Y}/{M}")
    assert own.status_code == 200 and own.data.startswith(b"%PDF-")
    other = client.get(f"/download_payslip/OTHER1/{Y}/{M}")
    assert other.status_code == 302 and not other.data.startswith(b"%PDF")


def test_a_non_admin_role_cant_download_through_the_admin_route(client, seed_admin, staff):
    _admin_session(client, seed_admin["username"], role="hr")
    resp = client.get(f"/download_payslip/{EMP}/{Y}/{M}")
    assert resp.status_code == 302 and not resp.data.startswith(b"%PDF")


def test_an_unknown_employee_is_a_404(client, seed_admin, staff):
    _admin_session(client, seed_admin["username"])
    assert client.get(f"/download_payslip/NOBODY9/{Y}/{M}").status_code in (302, 404)


def test_hr_downloads_a_team_members_pdf_from_the_hr_dashboard(client, seed_admin, staff, monkeypatch):
    import blueprints.hr_dashboard as hr_dashboard
    monkeypatch.setattr(hr_dashboard, "hr_scope_denied", lambda emp_id: emp_id != EMP)
    _admin_session(client, seed_admin["username"], role="hr")
    resp = client.get(f"/api/hr_dashboard/payroll/payslip/{EMP}/{Y}/{M}?pdf=1")
    assert resp.status_code == 200 and resp.data.startswith(b"%PDF-")
    assert client.get(f"/api/hr_dashboard/payroll/payslip/OTHER1/{Y}/{M}?pdf=1").status_code == 404


# ── the email ───────────────────────────────────────────────────────────────

def test_the_email_is_a_payment_message_with_the_pdf_attached(client, seed_admin, staff, mail):
    _admin_session(client, seed_admin["username"])
    res = client.post("/send_salary_email", data={"emp_id": EMP, "year": Y, "month": M}).get_json()
    assert res["ok"] is True and res["msg"].startswith("Payslip sent to") and "PDF" in res["msg"]
    (msg,) = mail
    label = LAST_MONTH.strftime("%B %Y")
    assert msg["to"] == "emp@test.local"
    assert msg["subject"] == f"Your Salary Payslip for {label} – Acme Payroll Pvt Ltd"
    for text in ("Dear Test Employee", f"your salary for {label} has been processed", EMP,
                 "attached as a PDF document", "HR Department"):
        assert text in msg["html"], text
    assert msg["attachment_bytes"].startswith(b"%PDF-")
    assert msg["attachment_filename"] == f"HRZest_Payslip_Test_Employee_{LAST_MONTH.strftime('%B')}_{Y}.pdf"


def test_the_attachment_goes_out_as_application_pdf(monkeypatch):
    sent = {}

    class FakeSMTP:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def ehlo(self):
            pass

        def starttls(self, **k):
            pass

        def login(self, *a):
            pass

        def sendmail(self, frm, to, raw):
            sent["to"], sent["raw"] = to, raw

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(email_utils, "smtp_host_problem", lambda host, port: None)
    monkeypatch.delenv("EMAIL_CONSOLE", raising=False)
    email_utils.send_email_smtp("a@test.local", "Payslip", "<p>hi</p>", SMTP, attachment_bytes=b"%PDF-1.4 x",
                                attachment_filename="HRZest_Payslip_A_November_2026.pdf")
    message = email.message_from_string(sent["raw"])
    parts = [p for p in message.walk() if p.get_filename()]
    assert sent["to"] == "a@test.local"
    assert parts[0].get_content_type() == "application/pdf"
    assert parts[0].get_filename() == "HRZest_Payslip_A_November_2026.pdf"
    assert parts[0].get_payload(decode=True) == b"%PDF-1.4 x"


def test_a_failed_send_is_reported_and_not_marked_sent(client, seed_admin, db_engine, staff, monkeypatch):
    def refuse(*a, **k):
        raise smtplib.SMTPRecipientsRefused({"emp@test.local": (550, b"no")})
    monkeypatch.setattr(payroll, "get_email_config", lambda: SMTP)
    monkeypatch.setattr(payroll, "send_email_smtp", refuse)
    _admin_session(client, seed_admin["username"])
    res = client.post("/send_salary_email", data={"emp_id": EMP, "year": Y, "month": M}).get_json()
    assert res["ok"] is False and res["msg"].startswith("Email not sent:")
    cur = db_engine.cursor()
    cur.execute("SELECT status FROM payslip_emails WHERE employee_id=%s", (EMP,))
    assert [r[0] for r in cur.fetchall()] == ["failed"]
    cur.close()
    status = client.get(f"/api/payslip_emails?year={Y}&month={M}").get_json()["emails"][EMP]
    assert status["status"] == "failed"


def test_a_double_click_doesnt_send_twice(client, seed_admin, staff, mail):
    _admin_session(client, seed_admin["username"])
    client.post("/send_salary_email", data={"emp_id": EMP, "year": Y, "month": M})
    again = client.post("/send_salary_email", data={"emp_id": EMP, "year": Y, "month": M}).get_json()
    assert again["ok"] is False and again["msg"].startswith("Already sent:") and len(mail) == 1
    forced = client.post("/send_salary_email", data={"emp_id": EMP, "year": Y, "month": M, "force": "1"}).get_json()
    assert forced["ok"] is True and len(mail) == 2


def test_no_email_address_is_refused_with_the_reason(client, seed_admin, db_engine, staff, mail):
    cur = db_engine.cursor()
    cur.execute("UPDATE employees SET email=NULL WHERE employee_id=%s", (EMP,))
    db_engine.commit()
    cur.close()
    _admin_session(client, seed_admin["username"])
    res = client.post("/send_salary_email", data={"emp_id": EMP, "year": Y, "month": M}).get_json()
    assert res["ok"] is False and res["msg"].startswith("No email address:") and mail == []


def test_send_all_attaches_each_employees_own_pdf(client, seed_admin, db_engine, staff, mail):
    cur = db_engine.cursor()
    cur.execute("INSERT INTO employees (employee_id, name, email, password) VALUES "
                "('OTHER1', 'Other Person', 'other@test.local', 'x')")
    db_engine.commit()
    cur.close()
    _admin_session(client, seed_admin["username"])
    res = client.post("/send_all_salary_emails", data={"year": Y, "month": M}).get_json()
    assert res["msg"].startswith("Sent: 2")
    by_to = {m["to"]: m for m in mail}
    assert set(by_to) == {"emp@test.local", "other@test.local"}
    assert "Dear Test Employee" in by_to["emp@test.local"]["html"]
    assert "Dear Other Person" in by_to["other@test.local"]["html"]
    assert by_to["other@test.local"]["attachment_filename"].startswith("HRZest_Payslip_Other_Person_")
    again = client.post("/send_all_salary_emails", data={"year": Y, "month": M}).get_json()
    assert "Already sent in the last 10 minutes: 2" in again["msg"] and len(mail) == 2


def test_the_payslips_page_offers_preview_pdf_and_send(client, seed_admin, staff):
    _admin_session(client, seed_admin["username"])
    html = client.get("/admin_payslips").get_data(as_text=True)
    assert "Download PDF" in html and "Preview" in html and 'data-on-click="sendSlip(this)"' in html


# ── the mobile app's Download PDF ───────────────────────────────────────────

def _employee_token(client, seed_employee):
    return client.post("/api/employee/login", json={"employee_id": EMP, "password": seed_employee["password"]}
                       ).get_json()["token"]


def test_the_app_downloads_the_employees_own_pdf(client, seed_employee, staff):
    import base64
    token = _employee_token(client, seed_employee)
    res = client.get(f"/api/employee/payslip_pdf?year={Y}&month={M}", headers={"Authorization": f"Bearer {token}"})
    data = res.get_json()
    assert res.status_code == 200 and data["ok"] is True
    assert base64.b64decode(data["pdf_base64"]).startswith(b"%PDF-")
    assert data["filename"] == f"HRZest_Payslip_Test_Employee_{LAST_MONTH.strftime('%B')}_{Y}.pdf"


def test_the_app_download_needs_the_employees_token_and_a_real_month(client, seed_employee, staff):
    assert client.get(f"/api/employee/payslip_pdf?year={Y}&month={M}").status_code == 401
    token = _employee_token(client, seed_employee)
    future = datetime.date.today().replace(day=28) + datetime.timedelta(days=10)
    res = client.get(f"/api/employee/payslip_pdf?year={future.year}&month={future.month}",
                     headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 400 and res.get_json()["msg"].startswith("Invalid month:")
