# -*- coding: utf-8 -*-
"""The SOC watchlist: addresses, ranges and accounts an analyst wants to hear
about the moment they show up again.

After an incident the attacker's address, a range it came from, or the account
it reached is worth watching for a while: one more sign-in, one more blocked
request is the start of the next attempt, and no threshold rule would fire on
it. An analyst adds the entry with a reason and an expiry; the detection
engine's `watchlist_hit` rule (utils/detections.py) then raises an alert for
any activity it records for it -- every security event except detections and
the console's own, and every firewall block of a watched address.

One alert per entry per DETECT_WATCHLIST_ALERT_MINUTES (default 30), counting
everything since the entry's previous alert, so nothing in between is lost. An
entry can page on-call (level ERROR, which also opens a case) or only show as
an alert (WARNING).

Entries live in att_master.soc_watchlist (migrations/soc_tables.py). Adding,
changing and removing one is recorded in soc_audit_log. Addresses are matched
the way the console shows events: by the address each event is about
(utils/soc_scope.SOURCE_SQL), with ranges matched in Python so a value the
database could not cast to inet never breaks the rule. Accounts are matched by
their keyed fingerprint (extra_json.account_key, utils/auth._account_key) as
well as by name, because sign-in events store the name masked.
"""
import ipaddress
import os

from utils import soc_auth
from utils.soc_db import list_tenants, read_cursor, write_cursor
from utils.soc_util import clamp_int, iso

KINDS = ("ip", "cidr", "account")
LEVELS = ("WARNING", "ERROR")
EXPIRY_DAYS = (1, 7, 30, 90)
MAX_ACTIVE = 200
MAX_HISTORY = 200
LOOKBACK_HOURS = 24           # the most an alert looks back, even when the previous one was longer ago
MIN_PREFIX = {4: 16, 6: 32}   # widest range: 65,536 IPv4 addresses, or an IPv6 /32
RULE = "watchlist_hit"
# Not activity: the engine's own findings (a watchlist alert would match its own
# entry again) and analysts using the console.
_NOT_ACTIVITY = "event_type NOT LIKE 'detection.%%' AND event_type NOT LIKE 'soc.%%'"
_ACCOUNT_KEY_SQL = "substring(extra_json from '\"account_key\": \"([0-9a-f]{16})\"')"


def alert_minutes():
    try:
        return max(1, int(os.environ.get("DETECT_WATCHLIST_ALERT_MINUTES", "30")))
    except ValueError:
        return 30


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _mask(value):
    """An email shortened like sign-in events store it (j***@acme.com): watchlist
    alerts go to the log shipper and the paging webhook, not only the console."""
    if "@" in value:
        local, _, domain = value.partition("@")
        return f"{local[:1]}***@{domain}"
    return value


def parse_target(raw, verb="watch"):
    """-> (kind, value, problem). Works out what was typed: an address, a range
    in CIDR form, or else an account (email, username or employee ID). Also
    used by suppressions (utils/soc_suppressions.py), with verb "silence"."""
    from utils.client_ip import is_internal_ip, parse_ip
    raw = _text(raw)
    if not raw:
        return None, None, f"Say what to {verb}: an IP address, a range (CIDR) or an account."
    if "/" in raw:
        try:
            net = ipaddress.ip_network(raw, strict=False)
        except ValueError:
            return None, None, "That is not a valid address range (CIDR)."
        if net.prefixlen < MIN_PREFIX[net.version]:
            return None, None, (f"{verb.capitalize()} a range of at most /16 (IPv4) or /32 (IPv6): a wider one "
                                "matches too much.")
        if net.num_addresses == 1:
            return parse_target(str(net.network_address), verb)
        if net.is_private or net.is_loopback or net.is_link_local:
            return None, None, "That range is private: the console leaves its events out as the server's own."
        return "cidr", str(net), None
    addr = parse_ip(raw)
    if addr is not None:
        if is_internal_ip(str(addr)):
            return None, None, "That address is the server's own or private: the console leaves its events out."
        return "ip", str(addr), None
    if len(raw) > 150 or any(c.isspace() for c in raw):
        return None, None, "That is not an IP address, a range or an account name."
    from utils.auth import _lockout_key
    return "account", _lockout_key(raw), None


def _company(raw):
    """-> (slug or None, problem)."""
    slug = _text(raw).lower()
    if not slug:
        return None, None
    if slug not in {t["slug"].lower() for t in list_tenants() if t.get("slug")}:
        return None, "No company with that URL name."
    return slug, None


