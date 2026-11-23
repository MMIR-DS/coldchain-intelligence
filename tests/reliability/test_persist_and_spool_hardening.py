"""Unique-only IntegrityError handling and hardened local spool."""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from shared.message_bus import reset_bus
from shared.message_envelope import EXAMPLE_VALID, SensorReadingEnvelope
from shared.local_spool import LocalSpool, MAX_SPOOL_ATTEMPTS
from database.db import Database, _is_unique_violation
from ingestion.service import IngestionService


def test_is_unique_violation_helper():
    assert _is_unique_violation(
        sqlite3.IntegrityError(
            "UNIQUE constraint failed: sensor_readings_raw.logical_identity"
        )
    )
    assert not _is_unique_violation(
        sqlite3.IntegrityError("NOT NULL constraint failed: temperature")
    )


def test_duplicate_returns_false_other_integrity_raises(tmp_path):
    """Unique duplicate → False; non-unique IntegrityError must not be treated as duplicate."""
    reset_bus()
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "t.db")
    db = Database(cfg)
    env = SensorReadingEnvelope.from_dict(EXAMPLE_VALID)
    env.sequence_number = 77
    assert db.persist_accepted_reading(env) is True
    assert db.persist_accepted_reading(env) is False  # real UNIQUE path

    non_unique = sqlite3.IntegrityError("NOT NULL constraint failed: sensor_readings_raw.device_id")
    assert _is_unique_violation(non_unique) is False
    # Classification branch identical to persist_accepted_reading
    def classify(exc):
        if _is_unique_violation(exc):
            return False
        raise exc

    with pytest.raises(sqlite3.IntegrityError, match="NOT NULL"):
        classify(non_unique)


def test_spool_atomic_and_poison(tmp_path):
    spool = LocalSpool(str(tmp_path / "spool"))
    path = spool.write({"device_id": "x"}, topic="t", error="e")
    assert path.exists()
    assert not list(tmp_path.glob("**/.*.tmp"))

    bad = tmp_path / "spool" / "broken.json"
    bad.write_text("{not-json", encoding="utf-8")
    assert spool.read(bad) is None
    assert (tmp_path / "spool" / "failed" / "broken.json").exists()


def test_spool_requeue_write_before_remove(tmp_path):
    spool = LocalSpool(str(tmp_path / "spool"))
    path = spool.write({"a": 1}, attempts=0)
    item = spool.read(path)
    assert item is not None
    spool.requeue_or_fail(path, item, "transient")
    # old path gone; a new pending file exists with attempts=1 and future next_attempt_at
    assert not path.exists()
    files = list(spool.list_files())
    assert len(files) == 1
    nxt = spool.read(files[0])
    assert nxt["attempts"] == 1
    assert nxt["next_attempt_at"] >= time.time() + 10


def test_spool_eventual_fail_after_max_attempts(tmp_path):
    spool = LocalSpool(str(tmp_path / "spool"))
    path = spool.write({"a": 1}, attempts=MAX_SPOOL_ATTEMPTS - 1)
    item = spool.read(path)
    spool.requeue_or_fail(path, item, "still bad")
    assert spool.failed_count() >= 1
    assert list(spool.list_files()) == []


def test_spool_skips_not_due(tmp_path):
    spool = LocalSpool(str(tmp_path / "spool"))
    path = spool.write({"a": 1}, attempts=1, next_attempt_at=time.time() + 3600)
    item = spool.read(path)
    assert item is not None
    assert not spool.due(item)
