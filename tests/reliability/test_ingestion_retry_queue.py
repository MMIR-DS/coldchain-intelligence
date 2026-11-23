"""Consumer-side retry queue and local spool recovery."""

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


@pytest.fixture
def svc(tmp_path):
    reset_bus()
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "t.db")
    cfg.gateway_buffer_path = str(tmp_path / "buf.db")
    cfg.spool_dir = str(tmp_path / "spool")  # type: ignore[attr-defined]
    db = Database(cfg)
    service = IngestionService(cfg, db)
    service.spool.dir = Path(tmp_path / "spool")
    service.spool.dir.mkdir(parents=True, exist_ok=True)
    yield service, db
    service.stop()


def test_transient_failure_enqueues_and_retry_succeeds(svc):
    service, db = svc
    env = SensorReadingEnvelope.from_dict(EXAMPLE_VALID)
    env.sequence_number = 9001
    payload = json.dumps(env.to_dict()).encode()

    with patch.object(db, "persist_accepted_reading", side_effect=RuntimeError("db down")):
        with pytest.raises(RuntimeError):
            service._on_message(service.config.topic_events, payload)

    assert db.count_retries("pending") == 1
    assert db.count_raw() == 0

    n = service.process_retries(limit=5)
    assert n == 1
    assert db.count_retries("done") == 1
    assert db.count_raw() == 1


def test_permanent_schema_failure_goes_to_quarantine_not_retry(svc):
    service, db = svc
    service._on_message(service.config.topic_events, b"{not-json")
    assert db.count_retries("pending") == 0
    assert db.count_quarantine() == 1


def test_db_enqueue_failure_uses_local_spool(svc):
    service, db = svc
    env = SensorReadingEnvelope.from_dict(EXAMPLE_VALID)
    env.sequence_number = 9002
    payload = json.dumps(env.to_dict()).encode()

    with patch.object(db, "persist_accepted_reading", side_effect=RuntimeError("db down")):
        with patch.object(db, "enqueue_ingestion_retry", side_effect=RuntimeError("db still down")):
            with pytest.raises(RuntimeError):
                service._on_message(service.config.topic_events, payload)

    files = list(service.spool.list_files())
    assert len(files) == 1

    n = service.process_retries(limit=5)
    assert n == 1
    assert db.count_raw() == 1


def test_duplicate_pending_retry_not_doubled(svc):
    service, db = svc
    env = SensorReadingEnvelope.from_dict(EXAMPLE_VALID)
    env.sequence_number = 9003
    body = json.dumps(env.to_dict())
    db.enqueue_ingestion_retry(body, logical_identity=env.logical_identity, error="e1")
    db.enqueue_ingestion_retry(body, logical_identity=env.logical_identity, error="e2")
    assert db.count_retries("pending") == 1
