"""P0: clock plausibility + temperature-only excursions + quality event signature."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from shared.message_bus import reset_bus
from shared.message_envelope import EXAMPLE_VALID, SensorReadingEnvelope
from database.db import Database
from ingestion.service import IngestionService
from alarm_engine.engine import AlarmEngine
from business.alarm_excursion_bridge import AlarmExcursionBridge


def test_extreme_future_timestamp_quarantined_not_alarming(tmp_path):
    reset_bus()
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "f.db")
    cfg.event_ts_future_skew_s = 300.0
    db = Database(cfg)
    alarm = AlarmEngine(cfg, db)
    svc = IngestionService(cfg, db, alarm_engine=alarm)

    env = SensorReadingEnvelope.from_dict(EXAMPLE_VALID)
    env.sequence_number = 900
    env.temperature = -5.0  # hot for freezer
    env.event_timestamp = datetime.now(timezone.utc) + timedelta(days=3650)
    svc._persist_envelope(env)

    # Quarantined — not in validated path as normal accept
    q = db.count_quarantine()
    assert q >= 1
    # Quality event recorded
    qe = db.query(
        "SELECT * FROM data_quality_events WHERE rule_id='future_timestamp'"
    )
    assert len(qe) >= 1

    # Subsequent real hot readings still alarm (watermark not poisoned)
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    alarm.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0)
    alarm.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0 + timedelta(seconds=70))
    states = db.query("SELECT * FROM alarm_state WHERE condition='high_temperature'")
    assert any(s["state"] in ("active", "pending") for s in states)


def test_alarm_engine_ignores_future_without_advancing_watermark(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "a.db")
    cfg.event_ts_future_skew_s = 60.0
    db = Database(cfg)
    eng = AlarmEngine(cfg, db)
    far = datetime.now(timezone.utc) + timedelta(days=3650)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, far)
    # no active from future
    assert not any(
        r["state"] == "active"
        for r in db.query("SELECT * FROM alarm_state")
    )
    t0 = datetime(2026, 11, 5, 12, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0 + timedelta(seconds=70))
    rows = db.query(
        "SELECT * FROM alarm_state WHERE alarm_key='zone1-sensor-a:high_temperature'"
    )
    assert rows and rows[0]["state"] in ("active", "pending")


def test_offline_alarm_does_not_open_temperature_excursion(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "o.db")
    db = Database(cfg)
    eng = AlarmEngine(cfg, db)
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    # device offline / unavailable path if supported
    eng.evaluate_reading(
        "zone1-sensor-a", "zone-1", -20.0, t0, available=False, quality_status="INVALID"
    )
    eng.evaluate_reading(
        "zone1-sensor-a", "zone-1", -20.0, t0 + timedelta(seconds=70),
        available=False, quality_status="INVALID",
    )
    # Direct bridge with non-temp should not be called from engine for invalid —
    # ensure only temp conditions create excursions via engine path
    # Force stale/invalid conditions if engine creates them:
    for r in db.query("SELECT * FROM excursion_events"):
        assert "high_temperature" in (r["source_alarm_key"] or "") or "low_temperature" in (
            r["source_alarm_key"] or ""
        )


def test_temp_alarm_still_opens_excursion(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "t.db")
    db = Database(cfg)
    eng = AlarmEngine(cfg, db)
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0 + timedelta(seconds=70))
    rows = db.query("SELECT * FROM excursion_events WHERE status='open'")
    assert len(rows) >= 1
    assert "high_temperature" in (rows[0]["source_alarm_key"] or "")


def test_db_trigger_rejects_eur_impact(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "c.db")
    db = Database(cfg)
    # ensure migration triggers applied
    import sqlite3
    conn = sqlite3.connect(cfg.sqlite_db_path)
    try:
        conn.execute(
            """
            INSERT INTO business_impact_records
            (impact_id, impact_type, amount_minor, currency, evidence_class, model_version)
            VALUES ('bad-eur', 'EXPOSURE_VALUE', 100, 'EUR', 'OBSERVED', '1')
            """
        )
        conn.commit()
        assert False, "EUR should be rejected"
    except sqlite3.IntegrityError:
        pass
    finally:
        conn.close()


def test_db_trigger_rejects_negative_movement(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "n.db")
    db = Database(cfg)
    import sqlite3
    conn = sqlite3.connect(cfg.sqlite_db_path)
    try:
        conn.execute(
            """
            INSERT INTO inventory_movements
            (movement_id, lot_id, movement_type, quantity, unit, to_zone_id, occurred_at, recorded_at)
            VALUES ('bad-q', 'LOT-001', 'RECEIPT', -5, 'kg', 'zone-1', '2026-11-05T12:00:00Z', '2026-11-05T12:00:00Z')
            """
        )
        conn.commit()
        assert False, "negative qty should abort"
    except sqlite3.IntegrityError:
        pass
    finally:
        conn.close()
