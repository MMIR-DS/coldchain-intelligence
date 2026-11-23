from __future__ import annotations

import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from database.db import Database
from alarm_engine.engine import AlarmEngine
from alarm_engine.lifecycle_outbox import LifecycleOutboxProcessor
from business.alarm_excursion_bridge import AlarmExcursionBridge


def _fresh(tmp, name):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp / f"{name}.db")
    cfg.demo_mode = True
    db = Database(cfg)
    eng = AlarmEngine(cfg, db)
    return cfg, db, eng


def test_activation_commits_outbox_with_alarm(tmp_path):
    cfg, db, eng = _fresh(tmp_path, "a1")
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0 + timedelta(seconds=70))
    st = db.query(
        "SELECT state FROM alarm_state WHERE alarm_key='zone1-sensor-a:high_temperature'"
    )
    assert st[0]["state"] == "active"
    ob = db.query(
        "SELECT * FROM alarm_lifecycle_outbox WHERE alarm_key='zone1-sensor-a:high_temperature'"
    )
    assert len(ob) >= 1
    assert any(r["event_type"] == "activated" for r in ob)
    # drain already ran; association should exist
    links = db.query(
        "SELECT * FROM excursion_alarm_links WHERE alarm_key='zone1-sensor-a:high_temperature' AND active=1"
    )
    assert len(links) >= 1


def test_restart_recovers_pending_outbox(tmp_path):
    cfg, db, eng = _fresh(tmp_path, "r1")
    path = cfg.sqlite_db_path
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0 + timedelta(seconds=70))
    # Force a PENDING event (simulate after-commit before process)
    db.execute(
        """
        UPDATE alarm_lifecycle_outbox SET status='PENDING', processed_at=NULL
        WHERE alarm_key='zone1-sensor-a:high_temperature' AND event_type='activated'
        """
    )
    # Remove links to simulate incomplete bridge
    db.execute("DELETE FROM excursion_alarm_links")
    db.execute("DELETE FROM excursion_events")
    # Genuine restart: new objects, same DB
    del eng, db
    cfg2 = AppConfig()
    cfg2.sqlite_db_path = path
    cfg2.demo_mode = True
    db2 = Database(cfg2)
    eng2 = AlarmEngine(cfg2, db2)
    eng2.recover_state()
    links = db2.query(
        "SELECT * FROM excursion_alarm_links WHERE alarm_key='zone1-sensor-a:high_temperature' AND active=1"
    )
    assert len(links) >= 1
    st = db2.query(
        "SELECT state FROM alarm_state WHERE alarm_key='zone1-sensor-a:high_temperature'"
    )
    assert st[0]["state"] == "active"


def test_idempotent_activation_five_times(tmp_path):
    cfg, db, eng = _fresh(tmp_path, "id")
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0 + timedelta(seconds=70))
    proc = LifecycleOutboxProcessor(db, eng.excursion_bridge)
    for _ in range(5):
        # reset pending same idempotency — insert would ignore; reprocess PROCESSED is no-op
        proc.process_pending()
    n_exc = int(db.query("SELECT COUNT(*) AS c FROM excursion_events")[0]["c"])
    n_link = int(
        db.query(
            "SELECT COUNT(*) AS c FROM excursion_alarm_links WHERE alarm_key='zone1-sensor-a:high_temperature' AND active=1"
        )[0]["c"]
    )
    assert n_exc == 1
    assert n_link == 1


def test_two_alarms_clear_one_keeps_open(tmp_path):
    cfg, db, eng = _fresh(tmp_path, "m2")
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    for dev, off in [("zone1-sensor-a", 0), ("zone1-sensor-b", 80)]:
        eng.evaluate_reading(dev, "zone-1", -5.0, t0 + timedelta(seconds=off))
        eng.evaluate_reading(dev, "zone-1", -5.0, t0 + timedelta(seconds=off + 70))
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -22.0, t0 + timedelta(seconds=200))
    open_n = int(
        db.query("SELECT COUNT(*) AS c FROM excursion_events WHERE status='open'")[0]["c"]
    )
    assert open_n >= 1
    eng.evaluate_reading("zone1-sensor-b", "zone-1", -22.0, t0 + timedelta(seconds=250))
    open_n2 = int(
        db.query("SELECT COUNT(*) AS c FROM excursion_events WHERE status='open'")[0]["c"]
    )
    assert open_n2 == 0


def test_reconcile_missing_association(tmp_path):
    cfg, db, eng = _fresh(tmp_path, "rm")
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0 + timedelta(seconds=70))
    db.execute("DELETE FROM excursion_alarm_links")
    db.execute("DELETE FROM excursion_events")
    n = LifecycleOutboxProcessor(db, eng.excursion_bridge).reconcile_missing_associations()
    assert n >= 1
    links = db.query(
        "SELECT * FROM excursion_alarm_links WHERE alarm_key='zone1-sensor-a:high_temperature' AND active=1"
    )
    assert len(links) >= 1
