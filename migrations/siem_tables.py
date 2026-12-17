# -*- coding: utf-8 -*-
"""att_master tables behind SIEM ingest (utils/siem_ingest.py, docs/SIEM.md).

  siem_events      every log line a collector shipped, parsed and normalized
                   to one row shape. Unknown lines are kept as kind='raw',
                   never dropped, so a new source is searchable before a
                   parser exists.
  siem_collectors  one row per reporting collector: heartbeat and lifetime
                   total, so the console can tell "quiet" from "stopped".

They live beside the SOC tables in att_master (migrations/soc_tables.py):
platform operators' data, unreachable from a tenant schema.
"""
STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS siem_events (
        id          BIGSERIAL PRIMARY KEY,
        occurred_at TIMESTAMP    NOT NULL,
        kind        VARCHAR(20)  NOT NULL
                    CHECK (kind IN ('syslog','auth','ssh','windows','firewall','vpn','web','raw')),
        category    VARCHAR(20)  NOT NULL DEFAULT 'other'
                    CHECK (category IN ('auth_success','auth_failure','firewall','session','priv',
                                        'account','web','other')),
        severity    VARCHAR(10)  NOT NULL DEFAULT 'info'
                    CHECK (severity IN ('info','low','medium','high','critical')),
        src_ip      INET,
        account     VARCHAR(120),
        hostname    VARCHAR(253),
        process     VARCHAR(120),
        message     VARCHAR(1000) NOT NULL,
        rule        VARCHAR(120),
        meta        JSONB,
        collector   VARCHAR(64)  NOT NULL,
        hits        INT          NOT NULL DEFAULT 1,
        created_at  TIMESTAMP    DEFAULT CURRENT_TIMESTAMP
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_siem_events_time ON siem_events (occurred_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_siem_events_kind ON siem_events (kind, occurred_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_siem_events_sev ON siem_events (severity, occurred_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_siem_events_ip ON siem_events (src_ip, occurred_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_siem_events_rule ON siem_events (rule, occurred_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_siem_events_msg ON siem_events USING gin (to_tsvector('simple', message))",
    """
    CREATE TABLE IF NOT EXISTS siem_collectors (
        collector     VARCHAR(64) PRIMARY KEY,
        first_seen    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        last_seen     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        events_total  BIGINT NOT NULL DEFAULT 0
    )
    """,
]
