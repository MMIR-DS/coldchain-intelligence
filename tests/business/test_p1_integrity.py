from __future__ import annotations

import sys
from pathlib import Path
from datetime import datetime, timezone, timedelta

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from database.db import Database
from business import InventoryEngine, AlarmExcursionBridge, ExcursionCorrelationService
from alarm_engine.engine import AlarmEngine


def _db(tmp, name="p1"):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp / f"{name}.db")
    return cfg, Database(cfg)


def test_recorded_at_is_server_assigned_by_default(tmp_path):
    _, db = _db(tmp_path, "rec")
    inv = InventoryEngine(db)
    inv.record_movement(
        movement_id="mv-srv",
        lot_id="LOT-001",
        movement_type="RECEIPT",
        quantity=1,
        unit="kg",
        to_zone_id="zone-1",
        occurred_at="2026-11-01T00:00:00Z",
        recorded_at="2020-01-01T00:00:00Z",  # client attempt to backdate knowledge
        external_ref="srv1",
    )
    rows = db.query("SELECT recorded_at FROM inventory_movements WHERE movement_id='mv-srv'")
    assert not rows[0]["recorded_at"].startswith("2020")


def test_client_recorded_at_only_with_explicit_flag(tmp_path):
    _, db = _db(tmp_path, "rec2")
    inv = InventoryEngine(db)
    inv.record_movement(
        movement_id="mv-cli",
        lot_id="LOT-001",
        movement_type="RECEIPT",
        quantity=1,
        unit="kg",
        to_zone_id="zone-1",
        occurred_at="2026-11-01T00:00:00Z",
        recorded_at="2020-01-01T00:00:00Z",
        external_ref="cli1",
        allow_client_recorded_at=True,
    )
    rows = db.query("SELECT recorded_at FROM inventory_movements WHERE movement_id='mv-cli'")
    assert rows[0]["recorded_at"].startswith("2020")


def test_excursion_uuid_and_single_open_per_zone(tmp_path):
    _, db = _db(tmp_path, "exc")
    b = AlarmExcursionBridge(db)
    e1 = b.on_alarm_activated(
        alarm_key="zone1-sensor-a:high_temperature",
        zone_id="zone-1",
        event_ts="2026-11-05T10:00:00Z",
    )
    e2 = b.on_alarm_activated(
        alarm_key="zone1-sensor-b:high_temperature",
        zone_id="zone-1",
        event_ts="2026-11-05T10:05:00Z",
    )
    assert e1 == e2
    assert e1.startswith("exc-")
    assert len(e1) > 10
    assert int(db.query("SELECT COUNT(*) AS c FROM excursion_events WHERE status='open'")[0]["c"]) == 1


def test_bridge_rejects_non_temp_condition(tmp_path):
    _, db = _db(tmp_path, "nt")
    b = AlarmExcursionBridge(db)
    eid = b.on_alarm_activated(
        alarm_key="zone1-sensor-a:stale_sensor",
        zone_id="zone-1",
        event_ts="2026-11-05T10:00:00Z",
    )
    assert eid == ""
    assert int(db.query("SELECT COUNT(*) AS c FROM excursion_events")[0]["c"]) == 0


def test_bridge_requires_execute(tmp_path):
    class Fake:
        pass
    with pytest.raises(RuntimeError):
        AlarmExcursionBridge(Fake())


def test_norm_ts_used_on_write(tmp_path):
    _, db = _db(tmp_path, "n")
    inv = InventoryEngine(db)
    inv.record_movement(
        movement_id="mv-n",
        lot_id="LOT-001",
        movement_type="RECEIPT",
        quantity=1,
        unit="kg",
        to_zone_id="zone-1",
        occurred_at="2026-11-05T08:00:00.500Z",
        external_ref="n1",
    )
    rows = db.query("SELECT occurred_at FROM inventory_movements WHERE movement_id='mv-n'")
    # UTC normalization preserves subsecond ordering precision.
    assert rows[0]["occurred_at"] == "2026-11-05T08:00:00.500000Z"
