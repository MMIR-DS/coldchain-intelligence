"""P0 alarm state machine fixes: pending_since, deadband cancel, ordering, INVALID."""

from __future__ import annotations

import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from database.db import Database
from alarm_engine.engine import AlarmEngine


def _cfg(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "a.db")
    return cfg


def test_pending_since_survives_second_violation(tmp_path):
    cfg = _cfg(tmp_path)
    db = Database(cfg)
    eng = AlarmEngine(cfg, db)
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -10.0, t0)
    st = db.get_alarm_state("zone1-sensor-a:high_temperature")
    assert st["state"] == "pending"
    assert st["pending_since"] is not None
    first = st["pending_since"]
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -9.0, t0 + timedelta(seconds=3))
    st2 = db.get_alarm_state("zone1-sensor-a:high_temperature")
    assert st2["state"] == "pending"
    assert st2["pending_since"] == first


def test_pending_cancelled_in_true_deadband(tmp_path):
    cfg = _cfg(tmp_path)
    db = Database(cfg)
    eng = AlarmEngine(cfg, db)
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    # high is typically -15; violate with -14
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -14.0, t0)
    # deadband between high and high-hyst: e.g. -15.2 still not clearing with hysteresis
    # but not violating if high is -15 → -15.2 is NOT > -15 so not violating → cancel pending
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -15.2, t0 + timedelta(seconds=2))
    st = db.get_alarm_state("zone1-sensor-a:high_temperature")
    assert st is None or st["state"] in ("inactive", "cleared")


def test_out_of_order_does_not_clear(tmp_path):
    cfg = _cfg(tmp_path)
    db = Database(cfg)
    eng = AlarmEngine(cfg, db)
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -10.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -10.0, t0 + timedelta(seconds=70))
    st = db.get_alarm_state("zone1-sensor-a:high_temperature")
    assert st["state"] == "active"
    # late normal reading should be ignored
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -20.0, t0 + timedelta(seconds=2))
    st2 = db.get_alarm_state("zone1-sensor-a:high_temperature")
    assert st2["state"] == "active"


def test_invalid_does_not_clear_high_alarm(tmp_path):
    cfg = _cfg(tmp_path)
    db = Database(cfg)
    eng = AlarmEngine(cfg, db)
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -10.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -10.0, t0 + timedelta(seconds=70))
    eng.evaluate_reading(
        "zone1-sensor-a", "zone-1", -40.0, t0 + timedelta(seconds=80), quality_status="INVALID"
    )
    st = db.get_alarm_state("zone1-sensor-a:high_temperature")
    assert st["state"] == "active"


def test_activation_writes_event_and_notification(tmp_path):
    cfg = _cfg(tmp_path)
    db = Database(cfg)
    eng = AlarmEngine(cfg, db)
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -10.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -10.0, t0 + timedelta(seconds=70))
    events = db.query("SELECT * FROM alarm_events WHERE event_type='activated'")
    assert len(events) >= 1
    notes = db.query("SELECT * FROM notification_outbox")
    assert len(notes) >= 1
