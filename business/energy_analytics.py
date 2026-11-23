"""Energy analytics — meter or explicitly synthetic records only.

Never infer kWh from temperature or alarm events.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional


class EnergyAnalytics:
    ENERGY_UNIT = "kWh"

    def __init__(self, db: Any, *, base_currency: str = "USD") -> None:
        self.db = db
        cur = (base_currency or "USD").upper()
        if cur != "USD":
            raise ValueError("project currency is fixed to USD")
        self.base_currency = "USD"

    def record(
        self,
        *,
        site_id: str,
        period_start: str,
        period_end: str,
        kwh: float,
        cost_minor: Optional[int] = None,
        currency: Optional[str] = None,
        source: str = "synthetic",
        asset_id: Optional[str] = None,
        notes: str = "",
        energy_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        currency = (currency or self.base_currency).upper()
        if currency != self.base_currency:
            raise ValueError(
                f"energy currency {currency} conflicts with project {self.base_currency}"
            )
        if source not in ("synthetic", "meter"):
            raise ValueError("source must be synthetic or meter")
        if kwh is None or float(kwh) < 0:
            raise ValueError("kwh must be non-negative")
        if period_end <= period_start:
            raise ValueError("period_end must be after period_start")
        eid = energy_id or f"en-{uuid.uuid4().hex[:12]}"
        self.db.execute(
            """
            INSERT INTO energy_records
            (energy_id, site_id, asset_id, period_start, period_end, kwh, cost_minor, currency, source, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                eid,
                site_id,
                asset_id,
                period_start,
                period_end,
                float(kwh),
                cost_minor,
                currency,
                source,
                notes,
            ),
        )
        return {
            "energy_id": eid,
            "kwh": float(kwh),
            "unit": self.ENERGY_UNIT,
            "source": source,
            "cost_minor": cost_minor,
            "currency": currency,
        }

    def summary(
        self,
        site_id: Optional[str] = None,
        *,
        period_start: Optional[str] = None,
        period_end: Optional[str] = None,
    ) -> Dict[str, Any]:
        rows = self.db.query("SELECT * FROM energy_records")
        if site_id:
            rows = [r for r in rows if r["site_id"] == site_id]
        if period_start:
            rows = [r for r in rows if r["period_end"] > period_start]
        if period_end:
            rows = [r for r in rows if r["period_start"] < period_end]

        def _agg(subset: List[Any]) -> Dict[str, Any]:
            kwh = sum(float(r["kwh"]) for r in subset)
            cost = sum(int(r["cost_minor"] or 0) for r in subset)
            missing_cost = sum(1 for r in subset if r["cost_minor"] is None)
            return {
                "record_count": len(subset),
                "total_kwh": kwh,
                "unit": self.ENERGY_UNIT,
                "total_cost_minor": cost,
                "currency": self.base_currency,
                "records_missing_cost": missing_cost,
                "data_complete": missing_cost == 0 and len(subset) > 0,
            }

        meter = [r for r in rows if r["source"] == "meter"]
        synth = [r for r in rows if r["source"] == "synthetic"]
        return {
            "meter": _agg(meter),
            "synthetic": _agg(synth),
            # Combined only with explicit warning — never treat as pure measured
            "all_sources_combined": {
                **_agg(rows),
                "warning": "Combined total mixes meter and synthetic; do not report as measured consumption",
            },
            "limitation": "Do not infer kWh from temperature; sources are explicit.",
            "period_filter": {"start": period_start, "end": period_end},
        }

    def intensity(
        self,
        *,
        site_id: str,
        product_quantity: float,
        product_unit: str = "kg",
        source: str = "meter",
        period_start: Optional[str] = None,
        period_end: Optional[str] = None,
    ) -> Dict[str, Any]:
        """kWh per product unit — denominator must be supplied by caller (not inferred)."""
        if product_quantity is None or float(product_quantity) <= 0:
            raise ValueError("product_quantity must be positive (explicit denominator)")
        if source not in ("meter", "synthetic"):
            raise ValueError("source must be meter or synthetic")
        s = self.summary(site_id, period_start=period_start, period_end=period_end)
        block = s[source]
        if block["record_count"] == 0:
            return {
                "status": "INCOMPLETE",
                "reason": f"no {source} energy records",
                "intensity": None,
            }
        intensity = block["total_kwh"] / float(product_quantity)
        return {
            "status": "COMPUTED",
            "intensity": intensity,
            "intensity_unit": f"{self.ENERGY_UNIT}/{product_unit}",
            "numerator_kwh": block["total_kwh"],
            "denominator_quantity": float(product_quantity),
            "denominator_unit": product_unit,
            "source": source,
            "currency": self.base_currency,
            "data_complete": block["data_complete"],
            "limitation": "Denominator is caller-supplied; not derived from inventory automatically.",
        }
