# P0 Remediation (Independent Audit F-001, F-002, F-003, F-006 minimal)

| Finding | Fix | Tests |
|---------|-----|-------|
| F-001 future ts suppresses alarms | Plausibility gate in alarm engine; do not advance `_last_eval_ts` | `test_alarm_engine_ignores_future_without_advancing_watermark` |
| F-002 quality event broken | Correct `record_quality_event` kwargs; extreme future quarantined | `test_extreme_future_timestamp_quarantined_not_alarming` |
| F-003 non-temp → excursion | Bridge only for `high_temperature` / `low_temperature` | `test_offline_alarm_does_not_open_temperature_excursion`, `test_temp_alarm_still_opens_excursion` |
| F-006 minimal DB invariants | Triggers: qty>0, currency=USD, kwh>=0 | `test_db_trigger_rejects_eur_impact`, `test_db_trigger_rejects_negative_movement` |

Config: `event_ts_future_skew_s` (default 300), `event_ts_past_skew_s` (default 7d).

Not in this P0: full concurrent disposition locking across processes, multi-zone unique exposure, PG live tests, auth.
