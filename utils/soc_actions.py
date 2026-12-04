# -*- coding: utf-8 -*-
"""State-changing actions available from the SOC console.

Kept apart from soc_queries.py (read-only) so it is obvious, and testable,
which functions can change anything. Every function returns (ok, message[, data])
and records the outcome in the append-only soc_audit_log.
"""
from utils import soc_auth
from utils.soc_db import list_tenants, write_cursor
from utils.soc_queries import banned_ips_table
from utils.soc_util import clamp_int, looks_like_ip

CASE_STATUSES = ("open", "investigating", "contained", "resolved", "false_positive")
SEVERITIES = ("critical", "high", "medium", "low", "info")
MAX_BULK_BAN = 50
MAX_BAN_MINUTES = 60 * 24 * 365


def _protected(ip):
    from utils.client_ip import is_protected_ip
    return bool(is_protected_ip(ip))


def _text(value):
    """`value` stripped if it is a string, else "". Request bodies are JSON, so a
    field can arrive as a number, list or object; calling .strip() or slicing one
    of those raised and answered 500 instead of a validation message."""
    return value.strip() if isinstance(value, str) else ""


def _canonical(ip):
    """The one spelling the app compares a ban with (app_setup/security.py matches
    banned_ips.ip as text against the request's address): lower-case compressed
    IPv6, an IPv4-mapped address as plain IPv4. An address typed as
    2001:DB8:0:0::1 or ::ffff:203.0.113.9 was stored as typed, listed as an
    active ban and never enforced. -> str, or None when it is not an address."""
    from utils.client_ip import parse_ip
    addr = parse_ip(ip)
    return str(addr) if addr is not None else None


# ── IP bans ──────────────────────────────────────────────────────────
# A ban made here is enforced by the app at once, and copied by the firewall
# agent to the host firewall and the edge (Cloudflare or the AWS WAF) within seconds
# (utils/firewall_events.blocklist, docs/FIREWALL.md).
def ban_ip(ip, reason, minutes, actor, actor_ip):
    """Ban one address, or a range given in CIDR form (203.0.113.0/24)."""
    ip = _text(ip)
    reason = _text(reason)
    from utils import waf
    if "/" in ip:
        net, problem = waf.cidr_ban_problem(ip, actor_ip=actor_ip)
        if problem:
            return False, problem
        ip = str(net)
    elif not looks_like_ip(ip) or _canonical(ip) is None:
        return False, "That is not a valid IP address."
    else:
        ip = _canonical(ip)
    if not 3 <= len(reason) <= 240:
        return False, "Give a reason (3-240 characters)."
    # Compared as addresses, not text: "::ffff:<your IPv4>" is your own address too.
    if ip == _canonical(actor_ip):
        return False, "You cannot ban the address you are connected from."
    if "/" not in ip and _protected(ip):
        return False, ("That address is private, shared or on the never-ban list; banning it would block every "
                       "visitor behind it.")
    if minutes in (None, "", 0, "0"):
        minutes = None
    else:
        minutes = clamp_int(minutes, 60, 1, MAX_BAN_MINUTES)
    written = waf.ban_ip(ip, f"SOC: {reason}", banned_by=f"soc:{actor}", minutes=minutes)
    soc_auth.audit(actor, "ban_ip" if written else "ban_ip_failed", target=ip,
                   detail=f"{reason} | {'permanent' if minutes is None else str(minutes) + ' min'}", ip=actor_ip)
    if not written:
        return False, "The ban could not be written."
    _invalidate()
    return True, "banned"


def unban_ip(ip, actor, actor_ip, tenant_id=None):
    """Lift a platform-wide ban, or with `tenant_id` one left in that company's
    own banned_ips (older rows; see soc_queries.bans). A CIDR lifts a range ban."""
    ip = _text(ip)
    if "/" in ip and tenant_id is None:
        return _unban_cidr(ip, actor, actor_ip)
    if not looks_like_ip(ip) or _canonical(ip) is None:
        return False, "That is not a valid IP address."
    # Both spellings: the canonical one every ban is now stored in, and the one
    # typed, for a row written before bans were stored canonically.
    spellings = sorted({ip, _canonical(ip)})
    schema, where = "public", "platform"
    if tenant_id is not None:
        tenant = next((t for t in list_tenants() if t["id"] == tenant_id), None)
        if not tenant:
            return False, "Unknown tenant."
        schema, where = tenant["schema"], tenant["slug"]
    with write_cursor(schema) as cur:
        cur.execute("SELECT to_regclass(%s)", (banned_ips_table(schema),))
        removed = 0
        if cur.fetchone()[0] is not None:       # a company schema may have no ban table of its own
            cur.execute("DELETE FROM " + banned_ips_table(schema) + " WHERE ip = ANY(%s)", (spellings,))  # nosec B608 -- validated schema name
            removed = cur.rowcount
    soc_auth.audit(actor, "unban_ip", target=ip if where == "platform" else f"{where}:{ip}",
                   detail="removed" if removed else "no ban found", ip=actor_ip)
    if not removed:
        return False, "That address is not banned."
    if where == "platform":
        # A ban that came from Ban review is no longer in force: its review must not
        # keep saying "banned" (utils/soc_ban_review.py).
        from utils import soc_ban_review
        soc_ban_review.ban_lifted(spellings, actor)
    _invalidate()
    return True, "unbanned"


