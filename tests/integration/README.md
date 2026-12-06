# Live integration test contract

GitHub Actions starts real service containers:

- Eclipse Mosquitto 2.0 on `localhost:1883`
- TimescaleDB 2.17.2 / PostgreSQL 16 on `localhost:5432`

The integration suite is mandatory in CI. The workflow sets
`COLDCHAIN_REQUIRE_INTEGRATION=1`; missing service connection variables fail
collection rather than silently skipping the tests. Local developers may run
the ordinary unit/reliability suite without services; integration modules then
skip unless the corresponding environment variables are set.

Run the suite against live services:

```bash
export MQTT_HOST=127.0.0.1 MQTT_PORT=1883
export COLDCHAIN_DB_URL=postgresql://coldchain:password@127.0.0.1:5432/coldchain
export COLDCHAIN_REQUIRE_INTEGRATION=1
python -m pytest tests/integration/ -v --tb=short
```

Coverage includes Paho QoS 1 callback-failure behavior and persistent-session
recovery, PostgreSQL/Timescale schema initialization, hypertable availability,
atomic invalid-reading quarantine rollback, and concurrent duplicate delivery.
These tests do not constitute production certification or validate Grafana
rendering, n8n delivery, physical Zigbee, or the full Docker Compose stack.
