# Alarm Recovery Design (Sprint A)

## Transaction boundary
`commit_alarm_transition` in one SQLite transaction:
1. `alarm_state` upsert
2. `alarm_events` insert
3. optional `notification_outbox`
4. **`alarm_lifecycle_outbox`** row (`idempotency_key = alarm_key|event_type|occurred_at`)

If any step fails → full rollback.

## Processing
`LifecycleOutboxProcessor.process_pending()` claims PENDING/RETRYABLE → bridge → PROCESSED.
Original `occurred_at` is used for bridge (INV-08).

## Recovery on restart
`AlarmEngine.recover_state()`:
1. Reload pending timers
2. Drain lifecycle outbox
3. `reconcile_orphan_excursions`
4. `reconcile_missing_associations` (ACTIVE temp alarm without active link)

## Concurrency
Single-worker assumption; claim via status=PROCESSING.
