from __future__ import annotations

import sys
import subprocess
import threading
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from database.db import Database
from alarm_engine.engine import AlarmEngine
from alarm_engine.lifecycle_outbox import LifecycleOutboxProcessor
from business.alarm_excursion_bridge import AlarmExcursionBridge


def _fresh(tmp, name, lease_s=60):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp / f"{name}.db")
    cfg.demo_mode = True
    db = Database(cfg)
    eng = AlarmEngine(cfg, db)
    return cfg, db, eng


def test_expired_processing_claim_recovered(tmp_path):
    cfg, db, eng = _fresh(tmp_path, "lease")
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0 + timedelta(seconds=70))
    # Force PROCESSING with old claimed_at
    old = (t0 - timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    db.execute(
        """
        UPDATE alarm_lifecycle_outbox
        SET status='PROCESSING', claimed_at=?, processed_at=NULL
        WHERE event_type='activated' AND alarm_key='zone1-sensor-a:high_temperature'
        """,
        (old,),
    )
    db.execute("DELETE FROM excursion_alarm_links")
    db.execute("DELETE FROM excursion_events")
    # Fixed clock slightly after lease
    now = t0
    proc = LifecycleOutboxProcessor(
        db, eng.excursion_bridge, now_fn=lambda: now, lease_seconds=30
    )
    n = proc.recover_expired_claims()
    assert n >= 1
    row = db.query(
        "SELECT status FROM alarm_lifecycle_outbox WHERE event_type='activated' LIMIT 1"
    )[0]
    assert row["status"] == "RETRYABLE_FAILED"
    # process recovers association
    proc.process_pending()
    links = db.query(
        "SELECT * FROM excursion_alarm_links WHERE alarm_key='zone1-sensor-a:high_temperature' AND active=1"
    )
    assert len(links) >= 1


def test_recovery_does_not_overwrite_newer_claim(tmp_path):
    _, db, eng = _fresh(tmp_path, "recover-race")
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0 + timedelta(seconds=70))
    event = db.query(
        "SELECT event_id FROM alarm_lifecycle_outbox WHERE event_type='activated' LIMIT 1"
    )[0]
    db.execute(
        """
        UPDATE alarm_lifecycle_outbox
        SET status='PROCESSING', claimed_at=?, claim_token=?
        WHERE event_id=?
        """,
        ("2000-01-01T00:00:00Z", "old-owner", event["event_id"]),
    )

    class ClaimRenewingDatabase:
        renewed = False

        def query(self, sql, params=()):
            rows = db.query(sql, params)
            if "SELECT event_id, claim_token" in sql and not self.renewed:
                self.renewed = True
                db.execute(
                    """
                    UPDATE alarm_lifecycle_outbox
                    SET claimed_at=?, claim_token=?
                    WHERE event_id=?
                    """,
                    ("2026-11-05T10:00:00Z", "new-owner", event["event_id"]),
                )
            return rows

        def connection(self):
            return db.connection()

    now = datetime(2026, 11, 5, 10, 1, 0, tzinfo=timezone.utc)
    proc = LifecycleOutboxProcessor(
        ClaimRenewingDatabase(), eng.excursion_bridge,
        now_fn=lambda: now, lease_seconds=30,
    )
    assert proc.recover_expired_claims() == 0
    status = db.query(
        "SELECT status, claim_token FROM alarm_lifecycle_outbox WHERE event_id=?",
        (event["event_id"],),
    )[0]
    assert status["status"] == "PROCESSING"
    assert status["claim_token"] == "new-owner"


def test_reconcile_uses_activated_at_not_last_event(tmp_path):
    cfg, db, eng = _fresh(tmp_path, "ts")
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0 + timedelta(seconds=70))
    # Simulate later sensor event updating last_event_ts
    later = "2026-11-05T10:30:00Z"
    db.execute(
        """
        UPDATE alarm_state SET last_event_ts=?
        WHERE alarm_key='zone1-sensor-a:high_temperature'
        """,
        (later,),
    )
    db.execute(
        """
        UPDATE alarm_state SET activated_at='2026-11-05T10:00:00Z'
        WHERE alarm_key='zone1-sensor-a:high_temperature'
        """
    )
    db.execute("DELETE FROM excursion_alarm_links")
    db.execute("DELETE FROM excursion_events")
    proc = LifecycleOutboxProcessor(db, eng.excursion_bridge)
    n = proc.reconcile_missing_associations()
    assert n >= 1
    exc = db.query("SELECT started_at FROM excursion_events")[0]
    assert str(exc["started_at"]).startswith("2026-11-05T10:00")


