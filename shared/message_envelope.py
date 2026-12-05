"""
Normalized Message Envelope - Versioned JSON contract for ColdChain Intelligence.

Message identity: device_id + boot_epoch + sequence_number
All timestamps are UTC ISO-8601 with Z suffix or Unix epoch seconds (float).
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator, model_validator


SCHEMA_VERSION = "1.0.0"


class QualityStatus(str, Enum):
    OK = "OK"
    SUSPECT = "SUSPECT"
    INVALID = "INVALID"
    STALE = "STALE"
    MISSING = "MISSING"


class SourceType(str, Enum):
    SIMULATOR = "simulator"
    ZIGBEE_ADAPTER = "zigbee_adapter"
    REPLAY = "replay"
    MANUAL = "manual"


class SensorReadingEnvelope(BaseModel):
    """Canonical sensor event message."""

    schema_version: str = Field(default=SCHEMA_VERSION, description="Contract version")
    msg_id: str = Field(
        default_factory=lambda: str(uuid4()),
        description="Globally unique message ID generated at source",
    )
    device_id: str = Field(..., min_length=1, description="Stable device identifier")
    zone_id: str = Field(..., min_length=1, description="Cold-storage zone identifier")
    boot_epoch: int = Field(
        ..., ge=0, description="Unix epoch of last device boot (seconds)"
    )
    sequence_number: int = Field(
        ..., ge=0, description="Monotonic sequence since boot"
    )
    event_timestamp: datetime = Field(
        ..., description="Sensor measurement time (UTC)"
    )
    gateway_timestamp: Optional[datetime] = Field(
        default=None, description="Gateway receipt time (UTC)"
    )
    temperature: Optional[float] = Field(
        default=None, description="Temperature in Celsius"
    )
    humidity: Optional[float] = Field(
        default=None, description="Relative humidity in percent (0-100)"
    )
    battery_level: Optional[float] = Field(
        default=None, ge=0.0, le=100.0, description="Battery percent"
    )
    quality_status: QualityStatus = Field(
        default=QualityStatus.OK, description="Device-reported quality"
    )
    source_type: SourceType = Field(
        default=SourceType.SIMULATOR, description="Origin of the message"
    )
    lqi: Optional[int] = Field(
        default=None, ge=0, le=255, description="Simulated link quality indicator"
    )
    rssi: Optional[int] = Field(
        default=None, description="Simulated RSSI dBm"
    )
    extra: dict[str, Any] = Field(
        default_factory=dict, description="Extensible metadata"
    )

    @field_validator("event_timestamp", "gateway_timestamp", mode="before")
    @classmethod
    def ensure_utc(cls, v: Any) -> Any:
        if v is None:
            return v
        if isinstance(v, str):
            # Accept ISO strings
            if v.endswith("Z"):
                v = v[:-1] + "+00:00"
            dt = datetime.fromisoformat(v)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        if isinstance(v, (int, float)):
            return datetime.fromtimestamp(v, tz=timezone.utc)
        if isinstance(v, datetime):
            if v.tzinfo is None:
                return v.replace(tzinfo=timezone.utc)
            return v.astimezone(timezone.utc)
        return v

    @model_validator(mode="after")
    def set_gateway_if_missing(self) -> "SensorReadingEnvelope":
        if self.gateway_timestamp is None:
            object.__setattr__(
                self, "gateway_timestamp", datetime.now(timezone.utc)
            )
        return self

    @property
    def logical_identity(self) -> str:
        """Stable identity used for deduplication."""
        return f"{self.device_id}:{self.boot_epoch}:{self.sequence_number}"

    def to_dict(self) -> dict[str, Any]:
        data = self.model_dump(mode="json")
        # Ensure ISO format with Z (only replace timezone offset suffix)
        for key in ("event_timestamp", "gateway_timestamp"):
            ts = data.get(key)
            if isinstance(ts, str) and ts.endswith("+00:00"):
                data[key] = ts[:-6] + "Z"
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SensorReadingEnvelope":
        return cls.model_validate(data)


# JSON Schema (draft-07 compatible) for external validation
JSON_SCHEMA: dict[str, Any] = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "title": "ColdChain SensorReadingEnvelope",
    "type": "object",
    "required": [
        "schema_version",
        "msg_id",
        "device_id",
        "zone_id",
        "boot_epoch",
        "sequence_number",
        "event_timestamp",
        "source_type",
    ],
    "properties": {
        "schema_version": {"type": "string"},
        "msg_id": {"type": "string", "format": "uuid"},
        "device_id": {"type": "string", "minLength": 1},
        "zone_id": {"type": "string", "minLength": 1},
        "boot_epoch": {"type": "integer", "minimum": 0},
        "sequence_number": {"type": "integer", "minimum": 0},
        "event_timestamp": {"type": "string", "format": "date-time"},
        "gateway_timestamp": {"type": ["string", "null"], "format": "date-time"},
        "temperature": {"type": ["number", "null"]},
        "humidity": {"type": ["number", "null"], "minimum": 0, "maximum": 100},
        "battery_level": {"type": ["number", "null"], "minimum": 0, "maximum": 100},
        "quality_status": {
            "type": "string",
            "enum": ["OK", "SUSPECT", "INVALID", "STALE", "MISSING"],
        },
        "source_type": {
            "type": "string",
            "enum": ["simulator", "zigbee_adapter", "replay", "manual"],
        },
        "lqi": {"type": ["integer", "null"], "minimum": 0, "maximum": 255},
        "rssi": {"type": ["integer", "null"]},
        "extra": {"type": "object"},
    },
    "additionalProperties": False,
}


def make_identity(device_id: str, boot_epoch: int, sequence_number: int) -> str:
    return f"{device_id}:{boot_epoch}:{sequence_number}"


# Representative valid payload
EXAMPLE_VALID: dict[str, Any] = {
    "schema_version": "1.0.0",
    "msg_id": "550e8400-e29b-41d4-a716-446655440000",
    "device_id": "zone1-sensor-a",
    "zone_id": "zone-1",
    "boot_epoch": 1699000000,
    "sequence_number": 42,
    "event_timestamp": "2026-11-05T10:00:00Z",
    "gateway_timestamp": "2026-11-05T10:00:01Z",
    "temperature": -18.4,
    "humidity": 45.2,
    "battery_level": 87.5,
    "quality_status": "OK",
    "source_type": "simulator",
    "lqi": 210,
    "rssi": -62,
    "extra": {},
}

# Representative invalid payloads (for tests)
EXAMPLE_INVALID_MISSING_REQUIRED: dict[str, Any] = {
    "schema_version": "1.0.0",
    "msg_id": "550e8400-e29b-41d4-a716-446655440001",
    # missing device_id, zone_id, etc.
    "temperature": -18.0,
}

EXAMPLE_INVALID_RANGE: dict[str, Any] = {
    **EXAMPLE_VALID,
    "msg_id": "550e8400-e29b-41d4-a716-446655440002",
    "humidity": 150.0,  # out of range
    "battery_level": -5.0,
}

def identity_comparison_payload(envelope: SensorReadingEnvelope | dict[str, Any]) -> dict[str, Any]:
    """Canonical payload for distinguishing a replay from an identity collision.

    gateway_timestamp is excluded because validation may assign a fresh receipt
    timestamp when the original source omitted it. All other fields are compared.
    """
    data = envelope.to_dict() if isinstance(envelope, SensorReadingEnvelope) else dict(envelope)
    data.pop("gateway_timestamp", None)
    return data
