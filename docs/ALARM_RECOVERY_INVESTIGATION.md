# Alarm Recovery Investigation

## Authoritative state
- Alarm: `alarm_state` + `alarm_events` (via `commit_alarm_transition`)
- Excursion: `excursion_events` + `excursion_alarm_links`
- Failures: `business_automation_failures`

## Prior failure boundary
1. `commit_alarm_transition` commits alarm ACTIVE
2. Separate call to `excursion_bridge.on_alarm_activated`
3. If (2) fails, alarm stays ACTIVE, optional failure row
4. `recover_state` reloads timers + `reconcile_orphan_excursions` (only closes open excursions with inactive links)
5. **Missing:** recreate association for ACTIVE temp alarms without links

## Sequence (before Sprint A)
```
evaluate → delay-on → commit_alarm_transition → bridge.on_activated
                                                    ↓ fail
                                          failure row; no association
restart → recover_state → orphans closed only; active alarm still unlink
```

## Design choice
Transactional Outbox in same SQLite transaction as alarm transition:
`alarm_state` + `alarm_events` + `alarm_lifecycle_outbox` OR rollback all.