def test_payload_conflict_raises(tmp_path):
    cfg, db, eng = _fresh(tmp_path, "conf")
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0 + timedelta(seconds=70))
    # Same idempotency key would be alarm_key|activated|event_ts from second evaluate
    # Force conflict by inserting with same key different zone via commit path is hard;
    # call commit_alarm_transition with conflicting zone after outbox exists
    rows = db.query(
        "SELECT * FROM alarm_lifecycle_outbox WHERE event_type='activated' LIMIT 1"
    )
    assert rows
    idem = rows[0]["idempotency_key"]
    # Direct SQL of matching key is blocked by UNIQUE; application path:
    with pytest.raises(ValueError, match="conflict"):
        db.commit_alarm_transition(
            alarm_key="zone1-sensor-a:high_temperature",
            device_id="zone1-sensor-a",
            zone_id="zone-2",  # different zone
            condition="high_temperature",
            state="active",
            event_type="activated",
            value=-5.0,
            threshold_version=1,
            severity="high",
            event_timestamp=rows[0]["occurred_at"],  # same ts → same idem key
        )


@pytest.mark.parametrize(
    ("conflicting_field",),
    [("device_id",), ("severity",)],
)
def test_payload_conflict_checks_device_and_severity(tmp_path, conflicting_field):
    _, db, eng = _fresh(tmp_path, f"payload-{conflicting_field}")
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0 + timedelta(seconds=70))
    event = db.query(
        "SELECT * FROM alarm_lifecycle_outbox WHERE event_type='activated' LIMIT 1"
    )[0]
    device_id = event["device_id"]
    severity = event["severity"]
    if conflicting_field == "device_id":
        device_id = "different-device"
    else:
        severity = "different-severity"
    with pytest.raises(ValueError, match="payload conflict"):
        db.commit_alarm_transition(
            alarm_key=event["alarm_key"],
            device_id=device_id,
            zone_id=event["zone_id"],
            condition=event["condition"],
            state="active",
            event_type="activated",
            value=-5.0,
            threshold_version=1,
            severity=severity,
            event_timestamp=event["occurred_at"],
        )


def test_exact_duplicate_is_idempotent(tmp_path):
    cfg, db, eng = _fresh(tmp_path, "dup")
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0 + timedelta(seconds=70))
    rows = db.query(
        "SELECT * FROM alarm_lifecycle_outbox WHERE event_type='activated' LIMIT 1"
    )
    # exact duplicate commit must not raise
    db.commit_alarm_transition(
        alarm_key="zone1-sensor-a:high_temperature",
        device_id="zone1-sensor-a",
        zone_id="zone-1",
        condition="high_temperature",
        state="active",
        event_type="activated",
        value=-5.0,
        threshold_version=1,
        severity=rows[0]["severity"],
        event_timestamp=rows[0]["occurred_at"],
    )
    n = int(db.query("SELECT COUNT(*) AS c FROM alarm_lifecycle_outbox")[0]["c"])
    # should not create extra activated rows for same key
    n_act = int(
        db.query(
            "SELECT COUNT(*) AS c FROM alarm_lifecycle_outbox WHERE event_type='activated' AND alarm_key='zone1-sensor-a:high_temperature'"
        )[0]["c"]
    )
    assert n_act == 1


def test_unlinked_open_with_active_alarm_restored(tmp_path):
    cfg, db, eng = _fresh(tmp_path, "ul")
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0 + timedelta(seconds=70))
    # Break links only
    db.execute("DELETE FROM excursion_alarm_links")
    # Keep excursion open with 0 links
    open_rows = db.query("SELECT * FROM excursion_events WHERE status='open'")
    assert open_rows
    proc = LifecycleOutboxProcessor(db, eng.excursion_bridge)
    classes = proc.classify_unlinked_open_excursions()
    assert any(c["classification"] == "RECOVERABLE_MISSING_LINK" for c in classes)
    stats = proc.reconcile_unlinked_open_excursions()
    assert stats["restored"] >= 1
    links = db.query("SELECT * FROM excursion_alarm_links WHERE active=1")
    assert len(links) >= 1


