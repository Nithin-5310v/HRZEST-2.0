# -*- coding: utf-8 -*-
"""Public "email us" links show contact@hrzest.com but write to
noreply@hrzest.com (owner's choice, 30 Nov 2026).

Every mailto: link on the website's public pages -- Terms, Privacy, the
security policy, the home page -- and in the enquiry thank-you email keeps
its visible address (CONTACT_EMAIL, else contact@hrzest.com; security@ on
the security policy page) and sends to CONTACT_MAILTO, else
noreply@hrzest.com (utils/email_utils.public_contact_mailto). SUPPORT_EMAIL,
which may be a team member's own mailbox, is never a link target.
security.txt's Contact is that same address (owner's choice, 14 Dec 2026).
"""
import re

import pytest

import utils.email_utils as email_utils

HREF = re.compile(r'href="mailto:([^"?]+)')


def _mailto_targets(html):
    return set(HREF.findall(html))


@pytest.fixture(autouse=True)
def _defaults(monkeypatch):
    for name in ("CONTACT_EMAIL", "CONTACT_MAILTO", "SUPPORT_EMAIL"):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize("path, shown", [
    ("/terms", "contact@hrzest.com"),
    ("/privacy", "contact@hrzest.com"),
    ("/security-policy", "security@hrzest.com"),
    ("/", "contact@hrzest.com"),
])
def test_links_show_the_public_address_and_write_to_noreply(client, path, shown):
    html = client.get(path).get_data(as_text=True)
    assert _mailto_targets(html) == {"noreply@hrzest.com"}, _mailto_targets(html)
    assert f">{shown}<" in html or f"<strong>{shown}</strong>" in html   # what people read is unchanged
    assert ">noreply@hrzest.com<" not in html


def test_terms_links_every_mention(client):
    html = client.get("/terms").get_data(as_text=True)
    # Section 5 (billing disputes), 8 (support), 13 (contact) and the footer.
    assert html.count('href="mailto:noreply@hrzest.com"') == 4


def test_contact_mailto_setting_changes_the_target_only(client, monkeypatch):
    monkeypatch.setenv("CONTACT_MAILTO", "inbox@example.test")
    monkeypatch.setenv("CONTACT_EMAIL", "hello@example.test")
    html = client.get("/privacy").get_data(as_text=True)
    assert _mailto_targets(html) == {"inbox@example.test"}
    assert ">hello@example.test<" in html


def test_support_email_is_never_a_link_target(client, monkeypatch):
    monkeypatch.setenv("SUPPORT_EMAIL", "person@example.test")
    for path in ("/", "/terms", "/privacy"):
        assert "person@example.test" not in client.get(path).get_data(as_text=True), path


def test_thank_you_email_link():
    body = email_utils.render_email("enquiry_received.html", first_name="Asha",
                                    contact_email="contact@hrzest.com", site_url="https://hrzest.example")
    assert 'href="mailto:noreply@hrzest.com"' in body and ">contact@hrzest.com</a>" in body


def test_security_txt_contact_is_the_link_target(client, monkeypatch):
    # RFC 9116 file: one machine-read address, no shown/target split, so it
    # is the address mail goes to -- never security@hrzest.com.
    body = client.get("/.well-known/security.txt").get_data(as_text=True)
    assert "Contact: mailto:noreply@hrzest.com\n" in body and "security@" not in body
    monkeypatch.setenv("CONTACT_MAILTO", "inbox@example.test")
    assert "Contact: mailto:inbox@example.test\n" in client.get("/.well-known/security.txt").get_data(as_text=True)