# ── changes ──────────────────────────────────────────────────────────
def add(target, reason, days, level, actor, actor_ip, company=None):
    """Watch `target` for `days` days, or change the entry already watching it
    (reason, level, a new expiry). -> (ok, message, entry id or None)."""
    kind, value, problem = parse_target(target)
    if problem:
        return False, problem, None
    reason = _text(reason)
    if not 3 <= len(reason) <= 240:
        return False, "Say why it is watched (3-240 characters).", None
    days = clamp_int(days, 0, 0, 10 ** 6)          # exactly one of the offered lengths, never clamped to one
    if days not in EXPIRY_DAYS:
        return False, "Choose how long to watch: " + ", ".join(f"{d} day{'s' if d > 1 else ''}" for d in EXPIRY_DAYS) + ".", None
    if level not in LEVELS:
        return False, "Choose whether a hit pages on-call or only shows as an alert.", None
    tenant = None
    if kind == "account":
        tenant, problem = _company(company)
        if problem:
            return False, problem, None
    account_key = None
    if kind == "account":
        from utils.auth import _account_key
        account_key = _account_key(value)
    with write_cursor("att_master") as cur:
        cur.execute("SELECT COUNT(*) FROM soc_watchlist WHERE removed_at IS NULL AND expires_at > NOW()")
        if cur.fetchone()[0] >= MAX_ACTIVE:
            cur.execute("SELECT 1 FROM soc_watchlist WHERE removed_at IS NULL AND kind=%s AND value=%s "
                        "AND COALESCE(tenant, '')=%s", (kind, value, tenant or ""))
            if not cur.fetchone():
                return False, f"The watchlist is full ({MAX_ACTIVE} active entries). Remove one first.", None
        cur.execute(
            "INSERT INTO soc_watchlist (kind, value, account_key, tenant, reason, level, created_by, expires_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s, NOW() + (%s * INTERVAL '1 day')) "
            "ON CONFLICT (kind, value, (COALESCE(tenant, ''))) WHERE removed_at IS NULL DO UPDATE SET "
            "reason=EXCLUDED.reason, level=EXCLUDED.level, account_key=EXCLUDED.account_key, "
            "expires_at=EXCLUDED.expires_at, updated_by=%s, updated_at=NOW() "
            "RETURNING id, (xmax = 0)",
            (kind, value, account_key, tenant, reason, level, actor[:60], days, actor[:60]))
        entry_id, created = cur.fetchone()
    label = _label(kind, value, tenant)
    soc_auth.audit(actor, "watchlist_add" if created else "watchlist_update", target=f"watch:{entry_id}",
                   detail=f"{label} | {days} day(s) | {'page' if level == 'ERROR' else 'alert'} | {reason}"[:2000],
                   ip=actor_ip)
    return True, (f"Watching {label} for {days} day{'s' if days > 1 else ''}." if created
                  else f"{label} was already watched: reason, level and expiry updated."), entry_id


def remove(entry_id, actor, actor_ip):
    """Stop watching. The row stays (removed_at), so the list can show who
    removed what, and a later entry for the same target starts fresh."""
    if not isinstance(entry_id, int) or isinstance(entry_id, bool) or not 0 < entry_id < 2 ** 31:
        return False, "Say which entry."
    with write_cursor("att_master") as cur:
        cur.execute("UPDATE soc_watchlist SET removed_at=NOW(), removed_by=%s WHERE id=%s AND removed_at IS NULL "
                    "RETURNING kind, value, tenant", (actor[:60], entry_id))
        row = cur.fetchone()
    if not row:
        return False, "That entry is not on the watchlist."
    soc_auth.audit(actor, "watchlist_remove", target=f"watch:{entry_id}", detail=_label(*row), ip=actor_ip)
    return True, "Removed from the watchlist."


def _label(kind, value, tenant=None):
    return {"ip": "address ", "cidr": "range ", "account": "account "}[kind] + value + (f" at {tenant}" if tenant else "")


