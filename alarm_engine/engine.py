"""
Industrial Alarm Engine – persistent state machine (event-time aware).

States: inactive → pending (delay-on) → active → acknowledged → cleared → inactive

Supports:
- High / low temperature (with hysteresis and delay-on using *event time*)
- Stale sensor / device offline (via periodic scan of last_seen)
- Threshold versioning
- Notification outbox entries

Key design rules:
- Delay-on timers and activation timestamps use the reading's event_timestamp,
  never wall-clock. This makes replay and late data correct.
- Pending is cancelled when the value returns inside the deadband before delay expires.
- recover_state restores pending timers from DB so restarts do not lose or
  incorrectly accelerate activations.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional

from shared.config import AppConfig, CONFIG
from shared.logging_utils import setup_logger
from shared.virtual_clock import get_clock
from shared.time_utils import parse_ts
from database.db import Database

logger = setup_logger("alarm_engine")


def _parse_ts(value) -> Optional[datetime]:
    return parse_ts(value)


class AlarmEngine:
    def __init__(
        self,
        config: Optional[AppConfig] = None,
        db: Optional[Database] = None,
    ) -> None:
        self.config = config or CONFIG
        self.db = db or Database(self.config)
        # alarm_key → event-time when pending started
        self._pending_since: Dict[str, datetime] = {}
        # alarm_key → event-time of last evaluation (for stale logic)
        self._last_eval_ts: Dict[str, datetime] = {}
        # device_id → (last temperature, repeated-sample count)
        self._stuck_temperature: Dict[str, tuple[Optional[float], int]] = {}
        # device_id → most recently observed boot_epoch
        self._boot_epoch: Dict[str, int] = {}
        self.excursion_bridge = None
        if getattr(self.config, "enable_alarm_excursion_bridge", True):
            from business.alarm_excursion_bridge import AlarmExcursionBridge
            try:
                self.excursion_bridge = AlarmExcursionBridge(self.db)
            except RuntimeError as exc:
                # Backend incompatible (e.g. Postgres without execute) — fail closed on bridge
                logger.error("AlarmExcursionBridge unavailable: %s", exc)
                if getattr(self.config, "require_excursion_bridge", False):
                    raise
                self.excursion_bridge = None
            except Exception as exc:
                logger.error("AlarmExcursionBridge init failed: %s", exc)
                if getattr(self.config, "require_excursion_bridge", False):
                    raise
                self.excursion_bridge = None

    # ------------------------------------------------------------------
    # Reading evaluation (event-time driven)
    # ------------------------------------------------------------------

    def evaluate_reading(
        self,
        device_id: str,
        zone_id: str,
        temperature: Optional[float],
        event_ts: datetime,
        available: bool = True,
        quality_status: Optional[str] = None,
        boot_epoch: Optional[int] = None,
    ) -> List[str]:
        """
        Evaluate a single reading against thresholds.
        All timers use event_ts, not wall clock.
        """
        if event_ts.tzinfo is None:
            event_ts = event_ts.replace(tzinfo=timezone.utc)

        changes: List[str] = []
        thr = self.db.get_active_threshold(zone_id)
        if not thr:
            return changes

        high = thr["high_temp_c"]
        low = thr["low_temp_c"]
        hyst = thr["hysteresis_c"]
        delay_on = int(thr["delay_on_s"])
        version = thr["version_id"]

        qs = (quality_status or "OK").upper()
        invalid_quality = qs in ("INVALID", "STALE", "MISSING") or (
            temperature is not None
            and (temperature != temperature or abs(temperature) > 200)
        )

        if temperature is not None and not invalid_quality:
            previous, repeats = self._stuck_temperature.get(device_id, (None, 0))
            if previous is not None and abs(temperature - previous) <= 1e-9:
                repeats += 1
            else:
                repeats = 1
            self._stuck_temperature[device_id] = (temperature, repeats)
        else:
            self._stuck_temperature.pop(device_id, None)

        stuck_repeats = self._stuck_temperature.get(device_id, (None, 0))[1]
        stuck_threshold = int(getattr(self.config.alarm, "stuck_repeat_threshold", 3))
        stuck_condition = stuck_repeats >= stuck_threshold
        stuck_clearing = invalid_quality or stuck_repeats < stuck_threshold

        reboot_detected = False
        if boot_epoch is not None:
            previous_boot = self._boot_epoch.get(device_id)
            reboot_detected = previous_boot is not None and boot_epoch != previous_boot
            self._boot_epoch[device_id] = boot_epoch

        # Temperature conditions only from OK/SUSPECT data (never from INVALID)
        if not invalid_quality:
            changes.extend(
                self._eval_condition(
                    device_id=device_id,
                    zone_id=zone_id,
                    condition="high_temperature",
                    is_violating=temperature is not None and temperature > high,
                    is_clearing=temperature is not None and temperature < (high - hyst),
                    value=temperature,
                    version=version,
                    delay_on_s=delay_on,
                    event_ts=event_ts,
                    severity=(
                        "critical"
                        if temperature is not None
                        and temperature
                        > high + float(getattr(self.config.alarm, "critical_offset_c", 3.0))
                        else "high"
                    ),
                )
            )
            changes.extend(
                self._eval_condition(
                    device_id=device_id,
                    zone_id=zone_id,
                    condition="low_temperature",
                    is_violating=temperature is not None and temperature < low,
                    is_clearing=temperature is not None and temperature > (low + hyst),
                    value=temperature,
                    version=version,
                    delay_on_s=delay_on,
                    event_ts=event_ts,
                    severity="high",
                )
            )

        # Repeated unchanged measurements indicate a stuck sensor rather than
        # a continuously stable temperature.
        changes.extend(
            self._eval_condition(
                device_id=device_id,
                zone_id=zone_id,
                condition="stuck_sensor",
                is_violating=stuck_condition,
                is_clearing=stuck_clearing,
                value=temperature,
                version=version,
                delay_on_s=min(
                    delay_on,
                    int(getattr(self.config.alarm, "stuck_delay_cap_s", 30)),
                ),
                event_ts=event_ts,
                severity="medium",
            )
        )

        changes.extend(
            self._eval_condition(
                device_id=device_id,
                zone_id=zone_id,
                condition="sequence_reset",
                is_violating=reboot_detected,
                is_clearing=False,
                value=float(boot_epoch) if boot_epoch is not None else None,
                version=version,
                delay_on_s=0,
                event_ts=event_ts,
                severity="medium",
            )
        )

        # Invalid measurement (quality_status or NaN-like)
        if invalid_quality:
            changes.extend(
                self._eval_condition(
                    device_id=device_id,
                    zone_id=zone_id,
                    condition="invalid_measurement",
                    is_violating=True,
                    is_clearing=False,
                    value=temperature,
                    version=version,
                    delay_on_s=min(delay_on, int(getattr(self.config.alarm, "invalid_delay_cap_s", 15))),
                    event_ts=event_ts,
                    severity="medium",
                )
            )
        else:
            changes.extend(
                self._eval_condition(
                    device_id=device_id,
                    zone_id=zone_id,
                    condition="invalid_measurement",
                    is_violating=False,
                    is_clearing=True,
                    value=temperature,
                    version=version,
                    delay_on_s=0,
                    event_ts=event_ts,
                    severity="medium",
                )
            )

        # Device offline flag from the reading itself
        if not available:
            changes.extend(
                self._eval_condition(
                    device_id=device_id,
                    zone_id=zone_id,
                    condition="device_offline",
                    is_violating=True,
                    is_clearing=False,
                    value=None,
                    version=version,
                    delay_on_s=min(delay_on, int(getattr(self.config.alarm, "offline_delay_cap_s", 30))),
                    event_ts=event_ts,
                    severity="high",
                )
            )
        else:
            changes.extend(
                self._eval_condition(
                    device_id=device_id,
                    zone_id=zone_id,
                    condition="device_offline",
                    is_violating=False,
                    is_clearing=True,
                    value=None,
                    version=version,
                    delay_on_s=0,
                    event_ts=event_ts,
                    severity="high",
                )
            )

        return changes

    def _eval_condition(
        self,
        device_id: str,
        zone_id: str,
        condition: str,
        is_violating: bool,
        is_clearing: bool,
        value: Optional[float],
        version: int,
        delay_on_s: int,
        event_ts: datetime,
        severity: str,
    ) -> List[str]:
        changes: List[str] = []
        alarm_key = f"{device_id}:{condition}"
        row = self.db.get_alarm_state(alarm_key)
        current = row["state"] if row else "inactive"

        # Ignore out-of-order event times (arrival order must not clear newer state)
        last_evt = self._last_eval_ts.get(alarm_key)
        if last_evt is None and row is not None:
            last_evt = _parse_ts(row["last_event_ts"]) if "last_event_ts" in row.keys() else None
            if last_evt:
                self._last_eval_ts[alarm_key] = last_evt
        if last_evt is not None and event_ts < last_evt:
            logger.info(
                "Ignoring out-of-order reading for %s event_ts=%s last=%s",
                alarm_key,
                event_ts,
                last_evt,
            )
            try:
                self.db.record_quality_event(
                    device_id=device_id,
                    zone_id=zone_id,
                    event_timestamp=event_ts.isoformat().replace("+00:00", "Z"),
                    rule_id="late_reading_ignored",
                    severity="medium",
                    reason_code="event_time_before_alarm_watermark",
                    observed_value=value,
                    expected_condition=condition,
                    logical_identity=None,
                )
            except Exception:
                logger.exception("Could not persist late-reading quality event")
            return changes

        # F-001: never advance watermark from implausible future timestamps
        clock_now = get_clock().now()
        if clock_now.tzinfo is None:
            clock_now = clock_now.replace(tzinfo=timezone.utc)
        future_skew = float(getattr(self.config, "event_ts_future_skew_s", 300.0))
        skew_ahead = (event_ts - clock_now).total_seconds()
        if skew_ahead > future_skew:
            logger.warning(
                "Ignoring implausible future event_ts for %s (%.0fs ahead of clock)",
                alarm_key,
                skew_ahead,
            )
            # Record device_clock_fault as a separate condition path via pending metric only
            try:
                self.db.record_quality_event(
                    device_id=device_id,
                    zone_id=zone_id,
                    event_timestamp=event_ts.isoformat().replace("+00:00", "Z"),
                    rule_id="device_clock_fault",
                    severity="high",
                    reason_code="event_ts_implausible_future",
                    observed_value=skew_ahead,
                    expected_condition=f"skew_ahead <= {future_skew}s",
                    logical_identity=None,
                )
            except Exception:
                logger.exception("device_clock_fault quality event failed")
            return changes

        self._last_eval_ts[alarm_key] = event_ts
        _evt_iso = event_ts.isoformat().replace('+00:00', 'Z')

        if is_violating:
            if current in ("inactive", "cleared"):
                self._pending_since[alarm_key] = event_ts
                self.db.upsert_alarm_state(
                    alarm_key=alarm_key,
                    device_id=device_id,
                    zone_id=zone_id,
                    condition=condition,
                    state="pending",
                    threshold_version=version,
                    last_value=value,
                    severity=severity,
                    pending_since=event_ts.isoformat().replace("+00:00", "Z"),
                    last_event_ts=_evt_iso,
                )
                changes.append(f"{alarm_key}:pending")
            elif current == "pending":
                started = self._pending_since.get(alarm_key)
                if started is None and row is not None:
                    started = _parse_ts(
                        row["pending_since"] if "pending_since" in row.keys() else None
                    )
                    if started:
                        self._pending_since[alarm_key] = started
                if started is None:
                    started = event_ts
                    self._pending_since[alarm_key] = started
                    # persist timer start if DB lost it
                    self.db.upsert_alarm_state(
                        alarm_key=alarm_key,
                        device_id=device_id,
                        zone_id=zone_id,
                        condition=condition,
                        state="pending",
                        threshold_version=version,
                        last_value=value,
                        severity=severity,
                        pending_since=started.isoformat().replace("+00:00", "Z"),
                    last_event_ts=_evt_iso,
                )

                elapsed = (event_ts - started).total_seconds()
                if elapsed >= delay_on_s:
                    act_ts = event_ts.isoformat().replace("+00:00", "Z")
                    nid = self._notification_id(alarm_key, "activated", act_ts)
                    payload = {
                        "alarm_key": alarm_key,
                        "device_id": device_id,
                        "zone_id": zone_id,
                        "condition": condition,
                        "value": value,
                        "severity": severity,
                        "event_type": "activated",
                        "event_timestamp": act_ts,
                    }
                    self.db.commit_alarm_transition(
                        alarm_key=alarm_key,
                        device_id=device_id,
                        zone_id=zone_id,
                        condition=condition,
                        state="active",
                        event_type="activated",
                        value=value,
                        threshold_version=version,
                        severity=severity,
                        event_timestamp=act_ts,
                        activated_at=act_ts,
                        pending_since=started.isoformat().replace("+00:00", "Z"),
                        last_event_ts=act_ts,
                        notification_id=nid,
                        notification_payload=payload,
                    )
                    # Lifecycle outbox committed with alarm; process asynchronously to bridge
                    self._drain_lifecycle_outbox()
                    changes.append(f"{alarm_key}:active")
                    self._pending_since.pop(alarm_key, None)
                else:
                    # Refresh last_value only; preserve pending_since via SQL COALESCE
                    self.db.upsert_alarm_state(
                        alarm_key=alarm_key,
                        device_id=device_id,
                        zone_id=zone_id,
                        condition=condition,
                        state="pending",
                        threshold_version=version,
                        last_value=value,
                        severity=severity,
                        pending_since=started.isoformat().replace("+00:00", "Z"),
                    last_event_ts=_evt_iso,
                )
            elif current in ("active", "acknowledged"):
                self.db.upsert_alarm_state(
                    alarm_key=alarm_key,
                    device_id=device_id,
                    zone_id=zone_id,
                    condition=condition,
                    state=current,
                    threshold_version=version,
                    last_value=value,
                    severity=severity,
                    last_event_ts=_evt_iso,
                )

        elif not is_violating:
            # Pending cancels as soon as violation ends (true continuous delay-on).
            # Hysteresis (is_clearing) only gates active → cleared.
            if current == "pending":
                self.db.upsert_alarm_state(
                    alarm_key=alarm_key,
                    device_id=device_id,
                    zone_id=zone_id,
                    condition=condition,
                    state="inactive",
                    threshold_version=version,
                    last_value=value,
                    severity=severity,
                    pending_since=None,
                    last_event_ts=_evt_iso,
                )
                self._pending_since.pop(alarm_key, None)
                changes.append(f"{alarm_key}:pending_cancelled")
            elif is_clearing and current in ("active", "acknowledged"):
                clr_ts = event_ts.isoformat().replace("+00:00", "Z")
                nid = self._notification_id(alarm_key, "cleared", clr_ts)
                payload = {
                    "alarm_key": alarm_key,
                    "device_id": device_id,
                    "zone_id": zone_id,
                    "condition": condition,
                    "value": value,
                    "severity": severity,
                    "event_type": "cleared",
                    "event_timestamp": clr_ts,
                }
                self.db.commit_alarm_transition(
                    alarm_key=alarm_key,
                    device_id=device_id,
                    zone_id=zone_id,
                    condition=condition,
                    state="cleared",
                    event_type="cleared",
                    value=value,
                    threshold_version=version,
                    severity=severity,
                    event_timestamp=clr_ts,
                    cleared_at=clr_ts,
                    pending_since=None,
                    last_event_ts=clr_ts,
                    notification_id=nid,
                    notification_payload=payload,
                )
                self._drain_lifecycle_outbox()
                changes.append(f"{alarm_key}:cleared")
                self._pending_since.pop(alarm_key, None)

        return changes

    def _notification_id(self, alarm_key: str, event_type: str, event_ts: str) -> str:
        raw = f"{alarm_key}|{event_type}|{event_ts}"
        return hashlib.sha256(raw.encode()).hexdigest()[:32]


    def scan_stale_devices(self, as_of: Optional[datetime] = None) -> List[str]:
        """
        Raise device_offline / stale_sensor for devices whose last_seen
        is older than the configured stale threshold.
        Call periodically from the demo / analytics loop.
        """
        as_of = as_of or get_clock().now()
        if as_of.tzinfo is None:
            as_of = as_of.replace(tzinfo=timezone.utc)

        changes: List[str] = []
        rows = self.db.query(
            "SELECT ds.device_id, d.zone_id, ds.last_seen, t.stale_s, t.version_id, t.delay_on_s "
            "FROM device_status ds "
            "JOIN devices d ON d.device_id = ds.device_id "
            "JOIN alarm_threshold_versions t ON t.zone_id = d.zone_id AND t.active_to IS NULL"
        )
        for r in rows:
            last_seen = _parse_ts(r["last_seen"])
            stale_s = int(r["stale_s"] or 120)
            if last_seen is None:
                continue
            age = (as_of - last_seen).total_seconds()
            is_stale = age > stale_s
            ch = self._eval_condition(
                device_id=r["device_id"],
                zone_id=r["zone_id"],
                condition="stale_sensor",
                is_violating=is_stale,
                is_clearing=not is_stale,
                value=age,
                version=r["version_id"],
                delay_on_s=min(int(r["delay_on_s"] or 30), 30),
                event_ts=as_of,
                severity="high",
            )
            changes.extend(ch)
        return changes

    # ------------------------------------------------------------------
    # Acknowledge / recover
    # ------------------------------------------------------------------

    def acknowledge(self, alarm_key: str, event_ts: Optional[datetime] = None) -> bool:
        row = self.db.get_alarm_state(alarm_key)
        if not row or row["state"] != "active":
            return False
        ts = (event_ts or get_clock().now()).isoformat().replace("+00:00", "Z")
        self.db.upsert_alarm_state(
            alarm_key=alarm_key,
            device_id=row["device_id"],
            zone_id=row["zone_id"],
            condition=row["condition"],
            state="acknowledged",
            threshold_version=row["threshold_version"],
            last_value=row["last_value"],
            severity=row["severity"],
            acknowledged_at=ts,
            last_event_ts=ts,
        )
        self.db.insert_alarm_event(
            alarm_key,
            row["device_id"],
            row["zone_id"],
            row["condition"],
            "acknowledged",
            row["last_value"],
            row["threshold_version"],
            row["severity"],
            event_timestamp=ts,
        )
        return True

    def _lifecycle_processor(self):
        from alarm_engine.lifecycle_outbox import LifecycleOutboxProcessor
        return LifecycleOutboxProcessor(self.db, getattr(self, "excursion_bridge", None))

    def _drain_lifecycle_outbox(self) -> int:
        try:
            return self._lifecycle_processor().process_pending()
        except Exception as exc:
            logger.error("lifecycle outbox drain failed: %s", exc)
            return 0

    def recover_state(self) -> int:

        """
        Reload pending timers from DB after restart.
        Uses pending_since column so delay-on continues correctly.
        """
        rows = self.db.query(
            "SELECT * FROM alarm_state WHERE state IN ('pending', 'active', 'acknowledged')"
        )
        count = 0
        for r in rows:
            last_e = _parse_ts(r["last_event_ts"]) if "last_event_ts" in r.keys() else None
            if last_e:
                self._last_eval_ts[r["alarm_key"]] = last_e
            if r["state"] == "pending":
                started = _parse_ts(r["pending_since"]) if "pending_since" in r.keys() else None
                # Do NOT fall back to wall-clock updated_at (breaks event-time delay-on)
                if started:
                    self._pending_since[r["alarm_key"]] = started
            count += 1
        logger.info("Alarm engine recovered %d non-inactive states", count)
        # P1-4: close orphan excursions left open after crash mid-clear
        # Drain pending lifecycle outbox (restart recovery)
        try:
            n_out = self._drain_lifecycle_outbox()
            if n_out:
                logger.info("Processed %d lifecycle outbox events on recover", n_out)
        except Exception as exc:
            logger.error("lifecycle outbox recover failed: %s", exc)
        if getattr(self, "excursion_bridge", None) is not None:
            try:
                n = self.excursion_bridge.reconcile_orphan_excursions()
                if n:
                    logger.info("Reconciled %d orphan open excursions", n)
            except Exception as exc:
                logger.error("Orphan excursion reconcile failed: %s", exc)
            try:
                n2 = self._lifecycle_processor().reconcile_missing_associations()
                if n2:
                    logger.info("Reconciled %d missing alarm-excursion associations", n2)
            except Exception as exc:
                logger.error("Missing association reconcile failed: %s", exc)
            try:
                stats = self._lifecycle_processor().reconcile_unlinked_open_excursions()
                if any(stats.values()):
                    logger.info("Unlinked excursion reconcile: %s", stats)
            except Exception as exc:
                logger.error("Unlinked excursion reconcile failed: %s", exc)
        return count

    def get_active_alarms(self) -> List[dict]:
        rows = self.db.query(
            "SELECT * FROM alarm_state WHERE state IN ('active', 'acknowledged', 'pending')"
        )
        return [dict(r) for r in rows]

    def _enqueue_notification(
        self,
        alarm_key: str,
        device_id: str,
        zone_id: str,
        condition: str,
        value: Optional[float],
        severity: str,
    ) -> None:
        nid = str(uuid.uuid4())
        payload = {
            "notification_id": nid,
            "alarm_key": alarm_key,
            "device_id": device_id,
            "zone_id": zone_id,
            "condition": condition,
            "value": value,
            "severity": severity,
            "timestamp": get_clock().now().isoformat().replace("+00:00", "Z"),
            "message": f"ALARM {condition} on {device_id} (zone {zone_id}) value={value}",
        }
        self.db.enqueue_notification(nid, payload, alarm_key=alarm_key)
        logger.info("Notification enqueued for %s", alarm_key)