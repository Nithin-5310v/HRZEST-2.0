# -*- coding: utf-8 -*-
"""Rule suppressions: silence one detection rule for one address, range,
account, or the exact finding an alert came from, for a while.

A rule that keeps firing on something an analyst has checked -- a customer's
office that mistypes passwords, an HR person who exports every Friday, a
partner's authorised scanner -- trains people to ignore the alert, and then
the real one is ignored too. Changing the rule's threshold for everyone is the
wrong fix. A suppression silences that rule for that one thing only, with a
reason, for at most SUPPRESS_DAYS, and can be lifted at any time.

  * One rule per suppression: every other rule still fires for the same
    address or account, and the rule still fires for everything else.
  * The detection engine still evaluates and claims the finding
    (utils/detections.evaluate); it only does not raise the alert. Each
    alert held back is counted on the suppression with the latest
    description, so the console shows what is being silenced.
  * A broken lookup never silences anything: if the suppressions cannot be
    read, every alert goes out.
  * Adding and removing a suppression is in the SOC audit log; removed and
    expired ones stay listed for 30 days.

Entries live in att_master.soc_suppressions (migrations/soc_tables.py).
"""
import ipaddress

from utils import soc_auth
from utils.soc_db import read_cursor, write_cursor
from utils.soc_util import clamp_int, iso

KINDS = ("key", "ip", "cidr", "account")
SUPPRESS_DAYS = (1, 7, 30)
MAX_ACTIVE = 200
MAX_HISTORY = 200
# Silencing a watch means removing it from the watchlist, where that is visible.
UNSUPPRESSIBLE = ("watchlist_hit",)


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def rule_names():
    from utils.detections import RULES
    return [r.name for r in RULES if r.name not in UNSUPPRESSIBLE]


# ── changes ──────────────────────────────────────────────────────────
def add(rule, reason, days, actor, actor_ip, *, target=None, key=None, label=None):
    """Silence `rule` for `target` (an address, range or account) or for the
    finding `key` (detection_key of an alert), for `days` days. Silencing the
    same thing again replaces the reason and expiry. -> (ok, message, id)."""
    from utils import soc_taxonomy as tax
    if not isinstance(rule, str) or rule not in rule_names():
        return False, "Choose the detection rule to silence.", None
    reason = _text(reason)
    if not 3 <= len(reason) <= 240:
        return False, "Say why it is safe to silence (3-240 characters).", None
    days = clamp_int(days, 0, 0, 10 ** 6)          # exactly one of the offered lengths, never clamped to one
    if days not in SUPPRESS_DAYS:
        return False, "Choose how long: 1, 7 or 30 days.", None
    account_key = None
    key = _text(key)
    if key:
        if len(key) > 200:
            return False, "That alert cannot be silenced on its own; silence its address or account instead.", None
        kind, value = "key", key
        label = (_text(label) or key)[:200]
    else:
        from utils.soc_watchlist import parse_target
        kind, value, problem = parse_target(target, "silence")
        if problem:
            return False, problem, None
        label = value
        if kind == "account":
            from utils.auth import _account_key
            account_key = _account_key(value)
    with write_cursor("att_master") as cur:
        cur.execute("SELECT COUNT(*) FROM soc_suppressions WHERE removed_at IS NULL AND expires_at > NOW()")
        if cur.fetchone()[0] >= MAX_ACTIVE:
            return False, f"{MAX_ACTIVE} suppressions are active. Remove some first: each one is a blind spot.", None
        cur.execute(
            "INSERT INTO soc_suppressions (rule, kind, value, account_key, label, reason, created_by, expires_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s, NOW() + (%s * INTERVAL '1 day')) "
            "ON CONFLICT (rule, kind, value) WHERE removed_at IS NULL DO UPDATE SET "
            "reason=EXCLUDED.reason, label=EXCLUDED.label, expires_at=EXCLUDED.expires_at, "
            "created_by=EXCLUDED.created_by, created_at=NOW() "
            "RETURNING id, (xmax = 0)",
            (rule, kind, value, account_key, label, reason, actor[:60], days))
        sid, created = cur.fetchone()
    rule_label = tax.DETECTIONS.get(rule, (rule,))[0]
    soc_auth.audit(actor, "suppression_add" if created else "suppression_update", target=f"suppression:{sid}",
                   detail=f"{rule} | {kind} {label} | {days} day(s) | {reason}"[:2000], ip=actor_ip)
    return True, f"'{rule_label}' is silenced for {label} for {days} day{'s' if days > 1 else ''}.", sid


