#!/usr/bin/env python3
"""Business path demo: inventory → excursion → exposure → response → disposition → impact → KPI."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from database.db import Database
from business import (
    InventoryEngine,
    ExcursionCorrelationService,
    BusinessImpactEngine,
    DispositionService,
    ResponseService,
    EnergyAnalytics,
    BusinessKPIService,
)


def main() -> int:
    cfg = AppConfig()
    cfg.sqlite_db_path = str(cfg.data_dir / "business_demo.db")
    if Path(cfg.sqlite_db_path).exists():
        Path(cfg.sqlite_db_path).unlink()
    db = Database(cfg)

    inv = InventoryEngine(db)
    print("=== Inventory reconstruction (LOT-001 / zone-1) ===")
    before = inv.reconstruct("LOT-001", "zone-1", as_of="2026-11-05T09:30:00Z")
    after = inv.reconstruct("LOT-001", "zone-1", as_of="2026-11-05T11:00:00Z")
    print(json.dumps({"before_transfer": before.to_dict(), "after_transfer": after.to_dict()}, indent=2))

    corr = ExcursionCorrelationService(db)
    corr.ensure_excursion(
        excursion_id="exc-demo-1",
        zone_id="zone-1",
        started_at="2026-11-05T09:30:00Z",
        ended_at="2026-11-05T10:30:00Z",
        severity="high",
        source_alarm_key="zone1-sensor-a:high_temperature",
    )
    exposures = corr.correlate("exc-demo-1", lot_ids=["LOT-001"])
    print("\n=== Excursion exposure ===")
    print(json.dumps(exposures, indent=2))

    resp = ResponseService(db)
    resp.record(
        excursion_id="exc-demo-1",
        action_type="acknowledge",
        occurred_at="2026-11-05T09:40:00Z",
        actor="shift-lead",
    )
    resp.record(
        excursion_id="exc-demo-1",
        action_type="correct",
        occurred_at="2026-11-05T10:20:00Z",
        actor="tech",
        notes="door closed; airflow restored",
    )
    print("\n=== Response metrics ===")
    print(json.dumps(resp.metrics_for_excursion("exc-demo-1"), indent=2, default=str))

    impact = BusinessImpactEngine(db)
    qty = exposures[0]["quantity_exposed"]
    ev = impact.record_exposure_value(
        excursion_id="exc-demo-1", lot_id="LOT-001", quantity=qty, as_of="2026-11-05T10:00:00Z"
    )
    el = impact.record_expected_loss(
        excursion_id="exc-demo-1", lot_id="LOT-001", exposure_amount_minor=ev["amount_minor"]
    )
    print("\n=== Financial impact (exposure + expected) ===")
    print(json.dumps({"exposure": ev, "expected_loss": el}, indent=2))

    disp = DispositionService(db)
    d_q = disp.record(
        lot_id="LOT-001",
        quantity=5.0,
        decision_type="quarantine",
        excursion_id="exc-demo-1",
        decided_at="2026-11-05T11:00:00Z",
        notes="hold for inspection",
    )
    d_loss = disp.record(
        lot_id="LOT-001",
        quantity=2.0,
        decision_type="dispose",
        excursion_id="exc-demo-1",
        decided_at="2026-11-05T14:00:00Z",
        notes="failed sensory check",
    )
    ver = impact.verify_disposition_loss(
        disposition_id=d_loss["disposition_id"],
        verified_by="qa-lead",
        method="inspection",
        notes="demo verification",
    )
    actual = impact.record_actual_loss_from_disposition(disposition_id=d_loss["disposition_id"])
    print("\n=== Disposition + actual loss ===")
    print(json.dumps({"quarantine": d_q, "dispose": d_loss, "actual_loss": actual}, indent=2))

    energy = EnergyAnalytics(db)
    energy.record(
        site_id="site-1",
        period_start="2026-11-01T00:00:00Z",
        period_end="2026-11-08T00:00:00Z",
        kwh=1250.0,
        cost_minor=18750,
        source="synthetic",
        notes="demo synthetic meter",
    )
    print("\n=== Energy (synthetic) ===")
    print(json.dumps(energy.summary("site-1"), indent=2))

    kpi = BusinessKPIService(db)
    print("\n=== Business KPI summary ===")
    print(json.dumps(kpi.product_impact_summary(), indent=2, default=str))
    print(json.dumps(kpi.excursion_ops_summary(), indent=2))
    print(json.dumps(kpi.simple_roi_placeholder(), indent=2))  # incomplete by design
    print(
        json.dumps(
            kpi.simple_roi_placeholder(
                avoided_loss_minor=0,
                energy_savings_minor=0,
                labor_savings_minor=0,
                operating_cost_minor=5000,
                investment_minor=100000,
                allow_incomplete=False,
            ),
            indent=2,
        )
    )
    print("\nBusiness demo completed successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
