from __future__ import annotations

import sys
from pathlib import Path

import pytest
from datetime import datetime, timezone, timedelta

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from database.db import Database
from business import InventoryEngine, BusinessImpactEngine, AlarmExcursionBridge
from alarm_engine.engine import AlarmEngine


def _db(tmp, name="p1a"):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp / f"{name}.db")
    cfg.demo_mode = True
    return cfg, Database(cfg)


def test_unit_cost_ignores_eur_rows(tmp_path):
    _, db = _db(tmp_path, "cost")
    impact = BusinessImpactEngine(db)
    # Trigger blocks EUR cost master rows at DB boundary
    with pytest.raises(Exception):
        db.execute(
            """
            INSERT INTO product_cost_history
            (product_id, unit_cost_minor, currency, valid_from, valid_to)
            VALUES ('prod-dairy-1', 999, 'EUR', '2026-06-01T00:00:00Z', NULL)
            """
        )
    cost = impact.unit_cost_minor("prod-dairy-1", "2026-11-05T12:00:00Z")
    assert cost == 250


def test_reconstruct_mixed_units_invalid(tmp_path):
    _, db = _db(tmp_path, "mix")
    # Bypass service API via raw SQL; trigger may reject unit mismatch
    import sqlite3
    path = str(tmp_path / "mix.db")
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            """
            INSERT INTO inventory_movements
            (movement_id, lot_id, movement_type, quantity, unit, to_zone_id,
             occurred_at, recorded_at, external_ref)
            VALUES ('mv-mix', 'LOT-001', 'RECEIPT', 10, 'pieces', 'zone-1',
                    '2026-11-05T09:00:00Z', '2026-11-05T09:00:00Z', 'mix1')
            """
        )
        conn.commit()
        accepted = True
    except sqlite3.IntegrityError:
        accepted = False
    finally:
        conn.close()
    if accepted:
        inv = InventoryEngine(db).reconstruct(
            "LOT-001", "zone-1", as_of="2026-11-05T12:00:00Z"
        )
        assert inv.data_completeness == "INVALID" or not inv.is_financially_usable()
    else:
        # DB trigger rejected mixed unit — also correct
        assert accepted is False


def test_orphan_reconcile_closes_inactive_links(tmp_path):
    cfg, db = _db(tmp_path, "orph")
    b = AlarmExcursionBridge(db)
    eid = b.on_alarm_activated(
        alarm_key="zone1-sensor-a:high_temperature",
        zone_id="zone-1",
        event_ts="2026-11-05T09:00:00Z",
    )
    # Simulate crash: deactivate links without closing excursion
    db.execute(
        "UPDATE excursion_alarm_links SET active=0 WHERE excursion_id=?", (eid,)
    )
    n = b.reconcile_orphan_excursions(event_ts="2026-11-05T11:00:00Z")
    assert n >= 1
    st = db.query(
        "SELECT status FROM excursion_events WHERE excursion_id=?", (eid,)
    )[0]["status"]
    assert st == "closed"
    # recover_state also invokes reconcile
    eng = AlarmEngine(cfg, db)
    eng.recover_state()


def test_postgres_has_execute_method():
    from pathlib import Path
    src = (ROOT / "database" / "postgres_db.py").read_text()
    assert "def execute(" in src
    assert "def _pg_sql(" in src
    assert "%s" in src


def test_orphan_reconciliation_preserves_excursion_while_alarm_active(tmp_path):
    cfg, db = _db(tmp_path, "active-orphan")
    eng = AlarmEngine(cfg, db)
    t0 = datetime(2026, 11, 5, 9, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0 + timedelta(seconds=70))
    bridge = eng.excursion_bridge
    assert bridge is not None
    eid = db.query("SELECT excursion_id FROM excursion_events WHERE status='open'")[0]["excursion_id"]
    db.execute("UPDATE excursion_alarm_links SET active=0 WHERE excursion_id=?", (eid,))
    assert bridge.reconcile_orphan_excursions(event_ts="2026-11-05T11:00:00Z") == 0
    status = db.query("SELECT status FROM excursion_events WHERE excursion_id=?", (eid,))[0]["status"]
    assert status == "open"
