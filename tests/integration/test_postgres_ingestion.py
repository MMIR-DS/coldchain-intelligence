"""Live PostgreSQL/TimescaleDB integration checks.

CI sets COLDCHAIN_REQUIRE_INTEGRATION=1; local runs may omit the service and skip.
"""
from __future__ import annotations

import os
import uuid

import pytest

from business import AlarmExcursionBridge
from database.postgres_db import PostgresDatabase
from shared.config import AppConfig
from shared.message_envelope import EXAMPLE_VALID, SensorReadingEnvelope

DSN = os.getenv("COLDCHAIN_DB_URL")
REQUIRED = os.getenv("COLDCHAIN_REQUIRE_INTEGRATION") == "1"
if not DSN:
    if REQUIRED:
        raise RuntimeError("COLDCHAIN_DB_URL is required for mandatory integration tests")
    pytest.skip("COLDCHAIN_DB_URL not configured", allow_module_level=True)


@pytest.fixture(scope="module")
def db():
    return PostgresDatabase(DSN, AppConfig())


def make_env(sequence: int | None = None, quality: str = "OK"):
    data = dict(EXAMPLE_VALID)
    data["msg_id"] = f"pg-it-{uuid.uuid4()}"
    data["sequence_number"] = sequence or (uuid.uuid4().int % 2_000_000_000)
    data["quality_status"] = quality
    return SensorReadingEnvelope.from_dict(data)


def test_postgres_persists_valid_reading_and_deduplicates(db):
    env = make_env(880001)
    assert db.persist_accepted_reading(env) is True
    assert db.persist_accepted_reading(env) is False


def test_postgres_identity_dedup_survives_raw_retention_and_detects_collision(db):
    env = make_env()
    assert db.persist_accepted_reading(env) is True
    db.execute("DELETE FROM sensor_readings_raw WHERE logical_identity=?", (env.logical_identity,))
    db.execute("DELETE FROM sensor_readings_validated WHERE logical_identity=?", (env.logical_identity,))

    # A replay after raw-data retention remains a duplicate due to message_identity.
    assert db.persist_accepted_reading(env) is False
    identity = db.query(
        "SELECT payload_json FROM message_identity WHERE logical_identity=?",
        (env.logical_identity,),
    )[0]
    assert identity["payload_json"] is not None

    changed = env.to_dict()
    changed["temperature"] = float(env.temperature) + 1.0
    collision = SensorReadingEnvelope.from_dict(changed)
    assert collision.logical_identity == env.logical_identity
    assert db.persist_accepted_reading(collision) is False
    assert db.query(
        "SELECT COUNT(*) AS n FROM message_quarantine WHERE logical_identity=? AND rejection_reason='identity_collision'",
        (env.logical_identity,),
    )[0]["n"] == 1


def test_postgres_invalid_reading_and_quarantine_commit_together(db):
    env = make_env(880002, "INVALID")
    assert db.persist_accepted_reading(env) is True
    assert db.count_raw() >= 1
    assert db.count_quarantine() >= 1
    assert db.query(
        "SELECT COUNT(*) AS n FROM sensor_readings_validated WHERE logical_identity=?",
        (env.logical_identity,),
    )[0]["n"] == 0
    outbox = db.query(
        "SELECT quality_status FROM alarm_eval_outbox WHERE logical_identity=?",
        (env.logical_identity,),
    )
    assert len(outbox) == 1
    assert outbox[0]["quality_status"] == "INVALID"


