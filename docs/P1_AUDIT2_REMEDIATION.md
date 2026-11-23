# P1 Remediation (Independent Audit #2)

| ID | Fix | Status |
|----|-----|--------|
| P1-3 / F-04 | `unit_cost_minor` only reads USD cost rows | IMPLEMENTED AND TESTED |
| P1-2 / F-05 | Mixed units → INVALID + not financially usable; DB trigger unit vs base_unit | IMPLEMENTED AND TESTED |
| P1-4 / F-06 | `reconcile_orphan_excursions` + called from `recover_state` | IMPLEMENTED AND TESTED |
| P1-1 / F-08 | `PostgresDatabase.execute` + `_pg_sql`; PG CHECKs for USD/qty | IMPLEMENTED BUT NOT LIVE-TESTED |
| P1-5 | amount_minor >= 0, cost currency triggers | IMPLEMENTED AND TESTED |

Live PostgreSQL business suite: still NOT run in this environment.
