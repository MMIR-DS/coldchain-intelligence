from __future__ import annotations

import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from database.db import Database
from business import (
    InventoryEngine,
    ExcursionCorrelationService,
    DispositionService,
    AlarmExcursionBridge,
)


def test_cold_side_product_rule_breach(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "cold.db")
    cfg.demo_mode = True
    db = Database(cfg)
    for i, temp in enumerate([-10.0, -1.0]):
        lid = f"cold-{i}"
        ts = f"2026-11-05T09:{10 + i:02d}:00Z"
        its = f"2026-11-05T09:{10 + i:02d}:01Z"
        db.execute(
            """
            INSERT INTO sensor_readings_raw
            (msg_id, logical_identity, device_id, zone_id, event_timestamp, ingestion_timestamp,
             temperature, quality_status, payload_json, boot_epoch, sequence_number)
            VALUES (?, ?, 'zone1-sensor-a', 'zone-1', ?, ?, ?, 'OK', '{}', 1, ?)
            """,
            (f"msg-{lid}", lid, ts, its, temp, i + 1),
        )
        db.execute(
            """
            INSERT INTO sensor_readings_validated
            (logical_identity, device_id, zone_id, event_timestamp, ingestion_timestamp,
             temperature, quality_status)
            VALUES (?, 'zone1-sensor-a', 'zone-1', ?, ?, ?, 'OK')
            """,
            (lid, ts, its, temp),
        )
    corr = ExcursionCorrelationService(db)
    corr.ensure_excursion(
        excursion_id="exc-cold",
        zone_id="zone-1",
        started_at="2026-11-05T09:00:00Z",
        ended_at="2026-11-05T10:00:00Z",
    )
    exp = corr.correlate("exc-cold", lot_ids=["LOT-001"])[0]
    assert exp.get("measured_min_temp_c") == -10.0
    assert exp.get("product_rule_breach") is True


def test_exposure_automation_failure_is_recorded(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "fail.db")
    cfg.demo_mode = True
    db = Database(cfg)
    b = AlarmExcursionBridge(db)
    eid = b.on_alarm_activated(
        alarm_key="zone1-sensor-a:high_temperature",
        zone_id="zone-1",
        event_ts="2026-11-05T09:00:00Z",
    )
    db.execute("ALTER TABLE product_lots RENAME TO product_lots_broken")
    b.on_alarm_cleared(
        zone_id="zone-1",
        event_ts="2026-11-05T10:00:00Z",
        alarm_key="zone1-sensor-a:high_temperature",
    )
    fails = db.query(
        "SELECT * FROM business_automation_failures WHERE excursion_id=?", (eid,)
    )
    assert len(fails) >= 1
    assert fails[0]["stage"] == "exposure_on_close"
    closed = db.query(
        "SELECT status FROM excursion_events WHERE excursion_id=?", (eid,)
    )
    assert closed[0]["status"] == "closed"


def test_demo_mode_off_skips_seed(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "noseed.db")
    cfg.demo_mode = False
    db = Database(cfg)
    lots = db.query("SELECT * FROM product_lots")
    assert len(lots) == 0


def test_disposition_concurrent_over_dispose(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "conc.db")
    cfg.demo_mode = True
    db = Database(cfg)
    svc = DispositionService(db)
    errors = []
    ok = []

    def dispose_100(tag):
        try:
            r = svc.record(
                lot_id="LOT-001",
                quantity=100,
                decision_type="dispose",
                decided_at="2026-11-05T12:00:00Z",
                zone_id="zone-1",
                disposition_id=f"disp-conc-{tag}",
            )
            ok.append(r)
        except Exception as e:
            errors.append(e)

    t1 = threading.Thread(target=dispose_100, args=("a",))
    t2 = threading.Thread(target=dispose_100, args=("b",))
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    inv = InventoryEngine(db).reconstruct(
        "LOT-001", "zone-1", as_of="2026-11-05T13:00:00Z"
    )
    assert inv.quantity >= -1e-6 or len(errors) >= 1
    assert len(ok) <= 1 or inv.quantity >= 0
