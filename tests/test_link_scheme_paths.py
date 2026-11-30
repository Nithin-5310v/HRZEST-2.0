# -*- coding: utf-8 -*-
"""Phone and email links fetched as pages (30 Nov 2026).

Crawlers and site scanners turned the home page's href="tel:+918919901489"
into https://hrzest.com/tel:+918919901489 and reported a 404. Such paths
(tel:, mailto:, sms:, callto:, at the root or under a company) are now a
permanent redirect to that site's home, built only from a slug-shaped
segment so it can never redirect off-site (utils/tenant_routing.py).
"""
import pytest


@pytest.mark.parametrize("path, home", [
    ("/tel:+918919901489", "/"),
    ("/TEL:+918919901489", "/"),
    ("/mailto:noreply@hrzest.com", "/"),
    ("/sms:+918919901489", "/"),
    ("/callto:+918919901489", "/"),
    ("/gradzest/tel:+918919901489", "/gradzest/"),
])
def test_link_scheme_paths_redirect_home(client, path, home):
    resp = client.get(path)
    assert resp.status_code == 301
    assert resp.headers["Location"].endswith(home)
    assert resp.headers["Location"].replace("http://localhost", "") == home


@pytest.mark.parametrize("path", ["//evil.example/tel:1", "/\\evil.example/tel:1", "/a/b/tel:1"])
def test_never_redirects_off_site_or_deep(client, path):
    resp = client.get(path)
    location = resp.headers.get("Location", "")
    assert "evil.example" not in location
    assert not (resp.status_code == 301 and location.rstrip("/").endswith("/a/b"))


def test_ordinary_paths_are_untouched(client):
    # A company slug that merely starts with "tel" has no colon.
    assert client.get("/telco-industries/tel").status_code != 301
    assert client.get("/terms").status_code == 200
