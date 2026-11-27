from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from database.db import Database
from business import (
    InventoryEngine,
    DispositionService,
    BusinessImpactEngine,
    EnergyAnalytics,
)


def _db(tmp, currency="USD"):
    cfg = AppConfig()
    cfg.base_currency = currency
    cfg.sqlite_db_path = str(tmp / f"{currency}.db")
    return cfg, Database(cfg)


def test_reject_incompatible_unit(tmp_path):
    _, db = _db(tmp_path)
    eng = InventoryEngine(db)
    with pytest.raises(ValueError, match="incompatible"):
        eng.record_movement(
            movement_id="mv-u",
            lot_id="LOT-001",
            movement_type="RECEIPT",
            quantity=1,
            unit="pieces",
            to_zone_id="zone-1",
            occurred_at="2026-11-05T12:00:00Z",
            external_ref="u1",
        )


def test_reject_zero_quantity(tmp_path):
    _, db = _db(tmp_path)
    with pytest.raises(ValueError, match="positive"):
        InventoryEngine(db).record_movement(
            movement_id="mv-z",
            lot_id="LOT-001",
            movement_type="RECEIPT",
            quantity=0,
            to_zone_id="zone-1",
            occurred_at="2026-11-05T12:00:00Z",
            external_ref="z1",
        )


def test_negative_reconstruct_is_invalid(tmp_path):
    _, db = _db(tmp_path)
    eng = InventoryEngine(db)
    eng.record_movement(
        movement_id="mv-over",
        lot_id="LOT-001",
        movement_type="DISPATCH",
        quantity=500,
        from_zone_id="zone-1",
        occurred_at="2026-11-05T12:00:00Z",
        external_ref="over1",
    )
    r = eng.reconstruct("LOT-001", "zone-1", as_of="2026-11-05T13:00:00Z")
    assert r.data_completeness == "INVALID"
    assert r.quantity < 0
    assert not r.is_financially_usable()


def test_currency_usd_only(tmp_path):
    cfg, db = _db(tmp_path / "u", "USD")
    assert cfg.base_currency == "USD"
    impact = BusinessImpactEngine(db, base_currency="USD")
    assert impact.base_currency == "USD"
    with pytest.raises(ValueError):
        BusinessImpactEngine(db, base_currency="EUR")
    with pytest.raises(ValueError, match="fixed to USD"):
        DispositionService(db, base_currency="EUR")


def test_energy_currency_conflict(tmp_path):
    _, db = _db(tmp_path, "USD")
    en = EnergyAnalytics(db, base_currency="USD")
    with pytest.raises(ValueError, match="conflicts"):
        en.record(
            site_id="site-1",
            period_start="2026-11-01T00:00:00Z",
            period_end="2026-11-02T00:00:00Z",
            kwh=1,
            cost_minor=1,
            currency="EUR",
            source="synthetic",
        )


def test_disposition_rejects_overstock(tmp_path):
    _, db = _db(tmp_path)
    with pytest.raises(ValueError):
        DispositionService(db).record(
            lot_id="LOT-001",
            quantity=9999,
            decision_type="dispose",
            decided_at="2026-11-05T12:00:00Z",
        )


def test_disposition_writeoff_atomic(tmp_path):
    _, db = _db(tmp_path)
    d = DispositionService(db).record(
        lot_id="LOT-001",
        quantity=2,
        decision_type="dispose",
        decided_at="2026-11-05T12:00:00Z",
        zone_id="zone-1",
    )
    assert d["write_off_movements"]
    assert db.query("SELECT COUNT(*) AS c FROM inventory_movements WHERE movement_id LIKE 'wo-%'")[0]["c"] >= 1