def test_stale_orphan_closed_only_with_event_time_and_finalizes_exposure(tmp_path):
    cfg, db, eng = _fresh(tmp_path, "st")
    alarm_key = "zone1-sensor-a:high_temperature"
    db.execute(
        """
        INSERT INTO excursion_events
        (excursion_id, zone_id, started_at, ended_at, severity, source_alarm_key, status)
        VALUES ('exc-stale', 'zone-1', '2026-11-05T09:00:00Z', NULL, 'high', ?, 'open')
        """,
        (alarm_key,),
    )
    proc = LifecycleOutboxProcessor(db, eng.excursion_bridge)
    classes = proc.classify_unlinked_open_excursions()
    assert any(c["classification"] == "STALE_ORPHAN" for c in classes)

    # Without a clear-event timestamp, recovery must leave the excursion open.
    stats = proc.reconcile_unlinked_open_excursions()
    assert stats["closed"] == 0
    row = db.query(
        "SELECT status, ended_at FROM excursion_events WHERE excursion_id='exc-stale'"
    )[0]
    assert row["status"] == "open"
    assert row["ended_at"] is None

    # A durable clear event provides the authoritative event-time boundary.
    db.execute(
        """
        INSERT INTO alarm_lifecycle_outbox
        (event_id, idempotency_key, alarm_key, device_id, zone_id, condition,
         event_type, occurred_at, status)
        VALUES ('evt-clear-stale', 'evt-clear-stale', ?, 'zone1-sensor-a',
                'zone-1', 'high_temperature', 'cleared',
                '2026-11-05T10:00:00Z', 'PROCESSED')
        """,
        (alarm_key,),
    )
    stats = proc.reconcile_unlinked_open_excursions()
    assert stats["closed"] == 1
    row = db.query(
        "SELECT status, ended_at FROM excursion_events WHERE excursion_id='exc-stale'"
    )[0]
    assert row["status"] == "closed"
    assert str(row["ended_at"]).startswith("2026-11-05T10:00:00")
    exposure_count = db.query(
        "SELECT COUNT(*) AS n FROM excursion_lot_exposures WHERE excursion_id='exc-stale'"
    )[0]["n"]
    impact_count = db.query(
        """SELECT COUNT(*) AS n FROM business_impact_records
           WHERE excursion_id='exc-stale' AND impact_type='EXPOSURE_VALUE'"""
    )[0]["n"]
    assert exposure_count >= 1
    assert impact_count >= 1
    assert db.query(
        "SELECT COUNT(*) AS n FROM business_automation_failures WHERE stage='unlinked_orphan_missing_event_ts'"
    )[0]["n"] == 1


def test_restart_after_stuck_processing(tmp_path):
    cfg, db, eng = _fresh(tmp_path, "rs")
    path = cfg.sqlite_db_path
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0 + timedelta(seconds=70))
    old = "2026-11-05T08:00:00Z"
    db.execute(
        """
        UPDATE alarm_lifecycle_outbox
        SET status='PROCESSING', claimed_at=?, processed_at=NULL
        WHERE event_type='activated'
        """,
        (old,),
    )
    db.execute("DELETE FROM excursion_alarm_links")
    db.execute("DELETE FROM excursion_events")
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


def test_subprocess_crash_after_claim_recovers_on_new_process(tmp_path):
    cfg, db, eng = _fresh(tmp_path, "subprocess-restart")
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0 + 1, t0 + timedelta(seconds=70))
    event = db.query(
        "SELECT event_id FROM alarm_lifecycle_outbox WHERE event_type='activated' LIMIT 1"
    )[0]
    script = """
import os, sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
conn.execute(
    "UPDATE alarm_lifecycle_outbox SET status='PROCESSING', claimed_at=?, claim_token=? WHERE event_id=?",
    ('2000-01-01T00:00:00Z', 'crashed-worker', sys.argv[2]),
)
conn.commit()
os._exit(23)
"""
    child = subprocess.run(
        [sys.executable, "-c", script, cfg.sqlite_db_path, event["event_id"]],
        cwd=str(ROOT),
        check=False,
        timeout=15,
    )
    assert child.returncode == 23

    cfg2 = AppConfig()
    cfg2.sqlite_db_path = cfg.sqlite_db_path
    cfg2.demo_mode = True
    db2 = Database(cfg2)
    eng2 = AlarmEngine(cfg2, db2)
    proc = LifecycleOutboxProcessor(db2, eng2.excursion_bridge)
    assert proc.process_pending() == 1
    status = db2.query(
        "SELECT status, claim_token FROM alarm_lifecycle_outbox WHERE event_id=?",
        (event["event_id"],),
    )[0]
    assert status["status"] == "PROCESSED"
    assert status["claim_token"] is None


