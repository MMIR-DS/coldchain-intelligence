from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from shared.message_envelope import EXAMPLE_VALID, SensorReadingEnvelope
from database.db import Database


def test_identity_collision_quarantines(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "c.db")
    db = Database(cfg)
    e1 = SensorReadingEnvelope.from_dict(EXAMPLE_VALID)
    e1.sequence_number = 7
    e1.msg_id = "msg-a"
    assert db.persist_accepted_reading(e1) is True
    e2 = SensorReadingEnvelope.from_dict(EXAMPLE_VALID)
    e2.sequence_number = 7  # same identity
    e2.msg_id = "msg-b"  # different msg
    e2.temperature = -99.0
    assert db.persist_accepted_reading(e2) is False
    db.flush_pending_collision_quarantine()
    assert db.count_quarantine() >= 1


def test_same_identity_humidity_change_is_quarantined(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "humidity-collision.db")
    db = Database(cfg)
    first = SensorReadingEnvelope.from_dict({**EXAMPLE_VALID, "sequence_number": 81, "msg_id": "same-id"})
    assert db.persist_accepted_reading(first) is True
    conflicting = SensorReadingEnvelope.from_dict({
        **EXAMPLE_VALID, "sequence_number": 81, "msg_id": "same-id", "humidity": 12.0
    })
    assert db.persist_accepted_reading(conflicting) is False
    db.flush_pending_collision_quarantine()
    rows = db.query("SELECT * FROM message_quarantine WHERE rule_id='identity_collision'")
    assert rows


def test_replay_with_new_gateway_receipt_timestamp_is_duplicate_not_collision(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "gateway-replay.db")
    db = Database(cfg)
    first = SensorReadingEnvelope.from_dict({**EXAMPLE_VALID, "sequence_number": 82, "msg_id": "same-id"})
    assert db.persist_accepted_reading(first) is True
    replay = SensorReadingEnvelope.from_dict({
        **EXAMPLE_VALID, "sequence_number": 82, "msg_id": "same-id",
        "gateway_timestamp": "2026-12-05T12:00:00Z",
    })
    assert db.persist_accepted_reading(replay) is False
    db.flush_pending_collision_quarantine()
    assert db.query("SELECT COUNT(*) c FROM message_quarantine WHERE rule_id='identity_collision'")[0]["c"] == 0
