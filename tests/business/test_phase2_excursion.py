from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from database.db import Database
from business import (
    AlarmExcursionBridge,
    ExcursionCorrelationService,
    BusinessImpactEngine,
    InventoryEngine,
)
from alarm_engine.engine import AlarmEngine
from datetime import datetime, timezone, timedelta


def _db(tmp):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp / "p2.db")
    return cfg, Database(cfg)


def test_alarm_opens_and_closes_excursion(tmp_path):
    cfg, db = _db(tmp_path)
    eng = AlarmEngine(cfg, db)
    assert eng.excursion_bridge is not None
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    # drive high temp pending then active
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -10.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -10.0, t0 + timedelta(seconds=70))
    rows = db.query("SELECT * FROM excursion_events WHERE zone_id='zone-1'")
    assert len(rows) >= 1
    assert rows[0]["status"] == "open"
    # clear
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -22.0, t0 + timedelta(seconds=200))
    rows2 = db.query("SELECT * FROM excursion_events WHERE zone_id='zone-1'")
    assert any(r["status"] == "closed" for r in rows2)


def test_repeated_activation_same_open_excursion(tmp_path):
    _, db = _db(tmp_path)
    b = AlarmExcursionBridge(db)
    e1 = b.on_alarm_activated(alarm_key="z:high_temperature", zone_id="zone-1", event_ts="2026-11-05T10:00:00Z")
    e2 = b.on_alarm_activated(alarm_key="z:high_temperature", zone_id="zone-1", event_ts="2026-11-05T10:05:00Z")
    assert e1 == e2
    assert db.query("SELECT COUNT(*) AS c FROM excursion_events")[0]["c"] == 1


def test_open_excursion_requires_as_of(tmp_path):
    _, db = _db(tmp_path)
    corr = ExcursionCorrelationService(db)
    corr.ensure_excursion(
        excursion_id="exc-open",
        zone_id="zone-1",
        started_at="2026-11-05T09:00:00Z",
        ended_at=None,
    )
    with pytest.raises(ValueError, match="as_of"):
        corr.correlate("exc-open", lot_ids=["LOT-001"])


def test_product_rule_attached(tmp_path):
    _, db = _db(tmp_path)
    corr = ExcursionCorrelationService(db)
    corr.ensure_excursion(
        excursion_id="exc-r",
        zone_id="zone-1",
        started_at="2026-11-05T09:00:00Z",
        ended_at="2026-11-05T10:00:00Z",
    )
    exp = corr.correlate("exc-r", lot_ids=["LOT-001"])[0]
    assert exp.get("product_rule_id") is not None
    assert exp.get("quantity_time_unit") == "kg·h"


def test_known_at_excludes_late_movement_from_exposure(tmp_path):
    _, db = _db(tmp_path)
    inv = InventoryEngine(db)
    # late-recorded big receipt after excursion knowledge time
    inv.record_movement(
        movement_id="mv-late",
        lot_id="LOT-001",
        movement_type="RECEIPT",
        quantity=200,
        to_zone_id="zone-1",
        occurred_at="2026-11-05T09:15:00Z",
        recorded_at="2026-11-06T12:00:00Z",
        external_ref="late1",
        allow_client_recorded_at=True,
    )
    corr = ExcursionCorrelationService(db)
    corr.ensure_excursion(
        excursion_id="exc-k",
        zone_id="zone-1",
        started_at="2026-11-05T09:00:00Z",
        ended_at="2026-11-05T10:00:00Z",
    )
    with_late = corr.correlate("exc-k", lot_ids=["LOT-001"])[0]
    without = corr.correlate(
        "exc-k", lot_ids=["LOT-001"], known_at="2026-11-05T11:00:00Z"
    )[0]
    assert without["quantity_exposed"] <= with_late["quantity_exposed"]


def test_sweep_unique_exposure(tmp_path):
    _, db = _db(tmp_path)
    corr = ExcursionCorrelationService(db)
    impact = BusinessImpactEngine(db)
    for i, (s, e) in enumerate([
        ("2026-11-05T09:00:00Z", "2026-11-05T10:00:00Z"),
        ("2026-11-05T09:30:00Z", "2026-11-05T10:30:00Z"),
    ]):
        eid = f"exc-sw-{i}"
        corr.ensure_excursion(excursion_id=eid, zone_id="zone-1", started_at=s, ended_at=e)
        exp = corr.correlate(eid, lot_ids=["LOT-001"])[0]
        impact.record_exposure_value(
            excursion_id=eid, lot_id="LOT-001",
            quantity=exp["quantity_exposed"], as_of=s,
        )
    u = impact.unique_lot_exposure_value("LOT-001", as_of="2026-11-05T10:00:00Z")
    assert u["method"] == "physical_inventory_multizone"
    assert u["unique_exposure_value_minor"] <= u["gross_exposure_value_minor"]
