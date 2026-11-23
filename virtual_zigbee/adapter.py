"""
Virtual Zigbee Device Layer & Adapter.

This is a SOFTWARE SIMULATION only. It does not implement IEEE 802.15.4,
mesh routing, real RF behaviour, or a full Zigbee protocol stack.

Purpose:
- Provide synthetic device identities (IEEE-style addresses)
- Model join/leave, availability, LQI, battery
- Emit Zigbee2MQTT-style state topics for demonstration
- Keep the downstream ingestion contract independent of Zigbee specifics

A future real Zigbee2MQTT integration should only replace/extend this adapter.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from shared.config import AppConfig, CONFIG
from shared.logging_utils import setup_logger
from shared.message_envelope import SensorReadingEnvelope, SourceType

logger = setup_logger("virtual_zigbee")


@dataclass
class VirtualZigbeeDevice:
    device_id: str
    ieee_address: str
    zone_id: str
    endpoint: int = 1
    model: str = "CCI-TH-SENSOR-v1"
    manufacturer: str = "ColdChainSim"
    joined: bool = True
    available: bool = True
    lqi: int = 220
    battery: float = 100.0
    last_seen: Optional[datetime] = None
    join_time: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class VirtualZigbeeAdapter:
    """
    Translates simulator envelopes into device-layer events and optional
    Zigbee2MQTT-style topic payloads while preserving the canonical envelope.
    """

    def __init__(
        self,
        config: Optional[AppConfig] = None,
        publish_fn: Optional[Callable[[str, bytes, int, bool], None]] = None,
    ) -> None:
        self.config = config or CONFIG
        self.publish_fn = publish_fn
        self.devices: Dict[str, VirtualZigbeeDevice] = {}
        self._init_devices()

    def _init_devices(self) -> None:
        for sc in self.config.sensors:
            self.devices[sc.device_id] = VirtualZigbeeDevice(
                device_id=sc.device_id,
                ieee_address=sc.ieee_address,
                zone_id=sc.zone_id,
                endpoint=sc.endpoint,
            )
        logger.info("Virtual Zigbee adapter initialised with %d devices", len(self.devices))

    def handle_reading(self, envelope: SensorReadingEnvelope) -> SensorReadingEnvelope:
        """Update device metadata and optionally publish Z2M-style state."""
        dev = self.devices.get(envelope.device_id)
        if not dev:
            # Unknown device – still forward the envelope
            logger.warning("Unknown device_id in adapter: %s", envelope.device_id)
            return envelope

        now = datetime.now(timezone.utc)
        dev.last_seen = now
        if envelope.battery_level is not None:
            dev.battery = envelope.battery_level
        if envelope.lqi is not None:
            dev.lqi = envelope.lqi
        dev.available = envelope.quality_status.value not in ("MISSING",)

        # Enrich envelope
        envelope.source_type = SourceType.ZIGBEE_ADAPTER
        envelope.extra = {
            **envelope.extra,
            "ieee_address": dev.ieee_address,
            "endpoint": dev.endpoint,
            "model": dev.model,
            "manufacturer": dev.manufacturer,
        }

        if self.publish_fn:
            self._publish_z2m_style(dev, envelope)

        return envelope

    def _publish_z2m_style(
        self, dev: VirtualZigbeeDevice, env: SensorReadingEnvelope
    ) -> None:
        """Emit demonstration Zigbee2MQTT-like topics (not used by ingestion)."""
        state_topic = f"zigbee2mqtt/{dev.ieee_address}"
        avail_topic = f"zigbee2mqtt/{dev.ieee_address}/availability"

        state_payload = {
            "temperature": env.temperature,
            "humidity": env.humidity,
            "battery": env.battery_level,
            "linkquality": env.lqi,
            "last_seen": env.event_timestamp.isoformat().replace("+00:00", "Z"),
        }
        avail_payload = "online" if dev.available else "offline"

        try:
            self.publish_fn(state_topic, json.dumps(state_payload).encode(), 1, False)
            self.publish_fn(avail_topic, avail_payload.encode(), 1, True)
        except Exception as exc:
            logger.warning("Z2M-style publish failed: %s", exc)

    def simulate_join(self, device_id: str) -> None:
        dev = self.devices[device_id]
        dev.joined = True
        dev.available = True
        dev.join_time = datetime.now(timezone.utc)
        logger.info("Device %s joined (simulated)", device_id)

    def simulate_leave(self, device_id: str) -> None:
        dev = self.devices[device_id]
        dev.joined = False
        dev.available = False
        logger.info("Device %s left (simulated)", device_id)

    def get_device_registry(self) -> List[Dict[str, Any]]:
        return [
            {
                "device_id": d.device_id,
                "ieee_address": d.ieee_address,
                "zone_id": d.zone_id,
                "model": d.model,
                "available": d.available,
                "lqi": d.lqi,
                "battery": d.battery,
                "last_seen": d.last_seen.isoformat() if d.last_seen else None,
            }
            for d in self.devices.values()
        ]