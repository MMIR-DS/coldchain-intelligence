"""Alarm ↔ excursion lifecycle with per-alarm membership (P1 hardened)."""

from __future__ import annotations

import logging
import uuid
from typing import Any, Optional

logger = logging.getLogger(__name__)

TEMP_CONDITIONS = frozenset({"high_temperature", "low_temperature"})


class AlarmExcursionBridge:
    def __init__(self, db: Any) -> None:
        if not hasattr(db, "execute") or not hasattr(db, "query"):
            raise RuntimeError(
                "AlarmExcursionBridge requires a backend with execute/query "
                "(SQLite Database). PostgreSQL business bridge is not supported."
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
        existing_link = db.query(
            """
            SELECT l.excursion_id FROM excursion_alarm_links l
            JOIN excursion_events e ON e.excursion_id = l.excursion_id
            WHERE l.alarm_key=? AND l.active=1 AND e.zone_id=? AND e.status='open'
            """,
            (alarm_key, zone_id),
        )
        if existing_link:
            return existing_link[0]["excursion_id"]

        rows = db.query(
            """
            SELECT * FROM excursion_events
            WHERE zone_id = ? AND status = 'open'
              AND started_at <= ?
              AND (ended_at IS NULL OR ended_at >= ?)
            ORDER BY started_at DESC
            """,
            (zone_id, association_ts, association_ts),
        )
        if len(rows) > 1:
            raise ValueError(
                f"ambiguous excursion association for {alarm_key} at {association_ts}"
            )
        if len(rows) == 1:
            eid = rows[0]["excursion_id"]
        else:
            eid = f"exc-{uuid.uuid4().hex}"
            started_at = association_ts
            db.execute(
                """
                INSERT INTO excursion_events
                (excursion_id, zone_id, started_at, ended_at, severity, source_alarm_key, status)
                VALUES (?, ?, ?, NULL, ?, ?, 'open')
                """,
                (eid, zone_id, started_at, severity, alarm_key),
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
                db.execute(
                    """
                    UPDATE excursion_events
                    SET ended_at = COALESCE(ended_at, ?), status = 'closed'
                    WHERE excursion_id=? AND status='open'
                    """,
                    (event_ts, eid),
                )
                closed += 1
                try:
                    from business.excursion_correlation import ExcursionCorrelationService
                    from business.impact_engine import BusinessImpactEngine

                    corr = ExcursionCorrelationService(db)
                    exposures = corr.correlate(eid, as_of=event_ts)
                    impact = BusinessImpactEngine(db)
                    for exp in exposures:
                        if exp.get("quantity_exposed", 0) > 0:
                            impact.record_exposure_value(
                                excursion_id=eid,
                                lot_id=exp["lot_id"],
                                quantity=exp["quantity_exposed"],
                                as_of=event_ts,
                            )
                except Exception as auto_exc:
                    logger.error(
                        "Exposure automation failed for excursion %s: %s",
                        eid,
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
                                eid,
                                str(auto_exc)[:1000],
                                event_ts,
                            ),
                        )
                    except Exception as persist_exc:
                        logger.error(
                            "Could not persist automation failure record: %s", persist_exc
                        )
        return closed

    def reconcile_orphan_excursions(self, *, event_ts: Optional[str] = None) -> int:
        """Close only proven stale excursions; missing links alone are not proof."""
        from datetime import datetime, timezone

        ts = event_ts or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        open_rows = self.db.query(
            "SELECT excursion_id FROM excursion_events WHERE status='open'"
        )
        closed = 0
        for row in open_rows:
            eid = row["excursion_id"]
            active = self.db.query(
                "SELECT COUNT(*) AS c FROM excursion_alarm_links WHERE excursion_id=? AND active=1",
                (eid,),
            )
            links = self.db.query(
                "SELECT COUNT(*) AS c FROM excursion_alarm_links WHERE excursion_id=?",
                (eid,),
            )
            n_active = int(active[0]["c"])
            n_links = int(links[0]["c"])
            zone_rows = self.db.query(
                "SELECT zone_id FROM excursion_events WHERE excursion_id=?", (eid,)
            )
            zone_id = zone_rows[0]["zone_id"] if zone_rows else None
            if not zone_id:
                continue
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
            if (n_active == 0 and n_links > 0
                    and int(active_alarms[0]["c"]) == 0
                    and int(pending[0]["c"]) == 0):
                self.db.execute(
                    """
                    UPDATE excursion_events
                    SET ended_at=COALESCE(ended_at, ?), status='closed'
                    WHERE excursion_id=? AND status='open'
                    """,
                    (ts, eid),
                )
                closed += 1
        return closed
