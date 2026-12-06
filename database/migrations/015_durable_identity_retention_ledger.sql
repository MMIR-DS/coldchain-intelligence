-- Durable identity ledger retained independently from raw telemetry.
-- Backfill existing identities from raw rows before future retention runs.
CREATE TABLE IF NOT EXISTS message_identity (
    logical_identity TEXT PRIMARY KEY,
    device_id        TEXT NOT NULL,
    boot_epoch       INTEGER NOT NULL,
    sequence_number  INTEGER NOT NULL,
    first_seen_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    msg_id           TEXT,
    payload_json     TEXT
);

INSERT OR IGNORE INTO message_identity
(logical_identity, device_id, boot_epoch, sequence_number, msg_id, payload_json)
SELECT logical_identity, device_id, boot_epoch, sequence_number, msg_id, payload_json
FROM sensor_readings_raw;

INSERT OR IGNORE INTO schema_migrations (version, description)
VALUES ('015_durable_identity_retention_ledger',
        'Durable identity and payload fingerprint retained independently from raw telemetry');