def remove(sid, actor, actor_ip):
    if not isinstance(sid, int) or isinstance(sid, bool) or not 0 < sid < 2 ** 31:
        return False, "Say which suppression."
    with write_cursor("att_master") as cur:
        cur.execute("UPDATE soc_suppressions SET removed_at=NOW(), removed_by=%s WHERE id=%s AND removed_at IS NULL "
                    "RETURNING rule, kind, label", (actor[:60], sid))
        row = cur.fetchone()
    if not row:
        return False, "That suppression is not active."
    soc_auth.audit(actor, "suppression_remove", target=f"suppression:{sid}", detail=f"{row[0]} | {row[1]} {row[2]}",
                   ip=actor_ip)
    return True, "The rule alerts for it again."


# ── reads ────────────────────────────────────────────────────────────
def entries():
    """Active suppressions first, then those removed or expired in the last 30 days."""
    from utils import soc_taxonomy as tax
    with read_cursor("att_master") as cur:
        cur.execute(
            "SELECT id, rule, kind, value, label, reason, created_by, created_at, expires_at, removed_by, removed_at, "
            "held_back, last_held_at, last_detail, (removed_at IS NULL AND expires_at > NOW()) AS active "
            "FROM soc_suppressions WHERE (removed_at IS NULL AND expires_at > NOW()) "
            "OR COALESCE(removed_at, expires_at) > NOW() - INTERVAL '30 days' "
            "ORDER BY active DESC, created_at DESC LIMIT %s", (MAX_ACTIVE + MAX_HISTORY,))
        rows = cur.fetchall()
    out = [{"id": i, "rule": rule, "rule_label": tax.DETECTIONS.get(rule, (rule,))[0], "kind": kind, "value": value,
            "label": label or value, "reason": reason, "added_by": by, "added_at": iso(at), "expires_at": iso(exp),
            "removed_by": rm_by, "removed_at": iso(rm_at), "held_back": held, "last_held_at": iso(last_at),
            "last_detail": last_detail, "status": "active" if active else ("removed" if rm_at else "expired")}
           for (i, rule, kind, value, label, reason, by, at, exp, rm_by, rm_at, held, last_at, last_detail, active)
           in rows]
    rules = [{"name": n, "label": tax.DETECTIONS.get(n, (n,))[0]} for n in rule_names()]
    return {"suppressions": out, "active": sum(1 for e in out if e["status"] == "active"),
            "rules": sorted(rules, key=lambda r: r["label"]), "days": list(SUPPRESS_DAYS)}


# ── the engine side (utils/detections.evaluate) ──────────────────────
class Silencer:
    __slots__ = ("id", "kind", "value", "account_key", "net")

    def __init__(self, sid, kind, value, account_key):
        self.id, self.kind, self.value, self.account_key = sid, kind, value, account_key
        self.net = ipaddress.ip_network(value) if kind == "cidr" else None


def active_for(cursor, rule):
    """The rule's active suppressions, read on the engine's own connection.
    Never raises: a lookup that fails silences nothing."""
    try:
        cursor.execute("SELECT id, kind, value, account_key FROM att_master.soc_suppressions "
                       "WHERE rule=%s AND removed_at IS NULL AND expires_at > NOW()", (rule,))
        return [Silencer(*row) for row in cursor.fetchall()]
    except Exception as exc:
        from extensions import app_log
        app_log.warning("detections: suppressions for %s could not be read, none applied: %s", rule,
                        type(exc).__name__)
        return []


def match(silencers, key, fields):
    """The first suppression that covers this finding, or None. `key` is the
    finding's full key, `fields` what the rule reported (ip, identifier)."""
    if not silencers:
        return None
    from utils.client_ip import parse_ip
    addrs = []
    for name in ("ip", "identifier"):
        addr = parse_ip(fields.get(name)) if isinstance(fields.get(name), str) else None
        if addr is not None:
            addrs.append(addr)
    ident = str(fields.get("identifier") or "").strip().lower()
    for s in silencers:
        if s.kind == "key" and s.value == key:
            return s
        if s.kind == "ip" and any(str(a) == s.value for a in addrs):
            return s
        if s.kind == "cidr" and any(a.version == s.net.version and a in s.net for a in addrs):
            return s
        if s.kind == "account" and (ident == s.value.lower() or (s.account_key and s.account_key in key)):
            return s
    return None


def held_back(cursor, silencer, description):
    """Count an alert the suppression kept from going out."""
    try:
        cursor.execute("UPDATE att_master.soc_suppressions SET held_back = held_back + 1, last_held_at = NOW(), "
                       "last_detail = %s WHERE id = %s", (description[:500], silencer.id))
    except Exception as exc:
        from extensions import app_log
        app_log.warning("detections: could not count a suppressed alert: %s", type(exc).__name__)
