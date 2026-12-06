"""Real Mosquitto/Paho transport integration checks."""
from __future__ import annotations

import os
import threading
import time
import uuid

import pytest

from shared.config import AppConfig
from shared.mqtt_client import PahoMqttClient

HOST = os.getenv("MQTT_HOST")
REQUIRED = os.getenv("COLDCHAIN_REQUIRE_INTEGRATION") == "1"
if not HOST:
    if REQUIRED:
        raise RuntimeError("MQTT_HOST is required for mandatory integration tests")
    pytest.skip("MQTT_HOST not configured", allow_module_level=True)


def test_paho_subscriber_stays_connected_during_application_callback_failures():
    import paho.mqtt.client as mqtt

    cfg = AppConfig()
    cfg.mqtt_host = HOST
    cfg.mqtt_port = int(os.getenv("MQTT_PORT", "1883"))
    topic = f"coldchain/ci/{uuid.uuid4().hex}"
    fail_mode = {"enabled": True}
    failures = 0
    delivered = set()
    lock = threading.Lock()
    recovered = threading.Event()

    def callback(_topic, payload):
        nonlocal failures
        with lock:
            if fail_mode["enabled"]:
                failures += 1
                raise RuntimeError("simulated downstream persistence failure")
            delivered.add(payload.decode())
            if len(delivered) == 40:
                recovered.set()

    subscriber = PahoMqttClient(cfg, role=f"ci-{uuid.uuid4().hex[:8]}")
    publisher = mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"ci-pub-{uuid.uuid4().hex[:8]}",
    )
    try:
        subscriber.subscribe(topic, callback)
        subscriber.connect()
        publisher.connect(HOST, cfg.mqtt_port, keepalive=30)
        publisher.loop_start()
        for i in range(40):
            info = publisher.publish(topic, str(i).encode(), qos=1)
            info.wait_for_publish(timeout=5)

        deadline = time.time() + 10
        while time.time() < deadline:
            with lock:
                if failures >= 5:
                    break
            time.sleep(0.1)
        with lock:
            assert failures >= 5, "broker did not deliver messages to the failing callback"
        health = subscriber.callback_health()
        assert health["reconnects_triggered"] >= 1
        # The recovery worker may be in the middle of its controlled reconnect;
        # the test below verifies it reconnects and drains without manual help.

        # The client must recover the persistent session itself; no test-side
        # disconnect/reconnect is allowed. The callback now succeeds, so pending
        # QoS 1 deliveries are redelivered and the consumer drains the queue.
        fail_mode["enabled"] = False
        assert recovered.wait(35), f"only {len(delivered)} unique messages recovered"
        assert len(delivered) == 40
        health = subscriber.callback_health()
        assert health["reconnects_triggered"] >= 1
        assert health["consecutive_callback_failures"] == 0
    finally:
        publisher.disconnect()
        publisher.loop_stop()
        subscriber.disconnect()