# ── reads ────────────────────────────────────────────────────────────
def entries():
    """Active entries first, then the expired and removed ones of the last 30
    days. With the alerts each has raised (detection_state)."""
    with read_cursor("att_master") as cur:
        cur.execute(
            "SELECT w.id, w.kind, w.value, w.tenant, w.reason, w.level, w.created_by, w.created_at, w.expires_at, "
            "w.updated_by, w.updated_at, w.removed_by, w.removed_at, s.fired, s.last_fired, "
            "(w.removed_at IS NULL AND w.expires_at > NOW()) AS active "
            "FROM soc_watchlist w LEFT JOIN public.detection_state s ON s.rule=%s AND s.key = w.id::text "
            "WHERE (w.removed_at IS NULL AND w.expires_at > NOW()) "
            "OR COALESCE(w.removed_at, w.expires_at) > NOW() - INTERVAL '30 days' "
            "ORDER BY active DESC, COALESCE(s.last_fired, w.created_at) DESC LIMIT %s",
            (RULE, MAX_ACTIVE + MAX_HISTORY))
        rows = cur.fetchall()
    out = []
    for (i, kind, value, tenant, reason, level, by, at, expires, upd_by, upd_at, rm_by, rm_at, fired, last,
         active) in rows:
        out.append({"id": i, "kind": kind, "value": value, "company": tenant, "reason": reason, "level": level,
                    "added_by": by, "added_at": iso(at), "expires_at": iso(expires), "updated_by": upd_by,
                    "updated_at": iso(upd_at), "removed_by": rm_by, "removed_at": iso(rm_at),
                    "alerts": int(fired or 0), "last_alert": iso(last),
                    "status": "active" if active else ("removed" if rm_at else "expired")})
    return {"entries": out, "active": sum(1 for e in out if e["status"] == "active"), "max_active": MAX_ACTIVE,
            "alert_minutes": alert_minutes(), "expiry_days": list(EXPIRY_DAYS)}


def watching(value):
    """Active entries covering `value` (an address or an account), for Lookup."""
    from utils.client_ip import parse_ip
    value = _text(value)
    if not value:
        return []
    addr = parse_ip(value)
    with read_cursor("att_master") as cur:
        cur.execute("SELECT id, kind, value, tenant, reason, level, expires_at FROM soc_watchlist "
                    "WHERE removed_at IS NULL AND expires_at > NOW() AND kind = ANY(%s)",
                    (["ip", "cidr"] if addr is not None else ["account"],))
        rows = cur.fetchall()
    hits = []
    for i, kind, val, tenant, reason, level, expires in rows:
        if kind == "ip":
            match = str(addr) == val
        elif kind == "cidr":
            net = ipaddress.ip_network(val)
            match = addr.version == net.version and addr in net
        else:
            from utils.auth import _lockout_key
            match = _lockout_key(value).lower() == val.lower()
        if match:
            hits.append({"id": i, "kind": kind, "value": val, "company": tenant, "reason": reason, "level": level,
                         "expires_at": iso(expires)})
    return hits


# ── the detection (utils/detections.py, rule watchlist_hit) ──────────
def fetch_hits(cur):
    """Rows for the watchlist_hit rule: one per active entry with activity since
    its previous alert (and not still inside that alert's cooldown).
    -> [(entry id, kind, value, tenant, level, reason, events, types, last ip,
    companies, firewall hits, firewall layers)]. `cur` is on the public schema."""
    from utils.soc_scope import SOURCE_SQL
    cur.execute(
        "SELECT w.id, w.kind, w.value, w.account_key, w.tenant, w.level, w.reason, "
        "GREATEST(w.created_at, COALESCE(s.last_fired, w.created_at), NOW() - (%s * INTERVAL '1 hour')) "
        "FROM att_master.soc_watchlist w LEFT JOIN detection_state s ON s.rule = %s AND s.key = w.id::text "
        "WHERE w.removed_at IS NULL AND w.expires_at > NOW() "
        "AND (s.last_fired IS NULL OR s.last_fired < NOW() - (%s * INTERVAL '1 minute')) ORDER BY w.id",
        (LOOKBACK_HOURS, RULE, alert_minutes()))
    watch = cur.fetchall()
    if not watch:
        return []
    oldest = min(w[7] for w in watch)
    ranges = [(w[0], ipaddress.ip_network(w[2])) for w in watch if w[1] == "cidr"]
    seen = _addresses_seen(cur, oldest) if ranges else {"events": [], "firewall": []}
    rows = []
    for entry_id, kind, value, account_key, tenant, level, reason, since in watch:
        if kind == "account":
            types = _account_activity(cur, value, account_key, tenant, since)
            fw_hits, fw_layers, fw_last = 0, "", None
        else:
            if kind == "ip":
                ev_addrs = fw_addrs = [value]
            else:
                net = dict(ranges)[entry_id]
                ev_addrs = _in(seen["events"], net)
                fw_addrs = _in(seen["firewall"], net)
            types = _address_activity(cur, SOURCE_SQL, ev_addrs, since) if ev_addrs else []
            fw_hits, fw_layers, fw_last = _firewall_activity(cur, fw_addrs, since) if fw_addrs else (0, "", None)
        events = sum(t[1] for t in types)
        if not events and not fw_hits:
            continue
        last_ip = max(types, key=lambda t: t[2])[3] if types else fw_last
        companies = sorted({c for t in types for c in (t[4] or "").split(",") if c})
        summary = ", ".join(f"{t[0]} x{t[1]}" for t in sorted(types, key=lambda t: -t[1])[:4])
        if len(types) > 4:
            summary += f" and {len(types) - 4} more kind(s)"
        rows.append((entry_id, kind, value, tenant, level, reason, events, summary, last_ip, companies,
                     fw_hits, fw_layers))
    return rows


