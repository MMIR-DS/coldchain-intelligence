from __future__ import annotations

import sys
from pathlib import Path
from datetime import datetime, timezone, timedelta

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from database.db import Database
from business import (
    InventoryEngine,
    ExcursionCorrelationService,
    BusinessImpactEngine,
    AlarmExcursionBridge,
    DispositionService,
)
from alarm_engine.engine import AlarmEngine


def _db(tmp, name="c"):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp / f"{name}.db")
    return cfg, Database(cfg)


def test_unique_exposure_same_lot_not_300kg(tmp_path):
    _, db = _db(tmp_path, "ua")
    corr = ExcursionCorrelationService(db)
    impact = BusinessImpactEngine(db)
    for i, (s, e) in enumerate([
        ("2026-11-05T09:00:00Z", "2026-11-05T10:00:00Z"),
        ("2026-11-05T09:30:00Z", "2026-11-05T10:30:00Z"),
    ]):
        eid = f"exc-a{i}"
        corr.ensure_excursion(excursion_id=eid, zone_id="zone-1", started_at=s, ended_at=e)
        exp = corr.correlate(eid, lot_ids=["LOT-001"])[0]
        impact.record_exposure_value(
            excursion_id=eid, lot_id="LOT-001",
            quantity=exp["quantity_exposed"], as_of=s,
        )
    u = impact.unique_lot_exposure_value("LOT-001", as_of="2026-11-05T10:30:00Z")
    assert u["method"] == "physical_inventory_multizone"
    assert u["unique_physical_quantity"] <= 150.0 + 1e-6
    assert u["unique_physical_quantity"] < 300.0


def test_unique_as_of_clips_end(tmp_path):
    _, db = _db(tmp_path, "ub")
    corr = ExcursionCorrelationService(db)
    impact = BusinessImpactEngine(db)
    corr.ensure_excursion(
        excursion_id="exc-clip", zone_id="zone-1",
        started_at="2026-11-05T09:00:00Z", ended_at="2026-11-05T12:00:00Z",
    )
    corr.correlate("exc-clip", lot_ids=["LOT-001"])
    early = impact.unique_lot_exposure_value("LOT-001", as_of="2026-11-05T09:30:00Z")
    late = impact.unique_lot_exposure_value("LOT-001", as_of="2026-11-05T12:00:00Z")
    assert early.get("quantity_time", 0) <= late.get("quantity_time", 0) + 1e-6


def test_two_alarms_clear_one_keeps_excursion_open(tmp_path):
    cfg, db = _db(tmp_path, "al")
    eng = AlarmEngine(cfg, db)
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -10.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -10.0, t0 + timedelta(seconds=70))
    eng.evaluate_reading("zone1-sensor-b", "zone-1", -10.0, t0 + timedelta(seconds=80))
    eng.evaluate_reading("zone1-sensor-b", "zone-1", -10.0, t0 + timedelta(seconds=150))
    assert db.query("SELECT COUNT(*) AS c FROM excursion_events WHERE status='open'")[0]["c"] >= 1
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -22.0, t0 + timedelta(seconds=200))
    assert db.query("SELECT COUNT(*) AS c FROM excursion_events WHERE status='open'")[0]["c"] >= 1
    eng.evaluate_reading("zone1-sensor-b", "zone-1", -22.0, t0 + timedelta(seconds=250))
    assert db.query("SELECT COUNT(*) AS c FROM excursion_events WHERE status='open'")[0]["c"] == 0


def test_bridge_idempotent_activation(tmp_path):
    _, db = _db(tmp_path, "id")
    b = AlarmExcursionBridge(db)
    e1 = b.on_alarm_activated(alarm_key="a:high_temperature", zone_id="zone-1", event_ts="2026-11-05T10:00:00Z")
    e2 = b.on_alarm_activated(alarm_key="a:high_temperature", zone_id="zone-1", event_ts="2026-11-05T10:05:00Z")
    assert e1 == e2
    assert int(db.query("SELECT COUNT(*) AS c FROM excursion_events")[0]["c"]) == 1


def test_exposure_unit_follows_product(tmp_path):
    _, db = _db(tmp_path, "un")
    db.execute(
        "INSERT OR IGNORE INTO products (product_id, sku, name, base_unit) VALUES ('prod-pc','PC-1','Boxes','pieces')"
    )
    db.execute(
        "INSERT OR IGNORE INTO product_lots (lot_id, product_id, site_id, opened_at, status) VALUES ('LOT-PC','prod-pc','site-1','2026-11-05T08:00:00Z','open')"
    )
    InventoryEngine(db).record_movement(
        movement_id="mv-pc", lot_id="LOT-PC", movement_type="OPENING",
        quantity=10, unit="pieces", to_zone_id="zone-1",
        occurred_at="2026-11-05T08:00:00Z", external_ref="pc1",
    )
    corr = ExcursionCorrelationService(db)
    corr.ensure_excursion(
        excursion_id="exc-pc", zone_id="zone-1",
        started_at="2026-11-05T09:00:00Z", ended_at="2026-11-05T10:00:00Z",
    )
    exp = corr.correlate("exc-pc", lot_ids=["LOT-PC"])[0]
    assert exp["unit"] == "pieces"


def test_e2e_usd_in_impact_records(tmp_path):
    _, db = _db(tmp_path, "usd")
    corr = ExcursionCorrelationService(db)
    impact = BusinessImpactEngine(db)
    corr.ensure_excursion(
        excursion_id="exc-usd", zone_id="zone-1",
        started_at="2026-11-05T09:00:00Z", ended_at="2026-11-05T10:00:00Z",
    )
    exp = corr.correlate("exc-usd", lot_ids=["LOT-001"])[0]
    ev = impact.record_exposure_value(
        excursion_id="exc-usd", lot_id="LOT-001",
        quantity=exp["quantity_exposed"], as_of="2026-11-05T09:00:00Z",
    )
    assert ev["currency"] == "USD"
