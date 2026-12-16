# -*- coding: utf-8 -*-
"""Who may reach the platform operator console: PLATFORM_ADMIN_ALLOWED_CIDRS.

The console (/super_admin/*, blueprints/platform_admin/) controls every
company on the platform. With PLATFORM_ADMIN_ALLOWED_CIDRS set (comma-
separated CIDRs, e.g. "203.0.113.0/24,198.51.100.7/32"), a request for any
console path from an address outside the list gets the same 404 as a page
that doesn't exist (app_setup/security.py's _platform_console_network), and
a platform-admin session can't be used from there for anything else either
(platform_admin_session_active()).

  unset or empty  no restriction (the behaviour before this existed)
  set             only the listed networks
  unparseable     nobody: one entry that isn't a CIDR or an address makes the
                  whole value invalid, and every console request is refused
                  until it is fixed (logged once as an error). Stricter than
                  SOC_ALLOWED_CIDRS (utils/soc_auth.py), which drops a bad
                  entry and keeps the rest: here a typo can't silently change
                  who gets in.

The client address is request.remote_addr, the one SOC_ALLOWED_CIDRS uses:
the real visitor's address once apply_proxy_fix (utils/client_ip.py) has
applied the trusted proxy's X-Forwarded-For. Re-read from the environment on
every call (a handful of CIDRs), cached per distinct value.
"""
import ipaddress
import os

from utils.client_ip import parse_ip

ENV_NAME = "PLATFORM_ADMIN_ALLOWED_CIDRS"
_cache = (None, None)  # (raw value, parsed networks or None when invalid)


def is_console_path(path):
    """True for the console's own URLs: /super_admin, everything under it, and
    the old /superadmin address that redirects to its sign-in page."""
    path = path or ""
    return path == "/super_admin" or path.startswith("/super_admin/") or path == "/superadmin"


def _networks(raw):
    """-> list of networks, or None when any entry can't be parsed."""
    global _cache
    if _cache[0] == raw:
        return _cache[1]
    nets = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            nets.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            nets = None
            break
    if nets is not None and not nets:
        nets = None  # only commas and spaces: not a list of anything
    if nets is None:
        _log_invalid()
    _cache = (raw, nets)
    return nets


def _log_invalid():
    try:
        from extensions import app_log
        app_log.error("%s can't be parsed: the platform console refuses every address until it is "
                      "fixed. Use comma-separated CIDRs, e.g. 203.0.113.0/24,198.51.100.7/32", ENV_NAME)
    except Exception:
        pass


def allow_list_state():
    """-> "open" (unset), "restricted" or "invalid". For logs and checks;
    never the ranges themselves."""
    raw = os.environ.get(ENV_NAME, "").strip()
    if not raw:
        return "open"
    return "restricted" if _networks(raw) is not None else "invalid"


def ip_allowed(ip):
    """True when `ip` may reach the console: no list is set, or it is inside
    one. An invalid list allows nothing; neither does an address that can't
    be parsed."""
    raw = os.environ.get(ENV_NAME, "").strip()
    if not raw:
        return True
    nets = _networks(raw)
    if not nets:
        return False
    addr = parse_ip(ip)
    if addr is None:
        return False
    return any(addr.version == net.version and addr in net for net in nets)


def reachable():
    """Whether the current request's source address may reach the console."""
    from flask import request
    return ip_allowed(request.remote_addr)
