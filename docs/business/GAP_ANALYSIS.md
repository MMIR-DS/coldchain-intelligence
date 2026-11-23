# Business Intelligence Layer — Gap Analysis

**Date:** 2026-11-08  
**Baseline:** ColdChain Intelligence local reliability core (55 tests + 1 skip)

## Current architecture summary

Modular monolith focused on **data reliability**: simulator → virtual Zigbee → gateway buffer → ingestion → SQLite (or Postgres code path) → alarm engine → operational KPIs. No inventory, product, financial, or disposition domain.

## Current database summary

Operational: zones, devices, device_status, sensor_readings_raw/validated, quarantine, quality events, alarm thresholds/state/events, notification outbox, metrics, ground truth, retry queue, alarm_eval_outbox.

**Absent:** products, lots, movements, excursions-as-lifecycle, dispositions, cost history, energy, business impact records.

## Gap table

| Requirement | Existing | Gap | Proposed change |
|-------------|----------|-----|-----------------|
| Sites / assets master | zones only | No org/site/asset hierarchy | Add `sites`, keep zones; optional `assets` thin |
| Products & temp rules | zone thresholds only | No product SKU rules | `products`, `product_temperature_rules` (versioned) |
| Inventory reconstruction | None | Full gap | `product_lots`, `inventory_movements`, `InventoryEngine.reconstruct` |
| Excursion lifecycle | `alarm_events` (point) | No excursion interval entity | `excursion_events` linked to alarms |
| Excursion ↔ inventory | None | Full gap | `excursion_lot_exposures` + correlation service |
| Exposure / expected / actual loss | None | Full gap | `business_impact_records` + rule engine |
| Disposition | None | Full gap | `product_dispositions`, `response_actions` |
| Energy | None | Full gap | `energy_records` (explicit synthetic flag) |
| Business KPIs / ROI | Ops KPIs only | Financial KPIs missing | Extend analytics; ROI only with assumptions |
| MQTT isolation | Good separation | Must keep | Business layer reads DB only |

## Implementation sequence (this delivery)

1. Schema + seed master/inventory  
2. Inventory reconstruction engine + tests  
3. Excursion event + exposure correlation (minimal)  
4. Business impact (exposure value, expected loss ESTIMATED, actual only with disposition)  
5. Docs + demo hook (optional seed path)

**Not in this delivery:** full energy meters, Grafana BI panels, live ERP, ML, microservices.
