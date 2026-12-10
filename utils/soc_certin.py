"""CERT-In 6-hour incident reporting, tracked on SOC cases.

The CERT-In Cyber Security Directions of 28 April 2022 (under section 70B(6)
of the IT Act, 2000), direction (ii): service providers, intermediaries, data
centres, body corporates and Government organisations must report the cyber
incidents listed in the Directions' Annexure I to CERT-In within 6 hours of
noticing them or being told about them, by email (incident@cert-in.org.in),
phone (1800-11-4949) or fax (1800-11-6969). CERT-In's FAQ on the Directions
(Q30): send what is known at the time of reporting; the rest may follow within
a reasonable time.

An analyst marks a case reportable, with its Annexure I type and when the
incident was noticed. The clock runs from that moment, not from when the case
was opened. The console shows the time left (case drawer, Cases, header),
records when and how the report was sent, and builds the details to send.

A case can also be flagged as involving personal data. The DPDP Act, 2023 has
its own breach intimation (to the Data Protection Board and the people
affected) whose timing the DPDP Rules set. This console has not verified that
timing, so it does not count down to it: it says so instead.

Times sent by the browser are "seconds ago", so the browser's time zone and the
database clock never have to agree; the database stores NOW() minus that.
"""
import datetime

from utils import soc_auth, soc_scope
from utils.soc_db import read_cursor, write_cursor

DEADLINE_HOURS = 6
MAX_BACK_DAYS = 30                      # how far back "noticed" or "reported" may be put
FORM_URL = "https://www.cert-in.org.in/PDF/certinirform.pdf"
CONTACT = {"email": "incident@cert-in.org.in", "phone": "1800-11-4949", "fax": "1800-11-6969"}
CHANNELS = {"email": "email", "phone": "phone", "fax": "fax", "other": "another way"}

# Annexure I of the Directions, in its order; a case stores the number (1-20).
TYPES = (
    ("i", "Targeted scanning/probing of critical networks/systems"),
    ("ii", "Compromise of critical systems/information"),
    ("iii", "Unauthorised access of IT systems/data"),
    ("iv", "Defacement of website or intrusion into a website and unauthorised changes such as inserting "
           "malicious code, links to external websites etc."),
    ("v", "Malicious code attacks such as spreading of virus/worm/Trojan/Bots/Spyware/Ransomware/Cryptominers"),
    ("vi", "Attack on servers such as Database, Mail and DNS and network devices such as Routers"),
    ("vii", "Identity Theft, spoofing and phishing attacks"),
    ("viii", "Denial of Service (DoS) and Distributed Denial of Service (DDoS) attacks"),
    ("ix", "Attacks on Critical infrastructure, SCADA and operational technology systems and Wireless networks"),
    ("x", "Attacks on Application such as E-Governance, E-Commerce etc."),
    ("xi", "Data Breach"),
    ("xii", "Data Leak"),
    ("xiii", "Attacks on Internet of Things (IoT) devices and associated systems, networks, software, servers"),
    ("xiv", "Attacks or incident affecting Digital Payment systems"),
    ("xv", "Attacks through Malicious mobile Apps"),
    ("xvi", "Fake mobile Apps"),
    ("xvii", "Unauthorised access to social media accounts"),
    ("xviii", "Attacks or malicious/suspicious activities affecting Cloud computing "
              "systems/servers/software/applications"),
    ("xix", "Attacks or malicious/suspicious activities affecting systems/servers/networks/software/applications "
            "related to Big Data, Block chain, virtual assets, virtual asset exchanges, custodian wallets, Robotics, "
            "3D and 4D Printing, additive manufacturing, Drones"),
    ("xx", "Attacks or malicious/suspicious activities affecting systems/servers/software/applications related to "
           "Artificial Intelligence and Machine Learning"),
)

DPDP_NOTE = ("The DPDP Act, 2023 may also require telling the Data Protection Board of India and each person "
             "affected about a personal data breach. Its timing and form are set by the DPDP Rules; this console "
             "has not verified them and does not count down to them. Confirm with your legal or privacy lead.")

