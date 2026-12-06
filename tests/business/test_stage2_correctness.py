from __future__ import annotations

import sqlite3
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from business import AlarmExcursionBridge, BusinessImpactEngine, BusinessKPIService, ExcursionCorrelationService, InventoryEngine
from database.db import Database
from shared.config import AppConfig
from shared.message_envelope import EXAMPLE_VALID, SensorReadingEnvelope


def _db(tmp_path, name="stage2"):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / f"{name}.db")
    return Database(cfg)


def test_overlapping_open_excursions_are_merged_and_backdated(tmp_path):
    db = _db(tmp_path, "merge")
    bridge = AlarmExcursionBridge(db)
    db.execute(
        """INSERT INTO excursion_events
           (excursion_id, zone_id, started_at, severity, source_alarm_key, status)
           VALUES (?, ?, ?, 'high', ?, 'open')""",
        ("exc-a", "zone-1", "2026-11-05T10:00:05Z", "sensor-a:high_temperature"),
    )
    db.execute(
        """INSERT INTO excursion_events
           (excursion_id, zone_id, started_at, severity, source_alarm_key, status)
           VALUES (?, ?, ?, 'high', ?, 'open')""",
        ("exc-b", "zone-1", "2026-11-05T10:00:10Z", "sensor-b:high_temperature"),
    )
    db.execute(
        """INSERT INTO excursion_alarm_links
           (excursion_id, alarm_key, active, linked_at)
           VALUES (?, ?, 1, ?)""",
        ("exc-b", "sensor-b:high_temperature", "2026-11-05T10:00:10Z"),
    )

    eid = bridge.on_alarm_activated(
        alarm_key="sensor-c:high_temperature",
        zone_id="zone-1",
        event_ts="2026-11-05T10:00:20Z",
        pending_since="2026-11-05T10:00:00Z",
    )

    assert eid == "exc-a"
    open_rows = db.query(
        "SELECT * FROM excursion_events WHERE zone_id=? AND status='open'",
        ("zone-1",),
    )
    assert len(open_rows) == 1
    assert open_rows[0]["started_at"] == "2026-11-05T10:00:00Z"
    merged = db.query("SELECT status, merged_into FROM excursion_events WHERE excursion_id='exc-b'")
    assert merged[0]["status"] == "merged"
    assert merged[0]["merged_into"] == "exc-a"
    moved = db.query(
        "SELECT active FROM excursion_alarm_links WHERE excursion_id=? AND alarm_key=?",
        ("exc-a", "sensor-b:high_temperature"),
    )
    assert moved and moved[0]["active"] == 1


def test_orphan_recovery_uses_last_clear_event_time(tmp_path):
    db = _db(tmp_path, "orphan")
    bridge = AlarmExcursionBridge(db)
    eid = bridge.on_alarm_activated(
        alarm_key="sensor-a:high_temperature",
        zone_id="zone-1",
        event_ts="2026-11-05T09:00:00Z",
    )
    db.execute(
        """UPDATE excursion_alarm_links SET active=0, cleared_at=?
           WHERE excursion_id=? AND alarm_key=?""",
        ("2026-11-05T09:45:00Z", eid, "sensor-a:high_temperature"),
    )

    assert bridge.reconcile_orphan_excursions() == 1
    row = db.query(
        "SELECT status, ended_at FROM excursion_events WHERE excursion_id=?",
        (eid,),
    )[0]
    assert row["status"] == "closed"
    assert row["ended_at"] == "2026-11-05T09:45:00Z"
    # If inventory exists, recovery must snapshot the final exposure before returning.
    lots = db.query("SELECT lot_id FROM product_lots WHERE status='open'")
    exposures = db.query(
        "SELECT COUNT(*) AS c FROM excursion_lot_exposures WHERE excursion_id=?",
        (eid,),
    )
    if lots:
        assert int(exposures[0]["c"]) == len(lots)


