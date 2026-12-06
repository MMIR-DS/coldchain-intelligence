from __future__ import annotations

import uuid

from database.db import Database
from shared.config import AppConfig
from shared.message_envelope import EXAMPLE_VALID, SensorReadingEnvelope


def _db(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "identity-retention.db")
    return Database(cfg)


def test_sqlite_identity_dedup_survives_raw_retention_and_detects_collision(tmp_path):
    db = _db(tmp_path)
    payload = dict(EXAMPLE_VALID)
    payload["msg_id"] = f"identity-retention-{uuid.uuid4().hex}"
    env = SensorReadingEnvelope.from_dict(payload)

    assert db.persist_accepted_reading(env) is True
    # Validated rows reference raw evidence, so prune dependent rows first.
    db.execute("DELETE FROM sensor_readings_validated WHERE logical_identity=?", (env.logical_identity,))
    db.execute("DELETE FROM sensor_readings_raw WHERE logical_identity=?", (env.logical_identity,))

    assert db.persist_accepted_reading(env) is False
    identity = db.query(
        "SELECT payload_json FROM message_identity WHERE logical_identity=?",
        (env.logical_identity,),
    )[0]
    assert identity["payload_json"]

    changed = env.to_dict()
    changed["temperature"] = float(env.temperature) + 1.0
    collision = SensorReadingEnvelope.from_dict(changed)
    assert collision.logical_identity == env.logical_identity
    assert db.persist_accepted_reading(collision) is False
    db.flush_pending_collision_quarantine()
    assert db.query(
        "SELECT COUNT(*) AS n FROM message_quarantine WHERE logical_identity=? AND rejection_reason='identity_collision'",
        (env.logical_identity,),
    )[0]["n"] == 1