# The columns of a case that describe its CERT-In report (utils/soc_queries._CASE_COLS adds them).
CASE_COLS = ("certin_type, certin_noticed_at, certin_reported_at, certin_reported_by, certin_channel, "
             "certin_reference, personal_data, "
             f"EXTRACT(EPOCH FROM certin_noticed_at + INTERVAL '{DEADLINE_HOURS} hours' - NOW())::float8")
CASE_COL_COUNT = 8


def type_label(no):
    code, text = TYPES[no - 1]
    return f"{code}. {text}"


def meta():
    """What the case drawer needs to offer the choices."""
    return {"types": [{"no": i, "code": c, "label": t} for i, (c, t) in enumerate(TYPES, 1)],
            "deadline_hours": DEADLINE_HOURS, "max_back_days": MAX_BACK_DAYS, "contact": CONTACT,
            "form_url": FORM_URL, "channels": list(CHANNELS), "dpdp_note": DPDP_NOTE}


def shape(values, iso):
    """A case's CERT-In columns (CASE_COLS, in order) -> its report state, or None
    when the case is not marked reportable."""
    t, noticed, reported, by, channel, ref, personal, left = values
    if not t:
        return None
    due = noticed + datetime.timedelta(hours=DEADLINE_HOURS) if noticed else None
    taken = (reported - noticed).total_seconds() if reported and noticed else None
    if reported:
        state = "on_time" if taken is not None and taken <= DEADLINE_HOURS * 3600 else "late"
    else:
        state = "due" if left is not None and left > 0 else "overdue"
    return {"type": t, "code": TYPES[t - 1][0], "label": TYPES[t - 1][1], "noticed_at": iso(noticed),
            "due_at": iso(due), "left_s": None if reported or left is None else int(left), "state": state,
            "reported_at": iso(reported), "reported_by": by, "channel": channel, "reference": ref,
            "taken_s": None if taken is None else int(taken), "personal_data": bool(personal)}


def _text(value, most):
    return value.strip()[:most] if isinstance(value, str) else ""


