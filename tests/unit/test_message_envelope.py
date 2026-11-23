"""Unit tests for the normalised message envelope."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.message_envelope import (
    EXAMPLE_VALID,
    EXAMPLE_INVALID_MISSING_REQUIRED,
    SensorReadingEnvelope,
    make_identity,
)


def test_valid_envelope_parses():
    env = SensorReadingEnvelope.from_dict(EXAMPLE_VALID)
    assert env.device_id == "zone1-sensor-a"
    assert env.logical_identity == "zone1-sensor-a:1699000000:42"
    assert env.temperature == -18.4


def test_identity_stable():
    assert make_identity("d1", 100, 5) == "d1:100:5"


def test_roundtrip():
    env = SensorReadingEnvelope.from_dict(EXAMPLE_VALID)
    d = env.to_dict()
    env2 = SensorReadingEnvelope.from_dict(d)
    assert env2.logical_identity == env.logical_identity
    assert env2.temperature == env.temperature


def test_invalid_missing_required_raises():
    try:
        SensorReadingEnvelope.from_dict(EXAMPLE_INVALID_MISSING_REQUIRED)
        assert False, "Should have raised"
    except Exception:
        pass


def test_utc_normalisation():
    data = dict(EXAMPLE_VALID)
    data["event_timestamp"] = "2026-11-05T10:00:00+00:00"
    env = SensorReadingEnvelope.from_dict(data)
    assert env.event_timestamp.tzinfo is not None