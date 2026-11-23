# Post-Audit Remediation Report

**Date:** 2026-11-09

## 1. Findings verified / rejected

| ID | Status | Outcome |
|----|--------|---------|
| Hardcoded USD | CONFIRMED | Fixed via `BASE_CURRENCY` / `COLDCHAIN_BASE_CURRENCY` (EUR\|USD) |
| Mixed units | CONFIRMED | Movements must match product `base_unit` |
| zone-1 hardcode | CONFIRMED | Multi-zone stock resolution |
| Non-atomic disposition | CONFIRMED | Single `connection()` transaction |
| Clamp negative stock | CONFIRMED | Status `INVALID`; no clamp for valuation |
| Open excursion +1h | CONFIRMED | Requires explicit `as_of` |
| Alarm→excursion | CONFIRMED gap | `AlarmExcursionBridge` added (not yet wired into alarm hot path by default) |
| Unique exposure MAX | CONFIRMED weak | Still documented; gross vs unique API retained |
| PG business parity | CONFIRMED incomplete | **NOT IMPLEMENTED** — documented |

## 2. Currency policy

- Config: `AppConfig.base_currency` / env `COLDCHAIN_BASE_CURRENCY`
- Allowed: **EUR** or **USD** only
- Default: **USD** (matches existing seed `unit_cost_minor`)
- No FX conversion code introduced
- Energy records reject conflicting currency

## 3. Files changed

- `shared/config.py` — base_currency
- `business/inventory_engine.py` — units, INVALID, no clamp
- `business/disposition_service.py` — multi-zone, atomic
- `business/impact_engine.py` — project currency
- `business/energy_analytics.py` — currency check
- `business/excursion_correlation.py` — as_of / known_at
- `business/alarm_excursion_bridge.py` — new
- `docs/POST_AUDIT_REMEDIATION_PLAN.md`
- `tests/business/test_gate1_integrity.py`

## 4. Tests executed

```
python -m pytest tests/ -q
→ 78 passed, 1 skipped
```

## 5. Demos

- `run_business_demo.py` → completed successfully
- `run_demo.py --duration 60 --interval 2 --seed 42 --delay-on 10` → completed; Identity in DB True; TP=3 smoke-scale

## 6. Labels

| Item | Label |
|------|--------|
| Gate 1 integrity (currency, units, disposition, INVALID stock) | IMPLEMENTED AND TESTED |
| as_of for open excursions | IMPLEMENTED AND TESTED (via correlation API) |
| AlarmExcursionBridge | IMPLEMENTED BUT NOT FULLY TESTED (not wired to live alarm path) |
| Interval-merge unique exposure | NOT IMPLEMENTED (max/gross vs unique still approximate) |
| PostgreSQL business schema parity | NOT IMPLEMENTED |
| Actual-loss multi-party verification workflow | NOT IMPLEMENTED (dispose still OBSERVED loss evidence) |

## 7. Remaining limitations

- Unique exposure is not full interval-merge accounting
- Bridge must be called by ops path explicitly
- Postgres BI tables not ported
- ROI remains placeholder without invented inputs

## Phase 2 (2026-11-09)

| Item | Status |
|------|--------|
| Alarm→excursion bridge wired into AlarmEngine | IMPLEMENTED AND TESTED |
| Open excursion requires as_of | IMPLEMENTED AND TESTED |
| Product temperature rules on exposure | IMPLEMENTED AND TESTED |
| known_at on correlate | IMPLEMENTED AND TESTED |
| Sweep-line unique exposure | IMPLEMENTED AND TESTED |
| Repeated activation single open excursion | IMPLEMENTED AND TESTED |

Tests: `tests/business/test_phase2_excursion.py`
Suite: 84 passed, 1 skipped

## Phase 3 (2026-11-09) — Financial credibility

| Item | Status |
|------|--------|
| loss_verifications table + verify_disposition_loss() | IMPLEMENTED AND TESTED |
| actual loss requires verification by default | IMPLEMENTED AND TESTED |
| AVOIDED_LOSS COUNTERFACTUAL with baseline/assumptions | IMPLEMENTED AND TESTED |
| ROI incomplete without full inputs; never validated=true | IMPLEMENTED AND TESTED |
| Quarantine ≠ actual loss | regression tested |

Suite: 88 passed, 1 skipped

## Phase 4 (2026-11-09) — Energy & KPI integrity

| Item | Status |
|------|--------|
| Meter vs synthetic separated in summary | IMPLEMENTED AND TESTED |
| No temperature→energy API | IMPLEMENTED AND TESTED |
| Intensity with explicit denominator | IMPLEMENTED AND TESTED |
| KPI catalog with definitions | IMPLEMENTED AND TESTED |
| Incomplete intensity without quantity | IMPLEMENTED AND TESTED |
| Currency on energy costs | regression |

Suite: 93 passed, 1 skipped

## Phase 5 (2026-11-09) — Platform

| Item | Status |
|------|--------|
| schema_migrations + migrate.py | IMPLEMENTED AND TESTED (SQLite) |
| migrations/001–003 | IMPLEMENTED AND TESTED |
| schema_business_postgres.sql | IMPLEMENTED BUT NOT FULLY TESTED (no live PG) |
| PostgresDatabase applies business DDL | IMPLEMENTED BUT NOT FULLY TESTED |
| SQLite remains primary verified path | CONFIRMED |

See `docs/business/POSTGRES_PARITY.md`, `docs/business/MIGRATIONS.md`
