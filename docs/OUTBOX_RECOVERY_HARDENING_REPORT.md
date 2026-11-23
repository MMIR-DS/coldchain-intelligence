# Outbox Recovery Hardening Report (Sprint A.1)

**Date:** 2026-11-12

| Finding | Status | Evidence |
|---------|--------|----------|
| Stuck PROCESSING events | FIXED_AND_TEST_VERIFIED | `recover_expired_claims` + select expired PROCESSING; test_expired_processing_claim_recovered |
| Incorrect recovery timestamp | FIXED_AND_TEST_VERIFIED | activated_at → outbox occurred_at → alarm_events; never last_event_ts; test_reconcile_uses_activated_at_not_last_event |
| Idempotency payload conflict | FIXED_AND_TEST_VERIFIED | compare zone/type/ts; ValueError on conflict; test_payload_conflict_raises |
| Excursion without links | FIXED_AND_TEST_VERIFIED | classify RECOVERABLE/STALE/PENDING/AMBIGUOUS; tests restore + stale close |
| Activation failure recovery | FIXED_AND_TEST_VERIFIED | restart after stuck PROCESSING |
| Clearing failure recovery | PARTIALLY_FIXED | multi-alarm path preserved; dedicated clear-lease matrix not fully expanded |
| Genuine restart recovery | FIXED_AND_TEST_VERIFIED | fresh process + same DB file |
| Repeated recovery | FIXED_AND_TEST_VERIFIED | idempotent process_pending / reconcile |
| Multi-Alarm behavior | FIXED_AND_TEST_VERIFIED | regression suite |
| Concurrency model | PARTIALLY_FIXED | single-worker + claim token fencing; multi-worker not claimed |

## Commands
```
python -m pytest tests/ -q  → 145 passed, 1 skipped
python scripts/run_business_demo.py → success
python scripts/run_demo.py --duration 60 --interval 2 --seed 42 --delay-on 10 → Identity True, TP=3
```

## Files changed
- `alarm_engine/lifecycle_outbox.py` (rewrite)
- `database/db.py` (payload conflict on outbox insert)
- `alarm_engine/engine.py` (unlinked reconcile on recover)
- `tests/reliability/test_outbox_recovery_hardening.py`

## Verdict
**RECOVERY HARDENING VALIDATED FOR TESTED SCENARIOS**
