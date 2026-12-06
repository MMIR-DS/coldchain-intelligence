# Business Intelligence Layer

## Data flow (example)

```
Sensor reading → Alarm / Excursion event
                      ↓
Inventory reconstruction (lot × zone × as_of / known_at)
                      ↓
Excursion lot exposure (segmented by movements)
                      ↓
Business impact (EXPOSURE_VALUE OBSERVED, EXPECTED_LOSS ESTIMATED,
                 ACTUAL_LOSS only with dispose disposition)
```

## Modules

| Module | Role |
|--------|------|
| `business/inventory_engine.py` | Historical stock by lot/zone |
| `business/excursion_correlation.py` | Exposure during excursion intervals |
| `business/impact_engine.py` | Financial impact with evidence class |
| `database/schema_business.sql` | BI tables |

## Not claimed

- Live ERP/WMS integration
- ROI without investment baseline
- Energy from temperature inference
- Production regulatory release decisions


## Stage 2 lifecycle and correction semantics

- A zone has one canonical open temperature excursion. If legacy or manually-created duplicate open excursions overlap, activation merges them into the earliest-started row, moves alarm links to that row, and marks duplicate rows `merged` with `merged_into` lineage. The original excursion rows remain for audit; merged rows are not treated as active excursions.
- When recovery finds a proven orphan, closure uses the latest authoritative clear-event timestamp from the alarm/link/outbox history. It does not substitute the process wall clock. Missing event-time evidence is recorded as an automation failure and the excursion remains open for review.
- Closing an excursion runs final exposure correlation and exposure-value recording. Failures are retained in `business_automation_failures`; they are not silently treated as a successful financial calculation.
- Original `excursion_lot_exposures` and `business_impact_records` rows remain immutable. If recalculation differs, pass an explicit `correction_reason` to `ExcursionCorrelationService.correlate(...)` or `BusinessImpactEngine.record_exposure_value(...)`. The new snapshot is appended to `excursion_lot_exposure_revisions` or `business_impact_revisions`; no original ledger row is overwritten.
- Device `last_seen` advances independently from the boot-epoch/sequence watermark. An older boot can prove a later event-time observation without rolling back current device metadata.
- `ingestion_metrics.identity_collisions` records payload identity collisions on both SQLite and PostgreSQL backends.

- Read models `v_excursion_lot_exposures_effective` and `v_business_impact_records_effective` expose the latest appended revision. KPI summaries and unique-exposure valuation read these effective views, while the original base tables remain unchanged.
