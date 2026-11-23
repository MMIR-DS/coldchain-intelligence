# MQTT Topic Contract

**Protocol:** MQTT 3.1.1 (chosen for maximum client compatibility; MQTT 5.0 can be enabled later without changing payload contract)

**QoS:** 1 for all sensor and availability traffic

## Topic Hierarchy

```
coldchain/
├── events/
│   └── sensor                  # Canonical normalised envelopes (primary ingestion)
├── devices/
│   └── {device_id}/
│       ├── state               # Optional device-centric state
│       └── availability        # Retained "online" / "offline"
└── gateway/
    └── status                  # Gateway health / buffer depth
```

## Payload

Only `coldchain/events/sensor` carries the versioned `SensorReadingEnvelope` JSON.

Zigbee2MQTT-style topics (`zigbee2mqtt/{ieee}`) may be emitted by the adapter for demonstration; they are **not** consumed by the ingestion service. A future real Zigbee2MQTT integration replaces the adapter only.

## Last Will and Testament

Gateway and device clients should set LWT:

- Topic: `coldchain/devices/{id}/availability` or `coldchain/gateway/status`
- Payload: `offline`
- Retain: true
- QoS: 1

## Persistent Sessions

Ingestion service uses a stable client ID and clean_session=false (or MQTT 5 session expiry) so that QoS 1 messages are redelivered after restart. Application-level ACK occurs only after successful DB commit.