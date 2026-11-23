"""Operational response actions tied to excursions (MTTA/MTTR inputs)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from business.inventory_engine import _parse_ts


class ResponseService:
    def __init__(self, db: Any) -> None:
        self.db = db

    def record(
        self,
        *,
        excursion_id: str,
        action_type: str,
        occurred_at: Optional[str] = None,
        actor: str = "operator",
        notes: str = "",
        action_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        ex = self.db.query(
            "SELECT excursion_id FROM excursion_events WHERE excursion_id = ?",
            (excursion_id,),
        )
        if not ex:
            raise ValueError(f"unknown excursion {excursion_id}")
        aid = action_id or f"act-{uuid.uuid4().hex[:12]}"
        ts = occurred_at or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        self.db.execute(
            """
            INSERT INTO response_actions
            (action_id, excursion_id, action_type, occurred_at, actor, notes)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (aid, excursion_id, action_type.lower(), ts, actor, notes),
        )
        return {"action_id": aid, "excursion_id": excursion_id, "action_type": action_type, "occurred_at": ts}

    def metrics_for_excursion(self, excursion_id: str) -> Dict[str, Any]:
        ex = self.db.query(
            "SELECT * FROM excursion_events WHERE excursion_id = ?", (excursion_id,)
        )
        if not ex:
            raise ValueError("unknown excursion")
        e = ex[0]
        start = _parse_ts(e["started_at"])
        actions = self.db.query(
            """
            SELECT * FROM response_actions
            WHERE excursion_id = ? ORDER BY occurred_at
            """,
            (excursion_id,),
        )
        ack = next((a for a in actions if a["action_type"] == "acknowledge"), None)
        resolve = next(
            (a for a in actions if a["action_type"] in ("resolve", "correct", "close")),
            None,
        )
        mtta_s = None
        mttr_s = None
        duration_s = None
        if ack:
            # MTTA: activation (excursion start) → first acknowledge
            mtta_s = (_parse_ts(ack["occurred_at"]) - start).total_seconds()
        end_ts = None
        if e["ended_at"]:
            end_ts = _parse_ts(e["ended_at"])
        elif resolve:
            end_ts = _parse_ts(resolve["occurred_at"])
        if end_ts is not None:
            # MTTR (restore): activation → close/resolve
            mttr_s = (end_ts - start).total_seconds()
            duration_s = mttr_s
        return {
            "excursion_id": excursion_id,
            "action_count": len(actions),
            "mtta_s": mtta_s,
            "mttr_s": mttr_s,
            "excursion_duration_s": duration_s,
            # backwards-compatible aliases with explicit meaning
            "mean_time_to_acknowledge_s": mtta_s,
            "mean_time_to_resolve_s": mttr_s,
            "definitions": {
                "mtta_s": "excursion.started_at → first acknowledge action",
                "mttr_s": "excursion.started_at → ended_at or resolve action",
            },
            "actions": [dict(a) for a in actions],
        }
