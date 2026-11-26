"""Historical inventory reconstruction by lot and zone.

Temporal semantics:
- occurred_at: when the movement happened (event time)
- recorded_at: when the system learned about it
- known_at: optional knowledge cutoff (exclude movements recorded after this)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

CALC_VERSION = "inventory-reconstruct-1.0"

# Movement types and how they affect zone stock (relative to to_zone / from_zone)
INBOUND = {"OPENING", "RECEIPT", "ADJUSTMENT_IN"}
OUTBOUND = {"DISPATCH", "WRITE_OFF", "ADJUSTMENT_OUT"}
# TRANSFER: -from_zone, +to_zone


def _parse_ts(value: Any) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value
    s = str(value).replace("Z", "+00:00")
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _norm_ts(value: Any) -> str:
    """UTC ISO timestamp, preserving microseconds."""
    dt = _parse_ts(value)
    dt = dt.astimezone(timezone.utc)
    text = dt.strftime("%Y-%m-%dT%H:%M:%S")
    if dt.microsecond:
        text += f".{dt.microsecond:06d}"
    return text + "Z"


@dataclass
class ReconstructionResult:
    lot_id: str
    zone_id: str
    as_of: str
    known_at: Optional[str]
    quantity: float
    base_unit: str
    incoming: float
    outgoing: float
    data_completeness: str  # COMPLETE | PARTIAL | EMPTY | INVALID
    warnings: List[str] = field(default_factory=list)
    calc_version: str = CALC_VERSION
    movement_ids: List[str] = field(default_factory=list)

    def is_financially_usable(self) -> bool:
        if any(str(w).startswith("mixed_units") for w in self.warnings):
            return False
        return self.data_completeness in ("COMPLETE", "PARTIAL") and self.quantity >= 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "zone_id": self.zone_id,
            "as_of": self.as_of,
            "known_at": self.known_at,
            "quantity": self.quantity,
            "base_unit": self.base_unit,
            "incoming": self.incoming,
            "outgoing": self.outgoing,
            "data_completeness": self.data_completeness,
            "warnings": list(self.warnings),
            "calc_version": self.calc_version,
            "movement_ids": list(self.movement_ids),
        }


class InventoryEngine:
    def __init__(self, db: Any) -> None:
        self.db = db

    def reconstruct(
        self,
        lot_id: str,
        zone_id: str,
        as_of: str | datetime,
        known_at: Optional[str | datetime] = None,
        *,
        allow_negative: bool = False,
    ) -> ReconstructionResult:
        as_of_dt = _parse_ts(as_of)
        as_of_s = as_of_dt.isoformat().replace("+00:00", "Z")
        known_s = None
        known_dt = None
        if known_at is not None:
            known_dt = _parse_ts(known_at)
            known_s = known_dt.isoformat().replace("+00:00", "Z")

        warnings: List[str] = []
        rows = self.db.query(
            """
            SELECT * FROM inventory_movements
            WHERE lot_id = ?
            """,
            (lot_id,),
        )
        rows = sorted(
            [dict(r) for r in rows],
            key=lambda r: (
                _parse_ts(r["occurred_at"]),
                _parse_ts(r["recorded_at"]),
                str(r["movement_id"]),
            ),
        )
        unit = "kg"
        qty = 0.0
        incoming = 0.0
        outgoing = 0.0
        used: List[str] = []

        for r in rows:
            occ = _parse_ts(r["occurred_at"])
            if occ > as_of_dt:
                continue
            if known_dt is not None:
                rec = _parse_ts(r["recorded_at"])
                if rec > known_dt:
                    continue

            mtype = str(r["movement_type"]).upper()
            q = float(r["quantity"])
            row_unit = (r["unit"] or unit or "kg").lower()
            if unit and unit.lower() != row_unit and qty != 0:
                warnings.append(
                    f"mixed_units:{unit.lower()}+{row_unit}"
                )
            unit = row_unit
            mid = r["movement_id"]
            from_z = r["from_zone_id"]
            to_z = r["to_zone_id"]

            delta = 0.0
            if mtype == "TRANSFER":
                if to_z == zone_id:
                    delta = abs(q)
                if from_z == zone_id:
                    delta -= abs(q)
            elif mtype in INBOUND:
                if to_z == zone_id or (to_z is None and from_z is None):
                    # OPENING/RECEIPT without zone → ignore for zone-scoped
                    if to_z == zone_id:
                        delta = abs(q)
                    elif mtype == "OPENING" and to_z is None:
                        warnings.append(f"{mid}: OPENING missing to_zone_id")
                elif to_z is None and from_z is None and mtype == "OPENING":
                    warnings.append(f"{mid}: OPENING has no zone")
            elif mtype in OUTBOUND:
                if from_z == zone_id:
                    delta = -abs(q)
                elif from_z is None and to_z is None:
                    warnings.append(f"{mid}: outbound missing from_zone_id")
            else:
                warnings.append(f"{mid}: unknown movement_type {mtype}")
                continue

            if delta == 0.0 and mtype in INBOUND and to_z == zone_id:
                delta = abs(q)
            if delta == 0.0 and mtype in OUTBOUND and from_z == zone_id:
                delta = -abs(q)

            # Recompute cleanly
            delta = self._zone_delta(mtype, q, from_z, to_z, zone_id)
            if delta == 0.0:
                continue

            qty += delta
            if delta > 0:
                incoming += delta
            else:
                outgoing += -delta
            used.append(mid)

            if qty < -1e-9 and not allow_negative:
                warnings.append(
                    f"negative_inventory at {r['occurred_at']} after {mid}: {qty}"
                )

        if any(str(w).startswith("mixed_units") for w in warnings):
            completeness = "INVALID"
        elif qty < -1e-9:
            completeness = "INVALID"
            if "negative_inventory_total" not in "".join(warnings):
                warnings.append(f"negative_inventory_total:{qty}")
        elif not used:
            completeness = "EMPTY"
        elif warnings:
            completeness = "PARTIAL"
        else:
            completeness = "COMPLETE"
        return ReconstructionResult(
            lot_id=lot_id,
            zone_id=zone_id,
            as_of=as_of_s,
            known_at=known_s,
            quantity=qty,  # never clamp; INVALID when negative
            base_unit=unit,
            incoming=incoming,
            outgoing=outgoing,
            data_completeness=completeness,
            warnings=warnings,
            movement_ids=used,
        )

    @staticmethod
    def _zone_delta(
        mtype: str, q: float, from_z: Optional[str], to_z: Optional[str], zone_id: str
    ) -> float:
        aq = abs(float(q))
        mtype = mtype.upper()
        if mtype == "TRANSFER":
            d = 0.0
            if to_z == zone_id:
                d += aq
            if from_z == zone_id:
                d -= aq
            return d
        if mtype in INBOUND:
            return aq if to_z == zone_id else 0.0
        if mtype in OUTBOUND:
            return -aq if from_z == zone_id else 0.0
        return 0.0

    def record_movement(
        self,
        *,
        movement_id: str,
        lot_id: str,
        movement_type: str,
        quantity: float,
        unit: str = "kg",
        from_zone_id: Optional[str] = None,
        to_zone_id: Optional[str] = None,
        occurred_at: str,
        recorded_at: Optional[str] = None,
        external_ref: Optional[str] = None,
        notes: str = "",
        allow_client_recorded_at: bool = False,
    ) -> None:
        mtype = movement_type.upper()
        if quantity is None or float(quantity) <= 0:
            raise ValueError("quantity must be positive")
        if mtype not in INBOUND | OUTBOUND | {"TRANSFER"}:
            raise ValueError(f"invalid movement_type {mtype}")
        # Product base unit must match (no silent mix of kg and pieces)
        prows = self.db.query(
            """
            SELECT p.base_unit FROM product_lots l
            JOIN products p ON p.product_id = l.product_id
            WHERE l.lot_id = ?
            """,
            (lot_id,),
        )
        if not prows:
            raise ValueError(f"unknown lot {lot_id}")
        base = (prows[0]["base_unit"] or "kg").lower()
        if (unit or "").lower() != base:
            raise ValueError(
                f"unit {unit!r} incompatible with product base_unit {base!r}"
            )
        if mtype == "TRANSFER" and (not from_zone_id or not to_zone_id):
            raise ValueError("TRANSFER requires from_zone_id and to_zone_id")
        if mtype in INBOUND and not to_zone_id:
            raise ValueError(f"{mtype} requires to_zone_id")
        if mtype in OUTBOUND and not from_zone_id:
            raise ValueError(f"{mtype} requires from_zone_id")
        if allow_client_recorded_at and recorded_at:
            rec = recorded_at
        else:
            rec = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        self.db.execute(
            """
            INSERT INTO inventory_movements
            (movement_id, lot_id, movement_type, quantity, unit, from_zone_id, to_zone_id,
             occurred_at, recorded_at, external_ref, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                movement_id,
                lot_id,
                mtype,
                float(quantity),
                unit,
                from_zone_id,
                to_zone_id,
                _norm_ts(occurred_at),
                _norm_ts(rec),
                external_ref,
                notes,
            ),
        )
