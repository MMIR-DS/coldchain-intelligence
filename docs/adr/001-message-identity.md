# ADR 001 – Message Identity Strategy

## Status
Accepted

## Context
MQTT QoS 1 provides at-least-once delivery. Replays, gateway retries and broker restarts can produce duplicate logical sensor readings. Downstream analytics and alarms must not double-count.

## Decision
Generate a stable logical identity at the source:

```
logical_identity = device_id + ":" + boot_epoch + ":" + sequence_number
```

- `boot_epoch` – Unix seconds of last device boot / simulator start
- `sequence_number` – monotonic counter since boot (reset on reboot)

Database enforces `UNIQUE(device_id, boot_epoch, sequence_number)`.

Ingestion performs an idempotent insert; duplicates are counted but not re-validated.

## Consequences
- Reboots correctly start a new identity space.
- Clock skew on event_timestamp does not affect identity.
- Requires sequence management on the device / simulator side.