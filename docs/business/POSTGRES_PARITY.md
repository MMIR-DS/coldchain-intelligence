# PostgreSQL business parity status

## What exists
- `database/schema_postgres.sql` — core IoT/reliability tables
- `database/schema_business_postgres.sql` — business DDL (sites, lots, movements, impact, energy, loss_verifications)
- `PostgresDatabase._init_schema` concatenates both scripts on connect

## What is NOT verified
- Live Timescale/Postgres execution in CI or this environment
- Full method parity of every business Python path against `PostgresDatabase`
- Hypertables for business facts
- Production role separation / RLS

## Label
**IMPLEMENTED (DDL) / NOT LIVE-TESTED (runtime)**

SQLite remains the primary verified path for business calculations.
