# P1 Remediation

| Item | Status |
|------|--------|
| Server-assigned `recorded_at` (default) | IMPLEMENTED AND TESTED |
| `allow_client_recorded_at` for controlled backfill | IMPLEMENTED AND TESTED |
| Disposition write-off uses server `recorded_at` | IMPLEMENTED AND TESTED |
| UUID excursion ids; one open per zone reuse | IMPLEMENTED AND TESTED |
| Bridge rejects non-temp conditions | IMPLEMENTED AND TESTED |
| Fail-fast if backend lacks execute/query | IMPLEMENTED AND TESTED |
| known_at column on exposures (best-effort) | IMPLEMENTED |
| Timestamp normalize on movement write | already present + tested |
| Full PG business CI | NOT IMPLEMENTED (no live PG) |
| Shared multi-zone unique exposure | NOT IMPLEMENTED (still P2) |
