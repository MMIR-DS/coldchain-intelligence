"""
Cold-storage multi-zone sensor simulator.

Supports:
- Configurable zones & sensors
- Noise, drift, temperature excursions
- Faults: stuck value, invalid reading, disconnection, reboot
- Ground-truth recording of every injected fault
"""

from __future__ import annotations

import json
import random
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone, timedelta
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from shared.config import AppConfig, CONFIG, SensorConfig, ZoneConfig
from shared.logging_utils import setup_logger
from shared.virtual_clock import get_clock
from shared.message_envelope import (
    QualityStatus,
    SensorReadingEnvelope,
    SourceType,
)

logger = setup_logger("simulator")


class FaultType(str, Enum):
    NONE = "none"
    EXCURSION_HIGH = "excursion_high"
    EXCURSION_LOW = "excursion_low"
    STUCK_VALUE = "stuck_value"
    INVALID_READING = "invalid_reading"
    DISCONNECTION = "disconnection"
    REBOOT = "reboot"
    NOISE_BURST = "noise_burst"


@dataclass
class GroundTruthEvent:
    scenario_id: str
    device_id: str
    zone_id: str
    fault_type: str
    start_time: datetime
    end_time: Optional[datetime]
    expected_abnormal_interval_s: float
    expected_alarm_condition: str
    severity: str  # low / medium / high / critical
    notes: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d["start_time"] = self.start_time.isoformat().replace("+00:00", "Z")
        d["end_time"] = (
            self.end_time.isoformat().replace("+00:00", "Z") if self.end_time else None
        )
        return d


@dataclass
class SensorState:
    config: SensorConfig
    boot_epoch: int
    sequence: int = 0
    last_temp: float = -18.0
    last_humidity: float = 45.0
    battery: float = 100.0
    available: bool = True
    stuck_temp: Optional[float] = None
    stuck_until: Optional[datetime] = None
    disconnected_until: Optional[datetime] = None
    active_fault: FaultType = FaultType.NONE
    fault_end: Optional[datetime] = None
    fault_start: Optional[datetime] = None
    fault_base_temp: Optional[float] = None
    drift_offset: float = 0.0


