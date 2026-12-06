"""
Ingestion Service.

- Subscribes to normalised sensor event topics
- Validates JSON / Pydantic schema + business rules
- Deduplicates by logical identity
- Persists raw → validated or quarantine
- Tracks metrics and lag
- Consumer-side retry queue for transient processing failures
  (covers the gap after MQTT PUBACK when gateway no longer holds the message)

On the in-process bus, a raised exception also keeps the gateway buffer pending.
On MQTT, protocol ACK is independent of this queue; this queue is the durable
recovery path for post-broker processing failures.
Ordering: spool is drained before DB retries; per-device sequence across the two
stores is not guaranteed after an outage (downstream dedupe remains authoritative).
"""

from __future__ import annotations

import json
import math
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from shared.config import AppConfig, CONFIG
from shared.virtual_clock import get_clock
from shared.logging_utils import setup_logger
from shared.message_bus import get_bus, InProcessMessageBus
from shared.message_envelope import (
    QualityStatus,
    SensorReadingEnvelope,
    SCHEMA_VERSION,
)
from database.db import Database
from shared.local_spool import LocalSpool

logger = setup_logger("ingestion")


def _safe_metric(db, field: str, lag_s=None) -> None:
    """Metrics must never block the recovery path (P1-01)."""
    try:
        if lag_s is None:
            db.increment_metric(field)
        else:
            db.increment_metric(field, lag_s=lag_s)
    except Exception as exc:
        logger.warning("metric %s failed (ignored): %s", field, exc)



