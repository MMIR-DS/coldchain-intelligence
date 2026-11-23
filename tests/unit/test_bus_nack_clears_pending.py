"""Subscriber failure must not leak mid in pending_acks."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.message_bus import InProcessMessageBus


def test_delivery_failure_clears_pending_ack():
    bus = InProcessMessageBus()
    bus.connect()

    def boom(topic, payload):
        raise RuntimeError("ingest down")

    bus.subscribe("t/test", boom)
    try:
        bus.publish("t/test", b"{}", qos=1)
        assert False, "expected raise"
    except RuntimeError:
        pass
    assert bus.pending_count() == 0
