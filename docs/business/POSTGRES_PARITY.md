# PostgreSQL business parity status

## What exists
- `database/schema_postgres.sql` — core IoT/reliability tables
- `database/schema_business_postgres.sql` — business DDL (sites, lots, movements, impact, energy, loss_verifications)
- `PostgresDatabase._init_schema` concatenates both scripts on connect

## What is NOT verified
- Full method parity of every business Python path against `PostgresDatabase`
- Hypertables for business facts
- Production role separation / RLS
- Repeatable PostgreSQL integration coverage in CI

## Label
**CORE SENSOR PATH LIVE-SMOKE-TESTED / FULL BUSINESS PARITY NOT VERIFIED**

The Docker TimescaleDB + Mosquitto simulator path was smoke-tested locally.
SQLite remains the primary verified path for business calculations.