def test_lost_claim_does_not_run_bridge_side_effect(tmp_path):
    _, db, eng = _fresh(tmp_path, "lost-claim")
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0 + timedelta(seconds=70))
    event = dict(
        db.query(
            "SELECT * FROM alarm_lifecycle_outbox WHERE event_type='activated' LIMIT 1"
        )[0]
    )

    class ClaimStealingDatabase:
        def __init__(self, wrapped):
            self.wrapped = wrapped
            self.stole = False

        def execute(self, *args, **kwargs):
            return self.wrapped.execute(*args, **kwargs)

        def connection(self):
            return self.wrapped.connection()

        def query(self, sql, params=()):
            result = self.wrapped.query(sql, params)
            if "claim_token=?" in sql and not self.stole:
                self.stole = True
                self.wrapped.execute(
                    "UPDATE alarm_lifecycle_outbox SET claim_token=? WHERE event_id=?",
                    ("new-owner", event["event_id"]),
                )
            return result

    class SideEffectSpy:
        called = False

        def on_alarm_activated(self, **kwargs):
            self.called = True

        def on_alarm_cleared(self, **kwargs):
            self.called = True

    spy = SideEffectSpy()
    proc = LifecycleOutboxProcessor(ClaimStealingDatabase(db), spy)

    assert proc._process_one(event) is False
    assert spy.called is False
    assert db.query(
        "SELECT claim_token FROM alarm_lifecycle_outbox WHERE event_id=?",
        (event["event_id"],),
    )[0]["claim_token"] == "new-owner"


def test_alarm_activation_uses_event_time_for_open_excursions(tmp_path):
    _, db, _ = _fresh(tmp_path, "event-time-excursion")
    bridge = AlarmExcursionBridge(db)
    db.execute(
        """
        INSERT INTO excursion_events
        (excursion_id, zone_id, started_at, ended_at, severity, status)
        VALUES (?, ?, ?, NULL, ?, 'open')
        """,
        ("exc-older", "zone-1", "2026-11-05T09:00:00Z", "high"),
    )
    db.execute(
        """
        INSERT INTO excursion_events
        (excursion_id, zone_id, started_at, ended_at, severity, status)
        VALUES (?, ?, ?, NULL, ?, 'open')
        """,
        ("exc-newer", "zone-1", "2026-11-05T11:00:00Z", "high"),
    )

    linked = bridge.on_alarm_activated(
        alarm_key="zone1-sensor-a:high_temperature",
        zone_id="zone-1",
        event_ts="2026-11-05T10:00:00Z",
    )

    assert linked == "exc-older"
    links = db.query(
        "SELECT excursion_id FROM excursion_alarm_links WHERE alarm_key=?",
        ("zone1-sensor-a:high_temperature",),
    )
    assert [row["excursion_id"] for row in links] == ["exc-older"]


def test_recover_state_restores_active_link_before_orphan_close(tmp_path):
    cfg, db, eng = _fresh(tmp_path, "recover-active-link")
    t0 = datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0)
    eng.evaluate_reading("zone1-sensor-a", "zone-1", -5.0, t0 + timedelta(seconds=70))
    db.execute("DELETE FROM excursion_alarm_links")
    before = db.query("SELECT excursion_id FROM excursion_events WHERE status='open'")
    assert before
    eng.recover_state()
    after = db.query("SELECT status FROM excursion_events WHERE excursion_id=?", (before[0]["excursion_id"],))[0]
    assert after["status"] == "open"
    links = db.query(
        "SELECT * FROM excursion_alarm_links WHERE alarm_key=? AND active=1",
        ("zone1-sensor-a:high_temperature",),
    )
    assert links


def test_stale_orphan_with_pending_lifecycle_event_is_not_closed(tmp_path):
    _, db, eng = _fresh(tmp_path, "pending-stale-orphan")
    db.execute(
        """INSERT INTO excursion_events
           (excursion_id, zone_id, started_at, ended_at, severity, source_alarm_key, status)
           VALUES ('exc-pending', 'zone-1', '2026-11-05T09:00:00Z', NULL, 'high', 'x', 'open')"""
    )
    db.execute(
        """INSERT INTO alarm_lifecycle_outbox
           (event_id, idempotency_key, alarm_key, device_id, zone_id, condition,
            event_type, occurred_at, status, severity)
           VALUES ('event-pending', 'idem-pending', 'x', 'x', 'zone-1',
                   'high_temperature', 'cleared', '2026-11-05T10:00:00Z', 'RETRYABLE_FAILED', 'high')"""
    )
    proc = LifecycleOutboxProcessor(db, eng.excursion_bridge)
    stats = proc.reconcile_unlinked_open_excursions()
    status = db.query("SELECT status FROM excursion_events WHERE excursion_id='exc-pending'")[0]["status"]
    assert stats["pending_left"] >= 1
    assert status == "open"
