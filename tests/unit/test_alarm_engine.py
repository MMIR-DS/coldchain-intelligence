"""Unit tests for persistent alarm state machine (event-time aware)."""

from __future__ import annotations

import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from database.db import Database
from alarm_engine.engine import AlarmEngine


@pytest.fixture
def alarm_env(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "alarm_test.db")
    db = Database(cfg)
    with db.connection() as conn:
        conn.execute(
            "UPDATE alarm_threshold_versions SET delay_on_s=10, hysteresis_c=0.5 WHERE zone_id='zone-1'"
        )
    engine = AlarmEngine(cfg, db)
    return cfg, db, engine


def test_high_temp_activates_after_event_time_delay(alarm_env):
    cfg, db, engine = alarm_env
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)

    # First reading → pending
    changes = engine.evaluate_reading("zone1-sensor-a", "zone-1", -10.0, t0)
    assert any("pending" in c for c in changes)

    # 5 s later (still pending)
    changes = engine.evaluate_reading(
        "zone1-sensor-a", "zone-1", -9.5, t0 + timedelta(seconds=5)
    )
    state = db.get_alarm_state("zone1-sensor-a:high_temperature")
    assert state["state"] == "pending"

    # 11 s later → active (delay_on=10)
    changes = engine.evaluate_reading(
        "zone1-sensor-a", "zone-1", -9.0, t0 + timedelta(seconds=11)
    )
    assert any("active" in c for c in changes)
    state = db.get_alarm_state("zone1-sensor-a:high_temperature")
    assert state["state"] == "active"
    assert state["activated_at"] is not None


def test_pending_cancelled_in_deadband(alarm_env):
    cfg, db, engine = alarm_env
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    engine.evaluate_reading("zone1-sensor-a", "zone-1", -10.0, t0)  # pending

    # Return below high - hysteresis before delay expires
    changes = engine.evaluate_reading(
        "zone1-sensor-a", "zone-1", -16.0, t0 + timedelta(seconds=3)
    )
    assert any("pending_cancelled" in c for c in changes)
    state = db.get_alarm_state("zone1-sensor-a:high_temperature")
    assert state["state"] == "inactive"


def test_alarm_clears_with_hysteresis(alarm_env):
    cfg, db, engine = alarm_env
    with db.connection() as conn:
        conn.execute(
            "UPDATE alarm_threshold_versions SET delay_on_s=0 WHERE zone_id='zone-1'"
        )
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    engine.evaluate_reading("zone1-sensor-a", "zone-1", -10.0, t0)
    engine.evaluate_reading("zone1-sensor-a", "zone-1", -10.0, t0 + timedelta(seconds=1))

    changes = engine.evaluate_reading(
        "zone1-sensor-a", "zone-1", -16.0, t0 + timedelta(seconds=2)
    )
    assert any("cleared" in c for c in changes)


def test_state_survives_restart(alarm_env):
    cfg, db, engine = alarm_env
    with db.connection() as conn:
        conn.execute(
            "UPDATE alarm_threshold_versions SET delay_on_s=0 WHERE zone_id='zone-1'"
        )
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    engine.evaluate_reading("zone1-sensor-a", "zone-1", -10.0, t0)
    engine.evaluate_reading("zone1-sensor-a", "zone-1", -10.0, t0 + timedelta(seconds=1))

    engine2 = AlarmEngine(cfg, db)
    recovered = engine2.recover_state()
    assert recovered >= 1
    state = db.get_alarm_state("zone1-sensor-a:high_temperature")
    assert state["state"] == "active"


def test_pending_timer_survives_restart(alarm_env):
    """Pending started at t0; after restart, activation still requires delay from t0."""
    cfg, db, engine = alarm_env
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    engine.evaluate_reading("zone1-sensor-a", "zone-1", -10.0, t0)

    engine2 = AlarmEngine(cfg, db)
    engine2.recover_state()
    # 5 s later – still pending
    engine2.evaluate_reading(
        "zone1-sensor-a", "zone-1", -9.5, t0 + timedelta(seconds=5)
    )
    state = db.get_alarm_state("zone1-sensor-a:high_temperature")
    assert state["state"] == "pending"
    # 11 s later – active
    changes = engine2.evaluate_reading(
        "zone1-sensor-a", "zone-1", -9.0, t0 + timedelta(seconds=11)
    )
    assert any("active" in c for c in changes)


def test_stuck_sensor_alarm_activates_after_repeated_temperature(alarm_env):
    cfg, db, engine = alarm_env
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)

    with db.connection() as conn:
        conn.execute(
            "UPDATE alarm_threshold_versions SET delay_on_s=0 WHERE zone_id='zone-1'"
        )

    for offset in (0, 1, 2, 3):
        engine.evaluate_reading(
            "zone1-sensor-a",
            "zone-1",
            -18.0,
            t0 + timedelta(seconds=offset),
        )

    state = db.get_alarm_state("zone1-sensor-a:stuck_sensor")
    assert state["state"] == "active"
