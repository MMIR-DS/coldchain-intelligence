-- Stage 3: durable notification escalation queue.
CREATE TABLE IF NOT EXISTS notification_escalations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    notification_id TEXT NOT NULL UNIQUE,
    outbox_id       INTEGER NOT NULL,
    payload_json    TEXT NOT NULL,
    failure_reason  TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending',
    attempt_count   INTEGER NOT NULL DEFAULT 0,
    max_attempts    INTEGER NOT NULL DEFAULT 5,
    next_attempt_at TEXT,
    claimed_at      TEXT,
    sent_at         TEXT,
    last_error      TEXT,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_notification_escalations_due
    ON notification_escalations(status, next_attempt_at, id);

INSERT OR IGNORE INTO schema_migrations (version, description)
VALUES ('014_stage_3_notification_escalation',
        'Stage 3: durable notification failure escalation queue');
