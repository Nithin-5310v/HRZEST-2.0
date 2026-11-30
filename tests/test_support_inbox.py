"""Enquiries reach one support inbox (utils/email_utils.py's support_inbox():
SUPPORT_EMAIL, else the sending address, else noreply@hrzest.com). The
landing page's Contact, Request-info and Feedback forms email it, and the
page shows that address instead of a hard-coded one."""
import pytest

import blueprints.org as org
import utils.email_utils as email_utils


@pytest.fixture
def sent(monkeypatch):
    """Captures what notify_support() would queue."""
    calls = []
    monkeypatch.setattr(email_utils, "get_email_config", lambda: {"host": "smtp.test", "user": "u"})
    monkeypatch.setattr(email_utils, "send_email_async",
                        lambda to, subject, body, cfg, **_: calls.append((to, subject, body)))
    return calls


def _to(sent, address):
    """The (subject, body) of every queued email addressed to `address`."""
    return [(subject, body) for to, subject, body in sent if to == address]


@pytest.fixture
def cleanup(db_engine):
    emails = []
    yield emails
    cur = db_engine.cursor()
    for e in emails:
        cur.execute("DELETE FROM att_master.leads WHERE email=%s", (e,))
        cur.execute("DELETE FROM att_master.feedback WHERE email=%s", (e,))
    db_engine.commit()
    cur.close()


class TestSupportInbox:
    def test_defaults_to_noreply(self, monkeypatch):
        for k in ("SUPPORT_EMAIL", "EMAIL_FROM_EMAIL", "SMTP_FROM_EMAIL"):
            monkeypatch.delenv(k, raising=False)
        assert email_utils.support_inbox() == "noreply@hrzest.com"

    def test_ignores_the_sending_address(self, monkeypatch):
        # Mail sent through someone's own mailbox mustn't pull enquiries there.
        monkeypatch.delenv("SUPPORT_EMAIL", raising=False)
        monkeypatch.setenv("EMAIL_FROM_EMAIL", "nithin@example.test")
        monkeypatch.setenv("SMTP_FROM_EMAIL", "smtp-user@example.test")
        assert email_utils.support_inbox() == "noreply@hrzest.com"

    def test_support_email_setting_wins(self, monkeypatch):
        monkeypatch.setenv("SUPPORT_EMAIL", "help@example.test")
        monkeypatch.setenv("EMAIL_FROM_EMAIL", "noreply@example.test")
        assert email_utils.support_inbox() == "help@example.test"


class TestFormsEmailTheInbox:
    def test_contact_form_is_saved_and_emailed(self, client, db_engine, sent, cleanup, monkeypatch):
        monkeypatch.setenv("SUPPORT_EMAIL", "help@example.test")
        cleanup.append("visitor@acme.test")
        resp = client.post("/api/leads", json={
            "name": "Ravi <b>K</b>", "email": "visitor@acme.test",
            "subject": "On-premises pricing", "message": "We have 300 staff."})
        assert resp.status_code == 200 and resp.get_json()["ok"] is True

        cur = db_engine.cursor()
        cur.execute("SELECT message FROM att_master.leads WHERE email=%s", ("visitor@acme.test",))
        assert cur.fetchone()[0] == "On-premises pricing\n\nWe have 300 staff."
        cur.close()

        (subject, body), = _to(sent, "help@example.test")
        assert subject == "New enquiry: On-premises pricing"
        assert 'href="mailto:visitor@acme.test"' in body and "We have 300 staff." in body
        # Visitor input is escaped, never rendered as HTML.
        assert "<b>K</b>" not in body and "&lt;b&gt;K&lt;/b&gt;" in body

    def test_request_info_form_is_emailed(self, client, sent, cleanup):
        cleanup.append("lead@acme.test")
        resp = client.post("/api/leads", json={"name": "Asha", "email": "lead@acme.test",
                                               "phone": "+91 90000 00000", "company_name": "Acme Foods"})
        assert resp.status_code == 200
        (subject, body), = _to(sent, email_utils.support_inbox())
        assert subject == "New enquiry: Acme Foods" and "+91 90000 00000" in body

    def test_feedback_is_emailed(self, client, sent, cleanup):
        cleanup.append("fb@acme.test")
        resp = client.post("/api/feedback", json={"feedback_type": "Biometrics", "rating": 5,
                                                  "email": "fb@acme.test", "message": "Face check-in is quick."})
        assert resp.status_code == 200
        (to, subject, body), = sent   # feedback gets no automatic reply
        assert subject == "New feedback: Biometrics (5/5)" and "Face check-in is quick." in body

    def test_rejected_forms_send_nothing(self, client, sent):
        assert client.post("/api/leads", json={"name": "No Email"}).status_code == 400
        assert client.post("/api/feedback", json={"message": ""}).status_code == 400
        assert sent == []

    def test_a_mail_problem_doesnt_lose_the_enquiry(self, client, db_engine, cleanup, monkeypatch):
        monkeypatch.setattr(email_utils, "get_email_config", lambda: (_ for _ in ()).throw(RuntimeError("down")))
        cleanup.append("still-saved@acme.test")
        resp = client.post("/api/leads", json={"name": "Kept", "email": "still-saved@acme.test"})
        assert resp.status_code == 200 and resp.get_json()["ok"] is True
        cur = db_engine.cursor()
        cur.execute("SELECT 1 FROM att_master.leads WHERE email=%s", ("still-saved@acme.test",))
        assert cur.fetchone()
        cur.close()

    def test_no_email_configured_still_saves(self, client, cleanup, monkeypatch):
        monkeypatch.setattr(email_utils, "get_email_config", lambda: None)
        cleanup.append("noconfig@acme.test")
        assert client.post("/api/leads", json={"name": "N", "email": "noconfig@acme.test"}).status_code == 200


