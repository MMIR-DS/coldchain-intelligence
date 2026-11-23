from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from database.db import Database
from business import InventoryEngine, ExcursionCorrelationService, BusinessImpactEngine


def test_two_lots_one_excursion_separate_impact_rows(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "ml.db")
    db = Database(cfg)
    db.execute(
        """
        INSERT OR IGNORE INTO product_lots (lot_id, product_id, site_id, opened_at, status)
        VALUES ('LOT-002', 'prod-dairy-1', 'site-1', '2026-11-05T08:00:00Z', 'open')
        """
    )
    InventoryEngine(db).record_movement(
        movement_id="mv-l2",
        lot_id="LOT-002",
        movement_type="OPENING",
        quantity=40,
        to_zone_id="zone-1",
        occurred_at="2026-11-05T08:30:00Z",
        external_ref="ext-l2",
    )
    corr = ExcursionCorrelationService(db)
    corr.ensure_excursion(
        excursion_id="exc-ml",
        zone_id="zone-1",
        started_at="2026-11-05T09:00:00Z",
        ended_at="2026-11-05T10:00:00Z",
    )
    exp = corr.correlate("exc-ml", lot_ids=["LOT-001", "LOT-002"])
    assert len(exp) == 2
    impact = BusinessImpactEngine(db)
    for e in exp:
        impact.record_exposure_value(
            excursion_id="exc-ml",
            lot_id=e["lot_id"],
            quantity=e["quantity_exposed"],
            as_of="2026-11-05T09:30:00Z",
        )
    rows = db.query(
        "SELECT COUNT(*) AS c FROM business_impact_records WHERE excursion_id='exc-ml'"
    )
    assert int(rows[0]["c"]) == 2
