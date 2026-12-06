"""Business KPIs — explicit definitions; incomplete data visible."""

from __future__ import annotations

from typing import Any, Dict, List, Optional


# Catalog: definition, grain, numerator, denominator, unit, limitations
KPI_CATALOG = {
    "exposure_value": {
        "definition": "Inventory value exposed during excursions (per impact records)",
        "grain": "lot × excursion",
        "numerator": "SUM(amount_minor) WHERE impact_type=EXPOSURE_VALUE (latest correction revision)",
        "denominator": None,
        "unit": "minor currency units",
        "limitations": "Gross sum may double-count overlaps; use unique_lot_exposure_value for unique",
    },
    "actual_loss": {
        "definition": "Verified dispose/write_off loss",
        "grain": "disposition",
        "numerator": "SUM(ACTUAL_LOSS amount_minor)",
        "denominator": None,
        "unit": "minor currency units",
        "limitations": "Requires loss_verifications; not equal to exposure",
    },
    "expected_loss": {
        "definition": "Configured fraction of exposure",
        "grain": "lot × excursion",
        "numerator": "SUM(EXPECTED_LOSS)",
        "denominator": None,
        "unit": "minor currency units",
        "limitations": "ESTIMATED only",
    },
    "excursion_count": {
        "definition": "Count of excursion_events",
        "grain": "site/zone",
        "numerator": "COUNT(excursions)",
        "denominator": None,
        "unit": "count",
        "limitations": "Open vs closed not weighted by duration here",
    },
    "energy_intensity_meter": {
        "definition": "Metered kWh per product quantity",
        "grain": "site × period",
        "numerator": "SUM(meter kWh)",
        "denominator": "caller-supplied product quantity",
        "unit": "kWh/unit",
        "limitations": "Synthetic excluded; denominator not auto-inventory",
    },
}


