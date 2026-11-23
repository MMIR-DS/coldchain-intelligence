from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from database.db import Database
from business.excursion_correlation import ExcursionCorrelationService
from business.impact_engine import BusinessImpactEngine


def test_exposure_and_expected_loss(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "imp.db")
    db = Database(cfg)
    corr = ExcursionCorrelationService(db)
    corr.ensure_excursion(
        excursion_id="exc-1",
        zone_id="zone-1",
        started_at="2026-11-05T09:30:00Z",
        ended_at="2026-11-05T10:30:00Z",
        severity="high",
    )
    exposures = corr.correlate("exc-1", lot_ids=["LOT-001"])
    assert exposures
    assert exposures[0]["quantity_exposed"] > 0

    impact = BusinessImpactEngine(db)
    ev = impact.record_exposure_value(
        excursion_id="exc-1",
        lot_id="LOT-001",
        quantity=exposures[0]["quantity_exposed"],
        as_of="2026-11-05T10:00:00Z",
    )
    assert ev["evidence_class"] == "OBSERVED"
    assert ev["amount_minor"] > 0
    el = impact.record_expected_loss(
        excursion_id="exc-1",
        lot_id="LOT-001",
        exposure_amount_minor=ev["amount_minor"],
    )
    assert el["evidence_class"] == "ESTIMATED"

    # Idempotent re-run
    impact.record_exposure_value(
        excursion_id="exc-1",
        lot_id="LOT-001",
        quantity=exposures[0]["quantity_exposed"],
        as_of="2026-11-05T10:00:00Z",
    )
    rows = db.query(
        "SELECT COUNT(*) AS c FROM business_impact_records WHERE impact_type='EXPOSURE_VALUE'"
    )
    assert int(rows[0]["c"]) == 1
