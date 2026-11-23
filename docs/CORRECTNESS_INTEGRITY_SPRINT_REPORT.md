# Correctness & Integrity Sprint Report

**Date:** 2026-11-10

| Area | Result | Evidence |
|------|--------|----------|
| Database Integrity | FIXED_AND_TEST_VERIFIED | Migration 007 UPDATE triggers; tests reject unit/qty/currency UPDATEs |
| Alarm–Excursion Consistency | FIXED_AND_TEST_VERIFIED | Commit alarm before bridge; failure recorded; multi-alarm tests |
| Exposure Accounting | FIXED_AND_TEST_VERIFIED | Exact single-event and overlap tests (150 qty, 215 kg·h with seed movements) |
| Temporal Integrity | PARTIALLY_FIXED | known_at passed into reconstruct; gross still unscoped by as_of (documented) |
| Migration Safety | FIXED_AND_TEST_VERIFIED | 007 idempotent IF NOT EXISTS triggers |
| Regression Suite | FIXED_AND_TEST_VERIFIED | 133 passed, 1 skipped |

## Commands
```
python -m pytest tests/ -q  → 133 passed, 1 skipped
python scripts/run_business_demo.py → success
python scripts/run_demo.py --duration 60 ... → success
```

## Remaining
- Gross exposure not filtered by as_of timestamp of impact rows
- PostgreSQL live not verified
- Full single-transaction alarm+bridge still not one SQLite txn
