"""Process alarm_lifecycle_outbox → excursion bridge (idempotent, lease-safe)."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone, timedelta
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 12
DEFAULT_LEASE_S = 60


class _ConnectionDatabase:
    """Route bridge queries through the lifecycle transaction connection."""

    def __init__(self, db: Any, conn: Any) -> None:
        self.db = db
        self.conn = conn

    def execute(self, sql: str, params: tuple = ()) -> Any:
        if hasattr(self.db, "_pg_sql"):
            with self.conn.cursor() as cursor:
                cursor.execute(self.db._pg_sql(sql), params)
                return cursor.rowcount
        return self.conn.execute(sql, params).rowcount

    def query(self, sql: str, params: tuple = ()) -> list[Any]:
        if hasattr(self.db, "_pg_sql"):
            import psycopg2.extras

            with self.conn.cursor(
                cursor_factory=psycopg2.extras.RealDictCursor
            ) as cursor:
                cursor.execute(self.db._pg_sql(sql), params)
                return cursor.fetchall()
        return self.conn.execute(sql, params).fetchall()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat().replace("+00:00", "Z")


def _parse_ts(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    s = str(value).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


class LifecycleOutboxProcessor:
    """Single-worker outbox processor with recoverable PROCESSING leases."""

    def __init__(
        self,
        db: Any,
        bridge: Any = None,
        *,
        now_fn: Optional[Callable[[], datetime]] = None,
        lease_seconds: int = DEFAULT_LEASE_S,
        worker_id: Optional[str] = None,
    ) -> None:
        self.db = db
        self.bridge = bridge
        self.now_fn = now_fn or _utc_now
        self.lease_seconds = int(lease_seconds)
        self.worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"

    def process_pending(self, *, limit: int = 50) -> int:
        if self.bridge is None:
            return 0
        self.recover_expired_claims()
        now = _iso(self.now_fn())
        rows = self.db.query(
            """
            SELECT * FROM alarm_lifecycle_outbox
            WHERE (
                status IN ('PENDING', 'RETRYABLE_FAILED')
                AND (next_retry_at IS NULL OR next_retry_at <= ?)
            )
            OR (
                status = 'PROCESSING'
                AND claimed_at IS NOT NULL
                AND claimed_at <= ?
            )
            ORDER BY recorded_at ASC
            LIMIT ?
            """,
            (
                now,
                _iso(self.now_fn() - timedelta(seconds=self.lease_seconds)),
                limit,
            ),
        )
        done = 0
        for row in rows:
            if self._process_one(dict(row)):
                done += 1
        return done

    def recover_expired_claims(self) -> int:
        """Mark expired PROCESSING as RETRYABLE_FAILED so they can be reclaimed."""
        cutoff = _iso(self.now_fn() - timedelta(seconds=self.lease_seconds))
        rows = self.db.query(
            """
            SELECT event_id, claim_token FROM alarm_lifecycle_outbox
            WHERE status='PROCESSING' AND claimed_at IS NOT NULL AND claimed_at <= ?
            """,
            (cutoff,),
        )
        n = 0
        for r in rows:
            with self.db.connection() as conn:
                tx_db = _ConnectionDatabase(self.db, conn)
                token_filter = "claim_token IS NULL" if r["claim_token"] is None else "claim_token=?"
                params = [_iso(self.now_fn()), r["event_id"], cutoff]
                if r["claim_token"] is not None:
                    params.append(r["claim_token"])
                count = tx_db.execute(
                    f"""
                    UPDATE alarm_lifecycle_outbox
                    SET status='RETRYABLE_FAILED',
                        last_error=COALESCE(last_error, '') || ' | lease_expired',
                        claim_token=NULL,
                        next_retry_at=?
                    WHERE event_id=? AND status='PROCESSING'
                      AND claimed_at IS NOT NULL AND claimed_at <= ?
                      AND {token_filter}
                    """, tuple(params),
                )
                n += max(count, 0)
        if n:
            logger.warning("Recovered %d expired PROCESSING lifecycle claims", n)
        return n

    def _process_one(self, row: dict) -> bool:
        eid = row["event_id"]
        claim_token = uuid.uuid4().hex
        now = _iso(self.now_fn())
        # Atomic claim: only PENDING, RETRYABLE_FAILED, or expired PROCESSING
        cutoff = _iso(self.now_fn() - timedelta(seconds=self.lease_seconds))
        self.db.execute(
            """
            UPDATE alarm_lifecycle_outbox
            SET status='PROCESSING',
                claimed_at=?,
                attempt_count=attempt_count+1,
                claim_token=?,
                last_error=NULL
            WHERE event_id=?
              AND (
                status IN ('PENDING', 'RETRYABLE_FAILED')
                OR (status='PROCESSING' AND claimed_at IS NOT NULL AND claimed_at <= ?)
              )
            """,
            (now, claim_token, eid, cutoff),
        )
        claimed = self.db.query(
            """
            SELECT * FROM alarm_lifecycle_outbox
            WHERE event_id=? AND status='PROCESSING' AND claim_token=?
            """,
            (eid, claim_token),
        )
        if not claimed:
            return False
        try:
            row = dict(claimed[0])
            with self.db.connection() as conn:
                if hasattr(self.db, "_pg_sql"):
                    lock_clause = " FOR UPDATE"
                else:
                    conn.execute("BEGIN IMMEDIATE")
                    lock_clause = ""
                tx_db = _ConnectionDatabase(self.db, conn)
                owner = tx_db.query(
                    f"""
                    SELECT status FROM alarm_lifecycle_outbox
                    WHERE event_id=? AND status='PROCESSING' AND claim_token=?{lock_clause}
                    """,
                    (eid, claim_token),
                )
                if not owner:
                    logger.warning("Stale worker lost claim on %s before processing", eid)
                    return False
                et = row["event_type"]
                if et == "activated":
                    state = tx_db.query(
                        "SELECT pending_since FROM alarm_state WHERE alarm_key=?",
                        (row["alarm_key"],),
                    )
                    pending_since = (
                        str(state[0]["pending_since"])
                        if state and state[0]["pending_since"]
                        else None
                    )
                    self.bridge.on_alarm_activated(
                        alarm_key=row["alarm_key"],
                        zone_id=row["zone_id"],
                        event_ts=row["occurred_at"],
                        severity=row.get("severity") or "high",
                        pending_since=pending_since,
                        db=tx_db,
                    )
                elif et == "cleared":
                    self.bridge.on_alarm_cleared(
                        zone_id=row["zone_id"],
                        event_ts=row["occurred_at"],
                        alarm_key=row["alarm_key"],
                        db=tx_db,
                    )
                else:
                    raise ValueError(f"unknown event_type {et}")
                updated = tx_db.execute(
                    """
                    UPDATE alarm_lifecycle_outbox
                    SET status='PROCESSED',
                        processed_at=?,
                        last_error=NULL,
                        claim_token=NULL
                    WHERE event_id=? AND status='PROCESSING' AND claim_token=?
                    """,
                    (_iso(self.now_fn()), eid, claim_token),
                )
                if updated != 1:
                    raise RuntimeError(f"lifecycle claim lost while processing {eid}")
            return True
        except Exception as exc:
            logger.error("lifecycle outbox %s failed: %s", eid, exc, exc_info=True)
            attempts = int(row.get("attempt_count") or 0)
            if attempts >= MAX_ATTEMPTS:
                status = "TERMINAL_FAILED"
                next_retry = None
            else:
                status = "RETRYABLE_FAILED"
                delay = min(300, 5 * (2 ** min(attempts, 6)))
                next_retry = _iso(self.now_fn() + timedelta(seconds=delay))
            self.db.execute(
                """
                UPDATE alarm_lifecycle_outbox
                SET status=?, last_error=?, next_retry_at=?, claim_token=NULL
                WHERE event_id=? AND status='PROCESSING' AND claim_token=?
                """,
                (status, str(exc)[:1000], next_retry, eid, claim_token),
            )
            return False

    def reconcile_missing_associations(self) -> int:
        """INV-01: active temp alarms must have an active excursion link."""
        if self.bridge is None:
            return 0
        rows = self.db.query(
            """
            SELECT * FROM alarm_state
            WHERE state IN ('active', 'acknowledged')
              AND condition IN ('high_temperature', 'low_temperature')
            """
        )
        fixed = 0
        for r in rows:
            ak = r["alarm_key"]
            links = self.db.query(
                """
                SELECT * FROM excursion_alarm_links
                WHERE alarm_key=? AND active=1
                """,
                (ak,),
            )
            if links:
                continue
            ts = self._activation_timestamp(ak, r)
            if not ts:
                logger.error(
                    "Cannot recover association for %s: no authoritative activation timestamp",
                    ak,
                )
                try:
                    self.db.execute(
                        """
                        INSERT INTO business_automation_failures
                        (failure_id, excursion_id, stage, error_text, event_ts, resolved)
                        VALUES (?, ?, 'missing_activation_ts', ?, ?, 0)
                        """,
                        (
                            f"baf-{uuid.uuid4().hex[:12]}",
                            ak,
                            "no activated_at or original activation outbox occurred_at",
                            _iso(self.now_fn()),
                        ),
                    )
                except Exception:
                    pass
                continue
            try:
                self.bridge.on_alarm_activated(
                    alarm_key=ak,
                    zone_id=r["zone_id"],
                    event_ts=ts,
                    severity=(r["severity"] if r["severity"] is not None else "high"),
                )
                fixed += 1
            except Exception as exc:
                logger.error("reconcile missing association for %s: %s", ak, exc)
        return fixed

    def _activation_timestamp(self, alarm_key: str, alarm_row: Any) -> Optional[str]:
        """Prefer activated_at, then original activation outbox occurred_at. Never invent."""
        try:
            act = alarm_row["activated_at"]
        except (KeyError, IndexError, TypeError):
            act = None
        if act:
            return str(act)
        # Original activation outbox event
        rows = self.db.query(
            """
            SELECT occurred_at FROM alarm_lifecycle_outbox
            WHERE alarm_key=? AND event_type='activated'
            ORDER BY recorded_at ASC LIMIT 1
            """,
            (alarm_key,),
        )
        if rows and rows[0]["occurred_at"]:
            return str(rows[0]["occurred_at"])
        # alarm_events activated
        try:
            ev = self.db.query(
                """
                SELECT event_timestamp FROM alarm_events
                WHERE alarm_key=? AND event_type='activated'
                ORDER BY event_timestamp ASC LIMIT 1
                """,
                (alarm_key,),
            )
            if ev and ev[0]["event_timestamp"]:
                return str(ev[0]["event_timestamp"])
        except Exception:
            pass
        return None

    def classify_unlinked_open_excursions(self) -> List[Dict[str, Any]]:
        """Classify open excursions with zero active links (safe reconciliation)."""
        open_rows = self.db.query(
            "SELECT * FROM excursion_events WHERE status='open'"
        )
        results: List[Dict[str, Any]] = []
        for row in open_rows:
            eid = row["excursion_id"]
            zone = row["zone_id"]
            active_links = self.db.query(
                "SELECT COUNT(*) AS c FROM excursion_alarm_links WHERE excursion_id=? AND active=1",
                (eid,),
            )
            n_active = int(active_links[0]["c"])
            if n_active > 0:
                continue
            # Qualifying active alarms in zone
            alarms = self.db.query(
                """
                SELECT * FROM alarm_state
                WHERE zone_id=? AND state IN ('active','acknowledged')
                  AND condition IN ('high_temperature','low_temperature')
                """,
                (zone,),
            )
            pending = self.db.query(
                """
                SELECT * FROM alarm_lifecycle_outbox
                WHERE zone_id=? AND status IN ('PENDING','RETRYABLE_FAILED','PROCESSING')
                """,
                (zone,),
            )
            if pending:
                classification = "PENDING_TRANSITION"
                action = "leave_intact"
            elif len(alarms) == 1:
                classification = "RECOVERABLE_MISSING_LINK"
                action = "restore_association"
            elif len(alarms) > 1:
                classification = "AMBIGUOUS"
                action = "manual_review"
            elif not alarms:
                classification = "STALE_ORPHAN"
                action = "close_if_safe"
            else:
                classification = "AMBIGUOUS"
                action = "manual_review"
            results.append(
                {
                    "excursion_id": eid,
                    "zone_id": zone,
                    "classification": classification,
                    "action": action,
                    "active_alarm_count": len(alarms),
                    "pending_outbox_count": len(pending),
                }
            )
        return results

    def reconcile_unlinked_open_excursions(self) -> Dict[str, int]:
        """Apply safe corrective actions for unlinked open excursions."""
        counts = {
            "restored": 0,
            "closed": 0,
            "pending_left": 0,
            "ambiguous": 0,
        }
        for item in self.classify_unlinked_open_excursions():
            cls = item["classification"]
            eid = item["excursion_id"]
            zone = item["zone_id"]
            if cls == "PENDING_TRANSITION":
                counts["pending_left"] += 1
                continue
            if cls == "AMBIGUOUS":
                counts["ambiguous"] += 1
                logger.error("Ambiguous unlinked excursion %s zone=%s", eid, zone)
                continue
            if cls == "RECOVERABLE_MISSING_LINK":
                alarms = self.db.query(
                    """
                    SELECT * FROM alarm_state
                    WHERE zone_id=? AND state IN ('active','acknowledged')
                      AND condition IN ('high_temperature','low_temperature')
                    """,
                    (zone,),
                )
                if len(alarms) == 1:
                    r = alarms[0]
                    ts = self._activation_timestamp(r["alarm_key"], r)
                    if ts and self.bridge:
                        try:
                            # Link existing excursion: activate path reuses open excursion
                            self.bridge.on_alarm_activated(
                                alarm_key=r["alarm_key"],
                                zone_id=zone,
                                event_ts=ts,
                                severity=(r["severity"] if r["severity"] is not None else "high"),
                            )
                            counts["restored"] += 1
                        except Exception as exc:
                            logger.error("restore link failed %s: %s", eid, exc)
                continue
            if cls == "STALE_ORPHAN":
                # Close only this classified orphan, with transactional safety guards.
                if self.bridge:
                    try:
                        self.db.execute(
                            """
                            UPDATE excursion_events
                            SET ended_at=COALESCE(ended_at, ?), status='closed'
                            WHERE excursion_id=? AND status='open'
                              AND NOT EXISTS (
                                SELECT 1 FROM excursion_alarm_links
                                WHERE excursion_id=? AND active=1
                              )
                              AND NOT EXISTS (
                                SELECT 1 FROM alarm_state
                                WHERE zone_id=? AND state IN ('active','acknowledged')
                                  AND condition IN ('high_temperature','low_temperature')
                              )
                              AND NOT EXISTS (
                                SELECT 1 FROM alarm_lifecycle_outbox
                                WHERE zone_id=? AND status IN ('PENDING','RETRYABLE_FAILED','PROCESSING')
                              )
                            """,
                            (_iso(self.now_fn()), eid, eid, zone, zone),
                        )
                        counts["closed"] += 1
                    except Exception as exc:
                        logger.error("stale orphan close failed %s: %s", eid, exc)
        return counts