class BusinessKPIService:
    def __init__(self, db: Any, *, base_currency: str = "USD") -> None:
        self.db = db
        cur = (base_currency or "USD").upper()
        if cur != "USD":
            raise ValueError("project currency is fixed to USD")
        self.base_currency = "USD"

    def catalog(self) -> Dict[str, Any]:
        return dict(KPI_CATALOG)

    def product_impact_summary(self) -> Dict[str, Any]:
        rows = self.db.query(
            """
            SELECT impact_type, evidence_class, currency,
                   SUM(amount_minor) AS total_minor, COUNT(*) AS n
            FROM v_business_impact_records_effective
            GROUP BY impact_type, evidence_class, currency
            """
        )
        by_type = [dict(r) for r in rows]
        exposure_rows = [
            r for r in by_type
            if r.get("impact_type") == "EXPOSURE_VALUE"
        ]
        gross_exposure_minor = sum(int(r["total_minor"]) for r in exposure_rows)
        lot_rows = self.db.query(
            """
            SELECT DISTINCT lot_id FROM v_business_impact_records_effective
            WHERE impact_type='EXPOSURE_VALUE' AND lot_id IS NOT NULL
            """
        )
        exposure_intervals = self.db.query(
            "SELECT exposure_end FROM v_excursion_lot_exposures_effective"
        )
        if exposure_intervals:
            as_of = max(str(r["exposure_end"]) for r in exposure_intervals)
        else:
            as_of = None
        unique_exposure_minor = None
        if as_of:
            try:
                from business.impact_engine import BusinessImpactEngine
                impact = BusinessImpactEngine(self.db)
                unique_exposure_minor = sum(
                    int(
                        impact.unique_lot_exposure_value(
                            str(r["lot_id"]), as_of=as_of
                        ).get("unique_exposure_value_minor") or 0
                    )
                    for r in lot_rows
                )
            except Exception:
                unique_exposure_minor = None
        # Verified actual loss only (join loss_verifications)
        verified_actual = self.db.query(
            """
            SELECT COALESCE(SUM(i.amount_minor), 0) AS total_minor, COUNT(*) AS n
            FROM v_business_impact_records_effective i
            JOIN loss_verifications v ON v.disposition_id = i.disposition_id
            WHERE i.impact_type = 'ACTUAL_LOSS'
            """
        )
        unverified_actual = self.db.query(
            """
            SELECT COALESCE(SUM(i.amount_minor), 0) AS total_minor, COUNT(*) AS n
            FROM v_business_impact_records_effective i
            LEFT JOIN loss_verifications v ON v.disposition_id = i.disposition_id
            WHERE i.impact_type = 'ACTUAL_LOSS' AND v.disposition_id IS NULL
            """
        )
        currencies = {r["currency"] for r in by_type if r.get("currency")}
        mixed = len(currencies) > 1
        disp = self.db.query(
            """
            SELECT decision_type, COUNT(*) AS n, SUM(quantity) AS qty
            FROM product_dispositions GROUP BY decision_type
            """
        )
        return {
            "impact_by_type": by_type,
            "gross_exposure_value_minor": gross_exposure_minor,
            "unique_exposure_value_minor": unique_exposure_minor,
            "exposure_valuation": "gross" if unique_exposure_minor is None else "gross_and_unique",
            "verified_actual_loss_minor": int(verified_actual[0]["total_minor"]),
            "verified_actual_loss_count": int(verified_actual[0]["n"]),
            "unverified_actual_loss_minor": int(unverified_actual[0]["total_minor"]),
            "unverified_actual_loss_count": int(unverified_actual[0]["n"]),
            "disposition_distribution": [dict(r) for r in disp],
            "currency": self.base_currency,
            "currency_mixed": mixed,
            "data_complete": not mixed,
            "definitions": {
                "EXPOSURE_VALUE": KPI_CATALOG["exposure_value"]["definition"],
                "EXPECTED_LOSS": KPI_CATALOG["expected_loss"]["definition"],
                "ACTUAL_LOSS": KPI_CATALOG["actual_loss"]["definition"],
                "AVOIDED_LOSS": "COUNTERFACTUAL — not auto-inferred from alarms",
            },
            "limitations": [
                "Do not treat EXPOSURE_VALUE as actual loss",
                "ACTUAL_LOSS requires verification records",
            ],
        }

    def excursion_ops_summary(self) -> Dict[str, Any]:
        exc = self.db.query("SELECT COUNT(*) AS c FROM excursion_events WHERE status <> 'merged'")
        open_c = self.db.query(
            "SELECT COUNT(*) AS c FROM excursion_events WHERE status='open'"
        )
        closed = self.db.query(
            "SELECT COUNT(*) AS c FROM excursion_events WHERE status='closed'"
        )
        return {
            "excursion_count": int(exc[0]["c"]),
            "open_excursions": int(open_c[0]["c"]),
            "closed_excursions": int(closed[0]["c"]),
            "definition": KPI_CATALOG["excursion_count"],
            "note": "MTTA/MTTR require response_actions; use ResponseService.metrics_for_excursion",
        }

    def energy_kpi(
        self,
        *,
        site_id: str,
        product_quantity: Optional[float] = None,
        product_unit: str = "kg",
        period_start: Optional[str] = None,
        period_end: Optional[str] = None,
    ) -> Dict[str, Any]:
        from business.energy_analytics import EnergyAnalytics

        en = EnergyAnalytics(self.db, base_currency=self.base_currency)
        summary = en.summary(site_id, period_start=period_start, period_end=period_end)
        out: Dict[str, Any] = {
            "site_id": site_id,
            "meter": summary["meter"],
            "synthetic": summary["synthetic"],
            "definition": KPI_CATALOG["energy_intensity_meter"],
            "currency": self.base_currency,
        }
        if product_quantity is None:
            out["intensity"] = {
                "status": "INCOMPLETE",
                "reason": "product_quantity denominator not supplied",
            }
        else:
            out["intensity"] = en.intensity(
                site_id=site_id,
                product_quantity=product_quantity,
                product_unit=product_unit,
                source="meter",
                period_start=period_start,
                period_end=period_end,
            )
        return out

    def simple_roi_placeholder(
        self,
        *,
        avoided_loss_minor: int | None = None,
        energy_savings_minor: int | None = None,
        labor_savings_minor: int | None = None,
        operating_cost_minor: int | None = None,
        investment_minor: int | None = None,
        allow_incomplete: bool = False,
    ) -> Dict[str, Any]:
        """ROI only when all inputs supplied; never invents savings."""
        inputs = {
            "avoided_loss_minor": avoided_loss_minor,
            "energy_savings_minor": energy_savings_minor,
            "labor_savings_minor": labor_savings_minor,
            "operating_cost_minor": operating_cost_minor,
            "investment_minor": investment_minor,
        }
        missing = [k for k, v in inputs.items() if v is None]
        if missing and not allow_incomplete:
            return {
                "status": "INCOMPLETE",
                "validated": False,
                "missing_inputs": missing,
                "formula": "Net = AvoidedLoss + EnergySavings + LaborSavings - OperatingCost; ROI = Net/Investment*100",
                "limitation": "ROI not calculated — supply all inputs or allow_incomplete=True for placeholder",
            }
        al = int(avoided_loss_minor or 0)
        es = int(energy_savings_minor or 0)
        ls = int(labor_savings_minor or 0)
        oc = int(operating_cost_minor or 0)
        inv = int(investment_minor or 0)
        net = al + es + ls - oc
        roi_pct = (net / float(inv) * 100.0) if inv > 0 else None
        return {
            "status": "PLACEHOLDER" if allow_incomplete and missing else "COMPUTED",
            "validated": False,
            "net_benefit_minor": net,
            "roi_percent": roi_pct,
            "inputs": {k: int(v or 0) for k, v in inputs.items()},
            "missing_inputs": missing,
            "formula": "Net = AvoidedLoss + EnergySavings + LaborSavings - OperatingCost; ROI = Net/Investment*100",
            "evidence_class": "COUNTERFACTUAL" if al else "ESTIMATED",
            "limitation": "ROI is not a validated financial claim; inputs are caller-supplied.",
        }