def _seconds_ago(value):
    """A browser's "so many seconds ago" -> int, or None when it is not a number
    between now and MAX_BACK_DAYS ago."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        s = int(float(value))
    except (TypeError, ValueError):
        return None
    return s if 0 <= s <= MAX_BACK_DAYS * 86400 else None


def dur(seconds):
    """4 h 10 min, 25 min, 2 d 3 h."""
    m = int(abs(seconds)) // 60
    if m < 60:
        return f"{m} min"
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h} h {m} min" if m else f"{h} h"
    d, h = divmod(h, 24)
    return f"{d} d {h} h" if h else f"{d} d"


def _note(cur, case_id, actor, body):
    cur.execute("INSERT INTO soc_case_notes (case_id, author, body) VALUES (%s,%s,%s)", (case_id, actor, body))


def _invalidate():
    from utils import soc_queries
    soc_queries.clear_cache()


# ── actions ──────────────────────────────────────────────────────────
def mark(case_id, type_no, noticed_ago_s, personal_data, actor, actor_ip):
    """Mark a case reportable (or change its type, noticed time or personal-data
    flag). -> (ok, message)."""
    t = type_no if isinstance(type_no, int) and not isinstance(type_no, bool) else None
    if isinstance(type_no, str) and type_no.isdigit():
        t = int(type_no)
    if t is None or not 1 <= t <= len(TYPES):
        return False, "Pick the incident type from CERT-In's Annexure I."
    ago = _seconds_ago(noticed_ago_s)
    if ago is None:
        return False, f"Say when the incident was noticed: now, or up to {MAX_BACK_DAYS} days ago."
    personal = personal_data is True
    with write_cursor("att_master") as cur:
        cur.execute("SELECT certin_type, certin_reported_at, NOW() - make_interval(secs => %s) > certin_reported_at "
                    "FROM soc_cases WHERE id=%s FOR UPDATE", (ago, case_id))
        row = cur.fetchone()
        if not row:
            return False, "No such case."
        before, reported, after_report = row
        if after_report:
            return False, "It was reported to CERT-In before that time: it must have been noticed earlier."
        cur.execute("UPDATE soc_cases SET certin_type=%s, certin_noticed_at=NOW() - make_interval(secs => %s), "
                    "personal_data=%s, updated_at=NOW(), first_response_at=COALESCE(first_response_at, NOW()) "
                    "WHERE id=%s", (t, ago, personal, case_id))
        when = "now" if ago < 60 else dur(ago) + " before this note"
        _note(cur, case_id, actor,
              ("CERT-In details changed" if before else "Marked reportable to CERT-In") +
              f": Annexure I {type_label(t)}. Noticed {when}; report due within {DEADLINE_HOURS} hours of noticing." +
              (" Personal data is involved." if personal else ""))
    soc_auth.audit(actor, "certin_updated" if before else "certin_marked", target=f"case:{case_id}",
                   detail=f"type {TYPES[t - 1][0]}, noticed {ago}s before, personal_data={personal}", ip=actor_ip)
    _invalidate()
    return True, "Marked reportable to CERT-In." if not before else "CERT-In details saved."


def unmark(case_id, reason, actor, actor_ip):
    """Not reportable after all. A case already reported keeps its record."""
    reason = _text(reason, 500)
    if len(reason) < 3:
        return False, "Say why it is not reportable (3-500 characters)."
    with write_cursor("att_master") as cur:
        cur.execute("SELECT certin_type, certin_reported_at FROM soc_cases WHERE id=%s FOR UPDATE", (case_id,))
        row = cur.fetchone()
        if not row:
            return False, "No such case."
        if not row[0]:
            return False, "This case is not marked reportable."
        if row[1]:
            return False, "It was already reported to CERT-In; that record stays."
        cur.execute("UPDATE soc_cases SET certin_type=NULL, certin_noticed_at=NULL, updated_at=NOW() WHERE id=%s",
                    (case_id,))
        _note(cur, case_id, actor, "Not reportable to CERT-In after all: " + reason)
    soc_auth.audit(actor, "certin_unmarked", target=f"case:{case_id}", detail=reason[:200], ip=actor_ip)
    _invalidate()
    return True, "No longer marked reportable."


def record_report(case_id, reported_ago_s, channel, reference, actor, actor_ip):
    """Record that (and how) the case was reported to CERT-In; again to correct it."""
    if channel not in CHANNELS:
        return False, "Say how it was reported: email, phone, fax or another way."
    ago = _seconds_ago(reported_ago_s)
    if ago is None:
        return False, f"Say when it was reported: now, or up to {MAX_BACK_DAYS} days ago."
    reference = _text(reference, 120) or None
    with write_cursor("att_master") as cur:
        cur.execute("SELECT certin_type, certin_reported_at, NOW() - make_interval(secs => %s) < certin_noticed_at "
                    "FROM soc_cases WHERE id=%s FOR UPDATE", (ago, case_id))
        row = cur.fetchone()
        if not row:
            return False, "No such case."
        t, before, too_early = row
        if not t:
            return False, "Mark the case reportable first: the report needs its type and when it was noticed."
        if too_early:
            return False, "That is before the incident was noticed."
        cur.execute("UPDATE soc_cases SET certin_reported_at=NOW() - make_interval(secs => %s), certin_reported_by=%s, "
                    "certin_channel=%s, certin_reference=%s, updated_at=NOW(), "
                    "first_response_at=COALESCE(first_response_at, NOW()) WHERE id=%s "
                    "RETURNING EXTRACT(EPOCH FROM certin_reported_at - certin_noticed_at)::float8",
                    (ago, actor, channel, reference, case_id))
        taken = cur.fetchone()[0]
        limit = DEADLINE_HOURS * 3600
        verdict = (f"within the {DEADLINE_HOURS} hours" if taken <= limit
                   else f"{dur(taken - limit)} past the {DEADLINE_HOURS} hours")
        _note(cur, case_id, actor,
              ("Correction: reported" if before else "Reported") + f" to CERT-In by {CHANNELS[channel]}" +
              (f" (reference {reference})" if reference else "") + f", {dur(taken)} after it was noticed: {verdict}.")
    soc_auth.audit(actor, "certin_report_corrected" if before else "certin_reported", target=f"case:{case_id}",
                   detail=f"{channel}, {int(taken)}s after noticing" + (f", ref {reference}" if reference else ""),
                   ip=actor_ip)
    _invalidate()
    return True, "Recorded as reported to CERT-In."


# ── the header ───────────────────────────────────────────────────────
def clock():
    """Reports owed: how many, how many past the 6 hours, the soonest due.
    The case of the most urgent one is what the header tag opens."""
    with read_cursor("att_master") as cur:
        cur.execute("SELECT id, EXTRACT(EPOCH FROM certin_noticed_at + (%s * INTERVAL '1 hour') - NOW())::float8 "
                    "FROM soc_cases WHERE certin_type IS NOT NULL AND certin_reported_at IS NULL "
                    "ORDER BY certin_noticed_at, id LIMIT 500", (DEADLINE_HOURS,))
        rows = cur.fetchall()
    if not rows:
        return {"pending": 0, "overdue": 0, "next_left_s": None, "case_id": None}
    return {"pending": len(rows), "overdue": sum(1 for _, left in rows if left <= 0),
            "next_left_s": int(rows[0][1]), "case_id": rows[0][0]}


# ── the report details ───────────────────────────────────────────────
_IST = "to_char((s AT TIME ZONE current_setting('TimeZone')) AT TIME ZONE 'Asia/Kolkata', 'YYYY-MM-DD HH24:MI')"
_UTC = "to_char((s AT TIME ZONE current_setting('TimeZone')) AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI')"


def _clock_times(cur, stamps):
    """{database-clock timestamp: '2026-12-08 15:10 IST (09:40 UTC)'}. The columns
    hold the database's wall clock with no zone; the database knows its zone."""
    stamps = sorted({s for s in stamps if s is not None})
    if not stamps:
        return {}
    cur.execute(f"SELECT s, {_IST}, {_UTC} FROM unnest(%s::timestamp[]) AS s", (stamps,))  # nosec B608 -- constants
    return {s: f"{ist} IST ({utc} UTC)" for s, ist, utc in cur.fetchall()}


