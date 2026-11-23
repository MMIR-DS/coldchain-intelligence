CREATE TABLE IF NOT EXISTS alarm_lifecycle_outbox (
    event_id          TEXT PRIMARY KEY,
    idempotency_key   TEXT NOT NULL UNIQUE,
    alarm_key         TEXT NOT NULL,
    device_id         TEXT NOT NULL,
    zone_id           TEXT NOT NULL,
    condition         TEXT NOT NULL,
    event_type        TEXT NOT NULL, -- activated | cleared
    occurred_at       TEXT NOT NULL,
    recorded_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    status            TEXT NOT NULL DEFAULT 'PENDING',
    attempt_count     INTEGER NOT NULL DEFAULT 0,
    last_error        TEXT,
    processed_at      TEXT,
    claimed_at        TEXT,
    next_retry_at     TEXT,
    severity          TEXT
);

CREATE INDEX IF NOT EXISTS idx_lifecycle_outbox_pending
    ON alarm_lifecycle_outbox(status, next_retry_at);

INSERT OR IGNORE INTO schema_migrations (version, description)
VALUES ('008_alarm_lifecycle_outbox', 'Transactional outbox for alarm-excursion lifecycle');
