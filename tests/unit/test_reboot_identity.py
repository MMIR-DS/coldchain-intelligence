"""Changed boot_epoch starts a new identity space; old sequences can restart."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from shared.message_envelope import EXAMPLE_VALID, SensorReadingEnvelope
from database.db import Database


def test_reboot_allows_sequence_restart(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "boot.db")
    db = Database(cfg)
    e1 = SensorReadingEnvelope.from_dict(EXAMPLE_VALID)
    e1.boot_epoch = 1000
    e1.sequence_number = 1
    e1.msg_id = "m1"
    assert db.persist_accepted_reading(e1) is True
    e2 = SensorReadingEnvelope.from_dict(EXAMPLE_VALID)
    e2.boot_epoch = 2000
    e2.sequence_number = 1
    e2.msg_id = "m2"
    assert db.persist_accepted_reading(e2) is True
    assert db.count_raw() == 2
    # Replay first identity — still one row each
    assert db.persist_accepted_reading(e1) is False
    assert db.count_raw() == 2
