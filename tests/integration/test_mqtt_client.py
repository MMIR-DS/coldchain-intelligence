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
    received = 0
    lock = threading.Lock()
    done = threading.Event()

    def failing_callback(_topic, _payload):
        nonlocal received
        with lock:
            received += 1
            if received >= 40:
                done.set()
        raise RuntimeError("simulated downstream persistence failure")

    subscriber = PahoMqttClient(cfg, role=f"ci-{uuid.uuid4().hex[:8]}")
    subscriber.subscribe(topic, failing_callback)
    publisher = mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"ci-pub-{uuid.uuid4().hex[:8]}",
    )
    try:
        subscriber.connect()
        publisher.connect(HOST, cfg.mqtt_port, keepalive=30)
        publisher.loop_start()
        for i in range(40):
            info = publisher.publish(topic, str(i).encode(), qos=1)
            info.wait_for_publish(timeout=5)
        assert done.wait(10), f"received only {received} callback failures"
        health = subscriber.callback_health()
        assert health["callback_failures"] >= 40
        assert health["reconnects_triggered"] == 0
        assert subscriber.is_connected
    finally:
        publisher.loop_stop()
        publisher.disconnect()
        subscriber.disconnect()
