"""Regression coverage for typed quarantine spooling and atomic invalid persistence."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from database.db import Database
from ingestion.service import IngestionService
from shared.config import AppConfig
from shared.message_bus import InProcessMessageBus, reset_bus
from shared.message_envelope import EXAMPLE_VALID, QualityStatus, SensorReadingEnvelope


def make_env(tmp_path):
    reset_bus()
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "coldchain.sqlite")
    cfg.spool_dir = str(tmp_path / "spool")
    cfg.use_inprocess_bus = True
    bus = InProcessMessageBus()
    db = Database(cfg)
    service = IngestionService(cfg, db, bus)
    return cfg, db, service


def test_quarantine_spool_replays_as_quarantine_not_sensor_reading(tmp_path, monkeypatch):
    cfg, db, service = make_env(tmp_path)
    original = db.quarantine
    calls = {"count": 0}

    def unavailable(**kwargs):
        calls["count"] += 1
        raise OSError("database unavailable")

    monkeypatch.setattr(db, "quarantine", unavailable)
    service.process_payload_direct({"this": "is-not-a-valid-envelope"})
    files = service.spool.list_due_files(limit=10)
    assert len(files) == 1
    item = service.spool.read(files[0])
    assert item["payload"]["record_type"] == "quarantine"
    assert item["payload"]["record_version"] == 1
    assert item["payload"]["raw_payload"]

    monkeypatch.setattr(db, "quarantine", original)
    assert service.process_retries(limit=10) == 1
    assert db.count_quarantine() == 1
    assert db.count_raw() == 0
    assert service.spool.list_files() == []
    # Replaying the same record is idempotent.
    record = item["payload"]
    db.quarantine(
        reason=record["reason"], payload=record["raw_payload"],
        msg_id=record.get("msg_id"), logical_identity=record.get("logical_identity"),
        rule_id=record.get("rule_id"), record_id=record["record_id"],
    )
    assert db.count_quarantine() == 1


def test_invalid_reading_quarantine_is_atomic_and_routes_quality_alarm(tmp_path):
    cfg, db, service = make_env(tmp_path)
    data = dict(EXAMPLE_VALID)
    data["msg_id"] = "invalid-atomic-test"
    data["sequence_number"] = 987654
    data["quality_status"] = "INVALID"
    env = SensorReadingEnvelope.from_dict(data)

    assert db.persist_accepted_reading(env) is True
    assert db.count_raw() == 1
    assert db.count_validated() == 0
    assert db.count_quarantine() == 1
    outbox = db.query(
        "SELECT quality_status FROM alarm_eval_outbox WHERE logical_identity=?",
        (env.logical_identity,),
    )
    assert len(outbox) == 1
    assert outbox[0]["quality_status"] == "INVALID"
    from alarm_engine.engine import AlarmEngine
    service.alarm_engine = AlarmEngine(cfg, db)
    assert service.process_alarm_outbox() == 1
    conditions = db.query(
        "SELECT condition FROM alarm_state WHERE device_id=?",
        (env.device_id,),
    )
    condition_names = {row["condition"] for row in conditions}
    assert "invalid_measurement" in condition_names
    assert "high_temperature" not in condition_names
    assert "low_temperature" not in condition_names


def test_invalid_reading_quarantine_failure_rolls_back_raw_row(tmp_path):
    _, db, _ = make_env(tmp_path)
    data = dict(EXAMPLE_VALID)
    data["msg_id"] = "invalid-rollback-test"
    data["sequence_number"] = 987655
    data["quality_status"] = "INVALID"
    env = SensorReadingEnvelope.from_dict(data)
    db.execute(
        """CREATE TRIGGER fail_invalid_quarantine BEFORE INSERT ON message_quarantine
           WHEN NEW.record_id LIKE 'quality-status:%'
           BEGIN SELECT RAISE(ABORT, 'injected quarantine failure'); END"""
    )
    try:
        with pytest.raises(Exception, match="injected quarantine failure"):
            db.persist_accepted_reading(env)
    finally:
        db.execute("DROP TRIGGER IF EXISTS fail_invalid_quarantine")
    assert db.count_raw() == 0
    assert db.count_validated() == 0
    assert db.count_quarantine() == 0
