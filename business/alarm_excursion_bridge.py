"""Alarm ↔ excursion lifecycle with per-alarm membership (P1 hardened)."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

def _event_time(value: Any) -> datetime:
    raw = str(value).strip().replace("Z", "+00:00")
    parsed = datetime.fromisoformat(raw)
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed

logger = logging.getLogger(__name__)

TEMP_CONDITIONS = frozenset({"high_temperature", "low_temperature"})


class AlarmExcursionBridge:
    def __init__(self, db: Any) -> None:
        if not hasattr(db, "execute") or not hasattr(db, "query"):
            raise RuntimeError(
                "AlarmExcursionBridge requires a backend with execute/query "
                "Apply the backend's business schema before constructing the bridge."
            )
        self.db = db
        self._ensure_link_table()
        self._ensure_automation_failures()

    def _ensure_link_table(self) -> None:
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS excursion_alarm_links (
                excursion_id TEXT NOT NULL,
                alarm_key    TEXT NOT NULL,
                active       INTEGER NOT NULL DEFAULT 1,
                linked_at    TEXT,
                cleared_at   TEXT,
                PRIMARY KEY (excursion_id, alarm_key)
            )
            """
        )
        # SQLite-first migration: retain merged excursions as auditable tombstones.
        if not hasattr(self.db, "_pg_sql"):
            columns = {row["name"] for row in self.db.query("PRAGMA table_info(excursion_events)")}
            if "merged_into" not in columns:
                self.db.execute("ALTER TABLE excursion_events ADD COLUMN merged_into TEXT")

    def _ensure_automation_failures(self) -> None:
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS business_automation_failures (
                failure_id   TEXT PRIMARY KEY,
                excursion_id TEXT,
                stage        TEXT NOT NULL,
                error_text   TEXT,
                event_ts     TEXT,
                created_at   TEXT DEFAULT CURRENT_TIMESTAMP,
                resolved     INTEGER NOT NULL DEFAULT 0
            )
            """
        )

    def record_transition_failure(
        self,
        *,
        stage: str,
        alarm_key: str = "",
        zone_id: str = "",
        event_ts: str = "",
        error: str = "",
    ) -> None:
        self._ensure_automation_failures()
        self.db.execute(
            """
            INSERT INTO business_automation_failures
            (failure_id, excursion_id, stage, error_text, event_ts, resolved)
            VALUES (?, ?, ?, ?, ?, 0)
            """,
            (
                f"baf-{uuid.uuid4().hex[:12]}",
                f"{zone_id}:{alarm_key}",
                stage,
                (error or "")[:1000],
                event_ts,
            ),
        )

    def on_alarm_activated(
        self,
        *,
        alarm_key: str,
        zone_id: str,
        event_ts: str,
        severity: str = "high",
        pending_since: Optional[str] = None,
        db: Any = None,
    ) -> str:
        db = db or self.db
        condition = alarm_key.split(":")[-1] if ":" in alarm_key else alarm_key
        if condition not in TEMP_CONDITIONS:
            return ""

        association_ts = pending_since or event_ts
        # An open zone excursion is a zone-level interval, not a per-sensor row.
        # Merge legacy overlapping/open duplicates instead of making lifecycle events
        # permanently retryable because more than one candidate exists.
        rows = db.query(
            """
            SELECT * FROM excursion_events
            WHERE zone_id = ? AND status = 'open'
            ORDER BY started_at ASC, excursion_id ASC
            """,
            (zone_id,),
        )
        if rows:
            canonical = rows[0]
            eid = canonical["excursion_id"]
            canonical_start = (
                association_ts
                if _event_time(association_ts) < _event_time(canonical["started_at"])
                else str(canonical["started_at"])
            )
            for duplicate in rows[1:]:
                duplicate_id = duplicate["excursion_id"]
                duplicate_links = db.query(
                    "SELECT * FROM excursion_alarm_links WHERE excursion_id=?",
                    (duplicate_id,),
                )
                for link in duplicate_links:
                    prior = db.query(
                        "SELECT * FROM excursion_alarm_links WHERE excursion_id=? AND alarm_key=?",
                        (eid, link["alarm_key"]),
                    )
                    if prior:
                        if int(link["active"] or 0) == 1:
                            db.execute(
                                """
                                UPDATE excursion_alarm_links
                                SET active=1, cleared_at=NULL,
                                    linked_at=CASE
                                      WHEN linked_at IS NULL OR linked_at > ? THEN ?
                                      ELSE linked_at END
                                WHERE excursion_id=? AND alarm_key=?
                                """,
                                (link["linked_at"] or association_ts, link["linked_at"] or association_ts,
                                 eid, link["alarm_key"]),
                            )
                    else:
                        db.execute(
                            """
                            INSERT INTO excursion_alarm_links
                            (excursion_id, alarm_key, active, linked_at, cleared_at)
                            VALUES (?, ?, ?, ?, ?)
                            """,
                            (eid, link["alarm_key"], link["active"], link["linked_at"], link["cleared_at"]),
                        )
                # Keep the original row for audit/FK history; it is no longer active.
                db.execute(
                    "DELETE FROM excursion_alarm_links WHERE excursion_id=?",
                    (duplicate_id,),
                )
                merge_end = (
                    association_ts
                    if _event_time(association_ts) >= _event_time(duplicate["started_at"])
                    else str(duplicate["started_at"])
                )
                db.execute(
                    """
                    UPDATE excursion_events
                    SET status='merged', ended_at=COALESCE(ended_at, ?), merged_into=?
                    WHERE excursion_id=? AND status='open'
                    """,
                    (merge_end, eid, duplicate_id),
                )
            db.execute(
                """
                UPDATE excursion_events SET started_at=?
                WHERE excursion_id=? AND status='open' AND started_at>?
                """,
                (canonical_start, eid, canonical_start),
            )
        else:
            eid = f"exc-{uuid.uuid4().hex}"
            db.execute(
                """
                INSERT INTO excursion_events
                (excursion_id, zone_id, started_at, ended_at, severity, source_alarm_key, status)
                VALUES (?, ?, ?, NULL, ?, ?, 'open')
                """,
                (eid, zone_id, association_ts, severity, alarm_key),
            )
        db.execute(
            """
            INSERT INTO excursion_alarm_links (excursion_id, alarm_key, active, linked_at, cleared_at)
            VALUES (?, ?, 1, ?, NULL)
            ON CONFLICT(excursion_id, alarm_key) DO UPDATE SET
                active=1, cleared_at=NULL, linked_at=excluded.linked_at
            """,
            (eid, alarm_key, event_ts),
        )
        return eid

    def on_alarm_cleared(
        self,
        *,
        zone_id: str,
        event_ts: str,
        alarm_key: Optional[str] = None,
        db: Any = None,
    ) -> int:
        db = db or self.db
        if not alarm_key:
            return 0
        condition = alarm_key.split(":")[-1] if ":" in alarm_key else alarm_key
        if condition not in TEMP_CONDITIONS:
            return 0

        links = db.query(
            """
            SELECT l.excursion_id FROM excursion_alarm_links l
            JOIN excursion_events e ON e.excursion_id = l.excursion_id
            WHERE e.zone_id = ? AND e.status = 'open' AND l.alarm_key = ?
            """,
            (zone_id, alarm_key),
        )
        closed = 0
        for row in links:
            eid = row["excursion_id"]
            db.execute(
                """
                UPDATE excursion_alarm_links
                SET active=0, cleared_at=?
                WHERE excursion_id=? AND alarm_key=?
                """,
                (event_ts, eid, alarm_key),
            )
            active = db.query(
                """
                SELECT COUNT(*) AS c FROM excursion_alarm_links
                WHERE excursion_id=? AND active=1
                """,
                (eid,),
            )
            if int(active[0]["c"]) == 0:
                if self._finalize_excursion(db, eid, event_ts):
                    closed += 1
        return closed

    def _finalize_excursion(self, db: Any, excursion_id: str, event_ts: str) -> bool:
        """Close once and persist the final exposure snapshot at the event-time boundary."""
        before = db.query(
            "SELECT status FROM excursion_events WHERE excursion_id=?",
            (excursion_id,),
        )
        if not before or before[0]["status"] != "open":
            return False
        close_sql = """
            UPDATE excursion_events
            SET ended_at=COALESCE(ended_at, ?), status='closed'
            WHERE excursion_id=? AND status='open'
        """
        close_params = (event_ts, excursion_id)
        if hasattr(db, "connection"):
            # Read the actual affected-row count; Database.execute wrappers may
            # otherwise hide a zero-row guarded update from the caller.
            with db.connection() as conn:
                if hasattr(db, "_pg_sql"):
                    with conn.cursor() as cursor:
                        cursor.execute(db._pg_sql(close_sql), close_params)
                        changed = cursor.rowcount
                else:
                    changed = conn.execute(close_sql, close_params).rowcount
        else:
            changed = db.execute(close_sql, close_params)
        if changed != 1:
            return False
        after = db.query(
            "SELECT status, ended_at FROM excursion_events WHERE excursion_id=?",
            (excursion_id,),
        )
        if not after or after[0]["status"] != "closed":
            return False
        # A previous close may already have finalized exposure. Correlation is idempotent.
        try:
            from business.excursion_correlation import ExcursionCorrelationService
            from business.impact_engine import BusinessImpactEngine

            exposures = ExcursionCorrelationService(db).correlate(excursion_id, as_of=event_ts)
            impact = BusinessImpactEngine(db)
            for exp in exposures:
                if exp.get("quantity_exposed", 0) > 0:
                    impact.record_exposure_value(
                        excursion_id=excursion_id,
                        lot_id=exp["lot_id"],
                        quantity=exp["quantity_exposed"],
                        as_of=event_ts,
                    )
        except Exception as auto_exc:
            logger.error(
                "Exposure automation failed for excursion %s: %s",
                excursion_id,
                auto_exc,
                exc_info=True,
            )
            try:
                db.execute(
                    """
                    INSERT INTO business_automation_failures
                    (failure_id, excursion_id, stage, error_text, event_ts, resolved)
                    VALUES (?, ?, 'exposure_on_close', ?, ?, 0)
                    """,
                    (
                        f"baf-{uuid.uuid4().hex[:12]}",
                        excursion_id,
                        str(auto_exc)[:1000],
                        event_ts,
                    ),
                )
            except Exception:
                logger.exception("Could not persist exposure automation failure")
        return True

    def finalize_unlinked_orphan(self, excursion_id: str, *, zone_id: Optional[str] = None) -> bool:
        """Finalize one unlinked orphan only when event-time evidence proves its end.

        This is the safe recovery path for an excursion whose alarm-link rows were
        lost. It never substitutes process wall-clock time for a clear-event time.
        """
        rows = self.db.query(
            "SELECT zone_id, source_alarm_key FROM excursion_events WHERE excursion_id=? AND status='open'",
            (excursion_id,),
        )
        if not rows:
            return False
        row = rows[0]
        zone = zone_id or row["zone_id"]
        source_alarm_key = row["source_alarm_key"]

        active_links = self.db.query(
            "SELECT COUNT(*) AS c FROM excursion_alarm_links WHERE excursion_id=? AND active=1",
            (excursion_id,),
        )
        active_alarms = self.db.query(
            """SELECT COUNT(*) AS c FROM alarm_state
               WHERE zone_id=? AND state IN ('active','acknowledged')
                 AND condition IN ('high_temperature','low_temperature')""",
            (zone,),
        )
        pending = self.db.query(
            """SELECT COUNT(*) AS c FROM alarm_lifecycle_outbox
               WHERE zone_id=? AND status IN ('PENDING','RETRYABLE_FAILED','PROCESSING')""",
            (zone,),
        )
        if int(active_links[0]["c"]) or int(active_alarms[0]["c"]) or int(pending[0]["c"]):
            return False

        timestamps = self.db.query(
            """SELECT cleared_at AS event_ts FROM excursion_alarm_links
               WHERE excursion_id=? AND cleared_at IS NOT NULL""",
            (excursion_id,),
        )
        event_times = [str(r["event_ts"]) for r in timestamps if r["event_ts"]]
        if source_alarm_key:
            state_times = self.db.query(
                """SELECT cleared_at AS event_ts FROM alarm_state
                   WHERE alarm_key=? AND cleared_at IS NOT NULL""",
                (source_alarm_key,),
            )
            outbox_times = self.db.query(
                """SELECT occurred_at AS event_ts FROM alarm_lifecycle_outbox
                   WHERE alarm_key=? AND event_type='cleared'""",
                (source_alarm_key,),
            )
            event_times.extend(str(r["event_ts"]) for r in state_times if r["event_ts"])
            event_times.extend(str(r["event_ts"]) for r in outbox_times if r["event_ts"])

        if not event_times:
            self.record_transition_failure(
                stage="unlinked_orphan_missing_event_ts",
                alarm_key=str(source_alarm_key or ""),
                zone_id=zone,
                event_ts="",
                error=(
                    f"Cannot safely finalize unlinked excursion {excursion_id}: "
                    "no authoritative clear-event timestamp"
                ),
            )
            return False

        close_ts = max(event_times, key=_event_time)
        return self._finalize_excursion(self.db, excursion_id, close_ts)

    def reconcile_orphan_excursions(self, *, event_ts: Optional[str] = None) -> int:
        """Close proven stale excursions using the last authoritative event time."""
        open_rows = self.db.query(
            "SELECT excursion_id, zone_id FROM excursion_events WHERE status='open'"
        )
        closed = 0
        for row in open_rows:
            eid, zone_id = row["excursion_id"], row["zone_id"]
            active = self.db.query(
                "SELECT COUNT(*) AS c FROM excursion_alarm_links WHERE excursion_id=? AND active=1",
                (eid,),
            )
            links = self.db.query(
                "SELECT COUNT(*) AS c FROM excursion_alarm_links WHERE excursion_id=?",
                (eid,),
            )
            active_alarms = self.db.query(
                """SELECT COUNT(*) AS c FROM alarm_state
                   WHERE zone_id=? AND state IN ('active','acknowledged')
                     AND condition IN ('high_temperature','low_temperature')""",
                (zone_id,),
            )
            pending = self.db.query(
                """SELECT COUNT(*) AS c FROM alarm_lifecycle_outbox
                   WHERE zone_id=? AND status IN ('PENDING','RETRYABLE_FAILED','PROCESSING')""",
                (zone_id,),
            )
            if (int(active[0]["c"]) != 0 or int(links[0]["c"]) == 0
                    or int(active_alarms[0]["c"]) != 0 or int(pending[0]["c"]) != 0):
                continue
            if event_ts:
                close_ts = event_ts
            else:
                last_events = self.db.query(
                    """
                    SELECT CAST(cleared_at AS TEXT) AS event_ts
                    FROM excursion_alarm_links
                    WHERE excursion_id=? AND cleared_at IS NOT NULL
                    UNION ALL
                    SELECT CAST(cleared_at AS TEXT) AS event_ts
                    FROM alarm_state
                    WHERE zone_id=? AND condition IN ('high_temperature','low_temperature')
                      AND cleared_at IS NOT NULL
                    UNION ALL
                    SELECT CAST(occurred_at AS TEXT) AS event_ts
                    FROM alarm_lifecycle_outbox
                    WHERE zone_id=? AND event_type='cleared'
                    """,
                    (eid, zone_id, zone_id),
                )
                event_times = [r["event_ts"] for r in last_events if r["event_ts"]]
                close_ts = max(event_times, key=_event_time) if event_times else None
            if not close_ts:
                self.record_transition_failure(
                    stage="orphan_reconcile_missing_event_ts",
                    zone_id=zone_id,
                    event_ts="",
                    error=f"Cannot safely close {eid}: no authoritative clear event timestamp",
                )
                continue
            if self._finalize_excursion(self.db, eid, str(close_ts)):
                closed += 1
        return closed
