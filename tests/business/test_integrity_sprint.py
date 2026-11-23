from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from database.db import Database
from business import BusinessImpactEngine, InventoryEngine, ExcursionCorrelationService
from alarm_engine.engine import AlarmEngine
from datetime import datetime, timezone, timedelta


def _db(tmp, name="is"):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp / f"{name}.db")
    cfg.demo_mode = True
    return cfg, Database(cfg)


def test_update_rejects_negative_qty(tmp_path):
    _, db = _db(tmp_path, "u1")
    path = str(tmp_path / "u1.db")
    conn = sqlite3.connect(path)
    try:
        row = conn.execute(
            "SELECT movement_id FROM inventory_movements "
            "WHERE movement_id LIKE 'mv-%' ORDER BY movement_id LIMIT 1"
        ).fetchone()
        assert row
        conn.execute(
            "UPDATE inventory_movements SET quantity = -10 WHERE movement_id=?",
            (row[0],),
        )
        conn.commit()
        assert False, "should abort"
    except sqlite3.IntegrityError:
        pass
    finally:
        conn.close()


def test_update_rejects_unit_change_to_pieces(tmp_path):
    _, db = _db(tmp_path, "u2")
    conn = sqlite3.connect(str(tmp_path / "u2.db"))
    try:
        row = conn.execute(
            "SELECT movement_id FROM inventory_movements LIMIT 1"
        ).fetchone()
        assert row
        conn.execute(
            "UPDATE inventory_movements SET unit='pieces' WHERE movement_id=?",
            (row[0],),
        )
        conn.commit()
        assert False, "should abort"
    except sqlite3.IntegrityError:
        pass
    finally:
        conn.close()


def test_update_rejects_cost_eur(tmp_path):
    _, db = _db(tmp_path, "u3")
    conn = sqlite3.connect(str(tmp_path / "u3.db"))
    try:
        conn.execute(
            "UPDATE product_cost_history SET currency='EUR' WHERE product_id='prod-dairy-1'"
        )
        conn.commit()
        assert False
    except sqlite3.IntegrityError:
        pass
    finally:
        conn.close()


def test_update_rejects_energy_eur(tmp_path):
    _, db = _db(tmp_path, "u4")
    from business import EnergyAnalytics
    EnergyAnalytics(db).record(
        site_id="site-1",
        period_start="2026-11-01T00:00:00Z",
        period_end="2026-11-02T00:00:00Z",
        kwh=1.0,
        cost_minor=10,
        source="synthetic",
    )
    conn = sqlite3.connect(str(tmp_path / "u4.db"))
    try:
        conn.execute("UPDATE energy_records SET currency='EUR'")
        conn.commit()
        assert False
    except sqlite3.IntegrityError:
        pass
    finally:
        conn.close()


def test_update_rejects_site_eur(tmp_path):
    _, db = _db(tmp_path, "u5")
    conn = sqlite3.connect(str(tmp_path / "u5.db"))
    try:
        conn.execute("UPDATE sites SET currency='EUR' WHERE site_id='site-1'")
        conn.commit()
        assert False
    except sqlite3.IntegrityError:
        pass
    finally:
        conn.close()


def test_alarm_commit_before_bridge_order(tmp_path):
    """Activation persists alarm even if we only inspect after full path."""
    cfg, db = _db(tmp_path, "al")
    eng = AlarmEngine(cfg, db)
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0 + timedelta(seconds=70))
    st = db.query(
        "SELECT state FROM alarm_state WHERE alarm_key='zone1-sensor-a:high_temperature'"
    )
    assert st and st[0]["state"] == "active"
    links = db.query("SELECT * FROM excursion_alarm_links WHERE active=1")
    assert len(links) >= 1


def test_unique_exposure_exact_single_event(tmp_path):
    """LOT-001 seed opening 150 kg in zone-1; one 1h excursion → unique qty 150, qty-time 150."""
    _, db = _db(tmp_path, "ex1")
    corr = ExcursionCorrelationService(db)
    impact = BusinessImpactEngine(db)
    corr.ensure_excursion(
        excursion_id="exc-one",
        zone_id="zone-1",
        started_at="2026-11-05T09:00:00Z",
        ended_at="2026-11-05T10:00:00Z",
    )
    exp = corr.correlate("exc-one", lot_ids=["LOT-001"])[0]
    impact.record_exposure_value(
        excursion_id="exc-one",
        lot_id="LOT-001",
        quantity=exp["quantity_exposed"],
        as_of="2026-11-05T09:00:00Z",
    )
    u = impact.unique_lot_exposure_value("LOT-001", as_of="2026-11-05T10:00:00Z")
    assert u["status"] == "COMPUTED"
    assert abs(u["unique_physical_quantity"] - 150.0) < 1e-6
    assert u["unique_exposure_value_minor"] == 150 * 250
    assert abs(u["quantity_time"] - 150.0) < 1e-6


def test_unique_exposure_overlap_same_lot(tmp_path):
    _, db = _db(tmp_path, "ex2")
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
    u = impact.unique_lot_exposure_value("LOT-001", as_of="2026-11-05T10:30:00Z")
    assert u["status"] == "COMPUTED"
    assert abs(u["unique_physical_quantity"] - 150.0) < 1e-6
    # Seed: 100 OPENING + 50 RECEIPT@09:00 → 150 until TRANSFER@10:00 removes 20 from zone-1
    # qty-time = 150*1.0 + 130*0.5 = 215 kg·h
    assert abs(u["quantity_time"] - 215.0) < 1e-6
    assert u["gross_exposure_value_minor"] == 2 * 150 * 250
