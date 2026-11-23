# Post-Audit Remediation Plan

**Date:** 2026-11-09  
**Baseline:** 71 passed, 1 skipped

| ID | Verified | Root cause | Affected | Fix | Tests | Migration | Priority |
|----|----------|------------|----------|-----|-------|-----------|----------|
| CURRENCY | CONFIRMED | Hardcoded `'USD'` in impact/energy inserts | impact_engine, energy, seed | `BASE_CURRENCY` EUR\|USD only; reject conflict | currency tests | seed uses config currency | P0 Gate1 |
| P1.1 units | CONFIRMED | movements accept any unit string | inventory_engine, schema | require product.base_unit match | unit reject tests | none | P0 |
| P1.2 FX | CONFIRMED | no FX but hardcode USD | impact, kpi, energy | project currency only | same | none | P0 |
| P1.3 zone-1 | CONFIRMED | `zone_id = "zone-1"` hardcoded | disposition_service | resolve zones with stock for lot | multi-zone tests | none | P0 |
| P1.4 atomic | CONFIRMED | separate execute calls | disposition_service, db | single transaction | rollback test | none | P0 |
| P1.5 negative | CONFIRMED | clamp to 0 for finance path | inventory_engine | status INVALID if qty<0; no clamp for valuation | invalid stock test | none | P0 |
| P2.1 alarm→exc | CONFIRMED | manual ensure_excursion only | new AlarmExcursionBridge | open/update/close from alarm | lifecycle test | none | P1 |
| P2.2 open +1h | CONFIRMED | `start + timedelta(hours=1)` | excursion_correlation | require `as_of` for open | as_of test | none | P1 |
| P2.3 product rules | PARTIAL | rules table exists, unused | excursion_correlation | attach rule ref in exposure | rule test | none | P1 |
| P2.4 known_at | PARTIAL | reconstruct supports it; correlate doesn't pass | correlation | pass known_at | known_at test | none | P1 |
| P2.5 unique max | CONFIRMED | max of amounts | impact_engine | interval merge unique exposure | overlap test | none | P1 |
| P3 evidence | PARTIAL | dispose→actual without verification flag | disposition, impact | require evidence_class OBSERVED + verified flag optional | evidence test | column optional | P2 |
| PG business | CONFIRMED incomplete | schema_business SQLite-only | docs | document NOT parity | — | — | P2 |

**Owner decision:** BASE_CURRENCY defaults to **USD** (matches existing seed costs). Switch via `COLDCHAIN_BASE_CURRENCY=EUR|USD`.
