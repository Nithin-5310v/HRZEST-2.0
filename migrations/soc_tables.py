# -*- coding: utf-8 -*-
"""att_master tables behind the SOC console (blueprints/soc.py).

They live in the platform's own master schema, never in a tenant schema: SOC
staff are platform operators, and nothing a tenant admin can reach should be
able to read or write these rows.

  soc_users       analyst accounts. Sign-in is an emailed one-time code for the
                  addresses in SOC_LOGIN_EMAILS, then the person's password,
                  set at their first sign-in (utils/soc_auth.py). The TOTP /
                  enroll-code columns are left over from the earlier
                  username + password + authenticator login and are no longer read
  soc_cases       triage / incident cases opened from events, detections or logs
  soc_case_notes  analyst notes on a case
  soc_audit_log   every SOC login and action. Append-only: triggers reject
                  UPDATE, DELETE and TRUNCATE, so an analyst (or an attacker
                  holding an analyst session) cannot quietly rewrite their own trail.
  soc_ban_reviews addresses automated detections want banned, awaiting an
                  analyst's ban / dismiss / trust decision
  soc_alert_states where each alert stands: acknowledged or closed, by whom and
                  when. An alert with no row is new. Kept apart from
                  security_events, which is append-only and hash-chained
  soc_watchlist   addresses, ranges and accounts being watched: any activity
                  raises an alert until the entry expires
  soc_suppressions one detection rule silenced for one address, range, account
                  or finding until it expires, with the alerts it held back

The trigger is a speed bump against the application role, not a defence
against a database owner; for that, ship these rows off-box with the rest of
the audit stream (see docs/SECURITY_HARDENING.md).
"""
from .audit_integrity import _chain_fn_sql, no_truncate_trigger_sql

STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS soc_users (
        id                  SERIAL PRIMARY KEY,
        username            VARCHAR(60)  NOT NULL UNIQUE,
        email               VARCHAR(200),
        password_hash       TEXT         NOT NULL,
        role                VARCHAR(12)  NOT NULL DEFAULT 'viewer'
                            CHECK (role IN ('viewer','analyst','admin')),
        totp_secret         TEXT,
        totp_enabled        BOOLEAN      NOT NULL DEFAULT FALSE,
        totp_last_step      BIGINT       NOT NULL DEFAULT 0,
        enroll_code_hash    TEXT,
        active              BOOLEAN      NOT NULL DEFAULT TRUE,
        failed_count        INT          NOT NULL DEFAULT 0,
        locked_until        TIMESTAMP,
        last_login_at       TIMESTAMP,
        last_login_ip       VARCHAR(64),
        password_changed_at TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
        created_by          VARCHAR(60),
        created_at          TIMESTAMP    DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS soc_cases (
        id              SERIAL PRIMARY KEY,
        title           VARCHAR(200) NOT NULL,
        severity        VARCHAR(10)  NOT NULL DEFAULT 'medium'
                        CHECK (severity IN ('critical','high','medium','low','info')),
        status          VARCHAR(16)  NOT NULL DEFAULT 'open'
                        CHECK (status IN ('open','investigating','contained','resolved','false_positive')),
        assignee        VARCHAR(60),
        source_type     VARCHAR(20)  NOT NULL DEFAULT 'manual',
        source_event_id INT,
        summary         TEXT,
        resolution      TEXT,
        created_by      VARCHAR(60)  NOT NULL,
        created_at      TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
        updated_at      TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
        closed_at       TIMESTAMP
    )
    """,
    "ALTER TABLE soc_users ADD COLUMN IF NOT EXISTS enroll_code_hash TEXT",
    # Emailed one-time sign-in code: HMAC of the code (never the code), its
    # expiry, and when the last one went out (one per minute at most).
    "ALTER TABLE soc_users ADD COLUMN IF NOT EXISTS login_code_hash TEXT",
    "ALTER TABLE soc_users ADD COLUMN IF NOT EXISTS login_code_expires_at TIMESTAMP",
    "ALTER TABLE soc_users ADD COLUMN IF NOT EXISTS login_code_sent_at TIMESTAMP",
    # Bumped to end every open session of that person at once (password reset,
    # "Sign out everywhere"); each session remembers the value it started with.
    "ALTER TABLE soc_users ADD COLUMN IF NOT EXISTS session_epoch INT NOT NULL DEFAULT 0",
    # Accounts from the old username + password + authenticator login: their
    # password was set from the command line, not by the person after an emailed
    # code, so it is voided (the person sets their own at the next sign-in) and
    # the authenticator secret, which nothing reads any more, is erased. Nothing
    # writes these columns now, so this matches only once per old account.
    """
    UPDATE soc_users SET password_hash='!email-code-login', totp_secret=NULL, totp_enabled=FALSE,
           enroll_code_hash=NULL
     WHERE totp_secret IS NOT NULL OR totp_enabled OR enroll_code_hash IS NOT NULL
    """,
    "CREATE INDEX IF NOT EXISTS idx_soc_cases_status ON soc_cases (status, updated_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_soc_cases_event ON soc_cases (source_event_id)",
    """
    CREATE TABLE IF NOT EXISTS soc_case_notes (
        id         SERIAL PRIMARY KEY,
        case_id    INT          NOT NULL,
        author     VARCHAR(60)  NOT NULL,
        body       TEXT         NOT NULL,
        created_at TIMESTAMP    DEFAULT CURRENT_TIMESTAMP
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_soc_case_notes_case ON soc_case_notes (case_id, created_at)",
    """
    CREATE TABLE IF NOT EXISTS soc_audit_log (
        id         SERIAL PRIMARY KEY,
        actor      VARCHAR(60)  NOT NULL,
        action     VARCHAR(80)  NOT NULL,
        target     VARCHAR(200),
        detail     TEXT,
        ip         VARCHAR(64),
        created_at TIMESTAMP    DEFAULT CURRENT_TIMESTAMP
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_soc_audit_created ON soc_audit_log (created_at DESC)",
    # The console no longer looks addresses up at an outside service (it shows only
    # what HRZEST recorded), so the cache of those third-party answers goes too.
    "DROP TABLE IF EXISTS soc_ip_intel",
    """
    CREATE OR REPLACE FUNCTION soc_audit_log_immutable() RETURNS trigger AS $$
    BEGIN
        RAISE EXCEPTION 'soc_audit_log is append-only';
    END;
    $$ LANGUAGE plpgsql
    """,
    "DROP TRIGGER IF EXISTS trg_soc_audit_log_immutable ON soc_audit_log",
    """
    CREATE TRIGGER trg_soc_audit_log_immutable
    BEFORE UPDATE OR DELETE ON soc_audit_log
    FOR EACH ROW EXECUTE FUNCTION soc_audit_log_immutable()
    """,
    # The row trigger above never sees TRUNCATE; this statement-level one does.
    *no_truncate_trigger_sql("soc_audit_log", "soc_audit_log_immutable"),
    # Hash-chain soc_audit_log too, so a database owner who edits a SOC action
    # row (not just deletes it -- the immutability trigger already blocks that)
    # is caught the same way audit_logs/security_events are: every row carries
    # SHA-256(prev_hash || its columns) and the off-box anchor emitter ships the
    # head to Loki. att_master is the only schema with this table and has no
    # other chained table, so the chain-head pointer table is created right here
    # rather than by init_audit_integrity() (which never runs on att_master).
    # The BEFORE INSERT trigger is SECURITY DEFINER (built by _chain_fn_sql), so
    # the restricted runtime role can insert a SOC action and have it chained
    # without any write access to audit_chain_head. Existing rows written before
    # this migration keep NULL hashes and read as pre-chain "legacy" rows, never
    # as tampering -- same as the first deploy of the other two tables.
    """
    CREATE TABLE IF NOT EXISTS audit_chain_head (
        tbl        VARCHAR(64) PRIMARY KEY,
        head       VARCHAR(64) NOT NULL,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        start_hash VARCHAR(64),
        start_id   BIGINT,
        archived_rows BIGINT NOT NULL DEFAULT 0
    )
    """,
    "ALTER TABLE soc_audit_log ADD COLUMN IF NOT EXISTS prev_hash VARCHAR(64)",
    "ALTER TABLE soc_audit_log ADD COLUMN IF NOT EXISTS row_hash VARCHAR(64)",
    _chain_fn_sql("soc_audit_log"),
    "DROP TRIGGER IF EXISTS trg_soc_audit_log_chain ON soc_audit_log",
    """
    CREATE TRIGGER trg_soc_audit_log_chain
    BEFORE INSERT ON soc_audit_log
    FOR EACH ROW EXECUTE FUNCTION _audit_chain_soc_audit_log()
    """,
    # Addresses the WAF / rate limiter / honeypots want banned, waiting for an
    # analyst's decision (utils/soc_ban_review.py). One row per address.
    """
    CREATE TABLE IF NOT EXISTS soc_ban_reviews (
        ip                  VARCHAR(64)  PRIMARY KEY,
        status              VARCHAR(12)  NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('pending','banned','dismissed','trusted')),
        source              VARCHAR(20)  NOT NULL,
        reason              TEXT         NOT NULL,
        suggested_minutes   INT,
        hits                INT          NOT NULL DEFAULT 1,
        first_seen          TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
        last_seen           TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
        decided_by          VARCHAR(80),
        decided_at          TIMESTAMP,
        decision_note       TEXT,
        trusted_until       TIMESTAMP
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_soc_ban_reviews_status ON soc_ban_reviews (status, last_seen DESC)",
    # Alert triage (utils/soc_actions.triage_alerts): one row per alert someone has
    # acknowledged or closed. No row = new.
    """
    CREATE TABLE IF NOT EXISTS soc_alert_states (
        event_id    BIGINT       PRIMARY KEY,
        status      VARCHAR(16)  NOT NULL CHECK (status IN ('acknowledged','closed')),
        actor       VARCHAR(60)  NOT NULL,
        note        VARCHAR(240),
        updated_at  TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    # Block / allow decisions from every firewall layer (utils/firewall_events.py,
    # docs/FIREWALL.md): the AWS edge WAF, VPC flow logs, the host firewall,
    # nginx + ModSecurity, fail2ban and the app's own guards. One row per
    # decision, or per (source, rule, address, minute) when a reporter
    # aggregates; `hits` carries the count. `path` and `detail` are
    # attacker-controlled text: the console renders them as text only.
    """
    CREATE TABLE IF NOT EXISTS firewall_events (
        id           BIGSERIAL    PRIMARY KEY,
        occurred_at  TIMESTAMP    NOT NULL,
        received_at  TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
        layer        VARCHAR(16)  NOT NULL
                     CHECK (layer IN ('edge','network','host','proxy','fail2ban','app')),
        action       VARCHAR(12)  NOT NULL
                     CHECK (action IN ('block','allow','count','challenge','ban','unban')),
        src_ip       VARCHAR(64),
        dst_port     INT,
        protocol     VARCHAR(10),
        method       VARCHAR(10),
        host         VARCHAR(255),
        path         VARCHAR(512),
        rule         VARCHAR(200),
        detail       VARCHAR(500),
        country      VARCHAR(2),
        hits         INT          NOT NULL DEFAULT 1 CHECK (hits > 0),
        source       VARCHAR(64)  NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_firewall_events_time ON firewall_events (occurred_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_firewall_events_ip ON firewall_events (src_ip, occurred_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_firewall_events_layer ON firewall_events (layer, action, occurred_at DESC)",
    # One row per reporter (the app itself, each host's firewall agent): when it
    # last reported and the status it sent, so the console can say which layer
    # has gone quiet instead of showing a reassuring zero.
    """
    CREATE TABLE IF NOT EXISTS firewall_sources (
        source        VARCHAR(64)  PRIMARY KEY,
        first_seen    TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
        last_seen     TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
        last_ip       VARCHAR(64),
        events_total  BIGINT       NOT NULL DEFAULT 0,
        status_json   TEXT
    )
    """,
    # Addresses, ranges and accounts an analyst watches (utils/soc_watchlist.py):
    # any activity raises an alert until the entry expires or is removed. One
    # live row per target (and company, for an account); removed rows stay for
    # the history. `value` is the canonical address / network, or the account
    # name; `account_key` its keyed fingerprint, as sign-in events store it.
    """
    CREATE TABLE IF NOT EXISTS soc_watchlist (
        id           SERIAL       PRIMARY KEY,
        kind         VARCHAR(8)   NOT NULL CHECK (kind IN ('ip','cidr','account')),
        value        VARCHAR(160) NOT NULL,
        account_key  VARCHAR(16),
        tenant       VARCHAR(63),
        reason       VARCHAR(240) NOT NULL,
        level        VARCHAR(8)   NOT NULL DEFAULT 'WARNING' CHECK (level IN ('WARNING','ERROR')),
        created_by   VARCHAR(60)  NOT NULL,
        created_at   TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
        expires_at   TIMESTAMP    NOT NULL,
        updated_by   VARCHAR(60),
        updated_at   TIMESTAMP,
        removed_by   VARCHAR(60),
        removed_at   TIMESTAMP
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_soc_watchlist_live ON soc_watchlist (kind, value, (COALESCE(tenant, ''))) "
    "WHERE removed_at IS NULL",
    # One detection rule silenced for one address, range, account or finding key
    # (utils/soc_suppressions.py), until it expires or is removed. The engine
    # counts each alert it held back. One live row per (rule, kind, value).
    """
    CREATE TABLE IF NOT EXISTS soc_suppressions (
        id            SERIAL       PRIMARY KEY,
        rule          VARCHAR(60)  NOT NULL,
        kind          VARCHAR(8)   NOT NULL CHECK (kind IN ('key','ip','cidr','account')),
        value         VARCHAR(200) NOT NULL,
        account_key   VARCHAR(16),
        label         VARCHAR(200),
        reason        VARCHAR(240) NOT NULL,
        created_by    VARCHAR(60)  NOT NULL,
        created_at    TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
        expires_at    TIMESTAMP    NOT NULL,
        removed_by    VARCHAR(60),
        removed_at    TIMESTAMP,
        held_back     INT          NOT NULL DEFAULT 0,
        last_held_at  TIMESTAMP,
        last_detail   VARCHAR(500)
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_soc_suppressions_live ON soc_suppressions (rule, kind, value) "
    "WHERE removed_at IS NULL",
    # Response times (utils/soc_response.py). An alert's first acknowledgement
    # and its closing, kept apart from updated_at (the latest change), so closing
    # an acknowledged alert no longer erases when it was acknowledged. Rows from
    # before: their latest change stands in for both.
    "ALTER TABLE soc_alert_states ADD COLUMN IF NOT EXISTS acknowledged_at TIMESTAMP",
    "ALTER TABLE soc_alert_states ADD COLUMN IF NOT EXISTS acknowledged_by VARCHAR(60)",
    "ALTER TABLE soc_alert_states ADD COLUMN IF NOT EXISTS closed_at TIMESTAMP",
    "ALTER TABLE soc_alert_states ADD COLUMN IF NOT EXISTS closed_by VARCHAR(60)",
    "UPDATE soc_alert_states SET acknowledged_at = updated_at, acknowledged_by = actor WHERE acknowledged_at IS NULL",
    "UPDATE soc_alert_states SET closed_at = updated_at, closed_by = actor WHERE status = 'closed' AND closed_at IS NULL",
    # A case's first response: the first thing a person did on it (a status,
    # assignee or severity change, or a note). A case an analyst opens is
    # answered as it is opened; one the detection engine opens waits for someone.
    "ALTER TABLE soc_cases ADD COLUMN IF NOT EXISTS first_response_at TIMESTAMP",
    """
    UPDATE soc_cases c SET first_response_at = COALESCE(
        CASE WHEN c.created_by NOT LIKE 'system:%' THEN c.created_at END,
        (SELECT MIN(n.created_at) FROM soc_case_notes n WHERE n.case_id = c.id AND n.author NOT LIKE 'system:%'),
        CASE WHEN c.status <> 'open' OR c.assignee IS NOT NULL THEN c.updated_at END)
     WHERE c.first_response_at IS NULL
    """,
    # CERT-In reporting (utils/soc_certin.py): a case marked reportable carries
    # its Annexure I type (1-20) and when the incident was noticed, which starts
    # the 6-hour clock; then when, how and by whom it was reported. personal_data
    # flags a DPDP personal data breach (its timing is not tracked here).
    "ALTER TABLE soc_cases ADD COLUMN IF NOT EXISTS certin_type SMALLINT CHECK (certin_type BETWEEN 1 AND 20)",
    "ALTER TABLE soc_cases ADD COLUMN IF NOT EXISTS certin_noticed_at TIMESTAMP",
    "ALTER TABLE soc_cases ADD COLUMN IF NOT EXISTS certin_reported_at TIMESTAMP",
    "ALTER TABLE soc_cases ADD COLUMN IF NOT EXISTS certin_reported_by VARCHAR(60)",
    "ALTER TABLE soc_cases ADD COLUMN IF NOT EXISTS certin_channel VARCHAR(10)",
    "ALTER TABLE soc_cases ADD COLUMN IF NOT EXISTS certin_reference VARCHAR(120)",
    "ALTER TABLE soc_cases ADD COLUMN IF NOT EXISTS personal_data BOOLEAN NOT NULL DEFAULT FALSE",
    "CREATE INDEX IF NOT EXISTS idx_soc_cases_certin_owed ON soc_cases (certin_noticed_at) "
    "WHERE certin_type IS NOT NULL AND certin_reported_at IS NULL",
    # Passkeys (utils/soc_passkeys.py): WebAuthn credentials that sign a console
    # account in. The public key only (no secret is stored); sign_count catches a
    # cloned authenticator; a removed one is kept, marked, for the audit trail.
    # The table first came with the passkey step after the emailed code (ed3b625b),
    # which f1e4d600 replaced with a password and left the table behind, unused.
    # So: that first shape if the table is missing, then the columns added since,
    # which leaves an old table and a new one the same.
    """
    CREATE TABLE IF NOT EXISTS soc_passkeys (
        id             SERIAL PRIMARY KEY,
        user_id        INT          NOT NULL,
        credential_id  TEXT         NOT NULL UNIQUE,
        public_key     TEXT         NOT NULL,
        sign_count     BIGINT       NOT NULL DEFAULT 0,
        created_at     TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
        last_used_at   TIMESTAMP
    )
    """,
    "ALTER TABLE soc_passkeys ADD COLUMN IF NOT EXISTS user_handle VARCHAR(100)",
    "ALTER TABLE soc_passkeys ADD COLUMN IF NOT EXISTS name VARCHAR(60)",
    "ALTER TABLE soc_passkeys ADD COLUMN IF NOT EXISTS backed_up BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE soc_passkeys ADD COLUMN IF NOT EXISTS last_used_ip VARCHAR(64)",
    "ALTER TABLE soc_passkeys ADD COLUMN IF NOT EXISTS removed_at TIMESTAMP",
    "ALTER TABLE soc_passkeys ADD COLUMN IF NOT EXISTS removed_by VARCHAR(60)",
    # A passkey left from that old step has no name (every passkey added now has
    # one). It was enrolled as a second step, not as a whole sign-in: retire it,
    # so none signs anyone in until its owner adds a passkey again.
    "UPDATE soc_passkeys SET removed_at = NOW(), removed_by = 'system:old-passkey-step' "
    "WHERE name IS NULL AND removed_at IS NULL",
    "CREATE INDEX IF NOT EXISTS idx_soc_passkeys_live ON soc_passkeys (user_id) WHERE removed_at IS NULL",
    # The challenge for adding a passkey, one per account, bound to the session
    # id that asked and taken once. Not in the session cookie: each console
    # request rewrites that cookie as it finishes, so one in flight when the
    # challenge was issued would put the older cookie back. issued_at is epoch
    # seconds, the same clock as the check.
    """
    CREATE TABLE IF NOT EXISTS soc_passkey_challenges (
        user_id    INT              PRIMARY KEY,
        challenge  VARCHAR(100)     NOT NULL,
        sid        VARCHAR(64),
        issued_at  DOUBLE PRECISION NOT NULL
    )
    """,
]


def ensure_soc_tables(cursor):
    """Idempotent. `cursor` must be on the att_master search_path."""
    for stmt in STATEMENTS:
        cursor.execute(stmt)
