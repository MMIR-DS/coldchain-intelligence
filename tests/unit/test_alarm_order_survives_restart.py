"""last_event_ts persisted so late readings after restart cannot clear active alarms."""

from __future__ import annotations

import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from database.db import Database
from alarm_engine.engine import AlarmEngine


def test_late_reading_after_restart_ignored(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "o.db")
    db = Database(cfg)
    eng = AlarmEngine(cfg, db)
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -10.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -10.0, t0 + timedelta(seconds=70))
    st = db.get_alarm_state("zone1-sensor-a:high_temperature")
    assert st["state"] == "active"
    assert st["last_event_ts"] is not None

    eng2 = AlarmEngine(cfg, db)
    eng2.recover_state()
    eng2.evaluate_reading("zone1-sensor-a", "zone-1", -20.0, t0 + timedelta(seconds=2))
    st2 = db.get_alarm_state("zone1-sensor-a:high_temperature")
    assert st2["state"] == "active"
