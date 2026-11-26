"""Product disposition — multi-zone stock check; atomic disposition + WRITE_OFF."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from business.inventory_engine import InventoryEngine

ALLOWED = {
    "quarantine",
    "release",
    "dispose",
    "write_off",
    "transfer",
    "inspect",
}


class DispositionService:
    def __init__(self, db: Any, *, base_currency: str = "USD") -> None:
        self.db = db
        self.base_currency = base_currency.upper()
        if self.base_currency not in ("EUR", "USD"):
            raise ValueError("base_currency must be EUR or USD")

    def zones_with_stock(self, lot_id: str, as_of: str) -> List[Dict[str, Any]]:
        inv = InventoryEngine(self.db)
        zones = self.db.query("SELECT zone_id FROM zones")
        out = []
        for z in zones:
            r = inv.reconstruct(lot_id, z["zone_id"], as_of=as_of)
            if r.quantity > 1e-9 and r.is_financially_usable():
                out.append({"zone_id": z["zone_id"], "quantity": r.quantity, "unit": r.base_unit})
        return out

    def record(
        self,
        *,
        lot_id: str,
        quantity: float,
        decision_type: str,
        decided_at: Optional[str] = None,
        excursion_id: Optional[str] = None,
        unit: Optional[str] = None,
        evidence_class: str = "OBSERVED",
        notes: str = "",
        actor: str = "operator",
        disposition_id: Optional[str] = None,
        zone_id: Optional[str] = None,
        verified_loss: bool = False,
    ) -> Dict[str, Any]:
        dtype = decision_type.lower().strip()
        if dtype not in ALLOWED:
            raise ValueError(f"decision_type must be one of {sorted(ALLOWED)}")
        if quantity is None or float(quantity) <= 0:
            raise ValueError("quantity must be positive")
        lots = self.db.query("SELECT lot_id FROM product_lots WHERE lot_id = ?", (lot_id,))
        if not lots:
            raise ValueError(f"unknown lot {lot_id}")
        did = disposition_id or f"disp-{uuid.uuid4().hex[:12]}"
        ts = decided_at or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        inv = InventoryEngine(self.db)
        prows = self.db.query(
            """
            SELECT p.base_unit FROM product_lots l
            JOIN products p ON p.product_id = l.product_id WHERE l.lot_id = ?
            """,
            (lot_id,),
        )
        base_unit = (prows[0]["base_unit"] if prows else "kg") or "kg"
        base_unit = base_unit.lower()
        if unit is None:
            unit = base_unit
        elif unit.lower() != base_unit.lower():
            raise ValueError(
                f"disposition unit {unit!r} incompatible with product base_unit {base_unit!r}"
            )
        unit = unit.lower()

        # Stock plan is computed inside a backend-specific write lock.
        moves = []
        try:
            with self.db.connection() as conn:
                try:
                    conn.execute("BEGIN IMMEDIATE")
                except Exception:
                    # psycopg2 connections use PostgreSQL transaction locking below.
                    pass
                is_postgres = hasattr(conn, "cursor") and hasattr(self.db, "_pg_sql")
                pg_cursor = None
                if is_postgres:
                    pg_cursor = conn.cursor()
                    pg_cursor.execute(
                        "SELECT lot_id FROM product_lots WHERE lot_id=%s FOR UPDATE",
                        (lot_id,),
                    )
                # Re-check stock under the write lock so concurrent disposals serialize
                if zone_id:
                    stock = inv.reconstruct(lot_id, zone_id, as_of=ts)
                    if not stock.is_financially_usable() or float(quantity) - stock.quantity > 1e-6:
                        raise ValueError(
                            f"insufficient valid stock in {zone_id}: need {quantity}, "
                            f"have {stock.quantity} ({stock.data_completeness})"
                        )
                    zones_plan = [(zone_id, float(quantity))]
                else:
                    available = self.zones_with_stock(lot_id, ts)
                    need = float(quantity)
                    zones_plan = []
                    for a in available:
                        if need <= 1e-9:
                            break
                        take = min(need, a["quantity"])
                        zones_plan.append((a["zone_id"], take))
                        need -= take
                    if need > 1e-6:
                        raise ValueError(
                            f"disposition quantity {quantity} exceeds total available "
                            f"stock across zones"
                        )
                placeholder = "%s" if is_postgres else "?"
                ph = lambda n: ", ".join([placeholder] * n)
                if is_postgres:
                    with pg_cursor:
                        cur = pg_cursor
                        cur.execute(
                            f"""
                            INSERT INTO product_dispositions
                            (disposition_id, lot_id, excursion_id, quantity, unit, decision_type,
                             decided_at, evidence_class, notes, actor)
                            VALUES ({ph(10)})
                            """,
                            (
                                did, lot_id, excursion_id, float(quantity), unit, dtype,
                                ts, evidence_class, notes, actor,
                            ),
                        )
                else:
                    conn.execute(
                        """
                        INSERT INTO product_dispositions
                        (disposition_id, lot_id, excursion_id, quantity, unit, decision_type,
                         decided_at, evidence_class, notes, actor)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            did, lot_id, excursion_id, float(quantity), unit, dtype,
                            ts, evidence_class, notes, actor,
                        ),
                    )
                if dtype in ("dispose", "write_off"):
                    for zid, qty in zones_plan:
                        mid = f"wo-{did}-{zid}"
                        rec_now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                        params = (
                            mid, lot_id, qty, unit, zid, ts, rec_now,
                            f"disp-{did}-{zid}", f"auto write-off disposition {did}",
                        )
                        movement_sql = """
                            INSERT INTO inventory_movements
                            (movement_id, lot_id, movement_type, quantity, unit, from_zone_id, to_zone_id,
                             occurred_at, recorded_at, external_ref, notes)
                            VALUES (?, ?, 'WRITE_OFF', ?, ?, ?, NULL, ?, ?, ?, ?)
                            """
                        if is_postgres:
                            with conn.cursor() as cur:
                                cur.execute(
                                    self.db._pg_sql(movement_sql),
                                    params,
                                )
                        else:
                            conn.execute(movement_sql, params)
                        moves.append(mid)
        except Exception:
            raise

        return {
            "disposition_id": did,
            "lot_id": lot_id,
            "quantity": float(quantity),
            "decision_type": dtype,
            "decided_at": ts,
            "evidence_class": evidence_class,
            "is_loss": dtype in ("dispose", "write_off"),
            "verified_loss": bool(verified_loss) and dtype in ("dispose", "write_off"),
            "zones": [{"zone_id": z, "quantity": q} for z, q in zones_plan],
            "write_off_movements": moves,
        }

    def history(self, lot_id: Optional[str] = None) -> List[Dict[str, Any]]:
        if lot_id:
            rows = self.db.query(
                "SELECT * FROM product_dispositions WHERE lot_id = ? ORDER BY decided_at",
                (lot_id,),
            )
        else:
            rows = self.db.query("SELECT * FROM product_dispositions ORDER BY decided_at")
        return [dict(r) for r in rows]