def test_exposure_and_impact_recalculations_append_correction_versions(tmp_path):
    db = _db(tmp_path, "corrections")
    corr = ExcursionCorrelationService(db)
    corr.ensure_excursion(
        excursion_id="exc-correction",
        zone_id="zone-1",
        started_at="2026-11-05T09:00:00Z",
        ended_at="2026-11-05T10:00:00Z",
    )
    first = corr.correlate("exc-correction", lot_ids=["LOT-001"])[0]
    with pytest.raises(ValueError, match="correction_reason"):
        # A plain re-run is still idempotent only while its source evidence is unchanged.
        corr.correlate("exc-correction", lot_ids=["LOT-001"], known_at="2026-11-05T11:00:00Z")

    InventoryEngine(db).record_movement(
        movement_id="mv-stage2-correction",
        lot_id="LOT-001",
        movement_type="RECEIPT",
        quantity=10,
        unit="kg",
        to_zone_id="zone-1",
        occurred_at="2026-11-05T09:30:00Z",
        external_ref="stage2-correction-receipt",
    )
    corrected = corr.correlate(
        "exc-correction",
        lot_ids=["LOT-001"],
        correction_reason="Late WMS receipt was confirmed",
    )[0]
    assert corrected["exposure_revision"] == 2
    revisions = db.query(
        "SELECT * FROM excursion_lot_exposure_revisions WHERE exposure_id=?",
        (first["exposure_id"],),
    )
    assert len(revisions) == 1
    assert revisions[0]["correction_reason"] == "Late WMS receipt was confirmed"

    impact = BusinessImpactEngine(db)
    base = impact.record_exposure_value(
        excursion_id="exc-correction",
        lot_id="LOT-001",
        quantity=first["quantity_exposed"],
        as_of="2026-11-05T09:00:00Z",
    )
    revised = impact.record_exposure_value(
        excursion_id="exc-correction",
        lot_id="LOT-001",
        quantity=corrected["quantity_exposed"],
        as_of="2026-11-05T09:00:00Z",
        correction_reason="Inventory quantity changed after late WMS receipt",
    )
    assert revised["impact_revision"] == 2
    rows = db.query(
        "SELECT * FROM business_impact_revisions WHERE impact_id=?",
        (base["impact_id"],),
    )
    assert len(rows) == 1
    effective_exposure = db.query(
        "SELECT quantity_exposed, revision FROM v_excursion_lot_exposures_effective WHERE exposure_id=?",
        (first["exposure_id"],),
    )[0]
    assert effective_exposure["revision"] == 2
    assert effective_exposure["quantity_exposed"] == pytest.approx(corrected["quantity_exposed"])
    effective_impact = db.query(
        "SELECT amount_minor, revision FROM v_business_impact_records_effective WHERE impact_id=?",
        (base["impact_id"],),
    )[0]
    assert effective_impact["revision"] == 2
    assert effective_impact["amount_minor"] == revised["amount_minor"]
    summary = BusinessKPIService(db).product_impact_summary()
    assert summary["gross_exposure_value_minor"] == revised["amount_minor"]
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute(
            "UPDATE business_impact_revisions SET correction_reason='rewritten' WHERE revision_id=?",
            (rows[0]["revision_id"],),
        )


def test_last_seen_advances_without_regressing_boot_sequence(tmp_path):
    db = _db(tmp_path, "liveness")
    device = "zone1-sensor-a"
    db.execute(
        """UPDATE device_status SET boot_epoch=9, last_sequence=500,
           last_seen='2026-11-05T10:00:00Z' WHERE device_id=?""",
        (device,),
    )
    payload = dict(EXAMPLE_VALID)
    payload["msg_id"] = f"stage2-{uuid.uuid4().hex}"
    payload["device_id"] = device
    payload["zone_id"] = "zone-1"
    payload["boot_epoch"] = 8
    payload["sequence_number"] = 100
    payload["event_timestamp"] = "2026-11-05T10:30:00Z"
    env = SensorReadingEnvelope.from_dict(payload)

    assert db.persist_accepted_reading(env) is True
    row = db.query(
        "SELECT last_seen, boot_epoch, last_sequence FROM device_status WHERE device_id=?",
        (device,),
    )[0]
    assert row["last_seen"] == "2026-11-05T10:30:00Z"
    assert row["boot_epoch"] == 9
    assert row["last_sequence"] == 500


