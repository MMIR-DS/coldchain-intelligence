"""
Reliability tests for ingestion path.

Scenarios covered:
1. Duplicate MQTT messages → single logical DB record
2. Invalid JSON → quarantine
3. Out-of-range values → quarantine / quality event
4. Reproducibility with fixed seed
5. Buffer replay after simulated broker outage
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from shared.message_bus import InProcessMessageBus, reset_bus
from shared.message_envelope import EXAMPLE_VALID, SensorReadingEnvelope
from database.db import Database
from gateway.edge_gateway import EdgeGateway
from ingestion.service import IngestionService


@pytest.fixture
def isolated_env(tmp_path):
    reset_bus()
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "test.db")
    cfg.gateway_buffer_path = str(tmp_path / "buffer.db")
    cfg.use_inprocess_bus = True
    bus = InProcessMessageBus()
    db = Database(cfg)
    gateway = EdgeGateway(cfg, bus)
    ingestion = IngestionService(cfg, db, bus)
    ingestion.start()
    yield cfg, bus, db, gateway, ingestion
    gateway.stop()
    ingestion.stop()


def test_duplicate_messages_produce_one_record(isolated_env):
    cfg, bus, db, gateway, ingestion = isolated_env
    env = SensorReadingEnvelope.from_dict(EXAMPLE_VALID)
    payload = json.dumps(env.to_dict()).encode()

    # Publish same logical message three times
    for _ in range(3):
        bus.publish(cfg.topic_events, payload, qos=1)

    time.sleep(0.2)  # allow delivery

    assert db.count_raw() == 1, "Expected exactly one raw record for duplicate identity"
    assert db.count_validated() == 1


def test_invalid_json_quarantined(isolated_env):
    cfg, bus, db, gateway, ingestion = isolated_env
    bus.publish(cfg.topic_events, b"{not valid json", qos=1)
    time.sleep(0.1)
    assert db.count_quarantine() >= 1
    assert db.count_raw() == 0


def test_schema_violation_quarantined(isolated_env):
    cfg, bus, db, gateway, ingestion = isolated_env
    bad = {"schema_version": "1.0.0", "msg_id": "x", "temperature": -18}
    bus.publish(cfg.topic_events, json.dumps(bad).encode(), qos=1)
    time.sleep(0.1)
    assert db.count_quarantine() >= 1
    assert db.count_raw() == 0


def test_gateway_buffer_and_replay(isolated_env):
    cfg, bus, db, gateway, ingestion = isolated_env

    # Disconnect bus to force buffering
    bus.disconnect()
    env = SensorReadingEnvelope.from_dict(EXAMPLE_VALID)
    # Change identity so it is unique
    env.sequence_number = 999
    env.msg_id = "replay-test-001"

    gateway.receive(env)
    assert gateway.pending_count() == 1

    # Reconnect and replay
    bus.connect()
    replayed = gateway.replay_pending()
    time.sleep(0.2)

    assert replayed == 1
    assert gateway.pending_count() == 0
    assert db.count_raw() == 1


def test_reproducibility_seed():
    """Same seed → identical temperature sequence (first few samples)."""
    from simulator.sensor_simulator import ColdChainSimulator

    temps_a = []
    temps_b = []

    for seed, collector in [(42, temps_a), (42, temps_b)]:
        cfg = AppConfig()
        cfg.random_seed = seed
        cfg.sampling_interval_s = 0.01
        sim = ColdChainSimulator(cfg)
        # Manual ticks instead of timed run
        for _ in range(5):
            msgs = sim.tick()
            for m in msgs:
                if m.device_id == "zone1-sensor-a" and m.temperature is not None:
                    collector.append(round(m.temperature, 4))

    assert temps_a == temps_b, "Fixed seed must produce identical readings"