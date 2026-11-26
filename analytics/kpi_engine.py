"""
Industrial KPI Engine.

Semantics (Cold Storage Supervisor persona):

1. data_completeness
   - Formula: observed_samples / expected_samples * 100
   - expected_samples = window_seconds / configured_sampling_interval_s
   - Measures whether the *ingestion pipeline* received the expected volume.
   - Does NOT measure physical device uptime.

2. device_availability (uptime)
   - Formula: time_spans where gaps between consecutive samples <= stale_threshold
     as a fraction of the observation window, * 100
   - A gap larger than stale_threshold_s counts as downtime.
   - Measures whether the *device was reporting* (network/device health).

3. Temperature excursion KPIs are computed per-device first, then aggregated
   to zone level so interleaved sensors cannot inflate counts.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from shared.config import AppConfig, CONFIG
from shared.logging_utils import setup_logger
from shared.virtual_clock import get_clock
from shared.time_utils import parse_ts
from database.db import Database

logger = setup_logger("analytics")


def _parse_ts(s) -> datetime:
    dt = parse_ts(s)
    if dt is None:
        raise ValueError(f"unparseable timestamp: {s!r}")
    return dt


class KPIEngine:
    def __init__(
        self,
        config: Optional[AppConfig] = None,
        db: Optional[Database] = None,
        sampling_interval_s: Optional[float] = None,
        stale_threshold_s: Optional[float] = None,
    ) -> None:
        self.config = config or CONFIG
        self.db = db or Database(self.config)
        # Active sampling interval from simulator/config (not a hard-coded 5 s)
        self.sampling_interval_s = (
            sampling_interval_s
            if sampling_interval_s is not None
            else float(self.config.sampling_interval_s)
        )
        # Gap larger than this is treated as device downtime
        self.stale_threshold_s = (
            stale_threshold_s
            if stale_threshold_s is not None
            else float(self.config.alarm.stale_seconds)
        )

    def _devices_in_zone(self, zone_id: str) -> List[str]:
        return [s.device_id for s in self.config.sensors if s.zone_id == zone_id]

    def _device_series(
        self, device_id: str, since: str
    ) -> List[Tuple[datetime, Optional[float], float, float]]:
        rows = self.db.query(
            """
            SELECT v.event_timestamp, v.temperature, z.upper_limit_c, z.lower_limit_c
            FROM sensor_readings_validated v
            JOIN zones z ON z.zone_id = v.zone_id
            WHERE v.device_id = ? AND v.event_timestamp >= ?
            ORDER BY v.event_timestamp
            """,
            (device_id, since),
        )
        return [
            (
                _parse_ts(r["event_timestamp"]),
                r["temperature"],
                r["upper_limit_c"],
                r["lower_limit_c"],
            )
            for r in rows
        ]

    def _device_timestamps(self, device_id: str, since: str) -> List[datetime]:
        """Use RAW timestamps so invalid readings still prove the device was online (P1-04)."""
        rows = self.db.query(
            """
            SELECT event_timestamp FROM sensor_readings_raw
            WHERE device_id = ? AND event_timestamp >= ?
            ORDER BY event_timestamp
            """,
            (device_id, since),
        )
        return [_parse_ts(r["event_timestamp"]) for r in rows]

    # ------------------------------------------------------------------
    # Data completeness vs device availability
    # ------------------------------------------------------------------

    def data_completeness_device(
        self,
        device_id: str,
        window_hours: float = 24.0,
        sampling_interval_s: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Data completeness (pipeline volume from RAW received samples).

        Formula:
            expected = window_seconds / sampling_interval_s
            completeness_pct = min(100, observed / expected * 100)

        Uses the configured (or overridden) sampling interval, never a hard-coded 5 s.
        """
        interval = sampling_interval_s if sampling_interval_s is not None else self.sampling_interval_s
        since = (
            get_clock().now() - timedelta(hours=window_hours)
        ).isoformat().replace("+00:00", "Z")
        rows = self.db.query(
            "SELECT COUNT(*) AS cnt FROM sensor_readings_raw "
            "WHERE device_id = ? AND event_timestamp >= ?",
            (device_id, since),
        )
        observed = int(rows[0]["cnt"] or 0)
        window_s = window_hours * 3600.0
        expected = window_s / interval if interval > 0 else 0.0
        pct = min(100.0, (observed / expected * 100.0) if expected else 0.0)
        return {
            "device_id": device_id,
            "completeness_pct": round(pct, 2),
            "observed": observed,
            "expected": round(expected, 2),
            "sampling_interval_s": interval,
            "window_hours": window_hours,
            "definition": "observed_samples / expected_samples based on configured interval",
        }

    def device_availability(
        self,
        device_id: str,
        window_hours: float = 24.0,
        stale_threshold_s: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Device availability / uptime (reporting health).

        Formula:
            Walk consecutive sample timestamps.
            A gap > stale_threshold_s is downtime.
            availability_pct = (window - downtime) / window * 100

        Also counts time from window_start to first sample and from last sample
        to window_end as potential downtime if those gaps exceed the threshold.
        """
        threshold = stale_threshold_s if stale_threshold_s is not None else self.stale_threshold_s
        now = get_clock().now()
        window_start = now - timedelta(hours=window_hours)
        since = window_start.isoformat().replace("+00:00", "Z")
        timestamps = self._device_timestamps(device_id, since)
        window_s = window_hours * 3600.0

        if not timestamps:
            return {
                "device_id": device_id,
                "availability_pct": 0.0,
                "uptime_s": 0.0,
                "downtime_s": window_s,
                "gap_count": 0,
                "stale_threshold_s": threshold,
                "window_hours": window_hours,
                "definition": "fraction of window where inter-sample gaps <= stale_threshold",
            }

        downtime = 0.0
        gap_count = 0

        # Bound observation to [first_sample - threshold, now] so pre-commission
        # silence is not counted as downtime (P1-3).
        first = timestamps[0]
        last = timestamps[-1]
        effective_start = max(window_start, first - timedelta(seconds=threshold))
        effective_end = now
        effective_window_s = max(0.0, (effective_end - effective_start).total_seconds())

        pre_gap = (first - effective_start).total_seconds()
        if pre_gap > threshold:
            downtime += pre_gap
            gap_count += 1

        for i in range(1, len(timestamps)):
            gap = (timestamps[i] - timestamps[i - 1]).total_seconds()
            if gap > threshold:
                downtime += gap
                gap_count += 1

        post_gap = (effective_end - last).total_seconds()
        if post_gap > threshold:
            downtime += post_gap
            gap_count += 1

        downtime = min(downtime, effective_window_s) if effective_window_s else 0.0
        uptime = max(0.0, effective_window_s - downtime)
        pct = (uptime / effective_window_s * 100.0) if effective_window_s else 0.0

        return {
            "device_id": device_id,
            "availability_pct": round(pct, 2),
            "uptime_s": round(uptime, 1),
            "downtime_s": round(downtime, 1),
            "gap_count": gap_count,
            "sample_count": len(timestamps),
            "stale_threshold_s": threshold,
            "window_hours": window_hours,
            "effective_window_s": round(effective_window_s, 1),
            "definition": "fraction of effective observation window where inter-sample gaps <= stale_threshold",
        }

    def data_completeness(
        self,
        window_hours: float = 24.0,
        sampling_interval_s: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Fleet-wide data completeness (average of per-device completeness)."""
        results = [
            self.data_completeness_device(s.device_id, window_hours, sampling_interval_s)
            for s in self.config.sensors
        ]
        avg = (
            sum(r["completeness_pct"] for r in results) / len(results) if results else 0.0
        )
        return {
            "overall_completeness_pct": round(avg, 2),
            "per_device": results,
            "sampling_interval_s": sampling_interval_s
            if sampling_interval_s is not None
            else self.sampling_interval_s,
        }

    def fleet_availability(
        self,
        window_hours: float = 24.0,
        stale_threshold_s: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Fleet-wide device availability (average of per-device uptime)."""
        results = [
            self.device_availability(s.device_id, window_hours, stale_threshold_s)
            for s in self.config.sensors
        ]
        avg = (
            sum(r["availability_pct"] for r in results) / len(results) if results else 0.0
        )
        return {
            "overall_availability_pct": round(avg, 2),
            "per_device": results,
        }

    # ------------------------------------------------------------------
    # Temperature excursion KPIs (per-device then zone)
    # ------------------------------------------------------------------

    def _excursion_duration_device(
        self, series: List[Tuple[datetime, Optional[float], float, float]]
    ) -> float:
        if len(series) < 2:
            return 0.0
        total = 0.0
        for i in range(1, len(series)):
            t0, _, _, _ = series[i - 1]
            t1, temp, upper, lower = series[i]
            dt = (t1 - t0).total_seconds()
            if temp is not None and (temp > upper or temp < lower):
                total += dt
        return total

    def _excursion_count_device(
        self, series: List[Tuple[datetime, Optional[float], float, float]]
    ) -> int:
        count = 0
        in_exc = False
        for _, temp, upper, lower in series:
            outside = temp is not None and (temp > upper or temp < lower)
            if outside and not in_exc:
                count += 1
                in_exc = True
            elif not outside:
                in_exc = False
        return count

    def _peak_dev_device(
        self, series: List[Tuple[datetime, Optional[float], float, float]]
    ) -> float:
        peak = 0.0
        for _, temp, upper, lower in series:
            if temp is None:
                continue
            if temp > upper:
                peak = max(peak, temp - upper)
            elif temp < lower:
                peak = max(peak, lower - temp)
        return peak

    def _degree_minutes_device(
        self, series: List[Tuple[datetime, Optional[float], float, float]]
    ) -> float:
        total = 0.0
        for i in range(1, len(series)):
            t0, _, _, _ = series[i - 1]
            t1, temp, upper, _ = series[i]
            dt_min = (t1 - t0).total_seconds() / 60.0
            if temp is not None and temp > upper:
                total += (temp - upper) * dt_min
        return total

    def _within_pct_device(
        self, series: List[Tuple[datetime, Optional[float], float, float]]
    ) -> Tuple[float, int]:
        if not series:
            return 0.0, 0
        within = sum(
            1
            for _, temp, upper, lower in series
            if temp is not None and lower <= temp <= upper
        )
        return within / len(series) * 100.0, len(series)

    def temperature_excursion_duration(
        self, zone_id: str, window_hours: float = 24.0
    ) -> Dict[str, Any]:
        since = (
            get_clock().now() - timedelta(hours=window_hours)
        ).isoformat().replace("+00:00", "Z")
        per_device = {}
        worst = 0.0
        total_samples = 0
        for did in self._devices_in_zone(zone_id):
            series = self._device_series(did, since)
            secs = self._excursion_duration_device(series)
            per_device[did] = round(secs / 60.0, 2)
            worst = max(worst, secs)
            total_samples += len(series)
        return {
            "zone_id": zone_id,
            "excursion_minutes": round(worst / 60.0, 2),
            "per_device_minutes": per_device,
            "samples": total_samples,
            "window_hours": window_hours,
        }

    def excursion_count(self, zone_id: str, window_hours: float = 24.0) -> Dict[str, Any]:
        since = (
            get_clock().now() - timedelta(hours=window_hours)
        ).isoformat().replace("+00:00", "Z")
        per_device = {}
        total = 0
        for did in self._devices_in_zone(zone_id):
            series = self._device_series(did, since)
            c = self._excursion_count_device(series)
            per_device[did] = c
            total += c
        return {
            "zone_id": zone_id,
            "excursion_count": total,
            "per_device": per_device,
            "window_hours": window_hours,
        }

    def peak_temperature_deviation(
        self, zone_id: str, window_hours: float = 24.0
    ) -> Dict[str, Any]:
        since = (
            get_clock().now() - timedelta(hours=window_hours)
        ).isoformat().replace("+00:00", "Z")
        peak = 0.0
        for did in self._devices_in_zone(zone_id):
            series = self._device_series(did, since)
            peak = max(peak, self._peak_dev_device(series))
        return {"zone_id": zone_id, "peak_deviation_c": round(peak, 3)}

    def degree_minutes_above_limit(
        self, zone_id: str, window_hours: float = 24.0
    ) -> Dict[str, Any]:
        since = (
            get_clock().now() - timedelta(hours=window_hours)
        ).isoformat().replace("+00:00", "Z")
        total = 0.0
        per_device = {}
        for did in self._devices_in_zone(zone_id):
            series = self._device_series(did, since)
            dm = self._degree_minutes_device(series)
            per_device[did] = round(dm, 2)
            total += dm
        return {
            "zone_id": zone_id,
            "degree_minutes": round(total, 2),
            "per_device": per_device,
            "window_hours": window_hours,
        }

    def time_within_limits(
        self, zone_id: str, window_hours: float = 24.0
    ) -> Dict[str, Any]:
        since = (
            get_clock().now() - timedelta(hours=window_hours)
        ).isoformat().replace("+00:00", "Z")
        weighted = 0.0
        total_n = 0
        for did in self._devices_in_zone(zone_id):
            series = self._device_series(did, since)
            pct, n = self._within_pct_device(series)
            weighted += pct * n
            total_n += n
        overall = weighted / total_n if total_n else 0.0
        return {
            "zone_id": zone_id,
            "time_within_limits_pct": round(overall, 2),
            "samples": total_n,
        }

    # ------------------------------------------------------------------
    # Alarm performance
    # ------------------------------------------------------------------

    def alarm_detection_metrics(self) -> Dict[str, Any]:
        latest_scenario = self.db.query(
            """
            SELECT scenario_id
            FROM ground_truth_events
            WHERE expected_alarm_condition IS NOT NULL
            GROUP BY scenario_id
            ORDER BY MAX(start_time) DESC, MAX(id) DESC
            LIMIT 1
            """
        )
        if not latest_scenario:
            return {
                "precision": None,
                "recall": None,
                "false_discovery_rate": None,
                "mean_detection_latency_s": None,
                "ground_truth_count": 0,
                "alarm_activation_count": 0,
                "scenario_id": None,
                "note": "No ground-truth events available",
            }

        scenario_id = latest_scenario[0]["scenario_id"]
        gt = self.db.query(
            """
            SELECT * FROM ground_truth_events
            WHERE scenario_id = ? AND expected_alarm_condition IS NOT NULL
            ORDER BY start_time, id
            """,
            (scenario_id,),
        )
        gt_windows = []
        for event in gt:
            start = _parse_ts(event["start_time"])
            end = (
                _parse_ts(event["end_time"])
                if event["end_time"]
                else start
                + timedelta(
                    seconds=(
                        event["expected_abnormal_interval_s"]
                        if event["expected_abnormal_interval_s"] is not None
                        else 60
                    )
                )
            )
            gt_windows.append((start, end))

        window_start = min(start for start, _ in gt_windows)
        window_end = max(end for _, end in gt_windows) + timedelta(seconds=120)
        alarms = [
            alarm
            for alarm in self.db.query(
                """
                SELECT * FROM alarm_events
                WHERE event_type = 'activated'
                ORDER BY event_timestamp, id
                """
            )
            if window_start <= _parse_ts(alarm["event_timestamp"]) <= window_end
        ]

        true_positives = 0
        latencies: List[float] = []
        matched_alarm_ids = set()
        matched_ground_truth_ids = set()

        for g in gt:
            g_id = g["id"]
            g_start = _parse_ts(g["start_time"])
            g_end = (
                _parse_ts(g["end_time"])
                if g["end_time"]
                else g_start
                + timedelta(
                    seconds=(
                        g["expected_abnormal_interval_s"]
                        if g["expected_abnormal_interval_s"] is not None
                        else 60
                    )
                )
            )
            cond = g["expected_alarm_condition"]
            for a in alarms:
                a_id = a["id"]
                if a_id in matched_alarm_ids:
                    continue
                if a["device_id"] != g["device_id"]:
                    continue
                if a["condition"] != cond:
                    continue
                a_ts = _parse_ts(a["event_timestamp"])
                if g_start <= a_ts <= g_end + timedelta(seconds=120):
                    true_positives += 1
                    latencies.append((a_ts - g_start).total_seconds())
                    matched_alarm_ids.add(a_id)
                    matched_ground_truth_ids.add(g_id)
                    break

        false_positives = len(alarms) - len(matched_alarm_ids)
        false_negatives = len(gt) - len(matched_ground_truth_ids)
        precision = (
            true_positives / (true_positives + false_positives)
            if (true_positives + false_positives)
            else None
        )
        recall = (
            true_positives / (true_positives + false_negatives)
            if (true_positives + false_negatives)
            else None
        )
        fdr = false_positives / (true_positives + false_positives) if (true_positives + false_positives) else None
        mean_latency = sum(latencies) / len(latencies) if latencies else None

        return {
            "true_positives": true_positives,
            "false_positives": false_positives,
            "false_negatives": false_negatives,
            "precision": round(precision, 3) if precision is not None else None,
            "recall": round(recall, 3) if recall is not None else None,
            "false_discovery_rate": round(fdr, 3) if fdr is not None else None,
            "mean_detection_latency_s": round(mean_latency, 1) if mean_latency is not None else None,
            "ground_truth_count": len(gt),
            "alarm_activation_count": len(alarms),
            "scenario_id": scenario_id,
        }

    def compute_all(self, window_hours: float = 24.0) -> Dict[str, Any]:
        zones = [z.zone_id for z in self.config.zones]
        return {
            "generated_at": get_clock().now().isoformat().replace("+00:00", "Z"),
            "window_hours": window_hours,
            "sampling_interval_s": self.sampling_interval_s,
            "stale_threshold_s": self.stale_threshold_s,
            "excursion_duration": {
                z: self.temperature_excursion_duration(z, window_hours) for z in zones
            },
            "excursion_count": {z: self.excursion_count(z, window_hours) for z in zones},
            "peak_deviation": {
                z: self.peak_temperature_deviation(z, window_hours) for z in zones
            },
            "degree_minutes": {
                z: self.degree_minutes_above_limit(z, window_hours) for z in zones
            },
            "time_within_limits": {
                z: self.time_within_limits(z, window_hours) for z in zones
            },
            "data_completeness": self.data_completeness(window_hours),
            "device_availability": self.fleet_availability(window_hours),
            "alarm_performance": self.alarm_detection_metrics(),
        }