class TestEnquiryReceipt:
    """The automatic "thank you" to whoever sends the Contact / Request-info form."""

    def test_visitor_gets_a_thank_you(self, client, sent, cleanup, monkeypatch):
        monkeypatch.setenv("CONTACT_EMAIL", "contact@example.test")
        cleanup.append("priya@acme.test")
        client.post("/api/leads", json={"name": "Priya Sharma", "email": "priya@acme.test",
                                        "subject": "Pricing", "message": "Secret plans for 300 staff."})
        (subject, body), = _to(sent, "priya@acme.test")
        assert subject == "Thanks for contacting HRZest"
        assert "Hi Priya," in body and "within one business day" in body
        # Shows the public address; the link writes to CONTACT_MAILTO
        # (noreply@hrzest.com by default) -- owner's choice, 30 Nov 2026.
        assert '>contact@example.test</a>' in body and 'href="mailto:noreply@hrzest.com"' in body
        # What they wrote never goes back out (a public form can name any address).
        assert "Secret plans" not in body and "Pricing" not in body

    @pytest.mark.parametrize("name", ["http://spam.example", "<b>Boss</b>", "Win$$$ now", "12345"])
    def test_greets_generically_unless_it_looks_like_a_name(self, client, sent, cleanup, name):
        cleanup.append("odd-name@acme.test")
        client.post("/api/leads", json={"name": name, "email": "odd-name@acme.test"})
        (subject, body), = _to(sent, "odd-name@acme.test")
        assert "Hi there," in body
        assert "spam.example" not in body and "Boss" not in body and "Win$$$" not in body

    def test_one_reply_per_address_per_hour(self, client, sent, cleanup):
        cleanup.append("repeat@acme.test")
        for _ in range(3):
            assert client.post("/api/leads", json={"name": "Ravi", "email": "repeat@acme.test"}).status_code == 200
        assert len(_to(sent, "repeat@acme.test")) == 1
        assert len(_to(sent, email_utils.support_inbox())) == 3   # the team still sees every enquiry

    def test_renders_on_the_shared_layout(self):
        body = email_utils.render_email("enquiry_received.html", first_name="Asha",
                                        contact_email="c@example.test", site_url="https://hrzest.example")
        assert body.lstrip().lower().startswith("<!doctype html>")
        assert "HRZEST" in body and 'href="https://hrzest.example"' in body and "Hi Asha," in body


class TestLandingPage:
    def test_shows_the_contact_email_setting(self, client, monkeypatch):
        monkeypatch.setenv("CONTACT_EMAIL", "help@example.test")
        html = client.get("/").get_data(as_text=True)
        assert "contact@hrzest.com" not in html
        assert html.count("help@example.test") >= 5   # the visible address; links write to CONTACT_MAILTO
        assert 'id="contactFormError"' in html

    def test_never_shows_the_inbox_enquiries_go_to(self, client, monkeypatch):
        # The inbox is often someone's own mailbox; visitors see
        # contact@hrzest.com unless CONTACT_EMAIL says otherwise. The links
        # write to CONTACT_MAILTO (noreply@hrzest.com), never to SUPPORT_EMAIL,
        # and noreply@ is never the address people read.
        monkeypatch.delenv("CONTACT_EMAIL", raising=False)
        monkeypatch.setenv("SUPPORT_EMAIL", "person@example.test")
        monkeypatch.setenv("EMAIL_FROM_EMAIL", "sender@example.test")
        html = client.get("/").get_data(as_text=True)
        assert "person@example.test" not in html and "sender@example.test" not in html
        assert html.count("contact@hrzest.com") >= 5
        assert ">noreply@" not in html and 'href="mailto:person@example.test"' not in html

    def test_footer_has_no_magzest_credit(self, client):
        html = client.get("/").get_data(as_text=True)
        assert "MagZest" not in html and "footer-credit" not in html

    def test_contact_thank_you_reads_as_one_sentence(self, client, monkeypatch):
        # The banner is a flex row: the text must be one item next to the icon,
        # or its pieces land on separate lines. It names no inbox -- without
        # SUPPORT_EMAIL that would be noreply@, which reads as a dead end.
        for name in ("SUPPORT_EMAIL", "EMAIL_FROM_EMAIL", "SMTP_FROM_EMAIL"):
            monkeypatch.delenv(name, raising=False)
        html = client.get("/").get_data(as_text=True)
        assert ('<i class="ti ti-circle-check"></i> <span>Thank you! We\'ve received your message '
                'and will reply to the email address you gave us.</span>') in html
        assert "has been sent to" not in html


def test_enquiry_email_skips_empty_rows():
    body = org._enquiry_email("H", [("Name", "A"), ("Phone", None), ("Email", "a@b.test")], None)
    assert "Phone" not in body and 'mailto:a@b.test' in body


def test_first_name():
    assert org._first_name("Priya Sharma") == "Priya"
    assert org._first_name("O'Neil") == "O'Neil" and org._first_name("Jean-Luc Picard") == "Jean-Luc"
    for odd in ("", "   ", "http://x.example", "<b>x</b>", "12ab", "x" * 31):
        assert org._first_name(odd) is None
