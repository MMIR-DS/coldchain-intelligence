from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from shared.message_envelope import EXAMPLE_VALID, SensorReadingEnvelope
from database.db import Database


def test_fetch_claims_pending_rows(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "c.db")
    db = Database(cfg)
    env = SensorReadingEnvelope.from_dict(EXAMPLE_VALID)
    env.sequence_number = 42
    assert db.persist_accepted_reading(env) is True
    assert db.count_alarm_evals("pending") == 1
    rows = db.fetch_pending_alarm_evals(limit=10)
    assert len(rows) == 1
    assert db.count_alarm_evals("pending") == 0
    # claimed counts as not pending
    claimed = db.query("SELECT status FROM alarm_eval_outbox")
    assert claimed[0]["status"] == "claimed"
