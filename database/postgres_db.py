"""
PostgreSQL / TimescaleDB backend.

Requires a running TimescaleDB instance and COLDCHAIN_DB_URL.
Schema is applied from schema_postgres.sql on first connect.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Generator, List, Optional, Tuple

import psycopg2
from shared.backoff import retry_backoff_seconds
from psycopg2 import errors as pg_errors
import psycopg2.extras

from shared.config import AppConfig, CONFIG
from shared.logging_utils import setup_logger
from shared.message_envelope import SensorReadingEnvelope, identity_comparison_payload

logger = setup_logger("database.postgres")


class PostgresDatabase:
    """API-compatible with the SQLite Database class used by the application."""

    def __init__(self, dsn: str, config: Optional[AppConfig] = None) -> None:
        self.dsn = dsn
        self.config = config or CONFIG
        self._init_schema()
        self._seed()

    def _connect(self):
        conn = psycopg2.connect(self.dsn)
        conn.autocommit = False
        return conn

    @contextmanager
    def connection(self) -> Generator[Any, None, None]:
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _pg_sql(self, sql: str) -> str:
        """Translate SQLite-style placeholders and a few idioms to Postgres."""
        upper_sql = sql.upper()
        if "INSERT OR IGNORE INTO" in upper_sql or "INSERT OR REPLACE INTO" in upper_sql:
            raise ValueError(
                "SQLite INSERT OR IGNORE/REPLACE is unsupported by PostgreSQL; "
                "use an explicit ON CONFLICT clause"
            )
        s = sql.replace("?", "%s")
        return s

    def execute(self, sql: str, params: tuple = ()) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(self._pg_sql(sql), params)

    def _init_schema(self) -> None:

        schema_path = Path(__file__).parent / "schema_postgres.sql"
        sql = schema_path.read_text(encoding="utf-8")
        biz = Path(__file__).parent / "schema_business_postgres.sql"
        if biz.exists():
            sql = sql + "\n" + biz.read_text(encoding="utf-8")
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql)
        logger.info("Postgres schema applied")

    def _seed(self) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                for z in self.config.zones:
                    cur.execute(
                        """
                        INSERT INTO zones (zone_id, name, target_temp_c, upper_limit_c, lower_limit_c, humidity_target)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT (zone_id) DO NOTHING
                        """,
                        (z.zone_id, z.name, z.target_temp_c, z.upper_limit_c, z.lower_limit_c, z.humidity_target),
                    )
                for s in self.config.sensors:
                    cur.execute(
                        """
                        INSERT INTO devices (device_id, zone_id, ieee_address)
                        VALUES (%s, %s, %s) ON CONFLICT (device_id) DO NOTHING
                        """,
                        (s.device_id, s.zone_id, s.ieee_address),
                    )
                    cur.execute(
                        """
                        INSERT INTO device_status (device_id, available)
                        VALUES (%s, TRUE) ON CONFLICT (device_id) DO NOTHING
                        """,
                        (s.device_id,),
                    )
                for z in self.config.zones:
                    cur.execute(
                        """
                        INSERT INTO alarm_threshold_versions
                        (zone_id, high_temp_c, low_temp_c, hysteresis_c, delay_on_s, stale_s)
                        SELECT %s, %s, %s, 0.5, 30, 120
                        WHERE NOT EXISTS (
                            SELECT 1 FROM alarm_threshold_versions
                            WHERE zone_id=%s AND active_to IS NULL
                        )
                        """,
                        (z.zone_id, z.upper_limit_c, z.lower_limit_c, z.zone_id),
                    )

    def insert_raw(self, env: SensorReadingEnvelope) -> bool:
        identity = env.logical_identity
        canonical_payload = json.dumps(
            identity_comparison_payload(env), sort_keys=True, separators=(",", ":")
        )
        with self.connection() as conn:
            with conn.cursor() as cur:
                try:
                    # Identity table enforces dedup even when hypertable unique
                    # key must include event_timestamp.
                    cur.execute(
                        """
                        INSERT INTO message_identity
                        (logical_identity, device_id, boot_epoch, sequence_number, msg_id, payload_json)
                        VALUES (%s,%s,%s,%s,%s,%s::jsonb)
                        """,
                        (
                            identity,
                            env.device_id,
                            env.boot_epoch,
                            env.sequence_number,
                            env.msg_id,
                            canonical_payload,
                        ),
                    )
                    cur.execute(
                        """
                        INSERT INTO sensor_readings_raw
                        (logical_identity, msg_id, device_id, zone_id, boot_epoch,
                         sequence_number, event_timestamp, gateway_timestamp,
                         temperature, humidity, battery_level, quality_status,
                         source_type, payload_json)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                        """,
                        (
                            identity,
                            env.msg_id,
                            env.device_id,
                            env.zone_id,
                            env.boot_epoch,
                            env.sequence_number,
                            env.event_timestamp,
                            env.gateway_timestamp,
                            env.temperature,
                            env.humidity,
                            env.battery_level,
                            env.quality_status.value,
                            env.source_type.value,
                            json.dumps(env.to_dict()),
                        ),
                    )
                    # Liveness is event-time based and independent of boot/sequence ordering.
                    cur.execute(
                        """
                        UPDATE device_status SET
                            available=TRUE,
                            last_seen=GREATEST(COALESCE(last_seen, %s), %s),
                            updated_at=NOW()
                        WHERE device_id=%s
                        """,
                        (env.event_timestamp, env.event_timestamp, env.device_id),
                    )
                    # Battery/radio/sequence metadata follows only the monotonic device watermark.
                    cur.execute(
                        """
                        UPDATE device_status SET
                            battery_level=%s, lqi=%s, boot_epoch=%s, last_sequence=%s,
                            updated_at=NOW()
                        WHERE device_id=%s
                          AND (boot_epoch IS NULL OR boot_epoch < %s
                               OR (boot_epoch=%s AND COALESCE(last_sequence,-1)<=%s))
                        """,
                        (env.battery_level, env.lqi, env.boot_epoch, env.sequence_number,
                         env.device_id, env.boot_epoch, env.boot_epoch, env.sequence_number),
                    )
                    return True
                except psycopg2.IntegrityError as exc:
                    conn.rollback()
                    if isinstance(exc, pg_errors.UniqueViolation) or "unique" in str(exc).lower():
                        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur2:
                            cur2.execute(
                                "SELECT payload_json FROM message_identity WHERE logical_identity=%s",
                                (identity,),
                            )
                            row = cur2.fetchone()
                            if row is None:
                                # A different raw-table uniqueness violation is not
                                # silently reclassified as an identity duplicate.
                                raise
                            existing_payload = row["payload_json"]
                            if isinstance(existing_payload, str):
                                existing_payload = json.loads(existing_payload)
                            if existing_payload is not None and (
                                identity_comparison_payload(existing_payload)
                                != identity_comparison_payload(env)
                            ):
                                self.quarantine(
                                    reason="identity_collision",
                                    payload=json.dumps(env.to_dict())[:2000],
                                    msg_id=env.msg_id,
                                    logical_identity=identity,
                                    rule_id="identity_collision",
                                )
                                try:
                                    self.increment_metric("identity_collisions")
                                except Exception:
                                    logger.warning("identity_collisions metric failed", exc_info=True)
                        return False
                    raise

    def insert_validated(self, env: SensorReadingEnvelope) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO sensor_readings_validated
                    (logical_identity, device_id, zone_id, event_timestamp,
                     temperature, humidity, battery_level, quality_status)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT DO NOTHING
                    """,
                    (
                        env.logical_identity,
                        env.device_id,
                        env.zone_id,
                        env.event_timestamp,
                        env.temperature,
                        env.humidity,
                        env.battery_level,
                        env.quality_status.value,
                    ),
                )

    def quarantine(
        self,
        reason: str,
        payload: Optional[str] = None,
        msg_id: Optional[str] = None,
        logical_identity: Optional[str] = None,
        rule_id: Optional[str] = None,
        record_id: Optional[str] = None,
    ) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO message_quarantine
                    (msg_id, logical_identity, rejection_reason, payload_json, rule_id, record_id)
                    VALUES (%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (record_id) DO NOTHING
                    """,
                    (msg_id, logical_identity, reason, payload, rule_id, record_id),
                )

    def record_quality_event(
        self,
        device_id: str,
        zone_id: str,
        event_timestamp: str,
        rule_id: str,
        severity: str,
        reason_code: str,
        observed_value: Optional[float] = None,
        expected_condition: Optional[str] = None,
        logical_identity: Optional[str] = None,
    ) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO data_quality_events
                    (device_id, zone_id, event_timestamp, rule_id, severity,
                     observed_value, expected_condition, reason_code, logical_identity)
                    VALUES (%(device_id)s,%(zone_id)s,%(event_timestamp)s,%(rule_id)s,%(severity)s,
                            %(observed_value)s,%(expected_condition)s,%(reason_code)s,%(logical_identity)s)
                    """,
                    {
                        "device_id": device_id,
                        "zone_id": zone_id,
                        "event_timestamp": event_timestamp,
                        "rule_id": rule_id,
                        "severity": severity,
                        "reason_code": reason_code,
                        "observed_value": observed_value,
                        "expected_condition": expected_condition,
                        "logical_identity": logical_identity,
                    },
                )

    def get_active_threshold(self, zone_id: str) -> Optional[Any]:
        with self.connection() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT * FROM alarm_threshold_versions
                    WHERE zone_id=%s AND active_to IS NULL
                    ORDER BY version_id DESC LIMIT 1
                    """,
                    (zone_id,),
                )
                return cur.fetchone()

    def get_alarm_state(self, alarm_key: str) -> Optional[Any]:
        with self.connection() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT * FROM alarm_state WHERE alarm_key=%s", (alarm_key,))
                return cur.fetchone()

    def upsert_alarm_state(self, **kwargs: Any) -> None:
        """API-compatible with SQLite; preserves pending_since and last_event_ts."""
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO alarm_state
                    (alarm_key, device_id, zone_id, condition, state, threshold_version,
                     activated_at, cleared_at, acknowledged_at, pending_since, last_event_ts,
                     last_value, severity, updated_at)
                    VALUES (%(alarm_key)s,%(device_id)s,%(zone_id)s,%(condition)s,%(state)s,
                            %(threshold_version)s,%(activated_at)s,%(cleared_at)s,
                            %(acknowledged_at)s,%(pending_since)s,%(last_event_ts)s,
                            %(last_value)s,%(severity)s,NOW())
                    ON CONFLICT (alarm_key) DO UPDATE SET
                        state=EXCLUDED.state,
                        threshold_version=EXCLUDED.threshold_version,
                        activated_at=COALESCE(EXCLUDED.activated_at, alarm_state.activated_at),
                        cleared_at=EXCLUDED.cleared_at,
                        acknowledged_at=COALESCE(EXCLUDED.acknowledged_at, alarm_state.acknowledged_at),
                        pending_since=CASE
                            WHEN EXCLUDED.state='pending'
                            THEN COALESCE(alarm_state.pending_since, EXCLUDED.pending_since)
                            ELSE EXCLUDED.pending_since
                        END,
                        last_event_ts=CASE
                            WHEN EXCLUDED.last_event_ts IS NOT NULL
                             AND (alarm_state.last_event_ts IS NULL
                                  OR EXCLUDED.last_event_ts > alarm_state.last_event_ts)
                            THEN EXCLUDED.last_event_ts
                            ELSE alarm_state.last_event_ts
                        END,
                        last_value=EXCLUDED.last_value,
                        severity=EXCLUDED.severity,
                        updated_at=NOW()
                    """,
                    {
                        "activated_at": None,
                        "cleared_at": None,
                        "acknowledged_at": None,
                        "pending_since": None,
                        "last_event_ts": None,
                        **kwargs,
                    },
                )

    def commit_alarm_transition(
        self,
        *,
        alarm_key: str,
        device_id: str,
        zone_id: str,
        condition: str,
        state: str,
        event_type: str,
        value=None,
        threshold_version=None,
        severity: str = "high",
        event_timestamp=None,
        activated_at=None,
        cleared_at=None,
        pending_since=None,
        last_event_ts=None,
        notification_payload=None,
        notification_id=None,
    ) -> None:
        """One transaction: state + event + optional notification (matches SQLite)."""
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO alarm_state
                    (alarm_key, device_id, zone_id, condition, state, threshold_version,
                     activated_at, cleared_at, acknowledged_at, pending_since, last_event_ts,
                     last_value, severity, updated_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,NULL,%s,%s,%s,%s,NOW())
                    ON CONFLICT (alarm_key) DO UPDATE SET
                        state=EXCLUDED.state,
                        threshold_version=EXCLUDED.threshold_version,
                        activated_at=COALESCE(EXCLUDED.activated_at, alarm_state.activated_at),
                        cleared_at=EXCLUDED.cleared_at,
                        pending_since=CASE
                            WHEN EXCLUDED.state='pending'
                            THEN COALESCE(alarm_state.pending_since, EXCLUDED.pending_since)
                            ELSE EXCLUDED.pending_since
                        END,
                        last_event_ts=CASE
                            WHEN EXCLUDED.last_event_ts IS NOT NULL
                             AND (alarm_state.last_event_ts IS NULL
                                  OR EXCLUDED.last_event_ts > alarm_state.last_event_ts)
                            THEN EXCLUDED.last_event_ts
                            ELSE alarm_state.last_event_ts
                        END,
                        last_value=EXCLUDED.last_value,
                        severity=EXCLUDED.severity,
                        updated_at=NOW()
                    """,
                    (
                        alarm_key, device_id, zone_id, condition, state, threshold_version,
                        activated_at, cleared_at, pending_since, last_event_ts, value, severity,
                    ),
                )
                cur.execute(
                    """
                    INSERT INTO alarm_events
                    (alarm_key, device_id, zone_id, condition, event_type, event_timestamp,
                     value, threshold_version, severity, details)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT DO NOTHING
                    """,
                    (
                        alarm_key, device_id, zone_id, condition, event_type, event_timestamp,
                        value, threshold_version, severity, "",
                    ),
                )
                if notification_id and notification_payload is not None:
                    cur.execute(
                        """
                        INSERT INTO notification_outbox
                        (notification_id, alarm_key, channel, payload_json, status)
                        VALUES (%s,%s,'email',%s,'pending')
                        ON CONFLICT (notification_id) DO NOTHING
                        """,
                        (notification_id, alarm_key, json.dumps(notification_payload)),
                    )
                if event_type in ("activated", "cleared") and condition in (
                    "high_temperature",
                    "low_temperature",
                ):
                    import uuid as _uuid
                    idem = f"{alarm_key}|{event_type}|{event_timestamp}"
                    cur.execute(
                        """
                        INSERT INTO alarm_lifecycle_outbox
                        (event_id, idempotency_key, alarm_key, device_id, zone_id, condition,
                         event_type, occurred_at, status, severity)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'PENDING',%s)
                        ON CONFLICT (idempotency_key) DO NOTHING
                        RETURNING event_id
                        """,
                        (
                            f"alo-{_uuid.uuid4().hex[:16]}", idem, alarm_key, device_id,
                            zone_id, condition, event_type, event_timestamp, severity,
                        ),
                    )
                    if cur.fetchone() is None:
                        cur.execute(
                            """
                            SELECT 1 FROM alarm_lifecycle_outbox
                            WHERE idempotency_key=%s AND alarm_key=%s AND device_id=%s
                              AND zone_id=%s AND condition=%s AND event_type=%s
                              AND occurred_at=%s AND severity IS NOT DISTINCT FROM %s
                            """,
                            (idem, alarm_key, device_id, zone_id, condition, event_type,
                             event_timestamp, severity),
                        )
                        if cur.fetchone() is None:
                            raise ValueError(f"Lifecycle outbox idempotency collision for {idem}")

    def insert_alarm_event(
        self,
        alarm_key: str,
        device_id: str,
        zone_id: str,
        condition: str,
        event_type: str,
        value=None,
        threshold_version=None,
        severity: str = "high",
        details: str = "",
        event_timestamp=None,
        **kwargs: Any,
    ) -> None:
        """API-compatible with SQLite Database.insert_alarm_event (positional)."""
        ts = event_timestamp or kwargs.get("event_timestamp") or datetime.now(timezone.utc)
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO alarm_events
                    (alarm_key, device_id, zone_id, condition, event_type, event_timestamp,
                     value, threshold_version, severity, details)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    """,
                    (
                        alarm_key,
                        device_id,
                        zone_id,
                        condition,
                        event_type,
                        ts,
                        value if value is not None else kwargs.get("value"),
                        threshold_version if threshold_version is not None else kwargs.get("threshold_version"),
                        severity,
                        details or kwargs.get("details") or "",
                    ),
                )

    def enqueue_notification(
        self,
        notification_id: str,
        payload: dict,
        alarm_key: Optional[str] = None,
        channel: str = "email",
    ) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO notification_outbox
                    (notification_id, alarm_key, channel, payload_json, status)
                    VALUES (%s,%s,%s,%s,'pending')
                    ON CONFLICT (notification_id) DO NOTHING
                    """,
                    (notification_id, alarm_key, channel, json.dumps(payload)),
                )

    def increment_metric(self, field: str, lag_s: Optional[float] = None) -> None:
        bucket = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        allowed = {
            "messages_received",
            "messages_accepted",
            "messages_rejected",
            "duplicates",
            "processing_failures",
            "identity_collisions",
        }
        if field not in allowed:
            return
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO ingestion_metrics (bucket_start, messages_received)
                    VALUES (%s, 0) ON CONFLICT (bucket_start) DO NOTHING
                    """,
                    (bucket,),
                )
                cur.execute(
                    f"UPDATE ingestion_metrics SET {field} = {field} + 1 WHERE bucket_start=%s",
                    (bucket,),
                )
                if lag_s is not None:
                    cur.execute(
                        """
                        UPDATE ingestion_metrics SET
                            avg_lag_s = COALESCE((avg_lag_s + %s) / 2.0, %s),
                            max_lag_s = GREATEST(COALESCE(max_lag_s, 0), %s)
                        WHERE bucket_start=%s
                        """,
                        (lag_s, lag_s, lag_s, bucket),
                    )


    def persist_accepted_reading(self, env: SensorReadingEnvelope) -> bool:
        """Single transaction: message_identity + raw + validated (if not INVALID)."""
        identity = env.logical_identity
        canonical_payload = json.dumps(
            identity_comparison_payload(env), sort_keys=True, separators=(",", ":")
        )
        with self.connection() as conn:
            with conn.cursor() as cur:
                try:
                    cur.execute(
                        """
                        INSERT INTO message_identity
                        (logical_identity, device_id, boot_epoch, sequence_number, msg_id, payload_json)
                        VALUES (%s,%s,%s,%s,%s,%s::jsonb)
                        """,
                        (
                            identity, env.device_id, env.boot_epoch, env.sequence_number,
                            env.msg_id, canonical_payload,
                        ),
                    )
                    cur.execute(
                        """
                        INSERT INTO sensor_readings_raw
                        (logical_identity, msg_id, device_id, zone_id, boot_epoch,
                         sequence_number, event_timestamp, gateway_timestamp,
                         temperature, humidity, battery_level, quality_status,
                         source_type, payload_json)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                        """,
                        (
                            identity, env.msg_id, env.device_id, env.zone_id,
                            env.boot_epoch, env.sequence_number,
                            env.event_timestamp, env.gateway_timestamp,
                            env.temperature, env.humidity, env.battery_level,
                            env.quality_status.value, env.source_type.value,
                            json.dumps(env.to_dict()),
                        ),
                    )
                    # Even a late-arriving older-boot reading advances liveness to its
                    # event time, but never regresses boot/sequence metadata.
                    cur.execute(
                        """
                        UPDATE device_status SET
                            available=TRUE,
                            last_seen=GREATEST(COALESCE(last_seen, %s), %s),
                            updated_at=NOW()
                        WHERE device_id=%s
                        """,
                        (env.event_timestamp, env.event_timestamp, env.device_id),
                    )
                    cur.execute(
                        """
                        UPDATE device_status SET
                            battery_level=%s, lqi=%s, boot_epoch=%s, last_sequence=%s,
                            updated_at=NOW()
                        WHERE device_id=%s
                          AND (boot_epoch IS NULL OR boot_epoch < %s
                               OR (boot_epoch=%s AND COALESCE(last_sequence,-1)<=%s))
                        """,
                        (env.battery_level, env.lqi, env.boot_epoch, env.sequence_number,
                         env.device_id, env.boot_epoch, env.boot_epoch, env.sequence_number),
                    )
                    if env.quality_status.value != "INVALID":
                        cur.execute(
                            """
                            INSERT INTO sensor_readings_validated
                            (logical_identity, device_id, zone_id, event_timestamp,
                             temperature, humidity, battery_level, quality_status)
                            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                            ON CONFLICT DO NOTHING
                            """,
                            (
                                identity, env.device_id, env.zone_id, env.event_timestamp,
                                env.temperature, env.humidity, env.battery_level,
                                env.quality_status.value,
                            ),
                        )
                    if env.quality_status.value == "INVALID":
                        # Raw evidence and its quarantine disposition commit or roll back together.
                        cur.execute(
                            """
                            INSERT INTO message_quarantine
                            (msg_id, logical_identity, rejection_reason, payload_json, rule_id, record_id)
                            VALUES (%s,%s,%s,%s,%s,%s)
                            ON CONFLICT (record_id) DO NOTHING
                            """,
                            (
                                env.msg_id, identity, "quality_status_invalid",
                                json.dumps(env.to_dict()), "quality_status",
                                f"quality-status:{identity}",
                            ),
                        )
                    # Preserve the quality status for AlarmEngine: INVALID data must
                    # not create temperature alarms, but does create invalid_measurement.
                    cur.execute(
                        """
                        INSERT INTO alarm_eval_outbox
                        (logical_identity, device_id, zone_id, event_timestamp, temperature,
                         quality_status, boot_epoch, status, attempts, created_at, updated_at)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,'pending',0,NOW(),NOW())
                        ON CONFLICT (logical_identity) DO NOTHING
                        """,
                        (
                            identity, env.device_id, env.zone_id, env.event_timestamp,
                            env.temperature, env.quality_status.value, env.boot_epoch,
                        ),
                    )
                    return True
                except psycopg2.IntegrityError as exc:
                    conn.rollback()
                    if isinstance(exc, pg_errors.UniqueViolation) or "unique" in str(exc).lower():
                        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur2:
                            cur2.execute(
                                "SELECT payload_json FROM message_identity WHERE logical_identity=%s",
                                (identity,),
                            )
                            row = cur2.fetchone()
                            if row is None:
                                # A different raw-table uniqueness violation is not
                                # silently reclassified as an identity duplicate.
                                raise
                            existing_payload = row["payload_json"]
                            if isinstance(existing_payload, str):
                                existing_payload = json.loads(existing_payload)
                            if existing_payload is not None and (
                                identity_comparison_payload(existing_payload)
                                != identity_comparison_payload(env)
                            ):
                                self.quarantine(
                                    reason="identity_collision",
                                    payload=json.dumps(env.to_dict())[:2000],
                                    msg_id=env.msg_id,
                                    logical_identity=identity,
                                    rule_id="identity_collision",
                                )
                                try:
                                    self.increment_metric("identity_collisions")
                                except Exception:
                                    logger.warning("identity_collisions metric failed", exc_info=True)
                        return False
                    raise

    def enqueue_ingestion_retry(
        self,
        payload_json: str,
        *,
        topic: str = "",
        logical_identity: Optional[str] = None,
        msg_id: Optional[str] = None,
        error: str = "",
        max_attempts: int = 12,
    ) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                # Unique pending identity index; ON CONFLICT updates error text
                cur.execute(
                    """
                    INSERT INTO ingestion_retry_queue
                    (logical_identity, msg_id, payload_json, topic, attempts, max_attempts,
                     last_error, status, next_attempt_at, created_at, updated_at)
                    VALUES (%s,%s,%s,%s,0,%s,%s,'pending',NOW(),NOW(),NOW())
                    ON CONFLICT (logical_identity) WHERE (status = 'pending' AND logical_identity IS NOT NULL)
                    DO UPDATE SET last_error = EXCLUDED.last_error, updated_at = NOW(),
                                  payload_json = EXCLUDED.payload_json
                    """,
                    (logical_identity, msg_id, payload_json, topic, max_attempts, error[:500]),
                )

    def fetch_pending_retries(self, limit: int = 20) -> List[Any]:
        with self.connection() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT * FROM ingestion_retry_queue
                    WHERE status='pending' AND (next_attempt_at IS NULL OR next_attempt_at <= NOW())
                    ORDER BY id ASC LIMIT %s
                    """,
                    (limit,),
                )
                return cur.fetchall()

    def mark_retry_attempt(self, retry_id: int, error: Optional[str] = None, *, success: bool = False) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT attempts, max_attempts FROM ingestion_retry_queue WHERE id=%s",
                    (retry_id,),
                )
                row = cur.fetchone()
                if not row:
                    return
                attempts = int(row[0]) + 1
                max_attempts = int(row[1])
                if success:
                    cur.execute(
                        "UPDATE ingestion_retry_queue SET status='done', attempts=%s, updated_at=NOW() WHERE id=%s",
                        (attempts, retry_id),
                    )
                elif attempts >= max_attempts:
                    cur.execute(
                        "UPDATE ingestion_retry_queue SET status='failed', attempts=%s, last_error=%s, updated_at=NOW() WHERE id=%s",
                        (attempts, (error or "")[:500], retry_id),
                    )
                else:
                    delay = retry_backoff_seconds(attempts)
                    cur.execute(
                        """
                        UPDATE ingestion_retry_queue SET status='pending', attempts=%s, last_error=%s,
                        next_attempt_at=NOW() + make_interval(secs => %s), updated_at=NOW()
                        WHERE id=%s
                        """,
                        (attempts, (error or "")[:500], delay, retry_id),
                    )

    def count_retries(self, status: str = "pending") -> int:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COUNT(*) FROM ingestion_retry_queue WHERE status=%s",
                    (status,),
                )
                return int(cur.fetchone()[0])


    def fetch_pending_alarm_evals(
        self, limit: int = 50, *, lease_seconds: int = 300
    ) -> List[Any]:
        with self.connection() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    """
                    UPDATE alarm_eval_outbox
                    SET status='pending', claimed_at=NULL, updated_at=NOW()
                    WHERE status='claimed'
                      AND (claimed_at IS NULL OR claimed_at < NOW() - (%s || ' seconds')::interval)
                    """,
                    (str(int(lease_seconds)),),
                )
                cur.execute(
                    """
                    UPDATE alarm_eval_outbox SET status='claimed', claimed_at=NOW(), updated_at=NOW()
                    WHERE id IN (
                        SELECT id FROM alarm_eval_outbox
                        WHERE status='pending'
                        ORDER BY id ASC LIMIT %s
                        FOR UPDATE SKIP LOCKED
                    )
                    RETURNING *
                    """,
                    (limit,),
                )
                return cur.fetchall()

    def mark_alarm_eval(self, logical_identity: str, *, success: bool, error: str = "") -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                if success:
                    cur.execute(
                        """
                        UPDATE alarm_eval_outbox
                        SET status='done', updated_at=NOW(), last_error=NULL
                        WHERE logical_identity=%s
                          AND status IN ('pending','claimed')
                        """,
                        (logical_identity,),
                    )
                else:
                    cur.execute(
                        """
                        UPDATE alarm_eval_outbox
                        SET attempts=attempts+1,
                            last_error=%s,
                            updated_at=NOW(),
                            status=CASE WHEN attempts+1 >= 12 THEN 'failed' ELSE 'pending' END
                        WHERE logical_identity=%s
                          AND status IN ('pending','claimed')
                        """,
                        (error[:500], logical_identity),
                    )

    def count_alarm_evals(self, status: str = "pending") -> int:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COUNT(*) FROM alarm_eval_outbox WHERE status=%s",
                    (status,),
                )
                return int(cur.fetchone()[0])

    def count_raw(self) -> int:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM sensor_readings_raw")
                return cur.fetchone()[0]

    def count_validated(self) -> int:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM sensor_readings_validated")
                return cur.fetchone()[0]

    def count_quarantine(self) -> int:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM message_quarantine")
                return cur.fetchone()[0]

    def insert_ground_truth(self, events: List[dict]) -> None:
        with self.connection() as conn:
            with conn.cursor() as cur:
                for e in events:
                    cur.execute(
                        """
                        INSERT INTO ground_truth_events
                        (scenario_id, device_id, zone_id, fault_type, start_time, end_time,
                         expected_abnormal_interval_s, expected_alarm_condition, severity, notes)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                        """,
                        (
                            e["scenario_id"],
                            e["device_id"],
                            e["zone_id"],
                            e["fault_type"],
                            e["start_time"],
                            e.get("end_time"),
                            e.get("expected_abnormal_interval_s"),
                            e.get("expected_alarm_condition"),
                            e.get("severity"),
                            e.get("notes", ""),
                        ),
                    )

    def query(self, sql: str, params: Tuple = ()) -> List[Any]:
        # Convert SQLite-style ? placeholders to %s for callers that still use ?
        pg_sql = sql.replace("?", "%s")
        with self.connection() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(pg_sql, params)
                return cur.fetchall()