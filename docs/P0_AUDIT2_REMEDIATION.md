# P0 Remediation (Independent Audit 2026-11-09 #2)

| ID | Fix | Status |
|----|-----|--------|
| F-03 | Product rule uses MIN and MAX temperature | IMPLEMENTED AND TESTED |
| F-01 | Exposure automation logs ERROR + `business_automation_failures` row | IMPLEMENTED AND TESTED |
| F-02 | Stock re-check inside `BEGIN IMMEDIATE` | IMPLEMENTED AND TESTED |
| F-07 | `_seed_business_demo` gated by `demo_mode` / `DEMO_MODE` env | IMPLEMENTED AND TESTED |
| F-06 partial | `reconcile_orphan_excursions()` available | IMPLEMENTED |

Default: `DEMO_MODE=1` (seed on). Production-like: `DEMO_MODE=0`.
