"""Correlate temperature excursions with inventory exposure (segmented by movements)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional

from business.inventory_engine import InventoryEngine, _parse_ts, _norm_ts

CALC_VERSION = "excursion-exposure-1.1"


def _same_optional_ts(left: Any, right: Any) -> bool:
    if left is None or right is None:
        return left is None and right is None
    return _parse_ts(left) == _parse_ts(right)


class ExcursionCorrelationService:
    def __init__(self, db: Any) -> None:
        self.db = db
        self.inventory = InventoryEngine(db)

    def _zone_temp_extremes(
        self, zone_id: str, start: str, end: str
    ) -> tuple[Optional[float], Optional[float]]:
        """Best-effort measured MIN and MAX temp in zone during window."""
        try:
            rows = self.db.query(
                """
                SELECT MIN(temperature) AS tmin, MAX(temperature) AS tmax
                FROM sensor_readings_validated
                WHERE zone_id = ? AND event_timestamp >= ? AND event_timestamp <= ?
                  AND temperature IS NOT NULL
                """,
                (zone_id, start, end),
            )
            if not rows:
                return None, None
            tmin = rows[0]["tmin"]
            tmax = rows[0]["tmax"]
            return (
                float(tmin) if tmin is not None else None,
                float(tmax) if tmax is not None else None,
            )
        except Exception:
            return None, None

    def _base_unit_for_lot(self, lot_id: str) -> str:
        rows = self.db.query(
            """
            SELECT p.base_unit FROM product_lots l
            JOIN products p ON p.product_id = l.product_id
            WHERE l.lot_id = ?
            """,
            (lot_id,),
        )
        if not rows:
            return "kg"
        return (rows[0]["base_unit"] or "kg").lower()

    def _product_rule_for_lot(self, lot_id: str, at_ts: str) -> Optional[Dict[str, Any]]:
        rows = self.db.query(
            """
            SELECT r.* FROM product_lots l
            JOIN product_temperature_rules r ON r.product_id = l.product_id
            WHERE l.lot_id = ?
              AND r.valid_from <= ?
              AND (r.valid_to IS NULL OR r.valid_to > ?)
            ORDER BY r.valid_from DESC LIMIT 1
            """,
            (lot_id, at_ts, at_ts),
        )
        return dict(rows[0]) if rows else None

    def ensure_excursion(
        self,
        *,
        excursion_id: str,
        zone_id: str,
        started_at: str,
        ended_at: Optional[str] = None,
        severity: str = "high",
        source_alarm_key: Optional[str] = None,
    ) -> None:
        self.db.execute(
            """
            INSERT INTO excursion_events
            (excursion_id, zone_id, started_at, ended_at, severity, source_alarm_key, status)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT DO NOTHING
            """,
            (
                excursion_id,
                zone_id,
                started_at,
                ended_at,
                severity,
                source_alarm_key,
                "closed" if ended_at else "open",
            ),
        )

    def correlate(
        self,
        excursion_id: str,
        lot_ids: Optional[List[str]] = None,
        *,
        as_of: Optional[str] = None,
        known_at: Optional[str] = None,
        correction_reason: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM excursion_events WHERE excursion_id = ?", (excursion_id,)
        )
        if not rows:
            raise ValueError(f"unknown excursion {excursion_id}")
        ex = rows[0]
        zone_id = ex["zone_id"]
        start = _parse_ts(ex["started_at"])
        if ex["ended_at"]:
            end = _parse_ts(ex["ended_at"])
        else:
            if as_of is None:
                raise ValueError(
                    "open excursion requires as_of= explicit reference time (no default +1h)"
                )
            end = _parse_ts(as_of)

        if lot_ids is None:
            lot_rows = self.db.query("SELECT lot_id FROM product_lots WHERE status = 'open'")
            lot_ids = [r["lot_id"] for r in lot_rows]

        # Split points: start, end, and movement times in between for each lot
        results: List[Dict[str, Any]] = []
        for lot_id in lot_ids:
            movs = self.db.query(
                """
                SELECT occurred_at FROM inventory_movements
                WHERE lot_id = ? AND occurred_at > ? AND occurred_at < ?
                ORDER BY occurred_at
                """,
                (lot_id, ex["started_at"], ex["ended_at"] or end.isoformat()),
            )
            boundaries = [start]
            for m in movs:
                boundaries.append(_parse_ts(m["occurred_at"]))
            boundaries.append(end)
            # unique sorted
            bounds = sorted(set(boundaries))

            total_qty_time = 0.0
            peak_qty = 0.0
            for i in range(len(bounds) - 1):
                t0, t1 = bounds[i], bounds[i + 1]
                if t1 <= t0:
                    continue
                # inventory at start of segment
                mid = t0 + (t1 - t0) / 2
                recon = self.inventory.reconstruct(
                    lot_id,
                    zone_id,
                    as_of=t0.isoformat().replace("+00:00", "Z"),
                    known_at=known_at,
                )
                if not recon.is_financially_usable():
                    q = 0.0
                else:
                    q = max(0.0, recon.quantity)
                hours = (t1 - t0).total_seconds() / 3600.0
                total_qty_time += q * hours
                peak_qty = max(peak_qty, q)

            base_unit = self._base_unit_for_lot(lot_id)
            exposure_id = f"exp-{excursion_id}-{lot_id}"
            exposure_end_s = ex["ended_at"] or end.isoformat().replace("+00:00", "Z")
            existing = self.db.query(
                "SELECT * FROM excursion_lot_exposures WHERE exposure_id=?",
                (exposure_id,),
            )
            exposure_revision = 1
            revision_id = None
            normalized_known_at = _norm_ts(known_at) if known_at else None
            if existing:
                old = dict(existing[0])
                mismatched = (
                    abs(float(old["quantity_exposed"]) - float(peak_qty)) > 1e-9
                    or abs(float(old["quantity_time_hours"]) - float(total_qty_time)) > 1e-9
                    or _parse_ts(old["exposure_start"]) != _parse_ts(ex["started_at"])
                    or _parse_ts(old["exposure_end"]) != _parse_ts(exposure_end_s)
                    or str(old["calc_version"]) != str(CALC_VERSION)
                    or (not _same_optional_ts(old.get("known_at"), normalized_known_at))
                )
                if mismatched:
                    if not (correction_reason or "").strip():
                        raise ValueError(
                            f"exposure recalculation mismatch for {exposure_id}; "
                            "pass correction_reason to append a versioned correction"
                        )
                    versions = [dict(v) for v in self.db.query(
                        "SELECT * FROM excursion_lot_exposure_revisions WHERE exposure_id=? ORDER BY revision DESC",
                        (exposure_id,),
                    )]
                    matched = next((v for v in versions
                        if str(v["correction_reason"]) == correction_reason.strip()
                        and abs(float(v["quantity_exposed"]) - float(peak_qty)) <= 1e-9
                        and abs(float(v["quantity_time_hours"]) - float(total_qty_time)) <= 1e-9
                        and _parse_ts(v["exposure_start"]) == _parse_ts(ex["started_at"])
                        and _parse_ts(v["exposure_end"]) == _parse_ts(exposure_end_s)
                        and str(v["calc_version"]) == str(CALC_VERSION)
                        and _same_optional_ts(v.get("known_at"), normalized_known_at)), None)
                    if matched:
                        exposure_revision = int(matched["revision"])
                        revision_id = matched["revision_id"]
                    else:
                        exposure_revision = max([1] + [int(v["revision"]) for v in versions]) + 1
                        revision_id = f"{exposure_id}-r{exposure_revision}"
                        self.db.execute(
                            """
                            INSERT INTO excursion_lot_exposure_revisions
                            (revision_id, exposure_id, revision, quantity_exposed, unit,
                             exposure_start, exposure_end, quantity_time_hours, calc_version,
                             known_at, correction_reason)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (revision_id, exposure_id, exposure_revision, peak_qty, base_unit,
                             ex["started_at"], exposure_end_s, total_qty_time, CALC_VERSION,
                             normalized_known_at, correction_reason.strip()),
                        )
                else:
                    versions = self.db.query(
                        "SELECT MAX(revision) AS max_revision FROM excursion_lot_exposure_revisions WHERE exposure_id=?",
                        (exposure_id,),
                    )
                    exposure_revision = max(1, int(versions[0]["max_revision"] or 1))
            else:
                self.db.execute(
                    """
                    INSERT INTO excursion_lot_exposures
                    (exposure_id, excursion_id, lot_id, zone_id, quantity_exposed, unit,
                     exposure_start, exposure_end, quantity_time_hours, calc_version, known_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (exposure_id) DO NOTHING
                    """,
                    (
                        exposure_id, excursion_id, lot_id, zone_id, peak_qty, base_unit,
                        ex["started_at"], exposure_end_s, total_qty_time, CALC_VERSION,
                        normalized_known_at,
                    ),
                )

            rule = self._product_rule_for_lot(lot_id, ex["started_at"])
            results.append(
                {
                    "exposure_id": exposure_id,
                    "exposure_revision": exposure_revision,
                    "exposure_revision_id": revision_id,
                    "lot_id": lot_id,
                    "zone_id": zone_id,
                    "quantity_exposed": peak_qty,
                    "unit": base_unit,
                    "quantity_time_hours": total_qty_time,
                    "quantity_time_unit": f"{base_unit}·h",
                    "product_rule_id": rule.get("rule_id") if rule else None,
                    "product_rule_version": rule.get("version") if rule else None,
                    "product_temp_min_c": rule.get("min_temp_c") if rule else None,
                    "product_temp_max_c": rule.get("max_temp_c") if rule else None,
                    "known_at": known_at,
                    "calc_version": CALC_VERSION,
                }
            )
            # Product rule: cold-side uses MIN, hot-side uses MAX (F-03)
            win_end = ex["ended_at"] or end.isoformat().replace("+00:00", "Z")
            tmin, tmax = self._zone_temp_extremes(zone_id, ex["started_at"], win_end)
            results[-1]["measured_min_temp_c"] = tmin
            results[-1]["measured_max_temp_c"] = tmax
            if rule and (tmin is not None or tmax is not None):
                rmin = rule.get("min_temp_c")
                rmax = rule.get("max_temp_c")
                breach = False
                if rmax is not None and tmax is not None and tmax > float(rmax):
                    breach = True
                if rmin is not None and tmin is not None and tmin < float(rmin):
                    breach = True
                results[-1]["product_rule_breach"] = breach
                results[-1]["product_rule_eval_status"] = "EVALUATED"
            else:
                results[-1]["product_rule_breach"] = None
                results[-1]["product_rule_eval_status"] = (
                    "NO_RULE" if not rule else "NO_MEASURED_TEMP"
                )
        return results
