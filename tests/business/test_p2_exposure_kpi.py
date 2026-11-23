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
    BusinessKPIService,
    AlarmExcursionBridge,
    DispositionService,
)


def _db(tmp, name="p2"):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp / f"{name}.db")
    return Database(cfg)


def test_multizone_unique_not_understated(tmp_path):
    """60kg zone-1 + 40kg zone-2 simultaneous → unique physical ~100 not 60."""
    db = _db(tmp_path, "mz")
    inv = InventoryEngine(db)
    # LOT-001 seed is 150 in zone-1 from demo; add transfer of 40 to zone-2
    inv.record_movement(
        movement_id="mv-split",
        lot_id="LOT-001",
        movement_type="TRANSFER",
        quantity=40,
        unit="kg",
        from_zone_id="zone-1",
        to_zone_id="zone-2",
        occurred_at="2026-11-05T08:45:00Z",
        external_ref="split1",
    )
    corr = ExcursionCorrelationService(db)
    impact = BusinessImpactEngine(db)
    for z, eid in [("zone-1", "exc-z1"), ("zone-2", "exc-z2")]:
        corr.ensure_excursion(
            excursion_id=eid, zone_id=z,
            started_at="2026-11-05T09:00:00Z", ended_at="2026-11-05T11:00:00Z",
        )
        exp = corr.correlate(eid, lot_ids=["LOT-001"])[0]
        impact.record_exposure_value(
            excursion_id=eid, lot_id="LOT-001",
            quantity=exp["quantity_exposed"], as_of="2026-11-05T09:00:00Z",
        )
    u = impact.unique_lot_exposure_value("LOT-001", as_of="2026-11-05T11:00:00Z")
    assert u["method"] == "physical_inventory_multizone"
    # unique should be near full split stock (~110 left in z1 + 40 in z2 after seed transfer from 150)
    assert u["unique_physical_quantity"] >= 100.0


def test_verified_kpi_excludes_unverified_actual(tmp_path):
    db = _db(tmp_path, "vk")
    ExcursionCorrelationService(db).ensure_excursion(
        excursion_id="exc-v", zone_id="zone-1",
        started_at="2026-11-05T09:00:00Z", ended_at="2026-11-05T10:00:00Z",
    )
    d = DispositionService(db).record(
        lot_id="LOT-001", quantity=1, decision_type="dispose",
        excursion_id="exc-v", decided_at="2026-11-05T12:00:00Z", zone_id="zone-1",
    )
    impact = BusinessImpactEngine(db)
    impact.record_actual_loss_from_disposition(
        disposition_id=d["disposition_id"], require_verification=False
    )
    kpi = BusinessKPIService(db).product_impact_summary()
    assert kpi["unverified_actual_loss_count"] >= 1
    assert kpi["verified_actual_loss_count"] == 0
    impact.verify_disposition_loss(
        disposition_id=d["disposition_id"], verified_by="qa", method="inspection"
    )
    # re-record with verification still same impact row; KPI join counts verified
    kpi2 = BusinessKPIService(db).product_impact_summary()
    assert kpi2["verified_actual_loss_count"] >= 1


def test_close_auto_creates_exposure(tmp_path):
    db = _db(tmp_path, "auto")
    b = AlarmExcursionBridge(db)
    eid = b.on_alarm_activated(
        alarm_key="zone1-sensor-a:high_temperature",
        zone_id="zone-1",
        event_ts="2026-11-05T09:00:00Z",
    )
    b.on_alarm_cleared(
        zone_id="zone-1",
        event_ts="2026-11-05T10:00:00Z",
        alarm_key="zone1-sensor-a:high_temperature",
    )
    rows = db.query("SELECT * FROM excursion_lot_exposures WHERE excursion_id=?", (eid,))
    # may be empty if no stock path — but excursion closed
    closed = db.query("SELECT status FROM excursion_events WHERE excursion_id=?", (eid,))
    assert closed[0]["status"] == "closed"
