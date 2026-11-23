"""
Edge Gateway – SQLite buffer + publish to MQTT / in-process bus.

Delivery guarantees (documented limitations):
- Messages are persisted to SQLite BEFORE publish attempt.
- Removal from buffer occurs only after the *transport* reports success:
  - In-process bus: after the subscriber callback returns without error
    (so a failed ingestion keeps the row pending for replay).
  - MQTT/Paho: after broker PUBACK (QoS 1). The MQTT subscriber manually ACKs
    only after callback success or durable retry/spool persistence.
- Does NOT guarantee exactly-once end-to-end; downstream must deduplicate
  by logical identity (device_id:boot_epoch:sequence_number).
- Broker outage before PUBACK → row stays pending and is replayed.
- Gateway removal after broker PUBACK does not prove a database commit. Failed
  consumer persistence remains unacknowledged at the broker; if retry and spool
  persistence also fail, QoS redelivery relies on the broker's persistent session.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, List, Optional

from shared.config import AppConfig, CONFIG
from shared.logging_utils import setup_logger
from shared.message_bus import get_bus, InProcessMessageBus
from shared.message_envelope import SensorReadingEnvelope

logger = setup_logger("gateway")


class EdgeGateway:
    def __init__(
        self,
        config: Optional[AppConfig] = None,
        bus: Optional[InProcessMessageBus] = None,
    ) -> None:
        self.config = config or CONFIG
        self.bus = bus or get_bus()
        self.db_path = Path(self.config.gateway_buffer_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._init_db()
        self.stats = {
            "received": 0,
            "buffered": 0,
            "published": 0,
            "failed_publish": 0,
            "replayed": 0,
        }

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pending_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    logical_identity TEXT NOT NULL UNIQUE,
                    msg_id TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    topic TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    attempts INTEGER DEFAULT 0,
                    last_attempt_at TEXT,
                    status TEXT DEFAULT 'pending'
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pending_status ON pending_messages(status)"
            )
            conn.commit()

    def receive(self, envelope: SensorReadingEnvelope) -> None:
        """Accept a normalised message, buffer it, then attempt publish."""
        with self._lock:
            self.stats["received"] += 1
            envelope.gateway_timestamp = datetime.now(timezone.utc)
            payload = json.dumps(envelope.to_dict())
            topic = self.config.topic_events
            identity = envelope.logical_identity

            try:
                with sqlite3.connect(self.db_path) as conn:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO pending_messages
                        (logical_identity, msg_id, payload, topic, created_at, status)
                        VALUES (?, ?, ?, ?, ?, 'pending')
                        """,
                        (
                            identity,
                            envelope.msg_id,
                            payload,
                            topic,
                            datetime.now(timezone.utc).isoformat(),
                        ),
                    )
                    conn.commit()
                self.stats["buffered"] += 1
            except Exception as exc:
                logger.error("Buffer write failed: %s", exc)
                raise

            # Immediate publish attempt
            self._try_publish_one(identity, topic, payload.encode())

    def _try_publish_one(self, identity: str, topic: str, payload: bytes) -> bool:
        if not self.bus.is_connected:
            return False
        try:
            mid = self.bus.publish(topic, payload, qos=1, retain=False, wait_ack=True)
            # ACK only after publish returned without subscriber failure.
            # If publish raises (e.g. ingestion/DB error in-process), message
            # stays status=pending for replay.
            self.bus.acknowledge(mid)  # no-op if bus already auto-acked on success
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "UPDATE pending_messages SET status='published', attempts=attempts+1, "
                    "last_attempt_at=? WHERE logical_identity=?",
                    (datetime.now(timezone.utc).isoformat(), identity),
                )
                conn.commit()
            self.stats["published"] += 1
            return True
        except Exception as exc:
            logger.warning("Publish failed for %s: %s", identity, exc)
            self.stats["failed_publish"] += 1
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "UPDATE pending_messages SET attempts=attempts+1, last_attempt_at=? "
                    "WHERE logical_identity=?",
                    (datetime.now(timezone.utc).isoformat(), identity),
                )
                conn.commit()
            return False

    def replay_pending(self) -> int:
        """Replay all pending messages (used after broker reconnect)."""
        count = 0
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT logical_identity, payload, topic FROM pending_messages "
                "WHERE status='pending' ORDER BY id"
            ).fetchall()
        for identity, payload, topic in rows:
            if self._try_publish_one(identity, topic, payload.encode()):
                count += 1
                self.stats["replayed"] += 1
        logger.info("Replayed %d pending messages", count)
        return count

    def pending_count(self) -> int:
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM pending_messages WHERE status='pending'"
            ).fetchone()
            return row[0] if row else 0

    def start_background_replay(self, interval_s: float = 5.0) -> None:
        def _loop() -> None:
            while not self._stop.is_set():
                if self.bus.is_connected and self.pending_count() > 0:
                    self.replay_pending()
                self._stop.wait(interval_s)

        self._worker = threading.Thread(target=_loop, daemon=True, name="gateway-replay")
        self._worker.start()

    def stop(self) -> None:
        self._stop.set()
        if self._worker:
            self._worker.join(timeout=2)

    def get_stats(self) -> dict:
        return {**self.stats, "pending": self.pending_count()}