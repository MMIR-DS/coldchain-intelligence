# Correctness & Integrity Sprint Plan

## Findings verified in code
| ID | Issue | Root cause |
|----|-------|------------|
| P0-A | UPDATE bypasses integrity | Triggers are INSERT-only |
| P1-A | Alarm/excursion non-atomic | Bridge runs before `commit_alarm_transition` |
| P1-B | Gross exposure unscoped | Aggregates all EXPOSURE_VALUE without as_of/zone |
| P1-C | Incomplete treated as COMPUTED | Zero/fallback paths |

## Plan
1. Migration 007: UPDATE triggers mirroring INSERT invariants + sites currency
2. Alarm activate/clear: persist alarm first, then bridge; reconcile from alarm_state
3. Exposure: scope gross; pass known_at; INCOMPLETE when reconstruction fails