def _unban_cidr(cidr, actor, actor_ip):
    import ipaddress
    try:
        net = ipaddress.ip_network(cidr, strict=False)
    except ValueError:
        return False, "That is not a valid address range (CIDR)."
    with write_cursor("public") as cur:
        cur.execute("SELECT to_regclass('public.banned_cidrs')")
        removed = 0
        if cur.fetchone()[0] is not None:
            cur.execute("DELETE FROM public.banned_cidrs WHERE cidr = %s::cidr", (str(net),))
            removed = cur.rowcount
    soc_auth.audit(actor, "unban_ip", target=str(net), detail="removed" if removed else "no ban found", ip=actor_ip)
    if not removed:
        return False, "That range is not banned."
    _invalidate()
    return True, "unbanned"


def bulk_ban(ips, reason, minutes, actor, actor_ip):
    """Ban several addresses (e.g. the 'block' verdicts from a log analysis).
    -> list of {ip, ok, message}. Each address is validated independently."""
    seen, results = set(), []
    for ip in list(ips or [])[:MAX_BULK_BAN]:
        ip = str(ip).strip()
        if ip in seen:
            continue
        seen.add(ip)
        ok, msg = ban_ip(ip, reason, minutes, actor, actor_ip)
        results.append({"ip": ip, "ok": ok, "message": msg})
    return results


# ── sessions ─────────────────────────────────────────────────────────
def revoke_session(tenant_id, sid, actor, actor_ip):
    """Mark a session compromised; the app's session guard reads this on the
    session's very next request (utils/session_risk.is_session_compromised)."""
    sid = _text(sid)
    if not sid or len(sid) > 64:
        return False, "Invalid session id."
    tenant = next((t for t in list_tenants() if t["id"] == tenant_id), None)
    if not tenant:
        return False, "Unknown tenant."
    with write_cursor(tenant["schema"]) as cur:
        cur.execute("UPDATE session_risk SET status='compromised', last_reason=%s, updated_at=NOW() WHERE sid=%s",
                    (f"revoked by SOC ({actor})"[:300], sid))
        done = cur.rowcount
    soc_auth.audit(actor, "revoke_session", target=f"{tenant['slug']}:{sid[:8]}…",
                   detail="revoked" if done else "no such session", ip=actor_ip)
    if not done:
        return False, "No such session."
    _invalidate()
    return True, "revoked"


def sign_out_everyone(actor, actor_ip):
    """End every company session and API token issued up to now, in every
    company (utils/session_cutoff.py). Console sessions are not affected."""
    from utils import session_cutoff, session_registry
    try:
        session_cutoff.sign_out_everyone(actor)
    except Exception as exc:
        soc_auth.audit(actor, "sign_out_everyone", detail=f"failed: {type(exc).__name__}", ip=actor_ip)
        return False, "Could not record the sign-out. Nobody was signed out."
    soc_auth.audit(actor, "sign_out_everyone", detail="every company session and API token issued before now",
                   ip=actor_ip)
    session_registry.clear_count_cache()
    _invalidate()
    return True, "Everyone is signed out. People sign in again as usual."


# ── sign-in lockouts ─────────────────────────────────────────────────
def unlock_account(tenant_id, identifier, reason, actor, actor_ip):
    """Lift a company account's sign-in lockout (utils/auth.py) once an analyst
    has checked that the failed attempts were the person's own.

    Clears the account's failure count on the website and in the app alike --
    exactly what a successful sign-in does -- so the next wrong password starts
    from zero instead of locking again at once. The password is not changed: if
    someone else may know it, the company should reset it instead."""
    identifier = _text(identifier)
    reason = _text(reason)
    if not identifier or len(identifier) > 150:
        return False, "Say which account to unlock."
    if not 3 <= len(reason) <= 240:
        return False, "Say why it is safe to unlock (3-240 characters)."
    tenant = next((t for t in list_tenants() if t["id"] == tenant_id), None)
    if not tenant:
        return False, "Unknown tenant."
    from utils.soc_queries import _lock_clock, _place
    now = _lock_clock()
    with write_cursor(tenant["schema"]) as cur:
        cur.execute("DELETE FROM login_attempts WHERE identifier=%s "
                    "RETURNING COALESCE(attempt_type, 'admin'), failed_count, locked_until", (identifier,))
        cleared = cur.fetchall()
    target = f"{tenant['slug']}:{identifier}"
    if not cleared:
        soc_auth.audit(actor, "unlock_account", target=target, detail=f"{reason} | nothing on record", ip=actor_ip)
        return False, "That account has no lockout or failed sign-ins on record."
    was = "; ".join(f"{_place(typ)}: {failed} failed" + (", locked" if until and until > now else "")
                    for typ, failed, until in sorted(cleared, key=lambda r: r[0]))
    soc_auth.audit(actor, "unlock_account", target=target, detail=f"{reason} | {was}", ip=actor_ip)
    return True, "Unlocked. They can sign in again now."


