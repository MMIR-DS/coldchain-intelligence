"""P0 money integrity: multiple actual losses + over-disposal rejection + unique exposure."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from database.db import Database
from business import (
    DispositionService,
    BusinessImpactEngine,
    ExcursionCorrelationService,
)


def test_two_disposals_two_actual_loss_rows(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "m.db")
    db = Database(cfg)
    ExcursionCorrelationService(db).ensure_excursion(
        excursion_id="exc-m",
        zone_id="zone-1",
        started_at="2026-11-05T09:00:00Z",
        ended_at="2026-11-05T10:00:00Z",
    )
    dsvc = DispositionService(db)
    impact = BusinessImpactEngine(db)
    d1 = dsvc.record(
        lot_id="LOT-001", quantity=2, decision_type="dispose",
        excursion_id="exc-m", decided_at="2026-11-05T12:00:00Z",
    )
    d2 = dsvc.record(
        lot_id="LOT-001", quantity=3, decision_type="dispose",
        excursion_id="exc-m", decided_at="2026-11-05T13:00:00Z",
    )
    impact.verify_disposition_loss(disposition_id=d1["disposition_id"], verified_by="finance")
    impact.verify_disposition_loss(disposition_id=d2["disposition_id"], verified_by="finance")
    a1 = impact.record_actual_loss_from_disposition(disposition_id=d1["disposition_id"])
    a2 = impact.record_actual_loss_from_disposition(disposition_id=d2["disposition_id"])
    assert a1["amount_minor"] == 500
    assert a2["amount_minor"] == 750
    rows = db.query(
        "SELECT SUM(amount_minor) AS s FROM business_impact_records WHERE impact_type='ACTUAL_LOSS'"
    )
    assert int(rows[0]["s"]) == 1250


def test_over_disposal_rejected(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "o.db")
    db = Database(cfg)
    try:
        DispositionService(db).record(
            lot_id="LOT-001", quantity=500, decision_type="dispose",
            decided_at="2026-11-05T12:00:00Z",
        )
        assert False, "should reject"
    except ValueError as e:
        assert "exceeds" in str(e).lower() or "stock" in str(e).lower()


def test_unique_vs_gross_exposure(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "u.db")
    db = Database(cfg)
    corr = ExcursionCorrelationService(db)
    impact = BusinessImpactEngine(db)
    for i, (s, e) in enumerate([
        ("2026-11-05T09:00:00Z", "2026-11-05T10:00:00Z"),
        ("2026-11-05T09:30:00Z", "2026-11-05T10:30:00Z"),
    ]):
        eid = f"exc-ov-{i}"
        corr.ensure_excursion(excursion_id=eid, zone_id="zone-1", started_at=s, ended_at=e)
        exp = corr.correlate(eid, lot_ids=["LOT-001"])[0]
        impact.record_exposure_value(
            excursion_id=eid, lot_id="LOT-001",
            quantity=exp["quantity_exposed"], as_of=s,
        )
    u = impact.unique_lot_exposure_value("LOT-001", as_of="2026-11-05T10:00:00Z")
    assert u["gross_exposure_value_minor"] >= u["unique_exposure_value_minor"]
    assert u["double_count_risk_minor"] >= 0
