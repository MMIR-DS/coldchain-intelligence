"""
Database access layer – SQLite implementation of the ColdChain schema.
Designed so that a TimescaleDB backend can be swapped later with minimal changes.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional, Tuple

from shared.config import AppConfig, CONFIG
from shared.logging_utils import setup_logger
from shared.message_envelope import SensorReadingEnvelope, identity_comparison_payload
from shared.virtual_clock import get_clock
from shared.backoff import retry_backoff_seconds

logger = setup_logger("database")


def _is_unique_violation(exc: BaseException) -> bool:
    """True only for unique-constraint violations (SQLite / Postgres)."""
    # SQLite 3.11+ exposes sqlite_errorcode when available
    code = getattr(exc, "sqlite_errorcode", None)
    if code is not None:
        # SQLITE_CONSTRAINT_UNIQUE = 2067, SQLITE_CONSTRAINT_PRIMARYKEY = 1555
        if code in (2067, 1555):
            return True
        # Generic SQLITE_CONSTRAINT = 19 — fall through to message check
    # psycopg2 UniqueViolation
    try:
        from psycopg2 import errors as pg_errors  # type: ignore

        if isinstance(exc, pg_errors.UniqueViolation):
            return True
    except Exception:
        pass
    msg = str(exc).lower()
    return "unique" in msg or "duplicate key" in msg




class Database:
    def __init__(self, config: Optional[AppConfig] = None) -> None:
        self.config = config or CONFIG
        self.db_path = Path(self.config.sqlite_db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._pending_collision_quarantine = None
        self._init_schema()

    def _init_schema(self) -> None:
        schema_path = Path(__file__).parent / "schema.sql"
        with self.connection() as conn:
            conn.executescript(schema_path.read_text(encoding="utf-8"))
            # Lightweight migrations for existing demo DBs
            cols = {r[1] for r in conn.execute("PRAGMA table_info(alarm_state)").fetchall()}
            if "last_event_ts" not in cols:
                conn.execute("ALTER TABLE alarm_state ADD COLUMN last_event_ts TEXT")
            aeo = {r[1] for r in conn.execute("PRAGMA table_info(alarm_eval_outbox)").fetchall()}
            if "claimed_at" not in aeo:
                conn.execute("ALTER TABLE alarm_eval_outbox ADD COLUMN claimed_at TEXT")
            if "boot_epoch" not in aeo:
                conn.execute("ALTER TABLE alarm_eval_outbox ADD COLUMN boot_epoch INTEGER")
            try:
                bic = {r[1] for r in conn.execute("PRAGMA table_info(business_impact_records)").fetchall()}
                if bic and "disposition_id" not in bic:
                    conn.execute("ALTER TABLE business_impact_records ADD COLUMN disposition_id TEXT")
            except Exception:
                pass
            try:
                exp_cols = {r[1] for r in conn.execute("PRAGMA table_info(excursion_lot_exposures)").fetchall()}
                if exp_cols and "known_at" not in exp_cols:
                    conn.execute("ALTER TABLE excursion_lot_exposures ADD COLUMN known_at TEXT")
            except Exception:
                pass
            # Ensure lifecycle outbox exists even before migrations runner
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS alarm_lifecycle_outbox (
                    event_id          TEXT PRIMARY KEY,
                    idempotency_key   TEXT NOT NULL UNIQUE,
                    alarm_key         TEXT NOT NULL,
                    device_id         TEXT NOT NULL,
                    zone_id           TEXT NOT NULL,
                    condition         TEXT NOT NULL,
                    event_type        TEXT NOT NULL,
                    occurred_at       TEXT NOT NULL,
                    recorded_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                    status            TEXT NOT NULL DEFAULT 'PENDING',
                    attempt_count     INTEGER NOT NULL DEFAULT 0,
                    last_error        TEXT,
                    processed_at      TEXT,
                    claimed_at        TEXT,
                    next_retry_at     TEXT,
                    severity          TEXT
                )
                """
            )
            qcols = {r[1] for r in conn.execute("PRAGMA table_info(message_quarantine)").fetchall()}
            if "record_id" not in qcols:
                conn.execute("ALTER TABLE message_quarantine ADD COLUMN record_id TEXT")
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_message_quarantine_record_id ON message_quarantine(record_id)")
            self._seed_zones_devices(conn)
            biz = Path(__file__).parent / "schema_business.sql"
            if biz.exists():
                conn.executescript(biz.read_text(encoding="utf-8"))
            # Versioned migration markers (idempotent)
            try:
                from database.migrate import apply_pending
                apply_pending(conn, business_schema=None)
            except Exception as mig_exc:
                logger.warning("Migration runner: %s", mig_exc)
            if biz.exists() and getattr(self.config, "demo_mode", True):
                self._seed_business_demo(conn)
            elif biz.exists():
                logger.info("DEMO_MODE disabled — skipping business demo seed")
        logger.info("Database initialised at %s", self.db_path)


    def _seed_business_demo(self, conn: sqlite3.Connection) -> None:
        """Minimal demo master data for BI layer (idempotent)."""
        conn.execute(
            "INSERT OR IGNORE INTO sites (site_id, name, currency) VALUES ('site-1', 'Demo Cold Store', 'USD')"
        )
        conn.execute(
            "INSERT OR IGNORE INTO products (product_id, sku, name, base_unit) VALUES ('prod-dairy-1', 'DAIRY-001', 'Chilled Dairy Mix', 'kg')"
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO product_cost_history
            (product_id, unit_cost_minor, currency, valid_from, valid_to)
            VALUES ('prod-dairy-1', 250, 'USD', '2026-01-01T00:00:00Z', NULL)
            """
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO product_temperature_rules
            (product_id, min_temp_c, max_temp_c, valid_from, valid_to, version)
            VALUES ('prod-dairy-1', -2.0, 4.0, '2026-01-01T00:00:00Z', NULL, 1)
            """
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO product_lots (lot_id, product_id, site_id, opened_at, status)
            VALUES ('LOT-001', 'prod-dairy-1', 'site-1', '2026-11-05T08:00:00Z', 'open')
            """
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO financial_assumptions
            (assumption_id, name, version, params_json, valid_from, valid_to)
            VALUES ('fa-expected-loss-v1', 'expected_loss_fraction', '1.0',
                    '{"expected_loss_fraction": 0.15}', '2026-01-01T00:00:00Z', NULL)
            """
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO inventory_movements
            (movement_id, lot_id, movement_type, quantity, unit, from_zone_id, to_zone_id,
             occurred_at, recorded_at, external_ref, notes)
            VALUES
            ('mv-open-1', 'LOT-001', 'OPENING', 100.0, 'kg', NULL, 'zone-1',
             '2026-11-05T08:00:00Z', '2026-11-05T08:01:00Z', 'ext-open-1', 'opening stock'),
            ('mv-rcp-1', 'LOT-001', 'RECEIPT', 50.0, 'kg', NULL, 'zone-1',
             '2026-11-05T09:00:00Z', '2026-11-05T09:05:00Z', 'ext-rcp-1', 'receipt'),
            ('mv-tr-1', 'LOT-001', 'TRANSFER', 20.0, 'kg', 'zone-1', 'zone-2',
             '2026-11-05T10:00:00Z', '2026-11-05T10:01:00Z', 'ext-tr-1', 'transfer to zone-2')
            """
        )

    def _seed_zones_devices(self, conn: sqlite3.Connection) -> None:
        for z in self.config.zones:
            conn.execute(
                """
                INSERT OR IGNORE INTO zones
                (zone_id, name, target_temp_c, upper_limit_c, lower_limit_c, humidity_target)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (z.zone_id, z.name, z.target_temp_c, z.upper_limit_c, z.lower_limit_c, z.humidity_target),
            )
        for s in self.config.sensors:
            conn.execute(
                """
                INSERT OR IGNORE INTO devices (device_id, zone_id, ieee_address)
                VALUES (?, ?, ?)
                """,
                (s.device_id, s.zone_id, s.ieee_address),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO device_status (device_id, available)
                VALUES (?, 1)
                """,
                (s.device_id,),
            )
        # Default alarm thresholds
        for z in self.config.zones:
            conn.execute(
                """
                INSERT OR IGNORE INTO alarm_threshold_versions
                (zone_id, high_temp_c, low_temp_c, hysteresis_c, delay_on_s, stale_s)
                SELECT ?, ?, ?, 0.5, 30, 120
                WHERE NOT EXISTS (
                    SELECT 1 FROM alarm_threshold_versions WHERE zone_id=? AND active_to IS NULL
                )
                """,
                (z.zone_id, z.upper_limit_c, z.lower_limit_c, z.zone_id),
            )
        conn.commit()

    @contextmanager
    def connection(self) -> Generator[sqlite3.Connection, None, None]:
        with self._lock:
            conn = sqlite3.connect(self.db_path, timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    # ------------------------------------------------------------------
    # Ingestion
    # ------------------------------------------------------------------

    def insert_raw(self, env: SensorReadingEnvelope) -> bool:
        """
        DEPRECATED for production path: prefer persist_accepted_reading().
        Kept for tests/helpers that only need the raw row. Not transactional with validated.
        """
        identity = env.logical_identity
        canonical_payload = json.dumps(
            identity_comparison_payload(env), sort_keys=True, separators=(",", ":")
        )
        with self.connection() as conn:
            try:
                # The durable identity ledger is intentionally outside telemetry
                # retention. It preserves deduplication after raw hypertable pruning.
                conn.execute(
                    """
                    INSERT INTO message_identity
                    (logical_identity, device_id, boot_epoch, sequence_number, msg_id, payload_json)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        identity, env.device_id, env.boot_epoch, env.sequence_number,
                        env.msg_id, canonical_payload,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO sensor_readings_raw
                    (logical_identity, msg_id, device_id, zone_id, boot_epoch,
                     sequence_number, event_timestamp, gateway_timestamp,
                     temperature, humidity, battery_level, quality_status,
                     source_type, payload_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        identity,
                        env.msg_id,
                        env.device_id,
                        env.zone_id,
                        env.boot_epoch,
                        env.sequence_number,
                        env.event_timestamp.isoformat().replace("+00:00", "Z"),
                        env.gateway_timestamp.isoformat().replace("+00:00", "Z")
                        if env.gateway_timestamp
                        else None,
                        env.temperature,
                        env.humidity,
                        env.battery_level,
                        env.quality_status.value,
                        env.source_type.value,
                        json.dumps(env.to_dict()),
                    ),
                )
                # Liveness is event-time based and independent of the sequence watermark.
                event_ts = env.event_timestamp.isoformat().replace("+00:00", "Z")
                conn.execute(
                    """
                    UPDATE device_status SET
                        available=1,
                        last_seen=CASE WHEN last_seen IS NULL OR last_seen < ? THEN ? ELSE last_seen END,
                        updated_at=strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE device_id=?
                    """,
                    (event_ts, event_ts, env.device_id),
                )
                # Device metadata/sequence watermark only follows monotonic boot+sequence.
                conn.execute(
                    """
                    UPDATE device_status SET
                        battery_level=?, lqi=?, boot_epoch=?, last_sequence=?,
                        updated_at=strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE device_id=?
                      AND (boot_epoch IS NULL OR boot_epoch < ?
                           OR (boot_epoch=? AND COALESCE(last_sequence,-1)<=?))
                    """,
                    (env.battery_level, env.lqi, env.boot_epoch, env.sequence_number,
                     env.device_id, env.boot_epoch, env.boot_epoch, env.sequence_number),
                )
                return True
            except sqlite3.IntegrityError as exc:
                if _is_unique_violation(exc):
                    return False
                raise

    def insert_validated(self, env: SensorReadingEnvelope) -> None:
        """DEPRECATED for production path: prefer persist_accepted_reading()."""
        identity = env.logical_identity
        with self.connection() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO sensor_readings_validated
                (logical_identity, device_id, zone_id, event_timestamp,
                 ingestion_timestamp, temperature, humidity, battery_level, quality_status)
                VALUES (?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), ?, ?, ?, ?)
                """,
                (
                    identity,
                    env.device_id,
                    env.zone_id,
                    env.event_timestamp.isoformat().replace("+00:00", "Z"),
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
            conn.execute(
                """
                INSERT INTO message_quarantine
                (msg_id, logical_identity, rejection_reason, payload_json, rule_id, record_id)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(record_id) DO NOTHING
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
            conn.execute(
                """
                INSERT INTO data_quality_events
                (device_id, zone_id, event_timestamp, rule_id, severity,
                 observed_value, expected_condition, reason_code, logical_identity)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    device_id,
                    zone_id,
                    event_timestamp,
                    rule_id,
                    severity,
                    observed_value,
                    expected_condition,
                    reason_code,
                    logical_identity,
                ),
            )

    # ------------------------------------------------------------------
    # Alarms
    # ------------------------------------------------------------------

    def get_active_threshold(self, zone_id: str) -> Optional[sqlite3.Row]:
        with self.connection() as conn:
            return conn.execute(
                """
                SELECT * FROM alarm_threshold_versions
                WHERE zone_id=? AND active_to IS NULL
                ORDER BY version_id DESC LIMIT 1
                """,
                (zone_id,),
            ).fetchone()

    def get_alarm_state(self, alarm_key: str) -> Optional[sqlite3.Row]:
        with self.connection() as conn:
            return conn.execute(
                "SELECT * FROM alarm_state WHERE alarm_key=?", (alarm_key,)
            ).fetchone()

    def upsert_alarm_state(
        self,
        alarm_key: str,
        device_id: str,
        zone_id: str,
        condition: str,
        state: str,
        threshold_version: Optional[int],
        last_value: Optional[float],
        severity: str,
        activated_at: Optional[str] = None,
        cleared_at: Optional[str] = None,
        acknowledged_at: Optional[str] = None,
        pending_since: Optional[str] = None,
        last_event_ts: Optional[str] = None,
    ) -> None:
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO alarm_state
                (alarm_key, device_id, zone_id, condition, state, threshold_version,
                 activated_at, cleared_at, acknowledged_at, pending_since, last_event_ts,
                 last_value, severity, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                ON CONFLICT(alarm_key) DO UPDATE SET
                    state=excluded.state,
                    threshold_version=excluded.threshold_version,
                    activated_at=COALESCE(excluded.activated_at, alarm_state.activated_at),
                    cleared_at=excluded.cleared_at,
                    acknowledged_at=COALESCE(excluded.acknowledged_at, alarm_state.acknowledged_at),
                    pending_since=CASE
                        WHEN excluded.state='pending' THEN COALESCE(alarm_state.pending_since, excluded.pending_since)
                        ELSE excluded.pending_since
                    END,
                    last_event_ts=CASE
                        WHEN excluded.last_event_ts IS NOT NULL
                         AND (alarm_state.last_event_ts IS NULL OR excluded.last_event_ts > alarm_state.last_event_ts)
                        THEN excluded.last_event_ts
                        ELSE alarm_state.last_event_ts
                    END,
                    last_value=excluded.last_value,
                    severity=excluded.severity,
                    updated_at=strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                """,
                (
                    alarm_key,
                    device_id,
                    zone_id,
                    condition,
                    state,
                    threshold_version,
                    activated_at,
                    cleared_at,
                    acknowledged_at,
                    pending_since,
                    last_event_ts,
                    last_value,
                    severity,
                ),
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
        value,
        threshold_version,
        severity: str,
        event_timestamp: str,
        activated_at: Optional[str] = None,
        cleared_at: Optional[str] = None,
        pending_since: Optional[str] = None,
        last_event_ts: Optional[str] = None,
        notification_payload: Optional[dict] = None,
        notification_id: Optional[str] = None,
    ) -> None:
        """Single transaction: alarm_state + alarm_events + optional notification_outbox."""
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO alarm_state
                (alarm_key, device_id, zone_id, condition, state, threshold_version,
                 activated_at, cleared_at, acknowledged_at, pending_since, last_event_ts,
                 last_value, severity, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                ON CONFLICT(alarm_key) DO UPDATE SET
                    state=excluded.state,
                    threshold_version=excluded.threshold_version,
                    activated_at=COALESCE(excluded.activated_at, alarm_state.activated_at),
                    cleared_at=excluded.cleared_at,
                    pending_since=CASE
                        WHEN excluded.state='pending' THEN COALESCE(alarm_state.pending_since, excluded.pending_since)
                        ELSE excluded.pending_since
                    END,
                    last_event_ts=CASE
                        WHEN excluded.last_event_ts IS NOT NULL
                         AND (alarm_state.last_event_ts IS NULL OR excluded.last_event_ts > alarm_state.last_event_ts)
                        THEN excluded.last_event_ts
                        ELSE alarm_state.last_event_ts
                    END,
                    last_value=excluded.last_value,
                    severity=excluded.severity,
                    updated_at=strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                """,
                (
                    alarm_key, device_id, zone_id, condition, state, threshold_version,
                    activated_at, cleared_at, pending_since, last_event_ts, value, severity,
                ),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO alarm_events
                (alarm_key, device_id, zone_id, condition, event_type, event_timestamp,
                 value, threshold_version, severity, details)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    alarm_key, device_id, zone_id, condition, event_type, event_timestamp,
                    value, threshold_version, severity, "",
                ),
            )
            if notification_id and notification_payload is not None:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO notification_outbox
                    (notification_id, alarm_key, channel, payload_json, status)
                    VALUES (?, ?, 'email', ?, 'pending')
                    """,
                    (notification_id, alarm_key, json.dumps(notification_payload)),
                )
            # Lifecycle outbox: same transaction as alarm transition (Sprint A)
            if event_type in ("activated", "cleared") and condition in (
                "high_temperature",
                "low_temperature",
            ):
                import uuid as _uuid
                idem = f"{alarm_key}|{event_type}|{event_timestamp}"
                existing = conn.execute(
                    "SELECT * FROM alarm_lifecycle_outbox WHERE idempotency_key=?",
                    (idem,),
                ).fetchone()
                if existing is not None:
                    # sqlite3.Row or tuple — normalize
                    keys = existing.keys() if hasattr(existing, "keys") else None
                    def _g(name, idx):
                        if keys is not None:
                            return existing[name]
                        # fallback column order from CREATE TABLE
                        cols = [
                            "event_id","idempotency_key","alarm_key","device_id","zone_id",
                            "condition","event_type","occurred_at","recorded_at","status",
                            "attempt_count","last_error","processed_at","claimed_at",
                            "claim_token","next_retry_at","severity",
                        ]
                        return existing[cols.index(name)]
                    same = (
                        str(_g("alarm_key", 2)) == str(alarm_key)
                        and str(_g("device_id", 3)) == str(device_id)
                        and str(_g("zone_id", 4)) == str(zone_id)
                        and str(_g("event_type", 6)) == str(event_type)
                        and str(_g("occurred_at", 7)) == str(event_timestamp)
                        and str(_g("condition", 5)) == str(condition)
                        and str(_g("severity", 15)) == str(severity)
                    )
                    if not same:
                        raise ValueError(
                            f"lifecycle outbox payload conflict for key {idem}: "
                            f"existing zone={_g('zone_id',4)} type={_g('event_type',6)} "
                            f"ts={_g('occurred_at',7)} vs new zone={zone_id} type={event_type} ts={event_timestamp}"
                        )
                    # exact duplicate — ignore safely
                else:
                    conn.execute(
                        """
                        INSERT INTO alarm_lifecycle_outbox
                        (event_id, idempotency_key, alarm_key, device_id, zone_id, condition,
                         event_type, occurred_at, status, severity)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?)
                        """,
                        (
                            f"alo-{_uuid.uuid4().hex[:16]}",
                            idem,
                            alarm_key,
                            device_id,
                            zone_id,
                            condition,
                            event_type,
                            event_timestamp,
                            severity,
                        ),
                    )
            conn.commit()

    def insert_alarm_event(
        self,
        alarm_key: str,
        device_id: str,
        zone_id: str,
        condition: str,
        event_type: str,
        value: Optional[float],
        threshold_version: Optional[int],
        severity: str,
        details: str = "",
        event_timestamp: Optional[str] = None,
    ) -> None:
        ts = event_timestamp or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO alarm_events
                (alarm_key, device_id, zone_id, condition, event_type, event_timestamp,
                 value, threshold_version, severity, details)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    alarm_key,
                    device_id,
                    zone_id,
                    condition,
                    event_type,
                    ts,
                    value,
                    threshold_version,
                    severity,
                    details,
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
            conn.execute(
                """
                INSERT OR IGNORE INTO notification_outbox
                (notification_id, alarm_key, channel, payload_json, status)
                VALUES (?, ?, ?, ?, 'pending')
                """,
                (notification_id, alarm_key, channel, json.dumps(payload)),
            )

    # ------------------------------------------------------------------
    # Metrics & queries
    # ------------------------------------------------------------------

    def increment_metric(self, field: str, lag_s: Optional[float] = None) -> None:
        bucket = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:00Z")
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO ingestion_metrics (bucket_start, messages_received)
                VALUES (?, 0)
                ON CONFLICT(bucket_start) DO NOTHING
                """,
                (bucket,),
            )
            if field in (
                "messages_received",
                "messages_accepted",
                "messages_rejected",
                "duplicates",
                "processing_failures",
                "identity_collisions",
            ):
                conn.execute(
                    f"UPDATE ingestion_metrics SET {field} = {field} + 1 WHERE bucket_start=?",
                    (bucket,),
                )
            if lag_s is not None:
                conn.execute(
                    """
                    UPDATE ingestion_metrics SET
                        avg_lag_s = COALESCE((avg_lag_s + ?) / 2.0, ?),
                        max_lag_s = MAX(COALESCE(max_lag_s, 0), ?)
                    WHERE bucket_start=?
                    """,
                    (lag_s, lag_s, lag_s, bucket),
                )


    # --- Consumer-side retry queue (post-PUBACK / transient failures) ---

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
        """Enqueue for retry. Duplicate pending logical_identity is ignored."""
        now = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
        with self.connection() as conn:
            if logical_identity:
                existing = conn.execute(
                    "SELECT id FROM ingestion_retry_queue WHERE logical_identity=? AND status='pending'",
                    (logical_identity,),
                ).fetchone()
                if existing:
                    conn.execute(
                        "UPDATE ingestion_retry_queue SET last_error=?, updated_at=? WHERE id=?",
                        (error[:500], now, existing["id"]),
                    )
                    conn.commit()
                    return
            conn.execute(
                """
                INSERT INTO ingestion_retry_queue
                (logical_identity, msg_id, payload_json, topic, attempts, max_attempts,
                 last_error, status, next_attempt_at, created_at, updated_at)
                VALUES (?, ?, ?, ?, 0, ?, ?, 'pending', ?, ?, ?)
                """,
                (logical_identity, msg_id, payload_json, topic, max_attempts, error[:500], now, now, now),
            )
            conn.commit()

    def fetch_pending_retries(self, limit: int = 20) -> List[Dict[str, Any]]:
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM ingestion_retry_queue
                WHERE status='pending' AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
                ORDER BY id ASC LIMIT ?
                """,
                (now, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def mark_retry_attempt(self, retry_id: int, error: Optional[str] = None, *, success: bool = False) -> None:
        # Operational backoff uses wall clock (not simulation clock)
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        with self.connection() as conn:
            row = conn.execute(
                "SELECT attempts, max_attempts FROM ingestion_retry_queue WHERE id=?",
                (retry_id,),
            ).fetchone()
            if not row:
                return
            attempts = int(row["attempts"]) + 1
            max_attempts = int(row["max_attempts"])
            if success:
                conn.execute(
                    "UPDATE ingestion_retry_queue SET status='done', attempts=?, updated_at=? WHERE id=?",
                    (attempts, now, retry_id),
                )
            elif attempts >= max_attempts:
                conn.execute(
                    "UPDATE ingestion_retry_queue SET status='failed', attempts=?, last_error=?, updated_at=? WHERE id=?",
                    (attempts, (error or "")[:500], now, retry_id),
                )
            else:
                # simple backoff: attempts * 2 seconds encoded as ISO by caller clock; use immediate next for tests
                from datetime import timedelta
                nxt = (datetime.now(timezone.utc) + timedelta(seconds=retry_backoff_seconds(attempts))).isoformat().replace("+00:00", "Z")
                conn.execute(
                    """
                    UPDATE ingestion_retry_queue
                    SET status='pending', attempts=?, last_error=?, next_attempt_at=?, updated_at=?
                    WHERE id=?
                    """,
                    (attempts, (error or "")[:500], nxt, now, retry_id),
                )
            conn.commit()

    def count_retries(self, status: str = "pending") -> int:
        with self.connection() as conn:
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM ingestion_retry_queue WHERE status=?",
                    (status,),
                ).fetchone()[0]
            )


    def persist_accepted_reading(self, env: "SensorReadingEnvelope") -> bool:
        """
        Single-transaction persist of identity ledger + raw (+ validated when not INVALID).
        Returns False only on unique-constraint duplicate.
        Other integrity errors propagate for retry/quarantine.
        """
        identity = env.logical_identity
        canonical_payload = json.dumps(
            identity_comparison_payload(env), sort_keys=True, separators=(",", ":")
        )
        with self.connection() as conn:
            try:
                # The durable identity ledger is intentionally outside telemetry
                # retention. It preserves deduplication after raw hypertable pruning.
                conn.execute(
                    """
                    INSERT INTO message_identity
                    (logical_identity, device_id, boot_epoch, sequence_number, msg_id, payload_json)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        identity, env.device_id, env.boot_epoch, env.sequence_number,
                        env.msg_id, canonical_payload,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO sensor_readings_raw
                    (logical_identity, msg_id, device_id, zone_id, boot_epoch,
                     sequence_number, event_timestamp, gateway_timestamp,
                     temperature, humidity, battery_level, quality_status,
                     source_type, payload_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        identity,
                        env.msg_id,
                        env.device_id,
                        env.zone_id,
                        env.boot_epoch,
                        env.sequence_number,
                        env.event_timestamp.isoformat().replace("+00:00", "Z"),
                        env.gateway_timestamp.isoformat().replace("+00:00", "Z")
                        if env.gateway_timestamp
                        else None,
                        env.temperature,
                        env.humidity,
                        env.battery_level,
                        env.quality_status.value,
                        env.source_type.value,
                        json.dumps(env.to_dict()),
                    ),
                )
                # last_seen only advances (late data must not regress stale detection)
                event_ts = env.event_timestamp.isoformat().replace("+00:00", "Z")
                # A valid late-arriving event still proves the device was seen at event time.
                conn.execute(
                    """
                    UPDATE device_status SET
                        available=1,
                        last_seen=CASE WHEN last_seen IS NULL OR last_seen < ? THEN ? ELSE last_seen END,
                        updated_at=strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE device_id=?
                    """,
                    (event_ts, event_ts, env.device_id),
                )
                # Do not let an old boot epoch or lower sequence roll device metadata back.
                conn.execute(
                    """
                    UPDATE device_status SET
                        battery_level=?, lqi=?, boot_epoch=?, last_sequence=?,
                        updated_at=strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE device_id=?
                      AND (boot_epoch IS NULL OR boot_epoch < ?
                           OR (boot_epoch=? AND COALESCE(last_sequence,-1)<=?))
                    """,
                    (env.battery_level, env.lqi, env.boot_epoch, env.sequence_number,
                     env.device_id, env.boot_epoch, env.boot_epoch, env.sequence_number),
                )
                if env.quality_status.value != "INVALID":
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO sensor_readings_validated
                        (logical_identity, device_id, zone_id, event_timestamp,
                         ingestion_timestamp, temperature, humidity, battery_level, quality_status)
                        VALUES (?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), ?, ?, ?, ?)
                        """,
                        (
                            identity,
                            env.device_id,
                            env.zone_id,
                            env.event_timestamp.isoformat().replace("+00:00", "Z"),
                            env.temperature,
                            env.humidity,
                            env.battery_level,
                            env.quality_status.value,
                        ),
                    )
                if env.quality_status.value == "INVALID":
                    # Raw evidence and its quarantine disposition are one atomic unit.
                    # A failed quarantine insert rolls back the raw row as well.
                    conn.execute(
                        """
                        INSERT INTO message_quarantine
                        (msg_id, logical_identity, rejection_reason, payload_json, rule_id, record_id)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(record_id) DO NOTHING
                        """,
                        (
                            env.msg_id, identity, "quality_status_invalid",
                            json.dumps(env.to_dict()), "quality_status",
                            f"quality-status:{identity}",
                        ),
                    )
                # Keep the quality status in the outbox. AlarmEngine explicitly
                # suppresses temperature conditions for INVALID data while raising
                # the separate invalid_measurement condition.
                now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                conn.execute(
                    """
                    INSERT OR IGNORE INTO alarm_eval_outbox
                    (logical_identity, device_id, zone_id, event_timestamp, temperature,
                     quality_status, boot_epoch, status, attempts, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?)
                    """,
                    (
                        identity, env.device_id, env.zone_id,
                        env.event_timestamp.isoformat().replace("+00:00", "Z"),
                        env.temperature, env.quality_status.value, env.boot_epoch, now, now,
                    ),
                )
                return True
            except sqlite3.IntegrityError as exp:
                conn.rollback()
                if not _is_unique_violation(exp):
                    raise
                # Unique hit: compare against the durable identity ledger, not the
                # retention-managed raw table. Legacy rows with no fingerprint are
                # conservatively treated as duplicates because their original payload
                # may already have been pruned.
                collision_payload = None
                rows = conn.execute(
                    "SELECT payload_json FROM message_identity WHERE logical_identity=?",
                    (identity,),
                ).fetchall()
                if not rows:
                    # Compatibility for raw rows created by deprecated insert_raw().
                    rows = conn.execute(
                        "SELECT payload_json FROM sensor_readings_raw WHERE logical_identity=?",
                        (identity,),
                    ).fetchall()
                if not rows:
                    # Do not mask an unrelated uniqueness failure as a duplicate.
                    raise
                if rows and rows[0]["payload_json"]:
                    existing_payload = json.loads(rows[0]["payload_json"])
                    if identity_comparison_payload(existing_payload) != identity_comparison_payload(env):
                        collision_payload = {
                            "payload": json.dumps(env.to_dict())[:2000],
                            "msg_id": env.msg_id,
                            "logical_identity": identity,
                        }
                if collision_payload is not None:
                    self._pending_collision_quarantine = collision_payload
                return False


    def flush_pending_collision_quarantine(self) -> None:
        """Write identity-collision quarantine on a fresh connection after failed insert txn."""
        payload = getattr(self, "_pending_collision_quarantine", None)
        self._pending_collision_quarantine = None
        if not payload:
            return
        try:
            self.quarantine(
                reason="identity_collision",
                payload=payload["payload"],
                msg_id=payload.get("msg_id"),
                logical_identity=payload.get("logical_identity"),
                rule_id="identity_collision",
            )
            try:
                self.increment_metric("identity_collisions")
            except Exception as metric_exc:
                logger.warning("identity_collisions metric failed: %s", metric_exc)
        except Exception as q_exc:
            logger.error(
                "Failed to quarantine identity collision for %s: %s",
                payload.get("logical_identity"),
                q_exc,
            )

    def fetch_pending_alarm_evals(
        self, limit: int = 50, *, lease_seconds: int = 300
    ) -> List[Dict[str, Any]]:
        """Claim pending rows, and reclaim stale claimed rows past lease_seconds."""
        with self.connection() as conn:
            now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            # Reclaim stranded claims (worker crash after claim)
            conn.execute(
                """
                UPDATE alarm_eval_outbox
                SET status='pending', claimed_at=NULL, updated_at=?
                WHERE status='claimed'
                  AND (
                    claimed_at IS NULL
                    OR claimed_at < strftime('%Y-%m-%dT%H:%M:%fZ', 'now', ?)
                  )
                """,
                (now, f"-{int(lease_seconds)} seconds"),
            )
            rows = conn.execute(
                """
                SELECT * FROM alarm_eval_outbox
                WHERE status='pending'
                ORDER BY id ASC LIMIT ?
                """,
                (limit,),
            ).fetchall()
            out = [dict(r) for r in rows]
            for r in out:
                conn.execute(
                    """
                    UPDATE alarm_eval_outbox
                    SET status='claimed', claimed_at=?, updated_at=?
                    WHERE id=? AND status='pending'
                    """,
                    (now, now, r["id"]),
                )
            return out

    def mark_alarm_eval(self, logical_identity: str, *, success: bool, error: str = "") -> None:
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        with self.connection() as conn:
            if success:
                conn.execute(
                    """
                    UPDATE alarm_eval_outbox
                    SET status='done', updated_at=?, last_error=NULL
                    WHERE logical_identity=? AND status IN ('pending', 'claimed')
                    """,
                    (now, logical_identity),
                )
            else:
                conn.execute(
                    """
                    UPDATE alarm_eval_outbox
                    SET attempts=attempts+1,
                        last_error=?,
                        updated_at=?,
                        status=CASE WHEN attempts+1 >= 12 THEN 'failed' ELSE 'pending' END
                    WHERE logical_identity=? AND status IN ('pending', 'claimed')
                    """,
                    (error[:500], now, logical_identity),
                )
            conn.commit()

    def count_alarm_evals(self, status: str = "pending") -> int:
        with self.connection() as conn:
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM alarm_eval_outbox WHERE status=?",
                    (status,),
                ).fetchone()[0]
            )

    def count_raw(self) -> int:
        with self.connection() as conn:
            return conn.execute("SELECT COUNT(*) FROM sensor_readings_raw").fetchone()[0]

    def count_validated(self) -> int:
        with self.connection() as conn:
            return conn.execute("SELECT COUNT(*) FROM sensor_readings_validated").fetchone()[0]

    def count_quarantine(self) -> int:
        with self.connection() as conn:
            return conn.execute("SELECT COUNT(*) FROM message_quarantine").fetchone()[0]

    def insert_ground_truth(self, events: List[dict]) -> None:
        with self.connection() as conn:
            for e in events:
                conn.execute(
                    """
                    INSERT INTO ground_truth_events
                    (scenario_id, device_id, zone_id, fault_type, start_time, end_time,
                     expected_abnormal_interval_s, expected_alarm_condition, severity, notes)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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

    def execute(self, sql: str, params: Tuple = ()) -> None:
        with self.connection() as conn:
            conn.execute(sql, params)

    def query(self, sql: str, params: Tuple = ()) -> List[sqlite3.Row]:
        with self.connection() as conn:
            return conn.execute(sql, params).fetchall()