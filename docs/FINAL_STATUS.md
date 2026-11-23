# Final Project Status — ColdChain Intelligence

**Date:** 2026-11-07  
**Authoritative test count:** see `VERSION.txt` and `docs/test_reports/reliability_test_report.md` (regenerate with `pytest`).

## Verified locally (Python + SQLite + in-process bus)

- Automated tests: run `python -m pytest tests/ -q` (expect see VERSION.txt passed, 1 skipped without Docker)
- Demo: identity proof in DB; consumer retry + local spool; alarm outbox
- Single-transaction `persist_accepted_reading` is the production write path

## Implemented, not live-tested here

- PostgreSQL/Timescale schema + backend methods
- Paho MQTT client
- Docker Compose (127.0.0.1 binds), Grafana, n8n template, Mailpit

## Known residual gaps

- Post-PUBACK loss window if persist, enqueue, and spool all fail
- Integration path not executed in all review environments
- Alarm precision/recall on demo is smoke-scale
- Global DB RLock limits throughput
- Gateway buffer is identity-deduped: wipe `gateway_buffer.db` between seeded demo runs if reusing the same data dir


## Postgres parity (implemented, not live-run here)

- `commit_alarm_transition`, `last_event_ts` upsert, identity collision quarantine mirror SQLite.
- Still requires a live Timescale/Postgres integration test environment to claim verified.
