from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from database.db import Database
from scripts.retention_maintenance import (
    prune_failed_spool,
    prune_gateway_buffer,
    run_retention,
)
from shared.config import AppConfig


def _db(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "retention.db")
    return Database(cfg)


def test_retention_is_dry_run_by_default_and_preserves_audit_rows(tmp_path, monkeypatch):
    for key in list(__import__("os").environ):
        if key.startswith("RETENTION_"):
            monkeypatch.delenv(key, raising=False)
    db = _db(tmp_path)
    old = "2020-01-01T00:00:00Z"
    recent = "2026-12-05T00:00:00Z"

    for identity, ts in (("old-device:1:1", old), ("new-device:1:2", recent)):
        db.execute(
            """INSERT INTO sensor_readings_raw
               (logical_identity,msg_id,device_id,zone_id,boot_epoch,sequence_number,
                event_timestamp,ingestion_timestamp,payload_json)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (identity, identity, "zone1-sensor-a", "zone-1", 1,
             1 if identity.startswith("old") else 2, ts, ts, "{}"),
        )
        db.execute(
            """INSERT INTO sensor_readings_validated
               (logical_identity,device_id,zone_id,event_timestamp,ingestion_timestamp,quality_status)
               VALUES (?,?,?,?,?,'OK')""",
            (identity, "zone1-sensor-a", "zone-1", ts, ts),
        )
    db.execute(
        """INSERT INTO data_quality_events
           (device_id,zone_id,event_timestamp,detection_timestamp,rule_id,severity,reason_code)
           VALUES ('zone1-sensor-a','zone-1',?,?,'late','medium','old_quality')""",
        (old, old),
    )
    db.execute(
        """INSERT INTO message_quarantine
           (received_at,rejection_reason,payload_json,record_id)
           VALUES (?,'invalid','{}','old-quarantine')""",
        (old,),
    )
    db.execute("INSERT INTO ingestion_metrics(bucket_start,messages_received) VALUES (?,1)", (old,))
    db.execute(
        """INSERT INTO alarm_events
           (alarm_key,device_id,zone_id,condition,event_type,event_timestamp)
           VALUES ('a','zone1-sensor-a','zone-1','high_temperature','activated',?)""",
        (old,),
    )
    db.execute(
        """INSERT INTO notification_outbox
           (notification_id,channel,payload_json,status,created_at)
           VALUES ('old-sent','email','{}','sent',?), ('old-failed','email','{}','failed',?)""",
        (old, old),
    )
    db.execute(
        """INSERT INTO alarm_eval_outbox
           (logical_identity,device_id,zone_id,event_timestamp,status,created_at,updated_at)
           VALUES ('done-id','zone1-sensor-a','zone-1',?,'done',?,?),
                  ('pending-id','zone1-sensor-a','zone-1',?,'pending',?,?)""",
        (old, old, old, recent, recent, recent),
    )
    db.execute(
        """INSERT INTO ingestion_retry_queue
           (payload_json,status,created_at,updated_at)
           VALUES ('{}','done',?,?), ('{}','failed',?,?)""",
        (old, old, old, old),
    )
    db.execute(
        """INSERT INTO notification_escalations
           (notification_id,outbox_id,payload_json,failure_reason,status,created_at)
           VALUES ('retained-escalation',0,'{}','smtp_failed','failed',?)""",
        (old,),
    )

    now = datetime(2026, 12, 6, tzinfo=timezone.utc)
    dry = run_retention(db, apply=False, now=now)
    assert sum(x["eligible_rows"] for x in dry) >= 8
    assert all(x["deleted_rows"] == 0 for x in dry)
    assert db.query("SELECT COUNT(*) AS n FROM sensor_readings_raw")[0]["n"] == 2

    applied = run_retention(db, apply=True, now=now, batch_size=2)
    assert all(x["mode"] == "apply" for x in applied)
    assert db.query("SELECT COUNT(*) AS n FROM sensor_readings_raw")[0]["n"] == 1
    assert db.query("SELECT COUNT(*) AS n FROM sensor_readings_validated")[0]["n"] == 1
    assert db.query("SELECT COUNT(*) AS n FROM message_quarantine")[0]["n"] == 0
    assert db.query("SELECT COUNT(*) AS n FROM notification_outbox")[0]["n"] == 1
    assert db.query("SELECT status FROM notification_outbox")[0]["status"] == "failed"
    assert db.query("SELECT status FROM alarm_eval_outbox")[0]["status"] == "pending"
    assert db.query("SELECT status FROM ingestion_retry_queue")[0]["status"] == "failed"
    assert db.query("SELECT COUNT(*) AS n FROM notification_escalations")[0]["n"] == 1


def test_gateway_retention_deletes_only_old_published_rows(tmp_path):
    path = tmp_path / "gateway.db"
    with sqlite3.connect(path) as conn:
        conn.execute(
            """CREATE TABLE pending_messages(
               id INTEGER PRIMARY KEY, logical_identity TEXT, msg_id TEXT, payload TEXT,
               topic TEXT, created_at TEXT, attempts INTEGER, last_attempt_at TEXT, status TEXT)"""
        )
        conn.executemany(
            """INSERT INTO pending_messages
               (logical_identity,msg_id,payload,topic,created_at,status)
               VALUES (?,?,?,?,?,?)""",
            [
                ("old-published", "m1", "{}", "t", "2020-01-01T00:00:00+00:00", "published"),
                ("old-pending", "m2", "{}", "t", "2020-01-01T00:00:00+00:00", "pending"),
                ("new-published", "m3", "{}", "t", "2026-12-05T00:00:00+00:00", "published"),
            ],
        )
    now = datetime(2026, 12, 6, tzinfo=timezone.utc)
    assert prune_gateway_buffer(path, days=7, apply=False, now=now)["eligible_rows"] == 1
    result = prune_gateway_buffer(path, days=7, apply=True, now=now)
    assert result["deleted_rows"] == 1
    with sqlite3.connect(path) as conn:
        rows = conn.execute("SELECT logical_identity,status FROM pending_messages ORDER BY id").fetchall()
    assert rows == [("old-pending", "pending"), ("new-published", "published")]


def test_failed_spool_retention_is_scoped_to_failed_directory(tmp_path):
    failed = tmp_path / "spool" / "failed"
    failed.mkdir(parents=True)
    (failed / "old.json").write_text(json.dumps({"failed_at": 1}), encoding="utf-8")
    (failed / "recent.json").write_text(json.dumps({"failed_at": 1_799_999_000}), encoding="utf-8")
    result = prune_failed_spool(tmp_path / "spool", days=90, apply=False, now_epoch=1_800_000_000)
    assert result["eligible_rows"] == 1
    assert (failed / "old.json").exists()
    applied = prune_failed_spool(tmp_path / "spool", days=90, apply=True, now_epoch=1_800_000_000)
    assert applied["deleted_rows"] == 1
    assert not (failed / "old.json").exists()
    assert (failed / "recent.json").exists()


def test_filesystem_retention_rejects_zero_day_configuration(tmp_path):
    import pytest

    with pytest.raises(ValueError, match="Gateway buffer retention"):
        prune_gateway_buffer(tmp_path / "missing.db", days=0)
    with pytest.raises(ValueError, match="Failed spool retention"):
        prune_failed_spool(tmp_path / "spool", days=0)
    with pytest.raises(ValueError, match="batch_size"):
        prune_gateway_buffer(tmp_path / "missing.db", batch_size=0)
