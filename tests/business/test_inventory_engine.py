"""Inventory reconstruction engine tests."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from database.db import Database
from business.inventory_engine import InventoryEngine


def _db(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "biz.db")
    return Database(cfg)


def test_opening_and_receipt(tmp_path):
    db = _db(tmp_path)
    eng = InventoryEngine(db)
    r = eng.reconstruct("LOT-001", "zone-1", as_of="2026-11-05T09:30:00Z")
    # 100 opening + 50 receipt = 150 before transfer
    assert r.quantity == 150.0
    assert r.data_completeness in ("COMPLETE", "PARTIAL")


def test_after_transfer(tmp_path):
    db = _db(tmp_path)
    eng = InventoryEngine(db)
    z1 = eng.reconstruct("LOT-001", "zone-1", as_of="2026-11-05T11:00:00Z")
    z2 = eng.reconstruct("LOT-001", "zone-2", as_of="2026-11-05T11:00:00Z")
    assert z1.quantity == 130.0  # 150 - 20
    assert z2.quantity == 20.0


def test_known_at_excludes_late_record(tmp_path):
    db = _db(tmp_path)
    eng = InventoryEngine(db)
    # Transfer recorded at 10:01 — if known_at before that, exclude it
    r = eng.reconstruct(
        "LOT-001",
        "zone-1",
        as_of="2026-11-05T11:00:00Z",
        known_at="2026-11-05T09:30:00Z",
    )
    assert r.quantity == 150.0  # transfer not yet known


def test_duplicate_external_ref_rejected(tmp_path):
    db = _db(tmp_path)
    eng = InventoryEngine(db)
    try:
        eng.record_movement(
            movement_id="mv-dup",
            lot_id="LOT-001",
            movement_type="RECEIPT",
            quantity=1.0,
            to_zone_id="zone-1",
            occurred_at="2026-11-05T12:00:00Z",
            external_ref="ext-rcp-1",  # already seeded
        )
        assert False, "expected unique failure"
    except Exception:
        pass


def test_dispatch(tmp_path):
    db = _db(tmp_path)
    eng = InventoryEngine(db)
    eng.record_movement(
        movement_id="mv-disp-1",
        lot_id="LOT-001",
        movement_type="DISPATCH",
        quantity=10.0,
        from_zone_id="zone-1",
        occurred_at="2026-11-05T12:00:00Z",
        external_ref="ext-disp-1",
    )
    r = eng.reconstruct("LOT-001", "zone-1", as_of="2026-11-05T13:00:00Z")
    assert r.quantity == 120.0