def test_postgres_invalid_quarantine_failure_rolls_back_raw_and_identity(db):
    env = make_env(880003, "INVALID")
    with db.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE OR REPLACE FUNCTION ci_fail_invalid_quarantine()
                RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    RAISE EXCEPTION 'injected quarantine failure';
                END;
                $$;
            """)
            cur.execute("""
                CREATE TRIGGER ci_fail_invalid_quarantine
                BEFORE INSERT ON message_quarantine
                FOR EACH ROW EXECUTE FUNCTION ci_fail_invalid_quarantine()
            """)
    try:
        with pytest.raises(Exception, match="injected quarantine failure"):
            db.persist_accepted_reading(env)
    finally:
        with db.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DROP TRIGGER IF EXISTS ci_fail_invalid_quarantine ON message_quarantine")
                cur.execute("DROP FUNCTION IF EXISTS ci_fail_invalid_quarantine()")
    assert db.query(
        "SELECT COUNT(*) AS n FROM sensor_readings_raw WHERE logical_identity=?",
        (env.logical_identity,),
    )[0]["n"] == 0
    assert db.query(
        "SELECT COUNT(*) AS n FROM message_identity WHERE logical_identity=?",
        (env.logical_identity,),
    )[0]["n"] == 0


def test_postgres_timescale_extension_and_raw_hypertable(db):
    assert db.query(
        "SELECT COUNT(*) AS n FROM pg_extension WHERE extname='timescaledb'"
    )[0]["n"] == 1
    assert db.query(
        """SELECT COUNT(*) AS n FROM timescaledb_information.hypertables
           WHERE hypertable_schema='public' AND hypertable_name='sensor_readings_raw'"""
    )[0]["n"] == 1
    assert db.query("SELECT time_bucket('1 minute', NOW()) AS bucket")[0]["bucket"] is not None


def test_postgres_concurrent_duplicate_delivery_is_single_insert(db):
    from concurrent.futures import ThreadPoolExecutor

    env = make_env()
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda _worker: db.persist_accepted_reading(env), range(3)))
    assert results.count(True) == 1
    assert results.count(False) == 2
    assert db.query(
        "SELECT COUNT(*) AS n FROM sensor_readings_raw WHERE logical_identity=?",
        (env.logical_identity,),
    )[0]["n"] == 1


def test_postgres_last_seen_advances_without_boot_sequence_regression(db):
    from datetime import datetime, timezone

    device = "zone1-sensor-a"
    with db.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """UPDATE device_status SET boot_epoch=9, last_sequence=500,
                   last_seen=%s WHERE device_id=%s""",
                (datetime(2026, 11, 5, 10, 0, tzinfo=timezone.utc), device),
            )
    payload = dict(EXAMPLE_VALID)
    payload["msg_id"] = f"pg-stage2-{uuid.uuid4()}"
    payload["device_id"] = device
    payload["zone_id"] = "zone-1"
    payload["boot_epoch"] = 8
    payload["sequence_number"] = 100
    payload["event_timestamp"] = "2026-11-05T10:30:00Z"
    env = SensorReadingEnvelope.from_dict(payload)
    assert db.persist_accepted_reading(env) is True
    row = db.query(
        """SELECT last_seen::text AS last_seen, boot_epoch, last_sequence
           FROM device_status WHERE device_id=?""",
        (device,),
    )[0]
    assert "10:30:00" in row["last_seen"]
    assert row["boot_epoch"] == 9
    assert row["last_sequence"] == 500


def test_postgres_identity_collision_metric_is_persisted(db):
    payload = dict(EXAMPLE_VALID)
    payload["msg_id"] = f"pg-collision-{uuid.uuid4()}"
    payload["sequence_number"] = uuid.uuid4().int % 2_000_000_000
    first = SensorReadingEnvelope.from_dict(payload)
    collision_payload = dict(payload)
    collision_payload["msg_id"] = f"pg-collision-replay-{uuid.uuid4()}"
    collision_payload["humidity"] = float(collision_payload.get("humidity") or 40.0) + 1.0
    collision = SensorReadingEnvelope.from_dict(collision_payload)
    assert db.persist_accepted_reading(first) is True
    assert db.persist_accepted_reading(collision) is False
    rows = db.query("SELECT SUM(identity_collisions) AS total FROM ingestion_metrics")
    assert int(rows[0]["total"] or 0) >= 1


def test_postgres_stage2_correction_ledgers_are_installed(db):
    rows = db.query(
        """SELECT to_regclass('public.excursion_lot_exposure_revisions') AS exposure_revisions,
                  to_regclass('public.business_impact_revisions') AS impact_revisions"""
    )
    assert rows[0]["exposure_revisions"] is not None
    assert rows[0]["impact_revisions"] is not None


def test_postgres_overlapping_zone_excursions_merge_and_backdate(db):
    bridge = AlarmExcursionBridge(db)
    zone = f"pg-stage2-zone-{uuid.uuid4().hex[:8]}"
    first = f"pg-stage2-exc-a-{uuid.uuid4().hex}"
    second = f"pg-stage2-exc-b-{uuid.uuid4().hex}"
    db.execute(
        """INSERT INTO excursion_events
           (excursion_id, zone_id, started_at, severity, source_alarm_key, status)
           VALUES (?, ?, ?, 'high', ?, 'open')""",
        (first, zone, "2026-11-05T10:00:05Z", "sensor-a:high_temperature"),
    )
    db.execute(
        """INSERT INTO excursion_events
           (excursion_id, zone_id, started_at, severity, source_alarm_key, status)
           VALUES (?, ?, ?, 'high', ?, 'open')""",
        (second, zone, "2026-11-05T10:00:10Z", "sensor-b:high_temperature"),
    )
    db.execute(
        """INSERT INTO excursion_alarm_links
           (excursion_id, alarm_key, active, linked_at)
           VALUES (?, ?, 1, ?)""",
        (second, "sensor-b:high_temperature", "2026-11-05T10:00:10Z"),
    )
    result = bridge.on_alarm_activated(
        alarm_key="sensor-c:high_temperature",
        zone_id=zone,
        event_ts="2026-11-05T10:00:20Z",
        pending_since="2026-11-05T10:00:00Z",
    )
    assert result == first
    open_rows = db.query(
        "SELECT excursion_id, started_at FROM excursion_events WHERE zone_id=? AND status='open'",
        (zone,),
    )
    assert len(open_rows) == 1
    assert open_rows[0]["excursion_id"] == first
    assert "10:00:00" in str(open_rows[0]["started_at"])
    merged = db.query(
        "SELECT status, merged_into FROM excursion_events WHERE excursion_id=?",
        (second,),
    )[0]
    assert merged["status"] == "merged"
    assert merged["merged_into"] == first
    moved = db.query(
        "SELECT active FROM excursion_alarm_links WHERE excursion_id=? AND alarm_key=?",
        (first, "sensor-b:high_temperature"),
    )
    assert moved and moved[0]["active"] == 1


def test_postgres_orphan_excursion_closes_at_last_clear_event_time(db):
    bridge = AlarmExcursionBridge(db)
    zone = f"pg-stage2-recovery-{uuid.uuid4().hex[:8]}"
    alarm = f"sensor-{uuid.uuid4().hex[:6]}:high_temperature"
    eid = bridge.on_alarm_activated(
        alarm_key=alarm,
        zone_id=zone,
        event_ts="2026-11-05T09:00:00Z",
    )
    db.execute(
        """UPDATE excursion_alarm_links SET active=0, cleared_at=?
           WHERE excursion_id=? AND alarm_key=?""",
        ("2026-11-05T09:45:00Z", eid, alarm),
    )
    assert bridge.reconcile_orphan_excursions() >= 1
    row = db.query(
        "SELECT status, ended_at::text AS ended_at FROM excursion_events WHERE excursion_id=?",
        (eid,),
    )[0]
    assert row["status"] == "closed"
    assert "09:45:00" in row["ended_at"]


def test_postgres_retention_drops_only_expired_hypertable_chunks(db):
    from datetime import datetime, timezone
    from scripts.retention_maintenance import run_retention

    identity = f"retention-expired-{uuid.uuid4()}"
    old_ts = "2020-01-01T00:00:00Z"
    sequence = uuid.uuid4().int % 2_000_000_000
    db.execute(
        """INSERT INTO message_identity
           (logical_identity,device_id,boot_epoch,sequence_number,msg_id)
           VALUES (?,?,?,?,?)""",
        (identity, "zone1-sensor-a", 1, sequence, f"msg-{identity}"),
    )
    db.execute(
        """INSERT INTO sensor_readings_raw
           (logical_identity,msg_id,device_id,zone_id,boot_epoch,sequence_number,
            event_timestamp,payload_json)
           VALUES (?,?,?,?,?,?,?,?)""",
        (identity, f"msg-{identity}", "zone1-sensor-a", "zone-1", 1,
         sequence, old_ts, "{}"),
    )
    db.execute(
        """INSERT INTO sensor_readings_validated
           (logical_identity,device_id,zone_id,event_timestamp,quality_status)
           VALUES (?,?,?,?, 'OK')""",
        (identity, "zone1-sensor-a", "zone-1", old_ts),
    )
    report = run_retention(
        db, apply=True, now=datetime(2026, 12, 6, tzinfo=timezone.utc)
    )
    assert any(row["table"] == "sensor_readings_raw" and row["deleted_rows"] >= 1 for row in report)
    assert db.query(
        "SELECT COUNT(*) AS n FROM sensor_readings_raw WHERE logical_identity=?",
        (identity,),
    )[0]["n"] == 0
    assert db.query(
        "SELECT COUNT(*) AS n FROM sensor_readings_validated WHERE logical_identity=?",
        (identity,),
    )[0]["n"] == 0
    # The long-lived identity registry is intentionally not subject to retention.
    assert db.query(
        "SELECT COUNT(*) AS n FROM message_identity WHERE logical_identity=?",
        (identity,),
    )[0]["n"] == 1


def test_postgres_notification_escalation_queue_is_provisioned(db):
    notification_id = f"stage3-escalation-{uuid.uuid4()}"
    db.execute(
        """INSERT INTO notification_escalations
           (notification_id,outbox_id,payload_json,failure_reason,status)
           VALUES (?,?,?::jsonb,?,'pending')""",
        (notification_id, 0, '{"condition":"high_temperature"}', "smtp_retry_budget_exhausted"),
    )
    row = db.query(
        "SELECT status, failure_reason FROM notification_escalations WHERE notification_id=?",
        (notification_id,),
    )[0]
    assert row["status"] == "pending"
    assert row["failure_reason"] == "smtp_retry_budget_exhausted"
