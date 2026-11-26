"""
KPI semantics tests against known synthetic datasets.

Verifies:
- sampling interval is taken from config (2 s, 5 s, irregular)
- data completeness ≠ device availability
- missing samples and disconnection affect the correct metric
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from shared.message_envelope import SensorReadingEnvelope, QualityStatus, SourceType
from shared.virtual_clock import VirtualClock, set_clock, reset_clock
from database.db import Database
from analytics.kpi_engine import KPIEngine


@pytest.fixture
def kpi_env(tmp_path):
    reset_clock()
    clock = VirtualClock(datetime(2026, 11, 5, 12, 0, 0, tzinfo=timezone.utc))
    set_clock(clock)
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "kpi.db")
    cfg.sampling_interval_s = 5.0
    db = Database(cfg)
    engine = KPIEngine(cfg, db, sampling_interval_s=5.0, stale_threshold_s=15.0)
    yield cfg, db, engine, clock
    reset_clock()


def _insert(db: Database, device_id: str, zone_id: str, ts: datetime, temp: float, seq: int):
    env = SensorReadingEnvelope(
        device_id=device_id,
        zone_id=zone_id,
        boot_epoch=1700000000,
        sequence_number=seq,
        event_timestamp=ts,
        temperature=temp,
        humidity=45.0,
        battery_level=90.0,
        quality_status=QualityStatus.OK,
        source_type=SourceType.SIMULATOR,
    )
    db.persist_accepted_reading(env)


def test_completeness_with_5s_interval(kpi_env):
    """10 samples over 50 s window at 5 s → 100% completeness."""
    cfg, db, engine, clock = kpi_env
    t0 = clock.now()
    for i in range(10):
        _insert(db, "zone1-sensor-a", "zone-1", t0 + timedelta(seconds=i * 5), -18.0, i + 1)
    clock.advance(50)
    result = engine.data_completeness_device(
        "zone1-sensor-a", window_hours=50 / 3600.0, sampling_interval_s=5.0
    )
    assert result["observed"] == 10
    assert result["expected"] == 10.0
    assert result["completeness_pct"] == 100.0


def test_completeness_with_2s_interval(kpi_env):
    """Configured 2 s interval: 10 samples over 20 s → 100%; over 40 s → 50%."""
    cfg, db, engine, clock = kpi_env
    engine.sampling_interval_s = 2.0
    t0 = clock.now()
    for i in range(10):
        _insert(db, "zone1-sensor-a", "zone-1", t0 + timedelta(seconds=i * 2), -18.0, i + 1)
    clock.advance(40)
    result = engine.data_completeness_device(
        "zone1-sensor-a", window_hours=40 / 3600.0, sampling_interval_s=2.0
    )
    # expected = 40/2 = 20, observed = 10 → 50%
    assert result["expected"] == 20.0
    assert result["observed"] == 10
    assert result["completeness_pct"] == 50.0


def test_completeness_uses_config_not_hardcoded_5(kpi_env):
    """If config says 2 s, completeness must not assume 5 s."""
    cfg, db, engine, clock = kpi_env
    cfg.sampling_interval_s = 2.0
    engine = KPIEngine(cfg, db)  # picks up config interval
    assert engine.sampling_interval_s == 2.0
    t0 = clock.now()
    for i in range(5):
        _insert(db, "zone1-sensor-a", "zone-1", t0 + timedelta(seconds=i * 2), -18.0, i + 1)
    clock.advance(10)
    r = engine.data_completeness_device("zone1-sensor-a", window_hours=10 / 3600.0)
    assert r["expected"] == 5.0
    assert r["completeness_pct"] == 100.0


def test_missing_samples_reduce_completeness(kpi_env):
    """Every other sample missing at 5 s → ~50% completeness."""
    cfg, db, engine, clock = kpi_env
    t0 = clock.now()
    # Samples at 0, 10, 20, 30, 40 (skipping odd slots)
    for i, sec in enumerate([0, 10, 20, 30, 40]):
        _insert(db, "zone1-sensor-a", "zone-1", t0 + timedelta(seconds=sec), -18.0, i + 1)
    clock.advance(50)
    r = engine.data_completeness_device(
        "zone1-sensor-a", window_hours=50 / 3600.0, sampling_interval_s=5.0
    )
    assert r["observed"] == 5
    assert r["expected"] == 10.0
    assert r["completeness_pct"] == 50.0


def test_device_availability_vs_completeness(kpi_env):
    """
    Irregular but continuous reporting: high availability, lower completeness
    if interval assumption is tighter than actual gaps.
    """
    cfg, db, engine, clock = kpi_env
    engine.stale_threshold_s = 20.0
    t0 = clock.now()
    # Samples every 8 s (within 20 s stale threshold) for 40 s → 5 samples
    for i in range(5):
        _insert(db, "zone1-sensor-a", "zone-1", t0 + timedelta(seconds=i * 8), -18.0, i + 1)
    clock.advance(40)
    comp = engine.data_completeness_device(
        "zone1-sensor-a", window_hours=40 / 3600.0, sampling_interval_s=5.0
    )
    avail = engine.device_availability(
        "zone1-sensor-a", window_hours=40 / 3600.0, stale_threshold_s=20.0
    )
    # Completeness: expected 40/5=8, observed 5 → 62.5%
    assert comp["completeness_pct"] == 62.5
    # Availability: gaps of 8 s < 20 s threshold → no downtime between samples
    assert avail["availability_pct"] >= 90.0
    assert "availability_pct" in avail
    assert "completeness_pct" in comp
    assert "completeness_pct" not in avail


def test_disconnection_reduces_availability(kpi_env):
    """
    Device reports, then 40 s silence (stale_threshold=15) → significant downtime.
    """
    cfg, db, engine, clock = kpi_env
    t0 = clock.now()
    for i in range(5):
        _insert(db, "zone1-sensor-a", "zone-1", t0 + timedelta(seconds=i * 5), -18.0, i + 1)
    # Advance 40 s with no more samples
    clock.advance(20 + 40)  # 20 s of samples + 40 s gap
    avail = engine.device_availability(
        "zone1-sensor-a", window_hours=60 / 3600.0, stale_threshold_s=15.0
    )
    assert avail["gap_count"] >= 1
    assert avail["downtime_s"] >= 40.0
    assert avail["availability_pct"] < 50.0


def test_excursion_count_per_device_not_interleaved(kpi_env):
    """Two sensors: one in excursion, one normal → zone count = 1, not inflated."""
    cfg, db, engine, clock = kpi_env
    t0 = clock.now()
    # zone1-sensor-a goes high for 3 samples
    for i in range(5):
        temp_a = -10.0 if 1 <= i <= 3 else -18.0
        temp_b = -18.0
        _insert(db, "zone1-sensor-a", "zone-1", t0 + timedelta(seconds=i * 5), temp_a, i + 1)
        _insert(db, "zone1-sensor-b", "zone-1", t0 + timedelta(seconds=i * 5), temp_b, i + 1)
    clock.advance(25)
    result = engine.excursion_count("zone-1", window_hours=25 / 3600.0)
    assert result["per_device"]["zone1-sensor-a"] == 1
    assert result["per_device"]["zone1-sensor-b"] == 0
    assert result["excursion_count"] == 1


def test_known_synthetic_peak_deviation(kpi_env):
    """Peak = max(temp - upper). upper for zone-1 is -15."""
    cfg, db, engine, clock = kpi_env
    t0 = clock.now()
    temps = [-18.0, -14.0, -10.0, -16.0]  # peak deviation = -10 - (-15) = 5
    for i, temp in enumerate(temps):
        _insert(db, "zone1-sensor-a", "zone-1", t0 + timedelta(seconds=i * 5), temp, i + 1)
    clock.advance(20)
    result = engine.peak_temperature_deviation("zone-1", window_hours=20 / 3600.0)
    assert abs(result["peak_deviation_c"] - 5.0) < 0.01


def test_alarm_metrics_match_each_alarm_and_ground_truth_once(kpi_env):
    cfg, db, engine, clock = kpi_env
    t0 = clock.now()

    db.insert_ground_truth([
        {
            "scenario_id": "older-run",
            "device_id": "zone1-sensor-a",
            "zone_id": "zone-1",
            "fault_type": "excursion_high",
            "start_time": (t0 - timedelta(days=1)).isoformat(),
            "end_time": (t0 - timedelta(days=1) + timedelta(seconds=60)).isoformat(),
            "expected_abnormal_interval_s": 60,
            "expected_alarm_condition": "high_temperature",
            "severity": "high",
            "notes": "",
        },
    ])
    db.insert_ground_truth([
        {
            "scenario_id": "gt-1",
            "device_id": "zone1-sensor-a",
            "zone_id": "zone-1",
            "fault_type": "excursion_high",
            "start_time": t0.isoformat(),
            "end_time": (t0 + timedelta(seconds=60)).isoformat(),
            "expected_abnormal_interval_s": 60,
            "expected_alarm_condition": "high_temperature",
            "severity": "high",
            "notes": "",
        },
        {
            "scenario_id": "gt-2",
            "device_id": "zone1-sensor-a",
            "zone_id": "zone-1",
            "fault_type": "excursion_high",
            "start_time": t0.isoformat(),
            "end_time": (t0 + timedelta(seconds=60)).isoformat(),
            "expected_abnormal_interval_s": 60,
            "expected_alarm_condition": "high_temperature",
            "severity": "high",
            "notes": "",
        },
    ])
    db.insert_alarm_event(
        "zone1-sensor-a:high_temperature",
        "zone1-sensor-a",
        "zone-1",
        "high_temperature",
        "activated",
        value=-10.0,
        threshold_version=1,
        severity="high",
        event_timestamp=(t0 - timedelta(days=1)).isoformat(),
    )
    db.insert_alarm_event(
        "zone1-sensor-a:high_temperature",
        "zone1-sensor-a",
        "zone-1",
        "high_temperature",
        "activated",
        value=-10.0,
        threshold_version=1,
        severity="high",
        event_timestamp=t0.isoformat(),
    )

    metrics = engine.alarm_detection_metrics()
    assert metrics["true_positives"] == 1
    assert metrics["false_positives"] == 0
    assert metrics["false_negatives"] == 0
    assert metrics["precision"] == 1.0
    assert metrics["recall"] == 1.0
    assert metrics["ground_truth_count"] == 1
    assert metrics["scenario_id"] == "gt-2"
