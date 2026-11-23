# Alarm Recovery Runbook

## Inspect pending
```sql
SELECT * FROM alarm_lifecycle_outbox WHERE status IN ('PENDING','RETRYABLE_FAILED','PROCESSING');
```

## Terminal failures
```sql
SELECT * FROM alarm_lifecycle_outbox WHERE status='TERMINAL_FAILED';
```

## Rerun recovery
```python
from alarm_engine.engine import AlarmEngine
eng = AlarmEngine(config, db)
eng.recover_state()
```

## Missing associations
```python
from alarm_engine.lifecycle_outbox import LifecycleOutboxProcessor
LifecycleOutboxProcessor(db, bridge).reconcile_missing_associations()
```

Do not manually close excursions without checking other active temp alarms in the zone.
