# ColdChain Intelligence

**An Industrial IoT, Data Reliability & Operational Analytics Platform**  
*(Educational / portfolio implementation — not production-certified industrial software)*

---

## What this project is

A software-simulated multi-zone cold-storage monitoring platform that demonstrates:

1. Industrial IoT device modeling (virtual sensors + virtual Zigbee abstraction)
2. MQTT-oriented messaging (in-process bus for tests; Paho → Mosquitto for integration)
3. Reliable ingestion with identity-based deduplication and quarantine
4. Time-series oriented storage (SQLite for local; PostgreSQL/TimescaleDB schema for Docker)
5. Data-quality events and a persistent industrial alarm state machine
6. Operational KPIs (completeness ≠ availability; excursion metrics; alarm precision/recall vs ground truth)
7. Notification outbox for n8n
8. Grafana dashboard provisioning

---

## Quick start (local — verified)

No Docker required. Uses SQLite + in-process message bus.

```bash
cd coldchain-intelligence

# Optional venv
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# Unit + reliability tests (see VERSION.txt for current test count)
python -m pytest tests/ -v

# End-to-end local demo (~30–120 s of simulated time, runs fast)
python scripts/run_demo.py --duration 60 --interval 2 --seed 42 --delay-on 10
```

Demo prints:

- `Database backend` (SQLite locally)
- `Transport` (InProcessMessageBus locally)
- `Tracked identity` + proof the same `logical_identity` exists in the DB
- KPI snapshot and alarm performance vs ground truth

---

## Integration mode (Docker Desktop — code ready, run on your machine)

```bash
cp .env.example .env
# REQUIRED: change POSTGRES_PASSWORD and GRAFANA_PASSWORD
# Stack ports bind to 127.0.0.1 only; still do not expose beyond localhost.
# Compose fails closed if either password is unset. MQTT is anonymous in this demo.
# Set POSTGRES_PASSWORD and GRAFANA_PASSWORD. Compose injects the
# PostgreSQL URL into the simulator container; do not hardcode a DSN in .env.
# The simulator runs as UID 10001 with a read-only root filesystem.

docker compose up -d
docker compose run --rm simulator
```

| Service    | Port  | Role                          |
|------------|-------|-------------------------------|
| Mosquitto  | 1883  | MQTT broker                   |
| TimescaleDB| 5432  | Time-series database          |
| Grafana    | 3000  | Dashboards (admin / .env)     |
| n8n        | 5678  | Workflows (create owner account on first visit) |
| Mailpit    | 8025  | Local email UI (SMTP 1025)    |

**Rules**

- If `COLDCHAIN_DB_URL` is `postgresql://...`, connection failure is **fatal** (no silent SQLite fallback).
- `--require-integration` forces real backends and exits non-zero if unavailable.
- Compose simulator service already passes `--require-integration`.

---

## Architecture (summary)

```
Simulator → Virtual Zigbee Adapter → Edge Gateway (SQLite buffer)
        → Transport (In-process bus  OR  Mosquitto via Paho)
        → Ingestion (validate, dedupe, quarantine)
        → DB (SQLite  OR  TimescaleDB)
        → Alarm Engine + KPI Engine
        → notification_outbox → n8n → Mailpit
        → Grafana (same DB in Docker)
```

Message identity: `device_id:boot_epoch:sequence_number` (DB unique constraint).  
MQTT QoS 1 is **not** relied on for deduplication.

See `docs/architecture/overview.md` and `docs/adr/001-message-identity.md`.

---

## Repository layout

```
coldchain-intelligence/
├── simulator/           # Multi-zone sensors + fault injection + ground truth
├── virtual_zigbee/      # Software Zigbee abstraction (not a real stack)
├── gateway/             # Store-and-forward SQLite buffer
├── ingestion/           # Validate, dedupe, quarantine, metrics
├── alarm_engine/        # Event-time persistent state machine
├── analytics/           # KPI engine (completeness vs availability)
├── database/
│   ├── schema.sql              # SQLite
│   ├── schema_postgres.sql     # Timescale hypertables + continuous aggregate
│   ├── db.py                   # SQLite backend
│   ├── postgres_db.py          # Postgres backend
│   └── factory.py              # Selects backend; fail-hard for Postgres
├── shared/              # Envelope, config, bus, MQTT client, virtual clock
├── n8n/workflows/       # Importable outbox → Mailpit workflow
├── grafana/             # 3 dashboards + datasource provisioning
├── mosquitto/           # Broker config
├── tests/               # unit + reliability tests (see pytest / VERSION.txt)
├── docs/                # Architecture, ADR, KPI dictionary, test report
├── scripts/run_demo.py  # Local and integration entry point
├── docker-compose.yml
├── Dockerfile
├── .env.example
└── requirements.txt
```

