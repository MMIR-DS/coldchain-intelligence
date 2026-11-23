"""If ingestion/subscriber raises, gateway must keep message pending (not ACK)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from shared.message_bus import InProcessMessageBus, reset_bus
from shared.message_envelope import EXAMPLE_VALID, SensorReadingEnvelope
from gateway.edge_gateway import EdgeGateway


@pytest.fixture
def env(tmp_path):
    reset_bus()
    cfg = AppConfig()
    cfg.gateway_buffer_path = str(tmp_path / "buf.db")
    cfg.use_inprocess_bus = True
    bus = InProcessMessageBus()
    gateway = EdgeGateway(cfg, bus)
    yield cfg, bus, gateway
    gateway.stop()


def test_subscriber_exception_leaves_message_pending(env):
    cfg, bus, gateway = env

    def boom(topic: str, payload: bytes) -> None:
        raise RuntimeError("simulated ingestion/db failure")

    bus.subscribe(cfg.topic_events, boom)

    env_msg = SensorReadingEnvelope.from_dict(EXAMPLE_VALID)
    env_msg.sequence_number = 4242
    env_msg.msg_id = "fail-path-001"

    gateway.receive(env_msg)

    assert gateway.pending_count() == 1
    assert gateway.get_stats()["failed_publish"] >= 1
    assert gateway.get_stats()["published"] == 0


def test_successful_delivery_clears_pending(env):
    cfg, bus, gateway = env

    received = []

    def ok(topic: str, payload: bytes) -> None:
        received.append(payload)

    bus.subscribe(cfg.topic_events, ok)

    env_msg = SensorReadingEnvelope.from_dict(EXAMPLE_VALID)
    env_msg.sequence_number = 4243
    env_msg.msg_id = "ok-path-001"
    gateway.receive(env_msg)

    assert len(received) == 1
    assert gateway.pending_count() == 0
    assert gateway.get_stats()["published"] == 1
