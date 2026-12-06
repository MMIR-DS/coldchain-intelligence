# Historical reliability and operational hardening test report

**Report date:** 2026-12-06  
**Source:** GitHub Actions CI for PR #4, run #39  
**Commit tested:** 7608f3b086d55c4721b72d0e1a3e77ced5d61229  
**Result:** PASS — historical snapshot, not the current repository test total.

> For current test totals, inspect the ci-evidence-<run_number> artifact attached to the corresponding GitHub Actions run. This document preserves the evidence from PR #4 / run #39 and is not automatically updated.

## Automated results

| Validation | Result |
|---|---:|
| Unit and reliability suite | **178 passed** |
| Live integration suite | **14 passed** |
| Docker image build and inspection | **Passed** |
| Shell script hygiene | **Passed** |
| Compose configuration validation | **Passed** |
| Local demo smoke | **Passed** |

The live integration suite used a real Mosquitto broker and TimescaleDB/PostgreSQL 16. It covered the Stage 3 notification escalation schema and Timescale retention behavior, in addition to the earlier ingestion, alarm, and business-correctness integrations.

## Demo smoke

- Simulator messages: **160**
- Raw readings persisted: **160**
- Gateway publishes: **160**
- Failed publishes: **0**
- Pending gateway rows: **0**
- True positives: **3**
- False positives: **0**
- False negatives: **0**

These are synthetic demo results, not production performance claims.

## Stage 3 coverage

- Late/out-of-order readings are retained for audit and do not rewind alarm state; a quality event records the event-time watermark rejection.
- Retention dry-run and apply behavior are tested on SQLite. TimescaleDB integration verifies expired hypertable chunk pruning and preservation of the long-lived deduplication identity registry.
- Grafana historical SQL is checked for $__timeFilter; current-state panels intentionally remain unbounded.
- n8n workflow JSON is checked for exponential retry, jitter, durable escalation records, leased claims, and escalation retry limits. PostgreSQL schema creation is integration-tested.
- The application image is built in CI and inspected for non-root UID/GID 10001 and a configured healthcheck. Compose simulator least-privilege settings and the secret-free environment template are unit-tested.

## Explicitly not verified

- Full Compose simulator → Mosquitto → TimescaleDB runtime as one end-to-end acceptance path.
- Grafana UI rendering and dashboard interaction.
- Live n8n execution, SMTP delivery, credential binding, and recipient routing.
- Production load, high availability, disaster recovery, or regulated cold-chain certification.

Notification delivery remains at-least-once. At the time of this snapshot, retention was manual and dry-run by default. The opt-in maintenance Compose profile now provides scheduled dry-run execution; scheduled deletions require explicit RETENTION_APPLY_ENABLED=true and a prior operator review.
