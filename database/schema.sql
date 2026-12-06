-- ColdChain Intelligence – SQLite schema
-- Designed to map cleanly onto PostgreSQL + TimescaleDB.
-- Hypertables would be created on sensor_readings_* in a real Timescale deployment.

PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

-- Schema version tracking
CREATE TABLE IF NOT EXISTS schema_version (
    version     TEXT PRIMARY KEY,
    applied_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    description TEXT
);

INSERT OR IGNORE INTO schema_version (version, description)
VALUES ('1.0.0', 'Initial ColdChain schema');

-- Zones
CREATE TABLE IF NOT EXISTS zones (
    zone_id         TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    target_temp_c   REAL NOT NULL,
    upper_limit_c   REAL NOT NULL,
    lower_limit_c   REAL NOT NULL,
    humidity_target REAL DEFAULT 50.0,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- Devices
CREATE TABLE IF NOT EXISTS devices (
    device_id       TEXT PRIMARY KEY,
    zone_id         TEXT NOT NULL REFERENCES zones(zone_id),
    ieee_address    TEXT,
    model           TEXT,
    manufacturer    TEXT,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- Device status (latest)
CREATE TABLE IF NOT EXISTS device_status (
    device_id       TEXT PRIMARY KEY REFERENCES devices(device_id),
    available       INTEGER NOT NULL DEFAULT 1,
    last_seen       TEXT,
    battery_level   REAL,
    lqi             INTEGER,
    boot_epoch      INTEGER,
    last_sequence   INTEGER,
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- Raw sensor readings (immutable ingestion record)
CREATE TABLE IF NOT EXISTS sensor_readings_raw (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    logical_identity    TEXT NOT NULL UNIQUE,  -- device_id:boot_epoch:sequence
    msg_id              TEXT NOT NULL,
    device_id           TEXT NOT NULL,
    zone_id             TEXT NOT NULL,
    boot_epoch          INTEGER NOT NULL,
    sequence_number     INTEGER NOT NULL,
    event_timestamp     TEXT NOT NULL,
    gateway_timestamp   TEXT,
    ingestion_timestamp TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    temperature         REAL,
    humidity            REAL,
    battery_level       REAL,
    quality_status      TEXT,
    source_type         TEXT,
    payload_json        TEXT NOT NULL,
    UNIQUE(device_id, boot_epoch, sequence_number)
);

CREATE INDEX IF NOT EXISTS idx_raw_device_time
    ON sensor_readings_raw(device_id, event_timestamp);
CREATE INDEX IF NOT EXISTS idx_raw_zone_time
    ON sensor_readings_raw(zone_id, event_timestamp);

-- Validated readings (passed business rules)
CREATE TABLE IF NOT EXISTS sensor_readings_validated (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    logical_identity    TEXT NOT NULL UNIQUE,
    device_id           TEXT NOT NULL,
    zone_id             TEXT NOT NULL,
    event_timestamp     TEXT NOT NULL,
    ingestion_timestamp TEXT NOT NULL,
    temperature         REAL,
    humidity            REAL,
    battery_level       REAL,
    quality_status      TEXT,
    FOREIGN KEY (logical_identity) REFERENCES sensor_readings_raw(logical_identity)
);

CREATE INDEX IF NOT EXISTS idx_val_device_time
    ON sensor_readings_validated(device_id, event_timestamp);
CREATE INDEX IF NOT EXISTS idx_val_zone_time
    ON sensor_readings_validated(zone_id, event_timestamp);

-- Quarantine for invalid / rejected messages
CREATE TABLE IF NOT EXISTS message_quarantine (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    msg_id              TEXT,
    logical_identity    TEXT,
    received_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    rejection_reason    TEXT NOT NULL,
    payload_json        TEXT,
    rule_id             TEXT,
    record_id           TEXT UNIQUE
);

-- Data quality events
CREATE TABLE IF NOT EXISTS data_quality_events (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id           TEXT NOT NULL,
    zone_id             TEXT NOT NULL,
    event_timestamp     TEXT NOT NULL,
    detection_timestamp TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    rule_id             TEXT NOT NULL,
    severity            TEXT NOT NULL,
    observed_value      REAL,
    expected_condition  TEXT,
    reason_code         TEXT NOT NULL,
    logical_identity    TEXT
);

CREATE INDEX IF NOT EXISTS idx_dq_device_time
    ON data_quality_events(device_id, event_timestamp);

-- Alarm threshold versions (for reproducibility)
CREATE TABLE IF NOT EXISTS alarm_threshold_versions (
    version_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    zone_id         TEXT NOT NULL,
    high_temp_c     REAL NOT NULL,
    low_temp_c      REAL NOT NULL,
    hysteresis_c    REAL NOT NULL DEFAULT 0.5,
    delay_on_s      INTEGER NOT NULL DEFAULT 60,
    stale_s         INTEGER NOT NULL DEFAULT 300,
    active_from     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    active_to       TEXT,
    notes           TEXT
);

-- Persistent alarm state machine
CREATE TABLE IF NOT EXISTS alarm_state (
    alarm_key           TEXT PRIMARY KEY,  -- device_id:condition
    device_id           TEXT NOT NULL,
    zone_id             TEXT NOT NULL,
    condition           TEXT NOT NULL,     -- high_temperature, low_temperature, ...
    state               TEXT NOT NULL,     -- inactive, pending, active, acknowledged, cleared
    threshold_version   INTEGER,
    activated_at        TEXT,
    cleared_at          TEXT,
    acknowledged_at     TEXT,
    pending_since       TEXT,              -- event-time when pending started (for delay-on)
    last_event_ts       TEXT,              -- last processed event time (ordering guard)
    last_value          REAL,
    severity            TEXT,
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- Alarm event history
CREATE TABLE IF NOT EXISTS alarm_events (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    alarm_key           TEXT NOT NULL,
    device_id           TEXT NOT NULL,
    zone_id             TEXT NOT NULL,
    condition           TEXT NOT NULL,
    event_type          TEXT NOT NULL,  -- activated, cleared, acknowledged, escalated
    event_timestamp     TEXT NOT NULL,
    value               REAL,
    threshold_version   INTEGER,
    severity            TEXT,
    details             TEXT
);

CREATE INDEX IF NOT EXISTS idx_alarm_events_time
    ON alarm_events(event_timestamp);
CREATE UNIQUE INDEX IF NOT EXISTS uq_alarm_events_idempotent
    ON alarm_events(alarm_key, event_type, event_timestamp);

-- Notification outbox (for n8n)
CREATE TABLE IF NOT EXISTS notification_outbox (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    notification_id     TEXT NOT NULL UNIQUE,
    alarm_key           TEXT,
    channel             TEXT NOT NULL DEFAULT 'email',
    payload_json        TEXT NOT NULL,
    status              TEXT NOT NULL DEFAULT 'pending',  -- pending, claimed, sent, failed
    retry_count         INTEGER DEFAULT 0,
    max_retries         INTEGER DEFAULT 5,
    claimed_by          TEXT,
    claimed_at          TEXT,
    processed_at        TEXT,
    failure_reason      TEXT,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    next_attempt_at     TEXT
);

CREATE INDEX IF NOT EXISTS idx_outbox_status
    ON notification_outbox(status, next_attempt_at);

-- Ingestion metrics (time-bucketed)
CREATE TABLE IF NOT EXISTS ingestion_metrics (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    bucket_start        TEXT NOT NULL,
    messages_received   INTEGER DEFAULT 0,
    messages_accepted   INTEGER DEFAULT 0,
    messages_rejected   INTEGER DEFAULT 0,
    duplicates          INTEGER DEFAULT 0,
    processing_failures INTEGER DEFAULT 0,
    avg_lag_s           REAL,
    max_lag_s           REAL,
    UNIQUE(bucket_start)
);

-- Ground truth events from simulator
CREATE TABLE IF NOT EXISTS ground_truth_events (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    scenario_id                 TEXT NOT NULL,
    device_id                   TEXT NOT NULL,
    zone_id                     TEXT NOT NULL,
    fault_type                  TEXT NOT NULL,
    start_time                  TEXT NOT NULL,
    end_time                    TEXT,
    expected_abnormal_interval_s REAL,
    expected_alarm_condition    TEXT,
    severity                    TEXT,
    notes                       TEXT
);

-- Continuous-aggregate style view (manual refresh for SQLite)
CREATE VIEW IF NOT EXISTS kpi_temp_hourly AS
SELECT
    zone_id,
    strftime('%Y-%m-%dT%H:00:00Z', event_timestamp) AS hour_bucket,
    COUNT(*) AS sample_count,
    AVG(temperature) AS avg_temp,
    MIN(temperature) AS min_temp,
    MAX(temperature) AS max_temp,
    SUM(CASE WHEN temperature > (SELECT upper_limit_c FROM zones z WHERE z.zone_id = v.zone_id) THEN 1 ELSE 0 END) AS over_limit_count
FROM sensor_readings_validated v
GROUP BY zone_id, hour_bucket;

-- Consumer-side retry for post-broker / transient processing failures
CREATE TABLE IF NOT EXISTS ingestion_retry_queue (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    logical_identity TEXT,
    msg_id          TEXT,
    payload_json    TEXT NOT NULL,
    topic           TEXT,
    attempts        INTEGER NOT NULL DEFAULT 0,
    max_attempts    INTEGER NOT NULL DEFAULT 5,
    last_error      TEXT,
    status          TEXT NOT NULL DEFAULT 'pending',
    next_attempt_at TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_retry_status_next
    ON ingestion_retry_queue(status, next_attempt_at);
CREATE UNIQUE INDEX IF NOT EXISTS uq_retry_pending_identity
    ON ingestion_retry_queue(logical_identity) WHERE status='pending' AND logical_identity IS NOT NULL;


-- Alarm evaluation outbox: durable work after reading persist (crash-safe)
CREATE TABLE IF NOT EXISTS alarm_eval_outbox (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    logical_identity  TEXT NOT NULL UNIQUE,
    device_id         TEXT NOT NULL,
    zone_id           TEXT NOT NULL,
    event_timestamp   TEXT NOT NULL,
    temperature       REAL,
    quality_status    TEXT,
    boot_epoch        INTEGER,
    status            TEXT NOT NULL DEFAULT 'pending',
    attempts          INTEGER NOT NULL DEFAULT 0,
    last_error        TEXT,
    claimed_at        TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alarm_eval_pending
    ON alarm_eval_outbox(status, id);
