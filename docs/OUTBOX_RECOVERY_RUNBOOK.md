# Outbox Recovery Runbook

## Inspect stuck PROCESSING
```sql
SELECT event_id, status, claimed_at, attempt_count, last_error
FROM alarm_lifecycle_outbox WHERE status='PROCESSING';
```

## Recover expired claims
```python
from alarm_engine.lifecycle_outbox import LifecycleOutboxProcessor
proc = LifecycleOutboxProcessor(db, bridge, lease_seconds=60)
proc.recover_expired_claims()
proc.process_pending()
```

## Payload conflict
Conflict raises `ValueError` during `commit_alarm_transition`. Inspect original row by `idempotency_key`. Do not overwrite.

## Unlinked open excursions
```python
proc.classify_unlinked_open_excursions()
proc.reconcile_unlinked_open_excursions()
```

Classifications: RECOVERABLE_MISSING_LINK | STALE_ORPHAN | PENDING_TRANSITION | AMBIGUOUS

## Full restart recovery
```python
eng = AlarmEngine(config, db)
eng.recover_state()
```
