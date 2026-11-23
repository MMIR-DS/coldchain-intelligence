"""
Central configuration for ColdChain Intelligence.
All values overridable via environment variables.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List


def _env(key: str, default: str) -> str:
    return os.environ.get(key, default)


def _env_int(key: str, default: int) -> int:
    return int(os.environ.get(key, str(default)))


def _env_float(key: str, default: float) -> float:
    return float(os.environ.get(key, str(default)))


def _env_bool(key: str, default: bool) -> bool:
    val = os.environ.get(key, str(default)).lower()
    return val in ("1", "true", "yes", "on")


@dataclass
class ZoneConfig:
    zone_id: str
    name: str
    target_temp_c: float
    upper_limit_c: float
    lower_limit_c: float
    humidity_target: float = 50.0


@dataclass
class SensorConfig:
    device_id: str
    zone_id: str
    ieee_address: str
    endpoint: int = 1
    nominal_temp_offset: float = 0.0
    nominal_humidity_offset: float = 0.0


@dataclass
class AlarmThresholds:
    high_temp_c: float = -15.0
    low_temp_c: float = -25.0
    hysteresis_c: float = 0.5
    delay_on_seconds: int = 60
    # Degrees above high threshold for "critical" severity
    critical_offset_c: float = 3.0
    # Cap delay-on for invalid / offline conditions (seconds)
    invalid_delay_cap_s: int = 15
    offline_delay_cap_s: int = 30
    # Repeated identical valid temperatures indicate a stuck sensor
    stuck_repeat_threshold: int = 3
    stuck_delay_cap_s: int = 30
    # Quality rule band outside zone limits (ingestion)
    quality_band_c: float = 2.0
    stale_seconds: int = 300
    excursion_duration_seconds: int = 120


@dataclass
class AppConfig:
    # Paths
    project_root: Path = field(
        default_factory=lambda: Path(__file__).resolve().parent.parent
    )
    data_dir: Path = field(
        default_factory=lambda: Path(
            _env("COLDCHAIN_DATA", "/tmp/coldchain_data")
        )
    )
    retry_batch_size: int = field(
        default_factory=lambda: _env_int("RETRY_BATCH_SIZE", 50)
    )
    retry_loop_interval_s: float = field(
        default_factory=lambda: float(_env("RETRY_LOOP_INTERVAL_S", "5"))
    )
    spool_dir: str = field(

        default_factory=lambda: _env(
            "COLDCHAIN_SPOOL",
            str(Path(_env("COLDCHAIN_DATA", "/tmp/coldchain_data")) / "ingestion_spool"),
        )
    )
    base_currency: str = "USD"
    # Seed demo lots/products only when True (env DEMO_MODE=1)
    demo_mode: bool = True
    # Reject event timestamps more than this many seconds ahead of ingest clock
    event_ts_future_skew_s: float = 300.0
    # Reject event timestamps older than this relative to ingest (seconds)
    event_ts_past_skew_s: float = 86400.0 * 7  # 7 days
    sqlite_db_path: str = field(
        default_factory=lambda: _env(
            "COLDCHAIN_DB",
            str(Path(_env("COLDCHAIN_DATA", "/tmp/coldchain_data")) / "coldchain.db"),
        )
    )
    gateway_buffer_path: str = field(
        default_factory=lambda: _env(
            "GATEWAY_BUFFER",
            str(Path(_env("COLDCHAIN_DATA", "/tmp/coldchain_data")) / "gateway_buffer.db"),
        )
    )

    # Simulator
    random_seed: int = field(default_factory=lambda: _env_int("SIM_SEED", 42))
    sampling_interval_s: float = field(
        default_factory=lambda: _env_float("SAMPLING_INTERVAL", 5.0)
    )
    noise_std_temp: float = 0.15
    noise_std_humidity: float = 1.5
    drift_rate_temp_per_hour: float = 0.02

    # MQTT (real or simulated)
    mqtt_host: str = field(default_factory=lambda: _env("MQTT_HOST", "localhost"))
    mqtt_port: int = field(default_factory=lambda: _env_int("MQTT_PORT", 1883))
    mqtt_qos: int = 1
    mqtt_client_id_prefix: str = "coldchain"
    use_inprocess_bus: bool = field(
        default_factory=lambda: _env_bool("USE_INPROCESS_BUS", True)
    )

    # Topics
    topic_prefix: str = "coldchain"
    topic_state: str = "coldchain/devices/{device_id}/state"
    topic_availability: str = "coldchain/devices/{device_id}/availability"
    topic_events: str = "coldchain/events/sensor"
    topic_gateway: str = "coldchain/gateway/status"

    # Zones and sensors (default industrial layout)
    zones: List[ZoneConfig] = field(default_factory=list)
    sensors: List[SensorConfig] = field(default_factory=list)

    # Alarm defaults
    alarm: AlarmThresholds = field(default_factory=AlarmThresholds)

    # Ingestion
    max_ingestion_lag_s: float = 30.0
    quarantine_enabled: bool = True

    def __post_init__(self) -> None:
        if not self.zones:
            self.zones = [
                ZoneConfig("zone-1", "Freezer A", -20.0, -15.0, -25.0),
                ZoneConfig("zone-2", "Freezer B", -18.0, -14.0, -23.0),
                ZoneConfig("zone-3", "Chiller C", 2.0, 5.0, -1.0),
            ]
        if not self.sensors:
            self.sensors = [
                SensorConfig("zone1-sensor-a", "zone-1", "00:15:8d:00:01:a1:00:01"),
                SensorConfig("zone1-sensor-b", "zone-1", "00:15:8d:00:01:a1:00:02"),
                SensorConfig("zone2-sensor-a", "zone-2", "00:15:8d:00:02:b2:00:01"),
                SensorConfig("zone2-sensor-b", "zone-2", "00:15:8d:00:02:b2:00:02"),
                SensorConfig("zone3-sensor-a", "zone-3", "00:15:8d:00:03:c3:00:01"),
                SensorConfig("zone3-sensor-b", "zone-3", "00:15:8d:00:03:c3:00:02"),
            ]
        self.data_dir.mkdir(parents=True, exist_ok=True)
        import os
        demo = os.environ.get("DEMO_MODE", os.environ.get("COLDCHAIN_DEMO_MODE", "1"))
        self.demo_mode = str(demo).lower() in ("1", "true", "yes", "on")
        # Project policy: USD is the exclusive financial currency (not selectable).
        cur = os.environ.get("COLDCHAIN_BASE_CURRENCY", self.base_currency).upper()
        if cur != "USD":
            raise ValueError(
                f"ColdChain financial currency is fixed to USD; got {cur!r}. "
                "EUR and FX conversion are not supported."
            )
        self.base_currency = "USD"

    def topic_for_device_state(self, device_id: str) -> str:
        return self.topic_state.format(device_id=device_id)

    def topic_for_device_availability(self, device_id: str) -> str:
        return self.topic_availability.format(device_id=device_id)


def load_config() -> AppConfig:
    return AppConfig()


# Module-level convenience
CONFIG = load_config()