---

## KPI definitions (short)

| KPI | Meaning |
|-----|---------|
| **Data completeness** | `observed / (window_s / sampling_interval_s) × 100` — pipeline volume |
| **Device availability** | Fraction of window where inter-sample gaps ≤ stale threshold — device uptime |
| Excursion duration / count / peak / degree-minutes | Per-device first, then zone aggregate |
| Alarm precision / recall / latency | Matched to simulator ground-truth windows |

Full formulas: `docs/kpi_dictionary/kpi_dictionary.md`.

---

## Verified vs not verified

| Capability | Status |
|------------|--------|
| Simulator, envelope, identity, SQLite ingestion, quarantine, dedup | **Verified** (pytest + demo) |
| Event-time alarms, pending cancel (non-violation), restart recovery (pending_since) | **Verified** |
| KPI completeness vs availability, per-device excursions | **Verified** (8 synthetic tests) |
| Ground-truth precision/recall on local demo | **Verified** |
| Demo prints backend/transport + identity proof in DB | **Verified** |
| `--require-integration` fails without Postgres URL | **Verified** |
| Virtual Zigbee | **Simulated** (by design) |
| In-process bus | **Simulated** MQTT |
| PostgreSQL/Timescale backend | **Live integration-tested in CI** (schema, hypertable, deduplication, atomic invalid quarantine) |
| Paho MQTT transport | **Live Mosquitto integration-tested in CI** (QoS 1 failure handling and persistent-session recovery) |
| Combined simulator → Mosquitto → TimescaleDB Compose path | **Not yet covered end-to-end by CI; run the documented host acceptance procedure** |
| Grafana 3 dashboards + datasource | **Present; historical queries are time-bounded and tested; live render needs Docker** |
| n8n Postgres outbox + Mailpit workflow | **Template with bounded retries + durable escalation** — schema/JSON tested; credentials and live n8n/SMTP acceptance remain operator tasks |
| Late replay | **Event-time watermark enforced; delayed readings audited without rewinding alarms** |
| Retention | **Dry-run-first SQLite / TimescaleDB maintenance runner; protected audit/business records** |
| Container hardening | **Non-root image, healthcheck, restricted Compose simulator; image build tested in CI** |

Historical test snapshot: `docs/test_reports/reliability_test_report.md`. For current counts, use the machine-readable `ci-evidence` artifact attached to each GitHub Actions run; static version files do not carry mutable test totals.

---

## Scheduled retention maintenance

The retention runner remains dry-run by default. An optional Compose maintenance service can execute it daily without coupling it to the simulator:

```bash
docker compose --profile maintenance up -d retention-maintenance
docker compose logs -f retention-maintenance
```

By default, the service waits 24 hours before its first run and performs scheduled **dry runs**. To permit scheduled deletion, set `RETENTION_APPLY_ENABLED=true` in `.env` before starting the service. Review a manual dry run (`python scripts/retention_maintenance.py`), confirm the retention windows, and preserve a restorable backup before enabling apply mode. The service is opt-in and is not started by the default Compose profile.

Set `RETENTION_INITIAL_DELAY_SECONDS` and `RETENTION_INTERVAL_SECONDS` to change the initial delay and recurring interval. Stop the service with `docker compose --profile maintenance stop retention-maintenance`.

## Limitations (explicit)

1. No physical hardware or real Zigbee RF/mesh.
2. Local default path uses SQLite + in-process bus.
3. The full Mosquitto + Timescale + Grafana + n8n Compose stack still needs a developer-machine run; CI exercises the broker and database integrations separately, not the complete stack or Grafana/n8n UI.
4. MQTT QoS 1 PUBACK means the broker accepted the message, not that ingestion committed it. The MQTT subscriber uses manual acknowledgments: it ACKs after processing succeeds or after a durable retry-queue/local-spool write. If both recovery writes fail, the message remains unacknowledged for broker redelivery through its persistent session. The gateway buffer itself is still cleared on broker PUBACK, so this depends on broker persistence and is not an exactly-once or unconditional end-to-end guarantee.
5. Thermal model is simplified (noise + exponential door-open style excursions (base fixed at fault start)), not a full building physics model.
6. Not certified for regulated pharmaceutical cold-chain use.

---

## Recommended acceptance demo on your machine

1. `docker compose up -d`
2. `docker compose run --rm simulator`
3. In Timescale: `SELECT logical_identity, device_id, event_timestamp FROM sensor_readings_raw LIMIT 5;`
4. Confirm the identity printed by the demo appears in that result set
5. Grafana → Cold Storage Operations / Data Reliability / Alarm Performance
6. Import `n8n/workflows/alarm_notification.json` and trigger an alarm path → Mailpit UI `:8025`
7. Stop Mosquitto briefly, restart, confirm gateway replay (buffer path)
8. Review retention first: `python scripts/retention_maintenance.py`; apply only after checking the report with `--apply`

