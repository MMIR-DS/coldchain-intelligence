"""Alarm eval outbox survives evaluate failure and is redriven."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from shared.message_bus import reset_bus
from shared.message_envelope import EXAMPLE_VALID, SensorReadingEnvelope
from database.db import Database
from ingestion.service import IngestionService


def test_outbox_enqueued_on_persist(tmp_path):
    reset_bus()
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "t.db")
    db = Database(cfg)
    env = SensorReadingEnvelope.from_dict(EXAMPLE_VALID)
    env.sequence_number = 101
    assert db.persist_accepted_reading(env) is True
    assert db.count_alarm_evals("pending") == 1


def test_failed_evaluate_leaves_pending_then_redrive(tmp_path):
    """Outbox is drained in background (retry loop), not on the ingest hot path."""
    reset_bus()
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "t.db")
    db = Database(cfg)
    alarm = MagicMock()
    alarm.evaluate_reading.side_effect = [RuntimeError("boom"), None]
    svc = IngestionService(cfg, db, alarm_engine=alarm)
    env = SensorReadingEnvelope.from_dict(EXAMPLE_VALID)
    env.sequence_number = 102
    payload = json.dumps(env.to_dict()).encode()
    svc._on_message(cfg.topic_events, payload)
    assert db.count_raw() == 1
    # Hot path only enqueues; row still pending/claimed-not-done until drain
    assert db.count_alarm_evals("pending") + db.count_alarm_evals("claimed") >= 1
    # First background drain fails evaluation → back to pending/failed attempts
    svc.process_alarm_outbox(limit=10)
    # Second drain succeeds
    n = svc.process_alarm_outbox(limit=10)
    assert n >= 1 or db.count_alarm_evals("done") >= 1
    assert db.count_alarm_evals("done") >= 1
