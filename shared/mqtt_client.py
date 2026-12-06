"""
MQTT transport abstraction.

- InProcessMessageBus: used for unit tests and local demos without a broker.
- PahoMqttClient: real Eclipse Mosquitto / any MQTT 3.1.1 broker via paho-mqtt.

Ingestion must only ACK after successful DB commit. With paho, this means
QoS 1 subscriber acknowledgments are manual. A message is acknowledged only
after its callback succeeds, including when a failed database write has been
durably queued for retry or spooled locally.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Callable, Optional

from shared.config import AppConfig, CONFIG
from shared.logging_utils import setup_logger
from shared.message_bus import InProcessMessageBus, get_bus

logger = setup_logger("mqtt")

SubscriberCallback = Callable[[str, bytes], None]


class PahoMqttClient:
    """MQTT transport. client_id includes role to avoid multi-process collisions."""
    """Thin wrapper around paho-mqtt with reconnect and QoS 1."""

    def __init__(self, config: Optional[AppConfig] = None, *, role: str = "gateway") -> None:
        import paho.mqtt.client as mqtt

        self.config = config or CONFIG
        self._mqtt = mqtt
        role_safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in (role or "gateway"))
        client_id = f"{self.config.mqtt_client_id_prefix}-{role_safe}"  # stable per role
        self.client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=client_id,
            protocol=mqtt.MQTTv311,
            clean_session=False,  # persistent session for QoS 1 redelivery
        )
        self.client.manual_ack_set(True)
        # Paho's transport-level reconnect uses bounded exponential backoff.
        # Application callback failures never invoke reconnect() directly.
        self.client.reconnect_delay_set(min_delay=1, max_delay=120)
        self.supports_manual_ack = True
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        self.client.on_publish = self._on_publish
        self._subscribers: list[tuple[str, SubscriberCallback]] = []
        self._connected = threading.Event()
        self._pubacks: dict[int, threading.Event] = {}
        self._lock = threading.Lock()
        self._callback_failures = 0
        self._callback_failure_details: list[str] = []
        self._consecutive_callback_failures = 0
        self._reconnects_triggered = 0
        self._callback_failure_threshold = max(
            1, int(__import__("os").environ.get("COLDCHAIN_MQTT_CALLBACK_FAILURE_THRESHOLD", "5"))
        )
        self._recovery_in_progress = False
        self._shutdown = threading.Event()
        self._callback_recovered = threading.Event()

    def connect(self) -> None:
        self._shutdown.clear()
        host = self.config.mqtt_host
        port = self.config.mqtt_port
        logger.info("Connecting to MQTT %s:%s", host, port)
        self.client.connect_async(host, port, keepalive=60)
        self.client.loop_start()
        if not self._connected.wait(timeout=15):
            raise ConnectionError(f"MQTT connect timeout to {host}:{port}")

    def disconnect(self) -> None:
        # Stop any application recovery worker before shutting down the Paho loop.
        self._shutdown.set()
        try:
            self.client.disconnect()
        finally:
            self.client.loop_stop()
            self._connected.clear()

    @property
    def is_connected(self) -> bool:
        return self._connected.is_set()

    def publish(
        self,
        topic: str,
        payload: bytes,
        qos: int = 1,
        retain: bool = False,
        wait_ack: bool = False,
        timeout: float = 5.0,
    ) -> str:
        evt = None
        if wait_ack and qos >= 1:
            evt = threading.Event()

        info = self.client.publish(topic, payload, qos=qos, retain=retain)
        mid = str(info.mid)

        if wait_ack and qos >= 1:
            with self._lock:
                self._pubacks[info.mid] = evt  # type: ignore[assignment]
            try:
                if info.is_published():
                    evt.set()  # type: ignore[union-attr]
                if not evt.wait(timeout=timeout):  # type: ignore[union-attr]
                    raise TimeoutError(f"PUBACK not received mid={mid} topic={topic}")
            finally:
                with self._lock:
                    self._pubacks.pop(info.mid, None)
        return mid

    def acknowledge(self, mid: str) -> None:
        """
        Application-level ACK placeholder.

        For QoS 1 *publish*, broker PUBACK is handled by on_publish.
        For *subscribe* path: paho auto-ACKs after on_message returns.
        True "ACK only after DB commit" requires MQTT 5 manual ack or
        application buffer (gateway SQLite) which already withholds removal
        until publish succeeds. Documented limitation for MQTT 3.1.1.
        """
        pass

    def subscribe(self, topic_filter: str, callback: SubscriberCallback) -> None:
        self._subscribers.append((topic_filter, callback))
        if self.is_connected:
            self.client.subscribe(topic_filter, qos=1)

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        logger.info("MQTT connected rc=%s", reason_code)
        self._connected.set()
        for topic, _ in self._subscribers:
            client.subscribe(topic, qos=1)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        logger.warning("MQTT disconnected rc=%s – paho will auto-reconnect", reason_code)
        self._connected.clear()

    def _on_message(self, client, userdata, msg):
        matched = False
        for topic_filter, cb in self._subscribers:
            if self._topic_matches(topic_filter, msg.topic):
                matched = True
                try:
                    cb(msg.topic, msg.payload)
                except Exception:
                    trigger_recovery = False
                    with self._lock:
                        self._callback_failures += 1
                        self._consecutive_callback_failures += 1
                        detail = f"{msg.topic}:{msg.mid}"
                        self._callback_failure_details.append(detail)
                        if len(self._callback_failure_details) > 100:
                            self._callback_failure_details.pop(0)
                        if (
                            self._consecutive_callback_failures >= self._callback_failure_threshold
                            and not self._recovery_in_progress
                        ):
                            self._recovery_in_progress = True
                            self._reconnects_triggered += 1
                            trigger_recovery = True
                    logger.exception(
                        "Subscriber error on %s; leaving QoS message unacknowledged",
                        msg.topic,
                    )
                    # A persistent QoS session does not necessarily redeliver an
                    # unacknowledged message while this same connection stays alive.
                    # After a bounded failure threshold, a single supervised worker
                    # reconnects with exponential backoff. This avoids per-message
                    # reconnect storms while making the pending delivery recoverable.
                    if trigger_recovery:
                        threading.Thread(
                            target=self._recover_stalled_consumer,
                            name="mqtt-callback-recovery",
                            daemon=True,
                        ).start()
                    return
                with self._lock:
                    self._consecutive_callback_failures = 0
                self._callback_recovered.set()

        if not matched:
            logger.warning("Received MQTT message for unmatched topic %s", msg.topic)

        if msg.qos >= 1:
            rc = client.ack(msg.mid, msg.qos)
            if rc != self._mqtt.MQTT_ERR_SUCCESS:
                logger.error(
                    "MQTT acknowledgment failed mid=%s topic=%s rc=%s",
                    msg.mid,
                    msg.topic,
                    rc,
                )

    def _recover_stalled_consumer(self) -> None:
        """Reconnect once per failure episode until an unacked delivery succeeds."""
        delay = 1
        while not self._shutdown.is_set():
            self._callback_recovered.clear()
            try:
                # Force a new MQTT session transport while retaining clean_session=False.
                # The broker can then redeliver QoS 1 messages that were not ACKed.
                self.client.disconnect()
                self._connected.clear()
                if self._shutdown.wait(delay):
                    break
                # Re-enter Paho's asynchronous connection state while its existing
                # network loop is still running. Calling reconnect() from a separate
                # worker can race the loop thread and leave the session disconnected.
                self.client.connect_async(
                    self.config.mqtt_host,
                    self.config.mqtt_port,
                    keepalive=60,
                )
                if self._connected.wait(timeout=15):
                    if self._callback_recovered.wait(timeout=15):
                        with self._lock:
                            self._consecutive_callback_failures = 0
                            self._recovery_in_progress = False
                        logger.info("MQTT consumer recovered after callback failure")
                        return
                logger.warning("MQTT callback recovery did not reconnect; retrying")
            except Exception:
                logger.exception("MQTT callback recovery attempt failed")
            delay = min(120, delay * 2)
        with self._lock:
            self._recovery_in_progress = False

    @staticmethod
    def _topic_matches(topic_filter: str, topic: str) -> bool:
        """Minimal MQTT wildcard matcher for + and #."""
        if topic_filter == topic:
            return True
        filter_parts = topic_filter.split("/")
        topic_parts = topic.split("/")
        for i, part in enumerate(filter_parts):
            if part == "#":
                return i == len(filter_parts) - 1
            if i >= len(topic_parts):
                return False
            if part != "+" and part != topic_parts[i]:
                return False
        return len(filter_parts) == len(topic_parts)

    def callback_health(self) -> dict:
        with self._lock:
            failures = self._callback_failures
            details = list(self._callback_failure_details)
            consecutive = self._consecutive_callback_failures
            reconnects = self._reconnects_triggered
        return {
            "callback_failures": failures,
            "consecutive_callback_failures": consecutive,
            "reconnects_triggered": reconnects,
            "recent_failures": details,
        }

    def _on_publish(self, client, userdata, mid, reason_code=None, properties=None):
        with self._lock:
            evt = self._pubacks.get(mid)
            if evt:
                evt.set()


def create_transport(config: Optional[AppConfig] = None):
    """
    Factory: real MQTT when USE_INPROCESS_BUS=false, else in-process bus.
    """
    cfg = config or CONFIG
    if cfg.use_inprocess_bus:
        logger.info("Transport: in-process message bus")
        return get_bus()
    logger.info("Transport: Paho MQTT → %s:%s", cfg.mqtt_host, cfg.mqtt_port)
    role = __import__("os").environ.get("COLDCHAIN_MQTT_ROLE", "gateway")
    client = PahoMqttClient(cfg, role=role)
    client.connect()
    return client