class ColdChainSimulator:
    """Generates realistic multi-zone cold-chain sensor streams with fault injection."""

    def __init__(
        self,
        config: Optional[AppConfig] = None,
        on_message: Optional[Callable[[SensorReadingEnvelope], None]] = None,
        ground_truth_path: Optional[Path] = None,
    ) -> None:
        self.config = config or CONFIG
        self.on_message = on_message
        self.rng = random.Random(self.config.random_seed)
        self.sensors: Dict[str, SensorState] = {}
        self.ground_truth: List[GroundTruthEvent] = []
        self.scenario_id = f"sim-{int(time.time())}"
        self.running = False
        self._start_wall: Optional[float] = None
        self.ground_truth_path = ground_truth_path or (
            self.config.data_dir / "ground_truth.jsonl"
        )
        self._init_sensors()

    def _init_sensors(self) -> None:
        now_epoch = int(time.time())
        for sc in self.config.sensors:
            zone = next(z for z in self.config.zones if z.zone_id == sc.zone_id)
            self.sensors[sc.device_id] = SensorState(
                config=sc,
                boot_epoch=now_epoch,
                last_temp=zone.target_temp_c + sc.nominal_temp_offset,
                last_humidity=zone.humidity_target + sc.nominal_humidity_offset,
                battery=self.rng.uniform(70, 100),
            )

    def inject_fault(
        self,
        device_id: str,
        fault: FaultType,
        duration_s: float = 120.0,
        severity: str = "high",
        expected_alarm: str = "",
        notes: str = "",
    ) -> GroundTruthEvent:
        """Inject a fault and record ground truth."""
        state = self.sensors[device_id]
        now = get_clock().now()
        end = now + timedelta(seconds=duration_s)
        state.active_fault = fault
        state.fault_end = end
        state.fault_start = now
        state.fault_base_temp = state.last_temp

        if fault == FaultType.STUCK_VALUE:
            state.stuck_temp = state.last_temp
            state.stuck_until = end
        elif fault == FaultType.DISCONNECTION:
            state.available = False
            state.disconnected_until = end
        elif fault == FaultType.REBOOT:
            state.boot_epoch = int(now.timestamp())
            state.sequence = 0
            state.available = True

        if not expected_alarm:
            expected_alarm = {
                FaultType.EXCURSION_HIGH: "high_temperature",
                FaultType.EXCURSION_LOW: "low_temperature",
                FaultType.STUCK_VALUE: "stuck_sensor",
                FaultType.INVALID_READING: "invalid_measurement",
                FaultType.DISCONNECTION: "device_offline",
                FaultType.REBOOT: "sequence_reset",
            }.get(fault, "unknown")

        gt = GroundTruthEvent(
            scenario_id=self.scenario_id,
            device_id=device_id,
            zone_id=state.config.zone_id,
            fault_type=fault.value,
            start_time=now,
            end_time=end,
            expected_abnormal_interval_s=duration_s,
            expected_alarm_condition=expected_alarm,
            severity=severity,
            notes=notes,
        )
        self.ground_truth.append(gt)
        logger.info(
            "Injected fault %s on %s for %.0fs",
            fault.value,
            device_id,
            duration_s,
        )
        return gt

    def clear_fault(self, device_id: str) -> None:
        state = self.sensors[device_id]
        state.active_fault = FaultType.NONE
        state.fault_end = None
        state.fault_start = None
        state.fault_base_temp = None
        state.stuck_temp = None
        state.stuck_until = None
        state.available = True
        state.disconnected_until = None

    def _update_fault_timers(self, state: SensorState, now: datetime) -> None:
        if state.fault_end and now >= state.fault_end:
            self.clear_fault(state.config.device_id)
        if state.disconnected_until and now >= state.disconnected_until:
            state.available = True
            state.disconnected_until = None
        if state.stuck_until and now >= state.stuck_until:
            state.stuck_temp = None
            state.stuck_until = None

    def _compute_reading(
        self, state: SensorState, now: datetime
    ) -> Optional[SensorReadingEnvelope]:
        self._update_fault_timers(state, now)
        if not state.available:
            return None

        zone = next(z for z in self.config.zones if z.zone_id == state.config.zone_id)
        sc = state.config

        # Base temperature with slow drift
        hours = (now.timestamp() - state.boot_epoch) / 3600.0
        state.drift_offset += self.config.drift_rate_temp_per_hour * (
            self.config.sampling_interval_s / 3600.0
        ) * self.rng.choice([-1, 1]) * 0.1

        temp = (
            zone.target_temp_c
            + sc.nominal_temp_offset
            + state.drift_offset
            + self.rng.gauss(0, self.config.noise_std_temp)
        )
        humidity = (
            zone.humidity_target
            + sc.nominal_humidity_offset
            + self.rng.gauss(0, self.config.noise_std_humidity)
        )
        humidity = max(0.0, min(100.0, humidity))

        quality = QualityStatus.OK

        # Apply active faults
        # Door-open style: exponential approach toward ambient (not a step jump)
        if state.active_fault == FaultType.EXCURSION_HIGH:
            # Exponential approach toward ambient; base is FIXED at fault start
            # (not re-based on last_temp each tick, which would compound decay).
            ambient = zone.upper_limit_c + 12.0
            tau = 25.0
            t0 = state.fault_start or now
            elapsed = max(0.0, (now - t0).total_seconds())
            base = (
                state.fault_base_temp
                if state.fault_base_temp is not None
                else zone.target_temp_c
            )
            temp = ambient + (base - ambient) * (2.718281828 ** (-elapsed / tau))
            temp += self.rng.gauss(0, self.config.noise_std_temp)
            quality = QualityStatus.SUSPECT
        elif state.active_fault == FaultType.EXCURSION_LOW:
            ambient = zone.lower_limit_c - 8.0
            tau = 30.0
            t0 = state.fault_start or now
            elapsed = max(0.0, (now - t0).total_seconds())
            base = (
                state.fault_base_temp
                if state.fault_base_temp is not None
                else zone.target_temp_c
            )
            temp = ambient + (base - ambient) * (2.718281828 ** (-elapsed / tau))
            temp += self.rng.gauss(0, self.config.noise_std_temp)
            quality = QualityStatus.SUSPECT
        elif state.active_fault == FaultType.STUCK_VALUE and state.stuck_temp is not None:
            temp = state.stuck_temp
            quality = QualityStatus.SUSPECT
        elif state.active_fault == FaultType.INVALID_READING:
            temp = float("nan") if self.rng.random() < 0.5 else 999.0
            quality = QualityStatus.INVALID
        elif state.active_fault == FaultType.NOISE_BURST:
            temp += self.rng.gauss(0, 5.0)
            quality = QualityStatus.SUSPECT

        # Battery drain
        state.battery = max(0.0, state.battery - self.rng.uniform(0.001, 0.01))

        state.sequence += 1
        state.last_temp = temp if temp == temp else state.last_temp  # nan check
        state.last_humidity = humidity

        return SensorReadingEnvelope(
            device_id=sc.device_id,
            zone_id=sc.zone_id,
            boot_epoch=state.boot_epoch,
            sequence_number=state.sequence,
            event_timestamp=now,
            temperature=None if (temp != temp or abs(temp) > 200) else round(temp, 3),
            humidity=round(humidity, 2),
            battery_level=round(state.battery, 1),
            quality_status=quality,
            source_type=SourceType.SIMULATOR,
            lqi=self.rng.randint(180, 255) if state.available else 0,
            rssi=self.rng.randint(-80, -40),
        )

    def tick(self) -> List[SensorReadingEnvelope]:
        """Produce one sample from every available sensor."""
        now = get_clock().now()
        messages: List[SensorReadingEnvelope] = []
        for state in self.sensors.values():
            msg = self._compute_reading(state, now)
            if msg is not None:
                messages.append(msg)
                if self.on_message:
                    self.on_message(msg)
        return messages

    def run(
        self,
        duration_s: float = 60.0,
        interval_s: Optional[float] = None,
        scenario_script: Optional[List[Dict[str, Any]]] = None,
    ) -> List[SensorReadingEnvelope]:
        """
        Run the simulator for a fixed duration.
        scenario_script: list of {at_s, device_id, fault, duration_s, ...}
        """
        interval = interval_s or self.config.sampling_interval_s
        self.running = True
        self._start_wall = time.time()
        all_msgs: List[SensorReadingEnvelope] = []
        next_script_idx = 0
        script = scenario_script or []

        logger.info(
            "Simulator start scenario=%s duration=%.0fs interval=%.1fs sensors=%d",
            self.scenario_id,
            duration_s,
            interval,
            len(self.sensors),
        )

        while self.running and (time.time() - self._start_wall) < duration_s:
            elapsed = time.time() - self._start_wall

            # Apply scheduled faults
            while next_script_idx < len(script):
                step = script[next_script_idx]
                if elapsed >= step.get("at_s", 0):
                    self.inject_fault(
                        device_id=step["device_id"],
                        fault=FaultType(step["fault"]),
                        duration_s=step.get("duration_s", 60),
                        severity=step.get("severity", "high"),
                        expected_alarm=step.get("expected_alarm", ""),
                        notes=step.get("notes", ""),
                    )
                    next_script_idx += 1
                else:
                    break

            msgs = self.tick()
            all_msgs.extend(msgs)
            time.sleep(interval)

        self.running = False
        self._persist_ground_truth()
        logger.info(
            "Simulator finished. messages=%d ground_truth=%d",
            len(all_msgs),
            len(self.ground_truth),
        )
        return all_msgs

    def stop(self) -> None:
        self.running = False

    def _persist_ground_truth(self) -> None:
        self.ground_truth_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.ground_truth_path, "a", encoding="utf-8") as f:
            for gt in self.ground_truth:
                f.write(json.dumps(gt.to_dict()) + "\n")
        logger.info("Ground truth written to %s", self.ground_truth_path)

    def get_ground_truth(self) -> List[GroundTruthEvent]:
        return list(self.ground_truth)


# Predefined demo scenarios
DEMO_SCENARIO_EXCURSION: List[Dict[str, Any]] = [
    {
        "at_s": 15,
        "device_id": "zone1-sensor-a",
        "fault": "excursion_high",
        "duration_s": 90,
        "severity": "critical",
        "expected_alarm": "high_temperature",
        "notes": "Door left open simulation",
    },
    {
        "at_s": 40,
        "device_id": "zone2-sensor-b",
        "fault": "stuck_value",
        "duration_s": 60,
        "severity": "medium",
        "expected_alarm": "stuck_sensor",
    },
    {
        "at_s": 70,
        "device_id": "zone3-sensor-a",
        "fault": "disconnection",
        "duration_s": 45,
        "severity": "high",
        "expected_alarm": "device_offline",
    },
]