def _in(addresses, net):
    from utils.client_ip import parse_ip
    out = []
    for a in addresses:
        addr = parse_ip(a)
        if addr is not None and addr.version == net.version and addr in net:
            out.append(a)
    return out


def _addresses_seen(cur, since):
    """Every address events and firewall blocks were about since `since`, to
    match against the watched ranges in Python."""
    from utils.soc_scope import SOURCE_SQL
    cur.execute("SELECT DISTINCT ip FROM (" + SOURCE_SQL + ") src WHERE created_at >= %s AND ip IS NOT NULL "  # nosec B608 -- fixed SQL
                "AND " + _NOT_ACTIVITY, (since,))
    events = [r[0] for r in cur.fetchall()]
    cur.execute("SELECT DISTINCT src_ip FROM att_master.firewall_events WHERE received_at >= %s AND src_ip IS NOT NULL",
                (since,))
    return {"events": events, "firewall": [r[0] for r in cur.fetchall()]}


def _address_activity(cur, source_sql, addrs, since):
    """-> [(event type, count, last at, last address, companies)]."""
    cur.execute(
        "SELECT event_type, COUNT(*), MAX(created_at), (array_agg(ip ORDER BY created_at DESC))[1], "
        "string_agg(DISTINCT NULLIF(tenant, ''), ',') FROM (" + source_sql + ") src "  # nosec B608 -- fixed SQL
        "WHERE created_at >= %s AND (request_ip = ANY(%s) OR identifier = ANY(%s)) AND ip = ANY(%s) "
        "AND " + _NOT_ACTIVITY + " GROUP BY event_type",
        (since, addrs, addrs, addrs))
    return cur.fetchall()


def _account_activity(cur, value, account_key, tenant, since):
    sql = ("SELECT event_type, COUNT(*), MAX(created_at), (array_agg(ip ORDER BY created_at DESC))[1], "
           "string_agg(DISTINCT NULLIF(tenant, ''), ',') FROM security_events "
           "WHERE created_at >= %s AND (lower(identifier) = lower(%s)"
           + (" OR " + _ACCOUNT_KEY_SQL + " = %s" if account_key else "") + ") AND " + _NOT_ACTIVITY)
    params = [since, value] + ([account_key] if account_key else [])
    if tenant:
        sql += " AND lower(COALESCE(tenant, '')) = %s"
        params.append(tenant)
    cur.execute(sql + " GROUP BY event_type", params)
    return cur.fetchall()


def _firewall_activity(cur, addrs, since):
    """-> (blocks, layers, the address of the latest block)."""
    cur.execute("SELECT COALESCE(SUM(hits), 0), string_agg(DISTINCT layer, ', '), "
                "(array_agg(src_ip ORDER BY occurred_at DESC))[1] FROM att_master.firewall_events "
                "WHERE src_ip = ANY(%s) AND received_at >= %s", (addrs, since))
    hits, layers, last = cur.fetchone()
    return int(hits or 0), layers or "", last


def describe(row):
    """The watchlist_hit rule's describe(): -> (key, description, fields)."""
    (entry_id, kind, value, tenant, level, reason, events, summary, last_ip, companies, fw_hits, fw_layers) = row
    what = {"ip": f"Watched address {value}", "cidr": f"An address in the watched range {value}",
            "account": f"Watched account '{_mask(value)}'" + (f" at {tenant}" if tenant else "")}[kind]
    parts = []
    if events:
        parts.append(f"{events} event(s): {summary}" + (f", latest from {last_ip}" if last_ip and kind != "ip" else "")
                     + (f", at {', '.join(companies[:3])}" if companies and not tenant else ""))
    if fw_hits:
        parts.append(f"{fw_hits} firewall block(s) ({fw_layers})")
    description = (f"{what} was active again: {'; '.join(parts)}. On the watchlist (#{entry_id}) because: "
                   f"{reason}")[:1000]
    fields = {"level": level, "reason": f"watch {entry_id}", "count": int(events) + int(fw_hits)}
    if kind == "account":
        fields["identifier"] = _mask(value)
        if last_ip:
            fields["ip"] = last_ip
    else:
        # The address the alert is about, so Lookup for it shows the alert too.
        fields["identifier"] = last_ip or value
        fields["ip"] = last_ip or value
    return str(entry_id), description, fields