def test_identity_collision_metric_is_incremented(tmp_path):
    db = _db(tmp_path, "metrics")
    db.increment_metric("identity_collisions")
    rows = db.query("SELECT SUM(identity_collisions) AS total FROM ingestion_metrics")
    assert int(rows[0]["total"] or 0) == 1


def test_excursion_close_counter_requires_one_affected_row():
    from contextlib import contextmanager

    class Cursor:
        rowcount = 0

    class Connection:
        def execute(self, *_args, **_kwargs):
            return Cursor()

    class RacingDatabase:
        @contextmanager
        def connection(self):
            yield Connection()

        def query(self, *_args, **_kwargs):
            # Another worker observed the row as open before this worker's guarded update.
            return [{"status": "open"}]

    bridge = object.__new__(AlarmExcursionBridge)
    assert bridge._finalize_excursion(
        RacingDatabase(), "exc-race", "2026-11-05T10:00:00Z"
    ) is False


def test_expected_loss_corrections_are_append_only_and_return_effective_value(tmp_path):
    db = _db(tmp_path, "expected_loss_corrections")
    db.execute(
        """INSERT INTO excursion_events
           (excursion_id, zone_id, started_at, severity, status)
           VALUES ('exc-expected', 'zone-1', '2026-11-05T09:00:00Z', 'high', 'closed')"""
    )
    impact = BusinessImpactEngine(db)

    original = impact.record_expected_loss(
        excursion_id="exc-expected",
        lot_id="LOT-001",
        exposure_amount_minor=10_000,
    )
    assert original["amount_minor"] == 1_500
    assert original["impact_revision"] == 1

    with pytest.raises(ValueError, match="correction_reason"):
        impact.record_expected_loss(
            excursion_id="exc-expected",
            lot_id="LOT-001",
            exposure_amount_minor=14_000,
        )

    corrected = impact.record_expected_loss(
        excursion_id="exc-expected",
        lot_id="LOT-001",
        exposure_amount_minor=14_000,
        correction_reason="Exposure value corrected from confirmed inventory",
    )
    assert corrected["amount_minor"] == 2_100
    assert corrected["impact_revision"] == 2
    repeated = impact.record_expected_loss(
        excursion_id="exc-expected",
        lot_id="LOT-001",
        exposure_amount_minor=14_000,
        correction_reason="Exposure value corrected from confirmed inventory",
    )
    assert repeated["amount_minor"] == corrected["amount_minor"]
    assert repeated["impact_revision"] == corrected["impact_revision"]

    second = impact.record_expected_loss(
        excursion_id="exc-expected",
        lot_id="LOT-001",
        exposure_amount_minor=12_000,
        correction_reason="Finance updated the expected-loss basis",
    )
    assert second["amount_minor"] == 1_800
    assert second["impact_revision"] == 3

    revisions = db.query(
        "SELECT * FROM business_impact_revisions WHERE impact_id=? ORDER BY revision",
        (original["impact_id"],),
    )
    assert len(revisions) == 2
    effective = db.query(
        """
        SELECT amount_minor, revision
        FROM v_business_impact_records_effective
        WHERE impact_id=?
        """,
        (original["impact_id"],),
    )[0]
    assert int(effective["amount_minor"]) == second["amount_minor"] == 1_800
    assert int(effective["revision"]) == 3

    summary = BusinessKPIService(db).product_impact_summary()
    expected = next(row for row in summary["impact_by_type"] if row["impact_type"] == "EXPECTED_LOSS")
    assert int(expected["total_minor"]) == 1_800

    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute(
            "UPDATE business_impact_revisions SET correction_reason='rewritten' WHERE revision_id=?",
            (revisions[0]["revision_id"],),
        )