---

---

## Late replay policy

Readings are retained in the raw/validated history according to their quality classification. Alarm evaluation is event-time ordered per alarm condition. If a reading arrives behind the persisted alarm watermark, it is not allowed to rewind alarm state or create a stale clear/activation. The engine records a `late_reading_ignored` quality event with reason `event_time_before_alarm_watermark`. Because the watermark is evaluated per alarm condition, one delayed reading can create more than one quality-event row; this is audit detail, not duplicate sensor ingestion. The reading remains available for historical analysis and does not retroactively rewrite prior alarm decisions.

## Retention and maintenance

The retention runner is conservative and **dry-run by default**:

```bash
python scripts/retention_maintenance.py
python scripts/retention_maintenance.py --apply
```

Defaults (overridable with the matching `RETENTION_*_DAYS` environment variables):

| Data | Default retention |
|---|---:|
| Raw and validated sensor readings | 180 days |
| Data-quality events and quarantine | 365 days |
| Ingestion metrics | 365 days |
| Alarm event history | 730 days |
| Sent notification outbox rows | 180 days |
| Completed alarm-evaluation and ingestion-retry rows | 30 days |
| Published gateway buffer rows | 7 days |
| Failed local spool files | 90 days |

SQLite deletion is performed in bounded batches. On TimescaleDB, expired raw/validated chunks are removed with `drop_chunks`; other PostgreSQL tables are deleted in bounded batches. Review the dry-run report before using `--apply`.

The following are intentionally **not** automatically pruned: pending or failed work, active gateway messages, `message_identity` (deduplication history), alarm lifecycle outbox, notification escalation records, ground truth, inventory movements, dispositions, impact/exposure records, correction revisions, and automation-failure records. These records support recovery, auditability, or business-history integrity. Failed spool files are retained until their explicit failed-file retention period; redrive remains a separate operator action.

The runner remains dry-run by default. The opt-in Compose maintenance profile schedules daily dry runs after a configurable initial delay. Scheduled deletions require RETENTION_APPLY_ENABLED=true; review a manual dry run and preserve a restorable backup first. The durable message_identity ledger is not pruned; see docs/identity_retention.md for the upgrade boundary and deduplication contract.

## Notification retries and escalation

The n8n template retries failed notification delivery with exponential backoff and jitter, capped at one hour. When the notification outbox exhausts its retry budget, it creates a durable row in `notification_escalations`. A separate workflow branch claims those rows and emails the configured supervisor; escalation-email delivery has its own bounded retry budget. Exhausted escalation rows remain in `failed` for manual intervention.

The workflow is still an importable template: PostgreSQL and SMTP credentials, recipient addresses, and a live n8n acceptance run must be configured by the operator. CI validates the workflow structure and database schema; it does not claim that n8n or SMTP delivery has been live-tested.

## Container security

The application image runs as UID/GID 10001, uses one dependency manifest, includes a dependency/storage health probe, and excludes local secrets and database files from the build context. The Compose simulator service uses a read-only root filesystem, a writable `/data` volume, a bounded `/tmp` tmpfs, no added Linux capabilities, and `no-new-privileges`. MQTT remains an anonymous localhost-only demo service; do not expose it to an untrusted network.

## Licence & disclaimer

Provided for education and portfolio demonstration. Not production-validated industrial software.


### Seeded demo and gateway buffer

The edge gateway buffers by `logical_identity`. Re-running a seeded demo against the same buffer file can no-op as duplicates. Wipe `GATEWAY_BUFFER` / `*/gateway_buffer.db` between runs when you need a clean store-and-forward buffer.


### Secrets

Before non-demo deploys: `python scripts/check_demo_secrets.py` (or set `DEMO_MODE=1` only for local demos).


## Business Intelligence Layer (inventory & impact)

Optional domain tables and engines (SQLite-compatible):

- Historical **inventory reconstruction** (`business.InventoryEngine`)
- **Excursion ↔ lot exposure** with quantity-time segments
- **Business impact** records: exposure value (OBSERVED), expected loss (ESTIMATED), actual loss only from disposition evidence

See `docs/business/GAP_ANALYSIS.md` and `docs/business/README.md`.

```bash
python -m pytest tests/business tests/ -q
```


### Business demo

```bash
python scripts/run_business_demo.py
```

Walks: inventory → excursion exposure → response (MTTA) → disposition → actual loss → energy (synthetic) → KPI summary.
