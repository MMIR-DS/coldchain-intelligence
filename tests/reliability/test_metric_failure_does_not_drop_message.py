"""P1-01: metric failure must not prevent persist/spool recovery."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from shared.message_bus import reset_bus
from shared.message_envelope import EXAMPLE_VALID, SensorReadingEnvelope
from database.db import Database
from ingestion.service import IngestionService


def test_metric_error_still_persists(tmp_path):
    reset_bus()
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "t.db")
    db = Database(cfg)
    svc = IngestionService(cfg, db)

    with patch.object(db, "increment_metric", side_effect=RuntimeError("db metrics down")):
        env = SensorReadingEnvelope.from_dict(EXAMPLE_VALID)
        env.sequence_number = 555
        svc._on_message(cfg.topic_events, json.dumps(env.to_dict()).encode())

    assert db.count_raw() == 1
