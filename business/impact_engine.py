"""Rule-based business impact: exposure value, expected loss, actual loss.

Evidence classes: OBSERVED | ESTIMATED | COUNTERFACTUAL
Amounts in integer minor currency units.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from business.money import mul_qty_cost, format_minor

MODEL_VERSION = "impact-1.0"


class BusinessImpactEngine:
    def __init__(self, db: Any, *, base_currency: str = "USD") -> None:
        self.db = db
        cur = (base_currency or "USD").upper()
        if cur != "USD":
            raise ValueError("project currency is fixed to USD")
        self.base_currency = "USD"

    def unit_cost_minor(self, product_id: str, as_of: str) -> int:
        # F-04 / P1-3: only USD cost master data may feed valuations
        rows = self.db.query(
            """
            SELECT unit_cost_minor, currency FROM product_cost_history
            WHERE product_id = ?
              AND UPPER(COALESCE(currency, 'USD')) = 'USD'
              AND valid_from <= ?
              AND (valid_to IS NULL OR valid_to > ?)
            ORDER BY valid_from DESC LIMIT 1
            """,
            (product_id, as_of, as_of),
        )
        if not rows:
            raise ValueError(
                f"no USD cost for product {product_id} at {as_of} "
                "(non-USD cost rows are ignored)"
            )
        return int(rows[0]["unit_cost_minor"])

    def expected_loss_fraction(self) -> float:
        rows = self.db.query(
            """
            SELECT params_json FROM financial_assumptions
            WHERE name = 'expected_loss_fraction' AND valid_to IS NULL
            ORDER BY version DESC LIMIT 1
            """
        )
        if not rows:
            raise ValueError(
                "missing active financial_assumptions row for expected_loss_fraction"
            )
        return float(json.loads(rows[0]["params_json"]).get("expected_loss_fraction", 0.15))

    def record_exposure_value(
        self, *, excursion_id: str, lot_id: str, quantity: float, as_of: str,
        correction_reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        lot = self.db.query("SELECT product_id FROM product_lots WHERE lot_id = ?", (lot_id,))
        if not lot:
            raise ValueError(f"unknown lot {lot_id}")
        product_id = lot[0]["product_id"]
        cost = self.unit_cost_minor(product_id, as_of)
        if float(quantity) < 0:
            raise ValueError("cannot value negative inventory quantity")
        amount = mul_qty_cost(quantity, cost)
        impact_id = f"imp-expval-{excursion_id}-{lot_id}"
        assumptions = json.dumps({
            "unit_cost_minor": cost,
            "quantity": quantity,
            "currency": self.base_currency,
        }, sort_keys=True)
        existing = self.db.query(
            "SELECT amount_minor, assumptions_json, cost_ref FROM business_impact_records WHERE impact_id=?",
            (impact_id,),
        )
        if existing:
            try:
                prior_assumptions = json.loads(existing[0]["assumptions_json"] or "{}")
            except (TypeError, ValueError):
                prior_assumptions = {}
            mismatch = (
                int(existing[0]["amount_minor"]) != int(amount)
                or prior_assumptions != json.loads(assumptions)
                or str(existing[0]["cost_ref"] or "") != f"cost@{as_of}"
            )
            if mismatch:
                if not (correction_reason or "").strip():
                    raise ValueError(
                        f"exposure impact recalculation mismatch for {impact_id}; "
                        "pass correction_reason to append a versioned correction"
                    )
                versions = [dict(v) for v in self.db.query(
                    "SELECT * FROM business_impact_revisions WHERE impact_id=? ORDER BY revision DESC",
                    (impact_id,),
                )]
                matched = next((v for v in versions
                    if str(v["correction_reason"]) == correction_reason.strip()
                    and int(v["amount_minor"]) == int(amount)
                    and str(v["assumptions_json"] or "") == assumptions
                    and str(v.get("cost_ref") or "") == f"cost@{as_of}"), None)
                if matched:
                    revision = int(matched["revision"])
                    revision_id = matched["revision_id"]
                else:
                    revision = max([1] + [int(v["revision"]) for v in versions]) + 1
                    revision_id = f"{impact_id}-r{revision}"
                    self.db.execute(
                        """
                        INSERT INTO business_impact_revisions
                        (revision_id, impact_id, revision, amount_minor, currency,
                         assumptions_json, cost_ref, correction_reason)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (revision_id, impact_id, revision, amount, self.base_currency,
                         assumptions, f"cost@{as_of}", correction_reason.strip()),
                    )
                return {
                    "impact_id": impact_id,
                    "impact_revision": revision,
                    "impact_revision_id": revision_id,
                    "impact_type": "EXPOSURE_VALUE",
                    "amount_minor": amount,
                    "display": format_minor(amount, self.base_currency),
                    "currency": self.base_currency,
                    "evidence_class": "OBSERVED",
                    "model_version": MODEL_VERSION,
                    "correction_reason": correction_reason.strip(),
                }
        self.db.execute(
            """
            INSERT INTO business_impact_records
            (impact_id, excursion_id, lot_id, impact_type, amount_minor, currency,
             evidence_class, model_version, assumptions_json, cost_ref, exposure_ref)
            VALUES (?, ?, ?, 'EXPOSURE_VALUE', ?, ?, 'OBSERVED', ?, ?, ?, ?)
            ON CONFLICT (impact_id) DO NOTHING
            """,
            (
                impact_id,
                excursion_id,
                lot_id,
                amount,
                self.base_currency,
                MODEL_VERSION,
                assumptions,
                f"cost@{as_of}",
                f"qty={quantity}",
            ),
        )
        return {
            "impact_id": impact_id,
            "impact_revision": 1,
            "impact_revision_id": None,
            "impact_type": "EXPOSURE_VALUE",
            "amount_minor": amount,
            "display": format_minor(amount, self.base_currency),
            "currency": self.base_currency,
            "evidence_class": "OBSERVED",
            "model_version": MODEL_VERSION,
        }

    def record_expected_loss(
        self, *, excursion_id: str, lot_id: str, exposure_amount_minor: int,
        correction_reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Persist the effective expected-loss estimate.

        The original impact row is immutable. Recalculations require an explicit
        reason and append a revision to the same ledger used by exposure values.
        Repeated requests with the same reason and values are idempotent.
        """
        frac = self.expected_loss_fraction()
        amount = int(round(exposure_amount_minor * frac))
        impact_id = f"imp-exploss-{excursion_id}-{lot_id}"
        assumptions = json.dumps(
            {"expected_loss_fraction": frac, "currency": self.base_currency},
            sort_keys=True,
        )
        base_rows = self.db.query(
            "SELECT * FROM business_impact_records WHERE impact_id=?",
            (impact_id,),
        )
        if not base_rows:
            self.db.execute(
                """
                INSERT INTO business_impact_records
                (impact_id, excursion_id, lot_id, impact_type, amount_minor, currency,
                 evidence_class, model_version, assumptions_json)
                VALUES (?, ?, ?, 'EXPECTED_LOSS', ?, ?, 'ESTIMATED', ?, ?)
                ON CONFLICT (impact_id) DO NOTHING
                """,
                (
                    impact_id, excursion_id, lot_id, amount, self.base_currency,
                    MODEL_VERSION, assumptions,
                ),
            )
        else:
            effective_rows = self.db.query(
                """
                SELECT amount_minor, currency, assumptions_json, revision
                FROM v_business_impact_records_effective
                WHERE impact_id=?
                """,
                (impact_id,),
            )
            if not effective_rows:
                raise RuntimeError(f"expected-loss ledger row disappeared: {impact_id}")
            current = dict(effective_rows[0])
            same_value = (
                int(current["amount_minor"]) == amount
                and str(current["currency"]) == self.base_currency
                and json.loads(current["assumptions_json"] or "{}") == json.loads(assumptions)
            )
            if not same_value:
                reason = (correction_reason or "").strip()
                if not reason:
                    raise ValueError(
                        f"expected-loss recalculation mismatch for {impact_id}; "
                        "pass correction_reason to append a versioned correction"
                    )
                versions = [dict(v) for v in self.db.query(
                    """
                    SELECT * FROM business_impact_revisions
                    WHERE impact_id=? ORDER BY revision DESC
                    """,
                    (impact_id,),
                )]
                matched = next(
                    (
                        v for v in versions
                        if str(v["correction_reason"]) == reason
                        and int(v["amount_minor"]) == amount
                        and json.loads(v["assumptions_json"] or "{}") == json.loads(assumptions)
                        and str(v["currency"]) == self.base_currency
                    ),
                    None,
                )
                if matched is None:
                    revision = max([int(current["revision"])] + [
                        int(v["revision"]) for v in versions
                    ]) + 1
                    revision_id = f"{impact_id}-r{revision}"
                    self.db.execute(
                        """
                        INSERT INTO business_impact_revisions
                        (revision_id, impact_id, revision, amount_minor, currency,
                         assumptions_json, cost_ref, correction_reason)
                        VALUES (?, ?, ?, ?, ?, ?, NULL, ?)
                        """,
                        (
                            revision_id, impact_id, revision, amount, self.base_currency,
                            assumptions, reason,
                        ),
                    )
                else:
                    revision = int(matched["revision"])
                    revision_id = matched["revision_id"]
            else:
                revision = int(current["revision"])
                revision_id = None

        effective_rows = self.db.query(
            """
            SELECT impact_id, impact_type, amount_minor, currency, evidence_class,
                   model_version, assumptions_json, revision
            FROM v_business_impact_records_effective
            WHERE impact_id=?
            """,
            (impact_id,),
        )
        if not effective_rows:
            raise RuntimeError(f"expected-loss ledger row was not persisted: {impact_id}")
        stored = dict(effective_rows[0])
        revision_rows = self.db.query(
            """
            SELECT revision_id, correction_reason
            FROM business_impact_revisions
            WHERE impact_id=? AND revision=?
            """,
            (impact_id, int(stored["revision"])),
        )
        revision_row = dict(revision_rows[0]) if revision_rows else {}
        return {
            "impact_id": stored["impact_id"],
            "impact_revision": int(stored["revision"]),
            "impact_revision_id": revision_row.get("revision_id"),
            "impact_type": stored["impact_type"],
            "amount_minor": int(stored["amount_minor"]),
            "display": format_minor(int(stored["amount_minor"]), stored["currency"]),
            "currency": stored["currency"],
            "evidence_class": stored["evidence_class"],
            "model_version": stored["model_version"],
            "correction_reason": revision_row.get("correction_reason"),
        }

    def record_actual_loss_from_disposition(
        self, *, disposition_id: str
    ) -> Dict[str, Any]:
        """Actual loss only from dispose/write_off AND verified evidence when required.

        A disposition alone is operational evidence of a decision, not automatic
        verified financial loss.
        """
        rows = self.db.query(
            "SELECT * FROM product_dispositions WHERE disposition_id = ?",
            (disposition_id,),
        )
        if not rows:
            raise ValueError("disposition not found")
        d = rows[0]
        if d["decision_type"] not in ("dispose", "write_off"):
            raise ValueError("actual loss only from dispose/write_off dispositions")
        ver = self.db.query(
            "SELECT * FROM loss_verifications WHERE disposition_id = ?",
            (disposition_id,),
        )
        if not ver:
            raise ValueError(
                "actual loss requires loss_verifications row "
                "(inspection/finance confirmation); disposition alone is insufficient"
            )
        lot = self.db.query(
            "SELECT product_id FROM product_lots WHERE lot_id = ?", (d["lot_id"],)
        )
        cost = self.unit_cost_minor(lot[0]["product_id"], d["decided_at"])
        from business.money import mul_qty_cost, format_minor
        amount = mul_qty_cost(float(d["quantity"]), cost)
        impact_id = f"imp-actual-{disposition_id}"
        self.db.execute(
            """
            INSERT INTO business_impact_records
            (impact_id, excursion_id, lot_id, disposition_id, impact_type, amount_minor, currency,
             evidence_class, model_version, assumptions_json, exposure_ref)
            VALUES (?, ?, ?, ?, 'ACTUAL_LOSS', ?, ?, 'OBSERVED', ?, ?, ?)
            ON CONFLICT(impact_id) DO NOTHING
            """,
            (
                impact_id,
                d["excursion_id"],
                d["lot_id"],
                disposition_id,
                amount,
                self.base_currency,
                MODEL_VERSION,
                json.dumps({
                    "disposition_id": disposition_id,
                    "decision_type": d["decision_type"],
                    "currency": self.base_currency,
                    "verified": True,
                }),
                disposition_id,
            ),
        )
        return {
            "impact_id": impact_id,
            "impact_type": "ACTUAL_LOSS",
            "amount_minor": amount,
            "display": format_minor(amount, self.base_currency),
            "currency": self.base_currency,
            "evidence_class": "OBSERVED",
            "model_version": MODEL_VERSION,
            "verification_required": True,
        }

    def verify_disposition_loss(
        self,
        *,
        disposition_id: str,
        verified_by: str,
        verified_at: str | None = None,
        method: str = "manual",
        document_ref: str = "",
        notes: str = "",
        verification_id: str | None = None,
    ) -> Dict[str, Any]:
        """Record independent confirmation that a dispose decision is a verified loss."""
        from datetime import datetime, timezone
        import uuid as _uuid
        rows = self.db.query(
            "SELECT * FROM product_dispositions WHERE disposition_id = ?",
            (disposition_id,),
        )
        if not rows:
            raise ValueError("disposition not found")
        if rows[0]["decision_type"] not in ("dispose", "write_off"):
            raise ValueError("only dispose/write_off can be verified as loss")
        vid = verification_id or f"ver-{_uuid.uuid4().hex[:12]}"
        ts = verified_at or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        self.db.execute(
            """
            INSERT INTO loss_verifications
            (verification_id, disposition_id, verified_at, verified_by, method, document_ref, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (vid, disposition_id, ts, verified_by, method, document_ref, notes),
        )
        return {"verification_id": vid, "disposition_id": disposition_id, "verified_by": verified_by}

    def record_avoided_loss(
        self,
        *,
        excursion_id: str,
        lot_id: str,
        amount_minor: int,
        baseline: str,
        assumptions: dict,
        model_version: str | None = None,
    ) -> Dict[str, Any]:
        """COUNTERFACTUAL avoided loss — never inferred from alarm success alone."""
        if amount_minor < 0:
            raise ValueError("avoided loss amount must be non-negative")
        if not baseline or not assumptions:
            raise ValueError("avoided loss requires explicit baseline and assumptions")
        impact_id = f"imp-avoid-{excursion_id}-{lot_id}"
        mv = model_version or MODEL_VERSION
        self.db.execute(
            """
            INSERT INTO business_impact_records
            (impact_id, excursion_id, lot_id, impact_type, amount_minor, currency,
             evidence_class, model_version, assumptions_json)
            VALUES (?, ?, ?, 'AVOIDED_LOSS', ?, ?, 'COUNTERFACTUAL', ?, ?)
            ON CONFLICT(impact_id) DO NOTHING
            """,
            (
                impact_id,
                excursion_id,
                lot_id,
                int(amount_minor),
                self.base_currency,
                mv,
                json.dumps({
                    "baseline": baseline,
                    "assumptions": assumptions,
                    "currency": self.base_currency,
                    "warning": "COUNTERFACTUAL — not verified financial savings",
                }),
            ),
        )
        from business.money import format_minor
        return {
            "impact_id": impact_id,
            "impact_type": "AVOIDED_LOSS",
            "amount_minor": int(amount_minor),
            "display": format_minor(int(amount_minor), self.base_currency),
            "currency": self.base_currency,
            "evidence_class": "COUNTERFACTUAL",
            "baseline": baseline,
            "model_version": mv,
        }


    def unique_lot_exposure_value(
        self, lot_id: str, *, as_of: str, zone_id: str | None = None, known_at: str | None = None
    ) -> dict:
        """Unique physical inventory exposure (multi-zone aware).

        For each time segment in the *union* of exposure intervals (clipped to as_of),
        reconstruct on-hand quantity **per zone that is actively in an excursion**
        and sum those zone quantities. Peak of that sum is unique physical quantity.

        Movement times are included in segment boundaries so mid-interval stock changes
        affect quantity-time (aligned with correlate segmentation intent).

        Gross remains SUM of EXPOSURE_VALUE impact rows (may double-count events).
        """
        from business.inventory_engine import InventoryEngine, _parse_ts

        as_of_dt = _parse_ts(as_of)
        rows = self.db.query(
            """
            SELECT exposure_start, exposure_end, quantity_exposed, zone_id, excursion_id, known_at
            FROM v_excursion_lot_exposures_effective
            WHERE lot_id = ?
            ORDER BY exposure_start
            """,
            (lot_id,),
        )
        lot = self.db.query(
            "SELECT product_id FROM product_lots WHERE lot_id=?", (lot_id,)
        )
        cost = self.unit_cost_minor(lot[0]["product_id"], as_of) if lot else 0
        inv = InventoryEngine(self.db)

        impacts = self.db.query(
            """
            SELECT amount_minor FROM v_business_impact_records_effective
            WHERE lot_id = ? AND impact_type = 'EXPOSURE_VALUE'
            """,
            (lot_id,),
        )
        amounts = [int(r["amount_minor"]) for r in impacts]
        gross = sum(amounts)

        if not rows:
            return {
                "lot_id": lot_id,
                "gross_exposure_value_minor": gross,
                "unique_exposure_value_minor": max(amounts) if amounts else 0,
                "unique_physical_quantity": None,
                "method": "no_exposure_intervals",
                "status": "INCOMPLETE" if not amounts else "FALLBACK",
                "currency": "USD",
                "as_of": as_of,
            }

        intervals = []
        for r in rows:
            if known_at and r.get("known_at"):
                try:
                    if _parse_ts(r["known_at"]) > _parse_ts(known_at):
                        continue
                except Exception:
                    continue
            if zone_id and r["zone_id"] != zone_id:
                continue
            s = _parse_ts(r["exposure_start"])
            e = _parse_ts(r["exposure_end"])
            if e > as_of_dt:
                e = as_of_dt
            if s >= as_of_dt or e <= s:
                continue
            intervals.append((s, e, r["zone_id"]))
        if not intervals:
            return {
                "lot_id": lot_id,
                "gross_exposure_value_minor": gross,
                "unique_exposure_value_minor": 0,
                "unique_physical_quantity": 0.0,
                "method": "physical_inventory_multizone",
                "status": "EMPTY_AFTER_AS_OF",
                "currency": "USD",
                "as_of": as_of,
            }

        # Segment boundaries: interval edges + inventory movement times for lot
        bounds = {t for seg in intervals for t in (seg[0], seg[1])}
        mov_rows = self.db.query(
            "SELECT occurred_at FROM inventory_movements WHERE lot_id = ?",
            (lot_id,),
        )
        for m in mov_rows:
            mt = _parse_ts(m["occurred_at"])
            if intervals[0][0] < mt < as_of_dt:
                bounds.add(mt)
        bounds = sorted(bounds)

        peak_q = 0.0
        qty_time = 0.0
        unit = "kg"
        for i in range(len(bounds) - 1):
            t0, t1 = bounds[i], bounds[i + 1]
            active_zones = {z for s, e, z in intervals if s <= t0 < e}
            if not active_zones:
                continue
            q_sum = 0.0
            for z in active_zones:
                try:
                    recon = inv.reconstruct(
                        lot_id,
                        z,
                        as_of=t0.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        known_at=known_at,
                    )
                except Exception as recon_exc:
                    return {
                        "lot_id": lot_id,
                        "status": "INCOMPLETE",
                        "method": "physical_inventory_multizone",
                        "reason": f"reconstruction_failed zone={z}: {recon_exc}",
                        "gross_exposure_value_minor": gross,
                        "unique_exposure_value_minor": None,
                        "unique_physical_quantity": None,
                        "currency": "USD",
                        "as_of": as_of,
                        "known_at": known_at,
                    }
                unit = recon.base_unit or unit
                if not recon.is_financially_usable():
                    return {
                        "lot_id": lot_id,
                        "status": "INCOMPLETE",
                        "method": "physical_inventory_multizone",
                        "reason": (
                            f"reconstruction not usable zone={z} "
                            f"completeness={recon.data_completeness} warnings={recon.warnings}"
                        ),
                        "gross_exposure_value_minor": gross,
                        "unique_exposure_value_minor": None,
                        "unique_physical_quantity": None,
                        "currency": "USD",
                        "as_of": as_of,
                        "known_at": known_at,
                    }
                q_sum += max(0.0, float(recon.quantity))
            hours = (t1 - t0).total_seconds() / 3600.0
            if hours > 0:
                qty_time += q_sum * hours
            peak_q = max(peak_q, q_sum)

        unique_value = int(round(peak_q * cost))
        return {
            "lot_id": lot_id,
            "gross_exposure_value_minor": gross,
            "unique_exposure_value_minor": unique_value,
            "unique_physical_quantity": peak_q,
            "quantity_time": qty_time,
            "quantity_time_unit": f"{unit}·h",
            "double_count_risk_minor": max(0, gross - unique_value),
            "method": "physical_inventory_multizone",
            "status": "COMPUTED",
            "evidence_class": "OBSERVED",
            "as_of": as_of,
            "currency": "USD",
            "note": "unique qty = sum of on-hand over zones with active excursion; not sum of event peaks",
        }