def _mask(value):
    if value and "@" in value:
        local, _, domain = value.partition("@")
        return f"{local[:1]}***@{domain}"
    return value


def _one_line(value):
    return " ".join(str(value).split()) if value else ""


def _block(value):
    lines = [ln.rstrip() for ln in str(value or "").replace("\r", "").split("\n")]
    text = "\n".join("  " + ln if ln else "" for ln in lines).strip("\n")
    return text or "  (none recorded)"


def report(case_id, actor, actor_ip):
    """The case's details for CERT-In's incident reporting form, as plain text.
    -> (ok, message, {"filename", "text"})."""
    from utils import soc_queries
    with read_cursor("att_master") as cur:
        cur.execute("SELECT id, title, severity, status, summary, resolution, source_event_id, created_at, LOCALTIMESTAMP, "
                    + CASE_COLS + " FROM soc_cases WHERE id=%s", (case_id,))  # nosec B608 -- constant columns
        row = cur.fetchone()
        if not row:
            return False, "No such case.", None
        cid, title, severity, status, summary, resolution, event_id, created, now = row[:9]
        certin_values = row[9:9 + CASE_COL_COUNT]
        if not certin_values[0]:
            return False, "Mark the case reportable first: the report needs its type and when it was noticed.", None
        t, noticed, reported, by, channel, ref, personal, left = certin_values
        cur.execute("SELECT author, body, created_at FROM soc_case_notes WHERE case_id=%s ORDER BY id LIMIT 200",
                    (case_id,))
        notes = cur.fetchall()
    event, event_at = None, None
    due = noticed + datetime.timedelta(hours=DEADLINE_HOURS)
    with read_cursor("public") as cur:
        if event_id:
            cur.execute("SELECT " + soc_queries.EV_COLS + " FROM (" + soc_scope.SOURCE_SQL + ") src "  # nosec B608
                        "WHERE id=%s", (event_id,))
            erow = cur.fetchone()
            if erow:
                event, event_at = soc_queries.shape_event(erow), erow[9]
        at = _clock_times(cur, [now, noticed, due, reported, created, event_at] + [n[2] for n in notes])

    limit = DEADLINE_HOURS * 3600
    if reported:
        taken = (reported - noticed).total_seconds()
        reported_line = (f"{at[reported]} by {CHANNELS.get(channel, channel)}" + (f", reference {ref}" if ref else "")
                         + f", recorded by {by}: {dur(taken)} after noticing, "
                         + (f"within the {DEADLINE_HOURS} hours" if taken <= limit
                            else f"{dur(taken - limit)} past the {DEADLINE_HOURS} hours"))
        due_line = at[due]
    else:
        reported_line = "not yet"
        due_line = at[due] + (f" ({dur(left)} left)" if left > 0 else f" ({dur(left)} overdue)")

    out = [f"CERT-In incident report: details from HRZEST SOC case #{cid}",
           f"Prepared {at[now]} by {actor}.",
           "",
           f"Report to CERT-In within {DEADLINE_HOURS} hours of noticing the incident: email {CONTACT['email']}, "
           f"phone {CONTACT['phone']}, fax {CONTACT['fax']}.",
           f"Incident reporting form: {FORM_URL}",
           "Send what is known now; the rest can follow (CERT-In FAQ on the Directions of 28.04.2022, Q30).",
           "",
           "INCIDENT",
           f"  Type (Annexure I): {type_label(t)}",
           f"  Title:             {_one_line(title)}",
           f"  Severity / status: {severity} / {status.replace('_', ' ')}",
           f"  Noticed:           {at[noticed]}",
           f"  Report due by:     {due_line}",
           f"  Reported:          {reported_line}",
           f"  Personal data:     {'yes (see PERSONAL DATA below)' if personal else 'not marked'}",
           f"  Case opened:       {at[created]}",
           "",
           "DESCRIPTION",
           _block(summary),
           "",
           "FINDINGS SO FAR",
           _block(resolution),
           ""]
    if event:
        out += ["EVIDENCE",
                f"  Source event #{event['id']}: {event['label']} ({event['event_type']}, {event['level']})",
                f"  When:     {at.get(event_at, '')}"]
        out += [f"  {k:<9} {v}" for k, v in (("Source:", event["ip"]), ("Request:", _one_line(
            f"{event['method'] or ''} {event['path'] or ''}")), ("Company:", event["tenant"]),
            ("Account:", _mask(event["identifier"])), ("Message:", _one_line(event["message"]))) if v]
        out.append("")
    out.append("ACTIONS TAKEN (case timeline)")
    out += [f"  {at[when]}  {author}: {_one_line(body)}" for author, body, when in notes] or ["  (none recorded)"]
    out.append("")
    if personal:
        out += ["PERSONAL DATA", "  " + DPDP_NOTE, ""]
    out += ["NOT IN THIS CONSOLE",
            "  Add your organisation and its point of contact for CERT-In (name, designation, organisation,",
            "  office address, email, mobile, office phone and fax: Annexure II of the Directions), and the",
            "  affected systems."]
    soc_auth.audit(actor, "certin_report_exported", target=f"case:{cid}", ip=actor_ip)
    return True, "ok", {"filename": f"certin-case-{cid}.txt", "text": "\n".join(out) + "\n"}
