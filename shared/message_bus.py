"""
In-process message bus that emulates MQTT QoS 1 semantics for local development
and automated testing when a real Mosquitto broker is unavailable.

Documented limitation: this is NOT a production MQTT broker. Topic wildcards
are simplified; persistence is in-memory + optional file journal.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set


@dataclass
class BusMessage:
    topic: str
    payload: bytes
    qos: int = 1
    retain: bool = False
    mid: str = field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: float = field(default_factory=time.time)


SubscriberCallback = Callable[[str, bytes], None]


class InProcessMessageBus:
    """Thread-safe pub/sub bus with simple QoS-1 style ACK tracking."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._subscribers: Dict[str, List[SubscriberCallback]] = defaultdict(list)
        self._retained: Dict[str, BusMessage] = {}
        self._pending_acks: Dict[str, BusMessage] = {}
        self._stats = {
            "published": 0,
            "delivered": 0,
            "acked": 0,
            "delivery_errors": 0,
        }
        self._connected = True

    def connect(self) -> None:
        with self._lock:
            self._connected = True

    def disconnect(self) -> None:
        with self._lock:
            self._connected = False

    @property
    def is_connected(self) -> bool:
        with self._lock:
            return self._connected

    def publish(
        self,
        topic: str,
        payload: bytes,
        qos: int = 1,
        retain: bool = False,
        wait_ack: bool = False,
        timeout: float = 5.0,
    ) -> str:
        """Publish a message. Returns message id. If wait_ack, blocks until ACK."""
        if not self.is_connected:
            raise ConnectionError("Message bus not connected")

        msg = BusMessage(topic=topic, payload=payload, qos=qos, retain=retain)
        with self._lock:
            self._stats["published"] += 1
            if retain:
                self._retained[topic] = msg
            if qos >= 1:
                self._pending_acks[msg.mid] = msg

            # Deliver to matching subscribers.
            # If any subscriber raises, record failure and re-raise AFTER release
            # so the gateway does NOT ACK / delete the buffered message.
            delivery_errors: list[BaseException] = []
            for pattern, callbacks in list(self._subscribers.items()):
                if self._topic_match(pattern, topic):
                    for cb in callbacks:
                        try:
                            cb(topic, payload)
                            self._stats["delivered"] += 1
                        except Exception as exc:
                            self._stats["delivery_errors"] = (
                                self._stats.get("delivery_errors", 0) + 1
                            )
                            delivery_errors.append(exc)

        if delivery_errors:
            # Failed delivery is not an ACK. Drop the mid so pending_acks cannot leak
            # across repeated failures (gateway also keeps SQLite buffer pending).
            with self._lock:
                self._pending_acks.pop(msg.mid, None)
                self._stats["nacked"] = self._stats.get("nacked", 0) + 1
            raise RuntimeError(
                f"subscriber_delivery_failed: {delivery_errors[0]!r}"
            ) from delivery_errors[0]

        # Synchronous in-process delivery succeeded → treat as PUBACK equivalent
        # so wait_ack does not deadlock waiting for gateway.acknowledge().
        if qos >= 1:
            with self._lock:
                if msg.mid in self._pending_acks:
                    del self._pending_acks[msg.mid]
                    self._stats["acked"] += 1

        if wait_ack and qos >= 1:
            deadline = time.time() + timeout
            while time.time() < deadline:
                with self._lock:
                    if msg.mid not in self._pending_acks:
                        return msg.mid
                time.sleep(0.01)
            # Timeout – leave in pending for later ACK
        return msg.mid

    def acknowledge(self, mid: str) -> None:
        with self._lock:
            if mid in self._pending_acks:
                del self._pending_acks[mid]
                self._stats["acked"] += 1

    def subscribe(self, topic_filter: str, callback: SubscriberCallback) -> None:
        with self._lock:
            self._subscribers[topic_filter].append(callback)
            # Deliver retained messages matching the filter
            for topic, msg in list(self._retained.items()):
                if self._topic_match(topic_filter, topic):
                    try:
                        callback(topic, msg.payload)
                    except Exception as exc:
                        # Retained delivery failure must not be silent
                        self._stats["retained_delivery_errors"] = (
                            self._stats.get("retained_delivery_errors", 0) + 1
                        )
                        # Avoid import cycle; stderr is enough for local bus
                        import logging
                        logging.getLogger("message_bus").warning(
                            "retained delivery failed topic=%s: %s", topic, exc
                        )

    def unsubscribe(self, topic_filter: str, callback: SubscriberCallback) -> None:
        with self._lock:
            if topic_filter in self._subscribers:
                self._subscribers[topic_filter] = [
                    c for c in self._subscribers[topic_filter] if c is not callback
                ]

    def get_stats(self) -> Dict[str, int]:
        with self._lock:
            return dict(self._stats)

    def pending_count(self) -> int:
        with self._lock:
            return len(self._pending_acks)

    @staticmethod
    def _topic_match(filter_: str, topic: str) -> bool:
        """Simplified MQTT topic matching (supports + and #)."""
        if filter_ == "#":
            return True
        f_parts = filter_.split("/")
        t_parts = topic.split("/")
        for i, fp in enumerate(f_parts):
            if fp == "#":
                return True
            if i >= len(t_parts):
                return False
            if fp == "+":
                continue
            if fp != t_parts[i]:
                return False
        return len(f_parts) == len(t_parts)


# Global singleton used when USE_INPROCESS_BUS=True
_BUS: Optional[InProcessMessageBus] = None
_BUS_LOCK = threading.Lock()


def get_bus() -> InProcessMessageBus:
    global _BUS
    with _BUS_LOCK:
        if _BUS is None:
            _BUS = InProcessMessageBus()
        return _BUS


def reset_bus() -> None:
    global _BUS
    with _BUS_LOCK:
        _BUS = InProcessMessageBus()