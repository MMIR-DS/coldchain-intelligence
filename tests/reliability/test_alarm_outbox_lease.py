"""Stale claimed alarm-eval rows are reclaimed after lease expiry."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from shared.message_envelope import EXAMPLE_VALID, SensorReadingEnvelope
from database.db import Database


def test_stale_claim_is_reclaimed(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "lease.db")
    db = Database(cfg)
    env = SensorReadingEnvelope.from_dict(EXAMPLE_VALID)
    env.sequence_number = 77
    assert db.persist_accepted_reading(env) is True
    rows = db.fetch_pending_alarm_evals(limit=10, lease_seconds=300)
    assert len(rows) == 1
    assert db.count_alarm_evals("pending") == 0
    # Simulate crash: leave as claimed with old claimed_at
    db.query  # touch
    with db.connection() as conn:
        conn.execute(
            "UPDATE alarm_eval_outbox SET claimed_at='2020-01-01T00:00:00Z', status='claimed'"
        )
    # New worker with short lease should reclaim
    rows2 = db.fetch_pending_alarm_evals(limit=10, lease_seconds=60)
    assert len(rows2) == 1