# ── cases ────────────────────────────────────────────────────────────
def create_case(title, severity, source_type, source_event_id, summary, actor, actor_ip):
    title = _text(title)
    if not 3 <= len(title) <= 200:
        return False, "Give the case a title (3-200 characters).", None
    severity = severity if severity in SEVERITIES else "medium"
    source_type = source_type if source_type in ("event", "detection", "log_analysis", "ip", "manual") else "manual"
    event_id = None
    if source_event_id not in (None, ""):
        event_id = clamp_int(source_event_id, 0, 0, 2 ** 31 - 1) or None
    with write_cursor("att_master") as cur:
        if event_id:
            cur.execute("SELECT id FROM soc_cases WHERE source_event_id=%s AND status IN ('open','investigating','contained') "
                        "ORDER BY id DESC LIMIT 1", (event_id,))
            existing = cur.fetchone()
            if existing:
                return True, "A case is already open for this event.", existing[0]
        cur.execute(
            "INSERT INTO soc_cases (title, severity, source_type, source_event_id, summary, created_by, assignee) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id",
            (title, severity, source_type, event_id, _text(summary)[:5000] or None, actor, actor))
        cid = cur.fetchone()[0]
    soc_auth.audit(actor, "case_created", target=f"case:{cid}", detail=title[:200], ip=actor_ip)
    return True, "created", cid


def update_case(case_id, actor, actor_ip, *, status=None, assignee=None, severity=None, resolution=None):
    sets, params = ["updated_at=NOW()"], []
    if status is not None:
        if status not in CASE_STATUSES:
            return False, "Unknown status."
        sets.append("status=%s")
        params.append(status)
        sets.append("closed_at = " + ("NOW()" if status in ("resolved", "false_positive") else "NULL"))
    if assignee is not None:
        if not isinstance(assignee, str):
            return False, "Assign the case to an active analyst or admin."
        assignee = assignee.strip()
        if assignee:
            # Only someone who can actually work the case: a typo would otherwise
            # create a "person" nobody is, and the case would silently go unowned.
            from utils.soc_queries import assignees
            if assignee not in assignees():
                return False, "Assign the case to an active analyst or admin."
        sets.append("assignee=%s")
        params.append(assignee or None)
    if severity is not None:
        if severity not in SEVERITIES:
            return False, "Unknown severity."
        sets.append("severity=%s")
        params.append(severity)
    if resolution is not None:
        if not isinstance(resolution, str):     # "" clears it; anything else that is not text is a mistake
            return False, "The resolution must be text."
        sets.append("resolution=%s")
        params.append(resolution.strip()[:5000] or None)
    params.append(case_id)
    with write_cursor("att_master") as cur:
        cur.execute("UPDATE soc_cases SET " + ", ".join(sets) + " WHERE id=%s", params)  # nosec B608 -- fixed fragments, bound values
        done = cur.rowcount
    if not done:
        return False, "No such case."
    detail = ", ".join(f"{k}={v}" for k, v in (("status", status), ("assignee", assignee), ("severity", severity)) if v is not None)
    soc_auth.audit(actor, "case_updated", target=f"case:{case_id}", detail=detail, ip=actor_ip)
    return True, "updated"


def add_note(case_id, body, actor, actor_ip):
    body = _text(body)
    if not 1 <= len(body) <= 5000:
        return False, "Write a note (1-5000 characters)."
    with write_cursor("att_master") as cur:
        cur.execute("SELECT 1 FROM soc_cases WHERE id=%s", (case_id,))
        if not cur.fetchone():
            return False, "No such case."
        cur.execute("INSERT INTO soc_case_notes (case_id, author, body) VALUES (%s,%s,%s)", (case_id, actor, body))
        cur.execute("UPDATE soc_cases SET updated_at=NOW() WHERE id=%s", (case_id,))
    soc_auth.audit(actor, "case_note", target=f"case:{case_id}", ip=actor_ip)
    return True, "added"


def _invalidate():
    from utils import soc_queries
    soc_queries.clear_cache()
