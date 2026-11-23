# ColdChain Intelligence – Architecture Overview

## System Context

```
┌─────────────┐     ┌──────────────────┐     ┌─────────────┐
│  Simulator  │────▶│ Virtual Zigbee   │────▶│   Gateway   │
│  (Python)   │     │ Adapter (sim)    │     │ SQLite buf  │
└─────────────┘     └──────────────────┘     └──────┬──────┘
                                                     │ QoS 1
                                                     ▼
                                              ┌─────────────┐
                                              │  MQTT Bus   │
                                              │ (Mosquitto  │
                                              │  or in-proc)│
                                              └──────┬──────┘
                                                     │
                                                     ▼
                                              ┌─────────────┐
                                              │  Ingestion  │
                                              │  Service    │
                                              └──────┬──────┘
                                                     │
                          ┌──────────────────────────┼──────────────────────────┐
                          ▼                          ▼                          ▼
                   ┌─────────────┐           ┌─────────────┐           ┌─────────────┐
                   │  Raw Store  │           │  Validated  │           │ Quarantine  │
                   └─────────────┘           └──────┬──────┘           └─────────────┘
                                                    │
                          ┌─────────────────────────┼─────────────────────────┐
                          ▼                         ▼                         ▼
                   ┌─────────────┐           ┌─────────────┐           ┌─────────────┐
                   │ Data Quality│           │ Alarm Engine│           │  KPI Engine │
                   └─────────────┘           └──────┬──────┘           └─────────────┘
                                                    │
                                                    ▼
                                             ┌─────────────┐
                                             │ Notification│
                                             │   Outbox    │
                                             └──────┬──────┘
                                                    │
                                                    ▼
                                             ┌─────────────┐
                                             │    n8n      │
                                             │  Workflows  │
                                             └─────────────┘
```

## Design Principles

1. **Message identity at source** – `device_id:boot_epoch:sequence_number` is unique and enforced by DB constraint. MQTT QoS 1 is not relied upon for deduplication.
2. **Raw vs validated separation** – every accepted message is stored raw; only quality-passed records enter the validated hypertable (or SQLite equivalent).
3. **Store-and-forward at the edge** – Gateway writes to SQLite before publish; removal only after ACK.
4. **Alarm state is durable** – the state machine lives in the database so restarts recover active alarms.
5. **n8n is outside the hot path** – it consumes an outbox table; ingestion never calls external notification APIs.
6. **Simulation is explicit** – Virtual Zigbee is labelled as a software abstraction; no claim of real RF behaviour.

## Topic Contract

| Topic | Purpose | Retain | QoS |
|-------|---------|--------|-----|
| `coldchain/events/sensor` | Normalised sensor envelopes | No | 1 |
| `coldchain/devices/{id}/state` | Device state (optional) | No | 1 |
| `coldchain/devices/{id}/availability` | online/offline | Yes | 1 |
| `coldchain/gateway/status` | Gateway health | Yes | 1 |

## Delivery Guarantees (documented limitations)

- At-least-once from gateway to broker under normal operation.
- Downstream deduplication by logical identity.
- No claim of zero message loss across arbitrary multi-day outages without additional archival.
- Exactly-once notification delivery is **not** promised; outbox uses lease + retry.