class IngestionService:
    def __init__(
        self,
        config: Optional[AppConfig] = None,
        db: Optional[Database] = None,
        bus: Optional[InProcessMessageBus] = None,
        clock=None,
        alarm_engine=None,
    ) -> None:
        self.config = config or CONFIG
        self.db = db or Database(self.config)
        self.bus = bus or get_bus()
        self.clock = clock or get_clock()
        self.alarm_engine = alarm_engine
        spool_dir = getattr(self.config, "spool_dir", None) or str(
            Path(getattr(self.config, "data_dir", Path("/tmp/coldchain_data")))
            / "ingestion_spool"
        )
        self.spool = LocalSpool(str(spool_dir))
        self._subscribed = False
        self._retry_stop = threading.Event()
        self._retry_thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._subscribed:
            return
        self.bus.subscribe(self.config.topic_events, self._on_message)
        self._subscribed = True
        self._retry_stop.clear()
        self._retry_thread = threading.Thread(
            target=self._retry_loop, name="ingestion-retry", daemon=True
        )
        self._retry_thread.start()
        logger.info("Ingestion service subscribed to %s", self.config.topic_events)

    def stop(self) -> None:
        self._subscribed = False
        self._retry_stop.set()
        if self._retry_thread and self._retry_thread.is_alive():
            self._retry_thread.join(timeout=2.0)

    def _on_message(self, topic: str, payload: bytes) -> None:
        _safe_metric(self.db, "messages_received")
        try:
            data = json.loads(payload.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            self._safe_quarantine(
                reason=f"invalid_json: {exc}",
                payload=payload.decode("utf-8", errors="replace")[:2000],
                topic=topic,
            )
            _safe_metric(self.db, "messages_rejected")
            logger.warning("Rejected invalid JSON from %s", topic)
            return

        if not isinstance(data, dict):
            self._safe_quarantine(
                reason="payload_not_object",
                payload=str(data)[:2000],
                topic=topic,
            )
            _safe_metric(self.db, "messages_rejected")
            logger.warning("Rejected non-object JSON from %s", topic)
            return

        try:
            env = SensorReadingEnvelope.from_dict(data)
        except Exception as exc:
            self._safe_quarantine(
                reason=f"schema_validation: {exc}",
                payload=json.dumps(data)[:2000],
                topic=topic,
                msg_id=data.get("msg_id") if isinstance(data, dict) else None,
            )
            _safe_metric(self.db, "messages_rejected")
            logger.warning("Schema validation failed: %s", exc)
            return

        reject_reason = self._business_rules(env)
        if reject_reason:
            self._safe_quarantine(
                reason=reject_reason,
                payload=json.dumps(env.to_dict())[:2000],
                topic=topic,
                msg_id=env.msg_id,
                logical_identity=env.logical_identity,
                rule_id="business_rules",
            )
            _safe_metric(self.db, "messages_rejected")
            return

        try:
            self._persist_envelope(env)
        except Exception as exc:
            # Transient / operational failure after transport acceptance.
            logger.exception("Persist failed for %s – enqueue retry/spool", env.logical_identity)
            try:
                self.db.enqueue_ingestion_retry(
                    json.dumps(env.to_dict()),
                    topic=topic,
                    logical_identity=env.logical_identity,
                    msg_id=env.msg_id,
                    error=str(exc),
                )
            except Exception as enq_exc:
                # DB may be the thing that is down — fall back to local spool files.
                logger.error("Retry enqueue failed (%s); writing local spool", enq_exc)
                self.spool.write(
                    env.to_dict(),
                    topic=topic,
                    error=f"{exc} | enqueue: {enq_exc}",
                )
            # Keep the in-process gateway buffer as a second recovery copy.
            # MQTT uses manual subscriber ACK and may ACK after this durable
            # retry/spool write succeeds.
            if not getattr(self.bus, "supports_manual_ack", False):
                raise
            return

    def _persist_envelope(self, env: SensorReadingEnvelope) -> None:
        now = self.clock.now()
        lag_s = (now - env.event_timestamp).total_seconds()
        future_skew = float(getattr(self.config, "event_ts_future_skew_s", 300.0))
        past_skew = float(getattr(self.config, "event_ts_past_skew_s", 86400.0 * 7))

        # Plausibility gate: extreme future/past timestamps are quarantined and not
        # used for alarm evaluation (prevents F-001 last_eval_ts poisoning).
        if lag_s < -future_skew:
            try:
                self.db.record_quality_event(
                    device_id=env.device_id,
                    zone_id=env.zone_id,
                    event_timestamp=env.event_timestamp.isoformat().replace("+00:00", "Z"),
                    rule_id="future_timestamp",
                    severity="high",
                    reason_code="clock_skew_or_future_event",
                    observed_value=lag_s,
                    expected_condition=f"event_timestamp <= ingest_time + {future_skew}s",
                    logical_identity=env.logical_identity,
                )
            except Exception:
                logger.exception("future_timestamp quality event failed")
                _safe_metric(self.db, "quality_event_failures")
            self._safe_quarantine(
                reason="implausible_future_timestamp",
                payload=__import__("json").dumps(env.to_dict())[:2000],
                msg_id=env.msg_id,
                logical_identity=env.logical_identity,
                rule_id="future_timestamp",
            )
            _safe_metric(self.db, "messages_rejected")
            return
        if lag_s > past_skew:
            try:
                self.db.record_quality_event(
                    device_id=env.device_id,
                    zone_id=env.zone_id,
                    event_timestamp=env.event_timestamp.isoformat().replace("+00:00", "Z"),
                    rule_id="stale_event_timestamp",
                    severity="medium",
                    reason_code="event_too_old",
                    observed_value=lag_s,
                    expected_condition=f"lag_s <= {past_skew}",
                    logical_identity=env.logical_identity,
                )
            except Exception:
                logger.exception("stale_event_timestamp quality event failed")
            # Still persist old data for audit, but flag it; alarm engine has own guard

        if lag_s < 0:
            # Mild future within skew: record quality, clamp lag for metrics only
            try:
                self.db.record_quality_event(
                    device_id=env.device_id,
                    zone_id=env.zone_id,
                    event_timestamp=env.event_timestamp.isoformat().replace("+00:00", "Z"),
                    rule_id="mild_future_timestamp",
                    severity="low",
                    reason_code="clock_skew_within_tolerance",
                    observed_value=lag_s,
                    expected_condition="event_timestamp <= ingest_time",
                    logical_identity=env.logical_identity,
                )
            except Exception:
                logger.exception("mild_future_timestamp quality event failed")
            lag_s = 0.0

        inserted = self.db.persist_accepted_reading(env)
        if hasattr(self.db, "flush_pending_collision_quarantine"):
            self.db.flush_pending_collision_quarantine()
        if not inserted:
            _safe_metric(self.db, "duplicates")
            logger.debug("Duplicate logical identity %s", env.logical_identity)
            return

        # Invalid readings are atomically quarantined by persist_accepted_reading;
        # they must never enter quality/alarm evaluation as ordinary sensor input.
        if env.quality_status == QualityStatus.INVALID:
            _safe_metric(self.db, "messages_rejected")
        else:
            try:
                self._run_quality_rules(env)
            except Exception:
                logger.exception("Quality rules failed after persist for %s", env.logical_identity)
            _safe_metric(self.db, "messages_accepted", lag_s=lag_s)

        # Alarm eval outbox row was enqueued in the same DB transaction as persist.
        # Drain only in the background retry loop (do not couple ingestion latency to alarm engine).

    def _retry_loop(self) -> None:
        while not self._retry_stop.wait(float(getattr(self.config, "retry_loop_interval_s", 5.0))):
            try:
                self.process_retries(limit=getattr(self.config, "retry_batch_size", 50))
                self.process_alarm_outbox(limit=getattr(self.config, "retry_batch_size", 50))
            except Exception:
                logger.exception("Retry loop error")

    def process_retries(self, limit: int = 50) -> int:
        """Process due spool files and DB retries; drain in batches until idle."""
        ok = 0
        batch = limit or int(getattr(self.config, "retry_batch_size", 50))
        # Drain spool (due-only scan avoids not-due head-of-line starvation)
        idle_rounds = 0
        while idle_rounds < 2:
            progressed = 0
            for path in self.spool.list_due_files(limit=batch):
                item = self.spool.read(path)
                if not item:
                    continue
                if self.spool.is_expired(item):
                    self.spool.requeue_or_fail(path, item, "max_age_exceeded")
                    continue
                try:
                    payload = item.get("payload") or {}
                    record_type = payload.get("record_type", "quarantine" if payload.get("quarantine") else "sensor_reading")
                    if record_type == "quarantine":
                        if int(payload.get("record_version", 1)) != 1:
                            raise ValueError(f"unsupported quarantine spool version: {payload.get('record_version')}")
                        self.db.quarantine(
                            reason=str(payload["reason"]),
                            payload=payload.get("raw_payload", payload.get("payload")),
                            msg_id=payload.get("msg_id"),
                            logical_identity=payload.get("logical_identity"),
                            rule_id=payload.get("rule_id"),
                            record_id=payload.get("record_id"),
                        )
                        identity = payload.get("logical_identity") or payload.get("record_id")
                        logger.info("Quarantine spool replay OK id=%s file=%s", identity, path.name)
                    elif record_type == "sensor_reading":
                        env = SensorReadingEnvelope.from_dict(payload)
                        self._persist_envelope(env)
                        logger.info("Spool replay OK identity=%s file=%s", env.logical_identity, path.name)
                    else:
                        raise ValueError(f"unknown spool record_type: {record_type}")
                    self.spool.remove(path)
                    ok += 1
                    progressed += 1
                except Exception as exc:
                    logger.warning("Spool replay failed %s: %s", path, exc)
                    self.spool.requeue_or_fail(path, item, str(exc))
            if progressed == 0:
                idle_rounds += 1
            else:
                idle_rounds = 0

        # DB-backed retry queue (also batched)
        try:
            rows = self.db.fetch_pending_retries(limit=batch)
        except Exception as exc:
            logger.warning("Cannot fetch DB retries: %s", exc)
            return ok

        for row in rows:
            rid = row["id"]
            try:
                data = json.loads(row["payload_json"])
                env = SensorReadingEnvelope.from_dict(data)
                self._persist_envelope(env)
                self.db.mark_retry_attempt(rid, success=True)
                ok += 1
                logger.info("Retry succeeded id=%s identity=%s", rid, env.logical_identity)
            except Exception as exc:
                self.db.mark_retry_attempt(rid, error=str(exc), success=False)
                logger.warning("Retry failed id=%s: %s", rid, exc)
        return ok

    def _business_rules(self, env: SensorReadingEnvelope) -> Optional[str]:
        if env.schema_version != SCHEMA_VERSION:
            return f"unsupported_schema_version:{env.schema_version}"
        if env.temperature is not None and (
            math.isnan(env.temperature) or abs(env.temperature) > 100
        ):
            return "temperature_out_of_physical_range"
        if env.humidity is not None and (
            env.humidity < 0 or env.humidity > 100 or math.isnan(env.humidity)
        ):
            return "humidity_out_of_range"
        return None

    def _run_quality_rules(self, env: SensorReadingEnvelope) -> None:
        ts = env.event_timestamp.isoformat().replace("+00:00", "Z")
        if env.temperature is not None:
            zone_row = self.db.query(
                "SELECT upper_limit_c, lower_limit_c FROM zones WHERE zone_id=?",
                (env.zone_id,),
            )
            if zone_row:
                upper = zone_row[0]["upper_limit_c"]
                lower = zone_row[0]["lower_limit_c"]
                if env.temperature > upper + 2.0:
                    self.db.record_quality_event(
                        env.device_id,
                        env.zone_id,
                        ts,
                        rule_id="range_high",
                        severity="high",
                        reason_code="TEMP_ABOVE_LIMIT",
                        observed_value=env.temperature,
                        expected_condition=f"<= {upper}",
                        logical_identity=env.logical_identity,
                    )
                elif env.temperature < lower - 2.0:
                    self.db.record_quality_event(
                        env.device_id,
                        env.zone_id,
                        ts,
                        rule_id="range_low",
                        severity="high",
                        reason_code="TEMP_BELOW_LIMIT",
                        observed_value=env.temperature,
                        expected_condition=f">= {lower}",
                        logical_identity=env.logical_identity,
                    )

        lag = (self.clock.now() - env.event_timestamp).total_seconds()
        if lag > self.config.max_ingestion_lag_s:
            self.db.record_quality_event(
                env.device_id,
                env.zone_id,
                ts,
                rule_id="delayed_arrival",
                severity="medium",
                reason_code="DELAYED_MESSAGE",
                observed_value=lag,
                expected_condition=f"<= {self.config.max_ingestion_lag_s}s",
                logical_identity=env.logical_identity,
            )



    def _safe_quarantine(self, *, reason: str, payload: str, topic: str = "",
                         msg_id=None, logical_identity=None, rule_id: str = "") -> None:
        """Quarantine must not vanish if the DB is down — spool the rejection."""
        record_id = str(uuid.uuid4())
        try:
            self.db.quarantine(
                reason=reason,
                payload=payload,
                msg_id=msg_id,
                logical_identity=logical_identity,
                rule_id=rule_id or None,
                record_id=record_id,
            )
        except Exception as exc:
            logger.error("Quarantine DB failed (%s); spooling typed rejection", exc)
            try:
                self.spool.write(
                    {
                        "record_type": "quarantine",
                        "record_version": 1,
                        "record_id": record_id,
                        "reason": reason,
                        "raw_payload": payload[:4000],
                        "msg_id": msg_id,
                        "logical_identity": logical_identity,
                        "rule_id": rule_id or None,
                    },
                    topic=topic or "quarantine",
                    error=f"quarantine_db_failed: {exc}",
                )
            except Exception as spool_exc:
                logger.error("Spool also failed for quarantine: %s", spool_exc)
                raise

    def process_alarm_outbox(self, limit: int = 50) -> int:
        """Evaluate pending alarm_eval_outbox rows (idempotent per logical_identity)."""
        if self.alarm_engine is None:
            return 0
        try:
            rows = self.db.fetch_pending_alarm_evals(limit=limit)
        except Exception as exc:
            logger.warning("Cannot fetch alarm outbox: %s", exc)
            return 0
        ok = 0
        for row in rows:
            lid = row["logical_identity"]
            try:
                ts = row["event_timestamp"]
                if hasattr(ts, "isoformat"):
                    event_ts = ts
                else:
                    from datetime import datetime, timezone
                    s = str(ts).replace("Z", "+00:00")
                    event_ts = datetime.fromisoformat(s)
                    if event_ts.tzinfo is None:
                        event_ts = event_ts.replace(tzinfo=timezone.utc)
                self.alarm_engine.evaluate_reading(
                    row["device_id"],
                    row["zone_id"],
                    row["temperature"],
                    event_ts,
                    available=True,
                    quality_status=row.get("quality_status") or "OK",
                    boot_epoch=row.get("boot_epoch"),
                )
                self.db.mark_alarm_eval(lid, success=True)
                ok += 1
            except Exception as exc:
                logger.exception("Alarm outbox eval failed for %s", lid)
                self.db.mark_alarm_eval(lid, success=False, error=str(exc))
        return ok

    def process_payload_direct(self, payload: dict) -> str:
        """Synchronous helper for unit tests – returns outcome string."""
        data = json.dumps(payload).encode()
        self._on_message(self.config.topic_events, data)
        return "processed"
