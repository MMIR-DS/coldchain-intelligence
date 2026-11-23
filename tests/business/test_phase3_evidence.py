from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from database.db import Database
from business import DispositionService, BusinessImpactEngine, BusinessKPIService, ExcursionCorrelationService


def _db(tmp):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp / "p3.db")
    return Database(cfg)


def test_actual_loss_requires_verification(tmp_path):
    db = _db(tmp_path)
    ExcursionCorrelationService(db).ensure_excursion(
        excursion_id="exc-p3", zone_id="zone-1",
        started_at="2026-11-05T09:00:00Z", ended_at="2026-11-05T10:00:00Z",
    )
    d = DispositionService(db).record(
        lot_id="LOT-001", quantity=2, decision_type="dispose",
        excursion_id="exc-p3", decided_at="2026-11-05T12:00:00Z", zone_id="zone-1",
    )
    impact = BusinessImpactEngine(db)
    with pytest.raises(ValueError, match="verification"):
        impact.record_actual_loss_from_disposition(disposition_id=d["disposition_id"])
    impact.verify_disposition_loss(
        disposition_id=d["disposition_id"], verified_by="finance", method="finance"
    )
    actual = impact.record_actual_loss_from_disposition(disposition_id=d["disposition_id"])
    assert actual["evidence_class"] == "OBSERVED"
    assert actual["amount_minor"] == 500


def test_avoided_loss_is_counterfactual(tmp_path):
    db = _db(tmp_path)
    impact = BusinessImpactEngine(db)
    with pytest.raises(ValueError):
        impact.record_avoided_loss(
            excursion_id="e", lot_id="LOT-001", amount_minor=100,
            baseline="", assumptions={},
        )
    ExcursionCorrelationService(db).ensure_excursion(
        excursion_id="e1", zone_id="zone-1",
        started_at="2026-11-05T09:00:00Z", ended_at="2026-11-05T10:00:00Z",
    )
    r = impact.record_avoided_loss(
        excursion_id="e1",
        lot_id="LOT-001",
        amount_minor=1000,
        baseline="no-alert scenario would lose 4kg",
        assumptions={"probability": 0.5, "not_from_alarm_alone": True},
    )
    assert r["evidence_class"] == "COUNTERFACTUAL"


def test_roi_incomplete_without_inputs(tmp_path):
    db = _db(tmp_path)
    r = BusinessKPIService(db).simple_roi_placeholder()
    assert r["status"] == "INCOMPLETE"
    assert r["validated"] is False
    assert "missing_inputs" in r


def test_quarantine_still_not_actual_loss(tmp_path):
    db = _db(tmp_path)
    q = DispositionService(db).record(
        lot_id="LOT-001", quantity=1, decision_type="quarantine",
        decided_at="2026-11-05T12:00:00Z", zone_id="zone-1",
    )
    with pytest.raises(ValueError):
        BusinessImpactEngine(db).record_actual_loss_from_disposition(
            disposition_id=q["disposition_id"], require_verification=False
        )
