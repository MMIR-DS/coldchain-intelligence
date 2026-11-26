from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from database.db import Database
from business import (
    DispositionService,
    ResponseService,
    EnergyAnalytics,
    BusinessImpactEngine,
    ExcursionCorrelationService,
    BusinessKPIService,
)


def _db(tmp):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp / "d.db")
    return Database(cfg)


def test_quarantine_is_not_actual_loss(tmp_path):
    db = _db(tmp_path)
    d = DispositionService(db)
    q = d.record(lot_id="LOT-001", quantity=3, decision_type="quarantine")
    assert q["is_loss"] is False
    try:
        BusinessImpactEngine(db).record_actual_loss_from_disposition(
            disposition_id=q["disposition_id"]
        )
        assert False, "quarantine must not create actual loss"
    except ValueError:
        pass


def test_dispose_creates_actual_loss(tmp_path):
    db = _db(tmp_path)
    corr = ExcursionCorrelationService(db)
    corr.ensure_excursion(
        excursion_id="exc-x",
        zone_id="zone-1",
        started_at="2026-11-05T09:00:00Z",
        ended_at="2026-11-05T10:00:00Z",
    )
    d = DispositionService(db).record(
        lot_id="LOT-001",
        quantity=2,
        decision_type="dispose",
        excursion_id="exc-x",
        decided_at="2026-11-05T12:00:00Z",
    )
    impact = BusinessImpactEngine(db)
    impact.verify_disposition_loss(
        disposition_id=d["disposition_id"], verified_by="finance"
    )
    actual = impact.record_actual_loss_from_disposition(
        disposition_id=d["disposition_id"]
    )
    assert actual["evidence_class"] == "OBSERVED"
    assert actual["amount_minor"] == 2 * 250  # $2.50/kg * 2kg = 500 cents


def test_response_mtta(tmp_path):
    db = _db(tmp_path)
    ExcursionCorrelationService(db).ensure_excursion(
        excursion_id="exc-r",
        zone_id="zone-1",
        started_at="2026-11-05T10:00:00Z",
        ended_at="2026-11-05T11:00:00Z",
    )
    rs = ResponseService(db)
    rs.record(excursion_id="exc-r", action_type="acknowledge", occurred_at="2026-11-05T10:05:00Z")
    m = rs.metrics_for_excursion("exc-r")
    assert m["mean_time_to_acknowledge_s"] == 300.0


def test_energy_synthetic_flag(tmp_path):
    db = _db(tmp_path)
    en = EnergyAnalytics(db)
    en.record(
        site_id="site-1",
        period_start="2026-11-01T00:00:00Z",
        period_end="2026-11-02T00:00:00Z",
        kwh=10,
        cost_minor=100,
        source="synthetic",
    )
    s = en.summary("site-1")
    assert s["synthetic"]["record_count"] == 1
    assert "infer" in s["limitation"].lower() or "temperature" in s["limitation"].lower()


def test_kpi_and_roi_placeholder(tmp_path):
    db = _db(tmp_path)
    kpi = BusinessKPIService(db)
    incomplete = kpi.simple_roi_placeholder()
    assert incomplete["status"] == "INCOMPLETE"
    r = kpi.simple_roi_placeholder(
        avoided_loss_minor=0,
        energy_savings_minor=0,
        labor_savings_minor=0,
        investment_minor=1000,
        operating_cost_minor=100,
    )
    assert r["net_benefit_minor"] == -100
    assert r["roi_percent"] == -10.0
    assert r["validated"] is False
