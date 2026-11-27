# Final Project Status — ColdChain Intelligence

**Date:** 2026-11-27
**Authoritative test count:** see `VERSION.txt` and `docs/test_reports/reliability_test_report.md` (regenerate with `pytest`).

## Verified locally (Python + SQLite + in-process bus)

- Automated tests: run `python -m pytest tests/ -q` (authoritative current count: VERSION.txt)
- Demo: identity proof in DB; consumer retry + local spool; alarm outbox
- Single-transaction `persist_accepted_reading` is the production write path

## Live-smoke-tested in Docker

- TimescaleDB/PostgreSQL and Paho MQTT/Mosquitto simulator path
- Observed 135 raw readings, 135 completed alarm evaluations, 6 alarm events, and 2 processed lifecycle events
- Grafana, n8n, and Mailpit containers became healthy; dashboard rendering and workflow delivery were not exercised

## Known residual gaps

- Post-PUBACK loss window if persist, enqueue, and spool all fail
- Full PostgreSQL business-method parity is not covered by repeatable CI integration tests
- Alarm precision/recall on demo is smoke-scale
- Global DB RLock limits throughput
- Gateway buffer is identity-deduped: wipe `gateway_buffer.db` between seeded demo runs if reusing the same data dir


## Postgres parity

- `commit_alarm_transition`, `last_event_ts` upsert, identity collision quarantine mirror SQLite.
- Core sensor/alarm lifecycle path was smoke-tested against live Timescale/Postgres and Mosquitto on 2026-11-27.
- Full business-method parity, production role separation/RLS, and repeatable PostgreSQL CI coverage remain unverified.
