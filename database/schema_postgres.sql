-- ColdChain Intelligence – PostgreSQL / TimescaleDB schema
-- Do NOT use the SQLite schema.sql against Postgres.

CREATE EXTENSION IF NOT EXISTS timescaledb;

CREATE TABLE IF NOT EXISTS schema_version (
    version     TEXT PRIMARY KEY,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    description TEXT
);

INSERT INTO schema_version (version, description)
VALUES ('1.0.0', 'Initial ColdChain Postgres/Timescale schema')
ON CONFLICT (version) DO NOTHING;

CREATE TABLE IF NOT EXISTS zones (
    zone_id         TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    target_temp_c   DOUBLE PRECISION NOT NULL,
    upper_limit_c   DOUBLE PRECISION NOT NULL,
    lower_limit_c   DOUBLE PRECISION NOT NULL,
    humidity_target DOUBLE PRECISION DEFAULT 50.0,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS devices (
    device_id       TEXT PRIMARY KEY,
    zone_id         TEXT NOT NULL REFERENCES zones(zone_id),
    ieee_address    TEXT,
    model           TEXT,
    manufacturer    TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS device_status (
    device_id       TEXT PRIMARY KEY REFERENCES devices(device_id),
    available       BOOLEAN NOT NULL DEFAULT TRUE,
    last_seen       TIMESTAMPTZ,
    battery_level   DOUBLE PRECISION,
    lqi             INTEGER,
    boot_epoch      BIGINT,
    last_sequence   INTEGER,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Strong dedup key independent of hypertable partitioning
CREATE TABLE IF NOT EXISTS message_identity (
    logical_identity TEXT PRIMARY KEY,
    device_id        TEXT NOT NULL,
    boot_epoch       BIGINT NOT NULL,
    sequence_number  INTEGER NOT NULL,
    first_seen_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    msg_id           TEXT,
    payload_json     JSONB
);
-- Raw readings (hypertable on event_timestamp)

CREATE TABLE IF NOT EXISTS sensor_readings_raw (
    logical_identity    TEXT NOT NULL,
    msg_id              TEXT NOT NULL,
    device_id           TEXT NOT NULL,
    zone_id             TEXT NOT NULL,
    boot_epoch          BIGINT NOT NULL,
    sequence_number     INTEGER NOT NULL,
    event_timestamp     TIMESTAMPTZ NOT NULL,
    gateway_timestamp   TIMESTAMPTZ,
    ingestion_timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    temperature         DOUBLE PRECISION,
    humidity            DOUBLE PRECISION,
    battery_level       DOUBLE PRECISION,
    quality_status      TEXT,
    source_type         TEXT,
    payload_json        JSONB NOT NULL,
    PRIMARY KEY (logical_identity, event_timestamp)
);

SELECT create_hypertable(
    'sensor_readings_raw',
    'event_timestamp',
    if_not_exists => TRUE,
    migrate_data => TRUE
);

-- Add/backfill the durable identity fingerprint only after the raw hypertable exists.
ALTER TABLE message_identity ADD COLUMN IF NOT EXISTS payload_json JSONB;
UPDATE message_identity i
SET payload_json = r.payload_json
FROM sensor_readings_raw r
WHERE i.logical_identity = r.logical_identity
  AND i.payload_json IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_raw_identity
    ON sensor_readings_raw (device_id, boot_epoch, sequence_number, event_timestamp);
CREATE INDEX IF NOT EXISTS idx_raw_device_time
    ON sensor_readings_raw (device_id, event_timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_raw_zone_time
    ON sensor_readings_raw (zone_id, event_timestamp DESC);

-- Validated readings (hypertable)
CREATE TABLE IF NOT EXISTS sensor_readings_validated (
    logical_identity    TEXT NOT NULL,
    device_id           TEXT NOT NULL,
    zone_id             TEXT NOT NULL,
    event_timestamp     TIMESTAMPTZ NOT NULL,
    ingestion_timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    temperature         DOUBLE PRECISION,
    humidity            DOUBLE PRECISION,
    battery_level       DOUBLE PRECISION,
    quality_status      TEXT,
    PRIMARY KEY (logical_identity, event_timestamp)
);

SELECT create_hypertable(
    'sensor_readings_validated',
    'event_timestamp',
    if_not_exists => TRUE,
    migrate_data => TRUE
);

CREATE INDEX IF NOT EXISTS idx_val_device_time
    ON sensor_readings_validated (device_id, event_timestamp DESC);

CREATE TABLE IF NOT EXISTS message_quarantine (
    id                  BIGSERIAL PRIMARY KEY,
    msg_id              TEXT,
    logical_identity    TEXT,
    received_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    rejection_reason    TEXT NOT NULL,
    payload_json        TEXT,
    rule_id             TEXT,
    record_id           TEXT
);
ALTER TABLE message_quarantine ADD COLUMN IF NOT EXISTS record_id TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS uq_message_quarantine_record_id ON message_quarantine(record_id);

CREATE TABLE IF NOT EXISTS data_quality_events (
    id                  BIGSERIAL PRIMARY KEY,
    device_id           TEXT NOT NULL,
    zone_id             TEXT NOT NULL,
    event_timestamp     TIMESTAMPTZ NOT NULL,
    detection_timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    rule_id             TEXT NOT NULL,
    severity            TEXT NOT NULL,
    observed_value      DOUBLE PRECISION,
    expected_condition  TEXT,
    reason_code         TEXT NOT NULL,
    logical_identity    TEXT
);

CREATE INDEX IF NOT EXISTS idx_dq_device_time
    ON data_quality_events (device_id, event_timestamp DESC);

CREATE TABLE IF NOT EXISTS alarm_threshold_versions (
    version_id      BIGSERIAL PRIMARY KEY,
    zone_id         TEXT NOT NULL,
    high_temp_c     DOUBLE PRECISION NOT NULL,
    low_temp_c      DOUBLE PRECISION NOT NULL,
    hysteresis_c    DOUBLE PRECISION NOT NULL DEFAULT 0.5,
    delay_on_s      INTEGER NOT NULL DEFAULT 60,
    stale_s         INTEGER NOT NULL DEFAULT 300,
    active_from     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    active_to       TIMESTAMPTZ,
    notes           TEXT
);

CREATE TABLE IF NOT EXISTS alarm_state (
    alarm_key           TEXT PRIMARY KEY,
    device_id           TEXT NOT NULL,
    zone_id             TEXT NOT NULL,
    condition           TEXT NOT NULL,
    state               TEXT NOT NULL,
    threshold_version   BIGINT,
    activated_at        TIMESTAMPTZ,
    cleared_at          TIMESTAMPTZ,
    acknowledged_at     TIMESTAMPTZ,
    pending_since TEXT,
    last_event_ts       TIMESTAMPTZ,
    last_value          DOUBLE PRECISION,
    severity            TEXT,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS alarm_events (
    id                  BIGSERIAL PRIMARY KEY,
    alarm_key           TEXT NOT NULL,
    device_id           TEXT NOT NULL,
    zone_id             TEXT NOT NULL,
    condition           TEXT NOT NULL,
    event_type          TEXT NOT NULL,
    event_timestamp     TIMESTAMPTZ NOT NULL,
    value               DOUBLE PRECISION,
    threshold_version   BIGINT,
    severity            TEXT,
    details             TEXT
);

CREATE INDEX IF NOT EXISTS idx_alarm_events_time
    ON alarm_events (event_timestamp DESC);

CREATE TABLE IF NOT EXISTS notification_outbox (
    id                  BIGSERIAL PRIMARY KEY,
    notification_id     TEXT NOT NULL UNIQUE,
    alarm_key           TEXT,
    channel             TEXT NOT NULL DEFAULT 'email',
    payload_json        JSONB NOT NULL,
    status              TEXT NOT NULL DEFAULT 'pending',
    retry_count         INTEGER DEFAULT 0,
    max_retries         INTEGER DEFAULT 5,
    claimed_by          TEXT,
    claimed_at          TIMESTAMPTZ,
    processed_at        TIMESTAMPTZ,
    failure_reason      TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    next_attempt_at     TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_outbox_status
    ON notification_outbox (status, next_attempt_at);

CREATE TABLE IF NOT EXISTS notification_escalations (
    id              BIGSERIAL PRIMARY KEY,
    notification_id TEXT NOT NULL UNIQUE,
    outbox_id       BIGINT NOT NULL,
    payload_json    JSONB NOT NULL,
    failure_reason  TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending',
    attempt_count   INTEGER NOT NULL DEFAULT 0,
    max_attempts    INTEGER NOT NULL DEFAULT 5,
    next_attempt_at TIMESTAMPTZ,
    claimed_at      TIMESTAMPTZ,
    sent_at         TIMESTAMPTZ,
    last_error      TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_notification_escalations_due
    ON notification_escalations(status, next_attempt_at, id);

CREATE TABLE IF NOT EXISTS ingestion_metrics (
    bucket_start        TIMESTAMPTZ PRIMARY KEY,
    messages_received   INTEGER DEFAULT 0,
    messages_accepted   INTEGER DEFAULT 0,
    messages_rejected   INTEGER DEFAULT 0,
    duplicates          INTEGER DEFAULT 0,
    processing_failures INTEGER DEFAULT 0,
    avg_lag_s           DOUBLE PRECISION,
    max_lag_s           DOUBLE PRECISION
);
ALTER TABLE ingestion_metrics
    ADD COLUMN IF NOT EXISTS identity_collisions INTEGER NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS ground_truth_events (
    id                          BIGSERIAL PRIMARY KEY,
    scenario_id                 TEXT NOT NULL,
    device_id                   TEXT NOT NULL,
    zone_id                     TEXT NOT NULL,
    fault_type                  TEXT NOT NULL,
    start_time                  TIMESTAMPTZ NOT NULL,
    end_time                    TIMESTAMPTZ,
    expected_abnormal_interval_s DOUBLE PRECISION,
    expected_alarm_condition    TEXT,
    severity                    TEXT,
    notes                       TEXT
);

-- Continuous aggregate: hourly zone temperature stats
CREATE MATERIALIZED VIEW IF NOT EXISTS kpi_temp_hourly
WITH (timescaledb.continuous) AS
SELECT
    zone_id,
    time_bucket('1 hour', event_timestamp) AS hour_bucket,
    COUNT(*)::INTEGER AS sample_count,
    AVG(temperature) AS avg_temp,
    MIN(temperature) AS min_temp,
    MAX(temperature) AS max_temp
FROM sensor_readings_validated
GROUP BY zone_id, hour_bucket
WITH NO DATA;

SELECT add_continuous_aggregate_policy(
    'kpi_temp_hourly',
    start_offset => INTERVAL '7 days',
    end_offset   => INTERVAL '1 hour',
    schedule_interval => INTERVAL '1 hour',
    if_not_exists => TRUE
);

CREATE TABLE IF NOT EXISTS ingestion_retry_queue (
    id               BIGSERIAL PRIMARY KEY,
    logical_identity TEXT,
    msg_id           TEXT,
    payload_json     TEXT NOT NULL,
    topic            TEXT,
    attempts         INTEGER NOT NULL DEFAULT 0,
    max_attempts     INTEGER NOT NULL DEFAULT 5,
    last_error       TEXT,
    status           TEXT NOT NULL DEFAULT 'pending',
    next_attempt_at  TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_retry_status_next
    ON ingestion_retry_queue(status, next_attempt_at);
CREATE UNIQUE INDEX IF NOT EXISTS uq_retry_pending_identity
    ON ingestion_retry_queue(logical_identity) WHERE status='pending' AND logical_identity IS NOT NULL;


CREATE TABLE IF NOT EXISTS alarm_eval_outbox (
    id                BIGSERIAL PRIMARY KEY,
    logical_identity  TEXT NOT NULL UNIQUE,
    device_id         TEXT NOT NULL,
    zone_id           TEXT NOT NULL,
    event_timestamp   TIMESTAMPTZ NOT NULL,
    temperature       DOUBLE PRECISION,
    quality_status    TEXT,
    boot_epoch        BIGINT,
    status            TEXT NOT NULL DEFAULT 'pending',
    attempts          INTEGER NOT NULL DEFAULT 0,
    last_error        TEXT,
    claimed_at        TIMESTAMPTZ,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_alarm_eval_pending
    ON alarm_eval_outbox(status, id);

CREATE TABLE IF NOT EXISTS alarm_lifecycle_outbox (
    event_id          TEXT PRIMARY KEY,
    idempotency_key   TEXT NOT NULL UNIQUE,
    alarm_key         TEXT NOT NULL,
    device_id         TEXT NOT NULL,
    zone_id           TEXT NOT NULL,
    condition         TEXT NOT NULL,
    event_type        TEXT NOT NULL,
    occurred_at       TIMESTAMPTZ NOT NULL,
    recorded_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    status            TEXT NOT NULL DEFAULT 'PENDING',
    attempt_count     INTEGER NOT NULL DEFAULT 0,
    last_error        TEXT,
    processed_at      TIMESTAMPTZ,
    claimed_at        TIMESTAMPTZ,
    claim_token       TEXT,
    next_retry_at     TIMESTAMPTZ,
    severity          TEXT
);
CREATE INDEX IF NOT EXISTS idx_lifecycle_outbox_pending
    ON alarm_lifecycle_outbox(status, next_retry_at);

CREATE UNIQUE INDEX IF NOT EXISTS uq_alarm_events_idempotent
    ON alarm_events(alarm_key, event_type, event_timestamp);

-- Apply database/schema_business.sql for BI tables (SQLite dialect needs porting for production PG).
